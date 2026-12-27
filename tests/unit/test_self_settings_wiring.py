# -*- coding: utf-8 -*-
"""Wiring and integration tests for PR 2: tool_calling, agent_router, self_settings_router, and web_app."""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from config import AUTOSTART_CSRF_TOKEN
from main_logic import nekopower_enable
from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.self_settings import (
    ExtractedIntent,
    SelfSettingsLedger,
    cards,
    configure_host,
    extractor,
    ledger as ledger_mod,
    service,
)
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolRegistry
from main_routers import agent_router, self_settings_router

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(copy.deepcopy(payload))


def _make_session_mixin(*, agent_enabled: bool = False, lang: str = "zh") -> ToolCallingMixin:
    mgr = object.__new__(ToolCallingMixin)
    mgr.lanlan_name = "Lan"
    mgr.user_language = lang
    mgr.tool_registry = ToolRegistry()
    mgr.agent_flags = {"agent_enabled": agent_enabled}
    mgr._is_agent_enabled = lambda: bool(mgr.agent_flags.get("agent_enabled"))
    mgr._turn_acted_through_tools = False
    mgr._turn_has_spoken = False
    mgr._latest_user_utterance = ""
    mgr.current_speech_id = "speech-1"
    mgr.websocket = _FakeWebSocket()
    mgr.callbacks = []
    mgr.submit_proactive_callback = lambda payload: mgr.callbacks.append(copy.deepcopy(payload))
    mgr._fire_task = lambda coro: coro.close() if hasattr(coro, "close") else None
    return mgr


def test_web_app_registers_self_settings_router_before_pages_router():
    """app/main_server/web_app.py must import and mount self_settings_router before pages_router."""
    source = (REPO_ROOT / "app" / "main_server" / "web_app.py").read_text(encoding="utf-8")
    assert "from main_routers.self_settings_router import router as self_settings_router" in source
    idx_self = source.index("app.include_router(self_settings_router)")
    idx_pages = source.index("app.include_router(pages_router)")
    assert idx_self < idx_pages


def test_self_settings_router_installs_all_l3_host_hooks():
    """Importing self_settings_router installs all required L3 host hooks including generation-aware clear."""
    import inspect

    self_settings_router._install_self_settings_host_hooks()
    expected = {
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
    assert expected <= set(service._HOST_HOOKS)
    clear_sig = inspect.signature(service._HOST_HOOKS["clear_character_recent_history"])
    assert "expected_generation" in clear_sig.parameters
    reload_sig = inspect.signature(service._HOST_HOOKS["send_reload_page_notice"])
    assert "message_code" in reload_sig.parameters
    lang_sig = inspect.signature(service._HOST_HOOKS["apply_character_language_preference"])
    assert "expected_language" in lang_sig.parameters
    assert "expected_character_uid" in lang_sig.parameters


@pytest.mark.asyncio
async def test_self_settings_router_reload_hook_forwards_reload_page_persona_code():
    """Installed send_reload_page_notice hook preserves RELOAD_PAGE_PERSONA on non-Chinese messages."""
    import json

    self_settings_router._install_self_settings_host_hooks()
    hook = service._HOST_HOOKS["send_reload_page_notice"]

    # Emulate starlette WebSocketState enum equality: ws.client_state == ws.client_state.CONNECTED
    class _StateObj:
        CONNECTED = None  # populated below

    state_connected = _StateObj()
    state_connected.CONNECTED = state_connected

    class _ConnectedWs:
        def __init__(self) -> None:
            self.client_state = state_connected
            self.sent_texts: list[str] = []

        async def send_text(self, text: str) -> None:
            self.sent_texts.append(text)

    ws = _ConnectedWs()
    mgr = SimpleNamespace(websocket=ws)
    ok = await hook(mgr, "Persona updated; the page will reload shortly.", message_code="RELOAD_PAGE_PERSONA")
    assert ok is True
    assert len(ws.sent_texts) == 1
    outer = json.loads(ws.sent_texts[0])
    assert outer["type"] == "reload_page"
    inner = json.loads(outer["message"])
    assert inner["code"] == "RELOAD_PAGE_PERSONA"
    assert inner["details"]["message"] == "Persona updated; the page will reload shortly."


@pytest.mark.asyncio
async def test_tool_calling_registers_2param_self_settings_tracks_acted_and_passes_turn_utterance(
    monkeypatch: pytest.MonkeyPatch,
):
    """ToolCallingMixin registers 2-param self_settings (ON & OFF), tracks acted only on writes, and guards stale speech_id."""
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    for flag in (False, True):
        mgr = _make_session_mixin(agent_enabled=flag, lang="en")
        mgr._register_builtin_tools()
        tool = mgr.tool_registry.get("self_settings")
        assert tool is not None
        assert tool.metadata.get("source") == "builtin"
        assert set(tool.parameters["properties"]) == {"action", "request"}
        assert tool.parameters["required"] == ["action"]

    # Yields to external tool and refills when external tool is removed.
    mgr = _make_session_mixin(agent_enabled=False, lang="zh")
    ext = ToolDefinition(name="self_settings", description="ext", parameters={}, metadata={"source": "plugin"})
    mgr.tool_registry.register(ext, replace=True)
    assert mgr._register_self_settings_tool() is False
    assert mgr.tool_registry.get("self_settings") is ext
    mgr.unregister_tool("self_settings")
    restored = mgr.tool_registry.get("self_settings")
    assert restored is not None and restored.metadata.get("source") == "builtin"

    # Tracks _turn_acted_through_tools only when service returns acted=True, and drops stale utterance.
    captured_calls: list[dict[str, Any]] = []

    async def _fake_exec(**kwargs: Any) -> tuple[str, bool]:
        captured_calls.append(dict(kwargs))
        action = kwargs["arguments"].get("action")
        if action == "set":
            return ("updated", True)
        return ("listed", False)

    monkeypatch.setattr(service, "execute_tool_call", _fake_exec)

    mgr._latest_user_utterance = "list my settings"
    mgr.current_speech_id = "speech-10"
    mgr._turn_acted_through_tools = False
    await mgr._on_tool_call(
        ToolCall(
            call_id="c1",
            name="self_settings",
            arguments={"action": "list"},
            reply_owner=SimpleNamespace(speech_id="speech-10"),
        )
    )
    assert mgr._turn_acted_through_tools is False
    assert captured_calls[-1]["raw_user_text"] == "list my settings"

    # Matching active turn sets _turn_acted_through_tools=True and passes abort_if_stale() == False.
    mgr._latest_user_utterance = "turn on subtitles"
    mgr.current_speech_id = "speech-11"
    mgr._turn_acted_through_tools = False
    await mgr._on_tool_call(
        ToolCall(
            call_id="c2-active",
            name="self_settings",
            arguments={"action": "set", "request": "turn on subtitles"},
            reply_owner=SimpleNamespace(speech_id="speech-11"),
        )
    )
    assert captured_calls[-1]["raw_user_text"] == "turn on subtitles"
    assert captured_calls[-1]["abort_if_stale"]() is False
    assert mgr._turn_acted_through_tools is True

    # Stale reply_owner.speech_id must NOT inherit newer utterance OR mark newer turn acted.
    mgr._turn_acted_through_tools = False
    await mgr._on_tool_call(
        ToolCall(
            call_id="c2",
            name="self_settings",
            arguments={"action": "set", "request": "turn on subtitles"},
            reply_owner=SimpleNamespace(speech_id="speech-10"),
        )
    )
    assert captured_calls[-1]["raw_user_text"] == ""
    assert captured_calls[-1]["abort_if_stale"]() is True
    assert mgr._turn_acted_through_tools is False

    # Unowned call (reply_owner=None) and empty-speech_id owner must also pass raw_user_text="".
    await mgr._on_tool_call(
        ToolCall(
            call_id="c3",
            name="self_settings",
            arguments={"action": "set", "request": "turn on subtitles"},
            reply_owner=None,
        )
    )
    assert captured_calls[-1]["raw_user_text"] == ""
    assert captured_calls[-1]["abort_if_stale"]() is False
    assert mgr._turn_acted_through_tools is True

    await mgr._on_tool_call(
        ToolCall(
            call_id="c4",
            name="self_settings",
            arguments={"action": "set", "request": "turn on subtitles"},
            reply_owner=SimpleNamespace(speech_id=""),
        )
    )
    assert captured_calls[-1]["raw_user_text"] == ""


@pytest.mark.asyncio
async def test_agent_router_merges_questions_and_routes_self_settings_answers(monkeypatch: pytest.MonkeyPatch):
    """GET /api/agent/questions merges self-settings cards (even when tool_server is down) and routes answers."""
    cards.reset_for_tests()
    nekopower_enable.reset_for_tests()
    mgr = _make_session_mixin(agent_enabled=False, lang="en")
    monkeypatch.setattr(agent_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(agent_router, "_remote_backend_block", lambda: None)

    outcome, card = cards.create_card(
        character_name="Lan",
        lang="en",
        setting_key="autoMemoryRecallEnabled",
        risk="medium",
        via="tool",
        target_name="",
        target_value=False,
        old_value=True,
        restarts_session=False,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "autoMemoryRecallEnabled", "before": "on", "after": "off"}],
        short_summary="automatic memory recall: on -> off",
    )
    assert outcome == cards.ASKED

    # local_only=True returns waiting self_settings cards without calling tool_server.
    local_q = await agent_router.proxy_questions(local_only=True)
    assert any(row["task_id"] == card.task_id for row in local_q["questions"])

    # When NekoPower is OFF and tool_server fails while local self_settings cards wait,
    # returns HTTP 200 with local cards and agent_unreadable=True.
    class _BrokenClient:
        async def get(self, *_a, **_kw):
            raise RuntimeError("tool server down")

    monkeypatch.setattr(agent_router, "_get_http_client", lambda: _BrokenClient())
    fallback_q = await agent_router.proxy_questions()
    assert fallback_q["agent_unreadable"] is True
    assert any(row["task_id"] == card.task_id for row in fallback_q["questions"])

    # When NekoPower is ON and tool_server fails (unreachable or 503), MUST preserve HTTP 502
    # so existing frontends never treat a partial local-only list as an authoritative snapshot.
    mgr_on = _make_session_mixin(agent_enabled=True, lang="en")
    monkeypatch.setattr(agent_router, "get_session_manager", lambda: {"Lan": mgr_on})
    resp_err_on = await agent_router.proxy_questions()
    assert getattr(resp_err_on, "status_code", None) == 502

    class _Status503Client:
        async def get(self, *_a, **_kw):
            return SimpleNamespace(is_success=False, status_code=503)

    monkeypatch.setattr(agent_router, "_get_http_client", lambda: _Status503Client())
    resp_503_on = await agent_router.proxy_questions()
    assert getattr(resp_503_on, "status_code", None) == 502

    # local_only=True still returns waiting local cards even while NekoPower is ON.
    local_q_on = await agent_router.proxy_questions(local_only=True)
    assert any(row["task_id"] == card.task_id for row in local_q_on["questions"])

    monkeypatch.setattr(agent_router, "get_session_manager", lambda: {"Lan": mgr})

    # Answer via proxy_commission_answer (deny) resolves card in-process and delivers callback.
    ans = await agent_router.proxy_commission_answer(
        card.task_id,
        {"question_id": card.question_id, "choice": "deny"},
    )
    assert ans["success"] is True and ans["outcome"] == cards.DECLINED
    assert cards.get_card(card.task_id) is None
    assert len(mgr.callbacks) == 1
    cards.reset_for_tests()


def test_agent_router_remote_501_exemption_only_for_self_settings_and_keeps_csrf_origin_json(
    monkeypatch: pytest.MonkeyPatch,
):
    """Under NEKO_ACTIVITY_TRACKER_REMOTE=1, only self-settings answers bypass 501 while retaining JSON/CSRF/Origin."""
    cards.reset_for_tests()
    nekopower_enable.reset_for_tests()
    monkeypatch.setenv("NEKO_ACTIVITY_TRACKER_REMOTE", "1")

    mgr = _make_session_mixin(agent_enabled=False, lang="en")
    monkeypatch.setattr(agent_router, "get_session_manager", lambda: {"Lan": mgr})

    _, card = cards.create_card(
        character_name="Lan",
        lang="en",
        setting_key="autoMemoryRecallEnabled",
        risk="medium",
        via="tool",
        target_name="",
        target_value=False,
        old_value=True,
        restarts_session=False,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "autoMemoryRecallEnabled", "before": "on", "after": "off"}],
        short_summary="automatic memory recall: on -> off",
    )

    app = FastAPI()
    app.include_router(agent_router.router)
    client = TestClient(app)
    valid_headers = {
        "Origin": "http://testserver",
        "X-CSRF-Token": AUTOSTART_CSRF_TOKEN,
        "Content-Type": "application/json",
    }

    # 1. Task agent commission answer MUST still return 501 in remote mode.
    r_task = client.post(
        "/api/agent/commissions/comm-123/answer",
        headers=valid_headers,
        json={"choice": "once", "question_id": "q1"},
    )
    assert r_task.status_code == 501

    # 2. nekopower-enable card answer MUST still return 501 in remote mode.
    r_enable = client.post(
        "/api/agent/commissions/nekopower-enable:Lan/answer",
        headers=valid_headers,
        json={"choice": "yes", "question_id": "en-1"},
    )
    assert r_enable.status_code == 501

    # 3. self-settings answer without application/json -> 415.
    r_415 = client.post(
        f"/api/agent/commissions/{card.task_id}/answer",
        headers={"Origin": "http://testserver", "X-CSRF-Token": AUTOSTART_CSRF_TOKEN, "Content-Type": "text/plain"},
        content="not json",
    )
    assert r_415.status_code == 415

    # 4. self-settings answer with missing CSRF -> 403.
    r_403_csrf = client.post(
        f"/api/agent/commissions/{card.task_id}/answer",
        headers={"Origin": "http://testserver", "Content-Type": "application/json"},
        json={"question_id": card.question_id, "choice": "deny"},
    )
    assert r_403_csrf.status_code == 403

    # 5. self-settings answer with untrusted Origin -> 403.
    r_403_origin = client.post(
        f"/api/agent/commissions/{card.task_id}/answer",
        headers={"Origin": "https://evil.example", "X-CSRF-Token": AUTOSTART_CSRF_TOKEN, "Content-Type": "application/json"},
        json={"question_id": card.question_id, "choice": "deny"},
    )
    assert r_403_origin.status_code == 403

    # 6. self-settings answer with valid JSON + CSRF + Origin succeeds with 200 in remote mode!
    r_ok = client.post(
        f"/api/agent/commissions/{card.task_id}/answer",
        headers=valid_headers,
        json={"question_id": card.question_id, "choice": "deny"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["outcome"] == cards.DECLINED
    cards.reset_for_tests()


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime_enabled", [False, True])
async def test_e2e_tool_calling_real_preferences_real_ledger_broadcast_and_rest_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_enabled: bool,
):
    """End-to-end flow: ToolCallingMixin -> SelfSettingsService -> real utils.preferences -> real SQLite ledger -> REST rollback."""
    from utils import chat_avatar_connections, preferences as real_prefs
    from utils.config_manager import ConfigManager

    cards.reset_for_tests()
    service.reset_host_for_tests()

    real_docs = tmp_path / "e2e_docs"
    real_docs.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ConfigManager, "_get_documents_directory", lambda self: real_docs)
    real_cm = ConfigManager("TestE2ESelfSettings")
    real_root = Path(real_cm.app_docs_dir)
    real_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(real_prefs, "_config_manager", real_cm)

    test_ledger = SelfSettingsLedger(real_root / "self_settings_ledger.db")
    ledger_mod.set_default_ledger(test_ledger)

    broadcasts: list[dict[str, Any]] = []

    async def _fake_broadcast(
        revision: int,
        changed_keys: list[str],
        ui_language: str | None = None,
        ui_language_revision: int | None = None,
    ) -> None:
        broadcasts.append({
            "revision": revision,
            "changed_keys": list(changed_keys),
            "ui_language": ui_language,
            "ui_language_revision": ui_language_revision,
        })

    monkeypatch.setattr(
        chat_avatar_connections,
        "notify_conversation_settings_changed",
        _fake_broadcast,
        raising=False,
    )

    from main_logic.role_runtime import composition
    from utils.config_manager.reserved_schema import set_reserved

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1" if runtime_enabled else "0")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    mgr = _make_session_mixin(agent_enabled=False, lang="zh")
    profile = {}
    set_reserved(profile, "character_uid", "a" * 32)
    mgr.character_basic_config = {"Lan": profile}
    mgr.session = object()
    mgr._register_builtin_tools()
    configure_host(
        get_config_manager=lambda: real_cm,
        get_session_manager=lambda: {"Lan": mgr},
    )

    # Seed baseline state via real preferences module.
    real_prefs.save_global_conversation_settings_versioned(
        {"subtitleEnabled": False},
        audit_origin="baseline",
    )

    async def _fake_llm(**kwargs: Any) -> ExtractedIntent:
        del kwargs
        return ExtractedIntent(
            action="set",
            key="subtitleEnabled",
            value=True,
            user_requested_this_change=True,
            used_llm=True,
        )

    monkeypatch.setattr(extractor, "extract_intent_with_llm", _fake_llm)

    # Execute through ToolCallingMixin._on_tool_call just like a real session turn.
    mgr._latest_user_utterance = "please turn on subtitles"
    mgr.current_speech_id = "turn-42"
    result = await mgr._on_tool_call(
        ToolCall(
            call_id="tc-1",
            name="self_settings",
            arguments={"action": "set", "request": "turn on subtitles"},
            reply_owner=SimpleNamespace(speech_id="turn-42"),
        )
    )
    assert not result.is_error
    assert mgr._turn_acted_through_tools is True

    snap = await real_prefs.aload_global_conversation_settings_snapshot()
    assert snap.settings["subtitleEnabled"] is True
    assert broadcasts[-1]["changed_keys"] == ["subtitleEnabled"]

    rows = await test_ledger.list_changes(limit=10)
    assert len(rows) == 1
    cid = rows[0]["change_id"]
    assert rows[0]["old_value"] is False and rows[0]["new_value"] is True

    # Roll back via real self_settings_router REST endpoint.
    app = FastAPI()
    app.include_router(self_settings_router.router)
    client = TestClient(app, headers={"X-CSRF-Token": AUTOSTART_CSRF_TOKEN})
    resp = client.post(f"/api/self-settings/changes/{cid}/rollback", json={"force": False})
    assert resp.status_code == 200
    assert resp.json()["reverted_change"]["status"] == "reverted"

    snap_after = await real_prefs.aload_global_conversation_settings_snapshot()
    assert snap_after.settings["subtitleEnabled"] is False

    if runtime_enabled:
        # A retry after the user rolled the change back must not reapply it.
        mgr._turn_acted_through_tools = False
        retry = await mgr._on_tool_call(ToolCall(
            call_id="tc-1", name="self_settings",
            arguments={"action": "set", "request": "turn on subtitles"},
            reply_owner=SimpleNamespace(speech_id="turn-42"),
        ))
        assert retry.output == "" and not mgr._turn_acted_through_tools
        assert (await real_prefs.aload_global_conversation_settings_snapshot()).settings["subtitleEnabled"] is False
        assert len(await test_ledger.list_changes()) == 2

    cards.reset_for_tests()
    service.reset_host_for_tests()
    ledger_mod.set_default_ledger(None)


@pytest.mark.asyncio
async def test_agent_router_is_any_agent_enabled_supports_role_state_field_view_mapping(
    monkeypatch: pytest.MonkeyPatch,
):
    """_is_any_agent_enabled accepts non-dict Mapping views (_RoleStateFieldView) and fails closed on empty/error."""
    from collections.abc import Mapping

    from main_routers.shared_state import _RoleStateFieldView

    cards.reset_for_tests()
    nekopower_enable.reset_for_tests()

    mgr_off = _make_session_mixin(agent_enabled=False, lang="en")
    role_state = {"Lan": SimpleNamespace(session_manager=mgr_off)}
    field_view = _RoleStateFieldView(role_state, "session_manager")
    assert not isinstance(field_view, dict)
    assert isinstance(field_view, Mapping)

    monkeypatch.setattr(agent_router, "get_session_manager", lambda: field_view)
    assert agent_router._is_any_agent_enabled() is False

    _, card = cards.create_card(
        character_name="Lan",
        lang="en",
        setting_key="autoMemoryRecallEnabled",
        risk="medium",
        via="tool",
        target_name="",
        target_value=False,
        old_value=True,
        restarts_session=False,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "autoMemoryRecallEnabled", "before": "on", "after": "off"}],
        short_summary="automatic memory recall: on -> off",
    )

    class _BrokenClient:
        async def get(self, *_a, **_kw):
            raise RuntimeError("tool server offline")

    monkeypatch.setattr(agent_router, "_get_http_client", lambda: _BrokenClient())

    # Production _RoleStateFieldView with agent_enabled=False: returns local cards with agent_unreadable=True.
    resp_off = await agent_router.proxy_questions()
    assert isinstance(resp_off, dict)
    assert resp_off["agent_unreadable"] is True
    assert any(row["task_id"] == card.task_id for row in resp_off["questions"])

    # Flipping to agent_enabled=True through the same Mapping view preserves HTTP 502 on tool_server failure.
    role_state["Lan"].session_manager = _make_session_mixin(agent_enabled=True, lang="en")
    assert agent_router._is_any_agent_enabled() is True
    resp_on = await agent_router.proxy_questions()
    assert getattr(resp_on, "status_code", None) == 502

    # Empty view (all None slots) and unreadable getter both fail closed (True -> preserve 502).
    role_state["Lan"].session_manager = None
    assert agent_router._is_any_agent_enabled() is True

    def _boom_sm():
        raise RuntimeError("shared_state uninitialized")

    monkeypatch.setattr(agent_router, "get_session_manager", _boom_sm)
    assert agent_router._is_any_agent_enabled() is True
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_tool_calling_aborts_stale_turn_before_writing_and_isolates_acted_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """If a newer turn starts while self_settings awaits the recognition LLM, old turn aborts with zero write and leaves new turn's acted flag clean."""
    import asyncio
    from utils import preferences as real_prefs
    from utils.config_manager import ConfigManager

    cards.reset_for_tests()
    service.reset_host_for_tests()

    docs = tmp_path / "stale_turn_docs"
    docs.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ConfigManager, "_get_documents_directory", lambda self: docs)
    real_cm = ConfigManager("TestStaleTurnSelfSettings")
    root = Path(real_cm.app_docs_dir)
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(real_prefs, "_config_manager", real_cm)

    test_ledger = SelfSettingsLedger(root / "self_settings_ledger.db")
    ledger_mod.set_default_ledger(test_ledger)
    real_prefs.save_global_conversation_settings_versioned({"subtitleEnabled": False}, audit_origin="baseline")

    mgr = _make_session_mixin(agent_enabled=False, lang="en")
    mgr._register_builtin_tools()
    configure_host(
        get_config_manager=lambda: real_cm,
        get_session_manager=lambda: {"Lan": mgr},
    )

    llm_started = asyncio.Event()
    release_llm = asyncio.Event()

    async def _slow_llm(**_kwargs: Any) -> ExtractedIntent:
        llm_started.set()
        await release_llm.wait()
        return ExtractedIntent(
            action="set",
            key="subtitleEnabled",
            value=True,
            user_requested_this_change=True,
            used_llm=True,
        )

    monkeypatch.setattr(extractor, "extract_intent_with_llm", _slow_llm)

    mgr._latest_user_utterance = "turn on subtitles"
    mgr.current_speech_id = "turn-A"
    mgr._turn_acted_through_tools = False

    old_turn_task = asyncio.create_task(
        mgr._on_tool_call(
            ToolCall(
                call_id="tc-stale",
                name="self_settings",
                arguments={"action": "set", "request": "turn on subtitles"},
                reply_owner=SimpleNamespace(speech_id="turn-A"),
            )
        )
    )
    try:
        await asyncio.wait_for(llm_started.wait(), timeout=2.0)
        # Turn B starts while Turn A is still waiting on recognition LLM!
        mgr.current_speech_id = "turn-B"
        mgr._latest_user_utterance = "hello new turn"
        mgr._turn_acted_through_tools = False
        release_llm.set()
        res = await asyncio.wait_for(old_turn_task, timeout=2.0)
        assert res.output == ""
        assert mgr._turn_acted_through_tools is False
        snap = await real_prefs.aload_global_conversation_settings_snapshot()
        assert snap.settings["subtitleEnabled"] is False
        assert await test_ledger.list_changes(limit=10) == []
    finally:
        release_llm.set()
        cards.reset_for_tests()
        service.reset_host_for_tests()
        ledger_mod.set_default_ledger(None)


@pytest.mark.asyncio
async def test_tool_calling_captures_fallback_turn_id_before_light_bubble_for_unowned_calls(
    monkeypatch: pytest.MonkeyPatch,
):
    """Unowned calls (reply_owner=None) capture fallback_turn_id before awaiting light_bubble so a turn switch during light_bubble marks them stale."""
    mgr = _make_session_mixin(agent_enabled=False, lang="en")
    mgr._register_builtin_tools()

    captured: list[dict[str, Any]] = []

    async def _fake_exec(**kwargs: Any) -> tuple[str, bool]:
        captured.append(dict(kwargs))
        if callable(kwargs.get("abort_if_stale")) and kwargs["abort_if_stale"]():
            return ("", False)
        return ("card sent", True)

    monkeypatch.setattr(service, "execute_tool_call", _fake_exec)

    async def _light_bubble_that_switches_turn(_lit: bool) -> None:
        # Simulate a newer turn arriving while light_bubble(True) awaits!
        mgr.current_speech_id = "turn-voice-2"

    mgr._push_focus_thinking = _light_bubble_that_switches_turn
    mgr._turn_has_spoken = False
    mgr.current_speech_id = "turn-voice-1"
    mgr._latest_user_utterance = "previous utterance"
    mgr._turn_acted_through_tools = False

    res = await mgr._on_tool_call(
        ToolCall(
            call_id="tc-voice-prebubble",
            name="self_settings",
            arguments={"action": "set", "request": "turn on subtitles"},
            reply_owner=None,
        )
    )
    assert len(captured) == 1
    assert captured[0]["raw_user_text"] == ""
    assert captured[0]["abort_if_stale"]() is True
    assert res.output == ""
    assert mgr._turn_acted_through_tools is False
