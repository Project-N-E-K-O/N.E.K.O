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

"""Stateless install-source facade backed by :class:`HostStateStore`.

Every read projects ``LockEntry`` / ``LockFile`` views directly from
``HostStateStore["installs"]`` (auto-refreshing via ``refresh_if_changed()``),
and every write mutates the target install key inside ``HostStateStore.mutate(...)``
preserving host-owned fields such as ``vendor_key``.

Legacy ``plugins.lock.json`` parsing lives exclusively in
:mod:`plugin.server.infrastructure._legacy_lock_parser`.
"""

from __future__ import annotations

import copy
import hashlib
import os
import threading
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from plugin.logging_config import get_logger
from plugin.server.application.install_source.models import (
    Channel,
    LockEntry,
    LockFile,
    Reason,
    RootId,
    SourceDetail,
    SourceDetailImported,
    SourceDetailMarket,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure._legacy_lock_parser import (
    _HEX_CHARS,
    _LEGAL_CHANNELS,
    _TS_FORMAT,
    coerce_non_empty_str,
    coerce_normalized_ts,
    coerce_optional_str,
    coerce_release_channel,
    coerce_sha256,
    normalize_ts as _normalize_ts,
    parse_source_detail_dict,
)
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    get_host_state_store,
    make_install_key,
    resolve_host_state_location,
)

if TYPE_CHECKING:
    from plugin.server.application.install_source.scanner import (
        DiscoveredPlugin,
        PluginDirectoryScanner,
    )

logger = get_logger("server.application.install_source.manager")

_DEFAULT_INSTALL_SOURCE: dict[str, Any] = {
    "source": "unknown",
    "reason": None,
    "installed_at": None,
    "source_detail": None,
}

# Sentinel for unset optional kwargs so callers can preserve existing values.
_UNSET: Any = object()


class InstallSourceError(Exception):
    """Structured error raised on install-source path, policy, or write failures."""

    def __init__(
        self,
        code: str,
        message: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        formatted = f"{code}: {message}" if message else code
        super().__init__(formatted)
        self.code = code
        self.message = message or code
        self.details: dict[str, Any] = dict(details) if details else {}


def _maintenance_mode_error_types() -> tuple[type[BaseException], ...]:
    """Return domain maintenance exception types without eager import cycles."""
    try:
        from plugin.core.plugin_storage_state import UserDataMaintenanceError
    except ImportError:
        return ()
    return (UserDataMaintenanceError,)


def _filesystem_is_case_insensitive(path_str: str) -> bool:
    """Return whether *path_str* sits on a case-insensitive filesystem."""
    if os.name == "nt":
        return True
    probe = Path(os.path.abspath(os.path.expanduser(path_str)))
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    while probe.parent != probe:
        name = probe.name
        for idx, ch in enumerate(name):
            swapped = ch.swapcase()
            if swapped == ch:
                continue
            alt = probe.with_name(f"{name[:idx]}{swapped}{name[idx + 1:]}")
            try:
                return os.path.samefile(probe, alt)
            except OSError:
                return False
        probe = probe.parent
    return False


def _execution_root_scope(config_root: str) -> str:
    """Return stable 16-hex scope hash matching ``compute_exec_root_scope``."""
    raw = os.path.abspath(os.path.expanduser(config_root))
    if _filesystem_is_case_insensitive(raw):
        comparable = os.path.normcase(raw)
        if comparable == raw:
            comparable = raw.casefold()
    else:
        comparable = os.path.normpath(raw)
    return hashlib.sha256(comparable.encode("utf-8")).hexdigest()[:16]


def _shared_state_lock_path(*, state_root: Path | None = None) -> Path:
    """Resolve the shared (unscoped) lock file path for operation locking."""
    override = os.environ.get("NEKO_PLUGIN_INSTALL_LOCK_PATH", "").strip()
    if override:
        return Path(override).expanduser().resolve(strict=False)

    import plugin.settings as settings

    if state_root is not None:
        base_dir = Path(state_root).expanduser().resolve(strict=False)
    else:
        resolved_state_root = settings.get_plugin_state_root()
        base_dir = resolved_state_root.parent
    return (base_dir / "plugins.lock.json").resolve(strict=False)


def resolve_lock_path(*, state_root: Path | None = None) -> Path:
    """Resolve the legacy lock file path (retained as logical identity key)."""
    override = os.environ.get("NEKO_PLUGIN_INSTALL_LOCK_PATH", "").strip()
    if override:
        return Path(override).expanduser().resolve(strict=False)

    base_lock = _shared_state_lock_path(state_root=state_root)
    execution_root = os.environ.get("PLUGIN_CONFIG_ROOT", "").strip()
    if execution_root:
        scope = _execution_root_scope(execution_root)
        return base_lock.with_name(f"plugins.{scope}.lock.json").resolve(strict=False)
    return base_lock


def _normalize_compare_path(path: Path, *, already_resolved: bool) -> Path:
    p = path.expanduser()
    if not already_resolved:
        p = p.resolve(strict=False)
    return Path(os.path.normcase(str(p)))


def classify_plugin_path(
    directory_path: Path,
    *,
    builtin_root: Path,
    user_root: Path,
    already_resolved: bool = False,
) -> tuple[RootId, str]:
    """Map *directory_path* to ``(root_id, directory_name)`` under either root."""
    target = _normalize_compare_path(directory_path, already_resolved=already_resolved)
    b_root = _normalize_compare_path(builtin_root, already_resolved=already_resolved)
    u_root = _normalize_compare_path(user_root, already_resolved=already_resolved)

    for root_id, root_path in (("builtin", b_root), ("user", u_root)):
        try:
            rel = target.relative_to(root_path)
        except ValueError:
            continue
        parts = rel.parts
        if len(parts) == 1 and parts[0] not in ("", ".", "..", ".g", ".v"):
            # Preserve original cased directory name from the unresolved leaf
            # when relative_to succeeded via normcase.
            original_resolved = (
                directory_path.expanduser()
                if already_resolved
                else directory_path.expanduser().resolve(strict=False)
            )
            return root_id, original_resolved.name
        if (
            root_id == "user"
            and len(parts) == 3
            and parts[0] == ".g"
            and len(parts[1]) == 8
            and all(ch in _HEX_CHARS for ch in parts[1].lower())
            and parts[2] not in ("", ".", "..")
        ):
            original_resolved = (
                directory_path.expanduser()
                if already_resolved
                else directory_path.expanduser().resolve(strict=False)
            )
            return "user", f".g/{original_resolved.parent.name}/{original_resolved.name}"

    raise InstallSourceError(
        "PATH_OUTSIDE_ROOTS",
        f"directory_path {directory_path!s} is not a direct child of builtin_root or user_root",
        details={
            "directory_path": str(directory_path),
            "builtin_root": str(builtin_root),
            "user_root": str(user_root),
        },
    )


def _serialize_source_detail_for_json(detail: SourceDetail) -> dict[str, Any] | None:
    """Convert a :class:`SourceDetail` dataclass into canonical JSON dict form."""
    if detail is None:
        return None
    if isinstance(detail, SourceDetailImported):
        return {
            "package_filename": detail.package_filename,
            "package_sha256": detail.package_sha256,
        }
    if isinstance(detail, SourceDetailMarket):
        return {
            "plugin_market_id": detail.plugin_market_id,
            "version": detail.version,
            "channel": detail.channel,
            "package_url": detail.package_url,
            "package_sha256": detail.package_sha256,
            "payload_hash": detail.payload_hash,
            "published_at": detail.published_at,
            "previous_version": detail.previous_version,
        }
    return None


def _parse_source_detail(
    channel: Channel,
    raw: Any,
    *,
    installed_at: str,
    now: str,
) -> tuple[SourceDetail, bool]:
    """Convert raw ``source_detail`` dict/value into dataclass + ``had_warnings``."""
    detail_dict, had_warnings = parse_source_detail_dict(
        channel,
        raw,
        installed_at=installed_at,
        now=now,
    )
    if detail_dict is None:
        return None, had_warnings
    if channel == "imported":
        return (
            SourceDetailImported(
                package_filename=detail_dict["package_filename"],
                package_sha256=detail_dict["package_sha256"],
            ),
            had_warnings,
        )
    if channel == "market":
        return (
            SourceDetailMarket(
                plugin_market_id=detail_dict["plugin_market_id"],
                version=detail_dict["version"],
                package_url=detail_dict["package_url"],
                package_sha256=detail_dict["package_sha256"],
                payload_hash=detail_dict["payload_hash"],
                channel=detail_dict["channel"],
                published_at=detail_dict["published_at"],
                previous_version=detail_dict["previous_version"],
            ),
            had_warnings,
        )
    return None, had_warnings


def _resolve_host_store_for_lock_path(lock_path: Path) -> HostStateStore:
    """Resolve the :class:`HostStateStore` matching *lock_path*."""
    resolved_lock = lock_path.expanduser().resolve(strict=False)
    try:
        canonical_lock = resolve_lock_path().expanduser().resolve(strict=False)
    except Exception:
        canonical_lock = None
    if canonical_lock is not None and resolved_lock == canonical_lock:
        return get_host_state_store()
    name = resolved_lock.name
    if name.startswith("plugins.") and name.endswith(".lock.json") and len(name) > len("plugins..lock.json"):
        scope = name[len("plugins."):-len(".lock.json")]
        state_name = f"plugin_host_state.{scope}.json"
    else:
        state_name = "plugin_host_state.json"
    return HostStateStore(path=resolved_lock.with_name(state_name))


def _read_installed_plugin_toml_id(directory_path: Path) -> str:
    """Best-effort read of ``[plugin].id`` from ``directory_path/plugin.toml``."""
    toml_path = directory_path / "plugin.toml"
    try:
        data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, tomllib.TOMLDecodeError):
        return ""
    plugin_tbl = data.get("plugin")
    if isinstance(plugin_tbl, dict):
        pid = plugin_tbl.get("id")
        if isinstance(pid, str) and pid.strip():
            return pid.strip()
    return ""


def _coerce_market_detail_dict(
    raw: dict[str, Any],
    *,
    installed_at: str,
    now: str,
    previous_version: str | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Coerce a Market ``market_detail`` dict (Req 2.2 / Req 4.6) into JSON shape."""
    if not isinstance(raw, dict):
        raise InstallSourceError(
            "INVALID_MARKET_DETAIL",
            "market_detail must be a dict",
        )
    warnings: list[str] = []
    raw_mid = raw.get("plugin_market_id")
    plugin_market_id = raw_mid if isinstance(raw_mid, str) else ""
    if not plugin_market_id.strip():
        warnings.append("missing market_detail.plugin_market_id")

    raw_ver = raw.get("version")
    version = raw_ver if isinstance(raw_ver, str) else ""
    if not version.strip():
        warnings.append("missing market_detail.version")

    raw_url = raw.get("package_url")
    package_url = raw_url if isinstance(raw_url, str) else ""
    if not package_url.strip():
        warnings.append("missing market_detail.package_url")

    package_sha256, ok_sha = coerce_sha256(raw.get("package_sha256"), allow_empty=False)
    if not ok_sha:
        warnings.append("invalid or missing market_detail.package_sha256")
    payload_hash, ok_ph = coerce_optional_str(raw.get("payload_hash"), default=None)
    if not ok_ph:
        warnings.append("invalid market_detail.payload_hash ignored")
    release_channel, ok_ch = coerce_release_channel(raw.get("channel"))
    if not ok_ch:
        warnings.append("invalid market_detail.channel normalized to 'stable'")
    published_at, ok_pub = coerce_normalized_ts(
        raw.get("published_at"),
        now=now,
        fallback=installed_at,
    )
    if not ok_pub:
        warnings.append("invalid market_detail.published_at normalized to installed_at")

    prev_ver = previous_version
    if prev_ver is None:
        prev_ver, _ = coerce_optional_str(raw.get("previous_version"), default=None)

    detail = SourceDetailMarket(
        plugin_market_id=plugin_market_id,
        version=version,
        package_url=package_url,
        package_sha256=package_sha256,
        payload_hash=payload_hash,
        channel=release_channel,
        published_at=published_at,
        previous_version=prev_ver,
    )
    serialized = _serialize_source_detail_for_json(detail)
    assert serialized is not None
    return serialized, warnings


def _install_record_to_entry(
    inst: dict[str, Any],
    *,
    now: str,
    profile_dirs: dict[tuple[str, str], str],
) -> LockEntry | None:
    root_id = str(inst.get("root_id") or "")
    rel_code_path = str(inst.get("rel_code_path") or "").strip()
    if root_id not in ("builtin", "user") or not rel_code_path:
        return None
    raw_channel = str(inst.get("channel") or ("builtin" if root_id == "builtin" else "manual"))
    channel: Channel = (
        raw_channel  # type: ignore[assignment]
        if raw_channel in _LEGAL_CHANNELS
        else ("builtin" if root_id == "builtin" else "manual")
    )
    if root_id == "builtin":
        channel = "builtin"
    raw_reason = str(inst.get("reason") or "user_requested")
    reason: Reason = (
        raw_reason  # type: ignore[assignment]
        if raw_reason in ("user_requested", "auto_dependency")
        else "user_requested"
    )
    installed_at = _normalize_ts(inst.get("installed_at"), now=now)
    updated_at = _normalize_ts(inst.get("updated_at") or installed_at, now=now)
    if updated_at < installed_at:
        updated_at = installed_at
    last_seen_at = _normalize_ts(inst.get("last_seen_at") or updated_at, now=now)
    if last_seen_at < updated_at:
        last_seen_at = updated_at
    removed = bool(inst.get("removed", False))
    removed_at = _normalize_ts(inst.get("removed_at"), now=updated_at) if removed else None
    source_detail, _ = _parse_source_detail(
        channel,
        inst.get("source_detail"),
        installed_at=installed_at,
        now=now,
    )
    raw_pi = inst.get("profile_installed")
    profile_installed = raw_pi if isinstance(raw_pi, bool) else None
    return LockEntry(
        root_id=root_id,  # type: ignore[arg-type]
        directory_name=rel_code_path,
        plugin_id=str(inst.get("plugin_id") or ""),
        channel=channel,
        reason=reason,
        installed_at=installed_at,
        updated_at=updated_at,
        last_seen_at=last_seen_at,
        removed=removed,
        removed_at=removed_at,
        source_detail=source_detail,
        package_id=str(inst.get("package_id") or ""),
        profile_dir=profile_dirs.get((root_id, rel_code_path), ""),
        profile_installed=profile_installed,
    )


def _entry_to_install_record(
    entry: LockEntry,
    *,
    existing_vendor_key: str | None = None,
    existing_bundle_ref: Any = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "plugin_id": entry.plugin_id or entry.directory_name,
        "root_id": entry.root_id,
        "rel_code_path": entry.directory_name,
        "channel": entry.channel,
        "reason": entry.reason,
        "source_detail": _serialize_source_detail_for_json(entry.source_detail),
        "vendor_key": existing_vendor_key,
        "installed_at": entry.installed_at,
        "updated_at": entry.updated_at,
        "last_seen_at": entry.last_seen_at,
        "removed": entry.removed,
    }
    if entry.removed and entry.removed_at is not None:
        record["removed_at"] = entry.removed_at
    if entry.package_id:
        record["package_id"] = entry.package_id
    if entry.profile_installed is not None:
        record["profile_installed"] = entry.profile_installed
    if existing_bundle_ref is not None:
        record["bundle_ref"] = copy.deepcopy(existing_bundle_ref)
    return record


@dataclass(frozen=True)
class _PreparedEntryUpdate:
    entry: LockEntry
    superseded_key: str | None = None


class InstallSourceManager:
    """Stateless install-source facade over :class:`HostStateStore`."""

    def __init__(
        self,
        *,
        lock_path: Path | None = None,
        builtin_root: Path,
        user_root: Path,
        scanner: PluginDirectoryScanner | None = None,
        clock: Callable[[], datetime] | None = None,
        host_state_store: HostStateStore | None = None,
    ) -> None:
        self.lock_path = (
            Path(lock_path).expanduser().resolve(strict=False)
            if lock_path is not None
            else resolve_lock_path()
        )
        self.builtin_root = Path(builtin_root).expanduser().resolve(strict=False)
        self.user_root = Path(user_root).expanduser().resolve(strict=False)
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._host_store: HostStateStore = (
            host_state_store
            if host_state_store is not None
            else _resolve_host_store_for_lock_path(self.lock_path)
        )
        if scanner is not None:
            self.scanner: PluginDirectoryScanner = scanner
        else:
            from plugin.server.application.install_source.scanner import (
                PluginDirectoryScanner,
            )

            self.scanner = PluginDirectoryScanner(
                self.builtin_root,
                self.user_root,
                host_state_store=self._host_store,
            )
        self._read_only: bool = False
        self._degrade_reason: str | None = None
        self._degraded_entries: tuple[LockEntry, ...] | None = None
        # Ephemeral per-process cache of install-time profile_dir (contains an
        # absolute path, so intentionally never written to plugin_host_state.json).
        self._profile_dirs: dict[tuple[str, str], str] = {}

    def _now_iso(self) -> str:
        ts = self._clock()
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        else:
            ts = ts.astimezone(timezone.utc)
        return ts.strftime(_TS_FORMAT)

    @property
    def host_state_store(self) -> HostStateStore:
        return self._host_store

    @property
    def state_rev(self) -> int:
        return self._host_store.state_rev

    @property
    def is_degraded(self) -> bool:
        return self._read_only or self._host_store.corrupt_locked

    @property
    def degrade_reason(self) -> str | None:
        if self._degrade_reason:
            return self._degrade_reason
        err = self._host_store.corrupt_error
        return str(err) if err is not None else None

    @property
    def current_updated_at(self) -> str:
        return self.snapshot().updated_at

    def list_legacy_layout_migrated_ids(self) -> list[str]:
        return self._host_store.list_legacy_layout_migrated_ids()

    def record_legacy_layout_migrated_id(self, plugin_id: str) -> None:
        cleaned = (plugin_id or "").strip()
        if not cleaned:
            return

        def _append(draft: dict[str, Any]) -> None:
            ids = draft.setdefault("legacy_layout_migrated_ids", [])
            if isinstance(ids, list) and cleaned not in ids:
                ids.append(cleaned)
                ids.sort()

        self._host_store.mutate(_append)

    def _enter_degraded_locked(self, reason: str) -> None:
        self._read_only = True
        self._degrade_reason = reason

    def _require_writable_locked(self, action: str) -> None:
        if self.is_degraded:
            raise InstallSourceError(
                "INSTALL_SOURCE_READ_ONLY",
                f"InstallSourceManager.{action}: store is in degraded read-only mode "
                f"({self.degrade_reason or 'unknown'})",
                details={"reason": self.degrade_reason},
            )

    def _project_doc_to_lock(self, doc: dict[str, Any], *, now: str) -> LockFile:
        raw_installs = doc.get("installs")
        entries: list[LockEntry] = []
        if isinstance(raw_installs, dict):
            for inst in raw_installs.values():
                if not isinstance(inst, dict):
                    continue
                entry = _install_record_to_entry(
                    inst, now=now, profile_dirs=self._profile_dirs
                )
                if entry is not None:
                    entries.append(entry)
        entries.sort(key=lambda item: (item.root_id, item.directory_name))
        meta = doc.get("install_source_meta")
        if isinstance(meta, dict):
            updated_at = (
                _normalize_ts(meta.get("updated_at"), now=now)
                if meta.get("updated_at") is not None
                else now
            )
            raw_created = meta.get("created_at")
            created_at = _normalize_ts(raw_created, now=now) if raw_created is not None else None
        else:
            updated_at = now
            created_at = None
        return LockFile(
            schema_version=2,
            entries=tuple(entries),
            updated_at=updated_at,
            created_at=created_at,
        )

    def _refresh_store_locked(self) -> dict[str, Any] | None:
        """Refresh ``_host_store`` if changed on disk; enter read-only on errors."""
        maint_errors = _maintenance_mode_error_types()
        try:
            changed = self._host_store.refresh_if_changed()
            if changed:
                self._read_only = False
                self._degrade_reason = None
                self._degraded_entries = None
            elif self._host_store.corrupt_locked:
                self._enter_degraded_locked(
                    str(self._host_store.corrupt_error or "host_state_corrupt_locked")
                )
                return None
            return self._host_store.snapshot()
        except (ServerDomainError, OSError, ValueError, RuntimeError, *maint_errors) as exc:
            self._enter_degraded_locked(str(exc))
            logger.warning("InstallSourceManager: host state refresh degraded: {}", exc)
            return None

    def load(self) -> LockFile:
        """Load or migrate host install state; degrade to read-only on corruption."""
        maint_errors = _maintenance_mode_error_types()
        with self._lock:
            now = self._now_iso()
            try:
                import_result = self._host_store.ensure_imported_or_load()
                if getattr(import_result, "status", None) == "corrupt_locked" or self._host_store.corrupt_locked:
                    err = getattr(import_result, "error", None) or self._host_store.corrupt_error
                    self._enter_degraded_locked(str(err or "host_state_corrupt_locked"))
                    return LockFile(schema_version=2, entries=(), updated_at=now, created_at=None)
                self._host_store.refresh_if_changed()
                if self._host_store.corrupt_locked:
                    self._enter_degraded_locked(
                        str(self._host_store.corrupt_error or "host_state_corrupt_locked")
                    )
                    return LockFile(schema_version=2, entries=(), updated_at=now, created_at=None)
                doc = self._host_store.snapshot()
            except (ServerDomainError, OSError, ValueError, RuntimeError, *maint_errors) as exc:
                self._enter_degraded_locked(str(exc))
                logger.warning("InstallSourceManager.load: degraded due to load error: {}", exc)
                return LockFile(schema_version=2, entries=(), updated_at=now, created_at=None)

            self._read_only = False
            self._degrade_reason = None
            self._degraded_entries = None
            return self._project_doc_to_lock(doc, now=now)

    def snapshot(self) -> LockFile:
        """Return a fresh frozen :class:`LockFile` view from ``HostStateStore``."""
        with self._lock:
            now = self._now_iso()
            if self.is_degraded:
                # Try one refresh in case an out-of-band healthy recovery replaced disk state.
                self._refresh_store_locked()
            if self.is_degraded:
                return LockFile(
                    schema_version=2,
                    entries=self._degraded_entries or (),
                    updated_at=now,
                    created_at=None,
                )
            doc = self._refresh_store_locked()
            if doc is None:
                return LockFile(
                    schema_version=2,
                    entries=self._degraded_entries or (),
                    updated_at=now,
                    created_at=None,
                )
            return self._project_doc_to_lock(doc, now=now)

    def reconcile(self) -> LockFile:
        """Reconcile scanned plugin directories against ``HostStateStore['installs']``."""
        with self._lock:
            now = self._now_iso()
            discovered = self.scanner.scan()
            if self.is_degraded:
                logger.warning(
                    "InstallSourceManager.reconcile: degraded mode, returning in-memory scan without disk write"
                )
                self._degraded_entries = self._build_degraded_scan_entries(discovered, now=now)
                return LockFile(
                    schema_version=2,
                    entries=self._degraded_entries,
                    updated_at=now,
                    created_at=None,
                )

            def _apply(draft: dict[str, Any]) -> None:
                self._reconcile_draft_installs(draft, discovered=discovered, now=now)

            try:
                self._host_store.mutate(_apply)
                updated_doc = self._host_store.snapshot()
            except (ServerDomainError, OSError, ValueError, RuntimeError) as exc:
                self._enter_degraded_locked(str(exc))
                self._degraded_entries = self._build_degraded_scan_entries(discovered, now=now)
                logger.warning("InstallSourceManager.reconcile: mutate failed, degraded: {}", exc)
                return LockFile(
                    schema_version=2,
                    entries=self._degraded_entries,
                    updated_at=now,
                    created_at=None,
                )
            return self._project_doc_to_lock(updated_doc, now=now)

    def _build_degraded_scan_entries(
        self,
        discovered: list[DiscoveredPlugin],
        *,
        now: str,
    ) -> tuple[LockEntry, ...]:
        existing_by_key = {
            e.primary_key: e for e in (self._degraded_entries or ())
        }
        out: list[LockEntry] = []
        seen: set[tuple[str, str]] = set()
        for disc in discovered:
            pk = (disc.root_id, disc.directory_name)
            seen.add(pk)
            prev = existing_by_key.get(pk)
            channel: Channel = (
                "builtin"
                if disc.root_id == "builtin"
                else (prev.channel if prev is not None else "manual")
            )
            out.append(
                LockEntry(
                    root_id=disc.root_id,
                    directory_name=disc.directory_name,
                    plugin_id=disc.plugin_id or disc.directory_name,
                    channel=channel,
                    reason=prev.reason if prev is not None else "user_requested",
                    installed_at=prev.installed_at if prev is not None else now,
                    updated_at=prev.updated_at if prev is not None else now,
                    last_seen_at=now,
                    removed=False,
                    removed_at=None,
                    source_detail=prev.source_detail if prev is not None else None,
                    package_id=prev.package_id if prev is not None else "",
                    profile_dir=prev.profile_dir if prev is not None else "",
                    profile_installed=prev.profile_installed if prev is not None else None,
                )
            )
        for pk, prev in existing_by_key.items():
            if pk not in seen:
                out.append(prev)
        out.sort(key=lambda item: (item.root_id, item.directory_name))
        return tuple(out)

    def _reconcile_draft_installs(
        self,
        draft: dict[str, Any],
        *,
        discovered: list[DiscoveredPlugin],
        now: str,
    ) -> None:
        installs = draft.setdefault("installs", {})
        if not isinstance(installs, dict):
            installs = {}
            draft["installs"] = installs

        disc_by_key: dict[str, DiscoveredPlugin] = {
            make_install_key(d.root_id, d.directory_name): d for d in discovered
        }

        changed = False
        # 1. Inspect existing rows for resurrection, active refresh, or soft-delete.
        for key, raw_inst in list(installs.items()):
            if not isinstance(raw_inst, dict):
                continue
            disc = disc_by_key.pop(key, None)
            root_id = str(raw_inst.get("root_id") or "")
            if disc is not None:
                new_pid = disc.plugin_id or str(raw_inst.get("plugin_id") or disc.directory_name)
                if bool(raw_inst.get("removed", False)):
                    raw_inst["removed"] = False
                    raw_inst.pop("removed_at", None)
                    raw_inst["updated_at"] = now
                    changed = True
                if new_pid != raw_inst.get("plugin_id"):
                    raw_inst["plugin_id"] = new_pid
                    raw_inst["updated_at"] = now
                    changed = True
                if raw_inst.get("last_seen_at") != now:
                    raw_inst["last_seen_at"] = now
                if root_id == "builtin" and raw_inst.get("channel") != "builtin":
                    raw_inst["channel"] = "builtin"
                    raw_inst["source_detail"] = None
                    changed = True
            else:
                if not bool(raw_inst.get("removed", False)):
                    raw_inst["removed"] = True
                    raw_inst["removed_at"] = now
                    raw_inst["updated_at"] = now
                    changed = True
                    self._profile_dirs.pop((root_id, str(raw_inst.get("rel_code_path") or "")), None)

        # 2. Seed newly discovered directories not yet tracked in installs.
        for key, disc in disc_by_key.items():
            channel: Channel = "builtin" if disc.root_id == "builtin" else "manual"
            installs[key] = {
                "plugin_id": disc.plugin_id or disc.directory_name,
                "root_id": disc.root_id,
                "rel_code_path": disc.directory_name,
                "channel": channel,
                "reason": "user_requested",
                "source_detail": None,
                "vendor_key": None,
                "installed_at": now,
                "updated_at": now,
                "last_seen_at": now,
                "removed": False,
            }
            changed = True

        meta = draft.get("install_source_meta")
        if not isinstance(meta, dict):
            meta = {}
            draft["install_source_meta"] = meta
        if meta.get("created_at") is None:
            meta["created_at"] = now
            changed = True
        if changed or meta.get("updated_at") is None:
            meta["updated_at"] = now

    def _mutate_single_entry(
        self,
        *,
        action: str,
        root_id: RootId,
        directory_name: str,
        builder: Callable[[LockEntry | None, str], _PreparedEntryUpdate],
        prior_lookup_plugin_id: str | None = None,
    ) -> LockEntry:
        """Execute a single-entry read-modify-write inside ``HostStateStore.mutate``."""
        with self._lock:
            self._require_writable_locked(action)
            self._refresh_store_locked()
            self._require_writable_locked(action)

            install_key = make_install_key(root_id, directory_name)
            now = self._now_iso()
            result_box: list[LockEntry] = []

            def _apply(draft: dict[str, Any]) -> None:
                installs = draft.setdefault("installs", {})
                if not isinstance(installs, dict):
                    installs = {}
                    draft["installs"] = installs
                existing_raw = installs.get(install_key)
                superseded_prior_key: str | None = None
                if existing_raw is None and prior_lookup_plugin_id and root_id == "user":
                    for candidate_key, candidate_raw in installs.items():
                        if (
                            candidate_key != install_key
                            and isinstance(candidate_raw, dict)
                            and candidate_raw.get("root_id") == "user"
                            and not bool(candidate_raw.get("removed", False))
                            and candidate_raw.get("plugin_id") == prior_lookup_plugin_id
                        ):
                            existing_raw = candidate_raw
                            superseded_prior_key = candidate_key
                            break
                existing_entry = (
                    _install_record_to_entry(
                        existing_raw, now=now, profile_dirs=self._profile_dirs
                    )
                    if isinstance(existing_raw, dict)
                    else None
                )
                prepared = builder(existing_entry, now)
                new_entry = prepared.entry

                vendor_key = (
                    existing_raw.get("vendor_key")
                    if isinstance(existing_raw, dict)
                    else None
                )
                bundle_ref = (
                    existing_raw.get("bundle_ref")
                    if isinstance(existing_raw, dict)
                    else None
                )
                effective_superseded = prepared.superseded_key or superseded_prior_key
                if (
                    effective_superseded
                    and effective_superseded != install_key
                    and isinstance(installs.get(effective_superseded), dict)
                ):
                    sup_raw = installs.pop(effective_superseded)
                    if vendor_key is None:
                        vendor_key = sup_raw.get("vendor_key")
                    if bundle_ref is None:
                        bundle_ref = sup_raw.get("bundle_ref")

                installs[install_key] = _entry_to_install_record(
                    new_entry,
                    existing_vendor_key=vendor_key,
                    existing_bundle_ref=bundle_ref,
                )
                meta = draft.get("install_source_meta")
                if not isinstance(meta, dict):
                    meta = {}
                    draft["install_source_meta"] = meta
                meta["updated_at"] = now
                if meta.get("created_at") is None:
                    meta["created_at"] = now
                result_box.append(new_entry)

            self._host_store.mutate(_apply)
            written = result_box[0]
            if written.removed:
                self._profile_dirs.pop((root_id, directory_name), None)
            elif written.profile_dir:
                self._profile_dirs[(root_id, directory_name)] = written.profile_dir
            else:
                self._profile_dirs.pop((root_id, directory_name), None)
            return written

    def _classify_writable_user_dir(
        self,
        directory_path: Path,
        *,
        action: str,
    ) -> tuple[RootId, str]:
        root_id, directory_name = classify_plugin_path(
            directory_path,
            builtin_root=self.builtin_root,
            user_root=self.user_root,
        )
        if root_id == "builtin":
            raise InstallSourceError(
                "BUILTIN_CHANNEL_LOCKED",
                f"InstallSourceManager.{action}: builtin channel is locked ({directory_name})",
                details={"directory_name": directory_name},
            )
        return root_id, directory_name

    def record_import(
        self,
        *,
        directory_path: Path,
        package_filename: str,
        package_sha256: str,
        reason: Reason = "user_requested",
        plugin_id: str | None = None,
        package_id: str = "",
        profile_dir: str = "",
        profile_installed: bool | None = None,
    ) -> LockEntry:
        """Record an offline package import under ``user_root``."""
        root_id, directory_name = self._classify_writable_user_dir(
            directory_path, action="record_import"
        )
        pkg_id_clean = package_id.strip() if isinstance(package_id, str) else ""
        prof_dir_clean = profile_dir.strip() if isinstance(profile_dir, str) else ""
        resolved_plugin_id = (
            plugin_id.strip()
            if isinstance(plugin_id, str) and plugin_id.strip()
            else (_read_installed_plugin_toml_id(directory_path) or Path(directory_name).name)
        )
        detail = SourceDetailImported(
            package_filename=package_filename,
            package_sha256=package_sha256.strip().lower(),
        )

        def _build(existing: LockEntry | None, now: str) -> _PreparedEntryUpdate:
            if (
                existing is not None
                and not existing.removed
                and existing.channel in ("imported", "market")
            ):
                installed_at = existing.installed_at
                eff_profile_dir = prof_dir_clean or existing.profile_dir
                eff_profile_installed = (
                    profile_installed
                    if profile_installed is not None
                    else (
                        True
                        if prof_dir_clean
                        else existing.profile_installed
                    )
                )
            else:
                installed_at = existing.installed_at if (existing is not None and not existing.removed) else now
                eff_profile_dir = prof_dir_clean
                eff_profile_installed = (
                    profile_installed if profile_installed is not None else bool(prof_dir_clean)
                )
            return _PreparedEntryUpdate(
                entry=LockEntry(
                    root_id=root_id,
                    directory_name=directory_name,
                    plugin_id=resolved_plugin_id,
                    channel="imported",
                    reason=reason,
                    installed_at=installed_at,
                    updated_at=now,
                    last_seen_at=now,
                    removed=False,
                    removed_at=None,
                    source_detail=detail,
                    package_id=pkg_id_clean,
                    profile_dir=eff_profile_dir,
                    profile_installed=eff_profile_installed,
                )
            )

        return self._mutate_single_entry(
            action="record_import",
            root_id=root_id,
            directory_name=directory_name,
            builder=_build,
        )

    def record_market(
        self,
        *,
        directory_path: Path,
        plugin_market_id: str,
        version: str,
        package_url: str,
        reason: Reason = "user_requested",
        plugin_id: str | None = None,
        package_id: str = "",
        profile_dir: str = "",
        profile_installed: bool | None = None,
        package_sha256: str = "",
        payload_hash: str | None = None,
        release_channel: str = "stable",
        published_at: str | None = None,
    ) -> LockEntry:
        """Record or update a Market install entry by directory path."""
        root_id, directory_name = self._classify_writable_user_dir(
            directory_path, action="record_market"
        )
        resolved_plugin_id = (
            plugin_id.strip()
            if isinstance(plugin_id, str) and plugin_id.strip()
            else (_read_installed_plugin_toml_id(directory_path) or Path(directory_name).name)
        )
        detail: dict[str, Any] = {
            "plugin_market_id": plugin_market_id,
            "version": version,
            "package_url": package_url,
            "package_sha256": package_sha256,
            "payload_hash": payload_hash,
            "channel": release_channel,
        }
        if published_at is not None:
            detail["published_at"] = published_at
        entry, _warnings = self._record_market_common(
            mode="install",
            root_id=root_id,
            directory_name=directory_name,
            plugin_id=resolved_plugin_id,
            market_detail=detail,
            reason=reason,
            package_id=package_id,
            profile_dir=profile_dir,
            profile_installed=profile_installed,
            track_previous_version_without_mode=True,
        )
        return entry

    def record_market_install(
        self,
        *,
        root_id: RootId,
        directory_name: str,
        plugin_id: str,
        market_detail: dict[str, Any],
        reason: Reason = "user_requested",
        package_id: str = "",
        profile_dir: str = "",
        profile_installed: bool | None = None,
        superseded_rel_code_path: str | None = None,
    ) -> tuple[LockEntry, list[str]]:
        """Record a fresh Market install and return ``(entry, warnings)``."""
        return self._record_market_common(
            mode="install",
            root_id=root_id,
            directory_name=directory_name,
            plugin_id=plugin_id,
            market_detail=market_detail,
            reason=reason,
            package_id=package_id,
            profile_dir=profile_dir,
            profile_installed=profile_installed,
            superseded_rel_code_path=superseded_rel_code_path,
        )

    def record_market_upgrade(
        self,
        *,
        root_id: RootId,
        directory_name: str,
        plugin_id: str,
        market_detail: dict[str, Any],
        reason: Reason = "user_requested",
        package_id: str = "",
        profile_dir: str = "",
        profile_installed: bool | None = None,
        superseded_rel_code_path: str | None = None,
    ) -> tuple[LockEntry, list[str]]:
        """Record a Market upgrade/reinstall capturing ``previous_version``."""
        return self._record_market_common(
            mode="upgrade",
            root_id=root_id,
            directory_name=directory_name,
            plugin_id=plugin_id,
            market_detail=market_detail,
            reason=reason,
            package_id=package_id,
            profile_dir=profile_dir,
            profile_installed=profile_installed,
            superseded_rel_code_path=superseded_rel_code_path,
        )

    def _record_market_common(
        self,
        *,
        mode: str,
        root_id: RootId,
        directory_name: str,
        plugin_id: str,
        market_detail: dict[str, Any],
        reason: Reason = "user_requested",
        package_id: str = "",
        profile_dir: str = "",
        profile_installed: bool | None = None,
        superseded_rel_code_path: str | None = None,
        track_previous_version_without_mode: bool = False,
    ) -> tuple[LockEntry, list[str]]:
        if root_id == "builtin":
            raise InstallSourceError(
                "BUILTIN_CHANNEL_LOCKED",
                f"InstallSourceManager.record_market_{mode}: builtin channel is locked",
                details={"directory_name": directory_name},
            )
        pkg_id_clean = package_id.strip() if isinstance(package_id, str) else ""
        prof_dir_clean = profile_dir.strip() if isinstance(profile_dir, str) else ""
        resolved_plugin_id = (
            plugin_id.strip()
            if isinstance(plugin_id, str) and plugin_id.strip()
            else Path(directory_name).name
        )
        superseded_key = (
            make_install_key("user", superseded_rel_code_path)
            if superseded_rel_code_path and superseded_rel_code_path != directory_name
            else None
        )
        warnings_box: list[str] = []

        def _build(existing: LockEntry | None, now: str) -> _PreparedEntryUpdate:
            warnings_box.clear()
            active_existing = existing if (existing is not None and not existing.removed) else None
            installed_at = active_existing.installed_at if active_existing is not None else now
            prev_ver: str | None = None
            if (
                active_existing is not None
                and active_existing.channel == "market"
                and isinstance(active_existing.source_detail, SourceDetailMarket)
            ):
                old_ver = active_existing.source_detail.version
                raw_incoming = market_detail.get("version")
                incoming_ver = raw_incoming if isinstance(raw_incoming, str) else ""
                if (mode == "upgrade" or track_previous_version_without_mode) and old_ver and incoming_ver and old_ver != incoming_ver:
                    prev_ver = old_ver
                elif mode == "upgrade":
                    prev_ver = active_existing.source_detail.previous_version

            detail_dict, coerce_warnings = _coerce_market_detail_dict(
                market_detail,
                installed_at=installed_at,
                now=now,
                previous_version=prev_ver,
            )
            warnings_box.extend(coerce_warnings)
            detail_dc, _ = _parse_source_detail(
                "market", detail_dict, installed_at=installed_at, now=now
            )
            if (
                active_existing is not None
                and active_existing.channel in ("imported", "market")
            ):
                eff_profile_dir = prof_dir_clean or active_existing.profile_dir
                eff_profile_installed = (
                    profile_installed
                    if profile_installed is not None
                    else (
                        True
                        if prof_dir_clean
                        else active_existing.profile_installed
                    )
                )
            else:
                eff_profile_dir = prof_dir_clean
                eff_profile_installed = (
                    profile_installed if profile_installed is not None else bool(prof_dir_clean)
                )
            return _PreparedEntryUpdate(
                entry=LockEntry(
                    root_id=root_id,
                    directory_name=directory_name,
                    plugin_id=resolved_plugin_id,
                    channel="market",
                    reason=reason,
                    installed_at=installed_at,
                    updated_at=now,
                    last_seen_at=now,
                    removed=False,
                    removed_at=None,
                    source_detail=detail_dc,
                    package_id=pkg_id_clean,
                    profile_dir=eff_profile_dir,
                    profile_installed=eff_profile_installed,
                ),
                superseded_key=superseded_key,
            )

        entry = self._mutate_single_entry(
            action=f"record_market_{mode}",
            root_id=root_id,
            directory_name=directory_name,
            builder=_build,
            prior_lookup_plugin_id=resolved_plugin_id if mode == "upgrade" else None,
        )
        return entry, list(warnings_box)

    def mark_removed(
        self,
        *,
        directory_path: Path,
        reason: str | None = None,
    ) -> LockEntry | None:
        """Soft-delete the user entry at *directory_path*."""
        _ = reason
        root_id, directory_name = self._classify_writable_user_dir(
            directory_path, action="mark_removed"
        )
        with self._lock:
            self._require_writable_locked("mark_removed")
            self._refresh_store_locked()
            self._require_writable_locked("mark_removed")

            install_key = make_install_key(root_id, directory_name)
            now = self._now_iso()
            doc = self._host_store.snapshot()
            existing_raw = (doc.get("installs") or {}).get(install_key)
            if not isinstance(existing_raw, dict):
                self._profile_dirs.pop((root_id, directory_name), None)
                return None

            existing_entry = _install_record_to_entry(
                existing_raw, now=now, profile_dirs=self._profile_dirs
            )
            if existing_entry is None:
                return None
            if existing_entry.removed:
                return existing_entry

            def _apply(draft: dict[str, Any]) -> None:
                installs = draft.get("installs") or {}
                target = installs.get(install_key)
                if not isinstance(target, dict) or bool(target.get("removed", False)):
                    return
                target["removed"] = True
                target["removed_at"] = now
                target["updated_at"] = now
                meta = draft.setdefault("install_source_meta", {})
                if isinstance(meta, dict):
                    meta["updated_at"] = now

            self._host_store.mutate(_apply)
            self._profile_dirs.pop((root_id, directory_name), None)
            updated_doc = self._host_store.snapshot()
            updated_raw = (updated_doc.get("installs") or {}).get(install_key)
            if isinstance(updated_raw, dict):
                return _install_record_to_entry(
                    updated_raw, now=now, profile_dirs=self._profile_dirs
                )
            return None

    def restore_entry_for_rollback(self, entry: LockEntry) -> None:
        """Restore a pre-upgrade :class:`LockEntry` after a failed upgrade."""
        if entry.root_id == "builtin":
            raise InstallSourceError(
                "BUILTIN_CHANNEL_LOCKED",
                "InstallSourceManager.restore_entry_for_rollback: builtin channel is locked",
            )

        def _build(_existing: LockEntry | None, _now: str) -> _PreparedEntryUpdate:
            return _PreparedEntryUpdate(entry=entry)

        self._mutate_single_entry(
            action="restore_entry_for_rollback",
            root_id=entry.root_id,
            directory_name=entry.directory_name,
            builder=_build,
        )

    def entry_for_directory(
        self,
        directory_path: Path,
        *,
        include_removed: bool = False,
        snapshot: LockFile | None = None,
        path_resolved: bool = False,
    ) -> LockEntry | None:
        """Look up entry by plugin directory path."""
        try:
            root_id, directory_name = classify_plugin_path(
                directory_path,
                builtin_root=self.builtin_root,
                user_root=self.user_root,
                already_resolved=path_resolved,
            )
        except InstallSourceError:
            return None
        snap = snapshot if snapshot is not None else self.snapshot()
        for entry in snap.entries:
            if entry.root_id == root_id and entry.directory_name == directory_name:
                if include_removed or not entry.removed:
                    return entry
                return None
        return None

    def package_id_for_directory(
        self,
        directory_path: Path,
        *,
        include_removed: bool = False,
    ) -> str:
        entry = self.entry_for_directory(directory_path, include_removed=include_removed)
        return entry.package_id if entry is not None else ""

    def profile_dir_for_directory(
        self,
        directory_path: Path,
        *,
        include_removed: bool = False,
    ) -> str:
        entry = self.entry_for_directory(directory_path, include_removed=include_removed)
        return entry.profile_dir if entry is not None else ""

    def find_active_market_entry(self, plugin_ref: str) -> LockEntry | None:
        """Find the active user ``channel='market'`` entry for *plugin_ref*."""
        ref = (plugin_ref or "").strip()
        if not ref:
            return None
        for entry in self.snapshot().entries:
            if entry.removed or entry.root_id != "user" or entry.channel != "market":
                continue
            detail = entry.source_detail
            market_id = detail.plugin_market_id if isinstance(detail, SourceDetailMarket) else ""
            if ref in (entry.plugin_id, entry.directory_name, market_id):
                return entry
        return None

    def find_active_user_entry(self, plugin_ref: str) -> LockEntry | None:
        """Find the active ``root_id='user'`` entry across any channel."""
        ref = (plugin_ref or "").strip()
        if not ref:
            return None
        for entry in self.snapshot().entries:
            if entry.removed or entry.root_id != "user":
                continue
            detail = entry.source_detail
            market_id = detail.plugin_market_id if isinstance(detail, SourceDetailMarket) else ""
            if ref in (entry.plugin_id, entry.directory_name, market_id):
                return entry
        return None

    def list_entries(
        self,
        *,
        include_removed: bool = False,
        snapshot: LockFile | None = None,
    ) -> list[LockEntry]:
        """Return lock entries projected from ``HostStateStore``."""
        snap = snapshot if snapshot is not None else self.snapshot()
        if include_removed:
            return list(snap.entries)
        return [entry for entry in snap.entries if not entry.removed]

    def to_api_view(
        self,
        plugin_id: str,
        *,
        directory_path: Path | None = None,
    ) -> dict[str, Any]:
        """Return the ``install_source`` API sub-object for a plugin."""
        entries = self.snapshot().entries
        matched: LockEntry | None = None

        if directory_path is not None:
            try:
                root_id, directory_name = classify_plugin_path(
                    directory_path,
                    builtin_root=self.builtin_root,
                    user_root=self.user_root,
                )
            except InstallSourceError:
                root_id, directory_name = None, None  # type: ignore[assignment]
            if root_id is not None:
                for entry in entries:
                    if not entry.removed and entry.root_id == root_id and entry.directory_name == directory_name:
                        matched = entry
                        break

        if matched is None and plugin_id:
            for root_priority in ("builtin", "user"):
                for entry in entries:
                    if not entry.removed and entry.root_id == root_priority and entry.plugin_id == plugin_id:
                        matched = entry
                        break
                if matched is not None:
                    break

        if matched is None:
            return dict(_DEFAULT_INSTALL_SOURCE)

        return {
            "channel": matched.channel,
            "source": matched.channel,
            "reason": matched.reason,
            "installed_at": matched.installed_at,
            "updated_at": matched.updated_at,
            "source_detail": _serialize_source_detail_for_json(matched.source_detail),
        }


__all__ = [
    "_DEFAULT_INSTALL_SOURCE",
    "_HEX_CHARS",
    "_LEGAL_CHANNELS",
    "_TS_FORMAT",
    "_UNSET",
    "_coerce_market_detail_dict",
    "_execution_root_scope",
    "_filesystem_is_case_insensitive",
    "_maintenance_mode_error_types",
    "_normalize_ts",
    "_parse_source_detail",
    "_read_installed_plugin_toml_id",
    "_resolve_host_store_for_lock_path",
    "_serialize_source_detail_for_json",
    "InstallSourceError",
    "InstallSourceManager",
    "classify_plugin_path",
    "resolve_lock_path",
]
