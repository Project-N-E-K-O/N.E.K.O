"""The simulated clock of the stack under test.

Lives in the child process only. One :class:`SimClock` moves both clocks the
product reads by the same amount:

- **Wall time** (``time.time``, ``datetime.now`` and their relatives) through
  ``time-machine``, which swaps the C functions, so every import form in every
  thread follows.
- **Monotonic time** (``time.monotonic`` / ``time.monotonic_ns``) by rebinding
  the two names on the ``time`` module before any product module is imported.
  Standard-library modules that bound the function at interpreter start
  (``threading``, ``queue``, ``subprocess``) keep the real one, which is what
  their real waits need.

Simulated time is always ``real time + offset``: it ticks at real speed, and
the offset only grows, in jumps the orchestrator asks for while nothing is in
flight. A model call that takes four real seconds therefore takes four
simulated seconds, and its timeouts mean what they mean in production.

What this cannot reach is listed in ``tests/nekobox/clock/timing_registry.json``
and checked by ``tests/unit/test_nekobox_timing_guard.py``: native code that
reads the OS clock (SQLite, OpenSSL), sleeps inside threads, and file
modification times, which the OS stamps in real time. For the last one
:meth:`SimClock.sim_time_of_real` maps a real timestamp to the simulated time
that was current when it was taken.
"""
from __future__ import annotations

import bisect
import datetime as dt
import time
from typing import Any

_real_monotonic = time.monotonic
_real_monotonic_ns = time.monotonic_ns

NANOS = 1_000_000_000


class SimClock:
    """Wall and monotonic clocks shifted by one shared, growing offset."""

    def __init__(self) -> None:
        self._offset_ns = 0
        self._traveller: Any = None
        self._escape: Any = None
        # sim wall - real wall, in seconds, before any jump.
        self._base_shift = 0.0
        # Parallel lists: real wall time of each jump, total jumped after it.
        self._jump_real: list[float] = []
        self._jump_total: list[float] = []
        self.installed = False

    # ------------------------------------------------------------------ install

    def install(self, start: dt.datetime) -> None:
        """Start simulated time at ``start`` (naive, in the machine's zone).

        Must run before any product module is imported: module-level
        ``datetime.now()`` calls and ``from time import monotonic`` bindings
        made afterwards then see simulated time.
        """
        if self.installed:
            raise RuntimeError("SimClock is already installed in this process")
        import time_machine

        if start.tzinfo is not None:
            raise ValueError("start must be a naive local datetime")
        real_before = time.time()  # still the real clock: travel has not started
        self._escape = time_machine.escape_hatch
        destination = start.astimezone()  # aware, in the system zone
        self._traveller = time_machine.travel(destination, tick=True).start()
        # With tick=True the first read pins "now" to the destination.
        sim_now = time.time()
        self._base_shift = sim_now - real_before

        time.monotonic = self.monotonic
        time.monotonic_ns = self.monotonic_ns
        self.installed = True

    # -------------------------------------------------------------------- clocks

    def monotonic(self) -> float:
        return _real_monotonic() + self._offset_ns / NANOS

    def monotonic_ns(self) -> int:
        return _real_monotonic_ns() + self._offset_ns

    def real_monotonic(self) -> float:
        return _real_monotonic()

    def real_time(self) -> float:
        """The machine's wall clock, untouched by the simulation."""
        if self._escape is None or not self._escape.is_travelling():
            return time.time()
        return self._escape.time.time()

    def now(self) -> dt.datetime:
        """Simulated wall time, naive local."""
        return dt.datetime.now()

    @property
    def jumped_seconds(self) -> float:
        return self._offset_ns / NANOS

    # --------------------------------------------------------------------- jumps

    def jump(self, seconds: float) -> None:
        """Move both clocks forward by ``seconds``. Never backwards."""
        if not self.installed:
            raise RuntimeError("SimClock is not installed")
        if seconds < 0:
            raise ValueError("simulated time cannot move backwards")
        if seconds == 0:
            return
        delta_ns = round(seconds * NANOS)
        self._offset_ns += delta_ns
        self._traveller.shift(delta_ns / NANOS)
        self._jump_real.append(self.real_time())
        self._jump_total.append(self._offset_ns / NANOS)

    def shift_at_real(self, real_timestamp: float) -> float:
        """``sim wall - real wall`` as it was at ``real_timestamp``."""
        index = bisect.bisect_right(self._jump_real, real_timestamp)
        jumped = self._jump_total[index - 1] if index else 0.0
        return self._base_shift + jumped

    def sim_time_of_real(self, real_timestamp: float) -> float:
        """The simulated wall time that was current at a real timestamp.

        For file modification times: the OS stamps them with the real clock,
        and code that compares one against ``time.time()`` would otherwise see
        every file as older (or newer) than it is by the whole shift.
        """
        return real_timestamp + self.shift_at_real(real_timestamp)

    def snapshot(self) -> dict[str, Any]:
        now = self.now()
        return {
            "sim_now": now.isoformat(timespec="seconds"),
            "sim_epoch": time.time(),
            "real_epoch": self.real_time(),
            "jumped_seconds": self.jumped_seconds,
            "jumps": len(self._jump_real),
        }


__all__ = ["SimClock"]
