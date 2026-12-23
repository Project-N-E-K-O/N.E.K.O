"""The event loop of the stack under test: simulated loop clock and fast-forward.

Every ``asyncio.sleep``, ``wait_for`` timeout and ``call_later`` in the child
process is measured against ``loop.time()``. :class:`SimEventLoop` answers that
with the :class:`~tests.nekobox.clock.sim_clock.SimClock` monotonic clock, so a
jump of eight hours makes every sleeper due within those hours runnable.

Fast-forward (:meth:`SimEventLoop.advance_to`) does not jump in one go. It
repeats: wait until nothing is in flight, jump to the next *wake point*, let
whatever woke run to its next wait. That keeps the order and the simulated
time at which each background task runs the same as if the hours had really
passed.

Wake points are timers that product code asked for with a delay of at least
``wake_min_delay`` seconds (30 by default; every memory loop sleeps at least that long). Each timer is tagged when it is scheduled, from the
call stack: who asked (the first frame outside ``asyncio``) and how (a sleep,
a timeout, a bare ``call_later``). Timers of libraries (uvicorn's tick, HTTP
keep-alive) and shorter product timers (0.2 s to 20 s polls and heartbeats) are
not wake points: they still fire, in real time or swept along by the next
jump, so they run at least as often as steps land, but stepping through each
of them would turn one simulated day into millions of steps without changing
what the memory loops see.

"In flight" is: an outbound HTTP request the tracker counts, a job in the
executor, a callback waiting in the ready queue, or the hold after a failed
or rate-limited outbound request (remote rate limits live in real time, so a
retry wait must not be skipped).
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import os
import sys
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable

from tests.nekobox.clock.sim_clock import SimClock

_BaseLoop = asyncio.ProactorEventLoop if sys.platform == "win32" else asyncio.SelectorEventLoop

_ASYNCIO_DIR = os.path.normcase(os.path.dirname(os.path.abspath(asyncio.__file__))) + os.sep
_THIS_FILE = os.path.normcase(os.path.abspath(__file__))

_TIMEOUT_FRAME_NAMES = frozenset({"wait_for", "reschedule", "timeout", "timeout_at", "wait", "_wait", "__aenter__"})

#: Not part of the product even though they live in the checkout.
_NON_PRODUCT_TOP_LEVEL = frozenset({"tests", ".venv", "venv", "node_modules", ".claude", ".git"})

DEFAULT_WAKE_MIN_DELAY = 30.0
#: A timer scheduled with ``call_at`` carries a deadline, not a delay; the delay
#: is worked out from a second clock reading and comes out short by the time
#: between the two. This much shortfall still counts as reaching the threshold.
CALL_AT_SLACK = 0.05
#: Wake points this close after the one being jumped to are taken in the same
#: step. They still fire in order; their simulated times are off by at most this.
DEFAULT_COALESCE_SECONDS = 1.0
#: Executor jobs that only wait for something else (a blocking queue reader, a
#: thread waiting on an event). They are parked, not working: whatever they
#: wait for shows up as activity of its own.
PARKING_CALLS = frozenset(
    {
        "Queue.get",
        "SimpleQueue.get",
        "JoinableQueue.get",
        "Event.wait",
        "Condition.wait",
        "Thread.join",
        "Connection.recv",
        "Connection.recv_bytes",
        "Connection.poll",
    }
)
#: Any other executor job older than this (real seconds) is treated the same way.
EXECUTOR_PARKED_AFTER = 300.0
#: Consecutive idle looks before the loop counts as quiet.
QUIET_ROUNDS = 3
#: Longest real wait between two looks while something is in flight. The wait
#: ends earlier whenever an executor job or a tracked call finishes.
BUSY_POLL_SECONDS = 0.05


@dataclass(frozen=True)
class TimerTag:
    """Who scheduled a timer and how."""

    kind: str  # "sleep" | "timeout" | "timer"
    product: bool
    origin: str  # "<relative file>:<function>"
    line: int
    delay: float
    #: True when ``delay`` is what the caller asked for (``call_later``), False
    #: when it was worked out from a deadline (``call_at``).
    exact: bool = False


@dataclass
class AdvanceStats:
    """What one fast-forward did."""

    requested_seconds: float = 0.0
    steps: int = 0
    jumped_seconds: float = 0.0
    real_seconds: float = 0.0
    reached: bool = False
    busy: dict[str, int] | None = None
    executor_jobs: dict[str, int] | None = None
    stopped_by: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_seconds": self.requested_seconds,
            "steps": self.steps,
            "jumped_seconds": self.jumped_seconds,
            "real_seconds": self.real_seconds,
            "reached": self.reached,
            "busy": dict(self.busy or {}),
            "executor_jobs": dict(self.executor_jobs or {}),
            "stopped_by": self.stopped_by,
        }


class OriginClassifier:
    """Maps a source file to (is product code, short display name). Cached."""

    def __init__(self, repo_root: str) -> None:
        self._root = os.path.normcase(os.path.abspath(repo_root)).rstrip("\\/") + os.sep
        self._cache: dict[str, tuple[bool, str]] = {}

    def classify(self, filename: str) -> tuple[bool, str]:
        hit = self._cache.get(filename)
        if hit is not None:
            return hit
        normalized = os.path.normcase(os.path.abspath(filename))
        product = False
        short = filename
        if normalized.startswith(self._root):
            relative = normalized[len(self._root):].replace("\\", "/")
            short = relative
            top = relative.split("/", 1)[0]
            product = top not in _NON_PRODUCT_TOP_LEVEL and "site-packages" not in relative
        else:
            marker = "site-packages" + os.sep
            index = normalized.rfind(marker)
            if index >= 0:
                short = normalized[index + len(marker):].replace("\\", "/")
        result = (product, short)
        self._cache[filename] = result
        return result


class _SubmitCapture:
    """Stands in for an executor for one ``run_in_executor`` call and keeps the future it returned.

    The base class submits the job and returns only an asyncio wrapper around
    the executor's future; this is how the loop gets hold of the latter.
    """

    __slots__ = ("_executor", "future")

    def __init__(self, executor: Any) -> None:
        self._executor = executor
        self.future: Any = None

    def submit(self, fn, /, *args, **kwargs):
        self.future = self._executor.submit(fn, *args, **kwargs)
        return self.future


class SimEventLoop(_BaseLoop):  # type: ignore[misc, valid-type]
    """An asyncio loop whose clock is the simulated monotonic clock."""

    def __init__(
        self,
        clock: SimClock,
        *,
        repo_root: str,
        wake_min_delay: float = DEFAULT_WAKE_MIN_DELAY,
        coalesce_seconds: float = DEFAULT_COALESCE_SECONDS,
        busy_probe: Callable[[], str] | None = None,
    ) -> None:
        super().__init__()
        self._nb_clock = clock
        self._nb_classifier = OriginClassifier(repo_root)
        self._nb_wake_min_delay = wake_min_delay
        self._nb_coalesce_seconds = max(0.0, coalesce_seconds)
        self._nb_busy_probe = busy_probe
        self._nb_tags: dict[int, TimerTag] = {}
        self._nb_default_executor: Any = None
        # The delay call_later() was asked for, on its way down to call_at().
        self._nb_requested_delay: float | None = None
        # key -> (real start, function name, parked from the start)
        self._nb_executor_jobs: dict[int, tuple[float, str, bool]] = {}
        self._nb_executor_seq = 0
        # Wake log: (simulated epoch seconds, index into _nb_wake_origins).
        self._nb_wake_origins: list[str] = []
        self._nb_wake_origin_index: dict[str, int] = {}
        self._nb_wakes: list[tuple[float, int]] = []
        self._nb_advancing = False
        self._nb_activity: asyncio.Event | None = None
        self._nb_advance_executor: Counter[str] | None = None

    # ------------------------------------------------------------------ clock

    def time(self) -> float:
        return self._nb_clock.monotonic()

    # ----------------------------------------------------------------- timers

    def call_later(self, delay, callback, *args, context=None):  # type: ignore[override]
        # The base class turns the delay into a deadline and hands it to
        # call_at(). Working the delay back out there needs a second clock
        # reading, and "30 seconds" would come out as 29.99999: just under a
        # 30 second threshold. Keep what was asked for.
        self._nb_requested_delay = delay
        try:
            return super().call_later(delay, callback, *args, context=context)
        finally:
            self._nb_requested_delay = None

    def call_at(self, when, callback, *args, context=None):  # type: ignore[override]
        requested, self._nb_requested_delay = self._nb_requested_delay, None
        tag = self._nb_tag_for(when, requested)
        if self._nb_is_wake_point(tag):
            handle = super().call_at(when, self._nb_fire, tag, callback, args, context=context)
        else:
            handle = super().call_at(when, callback, *args, context=context)
        tags = self._nb_tags
        tags[id(handle)] = tag
        if len(tags) > 4 * len(self._scheduled) + 256:
            self._nb_prune_tags()
        return handle

    def _nb_fire(self, tag: TimerTag, callback, args) -> None:
        index = self._nb_wake_origin_index.get(tag.origin)
        if index is None:
            index = len(self._nb_wake_origins)
            self._nb_wake_origins.append(tag.origin)
            self._nb_wake_origin_index[tag.origin] = index
        self._nb_wakes.append((time.time(), index))
        callback(*args)

    def _nb_is_wake_point(self, tag: TimerTag) -> bool:
        return tag.product and tag.delay >= self._nb_wake_min_delay - (0.0 if tag.exact else CALL_AT_SLACK)

    def _nb_tag_for(self, when: float, requested: float | None = None) -> TimerTag:
        exact = requested is not None
        delay = float(requested) if requested is not None else when - self.time()
        kind = "timer"
        frame = sys._getframe(2)
        depth = 0
        while frame is not None and depth < 64:
            code = frame.f_code
            filename = os.path.normcase(code.co_filename)
            if filename.startswith(_ASYNCIO_DIR):
                name = code.co_name
                if name == "sleep":
                    kind = "sleep"
                elif kind == "timer" and name in _TIMEOUT_FRAME_NAMES:
                    kind = "timeout"
            elif (
                filename == _THIS_FILE
                or filename.endswith(os.path.normcase(os.path.join("app", "memory_server", "loop_scheduler.py")))
                or (
                    code.co_name == "_sleep"
                    and os.path.normcase(os.path.join("app", "memory_server", "")) in filename
                )
            ):
                pass
            else:
                break
            frame = frame.f_back
            depth += 1
        if frame is None:
            return TimerTag(kind=kind, product=False, origin="<unknown>", line=0, delay=delay, exact=exact)
        code = frame.f_code
        product, short = self._nb_classifier.classify(code.co_filename)
        return TimerTag(
            kind=kind,
            product=product,
            origin=f"{short}:{getattr(code, 'co_qualname', code.co_name)}",
            line=frame.f_lineno,
            delay=delay,
            exact=exact,
        )

    def _nb_prune_tags(self) -> None:
        live = {id(handle) for handle in self._scheduled}
        self._nb_tags = {key: tag for key, tag in self._nb_tags.items() if key in live}

    def nb_pending_timers(self) -> list[dict[str, Any]]:
        """Every live timer with its tag, soonest first. For diagnostics."""
        now = self.time()
        rows = []
        for handle in list(self._scheduled):
            if handle._cancelled:
                continue
            tag = self._nb_tags.get(id(handle))
            rows.append(
                {
                    "due_in": round(handle._when - now, 3),
                    "kind": tag.kind if tag else "?",
                    "product": bool(tag and tag.product),
                    "origin": tag.origin if tag else "?",
                    "line": tag.line if tag else 0,
                    "delay": round(tag.delay, 3) if tag else None,
                }
            )
        rows.sort(key=lambda row: row["due_in"])
        return rows

    def nb_next_wake(self) -> float | None:
        """Loop time of the earliest pending wake point, or None."""
        earliest: float | None = None
        tags = self._nb_tags
        for handle in self._scheduled:
            if handle._cancelled:
                continue
            tag = tags.get(id(handle))
            if tag is None or not self._nb_is_wake_point(tag):
                continue
            when = handle._when
            if earliest is None or when < earliest:
                earliest = when
        return earliest

    # --------------------------------------------------------------- executor

    def set_default_executor(self, executor):  # type: ignore[override]
        super().set_default_executor(executor)
        self._nb_default_executor = executor

    def run_in_executor(self, executor, func, *args):  # type: ignore[override]
        # A job counts as in flight until the executor's own future is done,
        # not until the future the caller holds is done. The caller's is an
        # asyncio wrapper around the executor's; cancelling the wrapper does
        # not stop a thread that has already started, and only the executor's
        # future knows whether it had. That future is done exactly when the
        # work has returned, raised, or was cancelled before anything ran.
        if executor is None:
            if self._nb_default_executor is None:
                # What the base class would make on first use; made here so
                # that the job can be handed to it through the capture below.
                self.set_default_executor(concurrent.futures.ThreadPoolExecutor(thread_name_prefix="asyncio"))
            executor = self._nb_default_executor
        capture = _SubmitCapture(executor)
        future = super().run_in_executor(capture, func, *args)
        self._nb_executor_seq += 1
        key = self._nb_executor_seq
        name = getattr(func, "__qualname__", None) or getattr(func, "__name__", None) or type(func).__name__
        wrapped = getattr(func, "func", None)  # functools.partial, as asyncio.to_thread passes
        if wrapped is not None:
            inner = getattr(wrapped, "__qualname__", None)
            if inner == "Context.run" and getattr(func, "args", None):
                target = func.args[0]
                inner = getattr(target, "__qualname__", None) or getattr(target, "__name__", None) or inner
            name = inner or name
        self._nb_executor_jobs[key] = (self._nb_clock.real_monotonic(), str(name), str(name) in PARKING_CALLS)
        if self._nb_advance_executor is not None:
            self._nb_advance_executor[str(name)] += 1
        # Runs in whichever thread completes the executor's future: a worker
        # when the work returns, this thread when a queued job is cancelled.
        capture.future.add_done_callback(lambda _done, _key=key: self._nb_executor_returned(_key))
        return future

    def _nb_executor_returned(self, key: int) -> None:
        """The executor's future of a job is done. Called from any thread."""
        try:
            self.call_soon_threadsafe(self._nb_executor_done, key)
        except RuntimeError:
            # The loop is closed: nobody is fast-forwarding any more.
            pass

    def _nb_executor_done(self, key: int) -> None:
        self._nb_executor_jobs.pop(key, None)
        if self._nb_activity is not None:
            self._nb_activity.set()

    def nb_poke(self) -> None:
        """Tell a waiting fast-forward that something in flight just finished. Thread-safe."""
        if self._nb_activity is not None and not self.is_closed():
            try:
                self.call_soon_threadsafe(self._nb_activity.set)
            except RuntimeError:
                pass  # the loop is closing

    async def _nb_wait_for_change(self, limit: float) -> None:
        activity = self._nb_activity
        if activity is None:
            await asyncio.sleep(limit)
            return
        activity.clear()
        try:
            await asyncio.wait_for(activity.wait(), timeout=limit)
        except asyncio.TimeoutError:
            # Nothing finished within the limit; the caller looks again anyway.
            pass

    def nb_executor_jobs(self) -> list[dict[str, Any]]:
        now = self._nb_clock.real_monotonic()
        return [
            {"age_real": round(now - started, 3), "func": name, "parked": parked}
            for started, name, parked in list(self._nb_executor_jobs.values())
        ]

    def _nb_executor_busy(self) -> bool:
        if not self._nb_executor_jobs:
            return False
        horizon = self._nb_clock.real_monotonic() - EXECUTOR_PARKED_AFTER
        return any(
            started > horizon and not parked for started, _name, parked in self._nb_executor_jobs.values()
        )

    # ------------------------------------------------------------------- busy

    def nb_busy_reason(self) -> str:
        """Why the loop is not quiet right now; empty when it is."""
        if self._nb_busy_probe is not None:
            reason = self._nb_busy_probe()
            if reason:
                return reason
        if self._nb_executor_busy():
            return "executor"
        if self._ready:
            return "ready"
        return ""

    # ---------------------------------------------------------------- advance

    async def advance_to(
        self, target_epoch: float, *, max_real_seconds: float | None = None, at_once: bool = False
    ) -> AdvanceStats:
        """Move simulated wall time forward to ``target_epoch``, wake point by wake point.

        Returns as soon as simulated time reaches the target, whether or not
        work is still in flight: time also passes on its own, at real speed.
        Jumps only happen while nothing is in flight.

        ``at_once``: one jump to the target, waking nobody on the way, as a
        laptop with its lid closed: nothing runs in those hours, and when it
        opens every timer that came due in between fires, once, together.
        The jump still waits until nothing is in flight.
        """
        if self._nb_advancing:
            raise RuntimeError("another advance is already running")
        self._nb_advancing = True
        if self._nb_activity is None:
            self._nb_activity = asyncio.Event()
        self._nb_advance_executor = Counter()
        clock = self._nb_clock
        stats = AdvanceStats(busy=Counter())
        started_real = clock.real_monotonic()
        stats.requested_seconds = max(0.0, target_epoch - time.time())
        quiet = 0
        try:
            while True:
                remaining = target_epoch - time.time()
                if remaining <= 0:
                    stats.reached = True
                    break
                if max_real_seconds is not None and clock.real_monotonic() - started_real > max_real_seconds:
                    stats.stopped_by = "max_real_seconds"
                    break
                reason = self.nb_busy_reason()
                if reason:
                    quiet = 0
                    stats.busy[reason] += 1  # type: ignore[index]
                    if reason == "ready":
                        await asyncio.sleep(0)
                    else:
                        await self._nb_wait_for_change(min(BUSY_POLL_SECONDS, remaining))
                    continue
                quiet += 1
                if quiet < QUIET_ROUNDS:
                    await asyncio.sleep(0)
                    continue
                quiet = 0
                loop_now = self.time()
                loop_target = loop_now + remaining
                next_wake = None if at_once else self.nb_next_wake()
                if next_wake is None:
                    destination = loop_target
                else:
                    destination = min(next_wake + self._nb_coalesce_seconds, loop_target)
                if destination > loop_now:
                    clock.jump(destination - loop_now)
                    stats.steps += 1
                    stats.jumped_seconds += destination - loop_now
                # Two turns of the loop: one moves due timers to the ready
                # queue, the next runs what they woke.
                await asyncio.sleep(0)
                await asyncio.sleep(0)
        finally:
            self._nb_advancing = False
            stats.executor_jobs = dict(self._nb_advance_executor.most_common(12))
            self._nb_advance_executor = None
            stats.real_seconds = clock.real_monotonic() - started_real
            # The shifts of this fast-forward go to the run's journal now: a
            # stack that is killed keeps what it wrote up to its last one.
            clock.flush_journal()
        return stats

    async def wait_quiet(self, *, max_real_seconds: float = 30.0) -> bool:
        """Wait, in real time, until nothing is in flight. False on timeout."""
        clock = self._nb_clock
        if self._nb_activity is None:
            self._nb_activity = asyncio.Event()
        started = clock.real_monotonic()
        quiet = 0
        while clock.real_monotonic() - started < max_real_seconds:
            reason = self.nb_busy_reason()
            if reason:
                quiet = 0
                if reason == "ready":
                    await asyncio.sleep(0)
                else:
                    await self._nb_wait_for_change(BUSY_POLL_SECONDS)
                continue
            quiet += 1
            if quiet >= QUIET_ROUNDS:
                return True
            await asyncio.sleep(0)
        return False

    # -------------------------------------------------------------- wake log

    def nb_wakes_since(self, index: int) -> dict[str, Any]:
        """Wake points that fired since ``index`` (a cursor from an earlier call)."""
        entries = self._nb_wakes[index:]
        return {
            "next": index + len(entries),
            "origins": list(self._nb_wake_origins),
            "wakes": [[round(stamp, 3), origin] for stamp, origin in entries],
        }


__all__ = [
    "AdvanceStats",
    "DEFAULT_COALESCE_SECONDS",
    "DEFAULT_WAKE_MIN_DELAY",
    "OriginClassifier",
    "SimEventLoop",
    "TimerTag",
]
