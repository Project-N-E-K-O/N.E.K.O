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

"""Shell processes whose whole process tree can be stopped.

A command started here is put in a Job Object on Windows and in a new session
(its own process group) on POSIX, so stopping it also stops whatever it
started. The process is created suspended on Windows and resumed only after it
joined the job, which leaves no window in which a child could escape.

Pipes are read by threads rather than through the event loop: that works on
every loop implementation the host may run and keeps file writes for spilled
output off the loop.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from config import nekopower_settings
from config.native_runtime import env_for_user_programs
from utils import process_creation

logger = logging.getLogger(__name__)

# How long output is still collected after the shell itself exited: a detached
# grandchild may keep the pipe open indefinitely.
_DRAIN_GRACE_SECONDS = 1.0
# POSIX: time between asking the group to terminate and killing it.
KILL_GRACE_SECONDS = 3.0
MAX_SPILL_BYTES = 64 * 1024 * 1024
_READ_CHUNK = 65536

_CREATE_SUSPENDED = 0x00000004
_CREATE_NO_WINDOW = 0x08000000
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_SUSPEND_RESUME = 0x0800
_JOB_OBJECT_BASIC_LIMIT_INFORMATION = 2
_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
_DWORD_MAX = 0xFFFFFFFF
_JOB_BASIC_LIMIT_INFO_TYPE: type | None = None


def env_for_task_agent_subprocess(
    environ: Mapping[str, str] | None = None,
    *,
    extra_names: Collection[str] = (),
) -> dict[str, str]:
    """Return a clean environment for a task-agent subprocess.

    Strips injected OpenBLAS defaults and scrubs internal N.E.K.O. and host
    control secrets using the active rules in ``config.nekopower_settings``,
    while preserving protected user runtime/toolchain variables and ordinary
    user developer variables unless explicitly added to extra scrub rules.
    """
    configured_extra = nekopower_settings.TASK_AGENT_ENV_SCRUB_EXTRA_NAMES
    combined_extra = (*configured_extra, *extra_names) if extra_names else configured_extra
    return env_for_user_programs(
        environ,
        exact_names=nekopower_settings.TASK_AGENT_ENV_SCRUB_EXACT_NAMES,
        sensitive_prefixes=nekopower_settings.TASK_AGENT_ENV_SCRUB_PREFIXES,
        sensitive_tokens=nekopower_settings.TASK_AGENT_ENV_SCRUB_SENSITIVE_TOKENS,
        protected_names=nekopower_settings.TASK_AGENT_ENV_PROTECTED_NAMES,
        protected_prefixes=nekopower_settings.TASK_AGENT_ENV_PROTECTED_PREFIXES,
        extra_names=combined_extra,
    )


def _job_basic_limit_info_type(ctypes_mod: Any, wintypes_mod: Any) -> type:
    """Return the cached Win32 ``JOBOBJECT_BASIC_LIMIT_INFORMATION`` structure."""
    global _JOB_BASIC_LIMIT_INFO_TYPE
    if _JOB_BASIC_LIMIT_INFO_TYPE is None:
        class _JobObjectBasicLimitInformation(ctypes_mod.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes_mod.c_int64),
                ("PerJobUserTimeLimit", ctypes_mod.c_int64),
                ("LimitFlags", wintypes_mod.DWORD),
                ("MinimumWorkingSetSize", ctypes_mod.c_size_t),
                ("MaximumWorkingSetSize", ctypes_mod.c_size_t),
                ("ActiveProcessLimit", wintypes_mod.DWORD),
                ("Affinity", ctypes_mod.c_size_t),
                ("PriorityClass", wintypes_mod.DWORD),
                ("SchedulingClass", wintypes_mod.DWORD),
            ]

        _JOB_BASIC_LIMIT_INFO_TYPE = _JobObjectBasicLimitInformation
    return _JOB_BASIC_LIMIT_INFO_TYPE


def _incomplete_suffix(data: bytes) -> int:
    """Return how many trailing bytes belong to an unfinished UTF-8 character."""
    for back in range(1, min(4, len(data)) + 1):
        byte = data[-back]
        if byte & 0xC0 == 0x80:
            continue
        if byte & 0x80 == 0:
            return 0
        if byte & 0xE0 == 0xC0:
            needed = 2
        elif byte & 0xF0 == 0xE0:
            needed = 3
        elif byte & 0xF8 == 0xF0:
            needed = 4
        else:
            return 0
        return back if back < needed else 0
    return 0


class OutputBuffer:
    """Tail of one output stream, addressed by absolute byte offsets.

    At most ``max_bytes`` are kept in memory. From the moment older bytes
    would be dropped, the complete stream is also written to a spill file so
    nothing is lost. Safe to feed from a reader thread while the loop reads.
    """

    def __init__(
        self,
        max_bytes: int,
        reserve_spill: Callable[[], Path | None],
        max_spill_bytes: int = MAX_SPILL_BYTES,
        protected=None,
    ) -> None:
        self._max_bytes = max_bytes
        self._reserve_spill = reserve_spill
        self._protected = protected
        self._max_spill_bytes = max_spill_bytes
        self._lock = threading.Lock()
        self._tail = bytearray()
        self._start = 0
        self._closed = False
        self._spill_file = None
        self._spill_written = 0
        self.total = 0
        self.last_fed_at: float = 0.0
        self.spill_path: Path | None = None
        self.spill_truncated: bool = False

    @property
    def max_spill_bytes(self) -> int:
        return self._max_spill_bytes

    def feed(self, data: bytes) -> None:
        if not data:
            return
        with self._lock:
            if self._spill_file is None and self.spill_path is None:
                if len(self._tail) + len(data) > self._max_bytes:
                    self._open_spill()
            self._write_spill(data)
            self._tail += data
            self.total += len(data)
            self.last_fed_at = time.monotonic()
            overflow = len(self._tail) - self._max_bytes
            if overflow > 0:
                del self._tail[:overflow]
                self._start += overflow

    def tail_preview(self, max_bytes: int = 256) -> str:
        """Return the last ``max_bytes`` of buffered output decoded as UTF-8."""
        with self._lock:
            if not self._tail:
                return ""
            return bytes(self._tail[-max_bytes:]).decode("utf-8", errors="replace")

    def _open_spill(self) -> None:
        path = self._reserve_spill()
        if path is None:
            return
        try:
            self._spill_file = (self._protected or {}).get(path) or open(path, "wb")
        except OSError:
            self._spill_file = None
            return
        self.spill_path = path
        # Nothing has been dropped yet, so the tail is the whole stream so far.
        self._write_spill(bytes(self._tail))

    def _write_spill(self, data: bytes) -> None:
        if not data or self._spill_file is None or self.spill_truncated:
            return
        room = max(0, self._max_spill_bytes - self._spill_written)
        if room > 0:
            to_write = data[:room]
            try:
                self._spill_file.write(to_write)
                self._spill_written += len(to_write)
            except OSError:
                self.spill_truncated = True
                self._close_spill()
                return
        if len(data) > room:
            marker = f"\n[output truncated at {self._max_spill_bytes} bytes]\n".encode("utf-8")
            try:
                self._spill_file.write(marker)
            except OSError:
                pass
            self.spill_truncated = True
            self._close_spill()

    def _close_spill(self) -> None:
        if self._spill_file is not None:
            try:
                if self.spill_path not in (self._protected or {}):
                    self._spill_file.close()
            except OSError:
                self.spill_truncated = True
            self._spill_file = None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._close_spill()

    def flush(self) -> None:
        with self._lock:
            if self._spill_file is not None:
                try:
                    if self.spill_path not in (self._protected or {}):
                        self._spill_file.flush()
                except OSError:
                    self.spill_truncated = True

    def read_from(self, offset: int) -> tuple[str, int, bool]:
        """Return ``(text, next_offset, lossy)`` for everything from ``offset`` on.

        ``lossy`` is true when bytes at or after ``offset`` already left
        memory. While the stream is open, a trailing partial character is held
        back for the next read.
        """
        with self._lock:
            lossy = offset < self._start
            begin = max(offset, self._start)
            chunk = bytes(self._tail[begin - self._start:])
            closed = self._closed
        if lossy:
            # The cut may fall inside a character: drop its remaining bytes.
            skip = 0
            while skip < min(3, len(chunk)) and chunk[skip] & 0xC0 == 0x80:
                skip += 1
            chunk = chunk[skip:]
            begin += skip
        if not closed:
            held = _incomplete_suffix(chunk)
            if held:
                chunk = chunk[:-held]
        text = chunk.decode("utf-8", errors="replace").replace("\r\n", "\n")
        return text, begin + len(chunk), lossy


# ---------------------------------------------------------------------------
# Windows Job Object
# ---------------------------------------------------------------------------


class _WindowsJob:
    """A Job Object used to terminate a command's process tree and cap fork bombs.

    It is never marked kill-on-close: a program the command launched on purpose
    (an editor, a browser) must outlive the shell that started it. An optional
    generous ``JOB_OBJECT_LIMIT_ACTIVE_PROCESS`` cap is applied when configured
    and fails open if the OS or an outer Job Object rejects it.
    """

    def __init__(self, *, max_active_processes: int | None = None) -> None:
        import ctypes
        import ctypes.wintypes

        wintypes = ctypes.wintypes
        self._ctypes = ctypes
        self._wintypes = wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.TerminateJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
        ntdll.NtResumeProcess.restype = ctypes.c_long
        self._kernel32 = kernel32
        self._ntdll = ntdll
        self._handle = kernel32.CreateJobObjectW(None, None)
        self._lock = threading.Lock()
        self.assigned = False
        self.active_process_limit: int | None = None

        raw_limit = (
            nekopower_settings.TASK_AGENT_JOB_MAX_ACTIVE_PROCESSES
            if max_active_processes is None
            else max_active_processes
        )
        if isinstance(raw_limit, bool):
            logger.debug("ignoring boolean TASK_AGENT_JOB_MAX_ACTIVE_PROCESSES value: %r", raw_limit)
            limit = 0
        else:
            try:
                limit = int(raw_limit) if raw_limit is not None else 0
            except (TypeError, ValueError):
                logger.debug("ignoring invalid TASK_AGENT_JOB_MAX_ACTIVE_PROCESSES value: %r", raw_limit)
                limit = 0
        if limit > 0 and self._handle:
            self._apply_active_process_limit(limit)

    def _apply_active_process_limit(self, limit: int) -> bool:
        """Apply an active-process limit to the Job Object without kill-on-close.

        Fails open (logs at debug level and returns False) if the OS or a
        nested Job Object rejects ``SetInformationJobObject``.
        """
        if not self._handle or limit <= 0:
            return False
        capped = min(limit, _DWORD_MAX)
        try:
            info_cls = _job_basic_limit_info_type(self._ctypes, self._wintypes)
            info = info_cls()
            # CRITICAL INVARIANT: never set JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            # (0x2000). Programs intentionally launched by the command (editors,
            # browsers, daemons) must outlive the shell when its job handle closes.
            info.LimitFlags = _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            info.ActiveProcessLimit = capped
            ok = bool(
                self._kernel32.SetInformationJobObject(
                    self._handle,
                    _JOB_OBJECT_BASIC_LIMIT_INFORMATION,
                    self._ctypes.byref(info),
                    self._ctypes.sizeof(info),
                )
            )
        except Exception as exc:  # noqa: BLE001 - fail-open on Win32 or nested-job errors
            logger.debug("failed to apply Win32 job active-process cap (%d): %s", capped, exc)
            return False
        if not ok:
            logger.debug(
                "SetInformationJobObject rejected active-process cap (%d), winerror=%s",
                capped,
                self._ctypes.get_last_error(),
            )
            return False
        self.active_process_limit = capped
        return True

    def adopt_and_resume(self, pid: int) -> None:
        """Put the suspended process ``pid`` in the job, then let it run.

        Raises ``OSError`` when the process cannot be resumed; a failure to
        join the job is tolerated and leaves ``assigned`` false.
        """
        access = _PROCESS_TERMINATE | _PROCESS_SET_QUOTA | _PROCESS_SUSPEND_RESUME
        process = self._kernel32.OpenProcess(access, False, pid)
        if not process:
            raise OSError(self._ctypes.get_last_error(), "OpenProcess failed")
        try:
            if self._handle:
                self.assigned = bool(self._kernel32.AssignProcessToJobObject(self._handle, process))
            status = self._ntdll.NtResumeProcess(process)
            if status != 0:
                raise OSError(status, "NtResumeProcess failed")
        finally:
            self._kernel32.CloseHandle(process)

    def terminate(self) -> bool:
        with self._lock:
            if not self._handle or not self.assigned:
                return False
            return bool(self._kernel32.TerminateJobObject(self._handle, 1))

    def close(self) -> None:
        with self._lock:
            if self._handle:
                self._kernel32.CloseHandle(self._handle)
                self._handle = None


def _taskkill_tree(pid: int) -> bool:
    """Fallback tree termination for a process that is in no job of ours.

    Returns False when ``taskkill`` could not be run at all.
    """
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def _start_thread_or(thread: threading.Thread, otherwise: Callable[[], object]) -> None:
    """Start ``thread``; when no thread can be started, do its work with ``otherwise``.

    Starting a thread fails when the process is out of them. A kill must not
    be lost to that, so the caller names what to do on the spot instead.
    """
    try:
        thread.start()
    except RuntimeError:
        otherwise()


# ---------------------------------------------------------------------------
# ShellProcess
# ---------------------------------------------------------------------------


class ShellProcess:
    """One running command with collected output and tree termination."""

    def __init__(
        self,
        popen: subprocess.Popen[bytes],
        stdout: OutputBuffer,
        stderr: OutputBuffer,
        job: _WindowsJob | None,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        self._popen = popen
        self._job = job
        self._loop = loop
        self._kill_lock = threading.Lock()
        self._kill_requested = False
        self.pid = popen.pid
        self.stdout = stdout
        self.stderr = stderr
        self.returncode: int | None = None
        self.finished = asyncio.Event()
        # Set whenever new output arrived; consumers clear it before waiting.
        self.activity = asyncio.Event()
        self._readers = [
            threading.Thread(
                target=self._pump, args=(popen.stdout, stdout), name="nekopower-stdout", daemon=True
            ),
            threading.Thread(
                target=self._pump, args=(popen.stderr, stderr), name="nekopower-stderr", daemon=True
            ),
        ]
        for reader in self._readers:
            reader.start()
        threading.Thread(target=self._reap, name="nekopower-reap", daemon=True).start()

    # -- threads ------------------------------------------------------------

    def _notify(self, event: asyncio.Event) -> None:
        try:
            self._loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            # The loop is closed: nobody is left to notify.
            pass

    def _pump(self, pipe: object, buffer: OutputBuffer) -> None:
        try:
            fileno = pipe.fileno()  # type: ignore[attr-defined]
            while True:
                data = os.read(fileno, _READ_CHUNK)
                if not data:
                    break
                buffer.feed(data)
                self._notify(self.activity)
        except (OSError, ValueError):
            pass

    def _reap(self) -> None:
        code = self._popen.wait()
        deadline = time.monotonic() + _DRAIN_GRACE_SECONDS
        for reader in self._readers:
            reader.join(max(0.0, deadline - time.monotonic()))
        for buffer in (self.stdout, self.stderr):
            buffer.close()
        for pipe in (self._popen.stdout, self._popen.stderr):
            try:
                if pipe is not None and not any(reader.is_alive() for reader in self._readers):
                    pipe.close()
            except OSError:
                pass
        if self._job is not None:
            self._job.close()
        self.returncode = code
        self._notify(self.activity)
        self._notify(self.finished)

    # -- state --------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self.returncode is None

    @property
    def kill_requested(self) -> bool:
        return self._kill_requested

    @property
    def signal_name(self) -> str | None:
        """Name of the signal that ended the process (POSIX only)."""
        code = self.returncode
        if code is None or code >= 0 or sys.platform == "win32":
            return None
        try:
            return signal.Signals(-code).name
        except ValueError:
            return f"SIG{-code}"

    async def wait(self) -> None:
        await self.finished.wait()

    def kill(self) -> bool:
        """Stop the command and everything it started. Returns False if already done."""
        with self._kill_lock:
            if self.returncode is not None or self._kill_requested:
                return False
            self._kill_requested = True
        if sys.platform == "win32":
            if self._job is None or not self._job.terminate():
                # The same routine on a thread or, without a thread, right here
                # (that blocks for a moment, which beats leaving the tree
                # running). Either way a taskkill that could not run leaves
                # the process open to another attempt.
                worker = threading.Thread(
                    target=self._taskkill_here, name="nekopower-taskkill", daemon=True
                )
                _start_thread_or(worker, self._taskkill_here)
            return True
        self._signal_group(signal.SIGTERM)
        escalate = threading.Timer(KILL_GRACE_SECONDS, self._signal_group, args=(signal.SIGKILL,))
        escalate.daemon = True
        # Without a thread there is nothing to escalate later, and a group
        # that ignores SIGTERM must not be left running: kill it now.
        _start_thread_or(escalate, lambda: self._signal_group(signal.SIGKILL))
        return True

    def _taskkill_here(self) -> None:
        if not _taskkill_tree(self.pid):
            # Nothing was sent. Let a later call try again.
            with self._kill_lock:
                self._kill_requested = False

    def _signal_group(self, signum: int) -> None:
        if self.returncode is not None and signum != signal.SIGKILL:
            return
        try:
            os.killpg(self.pid, signum)  # type: ignore[attr-defined]
        except (ProcessLookupError, PermissionError, OSError):
            pass


def _spawn_blocking(
    argv: Sequence[str],
    cwd: str,
    env: Mapping[str, str],
    stdout: OutputBuffer,
    stderr: OutputBuffer,
    loop: asyncio.AbstractEventLoop,
) -> ShellProcess:
    job: _WindowsJob | None = None
    kwargs: dict[str, object] = {}
    if sys.platform == "win32":
        job = _WindowsJob()
        kwargs["creationflags"] = _CREATE_SUSPENDED | _CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    try:
        popen = process_creation.popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=dict(env),
            **kwargs,
        )
    except BaseException:
        if job is not None:
            job.close()
        raise
    if job is not None:
        try:
            job.adopt_and_resume(popen.pid)
        except OSError:
            popen.kill()
            popen.wait()
            job.close()
            raise
    return ShellProcess(popen, stdout, stderr, job, loop)


async def spawn(
    argv: Sequence[str],
    *,
    cwd: str,
    env: Mapping[str, str],
    stdout: OutputBuffer,
    stderr: OutputBuffer,
) -> ShellProcess:
    """Start ``argv`` with no stdin and both output streams collected.

    Cancelling this call does not stop the worker thread, which may still
    create the process. Such a process is killed as soon as it exists, because
    the caller that would have owned it is gone.
    """
    loop = asyncio.get_running_loop()
    starting = loop.run_in_executor(None, _spawn_blocking, argv, cwd, env, stdout, stderr, loop)
    try:
        return await asyncio.shield(starting)
    except asyncio.CancelledError:
        starting.add_done_callback(_kill_unowned)
        raise


def _kill_unowned(starting: asyncio.Future[ShellProcess]) -> None:
    """Kill a process whose creation finished after its caller was cancelled."""
    if starting.cancelled() or starting.exception() is not None:
        return
    starting.result().kill()
