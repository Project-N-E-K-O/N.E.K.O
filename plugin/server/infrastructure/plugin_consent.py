"""Consent-decision compatibility facade backed by :class:`HostStateStore`.

Legacy ``plugin_consents.json`` is imported once by
:mod:`plugin.server.infrastructure.legacy_host_state_import` into
``plugin_host_state.json`` and archived. All runtime consent reads and
deletions now operate against :class:`HostStateStore`.
"""

from __future__ import annotations

import copy
import threading
from pathlib import Path
from typing import Any

from plugin.sdk.shared.permissions.catalog import PERMISSIONS
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.host_state_store import (
    HOST_STATE_FILENAME,
    HostStateStore,
    adapt_legacy_config_manager,
    get_host_state_store,
    maintenance_mode_error_types,
    make_default_permissions_entry,
    make_default_runtime_entry,
)
from plugin.server.infrastructure.legacy_host_state_import import ensure_imported_or_load

FILENAME = HOST_STATE_FILENAME
LEGACY_FILENAME = "plugin_consents.json"
SCHEMA_VERSION = 2


def _permissions_to_consent_view(perms: dict[str, Any]) -> dict[str, Any]:
    grants = perms.get("grants") or {}
    granted = sorted(
        {
            spec.legacy_name
            for permission_id, entry in grants.items()
            if isinstance(entry, dict)
            and entry.get("state") == "granted"
            and (spec := PERMISSIONS.get(permission_id)) is not None
            and spec.legacy_name is not None
        }
    )
    if perms.get("legacy_denied") and not perms.get("legacy_denial_superseded"):
        decision: str = "denied"
        approved: list[str] = []
    elif granted or perms.get("legacy_approved"):
        decision = "approved"
        approved = granted
    else:
        return {}
    times = [
        entry.get("decided_at")
        for permission_id, entry in grants.items()
        if decision == "approved"
        and isinstance(entry, dict)
        and entry.get("state") == "granted"
        and isinstance(entry.get("decided_at"), str)
        and (spec := PERMISSIONS.get(permission_id)) is not None
        and spec.legacy_name is not None
    ]
    decided_at = (
        max(times)
        if times
        else perms.get("legacy_decided_at") or perms.get("updated_at")
    )
    return {
        "decision": decision,
        "approved_capabilities": approved,
        "decided_at": decided_at if isinstance(decided_at, str) else None,
    }


def _read_error(exc: Exception, *, corrupt_locked: bool = False) -> ServerDomainError:
    details: dict[str, Any] = {"file": HOST_STATE_FILENAME}
    if corrupt_locked:
        details["corrupt_locked"] = True
    return ServerDomainError(
        "PLUGIN_CONSENT_READ_FAILED",
        "Plugin consent records could not be read",
        503,
        details=details,
    )


def _write_error(exc: Exception, *, corrupt_locked: bool = False) -> ServerDomainError:
    details: dict[str, Any] = {"file": HOST_STATE_FILENAME}
    if corrupt_locked:
        details["corrupt_locked"] = True
    return ServerDomainError(
        "PLUGIN_CONSENT_WRITE_FAILED",
        "Plugin consent records could not be saved",
        503,
        details=details,
    )


class PluginConsentStore:
    def __init__(
        self,
        manager=None,
        *,
        host_state_store: HostStateStore | None = None,
    ):
        self._manager_override = manager
        self._host_state_store_override = host_state_store
        self._lock = threading.RLock()
        self._owned_store: HostStateStore | None = None
        self._owned_store_path: Path | None = None

    def _resolve_store(self) -> tuple[HostStateStore, Path | None]:
        if self._host_state_store_override is not None:
            return self._host_state_store_override, None
        if self._manager_override is not None:
            try:
                path = Path(
                    self._manager_override.get_runtime_config_path(HOST_STATE_FILENAME)
                )
            except (OSError, ValueError) as exc:
                raise ServerDomainError(
                    "PLUGIN_CONSENT_READ_FAILED",
                    "Plugin consent storage is unavailable",
                    503,
                    details={"file": HOST_STATE_FILENAME},
                ) from exc
            config_dir = path.parent
            if self._owned_store is None or self._owned_store_path != path:
                cm = adapt_legacy_config_manager(
                    self._manager_override,
                    config_dir=config_dir,
                    legacy_filenames=(LEGACY_FILENAME,),
                )
                self._owned_store = HostStateStore(path=path, config_manager=cm)
                self._owned_store_path = path
            return self._owned_store, config_dir
        return get_host_state_store(), None

    def _ensure_ready(self) -> HostStateStore:
        store, config_dir = self._resolve_store()
        try:
            if not store.path.exists():
                kwargs: dict[str, Any] = {}
                if config_dir is not None:
                    kwargs["data_root"] = config_dir
                    kwargs["config_dir"] = config_dir
                ensure_imported_or_load(store, **kwargs)
            else:
                store.refresh_if_changed()
        except ServerDomainError as exc:
            if exc.code == "PLUGIN_HOST_STATE_WRITE_FAILED":
                raise _write_error(exc) from exc
            raise _read_error(exc, corrupt_locked=store.corrupt_locked) from exc
        except (OSError, *maintenance_mode_error_types()) as exc:
            raise _write_error(exc) from exc
        if store.corrupt_locked:
            raise _read_error(
                store.corrupt_error or RuntimeError("corrupt_locked"),
                corrupt_locked=True,
            )
        return store

    def read(self, plugin_id: str) -> dict:
        with self._lock:
            store = self._ensure_ready()
            try:
                perms = store.get_permissions_record(plugin_id)
            except ServerDomainError as exc:
                raise _read_error(exc, corrupt_locked=store.corrupt_locked) from exc
            return _permissions_to_consent_view(perms)

    def delete(self, plugin_id: str) -> None:
        with self._lock:
            store = self._ensure_ready()

            def _remove(draft: dict[str, Any]) -> bool:
                entry = draft["plugins"].get(plugin_id)
                if not isinstance(entry, dict):
                    return False
                perms = entry.get("permissions")
                if not isinstance(perms, dict):
                    return False
                before = copy.deepcopy(perms)
                grants = perms.get("grants")
                if isinstance(grants, dict):
                    for key in [
                        perm_id
                        for perm_id, item in grants.items()
                        if isinstance(item, dict) and item.get("legacy_any")
                    ]:
                        del grants[key]
                perms["legacy_denied"] = False
                perms["legacy_denial_superseded"] = False
                perms.pop("legacy_approved", None)
                perms.pop("legacy_decided_at", None)
                if perms == before:
                    return False
                if (
                    entry.get("install") is None
                    and entry.get("runtime") == make_default_runtime_entry()
                    and perms == make_default_permissions_entry()
                ):
                    del draft["plugins"][plugin_id]
                return True

            try:
                changed = bool(store.mutate(_remove, skip_if_unchanged=True))
            except ServerDomainError as exc:
                if store.corrupt_locked:
                    raise _read_error(exc, corrupt_locked=True) from exc
                raise _write_error(exc) from exc
            except (OSError, *maintenance_mode_error_types()) as exc:
                raise _write_error(exc) from exc
            if changed:
                from plugin.server.infrastructure.plugin_permissions import (
                    notify_permissions_changed,
                )

                notify_permissions_changed(frozenset({plugin_id}))


consent_store = PluginConsentStore()
