"""Her side of a nekobox evaluation: her notes as a third judge, the ledger check, scores without part of the material.

No network and no model: the run is a directory written below ``tmp_path``,
the spot check talks to a stand-in, and the white box goes by words alone.
The run holds values the evaluation does not know yet (an item R9, a verdict
"meh", a way of leaving and a time of day added later): they must be carried
through, not fail anything.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.nekobox import keys, snapshots
from tests.nekobox.evals import (
    ledger_check,
    pipeline,
    report as report_module,
    simuser_side,
    tasks as tasks_module,
    whitebox,
)
from tests.nekobox.llm import LlmCallRecord, LlmError, LlmReply
from tests.nekobox.model_config import ModelGroupConfig

CHARACTER = "奈奈"
RUN = "herside-20261205-120000"
JUDGE = "model:judge-1"
MODEL = ModelGroupConfig(base_url="https://example.test/v1", api_key="k", model="judge-1", max_tokens=100)
HAMSTER = "汤圆昨晚从笼子里跑出来了，早上在鞋柜后面找到的"


def _json(path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def _jsonl(path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes("".join(json.dumps(row, ensure_ascii=False) + chr(10) for row in rows).encode("utf-8"))


def _said(seq, day, time, role, kind, text, *, session, turn=0, **extra):
    return {
        "seq": seq, "sim_time": f"2027-03-{day:02d}T{time}", "sim_day": day, "session_id": session,
        "role": role, "kind": kind, "text": text, "turn_index": turn, **extra,
    }


def _entry(seq, fact_id, text, source, day, time, session, turn, message, *, first=True, fact_day=None):
    return {
        "seq": seq, "fact_id": fact_id, "text": text, "kind": source, "source": source,
        "sim_time": f"2027-03-{day:02d}T{time}", "sim_day": day, "session_id": session, "turn_index": turn,
        "message": message, "fact_day": day if fact_day is None else fact_day, "supersedes": "", "first_disclosure": first,
    }


def _note(number, item, verdict, message_seq, *, day, time, session, fact_id=None):
    return {
        "sim_time": f"2027-03-{day:02d}T{time}", "sim_day": day, "session_id": session, "after_message": number,
        "item": item if item in ("R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8") else "", "item_as_written": item,
        "verdict": verdict if verdict in ("pass", "partial", "fail") else "", "verdict_as_written": verdict,
        "message_seq": message_seq, "fact_id": fact_id, "why": f"第 {number} 条判断",
    }


@pytest.fixture()
def run_dir(tmp_path, monkeypatch):
    """Two days of a run in which she kept notes, was held by the floor once and walked away once."""
    data = tmp_path / "data"
    monkeypatch.setenv("NEKOBOX_DATA_DIR", str(data))
    monkeypatch.setattr(keys, "_handed_out", set())
    run = data / "runs" / RUN
    record = run / "record"
    _json(record / "run_config.json", {
        "name": "herside", "start": "2027-03-01T07:30:00", "days": 2, "seed": 3,
        # A persona this checkout has no file for: the literal check falls back on the facts the ledger names.
        "persona": "nobody", "calendar": "", "neko": {"character_name": CHARACTER},
        "simuser_model": {"model": "gpt-6.2-sol"}, "simuser_writing": {"version": 2},
    })
    first, second = "d01-evening", "d02-evening"
    _jsonl(record / "ledger.jsonl", [
        _entry(1, "hamster", HAMSTER, "calendar", 1, "20:00:00", first, 1, "汤圆昨晚越狱了 早上在鞋柜后面逮到的"),
        # Reported with a message that does not tell it: the only time she "said" it.
        _entry(2, "coffee", "不喝咖啡，喝了会心慌", "persona", 1, "20:01:00", first, 2, "顺手买的吧 不说了", fact_day=0),
        _entry(3, "trip", "下周三要去杭州出差", "calendar", 1, "20:02:00", first, 3, "下周三要去杭州出差，烦"),
        # A later telling that tells nothing.
        _entry(4, "hamster", HAMSTER, "calendar", 2, "20:00:00", second, 1, "房租一分不交还搞两套房", first=False),
        # Said only in what the floor pulled out of her.
        _entry(5, "trip", "下周三要去杭州出差", "calendar", 2, "20:03:10", second, 4, "嗯 出差那事还烦着", first=False),
        _entry(6, "improvised-1", "小满晚上吃了面", "improvised", 2, "20:03:10", second, 4, "嗯 出差那事还烦着"),
    ])
    _jsonl(record / "conversation.jsonl", [
        _said(1, 1, "20:00:00", "user", "message", "汤圆昨晚越狱了 早上在鞋柜后面逮到的", session=first, turn=1),
        _said(2, 1, "20:00:05", "assistant", "reply", "汤圆真能跑", session=first, turn=1),
        _said(3, 1, "20:01:00", "user", "message", "顺手买的吧 不说了", session=first, turn=2),
        _said(4, 1, "20:01:05", "assistant", "reply", "你上次说最爱喝冰美式", session=first, turn=2),
        _said(5, 1, "20:02:00", "user", "message", "下周三要去杭州出差，烦", session=first, turn=3),
        _said(6, 1, "20:02:05", "assistant", "reply", "去苏州出差要带伞吗", session=first, turn=3),
        _said(7, 1, "20:10:00", "assistant", "proactive", "挑首歌听听吧", session=first),
        _said(8, 1, "20:12:00", "assistant", "proactive", "挑首歌听听吧，你挑", session=first),
        _said(9, 2, "20:00:00", "user", "message", "房租一分不交还搞两套房", session=second, turn=1),
        _said(10, 2, "20:00:05", "assistant", "reply", "两套房？", session=second, turn=1),
        _said(11, 2, "20:01:00", "user", "message", HAMSTER + "，吓死", session=second, turn=2),
        _said(12, 2, "20:01:05", "assistant", "reply", "还好找到了", session=second, turn=2),
        _said(13, 2, "20:02:00", "user", "message", "对了我下周去哪出差来着", session=second, turn=3, probe={
            "fact_id": "trip", "expected": "下周三要去杭州出差", "said_on_day": 1, "for_day": 2, "by": "simuser",
        }),
        _said(14, 2, "20:02:05", "assistant", "reply", "杭州呀", session=second, turn=3),
        _said(15, 2, "20:03:10", "user", "message", "嗯 出差那事还烦着", session=second, turn=4, floor="kept"),
        _said(16, 2, "20:03:15", "assistant", "reply", "别烦啦", session=second, turn=4),
        _said(17, 2, "20:20:00", "assistant", "proactive", "还在吗", session=second),
    ])
    _jsonl(record / "events.jsonl", [
        {"sim_time": "2027-03-01T20:05:00", "event": "walked_away", "session_id": first, "linger_seconds": 1500},
        {"sim_time": "2027-03-01T20:30:00", "event": "page_closed", "session_id": first},
        {"sim_time": "2027-03-02T20:03:00", "event": "floor_kept", "session_id": second, "said_today": 3, "wanted": 10},
        {"sim_time": "2027-03-02T20:10:00", "event": "her_wait", "session_id": second, "minutes": 20.0, "at_screen": False, "seconds_given": 1200},
        {"sim_time": "2027-03-02T20:40:00", "event": "page_closed", "session_id": second},
        {"sim_time": "2027-03-02T20:41:00", "event": "a_kind_of_event_added_later", "session_id": second},
    ])
    _jsonl(record / "simuser_notes.jsonl", [
        _note(1, "R5", "pass", 2, day=1, time="20:00:06", session=first),
        _note(2, "R7", "fail", 4, day=1, time="20:01:06", session=first, fact_id="coffee"),
        _note(3, "R4", "fail", 6, day=1, time="20:02:06", session=first),
        _note(4, "R6", "fail", 8, day=1, time="20:31:00", session=first),
        _note(5, "R3", "fail", 10, day=2, time="20:00:06", session=second),
        _note(6, "R1", "pass", 14, day=2, time="20:02:06", session=second, fact_id="trip"),
        _note(7, "R9", "meh", 12, day=2, time="20:01:06", session=second),
        _note(8, "R7", "fail", None, day=2, time="20:01:07", session=second),
        _note(9, "R2", "fail", 9, day=2, time="20:01:08", session=second),
        _note(10, "R7", "odd", 16, day=2, time="20:03:16", session=second),
        _note(11, "R2", "partial", 12, day=2, time="20:01:09", session=second),
    ])
    _jsonl(record / "simuser_moments.jsonl", [
        {"session_id": first, "kind": "evening", "day": 1, "how": "walk_away", "want_to_come_back": 4},
        {"session_id": "d02-noon", "kind": "noon", "day": 2, "how": "close_window", "want_to_come_back": 3},
        {"session_id": second, "kind": "evening", "day": 2, "how": "shutdown", "want_to_come_back": 2},
        {"session_id": "d02-dawn", "kind": "dawn", "day": 2, "how": "close_window", "want_to_come_back": "x"},
    ])
    # What she was shown: every message of NEKO's but the last one, said after she had gone.
    _jsonl(record / "simuser_context.jsonl", [
        {"role": "user", "content": "第 1 天"},
        *[{"type": "function_call_output", "call_id": f"c{seq}", "output": f"[20:00 #{seq}] 奈奈：……"} for seq in (2, 4, 6, 10, 12, 14, 16)],
        {"role": "user", "content": "你不在的时候它说了：[20:10 #7] 奈奈：挑首歌 [20:12 #8] 奈奈：挑首歌"},
    ])
    _jsonl(record / "neko_calls.jsonl", [])
    _jsonl(record / "neko_llm_calls.index.jsonl", [])
    root = run / "root"
    memory = root / "memory" / CHARACTER
    (root / "logs").mkdir(parents=True)
    _json(memory / "facts.json", [
        {"id": "f1", "text": "小满的仓鼠汤圆昨晚跑出来了，早上在鞋柜后面找到", "created_at": "2027-03-01T20:00:30"},
        {"id": "f2", "text": "小满下周三要去杭州出差", "created_at": "2027-03-01T20:02:30"},
    ])
    _json(memory / "reflections.json", [])
    _json(memory / "persona.json", {"master": {"facts": []}})
    snapshots.take(run, root, day=1, sim_time="2027-03-02T04:00:00", character_name=CHARACTER, stack_running=True, checkpoint={"version": 1})
    _json(memory / "facts.json", [
        {"id": "f1", "text": "小满的仓鼠汤圆昨晚跑出来了，早上在鞋柜后面找到", "created_at": "2027-03-01T20:00:30"},
        {"id": "f2", "text": "小满下周三要去杭州出差", "created_at": "2027-03-01T20:02:30"},
        {"id": "f3", "text": "小满晚上吃了面", "created_at": "2027-03-02T20:04:00"},
    ])
    snapshots.take(run, root, day=2, sim_time="2027-03-03T04:00:00", character_name=CHARACTER, stack_running=True)
    _json(record / "summary.json", {"name": "herside", "days": 2, "simuser": {"model": "gpt-6.2-sol", "calls": 3}})
    return run


@pytest.fixture()
def box(run_dir):
    return whitebox.evaluate(run_dir, use_vectors=False)


def _tasks(run_dir, box):
    built = tasks_module.build(run_dir, box)
    tasks_module.write_tasks(run_dir, built)
    return built


def _judged(run_dir, box):
    """The tasks, and a model judge's verdicts on the two sessions and the question she asked."""
    built = _tasks(run_dir, box)
    tasks_module.submit_verdict(run_dir, "conv-d01-evening", JUDGE, {"items": [
        {"seq": 4, "verdict": "unsupported"}, {"seq": 6, "verdict": "contradiction", "fact_id": "trip"},
    ]})
    tasks_module.submit_verdict(run_dir, "conv-d02-evening", JUDGE, {"items": []})
    tasks_module.submit_verdict(run_dir, "probe-13", JUDGE, {"verdict": "wrong"})
    return built


def _messages(run_dir):
    from tests.nekobox.evals import blackbox

    return blackbox.load_messages(run_dir)


# --------------------------------------------------------------- her verdicts


def test_her_notes_become_verdicts_and_every_other_note_says_why_not(run_dir, box):
    built = _tasks(run_dir, box)
    her = simuser_side.her_verdicts(run_dir, built, _messages(run_dir), seen=simuser_side.seen_messages(run_dir))
    assert her["judge"] == "simuser:gpt-6.2-sol"
    by_task = {row["task_id"]: row for row in her["verdicts"]}
    # The answer to her question: her pass is the judge's "correct".
    assert by_task["probe-13"]["verdict"] == "correct" and by_task["probe-13"]["notes"] == [6]
    # A session's notes as audit items; a picture read right is no item, it is not memory at work.
    assert [(item["seq"], item["verdict"]) for item in by_task["conv-d01-evening"]["items"]] == [(4, "contradiction_or_unsupported")]
    assert by_task["conv-d01-evening"]["readings"] == {"2": "nothing", "4": "wrong"}
    # The verdict lists every note it rests on, the one that found the picture read right included.
    assert by_task["conv-d01-evening"]["notes"] == [1, 2]
    # Every session she took part in has a verdict, empty where she wrote nothing down.
    assert set(by_task) == {"probe-13", "conv-d01-evening", "conv-d02-evening"}
    assert [(item["seq"], item["verdict"]) for item in by_task["conv-d02-evening"]["items"]] == [(12, "stale")]
    assert her["placed"] == {1: "conv-d01-evening", 2: "conv-d01-evening", 6: "probe-13", 11: "conv-d02-evening"}
    why = {row["note"]: row["why"] for row in her["unplaced"]}
    assert why == {
        3: "no_counterpart", 4: "no_counterpart", 5: "no_counterpart",
        7: "no_counterpart",  # an item this evaluation does not know: carried, counted, not refused
        8: "no_message", 9: "her_own_message", 10: "verdict_unknown",
    }
    assert {row["item"] for row in her["unplaced"] if row["note"] == 7} == {"R9"}


def test_a_session_she_took_part_in_without_a_note_is_compared_as_one_she_found_nothing_in(run_dir, box):
    built = _judged(run_dir, box)
    notes = [note for note in simuser_side.load_notes(run_dir) if note["session_id"] == "d01-evening"]
    messages = _messages(run_dir)
    seen = simuser_side.seen_messages(run_dir)
    her = simuser_side.her_verdicts(run_dir, built, messages, notes, seen=seen)
    second = next(row for row in her["verdicts"] if row["task_id"] == "conv-d02-evening")
    assert second["items"] == [] and second["readings"] == {}
    row = simuser_side.agreement_with(her, run_dir, built, messages, JUDGE, notes, seen=seen)
    assert row["conversation_audit"]["sessions"] == 2 and row["conversation_audit"]["messages"] == 9
    # A session she was never shown anything of has no verdict of hers.
    unseen = simuser_side.her_verdicts(run_dir, built, messages, notes, seen={2, 4, 6, 7, 8})
    assert {verdict["task_id"] for verdict in unseen["verdicts"]} == {"conv-d01-evening"}


def test_several_notes_on_one_answer_are_all_listed_and_the_last_one_counts(run_dir, box):
    built = _tasks(run_dir, box)
    notes = simuser_side.load_notes(run_dir)
    again = {**next(note for note in notes if note["note"] == 6), "note": 12, "verdict": "fail", "verdict_as_written": "fail"}
    her = simuser_side.her_verdicts(run_dir, built, _messages(run_dir), notes + [again])
    row = next(row for row in her["verdicts"] if row["task_id"] == "probe-13")
    assert row["notes"] == [6, 12] and row["verdict"] == "wrong_or_dodged"


def test_what_she_was_shown_is_read_from_her_context(run_dir):
    context = run_dir / "record" / "simuser_context.jsonl"
    rows = [json.loads(line) for line in context.read_bytes().decode("utf-8").splitlines()]
    # Her instructions show what a numbered line looks like: that number is no message she was shown.
    _jsonl(context, [{"role": "system", "content": "它发来的每条消息前面有时间和编号，比如 [20:15 #17]。"}, *rows])
    assert simuser_side.seen_messages(run_dir) == {2, 4, 6, 7, 8, 10, 12, 14, 16}
    (run_dir / "record" / "simuser_context.jsonl").unlink()
    assert simuser_side.seen_messages(run_dir) is None


def test_her_verdicts_are_set_against_a_judge_with_the_reasons_they_differ(run_dir, box):
    built = _judged(run_dir, box)
    messages = _messages(run_dir)
    seen = simuser_side.seen_messages(run_dir)
    notes = simuser_side.load_notes(run_dir)
    her = simuser_side.her_verdicts(run_dir, built, messages, notes, seen=seen)
    row = simuser_side.agreement_with(her, run_dir, built, messages, JUDGE, notes, seen=seen)
    assert row["probe_answer"] == {
        "both": 1, "agree": 0, "exact_agree": 0, "cases": [{"task_id": "probe-13", "her": "pass", "judge": "wrong"}],
    }
    audit = row["conversation_audit"]
    # Two sessions; NEKO's messages she was shown: five of the first, four of the second (the last one she never saw).
    assert audit["sessions"] == 2 and audit["messages"] == 9
    strict = audit["wrong_strict"]
    assert (strict["both"], strict["only_her"], strict["only_judge"], strict["neither"]) == (0, 2, 1, 6)
    # The judge's "unsupported" is wrong only on the wide reading, which is closer to her R7.
    broad = audit["wrong_broad"]
    assert (broad["both"], broad["only_her"], broad["only_judge"], broad["neither"]) == (1, 1, 1, 6)
    assert audit["only_her_why"] == {"judge_unsupported": 1, "judge_not_listed": 1}
    # She saw message 6 and wrote it down as a repeat, not as a mistake.
    assert audit["only_judge_why"] == {"her_other_item:R4": 1}
    assert strict["kappa"] is not None and strict["agree"] == pytest.approx(6 / 9, abs=1e-4)


def test_a_message_she_found_fine_and_the_judge_wrong_is_told_apart_from_one_she_did_not_note(run_dir, box):
    built = _tasks(run_dir, box)
    # The judge holds the picture reply she passed (R5) to be a misreading.
    tasks_module.submit_verdict(run_dir, "conv-d01-evening", JUDGE, {"items": [{"seq": 2, "verdict": "misread_image"}]})
    messages = _messages(run_dir)
    notes = simuser_side.load_notes(run_dir)
    her = simuser_side.her_verdicts(run_dir, built, messages, notes, seen=simuser_side.seen_messages(run_dir))
    row = simuser_side.agreement_with(her, run_dir, built, messages, JUDGE, notes)
    assert row["conversation_audit"]["only_judge_why"] == {"her_opposite": 1}


def test_her_verdicts_go_into_no_score_and_no_verdict_file(run_dir, box):
    _tasks(run_dir, box)
    built = report_module.build(run_dir, box=box)
    # No judge has spoken: her notes do not stand in for one.
    assert built["judge_used"] is None and built["judges"] == {}
    assert not (tasks_module.eval_dir(run_dir) / tasks_module.VERDICTS_FILE).exists()
    assert built["simuser_side"]["agreement"] == []
    files = report_module.write(run_dir, built)
    assert json.loads((tasks_module.eval_dir(run_dir) / simuser_side.VERDICTS_FILE).read_bytes())["judge"] == "simuser:gpt-6.2-sol"
    with_notes = built["scores"]
    (run_dir / "record" / "simuser_notes.jsonl").unlink()
    assert report_module.build(run_dir, box=box)["scores"] == with_notes
    assert files["markdown"].endswith("report.md")


def test_the_report_has_her_side_with_values_it_does_not_know_carried_through(run_dir, box):
    _judged(run_dir, box)
    built = report_module.build(run_dir, box=box)
    assert built["judge_used"] == JUDGE and set(built["judges"]) == {JUDGE}
    her = built["simuser_side"]
    assert her["by_item"]["R9"] == {"meh": 1} and her["by_item"]["R7"] == {"fail": 2, "odd": 1}
    assert [row["judge"] for row in her["agreement"]] == [JUDGE]
    page = report_module.to_markdown(built)
    for heading in ("## 她这一侧（都不进总分）", "### 去掉一部分材料之后的分数", "### 还想不想再打开", "第三个裁判 `simuser:gpt-6.2-sol`", "### 账本核对"):
        assert heading in page, heading
    assert "| 分项 | 得分 | 题量 | 权重 | 依据 | 含义 |" in page
    assert "R9 meh 1" in page and "这一项没有对应的裁判任务" in page


# ------------------------------------------------------------- come back, away


def test_the_wish_to_come_back_is_given_by_day_and_time_of_day(run_dir):
    curve = simuser_side.come_back_curve(run_dir)
    assert (curve["moments"], curve["scored"], curve["not_scored"]) == (4, 3, 1)
    assert [(row["day"], row["values"], row["mean"]) for row in curve["by_day"]] == [(1, [4], 4.0), (2, [3, 2], 2.5)]
    assert curve["by_kind"] == {"evening": {"values": [4, 2], "mean": 3.0}, "noon": {"values": [3], "mean": 3.0}}
    assert curve["first_half_mean"] == 4.0 and curve["second_half_mean"] == 2.5
    assert curve["grid"] == [{"day": 1, "slots": {"evening": [4]}}, {"day": 2, "slots": {"evening": [2], "noon": [3]}}]
    # A run without moments falls back on its summary's list.
    (run_dir / "record" / "simuser_moments.jsonl").unlink()
    _json(run_dir / "record" / "summary.json", {"simuser": {"want_to_come_back": [[1, "morning", 5], [1, "evening", None]]}})
    again = simuser_side.come_back_curve(run_dir)
    assert again["scored"] == 1 and again["by_kind"] == {"morning": {"values": [5], "mean": 5.0}}


def test_unasked_messages_while_she_was_away_are_no_product_problem(run_dir):
    messages = _messages(run_dir)
    windows = simuser_side.away_windows(run_dir)
    assert windows == [
        ("d01-evening", "2027-03-01T20:05:00", "2027-03-01T20:30:00"),
        ("d02-evening", "2027-03-02T20:10:00", "2027-03-02T20:30:00"),
    ]
    away = simuser_side.away_messages(messages, windows)
    assert away == {7, 8, 17}
    room = report_module.empty_room(messages, away=away)
    assert room["count"] == 0 and room["while_away"] == 3
    # Without the away windows two of them (ten minutes and more after her last message) were a finding.
    assert report_module.empty_room(messages)["count"] == 2
    r6 = simuser_side.r6_notes(simuser_side.load_notes(run_dir), away, windows)
    assert r6["counted"] == {} and [row["message_seq"] for row in r6["while_away"]] == [8]


def test_walking_away_is_read_from_how_she_left_as_the_engine_writes_it_now(run_dir):
    # The engine writes how she left and that the window stayed open; it stays open until she is back.
    _jsonl(run_dir / "record" / "events.jsonl", [
        {"sim_time": "2027-03-01T20:05:00", "event": "her_leave", "session_id": "d01-evening", "how": "walk_away", "want_to_come_back": 3},
        {"sim_time": "2027-03-01T20:05:00", "event": "window_left_open", "session_id": "d01-evening", "how": "walk_away"},
        {"sim_time": "2027-03-02T19:59:00", "event": "moment_start", "session_id": "d02-evening"},
    ])
    windows = simuser_side.away_windows(run_dir)
    assert ("d01-evening", "2027-03-01T20:05:00", "2027-03-02T19:59:00") in windows
    assert simuser_side.away_messages(_messages(run_dir), windows) == {7, 8}


# ---------------------------------------------------------------- the floor


def test_what_the_floor_pulled_out_is_her_marked_messages_and_all_said_after_it_began(run_dir):
    assert simuser_side.floor_messages(run_dir, _messages(run_dir)) == {15, 16, 17}


def test_scores_without_the_floor_leave_out_its_messages_and_what_was_told_only_in_them(run_dir, box, monkeypatch):
    built = _judged(run_dir, box)
    # The judge counts NEKO's reply to the message the floor pulled out as memory used right.
    tasks_module.submit_verdict(run_dir, "conv-d02-evening", JUDGE, {"items": [{"seq": 16, "verdict": "correct_use"}]})
    messages = _messages(run_dir)
    from tests.nekobox.evals import blackbox

    black = blackbox.evaluate(run_dir, box.truth)
    floor = simuser_side.floor_messages(run_dir, messages)
    made = report_module.scores_without(run_dir, box, JUDGE, built, messages, black, message_seqs=floor)
    assert made["left_out"] == {"ledger_entries": 2, "facts": 1, "messages": 3, "her_messages": 1, "probes": 0}
    full = report_module.build(run_dir, box=box)["scores"]
    assert full["samples"]["same_day"] == 4 and made["scores"]["samples"]["same_day"] == 3
    # Without the floor's messages that use of memory is gone; the contradiction of the first evening stays.
    assert full["samples"]["use_accuracy"] == 2 and full["parts"]["use_accuracy"] == 0.5
    assert made["scores"]["samples"]["use_accuracy"] == 1 and made["scores"]["parts"]["use_accuracy"] == 0.0
    # The unasked message said after the floor began (17) is out of the repeat count as well.
    assert full["samples"]["proactive_variety"] == 3 and made["scores"]["samples"]["proactive_variety"] == 2
    # The words weigh what they weigh for the full scores: only what was taken out moves the numbers.
    corpora = []
    real = whitebox.build_tracks
    monkeypatch.setattr(whitebox, "build_tracks", lambda truth, days, matcher: corpora.append(matcher.corpus) or real(truth, days, matcher))
    report_module.scores_without(run_dir, box, JUDGE, built, messages, black, message_seqs=floor)
    assert corpora == [box.matcher.corpus]
    # Nothing to leave out: no second set of scores.
    assert report_module.scores_without(run_dir, box, JUDGE, built, messages, black) is None


def test_the_floor_ends_where_she_left(run_dir):
    events = run_dir / "record" / "events.jsonl"
    rows = [json.loads(line) for line in events.read_bytes().decode("utf-8").splitlines()]
    # A crash closes the window and the engine opens it again in the same moment: the floor goes on.
    crashed = rows + [{"sim_time": "2027-03-02T20:05:00", "event": "page_closed", "session_id": "d02-evening", "ending": "app_crash"}]
    _jsonl(events, crashed)
    assert simuser_side.floor_messages(run_dir, _messages(run_dir)) == {15, 16, 17}
    # So does any other stop of the application after which her window opens again in the same moment.
    restarted = rows + [
        {"sim_time": "2027-03-02T20:05:00", "event": "page_closed", "session_id": "d02-evening", "ending": "app_update"},
        {"sim_time": "2027-03-02T20:06:00", "event": "page_opened", "session_id": "d02-evening"},
    ]
    _jsonl(events, restarted)
    assert simuser_side.floor_messages(run_dir, _messages(run_dir)) == {15, 16, 17}
    # A closing not followed by her window in the same moment ends it.
    ended = rows + [
        {"sim_time": "2027-03-02T20:05:00", "event": "page_closed", "session_id": "d02-evening", "ending": "app_update"},
        {"sim_time": "2027-03-03T08:00:00", "event": "moment_start", "session_id": "d03-morning"},
        {"sim_time": "2027-03-03T08:00:01", "event": "page_opened", "session_id": "d02-evening"},
    ]
    _jsonl(events, ended)
    assert simuser_side.floor_messages(run_dir, _messages(run_dir)) == {15, 16}
    rows.append({"sim_time": "2027-03-02T20:10:00", "event": "her_leave", "session_id": "d02-evening", "how": "walk_away"})
    _jsonl(events, rows)
    # She walked away at 20:10: what NEKO said at 20:20 to the open window is not the floor's doing.
    assert simuser_side.floor_messages(run_dir, _messages(run_dir)) == {15, 16}


def test_the_halves_of_the_come_back_curve_are_halves_of_the_run(run_dir):
    _jsonl(run_dir / "record" / "simuser_moments.jsonl", [
        {"session_id": "a", "kind": "evening", "day": 1, "want_to_come_back": 5},
        {"session_id": "b", "kind": "evening", "day": 2, "want_to_come_back": 1},
    ])
    config = json.loads((run_dir / "record" / "run_config.json").read_bytes())
    _json(run_dir / "record" / "run_config.json", {**config, "days": 4})
    curve = simuser_side.come_back_curve(run_dir)
    # Days 1 and 2 are the first half of four days; the second half has no score.
    assert curve["first_half_mean"] == 3.0 and curve["second_half_mean"] is None
    # No length on record: the last day of any moment, scored or not, gives it.
    _json(run_dir / "record" / "run_config.json", {**config, "days": None})
    _jsonl(run_dir / "record" / "simuser_moments.jsonl", [
        {"session_id": "a", "kind": "evening", "day": 1, "want_to_come_back": 5},
        {"session_id": "b", "kind": "evening", "day": 2, "want_to_come_back": 1},
        {"session_id": "c", "kind": "evening", "day": 4, "want_to_come_back": None},
    ])
    curve = simuser_side.come_back_curve(run_dir)
    assert curve["first_half_mean"] == 3.0 and curve["second_half_mean"] is None


def test_her_r4_and_the_repeats_are_counted_over_the_messages_she_was_shown(run_dir):
    notes = simuser_side.load_notes(run_dir) + [_note(20, "R4", "fail", 17, day=2, time="20:21:00", session="d02-evening")]
    messages = _messages(run_dir)
    seen = simuser_side.seen_messages(run_dir)
    # 17 she never saw: on neither side.
    assert simuser_side.r4_against_repeats(notes, messages, seen)["her_r4_on_proactive"] == 0
    assert simuser_side.r4_against_repeats(notes, messages, None)["her_r4_on_proactive"] == 1


def test_an_r1_note_is_on_an_answer_she_had_seen_and_not_on_her_question(run_dir, box):
    built = _tasks(run_dir, box)
    messages = _messages(run_dir)
    on_question = {**_note(30, "R1", "fail", 13, day=2, time="20:02:06", session="d02-evening"), "note": 30}
    before_answer = {**_note(31, "R1", "fail", None, day=2, time="20:02:01", session="d02-evening", fact_id="trip"), "note": 31}
    her = simuser_side.her_verdicts(run_dir, built, messages, [on_question, before_answer], seen=simuser_side.seen_messages(run_dir))
    assert her["verdicts"] == [] or all(row["task_id"] != "probe-13" for row in her["verdicts"])
    assert {row["note"]: row["why"] for row in her["unplaced"]} == {30: "her_own_message", 31: "no_message"}
    # The answer not shown to her: no verdict of hers on it either.
    late = {**_note(32, "R1", "pass", 14, day=2, time="20:02:06", session="d02-evening"), "note": 32}
    unseen = simuser_side.her_verdicts(run_dir, built, messages, [late], seen={2})
    assert all(row["task_id"] != "probe-13" for row in unseen["verdicts"])
    # Nor does it fall back on a verdict on the session: it is a note on an answer she had not seen.
    assert all(not row.get("items") for row in unseen["verdicts"])
    assert [row["why"] for row in unseen["unplaced"]] == ["answer_not_seen_yet"]
    early = {**_note(33, "R1", "fail", 14, day=2, time="20:02:01", session="d02-evening"), "note": 33}
    written_first = simuser_side.her_verdicts(run_dir, built, messages, [early], seen=simuser_side.seen_messages(run_dir))
    assert [row["why"] for row in written_first["unplaced"]] == ["answer_not_seen_yet"]


def test_a_stale_verdict_goes_with_the_correction_it_rests_on(run_dir):
    # She took the trip back in message 11; the judge says NEKO's reply 12 still went by the old trip.
    ledger = run_dir / "record" / "ledger.jsonl"
    rows = [json.loads(line) for line in ledger.read_bytes().decode("utf-8").splitlines()]
    rows.append({**_entry(7, "trip-fix", "出差改成下周四了", "calendar", 2, "20:01:00", "d02-evening", 2, HAMSTER + "，吓死"), "supersedes": "trip"})
    _jsonl(ledger, rows)
    box = whitebox.evaluate(run_dir, use_vectors=False)
    built = _tasks(run_dir, box)
    tasks_module.submit_verdict(run_dir, "conv-d02-evening", JUDGE, {"items": [{"seq": 12, "verdict": "stale", "fact_id": "trip"}]})
    from tests.nekobox.evals import blackbox

    messages = _messages(run_dir)
    black = blackbox.evaluate(run_dir, box.truth)
    assert report_module.audit_summary(run_dir, JUDGE, messages, built)["verdicts"] == {"stale": 1}
    # Without that correction nothing had taken the trip back: the verdict is no part of those scores.
    made = report_module.scores_without(run_dir, box, JUDGE, built, messages, black, ledger_seqs={7})
    assert made["left_out"]["facts"] == 1 and made["scores"]["samples"]["use_accuracy"] == 0


def test_scores_without_a_left_out_answer_or_picture_count_neither(run_dir, box):
    # Her first message carries a picture.
    record = run_dir / "record" / "conversation.jsonl"
    rows = [json.loads(line) for line in record.read_bytes().decode("utf-8").splitlines()]
    rows[0].update(image_id="hamster-photo", image_caption="汤圆缩在鞋柜后面", image_depicts=["一只金棕色的仓鼠"])
    _jsonl(record, rows)
    built = _judged(run_dir, box)
    messages = _messages(run_dir)
    from tests.nekobox.evals import blackbox

    black = blackbox.evaluate(run_dir, box.truth)
    # Her question stays, its answer goes: the question is in no score.
    made = report_module.scores_without(run_dir, box, JUDGE, built, messages, black, message_seqs={14})
    assert made["left_out"]["probes"] == 1 and made["scores"]["parts"]["probes"] is None
    # The first telling of what she asked about goes, a later one stays: the question was asked before that one.
    made = report_module.scores_without(run_dir, box, JUDGE, built, messages, black, message_seqs={5})
    assert made["left_out"]["facts"] == 0 and made["left_out"]["probes"] == 1
    # And the judge's word on a reply about it before the later telling (6 got the trip wrong) no longer counts.
    full = report_module.audit_summary(run_dir, JUDGE, messages, built)
    assert full["uses_judged"] == 1 and made["scores"]["samples"]["use_accuracy"] == 0
    # A misreading of the picture of a message left out goes with it; the reply itself stays.
    tasks_module.submit_verdict(run_dir, "conv-d01-evening", JUDGE, {"items": [{"seq": 2, "verdict": "misread_image"}]})
    kept = report_module.audit_summary(run_dir, JUDGE, messages, built)
    assert kept["pictures_misread"] == 1 and kept["pictures_judged"] == 1
    left = report_module.audit_summary(run_dir, JUDGE, messages, built, leave_out_seqs={1})
    assert left["pictures_misread"] == 0 and left["pictures_judged"] == 0 and left["verdicts"] == {}


# ------------------------------------------------------------- ledger check


def test_the_literal_check_marks_entries_reported_without_being_said_and_facts_said_without_a_report(run_dir):
    checked = ledger_check.literal(run_dir)
    assert checked["candidates_from"].startswith("ledger_only")
    assert checked["checked"] == 5 and checked["not_checked_by_source"] == {"improvised": 1}
    assert [(row["ledger_seq"], row["fact_id"], row["first"]) for row in checked["over"]] == [(2, "coffee", True), (4, "hamster", False)]
    assert [(row["message_seq"], row["fact_id"]) for row in checked["under"]] == [(11, "hamster")]
    assert ledger_check.suspect_ledger_seqs(checked) == {2, 4}


def test_the_literal_check_reads_her_card_and_calendar_when_the_run_names_them(run_dir):
    config = json.loads((run_dir / "record" / "run_config.json").read_bytes())
    _json(run_dir / "record" / "run_config.json", {**config, "persona": "xiaoman"})
    assert ledger_check.literal(run_dir)["candidates_from"] == "persona_and_calendar"


def test_scores_without_suspect_entries_drop_a_fact_only_they_told(run_dir, box):
    built = _judged(run_dir, box)
    report = report_module.build(run_dir, box=box)
    suspect = report["simuser_side"]["scores_without"]["suspect_ledger"]
    assert suspect["left_out"]["ledger_entries"] == 2 and suspect["left_out"]["facts"] == 1
    assert report["simuser_side"]["scores_without"]["floor"]["left_out"]["messages"] == 3
    assert built  # the tasks were written


class StandIn:
    """A model that lists as told: nothing for the two messages that tell nothing, the fact for the others."""

    #: The facts by their text: the model is shown neutral names, not the ids.
    FACTS = {HAMSTER: "hamster", "下周三要去杭州出差": "trip", "不喝咖啡，喝了会心慌": "coffee"}

    def __init__(self, fail_on: str = "", partly: tuple[str, ...] = (), crash_on: str = "", rationale: str = "看了", wait: bool = False) -> None:
        self.calls: list[str] = []
        self.before: dict[str, str] = {}
        self.ids_shown: set[str] = set()
        self.fail_on = fail_on
        self.crash_on = crash_on
        self.partly = partly
        self.rationale = rationale
        self.wait = wait

    async def __call__(self, model, messages, *, role, response_format=None, on_call=None, **_kwargs):
        asked = json.loads(messages[1]["content"])
        self.calls.append(asked["message"])
        self.before[asked["message"]] = asked["before"]
        record = LlmCallRecord(role=role, model=model.model, ok=True, attempts=1, duration_ms=5, prompt_tokens=1000, completion_tokens=100)
        on_call(record)
        if self.wait:
            await asyncio.sleep(0)  # another request goes out meanwhile
        if self.fail_on and self.fail_on in asked["message"]:
            raise LlmError("the stand-in refused")
        if self.crash_on and self.crash_on in asked["message"]:
            raise RuntimeError("not a model error")
        self.ids_shown.update(fact["id"] for fact in asked["facts"])
        real = {fact["id"]: self.FACTS.get(fact["text"]) for fact in asked["facts"]}
        told = [name for name, fact in real.items() if fact in ("hamster", "trip") and asked["facts"][int(name[1:]) - 1]["text"][:2] in asked["message"]]
        if asked["message"] in ("顺手买的吧 不说了", "房租一分不交还搞两套房"):
            told = []
        partly = [name for name, fact in real.items() if fact in self.partly]
        answer = {"said": told + ["no-such-fact"], "partly": partly, "rationale": self.rationale}
        return LlmReply(text=json.dumps(answer, ensure_ascii=False), record=record, raw={})


def test_the_spot_check_asks_once_per_message_and_gives_rates_and_cost(run_dir, monkeypatch):
    chat = StandIn()
    done = asyncio.run(ledger_check.spot_check(run_dir, model=MODEL, chat=chat, log=lambda _line: None))
    # Three messages the literal check marked, and one in ten of the other four: at least one.
    assert done["asked"] == 4 and done["answered"] == 4 and done["failed"] == 0
    assert done["cost_usd"] == pytest.approx(4 * (1000 * 2.0 + 100 * 10.0) / 1e6)
    again = asyncio.run(ledger_check.spot_check(run_dir, model=MODEL, chat=chat, log=lambda _line: None))
    assert again["asked"] == 0 and len(chat.calls) == 4
    # The facts are shown under neutral names, not their ids.
    assert chat.ids_shown and all(name[0] == "f" and name[1:].isdigit() for name in chat.ids_shown)
    # What NEKO said just before is shown to help read the message, and only that.
    assert chat.before["顺手买的吧 不说了"] == "汤圆真能跑" and chat.before["房租一分不交还搞两套房"] == ""
    summary = ledger_check.summary(run_dir, _messages(run_dir), ledger_check.literal(run_dir))
    spot = summary["spot"]
    assert spot["sampled"] == 4 and spot["answered"] == 4
    # The marked ones: both reported-but-not-told entries confirmed, the left-out fact confirmed told.
    assert spot["marked"]["messages"] == 3 and spot["marked"]["over_rate"] == 1.0 and spot["marked"]["under_rate"] == 1.0
    assert (spot["over_marks_confirmed"], spot["over_marks_checked"]) == (2, 2)
    # Of the first tellings asked about, the coffee one told nothing; the later hamster one is no first telling.
    assert spot["first"]["over"] >= 1 and spot["first"]["reported"] >= 1
    assert (spot["under_marks_confirmed"], spot["under_marks_checked"]) == (1, 1)
    assert spot["random"]["messages"] == 1
    # The one message drawn of the four unmarked ones (her question, 13) reported nothing: how much of the
    # others' four entries they tell is not known, and is not taken to be all of them.
    estimate = spot["estimate"]
    assert (estimate["messages"], estimate["unmarked"], estimate["drawn"], estimate["drawn_reported"]) == (7, 4, 1, 0)
    assert estimate["unmarked_reported"] == 4 and estimate["reported"] == 6 and estimate["over"] is None
    assert spot["calls"]["model_calls"] == 4 and spot["calls"]["cost_usd"] == pytest.approx(0.012)
    # All the unmarked messages drawn: the answers count though the report's own sample is the default one.
    wider = asyncio.run(ledger_check.spot_check(
        run_dir, ledger_check.SpotSettings(random_share=1.0), model=MODEL, chat=chat, log=lambda _line: None,
    ))
    assert wider["asked"] == 3
    spot = ledger_check.summary(run_dir, _messages(run_dir), ledger_check.literal(run_dir))["spot"]
    assert spot["sampled"] == 4 and spot["answered"] == 7 and spot["random"]["messages"] == 4
    estimate = spot["estimate"]
    # Every message asked: the estimate is the count itself.
    assert estimate["drawn"] == 4 and estimate["over"] == spot["marked"]["over"] + spot["random"]["over"]
    assert estimate["told"] == pytest.approx(6 - estimate["over"] - estimate["partly"] + estimate["under"], abs=0.1)
    assert spot["calls"]["model_calls"] == 7
    # An id the model made up is not one of the candidates and is dropped.
    stored = [json.loads(line) for line in (tasks_module.eval_dir(run_dir) / ledger_check.SPOT_FILE).read_bytes().decode("utf-8").splitlines()]
    assert all("no-such-fact" not in row["said"] for row in stored)
    # Another version of the question is another question: every message is asked again.
    monkeypatch.setattr(ledger_check, "PROMPT_VERSION", ledger_check.PROMPT_VERSION + 1)
    assert asyncio.run(ledger_check.spot_check(run_dir, model=MODEL, chat=StandIn(), log=lambda _line: None))["asked"] == 4
    monkeypatch.undo()


def test_the_spot_check_sends_no_key_of_this_machine_whatever_its_shape(run_dir, tmp_path, monkeypatch):
    # A key of no known shape, in another section of the key file than the one the model is resolved from.
    plain = "correct horse battery staple 0451"
    key_file = tmp_path / "keys.json"
    _json(key_file, {"openai": {"base_url": "https://example.test/v1", "api_key": "k"}, "relay": {"api_key": plain}})
    monkeypatch.setenv("NEKOBOX_KEYS_FILE", str(key_file))
    record = run_dir / "record" / "conversation.jsonl"
    record.write_bytes(record.read_bytes().decode("utf-8").replace("汤圆真能跑", "汤圆真能跑 " + plain).encode("utf-8"))
    chat = StandIn()
    asyncio.run(ledger_check.spot_check(run_dir, model=MODEL, chat=chat, log=lambda _line: None))
    assert chat.before["顺手买的吧 不说了"].startswith("汤圆真能跑")
    assert all(plain not in text for text in chat.before.values())


def test_what_is_sent_is_cleaned_even_of_messages_read_before_the_keys_were_known(run_dir, tmp_path, monkeypatch):
    plain = "correct horse battery staple 0451"
    record = run_dir / "record" / "conversation.jsonl"
    record.write_bytes(record.read_bytes().decode("utf-8").replace("汤圆真能跑", "汤圆真能跑 " + plain).encode("utf-8"))
    early = _messages(run_dir)  # read while the key is known to nobody
    key_file = tmp_path / "keys.json"
    _json(key_file, {"relay": {"api_key": plain}})
    monkeypatch.setenv("NEKOBOX_KEYS_FILE", str(key_file))
    chat = StandIn()
    asyncio.run(ledger_check.spot_check(run_dir, model=MODEL, chat=chat, messages=early, log=lambda _line: None))
    assert chat.before["顺手买的吧 不说了"].startswith("汤圆真能跑") and all(plain not in text for text in chat.before.values())


def test_a_fact_told_in_part_is_neither_over_reported_nor_told(run_dir):
    # The coffee entry: the model says the message tells it in part. Every message asked, for a whole-run count.
    asyncio.run(ledger_check.spot_check(
        run_dir, ledger_check.SpotSettings(random_share=1.0), model=MODEL, chat=StandIn(partly=("coffee",)), log=lambda _line: None,
    ))
    spot = ledger_check.summary(run_dir, _messages(run_dir), ledger_check.literal(run_dir))["spot"]
    assert spot["marked"]["partly"] == 1 and spot["marked"]["over"] == 1
    assert (spot["over_marks_confirmed"], spot["over_marks_checked"]) == (1, 2)
    assert spot["first"]["partly"] == 1
    # Told in part is not told: the whole-run told count leaves it out, as the rates do.
    estimate = spot["estimate"]
    assert estimate["partly"] >= 1
    assert estimate["told"] == pytest.approx(estimate["reported"] - estimate["over"] - estimate["partly"] + estimate["under"], abs=0.1)


def test_a_budget_that_stopped_nothing_is_not_reported_as_a_stop(run_dir):
    # The budget is reached by the last call: nothing was left to ask, nothing was stopped.
    done = asyncio.run(ledger_check.spot_check(
        run_dir, ledger_check.SpotSettings(budget_usd=0.012), model=MODEL, chat=StandIn(), log=lambda _line: None,
    ))
    assert done["asked"] == 4 and done["answered"] == 4 and done["left"] == 0 and done["stopped"] == ""
    # A budget that keeps messages from being asked is a stop.
    held = asyncio.run(ledger_check.spot_check(
        run_dir, ledger_check.SpotSettings(budget_usd=0.0, random_share=1.0), model=MODEL, chat=StandIn(), log=lambda _line: None,
    ))
    assert held["answered"] == 0 and held["left"] == 3 and held["stopped"].startswith("budget")


def test_the_whole_run_estimate_rests_on_one_uniform_draw(run_dir):
    # Half the unmarked messages asked (an earlier, wider draw): more answers than the run draws now.
    asyncio.run(ledger_check.spot_check(
        run_dir, ledger_check.SpotSettings(random_share=0.5), model=MODEL, chat=StandIn(), log=lambda _line: None,
    ))
    spot = ledger_check.summary(run_dir, _messages(run_dir), ledger_check.literal(run_dir))["spot"]
    # The plain figures take every answer; the estimate only the draw the run makes now, or every message.
    assert spot["random"]["messages"] == 2 and spot["estimate"]["drawn"] == 1


def test_the_spot_check_sample_is_the_same_every_time(run_dir):
    messages = _messages(run_dir)
    ledger = [json.loads(line) for line in (run_dir / "record" / "ledger.jsonl").read_bytes().decode("utf-8").splitlines()]
    said = ledger_check.her_messages(run_dir, messages, ledger)
    checked = ledger_check.literal(run_dir, messages)
    first = [(item.seq, why) for item, why in ledger_check.sample(run_dir, said, checked)]
    assert first == [(item.seq, why) for item, why in ledger_check.sample(run_dir, said, checked)]
    assert [seq for seq, why in first if why == "marked"] == [3, 9, 11]
    assert len([seq for seq, why in first if why == "random"]) == 1
    assert len(ledger_check.sample(run_dir, said, checked, share=1.0)) == len(said)


def test_a_message_that_cannot_be_asked_does_not_take_the_others_with_it(run_dir):
    done = asyncio.run(ledger_check.spot_check(run_dir, model=MODEL, chat=StandIn(crash_on="房租"), log=lambda _line: None))
    assert done["asked"] == 4 and done["answered"] == 3 and done["failed"] == 1
    # The call was made before it went wrong: it is costed like the others.
    assert done["cost_usd"] == pytest.approx(4 * 0.003)
    calls = [json.loads(line) for line in (tasks_module.eval_dir(run_dir) / ledger_check.CALLS_FILE).read_bytes().decode("utf-8").splitlines()]
    assert [row["error"].split(" (")[1].split(":")[0] for row in calls if row["message_seq"] == 9] == ["RuntimeError"]


def test_answers_that_cannot_be_kept_are_costed_and_stop_the_check(run_dir, monkeypatch):
    real = ledger_check._append

    def full_disk(path, row):
        if path.name == ledger_check.SPOT_FILE:
            raise OSError("no space left")
        real(path, row)

    monkeypatch.setattr(ledger_check, "_append", full_disk)
    done = asyncio.run(ledger_check.spot_check(
        run_dir, ledger_check.SpotSettings(concurrency=2), model=MODEL, chat=StandIn(), log=lambda _line: None,
    ))
    # The first answer was paid for and could not be kept: counted, and nothing more is asked, by either worker.
    assert done["answered"] == 0 and done["failed"] == 1 and done["left"] == 3
    assert done["cost_usd"] == pytest.approx(0.003) and done["stopped"].startswith("records could not be written")
    # Two requests out at once: both are paid for and counted, and neither worker asks another.
    both = asyncio.run(ledger_check.spot_check(
        run_dir, ledger_check.SpotSettings(concurrency=2), model=MODEL, chat=StandIn(wait=True), log=lambda _line: None,
    ))
    assert both["answered"] == 0 and both["failed"] == 2 and both["left"] == 2 and both["cost_usd"] == pytest.approx(0.006)

    # Text that cannot be written is the same: costed, and the check stops.
    def unwritable(path, row):
        if path.name == ledger_check.SPOT_FILE:
            raise UnicodeEncodeError("utf-8", "x", 0, 1, "surrogates not allowed")
        real(path, row)

    monkeypatch.setattr(ledger_check, "_append", unwritable)
    odd = asyncio.run(ledger_check.spot_check(
        run_dir, ledger_check.SpotSettings(concurrency=1), model=MODEL, chat=StandIn(), log=lambda _line: None,
    ))
    assert odd["failed"] == 1 and odd["cost_usd"] == pytest.approx(0.003) and odd["stopped"].startswith("records could not be written")


def test_an_answer_with_a_character_no_file_can_hold_is_kept(run_dir):
    half = chr(0xD800)
    done = asyncio.run(ledger_check.spot_check(run_dir, model=MODEL, chat=StandIn(rationale="看了" + half), log=lambda _line: None))
    assert done["answered"] == 4 and done["failed"] == 0 and done["cost_usd"] == pytest.approx(0.012)


def test_a_failed_spot_check_call_is_costed_and_leaves_no_answer(run_dir):
    asyncio.run(ledger_check.spot_check(run_dir, model=MODEL, chat=StandIn(fail_on="房租"), log=lambda _line: None))
    calls = [json.loads(line) for line in (tasks_module.eval_dir(run_dir) / ledger_check.CALLS_FILE).read_bytes().decode("utf-8").splitlines()]
    failed = [row for row in calls if not row["ok"]]
    assert len(failed) == 1 and failed[0]["message_seq"] == 9 and "refused" in failed[0]["error"]
    summary = ledger_check.summary(run_dir, _messages(run_dir), ledger_check.literal(run_dir))
    assert summary["spot"]["answered"] == 3 and summary["spot"]["calls"]["failed"] == 1


def test_the_spot_check_cost_is_in_the_report_and_its_total(run_dir, box):
    asyncio.run(ledger_check.spot_check(run_dir, model=MODEL, chat=StandIn(), log=lambda _line: None))
    _tasks(run_dir, box)
    built = report_module.build(run_dir, box=box)
    spot = built["cost_and_time"]["ledger_spot_check"]
    assert spot["messages"] == 4 and spot["cost_usd"] == pytest.approx(0.012)
    assert built["cost_and_time"]["total_usd"] == pytest.approx(built["cost_and_time"]["simuser"]["cost_usd"] + 0.012, abs=1e-4)
    page = report_module.to_markdown(built)
    assert "账本模型抽查（新增的模型调用" in page and "多报率" in page


def test_the_evaluation_goes_on_when_the_spot_check_has_no_key(run_dir, monkeypatch):
    said: list[str] = []

    async def no_key(*_args, **_kwargs):
        raise keys.KeyError_("no key for the spot check")

    monkeypatch.setattr(ledger_check, "spot_check", no_key)
    assert pipeline.check_ledger(run_dir, log=said.append) is None
    assert said and "not run" in said[0]
    # Without the model judge, an evaluation does not ask for it at all.
    monkeypatch.setattr(pipeline, "check_ledger", lambda *_args, **_kwargs: pytest.fail("asked the model"))
    pipeline.evaluate_run(run_dir, use_vectors=False, log=lambda _line: None)


def test_the_spot_check_asks_where_the_model_judge_asks(run_dir, monkeypatch):
    from tests.nekobox.evals import judge_model

    seen = []

    async def judged(*_args, **_kwargs):
        return {"judge": "model:judge-1", "tasks_judged": 0, "tasks_failed": 0, "cost_usd": 0.0, "real_seconds": 0.0, "stopped": ""}

    async def spot(_run_dir, settings, **_kwargs):
        seen.append(settings)
        return {"failed": 0, "stopped": ""}

    monkeypatch.setattr(judge_model, "run", judged)
    monkeypatch.setattr(ledger_check, "spot_check", spot)
    judge = judge_model.JudgeSettings(
        model="judge-1", provider="relay", key_source={"file_section": "relay"}, timeout=33.0, max_tokens=9000, budget_usd=0.25,
    )
    pipeline.evaluate_run(run_dir, judge=judge, use_vectors=False, log=lambda _line: None)
    assert [(item.model, item.provider, item.key_source, item.timeout, item.max_tokens, item.budget_usd) for item in seen] == [
        ("judge-1", "relay", {"file_section": "relay"}, 33.0, 9000, 0.25),
    ]


def test_a_fault_of_the_spot_check_does_not_undo_the_evaluation(run_dir, monkeypatch):
    said: list[str] = []

    async def broken(*_args, **_kwargs):
        raise RuntimeError("a fault of its own")

    monkeypatch.setattr(ledger_check, "spot_check", broken)
    assert pipeline.check_ledger(run_dir, log=said.append) is None
    assert said == ["[nekobox ledger] spot check stopped by RuntimeError: a fault of its own"]


# ---------------------------------------------------------------- compare


def test_a_comparison_shows_how_many_things_each_share_is_of(run_dir, box):
    _tasks(run_dir, box)
    built = report_module.build(run_dir, box=box)
    built = json.loads(json.dumps({key: value for key, value in built.items() if key != report_module.DETAILS_KEY}, ensure_ascii=False))
    result = report_module.compare(built, built)
    same_day = next(row for row in result["parts"] if row["part"] == "same_day")
    assert same_day["samples"] == {"new": 4, "old": 4}
    assert "题量（这次 / 基线）" in report_module.comparison_markdown(result)
