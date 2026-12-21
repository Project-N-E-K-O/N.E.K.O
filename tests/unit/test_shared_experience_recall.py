# -*- coding: utf-8 -*-
"""Shared-experience cards in recall: the active tool, recall by time, and the passive turn context."""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import memory.embeddings as emb
import memory.turn_context as mtc
from config.prompts.prompts_memory import (
    RECALL_ENTRY_ENTITY_LABEL,
    RECALL_ENTRY_TIER_LABEL,
    render_recall_entry_tag,
)
from memory import experiences
from memory.experiences import KINDS, ExperienceStore
from memory.hybrid_recall import (
    _drop_muted_experiences,
    _invalidate_pool_cache,
    hybrid_recall,
    recall_by_time,
)

pytestmark = pytest.mark.unit

NAME = "小天"
LANGS = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(experiences, "assert_cloudsave_writable", lambda *a, **kw: None)
    _invalidate_pool_cache()
    mtc._probes.vectors.clear()
    mtc._backgrounds.clear()
    yield
    _invalidate_pool_cache()


@pytest.fixture
def store(tmp_path) -> ExperienceStore:
    return ExperienceStore(SimpleNamespace(memory_dir=str(tmp_path)))


def _card(store, key, title, summary, *, when: datetime, kind="video", status="completed"):
    stamp = when.isoformat()
    return store.upsert_keyed(
        NAME, key, kind=kind, source="watch_together", title=title, summary=summary, status=status,
        event_start_at=stamp, event_end_at=stamp, now=when,
    )[1]


def _fact(fid, text, *, created_at=None):
    entry = {"id": fid, "text": text, "entity": "master", "score": 1.0}
    if created_at is not None:
        entry["created_at"] = created_at
    return entry


def _stores(tmp_path, facts=()):
    archive = tmp_path / "facts_archive.json"
    archive.write_text("[]", encoding="utf-8")
    fact_store = MagicMock()
    fact_store.aload_facts = AsyncMock(return_value=list(facts))
    fact_store._facts_archive_path = MagicMock(return_value=str(archive))
    reflection_engine = MagicMock()
    reflection_engine.aload_reflections = AsyncMock(return_value=[])
    persona_manager = MagicMock()
    persona_manager.arecall_residency = AsyncMock(return_value=([], set()))
    return fact_store, reflection_engine, persona_manager


def _no_vectors():
    service = MagicMock()
    service.is_available = MagicMock(return_value=False)
    service.is_disabled = MagicMock(return_value=True)
    service.disable_reason = MagicMock(return_value="test")
    service.model_id = MagicMock(return_value=None)
    return service


def _patched(muted=()):
    directives = MagicMock()
    directives.get_active_terms = MagicMock(return_value=list(muted))
    return (
        patch.object(emb, "get_embedding_service", MagicMock(return_value=_no_vectors())),
        patch("memory.stop_names.collect_stop_names", return_value=[]),
        patch("memory.user_directives.get_user_directives_manager", MagicMock(return_value=directives)),
    )


async def _passive(tmp_path, text, store, *, facts=(), session_started_at=None, muted=()):
    fact_store, reflection_engine, persona_manager = _stores(tmp_path, facts)
    first, second, third = _patched(muted)
    with first, second, third:
        return await mtc.amemory_turn_context(
            character_name=NAME, text=text, fact_store=fact_store, reflection_engine=reflection_engine,
            persona_manager=persona_manager, config_manager=MagicMock(), budget_ms=1000, language="zh",
            session_started_at=session_started_at, experience_store=store,
        )


async def _active(tmp_path, query, store, *, facts=(), muted=(), **kwargs):
    fact_store, reflection_engine, _persona = _stores(tmp_path, facts)
    first, second, third = _patched(muted)
    with first, second, third:
        return await hybrid_recall(
            character_name=NAME, query=query, fact_store=fact_store, reflection_engine=reflection_engine,
            config_manager=MagicMock(), experience_store=store, **kwargs,
        )


# ── labels ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("lang", LANGS)
def test_a_card_is_labelled_as_a_shared_experience_in_every_language(lang):
    assert set(RECALL_ENTRY_TIER_LABEL["experience"]) == set(LANGS)
    for kind in KINDS:
        assert set(RECALL_ENTRY_ENTITY_LABEL[f"experience_{kind}"]) == set(LANGS)
        tag = render_recall_entry_tag("experience", f"experience_{kind}", lang)
        assert "experience_" not in tag and tag != render_recall_entry_tag("fact", "master", lang)
        assert tag.startswith("[" + RECALL_ENTRY_TIER_LABEL["experience"][lang] + "/")


# ── the recall tool ────────────────────────────────────────────────────


async def test_the_tool_finds_a_card_by_keywords(tmp_path, store):
    card_id = _card(store, "watch:1", "沙丘", "两人一起看完了沙丘第二部", when=datetime(2026, 11, 20, 21, 0))
    result = await _active(tmp_path, "沙丘第二部", store, facts=[_fact("f1", "用户今天加班到很晚")])
    [hit] = [row for row in result["results"] if row["tier"] == "experience"]
    assert hit["id"] == card_id and hit["entity"] == "experience_video"
    assert hit["event_end_at"] == "2026-11-20T21:00:00" and "沙丘" in hit["text"]


async def test_a_new_card_is_seen_on_the_next_call(tmp_path, store):
    _card(store, "watch:1", "沙丘", "两人一起看完了沙丘第二部", when=datetime(2026, 11, 20, 21, 0))
    assert (await _active(tmp_path, "降临 外星语言", store))["results"] == []
    _card(store, "watch:2", "降临", "两人一起看了降临，聊了外星语言", when=datetime(2026, 11, 21, 21, 0))
    result = await _active(tmp_path, "降临 外星语言", store)
    assert [row["tier"] for row in result["results"]] == ["experience"]


async def test_a_group_caller_never_sees_private_cards(tmp_path, store):
    from memory.scopes import MemorySubject

    _card(store, "watch:1", "沙丘", "两人一起看完了沙丘第二部", when=datetime(2026, 11, 20, 21, 0))
    result = await _active(tmp_path, "沙丘第二部", store, subjects=[MemorySubject.group_chat("qq", "123")])
    assert result["results"] == []


async def test_a_time_window_keeps_only_the_cards_inside_it(tmp_path, store):
    _card(store, "watch:1", "沙丘", "两人一起看完了沙丘第二部", when=datetime(2026, 11, 20, 21, 0))
    inside = (datetime(2026, 11, 20), datetime(2026, 11, 21))
    outside = (datetime(2026, 10, 1), datetime(2026, 10, 2))
    assert [r["tier"] for r in (await _active(tmp_path, "沙丘", store, time_window=inside))["results"]] == ["experience"]
    assert (await _active(tmp_path, "沙丘", store, time_window=outside))["results"] == []


async def test_recall_by_time_returns_what_was_done_then(tmp_path, store):
    card_id = _card(store, "watch:1", "沙丘", "两人一起看完了沙丘第二部", when=datetime(2026, 11, 20, 21, 0))
    fact_store, reflection_engine, _persona = _stores(tmp_path, [
        _fact("f1", "用户去年夏天搬了家", created_at="2025-07-01T10:00:00"),
    ])
    first, second, third = _patched()
    with first, second, third:
        result = await recall_by_time(
            character_name=NAME, time_spec="2026-11-20", fact_store=fact_store,
            reflection_engine=reflection_engine, experience_store=store,
        )
    assert result["results"][0]["id"] == card_id and result["results"][0]["tier"] == "experience"


async def test_without_a_store_recall_is_as_before(tmp_path, store):
    _card(store, "watch:1", "沙丘", "两人一起看完了沙丘第二部", when=datetime(2026, 11, 20, 21, 0))
    assert (await _active(tmp_path, "沙丘第二部", None))["results"] == []


async def test_cold_cards_are_not_recalled(tmp_path, store, monkeypatch):
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 1)
    _card(store, "watch:1", "沙丘", "两人一起看完了沙丘第二部", when=datetime(2026, 11, 20, 21, 0))
    _card(store, "watch:2", "降临", "两人一起看了降临", when=datetime(2026, 11, 21, 21, 0))
    assert (await _active(tmp_path, "沙丘第二部", store))["results"] == []
    assert len((await _active(tmp_path, "降临", store))["results"]) == 1


# ── "don't bring that up again" ────────────────────────────────────────


def test_a_muted_topic_matches_title_or_text_whatever_the_case():
    rows = [
        {"id": "a", "title": "Dune", "text": "Dune (part two): watched it."},
        {"id": "b", "title": "A visit", "text": "A visit: talked about the DUNE soundtrack."},
        {"id": "c", "title": "Arrival", "text": "Arrival: watched it."},
    ]
    assert [row["id"] for row in _drop_muted_experiences(rows, ["dune"])] == ["c"]
    assert _drop_muted_experiences(rows, []) is rows


def test_a_muted_topic_is_not_spelled_across_title_and_text():
    """The title's last characters and the text's first ones are not one word."""
    rows = [{"id": "a", "title": "上周月考", "text": "研究社的活动很热闹"}]
    assert [row["id"] for row in _drop_muted_experiences(rows, ["考研"])] == ["a"]


async def test_a_topic_the_user_banned_takes_its_card_out_until_the_ban_ends(tmp_path, store):
    _card(store, "watch:1", "沙丘", "两人一起看完了沙丘第二部", when=datetime(2026, 11, 20, 21, 0))
    assert (await _active(tmp_path, "沙丘第二部", store, muted=["沙丘"]))["results"] == []
    assert (await _passive(tmp_path, "沙丘第二部什么时候上映的", store, muted=["沙丘"]))["result"] == "miss"
    # The ban is read on every call, so the card is back as soon as it has expired.
    assert len((await _active(tmp_path, "沙丘第二部", store))["results"]) == 1


# ── the passive turn context ───────────────────────────────────────────


async def test_a_card_is_shown_unasked_when_the_message_names_it(tmp_path, store):
    card_id = _card(store, "watch:1", "沙丘", "两人一起看完了沙丘第二部", when=datetime(2026, 11, 20, 21, 0))
    result = await _passive(tmp_path, "沙丘第二部什么时候上映的", store, facts=[_fact("f1", "用户今天加班到很晚")])
    assert result["result"] == "matched" and result["memory_ids"] == [card_id]
    assert "共同经历" in result["context"] and "剧或视频" in result["context"]


async def test_a_card_updated_during_this_session_stays_out(tmp_path, store):
    started = datetime.now() - timedelta(minutes=10)
    _card(store, "watch:1", "沙丘", "两人一起看完了沙丘第二部", when=datetime.now())
    assert (await _passive(tmp_path, "沙丘第二部什么时候上映的", store, session_started_at=started))["result"] == "miss"
    _invalidate_pool_cache()
    assert (await _passive(tmp_path, "沙丘第二部什么时候上映的", store,
                           session_started_at=datetime.now() + timedelta(hours=1)))["result"] == "matched"


DATED = {"offset": 0, "unit": "day"}       # what extraction leaves on a "lately" fact (event_when)


def _doc(doc_id, tier, text, title=None, when=None):
    return {"id": doc_id, "_tier": tier, "text": text, "title": title, "event_when_raw": when}


def test_cards_share_the_two_slots_and_take_at_most_one():
    first, second = _doc("c1", "experience", "沙丘：看完了", "沙丘"), _doc("c2", "experience", "降临：看完了", "降临")
    fact, other = _doc("f1", "fact", "用户今天加班到很晚"), _doc("f2", "fact", "用户喜欢喝茶")
    assert [d["id"] for d in mtc._pick([first, second, fact])] == ["c1", "f1"]
    assert [d["id"] for d in mtc._pick([fact, other, first])] == ["f1", "f2"]
    assert [d["id"] for d in mtc._pick([first, second])] == ["c1"]
    assert mtc._pick([]) == []


def test_a_fact_that_only_names_the_shown_work_gives_way_to_the_card():
    card = _doc("c1", "experience", "《沙丘》（第二部）：两人一起看完了", "《沙丘》")
    status = _doc("f1", "fact", "用户最近在追《沙丘》", when=DATED)
    other = _doc("f2", "fact", "用户喜欢喝茶")
    reflection = _doc("r1", "reflection", "用户聊到《沙丘》时很兴奋")
    # The one-line status says nothing the card does not: its slot goes to the next memory.
    assert [d["id"] for d in mtc._pick([status, card, other])] == ["c1", "f2"]
    assert [d["id"] for d in mtc._pick([card, status])] == ["c1"]
    # Only facts give way, and only to a card that is actually shown.
    assert [d["id"] for d in mtc._pick([reflection, card])] == ["r1", "c1"]
    assert [d["id"] for d in mtc._pick([status, other, card])] == ["f1", "f2"]


def test_an_archived_status_fact_gives_way_to_the_card_too():
    """Archived facts reach recall as a projection; the date marker the rule reads has to survive it."""
    from memory.hybrid_recall import _project_archive_row

    stored = {"id": "a1", "text": "用户最近在追《沙丘》", "event_when_raw": DATED, "hash": "0" * 32, "importance": 3}
    archived = {**_project_archive_row(stored), "_tier": "fact_archive"}
    assert archived["event_when_raw"] == DATED and "hash" not in archived
    card = _doc("c1", "experience", "《沙丘》（第二部）：两人一起看完了", "《沙丘》")
    other = _doc("f2", "fact", "用户喜欢喝茶")
    assert [d["id"] for d in mtc._pick([archived, card, other])] == ["c1", "f2"]
    # An archived fact without the marker is about the person and stays.
    undated = {**_project_archive_row({"id": "a2", "text": "用户最喜欢的电影是《沙丘》"}), "_tier": "fact_archive"}
    assert [d["id"] for d in mtc._pick([undated, card])] == ["a2", "c1"]


def test_a_fact_about_the_person_stays_next_to_the_card_of_the_same_work():
    """The card says they watched it; that it is the user's favourite film is nowhere in the card."""
    card = _doc("c1", "experience", "《沙丘》：两人一起看完了", "《沙丘》")
    favourite = _doc("f1", "fact", "用户最喜欢的电影是《沙丘》")
    assert [d["id"] for d in mtc._pick([favourite, card])] == ["f1", "c1"]
    assert [d["id"] for d in mtc._pick([card, favourite])] == ["c1", "f1"]


@pytest.mark.parametrize("title,fact", [
    ("星河", "用户最近在追《星河之旅》"),                                   # another work whose name starts the same
    ("星河", "用户最近在追星河"),                                           # not marked as a title: cannot tell
    ("Her", 'The user has been following "The Other Side" lately'),
    ("Dunes", "The user has been reading about sand dunes lately"),
    ("Dune", 'The user is watching "Dune: Part Two" this week'),          # a part of a longer title
    ("Up", "The user wakes up at 6 these days"),
    ("X", "用户最近在学 X 光成像"),
])
def test_only_a_whole_title_set_apart_as_one_counts(title, fact):
    card = _doc("c1", "experience", f"{title}: together", title)
    dated = _doc("f1", "fact", fact, when=DATED)
    assert [d["id"] for d in mtc._pick([dated, card])] == ["f1", "c1"]


@pytest.mark.parametrize("title,fact", [
    ("Dune: Part Two", 'The user is watching "DUNE part two" this week'),
    ("Dune: Part Two", "The user is watching “Dune: Part Two” this week"),
    ("星河之旅", "用户最近在追《星河之旅》"),
    ("進撃の巨人", "ユーザーは最近『進撃の巨人』を見ている"),
    ("Up", 'The user watched "Up" again last night'),
])
def test_the_whole_title_in_any_of_the_usual_marks_counts(title, fact):
    card = _doc("c1", "experience", f"{title}: together", title)
    dated = _doc("f1", "fact", fact, when=DATED)
    assert [d["id"] for d in mtc._pick([dated, card])] == ["c1"]
