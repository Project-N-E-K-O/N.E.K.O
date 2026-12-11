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

"""Unified local control-plane store (``plugin_host_state.json``).

Consolidates machine-local plugin host state into a single atomic JSON file
with ``schema_version = 1``:

* Permission master switch (``permission_switch``)
* Top-level install provenance records (``installs``, keyed by ``<root_id>:<rel_code_path>``)
* Per-plugin runtime overrides/autostart gate, and permission grants (``plugins``)
* Shared vendor environment references (``vendor_refs``)
* Deferred garbage collection queue (``pending_gc``)
* Legacy layout migration ledger IDs (``legacy_layout_migrated_ids``)

Key architectural invariants:

1. **Zero absolute paths inside the document**: ``rel_code_path``,
   ``rel_vendor_path``, and ``pending_gc[].rel_path`` must be relative paths
   with no drive/UNC prefix and no ``..`` traversal segments.
2. **O(1) zero-I/O hot reads**: Once loaded, reads serve from the in-memory
   snapshot without touching the disk. ``refresh_if_changed()`` uses the
   file signature ``(st_mtime_ns, st_size, st_ino)`` to reload only when the
   file on disk actually changed.
3. **Atomic mutations with write fence**: ``mutate(fn)`` acquires an
   ``RLock``, refreshes from disk, checks ``assert_cloudsave_writable`` via
   ``ConfigManager`` when available, clones state, runs ``fn(draft)``,
   validates the draft (including relative paths), bumps ``state_rev``,
   atomically writes via exclusive temp file + ``fsync`` + ``os.replace`` +
   parent-dir ``fsync``, and rolls back in-memory state on any error.
4. **Uniform fail-closed ``corrupt_locked``**: If ``plugin_host_state.json``
   (or a security/runtime legacy file during initial import) is unreadable,
   corrupt JSON, invalid schema, or has ``schema_version > 1``, the store
   enters ``corrupt_locked`` mode:
   - refuses all ``mutate()`` overwrites;
   - forces ``checks_disabled = False``;
   - forces ``autostart_approved = False`` for every plugin;
   - raises a structured ``ServerDomainError`` (with
     ``details={"file": "plugin_host_state.json", ...}``) on permission
     lookups and mutations.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, TypeVar

from plugin.logging_config import get_logger
from plugin.server.domain.errors import ServerDomainError
from utils.file_utils import (
    _create_exclusive_temp_file,
    _sync_replaced_file,
    atomic_write_json,
    publish_without_replacing,
    read_json_tolerating_replace,
)
from utils.plugin_host_state import (
    DEFAULT_EXEC_ROOT_SCOPE,
    ENV_HOST_STATE_PATH,
    ENV_INSTALL_LOCK_PATH,
    ENV_PLUGIN_CONFIG_ROOT,
    ENV_RUNTIME_POLICY_PATH,
    HOST_STATE_FILENAME,
    HOST_STATE_SCHEMA_VERSION,
    LEGAL_AUTOSTART_GATES,
    RUNTIME_POLICY_SCHEMA_VERSION,
    InvalidHostStateSchemaError as _InvalidHostStateSchemaError,
    UnsupportedHostStateSchemaError as _UnsupportedSchemaVersionError,
    comparable_path_identity as _comparable_path_identity,
    compute_exec_root_scope,
    effective_exec_root_scope,
    find_install_by_rel_path_in_doc,
    forget_runtime_policy_plugin_in_draft,
    get_install_record_in_doc,
    is_strict_int as _is_strict_int,
    iter_installs_in_doc,
    make_default_permissions_entry,
    make_default_plugin_entry,
    make_default_runtime_entry,
    make_empty_host_state,
    make_install_key,
    normalize_rel_key,
    resolve_env_host_state_override,
    resolve_host_state_location_for_root,
    resolve_storage_policy_path,
    validate_host_state_document,
    validate_relative_path,
    validate_runtime_policy_section,
)

logger = get_logger("server.infrastructure.host_state_store")

# Stable error codes for control-plane failures.
HOST_STATE_READ_FAILED = "PLUGIN_HOST_STATE_READ_FAILED"
HOST_STATE_CORRUPT = "PLUGIN_HOST_STATE_CORRUPT"
HOST_STATE_UNSUPPORTED_VERSION = "PLUGIN_HOST_STATE_UNSUPPORTED_VERSION"
HOST_STATE_WRITE_FAILED = "PLUGIN_HOST_STATE_WRITE_FAILED"
HOST_STATE_READ_ERROR_CODES = frozenset(
    {HOST_STATE_READ_FAILED, HOST_STATE_CORRUPT, HOST_STATE_UNSUPPORTED_VERSION}
)

T = TypeVar("T")


# ---------------------------------------------------------------------------
# Canonical scope & location resolution (shared with utils.plugin_host_state)
# ---------------------------------------------------------------------------


def resolve_host_state_location(*, state_root: Path | None = None) -> tuple[Path, str]:
    """Resolve ``(host_state_path, exec_root_scope)``.

    Resolution priority:

    1. ``NEKO_PLUGIN_HOST_STATE_PATH`` (explicit override).
    2. ``NEKO_PLUGIN_RUNTIME_POLICY_PATH`` (legacy explicit host-state override
       shared with runtime policy and uninstall transactions).
    3. ``NEKO_PLUGIN_INSTALL_LOCK_PATH`` (compatibility sibling override):
       when set without ``NEKO_PLUGIN_HOST_STATE_PATH`` /
       ``NEKO_PLUGIN_RUNTIME_POLICY_PATH``, places the host state beside the
       overridden lock file (``plugin_host_state.json`` for
       ``plugins.lock.json``, or ``plugin_host_state.<16hex>.json`` keyed by
       the custom lock path to prevent collisions in shared temp directories).
    4. ``<state_root.parent>/plugin_host_state.<16hex_scope>.json`` when an
       explicit ``PLUGIN_CONFIG_ROOT`` differs from the default user plugin
       execution root (``<state_root.parent>/.neko-plugin-installations/plugins``).
    5. ``<state_root.parent>/plugin_host_state.json`` (default).
    """
    default_exec_root: Path | None = None
    if state_root is not None and os.environ.get(ENV_PLUGIN_CONFIG_ROOT, "").strip():
        try:
            default_exec_root = (
                Path(state_root).expanduser().resolve().parent
                / ".neko-plugin-installations"
                / "plugins"
            )
        except (OSError, RuntimeError):
            default_exec_root = None
    env_override = resolve_env_host_state_override(default_exec_root=default_exec_root)
    if env_override is not None:
        return env_override

    if state_root is None:
        from plugin.settings import get_plugin_state_root

        resolved_state_root = get_plugin_state_root()
    else:
        resolved_state_root = Path(state_root).expanduser().resolve()

    data_root = resolved_state_root.parent.resolve()
    loc = resolve_host_state_location_for_root(data_root, honor_env_overrides=True)
    return loc.host_state_path.resolve(), loc.exec_root_scope


def resolve_host_state_path(*, state_root: Path | None = None) -> Path:
    """Resolve the absolute filesystem path of ``plugin_host_state.json``."""
    path, _scope = resolve_host_state_location(state_root=state_root)
    return path


# ---------------------------------------------------------------------------
# Structured error builders
# ---------------------------------------------------------------------------


def build_host_state_error(
    code: str,
    message: str,
    status_code: int,
    *,
    retryable: bool,
    extra_details: dict[str, Any] | None = None,
) -> ServerDomainError:
    details: dict[str, Any] = {
        "file": HOST_STATE_FILENAME,
        "corrupt_locked": True,
        "retryable": retryable,
    }
    if extra_details:
        details.update(extra_details)
    # Keep "file" pinned to plugin_host_state.json for uniform caller handling.
    details["file"] = HOST_STATE_FILENAME
    return ServerDomainError(code=code, message=message, status_code=status_code, details=details)


def _error_from_load_exception(exc: Exception) -> ServerDomainError:
    if isinstance(exc, _UnsupportedSchemaVersionError):
        return build_host_state_error(
            HOST_STATE_UNSUPPORTED_VERSION,
            "Plugin host state was saved by a newer version of N.E.K.O and cannot be read by this version",
            500,
            retryable=False,
            extra_details={
                "schema_version": exc.found,
                "supported_schema_version": exc.supported,
            },
        )
    if isinstance(exc, OSError):
        return build_host_state_error(
            HOST_STATE_READ_FAILED,
            "Plugin host state could not be read",
            503,
            retryable=True,
            extra_details={"reason": type(exc).__name__},
        )
    return build_host_state_error(
        HOST_STATE_CORRUPT,
        "Plugin host state is damaged and cannot be read",
        500,
        retryable=False,
        extra_details={"reason": str(exc) or type(exc).__name__},
    )


def _stat_signature(path: Path) -> tuple[int, int, int]:
    st = os.stat(path)
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _atomic_create_json_if_missing(path: Path, data: dict[str, Any]) -> bool:
    """Atomically write ``data`` to ``path`` ONLY if ``path`` does not already exist.

    Uses exclusive temp file creation + ``flush`` + ``os.fsync`` +
    ``publish_without_replacing`` + parent directory ``fsync``. Returns
    ``True`` if this call created ``path``, or ``False`` if another writer
    created ``path`` first.
    """
    content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = _create_exclusive_temp_file(path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as temp_file:
            temp_file.write(content)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        try:
            publish_without_replacing(temp_path, path)
        except FileExistsError:
            with suppress(OSError):
                os.remove(temp_path)
            return False
    except BaseException:
        with suppress(OSError):
            os.remove(temp_path)
        raise
    _sync_replaced_file(path, strict=False)
    return True


# ---------------------------------------------------------------------------
# HostStateStore & immutable read view
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _StoreView:
    path: Path | None
    scope: str | None
    snapshot: dict[str, Any] | None
    state_rev: int | None
    epoch: int
    corrupt_locked: bool
    corrupt_error: ServerDomainError | None
    checks_disabled: bool
    autostart_pending: frozenset[str]
    legacy_import_meta: tuple[str | None, dict[str, Any] | None]


def _empty_store_view(epoch: int = 0) -> _StoreView:
    return _StoreView(
        path=None,
        scope=None,
        snapshot=None,
        state_rev=None,
        epoch=epoch,
        corrupt_locked=False,
        corrupt_error=None,
        checks_disabled=False,
        autostart_pending=frozenset(),
        legacy_import_meta=(None, None),
    )


def _build_store_view(
    path: Path,
    scope: str,
    snapshot: dict[str, Any],
    epoch: int,
) -> _StoreView:
    plugins = snapshot.get("plugins")
    pending_ids: list[str] = []
    if isinstance(plugins, Mapping):
        for plugin_id, entry in plugins.items():
            if not isinstance(plugin_id, str) or not isinstance(entry, Mapping):
                continue
            runtime = entry.get("runtime")
            if isinstance(runtime, Mapping) and runtime.get("autostart_gate") == "pending":
                pending_ids.append(plugin_id)
    raw_imported_at = snapshot.get("imported_at")
    imported_at = (
        raw_imported_at
        if raw_imported_at is None or isinstance(raw_imported_at, str)
        else str(raw_imported_at)
    )
    raw_legacy_import = snapshot.get("legacy_import")
    legacy_meta = (
        copy.deepcopy(raw_legacy_import) if raw_legacy_import is not None else None
    )
    return _StoreView(
        path=path,
        scope=scope,
        snapshot=snapshot,
        state_rev=int(snapshot["state_rev"]),
        epoch=epoch,
        corrupt_locked=False,
        corrupt_error=None,
        checks_disabled=bool(snapshot["permission_switch"]["checks_disabled"]),
        autostart_pending=frozenset(pending_ids),
        legacy_import_meta=(imported_at, legacy_meta),
    )


class HostStateStore:
    """Atomic, cached, fail-closed store for ``plugin_host_state.json``."""

    def __init__(
        self,
        *,
        path: Path | None = None,
        state_root: Path | None = None,
        config_manager: Any = None,
        exec_root_scope: str | None = None,
    ) -> None:
        self._path_override = Path(path).expanduser().resolve() if path is not None else None
        self._state_root_override = (
            Path(state_root).expanduser().resolve() if state_root is not None else None
        )
        self._config_manager_override = config_manager
        self._exec_root_scope_override = exec_root_scope

        self._lock = threading.RLock()
        self._import_lock = threading.RLock()
        self._location_lock = threading.Lock()
        self._cached_location: tuple[tuple[Any, ...], Path, str] | None = None
        self._loaded_path: Path | None = None
        self._loaded_scope: str | None = None
        self._file_sig: tuple[int, int, int] | None = None
        self._snapshot: dict[str, Any] | None = None
        self._snapshot_epoch: int = 0
        self._corrupt_locked: bool = False
        self._corrupt_from_legacy_import: bool = False
        self._corrupt_error: ServerDomainError | None = None
        self._importing_legacy: bool = False
        self._untracked_generation_reclaim_pending: bool = False
        self._view: _StoreView = _empty_store_view(0)

    @staticmethod
    def normalize_rel_key(rel_code_path: Any) -> str:
        """Normalize a relative install path for cross-platform key comparison."""
        return normalize_rel_key(rel_code_path)

    # ------------------------------------------------------------------
    # Location & write fence helpers
    # ------------------------------------------------------------------

    def _location_cache_key(self) -> tuple[Any, ...]:
        env_key = (
            os.environ.get(ENV_HOST_STATE_PATH, "").strip(),
            os.environ.get(ENV_RUNTIME_POLICY_PATH, "").strip(),
            os.environ.get(ENV_INSTALL_LOCK_PATH, "").strip(),
            os.environ.get(ENV_PLUGIN_CONFIG_ROOT, "").strip(),
            os.environ.get("NEKO_STORAGE_SELECTED_ROOT", "").strip(),
            os.environ.get("NEKO_STORAGE_ANCHOR_ROOT", "").strip(),
        )
        policy_sig: tuple[int, int, int] | None = None
        settings_getter = None
        has_explicit_state_path = bool(env_key[0] or env_key[1] or env_key[2])
        needs_dynamic_root = (
            self._path_override is None
            and self._state_root_override is None
            and not env_key[4]
            and (
                not has_explicit_state_path
                or (bool(env_key[3]) and self._exec_root_scope_override is None)
            )
        )
        if needs_dynamic_root:
            if not has_explicit_state_path:
                settings_mod = sys.modules.get("plugin.settings")
                settings_getter = (
                    getattr(settings_mod, "get_plugin_state_root", None)
                    if settings_mod is not None
                    else None
                )
            policy_path = resolve_storage_policy_path()
            try:
                st = os.stat(policy_path)
                policy_sig = (st.st_mtime_ns, st.st_size, st.st_ino)
            except OSError:
                policy_sig = None
        return (
            self._path_override,
            self._state_root_override,
            self._exec_root_scope_override,
            env_key,
            policy_sig,
            settings_getter,
        )

    def _resolve_location(self) -> tuple[Path, str]:
        key = self._location_cache_key()
        with self._location_lock:
            cached = self._cached_location
            if cached is not None and cached[0] == key:
                return cached[1], cached[2]
            if self._path_override is not None:
                scope = self._exec_root_scope_override
                if scope is None:
                    exec_root = os.environ.get(ENV_PLUGIN_CONFIG_ROOT, "").strip()
                    default_exec_root = (
                        self._path_override.parent / ".neko-plugin-installations" / "plugins"
                    ).resolve(strict=False)
                    scope = effective_exec_root_scope(
                        exec_root, default_exec_root=default_exec_root
                    )
                path, resolved_scope = self._path_override, scope
            else:
                path, resolved_scope = resolve_host_state_location(
                    state_root=self._state_root_override
                )
                if self._exec_root_scope_override is not None:
                    resolved_scope = self._exec_root_scope_override
            self._cached_location = (key, path, resolved_scope)
            return path, resolved_scope

    @property
    def path(self) -> Path:
        resolved, _scope = self._resolve_location()
        return resolved

    @property
    def exec_root_scope(self) -> str:
        _resolved, scope = self._resolve_location()
        return scope

    @property
    def corrupt_locked(self) -> bool:
        return self._view.corrupt_locked

    @property
    def corrupt_error(self) -> ServerDomainError | None:
        return self._view.corrupt_error

    @property
    def state_rev(self) -> int:
        view = self._get_loaded_view()
        if view.corrupt_locked or view.state_rev is None:
            return 0
        return view.state_rev

    @property
    def snapshot_epoch(self) -> int:
        """Monotonic in-memory epoch incremented whenever the cached snapshot changes."""
        return self._view.epoch

    def mark_untracked_generation_reclaim_pending(self) -> None:
        """Mark that startup should reclaim untracked ``.g`` generations."""
        with self._lock:
            self._untracked_generation_reclaim_pending = True

    def consume_untracked_generation_reclaim_pending(self) -> bool:
        """Return and clear the pending untracked-generation reclaim flag."""
        with self._lock:
            pending = self._untracked_generation_reclaim_pending
            self._untracked_generation_reclaim_pending = False
            return pending

    def loaded_cache_state(self) -> tuple[Path | None, int | None, bool]:
        """Return ``(loaded_path, cached_state_rev, corrupt_locked)`` without disk I/O."""
        view = self._view
        return view.path, view.state_rev, view.corrupt_locked

    def loaded_switch_state(self) -> tuple[Path | None, int | None, int, bool, bool]:
        """Return ``(loaded_path, state_rev, snapshot_epoch, corrupt_locked, checks_disabled)`` atomically."""
        view = self._view
        return (
            view.path,
            view.state_rev,
            view.epoch,
            view.corrupt_locked,
            view.checks_disabled,
        )

    def _resolve_config_manager(self) -> Any:
        if self._config_manager_override is not None:
            return self._config_manager_override
        try:
            from utils.config_manager import get_config_manager
        except Exception:
            return None
        try:
            return get_config_manager(migrate=False)
        except TypeError:
            return get_config_manager()
        except Exception:
            return None

    def _assert_writable(self, target_name: str = HOST_STATE_FILENAME) -> None:
        """Run ``assert_cloudsave_writable`` via ``ConfigManager`` when available.

        Honors both ``ConfigManager.assert_json_config_writable`` and test
        monkeypatches on ``utils.cloudsave_runtime.assert_cloudsave_writable``
        or ``utils.config_manager.get_config_manager``.
        """
        manager = self._resolve_config_manager()
        if manager is None:
            return
        assert_method = getattr(manager, "assert_json_config_writable", None)
        if callable(assert_method):
            assert_method(target_name)
            return
        if callable(getattr(manager, "load_root_state", None)):
            from utils.cloudsave_runtime import assert_cloudsave_writable

            assert_cloudsave_writable(manager, operation="save", target=target_name)

    # ------------------------------------------------------------------
    # Loading & cache invalidation
    # ------------------------------------------------------------------

    def enter_corrupt_locked(
        self,
        error: ServerDomainError,
        *,
        from_legacy_import: bool = False,
        file_sig: tuple[int, int, int] | None = None,
    ) -> None:
        """Place the store into uniform fail-closed ``corrupt_locked`` mode."""
        with self._lock:
            path, scope = self._resolve_location()
            self._loaded_path = path
            self._loaded_scope = scope
            self._file_sig = file_sig
            self._snapshot = None
            self._snapshot_epoch += 1
            self._corrupt_locked = True
            self._corrupt_from_legacy_import = from_legacy_import
            self._corrupt_error = error
            self._view = _StoreView(
                path=path,
                scope=scope,
                snapshot=None,
                state_rev=None,
                epoch=self._snapshot_epoch,
                corrupt_locked=True,
                corrupt_error=error,
                checks_disabled=False,
                autostart_pending=frozenset(),
                legacy_import_meta=(None, None),
            )

    def reset_cache(self) -> None:
        """Clear in-memory snapshot and ``corrupt_locked`` state (for tests / reload)."""
        with self._lock:
            with self._location_lock:
                self._cached_location = None
            self._loaded_path = None
            self._loaded_scope = None
            self._file_sig = None
            self._snapshot = None
            self._snapshot_epoch += 1
            self._corrupt_locked = False
            self._corrupt_from_legacy_import = False
            self._corrupt_error = None
            self._untracked_generation_reclaim_pending = False
            self._view = _empty_store_view(self._snapshot_epoch)

    def _ensure_loaded_locked(self) -> None:
        if self._path_override is None and self._loaded_path is not None:
            path, _scope = self._resolve_location()
            if path != self._loaded_path:
                self.refresh_if_changed()
                return
        if self._snapshot is not None or self._corrupt_locked:
            return
        self.refresh_if_changed()

    def refresh_if_changed(
        self,
        *,
        force: bool = False,
        lock_deadline: float | None = None,
        lock_timeout_error: Callable[[], Exception] | None = None,
    ) -> bool:
        """Refresh the in-memory snapshot from disk when ``(mtime_ns, st_size, st_ino)`` changed.

        Returns ``True`` if the in-memory state was loaded or updated, ``False``
        if the cached signature matched and disk parsing was skipped. When
        ``lock_deadline`` (a ``time.monotonic()`` timestamp) is supplied, lock
        acquisition stops waiting once the deadline has passed (still allowing an
        immediate non-blocking acquire if the lock is uncontended) and raises
        ``lock_timeout_error()`` (or ``TimeoutError``) if contended; the deadline
        bounds only lock wait time, not work performed while holding the lock.
        """
        err_factory: Callable[[], Exception] = (
            lock_timeout_error
            if lock_timeout_error is not None
            else lambda: TimeoutError("timed out waiting for host state store lock")
        )
        with self._acquire_rlock(
            self._lock,
            deadline=lock_deadline,
            timeout_error_factory=err_factory,
        ):
            path, scope = self._resolve_location()
            path_changed = self._loaded_path is not None and self._loaded_path != path

            if path_changed:
                self._file_sig = None
                self._snapshot = None
                self._snapshot_epoch += 1
                self._corrupt_locked = False
                self._corrupt_from_legacy_import = False
                self._corrupt_error = None
                self._view = _empty_store_view(self._snapshot_epoch)

            try:
                sig = _stat_signature(path)
            except FileNotFoundError:
                if self._corrupt_locked and not force:
                    # Stay fail-closed once locked until a valid host state
                    # file appears or an explicit reset/force reload occurs.
                    return False
                if (
                    self._loaded_path == path
                    and self._file_sig is None
                    and self._snapshot is not None
                    and not force
                ):
                    return False
                self._loaded_path = path
                self._loaded_scope = scope
                self._file_sig = None
                empty_doc = make_empty_host_state(exec_root_scope=scope)
                self._snapshot = empty_doc
                self._snapshot_epoch += 1
                self._corrupt_locked = False
                self._corrupt_from_legacy_import = False
                self._corrupt_error = None
                self._view = _build_store_view(path, scope, empty_doc, self._snapshot_epoch)
                return True
            except OSError as exc:
                logger.error("host_state_store: failed to stat {}: {}", path, type(exc).__name__)
                self.enter_corrupt_locked(_error_from_load_exception(exc))
                return True

            if (
                not force
                and self._loaded_path == path
                and self._file_sig == sig
                and (self._snapshot is not None or self._corrupt_locked)
            ):
                return False

            epoch_before_read = self._snapshot_epoch
            try:
                raw = read_json_tolerating_replace(path)
                validated = validate_host_state_document(raw)
            except (OSError, ValueError, UnicodeError) as exc:
                if self._snapshot_epoch != epoch_before_read and self._loaded_path == path:
                    return False
                logger.error(
                    "host_state_store: entering corrupt_locked for {}: {}",
                    path.name,
                    type(exc).__name__,
                )
                error = _error_from_load_exception(exc)
                retryable = bool(error.details.get("retryable", False))
                self.enter_corrupt_locked(
                    error,
                    from_legacy_import=False,
                    file_sig=None if retryable else sig,
                )
                return True

            if (
                self._snapshot_epoch != epoch_before_read
                and self._loaded_path == path
                and self._snapshot is not None
            ):
                # A re-entrant mutate() already committed a fresher snapshot on this thread.
                return False

            self._loaded_path = path
            self._loaded_scope = scope
            self._file_sig = sig
            self._snapshot = validated
            self._snapshot_epoch += 1
            self._corrupt_locked = False
            self._corrupt_from_legacy_import = False
            self._corrupt_error = None
            self._view = _build_store_view(path, scope, validated, self._snapshot_epoch)
            return True

    def _commit_written_cache_locked(
        self,
        path: Path,
        scope: str,
        expected_doc: dict[str, Any],
    ) -> None:
        """Commit in-memory cache and stat signature after durable ``os.replace``.

        Why not re-read + ``json.loads`` + deep-compare the whole document after every write?
        The host runs a single writer per state file (cross-process OS file locks on
        ``mutate()`` are intentionally omitted by design), so doubling write-path JSON I/O
        to guard against same-microsecond external overwrites is unwarranted overhead.
        """
        self._loaded_path = path
        self._loaded_scope = scope
        self._corrupt_locked = False
        self._corrupt_from_legacy_import = False
        self._corrupt_error = None
        self._snapshot = expected_doc
        self._snapshot_epoch += 1
        try:
            self._file_sig = _stat_signature(path)
        except OSError:
            self._file_sig = None
        self._view = _build_store_view(path, scope, expected_doc, self._snapshot_epoch)

    def commit_imported_document(self, document: dict[str, Any]) -> bool:
        """Atomically publish a freshly imported document iff ``plugin_host_state.json`` is absent.

        Returns ``True`` if this call created ``plugin_host_state.json``, or
        ``False`` if another writer created it first (in which case the store
        reloads the existing file).
        """
        with self._lock:
            path, scope = self._resolve_location()
            candidate = copy.deepcopy(document)
            candidate["schema_version"] = HOST_STATE_SCHEMA_VERSION
            if not candidate.get("exec_root_scope"):
                candidate["exec_root_scope"] = scope
            if not _is_strict_int(candidate.get("state_rev")) or candidate["state_rev"] < 1:
                candidate["state_rev"] = 1
            validate_host_state_document(candidate)

            self._assert_writable(path.name)

            try:
                created = _atomic_create_json_if_missing(path, candidate)
            except OSError as exc:
                logger.error(
                    "host_state_store: failed to commit imported {}: {}",
                    path.name,
                    type(exc).__name__,
                )
                raise ServerDomainError(
                    HOST_STATE_WRITE_FAILED,
                    "Plugin host state could not be saved",
                    503,
                    details={"file": HOST_STATE_FILENAME, "retryable": True},
                ) from exc

            if not created:
                self.refresh_if_changed(force=True)
                return False

            self._commit_written_cache_locked(path, scope, candidate)
            return True

    def ensure_imported_or_load(self, **kwargs: Any) -> Any:
        """Run one-time legacy import if ``plugin_host_state.json`` is absent, else load it."""
        from plugin.server.infrastructure.legacy_host_state_import import (
            ensure_imported_or_load as _ensure_imported_or_load,
        )

        return _ensure_imported_or_load(self, **kwargs)

    # ------------------------------------------------------------------
    # Hot reads (lock-free on immutable _StoreView once loaded; path cache
    # stats storage_policy.json only when no explicit path/env override is set)
    # ------------------------------------------------------------------

    def _get_loaded_view(self) -> _StoreView:
        view = self._view
        if view.snapshot is not None or view.corrupt_locked:
            if self._path_override is not None:
                return view
            path, _scope = self._resolve_location()
            if path == view.path:
                return view
        with self._lock:
            self._ensure_loaded_locked()
            return self._view

    def _require_healthy_view(self) -> _StoreView:
        view = self._get_loaded_view()
        if view.corrupt_locked:
            assert view.corrupt_error is not None
            raise view.corrupt_error
        assert view.snapshot is not None
        return view

    def snapshot(self) -> dict[str, Any]:
        """Return a detached copy of the cached state; raises when ``corrupt_locked``."""
        view = self._require_healthy_view()
        assert view.snapshot is not None
        return copy.deepcopy(view.snapshot)

    def get_legacy_import_metadata(self) -> tuple[str | None, dict[str, Any] | None]:
        """O(1) hot read of ``(imported_at, legacy_import)`` without full-doc deepcopy."""
        view = self._require_healthy_view()
        imported_at, info = view.legacy_import_meta
        return imported_at, copy.deepcopy(info) if info is not None else None

    def is_permission_checks_disabled(self) -> bool:
        """O(1) hot read of the permission master switch. Fail-closed to ``False``."""
        view = self._get_loaded_view()
        if view.corrupt_locked or view.snapshot is None:
            return False
        return view.checks_disabled

    def get_permission_switch(self) -> dict[str, Any]:
        """Return the permission master switch record. Fail-closed to checks enabled."""
        view = self._get_loaded_view()
        if view.corrupt_locked or view.snapshot is None:
            return {"checks_disabled": False, "updated_at": None}
        return copy.deepcopy(view.snapshot["permission_switch"])

    def get_permissions_record(self, plugin_id: str) -> dict[str, Any]:
        """O(1) hot read of a plugin's permission record.

        Raises the structured ``ServerDomainError`` (with
        ``details={"file": "plugin_host_state.json", ...}``) when
        ``corrupt_locked``.
        """
        view = self._require_healthy_view()
        assert view.snapshot is not None
        entry = view.snapshot["plugins"].get(plugin_id)
        if not isinstance(entry, dict):
            return make_default_permissions_entry()
        return copy.deepcopy(entry["permissions"])

    def get_runtime_record(self, plugin_id: str, *, fail_closed: bool = True) -> dict[str, Any]:
        """O(1) hot read of a plugin's runtime record.

        When ``corrupt_locked``: returns default fail-closed runtime record
        if ``fail_closed=True``, or raises ``corrupt_error`` if
        ``fail_closed=False``.
        """
        view = self._get_loaded_view()
        if view.corrupt_locked:
            if fail_closed:
                return make_default_runtime_entry()
            assert view.corrupt_error is not None
            raise view.corrupt_error
        assert view.snapshot is not None
        entry = view.snapshot["plugins"].get(plugin_id)
        if not isinstance(entry, dict):
            return make_default_runtime_entry()
        return copy.deepcopy(entry["runtime"])

    def iter_installs(
        self,
        *,
        root_id: str | None = None,
        include_removed: bool = False,
        plugin_id: str | None = None,
    ) -> list[tuple[str, dict[str, Any]]]:
        """O(1) hot read of matching ``(install_key, install_record)`` entries; raises when ``corrupt_locked``."""
        view = self._require_healthy_view()
        assert view.snapshot is not None
        return iter_installs_in_doc(
            view.snapshot,
            root_id=root_id,
            include_removed=include_removed,
            plugin_id=plugin_id,
        )

    def get_install_by_key(self, install_key: str) -> dict[str, Any] | None:
        """O(1) hot read of an install record by canonical ``install_key``; raises when ``corrupt_locked``."""
        view = self._require_healthy_view()
        assert view.snapshot is not None
        inst = view.snapshot["installs"].get(install_key)
        return copy.deepcopy(inst) if isinstance(inst, dict) else None

    def get_install_record(
        self, plugin_id: str, *, root_id: str | None = None
    ) -> dict[str, Any] | None:
        """O(1) hot read of a plugin's active install record; raises when ``corrupt_locked``."""
        view = self._require_healthy_view()
        assert view.snapshot is not None
        return get_install_record_in_doc(view.snapshot, plugin_id, root_id=root_id)

    def find_install_by_rel_path(
        self,
        root_id: str,
        rel_code_path: str,
        *,
        include_removed: bool = False,
    ) -> tuple[str, dict[str, Any]] | None:
        """O(1) hot lookup of ``(install_key, install_record)`` by ``(root_id, rel_code_path)``; raises when ``corrupt_locked``."""
        view = self._require_healthy_view()
        assert view.snapshot is not None
        return find_install_by_rel_path_in_doc(
            view.snapshot,
            root_id,
            rel_code_path,
            include_removed=include_removed,
        )

    def get_plugin_entry(self, plugin_id: str) -> dict[str, Any] | None:
        """O(1) hot read of a full plugin entry; raises when ``corrupt_locked``."""
        view = self._require_healthy_view()
        assert view.snapshot is not None
        entry = view.snapshot["plugins"].get(plugin_id)
        return copy.deepcopy(entry) if isinstance(entry, dict) else None

    def get_vendor_ref(self, vendor_key: str) -> dict[str, Any] | None:
        """O(1) hot read of a vendor ref; raises when ``corrupt_locked``."""
        view = self._require_healthy_view()
        assert view.snapshot is not None
        ref = view.snapshot["vendor_refs"].get(vendor_key)
        return copy.deepcopy(ref) if isinstance(ref, dict) else None

    def list_pending_gc(self) -> list[dict[str, Any]]:
        """O(1) hot read of pending GC entries; raises when ``corrupt_locked``."""
        view = self._require_healthy_view()
        assert view.snapshot is not None
        return copy.deepcopy(view.snapshot["pending_gc"])

    def list_legacy_layout_migrated_ids(self) -> list[str]:
        """O(1) hot read of migrated legacy layout plugin IDs; raises when ``corrupt_locked``."""
        view = self._require_healthy_view()
        assert view.snapshot is not None
        return list(view.snapshot["legacy_layout_migrated_ids"])

    # ------------------------------------------------------------------
    # Atomic mutation
    # ------------------------------------------------------------------

    @staticmethod
    @contextmanager
    def _acquire_rlock(
        lock: threading.RLock,
        *,
        deadline: float | None,
        timeout_error_factory: Callable[[], Exception],
    ) -> Iterator[None]:
        if deadline is None:
            lock.acquire()
        else:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if not lock.acquire(blocking=False):
                    raise timeout_error_factory()
            elif not lock.acquire(timeout=remaining):
                raise timeout_error_factory()
        try:
            yield
        finally:
            lock.release()

    def mutate(
        self,
        fn: Callable[[dict[str, Any]], T],
        *,
        skip_if_unchanged: bool = False,
        lock_deadline: float | None = None,
        lock_timeout_error: Callable[[], Exception] | None = None,
    ) -> T:
        """Atomically read-modify-write ``plugin_host_state.json``.

        Steps under ``self._lock``:
        1. ``refresh_if_changed()`` to pick up any external disk changes.
        2. Refuse immediately with ``self._corrupt_error`` if ``corrupt_locked``.
        3. Check ``assert_cloudsave_writable`` via ``ConfigManager`` when available.
        4. Clone current snapshot into ``draft`` and execute ``fn(draft)``.
        5. Enforce monotonic ``state_rev`` increment and validate schema + relative paths.
        6. Atomically write via temp file + ``fsync`` + ``os.replace`` + parent dir ``fsync``.
        7. On any error, leave on-disk file and in-memory snapshot untouched.

        When ``lock_deadline`` (a ``time.monotonic()`` timestamp) is supplied, lock
        acquisition stops waiting once the deadline has passed (still allowing an
        immediate non-blocking acquire if both locks are uncontended) and fails
        before running ``fn`` if contended. The deadline bounds only lock wait
        time, not work executed while holding the locks.
        """
        err_factory: Callable[[], Exception] = (
            lock_timeout_error
            if lock_timeout_error is not None
            else lambda: TimeoutError("timed out waiting for host state store lock")
        )
        with self._acquire_rlock(
            self._import_lock,
            deadline=lock_deadline,
            timeout_error_factory=err_factory,
        ):
            with self._acquire_rlock(
                self._lock,
                deadline=lock_deadline,
                timeout_error_factory=err_factory,
            ):
                path, scope = self._resolve_location()
                if not self._corrupt_locked and not self._importing_legacy and not path.exists():
                    self._importing_legacy = True
                    try:
                        import_result = self.ensure_imported_or_load()
                    finally:
                        self._importing_legacy = False
                    if getattr(import_result, "status", None) == "corrupt_locked":
                        err = getattr(import_result, "error", None) or self._corrupt_error
                        assert err is not None
                        raise err
                self.refresh_if_changed()
                if self._corrupt_locked:
                    assert self._corrupt_error is not None
                    raise self._corrupt_error

                assert self._snapshot is not None
                path, scope = self._resolve_location()

                draft = copy.deepcopy(self._snapshot)
                result = fn(draft)

                if skip_if_unchanged and draft == self._snapshot:
                    return result

                self._assert_writable(path.name)

                # Enforce schema_version, scope, and strict monotonic state_rev.
                draft["schema_version"] = HOST_STATE_SCHEMA_VERSION
                if not draft.get("exec_root_scope"):
                    draft["exec_root_scope"] = scope
                base_rev = int(self._snapshot["state_rev"])
                draft["state_rev"] = base_rev + 1

                validate_host_state_document(draft)

                try:
                    atomic_write_json(
                        path,
                        draft,
                        ensure_ascii=False,
                        indent=2,
                        strict_dir_sync=False,
                    )
                except OSError as exc:
                    logger.error(
                        "host_state_store: atomic write failed for {}: {}",
                        path.name,
                        type(exc).__name__,
                    )
                    raise ServerDomainError(
                        HOST_STATE_WRITE_FAILED,
                        "Plugin host state could not be saved",
                        503,
                        details={"file": HOST_STATE_FILENAME, "retryable": True},
                    ) from exc

                # Commit cache only after durable disk replacement succeeded.
                self._commit_written_cache_locked(path, scope, draft)
                return result


def maintenance_mode_error_types() -> tuple[type[BaseException], ...]:
    """Return ``(MaintenanceModeError,)`` when cloudsave runtime is importable."""
    try:
        from utils.cloudsave_runtime._shared import MaintenanceModeError

        return (MaintenanceModeError,)
    except Exception:
        return ()


# ---------------------------------------------------------------------------
# Process-level singleton
# ---------------------------------------------------------------------------

_store_singleton_lock = threading.Lock()
_host_state_store: HostStateStore | None = None


def get_host_state_store() -> HostStateStore:
    """Return the process-wide ``HostStateStore`` singleton."""
    global _host_state_store
    with _store_singleton_lock:
        if _host_state_store is None:
            _host_state_store = HostStateStore()
        return _host_state_store


def reset_host_state_store_for_testing() -> None:
    """Reset the process-wide ``HostStateStore`` singleton (tests only)."""
    global _host_state_store
    with _store_singleton_lock:
        if _host_state_store is not None:
            _host_state_store.reset_cache()
        _host_state_store = None


__all__ = [
    "DEFAULT_EXEC_ROOT_SCOPE",
    "ENV_HOST_STATE_PATH",
    "ENV_INSTALL_LOCK_PATH",
    "ENV_PLUGIN_CONFIG_ROOT",
    "HOST_STATE_CORRUPT",
    "HOST_STATE_FILENAME",
    "HOST_STATE_READ_ERROR_CODES",
    "HOST_STATE_READ_FAILED",
    "HOST_STATE_SCHEMA_VERSION",
    "HOST_STATE_UNSUPPORTED_VERSION",
    "HOST_STATE_WRITE_FAILED",
    "HostStateStore",
    "LEGAL_AUTOSTART_GATES",
    "RUNTIME_POLICY_SCHEMA_VERSION",
    "build_host_state_error",
    "compute_exec_root_scope",
    "find_install_by_rel_path_in_doc",
    "forget_runtime_policy_plugin_in_draft",
    "get_host_state_store",
    "get_install_record_in_doc",
    "iter_installs_in_doc",
    "maintenance_mode_error_types",
    "make_default_permissions_entry",
    "make_default_plugin_entry",
    "make_default_runtime_entry",
    "make_empty_host_state",
    "make_install_key",
    "reset_host_state_store_for_testing",
    "resolve_host_state_location",
    "resolve_host_state_path",
    "validate_host_state_document",
    "validate_relative_path",
    "validate_runtime_policy_section",
]
