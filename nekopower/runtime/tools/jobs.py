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

"""Background jobs and the ``job_list`` / ``job_output`` / ``job_kill`` tools.

Every shell command is a job from the moment it starts. A foreground command
that finishes in time takes its job with it and the model never sees an id; one
that outlives its timeout simply stays, now visible. Result texts and the
completion notice follow dsh ``packages/jobs/tool-jobs``.
"""

from __future__ import annotations

import asyncio
import inspect
import re
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal

from nekopower.runtime.loop.tools import AgentTool
from nekopower.runtime.tools.base import (
    ToolCallInfo,
    ToolContext,
    ToolError,
    define_tool,
    run_cancellable,
)
from nekopower.runtime.tools.procs import ShellProcess

@dataclass
class JobHandoff:
    visible_origins: frozenset[str]
    acknowledge: Callable[[], None] | None = None
    release: Callable[[], None] | None = None

    async def reserve_output(self, job: Job, call: ToolCallInfo) -> None:
        async def reserve():
            await job.output_lock.acquire()
            self.release = job.output_lock.release

        if job.output_lock.locked():
            await run_cancellable(reserve(), call)
        else:
            await reserve()


JOB_HANDOFF: ContextVar[JobHandoff | None] = ContextVar("job_handoff", default=None)

JobStatus = Literal["running", "stopping", "completed", "killed", "failed"]

MAX_RUNNING_JOBS = 16
WAIT_DEFAULT_MS = 30_000
WAIT_MAX_MS = 600_000
# Largest completion notice that carries the job's unread output inline.
NOTICE_INLINE_BYTES = 2048
_LABEL_MAX_CHARS = 120
_POLL_SECONDS = 0.1
# How long a kill is given to take effect before its caller stops waiting.
KILL_SETTLE_SECONDS = 10.0


@dataclass(slots=True)
class Job:
    id: str
    kind: str
    label: str
    process: ShellProcess
    started_at: float
    status: JobStatus = "running"
    detail: str | None = None
    finished_at: float | None = None
    # Read cursors of the model, per stream.
    stdout_offset: int = 0
    stderr_offset: int = 0
    # Live waits attached to the job: a waiting call reports the settlement itself.
    waiters: int = 0
    # Still owned by the tool call that started it; not listed, no notice.
    foreground: bool = False
    # Whoever stopped the job already knows: no completion notice follows.
    notice_suppressed: bool = False
    workdir: str = ""
    started_mono: float = field(default_factory=time.monotonic)
    consecutive_empty_polls: int = 0
    stop_reason: str | None = None
    origin: str | None = None
    command_finished: asyncio.Event | None = None
    output_write: Callable[[], Awaitable[None]] | None = None
    settled: asyncio.Event = field(default_factory=asyncio.Event)
    output_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def active(self) -> bool:
        return self.status in ("running", "stopping")


def bounded_label(label: str) -> str:
    """First line of a job label, shortened for one-line displays."""
    text = label.lstrip()
    newline = text.find("\n")
    if newline != -1:
        text = f"{text[:newline]}…"
    if len(text) > _LABEL_MAX_CHARS:
        text = f"{text[: _LABEL_MAX_CHARS - 1]}…"
    return text


def status_line(job: Job, extra: str | None = None) -> str:
    detail = job.detail
    if extra:
        detail = extra if detail is None else f"{detail}; {extra}"
    return f"[status: {job.status}, {detail}]" if detail is not None else f"[status: {job.status}]"


def render_delta(
    out: str,
    err: str,
    lossy: bool,
    spill_paths: list[str],
    spill_truncated: bool = False,
) -> str:
    """Combine one read of both streams the way every job read is shown."""
    separator = "\n" if out and not out.endswith("\n") else ""
    body = out + (f"{separator}[stderr]\n{err}" if err else "")
    if not lossy:
        return body
    where = ", ".join(spill_paths) if spill_paths else "(unavailable)"
    if spill_paths and spill_truncated:
        notice = f"[some output was dropped from memory; partial output: {where}]"
    else:
        notice = f"[some output was dropped from memory; full output: {where}]"
    gap = "\n" if body and not body.endswith("\n") else ""
    return f"{body}{gap}{notice}"


@dataclass(slots=True)
class PendingNotice:
    """A completion notice queued for the model and not yet known to be read."""

    handle: object
    # Output the notice carried inline; returned by job_output if it withdraws the notice.
    held: str | None
    admitted: bool = False


# Read-only search/diff commands where exit code 1 means "no match / diff found",
# not a crash. Only applies to single non-compound commands on POSIX shells where
# the native exit code is preserved (PowerShell collapses non-zero native codes like 2 to 1).
_SAFE_EXIT_ONE_CMD_RE = re.compile(
    r"^\s*(?:grep|egrep|fgrep|rg|findstr|diff|cmp|git\s+diff\b[^\n]*(?:--exit-code|--no-index))\b",
    re.IGNORECASE,
)


def _is_safe_exit_one(label: str, *, kind: str = "bash") -> bool:
    if kind != "bash":
        return False
    if any(sep in label for sep in (";", "&", "|", "\n")):
        return False
    return bool(_SAFE_EXIT_ONE_CMD_RE.match(label))


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_INTERACTIVE_PROMPT_RE = re.compile(
    r"(?:"
    r"\[(?:y/n|n/y|yes/no|no/yes)\]"
    r"|\((?:y/n|n/y|yes/no|no/yes)\)"
    r"|\b(?:password|passphrase|pin|passcode)\s*(?:for\b[^:\n]*)?:\s*$"
    r"|\bpress\s+any\s+key\b"
    r"|\bcontinue\?\s*$"
    r"|\bare\s+you\s+sure\b[^?\n]*\?\s*$"
    r"|\bproceed\?\s*$"
    r"|\boverwrite\b[^?\n]*\?\s*$"
    r"|\benter\s+(?:password|passphrase|value|choice|your\s+\w+)[^:\n]*:\s*$"
    r")",
    re.IGNORECASE,
)


def detect_interactive_stall(
    job: Job,
    *,
    now: float | None = None,
    stall_seconds: float | None = None,
) -> str | None:
    """Return a stall warning when an active job appears blocked on an interactive stdin prompt."""
    if not job.active:
        return None
    if stall_seconds is None:
        from config.nekopower_settings import JOB_INTERACTIVE_STALL_SECONDS

        stall_seconds = JOB_INTERACTIVE_STALL_SECONDS
    current = time.monotonic() if now is None else float(now)
    last_out = max(
        getattr(job.process.stdout, "last_fed_at", 0.0),
        getattr(job.process.stderr, "last_fed_at", 0.0),
        job.started_mono,
    )
    idle = current - last_out
    if idle < stall_seconds:
        return None
    for stream in (job.process.stdout, job.process.stderr):
        preview_fn = getattr(stream, "tail_preview", None)
        if not callable(preview_fn):
            continue
        raw_tail = preview_fn(256)
        if not raw_tail:
            continue
        cleaned = _ANSI_ESCAPE_RE.sub("", raw_tail).rstrip()
        if not cleaned:
            continue
        last_line = cleaned.splitlines()[-1].strip()
        if last_line and _INTERACTIVE_PROMPT_RE.search(last_line):
            return (
                f"[Warning: {job.id} has produced no output for {int(idle)}s and ends with an "
                "interactive prompt; background commands have no stdin — use job_kill and rerun "
                "with non-interactive flags such as -y / --yes / --non-interactive.]"
            )
    return None


def _normalize_command_key(command: str) -> str:
    """Normalize unquoted horizontal whitespace while preserving quotes, escapes, and newlines."""
    raw = str(command or "").replace("\r\n", "\n").replace("\r", "\n")
    if "<<" in raw or "`" in raw or "$(" in raw:
        return raw.strip()
    out: list[str] = []
    in_single = False
    in_double = False
    pending_space = False
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if in_single:
            out.append(ch)
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\" and i + 1 < n:
                out.append(ch)
                out.append(raw[i + 1])
                i += 2
                continue
            out.append(ch)
            if ch == '"':
                in_double = False
            i += 1
            continue
        # Outside quotes.
        if ch == "\\" and i + 1 < n:
            if pending_space and out and out[-1] != "\n":
                out.append(" ")
            pending_space = False
            out.append(ch)
            out.append(raw[i + 1])
            i += 2
            continue
        if ch in (" ", "\t"):
            pending_space = True
            i += 1
            continue
        if ch == "\n":
            pending_space = False
            out.append("\n")
            i += 1
            continue
        if pending_space and out and out[-1] != "\n":
            out.append(" ")
        pending_space = False
        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        out.append(ch)
        i += 1
    return "".join(out).strip("\n")


class JobRegistry:
    """The jobs of one session."""

    def __init__(self, on_finished: Callable[[Job], Awaitable[None] | None]) -> None:
        self._on_finished = on_finished
        self._jobs: dict[str, Job] = {}
        self._watchers: dict[asyncio.Task[None], Job] = {}
        self._counter = 0
        self._closing = False
        self.pending_notices: dict[str, PendingNotice] = {}

    # -- lifecycle ------------------------------------------------------------

    def ensure_capacity(self) -> None:
        running = sum(1 for job in self._jobs.values() if job.active)
        if running >= MAX_RUNNING_JOBS:
            raise ToolError(
                f"too many jobs are running ({running}); wait for one to finish or stop one "
                "with job_kill"
            )

    def find_duplicate_background(self, kind: str, command: str, workdir: str = "") -> Job | None:
        """Return an already-running visible background job with the same command and workdir."""
        normalized = _normalize_command_key(command)
        if not normalized:
            return None
        for job in self._jobs.values():
            if (
                job.active
                and not job.foreground
                and job.kind == kind
                and job.workdir == workdir
                and _normalize_command_key(job.label) == normalized
            ):
                return job
        return None

    def start(
        self,
        kind: str,
        label: str,
        process: ShellProcess,
        *,
        foreground: bool,
        workdir: str = "",
    ) -> Job:
        from nekopower.runtime.execution import COMMAND_OUTPUT

        output = COMMAND_OUTPUT.get()
        self._counter += 1
        job = Job(
            origin=output.receipt if output else None,
            command_finished=output.finished if output else None,
            id=f"job-{self._counter}",
            kind=kind,
            label=label,
            process=process,
            started_at=time.time(),
            foreground=foreground,
            workdir=workdir,
        )
        self._jobs[job.id] = job
        watcher = asyncio.ensure_future(self._watch(job))
        self._watchers[watcher] = job
        watcher.add_done_callback(self._watchers.pop)
        return job

    async def _watch(self, job: Job) -> None:
        await job.process.wait()
        process = job.process
        if process.kill_requested or process.signal_name is not None:
            job.status = "killed"
            name = process.signal_name
            job.detail = f"signal: {name}" if name is not None else "killed before exit"
        else:
            code = process.returncode or 0
            if code == 0:
                job.status = "completed"
                job.detail = "exit code: 0"
            elif code == 1 and _is_safe_exit_one(job.label, kind=job.kind):
                job.status = "completed"
                job.detail = "exit code: 1 (no matches)"
            else:
                job.status = "failed"
                job.detail = f"exit code: {code}"
        job.finished_at = time.time()
        job.settled.set()
        suppressed = (
            self._closing or job.foreground or job.waiters > 0 or job.notice_suppressed
        )
        if not suppressed and job.id in self._jobs:
            handed = self._on_finished(job)
            if inspect.isawaitable(handed):
                await handed

    def get(self, job_id: str) -> Job:
        job = self._jobs.get(job_id)
        if job is None or job.foreground:
            raise ToolError(f'unknown job "{job_id}"; use job_list to see your jobs')
        return job

    def visible(self) -> list[Job]:
        return [job for job in self._jobs.values() if not job.foreground]

    def running(self) -> list[Job]:
        return [job for job in self.visible() if job.active]

    def waking(self) -> list[Job]:
        """Return jobs that can still wake the session, including a notice awaiting admission.

        Not one that whoever stopped it already knows about (the model's own
        ``job_kill``): nothing follows its end.
        """
        return [
            job for watcher, job in self._watchers.items()
            if not watcher.done() and job.id in self._jobs and not job.foreground and not job.notice_suppressed
        ]

    def remove(self, job: Job) -> None:
        self._jobs.pop(job.id, None)
        self.pending_notices.pop(job.id, None)

    def stop_all(self, reason: str) -> int:
        """Stop every running job without a completion notice; returns how many."""
        stopped = 0
        for job in list(self._jobs.values()):
            job.notice_suppressed = True
            if job.active:
                self.kill(job, reason)
                stopped += 1
        return stopped

    def close(self) -> None:
        """Stop every running job; no completion notices are produced afterwards."""
        if not self._closing:
            self._closing = True
            for watcher, job in self._watchers.items():
                if job.settled.is_set():
                    watcher.cancel()
        self.stop_all("session closed")

    async def wait_closed(self, timeout_seconds: float = KILL_SETTLE_SECONDS) -> None:
        if self._watchers:
            # Unsettled processes must still be collected after the caller's deadline.
            await asyncio.wait(tuple(self._watchers), timeout=timeout_seconds)

    # -- reading and control ---------------------------------------------------

    def peek(self, job: Job) -> tuple[str, tuple[int, int]]:
        """Return the unread output and the cursors that would mark it as read."""
        out, out_next, out_lossy = job.process.stdout.read_from(job.stdout_offset)
        err, err_next, err_lossy = job.process.stderr.read_from(job.stderr_offset)
        spill = [
            str(path)
            for path in (job.process.stdout.spill_path, job.process.stderr.spill_path)
            if path is not None
        ]
        spill_truncated = any(
            buf.spill_path is not None and buf.spill_truncated
            for buf in (job.process.stdout, job.process.stderr)
        )
        return render_delta(
            out,
            err,
            out_lossy or err_lossy,
            spill,
            spill_truncated=spill_truncated,
        ), (out_next, err_next)

    def commit(self, job: Job, cursors: tuple[int, int]) -> None:
        job.stdout_offset = max(job.stdout_offset, cursors[0])
        job.stderr_offset = max(job.stderr_offset, cursors[1])

    def read(self, job: Job) -> str:
        """Return the output since the previous read and mark it as read."""
        text, cursors = self.peek(job)
        self.commit(job, cursors)
        return text

    def kill(self, job: Job, reason: str | None) -> bool:
        """Ask a job to stop. Returns False when it had already finished."""
        if not job.active:
            return False
        job.status = "stopping"
        job.stop_reason = reason
        job.process.kill()
        return True

    async def wait(
        self,
        job: Job,
        timeout_seconds: float,
        call: ToolCallInfo,
        *,
        interrupted: Callable[[], bool] | None = None,
        on_tick: Callable[[], None] | None = None,
    ) -> Literal["settled", "timeout", "aborted", "interrupted"]:
        """Wait for a job to settle; the job keeps running if the wait ends first."""
        deadline = time.monotonic() + timeout_seconds
        job.waiters += 1
        try:
            while True:
                if job.settled.is_set():
                    return "settled"
                if call.cancelled():
                    return "aborted"
                if interrupted is not None and interrupted():
                    return "interrupted"
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return "timeout"
                try:
                    await asyncio.wait_for(job.settled.wait(), min(_POLL_SECONDS, remaining))
                except asyncio.TimeoutError:
                    pass
                if on_tick is not None:
                    on_tick()
        finally:
            job.waiters -= 1


def preview_completion_notice(registry: JobRegistry, job: Job) -> tuple[str, str | None, tuple[int, int]]:
    """Render a finished job without moving its output cursors."""
    head = f"background job {job.id} ({job.kind}: {bounded_label(job.label)}) finished {status_line(job)}"
    output, cursors = registry.peek(job)
    if not output:
        return f"{head}. No new output.", "", cursors
    trimmed = output[:-1] if output.endswith("\n") else output
    inline = f"{head}. Output:\n{trimmed}"
    if len(inline.encode("utf-8", errors="replace")) <= NOTICE_INLINE_BYTES:
        return inline, output, cursors
    return f"{head}. Read its output with job_output.", None, cursors


def completion_notice(registry: JobRegistry, job: Job) -> tuple[str, str | None]:
    text, inline, cursors = preview_completion_notice(registry, job)
    if inline is not None:
        registry.commit(job, cursors)
    return text, inline


def build_job_tools(ctx: ToolContext, schemas: dict[str, dict[str, Any]]) -> list[AgentTool]:
    registry = ctx.jobs

    def job_id_of(args: dict[str, Any]) -> str:
        job_id = str(args["job_id"]).strip()
        if not job_id:
            raise ToolError("job_id must be a non-empty string")
        return job_id

    async def job_output(args: dict[str, Any], call: ToolCallInfo) -> str:
        job = registry.get(job_id_of(args))
        released: str | None = None
        if args.get("wait") is True and job.active:
            requested = float(args.get("timeout_ms", WAIT_DEFAULT_MS))
            if requested <= 0:
                raise ToolError("timeout_ms must be a positive number")
            outcome = await registry.wait(
                job,
                min(requested, WAIT_MAX_MS) / 1000,
                call,
                interrupted=ctx.inbox.has_pending_user_steer,
            )
            if outcome == "aborted":
                raise ToolError("wait aborted")
            if outcome == "interrupted":
                released = "user steered"
        handoff = JOB_HANDOFF.get()
        if handoff is not None:
            await handoff.reserve_output(job, call)
        if job.output_write is not None:
            # A preceding notice may have queued its transcript entry.
            # Its saved callback moves these cursors only on durable success.
            await job.output_write()
            job.output_write = None
        body, cursors = registry.peek(job)
        notice = registry.pending_notices.get(job.id)

        def acknowledge():
            registry.commit(job, cursors)
            if notice is not None and registry.pending_notices.get(job.id) is notice:
                registry.pending_notices.pop(job.id, None)
                return ctx.inbox.withdraw_notice(notice.handle)
            return False

        if handoff is None:
            collect_notice = acknowledge()
        else:
            handoff.acknowledge = acknowledge
            collect_notice = notice is not None and ctx.inbox.notice_queued(notice.handle)
        if collect_notice and notice is not None:
            body = f"{notice.held or ''}{body}"
        had_output = bool(body)
        if not had_output:
            body = "(no new output)"
        if had_output or not job.active:
            job.consecutive_empty_polls = 0
        else:
            job.consecutive_empty_polls += 1
        notes: list[str] = []
        if job.active:
            stall_warning = detect_interactive_stall(job)
            if stall_warning:
                notes.append(stall_warning)
            if not had_output and args.get("wait") is not True:
                from config.nekopower_settings import JOB_EMPTY_POLL_REMIND_THRESHOLD

                if job.consecutive_empty_polls >= JOB_EMPTY_POLL_REMIND_THRESHOLD:
                    notes.append(
                        f"[Note: {job.consecutive_empty_polls} consecutive empty polls on {job.id}; "
                        "pass wait=true with a longer timeout_ms, use monitor, or stop polling and "
                        "let the automatic completion notice wake you.]"
                    )
        gap = "" if body.endswith("\n") else "\n"
        tail = "\n".join([status_line(job, released if job.active else None), *notes])
        return f"{body}{gap}{tail}"

    async def job_list(args: dict[str, Any], call: ToolCallInfo) -> str:
        del args, call
        jobs = registry.visible()
        handoff = JOB_HANDOFF.get()
        if handoff is not None:
            jobs = [job for job in jobs if job.origin in handoff.visible_origins]
        rows = [
            f"{job.id} [{job.kind}] {job.status} — {bounded_label(job.label)}" for job in jobs
        ]
        if ctx.monitors is not None:
            mon_items = ctx.monitors.all_monitors()
            if handoff is not None:
                mon_items = [mon for mon in mon_items if mon.origin in handoff.visible_origins]
            for mon in mon_items:
                rows.append(
                    f"{mon.id} [monitor:{mon.kind}] {mon.status} — {bounded_label(mon.description)}"
                )
        if not rows:
            return "(no background jobs)"
        return "\n".join(rows)

    async def job_kill(args: dict[str, Any], call: ToolCallInfo) -> str:
        del call
        target_id = job_id_of(args)
        reason = args.get("reason")
        if ctx.monitors is not None:
            mon = ctx.monitors.get(target_id)
            if mon is not None:
                if mon.active:
                    ctx.monitors.kill(mon, str(reason) if reason else None, suppress_notice=True)
                    return f"requested cancellation of monitor {mon.id}"
                detail = f", {mon.detail}" if mon.detail else ""
                return f"monitor {mon.id} had already finished [status: {mon.status}{detail}]"
        job = registry.get(target_id)
        if job.active:
            # The model's own kill is its delivery of the outcome.
            job.notice_suppressed = True
            registry.kill(job, str(reason) if reason else None)
            return f"requested cancellation of job {job.id}"
        return f"job {job.id} had already finished {status_line(job)}"

    return [
        define_tool(schemas["job_list"], job_list),
        define_tool(schemas["job_output"], job_output),
        define_tool(schemas["job_kill"], job_kill),
    ]
