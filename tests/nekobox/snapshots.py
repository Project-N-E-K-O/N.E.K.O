"""End-of-day snapshots of a run, their day-to-day differences, and resuming from one.

At the end of every simulated day the orchestrator copies the stack's data
root (everything but the logs) to ``<run dir>/snapshots/day-NN/root`` and
writes next to it:

- ``index.json``  -- every memory entry of the character by collection (facts,
  reflections, persona, pinned facts, shared experiences ...): its id, its
  text and a digest of the whole entry;
- ``diff.json``   -- what changed since the snapshot before: entries added,
  removed and changed per collection, files added, removed and changed;
- ``meta.json``   -- the simulated time, entry counts, whether the stack was
  running;
- ``checkpoint.json`` -- what a resumed run needs: where each record stream
  stood (byte offsets) and the orchestrator's own state.

Resuming goes back to the latest complete snapshot: the data root is restored
from it, every record stream is cut back to its offset (what is cut off is
kept under ``record/discarded/``), and the stack is started at the snapshot's
simulated time. To the product that is the application having been closed
and opened again at the end of that day.

Parent side, standard library only.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import stat
from pathlib import Path
from typing import Any

from tests.nekobox import keys
from tests.nekobox.atomic_io import atomic_write_json

SNAPSHOTS_DIR_NAME = "snapshots"
#: Top-level entries of the data root that are not copied: logs only grow,
#: and they stay in place across a resume as the evidence they are.
_SKIPPED_TOP_LEVEL = frozenset({"logs"})
_SQLITE_SUFFIXES = (".db", ".sqlite3", ".sqlite")
_SQLITE_SIDE_FILES = ("-wal", "-shm", "-journal")
#: Directories below a character's memory directory that hold copies the
#: product keeps of earlier states: they are listed as files, not counted as memory.
_NOT_LIVE_MEMORY = frozenset({"backups"})
#: The collections the day-to-day summary names first; any other is reported after them.
HEADLINE_COLLECTIONS = ("facts", "reflections", "persona")
#: How much of an entry's text the index keeps for showing.
SHOWN_TEXT_CHARS = 400


class SnapshotError(RuntimeError):
    """A snapshot could not be taken, read or restored."""


def snapshots_dir(run_dir: Path) -> Path:
    return run_dir / SNAPSHOTS_DIR_NAME


def day_dir(run_dir: Path, day: int) -> Path:
    return snapshots_dir(run_dir) / f"day-{day:02d}"


def list_days(run_dir: Path) -> list[int]:
    """Days that have a complete snapshot (its checkpoint is the last file written)."""
    days = []
    base = snapshots_dir(run_dir)
    if base.is_dir():
        for item in base.iterdir():
            if item.is_dir() and item.name.startswith("day-") and (item / "meta.json").is_file():
                try:
                    days.append(int(item.name[4:]))
                except ValueError:
                    continue
    return sorted(days)


# ------------------------------------------------------------------------ copying


def _copy_sqlite(source: Path, target: Path) -> None:
    """A consistent copy of a database that another process may have open."""
    reader = writer = None
    try:
        # as_uri escapes what a path may hold and a URI may not: after a "#" or a "?"
        # the rest of the path, and the read-only mode with it, would not be read as path.
        reader = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=10.0)
        writer = sqlite3.connect(str(target))
        reader.backup(writer)
        writer.commit()
    except sqlite3.Error:
        # Not a database after all, or one this build cannot read: the bytes will do.
        if writer is not None:
            writer.close()
            writer = None
        shutil.copy2(source, target)
        # If it is a database after all, what was committed and not yet merged
        # into the main file is in its side files: without them the copy would
        # be the database of some earlier moment.
        for suffix in _SQLITE_SIDE_FILES:
            side = source.with_name(source.name + suffix)
            if side.is_file():
                shutil.copy2(side, target.with_name(target.name + suffix))
    finally:
        for connection in (reader, writer):
            if connection is not None:
                connection.close()


def copy_tree(source: Path, target: Path, *, skip_top_level: frozenset[str] = _SKIPPED_TOP_LEVEL) -> dict[str, int]:
    """Copy a data root. Databases are copied through SQLite; lock and side files are left out."""
    files = 0
    size = 0
    # Also when there is nothing in it: a root with no files is a state too,
    # and a snapshot of it has to be one that can be put back.
    target.mkdir(parents=True, exist_ok=True)
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if relative.parts[0] in skip_top_level:
            continue
        destination = target / relative
        if path.is_dir():
            destination.mkdir(parents=True, exist_ok=True)
            continue
        name = path.name
        # Lock files, a database's side files, and the temp file of an atomic write in progress.
        if name.endswith((".lock", ".tmp")) or name.endswith(_SQLITE_SIDE_FILES):
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            if name.endswith(_SQLITE_SUFFIXES):
                _copy_sqlite(path, destination)
            else:
                shutil.copy2(path, destination)
        except FileNotFoundError:
            continue  # replaced by an atomic write between the listing and the copy
        files += 1
        size += destination.stat().st_size
    return {"files": files, "bytes": size}


#: Left out of a watch over the data root. A lock file is taken and given back
#: with nothing written; a database's shared-memory file is written to by
#: whoever reads the database, the copy a snapshot makes of it included.
_UNWATCHED_SUFFIXES = (".lock", "-shm")


def root_state(root: Path, *, skip_top_level: frozenset[str] = _SKIPPED_TOP_LEVEL) -> dict[str, tuple[int, int]]:
    """Size and time of last write of every file in a data root, by its path below the root.

    Taken before and after the root is copied, the two say whether anything
    was written under the copy (see ``written_between``). A database's
    write-ahead log and the temporary file of a write in progress are
    watched although they are not copied: they are where a write shows first.
    """
    state: dict[str, tuple[int, int]] = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if relative.parts[0] in skip_top_level or path.name.endswith(_UNWATCHED_SUFFIXES):
            continue
        try:
            info = path.stat()
        except OSError:
            continue  # gone since it was listed; that it is gone shows against the other state
        if not stat.S_ISREG(info.st_mode):
            continue
        if info.st_size == 0 and path.name.endswith("-wal"):
            # An empty write-ahead log is what reading a database leaves beside it when none was
            # there (the copy a snapshot makes of it does just that). A write puts something in it.
            continue
        state[relative.as_posix()] = (info.st_size, info.st_mtime_ns)
    return state


def written_between(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> list[str]:
    """The files added, removed or written to between two states of a data root."""
    return sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))


# ----------------------------------------------------------------------- indexing


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _entries(value: Any) -> dict[str, dict[str, Any]] | None:
    """``value`` as id -> entry when it is a list of objects that each have an id."""
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(item, dict) and item.get("id") for item in value):
        return None
    return {str(item["id"]): item for item in value}


def _collections_of(data: Any, name: str) -> dict[str, dict[str, dict[str, Any]]]:
    """The entry collections inside one parsed memory file, named ``file`` or ``file/key`` or ``file/key/key``."""
    found: dict[str, dict[str, dict[str, Any]]] = {}
    direct = _entries(data)
    if direct is not None:
        found[name] = direct
        return found
    if not isinstance(data, dict):
        return found
    for key, value in data.items():
        entries = _entries(value)
        if entries is not None:
            found[f"{name}/{key}"] = entries
        elif isinstance(value, dict):
            for inner_key, inner in value.items():
                entries = _entries(inner)
                if entries is not None:
                    found[f"{name}/{key}/{inner_key}"] = entries
    return found


def _read_memory(
    character_dir: Path, *, with_files: bool = True,
) -> tuple[dict[str, dict[str, dict[str, Any]]], dict[str, dict[str, Any]]]:
    """The entry collections of one character as they are on disk, and every file with its size and digest.

    ``with_files`` False: only the collections. Files that hold none (the
    databases, the copies the product keeps of earlier states) are then not
    read at all.
    """
    collections: dict[str, dict[str, dict[str, Any]]] = {}
    files: dict[str, dict[str, Any]] = {}
    if not character_dir.is_dir():
        return collections, files
    for path in sorted(character_dir.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(character_dir).as_posix()
        holds_entries = path.suffix == ".json" and relative.split("/", 1)[0] not in _NOT_LIVE_MEMORY
        if not with_files and not holds_entries:
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        if with_files:
            files[relative] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()[:16]}
        if not holds_entries:
            continue
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            continue
        # Named after the file's place in the directory, so two files of the same name do not merge.
        collections.update(_collections_of(data, relative[: -len(path.suffix)]))
    return collections, files


def memory_entries(character_dir: Path) -> dict[str, dict[str, dict[str, Any]]]:
    """Every memory entry of one character in full, by collection and id.

    What :func:`memory_index` shows the start of, whole: the evaluation reads
    an entry's complete text and its other fields (when it was made, its
    stored vector). Nothing is taken out of the entries here; a caller that
    shows them to anybody cleans them first.
    """
    return _read_memory(character_dir, with_files=False)[0]


def memory_index(character_dir: Path) -> dict[str, Any]:
    """Every memory entry of one character, by collection, and every file with its size and digest."""
    collections, files = _read_memory(character_dir)
    return {
        "collections": {
            name: {entry_id: _indexed(entry) for entry_id, entry in entries.items()}
            for name, entries in collections.items()
        },
        "files": files,
    }


def _indexed(entry: dict[str, Any]) -> dict[str, str]:
    """One entry as the index keeps it: the start of its text, and digests of the whole text and the whole entry."""
    # A secret is taken out while the text is whole: cut first, half of one could stay. One that
    # nobody here was told of is taken out by its shape, for the same reason: cut to a few
    # characters it would no longer look like a key to whoever reads the index out.
    text = keys.scrub_shapes(keys.scrub(str(entry.get("text") or entry.get("title") or "")))
    shown = text
    if len(text) > SHOWN_TEXT_CHARS:
        # With the mark every other cut in the record carries.
        shown = text[:SHOWN_TEXT_CHARS] + f"...<{len(text) - SHOWN_TEXT_CHARS} more chars>"
    return {
        "text": shown,
        "text_digest": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
        "digest": _digest(entry),
    }


def _reworded(old: dict[str, str], new: dict[str, str]) -> bool:
    """Whether the text itself changed, however far into it. An index of an earlier version has only the shown part."""
    if "text_digest" in old and "text_digest" in new:
        return old["text_digest"] != new["text_digest"]
    # By the shown part alone, without the mark a later version puts where it cut.
    return old["text"][:SHOWN_TEXT_CHARS] != new["text"][:SHOWN_TEXT_CHARS]


def collection_counts(index: dict[str, Any]) -> dict[str, int]:
    """Entries per headline collection (``persona`` adds up its parts) and per other collection."""
    counts: dict[str, int] = {name: 0 for name in HEADLINE_COLLECTIONS}
    for name, entries in (index.get("collections") or {}).items():
        head = name.split("/", 1)[0]
        counts[head if head in HEADLINE_COLLECTIONS else name] = counts.get(
            head if head in HEADLINE_COLLECTIONS else name, 0
        ) + len(entries)
    return counts


def diff_indexes(before: dict[str, Any] | None, after: dict[str, Any]) -> dict[str, Any]:
    """What changed between two indexes. ``before`` None: everything in ``after`` is new."""
    before_collections = (before or {}).get("collections") or {}
    after_collections = after.get("collections") or {}
    collections: dict[str, Any] = {}
    for name in sorted(set(before_collections) | set(after_collections)):
        old, new = before_collections.get(name) or {}, after_collections.get(name) or {}
        added = [entry_id for entry_id in new if entry_id not in old]
        removed = [entry_id for entry_id in old if entry_id not in new]
        changed = [entry_id for entry_id in new if entry_id in old and new[entry_id]["digest"] != old[entry_id]["digest"]]
        reworded = [entry_id for entry_id in changed if _reworded(old[entry_id], new[entry_id])]
        if added or removed or changed:
            collections[name] = {
                "added": len(added),
                "removed": len(removed),
                "changed": len(changed),
                "reworded": len(reworded),
                "added_entries": [{"id": entry_id, "text": new[entry_id]["text"]} for entry_id in added],
                "removed_entries": [{"id": entry_id, "text": old[entry_id]["text"]} for entry_id in removed],
                "reworded_entries": [
                    {"id": entry_id, "before": old[entry_id]["text"], "after": new[entry_id]["text"]}
                    for entry_id in reworded
                ],
                "changed_ids": changed,
            }
    before_files = (before or {}).get("files") or {}
    after_files = after.get("files") or {}
    files = {
        "added": sorted(name for name in after_files if name not in before_files),
        "removed": sorted(name for name in before_files if name not in after_files),
        "changed": sorted(
            name for name in after_files
            if name in before_files and after_files[name]["sha256"] != before_files[name]["sha256"]
        ),
    }
    headline: dict[str, dict[str, int]] = {name: {"added": 0, "removed": 0, "changed": 0} for name in HEADLINE_COLLECTIONS}
    for name, row in collections.items():
        head = name.split("/", 1)[0]
        if head in headline:
            for key in ("added", "removed", "changed"):
                headline[head][key] += row[key]
    return {"summary": headline, "collections": collections, "files": files}


# ------------------------------------------------------------------- taking one


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise SnapshotError(f"cannot read {path}: {exc}") from exc


def read_index(run_dir: Path, day: int) -> dict[str, Any]:
    return _read_json(day_dir(run_dir, day) / "index.json")


def read_meta(run_dir: Path, day: int) -> dict[str, Any]:
    return _read_json(day_dir(run_dir, day) / "meta.json")


def read_diff(run_dir: Path, day: int) -> dict[str, Any]:
    return _read_json(day_dir(run_dir, day) / "diff.json")


def take(
    run_dir: Path,
    root: Path,
    *,
    day: int,
    sim_time: str,
    character_name: str,
    stack_running: bool,
    checkpoint: dict[str, Any] | None = None,
    quiet: bool = True,
) -> dict[str, Any]:
    """Snapshot the data root as the end of ``day``. Returns the snapshot's ``meta``.

    The caller makes sure the stack is quiet (or stopped) first. When it
    could not, it says so with ``quiet=False`` and gives no checkpoint: the
    copy may have been taken while files were being written, so it is kept
    for what it shows of the day and is not one to resume from. A snapshot
    directory left over from a run that was cut off while writing it is
    replaced.
    """
    if not quiet and checkpoint is not None:
        raise SnapshotError("a snapshot of a stack that was not quiet cannot carry a checkpoint")
    target = day_dir(run_dir, day)
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    copied = copy_tree(root, target / "root")
    index = memory_index(target / "root" / "memory" / character_name)
    earlier = [number for number in list_days(run_dir) if number < day]
    previous = read_index(run_dir, earlier[-1]) if earlier else None
    diff = diff_indexes(previous, index)
    diff["against_day"] = earlier[-1] if earlier else None
    atomic_write_json(target / "index.json", index)
    atomic_write_json(target / "diff.json", diff)
    if checkpoint is not None:
        atomic_write_json(target / "checkpoint.json", checkpoint)
    meta = {
        "day": day,
        "sim_time": sim_time,
        "stack_running": stack_running,
        "character_name": character_name,
        "copied_files": copied["files"],
        "copied_bytes": copied["bytes"],
        "counts": collection_counts(index),
        "changes": diff["summary"],
        "against_day": diff["against_day"],
        "resumable": checkpoint is not None,
        "quiet": quiet,
    }
    # Written last: a snapshot counts as complete once its meta file exists.
    atomic_write_json(target / "meta.json", meta)
    return meta


def make_resumable(run_dir: Path, day: int, checkpoint: dict[str, Any]) -> dict[str, Any]:
    """Give the snapshot of ``day`` its checkpoint, once its copy was found whole. Returns its ``meta``.

    The checkpoint is what makes a snapshot one a resume starts from. A copy
    taken with the stack up is looked at before it is trusted (was anything
    written under it), and it gets its checkpoint only after: a run killed
    between the copy and the look leaves a snapshot nobody resumes from, and
    the snapshot of the day before stays the place to go back to.
    """
    target = day_dir(run_dir, day)
    meta = read_meta(run_dir, day)
    if not meta.get("quiet", True):
        raise SnapshotError("a snapshot of a stack that was not quiet cannot carry a checkpoint")
    atomic_write_json(target / "checkpoint.json", checkpoint)
    meta["resumable"] = True
    atomic_write_json(target / "meta.json", meta)
    return meta


# ---------------------------------------------------------------------- resuming


def stream_offsets(record_dir: Path) -> dict[str, int]:
    """How far every file directly in a directory (the record's, or the stack's logs) goes, by name.

    For a file written a line at a time that is the end of its last whole
    line: the stack may be in the middle of one, and half a line is not
    something a run can be taken up from.
    """
    offsets: dict[str, int] = {}
    if record_dir.is_dir():
        for path in sorted(record_dir.iterdir()):
            if path.is_file():
                size = path.stat().st_size
                offsets[path.name] = _line_start(path, size) if path.suffix in _LINE_FILES else size
    return offsets


def check_streams(record_dir: Path, offsets: dict[str, int], *, keep: frozenset[str] = frozenset()) -> None:
    """See that every file a checkpoint knows is still there, at least as long as it was then.

    Raises :class:`SnapshotError` naming what is missing or shorter. Asked
    before a resume writes anything: cutting back would accept such a file
    without a word, and the run would go on with part of its record gone.
    ``keep`` names files a resume does not go by.
    """
    problems = []
    for name, offset in sorted(offsets.items()):
        if name in keep or not offset:
            continue
        path = record_dir / name
        try:
            size = path.stat().st_size
        except OSError:
            problems.append(f"{name} is missing (the checkpoint has {offset} bytes of it)")
            continue
        if size < offset:
            problems.append(f"{name} has {size} bytes, the checkpoint has {offset}")
    if problems:
        raise SnapshotError("; ".join(problems))


#: Files written a line at a time, by suffix: record streams, logs, the clock journal.
_LINE_FILES = frozenset({".jsonl", ".log", ".txt"})


def _line_start(path: Path, offset: int) -> int:
    """The start of the line that ``offset`` is in: ``offset`` itself when it is at one."""
    with path.open("rb") as handle:
        position = offset
        while position > 0:
            step = min(4096, position)
            handle.seek(position - step)
            chunk = handle.read(step)
            found = chunk.rfind(b"\n")
            if found >= 0:
                return position - step + found + 1
            position -= step
    return 0


def new_discard_dir(record_dir: Path) -> Path:
    """Where the next resume puts what it cuts off: ``record/discarded/<n>/``, not created yet."""
    discarded_base = record_dir / "discarded"
    number = 1
    while (discarded_base / f"{number:02d}").exists():
        number += 1
    return discarded_base / f"{number:02d}"


def cut_back_streams(
    record_dir: Path, offsets: dict[str, int], *, keep: frozenset[str] = frozenset(),
    retire: frozenset[str] = frozenset(), discarded: Path | None = None,
) -> dict[str, int]:
    """Cut every file directly in ``record_dir`` back to its checkpoint offset. Returns the bytes cut per file.

    What is cut off is not deleted: it goes to ``discarded`` (by default
    ``record/discarded/<n>/``) under the same file name, so the part of the
    run that is being run again can still be looked at. Files the checkpoint
    does not know (written after it) are moved there whole, and so are the
    ones ``retire`` names, whatever the checkpoint knows of them. ``keep``
    names files that are left as they are.

    The stack's log files are cut back the same way, with the logs directory
    as ``record_dir`` and a directory of their own as ``discarded``: left
    whole, the half day that is run again would be in them twice.
    """
    if discarded is None:
        discarded = new_discard_dir(record_dir)
    cut: dict[str, int] = {}
    if not record_dir.is_dir():
        return cut
    for path in sorted(record_dir.iterdir()):
        if not path.is_file() or path.name in keep:
            continue
        size = path.stat().st_size
        offset = None if path.name in retire else offsets.get(path.name)
        if offset is not None and path.suffix in _LINE_FILES:
            # The stack may have been in the middle of a line when the sizes
            # were taken. Cut there, the next line written would be joined to
            # the half one and neither could be read.
            offset = _line_start(path, min(offset, size))
        if offset is None:
            discarded.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(discarded / path.name))
            cut[path.name] = size
        elif size > offset:
            discarded.mkdir(parents=True, exist_ok=True)
            with path.open("rb") as source:
                source.seek(offset)
                (discarded / path.name).write_bytes(source.read())
            with path.open("r+b") as handle:
                handle.truncate(offset)
            cut[path.name] = size - offset
    return cut


def restore_root(run_dir: Path, root: Path, day: int) -> dict[str, int]:
    """Put the data root back to how the snapshot of ``day`` has it. The logs stay."""
    source = day_dir(run_dir, day) / "root"
    if not source.is_dir():
        raise SnapshotError(f"snapshot of day {day} has no data root at {source}")
    resolved_root, resolved_run = root.resolve(), run_dir.resolve()
    if resolved_run not in resolved_root.parents:
        raise SnapshotError(f"{root} is not inside the run directory {run_dir}; refusing to replace it")
    for item in list(root.iterdir()):
        if item.name in _SKIPPED_TOP_LEVEL:
            continue
        if item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink()
    return copy_tree(source, root, skip_top_level=frozenset())


def rotated_since(logs_dir: Path, offsets: dict[str, int]) -> list[str]:
    """Log files that are a rotation (``X.log.1``) of one a checkpoint knows (``X.log``) and are not in it themselves.

    Logs are cut back by name. When the product rotated one after the
    checkpoint, the name the checkpoint knows now holds only what came after
    the rotation, and what it held then is under the rotated name: cut back
    by name, the wrong part stays. That is not put right here (it would take
    knowing files apart by more than their name); it is found, so that a
    resume can say that what is counted from the logs of that day may be off.
    """
    if not logs_dir.is_dir():
        return []
    found = []
    for path in logs_dir.iterdir():
        base, dot, number = path.name.rpartition(".")
        if path.is_file() and dot and number.isdigit() and base in offsets and path.name not in offsets:
            found.append(path.name)
    return sorted(found)


def retire_days_after(run_dir: Path, day: int, discarded: Path) -> list[int]:
    """Move the snapshot of every day after ``day`` under ``discarded``. Returns those days.

    A resume goes back to the latest snapshot it can start from. A later
    one may be there that it cannot start from (taken while the stack was at
    work, so without a checkpoint). It shows a day the run is about to walk
    again; left in place it would be read as that day's memory, beside a
    record that no longer has that day, until the day is finished a second
    time, and for good if it never is.
    """
    base = snapshots_dir(run_dir)
    retired: list[int] = []
    if not base.is_dir():
        return retired
    for item in sorted(base.iterdir()):
        if not (item.is_dir() and item.name.startswith("day-")):
            continue
        try:
            number = int(item.name[4:])
        except ValueError:
            continue
        if number <= day:
            continue
        discarded.mkdir(parents=True, exist_ok=True)
        shutil.move(str(item), str(discarded / item.name))
        retired.append(number)
    return retired


def latest_resumable(run_dir: Path) -> tuple[int, dict[str, Any]] | None:
    """The latest snapshot a run can resume from, with its checkpoint; None when there is none."""
    for day in reversed(list_days(run_dir)):
        path = day_dir(run_dir, day) / "checkpoint.json"
        if path.is_file():
            return day, _read_json(path)
    return None


__all__ = [
    "HEADLINE_COLLECTIONS",
    "SnapshotError",
    "check_streams",
    "collection_counts",
    "copy_tree",
    "cut_back_streams",
    "day_dir",
    "diff_indexes",
    "latest_resumable",
    "list_days",
    "make_resumable",
    "memory_index",
    "new_discard_dir",
    "read_diff",
    "read_index",
    "read_meta",
    "restore_root",
    "retire_days_after",
    "root_state",
    "rotated_since",
    "snapshots_dir",
    "stream_offsets",
    "take",
    "written_between",
]
