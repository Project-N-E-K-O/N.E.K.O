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

"""Low-level file, index, rule, and state I/O mixin for ``TaskAgentSpace``.

Method-only mixin: every instance attribute is initialized in
``TaskAgentSpace.__init__`` (``nekopower.host.space.manager``).
"""

from __future__ import annotations

import asyncio
import json
import math
import time

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any
from nekopower.host.paths import (
    DEFAULT_PROJECT,
    DEFAULT_STRAY_TOPIC,
    SpacePaths,
    is_stray_scope,
    normalize_topic_slug,
    parse_stray_topic,
    safe_segment,
    stray_scope,
)

from .models import logger, T, _STATE_FILE_VERSION, _WRITE_ATTEMPTS, SpaceError, _NotAsWritten, _WorkdirClearing
from .markdown import (
    _digest,
    _listed,
    _one_line,
    _parse_document,
    _plain_lines,
    _points_at,
    _text_mark,
    _with_line_first,
    _lines_as_text,
    _index_marks,
    _index_line,
)

# Late-binding read point for symbols that tests rebind on
# ``nekopower.host.space`` via ``monkeypatch.setattr`` / ``patch``. Do NOT
# from-import those names here: a from-import snapshots the value at
# import time and the facade patch would silently miss this module.
from nekopower.host import space as _space_facade


class _BeforeWriteError(Exception):
    """Sentinel wrapping an authorization/pre-write check error raised under the space lock."""

    def __init__(self, inner: BaseException) -> None:
        super().__init__(str(inner))
        self.inner = inner


class StorageMixin:
    """Low-level locking, file I/O, index manipulation, rules, and upkeep state methods."""

    # -- plumbing ---------------------------------------------------------

    def _paths(self) -> SpacePaths:
        return self._paths_source()

    async def _read(self, work: Callable[..., T], *args: Any) -> T:
        return await asyncio.to_thread(work, *args)

    async def _write(
        self, work: Callable[..., T], *args: Any, before_write: Callable[[], None] | None = None
    ) -> T:
        """Run blocking work that changes files, one piece at a time.

        A caller that is cancelled still waits for the work, so the lock is
        not given to the next writer while this one is half done.
        """
        from utils.asyncio_executor import to_thread_through_cancellation

        if self._lock is None:
            self._lock = asyncio.Lock()
        while True:
            try:
                async with self._lock:
                    if before_write is not None:
                        try:
                            before_write()
                        except BaseException as exc:
                            raise _BeforeWriteError(exc) from exc
                    return await to_thread_through_cancellation(work, *args)
            except _WorkdirClearing as blocked:
                wait = getattr(self, "_wait_workdir_clear", None)
                if wait is None:
                    raise
                await wait(blocked.workdir)

    async def _write_judged(
        self, work: Callable[[bool], T], *, before_write: Callable[[], None] | None = None
    ) -> T:
        """Run blocking work that judges notes, told whether files outside the working directories may be looked at.

        Like ``_write``. Whether they may is asked once its turn has
        come, not before: the user can change that setting while a write
        waits for the ones before it, and what they took back is not
        used.
        """
        from utils.asyncio_executor import to_thread_through_cancellation

        if self._lock is None:
            self._lock = asyncio.Lock()
        while True:
            try:
                async with self._lock:
                    allowed = await self._outside_allowed()
                    if before_write is not None:
                        try:
                            before_write()
                        except BaseException as exc:
                            raise _BeforeWriteError(exc) from exc
                    return await to_thread_through_cancellation(work, allowed)
            except _WorkdirClearing as blocked:
                wait = getattr(self, "_wait_workdir_clear", None)
                if wait is None:
                    raise
                await wait(blocked.workdir)

    async def _outside_allowed(self) -> bool:
        """Whether the user lets task agents read outside the working directories without being asked.

        Asked every time it matters, so that it goes by the setting as it
        is at that moment: a file out there counts as what an entry rests
        on, and is looked at, only while a task agent may read it unasked.
        False when nobody can say.
        """
        if self._outside_readable is None:
            return False
        try:
            return bool(await self._outside_readable())
        except Exception:  # noqa: BLE001 - not knowing is not being allowed
            logger.warning("whether task agents may read outside the working directory could not be told", exc_info=True)
            return False

    @staticmethod
    def _read_text(path: Path) -> str | None:
        """Return a file's text; None when it is not there or cannot be read."""
        try:
            return path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError) as exc:
            logger.warning("a file of the task agent space cannot be read (%s)", type(exc).__name__)
            return None

    @staticmethod
    def _text_to_change(path: Path) -> str:
        """Return the text of a file that is about to be changed; empty when there is no file.

        Raises OSError when the file is there and cannot be read (held open
        by another program, not text): taken for empty, it would be written
        over with the little that is being added.
        """
        try:
            return path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
        except FileNotFoundError:
            return ""
        except UnicodeError as exc:
            raise OSError(f"{path.name} is not text this can read; it is left as it is") from exc

    @staticmethod
    def _put_text(path: Path, text: str) -> bool:
        """Replace a file atomically and check that what is there is what was written.

        On Windows a file held open by another program (an editor, a virus
        scanner) refuses to be replaced for a moment: tried again a few times.

        Returns whether it was looked at afterwards. A file that was
        replaced and cannot be read for a while (a virus scanner looks at
        every new file) is written all the same: that says nothing against
        what it holds, and it is not said to have failed. Raises
        ``_NotAsWritten`` when it holds something else.
        """
        from utils.file_utils import atomic_write_text

        # Written in text mode, which makes the line ends the platform's own.
        text = _plain_lines(text)
        last: Exception | None = None
        for attempt in range(_WRITE_ATTEMPTS):
            try:
                atomic_write_text(path, text)
            except OSError as exc:
                last = exc
                time.sleep(_space_facade._WRITE_RETRY_SECONDS * (attempt + 1))
                continue
            # Replaced. From here on it is only looked at, never written
            # again: what it holds now may be what the user saved a moment
            # after, and writing the same text once more would put that out.
            for look in range(_WRITE_ATTEMPTS):
                try:
                    there = path.read_text(encoding="utf-8")
                except UnicodeError as exc:
                    # Not text: not what was written.
                    raise _NotAsWritten(f"{path.name} does not hold what was written") from exc
                except OSError as exc:
                    last = exc
                    time.sleep(_space_facade._WRITE_RETRY_SECONDS * (look + 1))
                    continue
                if there == text:
                    return True
                raise _NotAsWritten(f"{path.name} does not hold what was written")
            logger.warning(
                "a file of the task agent space could not be read back after it was written (%s)",
                type(last).__name__,
            )
            return False
        raise last if last is not None else OSError("the file could not be written")

    @staticmethod
    def _signature(path: Path) -> tuple[int, int] | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        return stat.st_mtime_ns, stat.st_size

    def _edit_text(
        self, path: Path, change: Callable[[str], str], wrote: Callable[[str], None] | None = None
    ) -> bool:
        """Change a text file by a function of its text. Returns whether it changed.

        Read, changed and written back; when the file was written by someone
        else in between (the user saving it in an editor), it is read again,
        so their change is not written over. So it is when the file holds
        something else right after it was replaced: the change is made
        again to what is there then. A file that could not be looked at
        after it was replaced is read once more, see ``_holds``. ``wrote``
        is told each text that was written, of the tries that were.
        """
        written = False
        for _attempt in range(_WRITE_ATTEMPTS):
            before = self._signature(path)
            text = self._text_to_change(path)
            changed = change(text)
            if changed == text:
                # Nothing to change, or it holds the change already.
                return written
            if self._signature(path) != before:
                continue
            try:
                seen = self._put_text(path, changed)
            except _NotAsWritten:
                # Something else was saved right after it.
                written = True
                if wrote is not None:
                    wrote(changed)
                continue
            if wrote is not None:
                wrote(changed)
            # Told right here, whichever try this was: the last one too is
            # written when it was replaced and nothing says otherwise.
            if seen or self._holds(path, changed):
                return True
            # Something else was saved while it could not be looked at.
            written = True
        raise OSError(f"{path.name} kept changing while it was being written")

    def _holds(self, path: Path, text: str) -> bool:
        """Whether a file that was replaced and could not be looked at holds ``text``, as far as can be told.

        Read once more. When it holds what was written, the change is in
        it and is not made a second time: not every change is one that
        leaves alone a text that has it already. One that still cannot be
        read (held by another program) is taken to hold it. So is one that
        is gone: it was taken away after it was written, and making the
        change again to an empty file would bring back a piece of what was
        removed. One that is not text does not hold it: something else was
        saved over it.
        """
        try:
            there = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
        except UnicodeError:
            return False
        except OSError:
            return True
        return there == _plain_lines(text)

    # -- the index --------------------------------------------------------

    def _index_add(self, index: Path, line: str, target: str) -> str | None:
        """Add a line to an index unless one already points at ``target``. Returns the added line, or None."""
        marks = _index_marks(target)

        def change(text: str) -> str:
            lines = text.split("\n") if text else []
            if any(_points_at(item, marks) for item in lines):
                return text
            return _lines_as_text(_with_line_first(lines, line))

        return line if self._edit_text(index, change) else None

    def _index_swap(self, index: Path, old: str, line: str, new: str, *, below: bool = False) -> None:
        """Put ``line``, which points at ``new``, in the place of the line that points at ``old``: in one write.

        Taking the one out and adding the other in two writes could stop
        between them, with neither line there. Without a line that points
        at ``old`` the new one is added like any other; when one points at
        ``new`` already, the old one is only taken out.

        With ``below``, ``old`` is a directory, written with the ``/`` it
        ends in, and the line to go is the one that points at anything in it.
        """
        gone = (f"]({old}", f"](<{old}") if below else _index_marks(old)
        there = _index_marks(new)

        def change(text: str) -> str:
            lines = text.split("\n") if text else []
            placed = any(_points_at(item, there) for item in lines)
            kept: list[str] = []
            for item in lines:
                if not _points_at(item, gone):
                    kept.append(item)
                elif not placed:
                    kept.append(line)
                    placed = True
            return _lines_as_text(kept if placed else _with_line_first(kept, line))

        self._edit_text(index, change)

    def _index_put_back(self, index: Path, line: str, target: str, position: int) -> None:
        """Put a line that was taken out of an index back where it was, unless one points at ``target`` again.

        Where it was, not first: the first lines of an index are the newest
        entries, and an index too long for a task agent's instructions is
        cut at its other end.
        """
        marks = _index_marks(target)

        def change(text: str) -> str:
            lines = text.split("\n") if text else []
            if any(_points_at(item, marks) for item in lines):
                return text
            lines.insert(min(max(position, 0), len(lines)), line)
            return _lines_as_text(lines)

        self._edit_text(index, change)

    def _index_set(self, index: Path, line: str, target: str) -> None:
        """Put a line into an index in place of the one that points at ``target``, or first."""
        marks = _index_marks(target)

        def change(text: str) -> str:
            lines = text.split("\n") if text else []
            for number, item in enumerate(lines):
                if _points_at(item, marks):
                    lines[number] = line
                    return "\n".join(lines)
            return text

        if not self._edit_text(index, change):
            self._index_add(index, line, target)

    def _index_retitle(self, index: Path, target: str, title: str, description: str) -> tuple[str, str] | None:
        """Have the line of an index that points at ``target`` call it ``title``; the rest stays. Returns it as it was and is.

        What follows the link may have been reworded by the user, and is
        theirs. Without such a line none is added (the user may have taken
        it out), and None is returned.
        """
        marks = _index_marks(target)
        plain = _one_line(title).replace("[", "(").replace("]", ")")
        # Of each text a try made, the line it replaced and the line it put.
        tried: dict[str, tuple[str, str]] = {}
        swapped: list[tuple[str, str]] = []

        def change(text: str) -> str:
            lines = text.split("\n") if text else []
            for number, item in enumerate(lines):
                if _points_at(item, marks):
                    link = item.find("](")
                    opening = item.rfind("[", 0, link)
                    if opening < 0:
                        lines[number] = _index_line(title, target, description)
                    else:
                        lines[number] = item[: opening + 1] + plain + item[link:]
                    result = "\n".join(lines)
                    tried[result] = (item, lines[number])
                    return result
            return text

        # Only tries that were written count, and of them the last: what it
        # replaced is the line as it was last saved by anyone else.
        self._edit_text(index, change, wrote=lambda text: swapped.append(tried[text]))
        return swapped[-1] if swapped else None

    def _index_reline(self, index: Path, was: str, now: str) -> None:
        """Put ``now`` in the place of a line of an index that is ``was`` to the letter; one that says anything else stays."""

        def change(text: str) -> str:
            lines = text.split("\n") if text else []
            return "\n".join(now if item == was else item for item in lines)

        self._edit_text(index, change)

    @staticmethod
    def _index_line_in(text: str, target: str) -> str | None:
        """Return the line of an index's text that points at ``target``, as it is written there, or None."""
        marks = _index_marks(target)
        return next((item for item in text.split("\n") if _points_at(item, marks)), None)

    def _index_remove(
        self, index: Path, target: str, *, told: bool = False, expected_line: str | None = None
    ) -> str | None:
        """Take the lines that point at ``target`` out of an index. Returns the first, as it was when it was taken out, or None.

        Told only when ``told`` is given. As it was in the text the last
        write that took it out was made from: a line the user reworded
        meanwhile is returned as they worded it. When ``expected_line`` is
        given, only lines matching it verbatim are removed so concurrent user
        edits are preserved.
        """
        marks = _index_marks(target)
        # Of each text a try made, the line it took out.
        tried: dict[str, str] = {}
        removed: list[str] = []

        def _matches(item: str) -> bool:
            return _points_at(item, marks) and (expected_line is None or item == expected_line)

        def change(text: str) -> str:
            if not text:
                return text
            lines = text.split("\n")
            gone = [item for item in lines if _matches(item)]
            if not gone:
                return text
            result = "\n".join(item for item in lines if not _matches(item))
            tried[result] = gone[0]
            return result

        if not index.exists():
            return None
        if told:
            self._edit_text(index, change, wrote=lambda text: removed.append(tried[text]))
        else:
            self._edit_text(index, change)
        return removed[-1] if removed else None

    def _index_remove_many(self, index: Path, targets: Iterable[str]) -> None:
        """Remove all lines pointing at any of ``targets`` from ``index`` in a single pass."""
        mark_pairs = [_index_marks(target) for target in targets if target]
        if not mark_pairs or not index.exists():
            return

        def change(text: str) -> str:
            if not text:
                return text
            lines = text.split("\n")
            kept = [item for item in lines if not any(_points_at(item, marks) for marks in mark_pairs)]
            if len(kept) == len(lines):
                return text
            return "\n".join(kept)

        self._edit_text(index, change)

    # -- scopes and rules --------------------------------------------------

    def _scope(self, project: str | None, archive_year: str | None = None) -> Path:
        paths = self._paths()
        if archive_year is not None:
            if project is None:
                raise SpaceError("an archived project needs its directory")
            # ``project`` is the directory's name here (``Project.directory``).
            return paths.archived_dir(archive_year, project)
        return paths.scope_dir(project)

    # -- for the console: rules and indexes -------------------------------

    async def read_rules(self, project: str | None = None, *, archive_year: str | None = None) -> str:
        """Return the rules of a project or of every task agent; with ``archive_year``, of an archived project."""
        return await self._read(
            lambda: self._read_text(self._scope(project, archive_year) / SpacePaths.RULES_NAME) or ""
        )

    async def write_rules(self, text: str, project: str | None = None) -> None:
        """Write the rules as the user gave them. The host itself never calls this."""

        def work() -> None:
            # Archived a moment ago: brought back, not begun anew beside the archived one.
            self._revive(project)
            self._put_text(self._paths().rules(project), text)

        await self._write(work)

    async def read_index(self, project: str | None = None, *, archive_year: str | None = None) -> str:
        """Return the index of a project or of every task agent; with ``archive_year``, of an archived project."""
        return await self._read(
            lambda: self._read_text(self._scope(project, archive_year) / SpacePaths.INDEX_NAME) or ""
        )

    # -- upkeep state ------------------------------------------------------

    @staticmethod
    def _state_in(path: Path) -> dict[str, Any]:
        """Return what the state file holds; empty when there is none, or it is not what this writes.

        Raises OSError when the file is there and cannot be read (held open
        by another program for a moment). Taken for empty, the next write
        would drop what it holds: when the space was last tidied, how far
        the cleaning got and what it is to try again, from when on
        commissions are reviewed.
        """
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return {}
        except ValueError:
            # Not JSON, or not in the encoding this writes: begun anew.
            return {}
        return data if isinstance(data, dict) else {}

    async def read_state(self) -> dict[str, Any]:
        """Return what the space remembers about its own upkeep; empty when nothing is kept.

        Raises OSError when it is kept and cannot be read; see ``_state_in``.
        """
        return await self._read(lambda: self._state_in(self._paths().state_file()))

    async def write_state(self, **values: Any) -> None:
        """Keep values among what the space remembers about its own upkeep.

        Raises OSError, with nothing written, when what is kept cannot be read.
        """
        from utils.file_utils import atomic_write_json

        def work() -> None:
            path = self._paths().state_file()
            data = self._state_in(path)
            data.update(values)
            data["version"] = _STATE_FILE_VERSION
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(path, data, ensure_ascii=False, indent=2)

        await self._write(work)

    async def exists(self) -> bool:
        """Whether anything was ever kept in the space."""
        return await self._read(lambda: self._paths().root.is_dir())

    # -- read-activity tracking (usage.json, never modifies .md files) ----

    @staticmethod
    def _usage_key(project: str | None) -> str:
        if project is None:
            return ""
        topic = parse_stray_topic(project)
        if topic is not None:
            return DEFAULT_PROJECT if topic == DEFAULT_STRAY_TOPIC else stray_scope(topic)
        return project

    @staticmethod
    def _usage_in(path: Path, *, strict_io: bool = False) -> dict[str, dict[str, dict[str, Any]]]:
        """Return the usage map ``{scope_key: {entry_id: {reads, last_read_at, last_commission_id}}}``.

        ``usage.json`` is derived telemetry: display paths degrade silently to an
        empty map on read errors, whereas update paths pass ``strict_io=True`` so
        transient non-``FileNotFoundError`` I/O failures abort instead of
        overwriting existing usage counts with an empty table.
        """
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return {}
        except ValueError:
            return {}
        except OSError:
            if strict_io:
                raise
            return {}
        entries = raw.get("entries") if isinstance(raw, dict) else None
        if not isinstance(entries, dict):
            return {}

        def safe_int(val: Any) -> int:
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                return 0
            try:
                num = float(val)
            except (TypeError, ValueError, OverflowError):
                return 0
            return int(num) if math.isfinite(num) and num >= 0 else 0

        def safe_float(val: Any) -> float:
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                return 0.0
            try:
                num = float(val)
            except (TypeError, ValueError, OverflowError):
                return 0.0
            return num if math.isfinite(num) and num >= 0.0 else 0.0

        out: dict[str, dict[str, dict[str, Any]]] = {}
        for scope_key, bucket in entries.items():
            if not isinstance(scope_key, str) or not isinstance(bucket, dict):
                continue
            cleaned: dict[str, dict[str, Any]] = {}
            for entry_id, item in bucket.items():
                if not isinstance(entry_id, str) or not isinstance(item, dict):
                    continue
                prefetches = safe_int(item.get("prefetches"))
                last_prefetched_at = safe_float(item.get("last_prefetched_at"))
                cleaned[entry_id] = {
                    "reads": safe_int(item.get("reads")),
                    "last_read_at": safe_float(item.get("last_read_at")),
                    "last_commission_id": str(item.get("last_commission_id") or ""),
                    **({"prefetches": prefetches} if prefetches > 0 else {}),
                    **({"last_prefetched_at": last_prefetched_at} if last_prefetched_at > 0.0 else {}),
                    **({"identity": str(item["identity"])} if isinstance(item.get("identity"), str) and item["identity"] else {}),
                }
            if cleaned:
                out[scope_key] = cleaned
        return out

    @staticmethod
    def _entry_usage_tag(text: str) -> str:
        """Return a stable content/creation identity tag binding usage stats to one entry lifecycle."""
        doc = _parse_document(text)
        texts_list = _listed(doc, "texts")
        body_id = texts_list[0] if texts_list else _digest(doc.body)
        return f"{doc.get('created')}|{body_id}"

    def _purge_usage_tombstones(self, data: dict[str, dict[str, dict[str, Any]]]) -> None:
        """Remove any previously failed delete-time tombstones from an in-memory usage map."""
        for tomb_project, tomb_id in list(self._usage_tombstone):
            tomb_scope = self._usage_key(tomb_project)
            bucket = data.get(tomb_scope)
            if isinstance(bucket, dict):
                bucket.pop(tomb_id, None)
                if not bucket:
                    data.pop(tomb_scope, None)

    def _usage_for_layer(
        self, project: str | None, *, raw_by_id: dict[str, str] | None = None
    ) -> dict[str, dict[str, Any]]:
        """Return read-activity stats for one layer (global when ``project`` is None). Blocking."""
        tombstones = frozenset(self._usage_tombstone)
        tomb_scope = self._usage_key(project)
        raw = self._usage_in(self._paths().usage_file()).get(tomb_scope, {})
        if not raw:
            return {}
        mem_dir = self._paths().memory_dir(project)
        filtered: dict[str, dict[str, Any]] = {}
        for eid, stats in raw.items():
            if (tomb_scope, eid) in tombstones or (project, eid) in tombstones:
                continue
            expected_id = stats.get("identity")
            if expected_id:
                if raw_by_id is not None:
                    raw_text = raw_by_id.get(eid)
                else:
                    raw_text = self._read_text(mem_dir / f"{eid}.md")
                if raw_text is None or self._entry_usage_tag(raw_text) != expected_id:
                    continue
            filtered[eid] = stats
        return filtered

    def _usage_for_entry(self, project: str | None, entry_id: str, raw_text: str) -> dict[str, dict[str, Any]]:
        """Return validated read-activity stats for one already-read entry without scanning the layer. Blocking."""
        tomb_scope = self._usage_key(project)
        if (tomb_scope, entry_id) in self._usage_tombstone or (project, entry_id) in self._usage_tombstone:
            return {}
        raw = self._usage_in(self._paths().usage_file()).get(tomb_scope, {})
        stats = raw.get(entry_id)
        if not stats:
            return {}
        expected_id = stats.get("identity")
        if expected_id and self._entry_usage_tag(raw_text) != expected_id:
            return {}
        return {entry_id: stats}

    async def read_usage(self, project: str | None = None) -> dict[str, dict[str, Any]]:
        """Return read-activity stats for one layer without touching entry files."""
        return await self._read(lambda: self._usage_for_layer(project))

    def _resolve_memory_entry_path(self, raw_path: str) -> tuple[str | None, str] | None:
        """Map an absolute file path inside the space to ``(project, entry_id)``, or None."""
        try:
            root = self._paths().root.resolve()
            target = Path(raw_path).resolve()
            rel = target.relative_to(root)
        except (OSError, ValueError):
            return None
        parts = rel.parts
        if len(parts) == 2 and parts[0] == SpacePaths.MEMORY_DIR and parts[1].endswith(".md"):
            return None, Path(parts[1]).stem
        if (
            len(parts) == 4
            and parts[0] == "projects"
            and parts[1] != DEFAULT_PROJECT
            and parts[2] == SpacePaths.MEMORY_DIR
            and parts[3].endswith(".md")
        ):
            return parts[1], Path(parts[3]).stem
        if (
            len(parts) == 4
            and parts[0] == "strays"
            and parts[2] == SpacePaths.MEMORY_DIR
            and parts[3].endswith(".md")
        ):
            try:
                safe_segment(parts[1], "topic")
            except ValueError:
                return None
            if normalize_topic_slug(parts[1]) != parts[1]:
                return None
            return stray_scope(parts[1]), Path(parts[3]).stem
        return None

    def _entry_read_identity_from_text(
        self,
        project: str | None,
        entry_id: str,
        text: str,
        *,
        gen: int | None = None,
    ) -> tuple[int, str, str, str]:
        """Derive a stable identity token from an already-read entry text snapshot."""
        doc = _parse_document(text)
        texts_list = _listed(doc, "texts")
        body_id = texts_list[0] if texts_list else _text_mark(text)
        effective_gen = self._usage_gen.get((self._usage_key(project), entry_id), 0) if gen is None else gen
        return (effective_gen, str(doc.get("created") or ""), str(doc.get("name") or ""), body_id)

    def _entry_read_identity(self, raw_path: str) -> tuple[int, str, str, str] | None:
        """Return a stable identity token for an existing space entry file, or None if missing. Blocking."""
        located = self._resolve_memory_entry_path(raw_path)
        if located is None:
            return None
        project, entry_id = located
        text = self._read_text(Path(raw_path))
        if text is None:
            return None
        return self._entry_read_identity_from_text(project, entry_id, text)

    async def read_token(self, raw_path: str) -> tuple[int, str, str, str] | None:
        """Capture the current identity token of a space entry before reading it."""
        return await self._read(self._entry_read_identity, raw_path)

    async def record_read(
        self,
        raw_path: str,
        commission_id: str | None = None,
        *,
        expected_token: tuple[int, str, str, str] | None = None,
    ) -> bool:
        """Record that a task agent read a space entry file, updating ``usage.json`` only.

        Never touches the ``.md`` entry file itself so ``Layer.marks``, mtimes,
        and user edits remain intact. Verifies under the space write lock that
        the file still exists and (when ``expected_token`` is provided) still
        matches the entry identity captured at read time so late reads never
        attach to a deleted or recreated slug. Best-effort: I/O failures never
        break reads.
        """
        from utils.file_utils import atomic_write_json

        def work() -> bool:
            located = self._resolve_memory_entry_path(raw_path)
            if located is None:
                return False
            project, entry_id = located
            raw_text = self._read_text(Path(raw_path))
            if raw_text is None:
                return False
            current_identity = self._entry_read_identity_from_text(project, entry_id, raw_text)
            if expected_token is not None and current_identity != expected_token:
                return False
            current_tag = self._entry_usage_tag(raw_text)
            scope_key = self._usage_key(project)
            path = self._paths().usage_file()
            data = self._usage_in(path, strict_io=True)
            was_tombstoned = (scope_key, entry_id) in self._usage_tombstone or (project, entry_id) in self._usage_tombstone
            self._purge_usage_tombstones(data)
            bucket = data.setdefault(scope_key, {})
            prev = {} if was_tombstoned else (bucket.get(entry_id) or {})
            prev_identity = prev.get("identity")
            if prev_identity and prev_identity != current_tag:
                prev = {}
            reads = int(prev.get("reads") or 0) + 1
            now = float(self._clock())
            entry_payload: dict[str, Any] = {
                "reads": reads,
                "last_read_at": now,
                "last_commission_id": str(commission_id or ""),
                "identity": current_tag,
            }
            if int(prev.get("prefetches") or 0) > 0:
                entry_payload["prefetches"] = int(prev["prefetches"])
            if float(prev.get("last_prefetched_at") or 0.0) > 0.0:
                entry_payload["last_prefetched_at"] = float(prev["last_prefetched_at"])
            bucket[entry_id] = entry_payload
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(path, {"version": 1, "entries": data}, ensure_ascii=False, indent=2)
            self._usage_tombstone.clear()
            return True

        try:
            return await self._write(work)
        except (OSError, ValueError):
            logger.debug("recording space entry read failed", exc_info=True)
            return False

    async def record_prefetches(
        self,
        raw_paths: Iterable[str],
        *,
        expected_tokens: Mapping[str, tuple[int, str, str, str]] | None = None,
    ) -> int:
        """Record that overflow entries were delivered via ``prefetch_overflow``, updating ``usage.json`` only.

        Never touches entry ``.md`` files and never inflates ``reads`` (so UI read
        counters and active-layer read thresholds stay strictly grounded in tool
        reads), while giving ``expire_unused_entries`` a reliable signal that a
        prefetched overflow note is actively being used. When ``expected_tokens``
        is provided, verifies each path under the write lock against the entry
        identity and deletion generation captured at render time so a newly
        created note at the same slug never inherits a prior note's prefetch
        stats. Best-effort.
        """
        from utils.file_utils import atomic_write_json

        targets = [str(p) for p in raw_paths if p]
        if not targets:
            return 0

        def work() -> int:
            usage_path = self._paths().usage_file()
            data = self._usage_in(usage_path, strict_io=True)
            self._purge_usage_tombstones(data)
            now = float(self._clock())
            recorded = 0
            for raw_path in targets:
                located = self._resolve_memory_entry_path(raw_path)
                if located is None:
                    continue
                project, entry_id = located
                raw_text = self._read_text(Path(raw_path))
                if raw_text is None:
                    continue
                expected_token = expected_tokens.get(raw_path) if expected_tokens is not None else None
                if expected_token is not None:
                    current_identity = self._entry_read_identity_from_text(project, entry_id, raw_text)
                    if current_identity != expected_token:
                        continue
                current_tag = self._entry_usage_tag(raw_text)
                scope_key = self._usage_key(project)
                bucket = data.setdefault(scope_key, {})
                prev = bucket.get(entry_id) or {}
                prev_identity = prev.get("identity")
                if prev_identity and prev_identity != current_tag:
                    prev = {}
                bucket[entry_id] = {
                    "reads": int(prev.get("reads") or 0),
                    "last_read_at": float(prev.get("last_read_at") or 0.0),
                    "last_commission_id": str(prev.get("last_commission_id") or ""),
                    "prefetches": int(prev.get("prefetches") or 0) + 1,
                    "last_prefetched_at": now,
                    "identity": current_tag,
                }
                recorded += 1
            if recorded > 0:
                usage_path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_json(usage_path, {"version": 1, "entries": data}, ensure_ascii=False, indent=2)
                self._usage_tombstone.clear()
            return recorded

        try:
            return await self._write(work)
        except (OSError, ValueError):
            logger.debug("recording space entry prefetches failed", exc_info=True)
            return 0

    def _forget_usage(self, project: str | None, entry_id: str) -> None:
        """Remove persisted read-activity stats for a deleted entry id. Blocking, best-effort."""
        from utils.file_utils import atomic_write_json

        tomb_key = self._usage_key(project)
        self._usage_gen[(tomb_key, entry_id)] = self._usage_gen.get((tomb_key, entry_id), 0) + 1
        usage_path = self._paths().usage_file()
        try:
            data = self._usage_in(usage_path, strict_io=True)
        except OSError:
            self._usage_tombstone.add((tomb_key, entry_id))
            logger.debug("clearing usage stats for deleted entry %s failed", entry_id, exc_info=True)
            return
        self._usage_tombstone.add((tomb_key, entry_id))
        self._purge_usage_tombstones(data)
        try:
            if usage_path.exists():
                atomic_write_json(usage_path, {"version": 1, "entries": data}, ensure_ascii=False, indent=2)
            self._usage_tombstone.clear()
        except OSError:
            logger.debug("persisting cleared usage stats for deleted entry %s failed", entry_id, exc_info=True)

    def _migrate_usage(
        self,
        source_project: str | None,
        old_entry_id: str,
        target_project: str | None,
        new_entry_id: str,
        *,
        moved_text: str | None = None,
    ) -> None:
        """Move persisted read and prefetch stats when an entry is refiled to another project. Blocking, best-effort."""
        from utils.file_utils import atomic_write_json

        src_key = self._usage_key(source_project)
        target_key = self._usage_key(target_project)
        if src_key == target_key and old_entry_id == new_entry_id:
            return
        self._usage_gen[(src_key, old_entry_id)] = self._usage_gen.get((src_key, old_entry_id), 0) + 1
        self._usage_gen[(target_key, new_entry_id)] = self._usage_gen.get((target_key, new_entry_id), 0) + 1
        usage_path = self._paths().usage_file()
        try:
            data = self._usage_in(usage_path, strict_io=True)
        except OSError:
            self._usage_tombstone.add((src_key, old_entry_id))
            self._usage_tombstone.add((target_key, new_entry_id))
            logger.debug("migrating usage stats for moved entry %s failed", old_entry_id, exc_info=True)
            return
        self._purge_usage_tombstones(data)
        target_bucket_existing = data.get(target_key)
        cleared_target = False
        if isinstance(target_bucket_existing, dict) and new_entry_id in target_bucket_existing:
            target_bucket_existing.pop(new_entry_id, None)
            if not target_bucket_existing:
                data.pop(target_key, None)
            cleared_target = True
        src_bucket = data.get(src_key)
        old_stats = None
        removed_source = False
        if isinstance(src_bucket, dict) and old_entry_id in src_bucket:
            old_stats = src_bucket.pop(old_entry_id)
            if not src_bucket:
                data.pop(src_key, None)
            removed_source = True
        if not removed_source and not cleared_target:
            return
        migrated = False
        if isinstance(old_stats, dict):
            expected_id = old_stats.get("identity")
            moved_tag = self._entry_usage_tag(moved_text) if moved_text is not None else None
            if not expected_id or moved_tag is None or expected_id == moved_tag:
                target_bucket = data.setdefault(target_key, {})
                target_bucket[new_entry_id] = dict(old_stats)
                migrated = True
        try:
            if migrated or cleared_target or usage_path.exists():
                usage_path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_json(usage_path, {"version": 1, "entries": data}, ensure_ascii=False, indent=2)
            self._usage_tombstone.clear()
        except OSError:
            if removed_source:
                self._usage_tombstone.add((source_project, old_entry_id))
            if cleared_target:
                self._usage_tombstone.add((target_project, new_entry_id))
            logger.debug("persisting migrated usage stats for moved entry %s failed", old_entry_id, exc_info=True)

    @staticmethod
    def _fingerprint_from_texts(
        paths: SpacePaths,
        name: str,
        g_rules: str,
        p_rules: str,
        g_index: str,
        p_index: str,
        *,
        index_readable: bool = True,
    ) -> dict[str, Any]:
        """Compute unambiguous per-scope content marks from already-read rules and index texts."""
        global_rules_path = paths.rules(None)
        project_rules_path = paths.rules(name)
        global_index_path = paths.index(None)
        project_index_path = paths.index(name)
        g_rules_s = g_rules.strip()
        p_rules_s = p_rules.strip()
        g_rules_mark = _text_mark(g_rules_s) if g_rules_s else ""
        p_rules_mark = _text_mark(p_rules_s) if p_rules_s else ""
        rules_mark = f"{g_rules_mark}|{p_rules_mark}" if (g_rules_mark or p_rules_mark) else ""
        rules_paths = [
            str(p)
            for p, content in ((global_rules_path, g_rules_s), (project_rules_path, p_rules_s))
            if content
        ]
        if index_readable:
            g_index_s = g_index.strip()
            p_index_s = p_index.strip()
            g_index_mark = _text_mark(g_index_s) if g_index_s else ""
            p_index_mark = _text_mark(p_index_s) if p_index_s else ""
            index_mark: str | None = f"{g_index_mark}|{p_index_mark}" if (g_index_mark or p_index_mark) else ""
            index_paths = [
                str(p)
                for p, content in ((global_index_path, g_index_s), (project_index_path, p_index_s))
                if content
            ]
        else:
            index_mark = None
            index_paths = []
        combined = (
            _text_mark(json.dumps([rules_mark, index_mark or ""], ensure_ascii=False))
            if (rules_mark or index_mark)
            else ""
        )
        return {
            "fingerprint": combined,
            "rules_mark": rules_mark,
            "index_mark": index_mark,
            "rules_paths": rules_paths,
            "index_paths": index_paths,
        }

    async def brief_fingerprint(
        self, project: str | None, *, topic: str | None = None, rules_only: bool = False
    ) -> dict[str, Any]:
        """Return lightweight content marks for the rules and indexes shown in ``brief()``.

        Missing files yield empty scope marks; transient rules read failures
        raise ``OSError`` so callers preserve already-delivered marks instead
        of mistaking an unreadable file for deleted rules. Index reads are
        skipped when ``rules_only`` is True, and transient index read failures
        leave ``index_mark`` as ``None`` so readable rules are unaffected.
        """
        if project is None or is_stray_scope(project):
            resolved_topic = (
                normalize_topic_slug(topic)
                if topic
                else (parse_stray_topic(project) or DEFAULT_STRAY_TOPIC)
            )
            name = stray_scope(resolved_topic)
        else:
            name = project

        def work() -> dict[str, Any]:
            paths = self._paths()
            g_rules = self._text_to_change(paths.rules(None))
            p_rules = self._text_to_change(paths.rules(name))
            if rules_only:
                g_index, p_index, index_readable = "", "", False
            else:
                index_readable = True
                try:
                    g_index = self._text_to_change(paths.index(None))
                    p_index = self._text_to_change(paths.index(name))
                except OSError:
                    logger.warning("a space index file could not be read while computing fingerprint", exc_info=True)
                    g_index, p_index, index_readable = "", "", False
            return self._fingerprint_from_texts(
                paths,
                name,
                g_rules,
                p_rules,
                g_index,
                p_index,
                index_readable=index_readable,
            )

        return await self._read(work)
