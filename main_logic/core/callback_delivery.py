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
"""Paced callback submission, release and text turn ownership."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import takewhile
from typing import Any, Optional

from ._shared import logger
from .callback_render import has_split_tail, mark_split_tail, split_callbacks_by_instruction_budget
from .callback_voice import VoiceCallbackAttempt


# How long the rest of a voice batch waits for the first part to become audible.
# Speech can start well after the provider finished the reply, or never, when
# the reply had no audio or the browser is gone.
_VOICE_TAIL_AUDIO_WAIT_S = 12.0

# Set by every wake-up from inside the core. Only a page that connects or calls
# her back from a goodbye, which triggers delivery directly, may open a session
# for the rest of a split batch.
_woken_internally: ContextVar[bool] = ContextVar("callback_woken_internally", default=False)


class CallbackDelivery:
    """Share the manager's live queues across voice, text and passive delivery."""

    __slots__ = (
        "_host", "_takeover_wait", "_text_claimed", "_tail_since", "_tail_timer", "_not_asked",
        "_voice_tail", "_voice_tail_idle_since", "_voice_tail_timer",
    )

    def __init__(self, host: Any) -> None:
        self._host = host
        self._takeover_wait: tuple[asyncio.AbstractEventLoop, set[str]] | None = None
        self._text_claimed = False
        # Since when the rest of a batch split over several text turns is queued.
        self._tail_since: float | None = None
        self._tail_timer: asyncio.TimerHandle | None = None
        # The current text turn stopped because someone else took it over.
        self._not_asked = False
        # (when the part before it was sent, delivery ids) of the rest of a
        # voice batch. Those cues never left the queue.
        self._voice_tail: tuple[float, frozenset] | None = None
        # When the reply to that part was first seen complete.
        self._voice_tail_idle_since: float | None = None
        self._voice_tail_timer: asyncio.TimerHandle | None = None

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
        from . import proactive as bridge

        host = self._host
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
            callback.setdefault("_coalesce_submit_seq", host._next_coalesce_seq())
            # Bump the latest-seq map AT SUBMIT TIME (not only at enqueue): a
            # newer cue may sit in ProactiveDeliveryManager through a whole
            # playback window before reaching enqueue, and the pull-model
            # delivery guards must already see older same-key cues as stale
            # during exactly that window.
            host._note_coalesce_submission(_key, callback["_coalesce_submit_seq"])
            bridge.ProactiveMixin._note_coalesce_card_submission(host, _key, callback["_coalesce_submit_seq"], callback)
        callback.pop("_task_outcome_sink_owned", None)
        bridge.ProactiveMixin._track_task_outcome_callback(host, callback)
        if host.is_goodbye_silent():
            host.enqueue_agent_callback(callback)
            bridge.ProactiveMixin._schedule_callback_task_outcome_commit(
                host, callback, mode="standalone"
            )
            logger.debug(
                "[%s] goodbye_silent queued proactive callback for later delivery",
                host.lanlan_name,
            )
            return
        # Watch delivery ack resolution BEFORE takeover/hold sinks and manager
        # submission so LiveInbox discards, takeover settles, TTL expiry, and
        # queue-budget evictions all close out staged companion cards cleanly.
        self._watch_task_outcome_ack(callback)
        # A takeover controller that can speak on its own (e.g. a media scene
        # filling gaps) receives respond cues directly; ordinary chat output is
        # muted for the whole takeover, so queuing here would only let them age out.
        # A callback hold (``hold_callbacks``) parks cues after the takeover was
        # released, until its owner hands them back for ordinary delivery. The
        # takeover sink, while installed, is asked first.
        sinks = []
        sink = getattr(host, "_takeover_callback_sink", None)
        if getattr(host, "_takeover_active", False) and callable(sink):
            sinks.append(("takeover", sink))
        hold_sink = getattr(host, "_callback_hold_sink", None)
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
                    host.lanlan_name, sink_label, type(exc).__name__,
                )
            if consumed:
                callback["_task_outcome_sink_owned"] = True
                return
        has_card = bridge.ProactiveMixin._callback_has_task_outcome(callback)
        replaced_cue = None
        if _key and has_card:
            for queued_cue in getattr(host.proactive_manager, "_queue", ()) or ():
                old_cb = getattr(queued_cue, "callback", None)
                if (
                    getattr(queued_cue, "coalesce_key", None) == _key
                    and bridge.ProactiveMixin._is_same_commission_card_replacement(old_cb, callback)
                ):
                    replaced_cue = queued_cue
                    break
        bridge.ProactiveDeliveryCoordinator.for_manager(host).bind_callback_action(callback)
        action = callback.get(bridge.CALLBACK_ACTION_KEY)
        options = {}
        if (
            has_card and not callback.get("_task_outcome_committed")
            and action is not None and action.scope == "role"
        ):
            # A role result outlives the pacing TTL. Give just its card a
            # one-shot fallback without settling the speech acknowledgement.
            options["on_wait_timeout"] = lambda: self._recover_waiting_card(callback)
        evicted_keys = host.proactive_manager.submit(
            callback, priority=priority, coalesce_key=coalesce_key, **options
        )
        # An already-expired replacement leaves the original in the queue.
        if replaced_cue is not None and replaced_cue not in host.proactive_manager._queue:
            replaced_cue.callback["_task_outcome_superseded"] = True
        # The manager coalesces on submit, so an over-budget eviction can drop
        # the very cue that just displaced an older same-key one. Without this
        # the key's recorded seq still points at the evicted cue and retracts
        # the survivor too, losing both.
        for evicted_key in (evicted_keys or ()):
            host._recompute_coalesce_latest(evicted_key)

    def _recover_waiting_card(self, callback: dict) -> None:
        """Use normal card commit, supersession and reconnect handling while speech waits."""
        from . import proactive as bridge

        host = self._host
        action = callback[bridge.CALLBACK_ACTION_KEY]
        if (action.owner is not None and action.owner.manager is not host) or not action.current():
            return
        if bridge.ProactiveMixin._is_task_outcome_superseded_by_newer_card(host, callback):
            callback["_task_outcome_superseded"] = True
        bridge.ProactiveMixin._schedule_callback_task_outcome_commit(host, callback, mode="auto")

    def _watch_task_outcome_ack(self, callback: dict) -> None:
        """Observe a companion card once, even if a sink resolves it during submit."""
        from . import proactive as bridge

        host = self._host
        if (
            not bridge.ProactiveMixin._callback_has_task_outcome(callback)
            or callback.get("_task_outcome_committed")
            or callback.get("_task_outcome_ack_watched")
        ):
            return
        ack_future = callback.get(bridge.DELIVERY_ACK_FUTURE_KEY)
        if not isinstance(ack_future, bridge.asyncio.Future):
            try:
                loop = bridge.asyncio.get_running_loop()
            except RuntimeError:
                return
            ack_future = loop.create_future()
            callback[bridge.DELIVERY_ACK_FUTURE_KEY] = ack_future
        callback["_task_outcome_ack_watched"] = True
        generation = bridge.ProactiveMixin._get_task_outcome_generation(host)

        def _on_task_outcome_ack(fut: bridge.asyncio.Future) -> None:
            if fut.cancelled():
                return
            try:
                delivered = bool(fut.result())
            except Exception:
                delivered = False
            if delivered and (
                not callback.get("_task_outcome_sink_owned")
                or callback.get("_task_outcome_committed")
                or callback.get("_task_outcome_committing")
            ):
                return
            bridge.ProactiveMixin._schedule_callback_task_outcome_commit(
                host, callback, mode="standalone" if delivered else "auto",
                expected_generation=callback.get("_task_outcome_generation", generation),
            )

        ack_future.add_done_callback(_on_task_outcome_ack)

    def _drop_receipts_shadowed_by_terminal_result(
        self,
        callbacks: list,
    ) -> list:
        from . import proactive as bridge

        host = self._host
        callback_obj_ids = {id(callback) for callback in callbacks}
        combined_callbacks = callbacks + [
            callback
            for callback in (
                getattr(host, "pending_agent_callbacks", None) or []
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
                and not callback.get(bridge.VOICE_DELIVERY_COMMITTED_KEY)
                and not callback.get(bridge.SWAP_PRIME_DELIVERY_CLAIM_KEY)
            ):
                callback[bridge.DELIVERY_RETRACTED_KEY] = True
                shadowed_receipts.append(callback)
        if shadowed_receipts:
            logger.info(
                "[%s] dropped %d stale user-plugin receipt(s) shadowed by terminal task results",
                host.lanlan_name,
                len(shadowed_receipts),
            )
            host.filter_deliverable_callbacks(shadowed_receipts)
        return [
            callback
            for callback in callbacks
            if not callback.get(bridge.DELIVERY_RETRACTED_KEY)
        ]

    async def _deliver_proactive_batch(self, callbacks: list) -> None:
        """Release all eligible cues as a single turn, rechecking the topic gate."""
        from . import proactive as bridge

        host = self._host
        callbacks = host.filter_deliverable_callbacks(callbacks)
        callbacks = host._drop_receipts_shadowed_by_terminal_result(callbacks)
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
                if cb.get("channel") == "topic_hook" and not host._topic_hook_release_allowed(cb):
                    bridge.resolve_callback_delivery_ack(cb, False)
                    logger.info(
                        "[%s] topic hook held at release: delivery gate restricts interruption",
                        host.lanlan_name,
                    )
                else:
                    kept.append(cb)
            callbacks = kept
        if not callbacks:
            # This release delivered nothing (everything retracted or dropped
            # at the gate), so no playback/text lifecycle signal will arrive to
            # clear the manager's inflight slot. Free it now so the next cue
            # isn't held behind a phantom in-flight delivery for the timeout.
            host.proactive_manager.release_inflight_noop()
            return
        for callback in callbacks:
            host.enqueue_agent_callback(callback)
        # enqueue-time coalescing may retract a released cue on the spot (an
        # older manager-held respond cue losing to a newer same-key cue that was
        # direct-queued while it waited out playback). If the WHOLE batch died
        # that way, nothing below will emit a playback/text signal — free the
        # manager's inflight slot now (mirrors the pre-enqueue empty check
        # above) instead of stalling the next cue until the inflight timeout.
        if all(cb.get(bridge.DELIVERY_RETRACTED_KEY) for cb in callbacks):
            host.proactive_manager.release_inflight_noop()
            return
        # NOTE: images carried by these cues (push_message media_parts for
        # ai_behavior="respond") are streamed at the ACTUAL delivery point
        # inside trigger_agent_callbacks via _stream_cb_media — NOT here. That
        # binds streaming to a guaranteed session and covers every delivery
        # path (manager release / reconnect redelivery / turn-end retry),
        # instead of streaming into a possibly-None / about-to-be-swapped
        # session at release time (Codex P2).
        await self._trigger_internally()

    @staticmethod
    def _delivery_ids(callbacks: list) -> set:
        return {cb.get("_callback_delivery_id") for cb in callbacks if cb.get("_callback_delivery_id")}

    def _drop_paired_extras(self, delivered_ids: set) -> None:
        host = self._host
        host.pending_extra_replies = [
            extra for extra in host.pending_extra_replies
            if extra.get("_callback_delivery_id") not in delivered_ids
        ]

    def _current_callbacks(self, callbacks: list) -> list:
        """Recheck a snapshot held outside the queue across an await."""
        host = self._host
        host._retract_stale_coalesced(callbacks)
        return host.filter_deliverable_callbacks(callbacks)

    def _requeue_text_callbacks(self, callbacks: list) -> None:
        # Filtering may replace the queue. Bind extend only after the filter.
        host = self._host
        survivors = host.filter_deliverable_callbacks(callbacks)
        host.pending_agent_callbacks.extend(survivors)

    def _requeue_text_tail(self, overflow: list, snapshot_ids: set[int], *, resuming: bool) -> list:
        """Queue the deferred tail behind its restored prefix and ahead of newer cues.

        Returns the prefix cues that went back to the queue. This is a method
        because its caller is a ``finally`` with several ways out, and Nuitka
        4.2.2 cannot compile a comprehension written directly in one.
        """
        host = self._host
        restored = [cb for cb in host.pending_agent_callbacks if id(cb) in snapshot_ids]
        if overflow or resuming:
            # The sweep at voice start cannot see a topic hook parked here.
            host._retract_unavailable_topic_hook_snapshots(overflow)
            host.pending_agent_callbacks = restored + overflow + [
                cb for cb in host.pending_agent_callbacks if id(cb) not in snapshot_ids
            ]
        return restored

    def _defer_for_input(self, callbacks: list) -> bool:
        """Onset can precede a transcript and may produce no response.done."""
        from . import proactive as bridge

        host = self._host
        if not bridge.ProactiveDeliveryCoordinator.for_manager(host).callback_input_busy(callbacks):
            return False
        self.schedule_retry(callbacks, max(0.5, host.proactive_manager.min_gap_s))
        return True

    def _active_proactive_callbacks(self, callbacks: list | None = None) -> list:
        from . import proactive as bridge

        # Passive cues are reserved for a natural turn, including after a retry.
        return [
            cb for cb in (self._host.pending_agent_callbacks if callbacks is None else callbacks)
            if cb.get("delivery_mode") != "passive"
            and not cb.get(bridge.DELIVERY_RETRACTED_KEY)
        ]

    def only_split_tail(self, callbacks: list) -> bool:
        """Whether nothing but the rest of a split batch is left to say here."""
        active = self._active_proactive_callbacks(callbacks)
        return bool(active) and all(has_split_tail([cb]) for cb in active)

    async def trigger_agent_callbacks(self) -> bool:
        """Only text uses the state machine claim. Voice serializes with nudges."""
        from . import proactive as bridge

        host = self._host
        sess_type = type(host.session).__name__ if host.session else "None"
        logger.info(
            "[%s] trigger_agent_callbacks enter: session=%s phase=%s pending=%d",
            host.lanlan_name, sess_type, host.state.phase.value, len(host.pending_agent_callbacks),
        )
        if not host.pending_agent_callbacks:
            return False
        host._purge_undeliverable_callbacks()
        if not host.pending_agent_callbacks:
            return False
        if self._output_blocked():
            return False
        proactive_cbs = self._active_proactive_callbacks()
        if not proactive_cbs:
            logger.debug(
                "[%s] trigger_agent_callbacks: queue has only passive callbacks (n=%d); deferring to next user turn",
                host.lanlan_name, len(host.pending_agent_callbacks),
            )
            return False
        if self._defer_for_input(proactive_cbs):
            return False
        if isinstance(host.session, bridge.OmniRealtimeClient):
            return await self._deliver_voice_callbacks()
        if self._tail_since is not None and not has_split_tail(proactive_cbs):
            # The rest expired or was withdrawn. Other notices do not wait for it.
            self._tail_since = None
        if self._tail_since is not None:
            if (
                host.state.phase is not bridge.ProactivePhase.IDLE
                or bridge.session_reply_in_progress(host.session)
            ):
                # Someone else talks now. The wait for the audio starts over
                # once that reply is complete, as it does in a voice session.
                self._tail_since = bridge.time.monotonic()
            # A new speech id drops the audio TTS still owes for the last one.
            # Give up on that after a while: a broken worker never says it is done.
            generating = (
                host._is_tts_generating()
                and bridge.time.monotonic() - self._tail_since < host._VOICE_PLAYBACK_STALE_S
            )
            if generating or host._is_voice_playing():
                # Do not talk over the first part of the batch. voice_play_end
                # wakes this too, but a browser that is gone never sends it.
                self._retry_tail()
                return False
            # A wake-up left over from an earlier part can come at any time.
            gap = host.proactive_manager.gap_remaining_s
            if gap > 0:
                self._arm_tail(gap)
                return False
        return await self._claim_text_callbacks(proactive_cbs)

    def _retry_tail(self) -> None:
        self._arm_tail(max(0.5, self._host.proactive_manager.min_gap_s))

    def _arm_tail(self, delay: float) -> None:
        if self._tail_timer is not None:
            self._tail_timer.cancel()
        self._tail_timer = self._host._schedule_proactive_retry(delay)

    def schedule_retry(self, callbacks: list, delay: float) -> None:
        """Look at the queue again later. With the rest of a split batch in it,
        one timer is enough however many events ask."""
        if has_split_tail(callbacks):
            self._arm_tail(delay)
        else:
            self._host._schedule_proactive_retry(delay)

    def wake(self) -> None:
        """Look at the queue, unless that would open a session just for leftovers.

        A timer decides only when it fires: meanwhile the session may have closed
        and an ordinary notice may have joined the rest of a split batch. That
        rest waits for the next session, which looks at the queue when it starts.
        """
        host = self._host
        host._purge_undeliverable_callbacks()
        if host.session is None and self.only_split_tail(host.pending_agent_callbacks):
            return
        host._fire_task(self._trigger_internally())

    async def _trigger_internally(self) -> None:
        token = _woken_internally.set(True)
        try:
            await self._host.trigger_agent_callbacks()
        finally:
            _woken_internally.reset(token)

    def forget_tails(self) -> None:
        """The part before the rest belongs to a session that is over. Timers stay:
        an ordinary notice may be waiting for the same one."""
        self._tail_since = None
        self._voice_tail = None

    def defer_voice_tail(self, callbacks: list, sent_at: float) -> None:
        """Hold the cues a voice inject had no room for until she has said it."""
        self.forget_voice_tail()
        if callbacks:
            self._voice_tail = (sent_at, frozenset(self._delivery_ids(callbacks)))
            self._voice_tail_idle_since = None
            # response.done and voice_play_end look at the queue as well, but
            # neither is certain to arrive.
            self._wake_voice_tail()

    def forget_voice_tail(self) -> None:
        """Leave whatever is still queued to the ordinary wake-ups."""
        self._voice_tail = None
        timer, self._voice_tail_timer = self._voice_tail_timer, None
        if timer is not None:
            timer.cancel()

    def ahead_of_voice_tail(self, extras: list) -> list:
        """The mirrors a new session may carry: what came after the tail waits behind it."""
        return list(takewhile(lambda extra: not self.is_voice_tail(extra), extras))

    def is_voice_tail(self, extra: Any) -> bool:
        """Whether this mirror belongs to a cue the next voice inject will carry."""
        return (
            self._voice_tail is not None and isinstance(extra, dict)
            and extra.get("_callback_delivery_id") in self._voice_tail[1]
        )

    def _wake_voice_tail(self, delay: float | None = None) -> None:
        # One timer however many events find her busy: each would otherwise
        # start a retry chain of its own.
        if self._voice_tail_timer is not None:
            return
        host = self._host
        if delay is None:
            delay = max(0.5, host.proactive_manager.min_gap_s)

        def wake() -> None:
            self._voice_tail_timer = None
            self.wake()

        self._voice_tail_timer = asyncio.get_running_loop().call_later(delay, wake)

    def _voice_tail_must_wait(self) -> bool:
        """Whether the part before the tail has yet to be heard to its end."""
        from . import proactive as bridge

        if self._voice_tail is None:
            return False
        host = self._host
        sent_at = self._voice_tail[0]
        now = bridge.time.monotonic()
        if self._voice_tail_idle_since is None:
            self._voice_tail_idle_since = now
        idle = now - self._voice_tail_idle_since
        # The caller has checked that nothing plays now. Without a start since
        # the inject, its audio is still on the way: response.done comes before
        # that whenever a separate TTS voices the reply. While that TTS says it
        # owes audio, wait as long as a text turn does.
        if (
            getattr(host, "_voice_playback_started_ts", 0.0) <= sent_at
            and idle < _VOICE_TAIL_AUDIO_WAIT_S
        ) or (host._is_tts_generating() and idle < host._VOICE_PLAYBACK_STALE_S):
            self._wake_voice_tail()
            return True
        gap = host.proactive_manager.gap_remaining_s
        if gap > 0:
            self._wake_voice_tail(gap)
            return True
        return False

    def _output_blocked(self, *, text_snapshot: list | None = None) -> bool:
        """Keep callbacks queued while ordinary output is muted."""
        from . import proactive as bridge

        host = self._host
        silent = host.is_goodbye_silent()
        takeover = host._takeover_active or (
            self._takeover_wait is not None and getattr(host, "_callback_hold_token", None) is not None
        )
        if not silent and not takeover:
            return False
        if text_snapshot is not None:
            # The text claim checked out these cues. Restore the whole batch
            # before collecting wake IDs or committing cards for silence.
            overflow = getattr(host, "_proactive_turn_overflow", None)
            if overflow:
                text_snapshot.extend(overflow)
                host._proactive_turn_overflow = []
            # The sweep at voice start cannot see a topic hook checked out here.
            host._retract_unavailable_topic_hook_snapshots(text_snapshot)
            survivors = self._current_callbacks(text_snapshot)
            if overflow or has_split_tail(survivors):
                # As after a failed split turn: ahead of what arrived meanwhile.
                host.pending_agent_callbacks[:0] = survivors
            else:
                host.pending_agent_callbacks.extend(survivors)
            text_snapshot.clear()
            host.proactive_manager.release_inflight_noop()
        if silent:
            bridge.ProactiveMixin._schedule_callback_task_outcome_commit(
                host, host.pending_agent_callbacks, mode="standalone"
            )
            logger.info(
                "[%s] trigger_agent_callbacks deferred: goodbye silent, keeping %d callback(s)",
                host.lanlan_name, len(host.pending_agent_callbacks),
            )
        else:
            # These cues already left the pacing manager before takeover.
            # The controller's inbox handoff cannot re-submit them.
            # Retain only stable enqueue IDs, never callback image payloads.
            waiting = self._delivery_ids(self._active_proactive_callbacks())
            if waiting:
                self._takeover_wait = (asyncio.get_running_loop(), waiting)
            logger.info(
                "[%s] trigger_agent_callbacks deferred: session takeover active, keeping %d callback(s) for next attempt",
                host.lanlan_name, len(host.pending_agent_callbacks),
            )
        return True

    def resume_after_takeover(self) -> None:
        """Post a single wake to the loop where delivery was interrupted."""
        if self._takeover_wait is None:
            return
        loop, _ = self._takeover_wait
        try:
            loop.call_soon_threadsafe(self._resume_if_released)
        except RuntimeError:
            # The delivery loop was closed during session teardown.
            self._takeover_wait = None

    def _resume_if_released(self) -> None:
        host = self._host
        if (
            self._takeover_wait is None
            or self._text_claimed
            or host._takeover_active
            or getattr(host, "_callback_hold_token", None) is not None
        ):
            return
        _, waiting = self._takeover_wait
        self._takeover_wait = None
        if host.is_goodbye_silent():
            return
        active = self._active_proactive_callbacks()
        if not waiting.isdisjoint(self._delivery_ids(active)):
            # The normal trigger rechecks expiry, ownership and playback after
            # the gap. No timer runs while a controller holds the session.
            self.schedule_retry(active, host.proactive_manager.min_gap_s)

    async def _deliver_voice_callbacks(self) -> bool:
        """Re-read the session and queue after waiting, then hold the lock through pruning."""
        from . import proactive as bridge

        host = self._host
        async with host._voice_proactive_inject_lock:
            voice_sess = host.session
            if not isinstance(voice_sess, bridge.OmniRealtimeClient) or self._output_blocked():
                return False
            # Re-filter inside the lock: a concurrent task may have already
            # injected+pruned these cbs while we waited on the lock.
            host._purge_undeliverable_callbacks()
            proactive_cbs = self._active_proactive_callbacks()
            if not proactive_cbs or self._defer_for_input(proactive_cbs):
                return False
            if getattr(voice_sess, "supports_callback_media", True) is False:
                # Keep each unsupported image and its text together for a
                # capable session. Retrying the same transport cannot help.
                plain = [cb for cb in proactive_cbs if not cb.get("media_images")]
                if len(plain) != len(proactive_cbs):
                    logger.info(
                        "[%s] callback_media_unsupported: retained %d paired notification(s)",
                        host.lanlan_name, len(proactive_cbs) - len(plain),
                    )
                    proactive_cbs = plain
                    if not proactive_cbs:
                        host.proactive_manager.release_inflight_noop()
                        return False
            if self._voice_tail is not None and self._voice_tail[1].isdisjoint(self._delivery_ids(proactive_cbs)):
                # The rest expired, was withdrawn or replaced. Other notices do
                # not wait for the part before it.
                self.forget_voice_tail()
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
                - bridge.time.time()
            )
            if (
                host.state.phase is not bridge.ProactivePhase.IDLE
                or voice_sess.is_active_response()
                or getattr(voice_sess, "_proactive_inject_awaiting_outcome", False)
                or host._is_voice_playing()
                or recent_activity_remaining > 0.0
            ):
                logger.debug(
                    "[%s] trigger_agent_callbacks: voice session busy (phase=%s, active_response=%s, playback=%s); deferring proactive (n=%d)",
                    host.lanlan_name,
                    host.state.phase.value,
                    voice_sess.is_active_response(),
                    host._voice_playback_active,
                    len(proactive_cbs),
                )
                if self._voice_tail is not None:
                    # The wait for its audio starts once the reply is complete.
                    self._voice_tail_idle_since = None
                if recent_activity_remaining > 0.0:
                    # Recent PCM can arrive without ever producing
                    # response.done / voice_play_end (noise, partial ASR,
                    # cancelled turn). The callback has already left the
                    # pacing manager, so arm its own wake-up at the exact
                    # activity-window boundary instead of waiting forever.
                    self.schedule_retry(proactive_cbs, recent_activity_remaining)
                elif self._voice_tail is not None:
                    self._wake_voice_tail()
                return False
            if self._voice_tail_must_wait():
                return False
            # From here this attempt decides what is left over.
            self.forget_voice_tail()

            return await VoiceCallbackAttempt(self, voice_sess, proactive_cbs).deliver()

    async def _claim_text_callbacks(self, callbacks_snapshot: list) -> bool:
        """Claim the text turn, leaving passive and newly arrived cues in place."""
        from . import proactive as bridge

        host = self._host
        # Atomic check-and-claim: SM rejects while other proactive work (router/greeting)
        # or AI user responses run; callbacks remain pending for later retry.
        claim_session = host.session if isinstance(host.session, bridge.OmniOfflineClient) else None
        if not await host.state.try_start_proactive(session=claim_session):
            logger.debug(
                "[%s] trigger_agent_callbacks: SM denied claim (phase=%s), re-queuing",
                host.lanlan_name, host.state.phase.value,
            )
            if self._tail_since is not None:
                # This was its only wake-up. Whoever holds the turn may not
                # look at the queue when done.
                self._retry_tail()
            return False

        # A takeover can end while we are still retracting a visible hint.
        # A retry in that window would be rejected by our own text claim.
        self._text_claimed = True
        try:
            return await self._deliver_claimed_text(callbacks_snapshot)
        finally:
            self._text_claimed = False
            self._resume_if_released()

    async def _deliver_claimed_text(self, callbacks_snapshot: list) -> bool:
        from . import proactive as bridge

        host = self._host
        callbacks_snapshot = host.filter_deliverable_callbacks(callbacks_snapshot)
        # Checked again right before a session could be opened: it may have closed,
        # or the ordinary notice may be gone, since the wake-up.
        leftovers = _woken_internally.get() and host.session is None and self.only_split_tail(callbacks_snapshot)
        if not callbacks_snapshot or leftovers or self._output_blocked():
            await host.state.fire(bridge.SessionEvent.PROACTIVE_DONE)
            host.proactive_manager.release_inflight_noop()
            return False

        # The claim yielded. Remove by identity so newly arrived callbacks
        # survive both successful delivery and restoration after failure.
        snapshot_ids = {id(cb) for cb in callbacks_snapshot}
        host.pending_agent_callbacks = [
            cb for cb in host.pending_agent_callbacks
            if id(cb) not in snapshot_ids
        ]

        delivered = False
        # What one turn cannot carry, parked by _fit_text_turn. It is
        # re-queued in the finally below rather than at the split, so it lands
        # AFTER the exception path restores callbacks_snapshot and the queue
        # keeps the order the cues arrived in.
        host._proactive_turn_overflow = []
        resuming_tail = has_split_tail(callbacks_snapshot)
        self._tail_since = None
        self._not_asked = False
        try:
            auto_start = not isinstance(host.session, bridge.OmniOfflineClient)
            if auto_start:
                ws = host.websocket
                if ws and hasattr(ws, 'client_state') and ws.client_state == ws.client_state.CONNECTED:
                    try:
                        await host.start_session(ws, new=False, input_mode='text')
                    except Exception as e:
                        logger.warning("[%s] trigger_agent_callbacks: auto start_session failed: %s", host.lanlan_name, type(e).__name__)
                if self._output_blocked(text_snapshot=callbacks_snapshot):
                    return False
            if isinstance(host.session, bridge.OmniOfflineClient):
                delivered = await host._deliver_agent_callbacks_text(callbacks_snapshot)
                if auto_start and delivered:
                    logger.debug("[%s] trigger_agent_callbacks: auto text session delivered", host.lanlan_name)
            else:
                logger.debug("[%s] trigger_agent_callbacks: no websocket/session, re-queueing for later", host.lanlan_name)
                host.pending_agent_callbacks.extend(callbacks_snapshot)
                callbacks_snapshot[:] = []
        except (bridge.asyncio.CancelledError, Exception) as e:
            logger.warning("[%s] trigger_agent_callbacks error: %s", host.lanlan_name, type(e).__name__)
            self._requeue_text_callbacks(callbacks_snapshot)
            if isinstance(e, bridge.asyncio.CancelledError) and not host._consume_start_retirement_cancellation(e):
                raise
        finally:
            # Runs after the except-path restore above, so the deferred tail
            # lands behind the prefix it was split from, if that went back too.
            # Both are older than what arrived meanwhile: a steady stream of
            # new cues must not keep pushing them back.
            _overflow = getattr(host, "_proactive_turn_overflow", None) or []
            _restored = self._requeue_text_tail(_overflow, snapshot_ids, resuming=resuming_tail)
            host._proactive_turn_overflow = []
            # A prefix that went back to the queue brings its own wake-up or
            # waits for the next event. The tail waits with it: a retry here
            # would ask a failing provider again every few seconds. Losing the
            # turn is no failure, and the user's turn may end without a reply
            # that would look at the queue. Neither is a prompt held back here
            # because one of its cues was withdrawn: nobody was asked.
            if _restored:
                _wake_tail = (bool(_overflow) or resuming_tail) and (
                    self._not_asked or host.state.is_proactive_preempted()
                )
            else:
                _wake_tail = bool(_overflow)
            # Closed meanwhile: do not open a session just for the leftovers.
            _wake_tail = _wake_tail and host.session is not None
            if _wake_tail:
                self._tail_since = bridge.time.monotonic()
            await host.state.fire(bridge.SessionEvent.PROACTIVE_DONE)
            if _wake_tail:
                # Nothing else re-drives a deferred tail on the TEXT path: the
                # manager's queue is already empty and, unlike voice, no
                # response.done / voice_play_end arrives to re-fire trigger. So
                # the ninth cue of a nine-image batch would sit until some
                # unrelated event happened along. Armed AFTER PROACTIVE_DONE so
                # the retry is not denied by our own still-held claim (Codex P2).
                self._arm_tail(host.proactive_manager.min_gap_s)
        if delivered:
            for cb in callbacks_snapshot:
                bridge.resolve_callback_delivery_ack(cb, True)
        return delivered

    def _defer_text(self, snapshot: list, *, before_output: bool = False) -> None:
        """Restore only live cues without resolving an owed delivery as failed."""
        host = self._host
        if self._output_blocked(text_snapshot=snapshot):
            return  # Takeover owns the wake, silence waits for ordinary input.
        survivors = self._current_callbacks(snapshot)
        host.pending_agent_callbacks.extend(survivors)
        parked = getattr(host, "_proactive_turn_overflow", None) or []
        snapshot.clear()
        if before_output:
            host.proactive_manager.release_inflight_noop()
        # The user took over before anything was said, so the rest is owed again.
        self._not_asked = True
        if survivors:
            self.schedule_retry(survivors + parked, max(0.5, host.proactive_manager.min_gap_s))

    async def _stop_if_preempted(
        self, callbacks_snapshot: list, proactive_sid: str, *, stage: str, cancel_hint: bool = False,
    ) -> bool:
        """A topic hint write can yield the turn to the user, even when no cue expired."""
        host = self._host
        async with host.lock:
            preempted = host.state.is_proactive_preempted() or host.current_speech_id != proactive_sid
        if not preempted:
            if not self._output_blocked(text_snapshot=callbacks_snapshot):
                return False
            if cancel_hint:
                await host.send_cancel_topic_hint(turn_id=proactive_sid)
            return True
        logger.info("[%s] trigger_agent_callbacks: preempted %s, re-queueing", host.lanlan_name, stage)
        if cancel_hint:
            await host.send_cancel_topic_hint(turn_id=proactive_sid)
        if self._output_blocked(text_snapshot=callbacks_snapshot):
            return True
        host.pending_agent_callbacks.extend(callbacks_snapshot)
        callbacks_snapshot.clear()
        host.proactive_manager.release_inflight_noop()
        self._not_asked = True
        return True

    def _render_text_batch(self, callbacks: list, *, truncate: bool = True) -> tuple[Any, str]:
        """Return the tools a text turn on exactly this batch may use, and its prompt."""
        from . import proactive as bridge

        host = self._host
        # Preserve the full language code until callback rendering.
        _lang = bridge.normalize_language_code(host.user_language, format='full')
        tool_scope = bridge.push_scope(callbacks, getattr(host, "tool_registry", None))
        return tool_scope, bridge._build_callback_instruction(
            callbacks,
            lang=_lang,
            character_name=host.lanlan_name,
            master_name=host.master_name,
            passive=False,
            spoken=bridge.ProactiveMixin._is_spoken_callback_delivery(host),
            tool_scope=tool_scope.kind,
            truncate=truncate,
        )

    def _fit_text_turn(self, callbacks: list) -> list:
        """Keep the oldest cues one turn can carry whole and park the rest.

        Only what is kept gets acknowledged. Whatever the prompt's own limit cut
        off afterwards would count as delivered without her ever seeing it.
        """
        from . import proactive as bridge

        host = self._host
        taken, over_images = bridge.split_callbacks_by_image_budget(callbacks)
        taken, over_text = split_callbacks_by_instruction_budget(
            taken, lambda batch, truncate: self._render_text_batch(batch, truncate=truncate)[1],
        )
        overflow = over_text + over_images
        if overflow:
            mark_split_tail(overflow)
            # Restored after the prefix on failure, preserving FIFO order.
            host._proactive_turn_overflow = overflow + (getattr(host, "_proactive_turn_overflow", None) or [])
            logger.info(
                "[%s] proactive turn budget: delivering %d cb(s), deferring %d (text) + %d (images) to the next turn",
                host.lanlan_name, len(taken), len(over_text), len(over_images),
            )
        return taken

    async def _deliver_agent_callbacks_text(self, callbacks_snapshot: list) -> bool:
        """Hold the proactive write lock from speech-id claim through text publication."""
        from . import proactive as bridge

        host = self._host
        async with host._proactive_write_lock:
            async with host.lock:
                if self._output_blocked(text_snapshot=callbacks_snapshot):
                    return False
                # A checked-out snapshot is invisible to queue sweeps. Recheck
                # topic eligibility and coalescing before claiming the speech id.
                if host._retract_unavailable_topic_hook_snapshots(callbacks_snapshot):
                    logger.info("[%s] trigger_agent_callbacks: topic hook dropped before claim — delivery gate closed mid-delivery", host.lanlan_name)
                active_callbacks = self._current_callbacks(callbacks_snapshot)
                if not active_callbacks:
                    logger.info("[%s] trigger_agent_callbacks: text proactive callbacks retracted before prompt", host.lanlan_name)
                    host.proactive_manager.release_inflight_noop()
                    return False
                callbacks_snapshot[:] = active_callbacks
                # The user's speech id and the preempt flag change under this same lock.
                if host.state.is_proactive_preempted():
                    logger.info("[%s] trigger_agent_callbacks: preempted before sid claim, skipping", host.lanlan_name)
                    host.pending_agent_callbacks.extend(active_callbacks)
                    return False
                # A turn she starts herself: the toolkit refuses calls from it.
                proactive_sid = bridge.rotate_manager_speech_id(
                    host, str(bridge.uuid4()), assistant_initiated=True
                )
            await host.state.fire(bridge.SessionEvent.PROACTIVE_CLAIM, sid=proactive_sid)
            await host.state.fire(bridge.SessionEvent.PROACTIVE_PHASE2)
            logger.debug("[%s] trigger_agent_callbacks: text session ready, calling prompt_ephemeral", host.lanlan_name)
            # Refresh length limits, potentially changed during conversation.
            if hasattr(host.session, 'update_max_response_length'):
                host.session.update_max_response_length(host._get_text_guard_max_length())
            # Both state transitions can yield. Validate the exact cues again
            # before sending the topic hint or prompting the model.
            if host._retract_unavailable_topic_hook_snapshots(active_callbacks):
                logger.info("[%s] trigger_agent_callbacks: topic hook dropped at prompt — delivery gate closed mid-delivery", host.lanlan_name)
            active_callbacks = self._current_callbacks(active_callbacks)
            callbacks_snapshot[:] = active_callbacks
            if not active_callbacks:
                logger.info("[%s] trigger_agent_callbacks: text proactive callbacks retracted before prompt", host.lanlan_name)
                # Free the inflight slot — text_start/text_end below won't run.
                host.proactive_manager.release_inflight_noop()
                return False
            if await self._stop_if_preempted(callbacks_snapshot, proactive_sid, stage="before prompt"):
                return False
            # An opener is optional. A queued follow-up may need tools to
            # finish the user's request. Keep its prompt and receipt separate,
            # handing the report back to TopicHookPool before showing a teaser.
            reports = [cb for cb in active_callbacks if bridge.ProactiveMixin._needs_separate_opener(cb)]
            speech_only = bool(reports) and len(reports) == len(active_callbacks)
            if reports and not speech_only:
                host._retract_topic_hook_snapshots(reports)
                active_callbacks = host.filter_deliverable_callbacks(active_callbacks)
                callbacks_snapshot[:] = active_callbacks
            # Retract a visible teaser if the opener fails, expires, or loses the turn.
            topic_hint_sent = False
            if any(
                isinstance(cb, dict) and cb.get("channel") == "topic_hook"
                for cb in active_callbacks
            ):
                if bridge.ProactiveDeliveryCoordinator.for_manager(host).callback_input_busy(active_callbacks):
                    self._defer_text(callbacks_snapshot, before_output=True)
                    return False
                topic_hint_sent = await host.send_topic_hint(turn_id=proactive_sid)
                if await self._stop_if_preempted(
                    callbacks_snapshot, proactive_sid, stage="during topic hint send", cancel_hint=topic_hint_sent,
                ):
                    return False

            # The selected source can change during the teaser write. Use the
            # existing release predicate and claim-aware rejection before the
            # prompt, so a rejected opener also retracts its visible teaser.
            host._retract_unavailable_topic_hook_snapshots(active_callbacks)
            active_callbacks = host.filter_deliverable_callbacks(
                active_callbacks
            )
            # Split before checking the teaser: a topic hook can be deferred
            # to the next turn's budget even if it remains otherwise eligible.
            active_callbacks = self._fit_text_turn(active_callbacks)
            callbacks_snapshot[:] = active_callbacks
            if topic_hint_sent and not any(
                isinstance(cb, dict) and cb.get("channel") == "topic_hook"
                for cb in active_callbacks
            ):
                await host.send_cancel_topic_hint(turn_id=proactive_sid)
                topic_hint_sent = False
                # No topic hook survived the split. The cancellation write
                # still yielded, so recheck expiry for the other callbacks.
                # Fewer callbacks can get another header, so fit them again.
                active_callbacks = self._fit_text_turn(
                    host.filter_deliverable_callbacks(active_callbacks)
                )
                callbacks_snapshot[:] = active_callbacks
                if await self._stop_if_preempted(
                    callbacks_snapshot, proactive_sid, stage="during topic hint cancel",
                ):
                    return False
            if not active_callbacks:
                if topic_hint_sent:
                    await host.send_cancel_topic_hint(turn_id=proactive_sid)
                host.proactive_manager.release_inflight_noop()
                return False
            return await self._prompt_text_callbacks(
                callbacks_snapshot, active_callbacks, proactive_sid,
                speech_only=speech_only, topic_hint_sent=topic_hint_sent,
            )

    def _emit_text_boundary(self, event: str) -> None:
        host = self._host
        try:
            host.lifecycle_bus.emit(event)
        except Exception:
            # Pacing observers must never interrupt delivery or its cleanup.
            logger.debug("[%s] lifecycle_bus emit(%s) failed", host.lanlan_name, event)

    @contextmanager
    def _text_output(self, active_callbacks: list, proactive_sid: str) -> Iterator[None]:
        """Scope turn metadata and signal the pacing manager even on setup failure."""
        from . import proactive as bridge
        from main_logic.omni_offline_client._lifecycle import _ephemeral_published_text_chunks

        host = self._host
        origin = bridge.ProactiveMixin._callback_reply_origin(active_callbacks)
        _callback_published_chunks: list[str] = []
        _has_real_callback = any(
            isinstance(cb, dict) and cb.get("channel") != "topic_hook"
            for cb in active_callbacks
        )
        _sid_token = bridge._proactive_expected_sid.set(proactive_sid)
        _eng_token = bridge._proactive_expected_engagement.set(
            getattr(host, "last_user_engagement_time", None)
        )
        _kind_token = bridge._proactive_turn_end_kind.set(
            "agent_callback" if _has_real_callback else None
        )
        _pub_token = bridge._proactive_published_text_chunks.set(_callback_published_chunks)
        _eph_pub_token = _ephemeral_published_text_chunks.set(_callback_published_chunks)
        _origin_token = bridge.conversation_reply_origin.set(origin)
        try:
            self._emit_text_boundary("text_start")
            yield
        finally:
            bridge.conversation_reply_origin.reset(_origin_token)
            _ephemeral_published_text_chunks.reset(_eph_pub_token)
            bridge._proactive_published_text_chunks.reset(_pub_token)
            bridge._proactive_turn_end_kind.reset(_kind_token)
            bridge._proactive_expected_engagement.reset(_eng_token)
            bridge._proactive_expected_sid.reset(_sid_token)
            self._emit_text_boundary("text_end")

    async def _prompt_text_callbacks(
        self, callbacks_snapshot: list, active_callbacks: list, proactive_sid: str, *,
        speech_only: bool, topic_hint_sent: bool,
    ) -> bool:
        """Commit the exact prompted batch before a later cancellation can retry it."""
        from . import proactive as bridge

        host = self._host
        # Send the callback's images explicitly, keeping user screen/camera
        # staging intact. Failed attempts can collect the same images again.
        _proactive_images: list = []
        for _cb in active_callbacks:
            if isinstance(_cb, dict):
                _proactive_images.extend(_cb.get("media_images") or [])
        tool_scope, instruction = self._render_text_batch(active_callbacks)
        coordinator = bridge.ProactiveDeliveryCoordinator.for_manager(host)
        action = coordinator.callback_attempt(active_callbacks)
        if action is not None and (coordinator.callback_input_busy(active_callbacks) or not action.claim()):
            if topic_hint_sent:
                await host.send_cancel_topic_hint(turn_id=proactive_sid)
            self._defer_text(callbacks_snapshot, before_output=True)
            return False
        ack_resolved = False
        # Whether visible text came out. A callback whose tool call ran
        # with nothing said is still delivered (its side effect happened),
        # but nothing fills the topic teaser then.
        text_committed = False
        text_outcome_gen = bridge.ProactiveMixin._get_task_outcome_generation(host)

        def _mark_text_committed(_text: str) -> None:
            nonlocal text_committed
            text_committed = True

        def _resolve_text_delivery_ack(delivered: bool) -> None:
            nonlocal ack_resolved
            if ack_resolved:
                return
            ack_resolved = True
            for cb in active_callbacks:
                bridge.resolve_callback_delivery_ack(cb, delivered)
            if delivered:
                # Publish the commit before prompt_ephemeral's remaining
                # awaits: cancellation must not restore this batch.
                self._drop_paired_extras(self._delivery_ids(active_callbacks))
                callbacks_snapshot[:] = []

        from main_logic.toolkit.turn_check import bind_grant

        deferred = False

        def _can_speak() -> bool:
            nonlocal deferred
            if action is not None and (
                host._takeover_active or host.is_goodbye_silent() or not action.can_speak()
            ):
                deferred = True
            return not deferred

        def _before_request() -> bool:
            admitted = _still_current()
            self._not_asked = not admitted
            return admitted

        def _still_current() -> bool:
            nonlocal deferred
            if not _can_speak():
                return False
            if speech_only:
                host._retract_unavailable_topic_hook_snapshots(active_callbacks)
                if action is None:
                    return all(not cb.get(bridge.DELIVERY_RETRACTED_KEY) for cb in active_callbacks)
            # A rendered prompt cannot drop a single stale member. Recheck
            # before each attempt, never between rounds after a tool ran.
            if len(self._current_callbacks(active_callbacks)) != len(active_callbacks):
                deferred = action is not None
                return False
            return True

        delivered = False
        with self._text_output(active_callbacks, proactive_sid):
            try:
                if action is not None:
                    host._proactive_publish_guard = (proactive_sid, _can_speak)
                if not speech_only:
                    bind_grant(host, active_callbacks, proactive_sid, instruction=instruction)
                delivered = await host.session.prompt_ephemeral(
                    instruction,
                    images=_proactive_images or None,
                    on_committed=lambda: _resolve_text_delivery_ack(True),
                    on_committed_text=_mark_text_committed,
                    **({"allow_tools": False} if speech_only else {}),
                    **({
                        "may_call": tool_scope.may_call,
                        "lookup_tools": tool_scope.lookups,
                    } if tool_scope.may_call is not None else {}),
                    **({"_before_request": _before_request}
                       if action is not None or speech_only or tool_scope.may_call is not None else {}),
                )
            except bridge.asyncio.CancelledError:
                # If prompt_ephemeral already acknowledged delivery before
                # cancellation (e.g. session retirement after partial output),
                # callbacks_snapshot has been cleared so the outer handler
                # will not requeue them. Schedule generation-checked card
                # finalization synchronously without awaiting so cancellation
                # propagates immediately.
                if (
                    ack_resolved
                    and bridge.ProactiveMixin._get_task_outcome_generation(host)
                    == text_outcome_gen
                ):
                    delivered_ids = self._delivery_ids(active_callbacks)
                    if delivered_ids and hasattr(host, "pending_extra_replies"):
                        self._drop_paired_extras(delivered_ids)
                    bridge.ProactiveMixin._schedule_callback_task_outcome_commit(
                        host,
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
                        host.lanlan_name,
                        type(exc).__name__,
                    )
                    delivered = True
                else:
                    # Opener errored before any committed output — retract the
                    # teaser so the frontend doesn't keep an orphan bubble, and
                    # commit staged companion cards standalone while preserving
                    # model callback retry in the outer handler.
                    if topic_hint_sent:
                        await host.send_cancel_topic_hint(turn_id=proactive_sid)
                    await host._acommit_callbacks_task_outcomes(
                        active_callbacks,
                        mode="standalone",
                        expected_generation=text_outcome_gen,
                    )
                    raise
            finally:
                if action is not None:
                    host._proactive_publish_guard = None
                    action.finish("done" if delivered or ack_resolved else "failed")
        logger.debug("[%s] trigger_agent_callbacks: prompt_ephemeral delivered=%s", host.lanlan_name, delivered)
        if delivered or ack_resolved:
            _resolve_text_delivery_ack(True)
            if text_committed:
                await host._acommit_callbacks_task_outcomes(
                    active_callbacks,
                    mode="attach",
                    turn_id=proactive_sid,
                    expected_generation=text_outcome_gen,
                )
            else:
                await host._acommit_callbacks_task_outcomes(
                    active_callbacks,
                    mode="standalone",
                    expected_generation=text_outcome_gen,
                )
            if topic_hint_sent and not text_committed:
                await host.send_cancel_topic_hint(turn_id=proactive_sid)
            delivered_ids = self._delivery_ids(active_callbacks)
            if delivered_ids:
                self._drop_paired_extras(delivered_ids)
            return True
        else:
            if not deferred:
                _resolve_text_delivery_ack(False)
            await host._acommit_callbacks_task_outcomes(
                active_callbacks,
                mode="standalone",
                expected_generation=text_outcome_gen,
            )
            # No committed output — retract the teaser so it can't dangle
            # while the callback is requeued for a later retry (which will
            # send its own fresh teaser).
            if topic_hint_sent:
                await host.send_cancel_topic_hint(turn_id=proactive_sid)
            if deferred:
                self._defer_text(callbacks_snapshot)
            else:
                self._requeue_text_callbacks(active_callbacks)
            return False
