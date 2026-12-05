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
import os
import re
import stat
import time
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from plugin.logging_config import get_logger
from plugin.server.application.plugins.code_catalog import (
    GENERATIONS_DIR_NAME,
    VENDORS_DIR_NAME,
    PluginCodeCatalog,
    _relative_parts_strictly_under,
    is_symlink_or_reparse_point,
    normalize_rel_key,
)
from plugin.server.application.plugins.operation_lock import plugin_operation_lock
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    get_host_state_store,
    iter_installs_in_doc,
    maintenance_mode_error_types,
    validate_relative_path,
)
from plugin.utils.long_path import rmtree_long, to_long_path

logger = get_logger("server.application.plugins.gc")

_SAFE_CACHE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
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


def _delete_target_long(target: Path) -> bool:
    """Delete a directory or regular file via long-path helpers; return True if gone."""
    long_target = to_long_path(target)
    if not os.path.lexists(long_target):
        return True
    if is_symlink_or_reparse_point(target):
        raise ValueError(f"Refusing to delete symlink or reparse point: {target}")
    if os.path.isdir(long_target):
        rmtree_long(target)
    else:
        os.unlink(long_target)
    return not os.path.lexists(long_target)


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
        orphan_grace_seconds: float = 0.0,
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

        if not store.path.exists():
            logger.info(
                "gc: HostStateStore file {} does not exist on disk; skipping orphan sweep",
                store.path,
            )
            return GarbageCollectReport()

        snap = store.snapshot()
        exec_root = self.user_exec_root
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

        # 2. Sweep unreferenced orphan .g/<8hex> directories
        now_ts = time.time()
        orphan_gens_deleted: list[str] = []
        gen_root = exec_root / GENERATIONS_DIR_NAME
        if gen_root.is_dir() and not is_symlink_or_reparse_point(gen_root):
            try:
                gen_entries = sorted(os.scandir(to_long_path(gen_root)), key=lambda item: item.name)
            except OSError as exc:
                logger.warning("gc: failed to scan {}: {}", gen_root, exc)
                gen_entries = []
            for entry in gen_entries:
                gen_name = entry.name
                if gen_name in active_gen_ids:
                    continue
                gen_path = gen_root / gen_name
                if is_symlink_or_reparse_point(gen_path):
                    logger.warning("gc: skipping symlink under .g/: {}", gen_name)
                    continue
                if orphan_grace_seconds > 0:
                    try:
                        age = now_ts - os.lstat(to_long_path(gen_path)).st_mtime
                    except OSError:
                        continue
                    if age < orphan_grace_seconds:
                        continue
                try:
                    if _delete_target_long(gen_path):
                        orphan_gens_deleted.append(f"{GENERATIONS_DIR_NAME}/{gen_name}")
                except (OSError, ValueError) as exc:
                    logger.warning("gc: failed to sweep orphan generation {}: {}", gen_name, exc)

        # 3. Sweep zero-referenced .v/<vendor_key> directories & orphan vendor_refs
        orphan_vendors_deleted: list[str] = []
        vendor_root = exec_root / VENDORS_DIR_NAME
        if vendor_root.is_dir() and not is_symlink_or_reparse_point(vendor_root):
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
        orphan_grace_seconds: float = 0.0,
        staging_grace_seconds: float = 3600.0,
        include_stale_staging: bool = False,
    ) -> GarbageCollectReport:
        """Run GC asynchronously under ``plugin_operation_lock``."""
        async with plugin_operation_lock.hold():
            return await asyncio.to_thread(
                self.run,
                orphan_grace_seconds=orphan_grace_seconds,
                staging_grace_seconds=staging_grace_seconds,
                include_stale_staging=include_stale_staging,
            )


__all__ = [
    "GarbageCollectReport",
    "PluginGarbageCollector",
    "enqueue_pending_gc_in_draft",
    "purge_uninstalled_runtime_caches",
    "remove_pending_gc_in_draft",
]
