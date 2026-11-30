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

"""Streaming event monitor tool (``monitor``) for task agent sessions.

Reuses ``procs.py`` (Windows Job Object / POSIX process-group kill-tree) to run
a line-oriented shell filter command and deliver matching stdout/stderr lines
to the session as nonce-framed ``notice:monitor`` events. Enforces four
engineering guardrails:

1. 200ms line batching window.
2. Per-line cap (500 chars) and per-batch cap (3000 chars).
3. Token-bucket rate limit (burst 10 batches, 1 refill per 2s).
4. Automatic kill after 30s of sustained congestion, plus a per-session active
   monitor cap (3).

Calls are classified under ``run_command`` in ``nekopower.runtime.permissions``
so ``monitor`` goes through the exact same permission approval and destructive-
command / plan-mode / read-only template checks as ``bash`` and ``pwsh``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from config.native_runtime import env_for_user_programs
from config.prompts import prompts_nekopower as texts
from nekopower.runtime.loop.tools import AgentTool
from nekopower.runtime.prompt import frame_untrusted_notification
from nekopower.runtime.tools import procs
from nekopower.runtime.tools.base import ToolCallInfo, ToolContext, ToolError, define_tool
from nekopower.runtime.tools.jobs import KILL_SETTLE_SECONDS, bounded_label
from nekopower.runtime.tools.shell import ENV_OVERRIDES, MAX_OUTPUT_BYTES, shell_argv, shell_kind

logger = logging.getLogger(__name__)

MonitorStatus = Literal["running", "stopping", "completed", "killed", "failed", "congested", "timed_out"]


@dataclass(slots=True)
class MonitorHandle:
    """One active or settled streaming monitor process."""

    id: str
    kind: str
    description: str
    command: str
    process: procs.ShellProcess
    started_at: float
    persistent: bool = False
    timeout_seconds: float | None = None
    status: MonitorStatus = "running"
    detail: str | None = None
    stop_reason: str | None = None
    notice_suppressed: bool = False
    stdout_offset: int = 0
    stderr_offset: int = 0
    origin: str = ""
    command_finished: asyncio.Event | None = None
    settled: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def active(self) -> bool:
        return self.status in ("running", "stopping")


def _clip_line(line: str, limit: int) -> str:
    if len(line) <= limit:
        return line
    return f"{line[: max(1, limit - 1)]}…"


def _format_batch(
    monitor: MonitorHandle,
    lines: list[str],
    *,
    dropped: int = 0,
    batch_max_chars: int,
) -> tuple[str, int]:
    header = f"monitor {monitor.id} ({bounded_label(monitor.description)}) output:"
    body_lines: list[str] = []
    used = len(header) + 1
    omitted_for_cap = 0
    for line in lines:
        add = len(line) + 1
        if body_lines and used + add > batch_max_chars:
            omitted_for_cap += 1
            continue
        if not body_lines and add > batch_max_chars:
            body_lines.append(_clip_line(line, max(32, batch_max_chars - used)))
            used = batch_max_chars
            continue
        body_lines.append(line)
        used += add
    total_dropped = dropped + omitted_for_cap
    if total_dropped > 0:
        body_lines.append(f"[{total_dropped} additional line(s) omitted under rate/size budget]")
    raw = "\n".join([header, *body_lines])
    return frame_untrusted_notification("monitor", texts.MONITOR_NOTIFICATION_PREAMBLE, raw), omitted_for_cap


@dataclass
class PendingMonitorNotice:
    """A managed monitor notification held until model-request boundary re-authorization."""

    handle: object
    monitor_id: str
    origin: str
    text: str
    admitted: bool = False


class MonitorRegistry:
    """Manages streaming monitors owned by one task agent session."""

    def __init__(
        self,
        deliver: Callable[[str, str], object],
        *,
        authorize: Callable[[str], Awaitable[bool]] | None = None,
    ) -> None:
        self._deliver = deliver
        self._authorize = authorize
        self._monitors: dict[str, MonitorHandle] = {}
        self._tasks: dict[asyncio.Task[None], MonitorHandle] = {}
        self.pending_notices: list[PendingMonitorNotice] = []
        self._counter = 0
        self._reserved = 0
        self._closing = False

    async def _deliver_framed(self, handle: MonitorHandle, framed: str) -> None:
        """Deliver a framed monitor notice, gating managed monitors at the request boundary."""
        if not await self._can_deliver(handle):
            return
        if handle.origin:
            notice_handle = self._deliver("pending_monitor", f"Monitor {handle.id} update.")
            self.pending_notices.append(
                PendingMonitorNotice(
                    handle=notice_handle,
                    monitor_id=handle.id,
                    origin=handle.origin,
                    text=framed,
                )
            )
            return
        self._deliver("monitor", framed)

    async def _can_deliver(self, handle: MonitorHandle) -> bool:
        """Validate managed-delivery policy before streaming a monitor batch into the session."""
        if self._closing or handle.notice_suppressed:
            return False
        if not handle.origin:
            return True
        if handle.command_finished is not None and not handle.command_finished.is_set():
            await handle.command_finished.wait()
            if self._closing or handle.notice_suppressed:
                return False
        if self._authorize is None:
            return False
        try:
            allowed = bool(await self._authorize(handle.origin))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - fail-closed on managed-delivery check error
            return False
        return allowed and not (self._closing or handle.notice_suppressed)

    def active_monitors(self) -> list[MonitorHandle]:
        return [item for item in self._monitors.values() if item.active]

    def all_monitors(self) -> list[MonitorHandle]:
        return list(self._monitors.values())

    def waking(self) -> list[MonitorHandle]:
        return [
            item
            for task, item in self._tasks.items()
            if not task.done() and item.id in self._monitors and not item.notice_suppressed
        ]

    def get(self, monitor_id: str) -> MonitorHandle | None:
        return self._monitors.get(monitor_id)

    def ensure_capacity(self) -> None:
        from config.nekopower_settings import MONITOR_MAX_PER_SESSION

        running = len(self.active_monitors()) + self._reserved
        if running >= MONITOR_MAX_PER_SESSION:
            raise ToolError(
                f"too many monitors are running ({running}/{MONITOR_MAX_PER_SESSION}); "
                "stop one with job_kill before starting another"
            )

    @contextmanager
    def reserve_slot(self) -> Iterator[None]:
        """Atomically check and reserve one monitor slot across async process spawn."""
        self.ensure_capacity()
        self._reserved += 1
        try:
            yield
        finally:
            self._reserved = max(0, self._reserved - 1)

    def start(
        self,
        *,
        kind: str,
        description: str,
        command: str,
        process: procs.ShellProcess,
        timeout_seconds: float | None,
        persistent: bool,
        origin: str = "",
        command_finished: asyncio.Event | None = None,
    ) -> MonitorHandle:
        self._counter += 1
        handle = MonitorHandle(
            id=f"mon-{self._counter}",
            kind=kind,
            description=description,
            command=command,
            process=process,
            started_at=time.time(),
            persistent=persistent,
            timeout_seconds=timeout_seconds,
            origin=origin,
            command_finished=command_finished,
        )
        self._monitors[handle.id] = handle
        task = asyncio.ensure_future(self._pump(handle))
        self._tasks[task] = handle
        task.add_done_callback(self._tasks.pop)
        return handle

    def kill(self, handle: MonitorHandle, reason: str | None = None, *, suppress_notice: bool = True) -> bool:
        if suppress_notice:
            handle.notice_suppressed = True
            self.pending_notices = [n for n in self.pending_notices if n.monitor_id != handle.id]
        if not handle.active:
            return False
        handle.status = "stopping"
        handle.stop_reason = reason
        handle.process.kill()
        return True

    def stop_all(self, reason: str) -> int:
        stopped = 0
        self.pending_notices.clear()
        for item in list(self._monitors.values()):
            item.notice_suppressed = True
            if item.active:
                self.kill(item, reason, suppress_notice=True)
                stopped += 1
        return stopped

    def close(self) -> None:
        self._closing = True
        self.stop_all("session closed")

    async def wait_closed(self, timeout_seconds: float = KILL_SETTLE_SECONDS) -> None:
        if self._tasks:
            await asyncio.wait(tuple(self._tasks), timeout=timeout_seconds)

    @staticmethod
    def _consume_stream_chunk(
        chunk: str,
        partial: str,
        overflowing: bool,
        *,
        line_max_chars: int,
        prefix: str = "",
    ) -> tuple[list[str], str, bool]:
        """Parse newline-delimited lines from ``chunk`` with O(line_max_chars) bounded partial buffering."""
        if not chunk:
            return [], partial, overflowing
        lines: list[str] = []
        cap = max(1, line_max_chars - len(prefix))
        idx = 0
        length = len(chunk)
        while idx < length:
            nl = chunk.find("\n", idx)
            cr = chunk.find("\r", idx)
            if nl == -1:
                sep = cr
            elif cr == -1:
                sep = nl
            else:
                sep = min(nl, cr)
            if sep == -1:
                # No line terminator in the remainder of this chunk: cap partial memory.
                if not overflowing:
                    piece = chunk[idx:]
                    room = cap - len(partial)
                    if len(piece) > room:
                        partial = _clip_line(partial + piece[: max(0, room + 1)], cap)
                        overflowing = True
                    else:
                        partial += piece
                break
            # Line terminator arrived.
            if not overflowing:
                piece = chunk[idx:sep]
                if len(partial) + len(piece) > cap:
                    line_text = _clip_line(partial + piece[: max(0, cap - len(partial) + 1)], cap)
                else:
                    line_text = partial + piece
            else:
                line_text = partial
            cleaned = line_text.rstrip("\r\n")
            if cleaned:
                lines.append(_clip_line(f"{prefix}{cleaned}", line_max_chars))
            partial = ""
            overflowing = False
            idx = sep + 1
            if chunk[sep] == "\r" and idx < length and chunk[idx] == "\n":
                idx += 1
        return lines, partial, overflowing

    def _read_new_lines(
        self,
        handle: MonitorHandle,
        partial_out: str,
        partial_err: str,
        out_overflow: bool,
        err_overflow: bool,
        line_max_chars: int,
    ) -> tuple[list[str], str, str, bool, bool]:
        out, handle.stdout_offset, _out_lossy = handle.process.stdout.read_from(handle.stdout_offset)
        err, handle.stderr_offset, _err_lossy = handle.process.stderr.read_from(handle.stderr_offset)
        out_lines, partial_out, out_overflow = self._consume_stream_chunk(
            out, partial_out, out_overflow, line_max_chars=line_max_chars
        )
        err_lines, partial_err, err_overflow = self._consume_stream_chunk(
            err, partial_err, err_overflow, line_max_chars=line_max_chars, prefix="[stderr] "
        )
        return [*out_lines, *err_lines], partial_out, partial_err, out_overflow, err_overflow

    async def _pump(self, handle: MonitorHandle) -> None:
        from config.nekopower_settings import (
            MONITOR_BATCH_MAX_CHARS,
            MONITOR_BATCH_WINDOW_SECONDS,
            MONITOR_CONGESTION_STOP_SECONDS,
            MONITOR_LINE_MAX_CHARS,
            MONITOR_TOKEN_BUCKET_BURST,
            MONITOR_TOKEN_BUCKET_REFILL_SECONDS,
        )

        tokens = float(MONITOR_TOKEN_BUCKET_BURST)
        last_refill = time.monotonic()
        congested_since: float | None = None
        # Explicit timeout always applies; persistent monitors without timeout_ms pass timeout_seconds=None.
        deadline = (
            time.monotonic() + handle.timeout_seconds
            if handle.timeout_seconds is not None
            else None
        )
        pending_lines: list[str] = []
        dropped_count = 0
        partial_out = ""
        partial_err = ""
        out_overflow = False
        err_overflow = False
        congested_stop = False
        timed_out = False

        try:
            while True:
                now = time.monotonic()
                elapsed = now - last_refill
                if elapsed > 0:
                    tokens = min(
                        float(MONITOR_TOKEN_BUCKET_BURST),
                        tokens + elapsed / max(0.05, float(MONITOR_TOKEN_BUCKET_REFILL_SECONDS)),
                    )
                    last_refill = now

                new_lines, partial_out, partial_err, out_overflow, err_overflow = self._read_new_lines(
                    handle, partial_out, partial_err, out_overflow, err_overflow, MONITOR_LINE_MAX_CHARS
                )
                cycle_overloaded = False
                if new_lines:
                    # Cap queued memory even under flood.
                    room = max(0, 200 - len(pending_lines))
                    if room > 0:
                        pending_lines.extend(new_lines[:room])
                    if len(new_lines) > room:
                        dropped_count += len(new_lines) - room
                        cycle_overloaded = True
                    elif len(pending_lines) >= 200:
                        cycle_overloaded = True

                if pending_lines:
                    if tokens >= 1.0:
                        batch_lines = list(pending_lines)
                        batch_dropped = dropped_count
                        text, omitted_for_cap = _format_batch(
                            handle,
                            batch_lines,
                            dropped=batch_dropped,
                            batch_max_chars=MONITOR_BATCH_MAX_CHARS,
                        )
                        # Only actual loss/truncation (dropped lines or batch-cap omissions)
                        # counts as congestion; normal token-bucket batching without loss does not.
                        if batch_dropped > 0 or omitted_for_cap > 0:
                            cycle_overloaded = True
                        if deadline is not None:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                if handle.process.running:
                                    timed_out = True
                                    handle.stop_reason = "timeout"
                                    handle.process.kill()
                                break
                            try:
                                await asyncio.wait_for(self._deliver_framed(handle, text), timeout=remaining)
                            except asyncio.TimeoutError:
                                # Keep pending_lines/dropped_count intact for the post-exit drain,
                                # and only mark timed_out if the process is still running.
                                if handle.process.running:
                                    timed_out = True
                                    handle.stop_reason = "timeout"
                                    handle.process.kill()
                                break
                        else:
                            await self._deliver_framed(handle, text)
                        tokens -= 1.0
                        pending_lines.clear()
                        dropped_count = 0
                    elif dropped_count > 0 or len(pending_lines) >= 200:
                        cycle_overloaded = True

                if cycle_overloaded:
                    if congested_since is None:
                        congested_since = now
                    elif now - congested_since >= MONITOR_CONGESTION_STOP_SECONDS:
                        congested_stop = True
                        handle.stop_reason = "sustained congestion"
                        handle.process.kill()
                        break
                elif dropped_count == 0 and len(pending_lines) < 200:
                    congested_since = None

                if not handle.process.running:
                    break
                if deadline is not None and now >= deadline:
                    timed_out = True
                    handle.stop_reason = "timeout"
                    handle.process.kill()
                    break

                await asyncio.sleep(min(float(MONITOR_BATCH_WINDOW_SECONDS), 0.2))

            await handle.process.wait()
            # Drain any final lines emitted right before exit, plus already-buffered pending_lines.
            tail_lines, partial_out, partial_err, out_overflow, err_overflow = self._read_new_lines(
                handle, partial_out, partial_err, out_overflow, err_overflow, MONITOR_LINE_MAX_CHARS
            )
            if partial_out.strip():
                tail_lines.append(_clip_line(partial_out.strip(), MONITOR_LINE_MAX_CHARS))
            if partial_err.strip():
                tail_lines.append(_clip_line(f"[stderr] {partial_err.strip()}", MONITOR_LINE_MAX_CHARS))
            if tail_lines:
                room = max(0, 200 - len(pending_lines))
                if room > 0:
                    pending_lines.extend(tail_lines[:room])
                if len(tail_lines) > room:
                    dropped_count += len(tail_lines) - room
            if pending_lines and not congested_stop:
                text, _omitted = _format_batch(
                    handle,
                    pending_lines,
                    dropped=dropped_count,
                    batch_max_chars=MONITOR_BATCH_MAX_CHARS,
                )
                await self._deliver_framed(handle, text)
                pending_lines.clear()
        finally:
            proc = handle.process
            if congested_stop:
                handle.status = "congested"
                handle.detail = "stopped after 30s sustained congestion"
            elif timed_out:
                handle.status = "timed_out"
                handle.detail = f"timed out after {int((handle.timeout_seconds or 0) * 1000)}ms"
            elif proc.kill_requested or proc.signal_name is not None:
                handle.status = "killed"
                handle.detail = (
                    f"signal: {proc.signal_name}"
                    if proc.signal_name
                    else (handle.stop_reason or "killed")
                )
            elif proc.returncode == 0:
                handle.status = "completed"
                handle.detail = "exit code: 0"
            else:
                handle.status = "failed"
                handle.detail = f"exit code: {proc.returncode}"
            handle.settled.set()
            if not self._closing and not handle.notice_suppressed:
                if congested_stop:
                    msg = texts.MONITOR_CONGESTION_STOP_NOTICE.replace("<<ID>>", handle.id)
                else:
                    msg = (
                        f"monitor {handle.id} ({bounded_label(handle.description)}) exited "
                        f"[status: {handle.status}, {handle.detail}]."
                    )
                framed = frame_untrusted_notification("monitor", texts.MONITOR_NOTIFICATION_PREAMBLE, msg)
                await self._deliver_framed(handle, framed)


def build_monitor_tools(ctx: ToolContext, schemas: dict[str, dict[str, Any]]) -> list[AgentTool]:
    """Build the streaming ``monitor`` tool when a ``MonitorRegistry`` is attached."""
    monitors = ctx.monitors
    if monitors is None:
        return []
    kind = shell_kind(ctx.platform)

    def resolve_workdir(raw: Any) -> Path:
        if raw is None or not str(raw).strip():
            return ctx.workdir
        path = ctx.resolve(str(raw))
        if not path.is_dir():
            raise ToolError(f'invalid workdir: "{path}" is not a directory')
        return path

    async def monitor(args: dict[str, Any], call: ToolCallInfo) -> str:
        from config.nekopower_settings import MONITOR_DEFAULT_TIMEOUT_MS, MONITOR_MAX_TIMEOUT_MS
        from nekopower.runtime.tools.base import ToolAborted

        command = str(args.get("command") or "").strip()
        description = str(args.get("description") or "").strip()
        if not command:
            raise ToolError("command must be a non-empty string")
        if not description:
            raise ToolError("description must be a non-empty string")
        persistent = bool(args.get("persistent", False))
        raw_timeout = args.get("timeout_ms", MONITOR_DEFAULT_TIMEOUT_MS)
        if persistent and "timeout_ms" not in args:
            timeout_seconds: float | None = None
        else:
            timeout_ms = int(raw_timeout)
            if timeout_ms < 1_000 or timeout_ms > MONITOR_MAX_TIMEOUT_MS:
                raise ToolError(f"timeout_ms must be between 1000 and {MONITOR_MAX_TIMEOUT_MS}")
            timeout_seconds = timeout_ms / 1000.0
        cwd = resolve_workdir(args.get("workdir"))
        from nekopower.runtime.execution import COMMAND_OUTPUT
        from nekopower.runtime.tools.protected_outputs import OUTPUT_SCOPE

        scope = OUTPUT_SCOPE.get()
        argv = shell_argv(kind, command)
        env = {**env_for_user_programs(os.environ), **ENV_OVERRIDES}

        def reserve(stream: str) -> Any:
            return lambda: ctx.spill.reserve(f"monitor-{stream}", ".log", scope=scope)

        stdout = procs.OutputBuffer(MAX_OUTPUT_BYTES, reserve("stdout"), protected=ctx.spill.protected)
        stderr = procs.OutputBuffer(MAX_OUTPUT_BYTES, reserve("stderr"), protected=ctx.spill.protected)
        with monitors.reserve_slot():
            try:
                process = await procs.spawn(
                    argv,
                    cwd=str(cwd),
                    env=env,
                    stdout=stdout,
                    stderr=stderr,
                )
            except OSError as exc:
                raise ToolError(f"could not start monitor: {exc}") from exc
            if call.cancelled():
                process.kill()
                raise ToolAborted
            output = COMMAND_OUTPUT.get()
            if output is not None:
                output.retained = True
            handle = monitors.start(
                kind=kind,
                description=description,
                command=command,
                process=process,
                timeout_seconds=timeout_seconds,
                persistent=persistent,
                origin=output.receipt if output is not None else "",
                command_finished=output.finished if output is not None else None,
            )
        mode = "persistent" if persistent else f"timeout {int((timeout_seconds or 0) * 1000)}ms"
        return (
            f"started monitor {handle.id} ({bounded_label(description)}; {mode}). "
            "Matching stdout/stderr lines will be delivered automatically as monitor notices; "
            f"stop it with job_kill(job_id={handle.id!r}) when no longer needed."
        )

    return [define_tool(schemas["monitor"], monitor)]
