"""Consent-decision compatibility facade backed by :class:`HostStateStore`.

Legacy ``plugin_consents.json`` is imported once by
:mod:`plugin.server.infrastructure.legacy_host_state_import` into
``plugin_host_state.json`` and archived. All runtime consent reads and
deletions now operate against :class:`HostStateStore`.
"""

from __future__ import annotations

import copy
import threading
from collections.abc import Mapping
from typing import Any

from plugin.sdk.shared.permissions.catalog import PERMISSIONS
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.host_state_store import (
    HOST_STATE_FILENAME,
    HostStateStore,
    get_host_state_store,
    maintenance_mode_error_types,
    make_default_permissions_entry,
    make_default_runtime_entry,
)
from plugin.server.infrastructure.legacy_host_state_import import ensure_imported_or_load

FILENAME = HOST_STATE_FILENAME
LEGACY_FILENAME = "plugin_consents.json"
SCHEMA_VERSION = 2


def permissions_to_consent_view(
    perms: Mapping[str, Any] | None,
    *,
    plugin_id: str | None = None,
) -> dict[str, Any]:
    """Project a plugin's permission record into the consent dialog view."""
    del plugin_id
    if not perms:
        return {}
    grants = perms.get("permissions") or {}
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
        decision, approved = "denied", []
    elif granted or perms.get("legacy_approved"):
        decision, approved = "approved", granted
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
    decided_at = max(times) if times else perms.get("legacy_decided_at") or perms.get("updated_at")
    return {
        "decision": decision,
        "approved_capabilities": approved,
        "decided_at": decided_at if isinstance(decided_at, str) else None,
    }


def _consent_error(code: str, message: str, *, corrupt_locked: bool = False) -> ServerDomainError:
    details: dict[str, Any] = {"file": HOST_STATE_FILENAME}
    if corrupt_locked:
        details["corrupt_locked"] = True
    return ServerDomainError(code, message, 503, details=details)


class PluginConsentStore:
    def __init__(self, host_state_store: HostStateStore | None = None) -> None:
        self._host_state_store_override = host_state_store
        self._lock = threading.RLock()

    def _resolve_store(self) -> HostStateStore:
        if self._host_state_store_override is not None:
            return self._host_state_store_override
        return get_host_state_store()

    def _ensure_ready(self) -> HostStateStore:
        store = self._resolve_store()
        try:
            if not store.path.exists():
                ensure_imported_or_load(store)
            else:
                store.refresh_if_changed()
        except ServerDomainError as exc:
            if exc.code == "PLUGIN_HOST_STATE_WRITE_FAILED":
                raise _consent_error("PLUGIN_CONSENT_WRITE_FAILED", "Plugin consent records could not be saved") from exc
            raise _consent_error("PLUGIN_CONSENT_READ_FAILED", "Plugin consent records could not be read", corrupt_locked=store.corrupt_locked) from exc
        except (OSError, *maintenance_mode_error_types()) as exc:
            raise _consent_error("PLUGIN_CONSENT_WRITE_FAILED", "Plugin consent records could not be saved") from exc
        if store.corrupt_locked:
            raise _consent_error("PLUGIN_CONSENT_READ_FAILED", "Plugin consent records could not be read", corrupt_locked=True)
        return store

    def read(self, plugin_id: str) -> dict:
        with self._lock:
            store = self._ensure_ready()
            try:
                perms = store.get_permissions_record(plugin_id)
            except ServerDomainError as exc:
                raise _consent_error("PLUGIN_CONSENT_READ_FAILED", "Plugin consent records could not be read", corrupt_locked=store.corrupt_locked) from exc
            return permissions_to_consent_view(perms, plugin_id=plugin_id)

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
                grants = perms.get("permissions")
                if isinstance(grants, dict):
                    for key in [k for k, v in grants.items() if isinstance(v, dict) and v.get("legacy_any")]:
                        del grants[key]
                perms["legacy_denied"] = False
                perms["legacy_denial_superseded"] = False
                perms.pop("legacy_approved", None)
                perms.pop("legacy_decided_at", None)
                if perms == before:
                    return False
                if entry.get("runtime") == make_default_runtime_entry() and perms == make_default_permissions_entry():
                    del draft["plugins"][plugin_id]
                return True

            try:
                changed = bool(store.mutate(_remove, skip_if_unchanged=True))
            except ServerDomainError as exc:
                if store.corrupt_locked:
                    raise _consent_error("PLUGIN_CONSENT_READ_FAILED", "Plugin consent records could not be read", corrupt_locked=True) from exc
                raise _consent_error("PLUGIN_CONSENT_WRITE_FAILED", "Plugin consent records could not be saved") from exc
            except (OSError, *maintenance_mode_error_types()) as exc:
                raise _consent_error("PLUGIN_CONSENT_WRITE_FAILED", "Plugin consent records could not be saved") from exc
            if changed:
                from plugin.server.infrastructure.plugin_permissions import notify_permissions_changed

                notify_permissions_changed(frozenset({plugin_id}))


consent_store = PluginConsentStore()
