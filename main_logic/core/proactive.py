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
import time
from typing import Any, Callable, Optional
from main_logic.omni_realtime_client import (
    MultimodalTurnDelivery,
    OmniRealtimeClient,
    RealtimeImagePayloadTooLargeError,
    new_client_item_id,
)
from main_logic.omni_offline_client import OmniOfflineClient
from utils.llm_client import AIMessage
from main_logic.session_state import (
    ProactivePhase,
    SessionEvent,
    rotate_manager_speech_id,
    session_reply_in_progress,
)
from main_logic.agent_event_bus import conversation_reply_observation, conversation_reply_origin
from services.chat_sync.source import mark_turn_origin
from main_logic.proactive_delivery import (
    PASSIVE_MEDIA_BUDGET_DEFERRED_KEY,
    PASSIVE_MEDIA_MAX_RETRIES,
    PASSIVE_MEDIA_RETRY_KEY,
    PASSIVE_MEDIA_TRANSIENT_KEY,
    split_callbacks_by_image_budget,
    CALLBACK_EXPIRES_AT_KEY,
    DELIVERY_ACK_FUTURE_KEY,
    DELIVERY_RETRACTED_KEY,
    SWAP_PRIME_DELIVERY_CLAIM_KEY,
    VOICE_DELIVERY_COMMITTED_KEY,
    callback_is_expired,
    resolve_callback_delivery_ack,
    split_callbacks_by_image_budget,
)
from config import ANTI_REPEAT_EXEMPT_SOURCE_TAGS
from utils.language_utils import normalize_language_code, get_global_language_full
from utils.desktop_capture import capture_desktop_screenshot
from utils.loopback import is_direct_loopback_peer
import main_logic.core as _core_facade
from uuid import uuid4
from ._shared import (
    _VOICE_PROACTIVE_ACK_GRACE_S,
    logger,
    _proactive_expected_sid,
    _proactive_expected_engagement,
    _proactive_turn_end_kind,
    _proactive_published_text_chunks,
    FreshScreenshot,
    _PendingScreenshot,
    _screenshot_requests,
)
from .callback_render import (
    _VOICE_OUTCOME_ATTACH_WAIT_S,
    _build_callback_instruction,
    _select_callbacks_within_token_budget,
    call_select_callbacks_within_token_budget,
    ws_supports_capability,
)


class ProactiveMixin:
    """Proactive delivery methods (see module docstring)."""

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

    def _schedule_flush_pending_task_outcomes(self) -> bool:
        """Non-blockingly schedule a single-flight flush of buffered ``task_outcome`` commits.

        Triggered automatically whenever a ``task_outcome``-capable WebSocket is
        attached (including bare reconnects in ``websocket_router`` with no new
        turn or pending LLM callbacks), during session startup, and on LLM drain.
        """
        pending = getattr(self, "_pending_task_outcome_commits", None)
        if not isinstance(pending, dict) or not pending:
            return False
        ws = getattr(self, "websocket", None)
        if not (
            ws
            and hasattr(ws, "client_state")
            and ws.client_state == ws.client_state.CONNECTED
            and ws_supports_capability(ws, "task_outcome")
        ):
            return False
        if getattr(self, "_flushing_pending_task_outcomes", False):
            self._pending_task_outcome_reflush_requested = True
            return False
        existing = getattr(self, "_pending_task_outcome_flush_task", None)
        if (
            existing is not None
            and callable(getattr(existing, "done", None))
            and not existing.done()
        ):
            self._pending_task_outcome_reflush_requested = True
            return False
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return False
        fire = getattr(self, "_fire_task", None)
        if callable(fire):
            if not hasattr(self, "_bg_tasks"):
                self._bg_tasks = set()
            task = fire(self.flush_pending_task_outcome_commits())
        else:
            task = asyncio.create_task(self.flush_pending_task_outcome_commits())
        if task is not None and callable(getattr(task, "done", None)):
            self._pending_task_outcome_flush_task = task
        return True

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
        return (
            isinstance(cb, dict)
            and isinstance(cb.get("_task_outcome_block"), dict)
            and cb["_task_outcome_block"].get("type") == "task_outcome"
            and bool(str(cb.get("_callback_delivery_id") or "").strip())
        )

    @staticmethod
    def _is_same_commission_card_replacement(old_cb: Any, new_cb: Any) -> bool:
        """Return True iff ``new_cb`` replaces ``old_cb`` for the same commission WITH a companion card."""
        if not (
            ProactiveMixin._callback_has_task_outcome(old_cb)
            and ProactiveMixin._callback_has_task_outcome(new_cb)
        ):
            return False
        old_tid = str(old_cb.get("task_id") or "").strip()
        new_tid = str(new_cb.get("task_id") or "").strip()
        return bool(old_tid and old_tid == new_tid)

    def _get_task_outcome_generation(self) -> int:
        """Return the current conversation generation for companion-card invalidation."""
        return int(getattr(self, "_task_outcome_generation", 0) or 0)

    def _bump_task_outcome_generation(self) -> int:
        """Increment conversation generation so delayed commits from cleared turns become no-ops."""
        new_gen = self._get_task_outcome_generation() + 1
        self._task_outcome_generation = new_gen
        return new_gen

    def _track_task_outcome_callback(self, cb: Any) -> None:
        """Track a staged/uncommitted task_outcome callback across queues and takeover sinks."""
        if not ProactiveMixin._callback_has_task_outcome(cb):
            return
        if cb.get("_task_outcome_committed"):
            return
        delivery_id = str(cb.get("_callback_delivery_id") or "").strip()
        cb.setdefault("_task_outcome_generation", ProactiveMixin._get_task_outcome_generation(self))
        tracked = getattr(self, "_tracked_task_outcome_callbacks", None)
        if not isinstance(tracked, dict):
            tracked = {}
            self._tracked_task_outcome_callbacks = tracked
        tracked[delivery_id] = cb
        while len(tracked) > 64:
            oldest_key = next(iter(tracked))
            tracked.pop(oldest_key, None)

    def _untrack_task_outcome_delivery(self, delivery_id: str) -> None:
        """Remove a confirmed delivery_id from tracked and pending-retry tables."""
        clean_id = str(delivery_id or "").strip()
        if not clean_id:
            return
        tracked = getattr(self, "_tracked_task_outcome_callbacks", None)
        if isinstance(tracked, dict):
            tracked.pop(clean_id, None)
        pending = getattr(self, "_pending_task_outcome_commits", None)
        if isinstance(pending, dict):
            pending.pop(clean_id, None)

    def _remember_pending_task_outcome_commit(
        self,
        delivery_id: str,
        block: dict[str, Any],
        *,
        cb: dict[str, Any] | None = None,
        generation: int | None = None,
    ) -> None:
        """Buffer an undelivered standalone ``task_outcome`` commit for retry after WS reconnect."""
        clean_id = str(delivery_id or "").strip()
        if not clean_id or not isinstance(block, dict) or block.get("type") != "task_outcome":
            return
        pending = getattr(self, "_pending_task_outcome_commits", None)
        if not isinstance(pending, dict):
            pending = {}
            self._pending_task_outcome_commits = pending
        pending[clean_id] = {
            "delivery_id": clean_id,
            "block": dict(block),
            "cb": cb,
            "generation": self._get_task_outcome_generation() if generation is None else generation,
        }
        while len(pending) > 32:
            oldest_key = next(iter(pending))
            pending.pop(oldest_key, None)

    def _maybe_schedule_flush_after_ws_switch(self, failed_ws: Any) -> bool:
        """Schedule a single-flight flush only when ``self.websocket`` switched to a new capable socket."""
        cur_ws = getattr(self, "websocket", None)
        if (
            cur_ws is not None
            and cur_ws is not failed_ws
            and ws_supports_capability(cur_ws, "task_outcome")
        ):
            return ProactiveMixin._schedule_flush_pending_task_outcomes(self)
        return False

    async def flush_pending_task_outcome_commits(self, *, exclude_delivery_id: str | None = None) -> int:
        """Retry standalone ``task_outcome`` commits buffered while WebSocket was offline."""
        if getattr(self, "_flushing_pending_task_outcomes", False):
            return 0
        pending = getattr(self, "_pending_task_outcome_commits", None)
        if not isinstance(pending, dict) or not pending:
            return 0
        ws = getattr(self, "websocket", None)
        if not (
            ws
            and hasattr(ws, "client_state")
            and ws.client_state == ws.client_state.CONNECTED
            and ws_supports_capability(ws, "task_outcome")
        ):
            return 0
        self._flushing_pending_task_outcomes = True
        flushed = 0
        try:
            for delivery_id, entry in list(pending.items()):
                if exclude_delivery_id and delivery_id == exclude_delivery_id:
                    continue
                entry_gen = entry.get("generation")
                if entry_gen != self._get_task_outcome_generation():
                    if pending.get(delivery_id) is entry:
                        pending.pop(delivery_id, None)
                    continue
                cb = entry.get("cb")
                if isinstance(cb, dict):
                    if cb.get("_task_outcome_committed"):
                        if pending.get(delivery_id) is entry:
                            pending.pop(delivery_id, None)
                        continue
                    cb_gen = cb.get("_task_outcome_generation")
                    if isinstance(cb_gen, int) and cb_gen != entry_gen:
                        if pending.get(delivery_id) is entry:
                            pending.pop(delivery_id, None)
                        continue
                    if cb.get("_task_outcome_committing"):
                        continue
                    cb["_task_outcome_committing"] = True
                ws_before = getattr(self, "websocket", None)
                try:
                    sent = await self.commit_task_outcome(
                        delivery_id,
                        mode="standalone",
                        block=entry["block"],
                        expected_generation=entry_gen if isinstance(entry_gen, int) else None,
                    )
                finally:
                    if isinstance(cb, dict):
                        cb["_task_outcome_committing"] = False
                if sent and getattr(self, "websocket", None) is ws_before:
                    if pending.get(delivery_id) is entry:
                        pending.pop(delivery_id, None)
                    post_gen = self._get_task_outcome_generation()
                    if isinstance(cb, dict):
                        cb_gen_after = cb.get("_task_outcome_generation")
                        if cb_gen_after in (None, entry_gen) and post_gen == entry_gen:
                            cb["_task_outcome_committed"] = True
                            cb["_task_outcome_staged"] = False
                            self._untrack_task_outcome_delivery(delivery_id)
                    elif post_gen == entry_gen:
                        self._untrack_task_outcome_delivery(delivery_id)
                    flushed += 1
                else:
                    # Stop early if WS dropped or switched mid-flush; retain
                    # the entry so the reconnect flush delivers it to the new
                    # socket (frontend deduplicates by delivery_id).
                    if sent and getattr(self, "websocket", None) is not ws_before:
                        self._pending_task_outcome_reflush_requested = True
                    break
        finally:
            self._flushing_pending_task_outcomes = False
            try:
                cur_task = asyncio.current_task()
            except RuntimeError:
                cur_task = None
            if (
                cur_task is not None
                and getattr(self, "_pending_task_outcome_flush_task", None) is cur_task
            ):
                self._pending_task_outcome_flush_task = None
            if getattr(self, "_pending_task_outcome_reflush_requested", False):
                self._pending_task_outcome_reflush_requested = False
                ProactiveMixin._schedule_flush_pending_task_outcomes(self)
        return flushed

    async def stage_task_outcome(
        self,
        delivery_id: str,
        block: dict[str, Any],
        *,
        expected_generation: Optional[int] = None,
    ) -> bool:
        """Stage a ``task_outcome`` companion card on the connected chat WebSocket.

        Non-blocking WS send mirroring :meth:`render_chat_blocks`: returns True
        only when ``task_outcome_stage`` was written to a connected WebSocket so
        callers can gate ``output_hint`` honestly. When ``expected_generation``
        is supplied, the generation is re-checked after any pending-commit flush
        so a chat reset during the flush aborts before sending ``task_outcome_stage``.
        """
        clean_id = str(delivery_id or "").strip()
        if not clean_id or not isinstance(block, dict) or block.get("type") != "task_outcome":
            return False
        if (
            expected_generation is not None
            and self._get_task_outcome_generation() != expected_generation
        ):
            return False
        ws = getattr(self, "websocket", None)
        if not (
            ws
            and hasattr(ws, "client_state")
            and ws.client_state == ws.client_state.CONNECTED
            and ws_supports_capability(ws, "task_outcome")
        ):
            return False
        if getattr(self, "_pending_task_outcome_commits", None):
            await self.flush_pending_task_outcome_commits(exclude_delivery_id=clean_id)
        if (
            expected_generation is not None
            and self._get_task_outcome_generation() != expected_generation
        ):
            return False
        cur_ws = getattr(self, "websocket", None)
        if not (
            cur_ws
            and hasattr(cur_ws, "client_state")
            and cur_ws.client_state == cur_ws.client_state.CONNECTED
            and ws_supports_capability(cur_ws, "task_outcome")
        ):
            return False
        try:
            await cur_ws.send_json(
                {
                    "type": "task_outcome_stage",
                    "delivery_id": clean_id,
                    "block": dict(block),
                }
            )
            return True
        except Exception as exc:
            logger.warning(
                "[%s] stage_task_outcome WS send failed: %s",
                getattr(self, "lanlan_name", ""),
                exc,
            )
            return False

    async def commit_task_outcome(
        self,
        delivery_id: str,
        *,
        mode: str,
        turn_id: str | None = None,
        block: dict[str, Any] | None = None,
        expected_generation: Optional[int] = None,
    ) -> bool:
        """Commit or withdraw a staged ``task_outcome`` card over WebSocket.

        - ``mode="attach"`` binds the staged card under ``turn_id`` and also
          carries the fallback ``block`` when provided so a WebSocket reconnect
          between stage and commit never loses the card.
        - ``mode="standalone"`` always carries the fallback ``block`` so a
          disconnect between stage and commit never loses the card.
        - ``mode="withdraw"`` is reserved strictly for same-commission update
          superseding, character switching, or clearing chat.
        - When ``expected_generation`` is provided for non-withdraw modes, the
          conversation generation is verified both before flushing pending cards
          and again immediately before writing ``payload`` to the WebSocket.
        """
        clean_id = str(delivery_id or "").strip()
        if not clean_id or mode not in ("attach", "standalone", "withdraw"):
            return False
        effective_mode = mode
        clean_turn_id = str(turn_id or "").strip()
        if effective_mode == "attach" and not clean_turn_id:
            if isinstance(block, dict) and block.get("type") == "task_outcome":
                effective_mode = "standalone"
            else:
                return False
        if (
            expected_generation is not None
            and effective_mode != "withdraw"
            and self._get_task_outcome_generation() != expected_generation
        ):
            return False
        payload: dict[str, Any] = {
            "type": "task_outcome_commit",
            "delivery_id": clean_id,
            "mode": effective_mode,
        }
        if effective_mode == "attach":
            payload["turn_id"] = clean_turn_id
            if isinstance(block, dict) and block.get("type") == "task_outcome":
                payload["block"] = dict(block)
        elif effective_mode == "standalone":
            if not isinstance(block, dict) or block.get("type") != "task_outcome":
                return False
            payload["block"] = dict(block)
        ws = getattr(self, "websocket", None)
        if not (
            ws
            and hasattr(ws, "client_state")
            and ws.client_state == ws.client_state.CONNECTED
            and ws_supports_capability(ws, "task_outcome")
        ):
            return False
        if (
            effective_mode != "withdraw"
            and getattr(self, "_pending_task_outcome_commits", None)
            and not getattr(self, "_flushing_pending_task_outcomes", False)
        ):
            await self.flush_pending_task_outcome_commits(exclude_delivery_id=clean_id)
        if (
            expected_generation is not None
            and effective_mode != "withdraw"
            and self._get_task_outcome_generation() != expected_generation
        ):
            return False
        cur_ws = getattr(self, "websocket", None)
        if not (
            cur_ws
            and hasattr(cur_ws, "client_state")
            and cur_ws.client_state == cur_ws.client_state.CONNECTED
            and ws_supports_capability(cur_ws, "task_outcome")
        ):
            return False
        try:
            await cur_ws.send_json(payload)
            return True
        except Exception as exc:
            logger.warning(
                "[%s] commit_task_outcome WS send failed (mode=%s): %s",
                getattr(self, "lanlan_name", ""),
                effective_mode,
                exc,
            )
            return False

    async def _acommit_callback_task_outcome(
        self,
        cb: Any,
        *,
        mode: str,
        turn_id: str | None = None,
        expected_generation: int | None = None,
    ) -> bool:
        """Idempotently commit one callback's ``task_outcome`` companion card.

        Separates in-flight committing (``_task_outcome_committing``) from
        confirmed completion (``_task_outcome_committed``) so concurrent calls
        deduplicate while a failed or cancelled WebSocket send releases
        eligibility and buffers a retry for reconnect.
        """
        if not ProactiveMixin._callback_has_task_outcome(cb):
            return False
        block = cb.get("_task_outcome_block")
        delivery_id = str(cb.get("_callback_delivery_id") or "").strip()
        current_gen = self._get_task_outcome_generation()
        cb_gen = cb.get("_task_outcome_generation")
        if isinstance(cb_gen, int) and cb_gen != current_gen:
            cb["_task_outcome_committed"] = True
            cb["_task_outcome_staged"] = False
            self._untrack_task_outcome_delivery(delivery_id)
            return False
        if expected_generation is not None and current_gen != expected_generation:
            # Stale caller task from an earlier generation while the callback
            # itself was preserved/re-stamped for the new conversation: abort
            # without mutating the live callback's eligibility or tracking.
            return False
        if cb.get("_task_outcome_committed") or cb.get("_task_outcome_committing"):
            return False
        cb["_task_outcome_committing"] = True
        effective_mode = mode
        if effective_mode == "auto":
            effective_mode = "withdraw" if cb.get("_task_outcome_superseded") else "standalone"
        failed_ws = getattr(self, "websocket", None)
        buffered_for_retry = False
        try:
            if effective_mode == "withdraw":
                if not cb.get("_task_outcome_staged"):
                    cb["_task_outcome_committed"] = True
                    self._untrack_task_outcome_delivery(delivery_id)
                    return False
                sent = await self.commit_task_outcome(delivery_id, mode="withdraw")
                if sent:
                    cb["_task_outcome_staged"] = False
                    cb["_task_outcome_committed"] = True
                    self._untrack_task_outcome_delivery(delivery_id)
                return sent
            if effective_mode == "attach":
                clean_turn_id = str(turn_id or "").strip()
                if not clean_turn_id:
                    failed_ws = getattr(self, "websocket", None)
                    sent = await self.commit_task_outcome(
                        delivery_id,
                        mode="standalone",
                        block=block,
                        expected_generation=current_gen,
                    )
                else:
                    staged_now = False
                    if not cb.get("_task_outcome_staged"):
                        failed_ws = getattr(self, "websocket", None)
                        staged_now = await self.stage_task_outcome(
                            delivery_id,
                            block,
                            expected_generation=current_gen,
                        )
                        if staged_now:
                            cb["_task_outcome_staged"] = True
                    # Re-validate after awaiting stage_task_outcome: a chat clear
                    # or conversation reset during staging must never attach an
                    # old-generation card into the brand-new conversation.
                    post_stage_gen = self._get_task_outcome_generation()
                    cb_gen_after_stage = cb.get("_task_outcome_generation")
                    stale_after_stage = (
                        post_stage_gen != current_gen
                        or (
                            expected_generation is not None
                            and post_stage_gen != expected_generation
                        )
                        or (
                            isinstance(cb_gen_after_stage, int)
                            and cb_gen_after_stage != post_stage_gen
                        )
                        or bool(cb.get("_task_outcome_committed"))
                    )
                    if stale_after_stage:
                        if staged_now or cb.get("_task_outcome_staged"):
                            cb["_task_outcome_staged"] = False
                            await self.commit_task_outcome(delivery_id, mode="withdraw")
                        if (
                            isinstance(cb_gen_after_stage, int)
                            and cb_gen_after_stage != post_stage_gen
                        ):
                            cb["_task_outcome_committed"] = True
                            self._untrack_task_outcome_delivery(delivery_id)
                        return False
                    failed_ws = getattr(self, "websocket", None)
                    sent = await self.commit_task_outcome(
                        delivery_id,
                        mode="attach",
                        turn_id=clean_turn_id,
                        block=block,
                        expected_generation=current_gen,
                    )
            else:
                failed_ws = getattr(self, "websocket", None)
                sent = await self.commit_task_outcome(
                    delivery_id,
                    mode="standalone",
                    block=block,
                    expected_generation=current_gen,
                )
            ws_switched_mid_send = getattr(self, "websocket", None) is not failed_ws
            if sent and not ws_switched_mid_send:
                post_commit_gen = self._get_task_outcome_generation()
                cb_gen_after_commit = cb.get("_task_outcome_generation")
                if (
                    cb_gen_after_commit in (None, current_gen)
                    and post_commit_gen == current_gen
                ):
                    cb["_task_outcome_committed"] = True
                    cb["_task_outcome_staged"] = False
                    self._untrack_task_outcome_delivery(delivery_id)
            else:
                # Re-check generation after await: do not buffer a card whose
                # conversation was cleared while the send failed or while WS
                # switched to a new socket mid-send.
                if self._get_task_outcome_generation() == current_gen:
                    self._remember_pending_task_outcome_commit(
                        delivery_id,
                        block,
                        cb=cb,
                        generation=current_gen,
                    )
                    buffered_for_retry = True
                if sent and ws_switched_mid_send:
                    sent = False
            return sent
        except asyncio.CancelledError:
            # Preserve an uncommitted card for reconnect flush if cancellation
            # struck mid-send while the conversation generation is still valid.
            post_cancel_gen = self._get_task_outcome_generation()
            cb_gen_now = cb.get("_task_outcome_generation")
            generation_still_valid = (
                post_cancel_gen == current_gen
                and (
                    expected_generation is None
                    or post_cancel_gen == expected_generation
                )
                and (
                    not isinstance(cb_gen_now, int)
                    or cb_gen_now == post_cancel_gen
                )
            )
            if (
                effective_mode != "withdraw"
                and generation_still_valid
                and not cb.get("_task_outcome_committed")
            ):
                self._remember_pending_task_outcome_commit(
                    delivery_id,
                    block,
                    cb=cb,
                    generation=current_gen,
                )
                buffered_for_retry = True
            raise
        finally:
            cb["_task_outcome_committing"] = False
            if buffered_for_retry:
                ProactiveMixin._maybe_schedule_flush_after_ws_switch(self, failed_ws)

    async def _acommit_callbacks_task_outcomes(
        self,
        callbacks: list,
        *,
        mode: str,
        turn_id: str | None = None,
        expected_generation: int | None = None,
    ) -> None:
        """Commit staged ``task_outcome`` blocks for a batch of callbacks in order."""
        items = list(callbacks or ())
        for idx, cb in enumerate(items):
            try:
                await self._acommit_callback_task_outcome(
                    cb,
                    mode=mode,
                    turn_id=turn_id,
                    expected_generation=expected_generation,
                )
            except BaseException:
                # Preserve not-yet-started tail cards in the same valid
                # generation for reconnect flush before propagating cancellation
                # or unexpected errors; never re-buffer committed prefix items
                # or withdraw operations.
                cur_gen = self._get_task_outcome_generation()
                if expected_generation is None or cur_gen == expected_generation:
                    for rem_cb in items[idx + 1 :]:
                        if not ProactiveMixin._callback_has_task_outcome(rem_cb):
                            continue
                        if rem_cb.get("_task_outcome_committed") or rem_cb.get("_task_outcome_committing"):
                            continue
                        rem_mode = mode
                        if rem_mode == "auto":
                            rem_mode = (
                                "withdraw"
                                if rem_cb.get("_task_outcome_superseded")
                                else "standalone"
                            )
                        if rem_mode == "withdraw":
                            continue
                        rem_gen = rem_cb.get("_task_outcome_generation")
                        if isinstance(rem_gen, int) and rem_gen != cur_gen:
                            continue
                        rem_id = str(rem_cb.get("_callback_delivery_id") or "").strip()
                        rem_block = rem_cb.get("_task_outcome_block")
                        self._remember_pending_task_outcome_commit(
                            rem_id,
                            rem_block,
                            cb=rem_cb,
                            generation=cur_gen,
                        )
                raise

    def _schedule_callback_task_outcome_commit(
        self,
        callbacks: Any,
        *,
        mode: str,
        turn_id: str | None = None,
        expected_generation: int | None = None,
    ) -> None:
        """Schedule non-blocking ``task_outcome_commit`` frames from synchronous hooks."""
        items = [callbacks] if isinstance(callbacks, dict) else list(callbacks or ())
        gen = (
            ProactiveMixin._get_task_outcome_generation(self)
            if expected_generation is None
            else expected_generation
        )
        to_commit: list[dict] = []
        for cb in items:
            if not ProactiveMixin._callback_has_task_outcome(cb):
                continue
            if cb.get("_task_outcome_committed") or cb.get("_task_outcome_committing"):
                continue
            ProactiveMixin._track_task_outcome_callback(self, cb)
            to_commit.append(cb)
        if not to_commit:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        fire = getattr(self, "_fire_task", None)
        if not callable(fire):
            return

        async def _run_batch() -> None:
            await self._acommit_callbacks_task_outcomes(
                to_commit,
                mode=mode,
                turn_id=turn_id,
                expected_generation=gen,
            )

        fire(_run_batch())

    def _cancel_pending_voice_outcome_attaches(self) -> None:
        """Cancel and discard all pending voice-response card attach waiters."""
        pending = getattr(self, "_pending_voice_outcome_attaches", None)
        if not isinstance(pending, list) or not pending:
            return
        entries = list(pending)
        pending.clear()
        for entry in entries:
            timer = entry.get("timer") if isinstance(entry, dict) else None
            if timer is not None and callable(getattr(timer, "cancel", None)):
                timer.cancel()

    def _resolve_pending_voice_outcome_attaches(
        self,
        *,
        mode: str,
        turn_id: str | None = None,
    ) -> int:
        """Flush all pending voice-response card attach waiters for the current generation."""
        pending = getattr(self, "_pending_voice_outcome_attaches", None)
        if not isinstance(pending, list) or not pending:
            return 0
        entries = list(pending)
        pending.clear()
        cur_gen = ProactiveMixin._get_task_outcome_generation(self)
        scheduled = 0
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            timer = entry.get("timer")
            if timer is not None and callable(getattr(timer, "cancel", None)):
                timer.cancel()
            entry_gen = entry.get("generation")
            if isinstance(entry_gen, int) and entry_gen != cur_gen:
                continue
            batch = entry.get("batch") or ()
            if batch:
                ProactiveMixin._schedule_callback_task_outcome_commit(
                    self,
                    batch,
                    mode=mode,
                    turn_id=turn_id,
                    expected_generation=entry_gen if isinstance(entry_gen, int) else cur_gen,
                )
                scheduled += 1
        return scheduled

    def _note_voice_reply_turn_emitted(self, turn_id: str | None) -> None:
        """Record an emitted AI response turn id and attach any waiting voice outcome cards."""
        clean_tid = str(turn_id or "").strip()
        if not clean_tid:
            return
        self._voice_reply_turn_seq = int(getattr(self, "_voice_reply_turn_seq", 0) or 0) + 1
        self._last_voice_reply_turn_id = clean_tid
        ProactiveMixin._resolve_pending_voice_outcome_attaches(
            self,
            mode="attach",
            turn_id=clean_tid,
        )

    def _note_voice_user_input_interrupted(self) -> None:
        """Record a real user utterance and degrade pending voice outcome attaches to standalone."""
        self._voice_user_input_seq = int(getattr(self, "_voice_user_input_seq", 0) or 0) + 1
        ProactiveMixin._resolve_pending_voice_outcome_attaches(self, mode="standalone")

    def _note_voice_response_completed(self) -> None:
        """Degrade any still-waiting voice outcome attaches (e.g. audio-only reply) to standalone."""
        ProactiveMixin._resolve_pending_voice_outcome_attaches(self, mode="standalone")

    def _defer_voice_outcome_attach(
        self,
        batch: list[dict],
        *,
        generation: int,
    ) -> None:
        """Hold acknowledged voice outcome cards until the actual AI response turn id is emitted."""
        if not batch:
            return
        pending = getattr(self, "_pending_voice_outcome_attaches", None)
        if not isinstance(pending, list):
            pending = []
            self._pending_voice_outcome_attaches = pending
        entry: dict[str, Any] = {
            "batch": list(batch),
            "generation": generation,
            "timer": None,
        }
        pending.append(entry)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if entry in pending:
                pending.remove(entry)
            ProactiveMixin._schedule_callback_task_outcome_commit(
                self,
                entry["batch"],
                mode="standalone",
                expected_generation=generation,
            )
            return

        def _on_attach_wait_timeout(_entry: dict[str, Any] = entry) -> None:
            cur_pending = getattr(self, "_pending_voice_outcome_attaches", None)
            if not isinstance(cur_pending, list) or _entry not in cur_pending:
                return
            cur_pending.remove(_entry)
            if ProactiveMixin._get_task_outcome_generation(self) != generation:
                return
            ProactiveMixin._schedule_callback_task_outcome_commit(
                self,
                _entry["batch"],
                mode="standalone",
                expected_generation=generation,
            )

        wait_s = max(0.0, float(_VOICE_OUTCOME_ATTACH_WAIT_S))
        entry["timer"] = loop.call_later(wait_s, _on_attach_wait_timeout)

    def _collect_tracked_task_outcome_callbacks(self) -> list[dict]:
        """Gather uncommitted task_outcome callbacks across queues and takeover sinks."""
        candidates: list[dict] = []
        for cb in (getattr(self, "pending_agent_callbacks", None) or []):
            if isinstance(cb, dict):
                candidates.append(cb)
        manager = getattr(self, "proactive_manager", None)
        for cue in (getattr(manager, "_queue", None) or []):
            cb = getattr(cue, "callback", None)
            if isinstance(cb, dict):
                candidates.append(cb)
        tracked = getattr(self, "_tracked_task_outcome_callbacks", None)
        if isinstance(tracked, dict):
            for cb in list(tracked.values()):
                if isinstance(cb, dict):
                    candidates.append(cb)
        return candidates

    def _clear_withdrawn_card_output_hint(self, cb: dict, delivery_id: str) -> None:
        """Strip stale card-bound ``output_hint`` after withdrawing a staged card."""
        current_hint = str(cb.get("output_hint") or "").strip()
        if not current_hint:
            return
        card_hint = str(cb.get("_task_outcome_output_hint") or "").strip()
        is_card_bound = bool(card_hint and current_hint == card_hint) or (
            not card_hint
            and ProactiveMixin._callback_has_task_outcome(cb)
            and cb.get("origin") == "task_result"
            and not cb.get("question")
        )
        if not is_card_bound:
            return
        cb.pop("output_hint", None)
        cb.pop("_task_outcome_output_hint", None)
        if not delivery_id:
            return
        for extra in (getattr(self, "pending_extra_replies", None) or ()):
            if (
                isinstance(extra, dict)
                and str(extra.get("_callback_delivery_id") or "").strip() == delivery_id
                and str(extra.get("output_hint") or "").strip() == current_hint
            ):
                extra.pop("output_hint", None)

    def invalidate_staged_task_outcomes_for_reset(self) -> list[str]:
        """Synchronously advance conversation generation on ``new=True`` reset.

        - Already-dequeued in-flight callbacks (e.g. a voice proactive ack timer
          from the cleared turn) keep the old generation and are marked committed
          so they never leak into the brand-new chat.
        - Callbacks still queued in ``pending_agent_callbacks`` /
          ``proactive_manager._queue`` / active takeover sinks have their old
          staged cards withdrawn with ``mark_committed=False`` and their
          generation updated to the new conversation so they re-stage and commit
          cleanly when delivered in the new session.
        """
        new_gen = self._bump_task_outcome_generation()
        ProactiveMixin._cancel_pending_voice_outcome_attaches(self)
        pending = getattr(self, "_pending_task_outcome_commits", None)
        if isinstance(pending, dict):
            pending.clear()

        live_queued_ids: set[int] = set()
        live_queued: list[dict] = []
        for cb in (getattr(self, "pending_agent_callbacks", None) or []):
            if isinstance(cb, dict):
                live_queued_ids.add(id(cb))
                live_queued.append(cb)
        manager = getattr(self, "proactive_manager", None)
        for cue in (getattr(manager, "_queue", None) or []):
            cb = getattr(cue, "callback", None)
            if isinstance(cb, dict):
                live_queued_ids.add(id(cb))
                live_queued.append(cb)
        tracked = getattr(self, "_tracked_task_outcome_callbacks", None)
        tracked_values = list(tracked.values()) if isinstance(tracked, dict) else []
        for cb in tracked_values:
            if (
                isinstance(cb, dict)
                and cb.get("_task_outcome_sink_owned")
                and id(cb) not in live_queued_ids
            ):
                live_queued_ids.add(id(cb))
                live_queued.append(cb)

        delivery_ids: list[str] = []
        seen_ids: set[str] = set()

        for cb in live_queued:
            delivery_id = str(cb.get("_callback_delivery_id") or "").strip()
            was_staged = bool(cb.get("_task_outcome_staged"))
            was_committed = bool(cb.get("_task_outcome_committed"))
            cb["_task_outcome_staged"] = False
            if not was_committed:
                cb["_task_outcome_generation"] = new_gen
            if was_staged or was_committed:
                self._clear_withdrawn_card_output_hint(cb, delivery_id)
            if delivery_id and was_staged and not was_committed:
                if delivery_id not in seen_ids:
                    seen_ids.add(delivery_id)
                    delivery_ids.append(delivery_id)

        for cb in tracked_values:
            if not isinstance(cb, dict) or id(cb) in live_queued_ids:
                continue
            delivery_id = str(cb.get("_callback_delivery_id") or "").strip()
            was_staged = bool(cb.get("_task_outcome_staged"))
            was_committed = bool(cb.get("_task_outcome_committed"))
            cb["_task_outcome_staged"] = False
            cb["_task_outcome_committed"] = True
            if delivery_id and delivery_id not in seen_ids and was_staged and not was_committed:
                seen_ids.add(delivery_id)
                delivery_ids.append(delivery_id)

        if isinstance(tracked, dict):
            for did, cb in list(tracked.items()):
                if (
                    not isinstance(cb, dict)
                    or id(cb) not in live_queued_ids
                    or cb.get("_task_outcome_committed")
                ):
                    tracked.pop(did, None)
        return delivery_ids

    def schedule_withdraw_task_outcomes_after_reset(self, *, timeout_s: float = 1.0) -> int:
        """Synchronously revoke card eligibility and dispatch withdraw frames in a bounded background task."""
        delivery_ids = self.invalidate_staged_task_outcomes_for_reset()
        if not delivery_ids:
            return 0
        fire = getattr(self, "_fire_task", None)
        if not callable(fire):
            return len(delivery_ids)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return len(delivery_ids)

        async def _send_withdraws() -> None:
            for delivery_id in delivery_ids:
                try:
                    await asyncio.wait_for(
                        self.commit_task_outcome(delivery_id, mode="withdraw"),
                        timeout=timeout_s,
                    )
                except Exception as exc:
                    logger.debug(
                        "[%s] reset withdraw_staged_task_outcomes timed out/failed (id=%s): %s",
                        getattr(self, "lanlan_name", ""),
                        delivery_id,
                        type(exc).__name__,
                    )

        fire(_send_withdraws())
        return len(delivery_ids)

    async def withdraw_staged_task_outcomes(self, *, mark_committed: bool = True) -> int:
        """Withdraw uncommitted staged ``task_outcome`` cards on character switch or chat clear."""
        if mark_committed:
            self._bump_task_outcome_generation()
            ProactiveMixin._cancel_pending_voice_outcome_attaches(self)
            pending = getattr(self, "_pending_task_outcome_commits", None)
            if isinstance(pending, dict):
                pending.clear()
        candidates = self._collect_tracked_task_outcome_callbacks()
        seen_ids: set[str] = set()
        withdrawn = 0
        for cb in candidates:
            delivery_id = str(cb.get("_callback_delivery_id") or "").strip()
            if (
                not delivery_id
                or delivery_id in seen_ids
                or cb.get("_task_outcome_committed")
                or not cb.get("_task_outcome_staged")
            ):
                if mark_committed and isinstance(cb, dict) and ProactiveMixin._callback_has_task_outcome(cb):
                    cb["_task_outcome_committed"] = True
                continue
            seen_ids.add(delivery_id)
            cb["_task_outcome_staged"] = False
            if mark_committed:
                cb["_task_outcome_committed"] = True
            else:
                self._clear_withdrawn_card_output_hint(cb, delivery_id)
            if await self.commit_task_outcome(delivery_id, mode="withdraw"):
                withdrawn += 1
        if mark_committed:
            tracked = getattr(self, "_tracked_task_outcome_callbacks", None)
            if isinstance(tracked, dict):
                tracked.clear()
        return withdrawn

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
        if not isinstance(enabled, bool):
            return
        # The frontend re-sends consent=false on every settings save, sync and
        # reconnect. Only an actual allowed -> revoked change clears caches:
        # afterwards they can only hold manual-share frames, which privacy
        # mode does not stop and proactive turns no longer use.
        revoked = not enabled and getattr(self, "_proactive_vision_enabled", None) is not False
        if revoked:
            self._proactive_vision_revocation_epoch = (
                getattr(self, "_proactive_vision_revocation_epoch", 0) + 1
            )
            self._screen_consent_revocation_epoch = (
                getattr(self, "_screen_consent_revocation_epoch", 0) + 1
            )
        self._proactive_vision_enabled = enabled
        if revoked:
            # Independent ASR keeps its own live-frame cache for the next
            # user turn; frames captured before the revocation must not ride it.
            if hasattr(self, "_latest_independent_visual_frame"):
                self._latest_independent_visual_frame = None
            if hasattr(self, "_prerecord_visual_frames"):
                self._prerecord_visual_frames = []
            # The session forgets what it captured automatically: the text
            # session strips those images from its history and drops a staged
            # proactive screenshot (discard_auto_captured_history_images, which
            # includes discard_cached_visual_context); the realtime session
            # drops its cached frame (discard_cached_visual_context).
            session = getattr(self, "session", None)
            discard = getattr(
                session, "discard_auto_captured_history_images", None
            ) or getattr(
                session,
                "discard_cached_visual_context",
                None,
            )
            if callable(discard):
                try:
                    discard()
                except Exception:
                    logger.warning(
                        "[%s] failed to discard automatically captured images after consent revocation",
                        getattr(self, "lanlan_name", ""),
                        exc_info=True,
                    )

    def invalidate_proactive_vision_rounds(self) -> None:
        """End the screen access of proactive rounds already in flight.

        The frontend sends this when Proactive Chat or its Screen Share option
        turns proactive vision off while privacy mode still allows it. Those
        switches only gate new requests in the browser; a round that already
        started (a voice nudge with vision, a text round with a screenshot)
        compares this epoch on every visual step and drops its screen once it
        moved. Unlike a consent revocation, consent stays granted and this
        method clears nothing itself: the switches do not govern manual screen
        sharing. Screen inspection sends it too when a shared tab is switched
        in place ("Share this tab instead"): evidence of the former tab, held
        by the reply that read it, must not be sent on. That reply's next
        consent recheck sees the moved epoch, releases its screen evidence and
        empties its snapshot cache; with no such reply in flight, the cache
        is emptied at the next screen call (owner change) or by expiry.
        """
        self._proactive_vision_revocation_epoch = (
            getattr(self, "_proactive_vision_revocation_epoch", 0) + 1
        )

    def _proactive_round_owned(self, round_id: str | None) -> bool:
        """Whether ``round_id`` still owns the proactive round; ``None`` opts out.

        Session teardown retires the round ID but keeps ``current_speech_id``,
        so SID guards alone cannot see a retired round.
        """
        return round_id is None or (
            getattr(self, "_proactive_screenshot_request_id", None) == round_id
            and getattr(getattr(self, "state", None), "proactive_round_id", None) == round_id
        )

    async def _proactive_screenshot_declined(self) -> bool:
        """Read current consent strictly: unreadable preferences must not grant capture."""
        try:
            settings = await _core_facade.aload_global_conversation_settings(strict=True)
            return (
                getattr(self, "_proactive_vision_enabled", None) is False
                or settings.get("proactiveVisionEnabled", True) is not True
            )
        except Exception as exc:
            logger.warning("Proactive screenshot privacy check failed; declining capture: %s", exc)
            return True

    @staticmethod
    def _terminal_callback_image_rejections() -> frozenset[str]:
        return frozenset({
            "analysis_empty",
            "invalid_payload",
            "payload_too_large",
        })

    def note_user_engagement(self, *, at: float | None = None) -> None:
        """Record a genuine user interaction for silence-aware proactive guards."""
        engagement_at = float(time.time() if at is None else at)
        previous = self.last_user_engagement_time
        self.last_user_engagement_time = (
            engagement_at
            if previous is None
            else max(float(previous), engagement_at)
        )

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
        """Inject a text prompt to nudge the voice model into speaking.

        This is the **only** caller of ``OmniRealtimeClient.prompt_ephemeral``
        for the voice-chat proactive feature.  It is completely independent of
        ``trigger_agent_callbacks`` (which handles agent task results).

        ``language`` is a request-local rendering override. It intentionally
        does not update the manager's durable or fallback language state.

        ``allow_vision`` is False when the request did not enable the screen
        source; the cached frame then stays out of this turn. Live consent is
        re-checked inside ``prompt_ephemeral`` on every visual step.

        ``vision_consent_epoch`` is the revocation epoch the proactive request
        started under (the HTTP entry); a revocation or a switch-off since then
        already counts. None: start from the current epoch.

        Returns True if the text turn was sent, False if skipped.
        """
        # Same rule as the text path's consent checker: a revocation during
        # this nudge, including while it waits for the lock below, ends its
        # vision for good, even if consent is granted again before the frame
        # would be sent.
        vision_epoch = (
            getattr(self, "_proactive_vision_revocation_epoch", 0)
            if vision_consent_epoch is None
            else vision_consent_epoch
        )
        # Share the callback-inject lock so a scheduled nudge cannot register a
        # second no-id fallback while an agent callback inject is unresolved.
        async with self._voice_proactive_inject_lock:
            # A user turn can start and finish while this opening waits.
            if still_allowed is not None and not still_allowed():
                return False
            session = self.session
            if not self.is_active or not isinstance(session, OmniRealtimeClient):
                return False
            if self.is_goodbye_silent():
                logger.info("[%s] voice proactive nudge skipped: goodbye silent", self.lanlan_name)
                return False
            if self._takeover_active:
                logger.info("[%s] voice proactive nudge skipped: session takeover active", self.lanlan_name)
                return False
            if self.is_hot_swap_imminent:
                logger.info("[%s] voice proactive nudge skipped: hot-swap imminent", self.lanlan_name)
                return False
            if getattr(session, "_proactive_inject_awaiting_outcome", False):
                logger.info(
                    "[%s] voice proactive nudge skipped: another proactive inject is awaiting outcome",
                    self.lanlan_name,
                )
                return False
            _lang = normalize_language_code(
                language or self.user_language,
                format='full',
            ) or 'en'
            # Another proactive turn speaks now: a builtin follow-up's grant
            # bound to an earlier inject ends here (main_logic.toolkit.turn_check).
            from main_logic.toolkit.turn_check import end_inject_grant

            end_inject_grant(self)
            delivered = await session.prompt_ephemeral(
                language=_lang,
                user_turn_active=self._independent_asr_user_turn_active,
                session_owned=lambda: self.is_active and self.session is session,
                vision_allowed=lambda: (
                    allow_vision
                    and getattr(self, "_proactive_vision_enabled", None) is not False
                    and getattr(self, "_proactive_vision_revocation_epoch", 0) == vision_epoch
                ),
            )
        if delivered:
            logger.info("[%s] voice proactive nudge delivered (%s)", self.lanlan_name, _lang)
        else:
            logger.info("[%s] voice proactive nudge skipped (guard)", self.lanlan_name)
        return delivered

    # ------------------------------------------------------------------
    # Proactive streaming helpers (Phase 2 streaming TTS +complete-text delivery).
    # ------------------------------------------------------------------

    async def request_fresh_screenshot(
        self, timeout: float = 3.0, *, allow_backend_fallback: bool = True,
        request_id: str | None = None,
    ) -> FreshScreenshot:
        """Request the latest screenshot from the frontend over WebSocket, falling back to backend pyautogui on failure.

        Both paths normalize the screenshot down to 720p/JPEG-80 and return the
        normalized base64 (without prefix), so a native-resolution frontend image
        never goes straight to the vision LLM and trips the proxy's 413.

        Returns a ``FreshScreenshot`` rather than the bare base64: the caller has to
        know which path produced the image before it can decide whether an absent
        avatar position means "the frontend said don't annotate" or merely "the
        frontend was never asked".

        Explicit declines and privacy changes stop capture. A window-bound request
        also forbids desktop fallback if the frontend fails to answer.
        Neither path draws the avatar annotation; the caller owns that step.
        """
        # Service callers pass their own round ID, never borrow the shared ID.
        # Standalone callers get a fresh ID on each request and own only that
        # request: they never take the proactive round's ID, so a main-chat
        # capture and a proactive round can wait side by side.
        scoped = request_id is not None
        if not scoped:
            request_id = uuid4().hex
        records: list[_PendingScreenshot] = []
        try:
            return await ProactiveMixin._capture_fresh_screenshot(
                self, timeout, allow_backend_fallback=allow_backend_fallback,
                request_id=request_id, scoped=scoped, records=records,
            )
        finally:
            # The record outlives the WebSocket wait: a decline arriving after
            # the timeout, while the backend fallback still runs, finds it and
            # vetoes that image. It goes when this request returns.
            pending_requests = getattr(self, "_screenshot_requests", None)
            for record in records:
                if pending_requests and pending_requests.get(request_id) is record:
                    del pending_requests[request_id]

    async def _capture_fresh_screenshot(
        self, timeout: float, *, allow_backend_fallback: bool, request_id: str,
        scoped: bool, records: list,
    ) -> FreshScreenshot:
        """Body of ``request_fresh_screenshot``; its record is cleaned up by the caller."""
        # A revocation while capturing ends this request for good, even if consent
        # is granted again before the image would be returned (same rule as the
        # round-level consent checker).
        vision_epoch = getattr(self, "_proactive_vision_revocation_epoch", 0)

        def still_owned() -> bool:
            if getattr(self, "_proactive_vision_revocation_epoch", 0) != vision_epoch:
                return False
            if not scoped:
                # A standalone request ends only with its caller or a revocation.
                return True
            return (
                getattr(self, "_proactive_screenshot_request_id", None) == request_id
                and getattr(getattr(self, "state", None), "proactive_round_id", request_id) == request_id
            )

        if not still_owned():
            return FreshScreenshot(declined=True)
        if await ProactiveMixin._proactive_screenshot_declined(self) or not still_owned():
            return FreshScreenshot(declined=True)

        # Strategy 1: frontend WebSocket screenshot.
        if self.websocket:
            pending = None
            pending_requests = _screenshot_requests(self)
            try:
                loop = asyncio.get_running_loop()
                # One record per request: its future and the avatar position
                # that arrives with its reply. Another request never shares it.
                pending = _PendingScreenshot(future=loop.create_future())
                pending_requests[request_id] = pending
                records.append(pending)
                await self.websocket.send_json({
                    "type": "request_screenshot", "request_id": request_id,
                })
                reply = await asyncio.wait_for(pending.future, timeout=timeout)
                if not still_owned():
                    return FreshScreenshot(declined=True)
                if reply.declined:
                    return reply
                b64 = reply.b64
                # The position resolved together with this request's image.
                ws_av_pos = pending.avatar_position
                if b64:
                    # Some frontend captures (e.g. Electron main-process captureSourceAsDataUrl) return native
                    # resolution without 720p scaling, reaching ~1.4MB base64, rejected by proxy nginx
                    # with 413 Request Entity Too Large when sent directly to vision LLMs.
                    # Mirror pyautogui fallback below: compress to 720p/JPEG-80 before returning
                    # (avatar annotation may re-encode afterward). Compression failures retain originals.
                    try:
                        from utils.screenshot_utils import (
                            decode_and_compress_screenshot_b64,
                            COMPRESS_TARGET_HEIGHT, COMPRESS_JPEG_QUALITY,
                        )
                        b64 = await asyncio.to_thread(
                            decode_and_compress_screenshot_b64,
                            b64, COMPRESS_TARGET_HEIGHT, COMPRESS_JPEG_QUALITY,
                        )
                    except Exception as comp_err:
                        logger.warning(
                            "[%s] request_fresh_screenshot WS compress failed, using raw: %s",
                            self.lanlan_name, comp_err,
                        )
                    # Privacy may be enabled while waiting for the frontend or compressing; legacy clients must honor it too.
                    if await ProactiveMixin._proactive_screenshot_declined(self) or not still_owned():
                        return FreshScreenshot(declined=True)
                    return FreshScreenshot(
                        b64=b64, source="websocket", avatar_position=ws_av_pos,
                    )
            except (asyncio.TimeoutError, Exception) as e:
                logger.warning("[%s] request_fresh_screenshot WS failed: %s", self.lanlan_name, e)
            finally:
                if pending is not None and not pending.future.done():
                    pending.future.cancel()

        # The initial request carries window constraints; frontend timeouts or disconnects must not expand capture to the desktop.
        if not still_owned():
            return FreshScreenshot(declined=True)
        if await ProactiveMixin._proactive_screenshot_declined(self) or not still_owned():
            return FreshScreenshot(declined=True)
        if not allow_backend_fallback:
            # No new desktop capture; an ordinary timeout may still reuse the
            # already validated Phase-1 window image. Only a decline forbids it.
            return FreshScreenshot()

        # Strategy 2: backend pyautogui fallback for local connections only; remote-server captures are meaningless.
        is_local = False
        try:
            ws = self.websocket
            if ws and hasattr(ws, 'client') and ws.client:
                # Same entry point as the screenshot route; imported lazily like
                # manager.py does, since main_logic.activity's package init is heavy.
                from main_logic.activity.system_signals import is_remote_backend_deployment
                # Same policy as the backend screenshot route: a direct loopback
                # peer (dual-stack ::ffff:127.0.0.1 included), no proxy-forwarded
                # connection in proxy mode, and never in remote deployments.
                is_local = (
                    is_direct_loopback_peer(ws.client.host, getattr(ws, 'headers', None) or {})
                    and not is_remote_backend_deployment()
                )
        except Exception:
            # Introspection failure just means "not local" — keep the False default.
            pass
        if is_local:
            try:
                from utils.screenshot_utils import compress_screenshot, COMPRESS_TARGET_HEIGHT, COMPRESS_JPEG_QUALITY
                import base64 as b64mod
                def _capture_and_compress() -> bytes:
                    shot = capture_desktop_screenshot()
                    if shot.mode in ('RGBA', 'LA', 'P'):
                        shot = shot.convert('RGB')
                    return compress_screenshot(
                        shot,
                        target_h=COMPRESS_TARGET_HEIGHT,
                        quality=COMPRESS_JPEG_QUALITY,
                    )

                jpg_bytes = await asyncio.to_thread(_capture_and_compress)
                if await ProactiveMixin._proactive_screenshot_declined(self) or not still_owned():
                    return FreshScreenshot(declined=True)
                b64_str = b64mod.b64encode(jpg_bytes).decode('utf-8')
                logger.info("[%s] request_fresh_screenshot: 后端 pyautogui 兜底成功 (%dKB)", self.lanlan_name, len(jpg_bytes) // 1024)
                # No watermark here: backend has no Avatar coordinates belonging to this image. Callers
                # decide coordinate eligibility by source (see FreshScreenshot).
                return FreshScreenshot(b64=b64_str, source="backend_fallback")
            except Exception as e2:
                logger.warning("[%s] request_fresh_screenshot backend fallback failed: %s", self.lanlan_name, e2)

        # Recheck privacy after capture errors so a refusal is not treated as an ordinary failure that permits reusing an old image.
        return FreshScreenshot(declined=(
            await ProactiveMixin._proactive_screenshot_declined(self) or not still_owned()
        ))

    def resolve_screenshot_request(
        self, b64: str, avatar_position: dict | None = None, *, declined: bool = False,
        request_id: str | None = None,
    ):
        """Called by the WebSocket router to hand the frontend's returned screenshot -- and its avatar verdict -- to the waiting future.

        The position travels with the image instead of through ``_avatar_position``
        on purpose: that field is rewritten by every stream_data frame, so a screen
        share frame arriving between this call and the requester waking up would
        silently swap the coordinates.
        """
        pending_requests = getattr(self, "_screenshot_requests", None) or {}
        active_id = getattr(self, "_proactive_screenshot_request_id", None)
        if request_id is not None and not isinstance(request_id, str):
            # Malformed (e.g. a JSON array): unhashable as a key, and no
            # request ever has such an ID.
            return
        if request_id is None:
            # Legacy browsers omit the ID. Such a reply is only attributable
            # when one request could have asked for it: the lone waiting
            # request, or the proactive round (which may already have timed
            # out and still takes a late refusal). Ambiguous replies are
            # dropped rather than handed to the wrong waiter.
            candidates = set(pending_requests)
            if active_id is not None:
                candidates.add(active_id)
            if len(candidates) != 1:
                return
            request_id = next(iter(candidates))
        pending = pending_requests.get(request_id)
        if pending is None and request_id != active_id:
            # A reply for a finished or unknown request has no side effects.
            return
        if declined:
            # A refusal arriving after the screenshot timeout still vetoes an
            # image waiting on model creation; it does not disable future rounds.
            self._proactive_vision_revocation_epoch = (
                getattr(self, "_proactive_vision_revocation_epoch", 0) + 1
            )
        if pending is not None and not pending.future.done():
            self._avatar_position = avatar_position
            # Ordering matters: store coordinates before resolving so awakened waiters find matching values.
            pending.avatar_position = (
                avatar_position if isinstance(avatar_position, dict) and avatar_position else None
            )
            # An explicit refusal takes precedence over image content; do not treat it as an empty image and capture again.
            pending.future.set_result(FreshScreenshot(
                b64="" if declined else b64,
                source="websocket",
                declined=declined,
            ))

    async def prepare_proactive_delivery(
        self, min_idle_secs: float = 10.0, *, round_id: str | None = None,
    ) -> bool:
        """Pre-checks before Phase 2 streaming + speech_id generation. Returns True if it's OK to proceed."""
        def _user_active_recently() -> bool:
            now = time.time()
            activity_times = (
                self.last_user_activity_time,
                self.last_user_engagement_time,
            )
            return any(
                timestamp is not None
                and now - float(timestamp) < min_idle_secs
                for timestamp in activity_times
            )

        def _user_engaged_recently() -> bool:
            now = time.time()
            timestamp = self.last_user_engagement_time
            return (
                timestamp is not None
                and now - float(timestamp) < min_idle_secs
            )

        def _round_owned() -> bool:
            return ProactiveMixin._proactive_round_owned(self, round_id)

        if not _round_owned():
            return False
        if self.is_goodbye_silent():
            logger.info("[%s] prepare_proactive_delivery: goodbye silent", self.lanlan_name)
            return False
        # Early preemption check before any await/sid mutation prevents a user taking over just after entry
        # from having user_sid overwritten by current_speech_id later. Default reset() ignores active
        # phases to protect incidental auto-start resets, while end_session forces clearing via force=True.
        # This short circuit ignores reset semantic differences, merely abandoning preempted
        # proactive rounds earlier.
        if self.state.is_proactive_preempted():
            logger.info("[%s] prepare_proactive_delivery: preempted before claim", self.lanlan_name)
            return False
        if _user_active_recently():
            logger.info("[%s] prepare_proactive_delivery: user active recently", self.lanlan_name)
            return False
        if self.is_active and isinstance(self.session, OmniRealtimeClient):
            logger.info("[%s] prepare_proactive_delivery: voice session active", self.lanlan_name)
            return False
        if not self.websocket:
            return False
        try:
            if (hasattr(self.websocket, 'client_state')
                    and self.websocket.client_state != self.websocket.client_state.CONNECTED):
                return False
        except Exception:
            # ws state introspection failed — fall through to the remaining gates.
            pass
        auto_started_session = False
        auto_start_activity_baseline = None
        if not self.session or not hasattr(self.session, '_conversation_history'):
            try:
                await self.start_session(self.websocket, new=False, input_mode='text')
                auto_started_session = True
                auto_start_activity_baseline = self.last_user_activity_time
            except asyncio.CancelledError as exc:
                if not self._consume_start_retirement_cancellation(exc):
                    raise
                logger.info("[%s] prepare_proactive_delivery: session start cancelled", self.lanlan_name)
                return False
            except Exception as e:
                logger.warning("[%s] prepare_proactive_delivery: session start failed: %s", self.lanlan_name, e)
                return False
            if not self.session or not hasattr(self.session, '_conversation_history'):
                return False
            # Costly auto-start await; recheck user preemption.
            if self.state.is_proactive_preempted():
                logger.info("[%s] prepare_proactive_delivery: preempted during auto-start", self.lanlan_name)
                return False
        # ``finish_proactive_delivery`` must stage the committed text before
        # terminal signals and cannot insert an await there. Pay the first
        # corpus read here, before the proactive turn is claimed or visible.
        try:
            from memory.anti_repeat import get_anti_repeat_corpus
            await get_anti_repeat_corpus().apreload(self.lanlan_name)
        except Exception as exc:  # pragma: no cover - best-effort cache
            logger.debug("[AntiRepeat] proactive preload skipped: %s", exc)
        async with self.lock:
            # Recheck under lock: USER_INPUT rotates sid under self.lock, setting sticky preempt
            # before mutation; never write current_speech_id after preemption.
            if not _round_owned() or self.state.is_proactive_preempted():
                logger.info("[%s] prepare_proactive_delivery: preempted in claim lock", self.lanlan_name)
                return False
            # UI-only engagement does not rotate the proactive SID, so repeat
            # the shared idle check after session startup and lock waiting.
            if auto_started_session:
                user_active_before_claim = _user_engaged_recently() or (
                    self.last_user_activity_time != auto_start_activity_baseline
                    and _user_active_recently()
                )
            else:
                user_active_before_claim = _user_active_recently()
            if user_active_before_claim:
                logger.info(
                    "[%s] prepare_proactive_delivery: user active before claim",
                    self.lanlan_name,
                )
                return False
            # A turn she starts herself: the toolkit refuses calls from it.
            claim_sid = rotate_manager_speech_id(
                self, str(uuid4()), assistant_initiated=True
            )
            claim_user_engagement_time = self.last_user_engagement_time
        # State machine formally claims turn. Subscribers (diagnostics/frontend sync) now
        # observe proactive_sid matching current_speech_id.
        round_payload = {"round_id": round_id} if round_id is not None else {}
        await self.state.fire(SessionEvent.PROACTIVE_CLAIM, sid=claim_sid, **round_payload)
        if not _round_owned():
            return False
        # ``fire`` may wait for the state-machine write lock. UI-only
        # engagement does not rotate ``current_speech_id``, so without this
        # post-await check a click arriving in that window would be treated as
        # the baseline for the new proactive turn. Callers return immediately
        # when prepare says False, so clean up the claim here.
        if (
            self.state.is_proactive_preempted(claim_sid)
            or self.last_user_engagement_time != claim_user_engagement_time
        ):
            logger.info(
                "[%s] prepare_proactive_delivery: user engaged while claiming",
                self.lanlan_name,
            )
            await self.state.fire(SessionEvent.PROACTIVE_DONE, **round_payload)
            return False
        return True

    async def feed_tts_chunk(
        self,
        text: str,
        expected_speech_id: str | None = None,
        expected_user_engagement_time: Any = Ellipsis,
        expected_round_id: str | None = None,
        *,
        first_output_allowed: Callable[[], bool] | None = None,
    ) -> bool:
        """Feed text to the TTS pipeline only, without sending it to the frontend display.

        expected_speech_id: if not None and it doesn't match the current
        current_speech_id (meaning the caller's turn has been taken over by another
        path, e.g. the user interrupted during proactive streaming), drop this
        chunk and return. The check happens inside the lock to stay atomic with
        the enqueue, so proactive text can't be mislabeled with the new turn's
        speech_id and flow into the user's normal reply audio.

        expected_user_engagement_time: when supplied (including an expected
        ``None``), drop if genuine UI engagement advanced while this call waited
        for the TTS lock. Returns whether the chunk was accepted.

        expected_round_id: when supplied, drop if the proactive round was retired
        (e.g. by a session restart) while this call waited for the TTS lock.
        """
        if getattr(self, "_takeover_active", False):
            return False
        if not ProactiveMixin._proactive_round_owned(self, expected_round_id):
            return False
        if not self.use_tts:
            return True
        async with self.tts_cache_lock:
            if getattr(self, "_takeover_active", False):
                return False
            if not ProactiveMixin._proactive_round_owned(self, expected_round_id):
                logger.debug("feed_tts_chunk drop: proactive round retired len=%d", len(text))
                return False
            if expected_speech_id is not None and self.current_speech_id != expected_speech_id:
                logger.debug(
                    "feed_tts_chunk drop: expected_sid=%s current_sid=%s len=%d",
                    expected_speech_id, self.current_speech_id, len(text),
                )
                return False
            if (
                expected_user_engagement_time
                is not Ellipsis
                and self.last_user_engagement_time
                != expected_user_engagement_time
            ):
                logger.debug(
                    "feed_tts_chunk drop: user engagement advanced "
                    "expected=%s current=%s len=%d",
                    expected_user_engagement_time,
                    self.last_user_engagement_time,
                    len(text),
                )
                return False
            # The caller supplies this guard only before its first output.
            if first_output_allowed is not None and not first_output_allowed():
                return False
            if self.tts_ready and self.tts_thread and self.tts_thread.is_alive():
                try:
                    self._enqueue_tts_text_chunk(self.current_speech_id, text)
                except Exception as e:
                    logger.warning(f"⚠️ feed_tts_chunk 失败: {e}")
                    return False
            else:
                self.tts_pending_chunks.append((self.current_speech_id, text))
                # Restart dead workers with 12s cooldown, avoiding reconnect storms.
                if self.tts_thread and not self.tts_thread.is_alive():
                    self._respawn_tts_worker()
            return True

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
        """Wrap-up after streaming completes: deliver the full text in one shot + record history + TTS/turn end signals.

        expected_speech_id: if not None and it no longer matches
        current_speech_id after entering _proactive_write_lock, the user
        interrupted and took over the turn between the end of the Phase 2 stream
        and finish (stream_text cleared the queue + rotated the sid). In that case
        the frontend/history/TTS end signals must all be skipped, or the proactive
        text bubble would appear after the user's reply, history would be
        polluted, and TTS done would wrongly terminate the user's in-progress
        reply.

        expected_user_engagement_time: when supplied (including an expected
        ``None``), skip the commit if genuine UI engagement advanced before the
        final commit boundary. The caller must clear any TTS chunk already queued
        before this check.

        expected_round_id: when supplied, skip the commit if the proactive round
        was retired (e.g. by a session restart). Rechecked at the publish
        boundary, because teardown keeps ``current_speech_id`` unchanged.

        action_note: optional; when non-empty it is appended to the tail of that
        AIMessage's content in _conversation_history (history-only — never enters
        send_lanlan_response or TTS). Used to leave "what song was actually
        played / what content was shared / where it came from" as metadata for
        the LLM to see next turn, so when the user asks "what was that song just
        now" the AI isn't clueless — remembering only what it said but not what
        it did. Construction logic in
        ``config.prompts.prompts_proactive.build_proactive_action_note``.

        vision_screenshot_b64: optional; the screen this proactive round obtained
        when a vision model was available (the caller passes it whenever a
        screenshot was captured, regardless of which channel the talk landed on).
        Staged onto the session (NOT committed into history as an image) only on a
        genuine commit, so the user's NEXT text reply folds it in as leading
        visual context — the conversation model otherwise sees only the proactive
        text and can't tell what was on screen. Passing None clears any previously
        staged screenshot, so a new proactive round always discards the prior
        cache (and may fill a fresh one). The session enforces a short TTL
        (``_PROACTIVE_SCREENSHOT_TTL_SECONDS``) on the staged screenshot at
        injection time. Staging happens inside the sid-guard
        below, so a user takeover (sid change → early return) never stages a
        screenshot for an undelivered turn.

        vision_consent_epoch: the screen-consent revocation epoch this round
        started under. A revocation since then keeps the screenshot out of the
        slot even if consent was granted again meanwhile; the session re-checks
        the same rule before the screenshot reaches the model. None binds the
        epoch current at staging time.

        Returns True when genuinely persisted, False when skipped due to a sid
        change. The caller uses this to short-circuit downstream side effects
        (_record_proactive_chat / topic usage / surfaced reflection etc.), so
        undelivered content is never recorded as "delivered".
        """
        async with self._proactive_write_lock:
            if expected_speech_id is not None and self.current_speech_id != expected_speech_id:
                logger.info(
                    "[%s] finish_proactive_delivery skip: sid changed (expected=%s current=%s)，用户已接管本轮",
                    self.lanlan_name, expected_speech_id, self.current_speech_id,
                )
                return False
            if not ProactiveMixin._proactive_round_owned(self, expected_round_id):
                logger.info(
                    "[%s] finish_proactive_delivery skip: proactive round retired",
                    self.lanlan_name,
                )
                return False
            if (
                expected_user_engagement_time
                is not Ellipsis
                and self.last_user_engagement_time
                != expected_user_engagement_time
            ):
                logger.info(
                    "[%s] finish_proactive_delivery skip: user engagement advanced "
                    "(expected=%s current=%s)",
                    self.lanlan_name,
                    expected_user_engagement_time,
                    self.last_user_engagement_time,
                )
                return False
            # Freeze commit turn_id: self.lock protects current_speech_id, outside
            # _proactive_write_lock. User preemption through handle_new_message/stream_text before
            # send_lanlan_response could rotate sid, and its default current_speech_id lookup
            # would assign this proactive bubble to the user's new turn, mixing frontend grouping.
            # expected_speech_id already passed through phase2 and was just validated;
            # use that stable snapshot.
            commit_sid = expected_speech_id or self.current_speech_id
            # What tells a user turn that begins during the awaits below from
            # this one: its input moves the engagement time, its reply the sid.
            # getattr: managers built without ``__init__`` (bare test managers).
            engagement_at_commit = getattr(self, "last_user_engagement_time", None)
            # Pin ordinary proactive output to its own origin.
            mark_turn_origin(self, commit_sid, 'proactive')
            # Enter COMMITTING. send_lanlan_response rechecks after its own final await and
            # before synchronous queue writing, preventing stale bubbles even if UI
            # engagement occurs during state.fire or Focus-bubble cleanup.
            #
            round_payload = (
                {"round_id": expected_round_id} if expected_round_id is not None else {}
            )
            await self.state.fire(SessionEvent.PROACTIVE_COMMITTING, **round_payload)
            publication_times: list[float] = []
            observation = {
                "reply_id": uuid4().hex,
                "origin": {"kind": "unknown", "is_proactive": True, "plugin_id": None, "task_id": None},
                "audio_expected": bool(self.use_tts),
                "started": False,
                "closed": False,
                "lifecycle": "proactive_direct",
            }

            def may_publish() -> bool:
                if not ProactiveMixin._proactive_round_owned(self, expected_round_id):
                    return False
                # Only the caller knows whether text is the first output:
                # enabling TTS does not mean it accepted the first chunk.
                if text_still_allowed is not None and not observation["started"]:
                    return text_still_allowed()
                return True

            token = conversation_reply_observation.set(observation)
            try:
                published = await self.send_lanlan_response(
                    full_text,
                    is_first_chunk=True,
                    turn_id=commit_sid,
                    expected_speech_id=expected_speech_id,
                    expected_user_engagement_time=expected_user_engagement_time,
                    on_published=publication_times.append,
                    publish_if=(
                        may_publish
                        if expected_round_id is not None or text_still_allowed is not None
                        else None
                    ),
                )
            except (asyncio.CancelledError, Exception) as exc:
                if observation["started"]:
                    try:
                        self._close_external_reply_observation(
                            observation,
                            "interrupted" if isinstance(exc, asyncio.CancelledError) else "failed",
                        )
                    except Exception:
                        logger.warning("Failed to close proactive reply observation", exc_info=True)
                raise
            finally:
                conversation_reply_observation.reset(token)
            if published is None:
                logger.info(
                    "[%s] finish_proactive_delivery skip: final publish guard rejected",
                    self.lanlan_name,
                )
                return False

            # Flush per-turn AI-text buffer to activity tracker. The regular
            # /api/proactive_chat path doesn't call handle_proactive_complete
            # (only the agent-direct-reply path in main_server.py does), so
            # without this the buffer would carry the proactive text forward
            # and contaminate the next user-initiated turn's AI message.
            if observation["started"]:
                self._close_external_reply_observation(observation, "completed")
            self._flush_ai_turn_text_to_tracker(turn_type="proactive_reply")

            if self.session and hasattr(self.session, '_conversation_history'):
                # action_note enters history only, never frontend send_lanlan_response
                # or TTS. Empty full_text with nonempty notes currently cannot occur
                # (proactive requires text), but concatenation still handles it defensively.
                history_text = full_text
                additional_kwargs = {
                    "anti_repeat_response_id": str(commit_sid),
                    "dialog_source": "proactive",
                }
                if action_note:
                    note = action_note.strip()
                    if note:
                        history_text = f"{full_text}\n{note}" if full_text else note
                        # Persist only the visible character count, never a
                        # second copy of either the reply or the hidden note.
                        additional_kwargs["anti_repeat_visible_text_length"] = str(
                            len(full_text)
                        )
                response_id = str(commit_sid)
                self.session._conversation_history.append(
                    AIMessage(
                        content=history_text,
                        additional_kwargs=additional_kwargs,
                    )
                )
                try:
                    from memory.anti_repeat_effects import (
                        mark_anti_repeat_response_delivered,
                    )

                    mark_anti_repeat_response_delivered(
                        self.lanlan_name,
                        response_id,
                        now=publication_times[0] if publication_times else None,
                    )
                except Exception as _exc:  # pragma: no cover
                    logger.debug(
                        "[AntiRepeatEffects] delivered response link skipped: %s",
                        type(_exc).__name__,
                    )
                # If this round captures a screenshot with an available vision model, stage it in session
                # without writing an image to history. The next user text response through stream_text
                # injects it as leading visual context; otherwise the model sees only proactive wording
                # without knowing the commented-on screen. New proactive rounds replace/clear
                # old cache (None without screenshots); session also enforces a short
                # _PROACTIVE_SCREENSHOT_TTL_SECONDS. Call setters only after sid validation,
                # so user takeover (changed sid ->early return)
                # never stages screenshots for undelivered rounds.
                if hasattr(self.session, "set_proactive_screenshot"):
                    # A revocation since the round started must not leave its
                    # screen for the next user turn, even after a quick off/on;
                    # staging None also clears an older screenshot.
                    consent_epoch = (
                        getattr(self, "_proactive_vision_revocation_epoch", 0)
                        if vision_consent_epoch is None
                        else vision_consent_epoch
                    )

                    # Same rule as proactive_chat's _proactive_vision_consent_checker
                    # (core does not import proactive_chat).
                    def staged_consent_holds() -> bool:
                        return (
                            getattr(self, "_proactive_vision_enabled", None) is not False
                            and getattr(self, "_proactive_vision_revocation_epoch", 0)
                            == consent_epoch
                        )

                    if vision_screenshot_b64 and staged_consent_holds():
                        # The session re-checks before the screenshot is sent.
                        self.session.set_proactive_screenshot(
                            vision_screenshot_b64,
                            consent_check=staged_consent_holds,
                        )
                    else:
                        self.session.set_proactive_screenshot(None)

            # Split anti-repeat corpus updates: synchronous memory update **before** ending signals,
            # without await/cancellation points; persistence afterward. Immediate user responses must
            # already score against newly delivered text, while cancellation during persistence awaits
            # would skip TTS cleanup and both turn ends. Splitting meets both opposing requirements.
            #
            # LLM self-metadata notes do not count as repetition. Source-push channels (songs)
            # inherently use templates; including them pollutes FG windows and shifts other channels'
            # repetition baselines. Exempt ANTI_REPEAT_EXEMPT_SOURCE_TAGS, symmetric
            # with outbound BM25 exemptions.
            staged_anti_repeat = None
            if source_tag not in ANTI_REPEAT_EXEMPT_SOURCE_TAGS:
                try:
                    from memory.anti_repeat import get_anti_repeat_corpus
                    staged_anti_repeat = get_anti_repeat_corpus().stage_output(
                        self.lanlan_name,
                        full_text,
                        is_proactive=True,
                        now=publication_times[0] if publication_times else None,
                    )
                except Exception as _exc:  # pragma: no cover
                    logger.debug("[AntiRepeat] stage proactive skipped: %s", _exc)
                # LLM self-metadata notes do not count as repetition. Source-push channels (songs)
                # inherently use templates; including them pollutes FG windows and shifts other channels'
                # repetition baselines. Exempt ANTI_REPEAT_EXEMPT_SOURCE_TAGS, symmetric
                # with outbound BM25 exemptions.
            if self.use_tts and self.tts_thread and self.tts_thread.is_alive() and not self._tts_done_queued_for_turn:
                try:
                    # Only for this delivery's turn: a user turn begun meanwhile
                    # has its own speech, which this signal would cut off.
                    await self._request_tts_done_for_turn("finish_proactive_delivery", expected_speech_id=commit_sid)
                except Exception:
                    # TTS done-signal is best-effort; the delivery itself already succeeded.
                    pass

            turn_end_msg = {'type': 'system', 'data': 'turn end'}
            if (
                self.current_speech_id == commit_sid
                and getattr(self, "last_user_engagement_time", None) == engagement_at_commit
            ):
                # Carried as by every other turn end, though a turn she
                # starts herself has no task tools to act through.
                if self._close_turn_tool_state():
                    turn_end_msg['acted_through_tools'] = True
            else:
                # The user began a turn while this one was being delivered
                # (the sends and the TTS signal above are awaited). Its words
                # and its tool calls are that turn's, which closes them itself
                # when it ends. Nor may this turn end have cross_server check
                # that turn by it: it carries none of that turn's marks, and a
                # task done through a tool would be dispatched again. The
                # callback kind ends a turn without a check (without setting
                # proactive_kind='agent_callback', so cross_server treats it as
                # ordinary proactive chatter during tail merges).
                turn_end_msg['data'] = 'turn end agent_callback'
            proof = getattr(self, '_chat_original_turns', {}).get(str(commit_sid or ''))
            if proof:
                turn_end_msg['chat_original_id'] = proof['recordId']
            self.sync_message_queue.put(turn_end_msg)
            try:
                await self._get_dialogue_output().send_turn_end(
                    turn_end_msg, desktop_payload={'type': 'system', 'data': 'turn end'},
                )
            except Exception:
                # Turn-end push is best-effort; the client may have gone away.
                pass

            # Persist after every ending signal (memory updated immediately on delivery above),
            # **detached without awaiting**. Delivery is already visible, but return True below
            # is callers' accounting receipt (break reminders/mini-game invites use it to mark
            # sources consumed). Awaiting inserts cancellation between delivered and reported-delivered;
            # CancelledError is BaseException, bypassing except Exception below
            # and causing the same reminder to resend.
            if staged_anti_repeat is not None:
                try:
                    from memory.anti_repeat import get_anti_repeat_corpus
                    get_anti_repeat_corpus().flush_staged_detached(staged_anti_repeat)
                except Exception as _exc:  # pragma: no cover
                    logger.debug("[AntiRepeat] flush proactive skipped: %s", _exc)
        # Never log private proactive text with logger; use local print fallback.
        logger.info("[%s] Proactive stream delivered (text_len=%d)", self.lanlan_name, len(full_text or ""))
        print(f"[{self.lanlan_name}] Proactive stream delivered: {(full_text or '')[:40]}…")
        return True

    def filter_deliverable_callbacks(self, callbacks: list) -> list:
        """Drop undeliverable callbacks and their paired voice mirrors."""
        deliverable = []
        dropped = []
        for callback in callbacks:
            if not isinstance(callback, dict):
                deliverable.append(callback)
                continue
            if callback_is_expired(callback):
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

    async def trigger_agent_callbacks(self) -> bool:
        """Proactively deliver pending agent task results via LLM rephrase.

        Design:
        - Text mode (OmniOfflineClient): claims proactive turn via
          ``state.try_start_proactive()`` then calls ``prompt_ephemeral()`` so
          the LLM generates a styled response in the character's voice.
        - Voice mode (OmniRealtimeClient): defers to hot-swap — callbacks are
          kept in pending_extra_replies for injection via prime_context();
          does not participate in the SM state machine (hot-swap has its own
          independent lifecycle).
        - On failure or when the session is busy, restores callbacks so the next
          handle_response_complete() call will retry automatically.
        - Re-entrancy and the "AI is replying" mutual exclusion are handled by
          the SM's atomic claim; also mutually exclusive with
          ``/api/proactive_chat`` / ``trigger_greeting``.
        """
        def _active_proactive_callbacks(callbacks: list) -> list:
            return [
                cb for cb in callbacks
                if cb.get("delivery_mode") != "passive"
                and not cb.get(DELIVERY_RETRACTED_KEY)
            ]

        sess_type = type(self.session).__name__ if self.session else "None"
        logger.info(
            "[%s] trigger_agent_callbacks enter: session=%s phase=%s pending=%d",
            self.lanlan_name, sess_type, self.state.phase.value, len(self.pending_agent_callbacks),
        )
        if not self.pending_agent_callbacks:
            return False
        self._purge_undeliverable_callbacks()
        if not self.pending_agent_callbacks:
            return False
        if self.is_goodbye_silent():
            ProactiveMixin._schedule_callback_task_outcome_commit(
                self, self.pending_agent_callbacks, mode="standalone"
            )
            logger.info(
                "[%s] trigger_agent_callbacks deferred: goodbye silent, keeping %d callback(s)",
                self.lanlan_name, len(self.pending_agent_callbacks),
            )
            return False
        # Mirror handle_text_data /handle_response_complete: normal chat LLM output is muted
        # during takeover, so dispatch would swallow callbacks and lose their contents.
        # Gate entry, retaining callbacks until takeover releases.
        if self._takeover_active:
            logger.info(
                "[%s] trigger_agent_callbacks deferred: session takeover active, keeping %d callback(s) for next attempt",
                self.lanlan_name, len(self.pending_agent_callbacks),
            )
            return False

        # Hard delivery contract: trigger_agent_callbacks ONLY consumes
        # proactive callbacks. Passive ones must remain in the queue and
        # surface only at the next user turn via drain_agent_callbacks_for_llm.
        # Without this filter, a passive callback enqueued earlier would get
        # piggy-backed onto any later proactive trigger — silently breaking
        # ``delivery="passive"``'s "don't interrupt" promise.
        proactive_cbs = _active_proactive_callbacks(self.pending_agent_callbacks)
        if not proactive_cbs:
            logger.debug(
                "[%s] trigger_agent_callbacks: queue has only passive callbacks (n=%d); deferring to next user turn",
                self.lanlan_name, len(self.pending_agent_callbacks),
            )
            return False

        # Voice mode: directly conversation.item.create(role=user) +response.create,
        # making this character proactively speak callback responses without waiting for user speech.
        #
        # Gate: realtime APIs allow only one active response. While users speak
        # (server VAD automatically creates responses) or previous responses remain active
        # (including prompt_ephemeral proactive responses), new response.create
        # is rejected. Also skip non-IDLE phases with text-mode proactive pipelines running.
        # If either gate blocks, retain callbacks for
        # _finalize_turn_after_emit to retry after response.done.
        if isinstance(self.session, OmniRealtimeClient):
            # Serialize the whole check-and-claim against concurrent trigger
            # tasks (see ``_voice_proactive_inject_lock``). Hold the lock across
            # gate → render → inject → prune; a second task blocks here and,
            # once it acquires, re-filters the (now-pruned) queue and finds
            # nothing left to send.
            async with self._voice_proactive_inject_lock:
                # Read the session INSIDE the lock — start_session / end_session
                # / hot-swap may have swapped or torn it down while we waited
                # for the lock. Re-check the type; if it's no longer a voice
                # session, bail (a text-mode path / no session shouldn't be
                # driven from this branch). Using the lock-time instance for
                # gate + inject avoids injecting into a closing old session.
                voice_sess = self.session
                if not isinstance(voice_sess, OmniRealtimeClient):
                    return False
                # Re-filter inside the lock: a concurrent task may have already
                # injected+pruned these cbs while we waited on the lock.
                self._purge_undeliverable_callbacks()
                proactive_cbs = _active_proactive_callbacks(self.pending_agent_callbacks)
                if not proactive_cbs:
                    return False
                # Playback-aware gate: ``_voice_playback_active`` is True
                # between the FRONTEND's voice_play_start and voice_play_end,
                # i.e. while buffered audio is still AUDIBLY playing — which
                # outlasts the realtime API's response.done (generation end).
                # Injecting then makes her interrupt herself, so defer; the
                # voice_play_end signal re-fires this and the manager releases
                # the next cue only once she has truly stopped talking.
                recent_activity_remaining = (
                    getattr(voice_sess, "_user_recent_activity_time", 0.0)
                    + getattr(voice_sess, "_user_recent_activity_window", 8.0)
                    - time.time()
                )
                if (
                    self.state.phase is not ProactivePhase.IDLE
                    or voice_sess.is_active_response()
                    or getattr(voice_sess, "_proactive_inject_awaiting_outcome", False)
                    or self._is_voice_playing()
                    or recent_activity_remaining > 0.0
                ):
                    logger.debug(
                        "[%s] trigger_agent_callbacks: voice session busy (phase=%s, active_response=%s, playback=%s); deferring proactive (n=%d)",
                        self.lanlan_name,
                        self.state.phase.value,
                        voice_sess.is_active_response(),
                        self._voice_playback_active,
                        len(proactive_cbs),
                    )
                    if recent_activity_remaining > 0.0:
                        # Recent PCM can arrive without ever producing
                        # response.done / voice_play_end (noise, partial ASR,
                        # cancelled turn). The callback has already left the
                        # pacing manager, so arm its own wake-up at the exact
                        # activity-window boundary instead of waiting forever.
                        self._schedule_proactive_retry(
                            recent_activity_remaining
                        )
                    return False

                # ⚠ Preserve full locale codes: _build_callback_instruction has zh-TW templates;
                # short codes discard script irrecoverably before normalization (issue #2500).
                _lang = normalize_language_code(self.user_language, format='full')
                voice_snapshot = [
                    cb for cb in proactive_cbs
                    if not cb.get(DELIVERY_RETRACTED_KEY)
                ]
                if not voice_snapshot:
                    self.proactive_manager.release_inflight_noop()
                    return False
                # NOTE: the callback instruction is built AFTER the media-stream
                # gate + retraction re-filter below (right before inject), so it
                # reflects the final delivered set. Don't build it here — that
                # copy would be stale the moment a cb retracts during streaming.
                # Snapshot the paired extras entries NOW (before prune) so the
                # rejection handler can restore BOTH queues if the server
                # rejects asynchronously.
                delivered_ids = {
                    cb.get("_callback_delivery_id")
                    for cb in voice_snapshot
                    if cb.get("_callback_delivery_id")
                }
                voice_extra_snapshot = [
                    extra for extra in self.pending_extra_replies
                    if extra.get("_callback_delivery_id") in delivered_ids
                ]
                voice_commit_snapshot: tuple[dict, ...] = ()

                # Server-side rejection of ``response.create`` (e.g.
                # ``response_already_active`` from a VAD race winning between
                # our gate check and our send) is delivered asynchronously as
                # an ``error`` event, not via this call's return value or an
                # exception — and ``handle_messages`` can dispatch it WHILE we
                # are still awaiting ``inject_text_and_request_response`` (i.e.
                # BEFORE the optimistic prune below runs). The handler must
                # survive both orderings:
                #   (a) reject fires DURING the await (cb still in the queue):
                #       set ``_rejected`` so the post-await code SKIPS the prune
                #       — otherwise the success prune would delete a cb the
                #       server refused. Do NOT re-add here (it's still present).
                #   (b) reject fires AFTER the trigger returned + pruned (cb
                #       gone): re-add to BOTH queues by id (dedup-guarded) and,
                #       if idle, re-fire trigger so it doesn't wait for the next
                #       unrelated response.done.
                # The dedup-by-presence check distinguishes the two: present →
                # case (a) (skip re-add, rely on skip-prune); absent → case (b).
                lanlan_name_snapshot = self.lanlan_name
                _reject_state = {
                    "rejected": False,
                    "acknowledged": False,
                    # Was this rejection already handled by retiring the session? It may arrive **before** inject
                    # returns (synchronous retirement branch), or afterward before ack grace expires,
                    # when execution passed that branch and only callbacks can compensate. Share this
                    # flag to prevent duplicate retirement.
                    "retired": False,
                    # Whether _stream_cb_media returned. Media-retirement criteria need count>1, but counts
                    # become final only after media processing completes. Late media rejection after return
                    # can safely be evaluated in callbacks.
                    "media_done": False,
                }

                def _on_voice_inject_rejected(
                    error_msg: str,
                    *,
                    media: bool = False,
                    _snapshot=voice_snapshot,
                    _extra_snapshot=voice_extra_snapshot,
                    _lanlan=lanlan_name_snapshot,
                    _state=_reject_state,
                ) -> bool:
                    if _state["rejected"] or _state["acknowledged"]:
                        return False
                    self._clear_voice_delivery_committed(voice_commit_snapshot)
                    # A newer cue with the same coalesce key can supersede a
                    # callback after this local delivery snapshot was checked
                    # out. Do not restore that obsolete cue (or retry its
                    # already-rejected media) into provider context.
                    self._retract_stale_coalesced(_snapshot)
                    retry_snapshot = self.filter_deliverable_callbacks(
                        _snapshot
                    )
                    _state["rejected"] = True
                    # Late rejection: inject returned and passed synchronous retirement.
                    # Native images remain committed in this live session while callbacks are restored for retry;
                    # without retirement they duplicate or accompany unrelated future turns.
                    # Do not retire here for rejected **images**: callbacks run during stream_image,
                    # before native_media_prefix_count finishes accounting for later images.
                    # Evaluating >1 early misses cases; handle media after _stream_cb_media returns,
                    # when counts are final.
                    #
                    # Retire here only for callback-item /response.create rejection: paired text never
                    # committed, orphaning any submitted images. Rejection can arrive **after**
                    # inject returns and execution passes the branch below.
                    if media:
                        # Rejected media creates orphan prefixes only if other images already committed.
                        # Counts remain incomplete until media processing ends, so only **late** rejection
                        # after _stream_cb_media returns can be evaluated here; earlier ones use
                        # the post-return branch below.
                        orphaned = (
                            _state["media_done"]
                            and native_media_prefix_count > 1
                        )
                    else:
                        # Rejected text leaves all committed images orphaned.
                        orphaned = native_media_prefix_committed
                    if orphaned and not _state["retired"]:
                        _state["retired"] = True
                        _mark_media_session_unsafe()
                        self._fire_task(_retire_unsafe_media_session())
                    if not retry_snapshot:
                        return False
                    # Schedule one retry whenever content remains: rejected requests need not emit response.done,
                    # particularly after retirement. Media rejection is **delegated** here
                    # via _on_voice_media_rejected, so centralize retries here,
                    # rather than scheduling in both places for one rejection.
                    self._schedule_proactive_retry(
                        self.proactive_manager.min_gap_s
                    )
                    logger.warning(
                        "[%s] voice proactive inject rejected by server: %s; re-enqueuing %d cb(s) for retry",
                        _lanlan, error_msg, len(retry_snapshot),
                    )
                    # Restore BOTH queues in lockstep — only entries whose
                    # delivery_id is not already present. Present means the
                    # optimistic prune hasn't run yet (case a): leave them and
                    # let the post-await ``_rejected`` check skip the prune.
                    existing_cb_ids = {
                        cb.get("_callback_delivery_id")
                        for cb in self.pending_agent_callbacks
                        if cb.get("_callback_delivery_id")
                    }
                    # Object-identity fallback, symmetric with the success-path
                    # prune: an unstamped cb (no _callback_delivery_id, e.g. a
                    # future caller bypassing enqueue_agent_callback) would
                    # otherwise fail the id-based dedup and get re-appended even
                    # when it's still in the queue (case a) — then skip-prune
                    # keeps both copies → double-delivery on retry. Dedup such
                    # entries by Python id().
                    existing_cb_obj_ids = {id(cb) for cb in self.pending_agent_callbacks}
                    existing_extra_ids = {
                        extra.get("_callback_delivery_id")
                        for extra in self.pending_extra_replies
                        if extra.get("_callback_delivery_id")
                    }
                    retry_ids = {
                        cb.get("_callback_delivery_id")
                        for cb in retry_snapshot
                        if cb.get("_callback_delivery_id")
                    }
                    for cb in retry_snapshot:
                        cb_id = cb.get("_callback_delivery_id")
                        if (cb_id and cb_id in existing_cb_ids) or (
                            not cb_id and id(cb) in existing_cb_obj_ids
                        ):
                            continue
                        self.pending_agent_callbacks.append(cb)
                        if cb_id:
                            existing_cb_ids.add(cb_id)
                        else:
                            existing_cb_obj_ids.add(id(cb))
                    for extra in _extra_snapshot:
                        extra_id = extra.get("_callback_delivery_id")
                        if extra_id not in retry_ids:
                            continue
                        if extra_id and extra_id in existing_extra_ids:
                            continue
                        self.pending_extra_replies.append(extra)
                    # Do NOT immediately re-fire trigger here. The dominant
                    # rejection is ``response_already_active``, which by
                    # definition means an active response exists — but the
                    # client may not have processed its ``response.created``
                    # yet, so ``is_active_response()`` reads a STALE False. A
                    # re-fire on that stale state would re-inject → re-reject →
                    # tight loop until state flips (Codex P1). Instead rely on
                    # the retry guaranteed by that active response's
                    # ``response.done`` → ``handle_response_complete`` →
                    # ``_finalize_turn_after_emit`` (which re-calls this when
                    # ``pending_agent_callbacks`` is non-empty). The cb is kept
                    # queued above, so the retry is not lost — just deferred to
                    # the loop-free turn-end hook.
                    return True

                def _on_voice_media_rejected(error_msg: str) -> None:
                    # Delegate retirement and delayed retries to _on_voice_inject_rejected.
                    # Previously scheduled an extra retry here because media rejection might never get usable
                    # response.done; inner unconditional retry now covers that,
                    # and dual scheduling retries one rejection twice.
                    _on_voice_inject_rejected(error_msg, media=True)

                # Stream any images carried by these cues into the (guaranteed)
                # voice session right before inject, so the proactive response
                # sees the matching visual context (Codex P2).
                # Once media delivery begins, coalescing may queue a newer
                # same-key cue for the next turn but must not retract this
                # snapshot: native media can already be persisted in provider
                # context before stream_image returns.  Keep media + callback
                # text committed as one delivery window.
                self._retract_stale_coalesced(voice_snapshot)
                voice_snapshot[:] = self.filter_deliverable_callbacks(
                    voice_snapshot
                )
                if not voice_snapshot:
                    self.proactive_manager.release_inflight_noop()
                    return False
                # Callback delivery bypasses prompt_ephemeral(), so it owns the
                # same external-TTS turn boundary. Rotate before persisting any
                # callback media, then re-check activity: a server-VAD turn can
                # start while the rotation callback is suspended, and that
                # user turn must keep priority over this proactive callback.
                def _voice_activity_since(started_at: float) -> bool:
                    independent_asr_active = getattr(
                        self,
                        "_independent_asr_user_turn_active",
                        None,
                    )
                    return bool(
                        voice_sess.is_active_response()
                        or getattr(voice_sess, "_client_vad_active", False)
                        or (
                            callable(independent_asr_active)
                            and independent_asr_active()
                        )
                        or getattr(
                            voice_sess,
                            "_user_recent_activity_time",
                            0.0,
                        )
                        > started_at
                        or getattr(
                            voice_sess,
                            "_ai_recent_activity_time",
                            0.0,
                        )
                        > started_at
                    )

                rotation_started_at = time.time()
                if voice_sess.on_sid_rotate is not None:
                    try:
                        await voice_sess.on_sid_rotate()
                        # This rotation starts her turn; it does not continue
                        # a tool call of the turn before it.
                        if isinstance(getattr(self, "_tool_continued_from", None), dict):
                            self._tool_continued_from.pop(str(self.current_speech_id or ""), None)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning(
                            "[%s] trigger_agent_callbacks: SID rotation failed before callback media: %s",
                            self.lanlan_name,
                            exc,
                        )
                        # No response.create fired, so no response lifecycle
                        # hook can re-drive this retained callback.
                        self._schedule_proactive_retry(
                            self.proactive_manager.min_gap_s
                        )
                        return False
                if _voice_activity_since(rotation_started_at):
                    logger.info(
                        "[%s] trigger_agent_callbacks: activity started during SID rotation; deferring callback delivery",
                        self.lanlan_name,
                    )
                    self._schedule_proactive_retry(
                        self.proactive_manager.min_gap_s
                    )
                    return False
                # Rotation awaited outside the media-commit boundary. A newer
                # same-key callback may have retracted this snapshot while the
                # await yielded, so re-filter once more before making any media
                # irreversible.
                self._retract_stale_coalesced(voice_snapshot)
                voice_snapshot[:] = self.filter_deliverable_callbacks(
                    voice_snapshot
                )
                if not voice_snapshot:
                    self.proactive_manager.release_inflight_noop()
                    return False
                # Same one-turn image budget as the text path. Trim BEFORE the
                # commit mark so deferred cbs are never marked committed; they
                # are still in pending_agent_callbacks (voice prunes only after
                # a successful inject), so dropping them here re-queues them by
                # construction — no explicit put-back.
                _voice_taken, _voice_overflow = split_callbacks_by_image_budget(
                    voice_snapshot
                )
                if _voice_overflow:
                    voice_snapshot[:] = _voice_taken
                    logger.info(
                        "[%s] proactive image budget (voice): streaming %d cb(s), deferring %d to the next turn",
                        self.lanlan_name,
                        len(_voice_taken),
                        len(_voice_overflow),
                    )
                self._mark_voice_delivery_committed(voice_snapshot)
                voice_commit_snapshot = tuple(voice_snapshot)
                voice_media_events: list[tuple[dict, dict]] = []
                media_session_unsafe = False
                native_media_prefix_committed = False
                native_media_prefix_count = 0

                def _mark_media_session_unsafe() -> None:
                    nonlocal media_session_unsafe
                    media_session_unsafe = True

                def _mark_native_media_prefix_committed() -> None:
                    nonlocal native_media_prefix_committed
                    nonlocal native_media_prefix_count
                    native_media_prefix_committed = True
                    native_media_prefix_count += 1

                async def _retire_unsafe_media_session() -> None:
                    # A native callback image is already persistent provider
                    # context, but its paired callback text will not be sent.
                    # Fence the client before the shared admission lock is
                    # released, then tear down the exact manager-owned session
                    # so the next user/ASR turn cannot consume the unlabelled
                    # prefix.
                    voice_sess._fatal_error_occurred = True
                    try:
                        await voice_sess.close()
                    except Exception as exc:
                        logger.warning(
                            "[%s] failed to close realtime session after "
                            "partial proactive media delivery: %s",
                            self.lanlan_name,
                            exc,
                        )
                    if self.session is voice_sess:
                        # Full manager cleanup can wait on ASR registry work
                        # whose turn is queued behind this same admission lock.
                        # Start it now, but do not await it until the callback
                        # transaction releases the lock.
                        self._fire_task(
                            self.end_session(
                                by_server=True,
                                expected_session=voice_sess,
                            )
                        )

                media_started_at = time.time()
                try:
                    media_ok = await self._stream_cb_media(
                        voice_snapshot,
                        voice_sess,
                        on_rejected=_on_voice_media_rejected,
                        events_before_text=voice_media_events,
                        on_session_unsafe=_mark_media_session_unsafe,
                        on_native_prefix_committed=(
                            _mark_native_media_prefix_committed
                        ),
                    )
                except BaseException:
                    self._clear_voice_delivery_committed(voice_commit_snapshot)
                    raise
                _reject_state["media_done"] = True
                if not media_ok:
                    self._clear_voice_delivery_committed(voice_commit_snapshot)
                    if media_session_unsafe:
                        await _retire_unsafe_media_session()
                    # A media stream failed — DEFER the whole inject so this cb
                    # retries WITH its image rather than being delivered
                    # text-only and pruned (which would lose the retained
                    # media). cbs are still in pending_agent_callbacks (not yet
                    # pruned). The manager already emptied its queue and its
                    # inflight timeout only pumps manager-queued items, and no
                    # response.create fired (so no response.done / voice_play_end
                    # to re-drive trigger) — so re-arm a delayed retry here,
                    # otherwise a transient media/WS failure leaves the cue
                    # waiting for an unrelated user turn (Codex P2).
                    logger.info(
                        "[%s] trigger_agent_callbacks: proactive media stream failed; deferring voice inject (%d cb kept, retry armed)",
                        self.lanlan_name, len(voice_snapshot),
                    )
                    self._schedule_proactive_retry(self.proactive_manager.min_gap_s)
                    return False
                # Vision analysis can yield long enough for a hot swap to
                # retire the captured realtime session.  Activity checks on
                # the old session are insufficient: never inject callback
                # text into a session that is no longer manager-owned.
                if self.session is not voice_sess:
                    self._clear_voice_delivery_committed(voice_commit_snapshot)
                    for _owner_cb, event in voice_media_events:
                        voice_sess._inject_rejection_handlers.pop(
                            event.get("event_id"),
                            None,
                        )
                    logger.info(
                        "[%s] trigger_agent_callbacks: voice session changed "
                        "during callback media analysis; deferring callback",
                        self.lanlan_name,
                    )
                    self._schedule_proactive_retry(
                        self.proactive_manager.min_gap_s
                    )
                    return False
                # External descriptions are still local at this point; unlike
                # native images, nothing has been persisted to the provider.
                # If a user turn won the slow vision-model await, discard the
                # unsent description events and let that user turn keep
                # priority. The callback remains queued for a later retry.
                if _voice_activity_since(media_started_at):
                    self._clear_voice_delivery_committed(voice_commit_snapshot)
                    if voice_media_events:
                        for _owner_cb, event in voice_media_events:
                            voice_sess._inject_rejection_handlers.pop(
                                event.get("event_id"),
                                None,
                            )
                    if native_media_prefix_committed:
                        _mark_media_session_unsafe()
                        await _retire_unsafe_media_session()
                    logger.info(
                        "[%s] trigger_agent_callbacks: activity started during "
                        "callback media delivery; deferring callback delivery",
                        self.lanlan_name,
                    )
                    # The winning ASR turn may end without a final transcript
                    # or response lifecycle event. Re-arm independently so the
                    # retained callback cannot wait forever for response.done.
                    self._schedule_proactive_retry(
                        self.proactive_manager.min_gap_s
                    )
                    return False
                if _reject_state["rejected"]:
                    self._clear_voice_delivery_committed(voice_commit_snapshot)
                    if (
                        native_media_prefix_count > 1
                        and not _reject_state["retired"]
                    ):
                        # Orphan prefixes require another image committed besides the rejected one.
                        # Explicit rejection proves that image did not commit; do not retire for count==1.
                        _reject_state["retired"] = True
                        _mark_media_session_unsafe()
                        await _retire_unsafe_media_session()
                    logger.info(
                        "[%s] trigger_agent_callbacks: proactive media rejected before text inject; keeping %d cb(s) queued for retry (native prefix count=%d, retired=%s)",
                        self.lanlan_name,
                        len(voice_snapshot),
                        native_media_prefix_count,
                        _reject_state["retired"],
                    )
                    return False
                # Re-filter explicit retractions. Same-key callbacks submitted
                # after the commit boundary remain queued for the next turn;
                # they do not invalidate media already persisted for this one.
                try:
                    self._retract_stale_coalesced(voice_snapshot)
                    voice_snapshot[:] = self.filter_deliverable_callbacks(
                        voice_snapshot
                    )
                    if not voice_snapshot:
                        self._clear_voice_delivery_committed(
                            voice_commit_snapshot
                        )
                        if native_media_prefix_committed:
                            # Native images committed irreversibly, but these callbacks were withdrawn;
                            # paired text will never send, and callbacks already left
                            # queues with no retry cleanup. Unexplained images remain for unrelated
                            # user turns. Same criterion as other media-committed/text-missing
                            # paths: retire sessions.
                            _mark_media_session_unsafe()
                            await _retire_unsafe_media_session()
                        logger.info(
                            "[%s] trigger_agent_callbacks: voice proactive callbacks retracted before inject (native prefix committed=%s)",
                            self.lanlan_name,
                            native_media_prefix_committed,
                        )
                        self.proactive_manager.release_inflight_noop()
                        return False
                    instruction = _build_callback_instruction(
                        voice_snapshot,
                        lang=_lang,
                        lanlan_name=self.lanlan_name,
                        master_name=self.master_name,
                        passive=False,
                        spoken=True,
                    )
                    delivered_ids = {
                        cb.get("_callback_delivery_id")
                        for cb in voice_snapshot
                        if cb.get("_callback_delivery_id")
                    }
                    voice_extra_snapshot[:] = [
                        extra for extra in voice_extra_snapshot
                        if extra.get("_callback_delivery_id") in delivered_ids
                    ]
                    delivered_obj_ids = {id(cb) for cb in voice_snapshot}
                    selected_media_events = []
                    for owner_cb, event in voice_media_events:
                        if (
                            id(owner_cb) in delivered_obj_ids
                            and not owner_cb.get(DELIVERY_RETRACTED_KEY)
                        ):
                            selected_media_events.append(event)
                            continue
                        # This description was analyzed locally but will not be
                        # sent after its callback was superseded/retracted.
                        voice_sess._inject_rejection_handlers.pop(
                            event.get("event_id"),
                            None,
                        )
                    events_before_text = tuple(selected_media_events)
                except BaseException:
                    self._clear_voice_delivery_committed(
                        voice_commit_snapshot
                    )
                    raise
                inject_gen = self._get_task_outcome_generation()
                reply_seq_before = int(getattr(self, "_voice_reply_turn_seq", 0) or 0)
                user_input_seq_before = int(getattr(self, "_voice_user_input_seq", 0) or 0)
                try:
                    inject_kwargs = {
                        "on_rejected": _on_voice_inject_rejected,
                    }
                    if events_before_text:
                        inject_kwargs["events_before_text"] = events_before_text
                    await voice_sess.inject_text_and_request_response(
                        instruction,
                        **inject_kwargs,
                    )
                except NotImplementedError:
                    # Defensive fallback. As of now every realtime provider
                    # (OpenAI / GLM / Step / free / GPT / Qwen / Grok via
                    # conversation.item.create, Gemini via send_client_content)
                    # supports manual inject, so this branch is unreachable in
                    # practice — kept so a hypothetical future provider that
                    # raises NotImplementedError degrades to hot-swap instead of
                    # losing the cb. Drop the proactive cbs so they don't loop
                    # forever, but keep ``pending_extra_replies`` populated for
                    # the next user-turn prime_context() drain.
                    voice_ids = {id(cb) for cb in voice_snapshot}
                    self.pending_agent_callbacks = [
                        cb for cb in self.pending_agent_callbacks
                        if id(cb) not in voice_ids
                    ]
                    await self._acommit_callbacks_task_outcomes(
                        voice_snapshot,
                        mode="standalone",
                        expected_generation=inject_gen,
                    )
                    logger.info(
                        "[%s] trigger_agent_callbacks: voice provider does not support manual inject; falling back to hot-swap (n=%d)",
                        self.lanlan_name, len(voice_snapshot),
                    )
                    return False
                except Exception as exc:
                    # WS error / fatal / response_already_active race — keep cbs
                    # in the queue so the next phase-idle hook retries them.
                    if native_media_prefix_committed:
                        # Images irreversibly committed while paired callback text did not send:
                        # unexplained images remain for unrelated future turns,
                        # while retries resend them too. Match media_ok=False /activity-overtake
                        # paths above: committed media without paired text
                        # is an incomplete transaction; retire the session.
                        _mark_media_session_unsafe()
                        await _retire_unsafe_media_session()
                    logger.warning(
                        "[%s] trigger_agent_callbacks: voice proactive inject failed: %s; keeping cbs for retry (native prefix committed=%s)",
                        self.lanlan_name, exc, native_media_prefix_committed,
                    )
                    # Failed injection creates no response/response.done to drive the queue,
                    # especially after retirement. Like media failure above, schedule a delayed
                    # retry instead of waiting for an unrelated user turn.
                    self._schedule_proactive_retry(self.proactive_manager.min_gap_s)
                    return False
                finally:
                    self._clear_voice_delivery_committed(voice_commit_snapshot)

                # If the server rejected asynchronously DURING the await above
                # (case a — ``_on_voice_inject_rejected`` already fired while
                # the cbs were still in the queue), the cbs were intentionally
                # left in place. Pruning now would delete a cb the server
                # refused → silent loss. Skip the prune; the cbs stay queued and
                # are retried via _finalize_turn_after_emit (or the re-fire the
                # handler scheduled). The active response that caused the
                # rejection will fire response.done and trigger the retry.
                if _reject_state["rejected"]:
                    # _on_voice_inject_rejected handles both retirement and retry for every rejection,
                    # before or after inject returns. Only record and return here,
                    # avoiding duplicate retries and potentially retirement.
                    logger.info(
                        "[%s] trigger_agent_callbacks: voice proactive inject rejected; keeping %d cb(s) queued for retry (native prefix committed=%s, retired=%s)",
                        self.lanlan_name,
                        len(voice_snapshot),
                        native_media_prefix_committed,
                        _reject_state["retired"],
                    )
                    return False

                if self._get_task_outcome_generation() != inject_gen:
                    # Conversation cleared/reset while inject_text_and_request_response
                    # was suspended: never schedule a delayed attach to the stale
                    # pre-reset ``voice_turn_id``; leave reset-preserved callbacks
                    # queued so the brand-new session delivers them cleanly.
                    logger.info(
                        "[%s] trigger_agent_callbacks: conversation reset during voice inject "
                        "(gen %s -> %s); skipping stale attach for %d cb(s)",
                        self.lanlan_name,
                        inject_gen,
                        self._get_task_outcome_generation(),
                        len(voice_snapshot),
                    )
                    return False

                # Inject succeeded. Drop the cbs we delivered from BOTH queues:
                # ``pending_agent_callbacks`` (text-mode drain + proactive
                # trigger) AND the matching ``pending_extra_replies`` entries
                # (voice hot-swap prime channel). Leaving the extras intact would
                # have two concrete bad consequences:
                #   1. ``_finalize_turn_after_emit`` gates immediate session
                #      preparation on ``bool(pending_extra_replies)`` — stale
                #      entries trigger needless background hot-swap prep.
                #   2. The eventual hot-swap re-primes the new session with cbs
                #      the AI already spoke about, producing duplicate
                #      announcements.
                # Match by the stable ``_callback_delivery_id`` stamped on both
                # entries by ``enqueue_agent_callback``. Length-based alignment
                # would be unsafe — passive callbacks never get a mirror, so the
                # two queues are not positionally aligned.
                # Object-identity fallback for pending_agent_callbacks: defense
                # in depth against any future code path that appends a cb
                # without going through ``enqueue_agent_callback`` (the only
                # stamper of ``_callback_delivery_id``). extras dicts are fresh
                # objects so there is no id() link — extras rely on the
                # delivery_id contract.
                voice_obj_ids = {id(cb) for cb in voice_snapshot}
                self.pending_agent_callbacks = [
                    cb for cb in self.pending_agent_callbacks
                    if cb.get("_callback_delivery_id") not in delivered_ids
                    and id(cb) not in voice_obj_ids
                ]
                self.pending_extra_replies = [
                    extra for extra in self.pending_extra_replies
                    if extra.get("_callback_delivery_id") not in delivered_ids
                ]
                logger.info(
                    "[%s] trigger_agent_callbacks: voice proactive inject sent (n=%d)",
                    self.lanlan_name, len(voice_snapshot),
                )
                _voice_outcome_gen = inject_gen
                for cb in voice_snapshot:
                    self._track_task_outcome_callback(cb)
                # A builtin follow-up in this inject may use the toolkit (main_logic.toolkit.turn_check).
                from main_logic.toolkit.turn_check import REALTIME_INJECT, bind_grant

                bind_grant(self, voice_snapshot, REALTIME_INJECT, instruction=instruction)

                def _resolve_voice_ack_after_rejection_window(
                    _snapshot=tuple(voice_snapshot),
                    _state=_reject_state,
                    _gen=_voice_outcome_gen,
                    _reply_seq_before=reply_seq_before,
                    _user_input_seq_before=user_input_seq_before,
                ) -> None:
                    if _state["rejected"]:
                        return
                    if self._get_task_outcome_generation() != _gen:
                        return
                    _state["acknowledged"] = True
                    committed_batch = []
                    for cb in _snapshot:
                        if cb.get(DELIVERY_RETRACTED_KEY):
                            continue
                        resolve_callback_delivery_ack(cb, True)
                        committed_batch.append(cb)
                    if not committed_batch:
                        return
                    cur_user_seq = int(getattr(self, "_voice_user_input_seq", 0) or 0)
                    cur_reply_seq = int(getattr(self, "_voice_reply_turn_seq", 0) or 0)
                    last_reply_tid = str(
                        getattr(self, "_last_voice_reply_turn_id", None) or ""
                    ).strip()
                    if cur_user_seq > _user_input_seq_before:
                        ProactiveMixin._schedule_callback_task_outcome_commit(
                            self,
                            committed_batch,
                            mode="standalone",
                            expected_generation=_gen,
                        )
                    elif cur_reply_seq > _reply_seq_before and last_reply_tid:
                        ProactiveMixin._schedule_callback_task_outcome_commit(
                            self,
                            committed_batch,
                            mode="attach",
                            turn_id=last_reply_tid,
                            expected_generation=_gen,
                        )
                    else:
                        ProactiveMixin._defer_voice_outcome_attach(
                            self,
                            committed_batch,
                            generation=_gen,
                        )

                try:
                    loop = asyncio.get_running_loop()
                    loop.call_later(
                        _VOICE_PROACTIVE_ACK_GRACE_S,
                        _resolve_voice_ack_after_rejection_window,
                    )
                except RuntimeError:
                    _resolve_voice_ack_after_rejection_window()
                return True

        callbacks_snapshot = list(proactive_cbs)

        # Atomic check-and-claim: SM rejects while other proactive work (router/greeting)
        # or AI user responses run; callbacks remain pending for later retry.
        claim_session = self.session if isinstance(self.session, OmniOfflineClient) else None
        if not await self.state.try_start_proactive(session=claim_session):
            logger.debug(
                "[%s] trigger_agent_callbacks: SM denied claim (phase=%s), re-queuing",
                self.lanlan_name, self.state.phase.value,
            )
            return False

        callbacks_snapshot = self.filter_deliverable_callbacks(
            callbacks_snapshot
        )
        if not callbacks_snapshot:
            await self.state.fire(SessionEvent.PROACTIVE_DONE)
            self.proactive_manager.release_inflight_noop()
            return False

        # Drop only the snapshot cbs from the queue once we have the SM
        # claim — keep both pre-existing passive cbs and any callbacks
        # that another task enqueued during the ``await try_start_proactive``
        # window (``enqueue_agent_callback`` is sync + lock-free, so this race
        # window is real). Filtering by ``delivery_mode == "passive"`` would
        # wipe such fresh proactive cbs since ``callbacks_snapshot`` only
        # restores pre-claim entries on exception. preempt / not-delivered /
        # Exception paths restore callbacks_snapshot via extend,
        # preventing message loss on failed delivery.
        snapshot_ids = {id(cb) for cb in callbacks_snapshot}
        self.pending_agent_callbacks = [
            cb for cb in self.pending_agent_callbacks
            if id(cb) not in snapshot_ids
        ]

        delivered = False
        # Image-budget overflow parked by _deliver_agent_callbacks_text. It is
        # re-queued in the finally below rather than at the split, so it lands
        # AFTER the exception path restores callbacks_snapshot and the queue
        # keeps the order the cues arrived in.
        self._proactive_image_overflow = []
        try:
            if isinstance(self.session, OmniOfflineClient):
                delivered = await self._deliver_agent_callbacks_text(callbacks_snapshot)
            else:
                ws = self.websocket
                if ws and hasattr(ws, 'client_state') and ws.client_state == ws.client_state.CONNECTED:
                    try:
                        await self.start_session(ws, new=False, input_mode='text')
                    except Exception as e:
                        logger.warning("[%s] trigger_agent_callbacks: auto start_session failed: %s", self.lanlan_name, e)
                if isinstance(self.session, OmniOfflineClient):
                    delivered = await self._deliver_agent_callbacks_text(callbacks_snapshot)
                    logger.debug("[%s] trigger_agent_callbacks: auto text session delivered", self.lanlan_name)
                else:
                    logger.debug("[%s] trigger_agent_callbacks: no websocket/session, re-queueing for later", self.lanlan_name)
                    self.pending_agent_callbacks.extend(callbacks_snapshot)
                    callbacks_snapshot[:] = []
        except (asyncio.CancelledError, Exception) as e:
            logger.warning("[%s] trigger_agent_callbacks error: %s", self.lanlan_name, e)
            # Filter into a local before extending: filter_deliverable_callbacks
            # rebinds self.pending_agent_callbacks, and Python binds ``.extend``
            # to the list that is current BEFORE the argument is evaluated — so
            # extending inline would append the survivors to an orphaned list.
            _requeue = self.filter_deliverable_callbacks(callbacks_snapshot)
            self.pending_agent_callbacks.extend(_requeue)
            if isinstance(e, asyncio.CancelledError) and not self._consume_start_retirement_cancellation(e):
                raise
        finally:
            # Runs after the except-path restore above, so the deferred tail
            # lands behind the prefix it was split from either way.
            _overflow = getattr(self, "_proactive_image_overflow", None)
            if _overflow:
                self.pending_agent_callbacks.extend(_overflow)
            self._proactive_image_overflow = []
            await self.state.fire(SessionEvent.PROACTIVE_DONE)
            if _overflow:
                # Nothing else re-drives a deferred tail on the TEXT path: the
                # manager's queue is already empty and, unlike voice, no
                # response.done / voice_play_end arrives to re-fire trigger. So
                # the ninth cue of a nine-image batch would sit until some
                # unrelated event happened along. Armed AFTER PROACTIVE_DONE so
                # the retry is not denied by our own still-held claim (Codex P2).
                self._schedule_proactive_retry(self.proactive_manager.min_gap_s)
        if delivered:
            for cb in callbacks_snapshot:
                resolve_callback_delivery_ack(cb, True)
        return delivered

    async def _deliver_agent_callbacks_text(self, callbacks_snapshot: list) -> bool:
        """Execute prompt_ephemeral on an OmniOfflineClient session inside the
        proactive write lock. Caller holds the SM proactive claim (PHASE1).

        Returns True iff genuinely delivered. Returns False when the user preempts
        between the claim and the lock (``mark_user_input_preempt`` flipped
        ``_preempted`` inside ``self.lock`` and ``current_speech_id`` has already
        rotated to the new user sid) — in that case we must not overwrite.
        """
        async with self._proactive_write_lock:
            async with self.lock:
                # Delivery-point topic re-gate (cheap early-out before the
                # sid claim). A topic hook can pass the release gate, get copied
                # into callbacks_snapshot + removed from pending_agent_callbacks,
                # then this trigger parks on try_start_proactive /
                # _proactive_write_lock while the user starts a new turn, opens a
                # voice session, or otherwise closes the callback-specific gate.
                # That in-flight snapshot is in neither queue, so queue sweeps
                # cannot reach it and the release gate's check has gone stale.
                # Drop topic hooks with ack False so TopicHookPool retries later;
                # the retracted filter below removes them + their extras.
                # Check again before the teaser and after the websocket write.
                if self._retract_unavailable_topic_hook_snapshots(callbacks_snapshot):
                    logger.info("[%s] trigger_agent_callbacks: topic hook dropped before claim — delivery gate closed mid-delivery", self.lanlan_name)
                # Pull-model staleness (1/2, cheap early-out): the snapshot was
                # checked OUT of pending_agent_callbacks before the claim awaits,
                # so a newer same-coalesce_key cue enqueued meanwhile could not
                # retract it via the push-side queue scan.
                self._retract_stale_coalesced(callbacks_snapshot)
                active_callbacks = self.filter_deliverable_callbacks(
                    callbacks_snapshot
                )
                if not active_callbacks:
                    logger.info("[%s] trigger_agent_callbacks: text proactive callbacks retracted before prompt", self.lanlan_name)
                    # Nothing will emit text_start/text_end to free the manager's
                    # inflight slot, so release it now (mirrors
                    # _deliver_proactive_batch's no-op release) — else the next
                    # cue stalls until the inflight timeout.
                    self.proactive_manager.release_inflight_noop()
                    return False
                callbacks_snapshot[:] = active_callbacks
                # Sticky preempt recheck, like prepare_proactive_delivery, under self.lock.
                # USER_INPUT atomically sets the flag and user sid within this lock;
                # preempt=True means users already took this turn,
                # requiring abandonment instead of overwriting their sid
                # with proactive sid and corrupting TTS/chunk routing.
                if self.state.is_proactive_preempted():
                    logger.info("[%s] trigger_agent_callbacks: preempted before sid claim, skipping", self.lanlan_name)
                    self.pending_agent_callbacks.extend(active_callbacks)
                    return False
                # A turn she starts herself: the toolkit refuses calls from it.
                proactive_sid = rotate_manager_speech_id(
                    self, str(uuid4()), assistant_initiated=True
                )
            # SM fires CLAIM, exposing proactive_sid to diagnostics/subscribers,
            # then PHASE2 immediately because prompt_ephemeral has no separable phase1/phase2 boundary.
            await self.state.fire(SessionEvent.PROACTIVE_CLAIM, sid=proactive_sid)
            await self.state.fire(SessionEvent.PROACTIVE_PHASE2)
            logger.debug("[%s] trigger_agent_callbacks: text session ready, calling prompt_ephemeral", self.lanlan_name)
            # Refresh length limits, potentially changed during conversation.
            if hasattr(self.session, 'update_max_response_length'):
                self.session.update_max_response_length(self._get_text_guard_max_length())
            # NOTE: queue mutation moved to caller (trigger_agent_callbacks
            # extracts the proactive subset before claim). Do NOT clear
            # pending_agent_callbacks here — passive cbs would also get wiped.
            # Per-task contextvar lets handle_text_data recognize this prompt_ephemeral
            # callback chain's chunks and drop them after user sid takeover.
            # Collect proactive images carried ON the callbacks and pass them
            # EXPLICITLY to prompt_ephemeral — separate from the user's
            # _pending_images staging queue (which holds the user's next
            # screen/camera frame). Sharing that queue would steal the user's
            # pending image into this proactive turn and rob the user's next
            # message of its visual context (Codex P2). Media stays on the cb
            # until the cb is delivered & pruned, so a failed retry re-collects
            # and re-passes it (preserve-until-success). NOTE: we do NOT call
            # _stream_cb_media for text mode (that's the voice path, which uses
            # the realtime session's persistent conversation.item).
            # Check before the teaser. CLAIM/PHASE2 were just awaited above, so
            # the user may have switched to audio or sent a fresh turn since the
            # pre-claim check; re-drop topic hooks here so a stale hook cannot
            # still prompt the old text session.
            if self._retract_unavailable_topic_hook_snapshots(active_callbacks):
                logger.info("[%s] trigger_agent_callbacks: topic hook dropped at prompt — delivery gate closed mid-delivery", self.lanlan_name)
            # Pull-model staleness (2/2, authoritative — immediately before
            # prompt_ephemeral): catches a newer same-coalesce_key cue that
            # landed during the CLAIM/PHASE2 awaits above.
            self._retract_stale_coalesced(active_callbacks)
            active_callbacks = self.filter_deliverable_callbacks(
                active_callbacks
            )
            callbacks_snapshot[:] = active_callbacks
            if not active_callbacks:
                logger.info("[%s] trigger_agent_callbacks: text proactive callbacks retracted before prompt", self.lanlan_name)
                # Free the inflight slot — text_start/text_end below won't run.
                self.proactive_manager.release_inflight_noop()
                return False
            async with self.lock:
                preempted_before_prompt = (
                    self.state.is_proactive_preempted()
                    or self.current_speech_id != proactive_sid
                )
            if preempted_before_prompt:
                logger.info("[%s] trigger_agent_callbacks: preempted before prompt, re-queueing", self.lanlan_name)
                self.pending_agent_callbacks.extend(active_callbacks)
                callbacks_snapshot[:] = []
                self.proactive_manager.release_inflight_noop()
                return False
            # An opener is optional. A queued follow-up may need tools to
            # finish the user's request. Keep its prompt and receipt separate,
            # handing the report back to TopicHookPool before showing a teaser.
            reports = [cb for cb in active_callbacks if ProactiveMixin._needs_separate_opener(cb)]
            speech_only = bool(reports) and len(reports) == len(active_callbacks)
            if reports and not speech_only:
                self._retract_topic_hook_snapshots(reports)
                active_callbacks = self.filter_deliverable_callbacks(active_callbacks)
                callbacks_snapshot[:] = active_callbacks
            # Deep-topic teaser: now committed to opening (passed both re-gates
            # and the preempt check), surface the frontend-only "she has a topic
            # she'd like to bring up" bubble just before the opener streams. One
            # bubble per batch even if several topic hooks coalesced. Failure to
            # send is non-fatal — the opener still goes out. If the opener then
            # fails before any committed output (API error / no-output), the
            # teaser is retracted below so it can't dangle as an orphan.
            topic_hint_sent = False
            if any(
                isinstance(cb, dict) and cb.get("channel") == "topic_hook"
                for cb in active_callbacks
            ):
                topic_hint_sent = await self.send_topic_hint(turn_id=proactive_sid)
                # send_topic_hint awaits a WS write — a NEW yield point past the
                # last preempt check. If the user grabbed the turn during that
                # await, abort before prompt_ephemeral (whose output would be
                # SID-dropped yet could still ack as committed and leave the
                # teaser/history as if the opener landed): retract the teaser and
                # requeue, mirroring the preempt handling above.
                async with self.lock:
                    preempted_after_hint = (
                        self.state.is_proactive_preempted()
                        or self.current_speech_id != proactive_sid
                    )
                if preempted_after_hint:
                    logger.info("[%s] trigger_agent_callbacks: preempted during topic hint send, aborting before prompt", self.lanlan_name)
                    if topic_hint_sent:
                        await self.send_cancel_topic_hint(turn_id=proactive_sid)
                    self.pending_agent_callbacks.extend(active_callbacks)
                    callbacks_snapshot[:] = []
                    self.proactive_manager.release_inflight_noop()
                    return False

            # The selected source can change during the teaser write. Use the
            # existing release predicate and claim-aware rejection before the
            # prompt, so a rejected opener also retracts its visible teaser.
            self._retract_unavailable_topic_hook_snapshots(active_callbacks)
            active_callbacks = self.filter_deliverable_callbacks(
                active_callbacks
            )
            # One turn's image budget. Every pending proactive callback drains
            # into this single prompt_ephemeral, so without the split a batch
            # that accumulated while the user was talking can exceed the
            # provider's request limit — and the caller's exception path
            # re-queues the WHOLE snapshot, so an over-limit batch would retry
            # forever and wedge every later cue behind it.
            #
            # Placed ABOVE the topic-hint re-check on purpose: the split can
            # push a topic hook into the overflow, and that check is what
            # retracts a teaser whose hook is no longer part of this turn.
            # Running the split after it would leave the teaser on screen while
            # the opener it promised got deferred (Codex P2).
            active_callbacks, _image_overflow = split_callbacks_by_image_budget(
                active_callbacks
            )
            if _image_overflow:
                # Handed to trigger_agent_callbacks' finally rather than
                # re-queued here. Its exception path restores the delivered
                # prefix, so an eager put-back would order the queue
                # [overflow, prefix] — the reverse of how the cues arrived
                # (CodeRabbit).
                self._proactive_image_overflow = list(_image_overflow)
                logger.info(
                    "[%s] proactive image budget: delivering %d cb(s), deferring %d to the next turn",
                    self.lanlan_name,
                    len(active_callbacks),
                    len(_image_overflow),
                )
            callbacks_snapshot[:] = active_callbacks
            if topic_hint_sent and not any(
                isinstance(cb, dict) and cb.get("channel") == "topic_hook"
                for cb in active_callbacks
            ):
                await self.send_cancel_topic_hint(turn_id=proactive_sid)
                topic_hint_sent = False
                # No topic hook survived the split. The cancellation write
                # still yielded, so recheck expiry for the other callbacks.
                active_callbacks = self.filter_deliverable_callbacks(
                    active_callbacks
                )
                callbacks_snapshot[:] = active_callbacks
                # Re-filtering is not enough: that await is also a preempt
                # window, and a stale callback is a different thing from a
                # stale TURN. Without this the user can take the session
                # during the cancel write and still get an unrelated proactive
                # prompt afterwards. Mirrors the check after send_topic_hint
                # above (CodeRabbit).
                async with self.lock:
                    preempted_after_cancel = (
                        self.state.is_proactive_preempted()
                        or self.current_speech_id != proactive_sid
                    )
                if preempted_after_cancel:
                    logger.info(
                        "[%s] trigger_agent_callbacks: preempted during topic hint cancel, aborting before prompt",
                        self.lanlan_name,
                    )
                    self.pending_agent_callbacks.extend(active_callbacks)
                    callbacks_snapshot[:] = []
                    self.proactive_manager.release_inflight_noop()
                    return False
            if not active_callbacks:
                if topic_hint_sent:
                    await self.send_cancel_topic_hint(turn_id=proactive_sid)
                self.proactive_manager.release_inflight_noop()
                return False
            _proactive_images: list = []
            for _cb in active_callbacks:
                if isinstance(_cb, dict):
                    _proactive_images.extend(_cb.get("media_images") or [])
            # Preserve the full language code until callback rendering.
            _lang = normalize_language_code(self.user_language, format='full')
            instruction = _build_callback_instruction(
                active_callbacks,
                lang=_lang,
                lanlan_name=self.lanlan_name,
                master_name=self.master_name,
                passive=False,
                spoken=ProactiveMixin._is_spoken_callback_delivery(self),
            )
            ack_resolved = False
            # Whether visible text came out. A callback whose tool call ran
            # with nothing said is still delivered (its side effect happened),
            # but nothing fills the topic teaser then.
            text_committed = False
            text_outcome_gen = ProactiveMixin._get_task_outcome_generation(self)

            def _mark_text_committed(_text: str) -> None:
                nonlocal text_committed
                text_committed = True

            def _resolve_text_delivery_ack(delivered: bool) -> None:
                nonlocal ack_resolved
                if ack_resolved:
                    return
                ack_resolved = True
                for cb in active_callbacks:
                    resolve_callback_delivery_ack(cb, delivered)
                if delivered:
                    # Publish the commit before prompt_ephemeral's remaining
                    # awaits: cancellation must not restore this batch.
                    delivered_ids = {
                        cb.get("_callback_delivery_id") for cb in active_callbacks
                        if cb.get("_callback_delivery_id")
                    }
                    self.pending_extra_replies = [
                        extra for extra in self.pending_extra_replies
                        if extra.get("_callback_delivery_id") not in delivered_ids
                    ]
                    callbacks_snapshot[:] = []

            from main_logic.omni_offline_client._lifecycle import (
                _ephemeral_published_text_chunks,
            )

            _callback_published_chunks: list[str] = []
            _has_real_callback = any(
                isinstance(cb, dict) and cb.get("channel") != "topic_hook"
                for cb in active_callbacks
            )
            _sid_token = _proactive_expected_sid.set(proactive_sid)
            _eng_token = _proactive_expected_engagement.set(
                getattr(self, "last_user_engagement_time", None)
            )
            _kind_token = _proactive_turn_end_kind.set(
                "agent_callback" if _has_real_callback else None
            )
            _pub_token = _proactive_published_text_chunks.set(_callback_published_chunks)
            _eph_pub_token = _ephemeral_published_text_chunks.set(_callback_published_chunks)
            _origin_token = conversation_reply_origin.set(ProactiveMixin._callback_reply_origin(active_callbacks))
            # Text-mode playback boundary for the pacing manager: no frontend
            # audio signal arrives for text delivery, so bracket prompt_ephemeral
            # with text_start/text_end. text_end clears the manager's in-flight
            # slot + applies min-gap before the next proactive cue.
            try:
                self.lifecycle_bus.emit("text_start")
            except Exception:
                # A lifecycle signal must never break delivery. The bus
                # already isolates per-handler failures (logger.exception);
                # this guard only covers an emit() that itself somehow raises.
                logger.debug("[%s] lifecycle_bus emit(text_start) failed", self.lanlan_name)
            # A builtin follow-up in the batch actually handed to the model
            # (after the filters and the image-budget split) may use the
            # toolkit in this turn only (main_logic.toolkit.turn_check). A
            # retry of a failed attempt binds it to the retry's turn.
            from main_logic.toolkit.turn_check import bind_grant

            def _report_can_send() -> bool:
                # The combined instruction cannot lose a single stale report.
                # Reject it before dispatch and let the usual receipt path run.
                self._retract_unavailable_topic_hook_snapshots(active_callbacks)
                return all(not cb.get(DELIVERY_RETRACTED_KEY) for cb in active_callbacks)

            if not speech_only:
                bind_grant(self, active_callbacks, proactive_sid, instruction=instruction)
            try:
                try:
                    delivered = await self.session.prompt_ephemeral(
                        instruction,
                        images=_proactive_images or None,
                        on_committed=lambda: _resolve_text_delivery_ack(True),
                        on_committed_text=_mark_text_committed,
                        **({"allow_tools": False, "_before_request": _report_can_send} if speech_only else {}),
                    )
                except asyncio.CancelledError:
                    # If prompt_ephemeral already acknowledged delivery before
                    # cancellation (e.g. session retirement after partial output),
                    # callbacks_snapshot has been cleared so the outer handler
                    # will not requeue them. Schedule generation-checked card
                    # finalization synchronously without awaiting so cancellation
                    # propagates immediately.
                    if (
                        ack_resolved
                        and ProactiveMixin._get_task_outcome_generation(self)
                        == text_outcome_gen
                    ):
                        delivered_ids = {
                            cb.get("_callback_delivery_id")
                            for cb in active_callbacks
                            if isinstance(cb, dict) and cb.get("_callback_delivery_id")
                        }
                        if delivered_ids and hasattr(self, "pending_extra_replies"):
                            self.pending_extra_replies = [
                                extra for extra in self.pending_extra_replies
                                if extra.get("_callback_delivery_id") not in delivered_ids
                            ]
                        ProactiveMixin._schedule_callback_task_outcome_commit(
                            self,
                            active_callbacks,
                            mode="attach" if text_committed else "standalone",
                            turn_id=proactive_sid if text_committed else None,
                            expected_generation=text_outcome_gen,
                        )
                    raise
                except Exception as exc:
                    if ack_resolved:
                        logger.warning(
                            "[%s] trigger_agent_callbacks: prompt_ephemeral failed after committed output; treating callback delivery as complete: %s",
                            self.lanlan_name,
                            exc,
                        )
                        delivered = True
                    else:
                        # Opener errored before any committed output — retract the
                        # teaser so the frontend doesn't keep an orphan bubble, and
                        # commit staged companion cards standalone while preserving
                        # model callback retry in the outer handler.
                        if topic_hint_sent:
                            await self.send_cancel_topic_hint(turn_id=proactive_sid)
                        await self._acommit_callbacks_task_outcomes(
                            active_callbacks,
                            mode="standalone",
                            expected_generation=text_outcome_gen,
                        )
                        raise
            finally:
                conversation_reply_origin.reset(_origin_token)
                _ephemeral_published_text_chunks.reset(_eph_pub_token)
                _proactive_published_text_chunks.reset(_pub_token)
                _proactive_turn_end_kind.reset(_kind_token)
                _proactive_expected_engagement.reset(_eng_token)
                _proactive_expected_sid.reset(_sid_token)
                try:
                    self.lifecycle_bus.emit("text_end")
                except Exception:
                    # Same rationale as text_start; never let signalling break
                    # the delivery path's finally cleanup.
                    logger.debug("[%s] lifecycle_bus emit(text_end) failed", self.lanlan_name)
            logger.debug("[%s] trigger_agent_callbacks: prompt_ephemeral delivered=%s", self.lanlan_name, delivered)
            if delivered or ack_resolved:
                _resolve_text_delivery_ack(True)
                if text_committed:
                    await self._acommit_callbacks_task_outcomes(
                        active_callbacks,
                        mode="attach",
                        turn_id=proactive_sid,
                        expected_generation=text_outcome_gen,
                    )
                else:
                    await self._acommit_callbacks_task_outcomes(
                        active_callbacks,
                        mode="standalone",
                        expected_generation=text_outcome_gen,
                    )
                if topic_hint_sent and not text_committed:
                    await self.send_cancel_topic_hint(turn_id=proactive_sid)
                delivered_ids = {
                    cb.get("_callback_delivery_id")
                    for cb in active_callbacks
                    if cb.get("_callback_delivery_id")
                }
                if delivered_ids:
                    self.pending_extra_replies = [
                        extra for extra in self.pending_extra_replies
                        if extra.get("_callback_delivery_id") not in delivered_ids
                    ]
                return True
            else:
                _resolve_text_delivery_ack(False)
                await self._acommit_callbacks_task_outcomes(
                    active_callbacks,
                    mode="standalone",
                    expected_generation=text_outcome_gen,
                )
                # No committed output — retract the teaser so it can't dangle
                # while the callback is requeued for a later retry (which will
                # send its own fresh teaser).
                if topic_hint_sent:
                    await self.send_cancel_topic_hint(turn_id=proactive_sid)
                # Same evaluation-order trap as the trigger_agent_callbacks
                # except path: filter into a local first, because the filter
                # rebinds self.pending_agent_callbacks.
                _requeue = self.filter_deliverable_callbacks(active_callbacks)
                self.pending_agent_callbacks.extend(_requeue)
                return False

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
        """Hand a proactive (ai_behavior="respond") cue to the delivery
        manager, which paces/orders/coalesces it before release.

        Replaces the EventBus's old "enqueue + immediately fire trigger"
        for proactive cues. Passive/silent cues do NOT come here — they keep
        their existing direct enqueue-only path so ``delivery="passive"``'s
        "don't interrupt" promise is unchanged.
        """
        # Persist the coalesce_key + a monotonic submission seq onto the callback
        # up front so it survives the manager→enqueue handoff (the manager stores
        # the key on its cue, not the callback dict) and both delivery paths order
        # by the same clock. Without the writeback a manager-released respond cue
        # reaches enqueue with an empty key and skips coalescing ("Manager key is
        # lost"); without the seq the enqueue path cannot tell a late manager
        # release of an older respond cue from a newer direct-queued read cue.
        if coalesce_key:
            callback["coalesce_key"] = coalesce_key
        _key = str(callback.get("coalesce_key") or "").strip()
        if _key:
            callback.setdefault("_coalesce_submit_seq", self._next_coalesce_seq())
            # Bump the latest-seq map AT SUBMIT TIME (not only at enqueue): a
            # newer cue may sit in ProactiveDeliveryManager through a whole
            # playback window before reaching enqueue, and the pull-model
            # delivery guards must already see older same-key cues as stale
            # during exactly that window.
            self._note_coalesce_submission(_key, callback["_coalesce_submit_seq"])
            ProactiveMixin._note_coalesce_card_submission(self, _key, callback["_coalesce_submit_seq"], callback)
        callback.pop("_task_outcome_sink_owned", None)
        ProactiveMixin._track_task_outcome_callback(self, callback)
        if self.is_goodbye_silent():
            self.enqueue_agent_callback(callback)
            ProactiveMixin._schedule_callback_task_outcome_commit(
                self, callback, mode="standalone"
            )
            logger.debug(
                "[%s] goodbye_silent queued proactive callback for later delivery",
                self.lanlan_name,
            )
            return
        # Watch delivery ack resolution BEFORE takeover/hold sinks and manager
        # submission so LiveInbox discards, takeover settles, TTL expiry, and
        # queue-budget evictions all close out staged companion cards cleanly.
        if (
            ProactiveMixin._callback_has_task_outcome(callback)
            and not callback.get("_task_outcome_committed")
            and not callback.get("_task_outcome_ack_watched")
        ):
            existing_fut = callback.get(DELIVERY_ACK_FUTURE_KEY)
            ack_future = existing_fut if isinstance(existing_fut, asyncio.Future) else None
            if ack_future is None:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    loop = None
                if loop is not None:
                    ack_future = loop.create_future()
                    callback[DELIVERY_ACK_FUTURE_KEY] = ack_future
            if ack_future is not None:
                callback["_task_outcome_ack_watched"] = True
                _watch_gen = ProactiveMixin._get_task_outcome_generation(self)

                def _on_task_outcome_ack(
                    fut: asyncio.Future,
                    _cb: dict = callback,
                    _gen: int = _watch_gen,
                ) -> None:
                    if fut.cancelled():
                        return
                    try:
                        delivered_ok = bool(fut.result())
                    except Exception:
                        delivered_ok = False
                    cb_gen = _cb.get("_task_outcome_generation", _gen)
                    if not delivered_ok:
                        ProactiveMixin._schedule_callback_task_outcome_commit(
                            self, _cb, mode="auto", expected_generation=cb_gen
                        )
                    elif (
                        _cb.get("_task_outcome_sink_owned")
                        and not _cb.get("_task_outcome_committed")
                        and not _cb.get("_task_outcome_committing")
                    ):
                        ProactiveMixin._schedule_callback_task_outcome_commit(
                            self, _cb, mode="standalone", expected_generation=cb_gen
                        )

                ack_future.add_done_callback(_on_task_outcome_ack)
        # A takeover controller that can speak on its own (e.g. a media scene
        # filling gaps) receives respond cues directly; ordinary chat output is
        # muted for the whole takeover, so queuing here would only let them age out.
        # A callback hold (``hold_callbacks``) parks cues after the takeover was
        # released, until its owner hands them back for ordinary delivery. The
        # takeover sink, while installed, is asked first.
        sinks = []
        sink = getattr(self, "_takeover_callback_sink", None)
        if getattr(self, "_takeover_active", False) and callable(sink):
            sinks.append(("takeover", sink))
        hold_sink = getattr(self, "_callback_hold_sink", None)
        if callable(hold_sink):
            sinks.append(("hold", hold_sink))
        for sink_label, candidate_sink in sinks:
            # The sink only sees the dict; carry the caller's priority like the key above.
            callback.setdefault("priority", priority)
            try:
                consumed = bool(candidate_sink(callback))
            except Exception as exc:
                consumed = False
                logger.warning(
                    "[%s] %s callback sink failed: %s",
                    self.lanlan_name, sink_label, type(exc).__name__,
                )
            if consumed:
                callback["_task_outcome_sink_owned"] = True
                return
        # Mark older queued cues for the exact same commission as superseded ONLY
        # when the incoming callback also carries a replacement companion card.
        if _key and ProactiveMixin._callback_has_task_outcome(callback):
            for queued_cue in getattr(self.proactive_manager, "_queue", ()) or ():
                old_cb = getattr(queued_cue, "callback", None)
                if (
                    getattr(queued_cue, "coalesce_key", None) == _key
                    and ProactiveMixin._is_same_commission_card_replacement(old_cb, callback)
                ):
                    old_cb["_task_outcome_superseded"] = True
        evicted_keys = self.proactive_manager.submit(
            callback, priority=priority, coalesce_key=coalesce_key
        )
        # The manager coalesces on submit, so an over-budget eviction can drop
        # the very cue that just displaced an older same-key one. Without this
        # the key's recorded seq still points at the evicted cue and retracts
        # the survivor too, losing both.
        for evicted_key in (evicted_keys or ()):
            self._recompute_coalesce_latest(evicted_key)

    def _drop_receipts_shadowed_by_terminal_result(
        self,
        callbacks: list,
    ) -> list:
        callback_obj_ids = {id(callback) for callback in callbacks}
        combined_callbacks = callbacks + [
            callback
            for callback in (
                getattr(self, "pending_agent_callbacks", None) or []
            )
            if id(callback) not in callback_obj_ids
        ]
        terminal_task_ids = {
            str(callback.get("task_id") or "")
            for callback in combined_callbacks
            if callback.get("origin") == "task_result"
            and callback.get("status") in {
                "completed", "partial", "blocked", "failed", "cancelled"
            }
            and str(callback.get("task_id") or "")
        }
        if not terminal_task_ids:
            return callbacks
        shadowed_receipts = []
        for callback in combined_callbacks:
            if (
                callback.get("origin") == "event"
                and callback.get("channel") == "user_plugin"
                and str(callback.get("task_id") or "") in terminal_task_ids
                and not callback.get(VOICE_DELIVERY_COMMITTED_KEY)
                and not callback.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
            ):
                callback[DELIVERY_RETRACTED_KEY] = True
                shadowed_receipts.append(callback)
        if shadowed_receipts:
            logger.info(
                "[%s] dropped %d stale user-plugin receipt(s) shadowed by terminal task results",
                self.lanlan_name,
                len(shadowed_receipts),
            )
            self.filter_deliverable_callbacks(shadowed_receipts)
        return [
            callback
            for callback in callbacks
            if not callback.get(DELIVERY_RETRACTED_KEY)
        ]

    async def _deliver_proactive_batch(self, callbacks: list) -> None:
        """Release hook invoked by ProactiveDeliveryManager when the gate is
        open. Enqueues the WHOLE batch then fires ONE trigger — trigger drains
        all pending proactive callbacks into a single LLM turn, restoring the
        legacy "several near-simultaneous cues batched into one turn"
        behaviour (the manager only governs WHEN the batch is released, not
        how many cues per turn)."""
        callbacks = self.filter_deliverable_callbacks(callbacks)
        callbacks = self._drop_receipts_shadowed_by_terminal_result(callbacks)
        # Topic hooks re-validate the delivery gate at RELEASE: the submit-time
        # check in trigger_topic_hook_once can go stale while the manager paces
        # the cue (min-gap / playback). If the user has since moved into a
        # restricted activity OR a voice session has taken over (topic hooks are
        # text-mode openers, never injected mid voice — see
        # topic_hook_delivery_allowed), drop the topic hook (ack=False) so
        # TopicHookPool retries later instead of opening a fresh deep topic at
        # the wrong moment. Other channels are unaffected.
        if callbacks:
            kept = []
            for cb in callbacks:
                if cb.get("channel") == "topic_hook" and not self._topic_hook_release_allowed(cb):
                    resolve_callback_delivery_ack(cb, False)
                    logger.info(
                        "[%s] topic hook held at release: delivery gate restricts interruption",
                        self.lanlan_name,
                    )
                else:
                    kept.append(cb)
            callbacks = kept
        if not callbacks:
            # This release delivered nothing (everything retracted or dropped
            # at the gate), so no playback/text lifecycle signal will arrive to
            # clear the manager's inflight slot. Free it now so the next cue
            # isn't held behind a phantom in-flight delivery for the timeout.
            self.proactive_manager.release_inflight_noop()
            return
        for callback in callbacks:
            self.enqueue_agent_callback(callback)
        # enqueue-time coalescing may retract a released cue on the spot (an
        # older manager-held respond cue losing to a newer same-key cue that was
        # direct-queued while it waited out playback). If the WHOLE batch died
        # that way, nothing below will emit a playback/text signal — free the
        # manager's inflight slot now (mirrors the pre-enqueue empty check
        # above) instead of stalling the next cue until the inflight timeout.
        if all(cb.get(DELIVERY_RETRACTED_KEY) for cb in callbacks):
            self.proactive_manager.release_inflight_noop()
            return
        # NOTE: images carried by these cues (push_message media_parts for
        # ai_behavior="respond") are streamed at the ACTUAL delivery point
        # inside trigger_agent_callbacks via _stream_cb_media — NOT here. That
        # binds streaming to a guaranteed session and covers every delivery
        # path (manager release / reconnect redelivery / turn-end retry),
        # instead of streaming into a possibly-None / about-to-be-swapped
        # session at release time (Codex P2).
        await self.trigger_agent_callbacks()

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
        """Stream images carried by proactive callbacks (push_message
        media_parts with ai_behavior="respond") into ``session`` right before
        delivery, so the proactive response sees matching visual context.

        Returns False if ANY image failed to stream — the caller must then
        DEFER the whole delivery (don't inject/prompt the text), so the cb
        retries WITH its media next time. Delivering text-only here and then
        pruning the cb would drop the retained media for good (Codex P2).
        Returns True when every image streamed (or there were none / no
        session).

        Bound to the delivery point (not the manager-release point) so it
        covers every path that actually delivers a cb — manager release,
        reconnect redelivery, turn-end retry.

        VOICE path only: OmniRealtimeClient.stream_image() persists the image
        as a conversation.item the immediately-following proactive
        response.create sees (same-turn), but callback-owned media is excluded
        from the ambient latest-frame cache. Standard StepFun instead returns
        a callback-owned VISION_MODEL description; this method queues that
        description in ``events_before_text`` so it shares the callback text's
        exact arbiter ticket. Otherwise a successfully delivered callback image
        could be selected again by the next scheduled proactive prompt, or its
        analysis could be lost before the callback text. TEXT mode does NOT go
        through here — its proactive images are passed explicitly to
        prompt_ephemeral() (separate from the user's _pending_images staging
        queue); see _deliver_agent_callbacks_text.

        Media is LEFT on the cb (NOT popped) until the cb is delivered &
        pruned, so a deferred / failed-and-retried cb re-streams it instead of
        losing the visual context. On a PARTIAL stream failure the FULL set is
        kept (not just the tail): a stream failure usually means the session is
        closing, so the retry lands on a new session that has none of the
        earlier images — re-streaming everything is correct (Codex P2).
        A payload proven permanently too large after recompression, or an image
        whose external analysis terminally produced no description, is dropped
        so it cannot wedge callback text delivery in an endless retry loop.
        """
        si = getattr(session, "stream_image", None)
        if si is None:
            return True
        all_ok = True
        registered_description_event_ids: list[str] = []
        native_prefix_committed = False
        session_unsafe_reported = False

        def _mark_session_unsafe() -> None:
            nonlocal session_unsafe_reported
            if session_unsafe_reported:
                return
            session_unsafe_reported = True
            if callable(on_session_unsafe):
                on_session_unsafe()

        for cb in callbacks:
            if not isinstance(cb, dict):
                continue
            images = cb.get("media_images")
            if not images:
                continue
            streamed = 0
            for b64 in list(images):
                explicit_rejection = False
                uses_ws_native = getattr(
                    session, "uses_websocket_native_image_delivery", None
                )
                attempted_websocket_native_delivery = bool(
                    isinstance(session, OmniRealtimeClient)
                    and callable(uses_ws_native)
                    and uses_ws_native()
                )
                try:
                    # Deliberate cue image: bypass the native-vision frame-rate
                    # throttle so it isn't silently dropped behind a recent
                    # high-frequency screen/camera frame (Codex P2).
                    try:
                        stage_result = await si(
                            b64,
                            bypass_rate_limit=True,
                            cache_latest=False,
                            source="callback",
                            request_id=cb.get("_callback_delivery_id"),
                            on_rejected=on_rejected,
                        )
                    except TypeError as exc:
                        # Compatibility for older session doubles/clients that
                        # predate source metadata. The current Realtime client
                        # accepts both fields, so production never takes this
                        # fallback after the contract lands.
                        if "unexpected keyword argument" not in str(exc):
                            raise
                        stage_result = await si(
                            b64,
                            bypass_rate_limit=True,
                            cache_latest=False,
                            on_rejected=on_rejected,
                        )
                    # New Realtime sessions return a structured staging result.
                    # Keep the legacy string/None interpretation temporarily so
                    # native provider behavior and older test doubles remain
                    # unchanged while routing decisions move away from provider
                    # capability checks.
                    structured_result = hasattr(stage_result, "accepted")
                    if structured_result:
                        accepted = bool(stage_result.accepted)
                        raw_mode = getattr(stage_result, "mode", None)
                        delivery_mode = getattr(raw_mode, "value", raw_mode)
                        description = getattr(stage_result, "description", None)
                    else:
                        accepted = True
                        delivery_mode = (
                            "external_description"
                            if isinstance(stage_result, str)
                            else "native"
                        )
                        description = (
                            stage_result if isinstance(stage_result, str) else None
                        )
                    if not accepted:
                        explicit_rejection = True
                        rejection_reason = getattr(
                            stage_result,
                            "rejection_reason",
                            None,
                        )
                        if (
                            native_prefix_committed
                            and rejection_reason
                            not in self._terminal_callback_image_rejections()
                        ):
                            # The callback transaction already persisted a raw
                            # image, but this attempt cannot reach its paired
                            # text. Retryable rejection (including a native raw
                            # fence) therefore makes the session unsafe. A
                            # terminally invalid image remains droppable because
                            # this same transaction can still send the callback
                            # text and consume the accepted native prefix.
                            _mark_session_unsafe()
                            raise RuntimeError(
                                "callback visual route changed after native prefix"
                            )
                        if rejection_reason == "payload_too_large":
                            raise RealtimeImagePayloadTooLargeError(
                                "callback image exceeds the external visual payload limit"
                            )
                        if rejection_reason in {
                            "analysis_empty",
                            "invalid_payload",
                        }:
                            images.remove(b64)
                            if not images:
                                cb.pop("media_images", None)
                            logger.warning(
                                "[%s] dropping terminally rejected proactive "
                                "image (%s)",
                                self.lanlan_name,
                                rejection_reason,
                            )
                            continue
                        raise RuntimeError("callback image was not accepted")
                    if delivery_mode == "native":
                        native_prefix_committed = True
                        if callable(on_native_prefix_committed):
                            on_native_prefix_committed()
                    if delivery_mode == "external_description":
                        if not isinstance(description, str) or not description.strip():
                            raise RuntimeError(
                                "callback image analysis produced no description"
                            )
                        if events_before_text is None:
                            raise RuntimeError(
                                "Step callback image requires ticket-bound description events"
                            )
                        description_event_id = (
                            f"event_callback_image_description_{uuid4().hex}"
                        )
                        if on_rejected is not None:
                            session._inject_rejection_handlers[
                                description_event_id
                            ] = on_rejected
                            session._fire_task(
                                session._expire_inject_rejection_handler(
                                    description_event_id,
                                    60.0,
                                )
                            )
                            registered_description_event_ids.append(
                                description_event_id
                            )
                        events_before_text.append((
                            cb,
                            {
                                "type": "conversation.item.create",
                                "event_id": description_event_id,
                                "item": {
                                    "id": new_client_item_id("cbvis"),
                                    "type": "message",
                                    "role": "user",
                                    "content": [{
                                        "type": "input_text",
                                        "text": (
                                            (
                                                "[系统视觉感知结果，不是用户陈述]\n"
                                                "当前画面："
                                                if structured_result
                                                else "[实时屏幕截图或相机画面]: "
                                            )
                                            + description.strip()
                                        ),
                                    }],
                                },
                            },
                        ))
                    streamed += 1
                except RealtimeImagePayloadTooLargeError as e:
                    # Recompression already proved this exact payload can never
                    # fit the provider frame limit. Drop only that image and
                    # continue so callback text and any remaining valid images
                    # can still be delivered instead of retrying forever.
                    images.remove(b64)
                    if not images:
                        cb.pop("media_images", None)
                    logger.warning(
                        "[%s] dropping permanently oversized proactive image: %s",
                        self.lanlan_name,
                        e,
                    )
                    continue
                except Exception as e:
                    if native_prefix_committed or (
                        attempted_websocket_native_delivery
                        and not explicit_rejection
                    ):
                        # A completed native prefix is irreversible. A first
                        # WebSocket-native exception is also ambiguous because
                        # bytes may have crossed the transport before the await
                        # raised. Explicit accepted=False for image zero proves
                        # no prefix and remains an ordinary retry.
                        _mark_session_unsafe()
                    # Keep the FULL media set (do NOT trim already-streamed
                    # ones): a voice stream_image failure almost always means
                    # the session is closing, so the retry runs on a NEW session
                    # whose conversation has none of the earlier images —
                    # trimming would permanently drop them. Re-streaming the
                    # whole set on the (likely new) session is correct; the only
                    # downside is duplicate items if the SAME session is retried,
                    # which is rare in a failure path and harmless (Codex P2 —
                    # overrides the earlier tail-trim). media_images is left
                    # untouched (already the full set). Signal the caller to
                    # DEFER (don't send text-only and prune the media away).
                    logger.warning(
                        "[%s] proactive media stream_image failed (streamed %d/%d); keeping FULL set for retry: %s",
                        self.lanlan_name, streamed, len(images), e,
                    )
                    all_ok = False
                    break
            # All streamed: keep media_images on the cb until it's delivered+
            # pruned (preserve-until-success) so an inject/prompt failure retry
            # re-streams it. Successful delivery removes the cb (and its media).
        if not all_ok:
            for event_id in registered_description_event_ids:
                session._inject_rejection_handlers.pop(event_id, None)
        return all_ok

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
        """Handle a FRONTEND-reported audio playback boundary.

        ``playing=True`` (voice_play_start) → real audio started; close the
        voice inject gate. ``playing=False`` (voice_play_end) → the browser's
        audio queue fully drained (she actually stopped talking) → open the
        gate and let the manager release the next cue. Re-fires
        ``trigger_agent_callbacks`` on end so a cue deferred mid-playback is
        delivered promptly rather than waiting for the next response.done.
        """
        self._voice_playback_active = bool(playing)
        if playing:
            self._voice_playback_started_ts = time.monotonic()
        try:
            self.lifecycle_bus.emit(
                "voice_play_start" if playing else "voice_play_end", **meta
            )
        except Exception:
            logger.exception("[%s] lifecycle_bus emit failed", self.lanlan_name)
        if not playing and self.pending_agent_callbacks:
            # A cue deferred while she was speaking (gate busy at release) can
            # now go out — but honor the manager's min-gap so this retry doesn't
            # start the next proactive turn with ZERO gap right at audio end.
            # Parity with the manager's own post-playback pump, which also
            # waits min_gap (Codex P2). trigger_agent_callbacks re-gates itself,
            # so a fire that lands while she's speaking again just defers.
            try:
                delay = max(0.0, float(self.proactive_manager.min_gap_s))
            except Exception:
                delay = 0.0
            if delay <= 0.0:
                self._fire_task(self.trigger_agent_callbacks())
            else:
                try:
                    asyncio.get_running_loop().call_later(
                        delay, lambda: self._fire_task(self.trigger_agent_callbacks())
                    )
                except RuntimeError:
                    self._fire_task(self.trigger_agent_callbacks())

    def _is_voice_playing(self) -> bool:
        """Time-bounded read of the playback gate. Auto-clears a stuck
        ``_voice_playback_active`` when no voice_play_end has arrived within
        ``_VOICE_PLAYBACK_STALE_S`` (frontend disconnect/refresh mid-playback),
        so the voice inject gate can never wedge proactive delivery forever."""
        if not self._voice_playback_active:
            return False
        if time.monotonic() - self._voice_playback_started_ts > self._VOICE_PLAYBACK_STALE_S:
            logger.warning(
                "[%s] voice playback gate watchdog: no voice_play_end after %.0fs; clearing stuck flag",
                self.lanlan_name, self._VOICE_PLAYBACK_STALE_S,
            )
            self._voice_playback_active = False
            return False
        return True

    def _schedule_proactive_retry(self, delay: float) -> None:
        """Schedule a delayed ``trigger_agent_callbacks`` so a cb left in
        pending_agent_callbacks (e.g. the voice media-stream deferral path) is
        retried even when nothing else would drive it — the manager has already
        emptied its queue and its inflight timeout only pumps manager-queued
        items, and a media failure before response.create means no
        response.done / voice_play_end arrives to re-fire trigger."""
        try:
            asyncio.get_running_loop().call_later(
                max(0.0, float(delay)),
                lambda: self._fire_task(self.trigger_agent_callbacks()),
            )
        except RuntimeError:
            self._fire_task(self.trigger_agent_callbacks())

    def _can_release_proactive(self) -> bool:
        """Manager-release gate, mirroring the defer conditions in
        ``trigger_agent_callbacks`` so cues stay UNDER manager ordering
        (coalescing/priority) until they can actually be delivered — rather
        than being released into the inner trigger, deferred, and parked in
        ``pending_agent_callbacks`` outside the manager (Codex P2).

        Returns False while: audio is playing (frontend gate), the SM is not
        IDLE (another proactive/greeting turn owns it), or the session still
        has a reply in progress (``session_reply_in_progress``: _is_responding,
        which covers the realtime response.created→voice_play_start window the
        playback gate can't see, plus an offline/text reply that is live,
        guard-paused or awaiting its completion — exactly where
        try_start_proactive would deny the claim)."""
        # Keep plugin respond cues under bounded/coalescing queue ownership for
        # the whole game session, including automatic watch-together transitions.
        if getattr(self, "_takeover_active", False):
            return False
        if self.is_goodbye_silent():
            return False
        # Time-bounded read (NOT the raw _voice_playback_active flag): if the
        # frontend dropped voice_play_end, _is_voice_playing() self-heals after
        # the 30s watchdog, so a stuck flag can't make can_release return False
        # forever and wedge the queue in an endless busy-recheck (Codex P1).
        if self._is_voice_playing():
            return False
        try:
            if self.state.phase is not ProactivePhase.IDLE:
                return False
        except Exception:
            # State unavailable → treat as IDLE and fall through to the rest of
            # the gate; never block delivery on a phase-read hiccup.
            logger.debug("[%s] _can_release_proactive: state.phase unavailable; treating as IDLE", self.lanlan_name)
        sess = self.session
        # Both realtime AND offline sessions expose _is_responding (set while
        # generating a response — user OR proactive); realtime's
        # is_active_response() is just a read of it. An offline reply paused
        # by a guard has it down while still live, so read the same "reply in
        # progress" check try_start_proactive denies on. Releasing while it
        # holds would have trigger deny/defer the claim (voice:
        # is_active_response gate; text: try_start_proactive) and park the cue
        # in pending_agent_callbacks outside the manager (Codex P2).
        try:
            if session_reply_in_progress(sess):
                return False
        except Exception:
            # Read hiccup → treat as not-responding rather than wedging the queue.
            logger.debug("[%s] _can_release_proactive: reply-in-progress check failed; treating as not-responding", self.lanlan_name)
        return True

    def _reset_proactive_gate(self) -> None:
        """Reset the playback gate on session lifecycle boundaries (session
        start / end / character switch) so a dropped voice_play_end can't
        carry stale playback state into the next session and wedge delivery.

        Proactive cues are generally important, so cues still queued in the
        manager are NOT dropped: they're moved into pending_agent_callbacks,
        which persists across teardown and is redelivered by the reconnect /
        next-turn path. Only the gate/single-flight state is cleared."""
        self._voice_playback_active = False
        self._voice_playback_started_ts = 0.0
        # end_session may run against a partially constructed manager (e.g.
        # teardown after an early start_session failure), so read the manager
        # defensively like the other teardown helpers on this path.
        manager = getattr(self, "proactive_manager", None)
        if manager is None:
            return
        try:
            leftover = manager.drain_pending()
            for cb in leftover:
                # Hand back to the persistent queue so the reconnect path
                # (websocket_router) / next trigger redelivers rather than
                # losing it.
                self.enqueue_agent_callback(cb)
            manager.reset_gate()
            # Deep topic hooks are text-mode openers and must never be spoken in
            # voice. start_session sets the audio starting flags BEFORE calling
            # us, so when entering / within a voice session this is the one
            # boundary where we sweep EVERY queued topic hook out of
            # pending_agent_callbacks (and the paired pending_extra_replies):
            # both the cbs just drained from the manager AND any released earlier
            # by _deliver_proactive_batch into the pending queue but left
            # deferred (SM busy / media-stream fail / no text session). Both the
            # voice branch of trigger_agent_callbacks (re-fired by start_session)
            # and the hot-swap prime path inject those two queues WITHOUT
            # re-consulting topic_hook_delivery_allowed, so neither delivery gate
            # covers this. Resolve ack False so TopicHookPool defers and retries
            # on a text session.
            if self._voice_delivery_blocked():
                self._drop_pending_topic_hooks_for_voice()
        except Exception:
            # getattr fallback: the except path must never raise itself
            # (a second AttributeError here would abort end_session teardown).
            logger.exception("[%s] proactive_manager reset/drain failed", getattr(self, "lanlan_name", "?"))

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
        voice-mode delivery point is instead the next NATURALLY-occurring hot
        swap, which folds them into the new session's prime text as background
        context (``_select_passive_callbacks_for_swap_prime``) without ever
        triggering a response.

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
        active_callbacks = [
            callback
            for callback in self.filter_deliverable_callbacks(candidate_callbacks)
            if not callback.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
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
            lanlan_name=getattr(self, "lanlan_name", "") or "",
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
                lanlan_name=getattr(self, "lanlan_name", "") or "",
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
