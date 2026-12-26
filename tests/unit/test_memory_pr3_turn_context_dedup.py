# -*- coding: utf-8 -*-
"""Tests for PR 3: passive turn-context memory dedup (MEM-16) and recall pipeline fixes.

Covers:
- Selection-layer exclusion of ``exclude_memory_ids`` in ``memory.turn_context``
  (including shared-experience cards) with invariant BM25 DF and background
  calibration cache;
- Session-scoped sliding cooldown for passive hits and session-lifetime
  exclusion for explicit ``recall_memory`` hits on ``OmniOfflineClient``
  without restricting explicit ``recall_memory`` tool queries;
- Offloading CPU-bound pool assembly and temporal ranking off the event loop;
- ``recall_by_time`` private ``persona_left_out`` inclusion and 8-locale
  out-of-window fallback notice budgeted through ``render_recall_block``;
- ``PersonaManager.arecall_residency`` refreshing elapsed cooldowns (including
  read-only maintenance fallback while preserving permanent suppression);
- ``memory.recall_render`` appending ``…`` only on actual truncation within cap.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import main_logic.omni_offline_client._turn_context as _client_tc
import main_logic.turn_context as main_tc
import memory.embeddings as emb
import memory.hybrid_recall as hr
import memory.turn_context as mtc
from config import (
    RECALL_RENDER_ENTRY_MAX_TOKENS,
    RECALL_RENDER_LINE_OVERHEAD_TOKENS,
    RECALL_RENDER_TOTAL_MAX_TOKENS,
)
from config.prompts.prompts_turn_context import RECALL_MEMORY_TIME_FALLBACK_HEADER
from config.turn_context_settings import TURN_CONTEXT_MAX_EXCLUDE_MEMORY_IDS
from main_logic.core.turn_context import TurnContextMixin
from main_logic.omni_offline_client import OmniOfflineClient, TurnContext
from main_logic.tool_calling import ToolResult
from memory.experiences import ExperienceStore
from memory.recall_render import render_recall_block
from tests.unit.test_memory_turn_context import (
    _calibrate,
    _fact,
    _no_vectors,
    _stores,
    _vectors,
)
from tests.unit.test_offline_turn_cancellation_e2e import _client, _text, _tool_calls
from utils.llm_client import HumanMessage
from utils.tokenize import count_tokens

pytestmark = pytest.mark.unit

ALL_LANGS = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


@pytest.fixture(autouse=True)
def _fresh_caches():
    hr._invalidate_pool_cache()
    mtc._probes.vectors.clear()
    mtc._backgrounds.clear()
    yield
    hr._invalidate_pool_cache()
    mtc._probes.vectors.clear()
    mtc._backgrounds.clear()


def _turn_ctx(*, memory_ids=(), text="======以下为本轮参考======\n往事\n======以上为本轮参考======"):
    return TurnContext(
        ephemeral=HumanMessage(content=text) if memory_ids else None,
        memory_ids=tuple(memory_ids),
    )


def _ok_tool_handler():
    async def handler(call):
        return ToolResult(call_id=call.call_id, name=call.name, output={"ok": True})
    return handler


# ── MEM-16: selection-layer exclusion in memory.turn_context ─────────


async def test_excluded_memory_ids_skip_facts_and_shared_experiences(tmp_path, monkeypatch):
    from memory import experiences

    monkeypatch.setattr(experiences, "assert_cloudsave_writable", lambda *a, **kw: None)
    store = ExperienceStore(SimpleNamespace(memory_dir=str(tmp_path)))
    when = datetime(2026, 11, 20, 21, 0)
    card_id = store.upsert_keyed(
        "小天",
        "watch:dune2",
        kind="video",
        source="watch_together",
        title="沙丘",
        summary="两人一起看完了沙丘第二部",
        status="completed",
        event_start_at=when.isoformat(),
        event_end_at=when.isoformat(),
        now=when,
    )[1]
    fact_store, reflection_engine, persona_manager = _stores(
        tmp_path,
        facts=[_fact("f1", "用户最爱吃海底捞")],
    )
    directives = MagicMock()
    directives.get_active_terms = MagicMock(return_value=[])

    with patch.object(emb, "get_embedding_service", MagicMock(return_value=_no_vectors())), \
         patch("memory.stop_names.collect_stop_names", return_value=[]), \
         patch("memory.user_directives.get_user_directives_manager", MagicMock(return_value=directives)):
        first = await mtc.amemory_turn_context(
            character_name="小天",
            text="沙丘第二部什么时候上映的",
            fact_store=fact_store,
            reflection_engine=reflection_engine,
            persona_manager=persona_manager,
            config_manager=MagicMock(),
            budget_ms=1000,
            language="zh",
            experience_store=store,
        )
        assert first["result"] == "matched"
        assert first["memory_ids"] == [card_id]

        second = await mtc.amemory_turn_context(
            character_name="小天",
            text="沙丘第二部什么时候上映的",
            fact_store=fact_store,
            reflection_engine=reflection_engine,
            persona_manager=persona_manager,
            config_manager=MagicMock(),
            budget_ms=1000,
            language="zh",
            experience_store=store,
            exclude_memory_ids=[card_id],
        )
        assert second["result"] == "miss"
        assert second["memory_ids"] == []

        fact_hit = await mtc.amemory_turn_context(
            character_name="小天",
            text="周末又去吃海底捞了",
            fact_store=fact_store,
            reflection_engine=reflection_engine,
            persona_manager=persona_manager,
            config_manager=MagicMock(),
            budget_ms=1000,
            language="zh",
            experience_store=store,
            exclude_memory_ids=[card_id],
        )
        assert fact_hit["memory_ids"] == ["f1"]


async def test_exclude_memory_ids_never_busts_background_cache_or_shifts_rare_df(tmp_path, monkeypatch):
    _calibrate()
    probe_calls: list[tuple[int, int]] = []
    real_probes = mtc.probe_best_scores

    def counting_probes(probes, matrix, **kwargs):
        probe_calls.append(matrix.shape)
        return real_probes(probes, matrix, **kwargs)

    monkeypatch.setattr(mtc, "probe_best_scores", counting_probes)
    facts = [
        _fact("d1", "用户喜欢看日出", vector=[1, 0, 0, 0, 0, 0, 0, 0]),
        _fact("d2", "用户周末常去爬山", vector=[0.95, 0.3, 0, 0, 0, 0, 0, 0]),
        _fact("d3", "用户在学做饭", vector=[0, 0, 1, 0, 0, 0, 0, 0]),
    ]
    fact_store, reflection_engine, persona_manager = _stores(tmp_path, facts=facts)

    with patch.object(emb, "get_embedding_service", MagicMock(return_value=_vectors([1, 0, 0, 0, 0, 0, 0, 0]))), \
         patch("memory.stop_names.collect_stop_names", return_value=[]):
        r1 = await mtc.amemory_turn_context(
            character_name="小天", text="明天想早起出门走走",
            fact_store=fact_store, reflection_engine=reflection_engine,
            persona_manager=persona_manager, config_manager=MagicMock(),
            budget_ms=1000, language="zh", exclude_memory_ids=[],
        )
        r2 = await mtc.amemory_turn_context(
            character_name="小天", text="明天想早起出门走走",
            fact_store=fact_store, reflection_engine=reflection_engine,
            persona_manager=persona_manager, config_manager=MagicMock(),
            budget_ms=1000, language="zh", exclude_memory_ids=["d1"],
        )
        r3 = await mtc.amemory_turn_context(
            character_name="小天", text="明天想早起出门走走",
            fact_store=fact_store, reflection_engine=reflection_engine,
            persona_manager=persona_manager, config_manager=MagicMock(),
            budget_ms=1000, language="zh", exclude_memory_ids=["d1", "d2"],
        )

    assert r1["memory_ids"] == ["d1", "d2"]
    assert r2["memory_ids"] == ["d2"]
    assert r3["result"] == "miss"
    assert len(probe_calls) == 1, "changing exclude_memory_ids must not invalidate _backgrounds"

    # Rare-term DF invariance: 3 memories share "海底捞"; excluding one must not
    # drop its DF to 2 and falsely trigger the rare-term route on the other two.
    df_facts = [_fact(f"h{i}", f"用户第{i}次去海底捞") for i in range(3)]
    fs2, re2, pm2 = _stores(tmp_path, facts=df_facts)
    with patch.object(emb, "get_embedding_service", MagicMock(return_value=_no_vectors())), \
         patch("memory.stop_names.collect_stop_names", return_value=[]):
        df_res = await mtc.amemory_turn_context(
            character_name="小天", text="周末又去吃海底捞了",
            fact_store=fs2, reflection_engine=re2, persona_manager=pm2,
            config_manager=MagicMock(), budget_ms=1000, language="zh",
            exclude_memory_ids=["h0"],
        )
    assert df_res["result"] == "miss"


async def test_bm25_fallback_backfills_when_top_candidates_are_excluded(tmp_path):
    """Excluding top BM25 hits must let lower-ranked eligible candidates backfill."""
    facts = [
        _fact("b1", "周末去西湖划船拍照西湖划船"),
        _fact("b2", "周末去西湖划船拍照西湖"),
        _fact("b3", "周末去西湖划船拍照挺开心"),
        _fact("b4", "周末去西湖划船拍照真不错"),
    ]
    fact_store, reflection_engine, persona_manager = _stores(tmp_path, facts=facts)

    with patch.object(emb, "get_embedding_service", MagicMock(return_value=_no_vectors())), \
         patch("memory.stop_names.collect_stop_names", return_value=[]):
        first = await mtc.amemory_turn_context(
            character_name="小天",
            text="周末去西湖划船拍照",
            fact_store=fact_store,
            reflection_engine=reflection_engine,
            persona_manager=persona_manager,
            config_manager=MagicMock(),
            budget_ms=1000,
            language="zh",
            exclude_memory_ids=[],
        )
        assert first["result"] == "matched"
        first_ids = list(first["memory_ids"])
        assert len(first_ids) >= 2

        second = await mtc.amemory_turn_context(
            character_name="小天",
            text="周末去西湖划船拍照",
            fact_store=fact_store,
            reflection_engine=reflection_engine,
            persona_manager=persona_manager,
            config_manager=MagicMock(),
            budget_ms=1000,
            language="zh",
            exclude_memory_ids=first_ids,
        )

    assert second["result"] == "matched"
    assert second["memory_ids"], "eligible BM25 fallback candidates must backfill"
    assert set(second["memory_ids"]).isdisjoint(first_ids)


async def test_excluded_experience_card_blocks_same_event_fact_from_backfilling(tmp_path, monkeypatch):
    """While an experience card is excluded (cooling or already recalled), a dated fact
    about the same work must not sneak back in as a substitute, whereas an unrelated
    or undated preference fact remains eligible."""
    from memory import experiences

    monkeypatch.setattr(experiences, "assert_cloudsave_writable", lambda *a, **kw: None)
    store = ExperienceStore(SimpleNamespace(memory_dir=str(tmp_path)))
    when = datetime(2026, 11, 20, 21, 0)
    card_id = store.upsert_keyed(
        "小天",
        "watch:dune2",
        kind="video",
        source="watch_together",
        title="沙丘",
        summary="两人一起看完了科幻电影沙丘第二部结局",
        status="completed",
        event_start_at=when.isoformat(),
        event_end_at=when.isoformat(),
        now=when,
    )[1]
    bg_facts = [
        _fact("bg1", "每天早上习惯喝一杯美式咖啡"),
        _fact("bg2", "养了一只橘猫叫年糕"),
        _fact("bg3", "周末喜欢去郊外骑行"),
        _fact("bg4", "工作用机械键盘红轴"),
        _fact("bg5", "下个月计划去京都旅游"),
    ]
    dated_dup = _fact("f_same", "上周一起看完了科幻电影《沙丘》第二部结局")
    dated_dup["event_when_raw"] = "上周"
    fact_store, reflection_engine, persona_manager = _stores(tmp_path, facts=[dated_dup, *bg_facts])
    directives = MagicMock()
    directives.get_active_terms = MagicMock(return_value=[])
    query = "科幻电影 沙丘 第二部 结局"

    with patch.object(emb, "get_embedding_service", MagicMock(return_value=_no_vectors())), \
         patch("memory.stop_names.collect_stop_names", return_value=[]), \
         patch("memory.user_directives.get_user_directives_manager", MagicMock(return_value=directives)):
        # Sanity check: without the card, the dated fact itself clears passive recall.
        alone = await mtc.amemory_turn_context(
            character_name="小天",
            text=query,
            fact_store=fact_store,
            reflection_engine=reflection_engine,
            persona_manager=persona_manager,
            config_manager=MagicMock(),
            budget_ms=1000,
            language="zh",
        )
        assert alone["memory_ids"] == ["f_same"]

        first = await mtc.amemory_turn_context(
            character_name="小天",
            text=query,
            fact_store=fact_store,
            reflection_engine=reflection_engine,
            persona_manager=persona_manager,
            config_manager=MagicMock(),
            budget_ms=1000,
            language="zh",
            experience_store=store,
        )
        assert first["result"] == "matched"
        assert first["memory_ids"] == [card_id]

        # Next turn: card is on cooldown; the dated duplicate fact must NOT backfill.
        second = await mtc.amemory_turn_context(
            character_name="小天",
            text=query,
            fact_store=fact_store,
            reflection_engine=reflection_engine,
            persona_manager=persona_manager,
            config_manager=MagicMock(),
            budget_ms=1000,
            language="zh",
            experience_store=store,
            exclude_memory_ids=[card_id],
        )
        assert second["result"] == "miss"
        assert second["memory_ids"] == []

        # An undated preference fact naming the same work is NOT a duplicate status
        # record and stays eligible while the card cools down — even when two higher-
        # ranked dated duplicates would otherwise fill FALLBACK_BM25_TOP.
        dated_dup_2 = _fact("f_same_2", "昨晚聊起科幻电影《沙丘》第二部结局科幻电影")
        dated_dup_2["event_when_raw"] = "昨晚"
        pref_fact = _fact("f_pref", "一直最喜欢科幻电影《沙丘》第二部结局这部片子")
        fs2, re2, pm2 = _stores(tmp_path, facts=[dated_dup, dated_dup_2, pref_fact, *bg_facts])
        third = await mtc.amemory_turn_context(
            character_name="小天",
            text=query,
            fact_store=fs2,
            reflection_engine=re2,
            persona_manager=pm2,
            config_manager=MagicMock(),
            budget_ms=1000,
            language="zh",
            experience_store=store,
            exclude_memory_ids=[card_id],
        )
        assert third["memory_ids"] == ["f_pref"]


async def test_turn_context_route_normalizes_and_caps_exclude_memory_ids():
    from app.memory_server import routes as memory_routes
    from app.memory_server.scoped_history_routes import MemoryTurnContextRequest

    seen = {}

    async def fake(**kwargs):
        seen.update(kwargs)
        return {"result": "miss", "context": "", "memory_ids": [], "tokens": 0}

    raw_ids = ["  m0  ", "", "   "] + [f"m{i}" for i in range(1, TURN_CONTEXT_MAX_EXCLUDE_MEMORY_IDS + 20)]
    with patch.object(memory_routes.runtime, "fact_store", MagicMock()), \
         patch.object(memory_routes.runtime, "reflection_engine", MagicMock()), \
         patch("memory.turn_context.amemory_turn_context", fake):
        await memory_routes.memory_turn_context(
            "Neko",
            MemoryTurnContextRequest(text="你好", exclude_memory_ids=raw_ids),
        )

    forwarded = seen["exclude_memory_ids"]
    assert len(forwarded) == TURN_CONTEXT_MAX_EXCLUDE_MEMORY_IDS
    assert forwarded[0] == "m0"
    assert all(item and item == item.strip() for item in forwarded)


# ── MEM-16: OmniOfflineClient cooldown & active recall lifecycle ─────


async def test_passive_memory_cools_for_n_settled_turns_then_expires(monkeypatch):
    monkeypatch.setattr(_client_tc, "TURN_CONTEXT_MEMORY_COOLDOWN_TURNS", 3)
    client = _client("openai", handler=_ok_tool_handler())
    client.script = [[_text(f"答{i}"), _text("", "stop")] for i in range(6)]

    # Turn 1 delivers passive memory f1.
    await client.stream_text("句1", turn_context=_turn_ctx(memory_ids=("f1",)))
    assert client.excluded_turn_context_memory_ids() == ["f1"]

    # Turns 2 and 3 settle: f1 stays on cooldown (ages 1 and 2 < 3).
    await client.stream_text("句2")
    assert client.excluded_turn_context_memory_ids() == ["f1"]
    await client.stream_text("句3")
    assert client.excluded_turn_context_memory_ids() == ["f1"]

    # Turn 4 settles (3 intervening settled turns completed): f1 expires.
    await client.stream_text("句4")
    assert client.excluded_turn_context_memory_ids() == []


async def test_failed_turn_does_not_cool_memory_or_advance_cooldown_clock(monkeypatch):
    monkeypatch.setattr(_client_tc, "TURN_CONTEXT_MEMORY_COOLDOWN_TURNS", 2)
    client = _client("openai", handler=_ok_tool_handler())
    client.script = [
        [_text("答1"), _text("", "stop")],
        ValueError("provider network failure"),
        [_text("答3"), _text("", "stop")],
        [_text("答4"), _text("", "stop")],
    ]

    await client.stream_text("句1", turn_context=_turn_ctx(memory_ids=("f1",)))
    assert client.excluded_turn_context_memory_ids() == ["f1"]

    # Failed turn neither cools f2 nor consumes a cooldown tick for f1.
    await client.stream_text("句2", turn_context=_turn_ctx(memory_ids=("f2",)))
    assert client.excluded_turn_context_memory_ids() == ["f1"]
    assert client._turn_context_settled_turns == 1

    await client.stream_text("句3")
    assert client.excluded_turn_context_memory_ids() == ["f1"]
    await client.stream_text("句4")
    assert client.excluded_turn_context_memory_ids() == []


async def test_empty_chunk_and_midstream_error_turns_do_not_settle_memory_cooldown(monkeypatch):
    """Empty role/finish chunks (LLM_NO_RESPONSE) and mid-stream errors (TEXT_GEN_ERROR)
    must neither cool injected passive memories nor age existing cooldowns."""
    monkeypatch.setattr(_client_tc, "TURN_CONTEXT_MEMORY_COOLDOWN_TURNS", 2)

    async def _boom():
        raise RuntimeError("midstream provider error")

    client = _client("openai", handler=_ok_tool_handler())
    client.script = [
        # Turn 1: succeeds and cools f1.
        [_text("答1"), _text("", "stop")],
        # Turn 2: 3 retry attempts all yield an empty finish chunk only -> LLM_NO_RESPONSE.
        [_text("", "stop")],
        [_text("", "stop")],
        [_text("", "stop")],
        # Turn 3: yields empty chunk (and partial text) then raises mid-stream -> TEXT_GEN_ERROR.
        [_text("", None), _text("半句", None), _boom],
        # Turn 4 & 5: two real settled turns to verify f1's cooldown was never aged.
        [_text("答4"), _text("", "stop")],
        [_text("答5"), _text("", "stop")],
    ]

    await client.stream_text("句1", turn_context=_turn_ctx(memory_ids=("f1",)))
    assert client._turn_context_settled_turns == 1
    assert client.excluded_turn_context_memory_ids() == ["f1"]

    await client.stream_text("句2", turn_context=_turn_ctx(memory_ids=("f2",)))
    assert client._turn_context_settled_turns == 1
    assert client.excluded_turn_context_memory_ids() == ["f1"]

    await client.stream_text("句3", turn_context=_turn_ctx(memory_ids=("f3",)))
    assert client._turn_context_settled_turns == 1
    assert client.excluded_turn_context_memory_ids() == ["f1"]

    await client.stream_text("句4")
    assert client._turn_context_settled_turns == 2
    assert client.excluded_turn_context_memory_ids() == ["f1"]

    await client.stream_text("句5")
    assert client._turn_context_settled_turns == 3
    assert client.excluded_turn_context_memory_ids() == []


async def test_nonpersistent_ephemeral_recall_memory_does_not_exclude_live_session():
    """``recall_memory`` inside ``prompt_ephemeral(persist_response=False)`` runs on a
    disposable history copy and must not exclude those memories on the live session,
    while persisted turns anchor exclusions directly to the saved tool-result message."""
    from main_logic.core.tool_calling import ToolCallingMixin
    from main_logic.tool_calling import ToolDefinition, ToolRegistry
    from utils.llm_client import AIMessage, LLMStreamChunk

    def _recall_call(call_id: str, query: str) -> LLMStreamChunk:
        return LLMStreamChunk(
            content="",
            finish_reason="tool_calls",
            tool_call_deltas=[{
                "index": 0,
                "id": call_id,
                "type": "function",
                "function": {
                    "name": "recall_memory",
                    "arguments": f'{{"query": "{query}"}}',
                },
            }],
        )

    class _Harness(ToolCallingMixin):
        def __init__(self, session):
            self.user_language = "zh"
            self.lanlan_name = "小天"
            self.input_mode = "text"
            self.session = session
            self.memory_server_port = 12345
            self.tool_registry = ToolRegistry()
            self._turn_acted_through_tools = False
            self._turn_has_spoken = False
            self._tool_wait_bubble = False

    client = _client("openai")
    client._conversation_history = [
        HumanMessage(content="早安"),
        AIMessage(content="早安呀"),
    ]
    harness = _Harness(client)
    harness.tool_registry.register(
        ToolDefinition(
            name="recall_memory",
            description="recall",
            parameters={"type": "object", "properties": {"query": {"type": "string"}}},
            handler=harness._handle_recall_memory_call,
        ),
        replace=True,
    )
    client.on_tool_call = harness._make_tool_call_handler(client)
    client._tool_definitions = harness.tool_registry.all()

    responses = iter([
        {"results": [{"id": "f_avatar", "text": "之前去过海边", "tier": "fact", "entity": "master"}]},
        {"results": [{"id": "f_persisted", "text": "在海边看过日落", "tier": "fact", "entity": "master"}]},
    ])

    async def fake_post(url, json=None, timeout=None):
        payload = next(responses)
        return SimpleNamespace(is_success=True, status_code=200, text="", json=lambda: payload)

    http_client = SimpleNamespace(post=fake_post)
    client.script = [
        # Nonpersistent avatar-style turn: calls recall_memory on a disposable copy.
        [_recall_call("c_avatar", "海边")],
        [_text("哈哈别戳啦"), _text("", "stop")],
        # Persistent normal user turn: calls recall_memory into live _conversation_history.
        [_recall_call("c_live", "日落")],
        [_text("记得那次日落"), _text("", "stop")],
    ]

    with patch("utils.internal_http_client.get_internal_http_client", return_value=http_client):
        await client.prompt_ephemeral(
            "用户戳了戳你的头像",
            completion_mode="response",
            persist_response=False,
        )
        assert client.excluded_turn_context_memory_ids() == []
        assert len(client._conversation_history) == 2

        await client.stream_text("还记得海边日落吗")
        assert client.excluded_turn_context_memory_ids() == ["f_persisted"]

    tool_msgs = [
        m for m in client._conversation_history
        if isinstance(m, dict) and m.get("role") == "tool" and m.get("name") == "recall_memory"
    ]
    assert len(tool_msgs) == 1
    assert client._recalled_memory_entries()[0].anchor is tool_msgs[0]

    # Once the persisted tool-result message leaves history, the exclusion clears automatically.
    client._conversation_history.remove(tool_msgs[0])
    assert client.excluded_turn_context_memory_ids() == []

    # When history has no non-system anchor (e.g. brand-new session), direct recording
    # must skip instead of creating an un-anchored immortal exclusion.
    from utils.llm_client import SystemMessage

    client._conversation_history = [SystemMessage(content="sys")]
    client.record_recalled_memory_ids(["f_orphan"])
    assert client.excluded_turn_context_memory_ids() == []


async def test_cancelled_second_tool_still_records_persisted_recall_exclusions():
    """When a tool round completes ``recall_memory`` and is then cancelled while
    awaiting a subsequent tool, ``_settle_unfinished_tool_round`` retains the
    completed recall result in live history and must still record its exclusions."""
    import asyncio
    from main_logic.tool_calling import ToolCall

    client = _client("openai")
    client._conversation_history = [HumanMessage(content="查两件事")]

    async def handler(call: ToolCall) -> ToolResult:
        if call.name == "recall_memory":
            return ToolResult(
                call_id=call.call_id,
                name="recall_memory",
                output="1. [事实/关于用户] 喜欢喝抹茶拿铁",
                recalled_memory_ids=("f_partial_kept",),
            )
        raise asyncio.CancelledError()

    client.on_tool_call = handler
    assistant_turn = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "recall_memory", "arguments": "{}"}},
            {"id": "c2", "type": "function", "function": {"name": "lookup", "arguments": "{}"}},
        ],
    }
    calls = [
        ToolCall(name="recall_memory", arguments={}, call_id="c1"),
        ToolCall(name="lookup", arguments={}, call_id="c2"),
    ]
    with pytest.raises(asyncio.CancelledError):
        await client._run_tool_round(
            client._conversation_history,
            assistant_turn,
            calls,
            tool_image_slots=[],
            tool_bus_frames=[],
            generation_is_active=lambda: True,
            log_prefix="test",
        )

    assert client.excluded_turn_context_memory_ids() == ["f_partial_kept"]


async def test_turn_context_memory_ids_exclude_entries_dropped_by_render_budget(tmp_path, monkeypatch):
    """Passive ``memory_ids`` must only include entries that actually survived
    ``render_recall_block``'s total token budget."""
    _calibrate()
    long_a = "露营看日出的回忆" * 60
    long_b = "海边看日落的回忆" * 60
    facts = [
        _fact("f_keep", long_a, vector=[1, 0, 0, 0, 0, 0, 0, 0]),
        _fact("f_drop", long_b, vector=[0.96, 0.28, 0, 0, 0, 0, 0, 0]),
        _fact("f_other", "平时喜欢吃辣味拉面", vector=[0, 0, 1, 0, 0, 0, 0, 0]),
    ]
    fact_store, reflection_engine, persona_manager = _stores(tmp_path, facts=facts)

    # Cap total render budget tight enough that only the first long memory fits.
    monkeypatch.setattr("config.RECALL_RENDER_TOTAL_MAX_TOKENS", 140)
    with patch.object(emb, "get_embedding_service", MagicMock(return_value=_vectors([1, 0, 0, 0, 0, 0, 0, 0]))), \
         patch("memory.stop_names.collect_stop_names", return_value=[]):
        res = await mtc.amemory_turn_context(
            character_name="小天",
            text="想再去露营看日出",
            fact_store=fact_store,
            reflection_engine=reflection_engine,
            persona_manager=persona_manager,
            config_manager=MagicMock(),
            budget_ms=1000,
            language="zh",
        )

    assert res["result"] == "matched"
    assert res["memory_ids"] == ["f_keep"]
    assert "f_drop" not in res["memory_ids"]
    assert "海边看日落" not in res["context"]


async def test_passive_cooldown_is_not_starved_when_active_recalls_exceed_cap():
    """Accumulating more than ``TURN_CONTEXT_MAX_EXCLUDE_MEMORY_IDS`` explicit
    ``recall_memory`` hits in a long session must not starve recently injected
    passive cooldown entries out of ``excluded_turn_context_memory_ids``."""
    client = _client("openai", handler=_ok_tool_handler())
    client.script = [
        [_text("先聊一句"), _text("", "stop")],
        [_text("第二轮答复"), _text("", "stop")],
    ]

    await client.stream_text("第一轮")
    total_active = TURN_CONTEXT_MAX_EXCLUDE_MEMORY_IDS + 20
    for idx in range(total_active):
        client.record_recalled_memory_ids([f"active_{idx}"])

    await client.stream_text(
        "第二轮",
        turn_context=_turn_ctx(memory_ids=("passive_1", "passive_2")),
    )
    excluded = client.excluded_turn_context_memory_ids()
    assert len(excluded) == TURN_CONTEXT_MAX_EXCLUDE_MEMORY_IDS
    assert excluded[:2] == ["passive_1", "passive_2"]
    # Remaining slots keep the newest explicit recalls.
    assert excluded[2] == f"active_{total_active - 1}"
    assert excluded[-1] == f"active_{total_active - (TURN_CONTEXT_MAX_EXCLUDE_MEMORY_IDS - 2)}"


async def test_tool_round_turn_counts_as_one_settled_turn(monkeypatch):
    monkeypatch.setattr(_client_tc, "TURN_CONTEXT_MEMORY_COOLDOWN_TURNS", 2)
    client = _client("openai", handler=_ok_tool_handler())
    client.script = [
        [_tool_calls("c1")],
        [_text("查好了"), _text("", "stop")],
        [_text("下一轮"), _text("", "stop")],
    ]

    await client.stream_text("帮我查一下", turn_context=_turn_ctx(memory_ids=("f1",)))
    assert client._turn_context_settled_turns == 1
    assert client.excluded_turn_context_memory_ids() == ["f1"]

    await client.stream_text("谢谢")
    assert client._turn_context_settled_turns == 2
    assert client.excluded_turn_context_memory_ids() == ["f1"]


async def test_active_recall_persists_until_history_wipe_and_rebind_survives_replacement(monkeypatch):
    monkeypatch.setattr(_client_tc, "TURN_CONTEXT_MEMORY_COOLDOWN_TURNS", 2)
    client = _client("openai", handler=_ok_tool_handler())
    client.script = [[_text(f"答{i}"), _text("", "stop")] for i in range(6)]

    await client.stream_text(
        "隐藏提示",
        history_replacement_text="用户原话",
        turn_context=_turn_ctx(memory_ids=("f_passive",)),
    )
    client.record_recalled_memory_ids(["f_active"])
    assert set(client.excluded_turn_context_memory_ids()) == {"f_active", "f_passive"}

    # After 3 more settled turns, passive f_passive expires while active f_active stays excluded.
    for i in range(3):
        await client.stream_text(f"后续{i}")
    assert client.excluded_turn_context_memory_ids() == ["f_active"]

    # Wiping conversation history drops both active and passive exclusions.
    client._conversation_history = [client._conversation_history[0]]
    assert client.excluded_turn_context_memory_ids() == []


async def test_provider_wiring_sends_exclude_memory_ids_and_builds_memory_ids(monkeypatch):
    seen_payloads = []

    async def fake_post(url, payload, *, deadline):
        seen_payloads.append((url, payload))
        return {
            "result": "matched",
            "context": "1. [事实/关于用户] 喜欢吃海底捞",
            "memory_ids": ["f1", "exp_1"],
            "tokens": 12,
        }

    monkeypatch.setattr(main_tc, "_post_json", fake_post)
    monkeypatch.setattr("main_logic.public_knowledge.should_request_turn_context", lambda: False)

    async def settings():
        return {}

    monkeypatch.setattr("main_logic.core.aload_global_conversation_settings", settings)

    session = object.__new__(OmniOfflineClient)
    session._conversation_history = [HumanMessage(content="u1")]
    session.record_recalled_memory_ids(["f_old"])

    class _Mgr(TurnContextMixin):
        def __init__(self, sess):
            self.session = sess
            self.lanlan_name = "L"
            self.memory_server_port = 1
            self.user_language = "zh"
            self.session_start_time = None

    mgr = _Mgr(session)
    job = mgr._start_turn_context("海底捞")
    ctx = await mgr._collect_turn_context(job, still_current=lambda: True)

    assert len(seen_payloads) == 1
    assert seen_payloads[0][1]["exclude_memory_ids"] == ["f_old"]
    assert ctx is not None
    assert ctx.memory_ids == ("f1", "exp_1")


# ── Worker-thread offloading ─────────────────────────────────────────


async def test_passive_pool_assembly_runs_off_the_event_loop(tmp_path, monkeypatch):
    main_tid = threading.get_ident()
    seen_tids: list[int] = []
    real_prep = mtc._prepare_residency_inputs
    real_asm = mtc._assemble_passive_pools

    def rec_prep(*args, **kwargs):
        seen_tids.append(threading.get_ident())
        return real_prep(*args, **kwargs)

    def rec_asm(*args, **kwargs):
        seen_tids.append(threading.get_ident())
        return real_asm(*args, **kwargs)

    monkeypatch.setattr(mtc, "_prepare_residency_inputs", rec_prep)
    monkeypatch.setattr(mtc, "_assemble_passive_pools", rec_asm)
    fact_store, reflection_engine, persona_manager = _stores(
        tmp_path, facts=[_fact("f1", "用户最爱吃海底捞")],
    )
    await mtc._aload_pools("小天", fact_store, reflection_engine, persona_manager, None)
    assert len(seen_tids) == 2
    assert all(tid != main_tid for tid in seen_tids)


async def test_recall_by_time_ranking_runs_off_the_event_loop(tmp_path, monkeypatch):
    main_tid = threading.get_ident()
    seen_tids: list[int] = []
    real_rank = hr._rank_recall_by_time

    def rec_rank(*args, **kwargs):
        seen_tids.append(threading.get_ident())
        return real_rank(*args, **kwargs)

    monkeypatch.setattr(hr, "_rank_recall_by_time", rec_rank)
    fact_store, reflection_engine, persona_manager = _stores(
        tmp_path,
        facts=[_fact("f1", "五月一号买咖啡", created_at="2026-05-01T10:00:00")],
    )
    await hr.recall_by_time(
        character_name="小天",
        time_spec="2026-05-01",
        fact_store=fact_store,
        reflection_engine=reflection_engine,
        persona_manager=persona_manager,
    )
    assert len(seen_tids) == 1
    assert seen_tids[0] != main_tid


# ── recall_by_time: persona_left_out + 8-locale fallback notice ──────


async def test_recall_by_time_includes_private_persona_left_out_and_isolates_scoped(tmp_path):
    from memory.scopes import MemorySubject

    left_out = [{
        "id": "p_left",
        "text": "五月一号决定开始练吉他",
        "entity": "master",
        "score": 1.0,
        "created_at": "2026-05-01T14:00:00",
    }]
    fact_store, reflection_engine, persona_manager = _stores(tmp_path, left_out=left_out)

    private_res = await hr.recall_by_time(
        character_name="小天",
        time_spec="2026-05-01",
        fact_store=fact_store,
        reflection_engine=reflection_engine,
        persona_manager=persona_manager,
    )
    assert [(r["id"], r["tier"]) for r in private_res["results"]] == [("p_left", "persona")]
    assert private_res["in_window_count"] == 1
    assert private_res["fallback_nearest"] is False

    # Scoped group callers must never receive private persona entries.
    persona_manager.arecall_residency.reset_mock()
    scoped_res = await hr.recall_by_time(
        character_name="小天",
        time_spec="2026-05-01",
        fact_store=fact_store,
        reflection_engine=reflection_engine,
        subjects=[MemorySubject.group_chat("qq", "123")],
        persona_manager=persona_manager,
    )
    assert scoped_res["results"] == []
    persona_manager.arecall_residency.assert_not_awaited()


async def test_recall_by_time_fallback_flag_and_tool_8_locale_header(tmp_path):
    from config.prompts.prompts_visit import VISIT_FORBIDDEN_TERMS
    from main_logic.core.tool_calling import ToolCallingMixin

    fact_store, reflection_engine, _pm = _stores(
        tmp_path,
        facts=[_fact("f_oct", "十月份去了海边", created_at="2026-10-10T10:00:00")],
    )
    res = await hr.recall_by_time(
        character_name="小天",
        time_spec="2026-05-01",
        fact_store=fact_store,
        reflection_engine=reflection_engine,
    )
    assert res["in_window_count"] == 0
    assert res["fallback_nearest"] is True
    assert [r["id"] for r in res["results"]] == ["f_oct"]

    # Check all 8 locales exist, contain {n}, and contain zero forbidden terms.
    assert set(RECALL_MEMORY_TIME_FALLBACK_HEADER) == set(ALL_LANGS)
    for lang in ALL_LANGS:
        header = RECALL_MEMORY_TIME_FALLBACK_HEADER[lang]
        assert "{n}" in header
        rendered_header = header.format(n=2)
        for bad in VISIT_FORBIDDEN_TERMS.get(lang, ()):
            assert bad.lower() not in rendered_header.lower(), f"[{lang}] forbidden term {bad!r}"

    # Tool handler uses fallback header, charges it to budget, records ONLY kept IDs,
    # and never sends exclude_memory_ids on /query_memory.
    class _Harness(ToolCallingMixin):
        def __init__(self, session):
            self.user_language = "zh"
            self.lanlan_name = "小天"
            self.input_mode = "text"
            self.session = session
            self.memory_server_port = 12345

    session = object.__new__(OmniOfflineClient)
    session._conversation_history = [HumanMessage(content="问一下五月的事")]
    harness = _Harness(session)

    posted_bodies = []

    async def fake_post(url, json=None, timeout=None):
        posted_bodies.append((url, json))
        return SimpleNamespace(
            is_success=True,
            status_code=200,
            text="",
            json=lambda: {
                "results": [
                    {"id": f"f{i}", "text": f"{i} " + ("很长的旧事回忆" * 200), "tier": "fact", "entity": "master"}
                    for i in range(10)
                ],
                "fallback_nearest": True,
                "elapsed_ms": 5.0,
            },
        )

    http_client = SimpleNamespace(post=fake_post)
    with patch("utils.internal_http_client.get_internal_http_client", return_value=http_client):
        rendered = await harness._handle_recall_memory_call({"time": "2026-05-01"})

    assert "exclude_memory_ids" not in posted_bodies[0][1]
    lines = rendered.split("\n")
    listed = [ln for ln in lines[1:] if ln.strip()]
    assert 0 < len(listed) < 10
    assert lines[0] == RECALL_MEMORY_TIME_FALLBACK_HEADER["zh"].format(n=len(listed))
    assert count_tokens(rendered) <= RECALL_RENDER_TOTAL_MAX_TOKENS
    # Only entries that actually fit the render budget are recorded as recalled.
    assert set(session.excluded_turn_context_memory_ids()) == {f"f{i}" for i in range(len(listed))}


async def test_query_memory_route_forwards_persona_manager_to_recall_by_time():
    from app.memory_server import routes as memory_routes
    from app.memory_server.routes import QueryMemoryRequest

    seen = {}
    fake_pm = MagicMock()

    async def fake_recall_by_time(**kwargs):
        seen.update(kwargs)
        return {"results": [], "query": "", "time": "2026-05-01", "candidates_total": 0, "elapsed_ms": 0.0}

    with patch.object(memory_routes.runtime, "fact_store", MagicMock()), \
         patch.object(memory_routes.runtime, "reflection_engine", MagicMock()), \
         patch.object(memory_routes.runtime, "persona_manager", fake_pm), \
         patch("memory.hybrid_recall.recall_by_time", fake_recall_by_time):
        await memory_routes.query_memory("Neko", QueryMemoryRequest(query="", time="2026-05-01"))

    assert seen["persona_manager"] is fake_pm


# ── arecall_residency: refresh expired cooldowns safely ──────────────


async def test_arecall_residency_refreshes_expired_cooldown_and_handles_readonly(tmp_path):
    from memory.introspection import PERMANENT_SUPPRESSION_KEY
    from memory.persona import PersonaManager
    from tests.unit.test_evidence_render_budget import _entry
    from utils.cloudsave_runtime import MaintenanceModeError

    cm = MagicMock()
    cm.memory_dir = str(tmp_path)
    character = ("对方", "小天", {}, {}, {"human": "对方"}, {}, {}, {}, {})
    cm.aget_character_data = AsyncMock(return_value=character)
    cm.get_character_data = MagicMock(return_value=character)
    cm.get_config_value.return_value = False
    with patch("memory.persona.manager.get_config_manager", return_value=cm):
        pm = PersonaManager()
    pm._config_manager = cm

    now = datetime.now()
    expired_entry = _entry("p_expired", "对方以前住在海边的小城市里，每天都会去海滩散步", rein=0.1)
    expired_entry["suppress"] = True
    expired_entry["suppressed_at"] = (now - timedelta(hours=10)).isoformat()

    still_cooling = _entry("p_cooling", "对方最近刚开始学素描和速写，每周练习三次", rein=0.1)
    still_cooling["suppress"] = True
    still_cooling["suppressed_at"] = (now - timedelta(hours=1)).isoformat()

    perm_retired = _entry("p_perm", "已经永久退役的不准确印象", rein=0.1)
    perm_retired["suppress"] = True
    perm_retired["suppressed_at"] = (now - timedelta(hours=10)).isoformat()
    perm_retired[PERMANENT_SUPPRESSION_KEY] = True

    top_entry = _entry("p_top", "对方喜欢喝热乌龙茶", rein=5.0)

    persona = {"master": {"facts": [top_entry, expired_entry, still_cooling, perm_retired]}}
    pm._personas["小天"] = persona

    with patch("memory.persona.rendering.PERSONA_RENDER_MAX_TOKENS", 12), \
         patch("memory.persona.persistence.assert_cloudsave_writable", return_value=None):
        left_out, _resident = await pm.arecall_residency("小天", [], [])

    left_ids = [entry["id"] for entry in left_out]
    assert "p_expired" in left_ids, "expired 5h cooldown must be lifted for recall"
    assert "p_cooling" not in left_ids, "active cooldown must remain suppressed"
    assert "p_perm" not in left_ids, "permanently suppressed entry must never leak"

    # Read-only maintenance mode: aupdate_suppressions fails, yet recall still sees
    # elapsed temporary cooldowns via shallow copy without mutating cached dicts.
    expired_ro = _entry("p_ro", "对方以前在山里露营看过流星雨，还拍了很多照片", rein=0.1)
    expired_ro["suppress"] = True
    expired_ro["suppressed_at"] = (now - timedelta(hours=10)).isoformat()
    pm._personas["小天"] = {"master": {"facts": [top_entry, expired_ro]}}
    with patch.object(pm, "aupdate_suppressions", AsyncMock(side_effect=MaintenanceModeError("readonly"))), \
         patch("memory.persona.rendering.PERSONA_RENDER_MAX_TOKENS", 12):
        left_out_ro, _ = await pm.arecall_residency("小天", [], [])

    assert [entry["id"] for entry in left_out_ro] == ["p_ro"]
    assert expired_ro["suppress"] is True, "read-only fallback must not mutate cached entry in place"


# ── recall_render: ellipsis on truncation only ───────────────────────


def test_recall_render_appends_ellipsis_only_on_truncation_within_budget():
    short = render_recall_block(
        [{"text": "短记忆正文", "tier": "fact", "entity": "master", "created_at": "2026-05-01T10:00:00"}],
        "zh",
    ).text
    assert "…" not in short

    long_text = "露营的细节非常多" * 500
    assert count_tokens(long_text) > RECALL_RENDER_ENTRY_MAX_TOKENS
    trimmed = render_recall_block(
        [{"text": long_text, "tier": "fact", "entity": "master", "created_at": "2026-05-01T10:00:00"}],
        "zh",
    ).text
    assert "…  (2026-05-01" in trimmed, f"truncated text must end with ellipsis before time suffix: {trimmed[-60:]!r}"
    assert "……" not in trimmed
    assert count_tokens(trimmed) <= RECALL_RENDER_ENTRY_MAX_TOKENS + RECALL_RENDER_LINE_OVERHEAD_TOKENS

    corrupt = render_recall_block(
        [{"text": "正常正文", "tier": "fact", "entity": "超长畸形实体" * 500}],
        "zh",
    ).text
    assert corrupt.endswith("…")
    assert count_tokens(corrupt) <= RECALL_RENDER_TOTAL_MAX_TOKENS


def test_shadowed_doc_ids_precomputes_in_linear_passes():
    from memory import experiences as exp_mod
    from memory import turn_context as mtc

    excluded_cards = [
        {"id": f"card-{i}", "_tier": "experience", "title": f"作品{i}"}
        for i in range(8)
    ]
    dated_match = {
        "id": "f-match",
        "_tier": "fact",
        "event_when_raw": "2026-05-01",
        "text": "昨晚一起追了《作品3》最新一集",
    }
    archive_match = {
        "id": "a-match",
        "_tier": "fact_archive",
        "event_when_raw": "2026-04-01",
        "text": "之前通关了《作品7》",
    }
    undated_same_title = {
        "id": "f-undated",
        "_tier": "fact",
        "text": "最喜欢的作品是《作品3》",
    }
    dated_other = {
        "id": "f-other",
        "_tier": "fact",
        "event_when_raw": "2026-05-02",
        "text": "今天看了《无关电影》",
    }
    pool = [dated_match, archive_match, undated_same_title, dated_other, *excluded_cards]

    real_norm = exp_mod.normalize_title
    calls = 0

    def _counting_norm(title: str) -> str:
        nonlocal calls
        calls += 1
        return real_norm(title)

    with patch.object(exp_mod, "normalize_title", side_effect=_counting_norm):
        shadowed = mtc._shadowed_doc_ids(pool, excluded_cards)

    assert id(dated_match) in shadowed
    assert id(archive_match) in shadowed
    assert id(undated_same_title) not in shadowed
    assert id(dated_other) not in shadowed
    # 8 excluded cards + 3 dated facts with 1 quoted title each = 11 calls (O(F + C)),
    # not 3 * 8 * 2 = 48 calls from nested card loops.
    assert calls == 11
