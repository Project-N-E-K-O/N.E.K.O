# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit tests for multi-window conversation settings broadcast and reload_page WS race fix."""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from main_routers import proactive_router
from main_routers.config_router import preferences as preferences_router
from main_routers.shared_state import init_shared_state
from tests.unit.test_character_persona_router import _make_config_manager
from tests.unit.test_preferences_concurrency import _Request, _use_preferences_file
from utils import chat_avatar_connections, preferences
from utils.cloudsave_runtime import bootstrap_local_cloudsave_environment


class _RecordingWS:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.messages: list[dict] = []

    async def send_text(self, payload: str) -> None:
        if self.fail:
            raise RuntimeError("closed socket")
        self.messages.append(json.loads(payload))


class _JsonRequest:
    def __init__(self, payload, *, query_params=None, headers=None) -> None:
        self._payload = payload
        self.query_params = query_params or {}
        self.headers = headers or {}

    async def json(self):
        return self._payload


@pytest.mark.unit
@pytest.mark.asyncio
async def test_notify_conversation_settings_changed_ui_language_revision_handling():
    """Include ui_language_revision only when provided, and tolerate broken sibling sockets."""
    healthy = _RecordingWS()
    broken = _RecordingWS(fail=True)
    chat_avatar_connections.register_chat_avatar_connection(healthy)
    chat_avatar_connections.register_chat_avatar_connection(broken)
    try:
        await chat_avatar_connections.notify_conversation_settings_changed(
            5,
            ("subtitleEnabled",),
        )
        await chat_avatar_connections.notify_conversation_settings_changed(
            5,
            ["ui.language"],
            ui_language="ja",
            ui_language_revision=42,
        )
    finally:
        chat_avatar_connections.unregister_chat_avatar_connection(healthy)
        chat_avatar_connections.unregister_chat_avatar_connection(broken)

    assert len(healthy.messages) == 2
    first, second = healthy.messages
    assert first == {
        "type": "conversation_settings_changed",
        "revision": 5,
        "changed_keys": ["subtitleEnabled"],
        "ui_language": None,
    }
    assert "ui_language_revision" not in first
    assert second == {
        "type": "conversation_settings_changed",
        "revision": 5,
        "changed_keys": ["ui.language"],
        "ui_language": "ja",
        "ui_language_revision": 42,
    }


@pytest.mark.unit
@pytest.mark.asyncio
async def test_notify_write_result_gates_on_revision_and_changed_keys():
    """Broadcast only when revision advances (or previous is None) and keys actually changed."""
    ws = _RecordingWS()
    chat_avatar_connections.register_chat_avatar_connection(ws)
    try:
        # Unchanged revision -> no broadcast.
        same_rev = preferences.ConversationSettingsWriteResult(
            success=True,
            conflict=False,
            previous=preferences.ConversationSettingsSnapshot(
                settings={"subtitleEnabled": False},
                revision=2,
                asr_decision=None,
            ),
            snapshot=preferences.ConversationSettingsSnapshot(
                settings={"subtitleEnabled": True},
                revision=2,
                asr_decision=None,
            ),
        )
        assert await chat_avatar_connections.notify_conversation_settings_write_result(same_rev) == []

        # Revision advanced but identical fields -> no broadcast.
        metadata_only = preferences.ConversationSettingsWriteResult(
            success=True,
            conflict=False,
            previous=preferences.ConversationSettingsSnapshot(
                settings={"subtitleEnabled": True},
                revision=2,
                asr_decision=None,
            ),
            snapshot=preferences.ConversationSettingsSnapshot(
                settings={"subtitleEnabled": True},
                revision=3,
                asr_decision=None,
            ),
        )
        assert await chat_avatar_connections.notify_conversation_settings_write_result(metadata_only) == []

        # previous is None with non-empty snapshot -> broadcasts all keys.
        no_prev = preferences.ConversationSettingsWriteResult(
            success=True,
            conflict=False,
            previous=None,
            snapshot=preferences.ConversationSettingsSnapshot(
                settings={"focusModeEnabled": True, "subtitleEnabled": False},
                revision=1,
                asr_decision=None,
            ),
        )
        keys = await chat_avatar_connections.notify_conversation_settings_write_result(no_prev)
        assert keys == ["focusModeEnabled", "subtitleEnabled"]

        # Type change (int 1 vs bool True) is detected as a real change.
        type_changed = preferences.ConversationSettingsWriteResult(
            success=True,
            conflict=False,
            previous=preferences.ConversationSettingsSnapshot(
                settings={"subtitleEnabled": 1},
                revision=1,
                asr_decision=None,
            ),
            snapshot=preferences.ConversationSettingsSnapshot(
                settings={"subtitleEnabled": True},
                revision=2,
                asr_decision=None,
            ),
        )
        assert await chat_avatar_connections.notify_conversation_settings_write_result(type_changed) == [
            "subtitleEnabled"
        ]
    finally:
        chat_avatar_connections.unregister_chat_avatar_connection(ws)

    assert ws.messages == [
        {
            "type": "conversation_settings_changed",
            "revision": 1,
            "changed_keys": ["focusModeEnabled", "subtitleEnabled"],
            "ui_language": None,
        },
        {
            "type": "conversation_settings_changed",
            "revision": 2,
            "changed_keys": ["subtitleEnabled"],
            "ui_language": None,
        },
    ]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_preferences_save_broadcasts_on_real_change_and_skips_noop_sync(monkeypatch, tmp_path):
    """POST /conversation-settings broadcasts changed keys once and suppresses 60s no-op syncs."""
    pref_path = _use_preferences_file(monkeypatch, tmp_path)
    ws = _RecordingWS()
    persisted_when_broadcast: list[dict] = []

    async def _send_and_check_disk(payload: str) -> None:
        raw = json.loads(pref_path.read_text(encoding="utf-8"))
        persisted_when_broadcast.append(raw)
        ws.messages.append(json.loads(payload))

    ws.send_text = _send_and_check_disk  # type: ignore[method-assign]
    chat_avatar_connections.register_chat_avatar_connection(ws)
    try:
        # 1. Real write creates entry and advances revision 0 -> 1.
        r1 = await preferences_router.save_conversation_settings(
            _Request({"subtitleEnabled": True, "focusModeEnabled": False})
        )
        assert r1.status_code == 200
        assert len(ws.messages) == 1
        assert ws.messages[0] == {
            "type": "conversation_settings_changed",
            "revision": 1,
            "changed_keys": ["focusModeEnabled", "subtitleEnabled"],
            "ui_language": None,
        }
        assert len(persisted_when_broadcast) == 1
        disk_entry_1 = next(
            item for item in persisted_when_broadcast[0]
            if item.get("model_path") == preferences.GLOBAL_CONVERSATION_KEY
        )
        assert disk_entry_1["subtitleEnabled"] is True
        assert disk_entry_1["focusModeEnabled"] is False
        assert disk_entry_1["_conversation_settings_revision"] == 1

        # 2. Periodic 60s no-op sync with identical values must NOT broadcast.
        r2 = await preferences_router.save_conversation_settings(
            _Request({"subtitleEnabled": True, "focusModeEnabled": False})
        )
        assert r2.status_code == 200
        assert json.loads(r2.body)["revision"] == 1
        assert len(ws.messages) == 1

        # 3. Updating one field inside a full snapshot broadcasts only that changed key.
        r3 = await preferences_router.save_conversation_settings(
            _Request({"subtitleEnabled": True, "focusModeEnabled": True})
        )
        assert r3.status_code == 200
        assert len(ws.messages) == 2
        assert ws.messages[1] == {
            "type": "conversation_settings_changed",
            "revision": 2,
            "changed_keys": ["focusModeEnabled"],
            "ui_language": None,
        }
        assert len(persisted_when_broadcast) == 2
        disk_entry_2 = next(
            item for item in persisted_when_broadcast[1]
            if item.get("model_path") == preferences.GLOBAL_CONVERSATION_KEY
        )
        assert disk_entry_2["subtitleEnabled"] is True
        assert disk_entry_2["focusModeEnabled"] is True
        assert disk_entry_2["_conversation_settings_revision"] == 2

        # 4. Stale If-Match (412 conflict) must NOT broadcast.
        r4 = await preferences_router.save_conversation_settings(
            _Request({"subtitleEnabled": False}, if_match='"conversation-settings-1"')
        )
        assert r4.status_code == 412
        assert len(ws.messages) == 2
    finally:
        chat_avatar_connections.unregister_chat_avatar_connection(ws)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_preferences_save_metadata_reset_only_does_not_broadcast(monkeypatch, tmp_path):
    """Clearing reset metadata without changing setting values must not trigger a broadcast."""
    _use_preferences_file(
        monkeypatch,
        tmp_path,
        [
            {
                "model_path": preferences.GLOBAL_CONVERSATION_KEY,
                "subtitleEnabled": True,
                "_conversation_settings_revision": 3,
                preferences.CONVERSATION_SETTINGS_RESET_KEY: True,
            }
        ],
    )
    ws = _RecordingWS()
    chat_avatar_connections.register_chat_avatar_connection(ws)
    try:
        res = await preferences_router.save_conversation_settings(
            _Request({"subtitleEnabled": True}, full_snapshot=True)
        )
        assert res.status_code == 200
        body = json.loads(res.body)
        assert body["revision"] == 4
        assert body["reset"] is False
        assert ws.messages == []
    finally:
        chat_avatar_connections.unregister_chat_avatar_connection(ws)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_preferences_save_survives_broadcast_error(monkeypatch, tmp_path):
    """A broadcast exception must never turn a persisted settings save into a 500."""
    _use_preferences_file(monkeypatch, tmp_path)

    async def _boom(_result):
        raise RuntimeError("ws hub unavailable")

    monkeypatch.setattr(chat_avatar_connections, "notify_conversation_settings_write_result", _boom)
    res = await preferences_router.save_conversation_settings(_Request({"subtitleEnabled": True}))
    assert res.status_code == 200
    assert json.loads(res.body)["success"] is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_proactive_router_mode_and_settings_broadcast_only_on_actual_changes(monkeypatch, tmp_path):
    """POST /api/proactive/mode and /settings broadcast on changes and stay silent on no-ops."""
    _use_preferences_file(monkeypatch, tmp_path)
    ws = _RecordingWS()
    chat_avatar_connections.register_chat_avatar_connection(ws)
    try:
        # 1. Applying 'focus' mode persists preset and emits broadcast.
        mode_res = await proactive_router.set_proactive_mode(_JsonRequest({"mode": "focus"}))
        assert mode_res["success"] is True
        assert mode_res["mode"] == "focus"
        assert len(ws.messages) == 1
        assert ws.messages[0]["type"] == "conversation_settings_changed"
        assert ws.messages[0]["revision"] == 1
        assert set(ws.messages[0]["changed_keys"]) == set(proactive_router.PROACTIVE_PRESETS["focus"].keys())

        # 2. Re-applying 'focus' mode is a no-op -> must NOT broadcast.
        mode_noop = await proactive_router.set_proactive_mode(_JsonRequest({"mode": "focus"}))
        assert mode_noop["success"] is True
        assert len(ws.messages) == 1

        # 3. Partial settings update broadcasts only the valid changed key.
        upd_res = await proactive_router.update_proactive_settings(
            _JsonRequest(
                {
                    "proactiveChatInterval": 45,
                    "proactiveChatEnabled": 1,  # invalid int for bool -> rejected
                    "proactiveVisionEnabled": False,  # user-owned -> rejected_user_owned
                }
            )
        )
        assert upd_res["success"] is True
        assert upd_res["applied"] == {"proactiveChatInterval": 45}
        assert upd_res["rejected"] == ["proactiveChatEnabled"]
        assert upd_res["rejected_user_owned"] == ["proactiveVisionEnabled"]
        assert len(ws.messages) == 2
        assert ws.messages[1] == {
            "type": "conversation_settings_changed",
            "revision": 2,
            "changed_keys": ["proactiveChatInterval"],
            "ui_language": None,
        }

        # 4. Re-sending identical value -> no-op, must NOT broadcast.
        upd_noop = await proactive_router.update_proactive_settings(
            _JsonRequest({"proactiveChatInterval": 45})
        )
        assert upd_noop["success"] is True
        assert len(ws.messages) == 2

        # 5. Deprecated-only legacy key -> silent no-op (no write, no broadcast);
        # mixing user-owned or unknown keys still rejects.
        dep_only = await proactive_router.update_proactive_settings(
            _JsonRequest({"proactiveMiniGameInviteEnabled": True})
        )
        assert dep_only == {"success": True, "applied": {}}
        assert len(ws.messages) == 2

        dep_with_user_owned = await proactive_router.update_proactive_settings(
            _JsonRequest({
                "proactiveMiniGameInviteEnabled": True,
                "proactiveVisionEnabled": False,
            })
        )
        assert dep_with_user_owned["success"] is False
        assert dep_with_user_owned["rejected_user_owned"] == ["proactiveVisionEnabled"]

        dep_with_unknown = await proactive_router.update_proactive_settings(
            _JsonRequest({
                "proactiveMiniGameInviteEnabled": True,
                "unknownProactiveField": True,
            })
        )
        assert dep_with_unknown["success"] is False

        empty_req = await proactive_router.update_proactive_settings(_JsonRequest({}))
        assert empty_req["success"] is False
        assert len(ws.messages) == 2
    finally:
        chat_avatar_connections.unregister_chat_avatar_connection(ws)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_persona_update_and_clear_mark_reload_pending_and_preserve_fast_reconnect():
    """Persona selection drops the dying WS on reload, but preserves a newer already-reconnected WS."""
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)
        current_name = config_manager.load_characters()["当前猫娘"]
        dying_ws = object()
        session_token = object()
        mgr = SimpleNamespace(
            is_active=True,
            websocket=dying_ws,
            websocket_lock=asyncio.Lock(),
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
                    _JsonRequest({"preset_id": "frail_younger_sister", "source": "manual_reselect"}),
                )
            assert res["success"] is True
            assert mgr._reload_pending is True
            gen_after_update = mgr._reload_generation
            assert gen_after_update >= 1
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
            assert mgr._reload_generation > gen_after_update
            assert mgr.websocket is None
            init_one.assert_awaited_once_with(current_name, is_new=False)

            # If a brand-new WebSocket already reconnected during end_session/init_one,
            # persona refresh must NOT wipe the new socket or re-arm _reload_pending.
            fast_old_ws = object()
            fast_new_ws = object()
            mgr.websocket = fast_old_ws
            mgr._reload_pending = False

            async def _end_with_fast_reconnect(**_kwargs):
                mgr.websocket = fast_new_ws
                mgr._reload_pending = False

            mgr.end_session = AsyncMock(side_effect=_end_with_fast_reconnect)
            init_one.reset_mock()
            with (
                patch.object(persona_mod, "send_reload_page_notice", AsyncMock(return_value=True)),
                patch.object(persona_mod, "_clear_character_recent_history", AsyncMock()),
            ):
                fast_res = await persona_mod.update_character_persona_selection(
                    current_name,
                    _JsonRequest({"preset_id": "frail_younger_sister", "source": "manual_reselect"}),
                )
            assert fast_res["success"] is True
            assert mgr.websocket is fast_new_ws
            assert mgr._reload_pending is False


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("at_start", [None, "v1"])
async def test_active_manager_refresh_preserves_call_persona_after_switch(monkeypatch, at_start):
    from app.main_server import character_runtime as cr

    from main_logic.core import lifecycle

    name = "Clara"
    opening = "Call opening: the old postcard."
    config = SimpleNamespace(aensure_region_resolved=AsyncMock(), aget_core_config=AsyncMock(return_value={"AUDIO_API_KEY": ""}),
                             aget_model_api_config=AsyncMock(return_value={}), cleanup_invalid_voice_ids=lambda: (0, []),
                             aget_character_data=AsyncMock(return_value=("Reader", None, None,
                                 {name: {"_reserved": {"default_prompt_version": at_start}}}, None, {name: opening}, None, None, None)))
    manager = MagicMock(is_active=True, is_starting=False, _reload_pending=False, character_prompt=opening, voice_id="old",
                        lanlan_name=name, _config_manager=config, _cleanup_pending_session_resources=AsyncMock(),
                        _reset_preparation_state=AsyncMock(), send_session_preparing=AsyncMock(),
                        asettings_voice_over_default=AsyncMock(return_value=""))
    monkeypatch.setattr(lifecycle, "ensure_default_yui_voice_for_free_api", AsyncMock())
    await lifecycle.LifecycleMixin._start_session_prepare_runtime(manager, None, "audio", False, 0.0)
    # Prewarming a replacement reads the new config before the model settings are saved.
    manager.character_basic_config = {name: {"_reserved": {"default_prompt_version": "v2"}}}
    state = SimpleNamespace(session_manager=manager, websocket_lock=asyncio.Lock(), sync_task=SimpleNamespace(done=lambda: False))
    monkeypatch.setitem(cr.role_state, name, state)
    monkeypatch.setattr(cr, "master_name", "Reader")
    monkeypatch.setattr(cr, "character_prompt", {name: "Next call: the new postcard."})
    monkeypatch.setattr(cr, "character_basic_config", {name: {"_reserved": {"default_prompt_version": "v2", "voice_id": "new"}}})
    await cr._init_character_resources(name, False)
    assert manager.voice_id == "new"
    assert manager.character_prompt == "Call opening: the old postcard."


@pytest.mark.asyncio
async def test_character_runtime_reload_pending_skips_inheriting_dying_ws(monkeypatch):
    """_init_character_resources and init_one_catgirl drop dying WS when reload_pending is set."""
    from app.main_server import character_runtime as cr
    from app.main_server import voice_identity_runtime

    dying_ws = object()
    created: list[object] = []

    class _FakeLLMSessionManager:
        def __init__(self, sync_queue, name, prompt):
            self.sync_queue = sync_queue
            self.lanlan_name = name
            self.character_prompt = prompt
            self.websocket = None
            self.websocket_lock = None
            self.pending_agent_callbacks: list[dict] = []
            created.append(self)

    rs = SimpleNamespace(
        session_manager=SimpleNamespace(
            websocket=dying_ws,
            is_active=False,
            is_starting=False,
            user_language="zh",
            _user_language_explicit=False,
            _reload_pending=True,
            shutdown=lambda: None,
        ),
        websocket_lock=asyncio.Lock(),
        sync_message_queue=asyncio.Queue(),
        sync_task=SimpleNamespace(done=lambda: False),
    )
    monkeypatch.setitem(cr.role_state, "LanReload", rs)
    monkeypatch.setattr(cr, "character_prompt", {"LanReload": "prompt-{LANLAN_NAME}-{MASTER_NAME}"})
    monkeypatch.setattr(cr, "master_name", "User")
    monkeypatch.setattr(cr.core, "LLMSessionManager", _FakeLLMSessionManager)
    monkeypatch.setattr(voice_identity_runtime, "unregister_voice_identity_manager", AsyncMock())
    monkeypatch.setattr(voice_identity_runtime, "register_voice_identity_manager", AsyncMock())
    monkeypatch.setattr("main_routers.tool_router.replay_remote_tools", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(cr, "_refresh_character_globals", AsyncMock())

    # 1. Implicit via old_mgr._reload_pending = True.
    rs.session_manager._reload_generation = 3
    await cr._init_character_resources("LanReload", is_new_character=False)
    assert rs.session_manager is created[-1]
    assert rs.session_manager.websocket is None
    assert rs.session_manager._reload_pending is True
    assert rs.session_manager._reload_generation == 3

    # 2. Explicit via init_one_catgirl(..., reload_pending=True).
    rs.session_manager = SimpleNamespace(
        websocket=dying_ws,
        is_active=False,
        is_starting=False,
        user_language="zh",
        _user_language_explicit=False,
        _reload_generation=3,
        shutdown=lambda: None,
    )
    await cr.init_one_catgirl("LanReload", is_new=False, reload_pending=True)
    assert rs.session_manager.websocket is None
    assert rs.session_manager._reload_pending is True
    assert rs.session_manager._reload_generation == 4

    # 3. Control: ordinary re-init preserves live websocket and generation.
    rs.session_manager = SimpleNamespace(
        websocket=dying_ws,
        is_active=False,
        is_starting=False,
        user_language="zh",
        _user_language_explicit=False,
        _reload_generation=4,
        shutdown=lambda: None,
    )
    await cr.init_one_catgirl("LanReload", is_new=False, reload_pending=False)
    assert rs.session_manager.websocket is dying_ws
    assert getattr(rs.session_manager, "_reload_pending", False) is False
    assert rs.session_manager._reload_generation == 4


@pytest.mark.unit
@pytest.mark.asyncio
async def test_websocket_reconnect_during_unregister_binds_replacement_manager_under_lock(monkeypatch):
    """Reconnect arriving during unregister_voice_identity_manager binds new manager and flushes callbacks."""
    from app.main_server import character_runtime as cr
    from app.main_server import voice_identity_runtime
    import main_routers.websocket_router as ws_router

    unregister_started = asyncio.Event()
    release_unregister = asyncio.Event()
    dying_ws = object()
    triggered: list[tuple[bool, object]] = []

    class _FakeLLMSessionManager:
        def __init__(self, sync_queue, name, prompt):
            self.sync_queue = sync_queue
            self.lanlan_name = name
            self.character_prompt = prompt
            self.websocket = None
            self.websocket_lock = None
            self.is_active = False
            self.is_starting = False
            self.pending_agent_callbacks = [{"channel": "test", "summary": "ok"}]
            self.cleanup = AsyncMock()

        async def trigger_agent_callbacks(self) -> bool:
            triggered.append((getattr(self, "_reload_pending", False), self.websocket))
            return True

    shared_lock = asyncio.Lock()
    old_mgr = SimpleNamespace(
        websocket=dying_ws,
        websocket_lock=shared_lock,
        is_active=False,
        is_starting=False,
        user_language="zh",
        _user_language_explicit=False,
        _reload_pending=True,
        pending_agent_callbacks=[],
        shutdown=lambda: None,
        cleanup=AsyncMock(),
    )
    rs = SimpleNamespace(
        session_manager=old_mgr,
        websocket_lock=shared_lock,
        sync_message_queue=asyncio.Queue(),
        sync_task=SimpleNamespace(done=lambda: False),
    )

    class _LiveSessionMap:
        def __contains__(self, key):
            return key == "LanRace" and rs.session_manager is not None

        def __getitem__(self, key):
            if key == "LanRace" and rs.session_manager is not None:
                return rs.session_manager
            raise KeyError(key)

        def get(self, key, default=None):
            return rs.session_manager if key == "LanRace" else default

        def keys(self):
            return ["LanRace"] if rs.session_manager is not None else []

        def __bool__(self):
            return rs.session_manager is not None

    async def _slow_unregister(_mgr):
        unregister_started.set()
        await release_unregister.wait()

    class _FakeWebSocket:
        client = ("127.0.0.1", 12345)

        def __init__(self) -> None:
            self.closed = False

        async def accept(self) -> None:
            return None

        async def receive(self) -> dict:
            return {"type": "websocket.disconnect", "code": 1000}

        async def close(self, **_kwargs) -> None:
            self.closed = True

    monkeypatch.setitem(cr.role_state, "LanRace", rs)
    monkeypatch.setattr(cr, "character_prompt", {"LanRace": "prompt-{LANLAN_NAME}-{MASTER_NAME}"})
    monkeypatch.setattr(cr, "master_name", "User")
    monkeypatch.setattr(cr.core, "LLMSessionManager", _FakeLLMSessionManager)
    monkeypatch.setattr(voice_identity_runtime, "unregister_voice_identity_manager", _slow_unregister)
    monkeypatch.setattr(voice_identity_runtime, "register_voice_identity_manager", AsyncMock())
    monkeypatch.setattr("main_routers.tool_router.replay_remote_tools", lambda *_args, **_kwargs: None)

    fake_ws = _FakeWebSocket()
    session_ids: dict = {}
    scheduled: list[asyncio.Task] = []

    def _fire(coro):
        task = asyncio.create_task(coro)
        scheduled.append(task)
        return task

    monkeypatch.setattr(ws_router, "get_config_manager", SimpleNamespace)
    monkeypatch.setattr(ws_router, "get_session_manager", _LiveSessionMap)
    monkeypatch.setattr(ws_router, "get_session_id", lambda: session_ids)
    monkeypatch.setattr(ws_router, "_show_waiting_enable_card", AsyncMock())
    monkeypatch.setattr(ws_router, "register_chat_avatar_connection", lambda _ws: None)
    monkeypatch.setattr(ws_router, "unregister_chat_avatar_connection", lambda _ws: None)
    monkeypatch.setattr(ws_router, "_fire_task", _fire)

    # Start _init_character_resources and pause inside unregister_voice_identity_manager (holding shared_lock).
    init_task = asyncio.create_task(cr._init_character_resources("LanRace", is_new_character=False))
    await asyncio.wait_for(unregister_started.wait(), timeout=2.0)

    # Reconnect arrives while swap is in progress: must block on shared_lock rather than binding old_mgr.
    ws_task = asyncio.create_task(ws_router.websocket_endpoint(fake_ws, "LanRace"))
    await asyncio.sleep(0.02)
    assert old_mgr.websocket is dying_ws

    # Release unregister so _init_character_resources installs new_mgr and unlocks shared_lock.
    release_unregister.set()
    await asyncio.wait_for(init_task, timeout=2.0)
    await asyncio.wait_for(ws_task, timeout=2.0)
    if scheduled:
        await asyncio.gather(*scheduled)

    new_mgr = rs.session_manager
    assert new_mgr is not old_mgr
    assert old_mgr.websocket is dying_ws
    assert new_mgr.websocket is fake_ws
    assert new_mgr._reload_pending is False
    assert triggered == [(False, fake_ws)]
    new_mgr.cleanup.assert_awaited_once_with(expected_websocket=fake_ws)
    old_mgr.cleanup.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_websocket_reconnect_handles_lock_replacement_and_deletion(monkeypatch):
    """Lock-retry loop handles fresh RoleState lock replacement without deadlock and cleans up on deletion."""
    import main_routers.websocket_router as ws_router

    class _FakeWebSocket:
        client = ("127.0.0.1", 54321)

        def __init__(self) -> None:
            self.closed = False

        async def accept(self) -> None:
            return None

        async def receive(self) -> dict:
            return {"type": "websocket.disconnect", "code": 1000}

        async def close(self, **_kwargs) -> None:
            self.closed = True

    # Case 1: character slot replaced with a brand-new lock while waiting.
    old_lock = asyncio.Lock()
    new_lock = asyncio.Lock()
    old_mgr = SimpleNamespace(
        websocket=None,
        websocket_lock=old_lock,
        _reload_pending=True,
        pending_agent_callbacks=[],
        cleanup=AsyncMock(),
    )
    new_mgr = SimpleNamespace(
        websocket=None,
        websocket_lock=new_lock,
        _reload_pending=True,
        pending_agent_callbacks=[],
        cleanup=AsyncMock(),
    )
    sessions: dict = {"LanSwap": old_mgr}
    session_ids: dict = {}

    monkeypatch.setattr(ws_router, "get_config_manager", SimpleNamespace)
    monkeypatch.setattr(ws_router, "get_session_manager", lambda: sessions)
    monkeypatch.setattr(ws_router, "get_session_id", lambda: session_ids)
    monkeypatch.setattr(ws_router, "_show_waiting_enable_card", AsyncMock())
    monkeypatch.setattr(ws_router, "register_chat_avatar_connection", lambda _ws: None)
    monkeypatch.setattr(ws_router, "unregister_chat_avatar_connection", lambda _ws: None)

    ws1 = _FakeWebSocket()
    await old_lock.acquire()
    t1 = asyncio.create_task(ws_router.websocket_endpoint(ws1, "LanSwap"))
    await asyncio.sleep(0.02)
    sessions["LanSwap"] = new_mgr
    old_lock.release()
    await asyncio.wait_for(t1, timeout=2.0)

    assert old_mgr.websocket is None
    assert new_mgr.websocket is ws1
    assert new_mgr._reload_pending is False
    new_mgr.cleanup.assert_awaited_once_with(expected_websocket=ws1)

    # Case 2: character deleted while waiting on ws_lock -> closes ws and clears session_id.
    del_lock = asyncio.Lock()
    del_mgr = SimpleNamespace(
        websocket=None,
        websocket_lock=del_lock,
        _reload_pending=True,
        pending_agent_callbacks=[],
        cleanup=AsyncMock(),
    )
    sessions["LanDel"] = del_mgr
    ws2 = _FakeWebSocket()
    await del_lock.acquire()
    t2 = asyncio.create_task(ws_router.websocket_endpoint(ws2, "LanDel"))
    await asyncio.sleep(0.02)
    sessions.pop("LanDel")
    del_lock.release()
    await asyncio.wait_for(t2, timeout=2.0)

    assert ws2.closed is True
    assert "LanDel" not in session_ids


@pytest.mark.unit
@pytest.mark.asyncio
async def test_websocket_drops_start_session_during_reload_pending_and_allows_reconnected_socket(monkeypatch):
    """Dying socket start_session is dropped while _reload_pending=True; reconnected socket clears flag and starts."""
    import main_routers.websocket_router as ws_router

    shared_lock = asyncio.Lock()
    old_mgr = SimpleNamespace(
        websocket=None,
        websocket_lock=shared_lock,
        _reload_pending=False,
        active_session_is_idle=False,
        _starting_session_count=0,
        pending_agent_callbacks=[],
        set_goodbye_silent=lambda *_args, **_kwargs: None,
        reset_session_start_circuit=lambda: None,
        start_session=AsyncMock(),
        cleanup=AsyncMock(),
    )
    new_mgr = SimpleNamespace(
        websocket=None,
        websocket_lock=shared_lock,
        _reload_pending=True,
        active_session_is_idle=False,
        _starting_session_count=0,
        pending_agent_callbacks=[],
        set_goodbye_silent=lambda *_args, **_kwargs: None,
        reset_session_start_circuit=lambda: None,
        start_session=AsyncMock(),
        cleanup=AsyncMock(),
    )
    sessions: dict = {"LanStart": old_mgr}
    session_ids: dict = {}
    scheduled: list[asyncio.Task] = []

    def _fire(coro):
        task = asyncio.create_task(coro)
        scheduled.append(task)
        return task

    class _QueueWebSocket:
        client = ("127.0.0.1", 22222)

        def __init__(self, pid: str) -> None:
            self.inbox: asyncio.Queue[dict] = asyncio.Queue()
            self.closed = False
            # A reloaded page keeps its terminal id (sessionStorage) and gets a
            # new page id; with both sockets open, that is what tells the
            # server the reconnect is the same tab taking over, not a second
            # terminal (which would be read-only).
            self.query_params = {"tid": "tab-1", "pid": pid}

        async def accept(self) -> None:
            return None

        async def receive(self) -> dict:
            return await self.inbox.get()

        async def close(self, **_kwargs) -> None:
            self.closed = True

    monkeypatch.setattr(ws_router, "get_config_manager", SimpleNamespace)
    monkeypatch.setattr(ws_router, "get_session_manager", lambda: sessions)
    monkeypatch.setattr(ws_router, "get_session_id", lambda: session_ids)
    monkeypatch.setattr(ws_router, "_show_waiting_enable_card", AsyncMock())
    monkeypatch.setattr(ws_router, "register_chat_avatar_connection", lambda _ws: None)
    monkeypatch.setattr(ws_router, "unregister_chat_avatar_connection", lambda _ws: None)
    monkeypatch.setattr(ws_router, "_fire_task", _fire)
    monkeypatch.setattr(
        ws_router,
        "route_external_start_session",
        AsyncMock(return_value=(ws_router.RouteClaim.UNCLAIMED, None)),
    )

    # 1. Old socket is open; persona reload installs new_mgr with _reload_pending=True and websocket=None.
    old_ws = _QueueWebSocket("page-before-reload")
    old_task = asyncio.create_task(ws_router.websocket_endpoint(old_ws, "LanStart"))
    await asyncio.sleep(0.02)
    assert old_mgr.websocket is old_ws

    sessions["LanStart"] = new_mgr
    # Dying old socket sends start_session during 2.5s countdown -> MUST be dropped without rebinding websocket.
    old_ws.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps({"action": "start_session", "input_type": "text"})})
    await asyncio.sleep(0.02)
    assert new_mgr.websocket is None
    assert new_mgr._reload_pending is True
    new_mgr.start_session.assert_not_awaited()

    # 2. Reloaded page reconnects -> clears _reload_pending, binds new_mgr.websocket, and start_session succeeds.
    new_ws = _QueueWebSocket("page-after-reload")
    new_task = asyncio.create_task(ws_router.websocket_endpoint(new_ws, "LanStart"))
    await asyncio.sleep(0.02)
    assert new_mgr.websocket is new_ws
    assert new_mgr._reload_pending is False

    new_ws.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps({"action": "start_session", "input_type": "text"})})
    await asyncio.sleep(0.02)
    if scheduled:
        await asyncio.gather(*scheduled)
        scheduled.clear()
    new_mgr.start_session.assert_awaited_once()
    assert new_mgr.start_session.await_args.args[0] is new_ws

    # Cleanly disconnect both sockets.
    old_ws.inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})
    new_ws.inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})
    await asyncio.wait_for(asyncio.gather(old_task, new_task), timeout=2.0)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_preferences_save_broadcasts_before_noise_reduction_reconcile_error(monkeypatch, tmp_path):
    """Broadcast fires before runtime noise-reduction reconcile so reconcile errors cannot swallow it."""
    _use_preferences_file(monkeypatch, tmp_path)
    ws = _RecordingWS()
    chat_avatar_connections.register_chat_avatar_connection(ws)
    monkeypatch.setattr(
        preferences_router,
        "_apply_noise_reduction_if_current",
        AsyncMock(side_effect=RuntimeError("reconcile boom")),
    )
    try:
        res = await preferences_router.save_conversation_settings(
            _Request({"noiseReductionEnabled": True})
        )
    finally:
        chat_avatar_connections.unregister_chat_avatar_connection(ws)

    assert res == {"success": False, "error": "Internal server error"}
    assert ws.messages == [
        {
            "type": "conversation_settings_changed",
            "revision": 1,
            "changed_keys": ["noiseReductionEnabled"],
            "ui_language": None,
        }
    ]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_websocket_enable_card_yield_does_not_clear_freshly_armed_reload_pending(monkeypatch):
    """Yielding in _show_waiting_enable_card must not clear a _reload_pending armed mid-handshake."""
    import main_routers.websocket_router as ws_router

    card_entered = asyncio.Event()
    release_card = asyncio.Event()

    async def _slow_card(_ws, _name):
        card_entered.set()
        await release_card.wait()

    class _FakeWebSocket:
        client = ("127.0.0.1", 23333)

        def __init__(self) -> None:
            self.inbox: asyncio.Queue[dict] = asyncio.Queue()
            self.closed = False

        async def accept(self) -> None:
            return None

        async def receive(self) -> dict:
            return await self.inbox.get()

        async def close(self, **_kwargs) -> None:
            self.closed = True

    mgr = SimpleNamespace(
        websocket=None,
        websocket_lock=asyncio.Lock(),
        _reload_pending=False,
        pending_agent_callbacks=[],
        cleanup=AsyncMock(),
    )
    sessions = {"LanCard": mgr}
    session_ids: dict = {}

    monkeypatch.setattr(ws_router, "get_config_manager", SimpleNamespace)
    monkeypatch.setattr(ws_router, "get_session_manager", lambda: sessions)
    monkeypatch.setattr(ws_router, "get_session_id", lambda: session_ids)
    monkeypatch.setattr(ws_router, "_show_waiting_enable_card", _slow_card)
    monkeypatch.setattr(ws_router, "register_chat_avatar_connection", lambda _ws: None)
    monkeypatch.setattr(ws_router, "unregister_chat_avatar_connection", lambda _ws: None)

    ws = _FakeWebSocket()
    task = asyncio.create_task(ws_router.websocket_endpoint(ws, "LanCard"))
    await asyncio.wait_for(card_entered.wait(), timeout=2.0)

    # Simulate persona reload arming _reload_pending while this socket yielded inside enable-card.
    mgr._reload_pending = True
    mgr.websocket = None
    release_card.set()
    await asyncio.sleep(0.02)

    assert mgr._reload_pending is True
    ws.inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})
    await asyncio.wait_for(task, timeout=2.0)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_websocket_drops_start_session_when_reload_pending_set_during_awaits(monkeypatch):
    """start_session is dropped if _reload_pending becomes True during route claim or voice auth."""
    import main_routers.websocket_router as ws_router

    class _QueueWebSocket:
        client = ("127.0.0.1", 24444)

        def __init__(self) -> None:
            self.inbox: asyncio.Queue[dict] = asyncio.Queue()
            self.closed = False

        async def accept(self) -> None:
            return None

        async def receive(self) -> dict:
            return await self.inbox.get()

        async def close(self, **_kwargs) -> None:
            self.closed = True

    scheduled: list[asyncio.Task] = []

    def _fire(coro):
        task = asyncio.create_task(coro)
        scheduled.append(task)
        return task

    monkeypatch.setattr(ws_router, "get_config_manager", SimpleNamespace)
    monkeypatch.setattr(ws_router, "_show_waiting_enable_card", AsyncMock())
    monkeypatch.setattr(ws_router, "register_chat_avatar_connection", lambda _ws: None)
    monkeypatch.setattr(ws_router, "unregister_chat_avatar_connection", lambda _ws: None)
    monkeypatch.setattr(ws_router, "_fire_task", _fire)
    monkeypatch.setattr(ws_router, "is_theater_active", lambda _name: False)

    # Case 1: _reload_pending flips True during await route_external_start_session (external audio route).
    mgr1 = SimpleNamespace(
        websocket=None,
        websocket_lock=asyncio.Lock(),
        _reload_pending=False,
        active_session_is_idle=False,
        _starting_session_count=0,
        pending_agent_callbacks=[],
        set_goodbye_silent=lambda *_a, **_kw: None,
        reset_session_start_circuit=lambda: None,
        start_session=AsyncMock(),
        cleanup=AsyncMock(),
    )
    sessions1 = {"LanAwait1": mgr1}
    session_ids1: dict = {}

    async def _route_arms_reload(_name, _payload):
        mgr1._reload_pending = True
        mgr1.websocket = None
        return ws_router.RouteClaim.UNCLAIMED, SimpleNamespace(kind="visit")

    monkeypatch.setattr(ws_router, "get_session_manager", lambda: sessions1)
    monkeypatch.setattr(ws_router, "get_session_id", lambda: session_ids1)
    monkeypatch.setattr(ws_router, "route_external_start_session", _route_arms_reload)
    ext_mic_mock = AsyncMock()
    monkeypatch.setattr(ws_router, "route_external_microphone_audio", ext_mic_mock)

    ws1 = _QueueWebSocket()
    t1 = asyncio.create_task(ws_router.websocket_endpoint(ws1, "LanAwait1"))
    await asyncio.sleep(0.02)
    ws1.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps({"action": "start_session", "input_type": "audio"})})
    await asyncio.sleep(0.02)
    ws1.inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})
    await asyncio.wait_for(t1, timeout=2.0)
    if scheduled:
        await asyncio.gather(*scheduled)
        scheduled.clear()

    mgr1.start_session.assert_not_awaited()
    ext_mic_mock.assert_not_awaited()

    # Case 2: _reload_pending flips True during await _ensure_voice_input_session_authorized (normal audio).
    async def _voice_auth_arms_reload(_sid):
        mgr2._reload_pending = True
        mgr2.websocket = None
        return True

    mgr2 = SimpleNamespace(
        websocket=None,
        websocket_lock=asyncio.Lock(),
        _reload_pending=False,
        active_session_is_idle=False,
        _starting_session_count=0,
        pending_agent_callbacks=[],
        set_goodbye_silent=lambda *_a, **_kw: None,
        reset_session_start_circuit=lambda: None,
        _ensure_voice_input_session_authorized=_voice_auth_arms_reload,
        start_session=AsyncMock(),
        cleanup=AsyncMock(),
    )
    sessions2 = {"LanAwait2": mgr2}
    session_ids2: dict = {}

    monkeypatch.setattr(ws_router, "get_session_manager", lambda: sessions2)
    monkeypatch.setattr(ws_router, "get_session_id", lambda: session_ids2)
    monkeypatch.setattr(
        ws_router,
        "route_external_start_session",
        AsyncMock(return_value=(ws_router.RouteClaim.UNCLAIMED, None)),
    )

    ws2 = _QueueWebSocket()
    t2 = asyncio.create_task(ws_router.websocket_endpoint(ws2, "LanAwait2"))
    await asyncio.sleep(0.02)
    ws2.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps({"action": "start_session", "input_type": "audio"})})
    await asyncio.sleep(0.02)
    ws2.inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})
    await asyncio.wait_for(t2, timeout=2.0)
    if scheduled:
        await asyncio.gather(*scheduled)
        scheduled.clear()

    mgr2.start_session.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_lifecycle_start_session_aborts_when_reload_pending():
    """LifecycleMixin refuses to bind websocket or restart when _reload_pending is True."""
    from starlette.websockets import WebSocketState
    from main_logic.core import LLMSessionManager

    def _new_mgr():
        mgr = LLMSessionManager.__new__(LLMSessionManager)
        mgr._init_session_lifecycle_state()
        mgr.lanlan_name = "LanLifecycle"
        mgr._websocket_slot = None
        mgr._session_start_circuit_open = False
        mgr._starting_session_count = 0
        mgr._user_session_abandon_epoch = 0
        mgr._reload_pending = False
        mgr.input_mode = "text"
        mgr.is_active = False
        mgr.pending_input_data = []
        mgr.send_session_failed = AsyncMock()
        mgr._discard_start_reservation_inputs = AsyncMock()
        mgr.request_end_session = lambda **_kw: None
        return mgr

    fake_ws = SimpleNamespace(client_state=WebSocketState.CONNECTED)

    # 1. Early entry guard returns cleanly without binding websocket or touching in-flight counter.
    mgr1 = _new_mgr()
    mgr1._reload_pending = True
    await mgr1.start_session(fake_ws, new=False, input_mode="text")
    assert mgr1.websocket is None
    assert mgr1._starting_session_count == 0

    # 2. _reload_pending flips True during _wait_session_handoff -> raises CancelledError and cleans up.
    mgr2 = _new_mgr()

    async def _handoff_arms_reload(_deadline):
        mgr2._reload_pending = True

    mgr2._wait_session_handoff = _handoff_arms_reload
    mgr2._start_session_retire_previous = AsyncMock()
    with pytest.raises(asyncio.CancelledError) as exc_handoff:
        await mgr2.start_session(fake_ws, new=False, input_mode="text", request_id="req-handoff")
    assert exc_handoff.value.args == ("session start operation retired",)
    assert mgr2.websocket is None
    assert mgr2._starting_session_count == 0
    mgr2._start_session_retire_previous.assert_not_awaited()
    mgr2.send_session_failed.assert_awaited_once()

    # 3. _reload_pending flips True inside _start_session_prepare_runtime before new=True card withdrawal
    #    and before self.websocket = websocket.
    mgr3 = _new_mgr()
    mgr3._cleanup_pending_session_resources = AsyncMock()
    withdraw_mock = MagicMock()
    mgr3.schedule_withdraw_task_outcomes_after_reset = withdraw_mock

    async def _reset_prep_arms_reload(*_args, **_kwargs):
        mgr3._reload_pending = True

    mgr3._reset_preparation_state = _reset_prep_arms_reload
    with pytest.raises(asyncio.CancelledError) as exc_prep:
        await mgr3._start_session_prepare_runtime(fake_ws, "text", True, 0.0)
    assert exc_prep.value.args == ("session start operation retired",)
    assert mgr3.websocket is None
    withdraw_mock.assert_not_called()

    # 4. _start_session_handle_inflight cross-mode wait refuses to restart when _reload_pending is True.
    mgr4 = _new_mgr()
    mgr4._starting_session_count = 1
    mgr4._starting_input_mode = "text"
    mgr4.input_mode = "text"
    mgr4._reload_pending = True
    mgr4.start_session = AsyncMock()
    mgr4.reset_session_start_circuit = lambda: None

    async def _release_inflight():
        await asyncio.sleep(0.02)
        mgr4._starting_session_count = 0

    release_task = asyncio.create_task(_release_inflight())
    handled = await mgr4._start_session_handle_inflight(
        fake_ws,
        False,
        "audio",
        user_initiated=True,
        _allow_cross_mode_restart=True,
        request_id="req-cross",
        handshake_override=None,
        resource_optimization_override=None,
        provider_preference_override=None,
    )
    await release_task
    assert handled is True
    mgr4.start_session.assert_not_awaited()
    assert mgr4.websocket is None

    # Control: when _reload_pending is False, cross-mode restart DOES dispatch start_session.
    mgr5 = _new_mgr()
    mgr5._starting_session_count = 1
    mgr5._starting_input_mode = "text"
    mgr5.input_mode = "text"
    mgr5._reload_pending = False
    mgr5.start_session = AsyncMock()
    mgr5.reset_session_start_circuit = lambda: None

    async def _release_inflight_5():
        await asyncio.sleep(0.02)
        mgr5._starting_session_count = 0

    release_task_5 = asyncio.create_task(_release_inflight_5())
    handled_5 = await mgr5._start_session_handle_inflight(
        fake_ws,
        False,
        "audio",
        user_initiated=True,
        _allow_cross_mode_restart=True,
        request_id="req-cross-ok",
        handshake_override=None,
        resource_optimization_override=None,
        provider_preference_override=None,
    )
    await release_task_5
    assert handled_5 is True
    mgr5.start_session.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_preferences_save_still_reconciles_noise_reduction_when_broadcast_is_cancelled(monkeypatch, tmp_path):
    """Task cancellation during settings broadcast must still run noise-reduction reconciliation."""
    _use_preferences_file(monkeypatch, tmp_path)

    # Case 1: Broadcast cancelled -> _apply_noise_reduction_if_current still runs, then CancelledError propagates.
    broadcast_entered = asyncio.Event()

    async def _slow_broadcast(_result):
        broadcast_entered.set()
        await asyncio.Event().wait()

    reconcile_mock = AsyncMock()
    monkeypatch.setattr(chat_avatar_connections, "notify_conversation_settings_write_result", _slow_broadcast)
    monkeypatch.setattr(preferences_router, "_apply_noise_reduction_if_current", reconcile_mock)

    task1 = asyncio.create_task(
        preferences_router.save_conversation_settings(_Request({"noiseReductionEnabled": True}))
    )
    await asyncio.wait_for(broadcast_entered.wait(), timeout=2.0)
    task1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task1
    reconcile_mock.assert_awaited_once_with(True)

    # Case 2: Reconcile raises after broadcast cancel -> CancelledError still propagates (never swallowed into dict).
    broadcast_entered_2 = asyncio.Event()

    async def _slow_broadcast_2(_result):
        broadcast_entered_2.set()
        await asyncio.Event().wait()

    failing_reconcile = AsyncMock(side_effect=RuntimeError("reconcile boom"))
    monkeypatch.setattr(chat_avatar_connections, "notify_conversation_settings_write_result", _slow_broadcast_2)
    monkeypatch.setattr(preferences_router, "_apply_noise_reduction_if_current", failing_reconcile)

    task2 = asyncio.create_task(
        preferences_router.save_conversation_settings(_Request({"noiseReductionEnabled": False}))
    )
    await asyncio.wait_for(broadcast_entered_2.wait(), timeout=2.0)
    task2.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task2
    failing_reconcile.assert_awaited_once_with(False)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_lifecycle_start_session_aborts_after_fast_reconnect_clears_reload_pending():
    """Old start_session suspended across persona reload + fast reconnect aborts without clobbering new_ws."""
    from starlette.websockets import WebSocketState
    from main_logic.core import LLMSessionManager

    old_ws = SimpleNamespace(client_state=WebSocketState.CONNECTED, name="old_ws")
    new_ws = SimpleNamespace(client_state=WebSocketState.CONNECTED, name="new_ws")

    prep_entered = asyncio.Event()
    release_prep = asyncio.Event()
    end_calls: list[dict] = []

    mgr = LLMSessionManager.__new__(LLMSessionManager)
    mgr._init_session_lifecycle_state()
    mgr.lanlan_name = "LanFastReconnect"
    mgr._websocket_slot = None
    mgr._session_start_circuit_open = False
    mgr._starting_session_count = 0
    mgr._user_session_abandon_epoch = 0
    mgr._reload_pending = False
    mgr._reload_generation = 0
    mgr.input_mode = "text"
    mgr.is_active = False
    mgr.pending_input_data = []
    mgr.user_language = "zh"
    mgr._conversation_turn_language = "zh"
    mgr._set_conversation_turn_language = lambda lang: setattr(mgr, "_conversation_turn_language", lang)
    mgr._wait_session_handoff = AsyncMock()
    mgr._start_session_retire_previous = AsyncMock()
    mgr._reset_proactive_gate = lambda: None
    mgr._ensure_idle_session_reset_loop = lambda: None
    mgr._cleanup_pending_session_resources = AsyncMock()
    mgr.send_session_failed = AsyncMock()
    mgr._discard_start_reservation_inputs = AsyncMock()
    mgr.request_end_session = lambda **kw: end_calls.append(kw)

    async def _slow_reset_prep(*_args, **_kwargs):
        prep_entered.set()
        await release_prep.wait()

    mgr._reset_preparation_state = _slow_reset_prep

    # 1. Start an old session and suspend inside _start_session_prepare_runtime before self.websocket = websocket.
    old_start_task = asyncio.create_task(
        mgr.start_session(old_ws, new=False, input_mode="text", request_id="req-old")
    )
    await asyncio.wait_for(prep_entered.wait(), timeout=2.0)

    # 2. Persona reload arms _reload_pending and increments _reload_generation,
    #    then the reloaded page reconnects quickly, clearing _reload_pending and binding new_ws.
    mgr._reload_pending = True
    mgr._reload_generation += 1
    mgr._reload_pending = False
    mgr._websocket_slot = new_ws

    # 3. Old start_session resumes: _reload_pending is already False, but _reload_generation changed -> MUST abort
    #    without overwriting mgr.websocket (stays new_ws) and without calling request_end_session on new_ws!
    release_prep.set()
    with pytest.raises(asyncio.CancelledError) as exc_fast:
        await old_start_task
    assert exc_fast.value.args == ("session start operation retired",)

    assert mgr.websocket is new_ws
    assert mgr._starting_session_count == 0
    assert end_calls == []
    mgr.send_session_failed.assert_awaited_once()

    # 4. Cross-mode _start_session_handle_inflight also refuses stale restart when _reload_generation bumped
    #    and _reload_pending was already cleared before wait completed.
    mgr_cross = LLMSessionManager.__new__(LLMSessionManager)
    mgr_cross._init_session_lifecycle_state()
    mgr_cross.lanlan_name = "LanCrossGen"
    mgr_cross._websocket_slot = None
    mgr_cross._session_start_circuit_open = False
    mgr_cross._starting_session_count = 1
    mgr_cross._starting_input_mode = "text"
    mgr_cross._user_session_abandon_epoch = 0
    mgr_cross._reload_pending = False
    mgr_cross._reload_generation = 0
    mgr_cross.input_mode = "text"
    mgr_cross.is_active = False
    mgr_cross.pending_input_data = []
    mgr_cross.start_session = AsyncMock()
    mgr_cross.reset_session_start_circuit = lambda: None

    async def _bump_gen_and_release():
        await asyncio.sleep(0.02)
        mgr_cross._reload_pending = True
        mgr_cross._reload_generation += 1
        mgr_cross._reload_pending = False
        mgr_cross._starting_session_count = 0

    release_cross = asyncio.create_task(_bump_gen_and_release())
    handled = await mgr_cross._start_session_handle_inflight(
        old_ws,
        False,
        "audio",
        user_initiated=True,
        _allow_cross_mode_restart=True,
        request_id="req-cross-gen",
        handshake_override=None,
        resource_optimization_override=None,
        provider_preference_override=None,
        start_reload_generation=0,
    )
    await release_cross
    assert handled is True
    mgr_cross.start_session.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_streaming_auto_start_consumes_reload_retirement_cancellation():
    """stream_data auto-start consumes reload retirement cancellation cleanly without killing the receive loop."""
    from starlette.websockets import WebSocketState
    from main_logic.core import LLMSessionManager

    def _make_streaming_mgr(dying_ws):
        mgr = LLMSessionManager.__new__(LLMSessionManager)
        mgr._init_session_lifecycle_state()
        mgr.lanlan_name = "LanStreamReload"
        mgr._websocket_slot = dying_ws
        mgr._session_start_circuit_open = False
        mgr._starting_session_count = 0
        mgr._user_session_abandon_epoch = 0
        mgr._reload_pending = False
        mgr._reload_generation = 0
        mgr.input_mode = "text"
        mgr.is_active = False
        mgr.session_ready = False
        mgr.session = None
        mgr.input_cache_lock = asyncio.Lock()
        mgr.pending_input_data = []
        mgr.user_language = "zh"
        mgr._conversation_turn_language = "zh"
        mgr._set_conversation_turn_language = lambda lang: setattr(mgr, "_conversation_turn_language", lang)
        mgr._maybe_handle_mini_game_magic_command = AsyncMock(return_value=False)
        mgr._emit_cooldown_turn_end_if_needed = lambda: False
        mgr.note_stream_input_ingress = lambda _msg: None
        mgr._user_input_ingress_time = lambda _msg: 0.0
        mgr._start_session_retire_previous = AsyncMock()
        mgr._reset_proactive_gate = lambda: None
        mgr._ensure_idle_session_reset_loop = lambda: None
        mgr._cleanup_pending_session_resources = AsyncMock()
        mgr.send_session_failed = AsyncMock()
        mgr._discard_start_reservation_inputs = AsyncMock()
        mgr.request_end_session = MagicMock()
        mgr._process_stream_input = AsyncMock()
        return mgr

    # Case 1: reload_page triggers during _wait_session_handoff inside stream_data auto-start.
    dying_ws_1 = SimpleNamespace(client_state=WebSocketState.CONNECTED, name="dying_1")
    mgr1 = _make_streaming_mgr(dying_ws_1)

    async def _handoff_triggers_reload(_deadline):
        mgr1._reload_pending = True
        mgr1._reload_generation += 1
        mgr1._websocket_slot = None

    mgr1._wait_session_handoff = _handoff_triggers_reload
    await mgr1.stream_data({"input_type": "text", "data": "hello during reload"})
    assert mgr1.websocket is None
    assert mgr1._starting_session_count == 0
    mgr1.request_end_session.assert_not_called()
    mgr1._process_stream_input.assert_not_awaited()

    # Case 2: reload_page + fast reconnect lands during _start_session_prepare_runtime inside stream_data auto-start.
    dying_ws_2 = SimpleNamespace(client_state=WebSocketState.CONNECTED, name="dying_2")
    new_ws_2 = SimpleNamespace(client_state=WebSocketState.CONNECTED, name="new_2")
    mgr2 = _make_streaming_mgr(dying_ws_2)
    mgr2._wait_session_handoff = AsyncMock()

    async def _prep_triggers_reload_and_reconnect(*_args, **_kwargs):
        mgr2._reload_pending = True
        mgr2._reload_generation += 1
        mgr2._reload_pending = False
        mgr2._websocket_slot = new_ws_2

    mgr2._reset_preparation_state = _prep_triggers_reload_and_reconnect
    await mgr2.stream_data({"input_type": "text", "data": "hello during fast reconnect"})
    assert mgr2.websocket is new_ws_2
    assert mgr2._starting_session_count == 0
    mgr2.request_end_session.assert_not_called()
    mgr2._process_stream_input.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_runtime_reload_pending_clears_ws_on_retained_manager(monkeypatch):
    """Retained active/starting managers also drop dying websocket and bump generation when reload_pending=True."""
    from app.main_server import character_runtime as cr
    from app.main_server import voice_identity_runtime

    dying_ws = object()
    monkeypatch.setattr(cr, "character_prompt", {"LanRetain": "prompt-{LANLAN_NAME}-{MASTER_NAME}"})
    monkeypatch.setattr(cr, "character_basic_config", {"LanRetain": {"voice_id": "yui"}})
    monkeypatch.setattr(cr, "master_name", "User")
    monkeypatch.setattr(voice_identity_runtime, "register_voice_identity_manager", AsyncMock())
    monkeypatch.setattr(cr, "_refresh_character_globals", AsyncMock())

    # Case 1: is_starting=True with explicit reload_pending=True drops dying WS and bumps generation.
    starting_mgr = SimpleNamespace(
        websocket=dying_ws,
        is_active=False,
        is_starting=True,
        _reload_pending=False,
        _reload_generation=2,
    )
    rs = SimpleNamespace(
        session_manager=starting_mgr,
        websocket_lock=asyncio.Lock(),
        sync_message_queue=asyncio.Queue(),
        sync_task=SimpleNamespace(done=lambda: False),
    )
    monkeypatch.setitem(cr.role_state, "LanRetain", rs)
    await cr.init_one_catgirl("LanRetain", is_new=False, reload_pending=True)
    assert rs.session_manager is starting_mgr
    assert starting_mgr._reload_pending is True
    assert starting_mgr._reload_generation == 3
    assert starting_mgr.websocket is None

    # Case 2: is_active=True with explicit reload_pending=True updates prompt/voice and drops dying WS.
    active_mgr = SimpleNamespace(
        websocket=dying_ws,
        is_active=True,
        is_starting=False,
        character_prompt="old",
        voice_id="old",
        _reload_pending=False,
        _reload_generation=3,
    )
    rs.session_manager = active_mgr
    await cr.init_one_catgirl("LanRetain", is_new=False, reload_pending=True)
    assert rs.session_manager is active_mgr
    assert active_mgr._reload_pending is True
    assert active_mgr._reload_generation == 4
    assert active_mgr.websocket is None

    # Case 3: Control — is_active=True with reload_pending=False preserves live websocket.
    control_ws = object()
    control_mgr = SimpleNamespace(
        websocket=control_ws,
        is_active=True,
        is_starting=False,
        character_prompt="old",
        voice_id="old",
        _reload_pending=False,
        _reload_generation=4,
    )
    rs.session_manager = control_mgr
    await cr.init_one_catgirl("LanRetain", is_new=False, reload_pending=False)
    assert control_mgr.websocket is control_ws
    assert control_mgr._reload_pending is False
    assert control_mgr._reload_generation == 4

    # Case 4: Implicit persona-switch path — old manager already has _reload_pending=True
    # and init_one_catgirl(name, is_new=False) is called WITHOUT reload_pending kwarg
    # (both is_starting and is_active branches must still clear dying WS).
    implicit_starting_mgr = SimpleNamespace(
        websocket=dying_ws,
        is_active=False,
        is_starting=True,
        _reload_pending=True,
        _reload_generation=5,
    )
    rs.session_manager = implicit_starting_mgr
    await cr.init_one_catgirl("LanRetain", is_new=False)
    assert rs.session_manager is implicit_starting_mgr
    assert implicit_starting_mgr._reload_pending is True
    assert implicit_starting_mgr._reload_generation == 5
    assert implicit_starting_mgr.websocket is None

    implicit_active_mgr = SimpleNamespace(
        websocket=dying_ws,
        is_active=True,
        is_starting=False,
        character_prompt="old",
        voice_id="old",
        _reload_pending=True,
        _reload_generation=6,
    )
    rs.session_manager = implicit_active_mgr
    await cr.init_one_catgirl("LanRetain", is_new=False)
    assert rs.session_manager is implicit_active_mgr
    assert implicit_active_mgr._reload_pending is True
    assert implicit_active_mgr._reload_generation == 6
    assert implicit_active_mgr.websocket is None


