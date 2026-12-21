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
    _render_pending_extra_replies_by_origin,
    _select_callbacks_within_token_budget,
)
from main_logic.core.lifecycle import LifecycleMixin
from main_logic.core.proactive import ProactiveMixin
from main_logic.core.turn import TurnMixin
from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic.watch_together import live as watch_live
from utils.frontend_utils import TtsMarkdownStripper
from nekopower.host.ledger import Ledger
from nekopower.host.paths import HostPaths
from nekopower.host.task_agents.callbacks import CallbacksMixin
from utils.tokenize import count_tokens


class _ConnectedWS:
    """Minimal connected WebSocket stub recording sent JSON payloads."""

    client_state = WebSocketState.CONNECTED

    def __init__(self, *, caps: str | None = "task_outcome,spoken_delta") -> None:
        self.query_params = {"caps": caps} if caps else {}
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
        [event_cb], lang="en", character_name="Neko", master_name="Master", spoken=True
    )
    assert "auth.py" in rendered_event
    assert "C:\\Users\\alice" not in rendered_event
    assert "Traceback" not in rendered_event
    assert "token=secret123" not in rendered_event
    assert "`" not in rendered_event
    assert "**" not in rendered_event
    assert "Need user confirmation" in rendered_event

    # Voice hot-swap renderer must also clean origin=event entries.
    swap_event = _format_voice_swap_item(event_cb, "en", character_name="Neko", master_name="Master")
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
            [long_cb], lang="en", character_name="Neko", master_name="Master", spoken=spoken_flag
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
        [legacy_ta_cb], lang="en", character_name="Neko", master_name="Master", spoken=False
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

    mgr = SimpleNamespace(lanlan_name="Neko", master_name="Master", character_prompt="cheerful")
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

        # When plan has no countable steps, prompt uses title only (no "0 steps" / "共 0 步").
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
        assert asked_payloads[0]["plan_steps"] is None
        assert asked_payloads[0]["question_key"] == "agent.ask.planApproval.titleOnly"
        assert "0 steps" not in prompt2
        assert "0 步" not in prompt2
        assert "SNEAKY_SUMMARY" not in prompt2

        # Chinese locale commission emits locale-invariant structured keys + English fallback
        # for the UI card while render_question produces the localized Chinese LLM relay prompt;
        # and if plan.md is deleted during review, approved_at must NOT be stamped.
        from nekopower.host.reports import render_question

        plan_vanish = session_dir / "plan_vanish.md"
        plan_vanish.write_text("1. Step one\n2. Step two\n", encoding="utf-8")
        comm2, _ = await ledger.create(
            lanlan_name="Neko",
            title="重构支付回调",
            dispatch_text="vanish",
            source="dispatch",
            route="task_agent",
            session_dir=str(session_dir),
            lang="zh-CN",
        )
        asked_payloads.clear()

        async def _delete_then_approve(_cid: str, q: dict[str, Any], **_kw: Any) -> dict[str, Any]:
            asked_payloads.append(q)
            plan_vanish.unlink()
            return {"text": "approve", "choice": None, "selected": None}

        harness._ask = _delete_then_approve  # type: ignore[method-assign]
        await harness._cb_plan_approval(
            comm2.id,
            {"plan_path": str(plan_vanish), "plan_text": "1. Step one\n2. Step two\n"},
        )
        zh_card = asked_payloads[0]
        assert zh_card["plan_title"] == "重构支付回调"
        assert zh_card["plan_steps"] == 2
        assert zh_card["question_key"] == "agent.ask.planApproval.titleWithSteps"
        assert zh_card["question_params"] == {"title": "重构支付回调", "steps": 2}
        assert "重构支付回调" in zh_card["questions"][0]["question"]
        zh_llm_prompt = render_question(comm2.title, zh_card, "zh-CN")
        assert "重构支付回调" in zh_llm_prompt
        assert "共 2 步" in zh_llm_prompt
        assert "steps" not in zh_llm_prompt
        vanish_archive = await ledger.get_commission_archive(comm2.id)
        assert vanish_archive is not None
        assert vanish_archive.plan_approved_at is None

        # Missing on disk at BOTH submit and approve time (non-empty plan_text payload)
        # must still NOT stamp approved_at.
        comm3, _ = await ledger.create(
            lanlan_name="Neko",
            title="Never-on-disk plan",
            dispatch_text="missing",
            source="dispatch",
            route="task_agent",
            session_dir=str(session_dir),
            lang="en",
        )
        missing_path = session_dir / "does_not_exist.md"

        async def _approve_missing(_cid: str, _q: dict[str, Any], **_kw: Any) -> dict[str, Any]:
            return {"text": "approve", "choice": None, "selected": None}

        harness._ask = _approve_missing  # type: ignore[method-assign]
        await harness._cb_plan_approval(
            comm3.id,
            {"plan_path": str(missing_path), "plan_text": "1. Ghost step\n"},
        )
        missing_archive = await ledger.get_commission_archive(comm3.id)
        assert missing_archive is not None
        assert missing_archive.plan_approved_at is None
    finally:
        await ledger.close()


# ---------------------------------------------------------------------------
# Area 4: External TTS on_text_delta incremental split alignment
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_handle_text_data_forwards_ui_tts_split_and_cutover_flags() -> None:
    """assistant_response omits flags on normal chunks, sends tts_enabled=False for UI tail, and WS-only frame for TTS cutover."""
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

    # 1. Normal chunk: no split flags on assistant_response; both UI and TTS receive it.
    await mgr.handle_text_data("Hello there.", True)
    assert len(ws.sent) == 1
    assert ws.sent[0]["type"] == "assistant_response"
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
    assert ws.sent[2]["type"] == "assistant_response"
    assert ws.sent[2]["text"] == "Short spoken summary."
    assert ws.sent[2]["turn_id"] == "turn-42"
    assert ws.sent[2]["ui_enabled"] is False
    assert ws.sent[2]["tts_enabled"] is True
    assert ws.sent[2]["tts_cutover"] is True
    assert mgr.sync_message_queue.qsize() == sync_count_before_summary
    assert mgr._current_ai_turn_text == ai_text_before_summary
    assert tts_enqueued[-1] == ("turn-42", "Short spoken summary.")

    # 4. The reply was cut inside a code block, which is not spoken: the voice gets the closing fence
    #    before the summary, whether the prefix was already sent or still waits; the page gets only the summary.
    for ready in (True, False):
        tts_enqueued.clear()
        mgr.tts_ready = ready
        mgr._tts_replay_chunks = [("turn-41", "```"), ("turn-42", "Here it is.\n```js\n")]
        mgr.tts_pending_chunks = [] if ready else [("turn-42", "const a = 1;\n")]
        await mgr.handle_text_data("It sets a.", False, ui_enabled=False, tts_enabled=True, tts_cutover=True)
        got = tts_enqueued if ready else mgr.tts_pending_chunks
        assert got[-1] == ("turn-42", "\n```\nIt sets a.")
        assert ws.sent[-1]["text"] == "It sets a."

    # 5. What counts is whether the voice is inside a block, not how many fences went by.
    mgr.tts_ready = True
    mgr.tts_pending_chunks = []
    for said, sent in [
        ("```" + "x" * 300 + ".", "\n```\nSum."),
        ("Say ```a``` and ```b```, then ```c```", "Sum."),
        ("````md\n```\n", "\n````\nSum."),
        # Cut on the closing or the opening fence itself, its line not ended yet.
        ("Before.\n```py\nx = 1\n```", "\nSum."),
        ("Before.\n```py", "\n```\nSum."),
    ]:
        mgr._tts_replay_chunks = [("turn-42", said)]
        await mgr.handle_text_data("Sum.", False, ui_enabled=False, tts_enabled=True, tts_cutover=True)
        assert tts_enqueued[-1] == ("turn-42", sent)
        stripper = TtsMarkdownStripper()
        assert (stripper.feed(said) + stripper.feed(sent) + stripper.feed(" More.\nAnd more.")).endswith("Sum. More.\nAnd more.")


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


@pytest.mark.asyncio
async def test_legacy_ws_without_spoken_delta_cap_suppresses_spoken_only_frames_and_split_flags() -> None:
    """Legacy clients without caps=spoken_delta never receive ui_enabled=False assistant_response frames or split keys."""
    import re
    from queue import Queue
    from starlette.datastructures import QueryParams

    from main_logic.core.callback_render import ws_supports_capability

    # Verify capability parser handles Starlette QueryParams (comma/repeated), raw ASGI scope, and legacy absence.
    assert ws_supports_capability(SimpleNamespace(query_params=QueryParams("caps=task_outcome,spoken_delta")), "spoken_delta") is True
    assert ws_supports_capability(SimpleNamespace(query_params=QueryParams("caps=task_outcome&caps=spoken_delta")), "task_outcome") is True
    assert ws_supports_capability(SimpleNamespace(scope={"query_string": b"caps=spoken_delta"}), "spoken_delta") is True
    assert ws_supports_capability(SimpleNamespace(query_params=QueryParams("")), "spoken_delta") is False
    assert ws_supports_capability(SimpleNamespace(), "task_outcome") is False

    ws_legacy = _ConnectedWS(caps=None)
    tts_enqueued: list[tuple[str, str]] = []

    class _LegacyTurnHarness(TurnMixin):
        def __init__(self) -> None:
            self.lanlan_name = "Neko"
            self.master_name = "Master"
            self.websocket = ws_legacy
            self.websocket_lock = asyncio.Lock()
            self.use_tts = True
            self.tts_ready = True
            self.tts_thread = SimpleNamespace(is_alive=lambda: True)
            self.tts_cache_lock = asyncio.Lock()
            self.tts_pending_chunks: list[tuple[str, str]] = []
            self.tts_response_queue = Queue()
            self._takeover_active = False
            self.current_speech_id = "turn-legacy-7"
            self._active_text_request_id = "req-legacy"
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

    mgr = _LegacyTurnHarness()

    # 1. Normal chunk -> standard assistant_response, no split flags.
    await mgr.handle_text_data("Prefix.", True)
    assert len(ws_legacy.sent) == 1
    assert "ui_enabled" not in ws_legacy.sent[0]
    assert "tts_enabled" not in ws_legacy.sent[0]
    assert "tts_cutover" not in ws_legacy.sent[0]

    # 2. UI-only tail -> standard assistant_response without tts_enabled key; TTS skipped.
    await mgr.handle_text_data(" Full UI tail.", False, ui_enabled=True, tts_enabled=False)
    assert len(ws_legacy.sent) == 2
    assert "tts_enabled" not in ws_legacy.sent[1]
    assert tts_enqueued == [("turn-legacy-7", "Prefix.")]

    # 3. TTS-only summary cutover -> TTS speaks summary, WS emits NO duplicate assistant_response frame!
    await mgr.handle_text_data("Spoken summary.", False, ui_enabled=False, tts_enabled=True, tts_cutover=True)
    assert len(ws_legacy.sent) == 2
    assert tts_enqueued == [("turn-legacy-7", "Prefix."), ("turn-legacy-7", "Spoken summary.")]


def test_select_callbacks_within_token_budget_expands_role_placeholders() -> None:
    """_select_callbacks_within_token_budget expands {MASTER_NAME}/{LANLAN_NAME} before counting."""
    long_master = "Commander-of-the-Northern-Observatory-Station-Alpha-Seven"
    cb1 = {
        "origin": "task_result",
        "channel": "task_agent",
        "spoken_brief": ("{MASTER_NAME} " * 12).strip(),
    }
    cb2 = {
        "origin": "task_result",
        "channel": "task_agent",
        "spoken_brief": ("{MASTER_NAME} " * 12).strip(),
    }
    # Without placeholder expansion, each raw brief is tiny (~50 tok) so both fit in 260 tok.
    sel_raw, def_raw = _select_callbacks_within_token_budget([cb1, cb2], total_budget=260)
    assert len(sel_raw) == 2 and def_raw == []

    # With long master_name expanded, each brief expands near 200+ tok (+48 overhead),
    # so only the first fits in 260 tok and the second is safely deferred.
    sel_exp, def_exp = _select_callbacks_within_token_budget(
        [cb1, cb2],
        total_budget=260,
        character_name="Neko",
        master_name=long_master,
    )
    assert len(sel_exp) == 1
    assert len(def_exp) == 1


@pytest.mark.asyncio
async def test_handle_text_data_suppresses_spoken_only_frame_when_tts_enqueue_fails() -> None:
    """When _enqueue_tts_text_chunk raises on a ready worker, do not emit an orphan spoken-only WS frame."""
    import re
    from queue import Queue

    ws = _ConnectedWS()

    class _FailingTtsTurnHarness(TurnMixin):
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
            self.current_speech_id = "turn-err-1"
            self._active_text_request_id = "req-err"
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

        def _enqueue_tts_text_chunk(self, _sid: str, _text: str) -> None:
            raise RuntimeError("tts worker queue broken")

    mgr = _FailingTtsTurnHarness()
    await mgr.handle_text_data("Summary with broken TTS.", False, ui_enabled=False, tts_enabled=True, tts_cutover=True)
    assert ws.sent == []

    # Unready worker buffers into tts_pending_chunks -> spoken-only frame IS emitted normally.
    mgr.tts_ready = False
    await mgr.handle_text_data("Buffered summary.", False, ui_enabled=False, tts_enabled=True, tts_cutover=True)
    assert mgr.tts_pending_chunks == [("turn-err-1", "Buffered summary.")]
    assert len(ws.sent) == 1
    assert ws.sent[0]["text"] == "Buffered summary."
    assert ws.sent[0]["ui_enabled"] is False
    assert ws.sent[0]["tts_enabled"] is True
    assert ws.sent[0]["tts_cutover"] is True


def test_render_pending_extra_replies_by_origin_respects_spoken_flag() -> None:
    """Text-only hot-swap (spoken=False) preserves paths/URLs on ordinary events while still capping task_agent briefs."""
    long_url = "https://internal.example.com/very/long/debug/trace/path?token=xyz123456"
    event_entry = {
        "origin": "event",
        "status": "completed",
        "source_kind": "plugin",
        "source_name": "notifier",
        "summary": f"Exported C:\\Users\\alice\\docs\\report.pdf and {long_url}",
        "detail": "",
    }
    rendered_text_only = _render_pending_extra_replies_by_origin(
        [event_entry],
        lang="en",
        character_name="Neko",
        master_name="Master",
        spoken=False,
    )
    assert "C:\\Users\\alice\\docs\\report.pdf" in rendered_text_only
    assert long_url in rendered_text_only

    rendered_spoken = _render_pending_extra_replies_by_origin(
        [event_entry],
        lang="en",
        character_name="Neko",
        master_name="Master",
        spoken=True,
    )
    assert "C:\\Users\\alice" not in rendered_spoken
    assert "token=xyz123456" not in rendered_spoken

    long_task_entry = {
        "origin": "task_result",
        "channel": "task_agent",
        "source_kind": "task_agent",
        "source_name": "Research",
        "status": "completed",
        "summary": " ".join(f"finding{i}" for i in range(420)),
        "detail": "",
    }
    item_text_only = _format_voice_swap_item(
        long_task_entry,
        "en",
        character_name="Neko",
        master_name="Master",
        spoken=False,
    )
    assert count_tokens(item_text_only) <= TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS + 10


@pytest.mark.asyncio
async def test_send_spoken_only_delta_frame_drops_stale_turn_under_ws_lock() -> None:
    """_send_spoken_only_delta_frame drops the frame if current_speech_id rotates while waiting on websocket_lock."""
    import re

    ws = _ConnectedWS()

    class _SpokenDeltaHarness(TurnMixin):
        def __init__(self) -> None:
            self.lanlan_name = "Neko"
            self.websocket = ws
            self.websocket_lock = asyncio.Lock()
            self.current_speech_id = "turn-1"
            self._active_text_request_id = "req-1"
            self.emotion_pattern = re.compile(r"<(.*?)>")

    mgr = _SpokenDeltaHarness()

    # Hold websocket_lock while a spoken-only delta for turn-1 queues up, then rotate turn_id.
    async with mgr.websocket_lock:
        send_task = asyncio.create_task(
            mgr._send_spoken_only_delta_frame(
                "Stale cutover summary", turn_id="turn-1", tts_cutover=True
            )
        )
        await asyncio.sleep(0)
        mgr.current_speech_id = "turn-2"

    assert await send_task is False
    assert ws.sent == []

    # Matching current_speech_id sends normally.
    assert (
        await mgr._send_spoken_only_delta_frame(
            "Current turn summary", turn_id="turn-2", tts_cutover=True
        )
        is True
    )
    assert len(ws.sent) == 1
    assert ws.sent[0]["turn_id"] == "turn-2"
    assert ws.sent[0]["tts_cutover"] is True


@pytest.mark.asyncio
async def test_send_lanlan_response_checks_spoken_delta_cap_under_ws_lock_and_keeps_sync_queue_clean() -> None:
    """send_character_response checks spoken_delta cap under websocket_lock and never pollutes sync_message_queue."""
    import re
    from queue import Queue

    ws_capable = _ConnectedWS(caps="task_outcome,spoken_delta")
    ws_legacy = _ConnectedWS(caps=None)

    class _SwapWsHarness(TurnMixin):
        def __init__(self, initial_ws: Any) -> None:
            self.lanlan_name = "Neko"
            self.master_name = "Master"
            self.websocket = initial_ws
            self.websocket_lock = asyncio.Lock()
            self.current_speech_id = "turn-swap-1"
            self._active_text_request_id = "req-swap"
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

    # 1. Capable -> legacy swap while waiting on websocket_lock: legacy receives NO split flags, sync queue stays clean.
    mgr_to_legacy = _SwapWsHarness(ws_capable)
    async with mgr_to_legacy.websocket_lock:
        task_a = asyncio.create_task(
            mgr_to_legacy.send_character_response(
                "Tail text A", False, ui_enabled=True, tts_enabled=False
            )
        )
        await asyncio.sleep(0)
        mgr_to_legacy.websocket = ws_legacy
    assert await task_a is True
    assert len(ws_legacy.sent) == 1
    assert "tts_enabled" not in ws_legacy.sent[0]
    assert "ui_enabled" not in ws_legacy.sent[0]
    assert "tts_cutover" not in ws_legacy.sent[0]
    sync_item_a = mgr_to_legacy.sync_message_queue.get_nowait()["data"]
    assert "tts_enabled" not in sync_item_a
    assert "ui_enabled" not in sync_item_a
    assert "tts_cutover" not in sync_item_a

    # 2. Legacy -> capable swap while waiting on websocket_lock: capable receives tts_enabled=False, sync queue stays clean.
    ws_capable_2 = _ConnectedWS(caps="task_outcome,spoken_delta")
    mgr_to_capable = _SwapWsHarness(ws_legacy)
    async with mgr_to_capable.websocket_lock:
        task_b = asyncio.create_task(
            mgr_to_capable.send_character_response(
                "Tail text B", False, ui_enabled=True, tts_enabled=False
            )
        )
        await asyncio.sleep(0)
        mgr_to_capable.websocket = ws_capable_2
    assert await task_b is True
    assert len(ws_capable_2.sent) == 1
    assert ws_capable_2.sent[0]["tts_enabled"] is False
    sync_item_b = mgr_to_capable.sync_message_queue.get_nowait()["data"]
    assert "tts_enabled" not in sync_item_b
    assert "ui_enabled" not in sync_item_b
    assert "tts_cutover" not in sync_item_b


def test_callback_render_preserves_full_paths_in_text_mode_when_spoken_brief_missing() -> None:
    """Pure text mode (spoken=False) keeps full file paths for task_agent callbacks without spoken_brief while capping tokens."""
    cb = {
        "origin": "task_result",
        "channel": "task_agent",
        "source_kind": "task_agent",
        "source_name": "ConfigSync",
        "status": "completed",
        "summary": "Copied /home/alice/old/config.toml to /home/alice/new/config.toml",
        "detail": "",
        "delivery_mode": "proactive",
    }
    rendered_text = _build_callback_instruction(
        [cb], lang="en", character_name="Neko", master_name="Master", spoken=False
    )
    assert "/home/alice/old/config.toml" in rendered_text
    assert "/home/alice/new/config.toml" in rendered_text

    rendered_spoken = _build_callback_instruction(
        [cb], lang="en", character_name="Neko", master_name="Master", spoken=True
    )
    assert "/home/alice/old" not in rendered_spoken
    assert "/home/alice/new" not in rendered_spoken
    assert "config.toml" in rendered_spoken

    long_cb = {
        **cb,
        "summary": " ".join(f"item{i}" for i in range(420)),
    }
    rendered_long = _build_callback_instruction(
        [long_cb], lang="en", character_name="Neko", master_name="Master", spoken=False
    )
    assert count_tokens(rendered_long) <= TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS + 90


@pytest.mark.asyncio
async def test_send_spoken_only_delta_frame_times_out_without_blocking_tts_enqueue() -> None:
    """Display-socket backpressure or lock contention times out spoken-only WS delta without stalling TTS chunks."""
    import re
    from queue import Queue

    stalled_forever = asyncio.Event()

    class _StalledWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            await stalled_forever.wait()

    ws = _StalledWS()
    tts_enqueued: list[tuple[str, str]] = []

    class _BackpressureTurnHarness(TurnMixin):
        def __init__(self) -> None:
            self.lanlan_name = "Neko"
            self.master_name = "Master"
            self.websocket = ws
            self.websocket_lock = asyncio.Lock()
            self._spoken_only_delta_send_timeout_s = 0.03
            self.use_tts = True
            self.tts_ready = True
            self.tts_thread = SimpleNamespace(is_alive=lambda: True)
            self.tts_cache_lock = asyncio.Lock()
            self.tts_pending_chunks: list[tuple[str, str]] = []
            self.tts_response_queue = Queue()
            self._takeover_active = False
            self.current_speech_id = "turn-bp-1"
            self._active_text_request_id = "req-bp"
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

        def _enqueue_tts_text_chunk(self, sid: str, text: str) -> None:
            tts_enqueued.append((sid, text))

    mgr = _BackpressureTurnHarness()

    # 1. Stalled send_json times out quickly; both consecutive TTS summary chunks still enqueue cleanly.
    await asyncio.wait_for(
        mgr.handle_text_data(
            "Summary chunk 1.", False, ui_enabled=False, tts_enabled=True, tts_cutover=True
        ),
        timeout=0.5,
    )
    await asyncio.wait_for(
        mgr.handle_text_data(
            "Summary chunk 2.", False, ui_enabled=False, tts_enabled=True, tts_cutover=False
        ),
        timeout=0.5,
    )
    assert tts_enqueued == [
        ("turn-bp-1", "Summary chunk 1."),
        ("turn-bp-1", "Summary chunk 2."),
    ]
    assert ws.sent == []

    # 2. Held websocket_lock also times out cleanly and returns False without hanging.
    async with mgr.websocket_lock:
        ok = await asyncio.wait_for(
            mgr._send_spoken_only_delta_frame(
                "Locked chunk", turn_id="turn-bp-1", tts_cutover=True, timeout_s=0.03
            ),
            timeout=0.5,
        )
    assert ok is False


@pytest.mark.asyncio
async def test_plan_approval_uses_single_submitted_plan_copy_for_card_steps_and_archive(
    tmp_path: Path,
) -> None:
    """_cb_plan_approval uses one submitted_plan_copy snapshot across card plan_text, step count, and archive."""
    paths = HostPaths(tmp_path / "nekopower")
    ledger = Ledger(paths.ledger_db())
    await ledger.open()
    try:
        # 1. Trusted disk plan.md diverges from payload["plan_text"] -> disk copy wins everywhere.
        session_dir = tmp_path / "sess-plan-sync"
        session_dir.mkdir(parents=True, exist_ok=True)
        plan_file = session_dir / "plan.md"
        disk_plan = "# Updated Plan\n1. Inspect schema\n2. Apply migration\n3. Verify queries\n"
        plan_file.write_text(disk_plan, encoding="utf-8")

        comm_disk, _ = await ledger.create(
            lanlan_name="Neko",
            title="Migrate database",
            dispatch_text="Migrate database safely",
            source="dispatch",
            route="task_agent",
            session_dir=str(session_dir),
            lang="en",
        )
        ask_payloads: list[dict[str, Any]] = []

        class _PlanHarness(CallbacksMixin):
            def __init__(self, cid: str) -> None:
                self._ledger = ledger
                self._cid = cid

            def _at_work_in(self, _sid: str) -> str:
                return self._cid

            async def _ask(self, _cid: str, payload: dict[str, Any], **_kw: Any) -> dict[str, Any]:
                ask_payloads.append(payload)
                return {"text": "revise", "choice": None, "selected": None}

        harness_disk = _PlanHarness(comm_disk.id)
        await harness_disk._cb_plan_approval(
            "sess-1",
            {
                "plan_path": str(plan_file),
                "plan_text": "1. Stale payload draft",
                "summary": "Agent summary ignored",
            },
        )
        assert len(ask_payloads) == 1
        assert ask_payloads[0]["plan_text"] == disk_plan
        assert ask_payloads[0]["plan_steps"] == 3
        archive_disk = await ledger.get_commission_archive(comm_disk.id)
        assert archive_disk is not None
        assert archive_disk.plan_copy == disk_plan
        assert archive_disk.plan_approved_at is None

        # 2. Missing disk file -> falls back uniformly to payload plan_text.strip() everywhere.
        comm_fallback, _ = await ledger.create(
            lanlan_name="Neko",
            title="Fallback plan",
            dispatch_text="Fallback plan goal",
            source="dispatch",
            route="task_agent",
            session_dir=str(session_dir),
            lang="en",
        )
        ask_payloads.clear()
        harness_fallback = _PlanHarness(comm_fallback.id)
        payload_plan = "1. Prepare draft\n2. Run checks"
        await harness_fallback._cb_plan_approval(
            "sess-2",
            {
                "plan_path": str(session_dir / "missing.md"),
                "plan_text": f"  {payload_plan}  \n",
            },
        )
        assert len(ask_payloads) == 1
        assert ask_payloads[0]["plan_text"] == payload_plan
        assert ask_payloads[0]["plan_steps"] == 2
        archive_fallback = await ledger.get_commission_archive(comm_fallback.id)
        assert archive_fallback is not None
        assert archive_fallback.plan_copy == payload_plan
    finally:
        await ledger.close()


def test_is_spoken_callback_delivery_and_swap_prime_respect_explicit_target_use_tts_over_outgoing_disabled_key() -> None:
    """Explicit target use_tts=True (e.g. hot-swap pending_use_tts) is not overridden by outgoing _tts_runtime_key=('disabled',)."""
    offline_session = OmniOfflineClient.__new__(OmniOfflineClient)
    mgr = SimpleNamespace(
        session=offline_session,
        pending_session=offline_session,
        use_tts=True,
        pending_use_tts=True,
        _pending_tts_disabled=False,
        _tts_runtime_key=("disabled",),
        input_mode="text",
        _is_spoken_callback_delivery=ProactiveMixin._is_spoken_callback_delivery,
    )
    # Outgoing session (use_tts=None) still respects its own _tts_runtime_key=("disabled",).
    assert ProactiveMixin._is_spoken_callback_delivery(mgr) is False
    # Explicit target use_tts=True (re-enabled TTS on hot-swap target) is NOT masked by outgoing key.
    assert ProactiveMixin._is_spoken_callback_delivery(mgr, session=offline_session, use_tts=True) is True
    assert LifecycleMixin._swap_prime_spoken_delivery(mgr) is True

    # When target session's config has DISABLE_TTS=True, swap prime resolves to text-only (False).
    mgr._pending_tts_disabled = True
    assert LifecycleMixin._swap_prime_spoken_delivery(mgr) is False


def test_call_select_callbacks_within_token_budget_supports_legacy_two_arg_stubs() -> None:
    """call_select_callbacks_within_token_budget forwards role kwargs to native selector and stays compatible with 2-arg monkeypatches."""
    from main_logic.core.callback_render import call_select_callbacks_within_token_budget

    cb_a = {"origin": "task_result", "channel": "task_agent", "spoken_brief": "Alpha"}
    cb_b = {"origin": "task_result", "channel": "task_agent", "spoken_brief": "Beta"}

    # 1. Native fast path forwards character_name / master_name.
    sel_native, def_native = call_select_callbacks_within_token_budget(
        _select_callbacks_within_token_budget,
        [cb_a, cb_b],
        1000,
        character_name="Neko",
        master_name="Master",
    )
    assert sel_native == [cb_a, cb_b] and def_native == []

    # 2. Legacy 2-argument lambda monkeypatch (as in test_hot_swap_cancellation.py).
    sel_legacy, def_legacy = call_select_callbacks_within_token_budget(
        lambda callbacks, budget: (callbacks[:1], list(callbacks[1:])),
        [cb_a, cb_b],
        1000,
        character_name="Neko",
        master_name="Master",
    )
    assert sel_legacy == [cb_a] and def_legacy == [cb_b]

    # 3. Partial-kw and **kwargs stubs receive only the keyword arguments they accept.
    seen_partial: dict[str, Any] = {}

    def _partial_stub(callbacks, budget, *, character_name=""):
        seen_partial["character_name"] = character_name
        return callbacks, []

    call_select_callbacks_within_token_budget(
        _partial_stub,
        [cb_a],
        500,
        character_name="Neko",
        master_name="Master",
    )
    assert seen_partial == {"character_name": "Neko"}

    seen_varkw: dict[str, Any] = {}

    def _varkw_stub(callbacks, budget, **kwargs):
        seen_varkw.update(kwargs)
        return callbacks, []

    call_select_callbacks_within_token_budget(
        _varkw_stub,
        [cb_a],
        500,
        character_name="Neko",
        master_name="Master",
    )
    assert seen_varkw == {"character_name": "Neko", "master_name": "Master"}
