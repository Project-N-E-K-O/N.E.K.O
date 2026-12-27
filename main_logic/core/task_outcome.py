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
"""Composed companion-card (``task_outcome``) lifecycle coordinator.

Owns conversation-generation invalidation, companion-card staging and commit
WebSocket framing, single-flight reconnect retry flushing, and deferred
voice-reply attach waiters outside ``LLMSessionManager``'s mixin state bag.
Dependencies on the owning session manager are injected explicitly through
:class:`TaskOutcomeHost`.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Coroutine, Iterable, Optional, Protocol

from config.ws_events import WsEventType

from ._shared import logger
from .callback_render import _VOICE_OUTCOME_ATTACH_WAIT_S, ws_supports_capability

_MAX_TRACKED_CALLBACKS = 64
_MAX_PENDING_COMMITS = 32


class TaskOutcomeHost(Protocol):
    """Explicit host dependencies required by :class:`TaskOutcomeCoordinator`."""

    def get_websocket(self) -> Any:
        """Return the currently attached display-plane WebSocket, or None."""

    def get_character_name(self) -> str:
        """Return the character name for structured diagnostics."""

    def can_fire_task(self) -> bool:
        """Return True when the host supplies a managed background task spawner."""

    def fire_task(self, coro: Coroutine[Any, Any, Any]) -> Any:
        """Schedule ``coro`` on the host's managed background task set."""

    def iter_queued_callbacks(self) -> Iterable[dict[str, Any]]:
        """Yield callback dicts currently waiting in live queues."""

    def iter_pending_extra_replies(self) -> Iterable[dict[str, Any]]:
        """Yield pending voice hot-swap extra reply dicts."""

    def get_running_loop(self) -> asyncio.AbstractEventLoop:
        """Return the active asyncio event loop (raises RuntimeError if none)."""

    def get_voice_attach_wait_s(self) -> float:
        """Return the timeout in seconds before a deferred voice attach degrades."""


class ManagerTaskOutcomeHost:
    """Adapter bridging an ``LLMSessionManager`` or ``ProactiveMixin`` host."""

    def __init__(
        self,
        manager: Any,
        *,
        default_owner_cls: type[Any] | None = None,
        get_running_loop: Callable[[], asyncio.AbstractEventLoop] | None = None,
        get_voice_attach_wait_s: Callable[[], float] | None = None,
    ) -> None:
        self._manager = manager
        self._default_owner_cls = default_owner_cls
        self._get_running_loop = get_running_loop or asyncio.get_running_loop
        self._get_voice_attach_wait_s = get_voice_attach_wait_s or (
            lambda: float(_VOICE_OUTCOME_ATTACH_WAIT_S)
        )

    def get_websocket(self) -> Any:
        """Return the manager's current display-plane WebSocket."""
        return getattr(self._manager, "websocket", None)

    def get_character_name(self) -> str:
        """Return the manager's character name."""
        return str(getattr(self._manager, "lanlan_name", "") or "")

    def can_fire_task(self) -> bool:
        """Return True when the manager exposes a callable ``_fire_task``."""
        return callable(getattr(self._manager, "_fire_task", None))

    def fire_task(self, coro: Coroutine[Any, Any, Any]) -> Any:
        """Dispatch ``coro`` through ``manager._fire_task``, ensuring ``_bg_tasks`` exists."""
        fire = getattr(self._manager, "_fire_task", None)
        if not callable(fire):
            coro.close()
            return None
        if not hasattr(self._manager, "_bg_tasks"):
            self._manager._bg_tasks = set()
        return fire(coro)

    def iter_queued_callbacks(self) -> Iterable[dict[str, Any]]:
        """Yield callbacks still waiting to be told, wherever they wait."""
        for cb in getattr(self._manager, "pending_agent_callbacks", None) or ():
            if isinstance(cb, dict):
                yield cb
        # The rest of a split text batch is out of the queue while its first part is told.
        for cb in getattr(self._manager, "_proactive_turn_overflow", None) or ():
            if isinstance(cb, dict):
                yield cb
        proactive_mgr = getattr(self._manager, "proactive_manager", None)
        for cue in getattr(proactive_mgr, "_queue", None) or ():
            cb = getattr(cue, "callback", None)
            if isinstance(cb, dict):
                yield cb

    def iter_pending_extra_replies(self) -> Iterable[dict[str, Any]]:
        """Yield pending extra reply entries from ``pending_extra_replies``."""
        for extra in getattr(self._manager, "pending_extra_replies", None) or ():
            if isinstance(extra, dict):
                yield extra

    def get_running_loop(self) -> asyncio.AbstractEventLoop:
        """Return the active event loop via the injected provider."""
        return self._get_running_loop()

    def get_voice_attach_wait_s(self) -> float:
        """Return the configured voice attach wait grace period in seconds."""
        return float(self._get_voice_attach_wait_s())

    def resolve_override(self, method_name: str) -> Callable[..., Any] | None:
        """Return an instance- or subclass-overridden method on the manager, if present."""
        mgr = self._manager
        mgr_dict = getattr(mgr, "__dict__", None)
        if isinstance(mgr_dict, dict) and method_name in mgr_dict:
            candidate = mgr_dict[method_name]
            if callable(candidate):
                return candidate
        if self._default_owner_cls is not None:
            owner_attr = getattr(self._default_owner_cls, method_name, None)
            cls_attr = getattr(type(mgr), method_name, None)
            expected_qualname = f"{self._default_owner_cls.__qualname__}.{method_name}"
            is_default_delegate = (
                cls_attr is owner_attr
                and getattr(cls_attr, "__module__", None) == self._default_owner_cls.__module__
                and getattr(cls_attr, "__qualname__", None) == expected_qualname
                and not hasattr(cls_attr, "__wrapped__")
            )
            if cls_attr is not None and not is_default_delegate:
                bound = getattr(mgr, method_name, None)
                if callable(bound):
                    return bound
        return None


def _ws_can_receive_task_outcome(ws: Any) -> bool:
    """Return True iff ``ws`` is connected and advertises ``task_outcome`` capability."""
    return bool(
        ws
        and hasattr(ws, "client_state")
        and ws.client_state == ws.client_state.CONNECTED
        and ws_supports_capability(ws, "task_outcome")
    )


class TaskOutcomeCoordinator:
    """Explicit collaborator owning the ``task_outcome`` companion-card lifecycle."""

    def __init__(self, host: TaskOutcomeHost) -> None:
        self._host = host
        self.generation: int = 0
        # Compact, confirmed card notices only, never the callback or its media.
        self.duplex_cards: dict[str, dict] = {}
        self._card_sequence = 0
        self._committed_order: dict[str, int] = {}
        self._order_floor = 0
        self.tracked_callbacks: dict[str, dict[str, Any]] = {}
        self.pending_commits: dict[str, dict[str, Any]] = {}
        self.flushing_pending: bool = False
        self.flush_task: Any = None
        self.reflush_requested: bool = False
        self.pending_voice_attaches: list[dict[str, Any]] = []
        self.voice_reply_turn_seq: int = 0
        self.last_voice_reply_turn_id: str | None = None
        self.voice_user_input_seq: int = 0
        self._fallback_tasks: set[asyncio.Task[Any]] = set()

    @staticmethod
    def callback_has_task_outcome(cb: Any) -> bool:
        """Return True iff ``cb`` carries a valid ``task_outcome`` block and delivery id."""
        return (
            isinstance(cb, dict)
            and isinstance(cb.get("_task_outcome_block"), dict)
            and cb["_task_outcome_block"].get("type") == "task_outcome"
            and bool(str(cb.get("_callback_delivery_id") or "").strip())
        )

    @staticmethod
    def is_same_commission_card_replacement(old_cb: Any, new_cb: Any) -> bool:
        """Return True iff ``new_cb`` replaces ``old_cb`` for the same commission with a card."""
        if not (
            TaskOutcomeCoordinator.callback_has_task_outcome(old_cb)
            and TaskOutcomeCoordinator.callback_has_task_outcome(new_cb)
        ):
            return False
        old_tid = str(old_cb.get("task_id") or "").strip()
        new_tid = str(new_cb.get("task_id") or "").strip()
        return bool(old_tid and old_tid == new_tid)

    def _resolve_host_override(self, method_name: str) -> Callable[..., Any] | None:
        resolver = getattr(self._host, "resolve_override", None)
        if callable(resolver):
            return resolver(method_name)
        return None

    async def _call_flush_pending_commits(
        self, *, exclude_delivery_id: str | None = None
    ) -> int:
        override = self._resolve_host_override("flush_pending_task_outcome_commits")
        if override is not None:
            if exclude_delivery_id is None:
                return await override()
            return await override(exclude_delivery_id=exclude_delivery_id)
        return await self.flush_pending_commits(exclude_delivery_id=exclude_delivery_id)

    async def _call_stage_task_outcome(
        self,
        delivery_id: str,
        block: dict[str, Any],
        *,
        expected_generation: Optional[int] = None,
    ) -> bool:
        override = self._resolve_host_override("stage_task_outcome")
        if override is not None:
            if expected_generation is None:
                return await override(delivery_id, block)
            return await override(
                delivery_id,
                block,
                expected_generation=expected_generation,
            )
        return await self.stage_task_outcome(
            delivery_id,
            block,
            expected_generation=expected_generation,
        )

    async def _call_commit_task_outcome(
        self,
        delivery_id: str,
        *,
        mode: str,
        turn_id: str | None = None,
        block: dict[str, Any] | None = None,
        expected_generation: Optional[int] = None,
    ) -> bool:
        override = self._resolve_host_override("commit_task_outcome")
        if override is not None:
            kwargs: dict[str, Any] = {"mode": mode}
            if turn_id is not None:
                kwargs["turn_id"] = turn_id
            if block is not None:
                kwargs["block"] = block
            if expected_generation is not None:
                kwargs["expected_generation"] = expected_generation
            return await override(delivery_id, **kwargs)
        return await self.commit_task_outcome(
            delivery_id,
            mode=mode,
            turn_id=turn_id,
            block=block,
            expected_generation=expected_generation,
        )

    async def _call_commit_callback(
        self,
        cb: Any,
        *,
        mode: str,
        turn_id: str | None = None,
        expected_generation: int | None = None,
    ) -> bool:
        override = self._resolve_host_override("_acommit_callback_task_outcome")
        if override is not None:
            return await override(
                cb,
                mode=mode,
                turn_id=turn_id,
                expected_generation=expected_generation,
            )
        return await self.commit_callback(
            cb,
            mode=mode,
            turn_id=turn_id,
            expected_generation=expected_generation,
        )

    async def _call_commit_callbacks(
        self,
        callbacks: list[dict[str, Any]],
        *,
        mode: str,
        turn_id: str | None = None,
        expected_generation: int | None = None,
    ) -> None:
        override = self._resolve_host_override("_acommit_callbacks_task_outcomes")
        if override is not None:
            await override(
                callbacks,
                mode=mode,
                turn_id=turn_id,
                expected_generation=expected_generation,
            )
            return
        await self.commit_callbacks(
            callbacks,
            mode=mode,
            turn_id=turn_id,
            expected_generation=expected_generation,
        )

    def _call_invalidate_staged_for_reset(self) -> list[str]:
        override = self._resolve_host_override("invalidate_staged_task_outcomes_for_reset")
        if override is not None:
            return list(override())
        return self.invalidate_staged_for_reset()

    def get_generation(self) -> int:
        """Return the current conversation generation for companion-card invalidation."""
        return int(self.generation or 0)

    def bump_generation(self) -> int:
        """Increment conversation generation so delayed commits from cleared turns become no-ops."""
        new_gen = self.get_generation() + 1
        self.duplex_cards.clear()
        self._committed_order.clear()
        self._order_floor = 0
        self.generation = new_gen
        return new_gen

    def track_callback(self, cb: Any) -> None:
        """Track a staged or uncommitted ``task_outcome`` callback across queues and sinks."""
        if not self.callback_has_task_outcome(cb):
            return
        if cb.get("_task_outcome_committed"):
            return
        delivery_id = str(cb.get("_callback_delivery_id") or "").strip()
        # Tracking alone is not delivery. Keep a stable order across retries.
        if cb.get("_card_order_id") != delivery_id:
            self._card_sequence += 1
            cb["_card_order_id"] = delivery_id
            cb["_card_order"] = self._card_sequence
        cb.setdefault("_task_outcome_generation", self.get_generation())
        self.tracked_callbacks[delivery_id] = cb
        while len(self.tracked_callbacks) > _MAX_TRACKED_CALLBACKS:
            oldest_key = next(iter(self.tracked_callbacks))
            self.tracked_callbacks.pop(oldest_key, None)

    def _remember_duplex_card(self, cb):
        from main_logic.proactive_delivery import CALLBACK_EXPIRES_AT_KEY, DELIVERY_RETRACTED_KEY

        if cb.get("_task_outcome_superseded") or cb.get(DELIVERY_RETRACTED_KEY):
            return
        key = str(cb.get("task_id") or cb["_callback_delivery_id"])
        order = cb.get("_card_order")
        if cb.get("task_id") and isinstance(order, int):
            # The oldest write can finish after both tracking and the newer
            # summary have been consumed. Keep just the successful sequence
            # per task. If even that history rolls off, skip uncertain late
            # summaries rather than reintroducing an older outcome.
            if order <= max(self._order_floor, self._committed_order.get(key, 0)):
                return
            self._committed_order[key] = order
            if len(self._committed_order) > _MAX_TRACKED_CALLBACKS:
                oldest = min(self._committed_order, key=self._committed_order.get)
                self._order_floor = self._committed_order.pop(oldest)
        self.duplex_cards.pop(key, None)
        role = cb.get("_duplex_card_role")
        summary = cb.get("summary")
        if not role or not isinstance(summary, str) or not summary.strip():
            return
        self.duplex_cards[key] = {
            "role": role, "status": str(cb.get("status") or "")[:32],
            "summary": summary.strip() if len(summary) <= 1024 else "",
            CALLBACK_EXPIRES_AT_KEY: cb.get(CALLBACK_EXPIRES_AT_KEY),
        }
        while len(self.duplex_cards) > 8:
            self.duplex_cards.pop(next(iter(self.duplex_cards)))

    def untrack_delivery(self, delivery_id: str) -> None:
        """Remove a confirmed ``delivery_id`` from tracked and pending-retry tables."""
        clean_id = str(delivery_id or "").strip()
        if not clean_id:
            return
        self.tracked_callbacks.pop(clean_id, None)
        self.pending_commits.pop(clean_id, None)

    def remember_pending_commit(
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
        self.pending_commits[clean_id] = {
            "delivery_id": clean_id,
            "block": dict(block),
            "cb": cb,
            "generation": self.get_generation() if generation is None else generation,
        }
        while len(self.pending_commits) > _MAX_PENDING_COMMITS:
            oldest_key = next(iter(self.pending_commits))
            self.pending_commits.pop(oldest_key, None)

    def schedule_flush_pending_commits(self) -> bool:
        """Non-blockingly schedule a single-flight flush of buffered ``task_outcome`` commits.

        Triggered automatically whenever a ``task_outcome``-capable WebSocket is
        attached (including bare reconnects with no new turn or pending LLM
        callbacks), during session startup, and on LLM drain.
        """
        if not self.pending_commits:
            return False
        ws = self._host.get_websocket()
        if not _ws_can_receive_task_outcome(ws):
            return False
        if self.flushing_pending:
            self.reflush_requested = True
            return False
        existing = self.flush_task
        if (
            existing is not None
            and callable(getattr(existing, "done", None))
            and not existing.done()
        ):
            self.reflush_requested = True
            return False
        try:
            loop = self._host.get_running_loop()
        except RuntimeError:
            return False
        if self._host.can_fire_task():
            task = self._host.fire_task(self._call_flush_pending_commits())
        else:
            task = loop.create_task(self._call_flush_pending_commits())
            if callable(getattr(task, "add_done_callback", None)):
                self._fallback_tasks.add(task)
                task.add_done_callback(self._fallback_tasks.discard)
        if task is not None and callable(getattr(task, "done", None)):
            self.flush_task = task
        return True

    def maybe_schedule_flush_after_ws_switch(self, failed_ws: Any) -> bool:
        """Schedule a single-flight flush only when the host WS switched to a new capable socket."""
        cur_ws = self._host.get_websocket()
        if (
            cur_ws is not None
            and cur_ws is not failed_ws
            and ws_supports_capability(cur_ws, "task_outcome")
        ):
            return self.schedule_flush_pending_commits()
        return False

    async def flush_pending_commits(
        self, *, exclude_delivery_id: str | None = None
    ) -> int:
        """Retry standalone ``task_outcome`` commits buffered while WebSocket was offline."""
        if self.flushing_pending:
            return 0
        if not self.pending_commits:
            return 0
        ws = self._host.get_websocket()
        if not _ws_can_receive_task_outcome(ws):
            return 0
        self.flushing_pending = True
        flushed = 0
        try:
            for delivery_id, entry in list(self.pending_commits.items()):
                if exclude_delivery_id and delivery_id == exclude_delivery_id:
                    continue
                entry_gen = entry.get("generation")
                if entry_gen != self.get_generation():
                    if self.pending_commits.get(delivery_id) is entry:
                        self.pending_commits.pop(delivery_id, None)
                    continue
                cb = entry.get("cb")
                if isinstance(cb, dict):
                    if cb.get("_task_outcome_committed"):
                        if self.pending_commits.get(delivery_id) is entry:
                            self.pending_commits.pop(delivery_id, None)
                        continue
                    cb_gen = cb.get("_task_outcome_generation")
                    if isinstance(cb_gen, int) and cb_gen != entry_gen:
                        if self.pending_commits.get(delivery_id) is entry:
                            self.pending_commits.pop(delivery_id, None)
                        continue
                    if cb.get("_task_outcome_committing"):
                        continue
                    cb["_task_outcome_committing"] = True
                ws_before = self._host.get_websocket()
                try:
                    sent = await self._call_commit_task_outcome(
                        delivery_id,
                        mode="standalone",
                        block=entry["block"],
                        expected_generation=entry_gen if isinstance(entry_gen, int) else None,
                    )
                finally:
                    if isinstance(cb, dict):
                        cb["_task_outcome_committing"] = False
                if sent and self._host.get_websocket() is ws_before:
                    if self.pending_commits.get(delivery_id) is entry:
                        self.pending_commits.pop(delivery_id, None)
                    post_gen = self.get_generation()
                    if isinstance(cb, dict):
                        cb_gen_after = cb.get("_task_outcome_generation")
                        if cb_gen_after in (None, entry_gen) and post_gen == entry_gen:
                            cb["_task_outcome_committed"] = True
                            cb["_task_outcome_staged"] = False
                            self._remember_duplex_card(cb)
                            self.untrack_delivery(delivery_id)
                    elif post_gen == entry_gen:
                        self.untrack_delivery(delivery_id)
                    flushed += 1
                else:
                    # Stop early if WS dropped or switched mid-flush; retain
                    # the entry so the reconnect flush delivers it to the new
                    # socket (frontend deduplicates by delivery_id).
                    if sent and self._host.get_websocket() is not ws_before:
                        self.reflush_requested = True
                    break
        finally:
            self.flushing_pending = False
            try:
                cur_task = asyncio.current_task()
            except RuntimeError:
                cur_task = None
            if cur_task is not None and self.flush_task is cur_task:
                self.flush_task = None
            if self.reflush_requested:
                self.reflush_requested = False
                self.schedule_flush_pending_commits()
        return flushed

    async def stage_task_outcome(
        self,
        delivery_id: str,
        block: dict[str, Any],
        *,
        expected_generation: Optional[int] = None,
    ) -> bool:
        """Stage a ``task_outcome`` companion card on the connected chat WebSocket.

        Returns True only when ``task_outcome_stage`` was written to a connected
        WebSocket so callers can gate ``output_hint`` honestly. When
        ``expected_generation`` is supplied, the generation is re-checked after
        any pending-commit flush so a chat reset during the flush aborts before
        sending ``task_outcome_stage``.
        """
        clean_id = str(delivery_id or "").strip()
        if not clean_id or not isinstance(block, dict) or block.get("type") != "task_outcome":
            return False
        if (
            expected_generation is not None
            and self.get_generation() != expected_generation
        ):
            return False
        ws = self._host.get_websocket()
        if not _ws_can_receive_task_outcome(ws):
            return False
        if self.pending_commits:
            await self._call_flush_pending_commits(exclude_delivery_id=clean_id)
        if (
            expected_generation is not None
            and self.get_generation() != expected_generation
        ):
            return False
        cur_ws = self._host.get_websocket()
        if not _ws_can_receive_task_outcome(cur_ws):
            return False
        try:
            await cur_ws.send_json(
                WsEventType.TASK_OUTCOME_STAGE.frame(
                    delivery_id=clean_id,
                    block=dict(block),
                )
            )
            return True
        except Exception as exc:
            logger.warning(
                "[%s] stage_task_outcome WS send failed: %s",
                self._host.get_character_name(),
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
            and self.get_generation() != expected_generation
        ):
            return False
        payload: dict[str, Any] = WsEventType.TASK_OUTCOME_COMMIT.frame(
            delivery_id=clean_id,
            mode=effective_mode,
        )
        if effective_mode == "attach":
            payload["turn_id"] = clean_turn_id
            if isinstance(block, dict) and block.get("type") == "task_outcome":
                payload["block"] = dict(block)
        elif effective_mode == "standalone":
            if not isinstance(block, dict) or block.get("type") != "task_outcome":
                return False
            payload["block"] = dict(block)
        ws = self._host.get_websocket()
        if not _ws_can_receive_task_outcome(ws):
            return False
        if (
            effective_mode != "withdraw"
            and self.pending_commits
            and not self.flushing_pending
        ):
            await self._call_flush_pending_commits(exclude_delivery_id=clean_id)
        if (
            expected_generation is not None
            and effective_mode != "withdraw"
            and self.get_generation() != expected_generation
        ):
            return False
        cur_ws = self._host.get_websocket()
        if not _ws_can_receive_task_outcome(cur_ws):
            return False
        try:
            await cur_ws.send_json(payload)
            return True
        except Exception as exc:
            logger.warning(
                "[%s] commit_task_outcome WS send failed (mode=%s): %s",
                self._host.get_character_name(),
                effective_mode,
                exc,
            )
            return False

    async def commit_callback(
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
        if not self.callback_has_task_outcome(cb):
            return False
        block = cb.get("_task_outcome_block")
        delivery_id = str(cb.get("_callback_delivery_id") or "").strip()
        current_gen = self.get_generation()
        cb_gen = cb.get("_task_outcome_generation")
        if isinstance(cb_gen, int) and cb_gen != current_gen:
            cb["_task_outcome_committed"] = True
            cb["_task_outcome_staged"] = False
            self.untrack_delivery(delivery_id)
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
        failed_ws = self._host.get_websocket()
        buffered_for_retry = False
        try:
            if effective_mode == "withdraw":
                if not cb.get("_task_outcome_staged"):
                    cb["_task_outcome_committed"] = True
                    self.untrack_delivery(delivery_id)
                    return False
                sent = await self._call_commit_task_outcome(delivery_id, mode="withdraw")
                if sent:
                    cb["_task_outcome_staged"] = False
                    cb["_task_outcome_committed"] = True
                    self.untrack_delivery(delivery_id)
                return sent
            if effective_mode == "attach":
                clean_turn_id = str(turn_id or "").strip()
                if not clean_turn_id:
                    failed_ws = self._host.get_websocket()
                    sent = await self._call_commit_task_outcome(
                        delivery_id,
                        mode="standalone",
                        block=block,
                        expected_generation=current_gen,
                    )
                else:
                    staged_now = False
                    if not cb.get("_task_outcome_staged"):
                        failed_ws = self._host.get_websocket()
                        staged_now = await self._call_stage_task_outcome(
                            delivery_id,
                            block,
                            expected_generation=current_gen,
                        )
                        if staged_now:
                            cb["_task_outcome_staged"] = True
                    # Re-validate after awaiting stage_task_outcome: a chat clear
                    # or conversation reset during staging must never attach an
                    # old-generation card into the brand-new conversation.
                    post_stage_gen = self.get_generation()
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
                            await self._call_commit_task_outcome(delivery_id, mode="withdraw")
                        if (
                            isinstance(cb_gen_after_stage, int)
                            and cb_gen_after_stage != post_stage_gen
                        ):
                            cb["_task_outcome_committed"] = True
                            self.untrack_delivery(delivery_id)
                        return False
                    failed_ws = self._host.get_websocket()
                    sent = await self._call_commit_task_outcome(
                        delivery_id,
                        mode="attach",
                        turn_id=clean_turn_id,
                        block=block,
                        expected_generation=current_gen,
                    )
            else:
                failed_ws = self._host.get_websocket()
                sent = await self._call_commit_task_outcome(
                    delivery_id,
                    mode="standalone",
                    block=block,
                    expected_generation=current_gen,
                )
            ws_switched_mid_send = self._host.get_websocket() is not failed_ws
            if sent and not ws_switched_mid_send:
                post_commit_gen = self.get_generation()
                cb_gen_after_commit = cb.get("_task_outcome_generation")
                if (
                    cb_gen_after_commit in (None, current_gen)
                    and post_commit_gen == current_gen
                ):
                    cb["_task_outcome_committed"] = True
                    cb["_task_outcome_staged"] = False
                    self._remember_duplex_card(cb)
                    self.untrack_delivery(delivery_id)
            else:
                # Re-check generation after await: do not buffer a card whose
                # conversation was cleared while the send failed or while WS
                # switched to a new socket mid-send.
                if self.get_generation() == current_gen:
                    self.remember_pending_commit(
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
            post_cancel_gen = self.get_generation()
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
                self.remember_pending_commit(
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
                self.maybe_schedule_flush_after_ws_switch(failed_ws)

    async def commit_callbacks(
        self,
        callbacks: Iterable[dict[str, Any]] | None,
        *,
        mode: str,
        turn_id: str | None = None,
        expected_generation: int | None = None,
    ) -> None:
        """Commit staged ``task_outcome`` blocks for a batch of callbacks in order."""
        items = list(callbacks or ())
        for idx, cb in enumerate(items):
            try:
                await self._call_commit_callback(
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
                cur_gen = self.get_generation()
                if expected_generation is None or cur_gen == expected_generation:
                    for rem_cb in items[idx + 1 :]:
                        if not self.callback_has_task_outcome(rem_cb):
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
                        self.remember_pending_commit(
                            rem_id,
                            rem_block,
                            cb=rem_cb,
                            generation=cur_gen,
                        )
                raise

    def schedule_callback_commit(
        self,
        callbacks: Any,
        *,
        mode: str,
        turn_id: str | None = None,
        expected_generation: int | None = None,
    ) -> None:
        """Schedule non-blocking ``task_outcome_commit`` frames from synchronous hooks."""
        items = [callbacks] if isinstance(callbacks, dict) else list(callbacks or ())
        gen = self.get_generation() if expected_generation is None else expected_generation
        to_commit: list[dict[str, Any]] = []
        for cb in items:
            if not self.callback_has_task_outcome(cb):
                continue
            if cb.get("_task_outcome_committed") or cb.get("_task_outcome_committing"):
                continue
            self.track_callback(cb)
            to_commit.append(cb)
        if not to_commit:
            return
        try:
            self._host.get_running_loop()
        except RuntimeError:
            return
        if not self._host.can_fire_task():
            return

        async def _run_batch() -> None:
            await self._call_commit_callbacks(
                to_commit,
                mode=mode,
                turn_id=turn_id,
                expected_generation=gen,
            )

        self._host.fire_task(_run_batch())

    def cancel_pending_voice_attaches(self) -> None:
        """Cancel and discard all pending voice-response card attach waiters."""
        if not self.pending_voice_attaches:
            return
        entries = list(self.pending_voice_attaches)
        self.pending_voice_attaches.clear()
        for entry in entries:
            timer = entry.get("timer") if isinstance(entry, dict) else None
            if timer is not None and callable(getattr(timer, "cancel", None)):
                timer.cancel()

    def resolve_pending_voice_attaches(
        self,
        *,
        mode: str,
        turn_id: str | None = None,
    ) -> int:
        """Flush all pending voice-response card attach waiters for the current generation."""
        if not self.pending_voice_attaches:
            return 0
        entries = list(self.pending_voice_attaches)
        self.pending_voice_attaches.clear()
        cur_gen = self.get_generation()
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
                self.schedule_callback_commit(
                    batch,
                    mode=mode,
                    turn_id=turn_id,
                    expected_generation=entry_gen if isinstance(entry_gen, int) else cur_gen,
                )
                scheduled += 1
        return scheduled

    def note_voice_reply_turn_emitted(self, turn_id: str | None) -> None:
        """Record an emitted AI response turn id and attach any waiting voice outcome cards."""
        clean_tid = str(turn_id or "").strip()
        if not clean_tid:
            return
        self.voice_reply_turn_seq = int(self.voice_reply_turn_seq or 0) + 1
        self.last_voice_reply_turn_id = clean_tid
        self.resolve_pending_voice_attaches(
            mode="attach",
            turn_id=clean_tid,
        )

    def note_voice_user_input_interrupted(self) -> None:
        """Record a real user utterance and degrade pending voice outcome attaches to standalone."""
        self.voice_user_input_seq = int(self.voice_user_input_seq or 0) + 1
        self.resolve_pending_voice_attaches(mode="standalone")

    def note_voice_response_completed(self) -> None:
        """Degrade any still-waiting voice outcome attaches (e.g. audio-only reply) to standalone."""
        self.resolve_pending_voice_attaches(mode="standalone")

    def defer_voice_attach(
        self,
        batch: list[dict[str, Any]],
        *,
        generation: int,
    ) -> None:
        """Hold acknowledged voice outcome cards until the actual AI response turn id is emitted."""
        if not batch:
            return
        entry: dict[str, Any] = {
            "batch": list(batch),
            "generation": generation,
            "timer": None,
        }
        self.pending_voice_attaches.append(entry)
        try:
            loop = self._host.get_running_loop()
        except RuntimeError:
            if entry in self.pending_voice_attaches:
                self.pending_voice_attaches.remove(entry)
            self.schedule_callback_commit(
                entry["batch"],
                mode="standalone",
                expected_generation=generation,
            )
            return

        def _on_attach_wait_timeout(_entry: dict[str, Any] = entry) -> None:
            if _entry not in self.pending_voice_attaches:
                return
            self.pending_voice_attaches.remove(_entry)
            if self.get_generation() != generation:
                return
            self.schedule_callback_commit(
                _entry["batch"],
                mode="standalone",
                expected_generation=generation,
            )

        wait_s = max(0.0, float(self._host.get_voice_attach_wait_s()))
        entry["timer"] = loop.call_later(wait_s, _on_attach_wait_timeout)

    def collect_tracked_callbacks(self) -> list[dict[str, Any]]:
        """Gather uncommitted ``task_outcome`` callbacks across queues and takeover sinks."""
        candidates: list[dict[str, Any]] = []
        for cb in self._host.iter_queued_callbacks():
            if isinstance(cb, dict):
                candidates.append(cb)
        for cb in list(self.tracked_callbacks.values()):
            if isinstance(cb, dict):
                candidates.append(cb)
        return candidates

    def clear_withdrawn_card_output_hint(self, cb: dict[str, Any], delivery_id: str) -> None:
        """Strip stale card-bound ``output_hint`` after withdrawing a staged card."""
        current_hint = str(cb.get("output_hint") or "").strip()
        if not current_hint:
            return
        card_hint = str(cb.get("_task_outcome_output_hint") or "").strip()
        is_card_bound = bool(card_hint and current_hint == card_hint) or (
            not card_hint
            and self.callback_has_task_outcome(cb)
            and cb.get("origin") == "task_result"
            and not cb.get("question")
        )
        if not is_card_bound:
            return
        cb.pop("output_hint", None)
        cb.pop("_task_outcome_output_hint", None)
        if not delivery_id:
            return
        for extra in self._host.iter_pending_extra_replies():
            if (
                isinstance(extra, dict)
                and str(extra.get("_callback_delivery_id") or "").strip() == delivery_id
                and str(extra.get("output_hint") or "").strip() == current_hint
            ):
                extra.pop("output_hint", None)

    def invalidate_staged_for_reset(self) -> list[str]:
        """Synchronously advance conversation generation on ``new=True`` reset.

        - Already-dequeued in-flight callbacks (e.g. a voice proactive ack timer
          from the cleared turn) keep the old generation and are marked committed
          so they never leak into the brand-new chat.
        - Callbacks still queued in live queues or active takeover sinks have
          their old staged cards withdrawn with ``mark_committed=False`` and
          their generation updated to the new conversation so they re-stage and
          commit cleanly when delivered in the new session.
        """
        new_gen = self.bump_generation()
        self.cancel_pending_voice_attaches()
        self.pending_commits.clear()

        live_queued_ids: set[int] = set()
        live_queued: list[dict[str, Any]] = []
        for cb in self._host.iter_queued_callbacks():
            if isinstance(cb, dict):
                live_queued_ids.add(id(cb))
                live_queued.append(cb)
        tracked_values = list(self.tracked_callbacks.values())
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
                self.clear_withdrawn_card_output_hint(cb, delivery_id)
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

        for did, cb in list(self.tracked_callbacks.items()):
            if (
                not isinstance(cb, dict)
                or id(cb) not in live_queued_ids
                or cb.get("_task_outcome_committed")
            ):
                self.tracked_callbacks.pop(did, None)
        return delivery_ids

    def schedule_withdraw_after_reset(self, *, timeout_s: float = 1.0) -> int:
        """Synchronously revoke card eligibility and dispatch withdraw frames in a bounded task."""
        delivery_ids = self._call_invalidate_staged_for_reset()
        if not delivery_ids:
            return 0
        if not self._host.can_fire_task():
            return len(delivery_ids)
        try:
            self._host.get_running_loop()
        except RuntimeError:
            return len(delivery_ids)

        async def _send_withdraws() -> None:
            for delivery_id in delivery_ids:
                try:
                    async with asyncio.timeout(timeout_s):
                        await self._call_commit_task_outcome(
                            delivery_id,
                            mode="withdraw",
                        )
                except Exception as exc:
                    logger.debug(
                        "[%s] reset withdraw_staged_task_outcomes timed out/failed (id=%s): %s",
                        self._host.get_character_name(),
                        delivery_id,
                        type(exc).__name__,
                    )

        self._host.fire_task(_send_withdraws())
        return len(delivery_ids)

    async def withdraw_staged(self, *, mark_committed: bool = True) -> int:
        """Withdraw uncommitted staged ``task_outcome`` cards on character switch or chat clear."""
        if mark_committed:
            self.bump_generation()
            self.cancel_pending_voice_attaches()
            self.pending_commits.clear()
        candidates = self.collect_tracked_callbacks()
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
                if mark_committed and self.callback_has_task_outcome(cb):
                    cb["_task_outcome_committed"] = True
                continue
            seen_ids.add(delivery_id)
            cb["_task_outcome_staged"] = False
            if mark_committed:
                cb["_task_outcome_committed"] = True
            else:
                self.clear_withdrawn_card_output_hint(cb, delivery_id)
            if await self._call_commit_task_outcome(delivery_id, mode="withdraw"):
                withdrawn += 1
        if mark_committed:
            self.tracked_callbacks.clear()
        return withdrawn
