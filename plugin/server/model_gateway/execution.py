"""Bounded plugin requests with one deadline, one fallback and one ledger entry."""
from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

import anyio

from plugin.logging_config import get_logger
from plugin.server.domain.model_config import ModelSlot, wire_protocol

from .errors import ModelGatewayError
from .observation import AttemptObservation
from .request import DROPPED_FIELDS

_FALLBACK_ERRORS = frozenset({
    "upstream_connection_error", "upstream_timeout", "upstream_rate_limited", "upstream_error",
    # The attempt was rejected before any content reached the plugin, so a
    # configured (e.g. paid manual) backup can safely serve the call instead.
    "agent_quota_exceeded",
})
# With a fallback slot, the primary may use only this share of the total budget,
# so a stalled primary still leaves time to switch within the same deadline.
_PRIMARY_BUDGET_SHARE = 2 / 3
# Independent cap for post-attempt free quota token recording (outside the model
# response deadline) so slow disk locking can neither turn a 200 into a 504 nor
# hang the executor task indefinitely.
_AFTER_ATTEMPT_TIMEOUT_SECONDS = 10.0
logger = get_logger("server.model_gateway.execution")
# (plugin, usage, field) already warned about. Usage ids are each plugin's own
# names, so the plugin is part of the key: a plugin that sends a dropped field
# on every call logs once per process, and another plugin with the same usage
# name still gets its own warning.
_warned_drops: set[tuple[str, str, str]] = set()


def _warn_dropped_fields(call: ResolvedModelCall, body: object) -> None:
    """Request preparation dropped these fields; tell the user which plugin sent one.

    Called just before a validated request is sent (after quota reservation),
    so a rejected request (busy, shutting down, invalid, out of quota)
    neither logs nor uses up the report.
    """
    if not isinstance(body, dict):
        return
    for field_name in sorted(DROPPED_FIELDS & body.keys()):
        key = (call.plugin_id, call.usage_id, field_name)
        if key in _warned_drops:
            continue
        _warned_drops.add(key)
        logger.warning(
            "Plugin {} sent {} for model usage {}; it was dropped (plugin model requests carry "
            "no temperature, the provider default applies). Reported once per process",
            call.plugin_id, field_name, call.usage_id,
        )


@dataclass(frozen=True)
class ResolvedModelCall:
    """One host-resolved snapshot; no configuration reads during execution.

    ``fallback_slot`` may be an unresolved host-follow slot: it is materialized
    lazily so a misconfigured backup cannot reject a healthy primary.
    ``before_attempt`` runs after the attempt's request passed validation and
    before each real upstream send (quota reservation); its errors follow the normal fallback
    rules — quota exhaustion on the primary can switch to a configured backup.
    """

    plugin_id: str
    usage_id: str
    slot_id: str
    slot: ModelSlot
    fallback_slot_id: str | None = None
    fallback_slot: ModelSlot | None = None
    deadline: float | None = None
    before_attempt: Callable[[str, ModelSlot], Awaitable[None]] | None = None
    after_attempt: Callable[[str, ModelSlot, dict | None], Awaitable[None]] | None = None


@dataclass
class _StreamState:
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=1))
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    delivered: bool = False
    terminal: bytes | None = None

    async def emit(self, chunk: bytes) -> None:
        if chunk == b"data: [DONE]\n\n":
            self.terminal = chunk
            return
        if chunk:
            await self.queue.put(chunk)
            self.ready.set()

    def discard_pending(self) -> None:
        self.terminal = None
        while not self.queue.empty():
            self.queue.get_nowait()


def _timeout_error() -> ModelGatewayError:
    return ModelGatewayError("gateway_timeout", "Plugin model request exceeded its total time budget", 504)


def _failure(exc: BaseException, *, expired: bool = False) -> tuple[str, str | None]:
    if expired or isinstance(exc, TimeoutError):
        return "timeout", "gateway_timeout"
    if isinstance(exc, asyncio.CancelledError):
        return "cancelled", "request_cancelled"
    if isinstance(exc, ModelGatewayError):
        return ("timeout" if exc.code in {"gateway_timeout", "upstream_timeout"} else "error"), exc.code
    return "error", "model_gateway_error"


async def _cancel_and_wait(task: asyncio.Task) -> None:
    # Do not inject a second cancellation while the task closes HTTP resources
    # and enqueues its ledger entry. ASGI may cancel the caller repeatedly.
    if not task.done() and not task.cancelling():
        task.cancel()
    with anyio.CancelScope(shield=True):
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        with suppress(asyncio.CancelledError, Exception):
            task.result()


async def _wait_before(task: asyncio.Task, deadline: float) -> bool:
    """Shield caller cancellation only until the shared shutdown deadline."""
    loop = asyncio.get_running_loop()
    while not task.done():
        try:
            # Even timeout=0 yields once, allowing recorder shutdown to mark
            # itself closed and stop its periodic saver before cancellation.
            done, _ = await asyncio.wait({task}, timeout=max(0, deadline - loop.time()))
            return bool(done)
        except asyncio.CancelledError:
            if loop.time() >= deadline:
                return task.done()
    return True


def _accounting_task_done(task: asyncio.Task) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.warning("Plugin model accounting failed ({})", type(error).__name__)


class ModelExecutor:
    def __init__(self, gateway, recorder, *, max_active: int = 4, max_waiting: int = 16,
                 max_pending_records: int = 256, accounting_flush_timeout_seconds: float = 2.0):
        if type(max_active) is not int or max_active < 1 or type(max_waiting) is not int or max_waiting < 0:
            raise ValueError("Model concurrency limits must be positive active and nonnegative waiting integers")
        if type(max_pending_records) is not int or max_pending_records < 1:
            raise ValueError("Accounting queue capacity must be a positive integer")
        if (type(accounting_flush_timeout_seconds) not in (int, float)
                or not math.isfinite(accounting_flush_timeout_seconds) or accounting_flush_timeout_seconds < 0):
            raise ValueError("Accounting shutdown timeout must be finite and nonnegative")
        self.gateway = gateway
        self.recorder = recorder
        self._max_active = max_active
        self._capacity = max_active + max_waiting
        self._loop = None
        self._semaphore = None
        self._admitted = 0
        self._tasks: set[asyncio.Task] = set()
        self._closed = False
        self._accounting_queue = asyncio.Queue(maxsize=max_pending_records)
        self._accounting_worker: asyncio.Task | None = None
        self._accounting_shutdown: asyncio.Task | None = None
        self._accounting_accepting = True
        self._accounting_active = False
        self._dropped_records = 0
        self._accounting_flush_timeout = accounting_flush_timeout_seconds

    def _enqueue_record(self, request: dict) -> None:
        if self._accounting_accepting:
            try:
                self._accounting_queue.put_nowait(request)
            except asyncio.QueueFull:
                pass
            else:
                if self._accounting_worker is None or self._accounting_worker.done():
                    self._accounting_worker = asyncio.create_task(self._write_records())
                    self._accounting_worker.add_done_callback(_accounting_task_done)
                return
        self._dropped_records += 1
        if self._dropped_records == 1:
            logger.warning("Plugin model accounting unavailable; dropping usage records")

    async def _write_records(self) -> None:
        # One writer bounds in-flight disk operations. Exit when idle instead
        # of leaving a permanent queue.get task attached to an inactive app.
        while not self._accounting_queue.empty():
            request = self._accounting_queue.get_nowait()
            self._accounting_active = True
            try:
                await self.recorder.record_request(request)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                logger.warning("Plugin model accounting failed (CancelledError)")
            except Exception as exc:
                logger.warning("Plugin model accounting failed ({})", type(exc).__name__)
            finally:
                self._accounting_active = False
                self._accounting_queue.task_done()

    async def _finish_accounting(self) -> None:
        self._accounting_accepting = False
        deadline = asyncio.get_running_loop().time() + self._accounting_flush_timeout
        worker = self._accounting_worker
        if worker is not None and not await _wait_before(worker, deadline):
            unconfirmed = self._accounting_queue.qsize() + int(self._accounting_active)
            worker.cancel()
            while not self._accounting_queue.empty():
                self._accounting_queue.get_nowait()
                self._accounting_queue.task_done()
            # A thread already in filesystem I/O may still finish later.
            logger.warning("Plugin model accounting shutdown timed out; {} usage records unconfirmed", unconfirmed)
        if self._dropped_records:
            logger.warning("Plugin model accounting dropped {} usage records", self._dropped_records)
        close = getattr(self.recorder, "aclose", None)
        if close is not None:
            task = asyncio.create_task(close())
            task.add_done_callback(_accounting_task_done)
            if not await _wait_before(task, deadline):
                task.cancel()
                logger.warning("Plugin model accounting close exceeded its shutdown budget")
        # Process cancellation of cooperative writer/close tasks without an
        # additional unbounded gather after the deadline has expired.
        with suppress(asyncio.CancelledError):
            await asyncio.sleep(0)

    def _start(self, call: ResolvedModelCall, body: object, stream: _StreamState | None = None) -> asyncio.Task:
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
            self._semaphore = asyncio.Semaphore(self._max_active)
        elif self._loop is not loop:
            raise RuntimeError("A model executor belongs to one event loop")
        # Capture time before scheduling: queueing is part of this request budget.
        started = loop.time()
        started_at = datetime.now(timezone.utc).timestamp()
        task = asyncio.create_task(self._run(call, body, started, started_at, stream))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        if stream is not None:
            task.add_done_callback(lambda _: stream.ready.set())
        return task

    async def complete(self, call: ResolvedModelCall, body: object) -> dict:
        task = self._start(call, body)
        try:
            return await asyncio.shield(task)
        finally:
            await _cancel_and_wait(task)

    async def stream(self, call: ResolvedModelCall, body: object) -> AsyncIterator[bytes]:
        state = _StreamState()
        task = self._start(call, body, state)
        try:
            while True:
                # Reading and marking delivery have no intervening await. The
                # producer can safely discard unobserved primary chunks before
                # fallback, even when route prefetch and ASGI use different tasks.
                if not state.queue.empty():
                    chunk = state.queue.get_nowait()
                    state.delivered = True
                    yield chunk
                elif task.done():
                    await asyncio.shield(task)
                    # The SDK may immediately close after DONE. Deliver it only
                    # once upstream cleanup and accounting enqueue completed.
                    if state.terminal is not None:
                        yield state.terminal
                    return
                else:
                    state.ready.clear()
                    await state.ready.wait()
        finally:
            await _cancel_and_wait(task)

    async def aclose(self) -> None:
        self._closed = True
        with anyio.CancelScope(shield=True):
            # Let scheduled runners enter their try/finally. Cancelling before
            # the first instruction would bypass accounting; these requests now
            # reject shutdown without starting any upstream work.
            await asyncio.sleep(0)
            tasks = list(self._tasks)
            # Cancel all upstreams before waiting for any individual cleanup.
            for task in tasks:
                if not task.done() and not task.cancelling():
                    task.cancel()
            for task in tasks:
                await _cancel_and_wait(task)
            if self._accounting_shutdown is None:
                self._accounting_shutdown = asyncio.create_task(self._finish_accounting())
            while not self._accounting_shutdown.done():
                try:
                    await asyncio.shield(self._accounting_shutdown)
                except asyncio.CancelledError:
                    continue
            self._accounting_shutdown.result()

    async def _run(self, call, body, started, started_at, stream):
        loop = asyncio.get_running_loop()
        attempts = []
        request = {
            "request_id": uuid4().hex,
            "plugin_id": call.plugin_id,
            "usage_id": call.usage_id,
            "slot_id": call.slot_id,
            "started_at": started_at,
            "status": "success",
            "error_code": None,
            "attempts": attempts,
        }
        admitted = False
        pending_after_attempts: list[tuple[str, ModelSlot, dict]] = []
        try:
            if self._closed:
                raise ModelGatewayError("model_gateway_unavailable", "Plugin model gateway is shutting down", 503)
            if self._admitted >= self._capacity:
                raise ModelGatewayError("model_gateway_busy", "Plugin model gateway request capacity is full", 429)
            self._admitted += 1
            admitted = True
            remaining_budget = max(
                0.0,
                (call.deadline - started) if call.deadline is not None else call.slot.timeout_seconds,
            )
            try:
                result = await self._attempts(
                    call, body, attempts, remaining_budget, stream, started, pending_after_attempts,
                )
            except TimeoutError as exc:
                raise _timeout_error() from exc
            return result
        except BaseException as exc:
            request["status"], request["error_code"] = _failure(exc)
            raise
        finally:
            if admitted:
                self._admitted -= 1
            request["duration_ms"] = round((loop.time() - started) * 1000, 3)
            # Metrics cannot change the model result or prevent resource release.
            # Each owned execution task reaches this once, including cancellation.
            await self._finalize_after_attempts(call.after_attempt, pending_after_attempts, request)

    async def _run_pending_after_attempts(
        self,
        after_attempt: Callable[[str, ModelSlot, dict | None], Awaitable[None]],
        pending_after_attempts: list[tuple[str, ModelSlot, dict]],
    ) -> None:
        """Drain and execute pending post-attempt quota hooks in an independent shielded task."""
        batch = list(pending_after_attempts)
        pending_after_attempts.clear()
        if not batch:
            return

        async def _run_after_attempts() -> None:
            for attempt_slot_id, attempt_slot, usage_snapshot in batch:
                try:
                    async with asyncio.timeout(_AFTER_ATTEMPT_TIMEOUT_SECONDS):
                        await after_attempt(attempt_slot_id, attempt_slot, usage_snapshot)
                except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 - accounting must never alter model outcomes
                    if isinstance(exc, asyncio.CancelledError):
                        inner_task = asyncio.current_task()
                        if inner_task is not None and inner_task.cancelling() > 0:
                            raise
                    logger.warning("Plugin free quota token recording failed ({})", type(exc).__name__)

        # Run post-attempt quota accounting in an independent task outside
        # ``async with deadline`` and ``self._semaphore`` so neither the model
        # timeout nor native ``task.cancel()`` can drop token metering, and slow
        # accounting never consumes the fallback timeout budget or blocks other
        # requests waiting for a concurrency slot.
        accounting_task = asyncio.create_task(_run_after_attempts())
        current_task = asyncio.current_task()
        cancelled_during_accounting = False
        while not accounting_task.done():
            try:
                await asyncio.shield(accounting_task)
            except asyncio.CancelledError:
                if current_task is None or current_task.cancelling() > 0:
                    cancelled_during_accounting = True
                elif accounting_task.cancelled():
                    break
        with suppress(asyncio.CancelledError):
            accounting_task.result()
        if cancelled_during_accounting:
            raise asyncio.CancelledError

    async def _finalize_after_attempts(
        self,
        after_attempt: Callable[[str, ModelSlot, dict | None], Awaitable[None]] | None,
        pending_after_attempts: list[tuple[str, ModelSlot, dict]],
        request: dict,
    ) -> None:
        """Run shielded post-attempt quota hooks and enqueue the usage record.

        Kept in a dedicated helper outside ``_run``'s ``finally`` block so ``_run``
        never returns from a ``try`` whose ``finally`` directly contains a ``while``
        loop (which Nuitka 4.3 miscompiles to return ``None``).
        """
        try:
            if after_attempt is not None and pending_after_attempts:
                await self._run_pending_after_attempts(after_attempt, pending_after_attempts)
        finally:
            self._enqueue_record(request)

    async def _attempts(self, call, body, attempts, remaining_budget, stream, started, pending_after_attempts):
        loop = asyncio.get_running_loop()
        slot_id, slot = call.slot_id, call.slot

        async def before_attempt(attempt_slot_id: str, attempt_slot: ModelSlot) -> None:
            # Runs once the request was admitted and passed validation, right
            # before a real upstream send. The caller's own step (quota
            # reservation) goes first: only a request that will really be sent
            # reports what preparation dropped (deduplicated, so a fallback
            # attempt does not repeat it).
            if call.before_attempt is not None:
                await call.before_attempt(attempt_slot_id, attempt_slot)
            _warn_dropped_fields(call, body)

        has_fallback = call.fallback_slot is not None and call.fallback_slot_id is not None
        primary_budget_share = remaining_budget * _PRIMARY_BUDGET_SHARE if has_fallback else None
        for index in range(2):
            if index == 1 and remaining_budget <= 0:
                raise _timeout_error()
            attempt_deadline_at = (
                (started + remaining_budget) if index == 0 else (loop.time() + remaining_budget)
            )
            deadline = asyncio.timeout_at(attempt_deadline_at)
            primary_cutoff = (
                (started + primary_budget_share) if (index == 0 and primary_budget_share is not None) else None
            )
            try:
                async with deadline:
                    async with self._semaphore:
                        if index == 1:
                            # Materialize a host-follow backup only now: its configuration
                            # problems must not have rejected the healthy primary earlier.
                            # Manual backups are already materialized; avoid a worker-thread
                            # hop that can burn a tight remaining deadline.
                            if call.fallback_slot.source == "host_follow":
                                from plugin.server.infrastructure.host_model_slots import resolve_host_slot

                                fallback = await asyncio.to_thread(resolve_host_slot, call.fallback_slot)
                            else:
                                fallback = call.fallback_slot
                            if not set(slot.capabilities).issubset(fallback.capabilities):
                                raise ModelGatewayError(
                                    "model_capability_mismatch",
                                    "Fallback slot does not meet the bound slot capabilities",
                                    409,
                                    "model",
                                ) from None
                            # The lower service prepares the original request again against
                            # the fallback slot, including protocol-specific validation.
                            slot_id, slot = call.fallback_slot_id, fallback.model_copy(deep=True)
                        return await self._attempt(
                            slot_id, slot, body, attempts, deadline, stream, primary_cutoff,
                            before_attempt, pending_after_attempts,
                        )
            except ModelGatewayError as exc:
                if (
                    index != 0 or exc.code not in _FALLBACK_ERRORS
                    or not has_fallback
                    or (stream is not None and stream.delivered)
                ):
                    raise
                if stream is not None:
                    stream.discard_pending()
                remaining_budget = max(0.0, attempt_deadline_at - loop.time())
                # Settle usage reported by the failed primary attempt outside
                # both ``self._semaphore`` and the model timeout budget before
                # checking/reserving quota for the fallback slot.
                if call.after_attempt is not None and pending_after_attempts:
                    await self._run_pending_after_attempts(call.after_attempt, pending_after_attempts)
        return None

    async def _attempt(
        self,
        slot_id,
        slot,
        body,
        attempts,
        deadline,
        stream,
        cutoff=None,
        call_before_attempt=None,
        pending_after_attempts=None,
    ):
        loop = asyncio.get_running_loop()
        started = loop.time()

        def new_attempt():
            item = {
                "attempt_id": uuid4().hex,
                "slot_id": slot_id,
                # The usage ledger records the API spoken (chat_template is Chat Completions).
                "protocol": wire_protocol(slot.protocol),
                "model": slot.model,
                "status": "success",
                "error_code": None,
            }
            attempts.append(item)
            return item

        def finish_attempt():
            attempt.update({
                "duration_ms": round((loop.time() - started) * 1000, 3),
                "upstream_started": observation.upstream_started,
                "usage_status": observation.usage_status,
                "usage": observation.usage,
            })
            if pending_after_attempts is not None and isinstance(observation.usage, dict) and observation.usage:
                pending_after_attempts.append((slot_id, slot, dict(observation.usage)))

        def on_retry(error_code: str) -> None:
            nonlocal attempt, started
            attempt.update(status="error", error_code=error_code)
            finish_attempt()
            started = loop.time()
            attempt = new_attempt()

        observation = AttemptObservation(on_retry=on_retry)
        attempt = new_attempt()
        budget = asyncio.timeout_at(cutoff)
        try:
            try:
                async with budget:
                    before_send = None
                    if call_before_attempt is not None:
                        async def before_send() -> None:
                            # The gateway calls this after request validation and
                            # before every real upstream send (including the
                            # stream_options retry), so locally rejected requests
                            # never reserve quota. Exhaustion follows the
                            # fallback rules like other pre-output rejections.
                            await call_before_attempt(slot_id, slot)
                    if stream is None:
                        return await self.gateway.complete(
                            slot, body, observation=observation, before_send=before_send,
                        )
                    upstream = self.gateway.stream(slot, body, observation=observation, before_send=before_send)
                    try:
                        async for chunk in upstream:
                            if chunk:
                                # Output has started: fallback is now governed by
                                # delivery, so the primary keeps the full deadline.
                                budget.reschedule(None)
                            await stream.emit(chunk)
                    finally:
                        with anyio.CancelScope(shield=True):
                            await upstream.aclose()
                    return None
            except TimeoutError as exc:
                if budget.expired() and not deadline.expired():
                    raise ModelGatewayError(
                        "upstream_timeout", "Primary model exceeded its share of the time budget", 504,
                    ) from exc
                raise
        except BaseException as exc:
            attempt["status"], attempt["error_code"] = _failure(exc, expired=deadline.expired())
            raise
        finally:
            finish_attempt()
