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
    has_keyed_visit_diary,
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
    # The character directory is there before any card: recent.json lives in
    # it, and a compression never has to create it.
    (tmp_path / NAME).mkdir()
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


def test_fingerprint_tells_the_same_words_on_two_days_apart():
    def span(stamp):
        return [HumanMessage(content="good night", metadata={"recent_memory_time": stamp}),
                AIMessage(content="sleep well")]

    monday, tuesday = 1_796_000_000_000, 1_796_086_400_000
    assert span_fingerprint(span(monday)) == span_fingerprint(span(monday))      # a replay is still a replay
    assert span_fingerprint(span(monday)) != span_fingerprint(span(tuesday))
    typed = [HumanMessage(content="good night", metadata={"chat_original_source": {"originalTime": monday}})]
    later = [HumanMessage(content="good night", metadata={"chat_original_source": {"originalTime": tuesday}})]
    assert span_fingerprint(typed) != span_fingerprint(later)
    # The two stamps are separate fields: one moving into the other is another span.
    assert span_fingerprint(typed) != span_fingerprint([HumanMessage(content="good night",
                                                                     metadata={"recent_memory_time": monday})])


def test_a_visit_diary_in_the_span_is_recognized():
    visit_id = "v" * 22                                    # a visit id is 22 characters
    diary = AIMessage(content="[20261202 Wed 20:15] We visited.",
                      metadata={"idempotency_key": f"visit-debrief:{visit_id}"})
    assert has_keyed_visit_diary([HumanMessage(content="hi"), diary]) is True
    assert has_keyed_visit_diary([HumanMessage(content="hi"), AIMessage(content="hello")]) is False
    other = AIMessage(content="facts", metadata={"idempotency_key": f"visit-facts:{visit_id}"})
    assert has_keyed_visit_diary([other]) is False
    stored = {"type": "ai", "data": {"content": "d", "metadata": {"idempotency_key": f"visit-debrief:{visit_id}"}}}
    assert has_keyed_visit_diary([stored]) is True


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


def test_signs_that_belong_to_a_name_keep_two_titles_apart(store):
    assert len({normalize_title("C"), normalize_title("C++"), normalize_title("C#")}) == 3
    assert normalize_title("Ｃ＋＋ ") == normalize_title("c++")
    store.apply_compression(NAME, [_op(title="C", kind="activity"), _op(title="C++", kind="activity")],
                            fingerprint="a", event_window=WINDOW, now=NOW)
    assert sorted(card["title"] for card in _cards(store)) == ["C", "C++"]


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


def _react(store, card_id, reaction, fingerprint):
    [update] = parse_experience_ops([{"action": "update", "id": card_id, "user_reaction": reaction}])
    store.apply_compression(NAME, [update], fingerprint=fingerprint, event_window=WINDOW, now=NOW)
    return _cards(store)[0]["user_reaction"]


def test_a_repeated_reaction_is_not_appended_again(store):
    store.apply_compression(NAME, [_op(title="赤焰山行", kind="game", user_reaction="博士玩动作游戏久了会手腕酸")],
                            fingerprint="a", event_window=WINDOW, now=NOW)
    [card] = _cards(store)
    # The same sentence again, with or without its full stop, and inside a longer answer.
    for index, repeated in enumerate(["博士玩动作游戏久了会手腕酸", "博士玩动作游戏久了会手腕酸。", "博士玩动作游戏久了会手腕酸！"]):
        assert _react(store, card["id"], repeated, f"again-{index}") == "博士玩动作游戏久了会手腕酸"
    # Something new about the same game is still added.
    assert _react(store, card["id"], "博士觉得风妖的配乐很好听", "new") == "博士玩动作游戏久了会手腕酸。博士觉得风妖的配乐很好听"
    # Both sentences once more, in the same order: nothing changes.
    assert _react(store, card["id"], "博士玩动作游戏久了会手腕酸。博士觉得风妖的配乐很好听", "both") == \
        "博士玩动作游戏久了会手腕酸。博士觉得风妖的配乐很好听"
    # An answer that ends on a sentence from further back and adds another: each is still there once,
    # the one said again now after the one it was said after.
    assert _react(store, card["id"], "博士玩动作游戏久了会手腕酸。博士想把手柄换成摇杆", "mixed") == \
        "博士觉得风妖的配乐很好听。博士玩动作游戏久了会手腕酸。博士想把手柄换成摇杆"


def test_a_number_with_a_decimal_point_stays_in_one_piece(store):
    """A full stop inside a number is not the end of a sentence."""
    store.apply_compression(NAME, [_op(title="Dune", user_reaction="Rated it 4.5 out of 5.")],
                            fingerprint="a", event_window=WINDOW, now=NOW)
    [card] = _cards(store)
    assert _react(store, card["id"], "Loved the soundtrack.", "b") == "Rated it 4.5 out of 5. Loved the soundtrack."
    assert _react(store, card["id"], "Rated it 4.5 out of 5.", "c") == "Loved the soundtrack. Rated it 4.5 out of 5."
    assert "4.5" in _cards(store)[0]["text"]


def test_a_view_the_user_returns_to_is_the_last_word(store):
    """Liked it, then did not, then liked it again: recall must not end on "did not"."""
    store.apply_compression(NAME, [_op(title="Dune", user_reaction="博士喜欢这个结局")],
                            fingerprint="a", event_window=WINDOW, now=NOW)
    [card] = _cards(store)
    assert _react(store, card["id"], "博士不喜欢这个结局", "b") == "博士喜欢这个结局。博士不喜欢这个结局"
    assert _react(store, card["id"], "博士喜欢这个结局", "c") == "博士不喜欢这个结局。博士喜欢这个结局"
    # Saying it once more right away is a repeat.
    assert _react(store, card["id"], "博士喜欢这个结局。", "d") == "博士不喜欢这个结局。博士喜欢这个结局"


@pytest.mark.parametrize("first,second", [
    ("I liked the ending", "I disliked the ending"),
    ("I disliked the ending", "I liked the ending"),
    ("博士很喜欢这个结局", "博士不喜欢这个结局"),
    ("博士不喜欢这个结局", "博士喜欢这个结局"),
    ("不喜欢这个结局", "喜欢这个结局"),          # the new one is even contained in the old one
])
def test_a_changed_mind_is_kept_not_taken_for_a_repeat(store, first, second):
    store.apply_compression(NAME, [_op(title="Dune", user_reaction=first)],
                            fingerprint="a", event_window=WINDOW, now=NOW)
    [card] = _cards(store)
    reaction = _react(store, card["id"], second, "b")
    # Both are there, the later one after the earlier one ("ends with the
    # second" alone would also hold for the first when it contains the second).
    assert reaction.startswith(first) and reaction.endswith(second) and len(reaction) > len(first) + len(second)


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
    assert _cards(store) == []


def test_an_update_naming_a_card_that_is_gone_does_not_write_it_again(store):
    """The model read the catalog, the person was forgotten, then the summary was committed."""
    subject = "group_chat:neko_visit:pair-1"
    _outcome, card_id = store.upsert_keyed(NAME, "visit:v1", kind="visit", source="visit", title="A visit",
                                           summary="the diary", forget_keys=[subject], now=NOW)
    removed = store.remove(NAME, forget_keys=[subject])
    assert removed == 1
    [op] = parse_experience_ops([{"action": "update", "id": card_id, "kind": "activity", "title": "A visit",
                                  "summary": "They visited a friend and talked about films."}])
    assert op["id"] == card_id and op["title"]
    result = store.apply_compression(NAME, [op], fingerprint="a", event_window=WINDOW, now=NOW)
    assert (result["created"], result["updated"]) == (0, 0)
    assert _cards(store) == []


def test_a_span_that_changed_nothing_is_remembered_all_the_same(store):
    """Replayed after a later span moved the card on, it would put the card back."""
    store.apply_compression(NAME, [_op(title="Dune", progress="episode 3")], fingerprint="first",
                            event_window=WINDOW, now=NOW)
    [card] = _cards(store)
    [same] = parse_experience_ops([{"action": "update", "id": card["id"], "progress": "episode 3"}])
    assert store.apply_compression(NAME, [same], fingerprint="S", event_window=WINDOW, now=NOW)["updated"] == 0
    [later] = parse_experience_ops([{"action": "update", "id": card["id"], "progress": "episode 4"}])
    store.apply_compression(NAME, [later], fingerprint="later", event_window=WINDOW, now=NOW)
    replayed = store.apply_compression(NAME, [same], fingerprint="S", event_window=WINDOW, now=NOW)
    assert replayed["skipped"] == "replayed"
    assert _cards(store)[0]["progress"] == "episode 4"


def test_a_dated_span_dates_a_card_even_when_it_says_nothing_new(store):
    moment = "2026-12-05T10:00:00"
    store.apply_compression(NAME, [_op(title="Dune", progress="episode 3")], fingerprint="a",
                            event_window=(moment, moment, True), now=NOW)
    [card] = _cards(store)
    [same] = parse_experience_ops([{"action": "update", "id": card["id"], "progress": "episode 3"}])
    result = store.apply_compression(NAME, [same], fingerprint="b", event_window=WINDOW, now=NOW)
    assert result["updated"] == 1
    [card] = _cards(store)
    assert (card["event_start_at"], card["event_end_at"], card["event_time_approximate"]) == (*WINDOW[:2], False)
    # The same again: neither the text nor the dates change, so nothing is rewritten.
    assert store.apply_compression(NAME, [same], fingerprint="c", event_window=WINDOW, now=NOW)["updated"] == 0


@pytest.mark.parametrize("write", ["upsert", "compression", "erase"])
def test_no_write_while_a_rename_or_delete_fences_the_name(store, monkeypatch, write):
    """The directory may already be there again under a new owner; the fence does not look at the disk."""
    _watch(store)
    before = Path(store.path(NAME)).read_bytes()
    monkeypatch.setattr("utils.character_memory.is_character_write_fenced", lambda name: name == NAME)
    with pytest.raises(ExperienceStoreUnreadable):
        if write == "upsert":
            _watch(store, progress="later")
        elif write == "compression":
            store.apply_compression(NAME, [_op(title="Another")], fingerprint="a", event_window=WINDOW, now=NOW)
        else:
            store.remove(NAME, keys=["watch:job-1"])
    assert Path(store.path(NAME)).read_bytes() == before


def test_a_real_window_survives_an_undated_update(store):
    """Day 1 dated, day 5 undated, day 7 dated: the card still starts on day 1."""
    day1 = ("2026-12-01T19:00:00", "2026-12-01T19:40:00", False)
    day7 = ("2026-12-07T21:00:00", "2026-12-07T21:30:00", False)
    store.apply_compression(NAME, [_op(title="Dune")], fingerprint="a", event_window=day1, now=NOW)
    [card] = _cards(store)

    def update(summary, fingerprint, window):
        [op] = parse_experience_ops([{"action": "update", "id": card["id"], "summary": summary}])
        store.apply_compression(NAME, [op], fingerprint=fingerprint, event_window=window, now=NOW)
        [after] = _cards(store)
        return after["event_start_at"], after["event_end_at"], after["event_time_approximate"]

    moment = "2026-12-05T10:00:00"
    assert update("more", "b", (moment, moment, True)) == (*day1[:2], False)      # the text changed, the dates did not
    assert _cards(store)[0]["summary"].endswith("more")
    assert update("even more", "c", day7) == (day1[0], day7[1], False)


def test_two_compression_moments_stay_approximate(store):
    first, second = "2026-12-01T10:00:00", "2026-12-05T10:00:00"
    store.apply_compression(NAME, [_op(title="Dune")], fingerprint="a", event_window=(first, first, True), now=NOW)
    [card] = _cards(store)
    [op] = parse_experience_ops([{"action": "update", "id": card["id"], "summary": "more"}])
    store.apply_compression(NAME, [op], fingerprint="b", event_window=(second, second, True), now=NOW)
    [card] = _cards(store)
    assert (card["event_start_at"], card["event_end_at"], card["event_time_approximate"]) == (first, second, True)


def test_a_channel_replaces_a_window_that_was_only_a_compression_moment(store):
    """Taking over a card dated by a compression moment must not call that moment exact."""
    moment = "2026-12-05T10:00:00"
    store.apply_compression(NAME, [_op(title="Dune", summary="talked about it")],
                            fingerprint="a", event_window=(moment, moment, True), now=NOW)
    _watch(store, event_start_at="2026-12-01T20:00:00", event_end_at="2026-12-01T21:00:00")
    [card] = _cards(store)
    assert (card["event_start_at"], card["event_end_at"], card["event_time_approximate"]) == \
        ("2026-12-01T20:00:00", "2026-12-01T21:00:00", False)


def test_a_channel_widens_a_window_of_real_times(store):
    _watch(store, event_start_at="2026-12-01T20:00:00", event_end_at="2026-12-01T21:00:00")
    _watch(store, progress="later", event_start_at="2026-12-03T20:00:00", event_end_at="2026-12-03T21:00:00")
    [card] = _cards(store)
    assert (card["event_start_at"], card["event_end_at"]) == ("2026-12-01T20:00:00", "2026-12-03T21:00:00")


def test_a_write_taken_back_does_not_leave_its_date_on_the_card(store):
    episode = dict(kind="theater", source="theater", title="A", now=NOW)
    store.upsert_keyed(NAME, "theater:s:1", summary="first", event_start_at="2026-12-01T20:00:00",
                       event_end_at="2026-12-01T20:00:00", **episode)
    store.upsert_keyed(NAME, "theater:s:1", summary="second", event_start_at="2026-12-04T20:00:00",
                       event_end_at="2026-12-04T20:00:00", **episode)
    assert _cards(store)[0]["event_end_at"] == "2026-12-04T20:00:00"
    store.upsert_keyed(NAME, "theater:s:1", summary="first", event_start_at="2026-12-01T20:00:00",
                       event_end_at="2026-12-01T20:00:00", replace_window=True, **episode)
    [card] = _cards(store)
    assert (card["summary"], card["event_start_at"], card["event_end_at"]) == \
        ("first", "2026-12-01T20:00:00", "2026-12-01T20:00:00")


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


def test_a_write_asked_for_earlier_does_not_land_on_top_of_a_later_one(store):
    """The caller sends its writes in order; one that timed out there can still arrive here last."""
    finished = dict(status="completed", progress="", outcome="It played to the end")
    assert _watch(store, order=("main-1", 1))[0] == "created"
    assert _watch(store, order=("main-1", 3), **finished)[0] == "updated"
    outcome, card_id = _watch(store, order=("main-1", 2), progress="watched to 20:00 of 45:00")
    assert outcome == "stale" and card_id == _cards(store)[0]["id"]
    [card] = _cards(store)
    assert card["status"] == "completed" and card["outcome"] == "It played to the end"
    # The numbering of another writer (the caller restarted) is its own.
    assert _watch(store, order=("main-2", 1), progress="watched again to 05:00 of 45:00", status="ongoing")[0] == "updated"
    # A write without a number is taken as it comes.
    assert _watch(store, **finished)[0] == "updated"


def test_a_later_write_that_changes_nothing_is_still_the_later_one(store):
    _watch(store, order=("main-1", 1))
    assert _watch(store, order=("main-1", 5))[0] == "unchanged"
    assert _cards(store)[0]["write_order"] == ["main-1", 5]
    assert _watch(store, order=("main-1", 3), progress="older")[0] == "stale"
    assert _cards(store)[0]["progress"] == "watched to 12:30 of 45:00"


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


def test_a_new_key_takes_over_the_conversation_card_not_another_keys_card(store):
    """An earlier viewing has a card of the same title; the conversation's card must not be missed behind it."""
    long_ago = NOW - timedelta(days=60)
    store.upsert_keyed(NAME, "watch:a", kind="video", source="watch_together", title="Dune", status="completed",
                       now=long_ago)
    store.apply_compression(NAME, [_op(title="Dune", summary="They talked about the ending.")],
                            fingerprint="a", event_window=WINDOW, now=NOW)
    assert len(_cards(store)) == 2                           # the old viewing is past the window: a card of its own
    store.upsert_keyed(NAME, "watch:a", kind="video", source="watch_together", title="Dune", status="completed",
                       progress="rewatched", now=NOW + timedelta(minutes=1))
    outcome, _ = store.upsert_keyed(NAME, "watch:b", kind="video", source="watch_together", title="Dune",
                                    status="ongoing", now=NOW + timedelta(minutes=2))
    assert outcome == "updated"
    by_key = {card["upsert_key"]: card for card in _cards(store)}
    assert sorted(by_key) == ["watch:a", "watch:b"]
    assert by_key["watch:b"]["notes"] == "They talked about the ending."
    assert by_key["watch:a"]["notes"] == "" and by_key["watch:a"]["progress"] == "rewatched"


def test_talking_about_it_later_does_not_move_when_a_channel_card_happened(store):
    """When the episode was played is the channel's to say; the chat adds notes, not days."""
    played = "2026-12-01T20:00:00"
    _outcome, card_id = store.upsert_keyed(NAME, "theater:s:1", kind="theater", source="theater", title="A",
                                           summary="the episode", event_start_at=played, event_end_at=played, now=NOW)
    [op] = parse_experience_ops([{"action": "update", "id": card_id, "summary": "They talked it over.",
                                  "user_reaction": "Master liked the ending."}])
    later = ("2026-12-04T21:00:00", "2026-12-04T21:30:00", False)
    assert store.apply_compression(NAME, [op], fingerprint="a", event_window=later, now=NOW)["updated"] == 1
    [card] = _cards(store)
    assert card["notes"] == "They talked it over." and card["user_reaction"] == "Master liked the ending."
    assert (card["event_start_at"], card["event_end_at"]) == (played, played)


def test_a_summary_moved_into_the_notes_is_cut_to_the_notes_cap(store, monkeypatch):
    import utils.tokenize as tokenize

    monkeypatch.setitem(experiences._FIELD_CAPS, "notes", 6)
    long_summary = "They talked about the film for a very long time and about everything in it"
    store.apply_compression(NAME, [_op(title="Dune", summary=long_summary)], fingerprint="a", event_window=WINDOW, now=NOW)
    assert tokenize.count_tokens(_cards(store)[0]["summary"]) > 6
    _watch(store)
    [card] = _cards(store)
    assert card["notes"] and tokenize.count_tokens(card["notes"]) <= 6
    assert long_summary.startswith(card["notes"])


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

    removed = store.remove(NAME, key_prefixes=["theater:story-a:"])
    assert removed == 2
    removed = store.remove(NAME, keys=["watch:job-1"])
    assert removed == 1
    removed = store.remove(NAME, forget_keys=["group_chat:neko_visit:pair-2"])
    assert removed == 0
    removed = store.remove(NAME, forget_keys=["group_chat:neko_visit:pair-1"])
    assert removed == 1
    assert [card["upsert_key"] for card in _cards(store)] == ["theater:story-ab:s1"]
    removed = store.remove(NAME)
    assert removed == 0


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

    removed = store.remove(NAME, keys=["watch:done-0", "watch:done-2"])
    assert removed == 2
    cold_rows = [row for shard in cold_dir.glob("*.json") for row in json.loads(shard.read_text(encoding="utf-8"))]
    assert [row["upsert_key"] for row in cold_rows] == ["watch:done-1"]


def _cold_rows(store) -> list[dict]:
    return [row for shard in sorted(Path(store.cold_dir(NAME)).glob("*.json"))
            for row in json.loads(shard.read_text(encoding="utf-8"))]


def test_the_card_just_written_never_goes_cold(store, monkeypatch):
    """A file full of ongoing cards: a finished one written now must not be the one pushed out."""
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 3)
    for index in range(3):
        store.upsert_keyed(NAME, f"watch:live-{index}", kind="video", source="watch_together",
                           title=f"Live {index}", status="ongoing", now=NOW + timedelta(minutes=index))
    outcome, card_id = store.upsert_keyed(NAME, "game:soccer:1", kind="game", source="game_archive", title="Soccer",
                                          status="completed", now=NOW + timedelta(hours=1))
    assert outcome == "created"
    assert card_id in [card["id"] for card in _cards(store)]
    assert [row["upsert_key"] for row in _cold_rows(store)] == ["watch:live-0"]

    # The same for cards a compression makes.
    result = store.apply_compression(NAME, [_op(title="A finished film", status="completed")],
                                     fingerprint="a", event_window=WINDOW, now=NOW + timedelta(hours=2))
    assert result["created"] == 1
    assert "A finished film" in [card["title"] for card in _cards(store)]


def test_an_ongoing_card_nobody_touches_goes_before_a_finished_one(store, monkeypatch):
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 2)
    stale = NOW - timedelta(days=experiences.EXPERIENCE_ONGOING_STALE_DAYS + 30)
    store.upsert_keyed(NAME, "watch:abandoned", kind="video", source="watch_together", title="Abandoned",
                       status="ongoing", now=stale)
    store.upsert_keyed(NAME, "watch:done", kind="video", source="watch_together", title="Done",
                       status="completed", now=NOW - timedelta(days=10))
    store.upsert_keyed(NAME, "watch:new", kind="video", source="watch_together", title="New",
                       status="completed", now=NOW)
    assert sorted(card["upsert_key"] for card in _cards(store)) == ["watch:done", "watch:new"]
    assert [row["upsert_key"] for row in _cold_rows(store)] == ["watch:abandoned"]


def test_an_ongoing_card_still_in_use_outlives_the_finished_ones(store, monkeypatch):
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 2)
    store.upsert_keyed(NAME, "watch:live", kind="video", source="watch_together", title="Live",
                       status="ongoing", now=NOW - timedelta(days=30))
    store.upsert_keyed(NAME, "watch:done", kind="video", source="watch_together", title="Done",
                       status="completed", now=NOW - timedelta(days=1))
    store.upsert_keyed(NAME, "watch:new", kind="video", source="watch_together", title="New",
                       status="completed", now=NOW)
    assert sorted(card["upsert_key"] for card in _cards(store)) == ["watch:live", "watch:new"]


def test_a_retried_move_leaves_one_cold_copy(store, monkeypatch):
    """Cold is written, the active rewrite fails, the next write moves the same card again."""
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 1)
    store.upsert_keyed(NAME, "watch:a", kind="video", source="watch_together", title="A", status="completed", now=NOW)
    real_write = experiences.atomic_write_json
    active = os.path.normpath(store.path(NAME))

    def fail_active_once(target, *args, **kwargs):
        if os.path.normpath(str(target)) == active:
            monkeypatch.setattr(experiences, "atomic_write_json", real_write)
            raise OSError("disk hiccup")
        return real_write(target, *args, **kwargs)

    monkeypatch.setattr(experiences, "atomic_write_json", fail_active_once)
    later = dict(kind="video", source="watch_together", title="B", status="completed", now=NOW + timedelta(hours=1))
    with pytest.raises(OSError):
        store.upsert_keyed(NAME, "watch:b", **later)
    assert [card["upsert_key"] for card in _cards(store)] == ["watch:a"]          # the rewrite never landed
    assert [row["upsert_key"] for row in _cold_rows(store)] == ["watch:a"]        # but cold already has it

    assert store.upsert_keyed(NAME, "watch:b", **later)[0] == "created"
    assert [card["upsert_key"] for card in _cards(store)] == ["watch:b"]
    assert [row["upsert_key"] for row in _cold_rows(store)] == ["watch:a"]


def test_a_write_in_between_does_not_confirm_a_move_that_never_landed(store, monkeypatch):
    """A vector being stamped is a successful write of a file that still holds the moved card."""
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 1)
    store.upsert_keyed(NAME, "watch:a", kind="video", source="watch_together", title="A", status="completed", now=NOW)
    real_write = experiences.atomic_write_json
    active = os.path.normpath(store.path(NAME))

    def fail_active_once(target, *args, **kwargs):
        if os.path.normpath(str(target)) == active:
            monkeypatch.setattr(experiences, "atomic_write_json", real_write)
            raise OSError("disk hiccup")
        return real_write(target, *args, **kwargs)

    monkeypatch.setattr(experiences, "atomic_write_json", fail_active_once)
    later = dict(kind="video", source="watch_together", title="B", status="completed", now=NOW + timedelta(hours=1))
    with pytest.raises(OSError):
        store.upsert_keyed(NAME, "watch:b", **later)
    [stuck] = store._cold_unconfirmed[NAME]
    store._write(NAME, store._load_for_write(NAME))            # any other write of the same file
    assert store._cold_unconfirmed[NAME] == {stuck}
    assert store.upsert_keyed(NAME, "watch:b", **later)[0] == "created"
    assert [row["upsert_key"] for row in _cold_rows(store)] == ["watch:a"]
    assert store._cold_unconfirmed[NAME] == set()


def test_another_card_moving_out_does_not_confirm_the_one_that_is_stuck(store, monkeypatch):
    """A is in cold and still active; B then moves out and its write lands. A's move is still open."""
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 2)
    done = dict(kind="video", source="watch_together", status="completed")
    store.upsert_keyed(NAME, "watch:a", title="A", now=NOW, **done)
    store.upsert_keyed(NAME, "watch:b", title="B", now=NOW + timedelta(minutes=1), **done)
    real_write = experiences.atomic_write_json
    active = os.path.normpath(store.path(NAME))

    def fail_active_once(target, *args, **kwargs):
        if os.path.normpath(str(target)) == active:
            monkeypatch.setattr(experiences, "atomic_write_json", real_write)
            raise OSError("disk hiccup")
        return real_write(target, *args, **kwargs)

    monkeypatch.setattr(experiences, "atomic_write_json", fail_active_once)
    with pytest.raises(OSError):
        store.upsert_keyed(NAME, "watch:c", title="C", now=NOW + timedelta(minutes=2), **done)   # A to cold, rewrite lost
    store.upsert_keyed(NAME, "watch:a", title="A", progress="again", now=NOW + timedelta(minutes=3), **done)
    store.upsert_keyed(NAME, "watch:c", title="C", now=NOW + timedelta(minutes=4), **done)       # B moves out, lands
    assert sorted(card["upsert_key"] for card in _cards(store)) == ["watch:a", "watch:c"]
    assert len(store._cold_unconfirmed[NAME]) == 1                                                # A's, still
    store.upsert_keyed(NAME, "watch:d", title="D", now=NOW + timedelta(minutes=5), **done)       # now A moves again
    cold = sorted(row["upsert_key"] for row in _cold_rows(store))
    assert cold == ["watch:a", "watch:b"]
    [row] = [row for row in _cold_rows(store) if row["upsert_key"] == "watch:a"]
    assert row["progress"] == "again"                                                             # the latest version


def test_a_move_after_a_restart_does_not_duplicate_what_a_crash_left_in_cold(store, monkeypatch, tmp_path):
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 1)
    store.upsert_keyed(NAME, "watch:a", kind="video", source="watch_together", title="A", status="completed", now=NOW)
    [card] = _cards(store)
    # A previous process wrote the cold copy and died before rewriting the active file.
    experiences.append_to_shard_sync(store.cold_dir(NAME), [{**card, "archived_at": NOW.isoformat()}], now=NOW)
    restarted = ExperienceStore(SimpleNamespace(memory_dir=str(tmp_path)))
    restarted.upsert_keyed(NAME, "watch:b", kind="video", source="watch_together", title="B", status="completed",
                           now=NOW + timedelta(hours=1))
    assert [row["id"] for row in _cold_rows(restarted)] == [card["id"]]


def test_an_unreadable_cold_shard_does_not_stop_a_card_from_being_written(store, monkeypatch):
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 1)
    store.upsert_keyed(NAME, "watch:a", kind="video", source="watch_together", title="A", now=NOW)
    Path(store.cold_dir(NAME)).mkdir()
    (Path(store.cold_dir(NAME)) / "2026-11-01_deadbeef.json").write_text("{not json", encoding="utf-8")
    assert store.upsert_keyed(NAME, "watch:b", kind="video", source="watch_together", title="B",
                              now=NOW + timedelta(hours=1))[0] == "created"
    assert [card["upsert_key"] for card in _cards(store)] == ["watch:b"]


def test_an_erase_that_cannot_read_a_cold_shard_fails_without_erasing(store, monkeypatch):
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 1)
    store.upsert_keyed(NAME, "watch:a", kind="video", source="watch_together", title="A", now=NOW)
    store.upsert_keyed(NAME, "watch:b", kind="video", source="watch_together", title="B", now=NOW + timedelta(hours=1))
    [shard] = Path(store.cold_dir(NAME)).glob("*.json")
    shard.write_text("{not json", encoding="utf-8")
    with pytest.raises(ExperienceStoreUnreadable):
        store.remove(NAME, keys=["watch:b"])
    assert [card["upsert_key"] for card in _cards(store)] == ["watch:b"]


def test_a_write_that_takes_a_later_one_back_erases_the_cold_copy_of_its_key(store, monkeypatch):
    """The card went cold holding the episode that was then declined; going back to the earlier one must not leave it."""
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 1)
    theater = dict(kind="theater", source="theater", title="Rain")
    other = dict(kind="video", source="watch_together", title="B")
    store.upsert_keyed(NAME, "theater:s:1", summary="the declined ending", now=NOW, **theater)
    store.upsert_keyed(NAME, "watch:b", now=NOW + timedelta(hours=1), **other)
    assert [row["upsert_key"] for row in _cold_rows(store)] == ["theater:s:1"]

    # An ordinary write of the key writes a new active card and leaves cold storage alone.
    store.upsert_keyed(NAME, "theater:s:1", summary="the declined ending", now=NOW + timedelta(hours=2), **theater)
    assert sorted(row["upsert_key"] for row in _cold_rows(store)) == ["theater:s:1", "watch:b"]

    store.upsert_keyed(NAME, "theater:s:1", summary="the earlier episode", replace_window=True,
                       now=NOW + timedelta(hours=3), **theater)
    assert [row["upsert_key"] for row in _cold_rows(store)] == ["watch:b"]
    [card] = _cards(store)
    assert card["upsert_key"] == "theater:s:1" and card["summary"] == "the earlier episode"


def test_a_write_that_takes_a_later_one_back_fails_when_cold_storage_cannot_be_searched(store, monkeypatch):
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 1)
    theater = dict(kind="theater", source="theater", title="Rain")
    store.upsert_keyed(NAME, "theater:s:1", summary="the declined ending", now=NOW, **theater)
    store.upsert_keyed(NAME, "watch:b", kind="video", source="watch_together", title="B", now=NOW + timedelta(hours=1))
    [shard] = Path(store.cold_dir(NAME)).glob("*.json")
    shard.write_text("{not json", encoding="utf-8")
    with pytest.raises(ExperienceStoreUnreadable):
        store.upsert_keyed(NAME, "theater:s:1", summary="the earlier episode", replace_window=True,
                           now=NOW + timedelta(hours=2), **theater)
    assert [card["upsert_key"] for card in _cards(store)] == ["watch:b"]


# ── the file ───────────────────────────────────────────────────────────


def test_a_missing_file_is_no_cards_and_an_unreadable_one_says_so(store):
    assert _cards(store) == [] and store.active_catalog(NAME) == []
    Path(store.path(NAME)).write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ExperienceStoreUnreadable):
        _cards(store)
    assert store.active_catalog(NAME) == []


@pytest.mark.parametrize("content", ["{broken", "[1, 2, 3]"])
def test_an_erase_deletes_an_active_file_it_cannot_search(store, content):
    """It cannot be searched for the cards being erased, so all of it goes; a forget does not wait for a write."""
    subject = "group_chat:neko_visit:pair-1"
    Path(store.path(NAME)).write_text(content, encoding="utf-8")
    removed = store.remove(NAME, keys=["visit:v1"])
    assert removed == 0
    assert not Path(store.path(NAME)).exists()
    assert not (Path(store.character_dir(NAME)) / EXPERIENCE_CORRUPT_FILENAME).exists()

    Path(store.path(NAME)).write_text(content, encoding="utf-8")
    removed = store.remove(NAME, forget_keys=[subject])
    assert removed == 0
    # The forget is on record in a fresh card file: a write that was on its way is refused.
    assert _cards(store) == []
    late = dict(kind="visit", source="visit", title="A visit", summary="diary", forget_keys=[subject], now=NOW)
    outcome = store.upsert_keyed(NAME, "visit:v1", **late)
    assert outcome == ("fenced", "")
    assert not (Path(store.character_dir(NAME)) / EXPERIENCE_CORRUPT_FILENAME).exists()


def test_an_erase_leaves_a_file_it_cannot_read_right_now(store, monkeypatch):
    """A file that is only busy was not looked at: the erase fails and nothing is deleted."""
    from memory import experiences

    _watch(store)

    def busy(_path):
        raise PermissionError("in use")

    with monkeypatch.context() as patched:
        patched.setattr(experiences, "read_json_tolerating_replace", busy)
        with pytest.raises(ExperienceStoreUnreadable):
            store.remove(NAME, keys=["watch:job-1"])
        with pytest.raises(ExperienceStoreUnreadable):
            store.remove(NAME, forget_keys=["group_chat:neko_visit:pair-1"])
    assert [card["title"] for card in _cards(store)] == ["Dune"]


def test_an_erase_deletes_the_file_a_writer_set_aside(store):
    """That file cannot be searched for the cards being erased, and nothing reads it again."""
    Path(store.path(NAME)).write_text('{"experiences": [{"upsert_key": "visit:v1", "title": "A vis', encoding="utf-8")
    _watch(store)                                              # a writer sets the broken file aside
    aside = Path(store.character_dir(NAME)) / EXPERIENCE_CORRUPT_FILENAME
    assert aside.exists()
    removed = store.remove(NAME, keys=["visit:v1"])
    assert removed == 0
    assert not aside.exists()
    assert [card["title"] for card in _cards(store)] == ["Dune"]


def test_an_erase_for_a_character_without_a_directory_creates_nothing(tmp_path):
    store = ExperienceStore(SimpleNamespace(memory_dir=str(tmp_path)))
    removed = store.remove(NAME, forget_keys=["group_chat:neko_visit:pair-1"])
    assert removed == 0
    assert not (tmp_path / NAME).exists()


def test_a_compression_write_does_not_bring_a_deleted_character_back(tmp_path):
    store = ExperienceStore(SimpleNamespace(memory_dir=str(tmp_path)))
    with pytest.raises(FileNotFoundError):
        store.apply_compression(NAME, [_op(title="Dune")], fingerprint="a", event_window=WINDOW, now=NOW)
    assert not (tmp_path / NAME).exists()
    # A channel write is the first thing kept for a new character and may create it.
    assert _watch(store)[0] == "created"


def test_a_writer_moves_an_unusable_file_aside_and_starts_over(store):
    Path(store.path(NAME)).write_text("{broken", encoding="utf-8")
    assert _watch(store)[0] == "created"
    assert [card["title"] for card in _cards(store)] == ["Dune"]
    aside = Path(store.character_dir(NAME)) / EXPERIENCE_CORRUPT_FILENAME
    assert aside.read_text(encoding="utf-8") == "{broken"


def test_unknown_top_level_keys_survive_a_rewrite(store):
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


def test_maintenance_mode_leaves_an_unusable_file_where_it_is(store, monkeypatch):
    """Setting the file aside is a write too: refused before anything is moved."""
    from utils.cloudsave_runtime import MaintenanceModeError

    Path(store.path(NAME)).write_text("{broken", encoding="utf-8")

    def refuse(*_args, **kwargs):
        raise MaintenanceModeError("maintenance", operation=kwargs.get("operation", ""), target=kwargs.get("target", ""))

    monkeypatch.setattr(experiences, "assert_cloudsave_writable", refuse)
    with pytest.raises(MaintenanceModeError):
        _watch(store)
    assert Path(store.path(NAME)).read_text(encoding="utf-8") == "{broken"
    assert not (Path(store.character_dir(NAME)) / EXPERIENCE_CORRUPT_FILENAME).exists()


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
