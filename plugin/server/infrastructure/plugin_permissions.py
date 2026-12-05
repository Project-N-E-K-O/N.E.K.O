"""Persistent per-plugin permission grants backed by :class:`HostStateStore`.

Grants live inside ``plugin_host_state.json`` under
``plugins.<plugin_id>.permissions``. Each plugin has one permission record
bound to its install source (channel plus a stable fingerprint); a grant only
applies to the source it was given for.

A permission missing from ``grants`` is undecided, except a permission with a
legacy name (``LEGACY_IDS``) on a record with ``legacy_denied``: that one reads
denied, so an explicit ``undecided`` entry is stored for it instead.

When a plugin's source changes, its grants are discarded; only the plugin-level
markers in ``KEPT_ON_SOURCE_CHANGE`` stay (a denial does, an approval does not;
a superseded denial stays superseded).

Legacy ``plugin_permissions.json`` / ``plugin_consents.json`` files are imported
once by :mod:`plugin.server.infrastructure.legacy_host_state_import` into
``plugin_host_state.json`` and archived. If ``plugin_host_state.json`` (or an
active legacy security file on first import) is unreadable, corrupt, or has an
unsupported newer schema version, :class:`HostStateStore` enters uniform
fail-closed ``corrupt_locked`` mode.

Storage errors are logged rate-limited: the first one of a kind right away,
repeats at most once per ``ERROR_LOG_WINDOW`` seconds with a count, and one
line when that kind of operation works again.
"""

from __future__ import annotations

import copy
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from plugin.logging_config import get_logger
from plugin.sdk.shared.permissions import LEGACY_PERMISSION_NAMES, normalize_permission
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.host_state_store import (
    HOST_STATE_CORRUPT,
    HOST_STATE_FILENAME,
    HOST_STATE_READ_FAILED,
    HOST_STATE_SCHEMA_VERSION,
    HOST_STATE_UNSUPPORTED_VERSION,
    HOST_STATE_WRITE_FAILED,
    HostStateStore,
    get_host_state_store,
    make_default_permissions_entry,
    make_default_plugin_entry,
    make_default_runtime_entry,
)
from plugin.server.infrastructure.legacy_host_state_import import ensure_imported_or_load

logger = get_logger("server.infrastructure.plugin_permissions")

FILENAME = HOST_STATE_FILENAME
LEGACY_PERMISSIONS_FILENAME = "plugin_permissions.json"
SCHEMA_VERSION = HOST_STATE_SCHEMA_VERSION

# Permissions the consent dialog's whole-plugin decision covers.
LEGACY_IDS: frozenset[str] = frozenset(LEGACY_PERMISSION_NAMES.values())

LEGACY_FILENAME = "plugin_consents.json"
LEGACY_SCHEMA_VERSION = 2
MARKER_FILENAME = "plugin_consents.imported.json"
MARKER_SCHEMA_VERSION = 1
IMPORT_ALREADY_DONE = "already_imported"

ERROR_LOG_WINDOW = 60.0


class _ErrorLog:
    """Rate-limited logging of repeated storage errors.

    Keyed by ``(operation, error type)``. Messages carry error type names
    and plugin ids only.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        # key -> [last logged at, suppressed since then, failures in a row]
        self._seen: dict[tuple[str, str], list] = {}

    def failed(self, operation: str, error: str, message: str, *args) -> None:
        now = self._clock()
        with self._lock:
            state = self._seen.get((operation, error))
            if state is None:
                if len(self._seen) > 256:
                    self._seen.clear()
                self._seen[(operation, error)] = [now, 0, 1]
                suppressed = None
            else:
                state[2] += 1
                if now - state[0] < ERROR_LOG_WINDOW:
                    state[1] += 1
                    return
                suppressed, state[0], state[1] = state[1], now, 0
        if suppressed:
            logger.error(
                message + " (repeated; {} more since the last report)", *args, suppressed
            )
        else:
            logger.error(message, *args)

    def recovered(self, operation: str, message: str) -> None:
        with self._lock:
            keys = [key for key in self._seen if key[0] == operation]
            failures = sum(self._seen.pop(key)[2] for key in keys)
        if failures:
            logger.info(message + " (after {} failure(s))", failures)


_errors = _ErrorLog()


STATE_GRANTED = "granted"
STATE_DENIED = "denied"
STATE_UNDECIDED = "undecided"
STATES = frozenset({STATE_GRANTED, STATE_DENIED})
_STORED_STATES = STATES | {STATE_UNDECIDED}

CONDITION_ANYTIME = "anytime"
CONDITION_IN_USE = "in_use"
CONDITIONS = frozenset({CONDITION_ANYTIME, CONDITION_IN_USE})

SCOPE_ALL = "all"

LEGACY_DENIED = "legacy_denied"
LEGACY_APPROVED = "legacy_approved"
LEGACY_DENIAL_SUPERSEDED = "legacy_denial_superseded"
_PLUGIN_MARKERS = (LEGACY_DENIED, LEGACY_APPROVED, LEGACY_DENIAL_SUPERSEDED)

KEPT_ON_SOURCE_CHANGE: frozenset[str] = frozenset(
    {LEGACY_DENIED, LEGACY_DENIAL_SUPERSEDED}
)

GRANTS_RESET = "grants_reset"
LEGACY_DECIDED_AT = "legacy_decided_at"
RESET_SOURCE_CHANGED = "source_changed"


ChangeListener = Callable[["frozenset[str] | None"], None]
_change_listeners: list[ChangeListener] = []
_listeners_lock = threading.Lock()


def add_change_listener(listener: ChangeListener) -> None:
    """Call ``listener`` after any store write that changed stored grants."""
    with _listeners_lock:
        if listener not in _change_listeners:
            _change_listeners.append(listener)


def remove_change_listener(listener: ChangeListener) -> None:
    with _listeners_lock:
        if listener in _change_listeners:
            _change_listeners.remove(listener)


def _maintenance_mode_error_types() -> tuple[type[BaseException], ...]:
    try:
        from utils.cloudsave_runtime._shared import MaintenanceModeError

        return (MaintenanceModeError,)
    except Exception:
        return ()


def notify_permissions_changed(plugin_ids: "frozenset[str] | None") -> None:
    """Notify permission change listeners for ``plugin_ids``."""
    _notify_change(plugin_ids)


def _notify_change(plugin_ids: "frozenset[str] | None") -> None:
    if plugin_ids is not None and not plugin_ids:
        return
    with _listeners_lock:
        listeners = list(_change_listeners)
    for listener in listeners:
        operation = (
            f"listener:{getattr(listener, '__qualname__', type(listener).__name__)}:{id(listener)}"
        )
        try:
            listener(plugin_ids)
        except Exception as exc:
            _errors.failed(
                operation,
                type(exc).__name__,
                "plugin permission change listener failed: error={}",
                type(exc).__name__,
            )
        else:
            _errors.recovered(operation, "plugin permission change listener works again")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class PluginSource:
    """Where an installed plugin came from: install channel + stable fingerprint."""

    channel: str
    fingerprint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"channel": self.channel, "fingerprint": self.fingerprint}

    @classmethod
    def from_dict(cls, value: Any) -> "PluginSource | None":
        if not isinstance(value, dict) or not isinstance(value.get("channel"), str):
            return None
        fingerprint = value.get("fingerprint")
        return cls(value["channel"], fingerprint if isinstance(fingerprint, str) else None)


SourceResolver = Callable[[str], "PluginSource | None"]


# Stable error codes for callers & API clients.
READ_FAILED = "PLUGIN_PERMISSIONS_READ_FAILED"
CORRUPT = "PLUGIN_PERMISSIONS_CORRUPT"
UNSUPPORTED_VERSION = "PLUGIN_PERMISSIONS_UNSUPPORTED_VERSION"
READ_ERROR_CODES = frozenset(
    {
        READ_FAILED,
        CORRUPT,
        UNSUPPORTED_VERSION,
        HOST_STATE_READ_FAILED,
        HOST_STATE_CORRUPT,
        HOST_STATE_UNSUPPORTED_VERSION,
    }
)
WRITE_FAILED = "PLUGIN_PERMISSIONS_WRITE_FAILED"


def _legacy_import_info(document: dict) -> dict:
    value = document.get("legacy_import")
    if value is None or isinstance(value, dict):
        return value or {}
    _errors.failed(
        "legacy_import_shape",
        type(value).__name__,
        "plugin permission store has a malformed legacy_import entry (ignored): type={}",
        type(value).__name__,
    )
    return {}


def _read_failed(message: str, *, file: str = FILENAME) -> ServerDomainError:
    return ServerDomainError(
        READ_FAILED, message, 503, details={"file": file, "retryable": True}
    )


def _map_host_state_error(exc: ServerDomainError) -> ServerDomainError:
    details = dict(exc.details or {})
    details["file"] = HOST_STATE_FILENAME
    if exc.code == HOST_STATE_UNSUPPORTED_VERSION:
        return ServerDomainError(
            UNSUPPORTED_VERSION,
            "Plugin permission records were saved by a newer version of N.E.K.O "
            "and cannot be read by this version",
            500,
            details=details,
        )
    if exc.code == HOST_STATE_CORRUPT:
        return ServerDomainError(
            CORRUPT,
            "Plugin permission records are damaged and cannot be read",
            500,
            details=details,
        )
    if exc.code == HOST_STATE_READ_FAILED:
        return ServerDomainError(
            READ_FAILED,
            "Plugin permission records could not be read",
            503,
            details=details,
        )
    if exc.code == HOST_STATE_WRITE_FAILED:
        return ServerDomainError(
            WRITE_FAILED,
            "Plugin permission records could not be saved",
            503,
            details=details,
        )
    return exc


def _had_decisions(record: dict) -> bool:
    """Whether ``record`` holds a decision a source change would drop (an
    explicit "undecided" entry is none)."""
    return any(
        isinstance(entry, dict) and entry.get("state") in STATES
        for entry in (record.get("permissions") or {}).values()
    ) or any(
        record.get(marker)
        for marker in _PLUGIN_MARKERS
        if marker not in KEPT_ON_SOURCE_CHANGE
    )


def _mark_reset(record: dict, now: str) -> None:
    record[GRANTS_RESET] = {"at": now, "reason": RESET_SOURCE_CHANGED}


def _supersede_legacy_denial(record: dict) -> None:
    if record.get(LEGACY_DENIED):
        record[LEGACY_DENIAL_SUPERSEDED] = True


def _is_granted(record: dict, permission_id: str) -> bool:
    entry = (record.get("permissions") or {}).get(permission_id)
    return isinstance(entry, dict) and entry.get("state") == STATE_GRANTED


def _restore_legacy_denial(record: dict, took_back_grant: bool) -> None:
    if not took_back_grant:
        return
    if record.get(LEGACY_DENIAL_SUPERSEDED) and not any(
        isinstance(entry, dict) and entry.get("state") == STATE_GRANTED
        for entry in (record.get("permissions") or {}).values()
    ):
        record.pop(LEGACY_DENIAL_SUPERSEDED, None)


def _drop_for_source_change(record: dict) -> None:
    record["permissions"] = {}
    for marker in _PLUGIN_MARKERS:
        if marker not in KEPT_ON_SOURCE_CHANGE:
            record.pop(marker, None)


_KNOWN_HOST_PERMS_KEYS = frozenset(
    {
        "source",
        "grants",
        "legacy_denied",
        "legacy_approved",
        "legacy_denial_superseded",
        "grants_reset",
        "grants_reset_at",
        "grants_reset_reason",
        "source_changed_at",
        "legacy_decided_at",
        "updated_at",
    }
)
_KNOWN_RECORD_KEYS = frozenset(
    {
        "source",
        "permissions",
        LEGACY_DENIED,
        LEGACY_APPROVED,
        LEGACY_DENIAL_SUPERSEDED,
        GRANTS_RESET,
        "source_changed_at",
        LEGACY_DECIDED_AT,
        "updated_at",
    }
)


def _is_empty_host_perms(perms: dict[str, Any] | None) -> bool:
    if not isinstance(perms, dict):
        return True
    if any(k not in _KNOWN_HOST_PERMS_KEYS for k in perms):
        return False
    return (
        perms.get("source") is None
        and not perms.get("grants")
        and not perms.get("legacy_denied")
        and not perms.get("legacy_approved")
        and not perms.get("legacy_denial_superseded")
        and not perms.get("grants_reset")
        and perms.get("source_changed_at") is None
        and not perms.get("legacy_decided_at")
        and not perms.get("updated_at")
    )


def _host_perms_to_record(perms: dict[str, Any] | None) -> dict[str, Any]:
    """Convert ``HostStateStore`` plugin permissions block to external record shape."""
    if _is_empty_host_perms(perms):
        return {}
    assert isinstance(perms, dict)
    record: dict[str, Any] = {
        "source": copy.deepcopy(perms.get("source")),
        "permissions": copy.deepcopy(perms.get("grants") or {}),
    }
    if perms.get("legacy_denied"):
        record[LEGACY_DENIED] = True
    if perms.get("legacy_approved"):
        record[LEGACY_APPROVED] = True
    if perms.get("legacy_denial_superseded"):
        record[LEGACY_DENIAL_SUPERSEDED] = True
    if perms.get("grants_reset"):
        record[GRANTS_RESET] = {
            "at": perms.get("grants_reset_at") or perms.get("source_changed_at"),
            "reason": perms.get("grants_reset_reason") or RESET_SOURCE_CHANGED,
        }
    if isinstance(perms.get("legacy_decided_at"), str) and perms["legacy_decided_at"]:
        record[LEGACY_DECIDED_AT] = perms["legacy_decided_at"]
    if isinstance(perms.get("source_changed_at"), str) and perms["source_changed_at"]:
        record["source_changed_at"] = perms["source_changed_at"]
    if isinstance(perms.get("updated_at"), str) and perms["updated_at"]:
        record["updated_at"] = perms["updated_at"]
    for key, value in perms.items():
        if key not in _KNOWN_HOST_PERMS_KEYS:
            record[key] = copy.deepcopy(value)
    return record


def _record_to_host_perms(record: dict[str, Any] | None) -> dict[str, Any]:
    """Convert external permission record shape to ``HostStateStore`` permissions block."""
    if not record:
        return make_default_permissions_entry()
    raw_reset = record.get(GRANTS_RESET)
    perms: dict[str, Any] = {
        "source": copy.deepcopy(record.get("source")),
        "grants": copy.deepcopy(record.get("permissions") or {}),
        "legacy_denied": bool(record.get(LEGACY_DENIED, False)),
        "legacy_denial_superseded": bool(record.get(LEGACY_DENIAL_SUPERSEDED, False)),
        "grants_reset": bool(raw_reset),
        "source_changed_at": (
            record["source_changed_at"]
            if isinstance(record.get("source_changed_at"), str)
            and record["source_changed_at"]
            else None
        ),
    }
    if record.get(LEGACY_APPROVED):
        perms["legacy_approved"] = True
    if isinstance(record.get(LEGACY_DECIDED_AT), str) and record[LEGACY_DECIDED_AT]:
        perms["legacy_decided_at"] = record[LEGACY_DECIDED_AT]
    if isinstance(raw_reset, dict):
        if isinstance(raw_reset.get("at"), str):
            perms["grants_reset_at"] = raw_reset["at"]
        if isinstance(raw_reset.get("reason"), str):
            perms["grants_reset_reason"] = raw_reset["reason"]
    if isinstance(record.get("updated_at"), str) and record["updated_at"]:
        perms["updated_at"] = record["updated_at"]
    for key, value in record.items():
        if key not in _KNOWN_RECORD_KEYS:
            perms[key] = copy.deepcopy(value)
    return perms


def _entry_is_empty(entry: dict[str, Any]) -> bool:
    return (
        entry.get("install") is None
        and entry.get("runtime") == make_default_runtime_entry()
        and _is_empty_host_perms(entry.get("permissions"))
    )


class _LegacyManagerWriteFence:
    """Bridge test ConfigManager doubles onto HostStateStore's write fence."""

    def __init__(self, manager: Any, *, config_dir: Path) -> None:
        self._manager = manager
        self.config_dir = config_dir

    def get_runtime_config_path(self, name: str) -> Path:
        return Path(self._manager.get_runtime_config_path(name))

    def assert_json_config_writable(self, filename: str) -> None:
        assert_fn = getattr(self._manager, "assert_json_config_writable", None)
        if callable(assert_fn):
            assert_fn(filename)
            return
        fail = getattr(self._manager, "fail", None)
        if fail is True:
            raise OSError("disk full")
        if isinstance(fail, BaseException):
            raise fail
        if isinstance(fail, dict):
            if filename in fail:
                raise fail[filename]
            if LEGACY_PERMISSIONS_FILENAME in fail:
                raise fail[LEGACY_PERMISSIONS_FILENAME]
        fail_name = getattr(self._manager, "fail_name", None)
        if fail_name in (filename, LEGACY_PERMISSIONS_FILENAME):
            raise OSError("disk full")
        save_fn = getattr(self._manager, "save_json_config", None)
        if callable(save_fn):
            probe_name = f".{filename}.write_probe"
            try:
                save_fn(probe_name, {})
            finally:
                try:
                    Path(self._manager.get_runtime_config_path(probe_name)).unlink(
                        missing_ok=True
                    )
                except Exception:
                    pass


class PluginPermissionStore:
    def __init__(
        self,
        manager=None,
        *,
        source_resolver: SourceResolver | None = None,
        host_state_store: HostStateStore | None = None,
    ):
        self._manager_override = manager
        self._source_resolver = source_resolver
        self._host_state_store_override = host_state_store
        self._lock = threading.RLock()
        self._owned_store: HostStateStore | None = None
        self._owned_store_path: Path | None = None
        self._initialized_path: Path | None = None

    # ------------------------------------------------------------------
    # Backing HostStateStore resolution & loading
    # ------------------------------------------------------------------

    def _resolve_store(self) -> tuple[HostStateStore, Path | None]:
        if self._host_state_store_override is not None:
            return self._host_state_store_override, None
        if self._manager_override is not None:
            try:
                path = Path(
                    self._manager_override.get_runtime_config_path(HOST_STATE_FILENAME)
                )
            except (OSError, ValueError) as exc:
                raise _read_failed("Plugin permission storage is unavailable") from exc
            config_dir = path.parent
            if self._owned_store is None or self._owned_store_path != path:
                cm = (
                    self._manager_override
                    if hasattr(self._manager_override, "assert_json_config_writable")
                    else _LegacyManagerWriteFence(
                        self._manager_override, config_dir=config_dir
                    )
                )
                self._owned_store = HostStateStore(path=path, config_manager=cm)
                self._owned_store_path = path
            return self._owned_store, config_dir
        return get_host_state_store(), None

    def _ensure_loaded(self) -> tuple[HostStateStore, dict[str, Any]]:
        store, config_dir = self._resolve_store()
        path = store.path
        need_import_check = (
            self._initialized_path != path
            or (store.corrupt_locked and not path.exists())
        )
        if need_import_check:
            try:
                if not path.exists():
                    kwargs: dict[str, Any] = {
                        "source_resolver": self._source_resolver,
                    }
                    if config_dir is not None:
                        kwargs["data_root"] = config_dir
                        kwargs["config_dir"] = config_dir
                    ensure_imported_or_load(store, **kwargs)
                else:
                    store.refresh_if_changed()
            except ServerDomainError as exc:
                mapped = _map_host_state_error(exc)
                _errors.failed(
                    "save" if mapped.code == WRITE_FAILED else "read",
                    mapped.code,
                    "plugin permission store could not be loaded: error={}",
                    mapped.code,
                )
                raise mapped from exc
            except (OSError, *_maintenance_mode_error_types()) as exc:
                _errors.failed(
                    "save",
                    type(exc).__name__,
                    "plugin permission store could not be saved: error={}",
                    type(exc).__name__,
                )
                raise ServerDomainError(
                    WRITE_FAILED,
                    "Plugin permission records could not be saved",
                    503,
                    details={"file": HOST_STATE_FILENAME, "retryable": True},
                ) from exc
        else:
            # Refresh on disk changes (fast stat no-op when untouched) so
            # cross-process mutations and corrupt-file recovery stay visible.
            try:
                store.refresh_if_changed()
            except ServerDomainError as exc:
                mapped = _map_host_state_error(exc)
                _errors.failed(
                    "read",
                    mapped.code,
                    "plugin permission store could not be loaded: error={}",
                    mapped.code,
                )
                raise mapped from exc
            except (OSError, *_maintenance_mode_error_types()) as exc:
                _errors.failed(
                    "read",
                    type(exc).__name__,
                    "plugin permission store could not be read: error={}",
                    type(exc).__name__,
                )
                raise _read_failed("Plugin permission storage is unavailable") from exc

        try:
            snap = store.snapshot()
        except ServerDomainError as exc:
            mapped = _map_host_state_error(exc)
            reason = str(exc.details.get("reason") or exc.code)
            _errors.failed(
                "read",
                reason,
                "plugin permission store could not be read: error={}",
                reason,
            )
            raise mapped from exc

        _errors.recovered("read", "plugin permission store can be read again")
        if self._initialized_path != path:
            self._initialized_path = path
            _notify_change(None)
        return store, snap

    def _mutate_store(
        self,
        store: HostStateStore,
        fn: Callable[[dict[str, Any]], Any],
        *,
        changed_ids: frozenset[str] | None = None,
        skip_if_unchanged: bool = False,
    ) -> Any:
        try:
            result = store.mutate(fn, skip_if_unchanged=skip_if_unchanged)
        except ValueError:
            raise
        except ServerDomainError as exc:
            mapped = _map_host_state_error(exc)
            op = "save" if mapped.code == WRITE_FAILED else "read"
            _errors.failed(
                op,
                mapped.code,
                "plugin permission store could not be saved: error={}",
                mapped.code,
            )
            raise mapped from exc
        except (OSError, *_maintenance_mode_error_types(), Exception) as exc:
            _errors.failed(
                "save",
                type(exc).__name__,
                "plugin permission store could not be saved: error={}",
                type(exc).__name__,
            )
            raise ServerDomainError(
                WRITE_FAILED,
                "Plugin permission records could not be saved",
                503,
                details={"file": HOST_STATE_FILENAME, "retryable": True},
            ) from exc
        _errors.recovered("save", "plugin permission store can be saved again")
        if changed_ids is not None:
            _notify_change(changed_ids)
        return result

    @staticmethod
    def _record_from_snapshot(snap: dict[str, Any], plugin_id: str) -> dict[str, Any] | None:
        entry = snap["plugins"].get(plugin_id)
        if not isinstance(entry, dict):
            return None
        record = _host_perms_to_record(entry.get("permissions"))
        return record if record else None

    @staticmethod
    def _write_record_into_draft(
        draft: dict[str, Any], plugin_id: str, record: dict[str, Any] | None
    ) -> None:
        plugins = draft["plugins"]
        if not record:
            entry = plugins.get(plugin_id)
            if isinstance(entry, dict):
                entry["permissions"] = make_default_permissions_entry()
                if _entry_is_empty(entry):
                    del plugins[plugin_id]
            return
        entry = plugins.setdefault(plugin_id, make_default_plugin_entry())
        entry["permissions"] = _record_to_host_perms(record)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def legacy_import(self) -> dict:
        with self._lock:
            _store, snap = self._ensure_loaded()
            info = _legacy_import_info(snap)
            if not info and "imported_at" not in snap:
                info = {"status": "absent", "plugins": 0, "skipped": 0}
            return {
                "imported_at": snap.get("imported_at"),
                **copy.deepcopy(info),
            }

    def read(self, plugin_id: str) -> dict:
        with self._lock:
            _store, snap = self._ensure_loaded()
            return copy.deepcopy(self._record_from_snapshot(snap, plugin_id) or {})

    def view(self, plugin_id: str, current: PluginSource | None) -> dict:
        """The record as it applies to ``current``, without saving anything."""
        with self._lock:
            _store, snap = self._ensure_loaded()
            record = copy.deepcopy(self._record_from_snapshot(snap, plugin_id) or {})
        if record:
            known = PluginSource.from_dict(record.get("source"))
            record["source_mismatch"] = (
                known is not None and current is not None and known != current
            )
            had_reset = GRANTS_RESET in record
            saved_change = record.get("source_changed_at")
            self._apply_source(record, current)
            if GRANTS_RESET in record and not had_reset:
                record[GRANTS_RESET] = {**record[GRANTS_RESET], "at": None}
            if saved_change is None:
                record.pop("source_changed_at", None)
            else:
                record["source_changed_at"] = saved_change
        return record

    def sync_source(self, plugin_id: str, current: PluginSource | None) -> dict:
        """Reconcile a record with the plugin's current source and return it."""
        with self._lock:
            store, _snap = self._ensure_loaded()
            if current is None:
                store.refresh_if_changed()
                return copy.deepcopy(
                    self._record_from_snapshot(store.snapshot(), plugin_id) or {}
                )

            first_binding_fallback: dict[str, Any] | None = None
            was_first_binding = False
            changed = False

            def _apply(draft: dict[str, Any]) -> dict[str, Any]:
                nonlocal first_binding_fallback, was_first_binding, changed
                existing = self._record_from_snapshot(draft, plugin_id)
                if existing is None:
                    return {}
                known = PluginSource.from_dict(existing.get("source"))
                if known == current:
                    return existing
                was_first_binding = known is None
                rec = copy.deepcopy(existing)
                self._apply_source(rec, current)
                first_binding_fallback = copy.deepcopy(rec)
                self._write_record_into_draft(draft, plugin_id, rec)
                changed = True
                return rec

            try:
                result = self._mutate_store(
                    store, _apply, skip_if_unchanged=True
                )
            except ServerDomainError as exc:
                if was_first_binding and first_binding_fallback is not None:
                    # First binding is not a source change; a failed write must not
                    # turn a read into an error. The next call retries.
                    _errors.failed(
                        "bind",
                        exc.code,
                        "plugin source binding was not saved: plugin_id={}",
                        plugin_id,
                    )
                    return first_binding_fallback
                raise
            if changed:
                if was_first_binding:
                    _errors.recovered("bind", "plugin source bindings are saved again")
                _notify_change(frozenset({plugin_id}))
            return copy.deepcopy(result)

    def bind_unbound_source(self, plugin_id: str, source: PluginSource) -> bool:
        """Bind a record that has no source yet to ``source`` and save it."""
        with self._lock:
            store, _snap = self._ensure_loaded()

            def _apply(draft: dict[str, Any]) -> bool:
                existing = self._record_from_snapshot(draft, plugin_id)
                if existing is None:
                    return False
                if PluginSource.from_dict(existing.get("source")) is not None:
                    return False
                rec = copy.deepcopy(existing)
                self._apply_source(rec, source)
                self._write_record_into_draft(draft, plugin_id, rec)
                return True

            bound = self._mutate_store(
                store, _apply, skip_if_unchanged=True
            )
            if bound:
                _notify_change(frozenset({plugin_id}))
            return bool(bound)

    def holds_unbound_grant(self, plugin_id: str) -> bool:
        """Whether the record has no source yet and still grants a permission."""
        with self._lock:
            _store, snap = self._ensure_loaded()
            record = self._record_from_snapshot(snap, plugin_id)
            if not record or PluginSource.from_dict(record.get("source")) is not None:
                return False
            permissions = record.get("permissions") or {}
            return any(
                isinstance(entry, dict) and entry.get("state") == STATE_GRANTED
                for entry in permissions.values()
            )

    @staticmethod
    def _apply_source(record: dict, current: PluginSource | None) -> bool:
        if current is None:
            return False
        known = PluginSource.from_dict(record.get("source"))
        if known == current:
            return False
        now = _now()
        if known is not None:
            if _had_decisions(record):
                _mark_reset(record, now)
            _drop_for_source_change(record)
            record["source_changed_at"] = now
        record["source"] = current.to_dict()
        record["updated_at"] = now
        return True

    def decide(
        self,
        plugin_id: str,
        permission_id: object,
        state: str,
        *,
        condition: str = CONDITION_IN_USE,
        source: PluginSource | None = None,
    ) -> dict:
        """Record a user decision for one permission."""
        if not plugin_id:
            raise ValueError("plugin_id is required")
        known_id = normalize_permission(permission_id)
        if known_id is None:
            raise ValueError(f"Unknown permission: {permission_id!r}")
        permission_id = known_id
        if state not in STATES:
            raise ValueError(f"Unsupported permission state: {state!r}")
        if condition not in CONDITIONS:
            raise ValueError(f"Unsupported permission condition: {condition!r}")
        with self._lock:
            store, _snap = self._ensure_loaded()

            def _apply(draft: dict[str, Any]) -> dict[str, Any]:
                record = self._record_from_snapshot(draft, plugin_id)
                if record is None:
                    record = {
                        "source": source.to_dict() if source is not None else None,
                        "permissions": {},
                    }
                else:
                    self._apply_source(record, source)
                now = _now()
                record.pop(GRANTS_RESET, None)
                was_granted = _is_granted(record, permission_id)
                record.setdefault("permissions", {})[permission_id] = {
                    "state": state,
                    "condition": condition,
                    "scope": SCOPE_ALL,
                    "decided_at": now,
                }
                if state == STATE_GRANTED:
                    _supersede_legacy_denial(record)
                else:
                    _restore_legacy_denial(record, was_granted)
                record["updated_at"] = now
                self._write_record_into_draft(draft, plugin_id, record)
                return record

            result = self._mutate_store(
                store, _apply, changed_ids=frozenset({plugin_id})
            )
            return copy.deepcopy(result)

    def clear(
        self,
        plugin_id: str,
        permission_id: object,
        *,
        source: PluginSource | None = None,
        answer: bool = False,
    ) -> dict:
        """Return one permission to undecided."""
        known_id = normalize_permission(permission_id)
        if known_id is None and not (isinstance(permission_id, str) and permission_id):
            raise ValueError(f"Unknown permission: {permission_id!r}")
        if not plugin_id:
            raise ValueError("plugin_id is required")
        with self._lock:
            store, _snap = self._ensure_loaded()
            changed = False

            def _apply(draft: dict[str, Any]) -> dict[str, Any]:
                nonlocal changed
                record = self._record_from_snapshot(draft, plugin_id)
                if known_id is None:
                    if record is None or permission_id not in record.get("permissions", {}):
                        raise ValueError(f"Unknown permission: {permission_id!r}")
                if record is None and not (answer and known_id is not None):
                    return {}
                known = (
                    PluginSource.from_dict(record.get("source"))
                    if record is not None
                    else None
                )
                source_changes = source is not None and known != source
                if (
                    known_id is not None
                    and not source_changes
                    and not answer
                    and record is not None
                ):
                    entry = (record.get("permissions") or {}).get(known_id)
                    if isinstance(entry, dict) and entry.get("state") == STATE_UNDECIDED:
                        return record
                    if entry is None and not (
                        record.get(LEGACY_DENIED) and known_id in LEGACY_IDS
                    ):
                        return record
                rec = (
                    copy.deepcopy(record)
                    if record is not None
                    else {
                        "source": source.to_dict() if source is not None else None,
                        "permissions": {},
                    }
                )
                self._apply_source(rec, source)
                now = _now()
                rec.pop(GRANTS_RESET, None)
                was_granted = _is_granted(rec, known_id or permission_id)
                permissions = rec.setdefault("permissions", {})
                if known_id is None:
                    permissions.pop(permission_id, None)
                else:
                    permissions[known_id] = {
                        "state": STATE_UNDECIDED,
                        "scope": SCOPE_ALL,
                        "decided_at": now,
                    }
                _restore_legacy_denial(rec, was_granted)
                rec["updated_at"] = now
                self._write_record_into_draft(draft, plugin_id, rec)
                changed = True
                return rec

            result = self._mutate_store(
                store, _apply, skip_if_unchanged=True
            )
            if changed:
                _notify_change(frozenset({plugin_id}))
            return copy.deepcopy(result)

    def apply_legacy_decision(
        self,
        plugin_id: str,
        decision: str | None,
        capabilities: list[str] | tuple[str, ...] = (),
        *,
        newly_approved: list[str] | tuple[str, ...] | None = None,
        source: PluginSource | None = None,
    ) -> dict:
        """Record a decision made through the consent dialog."""
        if decision not in ("approved", "denied", None):
            raise ValueError(f"Unsupported consent decision: {decision!r}")
        approved: set[str] = set()
        asked: set[str] = set()
        if decision == "approved":
            if newly_approved is None:
                newly_approved = capabilities
            asked = {
                LEGACY_PERMISSION_NAMES[name]
                for name in newly_approved
                if name in LEGACY_PERMISSION_NAMES
            }
            for name in capabilities:
                permission_id = LEGACY_PERMISSION_NAMES.get(name)
                if permission_id is None:
                    logger.warning(
                        "legacy capability {!r} has no permission mapping; not recorded",
                        name,
                    )
                    continue
                approved.add(permission_id)
        with self._lock:
            store, _snap = self._ensure_loaded()
            changed = False

            def _apply(draft: dict[str, Any]) -> dict[str, Any]:
                nonlocal changed
                prior = self._record_from_snapshot(draft, plugin_id)
                if prior is None:
                    if decision is None:
                        return {}
                    record: dict[str, Any] = {
                        "source": source.to_dict() if source is not None else None,
                        "permissions": {},
                    }
                else:
                    record = copy.deepcopy(prior)
                    self._apply_source(record, source)
                now = _now()
                permissions = record.setdefault("permissions", {})
                for permission_id in [
                    key
                    for key, entry in permissions.items()
                    if entry.get("legacy_any")
                ]:
                    if permission_id not in approved:
                        del permissions[permission_id]
                for permission_id in sorted(approved & asked):
                    existing = permissions.get(permission_id)
                    if existing is not None and existing.get("state") != STATE_UNDECIDED:
                        continue
                    permissions[permission_id] = {
                        "state": STATE_GRANTED,
                        "condition": CONDITION_ANYTIME,
                        "legacy_any": True,
                        "scope": SCOPE_ALL,
                        "decided_at": now,
                    }
                for marker in _PLUGIN_MARKERS:
                    record.pop(marker, None)
                if decision is not None:
                    record.pop(GRANTS_RESET, None)
                if decision == "denied":
                    record[LEGACY_DENIED] = True
                    for permission_id in [
                        key
                        for key, entry in permissions.items()
                        if key in LEGACY_IDS
                        and isinstance(entry, dict)
                        and entry.get("state") == STATE_UNDECIDED
                    ]:
                        del permissions[permission_id]
                elif decision == "approved":
                    record[LEGACY_APPROVED] = True
                if prior is not None and record == prior:
                    return record
                record["updated_at"] = now
                if decision != "approved":
                    record[LEGACY_DECIDED_AT] = now
                changed = True
                self._write_record_into_draft(draft, plugin_id, record)
                return record

            result = self._mutate_store(store, _apply, skip_if_unchanged=True)
            if changed:
                _notify_change(frozenset({plugin_id}))
            return copy.deepcopy(result)

    def drop_grants(self, plugin_id: str) -> dict | None:
        """Drop what a source change drops, without changing the source."""
        with self._lock:
            store, _snap = self._ensure_loaded()
            changed = False

            def _apply(draft: dict[str, Any]) -> dict[str, Any] | None:
                nonlocal changed
                prior = self._record_from_snapshot(draft, plugin_id)
                if prior is None:
                    return None
                changed = reset_permissions_for_source_change_in_draft(draft, plugin_id)
                return prior

            result = self._mutate_store(store, _apply, skip_if_unchanged=True)
            if changed:
                _notify_change(frozenset({plugin_id}))
            return copy.deepcopy(result)

    def forget(self, plugin_id: str) -> dict | None:
        """Drop every grant of ``plugin_id``; returns the removed record."""
        with self._lock:
            store, _snap = self._ensure_loaded()

            def _apply(draft: dict[str, Any]) -> dict[str, Any] | None:
                removed = self._record_from_snapshot(draft, plugin_id)
                if removed is None:
                    return None
                forget_permissions_in_draft(draft, plugin_id)
                return removed

            removed = self._mutate_store(store, _apply, skip_if_unchanged=True)
            if removed is not None:
                _notify_change(frozenset({plugin_id}))
            return copy.deepcopy(removed)

    def forget_many(
        self,
        plugin_ids: Iterable[str],
        *,
        should_forget: Callable[[str, dict], bool] | None = None,
    ) -> list[str]:
        """Drop the records of several plugins in one write."""
        with self._lock:
            store, snap = self._ensure_loaded()
            target_ids = sorted(set(plugin_ids))
            if not target_ids:
                return []
            # Skip disk/store mutation completely when the freshly synced snapshot
            # already shows nothing to drop.
            would_drop = False
            for plugin_id in target_ids:
                record = self._record_from_snapshot(snap, plugin_id)
                if record is None:
                    continue
                if should_forget is not None and not should_forget(plugin_id, record):
                    continue
                would_drop = True
                break
            if not would_drop:
                return []

            def _apply(draft: dict[str, Any]) -> list[str]:
                dropped: list[str] = []
                for plugin_id in target_ids:
                    record = self._record_from_snapshot(draft, plugin_id)
                    if record is None:
                        continue
                    if should_forget is not None and not should_forget(
                        plugin_id, record
                    ):
                        continue
                    self._write_record_into_draft(draft, plugin_id, None)
                    dropped.append(plugin_id)
                return dropped

            dropped = self._mutate_store(store, _apply, skip_if_unchanged=True)
            if dropped:
                _notify_change(frozenset(dropped))
            return dropped

    def restore(self, plugin_id: str, record: dict | None) -> None:
        """Put back an earlier record (rollback only); ``None`` removes it."""
        with self._lock:
            store, _snap = self._ensure_loaded()
            target = copy.deepcopy(record) if record else None
            changed = False

            def _apply(draft: dict[str, Any]) -> None:
                nonlocal changed
                current = self._record_from_snapshot(draft, plugin_id)
                if current == target:
                    return
                self._write_record_into_draft(
                    draft, plugin_id, copy.deepcopy(target)
                )
                changed = True

            self._mutate_store(store, _apply, skip_if_unchanged=True)
            if changed:
                _notify_change(frozenset({plugin_id}))


def reset_permissions_for_source_change_in_draft(
    draft: dict[str, Any], plugin_id: str
) -> bool:
    """Drop a plugin's grants for a source change inside a ``HostStateStore`` draft.

    Preserves ``KEPT_ON_SOURCE_CHANGE`` markers; removes the record when no kept
    markers or reset metadata remain. Returns True iff ``draft`` changed.
    """
    prior = PluginPermissionStore._record_from_snapshot(draft, plugin_id)
    if prior is None:
        return False
    record = copy.deepcopy(prior)
    now = _now()
    if _had_decisions(record):
        _mark_reset(record, now)
        record["source_changed_at"] = now
    _drop_for_source_change(record)
    if not any(record.get(marker) for marker in KEPT_ON_SOURCE_CHANGE):
        if not record.get(GRANTS_RESET):
            PluginPermissionStore._write_record_into_draft(draft, plugin_id, None)
            return True
        record["source"] = None
    if record == prior:
        return False
    record["updated_at"] = now
    PluginPermissionStore._write_record_into_draft(draft, plugin_id, record)
    return True


def forget_permissions_in_draft(draft: dict[str, Any], plugin_id: str) -> bool:
    """Drop every permission record for ``plugin_id`` inside a ``HostStateStore`` draft.

    Returns True iff ``draft`` changed.
    """
    if PluginPermissionStore._record_from_snapshot(draft, plugin_id) is None:
        return False
    PluginPermissionStore._write_record_into_draft(draft, plugin_id, None)
    return True
