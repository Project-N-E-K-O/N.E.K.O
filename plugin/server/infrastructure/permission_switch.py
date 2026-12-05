"""The host-config source of the plugin permission master switch.

Backed by :class:`HostStateStore` (``plugin_host_state.json``) under top-level
``permission_switch``::

    {"checks_disabled": false, "updated_at": "<iso>"}

The host loads the value once at startup (``load``) and caches it; a write
updates the cache only after it is durably persisted. Permission checks only
read the cache: a load that is still missing or due for a retry after a failure
runs on a background thread, never on the caller's (often the event loop). When
a load changes the effective value, running plugins get their states again.

A missing file means checks are on (``False``); so does a file that cannot be
read or a store in ``corrupt_locked`` mode (uniform fail-closed: the switch
only ever turns checks off, and ``set_disabled`` refuses to overwrite a
``corrupt_locked`` file).
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from plugin.logging_config import get_logger
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.host_state_store import (
    HOST_STATE_FILENAME,
    HostStateStore,
    get_host_state_store,
)
from plugin.server.infrastructure.legacy_host_state_import import ensure_imported_or_load

logger = get_logger("server.infrastructure.permission_switch")

FILENAME = HOST_STATE_FILENAME
LEGACY_FILENAME = "plugin_permission_switch.json"
SCHEMA_VERSION = 1
WRITE_FAILED = "PLUGIN_PERMISSION_SWITCH_WRITE_FAILED"
# After a failed read the file is tried again no sooner than this.
RETRY_SECONDS = 30.0


def _start_thread(target) -> None:
    threading.Thread(target=target, name="permission-switch-load", daemon=True).start()


def _push_states() -> None:
    from plugin.server.application.plugins.permission_push import permission_push_service

    permission_push_service.notify(None)


def _ensure_store_loaded(store: HostStateStore, config_dir: Path | None) -> None:
    if not store.path.exists():
        kwargs: dict[str, Any] = {"data_root": config_dir, "config_dir": config_dir} if config_dir else {}
        ensure_imported_or_load(store, **kwargs)
    else:
        store.refresh_if_changed()


class PermissionSwitchStore:
    def __init__(
        self,
        manager=None,
        *,
        clock=time.monotonic,
        spawn=_start_thread,
        on_change=_push_states,
        host_state_store: HostStateStore | None = None,
    ) -> None:
        if host_state_store is None and isinstance(manager, HostStateStore):
            host_state_store, manager = manager, None
        self._manager_override = manager
        self._host_state_store_override = host_state_store
        self._owned_store: HostStateStore | None = None
        self._owned_store_path: Path | None = None
        self._clock = clock
        self._spawn = spawn
        self._on_change = on_change
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._value: bool | None = None
        self._cache_key: tuple[Path, int] | None = None
        self._failed_at: float | None = None
        self._effective = False
        self._generation = 0
        self._loading = False

    def _resolve_store(self) -> tuple[HostStateStore, Path | None]:
        if self._host_state_store_override is not None:
            return self._host_state_store_override, None
        if self._manager_override is not None:
            path = Path(self._manager_override.get_runtime_config_path(HOST_STATE_FILENAME))
            config_dir = path.parent
            if self._owned_store is None or self._owned_store_path != path:
                cm = self._manager_override if hasattr(self._manager_override, "assert_json_config_writable") else None
                self._owned_store = HostStateStore(path=path, config_manager=cm)
                self._owned_store_path = path
            return self._owned_store, config_dir
        return get_host_state_store(), None

    def _spawn_load_if_due(self, *, reset_cache: bool) -> bool:
        with self._lock:
            if reset_cache and self._cache_key is not None:
                self._value = self._cache_key = self._failed_at = None
            elif not reset_cache:
                self._value = self._cache_key = None
            due = not self._loading and (
                self._failed_at is None or self._clock() - self._failed_at >= RETRY_SECONDS
            )
            if due:
                self._loading = True
        if due:
            try:
                self._spawn(self._load_claimed)
            except Exception:
                with self._lock:
                    self._loading = False
        with self._lock:
            return bool(self._value)

    def disabled(self) -> bool:
        """Whether checks are switched off. Never touches disk on the caller thread."""
        store, _ = self._resolve_store()
        store_path = store.path
        loaded_path, loaded_rev, corrupt_locked = store.loaded_cache_state()
        if corrupt_locked:
            return self._spawn_load_if_due(reset_cache=False)

        if loaded_path == store_path and loaded_rev is not None:
            with self._lock:
                if self._value is not None and self._cache_key is not None:
                    if self._cache_key[0] == store_path and loaded_rev <= self._cache_key[1]:
                        return self._value
            fresh_value = store.is_permission_checks_disabled()
            with self._lock:
                self._value = fresh_value
                self._cache_key = (store_path, loaded_rev)
                self._failed_at = None
                self._effective = fresh_value
                return self._value

        return self._spawn_load_if_due(reset_cache=True)

    def load(self) -> bool:
        """Read the setting now (host startup); returns the effective value."""
        with self._lock:
            if self._loading:
                return self._value if self._value is not None else False
            self._loading = True
        return self._load_claimed()

    def _load_claimed(self) -> bool:
        with self._lock:
            generation, failed_before = self._generation, self._failed_at
        value: bool | None = None
        cache_key: tuple[Path, int] | None = None
        problem: str | None = None
        try:
            store, config_dir = self._resolve_store()
            _ensure_store_loaded(store, config_dir)
            if store.corrupt_locked:
                problem = store.corrupt_error.code if store.corrupt_error is not None else "corrupt_locked"
            else:
                value = store.is_permission_checks_disabled()
                loaded_path, loaded_rev, is_corrupt = store.loaded_cache_state()
                if not is_corrupt and loaded_path is not None and loaded_rev is not None:
                    cache_key = (loaded_path, loaded_rev)
        except Exception as exc:
            problem = type(exc).__name__

        with self._lock:
            self._loading = False
            if self._generation != generation:
                return self._value if self._value is not None else False
            if value is None:
                self._value, self._cache_key, self._failed_at = None, None, self._clock()
                result = False
            else:
                self._value, self._cache_key, self._failed_at = value, cache_key, None
                result = value
            changed, self._effective = result != self._effective, result
        if problem is not None and failed_before is None:
            logger.error("permission master switch setting could not be read, checks stay on: error={}", problem)
        elif value is not None and failed_before is not None:
            logger.info("permission master switch setting can be read again")
        if changed:
            try:
                self._on_change()
            except Exception as exc:
                logger.warning("permission master switch change not pushed: error={}", type(exc).__name__)
        return result

    def set_disabled(self, disabled: bool) -> None:
        """Persist the master switch setting into ``plugin_host_state.json``."""
        if not isinstance(disabled, bool):
            raise ValueError("disabled must be a bool")
        with self._write_lock:
            try:
                store, config_dir = self._resolve_store()
                if not store.path.exists():
                    _ensure_store_loaded(store, config_dir)

                def _apply(draft: dict[str, Any]) -> None:
                    draft["permission_switch"] = {
                        "checks_disabled": disabled,
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }

                store.mutate(_apply)
            except ServerDomainError as exc:
                logger.error("permission master switch setting could not be saved: code={}", exc.code)
                details: dict[str, Any] = {
                    "file": HOST_STATE_FILENAME,
                    "retryable": bool(exc.details.get("retryable", True)),
                }
                if exc.details.get("corrupt_locked"):
                    details["corrupt_locked"] = True
                raise ServerDomainError(
                    WRITE_FAILED, "The permission master switch could not be saved", 503, details=details
                ) from exc
            except Exception as exc:
                logger.error("permission master switch setting could not be saved: error={}", type(exc).__name__)
                raise ServerDomainError(
                    WRITE_FAILED,
                    "The permission master switch could not be saved",
                    503,
                    details={"file": HOST_STATE_FILENAME, "retryable": True},
                ) from exc
            loaded_path, loaded_rev, is_corrupt = store.loaded_cache_state()
            new_key = (loaded_path, loaded_rev) if not is_corrupt and loaded_path is not None and loaded_rev is not None else None
            with self._lock:
                self._generation += 1
                self._value, self._cache_key, self._failed_at, self._effective = disabled, new_key, None, disabled


switch_store = PermissionSwitchStore()
