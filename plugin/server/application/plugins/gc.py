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

"""Garbage collector for compact ``.g/.v`` plugin directories and ``pending_gc``.

Responsibilities:
1. Drain ``HostStateStore.pending_gc`` entries using Windows long-path safe
   :func:`plugin.utils.long_path.rmtree_long`, removing each entry from
   ``plugin_host_state.json`` only after confirming the target is gone.
2. Sweep unreferenced orphan ``.g/<8hex>`` generation directories not pointed to
   by any active plugin's ``rel_code_path``.
3. Sweep zero-referenced ``.v/<vendor_key>`` shared vendor directories not
   referenced by any active plugin's ``vendor_key`` and prune orphaned
   ``vendor_refs`` records.
4. Provide :func:`purge_uninstalled_runtime_caches` to delete regenerable
   ``meta-cache/<plugin_id>/`` and ``capability-reports/<sha256(id)>.json``
   artifacts when a plugin is uninstalled.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import stat
import time
import tomllib
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from plugin.logging_config import get_logger
from plugin.server.application.plugins.code_catalog import (
    GENERATION_ID_RE,
    GENERATIONS_DIR_NAME,
    VENDORS_DIR_NAME,
    PluginCodeCatalog,
    _is_valid_plugin_dir_name,
    _relative_parts_strictly_under,
    is_symlink_or_reparse_point,
    normalize_rel_key,
)
from plugin.server.application.plugins.operation_lock import plugin_operation_lock
from plugin.server.domain.errors import ServerDomainError
from plugin.server.domain.normalization import is_valid_plugin_id
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    get_host_state_store,
    iter_installs_in_doc,
    maintenance_mode_error_types,
    make_default_plugin_entry,
    make_default_runtime_entry,
    make_install_key,
    validate_relative_path,
)
from plugin.utils.asyncio_utils import await_cancellation_safe
from plugin.utils.long_path import rmtree_long, to_long_path

logger = get_logger("server.application.plugins.gc")

_SAFE_CACHE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_LEGACY_UNINSTALL_TX_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_LEGACY_PROFILE_DELETING_RE = re.compile(r"^\.[A-Za-z0-9._-]+\.deleting-[0-9a-f]{32}$")
_META_CACHE_REL_DIR = Path("plugin-runtime") / "meta-cache"
_CAPABILITY_REPORTS_REL_DIR = Path("plugin-runtime") / "capability-reports"


@dataclass(frozen=True, slots=True)
class GarbageCollectReport:
    """Structured summary of one garbage-collection pass."""

    pending_gc_deleted: tuple[str, ...] = ()
    pending_gc_failed: tuple[str, ...] = ()
    orphan_generations_deleted: tuple[str, ...] = ()
    orphan_vendors_deleted: tuple[str, ...] = ()
    orphan_vendor_refs_pruned: tuple[str, ...] = ()
    skipped_corrupt_state: bool = False

    @property
    def total_deleted(self) -> int:
        return (
            len(self.pending_gc_deleted)
            + len(self.orphan_generations_deleted)
            + len(self.orphan_vendors_deleted)
        )


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


_norm_rel_key = normalize_rel_key


def enqueue_pending_gc_in_draft(
    draft: dict[str, Any],
    rel_path: str,
    *,
    kind: str = "code_gen",
    now_iso: str | None = None,
) -> None:
    """Append ``rel_path`` to ``draft['pending_gc']`` if not already present."""
    validated = validate_relative_path(rel_path, field_name="pending_gc.rel_path")
    posix_rel = validated.replace("\\", "/")
    norm_key = _norm_rel_key(posix_rel)
    pending = draft.setdefault("pending_gc", [])
    for existing in pending:
        if isinstance(existing, Mapping):
            existing_rel = existing.get("rel_path")
            if isinstance(existing_rel, str) and _norm_rel_key(existing_rel) == norm_key:
                return
    pending.append(
        {
            "kind": kind,
            "rel_path": posix_rel,
            "enqueued_at": now_iso or _utc_now_iso(),
        }
    )


def remove_pending_gc_in_draft(draft: dict[str, Any], rel_path: str) -> None:
    """Remove any ``pending_gc`` entry matching ``rel_path`` from ``draft``."""
    norm_key = _norm_rel_key(rel_path)
    pending = draft.get("pending_gc")
    if not isinstance(pending, list):
        return
    draft["pending_gc"] = [
        item
        for item in pending
        if not (
            isinstance(item, Mapping)
            and isinstance(item.get("rel_path"), str)
            and _norm_rel_key(item["rel_path"]) == norm_key
        )
    ]


def _collect_active_references(
    snap: Mapping[str, Any],
) -> tuple[set[str], set[str], set[str]]:
    """Extract ``(active_rel_code_keys, active_gen_ids, active_vendor_keys)``."""
    active_rel_keys: set[str] = set()
    active_gen_ids: set[str] = set()
    active_vendor_keys: set[str] = set()

    for _install_key, inst in iter_installs_in_doc(snap, include_removed=False):
        vendor_key = inst.get("vendor_key")
        if isinstance(vendor_key, str) and vendor_key:
            active_vendor_keys.add(vendor_key)
        if inst.get("root_id") != "user":
            continue
        rel = inst.get("rel_code_path")
        if isinstance(rel, str) and rel:
            posix_rel = rel.replace("\\", "/").strip("/")
            active_rel_keys.add(_norm_rel_key(posix_rel))
            parts = posix_rel.split("/")
            if len(parts) >= 2 and parts[0] == GENERATIONS_DIR_NAME:
                active_gen_ids.add(parts[1])

    return active_rel_keys, active_gen_ids, active_vendor_keys


def _unlink_vendor_lock_marker(v_path: Path) -> None:
    """Unlink ``.neko-uv-lock.json`` inside ``v_path`` before deleting the venv tree."""
    marker_path = v_path / ".neko-uv-lock.json"
    long_marker = to_long_path(marker_path)
    if not os.path.lexists(long_marker) or is_symlink_or_reparse_point(marker_path):
        return
    try:
        os.unlink(long_marker)
    except FileNotFoundError:
        return
    except PermissionError:
        with suppress(OSError):
            os.chmod(long_marker, stat.S_IRUSR | stat.S_IWUSR)
        with suppress(FileNotFoundError):
            os.unlink(long_marker)


def _lexists_strict(long_path: str | Path) -> bool:
    """Return True if *long_path* exists (without following symlinks), False if absent.

    Unlike ``os.path.lexists``, ``PermissionError`` and other unexpected
    ``OSError`` failures propagate instead of falsely reporting absence.
    """
    try:
        os.lstat(long_path)
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False


def _delete_target_long(target: Path) -> bool:
    """Delete a directory or regular file via long-path helpers; return True if gone."""
    long_target = to_long_path(target)
    if not _lexists_strict(long_target):
        return True
    if is_symlink_or_reparse_point(target):
        raise ValueError(f"Refusing to delete symlink or reparse point: {target}")
    if os.path.isdir(long_target):
        rmtree_long(target)
    else:
        os.unlink(long_target)
    return not _lexists_strict(long_target)


def _prune_empty_generation_parent(target: Path, *, exec_root: Path) -> None:
    """Remove empty ``.g/<8hex>`` parent after deleting ``.g/<8hex>/<plugin_id>``."""
    gen_root = (exec_root / GENERATIONS_DIR_NAME).resolve(strict=False)
    parent = target.parent.resolve(strict=False)
    if parent.parent != gen_root:
        return
    if is_symlink_or_reparse_point(parent):
        return
    with suppress(OSError):
        os.rmdir(to_long_path(parent))


def _meta_cache_key_for_plugin_id(plugin_id: str) -> str:
    """Mirror ``packaged_metadata._cache_plugin_id`` key derivation."""
    candidate = str(plugin_id or "").strip() or "plugin"
    if (
        len(candidate) <= 64
        and candidate not in {".", ".."}
        and _SAFE_CACHE_ID_RE.fullmatch(candidate)
    ):
        return candidate
    return hashlib.sha256(
        candidate.encode("utf-8", errors="surrogatepass")
    ).hexdigest()[:16]


def purge_uninstalled_runtime_caches(
    plugin_id: str,
    *,
    runtime_data_root: Path | None = None,
) -> dict[str, bool]:
    """Delete regenerable runtime caches for an uninstalled plugin.

    Removes:
    - ``<DATA_ROOT>/plugin-runtime/meta-cache/<plugin_id>/``
    - ``<DATA_ROOT>/plugin-runtime/capability-reports/<sha256(plugin_id)>.json``
    """
    normalized_id = str(plugin_id or "").strip()
    if not normalized_id:
        return {"meta_cache_removed": False, "capability_report_removed": False}

    if runtime_data_root is None:
        from plugin.sdk.shared.core.base_runtime import resolve_runtime_data_root

        data_root = resolve_runtime_data_root().resolve(strict=False)
    else:
        data_root = Path(runtime_data_root).expanduser().resolve(strict=False)

    meta_removed = False
    meta_root = (data_root / _META_CACHE_REL_DIR).resolve(strict=False)
    cache_key = _meta_cache_key_for_plugin_id(normalized_id)
    meta_target = meta_root / cache_key
    rel_parts = _relative_parts_strictly_under(meta_target, meta_root)
    if (
        rel_parts is not None
        and len(rel_parts) == 1
        and os.path.lexists(to_long_path(meta_target))
        and not is_symlink_or_reparse_point(meta_target)
    ):
        try:
            meta_removed = _delete_target_long(meta_target)
        except (OSError, ValueError) as exc:
            logger.warning(
                "gc: failed to purge meta-cache for plugin_id={}: {}",
                normalized_id,
                exc,
            )

    report_removed = False
    reports_root = (data_root / _CAPABILITY_REPORTS_REL_DIR).resolve(strict=False)
    report_name = hashlib.sha256(normalized_id.encode("utf-8")).hexdigest() + ".json"
    report_target = reports_root / report_name
    report_parts = _relative_parts_strictly_under(report_target, reports_root)
    if (
        report_parts is not None
        and len(report_parts) == 1
        and os.path.lexists(to_long_path(report_target))
        and not is_symlink_or_reparse_point(report_target)
    ):
        try:
            os.unlink(to_long_path(report_target))
            report_removed = True
        except FileNotFoundError:
            report_removed = False
        except OSError as exc:
            logger.warning(
                "gc: failed to purge capability report for plugin_id={}: {}",
                normalized_id,
                exc,
            )

    return {
        "meta_cache_removed": meta_removed,
        "capability_report_removed": report_removed,
    }


def _is_write_fence_or_corrupt(exc: Exception, store: HostStateStore) -> bool:
    maintenance_errors = maintenance_mode_error_types() + (ServerDomainError,)
    return (
        isinstance(exc, maintenance_errors)
        or getattr(exc, "code", None) == "CLOUDSAVE_WRITE_FENCE_ACTIVE"
        or store.corrupt_locked
    )


def _has_symlink_or_junction_ancestor(target: Path) -> bool:
    cur = Path(os.path.abspath(str(target)))
    while True:
        if is_symlink_or_reparse_point(cur):
            return True
        parent = cur.parent
        if parent == cur:
            return False
        cur = parent


def _extract_pending_gc_keys(doc: Mapping[str, Any]) -> set[str]:
    keys: set[str] = set()
    for item in doc.get("pending_gc") or ():
        if isinstance(item, Mapping):
            rel = item.get("rel_path")
            if isinstance(rel, str) and rel:
                keys.add(_norm_rel_key(rel))
    return keys


def _read_valid_manifest_plugin_id(plugin_dir: Path, dir_name: str) -> str | None:
    manifest_path = plugin_dir / "plugin.toml"
    if is_symlink_or_reparse_point(manifest_path):
        return None
    try:
        metadata = os.lstat(to_long_path(manifest_path))
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not stat.S_ISREG(metadata.st_mode):
        return None
    try:
        with open(to_long_path(manifest_path), "rb") as handle:
            manifest = tomllib.load(handle)
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return None
    if not isinstance(manifest, Mapping):
        return None
    plugin_table = manifest.get("plugin")
    if not isinstance(plugin_table, Mapping):
        return None
    raw_id = plugin_table.get("id")
    if not isinstance(raw_id, str):
        return None
    plugin_id = raw_id.strip()
    if (
        not plugin_id
        or plugin_id in {".", ".."}
        or "/" in plugin_id
        or "\\" in plugin_id
        or "\x00" in plugin_id
    ):
        return None
    if plugin_id != dir_name and not is_valid_plugin_id(plugin_id):
        return None
    return plugin_id


def _is_regular_dir(path: Path) -> bool:
    try:
        metadata = os.lstat(to_long_path(path))
    except (FileNotFoundError, NotADirectoryError):
        return False
    if not stat.S_ISDIR(metadata.st_mode):
        return False
    return not is_symlink_or_reparse_point(path)


def _scan_valid_generation_candidates(
    gen_root: Path,
    pending_gc_keys: set[str],
) -> dict[str, list[tuple[int, str]]] | None:
    """Scan ``gen_root`` for manifest-bearing ``<8hex>/<id>`` dirs not queued in ``pending_gc``.

    Returns ``None`` when ``gen_root`` or any candidate generation dir cannot be
    scanned or inspected due to ``OSError``.
    """
    candidates_by_pid: dict[str, list[tuple[int, str]]] = {}
    try:
        gen_entries = sorted(os.scandir(to_long_path(gen_root)), key=lambda item: item.name)
    except OSError as exc:
        logger.warning("gc: failed to scan {} during generation scan: {}", gen_root, exc)
        return None

    had_scan_error = False
    for gen_entry in gen_entries:
        gen_id = gen_entry.name
        if GENERATION_ID_RE.fullmatch(gen_id) is None:
            continue
        gen_dir = gen_root / gen_id
        try:
            is_gen_dir = _is_regular_dir(gen_dir)
        except OSError as exc:
            logger.warning("gc: failed to inspect {} during generation scan: {}", gen_dir, exc)
            had_scan_error = True
            continue
        if not is_gen_dir:
            continue
        if _norm_rel_key(f"{GENERATIONS_DIR_NAME}/{gen_id}") in pending_gc_keys:
            continue
        try:
            plugin_entries = sorted(os.scandir(to_long_path(gen_dir)), key=lambda item: item.name)
        except OSError as exc:
            logger.warning("gc: failed to scan {} during generation scan: {}", gen_dir, exc)
            had_scan_error = True
            continue
        for plugin_entry in plugin_entries:
            dir_name = plugin_entry.name
            if not _is_valid_plugin_dir_name(dir_name):
                continue
            plugin_dir = gen_dir / dir_name
            try:
                is_plugin_dir = _is_regular_dir(plugin_dir)
            except OSError as exc:
                logger.warning("gc: failed to inspect {} during generation scan: {}", plugin_dir, exc)
                had_scan_error = True
                continue
            if not is_plugin_dir:
                continue
            rel_code_path = f"{GENERATIONS_DIR_NAME}/{gen_id}/{dir_name}"
            try:
                validate_relative_path(rel_code_path, field_name="rel_code_path")
            except ValueError:
                continue
            if _norm_rel_key(rel_code_path) in pending_gc_keys:
                continue
            try:
                plugin_id = _read_valid_manifest_plugin_id(plugin_dir, dir_name)
            except OSError as exc:
                logger.warning("gc: failed to read manifest in {} during generation scan: {}", plugin_dir, exc)
                had_scan_error = True
                continue
            if plugin_id is None:
                continue
            try:
                mtime_ns = os.lstat(to_long_path(plugin_dir)).st_mtime_ns
            except OSError as exc:
                logger.warning("gc: failed to stat {} during generation scan: {}", plugin_dir, exc)
                had_scan_error = True
                continue
            candidates_by_pid.setdefault(plugin_id, []).append((mtime_ns, rel_code_path))

    if had_scan_error:
        return None
    return candidates_by_pid


def reclaim_untracked_generations_sync(
    *,
    user_exec_root: Path | None = None,
    host_state_store: HostStateStore | None = None,
) -> tuple[str, ...]:
    """Recover untracked ``.g/<8hex>/<plugin_id>`` directories into ``HostStateStore``.

    Triggered on startup when ``plugin_host_state.json`` was absent before
    legacy import/load (loss/reset recovery, whether legacy flat files were
    imported or none existed). Once ``plugin_host_state.json`` exists,
    ``gc.run()`` treats it as the single source of truth and sweeps untracked
    ``.g/`` and ``.v/`` directories past ``orphan_grace_seconds`` (300s by
    default). Recovered plugins are recorded with ``channel="manual"`` and
    ``autostart_gate="pending"`` (fail-closed) so existing installations are not
    destroyed by startup GC and never silently autostart.
    """
    store = host_state_store if host_state_store is not None else get_host_state_store()
    exec_root = (
        Path(user_exec_root).expanduser().resolve(strict=False)
        if user_exec_root is not None
        else PluginCodeCatalog(host_state_store=store).user_exec_root
    )
    gen_root = exec_root / GENERATIONS_DIR_NAME
    try:
        if not _is_regular_dir(exec_root) or not _is_regular_dir(gen_root):
            return ()
    except OSError as exc:
        logger.warning(
            "gc: failed to inspect {} during untracked generation reclaim: {}",
            gen_root,
            exc,
        )
        return ()

    try:
        store.refresh_if_changed()
        if store.corrupt_locked:
            return ()
        store._assert_writable("reclaim_untracked_generations")
        snap = store.snapshot()
    except Exception as exc:
        if _is_write_fence_or_corrupt(exc, store):
            logger.warning(
                "gc: HostStateStore unavailable ({}); skipping untracked generation reclaim",
                type(exc).__name__,
            )
            return ()
        raise

    pending_gc_keys = _extract_pending_gc_keys(snap)
    candidates_by_pid = _scan_valid_generation_candidates(gen_root, pending_gc_keys)
    if not candidates_by_pid:
        return ()

    from plugin.server.application.plugin_lock_dependencies import (
        resolve_reusable_vendor_key,
    )

    newest_by_pid = {
        pid: max(cands, key=lambda item: (item[0], item[1]))[1]
        for pid, cands in candidates_by_pid.items()
    }
    vendor_key_by_pid = {
        pid: resolve_reusable_vendor_key(
            exec_root / rel_code_path,
            store=store,
            user_exec_root=exec_root,
        )
        for pid, rel_code_path in newest_by_pid.items()
    }

    def _apply_reclaim(draft: dict[str, Any]) -> tuple[str, ...]:
        draft_pending = _extract_pending_gc_keys(draft)
        active_pids: set[str] = set()
        active_rels: set[str] = set()
        for _key, inst in iter_installs_in_doc(draft, root_id="user", include_removed=False):
            pid = inst.get("plugin_id")
            if isinstance(pid, str) and pid.strip():
                active_pids.add(pid.strip())
            rel = inst.get("rel_code_path")
            if isinstance(rel, str) and rel:
                active_rels.add(_norm_rel_key(rel))

        installs = draft.setdefault("installs", {})
        plugins = draft.setdefault("plugins", {})
        reclaimed: list[str] = []
        now_iso = _utc_now_iso()

        for pid in sorted(newest_by_pid):
            rel_code_path = newest_by_pid[pid]
            norm_rel = _norm_rel_key(rel_code_path)
            if pid in active_pids or norm_rel in active_rels or norm_rel in draft_pending:
                continue
            install_key = make_install_key("user", rel_code_path)
            installs[install_key] = {
                "plugin_id": pid,
                "root_id": "user",
                "rel_code_path": rel_code_path,
                "channel": "manual",
                "reason": "user_requested",
                "source_detail": None,
                "vendor_key": vendor_key_by_pid.get(pid),
                "installed_at": now_iso,
                "updated_at": now_iso,
                "last_seen_at": now_iso,
                "removed": False,
            }
            entry = plugins.setdefault(pid, make_default_plugin_entry())
            runtime = entry.setdefault("runtime", make_default_runtime_entry())
            runtime["autostart_gate"] = "pending"
            reclaimed.append(rel_code_path)

        return tuple(reclaimed)

    try:
        return store.mutate(_apply_reclaim, skip_if_unchanged=True)
    except Exception as exc:
        if _is_write_fence_or_corrupt(exc, store):
            logger.warning(
                "gc: HostStateStore write blocked ({}); skipping untracked generation reclaim",
                type(exc).__name__,
            )
            return ()
        raise


def _drain_legacy_uninstall_backups(exec_root: Path) -> int:
    if is_symlink_or_reparse_point(exec_root):
        return 0
    backups_root = exec_root / ".uninstall-backups"
    if not os.path.isdir(to_long_path(backups_root)) or is_symlink_or_reparse_point(backups_root):
        return 0

    try:
        entries = sorted(os.scandir(to_long_path(backups_root)), key=lambda item: item.name)
    except OSError as exc:
        logger.warning("gc: failed to scan {}: {}", backups_root, exc)
        return 0

    exec_norm = os.path.normcase(os.path.normpath(str(exec_root)))
    drained = 0
    for entry in entries:
        tx_id = entry.name
        if _LEGACY_UNINSTALL_TX_ID_RE.fullmatch(tx_id) is None:
            continue
        child = backups_root / tx_id
        if is_symlink_or_reparse_point(child) or not os.path.isdir(to_long_path(child)):
            continue
        committed_file = child / "committed.json"
        if is_symlink_or_reparse_point(committed_file) or not os.path.isfile(
            to_long_path(committed_file)
        ):
            continue
        try:
            with open(to_long_path(committed_file), "rb") as handle:
                meta = json.load(handle)
        except (OSError, ValueError, UnicodeError):
            continue
        if not isinstance(meta, dict):
            continue
        schema_version = meta.get("schema_version")
        if isinstance(schema_version, bool) or schema_version != 1:
            continue
        if meta.get("transaction_id") != tx_id:
            continue
        original_dir = meta.get("original_dir")
        if not isinstance(original_dir, str) or not original_dir:
            continue
        orig_path = Path(original_dir)
        if not orig_path.is_absolute():
            continue
        if not orig_path.name or orig_path.name in {".", ".."}:
            continue
        orig_parent_norm = os.path.normcase(
            os.path.normpath(str(orig_path.parent.resolve(strict=False)))
        )
        if orig_parent_norm != exec_norm:
            continue
        staged_dir = meta.get("staged_dir")
        if not isinstance(staged_dir, str) or staged_dir != str(
            child / "payload" / orig_path.name
        ):
            continue
        try:
            rmtree_long(child)
            if not os.path.lexists(to_long_path(child)):
                drained += 1
        except (OSError, ValueError) as exc:
            logger.warning("gc: failed to drain legacy uninstall backup {}: {}", child, exc)

    with suppress(OSError):
        os.rmdir(to_long_path(backups_root))
    return drained


def _is_strictly_under_any_root(target: Path, allowed_roots: tuple[Path, ...]) -> bool:
    """Return True if resolved *target* is strictly beneath at least one root."""
    try:
        resolved_target = target.resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return False
    target_norm = Path(os.path.normcase(os.path.normpath(str(resolved_target))))
    for root in allowed_roots:
        try:
            resolved_root = root.resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            continue
        root_norm = Path(os.path.normcase(os.path.normpath(str(resolved_root))))
        if target_norm == root_norm:
            continue
        try:
            rel = target_norm.relative_to(root_norm)
        except ValueError:
            continue
        if rel.parts and not any(part in {".", ".."} for part in rel.parts):
            return True
    return False


def _drain_package_profile_cleanup_file(
    manifest: Path,
    *,
    allowed_roots: tuple[Path, ...] | None = None,
) -> int:
    from utils.file_utils import atomic_write_json

    if is_symlink_or_reparse_point(manifest.parent) or is_symlink_or_reparse_point(manifest):
        return 0
    if not os.path.isfile(to_long_path(manifest)):
        return 0
    try:
        with open(to_long_path(manifest), "rb") as handle:
            raw = json.load(handle)
    except (OSError, ValueError, UnicodeError):
        return 0

    is_dict_schema = isinstance(raw, dict)
    if is_dict_schema:
        schema_version = raw.get("schema_version")
        staged_paths = raw.get("staged_paths")
        if (
            isinstance(schema_version, bool)
            or schema_version != 1
            or not isinstance(staged_paths, list)
        ):
            return 0
        entries = staged_paths
    elif isinstance(raw, list):
        entries = raw
    else:
        return 0

    effective_roots = (
        allowed_roots
        if allowed_roots is not None
        else (manifest.parent.resolve(strict=False),)
    )
    remaining: list[Any] = []
    drained = 0
    for raw_entry in entries:
        if not isinstance(raw_entry, str) or not raw_entry or raw_entry.strip() != raw_entry:
            remaining.append(raw_entry)
            continue
        target = Path(raw_entry)
        if (
            not target.is_absolute()
            or _LEGACY_PROFILE_DELETING_RE.fullmatch(target.name) is None
            or not _is_strictly_under_any_root(target, effective_roots)
            or _has_symlink_or_junction_ancestor(target)
        ):
            if target.is_absolute() and not _is_strictly_under_any_root(target, effective_roots):
                logger.warning(
                    "gc: refusing out-of-root legacy profile staging path {!r}",
                    raw_entry,
                )
            remaining.append(raw_entry)
            continue
        long_target = to_long_path(target)
        existed = os.path.lexists(long_target)
        if existed:
            try:
                rmtree_long(target)
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as exc:
                logger.warning(
                    "gc: failed to drain legacy profile staging dir {!r}: {}",
                    raw_entry,
                    exc,
                )
                remaining.append(raw_entry)
                continue
        if os.path.lexists(long_target):
            remaining.append(raw_entry)
        elif existed:
            drained += 1

    if not remaining:
        with suppress(FileNotFoundError, OSError):
            os.unlink(to_long_path(manifest))
    elif remaining != entries:
        payload: Any = (
            {"schema_version": 1, "staged_paths": remaining}
            if is_dict_schema
            else remaining
        )
        with suppress(OSError):
            atomic_write_json(manifest, payload, ensure_ascii=False, indent=2)
    return drained


def drain_legacy_uninstall_artifacts_sync(
    *,
    user_exec_root: Path | None = None,
    state_root: Path | None = None,
    user_config_root: Path | None = None,
) -> int:
    """Drain legacy committed ``.uninstall-backups/`` and ``package_profile_cleanup.json``."""
    from plugin import settings

    exec_root = (
        Path(user_exec_root).expanduser().resolve(strict=False)
        if user_exec_root is not None
        else settings.get_user_plugin_exec_root().resolve(strict=False)
    )
    drained = _drain_legacy_uninstall_backups(exec_root)

    resolved_state_root = (
        Path(state_root).expanduser().resolve(strict=False)
        if state_root is not None
        else settings.get_plugin_state_root().resolve(strict=False)
    )
    resolved_user_config_root = (
        Path(user_config_root).expanduser().resolve(strict=False)
        if user_config_root is not None
        else settings.get_user_plugin_config_root().resolve(strict=False)
    )
    resolved_profiles_root = settings.get_user_package_profiles_root(
        state_root=resolved_state_root
    ).resolve(strict=False)
    candidate_parents: list[Path] = []
    for parent_dir in (resolved_state_root.parent, resolved_user_config_root.parent):
        if parent_dir not in candidate_parents:
            candidate_parents.append(parent_dir)

    allowed_roots = tuple(
        dict.fromkeys(
            (
                *candidate_parents,
                resolved_state_root,
                resolved_user_config_root,
                exec_root,
                resolved_profiles_root,
            )
        )
    )
    for parent_dir in candidate_parents:
        drained += _drain_package_profile_cleanup_file(
            parent_dir / "package_profile_cleanup.json",
            allowed_roots=allowed_roots,
        )
    return drained


class PluginGarbageCollector:
    """Garbage collector for ``pending_gc``, orphan ``.g/`` gens, and unreferenced ``.v/``."""

    def __init__(
        self,
        *,
        user_exec_root: Path | None = None,
        host_state_store: HostStateStore | None = None,
        catalog: PluginCodeCatalog | None = None,
    ) -> None:
        self._catalog = catalog
        self._user_exec_root_override = (
            Path(user_exec_root).expanduser().resolve(strict=False)
            if user_exec_root is not None
            else None
        )
        self._store_override = host_state_store

    @property
    def catalog(self) -> PluginCodeCatalog:
        if self._catalog is not None:
            return self._catalog
        return PluginCodeCatalog(
            user_exec_root=self._user_exec_root_override,
            host_state_store=self._store_override,
        )

    @property
    def user_exec_root(self) -> Path:
        if self._user_exec_root_override is not None:
            return self._user_exec_root_override
        return self.catalog.user_exec_root

    @property
    def host_state_store(self) -> HostStateStore:
        if self._store_override is not None:
            return self._store_override
        return self.catalog.host_state_store if self._catalog is not None else get_host_state_store()

    def _resolve_safe_gc_target(self, rel_path: str) -> Path:
        validated = validate_relative_path(rel_path, field_name="pending_gc.rel_path")
        segments = tuple(part for part in validated.replace("\\", "/").split("/") if part)
        exec_root = self.user_exec_root
        if is_symlink_or_reparse_point(exec_root):
            raise ValueError("User plugin execution root must not be a symlink")
        target = exec_root.joinpath(*segments)
        rel_parts = _relative_parts_strictly_under(target, exec_root)
        if rel_parts is None:
            raise ValueError(f"pending_gc path escapes exec root or traverses symlink: {rel_path!r}")
        return target.resolve(strict=False)

    def run(
        self,
        *,
        orphan_grace_seconds: float = 300.0,
        staging_grace_seconds: float = 3600.0,
        include_stale_staging: bool = False,
    ) -> GarbageCollectReport:
        """Run one synchronous GC pass.

        Safe to invoke at startup (before ``StartupReconciler``) or while
        holding ``plugin_operation_lock`` (see :meth:`collect_now`).
        Fail-closed when ``HostStateStore`` is ``corrupt_locked``.
        """
        store = self.host_state_store
        maintenance_errors = maintenance_mode_error_types() + (ServerDomainError,)
        try:
            store.refresh_if_changed()
        except Exception as exc:
            if (
                isinstance(exc, maintenance_errors)
                or getattr(exc, "code", None) == "CLOUDSAVE_WRITE_FENCE_ACTIVE"
                or store.corrupt_locked
            ):
                logger.warning(
                    "gc: HostStateStore unavailable ({}); skipping garbage collection",
                    type(exc).__name__,
                )
                return GarbageCollectReport(skipped_corrupt_state=True)
            raise
        if store.corrupt_locked:
            logger.warning("gc: HostStateStore is corrupt_locked; skipping garbage collection")
            return GarbageCollectReport(skipped_corrupt_state=True)

        try:
            store._assert_writable("gc")
        except Exception as exc:
            if (
                isinstance(exc, maintenance_errors)
                or getattr(exc, "code", None) == "CLOUDSAVE_WRITE_FENCE_ACTIVE"
                or store.corrupt_locked
            ):
                logger.warning(
                    "gc: HostStateStore write fence active ({}); skipping garbage collection",
                    type(exc).__name__,
                )
                return GarbageCollectReport(skipped_corrupt_state=True)
            raise

        exec_root = self.user_exec_root
        # Drain one-shot legacy uninstall artifacts even when plugin_host_state.json
        # does not exist yet (after corrupt_locked and write-fence checks).
        try:
            drain_legacy_uninstall_artifacts_sync(user_exec_root=exec_root)
        except Exception as exc:
            logger.warning("gc: failed to drain legacy uninstall artifacts: {}", exc)

        if not store.path.exists():
            logger.info(
                "gc: HostStateStore file {} does not exist on disk; skipping orphan sweep",
                store.path,
            )
            return GarbageCollectReport()

        snap = store.snapshot()
        active_rel_keys, active_gen_ids, active_vendor_keys = _collect_active_references(snap)

        pending_deleted: list[str] = []
        pending_failed: list[str] = []
        removable_pending_keys: set[tuple[str, str]] = set()

        # 1. Drain pending_gc entries
        for item in snap.get("pending_gc") or ():
            if not isinstance(item, Mapping):
                continue
            rel_path = item.get("rel_path")
            enqueued_at = str(item.get("enqueued_at") or "")
            if not isinstance(rel_path, str) or not rel_path:
                continue

            norm_key = _norm_rel_key(rel_path)
            if norm_key in active_rel_keys:
                logger.warning(
                    "gc: pending_gc entry {} is currently active in HostStateStore; "
                    "skipping deletion and pruning stale queue record",
                    rel_path,
                )
                removable_pending_keys.add((rel_path, enqueued_at))
                continue

            try:
                target = self._resolve_safe_gc_target(rel_path)
            except ValueError as exc:
                logger.error("gc: refusing unsafe pending_gc target {!r}: {}", rel_path, exc)
                pending_failed.append(rel_path)
                continue

            try:
                if (
                    norm_key.startswith(f"{VENDORS_DIR_NAME}/")
                    and os.path.isdir(to_long_path(target))
                ):
                    _unlink_vendor_lock_marker(target)
                gone = _delete_target_long(target)
            except (OSError, ValueError) as exc:
                logger.warning("gc: deferred cleanup still pending for {!r}: {}", rel_path, exc)
                pending_failed.append(rel_path)
                continue

            if gone:
                _prune_empty_generation_parent(target, exec_root=exec_root)
                pending_deleted.append(rel_path)
                removable_pending_keys.add((rel_path, enqueued_at))
            else:
                pending_failed.append(rel_path)

        if removable_pending_keys:
            def _prune_pending(draft: dict[str, Any]) -> None:
                draft["pending_gc"] = [
                    entry
                    for entry in draft.get("pending_gc") or []
                    if not (
                        isinstance(entry, Mapping)
                        and (str(entry.get("rel_path") or ""), str(entry.get("enqueued_at") or ""))
                        in removable_pending_keys
                    )
                ]

            store.mutate(_prune_pending, skip_if_unchanged=True)

        # 2 & 3. Sweep unreferenced orphan .g/<8hex> and .v/<vendor_key> directories.
        # Safety invariant: always protect recent orphans with orphan_grace_seconds
        # (default 300s), conservatively abort the sweep if inspecting/scanning .g/
        # raises OSError, and never mutate HostStateStore to re-register plugins
        # inside gc.run().
        now_ts = time.time()
        orphan_gens_deleted: list[str] = []
        orphan_gen_candidates: list[tuple[str, Path]] = []
        abort_orphan_sweep = False
        gen_root = exec_root / GENERATIONS_DIR_NAME
        try:
            gen_root_is_dir = _is_regular_dir(gen_root)
        except OSError as exc:
            logger.warning("gc: failed to inspect {}: {}", gen_root, exc)
            abort_orphan_sweep = True
            gen_root_is_dir = False

        if not abort_orphan_sweep and gen_root_is_dir:
            try:
                gen_entries = sorted(
                    os.scandir(to_long_path(gen_root)), key=lambda item: item.name
                )
            except OSError as exc:
                logger.warning("gc: failed to scan {}: {}", gen_root, exc)
                abort_orphan_sweep = True
            else:
                for entry in gen_entries:
                    gen_name = entry.name
                    if gen_name in active_gen_ids:
                        continue
                    gen_path = gen_root / gen_name
                    try:
                        gen_stat = os.lstat(to_long_path(gen_path))
                    except OSError as exc:
                        logger.warning("gc: failed to stat {}: {}", gen_path, exc)
                        abort_orphan_sweep = True
                        break
                    if is_symlink_or_reparse_point(gen_path):
                        logger.warning("gc: skipping symlink under .g/: {}", gen_name)
                        continue
                    if orphan_grace_seconds > 0:
                        age = now_ts - gen_stat.st_mtime
                        if age < orphan_grace_seconds:
                            continue
                    orphan_gen_candidates.append((gen_name, gen_path))

        if not abort_orphan_sweep:
            manifest_orphan_gens_deleted: list[str] = []
            for gen_name, gen_path in orphan_gen_candidates:
                has_manifest = False
                try:
                    for sub in os.scandir(to_long_path(gen_path)):
                        if sub.is_dir(follow_symlinks=False) and (Path(sub.path) / "plugin.toml").is_file():
                            has_manifest = True
                            break
                except OSError:
                    pass
                try:
                    if _delete_target_long(gen_path):
                        rel_gen = f"{GENERATIONS_DIR_NAME}/{gen_name}"
                        orphan_gens_deleted.append(rel_gen)
                        if has_manifest:
                            manifest_orphan_gens_deleted.append(rel_gen)
                except (OSError, ValueError) as exc:
                    logger.warning("gc: failed to sweep orphan generation {}: {}", gen_name, exc)
            if len(manifest_orphan_gens_deleted) > 1:
                logger.warning(
                    "gc: swept {} untracked manifest-bearing orphan generations: {}",
                    len(manifest_orphan_gens_deleted),
                    ", ".join(manifest_orphan_gens_deleted),
                )

        # 3. Sweep zero-referenced .v/<vendor_key> directories & orphan vendor_refs
        orphan_vendors_deleted: list[str] = []
        vendor_root = exec_root / VENDORS_DIR_NAME
        if (
            not abort_orphan_sweep
            and vendor_root.is_dir()
            and not is_symlink_or_reparse_point(vendor_root)
        ):
            try:
                vendor_entries = sorted(
                    os.scandir(to_long_path(vendor_root)), key=lambda item: item.name
                )
            except OSError as exc:
                logger.warning("gc: failed to scan {}: {}", vendor_root, exc)
                vendor_entries = []
            for entry in vendor_entries:
                v_name = entry.name
                v_path = vendor_root / v_name
                if is_symlink_or_reparse_point(v_path):
                    logger.warning("gc: skipping symlink under .v/: {}", v_name)
                    continue
                if v_name.startswith((".", "_")):
                    if not include_stale_staging and staging_grace_seconds > 0:
                        try:
                            age = now_ts - os.lstat(to_long_path(v_path)).st_mtime
                        except OSError:
                            continue
                        if age < staging_grace_seconds:
                            continue
                else:
                    if v_name in active_vendor_keys:
                        continue
                    if orphan_grace_seconds > 0:
                        try:
                            age = now_ts - os.lstat(to_long_path(v_path)).st_mtime
                        except OSError:
                            continue
                        if age < orphan_grace_seconds:
                            continue
                try:
                    _unlink_vendor_lock_marker(v_path)
                    if _delete_target_long(v_path):
                        orphan_vendors_deleted.append(f"{VENDORS_DIR_NAME}/{v_name}")
                except (OSError, ValueError) as exc:
                    logger.warning("gc: failed to sweep unreferenced vendor {}: {}", v_name, exc)

        orphan_vendor_refs_pruned: list[str] = []

        def _prune_vendor_refs(draft: dict[str, Any]) -> None:
            _rel, _gens, live_vendors = _collect_active_references(draft)
            refs = draft.get("vendor_refs")
            if not isinstance(refs, dict):
                return
            for v_key in list(refs.keys()):
                if v_key in live_vendors:
                    continue
                v_path = vendor_root / v_key
                if not os.path.lexists(to_long_path(v_path)):
                    del refs[v_key]
                    orphan_vendor_refs_pruned.append(v_key)

        store.mutate(_prune_vendor_refs, skip_if_unchanged=True)

        return GarbageCollectReport(
            pending_gc_deleted=tuple(pending_deleted),
            pending_gc_failed=tuple(pending_failed),
            orphan_generations_deleted=tuple(orphan_gens_deleted),
            orphan_vendors_deleted=tuple(orphan_vendors_deleted),
            orphan_vendor_refs_pruned=tuple(orphan_vendor_refs_pruned),
            skipped_corrupt_state=False,
        )

    async def collect_now(
        self,
        *,
        orphan_grace_seconds: float = 300.0,
        staging_grace_seconds: float = 3600.0,
        include_stale_staging: bool = False,
    ) -> GarbageCollectReport:
        """Run GC asynchronously under ``plugin_operation_lock``."""
        async with plugin_operation_lock.hold():
            gc_task = asyncio.ensure_future(
                asyncio.to_thread(
                    self.run,
                    orphan_grace_seconds=orphan_grace_seconds,
                    staging_grace_seconds=staging_grace_seconds,
                    include_stale_staging=include_stale_staging,
                )
            )
            return await await_cancellation_safe(gc_task)


__all__ = [
    "GarbageCollectReport",
    "PluginGarbageCollector",
    "drain_legacy_uninstall_artifacts_sync",
    "enqueue_pending_gc_in_draft",
    "purge_uninstalled_runtime_caches",
    "reclaim_untracked_generations_sync",
    "remove_pending_gc_in_draft",
]
