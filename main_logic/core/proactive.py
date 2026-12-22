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
"""Proactive delivery for ``LLMSessionManager``: agent callbacks, topic
hooks, voice nudges, screenshot staging, playback gating, and the
prepare/feed/finish proactive delivery protocol.

Method-only mixin: every instance attribute is assigned in
``LLMSessionManager.__init__`` (``main_logic.core.manager``).
"""

import asyncio
import time  # noqa: F401 - late-bound by proactive_stream
from typing import Any, Callable, Optional
from main_logic.omni_realtime_client import (
    MultimodalTurnDelivery,
    OmniRealtimeClient,
    RealtimeImagePayloadTooLargeError,  # noqa: F401 - late-bound by proactive_stream
    new_client_item_id,  # noqa: F401 - late-bound by proactive_stream
)
from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.session_state import (
    ProactivePhase,  # noqa: F401 - late-bound by proactive_stream
    SessionEvent,  # noqa: F401 - late-bound by proactive_stream
    rotate_manager_speech_id,  # noqa: F401 - late-bound by proactive_stream
    session_reply_in_progress,  # noqa: F401 - late-bound by proactive_stream
)
from main_logic.agent_event_bus import (
    conversation_reply_origin,  # noqa: F401 - late-bound by proactive_stream
    conversation_reply_observation,  # noqa: F401 - late-bound by proactive_stream
)
from main_logic.proactive_delivery import (
    PASSIVE_MEDIA_BUDGET_DEFERRED_KEY,
    PASSIVE_MEDIA_MAX_RETRIES,
    PASSIVE_MEDIA_RETRY_KEY,
    PASSIVE_MEDIA_TRANSIENT_KEY,
    CALLBACK_ACTION_KEY,
    CALLBACK_EXPIRES_AT_KEY,
    DELIVERY_ACK_FUTURE_KEY,
    DELIVERY_RETRACTED_KEY,
    SWAP_PRIME_DELIVERY_CLAIM_KEY,
    VOICE_DELIVERY_COMMITTED_KEY,
    callback_is_expired,
    resolve_callback_delivery_ack,
    split_callbacks_by_image_budget,
)
# Capture checks and delivery hooks are read through this module.
from config import ANTI_REPEAT_EXEMPT_SOURCE_TAGS  # noqa: F401
from config.prompts._gender import prompt_character
from services.chat_sync.source import mark_turn_origin  # noqa: F401
from utils.llm_client import AIMessage  # noqa: F401
from utils.loopback import is_direct_loopback_peer  # noqa: F401
from utils.language_utils import normalize_language_code, get_global_language_full
from utils.desktop_capture import capture_desktop_screenshot  # noqa: F401 - late-bound from proactive_context
from uuid import uuid4
from ._shared import (
    _VOICE_PROACTIVE_ACK_GRACE_S,  # noqa: F401 - late-bound by proactive_stream
    logger,
    _proactive_expected_sid,  # noqa: F401 - late-bound by proactive_stream
    _proactive_expected_engagement,  # noqa: F401 - late-bound by proactive_stream
    _proactive_turn_end_kind,  # noqa: F401 - late-bound by proactive_stream
    _proactive_published_text_chunks,  # noqa: F401 - late-bound by proactive_stream
    FreshScreenshot,
    _PendingScreenshot,  # noqa: F401 - late-bound by proactive_context
    _screenshot_requests,  # noqa: F401 - late-bound by proactive_context
)
from .callback_render import (
    _VOICE_OUTCOME_ATTACH_WAIT_S,
    _build_callback_instruction,
    _select_callbacks_within_token_budget,
    call_select_callbacks_within_token_budget,
)
from .push_scope import push_scope  # noqa: F401 - late-bound by proactive_stream
from .task_outcome import ManagerTaskOutcomeHost, TaskOutcomeCoordinator
from .proactive_context import ProactiveContextAssembler
from .proactive_stream import ProactiveDeliveryCoordinator
from .callback_voice import stream_callback_media


class ProactiveMixin:
    """Proactive delivery methods (see module docstring)."""

    @property
    def proactive_context_assembler(self) -> ProactiveContextAssembler:
        return ProactiveContextAssembler.for_manager(self)

    @property
    def proactive_delivery_coordinator(self) -> ProactiveDeliveryCoordinator:
        return ProactiveDeliveryCoordinator.for_manager(self)

    @staticmethod
    def _needs_separate_opener(callback: Any) -> bool:
        """Only the dedicated speech-only prompt can consume a prepared report."""
        return (
            isinstance(callback, dict)
            and callback.get("channel") == "topic_hook"
            and callback.get("_speech_only") is True
        )

    @property
    def websocket(self) -> Any:
        """Current display-plane WebSocket attached to this session manager."""
        return getattr(self, "_websocket_slot", None)

    @websocket.setter
    def websocket(self, value: Any) -> None:
        self._websocket_slot = value
        if value is not None:
            ProactiveMixin._schedule_flush_pending_task_outcomes(self)

    @staticmethod
    def _create_task_outcome_coordinator(mgr: Any) -> TaskOutcomeCoordinator:
        """Construct a ``TaskOutcomeCoordinator`` bound to ``mgr`` with late module hooks."""
        host = ManagerTaskOutcomeHost(
            mgr,
            default_owner_cls=ProactiveMixin,
            get_running_loop=lambda: asyncio.get_running_loop(),
            get_voice_attach_wait_s=lambda: float(_VOICE_OUTCOME_ATTACH_WAIT_S),
        )
        return TaskOutcomeCoordinator(host)

    @staticmethod
    def _ensure_task_outcome_coordinator(mgr: Any) -> TaskOutcomeCoordinator:
        """Return ``mgr``'s ``TaskOutcomeCoordinator``, lazily initializing for bare test stubs."""
        mgr_dict = getattr(mgr, "__dict__", None)
        if isinstance(mgr_dict, dict):
            existing = mgr_dict.get("_task_outcome")
            if isinstance(existing, TaskOutcomeCoordinator):
                return existing
            coord = ProactiveMixin._create_task_outcome_coordinator(mgr)
            drop_legacy_keys = isinstance(mgr, ProactiveMixin)
            if "_task_outcome_generation" in mgr_dict:
                raw_gen = (
                    mgr_dict.pop("_task_outcome_generation")
                    if drop_legacy_keys
                    else mgr_dict["_task_outcome_generation"]
                )
                coord.generation = int(raw_gen or 0)
            if "_tracked_task_outcome_callbacks" in mgr_dict:
                raw_tracked = (
                    mgr_dict.pop("_tracked_task_outcome_callbacks")
                    if drop_legacy_keys
                    else mgr_dict["_tracked_task_outcome_callbacks"]
                )
                if isinstance(raw_tracked, dict):
                    coord.tracked_callbacks = raw_tracked
            if "_pending_task_outcome_commits" in mgr_dict:
                raw_pending = (
                    mgr_dict.pop("_pending_task_outcome_commits")
                    if drop_legacy_keys
                    else mgr_dict["_pending_task_outcome_commits"]
                )
                if isinstance(raw_pending, dict):
                    coord.pending_commits = raw_pending
            if "_flushing_pending_task_outcomes" in mgr_dict:
                raw_flushing = (
                    mgr_dict.pop("_flushing_pending_task_outcomes")
                    if drop_legacy_keys
                    else mgr_dict["_flushing_pending_task_outcomes"]
                )
                coord.flushing_pending = bool(raw_flushing)
            if "_pending_task_outcome_flush_task" in mgr_dict:
                coord.flush_task = (
                    mgr_dict.pop("_pending_task_outcome_flush_task")
                    if drop_legacy_keys
                    else mgr_dict["_pending_task_outcome_flush_task"]
                )
            if "_pending_task_outcome_reflush_requested" in mgr_dict:
                raw_reflush = (
                    mgr_dict.pop("_pending_task_outcome_reflush_requested")
                    if drop_legacy_keys
                    else mgr_dict["_pending_task_outcome_reflush_requested"]
                )
                coord.reflush_requested = bool(raw_reflush)
            if "_pending_voice_outcome_attaches" in mgr_dict:
                raw_attaches = (
                    mgr_dict.pop("_pending_voice_outcome_attaches")
                    if drop_legacy_keys
                    else mgr_dict["_pending_voice_outcome_attaches"]
                )
                if isinstance(raw_attaches, list):
                    coord.pending_voice_attaches = raw_attaches
            if "_voice_reply_turn_seq" in mgr_dict:
                raw_reply_seq = (
                    mgr_dict.pop("_voice_reply_turn_seq")
                    if drop_legacy_keys
                    else mgr_dict["_voice_reply_turn_seq"]
                )
                coord.voice_reply_turn_seq = int(raw_reply_seq or 0)
            if "_last_voice_reply_turn_id" in mgr_dict:
                coord.last_voice_reply_turn_id = (
                    mgr_dict.pop("_last_voice_reply_turn_id")
                    if drop_legacy_keys
                    else mgr_dict["_last_voice_reply_turn_id"]
                )
            if "_voice_user_input_seq" in mgr_dict:
                raw_user_seq = (
                    mgr_dict.pop("_voice_user_input_seq")
                    if drop_legacy_keys
                    else mgr_dict["_voice_user_input_seq"]
                )
                coord.voice_user_input_seq = int(raw_user_seq or 0)
            mgr_dict["_task_outcome"] = coord
            return coord
        existing = getattr(mgr, "_task_outcome", None)
        if isinstance(existing, TaskOutcomeCoordinator):
            return existing
        coord = ProactiveMixin._create_task_outcome_coordinator(mgr)
        setattr(mgr, "_task_outcome", coord)
        return coord

    def _init_task_outcome_coordinator(self) -> TaskOutcomeCoordinator:
        """Create and bind the explicit ``TaskOutcomeCoordinator`` collaborator."""
        coord = ProactiveMixin._create_task_outcome_coordinator(self)
        self._task_outcome = coord
        return coord

    @property
    def task_outcome_coordinator(self) -> TaskOutcomeCoordinator:
        """Explicit collaborator owning ``task_outcome`` companion-card lifecycle."""
        return ProactiveMixin._ensure_task_outcome_coordinator(self)

    @property
    def _task_outcome_generation(self) -> int:
        return ProactiveMixin._ensure_task_outcome_coordinator(self).generation

    @_task_outcome_generation.setter
    def _task_outcome_generation(self, value: int) -> None:
        ProactiveMixin._ensure_task_outcome_coordinator(self).generation = int(value or 0)

    @property
    def _tracked_task_outcome_callbacks(self) -> dict[str, dict[str, Any]]:
        return ProactiveMixin._ensure_task_outcome_coordinator(self).tracked_callbacks

    @_tracked_task_outcome_callbacks.setter
    def _tracked_task_outcome_callbacks(self, value: Any) -> None:
        ProactiveMixin._ensure_task_outcome_coordinator(self).tracked_callbacks = (
            value if isinstance(value, dict) else {}
        )

    @property
    def _pending_task_outcome_commits(self) -> dict[str, dict[str, Any]]:
        return ProactiveMixin._ensure_task_outcome_coordinator(self).pending_commits

    @_pending_task_outcome_commits.setter
    def _pending_task_outcome_commits(self, value: Any) -> None:
        ProactiveMixin._ensure_task_outcome_coordinator(self).pending_commits = (
            value if isinstance(value, dict) else {}
        )

    @property
    def _flushing_pending_task_outcomes(self) -> bool:
        return ProactiveMixin._ensure_task_outcome_coordinator(self).flushing_pending

    @_flushing_pending_task_outcomes.setter
    def _flushing_pending_task_outcomes(self, value: bool) -> None:
        ProactiveMixin._ensure_task_outcome_coordinator(self).flushing_pending = bool(value)

    @property
    def _pending_task_outcome_flush_task(self) -> Any:
        return ProactiveMixin._ensure_task_outcome_coordinator(self).flush_task

    @_pending_task_outcome_flush_task.setter
    def _pending_task_outcome_flush_task(self, value: Any) -> None:
        ProactiveMixin._ensure_task_outcome_coordinator(self).flush_task = value

    @property
    def _pending_task_outcome_reflush_requested(self) -> bool:
        return ProactiveMixin._ensure_task_outcome_coordinator(self).reflush_requested

    @_pending_task_outcome_reflush_requested.setter
    def _pending_task_outcome_reflush_requested(self, value: bool) -> None:
        ProactiveMixin._ensure_task_outcome_coordinator(self).reflush_requested = bool(value)

    @property
    def _pending_voice_outcome_attaches(self) -> list[dict[str, Any]]:
        return ProactiveMixin._ensure_task_outcome_coordinator(self).pending_voice_attaches

    @_pending_voice_outcome_attaches.setter
    def _pending_voice_outcome_attaches(self, value: Any) -> None:
        ProactiveMixin._ensure_task_outcome_coordinator(self).pending_voice_attaches = (
            value if isinstance(value, list) else []
        )

    @property
    def _voice_reply_turn_seq(self) -> int:
        return ProactiveMixin._ensure_task_outcome_coordinator(self).voice_reply_turn_seq

    @_voice_reply_turn_seq.setter
    def _voice_reply_turn_seq(self, value: int) -> None:
        ProactiveMixin._ensure_task_outcome_coordinator(self).voice_reply_turn_seq = int(value or 0)

    @property
    def _last_voice_reply_turn_id(self) -> str | None:
        return ProactiveMixin._ensure_task_outcome_coordinator(self).last_voice_reply_turn_id

    @_last_voice_reply_turn_id.setter
    def _last_voice_reply_turn_id(self, value: str | None) -> None:
        ProactiveMixin._ensure_task_outcome_coordinator(self).last_voice_reply_turn_id = value

    @property
    def _voice_user_input_seq(self) -> int:
        return ProactiveMixin._ensure_task_outcome_coordinator(self).voice_user_input_seq

    @_voice_user_input_seq.setter
    def _voice_user_input_seq(self, value: int) -> None:
        ProactiveMixin._ensure_task_outcome_coordinator(self).voice_user_input_seq = int(value or 0)

    def _schedule_flush_pending_task_outcomes(self) -> bool:
        """Non-blockingly schedule a single-flight flush of buffered ``task_outcome`` commits.

        Triggered automatically whenever a ``task_outcome``-capable WebSocket is
        attached (including bare reconnects in ``websocket_router`` with no new
        turn or pending LLM callbacks), during session startup, and on LLM drain.
        """
        mgr_dict = getattr(self, "__dict__", None)
        if isinstance(mgr_dict, dict):
            coord = mgr_dict.get("_task_outcome")
            if not isinstance(coord, TaskOutcomeCoordinator):
                raw_pending = mgr_dict.get("_pending_task_outcome_commits")
                if not isinstance(raw_pending, dict) or not raw_pending:
                    return False
                coord = ProactiveMixin._ensure_task_outcome_coordinator(self)
        else:
            coord = ProactiveMixin._ensure_task_outcome_coordinator(self)
        return coord.schedule_flush_pending_commits()

    @staticmethod
    def _is_spoken_callback_delivery(
        mgr: Any,
        *,
        session: Any = None,
        use_tts: Any = None,
    ) -> bool:
        """Return True when the target session speaks replies aloud.

        Covers Realtime native audio, Realtime + external TTS, independent ASR,
        and text mode with external TTS enabled (unless explicitly disabled via
        ``DISABLE_TTS``). When ``use_tts`` is explicitly passed (e.g., hot-swap
        target ``pending_use_tts``), it already reflects the target session's
        TTS routing and must not be overridden by the outgoing session's
        ``_tts_runtime_key``.
        """
        target_session = session if session is not None else getattr(mgr, "session", None)
        if isinstance(target_session, OmniRealtimeClient):
            return True
        if use_tts is None:
            if bool(getattr(mgr, "use_tts", False)):
                if getattr(mgr, "_tts_runtime_key", None) == ("disabled",):
                    return False
                return True
        else:
            if bool(use_tts):
                return True
        return getattr(mgr, "input_mode", None) == "audio"

    @staticmethod
    def _callback_has_task_outcome(cb: Any) -> bool:
        """Return True iff ``cb`` carries a valid ``task_outcome`` block and delivery id."""
        return TaskOutcomeCoordinator.callback_has_task_outcome(cb)

    @staticmethod
    def _is_same_commission_card_replacement(old_cb: Any, new_cb: Any) -> bool:
        """Return True iff ``new_cb`` replaces ``old_cb`` for the same commission WITH a companion card."""
        return TaskOutcomeCoordinator.is_same_commission_card_replacement(old_cb, new_cb)

    def _get_task_outcome_generation(self) -> int:
        """Return the current conversation generation for companion-card invalidation."""
        return ProactiveMixin._ensure_task_outcome_coordinator(self).get_generation()

    def _bump_task_outcome_generation(self) -> int:
        """Increment conversation generation so delayed commits from cleared turns become no-ops."""
        return ProactiveMixin._ensure_task_outcome_coordinator(self).bump_generation()

    def _track_task_outcome_callback(self, cb: Any) -> None:
        """Track a staged/uncommitted task_outcome callback across queues and takeover sinks."""
        if not TaskOutcomeCoordinator.callback_has_task_outcome(cb):
            return
        ProactiveMixin._ensure_task_outcome_coordinator(self).track_callback(cb)

    def _untrack_task_outcome_delivery(self, delivery_id: str) -> None:
        """Remove a confirmed delivery_id from tracked and pending-retry tables."""
        ProactiveMixin._ensure_task_outcome_coordinator(self).untrack_delivery(delivery_id)

    def _remember_pending_task_outcome_commit(
        self,
        delivery_id: str,
        block: dict[str, Any],
        *,
        cb: dict[str, Any] | None = None,
        generation: int | None = None,
    ) -> None:
        """Buffer an undelivered standalone ``task_outcome`` commit for retry after WS reconnect."""
        ProactiveMixin._ensure_task_outcome_coordinator(self).remember_pending_commit(
            delivery_id,
            block,
            cb=cb,
            generation=generation,
        )

    def _maybe_schedule_flush_after_ws_switch(self, failed_ws: Any) -> bool:
        """Schedule a single-flight flush only when ``self.websocket`` switched to a new capable socket."""
        return ProactiveMixin._ensure_task_outcome_coordinator(
            self
        ).maybe_schedule_flush_after_ws_switch(failed_ws)

    async def flush_pending_task_outcome_commits(
        self, *, exclude_delivery_id: str | None = None
    ) -> int:
        """Retry standalone ``task_outcome`` commits buffered while WebSocket was offline."""
        return await ProactiveMixin._ensure_task_outcome_coordinator(
            self
        ).flush_pending_commits(exclude_delivery_id=exclude_delivery_id)

    async def stage_task_outcome(
        self,
        delivery_id: str,
        block: dict[str, Any],
        *,
        expected_generation: Optional[int] = None,
    ) -> bool:
        """Stage a ``task_outcome`` companion card on the connected chat WebSocket."""
        return await ProactiveMixin._ensure_task_outcome_coordinator(self).stage_task_outcome(
            delivery_id,
            block,
            expected_generation=expected_generation,
        )

    async def commit_task_outcome(
        self,
        delivery_id: str,
        *,
        mode: str,
        turn_id: str | None = None,
        block: dict[str, Any] | None = None,
        expected_generation: Optional[int] = None,
    ) -> bool:
        """Commit or withdraw a staged ``task_outcome`` card over WebSocket."""
        return await ProactiveMixin._ensure_task_outcome_coordinator(self).commit_task_outcome(
            delivery_id,
            mode=mode,
            turn_id=turn_id,
            block=block,
            expected_generation=expected_generation,
        )

    async def _acommit_callback_task_outcome(
        self,
        cb: Any,
        *,
        mode: str,
        turn_id: str | None = None,
        expected_generation: int | None = None,
    ) -> bool:
        """Idempotently commit one callback's ``task_outcome`` companion card."""
        return await ProactiveMixin._ensure_task_outcome_coordinator(self).commit_callback(
            cb,
            mode=mode,
            turn_id=turn_id,
            expected_generation=expected_generation,
        )

    async def _acommit_callbacks_task_outcomes(
        self,
        callbacks: list,
        *,
        mode: str,
        turn_id: str | None = None,
        expected_generation: int | None = None,
    ) -> None:
        """Commit staged ``task_outcome`` blocks for a batch of callbacks in order."""
        await ProactiveMixin._ensure_task_outcome_coordinator(self).commit_callbacks(
            callbacks,
            mode=mode,
            turn_id=turn_id,
            expected_generation=expected_generation,
        )

    def _schedule_callback_task_outcome_commit(
        self,
        callbacks: Any,
        *,
        mode: str,
        turn_id: str | None = None,
        expected_generation: int | None = None,
    ) -> None:
        """Schedule non-blocking ``task_outcome_commit`` frames from synchronous hooks."""
        ProactiveMixin._ensure_task_outcome_coordinator(self).schedule_callback_commit(
            callbacks,
            mode=mode,
            turn_id=turn_id,
            expected_generation=expected_generation,
        )

    def _cancel_pending_voice_outcome_attaches(self) -> None:
        """Cancel and discard all pending voice-response card attach waiters."""
        ProactiveMixin._ensure_task_outcome_coordinator(self).cancel_pending_voice_attaches()

    def _resolve_pending_voice_outcome_attaches(
        self,
        *,
        mode: str,
        turn_id: str | None = None,
    ) -> int:
        """Flush all pending voice-response card attach waiters for the current generation."""
        return ProactiveMixin._ensure_task_outcome_coordinator(
            self
        ).resolve_pending_voice_attaches(mode=mode, turn_id=turn_id)

    def _note_voice_reply_turn_emitted(self, turn_id: str | None) -> None:
        """Record an emitted AI response turn id and attach any waiting voice outcome cards."""
        ProactiveMixin._ensure_task_outcome_coordinator(
            self
        ).note_voice_reply_turn_emitted(turn_id)

    def _note_voice_user_input_interrupted(self) -> None:
        """Record a real user utterance and degrade pending voice outcome attaches to standalone."""
        ProactiveMixin._ensure_task_outcome_coordinator(
            self
        ).note_voice_user_input_interrupted()

    def _note_voice_response_completed(self) -> None:
        """Degrade any still-waiting voice outcome attaches (e.g. audio-only reply) to standalone."""
        ProactiveMixin._ensure_task_outcome_coordinator(
            self
        ).note_voice_response_completed()

    def _defer_voice_outcome_attach(
        self,
        batch: list[dict],
        *,
        generation: int,
    ) -> None:
        """Hold acknowledged voice outcome cards until the actual AI response turn id is emitted."""
        ProactiveMixin._ensure_task_outcome_coordinator(self).defer_voice_attach(
            batch,
            generation=generation,
        )

    def _collect_tracked_task_outcome_callbacks(self) -> list[dict]:
        """Gather uncommitted task_outcome callbacks across queues and takeover sinks."""
        return ProactiveMixin._ensure_task_outcome_coordinator(
            self
        ).collect_tracked_callbacks()

    def _clear_withdrawn_card_output_hint(self, cb: dict, delivery_id: str) -> None:
        """Strip stale card-bound ``output_hint`` after withdrawing a staged card."""
        ProactiveMixin._ensure_task_outcome_coordinator(
            self
        ).clear_withdrawn_card_output_hint(cb, delivery_id)

    def invalidate_staged_task_outcomes_for_reset(self) -> list[str]:
        """Synchronously advance conversation generation on ``new=True`` reset."""
        return ProactiveMixin._ensure_task_outcome_coordinator(
            self
        ).invalidate_staged_for_reset()

    def schedule_withdraw_task_outcomes_after_reset(self, *, timeout_s: float = 1.0) -> int:
        """Synchronously revoke card eligibility and dispatch withdraw frames in a bounded background task."""
        return ProactiveMixin._ensure_task_outcome_coordinator(
            self
        ).schedule_withdraw_after_reset(timeout_s=timeout_s)

    async def withdraw_staged_task_outcomes(self, *, mark_committed: bool = True) -> int:
        """Withdraw uncommitted staged ``task_outcome`` cards on character switch or chat clear."""
        return await ProactiveMixin._ensure_task_outcome_coordinator(
            self
        ).withdraw_staged(mark_committed=mark_committed)

    @staticmethod
    def _callback_reply_origin(callbacks: list) -> dict[str, object]:
        """Project only provenance established on every callback in this batch."""
        def is_plugin_callback(callback: object) -> bool:
            if not isinstance(callback, dict) or callback.get("source_kind") != "plugin":
                return False
            channel = callback.get("channel")
            return isinstance(channel, str) and (channel == "plugin" or channel.startswith("plugin:"))

        def shared_nonempty(field: str) -> str | None:
            values = [callback.get(field) for callback in callbacks]
            if any(not isinstance(value, str) or not value.strip() for value in values):
                return None
            normalized = {value.strip() for value in values}
            return next(iter(normalized)) if len(normalized) == 1 else None

        all_plugin = bool(callbacks) and all(is_plugin_callback(callback) for callback in callbacks)
        all_tasks = bool(callbacks) and all(
            isinstance(callback, dict)
            and callback.get("origin") == "task_result"
            and not is_plugin_callback(callback)
            for callback in callbacks
        )
        return {
            "kind": "plugin" if all_plugin else "agent",
            "is_proactive": True,
            "plugin_id": shared_nonempty("source_name") if all_plugin else None,
            "task_id": shared_nonempty("task_id") if all_tasks else None,
        }

    def update_proactive_vision_consent(self, enabled: bool) -> None:
        """Apply live browser consent without granting persisted permission."""
        return ProactiveContextAssembler.for_manager(self).update_proactive_vision_consent(enabled)

    def invalidate_proactive_vision_rounds(self) -> None:
        """End the screen access of proactive rounds already in flight."""
        return ProactiveContextAssembler.for_manager(self).invalidate_proactive_vision_rounds()

    def _proactive_round_owned(self, round_id: str | None) -> bool:
        return ProactiveDeliveryCoordinator.for_manager(self)._proactive_round_owned(round_id)

    async def _proactive_screenshot_declined(self) -> bool:
        return await ProactiveContextAssembler.for_manager(self)._proactive_screenshot_declined()

    @staticmethod
    def _terminal_callback_image_rejections() -> frozenset[str]:
        return frozenset({
            "analysis_empty",
            "invalid_payload",
            "payload_too_large",
        })

    def note_user_engagement(self, *, at: float | None = None) -> None:
        """Record a genuine user interaction for silence-aware proactive guards."""
        return ProactiveContextAssembler.for_manager(self).note_user_engagement(at=at)

    def _park_proactive_for_goodbye(self) -> None:
        """While cat-mode silent, move the manager's pending-release callbacks into the persistent queue, so nothing is dropped or released on timeout during the silence."""
        try:
            leftover = self.proactive_manager.drain_pending()
            for callback in leftover:
                self.enqueue_agent_callback(callback)
            self._schedule_callback_task_outcome_commit(leftover, mode="standalone")
            self.proactive_manager.reset_gate()
            if leftover:
                logger.info("[%s] goodbye_silent parked proactive callbacks n=%d", self.lanlan_name, len(leftover))
        except Exception:
            logger.exception("[%s] goodbye_silent proactive park failed", self.lanlan_name)

    # Called by main service to update Agent-mode switches.
    def update_agent_flags(self, flags: dict):
        was_on = bool((getattr(self, "agent_flags", None) or {}).get('agent_enabled', False))
        try:
            for k in [
                'agent_enabled',
                'computer_use_enabled',
                'browser_use_enabled',
                'headless_browser_enabled',
                'user_plugin_enabled',
            ]:
                if k in flags and isinstance(flags[k], bool):
                    self.agent_flags[k] = flags[k]
        except Exception:
            # Malformed flags payload — keep the current flags.
            pass
        # The two task tools follow the switches: they are offered to the
        # model only while NekoPower is on, so a session without it does not
        # pay for their definitions. Only an actual change touches the live
        # session's tool list.
        try:
            if self._register_task_tools():
                self._fire_task(self._sync_tools_to_active_session())
        except Exception:
            logger.debug("[%s] task tools not re-registered after a flag update", self.lanlan_name, exc_info=True)
        # Switched on while a session is up (the panel, or the enable_nekopower card): that
        # session opened with NekoPower off and says so, and Gemini Live fixes its tools at
        # connect. It is renewed (owner, 2026-11-27). The switch is written here before the
        # agent process takes the command; taken back (or switched off again) meanwhile, the
        # renewal is dropped with the session it prepared.
        try:
            now_on = bool(self.agent_flags.get('agent_enabled'))
            if not was_on and now_on:
                self._nekopower_on_count = getattr(self, "_nekopower_on_count", 0) + 1
                if self.session is not None and self.is_active:
                    self._renew_for_nekopower_on()
            elif was_on and not now_on:
                self._drop_nekopower_renewal()
        except Exception:
            logger.debug("[%s] session not renewed after NekoPower came on", self.lanlan_name, exc_info=True)

    # ------------------------------------------------------------------
    # Voice-chat proactive text trigger (dedicated path)
    # ------------------------------------------------------------------

    async def trigger_voice_proactive_nudge(
        self,
        *,
        language: str | None = None,
        allow_vision: bool = True,
        vision_consent_epoch: int | None = None,
        still_allowed: Callable[[], bool] | None = None,
    ) -> bool:
        """Inject a voice nudge under the shared callback lock and live consent checks."""
        return await ProactiveDeliveryCoordinator.for_manager(self).trigger_voice_proactive_nudge(
            language=language, allow_vision=allow_vision,
            vision_consent_epoch=vision_consent_epoch, still_allowed=still_allowed,
        )

    # ------------------------------------------------------------------
    # Proactive streaming helpers (Phase 2 streaming TTS +complete-text delivery).
    # ------------------------------------------------------------------

    async def request_fresh_screenshot(
        self, timeout: float = 3.0, *, allow_backend_fallback: bool = True,
        request_id: str | None = None,
    ) -> FreshScreenshot:
        """Capture the current screen subject to request ownership and live consent."""
        return await ProactiveContextAssembler.for_manager(self).request_fresh_screenshot(
            timeout,
            allow_backend_fallback=allow_backend_fallback,
            request_id=request_id,
        )

    async def _capture_fresh_screenshot(
        self, timeout: float, *, allow_backend_fallback: bool, request_id: str,
        scoped: bool, records: list,
    ) -> FreshScreenshot:
        return await ProactiveContextAssembler.for_manager(self)._capture_fresh_screenshot(
            timeout,
            allow_backend_fallback=allow_backend_fallback,
            request_id=request_id,
            scoped=scoped,
            records=records,
        )

    def resolve_screenshot_request(
        self, b64: str, avatar_position: dict | None = None, *, declined: bool = False,
        request_id: str | None = None,
    ):
        return ProactiveContextAssembler.for_manager(self).resolve_screenshot_request(
            b64, avatar_position,
            declined=declined,
            request_id=request_id,
        )

    async def prepare_proactive_delivery(
        self, min_idle_secs: float = 10.0, *, round_id: str | None = None,
    ) -> bool:
        """Pre-checks before Phase 2 streaming + speech_id generation. Returns True if it's OK to proceed."""
        return await ProactiveDeliveryCoordinator.for_manager(self).prepare_proactive_delivery(
            min_idle_secs,
            round_id=round_id,
        )

    async def feed_tts_chunk(
        self,
        text: str,
        expected_speech_id: str | None = None,
        expected_user_engagement_time: Any = Ellipsis,
        expected_round_id: str | None = None,
        *,
        first_output_allowed: Callable[[], bool] | None = None,
    ) -> bool:
        """Feed text to the TTS pipeline only, without sending it to the frontend display."""
        return await ProactiveDeliveryCoordinator.for_manager(self).feed_tts_chunk(
            text, expected_speech_id, expected_user_engagement_time, expected_round_id,
            first_output_allowed=first_output_allowed,
        )

    async def finish_proactive_delivery(
        self,
        full_text: str,
        expected_speech_id: str | None = None,
        action_note: str | None = None,
        source_tag: str | None = None,
        vision_screenshot_b64: str | None = None,
        expected_user_engagement_time: Any = Ellipsis,
        expected_round_id: str | None = None,
        vision_consent_epoch: int | None = None,
        *,
        text_still_allowed: Callable[[], bool] | None = None,
    ) -> bool:
        """Commit a still-current proactive turn and acknowledge only published output."""
        return await ProactiveDeliveryCoordinator.for_manager(self).finish_proactive_delivery(
            full_text,
            expected_speech_id=expected_speech_id,
            action_note=action_note,
            source_tag=source_tag,
            vision_screenshot_b64=vision_screenshot_b64,
            expected_user_engagement_time=expected_user_engagement_time,
            expected_round_id=expected_round_id,
            vision_consent_epoch=vision_consent_epoch,
            text_still_allowed=text_still_allowed,
        )

    def filter_deliverable_callbacks(self, callbacks: list) -> list:
        """Drop undeliverable callbacks and their paired voice mirrors."""
        deliverable = []
        dropped = []
        for callback in callbacks:
            if not isinstance(callback, dict):
                deliverable.append(callback)
                continue
            action = callback.get(CALLBACK_ACTION_KEY)
            if callback_is_expired(callback) or (
                action is not None and (
                    (action.owner is not None and action.owner.manager is not self)
                    or not action.allowed()
                )
            ):
                callback[DELIVERY_RETRACTED_KEY] = True
            elif callback.get("context_type") == "toolkit":
                # A builtin follow-up notice is stale once the user spoke
                # again (main_logic.toolkit.turn_check).
                from main_logic.toolkit.turn_check import notice_is_current

                if not notice_is_current(self, callback):
                    callback[DELIVERY_RETRACTED_KEY] = True
            if callback.get(DELIVERY_RETRACTED_KEY):
                dropped.append(callback)
            else:
                deliverable.append(callback)
        if not dropped:
            return deliverable

        dropped_obj_ids = {id(callback) for callback in dropped}
        dropped_delivery_ids = {
            callback.get("_callback_delivery_id")
            for callback in dropped
            if callback.get("_callback_delivery_id")
        }
        paired_callbacks = [
            callback
            for callback in (getattr(self, "pending_agent_callbacks", None) or [])
            if id(callback) in dropped_obj_ids
            or (
                callback.get("_callback_delivery_id") in dropped_delivery_ids
                and not callback.get(VOICE_DELIVERY_COMMITTED_KEY)
                and not callback.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
            )
        ]
        dropped_callbacks = list({id(cb): cb for cb in dropped + paired_callbacks}.values())
        self._clear_voice_delivery_committed(dropped_callbacks)
        for callback in dropped_callbacks:
            callback[DELIVERY_RETRACTED_KEY] = True
            resolve_callback_delivery_ack(callback, False)
        ProactiveMixin._schedule_callback_task_outcome_commit(
            self, dropped_callbacks, mode="auto"
        )

        self.pending_agent_callbacks = [
            callback
            for callback in (getattr(self, "pending_agent_callbacks", None) or [])
            if id(callback) not in dropped_obj_ids
            and (
                callback.get("_callback_delivery_id") not in dropped_delivery_ids
                or callback.get(VOICE_DELIVERY_COMMITTED_KEY)
                or callback.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
            )
        ]
        self.pending_extra_replies = [
            extra
            for extra in (getattr(self, "pending_extra_replies", None) or [])
            if not isinstance(extra, dict)
            or (
                id(extra) not in dropped_obj_ids
                and extra.get("_callback_delivery_id") not in dropped_delivery_ids
            )
        ]
        return deliverable

    def _purge_undeliverable_callbacks(self) -> None:
        callbacks = [
            callback
            for callback in (getattr(self, "pending_agent_callbacks", None) or [])
            if not callback.get(VOICE_DELIVERY_COMMITTED_KEY)
            and not callback.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
        ]
        self.filter_deliverable_callbacks(callbacks)
        extras = [
            extra
            for extra in (getattr(self, "pending_extra_replies", None) or [])
            if isinstance(extra, dict)
            and not extra.get(VOICE_DELIVERY_COMMITTED_KEY)
            and not extra.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
        ]
        self.filter_deliverable_callbacks(extras)
        # A reconnect moves outstanding cues straight from pacing to pending,
        # bypassing _deliver_proactive_batch. Apply the same terminal-result
        # rule after stale cues are gone and before either transport claims.
        if any(CALLBACK_ACTION_KEY in cb and cb.get("channel") == "user_plugin" for cb in callbacks):
            self._drop_receipts_shadowed_by_terminal_result([])

    async def trigger_agent_callbacks(self) -> bool:
        """Deliver the pending proactive callbacks on the current session."""
        with prompt_character(self.lanlan_name):
            return await ProactiveDeliveryCoordinator.for_manager(self).callbacks.trigger_agent_callbacks()

    async def _deliver_agent_callbacks_text(self, callbacks_snapshot: list) -> bool:
        """Deliver one text snapshot while the proactive claim is held."""
        return await ProactiveDeliveryCoordinator.for_manager(self).callbacks._deliver_agent_callbacks_text(
            callbacks_snapshot,
        )

    def _is_voice_session_active_or_starting(self) -> bool:
        """Returns True while a voice session is starting or already active, to keep greetings from disturbing the voice stream."""
        if self._starting_session_count > 0 and (self._starting_input_mode or self.input_mode) == 'audio':
            return True
        if self.is_active and self.input_mode == 'audio':
            return True
        return False

    def _voice_delivery_blocked(self) -> bool:
        """True whenever a deep-topic hook could still reach the voice path, so
        topic delivery must defer. The union of two predicates, each covering a
        transition window the other misses:
          - ``isinstance(self.session, OmniRealtimeClient)``: the live session is
            realtime. This still holds during an audio→text switch, where
            ``start_session`` flips the input-mode flags to text while the old
            voice session lingers in ``self.session`` for several awaited
            teardown steps — and ``trigger_agent_callbacks`` would still take its
            ``isinstance``-gated voice branch and inject into that old session.
          - ``_is_voice_session_active_or_starting()``: a voice session is active
            or starting, covering the text→audio startup window before the
            realtime client is installed in ``self.session``.
        Using the union keeps the gate aligned with the exact condition under
        which the voice branch fires."""
        return (
            isinstance(self.session, OmniRealtimeClient)
            or self._is_voice_session_active_or_starting()
        )

    def topic_hook_delivery_allowed(self) -> bool:
        """Whether a background deep-topic hook may interrupt right now.

        Deep topic hooks are brand-new text openers — the most intrusive,
        "better none than forced" kind of proactive content. They must honour
        the same activity gate as ``/api/proactive_chat``: delivery never
        surfaces when the user's propensity is ``closed`` or
        ``restricted_screen_only`` (gaming / focused_work). Unlike the
        proactive reminiscence path there is NO open-thread exception — a
        fresh deep topic is not a follow-up to something already on the table,
        so it shouldn't borrow that escape hatch.

        Voice sessions never receive deep topic hooks. A topic hook is a
        text-mode opener; injecting one mid voice conversation would cut across
        a live spoken exchange, which is exactly the "forced" intrusion this
        feature avoids. Gate on ``_voice_delivery_blocked()`` — the union of "the
        live session is realtime" and "a voice session is active/starting" — so
        the gate matches the exact condition under which
        ``trigger_agent_callbacks`` takes its voice branch, including both the
        text→audio startup window (realtime client not yet installed) and the
        audio→text teardown window (old realtime client still in ``self.session``).
        Returning False here defers rather than drops — the process-global
        per-character ``TopicHookPool`` keeps the material pending and retries
        it once the user is back in a text session, so a voice-heavy user still
        gets the hook later instead of losing it. This is the chokepoint both
        delivery gates consult (``_topic_activity_gate_open`` at submit,
        ``_deliver_proactive_batch`` at release); the session-start drain /
        already-pending / extras-only paths are closed separately in
        ``_reset_proactive_gate`` + ``_drop_pending_topic_hooks_for_voice``.

        Privacy mode is deliberately NOT checked here and no longer gates the
        deep-topic chain upstream either. Store/candidate/prepare/delivery all
        proceed independently from that toggle; this method only answers
        whether a prepared hook may interrupt the current activity context.
        Activity snapshot lookup remains fail-open when no snapshot is
        available, mirroring the proactive path's "snapshot None ⇒ open
        propensity" default.
        """
        if self._voice_delivery_blocked():
            return False
        tracker = getattr(self, '_activity_tracker', None)
        if tracker is None:
            return True
        try:
            snap = tracker.get_snapshot_sync()
        except Exception:
            return True
        propensity = getattr(snap, 'propensity', None)
        if propensity in ('closed', 'restricted_screen_only'):
            return False
        if getattr(snap, 'unfinished_thread', None) is not None:
            logger.info(
                "[%s] topic hook delivery skipped: unfinished thread is still open",
                self.lanlan_name,
            )
            return False
        return True

    def current_topic_language(self) -> Optional[str]:
        """Live full-locale topic language, for re-resolving at delivery time.

        A topic hook captures its language when it is scheduled; if the
        session language changes while the material is pending delivery, that
        captured value goes stale. Topic delivery re-resolves from here so the
        hook renders in the current locale (preserving zh-TW etc.). Returns
        None when no dispatcher is available so the caller keeps the captured
        language.
        """
        dispatcher = getattr(self, '_turn_dispatcher', None)
        getter = getattr(dispatcher, 'current_language', None)
        if not callable(getter):
            return None
        try:
            return getter()
        except Exception:
            return None

    def _next_coalesce_seq(self) -> int:
        """Monotonic per-manager submission counter shared by the manager-held
        (submit_proactive_callback) and direct-enqueue (enqueue_agent_callback)
        coalescing paths, so same-key newest-wins is consistent across both.
        Lazily initialised — the core mixins have no single __init__."""
        seq = getattr(self, "_coalesce_seq_counter", 0) + 1
        self._coalesce_seq_counter = seq
        return seq

    def _note_coalesce_submission(self, key: str, seq: int) -> None:
        """Record the latest submission seq seen for a coalesce_key.

        This map is the pull-model source of truth for staleness: enqueue-time
        (push) retraction can only reach cues sitting in the LIVE queues, while
        a cue checked out into a local delivery snapshot (voice_snapshot, the
        text callbacks_snapshot, a hot-swap prime selection) is invisible to
        that scan across its await boundaries. Delivery points therefore ask
        ``_coalesce_entry_is_stale`` / ``_retract_stale_coalesced`` right
        before actually sending, which needs the freshest seq per key recorded
        HERE at both submission sites — including manager submit time, so a
        newer cue still held by ProactiveDeliveryManager already marks older
        same-key cues stale. Lazily initialised like ``_coalesce_seq_counter``."""
        latest = getattr(self, "_coalesce_latest", None)
        if latest is None:
            latest = self._coalesce_latest = {}
        if seq > latest.get(key, -1):
            latest[key] = seq

    def _note_coalesce_card_submission(self, key: str, seq: int, cb: Any) -> None:
        """Record the latest seq + task_id that carried a replacement companion card for ``key``."""
        if not key or not isinstance(seq, int) or not ProactiveMixin._callback_has_task_outcome(cb):
            return
        task_id = str(cb.get("task_id") or "").strip()
        if not task_id:
            return
        latest_cards = getattr(self, "_coalesce_latest_card", None)
        if not isinstance(latest_cards, dict):
            latest_cards = {}
            self._coalesce_latest_card = latest_cards
        prev = latest_cards.get(key)
        if prev is None or seq > prev[0]:
            latest_cards[key] = (seq, task_id)

    def _is_task_outcome_superseded_by_newer_card(self, cb: Any) -> bool:
        """Return True iff a newer submission for the SAME commission replaced ``cb``'s card."""
        if not ProactiveMixin._callback_has_task_outcome(cb):
            return False
        key = str(cb.get("coalesce_key") or "").strip()
        seq = cb.get("_coalesce_submit_seq")
        task_id = str(cb.get("task_id") or "").strip()
        if not key or not isinstance(seq, int) or not task_id:
            return False
        latest_cards = getattr(self, "_coalesce_latest_card", None)
        if not isinstance(latest_cards, dict):
            return False
        winner = latest_cards.get(key)
        return bool(
            isinstance(winner, tuple)
            and len(winner) == 2
            and isinstance(winner[0], int)
            and winner[0] > seq
            and winner[1] == task_id
        )

    def _recompute_coalesce_latest(self, key: Any) -> None:
        """Rebuild ``_coalesce_latest[key]`` from cues that actually survived.

        A seq recorded at submission time stops being true the moment that cue
        is rejected rather than queued — by the pending-queue flood guard, or
        by the delivery manager's own budget. Left stale, it keeps marking
        OLDER same-key cues stale, so the older one is retracted in favour of a
        replacement that no longer exists anywhere and the key is lost
        entirely (Codex P2).

        Rebuilds from both live pending queues plus whatever the manager still
        holds, so a manager-held cue whose seq was recorded at submit time is
        counted as surviving.
        """
        key = str(key or "").strip()
        if not key or not getattr(self, "_coalesce_latest", None):
            return
        surviving_seqs = [
            entry.get("_coalesce_submit_seq")
            for entry in (
                list(self.pending_agent_callbacks)
                + list(self.pending_extra_replies)
            )
            if isinstance(entry, dict)
            and not entry.get(DELIVERY_RETRACTED_KEY)
            and str(entry.get("coalesce_key") or "").strip() == key
            and isinstance(entry.get("_coalesce_submit_seq"), int)
        ]
        manager_seq_reader = getattr(
            getattr(self, "proactive_manager", None),
            "latest_queued_coalesce_seq",
            None,
        )
        if callable(manager_seq_reader):
            manager_seq = manager_seq_reader(key)
            if isinstance(manager_seq, int):
                surviving_seqs.append(manager_seq)
        if surviving_seqs:
            self._coalesce_latest[key] = max(surviving_seqs)
        else:
            self._coalesce_latest.pop(key, None)
        latest_cards = getattr(self, "_coalesce_latest_card", None)
        if isinstance(latest_cards, dict) and key in latest_cards:
            card_entries = [
                (
                    entry.get("_coalesce_submit_seq"),
                    str(entry.get("task_id") or "").strip(),
                )
                for entry in (
                    list(self.pending_agent_callbacks)
                    + [
                        getattr(cue, "callback", None)
                        for cue in (getattr(getattr(self, "proactive_manager", None), "_queue", None) or [])
                    ]
                )
                if ProactiveMixin._callback_has_task_outcome(entry)
                and not entry.get(DELIVERY_RETRACTED_KEY)
                and str(entry.get("coalesce_key") or "").strip() == key
                and isinstance(entry.get("_coalesce_submit_seq"), int)
                and str(entry.get("task_id") or "").strip()
            ]
            if card_entries:
                latest_cards[key] = max(card_entries, key=lambda pair: pair[0])
            else:
                latest_cards.pop(key, None)

    def _coalesce_entry_is_stale(self, entry: Any) -> bool:
        """True when ``entry``'s coalesce_key has a NEWER recorded submission.

        Works for both callback dicts and their pending_extra_replies mirrors
        (both carry ``coalesce_key`` + ``_coalesce_submit_seq``). Non-dict
        (legacy plain-string extras), unkeyed, or unstamped entries are never
        stale — coalescing stays strictly opt-in."""
        if not isinstance(entry, dict):
            return False
        if (entry.get(VOICE_DELIVERY_COMMITTED_KEY)
                or entry.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)):
            # Once provider delivery has begun (voice media or hot-swap prime),
            # the matching callback text must complete that same delivery.
            # A newer same-key cue stays queued for the following turn instead
            # of orphaning context that may already be persisted provider-side.
            return False
        key = str(entry.get("coalesce_key") or "").strip()
        seq = entry.get("_coalesce_submit_seq")
        if not key or not isinstance(seq, int):
            return False
        latest = getattr(self, "_coalesce_latest", {}).get(key)
        return isinstance(latest, int) and latest > seq

    @staticmethod
    def _mark_voice_delivery_committed(callbacks: list) -> None:
        for callback in callbacks:
            if isinstance(callback, dict):
                callback[VOICE_DELIVERY_COMMITTED_KEY] = True

    @staticmethod
    def _clear_voice_delivery_committed(callbacks: list) -> None:
        for callback in callbacks:
            if isinstance(callback, dict):
                callback.pop(VOICE_DELIVERY_COMMITTED_KEY, None)

    def _retract_stale_coalesced(self, callbacks: list) -> bool:
        """Pull-model staleness sweep for a delivery-point snapshot.

        Marks every same-key-superseded callback retracted (ack False), so the
        existing ``DELIVERY_RETRACTED_KEY`` re-filters at each delivery point
        drop it — exactly like the other mid-delivery removal paths. Returns
        True when anything was retracted."""
        retracted = False
        retracted_cbs: list[dict] = []
        for cb in callbacks:
            if not isinstance(cb, dict) or cb.get(DELIVERY_RETRACTED_KEY):
                continue
            if self._coalesce_entry_is_stale(cb):
                if ProactiveMixin._is_task_outcome_superseded_by_newer_card(self, cb):
                    cb["_task_outcome_superseded"] = True
                resolve_callback_delivery_ack(cb, False)
                cb[DELIVERY_RETRACTED_KEY] = True
                retracted_cbs.append(cb)
                retracted = True
        if retracted_cbs:
            ProactiveMixin._schedule_callback_task_outcome_commit(
                self, retracted_cbs, mode="auto"
            )
        if retracted:
            logger.info(
                "[%s] retracted stale coalesced callback(s) at delivery point",
                self.lanlan_name,
            )
        return retracted

    def submit_proactive_callback(
        self,
        callback: dict,
        *,
        priority: int = 0,
        coalesce_key: Optional[str] = None,
    ) -> None:
        """Hand a proactive cue to the pacing manager or its current sink."""
        return ProactiveDeliveryCoordinator.for_manager(self).callbacks.submit_proactive_callback(
            callback, priority=priority, coalesce_key=coalesce_key,
        )

    def _drop_receipts_shadowed_by_terminal_result(
        self,
        callbacks: list,
    ) -> list:
        """Retract unclaimed user-plugin receipts superseded by terminal results."""
        return ProactiveDeliveryCoordinator.for_manager(self).callbacks._drop_receipts_shadowed_by_terminal_result(
            callbacks,
        )

    async def _deliver_proactive_batch(self, callbacks: list) -> None:
        """Release a paced batch through the current trigger hook."""
        return await ProactiveDeliveryCoordinator.for_manager(self).callbacks._deliver_proactive_batch(callbacks)

    async def _stream_cb_media(
        self,
        callbacks: list,
        session,
        *,
        on_rejected=None,
        events_before_text: list[tuple[dict, dict]] | None = None,
        on_session_unsafe=None,
        on_native_prefix_committed=None,
    ) -> bool:
        """Stage voice callback media on the session used for this injection."""
        return await stream_callback_media(
            self, callbacks, session, on_rejected=on_rejected,
            events_before_text=events_before_text, on_session_unsafe=on_session_unsafe,
            on_native_prefix_committed=on_native_prefix_committed,
        )

    @staticmethod
    def _session_media_identity(session: object) -> str | None:
        """Return an object-lifetime-stable identity for media ownership."""

        if session is None:
            return None
        identity = getattr(session, "_passive_media_identity", None)
        if identity is not None:
            return str(identity)
        identity = uuid4().hex
        try:
            setattr(session, "_passive_media_identity", identity)
        except Exception:
            return None
        return identity

    def _callback_media_ready_for_session(
        self,
        callback: dict,
        session: object,
    ) -> bool:
        """Return whether callback media is already owned by ``session``."""

        images = callback.get("media_images")
        session_identity = self._session_media_identity(session)
        return not images or (
            session_identity is not None
            and callback.get("_passive_media_session_id") == session_identity
            and int(
                callback.get("_passive_media_staged_count", 0) or 0
            )
            >= len(images)
        )

    async def _stage_passive_callback_media(
        self,
        callbacks: list,
        session: object,
    ) -> dict[str, object]:
        """Stage retained callback images before a natural-turn consumer.

        Passive consumers remove callbacks after rendering their text. Media
        therefore needs an explicit ownership handoff first: native images
        are staged into the exact session, while Offline images are returned
        as call-local input for the matching ``stream_text`` invocation.
        A provider that requires image-to-text annotation is not a valid
        consumer for this path; the callback remains queued until a raw-image
        VLM session owns it.
        A transient rejection leaves the callback unready and queued.  The
        returned live outcome also covers WebSocket-native rejection events
        that can arrive after ``stream_image`` has returned; the hot-swap
        owner keeps it until the later session-update barrier proves that the
        Provider processed the preceding image and callback-context writes.
        """

        outcome = {
            "safe_to_continue": True,
            "native_prefix_committed": False,
            "native_rejection_pending": False,
            "rejected": False,
            "settled": False,
            "rejection_observed": asyncio.Event(),
            # Offline callback media is returned to the exact stream_text call
            # that carries the rendered callback prefix.  It must never remain
            # in OmniOfflineClient._pending_images, whose session-global
            # next-consumer semantics let a concurrent text task steal it.
            "system_prefix_images": [],
            # Image-rejection callbacks remain after successful sends because rejections may arrive late;
            # stream_image cannot remove them immediately. Stronger provider-processed evidence
            # such as session.updated barriers makes them irrelevant; each closure retains entire
            # callbacks, possibly several ~13MB base64 images. Barrier code removes by id.
            "rejection_event_ids": [],
        }

        if session is None:
            return outcome
        offline_session = isinstance(session, OmniOfflineClient)
        realtime_session = isinstance(session, OmniRealtimeClient)
        if realtime_session:
            get_delivery = getattr(
                session,
                "get_multimodal_turn_delivery",
                None,
            )
            try:
                turn_delivery = (
                    get_delivery()
                    if callable(get_delivery)
                    else MultimodalTurnDelivery.HANDOFF_REQUIRED
                )
            except Exception as exc:
                logger.warning(
                    "[%s] passive callback capability lookup failed; keeping callback queued for raw VLM: %s",
                    self.lanlan_name,
                    exc,
                )
                return outcome
            if turn_delivery is not MultimodalTurnDelivery.DIRECT_ATOMIC:
                # Gate before stream_image: legacy non-native adapters may
                # implement that method by calling the annotation model. A
                # passive callback belongs to the next natural user turn and
                # must reach the final answering VLM as raw media instead.
                return outcome
        stream_image = getattr(session, "stream_image", None)
        if not callable(stream_image):
            return outcome
        session_id = self._session_media_identity(session)
        if session_id is None:
            return outcome
        supports_async_rejection = getattr(
            session, "supports_async_native_image_rejection", None
        )
        websocket_native_session = bool(
            realtime_session
            and (
                supports_async_rejection()
                if callable(supports_async_rejection)
                else True
            )
        )
        uses_ws_native = getattr(
            session, "uses_websocket_native_image_delivery", None
        )
        websocket_native_delivery = bool(
            realtime_session
            and callable(uses_ws_native)
            and uses_ws_native()
        )
        # Stage only the FIFO prefix drain will actually render.
        #
        # Drain STOPs at image-bearing proactive cues awaiting proactive delivery.
        # Staging beyond it while earlier passive cues render makes Offline
        # consumers send the **whole** system_prefix_images this round, separating proactive
        # images from their text, leaving the cue queued to resend images
        # next time. Budgets likewise must not pay for content not delivered this round.
        _renderable = []
        for _cb in callbacks:
            if (
                isinstance(_cb, dict)
                and _cb.get("media_images")
                and _cb.get("delivery_mode") != "passive"
            ):
                break
            _renderable.append(_cb)
        callbacks = _renderable
        if not callbacks:
            return outcome
        # Per-round image budget. #2964 passive/text consumption is a third site not yet covered
        # by main's split_callbacks_by_image_budget (first two: proactive and voice).
        # Criteria are identical; reuse the shared helper instead of another implementation:
        # atomic callback selection, strict FIFO, taking oversized head entries too
        # so they cannot permanently block the queue.
        # **Retain overflow in queue** for later; no staged marker means
        # _callback_media_ready_for_session=False and drain leaves it queued.
        callbacks, _image_overflow = split_callbacks_by_image_budget(list(callbacks))
        for _taken in callbacks:
            if isinstance(_taken, dict):
                _taken.pop(PASSIVE_MEDIA_BUDGET_DEFERRED_KEY, None)
        for _deferred in _image_overflow:
            if isinstance(_deferred, dict):
                # Dedicated status makes drain preserve order for next round, rather than classify
                # attachment failure and degrade to text-only, permanently losing images.
                _deferred[PASSIVE_MEDIA_BUDGET_DEFERRED_KEY] = True
        if _image_overflow:
            logger.info(
                "[%s] passive callback media: staging %d cb(s), deferring %d to "
                "the next turn on the per-turn image budget",
                self.lanlan_name,
                len(callbacks),
                len(_image_overflow),
            )
        for callback in callbacks:
            if not isinstance(callback, dict):
                continue
            images = list(callback.get("media_images") or [])
            # Markers reflect only the **latest** attempt: clear at round start, letting failure
            # branches decide transient versus terminal again.
            callback.pop(PASSIVE_MEDIA_TRANSIENT_KEY, None)
            if not images:
                callback.pop("_passive_media_session_id", None)
                callback.pop("_passive_media_staged_count", None)
                callback.pop(PASSIVE_MEDIA_RETRY_KEY, None)
                continue
            if self._callback_media_ready_for_session(callback, session):
                if offline_session:
                    outcome["system_prefix_images"].extend(images)
                continue
            if offline_session:
                # Offline stream_image only appends to the session-global
                # _pending_images queue; it performs no validation.  Mark this
                # exact session as the owner, then carry the already-validated
                # callback media directly to its matching stream_text call.
                # Never expose it through a next-consumer queue.
                callback["_passive_media_session_id"] = session_id
                callback["_passive_media_staged_count"] = len(images)
                outcome["system_prefix_images"].extend(images)
                continue
            pending_images = getattr(session, "_pending_images", None)
            pending_images_snapshot = (
                list(pending_images) if isinstance(pending_images, list) else None
            )
            staged_count = 0
            if callback.get("_passive_media_session_id") == session_id:
                staged_count = int(
                    callback.get("_passive_media_staged_count", 0) or 0
                )
            else:
                callback["_passive_media_session_id"] = session_id
                callback["_passive_media_staged_count"] = 0

            index = staged_count
            while index < len(images):
                image_b64 = images[index]

                def _on_passive_media_rejected(
                    _error_msg: str,
                    *,
                    _callback=callback,
                ) -> None:
                    if outcome["settled"]:
                        return
                    outcome["rejected"] = True
                    outcome["safe_to_continue"] = False
                    outcome["rejection_observed"].set()
                    _callback["_passive_media_staged_count"] = 0

                try:
                    try:
                        stage_result = await stream_image(
                            image_b64,
                            bypass_rate_limit=True,
                            cache_latest=False,
                            source="callback",
                            request_id=callback.get("_callback_delivery_id"),
                            on_rejected=_on_passive_media_rejected,
                        )
                    except TypeError as exc:
                        if "unexpected keyword argument" not in str(exc):
                            raise
                        stage_result = await stream_image(
                            image_b64,
                            bypass_rate_limit=True,
                        )
                except Exception as exc:
                    logger.warning(
                        "[%s] passive callback media staging failed; keeping callback queued: %s",
                        self.lanlan_name,
                        exc,
                    )
                    # Deliberately omit PASSIVE_MEDIA_TRANSIENT_KEY: established staging-exception handling
                    # delivers text without images this round, best-effort,
                    # pinned by test_first_native_passive_media_exception_requires_session_
                    # retirement and two other tests. Transient markers retain another round
                    # and overturn that contract.
                    # Do not solve swap-prime FIFO issues here; see
                    # _render_claimed_passive_callbacks_for_swap_prime。
                    callback["media_images"] = images
                    if pending_images_snapshot is not None:
                        # Offline images are only an in-memory queue. Restore
                        # the exact pre-callback state so a later user prompt
                        # cannot consume a successfully staged prefix without
                        # this callback's text.
                        pending_images[:] = pending_images_snapshot
                        callback["_passive_media_staged_count"] = staged_count
                    else:
                        callback["_passive_media_staged_count"] = index
                        if websocket_native_delivery or (
                            realtime_session and index > 0
                        ):
                            # A WebSocket send exception does not prove that no
                            # bytes crossed the transport boundary. Even image
                            # zero may therefore already be irreversible. SDK
                            # realtime sessions have a stronger boundary for a
                            # completed send, but once any earlier image was
                            # accepted their prefix is equally irreversible.
                            # Retire either session instead of promoting
                            # ambiguous, unlabelled visual context.
                            outcome["safe_to_continue"] = False
                    break

                staged_event_id = getattr(stage_result, "rejection_event_id", None)
                if staged_event_id:
                    outcome["rejection_event_ids"].append(staged_event_id)
                structured = hasattr(stage_result, "accepted")
                accepted = (
                    bool(stage_result.accepted) if structured else True
                )
                raw_mode = getattr(stage_result, "mode", None)
                mode = getattr(raw_mode, "value", raw_mode)
                if not structured and isinstance(stage_result, str):
                    mode = "external_description"
                if not accepted:
                    reason = getattr(stage_result, "rejection_reason", None)
                    if reason not in self._terminal_callback_image_rejections():
                        # Transient failures merit another round; drain retains once more.
                        callback[PASSIVE_MEDIA_TRANSIENT_KEY] = True
                        callback["media_images"] = images
                        if pending_images_snapshot is not None:
                            pending_images[:] = pending_images_snapshot
                            callback["_passive_media_staged_count"] = staged_count
                        else:
                            callback["_passive_media_staged_count"] = index
                            if realtime_session and index > 0:
                                outcome["safe_to_continue"] = False
                        break
                    images.pop(index)
                    callback["media_images"] = images
                    logger.warning(
                        "[%s] dropping permanently rejected passive callback image (%s)",
                        self.lanlan_name,
                        reason,
                    )
                    continue
                if mode == "external_description":
                    # Fail closed even if a stale/legacy adapter reports a
                    # successful description. Passive callbacks ride a natural
                    # user turn, so converting their image to text would bypass
                    # the VLM takeover contract. Preserve both image and text;
                    # do not mark the callback media-ready for this session.
                    callback["media_images"] = images
                    if pending_images_snapshot is not None:
                        pending_images[:] = pending_images_snapshot
                        callback["_passive_media_staged_count"] = staged_count
                    else:
                        callback["_passive_media_staged_count"] = index
                        if realtime_session and index > 0:
                            outcome["safe_to_continue"] = False
                    logger.warning(
                        "[%s] passive callback image refused external-description delivery; keeping callback queued for raw VLM",
                        self.lanlan_name,
                    )
                    break
                if mode == "native" and realtime_session:
                    outcome["native_prefix_committed"] = True
                    if websocket_native_session:
                        outcome["native_rejection_pending"] = True
                index += 1
                callback["_passive_media_staged_count"] = index
            else:
                if images:
                    callback["media_images"] = images
                    callback["_passive_media_session_id"] = session_id
                    callback["_passive_media_staged_count"] = len(images)
                else:
                    callback.pop("media_images", None)
                    callback.pop("_passive_media_session_id", None)
                    callback.pop("_passive_media_staged_count", None)

        return outcome

    def on_voice_playback_signal(self, *, playing: bool, **meta) -> None:
        """Handle a FRONTEND-reported audio playback boundary."""
        return ProactiveDeliveryCoordinator.for_manager(self).on_voice_playback_signal(
            playing=playing,
            **meta,
        )

    def _is_voice_playing(self) -> bool:
        return ProactiveDeliveryCoordinator.for_manager(self)._is_voice_playing()

    def _schedule_proactive_retry(self, delay: float) -> asyncio.TimerHandle | None:
        return ProactiveDeliveryCoordinator.for_manager(self)._schedule_proactive_retry(delay)

    def _can_release_proactive(self) -> bool:
        return ProactiveDeliveryCoordinator.for_manager(self)._can_release_proactive()

    def _reset_proactive_gate(self) -> None:
        return ProactiveDeliveryCoordinator.for_manager(self)._reset_proactive_gate()

    def _drop_pending_topic_hooks_for_voice(self) -> None:
        """Drop every queued deep-topic hook when entering / within a voice
        session, across BOTH delivery queues.

        1. ``pending_agent_callbacks``: hooks here still carry their callback, so
           resolve each one's delivery ack False (``TopicHookPool`` defers +
           retries on a text session) and retract it, letting
           ``_purge_undeliverable_callbacks`` sweep it and its paired
           ``pending_extra_replies`` entry by ``_callback_delivery_id``.
        2. ``pending_extra_replies`` orphans: defensive. The text drain now
           removes a rendered callback's mirror with it, so the normal path no
           longer leaves an extras-only topic hook; any entry that still gets
           here (e.g. a drain whose render raised, which keeps the mirror) would
           otherwise be rendered by the hot-swap ``prime_context`` path. Those
           have no callback left to ack/retract — just drop them. They are
           identified by
           ``source_kind == "topic"`` (stamped by ``build_topic_hook_callback``
           and copied onto the extra by ``enqueue_agent_callback``).

        See ``_reset_proactive_gate`` for why this is needed beyond the submit /
        release gates."""
        pending = getattr(self, "pending_agent_callbacks", None) or []
        hooks = [
            cb for cb in pending
            if isinstance(cb, dict) and cb.get("channel") == "topic_hook"
        ]
        for cb in hooks:
            resolve_callback_delivery_ack(cb, False)
            cb[DELIVERY_RETRACTED_KEY] = True
        if hooks:
            self._purge_undeliverable_callbacks()
        # Sweep extras-only topic hooks (callback side already gone).
        extras = getattr(self, "pending_extra_replies", None)
        dropped_extras = 0
        if isinstance(extras, list):
            kept = [
                extra for extra in extras
                if not (isinstance(extra, dict) and extra.get("source_kind") == "topic")
            ]
            dropped_extras = len(extras) - len(kept)
            if dropped_extras:
                self.pending_extra_replies = kept
        if hooks or dropped_extras:
            logger.info(
                "[%s] dropped %d queued + %d extras-only topic hook(s) at voice start: deferred for a text session",
                self.lanlan_name, len(hooks), dropped_extras,
            )

    def _topic_hook_release_allowed(self, callback: dict) -> bool:
        if callback.get("channel") != "topic_hook":
            return True
        if not self.topic_hook_delivery_allowed():
            return False
        release_available = callback.get("_topic_release_available")
        if not callable(release_available):
            return True
        try:
            return bool(release_available())
        except Exception as exc:
            logger.warning(
                "[%s] topic hook release predicate failed closed: %s",
                self.lanlan_name,
                exc,
            )
            return False

    def _retract_unavailable_topic_hook_snapshots(self, callbacks: list) -> int:
        """Retract in-flight topic hooks whose release-time gate closed."""
        n = 0
        for cb in callbacks:
            if (
                isinstance(cb, dict)
                and cb.get("channel") == "topic_hook"
                and not cb.get(DELIVERY_RETRACTED_KEY)
                and not cb.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
                and not self._topic_hook_release_allowed(cb)
            ):
                resolve_callback_delivery_ack(cb, False)
                cb[DELIVERY_RETRACTED_KEY] = True
                n += 1
        return n

    def _retract_topic_hook_snapshots(self, callbacks: list) -> int:
        """Mark in-flight topic-hook snapshot entries retracted + ack False so the
        text delivery path drops them and ``TopicHookPool`` retries on a text
        session. Used on voice takeover and to defer research in mixed
        batches. A snapshot held by an in-flight ``trigger_agent_callbacks`` is in
        neither pending queue, so the voice-start sweep can't reach it. Returns
        the number retracted."""
        n = 0
        for cb in callbacks:
            if (
                isinstance(cb, dict)
                and cb.get("channel") == "topic_hook"
                and not cb.get(DELIVERY_RETRACTED_KEY)
            ):
                resolve_callback_delivery_ack(cb, False)
                cb[DELIVERY_RETRACTED_KEY] = True
                n += 1
        return n

    def _enforce_agent_callback_queue_limit(self, max_items: int) -> list:
        """Drop the oldest safely retractable callbacks above ``max_items``.

        Provider-owned entries are never flood victims: voice delivery marks
        them committed, while hot-swap prime marks them claimed before its
        await. When all older entries are protected, a newly appended callback
        is rejected instead.
        """
        overflow = len(self.pending_agent_callbacks) - max_items
        if overflow <= 0:
            return []

        dropped: list = []
        surviving: list = []
        for queued in self.pending_agent_callbacks:
            protected = (
                isinstance(queued, dict)
                and (
                    queued.get(VOICE_DELIVERY_COMMITTED_KEY)
                    or queued.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
                )
            )
            if overflow > 0 and not protected:
                dropped.append(queued)
                overflow -= 1
            else:
                surviving.append(queued)

        self.pending_agent_callbacks = surviving
        dropped_ids = set()
        for queued in dropped:
            if not isinstance(queued, dict):
                continue
            resolve_callback_delivery_ack(queued, False)
            queued[DELIVERY_RETRACTED_KEY] = True
            delivery_id = queued.get("_callback_delivery_id")
            if delivery_id:
                dropped_ids.add(delivery_id)
        if dropped:
            ProactiveMixin._schedule_callback_task_outcome_commit(
                self, dropped, mode="standalone"
            )

        if dropped_ids:
            self.pending_extra_replies = [
                extra for extra in self.pending_extra_replies
                if not (
                    isinstance(extra, dict)
                    and extra.get("_callback_delivery_id") in dropped_ids
                )
            ]
        if overflow > 0:
            logger.warning(
                "[%s] callback queue remains over limit: %d provider-owned entry(s) cannot be evicted",
                self.lanlan_name,
                overflow,
            )
        return dropped

    def _enforce_pending_extra_reply_queue_limit(self, max_items: int) -> None:
        """Trim extras without orphaning a provider-owned callback mirror."""
        overflow = len(self.pending_extra_replies) - max_items
        if overflow <= 0:
            return

        provider_owned_ids = {
            callback.get("_callback_delivery_id")
            for callback in self.pending_agent_callbacks
            if isinstance(callback, dict)
            and (
                callback.get(VOICE_DELIVERY_COMMITTED_KEY)
                or callback.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
            )
            and callback.get("_callback_delivery_id")
        }
        surviving: list = []
        for extra in self.pending_extra_replies:
            delivery_id = (
                extra.get("_callback_delivery_id")
                if isinstance(extra, dict)
                else None
            )
            if overflow > 0 and delivery_id not in provider_owned_ids:
                overflow -= 1
            else:
                surviving.append(extra)
        self.pending_extra_replies = surviving
        if overflow > 0:
            logger.warning(
                "[%s] extra reply queue remains over limit: %d provider-owned mirror(s) cannot be evicted",
                self.lanlan_name,
                overflow,
            )

    def enqueue_agent_callback(self, callback: dict) -> None:
        """Enqueue a structured agent task callback for LLM injection.

        Text mode: drained before the next stream_text call and injected via
        prompt_ephemeral(), OR proactively via trigger_agent_callbacks().
        Non-passive callbacks are also appended to pending_extra_replies for
        voice-mode hot-swap fallback injection via prime_context(). Passive
        callbacks deliberately stay only in pending_agent_callbacks: mirroring
        them into pending_extra_replies would let a context-only ``read`` cue
        trigger session preparation and an unsolicited response. Their
        active voice delivery requires a native, acknowledged silent append.
        The next natural swap remains the fallback for other transports.

        Voice queue element shape is structured (not flat text) so the
        hot-swap renderer can:
          1. Pick TASK vs EVENT wrapper from ``origin``.
          2. Recover status / source phrasing when both ``summary`` and
             ``detail`` are empty — typical for failure callbacks where
             the meaning lives in the header (e.g. ``status="failed"`` +
             ``error_message="Connection refused"``).

        ``summary`` and ``detail`` are normalized **independently** (strip
        each, then prefer summary → detail), so a blank-whitespace
        ``summary`` doesn't shadow a real ``detail`` via the legacy
        ``summary or detail`` chain.

        For non-passive callbacks the two queues stay independent (text-mode
        drain and voice-mode hot-swap fire at different lifecycle points).
        """
        try:
            from config import (
                AGENT_CALLBACK_QUEUE_MAX_ITEMS,
            )
            context_source = "topic.hook" if callback.get("channel") == "topic_hook" else "proactive.callback"
            # Per-item input budget: summary/detail flow into the LLM verbatim.
            # Reuse the same source-policy normalizer as append_context() so
            # proactive/topic callbacks do not grow a parallel budget path.
            summary_raw = str(callback.get("summary") or "").strip()
            detail_raw = str(callback.get("detail") or "").strip()
            summary = self._normalize_context_text_for_source(context_source, summary_raw)
            # summary/detail frequently carry the SAME body (proactive_bridge
            # sets both to the aggregated text) — reuse the encode, don't do it
            # twice.
            detail = summary if detail_raw == summary_raw else self._normalize_context_text_for_source(
                context_source,
                detail_raw,
            )
            # Write the capped text back so the text-mode drain (which reads the
            # callback dict directly) injects the truncated body too.
            callback["summary"] = summary
            callback["detail"] = detail
            error_message = str(callback.get("error_message") or "").strip()
            source_name = str(callback.get("source_name") or "").strip()
            media_images = callback.get("media_images")
            status = callback.get("status") or "completed"
            origin = callback.get("origin")
            if origin not in ("task_result", "event"):
                # Fail-safe: missing/unknown origin defaults to event so the
                # hot-swap renderer does not fabricate "我完成了任务" for what
                # may actually be an external event push.
                origin = "event"
            is_passive = callback.get("delivery_mode") == "passive"
            # Skip enqueue entirely only when there is *truly* nothing
            # to convey: no body text, no error context, no identifiable
            # source, and a benign completed status. Anything else
            # (failed/cancelled/blocked, an error message, or a named source)
            # carries meaning even with empty summary/detail and must survive
            # into the hot-swap output.
            #
            # Apply this before either queue is touched so text mode cannot
            # inject a garbage header-only block that voice mode discarded.
            if (
                not summary
                and not detail
                and not error_message
                and not source_name
                and not media_images
                and status == "completed"
            ):
                return
            # Stable delivery id so the voice inject success path can
            # precisely drop the matching extras entry from
            # ``pending_extra_replies``. Length-based alignment is unsafe:
            # passive callbacks never get a mirror, so the two queues are not
            # positionally aligned.
            delivery_id = callback.setdefault("_callback_delivery_id", uuid4().hex)
            # Coalescing is OPT-IN and channel-agnostic: when a callback carries
            # a non-empty ``coalesce_key``, the newest cue collapses any already
            # queued cue that set the SAME key — mirroring
            # ``ProactiveDeliveryManager.submit``'s dedup for the proactive path.
            # Passive/read cues never reach that manager (they take this direct
            # enqueue-only path so they don't interrupt), so without this a rapid
            # ``ai_behavior="read"`` stream reusing one key would pile up stale
            # snapshots, bounded only by the drop-oldest flood guard below. An
            # empty key never coalesces, so no existing producer regresses.
            new_key = str(callback.get("coalesce_key") or "").strip()
            ProactiveMixin._track_task_outcome_callback(self, callback)
            if new_key:
                # Submission-order stamp: cues carry a monotonic seq assigned at
                # submit_proactive_callback (manager-held respond cues) or here
                # (direct read cues), so newest-wins holds ACROSS the manager and
                # enqueue paths. A manager release of an OLDER respond cue must not
                # overwrite a newer direct-queued read cue sharing the key.
                new_seq = callback.get("_coalesce_submit_seq")
                if not isinstance(new_seq, int):
                    new_seq = self._next_coalesce_seq()
                    callback["_coalesce_submit_seq"] = new_seq
                # Feed the pull-model staleness map: delivery-point guards
                # (_retract_stale_coalesced / _coalesce_entry_is_stale) compare
                # in-flight snapshot entries against this latest seq.
                self._note_coalesce_submission(new_key, new_seq)
                ProactiveMixin._note_coalesce_card_submission(self, new_key, new_seq, callback)
                incoming_superseded = False
                dropped = 0
                superseded_ids: set = set()
                provider_owned_ids: set = set()
                surviving: list[dict] = []
                for _cb in self.pending_agent_callbacks:
                    # isinstance guard: the queue should hold dicts, but never let
                    # a malformed entry raise here (the broad except below would
                    # silently drop the whole enqueue and lose this callback).
                    if not (isinstance(_cb, dict)
                            and str(_cb.get("coalesce_key") or "").strip() == new_key):
                        surviving.append(_cb)
                        continue
                    _old_seq = _cb.get("_coalesce_submit_seq")
                    _old_seq = _old_seq if isinstance(_old_seq, int) else -1
                    _provider_owned = (
                        _cb.get(VOICE_DELIVERY_COMMITTED_KEY)
                        or _cb.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
                    )
                    if _provider_owned:
                        # This cue has crossed a provider-delivery ownership
                        # boundary and cannot be retracted. A genuinely newer
                        # cue queues for the next turn; an older/equal late
                        # arrival loses without disturbing provider state.
                        if _old_seq >= new_seq:
                            incoming_superseded = True
                        _did = _cb.get("_callback_delivery_id")
                        if _did:
                            provider_owned_ids.add(_did)
                        surviving.append(_cb)
                        continue
                    if _old_seq > new_seq:
                        # A newer same-key cue is already queued → the incoming one
                        # (an older manager-released respond) loses; keep the queued.
                        incoming_superseded = True
                        surviving.append(_cb)
                    else:
                        # Incoming is newer → retract the older queued cue. Mark
                        # retracted, don't just drop: trigger_agent_callbacks
                        # snapshots pending_agent_callbacks into a local
                        # voice_snapshot BEFORE its await and re-filters it only by
                        # DELIVERY_RETRACTED_KEY, so an in-flight cue must carry the
                        # flag or it is still spoken even though its ack was resolved
                        # False. Mirrors retract() / _drop_pending_topic_hooks_for_voice.
                        if ProactiveMixin._is_same_commission_card_replacement(_cb, callback):
                            _cb["_task_outcome_superseded"] = True
                        resolve_callback_delivery_ack(_cb, False)
                        _cb[DELIVERY_RETRACTED_KEY] = True
                        ProactiveMixin._schedule_callback_task_outcome_commit(
                            self, _cb, mode="auto"
                        )
                        dropped += 1
                        _did = _cb.get("_callback_delivery_id")
                        if _did:
                            superseded_ids.add(_did)
                if dropped:
                    logger.debug(
                        "[%s] coalesced %d queued callback(s) on key=%r seq=%d (enqueue path)",
                        self.lanlan_name, dropped, new_key, new_seq,
                    )
                    self.pending_agent_callbacks = surviving
                # Evict OLDER same-key voice mirrors by key, covering an
                # extras-only orphan left by a non-passive callback drained on
                # a text user turn. The isinstance guard also skips legacy
                # plain-string extras that the renderer tolerates.
                if self.pending_extra_replies:
                    kept_extras: list = []
                    for _extra in self.pending_extra_replies:
                        if not isinstance(_extra, dict):
                            kept_extras.append(_extra)
                            continue
                        if _extra.get("_callback_delivery_id") in provider_owned_ids:
                            # Mirror of a provider-owned callback: it belongs to
                            # the same in-flight delivery and must survive too.
                            kept_extras.append(_extra)
                            continue
                        # A mirror paired with a just-retracted callback is
                        # evicted by delivery_id even when it predates the
                        # coalesce_key stamp (legacy mirror shape) — key-only
                        # matching would orphan it for the hot-swap path.
                        if _extra.get("_callback_delivery_id") in superseded_ids:
                            continue
                        if str(_extra.get("coalesce_key") or "").strip() != new_key:
                            kept_extras.append(_extra)
                            continue
                        _ex_seq = _extra.get("_coalesce_submit_seq")
                        _ex_seq = _ex_seq if isinstance(_ex_seq, int) else -1
                        if _ex_seq > new_seq:
                            # A newer snapshot already mirrored → incoming loses.
                            incoming_superseded = True
                            kept_extras.append(_extra)
                        # else: drop the older mirror
                    if len(kept_extras) != len(self.pending_extra_replies):
                        self.pending_extra_replies = kept_extras
                if incoming_superseded:
                    # A newer same-key cue already won in the live queues; don't
                    # enqueue this stale one (ack it False so any waiter unblocks).
                    if ProactiveMixin._is_task_outcome_superseded_by_newer_card(self, callback):
                        callback["_task_outcome_superseded"] = True
                    resolve_callback_delivery_ack(callback, False)
                    callback[DELIVERY_RETRACTED_KEY] = True
                    ProactiveMixin._schedule_callback_task_outcome_commit(
                        self, callback, mode="auto"
                    )
                    return
            ProactiveDeliveryCoordinator.for_manager(self).bind_callback_action(callback)
            self.pending_agent_callbacks.append(callback)
            if not is_passive:
                extra_entry = {
                    "_callback_delivery_id": delivery_id,
                    # Stamp the coalesce_key + submission seq so a later same-key cue
                    # can evict this voice mirror even after its callback half is
                    # drained, and only when the incoming cue is actually newer.
                    "coalesce_key": new_key,
                    "_coalesce_submit_seq": callback.get("_coalesce_submit_seq"),
                    CALLBACK_EXPIRES_AT_KEY: callback.get(CALLBACK_EXPIRES_AT_KEY),
                    "origin": origin,
                    "summary": summary,
                    "detail": detail,
                    "status": status,
                    "context_source": context_source,
                    "source_kind": callback.get("source_kind") or "unknown",
                    "source_name": source_name,
                    "error_message": error_message,
                }
                if CALLBACK_ACTION_KEY in callback:
                    extra_entry[CALLBACK_ACTION_KEY] = callback[CALLBACK_ACTION_KEY]
                if callback.get("channel") == "task_agent":
                    extra_entry["channel"] = "task_agent"
                if callback.get("context_type") == "toolkit":
                    # filter_deliverable_callbacks checks a builtin follow-up
                    # notice by these, also on its voice mirror.
                    extra_entry["context_type"] = "toolkit"
                    extra_entry["metadata"] = dict(callback.get("metadata") or {})
                spoken_brief = str(callback.get("spoken_brief") or "").strip()
                if spoken_brief:
                    extra_entry["spoken_brief"] = spoken_brief
                output_hint = str(callback.get("output_hint") or "").strip()
                if output_hint:
                    extra_entry["output_hint"] = output_hint
                self.pending_extra_replies.append(extra_entry)
            # Flood guard: evict only callbacks that have not crossed a
            # provider-delivery ownership boundary. If every older entry is
            # claimed/committed, the just-appended callback is the safe victim.
            flood_dropped = self._enforce_agent_callback_queue_limit(
                AGENT_CALLBACK_QUEUE_MAX_ITEMS
            )
            if (
                new_key
                and any(dropped is callback for dropped in flood_dropped)
                and getattr(self, "_coalesce_latest", {}).get(new_key) == new_seq
            ):
                # Flood rejection means this cue never became pending.
                self._recompute_coalesce_latest(new_key)
            self._enforce_pending_extra_reply_queue_limit(
                AGENT_CALLBACK_QUEUE_MAX_ITEMS
            )
            if is_passive and callback.get("channel") != "topic_hook":
                from .live_swap import schedule_passive_delivery

                schedule_passive_delivery(self)
        except Exception:
            # Pruning is best-effort housekeeping — never let it break callback bookkeeping.
            pass

    def _claim_agent_callbacks_for_llm(self) -> list:
        """Select and fence the exact callback snapshot for one text prompt.

        Selection intentionally happens before any callback-media await. The
        existing swap-prime claim is the shared provider-ownership fence: once
        selected, coalescing/flood/topic cleanup cannot retract text whose
        media may already have crossed into the target session.
        """
        self._purge_undeliverable_callbacks()
        if not self.pending_agent_callbacks:
            return []
        candidate_callbacks = list(self.pending_agent_callbacks)
        if self._retract_unavailable_topic_hook_snapshots(candidate_callbacks):
            logger.info(
                "[%s] drain_agent_callbacks_for_llm: topic hook dropped before passive drain — delivery gate closed",
                self.lanlan_name,
            )
        self._retract_stale_coalesced(candidate_callbacks)
        from main_logic.turn_context import notice_is_on_record

        session = getattr(self, "session", None)
        active_callbacks = [
            callback
            for callback in self.filter_deliverable_callbacks(candidate_callbacks)
            if not callback.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
            # She sees it in her own reply; retracted once the turn goes out.
            and not notice_is_on_record(session, callback)
            # Keep an unclaimed report queued for its own prompt and receipt.
            and not ProactiveMixin._needs_separate_opener(callback)
        ]
        if not active_callbacks:
            return []
        from config import AGENT_CALLBACK_TOTAL_MAX_TOKENS

        callbacks_snapshot, _deferred = call_select_callbacks_within_token_budget(
            _select_callbacks_within_token_budget,
            active_callbacks,
            AGENT_CALLBACK_TOTAL_MAX_TOKENS,
            character_name=getattr(self, "lanlan_name", "") or "",
            master_name=getattr(self, "master_name", "") or "",
        )
        for callback in callbacks_snapshot:
            callback[SWAP_PRIME_DELIVERY_CLAIM_KEY] = True
        return callbacks_snapshot

    @staticmethod
    def _release_agent_callback_prompt_claims(callbacks: list) -> None:
        for callback in callbacks or []:
            if isinstance(callback, dict):
                callback.pop(SWAP_PRIME_DELIVERY_CLAIM_KEY, None)

    def _requeue_undelivered_callbacks(
        self, callbacks: list, extras_snapshot: list | None = None,
    ) -> None:
        """Restore drained callbacks when their turn never reached history.

        Drain removes both the callback and its hot-swap mirror. Restore the
        callbacks in their original order so failures cannot lose plain text
        notices either. Once committed, the caller must not retry them.

        The delivery ack cannot be taken back once resolved, so drop the spent
        future instead: this retry is about getting the content in front of the
        model, not about re-acknowledging it to the producer.
        """
        # A voice-start sweep cannot see callbacks held outside the queues by
        # a text turn. Recheck the current release gate before restoring either
        # half; drain has already released these callbacks' prompt claims.
        self._retract_unavailable_topic_hook_snapshots(callbacks)
        queued_obj_ids = {id(callback) for callback in self.pending_agent_callbacks}
        restored = [
            callback
            for callback in callbacks
            if isinstance(callback, dict)
            and id(callback) not in queued_obj_ids
            and not callback.get(DELIVERY_RETRACTED_KEY)
        ]
        if not restored:
            return
        for callback in restored:
            callback.pop(DELIVERY_ACK_FUTURE_KEY, None)
            callback.pop("_task_outcome_ack_watched", None)
        self.pending_agent_callbacks[0:0] = restored
        # Proactive callbacks need their original mirror to remain eligible for
        # hot-swap delivery. Passive callbacks never had one; do not invent it.
        # Mirrors go back to the queue head, not their original slots, so their
        # order relative to later-enqueued extras matches the callbacks above.
        restored_ids = {
            cb.get("_callback_delivery_id") for cb in restored
            if cb.get("_callback_delivery_id")
        }
        extras = getattr(self, "pending_extra_replies", None) or []
        queued_ids = {
            extra.get("_callback_delivery_id") for extra in extras
            if isinstance(extra, dict)
        }
        self.pending_extra_replies = [
            extra for extra in (extras_snapshot or [])
            if isinstance(extra, dict)
            and extra.get("_callback_delivery_id") in restored_ids
            and extra.get("_callback_delivery_id") not in queued_ids
        ] + extras
        logger.info(
            "[%s] re-queued %d callback(s) whose turn never committed",
            getattr(self, "lanlan_name", ""),
            len(restored),
        )

    def drain_agent_callbacks_for_llm(
        self,
        callbacks_snapshot: list | None = None,
    ) -> str:
        """Drain pending_agent_callbacks and format as a system context string.

        Removes the rendered callbacks from pending_agent_callbacks and, once
        rendering succeeds, their paired pending_extra_replies mirrors (matched
        by ``_callback_delivery_id``) so a later hot swap cannot re-prime them.
        Returns an empty string if there are no callbacks.

        Renders with the same grouped/source-aware logic as
        :meth:`trigger_agent_callbacks` but in passive mode — so the resulting
        string already includes its own outer header (PASSIVE for delivery
        ``"passive"`` callbacks, PROACTIVE for any "proactive" ones that
        ended up here because the SM denied the claim earlier). The caller
        therefore should NOT prepend an additional notification template.
        """
        # Three-way merge (#2964 ×#2835): main's drain gates (purge, topic
        # hook reclamation, stale-coalesce reclamation, deliverable filtering, swap claims, token budgets)
        # **already live in _claim_agent_callbacks_for_llm** in this PR, integrated
        # into selecting/fencing snapshots because media staging must follow selection
        # and precede drain. Repeating them here duplicates work.
        if getattr(self, "_pending_task_outcome_commits", None):
            ProactiveMixin._schedule_flush_pending_task_outcomes(self)
        if callbacks_snapshot is None:
            callbacks_snapshot = self._claim_agent_callbacks_for_llm()
        callbacks_snapshot = list(callbacks_snapshot or [])
        queued_obj_ids = {id(callback) for callback in self.pending_agent_callbacks}
        # Criterion (#2964 ×#2835, maintainer decision): **always deliver text, images best-effort**.
        #
        #   * Passive with images: deliver text. Attached media (already copied to
        #     system_prefix_images /provider by _stage_passive_callback_media) accompanies it;
        #     otherwise omit this round, but **never withhold the notification** because of it.
        #     Both delivery paths might fail forever, worse than losing an image.
        #   * Proactive with images: STOP, awaiting the image-capable proactive path.
        #     Skipping to later cues reverses model-observed queue order. STOP,
        #     never skip; every later entry waits too.
        #   * Already removed/withdrawn: skip; absent entries need not block later ones.
        _session = getattr(self, "session", None)
        active_callbacks = []
        for callback in callbacks_snapshot:
            if (
                id(callback) not in queued_obj_ids
                or callback.get(DELIVERY_RETRACTED_KEY)
            ):
                continue
            _has_media = bool(
                isinstance(callback, dict) and callback.get("media_images")
            )
            if _has_media and callback.get("delivery_mode") != "passive":
                break
            # Always check: split_callbacks_by_image_budget is **strict FIFO**; exhausting
            # budget defers text-only callbacks too. Checking only _has_media consumes
            # text early in image(full budget) ->text ->image queues,
            # reversing order; all-text overflow would also be wrongly consumed.
            if callback.get(PASSIVE_MEDIA_BUDGET_DEFERRED_KEY):
                # This round's image budget never attempted this entry, so apply neither failure-retry
                # caps nor text-only degradation, which permanently loses images that budget
                # deferral protects. STOP in order and retain the whole entry for next round.
                logger.info(
                    "[%s] passive callback deferred by the per-turn image "
                    "budget; keeping it queued whole",
                    self.lanlan_name,
                )
                break
            if _has_media and not self._callback_media_ready_for_session(
                callback, _session
            ):
                _retries = int(callback.get(PASSIVE_MEDIA_RETRY_KEY, 0) or 0)
                if (
                    callback.get(PASSIVE_MEDIA_TRANSIENT_KEY)
                    and _retries < PASSIVE_MEDIA_MAX_RETRIES
                ):
                    # Latest failure was **transient** (network/provider rejection), likely recovering
                    # next round; retain once more. STOP, not skip, preserving model-observed
                    # queue order. After enough retained retries, use best-effort below,
                    # never withholding forever.
                    callback[PASSIVE_MEDIA_RETRY_KEY] = _retries + 1
                    logger.info(
                        "[%s] passive callback media hit a transient failure; "
                        "holding one round for a retry (%d/%d)",
                        self.lanlan_name,
                        _retries + 1,
                        PASSIVE_MEDIA_MAX_RETRIES,
                    )
                    break
                # Best-effort: deliver text without images this round. Report it: silent loss
                # originally made this issue hard to detect.
                logger.warning(
                    "[%s] passive callback delivered as text-only; %d image(s) "
                    "were not staged for this session%s",
                    self.lanlan_name,
                    len(callback.get("media_images") or []),
                    " (after a retry)" if _retries else "",
                )
            active_callbacks.append(callback)
        if not active_callbacks:
            self._release_agent_callback_prompt_claims(callbacks_snapshot)
            return ""
        delivered_to_prompt = False
        try:
            # Likewise; use global language only when user_language is empty, formerly short-code fallback.
            _lang = normalize_language_code(
                getattr(self, 'user_language', '') or get_global_language_full(), format='full'
            )
            rendered = _build_callback_instruction(
                active_callbacks,
                lang=_lang,
                character_name=getattr(self, "lanlan_name", "") or "",
                master_name=getattr(self, "master_name", "") or "",
                passive=False,
                spoken=ProactiveMixin._is_spoken_callback_delivery(self),
            )
            delivered_to_prompt = True
            return rendered
        finally:
            if delivered_to_prompt:
                for cb in active_callbacks:
                    resolve_callback_delivery_ack(cb, True)
                ProactiveMixin._schedule_callback_task_outcome_commit(
                    self, active_callbacks, mode="standalone"
                )
            # Keep claimed and over-budget callbacks in their original order;
            # only the entries actually rendered by this drain leave the queue.
            delivered_obj_ids = {id(cb) for cb in active_callbacks}
            self.pending_agent_callbacks = [
                cb for cb in self.pending_agent_callbacks
                if id(cb) not in delivered_obj_ids
            ]
            # The voice-mode mirror of a callback this drain rendered has been
            # spoken about too. Dropping only the callback half leaves the
            # mirror for the next hot swap to re-prime, which re-announces it —
            # the same paired prune trigger_agent_callbacks already does on the
            # voice path (see the delivered_ids block there).
            #
            # Only when rendering succeeded: a render failure returns nothing to
            # the caller, so there is no drained set to requeue. The callback
            # half still leaves the queue (a failure that repeats on every turn
            # must not wedge it), but the mirror stays for the hot swap, whose
            # renderer is independent of this one.
            delivered_delivery_ids = {
                cb.get("_callback_delivery_id")
                for cb in active_callbacks
                if cb.get("_callback_delivery_id")
            } if delivered_to_prompt else set()
            if delivered_delivery_ids:
                # getattr like the enqueue path above: a manager built without
                # __init__ has no queue yet, and a raise here would replace this
                # function's return value, silently emptying the whole drain.
                self.pending_extra_replies = [
                    extra
                    for extra in (getattr(self, "pending_extra_replies", None) or [])
                    if not isinstance(extra, dict)
                    or extra.get("_callback_delivery_id") not in delivered_delivery_ids
                ]
            self._release_agent_callback_prompt_claims(callbacks_snapshot)
