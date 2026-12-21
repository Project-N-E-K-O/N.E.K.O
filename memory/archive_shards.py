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

"""
Sharded archive storage helpers (memory-evidence-rfc §3.5.4).

Both `memory.reflection` and `memory.persona` archive entries into per-day
shard files under a directory like ``memory/<char>/<kind>_archive/``. To
keep symmetry (a hard requirement per CLAUDE.md), the sharding logic lives in
this single module — both managers just declare which directory and call
in.

File naming: ``<YYYY-MM-DD>_<uuid8>.json`` where the date is the archival
date (local-clock) and ``<uuid8>`` is the first 8 hex chars of a uuid4.
A new shard is created when today's most recent shard already has
``ARCHIVE_FILE_MAX_ENTRIES`` entries (RFC §3.5.4).

The one-shot migration imports older flat archives for facts and
reflections. Sync and Steam publish searchable facts as shards. Only
unconverted archives (including deferred or conflicting imports) need
the compatibility reader below.
"""
from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
import re
import tempfile
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from config import ARCHIVE_FILE_MAX_ENTRIES
from utils.archive_layout import (
    FACT_ARCHIVE_DATE_FIELDS,
    MIGRATION_SENTINEL_FILENAME,
    REFLECTION_ARCHIVE_LEGACY_FILENAME,
    archive_day,
    archive_object as _migration_object,
    archive_row_key as _migration_row_key,
    archive_source_stamp,
    fact_archive_buckets,
    parse_archive_rows,
    pending_flat_archive as pending_flat_archive,  # Compatibility export for legacy import callers.
    safe_to_export_flat_archive,
    validate_fact_archive_replacement,
)
from utils.file_utils import (
    atomic_write_json,
    atomic_write_json_async,
    publish_without_replacing,
    read_json_async,
    read_json_tolerating_replace,
    read_bytes_tolerating_replace,
)
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Memory")

# Archive directory names under memory/<char>/. The managers' getters and
# the journal compaction's shard lookup both build paths from these, so the
# two can never point at different directories.
REFLECTION_ARCHIVE_DIRNAME = "reflection_archive"
PERSONA_ARCHIVE_DIRNAME = "persona_archive"
FACT_ARCHIVE_DIRNAME = "fact_archive"
FACT_ARCHIVE_LEGACY_FILENAME = "facts_archive.json"
LEGACY_ARCHIVE_RECEIPTS = {
    FACT_ARCHIVE_LEGACY_FILENAME: f"{FACT_ARCHIVE_DIRNAME}/{MIGRATION_SENTINEL_FILENAME}",
    REFLECTION_ARCHIVE_LEGACY_FILENAME: f"{REFLECTION_ARCHIVE_DIRNAME}/{MIGRATION_SENTINEL_FILENAME}",
}

# Shard filename: <YYYY-MM-DD>_<uuid8>.json
# uuid8 captured for migration uniqueness assertions; date captured to
# group multiple-shard same-day appends.
_SHARD_RE = re.compile(r"^(?P<date>\d{4}-\d{2}-\d{2})_(?P<uuid8>[0-9a-f]{8})\.json$")


def _new_uuid8() -> str:
    """First 8 hex chars of a uuid4. Collision risk for our use case
    (per-day, ≤ tens-of-shards) is negligible; we still re-roll on
    collision in `_pick_shard_path`."""
    return uuid.uuid4().hex[:8]


def _list_shard_files(archive_dir: str) -> list[tuple[str, str, str]]:
    """Return [(filename, date_str, uuid8), ...] for valid shards in the
    directory, sorted by filename. Non-matching files (incl. the migration
    sentinel) are silently ignored."""
    if not os.path.isdir(archive_dir):
        return []
    entries: list[tuple[str, str, str]] = []
    for fn in os.listdir(archive_dir):
        m = _SHARD_RE.match(fn)
        if m:
            entries.append((fn, m.group("date"), m.group("uuid8")))
    entries.sort(key=lambda t: t[0])
    return entries


def archive_read_paths(archive_dir: str, *, include_legacy_reflections: bool = False) -> list[str]:
    """Read shards plus any uncommitted flat reflection archive.

    An existing directory prevents an atomic import of reflections. Equal
    rows can be separate archive events, so keep every copy until a complete
    migration is marked. A failed unlink after that commit must not expose
    the source twice. Writers and journal compaction use real shards only.
    """
    paths = [os.path.join(archive_dir, name) for name, _, _ in _list_shard_files(archive_dir)]
    if include_legacy_reflections:
        legacy = os.path.join(os.path.dirname(os.path.normpath(archive_dir)), REFLECTION_ARCHIVE_LEGACY_FILENAME)
        if safe_to_export_flat_archive(legacy, archive_dir):
            paths.append(legacy)
    return paths


def _pick_shard_path_for_today(
    archive_dir: str, today: str, current_size_by_filename: dict[str, int],
) -> str:
    """Decide which shard path to append into for `today`.

    Strategy (chatgpt-codex review #934 — earlier "lexical-last only"
    strategy was buggy because the uuid8 suffix is RANDOM, so the
    lexically-last shard is not necessarily the most-recently-written one
    nor the one with capacity. If lex-last happened to be full but an
    earlier same-day shard still had room, every append rolled a fresh
    shard → unbounded shard proliferation):

    - Scan ALL of today's shards in lex order; return the FIRST one with
      ``current_size < ARCHIVE_FILE_MAX_ENTRIES``. This naturally coalesces
      same-day appends into earlier shards (a shard fills before the next
      one is touched) while staying deterministic for the
      `apick_today_shard_path` predict-then-write contract.
    - If every same-day shard is full (or there are none) → mint a fresh
      uuid8 shard, re-rolling on the (vanishingly rare) filename collision.
    """
    todays = [
        (fn, u8) for (fn, d, u8) in _list_shard_files(archive_dir)
        if d == today
    ]
    for fn, _ in todays:
        if current_size_by_filename.get(fn, 0) < ARCHIVE_FILE_MAX_ENTRIES:
            return os.path.join(archive_dir, fn)

    existing_names = {fn for fn, _, _ in _list_shard_files(archive_dir)}
    while True:
        candidate = f"{today}_{_new_uuid8()}.json"
        if candidate not in existing_names:
            return os.path.join(archive_dir, candidate)


class ShardCorruptError(Exception):
    """Raised by `_aread_shard` when a shard file exists but is unusable
    (non-JSON / not a list). Callers MUST catch this and treat the shard
    as full so the picker doesn't reuse + overwrite the corrupt file
    (coderabbit PR #934 round-2 Major #1 — corrupt shard isolation).

    The corrupt file is left untouched on disk for manual recovery.
    """

    def __init__(self, path: str, reason: str):
        super().__init__(f"shard corrupt at {path}: {reason}")
        self.path = path
        self.reason = reason


async def _aread_shard(path: str) -> list[dict]:
    """Read a shard file's contents.

    Returns [] on missing (truly empty / non-existent file). Raises
    ``ShardCorruptError`` on non-JSON / non-list contents — callers
    must catch and treat as full so the picker can't reuse the file
    and `atomic_write_json_async` can't overwrite the corrupt original
    (coderabbit PR #934 round-2 Major #1).

    Symmetric to the sync twin's `(json.JSONDecodeError, OSError)` →
    `ARCHIVE_FILE_MAX_ENTRIES` defensive posture in
    ``append_to_shard_sync`` (lines 277-285).
    """
    if not await asyncio.to_thread(os.path.exists, path):
        return []
    try:
        data = await read_json_async(path)
    except (json.JSONDecodeError, OSError) as e:
        logger.warning(f"[ArchiveShard] 读取分片失败 {path}: {e}")
        raise ShardCorruptError(path, str(e)) from e
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    logger.warning(f"[ArchiveShard] 分片不是 list，忽略: {path}")
    raise ShardCorruptError(path, f"top-level is {type(data).__name__}, not list")


async def apick_today_shard_path(
    archive_dir: str, *, now: datetime | None = None,
) -> str:
    """Resolve the path of the shard a single-entry append would land in,
    materializing it (as an empty list) so a subsequent call sees the
    same file.

    Used by archive callers that need to stamp `archive_shard_path` into
    the entry BEFORE persisting it (so the on-disk record matches the
    value consumers see). The two-step "pick → mutate entry → append"
    contract requires the picked path to be deterministic across the
    two reads; we materialize an empty shard here to lock the choice.

    Caller MUST follow this with a single-entry `aappend_to_shard`. For
    multi-entry appends call `aappend_to_shard` directly — the chunked
    path can spill across multiple shards which a single "predict" call
    cannot describe.
    """
    await asyncio.to_thread(os.makedirs, archive_dir, exist_ok=True)
    if now is None:
        now = datetime.now()
    today = now.date().isoformat()
    sizes: dict[str, int] = {}
    for fn, date_str, _ in _list_shard_files(archive_dir):
        if date_str == today:
            shard_path = os.path.join(archive_dir, fn)
            try:
                shard_data = await _aread_shard(shard_path)
                sizes[fn] = len(shard_data)
            except ShardCorruptError as e:
                # Coderabbit PR #934 round-2 Major #1: corrupt shards
                # are reported as full so the picker can't reuse them
                # (else atomic_write_json_async would overwrite the
                # corrupt original and lose any salvageable data).
                logger.warning(
                    f"[ArchiveShard] 损坏分片视为已满，跳过复用 {shard_path}: {e}"
                )
                sizes[fn] = ARCHIVE_FILE_MAX_ENTRIES
            except Exception as e:
                logger.warning(f"[ArchiveShard] 探测分片大小失败 {shard_path}: {e}")
                sizes[fn] = ARCHIVE_FILE_MAX_ENTRIES
    path = _pick_shard_path_for_today(archive_dir, today, sizes)
    if not await asyncio.to_thread(os.path.exists, path):
        # Materialize as empty list so subsequent _list_shard_files calls
        # see this filename and don't roll a different uuid8 on the next
        # pick. Callers append to this file via `aappend_to_shard` which
        # reads + extends + atomic-writes — the empty seed is correctly
        # consumed.
        await atomic_write_json_async(path, [], indent=2, ensure_ascii=False)
    return path


async def aappend_to_shard(
    archive_dir: str, entries: list[dict], *,
    now: datetime | None = None,
    stamper: Callable[[list[dict], str], None] | None = None,
) -> str:
    """Append `entries` into today's shard (creating new ones as needed).

    Returns the absolute path of the LAST shard written to. If the entries
    overflow `ARCHIVE_FILE_MAX_ENTRIES` for today's currently-open shard,
    they spill into one or more freshly-created shards.

    The optional ``stamper`` callback (chatgpt-codex / coderabbit review
    #934) is invoked as ``stamper(chunk, shard_basename)`` immediately
    BEFORE the chunk is serialized to disk — this lets callers attach
    per-chunk metadata (notably ``archive_shard_path`` so on-disk records
    carry their own correct shard filename even when overflow spreads
    one batch across multiple shards). Stamper mutates entries in place;
    its return value is ignored. Without a stamper the previous
    "write-only" behavior is preserved.

    Atomicity:
      Each shard write goes through `atomic_write_json_async`. The
      sequence of writes across shards is NOT a single transaction — but
      since each shard is independent and the caller's mutation
      (removing the entry from the active view) happens AFTER this call
      via record_and_save, the worst-case crash window is "entry
      duplicated in archive but still in active view" → next sweep can
      observe + retry. Acceptable per RFC §3.11 ("preserved provenance").
    """
    if not entries:
        return ""
    await asyncio.to_thread(os.makedirs, archive_dir, exist_ok=True)
    if now is None:
        now = datetime.now()
    today = now.date().isoformat()

    # Compute current sizes for all of today's shards in one pass — we
    # only really need the "latest today" but precomputing keeps the
    # loop logic uniform when overflow forces us to roll a new shard.
    sizes: dict[str, int] = {}
    for fn, date_str, _ in _list_shard_files(archive_dir):
        if date_str == today:
            shard_path = os.path.join(archive_dir, fn)
            try:
                shard_data = await _aread_shard(shard_path)
                sizes[fn] = len(shard_data)
            except ShardCorruptError as e:
                # Coderabbit PR #934 round-2 Major #1: corrupt shards
                # are reported as full so the picker can't reuse them
                # (else atomic_write_json_async would overwrite the
                # corrupt original and lose any salvageable data).
                logger.warning(
                    f"[ArchiveShard] 损坏分片视为已满，跳过复用 {shard_path}: {e}"
                )
                sizes[fn] = ARCHIVE_FILE_MAX_ENTRIES
            except Exception as e:
                logger.warning(f"[ArchiveShard] 探测分片大小失败 {shard_path}: {e}")
                sizes[fn] = ARCHIVE_FILE_MAX_ENTRIES  # treat as full → don't reuse

    last_written = ""
    remaining = list(entries)
    while remaining:
        shard_path = _pick_shard_path_for_today(archive_dir, today, sizes)
        try:
            existing = await _aread_shard(shard_path)
        except ShardCorruptError as e:
            # The picker just selected a fresh shard or one we already
            # sized as <max above. Reaching this branch means the
            # filename we picked turns out to be corrupt on the second
            # read (e.g. concurrent writer truncated it). Mark full
            # and re-pick — same defensive posture as the size probe.
            logger.warning(
                f"[ArchiveShard] 选中分片读取损坏，标记为已满重新选 {shard_path}: {e}"
            )
            sizes[os.path.basename(shard_path)] = ARCHIVE_FILE_MAX_ENTRIES
            continue
        capacity = ARCHIVE_FILE_MAX_ENTRIES - len(existing)
        if capacity <= 0:
            # Brand-new shard rolled in, but a concurrent writer filled
            # it between our list and our read. Mark as full and re-pick.
            sizes[os.path.basename(shard_path)] = ARCHIVE_FILE_MAX_ENTRIES
            continue
        chunk = remaining[:capacity]
        remaining = remaining[capacity:]
        if stamper is not None:
            # Stamp BEFORE merge+write so the on-disk record matches
            # what consumers see. Per-chunk basename is correct even
            # under overflow.
            stamper(chunk, os.path.basename(shard_path))
        merged = existing + chunk
        await atomic_write_json_async(shard_path, merged, indent=2, ensure_ascii=False)
        sizes[os.path.basename(shard_path)] = len(merged)
        last_written = shard_path
    return last_written


def append_to_shard_sync(
    archive_dir: str, entries: list[dict], *,
    now: datetime | None = None,
    stamper: Callable[[list[dict], str], None] | None = None,
) -> str:
    """Sync twin of `aappend_to_shard` — symmetry with sync save paths
    (CLAUDE.md). Used by sync test fixtures and by the one-shot migration
    when called from a non-async context.

    See ``aappend_to_shard`` for ``stamper`` semantics.
    """
    if not entries:
        return ""
    os.makedirs(archive_dir, exist_ok=True)
    if now is None:
        now = datetime.now()
    today = now.date().isoformat()

    sizes: dict[str, int] = {}
    for fn, date_str, _ in _list_shard_files(archive_dir):
        if date_str == today:
            shard_path = os.path.join(archive_dir, fn)
            try:
                with open(shard_path, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    sizes[fn] = len(data)
                else:
                    sizes[fn] = ARCHIVE_FILE_MAX_ENTRIES
            except (json.JSONDecodeError, OSError):
                sizes[fn] = ARCHIVE_FILE_MAX_ENTRIES

    last_written = ""
    remaining = list(entries)
    while remaining:
        shard_path = _pick_shard_path_for_today(archive_dir, today, sizes)
        existing: list[dict] = []
        if os.path.exists(shard_path):
            try:
                with open(shard_path, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    existing = [x for x in data if isinstance(x, dict)]
            except (json.JSONDecodeError, OSError):
                existing = []
        capacity = ARCHIVE_FILE_MAX_ENTRIES - len(existing)
        if capacity <= 0:
            sizes[os.path.basename(shard_path)] = ARCHIVE_FILE_MAX_ENTRIES
            continue
        chunk = remaining[:capacity]
        remaining = remaining[capacity:]
        if stamper is not None:
            stamper(chunk, os.path.basename(shard_path))
        merged = existing + chunk
        atomic_write_json(shard_path, merged, indent=2, ensure_ascii=False)
        sizes[os.path.basename(shard_path)] = len(merged)
        last_written = shard_path
    return last_written


def ensure_entry_in_named_shard_sync(
    archive_dir: str, shard_basename: str, entry: dict,
) -> bool:
    """Idempotent helper: ensure ``entry`` (keyed by ``entry['id']``) is
    present in the shard file ``<archive_dir>/<shard_basename>``,
    creating the file if missing.

    Used by reconciler archive handlers (`evidence_handlers.py`) to
    self-heal a missing shard write. Background: archive flow writes
    the event log first then appends to a shard; if the process dies
    between those two steps, the active view loses the entry but the
    shard never gets it. Replaying the event lets the handler call us
    here so the entry is reconstructed from the event payload's
    ``entry_snapshot`` (coderabbit PR #934 round-2 Major #3).

    Returns True if a write happened (archived copy was missing or shard was
    absent); False if the same archived copy (matching ``id``,
    ``archive_copy_fingerprint``, and ``entity_key`` when present) was already
    present.

    Corruption posture (coderabbit PR #934 round-3 Major): if the named
    shard exists but is corrupt (non-JSON / not list), we raise
    ``ShardCorruptError`` rather than returning False. The earlier
    "log + return False" conflated "already present" with "can't
    verify"; the archive handler then dropped the entry from the
    active view even though the shard never received it — pure data
    loss in the very crash window this self-heal exists to recover.
    Callers (``make_reflection_archive_handler`` /
    ``make_persona_archive_handler``) MUST catch ``ShardCorruptError``
    and skip the active-view removal so the entry remains recoverable
    until an operator repairs the corrupt shard. Replay will retry on
    the next reconciler boot. Same isolation rule as ``_aread_shard``
    (round-2 Major #1).
    """
    if not isinstance(entry, dict):
        return False
    eid = entry.get('id')
    if not eid:
        return False
    os.makedirs(archive_dir, exist_ok=True)
    shard_path = os.path.join(archive_dir, shard_basename)
    existing: list[dict] = []
    if os.path.exists(shard_path):
        try:
            with open(shard_path, encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(
                f"[ArchiveShard] self-heal 中止：目标分片损坏 {shard_path}: {e}"
            )
            raise ShardCorruptError(shard_path, str(e)) from e
        if not isinstance(data, list):
            logger.warning(
                f"[ArchiveShard] self-heal 中止：目标分片非 list {shard_path}"
            )
            raise ShardCorruptError(
                shard_path, f"top-level is {type(data).__name__}, not list"
            )
        existing = [x for x in data if isinstance(x, dict)]
        target_fp = archive_copy_fingerprint(entry)
        raw_target_subject = entry.get('entity_key')
        target_subject = (
            raw_target_subject
            if isinstance(raw_target_subject, str) and raw_target_subject
            else None
        )
        for e in existing:
            raw_subject = e.get('entity_key')
            existing_subject = (
                raw_subject if isinstance(raw_subject, str) and raw_subject else None
            )
            if (
                e.get('id') == eid
                and archive_copy_fingerprint(e) == target_fp
                and existing_subject == target_subject
            ):
                return False  # Exact archived copy already present -> idempotent no-op.
    merged = existing + [dict(entry)]
    atomic_write_json(shard_path, merged, indent=2, ensure_ascii=False)
    return True


def archive_copy_fingerprint(entry: dict) -> str:
    """Identify one archived COPY of an entry, not just the entry.

    An entry id can be archived more than once: a subject restore brings it
    back and a later sweep archives it again, and content-derived ids can
    recur. Each archival stamps a fresh ``archived_at``, so (id,
    archived_at) tells the copies apart. An entry without ``archived_at``
    falls back to its whole canonical JSON.
    """
    archived_at = entry.get("archived_at")
    if isinstance(archived_at, str) and archived_at:
        return f"archived_at:{archived_at}"
    return "entry:" + json.dumps(
        entry, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str,
    )


def shard_entry_index_sync(archive_dir: str, *, by_subject: bool = False) -> dict[str | tuple[str, str | None], frozenset[str]] | None:
    """Map entry id -> fingerprints of the copies held by this archive dir.

    Reads every valid shard file (the same name filter the appenders use,
    so the migration sentinel and stray files are ignored). Never creates
    the directory; a missing directory is an empty index.

    Returns None when any shard cannot be read or is not a JSON list: the
    caller then cannot prove a copy exists and must keep its own. Read-only
    -- repairing shards here would race the live archive path, which
    appends after releasing the journal lock.
    ``by_subject`` keys persona copies by (id, subject), retaining missing
    subjects as None so one complete duplicate cannot authorize losing the
    only subject evidence of an incomplete copy. The default is unchanged.
    """
    try:
        shard_files = _list_shard_files(archive_dir)
    except OSError:
        return None
    index: dict[str | tuple[str, str | None], set[str]] = {}
    for fn, _, _ in shard_files:
        try:
            data = read_json_tolerating_replace(os.path.join(archive_dir, fn))
        except (OSError, ValueError):
            return None
        if not isinstance(data, list):
            return None
        for item in data:
            if not isinstance(item, dict):
                continue
            entry_id = item.get("id")
            if not isinstance(entry_id, str) or not entry_id:
                continue
            subject = item.get('entity_key')
            key = (entry_id, subject if isinstance(subject, str) and subject else None) if by_subject else entry_id
            index.setdefault(key, set()).add(archive_copy_fingerprint(item))
    return {entry_id: frozenset(fps) for entry_id, fps in index.items()}


def shard_filename_for(now: datetime) -> str:
    """Helper for consumers that need to predict / record a shard
    filename without doing the IO. Caller should pair with
    `_new_uuid8()` if it needs a fresh suffix.

    Currently only used by tests / future debug tooling — production
    code should use `aappend_to_shard` which picks the path internally.
    """
    return f"{now.date().isoformat()}_{_new_uuid8()}.json"


# ── one-shot migration of legacy flat archive ──────────────────────────


def _entries_grouped_by_archived_date(
    entries: Iterable[dict],
    *,
    date_fields: tuple[str, ...] = ("archived_at",),
) -> dict[str, list[dict]]:
    """Group archive entries by their first parseable ISO-date prefix.

    Entries with missing / unparsable date fields fall under today's
    bucket (best-effort: better to keep the data than drop it).
    """
    today_str = datetime.now().date().isoformat()
    buckets: dict[str, list[dict]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        date_str = archive_day(entry, date_fields, today_str)
        buckets.setdefault(date_str, []).append(entry)
    return buckets


def _write_shards_for_date(
    archive_dir: str, date_str: str, entries: list[dict],
) -> int:
    """Distribute `entries` into shards under `archive_dir`, all bearing
    `date_str` as their date prefix. Returns the number of shard files
    written.
    """
    # Readers sort by name. Assign chunks in that same order, regardless
    # of UUID generation order, so a restart does not reorder source rows.
    limit = ARCHIVE_FILE_MAX_ENTRIES
    existing = {fn for fn, _, _ in _list_shard_files(archive_dir)}
    names = set()
    while len(names) * limit < len(entries):
        candidate = f"{date_str}_{_new_uuid8()}.json"
        if candidate not in existing:
            names.add(candidate)
    for index, name in enumerate(sorted(names)):
        chunk = entries[index * limit:(index + 1) * limit]
        atomic_write_json(os.path.join(archive_dir, name), chunk, indent=2, ensure_ascii=False)
    return len(names)


def _migration_pending_rows(
    rows: list[dict],
    archive_dir: str,
    identity_fn: Callable[[dict], object] | None,
) -> tuple[list[dict], dict[str, bytes], bool, Counter[bytes]] | None:
    """Plan a retry without mutating the source or any existing shard.

    Scoped facts read as one row per identity. An identical fact with the
    same identity is safe to reuse. Other rows have no such contract:
    equal JSON alone cannot distinguish an independent archive event from
    a previous partial import. In that case retain both inputs unchanged.
    """
    keys = [_migration_row_key(row) for row in rows]
    requires_rename = identity_fn is None and bool(rows)
    identities = {}
    if identity_fn is not None:
        # Shards take precedence over the flat file. Regrouping different
        # versions by date/uuid could let an older fact shadow a tombstone.
        for row, key in zip(rows, keys):
            identity = identity_fn(row)
            if identity is None:
                requires_rename = True
            elif identities.setdefault(identity, key) != key:
                raise ValueError("conflicting legacy facts")

    # Publishing separate links can leave a visible prefix on interruption.
    # Without reader-side deduplication it would duplicate the flat rows
    # forever. Even an existing empty directory belongs to another writer.
    if requires_rename and os.path.lexists(archive_dir):
        return None

    remaining = Counter(keys)
    observed = {}
    for filename, _, _ in _list_shard_files(archive_dir):
        raw = read_bytes_tolerating_replace(os.path.join(archive_dir, filename))
        observed[filename] = hashlib.sha256(raw).digest()
        existing = json.loads(raw.decode("utf-8"), object_pairs_hook=_migration_object)
        if not isinstance(existing, list):
            raise ValueError("invalid archive shard")
        for row in existing:
            key = _migration_row_key(row)
            identity = identity_fn(row) if identity_fn is not None else None
            if identities.get(identity, key) != key:
                raise ValueError("conflicting archived fact")
            if remaining.get(key):
                if identity is None:
                    raise ValueError("archive overlap without a stable identity")
                remaining[key] -= 1

    # Keep the exact planned multiplicities before staging. The same id
    # can name several archive events, and some rows have no id at all.
    expected = +remaining
    pending = []
    for row, key in zip(rows, keys):
        if remaining[key]:
            pending.append(row)
            remaining[key] -= 1
    return pending, observed, requires_rename, expected


def _migration_snapshot(folder: str, *, expected: Counter[bytes] | None = None) -> dict[str, bytes]:
    """Hash the same bytes whose contents we verify before publication."""
    remaining = expected.copy() if expected is not None else None
    snapshot = {}
    for name, _, _ in _list_shard_files(folder):
        raw = read_bytes_tolerating_replace(os.path.join(folder, name))
        snapshot[name] = hashlib.sha256(raw).digest()
        if remaining is not None:
            rows = json.loads(raw.decode("utf-8"), object_pairs_hook=_migration_object)
            if not isinstance(rows, list):
                raise ValueError("invalid staged archive")
            remaining.subtract(map(_migration_row_key, rows))
    if remaining is not None and any(remaining.values()):
        raise ValueError("staged archive does not match the migration plan")
    return snapshot


def _publish_migration_file(source: str, target: str) -> None:
    """Publish a staged file without replacing a concurrent writer's copy."""
    try:
        publish_without_replacing(source, Path(target))
    except OSError as exc:
        # Windows already uses an exclusive rename. On POSIX some volumes
        # disallow links but do support a native no-replace rename. Never
        # fall back to replace(), an empty reservation, or a visible copy.
        if os.name == "nt" or exc.errno not in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM}:
            raise
        from utils.storage.migration import _rename_no_replace

        if not _rename_no_replace(Path(source), Path(target)):
            raise


def _publish_migration(
    flat_path: str,
    source: bytes,
    archive_dir: str,
    observed: dict[str, bytes],
    staged: str,
    shard_count: int,
    *,
    requires_rename: bool,
    expected: Counter[bytes],
) -> bool:
    """Revalidate the evidence for retiring the source before and after publishing."""
    staged_marker = os.path.join(staged, MIGRATION_SENTINEL_FILENAME)
    marker = os.path.join(archive_dir, MIGRATION_SENTINEL_FILENAME)
    marker_stat = os.stat(staged_marker)
    marker_content = read_bytes_tolerating_replace(staged_marker)
    try:
        fresh = _migration_snapshot(staged, expected=expected)
    except (OSError, ValueError, RecursionError):
        return False
    if len(fresh) != shard_count or _migration_snapshot(archive_dir) != observed:
        return False
    if read_bytes_tolerating_replace(flat_path) != source or os.path.lexists(marker):
        return False

    if not os.path.lexists(archive_dir):
        os.rename(staged, archive_dir)
    elif requires_rename:
        # The directory appeared during staging, possibly still empty.
        return False
    else:
        # Only deduplicated rows may publish incrementally. A retry can
        # reuse the files published before a failure.
        for name in fresh:
            _publish_migration_file(os.path.join(staged, name), os.path.join(archive_dir, name))
        _publish_migration_file(staged_marker, marker)

    # A restore can move the entire previous directory without changing
    # the source. Never retire it on the strength of the preflight alone.
    def own_marker() -> bool:
        try:
            return (
                os.path.samestat(os.stat(marker, follow_symlinks=False), marker_stat)
                and read_bytes_tolerating_replace(marker) == marker_content
            )
        except OSError:
            return False

    try:
        valid = (
            _migration_snapshot(archive_dir) == (observed | fresh)
            and read_bytes_tolerating_replace(flat_path) == source
            and own_marker()
        )
    except OSError:
        valid = False
    if not valid:
        if own_marker():
            os.remove(marker)
        return False

    try:
        os.remove(flat_path)
    except OSError as exc:
        # The committed archive is complete. Keep the sentinel so another
        # startup does not publish the same rows a second time.
        logger.warning("[ArchiveShard] Retaining migrated legacy archive (%s)", type(exc).__name__)
    return True


def migrate_flat_archive_to_shards_sync(
    flat_path: str,
    archive_dir: str,
    *,
    date_fields: tuple[str, ...] = ("archived_at",),
    identity_fn: Callable[[dict], object] | None = None,
) -> tuple[bool, int, int]:
    """Migrate a legacy flat archive file into the sharded directory.

    Returns ``(migrated, entries_count, shards_written)``.

    Idempotency:
      - If the migration sentinel file already exists in `archive_dir`,
        returns ``(False, 0, 0)`` immediately.
      - If `flat_path` does not exist, also returns ``(False, 0, 0)`` —
        nothing to migrate.

    Failure semantics:
      Stage all groups and the sentinel before publishing any new shards.
      A failed write leaves the flat file intact as fallback (RFC §3.5.5).
      Retry can reuse identical copies only for identity-deduplicated facts.
      Reflections and facts without a usable identity require publication by
      directory rename. An existing destination defers the entire import.
      Pending reflections remain readable alongside the existing shards.
      Unreadable, ambiguous or conflicting inputs defer migration. entries_count
      includes all source entries; shards_written counts newly published shards.

    Startup callers serialize this helper with cooperative cloud restores.
    The snapshot checks catch changes during staging and publication, but
    cannot exclude an external writer racing the final check and unlink.
    """
    sentinel_path = os.path.join(archive_dir, MIGRATION_SENTINEL_FILENAME)
    if os.path.exists(sentinel_path):
        return False, 0, 0
    if not os.path.exists(flat_path):
        return False, 0, 0

    # An override may include the character name even in its basename.
    label = os.path.basename(flat_path)
    if label not in (FACT_ARCHIVE_LEGACY_FILENAME, REFLECTION_ARCHIVE_LEGACY_FILENAME):
        label = "legacy archive"
    try:
        source = read_bytes_tolerating_replace(flat_path)
        data = json.loads(source.decode("utf-8"), object_pairs_hook=_migration_object)
        if not isinstance(data, list):
            raise ValueError("invalid legacy archive")
        plan = _migration_pending_rows(data, archive_dir, identity_fn)
        if plan is None:
            # A mixed archive remains readable across boots. Only an
            # unexpected non-directory destination warrants a warning.
            log = logger.debug if os.path.isdir(archive_dir) else logger.warning
            log("[ArchiveShard] Deferring %s migration (destination prevents atomic import)", label)
            return False, 0, 0
        pending, observed, requires_rename, expected = plan
    except (OSError, ValueError, RecursionError) as exc:
        logger.warning("[ArchiveShard] Deferring %s migration (%s)", label, type(exc).__name__)
        return False, 0, 0

    buckets = (fact_archive_buckets(pending) if date_fields == FACT_ARCHIVE_DATE_FIELDS
               else _entries_grouped_by_archived_date(pending, date_fields=date_fields))
    total_entries = len(data)
    parent = os.path.dirname(os.path.abspath(archive_dir))
    os.makedirs(parent, exist_ok=True)
    # Keep work outside the directory scanned by archive readers. Disk-full
    # failures while writing a later shard or the sentinel must not expose
    # an extra copy of earlier rows, even when they have no usable id.
    with tempfile.TemporaryDirectory(dir=parent, prefix=".archive-import-") as work:
        staged = os.path.join(work, "shards")
        os.mkdir(staged)
        total_shards = sum(
            _write_shards_for_date(staged, day, group) for day, group in sorted(buckets.items())
        )
        staged_sentinel = os.path.join(staged, MIGRATION_SENTINEL_FILENAME)
        atomic_write_json(staged_sentinel, {
            "migrated_at": datetime.now().isoformat(),
            "source": os.path.basename(flat_path),
            "source_sha256": hashlib.sha256(source).hexdigest(),
            "source_stamp": archive_source_stamp(flat_path),
            "entries": total_entries,
            "shards": total_shards,
        })

        if not _publish_migration(
            flat_path, source, archive_dir, observed, staged, total_shards,
            requires_rename=requires_rename, expected=expected,
        ):
            logger.warning(
                "[ArchiveShard] Deferring %s migration (could not verify source, shards or marker)", label,
            )
            return False, 0, 0

    logger.info("[ArchiveShard] Migrated %s (%d entries, %d shards)", label, total_entries, total_shards)
    return True, total_entries, total_shards


async def amigrate_flat_archive_to_shards(
    flat_path: str,
    archive_dir: str,
    *,
    date_fields: tuple[str, ...] = ("archived_at",),
    identity_fn: Callable[[dict], object] | None = None,
) -> tuple[bool, int, int]:
    """Async twin — see `migrate_flat_archive_to_shards_sync` docstring.

    The migration is one-shot at startup; throughput doesn't justify a
    truly async implementation, so we just hop to a worker thread.
    """
    return await asyncio.to_thread(
        migrate_flat_archive_to_shards_sync,
        flat_path,
        archive_dir,
        date_fields=date_fields,
        identity_fn=identity_fn,
    )


# ── sharded searchable fact archive helpers ────────────────────────────

def fact_archive_dir(character_dir: str) -> str:
    """Return the sharded fact-archive directory under a character folder."""
    return os.path.join(str(character_dir), FACT_ARCHIVE_DIRNAME)


def fact_archive_legacy_path(character_dir: str) -> str:
    """Return the legacy flat ``facts_archive.json`` path under a character folder."""
    return os.path.join(str(character_dir), FACT_ARCHIVE_LEGACY_FILENAME)


def fact_archive_shard_paths(character_dir: str) -> list[str]:
    """Return all valid shard paths under ``fact_archive/`` sorted oldest first."""
    folder = fact_archive_dir(character_dir)
    return [os.path.join(folder, fn) for fn, _, _ in _list_shard_files(folder)]


def is_fact_archive_relative(relative: str) -> bool:
    """Return whether a character-relative posix path points to a ``fact_archive/`` shard."""
    if not isinstance(relative, str) or "\\" in relative or "/" not in relative:
        return False
    prefix, sep, filename = relative.partition("/")
    if not sep or prefix != FACT_ARCHIVE_DIRNAME or "/" in filename:
        return False
    return bool(_SHARD_RE.match(filename))


def fact_archive_shard_relatives(character_dir: str) -> list[str]:
    """Return posix relative paths for all existing ``fact_archive/`` shards."""
    folder = fact_archive_dir(character_dir)
    return [f"{FACT_ARCHIVE_DIRNAME}/{fn}" for fn, _, _ in _list_shard_files(folder)]


def fact_archive_file_paths(
    character_dir: str, *, legacy_path: str | None = None, strict: bool = False,
) -> list[str]:
    """Return existing archive paths: legacy flat file (if any) followed by shards."""
    paths: list[str] = []
    flat = legacy_path or fact_archive_legacy_path(character_dir)
    try:
        include_flat = safe_to_export_flat_archive(flat, fact_archive_dir(character_dir))
    except OSError:
        if strict:
            raise
        # An unlink failure can leave the original behind after its shard
        # rows have been forgotten. Keep serving independent shards, and
        # recheck the receipt on the next read before trusting the flat file.
        include_flat = False
    if include_flat:
        paths.append(flat)
    paths.extend(fact_archive_shard_paths(character_dir))
    return paths


def fact_archive_replacement_paths(character_dir: str) -> list[str]:
    """Files retired by a journaled replacement under the character lock.

    Keep a deferred mixed archive intact when its rows cannot be safely
    reconciled. A normal read can pick a winning copy by identity, but it
    does not authorize discarding a conflicting source on disk.
    """
    from memory.facts._shared import _fact_scoped_identity

    folder = fact_archive_dir(character_dir)
    flat = fact_archive_legacy_path(character_dir)
    existing = fact_archive_shard_relatives(character_dir)
    if safe_to_export_flat_archive(flat, folder):
        rows = parse_archive_rows(read_bytes_tolerating_replace(flat))
        validate_fact_archive_replacement(
            rows, (parse_archive_rows(read_bytes_tolerating_replace(os.path.join(character_dir, path)))
                   for path in existing),
            identity_fn=_fact_scoped_identity,
        )
    if os.path.isfile(flat):
        existing.append(FACT_ARCHIVE_LEGACY_FILENAME)
    if os.path.isfile(os.path.join(folder, MIGRATION_SENTINEL_FILENAME)):
        existing.append(f"{FACT_ARCHIVE_DIRNAME}/{MIGRATION_SENTINEL_FILENAME}")
    return existing


def fact_archive_latest_mtime(character_dir: str, *, legacy_path: str | None = None) -> float | None:
    """Return the newest mtime across legacy ``facts_archive.json`` and ``fact_archive/`` shards."""
    latest: float | None = None
    for path in fact_archive_file_paths(character_dir, legacy_path=legacy_path):
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        if latest is None or mtime > latest:
            latest = mtime
    return latest


def _dedupe_rows_by_identity(
    rows: list[dict],
    identity_fn: Callable[[dict], object] | None,
) -> list[dict]:
    """Keep the latest copy for each non-None identity while preserving insertion order."""
    if identity_fn is None:
        return list(rows)
    merged: list[dict] = []
    positions: dict[object, int] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        identity = identity_fn(row)
        if identity is not None and identity in positions:
            merged[positions[identity]] = row
            continue
        if identity is not None:
            positions[identity] = len(merged)
        merged.append(row)
    return merged


def read_fact_archive_sync(
    character_dir: str,
    *,
    strict: bool = False,
    identity_fn: Callable[[dict], object] | None = None,
    legacy_path: str | None = None,
) -> list[dict]:
    """Read searchable archived facts from legacy flat file and ``fact_archive/`` shards.

    When ``strict`` is True, any unreadable file or non-list JSON payload raises
    ``RuntimeError``. When ``strict`` is False, unreadable files are logged and
    skipped best-effort so recall never crashes on a single damaged shard.
    """
    try:
        paths = fact_archive_file_paths(character_dir, legacy_path=legacy_path, strict=strict)
    except OSError as exc:
        raise RuntimeError("facts_archive retirement could not be verified") from exc
    if not paths:
        return []
    combined: list[dict] = []
    for path in paths:
        try:
            data = read_json_tolerating_replace(path)
        except FileNotFoundError:
            continue
        except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError) as exc:
            if strict:
                raise RuntimeError(
                    f"facts_archive unreadable ({os.path.basename(path)}): {exc}"
                ) from exc
            logger.warning(
                "[ArchiveShard] 读取 fact archive 失败，跳过 %s: %s",
                os.path.basename(path), exc,
            )
            continue
        if not isinstance(data, list):
            if strict:
                raise RuntimeError(
                    f"facts_archive is not a list ({os.path.basename(path)})"
                )
            logger.warning(
                "[ArchiveShard] fact archive 顶层非列表，跳过 %s",
                os.path.basename(path),
            )
            continue
        for row in data:
            if isinstance(row, dict):
                combined.append(row)
    return _dedupe_rows_by_identity(combined, identity_fn)


def append_fact_archive_sync(
    character_dir: str,
    entries: list[dict],
    *,
    today: datetime | None = None,
    identity_fn: Callable[[dict], object] | None = None,
    write_fn: Callable[..., Any] | None = None,
) -> list[str]:
    """Append archived fact rows into today's shard under ``fact_archive/``.

    Idempotent against partial two-file commits: rows sharing an identity with an
    existing entry in today's open shard replace that copy in place instead of
    appending duplicates. Only today's shard is read and written, keeping steady-
    state archival O(today) regardless of historical archive size.
    """
    rows = [dict(row) for row in entries if isinstance(row, dict)]
    if not rows:
        return []
    writer = write_fn or atomic_write_json
    archive_dir = fact_archive_dir(character_dir)
    os.makedirs(archive_dir, exist_ok=True)
    today_str = (today or datetime.now()).date().isoformat()
    all_shards = _list_shard_files(archive_dir)
    today_shards = [fn for fn, date_str, _ in all_shards if date_str == today_str]
    size_by_fn: dict[str, int] = {}
    cached_today: dict[str, list[dict]] = {}
    for fn in today_shards:
        path = os.path.join(archive_dir, fn)
        try:
            loaded = read_json_tolerating_replace(path)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError) as exc:
            raise ShardCorruptError(
                path, f"fact archive shard unreadable ({fn}): {exc}"
            ) from exc
        if not isinstance(loaded, list):
            raise ShardCorruptError(path, f"fact archive shard is not a list ({fn})")
        dict_rows = [item for item in loaded if isinstance(item, dict)]
        cached_today[fn] = dict_rows
        size_by_fn[fn] = len(dict_rows)

    written_paths: list[str] = []
    remaining = _dedupe_rows_by_identity(rows, identity_fn)

    # First pass: update any matching identity across ALL of today's existing
    # shards (including full shards) in place before allocating new capacity.
    # Otherwise a retry of an entry inside a full shard ``bbbbbbbb`` would be
    # appended to a fresh shard ``aaaaaaaa``, and lexical-order reading would
    # let the stale copy in ``bbbbbbbb`` overwrite the newer retry.
    if identity_fn is not None and today_shards and remaining:
        ident_locations: dict[object, list[tuple[str, int]]] = {}
        for fn in today_shards:
            for idx, item in enumerate(cached_today[fn]):
                ident = identity_fn(item)
                if ident is not None:
                    ident_locations.setdefault(ident, []).append((fn, idx))
        dirty_shards: set[str] = set()
        unmatched: list[dict] = []
        for item in remaining:
            ident = identity_fn(item)
            locs = ident_locations.get(ident) if ident is not None else None
            if locs:
                for fn, idx in locs:
                    cached_today[fn][idx] = item
                    dirty_shards.add(fn)
            else:
                unmatched.append(item)
        for fn in today_shards:
            if fn in dirty_shards:
                shard_path = os.path.join(archive_dir, fn)
                deduped_shard = _dedupe_rows_by_identity(cached_today[fn], identity_fn)
                cached_today[fn] = deduped_shard
                writer(shard_path, deduped_shard, indent=2, ensure_ascii=False)
                size_by_fn[fn] = len(deduped_shard)
                written_paths.append(shard_path)
        remaining = unmatched

    while remaining:
        target_path = _pick_shard_path_for_today(archive_dir, today_str, size_by_fn)
        target_fn = os.path.basename(target_path)
        existing = list(cached_today.get(target_fn, ()))
        room = max(0, ARCHIVE_FILE_MAX_ENTRIES - len(existing))
        if room == 0:
            size_by_fn[target_fn] = len(existing)
            continue
        take = remaining[:room]
        remaining = remaining[room:]
        merged = existing + take
        writer(target_path, merged, indent=2, ensure_ascii=False)
        cached_today[target_fn] = merged
        size_by_fn[target_fn] = len(merged)
        written_paths.append(target_path)
    return written_paths


def rewrite_fact_archive_sync(
    character_dir: str,
    mutator: Callable[[list[dict]], tuple[list[dict], bool]],
    *,
    assert_writable: Callable[[str], None] | None = None,
    strict: bool = True,
    legacy_path: str | None = None,
    write_fn: Callable[..., Any] | None = None,
) -> bool:
    """Apply ``mutator`` across legacy ``facts_archive.json`` and ``fact_archive/`` shards.

    Only files where ``mutator(rows)`` returns ``changed=True`` are written.
    Empty shards after rewrite are unlinked; a legacy flat file is written back
    as ``[]`` when emptied to keep backward compatibility with legacy callers.
    """
    paths = fact_archive_file_paths(character_dir, legacy_path=legacy_path, strict=True)
    if not paths:
        return False
    writer = write_fn or atomic_write_json
    flat = legacy_path or fact_archive_legacy_path(character_dir)
    planned: list[tuple[str, list[dict], bool]] = []
    for path in paths:
        try:
            loaded = read_json_tolerating_replace(path)
        except FileNotFoundError:
            continue
        except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError) as exc:
            if strict:
                raise RuntimeError(
                    f"facts_archive unreadable ({os.path.basename(path)}): {exc}"
                ) from exc
            logger.warning(
                "[ArchiveShard] 读取 fact archive 失败，跳过改写 %s: %s",
                os.path.basename(path), exc,
            )
            continue
        if not isinstance(loaded, list):
            if strict:
                raise RuntimeError(
                    f"facts_archive is not a list ({os.path.basename(path)})"
                )
            continue
        updated, changed = mutator(loaded)
        if changed:
            planned.append((path, updated, os.path.abspath(path) == os.path.abspath(flat)))

    if not planned:
        return False
    for path, updated, is_legacy in planned:
        if assert_writable is not None:
            assert_writable(path)
        if not updated and not is_legacy:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
        else:
            writer(path, updated, indent=2, ensure_ascii=False)
    return True


def migrate_fact_archive_to_shards_sync(
    character_dir: str,
    *,
    legacy_path: str | None = None,
) -> tuple[bool, int, int]:
    """Migrate a character's legacy flat ``facts_archive.json`` into ``fact_archive/`` shards."""
    from memory.facts._shared import _fact_scoped_identity

    flat = legacy_path or fact_archive_legacy_path(character_dir)
    archive_dir = fact_archive_dir(character_dir)
    return migrate_flat_archive_to_shards_sync(
        flat, archive_dir, date_fields=FACT_ARCHIVE_DATE_FIELDS,
        identity_fn=_fact_scoped_identity,
    )


async def amigrate_fact_archive_to_shards(
    character_dir: str,
    *,
    legacy_path: str | None = None,
) -> tuple[bool, int, int]:
    """Async twin of :func:`migrate_fact_archive_to_shards_sync`."""
    return await asyncio.to_thread(
        migrate_fact_archive_to_shards_sync,
        character_dir,
        legacy_path=legacy_path,
    )


def clear_fact_archive_shards_sync(character_dir: str) -> None:
    """Remove all ``fact_archive/`` shard files and migration sentinel for a character."""
    folder = fact_archive_dir(character_dir)
    if not os.path.isdir(folder):
        return
    for fn, _, _ in _list_shard_files(folder):
        try:
            os.remove(os.path.join(folder, fn))
        except FileNotFoundError:
            pass
    sentinel = os.path.join(folder, MIGRATION_SENTINEL_FILENAME)
    try:
        os.remove(sentinel)
    except FileNotFoundError:
        pass
    try:
        if not os.listdir(folder):
            os.rmdir(folder)
    except OSError:
        pass
