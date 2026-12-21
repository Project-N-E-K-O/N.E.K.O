# -*- coding: utf-8 -*-
"""recall_memory with a time window lists a small window whole, oldest first.

Owner decision 2026-12-06: asked "what did I do the evening before last", the
query has no words to rank the day by, so a window of at most
``HYBRID_RECALL_WINDOW_LIST_MAX`` entries comes back whole instead of the top
few. Larger windows, no window, and every /query_memory caller other than the
main chat's recall_memory keep the ranked results.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import memory.hybrid_recall as hr
from config import (
    HYBRID_RECALL_WINDOW_LIST_MAX,
    RECALL_RENDER_TOTAL_MAX_TOKENS,
    RECALL_RENDER_WINDOW_LIST_MAX_TOKENS,
)
from config.prompts.prompts_memory import RECALL_MEMORY_TOOL_FOUND_HEADER
from config.prompts.prompts_turn_context import RECALL_MEMORY_WINDOW_LIST_HEADER
from main_logic.core.tool_calling import ToolCallingMixin
from memory.recall_render import render_recall_block
from utils.tokenize import count_tokens

ALL_LANGS = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
DAY = datetime(2026, 5, 2)
WINDOW = (DAY, DAY + timedelta(days=1))


def _day_facts(n: int, *, day: datetime = DAY, prefix: str = "d") -> list[dict]:
    """``n`` facts on ``day``, 15 minutes apart from 08:00, in shuffled order."""
    facts = [
        {
            "id": f"{prefix}{i:02d}",
            "text": f"小事第{i}件：上午{i}号便利店买了{i}瓶水",
            "score": 1.0,
            "entity": "master",
            "event_start_at": (day + timedelta(hours=8, minutes=15 * i)).isoformat(),
        }
        for i in range(n)
    ]
    random.Random(n).shuffle(facts)
    return facts


def _out_of_window() -> list[dict]:
    return [
        {"id": "before", "text": "前一天晚上吃了火锅", "score": 1.0,
         "event_start_at": (DAY - timedelta(hours=3)).isoformat()},
        {"id": "after", "text": "后一天早上去跑步", "score": 1.0,
         "event_start_at": (DAY + timedelta(days=1, hours=7)).isoformat()},
    ]


def _stores(tmp_path, facts, reflections=()):
    archive = tmp_path / "facts_archive.json"
    archive.write_text("[]", encoding="utf-8")
    fact_store = MagicMock()
    fact_store.aload_facts = AsyncMock(return_value=list(facts))
    fact_store._facts_archive_path = MagicMock(return_value=str(archive))
    reflection_engine = MagicMock()
    reflection_engine.aload_reflections = AsyncMock(return_value=list(reflections))
    return fact_store, reflection_engine


async def _hybrid(tmp_path, query, facts, *, time_window=WINDOW, list_window=True):
    fact_store, reflection_engine = _stores(tmp_path, facts)
    # No vector model in unit tests; a zero BM25 bar keeps small fixtures rankable.
    with patch("memory.hybrid_recall._cosine_rank", new=AsyncMock(return_value=[])), \
         patch("memory.hybrid_recall.HYBRID_RECALL_BM25_THRESHOLD", 0.0):
        return await hr.hybrid_recall(
            character_name="testcat",
            query=query,
            fact_store=fact_store,
            reflection_engine=reflection_engine,
            config_manager=MagicMock(),
            time_window=time_window,
            list_window=list_window,
        )


async def _by_time(tmp_path, facts, *, time_spec="2026-05-02", list_window=True):
    fact_store, reflection_engine = _stores(tmp_path, facts)
    return await hr.recall_by_time(
        character_name="testcat",
        time_spec=time_spec,
        fact_store=fact_store,
        reflection_engine=reflection_engine,
        list_window=list_window,
    )


def _chronological_ids(facts: list[dict]) -> list[str]:
    return [f["id"] for f in sorted(facts, key=lambda f: f["event_start_at"])]


# ── query + time (hybrid_recall) ─────────────────────────────────────


@pytest.mark.asyncio
async def test_small_window_comes_back_whole_and_oldest_first(tmp_path):
    day = _day_facts(20)
    res = await _hybrid(tmp_path, "我那天干啥来着", day + _out_of_window())

    assert res["window_listing"] is True
    assert [r["id"] for r in res["results"]] == _chronological_ids(day)
    assert res["candidates_total"] == 20
    assert all(r["score"] is None for r in res["results"])
    # Ranked, the same call returns at most the fused top few.
    ranked = await _hybrid(tmp_path, "我那天干啥来着", day + _out_of_window(), list_window=False)
    assert "window_listing" not in ranked
    assert len(ranked["results"]) < 20


@pytest.mark.asyncio
async def test_an_entry_spanning_days_sits_with_the_date_its_line_shows(tmp_path):
    """Lines carry the event's end date: an entry that began the evening
    before and ended late in the window is listed after the morning one."""
    spanning = {"id": "span", "text": "从前一晚一直加班到第二天深夜", "score": 1.0,
                "event_start_at": (DAY - timedelta(hours=4)).isoformat(),
                "event_end_at": (DAY + timedelta(hours=22)).isoformat()}
    morning = {"id": "morning", "text": "早上九点去上班", "score": 1.0,
               "event_start_at": (DAY + timedelta(hours=9)).isoformat()}
    res = await _hybrid(tmp_path, "那天干啥了", [spanning, morning])
    assert res["window_listing"] is True
    assert [r["id"] for r in res["results"]] == ["morning", "span"]


@pytest.mark.asyncio
async def test_window_at_the_limit_is_listed_and_one_more_ranks_as_before(tmp_path):
    at_limit = _day_facts(HYBRID_RECALL_WINDOW_LIST_MAX)
    res = await _hybrid(tmp_path, "我那天干啥来着", at_limit)
    assert res["window_listing"] is True
    assert len(res["results"]) == HYBRID_RECALL_WINDOW_LIST_MAX

    over = _day_facts(HYBRID_RECALL_WINDOW_LIST_MAX + 1)
    listed = await _hybrid(tmp_path, "便利店 买水", over)
    ranked = await _hybrid(tmp_path, "便利店 买水", over, list_window=False)
    assert "window_listing" not in listed
    assert listed["results"] == ranked["results"]


@pytest.mark.asyncio
async def test_without_a_time_window_the_flag_changes_nothing(tmp_path):
    facts = _day_facts(10) + _out_of_window()
    listed = await _hybrid(tmp_path, "便利店 买水", facts, time_window=None)
    ranked = await _hybrid(tmp_path, "便利店 买水", facts, time_window=None, list_window=False)
    assert "window_listing" not in listed
    assert listed["results"] == ranked["results"]


@pytest.mark.asyncio
async def test_keyword_match_in_a_small_window_stays_in_its_time_slot(tmp_path):
    """A query that names something in the window still gets the whole window
    in time order: the matching entry is there, in its own time slot, not
    moved to the top. Ranked (other callers, or a window over the limit), the
    match comes first."""
    day = _day_facts(19)
    swim = {"id": "swim", "text": "晚上说想报小区旁边的游泳课", "score": 1.0, "entity": "master",
            "event_start_at": (DAY + timedelta(hours=21)).isoformat()}
    facts = day + [swim]

    res = await _hybrid(tmp_path, "游泳课", facts)
    ids = [r["id"] for r in res["results"]]
    assert res["window_listing"] is True
    assert ids == _chronological_ids(facts)
    assert ids[-1] == "swim"

    ranked = await _hybrid(tmp_path, "游泳课", facts, list_window=False)
    assert ranked["results"][0]["id"] == "swim"


@pytest.mark.asyncio
async def test_window_over_the_token_budget_ranks_as_before(tmp_path):
    """Ten entries at the 400-token entry cap cannot surely fit: the window is
    ranked, never cut down to its first half."""
    long_text = "这一天发生了很多很多事情，" * 120
    facts = [
        {"id": f"L{i}", "text": f"{i} {long_text}", "score": 1.0,
         "event_start_at": (DAY + timedelta(hours=8 + i)).isoformat()}
        for i in range(10)
    ]
    listed = await _hybrid(tmp_path, "这一天", facts)
    ranked = await _hybrid(tmp_path, "这一天", facts, list_window=False)
    assert "window_listing" not in listed
    assert listed["results"] == ranked["results"]


# ── time only (recall_by_time) ───────────────────────────────────────


@pytest.mark.asyncio
async def test_time_only_small_window_comes_back_whole_and_oldest_first(tmp_path):
    day = _day_facts(20)
    res = await _by_time(tmp_path, day + _out_of_window())
    assert res["window_listing"] is True
    assert [r["id"] for r in res["results"]] == _chronological_ids(day)
    assert res["in_window_count"] == 20
    assert res["fallback_nearest"] is False

    nearest = await _by_time(tmp_path, day + _out_of_window(), list_window=False)
    assert "window_listing" not in nearest
    assert len(nearest["results"]) == hr.HYBRID_RECALL_TIME_BUDGET


@pytest.mark.asyncio
async def test_time_only_large_or_empty_window_keeps_the_nearest_path(tmp_path):
    over = _day_facts(HYBRID_RECALL_WINDOW_LIST_MAX + 1) + _out_of_window()
    listed = await _by_time(tmp_path, over)
    nearest = await _by_time(tmp_path, over, list_window=False)
    assert "window_listing" not in listed
    assert listed["results"] == nearest["results"]

    empty = await _by_time(tmp_path, _out_of_window())
    assert "window_listing" not in empty
    assert empty["fallback_nearest"] is True


# ── rendering on the main side ───────────────────────────────────────


def _rows(n: int, text_tokens_hint: int) -> list[dict]:
    body = "今天记下的一件事情" * text_tokens_hint
    return [
        {"id": f"r{i}", "text": f"{i} {body}", "tier": "fact", "entity": "master",
         "event_start_at": (DAY + timedelta(minutes=i)).isoformat()}
        for i in range(n)
    ]


def test_listing_gets_its_own_header_and_budget():
    rows = _rows(HYBRID_RECALL_WINDOW_LIST_MAX, 12)
    text, kept = ToolCallingMixin._render_recall_block_with_ids(rows, "zh", window_listing=True)
    lines = text.split("\n")
    assert lines[0] == RECALL_MEMORY_WINDOW_LIST_HEADER["zh"].format(n=len(rows))
    assert kept == [r["id"] for r in rows]
    assert RECALL_RENDER_TOTAL_MAX_TOKENS < count_tokens(text) <= RECALL_RENDER_WINDOW_LIST_MAX_TOKENS

    # The same rows as an ordinary result keep the ordinary budget.
    _text, ranked_kept = ToolCallingMixin._render_recall_block_with_ids(rows, "zh")
    assert len(ranked_kept) < len(rows)


@pytest.fixture(params=["tiktoken", "byte_fallback"])
def token_counting(request, monkeypatch):
    """Run with the real tokenizer and with utils.tokenize's byte-count
    fallback (tiktoken or its data missing), where labels and dates cost more."""
    if request.param == "byte_fallback":
        monkeypatch.setattr("utils.tokenize._get_encoder", lambda *_args, **_kwargs: None)
    return request.param


@pytest.mark.parametrize("lang", ALL_LANGS)
def test_a_window_the_server_lists_is_rendered_without_dropping_a_line(lang, token_counting):
    """Find the longest entries the server still lists, then render them as
    the main side does, in each locale: no line may be dropped."""
    best = None
    for hint in range(1, 60):
        listing = hr._window_listing(_rows(HYBRID_RECALL_WINDOW_LIST_MAX, hint))
        if listing is None:
            break
        best = listing
    assert best is not None
    block = render_recall_block(
        best, lang,
        header_template=RECALL_MEMORY_WINDOW_LIST_HEADER[lang],
        total_max_tokens=RECALL_RENDER_WINDOW_LIST_MAX_TOKENS,
    )
    assert block.dropped == 0
    assert block.kept == HYBRID_RECALL_WINDOW_LIST_MAX


def test_byte_count_fallback_never_lists_a_window_it_cannot_render_whole(monkeypatch):
    """Review case: with the byte-count fallback, 20 ASCII entries of 145
    characters passed a fixed per-line estimate, yet the Chinese render dropped
    the last one under the 4000-token budget."""
    monkeypatch.setattr("utils.tokenize._get_encoder", lambda *_args, **_kwargs: None)
    rows = [
        {"id": f"a{i}", "text": f"{i:02d} " + "x" * 142, "tier": "fact", "entity": "master",
         "event_start_at": "2026-05-02"}
        for i in range(20)
    ]
    listing = hr._window_listing(rows)
    if listing is not None:
        for lang in ALL_LANGS:
            block = render_recall_block(
                listing, lang,
                header_template=RECALL_MEMORY_WINDOW_LIST_HEADER[lang],
                total_max_tokens=RECALL_RENDER_WINDOW_LIST_MAX_TOKENS,
            )
            assert block.dropped == 0, lang


def test_a_listing_that_loses_a_line_on_the_main_side_drops_the_all_claim(monkeypatch):
    """Should a listing still not fit when the main side renders it, the
    block falls back to the ordinary overview instead of "all N"."""
    monkeypatch.setattr("config.RECALL_RENDER_WINDOW_LIST_MAX_TOKENS", 300)
    rows = _rows(HYBRID_RECALL_WINDOW_LIST_MAX, 12)
    text, kept = ToolCallingMixin._render_recall_block_with_ids(rows, "zh", window_listing=True)
    assert 0 < len(kept) < len(rows)
    assert text.splitlines()[0] == RECALL_MEMORY_TOOL_FOUND_HEADER["zh"].format(n=len(kept))


def test_window_list_header_covers_every_locale():
    assert set(RECALL_MEMORY_WINDOW_LIST_HEADER) == set(ALL_LANGS)
    for lang in ALL_LANGS:
        assert "{n}" in RECALL_MEMORY_WINDOW_LIST_HEADER[lang]


# ── who asks for it ──────────────────────────────────────────────────


class _Harness(ToolCallingMixin):
    def __init__(self):
        self.user_language = "zh"
        self.lanlan_name = "小天"
        self.input_mode = "text"
        self.session = None
        self.memory_server_port = 12345


@pytest.mark.asyncio
async def test_recall_memory_asks_for_a_listing_only_with_a_time_window():
    posted = []
    payload = {"results": _rows(3, 1), "window_listing": True, "elapsed_ms": 1.0}

    async def fake_post(url, json=None, timeout=None):
        posted.append(json)
        return SimpleNamespace(is_success=True, status_code=200, text="", json=lambda: payload)

    harness = _Harness()
    client = SimpleNamespace(post=fake_post)
    with patch("utils.internal_http_client.get_internal_http_client", return_value=client):
        rendered = await harness._handle_recall_memory_call({"query": "那天干啥了", "time": "2026-05-02"})
        await harness._handle_recall_memory_call({"query": "那天干啥了"})

    assert posted[0]["list_window"] is True
    assert "list_window" not in posted[1]
    assert rendered.split("\n")[0] == RECALL_MEMORY_WINDOW_LIST_HEADER["zh"].format(n=3)


@pytest.mark.asyncio
async def test_query_memory_route_passes_the_flag_and_defaults_it_off():
    from app.memory_server import routes as memory_routes
    from app.memory_server.routes import QueryMemoryRequest

    seen = []

    async def fake_hybrid(**kwargs):
        seen.append(("hybrid", kwargs["list_window"]))
        return {"results": []}

    async def fake_by_time(**kwargs):
        seen.append(("by_time", kwargs["list_window"]))
        return {"results": []}

    with patch.object(memory_routes.runtime, "fact_store", MagicMock()), \
         patch.object(memory_routes.runtime, "reflection_engine", MagicMock()), \
         patch("memory.hybrid_recall.hybrid_recall", fake_hybrid), \
         patch("memory.hybrid_recall.recall_by_time", fake_by_time):
        await memory_routes.query_memory("Neko", QueryMemoryRequest(query="q", time="2026-05-02", list_window=True))
        await memory_routes.query_memory("Neko", QueryMemoryRequest(query="", time="2026-05-02", list_window=True))
        await memory_routes.query_memory("Neko", QueryMemoryRequest(query="q", time="2026-05-02"))

    assert seen == [("hybrid", True), ("by_time", True), ("hybrid", False)]
