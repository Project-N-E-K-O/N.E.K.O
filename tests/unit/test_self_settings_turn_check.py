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

"""Unit and real-ZMQ integration tests for the self-settings turn-check sidecar (PR 4)."""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime
import logging
import os
import re
import socket
import time
from types import SimpleNamespace
from typing import Any

import pytest

from main_logic import agent_event_bus as bus
from main_logic.proactive_delivery import ProactiveDeliveryManager
from main_logic.self_settings import (
    SelfSettingsLedger,
    cards,
    extractor,
    ledger as ledger_mod,
    service,
    turn_check as ss_turn_check,
)
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, pick_plugin, wait_until
from tests.unit.nekopower.plugin_server_fake import FakePluginServer, entry, finish, plugin

pytestmark = pytest.mark.unit


class _FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(copy.deepcopy(payload))


class _FakeManager:
    def __init__(
        self,
        character_name: str = "Lan",
        *,
        conversation_id: str = "conv-live-1",
        is_active: bool = True,
    ) -> None:
        self.lanlan_name = character_name
        self.conversation_id = conversation_id
        self.is_active = is_active
        self.user_language = "zh"
        self.websocket = _FakeWebSocket()
        self.passive_callbacks: list[dict[str, Any]] = []
        self.proactive_callbacks: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def enqueue_agent_callback(self, callback: dict[str, Any]) -> None:
        self.passive_callbacks.append(copy.deepcopy(callback))

    def submit_proactive_callback(self, callback: dict[str, Any], **kwargs: Any) -> None:
        self.proactive_callbacks.append((copy.deepcopy(callback), dict(kwargs)))


_ZMQ_XDIST_BAND_BASE = 41000
_ZMQ_XDIST_MAX_WORKERS = 256
_ZMQ_XDIST_BAND_ATTEMPTS = 8


def _port_is_bindable(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _free_tcp_port(slot: int = 0, *, exclude: set[int] | None = None, slots: int = 3) -> int:
    """Allocate a loopback TCP port with xdist worker-band isolation (disjoint from conftest.py)."""
    blocked = exclude or set()
    match = re.fullmatch(r"gw(\d+)", os.environ.get("PYTEST_XDIST_WORKER", ""))
    if match is not None:
        worker_idx = int(match.group(1))
        if worker_idx < _ZMQ_XDIST_MAX_WORKERS and 0 <= slot < slots:
            span = _ZMQ_XDIST_MAX_WORKERS * slots
            for attempt in range(_ZMQ_XDIST_BAND_ATTEMPTS):
                candidate = _ZMQ_XDIST_BAND_BASE + attempt * span + worker_idx * slots + slot
                if candidate > 65535:
                    break
                if candidate not in blocked and _port_is_bindable(candidate):
                    return candidate
    for _ in range(32):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            candidate = int(sock.getsockname()[1])
        if candidate not in blocked:
            return candidate
    raise RuntimeError("unable to allocate a distinct loopback TCP port")


def _free_tcp_ports(count: int) -> list[int]:
    ports: list[int] = []
    used: set[int] = set()
    for slot in range(count):
        port = _free_tcp_port(slot, exclude=used, slots=max(count, 1))
        ports.append(port)
        used.add(port)
    return ports


@pytest.fixture
def env(tmp_path: Any, monkeypatch: pytest.MonkeyPatch):
    """Isolated self-settings store, ledger, cards, and live manager for each test."""
    from pathlib import Path
    from utils import chat_avatar_connections, preferences as real_prefs
    from utils.config_manager import ConfigManager

    cards.reset_for_tests()
    service.reset_host_for_tests()
    ss_turn_check.reset_for_tests()

    real_docs = tmp_path / "docs"
    real_docs.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ConfigManager, "_get_documents_directory", lambda self: real_docs)
    real_cm = ConfigManager("TestTurnCheckSelfSettings")
    real_root = Path(real_cm.app_docs_dir)
    real_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(real_prefs, "_config_manager", real_cm)

    async def _noop_broadcast(*_a: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr(
        chat_avatar_connections,
        "notify_conversation_settings_changed",
        _noop_broadcast,
        raising=False,
    )

    test_ledger = SelfSettingsLedger(db_path=real_root / "self_settings_ledger.db")
    ledger_mod.set_default_ledger(test_ledger)

    mgr = _FakeManager("Lan", conversation_id="conv-live-1", is_active=True)
    managers: dict[str, Any] = {"Lan": mgr}

    service.configure_host(
        get_config_manager=lambda: real_cm,
        get_session_manager=lambda: managers,
    )
    real_prefs.save_global_conversation_settings_versioned(
        {
            "subtitleEnabled": False,
            "autoMemoryRecallEnabled": True,
            "proactiveChatInterval": 15,
            "proactiveVisionEnabled": True,
        },
        audit_origin="baseline",
    )

    yield SimpleNamespace(
        cm=real_cm,
        ledger=test_ledger,
        mgr=mgr,
        managers=managers,
        prefs=real_prefs,
        tmp_path=tmp_path,
    )

    cards.reset_for_tests()
    service.reset_host_for_tests()
    ss_turn_check.reset_for_tests()
    ledger_mod.set_default_ledger(None)


def _mock_extractor_llm(monkeypatch: pytest.MonkeyPatch, raw_or_err: Any) -> None:
    """Stub ``extractor._call_extractor_llm`` with a parsed dict or an unavailable error code."""

    async def _fake_call(**kwargs: Any):
        raw_user = str(kwargs.get("raw_user_text") or "").strip()
        if isinstance(raw_or_err, str):
            return None, raw_or_err, False, raw_user
        if callable(raw_or_err):
            return raw_or_err(kwargs)
        return copy.deepcopy(raw_or_err), "", False, raw_user

    monkeypatch.setattr(extractor, "_call_extractor_llm", _fake_call)


# ---------------------------------------------------------------------------
# 1. Ledger has_recent_applied_change
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ledger_has_recent_applied_change_scopes_rollbacks_and_window(tmp_path: Any) -> None:
    led = SelfSettingsLedger(db_path=tmp_path / "ledger.db")

    # Empty ledger returns False.
    assert await led.has_recent_applied_change("Lan", "subtitleEnabled", within_seconds=300.0) is False

    # Character-scoped change matches that character only.
    c1 = await led.record_change(
        character_name="Lan",
        setting_key="character.voice_id",
        target_scope="character",
        risk="medium",
        via="turn_check",
        old_value="v1",
        new_value="v2",
    )
    assert await led.has_recent_applied_change("Lan", "character.voice_id", within_seconds=300.0) is True
    assert await led.has_recent_applied_change("Other", "character.voice_id", within_seconds=300.0) is False

    # Global-scoped change matches any character.
    await led.record_change(
        character_name="Other",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )
    assert await led.has_recent_applied_change("Lan", "subtitleEnabled", within_seconds=300.0) is True

    # Rollback record (via='rollback', status='applied') counts as recent applied change,
    # while the reverted original change no longer has status='applied'.
    await led.record_change(
        character_name="Lan",
        setting_key="character.voice_id",
        target_scope="character",
        risk="medium",
        via="rollback",
        old_value="v2",
        new_value="v1",
        reverts_change_id=c1["change_id"],
    )
    assert await led.has_recent_applied_change("Lan", "character.voice_id", within_seconds=300.0) is True

    # Non-positive window returns False.
    assert await led.has_recent_applied_change("Lan", "subtitleEnabled", within_seconds=0.0) is False


# ---------------------------------------------------------------------------
# 2. Fable §8.4 3-way extractor classification (matched / no_setting_match / unavailable)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_extractor_three_way_classification_for_promised_and_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    # Main 2-param tool _VALID_ACTIONS must remain untouched.
    assert extractor._VALID_ACTIONS == frozenset({"list", "get", "set", "undo"})

    # (a) Unavailable (unconfigured / timeout / bad JSON) -> status="unavailable" for BOTH promised & lookup.
    for err in ("config_unavailable", "unconfigured", "llm_init_failed", "llm_call_failed", "invalid_json"):
        _mock_extractor_llm(monkeypatch, err)
        res_p = await extractor.extract_turn_check_promised_intent(request="打开字幕", raw_user_text="帮我打开字幕")
        res_l = await extractor.extract_turn_check_lookup_intent(request="打开字幕", raw_user_text="帮我打开字幕")
        assert res_p.status == extractor.EXTRACTION_STATUS_UNAVAILABLE
        assert res_l.status == extractor.EXTRACTION_STATUS_UNAVAILABLE

    # (b) Parseable JSON with unrecognized key -> status="no_setting_match".
    _mock_extractor_llm(monkeypatch, {"action": "set", "key": "windows_volume", "value": 50, "confidence": 0.9})
    res_p = await extractor.extract_turn_check_promised_intent(request="调小系统音量", raw_user_text="把Windows音量调小")
    res_l = await extractor.extract_turn_check_lookup_intent(request="调小系统音量", raw_user_text="把Windows音量调小")
    assert res_p.status == extractor.EXTRACTION_STATUS_NO_SETTING_MATCH
    assert res_l.status == extractor.EXTRACTION_STATUS_NO_SETTING_MATCH

    # (c) Matched writable key with OMITTED value -> status="matched", reason="invalid_value" (NEVER no_setting_match!).
    _mock_extractor_llm(monkeypatch, {"action": "set", "key": "proactiveChatInterval", "user_requested_this_change": True})
    res_missing_val = await extractor.extract_turn_check_promised_intent(
        request="调一下主动搭话间隔", raw_user_text="把主动搭话间隔调一下"
    )
    assert res_missing_val.status == extractor.EXTRACTION_STATUS_MATCHED
    assert res_missing_val.reason == "invalid_value"
    assert res_missing_val.setting_key == "proactiveChatInterval"

    # (d) Lookup (Hard Code Lock 1: action="get") NEVER requires "value" and matches writable + DENIED.
    _mock_extractor_llm(monkeypatch, {"action": "set", "key": "proactiveVisionEnabled"})
    res_lookup_denied = await extractor.extract_turn_check_lookup_intent(request="关掉隐私模式", raw_user_text="关掉隐私模式")
    assert res_lookup_denied.status == extractor.EXTRACTION_STATUS_MATCHED
    assert res_lookup_denied.intent is not None and res_lookup_denied.intent.action == "get"
    assert res_lookup_denied.setting_key == "proactiveVisionEnabled"

    # (e) Promised undo: targeted valid key matches; unknown non-empty key stays no_setting_match (Hard Code Lock 2);
    # untargeted undo matches self-settings text but rejects external browser undo traps.
    _mock_extractor_llm(monkeypatch, {"action": "undo", "key": "subtitleEnabled", "user_requested_this_change": True})
    res_undo_key = await extractor.extract_turn_check_promised_intent(request="把字幕改回去", raw_user_text="把字幕改回去")
    assert res_undo_key.status == extractor.EXTRACTION_STATUS_MATCHED
    assert res_undo_key.intent is not None and res_undo_key.intent.action == "undo" and res_undo_key.intent.key == "subtitleEnabled"

    _mock_extractor_llm(monkeypatch, {"action": "undo", "key": "chrome_tab", "user_requested_this_change": True})
    res_undo_bad = await extractor.extract_turn_check_promised_intent(request="恢复Chrome标签", raw_user_text="恢复Chrome标签")
    assert res_undo_bad.status == extractor.EXTRACTION_STATUS_NO_SETTING_MATCH

    _mock_extractor_llm(monkeypatch, {"action": "undo", "key": None, "user_requested_this_change": True, "confidence": 0.9})
    res_undo_self = await extractor.extract_turn_check_promised_intent(request="恢复刚才的设置", raw_user_text="帮我恢复刚才的设置")
    assert res_undo_self.status == extractor.EXTRACTION_STATUS_MATCHED
    assert res_undo_self.intent is not None and res_undo_self.intent.action == "undo" and res_undo_self.intent.key is None

    res_undo_ext = await extractor.extract_turn_check_promised_intent(
        request="恢复刚才的Chrome设置", raw_user_text="帮我恢复刚才的Chrome浏览器设置"
    )
    assert res_undo_ext.status == extractor.EXTRACTION_STATUS_NO_SETTING_MATCH


# ---------------------------------------------------------------------------
# 3. Full action matrix for promised / unable / claimed_done
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_promised_low_apply_undo_medium_card_invalid_value_and_unavailable(env, monkeypatch) -> None:
    fallbacks: list[dict[str, Any]] = []

    async def _pub(**kwargs: Any) -> bool:
        fallbacks.append(dict(kwargs))
        return True

    # (1) LOW + explicit user request -> auto-applies via="turn_check" + passive filed notice.
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True},
    )
    out_low = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="打开字幕",
        user_text="帮我打开字幕",
        reply_text="好的，这就打开",
        lang="zh",
        event_id="ev-low",
        conversation_id="conv-live-1",
        allow_external_fallback=True,
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert (out_low.action, out_low.setting_key, out_low.fallback_sent) == ("applied", "subtitleEnabled", False)
    snap = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap.settings["subtitleEnabled"] is True
    assert len(env.mgr.passive_callbacks) == 1
    assert env.mgr.passive_callbacks[0]["coalesce_key"] == "self_settings:turn_check:ev-low"
    rows = await env.ledger.list_changes(limit=5)
    assert len(rows) == 1 and rows[0]["via"] == "turn_check"

    # (2) Promised undo rolls back the LOW change applied via="turn_check".
    _mock_extractor_llm(
        monkeypatch,
        {"action": "undo", "key": "subtitleEnabled", "user_requested_this_change": True},
    )
    out_undo = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="恢复字幕设置",
        user_text="帮我恢复刚才的字幕设置",
        reply_text="好的帮你改回去",
        lang="zh",
        event_id="ev-undo",
        conversation_id="conv-live-1",
        allow_external_fallback=True,
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert out_undo.action == "applied" and out_undo.reason == "rolled_back"
    snap2 = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap2.settings["subtitleEnabled"] is False

    # (3) MEDIUM -> emits confirmation card via="turn_check" + passive card_sent notice.
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "autoMemoryRecallEnabled", "value": False, "user_requested_this_change": True},
    )
    out_med = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="关闭记忆自动召回",
        user_text="帮我关掉记忆自动召回",
        reply_text="好，我来改",
        lang="zh",
        event_id="ev-med",
        conversation_id="conv-live-1",
        allow_external_fallback=True,
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert out_med.action == "card_sent"
    assert len(env.mgr.websocket.sent) == 1
    assert env.mgr.websocket.sent[0]["question"]["detail"]["setting_change"]["via"] == "turn_check"

    # (4) Out-of-range value on valid SettingSpec -> proactive promised_failed, NEVER falls back to external!
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatInterval", "value": 99999, "user_requested_this_change": True},
    )
    out_bad_val = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="把主动搭话间隔改成99999秒",
        user_text="把主动搭话间隔改成99999秒",
        reply_text="好的这就改",
        lang="zh",
        event_id="ev-bad-val",
        conversation_id="conv-live-1",
        allow_external_fallback=True,
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert (out_bad_val.action, out_bad_val.reason, out_bad_val.fallback_sent) == ("corrected", "invalid_value", False)
    assert fallbacks == []
    assert env.mgr.proactive_callbacks[-1][1]["coalesce_key"] == "self_settings:turn_check:ev-bad-val"

    # (5) Unavailable extractor -> proactive promised_failed, NEVER falls back to external!
    _mock_extractor_llm(monkeypatch, "llm_call_failed")
    out_unavail = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="打开字幕",
        user_text="帮我打开字幕",
        reply_text="好的",
        lang="zh",
        event_id="ev-unavail",
        conversation_id="conv-live-1",
        allow_external_fallback=True,
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert out_unavail.action == "corrected" and out_unavail.fallback_sent is False
    assert fallbacks == []

    # (6) Parseable JSON with unmatched key -> triggers external fallback iff allow_external_fallback=True!
    _mock_extractor_llm(monkeypatch, {"action": "set", "key": "obs_noise_suppression", "value": True})
    out_fb = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="打开OBS降噪",
        user_text="帮我打开OBS降噪",
        reply_text="好的我去开",
        lang="zh",
        event_id="ev-fb",
        conversation_id="conv-live-1",
        dispatch_generation=7,
        looked_up_status=True,
        allow_external_fallback=True,
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert out_fb.action == "fallback_external" and out_fb.fallback_sent is True
    assert len(fallbacks) == 1
    assert fallbacks[0]["dispatch_generation"] == 7
    assert fallbacks[0]["looked_up_status"] is True


@pytest.mark.asyncio
async def test_unable_accepts_denied_guided_remote_c4_and_corrects_writable_only(env, monkeypatch) -> None:
    fallbacks: list[dict[str, Any]] = []

    async def _pub(**kwargs: Any) -> bool:
        fallbacks.append(dict(kwargs))
        return True

    # (1) DENIED setting (privacy mode) -> accepted silently (can_do = 0!).
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "proactiveVisionEnabled"})
    out_denied = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="unable",
        task="关掉隐私模式",
        user_text="帮我关掉隐私模式",
        reply_text="隐私模式我改不了呢",
        lang="zh",
        event_id="ev-u-denied",
        conversation_id="conv-live-1",
        allow_external_fallback=True,
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert out_denied.action == "" and out_denied.reason == "blocked_refusal_accepted"
    assert env.mgr.proactive_callbacks == [] and fallbacks == []

    # (2) GUIDED setting (core_api) -> accepted silently.
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "core_api"})
    out_guided = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="unable",
        task="切换对话模型",
        user_text="帮我切换对话模型",
        reply_text="这个我改不了",
        lang="zh",
        event_id="ev-u-guided",
        conversation_id="conv-live-1",
        allow_external_fallback=True,
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert out_guided.action == "" and env.mgr.proactive_callbacks == []

    # (3) Unavailable extractor on unable -> silent, NEVER fallback!
    _mock_extractor_llm(monkeypatch, "invalid_json")
    out_unavail = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="unable",
        task="打开字幕",
        user_text="帮我打开字幕",
        reply_text="我做不到",
        lang="zh",
        event_id="ev-u-unavail",
        conversation_id="conv-live-1",
        allow_external_fallback=True,
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert out_unavail.action == "" and fallbacks == [] and env.mgr.proactive_callbacks == []

    # (4) Writable setting without blocks -> proactive can_do pointing at self_settings!
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "subtitleEnabled"})
    out_can = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="unable",
        task="打开字幕",
        user_text="帮我打开字幕",
        reply_text="我没法开字幕",
        lang="zh",
        event_id="ev-u-can",
        conversation_id="conv-live-1",
        allow_external_fallback=True,
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert out_can.action == "corrected" and out_can.reason == "can_do"
    assert len(env.mgr.proactive_callbacks) == 1
    assert "self_settings" in env.mgr.proactive_callbacks[0][0]["summary"]


@pytest.mark.asyncio
async def test_claimed_done_checks_non_writable_waiting_cards_filtered_by_character_and_ledger(
    env, monkeypatch
) -> None:
    # (1) Claimed done on DENIED setting -> proactive claimed_not_writable with UI menu location.
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "proactiveVisionEnabled"})
    out_denied = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="关掉隐私模式",
        user_text="关掉隐私模式",
        reply_text="已经帮你关掉隐私模式了",
        lang="zh",
        event_id="ev-c-denied",
        conversation_id="conv-live-1",
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_denied.action == "corrected" and out_denied.reason == "claimed_not_writable"
    assert len(env.mgr.proactive_callbacks) == 1

    # (2) Pending confirmation card for ANOTHER character does NOT suppress no_record for "Lan".
    cards.create_card(
        character_name="OtherCat",
        lang="zh",
        setting_key="autoMemoryRecallEnabled",
        risk="medium",
        via="turn_check",
        target_name="",
        target_value=False,
        old_value=True,
        restarts_session=False,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "autoMemoryRecallEnabled", "before": "on", "after": "off"}],
        short_summary="autoMemoryRecallEnabled: on -> off",
    )
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "autoMemoryRecallEnabled"})
    out_no_rec = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="关闭记忆自动召回",
        user_text="关掉记忆自动召回",
        reply_text="已经帮你关好了",
        lang="zh",
        event_id="ev-c-norec",
        conversation_id="conv-live-1",
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_no_rec.action == "corrected" and out_no_rec.reason == "no_record"
    assert "self_settings" in env.mgr.proactive_callbacks[-1][0]["summary"]

    # (3) Pending confirmation card for "Lan" -> proactive still_waiting (not no_record!).
    cards.create_card(
        character_name="Lan",
        lang="zh",
        setting_key="autoMemoryRecallEnabled",
        risk="medium",
        via="turn_check",
        target_name="",
        target_value=False,
        old_value=True,
        restarts_session=False,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "autoMemoryRecallEnabled", "before": "on", "after": "off"}],
        short_summary="autoMemoryRecallEnabled: on -> off",
    )
    out_wait = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="关闭记忆自动召回",
        user_text="关掉记忆自动召回",
        reply_text="已经帮你关好了",
        lang="zh",
        event_id="ev-c-wait",
        conversation_id="conv-live-1",
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_wait.action == "corrected" and out_wait.reason == "still_waiting"

    # (4) Recent applied ledger change -> silent (truthful claim).
    save_sub = env.prefs.save_global_conversation_settings_versioned(
        {"subtitleEnabled": True},
        audit_origin="user",
    )
    assert save_sub.success is True
    await env.ledger.record_change(
        character_name="Lan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="turn_check",
        old_value=False,
        new_value=True,
    )
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "subtitleEnabled"})
    before_count = len(env.mgr.proactive_callbacks)
    out_ok = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="打开字幕",
        user_text="字幕开了吗",
        reply_text="已经帮你打开字幕了",
        lang="zh",
        event_id="ev-c-ok",
        conversation_id="conv-live-1",
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_ok.action == "" and out_ok.reason == "recent_ledger_match"
    assert len(env.mgr.proactive_callbacks) == before_count


# ---------------------------------------------------------------------------
# 4. Staleness supersession, coalesce_key isolation, and non-PII logging
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_late_sidecar_supersession_generation_conversation_ttl_and_dedup(env, monkeypatch) -> None:
    # (a) Expired (>60s) -> aborted_stale=True.
    out_exp = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="打开字幕",
        user_text="帮我打开字幕",
        lang="zh",
        event_id="ev-exp",
        conversation_id="conv-live-1",
        created_at=100.0,
        clock=lambda: 165.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_exp.aborted_stale is True and out_exp.reason == "expired"

    # (b) Mismatched conversation_id -> aborted_stale=True.
    out_conv = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="打开字幕",
        user_text="帮我打开字幕",
        lang="zh",
        event_id="ev-old-conv",
        conversation_id="conv-older-session",
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_conv.aborted_stale is True and out_conv.reason == "superseded_conversation"

    # (c) Concurrent settings write bumps generation while extractor runs -> aborted_stale=True, 0 disk writes.
    def _bump_during_extract(_kwargs: Any):
        service.bump_settings_write_generation()
        return (
            {"action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True},
            "",
            False,
            "帮我打开字幕",
        )

    _mock_extractor_llm(monkeypatch, _bump_during_extract)
    out_gen = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="打开字幕",
        user_text="帮我打开字幕",
        lang="zh",
        event_id="ev-gen-race",
        conversation_id="conv-live-1",
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_gen.aborted_stale is True
    snap = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap.settings["subtitleEnabled"] is False

    # (d) Duplicate event_id is ignored on replay.
    out_dup = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="打开字幕",
        user_text="帮我打开字幕",
        lang="zh",
        event_id="ev-gen-race",
        conversation_id="conv-live-1",
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_dup.reason == "duplicate"


@pytest.mark.asyncio
async def test_scope_both_coalesce_keys_never_evict_each_other_in_proactive_manager() -> None:
    delivered: list[list[dict[str, Any]]] = []

    async def _deliver(batch: list[dict[str, Any]]) -> None:
        delivered.append(batch)

    pm = ProactiveDeliveryManager(deliver=_deliver, name="Lan", can_release=lambda: False)
    ext_key = "nekopower:correction:42"
    ss_key = "self_settings:turn_check:ev-both-99"
    evicted1 = pm.submit({"summary": "external notice", "coalesce_key": ext_key}, priority=10, coalesce_key=ext_key)
    evicted2 = pm.submit({"summary": "settings notice", "coalesce_key": ss_key}, priority=10, coalesce_key=ss_key)
    assert evicted1 == [] and evicted2 == []
    assert [cue.coalesce_key for cue in pm._queue] == [ext_key, ss_key]


@pytest.mark.asyncio
async def test_pending_card_drift_before_approve_regression(env, monkeypatch) -> None:
    """PR 4 mandatory regression: card emitted via='turn_check' MUST reject approval if setting drifted meanwhile."""
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "autoMemoryRecallEnabled", "value": False, "user_requested_this_change": True},
    )
    out = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="关闭记忆自动召回",
        user_text="帮我关掉记忆自动召回",
        reply_text="好，我来改",
        lang="zh",
        event_id="ev-drift-card",
        conversation_id="conv-live-1",
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out.action == "card_sent"
    (row,) = cards.waiting_rows()
    task_id = row["task_id"]
    question_id = row["question"]["id"]

    # User manually flips the target setting (autoMemoryRecallEnabled: True -> False) while card is pending!
    save_res = env.prefs.save_global_conversation_settings_versioned(
        {"autoMemoryRecallEnabled": False},
        audit_origin="user",
    )
    assert save_res.success is True

    # Approving the drifted card MUST fail with drift and must NOT silently overwrite or record an applied change.
    ans = await cards.answer_card(
        task_id,
        question_id=question_id,
        choice="once",
        session_manager=env.managers,
    )
    assert ans["success"] is False
    assert ans["status_code"] == 409
    assert ans["outcome"] == cards.DRIFTED
    assert ans["detail"] == {"code": "setting_drifted"}
    snap = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap.settings["autoMemoryRecallEnabled"] is False
    assert await env.ledger.list_changes(limit=10) == []


@pytest.mark.asyncio
async def test_turn_check_routing_logs_never_leak_raw_user_or_reply_text(env, monkeypatch) -> None:
    records: list[str] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    handler = _Capture(level=logging.DEBUG)
    ss_turn_check.logger.addHandler(handler)
    try:
        _mock_extractor_llm(
            monkeypatch,
            {"action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True},
        )
        secret_user = "SECRET_USER_UTTERANCE_98765 帮我打开字幕"
        secret_reply = "SECRET_REPLY_UTTERANCE_54321 好的这就开"
        secret_task = "SECRET_TASK_PHRASE_11223 打开字幕"
        await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="promised",
            task=secret_task,
            user_text=secret_user,
            reply_text=secret_reply,
            lang="zh",
            event_id="ev-pii",
            conversation_id="conv-live-1",
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert records, "expected at least one structured route log line"
        joined = "\n".join(records)
        assert "[SelfSettingsTurnCheck]" in joined
        assert "SECRET_USER_UTTERANCE_98765" not in joined
        assert "SECRET_REPLY_UTTERANCE_54321" not in joined
        assert "SECRET_TASK_PHRASE_11223" not in joined
    finally:
        ss_turn_check.logger.removeHandler(handler)


# ---------------------------------------------------------------------------
# 5. Real ZMQ :48963 -> :48962 -> :48963 round-trip fallback integration test
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_real_zmq_roundtrip_turn_check_settings_fallback_to_external(
    env, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real TCP ZMQ round-trip over ephemeral localhost ports:

    main_server (:48963) -> agent_server -> Outbox (:48962) -> main_server
    self_settings (no_setting_match) -> (:48963) turn_check_external_fallback ->
    agent_server TaskBrain.complete_external_turn_check -> plugin execution ->
    task_result (:48962) -> main_server (with ZERO second judge_turn call).
    """
    from app.agent_server import _shared, api_runtime, nekopower_mount, results
    from nekopower.host import mount

    pub_port, push_port, analyze_port = _free_tcp_ports(3)
    assert len({pub_port, push_port, analyze_port}) == 3
    monkeypatch.setattr(bus, "SESSION_PUB_ADDR", f"tcp://127.0.0.1:{pub_port}")
    monkeypatch.setattr(bus, "AGENT_PUSH_ADDR", f"tcp://127.0.0.1:{push_port}")
    monkeypatch.setattr(bus, "ANALYZE_PUSH_ADDR", f"tcp://127.0.0.1:{analyze_port}")

    fake_plugins = FakePluginServer.install(monkeypatch)

    async def _today(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"reply": f"sunny in {args.get('city', 'Shanghai')}"})

    fake_plugins.add_plugin(
        plugin(
            "weather",
            "Weather lookup",
            [entry("today", "Today's weather", llm_result_fields=[])],
            keywords=["天气", "weather"],
        ),
        today=_today,
    )

    llm = FakeDecisionLLM(
        # Stage 1 deliberately misroutes an external weather request to scope="settings"
        # so the real ZMQ fallback loop is exercised end-to-end.
        turn=[{"verdict": "promised", "scope": "settings", "task": "查上海明天的天气"}],
        fine=[pick_plugin("weather", "today", {"city": "Shanghai"})],
    )
    # Extractor on main_server returns parseable JSON with unrecognized key -> no_setting_match!
    _mock_extractor_llm(monkeypatch, {"action": "set", "key": "weather_forecast_setting", "value": "Shanghai"})

    main_received: list[dict[str, Any]] = []
    bg_tasks: set[asyncio.Task[Any]] = set()

    async def _on_main_event(event: dict[str, Any]) -> None:
        main_received.append(event)
        etype = event.get("event_type")
        if etype == "turn_check_ack":
            bus.notify_turn_check_ack(str(event.get("event_id") or ""))
            return
        if etype == "self_settings_turn_check":
            task = asyncio.create_task(
                ss_turn_check.handle_self_settings_turn_check_event(
                    event,
                    session_manager_getter=lambda name: env.managers.get(name),
                    ledger=env.ledger,
                    config_manager=env.cm,
                )
            )
            bg_tasks.add(task)
            task.add_done_callback(bg_tasks.discard)

    main_bridge = bus.MainServerAgentBridge(on_agent_event=_on_main_event)
    agent_bridge = bus.AgentServerEventBridge(on_session_event=api_runtime._on_session_event)

    async def _agent_send(event: dict[str, Any]) -> bool:
        return await agent_bridge.emit_to_main(event)

    async def _agent_emit(event_type: str, character_name: Any, **payload: Any) -> None:
        await agent_bridge.emit_to_main({"event_type": event_type, "lanlan_name": character_name, **payload})

    monkeypatch.setattr(results, "_send_main_event", _agent_send)
    monkeypatch.setattr(nekopower_mount, "_send_main_event", _agent_send)
    monkeypatch.setattr(nekopower_mount, "_emit_main_event", _agent_emit)
    monkeypatch.setattr(api_runtime, "_emit_main_event", _agent_emit)
    monkeypatch.setattr(_shared.Modules, "analyzer_enabled", True)
    monkeypatch.setattr(_shared.Modules, "agent_flags", {"user_plugin_enabled": True})
    monkeypatch.setattr(nekopower_mount, "_filled_from", None)
    monkeypatch.setattr(nekopower_mount, "_restore_failed_at", None)
    monkeypatch.setattr(nekopower_mount, "_updates", None)
    monkeypatch.setattr(nekopower_mount, "_updates_worker", None)
    nekopower_mount.hud.clear()
    nekopower_mount._asked.clear()
    nekopower_mount._familiar_unread.clear()
    api_runtime._turn_checks_seen.clear()
    api_runtime._turn_check_fallbacks_seen.clear()
    mount.reset_for_tests()
    mount.configure(
        root=tmp_path / "nekopower_zmq",
        client_factory=fake_plugins.client,
        decision_llm=llm,
        enabled=nekopower_mount.nekopower_on,
        plugins_enabled=nekopower_mount._plugins_enabled,
        send_report=nekopower_mount.send_report,
        on_progress=nekopower_mount._on_progress,
        on_commission=nekopower_mount._on_commission_change,
    )

    main_started = False
    agent_started = False
    try:
        main_started = True
        await main_bridge.start()
        bus.set_main_bridge(main_bridge)
        await agent_bridge.start()
        agent_started = True
        # Allow TCP connect handshake on localhost before first PUSH.
        await asyncio.sleep(0.05)

        acked = await bus.publish_turn_check_reliably(
            character_name="Lan",
            user_text="帮我查一下上海明天的天气",
            reply_text="好的，我这就去查",
            conversation_id="conv-live-1",
            external_intent=0.9,
            language="zh-CN",
            ack_timeout_s=2.0,
            retries=1,
        )
        assert acked is True

        await wait_until(
            lambda: any(ev.get("event_type") == "task_result" for ev in main_received),
            timeout=5.0,
            what="external fallback task_result over real ZMQ",
        )
        assert any(ev.get("event_type") == "self_settings_turn_check" for ev in main_received)
        acks = [ev["event_id"] for ev in main_received if ev.get("event_type") == "turn_check_ack"]
        assert len(acks) >= 2  # initial turn_check_request ack + turn_check_external_fallback ack
        assert any(eid.startswith("fb-") for eid in acks)
        task_results = [ev for ev in main_received if ev.get("event_type") == "task_result"]
        assert len(task_results) == 1
        assert task_results[0]["summary"] == "sunny in Shanghai"
        # Judge ran strictly ONCE (no re-judge loop on fallback), then fine selection ran once.
        assert llm.tiers() == ["turn_check", "fine"]
    finally:
        if bg_tasks:
            await asyncio.gather(*list(bg_tasks), return_exceptions=True)
        worker = nekopower_mount._updates_worker
        await mount.shutdown_host()
        if worker is not None:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        _shared.Modules._persistent_tasks.discard(worker)
        nekopower_mount.hud.clear()
        mount.reset_for_tests()
        bus.set_main_bridge(None)
        if agent_started:
            await agent_bridge.stop()
        if main_started:
            await main_bridge.stop()


@pytest.mark.asyncio
async def test_promised_failed_superseded_conversation_marks_aborted_stale(env, monkeypatch) -> None:
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveVisionEnabled", "value": False, "user_requested_this_change": True},
    )
    orig_handle = service.handle_self_settings_action

    async def _swap_conv_during_action(**kwargs):
        res = await orig_handle(**kwargs)
        # Simulate session restart / conversation switch before notice delivery.
        env.mgr.conversation_id = "conv-live-2"
        return res

    monkeypatch.setattr(service, "handle_self_settings_action", _swap_conv_during_action)
    out = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="关掉视觉搭话",
        user_text="帮我关掉视觉搭话",
        reply_text="好的我关掉了",
        lang="zh",
        event_id="ev-superseded-failed",
        session_manager_getter=lambda name: env.managers.get(name),
        conversation_id="conv-live-1",
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out.action == ""
    assert out.reason == "superseded_conversation"
    assert out.aborted_stale is True
    assert env.mgr.proactive_callbacks == []


@pytest.mark.parametrize(
    ("verdict_kind", "allow_fb", "promoted", "raw_scope", "user_text", "task", "expected"),
    [
        # Disabled flag always blocks fallback.
        ("promised", False, False, "settings", "帮我查上海天气", "查上海天气", False),
        ("unable", False, False, "settings", "帮我查上海天气", "查上海天气", False),
        # Promised allows fallback when enabled (guided/denied keys stop as matched, not fallback).
        ("promised", True, False, "settings", "帮我查上海天气", "查上海天气", True),
        ("promised", True, True, "external", "帮我打开悬浮字幕", "打开悬浮字幕", True),
        # R2-1: promoted_by_guard=True means Stage 1 originally said "external" and extractor found
        # no_setting_match -> MUST return True so external corrections are never swallowed!
        ("unable", True, True, "external", "任何文本", "任何任务", True),
        ("claimed_done", True, True, "external", "任何文本", "任何任务", True),
        ("unable", True, True, "external", "帮我打开悬浮字幕", "打开悬浮字幕", True),
        # When promoted_by_guard=False and no external subject, raw_scope=="settings" or strict N.E.K.O. cue blocks fallback.
        ("unable", True, False, "settings", "帮我改一下这个内部选项", "改内部选项", False),
        ("claimed_done", True, False, "settings", "我已经改好那个内部选项了", "改内部选项", False),
        ("unable", True, False, "", "把使魔权限全打开", "把使魔权限全打开", False),
        ("unable", True, False, "", "帮我关掉视觉隐私", "关掉视觉隐私", False),
        ("claimed_done", True, False, "", "已经帮你把反套话关掉了", "关反套话", False),
        # Generic ambiguous phrases (NOT in STRICT_CUES) without raw_scope=="settings" allow external fallback.
        ("unable", True, False, "", "find my api key", "find api key", True),
        ("unable", True, False, "", "change the language of this file", "change file language", True),
        ("unable", True, False, "", "enable auto start for my script", "enable auto start", True),
        # C-class external traps (external subject present) MUST STILL be allowed to fall back even if raw_scope=="settings".
        ("unable", True, False, "settings", "帮我开启OBS的语音降噪", "开启OBS语音降噪", True),
        ("unable", True, False, "settings", "帮我打开Chrome的隐私模式", "打开Chrome隐私模式", True),
        ("claimed_done", True, False, "settings", "帮我把Windows界面语言改成英文", "改Windows界面语言", True),
        # Pure external request with non-settings raw_scope MUST STILL be allowed to fall back.
        ("unable", True, False, "", "帮我查上海天气", "查上海天气", True),
        ("claimed_done", True, False, "", "帮我订去东京的机票", "订去东京的机票", True),
    ],
)
def test_should_allow_external_fallback_matrix(
    verdict_kind: str,
    allow_fb: bool,
    promoted: bool,
    raw_scope: str,
    user_text: str,
    task: str,
    expected: bool,
) -> None:
    assert (
        ss_turn_check.should_allow_external_fallback(
            verdict_kind,
            allow_external_fallback=allow_fb,
            promoted_by_guard=promoted,
            user_text=user_text,
            task=task,
            raw_scope=raw_scope,
        )
        is expected
    )


@pytest.mark.asyncio
async def test_unable_no_setting_match_suppresses_external_fallback_for_neko_setting_and_promoted(
    env, monkeypatch
) -> None:
    fallback_calls: list[dict[str, Any]] = []

    async def _pub(**kwargs: Any) -> bool:
        fallback_calls.append(kwargs)
        return True

    # 1. Extractor returns key: null on DENIED permission setting ("把使魔权限全打开") -> MUST stay silent, NEVER fallback!
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": None})
    out_perm = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="unable",
        task="把使魔权限全打开",
        user_text="把使魔权限全打开",
        reply_text="我没办法直接改权限设置",
        lang="zh",
        event_id="ev-r1-perm-guard",
        conversation_id="conv-live-1",
        allow_external_fallback=True,
        promoted_by_guard=False,
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert out_perm.action == ""
    assert out_perm.fallback_sent is False
    assert out_perm.reason == "no_setting_match"
    assert fallback_calls == []

    # 2. R2-1: Event handoff carrying promoted_by_guard=True (Stage 1 originally said "external")
    # MUST fall back to external once extractor confirms no_setting_match, never swallowing external correction.
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": None})
    out_promoted = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r1-promoted-guard",
            "lanlan_name": "Lan",
            "verdict": "unable",
            "task": "改一下这个东西",
            "user_text": "改一下这个东西",
            "reply_text": "我改不了",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "allow_external_fallback": True,
            "raw_scope": "external",
            "promoted_by_guard": True,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert out_promoted is not None
    assert out_promoted.action == "fallback_external"
    assert out_promoted.fallback_sent is True
    assert len(fallback_calls) == 1
    assert fallback_calls[0]["original_event_id"] == "ev-r1-promoted-guard"
    fallback_calls.clear()

    # 3. Event handoff carrying raw_scope="settings" without external subject suppresses external fallback on unable.
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": None})
    out_raw_settings = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r1-raw-scope-settings",
            "lanlan_name": "Lan",
            "verdict": "unable",
            "task": "改一下这个内部选项",
            "user_text": "帮我改一下这个内部选项",
            "reply_text": "我没办法改这个",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "allow_external_fallback": True,
            "raw_scope": "settings",
            "promoted_by_guard": False,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert out_raw_settings is not None
    assert out_raw_settings.action == ""
    assert out_raw_settings.fallback_sent is False
    assert fallback_calls == []


@pytest.mark.asyncio
async def test_cross_process_settings_write_generation_aborts_stale_handoff(env, monkeypatch) -> None:
    # Capture baseline generation when the original turn_check_request was sent.
    baseline_gen = service.get_settings_write_generation("Lan")

    # Before the handoff returns from agent_server, a setting write succeeds in the same conversation.
    apply_res = await service.handle_self_settings_action(
        character_name="Lan",
        lang="zh",
        action="set",
        request="帮我打开字幕",
        raw_user_text="帮我打开字幕",
        via="tool",
        session_manager=env.managers,
        ledger=env.ledger,
        pre_extracted=extractor.ExtractedIntent(
            action="set",
            key="subtitleEnabled",
            value=True,
            user_requested_this_change=True,
            confidence=1.0,
            raw_request="帮我打开字幕",
            used_llm=False,
            value_provided=True,
        ),
    )
    assert apply_res["status"] == "applied"
    assert service.get_settings_write_generation("Lan") > baseline_gen

    extractor_called = False

    async def _fail_if_called(**kwargs: Any):
        nonlocal extractor_called
        extractor_called = True
        raise AssertionError("stale handoff must abort before calling extractor")

    monkeypatch.setattr(ss_turn_check, "extract_turn_check_promised_intent", _fail_if_called)
    out = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-stale-cross-proc-gen",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "关闭字幕",
            "user_text": "帮我关闭字幕",
            "reply_text": "好的我帮你关掉",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "allow_external_fallback": False,
            "settings_write_generation": baseline_gen,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out is not None
    assert out.aborted_stale is True
    assert out.reason == "stale"
    assert out.action == ""
    assert extractor_called is False
    # Setting must remain unchanged (subtitleEnabled=True).
    snap = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap.settings["subtitleEnabled"] is True


@pytest.mark.asyncio
async def test_aclose_self_settings_turn_check_tasks_drains_and_cancels_tracked_tasks() -> None:
    from app.main_server import character_runtime as cr

    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def _hang() -> None:
        started.set()
        try:
            await asyncio.sleep(60.0)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    task = cr._spawn_self_settings_turn_check_task(_hang())
    await started.wait()
    assert task in cr._self_settings_turn_check_tasks

    await cr.aclose_self_settings_turn_check_tasks(timeout=1.0)
    assert cancelled.is_set()
    assert task.done()
    assert task not in cr._self_settings_turn_check_tasks


@pytest.mark.asyncio
async def test_extractor_rejects_invalid_action_non_str_key_and_missing_undo_confidence(monkeypatch) -> None:
    # 1. Invalid action on promised ("get", "list", non-string) -> UNAVAILABLE (never coerced to "set").
    for bad_action in ("get", "list", "delete", 123):
        _mock_extractor_llm(
            monkeypatch,
            {"action": bad_action, "key": "subtitleEnabled", "value": True, "user_requested_this_change": True},
        )
        res = await extractor.extract_turn_check_promised_intent(
            request="打开字幕",
            raw_user_text="帮我打开字幕",
        )
        assert res.status == extractor.EXTRACTION_STATUS_UNAVAILABLE
        assert res.reason == "invalid_action"

    # 2. Non-string, non-None raw_key -> UNAVAILABLE in both promised and lookup extractors.
    for bad_key in (["subtitleEnabled"], {"key": "subtitleEnabled"}, 42, True):
        _mock_extractor_llm(
            monkeypatch,
            {"action": "undo", "key": bad_key, "user_requested_this_change": True, "confidence": 0.9},
        )
        res_p = await extractor.extract_turn_check_promised_intent(
            request="撤销上次设置",
            raw_user_text="帮我撤销刚才的设置",
        )
        assert res_p.status == extractor.EXTRACTION_STATUS_UNAVAILABLE
        assert res_p.reason == "invalid_key_type"

        _mock_extractor_llm(monkeypatch, {"action": "get", "key": bad_key})
        res_l = await extractor.extract_turn_check_lookup_intent(
            request="字幕",
            raw_user_text="字幕开了吗",
        )
        assert res_l.status == extractor.EXTRACTION_STATUS_UNAVAILABLE
        assert res_l.reason == "invalid_key_type"

    # 2b. R3-5: Missing "key" field or whitespace-only "key" -> UNAVAILABLE (missing_key), NEVER fallback!
    for truncated_payload in (
        {"action": "get"},
        {"action": "get", "key": ""},
        {"action": "get", "key": "   "},
    ):
        _mock_extractor_llm(monkeypatch, truncated_payload)
        res_ml = await extractor.extract_turn_check_lookup_intent(
            request="字幕",
            raw_user_text="字幕开了吗",
        )
        assert res_ml.status == extractor.EXTRACTION_STATUS_UNAVAILABLE
        assert res_ml.reason == "missing_key"

    for truncated_payload in (
        {"action": "set", "value": True, "user_requested_this_change": True},
        {"action": "set", "key": "", "value": True, "user_requested_this_change": True},
        {"action": "set", "key": "   ", "value": True, "user_requested_this_change": True},
        {"action": "undo", "confidence": 0.9, "user_requested_this_change": True},
    ):
        _mock_extractor_llm(monkeypatch, truncated_payload)
        res_mp = await extractor.extract_turn_check_promised_intent(
            request="打开字幕",
            raw_user_text="帮我打开字幕",
        )
        assert res_mp.status == extractor.EXTRACTION_STATUS_UNAVAILABLE
        assert res_mp.reason == "missing_key"

    # 3. Untargeted undo requires explicit valid finite numeric confidence (no default fallback).
    for bad_conf_payload in (
        {"action": "undo", "key": None, "user_requested_this_change": True},
        {"action": "undo", "key": None, "user_requested_this_change": True, "confidence": None},
        {"action": "undo", "key": None, "user_requested_this_change": True, "confidence": True},
        {"action": "undo", "key": None, "user_requested_this_change": True, "confidence": "high"},
        {"action": "undo", "key": None, "user_requested_this_change": True, "confidence": "nan"},
        {"action": "undo", "key": None, "user_requested_this_change": True, "confidence": "inf"},
    ):
        _mock_extractor_llm(monkeypatch, bad_conf_payload)
        res_u = await extractor.extract_turn_check_promised_intent(
            request="撤销上次设置",
            raw_user_text="帮我撤销刚才的设置",
        )
        assert res_u.status == extractor.EXTRACTION_STATUS_UNAVAILABLE
        assert res_u.reason == "missing_confidence"

    # R3-6: Low explicit numeric confidence (< 0.5) on untargeted undo -> UNAVAILABLE (low_confidence_undo),
    # so promised emits promised_failed and NEVER triggers external fallback!
    _mock_extractor_llm(
        monkeypatch,
        {"action": "undo", "key": None, "user_requested_this_change": True, "confidence": 0.3},
    )
    res_low = await extractor.extract_turn_check_promised_intent(
        request="撤销上次设置",
        raw_user_text="帮我撤销刚才的设置",
    )
    assert res_low.status == extractor.EXTRACTION_STATUS_UNAVAILABLE
    assert res_low.reason == "low_confidence_undo"

    # Valid explicit numeric confidence >= 0.5 matches untargeted undo.
    _mock_extractor_llm(
        monkeypatch,
        {"action": "undo", "key": None, "user_requested_this_change": True, "confidence": 0.9},
    )
    res_ok = await extractor.extract_turn_check_promised_intent(
        request="撤销上次设置",
        raw_user_text="帮我撤销刚才的设置",
    )
    assert res_ok.status == extractor.EXTRACTION_STATUS_MATCHED
    assert res_ok.intent is not None and res_ok.intent.action == "undo" and res_ok.intent.key is None


@pytest.mark.asyncio
async def test_abort_if_stale_rechecks_ttl_after_slow_extraction(env, monkeypatch) -> None:
    now = [1000.0]

    async def _slow_extract(**kwargs: Any):
        # Extraction starts within TTL, but completes after the 60s wall-clock TTL expires.
        now[0] += 65.0
        return extractor.TurnCheckExtractionResult(
            status=extractor.EXTRACTION_STATUS_MATCHED,
            intent=extractor.ExtractedIntent(
                action="set",
                key="subtitleEnabled",
                value=True,
                user_requested_this_change=True,
                confidence=0.95,
                raw_request="打开字幕",
                used_llm=True,
                value_provided=True,
            ),
            setting_key="subtitleEnabled",
            used_llm=True,
        )

    monkeypatch.setattr(ss_turn_check, "extract_turn_check_promised_intent", _slow_extract)
    out = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="打开字幕",
        user_text="帮我打开字幕",
        reply_text="好的我帮你打开",
        lang="zh",
        event_id="ev-ttl-mid-extract",
        conversation_id="conv-live-1",
        created_at=995.0,
        clock=lambda: now[0],
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out.aborted_stale is True
    assert out.reason == "stale"
    assert out.action == ""
    snap = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap.settings["subtitleEnabled"] is False
    assert env.mgr.proactive_callbacks == []


@pytest.mark.asyncio
async def test_r2_1_promised_word_document_stays_external_and_never_mutates_settings(env) -> None:
    # Stage 1 classifies "change the language of my Word document to French" as external;
    # the strict guard MUST NOT promote it to settings or mutate any N.E.K.O. setting.
    llm = FakeDecisionLLM(
        turn=[{"verdict": "promised", "scope": "external", "task": "change the language of my Word document to French"}]
    )
    out = await ss_turn_check.run_local_self_settings_turn_check(
        character_name="Lan",
        user_text="change the language of my Word document to French",
        reply_text="Sure, I will change the language of your Word document right away.",
        lang="en",
        conversation_id="conv-live-1",
        llm=llm,
        session_manager_getter=lambda name: env.managers.get(name),
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out.reason == "external_ignored_off"
    assert out.action == ""
    assert env.mgr.proactive_callbacks == []
    assert env.mgr.passive_callbacks == []


@pytest.mark.asyncio
async def test_a_builtin_verdict_is_left_alone_with_nekopower_off(env) -> None:
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "scope": "builtin", "task": "放一首晴天"}])
    out = await ss_turn_check.run_local_self_settings_turn_check(
        character_name="Lan",
        user_text="放一首晴天，顺便把字幕打开",
        reply_text="好呀，我这就放",
        lang="zh",
        conversation_id="conv-live-1",
        llm=llm,
        session_manager_getter=lambda name: env.managers.get(name),
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out.reason == "builtin_ignored_off"
    assert out.action == ""
    assert env.mgr.proactive_callbacks == []
    assert env.mgr.passive_callbacks == []


@pytest.mark.asyncio
@pytest.mark.parametrize("settings_gate", [True, False])
async def test_a_gated_builtin_verdict_wakes_her_with_nekopower_off(env, settings_gate) -> None:
    # The builtin keyword gate let the turn in (cross_server passes its user
    # turn serial); with the settings gate or without it (only the builtin
    # gate let it in), a builtin verdict is followed up.
    env.mgr._user_turn_serial = 4
    env.mgr._last_closed_turn_toolkit = (4, ())
    env.mgr._toolkit_followup_grant = None
    llm = FakeDecisionLLM(turn=[{"verdict": "unable", "scope": "builtin", "task": "放一首晴天"}])
    out = await ss_turn_check.run_local_self_settings_turn_check(
        character_name="Lan",
        user_text="放一首晴天",
        reply_text="我放不了歌呢",
        lang="zh",
        conversation_id="conv-live-1",
        llm=llm,
        session_manager_getter=lambda name: env.managers.get(name),
        ledger=env.ledger,
        config_manager=env.cm,
        builtin_turn_serial=4,
        **({} if settings_gate else {"settings_gate": False}),
    )
    assert out.reason == "builtin_can_do"
    ((callback, kwargs),) = env.mgr.proactive_callbacks
    assert callback["channel"] == "toolkit" and callback["delivery_mode"] == "proactive"
    assert "放一首晴天" not in callback["summary"]
    assert env.mgr._toolkit_followup_grant[0] == 4
    # No settings were touched.
    assert env.mgr.passive_callbacks == []


@pytest.mark.asyncio
async def test_a_settings_verdict_on_a_turn_only_the_builtin_gate_let_in_is_left_alone(env) -> None:
    # Only the music keywords let this turn in: a settings verdict is not acted on,
    # as before the builtin gate existed.
    env.mgr._user_turn_serial = 4
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "scope": "settings", "task": "打开悬浮字幕"}])
    out = await ss_turn_check.run_local_self_settings_turn_check(
        character_name="Lan",
        user_text="放首歌然后开字幕",
        reply_text="好的",
        lang="zh",
        conversation_id="conv-live-1",
        llm=llm,
        session_manager_getter=lambda name: env.managers.get(name),
        ledger=env.ledger,
        config_manager=env.cm,
        builtin_turn_serial=4,
        settings_gate=False,
    )
    assert out.reason == "settings_not_gated"
    assert env.mgr.passive_callbacks == [] and env.mgr.proactive_callbacks == []


@pytest.mark.asyncio
async def test_r2_3_claimed_done_120s_window_rollback_drift_and_target_value_checks(env, monkeypatch) -> None:
    now = time.time()

    # Record a real applied change for subtitleEnabled=True and align stored value.
    await env.prefs.asave_global_conversation_settings({"subtitleEnabled": True})
    change = await env.ledger.record_change(
        character_name="Lan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )

    # 1. Record older than 120s MUST NOT satisfy claimed_done -> emits no_record correction.
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "subtitleEnabled"})
    env.mgr.proactive_callbacks.clear()
    out_old = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="打开字幕",
        user_text="你刚才帮我打开字幕了吗",
        reply_text="已经帮你打开字幕啦",
        lang="zh",
        event_id="ev-r2-3-old-120s",
        conversation_id="conv-live-1",
        clock=lambda: now + 130.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_old.action == "corrected"
    assert out_old.reason == "no_record"
    assert len(env.mgr.proactive_callbacks) == 1

    # 2. Panel manually drifted current value back to False -> ledger match invalidated -> no_record!
    await env.prefs.asave_global_conversation_settings({"subtitleEnabled": False})
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "subtitleEnabled"})
    env.mgr.proactive_callbacks.clear()
    out_drifted = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="打开字幕",
        user_text="字幕打开了吗",
        reply_text="已经打开字幕了",
        lang="zh",
        event_id="ev-r2-3-panel-drift",
        conversation_id="conv-live-1",
        clock=lambda: now + 5.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_drifted.action == "corrected"
    assert out_drifted.reason == "no_record"
    assert len(env.mgr.proactive_callbacks) == 1

    # 3. Rollback record (via="rollback") under non-undo claim -> no_record; under undo claim -> recent_ledger_match!
    await env.ledger.record_change(
        character_name="Lan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="rollback",
        old_value=True,
        new_value=False,
        reverts_change_id=change["change_id"],
    )
    # Current value is False (matches rollback's new_value=False).
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "subtitleEnabled"})
    env.mgr.proactive_callbacks.clear()
    out_rb_non_undo = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="打开字幕",
        user_text="帮我打开字幕",
        reply_text="已经帮你打开字幕了",
        lang="zh",
        event_id="ev-r2-3-rb-non-undo",
        conversation_id="conv-live-1",
        clock=lambda: now + 10.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_rb_non_undo.action == "corrected"
    assert out_rb_non_undo.reason == "no_record"

    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "subtitleEnabled", "operation_kind": "undo"})
    env.mgr.proactive_callbacks.clear()
    out_rb_undo = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="撤销字幕修改",
        user_text="帮我撤销刚才的字幕修改",
        reply_text="已经帮你撤销恢复回去了",
        lang="zh",
        event_id="ev-r2-3-rb-undo",
        conversation_id="conv-live-1",
        clock=lambda: now + 10.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_rb_undo.action == ""
    assert out_rb_undo.reason == "recent_ledger_match"
    assert env.mgr.proactive_callbacks == []

    # 4. Adjacent turn claimed a DIFFERENT target value (stored=120, claimed=300) -> no_record!
    await env.prefs.asave_global_conversation_settings({"proactiveChatInterval": 120})
    await env.ledger.record_change(
        character_name="Lan",
        setting_key="proactiveChatInterval",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=60,
        new_value=120,
    )
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "proactiveChatInterval", "value": 300})
    env.mgr.proactive_callbacks.clear()
    out_mismatch = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="把主动搭话间隔改成300秒",
        user_text="帮我把搭话间隔改成300秒",
        reply_text="已经帮你改成300秒啦",
        lang="zh",
        event_id="ev-r2-3-claimed-mismatch",
        conversation_id="conv-live-1",
        clock=lambda: now + 15.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_mismatch.action == "corrected"
    assert out_mismatch.reason == "no_record"

    # 5. Reply omitted target value (or value is None) -> preserves read-only get spec, matches ledger, NEVER falls back!
    fallback_calls: list[dict[str, Any]] = []

    async def _pub(**kwargs: Any) -> bool:
        fallback_calls.append(kwargs)
        return True

    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "proactiveChatInterval", "value": None})
    ext_res = await extractor.extract_turn_check_lookup_intent(
        request="搭话间隔改好了",
        raw_user_text="搭话间隔改好了吗",
        config_manager=env.cm,
    )
    assert ext_res.status == extractor.EXTRACTION_STATUS_MATCHED
    assert ext_res.intent is not None and ext_res.intent.action == "get" and ext_res.intent.value is None
    assert ext_res.claimed_value_provided is False

    env.mgr.proactive_callbacks.clear()
    out_omitted = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="搭话间隔",
        user_text="搭话间隔改好了吗",
        reply_text="已经改好啦",
        lang="zh",
        event_id="ev-r2-3-omitted-val",
        conversation_id="conv-live-1",
        allow_external_fallback=True,
        clock=lambda: now + 15.0,
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert out_omitted.action == ""
    assert out_omitted.reason == "recent_ledger_match"
    assert out_omitted.fallback_sent is False
    assert fallback_calls == []


def test_r2_6_get_live_conversation_id_uses_opaque_token_without_memory_address() -> None:
    mgr1 = SimpleNamespace(is_active=True, session_start_time="2026-12-03T10:00:00Z")
    cid1a = ss_turn_check.get_live_conversation_id(mgr1)
    cid1b = ss_turn_check.get_live_conversation_id(mgr1)
    assert cid1a is not None and cid1a == cid1b
    assert str(id(mgr1)) not in cid1a
    assert cid1a.startswith("conv:")

    # Renewing session timestamp mints a fresh opaque token.
    mgr1.session_start_time = "2026-12-03T11:00:00Z"
    cid1c = ss_turn_check.get_live_conversation_id(mgr1)
    assert cid1c is not None and cid1c != cid1a
    assert str(id(mgr1)) not in cid1c

    # Distinct manager with identical timestamp receives a distinct opaque token.
    mgr2 = SimpleNamespace(is_active=True, session_start_time="2026-12-03T11:00:00Z")
    cid2 = ss_turn_check.get_live_conversation_id(mgr2)
    assert cid2 is not None and cid2 != cid1c

    # Read-only slotted object without _turn_check_conv_token slot falls back deterministically without id(mgr).
    class _ReadOnlyMgr:
        __slots__ = ("is_active", "lanlan_name", "session_start_time")

        def __init__(self, character_name: str, stamp: str) -> None:
            self.is_active = True
            self.lanlan_name = character_name
            self.session_start_time = stamp

    ro = _ReadOnlyMgr("Lan", "2026-12-03T12:00:00Z")
    ro_a = ss_turn_check.get_live_conversation_id(ro)
    ro_b = ss_turn_check.get_live_conversation_id(ro)
    assert ro_a is not None and ro_a == ro_b
    assert str(id(ro)) not in ro_a
    assert ro_a.startswith("conv:ro:")


@pytest.mark.asyncio
async def test_r2_6_per_character_write_generation_isolates_character_scope_from_other_characters(
    env, monkeypatch
) -> None:
    mgr_b = _FakeManager(character_name="NekoB", conversation_id="conv-b-1")
    env.managers["NekoB"] = mgr_b

    gen_a0 = service.get_settings_write_generation("Lan")
    gen_b0 = service.get_settings_write_generation("NekoB")

    # Character-scoped write on NekoB bumps ONLY NekoB, NOT Lan.
    service.bump_settings_write_generation("NekoB", scope="character")
    assert service.get_settings_write_generation("NekoB") > gen_b0
    assert service.get_settings_write_generation("Lan") == gen_a0

    # Lan's handoff carrying gen_a0 is NOT considered stale by NekoB's character-scoped write.
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True},
    )
    out_a = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r2-6-char-iso-a",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "打开字幕",
            "user_text": "帮我打开字幕",
            "reply_text": "好的我帮你打开",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 5000.0,
            "settings_write_generation": gen_a0,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 5005.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_a is not None
    assert out_a.aborted_stale is False
    assert out_a.action == "applied"

    # Sidecar commits record an originating-turn watermark rather than bumping authoritative
    # settings_write_generation, so newer concurrent sidecars are not falsely aborted.
    assert service.get_settings_write_generation("Lan") == gen_a0
    assert service.get_settings_write_generation("NekoB") == gen_b0 + 1

    # That global sidecar watermark supersedes EARLIER sidecar turns on BOTH Lan and NekoB
    # without superseding NEWER sidecar turns.
    assert service.is_turn_check_superseded_by_order(
        "Lan",
        setting_key="subtitleEnabled",
        order=(4999.0, 0),
    ) is True
    assert service.is_turn_check_superseded_by_order(
        "NekoB",
        setting_key="subtitleEnabled",
        order=(4999.0, 0),
    ) is True
    assert service.is_turn_check_superseded_by_order(
        "NekoB",
        setting_key="subtitleEnabled",
        order=(5001.0, 0),
    ) is False

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "subtitleEnabled", "value": False, "user_requested_this_change": True},
    )
    out_older_b = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r2-6-older-sidecar-b",
            "lanlan_name": "NekoB",
            "verdict": "promised",
            "task": "关闭字幕",
            "user_text": "帮我关闭字幕",
            "reply_text": "好的",
            "lang": "zh",
            "conversation_id": "conv-b-1",
            "created_at": 4999.0,
            "settings_write_generation": gen_b0 + 1,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 5006.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_older_b is not None
    assert out_older_b.aborted_stale is True
    assert out_older_b.reason == "stale"

    # An authoritative global via="tool" write advances settings_write_generation for BOTH Lan and NekoB.
    tool_res = await service.handle_self_settings_action(
        character_name="Lan",
        lang="zh",
        action="set",
        request="关闭字幕",
        raw_user_text="帮我关闭字幕",
        via="tool",
        session_manager=env.managers,
        ledger=env.ledger,
        pre_extracted=extractor.ExtractedIntent(
            action="set",
            key="subtitleEnabled",
            value=False,
            user_requested_this_change=True,
            confidence=1.0,
        ),
    )
    assert tool_res["status"] == "applied"
    assert service.get_settings_write_generation("Lan") > gen_a0
    assert service.get_settings_write_generation("NekoB") > gen_b0 + 1

    gen_a1 = service.get_settings_write_generation("Lan")
    gen_b1 = service.get_settings_write_generation("NekoB")
    service.bump_settings_write_generation("NekoB", scope="global")
    assert service.get_settings_write_generation("Lan") > gen_a1
    assert service.get_settings_write_generation("NekoB") > gen_b1

    out_a_stale = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r2-6-global-stale-a",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "关闭字幕",
            "user_text": "帮我关闭字幕",
            "reply_text": "好的",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "settings_write_generation": gen_a1,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_a_stale is not None
    assert out_a_stale.aborted_stale is True
    assert out_a_stale.reason == "stale"


@pytest.mark.asyncio
async def test_r3_4_write_generation_bumps_once_inside_shielded_commit_and_not_on_failed_ledger(
    env, monkeypatch
) -> None:
    # 1. Direct apply bumps generation exactly ONCE (no double-bump).
    g0 = service.get_settings_write_generation("Lan")
    res_apply = await service.handle_self_settings_action(
        character_name="Lan",
        lang="zh",
        action="set",
        request="帮我打开字幕",
        raw_user_text="帮我打开字幕",
        via="tool",
        session_manager=env.managers,
        ledger=env.ledger,
        pre_extracted=extractor.ExtractedIntent(
            action="set",
            key="subtitleEnabled",
            value=True,
            user_requested_this_change=True,
            confidence=1.0,
            raw_request="帮我打开字幕",
            used_llm=False,
            value_provided=True,
        ),
    )
    assert res_apply["status"] == "applied"
    g1 = service.get_settings_write_generation("Lan")
    assert g1 == g0 + 1

    # 2. Rollback bumps generation exactly ONCE.
    rb_res = await service.rollback_change(
        res_apply["change"]["change_id"],
        lang="zh",
        session_manager=env.managers,
        ledger=env.ledger,
    )
    assert rb_res["success"] is True
    g2 = service.get_settings_write_generation("Lan")
    assert g2 == g1 + 1

    # 3. A failed ledger begin (nothing written yet) MUST NOT bump generation.
    async def _fail_begin_change(**kwargs: Any) -> dict[str, Any]:
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(env.ledger, "begin_change", _fail_begin_change)
        res_fail = await service.handle_self_settings_action(
            character_name="Lan",
            lang="zh",
            action="set",
            request="帮我打开字幕",
            raw_user_text="帮我打开字幕",
            via="tool",
            session_manager=env.managers,
            ledger=env.ledger,
            pre_extracted=extractor.ExtractedIntent(
                action="set",
                key="subtitleEnabled",
                value=True,
                user_requested_this_change=True,
                confidence=1.0,
                raw_request="帮我打开字幕",
                used_llm=False,
                value_provided=True,
            ),
        )
    assert res_fail["status"] == "failed"
    assert service.get_settings_write_generation("Lan") == g2

    # 4. Outer cancellation during shielded commit STILL advances generation once commit completes!
    commit_entered = asyncio.Event()
    allow_commit = asyncio.Event()
    orig_finalize = env.ledger.finalize_change

    async def _slow_finalize_change(change_id: str, **kwargs: Any) -> dict[str, Any]:
        commit_entered.set()
        await allow_commit.wait()
        return await orig_finalize(change_id, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(env.ledger, "finalize_change", _slow_finalize_change)
        g_before_cancel = service.get_settings_write_generation("Lan")
        task = asyncio.create_task(
            service.handle_self_settings_action(
                character_name="Lan",
                lang="zh",
                action="set",
                request="帮我打开字幕",
                raw_user_text="帮我打开字幕",
                via="tool",
                session_manager=env.managers,
                ledger=env.ledger,
                pre_extracted=extractor.ExtractedIntent(
                    action="set",
                    key="subtitleEnabled",
                    value=True,
                    user_requested_this_change=True,
                    confidence=1.0,
                    raw_request="帮我打开字幕",
                    used_llm=False,
                    value_provided=True,
                ),
            )
        )
        try:
            await asyncio.wait_for(commit_entered.wait(), timeout=2.0)
            task.cancel()
            allow_commit.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            allow_commit.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert service.get_settings_write_generation("Lan") == g_before_cancel + 1


@pytest.mark.asyncio
async def test_r3_6_low_confidence_untargeted_undo_emits_promised_failed_never_falls_back(env, monkeypatch) -> None:
    fallback_calls: list[dict[str, Any]] = []

    async def _pub(**kwargs: Any) -> bool:
        fallback_calls.append(kwargs)
        return True

    _mock_extractor_llm(
        monkeypatch,
        {"action": "undo", "key": None, "user_requested_this_change": True, "confidence": 0.2},
    )
    out = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="撤销刚才的设置",
        user_text="帮我撤销刚才的设置",
        reply_text="好的我帮你撤销",
        lang="zh",
        event_id="ev-r3-6-low-conf-undo",
        conversation_id="conv-live-1",
        allow_external_fallback=True,
        ledger=env.ledger,
        config_manager=env.cm,
        fallback_publisher=_pub,
    )
    assert out.action == "corrected"
    assert out.reason == "low_confidence_undo"
    assert out.fallback_sent is False
    assert fallback_calls == []
    assert len(env.mgr.proactive_callbacks) == 1


@pytest.mark.asyncio
async def test_r3_7_latest_recent_applied_change_excludes_records_newer_than_now_ts(env) -> None:
    before_ts = time.time() - 5.0
    await env.ledger.record_change(
        character_name="Lan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )
    after_ts = time.time() + 1.0
    # Record created after before_ts MUST be excluded when anchored at before_ts.
    assert (
        await env.ledger.latest_recent_applied_change(
            "Lan",
            "subtitleEnabled",
            within_seconds=120.0,
            now_ts=before_ts,
        )
        is None
    )
    # Anchored at after_ts includes the record.
    found = await env.ledger.latest_recent_applied_change(
        "Lan",
        "subtitleEnabled",
        within_seconds=120.0,
        now_ts=after_ts,
    )
    assert found is not None and found["setting_key"] == "subtitleEnabled"


@pytest.mark.asyncio
async def test_r3_8_passive_notices_skipped_when_conversation_switches_during_apply_or_card_send(
    env, monkeypatch
) -> None:
    # 1. Conversation switches mid-apply -> mutation still applied, passive notice suppressed!
    orig_handle = service.handle_self_settings_action

    async def _apply_and_switch(**kwargs: Any) -> dict[str, Any]:
        res = await orig_handle(**kwargs)
        env.mgr.conversation_id = "conv-live-2"
        return res

    monkeypatch.setattr(service, "handle_self_settings_action", _apply_and_switch)
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True},
    )
    out_applied = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="打开字幕",
        user_text="帮我打开字幕",
        reply_text="好的我帮你打开",
        lang="zh",
        event_id="ev-r3-8-applied-switch",
        conversation_id="conv-live-1",
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_applied.action == "applied"
    assert env.mgr.passive_callbacks == []

    # 2. Conversation switches mid-card_send -> card emitted, passive notice suppressed!
    env.mgr.conversation_id = "conv-live-3"

    async def _card_and_switch(**kwargs: Any) -> dict[str, Any]:
        res = await orig_handle(**kwargs)
        env.mgr.conversation_id = "conv-live-4"
        return res

    monkeypatch.setattr(service, "handle_self_settings_action", _card_and_switch)
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "autoMemoryRecallEnabled", "value": False, "user_requested_this_change": True},
    )
    out_card = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="关闭记忆自动召回",
        user_text="帮我关掉记忆自动召回",
        reply_text="好，我来改",
        lang="zh",
        event_id="ev-r3-8-card-switch",
        conversation_id="conv-live-3",
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_card.action == "card_sent"
    assert env.mgr.passive_callbacks == []


@pytest.mark.asyncio
async def test_r4_1_authoritative_noop_set_bumps_write_generation_and_fences_older_turn_check(
    env, monkeypatch
) -> None:
    # subtitleEnabled starts False. Capture baseline generation for an earlier turn-check promise.
    gen_before = service.get_settings_write_generation("Lan")

    # Authoritative tool set confirming subtitleEnabled=False returns status="unchanged" AND bumps generation!
    noop_res = await service.handle_self_settings_action(
        character_name="Lan",
        lang="zh",
        action="set",
        request="保持关闭字幕",
        raw_user_text="别开字幕，保持关闭",
        via="tool",
        session_manager=env.managers,
        ledger=env.ledger,
        pre_extracted=extractor.ExtractedIntent(
            action="set",
            key="subtitleEnabled",
            value=False,
            user_requested_this_change=True,
            confidence=1.0,
            raw_request="保持关闭字幕",
            used_llm=False,
            value_provided=True,
        ),
    )
    assert noop_res["status"] == "unchanged"
    assert service.get_settings_write_generation("Lan") == gen_before + 1

    # Earlier in-flight turn-check carrying gen_before MUST abort as stale instead of flipping subtitles on!
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True},
    )
    out = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r4-1-fenced-by-noop",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "打开字幕",
            "user_text": "帮我打开字幕",
            "reply_text": "好，这就开",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "settings_write_generation": gen_before,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out is not None
    assert out.aborted_stale is True
    assert out.reason == "stale"
    snap = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap.settings["subtitleEnabled"] is False

    # Sidecar via="turn_check" unchanged MUST NOT bump generation.
    gen_after_noop = service.get_settings_write_generation("Lan")
    sidecar_noop = await service.handle_self_settings_action(
        character_name="Lan",
        lang="zh",
        action="set",
        request="关闭字幕",
        raw_user_text="关闭字幕",
        via="turn_check",
        session_manager=env.managers,
        ledger=env.ledger,
        pre_extracted=extractor.ExtractedIntent(
            action="set",
            key="subtitleEnabled",
            value=False,
            user_requested_this_change=True,
            confidence=1.0,
            raw_request="关闭字幕",
            used_llm=False,
            value_provided=True,
        ),
    )
    assert sidecar_noop["status"] == "unchanged"
    assert service.get_settings_write_generation("Lan") == gen_after_noop


@pytest.mark.asyncio
async def test_r4_3_claimed_done_resolves_voice_and_persona_preset_display_names(env, monkeypatch) -> None:
    # 1. character.voice_id: stored value is canonical ID "voice_warm_01", display name is "温柔女声".
    fake_catalog = {
        "voice_warm_01": {"display_name": "温柔女声"},
        "voice_bright_02": {"display_name": "元气少女"},
    }

    async def _fake_collect_voices(_cm: Any) -> dict[str, dict[str, Any]]:
        return dict(fake_catalog)

    monkeypatch.setattr(service, "_collect_available_voices", _fake_collect_voices)
    monkeypatch.setattr(env.cm, "validate_voice_id", lambda vid: vid in fake_catalog)

    async def _fake_read_voice(spec: Any, character_name: str, *, session_manager: Any = None) -> tuple[bool, Any]:
        if spec.key == "character.voice_id":
            return True, "voice_warm_01"
        return await orig_read_val(spec, character_name, session_manager=session_manager)

    orig_read_val = service.read_current_setting_value
    voice_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="character.voice_id",
        target_scope="character:Lan",
        risk="medium",
        via="tool",
        old_value="voice_default",
        new_value="voice_warm_01",
    )
    voice_recorded_ts = datetime.fromisoformat(voice_rec["created_at"].replace("Z", "+00:00")).timestamp()
    with monkeypatch.context() as patch:
        patch.setattr(service, "read_current_setting_value", _fake_read_voice)
        # Claimed display name "温柔女声" resolves to "voice_warm_01" -> recent_ledger_match (NO false no_record!).
        _mock_extractor_llm(monkeypatch, {"action": "get", "key": "character.voice_id", "value": "温柔女声"})
        env.mgr.proactive_callbacks.clear()
        out_voice_ok = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="换成温柔女声音色",
            user_text="帮我换成温柔女声",
            reply_text="已经换成温柔女声啦",
            lang="zh",
            event_id="ev-r4-3-voice-match",
            conversation_id="conv-live-1",
            clock=lambda: voice_recorded_ts + 5.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert out_voice_ok.action == ""
        assert out_voice_ok.reason == "recent_ledger_match"
        assert env.mgr.proactive_callbacks == []

        # Claimed DIFFERENT valid display name "元气少女" -> resolves to "voice_bright_02" != "voice_warm_01" -> no_record!
        _mock_extractor_llm(monkeypatch, {"action": "get", "key": "character.voice_id", "value": "元气少女"})
        out_voice_mismatch = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="换成元气少女音色",
            user_text="帮我换成元气少女",
            reply_text="已经换成元气少女啦",
            lang="zh",
            event_id="ev-r4-3-voice-mismatch",
            conversation_id="conv-live-1",
            clock=lambda: voice_recorded_ts + 6.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert out_voice_mismatch.action == "corrected"
        assert out_voice_mismatch.reason == "no_record"

        # Unresolvable prose value fails soft -> preserves recent_ledger_match instead of false no_record!
        _mock_extractor_llm(monkeypatch, {"action": "get", "key": "character.voice_id", "value": "更温柔一点"})
        out_voice_ambig = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="换温柔一点的音色",
            user_text="帮我换个温柔点的声音",
            reply_text="已经换好啦",
            lang="zh",
            event_id="ev-r4-3-voice-ambig",
            conversation_id="conv-live-1",
            clock=lambda: voice_recorded_ts + 7.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert out_voice_ambig.action == ""
        assert out_voice_ambig.reason == "recent_ledger_match"

    # 2. character.persona_preset: stored value is canonical preset_id, reply claims localized display_name.
    presets = service.list_persona_presets(lang="zh-CN")
    assert len(presets) >= 2
    preset_a_id = str(presets[0]["preset_id"])
    preset_a_name = str(presets[0]["display_name"])
    preset_b_name = str(presets[1]["display_name"])

    async def _fake_read_preset(spec: Any, character_name: str, *, session_manager: Any = None) -> tuple[bool, Any]:
        if spec.key == "character.persona_preset":
            return True, preset_a_id
        return await orig_read_val(spec, character_name, session_manager=session_manager)

    preset_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="character.persona_preset",
        target_scope="character:Lan",
        risk="persona",
        via="tool",
        old_value=None,
        new_value=preset_a_id,
    )
    preset_recorded_ts = datetime.fromisoformat(preset_rec["created_at"].replace("Z", "+00:00")).timestamp()
    with monkeypatch.context() as patch:
        patch.setattr(service, "read_current_setting_value", _fake_read_preset)
        _mock_extractor_llm(monkeypatch, {"action": "get", "key": "character.persona_preset", "value": preset_a_name})
        env.mgr.proactive_callbacks.clear()
        out_preset_ok = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task=f"切换成{preset_a_name}人设",
            user_text=f"帮我切到{preset_a_name}人设预设",
            reply_text=f"已经切好{preset_a_name}人设啦",
            lang="zh",
            event_id="ev-r4-3-preset-match",
            conversation_id="conv-live-1",
            clock=lambda: preset_recorded_ts + 5.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert out_preset_ok.action == ""
        assert out_preset_ok.reason == "recent_ledger_match"
        assert env.mgr.proactive_callbacks == []

        # Claimed DIFFERENT preset display name -> no_record!
        _mock_extractor_llm(monkeypatch, {"action": "get", "key": "character.persona_preset", "value": preset_b_name})
        out_preset_mismatch = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task=f"切换成{preset_b_name}人设",
            user_text=f"帮我切到{preset_b_name}人设预设",
            reply_text=f"已经切好{preset_b_name}人设啦",
            lang="zh",
            event_id="ev-r4-3-preset-mismatch",
            conversation_id="conv-live-1",
            clock=lambda: preset_recorded_ts + 6.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert out_preset_mismatch.action == "corrected"
        assert out_preset_mismatch.reason == "no_record"


@pytest.mark.asyncio
async def test_r4_4_omitted_conversation_id_captures_live_id_and_skips_passive_notice_without_id(
    env, monkeypatch
) -> None:
    # 1. Caller omits conversation_id (None), while mgr has live conversation_id="conv-live-1":
    # switching mgr.conversation_id during apply MUST suppress passive notice.
    orig_handle = service.handle_self_settings_action

    async def _apply_and_switch(**kwargs: Any) -> dict[str, Any]:
        res = await orig_handle(**kwargs)
        env.mgr.conversation_id = "conv-switched-r4-4"
        return res

    with monkeypatch.context() as patch:
        patch.setattr(service, "handle_self_settings_action", _apply_and_switch)
        _mock_extractor_llm(
            patch,
            {"action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True},
        )
        out_omitted = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="promised",
            task="打开字幕",
            user_text="帮我打开字幕",
            reply_text="好的",
            lang="zh",
            event_id="ev-r4-4-omitted-switch",
            conversation_id=None,
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_omitted.action == "applied"
    assert env.mgr.passive_callbacks == []

    # 2. Manager with NO conversation_id and NO session_start_time: mutation still applies, passive notice skipped.
    anon_mgr = _FakeManager(character_name="Lan", conversation_id="")
    env.managers["Lan"] = anon_mgr
    with monkeypatch.context() as patch:
        _mock_extractor_llm(
            patch,
            {"action": "set", "key": "subtitleEnabled", "value": False, "user_requested_this_change": True},
        )
        out_anon = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="promised",
            task="关闭字幕",
            user_text="帮我关闭字幕",
            reply_text="好的",
            lang="zh",
            event_id="ev-r4-4-no-conv-id",
            conversation_id=None,
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_anon.action == "applied"
    snap = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap.settings["subtitleEnabled"] is False
    assert anon_mgr.passive_callbacks == []


@pytest.mark.asyncio
async def test_r5_1_noop_set_bumps_write_generation_before_withdrawing_pending_cards(env, monkeypatch) -> None:
    snap0 = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap0.settings["subtitleEnabled"] is False
    gen_before = service.get_settings_write_generation("Lan")

    observed_gens: list[int] = []
    orig_withdraw = service._withdraw_pending_cards_for_slot

    async def _observe_withdraw(*args: Any, **kwargs: Any) -> Any:
        observed_gens.append(service.get_settings_write_generation("Lan"))
        return await orig_withdraw(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(service, "_withdraw_pending_cards_for_slot", _observe_withdraw)
        tool_noop = await service.handle_self_settings_action(
            character_name="Lan",
            lang="zh",
            action="set",
            request="关闭字幕",
            raw_user_text="把字幕关掉",
            via="tool",
            session_manager=env.managers,
            ledger=env.ledger,
            pre_extracted=extractor.ExtractedIntent(
                action="set",
                key="subtitleEnabled",
                value=False,
                user_requested_this_change=True,
                confidence=1.0,
                raw_request="关闭字幕",
                used_llm=False,
                value_provided=True,
            ),
        )
        assert tool_noop["status"] == "unchanged"
        assert observed_gens == [gen_before + 1]

        # Sidecar via="turn_check" no-op still must NOT bump generation before card withdrawal.
        sidecar_noop = await service.handle_self_settings_action(
            character_name="Lan",
            lang="zh",
            action="set",
            request="关闭字幕",
            raw_user_text="关闭字幕",
            via="turn_check",
            session_manager=env.managers,
            ledger=env.ledger,
            pre_extracted=extractor.ExtractedIntent(
                action="set",
                key="subtitleEnabled",
                value=False,
                user_requested_this_change=True,
                confidence=1.0,
                raw_request="关闭字幕",
                used_llm=False,
                value_provided=True,
            ),
        )
        assert sidecar_noop["status"] == "unchanged"
        assert observed_gens == [gen_before + 1, gen_before + 1]


@pytest.mark.asyncio
async def test_r5_2_local_turn_check_snapshots_conversation_id_before_judge_await(env, monkeypatch) -> None:
    from utils.turn_check import TurnVerdict

    # 1a. Manager starts with NO conversation_id ("") and gains "conv-B" while judge_turn_with_llm awaits:
    # transition "" -> "conv-B" MUST abort as superseded_conversation (0 writes, 0 passive/proactive notices).
    anon_mgr = _FakeManager(character_name="Lan", conversation_id="")
    env.managers["Lan"] = anon_mgr

    async def _judge_binds_new_conv(*args: Any, **kwargs: Any) -> TurnVerdict:
        anon_mgr.conversation_id = "conv-B"
        return TurnVerdict(kind="promised", task="打开字幕", model_calls=1, scope="settings", raw_scope="settings")

    with monkeypatch.context() as patch:
        patch.setattr(ss_turn_check, "judge_turn_with_llm", _judge_binds_new_conv)
        _mock_extractor_llm(
            patch,
            {"action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True},
        )
        out_anon = await ss_turn_check.run_local_self_settings_turn_check(
            character_name="Lan",
            user_text="帮我打开字幕",
            reply_text="好，这就打开字幕",
            lang="zh",
            conversation_id=None,
            llm=object(),
            session_manager_getter=lambda name: env.managers.get(name),
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_anon.aborted_stale is True
    assert out_anon.reason == "superseded_conversation"
    assert out_anon.action == ""
    assert anon_mgr.passive_callbacks == []
    assert anon_mgr.proactive_callbacks == []
    snap0 = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap0.settings["subtitleEnabled"] is False

    # 1b. Same "" -> "conv-B" transition with unavailable extractor (proactive promised_failed path)
    # MUST also abort as superseded_conversation with 0 proactive notices into "conv-B".
    anon_mgr_unavail = _FakeManager(character_name="Lan", conversation_id="")
    env.managers["Lan"] = anon_mgr_unavail

    async def _judge_binds_for_unavail(*args: Any, **kwargs: Any) -> TurnVerdict:
        anon_mgr_unavail.conversation_id = "conv-B"
        return TurnVerdict(kind="promised", task="打开字幕", model_calls=1, scope="settings", raw_scope="settings")

    with monkeypatch.context() as patch:
        patch.setattr(ss_turn_check, "judge_turn_with_llm", _judge_binds_for_unavail)
        _mock_extractor_llm(patch, "llm_call_failed")
        out_unavail = await ss_turn_check.run_local_self_settings_turn_check(
            character_name="Lan",
            user_text="帮我打开字幕",
            reply_text="好，这就打开字幕",
            lang="zh",
            conversation_id=None,
            llm=object(),
            session_manager_getter=lambda name: env.managers.get(name),
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_unavail.aborted_stale is True
    assert out_unavail.reason == "superseded_conversation"
    assert anon_mgr_unavail.proactive_callbacks == []
    assert anon_mgr_unavail.passive_callbacks == []

    # 1c. Manager stays "" during judge_turn_with_llm, then enters "conv-B" DURING extractor await
    # (unavailable extractor) -> _abort_if_stale() catches "" -> "conv-B", 0 proactive notices into "conv-B".
    anon_mgr_mid = _FakeManager(character_name="Lan", conversation_id="")
    env.managers["Lan"] = anon_mgr_mid

    async def _judge_keeps_empty(*args: Any, **kwargs: Any) -> TurnVerdict:
        return TurnVerdict(kind="promised", task="打开字幕", model_calls=1, scope="settings", raw_scope="settings")

    async def _extract_switches_to_conv_b(**kwargs: Any):
        anon_mgr_mid.conversation_id = "conv-B"
        return None, "llm_call_failed", False, str(kwargs.get("raw_user_text") or "")

    with monkeypatch.context() as patch:
        patch.setattr(ss_turn_check, "judge_turn_with_llm", _judge_keeps_empty)
        patch.setattr(extractor, "_call_extractor_llm", _extract_switches_to_conv_b)
        out_mid = await ss_turn_check.run_local_self_settings_turn_check(
            character_name="Lan",
            user_text="帮我打开字幕",
            reply_text="好，这就打开字幕",
            lang="zh",
            conversation_id=None,
            llm=object(),
            session_manager_getter=lambda name: env.managers.get(name),
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_mid.aborted_stale is True
    assert out_mid.reason == "stale"
    assert anon_mgr_mid.proactive_callbacks == []
    assert anon_mgr_mid.passive_callbacks == []

    # 2. Manager starts with "conv-A" and switches to "conv-B" while judge_turn_with_llm awaits:
    # snapshot "conv-A" MUST trigger superseded_conversation and abort without mutating settings.
    live_mgr = _FakeManager(character_name="Lan", conversation_id="conv-A")
    env.managers["Lan"] = live_mgr

    async def _judge_switches_conv(*args: Any, **kwargs: Any) -> TurnVerdict:
        live_mgr.conversation_id = "conv-B"
        return TurnVerdict(kind="promised", task="打开字幕", model_calls=1, scope="settings", raw_scope="settings")

    with monkeypatch.context() as patch:
        patch.setattr(ss_turn_check, "judge_turn_with_llm", _judge_switches_conv)
        _mock_extractor_llm(
            patch,
            {"action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True},
        )
        out_switched = await ss_turn_check.run_local_self_settings_turn_check(
            character_name="Lan",
            user_text="帮我打开字幕",
            reply_text="好，这就开字幕",
            lang="zh",
            conversation_id=None,
            llm=object(),
            session_manager_getter=lambda name: env.managers.get(name),
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_switched.aborted_stale is True
    assert out_switched.reason == "superseded_conversation"
    snap = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap.settings["subtitleEnabled"] is False


@pytest.mark.asyncio
async def test_r5_3_claimed_done_aborts_stale_after_resolve_claimed_value_even_if_recent_matched(
    env, monkeypatch
) -> None:
    save_res = env.prefs.save_global_conversation_settings_versioned(
        {"subtitleEnabled": True},
        audit_origin="user",
    )
    assert save_res.success is True
    rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )
    recorded_ts = datetime.fromisoformat(rec["created_at"].replace("Z", "+00:00")).timestamp()
    now = [recorded_ts + 5.0]
    orig_resolve = service.resolve_claimed_setting_value

    async def _expire_during_resolve(*args: Any, **kwargs: Any) -> tuple[bool, Any]:
        res = await orig_resolve(*args, **kwargs)
        now[0] += 70.0
        return res

    with monkeypatch.context() as patch:
        patch.setattr(service, "resolve_claimed_setting_value", _expire_during_resolve)
        _mock_extractor_llm(patch, {"action": "get", "key": "subtitleEnabled", "value": True})
        env.mgr.proactive_callbacks.clear()
        out = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="打开字幕",
            user_text="字幕开了吗",
            reply_text="已经帮你打开字幕了",
            lang="zh",
            event_id="ev-r5-3-stale-after-resolve",
            conversation_id="conv-live-1",
            created_at=recorded_ts + 4.0,
            clock=lambda: now[0],
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out.aborted_stale is True
    assert out.reason == "stale"
    assert env.mgr.proactive_callbacks == []


@pytest.mark.asyncio
async def test_r6_1_sidecar_noop_turn_watermark_ordering_and_key_isolation(env, monkeypatch) -> None:
    # (a) Codex scenario: subtitles currently False; earlier promised check (created_at=100.0, enable)
    # is slow while newer promised check (created_at=102.0, disable) resolves to unchanged first ->
    # earlier check MUST abort as stale and subtitles MUST remain False!
    snap0 = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap0.settings["subtitleEnabled"] is False
    gen_before = service.get_settings_write_generation("Lan")

    older_paused = asyncio.Event()
    resume_older = asyncio.Event()

    async def _routed_extract(**kwargs: Any):
        req = str(kwargs.get("clean_req") or "")
        raw_user = str(kwargs.get("raw_user_text") or "").strip()
        if "打开字幕" in req:
            older_paused.set()
            await resume_older.wait()
            return (
                {"action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True},
                "",
                False,
                raw_user,
            )
        if "关闭字幕" in req:
            return (
                {"action": "set", "key": "subtitleEnabled", "value": False, "user_requested_this_change": True},
                "",
                False,
                raw_user,
            )
        if "保持主动搭话间隔15分钟" in req:
            return (
                {"action": "set", "key": "proactiveChatInterval", "value": 15, "user_requested_this_change": True},
                "",
                False,
                raw_user,
            )
        return (
            {"action": "set", "key": "subtitleEnabled", "user_requested_this_change": True},
            "",
            False,
            raw_user,
        )

    with monkeypatch.context() as patch:
        patch.setattr(extractor, "_call_extractor_llm", _routed_extract)

        older_task = asyncio.create_task(
            ss_turn_check.handle_self_settings_turn_check(
                character_name="Lan",
                verdict="promised",
                task="打开字幕",
                user_text="帮我打开字幕",
                reply_text="好的这就开",
                lang="zh",
                event_id="ev-r6-1-a-older",
                conversation_id="conv-live-1",
                created_at=100.0,
                clock=lambda: 105.0,
                ledger=env.ledger,
                config_manager=env.cm,
            )
        )
        try:
            await asyncio.wait_for(older_paused.wait(), timeout=5.0)

            newer_noop = await ss_turn_check.handle_self_settings_turn_check(
                character_name="Lan",
                verdict="promised",
                task="关闭字幕",
                user_text="算了别开字幕",
                reply_text="好，保持关闭",
                lang="zh",
                event_id="ev-r6-1-a-newer-noop",
                conversation_id="conv-live-1",
                created_at=102.0,
                clock=lambda: 105.0,
                ledger=env.ledger,
                config_manager=env.cm,
            )
            assert newer_noop.reason == "unchanged"
            assert service.get_settings_write_generation("Lan") == gen_before

            resume_older.set()
            older_out = await older_task
        finally:
            resume_older.set()
            if not older_task.done():
                older_task.cancel()
            await asyncio.gather(older_task, return_exceptions=True)
        assert older_out.aborted_stale is True
        assert older_out.reason == "stale"
        snap_a = await env.prefs.aload_global_conversation_settings_snapshot()
        assert snap_a.settings["subtitleEnabled"] is False

        # Bonus check: older invalid_value check (created_at=100.5 < 102.0) is ALSO suppressed as stale
        # rather than emitting a noisy promised_failed proactive notice.
        env.mgr.proactive_callbacks.clear()
        older_invalid = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="promised",
            task="改一下字幕设置",
            user_text="帮我调一下字幕",
            reply_text="好的",
            lang="zh",
            event_id="ev-r6-1-a-older-invalid",
            conversation_id="conv-live-1",
            created_at=100.5,
            clock=lambda: 106.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert older_invalid.aborted_stale is True
        assert older_invalid.reason == "stale"
        assert env.mgr.proactive_callbacks == []

        # (b) Reverse ordering: earlier no-op (created_at=200.0) resolves first, while newer write
        # (created_at=202.0, enable) completes second -> newer check MUST NOT be aborted and MUST enable!
        older_paused.clear()
        resume_older.set()
        earlier_noop = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="promised",
            task="关闭字幕",
            user_text="先保持关闭字幕",
            reply_text="好的",
            lang="zh",
            event_id="ev-r6-1-b-older-noop",
            conversation_id="conv-live-1",
            created_at=200.0,
            clock=lambda: 205.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert earlier_noop.reason == "unchanged"

        newer_enable = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="promised",
            task="打开字幕",
            user_text="还是帮我打开字幕吧",
            reply_text="好，这就打开",
            lang="zh",
            event_id="ev-r6-1-b-newer-enable",
            conversation_id="conv-live-1",
            created_at=202.0,
            clock=lambda: 205.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert newer_enable.action == "applied"
        assert newer_enable.aborted_stale is False
        snap_b = await env.prefs.aload_global_conversation_settings_snapshot()
        assert snap_b.settings["subtitleEnabled"] is True

        # (c) Different-key isolation: reset subtitles to False; newer no-op on proactiveChatInterval (15)
        # MUST NOT abort earlier in-flight write on subtitleEnabled!
        reset_res = env.prefs.save_global_conversation_settings_versioned(
            {"subtitleEnabled": False},
            audit_origin="user",
        )
        assert reset_res.success is True
        older_paused.clear()
        resume_older.clear()

        older_sub_task = asyncio.create_task(
            ss_turn_check.handle_self_settings_turn_check(
                character_name="Lan",
                verdict="promised",
                task="打开字幕",
                user_text="帮我打开字幕",
                reply_text="好的这就开",
                lang="zh",
                event_id="ev-r6-1-c-older-sub",
                conversation_id="conv-live-1",
                created_at=300.0,
                clock=lambda: 305.0,
                ledger=env.ledger,
                config_manager=env.cm,
            )
        )
        try:
            await asyncio.wait_for(older_paused.wait(), timeout=5.0)

            other_key_noop = await ss_turn_check.handle_self_settings_turn_check(
                character_name="Lan",
                verdict="promised",
                task="保持主动搭话间隔15分钟",
                user_text="主动搭话间隔保持15分钟就好",
                reply_text="好的",
                lang="zh",
                event_id="ev-r6-1-c-newer-other-key",
                conversation_id="conv-live-1",
                created_at=302.0,
                clock=lambda: 305.0,
                ledger=env.ledger,
                config_manager=env.cm,
            )
            assert other_key_noop.reason == "unchanged"

            resume_older.set()
            older_sub_out = await older_sub_task
        finally:
            resume_older.set()
            if not older_sub_task.done():
                older_sub_task.cancel()
            await asyncio.gather(older_sub_task, return_exceptions=True)
        assert older_sub_out.action == "applied"
        assert older_sub_out.aborted_stale is False
        snap_c = await env.prefs.aload_global_conversation_settings_snapshot()
        assert snap_c.settings["subtitleEnabled"] is True


@pytest.mark.asyncio
async def test_r6_2_unable_validates_requested_voice_before_can_do(env, monkeypatch) -> None:
    fake_catalog = {"Puck": {"display_name": "Puck"}}

    async def _fake_collect_voices(_cm: Any) -> dict[str, dict[str, Any]]:
        return dict(fake_catalog)

    monkeypatch.setattr(service, "_collect_available_voices", _fake_collect_voices)
    monkeypatch.setattr(env.cm, "validate_voice_id", lambda vid: vid in fake_catalog)

    # (a) Unavailable requested voice ("ghost_voice") -> valid refusal accepted silently, 0 proactive can_do.
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "character.voice_id", "value": "ghost_voice"})
    env.mgr.proactive_callbacks.clear()
    out_invalid = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="unable",
        task="把音色换成 ghost_voice",
        user_text="帮我换成 ghost_voice 音色",
        reply_text="我现在没有 ghost_voice 这个音色，换不了",
        lang="zh",
        event_id="ev-r6-2-invalid-voice",
        conversation_id="conv-live-1",
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_invalid.action == ""
    assert out_invalid.reason == "blocked_refusal_accepted"
    assert env.mgr.proactive_callbacks == []

    # (b) Valid requested voice ("Puck") -> false refusal corrected with proactive can_do.
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "character.voice_id", "value": "Puck"})
    env.mgr.proactive_callbacks.clear()
    out_valid = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="unable",
        task="把音色换成 Puck",
        user_text="帮我换成 Puck 音色",
        reply_text="我没办法自己改音色",
        lang="zh",
        event_id="ev-r6-2-valid-voice",
        conversation_id="conv-live-1",
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_valid.action == "corrected"
    assert out_valid.reason == "can_do"
    assert len(env.mgr.proactive_callbacks) == 1

    # (c) Generic voice refusal without target value (value=None, catalog non-empty) -> still emits can_do.
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "character.voice_id", "value": None})
    env.mgr.proactive_callbacks.clear()
    out_generic = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="unable",
        task="切换音色",
        user_text="你能帮我换个音色吗",
        reply_text="我改不了自己的音色",
        lang="zh",
        event_id="ev-r6-2-generic-voice",
        conversation_id="conv-live-1",
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_generic.action == "corrected"
    assert out_generic.reason == "can_do"
    assert len(env.mgr.proactive_callbacks) == 1


class _ObservableSlotLock(asyncio.Lock):
    """Test lock that signals an event deterministically when a second waiter contends."""

    def __init__(self, waiter_event: asyncio.Event) -> None:
        super().__init__()
        self._waiter_event = waiter_event

    async def acquire(self) -> bool:
        if self.locked():
            self._waiter_event.set()
        return await super().acquire()


@pytest.mark.asyncio
async def test_r7_1_concurrent_duplicate_confirmation_card_waits_for_slot_lock(env) -> None:
    # Pre-seed an older pending card on MEDIUM setting autoMemoryRecallEnabled so A sends a closed_frame first.
    _, old_card = cards.create_card(
        character_name="Lan",
        lang="zh",
        setting_key="autoMemoryRecallEnabled",
        risk="medium",
        via="tool",
        target_name="",
        target_value=True,
        old_value=False,
        restarts_session=False,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "autoMemoryRecallEnabled", "before": "off", "after": "on"}],
        short_summary="old",
    )

    close_paused = asyncio.Event()
    resume_close = asyncio.Event()
    b_reached_lock = asyncio.Event()
    service._CARD_SEND_LOCKS[("Lan", "autoMemoryRecallEnabled")] = _ObservableSlotLock(b_reached_lock)
    sent_frames: list[dict[str, Any]] = []

    class _PausingWS:
        async def send_json(self, frame: dict[str, Any]) -> None:
            sent_frames.append(frame)
            if frame.get("question") is None and frame.get("question_id") == old_card.question_id:
                close_paused.set()
                await resume_close.wait()

    ws = _PausingWS()
    env.mgr.websocket = ws
    gen_before = service.get_settings_write_generation("Lan")

    intent_false = extractor.ExtractedIntent(
        action="set",
        key="autoMemoryRecallEnabled",
        value=False,
        user_requested_this_change=True,
        confidence=1.0,
        raw_request="关闭记忆自动召回",
        used_llm=False,
        value_provided=True,
    )

    # A is a turn_check request whose abort_if_stale watches settings_write_generation;
    # duplicate B arriving while A awaits close-frame send MUST wait on slot_lock instead of
    # returning WAITING early and bumping generation before A sends its card_frame!
    task_a = asyncio.create_task(
        service.handle_self_settings_action(
            character_name="Lan",
            lang="zh",
            action="set",
            request="关闭记忆自动召回",
            raw_user_text="帮我关闭记忆自动召回",
            via="turn_check",
            websocket=ws,
            session_manager=env.managers,
            ledger=env.ledger,
            abort_if_stale=lambda: service.get_settings_write_generation("Lan") != gen_before,
            pre_extracted=intent_false,
        )
    )
    task_b: asyncio.Task[dict[str, Any]] | None = None
    try:
        await asyncio.wait_for(close_paused.wait(), timeout=5.0)

        task_b = asyncio.create_task(
            service.handle_self_settings_action(
                character_name="Lan",
                lang="zh",
                action="set",
                request="关闭记忆自动召回",
                raw_user_text="帮我关闭记忆自动召回",
                via="tool",
                websocket=ws,
                session_manager=env.managers,
                ledger=env.ledger,
                pre_extracted=intent_false,
            )
        )
        await asyncio.wait_for(b_reached_lock.wait(), timeout=5.0)

        # B MUST still be blocked on slot_lock and MUST NOT have bumped write generation prematurely!
        assert not task_b.done()
        assert service.get_settings_write_generation("Lan") == gen_before

        resume_close.set()
        res_a = await task_a
        res_b = await task_b
    finally:
        resume_close.set()
        pending = [t for t in (task_a, task_b) if t is not None and not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    assert res_a["status"] == "card_sent"
    assert res_b["status"] == "card_sent"
    assert res_a["card"].question_id == res_b["card"].question_id
    card_frames = [f for f in sent_frames if f.get("question") is not None]
    close_frames = [f for f in sent_frames if f.get("question") is None]
    assert len(close_frames) == 1
    assert len(card_frames) == 1
    assert card_frames[0]["question_id"] == res_a["card"].question_id


@pytest.mark.asyncio
async def test_r7_2_stale_card_caller_preserves_existing_and_closes_superseded_when_stale_mid_send(env) -> None:
    sent_frames: list[dict[str, Any]] = []
    stale_b = [False]

    class _TrackingWS:
        async def send_json(self, frame: dict[str, Any]) -> None:
            sent_frames.append(frame)
            if frame.get("question") is None:
                stale_b[0] = True

    ws = _TrackingWS()
    env.mgr.websocket = ws

    # 1. Card A is active for autoMemoryRecallEnabled; already-stale B MUST NOT remove Card A.
    _, card_a = cards.create_card(
        character_name="Lan",
        lang="zh",
        setting_key="autoMemoryRecallEnabled",
        risk="medium",
        via="tool",
        target_name="",
        target_value=True,
        old_value=False,
        restarts_session=False,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "autoMemoryRecallEnabled", "before": "off", "after": "on"}],
        short_summary="card A",
    )
    res_already_stale = await service.handle_self_settings_action(
        character_name="Lan",
        lang="zh",
        action="set",
        request="关闭记忆自动召回",
        raw_user_text="帮我关闭记忆自动召回",
        via="turn_check",
        websocket=ws,
        session_manager=env.managers,
        ledger=env.ledger,
        abort_if_stale=lambda: True,
        pre_extracted=extractor.ExtractedIntent(
            action="set",
            key="autoMemoryRecallEnabled",
            value=False,
            user_requested_this_change=True,
            confidence=1.0,
            raw_request="关闭记忆自动召回",
            used_llm=False,
            value_provided=True,
        ),
    )
    assert res_already_stale["status"] == "stale"
    assert [r["question"]["id"] for r in cards.waiting_rows()] == [card_a.question_id]
    assert sent_frames == []

    # 2. Fresh caller B supersedes Card A, then becomes stale DURING closed_frame await:
    # closed_frame for Card A MUST still be sent, Card B's frame MUST NOT be sent, and Card B MUST be withdrawn.
    gen_before = service.get_settings_write_generation("Lan")
    res_mid_stale = await service.handle_self_settings_action(
        character_name="Lan",
        lang="zh",
        action="set",
        request="关闭记忆自动召回",
        raw_user_text="帮我关闭记忆自动召回",
        via="turn_check",
        websocket=ws,
        session_manager=env.managers,
        ledger=env.ledger,
        abort_if_stale=lambda: stale_b[0],
        pre_extracted=extractor.ExtractedIntent(
            action="set",
            key="autoMemoryRecallEnabled",
            value=False,
            user_requested_this_change=True,
            confidence=1.0,
            raw_request="关闭记忆自动召回",
            used_llm=False,
            value_provided=True,
        ),
    )
    assert res_mid_stale["status"] == "stale"
    assert service.get_settings_write_generation("Lan") == gen_before
    assert cards.waiting_rows() == []
    assert len(sent_frames) == 1
    assert sent_frames[0]["question"] is None
    assert sent_frames[0]["question_id"] == card_a.question_id


@pytest.mark.asyncio
async def test_r7_3_proactive_mode_and_field_level_noop_watermark_overlap(env, monkeypatch) -> None:
    from main_logic.self_settings.registry import PROACTIVE_PRESETS

    # Seed baseline so proactive.mode == "off" is already a no-op while proactiveChatInterval == 15.
    seed_off = dict(PROACTIVE_PRESETS["off"])
    seed_off["proactiveChatInterval"] = 15
    assert env.prefs.save_global_conversation_settings_versioned(seed_off, audit_origin="user").success is True

    # 1. Newer proactive.mode="off" no-op (created_at=102.0) records watermarks on the 10 bool fields ONLY.
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactive.mode", "value": "off", "user_requested_this_change": True},
    )
    out_off_noop = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="关闭主动搭话模式",
        user_text="把主动搭话模式设为关闭",
        reply_text="好，保持关闭",
        lang="zh",
        event_id="ev-r7-3-mode-off-noop",
        conversation_id="conv-live-1",
        created_at=102.0,
        clock=lambda: 105.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_off_noop.reason == "unchanged"

    # Older proactiveChatEnabled=True write (created_at=100.0) overlaps "off" -> MUST abort as stale!
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatEnabled", "value": True, "user_requested_this_change": True},
    )
    out_older_bool = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="开启主动搭话",
        user_text="帮我开启主动搭话",
        reply_text="好，这就开",
        lang="zh",
        event_id="ev-r7-3-older-chat-enabled",
        conversation_id="conv-live-1",
        created_at=100.0,
        clock=lambda: 105.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_older_bool.aborted_stale is True
    assert out_older_bool.reason == "stale"
    snap1 = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap1.settings["proactiveChatEnabled"] is False

    # Older proactiveChatInterval=30 write (created_at=101.0) does NOT overlap "off" -> MUST apply!
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatInterval", "value": 30, "user_requested_this_change": True},
    )
    out_older_interval = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="把主动搭话间隔改成30分钟",
        user_text="帮我把主动搭话间隔改成30分钟",
        reply_text="好，这就改",
        lang="zh",
        event_id="ev-r7-3-older-interval",
        conversation_id="conv-live-1",
        created_at=101.0,
        clock=lambda: 105.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_older_interval.action == "applied"
    assert out_older_interval.aborted_stale is False
    snap2 = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap2.settings["proactiveChatInterval"] == 30

    # 2. Reverse overlap: newer single-field proactiveChatEnabled=False no-op (created_at=202.0)
    # MUST supersede older proactive.mode="frequent" write (created_at=200.0)!
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatEnabled", "value": False, "user_requested_this_change": True},
    )
    out_field_noop = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="关闭主动搭话",
        user_text="主动搭话保持关闭",
        reply_text="好的",
        lang="zh",
        event_id="ev-r7-3-field-noop",
        conversation_id="conv-live-1",
        created_at=202.0,
        clock=lambda: 205.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_field_noop.reason == "unchanged"

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactive.mode", "value": "frequent", "user_requested_this_change": True},
    )
    out_older_preset = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="切换为高频主动搭话模式",
        user_text="帮我把主动搭话模式改成高频",
        reply_text="好，这就改高频",
        lang="zh",
        event_id="ev-r7-3-older-frequent",
        conversation_id="conv-live-1",
        created_at=200.0,
        clock=lambda: 205.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_older_preset.aborted_stale is True
    assert out_older_preset.reason == "stale"
    snap3 = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap3.settings["proactiveChatEnabled"] is False


@pytest.mark.asyncio
async def test_r7_4_untargeted_undo_drift_returns_setting_key_and_suppresses_superseded_notice(
    env, monkeypatch
) -> None:
    # Record a ledger change subtitleEnabled: False -> True while disk stays False (drifted).
    await env.ledger.record_change(
        character_name="Lan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )
    snap0 = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap0.settings["subtitleEnabled"] is False

    # 1. Without any newer watermark, untargeted undo drifts, returns setting_key="subtitleEnabled",
    # and emits proactive promised_failed drift notice.
    _mock_extractor_llm(
        monkeypatch,
        {"action": "undo", "key": None, "confidence": 0.95, "user_requested_this_change": True},
    )
    env.mgr.proactive_callbacks.clear()
    out_drift = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="撤销刚才改的设置",
        user_text="帮我撤销刚才改的设置",
        reply_text="好，我来帮你撤销",
        lang="zh",
        event_id="ev-r7-4-undo-drift-active",
        conversation_id="conv-live-1",
        created_at=400.0,
        clock=lambda: 405.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_drift.action == "corrected"
    assert out_drift.setting_key == "subtitleEnabled"
    assert len(env.mgr.proactive_callbacks) == 1

    # 2. Newer sidecar no-op on subtitleEnabled=False (created_at=502.0) records watermark;
    # older untargeted undo (created_at=500.0) drifting on subtitleEnabled MUST suppress promised_failed!
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "subtitleEnabled", "value": False, "user_requested_this_change": True},
    )
    out_noop = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="关闭字幕",
        user_text="字幕保持关闭就好",
        reply_text="好的",
        lang="zh",
        event_id="ev-r7-4-newer-noop",
        conversation_id="conv-live-1",
        created_at=502.0,
        clock=lambda: 505.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_noop.reason == "unchanged"

    _mock_extractor_llm(
        monkeypatch,
        {"action": "undo", "key": None, "confidence": 0.95, "user_requested_this_change": True},
    )
    env.mgr.proactive_callbacks.clear()
    out_superseded = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="promised",
        task="撤销刚才改的设置",
        user_text="帮我撤销刚才改的设置",
        reply_text="好，我来帮你撤销",
        lang="zh",
        event_id="ev-r7-4-undo-drift-superseded",
        conversation_id="conv-live-1",
        created_at=500.0,
        clock=lambda: 505.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_superseded.aborted_stale is True
    assert out_superseded.reason == "stale"
    assert out_superseded.setting_key == "subtitleEnabled"
    assert env.mgr.proactive_callbacks == []


@pytest.mark.asyncio
async def test_r7_5_stale_cross_value_turn_check_waits_for_slot_lock_and_preserves_tool_card(
    env, monkeypatch
) -> None:
    fake_catalog = {
        "Puck": {"display_name": "Puck"},
        "Leda": {"display_name": "Leda"},
    }

    async def _fake_collect_voices(_cm: Any) -> dict[str, dict[str, Any]]:
        return dict(fake_catalog)

    monkeypatch.setattr(service, "_collect_available_voices", _fake_collect_voices)
    monkeypatch.setattr(env.cm, "validate_voice_id", lambda vid: vid in fake_catalog)

    card_a_sending = asyncio.Event()
    resume_card_a = asyncio.Event()
    b_reached_lock = asyncio.Event()
    service._CARD_SEND_LOCKS[("Lan", "character.voice_id")] = _ObservableSlotLock(b_reached_lock)
    sent_frames: list[dict[str, Any]] = []

    class _PausingCardWS:
        async def send_json(self, frame: dict[str, Any]) -> None:
            sent_frames.append(frame)
            if frame.get("question") is not None and not card_a_sending.is_set():
                card_a_sending.set()
                await resume_card_a.wait()

    ws = _PausingCardWS()
    env.mgr.websocket = ws
    gen_before = service.get_settings_write_generation("Lan")

    # Authoritative tool A (abort_if_stale=None, value="Puck") holds slot_lock awaiting card_frame(A).
    task_a = asyncio.create_task(
        service.handle_self_settings_action(
            character_name="Lan",
            lang="zh",
            action="set",
            request="把音色换成 Puck",
            raw_user_text="帮我换成 Puck 音色",
            via="tool",
            websocket=ws,
            session_manager=env.managers,
            ledger=env.ledger,
            pre_extracted=extractor.ExtractedIntent(
                action="set",
                key="character.voice_id",
                value="Puck",
                user_requested_this_change=True,
                confidence=1.0,
                raw_request="把音色换成 Puck",
                used_llm=False,
                value_provided=True,
            ),
            cached_voice_catalog=fake_catalog,
        )
    )
    task_b: asyncio.Task[dict[str, Any]] | None = None
    try:
        await asyncio.wait_for(card_a_sending.wait(), timeout=5.0)
        rows_mid = cards.waiting_rows()
        assert len(rows_mid) == 1
        card_a_qid = rows_mid[0]["question"]["id"]

        # Earlier turn_check B (different value="Leda", stale-guarded) arrives while A is mid-send:
        # B MUST block on slot_lock WITHOUT calling create_card or removing Tool A's card!
        task_b = asyncio.create_task(
            service.handle_self_settings_action(
                character_name="Lan",
                lang="zh",
                action="set",
                request="把音色换成 Leda",
                raw_user_text="帮我换成 Leda 音色",
                via="turn_check",
                websocket=ws,
                session_manager=env.managers,
                ledger=env.ledger,
                abort_if_stale=lambda: service.get_settings_write_generation("Lan") != gen_before,
                pre_extracted=extractor.ExtractedIntent(
                    action="set",
                    key="character.voice_id",
                    value="Leda",
                    user_requested_this_change=True,
                    confidence=1.0,
                    raw_request="把音色换成 Leda",
                    used_llm=False,
                    value_provided=True,
                ),
                cached_voice_catalog=fake_catalog,
            )
        )
        await asyncio.wait_for(b_reached_lock.wait(), timeout=5.0)

        assert not task_b.done()
        assert [r["question"]["id"] for r in cards.waiting_rows()] == [card_a_qid]

        # Release Tool A -> A finishes sending & bumps generation INSIDE slot_lock;
        # B then acquires slot_lock and aborts as stale WITHOUT touching or closing Card A!
        resume_card_a.set()
        res_a = await task_a
        res_b = await task_b
    finally:
        resume_card_a.set()
        pending = [t for t in (task_a, task_b) if t is not None and not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    assert res_a["status"] == "card_sent"
    assert res_b["status"] == "stale"
    assert [r["question"]["id"] for r in cards.waiting_rows()] == [res_a["card"].question_id]
    assert len(sent_frames) == 1
    assert sent_frames[0]["question"] is not None
    assert sent_frames[0]["question_id"] == res_a["card"].question_id


@pytest.mark.asyncio
async def test_r8_1_claimed_done_undo_requires_actual_rollback_record(env, monkeypatch) -> None:
    # 1. Recent forward write subtitleEnabled: False -> True (via="tool", live value True);
    # hallucinated undo claim MUST NOT be satisfied by the forward write -> emits no_record!
    assert env.prefs.save_global_conversation_settings_versioned(
        {"subtitleEnabled": True},
        audit_origin="user",
    ).success is True
    fwd_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )
    fwd_ts = datetime.fromisoformat(fwd_rec["created_at"].replace("Z", "+00:00")).timestamp()

    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "subtitleEnabled", "operation_kind": "undo"})
    env.mgr.proactive_callbacks.clear()
    out_hallucinated = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="撤销字幕设置",
        user_text="帮我撤销刚才的字幕设置",
        reply_text="已经帮你撤销字幕设置了",
        lang="zh",
        event_id="ev-r8-1-hallucinated-undo",
        conversation_id="conv-live-1",
        clock=lambda: fwd_ts + 5.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_hallucinated.action == "corrected"
    assert out_hallucinated.reason == "no_record"
    assert len(env.mgr.proactive_callbacks) == 1

    # 2. Once an actual rollback record (via="rollback", new_value=False) exists matching live value False,
    # the undo claim IS accepted silently as recent_ledger_match!
    assert env.prefs.save_global_conversation_settings_versioned(
        {"subtitleEnabled": False},
        audit_origin="user",
    ).success is True
    rb_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="rollback",
        old_value=True,
        new_value=False,
        reverts_change_id=fwd_rec["change_id"],
    )
    rb_ts = datetime.fromisoformat(rb_rec["created_at"].replace("Z", "+00:00")).timestamp()

    env.mgr.proactive_callbacks.clear()
    out_real_undo = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="撤销字幕设置",
        user_text="帮我撤销刚才的字幕设置",
        reply_text="已经帮你撤销字幕设置了",
        lang="zh",
        event_id="ev-r8-1-real-undo",
        conversation_id="conv-live-1",
        clock=lambda: rb_ts + 5.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_real_undo.action == ""
    assert out_real_undo.reason == "recent_ledger_match"
    assert env.mgr.proactive_callbacks == []


@pytest.mark.asyncio
async def test_r9_1_claimed_done_ui_language_reset_checks_raw_override(env, monkeypatch) -> None:
    # 1. Ledger has recent ui.language reset (new_value=None), panel override is "ja" -> MUST emit no_record!
    await env.prefs.asave_ui_language_override("ja")
    reset_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="ui.language",
        target_scope="global",
        risk="medium",
        via="tool",
        old_value="ja",
        new_value=None,
    )
    reset_ts = datetime.fromisoformat(reset_rec["created_at"].replace("Z", "+00:00")).timestamp()

    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "ui.language"})
    env.mgr.proactive_callbacks.clear()
    out_still_ja = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="把界面语言改成跟随系统默认",
        user_text="帮我把界面语言设为跟随系统默认",
        reply_text="已经改成跟随系统默认了",
        lang="zh",
        event_id="ev-r9-1-reset-but-ja",
        conversation_id="conv-live-1",
        clock=lambda: reset_ts + 5.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_still_ja.action == "corrected"
    assert out_still_ja.reason == "no_record"
    assert len(env.mgr.proactive_callbacks) == 1

    # 2. Panel override is actually None -> matches ledger new_value=None silently!
    await env.prefs.asave_ui_language_override(None)
    env.mgr.proactive_callbacks.clear()
    out_genuinely_reset = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="把界面语言改成跟随系统默认",
        user_text="帮我把界面语言设为跟随系统默认",
        reply_text="已经改成跟随系统默认了",
        lang="zh",
        event_id="ev-r9-1-reset-ok",
        conversation_id="conv-live-1",
        clock=lambda: reset_ts + 6.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_genuinely_reset.action == ""
    assert out_genuinely_reset.reason == "recent_ledger_match"
    assert env.mgr.proactive_callbacks == []

    # 3. Ledger has recent ui.language explicit "ja" (new_value="ja"), panel override is None -> MUST emit no_record!
    ja_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="ui.language",
        target_scope="global",
        risk="medium",
        via="tool",
        old_value=None,
        new_value="ja",
    )
    ja_ts = datetime.fromisoformat(ja_rec["created_at"].replace("Z", "+00:00")).timestamp()

    env.mgr.proactive_callbacks.clear()
    out_explicit_but_none = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="把界面语言改成日语",
        user_text="帮我把界面语言改成日语",
        reply_text="已经把界面语言改成日语了",
        lang="zh",
        event_id="ev-r9-1-ja-but-none",
        conversation_id="conv-live-1",
        clock=lambda: ja_ts + 5.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_explicit_but_none.action == "corrected"
    assert out_explicit_but_none.reason == "no_record"
    assert len(env.mgr.proactive_callbacks) == 1

    # 4. Boolean-only fallback ledger (no latest_recent_applied_change) fails closed for undo claims!
    class _BoolOnlyLedger:
        async def has_recent_applied_change(self, *_args: Any, **_kwargs: Any) -> bool:
            return True

    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "subtitleEnabled", "operation_kind": "undo"})
    env.mgr.proactive_callbacks.clear()
    out_bool_undo = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="撤销字幕设置",
        user_text="帮我撤销刚才的字幕设置",
        reply_text="已经帮你撤销字幕设置了",
        lang="zh",
        event_id="ev-r9-1-bool-ledger-undo",
        conversation_id="conv-live-1",
        ledger=_BoolOnlyLedger(),  # type: ignore[arg-type]
        config_manager=env.cm,
    )
    assert out_bool_undo.action == "corrected"
    assert out_bool_undo.reason == "no_record"
    assert len(env.mgr.proactive_callbacks) == 1


@pytest.mark.asyncio
async def test_r10_1_claimed_done_restore_default_vs_undo_and_explicit_reset(env, monkeypatch) -> None:
    from config.prompts.prompts_self_settings import SELF_SETTINGS_EXTRACTOR_SYSTEM_PROMPT
    from main_logic.self_settings.registry import PROACTIVE_PRESETS

    # Regex claim matchers are retired in favor of structured operation_kind from the lookup extractor LLM.
    assert not hasattr(ss_turn_check, "_UNDO_CLAIM_RE")
    assert not hasattr(ss_turn_check, "_STRICT_UNDO_CLAIM_RE")
    assert not hasattr(ss_turn_check, "_RESTORE_DEFAULT_CLAIM_RE")
    assert "operation_kind" in SELF_SETTINGS_EXTRACTOR_SYSTEM_PROMPT
    assert "'restore_default'" in SELF_SETTINGS_EXTRACTOR_SYSTEM_PROMPT

    # Extractor normalizes explicit operation_kind, keeps omitted as non-explicit "set",
    # and rejects non-empty invalid operation_kind values for writable claimed_done checks.
    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "ui.language", "value": None, "operation_kind": "restore_default"})
    ext_restore = await extractor.extract_turn_check_lookup_intent(
        request="把界面语言恢复默认",
        raw_user_text="帮我把界面语言恢复默认",
        raw_reply_text="已经把界面语言恢复默认了",
        classify_claim_operation=True,
        config_manager=env.cm,
    )
    assert ext_restore.operation_kind == "restore_default"
    assert ext_restore.operation_kind_explicit is True

    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "ui.language", "value": None})
    ext_omitted = await extractor.extract_turn_check_lookup_intent(
        request="界面语言设置",
        raw_user_text="改成英语",
        raw_reply_text="已改成英语",
        classify_claim_operation=True,
        config_manager=env.cm,
    )
    assert ext_omitted.status == extractor.EXTRACTION_STATUS_MATCHED
    assert ext_omitted.operation_kind == "set"
    assert ext_omitted.operation_kind_explicit is False

    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "ui.language", "value": None, "operation_kind": "bogus"})
    ext_invalid = await extractor.extract_turn_check_lookup_intent(
        request="界面语言设置",
        raw_user_text="撤销语言修改",
        raw_reply_text="已经撤销了",
        classify_claim_operation=True,
        config_manager=env.cm,
    )
    assert ext_invalid.status == extractor.EXTRACTION_STATUS_UNAVAILABLE
    assert ext_invalid.reason == "invalid_operation_kind"

    # Non-writable exact canonical key keeps its 0-LLM fast path in claimed_done even if LLM fails.
    async def _boom_llm(**_kwargs: Any) -> Any:
        raise RuntimeError("recognition llm timeout")

    with monkeypatch.context() as patch:
        patch.setattr(extractor, "_call_extractor_llm", _boom_llm)
        env.mgr.proactive_callbacks.clear()
        out_exact_denied = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="proactiveVisionEnabled",
            user_text="关掉隐私模式",
            reply_text="已经帮你关掉隐私模式了",
            lang="zh",
            event_id="ev-r10-1-exact-denied-zero-llm",
            conversation_id="conv-live-1",
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_exact_denied.action == "corrected"
    assert out_exact_denied.reason == "claimed_not_writable"
    assert out_exact_denied.model_calls == 0
    assert len(env.mgr.proactive_callbacks) == 1

    # Writable exact canonical key with a pending confirmation card still emits still_waiting
    # even when the classification LLM call fails with a network/timeout error.
    waiting_card = cards.create_card(
        character_name="Lan",
        lang="zh",
        setting_key="autoMemoryRecallEnabled",
        risk="medium",
        via="turn_check",
        target_name="",
        target_value=False,
        old_value=True,
        restarts_session=False,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "autoMemoryRecallEnabled", "before": "on", "after": "off"}],
        short_summary="autoMemoryRecallEnabled: on -> off",
    )

    async def _failed_llm(**_kwargs: Any) -> Any:
        return None, "llm_call_failed", False, ""

    try:
        with monkeypatch.context() as patch:
            patch.setattr(extractor, "_call_extractor_llm", _failed_llm)
            env.mgr.proactive_callbacks.clear()
            out_exact_waiting = await ss_turn_check.handle_self_settings_turn_check(
                character_name="Lan",
                verdict="claimed_done",
                task="autoMemoryRecallEnabled",
                user_text="关掉记忆自动召回",
                reply_text="已经帮你关掉记忆自动召回了",
                lang="zh",
                event_id="ev-r10-1-exact-waiting-on-llm-fail",
                conversation_id="conv-live-1",
                ledger=env.ledger,
                config_manager=env.cm,
            )
        assert out_exact_waiting.action == "corrected"
        assert out_exact_waiting.reason == "still_waiting"
        assert out_exact_waiting.setting_key == "autoMemoryRecallEnabled"
        assert len(env.mgr.proactive_callbacks) == 1
    finally:
        cards.withdraw_for_setting("Lan", "autoMemoryRecallEnabled")

    # 1. ui.language via="tool" new_value=None + live None + operation_kind="restore_default" -> recent_ledger_match;
    #    and via="rollback" new_value=None + live None + operation_kind="restore_default" -> recent_ledger_match.
    await env.prefs.asave_ui_language_override(None)
    ui_tool_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="ui.language",
        target_scope="global",
        risk="medium",
        via="tool",
        old_value="ja",
        new_value=None,
    )
    ui_tool_ts = datetime.fromisoformat(ui_tool_rec["created_at"].replace("Z", "+00:00")).timestamp()
    _mock_extractor_llm(
        monkeypatch,
        {"action": "get", "key": "ui.language", "value": None, "operation_kind": "restore_default"},
    )
    env.mgr.proactive_callbacks.clear()
    out_ui_tool = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="把界面语言恢复默认",
        user_text="帮我把界面语言恢复默认",
        reply_text="已经把界面语言恢复默认了",
        lang="zh",
        event_id="ev-r10-1-ui-tool-reset",
        conversation_id="conv-live-1",
        clock=lambda: ui_tool_ts + 5.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_ui_tool.action == ""
    assert out_ui_tool.reason == "recent_ledger_match"
    assert env.mgr.proactive_callbacks == []

    ui_rb_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="ui.language",
        target_scope="global",
        risk="medium",
        via="rollback",
        old_value="ja",
        new_value=None,
    )
    ui_rb_ts = datetime.fromisoformat(ui_rb_rec["created_at"].replace("Z", "+00:00")).timestamp()
    out_ui_rb = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="把界面语言恢复默认",
        user_text="帮我把界面语言恢复默认",
        reply_text="已经把界面语言恢复默认了",
        lang="zh",
        event_id="ev-r10-1-ui-rb-reset",
        conversation_id="conv-live-1",
        clock=lambda: ui_rb_ts + 5.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_ui_rb.action == ""
    assert out_ui_rb.reason == "recent_ledger_match"

    # 2. character.persona_preset via="card" new_value=None + live None + "Restore the default personality preset"
    #    -> recent_ledger_match.
    orig_read_val = service.read_current_setting_value
    presets = service.list_persona_presets(lang="zh-CN")
    assert presets
    preset_a_id = str(presets[0]["preset_id"])

    async def _fake_read_preset_none(spec: Any, character_name: str, *, session_manager: Any = None) -> tuple[bool, Any]:
        if spec.key == "character.persona_preset":
            return True, None
        return await orig_read_val(spec, character_name, session_manager=session_manager)

    preset_reset_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="character.persona_preset",
        target_scope="character:Lan",
        risk="persona",
        via="card",
        old_value=preset_a_id,
        new_value=None,
    )
    preset_reset_ts = datetime.fromisoformat(preset_reset_rec["created_at"].replace("Z", "+00:00")).timestamp()
    with monkeypatch.context() as patch:
        patch.setattr(service, "read_current_setting_value", _fake_read_preset_none)
        _mock_extractor_llm(
            patch,
            {"action": "get", "key": "character.persona_preset", "value": None, "operation_kind": "restore_default"},
        )
        env.mgr.proactive_callbacks.clear()
        out_preset_reset = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="Restore the default personality preset",
            user_text="Restore the default personality preset",
            reply_text="I have restored the default personality preset.",
            lang="en",
            event_id="ev-r10-1-preset-card-reset",
            conversation_id="conv-live-1",
            clock=lambda: preset_reset_ts + 5.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_preset_reset.action == ""
    assert out_preset_reset.reason == "recent_ledger_match"
    assert env.mgr.proactive_callbacks == []

    # 3. subtitleEnabled (bool default False) & proactive.mode (default "normal") via="tool" -> recent_ledger_match.
    assert env.prefs.save_global_conversation_settings_versioned(
        {"subtitleEnabled": False, **PROACTIVE_PRESETS["normal"]},
        audit_origin="user",
    ).success is True
    sub_def_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=True,
        new_value=False,
    )
    sub_def_ts = datetime.fromisoformat(sub_def_rec["created_at"].replace("Z", "+00:00")).timestamp()
    _mock_extractor_llm(
        monkeypatch,
        {"action": "get", "key": "subtitleEnabled", "value": None, "operation_kind": "restore_default"},
    )
    env.mgr.proactive_callbacks.clear()
    out_sub_def = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="把字幕恢复默认",
        user_text="帮我把字幕恢复默认",
        reply_text="已经把字幕恢复默认了",
        lang="zh",
        event_id="ev-r10-1-sub-default",
        conversation_id="conv-live-1",
        clock=lambda: sub_def_ts + 5.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_sub_def.action == ""
    assert out_sub_def.reason == "recent_ledger_match"

    pm_def_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="proactive.mode",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=dict(PROACTIVE_PRESETS["off"]),
        new_value=dict(PROACTIVE_PRESETS["normal"]),
    )
    pm_def_ts = datetime.fromisoformat(pm_def_rec["created_at"].replace("Z", "+00:00")).timestamp()
    _mock_extractor_llm(
        monkeypatch,
        {"action": "get", "key": "proactive.mode", "value": None, "operation_kind": "restore_default"},
    )
    out_pm_def = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="把主动搭话模式恢复默认",
        user_text="帮我把主动搭话模式恢复默认",
        reply_text="已经把主动搭话模式恢复默认了",
        lang="zh",
        event_id="ev-r10-1-proactive-default",
        conversation_id="conv-live-1",
        clock=lambda: pm_def_ts + 5.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_pm_def.action == ""
    assert out_pm_def.reason == "recent_ledger_match"

    # 4. ui.language recently wrote "ja" + live "ja" + extractor value: None + follow-system / restore-default claim
    #    -> ALL MUST return no_record!
    await env.prefs.asave_ui_language_override("ja")
    ui_ja_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="ui.language",
        target_scope="global",
        risk="medium",
        via="tool",
        old_value=None,
        new_value="ja",
    )
    ui_ja_ts = datetime.fromisoformat(ui_ja_rec["created_at"].replace("Z", "+00:00")).timestamp()
    _mock_extractor_llm(
        monkeypatch,
        {"action": "get", "key": "ui.language", "value": None, "operation_kind": "restore_default"},
    )
    for idx, (u_text, r_text, lang_code) in enumerate(
        (
            ("Follow the system default language", "The interface now follows the system default.", "en"),
            ("把界面语言设成跟随系统默认", "界面语言现在跟随系统默认了。", "zh"),
            ("把界面语言恢复默认", "已经把界面语言恢复默认了。", "zh"),
        )
    ):
        env.mgr.proactive_callbacks.clear()
        out_false_reset = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task=u_text,
            user_text=u_text,
            reply_text=r_text,
            lang=lang_code,
            event_id=f"ev-r10-1-ui-false-reset-{idx}",
            conversation_id="conv-live-1",
            clock=lambda: ui_ja_ts + 5.0 + idx,
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert out_false_reset.action == "corrected"
        assert out_false_reset.reason == "no_record"
        assert len(env.mgr.proactive_callbacks) == 1

    # 5. character.persona_preset recently wrote non-default preset + live still that preset + value: None
    #    + "Restore the default personality preset" -> MUST return no_record!
    async def _fake_read_preset_a(spec: Any, character_name: str, *, session_manager: Any = None) -> tuple[bool, Any]:
        if spec.key == "character.persona_preset":
            return True, preset_a_id
        return await orig_read_val(spec, character_name, session_manager=session_manager)

    preset_a_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="character.persona_preset",
        target_scope="character:Lan",
        risk="persona",
        via="card",
        old_value=None,
        new_value=preset_a_id,
    )
    preset_a_ts = datetime.fromisoformat(preset_a_rec["created_at"].replace("Z", "+00:00")).timestamp()
    with monkeypatch.context() as patch:
        patch.setattr(service, "read_current_setting_value", _fake_read_preset_a)
        _mock_extractor_llm(
            patch,
            {"action": "get", "key": "character.persona_preset", "value": None, "operation_kind": "restore_default"},
        )
        env.mgr.proactive_callbacks.clear()
        out_preset_false = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="Restore the default personality preset",
            user_text="Restore the default personality preset",
            reply_text="Done, restored the default personality preset.",
            lang="en",
            event_id="ev-r10-1-preset-false-reset",
            conversation_id="conv-live-1",
            clock=lambda: preset_a_ts + 5.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert out_preset_false.action == "corrected"
        assert out_preset_false.reason == "no_record"
        assert len(env.mgr.proactive_callbacks) == 1

        # 6. Anti-regression: ordinary non-default confirmation without target value (value: None)
        #    MUST preserve recent_ledger_match for both ui.language="ja" and non-default persona_preset!
        _mock_extractor_llm(
            patch,
            {"action": "get", "key": "character.persona_preset", "value": None, "operation_kind": "set"},
        )
        env.mgr.proactive_callbacks.clear()
        out_preset_plain = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="人设预设改好了吗",
            user_text="人设预设改好了吗",
            reply_text="已经改好啦",
            lang="zh",
            event_id="ev-r10-1-preset-plain-ok",
            conversation_id="conv-live-1",
            clock=lambda: preset_a_ts + 6.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert out_preset_plain.action == ""
        assert out_preset_plain.reason == "recent_ledger_match"
        assert env.mgr.proactive_callbacks == []

    _mock_extractor_llm(monkeypatch, {"action": "get", "key": "ui.language", "value": None})
    env.mgr.proactive_callbacks.clear()
    out_ui_plain = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="界面语言改好了吗",
        user_text="界面语言改好了吗",
        reply_text="已经改好啦",
        lang="zh",
        event_id="ev-r10-1-ui-plain-ok",
        conversation_id="conv-live-1",
        clock=lambda: ui_ja_ts + 10.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_ui_plain.action == ""
    assert out_ui_plain.reason == "recent_ledger_match"
    assert env.mgr.proactive_callbacks == []

    # 7. Nested strict undo ("撤销刚才恢复默认的操作" / "Undo restoring the default personality preset")
    #    AND setting with no default (character.voice_id + "把音色恢复默认") still require via=="rollback"!
    await env.prefs.asave_ui_language_override(None)
    ui_tool_rec2 = await env.ledger.record_change(
        character_name="Lan",
        setting_key="ui.language",
        target_scope="global",
        risk="medium",
        via="tool",
        old_value="ja",
        new_value=None,
    )
    ui_tool_ts2 = datetime.fromisoformat(ui_tool_rec2["created_at"].replace("Z", "+00:00")).timestamp()
    _mock_extractor_llm(
        monkeypatch,
        {"action": "get", "key": "ui.language", "value": None, "operation_kind": "undo"},
    )
    env.mgr.proactive_callbacks.clear()
    out_nested_zh = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="撤销刚才恢复默认的操作",
        user_text="撤销刚才恢复默认的操作",
        reply_text="已经撤销刚才恢复默认的操作了",
        lang="zh",
        event_id="ev-r10-1-nested-undo-zh",
        conversation_id="conv-live-1",
        clock=lambda: ui_tool_ts2 + 5.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_nested_zh.action == "corrected"
    assert out_nested_zh.reason == "no_record"

    preset_reset_rec2 = await env.ledger.record_change(
        character_name="Lan",
        setting_key="character.persona_preset",
        target_scope="character:Lan",
        risk="persona",
        via="card",
        old_value=preset_a_id,
        new_value=None,
    )
    preset_reset_ts2 = datetime.fromisoformat(preset_reset_rec2["created_at"].replace("Z", "+00:00")).timestamp()
    with monkeypatch.context() as patch:
        patch.setattr(service, "read_current_setting_value", _fake_read_preset_none)
        _mock_extractor_llm(
            patch,
            {"action": "get", "key": "character.persona_preset", "value": None, "operation_kind": "restore_default"},
        )
        env.mgr.proactive_callbacks.clear()
        out_restore_en_ok = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="Restore the default personality preset",
            user_text="Restore the default personality preset",
            reply_text="I restored the default personality preset.",
            lang="en",
            event_id="ev-r10-1-nested-restore-en-ok",
            conversation_id="conv-live-1",
            clock=lambda: preset_reset_ts2 + 5.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert out_restore_en_ok.action == ""
        assert out_restore_en_ok.reason == "recent_ledger_match"
        assert env.mgr.proactive_callbacks == []

        _mock_extractor_llm(
            patch,
            {"action": "get", "key": "character.persona_preset", "value": None, "operation_kind": "undo"},
        )
        out_nested_en = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="Undo restoring the default personality preset",
            user_text="Undo restoring the default personality preset",
            reply_text="I undid restoring the default personality preset.",
            lang="en",
            event_id="ev-r10-1-nested-undo-en",
            conversation_id="conv-live-1",
            clock=lambda: preset_reset_ts2 + 8.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_nested_en.action == "corrected"
    assert out_nested_en.reason == "no_record"

    # character.voice_id has NO canonical default -> "把音色恢复默认" still requires via=="rollback" (rejects via="tool")!
    async def _fake_read_voice(spec: Any, character_name: str, *, session_manager: Any = None) -> tuple[bool, Any]:
        if spec.key == "character.voice_id":
            return True, "Puck"
        return await orig_read_val(spec, character_name, session_manager=session_manager)

    voice_tool_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="character.voice_id",
        target_scope="character:Lan",
        risk="medium",
        via="tool",
        old_value="Leda",
        new_value="Puck",
    )
    voice_tool_ts = datetime.fromisoformat(voice_tool_rec["created_at"].replace("Z", "+00:00")).timestamp()
    with monkeypatch.context() as patch:
        patch.setattr(service, "read_current_setting_value", _fake_read_voice)
        _mock_extractor_llm(
            patch,
            {"action": "get", "key": "character.voice_id", "value": None, "operation_kind": "restore_default"},
        )
        out_voice_def = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="把音色恢复默认",
            user_text="帮我把音色恢复默认",
            reply_text="已经把音色恢复默认了",
            lang="zh",
            event_id="ev-r10-1-voice-no-default",
            conversation_id="conv-live-1",
            clock=lambda: voice_tool_ts + 5.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_voice_def.action == "corrected"
    assert out_voice_def.reason == "no_record"

    # 8. Extractor returns explicit default token ("default" / "系统默认") when live ui.language is "ja" -> no_record!
    await env.prefs.asave_ui_language_override("ja")
    ui_ja_rec2 = await env.ledger.record_change(
        character_name="Lan",
        setting_key="ui.language",
        target_scope="global",
        risk="medium",
        via="tool",
        old_value=None,
        new_value="ja",
    )
    ui_ja_ts2 = datetime.fromisoformat(ui_ja_rec2["created_at"].replace("Z", "+00:00")).timestamp()
    for idx, token in enumerate(("default", "系统默认")):
        _mock_extractor_llm(monkeypatch, {"action": "get", "key": "ui.language", "value": token})
        env.mgr.proactive_callbacks.clear()
        out_token = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="界面语言设置",
            user_text="界面语言改好了吗",
            reply_text="已经改好啦",
            lang="zh",
            event_id=f"ev-r10-1-explicit-token-{idx}",
            conversation_id="conv-live-1",
            clock=lambda: ui_ja_ts2 + 5.0 + idx,
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert out_token.action == "corrected"
        assert out_token.reason == "no_record"
        assert len(env.mgr.proactive_callbacks) == 1


@pytest.mark.asyncio
async def test_r11_1_panel_save_invalidates_pending_turn_check_sidecar(env, monkeypatch) -> None:
    import utils.config_manager as cm_mod
    from utils import screenshot_store
    from utils.turn_check import TurnVerdict

    monkeypatch.setattr(cm_mod, "get_config_manager", lambda: env.cm)

    # 1. Codex scenario: disk starts at proactiveChatInterval=120; in-flight promised sidecar
    #    (planning to set 60) is extracting while the panel saves 30 -> sidecar MUST abort as
    #    stale with 0 notices, and disk MUST remain 30!
    assert env.prefs.save_global_conversation_settings_versioned(
        {"proactiveChatInterval": 120},
        audit_origin="user",
    ).success is True

    async def _extract_while_panel_saves_30(**kwargs: Any):
        res = env.prefs.save_global_conversation_settings_versioned(
            {"proactiveChatInterval": 30},
            audit_origin="user",
        )
        assert res.success is True
        return (
            {"action": "set", "key": "proactiveChatInterval", "value": 60, "user_requested_this_change": True},
            "",
            False,
            str(kwargs.get("raw_user_text") or "").strip(),
        )

    with monkeypatch.context() as patch:
        patch.setattr(extractor, "_call_extractor_llm", _extract_while_panel_saves_30)
        env.mgr.passive_callbacks.clear()
        env.mgr.proactive_callbacks.clear()
        out_panel = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="promised",
            task="把主动搭话间隔改成60分钟",
            user_text="帮我把主动搭话间隔改成60分钟",
            reply_text="好，这就改成60分钟",
            lang="zh",
            event_id="ev-r11-1-panel-30",
            conversation_id="conv-live-1",
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_panel.aborted_stale is True
    assert out_panel.reason == "stale"
    assert env.mgr.passive_callbacks == []
    assert env.mgr.proactive_callbacks == []
    snap1 = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap1.settings["proactiveChatInterval"] == 30

    # 2. Same scenario on NekoPower-OFF run_local_self_settings_turn_check: panel saves 30
    #    during Stage-1 judge_turn_with_llm -> MUST abort as stale and keep 30!
    assert env.prefs.save_global_conversation_settings_versioned(
        {"proactiveChatInterval": 120},
        audit_origin="user",
    ).success is True

    async def _judge_while_panel_saves_30(*_args: Any, **_kwargs: Any) -> TurnVerdict:
        res = env.prefs.save_global_conversation_settings_versioned(
            {"proactiveChatInterval": 30},
            audit_origin="user",
        )
        assert res.success is True
        return TurnVerdict(
            kind="promised",
            task="把主动搭话间隔改成60分钟",
            model_calls=1,
            scope="settings",
            raw_scope="settings",
        )

    with monkeypatch.context() as patch:
        patch.setattr(ss_turn_check, "judge_turn_with_llm", _judge_while_panel_saves_30)
        _mock_extractor_llm(
            patch,
            {"action": "set", "key": "proactiveChatInterval", "value": 60, "user_requested_this_change": True},
        )
        out_local = await ss_turn_check.run_local_self_settings_turn_check(
            character_name="Lan",
            user_text="帮我把主动搭话间隔改成60分钟",
            reply_text="好，这就改成60分钟",
            lang="zh",
            conversation_id="conv-live-1",
            llm=object(),
            session_manager_getter=lambda name: env.managers.get(name),
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_local.aborted_stale is True
    assert out_local.reason == "stale"
    snap2 = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap2.settings["proactiveChatInterval"] == 30

    # 3. Panel explicitly re-saves the SAME value (30 -> 30, changed=False, audit_origin="user"):
    #    still bumps generation and aborts older in-flight sidecar (60), keeping 30!
    async def _extract_while_panel_resaves_30(**kwargs: Any):
        res = env.prefs.save_global_conversation_settings_versioned(
            {"proactiveChatInterval": 30},
            audit_origin="user",
        )
        assert res.success is True
        return (
            {"action": "set", "key": "proactiveChatInterval", "value": 60, "user_requested_this_change": True},
            "",
            False,
            str(kwargs.get("raw_user_text") or "").strip(),
        )

    with monkeypatch.context() as patch:
        patch.setattr(extractor, "_call_extractor_llm", _extract_while_panel_resaves_30)
        out_resave = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="promised",
            task="把主动搭话间隔改成60分钟",
            user_text="帮我把主动搭话间隔改成60分钟",
            reply_text="好，这就改成60分钟",
            lang="zh",
            event_id="ev-r11-1-panel-resave-30",
            conversation_id="conv-live-1",
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_resave.aborted_stale is True
    assert out_resave.reason == "stale"
    snap3 = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap3.settings["proactiveChatInterval"] == 30

    # 4a. Panel saves ui.language ("ja") during extraction -> old promised ui.language="en" aborts
    #     as stale WITHOUT emitting a stale confirmation card!
    await env.prefs.asave_ui_language_override(None)

    async def _extract_while_panel_saves_ui_lang(**kwargs: Any):
        assert await env.prefs.asave_ui_language_override("ja") is True
        return (
            {"action": "set", "key": "ui.language", "value": "en", "user_requested_this_change": True},
            "",
            False,
            str(kwargs.get("raw_user_text") or "").strip(),
        )

    with monkeypatch.context() as patch:
        patch.setattr(extractor, "_call_extractor_llm", _extract_while_panel_saves_ui_lang)
        out_ui = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="promised",
            task="把界面语言改成英文",
            user_text="帮我把界面语言改成英文",
            reply_text="好，这就改英文",
            lang="zh",
            event_id="ev-r11-1-panel-ui-lang",
            conversation_id="conv-live-1",
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_ui.aborted_stale is True
    assert out_ui.reason == "stale"
    assert cards.waiting_rows() == []
    assert await env.prefs.aload_ui_language_override() == "ja"

    # 4b. Panel toggles screenshot.local_save_enabled (True) during extraction -> old promised
    #     toggle (False) aborts as stale and does NOT overwrite the panel toggle!
    screenshot_store.set_local_save_enabled(False)

    async def _extract_while_panel_toggles_screenshot(**kwargs: Any):
        screenshot_store.set_local_save_enabled(True)
        return (
            {"action": "set", "key": "screenshot.local_save_enabled", "value": False, "user_requested_this_change": True},
            "",
            False,
            str(kwargs.get("raw_user_text") or "").strip(),
        )

    with monkeypatch.context() as patch:
        patch.setattr(extractor, "_call_extractor_llm", _extract_while_panel_toggles_screenshot)
        out_shot = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="promised",
            task="关闭截图本地保存",
            user_text="帮我关掉截图本地保存",
            reply_text="好的这就关",
            lang="zh",
            event_id="ev-r11-1-panel-screenshot",
            conversation_id="conv-live-1",
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_shot.aborted_stale is True
    assert out_shot.reason == "stale"
    assert screenshot_store.is_local_save_enabled() is True

    # 5. Negative check: conflicted/failed save (wrong expected_revision) MUST NOT bump generation;
    #    and system no-op save (changed=False, audit_origin="system") MUST NOT bump generation!
    snap_now = await env.prefs.aload_global_conversation_settings_snapshot()
    gen_before_conflict = service.get_settings_write_generation("Lan")
    conflict_res = env.prefs.save_global_conversation_settings_versioned(
        {"proactiveChatInterval": 45},
        expected_revision=snap_now.revision + 999,
        audit_origin="user",
    )
    assert conflict_res.success is False
    assert conflict_res.conflict is True
    assert service.get_settings_write_generation("Lan") == gen_before_conflict

    sys_noop_res = env.prefs.save_global_conversation_settings_versioned(
        {"proactiveChatInterval": 30},
        audit_origin="system",
    )
    assert sys_noop_res.success is True
    assert service.get_settings_write_generation("Lan") == gen_before_conflict


@pytest.mark.asyncio
async def test_r12_1_concurrent_sidecar_promises_preserve_originating_turn_ordering(
    env, monkeypatch
) -> None:
    # 1. Codex P2 scenario: T1 (1000.0 -> 60) and T2 (1002.0 -> 30) share gen0;
    #    T1 commits first -> T2 is NOT aborted and commits 30.
    env.prefs.save_global_conversation_settings_versioned(
        {"proactiveChatInterval": 120},
        audit_origin="baseline",
    )
    gen0 = service.get_settings_write_generation("Lan")

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatInterval", "value": 60, "user_requested_this_change": True},
    )
    out_t1 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-t1-first",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把主动搭话间隔改成 60 秒",
            "user_text": "帮我把主动搭话间隔改成 60 秒",
            "reply_text": "好的我这就改成 60 秒",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 1000.0,
            "settings_write_generation": gen0,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 1005.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_t1 is not None
    assert out_t1.aborted_stale is False
    assert out_t1.action == "applied"
    assert service.get_settings_write_generation("Lan") == gen0
    assert (await env.prefs.aload_global_conversation_settings_snapshot()).settings["proactiveChatInterval"] == 60

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatInterval", "value": 30, "user_requested_this_change": True},
    )
    out_t2 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-t2-second",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把主动搭话间隔改成 30 秒",
            "user_text": "帮我把主动搭话间隔改成 30 秒",
            "reply_text": "好的我这就改成 30 秒",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 1002.0,
            "settings_write_generation": gen0,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 1006.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_t2 is not None
    assert out_t2.aborted_stale is False
    assert out_t2.action == "applied"
    assert (await env.prefs.aload_global_conversation_settings_snapshot()).settings["proactiveChatInterval"] == 30

    # 2. Reverse order: T2 (1002.0 -> 30) commits first, then older T1 (1000.0 -> 60)
    #    is intercepted by the originating-turn watermark as stale and disk stays 30.
    env.prefs.save_global_conversation_settings_versioned(
        {"proactiveChatInterval": 120},
        audit_origin="user",
    )
    gen1 = service.get_settings_write_generation("Lan")

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatInterval", "value": 30, "user_requested_this_change": True},
    )
    out_rev_t2 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-rev-t2",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把主动搭话间隔改成 30 秒",
            "user_text": "帮我把主动搭话间隔改成 30 秒",
            "reply_text": "好的我这就改成 30 秒",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 1002.0,
            "settings_write_generation": gen1,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 1007.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_rev_t2 is not None
    assert out_rev_t2.action == "applied"

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatInterval", "value": 60, "user_requested_this_change": True},
    )
    out_rev_t1 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-rev-t1",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把主动搭话间隔改成 60 秒",
            "user_text": "帮我把主动搭话间隔改成 60 秒",
            "reply_text": "好的我这就改成 60 秒",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 1000.0,
            "settings_write_generation": gen1,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 1008.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_rev_t1 is not None
    assert out_rev_t1.aborted_stale is True
    assert out_rev_t1.reason == "stale"
    assert (await env.prefs.aload_global_conversation_settings_snapshot()).settings["proactiveChatInterval"] == 30

    # 3a. Concurrent CAS overlap (distinct target values): T2 pauses right after reading rev N
    #     while T1 writes 60 (rev N+1); resuming T2 retries cleanly under lock and writes 30 (NOT drifted!).
    env.prefs.save_global_conversation_settings_versioned(
        {"proactiveChatInterval": 120},
        audit_origin="user",
    )
    gen2 = service.get_settings_write_generation("Lan")
    env.mgr.proactive_callbacks.clear()

    orig_read_state = service._read_current_setting_state
    t2_read_done = asyncio.Event()
    resume_t2 = asyncio.Event()
    pause_first_read = [True]

    async def _pausing_read_state(spec: Any, character_name: str, *, session_manager: Any = None):
        state = await orig_read_state(spec, character_name, session_manager=session_manager)
        if pause_first_read[0] and spec.key == "proactiveChatInterval":
            pause_first_read[0] = False
            t2_read_done.set()
            await asyncio.wait_for(resume_t2.wait(), timeout=5.0)
        return state

    def _route_extract(kwargs: dict[str, Any]):
        raw_user = str(kwargs.get("raw_user_text") or "").strip()
        target = 30 if "30" in raw_user else 60
        return (
            {"action": "set", "key": "proactiveChatInterval", "value": target, "user_requested_this_change": True},
            "",
            False,
            raw_user,
        )

    with monkeypatch.context() as patch:
        patch.setattr(service, "_read_current_setting_state", _pausing_read_state)
        _mock_extractor_llm(patch, _route_extract)
        t2_task = asyncio.create_task(
            ss_turn_check.handle_self_settings_turn_check_event(
                {
                    "event_id": "ev-r12-1-cas-t2",
                    "lanlan_name": "Lan",
                    "verdict": "promised",
                    "task": "把主动搭话间隔改成 30 秒",
                    "user_text": "帮我把主动搭话间隔改成 30 秒",
                    "reply_text": "好的改成 30 秒",
                    "lang": "zh",
                    "conversation_id": "conv-live-1",
                    "created_at": 1002.0,
                    "settings_write_generation": gen2,
                },
                session_manager_getter=lambda name: env.managers.get(name),
                clock=lambda: 1009.0,
                ledger=env.ledger,
                config_manager=env.cm,
            )
        )
        try:
            await asyncio.wait_for(t2_read_done.wait(), timeout=5.0)
            out_cas_t1 = await ss_turn_check.handle_self_settings_turn_check_event(
                {
                    "event_id": "ev-r12-1-cas-t1",
                    "lanlan_name": "Lan",
                    "verdict": "promised",
                    "task": "把主动搭话间隔改成 60 秒",
                    "user_text": "帮我把主动搭话间隔改成 60 秒",
                    "reply_text": "好的改成 60 秒",
                    "lang": "zh",
                    "conversation_id": "conv-live-1",
                    "created_at": 1000.0,
                    "settings_write_generation": gen2,
                },
                session_manager_getter=lambda name: env.managers.get(name),
                clock=lambda: 1009.0,
                ledger=env.ledger,
                config_manager=env.cm,
            )
            assert out_cas_t1 is not None
            assert out_cas_t1.action == "applied"
            resume_t2.set()
            out_cas_t2 = await asyncio.wait_for(t2_task, timeout=5.0)
        finally:
            resume_t2.set()
            if not t2_task.done():
                t2_task.cancel()
                await asyncio.gather(t2_task, return_exceptions=True)

    assert out_cas_t2 is not None
    assert out_cas_t2.aborted_stale is False
    assert out_cas_t2.action == "applied"
    assert out_cas_t2.reason == "applied"
    assert env.mgr.proactive_callbacks == []
    assert (await env.prefs.aload_global_conversation_settings_snapshot()).settings["proactiveChatInterval"] == 30

    # 3b. Concurrent CAS overlap (same target value=30): T2 converges to unchanged with 0 error notices.
    env.prefs.save_global_conversation_settings_versioned(
        {"proactiveChatInterval": 120},
        audit_origin="user",
    )
    gen3 = service.get_settings_write_generation("Lan")
    env.mgr.proactive_callbacks.clear()
    t2_read_done_same = asyncio.Event()
    resume_t2_same = asyncio.Event()
    pause_same_read = [True]

    async def _pausing_read_same(spec: Any, character_name: str, *, session_manager: Any = None):
        state = await orig_read_state(spec, character_name, session_manager=session_manager)
        if pause_same_read[0] and spec.key == "proactiveChatInterval":
            pause_same_read[0] = False
            t2_read_done_same.set()
            await asyncio.wait_for(resume_t2_same.wait(), timeout=5.0)
        return state

    with monkeypatch.context() as patch:
        patch.setattr(service, "_read_current_setting_state", _pausing_read_same)
        _mock_extractor_llm(
            patch,
            {"action": "set", "key": "proactiveChatInterval", "value": 30, "user_requested_this_change": True},
        )
        t2_same_task = asyncio.create_task(
            ss_turn_check.handle_self_settings_turn_check_event(
                {
                    "event_id": "ev-r12-1-cas-same-t2",
                    "lanlan_name": "Lan",
                    "verdict": "promised",
                    "task": "把主动搭话间隔改成 30 秒",
                    "user_text": "帮我把主动搭话间隔改成 30 秒",
                    "reply_text": "好的改成 30 秒",
                    "lang": "zh",
                    "conversation_id": "conv-live-1",
                    "created_at": 1002.0,
                    "settings_write_generation": gen3,
                },
                session_manager_getter=lambda name: env.managers.get(name),
                clock=lambda: 1010.0,
                ledger=env.ledger,
                config_manager=env.cm,
            )
        )
        try:
            await asyncio.wait_for(t2_read_done_same.wait(), timeout=5.0)
            out_same_t1 = await ss_turn_check.handle_self_settings_turn_check_event(
                {
                    "event_id": "ev-r12-1-cas-same-t1",
                    "lanlan_name": "Lan",
                    "verdict": "promised",
                    "task": "把主动搭话间隔改成 30 秒",
                    "user_text": "帮我把主动搭话间隔改成 30 秒",
                    "reply_text": "好的改成 30 秒",
                    "lang": "zh",
                    "conversation_id": "conv-live-1",
                    "created_at": 1000.0,
                    "settings_write_generation": gen3,
                },
                session_manager_getter=lambda name: env.managers.get(name),
                clock=lambda: 1010.0,
                ledger=env.ledger,
                config_manager=env.cm,
            )
            assert out_same_t1 is not None
            assert out_same_t1.action == "applied"
            resume_t2_same.set()
            out_same_t2 = await asyncio.wait_for(t2_same_task, timeout=5.0)
        finally:
            resume_t2_same.set()
            if not t2_same_task.done():
                t2_same_task.cancel()
                await asyncio.gather(t2_same_task, return_exceptions=True)

    assert out_same_t2 is not None
    assert out_same_t2.aborted_stale is False
    assert out_same_t2.action == ""
    assert out_same_t2.reason == "unchanged"
    assert env.mgr.proactive_callbacks == []

    # 4. Unrelated setting concurrency: T1 writes proactiveChatInterval=60;
    #    concurrent T2 writes subtitleEnabled=True and succeeds.
    env.prefs.save_global_conversation_settings_versioned(
        {"proactiveChatInterval": 120, "subtitleEnabled": False},
        audit_origin="user",
    )
    gen4 = service.get_settings_write_generation("Lan")

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatInterval", "value": 60, "user_requested_this_change": True},
    )
    out_u1 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-unrel-1",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把主动搭话间隔改成 60 秒",
            "user_text": "帮我把主动搭话间隔改成 60 秒",
            "reply_text": "好的",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 1000.0,
            "settings_write_generation": gen4,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 1011.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_u1 is not None
    assert out_u1.action == "applied"

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True},
    )
    out_u2 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-unrel-2",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "打开字幕",
            "user_text": "帮我打开字幕",
            "reply_text": "好的",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 1002.0,
            "settings_write_generation": gen4,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 1012.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_u2 is not None
    assert out_u2.aborted_stale is False
    assert out_u2.action == "applied"
    snap4 = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap4.settings["proactiveChatInterval"] == 60
    assert snap4.settings["subtitleEnabled"] is True

    # 5. MEDIUM concurrent card emission (character.voice_id):
    #    5a) T1 emits Card 1 ("Puck") -> newer T2 ("Leda") replaces Card 1 with Card 2.
    #    5b) Reverse: T2 ("Leda") emits Card 2 -> older T1 ("Puck") aborts as stale, Card 2 stays.
    #    5c) User approving Card 2 (via=="turn_check") STILL bumps authoritative settings_write_generation!
    chars = await env.cm.aload_characters()
    catgirls = chars.setdefault(service._CHARACTER_CATGIRL_KEY, {})
    catgirls.setdefault("Lan", {})
    await env.cm.asave_characters(chars)

    fake_catalog = {
        "Puck": {"display_name": "Puck"},
        "Leda": {"display_name": "Leda"},
    }

    async def _fake_collect_voices(_cm: Any) -> dict[str, dict[str, Any]]:
        return dict(fake_catalog)

    monkeypatch.setattr(service, "_collect_available_voices", _fake_collect_voices)
    monkeypatch.setattr(env.cm, "validate_voice_id", lambda vid: vid in fake_catalog)

    cards.reset_for_tests()
    gen5 = service.get_settings_write_generation("Lan")

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "character.voice_id", "value": "Puck", "user_requested_this_change": True},
    )
    out_c1 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-card-1",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把音色换成 Puck",
            "user_text": "帮我换成 Puck 音色",
            "reply_text": "好的这就换 Puck",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 1000.0,
            "settings_write_generation": gen5,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 1013.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_c1 is not None
    assert out_c1.action == "card_sent"
    assert service.get_settings_write_generation("Lan") == gen5
    rows_c1 = cards.waiting_rows()
    assert len(rows_c1) == 1
    card_1 = cards.get_card(rows_c1[0]["task_id"])
    assert card_1 is not None
    assert card_1.target_value == "Puck"

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "character.voice_id", "value": "Leda", "user_requested_this_change": True},
    )
    out_c2 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-card-2",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把音色换成 Leda",
            "user_text": "帮我换成 Leda 音色",
            "reply_text": "好的这就换 Leda",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 1002.0,
            "settings_write_generation": gen5,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 1014.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_c2 is not None
    assert out_c2.aborted_stale is False
    assert out_c2.action == "card_sent"
    rows_c2 = cards.waiting_rows()
    assert len(rows_c2) == 1
    card_2_first = cards.get_card(rows_c2[0]["task_id"])
    assert card_2_first is not None
    assert card_2_first.target_value == "Leda"
    assert card_2_first.question_id != card_1.question_id

    # 5b: Reverse card order — T2 emits Card 2 first, older T1 aborts as stale and Card 2 stays.
    cards.reset_for_tests()
    service.bump_settings_write_generation("Lan", scope="character")
    gen5b = service.get_settings_write_generation("Lan")

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "character.voice_id", "value": "Leda", "user_requested_this_change": True},
    )
    out_rev_c2 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-rev-card-2",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把音色换成 Leda",
            "user_text": "帮我换成 Leda 音色",
            "reply_text": "好的这就换 Leda",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 1012.0,
            "settings_write_generation": gen5b,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 1015.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_rev_c2 is not None
    assert out_rev_c2.action == "card_sent"
    rows_rev = cards.waiting_rows()
    assert len(rows_rev) == 1
    card_2 = cards.get_card(rows_rev[0]["task_id"])
    assert card_2 is not None
    assert card_2.via == "turn_check"
    assert card_2.target_value == "Leda"

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "character.voice_id", "value": "Puck", "user_requested_this_change": True},
    )
    out_rev_c1 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-rev-card-1",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把音色换成 Puck",
            "user_text": "帮我换成 Puck 音色",
            "reply_text": "好的这就换 Puck",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 1010.0,
            "settings_write_generation": gen5b,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 1016.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_rev_c1 is not None
    assert out_rev_c1.aborted_stale is True
    assert out_rev_c1.reason == "stale"
    assert len(cards.waiting_rows()) == 1
    assert cards.get_card(cards.waiting_rows()[0]["task_id"]).question_id == card_2.question_id

    # 5c: User approves Card 2 -> authoritative generation MUST advance even though card.via == "turn_check".
    gen_before_approve = service.get_settings_write_generation("Lan")
    approve_res = await service.apply_approved_card(
        card_2,
        session_manager=env.managers,
        ledger=env.ledger,
    )
    assert approve_res["success"] is True
    assert service.get_settings_write_generation("Lan") > gen_before_approve

    # 6. Authoritative writes (via="tool" and panel save) unconditionally abort in-flight T2.
    env.prefs.save_global_conversation_settings_versioned(
        {"proactiveChatInterval": 120},
        audit_origin="user",
    )
    gen6a = service.get_settings_write_generation("Lan")

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatInterval", "value": 60, "user_requested_this_change": True},
    )
    out_6a_t1 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-auth-tool-t1",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把主动搭话间隔改成 60 秒",
            "user_text": "帮我把主动搭话间隔改成 60 秒",
            "reply_text": "好的",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 1020.0,
            "settings_write_generation": gen6a,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 1025.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_6a_t1 is not None
    assert out_6a_t1.action == "applied"
    assert service.get_settings_write_generation("Lan") == gen6a

    tool_auth = await service.handle_self_settings_action(
        character_name="Lan",
        lang="zh",
        action="set",
        request="把主动搭话间隔改成 90 秒",
        raw_user_text="把主动搭话间隔改成 90 秒",
        via="tool",
        session_manager=env.managers,
        ledger=env.ledger,
        pre_extracted=extractor.ExtractedIntent(
            action="set",
            key="proactiveChatInterval",
            value=90,
            user_requested_this_change=True,
            confidence=1.0,
        ),
    )
    assert tool_auth["status"] == "applied"
    assert service.get_settings_write_generation("Lan") > gen6a

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatInterval", "value": 30, "user_requested_this_change": True},
    )
    out_6a_t2 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-auth-tool-t2",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把主动搭话间隔改成 30 秒",
            "user_text": "帮我把主动搭话间隔改成 30 秒",
            "reply_text": "好的",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 1022.0,
            "settings_write_generation": gen6a,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 1026.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_6a_t2 is not None
    assert out_6a_t2.aborted_stale is True
    assert out_6a_t2.reason == "stale"
    assert (await env.prefs.aload_global_conversation_settings_snapshot()).settings["proactiveChatInterval"] == 90

    # 6b: Panel save also unconditionally aborts in-flight T2.
    gen6b = service.get_settings_write_generation("Lan")
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatInterval", "value": 60, "user_requested_this_change": True},
    )
    out_6b_t1 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-auth-panel-t1",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把主动搭话间隔改成 60 秒",
            "user_text": "帮我把主动搭话间隔改成 60 秒",
            "reply_text": "好的",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 1030.0,
            "settings_write_generation": gen6b,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 1035.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_6b_t1 is not None
    assert out_6b_t1.action == "applied"

    panel_res = env.prefs.save_global_conversation_settings_versioned(
        {"proactiveChatInterval": 45},
        audit_origin="user",
    )
    assert panel_res.success is True
    assert service.get_settings_write_generation("Lan") > gen6b

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatInterval", "value": 30, "user_requested_this_change": True},
    )
    out_6b_t2 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-auth-panel-t2",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把主动搭话间隔改成 30 秒",
            "user_text": "帮我把主动搭话间隔改成 30 秒",
            "reply_text": "好的",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 1032.0,
            "settings_write_generation": gen6b,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 1036.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_6b_t2 is not None
    assert out_6b_t2.aborted_stale is True
    assert out_6b_t2.reason == "stale"
    assert (await env.prefs.aload_global_conversation_settings_snapshot()).settings["proactiveChatInterval"] == 45

    # 7. After newer sidecar T2 writes subtitleEnabled, older unable & claimed_done
    #    on subtitleEnabled silently abort as stale with 0 proactive notices.
    env.prefs.save_global_conversation_settings_versioned(
        {"subtitleEnabled": False},
        audit_origin="user",
    )
    env.mgr.proactive_callbacks.clear()
    gen7 = service.get_settings_write_generation("Lan")

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True},
    )
    out_7_newer = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-newer-sub",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "打开字幕",
            "user_text": "帮我打开字幕",
            "reply_text": "好的打开字幕",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 2002.0,
            "settings_write_generation": gen7,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 2005.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_7_newer is not None
    assert out_7_newer.action == "applied"
    assert service.get_settings_write_generation("Lan") == gen7

    _mock_extractor_llm(
        monkeypatch,
        {"action": "get", "key": "subtitleEnabled"},
    )
    out_7_unable = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-older-unable",
            "lanlan_name": "Lan",
            "verdict": "unable",
            "task": "打开字幕",
            "user_text": "帮我打开字幕",
            "reply_text": "我做不到",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 2000.0,
            "settings_write_generation": gen7,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 2006.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_7_unable is not None
    assert out_7_unable.aborted_stale is True
    assert out_7_unable.reason == "stale"
    assert out_7_unable.action == ""
    assert env.mgr.proactive_callbacks == []

    out_7_claimed = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-older-claimed",
            "lanlan_name": "Lan",
            "verdict": "claimed_done",
            "task": "打开字幕",
            "user_text": "帮我打开字幕",
            "reply_text": "已经帮你打开了",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 2000.0,
            "settings_write_generation": gen7,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 2007.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_7_claimed is not None
    assert out_7_claimed.aborted_stale is True
    assert out_7_claimed.reason == "stale"
    assert out_7_claimed.action == ""
    assert env.mgr.proactive_callbacks == []

    # 8. Unrelated character's character-scoped authoritative write MUST NOT invalidate
    #    global ("__global__") sidecar watermarks on Lan.
    env.prefs.save_global_conversation_settings_versioned(
        {"proactiveChatInterval": 120},
        audit_origin="user",
    )
    gen8 = service.get_settings_write_generation("Lan")

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatInterval", "value": 30, "user_requested_this_change": True},
    )
    out_8_t2 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-char-iso-t2",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把主动搭话间隔改成 30 秒",
            "user_text": "帮我把主动搭话间隔改成 30 秒",
            "reply_text": "好的我这就改成 30 秒",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 3002.0,
            "settings_write_generation": gen8,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 3005.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_8_t2 is not None
    assert out_8_t2.action == "applied"
    assert (await env.prefs.aload_global_conversation_settings_snapshot()).settings["proactiveChatInterval"] == 30

    # Character-scoped authoritative bump on unrelated character NekoB advances the global
    # aggregate get_settings_write_generation(None) without bumping Lan's generation or
    # invalidating global sidecar watermarks.
    service.bump_settings_write_generation("NekoB", scope="character:NekoB")
    assert service.get_settings_write_generation("Lan") == gen8
    assert service.get_settings_write_generation(None) > gen8
    assert service.is_turn_check_superseded_by_order(
        "Lan",
        setting_key="proactiveChatInterval",
        order=(3000.0, 0),
    ) is True

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatInterval", "value": 60, "user_requested_this_change": True},
    )
    out_8_t1 = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r12-1-char-iso-t1",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把主动搭话间隔改成 60 秒",
            "user_text": "帮我把主动搭话间隔改成 60 秒",
            "reply_text": "好的我这就改成 60 秒",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 3000.0,
            "settings_write_generation": gen8,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 3006.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_8_t1 is not None
    assert out_8_t1.aborted_stale is True
    assert out_8_t1.reason == "stale"
    assert (await env.prefs.aload_global_conversation_settings_snapshot()).settings["proactiveChatInterval"] == 30


@pytest.mark.asyncio
async def test_r13_1_coderabbit_round12_minor_fixes(env, monkeypatch) -> None:
    from main_logic.self_settings.registry import PROACTIVE_PRESETS, infer_proactive_mode
    from utils import config_manager as cm_mod, screenshot_store

    monkeypatch.setattr(cm_mod, "get_config_manager", lambda: env.cm)

    # 1. Two-phase ledger generation contract: a failed begin (nothing written) keeps
    #    generation unchanged, while a failed finalize (disk changed, left in_progress for
    #    startup reconciliation) or a failed ui.language compensation advances generation.
    env.prefs.save_global_conversation_settings_versioned(
        {"subtitleEnabled": False},
        audit_origin="baseline",
    )

    async def _fail_ledger_call(*_args: Any, **_kwargs: Any):
        raise RuntimeError("boom_ledger")

    # 1a. Conversation begin_change fails before write -> disk stays False, generation unchanged.
    gen_1a = service.get_settings_write_generation("Lan")
    with monkeypatch.context() as patch:
        patch.setattr(env.ledger, "begin_change", _fail_ledger_call)
        res_1a = await service.handle_self_settings_action(
            character_name="Lan",
            lang="zh",
            action="set",
            request="打开字幕",
            raw_user_text="帮我打开字幕",
            via="tool",
            session_manager=env.managers,
            ledger=env.ledger,
            pre_extracted=extractor.ExtractedIntent(
                action="set",
                key="subtitleEnabled",
                value=True,
                user_requested_this_change=True,
                confidence=1.0,
            ),
        )
    assert res_1a["status"] == "failed"
    assert service.get_settings_write_generation("Lan") == gen_1a
    assert (await env.prefs.aload_global_conversation_settings_snapshot()).settings["subtitleEnabled"] is False

    # 1b. Conversation finalize_change fails after write -> disk is True, generation MUST advance.
    gen_1b = service.get_settings_write_generation("Lan")
    with monkeypatch.context() as patch:
        patch.setattr(env.ledger, "finalize_change", _fail_ledger_call)
        res_1b = await service.handle_self_settings_action(
            character_name="Lan",
            lang="zh",
            action="set",
            request="打开字幕",
            raw_user_text="帮我打开字幕",
            via="tool",
            session_manager=env.managers,
            ledger=env.ledger,
            pre_extracted=extractor.ExtractedIntent(
                action="set",
                key="subtitleEnabled",
                value=True,
                user_requested_this_change=True,
                confidence=1.0,
            ),
        )
    assert res_1b["status"] == "failed"
    assert (await env.prefs.aload_global_conversation_settings_snapshot()).settings["subtitleEnabled"] is True
    assert service.get_settings_write_generation("Lan") == gen_1b + 1
    pending_1b = await env.ledger.list_pending_reconciliation(exclude_owner_id="next-proc")
    assert len(pending_1b) == 1
    assert await env.ledger.abort_in_progress_change(pending_1b[0]["change_id"]) is True
    env.prefs.save_global_conversation_settings_versioned({"subtitleEnabled": False}, audit_origin="baseline")

    # 1c. Screenshot finalize_change fails after write -> disk is True, generation MUST advance.
    screenshot_store.set_local_save_enabled(False)
    gen_1c = service.get_settings_write_generation("Lan")
    with monkeypatch.context() as patch:
        patch.setattr(env.ledger, "finalize_change", _fail_ledger_call)
        res_1c = await service.handle_self_settings_action(
            character_name="Lan",
            lang="zh",
            action="set",
            request="开启本地保存截图",
            raw_user_text="帮我开启本地保存截图",
            via="tool",
            session_manager=env.managers,
            ledger=env.ledger,
            pre_extracted=extractor.ExtractedIntent(
                action="set",
                key="screenshot.local_save_enabled",
                value=True,
                user_requested_this_change=True,
                confidence=1.0,
            ),
        )
    assert res_1c["status"] == "failed"
    assert screenshot_store.is_local_save_enabled() is True
    assert service.get_settings_write_generation("Lan") == gen_1c + 1
    pending_1c = await env.ledger.list_pending_reconciliation(exclude_owner_id="next-proc")
    assert len(pending_1c) == 1
    assert await env.ledger.abort_in_progress_change(pending_1c[0]["change_id"]) is True
    screenshot_store.set_local_save_enabled(False)

    # 1d. UI language finalize_change fails after write -> disk is "ja", generation MUST advance.
    await env.prefs.asave_ui_language_override(None)
    gen_1d = service.get_settings_write_generation("Lan")
    ui_spec = service.resolve_setting_spec("ui.language")
    assert ui_spec is not None
    with monkeypatch.context() as patch:
        patch.setattr(env.ledger, "finalize_change", _fail_ledger_call)
        res_1d = await service._apply_setting_mutation(
            ui_spec,
            "ja",
            character_name="Lan",
            lang="zh",
            via="card",
            session_manager=env.managers,
            ledger=env.ledger,
        )
    assert res_1d["success"] is False
    assert await env.prefs.aload_ui_language_override() == "ja"
    assert service.get_settings_write_generation("Lan") == gen_1d + 1
    pending_1d = await env.ledger.list_pending_reconciliation(exclude_owner_id="next-proc")
    assert len(pending_1d) == 1
    assert await env.ledger.abort_in_progress_change(pending_1d[0]["change_id"]) is True
    await env.prefs.asave_ui_language_override(None)

    # 2. Watermark checks pass resolved proactive.mode target ("off"):
    #    a newer sidecar writing proactiveChatInterval does NOT mark earlier
    #    proactive.mode="off" unable/claimed_done as stale, while writing
    #    proactiveChatEnabled DOES mark them as stale.
    env.prefs.save_global_conversation_settings_versioned(
        {**PROACTIVE_PRESETS["normal"], "proactiveChatInterval": 120},
        audit_origin="user",
    )
    gen2 = service.get_settings_write_generation("Lan")

    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatInterval", "value": 60, "user_requested_this_change": True},
    )
    out_2_interval = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r13-1-interval-newer",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "把主动搭话间隔改成 60 秒",
            "user_text": "帮我把主动搭话间隔改成 60 秒",
            "reply_text": "好的改成 60 秒",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 2002.0,
            "settings_write_generation": gen2,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 2005.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_2_interval is not None
    assert out_2_interval.action == "applied"
    assert service.get_settings_write_generation("Lan") == gen2

    _mock_extractor_llm(
        monkeypatch,
        {"action": "get", "key": "proactive.mode", "value": "off"},
    )
    env.mgr.proactive_callbacks.clear()
    out_2_unable_ok = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r13-1-off-unable-not-stale",
            "lanlan_name": "Lan",
            "verdict": "unable",
            "task": "关闭主动搭话",
            "user_text": "帮我关闭主动搭话",
            "reply_text": "我关不了主动搭话",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 2000.0,
            "settings_write_generation": gen2,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 2006.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_2_unable_ok is not None
    assert out_2_unable_ok.aborted_stale is False
    assert out_2_unable_ok.reason == "can_do"

    out_2_claimed_ok = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r13-1-off-claimed-not-stale",
            "lanlan_name": "Lan",
            "verdict": "claimed_done",
            "task": "关闭主动搭话",
            "user_text": "帮我关闭主动搭话",
            "reply_text": "已经关掉主动搭话了",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 2000.0,
            "settings_write_generation": gen2,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 2007.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_2_claimed_ok is not None
    assert out_2_claimed_ok.aborted_stale is False
    assert out_2_claimed_ok.reason == "no_record"

    # Now a newer sidecar modifies proactiveChatEnabled (which overlaps PROACTIVE_PRESETS["off"]).
    _mock_extractor_llm(
        monkeypatch,
        {"action": "set", "key": "proactiveChatEnabled", "value": False, "user_requested_this_change": True},
    )
    out_2_toggle = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r13-1-toggle-newer",
            "lanlan_name": "Lan",
            "verdict": "promised",
            "task": "关闭主动文字搭话",
            "user_text": "帮我关闭主动文字搭话",
            "reply_text": "好的已关闭",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 2004.0,
            "settings_write_generation": gen2,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 2008.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_2_toggle is not None
    assert out_2_toggle.action == "applied"

    _mock_extractor_llm(
        monkeypatch,
        {"action": "get", "key": "proactive.mode", "value": "off"},
    )
    env.mgr.proactive_callbacks.clear()
    out_2_unable_stale = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r13-1-off-unable-stale",
            "lanlan_name": "Lan",
            "verdict": "unable",
            "task": "关闭主动搭话",
            "user_text": "帮我关闭主动搭话",
            "reply_text": "我关不了主动搭话",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 2000.0,
            "settings_write_generation": gen2,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 2009.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_2_unable_stale is not None
    assert out_2_unable_stale.aborted_stale is True
    assert out_2_unable_stale.reason == "stale"

    out_2_claimed_stale = await ss_turn_check.handle_self_settings_turn_check_event(
        {
            "event_id": "ev-r13-1-off-claimed-stale",
            "lanlan_name": "Lan",
            "verdict": "claimed_done",
            "task": "关闭主动搭话",
            "user_text": "帮我关闭主动搭话",
            "reply_text": "已经关掉主动搭话了",
            "lang": "zh",
            "conversation_id": "conv-live-1",
            "created_at": 2000.0,
            "settings_write_generation": gen2,
        },
        session_manager_getter=lambda name: env.managers.get(name),
        clock=lambda: 2010.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_2_claimed_stale is not None
    assert out_2_claimed_stale.aborted_stale is True
    assert out_2_claimed_stale.reason == "stale"
    assert env.mgr.proactive_callbacks == []

    # 3. Partial proactive.mode rollback verified field-by-field against a single live snapshot:
    #    normal -> off (records 10-field old_value dict) -> proactiveChatInterval=60 -> rollback off
    #    restores proactiveChatEnabled=True while keeping interval=60 (mode=="custom").
    env.prefs.save_global_conversation_settings_versioned(
        dict(PROACTIVE_PRESETS["normal"]),
        audit_origin="user",
    )
    off_res = await service.handle_self_settings_action(
        character_name="Lan",
        lang="zh",
        action="set",
        request="关闭主动搭话",
        raw_user_text="帮我关闭主动搭话",
        via="tool",
        session_manager=env.managers,
        ledger=env.ledger,
        pre_extracted=extractor.ExtractedIntent(
            action="set",
            key="proactive.mode",
            value="off",
            user_requested_this_change=True,
            confidence=1.0,
        ),
    )
    assert off_res["status"] == "applied"
    off_change_id = off_res["change"]["change_id"]
    assert isinstance(off_res["change"]["old_value"], dict)
    assert "proactiveChatInterval" not in off_res["change"]["old_value"]

    env.prefs.save_global_conversation_settings_versioned(
        {"proactiveChatInterval": 60},
        audit_origin="user",
    )
    rb_off = await service.rollback_change(
        off_change_id,
        lang="zh",
        session_manager=env.managers,
        ledger=env.ledger,
    )
    assert rb_off["success"] is True
    rb_change = rb_off["change"]
    assert isinstance(rb_change["new_value"], dict)
    assert rb_change["new_value"]["proactiveChatEnabled"] is True
    snap_after_rb = await env.prefs.aload_global_conversation_settings_snapshot()
    assert snap_after_rb.settings["proactiveChatEnabled"] is True
    assert snap_after_rb.settings["proactiveChatInterval"] == 60
    assert infer_proactive_mode(snap_after_rb.settings) == "custom"

    rb_ts = datetime.fromisoformat(rb_change["created_at"].replace("Z", "+00:00")).timestamp()
    _mock_extractor_llm(
        monkeypatch,
        {"action": "get", "key": "proactive.mode", "value": None, "operation_kind": "undo"},
    )
    env.mgr.proactive_callbacks.clear()
    out_3_match = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="撤销刚才关闭主动搭话",
        user_text="撤销刚才关闭主动搭话",
        reply_text="已经帮你撤销关闭主动搭话啦",
        lang="zh",
        event_id="ev-r13-1-partial-rb-match",
        conversation_id="conv-live-1",
        clock=lambda: rb_ts + 5.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_3_match.action == ""
    assert out_3_match.reason == "recent_ledger_match"
    assert env.mgr.proactive_callbacks == []

    # If live proactiveChatEnabled drifts back to False, field-by-field check MUST reject -> no_record!
    env.prefs.save_global_conversation_settings_versioned(
        {"proactiveChatEnabled": False},
        audit_origin="user",
    )
    out_3_drift = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="撤销刚才关闭主动搭话",
        user_text="撤销刚才关闭主动搭话",
        reply_text="已经帮你撤销关闭主动搭话啦",
        lang="zh",
        event_id="ev-r13-1-partial-rb-drift",
        conversation_id="conv-live-1",
        clock=lambda: rb_ts + 8.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_3_drift.action == "corrected"
    assert out_3_drift.reason == "no_record"
    assert len(env.mgr.proactive_callbacks) == 1

    # 4. Restore-default claim ALWAYS validates canonical default even when the
    #    extractor mistakenly outputs a non-default claimed_value matching disk/ledger.
    await env.prefs.asave_ui_language_override("ja")
    ui_ja_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="ui.language",
        target_scope="global",
        risk="medium",
        via="tool",
        old_value=None,
        new_value="ja",
    )
    ui_ja_ts = datetime.fromisoformat(ui_ja_rec["created_at"].replace("Z", "+00:00")).timestamp()
    _mock_extractor_llm(
        monkeypatch,
        {"action": "get", "key": "ui.language", "value": "ja", "operation_kind": "restore_default"},
    )
    env.mgr.proactive_callbacks.clear()
    out_4_restore_mis = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan",
        verdict="claimed_done",
        task="把界面语言从日语恢复成系统默认",
        user_text="把界面语言从日语恢复成系统默认",
        reply_text="已经把界面语言从日语恢复成系统默认了",
        lang="zh",
        event_id="ev-r13-1-restore-default-misextracted-ja",
        conversation_id="conv-live-1",
        clock=lambda: ui_ja_ts + 5.0,
        ledger=env.ledger,
        config_manager=env.cm,
    )
    assert out_4_restore_mis.action == "corrected"
    assert out_4_restore_mis.reason == "no_record"
    assert len(env.mgr.proactive_callbacks) == 1


@pytest.mark.asyncio
async def test_r14_1_round13_review_fixes(env, monkeypatch) -> None:
    from main_logic.self_settings.registry import PROACTIVE_PRESETS
    from utils import config_manager as cm_mod
    from utils.persona_presets import list_persona_presets

    monkeypatch.setattr(cm_mod, "get_config_manager", lambda: env.cm)

    # 1. Codex P2 (4784775297): unable branch validates non-voice requested target values.
    invalid_unable_cases = (
        ("proactiveChatInterval", 0, "把主动搭话间隔改成 0 秒", "0 秒太短了我改不了"),
        ("proactiveChatInterval", 99999, "把主动搭话间隔改成 99999 秒", "超过范围了我改不了"),
        ("character.persona_preset", "nonexistent_preset", "切换成不存在的人设", "没有这个人设预设"),
        ("ui.language", "klingon", "把界面语言改成克林贡语", "不支持克林贡语"),
    )
    for idx, (key, bad_val, user_text, reply_text) in enumerate(invalid_unable_cases):
        env.mgr.proactive_callbacks.clear()
        _mock_extractor_llm(monkeypatch, {"action": "get", "key": key, "value": bad_val})
        out_bad = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="unable",
            task=user_text,
            user_text=user_text,
            reply_text=reply_text,
            lang="zh",
            event_id=f"ev-r14-1-unable-bad-{idx}",
            conversation_id="conv-live-1",
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert out_bad.aborted_stale is False
        assert out_bad.action == ""
        assert out_bad.reason == "blocked_refusal_accepted"
        assert env.mgr.proactive_callbacks == []

    real_presets = list_persona_presets(lang="zh-CN")
    assert real_presets
    real_preset_id = str(real_presets[0]["preset_id"])

    valid_unable_cases = (
        ("proactiveChatInterval", 120, "把主动搭话间隔改成 120 秒", "我改不了主动搭话间隔"),
        ("proactiveChatInterval", None, "调整主动搭话间隔", "我改不了主动搭话间隔"),
        ("character.persona_preset", real_preset_id, f"切换成 {real_preset_id}", "我换不了人设预设"),
        ("ui.language", "ja", "把界面语言改成日语", "我改不了界面语言"),
    )
    for idx, (key, good_val, user_text, reply_text) in enumerate(valid_unable_cases):
        env.mgr.proactive_callbacks.clear()
        _mock_extractor_llm(monkeypatch, {"action": "get", "key": key, "value": good_val})
        out_ok = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="unable",
            task=user_text,
            user_text=user_text,
            reply_text=reply_text,
            lang="zh",
            event_id=f"ev-r14-1-unable-ok-{idx}",
            conversation_id="conv-live-1",
            ledger=env.ledger,
            config_manager=env.cm,
        )
        assert out_ok.aborted_stale is False
        assert out_ok.action == "corrected"
        assert out_ok.reason == "can_do"
        assert len(env.mgr.proactive_callbacks) == 1

    # 2. CodeRabbit Minor (4784814789): ui.language finalize failure after persist_hook
    #    synced a character with no prior explicit language keeps the write for startup
    #    reconciliation (no manual restore) and advances global generation by +1.
    chars = await env.cm.aload_characters()
    chars[service._CHARACTER_CURRENT_KEY] = "Lan"
    chars.setdefault(service._CHARACTER_CATGIRL_KEY, {}).setdefault("Lan", {})
    await env.cm.asave_characters(chars)
    await env.prefs.asave_ui_language_override(None)

    gen_before_ui = service.get_settings_write_generation("Lan")
    gen_after_forward: list[int] = []
    gen_at_ui_comp: list[int] = []
    orig_save_ui = service.asave_ui_language_override

    async def _fake_persist_ui_and_sync(target_val: Any) -> dict[str, Any]:
        ok = await orig_save_ui(target_val)
        assert ok is True
        gen_after_forward.append(service.get_settings_write_generation("Lan"))
        return {
            "success": True,
            "character_name": "Lan",
            "conversation_sync": {
                "success": True,
                "previous_language": None,
                "language": target_val,
            },
        }

    async def _spy_restore_ui(val: Any) -> bool:
        gen_at_ui_comp.append(service.get_settings_write_generation("Lan"))
        return await orig_save_ui(val)

    async def _fail_ledger_finalize(*_args: Any, **_kwargs: Any):
        raise RuntimeError("boom_ledger")

    ui_spec = service.resolve_setting_spec("ui.language")
    assert ui_spec is not None
    with monkeypatch.context() as patch:
        patch.setitem(service._HOST_HOOKS, "persist_ui_language_and_sync", _fake_persist_ui_and_sync)
        patch.setattr(service, "asave_ui_language_override", _spy_restore_ui)
        patch.setattr(env.ledger, "finalize_change", _fail_ledger_finalize)
        res_ui_fail = await service._apply_setting_mutation(
            ui_spec,
            "ja",
            character_name="Lan",
            lang="zh",
            via="card",
            session_manager=env.managers,
            ledger=env.ledger,
        )
    assert res_ui_fail["success"] is False
    assert await env.prefs.aload_ui_language_override() == "ja"
    assert gen_after_forward == [gen_before_ui]
    assert gen_at_ui_comp == []
    assert service.get_settings_write_generation("Lan") == gen_before_ui + 1
    pending_r14 = await env.ledger.list_pending_reconciliation(exclude_owner_id="next-proc")
    assert len(pending_r14) == 1
    assert await env.ledger.abort_in_progress_change(pending_r14[0]["change_id"]) is True
    await env.prefs.asave_ui_language_override(None)

    # 3. CodeRabbit Minor (4784814830): proactive.mode restore-default fallback when live read fails
    #    MUST reject a 10-key partial rollback dict (no_record) while accepting a full 12-key
    #    PROACTIVE_PRESETS["normal"] dict and named preset string "normal" (recent_ledger_match).
    async def _fail_proactive_snap(_character_name: str, *, session_manager: Any = None):
        return False, None, None

    async def _fail_read_val(_spec: Any, _character_name: str, *, session_manager: Any = None):
        return False, None

    # 3a. 10-key partial rollback dict (missing proactiveChatInterval & proactiveVisionInterval) -> no_record
    partial_10_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="proactive.mode",
        target_scope="global",
        risk="low",
        via="rollback",
        old_value="off",
        new_value={k: True for k in PROACTIVE_PRESETS["off"]},
    )
    partial_10_ts = datetime.fromisoformat(partial_10_rec["created_at"].replace("Z", "+00:00")).timestamp()
    with monkeypatch.context() as patch:
        patch.setattr(service, "read_current_proactive_mode_snapshot", _fail_proactive_snap)
        patch.setattr(service, "read_current_setting_value", _fail_read_val)
        _mock_extractor_llm(
            patch,
            {"action": "get", "key": "proactive.mode", "value": None, "operation_kind": "restore_default"},
        )
        env.mgr.proactive_callbacks.clear()
        out_partial = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="把主动搭话恢复默认",
            user_text="把主动搭话恢复默认",
            reply_text="已经把主动搭话恢复默认了",
            lang="zh",
            event_id="ev-r14-1-live-fail-partial-10",
            conversation_id="conv-live-1",
            clock=lambda: partial_10_ts + 5.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_partial.action == "corrected"
    assert out_partial.reason == "no_record"
    assert len(env.mgr.proactive_callbacks) == 1

    # 3b. Full 12-key PROACTIVE_PRESETS["normal"] dict -> recent_ledger_match
    full_12_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="proactive.mode",
        target_scope="global",
        risk="low",
        via="rollback",
        old_value="off",
        new_value=dict(PROACTIVE_PRESETS["normal"]),
    )
    full_12_ts = datetime.fromisoformat(full_12_rec["created_at"].replace("Z", "+00:00")).timestamp()
    with monkeypatch.context() as patch:
        patch.setattr(service, "read_current_proactive_mode_snapshot", _fail_proactive_snap)
        patch.setattr(service, "read_current_setting_value", _fail_read_val)
        _mock_extractor_llm(
            patch,
            {"action": "get", "key": "proactive.mode", "value": None, "operation_kind": "restore_default"},
        )
        env.mgr.proactive_callbacks.clear()
        out_full = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="把主动搭话恢复默认",
            user_text="把主动搭话恢复默认",
            reply_text="已经把主动搭话恢复默认了",
            lang="zh",
            event_id="ev-r14-1-live-fail-full-12",
            conversation_id="conv-live-1",
            clock=lambda: full_12_ts + 5.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_full.action == ""
    assert out_full.reason == "recent_ledger_match"
    assert env.mgr.proactive_callbacks == []

    # 3c. Named preset string "normal" -> recent_ledger_match
    str_normal_rec = await env.ledger.record_change(
        character_name="Lan",
        setting_key="proactive.mode",
        target_scope="global",
        risk="low",
        via="tool",
        old_value="off",
        new_value="normal",
    )
    str_normal_ts = datetime.fromisoformat(str_normal_rec["created_at"].replace("Z", "+00:00")).timestamp()
    with monkeypatch.context() as patch:
        patch.setattr(service, "read_current_proactive_mode_snapshot", _fail_proactive_snap)
        patch.setattr(service, "read_current_setting_value", _fail_read_val)
        _mock_extractor_llm(
            patch,
            {"action": "get", "key": "proactive.mode", "value": None, "operation_kind": "restore_default"},
        )
        env.mgr.proactive_callbacks.clear()
        out_str = await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan",
            verdict="claimed_done",
            task="把主动搭话恢复默认",
            user_text="把主动搭话恢复默认",
            reply_text="已经把主动搭话恢复默认了",
            lang="zh",
            event_id="ev-r14-1-live-fail-str-normal",
            conversation_id="conv-live-1",
            clock=lambda: str_normal_ts + 5.0,
            ledger=env.ledger,
            config_manager=env.cm,
        )
    assert out_str.action == ""
    assert out_str.reason == "recent_ledger_match"
    assert env.mgr.proactive_callbacks == []


@pytest.mark.asyncio
async def test_r15_1_cross_server_local_turn_check_lifecycle_and_tool_card_preemption(
    env, monkeypatch
) -> None:
    from unittest.mock import AsyncMock

    from main_logic import cross_server
    from utils import config_manager as cm_mod

    monkeypatch.setattr(cm_mod, "get_config_manager", lambda: env.cm)

    # 1. cross_server (NekoPower OFF) lifecycle:
    #    1a) turn end -> renew session MUST NOT cancel the in-flight local check;
    #    1b) turn end -> session end MUST NOT cancel the in-flight local check;
    #    1c) session end with cut_off_mid_turn MUST start the local check.
    calls: list[dict[str, Any]] = []
    cancelled: list[int] = []
    completed: list[int] = []
    started_events: list[asyncio.Event] = []
    release_events: list[asyncio.Event] = []
    done_events: list[asyncio.Event] = []

    async def _spy_local_turn_check(
        character_name: str,
        *,
        user_text: str,
        reply_text: str,
        conversation_id: str | None = None,
        language: str | None = None,
        source_message_ref: str | None = None,
        initial_write_generation: int | None = None,
        **_kwargs: Any,
    ) -> None:
        del source_message_ref
        idx = len(calls)
        calls.append({
            "idx": idx,
            "lanlan_name": character_name,
            "user_text": user_text,
            "reply_text": reply_text,
            "language": language,
            "conversation_id": conversation_id,
            "initial_write_generation": initial_write_generation,
        })
        started_events[idx].set()
        try:
            await asyncio.wait_for(release_events[idx].wait(), timeout=5.0)
            completed.append(idx)
        except asyncio.CancelledError:
            cancelled.append(idx)
            raise
        finally:
            done_events[idx].set()

    for _ in range(3):
        started_events.append(asyncio.Event())
        release_events.append(asyncio.Event())
        done_events.append(asyncio.Event())

    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    # Starting the local check must not raise: the turn-end handler only logs
    # an exception at debug level, so a failure there is otherwise invisible.
    turn_check_failures: list[str] = []
    real_debug = cross_server.logger.debug

    def _record_turn_check_failure(msg: Any, *args: Any, **kwargs: Any) -> None:
        if "轮次核对请求失败" in str(msg):
            turn_check_failures.append(str(msg))
        real_debug(msg, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(cross_server, "_post_memory_server", AsyncMock(return_value=(True, "", {})))
        patch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))
        patch.setattr(cross_server, "_run_local_self_settings_turn_check", _spy_local_turn_check)
        patch.setattr(cross_server.logger, "debug", _record_turn_check_failure)

        connector = asyncio.create_task(
            cross_server.run_sync_connector(
                queue,
                "Lan",
                config={"bullet": False},
                user_language_provider=lambda: "zh",
                agent_enabled_provider=lambda: False,
                conversation_id_provider=lambda: "conv-live-1",
            )
        )
        try:
            loop = asyncio.get_running_loop()

            # 1a: turn end -> renew session must NOT cancel the running local check.
            queue.put_nowait({"type": "user", "data": {"data": "帮我打开悬浮字幕", "input_type": "transcript"}})
            queue.put_nowait({"type": "json", "data": {"type": "assistant_response", "text": "好的我这就帮你打开悬浮字幕", "isNewMessage": True}})
            queue.put_nowait({"type": "system", "data": "turn end"})
            await asyncio.wait_for(started_events[0].wait(), timeout=5.0)

            queue.put_nowait({"type": "system", "data": "renew session"})
            flush_after_renew = loop.create_future()
            queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": flush_after_renew})
            await asyncio.wait_for(flush_after_renew, timeout=5.0)
            assert cancelled == []
            release_events[0].set()
            await asyncio.wait_for(done_events[0].wait(), timeout=5.0)
            assert completed == [0]

            # 1b: turn end -> session end must NOT cancel the running local check.
            queue.put_nowait({"type": "user", "data": {"data": "帮我关闭悬浮字幕", "input_type": "transcript"}})
            queue.put_nowait({"type": "json", "data": {"type": "assistant_response", "text": "好的我这就帮你关闭悬浮字幕", "isNewMessage": True}})
            queue.put_nowait({"type": "system", "data": "turn end"})
            await asyncio.wait_for(started_events[1].wait(), timeout=5.0)

            settle_1 = loop.create_future()
            queue.put_nowait({"type": "system", "data": "session end", "_memory_settlement_done": settle_1})
            await asyncio.wait_for(settle_1, timeout=5.0)
            assert cancelled == []
            release_events[1].set()
            await asyncio.wait_for(done_events[1].wait(), timeout=5.0)
            assert completed == [0, 1]

            # 1c: session end hitting cut_off_mid_turn (no preceding turn end) starts local check.
            queue.put_nowait({"type": "user", "data": {"data": "帮我把主动搭话间隔改成 30 秒", "input_type": "transcript"}})
            queue.put_nowait({"type": "json", "data": {"type": "assistant_response", "text": "好的我这就改成 30 秒", "isNewMessage": True}})
            settle_2 = loop.create_future()
            queue.put_nowait({"type": "system", "data": "session end", "_memory_settlement_done": settle_2})
            await asyncio.wait_for(started_events[2].wait(), timeout=5.0)
            release_events[2].set()
            await asyncio.wait_for(done_events[2].wait(), timeout=5.0)
            await asyncio.wait_for(settle_2, timeout=5.0)
            assert cancelled == []
            assert completed == [0, 1, 2]
            assert "30 秒" in calls[2]["user_text"]
            assert turn_check_failures == []
        finally:
            for ev in release_events:
                ev.set()
            connector.cancel()
            await asyncio.gather(connector, return_exceptions=True)

    # 2. service._emit_confirmation_card preemption:
    #    authoritative main-dialogue via="tool" carrying abort_if_stale MUST create
    #    its card outside slot_lock and preempt an in-flight sidecar card mid-send.
    fake_catalog = {
        "Puck": {"display_name": "Puck"},
        "Leda": {"display_name": "Leda"},
    }

    async def _fake_collect_voices(_cm: Any) -> dict[str, dict[str, Any]]:
        return dict(fake_catalog)

    monkeypatch.setattr(service, "_collect_available_voices", _fake_collect_voices)
    monkeypatch.setattr(env.cm, "validate_voice_id", lambda vid: vid in fake_catalog)

    cards.reset_for_tests()
    _, seed_card = cards.create_card(
        character_name="Lan",
        lang="zh",
        setting_key="character.voice_id",
        risk="medium",
        via="tool",
        target_name="Lan",
        target_value="OldVoice",
        old_value="",
        restarts_session=True,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "character.voice_id", "before": "", "after": "OldVoice"}],
        short_summary="seed",
    )

    sidecar_paused_on_close = asyncio.Event()
    resume_sidecar = asyncio.Event()
    sent_frames: list[dict[str, Any]] = []

    class _PreemptWS:
        async def send_json(self, frame: dict[str, Any]) -> None:
            sent_frames.append(copy.deepcopy(frame))
            if (
                frame.get("question") is None
                and frame.get("question_id") == seed_card.question_id
                and not sidecar_paused_on_close.is_set()
            ):
                sidecar_paused_on_close.set()
                await asyncio.wait_for(resume_sidecar.wait(), timeout=5.0)

    ws = _PreemptWS()
    env.mgr.websocket = ws

    sidecar_task = asyncio.create_task(
        service.handle_self_settings_action(
            character_name="Lan",
            lang="zh",
            action="set",
            request="把音色换成 Puck",
            raw_user_text="帮我换成 Puck 音色",
            via="turn_check",
            websocket=ws,
            session_manager=env.managers,
            ledger=env.ledger,
            abort_if_stale=lambda: False,
            turn_check_order=(1000.0, 1),
            pre_extracted=extractor.ExtractedIntent(
                action="set",
                key="character.voice_id",
                value="Puck",
                user_requested_this_change=True,
                confidence=1.0,
            ),
        )
    )
    tool_task: asyncio.Task[dict[str, Any]] | None = None
    try:
        await asyncio.wait_for(sidecar_paused_on_close.wait(), timeout=5.0)
        # While sidecar holds slot_lock mid-close, authoritative via="tool" with
        # abort_if_stale=_is_turn_stale preempts the slot outside slot_lock!
        tool_task = asyncio.create_task(
            service.handle_self_settings_action(
                character_name="Lan",
                lang="zh",
                action="set",
                request="把音色换成 Leda",
                raw_user_text="帮我换成 Leda 音色",
                via="tool",
                websocket=ws,
                session_manager=env.managers,
                ledger=env.ledger,
                abort_if_stale=lambda: False,
                pre_extracted=extractor.ExtractedIntent(
                    action="set",
                    key="character.voice_id",
                    value="Leda",
                    user_requested_this_change=True,
                    confidence=1.0,
                ),
            )
        )
        await wait_until(
            lambda: (
                len(cards.waiting_rows()) == 1
                and (c := cards.get_card(cards.waiting_rows()[0]["task_id"])) is not None
                and c.target_value == "Leda"
            ),
            timeout=5.0,
            what="authoritative tool card replacing sidecar card outside slot_lock",
        )
        resume_sidecar.set()
        sidecar_res, tool_res = await asyncio.wait_for(
            asyncio.gather(sidecar_task, tool_task),
            timeout=5.0,
        )
    finally:
        resume_sidecar.set()
        for t in (sidecar_task, tool_task):
            if t is not None and not t.done():
                t.cancel()
        await asyncio.gather(*(t for t in (sidecar_task, tool_task) if t is not None), return_exceptions=True)

    assert tool_res["status"] == "card_sent"
    assert sidecar_res["status"] != "card_sent"
    # Sidecar's Puck card frame must NEVER be rendered over the preempting Leda card.
    card_frames = [f for f in sent_frames if f.get("question") is not None]
    assert len(card_frames) == 1
    assert card_frames[0]["question_id"] == tool_res["card"].question_id
    active_rows = cards.waiting_rows()
    assert len(active_rows) == 1
    active_card = cards.get_card(active_rows[0]["task_id"])
    assert active_card is not None
    assert active_card.target_value == "Leda"
    assert active_card.via == "tool"


@pytest.mark.asyncio
async def test_r16_1_ui_lang_sync_compensation_fence_and_prelock_cancel_cleanup(
    env, monkeypatch
) -> None:
    from utils import config_manager as cm_mod

    monkeypatch.setattr(cm_mod, "get_config_manager", lambda: env.cm)

    # 1. PC 4787122304: ui.language character sync fails + override restore fails ->
    #    returns ui_language_compensation_failed, generation stays unchanged until
    #    restore failure and advances by +1 before lock release; restore success
    #    keeps generation unchanged.
    chars = await env.cm.aload_characters()
    chars[service._CHARACTER_CURRENT_KEY] = "Lan"
    chars.setdefault(service._CHARACTER_CATGIRL_KEY, {}).setdefault("Lan", {})
    await env.cm.asave_characters(chars)

    ui_spec = service.resolve_setting_spec("ui.language")
    assert ui_spec is not None

    async def _fail_apply_char_lang(_name: str, _lang: str, **_kwargs: Any) -> dict[str, Any]:
        return {"success": False, "error": "sync_boom"}

    # 1a. Character sync fails AND override compensation fails -> gen + 1.
    await env.prefs.asave_ui_language_override("ja")
    gen_1a = service.get_settings_write_generation("Lan")
    orig_save_ui = service.asave_ui_language_override
    save_calls = [0]
    gen_at_comp_fail: list[int] = []

    async def _fail_on_restore(val: Any) -> bool:
        save_calls[0] += 1
        if save_calls[0] == 1:
            return await orig_save_ui(val)
        gen_at_comp_fail.append(service.get_settings_write_generation("Lan"))
        return False

    with monkeypatch.context() as patch:
        patch.setitem(service._HOST_HOOKS, "apply_character_language_preference", _fail_apply_char_lang)
        patch.setattr(service, "asave_ui_language_override", _fail_on_restore)
        res_comp_fail = await service._apply_setting_mutation(
            ui_spec,
            None,
            character_name="Lan",
            lang="zh",
            via="card",
            session_manager=env.managers,
            ledger=env.ledger,
        )
    assert res_comp_fail["success"] is False
    assert res_comp_fail["error"] == "ui_language_compensation_failed"
    assert gen_at_comp_fail == [gen_1a]
    assert service.get_settings_write_generation("Lan") == gen_1a + 1

    # 1b. Character sync fails BUT override compensation succeeds -> generation unchanged.
    await env.prefs.asave_ui_language_override("ja")
    gen_1b = service.get_settings_write_generation("Lan")
    with monkeypatch.context() as patch:
        patch.setitem(service._HOST_HOOKS, "apply_character_language_preference", _fail_apply_char_lang)
        res_comp_ok = await service._apply_setting_mutation(
            ui_spec,
            None,
            character_name="Lan",
            lang="zh",
            via="card",
            session_manager=env.managers,
            ledger=env.ledger,
        )
    assert res_comp_ok["success"] is False
    assert res_comp_ok["error"] == "sync_boom"
    assert await env.prefs.aload_ui_language_override() == "ja"
    assert service.get_settings_write_generation("Lan") == gen_1b

    # 2. PC 4787122318: authoritative via="tool" creates card outside slot_lock and
    #    is cancelled while awaiting slot_lock -> withdraws its own unsent card,
    #    and preserves a successor card if superseded before cancellation.
    fake_catalog = {
        "Puck": {"display_name": "Puck"},
        "Leda": {"display_name": "Leda"},
    }

    async def _fake_collect_voices(_cm: Any) -> dict[str, dict[str, Any]]:
        return dict(fake_catalog)

    monkeypatch.setattr(service, "_collect_available_voices", _fake_collect_voices)
    monkeypatch.setattr(env.cm, "validate_voice_id", lambda vid: vid in fake_catalog)

    # 2a. Cancelled while awaiting slot_lock -> unsent card is withdrawn.
    cards.reset_for_tests()
    lock_waiter_arrived = asyncio.Event()
    slot_lock = _ObservableSlotLock(lock_waiter_arrived)
    service._CARD_SEND_LOCKS[("Lan", "character.voice_id")] = slot_lock

    async with slot_lock:
        task_cancel_own = asyncio.create_task(
            service.handle_self_settings_action(
                character_name="Lan",
                lang="zh",
                action="set",
                request="把音色换成 Puck",
                raw_user_text="帮我换成 Puck 音色",
                via="tool",
                websocket=env.mgr.websocket,
                session_manager=env.managers,
                ledger=env.ledger,
                abort_if_stale=lambda: False,
                pre_extracted=extractor.ExtractedIntent(
                    action="set",
                    key="character.voice_id",
                    value="Puck",
                    user_requested_this_change=True,
                    confidence=1.0,
                ),
            )
        )
        try:
            await asyncio.wait_for(lock_waiter_arrived.wait(), timeout=5.0)
            assert len(cards.waiting_rows()) == 1
            task_cancel_own.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task_cancel_own
        finally:
            if not task_cancel_own.done():
                task_cancel_own.cancel()
                await asyncio.gather(task_cancel_own, return_exceptions=True)

    assert cards.waiting_rows() == []

    # 2b. Replaced by a successor card while awaiting slot_lock, then cancelled ->
    #     successor card MUST stay intact and NOT be withdrawn!
    cards.reset_for_tests()
    lock_waiter_2 = asyncio.Event()
    slot_lock_2 = _ObservableSlotLock(lock_waiter_2)
    service._CARD_SEND_LOCKS[("Lan", "character.voice_id")] = slot_lock_2

    async with slot_lock_2:
        task_cancel_superseded = asyncio.create_task(
            service.handle_self_settings_action(
                character_name="Lan",
                lang="zh",
                action="set",
                request="把音色换成 Puck",
                raw_user_text="帮我换成 Puck 音色",
                via="tool",
                websocket=env.mgr.websocket,
                session_manager=env.managers,
                ledger=env.ledger,
                abort_if_stale=lambda: False,
                pre_extracted=extractor.ExtractedIntent(
                    action="set",
                    key="character.voice_id",
                    value="Puck",
                    user_requested_this_change=True,
                    confidence=1.0,
                ),
            )
        )
        try:
            await asyncio.wait_for(lock_waiter_2.wait(), timeout=5.0)
            rows_before = cards.waiting_rows()
            assert len(rows_before) == 1
            old_card = cards.get_card(rows_before[0]["task_id"])
            assert old_card is not None and old_card.target_value == "Puck"

            # Successor replaces old_card in the same slot before task_cancel_superseded is cancelled.
            _, successor = cards.create_card(
                character_name="Lan",
                lang="zh",
                setting_key="character.voice_id",
                risk="medium",
                via="tool",
                target_name="Lan",
                target_value="Leda",
                old_value="",
                restarts_session=True,
                clears_recent_history=False,
                conflict_warnings=[],
                diffs=[{"field": "character.voice_id", "before": "", "after": "Leda"}],
                short_summary="successor",
            )
            task_cancel_superseded.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task_cancel_superseded
        finally:
            if not task_cancel_superseded.done():
                task_cancel_superseded.cancel()
                await asyncio.gather(task_cancel_superseded, return_exceptions=True)

    rows_after = cards.waiting_rows()
    assert len(rows_after) == 1
    surviving = cards.get_card(rows_after[0]["task_id"])
    assert surviving is not None
    assert surviving.question_id == successor.question_id
    assert surviving.target_value == "Leda"


@pytest.fixture
def action_env(env, monkeypatch):
    from main_logic.role_runtime import composition, runtime
    from utils.config_manager.reserved_schema import set_reserved

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    profile = {}
    set_reserved(profile, "character_uid", "a" * 32)
    env.mgr.character_basic_config = {"Lan": profile}
    env.mgr.session = object()
    assert runtime.get_runtime(env.mgr) is not None
    return env


async def _settings_tool(env, call_id, *, action="set", request="subtitles"):
    from main_logic.role_runtime.execution import capture_tool_action, tool_action

    ticket = capture_tool_action(env.mgr, SimpleNamespace(call_id=call_id), f"self_settings.{action}")
    token = tool_action.set(ticket)
    try:
        return await service.execute_tool_call(
            character_name="Lan", lang="en", arguments={"action": action, "request": request},
            raw_user_text=request, session_manager=env.managers, return_result=True,
        )
    finally:
        tool_action.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_after_commit", [False, True])
async def test_role_settings_redelivered_undo_cannot_revert_two_changes(action_env, monkeypatch, cancel_after_commit):
    env = action_env
    for index, value in enumerate((True, False)):
        _mock_extractor_llm(monkeypatch, {
            "action": "set", "key": "subtitleEnabled", "value": value, "user_requested_this_change": True,
        })
        assert (await _settings_tool(env, f"set-{index}"))["status"] == "applied"
    _mock_extractor_llm(monkeypatch, {
        "action": "undo", "key": "subtitleEnabled", "user_requested_this_change": True,
    })
    if cancel_after_commit:
        notified = asyncio.Event()
        resume = asyncio.Event()

        async def notify(*args, **kwargs):
            notified.set()
            await asyncio.wait_for(resume.wait(), 3)

        monkeypatch.setattr(service, "_notify_settings_changed", notify)
        task = asyncio.create_task(_settings_tool(env, "undo-1", action="undo"))
        await asyncio.wait_for(notified.wait(), 3)
        task.cancel()
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        assert (await _settings_tool(env, "undo-1", action="undo"))["status"] == "rolled_back"
    retry = await _settings_tool(env, "undo-1", action="undo")
    assert retry["status"] == "stale" and not retry["acted"]
    assert len(await env.ledger.list_changes()) == 3
    assert (await env.prefs.aload_global_conversation_settings_snapshot()).settings["subtitleEnabled"] is True
    assert (await _settings_tool(env, "undo-2", action="undo"))["status"] == "rolled_back"


@pytest.mark.asyncio
async def test_role_settings_declined_card_not_reissued_by_replayed_sidecar(action_env, monkeypatch):
    env = action_env
    _mock_extractor_llm(monkeypatch, {
        "action": "set", "key": "autoMemoryRecallEnabled", "value": False, "user_requested_this_change": True,
    })

    async def check(event_id, source):
        return await ss_turn_check.handle_self_settings_turn_check(
            character_name="Lan", verdict="promised", task="disable automatic recall",
            user_text="disable automatic recall", event_id=event_id, source_message_ref=source,
            ledger=env.ledger, config_manager=env.cm,
        )

    assert (await check("ev-a", "chat_original:1")).action == "card_sent"
    answer = await cards.answer_card(cards.waiting_rows()[0]["task_id"], choice="deny", session_manager=env.managers)
    assert answer["outcome"] == cards.DECLINED
    assert (await check("ev-b", "chat_original:1")).aborted_stale
    assert cards.waiting_rows() == [] and len(env.mgr.passive_callbacks) == 1
    assert (await check("ev-c", "chat_original:2")).action == "card_sent"
    assert not await env.ledger.list_changes()


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["send", "waiting", "accepted"])
async def test_role_settings_confirmation_never_crosses_sessions(action_env, monkeypatch, when):
    env = action_env
    _mock_extractor_llm(monkeypatch, {
        "action": "set", "key": "autoMemoryRecallEnabled", "value": False, "user_requested_this_change": True,
    })
    original = env.mgr.websocket.send_json

    async def send(frame):
        await original(frame)
        if when == "send" and frame.get("question"):
            env.mgr.session = object()

    monkeypatch.setattr(env.mgr.websocket, "send_json", send)
    result = await _settings_tool(env, "card-a")
    task_id = env.mgr.websocket.sent[0]["task_id"]
    if when == "send":
        assert result["status"] == "stale" and not result["acted"]
        assert env.mgr.websocket.sent[-1]["question"] is None
    elif when == "waiting":
        env.mgr.session = object()
        assert not cards.waiting_rows() and not cards.card_frames_for("Lan")
    else:
        original_apply = service._apply_setting_mutation

        async def swap(*args, **kwargs):
            env.mgr.session = object()
            return await original_apply(*args, **kwargs)

        monkeypatch.setattr(service, "_apply_setting_mutation", swap)
    answer = await cards.answer_card(task_id, choice="once", session_manager=env.managers)
    assert answer["outcome"] == cards.STALE and not answer["success"]
    assert not await env.ledger.list_changes()
    assert not env.mgr.proactive_callbacks


@pytest.mark.asyncio
async def test_role_settings_card_survives_ordinary_input_and_only_executes_once(action_env, monkeypatch):
    from main_logic.role_runtime import runtime

    env = action_env
    _mock_extractor_llm(monkeypatch, {
        "action": "set", "key": "autoMemoryRecallEnabled", "value": False, "user_requested_this_change": True,
    })
    result = await _settings_tool(env, "card-a")
    assert result["status"] == "card_sent" and not await env.ledger.list_changes()
    runtime.interrupt(env.mgr)
    task_id = cards.waiting_rows()[0]["task_id"]
    assert (await cards.answer_card(task_id, choice="once", session_manager=env.managers))["outcome"] == cards.ACCEPTED
    assert (await cards.answer_card(task_id, choice="once", session_manager=env.managers))["outcome"] == cards.STALE
    assert len(await env.ledger.list_changes()) == 1


@pytest.mark.asyncio
async def test_role_settings_cancelled_before_commit_releases_request(action_env, monkeypatch):
    env = action_env
    started = asyncio.Event()

    async def blocked(**kwargs):
        started.set()
        await asyncio.sleep(5)

    with monkeypatch.context() as patch:
        patch.setattr(service, "extract_self_settings_intent", blocked)
        task = asyncio.create_task(_settings_tool(env, "retry-me"))
        await asyncio.wait_for(started.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not await env.ledger.list_changes()
    _mock_extractor_llm(monkeypatch, {
        "action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True,
    })
    assert (await _settings_tool(env, "retry-me"))["status"] == "applied"


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["judge", "extract", "write"])
@pytest.mark.parametrize("transition", ["renew", "replace", "restart", "reload"])
async def test_role_settings_pending_promise_survives_only_host_renewal(
    action_env, monkeypatch, phase, transition,
):
    from utils.turn_check import TurnVerdict

    env = action_env
    mgr = env.mgr
    mgr.conversation_id = ""
    mgr._session_generation = 1
    mgr._turn_context_conversation_started_at = mgr.session_start_time = datetime(2026, 1, 1)
    original = ss_turn_check.get_live_conversation_id(mgr)
    loop = asyncio.get_running_loop()
    mgr.final_swap_task = loop.create_future()
    if transition != "renew" or phase != "judge":
        # A previous completed renewal cannot explain a later bare replacement.
        mgr.final_swap_task.set_result(None)

    def replace_session():
        mgr.session = object()
        if transition == "replace":
            return
        mgr.session_start_time = datetime(2026, 1, 1, 0, 1)
        if mgr.final_swap_task.done():
            mgr.final_swap_task = loop.create_future()
        mgr.final_swap_task.set_result(None)
        if transition == "restart":
            mgr._session_generation += 1
            mgr._turn_context_conversation_started_at = mgr.session_start_time
            # Even an explicit ID reused by the new start cannot transfer the promise.
            mgr.conversation_id = original
        if transition == "reload":
            mgr._reload_generation = 1
        assert ss_turn_check.get_live_conversation_id(mgr) == original

    async def judge(*args):
        if phase == "judge":
            replace_session()
        return TurnVerdict(
            kind="promised", task="enable subtitles", model_calls=1, scope="settings", raw_scope="settings",
        )

    def extract(kwargs):
        if phase == "extract":
            replace_session()
        return {
            "action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True,
        }, "", False, kwargs["raw_user_text"]

    original_apply = service._apply_setting_mutation

    async def apply(*args, **kwargs):
        if phase == "write":
            replace_session()
        return await original_apply(*args, **kwargs)

    monkeypatch.setattr(ss_turn_check, "judge_turn_with_llm", judge)
    monkeypatch.setattr(service, "_apply_setting_mutation", apply)
    _mock_extractor_llm(monkeypatch, extract)
    outcome = await ss_turn_check.run_local_self_settings_turn_check(
        character_name="Lan", user_text="enable subtitles", reply_text="I will enable subtitles",
        llm=object(), ledger=env.ledger, config_manager=env.cm,
    )
    applied = transition == "renew" and phase != "write"
    assert outcome.aborted_stale is not applied
    assert outcome.action == ("applied" if applied else "")
    assert len(await env.ledger.list_changes()) == int(applied)
    assert len(mgr.passive_callbacks) == int(applied)
    assert not mgr.proactive_callbacks


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["judge", "extract"])
@pytest.mark.parametrize("finish", [
    "promote", "restart", "reload", "write", "cancel", "timeout", "replace", "swap", "manager", "failed",
])
async def test_role_settings_during_provider_promotion(action_env, monkeypatch, phase, finish):
    from utils.turn_check import TurnVerdict

    env = action_env
    mgr = env.mgr
    mgr._session_generation = 1
    promoted = asyncio.Event()
    swap = asyncio.get_running_loop().create_future()
    calls = []
    now = 100.0

    def promote():
        nonlocal now
        if finish == "timeout":
            now += ss_turn_check.SELF_SETTINGS_TURN_CHECK_TTL_SECONDS - 0.1
        mgr.final_swap_task = swap
        mgr.session = object()  # published, but the final TTS/ASR handoff is pending
        promoted.set()

    async def judge(*args):
        calls.append("judge")
        if phase == "judge":
            promote()
        return TurnVerdict(
            kind="promised", task="enable subtitles", model_calls=1, scope="settings", raw_scope="settings",
        )

    def extract(kwargs):
        calls.append("extract")
        if phase == "extract":
            promote()
        return {
            "action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True,
        }, "", False, kwargs["raw_user_text"]

    monkeypatch.setattr(ss_turn_check, "judge_turn_with_llm", judge)
    _mock_extractor_llm(monkeypatch, extract)
    task = asyncio.create_task(ss_turn_check.run_local_self_settings_turn_check(
        character_name="Lan", user_text="enable subtitles", reply_text="I will enable subtitles",
        llm=object(), ledger=env.ledger, config_manager=env.cm, clock=lambda: now,
    ))
    try:
        await asyncio.wait_for(promoted.wait(), 3)
        assert not task.done()
        assert not await env.ledger.list_changes()
        if finish == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            if finish == "restart":
                mgr._session_generation += 1
            elif finish == "reload":
                mgr._reload_generation = 1
            elif finish == "write":
                service.bump_settings_write_generation()
            elif finish == "replace":
                mgr.session = object()
            elif finish == "swap":
                mgr.final_swap_task = asyncio.get_running_loop().create_future()
                mgr.final_swap_task.set_result(None)
            elif finish == "manager":
                env.managers["Lan"] = _FakeManager("Lan", conversation_id=mgr.conversation_id)
            if finish == "failed":
                swap.set_exception(RuntimeError("provider handoff failed"))
            elif finish != "timeout":
                swap.set_result(None)
            outcome = await asyncio.wait_for(task, 3)
            assert outcome.aborted_stale == (finish != "promote")
        applied = finish == "promote"
        assert len(await env.ledger.list_changes()) == int(applied)
        assert len(mgr.passive_callbacks) == int(applied)
        assert not mgr.proactive_callbacks
        assert calls == (["judge", "extract"] if applied or phase == "extract" else ["judge"])
        if finish in ("cancel", "timeout"):
            assert not swap.done()
    finally:
        if not swap.done():
            swap.cancel()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_role_settings_one_renewal_cannot_transfer_a_promise_twice(action_env):
    mgr = action_env.mgr
    mgr._session_generation = 1
    promise = ss_turn_check._PendingPromise(mgr, mgr.conversation_id)
    mgr.session = object()
    mgr.final_swap_task = asyncio.get_running_loop().create_future()
    mgr.final_swap_task.set_result(None)
    assert await promise.ready(time.time(), time.time)
    assert promise.current()
    mgr.session = object()
    assert not await promise.ready(time.time(), time.time)


@pytest.mark.asyncio
async def test_role_settings_sidecar_rechecks_session_after_extraction(action_env, monkeypatch):
    env = action_env

    def extract(kwargs):
        env.mgr.session = object()
        return {
            "action": "set", "key": "subtitleEnabled", "value": True, "user_requested_this_change": True,
        }, "", False, kwargs["raw_user_text"]

    _mock_extractor_llm(monkeypatch, extract)
    outcome = await ss_turn_check.handle_self_settings_turn_check(
        character_name="Lan", verdict="promised", task="enable subtitles",
        user_text="enable subtitles", event_id="ev-a", ledger=env.ledger, config_manager=env.cm,
    )
    assert outcome.aborted_stale and not outcome.action
    assert not await env.ledger.list_changes()
    assert not env.mgr.passive_callbacks and not env.mgr.proactive_callbacks


@pytest.mark.asyncio
async def test_role_settings_read_only_requests_skip_admission(action_env, monkeypatch):
    from main_logic.role_runtime import actions

    def unexpected_claim(*args, **kwargs):
        pytest.fail("read-only actions must never claim a write")

    monkeypatch.setattr(actions.Ticket, "claim", unexpected_claim)
    for action, status in (("list", "listed"), ("get", "got")):
        result = await service.execute_tool_call(
            character_name="Lan", lang="en", arguments={"action": action, "request": "subtitleEnabled"},
            raw_user_text="subtitles", session_manager=action_env.managers, return_result=True,
        )
        assert result["status"] == status and not result["acted"]