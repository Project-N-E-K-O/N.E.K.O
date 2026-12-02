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
import sys


_PROCESS_TERMINATE = 0x0001


class PinnedProcess:
    """One child process, pinned by an OS handle taken while it is alive.

    Open it only while the process is known to be running (or while the
    parent still holds its own handle), so the PID cannot yet name anything
    else. ``close()`` kills a process that is still running, so a regression
    that leaves the worker alive fails the test without leaking it.
    """

    def __init__(self, pid: int):
        self.pid = pid
        if sys.platform == "win32":
            import _winapi

            self._handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE | _PROCESS_TERMINATE, False, pid)
            self._process = None
        else:
            import psutil

            self._handle = None
            self._process = psutil.Process(pid)

    def exited(self) -> bool:
        if self._handle is None and self._process is None:
            raise ValueError("the pinned process was already released")
        if self._handle is not None:
            import _winapi

            return _winapi.WaitForSingleObject(self._handle, 0) == _winapi.WAIT_OBJECT_0
        import psutil

        try:
            # is_running() compares the creation time, so a reused PID reads as gone.
            return not self._process.is_running() or self._process.status() == psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return True

    def close(self) -> None:
        if self._handle is not None:
            import _winapi

            handle, self._handle = self._handle, None
            try:
                if _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_OBJECT_0:
                    _winapi.TerminateProcess(handle, 1)
            except OSError:
                pass  # it finished on its own meanwhile
            finally:
                _winapi.CloseHandle(handle)
        elif self._process is not None:
            import psutil

            process, self._process = self._process, None
            try:
                if process.is_running():
                    process.kill()
            except psutil.NoSuchProcess:
                pass


@contextmanager
def pinned_process(pid: int) -> Iterator[PinnedProcess]:
    process = PinnedProcess(pid)
    try:
        yield process
    finally:
        process.close()
