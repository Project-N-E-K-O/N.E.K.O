"""Event-driven waits for the plugin host: process exit, two-event races, thread-set events.

These helpers replace timer polling in the plugin host (``process.is_alive()`` every
50ms, a ``threading.Event`` flag re-read every 20ms). Everything is standard library;
importing this module starts no thread.
"""
from __future__ import annotations

import asyncio
import multiprocessing
import multiprocessing.connection as mp_connection
import os
import threading
from typing import Any, Callable

# Windows ``WaitForMultipleObjects`` accepts at most 64 handles and one slot is the
# wake-up pipe. Registrations past this cap fall back to a timed wait.
_MAX_WATCHED_SENTINELS = 60

# After a sentinel fires, ``is_alive()`` can lag by a moment on POSIX (the pipe end
# closes before the zombie is reapable); confirm for at most this long.
_EXIT_CONFIRM_SECONDS = 1.0
_EXIT_CONFIRM_STEP_SECONDS = 0.005

# On POSIX platforms without ``os.pidfd_open``, a forked descendant can inherit the
# write end of ``Process.sentinel`` and keep it open after the direct child exits.
# A low-frequency liveness re-check bounds that case without polling on Windows or Linux.
_POSIX_SENTINEL_LIVENESS_RECHECK_SECONDS = 2.0


def _notify(loop: asyncio.AbstractEventLoop, event: asyncio.Event) -> None:
    try:
        loop.call_soon_threadsafe(event.set)
    except RuntimeError:
        # The loop is closed; nobody is left to wake.
        pass


class _ProcessExitWatcher:
    """One daemon thread that waits on every watched process sentinel at once.

    The thread blocks in ``multiprocessing.connection.wait`` (no timer), so an idle
    watcher costs nothing. It never uses the asyncio default executor, which
    ``shutdown_default_executor()`` joins on loop shutdown.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # sentinel -> (process, [(loop, event), ...]); holding the process keeps its
        # sentinel handle open until the last waiter unregisters.
        self._entries: dict[int, tuple[Any, list[tuple[asyncio.AbstractEventLoop, asyncio.Event]]]] = {}
        # Handles opened by this module (Linux pidfds) that the watcher thread closes
        # after ``mp_connection.wait`` returns, avoiding concurrent EBADF.
        self._owned_fds: set[int] = set()
        self._retired_fds: list[int] = []
        self._wake_r, self._wake_w = multiprocessing.Pipe(duplex=False)
        self._wake_pending = False
        self._thread: threading.Thread | None = None
        self.owner_pid = os.getpid()

    def _retire_owned_locked(self, handle: int) -> None:
        if handle in self._owned_fds:
            self._owned_fds.discard(handle)
            self._retired_fds.append(handle)

    def _close_retired_fds(self) -> None:
        with self._lock:
            fds = self._retired_fds
            self._retired_fds = []
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                # Already closed or invalid during shutdown.
                pass

    def register(
        self,
        sentinel: int,
        proc: Any,
        loop: asyncio.AbstractEventLoop,
        event: asyncio.Event,
        *,
        owned_fd: bool = False,
    ) -> Callable[[], None] | None:
        """Watch ``sentinel``; ``event`` is set on ``loop`` once it fires. ``None`` when full or unstartable."""
        with self._lock:
            entry = self._entries.get(sentinel)
            created_entry = entry is None
            if entry is None:
                if len(self._entries) >= _MAX_WATCHED_SENTINELS:
                    if owned_fd:
                        try:
                            os.close(sentinel)
                        except OSError:
                            # Best-effort cleanup of an unwatched pidfd.
                            pass
                    return None
                entry = (proc, [])
                self._entries[sentinel] = entry
                if owned_fd:
                    self._owned_fds.add(sentinel)
            entry[1].append((loop, event))
            if self._thread is None:
                thread = threading.Thread(
                    target=self._run, name="neko-plugin-process-watcher", daemon=True
                )
                try:
                    thread.start()
                except (RuntimeError, OSError):
                    # Leave ``self._thread`` unset and roll back this entry so callers
                    # fall back to timed checks and later registrations can retry.
                    entry[1].remove((loop, event))
                    if created_entry and not entry[1]:
                        self._entries.pop(sentinel, None)
                        self._owned_fds.discard(sentinel)
                        if owned_fd:
                            try:
                                os.close(sentinel)
                            except OSError:
                                # Best-effort cleanup when the watcher thread cannot start.
                                pass
                    return None
                self._thread = thread
        self._wake()

        def _unregister() -> None:
            with self._lock:
                current = self._entries.get(sentinel)
                if current is None:
                    return
                try:
                    current[1].remove((loop, event))
                except ValueError:
                    return
                if not current[1]:
                    self._entries.pop(sentinel, None)
                    self._retire_owned_locked(sentinel)
            self._wake()

        return _unregister

    def _wake(self) -> None:
        # Invariant: ``_wake_pending`` is true exactly while the pipe holds an unread byte.
        # Both sides run under the lock, so a registration can never be swallowed by a
        # drain that raced with it.
        with self._lock:
            if self._wake_pending:
                return
            try:
                self._wake_w.send_bytes(b"\x01")
            except (OSError, ValueError):
                # The pipe is closed (interpreter teardown); nothing is left to wake.
                return
            self._wake_pending = True

    def _drain_wake(self) -> None:
        with self._lock:
            try:
                while self._wake_r.poll():
                    self._wake_r.recv_bytes()
            except (OSError, EOFError, ValueError):
                # The pipe is closed; there is nothing left to drain.
                pass
            self._wake_pending = False

    def _fire(self, sentinel: int) -> None:
        with self._lock:
            entry = self._entries.pop(sentinel, None)
            if entry is not None:
                self._retire_owned_locked(sentinel)
        if entry is None:
            return
        for loop, event in entry[1]:
            _notify(loop, event)

    def _prune_invalid(self) -> None:
        """A handle was closed under us; probe each one and release its waiters."""
        with self._lock:
            handles = list(self._entries)
        for handle in handles:
            try:
                ready = mp_connection.wait([handle], 0)
            except (OSError, ValueError):
                # The handle was closed under us: its process is gone either way.
                self._fire(handle)
                continue
            if ready:
                self._fire(handle)

    def _run(self) -> None:
        while True:
            self._close_retired_fds()
            with self._lock:
                handles = list(self._entries)
            try:
                ready = mp_connection.wait([self._wake_r, *handles])
            except (OSError, ValueError):
                self._prune_invalid()
                continue
            for handle in ready:
                if handle is self._wake_r:
                    self._drain_wake()
                else:
                    self._fire(handle)


_watcher: _ProcessExitWatcher | None = None
_watcher_lock = threading.Lock()


def _get_watcher() -> _ProcessExitWatcher:
    global _watcher
    with _watcher_lock:
        # A forked child inherits the object but not its thread; rebuild per process.
        if _watcher is None or _watcher.owner_pid != os.getpid():
            _watcher = _ProcessExitWatcher()
        return _watcher


async def wait_two_events(
    first: asyncio.Event,
    second: asyncio.Event | None = None,
    *,
    timeout: float | None = None,
) -> bool:
    """Wait until ``first`` or ``second`` is set; ``False`` when ``timeout`` elapsed first."""
    if first.is_set() or (second is not None and second.is_set()):
        return True
    if second is None:
        if timeout is None:
            await first.wait()
            return True
        try:
            await asyncio.wait_for(first.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            # No wake-up inside the budget: the caller reads that as ``False``.
            return False
        return True
    tasks = [asyncio.ensure_future(first.wait()), asyncio.ensure_future(second.wait())]
    try:
        done, _pending = await asyncio.wait(
            tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
        return bool(done)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _is_dead(proc: Any) -> bool:
    try:
        return not bool(proc.is_alive())
    except Exception:
        # A closed process object cannot be queried; it is gone either way.
        return True


def _real_sentinel(proc: Any) -> int | None:
    try:
        if getattr(proc, "pid", None) is None:
            return None
        sentinel = getattr(proc, "sentinel", None)
    except (ValueError, AttributeError):
        return None
    return sentinel if type(sentinel) is int else None


def _open_watch_handle(proc: Any) -> tuple[int | None, bool, bool]:
    """Return ``(handle, owned_fd, exact_direct_child)`` for ``proc``.

    On Windows ``Process.sentinel`` is a process handle tied to that exact child.
    On Linux 5.3+ ``os.pidfd_open(pid)`` provides the same direct-child guarantee
    even if the plugin forks a longer-lived descendant. Other POSIX systems fall
    back to ``Process.sentinel`` paired with a low-frequency liveness re-check.
    """
    sentinel = _real_sentinel(proc)
    if sentinel is None:
        return None, False, False
    if os.name == "nt":
        return sentinel, False, True
    pid = getattr(proc, "pid", None)
    pidfd_open = getattr(os, "pidfd_open", None)
    if callable(pidfd_open) and type(pid) is int:
        try:
            return pidfd_open(pid, 0), True, True
        except ProcessLookupError:
            # Direct child already exited; caller re-checks ``_is_dead(proc)``.
            return None, False, False
        except OSError:
            # Kernel lacks pidfd support or fd limit hit; fall back to Process.sentinel.
            pass
    return sentinel, False, False


async def _confirm_dead(proc: Any, stop_event: asyncio.Event | None) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _EXIT_CONFIRM_SECONDS
    while not _is_dead(proc):
        if (stop_event is not None and stop_event.is_set()) or loop.time() >= deadline:
            return False
        await asyncio.sleep(_EXIT_CONFIRM_STEP_SECONDS)
    return True


async def wait_for_process_exit(
    proc: Any,
    *,
    stop_event: asyncio.Event | None = None,
    timeout: float | None = None,
    fallback_poll_interval: float = 0.05,
) -> bool:
    """Wait for ``proc`` to exit. ``True``: exited; ``False``: ``stop_event`` or ``timeout`` first.

    A real ``multiprocessing`` process is awaited through its sentinel, so waiting
    costs no wake-ups. Objects without a usable sentinel (test doubles) or a full
    watcher fall back to checking every ``fallback_poll_interval`` seconds.
    """
    loop = asyncio.get_running_loop()
    deadline = None if timeout is None else loop.time() + max(0.0, timeout)
    if stop_event is not None and stop_event.is_set():
        return False
    if _is_dead(proc):
        return True

    handle, owned_fd, exact_direct_child = _open_watch_handle(proc)
    if _is_dead(proc):
        if owned_fd and handle is not None:
            try:
                os.close(handle)
            except OSError:
                # Best-effort cleanup if the child exited right as pidfd opened.
                pass
        return True
    if handle is not None:
        exited = asyncio.Event()
        try:
            unregister = _get_watcher().register(handle, proc, loop, exited, owned_fd=owned_fd)
        except (OSError, RuntimeError):
            # Pipe or thread creation failed (e.g. EMFILE); fall back to timed checks
            # without killing the caller task. Subsequent calls retry watcher init.
            if owned_fd:
                try:
                    os.close(handle)
                except OSError:
                    # Best-effort cleanup of an unregistered pidfd.
                    pass
            unregister = None
        if unregister is not None:
            try:
                # The process may have exited between the first check and registering.
                if _is_dead(proc):
                    return True
                while True:
                    remaining = None if deadline is None else max(0.0, deadline - loop.time())
                    if remaining is not None and remaining <= 0:
                        return _is_dead(proc)
                    wait_budget = remaining
                    if not exact_direct_child:
                        recheck = _POSIX_SENTINEL_LIVENESS_RECHECK_SECONDS
                        wait_budget = recheck if wait_budget is None else min(wait_budget, recheck)
                    await wait_two_events(exited, stop_event, timeout=wait_budget)
                    if exited.is_set():
                        return await _confirm_dead(proc, stop_event)
                    if stop_event is not None and stop_event.is_set():
                        return False
                    if _is_dead(proc):
                        return True
                    if exact_direct_child:
                        return False
            finally:
                unregister()

    while True:
        if stop_event is not None and stop_event.is_set():
            return False
        if _is_dead(proc):
            return True
        step = fallback_poll_interval
        if deadline is not None:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            step = min(step, remaining)
        if stop_event is None:
            await asyncio.sleep(step)
        else:
            await wait_two_events(stop_event, None, timeout=step)


class AsyncBridgeEvent(threading.Event):
    """A ``threading.Event`` that coroutines can also await without polling.

    ``set()`` may be called from any thread; every waiting coroutine is woken on its
    own loop. Plain ``is_set()`` / ``wait()`` / ``clear()`` behave as before.
    """

    def __init__(self) -> None:
        super().__init__()
        self._bridge_lock = threading.Lock()
        self._bridge_waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()

    def set(self) -> None:
        super().set()
        with self._bridge_lock:
            waiters = list(self._bridge_waiters)
        for loop, event in waiters:
            _notify(loop, event)

    async def wait_async(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for the flag; returns whether it was set."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        while not self.is_set():
            remaining = deadline - loop.time()
            if remaining <= 0:
                return self.is_set()
            wake = asyncio.Event()
            waiter = (loop, wake)
            with self._bridge_lock:
                self._bridge_waiters.add(waiter)
            try:
                # Re-check after registering so a set() in between is not missed.
                if self.is_set():
                    return True
                try:
                    await asyncio.wait_for(wake.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    # Out of time for this round; the loop re-checks the flag and budget.
                    pass
            finally:
                with self._bridge_lock:
                    self._bridge_waiters.discard(waiter)
            if wake.is_set():
                # set() fired for us, even if the flag was cleared again since.
                return True
        return True
