"""Provider-neutral ownership records for a main TTS worker and its queues."""

import asyncio
import threading
import weakref
from contextvars import ContextVar
from dataclasses import dataclass, field
from queue import Queue
from typing import Any, Iterable

from main_logic.session_state import _GenerationSignal, _LoopSafeLatch

MAX_LIVE_TTS_RUNTIMES = 5

# Bound a single frame while preserving its header/payload ordering on cancel.
TTS_FRAME_WRITE_TIMEOUT_SECONDS = 5.0
TTS_SOCKET_CLOSE_TIMEOUT_SECONDS = 1.0
TTS_HANDLER_CANCEL_GRACE_SECONDS = 2.0

# Bounded fallback wait matching the legacy 20ms sleep for workers that do not
# yet emit ``("__interrupt_ack__", gen)`` after processing an interrupt.
TTS_INTERRUPT_ACK_TIMEOUT_SECONDS = 0.02

# Following the "disable TTS" switch in a live session (TtsLifecycleMixin.
# schedule_tts_switch_follow). The switch has to stay put for the cooldown
# before anything happens, so a mute clicked on and off again changes nothing;
# then the session has to stay idle for the settle time, so a reply whose
# audio has not reached the speakers yet is not cut.
TTS_SWITCH_COOLDOWN_SECONDS = 5.0
TTS_SWITCH_SETTLE_SECONDS = 1.0
TTS_SWITCH_POLL_SECONDS = 0.25

_SIGNAL_NOTIFY_LOCK = threading.Lock()
_SIGNAL_KNOWN_LOOPS: weakref.WeakKeyDictionary[
    _GenerationSignal, weakref.WeakSet[asyncio.AbstractEventLoop]
] = weakref.WeakKeyDictionary()


def register_signal_loop(
    signal: _GenerationSignal,
    loop: asyncio.AbstractEventLoop | None = None,
) -> None:
    """Associate ``signal`` with a live event loop for thread-safe worker wakeups."""
    if loop is None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
    if loop.is_closed():
        return
    with _SIGNAL_NOTIFY_LOCK:
        loops = _SIGNAL_KNOWN_LOOPS.get(signal)
        if loops is None:
            loops = weakref.WeakSet()
            _SIGNAL_KNOWN_LOOPS[signal] = loops
        loops.add(loop)


def _wake_signal_entry(
    signal: _GenerationSignal,
    loop: asyncio.AbstractEventLoop,
    ev: asyncio.Event,
) -> None:
    if signal._waiters.get(loop) is ev:
        signal._waiters.pop(loop, None)
    ev.set()


def _wake_signal_for_loop(
    signal: _GenerationSignal,
    loop: asyncio.AbstractEventLoop,
) -> None:
    ev = signal._waiters.pop(loop, None)
    if ev is not None:
        ev.set()


def notify_generation_signal_threadsafe(signal: _GenerationSignal) -> None:
    """Notify a ``_GenerationSignal`` safely without ever calling ``ev.set()`` off-loop.

    Increments ``signal._generation`` before snapshotting waiters so it pairs
    with ``_GenerationSignal.wait_change``'s write-waiter-then-recheck-generation
    protocol. Waiters belonging to the current running loop are woken directly;
    all other live loops (and all calls from non-loop worker threads) are woken
    exclusively via ``loop.call_soon_threadsafe(...)``.
    """
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        running_loop = None

    with _SIGNAL_NOTIFY_LOCK:
        signal._generation += 1
        entries: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        for _ in range(5):
            try:
                entries = list(signal._waiters.items())
                break
            except RuntimeError:
                continue
        known_set = _SIGNAL_KNOWN_LOOPS.get(signal)
        known_loops = tuple(known_set) if known_set is not None else ()

    seen_loops: set[asyncio.AbstractEventLoop] = set()
    for loop, ev in entries:
        if loop.is_closed():
            continue
        seen_loops.add(loop)
        if running_loop is loop:
            _wake_signal_entry(signal, loop, ev)
        else:
            try:
                loop.call_soon_threadsafe(_wake_signal_entry, signal, loop, ev)
            except RuntimeError:
                pass

    for loop in known_loops:
        if loop in seen_loops or loop.is_closed():
            continue
        if running_loop is loop:
            _wake_signal_for_loop(signal, loop)
        else:
            try:
                loop.call_soon_threadsafe(_wake_signal_for_loop, signal, loop)
            except RuntimeError:
                pass


def _wake_latch_entry(
    latch: _LoopSafeLatch,
    loop: asyncio.AbstractEventLoop,
    ev: asyncio.Event,
) -> None:
    if latch._events.get(loop) is ev:
        ev.set()


def _wake_latch_for_loop(
    latch: _LoopSafeLatch,
    loop: asyncio.AbstractEventLoop,
) -> None:
    ev = latch._events.get(loop)
    if ev is not None:
        ev.set()


def set_latch_threadsafe(
    latch: _LoopSafeLatch,
    known_loops: Iterable[asyncio.AbstractEventLoop] = (),
) -> None:
    """Set a ``_LoopSafeLatch`` safely without ever calling ``ev.set()`` off-loop."""
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        running_loop = None

    # Set _is_set before reading _events so _LoopSafeLatch.wait()'s double-check
    # observes _is_set=True if it registers after this snapshot.
    latch._is_set = True
    entries: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
    for _ in range(5):
        try:
            entries = list(latch._events.items())
            break
        except RuntimeError:
            continue

    seen_loops: set[asyncio.AbstractEventLoop] = set()
    for loop, ev in entries:
        if loop.is_closed():
            continue
        seen_loops.add(loop)
        if running_loop is loop:
            ev.set()
        else:
            try:
                loop.call_soon_threadsafe(_wake_latch_entry, latch, loop, ev)
            except RuntimeError:
                pass

    for loop in known_loops:
        if loop in seen_loops or loop.is_closed():
            continue
        if running_loop is loop:
            _wake_latch_for_loop(latch, loop)
        else:
            try:
                loop.call_soon_threadsafe(_wake_latch_for_loop, latch, loop)
            except RuntimeError:
                pass


class AsyncNotifyingQueue(Queue):
    """Thread-safe ``queue.Queue`` with generation-based asyncio wakeups.

    Workers put items from background threads as usual while async consumers
    snapshot ``signal_generation`` and await ``wait_change(gen)`` without
    polling or pulse-clear lost-wakeup races.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        super().__init__()
        self._loop = loop
        self._signal = _GenerationSignal()
        register_signal_loop(self._signal, loop)

    def _notify_on_loop(self) -> None:
        if self._loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            self._signal.notify()
            return
        try:
            self._loop.call_soon_threadsafe(self._signal.notify)
        except RuntimeError:
            pass

    def put(self, item: Any, block: bool = True, timeout: float | None = None) -> None:
        super().put(item, block=block, timeout=timeout)
        self._notify_on_loop()

    def notify_waiter(self) -> None:
        """Wake consumers immediately on external cancellation or worker exit."""
        self._notify_on_loop()

    @property
    def signal_generation(self) -> int:
        return self._signal.generation

    async def wait_change(self, seen_generation: int) -> int:
        return await self._signal.wait_change(seen_generation)


class TtsCapacityError(RuntimeError):
    """The bounded main TTS worker pool cannot admit another runtime."""


@dataclass(eq=False)
class TtsRuntimeRecord:
    thread: Any
    request_queue: Any
    response_queue: Any
    handler: asyncio.Task | None = None
    retired: bool = False
    shutdown_sent: bool = False
    supports_runtime_overlap: bool = True
    audio_done_timeout_ms: int | None = None
    cleanup_task: asyncio.Task | None = None
    fallback_task: asyncio.Task | None = None
    cleanup_complete: asyncio.Event = field(default_factory=asyncio.Event)
    handoff_safe: asyncio.Event = field(default_factory=asyncio.Event)
    state_signal: _GenerationSignal = field(default_factory=_GenerationSignal)
    interrupt_generation: int = 0
    acked_interrupt_generation: int = 0
    _interrupt_ack_waiters: dict[int, set[_LoopSafeLatch]] = field(default_factory=dict)
    _interrupt_waiters_retired: bool = False
    _interrupt_ack_lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False
    )
    _interrupt_ack_waiter_loops: weakref.WeakSet[asyncio.AbstractEventLoop] = field(
        default_factory=weakref.WeakSet, repr=False
    )

    def next_interrupt_generation(self) -> int:
        """Allocate the next monotonic interrupt generation token for this worker."""
        with self._interrupt_ack_lock:
            self.interrupt_generation += 1
            return self.interrupt_generation

    def register_interrupt_ack_waiter(self, generation: int) -> _LoopSafeLatch:
        """Return a loop-safe latch resolved once acked or retired."""
        with self._interrupt_ack_lock:
            if (
                self.retired
                or self._interrupt_waiters_retired
                or self.acked_interrupt_generation >= generation
            ):
                return _LoopSafeLatch(initial_set=True)
            waiter = _LoopSafeLatch(initial_set=False)
            try:
                self._interrupt_ack_waiter_loops.add(asyncio.get_running_loop())
            except RuntimeError:
                pass
            self._interrupt_ack_waiters.setdefault(generation, set()).add(waiter)
            return waiter

    def discard_interrupt_ack_waiter(
        self, generation: int, waiter: _LoopSafeLatch
    ) -> None:
        """Remove a timed-out or cancelled waiter so legacy workers cannot leak entries."""
        with self._interrupt_ack_lock:
            bucket = self._interrupt_ack_waiters.get(generation)
            if bucket is None:
                return
            bucket.discard(waiter)
            if not bucket:
                self._interrupt_ack_waiters.pop(generation, None)

    def resolve_interrupt_ack(self, ack_gen: Any) -> bool:
        """Advance the monotonic interrupt-ack watermark and wake all ``<= ack_gen`` waiters."""
        if isinstance(ack_gen, bool) or not isinstance(ack_gen, int) or ack_gen <= 0:
            return False
        waiters_to_wake: list[_LoopSafeLatch] = []
        with self._interrupt_ack_lock:
            if ack_gen > self.acked_interrupt_generation:
                self.acked_interrupt_generation = ack_gen
            resolved_gens = [
                gen for gen in self._interrupt_ack_waiters
                if gen <= self.acked_interrupt_generation
            ]
            for gen in resolved_gens:
                bucket = self._interrupt_ack_waiters.pop(gen, None)
                if bucket:
                    waiters_to_wake.extend(bucket)
            known_loops = tuple(self._interrupt_ack_waiter_loops)
        for waiter in waiters_to_wake:
            set_latch_threadsafe(waiter, known_loops)
        return True

    def wake_interrupt_waiters_on_retire(self) -> None:
        """Wake pending interrupt waiters on retirement without faking an ack."""
        waiters_to_wake: list[_LoopSafeLatch] = []
        with self._interrupt_ack_lock:
            self._interrupt_waiters_retired = True
            for bucket in self._interrupt_ack_waiters.values():
                waiters_to_wake.extend(bucket)
            self._interrupt_ack_waiters.clear()
            known_loops = tuple(self._interrupt_ack_waiter_loops)
        for waiter in waiters_to_wake:
            set_latch_threadsafe(waiter, known_loops)


# Task-local identity also follows notifications scheduled by a handler. A late
# task cannot acquire the replacement runtime simply by rereading the manager.
tts_output_runtime: ContextVar[TtsRuntimeRecord | None] = ContextVar(
    "tts_output_runtime", default=None
)
