"""Main TTS runtime admission and owned retirement methods."""

import asyncio

from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.session_state import _GenerationSignal

from ._shared import logger
from .game_speech_audio_cache import GAME_SPEECH_AUDIO_CACHE

from .tts_records import (
    MAX_LIVE_TTS_RUNTIMES,
    TTS_SWITCH_COOLDOWN_SECONDS,
    TTS_SWITCH_POLL_SECONDS,
    TTS_SWITCH_SETTLE_SECONDS,
    TtsCapacityError,
    TtsRuntimeRecord,
    notify_generation_signal_threadsafe,
    register_signal_loop,
    tts_output_runtime,
)


class TtsLifecycleMixin:
    """Own retirement independently from the caller requesting teardown."""

    def _init_tts_lifecycle_state(self):
        if not hasattr(self, "_tts_runtimes"):
            self._tts_runtimes = []
            self._tts_runtime = None
            self._tts_cleanup_tasks = set()
        if not hasattr(self, "_tts_capacity_signal"):
            self._tts_capacity_signal = _GenerationSignal()
        if not hasattr(self, "_tts_state_signal"):
            self._tts_state_signal = _GenerationSignal()

    def _get_tts_capacity_signal(self) -> _GenerationSignal:
        signal = getattr(self, "_tts_capacity_signal", None)
        if signal is None:
            signal = _GenerationSignal()
            self._tts_capacity_signal = signal
        return signal

    def _notify_tts_capacity_changed(self) -> None:
        signal = getattr(self, "_tts_capacity_signal", None)
        if signal is not None:
            notify_generation_signal_threadsafe(signal)

    def _get_tts_state_signal(self) -> _GenerationSignal:
        signal = getattr(self, "_tts_state_signal", None)
        if signal is None:
            signal = _GenerationSignal()
            self._tts_state_signal = signal
        return signal

    def _notify_tts_state_changed(self, runtime=None) -> None:
        notified = set()
        for candidate in (runtime, getattr(self, "_tts_runtime", None)):
            if candidate is None or id(candidate) in notified:
                continue
            notified.add(id(candidate))
            state_signal = getattr(candidate, "state_signal", None)
            if state_signal is not None:
                notify_generation_signal_threadsafe(state_signal)
        mgr_signal = getattr(self, "_tts_state_signal", None)
        if mgr_signal is not None:
            notify_generation_signal_threadsafe(mgr_signal)

    def _snapshot_tts_runtime(self):
        self._init_tts_lifecycle_state()
        thread = getattr(self, "tts_thread", None)
        if thread is None:
            return None
        request_queue = getattr(self, "tts_request_queue", None)
        response_queue = getattr(self, "tts_response_queue", None)
        current = self._tts_runtime
        if (current is not None and current.thread is thread
                and current.request_queue is request_queue
                and current.response_queue is response_queue):
            return current
        for runtime in self._tts_runtimes:
            if (runtime.thread is thread
                    and runtime.request_queue is request_queue
                    and runtime.response_queue is response_queue):
                self._tts_runtime = runtime
                return runtime
        runtime = TtsRuntimeRecord(thread, request_queue, response_queue)
        runtime.handler = getattr(self, "tts_handler_task", None)
        self._tts_runtimes.append(runtime)
        self._tts_runtime = runtime
        return runtime

    def _tts_runtime_is_current(self, runtime):
        if runtime is None:
            return True  # Legacy facade-only callers have no installed worker.
        return bool(
            runtime is getattr(self, "_tts_runtime", None)
            and not runtime.retired
            and not runtime.shutdown_sent
            and runtime.thread is getattr(self, "tts_thread", None)
            and runtime.request_queue is getattr(self, "tts_request_queue", None)
            and runtime.response_queue is getattr(self, "tts_response_queue", None)
        )

    def _tts_output_is_current(self):
        return self._tts_runtime_is_current(tts_output_runtime.get())

    def _live_tts_runtime_count(self):
        self._snapshot_tts_runtime()
        return sum(bool(record.thread and record.thread.is_alive())
                   for record in self._tts_runtimes)

    def _tts_capacity_limit(self, worker=None):
        self._init_tts_lifecycle_state()
        if worker is not None and not getattr(worker, "supports_runtime_overlap", True):
            return 1
        if any(not record.supports_runtime_overlap and record.thread.is_alive()
               for record in self._tts_runtimes if record.thread is not None):
            return 1
        return MAX_LIVE_TTS_RUNTIMES

    def _schedule_tts_cleanup(self, runtime):
        if runtime.cleanup_task is not None:
            return runtime.cleanup_task
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Synchronous startup integrations may retire before their loop
            # exists. Keep the record; the next capacity wait owns its cleanup.
            return None
        task = loop.create_task(self._finish_retired_tts_runtime(runtime))
        runtime.cleanup_task = task
        self._tts_cleanup_tasks.add(task)
        task.add_done_callback(self._tts_cleanup_tasks.discard)
        return task

    def _retire_tts_runtime(self, runtime=None, *, stop_handler=True):
        runtime = runtime if runtime is not None else self._snapshot_tts_runtime()
        if runtime is None:
            return None
        self._init_tts_lifecycle_state()
        if runtime not in self._tts_runtimes:
            self._tts_runtimes.append(runtime)
        if stop_handler and self._tts_runtime_is_current(runtime):
            cancel_preloads = getattr(self, "cancel_game_speech_preloads", None)
            if cancel_preloads:
                cancel_preloads()
            GAME_SPEECH_AUDIO_CACHE.discard_owner(self)
            # The completion slot belongs to the runtime at acceptance, not to
            # whichever runtime exists when a slow worker finally exits.
            cancel_completion = getattr(self, "_cancel_game_speech_completion_wait", None)
            clear_correlation = getattr(self, "_clear_game_speech_correlation", None)
            if cancel_completion:
                cancel_completion()
            if clear_correlation:
                clear_correlation()
        runtime.retired = True
        if not stop_handler:
            # Fallback transfers the sole consumer synchronously to new queues.
            runtime.handler = None
        if not runtime.shutdown_sent:
            runtime.shutdown_sent = True
            if runtime.request_queue is not None:
                runtime.request_queue.put(("__shutdown__", None))
        handler = runtime.handler
        if handler is not None and not handler.done() and not handler.cancelling():
            handler.cancel()
        wake_interrupts = getattr(runtime, "wake_interrupt_waiters_on_retire", None)
        if callable(wake_interrupts):
            wake_interrupts()
        self._notify_tts_state_changed(runtime)
        self._notify_tts_capacity_changed()
        self._schedule_tts_cleanup(runtime)
        return runtime

    async def _finish_retired_tts_runtime(self, runtime):
        handler = runtime.handler
        if handler is not None and handler is not asyncio.current_task():
            try:
                await asyncio.shield(handler)
            except asyncio.CancelledError:
                # Cancellation of the handler is expected. Cancellation of this
                # manager-owned task is not used as a cleanup protocol.
                if not handler.done():
                    raise
            except Exception:
                pass
        runtime.handoff_safe.set()
        # Join in short executor windows, retaining the record for as long as
        # the real worker remains alive. A timeout is never a capacity release.
        while runtime.thread is not None and runtime.thread.is_alive():
            await asyncio.to_thread(runtime.thread.join, 0.25)
        for queue in (runtime.request_queue, runtime.response_queue):
            if queue is not None:
                while True:
                    try:
                        queue.get_nowait()
                    except Exception:
                        break
        runtime.cleanup_complete.set()
        # Finished records may leave the capacity ledger, but the retirement
        # object itself remains valid for callers already waiting on its events.
        if runtime in self._tts_runtimes:
            self._tts_runtimes.remove(runtime)
        self._notify_tts_capacity_changed()
        self._notify_tts_state_changed(runtime)

    async def _wait_tts_capacity(self, deadline=None, *, worker=None):
        loop = asyncio.get_running_loop()
        self._init_tts_lifecycle_state()
        # Adopt retirements accepted before a loop existed, even when resource
        # admission is already available. Cleanup ownership is not capacity.
        for runtime in tuple(self._tts_runtimes):
            if runtime.retired:
                self._schedule_tts_cleanup(runtime)
        if deadline is None:
            deadline_getter = getattr(self, "_current_start_deadline", None)
            deadline = deadline_getter() if deadline_getter else None
        if deadline is None:
            deadline = loop.time() + 15.0
        capacity_signal = self._get_tts_capacity_signal()
        register_signal_loop(capacity_signal, loop)
        ensure_stage2 = getattr(self, "_ensure_stage2_state", None)
        while True:
            lifecycle = ensure_stage2().lifecycle if callable(ensure_stage2) else None
            life_signal = lifecycle.lifecycle_changed if lifecycle is not None else None
            if life_signal is not None:
                register_signal_loop(life_signal, loop)
            cap_gen = capacity_signal.generation
            life_gen = life_signal.generation if life_signal is not None else None
            if self._live_tts_runtime_count() < self._tts_capacity_limit(worker):
                return
            for runtime in tuple(self._tts_runtimes):
                if runtime.retired:
                    self._schedule_tts_cleanup(runtime)
            check = getattr(self, "_check_start_operation", None)
            if check:
                check()
            if self._live_tts_runtime_count() < self._tts_capacity_limit(worker):
                return
            if loop.time() >= deadline:
                raise TtsCapacityError(
                    "TTS runtime capacity exhausted before startup deadline"
                )
            has_unretired_live = any(
                not record.retired
                and record.thread is not None
                and record.thread.is_alive()
                for record in self._tts_runtimes
            )
            step_deadline = min(deadline, loop.time() + 0.25) if has_unretired_live else deadline
            wait_tasks = [asyncio.create_task(capacity_signal.wait_change(cap_gen))]
            if life_signal is not None:
                wait_tasks.append(asyncio.create_task(life_signal.wait_change(life_gen)))
            try:
                try:
                    async with asyncio.timeout_at(step_deadline):
                        await asyncio.wait(wait_tasks, return_when=asyncio.FIRST_COMPLETED)
                except TimeoutError as exc:
                    if not has_unretired_live or loop.time() >= deadline:
                        raise TtsCapacityError(
                            "TTS runtime capacity exhausted before startup deadline"
                        ) from exc
            finally:
                for task in wait_tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*wait_tasks, return_exceptions=True)
            if check:
                check()

    def schedule_tts_switch_follow(self, *, cooldown=None, settle=None, poll=None):
        """Have the live session follow the saved "disable TTS" switch, with no reset.

        For a switch saved without the full reset of ``/api/config/core_api``
        (``/api/config/tts_mute``). Every call starts the cooldown again. Once
        the switch has stayed put that long and the session has been between
        turns for ``settle`` seconds, the TTS worker is rebuilt from the saved
        config (the silent worker while disabled), and a text session's summary
        of over-long replies, which only exists to be spoken, follows too. If
        the worker already matches (switched back within the cooldown), nothing
        is rebuilt. The conversation session is kept: nothing it was connected
        with depends on the switch, so neither the page nor a voice call is
        interrupted. With no session up nothing is done; the next start reads
        the saved switch.

        One follower task per manager, shared by later calls; ``settle`` and
        ``poll`` apply to the follower this call starts. Returns that task.
        """
        cooldown = TTS_SWITCH_COOLDOWN_SECONDS if cooldown is None else float(cooldown)
        loop = asyncio.get_running_loop()
        self._tts_switch_requests = getattr(self, "_tts_switch_requests", 0) + 1
        self._tts_switch_quiet_until = loop.time() + max(0.0, cooldown)
        task = getattr(self, "_tts_switch_follow_task", None)
        if task is None or task.done():
            task = asyncio.create_task(self._follow_tts_switch(
                settle=TTS_SWITCH_SETTLE_SECONDS if settle is None else float(settle),
                poll=TTS_SWITCH_POLL_SECONDS if poll is None else float(poll),
                retry_after=cooldown,
            ))
            self._tts_switch_follow_task = task
        return task

    async def _follow_tts_switch(self, *, settle, poll, retry_after):
        loop = asyncio.get_running_loop()
        idle_since = None
        failed = False
        ensure_stage2 = getattr(self, "_ensure_stage2_state", None)
        while True:
            try:
                lifecycle = ensure_stage2().lifecycle if callable(ensure_stage2) else None
                turn_gen = lifecycle.turn_idle.generation if lifecycle is not None else None
                life_gen = lifecycle.lifecycle_changed.generation if lifecycle is not None else None
                now = loop.time()
                quiet_left = self._tts_switch_quiet_until - now
                if quiet_left > 0:
                    idle_since = None
                    await asyncio.sleep(quiet_left)
                    continue
                if self.session is None or not self.is_active:
                    if not self.is_starting:
                        return
                    idle_since = None
                elif not self._tts_switch_turn_boundary():
                    idle_since = None
                elif idle_since is None:
                    idle_since = now
                elif now - idle_since >= settle:
                    requests = self._tts_switch_requests
                    # Strict: a file that cannot be read must not pass for "not disabled".
                    core_config = await asyncio.to_thread(self._config_manager.get_core_config, strict=True)
                    disabled = bool(core_config.get('DISABLE_TTS', False))
                    # Rechecked after that await; nothing is awaited from here to the
                    # retirement. A request saved meanwhile starts its own cooldown.
                    if (self._tts_switch_requests == requests
                            and self.session is not None and self.is_active
                            and self._tts_switch_turn_boundary()):
                        await self._apply_tts_switch_to_live_session(disabled)
                        if self._tts_switch_requests == requests:
                            return
                    idle_since = None
                    continue
                if idle_since is not None:
                    remaining_settle = max(0.0, settle - (loop.time() - idle_since))
                    wait_cap = min(poll, remaining_settle)
                else:
                    wait_cap = poll
                watched = set()
                helper_tasks = []
                preparing = getattr(self, "background_preparation_task", None)
                if isinstance(preparing, asyncio.Future) and not preparing.done():
                    watched.add(preparing)
                swap = getattr(self, "final_swap_task", None)
                if isinstance(swap, asyncio.Future) and not swap.done():
                    watched.add(swap)
                if lifecycle is not None:
                    turn_wait = asyncio.create_task(lifecycle.turn_idle.wait_change(turn_gen))
                    life_wait = asyncio.create_task(lifecycle.lifecycle_changed.wait_change(life_gen))
                    watched.update((turn_wait, life_wait))
                    helper_tasks.extend((turn_wait, life_wait))
                step_deadline = loop.time() + max(0.0, wait_cap)
                if watched:
                    try:
                        try:
                            async with asyncio.timeout_at(step_deadline):
                                await asyncio.wait(watched, return_when=asyncio.FIRST_COMPLETED)
                        except TimeoutError:
                            pass
                    finally:
                        for task in helper_tasks:
                            if not task.done():
                                task.cancel()
                        if helper_tasks:
                            await asyncio.gather(*helper_tasks, return_exceptions=True)
                else:
                    try:
                        async with asyncio.timeout_at(step_deadline):
                            await asyncio.sleep(max(0.0, wait_cap))
                    except TimeoutError:
                        pass
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[%s] TTS switch not followed in the live session", getattr(self, "lanlan_name", ""))
                if failed:
                    return
                # Once more after a cooldown: saving the same value again would
                # start no follower (the route schedules only on a change).
                failed = True
                idle_since = None
                self._tts_switch_quiet_until = max(
                    self._tts_switch_quiet_until, loop.time() + max(0.0, retry_after)
                )

    def _tts_switch_turn_boundary(self) -> bool:
        """Nothing is being said or about to be: no reply, no audio queued or playing, no start or swap."""
        if self.is_starting:
            return False
        swap = getattr(self, "final_swap_task", None)
        if getattr(self, "is_hot_swap_imminent", False) or (swap is not None and not swap.done()):
            return False
        # A pending session being prepared is built from the config read when its
        # preparation began; once it exists, the switch is applied to it too.
        preparing = getattr(self, "background_preparation_task", None)
        if preparing is not None and not preparing.done():
            return False
        if getattr(self, "tts_pending_chunks", None):
            return False
        request_queue = getattr(self, "tts_request_queue", None)
        if request_queue is not None and not request_queue.empty():
            return False
        return self._can_release_proactive()

    async def _apply_tts_switch_to_live_session(self, disabled: bool) -> bool:
        """Make the live session match ``disabled``; whether the TTS worker was rebuilt."""
        # As the sessions are built (``external_tts_enabled``): a summary of an
        # over-long reply is made only to be spoken.
        for session, use_tts in (
            (self.session, getattr(self, "use_tts", False)),
            (getattr(self, "pending_session", None), getattr(self, "pending_use_tts", None)),
        ):
            if isinstance(session, OmniOfflineClient):
                session.enable_long_response_summary = bool(use_tts) and not disabled
        if getattr(self, "_pending_tts_disabled", None) is not None:
            self._pending_tts_disabled = disabled
        retired = rebuilt = False
        runtime = self._snapshot_tts_runtime()
        if (getattr(self, "use_tts", False)
                and runtime is not None
                and self._tts_runtime_is_current(runtime)
                and runtime.thread.is_alive()
                and (getattr(self, "_tts_runtime_key", None) == ("disabled",)) != disabled):
            # As a session start does for a worker built from other settings
            # (_start_session_start_tts_if_needed). No live worker: the next
            # turn starts one from the saved config anyway.
            self._retire_tts_runtime(runtime)
            retired = True
            await self.ensure_tts_pipeline_alive()
            # A worker that cannot run beside the old one is started later by the
            # capacity recovery, once the old one has exited.
            replacement = self._snapshot_tts_runtime()
            rebuilt = replacement is not None and replacement is not runtime
        logger.info(
            "[%s] TTS switch followed in the live session: disabled=%s worker_retired=%s worker_rebuilt=%s",
            getattr(self, "lanlan_name", ""), disabled, retired, rebuilt,
        )
        return rebuilt
