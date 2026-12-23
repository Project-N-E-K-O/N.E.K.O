# -*- coding: utf-8 -*-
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

"""Unified background polling loop scheduler for ``app.memory_server``.

Centralizes lifecycle management for process-scoped periodic loops without
breaking existing module facades or test monkeypatch points:

  - **Declarative registration**: each loop registers a ``PollingLoopSpec``
    with lazy delay/interval/enabled accessors and an optional late-bound
    ``sleep_fn`` (so submodule ``asyncio.sleep`` / ``mod.asyncio`` patches
    continue to take effect on every tick).
  - **Strong-reference retention**: started and tracked ``asyncio.Task``
    instances are held in ``self._tasks`` with identity-checked done callbacks,
    preventing Python 3.11 weak-reference garbage collection while running and
    preventing a completing older task from evicting a replacement.
  - **Observable error handling & backoff**: uncaught tick exceptions update
    per-loop ``LoopSnapshot`` counters/diagnostics and optionally apply a
    ``BackoffPolicy`` (exponential backoff capped at ``max_seconds``, reset on
    success), while never swallowing ``asyncio.CancelledError``.
  - **Graceful shutdown**: ``stop_loop`` / ``stop_all`` cancel active tasks
    concurrently and await drain inside Python 3.11's native
    ``asyncio.timeout`` (never ``asyncio.wait_for`` inside a ``while`` loop).
  - **Deterministic test hook**: ``run_tick(name)`` executes a single tick
    directly without sleeping while updating the same observable stats.

No event-loop-bound primitives (``asyncio.Lock``, ``asyncio.Event``, etc.) are
instantiated at module scope, keeping the scheduler safe across function-scoped
pytest event loops.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Iterable
import contextlib
from dataclasses import dataclass
import math
import threading
import time
from typing import Any
import weakref

from ._shared import logger

DelayValue = float | int
DelaySpec = DelayValue | Callable[[], DelayValue]
SleepFn = Callable[[float], Awaitable[Any]]
TickFn = Callable[[], Awaitable[Any]]
EnabledFn = Callable[[], bool]
ErrorCallback = Callable[[str, Exception, int, float], Any]
LoopFactory = Callable[[], Coroutine[Any, Any, Any]]
SpawnFn = Callable[[Coroutine[Any, Any, Any]], Any]


class _UnsetType:
    """Sentinel type distinguishing omitted arguments from explicit ``None``."""


_UNSET = _UnsetType()


def _validate_non_negative_number(value: DelayValue, field_name: str) -> float:
    """Validate and coerce a numeric delay/timeout to a finite non-negative float."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field_name} must be a real number, got {type(value).__name__}")
    coerced = float(value)
    if not math.isfinite(coerced) or coerced < 0.0:
        raise ValueError(f"{field_name} must be a finite number >= 0, got {value!r}")
    return coerced


def _resolve_delay(spec: DelaySpec, field_name: str) -> float:
    """Evaluate a static or late-bound delay specification."""
    raw = spec() if callable(spec) else spec
    return _validate_non_negative_number(raw, field_name)


@dataclass(frozen=True)
class BackoffPolicy:
    """Retry delay policy applied after consecutive uncaught tick failures.

    When ``base_seconds`` is ``None``, backoff starts from the loop's current
    ``interval`` and multiplies by ``factor ** (consecutive_failures - 1)`` up
    to ``max_seconds`` (when configured). When ``base_seconds`` is specified,
    backoff starts from ``base_seconds`` instead.
    """

    base_seconds: float | None = None
    factor: float = 2.0
    max_seconds: float | None = None
    reset_on_success: bool = True

    def __post_init__(self) -> None:
        if self.base_seconds is not None:
            _validate_non_negative_number(self.base_seconds, "base_seconds")
        if isinstance(self.factor, bool) or not isinstance(self.factor, (int, float)):
            raise TypeError(f"factor must be a real number, got {type(self.factor).__name__}")
        if not math.isfinite(float(self.factor)) or float(self.factor) < 1.0:
            raise ValueError(f"factor must be a finite number >= 1.0, got {self.factor!r}")
        if self.max_seconds is not None:
            _validate_non_negative_number(self.max_seconds, "max_seconds")
        if (
            self.base_seconds is not None
            and self.max_seconds is not None
            and float(self.max_seconds) < float(self.base_seconds)
        ):
            raise ValueError("max_seconds must be >= base_seconds")

    def compute_delay(
        self,
        consecutive_failures: int,
        *,
        default_interval: float,
    ) -> float:
        """Return the sleep duration after the N-th consecutive tick error."""
        base_interval = _validate_non_negative_number(default_interval, "default_interval")
        if isinstance(consecutive_failures, bool) or not isinstance(consecutive_failures, int):
            raise TypeError(
                f"consecutive_failures must be an int, got {type(consecutive_failures).__name__}"
            )
        if consecutive_failures < 0:
            raise ValueError(
                f"consecutive_failures must be >= 0, got {consecutive_failures!r}"
            )
        if consecutive_failures == 0:
            return base_interval
        base = base_interval if self.base_seconds is None else float(self.base_seconds)
        if base == 0.0:
            return 0.0
        try:
            factor_pow = float(self.factor) ** (consecutive_failures - 1)
            delay = base * factor_pow
        except OverflowError:
            delay = float("inf")
        if self.max_seconds is not None:
            delay = min(delay, float(self.max_seconds))
        elif not math.isfinite(delay):
            delay = max(base, base_interval, 86400.0)
        return delay


@dataclass(frozen=True)
class PollingLoopSpec:
    """Declarative specification for one managed background polling loop."""

    name: str
    tick: TickFn
    interval: DelaySpec
    initial_delay: DelaySpec | None = None
    sleep_first: bool = False
    enabled: EnabledFn | None = None
    backoff: BackoffPolicy | None = None
    sleep_fn: SleepFn | None = None
    on_error: ErrorCallback | None = None
    on_start: Callable[[], Any] | None = None
    on_disabled: Callable[[], Any] | None = None
    log_tag: str | None = None
    loop_factory: LoopFactory | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("PollingLoopSpec.name must be a non-empty string")
        if not callable(self.tick):
            raise TypeError("PollingLoopSpec.tick must be callable")
        if not callable(self.interval):
            _validate_non_negative_number(self.interval, "interval")
        if self.initial_delay is not None and not callable(self.initial_delay):
            _validate_non_negative_number(self.initial_delay, "initial_delay")


@dataclass
class _LoopStats:
    """Mutable per-loop telemetry updated during ticks and lifecycle events."""

    name: str
    running: bool = False
    ticks_total: int = 0
    ticks_succeeded: int = 0
    ticks_failed: int = 0
    consecutive_failures: int = 0
    last_error_type: str | None = None
    last_error_message: str | None = None
    last_tick_started_at: float | None = None
    last_tick_finished_at: float | None = None
    last_delay_seconds: float | None = None
    next_backoff_seconds: float | None = None
    cancelled: bool = False

    def reset(self, *, running: bool = False) -> None:
        """Reset all counters in place so active loops retain live telemetry."""
        self.running = running
        self.ticks_total = 0
        self.ticks_succeeded = 0
        self.ticks_failed = 0
        self.consecutive_failures = 0
        self.last_error_type = None
        self.last_error_message = None
        self.last_tick_started_at = None
        self.last_tick_finished_at = None
        self.last_delay_seconds = None
        self.next_backoff_seconds = None
        self.cancelled = False


def _get_task_loop(task: Any) -> asyncio.AbstractEventLoop | None:
    """Return the event loop owning ``task``, or ``None`` for non-Task stubs."""
    getter = getattr(task, "get_loop", None)
    if not callable(getter):
        return None
    try:
        return getter()
    except Exception:
        return None


def _is_task_loop_closed(task: Any) -> bool:
    """Return True when ``task`` belongs to an already-closed event loop."""
    loop = _get_task_loop(task)
    if loop is None:
        return False
    try:
        return bool(loop.is_closed())
    except Exception:
        return False


def _is_task_live(task: Any) -> bool:
    """Return True when ``task`` is non-None, not done, and on an open loop."""
    if task is None:
        return False
    done_fn = getattr(task, "done", None)
    if callable(done_fn) and done_fn():
        return False
    return not _is_task_loop_closed(task)


_PENDING_CROSS_LOOP_CANCELS_LOCK = threading.Lock()
_PENDING_CROSS_LOOP_CANCELS: weakref.WeakSet[Any] = weakref.WeakSet()


def _discard_pending_cross_loop_cancel(task: Any) -> None:
    with _PENDING_CROSS_LOOP_CANCELS_LOCK:
        try:
            _PENDING_CROSS_LOOP_CANCELS.discard(task)
        except TypeError:
            pass


def _is_task_in_cancelled_set(
    task: Any,
    cancelled_tasks: weakref.WeakSet[Any] | None,
    lock: threading.Lock | None,
) -> bool:
    if cancelled_tasks is None:
        return False

    def _check_and_reconcile() -> bool:
        try:
            if task not in cancelled_tasks:
                return False
        except TypeError:
            return False
        cancelling_fn = getattr(task, "cancelling", None)
        if callable(cancelling_fn):
            try:
                if cancelling_fn() == 0:
                    cancelled_tasks.discard(task)
                    return False
            except RuntimeError:
                # Some custom/closed task implementations raise RuntimeError from
                # cancelling(); fall back to the scheduler-owned tracking state.
                return True
        return True

    if lock is not None:
        with lock:
            return _check_and_reconcile()
    return _check_and_reconcile()


def _mark_task_in_cancelled_set(
    task: Any,
    cancelled_tasks: weakref.WeakSet[Any] | None,
    lock: threading.Lock | None,
) -> None:
    if cancelled_tasks is None:
        return

    def _add() -> None:
        # Some test doubles/custom task objects are not weak-referenceable;
        # skip tracking them rather than failing cancellation.
        with contextlib.suppress(TypeError):
            cancelled_tasks.add(task)

    if lock is not None:
        with lock:
            _add()
        return
    _add()


def _cancel_task_safely(
    task: Any,
    current_loop: asyncio.AbstractEventLoop | None = None,
    *,
    scheduler_cancelled: weakref.WeakSet[Any] | None = None,
    scheduler_cancelled_lock: threading.Lock | None = None,
) -> bool:
    """Cancel ``task`` once without raising on closed or foreign event loops.

    Duplicate suppression is driven by scheduler-owned tracking
    (``scheduler_cancelled`` plus ``_PENDING_CROSS_LOOP_CANCELS``) rather than
    ``task.cancelling() > 0`` so an inner ``asyncio.timeout`` firing on the
    same event-loop tick can never swallow a shutdown or eviction cancel. If a
    previously scheduler-cancelled task swallows ``CancelledError`` and calls
    ``uncancel()`` down to ``cancelling() == 0``, it is evicted from
    ``scheduler_cancelled`` so a subsequent stop call can cancel it again.

    When called synchronously with ``current_loop is None`` and
    ``not task_loop.is_running()``, ``task.cancel()`` is invoked directly
    (assuming ``task_loop`` is not concurrently starting on another thread).
    """
    if not _is_task_live(task):
        return False
    if _is_task_in_cancelled_set(task, scheduler_cancelled, scheduler_cancelled_lock):
        return False
    cancel_fn = getattr(task, "cancel", None)
    if not callable(cancel_fn):
        return False
    task_loop = _get_task_loop(task)
    is_running_fn = getattr(task_loop, "is_running", None) if task_loop is not None else None
    task_loop_running = bool(callable(is_running_fn) and is_running_fn())
    needs_threadsafe_cancel = (
        task_loop is not None
        and task_loop is not current_loop
        and (current_loop is not None or task_loop_running)
        and callable(getattr(task_loop, "call_soon_threadsafe", None))
    )
    if needs_threadsafe_cancel:
        if task_loop.is_closed():
            return False
        tracked_weakly = False
        with _PENDING_CROSS_LOOP_CANCELS_LOCK:
            try:
                if task in _PENDING_CROSS_LOOP_CANCELS:
                    return False
                _PENDING_CROSS_LOOP_CANCELS.add(task)
                tracked_weakly = True
            except TypeError:
                tracked_weakly = False

        def _deliver_cross_loop_cancel() -> None:
            try:
                if not _is_task_live(task):
                    return
                if _is_task_in_cancelled_set(
                    task, scheduler_cancelled, scheduler_cancelled_lock
                ):
                    return
                try:
                    cancelled = bool(cancel_fn())
                except RuntimeError:
                    return
                if cancelled:
                    _mark_task_in_cancelled_set(
                        task, scheduler_cancelled, scheduler_cancelled_lock
                    )
            finally:
                if tracked_weakly:
                    _discard_pending_cross_loop_cancel(task)

        try:
            task_loop.call_soon_threadsafe(_deliver_cross_loop_cancel)
            return True
        except RuntimeError:
            if tracked_weakly:
                _discard_pending_cross_loop_cancel(task)
            return False
    try:
        cancelled = bool(cancel_fn())
    except RuntimeError:
        return False
    if cancelled:
        _mark_task_in_cancelled_set(task, scheduler_cancelled, scheduler_cancelled_lock)
    return cancelled


@dataclass(frozen=True)
class LoopSnapshot:
    """Immutable point-in-time observability view for one managed loop."""

    name: str
    running: bool
    has_task: bool
    ticks_total: int
    ticks_succeeded: int
    ticks_failed: int
    consecutive_failures: int
    last_error_type: str | None
    last_error_message: str | None
    last_tick_started_at: float | None
    last_tick_finished_at: float | None
    last_delay_seconds: float | None
    next_backoff_seconds: float | None
    cancelled: bool


class BackgroundLoopScheduler:
    """Registry and lifecycle coordinator for background polling loops.

    Tracks strong references to every running task so tasks cannot be garbage
    collected mid-flight, isolates tick failures with observable backoff, and
    cancels/drains all active tasks cleanly on shutdown.
    """

    def __init__(self, *, spawn_fn: SpawnFn | None = None) -> None:
        self._spawn_fn = spawn_fn
        self._specs: dict[str, PollingLoopSpec] = {}
        self._stats: dict[str, _LoopStats] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._retiring_tasks: dict[str, set[asyncio.Task[Any]]] = {}
        self._slot_generations: dict[str, int] = {}
        self._task_generations: weakref.WeakKeyDictionary[Any, dict[str, int]] = (
            weakref.WeakKeyDictionary()
        )
        self._scheduler_cancelled_lock = threading.Lock()
        self._scheduler_cancelled_tasks: weakref.WeakSet[Any] = weakref.WeakSet()

    def _cancel_managed_task(
        self,
        task: Any,
        current_loop: asyncio.AbstractEventLoop | None = None,
    ) -> bool:
        return _cancel_task_safely(
            task,
            current_loop,
            scheduler_cancelled=self._scheduler_cancelled_tasks,
            scheduler_cancelled_lock=self._scheduler_cancelled_lock,
        )

    def _discard_retiring_task(self, name: str, task: asyncio.Task[Any]) -> None:
        bucket = self._retiring_tasks.get(name)
        if bucket is None:
            return
        bucket.discard(task)
        if not bucket:
            self._retiring_tasks.pop(name, None)

    def _register_retiring_task(self, name: str, task: asyncio.Task[Any]) -> None:
        if not _is_task_live(task):
            return
        bucket = self._retiring_tasks.setdefault(name, set())
        if task in bucket:
            return
        bucket.add(task)
        add_cb = getattr(task, "add_done_callback", None)
        if callable(add_cb):
            add_cb(lambda done_t: self._discard_retiring_task(name, done_t))

    def _snapshot_live_retiring_tasks(self, name: str) -> list[asyncio.Task[Any]]:
        """Return a read-only snapshot of live retiring tasks, pruning only dead ones."""
        bucket = self._retiring_tasks.get(name)
        if not bucket:
            return []
        live: list[asyncio.Task[Any]] = []
        for task in list(bucket):
            if _is_task_live(task):
                live.append(task)
            else:
                bucket.discard(task)
        if not bucket:
            self._retiring_tasks.pop(name, None)
        return live

    def _next_slot_generation(self, name: str) -> int:
        gen = self._slot_generations.get(name, 0) + 1
        self._slot_generations[name] = gen
        return gen

    def _prune_stale_task(self, name: str) -> asyncio.Task[Any] | None:
        """Return the live task for ``name``, pruning done or closed-loop zombies."""
        task = self._tasks.get(name)
        if task is None:
            return None
        if _is_task_live(task):
            return task
        if self._tasks.get(name) is task:
            self._tasks.pop(name, None)
            stats = self._stats.get(name)
            if stats is not None:
                stats.running = False
                done_fn = getattr(task, "done", None)
                cancelled_fn = getattr(task, "cancelled", None)
                if (
                    callable(done_fn)
                    and done_fn()
                    and not _is_task_loop_closed(task)
                    and callable(cancelled_fn)
                    and cancelled_fn()
                ):
                    stats.cancelled = True
        return None

    def register(
        self,
        spec: PollingLoopSpec,
        *,
        replace: bool = False,
    ) -> PollingLoopSpec:
        """Register a ``PollingLoopSpec`` under ``spec.name``."""
        if spec.name in self._specs and not replace:
            raise ValueError(f"Polling loop already registered: {spec.name!r}")
        self._specs[spec.name] = spec
        self._stats.setdefault(spec.name, _LoopStats(name=spec.name))
        return spec

    def unregister(self, name: str) -> PollingLoopSpec | None:
        """Remove a registered loop specification once its task is no longer running."""
        if self.is_running(name):
            raise RuntimeError(
                f"Cannot unregister running polling loop {name!r}; stop it first"
            )
        self._tasks.pop(name, None)
        self._stats.pop(name, None)
        return self._specs.pop(name, None)

    def get_spec(self, name: str) -> PollingLoopSpec | None:
        """Return the registered ``PollingLoopSpec`` for ``name``, if any."""
        return self._specs.get(name)

    def registered_names(self) -> tuple[str, ...]:
        """Return all registered loop names in registration order."""
        return tuple(self._specs.keys())

    def is_running(self, name: str) -> bool:
        """Return True when ``name`` has a tracked live task on an open loop."""
        return self._prune_stale_task(name) is not None

    def active_tasks(self) -> dict[str, asyncio.Task[Any]]:
        """Return a snapshot mapping of loop names to currently active live tasks."""
        result: dict[str, asyncio.Task[Any]] = {}
        for name in list(self._tasks.keys()):
            task = self._prune_stale_task(name)
            if task is not None:
                result[name] = task
        return result

    def get_stats(self, name: str) -> LoopSnapshot | None:
        """Return an immutable ``LoopSnapshot`` for ``name``, or ``None``."""
        stats = self._stats.get(name)
        if stats is None:
            return None
        has_task = self.is_running(name)
        return LoopSnapshot(
            name=stats.name,
            running=stats.running or has_task,
            has_task=has_task,
            ticks_total=stats.ticks_total,
            ticks_succeeded=stats.ticks_succeeded,
            ticks_failed=stats.ticks_failed,
            consecutive_failures=stats.consecutive_failures,
            last_error_type=stats.last_error_type,
            last_error_message=stats.last_error_message,
            last_tick_started_at=stats.last_tick_started_at,
            last_tick_finished_at=stats.last_tick_finished_at,
            last_delay_seconds=stats.last_delay_seconds,
            next_backoff_seconds=stats.next_backoff_seconds,
            cancelled=stats.cancelled,
        )

    def snapshot(self) -> dict[str, LoopSnapshot]:
        """Return immutable snapshots for every registered or tracked loop."""
        names = list(dict.fromkeys((*self._specs.keys(), *self._stats.keys())))
        result: dict[str, LoopSnapshot] = {}
        for name in names:
            snap = self.get_stats(name)
            if snap is not None:
                result[name] = snap
        return result

    def reset_stats(self, name: str | None = None) -> None:
        """Reset observability counters in place for one loop or all loops."""
        targets = (name,) if name is not None else tuple(self._stats.keys())
        for target in targets:
            self._prune_stale_task(target)
            stats = self._stats.get(target)
            if stats is not None:
                still_running = self.is_running(target) or (
                    target not in self._tasks and stats.running
                )
                stats.reset(running=still_running)

    def track_task(
        self,
        name: str,
        task: asyncio.Task[Any] | None,
    ) -> asyncio.Task[Any] | None:
        """Attach strong-reference tracking and shutdown management to a task.

        Accepts ``None`` cleanly so unit tests that monkeypatch the underlying
        spawner to ``lambda coro: coro.close()`` continue to work without error.
        """
        if task is None:
            return None
        stats = self._stats.setdefault(name, _LoopStats(name=name))
        if not callable(getattr(task, "done", None)) or not callable(
            getattr(task, "add_done_callback", None)
        ):
            return task
        if not _is_task_live(task):
            stats.running = False
            if task.done() and callable(getattr(task, "cancelled", None)) and task.cancelled():
                stats.cancelled = True
            return task

        previous = self._prune_stale_task(name)
        if previous is task:
            return task
        if task in self._retiring_tasks.get(name, ()):
            return task
        if previous is not None:
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            self._cancel_managed_task(previous, running_loop)
            self._register_retiring_task(name, previous)

        self._tasks[name] = task
        existing_gen: int | None = None
        try:
            task_gen_map = self._task_generations.get(task)
            if task_gen_map is not None:
                existing_gen = task_gen_map.get(name)
        except TypeError:
            existing_gen = None
        if previous is None and existing_gen is not None and existing_gen == self._slot_generations.get(name):
            gen = existing_gen
        else:
            gen = self._next_slot_generation(name)
            try:
                self._task_generations.setdefault(task, {})[name] = gen
            except TypeError:
                pass
        stats.running = True
        stats.cancelled = False

        def _on_done(done_task: asyncio.Task[Any]) -> None:
            was_current = self._tasks.get(name) is done_task
            if was_current:
                self._tasks.pop(name, None)
                current_stats = self._stats.get(name)
                if current_stats is not None:
                    current_stats.running = False
                    if done_task.cancelled():
                        current_stats.cancelled = True
            if not done_task.cancelled():
                try:
                    exc = done_task.exception()
                except asyncio.CancelledError:
                    return
                if exc is not None:
                    logger.warning(
                        "[LoopScheduler] loop %r exited unexpectedly with %s: %s",
                        name,
                        type(exc).__name__,
                        exc,
                    )

        task.add_done_callback(_on_done)
        return task

    def start_loop(
        self,
        name: str,
        *,
        spawn_fn: SpawnFn | None = None,
    ) -> asyncio.Task[Any] | None:
        """Idempotently start a registered loop and retain a strong reference."""
        spec = self._require_spec(name)
        existing = self._prune_stale_task(name)
        if existing is not None:
            return existing
        if spec.enabled is not None and not spec.enabled():
            if spec.on_disabled is not None:
                spec.on_disabled()
            return None

        coro = (
            spec.loop_factory()
            if spec.loop_factory is not None
            else self.run_loop(name)
        )
        spawner = spawn_fn or self._spawn_fn or asyncio.create_task
        try:
            task = spawner(coro)
        except BaseException:
            coro.close()
            raise
        return self.track_task(name, task)

    def start_all(
        self,
        *,
        names: Iterable[str] | None = None,
        spawn_fn: SpawnFn | None = None,
    ) -> dict[str, asyncio.Task[Any]]:
        """Start every registered (or selected) enabled loop idempotently."""
        targets = tuple(self._specs.keys()) if names is None else tuple(names)
        started: dict[str, asyncio.Task[Any]] = {}
        for name in targets:
            task = self.start_loop(name, spawn_fn=spawn_fn)
            if task is not None:
                started[name] = task
        return started

    async def stop_loop(
        self,
        name: str,
        *,
        timeout: float | None = 5.0,
    ) -> bool:
        """Cancel and await one managed loop task (and any retiring replacements) within ``timeout`` seconds."""
        if timeout is not None:
            timeout = _validate_non_negative_number(timeout, "timeout")
        task = self._prune_stale_task(name)
        retiring = self._snapshot_live_retiring_tasks(name)
        if task is None and not retiring:
            return False

        running_loop = asyncio.get_running_loop()
        local_tasks: list[asyncio.Task[Any]] = []
        stopped_any = False

        candidates: list[tuple[asyncio.Task[Any], bool]] = []
        if task is not None:
            candidates.append((task, True))
        for old_task in retiring:
            if old_task is not task:
                candidates.append((old_task, False))

        for candidate, is_primary in candidates:
            task_loop = _get_task_loop(candidate)
            if task_loop is not None and task_loop is not running_loop:
                logger.warning(
                    "[LoopScheduler] loop %r belongs to a different event loop; sending cross-loop cancel without waiting",
                    name,
                )
                self._cancel_managed_task(candidate, running_loop)
                if not _is_task_live(candidate):
                    if is_primary:
                        self._prune_stale_task(name)
                    else:
                        self._discard_retiring_task(name, candidate)
                stopped_any = True
                continue
            local_tasks.append(candidate)

        if not local_tasks:
            return stopped_any

        for candidate in local_tasks:
            if candidate is task:
                self._cancel_managed_task(candidate, running_loop)

        try:
            if timeout is None:
                await asyncio.wait(local_tasks)
            else:
                async with asyncio.timeout(timeout):
                    await asyncio.wait(local_tasks)
        except TimeoutError:
            logger.warning(
                "[LoopScheduler] timed out after %.2fs waiting for loop %r to stop",
                timeout,
                name,
            )
            return True
        finally:
            for candidate in local_tasks:
                if candidate.done():
                    if not candidate.cancelled():
                        candidate.exception()
                    self._discard_retiring_task(name, candidate)
                    was_current = self._tasks.get(name) is candidate
                    if was_current:
                        self._tasks.pop(name, None)
                        stats = self._stats.get(name)
                        if stats is not None:
                            stats.running = False
                            if candidate.cancelled():
                                stats.cancelled = True
        return True

    async def stop_all(
        self,
        *,
        timeout: float | None = 5.0,
    ) -> int:
        """Cancel all active managed loop tasks (and retiring evicted tasks) concurrently and await drain.

        Uses Python 3.11's native ``asyncio.timeout`` with ``asyncio.wait`` so
        caller cancellation propagates cleanly, tasks receive at most one
        scheduler-initiated cancellation signal while cancelling without
        timeout double-cancelling their cleanup, and shutdown never stalls
        indefinitely on a stuck background task.
        """
        if timeout is not None:
            timeout = _validate_non_negative_number(timeout, "timeout")
        running_loop = asyncio.get_running_loop()
        local_items: list[tuple[str, asyncio.Task[Any], bool]] = []
        seen_ids: set[int] = set()
        foreign_count = 0
        for name in list(self._tasks.keys()):
            task = self._prune_stale_task(name)
            if task is None:
                continue
            seen_ids.add(id(task))
            task_loop = _get_task_loop(task)
            if task_loop is not None and task_loop is not running_loop:
                logger.warning(
                    "[LoopScheduler] loop %r belongs to a different event loop; sending cross-loop cancel without waiting",
                    name,
                )
                self._cancel_managed_task(task, running_loop)
                if not _is_task_live(task):
                    self._prune_stale_task(name)
                foreign_count += 1
                continue
            local_items.append((name, task, True))

        for name in list(self._retiring_tasks.keys()):
            for retiring_task in self._snapshot_live_retiring_tasks(name):
                if id(retiring_task) in seen_ids:
                    continue
                seen_ids.add(id(retiring_task))
                task_loop = _get_task_loop(retiring_task)
                if task_loop is not None and task_loop is not running_loop:
                    logger.warning(
                        "[LoopScheduler] retiring loop %r belongs to a different event loop; sending cross-loop cancel without waiting",
                        name,
                    )
                    self._cancel_managed_task(retiring_task, running_loop)
                    if not _is_task_live(retiring_task):
                        self._discard_retiring_task(name, retiring_task)
                    foreign_count += 1
                    continue
                local_items.append((name, retiring_task, False))

        if not local_items:
            return foreign_count

        for _, task, is_primary in local_items:
            if is_primary:
                self._cancel_managed_task(task, running_loop)

        tasks = [task for _, task, _ in local_items]
        try:
            if timeout is None:
                await asyncio.wait(tasks)
            else:
                async with asyncio.timeout(timeout):
                    await asyncio.wait(tasks)
        except TimeoutError:
            still_running = [name for name, task, _ in local_items if not task.done()]
            logger.warning(
                "[LoopScheduler] timed out after %.2fs stopping loops: %s",
                timeout,
                ", ".join(still_running),
            )
        finally:
            for name, task, _ in local_items:
                if task.done():
                    if not task.cancelled():
                        task.exception()
                    self._discard_retiring_task(name, task)
                    was_current = self._tasks.get(name) is task
                    if was_current:
                        self._tasks.pop(name, None)
                        stats = self._stats.get(name)
                        if stats is not None:
                            stats.running = False
                            if task.cancelled():
                                stats.cancelled = True
        return len(local_items) + foreign_count

    async def run_tick(
        self,
        name_or_spec: str | PollingLoopSpec,
        *,
        tick_override: TickFn | None = None,
        interval: DelaySpec | _UnsetType = _UNSET,
        reraise: bool = False,
    ) -> Any:
        """Execute one tick deterministically without sleeping.

        Updates the loop's ``LoopSnapshot`` counters and backoff state while
        never swallowing ``asyncio.CancelledError``.
        """
        spec, stats = self._resolve_spec_and_stats(name_or_spec)
        if spec.enabled is not None and not spec.enabled():
            if spec.on_disabled is not None:
                spec.on_disabled()
            return None
        result, _ = await self._execute_tick(
            spec,
            stats,
            tick_override=tick_override,
            interval_override=interval,
            reraise=reraise,
        )
        return result

    async def run_loop(
        self,
        name_or_spec: str | PollingLoopSpec,
        *,
        tick_override: TickFn | None = None,
        sleep_fn: SleepFn | None = None,
        initial_delay: DelaySpec | None | _UnsetType = _UNSET,
        interval: DelaySpec | _UnsetType = _UNSET,
    ) -> None:
        """Run a registered or standalone polling loop until cancelled.

        Exceptions raised by ``sleep_fn`` (including ``asyncio.CancelledError``
        and test sentinel exceptions) propagate directly out of the loop rather
        than being swallowed by tick error isolation.
        """
        spec, stats = self._resolve_spec_and_stats(name_or_spec)
        if spec.enabled is not None and not spec.enabled():
            if spec.on_disabled is not None:
                spec.on_disabled()
            return

        sleep_callable = sleep_fn or spec.sleep_fn or asyncio.sleep
        effective_initial_delay = (
            spec.initial_delay if isinstance(initial_delay, _UnsetType) else initial_delay
        )
        effective_interval = (
            spec.interval if isinstance(interval, _UnsetType) else interval
        )

        current_task = asyncio.current_task()
        tracked_now = self._prune_stale_task(spec.name)
        if current_task is not None:
            if current_task in self._retiring_tasks.get(spec.name, ()):
                logger.debug(
                    "[LoopScheduler] loop %r exiting before start: task is already retiring",
                    spec.name,
                )
                return
            if tracked_now is not None and tracked_now is not current_task:
                logger.warning(
                    "[LoopScheduler] loop %r exiting before start: slot is already owned by another active task",
                    spec.name,
                )
                return

        stats.running = True
        stats.cancelled = False
        if current_task is not None and tracked_now is current_task:
            run_generation = self._slot_generations.get(spec.name, 0)
            try:
                self._task_generations.setdefault(current_task, {})[spec.name] = run_generation
            except TypeError:
                pass
        else:
            run_generation = self._next_slot_generation(spec.name)
            if current_task is not None:
                try:
                    self._task_generations.setdefault(current_task, {})[spec.name] = run_generation
                except TypeError:
                    pass
        def _is_generation_current() -> bool:
            tracked = self._tasks.get(spec.name)
            return self._slot_generations.get(spec.name) == run_generation and (
                tracked is None or tracked is current_task
            )

        def _exit_if_generation_stale(phase: str) -> bool:
            if _is_generation_current():
                return False
            logger.debug(
                "[LoopScheduler] loop %r exiting after %s: generation %d superseded (current=%s)",
                spec.name,
                phase,
                run_generation,
                self._slot_generations.get(spec.name),
            )
            return True

        try:
            if not spec.sleep_first and effective_initial_delay is not None:
                delay_val = _resolve_delay(effective_initial_delay, "initial_delay")
                stats.last_delay_seconds = delay_val
                await sleep_callable(delay_val)
                if _exit_if_generation_stale("initial_delay"):
                    return

            if spec.on_start is not None:
                spec.on_start()

            first_iteration = True
            next_delay: float | None = None
            while True:
                if spec.sleep_first:
                    if first_iteration:
                        if effective_initial_delay is not None:
                            sleep_val = _resolve_delay(
                                effective_initial_delay, "initial_delay",
                            )
                        else:
                            sleep_val = _resolve_delay(
                                effective_interval, "interval",
                            )
                    else:
                        sleep_val = (
                            _resolve_delay(effective_interval, "interval")
                            if next_delay is None
                            else next_delay
                        )
                    if _exit_if_generation_stale("pre_sleep_check"):
                        return
                    stats.last_delay_seconds = sleep_val
                    await sleep_callable(sleep_val)
                    if _exit_if_generation_stale("sleep_first"):
                        return
                first_iteration = False

                _, next_delay = await self._execute_tick(
                    spec,
                    stats,
                    tick_override=tick_override,
                    interval_override=effective_interval,
                    reraise=False,
                    run_generation=run_generation,
                )
                if _exit_if_generation_stale("tick"):
                    return

                if not spec.sleep_first:
                    stats.last_delay_seconds = next_delay
                    await sleep_callable(next_delay)
                    if _exit_if_generation_stale("post_tick_sleep"):
                        return
        except asyncio.CancelledError:
            if _is_generation_current():
                stats.cancelled = True
            raise
        finally:
            if _is_generation_current():
                stats.running = False

    def _require_spec(self, name: str) -> PollingLoopSpec:
        spec = self._specs.get(name)
        if spec is None:
            raise KeyError(f"Unknown polling loop: {name!r}")
        return spec

    def _resolve_spec_and_stats(
        self,
        name_or_spec: str | PollingLoopSpec,
    ) -> tuple[PollingLoopSpec, _LoopStats]:
        if isinstance(name_or_spec, PollingLoopSpec):
            spec = name_or_spec
            stats = self._stats.setdefault(spec.name, _LoopStats(name=spec.name))
            return spec, stats
        spec = self._require_spec(name_or_spec)
        stats = self._stats.setdefault(spec.name, _LoopStats(name=spec.name))
        return spec, stats

    async def _execute_tick(
        self,
        spec: PollingLoopSpec,
        stats: _LoopStats,
        *,
        tick_override: TickFn | None,
        interval_override: DelaySpec | _UnsetType,
        reraise: bool,
        run_generation: int | None = None,
    ) -> tuple[Any, float]:
        tick_fn = tick_override or spec.tick
        interval_spec = (
            spec.interval
            if isinstance(interval_override, _UnsetType)
            else interval_override
        )
        def _generation_is_current() -> bool:
            return (
                run_generation is None
                or self._slot_generations.get(spec.name) == run_generation
            )

        if _generation_is_current():
            stats.last_tick_started_at = time.monotonic()
        try:
            result = await tick_fn()
        except asyncio.CancelledError:
            current_task = asyncio.current_task()
            tracked = self._tasks.get(spec.name)
            if _generation_is_current() and (
                tracked is None or tracked is current_task or tracked.done()
            ):
                stats.cancelled = True
            raise
        except Exception as exc:
            current_gen = _generation_is_current()
            if current_gen:
                stats.ticks_total += 1
                stats.ticks_failed += 1
                stats.consecutive_failures += 1
                stats.last_error_type = type(exc).__name__
                stats.last_error_message = str(exc)
                stats.last_tick_finished_at = time.monotonic()
                failures_for_backoff = stats.consecutive_failures
            else:
                failures_for_backoff = 1

            delay_exc: Exception | None = None
            try:
                base_interval = _resolve_delay(interval_spec, "interval")
                if spec.backoff is not None:
                    next_delay = spec.backoff.compute_delay(
                        failures_for_backoff,
                        default_interval=base_interval,
                    )
                    if current_gen:
                        stats.next_backoff_seconds = next_delay
                else:
                    next_delay = base_interval
                    if current_gen:
                        stats.next_backoff_seconds = None
            except Exception as resolve_err:
                delay_exc = resolve_err
                next_delay = 0.0
                if current_gen:
                    stats.next_backoff_seconds = None
                logger.warning(
                    "[LoopScheduler] failed to resolve retry interval for %r (%s: %s) after tick error %s: %s",
                    spec.name,
                    type(resolve_err).__name__,
                    resolve_err,
                    type(exc).__name__,
                    exc,
                )

            self._notify_error(spec, exc, failures_for_backoff, next_delay)
            if reraise:
                raise
            if delay_exc is not None:
                raise delay_exc from exc
            return None, next_delay
        else:
            if _generation_is_current():
                stats.ticks_total += 1
                stats.ticks_succeeded += 1
                if spec.backoff is None or spec.backoff.reset_on_success:
                    stats.consecutive_failures = 0
                stats.next_backoff_seconds = None
                stats.last_tick_finished_at = time.monotonic()
            next_delay = _resolve_delay(interval_spec, "interval")
            return result, next_delay

    def _notify_error(
        self,
        spec: PollingLoopSpec,
        exc: Exception,
        consecutive_failures: int,
        next_delay: float,
    ) -> None:
        if spec.on_error is not None:
            try:
                spec.on_error(spec.name, exc, consecutive_failures, next_delay)
            except Exception as callback_exc:
                logger.warning(
                    "[LoopScheduler] on_error callback for %r failed (%s: %s); "
                    "original error: %s: %s",
                    spec.name,
                    type(callback_exc).__name__,
                    callback_exc,
                    type(exc).__name__,
                    exc,
                )
            return
        tag = spec.log_tag or spec.name
        logger.warning(
            "[%s] polling tick failed (consecutive=%d, next_delay=%.1fs): %s: %s",
            tag,
            consecutive_failures,
            next_delay,
            type(exc).__name__,
            exc,
        )


default_loop_scheduler = BackgroundLoopScheduler()


def get_default_scheduler() -> BackgroundLoopScheduler:
    """Return the process-wide default ``BackgroundLoopScheduler`` instance."""
    return default_loop_scheduler
