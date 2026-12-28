"""asyncio's time limits, without charging them for a frozen machine.

``asyncio.wait_for(x, 2)`` sets one timer for the whole two seconds. A CI runner
can stall every process for longer than that; when this one wakes up, the timer
is due together with the last steps of ``x``, the timer runs first, and the wait
fails although nothing was wrong.

``install()`` (called by tests/conftest.py and by plugin/tests/conftest.py) replaces
``asyncio.wait_for``, ``asyncio.timeout``, ``asyncio.timeout_at`` and the timer inside
``asyncio.wait`` for the whole test process, product code included. A limit is then cut into
rounds of ``ROUND_S``. Each round is charged for the time it really took, but
for no more than ``ROUND_CHARGE_CAP_S``, so a stall uses up one round's cap and
not the whole limit. A stall never ends a wait by itself: when that charge leaves
less than a round of the limit, what the stall held up still gets a whole one.

On a machine that keeps running nothing changes. The last round ends at the very
moment the single timer would have, so a limit is as long as before, and a wait
that is over within its first round sets one timer, as before. Only the order of
callbacks due at the very same moment can differ, since the last round's timer is
set later; asyncio never promised that order.

A test whose subject is the wall clock itself (it moves the clock and expects the
limit to be up at once) has limits timed as in the standard library with
``@pytest.mark.usefixtures("wall_clock_timeouts")``, or for a part of the test
with ``with wall_clock_timeouts():``. There is no automatic detection of a
replaced clock on purpose: a stall is simulated by moving the clock, so the
protection would switch itself off exactly where it is being checked.

Still on the wall clock: ``asyncio.sleep``, waits of threads, polling loops that
compare the time themselves (use ``tests/support/loop_waits.py``), deadlines
the product works out from ``time.monotonic()``, and child processes with an
interpreter of their own.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import sys
from collections.abc import Callable, Iterator
from typing import Any

if sys.version_info[:2] != (3, 11):
    raise RuntimeError(
        "tests/support/stall_free_timeouts.py stands in for parts of Python 3.11's asyncio, and this is "
        f"Python {sys.version_info[0]}.{sys.version_info[1]}. Before letting it run here, compare with the new "
        "version's source: wait_for() below is a copy of asyncio/tasks.py with another timer (from 3.12 on it is "
        "written around asyncio.timeout() and no longer wraps a coroutine in a task); _wait() relies on what the "
        "function of the same name asks of its loop; _StallFreeTimeout relies on Timeout.reschedule() keeping its "
        "timer in _timeout_handler. Then update the version checked here."
    )

events, tasks, timeouts = asyncio.events, asyncio.tasks, asyncio.timeouts

ROUND_S = 0.1
# Longer than a round, so that a timer waking up late (15 ms on Windows) or a slow
# turn of the loop is charged in full and a limit does not grow on a busy machine.
ROUND_CHARGE_CAP_S = 0.25

# How many scopes of wall_clock_timeouts() are open. The replaced functions stay in place and
# look here when they set a timer: putting the standard library's back for a while would tie the
# timing of a name bound with ``from asyncio import timeout`` to when that import ran.
_wall_clock_scopes = 0


class _ChargedTimer:
    """Stands in for the ``TimerHandle`` of a time limit: runs ``callback`` once the limit is used up."""

    __slots__ = ("_args", "_callback", "_deadline", "_handle", "_loop", "_round_began")

    def __init__(self, loop: asyncio.AbstractEventLoop, deadline: float, callback: Callable[..., object], *args: Any):
        self._loop = loop
        self._deadline = deadline
        self._callback = callback
        self._args = args
        self._start_round(loop.time())

    def _start_round(self, now: float) -> None:
        self._round_began = now
        self._handle = self._loop.call_at(min(now + ROUND_S, self._deadline), self._end_round)

    def _end_round(self) -> None:
        now = self._loop.time()
        not_charged = now - self._round_began - ROUND_CHARGE_CAP_S
        if not_charged > 0:
            self._deadline += not_charged
            if self._deadline - now > ROUND_S:
                self._start_round(now)
            else:
                # One plain timer, so that a loop blocked in every round still runs into its limit.
                self._handle = self._loop.call_later(ROUND_S, self._run)
        elif self._handle.when() < self._deadline and now < self._deadline:
            self._start_round(now)
        else:
            self._run()

    def _run(self) -> None:
        self._handle = None  # The handle refers back to this timer.
        self._callback(*self._args)

    def cancel(self) -> None:
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None


def _call_later(
    loop: asyncio.AbstractEventLoop, delay: float, callback: Callable[..., object], *args: Any
) -> asyncio.TimerHandle | _ChargedTimer:
    if delay <= 0 or _wall_clock_scopes:
        return loop.call_later(delay, callback, *args)
    return _ChargedTimer(loop, loop.time() + delay, callback, *args)


async def wait_for(fut, timeout):
    """``asyncio.wait_for`` of Python 3.11, line for line except for ``timeout_handle``."""
    if timeout is None or timeout <= 0:
        return await _stdlib_wait_for(fut, timeout)

    loop = events.get_running_loop()
    waiter = loop.create_future()
    timeout_handle = _call_later(loop, timeout, tasks._release_waiter, waiter)
    cb = functools.partial(tasks._release_waiter, waiter)

    fut = tasks.ensure_future(fut, loop=loop)
    fut.add_done_callback(cb)

    try:
        # wait until the future completes or the timeout
        try:
            await waiter
        except asyncio.CancelledError:
            if fut.done():
                return fut.result()
            else:
                fut.remove_done_callback(cb)
                # We must ensure that the task is not running
                # after wait_for() returns.
                # See https://bugs.python.org/issue32751
                await tasks._cancel_and_wait(fut, loop=loop)
                raise

        if fut.done():
            return fut.result()
        else:
            fut.remove_done_callback(cb)
            # We must ensure that the task is not running
            # after wait_for() returns.
            # See https://bugs.python.org/issue32751
            await tasks._cancel_and_wait(fut, loop=loop)
            # In case task cancellation failed with some
            # exception, we should re-raise it
            # See https://bugs.python.org/issue40607
            try:
                return fut.result()
            except asyncio.CancelledError as exc:
                raise TimeoutError() from exc
    finally:
        timeout_handle.cancel()


class _WaitLoop:
    """The two things ``asyncio.tasks._wait`` asks of its loop; the timer is a charged one."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.create_future = loop.create_future
        self.call_later = functools.partial(_call_later, loop)


async def _wait(fs, timeout, return_when, loop):
    """What ``asyncio.wait`` runs once it has checked its arguments."""
    return await _stdlib_wait(fs, timeout, return_when, _WaitLoop(loop))


class _StallFreeTimeout(timeouts.Timeout):
    """``when()`` still gives the deadline that was asked for, whatever stalls were not charged."""

    def reschedule(self, when: float | None) -> None:
        super().reschedule(when)
        # A deadline that has passed already is a plain Handle, due on the next turn of the loop.
        if not _wall_clock_scopes and isinstance(self._timeout_handler, asyncio.TimerHandle):
            self._timeout_handler.cancel()
            self._timeout_handler = _ChargedTimer(events.get_running_loop(), when, self._on_timeout)


def timeout(delay: float | None) -> timeouts.Timeout:
    loop = events.get_running_loop()
    return _StallFreeTimeout(loop.time() + delay if delay is not None else None)


def timeout_at(when: float | None) -> timeouts.Timeout:
    return _StallFreeTimeout(when)


_stdlib_wait_for = tasks.wait_for
_stdlib_wait = tasks._wait

_REPLACED = (
    (asyncio, "wait_for", wait_for),
    (tasks, "wait_for", wait_for),
    (tasks, "_wait", _wait),
    (asyncio, "timeout", timeout),
    (timeouts, "timeout", timeout),
    (asyncio, "timeout_at", timeout_at),
    (timeouts, "timeout_at", timeout_at),
)
# What was there before, for the tests that compare the two.
_STDLIB = tuple((owner, name, getattr(owner, name)) for owner, name, _ in _REPLACED)


def install() -> None:
    """Replace asyncio's time limits in this process.

    Call it before anything runs ``from asyncio import wait_for``: such a name keeps
    what it was bound to.
    """
    for owner, name, function in _REPLACED:
        setattr(owner, name, function)


@contextlib.contextmanager
def wall_clock_timeouts() -> Iterator[None]:
    """Time the limits that are set while the scope is open by the wall clock, as the standard library does."""
    global _wall_clock_scopes
    _wall_clock_scopes += 1
    try:
        yield
    finally:
        _wall_clock_scopes -= 1
