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

"""Unit tests for Quad-Surface PR 1: spoken unification, plan confirmation, and on_text_delta split."""

from __future__ import annotations

import asyncio
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from starlette.websockets import WebSocketState

from config.nekopower_settings import TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS
from main_logic.core.callback_render import (
    _build_callback_instruction,
    _format_voice_swap_item,
    _select_callbacks_within_token_budget,
)
from main_logic.core.lifecycle import LifecycleMixin
from main_logic.core.proactive import ProactiveMixin
from main_logic.core.turn import TurnMixin
from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic.watch_together import live as watch_live
from nekopower.host.ledger import Ledger
from nekopower.host.paths import HostPaths
from nekopower.host.task_agents.callbacks import CallbacksMixin
from utils.tokenize import count_tokens


class _ConnectedWS:
    """Minimal connected WebSocket stub recording sent JSON payloads."""

    client_state = WebSocketState.CONNECTED

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)


# ---------------------------------------------------------------------------
# Area 1: Spoken unification (origin=event + task_agent 250-token single brief)
# ---------------------------------------------------------------------------


def test_spoken_cleanup_covers_event_origin_and_enforces_single_250_token_task_agent_brief() -> None:
    """Spoken mode cleans origin=event callbacks, and task_agent injects one <=250t brief."""
    event_cb = {
        "origin": "event",
        "status": "blocked",
        "source_kind": "system",
        "source_name": "",
        "summary": (
            "Check `C:\\Users\\alice\\repo\\src\\auth.py` at "
            "https://internal.example.com/very/long/debug/trace/path?token=secret123\n"
            "```python\nTraceback (most recent call last):\n"
            "  File \"auth.py\", line 12\nRuntimeError: boom\n```\n"
            "**Need user confirmation**"
        ),
        "detail": "",
        "delivery_mode": "proactive",
    }
    rendered_event = _build_callback_instruction(
        [event_cb], lang="en", lanlan_name="Neko", master_name="Master", spoken=True
    )
    assert "auth.py" in rendered_event
    assert "C:\\Users\\alice" not in rendered_event
    assert "Traceback" not in rendered_event
    assert "token=secret123" not in rendered_event
    assert "`" not in rendered_event
    assert "**" not in rendered_event
    assert "Need user confirmation" in rendered_event

    # Voice hot-swap renderer must also clean origin=event entries.
    swap_event = _format_voice_swap_item(event_cb, "en", lanlan_name="Neko", master_name="Master")
    assert "auth.py" in swap_event
    assert "C:\\Users\\alice" not in swap_event
    assert "Traceback" not in swap_event

    # Long (>400t) task_agent callback: single <=250t brief + output_hint, never summary + detail.
    long_body = " ".join(f"item{i} detail summary payload" for i in range(260))
    assert count_tokens(long_body) > 400
    long_cb = {
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "source_kind": "task_agent",
        "source_name": "Refactor auth",
        "summary": long_body,
        "detail": long_body + " UNIQUE_DETAIL_ONLY_TAIL",
        "spoken_brief": "Finished auth refactor and passed all 12 tests.",
        "output_hint": "A task outcome card with details has been placed in the chat.",
        "delivery_mode": "proactive",
    }
    for spoken_flag in (False, True):
        rendered = _build_callback_instruction(
            [long_cb], lang="en", lanlan_name="Neko", master_name="Master", spoken=spoken_flag
        )
        assert "Finished auth refactor and passed all 12 tests." in rendered
        assert "A task outcome card with details has been placed in the chat." in rendered
        assert "UNIQUE_DETAIL_ONLY_TAIL" not in rendered
        assert "item200" not in rendered

    # Even without explicit spoken_brief, task_agent caps to 250 tokens and never duplicates detail.
    legacy_ta_cb = {
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "source_kind": "task_agent",
        "source_name": "Long report",
        "summary": long_body,
        "detail": long_body + " LEGACY_DETAIL_TAIL",
        "delivery_mode": "proactive",
    }
    rendered_legacy = _build_callback_instruction(
        [legacy_ta_cb], lang="en", lanlan_name="Neko", master_name="Master", spoken=False
    )
    assert "LEGACY_DETAIL_TAIL" not in rendered_legacy
    # Body line (after header) stays bounded near 250 tokens.
    body_lines = [ln for ln in rendered_legacy.splitlines() if ln.startswith("✅")]
    assert len(body_lines) == 1
    assert count_tokens(body_lines[0]) <= TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS + 5

    # Budget selector counts single brief instead of summary + detail (1400t).
    selected, deferred = _select_callbacks_within_token_budget([long_cb, long_cb], total_budget=300)
    assert len(selected) == 2 and deferred == []


def test_is_spoken_callback_delivery_matrix() -> None:
    """Spoken delivery predicate matches Realtime, external TTS, independent ASR, and DISABLE_TTS."""
    rt_session = OmniRealtimeClient.__new__(OmniRealtimeClient)
    offline_session = OmniOfflineClient.__new__(OmniOfflineClient)

    assert ProactiveMixin._is_spoken_callback_delivery(
        SimpleNamespace(session=rt_session, use_tts=False, input_mode="audio")
    ) is True
    assert ProactiveMixin._is_spoken_callback_delivery(
        SimpleNamespace(session=rt_session, use_tts=True, input_mode="audio")
    ) is True
    assert ProactiveMixin._is_spoken_callback_delivery(
        SimpleNamespace(session=offline_session, use_tts=True, input_mode="text")
    ) is True
    assert ProactiveMixin._is_spoken_callback_delivery(
        SimpleNamespace(session=offline_session, use_tts=False, input_mode="audio")
    ) is True
    assert ProactiveMixin._is_spoken_callback_delivery(
        SimpleNamespace(
            session=offline_session, use_tts=True, input_mode="text", _tts_runtime_key=("disabled",)
        )
    ) is False
    assert ProactiveMixin._is_spoken_callback_delivery(
        SimpleNamespace(session=offline_session, use_tts=False, input_mode="text")
    ) is False


def test_drain_and_swap_prime_pass_spoken_true_when_audible(monkeypatch: pytest.MonkeyPatch) -> None:
    """drain_agent_callbacks_for_llm and lifecycle swap-prime pass spoken=True in audible sessions."""
    from main_logic.core import lifecycle as lifecycle_mod
    from main_logic.core import proactive as proactive_mod

    seen_spoken: list[bool] = []

    def _spy_build(callbacks, **kwargs):
        seen_spoken.append(bool(kwargs.get("spoken")))
        return "rendered"

    monkeypatch.setattr(proactive_mod, "_build_callback_instruction", _spy_build)
    monkeypatch.setattr(lifecycle_mod, "_build_callback_instruction", _spy_build)

    cb = {
        "origin": "event",
        "status": "completed",
        "source_kind": "system",
        "source_name": "",
        "summary": "Check `C:\\a\\b\\c.py`",
        "detail": "",
        "delivery_mode": "passive",
    }

    # 1. drain_agent_callbacks_for_llm (text mode with default external TTS)
    drain_mgr = SimpleNamespace(
        lanlan_name="Neko",
        master_name="Master",
        user_language="zh-CN",
        use_tts=True,
        input_mode="text",
        session=OmniOfflineClient.__new__(OmniOfflineClient),
        pending_agent_callbacks=[cb],
        pending_extra_replies=[],
        _claim_agent_callbacks_for_llm=lambda: [cb],
        _release_agent_callback_prompt_claims=lambda _cbs: None,
        _callback_media_ready_for_session=lambda _cb, _sess: True,
    )
    ProactiveMixin.drain_agent_callbacks_for_llm(drain_mgr)
    assert seen_spoken == [True]

    # 2. _select_passive_callbacks_for_swap_prime & _render_claimed_passive_callbacks_for_swap_prime
    seen_spoken.clear()
    cb2 = dict(cb)
    swap_mgr = SimpleNamespace(
        lanlan_name="Neko",
        master_name="Master",
        user_language="zh-CN",
        use_tts=False,
        pending_use_tts=True,
        input_mode="text",
        pending_session=OmniOfflineClient.__new__(OmniOfflineClient),
        pending_agent_callbacks=[cb2],
        _retract_stale_coalesced=lambda _c: False,
        _purge_undeliverable_callbacks=lambda: None,
        _callback_media_ready_for_session=lambda _c, _s: True,
        _release_swap_prime_passive_claims=lambda _c: None,
        _is_spoken_callback_delivery=ProactiveMixin._is_spoken_callback_delivery,
    )
    swap_mgr._swap_prime_spoken_delivery = lambda: LifecycleMixin._swap_prime_spoken_delivery(swap_mgr)

    selected, _ = LifecycleMixin._select_passive_callbacks_for_swap_prime(swap_mgr, render=True)
    assert len(selected) == 1
    LifecycleMixin._render_claimed_passive_callbacks_for_swap_prime(swap_mgr, selected)
    assert seen_spoken == [True, True]


@pytest.mark.asyncio
async def test_watch_together_live_compose_passes_spoken_true(monkeypatch: pytest.MonkeyPatch) -> None:
    """watch_together.live.compose renders callbacks with spoken=True."""
    from main_logic.core import callback_render as render_mod

    seen: list[bool] = []
    real_build = render_mod._build_callback_instruction

    def _spy(callbacks, **kwargs):
        seen.append(bool(kwargs.get("spoken")))
        return real_build(callbacks, **kwargs)

    monkeypatch.setattr(render_mod, "_build_callback_instruction", _spy)
    monkeypatch.setattr(watch_live, "watch_live_template", lambda tpl, lang: "{messages}", raising=False)
    from main_logic.watch_together import engine as watch_engine

    monkeypatch.setattr(watch_engine, "vision_model_choice", AsyncMock(return_value="choice"))
    monkeypatch.setattr(watch_engine, "image_json_completion", AsyncMock(return_value={"line": "ok"}))

    mgr = SimpleNamespace(lanlan_name="Neko", master_name="Master", lanlan_prompt="cheerful")
    cb = {
        "origin": "event",
        "status": "completed",
        "source_kind": "plugin",
        "source_name": "demo",
        "summary": "Check `C:\\Users\\a\\b\\c.py`",
        "detail": "",
    }
    lines = await watch_live.compose(
        mgr,
        mode="interject",
        callbacks=[cb],
        video={"title": "Demo", "duration": 60, "events": []},
        language="en",
        cm=object(),
    )
    assert lines == ["ok"]
    assert seen == [True]


# ---------------------------------------------------------------------------
# Area 2: Plan confirmation spoken phrasing (owner 4.1) & plan_copy archive
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plan_approval_uses_host_title_plus_step_count_and_persists_plan_copy(
    tmp_path: Path,
) -> None:
    """_cb_plan_approval omits agent summary/raw plan from prompt, preserves oral approve, and archives plan_copy."""
    paths = HostPaths(tmp_path / "nekopower")
    ledger = Ledger(paths.ledger_db())
    await ledger.open()
    try:
        session_dir = tmp_path / "session"
        session_dir.mkdir()
        plan_file = session_dir / "plan.md"
        initial_plan = (
            "# Refactor Payment Callback\n\n"
            "1. Inspect webhook handler\n"
            "2. Add signature verification\n"
            "3. Update retry queue\n"
            "4. Run unit tests\n"
        )
        plan_file.write_text(initial_plan, encoding="utf-8")

        commission, _ = await ledger.create(
            lanlan_name="Neko",
            title="Refactor payment callback",
            dispatch_text="refactor payment callback",
            source="dispatch",
            route="task_agent",
            session_dir=str(session_dir),
            lang="en",
        )
        await ledger.transition(commission.id, "working")

        asked_payloads: list[dict[str, Any]] = []
        edited_plan = initial_plan + "5. Verify staging logs\n"

        class _Harness(CallbacksMixin):
            def __init__(self) -> None:
                self._ledger = ledger

            def _at_work_in(self, sid: str) -> str:
                return sid

            async def _ask(self, cid: str, question: dict[str, Any], **_kw: Any) -> dict[str, Any]:
                asked_payloads.append(question)
                # Confirm plan_copy is already archived with approved_at=None while waiting_user!
                mid_archive = await ledger.get_commission_archive(cid)
                assert mid_archive is not None
                assert mid_archive.plan_copy == initial_plan
                assert mid_archive.plan_approved_at is None
                # Simulate user editing plan.md on disk before approving orally.
                plan_file.write_text(edited_plan, encoding="utf-8")
                return {"text": "同意", "choice": None, "selected": None}

        harness = _Harness()
        verdict = await harness._cb_plan_approval(
            commission.id,
            {
                "plan_path": str(plan_file),
                "plan_text": initial_plan,
                "summary": "AGENT_INJECTED_SUMMARY_DO_NOT_USE",
            },
        )

        assert verdict["decision"] == "approve"
        assert len(asked_payloads) == 1
        q_payload = asked_payloads[0]
        prompt_text = q_payload["questions"][0]["question"]
        assert "Refactor payment callback" in prompt_text
        assert "4 steps" in prompt_text
        assert "AGENT_INJECTED_SUMMARY_DO_NOT_USE" not in prompt_text
        assert "Inspect webhook handler" not in prompt_text
        assert q_payload["plan_steps"] == 4
        assert q_payload["plan_text"] == initial_plan
        assert "plan_summary" not in q_payload
        assert q_payload.get("output_hint")

        # After approval, archive must store the re-read user-edited plan with approved_at set.
        final_archive = await ledger.get_commission_archive(commission.id)
        assert final_archive is not None
        assert final_archive.plan_copy == edited_plan
        assert final_archive.plan_approved_at is not None

        # When plan has no countable steps, prompt uses title only (no "0 steps").
        plan_no_steps = session_dir / "plan_plain.md"
        plan_no_steps.write_text("Just clean up the config values.", encoding="utf-8")
        asked_payloads.clear()

        async def _revise_ask(_cid: str, question: dict[str, Any], **_kw: Any) -> dict[str, Any]:
            asked_payloads.append(question)
            return {"text": "don't approve yet", "choice": None, "selected": None}

        harness._ask = _revise_ask  # type: ignore[method-assign]
        verdict2 = await harness._cb_plan_approval(
            commission.id,
            {
                "plan_path": str(plan_no_steps),
                "plan_text": "Just clean up the config values.",
                "summary": "SNEAKY_SUMMARY",
            },
        )
        assert verdict2["decision"] == "revise"
        prompt2 = asked_payloads[0]["questions"][0]["question"]
        assert "Refactor payment callback" in prompt2
        assert "0 steps" not in prompt2
        assert "SNEAKY_SUMMARY" not in prompt2

        # If plan.md is deleted during review, approved_at must NOT be stamped.
        plan_vanish = session_dir / "plan_vanish.md"
        plan_vanish.write_text("1. Step one\n", encoding="utf-8")
        comm2, _ = await ledger.create(
            lanlan_name="Neko",
            title="Vanishing plan",
            dispatch_text="vanish",
            source="dispatch",
            route="task_agent",
            session_dir=str(session_dir),
            lang="en",
        )

        async def _delete_then_approve(_cid: str, _q: dict[str, Any], **_kw: Any) -> dict[str, Any]:
            plan_vanish.unlink()
            return {"text": "approve", "choice": None, "selected": None}

        harness._ask = _delete_then_approve  # type: ignore[method-assign]
        await harness._cb_plan_approval(
            comm2.id,
            {"plan_path": str(plan_vanish), "plan_text": "1. Step one\n"},
        )
        vanish_archive = await ledger.get_commission_archive(comm2.id)
        assert vanish_archive is not None
        assert vanish_archive.plan_approved_at is None
    finally:
        await ledger.close()


# ---------------------------------------------------------------------------
# Area 4: External TTS on_text_delta incremental split alignment
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_handle_text_data_forwards_ui_tts_split_and_cutover_flags() -> None:
    """gemini_response omits flags on normal chunks, sends tts_enabled=False for UI tail, and WS-only frame for TTS cutover."""
    import re
    from queue import Queue

    ws = _ConnectedWS()
    tts_enqueued: list[tuple[str, str]] = []

    class _TurnHarness(TurnMixin):
        def __init__(self) -> None:
            self.lanlan_name = "Neko"
            self.master_name = "Master"
            self.websocket = ws
            self.websocket_lock = asyncio.Lock()
            self.use_tts = True
            self.tts_ready = True
            self.tts_thread = SimpleNamespace(is_alive=lambda: True)
            self.tts_cache_lock = asyncio.Lock()
            self.tts_pending_chunks: list[tuple[str, str]] = []
            self.tts_response_queue = Queue()
            self._takeover_active = False
            self.current_speech_id = "turn-42"
            self._active_text_request_id = "req-1"
            self.emotion_pattern = re.compile(r"<(.*?)>")
            self.sync_message_queue = Queue()
            self._current_ai_turn_text = ""
            self._current_ai_turn_id = ""
            self._current_ai_turn_started_at = 0.0
            self._current_ai_turn_reply_owner = None
            self._current_ai_turn_observation = None
            self._current_ai_turn_client_owned = False
            self._current_ai_turn_type = "assistant_message"
            self._turn_has_spoken = False
            self.session = None
            self.state = None
            self._pending_ai_voice_echo_chunks = deque()
            self._confirmed_ai_voice_echo_audio_speech_ids: set[str] = set()

        async def _push_focus_thinking(self, _active: bool) -> None:
            return None

        def _enqueue_tts_text_chunk(self, sid: str, text: str) -> None:
            tts_enqueued.append((sid, text))

    mgr = _TurnHarness()

    # 1. Normal chunk: no split flags on gemini_response; both UI and TTS receive it.
    await mgr.handle_text_data("Hello there.", True)
    assert len(ws.sent) == 1
    assert ws.sent[0]["type"] == "gemini_response"
    assert ws.sent[0]["text"] == "Hello there."
    assert "ui_enabled" not in ws.sent[0]
    assert "tts_enabled" not in ws.sent[0]
    assert "tts_cutover" not in ws.sent[0]
    assert tts_enqueued == [("turn-42", "Hello there.")]

    # 2. Post-cutover UI-only chunk: tts_enabled=False forwarded; TTS skipped.
    await mgr.handle_text_data(" Detailed body.", False, ui_enabled=True, tts_enabled=False)
    assert len(ws.sent) == 2
    assert ws.sent[1]["text"] == " Detailed body."
    assert ws.sent[1]["tts_enabled"] is False
    assert "ui_enabled" not in ws.sent[1]
    assert len(tts_enqueued) == 1
    sync_count_before_summary = mgr.sync_message_queue.qsize()
    ai_text_before_summary = mgr._current_ai_turn_text

    # 3. Summary TTS-only cutover chunk: WS-only frame with ui_enabled=False, tts_enabled=True, tts_cutover=True;
    #    history/sync queue untouched; TTS receives summary.
    await mgr.handle_text_data(
        "Short spoken summary.", False, ui_enabled=False, tts_enabled=True, tts_cutover=True
    )
    assert len(ws.sent) == 3
    assert ws.sent[2]["type"] == "gemini_response"
    assert ws.sent[2]["text"] == "Short spoken summary."
    assert ws.sent[2]["turn_id"] == "turn-42"
    assert ws.sent[2]["ui_enabled"] is False
    assert ws.sent[2]["tts_enabled"] is True
    assert ws.sent[2]["tts_cutover"] is True
    assert mgr.sync_message_queue.qsize() == sync_count_before_summary
    assert mgr._current_ai_turn_text == ai_text_before_summary
    assert tts_enqueued[-1] == ("turn-42", "Short spoken summary.")


@pytest.mark.asyncio
async def test_offline_emit_text_delta_degrades_cleanly_for_legacy_callbacks() -> None:
    """OmniOfflineClient._emit_text_delta forwards tts_cutover and falls back for 4-arg stubs."""
    client = OmniOfflineClient.__new__(OmniOfflineClient)
    recorded_full: list[tuple[Any, ...]] = []

    async def _modern(text, is_first, *, ui_enabled=True, tts_enabled=True, tts_cutover=False):
        recorded_full.append((text, is_first, ui_enabled, tts_enabled, tts_cutover))

    client.on_text_delta = _modern
    await client._emit_text_delta("sum", False, ui_enabled=False, tts_enabled=True, tts_cutover=True)
    assert recorded_full == [("sum", False, False, True, True)]

    recorded_legacy: list[tuple[Any, ...]] = []

    async def _legacy(text, is_first, *, ui_enabled=True, tts_enabled=True):
        recorded_legacy.append((text, is_first, ui_enabled, tts_enabled))

    client.on_text_delta = _legacy
    await client._emit_text_delta("sum", False, ui_enabled=False, tts_enabled=True, tts_cutover=True)
    assert recorded_legacy == [("sum", False, False, True)]
