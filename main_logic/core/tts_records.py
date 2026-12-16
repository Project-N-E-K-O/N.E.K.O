"""Provider-neutral ownership records for a main TTS worker and its queues."""

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
from queue import Queue
from typing import Any

from main_logic.session_state import _GenerationSignal, _LoopSafeLatch

MAX_LIVE_TTS_RUNTIMES = 5

# Bound a single frame while preserving its header/payload ordering on cancel.
TTS_FRAME_WRITE_TIMEOUT_SECONDS = 5.0
TTS_SOCKET_CLOSE_TIMEOUT_SECONDS = 1.0
TTS_HANDLER_CANCEL_GRACE_SECONDS = 2.0

# Bounded fallback wait for legacy or mock workers that do not emit
# ``("__interrupt_ack__", gen)`` after processing an interrupt.
TTS_INTERRUPT_ACK_TIMEOUT_SECONDS = 0.05

# Following the "disable TTS" switch in a live session (TtsLifecycleMixin.
# schedule_tts_switch_follow). The switch has to stay put for the cooldown
# before anything happens, so a mute clicked on and off again changes nothing;
# then the session has to stay idle for the settle time, so a reply whose
# audio has not reached the speakers yet is not cut.
TTS_SWITCH_COOLDOWN_SECONDS = 5.0
TTS_SWITCH_SETTLE_SECONDS = 1.0
TTS_SWITCH_POLL_SECONDS = 0.25


def notify_generation_signal_threadsafe(signal: _GenerationSignal) -> None:
    """Notify a ``_GenerationSignal`` safely from the event loop or a worker thread."""
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        running_loop = None
    if running_loop is not None:
        signal.notify()
        return
    loops = [
        loop for loop in list(signal._waiters.keys())
        if not loop.is_closed()
    ]
    if not loops:
        signal.notify()
        return
    scheduled = False
    for loop in loops:
        try:
            loop.call_soon_threadsafe(signal.notify)
            scheduled = True
        except RuntimeError:
            pass
    if not scheduled:
        signal.notify()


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

    def next_interrupt_generation(self) -> int:
        """Allocate the next monotonic interrupt generation token for this worker."""
        self.interrupt_generation += 1
        return self.interrupt_generation

    def register_interrupt_ack_waiter(self, generation: int) -> _LoopSafeLatch:
        """Return a loop-safe latch resolved once ``acked_interrupt_generation >= generation``."""
        if self.acked_interrupt_generation >= generation:
            return _LoopSafeLatch(initial_set=True)
        waiter = _LoopSafeLatch(initial_set=False)
        self._interrupt_ack_waiters.setdefault(generation, set()).add(waiter)
        return waiter

    def discard_interrupt_ack_waiter(
        self, generation: int, waiter: _LoopSafeLatch
    ) -> None:
        """Remove a timed-out or cancelled waiter so legacy workers cannot leak entries."""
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
        if ack_gen > self.acked_interrupt_generation:
            self.acked_interrupt_generation = ack_gen
        resolved_gens = [
            gen for gen in list(self._interrupt_ack_waiters.keys())
            if gen <= self.acked_interrupt_generation
        ]
        for gen in resolved_gens:
            waiters = self._interrupt_ack_waiters.pop(gen, None)
            if waiters:
                for waiter in waiters:
                    waiter.set()
        return True

    def wake_interrupt_waiters_on_retire(self) -> None:
        """Wake pending interrupt waiters on retirement without faking an ack."""
        waiters: list[_LoopSafeLatch] = []
        for bucket in list(self._interrupt_ack_waiters.values()):
            waiters.extend(bucket)
        self._interrupt_ack_waiters.clear()
        if not waiters:
            return
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is None:
            for waiter in waiters:
                loops = [
                    loop for loop in list(waiter._events.keys())
                    if not loop.is_closed()
                ]
                if not loops:
                    waiter.set()
                else:
                    for loop in loops:
                        try:
                            loop.call_soon_threadsafe(waiter.set)
                        except RuntimeError:
                            pass
            return
        for waiter in waiters:
            waiter.set()


# Task-local identity also follows notifications scheduled by a handler. A late
# task cannot acquire the replacement runtime simply by rereading the manager.
tts_output_runtime: ContextVar[TtsRuntimeRecord | None] = ContextVar(
    "tts_output_runtime", default=None
)
