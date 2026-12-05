"""File-ownership policy for destructive plugin installation operations."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol

from plugin.server.application.install_source.manager import InstallSourceError
from plugin.server.application.install_source.models import LockEntry
from plugin.server.application.install_source.scanner import PluginDirectoryScanner
from plugin.server.application.plugins.code_catalog import (
    PluginCodeCatalog,
    normalize_rel_key,
)
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    get_host_state_store,
)


class InstallSourceOwnershipReader(Protocol):
    """Read-only install-source surface needed by the ownership gate."""

    @property
    def is_degraded(self) -> bool: ...

    def entry_for_directory(
        self,
        directory_path: Path,
        *,
        include_removed: bool = False,
    ) -> LockEntry | None: ...


class UninstallOwnershipError(RuntimeError):
    """A stable, user-explainable refusal from the uninstall ownership gate."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        status_code: int,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = dict(details or {})


def can_neko_uninstall(entry: LockEntry | Mapping[str, Any] | None) -> bool:
    """Return whether an active source entry or HostStateStore install record proves N.E.K.O owns its files."""
    if entry is None:
        return False
    if isinstance(entry, Mapping):
        return (
            not bool(entry.get("removed", False))
            and entry.get("root_id") == "user"
            and entry.get("channel") in {"imported", "market"}
        )
    return (
        not entry.removed
        and entry.root_id == "user"
        and entry.channel in {"imported", "market"}
    )


def require_uninstall_ownership_for_host_state(
    *,
    runtime_plugin_id: str,
    config_path: Path,
    store: HostStateStore | None = None,
    catalog: PluginCodeCatalog | None = None,
) -> dict[str, Any]:
    """Verify uninstall ownership directly against :class:`HostStateStore` and :class:`PluginCodeCatalog`.

    Supports both compact ``.g/<8hex>/<plugin_id>`` generations and legacy flat
    ``<plugin_id>`` user installations while failing closed on ``corrupt_locked``
    host state, built-in paths, manual drop-ins, or mismatched identities.
    """
    resolved_store = store if store is not None else get_host_state_store()
    resolved_catalog = (
        catalog if catalog is not None else PluginCodeCatalog(host_state_store=resolved_store)
    )
    plugin_dir = config_path.parent

    resolved_store.refresh_if_changed()
    if resolved_store.corrupt_locked:
        raise UninstallOwnershipError(
            code="INSTALL_SOURCE_READ_ONLY",
            message="Plugin ownership cannot be verified while install-source data is read-only",
            status_code=503,
            details={
                "plugin_id": runtime_plugin_id,
                "reason": "host_state_corrupt_locked",
            },
        )

    path_kind = resolved_catalog.classify_path(plugin_dir)
    if path_kind == "builtin":
        raise UninstallOwnershipError(
            code="PLUGIN_UNINSTALL_BUILTIN_FORBIDDEN",
            message=f"Builtin plugin '{runtime_plugin_id}' cannot be uninstalled",
            status_code=403,
            details={
                "plugin_id": runtime_plugin_id,
                "root_id": "builtin",
                "channel": "builtin",
            },
        )
    if path_kind not in {"user_gen", "user_legacy_flat"}:
        raise _ownership_unknown(
            runtime_plugin_id=runtime_plugin_id,
            reason="path_outside_managed_roots",
        )

    declared_plugin_id = _read_declared_plugin_id(
        config_path,
        runtime_plugin_id=runtime_plugin_id,
    )

    install = _find_matching_host_install_record(
        store=resolved_store,
        catalog=resolved_catalog,
        plugin_dir=plugin_dir,
        candidate_ids=(runtime_plugin_id, declared_plugin_id),
    )
    if install is None:
        raise _ownership_unknown(
            runtime_plugin_id=runtime_plugin_id,
            reason="active_entry_missing",
            declared_plugin_id=declared_plugin_id,
        )

    stored_plugin_id = str(install.get("plugin_id") or "")
    entry_identity_matches = (
        stored_plugin_id == declared_plugin_id
        or (stored_plugin_id == "" and can_neko_uninstall(install))
    )
    if bool(install.get("removed", False)) or not entry_identity_matches:
        raise _ownership_unknown(
            runtime_plugin_id=runtime_plugin_id,
            reason="entry_identity_mismatch",
            install_record=install,
            declared_plugin_id=declared_plugin_id,
        )

    root_id = str(install.get("root_id") or "")
    channel = str(install.get("channel") or "")
    if root_id == "builtin" and channel == "builtin":
        raise UninstallOwnershipError(
            code="PLUGIN_UNINSTALL_BUILTIN_FORBIDDEN",
            message=f"Builtin plugin '{runtime_plugin_id}' cannot be uninstalled",
            status_code=403,
            details={
                "plugin_id": runtime_plugin_id,
                "declared_plugin_id": declared_plugin_id,
                "root_id": root_id,
                "channel": channel,
            },
        )

    if root_id == "user" and channel == "manual":
        raise UninstallOwnershipError(
            code="PLUGIN_MANUAL_NOT_MANAGED",
            message=(
                f"Plugin '{runtime_plugin_id}' is maintained manually and is not "
                "managed by N.E.K.O"
            ),
            status_code=409,
            details={
                "plugin_id": runtime_plugin_id,
                "declared_plugin_id": declared_plugin_id,
                "root_id": root_id,
                "channel": channel,
            },
        )

    if not can_neko_uninstall(install):
        raise _ownership_unknown(
            runtime_plugin_id=runtime_plugin_id,
            reason="unsupported_ownership",
            install_record=install,
            declared_plugin_id=declared_plugin_id,
        )

    return dict(install)


def _find_matching_host_install_record(
    *,
    store: HostStateStore,
    catalog: PluginCodeCatalog,
    plugin_dir: Path,
    candidate_ids: tuple[str, ...],
) -> dict[str, Any] | None:
    resolved_dir = plugin_dir.resolve(strict=False)
    try:
        target_root_id, target_rel = catalog.rel_code_path_for(resolved_dir)
    except ValueError:
        return None

    def _matches(inst: Any) -> bool:
        if not isinstance(inst, Mapping) or bool(inst.get("removed", False)):
            return False
        if inst.get("root_id") != target_root_id:
            return False
        rel = inst.get("rel_code_path")
        if not isinstance(rel, str) or not rel:
            return False
        try:
            inst_path = catalog.resolve_rel_code_path(rel, root_id=target_root_id)
        except ValueError:
            return False
        return inst_path == resolved_dir or normalize_rel_key(rel) == normalize_rel_key(target_rel)

    seen: set[str] = set()
    for pid in candidate_ids:
        if not pid or pid in seen:
            continue
        seen.add(pid)
        inst = store.get_install_record(pid)
        if _matches(inst):
            assert isinstance(inst, dict)
            return inst

    snap = store.snapshot()
    plugins = snap.get("plugins")
    if isinstance(plugins, Mapping):
        for pid, entry in plugins.items():
            if not isinstance(entry, Mapping):
                continue
            inst = entry.get("install")
            if _matches(inst):
                result = dict(inst)
                result.setdefault("plugin_id", pid)
                return result

    aux_entries = snap.get("install_source_aux_entries")
    if isinstance(aux_entries, list):
        for inst in aux_entries:
            if _matches(inst):
                result = dict(inst)
                if "plugin_id" not in result or result["plugin_id"] is None:
                    result["plugin_id"] = ""
                return result
    return None


def require_uninstall_ownership(
    *,
    manager: InstallSourceOwnershipReader | None,
    runtime_plugin_id: str,
    config_path: Path,
) -> LockEntry:
    """Return the exact managed entry or fail before any destructive action."""

    plugin_dir = config_path.parent
    if manager is None:
        raise _ownership_unknown(
            runtime_plugin_id=runtime_plugin_id,
            reason="install_source_manager_unavailable",
        )

    if manager.is_degraded:
        raise UninstallOwnershipError(
            code="INSTALL_SOURCE_READ_ONLY",
            message="Plugin ownership cannot be verified while install-source data is read-only",
            status_code=503,
            details={
                "plugin_id": runtime_plugin_id,
                "reason": "install_source_degraded",
            },
        )

    # Support compact .g/<8hex>/<plugin_id> generations via backing HostStateStore
    # before Stage D2 updates InstallSourceManager's legacy classify_plugin_path.
    backing_store = getattr(manager, "host_state_store", None)
    if isinstance(backing_store, HostStateStore):
        catalog = PluginCodeCatalog(host_state_store=backing_store)
        if catalog.classify_path(plugin_dir) == "user_gen":
            install = require_uninstall_ownership_for_host_state(
                runtime_plugin_id=runtime_plugin_id,
                config_path=config_path,
                store=backing_store,
                catalog=catalog,
            )
            from datetime import UTC, datetime
            from plugin.server.application.install_source.manager import (
                _host_install_dict_to_lock_entry,
            )

            now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            converted = _host_install_dict_to_lock_entry(
                install,
                fallback_plugin_id=runtime_plugin_id,
                now=now,
                profile_dirs={},
            )
            if converted is None:
                raise _ownership_unknown(
                    runtime_plugin_id=runtime_plugin_id,
                    reason="active_entry_missing",
                )
            return converted

    try:
        entry = manager.entry_for_directory(plugin_dir, include_removed=False)
    except InstallSourceError as exc:
        raise _ownership_unknown(
            runtime_plugin_id=runtime_plugin_id,
            reason="install_source_lookup_failed",
            install_source_error=exc.code,
        ) from exc

    if entry is None:
        raise _ownership_unknown(
            runtime_plugin_id=runtime_plugin_id,
            reason="active_entry_missing",
        )

    declared_plugin_id = _read_declared_plugin_id(
        config_path,
        runtime_plugin_id=runtime_plugin_id,
    )

    entry_identity_matches = entry.plugin_id == declared_plugin_id or (
        entry.plugin_id == "" and can_neko_uninstall(entry)
    )
    if entry.removed or not entry_identity_matches:
        raise _ownership_unknown(
            runtime_plugin_id=runtime_plugin_id,
            reason="entry_identity_mismatch",
            entry=entry,
            declared_plugin_id=declared_plugin_id,
        )

    if entry.root_id == "builtin" and entry.channel == "builtin":
        raise UninstallOwnershipError(
            code="PLUGIN_UNINSTALL_BUILTIN_FORBIDDEN",
            message=f"Builtin plugin '{runtime_plugin_id}' cannot be uninstalled",
            status_code=403,
            details={
                "plugin_id": runtime_plugin_id,
                "declared_plugin_id": declared_plugin_id,
                "root_id": entry.root_id,
                "channel": entry.channel,
            },
        )

    if entry.root_id == "user" and entry.channel == "manual":
        raise UninstallOwnershipError(
            code="PLUGIN_MANUAL_NOT_MANAGED",
            message=(
                f"Plugin '{runtime_plugin_id}' is maintained manually and is not "
                "managed by N.E.K.O"
            ),
            status_code=409,
            details={
                "plugin_id": runtime_plugin_id,
                "declared_plugin_id": declared_plugin_id,
                "root_id": entry.root_id,
                "channel": entry.channel,
            },
        )

    if not can_neko_uninstall(entry):
        raise _ownership_unknown(
            runtime_plugin_id=runtime_plugin_id,
            reason="unsupported_ownership",
            entry=entry,
            declared_plugin_id=declared_plugin_id,
        )

    return entry


def _ownership_unknown(
    *,
    runtime_plugin_id: str,
    reason: str,
    install_source_error: str | None = None,
    entry: LockEntry | None = None,
    install_record: Mapping[str, Any] | None = None,
    declared_plugin_id: str | None = None,
) -> UninstallOwnershipError:
    details: dict[str, object] = {
        "plugin_id": runtime_plugin_id,
        "reason": reason,
    }
    if declared_plugin_id is not None:
        details["declared_plugin_id"] = declared_plugin_id
    if install_source_error:
        details["install_source_error"] = install_source_error
    if entry is not None:
        details.update(
            {
                "entry_plugin_id": entry.plugin_id,
                "entry_root_id": entry.root_id,
                "entry_directory_name": entry.directory_name,
                "entry_channel": entry.channel,
                "entry_removed": entry.removed,
            }
        )
    elif install_record is not None:
        details.update(
            {
                "entry_plugin_id": str(install_record.get("plugin_id") or ""),
                "entry_root_id": str(install_record.get("root_id") or ""),
                "entry_directory_name": str(install_record.get("rel_code_path") or ""),
                "entry_channel": str(install_record.get("channel") or ""),
                "entry_removed": bool(install_record.get("removed", False)),
            }
        )
    return UninstallOwnershipError(
        code="PLUGIN_UNINSTALL_OWNERSHIP_UNKNOWN",
        message=f"Plugin ownership could not be verified for '{runtime_plugin_id}'",
        status_code=409,
        details=details,
    )


def _read_declared_plugin_id(
    config_path: Path,
    *,
    runtime_plugin_id: str,
) -> str:
    declared_plugin_id = PluginDirectoryScanner._load_plugin_id(config_path.parent)
    if not declared_plugin_id:
        raise _ownership_unknown(
            runtime_plugin_id=runtime_plugin_id,
            reason="manifest_identity_unavailable",
        )
    return declared_plugin_id
