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

"""Persistent dependency-tracked task DAG tools (``more_tools`` group ``tasks``).

Provides four on-demand tools (``task_create``, ``task_update``, ``task_list``,
``task_get``) backed by an atomic, file-locked JSON store (``tasks.json`` in
the session directory, or a shared team board path when configured on a team).

Key invariants:
* Task IDs are monotonic integer strings (``"1"``, ``"2"``, ...) backed by a
  persisted ``highest_id`` watermark so deleted IDs are never reused.
* ``blocks`` and ``blocked_by`` are kept bidirectionally synchronized; any
  mutation that would introduce a cycle is rejected with ``ToolError`` before
  state is changed.
* Deleting a task cascades cleanup of ``blocks`` and ``blocked_by`` references
  across all remaining tasks.
* Completing a task automatically unblocks downstream tasks because open
  blockers are computed dynamically from non-completed blockers.
* On a shared team board, non-top-level workers may inspect every task and
  claim/update tasks that are unassigned or owned by themselves, without
  overwriting another member's owned task.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import math
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from nekopower.runtime.loop.tools import AgentTool
from nekopower.runtime.tools.base import ToolAborted, ToolCallInfo, ToolContext, ToolError, define_tool

logger = logging.getLogger(__name__)

TASKS_FILENAME = "tasks.json"
_STORE_VERSION = 1

TASK_STATUSES: tuple[str, ...] = ("pending", "in_progress", "completed")
TASK_UPDATE_STATUSES: tuple[str, ...] = ("pending", "in_progress", "completed", "deleted")

# The metadata key of an entry the host keeps on a leader's team board for one member of
# its team (``nekopower/host/team_board.py``): that member's commission id. The host
# completes such an entry when the member's commission is done, so nobody is reminded
# to keep it current.
TEAM_MEMBER_KEY = "team_member"

# Process-wide per-path mutex so multiple threads inside one process serialize
# before acquiring the OS advisory file lock (especially important with msvcrt
# on Windows, where overlapping locks on the same process can raise EDEADLK).
_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}
_LOCK_RETRY_ATTEMPTS = 25
_LOCK_RETRY_BASE_SECONDS = 0.02


class TaskStoreCorruptError(ToolError):
    """Raised when an existing ``tasks.json`` file cannot be parsed."""


def _path_lock(path: Path) -> threading.Lock:
    key = os.path.normcase(os.path.abspath(path))
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[key] = lock
        return lock


def _lock_file(file: BinaryIO, *, exclusive: bool) -> None:
    """Acquire an advisory cross-process file lock."""
    if os.name == "nt":
        import msvcrt

        del exclusive
        last_err: OSError | None = None
        for attempt in range(_LOCK_RETRY_ATTEMPTS):
            file.seek(0)
            try:
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
                return
            except OSError as exc:
                last_err = exc
                time.sleep(min(0.25, _LOCK_RETRY_BASE_SECONDS * (attempt + 1)))
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)  # type: ignore[attr-defined]
        except OSError:
            if last_err is not None:
                raise last_err
            raise
        return
    import fcntl

    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    fcntl.flock(file.fileno(), mode)


def _unlock_file(file: BinaryIO) -> None:
    """Release an advisory cross-process file lock."""
    if os.name == "nt":
        import msvcrt

        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
        return
    import fcntl

    fcntl.flock(file.fileno(), fcntl.LOCK_UN)


def _task_sort_key(task_id: str) -> tuple[int, int | str]:
    if task_id.isdigit():
        return (0, int(task_id))
    return (1, task_id)


def _dedupe_ids(values: Sequence[object], *, field_name: str) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in values:
        if not isinstance(raw, str):
            raise ToolError(f"{field_name} entries must be task ID strings")
        cleaned = raw.strip()
        if not cleaned:
            raise ToolError(f"{field_name} entries must be non-empty task ID strings")
        if cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def _validate_metadata(raw: object) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ToolError("metadata must be a JSON object")

    def _check_value(value: Any, path: str) -> Any:
        if value is None or isinstance(value, (str, bool, int)):
            return value
        if isinstance(value, float):
            if not math.isfinite(value):
                raise ToolError(f"metadata.{path} must be a finite number")
            return value
        if isinstance(value, list):
            return [_check_value(item, f"{path}[{idx}]") for idx, item in enumerate(value)]
        if isinstance(value, Mapping):
            nested: dict[str, Any] = {}
            for k, v in value.items():
                if not isinstance(k, str):
                    raise ToolError(f"metadata.{path} keys must be strings")
                nested[k] = _check_value(v, f"{path}.{k}")
            return nested
        raise ToolError(f"metadata.{path} must be JSON-serializable")

    cleaned: dict[str, Any] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise ToolError("metadata keys must be non-empty strings")
        cleaned[key] = _check_value(value, key)
    return cleaned


@dataclass(slots=True)
class TaskItem:
    """One persistent task node in a dependency DAG."""

    id: str
    subject: str
    description: str = ""
    active_form: str = ""
    status: str = "pending"
    owner: str = ""
    blocks: list[str] = field(default_factory=list)
    blocked_by: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "subject": self.subject,
            "description": self.description,
            "active_form": self.active_form,
            "status": self.status,
            "owner": self.owner,
            "blocks": sorted(set(self.blocks), key=_task_sort_key),
            "blocked_by": sorted(set(self.blocked_by), key=_task_sort_key),
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> "TaskItem":
        task_id = str(data.get("id") or "").strip()
        subject = str(data.get("subject") or "").strip()
        if not task_id or not subject:
            raise ValueError("task entry missing required id or subject")
        status = str(data.get("status") or "pending")
        if status not in TASK_STATUSES:
            status = "pending"
        raw_blocks = data.get("blocks")
        raw_blocked_by = data.get("blocked_by")
        raw_meta = data.get("metadata")
        return cls(
            id=task_id,
            subject=subject,
            description=str(data.get("description") or ""),
            active_form=str(data.get("active_form") or "").strip(),
            status=status,
            owner=str(data.get("owner") or "").strip(),
            blocks=[str(item).strip() for item in raw_blocks if isinstance(item, str) and item.strip()]
            if isinstance(raw_blocks, list)
            else [],
            blocked_by=[str(item).strip() for item in raw_blocked_by if isinstance(item, str) and item.strip()]
            if isinstance(raw_blocked_by, list)
            else [],
            metadata=dict(raw_meta) if isinstance(raw_meta, dict) else {},
        )


def _normalize_graph(tasks: dict[str, TaskItem]) -> None:
    """Enforce bidirectional ``blocks`` / ``blocked_by`` edges and drop dangling references."""
    edges: set[tuple[str, str]] = set()
    for tid, item in tasks.items():
        for target in item.blocks:
            if target in tasks and target != tid:
                edges.add((tid, target))
        for blocker in item.blocked_by:
            if blocker in tasks and blocker != tid:
                edges.add((blocker, tid))
    blocks_map: dict[str, list[str]] = {tid: [] for tid in tasks}
    blocked_by_map: dict[str, list[str]] = {tid: [] for tid in tasks}
    for src, dst in edges:
        blocks_map[src].append(dst)
        blocked_by_map[dst].append(src)
    for tid, item in tasks.items():
        item.blocks = sorted(blocks_map[tid], key=_task_sort_key)
        item.blocked_by = sorted(blocked_by_map[tid], key=_task_sort_key)


def _find_cycle(tasks: Mapping[str, TaskItem]) -> list[str] | None:
    """Return a cycle path ``[a, ..., a]`` in ``u -> v`` (``u`` blocks ``v``), or ``None`` if acyclic."""
    # 0 = unvisited, 1 = visiting (on current stack), 2 = visited
    state: dict[str, int] = {tid: 0 for tid in tasks}
    stack: list[str] = []
    pos: dict[str, int] = {}

    def dfs(node: str) -> list[str] | None:
        state[node] = 1
        pos[node] = len(stack)
        stack.append(node)
        for nxt in tasks[node].blocks:
            if nxt not in tasks:
                continue
            nxt_state = state[nxt]
            if nxt_state == 1:
                return [*stack[pos[nxt] :], nxt]
            if nxt_state == 0:
                found = dfs(nxt)
                if found is not None:
                    return found
        stack.pop()
        pos.pop(node, None)
        state[node] = 2
        return None

    for tid in sorted(tasks, key=_task_sort_key):
        if state[tid] == 0:
            found = dfs(tid)
            if found is not None:
                return found
    return None


def _open_blockers(tasks: Mapping[str, TaskItem], item: TaskItem) -> list[str]:
    return [
        bid
        for bid in sorted(set(item.blocked_by), key=_task_sort_key)
        if bid in tasks and tasks[bid].status != "completed"
    ]


class TaskDagState:
    """In-memory representation of a task DAG with validation and rendering helpers."""

    def __init__(
        self,
        *,
        highest_id: int = 0,
        tasks: dict[str, TaskItem] | None = None,
        board_epoch: int = 0,
    ) -> None:
        self.highest_id: int = max(0, int(highest_id))
        self.tasks: dict[str, TaskItem] = dict(tasks or {})
        self.board_epoch: int = max(0, int(board_epoch))
        _normalize_graph(self.tasks)
        for tid in self.tasks:
            if tid.isdigit():
                self.highest_id = max(self.highest_id, int(tid))

    def to_json(self) -> dict[str, Any]:
        ordered = [self.tasks[tid].to_json() for tid in sorted(self.tasks, key=_task_sort_key)]
        payload: dict[str, Any] = {
            "version": _STORE_VERSION,
            "highest_id": self.highest_id,
            "tasks": ordered,
        }
        if self.board_epoch > 0:
            payload["board_epoch"] = self.board_epoch
        return payload

    @classmethod
    def from_json(cls, data: object) -> "TaskDagState":
        if not isinstance(data, Mapping):
            raise ValueError("task board JSON root must be an object")
        raw_highest = data.get("highest_id", 0)
        if isinstance(raw_highest, bool) or not isinstance(raw_highest, int) or raw_highest < 0:
            raise ValueError("highest_id must be a non-negative integer")
        raw_tasks = data.get("tasks", [])
        if not isinstance(raw_tasks, list):
            raise ValueError("tasks must be a list")
        raw_epoch = data.get("board_epoch", 0)
        if isinstance(raw_epoch, bool) or not isinstance(raw_epoch, int) or raw_epoch < 0:
            raise ValueError("board_epoch must be a non-negative integer")
        tasks: dict[str, TaskItem] = {}
        for entry in raw_tasks:
            if not isinstance(entry, Mapping):
                raise ValueError("each task entry must be an object")
            item = TaskItem.from_json(entry)
            tasks[item.id] = item
        state = cls(highest_id=raw_highest, tasks=tasks, board_epoch=raw_epoch)
        cycle = _find_cycle(state.tasks)
        if cycle is not None:
            chain = " -> ".join(f"#{node}" for node in cycle)
            raise ValueError(f"dependency cycle detected: {chain}")
        return state

    def clone(self) -> "TaskDagState":
        return TaskDagState(
            highest_id=self.highest_id,
            tasks=copy.deepcopy(self.tasks),
            board_epoch=self.board_epoch,
        )

    def open_tasks(self) -> list[TaskItem]:
        """Return all non-completed tasks sorted by ID."""
        return [
            self.tasks[tid]
            for tid in sorted(self.tasks, key=_task_sort_key)
            if self.tasks[tid].status != "completed"
        ]

    def has_open_tasks(self, *, skip_host_kept: bool = False) -> bool:
        """Whether any task is not completed; with ``skip_host_kept``, leaving out those the host keeps (``TEAM_MEMBER_KEY``)."""
        return any(
            item.status != "completed" and not (skip_host_kept and TEAM_MEMBER_KEY in item.metadata)
            for item in self.tasks.values()
        )

    def active_doing(self) -> str | None:
        """Return the active display phrase for the first ``in_progress`` task, if any."""
        for tid in sorted(self.tasks, key=_task_sort_key):
            item = self.tasks[tid]
            if item.status == "in_progress":
                return item.active_form or item.subject
        return None

    def format_line(self, item: TaskItem) -> str:
        """Format one task as a concise summary line highlighting readiness or open blockers."""
        parts = [f"#{item.id} [{item.status}] {item.subject}"]
        if item.status == "in_progress" and item.active_form and item.active_form != item.subject:
            parts.append(f"({item.active_form})")
        if item.owner:
            parts.append(f"[owner: {item.owner}]")
        if item.status != "completed":
            blockers = _open_blockers(self.tasks, item)
            if blockers:
                parts.append(f"[blocked by: {', '.join(f'#{bid}' for bid in blockers)}]")
            elif item.status == "pending":
                parts.append("[ready]")
        return " ".join(parts)

    def open_summary(self, *, max_tokens: int | None = None) -> list[str]:
        """Return bounded one-line summaries of open tasks for runtime context re-anchoring."""
        from utils.tokenize import count_tokens, truncate_to_tokens

        items = self.open_tasks()
        if not items:
            return []
        lines = [self.format_line(item) for item in items]
        if max_tokens is None or max_tokens <= 0:
            return lines

        def _fit_footer(remaining: int, budget: int) -> str | None:
            if budget <= 0 or remaining <= 0:
                return None
            full = (
                f"... (+{remaining} more open task"
                f"{'s' if remaining != 1 else ''}; use more_tools task_list to inspect)"
            )
            if count_tokens(full) <= budget:
                return full
            short = f"... (+{remaining} more)"
            if count_tokens(short) <= budget:
                return short
            clipped_footer = truncate_to_tokens(short, budget).strip()
            if clipped_footer and count_tokens(clipped_footer) <= budget:
                return clipped_footer
            return None

        kept: list[str] = []
        for index, line in enumerate(lines):
            remaining_after = len(lines) - index - 1
            candidate = [*kept, line]
            if remaining_after == 0:
                if count_tokens("\n".join(candidate)) <= max_tokens:
                    kept.append(line)
                    continue
            else:
                footer = _fit_footer(remaining_after, max_tokens)
                with_footer = [*candidate, footer] if footer is not None else candidate
                if count_tokens("\n".join(with_footer)) <= max_tokens:
                    kept.append(line)
                    continue

            if not kept:
                rem_after_first = len(lines) - 1
                footer = _fit_footer(rem_after_first, max_tokens) if rem_after_first > 0 else None
                footer_tokens = count_tokens("\n" + footer) if footer is not None else 0
                line_budget = max_tokens - footer_tokens
                if line_budget > 0:
                    clipped = truncate_to_tokens(line, line_budget)
                    while (
                        clipped
                        and count_tokens("\n".join([clipped, *([footer] if footer is not None else [])]))
                        > max_tokens
                    ):
                        line_budget -= 1
                        if line_budget <= 0:
                            clipped = ""
                            break
                        clipped = truncate_to_tokens(line, line_budget)
                    if clipped:
                        kept.append(clipped)
                        if footer is not None:
                            kept.append(footer)
                        break
                fallback_footer = _fit_footer(len(lines), max_tokens)
                if fallback_footer is not None:
                    kept.append(fallback_footer)
                break

            remaining = len(lines) - index
            footer = _fit_footer(remaining, max_tokens)
            if footer is not None:
                while kept and count_tokens("\n".join([*kept, footer])) > max_tokens:
                    kept.pop()
                    remaining += 1
                    footer = _fit_footer(remaining, max_tokens)
                    if footer is None:
                        break
                if footer is not None and count_tokens("\n".join([*kept, footer])) <= max_tokens:
                    kept.append(footer)
            break
        return kept

    def format_list(
        self,
        *,
        status: str | None = None,
        owner: str | None = None,
        include_completed: bool = True,
    ) -> str:
        """Render a filtered task list highlighting ready vs blocked tasks."""
        owner_filter = owner.strip() if isinstance(owner, str) and owner.strip() else None
        status_filter = status.strip() if isinstance(status, str) and status.strip() else None
        if status_filter is not None and status_filter not in TASK_STATUSES:
            raise ToolError(f"status must be one of: {', '.join(TASK_STATUSES)}")
        matched: list[TaskItem] = []
        for tid in sorted(self.tasks, key=_task_sort_key):
            item = self.tasks[tid]
            if not include_completed and item.status == "completed":
                continue
            if status_filter is not None and item.status != status_filter:
                continue
            if owner_filter is not None and item.owner != owner_filter:
                continue
            matched.append(item)
        if not matched:
            if status_filter or owner_filter or (not include_completed and self.tasks):
                return "(no matching tasks)"
            return "(no tasks)"
        return "\n".join(self.format_line(item) for item in matched)

    def format_get(self, task_id: str) -> str:
        """Render full task details including description, dependencies, owner, and metadata."""
        tid = task_id.strip()
        item = self.tasks.get(tid)
        if item is None:
            raise ToolError(f"task #{tid} not found")
        open_blockers = _open_blockers(self.tasks, item)
        lines = [
            f"Task #{item.id} [{item.status}]",
            f"Subject: {item.subject}",
        ]
        if item.active_form:
            lines.append(f"Active form: {item.active_form}")
        lines.append(f"Owner: {item.owner or '(unassigned)'}")
        lines.append(f"Blocks: {', '.join(f'#{b}' for b in item.blocks) if item.blocks else '(none)'}")
        lines.append(
            f"Blocked by: {', '.join(f'#{b}' for b in item.blocked_by) if item.blocked_by else '(none)'}"
        )
        if item.status != "completed":
            if open_blockers:
                lines.append(f"Open blockers: {', '.join(f'#{b}' for b in open_blockers)}")
            elif item.status == "pending":
                lines.append("State: ready (no open blockers)")
        lines.append(f"Description: {item.description or '(none)'}")
        if item.metadata:
            lines.append(
                "Metadata: " + json.dumps(item.metadata, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            )
        else:
            lines.append("Metadata: {}")
        return "\n".join(lines)


class TaskDagStore:
    """Atomic, file-locked persistent store for a session or shared team task DAG."""

    def __init__(
        self,
        path: Path | None,
        *,
        shared: bool = False,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.path: Path | None = Path(os.path.abspath(path)) if path is not None else None
        self.lock_path: Path | None = (
            self.path.with_name(f".{self.path.name}.lock") if self.path is not None else None
        )
        self.shared: bool = shared
        self._on_change = on_change
        # Separate operation lock for diskless stores so ``_locked`` never
        # contends with or re-enters ``_mem_lock`` (strict order: outer op/file
        # lock -> inner ``_mem_lock``).
        self._op_lock = threading.Lock()
        self._mem_lock = threading.Lock()
        self._state = TaskDagState()
        self._stamp: tuple[int, int] | None = None
        self._clear_epoch: int = 0
        self._pending_disk_clear: bool = False
        self._pending_board_epoch: int = 0
        self._min_board_epoch: int = 0
        self._reconcile_pending: bool = False

    def set_shared(self, shared: bool = True) -> None:
        """Switch board sharing mode (e.g. when a leader forms a team on its board)."""
        with self._mem_lock:
            self.shared = bool(shared)
            if self.shared:
                self._pending_disk_clear = False
                self._reconcile_pending = False

    def ensure_ready_for_shared(self) -> None:
        """Ensure any pending private-board clear or epoch reconciliation completes before sharing. Blocking.

        Raises ``ToolError`` if the board still has an unpersisted clear or pending
        reconciliation so callers never expose stale tasks to newly spawned teammates.
        """
        if self.path is None or self.shared:
            return
        with self._mem_lock:
            if self.shared:
                return
            needs_clear = self._pending_disk_clear
            reconcile_pending = self._reconcile_pending
            min_epoch = self._min_board_epoch
        if needs_clear:
            try:
                with self._locked(exclusive=True):
                    self._flush_pending_clear_unlocked()
            except (OSError, ToolError) as exc:
                raise ToolError(
                    f"cannot share task board until pending commission reset persists: {exc}"
                ) from exc
        elif reconcile_pending:
            self.reconcile_board_epoch(min_epoch)
        with self._mem_lock:
            if not self.shared and (self._pending_disk_clear or self._reconcile_pending):
                raise ToolError(
                    "cannot share task board until pending commission reset/reconciliation completes; retry shortly"
                )

    @contextmanager
    def _locked(self, *, exclusive: bool) -> Iterator[None]:
        if self.path is None or self.lock_path is None:
            with self._op_lock:
                yield
            return
        with _path_lock(self.lock_path):
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            with self.lock_path.open("a+b") as lock_file:
                with suppress(OSError):
                    os.chmod(self.lock_path, 0o600)
                _lock_file(lock_file, exclusive=exclusive)
                try:
                    yield
                finally:
                    _unlock_file(lock_file)

    def _file_stamp(self) -> tuple[int, int] | None:
        if self.path is None:
            return None
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            return None
        except OSError:
            return None

    def _check_not_symlink(self) -> None:
        if self.path is not None and os.path.islink(self.path):
            raise ToolError("task board file cannot be a symbolic link")

    def _read_disk_unlocked(self) -> tuple[TaskDagState, tuple[int, int] | None]:
        """Read and parse the task board on disk, returning ``(state, file_stamp)`` without publishing."""
        if self.path is None:
            with self._mem_lock:
                return self._state.clone(), None
        self._check_not_symlink()
        try:
            raw_text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return TaskDagState(), None
        except UnicodeDecodeError as exc:
            raise TaskStoreCorruptError(f"task board file is not valid UTF-8: {exc}") from exc
        except OSError as exc:
            raise ToolError(f"cannot read task board: {exc}") from exc
        stamp = self._file_stamp()
        if not raw_text.strip():
            return TaskDagState(), stamp
        try:
            payload = json.loads(raw_text)
            state = TaskDagState.from_json(payload)
        except (ValueError, TypeError) as exc:
            raise TaskStoreCorruptError(f"task board file is corrupt: {exc}") from exc
        return state, stamp

    def _publish_state_unlocked(self, state: TaskDagState, stamp: tuple[int, int] | None) -> None:
        """Publish cached state and its matching disk stamp atomically when no clear is pending."""
        with self._mem_lock:
            if not self._pending_disk_clear:
                self._state = state
                self._stamp = stamp

    def _write_disk_unlocked(
        self,
        state: TaskDagState,
        *,
        cleared_epoch: int | None = None,
        expected_clear_epoch: int | None = None,
    ) -> None:
        if expected_clear_epoch is not None and not self.shared:
            with self._mem_lock:
                if self._clear_epoch != expected_clear_epoch:
                    raise ToolAborted()
        stamp: tuple[int, int] | None = None
        if self.path is not None:
            from utils.file_utils import atomic_write_json

            self._check_not_symlink()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(self.path, state.to_json(), ensure_ascii=False, indent=2)
            stamp = self._file_stamp()
        with self._mem_lock:
            if cleared_epoch is not None:
                if self._clear_epoch == cleared_epoch:
                    self._pending_disk_clear = False
                    self._reconcile_pending = False
                    self._state = state
                    self._stamp = stamp
            elif not self._pending_disk_clear and (
                expected_clear_epoch is None or self._clear_epoch == expected_clear_epoch
            ):
                self._state = state
                self._stamp = stamp

    def _flush_pending_clear_unlocked(
        self,
        *,
        expected_epoch: int | None = None,
        abort_on_stale: bool = False,
    ) -> TaskDagState | None:
        """Apply any pending private-board clear to disk before reading or mutating.

        Caller must hold ``self._locked(exclusive=True)``. Returns the cleared
        ``TaskDagState`` if a clear was applied, or ``None`` if nothing was pending.
        """
        if self.path is None or self.shared:
            return None
        with self._mem_lock:
            if self.shared:
                return None
            if expected_epoch is not None and self._clear_epoch != expected_epoch:
                if abort_on_stale:
                    raise ToolAborted()
                return None
            if not self._pending_disk_clear:
                return None
            cleared_epoch = self._clear_epoch
            mem_highest = self._state.highest_id
            pending_board_epoch = max(self._pending_board_epoch, self._min_board_epoch)
        try:
            existing, _stamp = self._read_disk_unlocked()
            highest = max(existing.highest_id, mem_highest)
            disk_epoch = existing.board_epoch
        except (TaskStoreCorruptError, ToolError):
            highest = mem_highest
            disk_epoch = 0
        next_epoch = max(pending_board_epoch, disk_epoch + 1)
        cleared = TaskDagState(highest_id=highest, board_epoch=next_epoch)
        with self._mem_lock:
            if next_epoch > self._min_board_epoch:
                self._min_board_epoch = next_epoch
            if self._clear_epoch == cleared_epoch:
                self._pending_board_epoch = next_epoch
        self._write_disk_unlocked(
            cleared,
            cleared_epoch=cleared_epoch,
            expected_clear_epoch=cleared_epoch,
        )
        return cleared

    def _read_current_state(self) -> TaskDagState:
        """Return latest state under lock, flushing any pending clear or stale epoch before reading disk."""
        while True:
            with self._mem_lock:
                needs_clear = self._pending_disk_clear and not self.shared
                min_epoch = self._min_board_epoch
            if needs_clear:
                with self._locked(exclusive=True):
                    flushed = self._flush_pending_clear_unlocked()
                    if flushed is not None:
                        return flushed
            with self._locked(exclusive=False):
                with self._mem_lock:
                    if self._pending_disk_clear and not self.shared:
                        continue
                state, stamp = self._read_disk_unlocked()
                if not self.shared and min_epoch > 0 and state.board_epoch < min_epoch:
                    break
                with self._mem_lock:
                    if self._pending_disk_clear and not self.shared:
                        continue
                    if not self.shared and self._min_board_epoch > 0 and state.board_epoch < self._min_board_epoch:
                        min_epoch = self._min_board_epoch
                        break
                    self._state = state
                    self._stamp = stamp
                    if not self.shared:
                        if state.board_epoch > self._min_board_epoch:
                            self._min_board_epoch = state.board_epoch
                        if state.board_epoch >= self._min_board_epoch:
                            self._reconcile_pending = False
                return state
        # Disk held an older private-board epoch than required; reconcile under exclusive lock.
        self.reconcile_board_epoch(min_epoch)
        with self._mem_lock:
            return self._state.clone()

    def load(self) -> None:
        """Load state from disk on session startup, recovering gracefully from corruption."""
        if self.path is None:
            return
        try:
            self._read_current_state()
        except (TaskStoreCorruptError, ToolError, OSError) as exc:
            logger.warning("task board %s could not be loaded (%s); starting empty", self.path, exc)
            with self._mem_lock:
                self._state = TaskDagState()
                self._stamp = None

    def reload(self) -> None:
        """Reload the latest task board state from disk (safe on missing or corrupt files)."""
        self.load()

    def refresh_if_changed(self) -> bool:
        """Reload from disk only when the file's mtime/size stamp changed. Blocking."""
        if self.path is None:
            return False
        with self._mem_lock:
            needs_clear = self._pending_disk_clear and not self.shared
            reconcile_pending = self._reconcile_pending and not self.shared
            min_epoch = self._min_board_epoch
            known_stamp = self._stamp
        if needs_clear:
            try:
                with self._locked(exclusive=True):
                    self._flush_pending_clear_unlocked()
            except (OSError, ToolError) as exc:
                # Keep the cleared in-memory board and pending-clear guard so
                # stale disk tasks are never reloaded and explicit writes still
                # refuse to write over the stale file until clearing succeeds.
                logger.warning(
                    "flushing pending task board clear for %s failed (%s); keeping empty in-memory board",
                    self.path,
                    exc,
                )
            return False
        if reconcile_pending:
            before = self.snapshot().to_json()
            self.reconcile_board_epoch(min_epoch)
            return self.snapshot().to_json() != before
        current_stamp = self._file_stamp()
        if current_stamp == known_stamp:
            return False
        self.load()
        return True

    def board_epoch(self) -> int:
        """Return the current monotonic private-board commission epoch."""
        with self._mem_lock:
            return max(self._state.board_epoch, self._min_board_epoch)

    def clear_epoch(self) -> int:
        """Return the current private-board clear epoch."""
        with self._mem_lock:
            return self._clear_epoch

    def clear_in_memory(self, *, board_epoch: int | None = None) -> int:
        """Drop in-memory tasks immediately (for private commission reset) and return a clear epoch."""
        with self._mem_lock:
            self._clear_epoch += 1
            epoch = self._clear_epoch
            next_board_epoch = (
                max(0, int(board_epoch))
                if board_epoch is not None
                else max(self._state.board_epoch, self._min_board_epoch)
            )
            self._state = TaskDagState(highest_id=self._state.highest_id, board_epoch=next_board_epoch)
            self._stamp = None
            self._pending_board_epoch = next_board_epoch
            if next_board_epoch > self._min_board_epoch:
                self._min_board_epoch = next_board_epoch
            if self.path is not None and not self.shared:
                self._pending_disk_clear = True
                self._reconcile_pending = False
            return epoch

    def reconcile_board_epoch(self, expected_board_epoch: int) -> int:
        """Reconcile private-board ownership epoch directly against disk under exclusive lock. Blocking.

        - If disk epoch >= ``expected_board_epoch``, keeps disk tasks (protecting valid
          newer-commission tasks if a transcript marker write was lost) and returns the disk epoch.
        - If disk epoch < ``expected_board_epoch``, hides stale tasks immediately, arms the
          pending-clear guard, and clears stale old-commission tasks on disk to
          ``expected_board_epoch``.
        - If reading disk fails transiently, hides any cached tasks older than
          ``expected_board_epoch`` and keeps deferred reconciliation armed without wiping disk.
        """
        target_epoch = max(0, int(expected_board_epoch))
        if self.shared:
            return target_epoch
        with self._mem_lock:
            if self.shared:
                return target_epoch
            if target_epoch > self._min_board_epoch:
                self._min_board_epoch = target_epoch
            if self.path is None:
                if self._state.board_epoch < target_epoch:
                    self._state = TaskDagState(highest_id=self._state.highest_id, board_epoch=target_epoch)
                return max(self._state.board_epoch, target_epoch)
        try:
            with self._locked(exclusive=True):
                with self._mem_lock:
                    if self.shared:
                        return target_epoch
                    observed_clear_epoch = self._clear_epoch
                    already_pending_clear = self._pending_disk_clear
                    pending_board_epoch = self._pending_board_epoch
                try:
                    existing, stamp = self._read_disk_unlocked()
                except TaskStoreCorruptError:
                    existing, stamp = TaskDagState(), None
                if target_epoch == 0 or existing.board_epoch >= target_epoch:
                    with self._mem_lock:
                        if existing.board_epoch < self._min_board_epoch:
                            # Another reconciliation advanced the floor above this disk epoch:
                            # keep deferred reconciliation armed and stale cache hidden without
                            # publishing lower-epoch disk state or blindly wiping disk.
                            self._reconcile_pending = True
                            if self._state.board_epoch < self._min_board_epoch:
                                highest = max(existing.highest_id, self._state.highest_id)
                                self._state = TaskDagState(highest_id=highest, board_epoch=self._min_board_epoch)
                                self._stamp = None
                            return self._min_board_epoch
                        resolved = max(existing.board_epoch, target_epoch)
                        if resolved > self._min_board_epoch:
                            self._min_board_epoch = resolved
                        if self._clear_epoch == observed_clear_epoch and not self._pending_disk_clear:
                            self._state = existing
                            self._stamp = stamp
                            self._reconcile_pending = False
                    return resolved
                with self._mem_lock:
                    if self._clear_epoch != observed_clear_epoch or (
                        already_pending_clear and self._pending_disk_clear and pending_board_epoch >= target_epoch
                    ):
                        return max(self._pending_board_epoch, target_epoch)
                    self._clear_epoch += 1
                    cleared_epoch = self._clear_epoch
                    highest = max(existing.highest_id, self._state.highest_id)
                    # Hide known-stale cached tasks and arm pending-clear before disk write
                    # so a failed write never exposes the previous commission's tasks.
                    self._state = TaskDagState(highest_id=highest, board_epoch=target_epoch)
                    self._stamp = None
                    self._pending_board_epoch = target_epoch
                    self._pending_disk_clear = True
                    self._reconcile_pending = False
                cleared = TaskDagState(highest_id=highest, board_epoch=target_epoch)
                self._write_disk_unlocked(
                    cleared,
                    cleared_epoch=cleared_epoch,
                    expected_clear_epoch=cleared_epoch,
                )
                return target_epoch
        except (OSError, ToolError) as exc:
            with self._mem_lock:
                if not self.shared and not self._pending_disk_clear:
                    # Keep verification pending across refresh_if_changed() regardless of file
                    # stamp, and hide any cached board known to be older than target_epoch.
                    self._reconcile_pending = True
                    if self._state.board_epoch < target_epoch:
                        self._state = TaskDagState(highest_id=self._state.highest_id, board_epoch=target_epoch)
                        self._stamp = None
            logger.warning(
                "reconciling task board epoch for %s failed (%s); hiding stale cache until verification succeeds",
                self.path,
                exc,
            )
            return target_epoch

    def persist_clear(self, epoch: int) -> None:
        """Persist an earlier ``clear_in_memory`` to disk if still pending. Blocking."""
        if self.path is None or self.shared:
            return
        with self._locked(exclusive=True):
            self._flush_pending_clear_unlocked(expected_epoch=epoch)

    def clear(self) -> None:
        """Clear all tasks while preserving the monotonic ``highest_id`` watermark. Blocking."""
        with self._locked(exclusive=True):
            with self._mem_lock:
                self._clear_epoch += 1
                cleared_epoch = self._clear_epoch
                mem_highest = self._state.highest_id
            try:
                existing, _stamp = self._read_disk_unlocked()
                highest = max(existing.highest_id, mem_highest)
            except (TaskStoreCorruptError, ToolError):
                highest = mem_highest
            self._write_disk_unlocked(TaskDagState(highest_id=highest), cleared_epoch=cleared_epoch)
        if self._on_change is not None:
            self._on_change()

    # -- read helpers (non-blocking from cached state) ------------------------

    def snapshot(self) -> TaskDagState:
        """Return a defensive snapshot of cached in-memory state without touching disk."""
        with self._mem_lock:
            return self._state.clone()

    def open_tasks(self) -> list[TaskItem]:
        with self._mem_lock:
            return self._state.open_tasks()

    def has_open_tasks(self, *, skip_host_kept: bool = False) -> bool:
        with self._mem_lock:
            return self._state.has_open_tasks(skip_host_kept=skip_host_kept)

    def open_summary(self, *, max_tokens: int | None = None) -> list[str]:
        with self._mem_lock:
            return self._state.open_summary(max_tokens=max_tokens)

    def active_doing(self) -> str | None:
        with self._mem_lock:
            return self._state.active_doing()

    # -- locked disk-backed operations ----------------------------------------

    def create(
        self,
        *,
        subject: str,
        description: str = "",
        active_form: str = "",
        blocks: Sequence[object] = (),
        blocked_by: Sequence[object] = (),
        owner: str = "",
        metadata: Mapping[str, Any] | None = None,
        actor: str | None = None,
        expected_clear_epoch: int | None = None,
        status: str = "pending",
    ) -> TaskItem:
        """Create a task with monotonic ID, bidirectional links, and cycle detection. Blocking.

        ``status`` is for the host, which puts a part a member is already at on the board
        in one write (``nekopower/host/team_board.py``); the tool always creates pending.
        """
        from config.nekopower_settings import TASK_DAG_MAX_TASKS

        clean_subject = subject.strip()
        if not clean_subject:
            raise ToolError("subject must be a non-empty string")
        if status not in TASK_STATUSES:
            raise ToolError(f"status must be one of: {', '.join(TASK_STATUSES)}")
        clean_desc = str(description or "")
        clean_active = str(active_form or "").strip()
        clean_owner = str(owner or "").strip()
        if actor is not None and clean_owner not in ("", actor):
            raise ToolError(
                f'shared task board restriction: you ("{actor}") may only leave owner empty or assign it to yourself'
            )
        block_ids = _dedupe_ids(blocks, field_name="blocks")
        blocked_by_ids = _dedupe_ids(blocked_by, field_name="blocked_by")
        raw_meta = _validate_metadata(metadata) if metadata is not None else {}
        clean_meta = {k: v for k, v in raw_meta.items() if v is not None}

        with self._locked(exclusive=True):
            if expected_clear_epoch is not None and not self.shared:
                with self._mem_lock:
                    if self._clear_epoch != expected_clear_epoch:
                        raise ToolAborted()
            flushed = self._flush_pending_clear_unlocked(
                expected_epoch=expected_clear_epoch,
                abort_on_stale=expected_clear_epoch is not None,
            )
            if flushed is not None:
                state = flushed
            else:
                state, read_stamp = self._read_disk_unlocked()
                with self._mem_lock:
                    min_epoch = self._min_board_epoch
                if not self.shared and min_epoch > 0 and state.board_epoch < min_epoch:
                    state = TaskDagState(highest_id=state.highest_id, board_epoch=min_epoch)
                else:
                    self._publish_state_unlocked(state, read_stamp)
            if len(state.tasks) >= TASK_DAG_MAX_TASKS:
                raise ToolError(
                    f"task board already has {len(state.tasks)} tasks (limit {TASK_DAG_MAX_TASKS}); "
                    "delete obsolete tasks before creating more"
                )
            for ref in (*block_ids, *blocked_by_ids):
                if ref not in state.tasks:
                    raise ToolError(f"referenced task #{ref} does not exist")
            if actor is not None:
                for ref in block_ids:
                    other = state.tasks[ref]
                    if other.owner and other.owner != actor:
                        raise ToolError(
                            f'task #{ref} is owned by "{other.owner}"; you ("{actor}") may not block '
                            "another member's task"
                        )
            overlap = set(block_ids) & set(blocked_by_ids)
            if overlap:
                bad = sorted(overlap, key=_task_sort_key)[0]
                raise ToolError(f"dependency cycle detected: new task cannot both block and be blocked by #{bad}")

            candidate = state.clone()
            candidate.highest_id += 1
            new_id = str(candidate.highest_id)
            item = TaskItem(
                id=new_id,
                subject=clean_subject,
                description=clean_desc,
                active_form=clean_active,
                status=status,
                owner=clean_owner,
                blocks=list(block_ids),
                blocked_by=list(blocked_by_ids),
                metadata=clean_meta,
            )
            candidate.tasks[new_id] = item
            for target in block_ids:
                candidate.tasks[target].blocked_by.append(new_id)
            for blocker in blocked_by_ids:
                candidate.tasks[blocker].blocks.append(new_id)
            _normalize_graph(candidate.tasks)

            cycle = _find_cycle(candidate.tasks)
            if cycle is not None:
                chain = " -> ".join(f"#{node}" for node in cycle)
                raise ToolError(f"dependency cycle detected: {chain}")

            self._write_disk_unlocked(candidate, expected_clear_epoch=expected_clear_epoch)
            created = copy.deepcopy(candidate.tasks[new_id])
        if self._on_change is not None:
            self._on_change()
        return created

    def update(
        self,
        *,
        task_id: str,
        status: str | None = None,
        subject: str | None = None,
        description: str | None = None,
        active_form: str | None = None,
        owner: str | None = None,
        add_blocks: Sequence[object] = (),
        add_blocked_by: Sequence[object] = (),
        remove_blocks: Sequence[object] = (),
        remove_blocked_by: Sequence[object] = (),
        metadata: Mapping[str, Any] | None = None,
        actor: str | None = None,
        expected_clear_epoch: int | None = None,
    ) -> tuple[TaskItem, list[str]]:
        """Partially update or delete one task with cycle checks and owner enforcement. Blocking.

        Returns ``(item, newly_unblocked_ids)``. For ``status="deleted"``,
        ``item`` is the deleted task snapshot with ``status="deleted"``.
        """
        tid = task_id.strip()
        if not tid:
            raise ToolError("task_id must be a non-empty string")
        has_change = any(
            [
                status is not None,
                subject is not None,
                description is not None,
                active_form is not None,
                owner is not None,
                bool(add_blocks),
                bool(add_blocked_by),
                bool(remove_blocks),
                bool(remove_blocked_by),
                metadata is not None,
            ]
        )
        if not has_change:
            raise ToolError("task_update requires at least one field to update")

        if status is not None and status not in TASK_UPDATE_STATUSES:
            raise ToolError(f"status must be one of: {', '.join(TASK_UPDATE_STATUSES)}")
        clean_subject: str | None = None
        if subject is not None:
            clean_subject = subject.strip()
            if not clean_subject:
                raise ToolError("subject must be a non-empty string")
        clean_owner: str | None = None
        if owner is not None:
            clean_owner = owner.strip()
            if actor is not None and clean_owner not in ("", actor):
                raise ToolError(
                    f'shared task board restriction: you ("{actor}") may only claim tasks for yourself or clear owner'
                )
        add_b = _dedupe_ids(add_blocks, field_name="add_blocks")
        add_bb = _dedupe_ids(add_blocked_by, field_name="add_blocked_by")
        rem_b = _dedupe_ids(remove_blocks, field_name="remove_blocks")
        rem_bb = _dedupe_ids(remove_blocked_by, field_name="remove_blocked_by")
        clean_meta = _validate_metadata(metadata) if metadata is not None else None

        with self._locked(exclusive=True):
            if expected_clear_epoch is not None and not self.shared:
                with self._mem_lock:
                    if self._clear_epoch != expected_clear_epoch:
                        raise ToolAborted()
            flushed = self._flush_pending_clear_unlocked(
                expected_epoch=expected_clear_epoch,
                abort_on_stale=expected_clear_epoch is not None,
            )
            if flushed is not None:
                state = flushed
            else:
                state, read_stamp = self._read_disk_unlocked()
                with self._mem_lock:
                    min_epoch = self._min_board_epoch
                if not self.shared and min_epoch > 0 and state.board_epoch < min_epoch:
                    state = TaskDagState(highest_id=state.highest_id, board_epoch=min_epoch)
                else:
                    self._publish_state_unlocked(state, read_stamp)
            existing = state.tasks.get(tid)
            if existing is None:
                raise ToolError(f"task #{tid} not found")
            if actor is not None and existing.owner and existing.owner != actor:
                raise ToolError(
                    f'task #{tid} is owned by "{existing.owner}"; you ("{actor}") may only claim unassigned tasks '
                    "or update your own tasks"
                )

            previously_blocked = {
                other_id
                for other_id, other in state.tasks.items()
                if other_id != tid and other.status == "pending" and bool(_open_blockers(state.tasks, other))
            }
            candidate = state.clone()
            target = candidate.tasks[tid]

            if status == "deleted":
                if actor is not None:
                    for other in candidate.tasks.values():
                        if other.id != tid and tid in other.blocked_by and other.owner and other.owner != actor:
                            raise ToolError(
                                f'task #{other.id} is owned by "{other.owner}" and blocked by #{tid}; '
                                f'you ("{actor}") may not delete a task blocking another member\'s task'
                            )
                deleted = copy.deepcopy(target)
                deleted.status = "deleted"
                del candidate.tasks[tid]
                for other in candidate.tasks.values():
                    if tid in other.blocks:
                        other.blocks = [x for x in other.blocks if x != tid]
                    if tid in other.blocked_by:
                        other.blocked_by = [x for x in other.blocked_by if x != tid]
                _normalize_graph(candidate.tasks)
                newly_unblocked = [
                    other_id
                    for other_id in sorted(previously_blocked, key=_task_sort_key)
                    if (other := candidate.tasks.get(other_id)) is not None
                    and other.status == "pending"
                    and not _open_blockers(candidate.tasks, other)
                ]
                self._write_disk_unlocked(candidate, expected_clear_epoch=expected_clear_epoch)
                result_item = deleted
            else:
                if clean_subject is not None:
                    target.subject = clean_subject
                if description is not None:
                    target.description = str(description)
                if active_form is not None:
                    target.active_form = str(active_form).strip()
                if clean_owner is not None:
                    target.owner = clean_owner
                elif actor is not None and status == "in_progress" and not target.owner:
                    target.owner = actor
                if status is not None:
                    target.status = status

                for ref in (*add_b, *add_bb):
                    if ref == tid:
                        raise ToolError(f"dependency cycle detected: task #{tid} cannot depend on itself")
                    if ref not in candidate.tasks:
                        raise ToolError(f"referenced task #{ref} does not exist")
                if actor is not None:
                    for ref in (*rem_b, *rem_bb, *add_b, *add_bb):
                        other = candidate.tasks.get(ref)
                        if other is not None and other.owner and other.owner != actor:
                            raise ToolError(
                                f'task #{ref} is owned by "{other.owner}"; you ("{actor}") may not modify '
                                "dependency edges on another member's task"
                            )

                for ref in rem_b:
                    if ref in target.blocks:
                        target.blocks.remove(ref)
                    if ref in candidate.tasks and tid in candidate.tasks[ref].blocked_by:
                        candidate.tasks[ref].blocked_by.remove(tid)
                for ref in rem_bb:
                    if ref in target.blocked_by:
                        target.blocked_by.remove(ref)
                    if ref in candidate.tasks and tid in candidate.tasks[ref].blocks:
                        candidate.tasks[ref].blocks.remove(tid)

                for ref in add_b:
                    target.blocks.append(ref)
                    candidate.tasks[ref].blocked_by.append(tid)
                for ref in add_bb:
                    target.blocked_by.append(ref)
                    candidate.tasks[ref].blocks.append(tid)

                if clean_meta is not None:
                    for key, value in clean_meta.items():
                        if value is None:
                            target.metadata.pop(key, None)
                        else:
                            target.metadata[key] = value

                _normalize_graph(candidate.tasks)
                cycle = _find_cycle(candidate.tasks)
                if cycle is not None:
                    chain = " -> ".join(f"#{node}" for node in cycle)
                    raise ToolError(f"dependency cycle detected: {chain}")

                newly_unblocked = [
                    other_id
                    for other_id in sorted(previously_blocked, key=_task_sort_key)
                    if (other := candidate.tasks.get(other_id)) is not None
                    and other.status == "pending"
                    and not _open_blockers(candidate.tasks, other)
                ]

                self._write_disk_unlocked(candidate, expected_clear_epoch=expected_clear_epoch)
                result_item = copy.deepcopy(candidate.tasks[tid])

        if self._on_change is not None:
            self._on_change()
        return result_item, newly_unblocked

    def list_tasks(
        self,
        *,
        status: str | None = None,
        owner: str | None = None,
        include_completed: bool = True,
    ) -> str:
        """Reload latest tasks under lock and return formatted summary. Blocking."""
        state = self._read_current_state()
        return state.format_list(status=status, owner=owner, include_completed=include_completed)

    def get_task(self, task_id: str) -> str:
        """Reload latest tasks under lock and return full details for one task. Blocking."""
        state = self._read_current_state()
        return state.format_get(task_id)


def _resolve_store(ctx: ToolContext) -> TaskDagStore:
    if ctx.tasks is not None:
        return ctx.tasks
    if ctx.task_board_path is not None:
        store = TaskDagStore(ctx.task_board_path, shared=True)
    elif ctx.session_dir is not None:
        store = TaskDagStore(ctx.session_dir / TASKS_FILENAME, shared=False)
    else:
        store = TaskDagStore(None, shared=False)
    ctx.tasks = store
    return store


def _resolve_actor(ctx: ToolContext) -> str | None:
    """Return the restricted actor name for non-top-level workers on a shared board, else None."""
    if ctx.top_level:
        return None
    if ctx.task_owner and ctx.task_owner.strip():
        return ctx.task_owner.strip()
    return ctx.session_id


def build_task_tools(ctx: ToolContext) -> list[AgentTool]:
    """Build the four task DAG tools reached through ``more_tools`` (group ``tasks``)."""
    from config.prompts.prompts_nekopower_tools import ON_DEMAND_GROUPS

    schemas = {name: {"name": name, **schema} for name, schema in ON_DEMAND_GROUPS["tasks"]["tools"].items()}
    store = _resolve_store(ctx)
    actor = _resolve_actor(ctx)

    async def task_create(args: dict[str, Any], call: ToolCallInfo) -> str:
        del call
        epoch = store.clear_epoch()
        created = await asyncio.to_thread(
            store.create,
            subject=str(args["subject"]),
            description=str(args.get("description") or ""),
            active_form=str(args.get("active_form") or ""),
            blocks=args.get("blocks") or (),
            blocked_by=args.get("blocked_by") or (),
            owner=str(args.get("owner") or ""),
            metadata=args.get("metadata"),
            actor=actor,
            expected_clear_epoch=epoch,
        )
        line = store.snapshot().format_line(created)
        return f"Created task {line}"

    async def task_update(args: dict[str, Any], call: ToolCallInfo) -> str:
        del call
        epoch = store.clear_epoch()
        updated, unblocked = await asyncio.to_thread(
            store.update,
            task_id=str(args["task_id"]),
            status=str(args["status"]) if args.get("status") is not None else None,
            subject=str(args["subject"]) if args.get("subject") is not None else None,
            description=str(args["description"]) if args.get("description") is not None else None,
            active_form=str(args["active_form"]) if args.get("active_form") is not None else None,
            owner=str(args["owner"]) if args.get("owner") is not None else None,
            add_blocks=args.get("add_blocks") or (),
            add_blocked_by=args.get("add_blocked_by") or (),
            remove_blocks=args.get("remove_blocks") or (),
            remove_blocked_by=args.get("remove_blocked_by") or (),
            metadata=args.get("metadata"),
            actor=actor,
            expected_clear_epoch=epoch,
        )
        if updated.status == "deleted":
            if unblocked:
                return (
                    f"Deleted task #{updated.id}: {updated.subject}. "
                    f"Unblocked: {', '.join(f'#{tid}' for tid in unblocked)}"
                )
            return f"Deleted task #{updated.id}: {updated.subject}"
        line = store.snapshot().format_line(updated)
        if unblocked:
            return f"Updated task {line}. Unblocked: {', '.join(f'#{tid}' for tid in unblocked)}"
        return f"Updated task {line}"

    async def task_list(args: dict[str, Any], call: ToolCallInfo) -> str:
        del call
        return await asyncio.to_thread(
            store.list_tasks,
            status=str(args["status"]) if args.get("status") is not None else None,
            owner=str(args["owner"]) if args.get("owner") is not None else None,
            include_completed=True if args.get("include_completed") is None else bool(args["include_completed"]),
        )

    async def task_get(args: dict[str, Any], call: ToolCallInfo) -> str:
        del call
        return await asyncio.to_thread(store.get_task, str(args["task_id"]))

    return [
        define_tool(schemas["task_create"], task_create),
        define_tool(schemas["task_update"], task_update),
        define_tool(schemas["task_list"], task_list),
        define_tool(schemas["task_get"], task_get),
    ]
