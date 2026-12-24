# -*- coding: utf-8 -*-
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

"""Lightweight per-character safety snapshots for the Memory Browser.

Allows users to capture a safety checkpoint before batch edits or merges, and
roll back cleanly if needed. Restoring always creates an automatic
``pre_restore`` backup first, validates cloudsave writability, writes files
atomically, and invalidates in-memory manager caches under their locks.

Storage (format 2): every managed JSON file is stored gzip-compressed and
without its embedding vectors. A restore takes the vectors back from the live
files it replaces, matching each entry by id and text fingerprint; entries
with no match keep empty vector fields for the background embedding worker.
Format 1 snapshots (plain copies with vectors) stay listable and restorable.

Restores go through the event log as one ``memory.snapshot_restored`` event
whose file swap runs inside the same ``record_and_save`` critical section, so
a crash halfway through the swap is finished on the next replay.

Manual snapshots, automatic ones (``pre_merge`` / ``pre_restore``) and the
backups taken before a sync deletion (``pre_sync_delete``) are pruned
separately, each bucket rolling out its oldest entries.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import os
import re
import secrets
import shutil
import time
from contextlib import AsyncExitStack, ExitStack
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from config import (
    MEMORY_BROWSER_AUTO_SNAPSHOT_MAX_KEEP,
    MEMORY_BROWSER_SNAPSHOT_MAX_KEEP,
    MEMORY_BROWSER_SYNC_SNAPSHOT_MAX_KEEP,
)
from memory import cold_store
from memory.archive_shards import LEGACY_ARCHIVE_RECEIPTS
from memory.event_log import EVT_MEMORY_SNAPSHOT_RESTORED
from utils.archive_layout import safe_to_export_flat_archive
from utils.cloudsave_runtime import assert_cloudsave_writable
from utils.config_manager import get_config_manager
from utils.file_utils import atomic_write_bytes, atomic_write_json
from utils.logger_config import get_module_logger

from .imprint import _CORE_ENTITIES, _META_ENTITY, _read_json_safe

logger = get_module_logger(__name__, "Memory")

_SNAPSHOTS_DIRNAME = "browser_snapshots"
# A snapshot being deleted is renamed to this prefix first, so a cleanup that
# fails halfway never leaves a partial backup in the restorable list.
_DELETING_SNAPSHOT_PREFIX = ".deleting-"
_SNAPSHOT_FILES: tuple[str, ...] = (
    "persona.json",
    "reflections.json",
    "facts.json",
    "facts_archive.json",
    "reflections_archive.json",
    "persona_corrections.json",
    "user_directives.json",
)
_SAFE_SNAPSHOT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")

# meta.json "format": 2 = gzip files without vectors; absent = plain copies.
_STORAGE_FORMAT = 2
_COMPRESSED_SUFFIX = ".gz"
AUTO_SNAPSHOT_REASONS: frozenset[str] = frozenset({"pre_merge", "pre_restore"})
SYNC_DELETE_REASON = "pre_sync_delete"
# Several merges in a row share the backup taken before the first one.
PRE_MERGE_REUSE_SECONDS = 600
# Small sync deletions share an earlier backup that still holds every deleted text.
SYNC_DELETE_REUSE_SECONDS = 24 * 60 * 60

_VECTOR_KEYS: tuple[str, ...] = ("embedding", "embedding_text_sha256", "embedding_model_id")
_LEGACY_VECTOR_KEYS: tuple[str, ...] = ("embedding_model", "embedding_text_hash")


class SnapshotInUseError(RuntimeError):
    """An unfinished restore still needs this snapshot."""


# ── Vector stripping / fingerprints ──────────────────────────────────────


def _walk_dicts(obj: Any) -> Iterator[dict]:
    """Yield every dict nested anywhere in a parsed JSON value."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            yield cur
            stack.extend(v for v in cur.values() if isinstance(v, (dict, list)))
        elif isinstance(cur, list):
            stack.extend(v for v in cur if isinstance(v, (dict, list)))


def _strip_vectors(data: Any) -> Any:
    """Empty the vector triple and drop legacy vector keys, in place."""
    for d in _walk_dicts(data):
        for key in _VECTOR_KEYS:
            if key in d:
                d[key] = None
        for key in _LEGACY_VECTOR_KEYS:
            d.pop(key, None)
    return data


def content_fingerprint(raw: bytes) -> str:
    """Fingerprint of a managed file that ignores vectors and formatting.

    A file restored with recovered vectors, the compact copy stored in a
    snapshot, and the same file after the background worker re-embedded it
    all share one fingerprint; any change to the memory content does not.
    """
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "raw:" + hashlib.sha256(raw).hexdigest()
    for d in _walk_dicts(data):
        for key in (*_VECTOR_KEYS, *_LEGACY_VECTOR_KEYS):
            d.pop(key, None)
    canon = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "json:" + hashlib.sha256(canon.encode("utf-8")).hexdigest()


def _text_key(entry: dict) -> tuple[str, str] | None:
    eid = entry.get("id")
    text = entry.get("text")
    if not isinstance(eid, str) or not eid or not isinstance(text, str):
        return None
    return eid, hashlib.sha256(text.encode("utf-8")).hexdigest()


def _vector_donors(raw_files: Iterable[bytes]) -> dict[tuple[str, str], dict]:
    """Index live vectors by (entry id, text fingerprint)."""
    donors: dict[tuple[str, str], dict] = {}
    for raw in raw_files:
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        for d in _walk_dicts(data):
            if not d.get("embedding"):
                continue
            key = _text_key(d)
            if key is None or key in donors:
                continue
            donors[key] = {k: d[k] for k in (*_VECTOR_KEYS, *_LEGACY_VECTOR_KEYS) if k in d}
    return donors


def _materialize(stored: bytes, donors: dict[tuple[str, str], dict]) -> bytes:
    """Turn a stored snapshot file into the bytes written back to the live file."""
    try:
        data = json.loads(stored.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return stored
    for d in _walk_dicts(data):
        if d.get("embedding"):
            continue
        key = _text_key(d)
        donor = donors.get(key) if key is not None else None
        if donor:
            d.update(donor)
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def _encode_for_storage(raw: bytes) -> bytes:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return gzip.compress(raw, mtime=0)
    compact = json.dumps(_strip_vectors(data), ensure_ascii=False, separators=(",", ":"))
    return gzip.compress(compact.encode("utf-8"), mtime=0)


# ── Paths / listing ───────────────────────────────────────────────────────


def _is_allowed_snapshot_relpath(relpath: str) -> bool:
    """Validate a posix relative path stored in ``meta.json['files']``."""
    from memory.archive_shards import is_fact_archive_relative

    if not isinstance(relpath, str) or not relpath or "\\" in relpath or relpath.startswith("/"):
        return False
    if relpath in _SNAPSHOT_FILES:
        return True
    if is_fact_archive_relative(relpath):
        return True
    return cold_store.is_managed_relative(relpath)


def _collect_managed_relpaths(char_dir: Path) -> list[str]:
    """Return all currently existing managed flat files and archive shard files."""
    from memory.archive_shards import fact_archive_shard_relatives, is_fact_archive_relative

    relpaths: list[str] = []
    for fname in _SNAPSHOT_FILES:
        if (char_dir / fname).is_file():
            relpaths.append(fname)
    for rel in sorted(fact_archive_shard_relatives(str(char_dir))):
        if is_fact_archive_relative(rel) and (char_dir / rel).is_file():
            relpaths.append(rel)
    for rel in sorted(cold_store.shard_relatives(str(char_dir))):
        if cold_store.is_managed_relative(rel) and (char_dir / rel).is_file():
            relpaths.append(rel)
    return relpaths


def _snapshots_root(char_dir: Path) -> Path:
    return char_dir / _SNAPSHOTS_DIRNAME


def _count_snapshot_stats(char_dir: Path) -> dict[str, int]:
    persona_raw = _read_json_safe(char_dir / "persona.json", {})
    persona_count = 0
    if isinstance(persona_raw, dict):
        for ent, sec in persona_raw.items():
            if ent == _META_ENTITY or ent not in _CORE_ENTITIES or not isinstance(sec, dict):
                continue
            for entry in sec.get("facts") or []:
                if isinstance(entry, dict) and not (
                    entry.get("protected") or entry.get("source") == "character_card"
                ):
                    persona_count += 1
    reflections_raw = _read_json_safe(char_dir / "reflections.json", [])
    facts_raw = _read_json_safe(char_dir / "facts.json", [])
    return {
        "persona_count": persona_count,
        "reflections_count": len(reflections_raw) if isinstance(reflections_raw, list) else 0,
        "facts_count": len(facts_raw) if isinstance(facts_raw, list) else 0,
    }


def _snapshot_bucket(reason: object) -> str:
    """The quota a snapshot counts against: ``manual``, ``auto`` or ``sync``."""
    text = str(reason or "")
    if text == SYNC_DELETE_REASON:
        return "sync"
    return "auto" if text in AUTO_SNAPSHOT_REASONS else "manual"


def _read_metas(root: Path) -> list[tuple[Path, dict]]:
    out: list[tuple[Path, dict]] = []
    if not root.is_dir():
        return out
    for child in root.iterdir():
        if child.name.startswith(_DELETING_SNAPSHOT_PREFIX) or not child.is_dir():
            continue
        meta = _read_json_safe(child / "meta.json", {})
        out.append((child, meta if isinstance(meta, dict) else {}))
    return out


def _prune_old_snapshots_sync(
    root: Path,
    max_keep: int,
    *,
    auto_max_keep: int = MEMORY_BROWSER_AUTO_SNAPSHOT_MAX_KEEP,
    protect: Iterable[str] = (),
    bucket: str,
    newest: str,
    spare: int = 0,
) -> None:
    """Roll out the oldest snapshots of the bucket that just grew, and of no other.

    ``newest`` is the backup the caller relies on. It always stays, even when
    the clock was set back and its time sorts before the others. ``spare``
    lets the bucket hold that many more for now.

    A directory without readable metadata is a leftover of an interrupted
    write, not a backup: it takes no quota slot from the real ones.
    """
    protected = set(protect)
    limit = {"manual": max_keep, "auto": auto_max_keep, "sync": MEMORY_BROWSER_SYNC_SNAPSHOT_MAX_KEEP}[bucket]
    if limit <= 0:
        return
    if bucket == "sync":
        needed = _snapshots_needed_by_journaled_restores(root.parent)
        if needed is None:
            return  # Unknown, so nothing is rolled out this time.
        protected |= needed
    entries: list[tuple[str, Path]] = []
    for child, meta in _read_metas(root):
        if meta and child.name != newest and _snapshot_bucket(meta.get("reason")) == bucket:
            entries.append((str(meta.get("created_at") or "") or child.name, child))
    entries.sort(key=lambda pair: pair[0], reverse=True)
    for _, stale_dir in entries[limit + spare - 1:]:
        if stale_dir.name in protected:
            continue
        try:
            shutil.rmtree(stale_dir, ignore_errors=True)
        except Exception as exc:
            logger.debug("[MemorySnapshots] failed to prune %s: %s", stale_dir, exc)


def _drop_unused_sync_backups(root: Path, sync_for: dict, newest: str, protect: Iterable[str]) -> None:
    """Remove backups of synced deletions that never happened.

    Such a deletion was given up (the user changed their mind, a newer version
    replaced it, or the write failed), so the state it saved lived on. Leaving
    it in the bucket would cost an older backup its place.

    A deletion that did happen moved the confirmed base, and
    :func:`finish_sync_delete_rollout` took the mark off its backup. One that
    still has the mark and rests on the very base in force now was not applied.
    Anything else counts as used, whatever its version number says: a server can
    restart its numbering, and a crash can come between the write and the mark.
    """
    if sync_for["base"] is None:
        return
    needed = _snapshots_needed_by_journaled_restores(root.parent)
    if needed is None:
        return
    keep = {newest, *protect, *needed}
    for child, meta in _read_metas(root):
        if (child.name not in keep and meta.get("reason") == SYNC_DELETE_REASON
                and meta.get("pending_sync") == sync_for):
            shutil.rmtree(child, ignore_errors=True)


def count_sync_backups_as_used(character_name: str, *, memory_dir: Path) -> None:
    """The base moved on: no backup taken before that may be taken for one of a deletion given up."""
    for child, meta in _read_metas(_snapshots_root(Path(memory_dir) / character_name)):
        if meta.pop("pending_sync", None) is not None:
            atomic_write_json(str(child / "meta.json"), meta, indent=2, ensure_ascii=False)


def finish_sync_delete_rollout(character_name: str, snapshot_id: str, *, memory_dir: Path) -> None:
    """Once the deletion is on disk, count its backup as used and bring the bucket back to its quota."""
    root = _snapshots_root(Path(memory_dir) / character_name)
    try:
        count_sync_backups_as_used(character_name, memory_dir=memory_dir)
        _prune_old_snapshots_sync(
            root, MEMORY_BROWSER_SNAPSHOT_MAX_KEEP,
            bucket="sync", newest=snapshot_id,
        )
    except OSError as exc:
        # One backup too many is harmless; the next deletion rolls it out.
        logger.debug("[MemorySnapshots] sync backup rollout deferred: %s", exc)


def list_snapshots(
    character_name: str,
    *,
    memory_dir: Path | None = None,
    include_pending_deletions: bool = False,
) -> list[dict[str, Any]]:
    """Synchronously list available safety snapshots for a character (newest first).

    ``include_pending_deletions`` adds the snapshots whose deletion was cut
    short, marked ``pending_delete``; they can only be deleted again.
    """
    base = Path(memory_dir) if memory_dir is not None else Path(get_config_manager().memory_dir)
    root = _snapshots_root(base / character_name)
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for child in root.iterdir():
        pending_delete = child.name.startswith(_DELETING_SNAPSHOT_PREFIX)
        if (pending_delete and not include_pending_deletions) or not child.is_dir():
            continue
        meta = _read_json_safe(child / "meta.json", None)
        if pending_delete:
            # The metadata may already be gone; the directory name is enough.
            meta = meta if isinstance(meta, dict) else {}
            snap_id = child.name.removeprefix(_DELETING_SNAPSHOT_PREFIX)
            if (root / snap_id).is_dir():
                # Listed under its own name, and deleting that clears both.
                continue
        elif isinstance(meta, dict):
            snap_id = str(meta.get("snapshot_id") or child.name)
        else:
            continue
        if not _SAFE_SNAPSHOT_ID_RE.match(snap_id):
            continue
        out.append({
            **({"pending_delete": True} if pending_delete else {}),
            "snapshot_id": snap_id,
            "label": str(meta.get("label") or snap_id),
            "reason": str(meta.get("reason") or "manual"),
            "created_at": str(meta.get("created_at") or ""),
            "files": list(meta.get("files") or []),
            "stats": meta.get("stats") if isinstance(meta.get("stats"), dict) else {},
        })
    out.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    return out


def _recent_snapshot_meta(root: Path, reason: str, now: datetime, within_seconds: float) -> dict | None:
    """Newest snapshot of ``reason`` created less than ``within_seconds`` ago."""
    best: tuple[datetime, dict] | None = None
    for child, meta in _read_metas(root):
        if meta.get("reason") != reason or not isinstance(meta.get("files"), list):
            continue
        try:
            created = datetime.fromisoformat(str(meta.get("created_at") or ""))
        except ValueError:
            continue
        age = (now - created).total_seconds()
        if age < 0 or age >= within_seconds:
            continue
        if str(meta.get("snapshot_id") or "") != child.name:
            continue
        if best is None or created > best[0]:
            best = (created, meta)
    return best[1] if best else None


def _snapshot_matches_live_files(char_dir: Path, snapshot_id: str, managed: list[str]) -> bool:
    """True when ``snapshot_id`` already captures the exact current content of ``managed``."""
    try:
        _meta, recorded_files, staged = _load_snapshot_source(char_dir, snapshot_id)
    except (FileNotFoundError, ValueError, OSError):
        return False
    if set(recorded_files) != set(managed):
        return False
    try:
        return all(
            content_fingerprint(staged[relpath]) == content_fingerprint((char_dir / relpath).read_bytes())
            for relpath in managed
        )
    except OSError:
        return False


def _snapshot_entries(staged: dict[str, bytes]) -> set[tuple[str, str, str, str]]:
    """``(kind, subject, id, text)`` of every entry in the active files of a stored snapshot.

    Rows from before entries had ids are named the way sync names them.
    """
    from memory.archive_shards import is_fact_archive_relative
    from memory.long_term_sync import _entry_id

    rows: list[tuple[str, Any, Any]] = []
    for relpath, raw in staged.items():
        if relpath == "persona.json":
            data = json.loads(raw.decode("utf-8"))
            for subject, section in (data.items() if isinstance(data, dict) else ()):
                facts = section.get("facts") if isinstance(section, dict) else None
                rows += [("persona", subject, row if isinstance(row, dict) else {"text": str(row)})
                         for row in (facts if isinstance(facts, list) else ())]
        elif relpath in ("reflections.json", "facts.json", "facts_archive.json") or is_fact_archive_relative(relpath):
            data = json.loads(raw.decode("utf-8"))
            kind = "reflection" if relpath == "reflections.json" else "fact"
            rows += [(kind, row.get("entity"), row) for row in (data if isinstance(data, list) else ())
                     if isinstance(row, dict)]
    return {
        (kind, subject, _entry_id(subject, row), row["text"]) for kind, subject, row in rows
        if isinstance(subject, str) and isinstance(row.get("text"), str) and isinstance(row.get("id") or "", str)
    }


def _snapshot_holding_entries(
    char_dir: Path, root: Path, now: datetime, entries: Iterable[tuple[str, str, str, str]],
) -> dict | None:
    """The oldest recent sync-deletion backup that can bring back every one of ``entries``."""
    wanted = set(entries)
    if not wanted:
        return None
    recent: list[tuple[datetime, dict]] = []
    for child, meta in _read_metas(root):
        if meta.get("reason") != SYNC_DELETE_REASON or str(meta.get("snapshot_id") or "") != child.name:
            continue
        try:
            created = datetime.fromisoformat(str(meta.get("created_at") or ""))
        except ValueError:
            continue
        if 0 <= (now - created).total_seconds() < SYNC_DELETE_REUSE_SECONDS:
            recent.append((created, meta))
    for _created, meta in sorted(recent, key=lambda item: item[0]):
        try:
            _meta, _files, staged = _load_snapshot_source(char_dir, meta["snapshot_id"])
        except (FileNotFoundError, ValueError, OSError):
            continue
        if wanted <= _snapshot_entries(staged):
            return meta
    return None


def create_snapshot_sync(
    character_name: str,
    *,
    label: str = "",
    reason: str = "manual",
    memory_dir: Path | None = None,
    max_keep: int = MEMORY_BROWSER_SNAPSHOT_MAX_KEEP,
    auto_max_keep: int = MEMORY_BROWSER_AUTO_SNAPSHOT_MAX_KEEP,
    protect: Iterable[str] = (),
    reuse_if_holds: Iterable[tuple[str, str, str, str]] = (),
    defer_rollout: bool = False,
    sync_for: dict | None = None,
) -> dict[str, Any]:
    """Synchronously create a safety snapshot of core long-term memory JSON files.

    A ``pre_merge`` request within ``PRE_MERGE_REUSE_SECONDS`` of the previous
    one returns that snapshot instead of taking a new one. A
    ``pre_sync_delete`` request reuses the last one of its kind when every
    live managed file still matches it (ignoring vectors), so retries take no
    new slot. ``defer_rollout``
    keeps one snapshot over the quota until ``finish_sync_delete_rollout``,
    so a write that fails afterwards costs no older backup. With
    ``reuse_if_holds``, the entries (``(kind, subject, id, text)``) a small
    deletion is about to remove, it also
    reuses one from the last ``SYNC_DELETE_REUSE_SECONDS`` that holds them all,
    so routine deletions do not roll out the backup of a larger loss.
    ``sync_for`` names the ``grant`` and the confirmed ``base`` the deletion
    would be applied to; backups of deletions that were given up on that same
    base make room first.
    ``protect`` names snapshot ids pruning must leave alone (the one a restore
    is reading).
    """
    base = Path(memory_dir) if memory_dir is not None else Path(get_config_manager().memory_dir)
    char_dir = base / character_name
    char_dir.mkdir(parents=True, exist_ok=True)
    root = _snapshots_root(char_dir)
    root.mkdir(parents=True, exist_ok=True)

    now = datetime.now()
    clean_reason = str(reason or "manual")[:32]
    if clean_reason == "pre_merge":
        recent = _recent_snapshot_meta(root, clean_reason, now, PRE_MERGE_REUSE_SECONDS)
        if recent is not None:
            return recent

    # Compression changes the source bytes. Resolve retirement before
    # creating any output so an unreadable receipt cannot revive old rows
    # or leave a partially written snapshot behind.
    managed = []
    for relpath in _collect_managed_relpaths(char_dir):
        receipt = LEGACY_ARCHIVE_RECEIPTS.get(relpath)
        if receipt and not safe_to_export_flat_archive(char_dir / relpath, (char_dir / receipt).parent):
            continue
        managed.append(relpath)

    if clean_reason == SYNC_DELETE_REASON:
        # An identical state needs no second backup, however long a failed write keeps retrying.
        reused = _recent_snapshot_meta(root, clean_reason, now, float("inf"))
        if reused is None or not _snapshot_matches_live_files(char_dir, reused["snapshot_id"], managed):
            reused = _snapshot_holding_entries(char_dir, root, now, reuse_if_holds)
        if reused is not None:
            if sync_for:
                _drop_unused_sync_backups(root, sync_for, reused["snapshot_id"], protect)
            return reused

    snap_id = f"snap_{now.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(3)}"
    snap_dir = root / snap_id
    try:
        snap_dir.mkdir(parents=True, exist_ok=True)
        copied_files: list[str] = []
        for relpath in managed:
            src = char_dir / relpath
            if src.is_file():
                data = src.read_bytes()
                dst = snap_dir / (relpath + _COMPRESSED_SUFFIX)
                dst.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(str(dst), _encode_for_storage(data))
                copied_files.append(relpath)

        clean_label = str(label or "").strip()[:80]
        if not clean_label:
            clean_label = now.strftime("%Y-%m-%d %H:%M")

        meta = {
            "snapshot_id": snap_id,
            "character_name": character_name,
            "label": clean_label,
            "reason": clean_reason,
            "created_at": now.isoformat(),
            "format": _STORAGE_FORMAT,
            "files": copied_files,
            "stats": _count_snapshot_stats(char_dir),
            **({"pending_sync": sync_for} if sync_for else {}),
        }
        atomic_write_json(str(snap_dir / "meta.json"), meta, indent=2, ensure_ascii=False)
    except BaseException:
        # Callers retry on their own; a failed attempt must leave nothing behind.
        shutil.rmtree(snap_dir, ignore_errors=True)
        raise
    if sync_for:
        _drop_unused_sync_backups(root, sync_for, snap_id, protect)
    _prune_old_snapshots_sync(root, max_keep=max_keep, auto_max_keep=auto_max_keep, protect=protect,
                              bucket=_snapshot_bucket(clean_reason), newest=snap_id, spare=int(defer_rollout))
    return meta


# ── Delete ────────────────────────────────────────────────────────────────


def _unfinished_restore_snapshot_ids(char_dir: Path, records: Iterable[dict]) -> set[str]:
    """Snapshots the restores in ``records`` still need: the source and the pre-restore backup.

    ``records`` is the part of the journal a replay would still run. A restore
    recorded there as completed or cancelled needs neither.
    """
    settled = _restore_outcomes(char_dir, _COMPLETED_RESTORES_FILENAME) | _voided_restores(char_dir)
    needed: set[str] = set()
    for record in records:
        payload = record.get("payload")
        if record.get("type") != EVT_MEMORY_SNAPSHOT_RESTORED or not isinstance(payload, dict):
            continue
        pre_id = payload.get("pre_restore_snapshot_id")
        if pre_id not in settled:
            needed.update(item for item in (payload.get("snapshot_id"), pre_id) if isinstance(item, str))
    return needed


def _snapshots_needed_by_journaled_restores(char_dir: Path) -> set[str] | None:
    """Snapshots any unsettled restore in the event journal refers to; None if it is unreadable.

    Reads without the event-log lock, which a sync write already holds here,
    and covers the whole journal: a later write can move the sentinel past a
    restore that never finished.
    """
    from memory.event_log import _EVENTS_FILENAME, _iter_journal_lines

    path = char_dir / _EVENTS_FILENAME
    if not path.is_file():
        return set()
    try:
        records = [rec for _lineno, _raw, rec in _iter_journal_lines(str(path)) if rec is not None]
    except (OSError, UnicodeDecodeError):
        return None
    return _unfinished_restore_snapshot_ids(char_dir, records)


def _delete_snapshot_sync(character_name: str, snapshot_id: str, *, memory_dir: Path, event_log) -> bool:
    """Delete one snapshot; False when there is nothing left to delete."""
    char_dir = memory_dir.resolve() / character_name
    root = _snapshots_root(char_dir)
    snap_dir = _resolve_snapshot_dir(char_dir, snapshot_id)
    deleting = root / (_DELETING_SNAPSHOT_PREFIX + snapshot_id)
    # Never rename or remove anything through a link out of the snapshots folder.
    if snap_dir != root / snapshot_id or deleting.resolve() != deleting:
        raise ValueError("Invalid snapshot directory")

    if snap_dir.is_dir():
        # Only what lies past the sentinel can be replayed. Reading the
        # sentinel first errs towards a longer tail if a write lands between.
        sentinel = event_log.read_sentinel(character_name)
        tail = event_log.read_since(character_name, sentinel)
        if snapshot_id in _unfinished_restore_snapshot_ids(char_dir, tail):
            raise SnapshotInUseError("snapshot_in_use")
        if deleting.is_dir():
            # A sync client can bring the directory back while an earlier
            # cleanup is still pending.
            shutil.rmtree(deleting)
        snap_dir.rename(deleting)
    elif not deleting.is_dir():
        return False

    shutil.rmtree(deleting)
    return True


# ── Restore ───────────────────────────────────────────────────────────────


def _resolve_snapshot_dir(char_dir: Path, snapshot_id: str) -> Path:
    if not _SAFE_SNAPSHOT_ID_RE.fullmatch(str(snapshot_id or "")):
        raise ValueError("Invalid snapshot_id")
    root = _snapshots_root(char_dir)
    snap_dir = (root / snapshot_id).resolve()
    try:
        snap_dir.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError("Invalid snapshot path") from exc
    return snap_dir


def _load_snapshot_source(char_dir: Path, snapshot_id: str) -> tuple[dict, list[str], dict[str, bytes]]:
    """Read and validate a snapshot: ``(meta, files, stored bytes per file)``.

    Stored bytes are the decompressed JSON (vectors empty for format 2, as
    copied for format 1). Raises ValueError / FileNotFoundError on anything
    that would make the restore incomplete.
    """
    snap_dir = _resolve_snapshot_dir(char_dir, snapshot_id)
    meta = _read_json_safe(snap_dir / "meta.json", None)
    if not snap_dir.is_dir() or not isinstance(meta, dict):
        raise FileNotFoundError(f"Snapshot not found: {snapshot_id}")

    # Validate meta['files'] strictly (allow explicit [], reject missing/invalid).
    raw_files = meta.get("files")
    if not isinstance(raw_files, list):
        raise ValueError(f"Snapshot manifest missing valid files list: {snapshot_id}")
    recorded_files: list[str] = []
    for entry in raw_files:
        if not isinstance(entry, str) or not _is_allowed_snapshot_relpath(entry):
            raise ValueError(f"Snapshot manifest contains invalid file entry: {entry!r}")
        if entry not in recorded_files:
            recorded_files.append(entry)

    compressed = meta.get("format") == _STORAGE_FORMAT
    staged: dict[str, bytes] = {}
    for relpath in recorded_files:
        stored_name = relpath + _COMPRESSED_SUFFIX if compressed else relpath
        snap_file = (snap_dir / stored_name).resolve()
        try:
            snap_file.relative_to(snap_dir)
        except ValueError as exc:
            raise ValueError(f"Invalid snapshot file path: {relpath}") from exc
        if not snap_file.is_file():
            raise FileNotFoundError(f"Snapshot file missing: {snapshot_id}/{relpath}")
        raw = snap_file.read_bytes()
        if compressed:
            try:
                raw = gzip.decompress(raw)
            except (OSError, EOFError) as exc:
                raise ValueError(f"Snapshot file corrupt: {snapshot_id}/{relpath}") from exc
        # Validate JSON integrity before modifying live memory.
        if relpath.endswith(".json"):
            json.loads(raw.decode("utf-8"))
        staged[relpath] = raw
    return meta, recorded_files, staged


def _swap_live_files(
    char_dir: Path,
    target_bytes: dict[str, bytes],
    orig_bytes: dict[str, bytes],
    all_targets: list[str],
    rollback_errors: list | None = None,
) -> tuple[list[str], list[str]]:
    """Write ``target_bytes`` and delete every other target; roll back on failure.

    Rollback failures are logged and, when ``rollback_errors`` is given,
    appended to it, so the caller can tell a clean rollback from a partial one.
    """
    touched: list[str] = []
    restored: list[str] = []
    removed: list[str] = []
    try:
        for relpath in all_targets:
            target_file = char_dir / relpath
            if relpath in target_bytes:
                target_file.parent.mkdir(parents=True, exist_ok=True)
                touched.append(relpath)
                atomic_write_bytes(str(target_file), target_bytes[relpath])
                restored.append(relpath)
            elif target_file.is_file():
                touched.append(relpath)
                try:
                    os.remove(target_file)
                    removed.append(relpath)
                except FileNotFoundError:
                    # Already absent: matches desired post-restore state.
                    pass
    except Exception:
        # Roll back every modified or deleted file before propagating failure.
        for relpath in reversed(touched):
            target_file = char_dir / relpath
            try:
                if relpath in orig_bytes:
                    target_file.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write_bytes(str(target_file), orig_bytes[relpath])
                elif target_file.is_file():
                    os.remove(target_file)
            except OSError as rb_exc:
                logger.warning("[MemorySnapshots] rollback failed for %s: %s", relpath, rb_exc)
                if rollback_errors is not None:
                    rollback_errors.append(rb_exc)
        raise
    return restored, removed


def _advance_view_generation(char_dir: Path) -> None:
    # Readers that span the swap then retry instead of mixing two states.
    from memory.long_term_sync import advance_view_generation
    advance_view_generation(char_dir)


def _drop_thread_locked_caches(character_name: str, fact_store, directives_manager) -> None:
    if fact_store is not None:
        facts_cache = getattr(fact_store, "_facts", None)
        if isinstance(facts_cache, dict):
            facts_cache.pop(character_name, None)
    if directives_manager is not None:
        dm_cache = getattr(directives_manager, "_cache", None)
        if isinstance(dm_cache, dict):
            dm_cache.pop(character_name, None)
        dm_stat = getattr(directives_manager, "_cache_stat", None)
        if isinstance(dm_stat, dict):
            dm_stat.pop(character_name, None)


def _enter_thread_locks(stack: ExitStack, character_name: str, fact_store, directives_manager) -> None:
    if fact_store is not None and callable(getattr(fact_store, "_get_lock", None)):
        stack.enter_context(fact_store._get_lock(character_name))
    if directives_manager is not None and callable(getattr(directives_manager, "_get_lock", None)):
        stack.enter_context(directives_manager._get_lock(character_name))


def _restore_snapshot_files_sync(
    character_name: str,
    snapshot_id: str,
    *,
    memory_dir: Path,
    max_keep: int = MEMORY_BROWSER_SNAPSHOT_MAX_KEEP,
    auto_max_keep: int = MEMORY_BROWSER_AUTO_SNAPSHOT_MAX_KEEP,
    fact_store=None,
    directives_manager=None,
    event_log=None,
    progress: dict[str, Any] | None = None,
) -> dict[str, Any]:
    char_dir = memory_dir / character_name
    # Read and validate ALL recorded snapshot files BEFORE creating pre_restore.
    meta, recorded_files, staged = _load_snapshot_source(char_dir, snapshot_id)

    payload: dict[str, Any] = {}
    plan: dict[str, Any] = {}
    failure: Exception | None = None

    with ExitStack() as lock_stack:
        def _load(_name: str) -> dict[str, Any]:
            # Runs first inside record_and_save, under the event-log lock and
            # before the append: the payload is completed here, from the
            # live files as they are right now. The thread-level store locks
            # stay held through the swap so concurrent FactStore /
            # UserDirectives writers cannot flush stale state over it.
            _enter_thread_locks(lock_stack, character_name, fact_store, directives_manager)
            pre_backup = create_snapshot_sync(
                character_name,
                label=f"Auto backup before restoring {meta.get('label') or snapshot_id}",
                reason="pre_restore",
                memory_dir=memory_dir,
                max_keep=max_keep,
                auto_max_keep=auto_max_keep,
                protect=(snapshot_id,),
            )
            current_managed = _collect_managed_relpaths(char_dir)
            # An explicit restore of an old archive supersedes the matching
            # migration receipt, even when the restored bytes are identical.
            # Journal the deletion for rollback and replay. A snapshot is
            # never allowed to supply a receipt of its own.
            current_managed.extend(
                receipt for source, receipt in LEGACY_ARCHIVE_RECEIPTS.items()
                if source in recorded_files and (char_dir / receipt).is_file()
            )
            orig_bytes = {rel: (char_dir / rel).read_bytes() for rel in current_managed}
            donors = _vector_donors(orig_bytes.values())
            target_bytes = {rel: _materialize(staged[rel], donors) for rel in recorded_files}
            all_targets = list(dict.fromkeys([*recorded_files, *current_managed]))
            target_fps: dict[str, str | None] = {rel: None for rel in all_targets}
            target_fps.update({rel: content_fingerprint(staged[rel]) for rel in recorded_files})
            pre_fps: dict[str, str | None] = {rel: None for rel in all_targets}
            pre_fps.update({rel: content_fingerprint(raw) for rel, raw in orig_bytes.items()})
            payload.update({
                "snapshot_id": snapshot_id,
                "target_files": target_fps,
                "pre_restore_snapshot_id": pre_backup["snapshot_id"],
                "pre_restore_files": pre_fps,
            })
            plan.update({
                "pre_backup": pre_backup,
                "orig_bytes": orig_bytes,
                "target_bytes": target_bytes,
                "all_targets": all_targets,
            })
            return plan

        def _save(_name: str, view: dict[str, Any]) -> None:
            # Runs after the event was appended.
            _advance_view_generation(char_dir)
            rollback_errors = view.setdefault("rollback_errors", [])
            try:
                restored, removed = _swap_live_files(
                    char_dir, view["target_bytes"], view["orig_bytes"], view["all_targets"],
                    rollback_errors=rollback_errors,
                )
            except Exception:
                if rollback_errors:
                    # Some files may be left at the target: no cache may keep
                    # serving the old ones, and the event stays for replay.
                    if progress is not None:
                        progress["dirty"] = True
                    _drop_thread_locked_caches(character_name, fact_store, directives_manager)
                raise
            view["swapped"] = True
            if progress is not None:
                # The files are replaced from here on, even if the sentinel
                # write after this callback fails.
                progress["swapped"] = True
            view["restored_files"] = restored
            view["removed_files"] = [name for name in removed if name not in LEGACY_ARCHIVE_RECEIPTS.values()]
            _record_restore_outcome(char_dir, payload, _COMPLETED_RESTORES_FILENAME)
            _drop_thread_locked_caches(character_name, fact_store, directives_manager)

        if event_log is None:
            _save(character_name, _load(character_name))
        else:
            sentinel_before = event_log.read_sentinel(character_name)
            try:
                event_log.record_and_save(
                    character_name,
                    EVT_MEMORY_SNAPSHOT_RESTORED,
                    payload,
                    sync_load_view=_load,
                    sync_mutate_view=lambda _view: None,
                    sync_save_view=_save,
                )
            except Exception as exc:
                failure = exc

    if failure is not None:
        if plan.get("swapped"):
            # Only the sentinel write after the swap failed. The files are
            # restored and the event left behind is a no-op on replay (every
            # file already at the target), so this is a successful restore.
            logger.warning(
                "[MemorySnapshots] %s: restored %s, but recording its completion failed: %s",
                character_name, snapshot_id, failure,
            )
        else:
            # Outside the store locks: voiding takes the event-log lock, which
            # is always taken before them.
            if not plan.get("rollback_errors"):
                # The user is told the restore failed and the files are as
                # they were (never touched, or rolled back cleanly): the event,
                # if its line made it to disk, must not finish it later.
                _void_restore_event(event_log, character_name, sentinel_before, payload, char_dir)
            raise failure

    return {
        "restored_snapshot_id": snapshot_id,
        "restored_label": str(meta.get("label") or snapshot_id),
        "pre_restore_snapshot_id": plan["pre_backup"]["snapshot_id"],
        "restored_files": plan.get("restored_files", []),
        "removed_files": plan.get("removed_files", []),
        "restored_at": datetime.now().isoformat(),
    }


# Durable outcome lists in the snapshots folder, keyed by each restore's
# pre-restore snapshot id: restores that failed and were rolled back
# (voided), and restores whose swap completed (completed).
_VOIDED_RESTORES_FILENAME = "voided_restores.json"
_COMPLETED_RESTORES_FILENAME = "completed_restores.json"


def _restore_outcomes(char_dir: Path, filename: str) -> set[str]:
    data = _read_json_safe(_snapshots_root(char_dir) / filename, [])
    return {item for item in data if isinstance(item, str)} if isinstance(data, list) else set()


def _restore_ids_in_journal(char_dir: Path) -> set[str] | None:
    """Pre-restore ids of every restore record still in the event journal; None if unreadable."""
    from memory.event_log import _EVENTS_FILENAME, _iter_journal_lines

    path = char_dir / _EVENTS_FILENAME
    if not path.is_file():
        return set()
    ids: set[str] = set()
    try:
        for _lineno, _raw, rec in _iter_journal_lines(str(path)):
            if rec is None or rec.get("type") != EVT_MEMORY_SNAPSHOT_RESTORED:
                continue
            payload = rec.get("payload")
            pre_id = payload.get("pre_restore_snapshot_id") if isinstance(payload, dict) else None
            if isinstance(pre_id, str):
                ids.add(pre_id)
    except (OSError, UnicodeDecodeError):
        return None
    return ids


def _mark_restore_outcome(char_dir: Path, pre_restore_id: str, filename: str) -> None:
    """Add an id; ids are dropped only once their restore record left the journal.

    An outcome must outlive every replay that can still read its restore
    record, so the list is trimmed against the journal, never by count.
    Compaction keeps few restore records, which bounds it.
    """
    path = _snapshots_root(char_dir) / filename
    data = _read_json_safe(path, [])
    ids = [item for item in data if isinstance(item, str)] if isinstance(data, list) else []
    in_journal = _restore_ids_in_journal(char_dir)
    if in_journal is not None:
        ids = [item for item in ids if item in in_journal]
    if pre_restore_id not in ids:
        ids.append(pre_restore_id)
    atomic_write_json(str(path), ids, ensure_ascii=False)


_RESTORE_OUTCOME_RETRY_DELAY_SECONDS = 0.2


def _record_restore_outcome(char_dir: Path, payload: dict, filename: str) -> bool:
    """Best-effort mark; a failed write is retried once after a short pause.

    The pause, taken only for errors that may be a brief lock (an
    antivirus scan, a sync client), gives it a chance to clear. Returns
    whether the mark was written.
    """
    pre_id = payload.get("pre_restore_snapshot_id")
    if not isinstance(pre_id, str):
        return False
    for attempt in (1, 2):
        try:
            _mark_restore_outcome(char_dir, pre_id, filename)
            return True
        except Exception as exc:
            if attempt == 2:
                logger.warning("[MemorySnapshots] could not record restore outcome %s: %s", filename, exc)
            elif isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in (5, 32):
                # Possibly a brief lock (antivirus, sync client): give it a moment.
                time.sleep(_RESTORE_OUTCOME_RETRY_DELAY_SECONDS)
    return False


def _voided_restores(char_dir: Path) -> set[str]:
    """Pre-restore snapshot ids of restores that failed and were rolled back."""
    return _restore_outcomes(char_dir, _VOIDED_RESTORES_FILENAME)


def _is_voided(char_dir: Path, payload: dict) -> bool:
    pre_id = payload.get("pre_restore_snapshot_id")
    return isinstance(pre_id, str) and pre_id in _voided_restores(char_dir)


def _is_completed(char_dir: Path, payload: dict) -> bool:
    pre_id = payload.get("pre_restore_snapshot_id")
    return isinstance(pre_id, str) and pre_id in _restore_outcomes(char_dir, _COMPLETED_RESTORES_FILENAME)


def make_restore_completed_check(character_dir) -> Callable[[dict], bool]:
    """``(record) -> bool`` for compaction: a restore record whose swap completed."""
    completed = _restore_outcomes(Path(character_dir), _COMPLETED_RESTORES_FILENAME)

    def _completed(record: dict) -> bool:
        payload = record.get("payload") if isinstance(record, dict) else None
        pre_id = payload.get("pre_restore_snapshot_id") if isinstance(payload, dict) else None
        return isinstance(pre_id, str) and pre_id in completed

    return _completed


def make_restore_cancelled_check(character_dir) -> Callable[[dict], bool]:
    """``(record) -> bool`` for compaction: a restore record that was cancelled."""
    voided = _voided_restores(Path(character_dir))

    def _cancelled(record: dict) -> bool:
        payload = record.get("payload") if isinstance(record, dict) else None
        pre_id = payload.get("pre_restore_snapshot_id") if isinstance(payload, dict) else None
        return isinstance(pre_id, str) and pre_id in voided

    return _cancelled


def _void_restore_event(
    event_log, character_name: str, sentinel_before, payload: dict, char_dir: Path,
) -> None:
    """Cancel a restore whose files were never touched or were rolled back cleanly.

    The cancellation is written down (voided_restores.json in the snapshots
    folder); the replay handler and the tail cut then treat the event as a
    no-op, wherever replay starts, and unapplied events in front of it are
    still replayed in order. Only if that write fails is the sentinel moved
    onto the event instead: a compare-and-set through apply_and_advance with
    a no-op step, while the sentinel is still where it was before the append
    and only when this very event (matched by its pre-restore snapshot id)
    is the whole tail; otherwise the event is left for replay to judge. Never raises; the original error is what
    the caller reports.
    """
    try:
        if not isinstance(payload.get("pre_restore_snapshot_id"), str):
            # Failed before the payload was complete: no event was written.
            return
        if _record_restore_outcome(char_dir, payload, _VOIDED_RESTORES_FILENAME):
            logger.info(
                "[MemorySnapshots] %s: failed restore of %s cancelled; replay leaves it",
                character_name, payload.get("snapshot_id"),
            )
            return
        tail = event_log.read_since(character_name, sentinel_before)
        if not any(
            rec.get("type") == EVT_MEMORY_SNAPSHOT_RESTORED
            and (rec.get("payload") or {}).get("pre_restore_snapshot_id")
            == payload.get("pre_restore_snapshot_id")
            for rec in tail
        ):
            # The event never reached the journal; nothing is left to replay.
            return
        # Only when this restore is the whole tail: moving the sentinel past
        # anything else would drop unapplied events in front of it for good.
        record = tail[0] if len(tail) == 1 else None
        if (
            record is None
            or record.get("type") != EVT_MEMORY_SNAPSHOT_RESTORED
            or (record.get("payload") or {}).get("pre_restore_snapshot_id")
            != payload.get("pre_restore_snapshot_id")
        ):
            logger.warning(
                "[MemorySnapshots] %s: could not record the cancellation of failed restore %s; "
                "its event is left for replay, which may finish it on the next start",
                character_name, payload.get("snapshot_id"),
            )
            return
        event_log.apply_and_advance(
            character_name, record.get("event_id"), lambda: False,
            expected_sentinel=sentinel_before,
        )
        logger.info(
            "[MemorySnapshots] %s: failed restore of %s rolled back; its event will not replay",
            character_name, payload.get("snapshot_id"),
        )
    except Exception as exc:
        logger.warning(
            "[MemorySnapshots] %s: could not void the failed restore event: %s", character_name, exc,
        )


def _rebuild_fact_index_sync(character_name: str, char_dir: Path, fact_store) -> None:
    time_indexed = getattr(fact_store, "_time_indexed", None) if fact_store is not None else None
    if time_indexed is None or not callable(getattr(time_indexed, "rebuild_fact_index", None)):
        return
    raw = _read_json_safe(char_dir / "facts.json", [])
    from memory.archive_shards import read_fact_archive_sync
    from memory.facts._shared import _fact_scoped_identity

    archived = read_fact_archive_sync(
        str(char_dir), strict=False, identity_fn=_fact_scoped_identity,
    )
    time_indexed.rebuild_fact_index(
        character_name,
        [*(raw if isinstance(raw, list) else []), *(archived if isinstance(archived, list) else [])],
    )


_RESTORE_DONE = "done"              # every file at the target version
_RESTORE_INTERRUPTED = "interrupted"  # each file at target or pre, not all target
_RESTORE_CHANGED = "changed"        # some file at neither: changed after the restore


def _retired_archive_receipts(target: dict) -> set[str]:
    return {
        receipt for source, receipt in LEGACY_ARCHIVE_RECEIPTS.items()
        if target.get(source) is not None and receipt in target and target[receipt] is None
    }


def _restore_payload_parts(payload: dict) -> tuple[str, dict, dict] | None:
    snapshot_id = payload.get("snapshot_id")
    target = payload.get("target_files")
    pre = payload.get("pre_restore_files")
    if (
        not isinstance(snapshot_id, str)
        or not isinstance(target, dict)
        or not isinstance(pre, dict)
    ):
        return None
    receipts = _retired_archive_receipts(target)
    if not all(_is_allowed_snapshot_relpath(rel) or (rel in receipts and isinstance(pre.get(rel), str))
               for rel in (*target, *pre)):
        return None
    return snapshot_id, target, pre


def _compare_with_restore(char_dir: Path, target: dict, pre: dict):
    """``(state, live bytes, current fingerprints, relpaths)`` of the managed files."""
    live = {rel: (char_dir / rel).read_bytes() for rel in _collect_managed_relpaths(char_dir)}
    for receipt in _retired_archive_receipts(target):
        if (char_dir / receipt).is_file():
            live[receipt] = (char_dir / receipt).read_bytes()
    relpaths = set(live) | set(target) | set(pre)
    current = {rel: content_fingerprint(live[rel]) if rel in live else None for rel in relpaths}
    if any(current[rel] not in (target.get(rel), pre.get(rel)) for rel in relpaths):
        state = _RESTORE_CHANGED
    elif all(current[rel] == target.get(rel) for rel in relpaths):
        state = _RESTORE_DONE
    else:
        state = _RESTORE_INTERRUPTED
    return state, live, current, relpaths


def _load_matching_snapshot(char_dir: Path, snapshot_id: str, target: dict):
    """``(files, stored bytes)`` when the snapshot can still produce ``target``, else None."""
    try:
        _meta, recorded_files, staged = _load_snapshot_source(char_dir, snapshot_id)
    except (FileNotFoundError, ValueError, OSError):
        return None
    expected = {rel for rel, fp in target.items() if fp is not None}
    if set(recorded_files) != expected or any(
        content_fingerprint(staged[rel]) != target[rel] for rel in recorded_files
    ):
        return None
    return recorded_files, staged


def make_snapshot_restore_in_effect(*, memory_dir_fn: Callable[[], Any] | None = None):
    """Build the Reconciler tail-cut check for ``memory.snapshot_restored``.

    True when the restore is in effect or replay will finish it: every file
    at the target, some file changed after it, or an interrupted swap whose
    snapshot can still produce the target. Only then are the unapplied
    events in front of it obsolete. A restore that never got going and
    cannot be finished (its snapshot gone) leaves the files as they were,
    so those events must still be replayed. Read-only.
    """

    def _in_effect(name: str, payload: dict) -> bool:
        parts = _restore_payload_parts(payload)
        if parts is None:
            return False
        snapshot_id, target, pre = parts
        memory_dir = Path(memory_dir_fn() if memory_dir_fn is not None else get_config_manager().memory_dir)
        char_dir = memory_dir / name
        if not char_dir.is_dir() or _is_voided(char_dir, payload):
            return False
        try:
            state, _live, _current, _relpaths = _compare_with_restore(char_dir, target, pre)
        except OSError:
            return False
        if state == _RESTORE_DONE:
            return True
        # A completed swap, written down when it happened, is in effect
        # whatever the files look like now (changed since, or a file put back
        # to its old version). Without that record, files at neither version
        # may never have been restored at all, so they do not count.
        if _is_completed(char_dir, payload):
            return True
        if state == _RESTORE_CHANGED:
            return False
        return _load_matching_snapshot(char_dir, snapshot_id, target) is not None

    return _in_effect


def make_snapshot_restore_handler(
    *,
    persona_manager=None,
    fact_store=None,
    reflection_engine=None,
    directives_manager_fn: Callable[[], Any] | None = None,
    memory_dir_fn: Callable[[], Any] | None = None,
):
    """Build the ``memory.snapshot_restored`` replay handler.

    Each managed file is compared with the restore's target version and with
    the version it replaced (fingerprints in the payload, vectors ignored):

      - every file at one of the two, not all at the target: the swap was
        interrupted, so the remaining files are copied from the snapshot;
      - all at the target, or any file at neither (changed after the
        restore): nothing is done;
      - snapshot gone or unreadable: logged and skipped.

    Never raises for those outcomes, so one restore cannot pause replay.
    A write error while finishing the copy does raise, after rolling back,
    and the event is retried on the next start.
    """

    def _directives():
        if directives_manager_fn is not None:
            return directives_manager_fn()
        try:
            from memory.user_directives import get_user_directives_manager
            return get_user_directives_manager()
        except Exception:
            return None

    def _apply(name: str, payload: dict) -> bool:
        parts = _restore_payload_parts(payload)
        if parts is None:
            logger.warning("[MemorySnapshots] %s: malformed snapshot-restore event skipped", name)
            return False
        snapshot_id, target, pre = parts
        memory_dir = Path(memory_dir_fn() if memory_dir_fn is not None else get_config_manager().memory_dir)
        char_dir = memory_dir / name
        if not char_dir.is_dir():
            return False
        if _is_voided(char_dir, payload):
            logger.info(
                "[MemorySnapshots] %s: restore of %s failed and was rolled back; replay leaves it",
                name, snapshot_id,
            )
            return False
        dm = _directives()

        with ExitStack() as lock_stack:
            _enter_thread_locks(lock_stack, name, fact_store, dm)
            state, live, current, relpaths = _compare_with_restore(char_dir, target, pre)
            if state == _RESTORE_CHANGED:
                logger.info(
                    "[MemorySnapshots] %s: memory changed after restore %s; replay leaves it",
                    name, snapshot_id,
                )
                return False
            if state == _RESTORE_DONE:
                # A crash after the last file and before the completion mark
                # leaves a finished restore unmarked; mark it now, before a
                # startup step can change a file and hide that it finished.
                if not _is_completed(char_dir, payload):
                    _record_restore_outcome(char_dir, payload, _COMPLETED_RESTORES_FILENAME)
                return False
            if _is_completed(char_dir, payload):
                # Finished earlier; a file back at its pre-restore version is
                # a later change, not an unfinished swap.
                return False

            source = _load_matching_snapshot(char_dir, snapshot_id, target)
            if source is None:
                logger.warning(
                    "[MemorySnapshots] %s: interrupted restore of %s cannot be finished "
                    "(snapshot gone, unreadable or changed); skipped",
                    name, snapshot_id,
                )
                return False
            recorded_files, staged = source

            donors = _vector_donors(live.values())
            pending = {
                rel: _materialize(staged[rel], donors)
                for rel in recorded_files
                if current.get(rel) != target[rel]
            }
            leftovers = [rel for rel in relpaths if target.get(rel) is None and rel in live]
            _advance_view_generation(char_dir)
            _swap_live_files(char_dir, pending, live, [*pending, *leftovers])
            _record_restore_outcome(char_dir, payload, _COMPLETED_RESTORES_FILENAME)
            _drop_thread_locked_caches(name, fact_store, dm)
            if persona_manager is not None:
                cache = getattr(persona_manager, "_personas", None)
                if isinstance(cache, dict):
                    cache.pop(name, None)
            if reflection_engine is not None:
                cache = getattr(reflection_engine, "_reflections", None)
                if isinstance(cache, dict):
                    cache.pop(name, None)
            try:
                _rebuild_fact_index_sync(name, char_dir, fact_store)
            except Exception as exc:
                logger.warning("[MemorySnapshots] %s: fact index rebuild after replay failed: %s", name, exc)
        _clear_star_cache()
        logger.info("[MemorySnapshots] %s: finished interrupted restore of %s", name, snapshot_id)
        return True

    return _apply


def register_snapshot_restore_replay(
    reconciler,
    *,
    persona_manager=None,
    fact_store=None,
    reflection_engine=None,
    directives_manager_fn: Callable[[], Any] | None = None,
    memory_dir_fn: Callable[[], Any] | None = None,
) -> None:
    """Register the snapshot-restore handler and tail cut.

    An unregistered type would pause replay. The tail cut lets replay skip
    unapplied events written before a restore that is in effect.
    """
    reconciler.register(
        EVT_MEMORY_SNAPSHOT_RESTORED,
        make_snapshot_restore_handler(
            persona_manager=persona_manager,
            fact_store=fact_store,
            reflection_engine=reflection_engine,
            directives_manager_fn=directives_manager_fn,
            memory_dir_fn=memory_dir_fn,
        ),
    )
    reconciler.register_tail_cut(
        EVT_MEMORY_SNAPSHOT_RESTORED,
        make_snapshot_restore_in_effect(memory_dir_fn=memory_dir_fn),
    )


def _clear_star_cache() -> None:
    try:
        from .star_map import _STAR_CACHE, _STAR_CACHE_LOCK
        with _STAR_CACHE_LOCK:
            _STAR_CACHE.clear()
    except Exception as cache_exc:
        logger.debug("[MemorySnapshots] failed to clear star-map cache: %s", cache_exc)


async def alist_snapshots(
    character_name: str,
    *,
    memory_dir: Path | None = None,
    include_pending_deletions: bool = False,
) -> list[dict[str, Any]]:
    """Non-blocking async wrapper around ``list_snapshots``."""
    return await asyncio.to_thread(
        list_snapshots, character_name, memory_dir=memory_dir,
        include_pending_deletions=include_pending_deletions,
    )


async def _run_to_completion(function, *args, **kwargs):
    """Run ``function`` on a worker thread; a cancelled caller still waits for it.

    The caller holds the manager locks, which must not be released while the
    thread is still touching files.
    """
    worker = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    cancelled = False
    while not worker.done():
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        if not worker.cancelled():
            worker.exception()
        raise asyncio.CancelledError
    return worker.result()


async def adelete_snapshot(
    character_name: str,
    snapshot_id: str,
    *,
    config_manager=None,
    event_log,
    views_lock,
) -> bool:
    """Delete one safety snapshot under the same lock a restore takes.

    Returns False when it was already gone. Raises ``SnapshotInUseError``
    while an unfinished restore still needs it.
    """
    cm = config_manager or get_config_manager()
    async with views_lock(character_name):
        assert_cloudsave_writable(
            cm,
            operation="delete",
            target=f"memory/{character_name}/{_SNAPSHOTS_DIRNAME}",
        )
        return await _run_to_completion(
            _delete_snapshot_sync, character_name, snapshot_id,
            memory_dir=Path(cm.memory_dir), event_log=event_log,
        )


def _create_snapshot_locked_sync(
    character_name: str,
    *,
    label: str = "",
    reason: str = "manual",
    memory_dir: Path,
    max_keep: int = MEMORY_BROWSER_SNAPSHOT_MAX_KEEP,
    auto_max_keep: int = MEMORY_BROWSER_AUTO_SNAPSHOT_MAX_KEEP,
    fact_store=None,
    directives_manager=None,
) -> dict[str, Any]:
    with ExitStack() as lock_stack:
        _enter_thread_locks(lock_stack, character_name, fact_store, directives_manager)
        return create_snapshot_sync(
            character_name,
            label=label,
            reason=reason,
            memory_dir=memory_dir,
            max_keep=max_keep,
            auto_max_keep=auto_max_keep,
        )


async def acreate_snapshot(
    character_name: str,
    *,
    label: str = "",
    reason: str = "manual",
    config_manager=None,
    memory_dir: Path | None = None,
    persona_manager=None,
    fact_store=None,
    reflection_engine=None,
    directives_manager=None,
    max_keep: int = MEMORY_BROWSER_SNAPSHOT_MAX_KEEP,
    auto_max_keep: int = MEMORY_BROWSER_AUTO_SNAPSHOT_MAX_KEEP,
) -> dict[str, Any]:
    """Create a safety snapshot under the same manager lock hierarchy as restore."""
    cm = config_manager or get_config_manager()
    assert_cloudsave_writable(
        cm,
        operation="save",
        target=f"memory/{character_name}/{_SNAPSHOTS_DIRNAME}",
    )
    resolved_dir = Path(memory_dir) if memory_dir is not None else Path(cm.memory_dir)

    dm = directives_manager
    if dm is None:
        try:
            from memory.user_directives import get_user_directives_manager
            dm = get_user_directives_manager()
        except Exception:
            dm = None

    async with AsyncExitStack() as stack:
        # Lock order MUST match long_term_sync._views_locked
        # (fact_store._get_persist_alock -> reflection_engine._get_alock -> persona_manager._get_alock)
        # as well as promotion (reflection_engine -> persona_manager) to prevent lock-order deadlocks.
        if fact_store is not None and hasattr(fact_store, "_get_persist_alock"):
            await stack.enter_async_context(fact_store._get_persist_alock(character_name))
        if reflection_engine is not None and hasattr(reflection_engine, "_get_alock"):
            await stack.enter_async_context(reflection_engine._get_alock(character_name))
        if persona_manager is not None and hasattr(persona_manager, "_get_alock"):
            await stack.enter_async_context(persona_manager._get_alock(character_name))

        assert_cloudsave_writable(
            cm,
            operation="save",
            target=f"memory/{character_name}/{_SNAPSHOTS_DIRNAME}",
        )
        return await _run_to_completion(
            _create_snapshot_locked_sync,
            character_name,
            label=label,
            reason=reason,
            memory_dir=resolved_dir,
            max_keep=max_keep,
            auto_max_keep=auto_max_keep,
            fact_store=fact_store,
            directives_manager=dm,
        )


async def arestore_snapshot(
    character_name: str,
    snapshot_id: str,
    *,
    config_manager=None,
    memory_dir: Path | None = None,
    persona_manager=None,
    fact_store=None,
    reflection_engine=None,
    directives_manager=None,
    event_log=None,
    views_lock=None,
    max_keep: int = MEMORY_BROWSER_SNAPSHOT_MAX_KEEP,
    auto_max_keep: int = MEMORY_BROWSER_AUTO_SNAPSHOT_MAX_KEEP,
) -> dict[str, Any]:
    """Atomically restore a snapshot under manager locks and invalidate caches.

    ``views_lock(name)`` is the memory owner's async context manager for the
    whole set of views (admission, settle, reload and the three manager
    locks); without it the three manager locks are taken here in the same
    order. With ``event_log`` the swap is journaled as one
    ``memory.snapshot_restored`` event.
    """
    cm = config_manager or get_config_manager()
    assert_cloudsave_writable(
        cm,
        operation="save",
        target=f"memory/{character_name}/persona.json",
    )
    resolved_dir = Path(memory_dir) if memory_dir is not None else Path(cm.memory_dir)

    dm = directives_manager
    if dm is None:
        try:
            from memory.user_directives import get_user_directives_manager
            dm = get_user_directives_manager()
        except Exception:
            dm = None

    async with AsyncExitStack() as stack:
        if views_lock is not None:
            await stack.enter_async_context(views_lock(character_name))
        else:
            # Lock order MUST match long_term_sync._views_locked
            # (fact_store._get_persist_alock -> reflection_engine._get_alock -> persona_manager._get_alock)
            # as well as promotion (reflection_engine -> persona_manager) to prevent lock-order deadlocks.
            if fact_store is not None and hasattr(fact_store, "_get_persist_alock"):
                await stack.enter_async_context(fact_store._get_persist_alock(character_name))
            if reflection_engine is not None and hasattr(reflection_engine, "_get_alock"):
                await stack.enter_async_context(reflection_engine._get_alock(character_name))
            if persona_manager is not None and hasattr(persona_manager, "_get_alock"):
                await stack.enter_async_context(persona_manager._get_alock(character_name))

        # Re-check cloudsave writability AFTER acquiring locks so maintenance mode
        # entered while waiting for locks immediately aborts before modifying files.
        assert_cloudsave_writable(
            cm,
            operation="save",
            target=f"memory/{character_name}/persona.json",
        )

        # Shield the worker thread across repeated cancellations so AsyncExitStack
        # cannot release manager locks while the thread is still swapping files.
        progress: dict[str, Any] = {}
        worker = asyncio.create_task(
            asyncio.to_thread(
                _restore_snapshot_files_sync,
                character_name,
                snapshot_id,
                memory_dir=resolved_dir,
                max_keep=max_keep,
                auto_max_keep=auto_max_keep,
                fact_store=fact_store,
                directives_manager=dm,
                event_log=event_log,
                progress=progress,
            )
        )
        cancelled = False
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                # Read below through worker.exception(); the cleanup that
                # follows must still run when the swap landed.
                pass

        worker_exc = None if worker.cancelled() else worker.exception()
        if (
            progress.get("swapped")
            or progress.get("dirty")
            or (worker_exc is None and not worker.cancelled())
        ):
            # Invalidate async-locked manager caches while still holding locks
            # whenever the files were swapped: even if cancelled mid-flight, and
            # even if a step after the swap (the sentinel write) raised. A cached
            # pre-restore persona would otherwise be saved back over the restore.
            if persona_manager is not None:
                personas_cache = getattr(persona_manager, "_personas", None)
                if isinstance(personas_cache, dict):
                    personas_cache.pop(character_name, None)

            if reflection_engine is not None:
                refl_cache = getattr(reflection_engine, "_reflections", None)
                if isinstance(refl_cache, dict):
                    refl_cache.pop(character_name, None)

            _clear_star_cache()

            # Rebuild FTS near-duplicate index from the restored facts.json while still
            # holding fact_store._get_persist_alock so restored/un-archived facts never
            # miss near-duplicate checks or retain pre-restore tokens.
            time_indexed = getattr(fact_store, "_time_indexed", None) if fact_store is not None else None
            if time_indexed is not None and callable(getattr(time_indexed, "arebuild_fact_index", None)):
                async def _rebuild_fts() -> None:
                    raw = await asyncio.to_thread(
                        _read_json_safe, resolved_dir / character_name / "facts.json", [],
                    )
                    restored_facts = raw if isinstance(raw, list) else []
                    from memory.archive_shards import read_fact_archive_sync
                    from memory.facts._shared import _fact_scoped_identity

                    archived_raw = await asyncio.to_thread(
                        read_fact_archive_sync,
                        str(resolved_dir / character_name),
                        strict=False,
                        identity_fn=_fact_scoped_identity,
                    )
                    restored_archive = archived_raw if isinstance(archived_raw, list) else []
                    await time_indexed.arebuild_fact_index(
                        character_name, [*restored_facts, *restored_archive],
                    )

                rebuild_task = asyncio.create_task(_rebuild_fts())
                while not rebuild_task.done():
                    try:
                        await asyncio.shield(rebuild_task)
                    except asyncio.CancelledError:
                        cancelled = True
                    except Exception:
                        # Logged below; a derived-index failure must not fail the restore.
                        pass
                if not rebuild_task.cancelled():
                    rebuild_exc = rebuild_task.exception()
                    if rebuild_exc is not None:
                        logger.warning(
                            "[MemorySnapshots] failed to rebuild FTS index after restore for %s: %s",
                            character_name,
                            rebuild_exc,
                        )

        if cancelled:
            raise asyncio.CancelledError
        if worker_exc is not None:
            raise worker_exc
        result = worker.result()

    return result
