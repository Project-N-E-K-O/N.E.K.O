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
"""Composed session-renewal, pending-preparation, and memory-barrier coordinator.

Owns pending-session preparation state reset/teardown, explicit ``renew_session_now``
orchestration, queued memory flush/settlement barriers, and ``/new_dialog`` fetch
helpers outside ``LLMSessionManager``'s monolithic lifecycle mixin. Host dependencies
are injected explicitly through :class:`SessionRenewalHost`.
"""

from __future__ import annotations

import asyncio
import inspect
from datetime import datetime
from typing import Any, Callable, Protocol

import httpx2 as httpx

from main_logic.session_state import (
    set_manager_hot_swap_imminent,
    set_manager_voice_turn_wrap_up_hold,
)
from utils.recent_file import next_recent_context

from ._shared import (
    _HOT_SWAP_NEW_DIALOG_TIMEOUT_S,
    _MEMORY_FLUSH_WAIT_S,
    logger,
)


class SessionRenewalHost(Protocol):
    """Explicit host dependencies required by :class:`SessionRenewalCoordinator`."""

    def get_character_name(self) -> str:
        """Return the character name for diagnostics."""

    def get_session(self) -> Any:
        """Return the currently active LLM session, or None."""

    def is_session_active(self) -> bool:
        """Return True when the session is active."""

    def is_hot_swap_imminent(self) -> bool:
        """Return whether a final hot-swap is currently marked imminent."""

    def set_hot_swap_imminent(self, value: bool) -> None:
        """Update the hot-swap imminent flag (and Stage 2 state when present)."""

    def is_preparing_new_session(self) -> bool:
        """Return whether pending-session background preparation is active."""

    def set_preparing_new_session(self, value: bool) -> None:
        """Update the pending-session preparation flag."""

    def reset_preparation_metadata(self) -> None:
        """Reset preparation flags and snapshots before cancelling tasks."""

    def clear_preparation_main_cache(self) -> None:
        """Clear the main-session message cache and next-session snapshot length."""

    def begin_extra_preparation_metadata(self) -> asyncio.Event:
        """Initialize metadata/event for an immediate extra-reply preparation."""

    def get_background_preparation_task(self) -> Any:
        """Return the current background preparation task, or None."""

    def set_background_preparation_task(self, task: Any) -> None:
        """Set the background preparation task slot."""

    def get_final_swap_task(self) -> Any:
        """Return the current final hot-swap task, or None."""

    def set_final_swap_task(self, task: Any) -> None:
        """Set the final hot-swap task slot."""

    def clear_preparation_events_and_tts(self) -> None:
        """Clear pending warmup/prime events and pending TTS flags."""

    def get_pending_session_warmed_up_event(self) -> Any:
        """Return the pending-session warmup ``asyncio.Event``, or None."""

    def set_pending_session_final_prime_complete_event(self, event: Any) -> None:
        """Set the final-prime completion event before launching a swap."""

    def pop_pending_session(self) -> Any:
        """Atomically read and clear the ``pending_session`` slot."""

    def get_pending_session_close_tasks(self) -> set[asyncio.Task[Any]]:
        """Return the manager-owned set tracking detached pending-session close tasks."""

    def clear_proactive_screenshot_request_id(self) -> None:
        """Retire any pending proactive screenshot request identifier."""

    def has_open_ai_turn_for_flush(self) -> bool:
        """Return True if an AI turn buffer or discarded turn awaits flushing."""

    def flush_ai_turn_text_to_tracker(self) -> None:
        """Flush buffered AI turn text into the conversation tracker."""

    def clear_session_start_time(self) -> None:
        """Clear ``session_start_time`` during renewal teardown."""

    def clear_turn_wrap_up_state(self) -> None:
        """Clear ``_turn_wrap_up_owed`` and voice-turn wrap-up hold."""

    async def reset_session_state_force(self) -> None:
        """Force-reset the session state machine."""

    def reset_focus_and_emotion(self) -> None:
        """Reset the focus scorer and master emotion tracker."""

    def can_release_proactive(self) -> bool:
        """Return True when no turn or playback is currently under way."""

    def get_stage2_lifecycle(self) -> Any:
        """Return the Stage 2 lifecycle signal container, or None."""

    def get_sync_message_queue(self) -> Any:
        """Return the cross-server sync message queue, or None."""

    def session_end_message(self) -> dict[str, Any]:
        """Build the base session-end message dictionary for memory barriers."""

    def is_user_language_explicit(self) -> bool:
        """Return True if the user explicitly set a conversation language."""

    def get_user_language(self) -> Any:
        """Return the manager's ``user_language`` setting."""

    def get_conversation_render_language(self) -> Any:
        """Return the manager's fallback render language."""

    def get_memory_summary_boundary_id(self) -> Any:
        """Return the current memory summary boundary id, or None."""

    def get_memory_flush_wait_s(self) -> float:
        """Return the memory flush wait timeout in seconds."""

    def get_hot_swap_new_dialog_timeout_s(self) -> float:
        """Return the background ``/new_dialog`` request timeout in seconds."""

    async def close_owned_session(self, session: Any) -> None:
        """Close an owned session through the manager's ownership registry."""

    async def background_prepare_pending_session(self) -> None:
        """Run the background pending-session warmup coroutine."""

    async def perform_final_swap_sequence(self) -> None:
        """Run the final hot-swap promotion sequence."""


class ManagerSessionRenewalHost:
    """Adapter bridging an ``LLMSessionManager`` or ``LifecycleMixin`` host."""

    def __init__(
        self,
        manager: Any,
        *,
        default_owner_cls: type[Any] | None = None,
        get_stage2_lifecycle: Callable[[], Any] | None = None,
        get_memory_flush_wait_s: Callable[[], float] | None = None,
        get_hot_swap_new_dialog_timeout_s: Callable[[], float] | None = None,
    ) -> None:
        self._manager = manager
        self._default_owner_cls = default_owner_cls
        self._get_stage2_lifecycle = get_stage2_lifecycle
        self._get_memory_flush_wait_s = get_memory_flush_wait_s or (
            lambda: float(_MEMORY_FLUSH_WAIT_S)
        )
        self._get_hot_swap_new_dialog_timeout_s = get_hot_swap_new_dialog_timeout_s or (
            lambda: float(_HOT_SWAP_NEW_DIALOG_TIMEOUT_S)
        )

    def _is_default_delegate_fn(self, method_name: str, fn: Any) -> bool:
        if self._default_owner_cls is None:
            return False
        owner_attr = getattr(self._default_owner_cls, method_name, None)
        unwrapped = getattr(fn, "__func__", fn)
        expected_qualname = f"{self._default_owner_cls.__qualname__}.{method_name}"
        return (
            unwrapped is owner_attr
            and getattr(unwrapped, "__module__", None) == self._default_owner_cls.__module__
            and getattr(unwrapped, "__qualname__", None) == expected_qualname
            and not hasattr(unwrapped, "__wrapped__")
        )

    def resolve_override(self, method_name: str) -> Callable[..., Any] | None:
        """Return an instance- or subclass-overridden method on the manager, if present."""
        mgr = self._manager
        mgr_dict = getattr(mgr, "__dict__", None)
        if isinstance(mgr_dict, dict) and method_name in mgr_dict:
            candidate = mgr_dict[method_name]
            if callable(candidate) and not self._is_default_delegate_fn(method_name, candidate):
                return candidate
        if self._default_owner_cls is not None:
            cls_attr = getattr(type(mgr), method_name, None)
            if cls_attr is not None and not self._is_default_delegate_fn(method_name, cls_attr):
                bound = getattr(mgr, method_name, None)
                if callable(bound):
                    return bound
        return None

    def get_character_name(self) -> str:
        """Return the manager's character name."""
        return str(getattr(self._manager, "lanlan_name", "") or "")

    def get_session(self) -> Any:
        """Return the manager's active LLM session."""
        return getattr(self._manager, "session", None)

    def is_session_active(self) -> bool:
        """Return True when the manager reports an active session."""
        return bool(getattr(self._manager, "is_active", False))

    def is_hot_swap_imminent(self) -> bool:
        """Return whether the manager's hot-swap imminent flag is set."""
        return bool(getattr(self._manager, "is_hot_swap_imminent", False))

    def set_hot_swap_imminent(self, value: bool) -> None:
        """Update the manager's hot-swap imminent flag."""
        set_manager_hot_swap_imminent(self._manager, value)

    def is_preparing_new_session(self) -> bool:
        """Return whether the manager is currently preparing a pending session."""
        return bool(getattr(self._manager, "is_preparing_new_session", False))

    def set_preparing_new_session(self, value: bool) -> None:
        """Set the manager's preparation-in-progress flag."""
        self._manager.is_preparing_new_session = bool(value)

    def reset_preparation_metadata(self) -> None:
        """Reset preparation flags and snapshots on the manager."""
        mgr = self._manager
        mgr.is_preparing_new_session = False
        mgr._require_context_append_current_delivery = False
        mgr.summary_triggered_time = None
        mgr._memory_summary_boundary_id = None
        mgr.initial_cache_snapshot_len = 0
        mgr._primed_context_snapshot = None

    def clear_preparation_main_cache(self) -> None:
        """Clear the manager's main message cache and next-session snapshot length."""
        mgr = self._manager
        mgr.message_cache_for_new_session = []
        mgr.initial_next_session_context_snapshot_len = 0

    def begin_extra_preparation_metadata(self) -> asyncio.Event:
        """Initialize manager preparation metadata and warmup event for extra replies."""
        mgr = self._manager
        mgr.is_preparing_new_session = True
        mgr.summary_triggered_time = datetime.now()
        mgr.message_cache_for_new_session = []
        mgr._memory_summary_boundary_id = None
        mgr.initial_cache_snapshot_len = 0
        mgr._primed_context_snapshot = None
        mgr.initial_next_session_context_snapshot_len = 0
        event = asyncio.Event()
        mgr.pending_session_warmed_up_event = event
        return event

    def get_background_preparation_task(self) -> Any:
        """Return the manager's background preparation task."""
        return getattr(self._manager, "background_preparation_task", None)

    def set_background_preparation_task(self, task: Any) -> None:
        """Set the manager's background preparation task."""
        self._manager.background_preparation_task = task

    def get_final_swap_task(self) -> Any:
        """Return the manager's final swap task."""
        return getattr(self._manager, "final_swap_task", None)

    def set_final_swap_task(self, task: Any) -> None:
        """Set the manager's final swap task."""
        self._manager.final_swap_task = task

    def clear_preparation_events_and_tts(self) -> None:
        """Clear pending session events and pending TTS flags on the manager."""
        mgr = self._manager
        mgr.pending_session_warmed_up_event = None
        mgr.pending_session_final_prime_complete_event = None
        mgr.pending_use_tts = None
        mgr._pending_tts_disabled = None

    def get_pending_session_warmed_up_event(self) -> Any:
        """Return the manager's pending-session warmup event."""
        return getattr(self._manager, "pending_session_warmed_up_event", None)

    def set_pending_session_final_prime_complete_event(self, event: Any) -> None:
        """Set the manager's final-prime completion event."""
        self._manager.pending_session_final_prime_complete_event = event

    def pop_pending_session(self) -> Any:
        """Atomically detach and return ``manager.pending_session``."""
        session = getattr(self._manager, "pending_session", None)
        self._manager.pending_session = None
        return session

    def get_pending_session_close_tasks(self) -> set[asyncio.Task[Any]]:
        """Return (or initialize) the manager's detached pending-session close task set."""
        tasks = getattr(self._manager, "_pending_session_close_tasks", None)
        if not isinstance(tasks, set):
            tasks = set()
            self._manager._pending_session_close_tasks = tasks
        return tasks

    def clear_proactive_screenshot_request_id(self) -> None:
        """Clear ``manager._proactive_screenshot_request_id``."""
        self._manager._proactive_screenshot_request_id = None

    def has_open_ai_turn_for_flush(self) -> bool:
        """Return True if the manager holds unflushed AI turn state."""
        return bool(
            getattr(self._manager, "_current_ai_turn_text", "")
            or getattr(self._manager, "_discarded_turn_open", False)
        )

    def flush_ai_turn_text_to_tracker(self) -> None:
        """Flush buffered AI turn text via ``manager._flush_ai_turn_text_to_tracker``."""
        self._manager._flush_ai_turn_text_to_tracker()

    def clear_session_start_time(self) -> None:
        """Clear ``manager.session_start_time``."""
        self._manager.session_start_time = None

    def clear_turn_wrap_up_state(self) -> None:
        """Reset ``_turn_wrap_up_owed`` and voice-turn wrap-up hold."""
        self._manager._turn_wrap_up_owed = False
        set_manager_voice_turn_wrap_up_hold(self._manager, None)

    async def reset_session_state_force(self) -> None:
        """Force-reset ``manager.state``."""
        await self._manager.state.reset(force=True)

    def reset_focus_and_emotion(self) -> None:
        """Reset ``manager._focus_scorer`` and ``manager._master_emotion``."""
        self._manager._focus_scorer.reset()
        self._manager._master_emotion.reset()

    def can_release_proactive(self) -> bool:
        """Query ``manager._can_release_proactive``."""
        return bool(self._manager._can_release_proactive())

    def get_stage2_lifecycle(self) -> Any:
        """Return the Stage 2 lifecycle signal container for the manager."""
        if self._get_stage2_lifecycle is not None:
            return self._get_stage2_lifecycle()
        ensure = getattr(self._manager, "_ensure_stage2_state", None)
        if callable(ensure):
            return ensure().lifecycle
        return None

    def get_sync_message_queue(self) -> Any:
        """Return ``manager.sync_message_queue``."""
        return getattr(self._manager, "sync_message_queue", None)

    def session_end_message(self) -> dict[str, Any]:
        """Build the session-end queue payload via ``manager._session_end_message``."""
        return self._manager._session_end_message()

    def is_user_language_explicit(self) -> bool:
        """Return ``manager._user_language_explicit``."""
        return bool(getattr(self._manager, "_user_language_explicit", False))

    def get_user_language(self) -> Any:
        """Return ``manager.user_language``."""
        return getattr(self._manager, "user_language", None)

    def get_conversation_render_language(self) -> Any:
        """Return ``manager._conversation_render_language``."""
        return getattr(self._manager, "_conversation_render_language", None)

    def get_memory_summary_boundary_id(self) -> Any:
        """Return ``manager._memory_summary_boundary_id``."""
        return getattr(self._manager, "_memory_summary_boundary_id", None)

    def get_memory_flush_wait_s(self) -> float:
        """Return the configured memory flush wait timeout in seconds."""
        return float(self._get_memory_flush_wait_s())

    def get_hot_swap_new_dialog_timeout_s(self) -> float:
        """Return the configured background ``/new_dialog`` timeout in seconds."""
        return float(self._get_hot_swap_new_dialog_timeout_s())

    async def close_owned_session(self, session: Any) -> None:
        """Close ``session`` via ``manager._close_owned_session``."""
        await self._manager._close_owned_session(session)

    async def background_prepare_pending_session(self) -> None:
        """Run ``manager._background_prepare_pending_session``."""
        await self._manager._background_prepare_pending_session()

    async def perform_final_swap_sequence(self) -> None:
        """Run ``manager._perform_final_swap_sequence``."""
        await self._manager._perform_final_swap_sequence()


class SessionRenewalCoordinator:
    """Explicit collaborator owning session renewal, preparation cleanup, and memory barriers."""

    def __init__(self, host: SessionRenewalHost) -> None:
        self._host = host
        self._detached_closing_tasks: set[asyncio.Future[Any]] = set()

    def _resolve_host_override(self, method_name: str) -> Callable[..., Any] | None:
        resolver = getattr(self._host, "resolve_override", None)
        if callable(resolver):
            return resolver(method_name)
        return None

    async def _call_reset_preparation_state(
        self,
        *,
        clear_main_cache: bool = False,
        from_final_swap: bool = False,
    ) -> None:
        override = self._resolve_host_override("_reset_preparation_state")
        if override is not None:
            if from_final_swap:
                await override(clear_main_cache=clear_main_cache, from_final_swap=True)
            elif clear_main_cache:
                await override(True)
            else:
                await override()
            return
        await self.reset_preparation_state(
            clear_main_cache=clear_main_cache,
            from_final_swap=from_final_swap,
        )

    async def _call_cleanup_pending_session_resources(self) -> None:
        override = self._resolve_host_override("_cleanup_pending_session_resources")
        if override is not None:
            await override()
            return
        await self.cleanup_pending_session_resources()

    async def _call_close_detached_pending_session(self, session: Any) -> None:
        override = self._resolve_host_override("_close_detached_pending_session")
        if override is not None:
            await override(session)
            return
        await self.close_detached_pending_session(session)

    async def _call_drop_renewal_preparation(
        self, *, closing_within: float | None = None
    ) -> bool:
        override = self._resolve_host_override("_drop_renewal_preparation")
        if override is not None:
            if closing_within is None:
                return bool(await override())
            return bool(await override(closing_within=closing_within))
        return await self.drop_renewal_preparation(closing_within=closing_within)

    async def _call_wait_queued_memory_writes(self, character_name: Any) -> bool:
        override = self._resolve_host_override("_wait_queued_memory_writes")
        if override is not None:
            return bool(await override(character_name))
        return await self.wait_queued_memory_writes(character_name)

    async def _call_trigger_immediate_preparation_for_extra(self) -> None:
        override = self._resolve_host_override("_trigger_immediate_preparation_for_extra")
        if override is not None:
            await override()
            return
        await self.trigger_immediate_preparation_for_extra()

    def _call_new_dialog_request_kwargs(self, *, foreground: bool = True) -> dict[str, Any]:
        override = self._resolve_host_override("_new_dialog_request_kwargs")
        if override is not None:
            if foreground:
                return override()
            return override(foreground=foreground)
        return self.new_dialog_request_kwargs(foreground=foreground)

    async def _call_wait_renewal_signals(
        self,
        deadline: float,
        *,
        lifecycle: Any,
        turn_gen: int | None,
        life_gen: int | None,
        fallback_seconds: float = 0.2,
        extra_tasks: tuple[asyncio.Task[Any], ...] = (),
    ) -> None:
        override = self._resolve_host_override("_wait_renewal_signals")
        if override is not None:
            await override(
                deadline,
                lifecycle=lifecycle,
                turn_gen=turn_gen,
                life_gen=life_gen,
                fallback_seconds=fallback_seconds,
                extra_tasks=extra_tasks,
            )
            return
        await self.wait_renewal_signals(
            deadline,
            lifecycle=lifecycle,
            turn_gen=turn_gen,
            life_gen=life_gen,
            fallback_seconds=fallback_seconds,
            extra_tasks=extra_tasks,
        )

    async def reset_preparation_state(
        self,
        clear_main_cache: bool = False,
        from_final_swap: bool = False,
    ) -> None:
        """Reset pending-session preparation flags, cancelling and awaiting in-flight tasks."""
        self._host.reset_preparation_metadata()

        bg_task_ref = self._host.get_background_preparation_task()
        swap_task_ref = None if from_final_swap else self._host.get_final_swap_task()
        # Self-reference guard: never cancel or await the current task (e.g. swap abort paths).
        _current_task = asyncio.current_task()
        if bg_task_ref is _current_task:
            bg_task_ref = None
        if swap_task_ref is _current_task:
            swap_task_ref = None

        tasks_to_await = []
        if bg_task_ref and not bg_task_ref.done():
            bg_task_ref.cancel()
            tasks_to_await.append(bg_task_ref)
        if swap_task_ref and not swap_task_ref.done():
            swap_task_ref.cancel()
            tasks_to_await.append(swap_task_ref)
        if tasks_to_await:
            async def _wait_one(t: Any) -> None:
                try:
                    await asyncio.wait_for(t, timeout=2.0)
                except (asyncio.CancelledError, asyncio.TimeoutError):
                    pass  # Expected when tasks are cancelled or take too long to wrap up.
                except Exception as e:
                    logger.debug(f"_wait_one: ignored unexpected exception: {e}")

            await asyncio.gather(
                *(_wait_one(t) for t in tasks_to_await),
                return_exceptions=True,
            )

        if self._host.get_background_preparation_task() is bg_task_ref:
            self._host.set_background_preparation_task(None)
        if not from_final_swap and self._host.get_final_swap_task() is swap_task_ref:
            self._host.set_final_swap_task(None)
        self._host.clear_preparation_events_and_tts()

        if clear_main_cache:
            self._host.clear_preparation_main_cache()

    async def cleanup_pending_session_resources(self) -> None:
        """Detach and close ``pending_session`` under manager-owned shielded task tracking."""
        session = self._host.pop_pending_session()
        if session:
            close_tasks = self._host.get_pending_session_close_tasks()
            task = asyncio.create_task(self._call_close_detached_pending_session(session))
            close_tasks.add(task)
            task.add_done_callback(close_tasks.discard)
            await asyncio.shield(task)

    async def close_detached_pending_session(self, session: Any) -> None:
        """Close a pending session that has already been detached from its slot."""
        try:
            logger.info("🧹 清理pending_session资源...")
            await self._host.close_owned_session(session)
            logger.info("✅ Pending session已关闭")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"💥 清理pending_session时出错: {e}")

    async def init_renew_status(self) -> None:
        """Reset renewal/preparation state, flush open AI turns, and force-reset SM/scorers."""
        self._host.clear_proactive_screenshot_request_id()
        if self._host.has_open_ai_turn_for_flush():
            self._host.flush_ai_turn_text_to_tracker()
        await self._call_reset_preparation_state(clear_main_cache=True)
        self._host.clear_session_start_time()
        await self._call_cleanup_pending_session_resources()
        self._host.set_hot_swap_imminent(False)
        self._host.clear_turn_wrap_up_state()
        await self._host.reset_session_state_force()
        self._host.reset_focus_and_emotion()

    async def trigger_immediate_preparation_for_extra(self) -> None:
        """Start background pending-session warmup immediately when extra replies need delivery."""
        if getattr(self._host.get_session(), "_is_gemini_duplex", False) is True:
            return
        try:
            if not self._host.is_preparing_new_session():
                logger.info("Extra Reply: Triggering preparation due to pending extra reply.")
                self._host.begin_extra_preparation_metadata()
                bg_task = self._host.get_background_preparation_task()
                if not bg_task or bg_task.done():
                    task = asyncio.create_task(
                        self._host.background_prepare_pending_session()
                    )
                    self._host.set_background_preparation_task(task)
        except Exception as e:
            logger.error(f"💥 Extra Reply: preparation trigger error: {e}")

    @staticmethod
    async def wait_renewal_signals(
        deadline: float,
        *,
        lifecycle: Any,
        turn_gen: int | None,
        life_gen: int | None,
        fallback_seconds: float = 0.2,
        extra_tasks: tuple[asyncio.Task[Any], ...] = (),
    ) -> None:
        """Wait boundedly until Stage 2 turn/lifecycle signals or extra tasks settle."""
        loop = asyncio.get_running_loop()
        step_deadline = min(deadline, loop.time() + fallback_seconds)
        if step_deadline <= loop.time():
            return
        watched: set[asyncio.Future[Any]] = {
            task for task in extra_tasks if isinstance(task, asyncio.Future)
        }
        helper_tasks: list[asyncio.Task[Any]] = []
        if lifecycle is not None:
            if turn_gen is not None:
                turn_wait = asyncio.create_task(lifecycle.turn_idle.wait_change(turn_gen))
                watched.add(turn_wait)
                helper_tasks.append(turn_wait)
            if life_gen is not None:
                life_wait = asyncio.create_task(lifecycle.lifecycle_changed.wait_change(life_gen))
                watched.add(life_wait)
                helper_tasks.append(life_wait)
        if watched:
            try:
                try:
                    async with asyncio.timeout_at(step_deadline):
                        await asyncio.wait(watched, return_when=asyncio.FIRST_COMPLETED)
                except TimeoutError:
                    pass  # Timeout is expected; we proceed after waiting for completion or timeout.
            finally:
                for task in helper_tasks:
                    if not task.done():
                        task.cancel()
                if helper_tasks:
                    await asyncio.gather(*helper_tasks, return_exceptions=True)
        else:
            try:
                async with asyncio.timeout_at(step_deadline):
                    await asyncio.sleep(max(0.0, step_deadline - loop.time()))
            except TimeoutError:
                pass  # Step deadline reached, proceed to next phase.

    async def renew_session_now(self, *, wait_seconds: float = 60.0) -> bool:
        """Swap in a freshly prepared session once active turns and memory writes settle."""
        if self._host.get_session() is None or not self._host.is_session_active():
            return False
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_seconds
        swap = self._host.get_final_swap_task()
        if swap is not None and not swap.done():
            try:
                await asyncio.wait_for(asyncio.shield(swap), timeout=wait_seconds)
            except Exception:
                return False

        def ended() -> bool:
            return not self._host.is_session_active() or self._host.get_session() is None

        async def drop_preparation() -> bool:
            return await self._call_drop_renewal_preparation(
                closing_within=deadline - loop.time()
            )

        if not await drop_preparation():
            return False
        while True:
            lifecycle = self._host.get_stage2_lifecycle()
            turn_gen = lifecycle.turn_idle.generation if lifecycle is not None else None
            life_gen = lifecycle.lifecycle_changed.generation if lifecycle is not None else None
            if self._host.can_release_proactive():
                break
            if loop.time() >= deadline or ended():
                return False
            await self._call_wait_renewal_signals(
                deadline,
                lifecycle=lifecycle,
                turn_gen=turn_gen,
                life_gen=life_gen,
                fallback_seconds=0.2,
            )
        if ended():
            return False
        session = self._host.get_session()

        def still_up() -> bool:
            return self._host.is_session_active() and self._host.get_session() is session

        if not await drop_preparation():
            return False
        queue = self._host.get_sync_message_queue()
        retry_delay = 0.2
        try:
            async with asyncio.timeout_at(deadline):
                while True:
                    lifecycle = self._host.get_stage2_lifecycle()
                    turn_gen = lifecycle.turn_idle.generation if lifecycle is not None else None
                    life_gen = (
                        lifecycle.lifecycle_changed.generation
                        if lifecycle is not None
                        else None
                    )
                    if loop.time() >= deadline or not still_up():
                        return False
                    if not self._host.can_release_proactive():
                        await self._call_wait_renewal_signals(
                            deadline,
                            lifecycle=lifecycle,
                            turn_gen=turn_gen,
                            life_gen=life_gen,
                            fallback_seconds=0.2,
                        )
                        continue
                    turn_end_version = getattr(queue, "turn_end_version", 0)
                    drained = await self._call_wait_queued_memory_writes(
                        self._host.get_character_name()
                    )
                    if loop.time() >= deadline or not still_up():
                        return False
                    if not drained:
                        await asyncio.sleep(retry_delay)
                        retry_delay = min(1.0, retry_delay * 2)
                        continue
                    if (
                        self._host.can_release_proactive()
                        and getattr(queue, "turn_end_version", 0) == turn_end_version
                    ):
                        break
        except asyncio.TimeoutError:
            return False
        await self._call_trigger_immediate_preparation_for_extra()
        warmed = self._host.get_pending_session_warmed_up_event()
        if warmed is None:
            return False
        while not warmed.is_set():
            lifecycle = self._host.get_stage2_lifecycle()
            life_gen = lifecycle.lifecycle_changed.generation if lifecycle is not None else None
            preparing = self._host.get_background_preparation_task()
            if not still_up():
                await drop_preparation()
                return False
            if (
                loop.time() >= deadline
                or preparing is None
                or (preparing.done() and not warmed.is_set())
            ):
                return False
            warmed_wait = asyncio.create_task(warmed.wait())
            try:
                await self._call_wait_renewal_signals(
                    deadline,
                    lifecycle=lifecycle,
                    turn_gen=None,
                    life_gen=life_gen,
                    fallback_seconds=0.2,
                    extra_tasks=(warmed_wait, preparing),
                )
            finally:
                if not warmed_wait.done():
                    warmed_wait.cancel()
                await asyncio.gather(warmed_wait, return_exceptions=True)
        while loop.time() < deadline:
            lifecycle = self._host.get_stage2_lifecycle()
            turn_gen = lifecycle.turn_idle.generation if lifecycle is not None else None
            life_gen = lifecycle.lifecycle_changed.generation if lifecycle is not None else None
            swap_task = self._host.get_final_swap_task()
            swapping = swap_task is not None and not swap_task.done()
            if self._host.get_session() is not session:
                if self._host.is_session_active() and self._host.get_session() is not None:
                    if swapping:
                        await self._call_wait_renewal_signals(
                            deadline,
                            lifecycle=lifecycle,
                            turn_gen=None,
                            life_gen=life_gen,
                            fallback_seconds=0.2,
                            extra_tasks=(swap_task,),
                        )
                        continue
                    return True
                await drop_preparation()
                return False
            if not self._host.is_session_active():
                await drop_preparation()
                return False
            spawned_here = False
            if (
                not swapping
                and not self._host.is_hot_swap_imminent()
                and self._host.can_release_proactive()
            ):
                # A reconnect can retire this preparation without replacing
                # the source session. Never retry against an empty or newer slot.
                if self._host.get_pending_session_warmed_up_event() is not warmed:
                    return False
                self._host.set_hot_swap_imminent(True)
                self._host.set_pending_session_final_prime_complete_event(asyncio.Event())
                swap_task = asyncio.create_task(self._host.perform_final_swap_sequence())
                self._host.set_final_swap_task(swap_task)
                swapping = True
                spawned_here = True
                if lifecycle is not None:
                    life_gen = lifecycle.lifecycle_changed.generation
            await self._call_wait_renewal_signals(
                deadline,
                lifecycle=lifecycle,
                turn_gen=turn_gen,
                life_gen=life_gen,
                fallback_seconds=0.2,
                extra_tasks=(swap_task,) if swapping and swap_task is not None else (),
            )
            if (
                spawned_here
                and swap_task is not None
                and swap_task.done()
                and self._host.get_session() is session
                and self._host.is_session_active()
            ):
                backoff_deadline = min(deadline, loop.time() + 0.5)
                if backoff_deadline > loop.time():
                    try:
                        async with asyncio.timeout_at(backoff_deadline):
                            await asyncio.sleep(max(0.0, backoff_deadline - loop.time()))
                    except TimeoutError:
                        pass  # Backoff deadline reached, continue polling flush state.
        swap_task = self._host.get_final_swap_task()
        swapping = swap_task is not None and not swap_task.done()
        return (
            not swapping
            and self._host.get_session() is not session
            and self._host.is_session_active()
            and self._host.get_session() is not None
        )

    async def drop_renewal_preparation(
        self, *, closing_within: float | None = None
    ) -> bool:
        """Drop a pending preparation unless a final hot-swap is already under way."""
        swap = self._host.get_final_swap_task()
        if self._host.is_hot_swap_imminent() or (swap is not None and not swap.done()):
            return False
        closing = asyncio.ensure_future(self._call_cleanup_pending_session_resources())
        self._detached_closing_tasks.add(closing)
        closing.add_done_callback(self._detached_closing_tasks.discard)
        if closing_within is None:
            await closing
        else:
            try:
                await asyncio.wait_for(
                    asyncio.shield(closing),
                    timeout=max(0.0, closing_within),
                )
            except asyncio.TimeoutError:
                return False
        await self._call_reset_preparation_state()
        return True

    def new_dialog_request_kwargs(self, *, foreground: bool = True) -> dict[str, Any]:
        """Build ``/new_dialog`` query parameters and timeout for foreground or hot-swap fetches."""
        params: dict[str, Any] = {}
        if self._host.is_user_language_explicit():
            params["language"] = self._host.get_user_language()
        elif self._host.get_conversation_render_language():
            params["render_language"] = self._host.get_conversation_render_language()
        if not foreground:
            params["wait_summary"] = "true"
            boundary_id = self._host.get_memory_summary_boundary_id()
            if boundary_id:
                params["until"] = boundary_id
        request_kwargs: dict[str, Any] = {
            "timeout": 5.0 if foreground else self._host.get_hot_swap_new_dialog_timeout_s(),
        }
        if params:
            request_kwargs["params"] = params
        return request_kwargs

    @staticmethod
    def summary_boundary_lost(
        response: httpx.Response, boundary_id: str | None
    ) -> bool:
        """Return True iff ``response`` reports HTTP 410 for the exact ``boundary_id``."""
        if not boundary_id or response.status_code != 410:
            return False
        try:
            payload = response.json()
        except ValueError:
            return False
        return (
            isinstance(payload, dict)
            and payload.get("error_code") == "summary_boundary_lost"
            and payload.get("boundary_id") == boundary_id
        )

    async def wait_queued_memory_writes(self, character_name: Any) -> bool:
        """Wait briefly for the connector queue to flush pending memory writes."""
        queue = self._host.get_sync_message_queue()
        if queue is None:
            return False
        wait_s = self._host.get_memory_flush_wait_s()
        done = asyncio.get_running_loop().create_future()
        queue.put({"type": "system", "data": "memory flush", "_memory_flush_done": done})
        try:
            drained = await asyncio.wait_for(asyncio.shield(done), timeout=wait_s)
        except asyncio.TimeoutError:
            logger.warning(
                f"[{character_name}] 等待记忆写入发出超时（{wait_s}s），开场上下文可能缺最近几轮"
            )
            return False
        if not drained:
            logger.warning(
                f"[{character_name}] 仍有记忆写入等待重试，开场上下文可能缺最近几轮"
            )
        return drained is True

    async def fetch_new_dialog(
        self, character_name: Any, port: Any, *, standby: bool = False
    ) -> str:
        """Drain queued memory writes and fetch the latest saved dialogue."""
        from utils.internal_http_client import get_internal_http_client

        _mem_client = get_internal_http_client()
        drained = await self._call_wait_queued_memory_writes(character_name)
        if standby and not drained:
            # Cold start can proceed without the last turn. A parked session
            # already has a usable prompt and should not replace it on failure.
            raise ConnectionError("Live standby memory writes are not settled")
        try:
            kwargs = self._call_new_dialog_request_kwargs()
            if standby and "language" in kwargs.get("params", {}):
                # Refresh is a read, not another language selection.
                params = dict(kwargs["params"])
                params["render_language"] = params.pop("language")
                kwargs = {**kwargs, "params": params}
            resp = await _mem_client.get(
                f"http://127.0.0.1:{port}/new_dialog/{character_name}",
                **kwargs,
            )
        except httpx.ConnectError:
            raise ConnectionError(f"❌ 记忆服务未启动！请先启动记忆服务 (端口 {port})")
        except httpx.TimeoutException:
            raise ConnectionError(f"❌ 记忆服务响应超时！请检查记忆服务是否正常运行 (端口 {port})")
        except Exception as e:
            raise ConnectionError(f"❌ 记忆服务连接失败: {e} (端口 {port})")
        if not resp.is_success:
            raise ConnectionError(
                f"❌ 记忆服务返回非2xx状态 {resp.status_code}: {resp.text[:200]}"
            )
        return resp.text

    def queue_session_end_memory_barrier(self, callback: Any) -> asyncio.Future[Any]:
        """Queue a terminal memory settlement followed by one local callback."""
        completion = asyncio.get_running_loop().create_future()
        self._host.get_sync_message_queue().put(
            {
                **self._host.session_end_message(),
                "_after_memory_settlement": callback,
                "_memory_settlement_done": completion,
                "_next_recent_context": next_recent_context(),
            }
        )
        return completion

    async def wait_for_session_end_memory_barrier(
        self,
        completion: asyncio.Future[Any],
        callback: Any,
        *,
        timeout_seconds: float,
    ) -> None:
        """Wait for connector memory settlement with an idempotent timeout fallback."""
        try:
            await asyncio.wait_for(
                asyncio.shield(completion),
                timeout=max(0.1, float(timeout_seconds)),
            )
            return
        except asyncio.TimeoutError:
            logger.warning(
                "[%s] memory settlement barrier timed out; clearing recent "
                "context now and leaving a queued post-settlement cleanup",
                self._host.get_character_name(),
            )

            def _consume_late_completion(future: asyncio.Future[Any]) -> None:
                if future.cancelled():
                    return
                try:
                    future.exception()
                except Exception:
                    pass  # Suppress exceptions from late settlement since we already timed out.

            completion.add_done_callback(_consume_late_completion)
            result = callback()
            if inspect.isawaitable(result):
                await result
