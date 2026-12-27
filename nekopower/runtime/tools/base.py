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

"""Shared pieces of the built-in tools: context, errors, argument checks."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import os
import stat
import threading
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from nekopower.runtime.tools.protected_outputs import OUTPUT_SCOPE, OutputSpool, ProtectedOutput
from nekopower.runtime.loop.tools import (
    AgentTool,
    AgentToolResult,
    ToolCancellationToken,
    ToolUpdateCallback,
)

if TYPE_CHECKING:
    from nekopower.runtime.host import HostBridge
    from nekopower.runtime.protocol import RuntimeLimits
    from nekopower.runtime.tools.goal import GoalState
    from nekopower.runtime.tools.jobs import JobRegistry
    from nekopower.runtime.tools.tasks import TaskDagStore
    from nekopower.runtime.tools.todo import TodoState

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Set by the model adapter when a tool call's arguments were not valid JSON.
INVALID_ARGUMENTS_KEY = "__invalid_json_arguments__"

_CANCEL_POLL_SECONDS = 0.05


class ToolError(Exception):
    """A failure the model should see. The text becomes ``Error: <text>``."""


class ToolAborted(ToolError):
    """The run was aborted while the tool was working."""

    def __init__(self) -> None:
        super().__init__("tool call aborted")


@dataclass(frozen=True, slots=True)
class ToolCallInfo:
    """Per-call facilities handed to a tool implementation."""

    id: str
    name: str
    signal: ToolCancellationToken | None
    on_update: ToolUpdateCallback | None

    def cancelled(self) -> bool:
        return self.signal is not None and self.signal.is_cancelled()

    def progress(self, text: str) -> None:
        """Report output produced so far; shown while the tool is still running."""
        if self.on_update is not None and text:
            self.on_update(AgentToolResult(content=text))


class SpillStore:
    """Writes full tool output to files the model can read back.

    Files live in a directory the session owns. Saving is best effort: a
    failure returns ``None`` and the caller keeps what it has.

    File names start with a number that keeps growing across restarts of the
    session: the transcript of a resumed session still points at the files
    written before, so none of them may be reused.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = Path(os.path.abspath(directory))
        self.protected: dict[Path, ProtectedOutput] = {}
        self._closed = False
        self._spool: OutputSpool | None = None
        self._lock = threading.Lock()
        # None until the directory has been looked at.
        self._counter: int | None = None

    def _highest_number(self) -> int:
        """Return the largest number already used by a file in the directory."""
        highest = 0
        try:
            names = os.listdir(self.directory)
        except OSError:
            return highest
        for name in names:
            digits = name.partition("-")[0]
            if digits.isdecimal():
                highest = max(highest, int(digits))
        return highest

    def reserve(self, hint: str, suffix: str = ".txt", *, scope=None) -> Path | None:
        """Return a fresh path below the spill directory without writing it."""
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in hint)[:40] or "output"
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
        if scope is None:
            scope = OUTPUT_SCOPE.get()
        if scope is None:
            # Reserve an exclusive path on disk so concurrent SpillStore instances
            # targeting the same directory never collide on ``NNNN-label.txt``.
            for _attempt in range(1024):
                with self._lock:
                    if self._closed:
                        return None
                    if self._counter is None:
                        self._counter = self._highest_number()
                    self._counter += 1
                    number = self._counter
                candidate = self.directory / f"{number:04d}-{safe}{suffix}"
                try:
                    fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except FileExistsError:
                    continue
                except OSError:
                    return None
                os.close(fd)
                return candidate
            return None
        with self._lock:
            if self._closed:
                return None
            if self._counter is None:
                self._counter = self._highest_number()
            self._counter += 1
            number = self._counter
        path = self.directory / f"{number:04d}-{scope.receipt}-{safe}{suffix}"
        try:
            with self._lock:
                if self._closed:
                    return None
                if self._spool is None:
                    self._spool = OutputSpool(self.directory)
                self.protected[path] = ProtectedOutput(self._spool, scope.receipt)
        except OSError:
            return None
        scope.retained = True
        return path

    def close(self) -> None:
        with self._lock:
            self._closed = True
            spool = self._spool
        # Retain the closed handles until the store is discarded. A late writer
        # must never turn a now-inaccessible private reference into a plain file.
        if spool is not None:
            spool.close()

    _EXTERNAL_SPILL_PREFIXES: tuple[str, ...] = (
        "web_fetch",
        "web_search",
        "browser_",
        "headless_",
        "capability_call",
    )

    def save(self, hint: str, text: str, *, source_url: str | None = None) -> Path | None:
        """Write ``text`` as UTF-8 and return its path, or ``None`` on failure."""
        path = self.reserve(hint)
        if path is None:
            return None
        try:
            data = text.encode("utf-8", errors="replace")
            if path in self.protected:
                self.protected[path].write(data)
            else:
                path.write_bytes(data)
                if source_url is not None or hint.startswith(self._EXTERNAL_SPILL_PREFIXES):
                    from utils.download_safety import write_zone_identifier

                    detected_url = source_url
                    if detected_url is None and hint.startswith("web_fetch"):
                        for line in text.splitlines()[:5]:
                            if line.startswith("URL: "):
                                detected_url = line[5:].strip()
                                break
                    write_zone_identifier(path, source_url=detected_url)
        except OSError:
            return None
        return path


class SessionInbox:
    """What tools may know about the session's pending input.

    The session implements this; tools only read it.
    """

    def has_pending_input(self) -> bool:
        """Return whether a message is queued for the model."""
        raise NotImplementedError

    def has_pending_user_steer(self) -> bool:
        """Return whether text from the user is queued for the current run."""
        raise NotImplementedError

    async def wait_for_input(self, timeout_seconds: float) -> bool:
        """Wait for queued input; return False when the wait timed out."""
        raise NotImplementedError

    def in_direct_human_turn(self) -> bool:
        """Return whether the current run was given text by the user."""
        raise NotImplementedError

    def in_goal_round(self, goal_id: str, revision: int, round_number: int) -> bool:
        """Return whether the current run is the given automatic goal round."""
        raise NotImplementedError

    def deliver_notice(self, kind: str, text: str) -> object:
        """Queue a runtime notice for the model; returns a handle for ``withdraw_notice``.

        A running session receives it before its next model request. An idle
        session is woken with it.
        """
        raise NotImplementedError

    def notice_queued(self, handle: object) -> bool:
        """Whether a notice can still be withdrawn with the result that covers it."""
        return False

    def withdraw_notice(self, handle: object) -> bool:
        """Remove a queued notice; returns False when the model already has it."""
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class FileState:
    """Snapshot of a file as last observed or written in this session."""

    mtime_ns: int
    size: int
    sha256: str
    is_partial: bool = False
    deleted: bool = False


class FileStateTracker:
    """Tracks files read or written during a session to guard against stale overwrites and read loops."""

    _IMAGE_WINDOW = 60

    def __init__(self) -> None:
        self._files: dict[str, FileState] = {}
        # Ordered mapping from canonical path key to display Path (oldest -> newest).
        self._recent_reads: dict[str, Path] = {}
        self._image_reads: deque[tuple[str, str]] = deque(maxlen=self._IMAGE_WINDOW)
        self._lock = threading.Lock()

    @staticmethod
    def _canonical(path: Path) -> Path:
        return Path(os.path.realpath(path))

    @staticmethod
    def _key(path: Path) -> str:
        return os.path.normcase(os.path.realpath(path))

    @staticmethod
    def _hash_file(path: Path) -> tuple[int, int, str] | None:
        try:
            if not stat.S_ISREG(path.stat().st_mode):
                return None
            flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
            fd = os.open(path, flags)
        except OSError:
            return None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                os.close(fd)
                return None
            digest = hashlib.sha256()
            with os.fdopen(fd, "rb") as handle:
                fd = -1
                while chunk := handle.read(65536):
                    digest.update(chunk)
            return st.st_mtime_ns, st.st_size, digest.hexdigest()
        except OSError:
            if fd >= 0:
                with contextlib.suppress(OSError):
                    os.close(fd)
            return None

    def _record_snapshot(
        self,
        path: Path,
        *,
        raw: bytes | None = None,
        stat_result: os.stat_result | None = None,
        sha256: str | None = None,
        is_partial: bool = False,
        track_read: bool = True,
    ) -> None:
        canonical = self._canonical(path)
        key = os.path.normcase(str(canonical))
        digest_hex = sha256 if sha256 is not None else (hashlib.sha256(raw).hexdigest() if raw is not None else None)
        if digest_hex is not None and stat_result is not None:
            state = FileState(stat_result.st_mtime_ns, stat_result.st_size, digest_hex, is_partial=is_partial)
        elif digest_hex is not None:
            try:
                st = path.stat()
                state = FileState(st.st_mtime_ns, st.st_size, digest_hex, is_partial=is_partial)
            except OSError:
                return
        else:
            measured = self._hash_file(path)
            if measured is None:
                return
            state = FileState(measured[0], measured[1], measured[2], is_partial=is_partial)
        with self._lock:
            existing = self._files.get(key)
            # A full read upgrades an earlier partial read; a later partial read
            # does not downgrade a full read of the same unchanged content.
            if existing is not None and not existing.is_partial and existing.sha256 == state.sha256:
                state = FileState(state.mtime_ns, state.size, state.sha256, is_partial=False)
            self._files[key] = state
            if track_read:
                # Store the canonical target resolved at read time so retargeting a
                # symlink before compaction cannot redirect reread to an unread file.
                self._recent_reads.pop(key, None)
                self._recent_reads[key] = canonical

    def record_read(
        self,
        path: Path,
        *,
        raw: bytes | None = None,
        stat_result: os.stat_result | None = None,
        sha256: str | None = None,
        is_partial: bool = False,
    ) -> None:
        self._record_snapshot(
            path, raw=raw, stat_result=stat_result, sha256=sha256, is_partial=is_partial, track_read=True
        )

    def record_restored_path(self, path: Path) -> None:
        """Record a file path read in an earlier run from transcript history without touching disk."""
        canonical = self._canonical(path)
        key = os.path.normcase(str(canonical))
        with self._lock:
            self._recent_reads.pop(key, None)
            self._recent_reads[key] = canonical

    def recent_reads(self, limit: int | None = None) -> list[Path]:
        """Return recently read file paths, newest first."""
        with self._lock:
            ordered = list(reversed(self._recent_reads.values()))
            if limit is not None:
                ordered = ordered[:limit]
            return ordered

    def record_write(
        self, path: Path, *, raw: bytes | None = None, stat_result: os.stat_result | None = None
    ) -> None:
        """Update the snapshot after a write without adding unread generated files to read history."""
        self._record_snapshot(path, raw=raw, stat_result=stat_result, is_partial=False, track_read=False)

    def record_edit(
        self, path: Path, *, raw: bytes | None = None, stat_result: os.stat_result | None = None
    ) -> None:
        """Update the snapshot after a targeted edit while preserving prior read completeness and read history."""
        existing = self.get(path)
        preserve_partial = existing.is_partial if existing is not None else False
        self._record_snapshot(path, raw=raw, stat_result=stat_result, is_partial=preserve_partial, track_read=False)

    def get(self, path: Path) -> FileState | None:
        with self._lock:
            return self._files.get(self._key(path))

    def forget(self, path: Path) -> None:
        """Drop any cached read/write snapshot for ``path``."""
        key = self._key(path)
        with self._lock:
            self._files.pop(key, None)
            self._recent_reads.pop(key, None)

    def mark_deleted(self, path: Path) -> None:
        """Record that a previously read path was deleted so a retry may only create it exclusively."""
        with self._lock:
            self._files[self._key(path)] = FileState(0, 0, "", is_partial=False, deleted=True)

    def check_stale(self, path: Path) -> bool:
        """Return True if ``path`` was read/written earlier in this session and changed on disk since."""
        recorded = self.get(path)
        if recorded is None:
            return False
        if recorded.deleted:
            return path.exists()
        measured = self._hash_file(path)
        if measured is None:
            return False
        return measured[2] != recorded.sha256

    def record_image_read(self, path: Path, digest: str) -> int:
        """Record one image read and return how many times this exact image appeared in the recent window."""
        entry = (self._key(path), digest)
        with self._lock:
            self._image_reads.append(entry)
            return sum(1 for item in self._image_reads if item == entry)

    def clear_image_reads(self) -> None:
        """Reset recent image-read counts (e.g. after context compaction removes earlier images)."""
        with self._lock:
            self._image_reads.clear()


@dataclass(slots=True)
class ToolContext:
    """Session-level services shared by the built-in tools."""

    session_id: str
    workdir: Path
    spill: SpillStore
    host: "HostBridge"
    limits: "RuntimeLimits"
    supports_images: bool
    platform: str
    inbox: SessionInbox
    jobs: "JobRegistry"
    todos: "TodoState"
    goals: "GoalState"
    # Called with the report payload once the host accepted it.
    emit_report: Callable[[dict[str, Any]], None]
    # Up to which of the texts it was given the session knows of, for a report to say of itself (``given``).
    knows: Callable[[], int] | None = None
    top_level: bool = True
    file_state: FileStateTracker = field(default_factory=FileStateTracker)
    session_dir: Path | None = None
    plan: Any = None
    monitors: Any = None
    clear_for_plan: Callable[[str], Awaitable[bool]] | None = None
    goal_evidence: Callable[[], str] | None = None
    goal_redacted: Callable[[], bool] | None = None
    tasks: "TaskDagStore | None" = None
    task_board_path: Path | None = None
    task_owner: str | None = None

    def resolve(self, raw: str) -> Path:
        """Resolve a model-supplied path against the session working directory."""
        return resolve_path(self.workdir, raw)


def resolve_path(workdir: Path, raw: str) -> Path:
    """Return the absolute, normalized form of a model-supplied path."""
    expanded = os.path.expanduser(raw.strip())
    candidate = Path(expanded)
    if not candidate.is_absolute():
        candidate = workdir / candidate
    return Path(os.path.abspath(candidate))


def text_result(
    text: str,
    *,
    terminate: bool | None = None,
    details: Any = None,
) -> AgentToolResult:
    return AgentToolResult(content=text, details=details, terminate=terminate)


async def run_cancellable(awaitable: Awaitable[T], call: ToolCallInfo) -> T:
    """Await ``awaitable`` but give up with ``ToolAborted`` once the run is aborted.

    The loop's cancellation token can only be polled, so the wait is raced
    against a short polling loop.
    """
    task = asyncio.ensure_future(awaitable)
    try:
        while True:
            done, _pending = await asyncio.wait({task}, timeout=_CANCEL_POLL_SECONDS)
            if done:
                return task.result()
            if call.cancelled():
                raise ToolAborted
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


# ---------------------------------------------------------------------------
# Argument validation: the subset of JSON Schema the tool definitions use.
# ---------------------------------------------------------------------------


def _type_ok(expected: str, value: object) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "integer":
        if isinstance(value, bool):
            return False
        return isinstance(value, int) or (isinstance(value, float) and value.is_integer())
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def _check(schema: Mapping[str, Any], value: object, where: str) -> None:
    expected = schema.get("type")
    if isinstance(expected, str) and not _type_ok(expected, value):
        article = "an" if expected[0] in "aeio" else "a"
        raise ToolError(f"invalid arguments: {where} must be {article} {expected}")
    options = schema.get("enum")
    if isinstance(options, list) and value not in options:
        allowed = ", ".join(str(item) for item in options)
        raise ToolError(f"invalid arguments: {where} must be one of: {allowed}")
    if isinstance(value, dict):
        properties = schema.get("properties")
        properties = properties if isinstance(properties, dict) else {}
        for name in schema.get("required") or ():
            if name not in value or value[name] is None:
                prefix = "" if where == "arguments" else f"{where}."
                raise ToolError(f"invalid arguments: missing required {prefix}{name}")
        for name, item in value.items():
            sub = properties.get(name)
            if isinstance(sub, dict) and item is not None:
                child = name if where == "arguments" else f"{where}.{name}"
                _check(sub, item, child)
    elif isinstance(value, list):
        items = schema.get("items")
        if isinstance(items, dict):
            for index, item in enumerate(value):
                _check(items, item, f"{where}[{index}]")


# Deterministic, lossless alias map used only when the canonical key is absent
# and the alias itself is not a defined property of the tool schema.
_SAFE_ARGUMENT_ALIASES: dict[str, str] = {
    "path": "file_path",
    "old_str": "old_string",
    "new_str": "new_string",
    "file_text": "content",
    "length": "limit",
}


def _reject_non_finite_json_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token}")


def _contains_non_finite(value: object) -> bool:
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, list):
        return any(_contains_non_finite(item) for item in value)
    if isinstance(value, dict):
        return any(_contains_non_finite(v) for v in value.values())
    return False


def _loads_strict_json(text: str) -> object:
    parsed = json.loads(text, parse_constant=_reject_non_finite_json_constant)
    if _contains_non_finite(parsed):
        raise ValueError("non-finite numeric literal")
    return parsed


def _coerce_value(schema: Mapping[str, Any], value: object) -> object:
    expected = schema.get("type")
    if not isinstance(expected, str) or value is None:
        return value
    if expected == "boolean" and isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
        return value
    if expected == "integer" and isinstance(value, str):
        stripped = value.strip()
        try:
            parsed = int(stripped)
        except ValueError:
            return value
        return parsed if str(parsed) == stripped else value
    if expected == "number" and isinstance(value, str):
        stripped = value.strip()
        try:
            parsed_int = int(stripped)
        except ValueError:
            try:
                parsed_float = float(stripped)
                orig_dec = Decimal(stripped)
            except (ValueError, InvalidOperation):
                return value
            if not math.isfinite(parsed_float):
                return value
            # Reject strings whose numeric value would silently change via IEEE-754 rounding.
            if Decimal(str(parsed_float)) != orig_dec:
                return value
            return parsed_float
        return parsed_int if str(parsed_int) == stripped else value
    if expected == "array" and isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            try:
                parsed = _loads_strict_json(stripped)
            except ValueError:
                return value
            if isinstance(parsed, list):
                items_schema = schema.get("items")
                if isinstance(items_schema, Mapping):
                    return [_coerce_value(items_schema, item) for item in parsed]
                return parsed
        return value
    if expected == "object" and isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = _loads_strict_json(stripped)
            except ValueError:
                return value
            if isinstance(parsed, dict):
                return coerce_arguments(schema, parsed)
        return value
    if expected == "array" and isinstance(value, list):
        items_schema = schema.get("items")
        if isinstance(items_schema, Mapping):
            return [_coerce_value(items_schema, item) for item in value]
    if expected == "object" and isinstance(value, dict):
        return coerce_arguments(schema, value)
    return value


def coerce_arguments(parameters: Mapping[str, Any], arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Apply deterministic, lossless argument normalization before validation and permission checks.

    Never fabricates missing required arguments. Safe aliases are mapped only
    when the canonical key is absent and the alias is not itself declared in the
    schema. Stringified JSON arrays/objects, booleans, and exact round-trip
    numbers are parsed according to the declared schema type.
    """
    if INVALID_ARGUMENTS_KEY in arguments:
        return dict(arguments)
    properties = parameters.get("properties")
    props = properties if isinstance(properties, Mapping) else {}
    normalized: dict[str, Any] = {}
    for key, value in arguments.items():
        target = key
        if key not in props:
            mapped = _SAFE_ARGUMENT_ALIASES.get(key)
            if mapped and mapped in props and mapped not in arguments and mapped not in normalized:
                target = mapped
        sub = props.get(target)
        if isinstance(sub, Mapping):
            normalized[target] = _coerce_value(sub, value)
        else:
            normalized[target] = value
    return normalized


def _minimal_required_skeleton(parameters: Mapping[str, Any]) -> str:
    required = parameters.get("required") or ()
    properties = parameters.get("properties")
    props = properties if isinstance(properties, Mapping) else {}
    skeleton: dict[str, Any] = {}
    for name in required:
        sub = props.get(name) if isinstance(props.get(name), Mapping) else {}
        expected = sub.get("type", "value")
        if expected == "array":
            skeleton[name] = []
        elif expected == "object":
            skeleton[name] = {}
        elif expected == "boolean":
            skeleton[name] = True
        elif expected in ("integer", "number"):
            skeleton[name] = 0
        else:
            skeleton[name] = f"<{expected}>"
    return json.dumps(skeleton, ensure_ascii=False)


def validate_arguments(parameters: Mapping[str, Any], arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Check ``arguments`` against a tool's parameter schema.

    Unknown properties are ignored rather than rejected, and an explicit null
    counts as "not given". Returns the arguments without null entries.
    """
    if INVALID_ARGUMENTS_KEY in arguments:
        raise ToolError(
            "invalid arguments: the arguments were not valid JSON "
            f"({str(arguments[INVALID_ARGUMENTS_KEY])[:200]}). "
            "Check for unescaped quotes, raw newlines, or Windows backslashes "
            "(use \\\\ or / in JSON strings), or split oversized payloads into smaller calls."
        )
    cleaned = {key: value for key, value in arguments.items() if value is not None}
    if not cleaned and parameters.get("required"):
        first = list(parameters["required"])[0]
        raise ToolError(
            f"invalid arguments: missing required {first}. "
            f"Expected at least: {_minimal_required_skeleton(parameters)}"
        )
    _check(parameters, cleaned, "arguments")
    return cleaned


ToolImplementation = Callable[[dict[str, Any], ToolCallInfo], Awaitable["str | AgentToolResult"]]


def define_tool(
    schema: Mapping[str, Any],
    implementation: ToolImplementation,
    *,
    parallel: bool = False,
    stream_pre_dispatch: bool = False,
) -> AgentTool:
    """Wrap an implementation as a loop tool using a definition from config.

    ``parallel`` marks a read-only tool: the loop may run adjacent calls to
    such tools together. ``stream_pre_dispatch`` additionally opts strictly
    pure read-only local tools into streaming pre-dispatch once their call
    arguments finish arriving.
    """
    name = str(schema["name"])
    parameters: Mapping[str, Any] = schema["parameters"]

    async def execute(
        tool_call_id: str,
        arguments: Mapping[str, Any],
        signal: ToolCancellationToken | None = None,
        on_update: ToolUpdateCallback | None = None,
    ) -> AgentToolResult:
        call = ToolCallInfo(id=tool_call_id, name=name, signal=signal, on_update=on_update)
        coerced = coerce_arguments(parameters, arguments)
        cleaned = validate_arguments(parameters, coerced)
        try:
            outcome = await implementation(cleaned, call)
        except (ToolError, asyncio.CancelledError):
            raise
        except Exception as exc:  # noqa: BLE001 - reported to the model, logged here
            logger.exception("tool %s failed unexpectedly", name)
            raise ToolError(f"{name} failed: {type(exc).__name__}: {exc}") from exc
        if isinstance(outcome, AgentToolResult):
            return outcome
        return AgentToolResult(content=outcome)

    return AgentTool(
        name=name,
        label=name,
        description=str(schema["description"]),
        parameters=parameters,
        execute_fn=execute,
        execution_mode="parallel" if parallel else "sequential",
        stream_pre_dispatch=stream_pre_dispatch,
    )


def as_int(value: Any) -> int:
    """Return an integer for a validated ``number`` / ``integer`` argument."""
    return int(value)
