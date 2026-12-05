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
        if isinstance(fail, BaseException):
            raise fail
        if isinstance(fail, dict):
            if filename in fail:
                raise fail[filename]
            if LEGACY_FILENAME in fail:
                raise fail[LEGACY_FILENAME]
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
        self._manager_override = manager
        self._host_state_store_override = host_state_store
        self._owned_store: HostStateStore | None = None
        self._owned_store_path: Path | None = None
        self._clock = clock
        self._spawn = spawn
        self._on_change = on_change
        # Guards the cached state only; no disk access is made while it is
        # held, so readers on the event loop never wait on the disk.
        self._lock = threading.Lock()
        # Serializes writes (and the disk access of a write).
        self._write_lock = threading.Lock()
        self._value: bool | None = None
        self._cache_key: tuple[Path, int] | None = None
        self._failed_at: float | None = None
        # What callers were told last (False until a value is known).
        self._effective = False
        # Bumped by every write, so a load that started earlier cannot
        # overwrite the newer value.
        self._generation = 0
        self._loading = False

    def _resolve_store(self) -> tuple[HostStateStore, Path | None]:
        if self._host_state_store_override is not None:
            return self._host_state_store_override, None
        if self._manager_override is not None:
            path = Path(self._manager_override.get_runtime_config_path(HOST_STATE_FILENAME))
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

    def disabled(self) -> bool:
        """Whether the host config switches the checks off. Never raises and
        never touches the disk: an unknown value counts as off (checks on)
        while it is loaded in the background."""
        store, _ = self._resolve_store()
        store_path = store.path
        loaded_path, loaded_rev, corrupt_locked = store.loaded_cache_state()
        if corrupt_locked:
            with self._lock:
                self._value = None
                self._cache_key = None
                due = not self._loading and (
                    self._failed_at is None
                    or self._clock() - self._failed_at >= RETRY_SECONDS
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

        in_memory_fresh = (
            loaded_path == store_path
            and loaded_rev is not None
        )
        if in_memory_fresh:
            assert loaded_rev is not None
            current_key = (store_path, loaded_rev)
            with self._lock:
                if self._value is not None and self._cache_key is not None:
                    cached_path, cached_rev = self._cache_key
                    if cached_path == store_path and loaded_rev <= cached_rev:
                        return self._value
            # HostStateStore holds a newer valid snapshot in memory (O(1) read,
            # zero disk I/O); sync our cached value with its current state_rev.
            fresh_value = store.is_permission_checks_disabled()
            with self._lock:
                self._value = fresh_value
                self._cache_key = current_key
                self._failed_at = None
                self._effective = fresh_value
                return self._value

        with self._lock:
            if self._cache_key is not None:
                # Store cache was reset or its path changed: invalidate stale cache.
                self._value = None
                self._cache_key = None
                self._failed_at = None
            due = not self._loading and (
                self._failed_at is None
                or self._clock() - self._failed_at >= RETRY_SECONDS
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
            # Set already when the load ran inline (tests inject that).
            return bool(self._value)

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
            if not store.path.exists():
                kwargs: dict[str, Any] = {}
                if config_dir is not None:
                    kwargs["data_root"] = config_dir
                    kwargs["config_dir"] = config_dir
                ensure_imported_or_load(store, **kwargs)
            else:
                store.refresh_if_changed()
            if store.corrupt_locked:
                err = store.corrupt_error
                problem = err.code if err is not None else "corrupt_locked"
            else:
                value = store.is_permission_checks_disabled()
                loaded_path, loaded_rev, is_corrupt = store.loaded_cache_state()
                if not is_corrupt and loaded_path is not None and loaded_rev is not None:
                    cache_key = (loaded_path, loaded_rev)
        except Exception as exc:
            problem = type(exc).__name__

        changed = False
        with self._lock:
            self._loading = False
            if self._generation != generation:
                return self._value if self._value is not None else False
            if value is None:
                # Unreadable / corrupt_locked means checks on, also over an earlier value.
                self._value, self._cache_key, self._failed_at = None, None, self._clock()
                result = False
            else:
                self._value, self._cache_key, self._failed_at = value, cache_key, None
                result = value
            changed, self._effective = result != self._effective, result
        if problem is not None and failed_before is None:
            logger.error(
                "permission master switch setting could not be read, checks stay on: error={}",
                problem,
            )
        elif value is not None and failed_before is not None:
            logger.info("permission master switch setting can be read again")
        if changed:
            try:
                self._on_change()
            except Exception as exc:
                logger.warning(
                    "permission master switch change not pushed: error={}",
                    type(exc).__name__,
                )
        return result

    def set_disabled(self, disabled: bool) -> None:
        """Write the setting into ``plugin_host_state.json``; raises
        ``ServerDomainError`` (503) when it cannot be saved, leaving the
        effective value unchanged. The caller pushes the new states."""
        if not isinstance(disabled, bool):
            raise ValueError("disabled must be a bool")
        with self._write_lock:
            try:
                store, config_dir = self._resolve_store()
                if not store.path.exists():
                    kwargs: dict[str, Any] = {}
                    if config_dir is not None:
                        kwargs["data_root"] = config_dir
                        kwargs["config_dir"] = config_dir
                    ensure_imported_or_load(store, **kwargs)

                def _apply(draft: dict[str, Any]) -> None:
                    draft["permission_switch"] = {
                        "checks_disabled": disabled,
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }

                store.mutate(_apply)
            except ServerDomainError as exc:
                logger.error(
                    "permission master switch setting could not be saved: code={}",
                    exc.code,
                )
                details: dict[str, Any] = {
                    "file": HOST_STATE_FILENAME,
                    "retryable": bool(exc.details.get("retryable", True)),
                }
                if exc.details.get("corrupt_locked"):
                    details["corrupt_locked"] = True
                raise ServerDomainError(
                    WRITE_FAILED,
                    "The permission master switch could not be saved",
                    503,
                    details=details,
                ) from exc
            except Exception as exc:
                logger.error(
                    "permission master switch setting could not be saved: error={}",
                    type(exc).__name__,
                )
                raise ServerDomainError(
                    WRITE_FAILED,
                    "The permission master switch could not be saved",
                    503,
                    details={"file": HOST_STATE_FILENAME, "retryable": True},
                ) from exc
            loaded_path, loaded_rev, is_corrupt = store.loaded_cache_state()
            new_key = (
                (loaded_path, loaded_rev)
                if not is_corrupt and loaded_path is not None and loaded_rev is not None
                else None
            )
            with self._lock:
                self._generation += 1
                self._value, self._cache_key, self._failed_at, self._effective = (
                    disabled,
                    new_key,
                    None,
                    disabled,
                )


switch_store = PermissionSwitchStore()
