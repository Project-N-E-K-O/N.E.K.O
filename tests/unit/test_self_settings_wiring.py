# -*- coding: utf-8 -*-
"""Standalone wiring tests for N.E.K.O v4 self_settings integration in main_server and console_proxy.

Covers:
1. ``utils.chat_avatar_connections.notify_conversation_settings_changed`` broadcast,
   timeout/error isolation, and ``notify_chat_avatar_changed`` compatibility.
2. ``persona.py`` + ``character_runtime.py`` + ``websocket_router.py`` 2.5s ``reload_page``
   race fix (dying WS not inherited, callbacks queued and flushed on fresh WS).
3. ``websocket_router`` waiting ``self_settings`` card replay on connect/reconnect.
4. ``agent_router`` ``/api/agent/questions`` merge (+ ``local_only``) and
   ``/api/agent/commissions/{id}/answer`` routing for ``self-settings:`` cards.
5. ``tool_calling`` always-on ``self_settings`` registration and ``_turn_acted_through_tools``
   distinction between read-only lookups (``get``/``list``) and writes/cards (``set``/``undo``).
6. ``cross_server`` sidecar prefilter, mutual exclusion with ``_publish_turn_check_with_fallback``,
   fallthrough on ``none``/error, and operation regardless of NekoPower master switch.
7. ``console_proxy`` direct main_server proxying for ``/console/self-settings/changes``,
   ``/console/self-settings/changes/{id}/rollback`` (including 409 drift JSON),
   ``/console/questions`` merge, and ``/console/commissions/{id}/answer`` routing.
8. ``app/main_server/web_app.py`` router registration for ``main_routers.self_settings_router``.
"""
from __future__ import annotations

import ast
import asyncio
import importlib
import json
import sys
import types
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI

from main_logic import cross_server, nekopower_enable, public_knowledge
from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolRegistry
from main_routers import agent_router, websocket_router
from main_routers.shared_state import init_shared_state
from plugin.server.infrastructure import mutation_auth
from plugin.server.infrastructure.exceptions import register_exception_handlers
from plugin.server.routes import console_proxy
from utils import chat_avatar_connections
from utils.cloudsave_runtime import bootstrap_local_cloudsave_environment
from utils.config_manager import ConfigManager
from utils.host_origin_guard import HostOriginGuardMiddleware

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]


def _install_fake_self_settings(
    monkeypatch: pytest.MonkeyPatch,
    *,
    service_mod: types.ModuleType | None = None,
    cards_mod: types.ModuleType | None = None,
    sidecar_mod: types.ModuleType | None = None,
) -> types.ModuleType:
    """Install a synthetic ``main_logic.self_settings`` package into ``sys.modules``."""
    pkg = types.ModuleType("main_logic.self_settings")
    pkg.__path__ = []
    monkeypatch.setitem(sys.modules, "main_logic.self_settings", pkg)
    if service_mod is not None:
        pkg.service = service_mod
        monkeypatch.setitem(sys.modules, "main_logic.self_settings.service", service_mod)
    if cards_mod is not None:
        pkg.cards = cards_mod
        monkeypatch.setitem(sys.modules, "main_logic.self_settings.cards", cards_mod)
    if sidecar_mod is not None:
        pkg.sidecar = sidecar_mod
        monkeypatch.setitem(sys.modules, "main_logic.self_settings.sidecar", sidecar_mod)
    return pkg


# ---------------------------------------------------------------------------
# 1. utils/chat_avatar_connections.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_notify_conversation_settings_changed_broadcasts_and_isolates_failures():
    class _HealthyWS:
        def __init__(self) -> None:
            self.sent: list[dict] = []

        async def send_text(self, payload: str) -> None:
            self.sent.append(json.loads(payload))

    class _BrokenWS:
        async def send_text(self, payload: str) -> None:
            raise RuntimeError("socket closed")

    healthy_a = _HealthyWS()
    healthy_b = _HealthyWS()
    broken = _BrokenWS()
    for ws in (healthy_a, healthy_b, broken):
        chat_avatar_connections.register_chat_avatar_connection(ws)
    try:
        await chat_avatar_connections.notify_conversation_settings_changed(
            revision=7,
            changed_keys=["subtitleEnabled", "focusModeEnabled"],
            ui_language="en",
        )
        expected = {
            "type": "conversation_settings_changed",
            "revision": 7,
            "changed_keys": ["subtitleEnabled", "focusModeEnabled"],
            "ui_language": "en",
        }
        assert healthy_a.sent == [expected]
        assert healthy_b.sent == [expected]

        # Existing avatar change helper stays backward compatible.
        await chat_avatar_connections.notify_chat_avatar_changed("uid-1", "rev-2")
        assert healthy_a.sent[-1] == {
            "type": "chat_avatar_changed",
            "character_uid": "uid-1",
            "revision": "rev-2",
        }
    finally:
        for ws in (healthy_a, healthy_b, broken):
            chat_avatar_connections.unregister_chat_avatar_connection(ws)


# ---------------------------------------------------------------------------
# 2. persona.py + character_runtime.py + websocket_router.py reload_page race
# ---------------------------------------------------------------------------


def _make_config_manager(tmp_root: Path) -> ConfigManager:
    with patch.object(ConfigManager, "_get_documents_directory", return_value=tmp_root), patch.object(
        ConfigManager, "_get_standard_data_directory_candidates", return_value=[tmp_root]
    ), patch.object(ConfigManager, "get_legacy_app_root_candidates", return_value=[]), patch.object(
        ConfigManager, "_get_project_root", return_value=tmp_root
    ):
        cm = ConfigManager("N.E.K.O")
    cm._get_standard_data_directory_candidates = lambda: [tmp_root]
    cm.get_legacy_app_root_candidates = lambda: []
    cm.project_memory_dir = tmp_root / "memory" / "store"
    return cm


@pytest.mark.asyncio
async def test_persona_update_and_clear_mark_reload_pending_and_drop_dying_websocket():
    class _DummyRequest:
        def __init__(self, payload: dict) -> None:
            self._payload = payload
            self.query_params: dict = {}
            self.headers: dict = {}

        async def json(self):
            return self._payload

    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)
        current_name = config_manager.load_characters()["当前猫娘"]
        dying_ws = object()
        session_token = object()
        mgr = SimpleNamespace(
            is_active=True,
            websocket=dying_ws,
            session=session_token,
            end_session=AsyncMock(),
        )
        role_state = {current_name: SimpleNamespace(session_manager=mgr)}
        init_one = AsyncMock()

        async def _noop(*_args, **_kwargs):
            return None

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state=role_state,
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=init_one,
                remove_one_catgirl=_noop,
            )
            persona_mod = importlib.reload(importlib.import_module("main_routers.characters_router.persona"))
            with (
                patch.object(persona_mod, "send_reload_page_notice", AsyncMock(return_value=True)),
                patch.object(persona_mod, "_clear_character_recent_history", AsyncMock()),
            ):
                res = await persona_mod.update_character_persona_selection(
                    current_name,
                    _DummyRequest({"preset_id": "frail_younger_sister", "source": "manual_reselect"}),
                )
            assert res["success"] is True
            assert mgr._reload_pending is True
            assert mgr.websocket is None
            init_one.assert_awaited_once_with(current_name, is_new=False)

            # Clear path behaves symmetrically.
            mgr.websocket = object()
            mgr._reload_pending = False
            init_one.reset_mock()
            with (
                patch.object(persona_mod, "send_reload_page_notice", AsyncMock(return_value=True)),
                patch.object(persona_mod, "_clear_character_recent_history", AsyncMock()),
            ):
                cleared = await persona_mod.clear_character_persona_selection(current_name)
            assert cleared["success"] is True
            assert mgr._reload_pending is True
            assert mgr.websocket is None
            init_one.assert_awaited_once_with(current_name, is_new=False)


@pytest.mark.asyncio
async def test_init_character_resources_skips_inheriting_dying_ws_when_reload_pending(monkeypatch):
    from app.main_server import character_runtime as cr
    from app.main_server import voice_identity_runtime

    dying_ws = object()
    old_mgr = SimpleNamespace(
        websocket=dying_ws,
        is_active=False,
        is_starting=False,
        user_language="zh",
        _user_language_explicit=False,
        _reload_pending=True,
        shutdown=lambda: None,
    )
    created: list[SimpleNamespace] = []

    class _FakeLLMSessionManager:
        def __init__(self, sync_queue, name, prompt):
            self.sync_queue = sync_queue
            self.lanlan_name = name
            self.lanlan_prompt = prompt
            self.websocket = None
            self.websocket_lock = None
            self.pending_agent_callbacks: list[dict] = []
            created.append(self)

    rs = SimpleNamespace(
        session_manager=old_mgr,
        websocket_lock=asyncio.Lock(),
        sync_message_queue=asyncio.Queue(),
        sync_task=SimpleNamespace(done=lambda: False),
    )
    monkeypatch.setitem(cr.role_state, "Lan", rs)
    monkeypatch.setattr(cr, "lanlan_prompt", {"Lan": "prompt-{LANLAN_NAME}-{MASTER_NAME}"})
    monkeypatch.setattr(cr, "master_name", "User")
    monkeypatch.setattr(cr.core, "LLMSessionManager", _FakeLLMSessionManager)
    monkeypatch.setattr(voice_identity_runtime, "unregister_voice_identity_manager", AsyncMock())
    monkeypatch.setattr(voice_identity_runtime, "register_voice_identity_manager", AsyncMock())
    monkeypatch.setattr("main_routers.tool_router.replay_remote_tools", lambda *_args, **_kwargs: None)

    await cr._init_character_resources("Lan", is_new_character=False)
    new_mgr = rs.session_manager
    assert new_mgr is created[-1]
    assert new_mgr.websocket is None
    assert new_mgr._reload_pending is True

    # Also test explicit reload_pending=True even when old manager had no flag set.
    explicit_old = SimpleNamespace(
        websocket=dying_ws,
        is_active=False,
        is_starting=False,
        user_language="zh",
        _user_language_explicit=False,
        shutdown=lambda: None,
    )
    rs.session_manager = explicit_old
    await cr._init_character_resources("Lan", is_new_character=False, reload_pending=True)
    assert rs.session_manager.websocket is None
    assert rs.session_manager._reload_pending is True

    # Control: ordinary re-init (no reload_pending) still preserves the live websocket.
    normal_old = SimpleNamespace(
        websocket=dying_ws,
        is_active=False,
        is_starting=False,
        user_language="zh",
        _user_language_explicit=False,
        shutdown=lambda: None,
    )
    rs.session_manager = normal_old
    await cr._init_character_resources("Lan", is_new_character=False, reload_pending=False)
    assert rs.session_manager.websocket is dying_ws
    assert getattr(rs.session_manager, "_reload_pending", False) is False


@pytest.mark.asyncio
async def test_websocket_reconnect_clears_reload_pending_and_flushes_queued_callbacks(monkeypatch):
    class _FreshWS:
        def __init__(self) -> None:
            self.client = ("127.0.0.1", 9999)
            self.accepted = False
            self.frames: list[dict] = []

        async def accept(self) -> None:
            self.accepted = True

        async def send_json(self, frame: dict) -> None:
            self.frames.append(frame)

        async def receive(self) -> dict:
            return {"type": "websocket.disconnect", "code": 1000}

    triggered: list[tuple[bool, object]] = []

    class _PendingMgr:
        def __init__(self) -> None:
            self._reload_pending = True
            self.websocket = None
            self.pending_agent_callbacks = [{"channel": "self_settings", "summary": "done"}]
            self.is_active = False

        async def trigger_agent_callbacks(self) -> bool:
            triggered.append((self._reload_pending, self.websocket))
            return True

        async def cleanup(self, expected_websocket=None) -> None:
            return None

    mgr = _PendingMgr()
    ws = _FreshWS()
    session_ids: dict = {}

    monkeypatch.setattr(websocket_router, "get_config_manager", lambda: SimpleNamespace())
    monkeypatch.setattr(websocket_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(websocket_router, "get_session_id", lambda: session_ids)
    monkeypatch.setattr(websocket_router, "register_chat_avatar_connection", lambda _ws: None)
    monkeypatch.setattr(websocket_router, "unregister_chat_avatar_connection", lambda _ws: None)

    scheduled: list = []

    def _fire(coro):
        task = asyncio.create_task(coro)
        scheduled.append(task)
        return task

    monkeypatch.setattr(websocket_router, "_fire_task", _fire)

    await websocket_router.websocket_endpoint(ws, "Lan")
    if scheduled:
        await asyncio.gather(*scheduled)

    assert ws.accepted is True
    assert mgr._reload_pending is False
    assert triggered == [(False, ws)]


# ---------------------------------------------------------------------------
# 3. websocket_router waiting card replay
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_show_waiting_enable_card_replays_self_settings_cards(monkeypatch):
    nekopower_enable.reset_for_tests()
    try:
        frame = {
            "type": "nekopower_question",
            "task_id": "self-settings:Lan:q1",
            "question_id": "q1",
            "question": {"id": "q1", "kind": "permission", "options": ["once", "deny"]},
        }
        cards_mod = types.ModuleType("main_logic.self_settings.cards")
        cards_mod.card_frames_for = lambda name: [frame] if name == "Lan" else []
        _install_fake_self_settings(monkeypatch, cards_mod=cards_mod)

        sent: list[dict] = []

        class _Page:
            async def send_json(self, payload: dict) -> None:
                sent.append(payload)

        await websocket_router._show_waiting_enable_card(_Page(), "Lan")
        assert sent == [frame]
    finally:
        nekopower_enable.reset_for_tests()


# ---------------------------------------------------------------------------
# 4. agent_router /api/agent/questions & /api/agent/commissions/{id}/answer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_agent_router_merges_self_settings_questions_and_routes_answers(monkeypatch):
    nekopower_enable.reset_for_tests()
    try:
        ss_row = {
            "task_id": "self-settings:Lan:q-42",
            "title": "Settings",
            "lanlan_name": "Lan",
            "route": None,
            "question": {"id": "q-42", "kind": "permission", "options": ["once", "deny"]},
        }
        calls: list[dict] = []

        async def _answer_card(task_id: str, *, question_id: str = "", choice: str = "", text: str = "", session_manager=None):
            calls.append(
                {
                    "task_id": task_id,
                    "question_id": question_id,
                    "choice": choice,
                    "text": text,
                    "session_manager": session_manager,
                }
            )
            if choice == "stale":
                return {"success": False, "status_code": 409, "outcome": "stale", "detail": {"code": "not_taken"}}
            if choice == "missing":
                return {"success": False, "status_code": 404, "detail": {"code": "not_found"}}
            return {"success": True, "status_code": 200, "outcome": "accepted", "change": {"change_id": "c1"}}

        cards_mod = types.ModuleType("main_logic.self_settings.cards")
        cards_mod.is_task_id = lambda tid: isinstance(tid, str) and tid.startswith("self-settings:")
        cards_mod.waiting_rows = lambda: [ss_row]
        cards_mod.answer_card = _answer_card
        _install_fake_self_settings(monkeypatch, cards_mod=cards_mod)

        class _ToolClient:
            def __init__(self) -> None:
                self.gets = 0
                self.posts = 0

            async def get(self, *_args, **_kwargs):
                self.gets += 1
                return SimpleNamespace(is_success=True, json=lambda: {"questions": [{"task_id": "agent-1"}]})

            async def post(self, *_args, **_kwargs):
                self.posts += 1
                raise AssertionError("self-settings answer must not hit tool_server")

        client = _ToolClient()
        sessions = {"Lan": object()}
        monkeypatch.setattr(agent_router, "_get_http_client", lambda: client)
        monkeypatch.setattr(agent_router, "get_session_manager", lambda: sessions)

        # Full /questions merges agent_server + self_settings.
        combined = await agent_router.proxy_questions()
        assert combined == {"questions": [{"task_id": "agent-1"}, ss_row]}
        assert client.gets == 1

        # local_only=True returns in-process cards without touching tool_server.
        local_only = await agent_router.proxy_questions(local_only=True)
        assert local_only == {"questions": [ss_row]}
        assert client.gets == 1

        # Answer accepted -> HTTP 200 dict (status_code stripped).
        ok = await agent_router.proxy_commission_answer(
            "self-settings:Lan:q-42",
            {"question_id": "q-42", "choice": "once", "note": "ok"},
        )
        assert ok == {"success": True, "outcome": "accepted", "change": {"change_id": "c1"}}
        assert calls[-1] == {
            "task_id": "self-settings:Lan:q-42",
            "question_id": "q-42",
            "choice": "once",
            "text": "ok",
            "session_manager": sessions,
        }

        # Stale -> 409, missing -> 404.
        stale = await agent_router.proxy_commission_answer(
            "self-settings:Lan:q-42", {"question_id": "q-42", "choice": "stale"}
        )
        assert stale.status_code == 409
        missing = await agent_router.proxy_commission_answer(
            "self-settings:Lan:q-42", {"question_id": "q-42", "choice": "missing"}
        )
        assert missing.status_code == 404
        assert client.posts == 0
    finally:
        nekopower_enable.reset_for_tests()


# ---------------------------------------------------------------------------
# 5. tool_calling.py registration & _turn_acted_through_tools distinction
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_calling_registers_self_settings_always_and_tracks_acted_only_on_writes(monkeypatch):
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    monkeypatch.setattr(public_knowledge, "tool_available", lambda: False)
    monkeypatch.setattr(public_knowledge, "add_availability_listener", lambda _owner: None)

    recorded_calls: list[dict] = []

    async def _execute_tool_call(
        *,
        lanlan_name: str,
        lang: str,
        arguments: dict,
        raw_user_text: str,
        via: str = "tool",
        websocket=None,
        session_manager=None,
    ):
        recorded_calls.append(
            {
                "lanlan_name": lanlan_name,
                "lang": lang,
                "arguments": dict(arguments),
                "raw_user_text": raw_user_text,
                "via": via,
                "websocket": websocket,
                "session_manager": session_manager,
            }
        )
        action = arguments.get("action")
        if action in ("get", "list"):
            return ("current subtitle=off", False)
        return ("updated subtitle=on", True)

    service_mod = types.ModuleType("main_logic.self_settings.service")
    service_mod.TOOL_NAME = "self_settings"
    service_mod.build_tool_definition = lambda lang: ToolDefinition(
        name="self_settings",
        description=f"Manage own settings ({lang})",
        parameters={"type": "object", "properties": {"action": {"type": "string"}}},
        handler=None,
        metadata={"source": "builtin"},
    )
    service_mod.execute_tool_call = _execute_tool_call
    _install_fake_self_settings(monkeypatch, service_mod=service_mod)

    for agent_on in (False, True):
        mgr = object.__new__(ToolCallingMixin)
        mgr.lanlan_name = "Lan"
        mgr.user_language = "zh"
        mgr.agent_flags = {"agent_enabled": agent_on}
        mgr._is_agent_enabled = lambda _on=agent_on: _on
        mgr.tool_registry = ToolRegistry()
        mgr.websocket = object()
        mgr.current_speech_id = "speech-1"
        mgr._latest_user_utterance = "把字幕打开"
        mgr._turn_acted_through_tools = False
        mgr._turn_has_spoken = False
        mgr._fire_task = lambda coro: coro.close()

        mgr._register_builtin_tools()
        tool = mgr.tool_registry.get("self_settings")
        assert tool is not None and tool.metadata.get("source") == "builtin"

        # Pure get/list lookup MUST NOT mark _turn_acted_through_tools = True.
        get_res = await mgr._on_tool_call(ToolCall(name="self_settings", arguments={"action": "get"}, call_id="c1"))
        assert get_res.output == "current subtitle=off"
        assert mgr._turn_acted_through_tools is False

        list_res = await mgr._on_tool_call(ToolCall(name="self_settings", arguments={"action": "list"}, call_id="c2"))
        assert list_res.output == "current subtitle=off"
        assert mgr._turn_acted_through_tools is False

        # Write/undo/card action MUST set _turn_acted_through_tools = True.
        set_res = await mgr._on_tool_call(
            ToolCall(name="self_settings", arguments={"action": "set", "key": "subtitleEnabled", "value": "true"}, call_id="c3")
        )
        assert set_res.output == "updated subtitle=on"
        assert mgr._turn_acted_through_tools is True
        assert recorded_calls[-1]["raw_user_text"] == "把字幕打开"
        assert recorded_calls[-1]["websocket"] is mgr.websocket
        assert recorded_calls[-1]["session_manager"] == {"Lan": mgr}

        # Stale reply_owner from an earlier turn must NOT inherit the newer utterance.
        stale_owner = SimpleNamespace(speech_id="speech-0")
        await mgr._on_tool_call(
            ToolCall(name="self_settings", arguments={"action": "set"}, call_id="c4", reply_owner=stale_owner)
        )
        assert recorded_calls[-1]["raw_user_text"] == ""


# ---------------------------------------------------------------------------
# 6. cross_server.py sidecar prefilter & mutual exclusion
# ---------------------------------------------------------------------------


async def _drain_queue(queue: asyncio.Queue) -> None:
    async def _poll() -> None:
        while not queue.empty():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(_poll(), 2.0)
    await asyncio.sleep(0.05)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prefilter_hit", "sidecar_result", "expect_sidecar_called", "expect_taskbrain_called"),
    [
        (False, False, False, True),
        (True, True, True, False),
        (True, False, True, True),
        (True, RuntimeError("llm down"), True, True),
    ],
    ids=["prefilter-miss", "sidecar-handled", "sidecar-none-fallthrough", "sidecar-error-fallthrough"],
)
async def test_cross_server_sidecar_prefilter_and_mutual_exclusion(
    monkeypatch,
    prefilter_hit: bool,
    sidecar_result,
    expect_sidecar_called: bool,
    expect_taskbrain_called: bool,
):
    prefilter_calls: list[tuple[str, str]] = []
    sidecar_calls: list[dict] = []
    taskbrain_calls: list[str] = []

    def _prefilter(user_text: str, reply_text: str) -> bool:
        prefilter_calls.append((user_text, reply_text))
        return prefilter_hit

    async def _sidecar(*, lanlan_name: str, lang: str, user_text: str, reply_text: str, session_manager=None) -> bool:
        sidecar_calls.append(
            {
                "lanlan_name": lanlan_name,
                "lang": lang,
                "user_text": user_text,
                "reply_text": reply_text,
                "session_manager": session_manager,
            }
        )
        if isinstance(sidecar_result, BaseException):
            raise sidecar_result
        return bool(sidecar_result)

    sidecar_mod = types.ModuleType("main_logic.self_settings.sidecar")
    sidecar_mod.looks_like_self_settings_turn = _prefilter
    sidecar_mod.check_turn_sidecar = _sidecar
    _install_fake_self_settings(monkeypatch, sidecar_mod=sidecar_mod)

    async def _memory(*_args, **_kwargs):
        return True, "", {}

    async def _turn_check(lanlan_name, trigger, messages, *, conversation_id=None, language=None):
        taskbrain_calls.append(trigger)
        return True

    monkeypatch.setattr(cross_server, "_post_memory_server", _memory)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", _turn_check)

    sessions = {"Lan": SimpleNamespace(agent_flags={"agent_enabled": False})}
    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        cross_server.run_sync_connector(
            queue,
            "Lan",
            config={"monitor": False, "bullet": False},
            user_language_provider=lambda: "zh",
            session_manager_provider=lambda: sessions,
        )
    )
    try:
        queue.put_nowait({"type": "user", "data": {"data": "帮我打开字幕", "input_type": "transcript"}})
        queue.put_nowait({"type": "json", "data": {"type": "gemini_response", "text": "好的，马上打开", "isNewMessage": True}})
        queue.put_nowait({"type": "system", "data": "turn end"})
        await _drain_queue(queue)

        assert len(prefilter_calls) == 1
        assert bool(sidecar_calls) is expect_sidecar_called
        assert bool(taskbrain_calls) is expect_taskbrain_called
        if expect_sidecar_called:
            assert sidecar_calls[0]["lanlan_name"] == "Lan"
            assert sidecar_calls[0]["lang"] == "zh"
            assert sidecar_calls[0]["session_manager"] is sessions

        # A turn that already acted through tools skips BOTH sidecar and TaskBrain.
        prefilter_calls.clear()
        sidecar_calls.clear()
        taskbrain_calls.clear()
        queue.put_nowait({"type": "user", "data": {"data": "再关掉字幕", "input_type": "transcript"}})
        queue.put_nowait({"type": "json", "data": {"type": "gemini_response", "text": "已经关掉啦", "isNewMessage": True}})
        queue.put_nowait({"type": "system", "data": "turn end", "acted_through_tools": True})
        await _drain_queue(queue)
        assert prefilter_calls == []
        assert sidecar_calls == []
        assert taskbrain_calls == []
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


# ---------------------------------------------------------------------------
# 7. plugin/server/routes/console_proxy.py self-settings + question/answer proxy
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_console_proxy_routes_self_settings_ledger_questions_and_answers(monkeypatch):
    import config

    seen: list[httpx.Request] = []
    agent_down = False
    rollback_response: httpx.Response = httpx.Response(200, json={"success": True, "change": {"change_id": "chg-1"}})

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.port == config.TOOL_SERVER_PORT:
            if agent_down:
                raise httpx.ConnectError("agent down")
            if request.url.path == "/console/questions":
                return httpx.Response(200, json={"questions": [{"task_id": "task-1", "question": {"id": "a1"}}]})
            if request.url.path == "/console/commissions/task-1/answer":
                return httpx.Response(200, json={"success": True, "via": "agent"})
        if request.url.port == config.MAIN_SERVER_PORT:
            if request.url.path == "/api/self-settings/changes":
                return httpx.Response(200, json={"success": True, "changes": [{"change_id": "chg-1"}]})
            if request.url.path == "/api/self-settings/changes/chg-1/rollback":
                return rollback_response
            if request.url.path == "/api/agent/questions":
                return httpx.Response(
                    200,
                    json={"questions": [{"task_id": "self-settings:Lan:q1", "question": {"id": "q1"}}]},
                )
            if request.url.raw_path == b"/api/agent/commissions/self-settings%3ALan%3Aq1/answer":
                return httpx.Response(200, json={"success": True, "outcome": "accepted"})
        return httpx.Response(404, json={"detail": "unhandled"})

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(console_proxy, "_http", lambda: upstream)
    monkeypatch.setattr(console_proxy, "_remote", lambda: False)

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(console_proxy.router)
    app.add_middleware(HostOriginGuardMiddleware)

    page = "http://127.0.0.1:48916"
    read_headers = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "Referer": f"{page}/ui/"}
    write_headers = {"Origin": page, "X-CSRF-Token": mutation_auth.AUTOSTART_CSRF_TOKEN}

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
            base_url=page,
        ) as client:
            # 1. GET /console/self-settings/changes -> main_server directly with query params.
            r = await client.get("/console/self-settings/changes", params={"limit": "20", "lanlan_name": "Lan"}, headers=read_headers)
            assert r.status_code == 200 and r.json() == {"success": True, "changes": [{"change_id": "chg-1"}]}
            assert seen[-1].url.port == config.MAIN_SERVER_PORT
            assert dict(seen[-1].url.params) == {"limit": "20", "lanlan_name": "Lan"}

            # 2. POST /console/self-settings/changes/{id}/rollback preserves 409 drift JSON verbatim.
            rollback_response = httpx.Response(
                409,
                json={"success": False, "code": "setting_drifted", "current_value": False, "expected_value": True},
            )
            r_drift = await client.post(
                "/console/self-settings/changes/chg-1/rollback",
                json={"force": False},
                headers=write_headers,
            )
            assert r_drift.status_code == 409
            assert r_drift.json() == {
                "success": False,
                "code": "setting_drifted",
                "current_value": False,
                "expected_value": True,
            }

            # 3. GET /console/questions merges agent_server + main_server self-settings cards.
            r_q = await client.get("/console/questions", headers=read_headers)
            assert r_q.status_code == 200
            assert [row["task_id"] for row in r_q.json()["questions"]] == ["task-1", "self-settings:Lan:q1"]

            # Even when agent_server is down (NekoPower OFF), self-settings cards still come back.
            agent_down = True
            r_q_off = await client.get("/console/questions", headers=read_headers)
            assert r_q_off.status_code == 200
            assert [row["task_id"] for row in r_q_off.json()["questions"]] == ["self-settings:Lan:q1"]
            agent_down = False

            # 4. POST /console/commissions/{id}/answer routes self-settings: to main_server, others to agent_server.
            r_ss = await client.post(
                "/console/commissions/self-settings:Lan:q1/answer",
                json={"question_id": "q1", "choice": "once"},
                headers=write_headers,
            )
            assert r_ss.status_code == 200 and r_ss.json() == {"success": True, "outcome": "accepted"}
            assert seen[-1].url.port == config.MAIN_SERVER_PORT

            r_ag = await client.post(
                "/console/commissions/task-1/answer",
                json={"question_id": "a1", "choice": "yes"},
                headers=write_headers,
            )
            assert r_ag.status_code == 200 and r_ag.json() == {"success": True, "via": "agent"}
            assert seen[-1].url.port == config.TOOL_SERVER_PORT

            # 5. Remote backend blocks rollback and card answers with 501.
            monkeypatch.setattr(console_proxy, "_remote", lambda: True)
            assert (
                await client.post("/console/self-settings/changes/chg-1/rollback", json={}, headers=write_headers)
            ).status_code == 501
            assert (
                await client.post("/console/commissions/self-settings:Lan:q1/answer", json={}, headers=write_headers)
            ).status_code == 501
    finally:
        await upstream.aclose()


# ---------------------------------------------------------------------------
# 8. app/main_server/web_app.py router wiring
# ---------------------------------------------------------------------------


def test_web_app_registers_self_settings_router_before_pages_router():
    source = (REPO_ROOT / "app" / "main_server" / "web_app.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports_self_settings = any(
        isinstance(node, ast.ImportFrom) and node.module == "main_routers.self_settings_router"
        for node in ast.walk(tree)
    )
    assert imports_self_settings
    include_self_settings = source.index("app.include_router(self_settings_router)")
    include_pages = source.index("app.include_router(pages_router)")
    assert include_self_settings < include_pages
