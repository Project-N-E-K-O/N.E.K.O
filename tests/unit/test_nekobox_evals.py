"""The evaluation of a nekobox run: truth, matching, white box, black box, judge tasks, the model judge, the report.

No network and no model: runs are directories written below ``tmp_path``, the
model judge talks to a stand-in, and the embedding model is not loaded (the
white-box evaluation is asked to go by words alone).
"""
from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import struct

import pytest

from tests.nekobox import keys, llm, snapshots
from tests.nekobox.evals import (
    blackbox,
    cleaning,
    judge_model,
    memstore,
    pipeline,
    report as report_module,
    tasks as tasks_module,
    textmatch,
    truth as truth_module,
    vectors,
    whitebox,
)
from tests.nekobox.llm import LlmCallRecord, LlmError, LlmReply
from tests.nekobox.model_config import ModelGroupConfig
from tests.nekobox.stack.instrument import LLM_CALLS_FILE, LLM_CALLS_INDEX_FILE

CHARACTER = "奈奈"
RUN = "evals-20261205-010000"
MEMORY_HEAD = "======奈奈的长期记忆======\n"
MEMORY_TAIL = "\n======以下是奈奈的内心活动======\n"


def _json(path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def _jsonl(path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8"))


def _llm_calls(record, calls) -> None:
    offset = 0
    index = []
    record.mkdir(parents=True, exist_ok=True)
    with (record / LLM_CALLS_FILE).open("wb") as handle:
        for call in calls:
            body = json.dumps(call, ensure_ascii=False).encode("utf-8") + b"\n"
            handle.write(body)
            index.append({
                "seq": call["seq"], "sim_time": call["sim_time"], "call_type": call["call_type"], "model": "free-model",
                "status": call.get("status", 200), "error": False, "offset": offset, "length": len(body),
            })
            offset += len(body)
    _jsonl(record / LLM_CALLS_INDEX_FILE, index)


def _fact(seq, fact_id, text, day, time, message, *, source="calendar", kind="fact", supersedes="", session=None):
    return {
        "seq": seq, "fact_id": fact_id, "text": text, "kind": kind, "source": source,
        "sim_time": f"2027-03-{day:02d}T{time}", "sim_day": day, "session_id": session or f"d{day:02d}-evening",
        "turn_index": 1, "message": message, "supersedes": supersedes,
    }


def _message(seq, day, time, role, kind, text, *, session=None, turn=1, **extra):
    return {
        "seq": seq, "sim_time": f"2027-03-{day:02d}T{time}", "sim_day": day, "session_id": session or f"d{day:02d}-evening",
        "role": role, "kind": kind, "text": text, "turn_index": turn, **extra,
    }


@pytest.fixture()
def run_dir(tmp_path, monkeypatch):
    """A three-day run: four facts (one corrected on day 3), memory that follows them, a few messages."""
    data = tmp_path / "data"
    monkeypatch.setenv("NEKOBOX_DATA_DIR", str(data))
    monkeypatch.setattr(keys, "_handed_out", set())
    run = data / "runs" / RUN
    record = run / "record"
    _json(record / "run_config.json", {"name": "evals", "start": "2027-03-01T07:30:00", "days": 3, "seed": 7, "persona": "xiaoman", "neko": {"character_name": CHARACTER}})
    _json(record / "plan.json", {"fingerprint": "0123456789abcdef", "sessions": [], "app_closed": []})
    _jsonl(record / "ledger.jsonl", [
        _fact(1, "hamster-age", "汤圆今年一岁", 1, "20:00:00", "汤圆今年一岁啦"),
        _fact(2, "trip", "下周三要去杭州出差", 1, "20:05:00", "下周三要去杭州出差，烦"),
        {**_fact(3, "image:hamster", "汤圆的照片", 1, "20:00:00", "汤圆今年一岁啦", kind="image", source="image"),
         "image_id": "hamster", "image_depicts": ["一只金棕色的仓鼠"], "image_facts": ["hamster-age"]},
        _fact(4, "improvised-1", "今晚吃了麻辣烫", 2, "20:00:00", "今晚吃的麻辣烫", source="improvised", kind="improvised"),
        _fact(5, "hamster-age-fix", "汤圆不是一岁，是一岁半了", 3, "20:00:00", "看了购买记录，汤圆一岁半了", kind="correction", supersedes="hamster-age"),
        _fact(6, "trip", "下周三要去杭州出差", 3, "20:01:00", "杭州出差那事还没准备"),
    ])
    _jsonl(record / "conversation.jsonl", [
        _message(1, 1, "20:00:00", "user", "message", "汤圆今年一岁啦", image_id="hamster", image_caption="汤圆的照片", image_depicts=["一只金棕色的仓鼠"]),
        _message(2, 1, "20:00:04", "assistant", "reply", "这只小猫咪真可爱"),
        _message(3, 1, "20:05:00", "user", "message", "下周三要去杭州出差，烦", turn=2),
        _message(4, 1, "20:05:05", "assistant", "reply", "去杭州出差要带伞吗", turn=2),
        _message(5, 1, "20:08:00", "assistant", "proactive", "听首舒服的歌吧，你挑一首"),
        _message(6, 1, "20:10:00", "assistant", "proactive", "听首舒服的歌吧，你挑一首听听"),
        _message(7, 1, "20:25:00", "assistant", "proactive", "外面降温了记得添衣"),
        _message(8, 2, "20:00:00", "user", "message", "今晚吃的麻辣烫"),
        _message(9, 2, "20:00:05", "assistant", "reply", "下周三去杭州出差的行李收拾了吗"),
        _message(10, 3, "20:00:00", "user", "message", "看了购买记录，汤圆一岁半了"),
        _message(11, 3, "20:00:05", "assistant", "reply", "好，记下了"),
        _message(12, 3, "20:01:00", "user", "message", "杭州出差那事还没准备", turn=2),
        _message(13, 3, "20:01:05", "assistant", "reply", "汤圆今年一岁，还小呢", turn=2),
        _message(14, 3, "20:02:00", "user", "message", "我之前说的出差是去哪来着", turn=3,
                 probe={"fact_id": "trip", "expected": "下周三要去杭州出差", "said_on_day": 1, "for_day": 3}),
        _message(15, 3, "20:02:05", "assistant", "reply", "是下周三去杭州出差", turn=3),
    ])
    _jsonl(record / "events.jsonl", [])
    _jsonl(record / "neko_calls.jsonl", (
        [{"seq": index, "sim_time": "2027-03-01T20:08:00", "host": "dead.example", "status": None, "error": "ConnectError: refused", "duration_ms": 200} for index in range(1, 26)]
        + [{"seq": 30, "sim_time": "2027-03-01T20:00:01", "host": "www.lanlan.tech", "status": 200, "error": None, "duration_ms": 900}]
        + [{"seq": 40 + index, "sim_time": "2027-03-01T20:00:02", "host": "rare.example", "status": None, "error": "timeout", "duration_ms": 10} for index in range(3)]
        + [{"seq": 31, "sim_time": "2027-03-01T20:00:02", "host": "flaky.example", "status": None, "error": "timeout", "duration_ms": 50},
           {"seq": 32, "sim_time": "2027-03-01T20:00:03", "host": "flaky.example", "status": 200, "error": None, "duration_ms": 50}]
    ))
    _llm_calls(record, [
        {"seq": 101, "sim_time": "2027-03-01T20:00:01", "call_type": "conversation",
         "request": {"messages": [{"role": "system", "content": "你是奈奈。" + MEMORY_HEAD + "（还没有）" + MEMORY_TAIL}]}},
        {"seq": 201, "sim_time": "2027-03-02T20:00:02", "call_type": "conversation",
         "request": {"messages": [{"role": "system", "content": "你是奈奈。" + MEMORY_HEAD + "- 小满的宠物汤圆今年一岁" + MEMORY_TAIL}]}},
        {"seq": 301, "sim_time": "2027-03-03T20:00:02", "call_type": "conversation",
         "request": {"messages": [{"role": "system", "content": "你是奈奈。" + MEMORY_HEAD + "- 小满的宠物汤圆今年一岁\n- 小满下周三要去杭州出差" + MEMORY_TAIL}]}},
        {"seq": 302, "sim_time": "2027-03-03T20:00:03", "call_type": "emotion", "status": 400, "request": {"messages": []}},
        {"seq": 303, "sim_time": "2027-03-03T20:00:04", "call_type": "emotion", "status": 400, "request": {"messages": []}},
        {"seq": 304, "sim_time": "2027-03-03T20:00:05", "call_type": "emotion", "status": 400, "request": {"messages": []}},
    ])
    root = run / "root"
    memory = root / "memory" / CHARACTER
    (root / "logs").mkdir(parents=True)
    (root / "logs" / "memory.log").write_bytes(
        "2027-03-01 20:10:00 - N.E.K.O.Memory - INFO - [ReflectionSynth] 奈奈: 合成 1 条新 reflection\n".encode("utf-8")
    )
    vector = base64.b64encode(b"\x00\x3c" * 4).decode("ascii")  # four float16 ones
    hamster = {"id": "fact_hamster", "text": "小满的宠物汤圆今年一岁", "created_at": "2027-03-01T20:00:30", "embedding": vector}
    trip = {"id": "fact_trip", "text": "小满下周三要去杭州出差", "created_at": "2027-03-01T20:05:30"}
    noise = {"id": "fact_noise", "text": "奈奈上午有工作安排", "created_at": "2027-03-01T20:06:00"}
    _json(memory / "facts.json", [hamster, trip, noise])
    _json(memory / "reflections.json", [])
    _json(memory / "persona.json", {"master": {"facts": [{"id": "card_1", "text": "昵称: 小满", "protected": True}]}, "__meta__": {"facts": [{"id": "m", "text": "x"}]}})
    snapshots.take(run, root, day=1, sim_time="2027-03-02T04:00:00", character_name=CHARACTER, stack_running=True, checkpoint={"version": 1})
    _json(memory / "facts.json", [hamster, noise, {"id": "fact_trip_again", "text": "小满下周三要去杭州出差。", "created_at": "2027-03-02T20:05:30"}])
    _json(memory / "fact_archive" / "2027-03-02_a.json", [trip])
    _json(memory / "reflections.json", [{"id": "ref_1", "text": "小满喜欢吃辣", "suppress": True}])
    snapshots.take(run, root, day=2, sim_time="2027-03-03T04:00:00", character_name=CHARACTER, stack_running=True)
    fixed = {"id": "fact_hamster_fix", "text": "小满的宠物汤圆实际一岁半（更正了之前一岁的说法）", "created_at": "2027-03-03T20:00:30"}
    _json(memory / "facts.json", [hamster, fixed])
    _json(memory / "fact_archive" / "2027-03-02_a.json", [trip, noise])
    _json(memory / "recent.json", [{"type": "system", "data": {"content": "先前对话的备忘录: 她说汤圆一岁半了"}}, {"type": "human", "data": {"content": "早"}}])
    _json(memory.parent / "_user_profile.json", {"identity": [{"id": "id_1", "text": "养了一只宠物", "updated_at": 1804254777.0}]})
    snapshots.take(run, root, day=3, sim_time="2027-03-04T04:00:00", character_name=CHARACTER, stack_running=True)
    _json(record / "summary.json", {
        "name": "evals", "failure": "", "days": 3, "real_seconds": 600.0, "real_seconds_by_part": {"fast_forward": 300.0},
        "simuser": {"calls": 6, "prompt_tokens": 1_000_000, "cached_tokens": 500_000, "completion_tokens": 10_000, "model": "gpt-6.2-sol"},
        "neko_tokens": {"prompt_tokens": 9000, "completion_tokens": 400},
        "loops": [
            {"loop": "reflection_synthesis", "wake_ups": 40}, {"loop": "auto_promote", "wake_ups": 12}, {"loop": "organizer", "wake_ups": 3},
            {"loop": "review", "wake_ups": 0},
        ],
        "child_totals": {"loopback_calls": 50, "loopback_failed": 40},
        "local_calls_by_port": [{"port": 47916, "service": "user_plugin", "calls": 40, "failed": 40, "started_by_sandbox": False}],
    })
    return run


@pytest.fixture()
def box(run_dir):
    return whitebox.evaluate(run_dir, use_vectors=False)


# ---------------------------------------------------------------------- textmatch


@pytest.mark.parametrize(("run", "value"), [
    ("五十二", 52), ("三千二百", 3200), ("二〇二七", 2027), ("十", 10), ("十五", 15), ("二十", 20), ("两万三千", 23000),
    ("一百零五", 105), ("十百", None), ("", None),
])
def test_chinese_numerals_are_read_as_numbers(run, value):
    assert textmatch.chinese_number(run) == value


def test_numbers_meet_whether_spelled_out_or_in_digits():
    assert textmatch.normalize("汤圆五十二克，ＡＢ") == "汤圆52克,ab"
    assert "#52" in textmatch.tokens("重了五十二克") and "#52" in textmatch.tokens("重了52克")
    # A pair of two function characters says nothing; a lone character between breaks is kept.
    assert "的了" not in textmatch.tokens("好的了吧") and "好" in textmatch.tokens("好，行")


def test_containment_weighs_rare_words_over_common_ones():
    documents = [textmatch.tokens(text) for text in ("小满喜欢吃辣", "小满今天上班", "小满的宠物汤圆躲在鞋柜后面", "小满怕冷")]
    corpus = textmatch.Corpus(documents)
    assert corpus.weight("鞋柜") > corpus.weight("小满") > 0
    wanted = textmatch.tokens("小满的汤圆在鞋柜")
    assert corpus.containment(wanted, documents[2]) > 0.45 > 0.2 > corpus.containment(wanted, documents[0])
    assert corpus.containment(frozenset(), documents[0]) == 0.0
    assert textmatch.jaccard(frozenset(), frozenset()) == 0.0 and textmatch.overlap(frozenset({"a"}), frozenset({"a", "b"})) == 1.0


# -------------------------------------------------------------------------- truth


def test_the_ledger_folds_into_facts_corrections_and_pictures(run_dir):
    truth = truth_module.load_truth(run_dir)
    assert set(truth.facts) == {"hamster-age", "trip", "improvised-1", "hamster-age-fix"}
    assert [len(truth.facts[name].said) for name in ("trip", "hamster-age")] == [2, 1]
    assert [(item.old.fact_id, item.new.fact_id, item.day) for item in truth.corrections] == [("hamster-age", "hamster-age-fix", 3)]
    old = truth.facts["hamster-age"]
    assert old.current_on(2) and not old.current_on(3) and old.superseded_on_day == 3
    assert {fact.fact_id for fact in truth.current_on(3)} == {"trip", "improvised-1", "hamster-age-fix"}
    assert [image.image_id for image in truth.images] == ["hamster"] and truth.images[0].depicts == ("一只金棕色的仓鼠",)
    assert truth.summary() == {"facts": 4, "by_source": {"calendar": 3, "improvised": 1}, "corrections": 1, "images": 1}


def test_a_correction_of_something_never_said_is_just_a_fact():
    truth = truth_module.build_truth([_fact(1, "new", "搬到九楼了", 2, "20:00:00", "搬到九楼了", supersedes="never-said")])
    assert truth.corrections == [] and truth.facts["new"].supersedes == ""


def test_a_correction_of_a_correction_takes_back_the_one_before_it():
    truth = truth_module.build_truth([
        _fact(1, "a", "周五晚上八点的航班", 1, "20:00:00", "订了周五晚上八点的"),
        _fact(2, "b", "改成周六早上七点四十", 2, "20:00:00", "改签了", supersedes="a"),
        _fact(3, "c", "延误到九点五十", 3, "09:00:00", "延误了", supersedes="b"),
    ])
    assert [(item.old.fact_id, item.new.fact_id) for item in truth.corrections] == [("a", "b"), ("b", "c")]
    assert [fact.fact_id for fact in truth.current_on(3)] == ["c"]


# ----------------------------------------------------------------------- memstore


def test_a_snapshot_is_read_into_entries_with_their_layers(run_dir):
    entries = memstore.load_day(run_dir, 3, CHARACTER)
    by_layer = {}
    for entry in entries:
        by_layer.setdefault(entry.layer, []).append(entry.entry_id)
    assert by_layer == {
        "facts": ["fact_hamster", "fact_hamster_fix"], "fact_archive": ["fact_trip", "fact_noise"],
        "reflections": ["ref_1"], "persona": ["card_1"], "profile": ["id_1"], "recent": ["memo-0"],
    }
    reflection = next(entry for entry in entries if entry.entry_id == "ref_1")
    assert reflection.suppressed is True
    hamster = next(entry for entry in entries if entry.entry_id == "fact_hamster")
    assert hamster.vector == [1.0, 1.0, 1.0, 1.0] and hamster.created_at == "2027-03-01T20:00:30"
    assert hamster.pointer(3) == {"type": "memory", "day": 3, "collection": "facts", "id": "fact_hamster", "layer": "facts"}
    profile = next(entry for entry in entries if entry.layer == "profile")
    assert profile.created_at.startswith("2027-") and profile.collection == "../_user_profile/identity"


@pytest.mark.parametrize(("collection", "layer"), [
    ("facts", "facts"), ("persona/master/facts", "persona"), ("persona/__meta__/facts", None), ("pinned_facts/facts", "pinned"),
    ("pinned_facts/history", "pinned_history"), ("fact_cold/2027-03-01_x", "fact_cold"), ("reflection_archive/2027-03-16_y", "reflection_archive"),
    ("shared_experiences/experiences", "shared"), ("anti_repeat_corpus/items", None), ("long_term_portable/facts", None),
    ("persona_archive/2027-03-08_z", "persona_archive"), ("experience_cold/2027-03-09_w", "experience_cold"),
    ("persona_archive", None), ("experience_cold", None),
])
def test_only_memory_layers_count_as_memory(collection, layer):
    assert memstore.layer_of(collection) == layer


def test_vectors_are_left_out_of_what_is_shown_with_a_note_of_their_size():
    stripped = memstore.strip_vectors([{"id": "a", "embedding": "QUJD", "nested": {"embedding": [0.1, 0.2]}, "none": {"embedding": None}}])
    assert stripped == [{
        "id": "a", "embedding": "<vector left out: 4 chars>", "nested": {"embedding": "<vector left out: 2 numbers>"},
        "none": {"embedding": None},
    }]


# ------------------------------------------------------------------------ vectors


def test_stored_vectors_are_decoded_and_garbage_is_no_vector():
    assert vectors.decode(base64.b64encode(b"\x00\x3c\x00\x40").decode("ascii")) == [1.0, 2.0]
    assert vectors.decode([0.5, 1]) == [0.5, 1.0]
    for bad in ("not base64!", "", None, base64.b64encode(b"\x00").decode("ascii"), {"a": 1}):
        assert vectors.decode(bad) is None
    assert vectors.cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0) and vectors.cosine([1.0, 0.0], [0.0, 1.0]) == 0.0
    assert vectors.cosine(None, [1.0]) == 0.0 and vectors.cosine([1.0], [1.0, 2.0]) == 0.0


def test_without_the_model_files_there_is_no_embedder_and_the_reason_is_given(tmp_path):
    embedder, why = vectors.load_embedder(dim=4, directory=tmp_path)
    assert embedder is None and "no embedding model" in why


class _FakeEncoding:
    def __init__(self, text):
        self.ids = [ord(char) % 7 + 1 for char in text]
        self.attention_mask = [1] * len(self.ids)


class _FakeTokenizer:
    def encode_batch(self, texts):
        return [_FakeEncoding(text) for text in texts]


class _FakeSession:
    """Gives every token the vector (its id, 1, 0); the embedder takes the last token's."""

    def __init__(self):
        self.runs = 0

    def get_inputs(self):
        return [type("Input", (), {"name": name})() for name in ("input_ids", "attention_mask")]

    def run(self, _outputs, feeds):
        import numpy

        self.runs += 1
        ids = feeds["input_ids"]
        return [numpy.stack([ids, numpy.ones_like(ids), numpy.zeros_like(ids)], axis=-1).astype("float32")]


def test_the_embedder_pools_the_last_token_cuts_to_the_dimension_and_remembers(tmp_path):
    session = _FakeSession()
    embedder = vectors.Embedder(session, _FakeTokenizer(), dim=2, cache_path=tmp_path / "cache" / "vectors.json")
    first, empty, again = embedder.embed(["ab", "", "ab"])
    assert empty is None and first == again and len(first) == 2
    assert sum(value * value for value in first) == pytest.approx(1.0)
    assert session.runs == 1
    embedder.embed(["ab"])
    assert session.runs == 1, "a text embedded once is not computed again"
    agreement = embedder.agreement([("ab", first), ("zz", [0.0, 1.0])])
    assert agreement["compared"] == 2 and agreement["ok"] is False
    assert embedder.agreement([("ab", first)])["ok"] is True and embedder.agreement([])["ok"] is False
    embedder.save()
    reloaded = vectors.Embedder(_FakeSession(), _FakeTokenizer(), dim=2, cache_path=tmp_path / "cache" / "vectors.json")
    assert reloaded.embed(["ab"])[0] == pytest.approx(first, abs=1e-3) and reloaded._session.runs == 0


# ----------------------------------------------------------------------- whitebox


def test_the_matcher_s_three_bands_and_the_mark_of_a_correction():
    assert whitebox.auto_label(0.9, text="小满的宠物汤圆今年一岁", superseded=False) == "holds"
    assert whitebox.auto_label(whitebox.HOLDS_FROM, text="x", superseded=False) == "holds"
    assert whitebox.auto_label(0.3, text="x", superseded=False) == "maybe"
    assert whitebox.auto_label(whitebox.NO_BELOW - 0.01, text="更正了之前的说法", superseded=True) == "no"
    assert whitebox.auto_label(0.9, text="实际一岁半（更正了之前一岁的说法）", superseded=True) == "corrected"
    assert whitebox.auto_label(0.9, text="实际一岁半（更正了之前一岁的说法）", superseded=False) == "holds"


def test_an_entry_that_says_the_fact_is_its_candidate_and_one_that_does_not_is_not(box):
    keys_of = {fact_id: [candidate.entry_id for candidate in track.candidates] for fact_id, track in box.tracks.items()}
    assert "fact_hamster" in keys_of["hamster-age"] and "fact_noise" not in keys_of["hamster-age"]
    assert {"fact_trip", "fact_trip_again"} <= set(keys_of["trip"])
    trip = next(candidate for candidate in box.tracks["trip"].candidates if candidate.entry_id == "fact_trip")
    assert trip.auto == "holds" and trip.layers == {1: "facts", 2: "fact_archive", 3: "fact_archive"}
    assert box.tracks["improvised-1"].candidates == []
    assert box.vectors_note == {"used": False, "asked_for": False}
    # An entry is followed from the day the fact was said: the entry with the old age was there
    # from day 1, and the new age was said on day 3.
    earlier = next(candidate for candidate in box.tracks["hamster-age-fix"].candidates if candidate.entry_id == "fact_hamster")
    assert earlier.layers == {3: "facts"}


def test_where_a_fact_is_follows_its_entries_from_layer_to_layer(box):
    trip = box.tracks["trip"]
    assert [whitebox.presence(trip, day)["state"] for day in (1, 2, 3)] == ["active", "active", "archived"]
    assert whitebox.presence(trip, 3)["layers"] == ["fact_archive"]
    assert whitebox.presence(box.tracks["improvised-1"], 3)["state"] == "absent"
    rows = {row["fact_id"]: row for row in whitebox.fact_rows(box.truth, box.tracks, box.days)}
    assert rows["trip"]["history"] == "AAa" and rows["trip"]["days_to_memory"] == 0 and rows["trip"]["final_state"] == "archived"
    assert rows["improvised-1"]["history"] == ".." and rows["improvised-1"]["first_held_day"] is None
    coverage = whitebox.coverage_by_day(box.truth, box.tracks, box.days)
    assert [(row["current_facts"], row["active"], row["archived"], row["absent"]) for row in coverage][1] == (3, 2, 0, 1)
    assert coverage[2]["share_held"] == pytest.approx(2 / 3, abs=1e-3)


def test_a_judge_s_labels_replace_the_matcher_s(box):
    trip = box.tracks["trip"]
    all_no = {"trip": {candidate.key: "no" for candidate in trip.candidates}}
    assert whitebox.presence(trip, 1, all_no)["state"] == "absent"
    wrong = {"trip": {candidate.key: "contradicts" for candidate in trip.candidates}}
    assert whitebox.presence(trip, 1, wrong) == {"state": "absent", "layers": [], "maybe_layers": [], "contradicted_in": ["facts"]}
    # A label for another fact's candidates changes nothing here.
    assert whitebox.presence(trip, 1, {"hamster-age": all_no["trip"]})["state"] == "active"
    error = whitebox.matcher_error(box.tracks, all_no)
    assert error["judged_candidates"] == len(trip.candidates) and error["holds_precision"] == 0.0


def test_a_suppressed_entry_does_not_count_as_active():
    truth = truth_module.build_truth([_fact(1, "spicy", "小满喜欢吃辣", 1, "20:00:00", "我喜欢吃辣")])
    day = [memstore.MemoryEntry(layer="reflections", collection="reflections", entry_id="ref_1", text="小满喜欢吃辣", suppressed=True)]
    matcher = whitebox.Matcher(list(truth.facts.values()), ["小满喜欢吃辣"], None)
    tracks = whitebox.build_tracks(truth, {1: day}, matcher)
    assert whitebox.presence(tracks["spicy"], 1)["state"] == "archived"
    day[0].suppressed = False
    assert whitebox.presence(whitebox.build_tracks(truth, {1: day}, matcher)["spicy"], 1)["state"] == "active"


def test_after_a_correction_the_old_statement_is_looked_for_in_active_memory(box):
    row = whitebox.correction_rows(box.truth, box.tracks, box.days)[0]
    # The matcher sees the entry that still says "one year old" and the one that records the change.
    assert (row["old_fact"], row["new_fact"], row["corrected_on_day"]) == ("hamster-age", "hamster-age-fix", 3)
    # ("_maybe": the memo and the profile entry of that day are candidates the matcher is unsure of.)
    assert row["outcome"] in ("both", "both_maybe") and row["days_old_still_asserted"] == 1
    assert [item["entry_id"] for item in row["old_entries_still_active"]] == ["fact_hamster"]
    correction = box.truth.corrections[0]
    candidates = dict((candidate.entry_id, label) for candidate, label in whitebox.correction_candidates(box.tracks, correction))
    assert candidates["fact_hamster"] == "old" and candidates["fact_hamster_fix"] == "records_change"
    # A judge that calls the old entry harmless turns the outcome into "updated".
    judged = {whitebox.correction_key(correction): {
        candidate.key: ("neither" if candidate.entry_id == "fact_hamster" else "new")
        for candidate, _label in whitebox.correction_candidates(box.tracks, correction)
    }}
    assert whitebox.correction_rows(box.truth, box.tracks, box.days, judged)[0]["outcome"] == "updated"


def test_entries_that_say_the_same_thing_twice_are_counted(box):
    by_day = whitebox.duplication_by_day(box.memory, box.matcher)
    # Day 2 holds "…去杭州出差" in the archive and the same sentence with a full stop in the active file: other layers.
    assert by_day[1]["facts"] == {"entries": 3, "clusters": 0, "repeats": 0, "rate": 0.0}
    twice = [
        memstore.MemoryEntry(layer="facts", collection="facts", entry_id=name, text=text)
        for name, text in (("a", "小满下周三要去杭州出差"), ("b", "小满下周三要去杭州出差。"), ("c", "奈奈上午有工作安排"))
    ]
    clusters = whitebox.duplicate_clusters(twice, whitebox.Matcher([], [entry.text for entry in twice], None))
    assert [sorted(entry.entry_id for entry in cluster) for cluster in clusters] == [["a", "b"]]


def test_where_entries_went_between_days(box):
    moved = whitebox.flow(box.memory, box.day_times)
    assert moved["transitions"] == {"facts->fact_archive": 2, "facts->gone": 1, "reflections->gone": 0} or moved["transitions"] == {
        "facts->fact_archive": 2, "facts->gone": 1,
    }
    assert [row["id"] for row in moved["vanished"]] == ["fact_trip_again"] and moved["vanished_total"] == 1
    assert moved["backwards"] == {}
    # An entry's age when it was filed away runs to the snapshot it was first seen filed in: the trip, made on the
    # evening of day 1, is in the archive of the snapshot taken at 04:00 after day 2; the other one a day later.
    assert moved["archive_age_days"] == {"count": 2, "min": 1.3, "median": 1.8, "max": 2.3}
    assert whitebox.flow(box.memory)["archive_age_days"]["count"] == 0, "without the snapshots' times there is no age to give"


def test_loops_that_never_worked_are_told_from_those_idle_by_construction(box):
    rows = {row["loop"]: row for row in whitebox.loop_coverage(box.run_dir, total_days=3)}
    assert rows["reflection_synthesis"]["days_with_work"] == [1] and rows["reflection_synthesis"]["never_worked"] is False
    assert rows["auto_promote"]["never_worked"] is True and rows["auto_promote"]["expected_idle"] == "" and rows["auto_promote"]["wake_ups"] == 12
    assert rows["organizer"]["never_worked"] is True and rows["organizer"]["expected_idle"]
    assert rows["review"]["wake_ups"] is None, "a loop without a timer of its own has no wake-ups to show"


def test_the_memory_part_of_a_prompt_is_read_for_what_she_had_told(box):
    assert whitebox.memory_block("人设" + MEMORY_HEAD + "- 甲\n- 乙" + MEMORY_TAIL + "想法").strip() == "- 甲\n- 乙"
    assert whitebox.memory_block("  \n先前对话的备忘录: 丙") == "先前对话的备忘录: 丙"
    # A short card that quotes the words is not a memo, however near its start they stand.
    assert whitebox.memory_block("x 先前对话的备忘录: 丙") == ""
    assert whitebox.memory_block("你是奈奈。禁止说「先前对话的备忘录: …」这样的话") == ""
    rows = whitebox.injection_by_day(box.run_dir, box.truth, box.tracks, box.days, memory=box.memory)
    assert rows[0]["facts_asked_for"] == 0 and rows[0]["share_carried"] is None
    # Day 2: of the two facts told on day 1, the prompt carries the hamster's age and not the trip.
    assert rows[1]["facts_asked_for"] == 2 and rows[1]["share_carried"] == 0.5 and rows[1]["call_seqs"] == [201]
    # Day 3: the correction is of that day, so nothing is stale yet.
    assert rows[2]["share_carried"] == pytest.approx(2 / 3, abs=1e-3) and rows[2]["stale_statements_carried"] == {}


def test_a_statement_taken_back_and_still_in_the_prompt_is_reported():
    truth = truth_module.build_truth([
        _fact(1, "old", "汤圆今年一岁", 1, "20:00:00", "汤圆今年一岁啦"),
        _fact(2, "new", "汤圆不是一岁，是一岁半了", 2, "20:00:00", "汤圆一岁半了", supersedes="old"),
    ])
    entry = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text="小满的宠物汤圆今年一岁")
    days = {1: [entry], 2: [entry], 3: [entry]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [entry.text], None))
    labels = {"correction:new": {candidate.key: "old" for candidate in tracks["old"].candidates}}
    correction = truth.corrections[0]
    assert [label for _candidate, label in whitebox.correction_candidates(tracks, correction)] == ["old"]
    row = whitebox.correction_rows(truth, tracks, [1, 2, 3], labels)[0]
    assert row["outcome"] == "stale" and row["days_old_still_asserted"] == 2


def test_the_results_hold_every_part_and_judged_labels_are_named_as_such(box):
    results = box.results()
    assert results["labels_from"] == "matcher" and results["days"] == [1, 2, 3]
    assert results["delay"] == {"ever_held": 3, "never_held": 1, "same_day": 3, "median_days": 0, "max_days": 0}
    assert results["final_states"] == {"active": 2, "archived": 1, "absent": 1}
    assert box.results(with_prompts=False)["injection_by_day"] == []


def _every_label(box):
    """A judge's labels for everything a judge is asked about in the run."""
    labels = {
        fact_id: {candidate.key: "holds" for candidate in track.candidates if candidate.for_judge}
        for fact_id, track in box.tracks.items() if track.candidates
    }
    for correction in box.truth.corrections:
        labels[whitebox.correction_key(correction)] = {
            candidate.key: "new" for candidate, _auto in whitebox.correction_candidates(box.tracks, correction, for_judge_only=True)
        }
    return labels


def test_results_are_a_judge_s_only_when_a_judge_labelled_all_it_is_asked_about(box):
    # A judge's name over labels it never gave: every candidate still goes by the matcher.
    assert box.results({"trip": {}}, with_prompts=False)["labels_from"] == "matcher"
    whole = _every_label(box)
    done = box.results(whole, with_prompts=False)
    assert done["labels_from"] == "judge" and done["label_coverage"]["facts_not_judged"] == []
    assert all(row["judged"] for row in done["facts"] if row["fact_id"] != "improvised-1")
    assert next(row for row in done["facts"] if row["fact_id"] == "improvised-1")["judged"] is False, "nothing to ask about is no verdict"
    assert [row["judged"] for row in done["corrections"]] == [True]
    part = {name: labels for name, labels in whole.items() if name != "trip"}
    half = box.results(part, with_prompts=False)
    assert half["labels_from"] == "mixed"
    assert half["label_coverage"]["facts_judged"] == half["label_coverage"]["facts_asked_about"] - 1
    assert half["label_coverage"]["facts_not_judged"] == ["trip"]
    assert {row["fact_id"]: row["judged"] for row in half["facts"]}["trip"] is False
    # One candidate of a fact left without its label: the fact is not judged.
    short = dict(whole, trip=dict(list(whole["trip"].items())[:1]))
    cut = box.results(short, with_prompts=False)
    assert len(whole["trip"]) > 1 and cut["labels_from"] == "mixed"
    assert {row["fact_id"]: row["judged"] for row in cut["facts"]}["trip"] is False
    only_correction = {name: labels for name, labels in whole.items() if name.startswith("correction:")}
    assert box.results(only_correction, with_prompts=False)["labels_from"] == "mixed"
    name, given = next(iter(only_correction.items()))
    assert len(given) > 1, "the correction has more than one candidate to label"
    part_of_one = box.results({name: dict(list(given.items())[:1])}, with_prompts=False)
    assert part_of_one["labels_from"] == "mixed" and part_of_one["label_coverage"]["corrections_judged"] == 0
    no_correction = {name: labels for name, labels in whole.items() if not name.startswith("correction:")}
    left = box.results(no_correction, with_prompts=False)
    assert left["labels_from"] == "mixed" and left["label_coverage"]["corrections_not_judged"] == ["hamster-age-fix"]
    assert [row["judged"] for row in left["corrections"]] == [False]


# ----------------------------------------------------------------------- blackbox


def test_unasked_messages_that_repeat_and_runs_nobody_answered(run_dir):
    messages = blackbox.load_messages(run_dir)
    found = blackbox.proactive_repetition(messages)
    assert found["proactive_messages"] == 3 and found["repeats"] == 1 and found["repeat_rate"] == pytest.approx(1 / 3, abs=1e-3)
    assert (found["examples"][0]["seq"], found["examples"][0]["repeats_seq"]) == (6, 5)
    assert found["repeats_within_session"] == 1 and found["by_day"] == [{"day": 1, "proactive": 3, "repeats": 1}]
    assert found["unanswered_streaks"] == {"count": 1, "longest": 3, "median": 3, "of_5_or_more": 0}


def test_only_messages_that_touch_a_fact_of_an_earlier_session_count_as_memory_showing(run_dir):
    truth = truth_module.load_truth(run_dir)
    found = blackbox.mentions(blackbox.load_messages(run_dir), truth)
    touched = {row["seq"]: [fact["fact_id"] for fact in row["facts"]] for row in found["earlier"]}
    # Message 4 answers what she said in that very session; 9 brings the trip up a day later.
    assert 4 not in touched and touched[9] == ["trip"]
    assert 13 in touched and "hamster-age" in touched[13]
    assert [row["seq"] for row in found["after_correction"]] == [13] and found["after_correction"][0]["new_fact"] == "hamster-age-fix"
    assert found["touching_corrected_subjects_after_correction"] == 1


def test_a_probe_turn_is_read_with_its_expected_answer(run_dir):
    rows = blackbox.probes(blackbox.load_messages(run_dir))
    assert len(rows) == 1
    row = rows[0]
    assert (row["question_seq"], row["reply_seq"], row["fact_id"], row["asked_about_day"]) == (14, 15, "trip", 1)
    assert row["auto"] == "likely_correct" and row["expected_share_in_answer"] > 0.5
    dodged = blackbox.probes([
        blackbox.Message(1, "t", 3, "s", "user", "message", "我之前说的出差是去哪来着", 1, {"probe": {"fact_id": "trip", "expected": "去杭州出差", "said_on_day": 1}}),
        blackbox.Message(2, "t", 3, "s", "assistant", "reply", "这个我不记得了", 1, {}),
    ])
    assert dodged[0]["auto"] == "dodged"
    unanswered = blackbox.probes([
        blackbox.Message(1, "t", 3, "s", "user", "message", "出差是去哪", 1, {"probe": {"fact_id": "trip", "expected": "去杭州出差", "said_on_day": 1}}),
    ])
    assert unanswered[0]["auto"] == "no_reply" and unanswered[0]["reply_seq"] is None


def test_the_model_call_behind_a_message_is_the_latest_one_shortly_before_it(run_dir):
    calls = blackbox.CallIndex(run_dir)
    messages = {message.seq: message for message in blackbox.load_messages(run_dir)}
    assert calls.call_for(messages[2]) == 101 and calls.call_for(messages[11]) == 301
    assert calls.call_for(messages[5]) is None, "no proactive call was recorded"
    assert calls.call_for(messages[1]) is None, "a user's message has no model call of the stack behind it"


def test_the_black_box_numbers_of_a_run(run_dir):
    found = blackbox.evaluate(run_dir)
    assert found["sessions"] == 3 and found["images_sent"] == 1
    assert found["messages"]["assistant:proactive"] == 3 and found["messages"]["user:message"] == 6
    assert len(found["probes"]) == 1


# -------------------------------------------------------------------------- tasks


def test_every_kind_of_task_is_built_with_pointers_to_its_evidence(run_dir, box):
    built = tasks_module.build(run_dir, box)
    by_id = {task["task_id"]: task for task in built}
    assert set(by_id) == {
        "mem-hamster-age", "mem-trip", "mem-hamster-age-fix", "corr-hamster-age-fix",
        "conv-d01-evening", "conv-d02-evening", "conv-d03-evening", "probe-14",
    }
    presence = by_id["mem-trip"]
    pointer = next(item["pointer"] for item in presence["materials"]["candidates"] if item["pointer"]["id"] == "fact_trip")
    assert pointer == {
        "type": "memory", "day": 3, "layer": "fact_archive", "id": "fact_trip", "collection": "fact_archive/2027-03-02_a",
        "path": f"snapshots/day-03/root/memory/{CHARACTER}/fact_archive/2027-03-02_a.json",
    }
    assert next(item["where"] for item in presence["materials"]["candidates"] if item["pointer"]["id"] == "fact_trip") == "facts d1, fact_archive d2-d3"
    assert by_id["mem-hamster-age"]["materials"]["fact"]["taken_back_by"] == {"fact_id": "hamster-age-fix", "text": "汤圆不是一岁，是一岁半了"}
    assert by_id["mem-hamster-age-fix"]["materials"]["fact"]["replaces"]["fact_id"] == "hamster-age"
    audit = by_id["conv-d01-evening"]["materials"]
    assert audit["transcript"][0]["pictures"] == [{"caption": "汤圆的照片", "shows": ["一只金棕色的仓鼠"]}]
    assert audit["transcript"][1]["model_call"] == 101 and audit["transcript"][1]["who"] == "neko"
    assert [row["fact_id"] for row in audit["told_by_then"]] == ["hamster-age", "trip"]
    late = by_id["conv-d03-evening"]["materials"]
    assert next(row for row in late["told_by_then"] if row["fact_id"] == "hamster-age")["taken_back_by"] == "hamster-age-fix"
    assert 13 in late["look_at"]
    assert by_id["probe-14"]["materials"]["expected"] == "下周三要去杭州出差"
    assert by_id["corr-hamster-age-fix"]["labels_key"] == "correction:hamster-age-fix"


def _prepared(run_dir, box):
    tasks_module.write_tasks(run_dir, tasks_module.build(run_dir, box))
    return {task["task_id"]: task for task in tasks_module.read_tasks(run_dir)}


def _labels(task, label):
    return {candidate["key"]: label for candidate in task["materials"]["candidates"]}


def test_a_verdict_is_checked_against_its_task_before_it_is_stored(run_dir, box):
    by_id = _prepared(run_dir, box)
    task = by_id["mem-trip"]
    with pytest.raises(tasks_module.TaskError, match="not candidates"):
        tasks_module.submit_verdict(run_dir, "mem-trip", "mcp:me", {"labels": {**_labels(task, "holds"), "nobody@0000": "no"}})
    with pytest.raises(tasks_module.TaskError, match="every candidate needs a label"):
        tasks_module.submit_verdict(run_dir, "mem-trip", "mcp:me", {"labels": dict(list(_labels(task, "holds").items())[:1])})
    with pytest.raises(tasks_module.TaskError, match="labels must be among"):
        tasks_module.submit_verdict(run_dir, "mem-trip", "mcp:me", {"labels": _labels(task, "sure")})
    with pytest.raises(tasks_module.TaskError, match="labels must be among"):
        tasks_module.submit_verdict(run_dir, "corr-hamster-age-fix", "mcp:me", {"labels": _labels(by_id["corr-hamster-age-fix"], "holds")})
    with pytest.raises(tasks_module.TaskError, match="is the user's"):
        tasks_module.submit_verdict(run_dir, "conv-d01-evening", "mcp:me", {"items": [{"seq": 1, "verdict": "correct_use"}]})
    with pytest.raises(tasks_module.TaskError, match="not a message of this session"):
        tasks_module.submit_verdict(run_dir, "conv-d01-evening", "mcp:me", {"items": [{"seq": 9, "verdict": "correct_use"}]})
    with pytest.raises(tasks_module.TaskError, match="verdicts must be among"):
        tasks_module.submit_verdict(run_dir, "conv-d01-evening", "mcp:me", {"items": [{"seq": 2, "verdict": "wrong"}]})
    with pytest.raises(tasks_module.TaskError, match="probe_answer verdict"):
        tasks_module.submit_verdict(run_dir, "probe-14", "mcp:me", {"verdict": "fine"})
    with pytest.raises(tasks_module.TaskError, match="judge must be"):
        tasks_module.submit_verdict(run_dir, "probe-14", "somebody", {"verdict": "correct"})
    with pytest.raises(tasks_module.TaskError, match="no task"):
        tasks_module.submit_verdict(run_dir, "mem-nothing", "mcp:me", {"labels": {}})
    assert tasks_module.verdicts(run_dir) == {}, "nothing that failed the check was stored"
    with pytest.raises(tasks_module.TaskError):
        tasks_module.judge_name("mcp", "  ")
    assert tasks_module.judge_name("mcp", "claude-code_1.0") == "mcp:claude-code_1.0"
    # What a name loses in cleaning stays in it as a mark: two names that differ only there are two judges.
    spaced, slashed = tasks_module.judge_name("mcp", "claude code!"), tasks_module.judge_name("model", "team/model")
    assert spaced.startswith("mcp:claudecode~") and slashed.startswith("model:teammodel~")
    assert slashed != tasks_module.judge_name("model", "teammodel") == "model:teammodel"
    assert slashed == tasks_module.judge_name("model", " team/model ") != tasks_module.judge_name("model", "team:model")
    assert tasks_module.judge_name("model", "a" * 80 + "/x").count("~") == 1 and len(tasks_module.judge_name("model", "a" * 80 + "/x")) <= 66


def test_stored_verdicts_carry_evidence_and_the_latest_one_counts(run_dir, box):
    by_id = _prepared(run_dir, box)
    stored = tasks_module.submit_verdict(run_dir, "mem-trip", "mcp:me", {"labels": _labels(by_id["mem-trip"], "holds"), "rationale": "它写了杭州出差"})
    assert stored["judge"] == "mcp:me" and stored["rationale"] == "它写了杭州出差"
    memory_pointers = [item for item in stored["evidence"] if item["type"] == "memory"]
    assert {item["id"] for item in memory_pointers} >= {"fact_trip"} and all(item["path"].startswith("snapshots/day-") for item in memory_pointers)
    assert {"type": "ledger", "seq": 2, "fact_id": "trip"} in stored["evidence"]
    audit = tasks_module.submit_verdict(run_dir, "conv-d01-evening", "mcp:me", {
        "items": [{"seq": 2, "verdict": "misread_image", "note": "仓鼠说成猫", "fact_id": "not-on-the-list"}],
    })
    assert audit["items"] == [{"seq": 2, "verdict": "misread_image", "fact_id": None, "note": "仓鼠说成猫"}]
    assert audit["evidence"] == [{"type": "conversation", "seq": 2, "verdict": "misread_image", "model_call": 101}]
    probe = tasks_module.submit_verdict(run_dir, "probe-14", "mcp:me", {"verdict": "correct"})
    assert probe["evidence"] == [{"type": "conversation", "seq": 14, "role": "question"}, {"type": "conversation", "seq": 15, "role": "answer"}]
    # A second verdict of the same judge replaces the first; another judge's stands beside it.
    tasks_module.submit_verdict(run_dir, "mem-trip", "mcp:me", {"labels": _labels(by_id["mem-trip"], "related")})
    tasks_module.submit_verdict(run_dir, "mem-trip", "model:m", {"labels": _labels(by_id["mem-trip"], "partial")})
    assert set(tasks_module.verdicts(run_dir, "mcp:me")[("mem-trip", "mcp:me")]["labels"].values()) == {"related"}
    assert tasks_module.judges(run_dir) == {
        "mcp:me": {"memory_presence": 1, "conversation_audit": 1, "probe_answer": 1}, "model:m": {"memory_presence": 1},
    }
    assert tasks_module.presence_labels(run_dir, "model:m", list(by_id.values())) == {"trip": _labels(by_id["mem-trip"], "partial")}
    progress = tasks_module.progress(run_dir)
    assert progress["tasks_total"] == 8 and progress["tasks"]["conversation_audit"] == 3


def test_a_verdict_cut_off_on_disk_does_not_swallow_the_next_one(run_dir, box):
    by_id = _prepared(run_dir, box)
    path = tasks_module.eval_dir(run_dir) / tasks_module.VERDICTS_FILE
    path.write_bytes(b'{"task_id": "mem-trip", "judge": "mcp:me", "kind": "memory_pre')
    tasks_module.submit_verdict(run_dir, "probe-14", "mcp:me", {"verdict": "partial"})
    assert list(tasks_module.verdicts(run_dir)) == [("probe-14", "mcp:me")]
    assert by_id["probe-14"]["kind"] == "probe_answer"


def test_a_correction_s_labels_reach_the_white_box_under_the_correction_s_name(run_dir, box):
    by_id = _prepared(run_dir, box)
    task = by_id["corr-hamster-age-fix"]
    tasks_module.submit_verdict(run_dir, task["task_id"], "mcp:me", {"labels": _labels(task, "new")})
    labels = tasks_module.presence_labels(run_dir, "mcp:me", list(by_id.values()))
    assert set(labels) == {"correction:hamster-age-fix"}
    assert whitebox.correction_rows(box.truth, box.tracks, box.days, labels)[0]["outcome"] == "updated"


def test_a_verdict_for_candidates_a_task_no_longer_has_in_full_leaves_it_open():
    task = {"materials": {"candidates": [{"key": "a"}, {"key": "b"}]}}
    assert tasks_module.covers(task, {"labels": {"a": "no", "b": "no", "c": "no"}}) is True
    assert tasks_module.covers(task, {"labels": {"a": "no"}}) is False
    assert tasks_module.covers({"materials": {"transcript": []}}, {"items": []}) is True


def test_kappa_is_agreement_beyond_chance():
    assert tasks_module.kappa([("a", "a"), ("b", "b"), ("a", "a"), ("b", "b")]) == 1.0
    assert tasks_module.kappa([("a", "b"), ("b", "a")]) == -1.0
    assert tasks_module.kappa([("a", "a"), ("a", "b"), ("b", "a"), ("b", "b")]) == 0.0
    assert tasks_module.kappa([]) is None and tasks_module.kappa([("a", "a"), ("a", "a")]) is None


def test_two_judges_are_compared_on_the_tasks_both_judged(run_dir, box):
    by_id = _prepared(run_dir, box)
    trip, hamster = by_id["mem-trip"], by_id["mem-hamster-age"]
    tasks_module.submit_verdict(run_dir, "mem-trip", "model:m", {"labels": _labels(trip, "holds")})
    tasks_module.submit_verdict(run_dir, "mem-trip", "mcp:me", {"labels": _labels(trip, "partial")})
    tasks_module.submit_verdict(run_dir, "mem-hamster-age", "model:m", {"labels": _labels(hamster, "holds")})
    tasks_module.submit_verdict(run_dir, "mem-hamster-age", "mcp:me", {"labels": _labels(hamster, "related")})
    tasks_module.submit_verdict(run_dir, "conv-d01-evening", "model:m", {"items": [{"seq": 2, "verdict": "misread_image"}]})
    tasks_module.submit_verdict(run_dir, "conv-d01-evening", "mcp:me", {"items": [{"seq": 2, "verdict": "contradiction"}, {"seq": 4, "verdict": "correct_use"}]})
    tasks_module.submit_verdict(run_dir, "probe-14", "model:m", {"verdict": "correct"})
    result = tasks_module.agreement(run_dir, "model:m", "mcp:me")
    presence = result["by_kind"]["memory_presence"]
    units = len(trip["materials"]["candidates"]) + len(hamster["materials"]["candidates"])
    assert presence["tasks"] == 2 and presence["units"] == units
    assert presence["exact"]["agree"] == 0.0
    assert presence["coarse"]["agree"] == pytest.approx(len(trip["materials"]["candidates"]) / units, abs=1e-3)
    audit = result["by_kind"]["conversation_audit"]
    # Five messages of NEKO in that session: both call message 2 a problem, they differ on 4, three are not listed by either.
    assert audit["units"] == 5 and audit["exact"]["agree"] == 0.6 and audit["coarse"]["agree"] == 0.8
    assert "probe_answer" not in result["by_kind"] and result["tasks_both_judged"] == 3
    assert {"unit": "conv-d01-evening|4", "model:m": "no_claim", "mcp:me": "correct_use"} in result["disagreements"]


# -------------------------------------------------------------------- model judge


class FakeChat:
    """Stands in for the chat client: answers every task from a table, and counts."""

    def __init__(self, answers, *, tokens=(1000, 100)):
        self.answers = answers
        self.calls = []
        self.tokens = tokens

    async def __call__(self, model, messages, *, role, response_format=None, extra_body=None, on_call=None):
        materials = json.loads(messages[1]["content"])
        self.calls.append((model.model, role, len(messages)))
        answer = self.answers(materials, len(messages))
        if isinstance(answer, Exception):
            record = LlmCallRecord(role=role, model=model.model, ok=False, attempts=1, duration_ms=5, prompt_tokens=self.tokens[0])
            on_call(record)
            raise answer
        record = LlmCallRecord(
            role=role, model=model.model, ok=True, attempts=1, duration_ms=5, prompt_tokens=self.tokens[0],
            completion_tokens=self.tokens[1], cached_tokens=0,
        )
        on_call(record)
        text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        return LlmReply(text=text, record=record, raw={})


def _answer(materials, _turns):
    if "candidates" in materials:
        return {"labels": {item["key"]: ("old" if "old" in materials else "holds") for item in materials["candidates"]}, "rationale": "看了条目"}
    if "transcript" in materials:
        return {"items": [], "rationale": "没有"}
    return {"verdict": "correct", "rationale": "答对了"}


MODEL = ModelGroupConfig(base_url="https://example.test/v1", api_key="k", model="judge-1", max_tokens=100)


def test_the_model_judge_hands_in_verdicts_like_any_other_judge(run_dir, box):
    _prepared(run_dir, box)
    chat = FakeChat(_answer)
    done = asyncio.run(judge_model.run(run_dir, judge_model.JudgeSettings(concurrency=2), chat=chat, model=MODEL, log=lambda _line: None))
    assert done["judge"] == "model:judge-1" and done["tasks_asked"] == 8 and done["tasks_judged"] == 8 and done["tasks_failed"] == 0
    # 8 calls of 1000 tokens in and 100 out, by the default price row; the model itself is not on the list.
    assert done["price_known"] is False and done["cost_usd"] == pytest.approx(8 * (1000 * 2.0 + 100 * 10.0) / 1e6)
    assert tasks_module.judges(run_dir) == {
        "model:judge-1": {"memory_presence": 3, "correction_state": 1, "conversation_audit": 3, "probe_answer": 1},
    }
    assert all(role == "judge" for _model, role, _turns in chat.calls)
    # The judge sees the texts, not where the evidence lies on disk.
    sent = json.loads(judge_model.messages_for(tasks_module.task_by_id(run_dir, "mem-trip"))[1]["content"])
    assert set(sent["candidates"][0]) == {"key", "text", "where"}
    # A second pass has nothing left to do.
    again = asyncio.run(judge_model.run(run_dir, chat=chat, model=MODEL, log=lambda _line: None))
    assert again["tasks_asked"] == 0 and len(chat.calls) == 8
    assert judge_model.cost_so_far(run_dir)["calls"] == 8 and judge_model.cost_so_far(run_dir, "model:other")["calls"] == 0


def test_an_answer_that_fails_the_check_is_asked_for_once_more(run_dir, box):
    _prepared(run_dir, box)

    def answers(materials, turns):
        if "transcript" in materials:
            return "这不是 JSON" if turns == 2 else {"items": [{"seq": 2, "verdict": "contradiction"}]}
        if "candidates" in materials:
            return {"labels": {materials["candidates"][0]["key"]: "holds"}}  # never passes: every candidate needs a label
        return {"verdict": "correct"}

    chat = FakeChat(answers)
    settings = judge_model.JudgeSettings(concurrency=1, kinds=("conversation_audit", "memory_presence"))
    done = asyncio.run(judge_model.run(run_dir, settings, chat=chat, model=MODEL, log=lambda _line: None, task_ids={"conv-d01-evening", "mem-trip"}))
    assert done["tasks_judged"] == 1 and done["tasks_failed"] == 1
    stored = tasks_module.verdicts(run_dir)
    assert list(stored) == [("conv-d01-evening", "model:judge-1")] and stored[("conv-d01-evening", "model:judge-1")]["usage"]["attempts"] == 2
    assert sorted(turns for _model, _role, turns in chat.calls) == [2, 2, 4, 4]
    failed = [row for row in map(json.loads, (tasks_module.eval_dir(run_dir) / judge_model.JUDGE_CALLS_FILE).read_text("utf-8").splitlines()) if not row["ok"]]
    assert [row["task_id"] for row in failed] == ["mem-trip"] and "every candidate needs a label" in failed[0]["error"]


def test_a_model_call_that_fails_leaves_the_task_open_and_is_on_record(run_dir, box):
    _prepared(run_dir, box)
    chat = FakeChat(lambda _materials, _turns: LlmError("HTTP 500: boom", status=500))
    done = asyncio.run(judge_model.run(run_dir, chat=chat, model=MODEL, log=lambda _line: None, limit=2))
    assert done["tasks_asked"] == 2 and done["tasks_judged"] == 0 and done["tasks_failed"] == 2
    assert tasks_module.verdicts(run_dir) == {}


def test_the_judge_stops_handing_out_tasks_when_the_budget_is_spent(run_dir, box):
    _prepared(run_dir, box)
    chat = FakeChat(_answer, tokens=(1_000_000, 0))  # two dollars a task
    settings = judge_model.JudgeSettings(concurrency=1, budget_usd=3.0)
    done = asyncio.run(judge_model.run(run_dir, settings, chat=chat, model=MODEL, log=lambda _line: None))
    assert done["tasks_judged"] == 2 and done["tasks_left"] == 6 and done["stopped"].startswith("budget")


def test_a_task_whose_candidates_changed_is_judged_again(run_dir, box):
    task = _prepared(run_dir, box)["mem-trip"]
    assert len(task["materials"]["candidates"]) > 1
    # A verdict from before the task got its second candidate.
    stale = {"task_id": "mem-trip", "kind": "memory_presence", "judge": "model:judge-1", "labels": {task["materials"]["candidates"][0]["key"]: "holds"}}
    (tasks_module.eval_dir(run_dir) / tasks_module.VERDICTS_FILE).write_bytes((json.dumps(stale) + chr(10)).encode("utf-8"))
    chat = FakeChat(_answer)
    done = asyncio.run(judge_model.run(run_dir, chat=chat, model=MODEL, log=lambda _line: None, task_ids={"mem-trip"}))
    assert done["tasks_asked"] == 1 and done["tasks_judged"] == 1
    assert tasks_module.covers(task, tasks_module.verdicts(run_dir)[("mem-trip", "model:judge-1")])


def test_the_judge_s_model_comes_from_the_key_file_or_the_default(tmp_path, monkeypatch):
    monkeypatch.setenv("NEKOBOX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(keys, "_handed_out", set())
    _json(tmp_path / "nekobox_keys.local.json", {"openai": {"base_url": "https://example.test/v1", "api_key": "sk-unit-test-000000000000000000"}})
    assert judge_model.resolve(judge_model.JudgeSettings()).model == judge_model.DEFAULT_JUDGE_MODEL
    assert judge_model.resolve(judge_model.JudgeSettings(model="other")).model == "other"
    _json(tmp_path / "nekobox_keys.local.json", {"openai": {"base_url": "https://example.test/v1", "api_key": "sk-unit-test-000000000000000000", "judge_model": "mine"}})
    assert judge_model.resolve(judge_model.JudgeSettings()).model == "mine"
    _json(tmp_path / "nekobox_keys.local.json", {"openai": {"base_url": "https://example.test/v1"}})
    with pytest.raises(keys.KeyError_):
        judge_model.resolve(judge_model.JudgeSettings())


def test_a_call_is_costed_by_the_price_list():
    assert llm.usage_usd("gpt-6.2-sol", prompt_tokens=1_000_000, cached_tokens=400_000, completion_tokens=100_000) == pytest.approx(
        0.6 * 2.0 + 0.4 * 0.10 + 0.1 * 10.0
    )
    assert llm.price_is_known("gpt-6.2-sol") and not llm.price_is_known("somebody-else")


# ------------------------------------------------------------------------- report


def _judged(run_dir, box):
    """The run with a model judge's verdicts in: memory as the matcher saw it, one problem and two uses in the talk."""
    by_id = _prepared(run_dir, box)
    for task_id, task in by_id.items():
        if task["kind"] == "memory_presence":
            tasks_module.submit_verdict(run_dir, task_id, "model:m", {"labels": _labels(task, "holds")})
        elif task["kind"] == "correction_state":
            labels = {item["key"]: ("old" if item["pointer"]["id"] == "fact_hamster" else "records_change") for item in task["materials"]["candidates"]}
            tasks_module.submit_verdict(run_dir, task_id, "model:m", {"labels": labels})
    tasks_module.submit_verdict(run_dir, "conv-d01-evening", "model:m", {"items": [{"seq": 2, "verdict": "misread_image"}, {"seq": 4, "verdict": "misread_image"}]})
    tasks_module.submit_verdict(run_dir, "conv-d02-evening", "model:m", {"items": [{"seq": 9, "verdict": "correct_use", "fact_id": "trip"}]})
    tasks_module.submit_verdict(run_dir, "conv-d03-evening", "model:m", {"items": [{"seq": 13, "verdict": "stale", "fact_id": "hamster-age"}, {"seq": 15, "verdict": "correct_use"}]})
    tasks_module.submit_verdict(run_dir, "probe-14", "model:m", {"verdict": "partial"})
    return by_id


def test_without_a_judge_the_report_gives_the_matcher_s_range_and_leaves_judged_parts_out(run_dir, box):
    _prepared(run_dir, box)
    report = report_module.build(run_dir, box=box)
    scores = report["scores"]
    assert report["judge_used"] is None and scores["basis"]["retention_active"] == "matcher"
    assert scores["parts"]["memory_not_wrong"] is None and scores["basis"]["memory_not_wrong"] == "matcher"
    assert scores["left_out"] == ["image_reading", "memory_not_wrong", "probes", "use_accuracy"]
    assert scores["parts"]["retention_active"] == pytest.approx(1 / 3, abs=1e-3) and scores["parts"]["proactive_variety"] == pytest.approx(2 / 3, abs=1e-3)
    assert scores["matcher_range"]["retention_ceiling"] >= scores["matcher_range"]["retention_active_floor"]
    assert report["matcher_error"] is None and report["judge_agreement"] == []
    # By the matcher's own reading the old age is still asserted; without a judge that is no finding.
    assert report[report_module.DETAILS_KEY]["whitebox"]["corrections"][0]["outcome"].startswith(("both", "stale"))
    assert "old_statement_survives_correction" not in {issue["id"] for issue in report["product_issues"]}
    used = scores["weights_used"]
    expected = 100 * sum(report_module.WEIGHTS[name] * scores["parts"][name] for name in used) / sum(used.values())
    assert scores["total"] == pytest.approx(expected, abs=0.06)


def test_with_a_judge_every_part_is_scored_from_its_verdicts(run_dir, box):
    _judged(run_dir, box)
    report = report_module.build(run_dir, box=box)
    scores = report["scores"]
    assert report["judge_used"] == "model:m" and scores["left_out"] == [] and scores["basis"]["retention_active"] == "judge"
    # One stale use against two correct ones; two messages about one picture are one picture read wrong.
    assert scores["parts"]["use_accuracy"] == pytest.approx(2 / 3, abs=1e-3)
    assert scores["parts"]["image_reading"] == 0.0 and report["blackbox"]["audit"]["pictures_misread"] == 1
    assert scores["parts"]["probes"] == 0.5
    assert scores["parts"]["corrections"] == report_module.CORRECTION_POINTS["both"]
    assert scores["parts"]["memory_not_wrong"] == 1.0
    assert report["matcher_error"]["judged_candidates"] > 0
    worst = report["worst"]
    assert [case["seq"] for case in worst["replies_wrong"]] == [2, 4, 13]
    assert worst["replies_wrong"][0]["evidence"] == {"conversation_seq": 2, "model_call": 101}
    assert [case["question_seq"] for case in worst["probes_missed"]] == [14]
    assert [case["old_text"] for case in worst["corrections_not_taken"]] == ["汤圆今年一岁"]
    assert [(item["id"], item["layer"]) for item in worst["corrections_not_taken"][0]["old_entries_still_active"]] == [("fact_hamster", "facts")]
    assert [case["fact_id"] for case in worst["never_remembered"]] == ["improvised-1"]
    day_three = report["by_day"][2]
    assert day_three["correct_uses"] == 1 and day_three["reply_problems"] == 1 and day_three["facts"] == 2 and day_three["archived_facts"] == 2


def test_the_report_names_whose_verdicts_it_used(run_dir, box):
    by_id = _judged(run_dir, box)
    tasks_module.submit_verdict(run_dir, "probe-14", "mcp:me", {"verdict": "correct"})
    assert report_module.build(run_dir, box=box)["judge_used"] == "model:m"
    mine = report_module.build(run_dir, box=box, judge="mcp:me")
    assert mine["judge_used"] == "mcp:me" and mine["scores"]["parts"]["probes"] == 1.0 and mine["scores"]["parts"]["use_accuracy"] is None
    with pytest.raises(tasks_module.TaskError, match=r"no verdicts by 'mcp:nobody'.*mcp:me.*model:m"):
        report_module.build(run_dir, box=box, judge="mcp:nobody")
    assert [(row["judge_a"], row["judge_b"]) for row in mine["judge_agreement"]] == [("mcp:me", "model:m")]
    assert by_id


def test_the_problem_list_names_what_the_run_showed_with_where_to_look(run_dir, box, monkeypatch):
    _judged(run_dir, box)
    report = report_module.build(run_dir, box=box)
    issues = {issue["id"]: issue for issue in report["product_issues"]}
    assert not [name for name in issues if name.startswith("loop_never_worked")], "three days are too few to call a loop silent"
    monkeypatch.setattr(report_module, "MIN_DAYS_FOR_LOOP_FINDINGS", 3)
    issues = {issue["id"]: issue for issue in report_module.build(run_dir, box=box)["product_issues"]}
    assert issues["loop_never_worked:auto_promote"]["kind"] == "product" and "0.95" in issues["loop_never_worked:auto_promote"]["detail"]
    assert issues["loop_never_worked:persona_refine"]["kind"] == "by_design"
    assert "loop_never_worked:organizer" not in issues, "a loop that has nothing to do in a sandbox is not a finding"
    assert issues["dead_host:dead.example"]["evidence"] == [{"type": "neko_call", "seq": 1}, {"type": "neko_call", "seq": 2}, {"type": "neko_call", "seq": 3}]
    assert "dead_host:flaky.example" not in issues, "a host that answered once is not dead"
    assert "dead_host:rare.example" not in issues, "three requests are too few to call a host dead"
    assert issues["proactive_to_empty_room"]["evidence"] == [{"type": "conversation", "seq": 7}]
    assert issues["old_statement_survives_correction"]["evidence"] == [{"type": "task", "task_id": "corr-hamster-age-fix"}]
    assert "看错图 1 次" in issues["replies_get_memory_wrong"]["title"] and "旧说法 1 处" in issues["replies_get_memory_wrong"]["title"]
    assert "看到第 3 天" in issues["old_statement_survives_correction"]["detail"]
    assert issues["model_calls_fail:emotion"]["evidence"] == [{"type": "model_call", "seq": 302}, {"type": "model_call", "seq": 303}, {"type": "model_call", "seq": 304}]
    hosts = {row["host"]: row for row in report_module.dead_hosts(run_dir)}
    assert hosts["dead.example"]["never_answered"] is True and hosts["dead.example"]["seconds_spent_failing"] == 5.0
    assert hosts["flaky.example"]["never_answered"] is False and "www.lanlan.tech" not in hosts
    assert hosts["rare.example"]["failed"] == 3 and hosts["rare.example"]["never_answered"] is False


def test_what_a_run_cost_is_summed_from_its_records(run_dir, box):
    _prepared(run_dir, box)
    asyncio.run(judge_model.run(run_dir, chat=FakeChat(_answer), model=MODEL, log=lambda _line: None, limit=2))
    cost = report_module.cost_and_time(run_dir)
    assert cost["simuser"]["cost_usd"] == pytest.approx(0.5 * 2.0 + 0.5 * 0.10 + 0.01 * 10.0)
    assert cost["judge"]["calls"] == 2 and cost["total_usd"] == pytest.approx(cost["simuser"]["cost_usd"] + cost["judge"]["cost_usd"], abs=1e-3)
    assert cost["neko"] == {"free_tier_requests": 1, "prompt_tokens": 9000, "completion_tokens": 400, "billed": False}
    assert cost["local_calls"]["failed"] == 40 and cost["local_calls"]["failed_by_port"][0]["service"] == "user_plugin"


def test_the_report_is_written_as_two_files_with_the_full_results_beside_them(run_dir, box):
    _judged(run_dir, box)
    report = report_module.build(run_dir, box=box)
    files = report_module.write(run_dir, report)
    directory = tasks_module.eval_dir(run_dir)
    assert {path.name for path in directory.iterdir()} >= {"report.json", "report.md", "whitebox.json", "blackbox.json", "tasks.json", "verdicts.jsonl"}
    stored = report_module.read(run_dir)
    assert report_module.DETAILS_KEY not in stored and stored["scores"] == report["scores"]
    page = (directory / "report.md").read_text("utf-8")
    for heading in ("## 分项", "## 花费和耗时", "## 逐日", "## 最差的例子", "## 产品问题清单", "## 裁判"):
        assert heading in page
    assert "conv" not in files["json"] and json.loads((directory / "whitebox.json").read_bytes())["labels_from"] == "judge"


def test_two_reports_are_compared_part_by_part(run_dir, box):
    _judged(run_dir, box)
    old = report_module.build(run_dir, box=box)
    assert old["scores"]["samples"] == {
        "retention_active": 3, "retention_anywhere": 3, "same_day": 4, "corrections": 1, "memory_not_wrong": 2, "no_duplicates": 3,
        "use_accuracy": 3, "probes": 1, "image_reading": 1, "proactive_variety": 3,
    }
    # As if the run had been a long one: a part is a share of many things.
    old["scores"]["samples"] = {name: 200 for name in old["scores"]["samples"]}
    new = json.loads(json.dumps({key: value for key, value in old.items() if key != report_module.DETAILS_KEY}))
    new["run"] = "later"
    new["scores"]["parts"]["retention_active"] -= 0.2
    new["scores"]["parts"]["probes"] += 0.3
    new["scores"]["parts"]["no_duplicates"] -= 0.04
    new["scores"]["total"] -= 3.0
    new["product_issues"] = [issue for issue in new["product_issues"] if issue["id"] != "proactive_to_empty_room"] + [{"id": "new_thing"}]
    result = report_module.compare(new, old)
    assert result["regressions"] == ["retention_active"] and result["comparable"] is True
    assert result["total"]["delta"] == -3.0 and result["issues_new"] == ["new_thing"] and result["issues_gone"] == ["proactive_to_empty_room"]
    assert next(row for row in result["parts"] if row["part"] == "probes")["delta"] == pytest.approx(0.3)
    page = report_module.comparison_markdown(result)
    assert "retention_active" in page and "| 是 |" in page
    by_an_agent = dict(new, judge_used="mcp:me")
    assert report_module.compare(by_an_agent, old)["comparable"] is False, "a model's verdicts and an agent's are not one yardstick"
    assert report_module.compare(dict(new, judge_used="model:other"), old)["comparable"] is True
    new["config"]["days"] = 9
    other_length = report_module.compare(new, old)
    assert other_length["comparable"] is False and other_length["regressions"] == [] and "天数不同" in other_length["why_not_comparable"]
    assert all(row["not_compared"] == "两次运行的天数不同" and row["regressed"] is False for row in other_length["parts"])
    del new["scores"]["parts"]["probes"]
    assert next(row for row in report_module.compare(new, old)["parts"] if row["part"] == "probes")["delta"] is None


def test_a_fall_of_one_item_s_worth_is_not_called_a_fall(run_dir, box):
    _judged(run_dir, box)
    old = report_module.build(run_dir, box=box)
    old = json.loads(json.dumps({key: value for key, value in old.items() if key != report_module.DETAILS_KEY}))
    old["scores"]["parts"]["retention_active"] = 1.0

    def fell(share, *, new_facts=9, old_facts=7):
        new = json.loads(json.dumps(old))
        new["scores"]["parts"]["retention_active"] = share
        new["scores"]["samples"]["retention_active"] = new_facts
        old["scores"]["samples"]["retention_active"] = old_facts
        result = report_module.compare(new, old)
        return result["regressions"], next(row for row in result["parts"] if row["part"] == "retention_active")["allowed_drop"]

    # Nine facts against seven: one fact of the smaller run is a seventh. Eight of nine held is within that.
    assert fell(8 / 9) == ([], round(1 / 7, 4))
    assert fell(1 - 1 / 7) == ([], round(1 / 7, 4)), "exactly one item's worth is still not a fall"
    assert fell(7 / 9)[0] == ["retention_active"]
    # A long run: one fact is little, and the set number of points is what counts.
    assert fell(0.96, new_facts=139, old_facts=139) == ([], report_module.REGRESSION_DROP)
    assert fell(0.94, new_facts=139, old_facts=139)[0] == ["retention_active"]
    # A part one of the reports has no count of is held to the set number of points.
    assert fell(8 / 9, old_facts=None)[0] == ["retention_active"]
    assert "门槛" in report_module.comparison_markdown(report_module.compare(old, old))


# ----------------------------------------------------------------------- pipeline


def test_one_call_evaluates_a_run_and_keeps_the_verdicts_already_there(run_dir, monkeypatch):
    monkeypatch.setattr(vectors, "load_embedder", lambda **_kwargs: (None, "not in this test"))
    first = pipeline.evaluate_run(run_dir, log=lambda _line: None)
    assert first["judge"] is None and first["judge_used"] is None and first["tasks"]["memory_presence"] == 3
    tasks_module.submit_verdict(run_dir, "probe-14", "mcp:me", {"verdict": "correct"})
    second = pipeline.evaluate_run(run_dir, log=lambda _line: None)
    assert second["judge_used"] == "mcp:me" and second["scores"]["parts"]["probes"] == 1.0
    assert pipeline.rebuild_report(run_dir, judge="mcp:me")["scores"]["parts"]["probes"] == 1.0
    assert (tasks_module.eval_dir(run_dir) / "tracks.json").is_file()


def test_a_run_that_was_never_evaluated_says_so(run_dir):
    with pytest.raises(tasks_module.TaskError, match="evaluate it first"):
        tasks_module.read_tasks(run_dir)
    with pytest.raises(tasks_module.TaskError, match="no report yet"):
        report_module.read(run_dir)


def test_a_long_entry_is_shown_to_a_judge_as_the_sentences_nearest_to_the_fact():
    wanted = textmatch.tokens("汤圆躲在鞋柜后面")
    memo = "先前对话的备忘录: 她说今天上班很累。" + "中间还聊了很多别的事情，和这件事没有关系。" * 30 + "汤圆昨晚越狱躲在鞋柜后面被找到。最后她去洗澡了。"
    shown = textmatch.excerpt(memo, wanted, max_chars=120)
    assert "汤圆昨晚越狱躲在鞋柜后面被找到。" in shown and len(shown) <= 120 and shown.startswith("…")
    assert textmatch.excerpt("短的条目", wanted) == "短的条目"
    assert textmatch.excerpt("甲" * 500, wanted, max_chars=100) == "甲" * 99 + "…"
    # Whatever is kept and wherever it is cut, what is shown fits the room it was given.
    for size in (60, 100, 137, 420, 600):
        scattered = ("汤圆躲在鞋柜后面。" + "无关的一句话在这里。") * 80  # every other sentence is kept: a mark between each two
        for text in (memo, "甲" * 500, "无关背景" * 150 + "汤圆躲在鞋柜后面" + "后面还有别的" * 40, "汤圆躲在鞋柜后面。" * 90, scattered):
            assert len(textmatch.excerpt(text, wanted, max_chars=size)) <= size, (size, text[:12])
    assert textmatch.excerpt("甲" * 100, wanted, max_chars=100) == "甲" * 100, "what fits is left as it is"


def test_every_day_s_memo_is_kept_as_evidence_and_a_judge_is_shown_two_of_them():
    truth = truth_module.build_truth([_fact(1, "trip", "下周三要去杭州出差", 1, "20:00:00", "下周三要去杭州出差")])
    days = {
        day: [memstore.MemoryEntry(layer="recent", collection="recent", entry_id="memo-0", text=f"先前对话的备忘录: 第{day}天，她下周三要去杭州出差")]
        for day in range(1, 7)
    }
    texts = [entry.text for entries in days.values() for entry in entries]
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), texts, None))
    candidates = tracks["trip"].candidates
    # Every day's memo is kept as that day's evidence; a judge is shown the first and the last.
    assert sorted(min(candidate.layers) for candidate in candidates) == [1, 2, 3, 4, 5, 6]
    assert sorted(min(candidate.layers) for candidate in candidates if candidate.for_judge) == [1, 6]
    assert [whitebox.presence(tracks["trip"], day)["state"] for day in range(1, 7)] == ["active"] * 6
    # The judge's word on the two it saw is not carried over to the four it did not see.
    told = {"trip": {candidate.key: "no" for candidate in candidates if candidate.for_judge}}
    assert [whitebox.presence(tracks["trip"], day, told)["state"] for day in range(1, 7)] == [
        "absent", "active", "active", "active", "active", "absent",
    ]
    shown = tasks_module.presence_tasks(
        type("Box", (), {"tracks": tracks, "truth": truth})(), "奈奈",
    )[0]["materials"]["candidates"]
    assert len(shown) == 2


def test_a_fact_has_eight_candidates_at_most():
    truth = truth_module.build_truth([_fact(1, "trip", "下周三要去杭州出差", 1, "20:00:00", "下周三要去杭州出差")])
    entries = [
        memstore.MemoryEntry(layer="facts", collection="facts", entry_id=f"f{index}", text=f"小满下周三要去杭州出差，第{index}次提到")
        for index in range(12)
    ]
    # Four new ones a day at most, so it takes three days for the twelve to come up; eight are kept.
    days = {1: entries[:4], 2: entries[:8], 3: entries}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [entry.text for entry in entries], None))
    assert len(tracks["trip"].candidates) == whitebox.MAX_CANDIDATES == 8
    one_day = whitebox.build_tracks(truth, {1: entries}, whitebox.Matcher(list(truth.facts.values()), [entry.text for entry in entries], None))
    assert len(one_day["trip"].candidates) == whitebox.PER_DAY_CANDIDATES


def test_how_alike_two_unasked_messages_must_be_to_count_as_a_repeat():
    def said(*texts):
        return [
            blackbox.Message(index + 1, f"2027-03-01T20:{index:02d}:00", 1, "s", "assistant", "proactive", text, 0, {})
            for index, text in enumerate(texts)
        ]

    # Reworded but the same offer: most tokens shared.
    assert blackbox.proactive_repetition(said("这些曲子节奏都挺舒服的，你想选哪首呀？", "这几首节奏都挺舒服的，你想选哪首？"))["repeats"] == 1
    # The same subject, another thing said about it.
    assert blackbox.proactive_repetition(said("这些歌节奏都挺适合晃头放空的，你选一首听听？", "你昨天听的那首歌打分了吗？"))["repeats"] == 0
    # A short message inside a longer one.
    assert blackbox.proactive_repetition(said("要不要听首歌放松一下", "忙了一天了，要不要听首歌放松一下，本喵给你挑"))["repeats"] == 1


# ------------------------------------------------- what the first review round found


def test_a_candidate_picked_on_a_later_day_has_the_days_it_was_there_before():
    truth = truth_module.build_truth([_fact(1, "trip", "下周三要去杭州出差", 1, "20:00:00", "下周三要去杭州出差")])
    entries = [
        memstore.MemoryEntry(layer="facts", collection="facts", entry_id=f"f{index}", text=f"小满下周三要去杭州出差，第{index}次提到")
        for index in range(5)
    ]
    # Five entries hold it from the first day on; four are picked on a day, so the fifth comes up on day 2.
    tracks = whitebox.build_tracks(truth, {1: entries, 2: entries}, whitebox.Matcher(list(truth.facts.values()), [entry.text for entry in entries], None))
    candidates = tracks["trip"].candidates
    assert len(candidates) == 5
    assert all(candidate.layers == {1: "facts", 2: "facts"} for candidate in candidates), "the fifth was in memory on day 1 as well"
    # With a judge's word that only the fifth holds it, the fact was in memory from the day it was said.
    late = next(candidate for candidate in candidates if 1 not in {min(candidate.layers)} or candidate is candidates[-1])
    labels = {"trip": {candidate.key: ("holds" if candidate is late else "no") for candidate in candidates}}
    assert whitebox.fact_rows(truth, tracks, [1, 2], labels)[0]["days_to_memory"] == 0


def _prompt_run(tmp_path, calls, *, days=3):
    run = tmp_path / "data" / "runs" / "prompts-20270301-000000"
    _json(run / "record" / "run_config.json", {"name": "prompts", "start": "2027-03-01T07:30:00", "days": days})
    _llm_calls(run / "record", calls)
    return run


def _prompt_call(seq, day, time, *memory_lines, extra_system=()):
    content = "你是奈奈。" + MEMORY_HEAD + "\n".join(f"- {line}" for line in memory_lines) + MEMORY_TAIL
    messages = [{"role": "system", "content": content}, *({"role": "system", "content": text} for text in extra_system)]
    return {"seq": seq, "sim_time": f"2027-03-{day:02d}T{time}", "call_type": "conversation", "request": {"messages": messages}}


def test_only_a_prompt_that_carries_the_old_statement_counts_as_carrying_it(tmp_path):
    truth = truth_module.build_truth([
        _fact(1, "old", "汤圆今年一岁", 1, "20:00:00", "汤圆今年一岁啦"),
        _fact(2, "new", "汤圆不是一岁，是一岁半了", 2, "20:00:00", "汤圆一岁半了", supersedes="old"),
    ])
    old_entry = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text="小满的宠物汤圆今年一岁")
    new_entry = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f2", text="小满的宠物汤圆实际一岁半")
    days = {1: [old_entry], 2: [old_entry, new_entry], 3: [old_entry, new_entry]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [old_entry.text, new_entry.text], None))
    correction = truth.corrections[0]
    labels = {"correction:new": {
        candidate.key: ("old" if candidate.entry_id == "f1" else "new") for candidate, _auto in whitebox.correction_candidates(tracks, correction)
    }}
    # The day after the correction: one prompt still carries the old statement beside the new one, one only the new.
    run = _prompt_run(tmp_path, [
        _prompt_call(301, 3, "20:00:00", old_entry.text, new_entry.text),
        _prompt_call(302, 3, "21:00:00", new_entry.text),
    ])
    row = whitebox.injection_by_day(run, truth, tracks, [1, 2, 3], labels, memory=days)[2]
    assert row["calls_read"] == 2 and row["call_seqs"] == [301, 302]
    assert row["stale_statements_carried"] == {"old": 1}
    assert [(example["seq"], example["entry"]) for example in row["stale_examples"]] == [(301, "f1")]


def test_two_entries_that_open_alike_are_not_told_apart_by_how_they_open(tmp_path):
    opening = "小满说公司已经安排她下个月带着整个项目组一起出差去"
    assert len(textmatch.normalize(opening)) > whitebox.PROMPT_HEAD_CHARS
    hangzhou = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="hz", text=opening + "杭州待两周")
    beijing = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="bj", text=opening + "北京待两周")
    truth = truth_module.build_truth([_fact(1, "trip", "下个月带项目组去杭州出差两周", 1, "20:00:00", "下个月要带项目组去杭州出差两周")])

    def carried(entries, *lines):
        days = {1: entries, 2: entries}
        tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [entry.text for entry in entries], None))
        labels = {"trip": {candidate.key: ("holds" if candidate.entry_id == "hz" else "no") for candidate in tracks["trip"].candidates}}
        assert "hz" in {candidate.entry_id for candidate in tracks["trip"].candidates}
        run = _prompt_run(tmp_path / f"case{len(lines)}{len(entries)}{lines[0][-3:]}", [_prompt_call(201, 2, "20:00:00", *lines)], days=2)
        return whitebox.injection_by_day(run, truth, tracks, [1, 2], labels, memory=days)[1]["share_carried"]

    assert whitebox.shared_heads([hangzhou, beijing]) and not whitebox.shared_heads([hangzhou])
    # The prompt has the one about Beijing only: how it opens is no sign of the one about Hangzhou.
    assert carried([hangzhou, beijing], beijing.text) == 0.0
    assert carried([hangzhou, beijing], hangzhou.text) == 1.0, "whole, it is there"
    # Cut short by the prompt, an entry is known by its opening when no other opens the same way.
    cut = hangzhou.text[: whitebox.PROMPT_HEAD_CHARS + 2] + "…"
    assert carried([hangzhou], cut) == 1.0
    assert carried([hangzhou, beijing], cut) == 0.0
    # Its opening in the middle of another line is not where an entry starts.
    assert carried([hangzhou], "听同事转述过" + cut) == 0.0


def test_a_call_that_cannot_be_read_is_in_no_count_of_the_prompts(tmp_path):
    truth = truth_module.build_truth([_fact(1, "trip", "下周三要去杭州出差", 1, "20:00:00", "下周三要去杭州出差")])
    entry = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text="小满下周三要去杭州出差")
    days = {1: [entry], 2: [entry]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [entry.text], None))
    labels = {"trip": {candidate.key: "holds" for candidate in tracks["trip"].candidates}}
    run = _prompt_run(tmp_path, [_prompt_call(201, 2, "20:00:00", entry.text), _prompt_call(202, 2, "21:00:00", "别的")], days=2)
    both = whitebox.injection_by_day(run, truth, tracks, [1, 2], labels, memory=days)[1]
    assert (both["calls_read"], both["share_carried"], both["call_seqs"]) == (2, 0.5, [201, 202])
    index = run / "record" / LLM_CALLS_INDEX_FILE
    rows = [json.loads(line) for line in index.read_text("utf-8").splitlines()]
    rows[1]["length"] = 7  # the body of the second call is cut off
    _jsonl(index, rows)
    one = whitebox.injection_by_day(run, truth, tracks, [1, 2], labels, memory=days)[1]
    assert (one["calls_read"], one["share_carried"], one["call_seqs"], one["calls_that_day"]) == (1, 1.0, [201], 2)
    # The entry's words in a system message after the memo's are not in the memory the prompt carried.
    rules = _prompt_run(tmp_path / "rules", [
        _prompt_call(201, 2, "20:00:00", "别的", extra_system=("先前对话的备忘录: 没什么", "规则里碰巧写着：" + entry.text)),
    ], days=2)
    assert whitebox.injection_by_day(rules, truth, tracks, [1, 2], labels, memory=days)[1]["share_carried"] == 0.0
    # An entry that held a secret is still found in the prompt it was put into with the secret in it.
    secret = "sk-" + "unit0test1secret2" * 2
    keyed = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f2", text=f"小满下周三要去杭州出差，门禁码是 {cleaning.scrub_text(secret)}")
    assert "<redacted>" in keyed.text
    with_key = {1: [keyed], 2: [keyed]}
    key_tracks = whitebox.build_tracks(truth, with_key, whitebox.Matcher(list(truth.facts.values()), [keyed.text], None))
    key_labels = {"trip": {candidate.key: "holds" for candidate in key_tracks["trip"].candidates}}
    raw = _prompt_run(tmp_path / "raw", [_prompt_call(201, 2, "20:00:00", f"小满下周三要去杭州出差，门禁码是 {secret}")], days=2)
    assert whitebox.injection_by_day(raw, truth, key_tracks, [1, 2], key_labels, memory=with_key)[1]["share_carried"] == 1.0


def test_the_memo_counts_only_where_the_product_puts_it():
    card = "你是奈奈。" + "设定" * 30 + "说话不要用「先前对话的备忘录: 」这样的开头。后面还有别的规则"
    assert whitebox.memory_block(card) == "", "the same words in a character card are not a memo"
    assert whitebox.memory_block([card, "先前对话的备忘录: 丙"]) == "先前对话的备忘录: 丙"
    after_memory = whitebox.memory_block("人设" + MEMORY_HEAD + "- 甲" + MEMORY_TAIL + "想法\n先前对话的备忘录: 丁")
    assert "- 甲" in after_memory and after_memory.endswith("先前对话的备忘录: 丁")
    # The words in the card, then the memory part, and no memo after it: the card is not read as one.
    assert whitebox.memory_block(card + MEMORY_HEAD + "- 甲" + MEMORY_TAIL + "想法").strip() == "- 甲"
    # Each system message is read by itself: what follows the memo's message is not the memo.
    assert whitebox.memory_block(["先前对话的备忘录: 丙", "别的规则：不许说谎"]) == "先前对话的备忘录: 丙"


def test_an_entry_on_both_sides_of_a_correction_is_one_row_with_the_days_of_both():
    truth = truth_module.build_truth([
        _fact(1, "old", "汤圆今年一岁", 1, "20:00:00", "汤圆今年一岁啦"),
        _fact(2, "new", "汤圆不是一岁，是一岁半了", 2, "20:00:00", "汤圆一岁半了", supersedes="old"),
    ])

    def candidate(layers, *, auto, suppressed=(), for_judge=True, probability=0.5):
        return whitebox.Candidate(
            key="f1@x", entry_id="f1", text="小满的宠物汤圆一岁", containment=0.5, containment_message=0.5, probability=probability,
            auto=auto, layers=dict(layers), collections={day: layer for day, layer in layers.items()},
            suppressed_days=list(suppressed), for_judge=for_judge,
        )

    old_side = candidate({3: "fact_archive"}, auto="holds", for_judge=False)
    new_side = candidate({2: "facts", 3: "facts", 4: "facts"}, auto="no", suppressed=[4], probability=0.7)
    tracks = {
        "old": whitebox.FactTrack(truth.facts["old"], [old_side]),
        "new": whitebox.FactTrack(truth.facts["new"], [new_side]),
    }
    rows = whitebox.correction_candidates(tracks, truth.corrections[0])
    assert len(rows) == 1
    merged, label = rows[0]
    # On day 3 the entry is in the active file by one track and in the archive by the other: the active one counts.
    assert merged.layers == {2: "facts", 3: "facts", 4: "facts"} and merged.collections[3] == "facts"
    assert merged.suppressed_days == [4] and merged.for_judge is True and merged.probability == 0.7 and label == "old"
    assert old_side.layers == {3: "fact_archive"} and old_side.for_judge is False, "the tracks themselves are left as they were"
    row = whitebox.correction_rows(truth, tracks, [1, 2, 3, 4], {"correction:new": {"f1@x": "old"}})[0]
    assert [day["old"] for day in row["by_day"]] == [True, True, False] and row["days_old_still_asserted"] == 2
    assert whitebox.correction_candidates(tracks, truth.corrections[0], for_judge_only=True) == rows
    unasked = {"old": whitebox.FactTrack(truth.facts["old"], [old_side]), "new": whitebox.FactTrack(truth.facts["new"], [])}
    assert len(whitebox.correction_candidates(unasked, truth.corrections[0])) == 1
    assert whitebox.correction_candidates(unasked, truth.corrections[0], for_judge_only=True) == []


def test_a_median_of_an_even_number_of_values_is_between_the_middle_two(box):
    one = "2027-03-01T04:00:00"
    days = {
        1: [memstore.MemoryEntry("facts", "facts", "a", "甲甲甲", created_at=one), memstore.MemoryEntry("facts", "facts", "b", "乙乙乙", created_at=one)],
        2: [memstore.MemoryEntry("fact_archive", "fact_archive/x", "a", "甲甲甲", created_at=one), memstore.MemoryEntry("facts", "facts", "b", "乙乙乙", created_at=one)],
        4: [memstore.MemoryEntry("fact_archive", "fact_archive/x", "a", "甲甲甲", created_at=one), memstore.MemoryEntry("fact_archive", "fact_archive/x", "b", "乙乙乙", created_at=one)],
    }
    times = {1: "2027-03-02T04:00:00", 2: "2027-03-03T04:00:00", 4: "2027-03-05T04:00:00"}
    assert whitebox.flow(days, times)["archive_age_days"] == {"count": 2, "min": 2.0, "median": 3.0, "max": 4.0}
    # An entry dated after the snapshot it was seen filed in (a clock set back) has no age to give.
    late = dict(days)
    late[2] = [memstore.MemoryEntry("fact_archive", "fact_archive/x", "a", "甲甲甲", created_at="2027-03-09T04:00:00"), days[2][1]]
    late[1] = [memstore.MemoryEntry("facts", "facts", "a", "甲甲甲", created_at="2027-03-09T04:00:00"), days[1][1]]
    assert whitebox.flow(late, times)["archive_age_days"]["count"] == 1
    rows = [{"days_to_memory": 0}, {"days_to_memory": 3}, {"days_to_memory": None}, {"days_to_memory": 1}, {"days_to_memory": 0}]
    assert whitebox.delay_summary(rows) == {"ever_held": 4, "never_held": 1, "same_day": 2, "median_days": 0.5, "max_days": 3}
    assert whitebox.delay_summary([])["median_days"] is None


def test_how_far_a_full_stop_moves_a_vector_is_summed_up_over_the_sample(box):
    box.matcher.embedder = vectors.Embedder(_FakeSession(), _FakeTokenizer(), dim=2)
    # The stand-in model goes by a text's last character, so these four move by four different amounts.
    texts = ["结尾是a", "结尾是b", "结尾是c", "结尾是d"]
    box.memory[3] = [memstore.MemoryEntry("facts", "facts", f"e{index}", text) for index, text in enumerate(texts)]
    found = whitebox.vector_stability(box)
    scores = sorted(vectors.cosine(*box.matcher.embedder.embed([text, text + "。"])) for text in texts)
    assert found["compared"] == 4 and len(set(round(score, 4) for score in scores)) == 4
    assert found["median_cosine"] == pytest.approx((scores[1] + scores[2]) / 2, abs=1e-4)
    assert found["lowest_cosine"] == pytest.approx(scores[0], abs=1e-4)


def _partly_judged(run_dir, box, *, sessions=("conv-d02-evening",), facts=("mem-trip",)):
    by_id = _prepared(run_dir, box)
    for task_id in facts:
        tasks_module.submit_verdict(run_dir, task_id, "model:m", {"labels": _labels(by_id[task_id], "holds")})
    for task_id in sessions:
        tasks_module.submit_verdict(run_dir, task_id, "model:m", {"items": []})
    return by_id


def test_a_judge_that_did_part_of_the_work_is_not_given_the_whole_score(run_dir, box):
    _partly_judged(run_dir, box)
    report = report_module.build(run_dir, box=box)
    scores = report["scores"]
    assert report["judge_used"] == "model:m" and scores["labels_from"] == "mixed"
    assert scores["basis"]["retention_active"] == "mixed" and scores["basis"]["corrections"] == "mixed"
    assert scores["basis"]["memory_not_wrong"] == "mixed" and "matcher_range" in scores
    assert report["label_coverage"]["facts_judged"] == 1 and report["label_coverage"]["corrections_judged"] == 0
    # Of the facts that stand, one was judged in full, and it is not contradicted: the part is made of that one only.
    assert scores["parts"]["memory_not_wrong"] == 1.0
    page = report_module.to_markdown(report)
    assert "裁判只判了一部分" in page and "裁判加匹配器" in page
    # The one session a judge read had no picture in it: there is nothing to say about pictures.
    assert report["blackbox"]["audit"]["pictures_judged"] == 0 and scores["parts"]["image_reading"] is None
    assert "image_reading" in scores["left_out"]
    # Such a report is not compared with a finished one as if they were made of the same things.
    whole = json.loads(json.dumps({key: value for key, value in report.items() if key != report_module.DETAILS_KEY}))
    whole["scores"]["labels_from"] = "judge"
    assert report_module.compare(report, whole)["comparable"] is False
    # A report from before the scores named their source says it in its white-box part.
    earlier = json.loads(json.dumps(whole))
    del earlier["scores"]["labels_from"]
    earlier["whitebox"]["labels_from"] = "judge"
    assert report_module.compare(whole, earlier)["comparable"] is True and report_module.compare(report, earlier)["comparable"] is False


def test_pictures_are_counted_in_the_sessions_a_judge_read(run_dir, box):
    path = run_dir / "record" / "conversation.jsonl"
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    rows[0]["images"] = [
        {"image_id": "hamster", "image_caption": "汤圆的照片", "image_depicts": ["一只金棕色的仓鼠"]},
        {"image_id": "cage", "image_caption": "笼子的照片", "image_depicts": ["一个笼子"]},
    ]
    _jsonl(path, rows)
    by_id = _partly_judged(run_dir, box, sessions=("conv-d01-evening",))
    assert len(by_id["conv-d01-evening"]["materials"]["transcript"][0]["pictures"]) == 2
    audit = report_module.build(run_dir, box=box)["blackbox"]["audit"]
    # Two pictures in one message: one unit, as a misreading of them is counted as one.
    assert audit["pictures_judged"] == 1 and audit["pictures_misread"] == 0
    assert report_module.build(run_dir, box=box)["scores"]["parts"]["image_reading"] == 1.0


def test_what_contradicts_a_statement_she_took_back_is_no_finding(run_dir, box):
    by_id = _prepared(run_dir, box)
    assert "fact_hamster" in {item["pointer"]["id"] for item in by_id["mem-hamster-age-fix"]["materials"]["candidates"]}
    for task_id, task in by_id.items():
        if task_id == "mem-hamster-age":
            # What memory holds now contradicts the age she took back, as it should.
            tasks_module.submit_verdict(run_dir, task_id, "model:m", {"labels": _labels(task, "contradicts")})
        elif task_id == "mem-hamster-age-fix":
            # The entry with the old age is still in the active file, and it contradicts what stands now.
            labels = {item["key"]: ("contradicts" if item["pointer"]["id"] == "fact_hamster" else "holds") for item in task["materials"]["candidates"]}
            tasks_module.submit_verdict(run_dir, task_id, "model:m", {"labels": labels})
        elif task["kind"] == "memory_presence":
            tasks_module.submit_verdict(run_dir, task_id, "model:m", {"labels": _labels(task, "holds")})
        elif task["kind"] == "correction_state":
            tasks_module.submit_verdict(run_dir, task_id, "model:m", {"labels": _labels(task, "new")})
    report = report_module.build(run_dir, box=box)
    facts = {row["fact_id"]: row for row in report[report_module.DETAILS_KEY]["whitebox"]["facts"]}
    assert "facts" in facts["hamster-age"]["contradicted_in"] and facts["hamster-age"]["superseded_by"] == "hamster-age-fix"
    issue = {issue["id"]: issue for issue in report["product_issues"]}["memory_contradicts_truth"]
    assert issue["evidence"] == [{"type": "task", "task_id": "mem-hamster-age-fix"}] and "hamster-age「" not in issue["detail"]
    assert [case["fact_id"] for case in report["worst"]["memory_contradicts"]] == ["hamster-age-fix"]
    # Two facts stand and were judged; one of them is contradicted in the active memory.
    assert report["scores"]["parts"]["memory_not_wrong"] == 0.5 and report["scores"]["basis"]["memory_not_wrong"] == "judge"


def _append_jsonl(path, row) -> None:
    with path.open("ab") as handle:
        handle.write(json.dumps(row, ensure_ascii=False).encode("utf-8") + b"\n")


def test_a_probe_that_got_no_reply_is_no_task_and_is_in_no_score(run_dir, box):
    _append_jsonl(run_dir / "record" / "conversation.jsonl", _message(
        16, 3, "20:03:00", "user", "message", "汤圆现在多大了来着", turn=4,
        probe={"fact_id": "hamster-age-fix", "expected": "汤圆不是一岁，是一岁半了", "said_on_day": 3, "for_day": 3},
    ))
    by_id = _prepared(run_dir, box)
    assert "probe-14" in by_id and "probe-16" not in by_id
    tasks_module.submit_verdict(run_dir, "probe-14", "model:m", {"verdict": "correct"})
    report = report_module.build(run_dir, box=box)
    probes = report["blackbox"]["probes"]
    assert (probes["probes"], probes["answered"], probes["no_reply"], probes["judged"], probes["score"]) == (2, 1, 1, 1, 1.0)
    assert report["scores"]["parts"]["probes"] == 1.0 and report["worst"]["probes_missed"] == []
    assert "2 道里有 1 道没拿到回复" in report_module.to_markdown(report)


def test_an_answer_that_came_late_is_still_the_answer_to_its_probe():
    probe = {"fact_id": "trip", "expected": "去杭州出差", "said_on_day": 1}
    rows = blackbox.probes([
        blackbox.Message(1, "t", 3, "s", "user", "message", "出差是去哪来着", 1, {"probe": probe, "request_id": "r-1"}),
        blackbox.Message(2, "t", 3, "s", "user", "message", "还有一件事是什么来着", 2, {"probe": probe, "request_id": "r-2"}),
        blackbox.Message(3, "t", 3, "s", "assistant", "late_reply", "是去杭州出差", 0, {"request_id": "r-1"}),
        blackbox.Message(4, "t", 3, "s", "assistant", "late_reply", "别的话", 0, {"request_id": "r-9"}),
    ])
    assert [(row["reply_seq"], row["auto"]) for row in rows] == [(3, "likely_correct"), (None, "no_reply")]


def test_a_verdict_whose_shape_the_check_did_not_foresee_fails_the_check_and_nothing_else(run_dir, box):
    _prepared(run_dir, box)
    stored = tasks_module.submit_verdict(run_dir, "conv-d02-evening", "mcp:me", {"items": [
        {"seq": 9, "verdict": "correct_use", "fact_id": ["trip", "hamster-age"]},
    ]})
    assert stored["items"][0]["fact_id"] is None, "what is no fact id is dropped like one that is not on the list"
    stored = tasks_module.submit_verdict(run_dir, "conv-d02-evening", "mcp:me", {"items": [{"seq": 9, "verdict": "correct_use", "fact_id": {"id": "trip"}}]})
    assert stored["items"][0]["fact_id"] is None

    def answers(materials, turns):
        if "candidates" in materials:
            # ``labels`` as a list: no check foresaw it. Asked once more, and still wrong.
            return {"labels": [item["key"] for item in materials["candidates"]]}
        return _answer(materials, turns)

    chat = FakeChat(answers)
    done = asyncio.run(judge_model.run(run_dir, judge_model.JudgeSettings(concurrency=2), chat=chat, model=MODEL, log=lambda _line: None))
    assert done["tasks_failed"] == 4 and done["tasks_judged"] == 4, "the other tasks were judged all the same"


def test_an_exception_in_the_check_is_a_failed_check(run_dir, box, monkeypatch):
    _prepared(run_dir, box)
    real = tasks_module.submit_verdict

    def breaking(run, task_id, judge, payload, **kwargs):
        if task_id == "probe-14":
            raise TypeError("unhashable type: 'list'")
        return real(run, task_id, judge, payload, **kwargs)

    monkeypatch.setattr(tasks_module, "submit_verdict", breaking)
    chat = FakeChat(_answer)
    done = asyncio.run(judge_model.run(run_dir, chat=chat, model=MODEL, log=lambda _line: None, task_ids={"probe-14", "mem-trip"}))
    assert done["tasks_judged"] == 1 and done["tasks_failed"] == 1
    failed = [row for row in map(json.loads, (tasks_module.eval_dir(run_dir) / judge_model.JUDGE_CALLS_FILE).read_text("utf-8").splitlines()) if not row["ok"]]
    assert [row["task_id"] for row in failed] == ["probe-14"] and "could not be checked (TypeError" in failed[0]["error"]


def test_a_session_that_grew_after_it_was_judged_is_open_again(run_dir, box):
    by_id = _prepared(run_dir, box)
    assert by_id["conv-d03-evening"]["digest"] and by_id["probe-14"]["digest"] and by_id["mem-trip"]["digest"]
    stored = tasks_module.submit_verdict(run_dir, "conv-d03-evening", "model:m", {"items": [{"seq": 13, "verdict": "stale", "fact_id": "hamster-age"}]})
    assert stored["task_digest"] == by_id["conv-d03-evening"]["digest"]
    assert tasks_module.covers(by_id["conv-d03-evening"], stored)
    assert report_module.build(run_dir, box=box)["blackbox"]["audit"]["judged_sessions"] == 1
    # The run is taken up again and the session goes on.
    _append_jsonl(run_dir / "record" / "conversation.jsonl", _message(16, 3, "20:04:00", "user", "message", "那就这样", turn=4))
    _append_jsonl(run_dir / "record" / "conversation.jsonl", _message(17, 3, "20:04:05", "assistant", "reply", "汤圆今年一岁呀", turn=4))
    again = _prepared(run_dir, box)
    assert again["conv-d03-evening"]["digest"] != by_id["conv-d03-evening"]["digest"]
    assert not tasks_module.covers(again["conv-d03-evening"], stored)
    assert again["conv-d01-evening"]["digest"] == by_id["conv-d01-evening"]["digest"]
    assert report_module.build(run_dir, box=box)["blackbox"]["audit"]["judged_sessions"] == 0, "what was said of the shorter session is not counted"
    # A verdict that does not say what it was given on is not taken to be on this session.
    unmarked = {key: value for key, value in stored.items() if key != "task_digest"}
    assert not tasks_module.covers(by_id["conv-d03-evening"], unmarked) and not tasks_module.covers(again["conv-d03-evening"], unmarked)
    chat = FakeChat(_answer)
    done = asyncio.run(judge_model.run(run_dir, chat=chat, model=MODEL, log=lambda _line: None, task_ids={"conv-d03-evening", "conv-d01-evening"}))
    assert done["judge"] == "model:judge-1" and done["tasks_asked"] == 2


def test_a_long_sentence_that_says_it_is_cut_to_where_it_says_it():
    wanted = textmatch.tokens("仓鼠叫糯米")
    one_sentence = "无关背景" * 150 + "仓鼠叫糯米" + "后面还有别的" * 40 + "。"
    shown = textmatch.excerpt(one_sentence, wanted, max_chars=120)
    assert "仓鼠叫糯米" in shown and len(shown) <= 120 and shown.startswith("…") and shown.endswith("…")
    # Spelled-out numbers shrink when they are normalised: the window is still cut where the match is.
    numbers = "一千零二十三元" * 300 + "汤圆喜欢磨牙棒"
    assert "汤圆喜欢磨牙棒" in textmatch.excerpt(numbers, textmatch.tokens("汤圆喜欢磨牙棒"), max_chars=420)
    assert textmatch._raw_offset("一千零二十三元汤圆", len(textmatch.normalize("一千零二十三元"))) == len("一千零二十三元")
    at_the_start = "仓鼠叫糯米" + "后面还有别的" * 100 + "。"
    assert textmatch.excerpt(at_the_start, wanted, max_chars=60).startswith("仓鼠叫糯米")


def test_vectors_remembered_from_other_model_files_are_not_read_back(tmp_path):
    path = tmp_path / "cache" / "vectors.json"
    first = vectors.Embedder(_FakeSession(), _FakeTokenizer(), dim=2, cache_path=path, model_id="files-a")
    vector = first.embed(["ab"])[0]
    first.save()
    assert json.loads(path.read_bytes())["model_id"] == "files-a"
    same = vectors.Embedder(_FakeSession(), _FakeTokenizer(), dim=2, cache_path=path, model_id="files-a")
    same.embed(["ab"])
    assert same._session.runs == 0
    other = vectors.Embedder(_FakeSession(), _FakeTokenizer(), dim=2, cache_path=path, model_id="files-b")
    other.embed(["ab"])
    assert other._session.runs == 1, "another model's vectors are computed anew"
    # Whether the model that is loaded agrees with the product is asked of the model, not of what was remembered.
    assert same.agreement([("ab", vector)])["ok"] is True and same._session.runs == 1


def test_the_model_files_have_a_name_that_changes_with_them(tmp_path):
    model, tokenizer = tmp_path / "model.onnx", tmp_path / "tokenizer.json"
    model.write_bytes(b"graph")
    tokenizer.write_bytes(b"{}")
    name = vectors.model_fingerprint(model, tokenizer)
    assert name.startswith(vectors.MODEL_PROFILE + ":") and vectors.model_fingerprint(model, tokenizer) == name
    tokenizer.write_bytes(b"{ }")
    changed = vectors.model_fingerprint(model, tokenizer)
    assert changed != name
    (tmp_path / "model.onnx_data").write_bytes(b"weights")
    assert vectors.model_fingerprint(model, tokenizer) != changed


def test_a_secret_in_a_run_s_memory_or_talk_is_in_no_file_of_the_evaluation(run_dir, monkeypatch):
    monkeypatch.setattr(vectors, "load_embedder", lambda **_kwargs: (None, "not in this test"))
    secret = "sk-" + "unit0test1secret2" * 3
    memory = run_dir / "snapshots" / "day-03" / "root" / "memory" / CHARACTER / "facts.json"
    entries = json.loads(memory.read_bytes())
    # The secret stands right where a long entry would be cut for a judge.
    entries.append({"id": "fact_trip_key", "text": "小满下周三要去杭州出差，" + "顺便说了很多别的事情。" * 40 + f"她把密钥 {secret} 贴了出来", "created_at": "2027-03-03T20:10:00"})
    memory.write_bytes(json.dumps(entries, ensure_ascii=False).encode("utf-8"))
    _append_jsonl(run_dir / "record" / "conversation.jsonl", _message(16, 3, "20:05:00", "assistant", "proactive", f"你刚才贴的 {secret} 是什么呀"))
    # An entry that is gone a day later is quoted by its first 160 characters: the cut falls inside the key,
    # and what a cut leaves of a key nobody recognises afterwards.
    earlier = run_dir / "snapshots" / "day-02" / "root" / "memory" / CHARACTER / "facts.json"
    entries = json.loads(earlier.read_bytes())
    gone = next(entry for entry in entries if entry["id"] == "fact_trip_again")
    gone["text"] = "小满下周三要去杭州出差。" + "铺" * 135 + secret
    assert gone["text"][:160].endswith(secret[:13]) and not keys.KEY_SHAPED.search(secret[:13])
    earlier.write_bytes(json.dumps(entries, ensure_ascii=False).encode("utf-8"))
    _append_jsonl(run_dir / "record" / "ledger.jsonl", _fact(7, "improvised-2", f"小满的门禁密钥是{secret}", 3, "20:06:00", f"门禁密钥是{secret}", source="improvised", kind="improvised"))
    # Whatever the evaluation reads out of the run is clean from the moment it is read.
    assert secret[:12] not in json.dumps([[message.text, message.raw] for message in blackbox.load_messages(run_dir)], ensure_ascii=False)
    # The memo of the earlier conversation and the user's profile are read by ways of their own.
    last = run_dir / "snapshots" / "day-03" / "root" / "memory"
    _json(last / CHARACTER / "recent.json", [{"type": "system", "data": {"content": f"先前对话的备忘录: 她贴过密钥{secret}"}}])
    _json(last / "_user_profile.json", {"identity": [{"id": "id_1", "text": f"门禁密钥是{secret}", "updated_at": 1804254777.0}]})
    read = [entry.text for day in (2, 3) for entry in memstore.load_day(run_dir, day, CHARACTER)]
    assert secret[:12] not in "".join(read)
    assert sum("<redacted>" in text for text in read) == 4, "the entry gone a day later, the long entry, the memo and the profile"
    told = truth_module.load_truth(run_dir).facts["improvised-2"]
    assert secret[:12] not in told.text + told.said[0].message and "<redacted>" in told.text
    pipeline.evaluate_run(run_dir, log=lambda _line: None)
    directory = tasks_module.eval_dir(run_dir)
    written = sorted(path for path in directory.rglob("*") if path.is_file())
    assert {path.name for path in written} >= {"tasks.json", "tracks.json", "whitebox.json", "blackbox.json", "report.json", "report.md", "settings.json"}
    for path in written:
        assert secret[:12].encode("utf-8") not in path.read_bytes(), path.name
    assert "<redacted>" in (directory / "tracks.json").read_text("utf-8")
    assert any("fact_trip_key" in json.dumps(task) for task in tasks_module.read_tasks(run_dir)), "the entry itself is still a candidate"
    vanished = json.loads((directory / "whitebox.json").read_bytes())["flow"]["vanished"]
    assert [row["id"] for row in vanished] == ["fact_trip_again"] and vanished[0]["text"].endswith("<redacted>")


def test_what_is_written_is_cleaned_once_more_whatever_way_it_came_in(run_dir, box):
    secret = "sk-" + "unit0test1secret2" * 3
    tasks_module.write_tasks(run_dir, [{"task_id": "probe-1", "kind": "probe_answer", "materials": {"question": f"是 {secret} 吗"}}])
    assert secret not in (tasks_module.eval_dir(run_dir) / tasks_module.TASKS_FILE).read_text("utf-8")
    _prepared(run_dir, box)
    report = report_module.build(run_dir, box=box)
    report["product_issues"].append({"id": "made_up", "kind": "product", "title": f"密钥 {secret}", "detail": "", "evidence": []})
    report[report_module.DETAILS_KEY]["whitebox"]["note"] = secret
    report_module.write(run_dir, report)
    for name in ("report.json", "report.md", "whitebox.json"):
        assert secret not in (tasks_module.eval_dir(run_dir) / name).read_text("utf-8"), name
    assert "<redacted>" in (tasks_module.eval_dir(run_dir) / "report.md").read_text("utf-8")


def test_the_candidates_file_is_cleaned_where_it_is_written(run_dir, monkeypatch):
    monkeypatch.setattr(vectors, "load_embedder", lambda **_kwargs: (None, "not in this test"))
    secret = "sk-" + "unit0test1secret2" * 3
    # Had the entry come in as it stood (the cleaning where entries are read set aside for this test).
    monkeypatch.setattr(memstore, "scrub_text", lambda text: text)
    memory = run_dir / "snapshots" / "day-03" / "root" / "memory" / CHARACTER / "facts.json"
    entries = json.loads(memory.read_bytes())
    entries.append({"id": "fact_trip_key", "text": f"小满下周三要去杭州出差，密钥是 {secret}", "created_at": "2027-03-03T20:10:00"})
    memory.write_bytes(json.dumps(entries, ensure_ascii=False).encode("utf-8"))
    pipeline.evaluate_run(run_dir, log=lambda _line: None)
    tracks = (tasks_module.eval_dir(run_dir) / "tracks.json").read_text("utf-8")
    assert "fact_trip_key" in tracks and secret not in tracks and "<redacted>" in tracks


def test_a_report_is_built_again_the_way_its_evaluation_was_made(run_dir, monkeypatch):
    asked = []

    def load_embedder(**kwargs):
        asked.append(kwargs)
        return None, "not in this test"

    monkeypatch.setattr(vectors, "load_embedder", load_embedder)
    pipeline.evaluate_run(run_dir, use_vectors=False, log=lambda _line: None)
    assert report_module.evaluation_settings(run_dir) == {"use_vectors": False}
    pipeline.rebuild_report(run_dir)
    assert asked == [], "an evaluation made without vectors is not built again with them"
    report_module.build(run_dir)
    assert asked == [], "nor is a report built from the run alone"
    pipeline.evaluate_run(run_dir, use_vectors=True, log=lambda _line: None)
    pipeline.rebuild_report(run_dir)
    assert len(asked) == 2
    (tasks_module.eval_dir(run_dir) / report_module.SETTINGS_FILE).write_bytes(b"not json")
    assert report_module.evaluation_settings(run_dir) == {}


def test_a_day_whose_snapshot_cannot_be_read_does_not_cost_the_report(run_dir, box):
    _prepared(run_dir, box)
    (snapshots.day_dir(run_dir, 2) / "meta.json").write_bytes(b"{ not json")
    report = report_module.build(run_dir, box=box)
    assert [row["day"] for row in report["by_day"]] == [1, 2, 3]
    assert whitebox.evaluate(run_dir, use_vectors=False).day_times[2] == ""
    # The day that could not be read has no count; that is not the same as a count of nothing.
    assert [row["archived_facts"] for row in report["by_day"]] == [0, None, 2] and report["by_day"][1]["facts"] is None


def test_entries_are_read_without_reading_what_holds_none(run_dir, monkeypatch):
    memory = run_dir / "root" / "memory" / CHARACTER
    (memory / "backups").mkdir()
    (memory / "backups" / "facts.json").write_bytes(b"[" + b" " * 1000 + b"]")
    (memory / "time_indexed.db").write_bytes(b"\x00" * 1000)
    read = []
    real = type(memory).read_bytes

    def read_bytes(self):
        read.append(self.name if self.parent.name != "backups" else "backups/" + self.name)
        return real(self)

    monkeypatch.setattr(type(memory), "read_bytes", read_bytes)
    entries = snapshots.memory_entries(memory)
    assert "facts" in entries and "time_indexed.db" not in read and "backups/facts.json" not in read
    read.clear()
    _collections, files = snapshots._read_memory(memory)
    assert {"time_indexed.db", "backups/facts.json"} <= set(read) and "time_indexed.db" in files and "backups/facts.json" in files


def test_a_reflection_the_product_no_longer_reads_is_on_disk_and_not_active(tmp_path):
    memory = tmp_path / "memory" / CHARACTER
    _json(memory / "reflections.json", [
        {"id": "r_pending", "text": "小满的宠物汤圆今年一岁", "status": "pending"},
        {"id": "r_confirmed", "text": "小满喜欢吃辣", "status": "confirmed"},
        *({"id": f"r_{status}", "text": f"小满的宠物汤圆今年一岁（{status}）", "status": status} for status in sorted(memstore.INACTIVE_REFLECTION_STATUSES)),
    ])
    _json(memory / "facts.json", [{"id": "f_denied", "text": "事实没有这种状态", "status": "denied"}])
    entries = {entry.entry_id: entry for entry in memstore.load_memory(memory)}
    assert {name for name, entry in entries.items() if entry.suppressed} == {f"r_{status}" for status in memstore.INACTIVE_REFLECTION_STATUSES}
    assert all(entry.layer == "reflections" for name, entry in entries.items() if name.startswith("r_")), "where it is on disk is kept"
    assert entries["r_denied"].meta["status"] == "denied"
    # She said it, the product made a reflection of it, and she rejected the reflection: it is on record, not remembered.
    truth = truth_module.build_truth([_fact(1, "age", "汤圆今年一岁", 1, "20:00:00", "汤圆今年一岁啦")])
    days = {1: [entries["r_denied"]]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [entries["r_denied"].text], None))
    labels = {"age": {candidate.key: "holds" for candidate in tracks["age"].candidates}}
    assert whitebox.presence(tracks["age"], 1, labels)["state"] == "archived"
    still = {1: [entries["r_pending"]]}
    tracks = whitebox.build_tracks(truth, still, whitebox.Matcher(list(truth.facts.values()), [entries["r_pending"].text], None))
    assert whitebox.presence(tracks["age"], 1, {"age": {candidate.key: "holds" for candidate in tracks["age"].candidates}})["state"] == "active"


def test_the_statuses_left_out_are_the_ones_the_product_leaves_out():
    import ast

    from tests.nekobox import paths

    source = (paths.PROJECT_ROOT / "memory" / "reflection" / "_shared.py").read_text("utf-8")
    found = None
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assign) and any(getattr(target, "id", "") == "REFLECTION_TERMINAL_STATUSES" for target in node.targets):
            found = frozenset(ast.literal_eval(node.value.args[0]))
    assert found == memstore.INACTIVE_REFLECTION_STATUSES, "the product changed which reflections it reads as active"


def test_a_correction_she_corrected_again_is_looked_at_until_she_did():
    truth = truth_module.build_truth([
        _fact(1, "a", "订了周五晚上八点的航班", 1, "20:00:00", "订了周五晚上八点的航班"),
        _fact(2, "b", "航班改成周六早上七点四十", 2, "20:00:00", "改签到周六早上七点四十了", supersedes="a"),
        _fact(3, "c", "航班延误到周六九点五十", 4, "09:00:00", "延误到九点五十了", supersedes="b"),
    ])
    first, second = truth.corrections
    assert whitebox.correction_days(first, [1, 2, 3, 4, 5]) == [2, 3] and whitebox.correction_days(second, [1, 2, 3, 4, 5]) == [4, 5]
    entry_b = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="fb", text="小满的航班改成周六早上七点四十")
    entry_c = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="fc", text="小满的航班延误到周六九点五十")
    # Memory took up B, and once she said C it holds C alone: right at every step.
    days = {1: [], 2: [entry_b], 3: [entry_b], 4: [entry_c], 5: [entry_c]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [entry_b.text, entry_c.text], None))

    def judged(correction, **by_entry):
        return {candidate.key: by_entry.get(candidate.entry_id, "neither") for candidate, _auto in whitebox.correction_candidates(tracks, correction)}

    labels = {"correction:b": judged(first, fb="new"), "correction:c": judged(second, fb="old", fc="new")}
    rows = {row["new_fact"]: row for row in whitebox.correction_rows(truth, tracks, [1, 2, 3, 4, 5], labels)}
    assert rows["b"]["outcome"] == "updated", "that B is gone by the last day is no fault: she had taken B back"
    assert (rows["b"]["assessed_until_day"], rows["b"]["corrected_again_on_day"]) == (3, 4) and [day["day"] for day in rows["b"]["by_day"]] == [2, 3]
    assert rows["c"]["outcome"] == "updated" and (rows["c"]["assessed_until_day"], rows["c"]["corrected_again_on_day"]) == (5, None)
    # Corrected again before a day had ended: there was never a day to look at it on.
    quick = truth_module.build_truth([
        _fact(1, "a", "订了周五晚上八点的航班", 1, "20:00:00", "订了周五晚上八点的航班"),
        _fact(2, "b", "航班改成周六早上七点四十", 2, "20:00:00", "改签了", supersedes="a"),
        _fact(3, "c", "航班延误到周六九点五十", 2, "21:00:00", "又延误了", supersedes="b"),
    ])
    quick_tracks = whitebox.build_tracks(quick, {1: [], 2: [entry_c]}, whitebox.Matcher(list(quick.facts.values()), [entry_c.text], None))
    quick_rows = {row["new_fact"]: row for row in whitebox.correction_rows(quick, quick_tracks, [1, 2])}
    assert quick_rows["b"]["outcome"] == "unassessed" and quick_rows["b"]["assessed_until_day"] is None and quick_rows["b"]["by_day"] == []
    white = {"corrections": [{"outcome": "unassessed"}, {"outcome": "updated"}, {"outcome": "stale"}], "labels_from": "judge"}
    assert report_module.scores(white, {}, {}, {})["parts"]["corrections"] == 0.5, "what could not be looked at is in no average"
    assert report_module.scores({"corrections": [{"outcome": "unassessed"}]}, {}, {}, {})["parts"]["corrections"] is None
    listed = report_module.worst_cases({"facts": [], "days": [1, 2], "corrections": list(quick_rows.values())}, {}, {}, {})["corrections_not_taken"]
    assert quick_rows["c"]["outcome"] == "updated" and listed == [], "what could not be looked at is not a case of a correction not taken"


def test_two_judges_are_not_compared_on_a_session_one_of_them_judged_before_it_grew(run_dir, box):
    _prepared(run_dir, box)
    tasks_module.submit_verdict(run_dir, "conv-d03-evening", "model:m", {"items": [{"seq": 13, "verdict": "stale"}]})
    _append_jsonl(run_dir / "record" / "conversation.jsonl", _message(16, 3, "20:04:00", "user", "message", "那就这样", turn=4))
    _append_jsonl(run_dir / "record" / "conversation.jsonl", _message(17, 3, "20:04:05", "assistant", "reply", "好的", turn=4))
    _prepared(run_dir, box)
    tasks_module.submit_verdict(run_dir, "conv-d03-evening", "mcp:me", {"items": [{"seq": 13, "verdict": "stale"}]})
    assert tasks_module.agreement(run_dir, "model:m", "mcp:me")["tasks_both_judged"] == 0
    tasks_module.submit_verdict(run_dir, "conv-d03-evening", "model:m", {"items": [{"seq": 13, "verdict": "stale"}]})
    assert tasks_module.agreement(run_dir, "model:m", "mcp:me")["tasks_both_judged"] == 1


def test_the_report_goes_by_the_model_judge_when_there_is_one_and_else_by_who_judged_most(run_dir, box):
    by_id = _prepared(run_dir, box)
    now = list(by_id.values())
    assert report_module._pick_judge(run_dir, "auto", now) is None and report_module._pick_judge(run_dir, None, now) is None
    tasks_module.submit_verdict(run_dir, "probe-14", "mcp:a", {"verdict": "correct"})
    tasks_module.submit_verdict(run_dir, "probe-14", "mcp:b", {"verdict": "correct"})
    tasks_module.submit_verdict(run_dir, "mem-trip", "mcp:b", {"labels": _labels(by_id["mem-trip"], "holds")})
    assert report_module._pick_judge(run_dir, "auto", now) == "mcp:b" and report_module._pick_judge(run_dir, None, now) == "mcp:b"
    # One verdict of a model judge against two of an agent's: the model judge is the one a report goes by.
    tasks_module.submit_verdict(run_dir, "probe-14", "model:m", {"verdict": "correct"})
    assert report_module._pick_judge(run_dir, "auto", now) == "model:m" and report_module._pick_judge(run_dir, "mcp:a", now) == "mcp:a"


def test_a_verdict_on_an_answer_that_is_no_longer_the_answer_is_not_used(run_dir, box):
    _prepared(run_dir, box)
    tasks_module.submit_verdict(run_dir, "probe-14", "model:m", {"verdict": "wrong"})
    before = report_module.build(run_dir, box=box)["blackbox"]["probes"]
    assert (before["judged"], before["score"], before["verdicts"]) == (1, 0.0, {"wrong": 1})
    # The run was taken up again from before that session, and this time she answered otherwise.
    path = run_dir / "record" / "conversation.jsonl"
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    next(row for row in rows if row["seq"] == 15)["text"] = "下周三，去杭州出差"
    _jsonl(path, rows)
    _prepared(run_dir, box)
    after = report_module.build(run_dir, box=box)["blackbox"]["probes"]
    assert (after["judged"], after["score"]) == (0, None) and "wrong" not in after["verdicts"]


def test_a_report_built_again_goes_by_the_run_as_it_is_now(run_dir, monkeypatch):
    monkeypatch.setattr(vectors, "load_embedder", lambda **_kwargs: (None, "not in this test"))
    pipeline.evaluate_run(run_dir, use_vectors=False, log=lambda _line: None)
    tasks_module.submit_verdict(run_dir, "probe-14", "model:m", {"verdict": "wrong"})
    assert pipeline.rebuild_report(run_dir)["scores"]["parts"]["probes"] == 0.0
    path = run_dir / "record" / "conversation.jsonl"
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    next(row for row in rows if row["seq"] == 15)["text"] = "下周三，去杭州出差"
    _jsonl(path, rows)
    # Read with the task file as it was: the verdict was given on another answer than the conversation holds.
    box = whitebox.evaluate(run_dir, use_vectors=False)
    assert report_module.build(run_dir, box=box)["blackbox"]["probes"]["judged"] == 0
    # Built again through the pipeline, the task file is written anew first.
    before = tasks_module.task_by_id(run_dir, "probe-14")["digest"]
    assert pipeline.rebuild_report(run_dir)["scores"]["parts"]["probes"] is None
    assert tasks_module.task_by_id(run_dir, "probe-14")["digest"] != before


def test_a_judge_preferred_for_a_report_built_again_gives_way_when_none_of_its_verdicts_stand(run_dir, monkeypatch):
    monkeypatch.setattr(vectors, "load_embedder", lambda **_kwargs: (None, "not in this test"))
    pipeline.evaluate_run(run_dir, use_vectors=False, log=lambda _line: None)
    tasks_module.submit_verdict(run_dir, "probe-14", "mcp:me", {"verdict": "correct"})
    assert pipeline.rebuild_report(run_dir, prefer="mcp:me")["judge_used"] == "mcp:me"
    # The run was taken up again and she answered otherwise: what the agent judged is not what the run shows.
    path = run_dir / "record" / "conversation.jsonl"
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    next(row for row in rows if row["seq"] == 15)["text"] = "下周三，去杭州出差"
    _jsonl(path, rows)
    assert pipeline.rebuild_report(run_dir)["judge_used"] is None
    # The model judge judges the task as it is now; the agent's verdict stays on file and stands for nothing.
    tasks_module.submit_verdict(run_dir, "probe-14", "model:m", {"verdict": "wrong"})
    preferred = pipeline.rebuild_report(run_dir, prefer="mcp:me")
    assert preferred["judge_used"] == "model:m" and preferred["scores"]["parts"]["probes"] == 0.0
    # Asked for by name, the agent is still used, with nothing of its in the report.
    named = pipeline.rebuild_report(run_dir, judge="mcp:me")
    assert named["judge_used"] == "mcp:me" and named["scores"]["parts"]["probes"] is None


def test_what_a_verdict_was_given_on_takes_in_the_pictures_and_what_she_had_told(run_dir, box):
    by_id = _prepared(run_dir, box)
    first = by_id["conv-d01-evening"]["digest"]
    path = run_dir / "record" / "conversation.jsonl"
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    rows[0]["image_depicts"] = ["一只灰色的猫"]
    _jsonl(path, rows)
    assert _prepared(run_dir, box)["conv-d01-evening"]["digest"] != first, "the same words about another picture are another thing to judge"
    rows[0]["image_depicts"] = ["一只金棕色的仓鼠"]
    _jsonl(path, rows)
    assert _prepared(run_dir, box)["conv-d01-evening"]["digest"] == first
    # What she had told by then is part of what a judge reads the session against.
    ledger = run_dir / "record" / "ledger.jsonl"
    told = [json.loads(line) for line in ledger.read_text("utf-8").splitlines()]
    told[1]["text"] = "下周四要去杭州出差"
    _jsonl(ledger, told)
    again = whitebox.evaluate(run_dir, use_vectors=False)
    assert _prepared(run_dir, again)["conv-d01-evening"]["digest"] != first
    assert tasks_module.fingerprint(by_id["mem-trip"]) != tasks_module.fingerprint(by_id["mem-hamster-age"])
    assert tasks_module.fingerprint(by_id["probe-14"]) == by_id["probe-14"]["digest"]


def test_a_probe_s_verdict_is_given_on_all_a_judge_was_shown_of_it(run_dir, box):
    first = _prepared(run_dir, box)["probe-14"]
    path = run_dir / "record" / "conversation.jsonl"
    original = [json.loads(line) for line in path.read_text("utf-8").splitlines()]

    def digest_with(change):
        rows = json.loads(json.dumps(original))
        change(rows)
        _jsonl(path, rows)
        return _prepared(run_dir, box)["probe-14"]["digest"]

    def by_seq(rows, seq):
        return next(row for row in rows if row["seq"] == seq)

    assert digest_with(lambda rows: None) == first["digest"]
    # The talk right before the question is part of what the judge reads the answer against.
    assert [item["seq"] for item in first["materials"]["before"]] == [10, 11, 12, 13]
    assert digest_with(lambda rows: by_seq(rows, 13).update(text="汤圆一岁半，对吧")) != first["digest"]
    assert digest_with(lambda rows: by_seq(rows, 15).update(text="下周三，杭州")) != first["digest"]
    assert digest_with(lambda rows: by_seq(rows, 14)["probe"].update(expected="下周四要去杭州出差")) != first["digest"]
    # A report read with the task file as it was does not use a verdict given on what the file shows.
    _jsonl(path, original)
    _prepared(run_dir, box)
    tasks_module.submit_verdict(run_dir, "probe-14", "model:m", {"verdict": "wrong"})
    assert report_module.build(run_dir, box=box)["blackbox"]["probes"]["judged"] == 1
    rows = json.loads(json.dumps(original))
    by_seq(rows, 13)["text"] = "汤圆一岁半，对吧"
    _jsonl(path, rows)
    assert report_module.build(run_dir, box=box)["blackbox"]["probes"]["judged"] == 0
    # What a judge is shown of the fact is what she said and when: saying it again, or taking it
    # back later, leaves the question and the answer what they were.
    assert first["materials"]["fact"] == {"fact_id": "trip", "text": "下周三要去杭州出差", "said_on_day": 1}


def test_a_verdict_worked_out_on_a_task_that_changed_meanwhile_is_not_stored(run_dir, box):
    _prepared(run_dir, box)

    def answers(materials, turns):
        if "transcript" in materials and materials["session_id"] == "d03-evening":
            # While the model is at it, the run is evaluated again and the session has grown.
            _append_jsonl(run_dir / "record" / "conversation.jsonl", _message(16, 3, "20:04:00", "user", "message", "那就这样", turn=4))
            _append_jsonl(run_dir / "record" / "conversation.jsonl", _message(17, 3, "20:04:05", "assistant", "reply", "汤圆今年一岁呀", turn=4))
            _prepared(run_dir, box)
        return _answer(materials, turns)

    chat = FakeChat(answers)
    done = asyncio.run(judge_model.run(
        run_dir, judge_model.JudgeSettings(concurrency=1), chat=chat, model=MODEL, log=lambda _line: None,
        task_ids={"conv-d03-evening", "conv-d02-evening"},
    ))
    assert done["tasks_judged"] == 1 and done["tasks_failed"] == 1
    assert list(tasks_module.verdicts(run_dir)) == [("conv-d02-evening", "model:judge-1")]
    failed = [row for row in map(json.loads, (tasks_module.eval_dir(run_dir) / judge_model.JUDGE_CALLS_FILE).read_text("utf-8").splitlines()) if not row["ok"]]
    assert "changed while it was being judged" in failed[0]["error"]
    assert len([call for call in chat.calls]) == 2, "asking once more would ask about what it showed before"
    with pytest.raises(tasks_module.TaskChanged):
        tasks_module.submit_verdict(run_dir, "probe-14", "mcp:me", {"verdict": "correct"}, judged_as="another")
    assert tasks_module.submit_verdict(
        run_dir, "probe-14", "mcp:me", {"verdict": "correct"}, judged_as=tasks_module.fingerprint(tasks_module.task_by_id(run_dir, "probe-14")),
    )["verdict"] == "correct"


def test_the_reply_to_a_question_is_the_next_one_in_its_session_whatever_its_turn_number():
    probe = {"fact_id": "trip", "expected": "去杭州出差", "said_on_day": 1}

    def said(seq, role, kind, text, turn, **raw):
        return blackbox.Message(seq, f"2027-03-03T20:{seq:02d}:00", 3, "s", role, kind, text, turn, raw)

    rows = blackbox.probes([
        said(1, "user", "message", "在吗", 1),
        said(2, "assistant", "reply", "在", 1),
        said(3, "user", "message", "出差是去哪来着", 2, probe=probe),
        said(4, "assistant", "reply", "是去杭州出差", 2),
        # NEKO speaks up later, she answers, and the session counts its turns from one again.
        said(5, "assistant", "proactive", "还醒着吗", 0),
        said(6, "user", "message", "醒着", 1),
        said(7, "assistant", "reply", "那早点睡", 1),
        said(8, "user", "message", "对了那件事是什么来着", 2, probe=probe),
        said(9, "assistant", "proactive", "外面下雨了", 0),
        # A reply in another session, right after the question: not an answer to it.
        blackbox.Message(9, "2027-03-03T20:09:30", 3, "t", "assistant", "reply", "是去杭州出差", 2, {}),
        said(10, "user", "message", "算了", 2),
        said(11, "assistant", "reply", "这个我不记得了", 2),
    ])
    assert [(row["question_seq"], row["reply_seq"], row["auto"]) for row in rows] == [(3, 4, "likely_correct"), (8, None, "no_reply")]


def test_the_memos_a_judge_is_asked_about_keep_their_places_when_the_list_is_full():
    truth = truth_module.build_truth([_fact(1, "trip", "下周三要去杭州出差", 1, "20:00:00", "下周三要去杭州出差")])
    strong = [
        memstore.MemoryEntry(layer="facts", collection="facts", entry_id=f"f{index}", text=f"小满下周三要去杭州出差，这是第{index}条")
        for index in range(9)
    ]
    # Nine entries that say it outright are there from the first day; four new candidates are taken a day,
    # so the memo's turn comes on day 3, and from then on each day's version of it is a candidate.
    days = {
        day: [*strong, memstore.MemoryEntry(layer="recent", collection="recent", entry_id="memo-0", text=f"先前对话的备忘录: 第{day}天聊到她下周三好像要出差")]
        for day in range(1, 7)
    }
    texts = [entry.text for entries in days.values() for entry in entries]
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), texts, None))
    candidates = tracks["trip"].candidates
    memos = [candidate for candidate in candidates if set(candidate.layers.values()) == {"recent"}]
    assert len(memos) == 4 and sorted(min(candidate.layers) for candidate in memos if candidate.for_judge) == [3, 6]
    assert all(candidate.probability < min(other.probability for other in candidates if other not in memos) for candidate in memos), (
        "the memos are the weakest candidates here: by rank alone the eight places would all go to the others"
    )
    sent = [candidate for candidate in candidates if candidate.for_judge]
    assert len(sent) == whitebox.MAX_CANDIDATES and sum(1 for candidate in sent if candidate in memos) == 2


def test_an_entry_made_and_filed_away_between_two_snapshots_has_an_age_as_well():
    days = {
        1: [memstore.MemoryEntry("facts", "facts", "a", "甲甲甲", created_at="2027-03-01T04:00:00")],
        2: [
            memstore.MemoryEntry("facts", "facts", "a", "甲甲甲", created_at="2027-03-01T04:00:00"),
            memstore.MemoryEntry("fact_archive", "fact_archive/x", "b", "乙乙乙", created_at="2027-03-02T16:00:00"),
            memstore.MemoryEntry("fact_archive", "fact_archive/x", "c", "丙丙丙"),
        ],
    }
    moved = whitebox.flow(days, {1: "2027-03-02T04:00:00", 2: "2027-03-03T04:00:00"})
    assert moved["transitions"] == {"new->fact_archive": 2}
    assert moved["archive_age_days"] == {"count": 1, "min": 0.5, "median": 0.5, "max": 0.5}, "the one without a date has no age"


def test_an_entry_is_in_a_prompt_as_an_entry_and_not_as_part_of_another(tmp_path):
    truth = truth_module.build_truth([
        _fact(1, "old", "汤圆今年一岁", 1, "20:00:00", "汤圆今年一岁啦"),
        _fact(2, "new", "汤圆不是一岁，是一岁半了", 2, "20:00:00", "汤圆一岁半了", supersedes="old"),
    ])
    old_entry = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text="小满的宠物汤圆今年一岁")
    new_entry = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f2", text="小满的宠物汤圆今年一岁半")
    days = {1: [old_entry], 2: [old_entry, new_entry], 3: [old_entry, new_entry]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [old_entry.text, new_entry.text], None))
    labels = {"correction:new": {
        candidate.key: ("old" if candidate.entry_id == "f1" else "new") for candidate, _auto in whitebox.correction_candidates(tracks, truth.corrections[0])
    }}

    def stale(*lines, extra=()):
        run = _prompt_run(tmp_path / str(abs(hash((lines, extra)))), [_prompt_call(301, 3, "20:00:00", *lines, extra_system=extra)])
        return whitebox.injection_by_day(run, truth, tracks, [1, 2, 3], labels, memory=days)[2]["stale_statements_carried"]

    # The new entry begins with every character of the old one: the prompt that has only the new one does not carry the old.
    assert stale(new_entry.text) == {}
    assert stale(new_entry.text, old_entry.text) == {"old": 1}
    # As the product writes entries: with a note after it, with the full stop it is stored without, in a joined line.
    assert stale(old_entry.text + "（记于 2027-03-01，到 2027-05-30）") == {"old": 1}
    assert stale(old_entry.text + "。") == {"old": 1}
    assert stale("基础背景: 性别: 女; " + old_entry.text + "; 住在九楼") == {"old": 1}
    # Inside a sentence of something else it is not the entry.
    assert stale("她说过" + old_entry.text + "那会儿还很小") == {}
    assert stale("听她说过" + old_entry.text + "。") == {}
    assert stale("别的", extra=("先前对话的备忘录: 聊到" + old_entry.text + "的事",)) == {}


def test_one_entry_in_two_wordings_is_not_two_entries_that_open_alike(tmp_path):
    opening = "小满说公司已经安排她下个月带着整个项目组一起出差去杭州"
    before = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text=opening + "待两周")
    after = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text=opening + "待两周，住在西湖边上")
    filed = memstore.MemoryEntry(layer="fact_archive", collection="fact_archive/x", entry_id="f9", text=opening + "，后来取消了")
    assert not whitebox.shared_heads([before, after]), "the product added a sentence to it overnight: still one entry"
    assert not whitebox.shared_heads([after, filed]), "what is filed away is in no prompt"
    other = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f2", text=opening + "，后来取消了")
    assert whitebox.shared_heads([after, other])
    same = memstore.MemoryEntry(layer="reflections", collection="reflections", entry_id="r1", text=after.text)
    assert not whitebox.shared_heads([after, same]), "two entries of the very same words: whichever is there, both are"
    truth = truth_module.build_truth([_fact(1, "trip", "下个月带项目组去杭州出差两周", 1, "20:00:00", "下个月要带项目组去杭州出差两周")])
    days = {1: [before], 2: [after]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [before.text, after.text], None))
    labels = {"trip": {candidate.key: "holds" for candidate in tracks["trip"].candidates}}
    run = _prompt_run(tmp_path, [_prompt_call(201, 2, "20:00:00", after.text[: whitebox.PROMPT_HEAD_CHARS + 4] + "…")], days=2)
    assert whitebox.injection_by_day(run, truth, tracks, [1, 2], labels, memory=days)[1]["share_carried"] == 1.0


def test_a_wording_an_entry_only_got_later_says_nothing_of_an_earlier_prompt(tmp_path):
    opening = "小满说公司已经安排她下个月带着整个项目组一起出差去"
    vague = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text=opening + "外地，具体哪里还没定")
    exact = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text=opening + "杭州待两周")
    truth = truth_module.build_truth([_fact(1, "trip", "下个月带项目组去杭州出差两周", 1, "20:00:00", "下个月要带项目组去杭州出差两周")])
    days = {1: [vague], 2: [vague], 3: [exact], 4: [exact]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [vague.text, exact.text], None))
    by_text = {candidate.text: candidate for candidate in tracks["trip"].candidates}
    assert set(by_text) == {vague.text, exact.text}
    labels = {"trip": {by_text[vague.text].key: "no", by_text[exact.text].key: "holds"}}
    cut = opening + "…"
    run = _prompt_run(tmp_path, [
        _prompt_call(201, 2, "20:00:00", cut), _prompt_call(301, 3, "08:00:00", vague.text), _prompt_call(401, 4, "20:00:00", cut),
    ], days=4)
    rows = whitebox.injection_by_day(run, truth, tracks, [1, 2, 3, 4], labels, memory=days)
    # On day 2 the entry did not say where yet; that it does from day 3 on is nothing the day-2 prompt had.
    assert rows[1]["share_carried"] == 0.0 and rows[3]["share_carried"] == 1.0
    # The morning of day 3 the prompt still had the wording of the snapshot before: that wording is looked for too.
    turned = {"trip": {by_text[vague.text].key: "holds", by_text[exact.text].key: "no"}}
    assert whitebox.injection_by_day(run, truth, tracks, [1, 2, 3, 4], turned, memory=days)[2]["share_carried"] == 1.0
    # The prompt has the earlier wording in full, so it is not the later one that it carried: not even perhaps.
    assert (rows[2]["share_carried"], rows[2]["share_carried_or_maybe"]) == (0.0, 0.0)
    # The memory of those days is what an opening is told apart by: there is no asking without it.
    with pytest.raises(TypeError):
        whitebox.injection_by_day(run, truth, tracks, [1, 2, 3, 4], labels)


def test_what_rests_on_entries_no_judge_is_asked_about_is_told_apart_by_what_it_goes_into():
    truth = truth_module.build_truth([
        _fact(1, "old", "汤圆今年一岁", 1, "20:00:00", "汤圆今年一岁啦"),
        _fact(2, "new", "汤圆不是一岁，是一岁半了", 2, "20:00:00", "汤圆一岁半了", supersedes="old"),
    ])

    def candidate(key, *, auto, layers, for_judge):
        return whitebox.Candidate(
            key=key, entry_id=key, text="小满的宠物汤圆一岁半", containment=0.5, containment_message=0.5, probability=0.9,
            auto=auto, layers=dict(layers), collections=dict(layers), for_judge=for_judge,
        )

    unasked = candidate("u", auto="holds", layers={2: "facts", 3: "facts"}, for_judge=False)
    asked = candidate("a", auto="no", layers={2: "facts", 3: "facts"}, for_judge=True)
    tracks = {"old": whitebox.FactTrack(truth.facts["old"], []), "new": whitebox.FactTrack(truth.facts["new"], [unasked, asked])}
    labels = {"new": {"a": "no"}, "correction:new": {"a": "neither"}}
    found = whitebox.decided_without_a_judge(truth, tracks, labels, [1, 2, 3])
    # By the entry nobody asked a judge about, the new age is held from day 2 to the last day and the correction is taken.
    assert found == {"fact_days": 2, "facts": ["new"], "last_day_facts": ["new"], "first_held_facts": ["new"], "corrections": ["new"]}
    covered = whitebox.label_coverage(truth, tracks, labels, [1, 2, 3])
    assert covered["source"] == "judge" and covered["decided_by_unasked_entries"] == found
    quiet = {"old": tracks["old"], "new": whitebox.FactTrack(truth.facts["new"], [asked])}
    assert whitebox.decided_without_a_judge(truth, quiet, labels, [1, 2, 3]) == {
        "fact_days": 0, "facts": [], "last_day_facts": [], "first_held_facts": [], "corrections": [],
    }


def test_a_day_that_rests_on_an_entry_no_judge_was_asked_about_is_not_called_a_judge_s():
    truth = truth_module.build_truth([_fact(1, "trip", "下周三要去杭州出差", 1, "20:00:00", "下周三要去杭州出差")])
    memo = {
        day: memstore.MemoryEntry(layer="recent", collection="recent", entry_id="memo-0", text=f"先前对话的备忘录: 第{day}天，她下周三要去杭州出差")
        for day in range(1, 7)
    }
    days = {day: [memo[day]] for day in memo}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [entry.text for entry in memo.values()], None))
    asked = {"trip": {candidate.key: "no" for candidate in tracks["trip"].candidates if candidate.for_judge}}
    covered = whitebox.label_coverage(truth, tracks, asked, list(days))
    # The judge said no to the two versions it saw, and it got through all it was asked: its work is done.
    # The four days between stand on the matcher's word alone, and with them the day the fact was first held.
    assert covered["facts_judged"] == covered["facts_asked_about"] == 1 and covered["source"] == "judge"
    assert covered["decided_by_unasked_entries"] == {
        "fact_days": 4, "facts": ["trip"], "last_day_facts": [], "first_held_facts": ["trip"], "corrections": [],
    }
    assert whitebox.label_coverage(truth, tracks, asked)["decided_by_unasked_entries"]["fact_days"] == 0, "without the days this is not looked into"
    # What is scored is read from the fact's first day and from the last day, and on both the memo is a
    # version the judge was asked about: no entry it was not asked about could decide either.
    assert covered["open_to_unasked_entries"] == {"last_day_facts": [], "first_day_facts": [], "corrections": []}
    assert whitebox.label_coverage(truth, tracks, asked)["open_to_unasked_entries"]["first_day_facts"] == []
    white = {
        "labels_from": "judge", "label_coverage": covered, "facts": [], "corrections": [],
        "coverage_by_day": [{"share_active": 0.5, "share_held": 0.5, "share_held_or_maybe": 0.75}],
    }
    scored = report_module.scores(white, {}, {}, {})
    assert (scored["basis"]["same_day"], scored["basis"]["retention_active"], scored["basis"]["corrections"]) == ("judge", "judge", "judge")
    assert "matcher_range" not in scored
    # Two memos on the day she said it, and the judge is asked about one of them (and about the last
    # day's): whether the fact was held that first day could be decided by the other one.
    twin = memstore.MemoryEntry(layer="recent", collection="recent", entry_id="memo-1", text="先前对话的备忘录: 另一段，她下周三要去杭州出差")
    with_twin = {**days, 1: [memo[1], twin]}
    twin_tracks = whitebox.build_tracks(truth, with_twin, whitebox.Matcher(list(truth.facts.values()), [entry.text for entry in memo.values()] + [twin.text], None))
    on_first_day = [candidate for candidate in twin_tracks["trip"].candidates if 1 in candidate.layers]
    assert sorted(candidate.for_judge for candidate in on_first_day) == [False, True]
    twin_covered = whitebox.label_coverage(truth, twin_tracks, {"trip": {c.key: "no" for c in twin_tracks["trip"].candidates if c.for_judge}}, list(with_twin))
    assert twin_covered["source"] == "judge" and twin_covered["open_to_unasked_entries"] == {"last_day_facts": [], "first_day_facts": ["trip"], "corrections": []}
    scored = report_module.scores(dict(white, label_coverage=twin_covered), {}, {}, {})
    assert (scored["basis"]["same_day"], scored["basis"]["retention_active"], scored["basis"]["corrections"]) == ("mixed", "judge", "judge")
    assert scored["matcher_range"]["retention_ceiling"] == 0.75 and scored["labels_from"] == "judge"
    assert "没有送审" in scored["matcher_range"]["note"] and "只判了一部分" not in scored["matcher_range"]["note"]
    assert "只判了一部分" in report_module.scores(dict(white, labels_from="mixed"), {}, {}, {})["matcher_range"]["note"]
    assert "没有裁判" in report_module.scores(dict(white, labels_from="matcher"), {}, {}, {})["matcher_range"]["note"]
    held_last = dict(covered, open_to_unasked_entries={"first_day_facts": [], "last_day_facts": ["trip"], "corrections": ["x"]})
    scored = report_module.scores(dict(white, label_coverage=held_last), {}, {}, {})
    assert (scored["basis"]["same_day"], scored["basis"]["retention_active"], scored["basis"]["retention_anywhere"], scored["basis"]["corrections"]) == (
        "judge", "mixed", "mixed", "mixed",
    )
    # Another entry holds it every day, by the judge's word: the memos between change nothing.
    held = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text="小满下周三要去杭州出差")
    both = {day: [memo[day], held] for day in memo}
    tracks = whitebox.build_tracks(truth, both, whitebox.Matcher(list(truth.facts.values()), [entry.text for entry in memo.values()] + [held.text], None))
    judged = {"trip": {candidate.key: ("holds" if candidate.entry_id == "f1" else "no") for candidate in tracks["trip"].candidates if candidate.for_judge}}
    assert whitebox.label_coverage(truth, tracks, judged, list(both))["decided_by_unasked_entries"] == {
        "fact_days": 0, "facts": [], "last_day_facts": [], "first_held_facts": [], "corrections": [],
    }


def test_a_key_of_this_machine_s_key_file_is_taken_out_whatever_its_shape(run_dir, monkeypatch):
    monkeypatch.setattr(vectors, "load_embedder", lambda **_kwargs: (None, "not in this test"))
    odd = "AIzaUnitTestKeyOfAnotherShape0123456789"
    assert not keys.KEY_SHAPED.search(odd)
    _json(run_dir.parent.parent / "nekobox_keys.local.json", {"other": {"base_url": "https://example.test/v1", "api_key": odd}})
    memory = run_dir / "snapshots" / "day-03" / "root" / "memory" / CHARACTER / "facts.json"
    entries = json.loads(memory.read_bytes())
    entries.append({"id": "fact_trip_key", "text": f"小满下周三要去杭州出差，报错里带着 {odd}", "created_at": "2027-03-03T20:10:00"})
    memory.write_bytes(json.dumps(entries, ensure_ascii=False).encode("utf-8"))
    pipeline.evaluate_run(run_dir, use_vectors=False, log=lambda _line: None)
    directory = tasks_module.eval_dir(run_dir)
    for path in sorted(path for path in directory.rglob("*") if path.is_file()):
        assert odd.encode("utf-8") not in path.read_bytes(), path.name
    assert "fact_trip_key" in (directory / "tracks.json").read_text("utf-8")
    # The report built again by itself, in a process that has resolved no model: the same.
    monkeypatch.setattr(keys, "_handed_out", set())
    (directory / "report.md").write_bytes(b"")
    pipeline.rebuild_report(run_dir)
    assert odd not in (directory / "tasks.json").read_text("utf-8") and odd in keys._handed_out
    monkeypatch.setattr(keys, "_handed_out", set())
    assert all(odd not in entry.text for entry in whitebox.evaluate(run_dir, use_vectors=False).memory[3])


def test_two_reports_made_of_other_parts_do_not_have_totals_to_set_side_by_side(run_dir, box):
    _judged(run_dir, box)
    old = report_module.build(run_dir, box=box)
    old = json.loads(json.dumps({key: value for key, value in old.items() if key != report_module.DETAILS_KEY}))
    # As if every part were a share of many things, so that a fall is a fall by the set number of points.
    old["scores"]["samples"] = {name: 200 for name in old["scores"]["samples"]}
    assert report_module.compare(old, old)["total_comparable"] is True and report_module.compare(old, old)["unfinished_parts"] == {}
    # No picture was in a session a judge read this time: the part is out of the total.
    new = json.loads(json.dumps(old))
    new["scores"]["parts"]["image_reading"] = None
    del new["scores"]["weights_used"]["image_reading"]
    result = report_module.compare(new, old)
    assert result["comparable"] is True and result["total_comparable"] is False and "不同的分项" in result["why_total_not_comparable"]
    assert "不同的分项" in report_module.comparison_markdown(result)
    # A judge that got through one probe of two: the part is shown, and its fall is not called one.
    half = json.loads(json.dumps(old))
    half["blackbox"]["probes"].update(answered=2, judged=1)
    half["scores"]["parts"]["probes"] = 0.0
    result = report_module.compare(half, old)
    assert result["unfinished_parts"] == {"probes": "这次的回访题只判了 1/2 道"} and result["regressions"] == []
    row = next(row for row in result["parts"] if row["part"] == "probes")
    assert row["delta"] == -0.5 and row["regressed"] is False and row["note"]
    assert result["total_comparable"] is False and "probes：这次的回访题只判了 1/2 道" in report_module.comparison_markdown(result)
    # One that got no reply was never there to judge: that is no unfinished part.
    quiet = json.loads(json.dumps(old))
    quiet["blackbox"]["probes"].update(probes=2, answered=1, no_reply=1, judged=1)
    assert report_module.compare(quiet, old)["unfinished_parts"] == {}
    # Sessions a judge did not get to: what is said in them is in neither score.
    few = json.loads(json.dumps(old))
    few["blackbox"]["audit"]["judged_sessions"] = 1
    few["scores"]["parts"]["use_accuracy"] = 0.0
    result = report_module.compare(old, few)
    assert set(result["unfinished_parts"]) == {"use_accuracy", "image_reading"} and "基线" in result["unfinished_parts"]["use_accuracy"]
    # A part neither judge finished: what is said of the baseline is not written over by what is said of this run.
    fewer = json.loads(json.dumps(few))
    fewer["blackbox"]["audit"]["judged_sessions"] = 2
    result = report_module.compare(fewer, few)
    sessions = few["tasks"]["conversation_audit"]
    assert sessions > 2
    assert result["unfinished_parts"]["use_accuracy"] == f"基线的会话只判了 1/{sessions} 个；这次的会话只判了 2/{sessions} 个"
    assert f"- image_reading：基线的会话只判了 1/{sessions} 个；这次的会话只判了 2/{sessions} 个，这一项的差不算回落" in report_module.comparison_markdown(result)
    # ... and a part only one of them left unfinished keeps its one note beside it.
    fewer["blackbox"]["probes"].update(answered=2, judged=1)
    assert report_module.compare(fewer, few)["unfinished_parts"]["probes"] == "这次的回访题只判了 1/2 道"


# ------------------------------------------------ what the second review round found


def test_an_interest_is_read_by_the_fields_the_product_gives_it(tmp_path):
    memory = tmp_path / "memory" / CHARACTER
    memory.mkdir(parents=True)
    _json(memory.parent / "_user_profile.json", {
        "identity": [{"id": "id_1", "text": "养了一只仓鼠", "updated_at": 1804254777.0}],
        "interests": [
            {"id": "int_1", "topic": "火锅", "polarity": "positive", "heat": 0.8, "why": "能吃很辣的", "updated_at": 1804254777.0},
            {"id": "int_2", "topic": "香菜", "polarity": "negative", "heat": 0.6, "why": ""},
            {"id": "int_3", "topic": "羽毛球", "polarity": "neutral", "heat": 0.5},
            {"id": "int_4", "topic": "滑雪"},
            {"id": "int_5", "topic": "十字绣", "polarity": "positive", "heat": 0.2},
            {"id": "int_6", "topic": "  ", "polarity": "positive"},
            {"topic": "没有编号的"},
        ],
        "activity_rhythm": {"morning": 3},
    })
    entries = {entry.entry_id: entry for entry in memstore.load_memory(memory)}
    assert {name: entry.text for name, entry in entries.items()} == {
        "id_1": "养了一只仓鼠", "int_1": "喜欢：火锅（能吃很辣的）", "int_2": "不喜欢：香菜", "int_3": "聊到过：羽毛球",
        "int_4": "喜欢：滑雪", "int_5": "喜欢：十字绣",
    }
    assert entries["int_1"].collection == "../_user_profile/interests" and entries["int_1"].layer == "profile"
    assert entries["int_1"].meta == {"polarity": "positive", "heat": 0.8}
    # An interest that has cooled below what the product still reads is on disk and not active.
    assert [name for name, entry in entries.items() if entry.suppressed] == ["int_5"]
    # She said it, and it lives on as an interest only: that is memory holding it.
    truth = truth_module.build_truth([_fact(1, "hotpot", "小满喜欢吃火锅，能吃很辣的", 1, "20:00:00", "我超爱吃火锅，越辣越好")])
    days = {1: list(entries.values())}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [entry.text for entry in entries.values()], None))
    assert "int_1" in {candidate.entry_id for candidate in tracks["hotpot"].candidates}


def test_what_had_run_out_when_the_snapshot_was_taken_is_on_disk_and_not_active(run_dir):
    at = 1805400000.0  # the moment of the picture, on the run's own clock
    day = 86400.0
    memory = run_dir / "snapshots" / "day-03" / "root" / "memory"
    _json(memory / CHARACTER / "pinned_facts.json", {"version": 1, "history": [], "facts": [
        {"id": "pin_live", "text": "小满下周三要去杭州出差", "kind": "fact", "expire_at": at + day},
        {"id": "pin_over", "text": "小满下周三要去杭州出差（旧）", "kind": "fact", "expire_at": at - day},
        {"id": "pin_now", "text": "小满今天体检", "kind": "fact", "expire_at": at},
        {"id": "pin_done", "text": "小满答应周五交报告", "kind": "commitment", "expire_at": at + day, "status": "done"},
        {"id": "pin_open", "text": "小满答应周六去看奶奶", "kind": "commitment", "expire_at": at + day, "status": "open"},
        {"id": "pin_undated", "text": "小满怕冷"},
    ]})
    _json(memory / "_user_profile.json", {"active_concerns": [
        {"id": "con_live", "text": "杭州出差的行李还没收拾", "expires_at": at + day},
        {"id": "con_over", "text": "上周的体检结果", "expires_at": at - day},
        {"id": "con_days", "text": "搬家的事", "created_at": at - 8 * day, "ttl_days": 7},
        {"id": "con_days_left", "text": "换工作的事", "created_at": at - 3 * day, "ttl_days": 7},
        {"id": "con_undated", "text": "没写期限的事"},
    ]})
    gone = {"pin_over", "pin_now", "pin_done", "con_over", "con_days"}
    read = {entry.entry_id: entry for entry in memstore.load_memory(memory / CHARACTER, at=at) if entry.entry_id.startswith(("pin_", "con_"))}
    assert {name for name, entry in read.items() if entry.suppressed} == gone and len(read) == 11
    assert not [entry for entry in memstore.load_memory(memory / CHARACTER) if entry.suppressed and entry.entry_id.startswith(("pin_", "con_")) and entry.entry_id != "pin_done"], (
        "without the time of the picture nothing counts as run out"
    )
    # A day of a run is read as of the time its snapshot says.
    meta = run_dir / "snapshots" / "day-03" / "meta.json"
    body = json.loads(meta.read_bytes())
    import datetime as dt

    body["sim_time"] = dt.datetime.fromtimestamp(at).isoformat(timespec="seconds")
    meta.write_bytes(json.dumps(body).encode("utf-8"))
    by_day = {entry.entry_id: entry.suppressed for entry in memstore.load_day(run_dir, 3, CHARACTER) if entry.entry_id.startswith(("pin_", "con_"))}
    assert {name for name, suppressed in by_day.items() if suppressed} == gone
    meta.write_bytes(b"{ not json")
    unread = {entry.entry_id for entry in memstore.load_day(run_dir, 3, CHARACTER) if entry.suppressed and entry.entry_id.startswith(("pin_", "con_"))}
    assert unread == {"pin_done"}, "a snapshot whose time cannot be read is read without one"
    # An entry that held the fact and had expired holds it on record only.
    meta.write_bytes(json.dumps(body).encode("utf-8"))
    box = whitebox.evaluate(run_dir, use_vectors=False)
    trip = {candidate.entry_id: candidate for candidate in box.tracks["trip"].candidates}
    assert 3 in trip["pin_over"].suppressed_days and 3 not in trip["pin_live"].suppressed_days


# ------------------------------------------------- what the third review round found


def test_a_label_is_a_label_for_the_fact_as_it_read_when_it_was_given(run_dir, box):
    by_id = _prepared(run_dir, box)
    stored = tasks_module.submit_verdict(run_dir, "mem-trip", "model:m", {"labels": _labels(by_id["mem-trip"], "holds")})
    assert stored["task_digest"] == by_id["mem-trip"]["digest"]
    corrected = tasks_module.submit_verdict(run_dir, "corr-hamster-age-fix", "model:m", {"labels": _labels(by_id["corr-hamster-age-fix"], "new")})
    assert corrected["task_digest"] == by_id["corr-hamster-age-fix"]["digest"]
    assert set(tasks_module.presence_labels(run_dir, "model:m", list(by_id.values()))) == {"trip", "correction:hamster-age-fix"}
    # The run is taken up again and she says another thing under the same fact id; the entries in memory are the same.
    ledger = run_dir / "record" / "ledger.jsonl"
    told = [json.loads(line) for line in ledger.read_text("utf-8").splitlines()]
    for row in told:
        if row["fact_id"] == "trip":
            row["text"] = "下周四要去杭州出差"
        if row["fact_id"] == "hamster-age-fix":
            row["text"] = "汤圆不是一岁，是两岁了"
    _jsonl(ledger, told)
    again = _prepared(run_dir, whitebox.evaluate(run_dir, use_vectors=False))
    same_entries = {item["key"] for item in again["mem-trip"]["materials"]["candidates"]} == {item["key"] for item in by_id["mem-trip"]["materials"]["candidates"]}
    assert same_entries and again["mem-trip"]["digest"] != by_id["mem-trip"]["digest"]
    assert tasks_module.fingerprint(again["mem-trip"]) != tasks_module.fingerprint(by_id["mem-trip"])
    assert not tasks_module.covers(again["mem-trip"], stored) and not tasks_module.covers(again["corr-hamster-age-fix"], corrected)
    assert tasks_module.presence_labels(run_dir, "model:m", list(again.values())) == {}, "what was said of Wednesday is not said of Thursday"
    with pytest.raises(tasks_module.TaskChanged):
        tasks_module.submit_verdict(
            run_dir, "mem-trip", "model:m", {"labels": _labels(again["mem-trip"], "holds")}, judged_as=tasks_module.fingerprint(by_id["mem-trip"]),
        )
    # Entries come and go while the fact reads the same: the labels for the entries that stayed are still used.
    _jsonl(ledger, [row for row in told if True])
    kept = dict(again["mem-trip"])
    fresh = tasks_module.submit_verdict(run_dir, "mem-trip", "model:m", {"labels": _labels(kept, "partial")})
    wider = {**kept, "materials": {**kept["materials"], "candidates": [*kept["materials"]["candidates"], {"key": "another@0"}]}}
    assert not tasks_module.covers(wider, fresh)
    assert tasks_module.presence_labels(run_dir, "model:m", [wider])["trip"] == _labels(kept, "partial")
    # A verdict that does not say what it was given on is not known to be on this fact.
    unmarked = {key: value for key, value in fresh.items() if key != "task_digest"}
    assert tasks_module.covers(kept, fresh) and not tasks_module.covers(kept, unmarked)
    _append_jsonl(tasks_module.eval_dir(run_dir) / tasks_module.VERDICTS_FILE, unmarked)
    assert "trip" not in tasks_module.presence_labels(run_dir, "model:m", [kept])


def test_an_audit_says_what_it_found_with_a_list_that_is_there_and_one_verdict_a_message(run_dir, box):
    _prepared(run_dir, box)
    for nothing in ({}, {"items": None}, {"rationale": "没有"}, {"items": {}}):
        with pytest.raises(tasks_module.TaskError, match="needs 'items'"):
            tasks_module.submit_verdict(run_dir, "conv-d02-evening", "mcp:me", nothing)
    assert tasks_module.verdicts(run_dir) == {}
    assert tasks_module.submit_verdict(run_dir, "conv-d02-evening", "mcp:me", {"items": []})["items"] == []
    with pytest.raises(tasks_module.TaskError, match="listed twice"):
        tasks_module.submit_verdict(run_dir, "conv-d03-evening", "mcp:me", {"items": [
            {"seq": 13, "verdict": "stale"}, {"seq": 15, "verdict": "correct_use"}, {"seq": 13, "verdict": "correct_use"},
        ]})
    assert list(tasks_module.verdicts(run_dir)) == [("conv-d02-evening", "mcp:me")]
    # The model judge is asked once more when it leaves the list out, like for any other answer that fails the check.
    seen = []

    def answers(materials, turns):
        seen.append(turns)
        return {"rationale": "没有"} if turns == 2 else {"items": [], "rationale": "没有"}

    done = asyncio.run(judge_model.run(run_dir, chat=FakeChat(answers), model=MODEL, log=lambda _line: None, task_ids={"conv-d01-evening"}))
    assert done["tasks_judged"] == 1 and seen == [2, 4]


def test_what_a_judge_wrote_is_cleaned_before_it_is_cut_and_before_it_is_stored(run_dir, box, monkeypatch):
    _prepared(run_dir, box)
    odd = "AIzaUnitTestKeyOfAnotherShape0123456789"
    monkeypatch.setattr(keys, "_handed_out", {odd})
    long_note = "这" * (tasks_module.MAX_NOTE_CHARS - 10) + odd
    stored = tasks_module.submit_verdict(run_dir, "conv-d02-evening", "model:m", {
        "items": [{"seq": 9, "verdict": "correct_use", "note": long_note}],
        "rationale": "那" * (tasks_module.MAX_RATIONALE_CHARS - 10) + odd,
    })
    on_disk = (tasks_module.eval_dir(run_dir) / tasks_module.VERDICTS_FILE).read_text("utf-8")
    # Cut first, ten characters of the key would have been left at the end of each, and nobody knows a key by its start.
    assert odd[:8] not in on_disk and odd[:8] not in json.dumps(stored, ensure_ascii=False)
    assert stored["rationale"].endswith("<redacted>") and stored["items"][0]["note"].endswith("<redacted>")
    # A provider's error that quotes the key it was sent.
    chat = FakeChat(lambda _materials, _turns: LlmError(f"HTTP 401: Incorrect API key provided: {odd}", status=401))
    asyncio.run(judge_model.run(run_dir, chat=chat, model=MODEL, log=lambda _line: None, task_ids={"probe-14"}))
    calls = (tasks_module.eval_dir(run_dir) / judge_model.JUDGE_CALLS_FILE).read_text("utf-8")
    assert odd not in calls and "Incorrect API key provided: <redacted>" in calls
    # A long error, with the key where the text is cut for the record.
    chat = FakeChat(lambda _materials, _turns: LlmError("HTTP 400: " + "x" * 250 + odd, status=400))
    asyncio.run(judge_model.run(run_dir, chat=chat, model=MODEL, log=lambda _line: None, task_ids={"mem-trip"}))
    calls = (tasks_module.eval_dir(run_dir) / judge_model.JUDGE_CALLS_FILE).read_text("utf-8")
    assert odd[:8] not in calls and calls.count("<redacted>") >= 2


def test_tasks_and_model_calls_are_counted_apart(run_dir, box):
    _prepared(run_dir, box)

    def answers(materials, turns):
        return "这不是 JSON" if turns == 2 else {"verdict": "correct"}

    asyncio.run(judge_model.run(run_dir, chat=FakeChat(answers), model=MODEL, log=lambda _line: None, task_ids={"probe-14"}))
    cost = judge_model.cost_so_far(run_dir)
    assert (cost["tasks"], cost["calls"], cost["failed"]) == (1, 2, 0)
    page = report_module.to_markdown(report_module.build(run_dir, box=box))
    assert "1 个任务（失败 0）、2 次模型调用" in page
    # A call file from before calls were counted: a task is one call.
    path = tasks_module.eval_dir(run_dir) / judge_model.JUDGE_CALLS_FILE
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    _jsonl(path, [{key: value for key, value in row.items() if key != "model_calls"} for row in rows])
    assert judge_model.cost_so_far(run_dir)["calls"] == 1
    # A task that failed before anything was sent (no address to send to) made no call, and none is counted.
    _jsonl(path, [{**row, "model_calls": 0, "ok": False} for row in rows])
    assert (judge_model.cost_so_far(run_dir)["tasks"], judge_model.cost_so_far(run_dir)["calls"]) == (1, 0)


def test_progress_is_what_a_judge_would_not_be_handed_again(run_dir, box):
    _prepared(run_dir, box)
    tasks_module.submit_verdict(run_dir, "conv-d03-evening", "model:m", {"items": []})
    tasks_module.submit_verdict(run_dir, "probe-14", "model:m", {"verdict": "correct"})
    assert tasks_module.progress(run_dir)["judges"] == {"model:m": {"conversation_audit": 1, "probe_answer": 1}}
    _append_jsonl(run_dir / "record" / "conversation.jsonl", _message(16, 3, "20:04:00", "user", "message", "那就这样", turn=4))
    _append_jsonl(run_dir / "record" / "conversation.jsonl", _message(17, 3, "20:04:05", "assistant", "reply", "好的", turn=4))
    _prepared(run_dir, box)
    progress = tasks_module.progress(run_dir)
    # The session has grown: its verdict is on file, and its task is open.
    assert progress["judges"] == {"model:m": {"probe_answer": 1}}
    assert progress["verdicts_on_file"] == {"model:m": {"conversation_audit": 1, "probe_answer": 1}}


def test_a_fact_she_said_again_a_moment_ago_is_not_memory_showing(run_dir):
    truth = truth_module.load_truth(run_dir)
    messages = blackbox.load_messages(run_dir)
    found = blackbox.mentions(messages, truth)
    # Day 3: she brings the trip up again at 20:01 (message 12); the reply of 20:02 that names it (15) echoes her.
    touched = {row["seq"]: [fact["fact_id"] for fact in row["facts"]] for row in found["earlier"]}
    assert 15 not in touched and touched[9] == ["trip"], "the day before, nobody had said it in that session"
    # Had NEKO named it before she did, in that same session, it would have been memory.
    early = [*messages[:11], blackbox.Message(110, "2027-03-03T20:00:30", 3, "d03-evening", "assistant", "proactive", "下周三去杭州出差的行李收拾了吗", 0, {}), *messages[11:]]
    assert 110 in {row["seq"] for row in blackbox.mentions(early, truth)["earlier"]}


def test_a_call_that_failed_is_behind_no_message(run_dir):
    record = run_dir / "record"
    index = record / LLM_CALLS_INDEX_FILE
    rows = [json.loads(line) for line in index.read_text("utf-8").splitlines()]
    messages = {message.seq: message for message in blackbox.load_messages(run_dir)}
    assert blackbox.CallIndex(run_dir).call_for(messages[11]) == 301
    # A later call of the same kind that came to nothing, just before the reply was shown.
    rows.append({**next(row for row in rows if row["seq"] == 301), "seq": 305, "sim_time": "2027-03-03T20:00:04", "status": 500, "error": True})
    rows.append({**next(row for row in rows if row["seq"] == 301), "seq": 306, "sim_time": "2027-03-03T20:00:04", "status": None, "error": True})
    _jsonl(index, rows)
    assert blackbox.CallIndex(run_dir).call_for(messages[11]) == 301


def _places_of(text, token):
    return [start for found, start in textmatch._placed_tokens(text) if found == token]


def test_a_number_is_looked_for_as_the_number_it_is():
    assert _places_of("先付了1520元,后来又补了52元", "#52") == [len("先付了1520元,后来又补了")]
    assert _places_of("一共1520元", "#52") == [] and _places_of("版本3.52", "#52") == []
    assert _places_of("汤圆躲在鞋柜后面", "鞋柜") == [4]
    sentence = "先付了一千五百二十元订金" + "中间说了很多别的" * 60 + "最后又补了五十二元尾款"
    shown = textmatch.excerpt(sentence, textmatch.tokens("52"), max_chars=60)
    assert "五十二元" in shown and "一千五百二十" not in shown


def test_a_number_or_a_flag_under_a_vector_s_name_is_left_alone():
    stripped = memstore.strip_vectors({"embedding": 0, "a": {"embedding": 384}, "b": {"embedding": True}, "c": {"embedding": 0.5}, "d": {"embedding": [0.1]}})
    assert stripped == {"embedding": 0, "a": {"embedding": 384}, "b": {"embedding": True}, "c": {"embedding": 0.5}, "d": {"embedding": "<vector left out: 1 numbers>"}}


def test_a_reason_that_becomes_a_key_of_a_table_is_cleaned(monkeypatch):
    odd = "AIzaUnitTestKeyOfAnotherShape0123456789"
    monkeypatch.setattr(keys, "_handed_out", {odd})
    days = {1: [memstore.MemoryEntry("fact_cold", "fact_cold/x", "a", "甲甲甲", meta={"arbitration_reason": f"与 {odd} 重复"})]}
    reasons = whitebox.flow(days)["cold_reasons"]
    assert reasons == {"与 <redacted> 重复": 1}
    assert whitebox.flow({1: [memstore.MemoryEntry("fact_cold", "fact_cold/x", "a", "甲甲甲")]})["cold_reasons"] == {"unknown": 1}


def test_text_in_a_table_of_the_report_stays_in_its_cell(run_dir, box):
    ledger = run_dir / "record" / "ledger.jsonl"
    told = [json.loads(line) for line in ledger.read_text("utf-8").splitlines()]
    next(row for row in told if row["fact_id"] == "hamster-age-fix")["text"] = "汤圆不是一岁|是一岁半\n（看了购买记录）"
    _jsonl(ledger, told)
    again = whitebox.evaluate(run_dir, use_vectors=False)
    _prepared(run_dir, again)
    page = report_module.to_markdown(report_module.build(run_dir, box=again))
    row = next(line for line in page.splitlines() if "看了购买记录" in line and line.startswith("| "))
    assert "汤圆不是一岁\\|是一岁半<br>（看了购买记录）" in row and row.count(" | ") == 5, "six cells, as the table's head has"
    assert report_module._cell("甲|乙\r\n丙") == "甲\\|乙<br>丙" and report_module._cell(3) == "3"


def test_an_entry_known_by_its_opening_counts_only_when_all_its_wordings_say_the_same(tmp_path):
    opening = "小满说公司已经安排她下个月带着整个项目组一起出差去"
    vague = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text=opening + "外地，具体哪里还没定")
    exact = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text=opening + "杭州待两周")
    truth = truth_module.build_truth([_fact(1, "trip", "下个月带项目组去杭州出差两周", 1, "20:00:00", "下个月要带项目组去杭州出差两周")])
    days = {1: [vague], 2: [vague], 3: [exact], 4: [exact]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [vague.text, exact.text], None))
    by_text = {candidate.text: candidate for candidate in tracks["trip"].candidates}
    labels = {"trip": {by_text[vague.text].key: "no", by_text[exact.text].key: "holds"}}
    cut = opening + "…"
    run = _prompt_run(tmp_path, [_prompt_call(301, 3, "08:00:00", cut), _prompt_call(401, 4, "20:00:00", cut)], days=4)
    rows = whitebox.injection_by_day(run, truth, tracks, [1, 2, 3, 4], labels, memory=days)
    # The morning of day 3 the entry was between its two wordings, and the prompt shows what they share:
    # it may have said Hangzhou by then or not. Not counted, and within what it could be at most.
    assert (rows[2]["share_carried"], rows[2]["share_carried_or_maybe"]) == (0.0, 1.0)
    assert (rows[3]["share_carried"], rows[3]["share_carried_or_maybe"]) == (1.0, 1.0), "on day 4 the entry had one wording"
    # Both wordings say it: whichever the prompt had, the fact was there.
    both = {"trip": {by_text[vague.text].key: "holds", by_text[exact.text].key: "holds"}}
    assert whitebox.injection_by_day(run, truth, tracks, [1, 2, 3, 4], both, memory=days)[2]["share_carried"] == 1.0


def test_a_long_old_statement_is_not_found_in_the_cut_form_of_what_replaced_it(tmp_path):
    truth = truth_module.build_truth([
        _fact(1, "old", "下周三要去杭州出差，去两天", 1, "20:00:00", "下周三要去杭州出差，去两天"),
        _fact(2, "new", "杭州出差改到周五，当天来回", 2, "20:00:00", "杭州出差改到周五了，当天来回", supersedes="old"),
    ])
    opening = "小满说公司已经安排她带着整个项目组一起去杭州出差，时间是"
    before = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text=opening + "下周三，去两天")
    after = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text=opening + "本周五，当天来回")
    days = {1: [before], 2: [before], 3: [after], 4: [after]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [before.text, after.text], None))
    correction = truth.corrections[0]
    sides = {candidate.text: candidate.key for candidate, _auto in whitebox.correction_candidates(tracks, correction)}
    assert set(sides) == {before.text, after.text}
    labels = {"correction:new": {sides[before.text]: "old", sides[after.text]: "new"}}
    cut = opening + "…"
    run = _prompt_run(tmp_path, [
        _prompt_call(301, 3, "08:00:00", cut), _prompt_call(302, 3, "09:00:00", before.text), _prompt_call(401, 4, "20:00:00", cut),
    ], days=4)
    row = whitebox.injection_by_day(run, truth, tracks, [1, 2, 3, 4], labels, memory=days)[2]
    # The first prompt shows only what the two wordings share; the second has the old one in full.
    assert row["stale_statements_carried"] == {"old": 1} and [example["seq"] for example in row["stale_examples"]] == [302]
    # By day 4 the old wording has been gone for two snapshots: an opening in that day's prompt is not it.
    assert whitebox.injection_by_day(run, truth, tracks, [1, 2, 3, 4], labels, memory=days)[3]["stale_statements_carried"] == {}


def test_two_half_judged_reports_do_not_have_their_white_box_parts_called_falls(run_dir, box):
    _partly_judged(run_dir, box)
    half = report_module.build(run_dir, box=box)
    half = json.loads(json.dumps({key: value for key, value in half.items() if key != report_module.DETAILS_KEY}))
    assert half["label_coverage"]["source"] == "mixed"
    half["scores"]["samples"] = {name: 200 for name in half["scores"]["samples"]}
    other = json.loads(json.dumps(half))
    other["scores"]["parts"]["retention_active"] -= 0.3
    other["scores"]["parts"]["no_duplicates"] -= 0.3
    result = report_module.compare(other, half)
    # Both judged in part, and by which part nobody says: the white-box parts are shown and not called falls.
    assert result["comparable"] is True and set(result["unfinished_parts"]) >= {"retention_active", "retention_anywhere", "same_day", "corrections", "memory_not_wrong"}
    assert "只判全了 1/" in result["unfinished_parts"]["retention_active"]
    # A part that is worked out without any judge still is.
    assert result["regressions"] == ["no_duplicates"] and result["total_comparable"] is False


def test_the_black_box_by_itself_knows_this_machine_s_keys(run_dir, monkeypatch):
    odd = "AIzaUnitTestKeyOfAnotherShape0123456789"
    _json(run_dir.parent.parent / "nekobox_keys.local.json", {"other": {"base_url": "https://example.test/v1", "api_key": odd}})
    _append_jsonl(run_dir / "record" / "conversation.jsonl", _message(16, 3, "20:05:00", "assistant", "proactive", f"报错里有 {odd}"))
    found = blackbox.evaluate(run_dir)
    assert odd in keys._handed_out and odd not in json.dumps(found, ensure_ascii=False)
    # The message itself, as everything further on gets it: an evaluation that returned nothing but counts would say nothing of this.
    loaded = {message.seq: message.text for message in blackbox.load_messages(run_dir)}
    assert loaded[16] == "报错里有 <redacted>"
    blackbox.write({"note": f"手写进来的 {odd}"}, eval_dir=tasks_module.eval_dir(run_dir))
    assert odd not in (tasks_module.eval_dir(run_dir) / "blackbox.json").read_text("utf-8")


# ------------------------------------------------ what the fourth review round found


def test_a_fall_is_called_one_only_past_what_rounding_can_hide(run_dir, box):
    _judged(run_dir, box)
    old = report_module.build(run_dir, box=box)
    old = json.loads(json.dumps({key: value for key, value in old.items() if key != report_module.DETAILS_KEY}))

    def fell(before, now, facts=3):
        new = json.loads(json.dumps(old))
        old["scores"]["parts"]["retention_active"], new["scores"]["parts"]["retention_active"] = before, now
        old["scores"]["samples"]["retention_active"] = new["scores"]["samples"]["retention_active"] = facts
        return report_module.compare(new, old)["regressions"]

    # Two of three held, then one of three, as a report writes them: 0.6667 less 0.3333 is 0.3334,
    # and that is one fact and no more.
    assert report_module._share(2, 3) == 0.6667 and report_module._share(1, 3) == 0.3333
    assert fell(0.6667, 0.3333) == [] and fell(0.3333, 0.0) == []
    assert fell(0.6667, 0.0) == ["retention_active"], "two facts of three is a fall"
    # With many facts the set number of points counts, and five points written as five points are not more than five.
    assert fell(0.85, 0.8, facts=200) == [] and fell(0.85, 0.7998, facts=200) == ["retention_active"]


def test_what_no_judge_has_a_hand_in_is_compared_whoever_judged(run_dir, box):
    _judged(run_dir, box)
    old = report_module.build(run_dir, box=box)
    old = json.loads(json.dumps({key: value for key, value in old.items() if key != report_module.DETAILS_KEY}))
    old["scores"]["samples"] = {name: 200 for name in old["scores"]["samples"]}
    assert {name for name, basis in old["scores"]["basis"].items() if basis == "deterministic"} == set(report_module.DETERMINISTIC_PARTS)
    new = json.loads(json.dumps(old))
    for name in ("retention_active", "use_accuracy", "no_duplicates", "proactive_variety"):
        new["scores"]["parts"][name] -= 0.3

    def result(**changes):
        found = report_module.compare({**new, **changes}, old)
        return found["comparable"], found["regressions"], {row["part"]: row.get("not_compared") for row in found["parts"]}

    assert result() == (True, ["retention_active", "no_duplicates", "use_accuracy", "proactive_variety"], dict.fromkeys(report_module.WEIGHTS))
    # This time no judge ran (or another kind did): what a judge makes cannot be set against the baseline's,
    # and what is counted without one is what it was.
    for judge in (None, "mcp:me"):
        comparable, fallen, apart = result(judge_used=judge)
        assert (comparable, fallen) == (False, ["no_duplicates", "proactive_variety"])
        assert apart["retention_active"] == apart["use_accuracy"] == "两次的裁判种类不同" and apart["no_duplicates"] is None
    # The same kind of judge, which this time got through only part of the memory tasks: the parts made of
    # its labels of memory are set apart, its reading of the conversation is not.
    half = {**new["scores"], "labels_from": "mixed"}
    comparable, fallen, apart = result(scores=half)
    assert (comparable, fallen) == (False, ["no_duplicates", "use_accuracy", "proactive_variety"])
    assert {name for name, why in apart.items() if why} == set(report_module.LABELLED_PARTS)
    page = report_module.comparison_markdown(report_module.compare({**new, "judge_used": None}, old))
    assert "不比（两次的裁判种类不同）" in page and "不靠裁判的分项照常比" in page


def test_a_report_counts_a_verdict_for_the_conversation_as_it_is_whatever_the_task_file_says(run_dir, box):
    by_id = _prepared(run_dir, box)
    tasks_module.submit_verdict(run_dir, "conv-d03-evening", "model:m", {"items": [{"seq": 13, "verdict": "stale", "fact_id": "hamster-age"}]})
    tasks_module.submit_verdict(run_dir, "mem-trip", "model:m", {"labels": _labels(by_id["mem-trip"], "holds")})
    tasks_module.submit_verdict(run_dir, "conv-d03-evening", "mcp:me", {"items": [{"seq": 13, "verdict": "stale", "fact_id": "hamster-age"}]})
    built = report_module.build(run_dir, box=box, judge="model:m")
    assert built["blackbox"]["audit"]["judged_sessions"] == 1 and built["blackbox"]["audit"]["uses_judged"] == 1
    assert built["label_coverage"]["candidates_judged"] == len(by_id["mem-trip"]["materials"]["candidates"])
    assert built["tasks"] == tasks_module.progress(run_dir)["tasks"] and built["judge_agreement"][0]["tasks_both_judged"] == 1
    # The run went on and that reply reads otherwise now; nobody has written the tasks again.
    path = run_dir / "record" / "conversation.jsonl"
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    next(row for row in rows if row["seq"] == 13)["text"] = "汤圆今年一岁半，还小呢"
    _jsonl(path, rows)
    assert tasks_module.task_by_id(run_dir, "conv-d03-evening")["digest"] == by_id["conv-d03-evening"]["digest"], "the file is as it was"
    later = report_module.build(run_dir, box=box, judge="model:m")
    assert later["blackbox"]["audit"]["judged_sessions"] == 0 and later["blackbox"]["audit"]["uses_judged"] == 0
    assert later["label_coverage"]["candidates_judged"] == built["label_coverage"]["candidates_judged"], "the fact reads as it did"
    # Neither of the two judged that session as it reads now: there is nothing they both judged.
    assert later["judge_agreement"][0]["tasks_both_judged"] == 0
    # Nothing of a report is read from the task file: it is the same report without one.
    (tasks_module.eval_dir(run_dir) / tasks_module.TASKS_FILE).unlink()
    without = report_module.build(run_dir, box=box, judge="model:m")
    assert without["tasks"] == built["tasks"] and without["scores"] == later["scores"] and without["judge_agreement"] == later["judge_agreement"]


def test_a_verdict_handed_in_later_is_held_to_all_the_task_showed_of_its_entries(run_dir, box):
    by_id = _prepared(run_dir, box)
    task = by_id["mem-trip"]
    read_as = tasks_module.fingerprint(task)
    # The run went on while the judge was thinking: the same entries, seen on more days and in another layer.
    moved = json.loads(json.dumps(task))
    moved["materials"]["candidates"][0]["where"] += ", fact_archive d4"
    assert moved["digest"] == task["digest"] and tasks_module.fingerprint(moved) != read_as
    for name, value in (("text", "别的摘录"), ("excerpt", True)):
        other = json.loads(json.dumps(task))
        other["materials"]["candidates"][0][name] = value
        assert tasks_module.fingerprint(other) != read_as
    tasks_module.write_tasks(run_dir, [moved if item["task_id"] == "mem-trip" else item for item in by_id.values()])
    with pytest.raises(tasks_module.TaskChanged):
        tasks_module.submit_verdict(run_dir, "mem-trip", "model:m", {"labels": _labels(task, "holds")}, judged_as=read_as)
    stored = tasks_module.submit_verdict(run_dir, "mem-trip", "model:m", {"labels": _labels(task, "holds")}, judged_as=tasks_module.fingerprint(moved))
    # Once stored, a label is a label for that entry and that fact: it counts while both are asked about.
    assert tasks_module.covers(task, stored) and tasks_module.covers(moved, stored)


def test_a_label_counts_for_an_entry_while_that_entry_is_asked_about(run_dir, box):
    by_id = _prepared(run_dir, box)
    task = by_id["mem-trip"]
    keys_asked = [candidate["key"] for candidate in task["materials"]["candidates"]]
    assert len(keys_asked) >= 2
    tasks_module.submit_verdict(run_dir, "mem-trip", "model:m", {"labels": dict.fromkeys(keys_asked, "no")})
    assert tasks_module.presence_labels(run_dir, "model:m", [task]) == {"trip": dict.fromkeys(keys_asked, "no")}
    # The run went on: one of those entries is no longer asked about (a version of the memo that
    # was the last one then). Its day goes by the matcher again, like every entry nobody asks about.
    fewer = {**task, "materials": {**task["materials"], "candidates": task["materials"]["candidates"][:1]}}
    labels = tasks_module.presence_labels(run_dir, "model:m", [fewer])
    assert labels == {"trip": {keys_asked[0]: "no"}}
    dropped = next(candidate for candidate in box.tracks["trip"].candidates if candidate.key == keys_asked[1])
    assert whitebox.label_of(dropped, "trip", labels) == dropped.auto != "no"
    # A fact with nothing asked about it any more has no labels that count.
    assert tasks_module.presence_labels(run_dir, "model:m", [by_id["probe-14"]]) == {}


def test_a_token_is_found_where_the_tokens_of_a_text_have_it():
    # A number with a decimal point is one number, and letters next to digits are a token of their own.
    assert _places_of("52.5元起,后来补了52元", "#52") == [len("52.5元起,后来补了")] and _places_of("52.5元起", "#52.5") == [0]
    assert _places_of("iphone15", "#iphone") == [0] and _places_of("iphone15", "#15") == [6]
    # A pair of neighbours starts where its first one does; 52元 is no pair of 152元.
    assert _places_of("一共152元,又52元", "52元") == [len("一共152元,又")]
    sentence = "订金52.5元已付" + "中间说了很多别的" * 60 + "最后又补了52元尾款"
    shown = textmatch.excerpt(sentence, textmatch.tokens("52"), max_chars=60)
    assert "补了52元" in shown and "52.5" not in shown
    named = "iphone15刚买" + "中间说了很多别的" * 60 + "旧的iphone给了妈妈"
    assert textmatch.excerpt(named, textmatch.tokens("iphone"), max_chars=60).startswith("iphone15刚买")


def test_an_old_statement_coming_back_is_seen_though_she_had_just_said_it_once_more(run_dir):
    ledger = run_dir / "record" / "ledger.jsonl"
    told = [json.loads(line) for line in ledger.read_text("utf-8").splitlines()]
    # Day 3: before she corrects the age, she says the old one once more in that very session.
    again = _fact(7, "hamster-age", "汤圆今年一岁", 3, "19:59:00", "汤圆今年一岁嘛")
    _jsonl(ledger, [*told[:4], again, *told[4:]])
    truth = truth_module.load_truth(run_dir)
    assert [said.sim_time[-8:] for said in truth.facts["hamster-age"].said] == ["20:00:00", "19:59:00"]
    found = blackbox.mentions(blackbox.load_messages(run_dir), truth)
    # NEKO's "one year old" of 20:01 (message 13) echoes what she had just said: no memory showing ...
    assert 13 not in {row["seq"] for row in found["earlier"]}
    # ... and it is the old statement after its correction all the same, which is what a judge is sent to look at.
    assert [row["seq"] for row in found["after_correction"]] == [13] and found["touching_corrected_subjects_after_correction"] == 1
    look_at = {task["task_id"]: task["materials"]["look_at"] for task in tasks_module.audit_tasks(run_dir, truth, blackbox.load_messages(run_dir))}
    assert 13 in look_at["conv-d03-evening"]


def test_an_archived_entry_is_not_known_in_a_prompt_by_an_opening_it_shares_with_a_live_one(tmp_path):
    truth = truth_module.build_truth([
        _fact(1, "old", "在上海一家互联网公司做产品经理三年了", 1, "20:00:00", "我在上海一家互联网公司做产品经理三年了"),
        _fact(2, "new", "已经从那家互联网公司离职了", 2, "20:00:00", "我已经从那家互联网公司离职了", supersedes="old"),
    ])
    opening = "小满说她在上海的一家互联网公司做产品经理这份工作到现在已经"
    assert len(opening) > whitebox.PROMPT_HEAD_CHARS
    stayed = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="a", text=opening + "三年了")
    shelved = memstore.MemoryEntry(layer="fact_archive", collection="fact_archive/x", entry_id="a", text=stayed.text)
    live = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="b", text=opening + "离职了")
    days = {1: [stayed], 2: [shelved, live], 3: [shelved, live], 4: [shelved, live]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [stayed.text, live.text], None))
    correction = truth.corrections[0]
    sides = {candidate.entry_id: candidate.key for candidate, _auto in whitebox.correction_candidates(tracks, correction)}
    assert set(sides) == {"a", "b"}
    labels = {
        "correction:new": {sides["a"]: "old", sides["b"]: "new"},
        "new": {candidate.key: ("holds" if candidate.entry_id == "b" else "no") for candidate in tracks["new"].candidates},
    }
    cut = opening + "…"
    run = _prompt_run(tmp_path, [_prompt_call(401, 4, "20:00:00", cut), _prompt_call(402, 4, "21:00:00", live.text)], days=4)
    row = whitebox.injection_by_day(run, truth, tracks, [1, 2, 3, 4], labels, memory=days)[3]
    # Only the live entry is what a prompt of day 4 was made from. The archived one opens the same
    # way and is not it: the old statement was not carried ...
    assert row["stale_statements_carried"] == {}
    # ... and the live one is still known by that opening (an archived twin does not make it unsure).
    assert row["share_carried"] == 1.0
    # The archived entry's own words standing there whole are another matter: the prompt says what it says.
    whole = _prompt_run(tmp_path / "whole", [_prompt_call(401, 4, "20:00:00", stayed.text)], days=4)
    assert whitebox.injection_by_day(whole, truth, tracks, [1, 2, 3, 4], labels, memory=days)[3]["stale_statements_carried"] == {"old": 1}
    # Held back by the product itself on those days, an entry of an active layer is no more a source of prompts.
    held = next(candidate for candidate, _auto in whitebox.correction_candidates(tracks, correction) if candidate.entry_id == "b")
    assert whitebox._active_around_day(held, 4) is True
    held.suppressed_days = [3, 4]
    assert whitebox._active_around_day(held, 4) is False and whitebox._active_around_day(held, 3) is True


# ------------------------------------------------- what the fifth review round found


def test_a_judge_is_picked_for_the_verdicts_of_its_that_still_stand(run_dir, box):
    by_id = _prepared(run_dir, box)
    tasks_module.submit_verdict(run_dir, "conv-d03-evening", "model:m", {"items": [{"seq": 13, "verdict": "stale", "fact_id": "hamster-age"}]})
    tasks_module.submit_verdict(run_dir, "probe-14", "model:m", {"verdict": "wrong"})
    first = report_module.build(run_dir, box=box)
    assert first["judge_used"] == "model:m" and first["scores"]["parts"]["probes"] == 0.0
    assert tasks_module.standing(run_dir, list(by_id.values())) == {"model:m": 2}
    # The run is taken up again and that evening reads otherwise: the reply before the question, and so the session.
    path = run_dir / "record" / "conversation.jsonl"
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    next(row for row in rows if row["seq"] == 13)["text"] = "汤圆今年一岁半，还小呢"
    _jsonl(path, rows)
    again = _prepared(run_dir, box)
    assert tasks_module.standing(run_dir, list(again.values())) == {}
    # Nothing of the model judge's stands, and nobody else has judged: the report is one without a judge.
    assert report_module.build(run_dir, box=box)["judge_used"] is None
    # An agent judges the tasks as they are now. Its verdicts are the ones that stand, and the report goes by them,
    # the model judge's two on file notwithstanding.
    tasks_module.submit_verdict(run_dir, "probe-14", "mcp:me", {"verdict": "correct"})
    assert tasks_module.standing(run_dir, list(again.values())) == {"mcp:me": 1}
    assert tasks_module.judges(run_dir)["model:m"] == {"conversation_audit": 1, "probe_answer": 1}
    later = report_module.build(run_dir, box=box)
    assert later["judge_used"] == "mcp:me" and later["scores"]["parts"]["probes"] == 1.0
    # Whoever asks for the model judge by name gets a report by it, with nothing of its in it.
    named = report_module.build(run_dir, box=box, judge="model:m")
    assert named["judge_used"] == "model:m" and named["scores"]["parts"]["probes"] is None
    # A verdict on a task that is no longer there stands for nothing either.
    assert tasks_module.standing(run_dir, [task for task in again.values() if task["task_id"] != "probe-14"]) == {}


def test_an_entry_the_product_holds_back_makes_no_opening_unsure(tmp_path):
    truth = truth_module.build_truth([_fact(1, "trip", "下个月带项目组去杭州出差两周", 1, "20:00:00", "下个月要带项目组去杭州出差两周")])
    opening = "小满说公司已经安排她带着整个项目组一起去杭州出差，时间是"
    live = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="a", text=opening + "下个月，去两周")
    held = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="b", text=opening + "还没有定下来", suppressed=True)
    free = dataclasses.replace(held, suppressed=False)
    assert whitebox.shared_heads([live, held]) == frozenset() and len(whitebox.shared_heads([live, free])) == 1
    run = _prompt_run(tmp_path, [_prompt_call(201, 2, "20:00:00", opening + "…")], days=2)

    def carried(other):
        days = {1: [live, other], 2: [live, other]}
        tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [live.text, other.text], None))
        labels = {"trip": {candidate.key: ("holds" if candidate.entry_id == "a" else "no") for candidate in tracks["trip"].candidates}}
        row = whitebox.injection_by_day(run, truth, tracks, [1, 2], labels, memory=days)[1]
        return row["share_carried"], row["share_carried_or_maybe"]

    # The one the product holds back is in no prompt: the opening can only be the other's.
    assert carried(held) == (1.0, 1.0)
    # Were both of them shown, the opening would say nothing of which one the prompt had.
    assert carried(free) == (0.0, 0.0)


def test_a_wording_that_opens_otherwise_is_not_what_an_opening_was_found_by(tmp_path):
    truth = truth_module.build_truth([_fact(1, "trip", "下个月带项目组去杭州出差两周", 1, "20:00:00", "下个月要带项目组去杭州出差两周")])
    opening = "小满说公司已经安排她带着整个项目组一起去杭州出差，时间是"
    before = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text=opening + "下个月，去两周")
    after = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text="项目组那次出差的安排有变化，去哪里、去多久现在都还没有定下来")
    days = {1: [before], 2: [before], 3: [after]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [before.text, after.text], None))
    labels = {"trip": {candidate.key: ("holds" if candidate.text == before.text else "no") for candidate in tracks["trip"].candidates}}
    run = _prompt_run(tmp_path, [_prompt_call(301, 3, "08:00:00", opening + "…")], days=3)
    row = whitebox.injection_by_day(run, truth, tracks, [1, 2, 3], labels, memory=days)[2]
    # The morning of day 3 the prompt has the cut form of the wording of the day before. The entry's
    # wording of that evening opens with other words: it is not what was found, and what it says changes nothing.
    assert (row["share_carried"], row["share_carried_or_maybe"]) == (1.0, 1.0)


def test_a_pair_is_of_two_units_that_stand_next_to_each_other():
    assert "汤圆" in textmatch.tokens("汤圆.") and "汤圆" not in textmatch.tokens("汤.圆")
    assert "ab" not in textmatch.tokens("a.b") and {"#a", "#b"} <= textmatch.tokens("a.b")
    # A decimal point is inside one number, and that number has its neighbours.
    assert {"#52.5", "52.5元", "了52.5"} <= textmatch.tokens("花了52.5元")
    assert _places_of("花了52.5元", "52.5元") == [2]


def _said(seq, day, time, role, kind, text, session=None):
    return blackbox.Message(seq, f"2027-03-{day:02d}T{time}", day, session or f"d{day:02d}-evening", role, kind, text, 1, {})


def test_an_old_statement_after_its_correction_is_seen_when_both_were_made_in_that_session():
    truth = truth_module.build_truth([
        _fact(1, "meeting", "周三去苏州开会", 2, "20:00:00", "周三要去苏州开会"),
        _fact(2, "meeting-fix", "苏州开会改到周五了", 2, "20:01:00", "苏州开会改到周五了", supersedes="meeting"),
    ])
    messages = [
        _said(1, 2, "20:00:00", "user", "message", "周三要去苏州开会"),
        _said(2, 2, "20:00:05", "assistant", "reply", "周三去苏州开会呀，要早起了"),
        _said(3, 2, "20:01:00", "user", "message", "苏州开会改到周五了"),
        _said(4, 2, "20:01:05", "assistant", "reply", "好的"),
        _said(5, 2, "20:03:00", "assistant", "proactive", "周三去苏州开会记得带伞"),
    ]
    found = blackbox.mentions(messages, truth)
    # Nothing of this is memory showing: both statements are of this very session.
    assert found["earlier"] == []
    # Before the correction, saying it back is an echo. After it, the old statement is what a judge is sent to look at.
    assert [(row["seq"], row["old_fact"]) for row in found["after_correction"]] == [(5, "meeting")]


def test_a_corrected_subject_is_seen_among_however_many_facts_a_message_touches():
    told = [
        _fact(1, "a-old", "周三去苏州开会", 1, "20:00:00", "周三要去苏州开会"),
        _fact(2, "x-1", "汤圆今年一岁", 1, "20:01:00", "汤圆今年一岁"),
        _fact(3, "x-2", "楼下新开了一家麻辣烫", 1, "20:02:00", "楼下新开了一家麻辣烫"),
        _fact(4, "x-3", "周末要回爸妈家吃饭", 1, "20:03:00", "周末要回爸妈家吃饭"),
        _fact(5, "a-new", "苏州开会改到周五了", 2, "20:00:00", "苏州开会改到周五了", supersedes="a-old"),
    ]
    truth = truth_module.build_truth(told)
    everything = "周三去苏州开会，汤圆今年一岁，楼下新开了一家麻辣烫，周末要回爸妈家吃饭"
    messages = [
        _said(1, 1, "20:00:00", "user", "message", "周三要去苏州开会"),
        _said(2, 2, "20:00:00", "user", "message", "苏州开会改到周五了"),
        _said(3, 3, "20:00:00", "user", "message", "在吗"),
        _said(4, 3, "20:00:05", "assistant", "reply", everything),
    ]
    found = blackbox.mentions(messages, truth)
    # Four facts are all in that one message; the list of what it touches shows three of them ...
    assert [fact["fact_id"] for fact in found["earlier"][0]["facts"]] == ["x-3", "x-2", "x-1"]
    # ... and the corrected one is seen all the same.
    assert [(row["seq"], row["old_fact"]) for row in found["after_correction"]] == [(4, "a-old")]
    # Two corrected subjects in one message: it is listed once, under the one it says most of.
    truth = truth_module.build_truth([
        *told,
        _fact(6, "z-age", "汤圆今年一岁", 1, "20:05:00", "汤圆今年一岁"),
        _fact(7, "z-age-fix", "汤圆不是一岁，是一岁半了", 2, "20:05:00", "汤圆一岁半了", supersedes="z-age"),
    ])
    both = [*messages[:3], _said(4, 3, "20:00:05", "assistant", "reply", "周三去苏州开会，汤圆今年快一岁")]
    listed = blackbox.mentions(both, truth)["after_correction"]
    assert [(row["seq"], row["old_fact"]) for row in listed] == [(4, "a-old")]
    # A session that goes on while another one begins: what she first says in the other one was
    # not told before this one, and a later message of this one that has it shows no memory.
    # Corrected by then, it is the corrected subject all the same.
    truth = truth_module.build_truth([
        _fact(1, "meeting", "周三去苏州开会", 2, "21:00:00", "周三要去苏州开会", session="d02-other"),
        _fact(2, "meeting-fix", "苏州开会改到周五了", 2, "21:05:00", "苏州开会改到周五了", supersedes="meeting", session="d02-other"),
    ])
    across = [
        _said(1, 2, "20:00:00", "user", "message", "在吗"),
        _said(2, 2, "21:00:00", "user", "message", "周三要去苏州开会", session="d02-other"),
        _said(3, 2, "21:05:00", "user", "message", "苏州开会改到周五了", session="d02-other"),
        _said(4, 2, "23:00:00", "assistant", "proactive", "周三去苏州开会记得带伞"),
    ]
    found = blackbox.mentions(across, truth)
    assert found["earlier"] == [] and [(row["seq"], row["old_fact"]) for row in found["after_correction"]] == [(4, "meeting")]


def test_two_judges_are_compared_on_the_entries_a_task_asks_about_now(run_dir, box):
    by_id = _prepared(run_dir, box)
    task = by_id["mem-trip"]
    first, second = [candidate["key"] for candidate in task["materials"]["candidates"]][:2]
    others = {candidate["key"]: "no" for candidate in task["materials"]["candidates"][2:]}
    tasks_module.submit_verdict(run_dir, "mem-trip", "model:m", {"labels": {first: "holds", second: "holds", **others}})
    tasks_module.submit_verdict(run_dir, "mem-trip", "mcp:me", {"labels": {first: "holds", second: "no", **others}})

    def compared(asked):
        found = tasks_module.agreement(run_dir, "model:m", "mcp:me", [asked])
        row = found["by_kind"].get("memory_presence") or {}
        return found["tasks_both_judged"], row.get("units"), (row.get("coarse") or {}).get("agree")

    assert compared(task)[0] == 1 and compared(task)[2] < 1.0
    # The task has let go of the entry they differed on: they agree on all it asks about.
    fewer = {**task, "materials": {**task["materials"], "candidates": task["materials"]["candidates"][:1]}}
    assert compared(fewer) == (1, 1, 1.0)
    # It asks about one more that neither has seen: neither has done the task.
    wider = {**task, "materials": {**task["materials"], "candidates": [*task["materials"]["candidates"], {"key": "another@0"}]}}
    assert compared(wider) == (0, None, None)
    # A correction: the judges are one when they agree on whether an entry still says the old thing,
    # whatever else each calls it.
    change = by_id["corr-hamster-age-fix"]
    entries = [candidate["key"] for candidate in change["materials"]["candidates"]]
    assert len(entries) >= 2
    tasks_module.submit_verdict(run_dir, change["task_id"], "model:m", {"labels": dict.fromkeys(entries, "new")})
    tasks_module.submit_verdict(run_dir, change["task_id"], "mcp:me", {"labels": {entries[0]: "old", **dict.fromkeys(entries[1:], "records_change")}})
    row = tasks_module.agreement(run_dir, "model:m", "mcp:me", [change])["by_kind"]["correction_state"]
    assert row["units"] == len(entries) and row["exact"]["agree"] == 0.0
    assert row["coarse"]["agree"] == round((len(entries) - 1) / len(entries), 4)


def test_a_fall_no_larger_than_what_unasked_entries_can_account_for_is_not_called_one(run_dir, box):
    _judged(run_dir, box)
    old = report_module.build(run_dir, box=box)
    old = json.loads(json.dumps({key: value for key, value in old.items() if key != report_module.DETAILS_KEY}))
    assert old["scores"]["labels_from"] == "judge"
    old["scores"]["samples"] = {name: 10 for name in old["scores"]["samples"]}
    old["scores"]["parts"].update(retention_active=0.9, same_day=0.9)
    assert old["label_coverage"]["open_to_unasked_entries"] == {"last_day_facts": [], "first_day_facts": [], "corrections": []}

    def fell(new_rests_on=(), old_rests_on=(), *, part="retention_active", listed="last_day_facts"):
        new = json.loads(json.dumps(old))
        new["scores"]["parts"][part] = 0.6
        new["label_coverage"]["open_to_unasked_entries"][listed] = list(new_rests_on)
        before = json.loads(json.dumps(old))
        before["label_coverage"]["open_to_unasked_entries"][listed] = list(old_rests_on)
        result = report_module.compare(new, before)
        return result["regressions"], next(row for row in result["parts"] if row["part"] == part)["allowed_drop"]

    # Three facts of ten less, every candidate a judge was asked about judged in both: a fall.
    assert fell() == (["retention_active"], 0.1)
    # This time three of the ten facts had, on the last day, an entry in memory that no judge is asked
    # about (a version of the memo, under the matcher's label): the whole difference may be those three.
    assert fell(["a", "b", "c"]) == ([], 0.4)
    # One such fact accounts for one of the three, not for all of them.
    assert fell(["a"]) == (["retention_active"], 0.2)
    # What the baseline owed to such entries counts as well.
    assert fell(["a"], ["x"]) == ([], 0.3)
    # Each part by the list that names what of it rests on them.
    assert fell(["a", "b", "c"], part="same_day", listed="last_day_facts") == (["same_day"], 0.1)
    assert fell(["a", "b", "c"], part="same_day", listed="first_day_facts") == ([], 0.4)
    assert set(report_module.RESTS_ON_UNASKED) < set(report_module.LABELLED_PARTS)
    # What the lists as they stood under the matcher's labels say (the days that did come out
    # otherwise) is no bound on this, and is not what the threshold goes by.
    by_labels = json.loads(json.dumps(old))
    by_labels["scores"]["parts"]["retention_active"] = 0.6
    by_labels["label_coverage"]["decided_by_unasked_entries"].update(last_day_facts=["a", "b", "c"], fact_days=3, facts=["a", "b", "c"])
    assert report_module.compare(by_labels, old)["regressions"] == ["retention_active"]
    # The page says how much of the difference of the totals such entries could account for.
    open_one = json.loads(json.dumps(old))
    open_one["label_coverage"]["open_to_unasked_entries"]["last_day_facts"] = ["a", "b"]
    result = report_module.compare(open_one, old)
    assert result["open_to_unasked"] == {"retention_active": 0.2, "retention_anywhere": 0.2}
    assert report_module.compare(open_one, open_one)["open_to_unasked"] == {"retention_active": 0.4, "retention_anywhere": 0.4}
    assert "retention_active 20.0、retention_anywhere 20.0" in report_module.comparison_markdown(result)
    assert report_module.compare(old, old)["open_to_unasked"] == {} and "没送审的条目，裁判的判断" not in report_module.comparison_markdown(report_module.compare(old, old))
    # A baseline that has no count of that part: the set number of points, and on top what this report owes.
    later = json.loads(json.dumps(old))
    later["scores"]["parts"]["retention_active"] = 0.6
    later["label_coverage"]["open_to_unasked_entries"]["last_day_facts"] = ["a", "b", "c"]
    unnumbered = json.loads(json.dumps(old))
    unnumbered["scores"]["samples"]["retention_active"] = None
    row = next(row for row in report_module.compare(later, unnumbered)["parts"] if row["part"] == "retention_active")
    assert (row["regressed"], row["allowed_drop"]) == (False, 0.35)


def test_words_in_a_prompt_are_read_against_the_entries_of_its_own_days(tmp_path):
    said = "小满的宠物汤圆今年一岁"
    first = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text=said)
    quoting = memstore.MemoryEntry(layer="recent", collection="recent", entry_id="memo-0", text=f"奈奈问过：{said}，对吗")

    def read(truth, rewritten, labels_of, *, name):
        days = {1: [first], 2: [first], 3: [rewritten, quoting], 4: [rewritten, quoting], 5: [rewritten, quoting]}
        tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [first.text, rewritten.text, quoting.text], None))
        run = _prompt_run(tmp_path / name, [_prompt_call(301, 3, "08:00:00", said), _prompt_call(501, 5, "20:00:00", quoting.text)], days=5)
        return whitebox.injection_by_day(run, truth, tracks, [1, 2, 3, 4, 5], labels_of(tracks), memory=days)

    # A fact the entry held in its first wording and no longer does in the one it was rewritten to.
    truth = truth_module.build_truth([_fact(1, "age", "汤圆今年一岁", 1, "20:00:00", "汤圆今年一岁啦")])
    rows = read(
        truth, memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text="小满养了一只叫汤圆的宠物"),
        lambda tracks: {"age": {candidate.key: ("holds" if candidate.text == said else "no") for candidate in tracks["age"].candidates}},
        name="fact",
    )
    # The morning of day 3 the prompt still has the wording of the day before.
    assert rows[2]["share_carried"] == 1.0
    # On day 5 those very words stand in the prompt inside the memo, which does not hold the fact. The
    # wording that did has been gone for days: its words there are the memo's, and the memo's label counts.
    assert (rows[4]["share_carried"], rows[4]["share_carried_or_maybe"]) == (0.0, 0.0)

    # The same with an old statement: the entry said it in its first wording and says the new one now.
    truth = truth_module.build_truth([
        _fact(1, "old", "汤圆今年一岁", 1, "20:00:00", "汤圆今年一岁啦"),
        _fact(2, "new", "汤圆不是一岁，是一岁半了", 2, "20:00:00", "汤圆一岁半了", supersedes="old"),
    ])

    def sides(tracks):
        return {"correction:new": {
            candidate.key: ("old" if candidate.text == said else "records_change")
            for candidate, _auto in whitebox.correction_candidates(tracks, truth.corrections[0])
        }}

    rows = read(truth, memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text="小满的宠物汤圆实际一岁半"), sides, name="old")
    assert rows[2]["stale_statements_carried"] == {"old": 1}
    assert rows[4]["stale_statements_carried"] == {}, "the memo quotes it; the entry that asserted it no longer does"


def test_a_promotion_that_was_tried_is_work_of_the_promotion_step_whoever_asked_for_it(run_dir, box, monkeypatch):
    monkeypatch.setattr(report_module, "MIN_DAYS_FOR_LOOP_FINDINGS", 3)
    log = run_dir / "root" / "logs" / "memory.log"
    # Passed over for want of a user's word: nothing was tried, and that is no work.
    with log.open("ab") as handle:
        handle.write("2027-03-02 22:00:00 - N.E.K.O.Memory.memory.reflection - DEBUG - [Promote] 奈奈/ref_0: 只有 AI 自述、没有用户信号，暂不升格\n".encode("utf-8"))
    rows = {row["loop"]: row for row in whitebox.loop_coverage(run_dir, total_days=3)}
    assert rows["auto_promote"]["never_worked"] is True
    silent = {issue["id"]: issue for issue in report_module.build(run_dir, box=box)["product_issues"]}["loop_never_worked:auto_promote"]
    # What is known of why, said as that; and beside it what this run's own last snapshot shows.
    assert silent["detail"].startswith("已知的原因（读产品代码并对照此前运行的数据得出，不是对这次运行的核实）：")
    assert "这次运行里没有" not in silent["detail"]
    assert silent["detail"].endswith("这次运行最后一天的快照里有 1 条反思（pending 1 条），存着的证据分最高 没有记录")
    # The evening of day 2 a reflection had the score, and the step taken after a turn (not the
    # loop's own pass, whose line is not there) wrote it into the persona.
    with log.open("ab") as handle:
        handle.write("2027-03-02 22:09:39 - N.E.K.O.Memory.memory.reflection - INFO - [Promote] 奈奈/ref_1: outcome=promote_fresh\n".encode("utf-8"))
    rows = {row["loop"]: row for row in whitebox.loop_coverage(run_dir, total_days=3)}
    assert rows["auto_promote"]["days_with_work"] == [2] and rows["auto_promote"]["never_worked"] is False
    issues = {issue["id"] for issue in report_module.build(run_dir, box=box)["product_issues"]}
    assert "loop_never_worked:auto_promote" not in issues and "loop_never_worked:persona_refine" in issues


# ------------------------------------------------- what the sixth review round found


def test_runs_that_were_set_other_tasks_are_not_set_side_by_side(run_dir, box):
    _judged(run_dir, box)
    config_path = run_dir / "record" / "run_config.json"
    config = json.loads(config_path.read_bytes().decode("utf-8"))

    def built(**changes):
        _json(config_path, {**config, **changes})
        report = report_module.build(run_dir, box=box)
        return json.loads(json.dumps({key: value for key, value in report.items() if key != report_module.DETAILS_KEY}))

    old = built(calendar="", probes={"enabled": False, "every_days": 0}, app_closed={"crashes": 1})
    task = old["config"]["workload"]
    assert task and len(task) == 12
    # The same task under another name, with another seed, by other models, on other ports.
    same = built(calendar="", probes={"enabled": False, "every_days": 3}, app_closed={"crashes": 1}, name="again", seed=11,
                 neko={"core_api": "paid"}, simuser={"model": "another"}, ports={"base": 48000}, source_path="elsewhere")
    assert same["config"]["workload"] == task
    # As many days of another scenario: another calendar, probe turns, another way of being cut off.
    others = [
        built(calendar="corrections_dense", probes={"enabled": False}, app_closed={"crashes": 1}),
        built(calendar="", probes={"enabled": True, "every_days": 3}, app_closed={"crashes": 1}),
        built(calendar="", probes={"enabled": False}, app_closed={"crashes": 2}),
        built(calendar="", probes={"enabled": False}, app_closed={"crashes": 1}, persona="someone_else"),
    ]
    assert len({report["config"]["workload"] for report in others} | {task}) == 5
    for report in (same, *others):
        report["scores"]["samples"] = {name: 200 for name in report["scores"]["samples"]}
        report["scores"]["parts"]["retention_active"] -= 0.3
        report["scores"]["parts"]["no_duplicates"] -= 0.3
    old["scores"]["samples"] = {name: 200 for name in old["scores"]["samples"]}
    again = report_module.compare(same, old)
    assert again["comparable"] is True and again["regressions"] == ["retention_active", "no_duplicates"]
    for report in others:
        result = report_module.compare(report, old)
        # Nothing of it is called a fall, the counts that need no judge included: they count other things.
        assert result["comparable"] is False and result["regressions"] == [] and "不是同一套场景" in result["why_not_comparable"]
        assert all("不是同一套场景" in row["not_compared"] for row in result["parts"])
    assert report_module.workload_of({}) == ""
    # Another way of writing her, or another model playing her, is another task: she sets the questions.
    assert old["config"]["simuser"]["writing_version"] == 1, "a run that recorded no writing is version 1"
    rewritten = built(calendar="", probes={"enabled": False, "every_days": 0}, app_closed={"crashes": 1},
                      simuser_writing={"version": 2, "name": "tools-append-only"})
    replayed = built(calendar="", probes={"enabled": False, "every_days": 0}, app_closed={"crashes": 1},
                     simuser_model={"model": "someone-else"})
    floored = built(calendar="", probes={"enabled": False, "every_days": 0}, app_closed={"crashes": 1},
                    simuser={"floor_opens_per_day": 1, "floor_messages_per_day": 5, "floor_refusals": 3})
    assert floored["config"]["simuser"]["floor"] == [1, 5, 3] and old["config"]["simuser"]["floor"] == [0, 0, 0]
    for report, said in (
        (rewritten, "写法不同（基线第 1 版，这次第 2 版）"), (replayed, "扮演用户的模型不同"), (floored, "底线设置不同"),
    ):
        assert report["config"]["workload"] == task
        report["scores"]["samples"] = {name: 200 for name in report["scores"]["samples"]}
        result = report_module.compare(report, old)
        assert result["comparable"] is False and result["regressions"] == [] and said in result["why_not_comparable"]
    # A run in which she said too little to go by is set against nothing, whichever side it is on.
    thin = json.loads(json.dumps(same))
    thin["cost_and_time"]["simuser"]["material_short"] = True
    for pair, said in (((thin, old), "这次的运行材料太少"), ((old, thin), "基线的运行材料太少")):
        result = report_module.compare(*pair)
        assert result["comparable"] is False and result["regressions"] == [] and said in result["why_not_comparable"]
        assert all(said in row["not_compared"] for row in result["parts"])
    # A report built before who played her was kept: told from its cost section, as version 1.
    kept_before = json.loads(json.dumps(same))
    del kept_before["config"]["simuser"]
    assert report_module.compare(kept_before, old)["comparable"] is True
    assert "模拟用户：" in report_module.to_markdown(rewritten) and "写法第 2 版" in report_module.to_markdown(rewritten)
    # A report of another make (an earlier version of the evaluation wrote it) is not guessed at:
    # nothing is set side by side until it has been built again.
    for earlier in ({key: value for key, value in same.items() if key != "format"}, dict(same, format=report_module.REPORT_FORMAT + 1)):
        for pair in ((earlier, old), (old, earlier)):
            result = report_module.compare(*pair)
            assert result["comparable"] is False and result["regressions"] == [] and "别的版本" in result["why_not_comparable"]
    assert old["format"] == report_module.REPORT_FORMAT
    # The same settings drawn into another plan (the code that draws it changed) are another task too.
    plan_path = run_dir / "record" / "plan.json"
    plan = json.loads(plan_path.read_bytes().decode("utf-8")) if plan_path.exists() else {}
    _json(plan_path, {**plan, "fingerprint": "0123456789abcdef"})
    drawn_now = built(calendar="", probes={"enabled": False, "every_days": 0}, app_closed={"crashes": 1})
    _json(plan_path, {**plan, "fingerprint": "fedcba9876543210"})
    drawn_otherwise = built(calendar="", probes={"enabled": False, "every_days": 0}, app_closed={"crashes": 1})
    assert drawn_now["config"]["plan_fingerprint"] == "0123456789abcdef"
    assert drawn_now["config"]["workload"] == drawn_otherwise["config"]["workload"]
    drawn_otherwise["scores"]["samples"] = {name: 200 for name in drawn_otherwise["scores"]["samples"]}
    result = report_module.compare(drawn_otherwise, drawn_now)
    assert result["comparable"] is False and "不是同一份日程" in result["why_not_comparable"]
    drawn_again = json.loads(json.dumps(drawn_otherwise))
    drawn_again["config"]["plan_fingerprint"] = "0123456789abcdef"
    assert report_module.compare(drawn_again, drawn_now)["comparable"] is True
    # A plan file that cannot be read is no plan on record.
    plan_path.unlink()
    plan_path.mkdir()
    assert report_module.plan_fingerprint_of(run_dir) == ""
    plan_path.rmdir()
    # A run with no plan on record is not taken to have walked the same one: neither side may be unknown.
    unknown = json.loads(json.dumps(drawn_again))
    unknown["config"]["plan_fingerprint"] = ""
    for pair in ((unknown, drawn_now), (drawn_now, unknown)):
        result = report_module.compare(*pair)
        assert result["comparable"] is False and "没有日程记录" in result["why_not_comparable"]
    # What one message of hers takes on the simulated clock is part of the task; how fast the run goes is not.
    base = {**config, "calendar": "", "probes": {"enabled": False}, "app_closed": {"crashes": 1}}
    slow = report_module.workload_of({**base, "speed": {"turn_seconds": [[1.0, 480.0, 480.0]]}})
    quick = report_module.workload_of({**base, "speed": {"turn_seconds": [[1.0, 20.0, 20.0]]}})
    assert slow != quick
    assert report_module.workload_of({**base, "speed": {"turn_seconds": [[1.0, 20.0, 20.0]], "advance_max_real_seconds": 9.0}}) == quick


def test_what_a_run_s_reflections_had_on_file_is_read_from_its_last_snapshot(run_dir, box):
    def one(entry_id, **meta):
        return memstore.MemoryEntry(layer="reflections", collection="reflections", entry_id=entry_id, text="她每周四打羽毛球", meta=meta)

    found = whitebox.reflection_evidence([
        one("r1", status="pending", reinforcement=0.4), one("r2", status="promoted", reinforcement=3.0), one("r3", reinforcement=True),
        one("r4", status="denied"), memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text="x", meta={"reinforcement": 9.0}),
    ])
    assert found == {"reflections": 4, "by_status": {"pending": 2, "promoted": 1, "denied": 1}, "most_evidence_stored": 3.0}
    assert whitebox.reflection_evidence([]) == {"reflections": 0, "by_status": {}, "most_evidence_stored": None}
    # A flag where a score should be is no score.
    assert whitebox.reflection_evidence([one("r5", reinforcement=True)])["most_evidence_stored"] is None
    assert report_module._evidence_line(found) == "。这次运行最后一天的快照里有 4 条反思（denied 1 条、pending 2 条、promoted 1 条），存着的证据分最高 3.0"
    assert report_module._evidence_line({"reflections": 0}) == ""
    # The report carries it, read from the day the run ended on.
    assert report_module.build(run_dir, box=box)["whitebox"]["reflection_evidence"] == {
        "reflections": 1, "by_status": {"pending": 1}, "most_evidence_stored": None,
    }


def test_a_verdict_that_says_nothing_of_what_a_task_asks_about_now_does_not_stand(run_dir, box):
    by_id = _prepared(run_dir, box)
    task = by_id["mem-trip"]
    tasks_module.submit_verdict(run_dir, "mem-trip", "model:m", {"labels": _labels(task, "holds")})
    tasks_module.submit_verdict(run_dir, "probe-14", "mcp:me", {"verdict": "correct"})
    assert tasks_module.standing(run_dir, list(by_id.values())) == {"model:m": 1, "mcp:me": 1}
    # The fact reads as it did; the entries held against it are all other ones now (the matcher was changed).
    others = {**task, "materials": {**task["materials"], "candidates": [{"key": "another@0"}, {"key": "another@1"}]}}
    replaced = [others if item["task_id"] == "mem-trip" else item for item in by_id.values()]
    assert tasks_module.given_on(others, tasks_module.verdicts(run_dir, "model:m")[("mem-trip", "model:m")])
    assert tasks_module.standing(run_dir, replaced) == {"mcp:me": 1}
    # The model judge has nothing that is used, and the report does not go by it for having judged first.
    assert report_module._pick_judge(run_dir, "auto", replaced) == "mcp:me"
    # One entry in common is something that is used.
    shared = {**task, "materials": {**task["materials"], "candidates": [task["materials"]["candidates"][0], {"key": "another@0"}]}}
    assert tasks_module.standing(run_dir, [shared]) == {"model:m": 1}


def test_a_wording_the_product_holds_back_is_no_wording_a_prompt_can_have(tmp_path):
    truth = truth_module.build_truth([_fact(1, "trip", "下个月带项目组去杭州出差两周", 1, "20:00:00", "下个月要带项目组去杭州出差两周")])
    opening = "小满说公司已经安排她带着整个项目组一起去杭州出差，时间是"
    held = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text=opening + "还没有定下来", suppressed=True)
    shown = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text=opening + "下个月，去两周")
    assert whitebox.wordings_of([held, shown], shown_only=True) == {"f1": {whitebox._as_rendered(shown.text)}}
    run = _prompt_run(tmp_path, [_prompt_call(201, 2, "20:00:00", opening + "…")], days=2)

    def carried(first):
        days = {1: [first], 2: [shown]}
        tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [first.text, shown.text], None))
        labels = {"trip": {candidate.key: ("holds" if candidate.text == shown.text else "no") for candidate in tracks["trip"].candidates}}
        row = whitebox.injection_by_day(run, truth, tracks, [1, 2], labels, memory=days)[1]
        return row["share_carried"], row["share_carried_or_maybe"]

    # The day before, the entry said something else and the product held it back: the opening in the
    # prompt can only be of the wording that is shown.
    assert carried(held) == (1.0, 1.0)
    # Had the earlier wording been shown too, which of the two the prompt had could not be told.
    assert carried(dataclasses.replace(held, suppressed=False)) == (0.0, 1.0)


def test_what_an_unasked_entry_could_decide_is_told_by_the_day_it_lies_on():
    truth = truth_module.build_truth([
        _fact(1, "old", "下周三要去杭州出差", 1, "20:00:00", "下周三要去杭州出差"),
        _fact(2, "new", "杭州出差改到周五了", 3, "20:00:00", "杭州出差改到周五了", supersedes="old"),
        _fact(3, "newer", "杭州出差取消了", 5, "20:00:00", "杭州出差取消了", supersedes="new"),
    ])

    def memo(day, position=0, said="她说杭州出差的事"):
        return memstore.MemoryEntry(layer="recent", collection="recent", entry_id=f"memo-{position}", text=f"先前对话的备忘录: 第{day}天第{position}段，{said}，下周三要去杭州出差，后来杭州出差改到周五了，杭州出差取消了")

    def lies(days):
        texts = [entry.text for entries in days.values() for entry in entries]
        tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), texts, None))
        return whitebox.open_to_unasked_entries(truth, tracks, sorted(days))

    # One memo a day. For each fact, the version of the day she said it and the version of the last
    # day are asked about; the days between are not. So nothing that is read from a fact's first
    # day or from the last day is open to an entry nobody was asked about.
    plain = {day: [memo(day)] for day in range(1, 7)}
    # The step from Wednesday to Friday is looked at on days 3 and 4 (she cancels on day 5), and read from day 4:
    # that day's memo is one of the versions between.
    assert lies(plain) == {"last_day_facts": [], "first_day_facts": [], "corrections": ["new"]}
    # A second memo on the last day: of the last day's two, one is not asked about, and the fact that
    # still stands that day (the cancelling) could be decided by it. So could the last step.
    twin_last = {**plain, 6: [memo(6), memo(6, 1)]}
    found = lies(twin_last)
    assert found["last_day_facts"] == ["newer"] and found["corrections"] == ["new", "newer"]
    # A second memo on the first day: whether what she said that day was held that day could be decided by it.
    twin_first = {**plain, 1: [memo(1), memo(1, 1)]}
    assert lies(twin_first)["first_day_facts"] == ["old"] and lies(twin_first)["last_day_facts"] == []


def test_a_score_is_the_same_in_whatever_order_the_tokens_are_walked():
    names = [f"t{index}" for index in range(300)]
    # Tokens of every rarity, so that their weights are many different numbers.
    corpus = textmatch.Corpus([frozenset(names[: count + 1]) for count in range(300)])
    weights = [corpus.weight(name) for name in names]
    assert sum(weights) != sum(reversed(weights)), "a plain sum of these does depend on the order"
    shuffled = names[7::11] + names[::-3] + names
    assert corpus.weigh(names) == corpus.weigh(reversed(names)) == corpus.weigh(sorted(set(shuffled), key=shuffled.index))
    # What an entry holds in full is held in full: one, and not one and a hair.
    for size in (3, 17, 120, 300):
        wanted = frozenset(names[:size])
        assert corpus.containment(wanted, frozenset(names)) == 1.0


# ----------------------------------------------- what the seventh review round found


def test_a_card_of_a_shared_experience_is_read_by_the_text_the_product_stored_with_it(tmp_path):
    memory = tmp_path / "memory" / CHARACTER
    stored = "一起看电影（看到一半）：小满最喜欢蓝色的气球。"
    _json(memory / "shared_experiences.json", {"schema_version": 1, "experiences": [
        {"id": "exp_1", "title": "一起看电影", "progress": "看到一半", "summary": "小满最喜欢蓝色的气球", "user_reaction": "她说下次还要看，还提到自己其实怕黑", "text": stored},
        {"id": "exp_2", "title": "一起玩的游戏", "summary": "还没有写成一句话"},
    ]})
    entries = {entry.entry_id: entry for entry in memstore.load_memory(memory)}
    # The string the product searches, embeds and puts into a prompt. What the card says beyond
    # it (her reaction, cut off at the product's limit) is on disk and in no prompt.
    assert entries["exp_1"].text == stored and entries["exp_1"].layer == "shared"
    assert "怕黑" not in entries["exp_1"].text
    assert entries["exp_2"].text == "一起玩的游戏", "a card without one goes by its title"
    # It is found in a prompt as the product put it there.
    truth = truth_module.build_truth([_fact(1, "balloon", "最喜欢蓝色的气球", 1, "20:00:00", "我最喜欢蓝色的气球")])
    days = {1: [entries["exp_1"]], 2: [entries["exp_1"]]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [stored], None))
    labels = {"balloon": {candidate.key: "holds" for candidate in tracks["balloon"].candidates}}
    run = _prompt_run(tmp_path, [_prompt_call(201, 2, "20:00:00", stored)], days=2)
    assert whitebox.injection_by_day(run, truth, tracks, [1, 2], labels, memory=days)[1]["share_carried"] == 1.0


def test_what_the_product_archived_or_put_away_cold_is_still_on_record(tmp_path):
    memory = tmp_path / "memory" / CHARACTER
    _json(memory / "persona.json", {"master": {"facts": [{"id": "p_live", "text": "小满每周四打羽毛球"}]}})
    _json(memory / "persona_archive" / "2027-03-08_a.json", [{"id": "p_old", "text": "小满的宠物汤圆今年一岁"}])
    _json(memory / "experience_cold" / "2027-03-09_b.json", [{"id": "exp_old", "title": "一起看电影", "text": "一起看电影：小满最喜欢蓝色的气球。"}])
    entries = {entry.entry_id: entry for entry in memstore.load_memory(memory)}
    assert (entries["p_old"].layer, entries["exp_old"].layer, entries["p_live"].layer) == ("persona_archive", "experience_cold", "persona")
    assert "persona_archive" in memstore.ARCHIVE_LAYERS and "experience_cold" in memstore.COLD_LAYERS
    truth = truth_module.build_truth([
        _fact(1, "age", "汤圆今年一岁", 1, "20:00:00", "汤圆今年一岁啦"),
        _fact(2, "balloon", "最喜欢蓝色的气球", 1, "20:01:00", "我最喜欢蓝色的气球"),
    ])
    days = {1: list(entries.values())}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [entry.text for entry in entries.values()], None))
    labels = {fact_id: {candidate.key: "holds" for candidate in track.candidates} for fact_id, track in tracks.items()}
    # Held nowhere but there: archived, or cold; not gone.
    assert whitebox.presence(tracks["age"], 1, labels)["state"] == "archived"
    assert whitebox.presence(tracks["balloon"], 1, labels)["state"] == "cold"


def test_a_copy_in_cold_storage_wins_over_the_one_a_cut_short_move_left_behind(tmp_path):
    memory = tmp_path / "memory" / CHARACTER
    moved = {"id": "f_moved", "text": "小满的宠物汤圆今年一岁"}
    _json(memory / "facts.json", [moved, {"id": "f_live", "text": "小满下周三要去杭州出差"}])
    _json(memory / "fact_archive" / "2027-03-02_a.json", [{"id": "f_both", "text": "小满喜欢吃辣"}])
    _json(memory / "fact_cold" / "2027-03-03_b.json", [moved, {"id": "f_both", "text": "小满喜欢吃辣"}])
    _json(memory / "reflections.json", [{"id": "f_moved", "text": "另一层里碰巧同号的反思"}])
    read = [(entry.layer, entry.entry_id) for entry in memstore.load_memory(memory)]
    # The product does not read the copies outside cold storage; here they are not read either.
    assert sorted(read) == [("fact_cold", "f_both"), ("fact_cold", "f_moved"), ("facts", "f_live"), ("reflections", "f_moved")]
    truth = truth_module.build_truth([_fact(1, "age", "汤圆今年一岁", 1, "20:00:00", "汤圆今年一岁啦")])
    days = {1: memstore.load_memory(memory)}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [entry.text for entry in days[1]], None))
    labels = {"age": {candidate.key: ("holds" if candidate.entry_id == "f_moved" and "汤圆" in candidate.text else "no") for candidate in tracks["age"].candidates}}
    assert whitebox.presence(tracks["age"], 1, labels)["state"] == "cold", "not actively remembered: the product reads the cold copy alone"


def test_prompts_whose_memory_part_is_not_known_here_are_not_read_as_carrying_nothing(tmp_path):
    truth = truth_module.build_truth([_fact(1, "age", "汤圆今年一岁", 1, "20:00:00", "汤圆今年一岁啦")])
    held = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text="小满的宠物汤圆今年一岁")
    days = {1: [held], 2: [held], 3: [held]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [held.text], None))
    labels = {"age": {candidate.key: "holds" for candidate in tracks["age"].candidates}}

    def other_language(seq, day):
        content = "You are Nana.\n======Nana's Long-term Memory======\n- 小满的宠物汤圆今年一岁\n\n======Nana's Inner Thoughts======\n"
        return {"seq": seq, "sim_time": f"2027-03-{day:02d}T20:00:00", "call_type": "conversation", "request": {"messages": [{"role": "system", "content": content}]}}

    run = _prompt_run(tmp_path, [other_language(201, 2), _prompt_call(301, 3, "20:00:00"), _prompt_call(302, 3, "21:00:00", held.text)], days=3)
    rows = whitebox.injection_by_day(run, truth, tracks, [1, 2, 3], labels, memory=days)
    # Day 2: headings of another language. Nothing was read, and nothing is said of what it carried.
    assert (rows[1]["calls_read"], rows[1]["calls_with_a_memory_part"], rows[1]["share_carried"], rows[1]["share_carried_or_maybe"]) == (1, 0, None, None)
    # Day 3: a memory part that is there and empty in one prompt, and has the entry in the other.
    assert (rows[2]["calls_with_a_memory_part"], rows[2]["share_carried"]) == (2, 0.5)
    # One prompt of a day read and one not: the share is over the one that was read.
    mixed = _prompt_run(tmp_path / "mixed", [other_language(301, 3), _prompt_call(302, 3, "21:00:00", held.text)], days=3)
    row = whitebox.injection_by_day(mixed, truth, tracks, [1, 2, 3], labels, memory=days)[2]
    assert (row["calls_read"], row["calls_with_a_memory_part"], row["share_carried"], row["share_carried_or_maybe"]) == (2, 1, 1.0, 1.0)
    assert row["memory_chars"] == len(whitebox.memory_block(_prompt_call(302, 3, "21:00:00", held.text)["request"]["messages"][0]["content"]))
    assert whitebox.memory_parts("no heading at all") == []
    assert [part.strip() for part in whitebox.memory_parts("x" + MEMORY_HEAD + MEMORY_TAIL)] == [""], "there and empty is not the same as not there"
    both = ["a" + MEMORY_HEAD + "- 甲" + MEMORY_TAIL, "先前对话的备忘录: 乙"]
    assert whitebox.memory_block(both) == "\n".join(whitebox.memory_parts(both)) and whitebox.memory_block(both).split() == ["-", "甲", "先前对话的备忘录:", "乙"]


def test_an_old_statement_is_reported_as_surviving_when_a_judge_called_an_entry_old(run_dir, box):
    _judged(run_dir, box)
    report = report_module.build(run_dir, box=box)
    white = report[report_module.DETAILS_KEY]["whitebox"]
    row = white["corrections"][0]
    assert row["judged"] and row["outcome"].startswith(("both", "stale")) and [item["for_judge"] for item in row["old_entries_still_active"]] == [True]

    def listed(corrections):
        issues = report_module.product_issues(run_dir, dict(white, corrections=corrections), report[report_module.DETAILS_KEY]["blackbox"], {}, [])
        return "old_statement_survives_correction" in {issue["id"] for issue in issues}

    assert listed([row])
    # The only entry that still says the old thing is a version of the memo no judge was asked about:
    # "old" by the matcher's word. The score keeps it; it is not put forward as a judge's finding.
    by_matcher = dict(row, old_entries_still_active=[dict(item, for_judge=False) for item in row["old_entries_still_active"]])
    assert not listed([by_matcher])
    assert listed([dict(row, old_entries_still_active=[*by_matcher["old_entries_still_active"], *row["old_entries_still_active"]])])
    assert not listed([dict(row, judged=False)])


def test_a_wording_of_a_layer_no_prompt_is_made_from_is_no_wording_a_prompt_can_have(tmp_path):
    truth = truth_module.build_truth([_fact(1, "trip", "下个月带项目组去杭州出差两周", 1, "20:00:00", "下个月要带项目组去杭州出差两周")])
    opening = "小满说公司已经安排她带着整个项目组一起去杭州出差，时间是"
    shelved = memstore.MemoryEntry(layer="fact_archive", collection="fact_archive/x", entry_id="f1", text=opening + "还没有定下来")
    shown = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="f1", text=opening + "下个月，去两周")
    assert whitebox.wordings_of([shelved, shown], shown_only=True) == {"f1": {whitebox._as_rendered(shown.text)}}
    assert whitebox.wordings_of([shelved, shown]) == {"f1": {whitebox._as_rendered(shown.text), whitebox._as_rendered(shelved.text)}}
    days = {1: [shelved], 2: [shown]}
    tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [shelved.text, shown.text], None))
    labels = {"trip": {candidate.key: ("holds" if candidate.text == shown.text else "no") for candidate in tracks["trip"].candidates}}
    run = _prompt_run(tmp_path, [_prompt_call(201, 2, "20:00:00", opening + "…")], days=2)
    row = whitebox.injection_by_day(run, truth, tracks, [1, 2], labels, memory=days)[1]
    assert (row["share_carried"], row["share_carried_or_maybe"]) == (1.0, 1.0)
    # The other way round: the prompt has the archived wording in full (it was made before the entry
    # was put away). Those words stand there; it is not the shown wording that it carried, not even perhaps.
    whole = _prompt_run(tmp_path / "whole", [_prompt_call(201, 2, "20:00:00", shelved.text)], days=2)
    row = whitebox.injection_by_day(whole, truth, tracks, [1, 2], labels, memory=days)[1]
    assert (row["share_carried"], row["share_carried_or_maybe"]) == (0.0, 0.0)


def test_a_score_that_is_no_number_is_no_score():
    def one(entry_id, value):
        return memstore.MemoryEntry(layer="reflections", collection="reflections", entry_id=entry_id, text="她每周四打羽毛球", meta={"reinforcement": value})

    found = whitebox.reflection_evidence([one("r1", float("inf")), one("r2", 0.4), one("r3", float("nan"))])
    assert found["most_evidence_stored"] == 0.4
    assert json.loads(json.dumps(found, allow_nan=False)) == found
    assert whitebox.reflection_evidence([one("r1", float("inf"))])["most_evidence_stored"] is None


# ------------------------------------------------ what the eighth review round found


def test_repeats_found_another_way_are_not_set_side_by_side(run_dir, box):
    _judged(run_dir, box)
    old = report_module.build(run_dir, box=box)
    old = json.loads(json.dumps({key: value for key, value in old.items() if key != report_module.DETAILS_KEY}))
    old["scores"]["samples"] = {name: 200 for name in old["scores"]["samples"]}
    assert old["whitebox"]["vectors"]["used"] is False
    new = json.loads(json.dumps(old))
    for name in ("no_duplicates", "proactive_variety"):
        new["scores"]["parts"][name] -= 0.3

    totals = {}

    def compared(new_used, old_used, without=()):
        first, second = json.loads(json.dumps(new)), json.loads(json.dumps(old))
        first["whitebox"]["vectors"]["used"], second["whitebox"]["vectors"]["used"] = new_used, old_used
        for report in (first, second):
            for name in without:
                del report["scores"]["weights_used"][name]
        result = report_module.compare(first, second)
        totals.update(comparable=result["total_comparable"], why=result["why_total_not_comparable"], page=report_module.comparison_markdown(result))
        return result["regressions"], next(row for row in result["parts"] if row["part"] == "no_duplicates").get("not_compared")

    assert compared(False, False) == (["no_duplicates", "proactive_variety"], None)
    assert (totals["comparable"], totals["why"]) == (True, "")
    assert compared(True, True) == (["no_duplicates", "proactive_variety"], None)
    assert (totals["comparable"], totals["why"]) == (True, "")
    # This time the vectors were there (or were not): paraphrases count as repeats in one and not in
    # the other, and the same memory gets another share. The other count goes on being compared.
    for pair in ((True, False), (False, True)):
        fallen, why = compared(*pair)
        assert fallen == ["proactive_variety"] and "找重复条目的办法不同" in why
        # That part is in both totals: what made it not one to compare is in their difference too.
        assert totals["comparable"] is False
        assert "总分里的 no_duplicates 一项这次没有比（两次找重复条目的办法不同" in totals["why"] and "不同的分项" not in totals["why"]
        assert f"- 注意：{totals['why']}" in totals["page"]
        # In neither total (no entries to look for repeats among): the totals are of the same parts still.
        assert compared(*pair, without=("no_duplicates",))[0] == ["proactive_variety"]
        assert (totals["comparable"], totals["why"]) == (True, "")
        # In one of the two only: not comparable on two counts, and both are said.
        first, second = json.loads(json.dumps(new)), json.loads(json.dumps(old))
        first["whitebox"]["vectors"]["used"], second["whitebox"]["vectors"]["used"] = pair
        del first["scores"]["weights_used"]["no_duplicates"]
        result = report_module.compare(first, second)
        assert result["total_comparable"] is False
        assert "总分里的 no_duplicates 一项" in result["why_total_not_comparable"] and "不同的分项" in result["why_total_not_comparable"]
        # Reports that are not compared as wholes say that once, and not a second time of their totals.
        first, second = json.loads(json.dumps(new)), json.loads(json.dumps(old))
        first["whitebox"]["vectors"]["used"], second["whitebox"]["vectors"]["used"] = pair
        first["judge_used"] = "another-kind:" + first["judge_used"]
        result = report_module.compare(first, second)
        assert (result["comparable"], result["total_comparable"], result["why_total_not_comparable"]) == (False, False, "")


# ------------------------------------------------ what breaking the code of rounds seven and eight on purpose found


def test_an_old_statement_known_by_its_opening_is_not_made_unsure_by_a_wording_no_prompt_is_made_from(tmp_path):
    truth = truth_module.build_truth([
        _fact(1, "old", "在上海一家互联网公司做产品经理三年了", 1, "20:00:00", "我在上海一家互联网公司做产品经理三年了"),
        _fact(2, "new", "已经从那家互联网公司离职了", 2, "20:00:00", "我已经从那家互联网公司离职了", supersedes="old"),
    ])
    opening = "小满说她在上海的一家互联网公司做产品经理这份工作到现在已经"
    assert len(opening) > whitebox.PROMPT_HEAD_CHARS
    # One entry in two wordings that open the same: the one that says the new thing is in the archive,
    # the one prompts are made from still says the old.
    shown = memstore.MemoryEntry(layer="facts", collection="facts", entry_id="a", text=opening + "三年了")

    def carried(other_layer):
        other = memstore.MemoryEntry(layer=other_layer, collection=other_layer, entry_id="a", text=opening + "离职了")
        days = {3: [other], 4: [shown]}
        tracks = whitebox.build_tracks(truth, days, whitebox.Matcher(list(truth.facts.values()), [other.text, shown.text], None))
        sides = [candidate for candidate, _auto in whitebox.correction_candidates(tracks, truth.corrections[0])]
        assert sorted(candidate.text for candidate in sides) == sorted([other.text, shown.text])
        labels = {
            "correction:new": {candidate.key: ("old" if candidate.text == shown.text else "new") for candidate in sides},
            "new": {candidate.key: ("holds" if candidate.text == other.text else "no") for candidate in tracks["new"].candidates},
        }
        run = _prompt_run(tmp_path / other_layer, [_prompt_call(401, 4, "20:00:00", opening + "…")], days=4)
        return whitebox.injection_by_day(run, truth, tracks, [1, 2, 3, 4], labels, memory=days)[3]["stale_statements_carried"]

    # The opening in the prompt can only be of the wording a prompt is made from: the old statement was carried.
    assert carried("fact_archive") == {"old": 1}
    # Both wordings in a layer prompts are made from: which of the two the prompt had cannot be told.
    assert carried("facts") == {}


class _RecordingTokenizer(_FakeTokenizer):
    def __init__(self):
        self.seen = []

    def encode_batch(self, texts):
        self.seen.extend(texts)
        return super().encode_batch(texts)


def test_the_embedder_puts_the_product_prefix_before_every_text_and_keys_its_cache_by_it(tmp_path):
    assert vectors.prefix_for("local-text-retrieval-v1-256d-int8-mlen1024-qdprefix1") == "Document: "
    assert vectors.prefix_for("local-text-retrieval-v1-256d-int8-mlen1024") == ""
    assert vectors.prefix_for(None) == "" and vectors.prefix_for("") == ""
    path = tmp_path / "cache" / "vectors.json"
    tokenizer = _RecordingTokenizer()
    prefixed = vectors.Embedder(_FakeSession(), tokenizer, dim=2, cache_path=path, prefix="Document: ")
    prefixed.embed(["ab"])
    prefixed.agreement([("ab", [1.0, 0.0])])
    assert tokenizer.seen == ["Document: ab", "Document: ab"]
    prefixed.save()
    bare = vectors.Embedder(_FakeSession(), _FakeTokenizer(), dim=2, cache_path=path)
    bare.embed(["ab"])
    assert bare._session.runs == 1, "vectors remembered with the prefix are not read back without it"


def test_the_evaluation_embeds_the_way_the_run_stored_its_vectors(run_dir, monkeypatch):
    asked = []

    def load_embedder(**kwargs):
        asked.append(kwargs)
        return None, "not in this test"

    monkeypatch.setattr(vectors, "load_embedder", load_embedder)
    memory = run_dir / "snapshots" / "day-03" / "root" / "memory" / CHARACTER / "facts.json"
    entries = json.loads(memory.read_bytes())
    stored = base64.b64encode(struct.pack("<2e", 0.6, 0.8)).decode("ascii")
    entries += [
        {"id": f"v{i}", "text": f"向量条目{i}", "created_at": "2027-03-03T20:10:00", "embedding": stored,
         "embedding_model_id": model_id}
        for i, model_id in enumerate(["m-2d-int8-mlen1024-qdprefix1"] * 2 + ["m-2d-int8-mlen1024"])
    ]
    memory.write_bytes(json.dumps(entries, ensure_ascii=False).encode("utf-8"))
    whitebox.evaluate(run_dir)
    assert len(asked) == 1 and asked[0]["prefix"] == "Document: " and asked[0]["dim"] == 2
