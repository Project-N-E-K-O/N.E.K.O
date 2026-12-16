"""Ownership and retained retirement records for the conversation lifecycle.

An operation owns publication; a connection owns callbacks; a retirement owns
cleanup.  The handoff event deliberately precedes physical resource release.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import json
from functools import wraps

from main_logic.session_state import (
    SessionStateMachine,
    _GenerationSignal,
    begin_manager_session_start,
    bump_manager_user_session_abandon_epoch,
    end_manager_session_start,
    set_manager_session_active,
    set_manager_session_ready,
)
from ._shared import FRONTEND_START_SESSION_TIMEOUT_SECONDS, logger
from .session_records import (
    MAX_LIVE_LLM_CONNECTIONS, ConnectionRecord, Retirement, StartOperation, _start_context,
)


class SessionOwnershipMixin:
    def _ensure_stage2_state(self) -> SessionStateMachine:
        state = self.__dict__.get("_state")
        if isinstance(state, SessionStateMachine):
            return state
        fallback = self.__dict__.get("_fallback_stage2_sm")
        if fallback is None:
            lanlan_name = self.__dict__.get("lanlan_name") or ""
            fallback = SessionStateMachine(lanlan_name=str(lanlan_name))
            self.__dict__["_fallback_stage2_sm"] = fallback
        return fallback

    def _record_pre_state_write(self, field_name: str) -> None:
        if (
            not self.__dict__.get("_stage2_state_bound", False)
            and self.__dict__.get("_state") is None
        ):
            written = self.__dict__.get("_pre_state_written_fields")
            if written is None:
                written = set()
                self.__dict__["_pre_state_written_fields"] = written
            written.add(field_name)

    def _migrate_stage2_fields(
        self,
        source: SessionStateMachine,
        target: SessionStateMachine,
        written: set[str],
    ) -> None:
        if "current_speech_id" in written:
            target.turn.current_speech_id = source.turn.current_speech_id
            if source.turn.speech_generation > target.turn.speech_generation:
                target.turn.speech_generation = source.turn.speech_generation
        if "_assistant_turn_speech_id" in written:
            target.turn.assistant_turn_speech_id = source.turn.assistant_turn_speech_id
        if "_tts_done_queued_for_turn" in written:
            target.turn.tts_done_queued_for_turn = source.turn.tts_done_queued_for_turn
        if "_tts_done_pending_until_ready" in written:
            target.turn.tts_done_pending_until_ready = source.turn.tts_done_pending_until_ready
        if "_voice_turn_wrap_up_hold" in written:
            target.turn.voice_turn_wrap_up_hold = source.turn.voice_turn_wrap_up_hold
        if "is_active" in written:
            target.lifecycle.set_active(source.lifecycle.is_active)
        if "session_ready" in written:
            target.lifecycle.set_session_ready(source.lifecycle.session_ready)
        if "is_hot_swap_imminent" in written:
            target.lifecycle.set_hot_swap_imminent(source.lifecycle.is_hot_swap_imminent)
        if "_starting_session_count" in written:
            target.lifecycle.set_starting_session_count(source.lifecycle.starting_session_count)
        if "_starting_input_mode" in written:
            target.lifecycle.set_starting_input_mode(source.lifecycle.starting_input_mode)
        if "_user_session_abandon_epoch" in written:
            target.lifecycle.set_user_session_abandon_epoch(source.lifecycle.user_session_abandon_epoch)

    def _copy_stage2_state(
        self,
        source: SessionStateMachine,
        target: SessionStateMachine,
    ) -> None:
        target.turn.current_speech_id = source.turn.current_speech_id
        target.turn.assistant_turn_speech_id = source.turn.assistant_turn_speech_id
        target.turn.tts_done_queued_for_turn = source.turn.tts_done_queued_for_turn
        target.turn.tts_done_pending_until_ready = source.turn.tts_done_pending_until_ready
        target.turn.voice_turn_wrap_up_hold = source.turn.voice_turn_wrap_up_hold
        target.turn.speech_generation = source.turn.speech_generation
        target.lifecycle.set_active(source.lifecycle.is_active)
        target.lifecycle.set_session_ready(source.lifecycle.session_ready)
        target.lifecycle.set_hot_swap_imminent(source.lifecycle.is_hot_swap_imminent)
        target.lifecycle.set_starting_session_count(source.lifecycle.starting_session_count)
        target.lifecycle.set_starting_input_mode(source.lifecycle.starting_input_mode)
        target.lifecycle.set_user_session_abandon_epoch(source.lifecycle.user_session_abandon_epoch)

    @property
    def state(self):
        if "_state" not in self.__dict__:
            raise AttributeError(
                f"'{type(self).__name__}' object has no attribute 'state'"
            )
        return self.__dict__["_state"]

    @state.setter
    def state(self, value) -> None:
        prev_state = self.__dict__.get("_state")
        was_bound = self.__dict__.get("_stage2_state_bound", False)
        self.__dict__["_state"] = value
        if isinstance(value, SessionStateMachine):
            written = self.__dict__.get("_pre_state_written_fields")
            fallback = self.__dict__.get("_fallback_stage2_sm")
            if not was_bound and prev_state is None and written and fallback is not None:
                self._migrate_stage2_fields(fallback, value, written)
            self.__dict__["_stage2_state_bound"] = True
            if written is not None:
                written.clear()
            self.__dict__.pop("_pre_state_written_fields", None)
            self.__dict__.pop("_fallback_stage2_sm", None)
        else:
            # Replacing a real SM with a Stage-1-only test double (MagicMock,
            # SimpleNamespace, _ReleaseState) or clearing to None preserves live
            # Stage-2 values in _fallback_stage2_sm without ever re-opening
            # pre-state migration onto a future SessionStateMachine.
            if isinstance(prev_state, SessionStateMachine):
                lanlan_name = self.__dict__.get("lanlan_name") or prev_state.lanlan_name
                fallback = SessionStateMachine(lanlan_name=str(lanlan_name))
                self._copy_stage2_state(prev_state, fallback)
                self.__dict__["_fallback_stage2_sm"] = fallback
            if value is not None or was_bound:
                self.__dict__["_stage2_state_bound"] = True
                written = self.__dict__.get("_pre_state_written_fields")
                if written is not None:
                    written.clear()
                self.__dict__.pop("_pre_state_written_fields", None)

    @state.deleter
    def state(self) -> None:
        prev_state = self.__dict__.pop("_state", None)
        if isinstance(prev_state, SessionStateMachine):
            lanlan_name = self.__dict__.get("lanlan_name") or prev_state.lanlan_name
            fallback = SessionStateMachine(lanlan_name=str(lanlan_name))
            self._copy_stage2_state(prev_state, fallback)
            self.__dict__["_fallback_stage2_sm"] = fallback

    @property
    def current_speech_id(self):
        return self._ensure_stage2_state().turn.current_speech_id

    @current_speech_id.setter
    def current_speech_id(self, value) -> None:
        self._ensure_stage2_state().turn.current_speech_id = value
        self._record_pre_state_write("current_speech_id")

    @property
    def _assistant_turn_speech_id(self):
        return self._ensure_stage2_state().turn.assistant_turn_speech_id

    @_assistant_turn_speech_id.setter
    def _assistant_turn_speech_id(self, value) -> None:
        self._ensure_stage2_state().turn.assistant_turn_speech_id = value
        self._record_pre_state_write("_assistant_turn_speech_id")

    @property
    def _tts_done_queued_for_turn(self) -> bool:
        return self._ensure_stage2_state().turn.tts_done_queued_for_turn

    @_tts_done_queued_for_turn.setter
    def _tts_done_queued_for_turn(self, value: bool) -> None:
        self._ensure_stage2_state().turn.tts_done_queued_for_turn = bool(value)
        self._record_pre_state_write("_tts_done_queued_for_turn")

    @property
    def _tts_done_pending_until_ready(self) -> bool:
        return self._ensure_stage2_state().turn.tts_done_pending_until_ready

    @_tts_done_pending_until_ready.setter
    def _tts_done_pending_until_ready(self, value: bool) -> None:
        self._ensure_stage2_state().turn.tts_done_pending_until_ready = bool(value)
        self._record_pre_state_write("_tts_done_pending_until_ready")

    @property
    def _voice_turn_wrap_up_hold(self):
        return self._ensure_stage2_state().turn.voice_turn_wrap_up_hold

    @_voice_turn_wrap_up_hold.setter
    def _voice_turn_wrap_up_hold(self, value) -> None:
        self._ensure_stage2_state().turn.set_voice_turn_wrap_up_hold(value)
        self._record_pre_state_write("_voice_turn_wrap_up_hold")

    @property
    def is_active(self) -> bool:
        return self._ensure_stage2_state().lifecycle.is_active

    @is_active.setter
    def is_active(self, value: bool) -> None:
        self._ensure_stage2_state().lifecycle.set_active(bool(value))
        self._record_pre_state_write("is_active")

    @property
    def session_ready(self) -> bool:
        return self._ensure_stage2_state().lifecycle.session_ready

    @session_ready.setter
    def session_ready(self, value: bool) -> None:
        self._ensure_stage2_state().lifecycle.set_session_ready(bool(value))
        self._record_pre_state_write("session_ready")

    @property
    def is_hot_swap_imminent(self) -> bool:
        return self._ensure_stage2_state().lifecycle.is_hot_swap_imminent

    @is_hot_swap_imminent.setter
    def is_hot_swap_imminent(self, value: bool) -> None:
        self._ensure_stage2_state().lifecycle.set_hot_swap_imminent(bool(value))
        self._record_pre_state_write("is_hot_swap_imminent")

    @property
    def _starting_session_count(self) -> int:
        return self._ensure_stage2_state().lifecycle.starting_session_count

    @_starting_session_count.setter
    def _starting_session_count(self, value: int) -> None:
        self._ensure_stage2_state().lifecycle.set_starting_session_count(int(value))
        self._record_pre_state_write("_starting_session_count")

    @property
    def _starting_input_mode(self):
        return self._ensure_stage2_state().lifecycle.starting_input_mode

    @_starting_input_mode.setter
    def _starting_input_mode(self, value) -> None:
        self._ensure_stage2_state().lifecycle.set_starting_input_mode(value)
        self._record_pre_state_write("_starting_input_mode")

    @property
    def _user_session_abandon_epoch(self) -> int:
        return self._ensure_stage2_state().lifecycle.user_session_abandon_epoch

    @_user_session_abandon_epoch.setter
    def _user_session_abandon_epoch(self, value: int) -> None:
        self._ensure_stage2_state().lifecycle.set_user_session_abandon_epoch(int(value))
        self._record_pre_state_write("_user_session_abandon_epoch")

    def _init_session_lifecycle_state(self):
        if "_session_retirements" in self.__dict__:
            if "_connection_slot_signal" not in self.__dict__:
                self._connection_slot_signal = _GenerationSignal()
            return
        self._session_generation = 0
        self._start_operation = None
        self._session_retirements = []
        self._connection_records = []
        self._session_cleanup_tasks = set()
        self._idle_memory_barriers = set()
        self._connection_slot_signal = _GenerationSignal()

    def _get_connection_slot_signal(self) -> _GenerationSignal:
        signal = self.__dict__.get("_connection_slot_signal")
        if signal is None:
            signal = _GenerationSignal()
            self.__dict__["_connection_slot_signal"] = signal
        return signal

    def _notify_connection_slot_changed(self) -> None:
        signal = self.__dict__.get("_connection_slot_signal")
        if signal is not None:
            signal.notify()

    def _notify_lifecycle_changed(self) -> None:
        self._ensure_stage2_state().lifecycle.lifecycle_changed.notify()

    def _notify_turn_idle(self) -> None:
        self._ensure_stage2_state().notify_turn_idle_sync()

    def _current_start_request(self):
        operation = _start_context.get()
        if operation is None or operation.manager is not self or operation.finished.is_set():
            return None
        return operation

    def _check_start_operation(self, operation=None):
        operation = operation or self._current_start_request()
        if operation is not None and (
            not operation.valid or getattr(self, "_start_operation", None) is not operation
        ):
            raise asyncio.CancelledError("session start operation retired")

    def _current_start_deadline(self):
        operation = self._current_start_request()
        # Long-lived handlers inherit the start context, but startup's budget
        # stops governing recovery once publication has finished.
        return operation.deadline if operation is not None and not operation.finished.is_set() else (
            asyncio.get_running_loop().time() + FRONTEND_START_SESSION_TIMEOUT_SECONDS
        )

    async def _wait_session_end(self, task):
        """Bound the caller's wait while the manager retains physical cleanup."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + FRONTEND_START_SESSION_TIMEOUT_SECONDS
        record = next((item for item in self._session_retirements if item.task is task), None)

        def completed_result():
            try:
                return task.result()
            except Exception as exc:
                if record is None or not record.handoff_safe.is_set() or record.handoff_error is not None:
                    raise
                # Physical cleanup stays failed and owned in its resource
                # record. A safe end-then-start caller can still proceed.
                logger.warning("Session physical cleanup failed after safe handoff: %s", exc)

        if record is not None and callable(record.memory_callback):
            deadline += max(0.0, record.retry_kwargs.get("memory_settlement_timeout", 15.0))
        handoff = asyncio.create_task(record.handoff_finished.wait()) if record is not None else None
        try:
            watched = (task, handoff) if handoff is not None else (task,)
            done, _ = await asyncio.wait(
                watched, timeout=max(0, deadline - loop.time()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if task in done:
                return completed_result()
            if handoff is None or not handoff.done():
                raise TimeoutError("Session end did not reach safe handoff")
            if record.handoff_error is not None:
                raise RuntimeError("Session end handoff failed") from record.handoff_error
            # Preserve prompt physical cleanup reporting, without making
            # existing end-then-start callers depend on an uncooperative worker.
            done, _ = await asyncio.wait(
                (task,), timeout=min(2.0, max(0, deadline - loop.time())),
            )
            if task in done:
                return completed_result()
        finally:
            if handoff is not None:
                handoff.cancel()
                await asyncio.gather(handoff, return_exceptions=True)

    async def _wait_session_handoff(self, deadline):
        self._init_session_lifecycle_state()
        async with asyncio.timeout_at(deadline):
            for record in tuple(self._session_retirements):
                self._retry_session_retirement(record)
                await record.handoff_finished.wait()
                if record.handoff_error is not None and not record.handoff_safe.is_set():
                    raise RuntimeError("Session handoff failed") from record.handoff_error
                # Timeout fallback is not memory settlement. A late isolation
                # callback must run before another conversation can produce.
                if record.memory_completion is not None:
                    try:
                        await asyncio.shield(record.memory_completion)
                    except Exception as exc:
                        record.memory_boundary_sent = False
                        record.handoff_safe.clear()
                        record.handoff_error = exc
                        raise RuntimeError("Session memory settlement failed") from exc
            for completion in tuple(self._idle_memory_barriers):
                await asyncio.shield(completion)

    async def run_while_session_idle(self, callback):
        """Run ``callback`` under a session-handoff barrier only while idle.

        Returns ``(False, None)`` without invoking ``callback`` if a session is
        already active or starting. While ``callback`` executes, any incoming
        ``start_session()`` awaits ``_wait_session_handoff()`` before loading
        conversation history.
        """
        self._init_session_lifecycle_state()
        async with self.lock:
            if self.is_active or self.is_starting:
                return False, None
            completion = asyncio.get_running_loop().create_future()
            self._idle_memory_barriers.add(completion)
        try:
            result = callback()
            if inspect.isawaitable(result):
                result = await result
            return True, result
        finally:
            self._idle_memory_barriers.discard(completion)
            if not completion.done():
                completion.set_result(None)

    def _claim_start_operation(self, websocket, request_id, input_mode, deadline, *, advance_generation=True):
        self._init_session_lifecycle_state()
        generation = self._session_generation + 1
        if advance_generation:
            self._session_generation = generation
        operation = StartOperation(
            self, generation, websocket, request_id,
            input_mode, deadline, asyncio.current_task(),
            previous_session=getattr(self, "session", None),
        )
        self._start_operation = operation
        operation.pending_inputs = tuple(self.pending_input_data)
        begin_manager_session_start(self, input_mode, count=1)
        self._notify_lifecycle_changed()
        self._notify_connection_slot_changed()
        notify_tts_cap = getattr(self, "_notify_tts_capacity_changed", None)
        if callable(notify_tts_cap):
            notify_tts_cap()
        notify_tts_state = getattr(self, "_notify_tts_state_changed", None)
        if callable(notify_tts_state):
            notify_tts_state()
        return operation, _start_context.set(operation)

    async def _discard_start_reservation_inputs(self, operation):
        async with self.input_cache_lock:
            if self._start_operation is operation:
                previous_ids = {id(item) for item in operation.pending_inputs}
                self.pending_input_data[:] = [item for item in self.pending_input_data if id(item) in previous_ids]
                self._clear_pending_context_appends()

    def _consume_start_retirement_cancellation(self, error):
        task = asyncio.current_task()
        if error.args == ("session start operation retired",) and not task.cancelling():
            return True
        if error.args != ("session start retired",) or task.cancelling() > 1:
            return False
        task.uncancel()
        return True

    def _finish_start_operation(self, operation, token):
        operation.finished.set()
        operation.previous_session = None
        if self._start_operation is operation:
            end_manager_session_start(self, reset_count=True)
        self._notify_lifecycle_changed()
        self._notify_connection_slot_changed()
        notify_tts_cap = getattr(self, "_notify_tts_capacity_changed", None)
        if callable(notify_tts_cap):
            notify_tts_cap()
        notify_tts_state = getattr(self, "_notify_tts_state_changed", None)
        if callable(notify_tts_state):
            notify_tts_state()
        _start_context.reset(token)

    def _own_cleanup_task(self, coro):
        self._init_session_lifecycle_state()
        # A cleanup is not a child start phase and must not inherit publication
        # permission from the caller whose cancellation it survives.
        context = contextvars.copy_context()
        context.run(_start_context.set, None)
        task = asyncio.create_task(coro, context=context)
        self._session_cleanup_tasks.add(task)
        def completed(done):
            self._session_cleanup_tasks.discard(done)
            if not done.cancelled() and done.exception() is not None:
                logger.error("Session cleanup failed: %s", done.exception())
        task.add_done_callback(completed)
        return task

    def _connection_record(self, session):
        self._init_session_lifecycle_state()
        return next((record for record in self._connection_records
                     if record.session is session), None)

    def _register_connection(self, session):
        record = self._connection_record(session)
        if record is not None:
            return record
        record = ConnectionRecord(session, session.close, self._current_start_request())
        self._connection_records.append(record)
        return record

    async def _close_owned_session(self, session):
        """Retire a manager-owned client without changing provider close/reconnect."""
        record = self._register_connection(session)
        await asyncio.shield(self._close_connection_record(record))

    def _schedule_session_input_flush(self, reservation):
        """Replay inputs as work of the installed connection, after startup."""
        session = self.session
        record = self._register_connection(session)

        async def flush():
            while self.session is session and not record.retired:
                if getattr(self, '_starting_session_count', 0) > 0:
                    operation = record.operation
                    if (operation is self._start_operation and operation is not None
                            and operation.valid and not operation.finished.is_set()):
                        await operation.finished.wait()
                        continue
                    return  # The replacement owns the queued suffix.
                async with self.input_cache_lock:
                    idle_event = (
                        getattr(self, '_pending_input_flush_idle_event', None)
                        if getattr(self, '_pending_input_flush_active', False) else None
                    )
                if idle_event is None:
                    await self._flush_pending_input_data()
                    return
                # Keep this single reservation while another owner drains or
                # rolls back its batch, rather than completing and spinning.
                await idle_event.wait()

        context = contextvars.copy_context()
        context.run(_start_context.set, None)
        task = asyncio.create_task(flush(), context=context)
        record.callbacks.add(task)
        self._bg_tasks.add(task)

        def finished(done):
            record.callbacks.discard(done)
            self._bg_tasks.discard(done)
            should_retry = False
            if getattr(self, '_pending_input_flush_scheduled', None) is reservation:
                self._pending_input_flush_scheduled = None
                should_retry = (
                    not done.cancelled()
                    and done.exception() is None
                    and self.session is record.session
                    and not record.retired
                    and bool(self.pending_input_data)
                    and getattr(self, '_starting_session_count', 0) == 0
                    and not getattr(self, '_deferred_pending_input_flush_count', 0)
                )
                if should_retry:
                    self._pending_input_flush_scheduled = reservation
                    self._schedule_session_input_flush(reservation)
            if not done.cancelled() and done.exception() is not None:
                logger.error('Session input flush failed: %s', done.exception())

        task.add_done_callback(finished)
        return task

    def _close_connection_record(self, record, *, initiating_task=None):
        record.retired = True
        # A failed close leaves the physical state unknown and therefore keeps
        # capacity reserved. A later retirement attempt may retry the provider
        # close and release that slot only after a confirmed success.
        if record.close_task is not None and record.close_task.done() and not record.closed:
            record.close_task = None
        if record.close_task is None:
            initiating_task = initiating_task or asyncio.current_task()
            async def close():
                callbacks = tuple(record.callbacks - {initiating_task})
                for callback in callbacks:
                    if not callback.done():
                        callback.cancel()
                close_error = None
                # A cancelled handshake can still own network work. Keep its
                # slot until it has stopped, and close once more if it finished
                # after the first close attempt.
                try:
                    connecting = record.connect_task
                    if connecting is not None and not connecting.done():
                        connecting.cancel()
                        try:
                            await record.close()
                        except Exception as error:
                            # The join and the authoritative close below still
                            # have to run, or a cancelled handshake keeps
                            # writing past this boundary.
                            logger.warning('Session close before handshake join failed: %s', error)
                        await asyncio.gather(connecting, return_exceptions=True)
                    await record.close()
                except BaseException as error:
                    close_error = error
                finally:
                    # Hot-swap uses this close boundary before promotion.
                    # Provider output may run outside the receive loop, so
                    # stopping only that loop does not stop all old writes.
                    # Keep the resource registered until every other owned
                    # callback has unwound, even when provider close failed.
                    if callbacks:
                        await asyncio.gather(*callbacks, return_exceptions=True)
                    # ``closed`` is the physical-release acknowledgement used
                    # by capacity counting and pruning. If the authoritative
                    # close raised, the provider may still own a live socket;
                    # keep this record occupying its slot rather than claiming
                    # a safe handoff we cannot prove.
                    record.closed = close_error is None
                    self._notify_connection_slot_changed()
                if close_error is not None:
                    raise close_error
            record.close_task = self._own_cleanup_task(close())
        return record.close_task

    async def _connect_owned_session(self, session, *args, **kwargs):
        self._init_session_lifecycle_state()
        # Include old/prewarmed objects supplied by integrations before the
        # registry was initialized, as well as candidates still connecting.
        for existing in (getattr(self, "session", None), getattr(self, "pending_session", None)):
            if existing is not None and existing is not session:
                self._register_connection(existing)
        deadline = self._current_start_deadline()
        # Providers can opt into serialization without adding provider names
        # or routing policy to the conversation manager.
        async with asyncio.timeout_at(deadline):
            existing_record = self._connection_record(session)
            if existing_record is not None and existing_record.retired:
                raise RuntimeError('Cannot reconnect a manager-retired session')
            slot_signal = self._get_connection_slot_signal()
            retried = set()
            while True:
                slot_gen = slot_signal.generation
                live = [record for record in self._connection_records
                        if not record.closed and record is not existing_record]
                for stale in live:
                    if (stale.retired and stale not in retried
                            and (stale.close_task is None or stale.close_task.done())):
                        # Retry once per admission, not every 20ms. Failure
                        # still occupies capacity and the startup budget bounds
                        # waiting; a subsequent request may make a fresh attempt.
                        retried.add(stale)
                        self._close_connection_record(stale)
                serial = not getattr(session, 'supports_session_overlap', True) or any(
                    not getattr(record.session, 'supports_session_overlap', True) for record in live
                )
                if len(live) < (1 if serial else MAX_LIVE_LLM_CONNECTIONS):
                    break
                self._check_start_operation()
                await slot_signal.wait_change(slot_gen)
            self._check_start_operation()
            record = self._register_connection(session)
            record.connect_task = asyncio.create_task(session.connect(*args, **kwargs))
            try:
                done, _ = await asyncio.wait(
                    {record.connect_task}, timeout=max(0.0, deadline - asyncio.get_running_loop().time()),
                )
                if not done:
                    raise TimeoutError('LLM connection exceeded startup deadline')
                record.connect_task.result()
                self._check_start_operation()
            except BaseException:
                self._close_connection_record(record)
                raise

    def _bind_owned_output_callbacks(self, session):
        """Track real callback tasks so retirement can drain in-flight writes.

        Pending clients retain their preparation/control callbacks. Audible and
        memory-producing callbacks only run for the installed connection.
        """
        # Binding occurs before connect. Registration (and capacity reservation)
        # happens immediately before the actual external connect operation.
        for name in (
            "on_text_delta", "on_audio_delta", "on_audio_done", "on_new_message",
            "on_input_transcript", "on_input_transcript_with_route",
            "on_output_transcript", "on_response_done", "on_response_discarded",
            "on_repetition_detected", "on_status_message", "on_proactive_done",
            "on_thinking_active", "on_sid_rotate",
        ):
            callback = getattr(session, name, None)
            if not callable(callback) or getattr(callback, "_session_owner", None) is session:
                continue
            notify_idle = name in (
                "on_audio_done", "on_response_done", "on_response_discarded", "on_proactive_done"
            )
            @wraps(callback)
            async def guarded(*args, _callback=callback, _notify_idle=notify_idle, **kwargs):
                record = self._connection_record(session)
                if session is not self.session or (record is not None and record.retired):
                    return None
                task = asyncio.current_task()
                registered_here = record is not None and task not in record.callbacks
                if registered_here:
                    record.callbacks.add(task)
                # A message listener created during activation inherits the
                # start context. Output belongs to the installed connection.
                token = _start_context.set(None)
                try:
                    result = _callback(*args, **kwargs)
                    return await result if inspect.isawaitable(result) else result
                finally:
                    _start_context.reset(token)
                    if registered_here:
                        record.callbacks.discard(task)
                    if _notify_idle:
                        self._notify_turn_idle()
            guarded._session_owner = session
            setattr(session, name, guarded)
        # Sync callbacks keep a sync guard and their return value:
        # ``on_response_displaced`` hands back the follow-up the client awaits
        # (wrapped async it would return a coroutine, and the frontend turn
        # end it sends would be dropped). It and ``on_idle`` close or settle
        # the host's current turn, which a reply on a retired or not yet
        # installed client never owns. ``on_response_start`` stays sync so the
        # client can call it with no await inside its reply-begin section.
        for name in ('get_host_turn_id', 'on_response_displaced', 'on_idle', 'on_response_start'):
            callback = getattr(session, name, None)
            if not callable(callback) or getattr(callback, '_session_owner', None) is session:
                continue
            notify_idle = name == "on_idle"
            @wraps(callback)
            def guarded_sync(*args, _callback=callback, _notify_idle=notify_idle, **kwargs):
                record = self._connection_record(session)
                if session is not self.session or (record is not None and record.retired):
                    return None
                try:
                    return _callback(*args, **kwargs)
                finally:
                    if _notify_idle:
                        self._notify_turn_idle()
            guarded_sync._session_owner = session
            setattr(session, name, guarded_sync)

    async def _run_owned_lifecycle_callback(self, session, callback, *args, **kwargs):
        record = self._connection_record(session)
        if record is not None and record.retired:
            return
        task = asyncio.current_task()
        registered_here = record is not None and task not in record.callbacks
        if registered_here:
            record.callbacks.add(task)
        try:
            return await callback(*args, **kwargs)
        finally:
            if registered_here:
                record.callbacks.discard(task)

    def request_end_session(
        self, by_server=False, *, expected_session=None, reset_starting_count=True,
        after_memory_settlement=None, memory_settlement_timeout=15.0,
        preserve_pending_input=False,
    ):
        """Accept and bind an end request without a scheduling or lock gap."""
        self._init_session_lifecycle_state()
        session = getattr(self, "session", None)
        operation = getattr(self, "_start_operation", None)
        if expected_session is not None and expected_session is not session:
            return self._own_cleanup_task(asyncio.sleep(0))
        caller = asyncio.current_task()
        if (by_server and session is not None and operation is not None
                and operation.valid and not operation.finished.is_set()
                and session is operation.previous_session and operation.task is not caller):
            # The predecessor's delayed server end must reuse its retirement,
            # not revoke the replacement that already reserved this slot.
            reset_starting_count = False
            preserve_pending_input = True
        if (by_server and reset_starting_count and session is None
                and operation is not None and operation.valid
                and not operation.finished.is_set() and operation.task is not caller):
            # A server callback without a live target cannot retire the new
            # start's TTS handler, pending input or producer children either.
            return self._own_cleanup_task(asyncio.sleep(0))
        # Accept user intent even when teardown of these resources is already
        # owned by another end request. Starts waiting for that handoff must stop.
        if not preserve_pending_input:
            clear_stickers = getattr(self, "_clear_pending_stickers", None)
            if callable(clear_stickers):
                clear_stickers()
        if not by_server and reset_starting_count:
            bump_manager_user_session_abandon_epoch(self)
        tts = self._snapshot_tts_runtime()
        for previous in reversed(self._session_retirements):
            if previous.generation == self._session_generation and (
                previous.session is session or session is None
            ) and previous.tts is tts and (
                not reset_starting_count or previous.resets_operation
            ) and (
                not callable(after_memory_settlement)
                or previous.memory_callback is after_memory_settlement
            ):
                self._retry_session_retirement(previous)
                return previous.task
        # A server-side cleanup callback may be stale while a new start is
        # still preparing. A user end, a server end with a live target, or
        # startup's own failure cleanup can revoke that start operation.
        if reset_starting_count and operation is not None and (
            not by_server or session is not None or operation.task is caller
        ):
            operation.valid = False
            self._notify_lifecycle_changed()
            self._notify_connection_slot_changed()
            notify_tts_cap = getattr(self, "_notify_tts_capacity_changed", None)
            if callable(notify_tts_cap):
                notify_tts_cap()
            notify_tts_state = getattr(self, "_notify_tts_state_changed", None)
            if callable(notify_tts_state):
                notify_tts_state()
        retired_operation = (
            operation if reset_starting_count and operation is not None and not operation.valid else None
        )
        record = Retirement(
            self._session_generation, retired_operation,
            session, getattr(self, "websocket", None),
            getattr(self, "message_handler_task", None),
            tts, caller, bool(getattr(self, "is_active", False)),
        )
        record.resets_operation = reset_starting_count
        record.pending_inputs = tuple(self.pending_input_data) + tuple(
            getattr(self, "_pending_input_flush_batch", ())
        )
        record.memory_callback = after_memory_settlement
        record.preparation = getattr(self, 'background_preparation_task', None)
        record.swap = getattr(self, 'final_swap_task', None)
        self._session_retirements.append(record)
        if session is not None:
            connection = self._register_connection(session)
            connection.retired = True
        if record.tts is not None:
            self._retire_tts_runtime(record.tts)
        record.retry_kwargs = dict(
            by_server=by_server, reset_starting_count=reset_starting_count,
            after_memory_settlement=after_memory_settlement,
            memory_settlement_timeout=memory_settlement_timeout,
            preserve_pending_input=preserve_pending_input,
        )
        record.task = self._own_cleanup_task(self._retire_session_resources(record, **record.retry_kwargs))
        return record.task

    def _retry_session_retirement(self, record):
        # A failed isolation remains owned, but is retryable. Never pretend
        # that an exception proves physical release or a safe handoff.
        if (record.task is not None and record.task.done()
                and not record.handoff_safe.is_set()):
            record.handoff_error = None
            record.handoff_finished.clear()
            record.task = self._own_cleanup_task(self._retire_session_resources(record, **record.retry_kwargs))

    async def _retire_session_resources(
        self, record, **kwargs,
    ):
        try:
            return await self._retire_session_resources_owned(record, **kwargs)
        except BaseException as exc:
            if not record.handoff_safe.is_set() and record.handoff_error is None:
                record.handoff_error = exc
            raise
        finally:
            record.handoff_finished.set()

    async def _retire_session_resources_owned(
        self, record, *, by_server, reset_starting_count, after_memory_settlement,
        memory_settlement_timeout, preserve_pending_input,
    ):
        # Internal replacement and a user cancel can target different parts of
        # the same startup. Their state handoffs remain strictly ordered.
        for predecessor in tuple(self._session_retirements):
            if predecessor is record:
                break
            self._retry_session_retirement(predecessor)
            await predecessor.handoff_finished.wait()
        close_tasks = []
        operation = record.operation
        # Cancellation is requested before waiting. The manager retains this
        # worker even when an end/cleanup caller itself gets cancelled.
        producers = set()
        if operation is not None and not operation.finished.is_set():
            producers.update(operation.children)
            # The caller may be a receive loop whose finally waits for this
            # retirement. Fence the operation and join its phases, not that
            # long-lived caller's unrelated cleanup.
            if operation.task is not record.initiating_task:
                operation.task.cancel("session start retired")
        for task in (record.listener, record.preparation, record.swap):
            if task is not None and task is not record.initiating_task:
                producers.add(task)
        connection = self._connection_record(record.session) if record.session is not None else None
        if connection is not None:
            producers.update(connection.callbacks - {record.initiating_task})
        for task in producers:
            if not task.done():
                task.cancel()
        async with self.lock:
            owns_state = self._session_generation == record.generation and (
                self.session is record.session or (record.state_detached and self.session is None)
            )
            if owns_state:
                self.session = None
                record.state_detached = True
                set_manager_session_active(self, False)
                self._notify_lifecycle_changed()
                self._notify_turn_idle()
                if self.message_handler_task is record.listener:
                    self.message_handler_task = None
        if record.session is not None:
            from main_logic.role_runtime.runtime import session_ended

            session_ended(self, record.session)
        if connection is not None:
            close_tasks.append(self._close_connection_record(
                connection, initiating_task=record.initiating_task,
            ))
        if producers:
            # A cancellation-resistant writer is NOT handoff-safe. New starts
            # time out on their own shared deadline while this owner keeps it.
            await asyncio.gather(*producers, return_exceptions=True)
        if operation is not None and operation.task is not record.initiating_task:
            await operation.finished.wait()
        if operation is not None:
            for candidate in self._connection_records:
                if candidate.operation is operation and not candidate.closed:
                    close_tasks.append(self._close_connection_record(candidate))
        if owns_state and not record.asr_detached:
            self._reset_proactive_gate()
            self.clear_speech_playback_gains()
            try:
                await self._close_independent_asr(next_route_mode="blocked")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                record.handoff_error = exc
                logger.exception("Session ASR teardown failed before handoff: %s", exc)
                # _close_independent_asr detaches manager-owned callbacks
                # before awaiting provider cleanup. A post-detach cleanup
                # error is reported to the current end request, but it must
                # not pin the next session behind a historical failure.
            record.asr_detached = True
            owns_state = self.session is None and self._session_generation == record.generation
        if owns_state:
            if record.was_active and not record.renewal_complete:
                try:
                    await self._init_renew_status()
                    record.renewal_complete = True
                except Exception as exc:
                    record.handoff_error = exc
                    logger.exception("Session renewal failed during retirement")
                owns_state = self.session is None and self._session_generation == record.generation
        if owns_state and not record.stream_state_cleared:
            if record.was_active:
                self._activity_tracker.on_voice_mode(False)
            self._audio_stream_epoch += 1
            self._clear_audio_stream_queue("end_session")
            self._cancel_audio_stream_worker("end_session")
            self._reset_voice_echo_suppression_cache()
            async with self.input_cache_lock:
                if self._session_generation == record.generation and self.session is None:
                    if reset_starting_count or record.was_active:
                        set_manager_session_ready(self, False)
                        if not preserve_pending_input:
                            # Inputs queued for a waiting successor arrived
                            # after this end was accepted and belong to it.
                            retired_input_ids = {id(item) for item in record.pending_inputs}
                            self.pending_input_data[:] = [
                                item for item in self.pending_input_data
                                if id(item) not in retired_input_ids
                            ]
                        self._clear_pending_context_appends()
            async with self.lock:
                if reset_starting_count and self._start_operation is operation:
                    end_manager_session_start(self, reset_count=True)
            self._reset_tts_retry_state()
            self.last_time = None
            record.stream_state_cleared = True
        # Release ledger entries that pointed into the retired session's queue.
        # Prune rather than clear: a replacement session may already have
        # staged (and recorded) attachments while this teardown was awaiting.
        # That replacement case is why the prune exists, so it stays outside the
        # ``owns_state`` guard, which by this point requires ``session is None``.
        self._prune_request_staged_images()
        # TTS owns and drains its handler; physical worker exit is independent.
        if record.tts is not None:
            handler = record.tts.handler
            if handler is not None and handler is not record.initiating_task and not handler.done():
                handler.cancel()
                await asyncio.gather(handler, return_exceptions=True)
        if owns_state:
            if callable(after_memory_settlement) and not record.memory_boundary_sent:
                try:
                    if record.memory_settled:
                        # The connector already wrote this session. Retry only
                        # the failed local isolation, not terminal settlement.
                        result = after_memory_settlement()
                        if inspect.isawaitable(result):
                            await result
                        record.memory_completion = None
                    else:
                        if record.memory_completion is None or record.memory_completion.done():
                            def settled_callback():
                                record.memory_settled = True
                                return after_memory_settlement()

                            record.memory_completion = self._queue_session_end_memory_barrier(settled_callback)
                        await self._wait_for_session_end_memory_barrier(
                            record.memory_completion, after_memory_settlement,
                            timeout_seconds=memory_settlement_timeout,
                        )
                    record.memory_boundary_sent = True
                except Exception as exc:
                    record.handoff_error = exc
                    logger.exception("Session memory settlement failed during retirement")
            elif record.was_active and not callable(after_memory_settlement) and not record.memory_boundary_sent:
                self.sync_message_queue.put(self._session_end_message())
                record.memory_boundary_sent = True
            if not by_server and record.was_active and record.session is not None and not record.departure_notified:
                try:
                    await self.send_status(json.dumps({
                        "code": "CHARACTER_LEFT", "details": {"name": self.lanlan_name},
                    }))
                    record.departure_notified = True
                except Exception as exc:
                    record.handoff_error = exc
                    logger.exception("Session departure notification failed")
        if not owns_state or (
            (not record.was_active or record.renewal_complete)
            and (not callable(after_memory_settlement) or record.memory_boundary_sent)
        ):
            record.handoff_safe.set()
        record.handoff_finished.set()
        if record.tts is not None and record.tts.cleanup_task is not None:
            close_tasks.append(record.tts.cleanup_task)
        cleanup_errors = []
        if close_tasks:
            results = await asyncio.gather(*close_tasks, return_exceptions=True)
            cleanup_errors = [
                result for result in results if isinstance(result, BaseException)
            ]
        record.cleanup_complete.set()
        # Retain unresolved isolation and live resources, not a lifetime-long
        # history of closed sockets and completed operations.
        self._connection_records[:] = [item for item in self._connection_records if not item.closed]
        self._session_retirements[:] = [
            item for item in self._session_retirements
            if not item.cleanup_complete.is_set()
            or not item.handoff_safe.is_set()
            or (item.memory_completion is not None and not item.memory_completion.done())
        ]
        if record.handoff_error is not None:
            raise RuntimeError("Session end handoff failed") from record.handoff_error
        if cleanup_errors:
            raise cleanup_errors[0]
