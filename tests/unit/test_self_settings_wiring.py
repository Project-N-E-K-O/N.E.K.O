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
import contextlib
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

    monkeypatch.setattr(websocket_router, "get_config_manager", SimpleNamespace)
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

        # When tool_server is down or returns 502 while local cards wait, /questions still returns local cards.
        class _DownClient:
            async def get(self, *_args, **_kwargs):
                raise httpx.ConnectError("agent_server down")

        class _ErrorClient:
            async def get(self, *_args, **_kwargs):
                return SimpleNamespace(is_success=False, status_code=503)

        monkeypatch.setattr(agent_router, "_get_http_client", lambda: _DownClient())
        assert await agent_router.proxy_questions() == {"questions": [ss_row], "agent_unreadable": True}
        monkeypatch.setattr(agent_router, "_get_http_client", lambda: _ErrorClient())
        assert await agent_router.proxy_questions() == {"questions": [ss_row], "agent_unreadable": True}
        # With no waiting local cards, tool_server outage still surfaces 502.
        cards_mod.waiting_rows = lambda: []
        down_empty = await agent_router.proxy_questions()
        assert down_empty.status_code == 502
        cards_mod.waiting_rows = lambda: [ss_row]
        monkeypatch.setattr(agent_router, "_get_http_client", lambda: client)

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
        with contextlib.suppress(asyncio.CancelledError):
            await task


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

            # Even when agent_server is down (NekoPower OFF), self-settings cards still come back marked agent_unreadable.
            agent_down = True
            r_q_off = await client.get("/console/questions", headers=read_headers)
            assert r_q_off.status_code == 200
            assert r_q_off.json()["agent_unreadable"] is True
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

            # 5. Remote backend still forwards self-settings answers & rollbacks to main_server,
            # while blocking nekopower-enable and task-agent commission answers with 501.
            monkeypatch.setattr(console_proxy, "_remote", lambda: True)
            rollback_response = httpx.Response(200, json={"success": True, "change": {"change_id": "chg-1"}})
            r_remote_rb = await client.post(
                "/console/self-settings/changes/chg-1/rollback",
                json={"force": False},
                headers=write_headers,
            )
            assert r_remote_rb.status_code == 200 and r_remote_rb.json()["success"] is True
            assert seen[-1].url.port == config.MAIN_SERVER_PORT

            r_remote_ss = await client.post(
                "/console/commissions/self-settings:Lan:q1/answer",
                json={"question_id": "q1", "choice": "once"},
                headers=write_headers,
            )
            assert r_remote_ss.status_code == 200 and r_remote_ss.json() == {"success": True, "outcome": "accepted"}
            assert seen[-1].url.port == config.MAIN_SERVER_PORT

            r_remote_enable = await client.post(
                "/console/commissions/nekopower-enable:Lan:q1/answer",
                json={"question_id": "q1", "choice": "once"},
                headers=write_headers,
            )
            assert r_remote_enable.status_code == 501
            assert r_remote_enable.json()["detail"] == {"code": "remote_backend"}

            r_remote_task = await client.post(
                "/console/commissions/task-1/answer",
                json={"question_id": "a1", "choice": "yes"},
                headers=write_headers,
            )
            assert r_remote_task.status_code == 501
            assert r_remote_task.json()["detail"] == {"code": "remote_backend"}
    finally:
        await upstream.aclose()


def test_agent_router_remote_mode_allows_only_self_settings_answers_with_csrf_and_origin(monkeypatch):
    """Under NEKO_ACTIVITY_TRACKER_REMOTE=1, only self-settings card answers bypass 501 while keeping CSRF/Origin."""
    from fastapi.testclient import TestClient
    from main_routers.system_router import _shared as system_shared

    monkeypatch.setenv("NEKO_ACTIVITY_TRACKER_REMOTE", "1")
    monkeypatch.delenv("ACTIVITY_TRACKER_REMOTE", raising=False)
    monkeypatch.setattr(agent_router, "get_session_manager", lambda: {"Lan": SimpleNamespace()})

    received: list[tuple[str, dict]] = []

    async def _fake_answer_card(task_id: str, *, question_id: str = "", choice: str = "", text: str = "", session_manager=None):
        del session_manager
        received.append((task_id, {"question_id": question_id, "choice": choice, "text": text}))
        return {"success": True, "status_code": 200, "outcome": "accepted"}

    cards_mod = types.ModuleType("main_logic.self_settings.cards")
    cards_mod.is_task_id = lambda tid: isinstance(tid, str) and tid.startswith("self-settings:")
    cards_mod.waiting_rows = lambda: []
    cards_mod.answer_card = _fake_answer_card
    _install_fake_self_settings(monkeypatch, cards_mod=cards_mod)

    app = FastAPI()
    app.include_router(agent_router.router)
    client = TestClient(app)

    valid_headers = {
        "Origin": "http://testserver",
        "X-CSRF-Token": system_shared.AUTOSTART_CSRF_TOKEN,
    }

    # 1. Raw and percent-encoded self-settings card answers succeed with valid CSRF + same-origin.
    r_raw = client.post(
        "/api/agent/commissions/self-settings:Lan:q-42/answer",
        json={"question_id": "q-42", "choice": "once"},
        headers=valid_headers,
    )
    assert r_raw.status_code == 200 and r_raw.json() == {"success": True, "outcome": "accepted"}

    r_enc = client.post(
        "/api/agent/commissions/self-settings%3ALan%3Aq-42/answer",
        json={"question_id": "q-42", "choice": "deny"},
        headers=valid_headers,
    )
    assert r_enc.status_code == 200 and r_enc.json() == {"success": True, "outcome": "accepted"}
    assert [tid for tid, _ in received] == ["self-settings:Lan:q-42", "self-settings:Lan:q-42"]

    # 2. Missing CSRF or cross-origin on self-settings answer is still rejected with 403.
    r_no_csrf = client.post(
        "/api/agent/commissions/self-settings:Lan:q-42/answer",
        json={"question_id": "q-42", "choice": "once"},
        headers={"Origin": "http://testserver"},
    )
    assert r_no_csrf.status_code == 403
    assert r_no_csrf.json().get("error_code") == "csrf_validation_failed"

    r_cross_origin = client.post(
        "/api/agent/commissions/self-settings:Lan:q-42/answer",
        json={"question_id": "q-42", "choice": "once"},
        headers={"Origin": "https://evil.example", "X-CSRF-Token": system_shared.AUTOSTART_CSRF_TOKEN},
    )
    assert r_cross_origin.status_code == 403
    assert r_cross_origin.json().get("error_code") == "csrf_validation_failed"

    # 3. nekopower-enable and task-agent commission answers stay blocked with 501 in remote mode.
    r_enable = client.post(
        "/api/agent/commissions/nekopower-enable:Lan:q-42/answer",
        json={"question_id": "q-42", "choice": "once"},
        headers=valid_headers,
    )
    assert r_enable.status_code == 501
    assert "NEKO_ACTIVITY_TRACKER_REMOTE" in r_enable.json().get("error", "")

    r_task = client.post(
        "/api/agent/commissions/task-1/answer",
        json={"question_id": "a1", "choice": "once"},
        headers=valid_headers,
    )
    assert r_task.status_code == 501
    assert "NEKO_ACTIVITY_TRACKER_REMOTE" in r_task.json().get("error", "")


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
    assert 'except ModuleNotFoundError' not in source.split("self_settings_router")[1][:200]
    include_self_settings = source.index("app.include_router(self_settings_router)")
    include_pages = source.index("app.include_router(pages_router)")
    assert include_self_settings < include_pages


# ---------------------------------------------------------------------------
# 9. Real end-to-end integration (zero mocks on main_logic.self_settings)
# ---------------------------------------------------------------------------


def _setup_real_self_settings_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    session_manager: dict | None = None,
):
    """Wire real ConfigManager, utils.preferences, SelfSettingsLedger, and L3 host hooks in tmp_path."""
    from main_logic.self_settings import cards as real_cards
    from main_logic.self_settings import ledger as real_ledger_mod
    from main_logic.self_settings import service as real_service
    from main_routers import self_settings_router
    from utils import preferences as real_prefs
    from utils import preferences_audit

    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    monkeypatch.setattr("utils.config_manager._config_manager", cm)
    monkeypatch.setattr(real_prefs, "_config_manager", cm)
    from contextlib import contextmanager

    @contextmanager
    def _test_attribution():
        yield {"key": "test-owner", "user_id": "u1", "community": "local"}

    monkeypatch.setattr(preferences_audit, "_attribution_factory", _test_attribution)

    ledger = real_ledger_mod.SelfSettingsLedger(tmp_path / "self_settings_ledger.db")
    real_ledger_mod.set_default_ledger(ledger)
    real_cards.reset_for_tests()

    sm = session_manager if session_manager is not None else {}
    role_state = {name: SimpleNamespace(session_manager=mgr) for name, mgr in sm.items()}

    async def _noop(*_args, **_kwargs):
        return None

    init_shared_state(
        role_state=role_state,
        steamworks=None,
        templates=None,
        config_manager=cm,
        initialize_character_data=_noop,
        switch_current_catgirl_fast=_noop,
        init_one_catgirl=_noop,
        remove_one_catgirl=_noop,
    )
    self_settings_router._install_self_settings_host_hooks()
    return cm, ledger, real_service, real_cards, real_prefs, self_settings_router


def test_self_settings_router_installs_all_l3_host_hooks():
    from main_logic.self_settings import service as real_service
    from main_routers import self_settings_router

    self_settings_router._install_self_settings_host_hooks()
    expected_hooks = {
        "get_session_manager",
        "get_config_manager",
        "get_init_one_catgirl",
        "get_initialize_character_data",
        "apply_noise_reduction_if_current",
        "ui_language_sync_lock",
        "persist_ui_language_and_sync",
        "apply_character_language_preference",
        "read_character_language_preference",
        "refresh_character_voice",
        "is_voice_session_starting",
        "send_reload_page_notice",
        "clear_character_recent_history",
        "append_profile_rename_event",
        "ugc_sync_lock",
    }
    assert expected_hooks <= set(real_service._HOST_HOOKS.keys())


@pytest.mark.asyncio
async def test_self_settings_reload_hook_propagates_bool_and_persona_code():
    from main_logic.self_settings import service as real_service
    from main_routers import self_settings_router

    self_settings_router._install_self_settings_host_hooks()
    send_reload = real_service._HOST_HOOKS["send_reload_page_notice"]

    # Disconnected manager returns False so reload_pending is not armed falsely.
    assert await send_reload(SimpleNamespace(websocket=None), "人格设定已更新，页面即将刷新") is False

    # Connected socket receives RELOAD_PAGE_PERSONA and returns True.
    class _State:
        CONNECTED = "CONNECTED"

    sent_payloads: list[dict] = []

    class _ConnectedWS:
        client_state = _State.CONNECTED

        async def send_text(self, raw: str) -> None:
            sent_payloads.append(json.loads(raw))

    # Give client_state an attribute CONNECTED matching Starlette WebSocketState.
    ws = _ConnectedWS()
    ws.client_state = SimpleNamespace(CONNECTED="CONNECTED")
    ws.client_state.CONNECTED = ws.client_state
    assert await send_reload(SimpleNamespace(websocket=ws), "人格设定已更新，页面即将刷新") is True
    assert len(sent_payloads) == 1
    assert sent_payloads[0]["type"] == "reload_page"
    assert json.loads(sent_payloads[0]["message"])["code"] == "RELOAD_PAGE_PERSONA"


@pytest.mark.asyncio
async def test_e2e_tool_calling_low_write_audit_origin_ws_ledger_and_undo(tmp_path, monkeypatch):
    """End-to-end LOW write via tool_calling -> real self_settings -> preferences/WS/ledger/undo."""
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    monkeypatch.setattr(public_knowledge, "tool_available", lambda: False)
    monkeypatch.setattr(public_knowledge, "add_availability_listener", lambda _owner: None)

    class _ChatWS:
        def __init__(self) -> None:
            self.sent: list[dict] = []

        async def send_text(self, payload: str) -> None:
            self.sent.append(json.loads(payload))

    mgr = object.__new__(ToolCallingMixin)
    mgr.lanlan_name = "Lanlan"
    mgr.user_language = "zh"
    mgr.agent_flags = {"agent_enabled": False}
    mgr._is_agent_enabled = lambda: False
    mgr.tool_registry = ToolRegistry()
    mgr.websocket = SimpleNamespace(send_json=AsyncMock())
    mgr.current_speech_id = "turn-1"
    mgr._latest_user_utterance = "把主动搭话间隔改成30秒"
    mgr._turn_acted_through_tools = False
    mgr._turn_has_spoken = False
    mgr._fire_task = lambda coro: coro.close()

    cm, ledger, real_service, real_cards, real_prefs, _router = _setup_real_self_settings_runtime(
        tmp_path, monkeypatch, session_manager={"Lanlan": mgr}
    )
    # Seed initial conversation settings so baseline revision exists.
    seed = real_prefs.save_global_conversation_settings_versioned(
        {"proactiveChatEnabled": True, "proactiveChatInterval": 15, "subtitleEnabled": False},
        audit_origin="baseline",
    )
    assert seed.success is True

    chat_ws = _ChatWS()
    chat_avatar_connections.register_chat_avatar_connection(chat_ws)
    try:
        mgr._register_builtin_tools()
        assert mgr.tool_registry.get("self_settings") is not None

        # Pure read-only get leaves _turn_acted_through_tools False.
        get_res = await mgr._on_tool_call(
            ToolCall(name="self_settings", arguments={"action": "get", "key": "proactiveChatInterval"}, call_id="e1")
        )
        assert "15" in get_res.output
        assert mgr._turn_acted_through_tools is False

        # LOW write applies directly with audit_origin="system", broadcasts WS, and writes SQLite ledger.
        set_res = await mgr._on_tool_call(
            ToolCall(
                name="self_settings",
                arguments={"action": "set", "key": "proactiveChatInterval", "value": "30"},
                call_id="e2",
            )
        )
        assert mgr._turn_acted_through_tools is True
        assert "30" in set_res.output

        snap = await real_prefs.aload_global_conversation_settings_snapshot()
        assert snap.settings["proactiveChatInterval"] == 30

        journal = real_prefs.pending_settings_changes()
        interval_entries = [
            entry
            for entry in journal
            if (entry.get("payload") or {}).get("settings", {}).get("proactiveChatInterval") == 30
        ]
        assert interval_entries
        assert interval_entries[-1]["payload"]["origin"] == "system"
        assert interval_entries[-1]["payload"]["previous"]["proactiveChatInterval"] == 15

        assert len(chat_ws.sent) == 1
        assert chat_ws.sent[0]["type"] == "conversation_settings_changed"
        assert chat_ws.sent[0]["revision"] == snap.revision
        assert chat_ws.sent[0]["changed_keys"] == ["proactiveChatInterval"]

        changes = await ledger.list_changes(limit=10)
        assert len(changes) == 1
        assert changes[0]["setting_key"] == "proactiveChatInterval"
        assert changes[0]["old_value"] == 15
        assert changes[0]["new_value"] == 30
        assert changes[0]["status"] == "applied"
        assert changes[0]["via"] == "tool"

        # Undo via tool_calling reverts value, marks ledger row reverted, and broadcasts again.
        mgr._latest_user_utterance = "把刚才的改动改回去"
        undo_res = await mgr._on_tool_call(
            ToolCall(name="self_settings", arguments={"action": "undo"}, call_id="e3")
        )
        assert "15" in undo_res.output
        snap_after = await real_prefs.aload_global_conversation_settings_snapshot()
        assert snap_after.settings["proactiveChatInterval"] == 15
        assert len(chat_ws.sent) == 2
        assert chat_ws.sent[1]["revision"] == snap_after.revision

        reverted = await ledger.get_change(changes[0]["change_id"])
        assert reverted is not None and reverted["status"] == "reverted"
        assert reverted["reverted_by_change_id"] is not None
    finally:
        chat_avatar_connections.unregister_chat_avatar_connection(chat_ws)
        real_cards.reset_for_tests()
        from main_logic.self_settings import ledger as real_ledger_mod

        real_ledger_mod.set_default_ledger(None)


@pytest.mark.asyncio
async def test_e2e_persona_and_medium_card_console_answer_ledger_and_drift_rollback(tmp_path, monkeypatch):
    """End-to-end card flow: tool_calling -> card frame -> /api/agent/questions & /console/questions -> answer -> ledger -> 409 drift rollback."""
    import config

    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    monkeypatch.setattr(public_knowledge, "tool_available", lambda: False)
    monkeypatch.setattr(public_knowledge, "add_availability_listener", lambda _owner: None)
    nekopower_enable.reset_for_tests()

    ws_frames: list[dict] = []
    callbacks: list[dict] = []

    class _CardWS:
        async def send_json(self, payload: dict) -> None:
            ws_frames.append(payload)

    mgr = object.__new__(ToolCallingMixin)
    mgr.lanlan_name = "小八"
    mgr.user_language = "zh"
    mgr.agent_flags = {"agent_enabled": False}
    mgr._is_agent_enabled = lambda: False
    mgr.tool_registry = ToolRegistry()
    mgr.websocket = _CardWS()
    mgr.current_speech_id = "turn-card-1"
    mgr._latest_user_utterance = "以后叫我阿明"
    mgr._turn_acted_through_tools = False
    mgr._turn_has_spoken = False
    mgr._fire_task = lambda coro: coro.close()
    mgr.submit_proactive_callback = lambda payload: callbacks.append(payload)

    cm, ledger, _real_service, real_cards, real_prefs, self_settings_router = _setup_real_self_settings_runtime(
        tmp_path, monkeypatch, session_manager={"小八": mgr}
    )
    characters = await cm.aload_characters()
    original_user_name = characters["主人"]["档案名"]

    # Build real main_server FastAPI app and real plugin_server console_proxy FastAPI app.
    main_app = FastAPI()
    main_app.include_router(agent_router.router)
    main_app.include_router(self_settings_router.router)
    main_transport = httpx.ASGITransport(app=main_app, client=("127.0.0.1", 49100))

    async def _console_upstream_dispatch(request: httpx.Request) -> httpx.Response:
        if request.url.port == config.TOOL_SERVER_PORT:
            raise httpx.ConnectError("agent_server off (NekoPower OFF)")
        if request.url.port == config.MAIN_SERVER_PORT:
            async with httpx.AsyncClient(
                transport=main_transport,
                base_url=f"http://127.0.0.1:{config.MAIN_SERVER_PORT}",
            ) as main_client:
                return await main_client.request(
                    request.method,
                    str(request.url),
                    content=request.content,
                    headers=dict(request.headers),
                )
        return httpx.Response(404, json={"detail": "unhandled"})

    upstream_client = httpx.AsyncClient(transport=httpx.MockTransport(_console_upstream_dispatch))
    monkeypatch.setattr(console_proxy, "_http", lambda: upstream_client)
    monkeypatch.setattr(console_proxy, "_remote", lambda: False)

    console_app = FastAPI()
    register_exception_handlers(console_app)
    console_app.include_router(console_proxy.router)
    console_app.add_middleware(HostOriginGuardMiddleware)

    page = "http://127.0.0.1:48916"
    read_headers = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "Referer": f"{page}/ui/"}
    write_headers = {"Origin": page, "X-CSRF-Token": mutation_auth.AUTOSTART_CSRF_TOKEN}

    try:
        mgr._register_builtin_tools()

        # 1. PERSONA write emits confirmation card with options+choices and line+question.
        await mgr._on_tool_call(
            ToolCall(
                name="self_settings",
                arguments={"action": "set", "request": "以后叫我阿明"},
                call_id="p1",
            )
        )
        assert mgr._turn_acted_through_tools is True
        assert len(ws_frames) == 1
        card_msg = ws_frames[0]
        assert card_msg["type"] == "nekopower_question"
        assert card_msg["task_id"].startswith("self-settings:")
        q = card_msg["question"]
        assert q["category"] == "self_persona"
        assert q["options"] == ["once", "deny"]
        assert q["choices"] == ["once", "deny"]
        assert q["line"] and q["question"] == q["line"]
        assert q["detail"]["setting_change"]["diffs"]

        # 2. Both /api/agent/questions (local_only) and /console/questions see the card (even with agent_server off).
        local_q = await agent_router.proxy_questions(local_only=True)
        assert [r["task_id"] for r in local_q["questions"]] == [card_msg["task_id"]]

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=console_app, client=("127.0.0.1", 49101)),
            base_url=page,
        ) as console_client:
            r_q = await console_client.get("/console/questions", headers=read_headers)
            assert r_q.status_code == 200
            assert [r["task_id"] for r in r_q.json()["questions"]] == [card_msg["task_id"]]

            # 3. Approve through /console/commissions/{id}/answer -> main_server /api/agent/commissions/{id}/answer.
            r_ans = await console_client.post(
                f"/console/commissions/{card_msg['task_id']}/answer",
                json={"question_id": q["id"], "choice": "once"},
                headers=write_headers,
            )
            assert r_ans.status_code == 200
            ans_body = r_ans.json()
            assert ans_body["success"] is True
            assert ans_body["outcome"] == "accepted"
            change_id = ans_body["change"]["change_id"]

            # Verify mutation applied, closed frame sent, proactive callback delivered, and ledger visible via console.
            chars_after = await cm.aload_characters()
            assert chars_after["主人"]["档案名"] == "阿明"
            assert ws_frames[-1]["question"] is None
            assert len(callbacks) == 1
            assert callbacks[0]["channel"] == "self_settings"

            r_list = await console_client.get("/console/self-settings/changes", headers=read_headers)
            assert r_list.status_code == 200
            assert r_list.json()["changes"][0]["change_id"] == change_id

            # 4. Simulate external manual drift -> rollback returns 409 setting_drifted, then force=True succeeds.
            chars_after["主人"]["档案名"] = "手工修改"
            await cm.asave_characters(chars_after)

            r_drift = await console_client.post(
                f"/console/self-settings/changes/{change_id}/rollback",
                json={"force": False},
                headers=write_headers,
            )
            assert r_drift.status_code == 409
            drift_body = r_drift.json()
            assert drift_body["code"] == "setting_drifted"
            assert drift_body["current_value"] == "手工修改"
            assert drift_body["expected_value"] == "阿明"

            r_force = await console_client.post(
                f"/console/self-settings/changes/{change_id}/rollback",
                json={"force": True},
                headers=write_headers,
            )
            assert r_force.status_code == 200
            assert r_force.json()["success"] is True
            chars_restored = await cm.aload_characters()
            assert chars_restored["主人"]["档案名"] == original_user_name

        # 5. MEDIUM setting (autoMemoryRecallEnabled) also emits a card with options+choices and applies on answer.
        ws_frames.clear()
        mgr._latest_user_utterance = "关掉记忆自动召回"
        await mgr._on_tool_call(
            ToolCall(
                name="self_settings",
                arguments={"action": "set", "key": "autoMemoryRecallEnabled", "value": "false"},
                call_id="m1",
            )
        )
        assert len(ws_frames) == 1
        med_card = ws_frames[0]
        assert med_card["question"]["category"] == "self_setting"
        assert med_card["question"]["options"] == ["once", "deny"]
        assert med_card["question"]["choices"] == ["once", "deny"]
        med_ans = await agent_router.proxy_commission_answer(
            med_card["task_id"],
            {"question_id": med_card["question"]["id"], "choice": "once"},
        )
        assert med_ans["success"] is True and med_ans["outcome"] == "accepted"
        snap_med = await real_prefs.aload_global_conversation_settings_snapshot()
        assert snap_med.settings["autoMemoryRecallEnabled"] is False
    finally:
        await upstream_client.aclose()
        nekopower_enable.reset_for_tests()
        real_cards.reset_for_tests()
        from main_logic.self_settings import ledger as real_ledger_mod

        real_ledger_mod.set_default_ledger(None)


@pytest.mark.asyncio
async def test_e2e_cross_server_real_sidecar_prefilter_promised_and_suppression(tmp_path, monkeypatch):
    """End-to-end cross_server -> real looks_like_self_settings_turn + check_turn_sidecar."""
    from main_logic.self_settings import sidecar as real_sidecar

    mgr = SimpleNamespace(
        lanlan_name="Lan",
        agent_flags={"agent_enabled": False},
        websocket=SimpleNamespace(send_json=AsyncMock()),
        submit_proactive_callback=lambda _payload: None,
    )
    sessions = {"Lan": mgr}
    _cm, ledger, _real_service, real_cards, real_prefs, _router = _setup_real_self_settings_runtime(
        tmp_path, monkeypatch, session_manager=sessions
    )
    real_prefs.save_global_conversation_settings_versioned({"subtitleEnabled": False}, audit_origin="baseline")

    llm_calls: list[tuple[str, str]] = []
    taskbrain_calls: list[str] = []

    async def _fake_eval(*, user_text: str, reply_text: str, config_manager=None):
        del config_manager
        llm_calls.append((user_text, reply_text))
        return {
            "verdict": "promised",
            "action": "set",
            "key": "subtitleEnabled",
            "value": True,
            "request": "打开字幕",
        }

    async def _memory(*_args, **_kwargs):
        return True, "", {}

    async def _turn_check(lanlan_name, trigger, messages, *, conversation_id=None, language=None):
        del lanlan_name, messages, conversation_id, language
        taskbrain_calls.append(trigger)
        return True

    monkeypatch.setattr(real_sidecar, "_evaluate_turn_with_recognition_llm", _fake_eval)
    monkeypatch.setattr(cross_server, "_post_memory_server", _memory)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", _turn_check)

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
        # 1. Ordinary chat turn: 0-token prefilter skips LLM and falls through to TaskBrain.
        queue.put_nowait({"type": "user", "data": {"data": "今天天气真好啊", "input_type": "transcript"}})
        queue.put_nowait({"type": "json", "data": {"type": "gemini_response", "text": "是呀阳光不错", "isNewMessage": True}})
        queue.put_nowait({"type": "system", "data": "turn end"})
        await _drain_queue(queue)

        assert llm_calls == []
        assert taskbrain_calls == ["turn_end"]

        # 2. Promised self-settings turn (NekoPower OFF): applies subtitleEnabled=True, writes ledger, suppresses TaskBrain.
        taskbrain_calls.clear()
        queue.put_nowait({"type": "user", "data": {"data": "帮我把字幕打开", "input_type": "transcript"}})
        queue.put_nowait({"type": "json", "data": {"type": "gemini_response", "text": "好的，马上打开", "isNewMessage": True}})
        queue.put_nowait({"type": "system", "data": "turn end"})
        await _drain_queue(queue)

        assert len(llm_calls) == 1
        assert taskbrain_calls == []
        snap = await real_prefs.aload_global_conversation_settings_snapshot()
        assert snap.settings["subtitleEnabled"] is True
        changes = await ledger.list_changes(limit=5)
        assert len(changes) == 1
        assert changes[0]["setting_key"] == "subtitleEnabled"
        assert changes[0]["via"] == "sidecar"
        assert changes[0]["new_value"] is True
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        real_cards.reset_for_tests()
        from main_logic.self_settings import ledger as real_ledger_mod

        real_ledger_mod.set_default_ledger(None)


async def _await_turn_end_checks(lanlan_name: str, *, timeout: float = 2.0) -> None:
    """Deterministically await spawned turn-end check tasks for ``lanlan_name``."""
    target_name = f"turn-end-check-{lanlan_name}"
    for _ in range(3):
        pending = [t for t in asyncio.all_tasks() if t.get_name() == target_name and not t.done()]
        if not pending:
            return
        await asyncio.wait_for(asyncio.gather(*pending), timeout=timeout)


@pytest.mark.asyncio
async def test_cross_server_slow_sidecar_does_not_block_queue_or_memory_cache(monkeypatch):
    """A slow sidecar LLM call must run off the sync connector loop without stalling subsequent turns."""
    sidecar_started = asyncio.Event()
    sidecar_release = asyncio.Event()
    memory_calls: list[list[dict]] = []
    taskbrain_calls: list[str] = []

    def _prefilter(_user_text: str, _reply_text: str) -> bool:
        return True

    async def _slow_sidecar(*, lanlan_name: str, lang: str, user_text: str, reply_text: str, session_manager=None) -> bool:
        del lanlan_name, lang, user_text, reply_text, session_manager
        sidecar_started.set()
        await sidecar_release.wait()
        return True

    sidecar_mod = types.ModuleType("main_logic.self_settings.sidecar")
    sidecar_mod.looks_like_self_settings_turn = _prefilter
    sidecar_mod.check_turn_sidecar = _slow_sidecar
    _install_fake_self_settings(monkeypatch, sidecar_mod=sidecar_mod)

    async def _memory(_endpoint, _lanlan_name, messages, **_kwargs):
        memory_calls.append(list(messages))
        return True, "", {}

    async def _turn_check(lanlan_name, trigger, messages, *, conversation_id=None, language=None):
        del lanlan_name, messages, conversation_id, language
        taskbrain_calls.append(trigger)
        return True

    monkeypatch.setattr(cross_server, "_post_memory_server", _memory)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", _turn_check)

    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        cross_server.run_sync_connector(
            queue,
            "Lan",
            config={"monitor": False, "bullet": False},
            user_language_provider=lambda: "zh",
        )
    )
    try:
        # Turn 1 triggers slow sidecar.
        queue.put_nowait({"type": "user", "data": {"data": "帮我打开字幕", "input_type": "transcript"}})
        queue.put_nowait({"type": "json", "data": {"type": "gemini_response", "text": "好的", "isNewMessage": True}})
        queue.put_nowait({"type": "system", "data": "turn end"})
        await asyncio.wait_for(sidecar_started.wait(), timeout=2.0)

        # While sidecar is still blocked, turn 1's memory write AND turn 2 must proceed immediately!
        queue.put_nowait({"type": "user", "data": {"data": "继续聊下一句", "input_type": "transcript"}})
        queue.put_nowait({"type": "json", "data": {"type": "gemini_response", "text": "收到啦", "isNewMessage": True}})
        queue.put_nowait({"type": "system", "data": "turn end", "acted_through_tools": True})
        await _drain_queue(queue)

        assert len(memory_calls) >= 2
        assert not sidecar_release.is_set()
        sidecar_release.set()
        await _await_turn_end_checks("Lan")
        assert taskbrain_calls == []
    finally:
        sidecar_release.set()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_e2e_cross_server_discards_stale_sidecar_on_new_transcript_only(tmp_path, monkeypatch):
    """End-to-end: a newer user transcript alone invalidates a slow sidecar and lets unhandled turns reach TaskBrain."""
    from main_logic.self_settings import sidecar as real_sidecar

    mgr = SimpleNamespace(
        lanlan_name="Lan",
        agent_flags={"agent_enabled": False},
        websocket=SimpleNamespace(send_json=AsyncMock()),
        submit_proactive_callback=lambda _payload: None,
    )
    sessions = {"Lan": mgr}
    _cm, ledger, _real_service, real_cards, real_prefs, _router = _setup_real_self_settings_runtime(
        tmp_path, monkeypatch, session_manager=sessions
    )
    real_prefs.save_global_conversation_settings_versioned({"subtitleEnabled": False}, audit_origin="baseline")

    eval_started = asyncio.Event()
    eval_release = asyncio.Event()
    taskbrain_calls: list[str] = []

    async def _slow_eval(*, user_text: str, reply_text: str, config_manager=None):
        del user_text, reply_text, config_manager
        eval_started.set()
        await eval_release.wait()
        return {
            "verdict": "promised",
            "action": "set",
            "key": "subtitleEnabled",
            "value": True,
            "request": "打开字幕",
        }

    async def _memory(*_args, **_kwargs):
        return True, "", {}

    async def _turn_check(lanlan_name, trigger, messages, *, conversation_id=None, language=None):
        del lanlan_name, messages, conversation_id, language
        taskbrain_calls.append(trigger)
        return True

    monkeypatch.setattr(real_sidecar, "_evaluate_turn_with_recognition_llm", _slow_eval)
    monkeypatch.setattr(cross_server, "_post_memory_server", _memory)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", _turn_check)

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
        # Turn 1 ends without tool call -> triggers slow sidecar intending to set subtitleEnabled=True.
        queue.put_nowait({"type": "user", "data": {"data": "帮我把字幕打开", "input_type": "transcript"}})
        queue.put_nowait({"type": "json", "data": {"type": "gemini_response", "text": "好的马上打开", "isNewMessage": True}})
        queue.put_nowait({"type": "system", "data": "turn end"})
        await asyncio.wait_for(eval_started.wait(), timeout=2.0)

        # Only a new user transcript arrives (NO setting write).
        queue.put_nowait({"type": "user", "data": {"data": "算了先聊别的", "input_type": "transcript"}})
        queue.put_nowait({"type": "json", "data": {"type": "gemini_response", "text": "好呀", "isNewMessage": True}})
        queue.put_nowait({"type": "system", "data": "turn end", "acted_through_tools": True})
        await _drain_queue(queue)

        # Release Turn 1's slow sidecar: it MUST discard the setting write and return False.
        eval_release.set()
        await _await_turn_end_checks("Lan")

        snap = await real_prefs.aload_global_conversation_settings_snapshot()
        assert snap.settings["subtitleEnabled"] is False
        changes = await ledger.list_changes(limit=10)
        assert all(c["via"] != "sidecar" for c in changes)
        # Stale sidecar did NOT handle turn 1, so turn check is not suppressed.
        assert taskbrain_calls == ["turn_end"]
    finally:
        eval_release.set()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        real_cards.reset_for_tests()
        from main_logic.self_settings import ledger as real_ledger_mod

        real_ledger_mod.set_default_ledger(None)


@pytest.mark.asyncio
async def test_e2e_cross_server_discards_stale_sidecar_on_setting_write_only(tmp_path, monkeypatch):
    """End-to-end: a newer setting write alone (without new transcript) invalidates a slow sidecar."""
    from main_logic.self_settings import sidecar as real_sidecar

    mgr = SimpleNamespace(
        lanlan_name="Lan",
        agent_flags={"agent_enabled": False},
        websocket=SimpleNamespace(send_json=AsyncMock()),
        submit_proactive_callback=lambda _payload: None,
    )
    sessions = {"Lan": mgr}
    _cm, ledger, real_service, real_cards, real_prefs, _router = _setup_real_self_settings_runtime(
        tmp_path, monkeypatch, session_manager=sessions
    )
    real_prefs.save_global_conversation_settings_versioned(
        {"subtitleEnabled": False, "focusModeEnabled": False},
        audit_origin="baseline",
    )

    eval_started = asyncio.Event()
    eval_release = asyncio.Event()
    taskbrain_calls: list[str] = []

    async def _slow_eval(*, user_text: str, reply_text: str, config_manager=None):
        del user_text, reply_text, config_manager
        eval_started.set()
        await eval_release.wait()
        return {
            "verdict": "promised",
            "action": "set",
            "key": "subtitleEnabled",
            "value": True,
            "request": "打开字幕",
        }

    async def _memory(*_args, **_kwargs):
        return True, "", {}

    async def _turn_check(lanlan_name, trigger, messages, *, conversation_id=None, language=None):
        del lanlan_name, messages, conversation_id, language
        taskbrain_calls.append(trigger)
        return True

    monkeypatch.setattr(real_sidecar, "_evaluate_turn_with_recognition_llm", _slow_eval)
    monkeypatch.setattr(cross_server, "_post_memory_server", _memory)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", _turn_check)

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
        # Turn 1 ends without tool call -> triggers slow sidecar intending to set subtitleEnabled=True.
        queue.put_nowait({"type": "user", "data": {"data": "帮我把字幕打开", "input_type": "transcript"}})
        queue.put_nowait({"type": "json", "data": {"type": "gemini_response", "text": "好的马上打开", "isNewMessage": True}})
        queue.put_nowait({"type": "system", "data": "turn end"})
        await asyncio.wait_for(eval_started.wait(), timeout=2.0)

        # Only a setting write occurs (NO new user transcript on queue).
        _, acted = await real_service.execute_tool_call(
            lanlan_name="Lan",
            lang="zh",
            arguments={"action": "set", "key": "focusModeEnabled", "value": True},
            raw_user_text="开启专注模式",
            websocket=mgr.websocket,
            session_manager=sessions,
        )
        assert acted is True

        # Release Turn 1's slow sidecar: it MUST discard its write without touching subtitleEnabled.
        eval_release.set()
        await _await_turn_end_checks("Lan")

        snap = await real_prefs.aload_global_conversation_settings_snapshot()
        assert snap.settings["subtitleEnabled"] is False
        assert snap.settings["focusModeEnabled"] is True
        changes = await ledger.list_changes(limit=10)
        assert all(c["via"] != "sidecar" for c in changes)
        assert taskbrain_calls == ["turn_end"]
    finally:
        eval_release.set()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        real_cards.reset_for_tests()
        from main_logic.self_settings import ledger as real_ledger_mod

        real_ledger_mod.set_default_ledger(None)


@pytest.mark.asyncio
async def test_cross_server_stale_before_start_returns_false_for_taskbrain():
    """When a turn is already stale before sidecar starts, _maybe_run_self_settings_sidecar must return False."""
    messages = [
        {"role": "user", "content": "Translate subtitles into French"},
        {"role": "assistant", "content": "Sure, translating now"},
    ]
    handled = await cross_server._maybe_run_self_settings_sidecar(
        "Lan",
        messages,
        language="en",
        is_stale=lambda: True,
    )
    assert handled is False


@pytest.mark.asyncio
async def test_websocket_router_reconnect_waits_for_reload_swap_under_websocket_lock(monkeypatch):
    """A WebSocket reconnect during a reload swap must bind to the new manager under websocket_lock."""
    import main_routers.websocket_router as ws_router

    shared_lock = asyncio.Lock()
    old_mgr = SimpleNamespace(
        _reload_pending=True,
        websocket=None,
        websocket_lock=shared_lock,
        pending_agent_callbacks=[],
        cleanup=AsyncMock(),
    )
    new_mgr = SimpleNamespace(
        _reload_pending=True,
        websocket=None,
        websocket_lock=shared_lock,
        pending_agent_callbacks=[],
        cleanup=AsyncMock(),
    )
    sessions: dict[str, Any] = {"Lan": old_mgr}

    class _FakeWebSocket:
        client = ("127.0.0.1", 12345)

        def __init__(self):
            self.closed = False

        async def accept(self):
            return None

        async def receive_text(self):
            raise ws_router.WebSocketDisconnect(code=1000)

        async def receive(self):
            raise ws_router.WebSocketDisconnect(code=1000)

        async def close(self, **_kwargs):
            self.closed = True

    fake_ws = _FakeWebSocket()
    observed: dict[str, Any] = {}

    async def _spy_show_card(ws, name):
        observed["ws"] = ws
        observed["name"] = name
        observed["old_ws"] = old_mgr.websocket
        observed["new_ws"] = new_mgr.websocket
        observed["new_reload_pending"] = new_mgr._reload_pending

    session_ids: dict[str, Any] = {}
    monkeypatch.setattr(ws_router, "get_config_manager", lambda: SimpleNamespace())
    monkeypatch.setattr(ws_router, "get_session_manager", lambda: sessions)
    monkeypatch.setattr(ws_router, "get_session_id", lambda: session_ids)
    monkeypatch.setattr(ws_router, "_show_waiting_enable_card", _spy_show_card)

    # Hold shared_lock to simulate character_runtime swapping old_mgr -> new_mgr mid-reconnect.
    await shared_lock.acquire()
    connect_task = asyncio.create_task(ws_router.websocket_endpoint(fake_ws, "Lan"))
    # Give websocket_endpoint a chance to reach `async with ws_lock`.
    await asyncio.sleep(0.02)
    assert old_mgr.websocket is None
    assert new_mgr.websocket is None

    # Complete the swap and release the lock.
    sessions["Lan"] = new_mgr
    shared_lock.release()
    await asyncio.wait_for(connect_task, timeout=2.0)

    # Reconnecting socket must have bound to new_mgr and cleared its _reload_pending flag, not old_mgr.
    assert observed == {
        "ws": fake_ws,
        "name": "Lan",
        "old_ws": None,
        "new_ws": fake_ws,
        "new_reload_pending": False,
    }
    assert old_mgr.websocket is None
    assert new_mgr.websocket is fake_ws
    assert new_mgr._reload_pending is False
    new_mgr.cleanup.assert_awaited_once_with(expected_websocket=fake_ws)



