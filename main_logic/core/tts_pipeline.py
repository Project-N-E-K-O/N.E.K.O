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
"""TTS synthesis workers and response delivery for one session manager.

TtsLifecycleMixin owns runtime records and their retirement. This coordinator
controls worker admission, queue handoff, interruptions and retry. Provider
decisions still come from the worker registry through the core facade.
"""

import asyncio
import json

from main_logic import core as _core_facade

from ._collaborator import SessionCollaborator
from ._shared import logger
from .tts_records import TtsRuntimeRecord


class TtsPipelineCoordinator(SessionCollaborator):
    """TTS worker lifecycle, interrupt acknowledgements and response delivery."""

    __slots__ = ()
    _slot = "_tts_pipeline"

    async def _clear_tts_pipeline(self, *, still_owned=None):
        """Clear the TTS request/response queues and pending caches, stopping the current synthesis.

        Gate is on worker liveness, not ``host.use_tts``: mirror channel
        (e.g. ``mirror_assistant_speech``) feeds the project TTS pipeline
        regardless of ``use_tts``, so a Realtime native voice session
        (``use_tts=False``) can still have a live worker that needs
        interrupting on ``interrupt_audio``.

        The two TTS-done flags are NOT reset together, because they are not
        paired with the same thing — see the comments at each reset.

        Three steps, for a caller that must tell the frontend in between (a
        final discard: no audio of the discarded reply may arrive after its
        notice): ``_interrupt_tts_now`` (synchronous),
        ``_let_tts_interrupt_land`` (audio a handler already held goes out,
        what leaked meanwhile is dropped) and ``_finish_tts_clear``.
        ``still_owned``, when given, is rechecked before draining leaked
        responses and again under ``tts_cache_lock`` before clearing pending
        caches. A speech id change during this clear always leaves successor
        audio alone and returns False. Otherwise preserve the legacy None result.
        """
        host = self._host
        speech_id = getattr(host, "current_speech_id", None)
        interrupt = host._interrupt_tts_now()

        def owns_speech():
            return getattr(host, "current_speech_id", None) == speech_id and (
                still_owned is None or still_owned()
            )

        await host._let_tts_interrupt_land(interrupt, still_owned=owns_speech)
        await host._finish_tts_clear(interrupt, still_owned=owns_speech)
        if getattr(host, "current_speech_id", None) != speech_id:
            return False

    @staticmethod
    def _drain_tts_responses(response_queue, runtime=None) -> None:
        # A cancelled handler still owns its executor's blocking get().
        # Discard audio, preserve handler-exit wakeups, and resolve (or preserve)
        # interrupt acknowledgements so concurrent interrupts never swallow acks.
        wakeups = []
        resolve_ack = (
            getattr(runtime, "resolve_interrupt_ack", None)
            if runtime is not None
            else None
        )
        while not response_queue.empty():
            try:
                item = response_queue.get_nowait()
            except Exception:
                break
            if isinstance(item, tuple) and len(item) == 2:
                if item[0] == "__handler_exit__":
                    wakeups.append(item)
                    continue
                if item[0] == "__interrupt_ack__":
                    if callable(resolve_ack):
                        resolve_ack(item[1])
                    else:
                        wakeups.append(item)
                    continue
        for item in wakeups:
            response_queue.put_nowait(item)

    def _interrupt_tts_now(self):
        """The synchronous first half of ``_clear_tts_pipeline``: interrupt
        the worker and drop the audio already queued for the frontend.

        Returns what ``_finish_tts_clear`` needs, or None when this output is
        not current (nothing to clear).
        """
        from . import tts_runtime as bridge

        host = self._host
        # ``_tts_done_queued_for_turn`` pairs with ``__interrupt__`` below: enqueueing invalidates
        # previous turn's done sentinel, and this flag alone records that this turn's sentinel is queued.
        # Therefore reset as part of interrupt, before the first await
        # (sleep in _finish_tts_clear). This function is synchronous, so cancellation cannot
        # intervene, making both atomic. After-await clearing (historically each caller cleared after
        # await returned) leaves worker-interrupted / bookkeeping-still-queued residue if cancellation arrives at sleep,
        # causing next turn's ``_request_tts_done_locked`` to
        # return 'already' early, preventing flush sentinel enqueue forever; exactly
        # what handle_new_message's two reset lines intended to prevent.
        #
        # ``_tts_done_pending_until_ready`` must not move earlier with it: it pairs with
        # ``tts_pending_chunks`` ('text not flushed yet; replay done afterward'),
        # both cleared in tts_cache_lock at _finish_tts_clear's end. Moving only flag
        # while retaining chunks allows sleep cancellation to leave the opposite partial state:
        # when ready, ``_flush_tts_pending_chunks`` requeues stale chunks,
        # but skips done replay because flag is False, leaving synthesis unflushed.
        # Therefore keep it in the latter section. Preserve caller resets after _clear_tts_pipeline returns:
        # they guard concurrent True assignment during sleep, separate from this
        # cancellation residue.
        runtime = host._snapshot_tts_runtime()
        request_queue = host.tts_request_queue
        response_queue = host.tts_response_queue
        pending_chunks = host.tts_pending_chunks
        session = getattr(host, "session", None)
        speech_id = getattr(host, "current_speech_id", None)
        # A retired installed runtime can still own fallback replay. Clear
        # that conversation output, but never accept a stale worker callback.
        if not host._tts_output_is_current():
            return None

        bridge.set_manager_tts_done_flags(host, queued=False)
        # Interruption invalidates everything this turn, including not-yet-due idle soft flush; cancel synchronously before
        # first await too, atomically with __interrupt__ enqueue.
        host._cancel_tts_soft_flush()
        host._cancel_game_speech_completion_wait()
        host._clear_game_speech_correlation()
        bridge.GAME_SPEECH_AUDIO_CACHE.discard_owner(host)
        interrupted = False
        interrupt_gen = None
        if host._tts_runtime_is_current(runtime) and host.tts_thread and host.tts_thread.is_alive():
            host._drain_tts_responses(response_queue, runtime=runtime)
            next_gen = getattr(runtime, "next_interrupt_generation", None)
            if callable(next_gen):
                interrupt_gen = next_gen()
            try:
                request_queue.put(("__interrupt__", interrupt_gen))
            except Exception as e:
                interrupt_gen = None
                logger.warning(f"⚠️ 发送TTS中断信号失败: {e}")
            host._reset_tts_stream_normalizer()
            interrupted = True
        return runtime, response_queue, pending_chunks, session, speech_id, interrupted, interrupt_gen

    async def _let_tts_interrupt_land(self, interrupt, still_owned=None) -> None:
        """Wait for an interrupt from ``_interrupt_tts_now`` to land, then drop
        the audio the old synthesizer leaked meanwhile.

        A response handler that had already taken an audio item off the queue
        sends it in this wait, so it reaches the frontend ahead of anything
        sent after this returns. ``still_owned``, when given, is rechecked
        before the drop: a caller taken over in the wait leaves the queue to
        its taker.
        """
        from . import tts_runtime as bridge

        host = self._host
        if interrupt is None:
            return
        runtime = interrupt[0]
        response_queue = interrupt[1]
        interrupted = interrupt[5]
        interrupt_gen = interrupt[6] if len(interrupt) > 6 else None
        if not interrupted:
            return
        register_waiter = getattr(runtime, "register_interrupt_ack_waiter", None)
        discard_waiter = getattr(runtime, "discard_interrupt_ack_waiter", None)
        if (
            callable(register_waiter)
            and isinstance(interrupt_gen, int)
            and not isinstance(interrupt_gen, bool)
            and interrupt_gen > 0
        ):
            waiter = register_waiter(interrupt_gen)
            if waiter.is_set():
                # Already acknowledged or retired: yield once so a response
                # handler that already dequeued an audio item flushes it ahead
                # of any discard notice sent by the caller.
                await asyncio.sleep(0)
            else:
                try:
                    async with asyncio.timeout(bridge.TTS_INTERRUPT_ACK_TIMEOUT_SECONDS):
                        await waiter.wait()
                except TimeoutError:
                    pass
                finally:
                    if callable(discard_waiter):
                        discard_waiter(interrupt_gen, waiter)
        else:
            # Compatibility fallback for minimal test doubles without TtsRuntimeRecord.
            await bridge.asyncio.sleep(0.02)
        if still_owned is None or still_owned():
            host._drain_tts_responses(response_queue, runtime=runtime)

    async def _finish_tts_clear(self, interrupt, *, still_owned=None) -> None:
        """The last step of ``_clear_tts_pipeline``, given what
        ``_interrupt_tts_now`` returned: the pending caches."""
        from . import tts_runtime as bridge

        host = self._host
        if interrupt is None:
            return
        runtime, response_queue, pending_chunks, session, speech_id = interrupt[:5]
        async with host.tts_cache_lock:
            owns_queues = (runtime is getattr(host, "_tts_runtime", None)
                           and response_queue is host.tts_response_queue)
            owns_transferred_replay = (
                runtime is not None and runtime.retired
                and host.tts_pending_chunks is pending_chunks
                and getattr(host, "session", None) is session
                and getattr(host, "current_speech_id", None) == speech_id
            )
            # Fallback can install its successor while this interrupt waits
            # for the cache lock. Follow only the unchanged turn's transferred
            # replay list; a replacement cache still belongs to its new owner.
            if (not (owns_queues or owns_transferred_replay)
                    or not host._tts_output_is_current()):
                return
            if still_owned is not None and not still_owned():
                # Successor speech already took over: prune only chunks belonging
                # to the interrupted speech_id and preserve successor state.
                if speech_id is not None:
                    host.tts_pending_chunks[:] = [
                        chunk for chunk in host.tts_pending_chunks
                        if chunk[0] != speech_id
                    ]
                    if speech_id != getattr(host, "current_speech_id", None):
                        if speech_id == getattr(host, "_tts_replay_speech_id", None):
                            host._reset_tts_replay_state()
                        host._discard_pending_ai_voice_echo(speech_id=speech_id)
                return
            host.tts_pending_chunks.clear()
            # Clear queued again: during the 20ms above, concurrent paths (finish_proactive_delivery,
            # etc.) may see False, enqueue their own sentinel, and set it True. That
            # sentinel is after __interrupt__ but before this turn's subsequent text and is already invalid;
            # leaving bookkeeping True makes later text's done request return 'already' early,
            # preventing this retry turn's final sentinel. handle_new_message and related paths use callers
            # post-return resets to guard this, unlike discard/takeover paths; centralize the fallback
            # here so all five callers get the same guarantee.
            bridge.reset_manager_tts_done(host)
            host._reset_tts_replay_state()
            # Drop only queued-but-unconfirmed TTS text. Already-confirmed
            # audio may still be echoed by STT shortly after an interrupt.
            host._discard_pending_ai_voice_echo()

    @property
    def is_tts_pipeline_ready(self) -> bool:
        """Light health check: TTS worker thread alive and ready, no orchestration."""
        return bool(
            self._host.tts_thread
            and self._host.tts_thread.is_alive()
            and self._host.tts_ready
        )

    async def _stop_tts_response_handler(self, *, deadline=None) -> None:
        """Stop the handler bound to the current response queue.

        ``tts_response_handler`` captures ``tts_response_queue`` when its task
        starts. Replacing a worker also replaces that queue, so the old handler
        must be cancelled before a replacement worker/handler pair is created.
        """
        from . import tts_runtime as bridge

        host = self._host
        handler_task = host.tts_handler_task
        handler_queue = getattr(host, "_tts_handler_response_queue", None)
        runtime = host._snapshot_tts_runtime()
        if handler_task is not None and not handler_task.done():
            if handler_queue is host.tts_response_queue:
                bridge.GAME_SPEECH_AUDIO_CACHE.discard_owner(host)
            if not handler_task.cancelling():
                handler_task.cancel()
            timeout = (
                bridge.TTS_FRAME_WRITE_TIMEOUT_SECONDS
                + bridge.TTS_SOCKET_CLOSE_TIMEOUT_SECONDS
                + bridge.TTS_HANDLER_CANCEL_GRACE_SECONDS
            )
            if deadline is not None:
                timeout = min(timeout, max(0, deadline - asyncio.get_running_loop().time()))
            try:
                await asyncio.wait_for(
                    asyncio.shield(handler_task),
                    timeout=timeout,
                )
            except asyncio.CancelledError:
                if not handler_task.done() or asyncio.current_task().cancelling():
                    raise
            except asyncio.TimeoutError:
                if runtime is not None and runtime.handler is handler_task:
                    # Fence output and retain physical cleanup after the
                    # optional startup wait has exhausted its own budget.
                    host._retire_tts_runtime(runtime)
                    if host.tts_handler_task is handler_task:
                        host.tts_handler_task = None
                        if getattr(host, "_tts_handler_response_queue", None) is handler_queue:
                            host._tts_handler_response_queue = None
                raise TimeoutError("TTS response handler did not stop before handoff")
        if host.tts_handler_task is handler_task:
            host.tts_handler_task = None
            if getattr(host, "_tts_handler_response_queue", None) is handler_queue:
                host._tts_handler_response_queue = None

    def _start_tts_response_handler(self):
        """Start one handler and bind its ownership to the captured response queue."""
        from . import tts_runtime as bridge

        host = self._host
        runtime = host._snapshot_tts_runtime()
        if not host._tts_runtime_is_current(runtime):
            raise RuntimeError("Cannot start a handler for retired TTS runtime")
        token = bridge.tts_output_runtime.set(runtime)
        try:
            task = asyncio.create_task(host.tts_response_handler())
        finally:
            bridge.tts_output_runtime.reset(token)
        host.tts_handler_task = task
        host._tts_handler_response_queue = host.tts_response_queue
        if runtime is not None:
            runtime.handler = task
        return task

    async def ensure_tts_pipeline_alive(self, *, deadline=None) -> None:
        """Light TTS startup helper: spawn worker + handler task if not alive.

        Does NOT wait for ``__ready__`` — callers that need confirmed-ready
        must poll :attr:`is_tts_pipeline_ready` themselves.  Callers that
        only need ``tts_pending_chunks`` to eventually drain do not need
        to wait at all (the handler picks up pending chunks once
        ``tts_ready`` flips).
        """
        from . import tts_runtime as bridge

        host = self._host
        runtime = host._snapshot_tts_runtime()
        if not (host.tts_thread and host.tts_thread.is_alive()
                and host._tts_runtime_is_current(runtime)):
            # A live handler can still be blocked on the response queue owned
            # by a worker that was shut down for native Realtime voice. It must
            # not survive across the fresh queues created by _start_tts_thread.
            current_request = getattr(host, "_current_start_request", None)
            operation = current_request() if current_request else None
            recovering = deadline is None and operation is None
            if recovering and runtime is not None:
                # A turn must not wait on retired workers. Retirement retains
                # the old handler; its fenced output cannot reach fresh queues.
                host._retire_tts_runtime(runtime)
                if host.tts_handler_task is runtime.handler:
                    host.tts_handler_task = None
                    host._tts_handler_response_queue = None
            else:
                await host._stop_tts_response_handler(deadline=deadline)
            check = getattr(host, "_check_start_operation", None)
            if recovering:
                check = None
            if check:
                check()
            worker = host._resolve_tts_worker_spec()[0] if hasattr(host, "_config_manager") else None
            try:
                await host._wait_tts_capacity(
                    asyncio.get_running_loop().time() if recovering else deadline,
                    worker=worker,
                )
            except bridge.TtsCapacityError:
                if not recovering:
                    raise
                host.tts_ready = False
                host._schedule_tts_capacity_recovery()
                return
            if check:
                check()
            # Another lazy startup may have installed a healthy worker while
            # this caller was waiting for the handler or a capacity slot.
            runtime = host._snapshot_tts_runtime()
            if host.tts_thread and host.tts_thread.is_alive() and host._tts_runtime_is_current(runtime):
                if host.tts_handler_task is None or host.tts_handler_task.done():
                    host._start_tts_response_handler()
                return
            try:
                host._start_tts_thread(
                    preserve_provider_exclusions=bool(
                        getattr(host, "_tts_excluded_provider_keys", frozenset())
                    )
                )
            except bridge.TtsCapacityError:
                if not recovering:
                    raise
                host.tts_ready = False
                host._schedule_tts_capacity_recovery()
                return
        if host.tts_handler_task is None or host.tts_handler_task.done():
            host._start_tts_response_handler()

    def _start_tts_thread(self, *, preserve_provider_exclusions: bool = False):
        """Create and start the TTS worker thread.

        Selects the worker by voice_id / core_api_type, resolves the api_key,
        creates fresh request/response Queues and starts the daemon thread.
        tts_ready is reset to False around the call; the new worker must send
        __ready__ again.
        """
        from . import tts_runtime as bridge

        host = self._host
        check = getattr(host, "_check_start_operation", None)
        if check:
            check()
        # Admission before retirement only enforces the total resource cap.
        # Exclusive workers must first receive shutdown, then pass the
        # worker-specific check below after their physical exit.
        if host._live_tts_runtime_count() >= bridge.MAX_LIVE_TTS_RUNTIMES:
            host._tts_capacity_exhausted = True
            notify_tts_state = getattr(host, "_notify_tts_state_changed", None)
            if callable(notify_tts_state):
                notify_tts_state()
            raise bridge.TtsCapacityError("TTS worker capacity is still occupied")
        old_runtime = host._snapshot_tts_runtime()
        if old_runtime is not None and not old_runtime.retired:
            host._retire_tts_runtime(old_runtime)
        host._tts_capacity_exhausted = False
        # Reset readiness; new worker requires a fresh handshake.
        host.tts_ready = False
        host._tts_runtime_key = None
        if not preserve_provider_exclusions:
            host._tts_excluded_provider_keys = frozenset()
            host._tts_fallback_uses_default_voice = False

        # Check whether TTS is disabled.
        tts_worker, api_key, route_voice_id, provider_key, disabled, tts_config = (
            host._resolve_tts_worker_spec()
        )
        if host._live_tts_runtime_count() >= host._tts_capacity_limit(tts_worker):
            host._tts_capacity_exhausted = True
            notify_tts_state = getattr(host, "_notify_tts_state_changed", None)
            if callable(notify_tts_state):
                notify_tts_state(old_runtime)
            raise bridge.TtsCapacityError("TTS worker requires prior runtime to exit")
        if disabled:
            logger.info("TTS 已被用户禁用, 使用 dummy worker")
        host._tts_completion_supported = host._tts_worker_supports_completion(
            tts_worker,
            provider_key,
            tts_config,
        )
        host._tts_audio_output_supported = host._tts_completion_supported

        # Enable streaming text normalization according to actual selected TTS provider class.
        # ws_bistream (qwen / step / cosyvoice) sends fragments directly for server processing;
        # normalizer pending_spaces delays and CJK-boundary space removal would disrupt delivery cadence.
        # http_sentence (cogtts / gemini / openai / minimax) splits sentences client-side
        # and needs clean text, making normalization useful.
        # Note: 'free' is absent from registry → meta None → fallthrough enables normalizer,
        # because overseas free uses Gemini and needs CJK space cleanup.
        meta = bridge.TTS_PROVIDER_REGISTRY.get(provider_key) if provider_key else None
        host._tts_normalize_enabled = not meta or meta.category != "ws_bistream"
        # Send text-idle soft flush only to workers recognizing this sentinel (capability in registry).
        host._tts_soft_flush_supported = bool(meta and meta.soft_flush)
        # Read off the worker callable rather than the registry: 'free' runs the
        # Step protocol but is deliberately absent from TTS_PROVIDER_REGISTRY.
        # Unwraps functools.partial (ElevenLabs binds its base URL that way).
        host._tts_preconnect_supported = bridge.worker_supports_preconnect(tts_worker)
        host._cancel_tts_soft_flush()
        host._tts_replay_progress_supported = bool(
            meta and meta.category == "http_sentence"
        )

        host.tts_request_queue = bridge.Queue()
        host.tts_response_queue = bridge.Queue()

        host.tts_thread = bridge.Thread(
            target=tts_worker,
            args=(host.tts_request_queue, host.tts_response_queue, api_key, route_voice_id),
            daemon=True,
        )
        host._tts_active_provider_key = provider_key
        host._tts_runtime_key = host._build_tts_runtime_key()
        runtime = bridge.TtsRuntimeRecord(
            host.tts_thread, host.tts_request_queue, host.tts_response_queue,
            supports_runtime_overlap=bool(getattr(tts_worker, "supports_runtime_overlap", True)),
        )
        if meta and meta.end_timeout_seconds is not None:
            # Some local synthesis backends need a larger browser drain budget
            # while the worker waits for its end signal plus one frame write.
            runtime.audio_done_timeout_ms = int(
                1000 * (meta.end_timeout_seconds + bridge.TTS_FRAME_WRITE_TIMEOUT_SECONDS)
            )
        host._tts_runtimes.append(runtime)
        host._tts_runtime = runtime
        try:
            host.tts_thread.start()
        except BaseException:
            host._retire_tts_runtime(runtime)
            raise
        notify_tts_state = getattr(host, "_notify_tts_state_changed", None)
        if callable(notify_tts_state):
            if old_runtime is not None:
                notify_tts_state(old_runtime)
            notify_tts_state(runtime)

    def _activate_configured_tts_fallback(self, failure_stage: str) -> bool:
        """Exclude a failed configured provider and restart with existing order."""
        from . import tts_runtime as bridge

        host = self._host
        if not host._tts_output_is_current():
            return False
        failed_provider = getattr(host, "_tts_active_provider_key", None)
        if not _core_facade.tts_provider_falls_back_on_failure(failed_provider):
            return False

        excluded = frozenset(getattr(host, "_tts_excluded_provider_keys", frozenset()))
        if failed_provider in excluded:
            return False

        if host._live_tts_runtime_count() >= bridge.MAX_LIVE_TTS_RUNTIMES:
            host._tts_capacity_exhausted = True
            notify_tts_state = getattr(host, "_notify_tts_state_changed", None)
            if callable(notify_tts_state):
                notify_tts_state()
            raise bridge.TtsCapacityError("TTS fallback cannot exceed live worker capacity")

        # The ledger is authoritative after response.done: some realtime paths
        # rotate ``current_speech_id`` before trailing TTS audio has finished.
        # current_speech_id may rotate before response stream ends, while old worker's final audio is still processing;
        # prefer ledger speech_id to avoid missing entire-turn replay on finalization failure.
        active_speech_id = getattr(host, "_tts_replay_speech_id", None)
        if active_speech_id is None:
            active_speech_id = getattr(host, "current_speech_id", None)

        # Only replay the active utterance. A new turn can be cached while a late
        # error from the superseded worker is still arriving on the old queue.
        # Replay current turn only; late old-worker errors must not inject previous-turn text into new replies.
        replay_chunks = [
            item
            for item in getattr(host, "_tts_replay_chunks", ())
            if active_speech_id is None or item[0] == active_speech_id
        ]
        pending_chunks = [
            item
            for item in getattr(host, "tts_pending_chunks", ())
            if active_speech_id is None or item[0] == active_speech_id
        ]
        replay_done = bool(
            getattr(host, "_tts_replay_done", False)
            or getattr(host, "_tts_done_queued_for_turn", False)
            or getattr(host, "_tts_done_pending_until_ready", False)
        )
        audio_emitted = bool(getattr(host, "_tts_replay_audio_emitted", False))
        held_text = ""
        if audio_emitted:
            # What is replayed below is text already stripped. The stripper starts afresh, so it is told about a code
            # block that is under way: otherwise it would read the rest of it, or take its end for a new one.
            if pending_chunks or not replay_done:
                held_text = getattr(getattr(host, "_tts_markdown_stripper", None), "held", "")
            if getattr(host, "_tts_replay_progress_supported", False):
                # HTTP sentence workers acknowledge per-sentence progress: remove played sentences from ledger; if a failed sentence
                # emitted partial audio, skip only that sentence and send remaining complete ones to fallback provider.
                replay_chunks = [
                    item
                    for item in getattr(host, "_tts_replay_sent_chunks", ())
                    if active_speech_id is None or item[0] == active_speech_id
                ]
                replay_done = bool((replay_chunks or pending_chunks) and replay_done)
                logger.warning(
                    "自定义 TTS API 已输出部分音频，仅重放未确认的后续文本"
                )
            else:
                # WS bidirectional protocol has no text-to-audio position acknowledgements, so exact suffix cannot be safely inferred.
                replay_chunks = []
                replay_done = bool(pending_chunks and replay_done)
                logger.warning(
                    "自定义 TTS API 已输出部分音频，跳过当前句重放以避免重复播报"
                )

        # Excluding one failed provider lets get_tts_worker reuse every existing
        # fallback rule below it; no fallback provider or priority is hardcoded.
        # Exclude only failures, then call existing dispatcher; add/reorder no fallback options.
        host._tts_excluded_provider_keys = excluded | {failed_provider}
        if _core_facade.tts_provider_uses_configured_preset_voice(failed_provider):
            host._tts_fallback_uses_default_voice = True
        # Replacement worker does not inherit failed provider's error codes or notification counts.
        host._last_tts_error_code = ''
        host._tts_retry_notify_count = 0
        old_runtime = host._snapshot_tts_runtime()
        if old_runtime is not None:
            host._retire_tts_runtime(old_runtime, stop_handler=False)
        else:
            host.tts_request_queue.put(("__shutdown__", None))

        logger.warning(
            "自定义 TTS API provider=%s 在%s阶段失败；开始按既有顺序选择保底 provider",
            failed_provider,
            failure_stage,
        )
        # Once ready, rebuild this turn from original text; never reuse failed preset's
        # voice ID/credentials. Character config stays unchanged; next session may retry the provider.
        if held_text:
            replay_chunks = [*replay_chunks, (active_speech_id, held_text)]
        host.tts_pending_chunks = replay_chunks + pending_chunks
        host._reset_tts_replay_state()
        bridge.set_manager_tts_done_flags(host, queued=False, pending=bool(replay_done))
        host._reset_tts_stream_normalizer()
        host._start_tts_thread(preserve_provider_exclusions=True)
        logger.warning(
            "自定义 TTS API 已回退: failed_provider=%s fallback_provider=%s",
            failed_provider,
            host._tts_active_provider_key or "default",
        )
        return True

    async def _activate_configured_tts_fallback_after_capacity(
        self, failure_stage: str, runtime: TtsRuntimeRecord | None,
        *, fallback_prepared: bool = False,
    ) -> bool:
        """Wait for real worker exits before retrying the existing fallback."""
        from . import tts_runtime as bridge

        host = self._host
        expected_session = getattr(host, "session", None)
        expected_use_tts = getattr(host, "use_tts", None)
        deadline_getter = getattr(host, "_current_start_deadline", None)
        deadline = deadline_getter() if callable(deadline_getter) else None
        loop = asyncio.get_running_loop()
        deadline = min(deadline or float("inf"), loop.time() + 15.0)
        for _ in range(3):
            try:
                if fallback_prepared:
                    host._start_tts_thread(preserve_provider_exclusions=True)
                    return True
                return host._activate_configured_tts_fallback(failure_stage)
            except bridge.TtsCapacityError:
                if (
                    getattr(host, "session", None) is not expected_session
                    or getattr(host, "use_tts", None) != expected_use_tts
                ):
                    return False
                if host._tts_runtime_is_current(runtime):
                    # The first capacity check has not touched the provider or
                    # replay ledger; retry the complete fallback after cleanup.
                    waiting_for_retirement = False
                elif (
                    runtime is not None and runtime.retired
                    and getattr(host, "_tts_runtime", None) is runtime
                    and getattr(host, "tts_thread", None) is runtime.thread
                    and bridge.tts_output_runtime.get() is runtime
                ):
                    # A non-overlapping replacement may reject the old worker
                    # after fallback has already retired it and saved replay.
                    waiting_for_retirement = True
                else:
                    return False
                blocked = tuple(
                    record for record in host._tts_runtimes
                    if record.retired and record.thread is not None
                    and record.thread.is_alive()
                )
                cleanup_tasks = tuple(
                    task for record in blocked
                    if (task := host._schedule_tts_cleanup(record)) is not None
                )
                if not cleanup_tasks:
                    raise
                host._tts_capacity_exhausted = False
                # Retirement can precede replacement admission. Keep the
                # waiting handler's ownership visible to startup polling.
                fallback_task = asyncio.current_task()
                if runtime is not None:
                    runtime.fallback_task = fallback_task
                try:
                    await asyncio.wait_for(
                        asyncio.gather(
                            *(asyncio.shield(task) for task in cleanup_tasks),
                            return_exceptions=True,
                        ),
                        timeout=max(0, deadline - loop.time()),
                    )
                except asyncio.TimeoutError as error:
                    if (
                        getattr(host, "session", None) is not expected_session
                        or getattr(host, "use_tts", None) != expected_use_tts
                        or getattr(host, "_tts_runtime", None) is not runtime
                        or (runtime is not None and
                            getattr(host, "tts_thread", None) is not runtime.thread)
                    ):
                        return False
                    host.tts_ready = False
                    # Bound this handler's wait, while retaining fallback/replay
                    # ownership for capacity released after its deadline.
                    host._schedule_tts_capacity_recovery(
                        fallback_stage=failure_stage,
                        fallback_prepared=waiting_for_retirement,
                    )
                    raise bridge.TtsCapacityError("TTS fallback capacity did not clear") from error
                finally:
                    if runtime is not None and runtime.fallback_task is fallback_task:
                        runtime.fallback_task = None
                    notify_tts_state = getattr(host, "_notify_tts_state_changed", None)
                    if callable(notify_tts_state):
                        notify_tts_state(runtime)
                if (
                    getattr(host, "session", None) is not expected_session
                    or getattr(host, "use_tts", None) != expected_use_tts
                    or getattr(host, "_tts_runtime", None) is not runtime
                    or (waiting_for_retirement and
                        getattr(host, "tts_thread", None) is not runtime.thread)
                    or (not waiting_for_retirement and
                        not host._tts_runtime_is_current(runtime))
                ):
                    return False
                fallback_prepared = waiting_for_retirement
        raise bridge.TtsCapacityError("TTS fallback capacity remained occupied")

    def _reset_tts_retry_state(self):
        """Cancel pending TTS respawn task and clear error/cooldown state.

        Safe to call whether or not a session is active.  When called from
        within an ``async with host.lock`` block the cancellation of
        ``_tts_respawn_task`` is race-free; outside the lock the worst case
        is a harmless double-cancel.
        """
        from . import tts_runtime as bridge

        host = self._host
        if host._tts_respawn_task and not host._tts_respawn_task.done():
            host._tts_respawn_task.cancel()
            host._tts_respawn_task = None
        host._last_tts_error_code = ''
        host._last_tts_respawn_time = 0.0
        host._tts_retry_notify_count = 0
        host._tts_rate_limit_backoff_level = 0
        host._tts_rate_limit_retry_at = 0.0
        host._tts_quota_blocked = False
        host._tts_quota_stale_speech_ids = None
        host._tts_quota_from_server_close = False
        notified_error_keys = getattr(host, "_tts_notified_error_keys", None)
        if notified_error_keys is not None:
            notified_error_keys.clear()
        bridge.reset_manager_tts_done(host)
        host._cancel_tts_soft_flush()
        host._tts_fallback_uses_default_voice = False
        host._reset_tts_replay_state()
        host._tts_active_provider_key = None
        host._tts_excluded_provider_keys = frozenset()

    async def _teardown_tts_runtime(self, handler_task_ref, thread_ref,
                                     req_queue_ref, resp_queue_ref):
        """Retire only the captured resources; caller cancellation leaves cleanup owned."""
        from . import tts_runtime as bridge

        host = self._host
        host._init_tts_lifecycle_state()
        runtime = next((record for record in host._tts_runtimes
                        if record.thread is thread_ref
                        and record.request_queue is req_queue_ref
                        and record.response_queue is resp_queue_ref), None)
        if runtime is None:
            runtime = bridge.TtsRuntimeRecord(thread_ref, req_queue_ref, resp_queue_ref)
            runtime.handler = handler_task_ref
            host._tts_runtimes.append(runtime)
        elif runtime.handler is None:
            runtime.handler = handler_task_ref
        host._retire_tts_runtime(runtime)
        if (req_queue_ref is getattr(host, "tts_request_queue", None)
                and resp_queue_ref is getattr(host, "tts_response_queue", None)):
            # Direct teardown still owns this runtime's game completion slot.
            # Do this before suspending; a retired runtime's later thread exit
            # must never clear a replacement's completion or correlation.
            host._cancel_game_speech_completion_wait()
            host._clear_game_speech_correlation()
        # The timeout bounds this caller, not the owned worker lifetime. A live
        # timed-out thread stays registered and continues consuming its slot.
        try:
            await asyncio.wait_for(asyncio.shield(runtime.cleanup_task), 2.0)
        except asyncio.TimeoutError:
            logger.warning("TTS worker cleanup remains registered after timeout")

    def _respawn_tts_worker(self, *, timed: bool = False):
        """Respawn the TTS worker when its thread is detected dead, without blocking for readiness.

        Once the new worker is ready it sends the __ready__ signal through
        response_queue; tts_response_handler receives it and calls
        _flush_tts_pending_chunks to flush the cache.

        Rate limit: at most one respawn per 12 seconds, avoiding a reconnect
        storm when the service is completely down. After a server rate-limit
        rejection no respawn starts before the backoff deadline recorded at
        the rejection, so per-reply respawns cannot outpace the timed backoff.
        ``timed`` marks the scheduled backoff respawn itself, which alone gets
        a small tolerance for asyncio timers waking a clock tick early.
        """
        from . import tts_runtime as bridge

        host = self._host
        if not host._tts_output_is_current() or getattr(host, "_tts_capacity_exhausted", False):
            return
        runtime = host._snapshot_tts_runtime()
        # A retired worker still owns capacity, but no longer serves this
        # session. The capacity gate below decides whether a replacement fits.
        if host.tts_thread and host.tts_thread.is_alive() and not (runtime and runtime.retired):
            return

        # Skip respawn directly if last error must not retry automatically.
        if host._last_tts_error_code in bridge.NO_RETRY_TTS_CODES:
            logger.warning(f"⚠️ _respawn_tts_worker: 上次错误为 {host._last_tts_error_code}，跳过自动重试")
            return

        import time
        now = time.monotonic()
        if now - host._last_tts_respawn_time < 12.0:
            return  # Cooling down: preserve pending delayed task and error code state.
        deadline_slack = bridge.TTS_RATE_LIMIT_DEADLINE_SLACK_SECONDS if timed else 0.0
        if (
            host._last_tts_error_code == 'API_RATE_LIMIT'
            and now + deadline_slack < getattr(host, '_tts_rate_limit_retry_at', 0.0)
        ):
            return  # Rate-limit backoff: deadline begins at rejection; scheduled respawn starts at expiry.

        if (
            getattr(host, '_tts_quota_blocked', False)
            and getattr(host, '_tts_quota_stale_speech_ids', None) is None
            and host.tts_pending_chunks
        ):
            # Callers buffer before spawning, so latest entry is the reply triggering this retry;
            # other cached speech_ids are residual tails from quota-rejected turns. Classify old turns once
            # per quota interception, at first implicit retry. If that retry's worker fails for another reason,
            # later scheduled/implicit retries must not reclassify using newer queued speech as trigger,
            # or the original recovery reply would be deleted as an old turn.
            trigger_speech_id = host.tts_pending_chunks[-1][0]
            host._tts_quota_stale_speech_ids = frozenset(
                speech_id for speech_id, _text in host.tts_pending_chunks
                if speech_id != trigger_speech_id
            )

        # After cooldown passes, cancel any delayed retry still waiting since direct respawn is underway.
        if host._tts_respawn_task and not host._tts_respawn_task.done():
            # A delayed retry may be the caller. Never cancel that task from
            # inside its own respawn attempt.
            if host._tts_respawn_task is not asyncio.current_task():
                host._tts_respawn_task.cancel()
            host._tts_respawn_task = None
        host._last_tts_respawn_time = now
        # Error codes describe only the previous worker. If new worker reports not-ready without __error__
        # (e.g. handshake timeout), stale quota/rate-limit codes would wrongly stop scheduled retry or extend backoff.
        host._last_tts_error_code = ''
        host._tts_quota_from_server_close = False

        logger.info("🔄 TTS Worker 已死亡，尝试重新拉起...")
        try:
            host._start_tts_thread(
                preserve_provider_exclusions=bool(
                    getattr(host, "_tts_excluded_provider_keys", frozenset())
                )
            )
        except bridge.TtsCapacityError as error:
            # Capacity is a normal transient state while a retired worker is
            # still draining.  Respawn is called from provider callbacks, so
            # letting this escape would abort the current text delivery.  The
            # startup path owns the terminal capacity flag; this lazy retry
            # path must clear it or the delayed retry would return immediately.
            host._tts_capacity_exhausted = False
            logger.warning("TTS respawn deferred: %s", error)
            host._schedule_tts_capacity_recovery()
            return

        # Restart tts_response_handler to listen on new queue.
        if host.tts_handler_task and not host.tts_handler_task.done():
            host.tts_handler_task.cancel()
        host._start_tts_response_handler()

        logger.info("🔄 TTS Worker 已重新拉起，等待运行时就绪信号...")

    def _schedule_tts_capacity_recovery(self, *, fallback_stage=None, fallback_prepared=False):
        """Retry the captured session once its retired workers physically exit."""
        from . import tts_runtime as bridge

        host = self._host
        import time
        pending = getattr(host, "_tts_respawn_task", None)
        if (pending is not None and not pending.done()
                and pending is not asyncio.current_task()):
            if fallback_stage is None:
                return
            # The fallback owns provider/replay state that a plain retry cannot
            # resume. Replace only the reservation, never its cleanup tasks.
            pending.cancel()
        blocked = tuple(
            record for record in host._tts_runtimes
            if record.retired and record.thread is not None
            and record.thread.is_alive()
        )
        cleanup_tasks = tuple(
            task for record in blocked
            if (task := host._schedule_tts_cleanup(record)) is not None
        )
        # Capacity may have cleared between the handler timeout and this snapshot.
        # Fallback still needs a consumer even when there is nothing left to await.
        if not cleanup_tasks and fallback_stage is None:
            return
        expected_session = getattr(host, "session", None)
        expected_use_tts = getattr(host, "use_tts", None)
        expected_runtime = getattr(host, "_tts_runtime", None)
        expected_thread = getattr(host, "tts_thread", None)

        async def retry_after_retirement():
            try:
                # Cancellation of this retry must not cancel manager-owned
                # cleanup or release capacity before the worker exits.
                pending_cleanup = set(cleanup_tasks)
                while pending_cleanup:
                    worker = host._resolve_tts_worker_spec()[0] if hasattr(host, "_config_manager") else None
                    if host._live_tts_runtime_count() < host._tts_capacity_limit(worker):
                        break
                    _, pending_cleanup = await asyncio.wait(
                        pending_cleanup, return_when=asyncio.FIRST_COMPLETED,
                    )
                remaining = 12.0 - (time.monotonic() - getattr(host, "_last_tts_respawn_time", 0.0))
                if remaining > 0:
                    await asyncio.sleep(remaining)
                if (
                    asyncio.current_task() is not host._tts_respawn_task
                    or getattr(host, "session", None) is not expected_session
                    or getattr(host, "use_tts", None) != expected_use_tts
                    or getattr(host, "_tts_runtime", None) is not expected_runtime
                    or getattr(host, "tts_thread", None) is not expected_thread
                    or not getattr(host, "is_active", True)
                    or host.tts_ready
                ):
                    return
                # The provider callback had the retired runtime in its
                # context; this new attempt belongs to the current owner.
                token = bridge.tts_output_runtime.set(expected_runtime if fallback_stage is not None else None)
                try:
                    if fallback_stage is None:
                        host._respawn_tts_worker()
                    elif await host._activate_configured_tts_fallback_after_capacity(
                        fallback_stage, expected_runtime,
                        fallback_prepared=fallback_prepared,
                    ):
                        host._start_tts_response_handler()
                except bridge.TtsCapacityError as error:
                    # A second admission deadline may transfer the reservation
                    # to another owned retry while physical cleanup continues.
                    logger.warning("TTS fallback recovery deferred: %s", error)
                finally:
                    bridge.tts_output_runtime.reset(token)
            finally:
                if asyncio.current_task() is host._tts_respawn_task:
                    host._tts_respawn_task = None

        host._tts_respawn_task = asyncio.create_task(retry_after_retirement())
        return

    async def _flush_tts_pending_chunks(self):
        """Send the cached TTS text chunks to the TTS queue"""
        host = self._host
        runtime = host._snapshot_tts_runtime()
        response_queue = getattr(host, "tts_response_queue", None)
        async with host.tts_cache_lock:
            if (not host._tts_runtime_is_current(runtime)
                    or not host._tts_output_is_current()
                    or response_queue is not getattr(host, "tts_response_queue", None)):
                return
            if host.tts_pending_chunks:
                chunk_count = len(host.tts_pending_chunks)
                logger.info(f"TTS就绪，开始处理缓存的 {chunk_count} 个文本chunk...")

                if host.tts_thread and host.tts_thread.is_alive():
                    for speech_id, text in host.tts_pending_chunks:
                        try:
                            host._enqueue_tts_text_chunk(speech_id, text)
                        except Exception as e:
                            logger.error(f"💥 发送缓存的TTS请求失败: {e}")
                            break

                # Clear cache.
                host.tts_pending_chunks.clear()

            if host._tts_done_pending_until_ready:
                status = host._request_tts_done_locked()
                if status == "queued":
                    logger.debug("_flush_tts_pending_chunks: pending 文本已刷出，补发 TTS done 信号")

    async def tts_response_handler(self):
        """Consume only the captured runtime, preserving handler and interrupt wakeups."""
        from . import tts_runtime as bridge

        host = self._host
        runtime = bridge.tts_output_runtime.get() or host._snapshot_tts_runtime()
        q = runtime.response_queue if runtime is not None else host.tts_response_queue
        if not host._tts_runtime_is_current(runtime):
            return
        bridge.tts_output_runtime.set(runtime)
        pending_failed_speech_id = ""
        notified_error_keys = getattr(host, "_tts_notified_error_keys", None)
        if notified_error_keys is None:
            # Some tests and compatibility callers construct the manager with
            # ``__new__``. Lazily initialize while keeping normal runtimes on
            # the manager-owned set created in ``LLMSessionManager.__init__``.
            notified_error_keys = set()
            host._tts_notified_error_keys = notified_error_keys
        logger.info(f"🎧 tts_response_handler started (queue id={id(q):#x})")
        pending_get = None
        raw_delivery = None
        while True:
            if not host._tts_runtime_is_current(runtime) or q is not host.tts_response_queue:
                return
            try:
                # Blocking get runs in thread pool, leaving main event loop idle when no messages;
                # on cancellation, except CancelledError pushes a sentinel to wake the thread
                # still blocked in q.get(), avoiding thread leaks.
                pending_get = asyncio.create_task(asyncio.to_thread(q.get))
                data = await asyncio.shield(pending_get)
                pending_get = None
                if (not host._tts_runtime_is_current(runtime)
                        or q is not host.tts_response_queue):
                    return

                # Some workers tag only the sentence/stream boundary. Pair it
                # with a successful untagged write for an already pending notice.
                # Any intervening marker breaks the association. Never infer
                # receipt from the host's mutable current_speech_id.
                if raw_delivery is not None and isinstance(data, tuple):
                    owner, receipt = raw_delivery
                    raw_delivery = None
                    if (
                        owner is getattr(host, "session", None)
                        and ((len(data) == 3 and data[0] == "__tts_sentence_done__")
                             or (len(data) == 2 and data[0] == "__audio_done__"))
                        and data[1] == receipt[0]
                    ):
                        owner.confirm_tts_audio(receipt)

                # Handle the sentinel pushed on cancellation to wake leaked threads. The same handler
                # never continues after cancel (CancelledError re-raised); this only lets
                # a replacement handler on the same queue correctly ignore a leftover sentinel
                # accidentally read from its predecessor.
                if isinstance(data, tuple) and len(data) == 2 and data[0] == "__handler_exit__":
                    continue

                if isinstance(data, tuple) and len(data) == 2 and data[0] == "__interrupt_ack__":
                    resolve_ack = getattr(runtime, "resolve_interrupt_ack", None)
                    if callable(resolve_ack):
                        resolve_ack(data[1])
                    continue

                if (
                    isinstance(data, tuple)
                    and len(data) == 3
                    and data[0] in {"__tts_sentence_done__", "__tts_sentence_failed__"}
                ):
                    _, speech_id, sentence = data
                    if data[0] == "__tts_sentence_failed__":
                        # Sentence workers put this marker immediately before the
                        # matching ``__error__`` item.  Keep the speech identity so
                        # parallel failures from one reply can share one user notice.
                        pending_failed_speech_id = str(speech_id or "")
                        bridge.GAME_SPEECH_AUDIO_CACHE.fail_capture(host, speech_id)
                        host._mark_game_speech_delivery_failed(speech_id)
                    if speech_id == getattr(host, "_tts_replay_speech_id", None):
                        # Marker follows all sentence audio; advance boundaries only when audio actually reached frontend.
                        # Skip the whole failed sentence if any prefix played, preventing fallback from repeating its start;
                        # retain subsequent unacknowledged sentences in ledger.
                        if getattr(host, "_tts_replay_sentence_audio_emitted", False):
                            host._consume_tts_replay_sentence(speech_id, str(sentence))
                        host._tts_replay_sentence_audio_emitted = False
                    continue

                if isinstance(data, tuple) and len(data) == 2:
                    if data[0] == "__audio_done__":
                        # Must await, not _fire_task: handler consumes queue sequentially,
                        # and await ensures this finalization signal follows all
                        # __audio__/raw bytes for this sid. Fire-and-forget can overtake final audio,
                        # finalizing frontend early, exactly the issue this signal addresses.
                        speech_id = data[1]
                        done_sent = await host.send_audio_done(speech_id)
                        if not host._tts_runtime_is_current(runtime):
                            return
                        if not done_sent:
                            host._mark_game_speech_delivery_failed(speech_id)
                        delivered = host._game_speech_delivery_succeeded(speech_id)
                        logger.info(
                            "[voice-chain] stage=tts_done speech_id=%s sent=%s delivered=%s",
                            speech_id,
                            done_sent,
                            delivered,
                        )
                        if delivered:
                            bridge.GAME_SPEECH_AUDIO_CACHE.complete_capture(
                                host,
                                speech_id,
                                host.current_game_speech_audio_runtime_signature(),
                            )
                        else:
                            bridge.GAME_SPEECH_AUDIO_CACHE.fail_capture(host, speech_id)
                        host._resolve_game_speech_completion_wait(speech_id, delivered)
                        host._clear_game_speech_delivery_state(speech_id)
                        completed_speech_id = str(speech_id or "")
                        if completed_speech_id:
                            completed_keys = {
                                key for key in notified_error_keys
                                if key[0] == completed_speech_id
                            }
                            notified_error_keys.difference_update(completed_keys)
                        continue
                    if data[0] == "__ready__":
                        ready_flag = bool(data[1])
                        async with host.tts_cache_lock:
                            if not host._tts_runtime_is_current(runtime) or q is not host.tts_response_queue:
                                return
                            host.tts_ready = ready_flag
                        notify_tts_state = getattr(host, "_notify_tts_state_changed", None)
                        if callable(notify_tts_state):
                            notify_tts_state(runtime)
                        if ready_flag:
                            logger.info(
                                "[voice-chain] stage=tts_ready ready=true speech_id=%s",
                                getattr(host, "current_speech_id", ""),
                            )
                            host._last_tts_error_code = ''
                            host._tts_retry_notify_count = 0
                            host._tts_rate_limit_backoff_level = 0
                            host._tts_rate_limit_retry_at = 0.0
                            host._tts_quota_from_server_close = False
                            if getattr(host, '_tts_quota_blocked', False):
                                # During quota rejection, cache contains tails of rejected replies; discard only speech_ids classified
                                # as old at this retry's initial trigger. Later legitimately queued
                                # speech (retry-triggering turn, mirrored speech, etc.) plays normally.
                                stale_speech_ids = getattr(
                                    host, '_tts_quota_stale_speech_ids', None
                                ) or frozenset()
                                host._tts_quota_blocked = False
                                host._tts_quota_stale_speech_ids = None
                                if stale_speech_ids:
                                    async with host.tts_cache_lock:
                                        dropped = {
                                            chunk[0] for chunk in host.tts_pending_chunks
                                            if chunk[0] in stale_speech_ids
                                        }
                                        host.tts_pending_chunks[:] = [
                                            chunk for chunk in host.tts_pending_chunks
                                            if chunk[0] not in stale_speech_ids
                                        ]
                                    host._fail_dropped_tts_speech(dropped)
                            logger.info("✅ 收到TTS运行时就绪信号，开始刷新缓存文本")
                            await host._flush_tts_pending_chunks()
                        else:
                            logger.warning(
                                "[voice-chain] stage=tts_ready ready=false speech_id=%s",
                                getattr(host, "current_speech_id", ""),
                            )
                            # Configured endpoints fall back once; the handler
                            # then follows the replacement worker's new queue.
                            # If custom endpoint is not ready, immediately switch to fallback worker and listen on new queue.
                            if await host._activate_configured_tts_fallback_after_capacity("初始化", runtime):
                                q = host.tts_response_queue
                                runtime = host._snapshot_tts_runtime()
                                bridge.tts_output_runtime.set(runtime)
                                if runtime is not None:
                                    runtime.handler = asyncio.current_task()
                                host._tts_handler_response_queue = q
                                continue
                            if not host._tts_runtime_is_current(runtime):
                                return
                            # Use the code recorded by __error__ to decide retries.
                            _last_code = host._last_tts_error_code
                            if _last_code in bridge.NO_RETRY_TTS_CODES:
                                logger.warning(f"⚠️ TTS 未就绪且上次错误为 {_last_code}，跳过自动重试")
                                # Cancel pending delayed retry to avoid bypassing no-retry policy.
                                if host._tts_respawn_task and not host._tts_respawn_task.done():
                                    host._tts_respawn_task.cancel()
                                    host._tts_respawn_task = None
                                # TTS cannot recover; clear unused buffered text to free memory.
                                async with host.tts_cache_lock:
                                    if not host._tts_runtime_is_current(runtime):
                                        return
                                    dropped = {chunk[0] for chunk in host.tts_pending_chunks}
                                    host.tts_pending_chunks.clear()
                                host._fail_dropped_tts_speech(dropped)
                            elif _last_code == 'API_QUOTA_TIME' and getattr(
                                host, '_tts_quota_from_server_close', False
                            ):
                                # Server provides no recovery time (IP-based rolling 24h window); scheduled
                                # respawns would repeatedly reject. Disable scheduled retries but continue implicit respawn
                                # on each reply's first chunk; the next utterance recovers once window expires.
                                logger.warning("⚠️ TTS 配额已用完，停止定时重试；下一次回复时再尝试")
                                if host._tts_respawn_task and not host._tts_respawn_task.done():
                                    host._tts_respawn_task.cancel()
                                    host._tts_respawn_task = None
                                host._tts_quota_blocked = True
                                host._tts_quota_stale_speech_ids = None
                                async with host.tts_cache_lock:
                                    dropped = {chunk[0] for chunk in host.tts_pending_chunks}
                                    host.tts_pending_chunks.clear()
                                host._fail_dropped_tts_speech(dropped)
                            else:
                                # 1013 rate/concurrency limit: increase delay progressively; other errors keep 13 seconds.
                                if _last_code == 'API_RATE_LIMIT':
                                    backoff_level = getattr(host, '_tts_rate_limit_backoff_level', 0)
                                    respawn_delay = min(
                                        bridge.TTS_RESPAWN_DELAY_SECONDS * (2 ** backoff_level),
                                        bridge.TTS_RATE_LIMIT_MAX_RESPAWN_DELAY_SECONDS,
                                    )
                                    host._tts_rate_limit_backoff_level = backoff_level + 1
                                    host._tts_rate_limit_retry_at = bridge.time.monotonic() + respawn_delay
                                else:
                                    respawn_delay = bridge.TTS_RESPAWN_DELAY_SECONDS
                                logger.warning(f"⚠️ 收到TTS未就绪信号，{respawn_delay}秒后尝试重新拉起Worker")
                                # Cancel previous delayed retry task, if any.
                                if host._tts_respawn_task and not host._tts_respawn_task.done():
                                    host._tts_respawn_task.cancel()
                                    host._tts_respawn_task = None
                                # Capture current session identity and TTS flag to prevent cross-session respawn.
                                _expected_session = host.session
                                _expected_use_tts = host.use_tts
                                async def _delayed_respawn(_expected_session=_expected_session,
                                                           _expected_use_tts=_expected_use_tts,
                                                           _expected_runtime=runtime,
                                                           _delay=respawn_delay):
                                    await asyncio.sleep(_delay)
                                    if not host._tts_runtime_is_current(_expected_runtime):
                                        return
                                    if not host.is_active or host.tts_ready:
                                        return
                                    if host.session is not _expected_session or host.use_tts != _expected_use_tts:
                                        logger.info("🔄 TTS 延迟重试：会话已变更，跳过 respawn")
                                        return
                                    logger.info("🔄 TTS 延迟重试：尝试重新拉起 Worker...")
                                    host._respawn_tts_worker(timed=True)
                                host._tts_respawn_task = asyncio.ensure_future(_delayed_respawn())
                        continue
                    elif data[0] == "__warning__":
                        # Forward informational TTS-worker messages (e.g. watermark detection) directly to frontend.
                        # Keep the transport write inside the handler lifetime:
                        # retirement drains this task before allowing handoff.
                        await host.send_status(data[1])
                        continue
                    elif data[0] == "__reconnecting__":
                        host._tts_retry_notify_count += 1
                        logger.info(f"🌊 TTS 正在自动重连 (retry {host._tts_retry_notify_count})")
                        if host._tts_retry_notify_count >= 3:
                            user_msg = json.dumps({"code": "TTS_RECONNECTING", "level": "info"})
                            await host.send_status(user_msg)
                        continue
                    elif data[0] == "__error__":
                        error_msg = data[1]
                        error_msg_text = str(error_msg)
                        error_speech_id = pending_failed_speech_id or str(
                            getattr(host, "current_speech_id", "") or ""
                        )
                        pending_failed_speech_id = ""
                        bridge.GAME_SPEECH_AUDIO_CACHE.fail_capture(host, error_speech_id)
                        host._mark_game_speech_delivery_failed(error_speech_id)
                        logger.error(f"TTS Worker Error: {error_msg}")
                        logger.info(
                            "[voice-chain] stage=tts_error speech_id=%s error_len=%d",
                            error_speech_id,
                            len(error_msg_text),
                        )

                        # A configured endpoint failure is observable in the
                        # backend log above, then redispatched through the exact
                        # pre-existing fallback chain for subsequent audio.
                        # On custom-API runtime failure, change provider only, preserving existing fallback order.
                        if await host._activate_configured_tts_fallback_after_capacity("运行时", runtime):
                            q = host.tts_response_queue
                            runtime = host._snapshot_tts_runtime()
                            bridge.tts_output_runtime.set(runtime)
                            if runtime is not None:
                                runtime.handler = asyncio.current_task()
                            host._tts_handler_response_queue = q
                            continue
                        if not host._tts_runtime_is_current(runtime):
                            return

                        # Prefer explicit code field from structured JSON.
                        _known_codes = {
                            'API_ARREARS', 'API_QUOTA_TIME', 'API_KEY_REJECTED',
                            'API_RATE_LIMIT', 'API_POLICY_VIOLATION',
                            'API_1008_FALLBACK', 'TTS_CONNECTION_FAILED',
                            'UPSTREAM_SERVER_BUSY', 'TTS_CONFIG_INVALID',
                            'API_ACCESS_DENIED',
                        }
                        _parsed_code = None
                        _keyword_target = error_msg_text  # Fallback for non-JSON errors.
                        # User-facing text defaults to original, except close-frame errors report only
                        # close code: provider-controlled reason text must not enter UI (contract in
                        # tests/unit/runtime/test_realtime_connection_recovery.py）。
                        # Keyword classification still reads data.message, unaffected.
                        _display_msg = error_msg_text
                        # Free-service rejections classified by close frame include data.close_code.
                        _from_server_close = False
                        try:
                            _parsed = json.loads(error_msg_text)
                            if isinstance(_parsed, dict):
                                _close_data = _parsed.get('data')
                                # Require nonempty close_code, used to build display string;
                                # missing values would render 'WebSocket close code None'.
                                _from_server_close = (
                                    isinstance(_close_data, dict)
                                    and _close_data.get('close_code') is not None
                                )
                                if _from_server_close:
                                    _display_msg = (
                                        f"WebSocket close code {_close_data.get('close_code')}"
                                    )
                                # Structured errors: keyword matching reads only data.message, avoiding metadata false positives.
                                _keyword_target = ""
                                # Check top-level code first.
                                _candidate = _parsed.get('code', '')
                                if isinstance(_candidate, str) and _candidate in _known_codes:
                                    _parsed_code = _candidate
                                # Then check data.code (TTS event structure).
                                if not _parsed_code:
                                    _data = _parsed.get('data', {})
                                    if isinstance(_data, dict):
                                        _candidate = _data.get('code', '')
                                        if isinstance(_candidate, str) and _candidate in _known_codes:
                                            _parsed_code = _candidate
                                        # Match keywords only in message field.
                                        _keyword_target = str(_data.get('message', '') or "")
                        except (json.JSONDecodeError, TypeError):
                            # JSON parsing may fail for free-form error strings from
                            # tts.response.error events; this is expected and harmless —
                            # the keyword-based fallback below will handle classification.
                            pass

                        if _parsed_code:
                            _details = {"msg": _display_msg}
                            if _parsed_code == 'API_POLICY_VIOLATION':
                                _safety_code = bridge._extract_safety_violation_error_code(_keyword_target)
                                if _safety_code:
                                    _details["finish_reason"] = _safety_code
                            user_msg = json.dumps({"code": _parsed_code, "details": _details})
                            host._last_tts_error_code = _parsed_code
                        else:
                            # Fall back to keyword matching only on message, excluding UUID/timestamp metadata.
                            error_msg_lower = _keyword_target.lower()
                            if '欠费' in error_msg_lower or 'standing' in error_msg_lower:
                                user_msg = json.dumps({"code": "API_ARREARS"})
                                host._last_tts_error_code = 'API_ARREARS'
                            elif 'quota' in error_msg_lower or 'time limit' in error_msg_lower:
                                user_msg = json.dumps({"code": "API_QUOTA_TIME"})
                                host._last_tts_error_code = 'API_QUOTA_TIME'
                            elif '429' in error_msg_lower or 'too many' in error_msg_lower:
                                user_msg = json.dumps({"code": "API_RATE_LIMIT"})
                                host._last_tts_error_code = 'API_RATE_LIMIT'
                            elif bridge._is_safety_violation_signal(error_msg_lower):
                                _safety_code = bridge._extract_safety_violation_error_code(error_msg_lower)
                                _details = {"msg": _display_msg}
                                if _safety_code:
                                    _details["finish_reason"] = _safety_code
                                user_msg = json.dumps({"code": "API_POLICY_VIOLATION", "details": _details})
                                host._last_tts_error_code = 'API_POLICY_VIOLATION'
                            elif '1008' in error_msg_lower:
                                user_msg = json.dumps({"code": "API_1008_FALLBACK", "details": {"msg": _display_msg}})
                                host._last_tts_error_code = 'API_1008_FALLBACK'
                            elif ('401' in error_msg_lower or 'unauthorized' in error_msg_lower
                                    or 'authentication' in error_msg_lower
                                    or 'incorrect api key' in error_msg_lower
                                    or 'invalid_api_key' in error_msg_lower
                                    or ('invalid' in error_msg_lower and 'key' in error_msg_lower)):
                                user_msg = json.dumps({"code": "API_KEY_REJECTED", "details": {"msg": _display_msg}})
                                host._last_tts_error_code = 'API_KEY_REJECTED'
                            else:
                                user_msg = json.dumps({"code": "TTS_CONNECTION_FAILED", "details": {"msg": _display_msg}})
                                host._last_tts_error_code = 'TTS_CONNECTION_FAILED'
                        # Disable scheduled retries only for free-service daily quotas identified by close frame; paid/custom
                        # providers' '429 quota exceeded' also classifies as quota but often means recoverable
                        # per-minute throttling, retaining existing scheduled retries.
                        host._tts_quota_from_server_close = (
                            host._last_tts_error_code == 'API_QUOTA_TIME'
                            and _from_server_close
                        )
                        # Telemetry: TTS failure; code is a normalized low-cardinality enum.
                        # （API_ARREARS / API_KEY_REJECTED / TTS_CONNECTION_FAILED ...）。
                        # No voice on day one breaks the core experience, an important D1 churn signal.
                        try:
                            from utils.instrument import counter as _instr_counter
                            # before_first_loop: TTS breaks before user experiences core loop =
                            # first-experience barrier (spoke but heard no reply). Low-cardinality true/false/unknown.
                            try:
                                from utils.token_tracker import TokenTracker as _TT
                                _bfl = "false" if _TT.get_instance().has_completed_core_loop() else "true"
                            except Exception:
                                _bfl = "unknown"
                            _instr_counter("tts_error", code=str(host._last_tts_error_code or "unknown")[:32], before_first_loop=_bfl)
                        except Exception:
                            # Telemetry is best effort and must never affect TTS retry/reporting flow.
                            pass
                        # Retryable errors: first two retries silent; report to frontend on the third failure.
                        if host._last_tts_error_code not in bridge.IMMEDIATE_REPORT_TTS_CODES:
                            host._tts_retry_notify_count += 1
                            if host._tts_retry_notify_count < 3:
                                logger.info(f"TTS 错误重试 {host._tts_retry_notify_count}/3，暂不通知前端")
                                continue
                        error_code = str(host._last_tts_error_code or "")
                        notification_key = (error_speech_id, error_code)
                        if (
                            error_speech_id
                            and error_code
                            and notification_key in notified_error_keys
                        ):
                            logger.info(
                                "TTS user notice deduplicated: code=%s speech_id=%s",
                                error_code,
                                error_speech_id,
                            )
                            continue
                        if error_speech_id and error_code:
                            notified_error_keys.add(notification_key)
                        await host.send_status(user_msg)
                        continue
                elif isinstance(data, tuple) and len(data) == 3 and data[0] == "__audio__":
                    _, speech_id, audio_payload = data
                    sent = await host.send_speech(audio_payload, speech_id=speech_id)
                    logger.debug(
                        "[voice-chain] stage=tts_audio_delivery speech_id=%s bytes=%d sent=%s",
                        speech_id,
                        len(audio_payload) if isinstance(audio_payload, (bytes, bytearray)) else 0,
                        sent,
                    )
                    if not host._tts_runtime_is_current(runtime):
                        return
                    if sent:
                        bridge.GAME_SPEECH_AUDIO_CACHE.append_capture(host, speech_id, audio_payload)
                        host._tts_replay_audio_emitted = True
                        host._tts_replay_sentence_audio_emitted = True
                        host._confirm_pending_ai_voice_echo(speech_id)
                        # Telemetry: successful audio delivery means user heard the character. Together with
                        # note_core_loop_completed's prerequisite that user spoke, this signals D1
                        # core-loop completion (once per process, internally idempotent).
                        try:
                            from utils.token_tracker import TokenTracker as _TT
                            _TT.get_instance().note_core_loop_completed()
                        except Exception:
                            # Telemetry is best effort and never affects primary audio delivery;
                            # note_core_loop_completed is itself idempotent.
                            pass
                    else:
                        bridge.GAME_SPEECH_AUDIO_CACHE.fail_capture(host, speech_id)
                        host._mark_game_speech_delivery_failed(speech_id)
                        host._discard_pending_ai_voice_echo()
                    continue

                size = len(data) if isinstance(data, (bytes, bytearray)) else f"type={type(data).__name__}"
                logger.debug(f"🎧 handler dequeued audio: {size}, qsize≈{q.qsize()}")
                implicit_speech_id = str(getattr(host, "current_speech_id", "") or "")
                owner = getattr(host, "session", None)
                receipt = getattr(owner, "pending_tts_receipt", None)
                sent = await host.send_speech(data)
                if not host._tts_runtime_is_current(runtime):
                    return
                if sent:
                    if (sent is True and isinstance(data, (bytes, bytearray)) and data
                            and isinstance(receipt, tuple)
                            and owner is getattr(host, "session", None)
                            and receipt == owner.pending_tts_receipt):
                        raw_delivery = (owner, receipt)
                    bridge.GAME_SPEECH_AUDIO_CACHE.append_unscoped_capture(
                        host, implicit_speech_id, data
                    )
                    host._tts_replay_audio_emitted = True
                    host._tts_replay_sentence_audio_emitted = True
                else:
                    bridge.GAME_SPEECH_AUDIO_CACHE.fail_capture(host, implicit_speech_id)
                    host._mark_game_speech_delivery_failed(implicit_speech_id)
                host._discard_pending_ai_voice_echo()
            except bridge.TtsCapacityError:
                # Capacity is transient while the retired worker drains. Do
                # not latch the session into a permanent no-audio state; the
                # next response or scheduled respawn must be allowed to retry.
                host._tts_capacity_exhausted = False
                if host._tts_runtime_is_current(runtime):
                    host.tts_ready = False
                    notify_tts_state = getattr(host, "_notify_tts_state_changed", None)
                    if callable(notify_tts_state):
                        notify_tts_state(runtime)
                    await host.send_status(json.dumps({"code": "TTS_CONNECTION_FAILED"}))
                return
            except asyncio.CancelledError:
                logger.info("🎧 tts_response_handler cancelled")
                if q is host.tts_response_queue and host._tts_runtime_is_current(runtime):
                    bridge.GAME_SPEECH_AUDIO_CACHE.discard_owner(host)
                if pending_get is not None and not pending_get.done():
                    q.put_nowait(("__handler_exit__", None))
                    # Do not let runtime cleanup drain this wake-up sentinel
                    # before the real executor consumer has returned. Shield
                    # keeps cancellation from hiding a still-blocked q.get().
                    while not pending_get.done():
                        try:
                            await asyncio.shield(pending_get)
                        except asyncio.CancelledError:
                            pass
                    pending_get.result()
                raise
            except Exception as e:
                logger.error(f"💥 tts_response_handler error (will retry): {e}")
                await asyncio.sleep(0.01)
