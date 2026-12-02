# -*- coding: utf-8 -*-
"""Unit tests for Proposal B (Phase 2 built-in tools), Proposal C (NekoPower
proactive candidates), Task-Agent-Space -> Proactive Chat bridge, and
proactive/plugin memory-ingestion fixes.
"""

from __future__ import annotations

import queue
import time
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
from config.prompts.prompts_task_tools import DISPATCH_TOOL_NAME, QUERY_TOOL_NAME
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
)
from main_logic.proactive_chat.delivery import (
    CommittedDelivery,
    _record_committed_delivery,
)
from main_logic.proactive_chat.generation import (
    ProactiveModelConfig,
    _collect_proactive_phase2_tools,
    _decide_phase1_channels,
    _generate_phase2_stream,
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
        _commission(id="c-silent", delivery="silent", source="cron", now=now),
        _commission(id="c-proactive", delivery="proactive", source="dispatch", now=now),
        _commission(id="c-child", delivery="passive", parent_id="c-passive", now=now),
        _commission(id="c-empty", delivery="passive", result_summary="   ", now=now),
    ]
    entries = [
        _entry(id="ok-verified", updated="2026-12-01", confidence="verified"),
        _entry(id="bad-tainted", updated="2026-12-01", tainted=True),
        _entry(id="bad-pending", updated="2026-12-01", status=ENTRY_PENDING),
        _entry(id="bad-expired", updated="2026-12-01", status=ENTRY_EXPIRED),
        _entry(id="bad-retired", updated="2026-12-01", retired=True),
        _entry(id="bad-outdated", updated="2026-12-01", outdated="superseded"),
        _entry(id="bad-conflict", updated="2026-12-01", rule_conflict="conflicts AGENTS.md"),
        _entry(id="bad-stale", updated="2026-10-01", created="2026-10-01"),
    ]
    entries_by_id = {e.id: e for e in entries}

    fake_ledger = MagicMock()
    fake_ledger.select = AsyncMock(return_value=commissions)

    fake_space = MagicMock()
    fake_space.list_projects = AsyncMock(return_value=[Project(name="proj-a", last_commission_at=now - 10)])
    fake_space.list_entries = AsyncMock(side_effect=lambda project=None: entries if project == "proj-a" else [])
    fake_space.read_entry = AsyncMock(side_effect=lambda eid, project=None: entries_by_id.get(eid))

    host = SimpleNamespace(ledger=fake_ledger, space=fake_space)
    result = await collect_proactive_candidates(host, lanlan_name="小八", now=now)

    assert [item["commission_id"] for item in result["task_results"]] == ["c-passive", "c-cron"]
    assert [item["entry_id"] for item in result["space_notes"]] == ["ok-verified"]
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
            ]

    mgr = _DummyMgr()
    surfaced_tasks = [
        {"id": "task_agent:c-1", "commission_id": "c-1", "title": "Build"},
        {"id": "task_agent:c-2", "commission_id": "c-2", "title": "Proactive"},
        {"id": "task_agent:c-3", "commission_id": "c-3", "title": "Image"},
    ]
    surfaced_notes = [{"id": "space:proj-a:n1", "entry_id": "n1", "title": "Port"}]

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
        response_text="放首歌给你听",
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
    assert [cb["task_id"] for cb in mgr.pending_agent_callbacks] == ["c-1", "c-2", "c-3"]

    # Second: plain CHAT delivery consumes c-1 (passive, no images) and keeps c-2 & c-3.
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
    assert [cb["task_id"] for cb in mgr.pending_agent_callbacks] == ["c-2", "c-3"]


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
    schemas, names = _collect_proactive_phase2_tools(mgr, phase2_use_vision=False, model_config=cfg)
    assert names == frozenset({"recall_memory", DISPATCH_TOOL_NAME, QUERY_TOOL_NAME})
    assert len(schemas) == 3

    # NekoPower off -> only recall_memory
    mgr_off = SimpleNamespace(tool_registry=registry, _is_agent_enabled=lambda: False)
    _, names_off = _collect_proactive_phase2_tools(mgr_off, phase2_use_vision=False, model_config=cfg)
    assert names_off == frozenset({"recall_memory"})

    # Kill-switch -> empty
    monkeypatch.setenv("NEKO_DISABLE_BUILTIN_TOOLS", "1")
    schemas_disabled, names_disabled = _collect_proactive_phase2_tools(
        mgr, phase2_use_vision=False, model_config=cfg,
    )
    assert schemas_disabled == [] and names_disabled == frozenset()

    # Legacy vision model -> empty
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    legacy_cfg = ProactiveModelConfig(
        "gpt-4o", None, "k", None,
        vision_model="vl", vision_api_key="vk",
        image_choice=SimpleNamespace(using_legacy=True),
    )
    _, names_legacy = _collect_proactive_phase2_tools(mgr, phase2_use_vision=True, model_config=legacy_cfg)
    assert names_legacy == frozenset()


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
    assert msg.additional_kwargs.get("dialog_source") == "plugin_direct_reply"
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

