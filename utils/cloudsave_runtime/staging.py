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

"""Staging workspace, hashing, atomic file copy, SQLite shadow copy and
tombstone-state primitives for cloudsave operations.

Split out of the former monolithic ``utils/cloudsave_runtime.py``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from utils.archive_layout import (
    MIGRATION_SENTINEL_FILENAME,
    REFLECTION_ARCHIVE_LEGACY_FILENAME,
    archive_row_key,
    parse_archive_rows,
    pending_flat_archive,
    plan_fact_archive_shards,
    safe_to_export_flat_archive,
    validate_fact_archive_replacement,
)
from utils.file_utils import atomic_write_json

# Late-bound package reference: tests monkeypatch
# ``utils.cloudsave_runtime._atomic_copy_file`` on the package facade, and
# ``_apply_runtime_file`` must see that patch, so the helper is resolved
# through the facade at call time instead of via this module's globals.
from utils import cloudsave_runtime as _facade

from ._shared import MANAGED_CLOUDSAVE_PREFIXES, logger


SQLITE_FILE_HEADER = b"SQLite format 3\x00"


def _json_canonical_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _create_staging_workspace(config_manager, prefix: str) -> Path:
    config_manager.ensure_cloudsave_structure()
    return Path(
        tempfile.mkdtemp(
            prefix=f"{prefix}-",
            dir=str(config_manager.cloudsave_staging_dir),
        )
    )


def _atomic_copy_file(source_path: Path, target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=".tmp",
        dir=str(target_path.parent),
    )
    try:
        with os.fdopen(fd, "wb") as temp_file, open(source_path, "rb") as source_file:
            shutil.copyfileobj(source_file, temp_file)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.replace(temp_path, target_path)
    except Exception:
        try:
            os.remove(temp_path)
        except FileNotFoundError:
            pass
        raise


def _stage_json_file(stage_root: Path, relative_path: str, payload: Any) -> Path:
    target_path = stage_root / relative_path
    atomic_write_json(target_path, payload, ensure_ascii=False, indent=2)
    return target_path


def _stage_bytes_file(stage_root: Path, relative_path: str, data: bytes) -> Path:
    from utils.file_utils import atomic_write_bytes

    target_path = stage_root / relative_path
    target_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(str(target_path), data)
    return target_path


_FACT_ARCHIVE_SHARD_NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_[0-9a-f]{8}\.json$")
_TYPED_FACT_ID_PREFIX = "__neko_typed_fact_id_v1__:"
_VALID_SUBJECT_KINDS = frozenset({"group_chat", "participant", "group_participant"})


def _list_fact_archive_shard_paths(character_dir: Path) -> list[Path]:
    """Return sorted valid ``fact_archive/`` shard paths under ``character_dir``."""
    shard_dir = character_dir / "fact_archive"
    if not shard_dir.is_dir():
        return []
    return sorted(
        (
            child
            for child in shard_dir.iterdir()
            if child.is_file() and _FACT_ARCHIVE_SHARD_NAME_RE.match(child.name)
        ),
        key=lambda p: p.name,
    )


def _fact_archive_typed_id(fact_id: object) -> str:
    """Layer-1 mirror of ``memory.facts._shared._speaker_trust_fact_id``."""
    if isinstance(fact_id, str) and not fact_id.startswith(_TYPED_FACT_ID_PREFIX):
        return fact_id
    try:
        payload = json.dumps(
            fact_id,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        payload = repr(fact_id)
    kind = "str" if isinstance(fact_id, str) else type(fact_id).__name__
    return f"{_TYPED_FACT_ID_PREFIX}{kind}:{payload}"


def _fact_archive_row_identity(row: dict[str, Any]) -> tuple[str, str, str, str] | None:
    """Layer-1 mirror of ``memory.facts._shared._fact_scoped_identity`` without importing ``memory``.

    Preserves typed fact IDs as well as ``subject_kind``, ``subject_id``, and
    ``scope`` so rows sharing an ID/entity/scope across distinct subjects never
    overwrite one another when flattening sharded archives for cloudsave.
    """
    raw_id = row.get("id")
    if raw_id is None or raw_id == "":
        return None
    try:
        hash(raw_id)
    except TypeError:
        return None
    typed_id = _fact_archive_typed_id(raw_id)
    kind_raw = row.get("subject_kind")
    subj_raw = row.get("subject_id")
    scope_raw = row.get("scope")
    if (
        isinstance(kind_raw, str)
        and isinstance(subj_raw, str)
        and isinstance(scope_raw, str)
    ):
        kind_s = kind_raw.strip()
        subj_s = subj_raw.strip()
        scope_s = scope_raw.strip()
        if (
            kind_s in _VALID_SUBJECT_KINDS
            and subj_s
            and scope_s
            and scope_s != "legacy_private"
            and (
                kind_s != "group_participant"
                or (len(subj_s.split(":")) == 3 and all(subj_s.split(":")))
            )
        ):
            return (typed_id, kind_s, subj_s, scope_s)
    return (
        typed_id,
        str(kind_raw or ""),
        str(subj_raw or ""),
        str(scope_raw or ""),
    )


# Files already reported as skipped, keyed by path -> (mtime_ns, size). The
# cloudsave page polls the summary, which materializes the archive each time; a
# damaged shard is reported once per on-disk version, repeats go to debug.
_SKIPPED_FACT_ARCHIVE_WARNED: dict[str, tuple[int, int]] = {}
_SKIPPED_FACT_ARCHIVE_WARNED_MAX = 512


def _report_skipped_fact_archive_file(character_dir: Path, src: Path, reason: str) -> None:
    """Log a skipped facts archive file at warning level once per file version."""
    try:
        st = src.stat()
        version: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
    except OSError:
        version = None
    key = str(src)
    if version is not None and _SKIPPED_FACT_ARCHIVE_WARNED.get(key) == version:
        logger.debug(
            "cloudsave: still skipping facts archive file %s/%s: %s",
            character_dir.name,
            src.name,
            reason,
        )
        return
    if version is not None:
        if len(_SKIPPED_FACT_ARCHIVE_WARNED) >= _SKIPPED_FACT_ARCHIVE_WARNED_MAX:
            _SKIPPED_FACT_ARCHIVE_WARNED.clear()
        _SKIPPED_FACT_ARCHIVE_WARNED[key] = version
    logger.warning(
        "cloudsave: skipping facts archive file %s/%s: %s",
        character_dir.name,
        src.name,
        reason,
    )


def _merge_fact_archive_rows(
    loaded_files: list[tuple[Path, list[Any]]], *, require_equivalent_copies: bool = False,
) -> list[dict[str, Any]]:
    """Keep the last scoped copy, retaining every row without a stable identity.

    Shards have read precedence over older files. Within a legacy snapshot,
    only identical retry copies can be folded safely.
    """
    merged: list[dict[str, Any]] = []
    positions: dict[tuple[str, str, str, str], int] = {}
    for _src, loaded in loaded_files:
        for row in loaded:
            if not isinstance(row, dict):
                continue
            ident = _fact_archive_row_identity(row)
            if ident is not None and ident in positions:
                previous = merged[positions[ident]]
                if require_equivalent_copies and archive_row_key(previous) != archive_row_key(row):
                    raise ValueError("conflicting archived fact")
                replacement = row
                if previous.get("arbitration_archived_at") and not row.get("arbitration_archived_at"):
                    replacement = dict(row)
                    for marker_key in ("arbitration_archived_at", "arbitration_reason", "superseded_by"):
                        if marker_key in previous:
                            replacement[marker_key] = previous[marker_key]
                merged[positions[ident]] = replacement
                continue
            if ident is not None:
                positions[ident] = len(merged)
            merged.append(row)
    return merged


def _dump_fact_archive(rows: list[dict[str, Any]]) -> bytes:
    return json.dumps(rows, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")


def _read_pending_fact_archive(flat_path: Path, *, mixed: bool) -> list[dict[str, Any]] | bytes:
    """Fold equivalent retries or return the original bytes for recovery."""
    from utils.file_utils import read_bytes_tolerating_replace

    raw = read_bytes_tolerating_replace(flat_path)
    try:
        rows = parse_archive_rows(raw)
        return _merge_fact_archive_rows([(flat_path, rows)], require_equivalent_copies=True)
    except (ValueError, RecursionError):
        # In a mixed backup, only an array can be joined with the shard view.
        # Check its shape without re-encoding conflicting rows or duplicate keys.
        # Truncated and non-array files still follow the damaged-file policy.
        if mixed and not isinstance(json.loads(raw.decode("utf-8")), list):
            raise
        return raw


def _materialize_facts_archive_bytes(character_dir: Path) -> tuple[bytes, list[Path]] | None:
    """Materialize canonical flat ``facts_archive.json`` UTF-8 bytes from legacy + shards.

    Used by BOTH cloudsave staging (``_stage_export_memory_file``) and local
    fingerprint hashing (``_memory_file_hashes_from_root``) so local and cloud
    hashes remain byte-for-byte identical after flat-to-shard migration.

    A shard that cannot be parsed (any ``ValueError`` from the JSON
    reader, e.g. truncated JSON or an integer literal over the int-string
    limit), whose top level is not a list, or that holds values strict UTF-8
    JSON cannot write back (``NaN`` / ``Infinity``, lone surrogates such as an
    escaped ``\\ud800``) is logged and skipped, matching
    the best-effort read on the recall side (``read_fact_archive_sync(strict=False)``).
    Raising here would take down the cloudsave summary, full export and
    single-character upload for every character. The returned source list only
    names files whose rows were merged. Other ``OSError`` values still
    propagate: a transient read failure must not upload an archive that
    silently lacks a readable shard.
    """
    from utils.file_utils import read_json_tolerating_replace

    flat_path = character_dir / "facts_archive.json"
    shard_paths = _list_fact_archive_shard_paths(character_dir)
    use_flat = safe_to_export_flat_archive(flat_path, character_dir / "fact_archive")
    if not shard_paths and not use_flat:
        # An already migrated source may survive an unlink failure. Even
        # after the final shard is emptied, never upload those rows again
        # via the per-character mirror's raw-file fallback.
        return (b"[]", []) if flat_path.is_file() else None

    candidates = [flat_path, *shard_paths] if use_flat else shard_paths
    loaded_files: list[tuple[Path, list[Any]]] = []
    conflicting_flat: bytes | None = None
    for src in candidates:
        try:
            if src == flat_path:
                # Resolve retries within the legacy source before giving any
                # shard precedence, including an unrelated or empty shard.
                loaded = _read_pending_fact_archive(src, mixed=bool(shard_paths))
                if isinstance(loaded, bytes):
                    conflicting_flat = loaded
                    continue
                if not shard_paths:
                    return _dump_fact_archive(loaded), [flat_path]
            else:
                loaded = read_json_tolerating_replace(str(src))
        except FileNotFoundError:
            if not shard_paths:
                raise
            # Removed between listing and reading (e.g. an emptied shard was unlinked).
            continue
        except (ValueError, RecursionError) as exc:
            # ValueError covers JSONDecodeError, UnicodeDecodeError and the
            # int-string conversion limit.
            _report_skipped_fact_archive_file(character_dir, src, f"unreadable: {exc}")
            continue
        if not isinstance(loaded, list):
            _report_skipped_fact_archive_file(
                character_dir, src, f"top level is {type(loaded).__name__}, not a list",
            )
            continue
        loaded_files.append((src, loaded))

    try:
        payload = _dump_fact_archive(_merge_fact_archive_rows(loaded_files))
    except ValueError:
        # Only reached when some file carries NaN / Infinity or a lone surrogate
        # (UnicodeEncodeError); find the culprits file by file so the common
        # path serializes the archive once. The check runs the exact encoder
        # used for the payload, on the rows the merge would keep.
        writable: list[tuple[Path, list[Any]]] = []
        for src, loaded in loaded_files:
            try:
                _dump_fact_archive([row for row in loaded if isinstance(row, dict)])
            except ValueError as exc:
                _report_skipped_fact_archive_file(character_dir, src, f"not writable as strict UTF-8 JSON: {exc}")
                continue
            writable.append((src, loaded))
        loaded_files = writable
        payload = _dump_fact_archive(_merge_fact_archive_rows(loaded_files))
    sources = [src for src, _loaded in loaded_files]
    if conflicting_flat is not None:
        # Keep the original array contents verbatim and append the readable
        # shard view. The importer sees every conflict and rejects the snapshot
        # before publishing. Only a verified array can have a nonempty suffix.
        sources.insert(0, flat_path)
        if payload == b"[]":
            return conflicting_flat, sources
        prefix, bracket, tail = conflicting_flat.rpartition(b"]")
        payload = prefix + b"," + payload[1:-1] + bracket + tail
    return payload, sources


@dataclass(frozen=True)
class _StagedFactArchive:
    directory: Path
    checksums: dict[str, str]

    def verify(self, directory: Path) -> None:
        # A valid JSON array can still be incomplete. Compare the exact files
        # and bytes we planned, not just what survived the previous write.
        if {child.name for child in directory.iterdir()} != self.checksums.keys() or any(
            _sha256_file(directory / name) != checksum for name, checksum in self.checksums.items()
        ):
            raise OSError("fact archive verification failed")


RuntimeTargets = dict[Path, Path | _StagedFactArchive]


def _reflection_receipt(legacy_path: Path) -> Path:
    # Only this migration receipt belongs to the portable archive protocol.
    # The cold records alongside it are local to their owning device.
    return legacy_path.parent / "reflection_archive" / MIGRATION_SENTINEL_FILENAME


def _stage_imported_archives(
    stage_root: Path,
    runtime_targets: RuntimeTargets,
    character_dirs: Iterable[Path],
) -> tuple[set[Path], set[Path]]:
    """Plan archive replacements and return obsolete files and shard directories.

    A whole fact shard directory is one backup target, even on a first import
    when rollback must remove it entirely. Local cold shards are independent.
    """
    obsolete_files: set[Path] = set()
    obsolete_dirs: set[Path] = set()
    flats: dict[Path, Path | None] = {directory / "facts_archive.json": None for directory in character_dirs}
    for target, staged in runtime_targets.items():
        if isinstance(staged, _StagedFactArchive):
            raise ValueError("archive replacement was already prepared")
        if target.name == "facts_archive.json":
            flats[target] = staged
        elif target.name == REFLECTION_ARCHIVE_LEGACY_FILENAME:
            # A pre-fingerprint receipt hides *any* later flat import. Retire
            # only this obsolete receipt, never the local reflection shards.
            marker = _reflection_receipt(target)
            receipt = _load_json_if_exists(marker)
            if (
                isinstance(receipt, dict)
                and receipt.get("source") == target.name
                and "source_sha256" not in receipt
                and (not target.is_file() or target.read_bytes() != staged.read_bytes())
            ):
                obsolete_files.add(marker)

    for flat, source in sorted(flats.items()):
        folder = flat.parent / "fact_archive"
        existing = _list_fact_archive_shard_paths(flat.parent)
        if pending_flat_archive(flat, folder):
            validate_fact_archive_replacement(
                parse_archive_rows(flat.read_bytes()),
                (parse_archive_rows(path.read_bytes()) for path in existing),
                identity_fn=_fact_archive_row_identity,
            )
        if flat.is_file():
            obsolete_files.add(flat)
        if source is None:
            if folder.exists():
                obsolete_dirs.add(folder)
            continue
        shards = plan_fact_archive_shards(
            parse_archive_rows(source.read_bytes()),
            identity_fn=_fact_archive_row_identity,
            occupied=(path.relative_to(flat.parent).as_posix() for path in existing),
        )
        # Only our generated files can enter this private directory, even if
        # the cloud manifest also contains a path under the staging root.
        workspace = Path(tempfile.mkdtemp(prefix="archive-", dir=stage_root))
        checksums = {}
        for relative, entries in shards.items():
            data = _dump_fact_archive(entries)
            checksums[Path(relative).name] = _sha256_bytes(data)
            _stage_bytes_file(workspace, relative, data)
        archive = _StagedFactArchive(workspace / "fact_archive", checksums)
        archive.verify(archive.directory)
        del runtime_targets[flat]
        runtime_targets[folder] = archive
    return obsolete_files, obsolete_dirs


def _put_back_fact_archive(displaced: Path, target: Path) -> None:
    """Reinstate the complete prior set after a failed publication."""
    try:
        displaced.rename(target)
    except OSError:
        # A reader of a moved shard can prevent moving it back. Copy
        # privately so even a failed copy cannot expose half the archive.
        recovery = displaced.parent / "recovery"
        try:
            shutil.copytree(displaced, recovery)
            recovery.rename(target)
        except OSError:
            if target.exists():
                raise
            # The reader may have released its handle during the copy.
            # If still blocked, keep the original set for recovery.
            displaced.rename(target)


def _replace_fact_archive(
    target: Path, source: Path | _StagedFactArchive | None, *, touched: set[Path] | None = None,
) -> None:
    """Install or retire a whole shard set, including its migration receipt."""
    if source is None and not target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(dir=target.parent, prefix=".fact-swap-"))
    prepared = workspace / "fact_archive"
    displaced = workspace / "displaced"
    settled = False
    try:
        if isinstance(source, _StagedFactArchive):
            for name in source.checksums:
                _facade._apply_runtime_file(source.directory / name, prepared / name)
            source.verify(prepared)
        elif source is not None:
            shutil.copytree(source, prepared)
        # On Windows a reader can prevent this rename. Do not remove any
        # part of the live archive before the entire directory can move.
        if target.exists():
            target.rename(displaced)
            # Even a failure during compensation now needs the saved archive.
            if touched is not None:
                touched.add(target)
        try:
            if source is not None:
                prepared.rename(target)
                if touched is not None:
                    touched.add(target)
            settled = True
        except OSError:
            if displaced.exists():
                _put_back_fact_archive(displaced, target)
                settled = True
                if touched is not None:
                    touched.discard(target)
            raise
    finally:
        # A failed compensating copy must keep the displaced files.
        # Cleanup can only discard detached copies, never a live shard.
        if settled or not displaced.exists():
            shutil.rmtree(workspace, ignore_errors=True)


def _apply_runtime_targets(
    runtime_targets: RuntimeTargets, obsolete_archives: Iterable[Path],
    obsolete_files: set[Path], touched: set[Path],
) -> None:
    """Withdraw legacy facts before any new shard can coexist with them."""
    for flat in sorted(path for path in obsolete_files if path.name == "facts_archive.json"):
        if flat.exists():
            flat.unlink()
            touched.add(flat)
        obsolete_files.remove(flat)
    for target, staged in runtime_targets.items():
        if isinstance(staged, _StagedFactArchive):
            _replace_fact_archive(target, staged, touched=touched)
    for target in obsolete_archives:
        _replace_fact_archive(target, None, touched=touched)
    for target, staged in runtime_targets.items():
        if not isinstance(staged, _StagedFactArchive):
            # File writers may raise after replacing a file or changing a
            # related journal. Those attempts need their before-image too.
            touched.add(target)
            _facade._apply_runtime_file(staged, target)


def _stage_file_copy(stage_root: Path, relative_path: str, source_path: Path) -> Path:
    staged_path = stage_root / relative_path
    staged_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_path, staged_path)
    return staged_path


def _looks_like_sqlite_database(source_path: Path) -> bool:
    try:
        if source_path.stat().st_size < len(SQLITE_FILE_HEADER):
            return False
        with open(source_path, "rb") as file_obj:
            return file_obj.read(len(SQLITE_FILE_HEADER)) == SQLITE_FILE_HEADER
    except OSError:
        return False


def _run_sqlite_shadow_copy(source_path: Path, target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    journal_mode = ""

    with sqlite3.connect(str(source_path), timeout=5.0, isolation_level=None) as source_conn:
        source_conn.execute("PRAGMA busy_timeout = 5000")
        try:
            row = source_conn.execute("PRAGMA journal_mode").fetchone()
            journal_mode = str(row[0]).lower() if row and row[0] is not None else ""
        except sqlite3.DatabaseError:
            journal_mode = ""

        if journal_mode == "wal":
            try:
                checkpoint_row = source_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() or ()
                if checkpoint_row and int(checkpoint_row[0] or 0) != 0:
                    logger.warning(
                        "SQLite wal_checkpoint(TRUNCATE) reported busy=%s for %s; continuing with backup API",
                        checkpoint_row[0],
                        source_path,
                    )
            except sqlite3.DatabaseError as exc:
                logger.warning(
                    "SQLite wal_checkpoint(TRUNCATE) failed for %s; continuing with backup API: %s",
                    source_path,
                    exc,
                )

        with sqlite3.connect(str(target_path), timeout=5.0, isolation_level=None) as target_conn:
            target_conn.execute("PRAGMA busy_timeout = 5000")
            source_conn.backup(target_conn)
            quick_check = target_conn.execute("PRAGMA quick_check").fetchone()
            quick_check_result = str(quick_check[0]) if quick_check and quick_check[0] is not None else ""
            if quick_check_result.lower() != "ok":
                raise sqlite3.DatabaseError(
                    f"shadow copy integrity check failed for {source_path}: {quick_check_result or 'unknown'}"
                )


def _memory_export_source(path: Path) -> Path | bytes | None:
    """Select the same logical input for both cloud mirrors and their hashes.

    Facts are portable as one array. Reflection shards stay local, but an
    uncommitted legacy reflection file still travels byte for byte. A receipt
    read failure must abort the export before any cloud file is replaced.
    """
    if path.name == "facts_archive.json":
        materialized = _materialize_facts_archive_bytes(path.parent)
        return materialized[0] if materialized is not None else None
    if path.name == REFLECTION_ARCHIVE_LEGACY_FILENAME:
        return path if safe_to_export_flat_archive(path, _reflection_receipt(path).parent) else None
    return path if path.is_file() else None


def _stage_export_memory_file(stage_root: Path, relative_path: str, path: Path) -> Path | None:
    source = _memory_export_source(path)
    if source is None:
        return None
    if isinstance(source, bytes):
        return _stage_bytes_file(stage_root, relative_path, source)
    return _stage_memory_file(stage_root, relative_path, source)


def _stage_memory_file(stage_root: Path, relative_path: str, source_path: Path) -> Path:
    if source_path.name != "time_indexed.db" or not _looks_like_sqlite_database(source_path):
        return _stage_file_copy(stage_root, relative_path, source_path)

    staged_path = stage_root / relative_path
    try:
        _run_sqlite_shadow_copy(source_path, staged_path)
        return staged_path
    except sqlite3.DatabaseError as exc:
        raise RuntimeError(f"failed to create SQLite shadow copy for {source_path}: {exc}") from exc


def retire_recent_keys_before_replace(target_path: Path, source_path: Path | None) -> None:
    """Record keyed ``recent.json`` entries a cloud apply is about to drop (``source_path=None``: a delete).

    Cloud applies replace or delete ``recent.json`` outside
    ``write_recent_payload_unlocked``; this is the same comparison
    (``retire_removed_keyed_entries``), done before the file changes.
    """
    from utils.recent_file import read_keyed_payload, retire_removed_keyed_entries

    if target_path.name != "recent.json" or not target_path.exists():
        return
    new = [] if source_path is None else read_keyed_payload(source_path)
    retire_removed_keyed_entries(target_path, None, new)


def _apply_runtime_file(source_path: Path, target_path: Path) -> None:
    retire_recent_keys_before_replace(target_path, source_path)
    if source_path.name == "time_indexed.db" and _looks_like_sqlite_database(source_path):
        target_looks_like_sqlite = not target_path.exists() or _looks_like_sqlite_database(target_path)
        if target_looks_like_sqlite:
            try:
                _run_sqlite_shadow_copy(source_path, target_path)
                return
            except sqlite3.DatabaseError as exc:
                raise RuntimeError(f"failed to apply SQLite backup copy for {target_path}: {exc}") from exc

    _facade._atomic_copy_file(source_path, target_path)


def _list_existing_cloudsave_files(config_manager) -> set[str]:
    existing_files: set[str] = set()
    for prefix in MANAGED_CLOUDSAVE_PREFIXES:
        prefix_path = config_manager.cloudsave_dir / prefix.rstrip("/")
        if not prefix_path.exists():
            continue
        for file_path in prefix_path.rglob("*"):
            if file_path.is_file():
                existing_files.add(str(file_path.relative_to(config_manager.cloudsave_dir)).replace("\\", "/"))
    return existing_files


def _cleanup_empty_parent_dirs(path: Path, stop_at: Path) -> None:
    current = path.parent
    while current != stop_at and current.exists():
        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent


def _build_manifest_fingerprint(
    *,
    client_id: str,
    sequence_number: int,
    files: dict[str, Any],
    snapshot_kind: str = "",
) -> str:
    payload = {
        "client_id": client_id,
        "sequence_number": int(sequence_number),
        "files": files,
    }
    normalized_snapshot_kind = str(snapshot_kind or "").strip()
    if normalized_snapshot_kind:
        payload["snapshot_kind"] = normalized_snapshot_kind
    return _sha256_bytes(_json_canonical_dumps(payload).encode("utf-8"))


def _normalize_tombstone_entry(entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    character_name = str(entry.get("character_name") or entry.get("name") or "").strip()
    if not character_name:
        return None
    try:
        sequence_number = int(entry.get("sequence_number") or 0)
    except (TypeError, ValueError):
        sequence_number = 0
    return {
        "character_name": character_name,
        "deleted_at": str(entry.get("deleted_at") or ""),
        "sequence_number": sequence_number,
    }


def _normalize_tombstones_state(payload: Any) -> dict[str, Any]:
    raw_entries = []
    if isinstance(payload, dict):
        raw_entries = payload.get("tombstones") or []
    elif isinstance(payload, list):
        raw_entries = payload

    normalized_entries: dict[str, dict[str, Any]] = {}
    for raw_entry in raw_entries:
        normalized_entry = _normalize_tombstone_entry(raw_entry)
        if normalized_entry is None:
            continue
        key = normalized_entry["character_name"]
        existing_entry = normalized_entries.get(key)
        if existing_entry is None or normalized_entry["sequence_number"] >= existing_entry["sequence_number"]:
            normalized_entries[key] = normalized_entry

    return {
        "version": 1,
        "tombstones": [
            normalized_entries[name]
            for name in sorted(normalized_entries)
        ],
    }


def _load_local_tombstones_state(config_manager) -> dict[str, Any]:
    return _normalize_tombstones_state(config_manager.load_character_tombstones_state())


def _save_local_tombstones_state(config_manager, payload: Any) -> dict[str, Any]:
    normalized_state = _normalize_tombstones_state(payload)
    config_manager.save_character_tombstones_state(normalized_state)
    return normalized_state


def _load_tombstone_names_from_state_path(state_path: Path) -> set[str]:
    payload = _load_json_if_exists(state_path)
    normalized_state = _normalize_tombstones_state(payload)
    return {
        entry["character_name"]
        for entry in normalized_state.get("tombstones") or []
        if isinstance(entry, dict) and entry.get("character_name")
    }


def _make_tombstones_catalog_payload(*, tombstones: list[dict[str, Any]], sequence_number: int, exported_at: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "sequence_number": sequence_number,
        "exported_at_utc": exported_at,
        "tombstones": deepcopy(tombstones),
    }


def _load_json_if_exists(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        with open(path, "r", encoding="utf-8") as file_obj:
            return json.load(file_obj)
    except Exception:
        return None


# Public aliases for helpers consumed outside the package
# (``utils/steam_cloud_bundle.py``).
create_staging_workspace = _create_staging_workspace
atomic_copy_file = _atomic_copy_file
load_json_if_exists = _load_json_if_exists
