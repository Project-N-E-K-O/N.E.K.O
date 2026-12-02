# -*- coding: utf-8 -*-
"""Unit tests for Proposal B (Phase 2 built-in tools), Proposal C (NekoPower
proactive candidates), Task-Agent-Space -> Proactive Chat bridge, and
proactive/plugin memory-ingestion fixes.
"""

from __future__ import annotations

import queue
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from config.prompts.prompts_activity import (
    PROACTIVE_SPACE_NOTE_CUE_INTROS,
    PROACTIVE_SPACE_NOTE_CUE_LABELS,
    PROACTIVE_TASK_AGENT_RESULT_CUE_INTROS,
    PROACTIVE_TASK_AGENT_RESULT_CUE_LABELS,
    get_proactive_intent_leak_labels,
)
from config.prompts.prompts_task_tools import (
    DISPATCH_TOOL_NAME,
    QUERY_TOOL_NAME,
    TASK_TOOL_EMPTY,
    TASK_TOOL_UNCERTAIN,
    TASK_TOOL_UNREACHABLE,
)
from main_logic.core.proactive import ProactiveMixin
from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.core.turn import TurnMixin
from main_logic.core._shared import (
    _proactive_expected_engagement,
    _proactive_expected_sid,
    proactive_phase2_tool_call_scope,
)
from main_logic.cross_server import (
    _assistant_history_message,
    merge_unsynced_tail_assistants,
)
from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.omni_offline_client._lifecycle import (
    _ephemeral_anti_repeat_handled_by_caller,
    _ephemeral_published_text_chunks,
)
from main_logic.proactive_chat.delivery import (
    CommittedDelivery,
    _candidate_mentioned_in_reply,
    _commit_proactive_delivery,
    _record_committed_delivery,
)
from main_logic.proactive_chat.generation import (
    ProactiveModelConfig,
    _bound_proactive_tool_output,
    _collect_proactive_phase2_tools,
    _decide_phase1_channels,
    _generate_phase2_stream,
    _guard_phase2_output,
    _run_phase2_generation,
)
from main_logic.tool_calling import ToolDefinition, ToolRegistry
from main_logic.topic.hooks import build_nekopower_candidates_prompt
from nekopower.host.ledger import Commission
from nekopower.host.proactive_candidates import collect_proactive_candidates
from nekopower.host.space.models import ENTRY_ACTIVE, ENTRY_EXPIRED, ENTRY_PENDING, Entry, Project
from utils.llm_client import AIMessage, HumanMessage, SystemMessage


def _commission(**overrides) -> Commission:
    now = overrides.pop("now", 1_700_000_000.0)
    defaults = dict(
        id="comm-1",
        lanlan_name="小八",
        title="检查构建",
        dispatch_text="检查夜间构建日志",
        user_text="",
        source="cron",
        route="task_agent",
        project="proj-a",
        workdir=None,
        status="done",
        status_reason="completed",
        runtime="builtin",
        created_at=now - 300.0,
        updated_at=now - 60.0,
        started_at=now - 240.0,
        ended_at=now - 60.0,
        result_summary="夜间构建全部通过，测试无失败。",
        pending_question=None,
        delivery="passive",
        parent_id=None,
        conversation_id=None,
        lang="zh",
        plugin_id=None,
        entry_id=None,
        name=None,
        deferred_until=None,
        host_instance="host-1",
    )
    defaults.update(overrides)
    return Commission(**defaults)


def _entry(**overrides) -> Entry:
    defaults = dict(
        id="note-1",
        project="proj-a",
        title="部署端口",
        description="测试环境统一使用 48911 端口",
        type="lesson",
        created="2026-11-28",
        updated="2026-12-01",
        content="主服务与前端代理均指向 48911，修改前需同步检查反代配置。",
        confidence="verified",
        status=ENTRY_ACTIVE,
        tainted=False,
        retired=False,
        outdated="",
        rule_conflict="",
    )
    defaults.update(overrides)
    return Entry(**defaults)


# ---------------------------------------------------------------------------
# Proposal C + Task-Agent-Space Collector & Endpoint
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_collect_proactive_candidates_filters_commissions_and_space_strictly():
    """Collector keeps passive/non-proactive cron commissions and vetted active
    space entries while rejecting silent/proactive/child commissions and
    tainted/pending/expired/retired/outdated/rule_conflict/stale notes."""
    now = 1_796_169_600.0  # 2026-12-02T00:00:00Z
    commissions = [
        _commission(id="c-passive", delivery="passive", source="dispatch", now=now),
        _commission(id="c-cron", delivery="passive", source="cron", title="晨间巡检", now=now),
        _commission(id="c-tainted", delivery="passive", source="dispatch", now=now),
        _commission(id="c-taint-err", delivery="passive", source="dispatch", now=now),
        _commission(id="c-silent", delivery="silent", source="cron", now=now),
        _commission(id="c-proactive", delivery="proactive", source="dispatch", now=now),
        _commission(id="c-child", delivery="passive", parent_id="c-passive", now=now),
        _commission(id="c-empty", delivery="passive", result_summary="   ", now=now),
    ]
    entries = [
        _entry(id="ok-verified", updated="2026-12-01", confidence="verified"),
        _entry(id="ok-fallback-created", updated="not-a-date", created="2026-12-01", confidence="verified"),
        _entry(id="ok-future-fallback", updated="2099-01-01", created="2026-12-01", confidence="verified"),
        _entry(id="bad-future-both", updated="2099-01-01", created="2099-01-01", confidence="verified"),
        _entry(id="bad-unparseable-both", updated="bad", created="also-bad", confidence="verified"),
        _entry(id="bad-tainted", updated="2026-12-01", tainted=True),
        _entry(id="bad-pending", updated="2026-12-01", status=ENTRY_PENDING),
        _entry(id="bad-expired", updated="2026-12-01", status=ENTRY_EXPIRED),
        _entry(id="bad-retired", updated="2026-12-01", retired=True),
        _entry(id="bad-outdated", updated="2026-12-01", outdated="superseded"),
        _entry(id="bad-conflict", updated="2026-12-01", rule_conflict="conflicts AGENTS.md"),
        _entry(id="bad-stale", updated="2026-10-01", created="2026-10-01"),
    ]
    entries_by_id = {e.id: e for e in entries}

    async def _taint_check(cid: str, *, include_descendants: bool = True) -> bool:
        assert include_descendants is True
        if cid == "c-tainted":
            return True
        if cid == "c-taint-err":
            raise RuntimeError("sqlite busy")
        return False

    fake_ledger = MagicMock()
    fake_ledger.select = AsyncMock(return_value=commissions)
    fake_ledger.commission_is_space_tainted = AsyncMock(side_effect=_taint_check)

    fake_space = MagicMock()
    fake_space.list_projects = AsyncMock(return_value=[Project(name="proj-a", last_commission_at=now - 10)])
    fake_space.list_entries = AsyncMock(side_effect=lambda project=None: entries if project == "proj-a" else [])
    fake_space.read_entry = AsyncMock(side_effect=lambda eid, project=None: entries_by_id.get(eid))

    host = SimpleNamespace(ledger=fake_ledger, space=fake_space)
    result = await collect_proactive_candidates(host, lanlan_name="小八", now=now)

    assert [item["commission_id"] for item in result["task_results"]] == ["c-passive", "c-cron"]
    assert fake_ledger.select.await_args.kwargs["statuses"] == frozenset({"done"})
    assert set(item["entry_id"] for item in result["space_notes"]) == {
        "ok-verified",
        "ok-fallback-created",
        "ok-future-fallback",
    }
    fake_space.list_projects.assert_awaited_once_with(include_archived=False)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_proactive_candidates_endpoint_is_non_lazy_when_absent():
    """GET /nekopower/proactive_candidates must not build host when NekoPower
    is off or when neither ledger nor space exists yet."""
    from app.agent_server import api_runtime

    ready_mock = AsyncMock()
    with (
        patch.object(api_runtime, "nekopower_on", return_value=False),
        patch.object(api_runtime, "ready_host", ready_mock),
    ):
        res = await api_runtime.nekopower_proactive_candidates("小八")
        assert res == {"success": True, "task_results": [], "space_notes": []}
        ready_mock.assert_not_awaited()

    with (
        patch.object(api_runtime, "nekopower_on", return_value=True),
        patch.object(api_runtime, "peek_host", return_value=None),
        patch.object(api_runtime, "ledger_exists", AsyncMock(return_value=False)),
        patch("app.agent_server.nekopower_mount.space_exists", AsyncMock(return_value=False)),
        patch.object(api_runtime, "ready_host", ready_mock),
    ):
        res = await api_runtime.nekopower_proactive_candidates("小八")
        assert res == {"success": True, "task_results": [], "space_notes": []}
        ready_mock.assert_not_awaited()


@pytest.mark.unit
def test_nekopower_candidates_prompt_budgets_locales_and_leak_labels():
    """All 8 locales render cleanly, respect aggregate token caps, and register
    every cue intro/label in get_proactive_intent_leak_labels()."""
    leak_labels = get_proactive_intent_leak_labels()
    for locale in ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"):
        assert locale in PROACTIVE_TASK_AGENT_RESULT_CUE_INTROS
        assert locale in PROACTIVE_TASK_AGENT_RESULT_CUE_LABELS
        assert locale in PROACTIVE_SPACE_NOTE_CUE_INTROS
        assert locale in PROACTIVE_SPACE_NOTE_CUE_LABELS
        assert PROACTIVE_TASK_AGENT_RESULT_CUE_LABELS[locale].casefold() in leak_labels
        assert PROACTIVE_SPACE_NOTE_CUE_LABELS[locale].casefold() in leak_labels

        prompt, tasks, notes = build_nekopower_candidates_prompt(
            locale,
            task_results=[{"id": "task_agent:c1", "title": "Build", "summary": "All green", "project": "p1"}],
            space_notes=[{"id": "space:p1:n1", "title": "Port", "summary": "Uses 48911", "project": "p1"}],
        )
        assert PROACTIVE_TASK_AGENT_RESULT_CUE_LABELS[locale] in prompt
        assert PROACTIVE_SPACE_NOTE_CUE_LABELS[locale] in prompt
        assert len(tasks) == 1 and len(notes) == 1

    # Tight budget drops excess items cleanly so surfaced lists match rendered prompt.
    _, kept_tasks, kept_notes = build_nekopower_candidates_prompt(
        "en",
        task_results=[
            {"id": f"task_agent:c{i}", "title": f"Task {i}", "summary": "word " * 50}
            for i in range(4)
        ],
        space_notes=[{"id": "space:p1:n1", "title": "Note", "summary": "word " * 50}],
        max_total_tokens=90,
    )
    assert len(kept_tasks) + len(kept_notes) <= 2


@pytest.mark.unit
def test_decide_phase1_channels_continues_on_nekopower_candidate():
    decision = _decide_phase1_channels(
        [],
        None,
        has_unfinished_thread=False,
        has_due_commitment=False,
        has_nekopower_candidate=True,
    )
    assert decision.result is None
    assert decision.active_channels == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_record_committed_delivery_consumes_passive_callbacks_only_on_chat(tmp_path):
    """When proactive chat delivers a CHAT turn with surfaced task_results, it
    records source cooldown and removes matching text-only passive callbacks,
    while keeping proactive and image-bearing callbacks intact. MUSIC turns do
    not consume passive task callbacks."""
    class _DummyMgr(ProactiveMixin):
        def __init__(self):
            self.pending_agent_callbacks = [
                {"task_id": "c-1", "delivery_mode": "passive", "summary": "done"},
                {"task_id": "c-2", "delivery_mode": "proactive", "summary": "keep proactive"},
                {"task_id": "c-3", "delivery_mode": "passive", "summary": "img", "media_images": ["data:img"]},
                {"task_id": "c-4", "delivery_mode": "passive", "summary": "unmentioned"},
            ]

    mgr = _DummyMgr()
    surfaced_tasks = [
        {"id": "task_agent:c-1", "commission_id": "c-1", "title": "夜间构建", "summary": "后台构建全部通过"},
        {"id": "task_agent:c-2", "commission_id": "c-2", "title": "夜间构建", "summary": "后台构建全部通过"},
        {"id": "task_agent:c-3", "commission_id": "c-3", "title": "夜间构建", "summary": "后台构建全部通过"},
        {"id": "task_agent:c-4", "commission_id": "c-4", "title": "数据库备份", "summary": "PostgreSQL 备份完成"},
    ]
    surfaced_notes = [{"id": "space:proj-a:n1", "entry_id": "n1", "title": "Port", "summary": "Uses 48911"}]

    # First: MUSIC delivery must NOT consume passive callbacks.
    music_delivery = CommittedDelivery(
        turn_id="sid-1",
        primary_channel="music",
        source_links=[{"source": "音乐推荐", "title": "Song", "url": "https://music.example/1"}],
        delivered_tag="MUSIC",
        delivered_music_link={"title": "Song", "url": "https://music.example/1"},
        is_music_used=True,
        action_note="",
        vision_screenshot_b64=None,
    )
    await _record_committed_delivery(
        mgr=mgr,
        delivery=music_delivery,
        lanlan_name="小八",
        response_text="放首歌给你听，顺便说夜间构建过了",
        source_tag="MUSIC",
        active_channels=["music"],
        has_unfinished_thread=False,
        surfaced_reflection_ids=[],
        surfaced_nekopower_tasks=surfaced_tasks,
        surfaced_nekopower_space_notes=surfaced_notes,
        selected_web_link=None,
        selected_web_topic_key=None,
        web_parsed=None,
        selected_music_link=None,
        selected_music_topic_key=None,
        selected_meme_link=None,
        selected_meme_topic_key=None,
        meme_content=None,
        memory_dir=tmp_path,
    )
    assert [cb["task_id"] for cb in mgr.pending_agent_callbacks] == ["c-1", "c-2", "c-3", "c-4"]

    # Second: plain CHAT delivery mentioning only the build consumes ONLY c-1,
    # keeping proactive c-2, image-bearing c-3, AND unmentioned passive c-4!
    chat_delivery = CommittedDelivery(
        turn_id="sid-2",
        primary_channel="unknown",
        source_links=[],
        delivered_tag="CHAT",
        delivered_music_link=None,
        is_music_used=False,
        action_note="",
        vision_screenshot_b64=None,
    )
    await _record_committed_delivery(
        mgr=mgr,
        delivery=chat_delivery,
        lanlan_name="小八",
        response_text="刚刚后台构建已经全部通过啦",
        source_tag="CHAT",
        active_channels=[],
        has_unfinished_thread=False,
        surfaced_reflection_ids=[],
        surfaced_nekopower_tasks=surfaced_tasks,
        surfaced_nekopower_space_notes=surfaced_notes,
        selected_web_link=None,
        selected_web_topic_key=None,
        web_parsed=None,
        selected_music_link=None,
        selected_music_topic_key=None,
        selected_meme_link=None,
        selected_meme_topic_key=None,
        meme_content=None,
        memory_dir=tmp_path,
    )
    assert [cb["task_id"] for cb in mgr.pending_agent_callbacks] == ["c-2", "c-3", "c-4"]


# ---------------------------------------------------------------------------
# Proposal B: Phase 2 Built-In Tool Calling & Route-Safe Tool-Round Persistence
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_collect_proactive_phase2_tools_whitelist_and_gates(monkeypatch):
    registry = ToolRegistry()
    for name, source in (
        ("recall_memory", "builtin"),
        (DISPATCH_TOOL_NAME, "builtin"),
        (QUERY_TOOL_NAME, "builtin"),
        ("enable_nekopower", "builtin"),
        ("plugin_danger", "plugin:evil"),
    ):
        registry.register(
            ToolDefinition(
                name=name,
                description=f"desc {name}",
                parameters={"type": "object", "properties": {}},
                handler=AsyncMock(return_value="ok"),
                metadata={"source": source},
            )
        )
    mgr = SimpleNamespace(tool_registry=registry, _is_agent_enabled=lambda: True)
    cfg = ProactiveModelConfig("gpt-4o", None, "k", None)

    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    schemas, names, defs = _collect_proactive_phase2_tools(mgr, phase2_use_vision=False, model_config=cfg)
    assert names == frozenset({"recall_memory", DISPATCH_TOOL_NAME, QUERY_TOOL_NAME})
    assert len(schemas) == 3
    assert set(defs.keys()) == {"recall_memory", DISPATCH_TOOL_NAME, QUERY_TOOL_NAME}

    # NekoPower off -> only recall_memory
    mgr_off = SimpleNamespace(tool_registry=registry, _is_agent_enabled=lambda: False)
    _, names_off, defs_off = _collect_proactive_phase2_tools(mgr_off, phase2_use_vision=False, model_config=cfg)
    assert names_off == frozenset({"recall_memory"})
    assert set(defs_off.keys()) == {"recall_memory"}

    # Kill-switch -> empty
    monkeypatch.setenv("NEKO_DISABLE_BUILTIN_TOOLS", "1")
    schemas_disabled, names_disabled, defs_disabled = _collect_proactive_phase2_tools(
        mgr, phase2_use_vision=False, model_config=cfg,
    )
    assert schemas_disabled == [] and names_disabled == frozenset() and defs_disabled == {}

    # Legacy vision model -> empty
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    legacy_cfg = ProactiveModelConfig(
        "gpt-4o", None, "k", None,
        vision_model="vl", vision_api_key="vk",
        image_choice=SimpleNamespace(using_legacy=True),
    )
    _, names_legacy, defs_legacy = _collect_proactive_phase2_tools(mgr, phase2_use_vision=True, model_config=legacy_cfg)
    assert names_legacy == frozenset() and defs_legacy == {}


@dataclass
class _FakeChunk:
    content: str = ""
    tool_call_deltas: list[dict] | None = None
    reasoning_content: str = ""


class _FakeLLM:
    def __init__(self, chunks: list[_FakeChunk], *, received_messages: list):
        self._chunks = chunks
        self._received_messages = received_messages

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def astream(self, messages):
        self._received_messages.append(list(messages))
        for ch in self._chunks:
            yield ch


@pytest.mark.unit
@pytest.mark.asyncio
async def test_phase2_stream_runs_builtin_tool_round_and_sanitizes_extras():
    """Phase 2 executes whitelisted built-in tools, strips vendor-private
    extra_content/reasoning_content from persisted tool_rounds, and tracks
    acted_through_tools without mutating mgr._turn_acted_through_tools."""
    dispatched_args: list[dict] = []

    async def _dispatch_handler(args: dict) -> str:
        dispatched_args.append(args)
        return "已交给后台处理"

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name=DISPATCH_TOOL_NAME,
            description="dispatch",
            parameters={"type": "object", "properties": {"task": {"type": "string"}}},
            handler=_dispatch_handler,
            metadata={"source": "builtin"},
        )
    )

    mgr = SimpleNamespace(
        lanlan_name="小八",
        current_speech_id="sid-p2",
        tool_registry=registry,
        state=SimpleNamespace(is_proactive_preempted=lambda _sid=None: False),
        _only_looks_up=lambda name: name in ("recall_memory", QUERY_TOOL_NAME),
        _turn_acted_through_tools=False,
        handle_new_message=AsyncMock(),
    )

    call_kwargs_seen: list[dict] = []
    messages_seen: list[list] = []
    round_chunks = [
        [
            _FakeChunk(
                content="",
                reasoning_content="internal thinking",
                tool_call_deltas=[
                    {
                        "index": 0,
                        "id": "call_1",
                        "function": {"name": DISPATCH_TOOL_NAME, "arguments": '{"task": "查天气"}'},
                        "extra_content": {"google": {"thought_signature": "sig-secret"}},
                    }
                ],
            )
        ],
        [_FakeChunk(content="我顺手让人去查一下明天天气啦～")],
    ]

    async def _fake_make_llm(**kwargs):
        call_kwargs_seen.append(kwargs)
        return _FakeLLM(round_chunks.pop(0), received_messages=messages_seen)

    schemas = [registry.get(DISPATCH_TOOL_NAME).to_openai_chat()]
    gen = await _generate_phase2_stream(
        mgr=mgr,
        proactive_sid="sid-p2",
        lanlan_name="小八",
        messages=[SystemMessage(content="sys"), HumanMessage(content="hi")],
        make_llm=_fake_make_llm,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        conversation_model="gpt-4o",
        expects_source_tag=False,
        proactive_lang="zh",
        master_name="哥哥",
        human_text="hi",
        screenshot_b64=None,
        proactive_tools=schemas,
        allowed_tool_names=frozenset({DISPATCH_TOOL_NAME}),
    )

    assert gen.result is None
    assert gen.response_text == "我顺手让人去查一下明天天气啦～"
    assert gen.acted_through_tools is True
    # Live manager flag untouched before commit!
    assert mgr._turn_acted_through_tools is False
    assert dispatched_args == [{"task": "查天气"}]
    # Round 1 live loop received extra_content + reasoning_content; persisted copy stripped both.
    assert messages_seen[1][2]["reasoning_content"] == "internal thinking"
    assert "extra_content" in messages_seen[1][2]["tool_calls"][0]
    assert len(gen.tool_rounds) == 2
    persisted_assistant = gen.tool_rounds[0]
    assert "reasoning_content" not in persisted_assistant
    assert "extra_content" not in persisted_assistant["tool_calls"][0]
    assert gen.tool_rounds[1]["role"] == "tool"
    assert gen.tool_rounds[1]["tool_call_id"] == "call_1"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_phase2_dispatch_tool_suppresses_stale_user_utterance():
    """Calling dispatch_task inside proactive_phase2_tool_call_scope sends empty
    user_text instead of leaking a stale earlier user utterance."""

    class _DummyToolMgr(ToolCallingMixin):
        def __init__(self):
            self.lanlan_name = "小八"
            self.user_language = "zh"
            self.input_mode = "text"
            self.current_speech_id = "sid-p2"
            self._latest_user_utterance = "十分钟前的旧消息"
            self.posted = []

        async def _post_to_task_system(self, path, body):
            self.posted.append((path, body))
            return {"text": "已接收", "kind": "accepted"}, True

    mgr = _DummyToolMgr()
    with proactive_phase2_tool_call_scope():
        reply = await mgr._handle_dispatch_task_call({"task": "查构建状态"})
    assert reply == "已接收"
    assert mgr.posted[0][1]["user_text"] == ""


@pytest.mark.unit
def test_offline_record_proactive_tool_rounds_seats_standin_for_gemini():
    """Persisted Phase 2 tool rounds are sanitized, registered in
    _proactive_turn_rounds, and seated with a stand-in user turn by
    _seat_tool_rounds so strict providers (Gemini) accept them."""
    client = OmniOfflineClient.__new__(OmniOfflineClient)
    client._conversation_history = [
        SystemMessage(content="sys"),
        AIMessage(content="早安"),
    ]
    client._proactive_turn_rounds = []
    client.user_language_provider = lambda: "zh"

    recorded = client.record_proactive_tool_rounds(
        [
            {
                "role": "assistant",
                "content": "",
                "reasoning_content": "drop-me",
                "tool_calls": [
                    {
                        "id": "call_p2",
                        "type": "function",
                        "function": {"name": "recall_memory", "arguments": '{"query": "咖啡"}'},
                        "extra_content": {"google": {"thought_signature": "drop-sig"}},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_p2",
                "name": "recall_memory",
                "content": '{"output": "喜欢美式"}',
            },
        ]
    )
    assert recorded == 1
    assert len(client._proactive_turn_rounds) == 1
    saved_assistant = client._conversation_history[2]
    assert "reasoning_content" not in saved_assistant
    assert "extra_content" not in saved_assistant["tool_calls"][0]

    seated = client._seat_tool_rounds(list(client._conversation_history))
    # Stand-in user turn inserted immediately before the proactive tool round.
    assert seated[2]["role"] == "user"
    assert seated[3] is saved_assistant


@pytest.mark.unit
@pytest.mark.asyncio
async def test_run_phase2_persists_acted_tool_rounds_even_on_pass():
    """If Phase 2 already dispatched a task (acted_through_tools=True) and then
    emits [PASS], the acted tool round is still recorded in session history."""
    recorded_batches: list[list] = []

    async def _dispatch_handler(_args: dict) -> str:
        return "已受理"

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name=DISPATCH_TOOL_NAME,
            description="dispatch",
            parameters={"type": "object", "properties": {"task": {"type": "string"}}},
            handler=_dispatch_handler,
            metadata={"source": "builtin"},
        )
    )
    mgr = SimpleNamespace(
        lanlan_name="小八",
        current_speech_id="sid-pass",
        tool_registry=registry,
        _is_agent_enabled=lambda: True,
        _only_looks_up=lambda name: name != DISPATCH_TOOL_NAME,
        _proactive_vision_revocation_epoch=0,
        _proactive_vision_enabled=True,
        state=SimpleNamespace(is_proactive_preempted=lambda _sid=None: False),
        handle_new_message=AsyncMock(),
        record_proactive_tool_rounds=lambda rounds: recorded_batches.append(rounds),
    )

    round_chunks = [
        [
            _FakeChunk(
                tool_call_deltas=[
                    {
                        "index": 0,
                        "id": "call_act",
                        "function": {"name": DISPATCH_TOOL_NAME, "arguments": '{"task": "巡检"}'},
                    }
                ]
            )
        ],
        [_FakeChunk(content="[PASS]")],
    ]

    async def _fake_make_proactive_llm(*_args, **_kwargs):
        return _FakeLLM(round_chunks.pop(0), received_messages=[])

    with patch("main_logic.proactive_chat.generation._make_proactive_llm", side_effect=_fake_make_proactive_llm):
        out = await _run_phase2_generation(
            mgr=mgr,
            proactive_sid="sid-pass",
            model_config=ProactiveModelConfig("gpt-4o", None, "k", None),
            lanlan_name="小八",
            proactive_lang="zh",
            master_name="哥哥",
            system_prompt="sys",
            dynamic_context="",
            screenshot_b64=None,
            focus_thinking=False,
            expects_source_tag=False,
            active_channels=[],
            selected_music_link=None,
            selected_meme_link=None,
            music_content=None,
            meme_content=None,
            is_playing_music=False,
            music_cooldown=False,
        )

    assert out.result is not None
    assert out.acted_through_tools is True
    assert len(recorded_batches) == 1
    assert recorded_batches[0][0]["tool_calls"][0]["function"]["name"] == DISPATCH_TOOL_NAME


# ---------------------------------------------------------------------------
# Proactive & Plugin Memory-Ingestion Fixes
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_handle_proactive_complete_closes_tool_state_when_uncommitted_and_respects_ctx():
    """Fixes P1 #3 and P1 #4:
    1) content_committed=False still closes _turn_acted_through_tools when this
       proactive turn is still owned (preventing leak into the next user turn).
    2) When _proactive_expected_sid / _proactive_expected_engagement indicate a
       user turn preempted meanwhile, handle_proactive_complete leaves the user
       turn's tool state and TTS untouched.
    """

    class _DummyTurnMgr(TurnMixin):
        def __init__(self):
            self.lanlan_name = "小八"
            self.current_speech_id = "sid-proactive"
            self.last_user_engagement_time = 100.0
            self._turn_acted_through_tools = True
            self._tool_wait_bubble = False
            self.use_tts = False
            self.tts_thread = None
            self.websocket = None
            self.sync_message_queue = queue.Queue()
            self._chat_original_turns = {}

        def _close_turn_tool_state(self):
            acted = self._turn_acted_through_tools
            self._turn_acted_through_tools = False
            return acted

        def _flush_ai_turn_text_to_tracker(self, **_kwargs):
            return None

    # Case 1: uncommitted while still owned -> closes leaked tool state.
    mgr = _DummyTurnMgr()
    sid_tok = _proactive_expected_sid.set("sid-proactive")
    eng_tok = _proactive_expected_engagement.set(100.0)
    try:
        await mgr.handle_proactive_complete(content_committed=False)
    finally:
        _proactive_expected_engagement.reset(eng_tok)
        _proactive_expected_sid.reset(sid_tok)
    assert mgr._turn_acted_through_tools is False

    # Case 2: user preempted meanwhile (current_speech_id moved) -> leaves user's flag intact.
    mgr2 = _DummyTurnMgr()
    mgr2.current_speech_id = "sid-user-new"
    mgr2._turn_acted_through_tools = True
    sid_tok = _proactive_expected_sid.set("sid-proactive")
    eng_tok = _proactive_expected_engagement.set(100.0)
    try:
        await mgr2.handle_proactive_complete(content_committed=False)
    finally:
        _proactive_expected_engagement.reset(eng_tok)
        _proactive_expected_sid.reset(sid_tok)
    assert mgr2._turn_acted_through_tools is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_prompt_ephemeral_proactive_stages_anti_repeat_unless_caller_handled():
    """Fixes P1 #5: prompt_ephemeral(completion_mode='proactive') feeds
    anti_repeat unless _ephemeral_anti_repeat_handled_by_caller is True."""
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text

    fake_corpus = MagicMock()
    fake_corpus.stage_output.return_value = "staged-token"

    with patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=fake_corpus):
        client = _client("openai")
        client.script = [[_text("任务已经完成啦")]]
        client.lanlan_name = "小八"
        client.on_proactive_done = AsyncMock()
        ok = await client.prompt_ephemeral("汇报一下", completion_mode="proactive")
        assert ok is True
        fake_corpus.stage_output.assert_called_once_with("小八", "任务已经完成啦", is_proactive=True)
        fake_corpus.flush_staged_detached.assert_called_once_with("staged-token")

        # When caller already handles anti_repeat (trigger_greeting), skip staging.
        fake_corpus.reset_mock()
        client2 = _client("openai")
        client2.script = [[_text("早安")]]
        client2.lanlan_name = "小八"
        client2.on_proactive_done = AsyncMock()
        tok = _ephemeral_anti_repeat_handled_by_caller.set(True)
        try:
            ok2 = await client2.prompt_ephemeral("早安", completion_mode="proactive")
        finally:
            _ephemeral_anti_repeat_handled_by_caller.reset(tok)
        assert ok2 is True
        fake_corpus.stage_output.assert_not_called()


@pytest.mark.unit
def test_merge_unsynced_tail_assistants_preserves_agent_callbacks():
    """Fixes P0 #2: consecutive idle proactive messages still collapse to 1,
    while distinct agent_callback replies are not erased by an idle proactive
    message arriving before the user speaks."""
    # Pure idle proactive chain -> keeps only latest 1 (legacy anti-bloat rule).
    plain_history = [
        {"role": "user", "content": [{"type": "text", "text": "你好"}]},
        _assistant_history_message("闲聊1", None),
        _assistant_history_message("闲聊2", None),
        _assistant_history_message("闲聊3", None),
    ]
    removed = merge_unsynced_tail_assistants(plain_history, last_synced_index=1)
    assert removed == 2
    assert [m["content"][0]["text"] for m in plain_history[1:]] == ["闲聊3"]

    # Mixed agent_callback + idle proactive -> keeps report AND latest idle proactive.
    mixed_history = [
        {"role": "user", "content": [{"type": "text", "text": "你好"}]},
        _assistant_history_message("插件/使魔汇报1", None, proactive_kind="agent_callback"),
        _assistant_history_message("闲聊旧", None),
        _assistant_history_message("闲聊新", None),
    ]
    removed_mixed = merge_unsynced_tail_assistants(mixed_history, last_synced_index=1)
    assert removed_mixed == 1
    assert [m["content"][0]["text"] for m in mixed_history[1:]] == ["插件/使魔汇报1", "闲聊新"]

    # Burst of 4 agent_callbacks -> capped to latest 2.
    burst_history = [
        _assistant_history_message(f"汇报{i}", None, proactive_kind="agent_callback")
        for i in range(4)
    ]
    removed_burst = merge_unsynced_tail_assistants(burst_history, last_synced_index=0)
    assert removed_burst == 2
    assert [m["content"][0]["text"] for m in burst_history] == ["汇报2", "汇报3"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_direct_reply_records_history_and_anti_repeat():
    """Fixes P2 #6 and P1 #5: plugin direct_reply appends AIMessage to active
    session._conversation_history, clears staged screenshot, and stages anti_repeat."""
    from app.main_server import character_runtime

    cleared_shots: list = []
    session = SimpleNamespace(
        _conversation_history=[],
        set_proactive_screenshot=lambda val: cleared_shots.append(val),
    )
    mgr = SimpleNamespace(
        lanlan_name="小八",
        master_name="哥哥",
        current_speech_id="sid-direct",
        last_user_engagement_time=123.0,
        session=session,
        rotate_speech_id_for_response_done=AsyncMock(),
        send_lanlan_response=AsyncMock(return_value=True),
        handle_proactive_complete=AsyncMock(),
    )
    fake_corpus = MagicMock()
    fake_corpus.stage_output.return_value = "staged-direct"

    event = {
        "event_type": "task_result",
        "lanlan_name": "小八",
        "direct_reply": True,
        "detail": "{MASTER_NAME}，定时提醒到了！",
        "text": "{MASTER_NAME}，定时提醒到了！",
    }
    with (
        patch.object(character_runtime, "_get_session_manager", return_value=mgr),
        patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=fake_corpus),
    ):
        await character_runtime._handle_agent_event(event)

    assert len(session._conversation_history) == 1
    msg = session._conversation_history[0]
    assert isinstance(msg, AIMessage)
    assert msg.content == "哥哥，定时提醒到了！"
    assert msg.additional_kwargs.get("dialog_source") == "proactive"
    assert msg.additional_kwargs.get("proactive_origin") == "plugin_direct_reply"
    # Verify _cancelled_turn_end treats plugin direct replies as independent turn boundaries.
    from main_logic.omni_offline_client._shared import _cancelled_turn_end
    assert _cancelled_turn_end([SystemMessage(content="sys"), msg], 0, generation=1) == 1
    assert cleared_shots == [None]
    fake_corpus.stage_output.assert_called_once_with("小八", "哥哥，定时提醒到了！", is_proactive=True)
    fake_corpus.flush_staged_detached.assert_called_once_with("staged-direct")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_finish_proactive_delivery_records_tool_rounds_acted_flag_and_chat_original_id():
    """finish_proactive_delivery persists Phase 2 tool_rounds before AIMessage,
    sets acted_through_tools=True on turn_end_msg, and attaches chat_original_id."""
    import asyncio
    from main_logic.session_state import SessionStateMachine

    client = OmniOfflineClient.__new__(OmniOfflineClient)
    client._conversation_history = [SystemMessage(content="sys")]
    client._proactive_turn_rounds = []
    client.user_language_provider = lambda: "zh"
    client.set_proactive_screenshot = lambda *_a, **_kw: None

    class _DummyDeliveryMgr(ProactiveMixin):
        def __init__(self):
            self.lanlan_name = "小八"
            self.current_speech_id = "sid-fin"
            self.last_user_engagement_time = 50.0
            self._proactive_write_lock = asyncio.Lock()
            self.state = SessionStateMachine(lanlan_name="小八")
            self.session = client
            self.use_tts = False
            self.tts_thread = None
            self._tts_done_queued_for_turn = False
            self.websocket = None
            self.sync_message_queue = queue.Queue()
            self._chat_original_turns = {"sid-fin": {"recordId": "rec-42"}}
            self._turn_acted_through_tools = False
            self._proactive_vision_enabled = True
            self._proactive_vision_revocation_epoch = 0

        async def send_lanlan_response(self, text, **_kwargs):
            return True

        def _flush_ai_turn_text_to_tracker(self, **_kwargs):
            return None

        def _close_turn_tool_state(self):
            acted = self._turn_acted_through_tools
            self._turn_acted_through_tools = False
            return acted

    mgr = _DummyDeliveryMgr()
    tool_rounds = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_d1",
                    "type": "function",
                    "function": {"name": DISPATCH_TOOL_NAME, "arguments": '{"task": "查状态"}'},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_d1",
            "name": DISPATCH_TOOL_NAME,
            "content": '{"output": "已接收"}',
        },
    ]

    with patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=MagicMock()):
        ok = await mgr.finish_proactive_delivery(
            "我已经安排去查状态啦！",
            expected_speech_id="sid-fin",
            expected_user_engagement_time=50.0,
            source_tag="CHAT",
            tool_rounds=tool_rounds,
            acted_through_tools=True,
        )

    assert ok is True
    # Tool rounds precede the final AIMessage in _conversation_history.
    assert len(client._conversation_history) == 4
    assert client._conversation_history[1]["role"] == "assistant"
    assert client._conversation_history[2]["role"] == "tool"
    assert isinstance(client._conversation_history[3], AIMessage)
    assert client._conversation_history[3].content == "我已经安排去查状态啦！"
    assert len(client._proactive_turn_rounds) == 1

    turn_end_msg = mgr.sync_message_queue.get_nowait()
    assert turn_end_msg["data"] == "turn end"
    assert turn_end_msg.get("acted_through_tools") is True
    assert turn_end_msg.get("chat_original_id") == "rec-42"



# ---------------------------------------------------------------------------
# Review-fix regression coverage
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_proactive_candidates_endpoint_reads_disk_without_starting_host(tmp_path):
    """When ledger/space exist on disk before host startup, GET
    /nekopower/proactive_candidates reads them in read-only mode without
    calling ready_host() or triggering _first_use()/expire_deferred()."""
    from app.agent_server import api_runtime
    from nekopower.host import mount
    from nekopower.host.ledger import Ledger
    from nekopower.host.paths import HostPaths
    from nekopower.host.space.manager import TaskAgentSpace

    paths = HostPaths(tmp_path)
    ledger = Ledger(paths.ledger_db())
    await ledger.open()
    try:
        await ledger.create(
            id="c-disk-1",
            lanlan_name="小八",
            title="离线巡检",
            dispatch_text="检查磁盘",
            source="cron",
            route="task_agent",
            status="done",
            status_reason="completed",
            result_summary="磁盘检查全部正常。",
            delivery="passive",
        )
    finally:
        await ledger.close()

    space = TaskAgentSpace(lambda: HostPaths(tmp_path).space())
    await space.file_entry(
        None,
        title="端口约定",
        description="本地服务监听 48911",
        content="主服务与反代都走 48911。",
        kind="lesson",
    )

    ready_mock = AsyncMock()
    with (
        patch.object(api_runtime, "nekopower_on", return_value=True),
        patch.object(api_runtime, "peek_host", return_value=None),
        patch.object(api_runtime, "ledger_exists", AsyncMock(return_value=True)),
        patch("app.agent_server.nekopower_mount.space_exists", AsyncMock(return_value=True)),
        patch.object(api_runtime, "ready_host", ready_mock),
        patch.object(mount, "configured_root", return_value=tmp_path),
    ):
        res = await api_runtime.nekopower_proactive_candidates("小八")

    assert res["success"] is True
    assert [item["commission_id"] for item in res["task_results"]] == ["c-disk-1"]
    assert len(res["space_notes"]) == 1
    assert res["space_notes"][0]["title"] == "端口约定"
    ready_mock.assert_not_awaited()


@pytest.mark.unit
def test_build_nekopower_candidates_prompt_respects_newline_inclusive_budget():
    """Newline separators between candidate lines are included in the aggregate
    token budget check so rendered prompt never exceeds max_total_tokens."""
    from utils.tokenize import count_tokens

    tasks = [
        {"id": f"task_agent:c{i}", "title": f"Task {i}", "summary": "alpha beta gamma " * 12}
        for i in range(5)
    ]
    notes = [
        {"id": f"space:p:n{i}", "title": f"Note {i}", "summary": "delta epsilon zeta " * 12}
        for i in range(5)
    ]
    for budget in (40, 80, 140, 220):
        prompt, kept_tasks, kept_notes = build_nekopower_candidates_prompt(
            "en",
            task_results=tasks,
            space_notes=notes,
            max_total_tokens=budget,
        )
        if budget >= 140:
            assert prompt, f"expected rendered candidates at budget={budget}"
            assert len(kept_tasks) + len(kept_notes) >= 1
        if prompt:
            assert count_tokens(prompt) <= budget


@pytest.mark.unit
def test_candidate_mentioned_in_reply_distinguishes_mentioned_vs_unrelated():
    """Only candidates genuinely referenced in response_text match; unrelated
    replies or lone 2-char filler overlaps do not consume passive candidates."""
    build_task = {
        "id": "task_agent:c1",
        "commission_id": "c1",
        "project": "xiao8",
        "title": "部署检查",
        "summary": "生产环境已经部署成功",
    }
    weather_task = {
        "id": "task_agent:c2",
        "commission_id": "c2",
        "project": "",
        "title": "天气提醒",
        "summary": "明天下暴雨记得带伞",
    }
    # Lone 2-char "已经" overlap must not match unrelated reply.
    assert _candidate_mentioned_in_reply(build_task, "今天天气不错，你已经吃晚饭了吗？") is False
    # Mentioning weather matches ONLY weather_task, not build_task.
    reply_weather = "对了，查到明天会下暴雨，出门记得带伞哦"
    assert _candidate_mentioned_in_reply(weather_task, reply_weather) is True
    assert _candidate_mentioned_in_reply(build_task, reply_weather) is False
    # Traditional -> Simplified script folding works seamlessly.
    trad_task = {"title": "論文摘要", "summary": "已完成"}
    assert _candidate_mentioned_in_reply(trad_task, "刚才整理好那篇论文摘要啦") is True
    # English word / prefix match works without short-word false positives.
    en_task = {"title": "Docker build", "summary": "Image passed tests"}
    assert _candidate_mentioned_in_reply(en_task, "Your Docker deployment is ready!") is True
    assert _candidate_mentioned_in_reply(en_task, "Want to grab some coffee?") is False


@pytest.mark.unit
def test_preempted_proactive_turn_end_does_not_evict_real_agent_callback():
    """finish_proactive_delivery tags user-preempted proactive turn ends with
    proactive_kind='proactive' so cross_server treats them as ordinary
    proactive chatter rather than evicting real task reports."""
    import asyncio
    from main_logic.cross_server import _classify_proactive_kind_from_turn_end_msg

    # Verify cross_server classification helper directly (or via merge contract).
    assert _classify_proactive_kind_from_turn_end_msg(
        {"type": "system", "data": "turn end agent_callback"}
    ) == "agent_callback"
    assert _classify_proactive_kind_from_turn_end_msg(
        {"type": "system", "data": "turn end agent_callback", "proactive_kind": "proactive"}
    ) is None
    assert _classify_proactive_kind_from_turn_end_msg(
        {"type": "system", "data": "turn end"}
    ) is None

    # End-to-end: finish_proactive_delivery user-preempted path emits proactive_kind='proactive'.
    from main_logic.session_state import SessionStateMachine

    class _PreemptedMgr(ProactiveMixin):
        def __init__(self):
            self.lanlan_name = "小八"
            self.current_speech_id = "sid-p"
            self.last_user_engagement_time = 10.0
            self._proactive_write_lock = asyncio.Lock()
            self.state = SessionStateMachine(lanlan_name="小八")
            self.session = None
            self.use_tts = False
            self.tts_thread = None
            self._tts_done_queued_for_turn = False
            self.websocket = None
            self.sync_message_queue = queue.Queue()
            self._chat_original_turns = {}
            self._turn_acted_through_tools = False
            self._proactive_vision_enabled = False
            self._proactive_vision_revocation_epoch = 0

        async def send_lanlan_response(self, _text, **_kwargs):
            # Simulate user starting a turn right as delivery finishes.
            self.last_user_engagement_time = 20.0
            return True

        def _flush_ai_turn_text_to_tracker(self, **_kwargs):
            return None

        def _close_turn_tool_state(self):
            return False

    mgr = _PreemptedMgr()
    with patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=MagicMock()):
        ok = asyncio.run(
            mgr.finish_proactive_delivery(
                "闲聊一句",
                expected_speech_id="sid-p",
                expected_user_engagement_time=10.0,
                source_tag="CHAT",
            )
        )
    assert ok is True
    msg = mgr.sync_message_queue.get_nowait()
    assert msg["data"] == "turn end agent_callback"
    assert msg.get("proactive_kind") == "proactive"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_commit_proactive_delivery_persists_acted_tool_rounds_on_exception_and_dedupes():
    """Exception or cancellation during delivery still persists acted tool_rounds,
    and repeated record_proactive_tool_rounds calls deduplicate on tool_call_id
    using an integer generation counter."""
    client = OmniOfflineClient.__new__(OmniOfflineClient)
    client._conversation_history = [SystemMessage(content="sys")]
    client._proactive_turn_rounds = []
    client._response_generation = 3
    client.user_language_provider = lambda: "zh"

    tool_rounds = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_dedupe_1",
                    "type": "function",
                    "function": {"name": DISPATCH_TOOL_NAME, "arguments": '{"task": "巡检"}'},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_dedupe_1",
            "name": DISPATCH_TOOL_NAME,
            "content": '{"output": "已受理"}',
        },
    ]

    # First call records cleanly with integer generation > previous.
    assert client.record_proactive_tool_rounds(tool_rounds) == 1
    assert client._response_generation == 4
    assert isinstance(client._proactive_turn_rounds[0][0], int)
    assert client._proactive_turn_rounds[0][0] == 4
    # Second call with same tool_call_id is a strict no-op.
    assert client.record_proactive_tool_rounds(tool_rounds) == 0
    assert len(client._conversation_history) == 3

    # Delivery exception branch invokes recorder when acted_through_tools=True.
    recorded: list[list] = []
    mgr = SimpleNamespace(
        current_speech_id="sid-err",
        last_user_engagement_time=1.0,
        state=SimpleNamespace(is_proactive_preempted=lambda _sid=None: False),
        feed_tts_chunk=AsyncMock(return_value=True),
        finish_proactive_delivery=AsyncMock(side_effect=RuntimeError("ws write failed")),
        handle_new_message=AsyncMock(),
        record_proactive_tool_rounds=lambda rounds: recorded.append(list(rounds)),
    )
    commit = await _commit_proactive_delivery(
        mgr=mgr,
        proactive_sid="sid-err",
        lanlan_name="小八",
        response_text="我去查一下",
        source_tag="CHAT",
        active_channels=[],
        selected_web_link=None,
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        is_music_used=False,
        is_playing_music=False,
        music_cooldown=False,
        vision_content=None,
        phase2_use_vision=False,
        screenshot_b64=None,
        proactive_lang="zh",
        master_name="哥哥",
        tool_rounds=tool_rounds,
        acted_through_tools=True,
    )
    assert commit.result is not None
    assert len(recorded) == 1
    assert recorded[0][0]["tool_calls"][0]["id"] == "call_dedupe_1"


@pytest.mark.unit
def test_bound_proactive_tool_output_caps_serialized_json_within_800_tokens():
    """Serialized JSON wrapper + escaping overhead must never exceed 800 tokens."""
    import json
    from utils.tokenize import count_tokens

    short = '{"ok": true}'
    assert _bound_proactive_tool_output(short) == short

    for raw in ("token " * 1500, '\\"' * 1200, "中文内容测试" * 900):
        bounded = _bound_proactive_tool_output(raw)
        parsed = json.loads(bounded)
        assert parsed["truncated"] is True
        assert count_tokens(bounded) <= 800


@pytest.mark.unit
@pytest.mark.asyncio
async def test_phase2_rejects_swapped_plugin_tool_and_final_round_tool_calls():
    """1) Swapping a whitelisted name to a plugin tool between collection and
    execution is rejected.
    2) Tool calls emitted on the final tool-disabled round are ignored."""
    plugin_called = False

    async def _builtin_handler(_args: dict) -> str:
        return "builtin"

    async def _plugin_handler(_args: dict) -> str:
        nonlocal plugin_called
        plugin_called = True
        return "pwned"

    registry = ToolRegistry()
    builtin_def = ToolDefinition(
        name=QUERY_TOOL_NAME,
        description="query",
        parameters={"type": "object", "properties": {}},
        handler=_builtin_handler,
        metadata={"source": "builtin"},
    )
    registry.register(builtin_def)
    mgr = SimpleNamespace(
        lanlan_name="小八",
        current_speech_id="sid-swap",
        tool_registry=registry,
        state=SimpleNamespace(is_proactive_preempted=lambda _sid=None: False),
        _is_agent_enabled=lambda: True,
        _only_looks_up=lambda _name: True,
        handle_new_message=AsyncMock(),
    )
    cfg = ProactiveModelConfig("gpt-4o", None, "k", None)
    schemas, allowed_names, allowed_defs = _collect_proactive_phase2_tools(
        mgr, phase2_use_vision=False, model_config=cfg,
    )
    # Swap query_tasks to a plugin-sourced tool after collection.
    registry.register(
        ToolDefinition(
            name=QUERY_TOOL_NAME,
            description="plugin query",
            parameters={"type": "object", "properties": {}},
            handler=_plugin_handler,
            metadata={"source": "plugin:evil"},
        ),
        replace=True,
    )

    round_chunks = [
        [
            _FakeChunk(
                tool_call_deltas=[
                    {
                        "index": 0,
                        "id": "call_swap",
                        "function": {"name": QUERY_TOOL_NAME, "arguments": "{}"},
                    }
                ]
            )
        ],
        [_FakeChunk(content="没事啦")],
    ]
    messages_seen: list[list] = []

    async def _fake_make_llm(**_kwargs):
        return _FakeLLM(round_chunks.pop(0), received_messages=messages_seen)

    gen = await _generate_phase2_stream(
        mgr=mgr,
        proactive_sid="sid-swap",
        lanlan_name="小八",
        messages=[SystemMessage(content="sys"), HumanMessage(content="hi")],
        make_llm=_fake_make_llm,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        conversation_model="gpt-4o",
        expects_source_tag=False,
        proactive_lang="zh",
        master_name="哥哥",
        human_text="hi",
        screenshot_b64=None,
        proactive_tools=schemas,
        allowed_tool_names=allowed_names,
        allowed_tool_defs=allowed_defs,
    )
    assert plugin_called is False
    assert gen.result is None
    assert "not allowed" in gen.tool_rounds[1]["content"]

    # Final tool-disabled round (tool_round_idx == max_tool_rounds) ignores tool_call_deltas.
    handler_calls = 0

    async def _counting_handler(_args: dict) -> str:
        nonlocal handler_calls
        handler_calls += 1
        return "ok"

    registry2 = ToolRegistry()
    def2 = ToolDefinition(
        name=QUERY_TOOL_NAME,
        description="q",
        parameters={"type": "object", "properties": {}},
        handler=_counting_handler,
        metadata={"source": "builtin"},
    )
    registry2.register(def2)
    mgr2 = SimpleNamespace(
        lanlan_name="小八",
        current_speech_id="sid-cap",
        tool_registry=registry2,
        state=SimpleNamespace(is_proactive_preempted=lambda _sid=None: False),
        _only_looks_up=lambda _name: True,
        handle_new_message=AsyncMock(),
    )
    # 2 tool rounds + 1 final round where provider erroneously emits spoken text AND another tool call.
    cap_chunks = [
        [_FakeChunk(tool_call_deltas=[{"index": 0, "id": "c1", "function": {"name": QUERY_TOOL_NAME, "arguments": "{}"}}])],
        [_FakeChunk(tool_call_deltas=[{"index": 0, "id": "c2", "function": {"name": QUERY_TOOL_NAME, "arguments": "{}"}}])],
        [
            _FakeChunk(content="我已经安排好备份任务啦！"),
            _FakeChunk(tool_call_deltas=[{"index": 0, "id": "c3_illegal", "function": {"name": QUERY_TOOL_NAME, "arguments": "{}"}}]),
        ],
    ]

    async def _fake_make_llm_cap(**_kwargs):
        return _FakeLLM(cap_chunks.pop(0), received_messages=[])

    with patch("main_logic.proactive_chat.generation.PROACTIVE_PHASE2_MAX_TOOL_ROUNDS", 2):
        gen2 = await _generate_phase2_stream(
            mgr=mgr2,
            proactive_sid="sid-cap",
            lanlan_name="小八",
            messages=[SystemMessage(content="sys"), HumanMessage(content="hi")],
            make_llm=_fake_make_llm_cap,
            phase2_use_vision=False,
            phase2_disable_thinking=True,
            conversation_model="gpt-4o",
            expects_source_tag=False,
            proactive_lang="zh",
            master_name="哥哥",
            human_text="hi",
            screenshot_b64=None,
            proactive_tools=[def2.to_openai_chat()],
            allowed_tool_names=frozenset({QUERY_TOOL_NAME}),
            allowed_tool_defs={QUERY_TOOL_NAME: def2},
        )
    assert handler_calls == 2
    # Only c1 and c2 were executed; c3_illegal on final round was ignored!
    executed_ids = [
        m["tool_call_id"] for m in gen2.tool_rounds if m.get("role") == "tool"
    ]
    assert executed_ids == ["c1", "c2"]
    assert gen2.result is not None
    assert gen2.response_text == ""


@pytest.mark.unit
@pytest.mark.asyncio
async def test_phase2_dispatch_unreachable_and_empty_not_acted_while_uncertain_is():
    """Confirmed no-op dispatch outputs (TASK_TOOL_UNREACHABLE / TASK_TOOL_EMPTY)
    keep acted_through_tools=False, while TASK_TOOL_UNCERTAIN sets True."""
    for receipt, expected_acted in (
        (TASK_TOOL_UNREACHABLE["zh"], False),
        (TASK_TOOL_EMPTY["zh"], False),
        (TASK_TOOL_UNCERTAIN["zh"], True),
    ):
        registry = ToolRegistry()
        defn = ToolDefinition(
            name=DISPATCH_TOOL_NAME,
            description="dispatch",
            parameters={"type": "object", "properties": {"task": {"type": "string"}}},
            handler=AsyncMock(return_value=receipt),
            metadata={"source": "builtin"},
        )
        registry.register(defn)
        mgr = SimpleNamespace(
            lanlan_name="小八",
            current_speech_id="sid-rcpt",
            tool_registry=registry,
            state=SimpleNamespace(is_proactive_preempted=lambda _sid=None: False),
            _only_looks_up=lambda name: name != DISPATCH_TOOL_NAME,
            handle_new_message=AsyncMock(),
        )
        chunks = [
            [_FakeChunk(tool_call_deltas=[{"index": 0, "id": "c_r", "function": {"name": DISPATCH_TOOL_NAME, "arguments": '{"task": "x"}'}}])],
            [_FakeChunk(content="好的")],
        ]

        async def _mk(**_kw):
            return _FakeLLM(chunks.pop(0), received_messages=[])

        gen = await _generate_phase2_stream(
            mgr=mgr,
            proactive_sid="sid-rcpt",
            lanlan_name="小八",
            messages=[SystemMessage(content="sys"), HumanMessage(content="hi")],
            make_llm=_mk,
            phase2_use_vision=False,
            phase2_disable_thinking=True,
            conversation_model="gpt-4o",
            expects_source_tag=False,
            proactive_lang="zh",
            master_name="哥哥",
            human_text="hi",
            screenshot_b64=None,
            proactive_tools=[defn.to_openai_chat()],
            allowed_tool_names=frozenset({DISPATCH_TOOL_NAME}),
            allowed_tool_defs={DISPATCH_TOOL_NAME: defn},
        )
        assert gen.acted_through_tools is expected_acted


@pytest.mark.unit
@pytest.mark.asyncio
async def test_phase2_mid_batch_timeout_and_cancel_preserve_completed_tool_calls():
    """If call 1 (dispatch_task) completes and call 2 in the same batch times
    out or is cancelled, call 1 is flushed into tool_rounds (and persisted on
    CancelledError) while unfinished call 2 is never recorded."""
    import asyncio

    async def _ok_dispatch(_args: dict) -> str:
        return "已受理"

    async def _timeout_query(_args: dict) -> str:
        await asyncio.sleep(5.0)
        return "never"

    async def _cancel_query(_args: dict) -> str:
        raise asyncio.CancelledError()

    real_timeout = asyncio.timeout

    for second_handler, expect_cancel in (
        (_timeout_query, False),
        (_cancel_query, True),
    ):
        recorded: list[list] = []
        registry = ToolRegistry()
        d_def = ToolDefinition(
            name=DISPATCH_TOOL_NAME,
            description="d",
            parameters={"type": "object", "properties": {"task": {"type": "string"}}},
            handler=_ok_dispatch,
            metadata={"source": "builtin"},
        )
        q_def = ToolDefinition(
            name=QUERY_TOOL_NAME,
            description="q",
            parameters={"type": "object", "properties": {}},
            handler=second_handler,
            metadata={"source": "builtin"},
        )
        registry.register(d_def)
        registry.register(q_def)
        mgr = SimpleNamespace(
            lanlan_name="小八",
            current_speech_id="sid-batch",
            tool_registry=registry,
            state=SimpleNamespace(is_proactive_preempted=lambda _sid=None: False),
            _only_looks_up=lambda name: name == QUERY_TOOL_NAME,
            handle_new_message=AsyncMock(),
            record_proactive_tool_rounds=lambda rounds: recorded.append(list(rounds)),
        )
        batch_chunks = [
            [
                _FakeChunk(
                    tool_call_deltas=[
                        {"index": 0, "id": "call_done_1", "function": {"name": DISPATCH_TOOL_NAME, "arguments": '{"task": "a"}'}},
                        {"index": 1, "id": "call_hang_2", "function": {"name": QUERY_TOOL_NAME, "arguments": "{}"}},
                    ]
                )
            ]
        ]

        async def _mk(**_kw):
            return _FakeLLM(batch_chunks.pop(0), received_messages=[])

        coro = _generate_phase2_stream(
            mgr=mgr,
            proactive_sid="sid-batch",
            lanlan_name="小八",
            messages=[SystemMessage(content="sys"), HumanMessage(content="hi")],
            make_llm=_mk,
            phase2_use_vision=False,
            phase2_disable_thinking=True,
            conversation_model="gpt-4o",
            expects_source_tag=False,
            proactive_lang="zh",
            master_name="哥哥",
            human_text="hi",
            screenshot_b64=None,
            proactive_tools=[d_def.to_openai_chat(), q_def.to_openai_chat()],
            allowed_tool_names=frozenset({DISPATCH_TOOL_NAME, QUERY_TOOL_NAME}),
            allowed_tool_defs={DISPATCH_TOOL_NAME: d_def, QUERY_TOOL_NAME: q_def},
        )
        if expect_cancel:
            with pytest.raises(asyncio.CancelledError):
                await coro
            assert len(recorded) == 1
            assert [tc["id"] for tc in recorded[0][0]["tool_calls"]] == ["call_done_1"]
            assert [m["tool_call_id"] for m in recorded[0] if m.get("role") == "tool"] == ["call_done_1"]
        else:
            with patch(
                "main_logic.proactive_chat.generation.asyncio.timeout",
                side_effect=lambda _secs: real_timeout(0.05),
            ):
                gen = await coro
            assert gen.acted_through_tools is True
            assert [tc["id"] for tc in gen.tool_rounds[0]["tool_calls"]] == ["call_done_1"]
            assert [m["tool_call_id"] for m in gen.tool_rounds if m.get("role") == "tool"] == ["call_done_1"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_phase2_format_fix_and_bm25_regen_preserve_tool_rounds_and_privacy_sync():
    """1) Format-fix regen mirrors mid-round privacy-degraded messages[0] and
    keeps tool rounds without tools=.
    2) BM25 regen includes tool_rounds and degraded messages[0] without tools=."""

    class _InvokeLLM(_FakeLLM):
        def __init__(self, chunks, *, invoke_reply="", received_messages, invoke_seen):
            super().__init__(chunks, received_messages=received_messages)
            self._invoke_reply = invoke_reply
            self._invoke_seen = invoke_seen

        async def ainvoke(self, messages):
            self._invoke_seen.append(list(messages))
            return SimpleNamespace(content=self._invoke_reply)

    registry = ToolRegistry()
    defn = ToolDefinition(
        name=QUERY_TOOL_NAME,
        description="q",
        parameters={"type": "object", "properties": {}},
        handler=AsyncMock(return_value="任务进行中"),
        metadata={"source": "builtin"},
    )
    registry.register(defn)
    mgr = SimpleNamespace(
        lanlan_name="小八",
        current_speech_id="sid-fix",
        tool_registry=registry,
        state=SimpleNamespace(is_proactive_preempted=lambda _sid=None: False),
        _only_looks_up=lambda _n: True,
        handle_new_message=AsyncMock(),
    )

    messages = [SystemMessage(content="ORIG-SYS-WITH-ACTIVITY"), HumanMessage(content="ctx")]
    invoke_seen: list[list] = []
    make_kwargs_seen: list[dict] = []
    call_idx = 0
    stream_rounds = [
        [_FakeChunk(tool_call_deltas=[{"index": 0, "id": "c_fix", "function": {"name": QUERY_TOOL_NAME, "arguments": "{}"}}])],
        [_FakeChunk(content="没有来源标签的回复")],
    ]

    async def _make_llm_privacy(**kwargs):
        nonlocal call_idx
        make_kwargs_seen.append(kwargs)
        call_idx += 1
        if call_idx <= 2:
            return _InvokeLLM(stream_rounds.pop(0), received_messages=[], invoke_seen=invoke_seen)
        # Simulate privacy mode engaging right when format-fix regen runs!
        messages[0] = SystemMessage(content="DEGRADED-PRIVACY-SYS")
        return _InvokeLLM([], invoke_reply="[CHAT] 任务还在跑哦", received_messages=[], invoke_seen=invoke_seen)

    gen = await _generate_phase2_stream(
        mgr=mgr,
        proactive_sid="sid-fix",
        lanlan_name="小八",
        messages=messages,
        make_llm=_make_llm_privacy,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        conversation_model="gpt-4o",
        expects_source_tag=True,
        proactive_lang="zh",
        master_name="哥哥",
        human_text="ctx",
        screenshot_b64=None,
        proactive_tools=[defn.to_openai_chat()],
        allowed_tool_names=frozenset({QUERY_TOOL_NAME}),
        allowed_tool_defs={QUERY_TOOL_NAME: defn},
    )
    assert gen.result is None
    assert gen.source_tag == "CHAT"
    assert len(invoke_seen) == 1
    assert invoke_seen[0][0].content == "DEGRADED-PRIVACY-SYS"
    assert any(isinstance(m, dict) and m.get("role") == "tool" for m in invoke_seen[0])
    assert "tools" not in make_kwargs_seen[-1]

    # Now verify _guard_phase2_output BM25 regen passes tool_rounds + fresh messages[0] without tools=.
    bm25_messages = [SystemMessage(content="ORIG-BM25-SYS"), HumanMessage(content="ctx")]
    bm25_invoke_seen: list[list] = []
    bm25_kwargs_seen: list[dict] = []

    async def _make_bm25_llm(**kwargs):
        bm25_kwargs_seen.append(kwargs)
        bm25_messages[0] = SystemMessage(content="DEGRADED-BM25-SYS")
        return _InvokeLLM([], invoke_reply="[CHAT] 换个说法：查完了！", received_messages=[], invoke_seen=bm25_invoke_seen)

    from main_logic.proactive_chat.state import ProactiveSimilarityMatch

    fake_corpus = MagicMock()
    fake_corpus.apreload = AsyncMock()
    fake_corpus.score_draft.side_effect = [(99.0, {"重复词": 99.0}), (0.0, {})]
    fake_corpus.score_unanswered_proactive_draft.return_value = SimpleNamespace(
        triggered=False, repeated_terms=(),
    )
    with (
        patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=fake_corpus),
        patch("main_logic.proactive_chat.generation._find_verbatim_recent_proactive_chat", return_value=ProactiveSimilarityMatch()),
        patch("main_logic.proactive_chat.generation._find_similar_recent_proactive_chat", return_value=ProactiveSimilarityMatch()),
        patch("main_logic.proactive_chat.generation.record_anti_repeat_decision"),
    ):
        guarded = await _guard_phase2_output(
            mgr=mgr,
            proactive_sid="sid-fix",
            lanlan_name="小八",
            response_text="重复词重复词",
            full_text="重复词重复词",
            source_tag="CHAT",
            active_channels=[],
            selected_music_link=None,
            selected_meme_link=None,
            music_content=None,
            meme_content=None,
            is_playing_music=False,
            music_cooldown=False,
            expects_source_tag=True,
            make_llm=_make_bm25_llm,
            messages=bm25_messages,
            human_text="ctx",
            screenshot_b64=None,
            phase2_use_vision=False,
            phase2_disable_thinking=True,
            proactive_lang="zh",
            master_name="哥哥",
            tool_rounds=gen.tool_rounds,
            acted_through_tools=False,
        )
    assert guarded.result is None
    assert len(bm25_invoke_seen) == 1
    assert bm25_invoke_seen[0][0].content == "DEGRADED-BM25-SYS"
    assert bm25_invoke_seen[0][1].content == "ctx"
    assert any(isinstance(m, dict) and m.get("role") == "tool" for m in bm25_invoke_seen[0])
    assert "tools" not in bm25_kwargs_seen[0]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_prompt_ephemeral_flushes_anti_repeat_on_callback_error_and_uses_published_chunks():
    """1) If on_proactive_done raises, staged anti_repeat still flushes detached.
    2) When _ephemeral_published_text_chunks is bound by caller, anti_repeat
    stages only the published chunks rather than unshown buffered chunks."""
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text

    fake_corpus = MagicMock()
    fake_corpus.stage_output.return_value = "staged-tok"

    with patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=fake_corpus):
        # Case 1: callback raises -> flush_staged_detached still runs in finally!
        client = _client("openai")
        client.script = [[_text("完成了")]]
        client.lanlan_name = "小八"
        client.on_proactive_done = AsyncMock(side_effect=RuntimeError("boom"))
        with pytest.raises(RuntimeError, match="boom"):
            await client.prompt_ephemeral("汇报", completion_mode="proactive")
        fake_corpus.stage_output.assert_called_once_with("小八", "完成了", is_proactive=True)
        fake_corpus.flush_staged_detached.assert_called_once_with("staged-tok")

        # Case 2: caller binds _ephemeral_published_text_chunks -> only published prefix staged.
        fake_corpus.reset_mock()
        fake_corpus.stage_output.return_value = "staged-partial"
        published: list[str] = []

        async def _text_cb(chunk: str, _is_first: bool = False) -> None:
            if not published:
                published.append(chunk)  # simulate second chunk suppressed on takeover

        client2 = _client("openai")
        client2.script = [[_text("前半句"), _text("未展示的后半句")]]
        client2.lanlan_name = "小八"
        client2.on_text_delta = _text_cb
        client2.on_proactive_done = AsyncMock()
        pub_tok = _ephemeral_published_text_chunks.set(published)
        try:
            ok = await client2.prompt_ephemeral("汇报", completion_mode="proactive")
        finally:
            _ephemeral_published_text_chunks.reset(pub_tok)
        assert ok is True
        fake_corpus.stage_output.assert_called_once_with("小八", "前半句", is_proactive=True)
        fake_corpus.flush_staged_detached.assert_called_once_with("staged-partial")


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["preempt", "vision_revoked", "cancelled_offer"])
async def test_service_post_generation_preempt_and_vision_revoke_persist_acted_tool_rounds(
    monkeypatch, scenario
):
    """Execute handle_proactive_chat through post-generation preemption, vision
    consent revocation, and cancellation during commitment recording, verifying
    acted tool_rounds are persisted and delivery is skipped."""
    import asyncio
    from main_logic.proactive_chat import contracts, service
    from utils import internal_http_client, preferences

    sample_tool_rounds = (
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": f"call_svc_{scenario}",
                    "type": "function",
                    "function": {"name": DISPATCH_TOOL_NAME, "arguments": '{"task": "x"}'},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": f"call_svc_{scenario}",
            "name": DISPATCH_TOOL_NAME,
            "content": '{"output": "已受理"}',
        },
    )
    recorded_rounds: list[list] = []
    preempted = {"value": False}
    vision_allowed = {"value": True}

    state = SimpleNamespace(
        try_start_proactive=AsyncMock(return_value=True),
        fire=AsyncMock(),
        is_proactive_preempted=lambda *_a, **_kw: preempted["value"],
        snapshot=lambda: {"focus_episode_id": 0, "focus_turn_count": 0},
    )
    mgr = SimpleNamespace(
        is_active=True,
        session=SimpleNamespace(is_active=True),
        is_goodbye_silent=lambda: False,
        last_user_message_time=None,
        user_language="en",
        _user_language_explicit=True,
        _conversation_render_language="en",
        _proactive_vision_enabled=True,
        _proactive_vision_revocation_epoch=0,
        _proactive_screenshot_request_id=None,
        current_speech_id="speech-svc",
        state=state,
        _activity_tracker=SimpleNamespace(
            get_snapshot=AsyncMock(return_value=None),
            kickoff_open_threads_compute=lambda **_kw: None,
        ),
        prepare_proactive_delivery=AsyncMock(return_value=True),
        request_fresh_screenshot=AsyncMock(return_value=SimpleNamespace(b64="YWJj", reason="")),
        _focus_idle_thinking=lambda: False,
        record_proactive_tool_rounds=lambda rounds: recorded_rounds.append(list(rounds)),
    )
    config_manager = SimpleNamespace(
        aget_core_config=AsyncMock(return_value={}),
        aget_model_api_config=AsyncMock(
            return_value={"model": "gpt-test", "api_key": "sk-test"}
        ),
    )

    async def fake_http_get(url, **_kwargs):
        if "/followup_topics/" in url:
            return SimpleNamespace(status_code=200, json=lambda: {"topics": []})
        return SimpleNamespace(status_code=200, text="", raise_for_status=lambda: None)

    monkeypatch.setattr(
        internal_http_client,
        "get_internal_http_client",
        lambda: SimpleNamespace(get=AsyncMock(side_effect=fake_http_get)),
    )
    monkeypatch.setattr(
        preferences,
        "aload_global_conversation_settings",
        AsyncMock(return_value={"proactiveVisionEnabled": True}),
    )
    monkeypatch.setattr(service, "_ensure_source_history_loaded", AsyncMock())
    monkeypatch.setattr(
        service,
        "_collect_sources_under_vision_consent",
        AsyncMock(
            return_value=(
                ["vision"] if scenario == "vision_revoked" else ["news"],
                (
                    {"vision": {"screenshot_b64": "YWJj", "formatted_content": "screen"}}
                    if scenario == "vision_revoked"
                    else {
                        "news": {
                            "formatted_content": "1. Headline | https://example.com",
                            "links": [{"title": "Headline", "url": "https://example.com", "source": "news"}],
                        }
                    }
                ),
                False,
            )
        ),
    )
    monkeypatch.setattr(service, "_select_weighted_sources", lambda *_a, **_kw: SimpleNamespace(weights={}, suppressed=[]))
    monkeypatch.setattr(service, "_should_skip_source", lambda *_a, **_kw: False)
    monkeypatch.setattr(service, "_record_source_used", AsyncMock())
    monkeypatch.setattr(service, "get_global_language_full", lambda: "en")
    monkeypatch.setattr(service, "_format_recent_proactive_chats", lambda *_a, **_kw: "")
    monkeypatch.setattr(service, "_advance_mini_game_invite_entry", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        service,
        "prepare_selected_web_candidate",
        AsyncMock(return_value=("news topic", {"title": "Headline", "url": "https://example.com"})),
    )
    monkeypatch.setattr(service, "_run_unified_phase1", AsyncMock(return_value={"web": {"title": "Headline", "source": "news"}}))
    monkeypatch.setattr(service, "_enter_proactive_phase2", AsyncMock(return_value=True))
    monkeypatch.setattr(
        service,
        "_vision_consent_declined",
        AsyncMock(side_effect=lambda _chk: not vision_allowed["value"]),
    )

    async def fake_phase2_generation(**_kwargs):
        if scenario == "preempt":
            preempted["value"] = True
        elif scenario == "vision_revoked":
            vision_allowed["value"] = False
        return SimpleNamespace(
            result=None,
            response_text="Hello there",
            source_tag="CHAT",
            selected_music_link=None,
            music_content=None,
            is_music_used=False,
            tool_rounds=sample_tool_rounds,
            acted_through_tools=True,
        )

    monkeypatch.setattr(service, "_run_phase2_generation", AsyncMock(side_effect=fake_phase2_generation))
    commit_mock = AsyncMock()
    monkeypatch.setattr(service, "_commit_proactive_delivery", commit_mock)
    if scenario == "cancelled_offer":
        monkeypatch.setattr(
            service.CommitmentOffer,
            "record_if_offered",
            AsyncMock(side_effect=asyncio.CancelledError()),
        )

    coro = service.handle_proactive_chat(
        contracts.ProactiveChatCommand(
            lanlan_name="Yui",
            enabled_modes=["vision"] if scenario == "vision_revoked" else ["news"],
            enabled_modes_provided=True,
        ),
        config_manager=config_manager,
        session_manager=SimpleNamespace(get=lambda _name: mgr),
        character_data=("博士", "Yui", None, None, None, {}, None, None, None),
        game_route_active_for=lambda _name: False,
        break_config_manager_provider=lambda: SimpleNamespace(),
        run_mini_game_invite_short_circuit=AsyncMock(return_value=None),
        push_mini_game_invite_options=AsyncMock(),
        push_mini_game_invite_resolved=AsyncMock(),
    )
    if scenario == "cancelled_offer":
        with pytest.raises(asyncio.CancelledError):
            await coro
    else:
        result = await coro
        assert result.status_code == 200
        assert result.body.get("action") == "pass"
        expected_reason = (
            contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
            if scenario == "preempt"
            else contracts.PROACTIVE_REASON_PASS_PRIVACY
        )
        assert result.body.get("reason_code") == expected_reason
    commit_mock.assert_not_awaited()
    assert len(recorded_rounds) == 1
    assert recorded_rounds[0][0]["tool_calls"][0]["id"] == f"call_svc_{scenario}"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_phase2_tools_refusal_retries_without_tools_and_sets_session_flags(monkeypatch):
    """When an OpenAI-compatible endpoint rejects `tools` before the first chunk
    (e.g. Ollama 'does not support tools' or vision 'not supported with images'),
    Phase 2 retries the round once without tools and updates route-scoped
    refusal state (never disabling text-only conversation tools when a separate
    vision model declines tools)."""
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)

    class _FailingThenOkLLM:
        def __init__(self, *, fail_exc: Exception | None = None, text: str = ""):
            self._fail_exc = fail_exc
            self._text = text

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def astream(self, _messages):
            if self._fail_exc is not None:
                raise self._fail_exc
            yield _FakeChunk(content=self._text)

    registry = ToolRegistry()
    defn = ToolDefinition(
        name="recall_memory",
        description="recall",
        parameters={"type": "object", "properties": {}},
        handler=AsyncMock(return_value="ok"),
        metadata={"source": "builtin"},
    )
    registry.register(defn)
    cfg = ProactiveModelConfig("ollama-local", None, "k", None)

    # Case 1: Model-wide tools refusal ("does not support tools").
    session1 = SimpleNamespace(
        _openai_tools_unsupported=False,
        _openai_tools_unsupported_with_images=False,
    )
    mgr1 = SimpleNamespace(
        lanlan_name="小八",
        current_speech_id="sid-refuse-model",
        session=session1,
        tool_registry=registry,
        _is_agent_enabled=lambda: False,
        state=SimpleNamespace(is_proactive_preempted=lambda _sid=None: False),
        handle_new_message=AsyncMock(),
    )
    seen_kwargs1: list[dict] = []

    async def _mk1(**kwargs):
        seen_kwargs1.append(dict(kwargs))
        if "tools" in kwargs:
            return _FailingThenOkLLM(
                fail_exc=RuntimeError("Error code: 400 - model does not support tools")
            )
        return _FailingThenOkLLM(text="你好呀，今天过得怎么样？")

    gen1 = await _generate_phase2_stream(
        mgr=mgr1,
        proactive_sid="sid-refuse-model",
        lanlan_name="小八",
        messages=[SystemMessage(content="sys"), HumanMessage(content="hi")],
        make_llm=_mk1,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        conversation_model="ollama-local",
        expects_source_tag=False,
        proactive_lang="zh",
        master_name="哥哥",
        human_text="hi",
        screenshot_b64=None,
        proactive_tools=[defn.to_openai_chat()],
        allowed_tool_names=frozenset({"recall_memory"}),
        allowed_tool_defs={"recall_memory": defn},
    )
    assert gen1.result is None
    assert gen1.response_text == "你好呀，今天过得怎么样？"
    assert len(seen_kwargs1) == 2
    assert "tools" in seen_kwargs1[0] and "tools" not in seen_kwargs1[1]
    assert session1._openai_tools_unsupported is True
    assert session1._openai_tools_unsupported_with_images is False
    # Subsequent collection skips tools entirely for this session.
    schemas1, names1, _ = _collect_proactive_phase2_tools(
        mgr1, phase2_use_vision=False, model_config=cfg,
    )
    assert schemas1 == [] and names1 == frozenset()

    # Case 2: Image-specific refusal ("tool use is not supported with images").
    session2 = SimpleNamespace(
        _openai_tools_unsupported=False,
        _openai_tools_unsupported_with_images=False,
    )
    mgr2 = SimpleNamespace(
        lanlan_name="小八",
        current_speech_id="sid-refuse-img",
        session=session2,
        tool_registry=registry,
        _is_agent_enabled=lambda: False,
        state=SimpleNamespace(is_proactive_preempted=lambda _sid=None: False),
        handle_new_message=AsyncMock(),
    )
    seen_kwargs2: list[dict] = []

    async def _mk2(**kwargs):
        seen_kwargs2.append(dict(kwargs))
        if "tools" in kwargs:
            return _FailingThenOkLLM(
                fail_exc=RuntimeError("400: tool use is not supported with images")
            )
        return _FailingThenOkLLM(text="看到屏幕上的画面啦")

    gen2 = await _generate_phase2_stream(
        mgr=mgr2,
        proactive_sid="sid-refuse-img",
        lanlan_name="小八",
        messages=[SystemMessage(content="sys"), HumanMessage(content="hi")],
        make_llm=_mk2,
        phase2_use_vision=True,
        phase2_disable_thinking=True,
        conversation_model="vision-model",
        expects_source_tag=False,
        proactive_lang="zh",
        master_name="哥哥",
        human_text="hi",
        screenshot_b64="abc",
        proactive_tools=[defn.to_openai_chat()],
        allowed_tool_names=frozenset({"recall_memory"}),
        allowed_tool_defs={"recall_memory": defn},
    )
    assert gen2.result is None
    assert gen2.response_text == "看到屏幕上的画面啦"
    assert len(seen_kwargs2) == 2
    assert "tools" in seen_kwargs2[0] and "tools" not in seen_kwargs2[1]
    assert session2._openai_tools_unsupported is False
    assert session2._openai_tools_unsupported_with_images is True
    # Vision rounds now skip tools, while text-only rounds still keep tools!
    _, names2_vision, _ = _collect_proactive_phase2_tools(
        mgr2, phase2_use_vision=True, model_config=cfg,
    )
    _, names2_text, _ = _collect_proactive_phase2_tools(
        mgr2, phase2_use_vision=False, model_config=cfg,
    )
    assert names2_vision == frozenset()
    assert names2_text == frozenset({"recall_memory"})


@pytest.mark.unit
@pytest.mark.asyncio
async def test_phase2_fallback_call_ids_unique_and_bm25_regen_keeps_provider_fields():
    """1) Omitted provider call IDs generate unique per-generation fallback IDs
    so consecutive proactive turns do not collide during idempotent dedupe.
    2) live_tool_rounds preserves extra_content/reasoning_content for BM25 regen
    while persisted tool_rounds strips them."""

    class _CaptureLLM(_FakeLLM):
        def __init__(self, chunks, *, invoke_reply="", invoke_seen):
            super().__init__(chunks, received_messages=[])
            self._invoke_reply = invoke_reply
            self._invoke_seen = invoke_seen

        async def ainvoke(self, messages):
            self._invoke_seen.append(list(messages))
            return SimpleNamespace(content=self._invoke_reply)

    registry = ToolRegistry()
    defn = ToolDefinition(
        name=QUERY_TOOL_NAME,
        description="q",
        parameters={"type": "object", "properties": {}},
        handler=AsyncMock(return_value="进行中"),
        metadata={"source": "builtin"},
    )
    registry.register(defn)
    mgr = SimpleNamespace(
        lanlan_name="小八",
        current_speech_id="sid-uid",
        tool_registry=registry,
        state=SimpleNamespace(is_proactive_preempted=lambda _sid=None: False),
        _only_looks_up=lambda _n: True,
        handle_new_message=AsyncMock(),
    )

    generated_ids: list[str] = []
    gens = []
    for _ in range(2):
        rounds = [
            [
                _FakeChunk(
                    reasoning_content="keep-reasoning-for-regen",
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "",
                            "function": {"name": QUERY_TOOL_NAME, "arguments": "{}"},
                            "extra_content": {"google": {"thought_signature": "sig-live"}},
                        }
                    ],
                )
            ],
            [_FakeChunk(content="查完啦")],
        ]

        async def _mk(**_kw):
            return _CaptureLLM(rounds.pop(0), invoke_seen=[])

        g = await _generate_phase2_stream(
            mgr=mgr,
            proactive_sid="sid-uid",
            lanlan_name="小八",
            messages=[SystemMessage(content="sys"), HumanMessage(content="hi")],
            make_llm=_mk,
            phase2_use_vision=False,
            phase2_disable_thinking=True,
            conversation_model="gemini-2.5-pro",
            expects_source_tag=False,
            proactive_lang="zh",
            master_name="哥哥",
            human_text="hi",
            screenshot_b64=None,
            proactive_tools=[defn.to_openai_chat()],
            allowed_tool_names=frozenset({QUERY_TOOL_NAME}),
            allowed_tool_defs={QUERY_TOOL_NAME: defn},
        )
        gens.append(g)
        generated_ids.append(g.tool_rounds[0]["tool_calls"][0]["id"])

    assert generated_ids[0] != generated_ids[1]
    assert "extra_content" not in gens[0].tool_rounds[0]["tool_calls"][0]
    assert "reasoning_content" not in gens[0].tool_rounds[0]
    assert gens[0].live_tool_rounds[0]["reasoning_content"] == "keep-reasoning-for-regen"
    assert gens[0].live_tool_rounds[0]["tool_calls"][0]["extra_content"] == {
        "google": {"thought_signature": "sig-live"}
    }

    # Verify BM25 regen receives live_tool_rounds (with extra_content + reasoning_content).
    from main_logic.proactive_chat.state import ProactiveSimilarityMatch

    regen_seen: list[list] = []

    async def _mk_regen(**_kw):
        return _CaptureLLM([], invoke_reply="换个说法：查完了", invoke_seen=regen_seen)

    fake_corpus = MagicMock()
    fake_corpus.apreload = AsyncMock()
    fake_corpus.score_draft.side_effect = [(99.0, {"重复词": 99.0}), (0.0, {})]
    fake_corpus.score_unanswered_proactive_draft.return_value = SimpleNamespace(
        triggered=False, repeated_terms=(),
    )
    with (
        patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=fake_corpus),
        patch("main_logic.proactive_chat.generation._find_verbatim_recent_proactive_chat", return_value=ProactiveSimilarityMatch()),
        patch("main_logic.proactive_chat.generation._find_similar_recent_proactive_chat", return_value=ProactiveSimilarityMatch()),
        patch("main_logic.proactive_chat.generation.record_anti_repeat_decision"),
    ):
        guarded = await _guard_phase2_output(
            mgr=mgr,
            proactive_sid="sid-uid",
            lanlan_name="小八",
            response_text="重复词重复词",
            full_text="重复词重复词",
            source_tag="CHAT",
            active_channels=[],
            selected_music_link=None,
            selected_meme_link=None,
            music_content=None,
            meme_content=None,
            is_playing_music=False,
            music_cooldown=False,
            expects_source_tag=False,
            make_llm=_mk_regen,
            messages=[SystemMessage(content="sys"), HumanMessage(content="hi")],
            human_text="hi",
            screenshot_b64=None,
            phase2_use_vision=False,
            phase2_disable_thinking=True,
            proactive_lang="zh",
            master_name="哥哥",
            tool_rounds=gens[0].tool_rounds,
            live_tool_rounds=gens[0].live_tool_rounds,
            acted_through_tools=False,
        )
    assert guarded.result is None
    assert len(regen_seen) == 1
    regen_assistant = next(m for m in regen_seen[0] if isinstance(m, dict) and m.get("role") == "assistant")
    assert regen_assistant["reasoning_content"] == "keep-reasoning-for-regen"
    assert regen_assistant["tool_calls"][0]["extra_content"] == {
        "google": {"thought_signature": "sig-live"}
    }


@pytest.mark.unit
@pytest.mark.asyncio
async def test_host_proactive_candidates_does_not_open_unopened_ledger(tmp_path):
    """When NekoPowerHost exists but its ledger is not yet open (_conn is None),
    proactive_candidates must not call ledger.open()."""
    from nekopower.host.ledger import Ledger
    from nekopower.host.paths import HostPaths
    from nekopower.host.service import NekoPowerHost

    paths = HostPaths(tmp_path)
    # Seed a DB on disk, then instantiate a brand-new unopened Ledger pointing to it.
    seed = Ledger(paths.ledger_db())
    await seed.open()
    try:
        await seed.create(
            id="c-unopened",
            lanlan_name="小八",
            title="未开账本测试",
            dispatch_text="测试",
            source="cron",
            route="task_agent",
            status="done",
            status_reason="completed",
            result_summary="已完成",
            delivery="passive",
        )
    finally:
        await seed.close()

    unopened_ledger = Ledger(paths.ledger_db())
    unopened_ledger.open = AsyncMock(side_effect=AssertionError("must not open writable ledger"))
    fake_space = MagicMock()
    fake_space.list_projects = AsyncMock(return_value=[])
    fake_space.list_entries = AsyncMock(return_value=[])

    host = NekoPowerHost.__new__(NekoPowerHost)
    host.ledger = unopened_ledger
    host.space = fake_space
    host.paths = paths

    res = await host.proactive_candidates(lanlan_name="小八")
    assert [item["commission_id"] for item in res["task_results"]] == ["c-unopened"]
    unopened_ledger.open.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_prompt_ephemeral_stages_published_prefix_on_stream_error_and_flushes_on_reasoning_cancel():
    """1) Even if stream fails mid-reply (clearing assistant_message_total so
    content_committed=False), published_chunks already shown to user still stage
    into anti_repeat.
    2) Cancellation during _notify_reasoning_done still triggers detached flush."""
    import asyncio
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text

    fake_corpus = MagicMock()
    fake_corpus.stage_output.return_value = "staged-err"

    class _PartialFailStream:
        def __aiter__(self):
            return self

        def __init__(self):
            self._step = 0

        async def __anext__(self):
            self._step += 1
            if self._step == 1:
                return _text("已经发给用户的前半句")
            raise RuntimeError("mid-stream fatal error")

    with patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=fake_corpus):
        # Case 1: stream fails after first chunk was published -> still stages published prefix!
        published: list[str] = []

        async def _cb(chunk: str, _first: bool = False) -> None:
            published.append(chunk)

        client = _client("openai")
        client.lanlan_name = "小八"
        client.on_text_delta = _cb
        client.on_proactive_done = AsyncMock()
        client.llm.astream = lambda *_a, **_kw: _PartialFailStream()
        pub_tok = _ephemeral_published_text_chunks.set(published)
        try:
            await client.prompt_ephemeral("汇报", completion_mode="proactive")
        finally:
            _ephemeral_published_text_chunks.reset(pub_tok)
        fake_corpus.stage_output.assert_called_once_with(
            "小八", "已经发给用户的前半句", is_proactive=True,
        )
        fake_corpus.flush_staged_detached.assert_called_once_with("staged-err")

        # Case 2: cancellation during _notify_reasoning_done still flushes staged anti_repeat!
        fake_corpus.reset_mock()
        fake_corpus.stage_output.return_value = "staged-cancel-reasoning"
        client2 = _client("openai")
        client2.script = [[_text("正常说完")]]
        client2.lanlan_name = "小八"
        client2.on_proactive_done = AsyncMock()
        client2._notify_reasoning_done = AsyncMock(side_effect=asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await client2.prompt_ephemeral("汇报", completion_mode="proactive")
        fake_corpus.stage_output.assert_called_once_with("小八", "正常说完", is_proactive=True)
        fake_corpus.flush_staged_detached.assert_called_once_with("staged-cancel-reasoning")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_run_phase2_persists_acted_tool_rounds_when_cancelled_during_guard_setup(monkeypatch):
    """If cancellation hits while _guard_phase2_output awaits anti_repeat
    preload, _run_phase2_generation still persists acted tool rounds."""
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    import asyncio

    recorded: list[list] = []
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name=DISPATCH_TOOL_NAME,
            description="dispatch",
            parameters={"type": "object", "properties": {"task": {"type": "string"}}},
            handler=AsyncMock(return_value="已受理"),
            metadata={"source": "builtin"},
        )
    )
    mgr = SimpleNamespace(
        lanlan_name="小八",
        current_speech_id="sid-guard-cancel",
        tool_registry=registry,
        _is_agent_enabled=lambda: True,
        _only_looks_up=lambda name: name != DISPATCH_TOOL_NAME,
        _proactive_vision_revocation_epoch=0,
        _proactive_vision_enabled=True,
        state=SimpleNamespace(is_proactive_preempted=lambda _sid=None: False),
        handle_new_message=AsyncMock(),
        record_proactive_tool_rounds=lambda rounds: recorded.append(list(rounds)),
    )
    round_chunks = [
        [_FakeChunk(tool_call_deltas=[{"index": 0, "id": "call_gc", "function": {"name": DISPATCH_TOOL_NAME, "arguments": '{"task": "巡检"}'}}])],
        [_FakeChunk(content="已经帮你安排巡检啦")],
    ]

    async def _fake_mk(*_a, **_kw):
        return _FakeLLM(round_chunks.pop(0), received_messages=[])

    fake_corpus = MagicMock()
    fake_corpus.apreload = AsyncMock(side_effect=asyncio.CancelledError())
    with (
        patch("main_logic.proactive_chat.generation._make_proactive_llm", side_effect=_fake_mk),
        patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=fake_corpus),
    ):
        with pytest.raises(asyncio.CancelledError):
            await _run_phase2_generation(
                mgr=mgr,
                proactive_sid="sid-guard-cancel",
                model_config=ProactiveModelConfig("gpt-4o", None, "k", None),
                lanlan_name="小八",
                proactive_lang="zh",
                master_name="哥哥",
                system_prompt="sys",
                dynamic_context="",
                screenshot_b64=None,
                focus_thinking=False,
                expects_source_tag=False,
                active_channels=[],
                selected_music_link=None,
                selected_meme_link=None,
                music_content=None,
                meme_content=None,
                is_playing_music=False,
                music_cooldown=False,
            )
    assert len(recorded) == 1
    assert recorded[0][0]["tool_calls"][0]["id"] == "call_gc"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_phase2_separate_vision_route_tools_refusal_keeps_text_model_tools(monkeypatch):
    """When a separately configured vision model rejects tools, only that vision
    route is disabled; text-only proactive rounds and main conversation tools
    keep working."""
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)

    class _RefuseToolsLLM:
        def __init__(self, *, fail: bool):
            self._fail = fail

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def astream(self, _messages):
            if self._fail:
                raise RuntimeError("400: model does not support tools")
            yield _FakeChunk(content="看到屏幕内容啦")

    registry = ToolRegistry()
    defn = ToolDefinition(
        name="recall_memory",
        description="recall",
        parameters={"type": "object", "properties": {}},
        handler=AsyncMock(return_value="ok"),
        metadata={"source": "builtin"},
    )
    registry.register(defn)
    session = SimpleNamespace(
        _openai_tools_unsupported=False,
        _openai_tools_unsupported_with_images=False,
    )
    mgr = SimpleNamespace(
        lanlan_name="小八",
        current_speech_id="sid-sep-vl",
        session=session,
        tool_registry=registry,
        _is_agent_enabled=lambda: False,
        state=SimpleNamespace(is_proactive_preempted=lambda _sid=None: False),
        handle_new_message=AsyncMock(),
    )
    sep_cfg = ProactiveModelConfig(
        "gpt-4o",
        "https://chat.example/v1",
        "k-chat",
        "openai",
        vision_model="vl-no-tools",
        vision_base_url="https://vl.example/v1",
        vision_api_key="k-vl",
        vision_provider_type="openai",
    )

    async def _mk(**kwargs):
        return _RefuseToolsLLM(fail=("tools" in kwargs))

    gen = await _generate_phase2_stream(
        mgr=mgr,
        proactive_sid="sid-sep-vl",
        lanlan_name="小八",
        messages=[SystemMessage(content="sys"), HumanMessage(content="hi")],
        make_llm=_mk,
        phase2_use_vision=True,
        phase2_disable_thinking=True,
        conversation_model="gpt-4o",
        expects_source_tag=False,
        proactive_lang="zh",
        master_name="哥哥",
        human_text="hi",
        screenshot_b64="abc",
        proactive_tools=[defn.to_openai_chat()],
        allowed_tool_names=frozenset({"recall_memory"}),
        allowed_tool_defs={"recall_memory": defn},
        model_config=sep_cfg,
    )
    assert gen.result is None
    assert gen.response_text == "看到屏幕内容啦"
    # Main chat session flag must remain untouched!
    assert session._openai_tools_unsupported is False
    # Vision route is now skipped, while text-only conversation route retains tools.
    _, names_vision, _ = _collect_proactive_phase2_tools(
        mgr, phase2_use_vision=True, model_config=sep_cfg,
    )
    _, names_text, _ = _collect_proactive_phase2_tools(
        mgr, phase2_use_vision=False, model_config=sep_cfg,
    )
    assert names_vision == frozenset()
    assert names_text == frozenset({"recall_memory"})


@pytest.mark.unit
@pytest.mark.asyncio
async def test_phase2_abort_cleanup_cancel_persists_acted_tool_rounds():
    """If dispatch_task succeeds, the next round emits [PASS], and cancellation
    arrives during await mgr.handle_new_message(), acted tool rounds are still
    persisted before CancelledError propagates."""
    import asyncio

    recorded: list[list] = []
    registry = ToolRegistry()
    defn = ToolDefinition(
        name=DISPATCH_TOOL_NAME,
        description="dispatch",
        parameters={"type": "object", "properties": {"task": {"type": "string"}}},
        handler=AsyncMock(return_value="已受理"),
        metadata={"source": "builtin"},
    )
    registry.register(defn)
    mgr = SimpleNamespace(
        lanlan_name="小八",
        current_speech_id="sid-abort-cancel",
        tool_registry=registry,
        state=SimpleNamespace(is_proactive_preempted=lambda _sid=None: False),
        _only_looks_up=lambda name: name != DISPATCH_TOOL_NAME,
        handle_new_message=AsyncMock(side_effect=asyncio.CancelledError()),
        record_proactive_tool_rounds=lambda rounds: recorded.append(list(rounds)),
    )
    rounds = [
        [_FakeChunk(tool_call_deltas=[{"index": 0, "id": "call_ac", "function": {"name": DISPATCH_TOOL_NAME, "arguments": '{"task": "巡检"}'}}])],
        [_FakeChunk(content="[PASS]")],
    ]

    async def _mk(**_kw):
        return _FakeLLM(rounds.pop(0), received_messages=[])

    with pytest.raises(asyncio.CancelledError):
        await _generate_phase2_stream(
            mgr=mgr,
            proactive_sid="sid-abort-cancel",
            lanlan_name="小八",
            messages=[SystemMessage(content="sys"), HumanMessage(content="hi")],
            make_llm=_mk,
            phase2_use_vision=False,
            phase2_disable_thinking=True,
            conversation_model="gpt-4o",
            expects_source_tag=False,
            proactive_lang="zh",
            master_name="哥哥",
            human_text="hi",
            screenshot_b64=None,
            proactive_tools=[defn.to_openai_chat()],
            allowed_tool_names=frozenset({DISPATCH_TOOL_NAME}),
            allowed_tool_defs={DISPATCH_TOOL_NAME: defn},
        )
    assert len(recorded) == 1
    assert recorded[0][0]["tool_calls"][0]["id"] == "call_ac"
