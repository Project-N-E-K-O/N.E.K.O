"""Tell whether one specific worker process has exited, without asking about its PID.

``psutil.pid_exists(pid)`` is not a reliable "this worker was retired" check on
Windows. Once the exit code is set it answers from the system-wide process
list, and on the Windows Server CI runners a terminated worker stays in that
list for a few milliseconds after its parent closed its last handle, because
another component still holds the process object. Once the worker is gone
the number can also be given to an unrelated process. A handle opened while
the worker is known to be running names that exact process object, and it is
signalled only once that process has terminated.
"""

from __future__ import annotations

from contextlib import contextmanager
from collections.abc import Iterator
import os
import sys


_PROCESS_TERMINATE = 0x0001


class PinnedProcess:
    """One child process of this test process, pinned while it is alive.

    Open it only while the process is known to be running (or while the
    parent still holds its own handle), so the PID cannot yet name anything
    else. As a second guard the pinned process must be a direct child of this
    process; anything else is let go without being touched. ``close()`` kills
    a process that is still running, so a regression that leaves the worker
    alive fails the test without leaking it.
    """

    def __init__(self, pid: int):
        import psutil

        self.pid = pid
        self._handle = None
        self._process = None
        if sys.platform == "win32":
            import _winapi

            self._handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE | _PROCESS_TERMINATE, False, pid)
        try:
            # With the handle held the PID cannot be reused, so this asks about the pinned process.
            process = psutil.Process(pid)
            parent = process.ppid()
        except psutil.Error:
            parent = None
        if parent != os.getpid():
            self._release()
            raise ValueError(f"pid {pid} is not a child of this test process (parent {parent})")
        if self._handle is None:
            self._process = process

    def exited(self) -> bool:
        if self._handle is None and self._process is None:
            raise ValueError("the pinned process was already released")
        if self._handle is not None:
            import _winapi

            return _winapi.WaitForSingleObject(self._handle, 0) == _winapi.WAIT_OBJECT_0
        # is_running() compares the creation time, so a reused PID reads as gone.
        # A zombie that nobody reaped still counts as running, as with pid_exists().
        return not self._process.is_running()

    def close(self) -> None:
        if self._handle is not None:
            import _winapi

            try:
                if _winapi.WaitForSingleObject(self._handle, 0) != _winapi.WAIT_OBJECT_0:
                    _winapi.TerminateProcess(self._handle, 1)
            except OSError:
                pass  # it finished on its own meanwhile
        elif self._process is not None:
            import psutil

            try:
                if self._process.is_running():
                    self._process.kill()
            except psutil.NoSuchProcess:
                pass
        self._release()

    def _release(self) -> None:
        handle, self._handle, self._process = self._handle, None, None
        if handle is not None:
            import _winapi

            _winapi.CloseHandle(handle)


@contextmanager
def pinned_process(pid: int) -> Iterator[PinnedProcess]:
    process = PinnedProcess(pid)
    try:
        yield process
    finally:
        process.close()
