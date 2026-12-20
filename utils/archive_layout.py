"""On-disk archive layout shared by local sync and Steam snapshot import.

A portable archive is one ordered array. Prepare the *entire* native file
set before entering the caller's existing publish/rollback transaction.
Planning is pure. The compatibility reader uses only local files.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from config import ARCHIVE_FILE_MAX_ENTRIES
from utils.file_utils import read_bytes_tolerating_replace, read_json_tolerating_replace

MIGRATION_SENTINEL_FILENAME = ".migrated_from_flat"
REFLECTION_ARCHIVE_LEGACY_FILENAME = "reflections_archive.json"

FACT_ARCHIVE_DATE_FIELDS = ("archived_at", "weak_archived_at", "created_at")


def archive_object(pairs: list[tuple[str, object]]) -> dict:
    """A repeated key would lose the original value during conversion."""
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("duplicate archive key")
    return row


def archive_row_key(row: dict) -> bytes:
    if not isinstance(row, dict):
        raise ValueError("invalid archive entry")
    return json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def parse_archive_rows(raw: bytes) -> list[dict]:
    rows = json.loads(raw.decode("utf-8"), object_pairs_hook=archive_object)
    if not isinstance(rows, list):
        raise ValueError("invalid archive")
    for row in rows:
        archive_row_key(row)
    return rows


def archive_source_stamp(source: str | Path) -> list[int] | None:
    """Observe in-place restores without rereading a committed flat archive."""
    info = os.stat(source)
    fields = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    if os.name == "nt":
        # On our Windows runtime st_ctime is creation time. Restoring mtime
        # after an equal-length rewrite would leave all five fields unchanged.
        from utils.storage.file_metadata import windows_change_time_ns

        try:
            changed = windows_change_time_ns(Path(source).absolute())
        except OSError:
            return None
        if changed <= 0:
            return None
        fields.append(changed)
    return fields


def read_flat_archive_receipt(folder: str | Path) -> dict | None:
    """Read a migration receipt. Only a missing marker means no receipt.

    A failed stat or a busy receipt must abort the export. Treating it as an
    absent receipt could publish retired rows. Treating it as a successful
    migration could discard a genuine legacy import from the backup.
    """
    marker = os.path.join(folder, MIGRATION_SENTINEL_FILENAME)
    # A plain legacy archive has no receipt. Repeated recall must not
    # reopen a missing file, and isfile() would also hide access errors.
    try:
        marker_info = os.stat(marker)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(marker_info.st_mode):
        raise OSError("Invalid archive migration receipt")
    try:
        receipt = read_json_tolerating_replace(marker)
    except (ValueError, RecursionError) as exc:
        raise OSError("Invalid archive migration receipt") from exc
    if not isinstance(receipt, dict) or not isinstance(receipt.get("source"), str) or not receipt["source"]:
        raise OSError("Invalid archive migration receipt")
    return receipt


def _select_flat_archive(source: str | Path, receipt: dict | None) -> tuple[bool, bytes | None]:
    """Return eligibility and the bytes already read to compare a digest."""
    if receipt is None or receipt["source"] != os.path.basename(source):
        return True, None
    if "source_sha256" not in receipt:
        # Early reflection receipts predate fingerprints and already
        # suppressed the original file after a successful migration.
        return os.path.basename(source) != REFLECTION_ARCHIVE_LEGACY_FILENAME, None
    digest = receipt["source_sha256"]
    if not isinstance(digest, str) or len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
        raise OSError("Invalid archive migration digest")
    stamp = receipt.get("source_stamp")
    if stamp and stamp == archive_source_stamp(source):
        return False, None
    data = read_bytes_tolerating_replace(source)
    return digest != hashlib.sha256(data).hexdigest(), data


def safe_to_export_flat_archive(source: str | Path, folder: str | Path) -> bool:
    """Select a pending legacy import before publishing a portable snapshot."""
    try:
        info = os.stat(source)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    return _select_flat_archive(source, read_flat_archive_receipt(folder))[0]


def read_flat_archive_for_export(
    source: str | Path, *, receipt: dict | None, expected_digest: bytes | None = None,
) -> bytes | None:
    """Pack the bytes compared to the caller's original receipt snapshot."""
    selected, data = _select_flat_archive(source, receipt)
    if data is None and (selected or expected_digest is not None):
        data = read_bytes_tolerating_replace(source)
    if expected_digest is not None and data is not None and hashlib.sha256(data).digest() != expected_digest:
        raise OSError("Archive changed during export")
    return data if selected else None


def pending_flat_archive(source: str | Path, folder: str | Path) -> bool:
    """On replacement, validate any uncertain local source for conflicts."""
    try:
        return safe_to_export_flat_archive(source, folder)
    except OSError:
        return True


def _archive_identities(rows: list[dict], identity_fn: Callable[[dict], object]) -> dict:
    identities = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid archive entry")
        identity = identity_fn(row)
        if identity is None:
            identities[None] = None
        elif identity not in identities:
            identities[identity] = row
        elif archive_row_key(identities[identity]) != archive_row_key(row):
            raise ValueError("conflicting archived fact")
    return identities


def validate_fact_archive_replacement(
    legacy_rows: list[dict], existing_shards: Iterable[list[dict]], *, identity_fn: Callable[[dict], object],
) -> None:
    """Do not retire different versions of a fact based on read precedence alone."""
    identities = _archive_identities(legacy_rows, identity_fn)
    for shard in existing_shards:
        if None in identities:
            raise ValueError("unresolved legacy archive")
        for row in shard:
            identity = identity_fn(row)
            if identity in identities and archive_row_key(identities[identity]) != archive_row_key(row):
                raise ValueError("conflicting archived fact")


def archive_day(row: dict, fields: tuple[str, ...], default: str) -> str:
    for field in fields:
        value = row.get(field)
        if isinstance(value, str) and value:
            try:
                return datetime.fromisoformat(value).date().isoformat()
            except ValueError:
                continue
    return default


def fact_archive_buckets(rows: list[dict]) -> dict[str, list[dict]]:
    """Keep imported history out of the open partition scanned by every append.

    Shard dates are storage partitions. Historical rows keep their own
    timestamps. Older clients can export unordered or undated rows. Group
    such a batch under the last closed day instead of reordering it, and
    clamp today's and future timestamps so later retries always win.
    """
    closed = (datetime.now().date() - timedelta(days=1)).isoformat()
    buckets: dict[str, list[dict]] = {}
    previous = ""
    for row in rows:
        day = min(archive_day(row, FACT_ARCHIVE_DATE_FIELDS, closed), closed)
        if day < previous:
            return {closed: rows}
        buckets.setdefault(day, []).append(row)
        previous = day
    return buckets or {closed: rows}


def plan_fact_archive_shards(
    rows: list[dict],
    *,
    identity_fn: Callable[[dict], object],
    occupied: Iterable[str] = (),
) -> dict[str, list[dict]]:
    """Produce fresh, bounded shards in the source's exact read order.

    An explicit empty archive still has a native representation so its
    cloud fingerprint differs from absence.
    """
    _archive_identities(rows, identity_fn)
    buckets = fact_archive_buckets(rows)
    reserved = set(occupied)
    result = {}
    for day, group in buckets.items():
        limit = ARCHIVE_FILE_MAX_ENTRIES
        count = max(1, (len(group) + limit - 1) // limit)
        names = set()
        while len(names) < count:
            name = f"fact_archive/{day}_{uuid4().hex[:8]}.json"
            if name not in reserved:
                names.add(name)
        for index, name in enumerate(sorted(names)):
            result[name] = group[index * limit:(index + 1) * limit]
    return result
