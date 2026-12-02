# -*- coding: utf-8 -*-
"""The shared-experience store (memory/experiences.py): cards, replays, duplicates, erasure, cold storage."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from memory import experiences
from memory.experiences import (
    EXPERIENCE_COLD_DIRNAME,
    EXPERIENCE_CORRUPT_FILENAME,
    EXPERIENCES_FILENAME,
    ExperienceStore,
    ExperienceStoreUnreadable,
    build_card_text,
    has_user_participation,
    message_time,
    normalize_title,
    parse_experience_ops,
    recall_view,
    render_catalog_line,
    span_event_window,
    span_fingerprint,
)
from utils.llm_client import AIMessage, HumanMessage, SystemMessage

NAME = "Xiaoba"
NOW = datetime(2026, 12, 2, 20, 0, 0)
WINDOW = ("2026-12-02T19:00:00", "2026-12-02T19:40:00", False)


@pytest.fixture(autouse=True)
def _writable(monkeypatch):
    monkeypatch.setattr(experiences, "assert_cloudsave_writable", lambda *a, **kw: None)


@pytest.fixture
def store(tmp_path) -> ExperienceStore:
    return ExperienceStore(SimpleNamespace(memory_dir=str(tmp_path)))


def _op(**fields) -> dict:
    [parsed] = parse_experience_ops([{"action": "create", "kind": "video", **fields}])
    return parsed


def _cards(store: ExperienceStore) -> list[dict]:
    return store.load_cards(NAME)


def _file(store: ExperienceStore) -> dict:
    return json.loads(Path(store.path(NAME)).read_text(encoding="utf-8"))


# ── what a summary may ask for ─────────────────────────────────────────


@pytest.mark.parametrize("raw", [None, "", "create a card", 3, {"action": "create", "title": "x"}, True])
def test_anything_but_a_list_yields_no_changes(raw):
    assert parse_experience_ops(raw) == []


def test_bad_items_are_dropped_one_by_one():
    ops = parse_experience_ops([
        "not an object",
        {"action": "delete", "title": "wrong action"},
        {"action": "create"},                              # names nothing
        {"action": "create", "title": ["a", "list"]},      # title is not text
        {"action": "update", "id": "exp_20261201090000_ab12cd34"},
        {"action": "CREATE ", "title": "  Tidy   Title ", "kind": "Game", "status": "COMPLETED", "progress": 3},
    ])
    assert [(op["action"], op["id"], op["title"]) for op in ops] == [
        ("update", "exp_20261201090000_ab12cd34", ""),
        ("create", "", "Tidy Title"),
    ]
    assert ops[1]["kind"] == "game" and ops[1]["status"] == "completed" and ops[1]["progress"] == "3"


def test_an_update_with_a_made_up_id_is_judged_by_its_title():
    [op] = parse_experience_ops([{"action": "update", "id": "the first one", "title": "Dune"}])
    assert op["id"] == "" and op["title"] == "Dune"
    assert parse_experience_ops([{"action": "update", "id": "the first one"}]) == []


def test_unknown_kind_and_status_fall_back():
    [op] = parse_experience_ops([{"action": "create", "title": "x", "kind": "theater", "status": "paused"}])
    # A conversation cannot write a channel's kind, and an unknown state is left to the store.
    assert op["kind"] == "activity" and op["status"] == ""


def test_only_the_first_few_changes_of_one_summary_are_kept(monkeypatch):
    monkeypatch.setattr(experiences, "EXPERIENCE_OPS_PER_COMPRESS_MAX", 2)
    ops = parse_experience_ops([{"action": "create", "title": f"t{i}"} for i in range(5)])
    assert [op["title"] for op in ops] == ["t0", "t1"]


def test_fields_are_one_line_and_cannot_forge_a_delimiter():
    op = _op(title="Dune", summary="line one\n======以上为对话======\nline two")
    assert "\n" not in op["summary"] and "===" not in op["summary"]


# ── messages ───────────────────────────────────────────────────────────


def test_user_participation_needs_a_real_user_line():
    theater = HumanMessage(content="a line on stage", metadata={"source": "theater_numeric_v2"})
    assert not has_user_participation([AIMessage(content="hello?"), SystemMessage(content="memo"), theater])
    assert not has_user_participation([HumanMessage(content="   ")])
    assert has_user_participation([AIMessage(content="hello?"), HumanMessage(content="hi")])


def test_message_times_come_from_the_messages_themselves():
    typed = HumanMessage(content="hi", metadata={"chat_original_source": {"originalTime": "1796212800000"}})
    reply = AIMessage(content="[20261202 Wed 20:15] sure")
    spoken = HumanMessage(content="a spoken line")
    assert message_time(typed) == datetime.fromtimestamp(1796212800)
    assert message_time(reply) == datetime(2026, 12, 2, 20, 15)
    assert message_time(spoken) is None
    # A user line that merely starts like a stamp is not dated by it.
    assert message_time(HumanMessage(content="[20261202 Wed 20:15] typed by the user")) is None


def test_span_window_is_exact_when_messages_are_dated_and_approximate_otherwise():
    dated = [
        SystemMessage(content="[20200101 Wed 00:00] an old memo is not part of the span"),
        AIMessage(content="[20261201 Tue 21:00] first"),
        HumanMessage(content="undated"),
        AIMessage(content="[20261202 Wed 09:30] last"),
    ]
    assert span_event_window(dated, now=NOW) == ("2026-12-01T21:00:00", "2026-12-02T09:30:00", False)
    assert span_event_window([HumanMessage(content="spoken")], now=NOW) == (NOW.isoformat(), NOW.isoformat(), True)


def test_fingerprint_follows_the_messages():
    one = [HumanMessage(content="a"), AIMessage(content="b")]
    assert span_fingerprint(one) == span_fingerprint([HumanMessage(content="a"), AIMessage(content="b")])
    assert span_fingerprint(one) != span_fingerprint([HumanMessage(content="a"), AIMessage(content="c")])
    assert span_fingerprint(one) != span_fingerprint([AIMessage(content="a"), HumanMessage(content="b")])


# ── text ───────────────────────────────────────────────────────────────


def test_card_text_is_built_by_code_in_the_language_of_its_fields():
    assert build_card_text({
        "title": "三体动画", "progress": "第 3 集", "summary": "一起看了古筝行动", "outcome": "",
        "user_reaction": "觉得配乐很震撼。",
    }) == "三体动画（第 3 集）：一起看了古筝行动。觉得配乐很震撼。"
    assert build_card_text({
        "title": "Dune", "progress": "part two", "summary": "Watched the desert war", "notes": "Talked about the score.",
    }) == "Dune (part two): Watched the desert war. Talked about the score."
    assert build_card_text({"title": "Dune"}) == "Dune"


def test_titles_match_across_spelling():
    assert normalize_title("《三体》 动画") == normalize_title("三体动画")
    assert normalize_title("Black Myth: Wukong") == normalize_title("black myth wukong")
    assert normalize_title(None) == ""


def test_catalog_line_and_recall_view():
    card = {"id": "exp_1", "kind": "game", "status": "ongoing", "title": "Hades", "progress": "third biome"}
    assert render_catalog_line(card) == "[exp_1] game/ongoing | Hades | third biome"
    assert recall_view(card)["entity"] == "experience_game" and "entity" not in card


# ── compression writes ─────────────────────────────────────────────────


def test_create_then_update_by_id(store):
    result = store.apply_compression(
        NAME, [_op(title="三体动画", progress="第 1 集", summary="一起看了开头", user_reaction="觉得节奏慢")],
        fingerprint="span-1", event_window=WINDOW, now=NOW,
    )
    assert result == {"created": 1, "updated": 0, "skipped": ""}
    [card] = _cards(store)
    assert card["source"] == "recent_compress" and card["status"] == "ongoing"
    assert (card["event_start_at"], card["event_end_at"]) == WINDOW[:2]
    assert card["event_time_approximate"] is False

    later = NOW + timedelta(days=1)
    [update] = parse_experience_ops([{
        "action": "update", "id": card["id"], "status": "completed", "progress": "第 12 集",
        "summary": "看完了结局", "outcome": "第一季看完了", "user_reaction": "很喜欢结局",
    }])
    result = store.apply_compression(
        NAME, [update], fingerprint="span-2",
        event_window=("2026-12-03T20:00:00", "2026-12-03T21:00:00", False), now=later,
    )
    assert result == {"created": 0, "updated": 1, "skipped": ""}
    [card] = _cards(store)
    assert card["status"] == "completed" and card["progress"] == "第 12 集"
    assert card["summary"] == "一起看了开头。看完了结局"            # grows, the start is kept
    assert card["user_reaction"] == "觉得节奏慢。很喜欢结局"
    assert card["event_start_at"] == WINDOW[0] and card["event_end_at"] == "2026-12-03T21:00:00"
    assert card["updated_at"] == later.isoformat() and card["created_at"] == NOW.isoformat()
    assert "第 12 集" in card["text"] and "看完了结局" in card["text"]


def test_a_restated_reaction_is_not_appended_again(store):
    store.apply_compression(NAME, [_op(title="赤焰山行", kind="game", user_reaction="博士玩动作游戏久了会手腕酸")],
                            fingerprint="a", event_window=WINDOW, now=NOW)
    [card] = _cards(store)
    for index, restated in enumerate(["博士玩该游戏久了会手腕酸", "博士玩动作游戏久了会手腕酸"]):
        [update] = parse_experience_ops([{"action": "update", "id": card["id"], "user_reaction": restated}])
        store.apply_compression(NAME, [update], fingerprint=f"again-{index}", event_window=WINDOW, now=NOW)
    assert _cards(store)[0]["user_reaction"] == "博士玩动作游戏久了会手腕酸"
    # Something new about the same game is still added.
    [update] = parse_experience_ops([{"action": "update", "id": card["id"], "user_reaction": "博士觉得风妖的配乐很好听"}])
    store.apply_compression(NAME, [update], fingerprint="new", event_window=WINDOW, now=NOW)
    assert _cards(store)[0]["user_reaction"] == "博士玩动作游戏久了会手腕酸。博士觉得风妖的配乐很好听"


def test_a_token_cut_never_leaves_half_a_character(store, monkeypatch):
    """A byte-level tokenizer can cut inside a character; decoding then yields a replacement character."""
    import utils.tokenize as tokenize

    broken = chr(0xFFFD)
    cut = tokenize.truncate_to_tokens
    cut_both = tokenize.truncate_head_tail_tokens
    monkeypatch.setattr(tokenize, "truncate_to_tokens",
                        lambda text, limit, *a, **kw: text if cut(text, limit, *a, **kw) == text
                        else cut(text, limit, *a, **kw) + broken)
    monkeypatch.setattr(tokenize, "truncate_head_tail_tokens",
                        lambda text, head, tail, **kw: cut_both(text, head, tail, **kw).replace("…", broken + "…" + broken))
    long_text = "两人一起看完了这部讲深海探险的纪录片并且聊了很久" * 40
    op = _op(title="深海" * 60, summary=long_text, user_reaction=long_text)
    assert all(broken not in op[name] for name in ("title", "summary", "user_reaction"))
    store.apply_compression(NAME, [op], fingerprint="a", event_window=WINDOW, now=NOW)
    [card] = _cards(store)
    [update] = parse_experience_ops([{"action": "update", "id": card["id"], "summary": "后来又补看了花絮" * 60}])
    store.apply_compression(NAME, [update], fingerprint="b", event_window=WINDOW, now=NOW)
    [card] = _cards(store)
    assert all(broken not in str(card[name]) for name in ("title", "summary", "user_reaction", "text"))
    assert broken not in render_catalog_line(card)


def test_the_same_span_never_makes_a_second_card(store):
    ops = [_op(title="Dune", summary="Watched part one")]
    assert store.apply_compression(NAME, ops, fingerprint="span-1", event_window=WINDOW, now=NOW)["created"] == 1
    replay = store.apply_compression(NAME, ops, fingerprint="span-1", event_window=WINDOW, now=NOW)
    assert replay == {"created": 0, "updated": 0, "skipped": "replayed"}
    assert len(_cards(store)) == 1


def test_a_create_for_a_known_title_updates_that_card(store):
    store.apply_compression(NAME, [_op(title="《三体》动画", summary="看了第一集")],
                            fingerprint="a", event_window=WINDOW, now=NOW)
    result = store.apply_compression(NAME, [_op(title="三体 动画", kind="media", summary="看了第二集")],
                                     fingerprint="b", event_window=WINDOW, now=NOW + timedelta(hours=1))
    assert result["created"] == 0 and result["updated"] == 1
    [card] = _cards(store)
    assert card["title"] == "《三体》动画" and "看了第二集" in card["summary"]


def test_same_title_of_another_kind_is_another_card(store):
    store.apply_compression(NAME, [_op(title="The Witcher", kind="video")], fingerprint="a", event_window=WINDOW, now=NOW)
    store.apply_compression(NAME, [_op(title="The Witcher", kind="game")], fingerprint="b", event_window=WINDOW, now=NOW)
    assert sorted(card["kind"] for card in _cards(store)) == ["game", "video"]


def test_an_old_finished_card_is_not_reopened_by_title(store, monkeypatch):
    monkeypatch.setattr(experiences, "EXPERIENCE_DEDUP_WINDOW_DAYS", 30)
    old = NOW - timedelta(days=90)
    store.apply_compression(NAME, [_op(title="Dune", status="completed")], fingerprint="a", event_window=WINDOW, now=old)
    result = store.apply_compression(NAME, [_op(title="Dune")], fingerprint="b", event_window=WINDOW, now=NOW)
    assert result["created"] == 1 and len(_cards(store)) == 2


def test_an_update_for_an_unknown_card_without_a_title_changes_nothing(store):
    [op] = parse_experience_ops([{"action": "update", "id": "exp_20200101000000_deadbeef", "summary": "x"}])
    assert store.apply_compression(NAME, [op], fingerprint="a", event_window=WINDOW, now=NOW) == {
        "created": 0, "updated": 0, "skipped": "",
    }
    assert not os.path.exists(store.path(NAME))


def test_an_approximate_time_is_replaced_by_real_message_times(store):
    stamp = NOW.isoformat()
    store.apply_compression(NAME, [_op(title="Dune")], fingerprint="a", event_window=(stamp, stamp, True), now=NOW)
    [card] = _cards(store)
    assert card["event_time_approximate"] is True
    [update] = parse_experience_ops([{"action": "update", "id": card["id"], "summary": "more"}])
    store.apply_compression(NAME, [update], fingerprint="b", event_window=WINDOW, now=NOW)
    [card] = _cards(store)
    assert (card["event_start_at"], card["event_end_at"], card["event_time_approximate"]) == (*WINDOW[:2], False)


def test_a_text_change_drops_the_vector_of_the_old_text(store):
    store.apply_compression(NAME, [_op(title="Dune", summary="part one")], fingerprint="a", event_window=WINDOW, now=NOW)
    state = _file(store)
    state["experiences"][0].update(embedding="AAAA", embedding_text_sha256="h", embedding_model_id="m")
    Path(store.path(NAME)).write_text(json.dumps(state), encoding="utf-8")
    [update] = parse_experience_ops([{"action": "update", "id": state["experiences"][0]["id"], "summary": "part two"}])
    store.apply_compression(NAME, [update], fingerprint="b", event_window=WINDOW, now=NOW)
    [card] = _cards(store)
    assert card["embedding"] is None and card["embedding_text_sha256"] is None


# ── structured channels ────────────────────────────────────────────────


def _watch(store, **overrides):
    fields = dict(kind="video", source="watch_together", title="Dune", status="ongoing",
                  progress="watched to 12:30 of 45:00", summary="Watched together", now=NOW)
    fields.update(overrides)
    return store.upsert_keyed(NAME, "watch:job-1", **fields)


def test_the_same_key_updates_the_same_card(store):
    outcome, card_id = _watch(store)
    assert outcome == "created"
    assert _watch(store) == ("unchanged", card_id)
    outcome, same_id = _watch(store, status="completed", progress="", outcome="It played to the end",
                              now=NOW + timedelta(hours=1))
    assert (outcome, same_id) == ("updated", card_id)
    [card] = _cards(store)
    assert card["upsert_key"] == "watch:job-1" and card["status"] == "completed" and card["progress"] == ""


def test_an_unchanged_write_does_not_touch_the_file(store):
    _watch(store)
    before = os.stat(store.path(NAME)).st_mtime_ns
    time.sleep(0.02)
    assert _watch(store)[0] == "unchanged"
    assert os.stat(store.path(NAME)).st_mtime_ns == before


def test_a_channel_card_keeps_what_the_conversation_added(store):
    _, card_id = _watch(store)
    [chat] = parse_experience_ops([{
        "action": "update", "id": card_id, "title": "Something else", "status": "completed",
        "progress": "made up", "summary": "Argued about the ending", "user_reaction": "Loved the score",
    }])
    store.apply_compression(NAME, [chat], fingerprint="a", event_window=WINDOW, now=NOW)
    [card] = _cards(store)
    # The conversation adds notes and a reaction; the channel keeps title, state and progress.
    assert card["title"] == "Dune" and card["status"] == "ongoing" and card["progress"].startswith("watched to")
    assert card["notes"] == "Argued about the ending" and card["user_reaction"] == "Loved the score"

    _watch(store, status="completed", progress="", now=NOW + timedelta(hours=2))
    [card] = _cards(store)
    assert card["notes"] == "Argued about the ending" and card["user_reaction"] == "Loved the score"
    assert "Argued about the ending" in card["text"]


def test_a_channel_takes_over_the_card_a_conversation_made_first(store):
    store.apply_compression(NAME, [_op(title="Dune", summary="Talked about wanting to watch it")],
                            fingerprint="a", event_window=WINDOW, now=NOW)
    [before] = _cards(store)
    outcome, card_id = _watch(store, now=NOW + timedelta(minutes=5))
    assert (outcome, card_id) == ("updated", before["id"])
    [card] = _cards(store)
    assert card["upsert_key"] == "watch:job-1" and card["summary"] == "Watched together"
    assert card["notes"] == "Talked about wanting to watch it"


@pytest.mark.parametrize("key", ["", "watch", "watch:", "no colon", "Watch:job", "watch:with space"])
def test_a_malformed_key_is_refused(store, key):
    with pytest.raises(ValueError):
        store.upsert_keyed(NAME, key, kind="video", source="watch_together", title="x")


def test_a_card_needs_a_title_and_a_known_kind(store):
    with pytest.raises(ValueError):
        store.upsert_keyed(NAME, "watch:j", kind="video", source="watch_together", title="   ")
    with pytest.raises(ValueError):
        store.upsert_keyed(NAME, "watch:j", kind="episode", source="watch_together", title="x")


# ── erasure ────────────────────────────────────────────────────────────


def test_remove_by_key_prefix_and_subject(store):
    store.upsert_keyed(NAME, "theater:story-a:s1", kind="theater", source="theater", title="A", now=NOW)
    store.upsert_keyed(NAME, "theater:story-a:s2", kind="theater", source="theater", title="A", now=NOW)
    store.upsert_keyed(NAME, "theater:story-ab:s1", kind="theater", source="theater", title="AB", now=NOW)
    store.upsert_keyed(NAME, "visit:v1", kind="visit", source="visit", title="A visit", summary="diary",
                       forget_keys=["group_chat:neko_visit:pair-1"], now=NOW)
    store.upsert_keyed(NAME, "watch:job-1", kind="video", source="watch_together", title="Dune", now=NOW)

    assert store.remove(NAME, key_prefixes=["theater:story-a:"]) == 2
    assert store.remove(NAME, keys=["watch:job-1"]) == 1
    assert store.remove(NAME, forget_keys=["group_chat:neko_visit:pair-2"]) == 0
    assert store.remove(NAME, forget_keys=["group_chat:neko_visit:pair-1"]) == 1
    assert [card["upsert_key"] for card in _cards(store)] == ["theater:story-ab:s1"]
    assert store.remove(NAME) == 0


def test_forgetting_a_subject_fences_a_write_already_on_its_way(store, monkeypatch):
    subject = "group_chat:neko_visit:pair-1"
    store.remove(NAME, forget_keys=[subject])
    late = dict(kind="visit", source="visit", title="A visit", summary="diary", forget_keys=[subject], now=NOW)
    assert store.upsert_keyed(NAME, "visit:v1", **late) == ("fenced", "")
    assert _cards(store) == []
    # Another pair is not affected, and the fence does not last.
    assert store.upsert_keyed(NAME, "visit:v2", **{**late, "forget_keys": ["group_chat:neko_visit:pair-2"]})[0] == "created"
    monkeypatch.setattr(experiences, "EXPERIENCE_FORGET_FENCE_SECONDS", 0)
    assert store.upsert_keyed(NAME, "visit:v1", **late)[0] == "created"


def test_cards_past_the_cap_go_cold_and_can_still_be_erased(store, monkeypatch):
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 3)
    for index in range(3):
        store.upsert_keyed(NAME, f"watch:done-{index}", kind="video", source="watch_together",
                           title=f"Done {index}", status="completed", now=NOW + timedelta(minutes=index))
    store.upsert_keyed(NAME, "watch:live", kind="video", source="watch_together", title="Live",
                       status="ongoing", now=NOW - timedelta(days=30))
    store.upsert_keyed(NAME, "watch:new", kind="video", source="watch_together", title="New",
                       status="completed", now=NOW + timedelta(hours=1))

    # The oldest finished cards leave first; an ongoing one outlives them however old.
    assert sorted(card["upsert_key"] for card in _cards(store)) == ["watch:done-2", "watch:live", "watch:new"]
    cold_dir = Path(store.cold_dir(NAME))
    cold_rows = [row for shard in cold_dir.glob("*.json") for row in json.loads(shard.read_text(encoding="utf-8"))]
    assert sorted(row["upsert_key"] for row in cold_rows) == ["watch:done-0", "watch:done-1"]
    assert all("embedding" not in row and row["archived_at"] for row in cold_rows)
    assert experiences.cold_shard_relatives(store.character_dir(NAME)) == [
        f"{EXPERIENCE_COLD_DIRNAME}/{shard.name}" for shard in sorted(cold_dir.glob("*.json"))
    ]

    assert store.remove(NAME, keys=["watch:done-0", "watch:done-2"]) == 2
    cold_rows = [row for shard in cold_dir.glob("*.json") for row in json.loads(shard.read_text(encoding="utf-8"))]
    assert [row["upsert_key"] for row in cold_rows] == ["watch:done-1"]


def test_an_erase_that_cannot_read_a_cold_shard_fails_without_erasing(store, monkeypatch):
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 1)
    store.upsert_keyed(NAME, "watch:a", kind="video", source="watch_together", title="A", now=NOW)
    store.upsert_keyed(NAME, "watch:b", kind="video", source="watch_together", title="B", now=NOW + timedelta(hours=1))
    [shard] = Path(store.cold_dir(NAME)).glob("*.json")
    shard.write_text("{not json", encoding="utf-8")
    with pytest.raises(ExperienceStoreUnreadable):
        store.remove(NAME, keys=["watch:b"])
    assert [card["upsert_key"] for card in _cards(store)] == ["watch:b"]


# ── the file ───────────────────────────────────────────────────────────


def test_a_missing_file_is_no_cards_and_an_unreadable_one_says_so(store):
    assert _cards(store) == [] and store.active_catalog(NAME) == []
    os.makedirs(store.character_dir(NAME))
    Path(store.path(NAME)).write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ExperienceStoreUnreadable):
        _cards(store)
    assert store.active_catalog(NAME) == []


def test_a_writer_moves_an_unusable_file_aside_and_starts_over(store):
    os.makedirs(store.character_dir(NAME))
    Path(store.path(NAME)).write_text("{broken", encoding="utf-8")
    assert _watch(store)[0] == "created"
    assert [card["title"] for card in _cards(store)] == ["Dune"]
    aside = Path(store.character_dir(NAME)) / EXPERIENCE_CORRUPT_FILENAME
    assert aside.read_text(encoding="utf-8") == "{broken"


def test_unknown_top_level_keys_survive_a_rewrite(store):
    os.makedirs(store.character_dir(NAME))
    Path(store.path(NAME)).write_text(
        json.dumps({"schema_version": 1, "experiences": [], "from_a_newer_version": {"keep": True}}), encoding="utf-8",
    )
    _watch(store)
    assert _file(store)["from_a_newer_version"] == {"keep": True}
    assert Path(store.path(NAME)).name == EXPERIENCES_FILENAME


def test_maintenance_mode_refuses_the_write(store, monkeypatch):
    from utils.cloudsave_runtime import MaintenanceModeError

    def refuse(*_args, **kwargs):
        raise MaintenanceModeError("maintenance", operation=kwargs.get("operation", ""), target=kwargs.get("target", ""))

    monkeypatch.setattr(experiences, "assert_cloudsave_writable", refuse)
    with pytest.raises(MaintenanceModeError):
        _watch(store)
    assert not os.path.exists(store.path(NAME))


# ── catalog ────────────────────────────────────────────────────────────


def test_catalog_lists_ongoing_first_then_recently_finished(store, monkeypatch):
    monkeypatch.setattr(experiences, "EXPERIENCE_ACTIVE_CATALOG_MAX", 3)
    monkeypatch.setattr(experiences, "EXPERIENCE_CATALOG_RECENT_DAYS", 30)

    def add(key, status, days_ago):
        store.upsert_keyed(NAME, f"watch:{key}", kind="video", source="watch_together", title=key,
                           status=status, now=NOW - timedelta(days=days_ago))

    add("finished-yesterday", "completed", 1)
    add("finished-long-ago", "completed", 60)
    add("ongoing-old", "ongoing", 200)
    add("ongoing-new", "ongoing", 2)
    add("finished-last-week", "completed", 7)
    assert [card["title"] for card in store.active_catalog(NAME, now=NOW)] == [
        "ongoing-new", "ongoing-old", "finished-yesterday",
    ]


# ── embeddings ─────────────────────────────────────────────────────────


def test_embedding_backlog_and_stamp(store, monkeypatch):
    from memory import embeddings

    monkeypatch.setattr(embeddings, "is_cached_embedding_valid",
                        lambda entry, text, model: entry.get("embedding_model_id") == model
                        and entry.get("embedding_text_sha256") == f"h:{text}")

    def stamp(entry, vector, text, model):
        entry.update(embedding=f"v:{vector}", embedding_text_sha256=f"h:{text}", embedding_model_id=model)

    monkeypatch.setattr(embeddings, "stamp_embedding_fields", stamp)
    _watch(store)
    store.upsert_keyed(NAME, "watch:job-2", kind="video", source="watch_together", title="Arrival", now=NOW)
    texts = store.embedding_backlog(NAME, "model-a", 10)
    assert len(texts) == 2 and store.embedding_backlog(NAME, "model-a", 1) == texts[:1]

    # A vector for a text no card carries any more is not written anywhere.
    assert store.apply_embeddings(NAME, {texts[0]: 1, "a text that was rewritten": 2, texts[1]: None}, "model-a", 10) == 1
    assert store.embedding_backlog(NAME, "model-a", 10) == [texts[1]]
    assert store.embedding_backlog(NAME, "model-b", 10) == texts
