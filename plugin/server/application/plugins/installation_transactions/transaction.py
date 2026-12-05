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

"""Unified 2-phase plugin installation & uninstall transaction primitive.

Uses copy-on-write compact ``.g/<8hex>/<plugin_id>`` generations and a single
atomic :meth:`HostStateStore.mutate` commit flip:

Install / Upgrade / Source Switch:
    1. **Prepare + Verify**:
       - Allocate fresh ``<USER_PLUGIN_EXEC_ROOT>/.g/<new8>/<plugin_id>/``.
       - Unpack/prepare payload into the new generation (never mutating the old
         ``installed_dir``).
       - Migrate any legacy ``installed_dir`` profiles into ``state_dir/config/``
         via :func:`migrate_profiles_to_state_dir`.
       - Validate manifest identity (``[plugin].id == plugin_id``) and optional
         channel-specific checks.
       - Stop the running plugin (if running).
    2. **Atomic Commit Flip**:
       - Single :meth:`HostStateStore.mutate` flipping
         ``plugins[id].install.rel_code_path`` to ``.g/<new8>/<id>``, updating
         ``channel`` / ``reason`` / ``source_detail`` / ``vendor_key``, and
         appending ``old_rel_code_path`` (if user-managed) to ``pending_gc``.
       - Persistent ``state_dir`` is never moved or overwritten.
    3. **PostStart / RollbackFlip**:
       - Restart the plugin if ``was_running`` and no locked dependencies are
         pending.
       - If post-commit validation or restart fails, perform ONE atomic
         :meth:`HostStateStore.mutate` flipping ``plugins[id]`` back to its
         pre-commit state (``old_rel_code_path``), removing ``old_rel_code_path``
         from ``pending_gc``, enqueuing the broken ``.g/<new8>/<id>`` in
         ``pending_gc``, and restarting the old version.
       - Garbage collection of ``old_rel_code_path`` runs **only after
         PostStart succeeds**.

Uninstall:
    1. Verify ownership & managed path, stop running plugin.
    2. Single :meth:`HostStateStore.mutate` clearing ``install``, ``permissions``,
       ``autostart``, and (when not restoring a builtin) ``runtime`` overrides,
       while appending ``old_rel_code_path`` to ``pending_gc``.
    3. Purge runtime caches (``meta-cache`` & ``capability-reports``), refresh
       registry, clear LLM tools, restart restored builtin if applicable, and
       run GC (leaving Windows-locked files in ``pending_gc`` for next startup).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
import copy
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
import os
from pathlib import Path
import tomllib
from typing import Any, Literal

from plugin.logging_config import get_logger
from plugin.server.application.plugins.code_catalog import (
    PluginCodeCatalog,
    is_symlink_or_reparse_point,
    normalize_rel_key,
)
from plugin.server.application.plugins.gc import (
    GarbageCollectReport,
    PluginGarbageCollector,
    enqueue_pending_gc_in_draft,
    purge_uninstalled_runtime_caches,
    remove_pending_gc_in_draft,
)
from plugin.server.application.plugins.installation_transactions.ownership import (
    UninstallOwnershipError,
    require_uninstall_ownership_for_host_state,
)
from plugin.server.application.plugins.operation_lock import serialized_plugin_operation
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure import plugin_permissions as _plugin_permissions
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    get_host_state_store,
    make_default_permissions_entry,
    make_default_plugin_entry,
    make_default_runtime_entry,
)
from plugin.settings import ensure_plugin_exec_state_roots_separated
from plugin.utils.long_path import rmtree_long, to_long_path

logger = get_logger("server.application.plugins.installation_transactions.transaction")

_UNSET: Any = object()

RollbackStatus = Literal["not_needed", "completed", "incomplete"]
PreferenceAction = Literal["preserved", "cleared"]
FilesystemRollback = Literal["not_needed", "completed", "incomplete"]
RuntimeRestart = Literal["not_needed", "succeeded", "failed"]


@dataclass(frozen=True, slots=True)
class InstallTransactionRequest:
    """Declarative metadata for an atomic generation install/upgrade/switch."""

    plugin_id: str
    channel: Literal["imported", "market", "manual"]
    reason: Literal["user_requested", "auto_dependency"] = "user_requested"
    source_detail: dict[str, Any] | None = None
    package_id: str = ""
    profile_installed: bool | None = None
    autostart_approved: bool | None = None
    reset_permissions_on_channel_change: bool = False
    migrate_profiles: bool = True
    vendor_key: str | None = None
    displaced_rel_code_path: str | None = None


@dataclass(frozen=True, slots=True)
class InstallTransactionResult:
    """Outcome of :meth:`PluginInstallationTransaction.install_or_replace`."""

    plugin_id: str
    rel_code_path: str
    plugin_dir: Path
    old_rel_code_path: str | None
    vendor_key: str | None
    restarted: bool
    rollback_status: RollbackStatus
    payload_result: dict[str, Any]
    gc_report: GarbageCollectReport | None = None


class InstallTransactionError(RuntimeError):
    """Structured error raised when an install/upgrade/switch transaction fails."""

    def __init__(
        self,
        *,
        stage: str,
        rollback_status: RollbackStatus,
        cause: Exception,
        code: str = "PLUGIN_INSTALL_TRANSACTION_FAILED",
    ) -> None:
        super().__init__(f"{stage} failed: {cause}")
        self.stage = stage
        self.rollback_status = rollback_status
        self.cause = cause
        self.code = code


@dataclass(frozen=True, slots=True)
class UninstallTransactionResult:
    """Outcome of :meth:`PluginInstallationTransaction.uninstall`."""

    plugin_id: str
    plugin_dir: Path
    deleted_from_disk: bool
    deleted_profile_dir: Path | None
    restored_builtin: bool
    preference_action: PreferenceAction
    filesystem_rollback: FilesystemRollback
    runtime_restart: RuntimeRestart
    cleanup_pending: bool
    runtime_restart_error: dict[str, str] | None = None
    permission_warning: dict[str, str] | None = None


class UninstallTransactionError(RuntimeError):
    """Stable uninstall failure carrying stage and compensation outcomes."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        status_code: int,
        stage: str,
        filesystem_rollback: FilesystemRollback = "not_needed",
        runtime_restart: RuntimeRestart = "not_needed",
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.stage = stage
        self.filesystem_rollback = filesystem_rollback
        self.runtime_restart = runtime_restart
        self.details = {
            **(details or {}),
            "stage": stage,
            "filesystem_rollback": filesystem_rollback,
            "runtime_restart": runtime_restart,
        }


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _reset_permissions_for_source_change_in_draft(
    draft: dict[str, Any],
    plugin_id: str,
) -> bool:
    fn = getattr(_plugin_permissions, "reset_permissions_for_source_change_in_draft", None)
    if callable(fn):
        return bool(fn(draft, plugin_id))
    plugins = draft.get("plugins")
    if not isinstance(plugins, dict):
        return False
    entry = plugins.get(plugin_id)
    if not isinstance(entry, dict):
        return False
    default_perms = make_default_permissions_entry()
    if entry.get("permissions") == default_perms:
        return False
    entry["permissions"] = default_perms
    return True


def _forget_permissions_in_draft(draft: dict[str, Any], plugin_id: str) -> bool:
    fn = getattr(_plugin_permissions, "forget_permissions_in_draft", None)
    if callable(fn):
        return bool(fn(draft, plugin_id))
    plugins = draft.get("plugins")
    if not isinstance(plugins, dict):
        return False
    entry = plugins.get(plugin_id)
    if not isinstance(entry, dict):
        return False
    default_perms = make_default_permissions_entry()
    if entry.get("permissions") == default_perms:
        return False
    entry["permissions"] = default_perms
    return True


def _notify_permissions_changed(plugin_ids: frozenset[str]) -> None:
    if not plugin_ids:
        return
    fn = getattr(_plugin_permissions, "notify_permissions_changed", None)
    if callable(fn):
        fn(plugin_ids)
        return
    _plugin_permissions._notify_change(plugin_ids)


def validate_generation_manifest(plugin_id: str, plugin_dir: Path) -> Path:
    """Validate that ``plugin_dir/plugin.toml`` exists, parses, and declares ``plugin_id``."""
    if is_symlink_or_reparse_point(plugin_dir):
        raise ValueError(f"generation directory must not be a symlink: {plugin_dir.name}")
    manifest_path = plugin_dir / "plugin.toml"
    if is_symlink_or_reparse_point(manifest_path):
        raise ValueError(f"installed plugin.toml must not be a symlink: {manifest_path}")
    try:
        with open(to_long_path(manifest_path), "rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError as exc:
        raise ValueError(f"installed plugin.toml not found: {manifest_path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"installed plugin.toml is invalid TOML: {manifest_path}") from exc
    plugin_table = data.get("plugin")
    if not isinstance(plugin_table, dict):
        raise ValueError(f"installed plugin.toml missing [plugin] table: {manifest_path}")
    installed_plugin_id = plugin_table.get("id")
    if not isinstance(installed_plugin_id, str) or not installed_plugin_id.strip():
        raise ValueError(f"installed plugin.toml missing [plugin].id: {manifest_path}")
    if installed_plugin_id.strip() != plugin_id:
        raise ValueError("installed plugin identity does not match the replacement target")
    return manifest_path


# ---------------------------------------------------------------------------
# Default host-runtime collaborators (lazy imports to avoid cycles)
# ---------------------------------------------------------------------------


async def _default_is_running(plugin_id: str) -> bool:
    if not plugin_id:
        return False
    from plugin.server.application.plugins.lifecycle_service import _plugin_is_running_sync

    return await asyncio.to_thread(_plugin_is_running_sync, plugin_id)


async def _default_stop_plugin(plugin_id: str) -> None:
    if not plugin_id:
        return
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

    try:
        await PluginLifecycleService().stop_plugin(plugin_id)
    except ServerDomainError as exc:
        if getattr(exc, "code", None) == "PLUGIN_NOT_RUNNING":
            return
        raise


async def _default_start_plugin(plugin_id: str) -> None:
    if not plugin_id:
        return
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

    await PluginLifecycleService().start_plugin(plugin_id)


async def _default_refresh_registry() -> None:
    from plugin.server.application.plugins.registry_service import PluginRegistryService

    await PluginRegistryService().refresh_registry()


def _default_evict_modules(plugin_id: str) -> None:
    from plugin.core.host import evict_cached_plugin_modules
    from plugin.sdk.shared.i18n import clear_plugin_i18n_cache

    evict_cached_plugin_modules(plugin_id)
    clear_plugin_i18n_cache()


def _default_dependencies_pending(
    plugin_dir: Path,
    *,
    plugin_id: str | None = None,
    vendor_key: str | None = None,
) -> bool:
    from plugin.server.application.plugin_lock_dependencies import dependencies_pending

    return dependencies_pending(plugin_dir, plugin_id=plugin_id, vendor_key=vendor_key)


def _default_reusable_vendor_key(
    plugin_dir: Path,
    *,
    store: HostStateStore | None = None,
    user_exec_root: Path | None = None,
) -> str | None:
    from plugin.server.application.plugin_lock_dependencies import resolve_reusable_vendor_key

    return resolve_reusable_vendor_key(
        plugin_dir,
        store=store,
        user_exec_root=user_exec_root,
    )


def _default_migrate_profiles(plugin_id: str, manifest_path: Path) -> bool:
    from plugin.server.infrastructure.config_profiles_write import (
        migrate_profiles_to_state_dir,
    )

    return migrate_profiles_to_state_dir(plugin_id, manifest_path=manifest_path)


def _default_remove_runtime_metadata(plugin_id: str) -> None:
    from plugin.core.state import state
    from plugin.server.application.plugins.lifecycle_service import (
        _pop_plugin_host_sync,
        _remove_event_handlers_sync,
    )

    _pop_plugin_host_sync(plugin_id)
    _remove_event_handlers_sync(plugin_id)
    removed = False
    with state.acquire_plugins_write_lock():
        if plugin_id in state.plugins:
            state.plugins.pop(plugin_id, None)
            removed = True
    if removed:
        state.invalidate_snapshot_cache("plugins")


def _default_clear_llm_tools(plugin_id: str) -> None:
    try:
        from plugin.core.state import state

        with state.acquire_plugins_write_lock():
            llm_tools = getattr(state, "llm_tools", None)
            if isinstance(llm_tools, dict):
                llm_tools.pop(plugin_id, None)
    except Exception:
        pass


def _default_revoke_hot_reload_recovery(plugin_id: str) -> None:
    from plugin.server.application.plugins.lifecycle_service import (
        revoke_hot_reload_recovery,
    )

    revoke_hot_reload_recovery(plugin_id)


def _default_forget_consent(plugin_id: str) -> None:
    from plugin.server.application.plugins.consent_service import forget_plugin

    forget_plugin(plugin_id)


def _default_schedule_capability_analysis(plugin_id: str) -> None:
    from plugin.server.application.plugins.capability_analysis_service import (
        schedule_analysis,
    )

    schedule_analysis(plugin_id)


def _default_forget_capability_analysis(plugin_id: str) -> None:
    from plugin.server.application.plugins.capability_analysis_service import (
        analysis_service,
    )

    analysis_service.forget(plugin_id)


def _cleanup_uncommitted_generation(plugin_dir: Path, *, exec_root: Path) -> None:
    """Best-effort cleanup of an uncommitted ``.g/<new8>/<id>`` directory."""
    try:
        if os.path.lexists(to_long_path(plugin_dir)):
            rmtree_long(plugin_dir, ignore_errors=True)
        gen_parent = plugin_dir.parent
        gen_root = (exec_root / ".g").resolve(strict=False)
        if gen_parent.resolve(strict=False).parent == gen_root:
            with suppress(OSError):
                os.rmdir(to_long_path(gen_parent))
    except OSError:
        pass


class PluginInstallationTransaction:
    """Unified 2-phase transaction engine for install, upgrade, switch, and uninstall."""

    def __init__(
        self,
        *,
        catalog: PluginCodeCatalog | None = None,
        host_state_store: HostStateStore | None = None,
        gc: PluginGarbageCollector | None = None,
        is_running: Callable[[str], Awaitable[bool]] | None = None,
        stop_plugin: Callable[[str], Awaitable[None]] | None = None,
        start_plugin: Callable[[str], Awaitable[None]] | None = None,
        refresh_registry: Callable[[], Awaitable[Any]] | None = _UNSET,
        evict_modules: Callable[[str], None] | None = None,
        dependencies_pending_fn: Callable[..., bool] | None = None,
        reusable_vendor_key_fn: Callable[..., str | None] | None = None,
        migrate_profiles_fn: Callable[[str, Path], bool] | None = None,
        remove_runtime_metadata: Callable[[str], None] | None = None,
        clear_llm_tools: Callable[[str], None] | None = None,
        revoke_hot_reload_recovery: Callable[[str], None] | None = None,
        forget_consent: Callable[[str], None] | None = None,
        schedule_capability_analysis: Callable[[str], None] | None = None,
        forget_capability_analysis: Callable[[str], None] | None = None,
        runtime_data_root: Path | None = None,
        check_root_separation: bool = True,
    ) -> None:
        self._store_override = host_state_store
        self._catalog_override = catalog
        self._gc_override = gc
        self._is_running = is_running or _default_is_running
        self._stop_plugin = stop_plugin or _default_stop_plugin
        self._start_plugin = start_plugin or _default_start_plugin
        self._refresh_registry: Callable[[], Awaitable[Any]] | None = (
            _default_refresh_registry
            if refresh_registry is _UNSET
            else refresh_registry
        )
        self._evict_modules = evict_modules or _default_evict_modules
        self._dependencies_pending = dependencies_pending_fn or _default_dependencies_pending
        self._reusable_vendor_key = reusable_vendor_key_fn or _default_reusable_vendor_key
        self._migrate_profiles = migrate_profiles_fn or _default_migrate_profiles
        self._remove_runtime_metadata = remove_runtime_metadata or _default_remove_runtime_metadata
        self._clear_llm_tools = clear_llm_tools or _default_clear_llm_tools
        self._revoke_hot_reload_recovery = (
            revoke_hot_reload_recovery or _default_revoke_hot_reload_recovery
        )
        self._forget_consent = forget_consent or _default_forget_consent
        self._schedule_capability_analysis = (
            schedule_capability_analysis or _default_schedule_capability_analysis
        )
        self._forget_capability_analysis = (
            forget_capability_analysis or _default_forget_capability_analysis
        )
        self._runtime_data_root = runtime_data_root
        self._check_root_separation = check_root_separation

    @property
    def host_state_store(self) -> HostStateStore:
        if self._store_override is not None:
            return self._store_override
        if self._catalog_override is not None:
            return self._catalog_override.host_state_store
        return get_host_state_store()

    @property
    def catalog(self) -> PluginCodeCatalog:
        if self._catalog_override is not None:
            return self._catalog_override
        return PluginCodeCatalog(host_state_store=self._store_override)

    @property
    def gc(self) -> PluginGarbageCollector:
        if self._gc_override is not None:
            return self._gc_override
        return PluginGarbageCollector(
            catalog=self.catalog,
            host_state_store=self.host_state_store,
        )

    def _check_roots_separated(self) -> None:
        if not self._check_root_separation:
            return
        ensure_plugin_exec_state_roots_separated(exec_root=self.catalog.user_exec_root)

    # ------------------------------------------------------------------
    # Install / Upgrade / Source Switch (2-phase atomic generation flip)
    # ------------------------------------------------------------------

    async def install_or_replace(
        self,
        request: InstallTransactionRequest,
        *,
        prepare_payload: Callable[[Path], Awaitable[dict[str, Any]]],
        validate_channel_specific: Callable[[Path], Awaitable[None]] | None = None,
        post_stop_pre_commit: Callable[[Path], Awaitable[None]] | None = None,
        post_commit_validate: Callable[[Path], Awaitable[None]] | None = None,
        on_rollback_start: Callable[[], None] | None = None,
    ) -> InstallTransactionResult:
        """Execute a 2-phase generation install, upgrade, or source switch.

        - Phase 1 (Prepare + Verify): allocate ``.g/<new8>/<id>``, run
          ``prepare_payload``, migrate profiles into ``state_dir/config/``,
          validate manifest + channel checks, stop running plugin.
        - Phase 2 (Atomic Commit Flip): single ``HostStateStore.mutate()``
          flipping ``rel_code_path`` to ``.g/<new8>/<id>`` and enqueuing
          ``old_rel_code_path`` in ``pending_gc``.
        - Phase 3 (PostStart / RollbackFlip): verify startup; on failure,
          atomically flip ``HostStateStore`` back to ``old_rel_code_path`` and
          enqueue ``.g/<new8>/<id>`` in ``pending_gc``. GC of ``old_rel_code_path``
          runs ONLY after PostStart succeeds.
        """
        plugin_id = str(request.plugin_id or "").strip()
        if not plugin_id:
            raise ValueError("install transaction requires a non-empty plugin_id")

        await asyncio.to_thread(self._check_roots_separated)

        store = self.host_state_store
        catalog = self.catalog

        # Fail closed before allocating anything if HostStateStore is corrupt.
        await asyncio.to_thread(store.refresh_if_changed)
        old_entry = await asyncio.to_thread(store.get_plugin_entry, plugin_id)
        old_install = (
            dict(old_entry["install"])
            if isinstance(old_entry, dict) and isinstance(old_entry.get("install"), dict)
            else None
        )
        old_rel_code_path: str | None = None
        old_plugin_dir: Path | None = None
        if (
            old_install is not None
            and old_install.get("root_id") == "user"
            and not bool(old_install.get("removed", False))
            and isinstance(old_install.get("rel_code_path"), str)
        ):
            old_rel_code_path = str(old_install["rel_code_path"])
            with suppress(ValueError):
                old_plugin_dir = catalog.resolve_rel_code_path(old_rel_code_path, root_id="user")

        new_rel_code_path, new_plugin_dir = await asyncio.to_thread(
            catalog.allocate_generation_dir,
            plugin_id,
        )

        was_running = False
        stopped_for_flip = False
        committed = False
        commit_perms_changed = False
        displaced_rel = (
            str(request.displaced_rel_code_path).strip()
            if isinstance(request.displaced_rel_code_path, str)
            and request.displaced_rel_code_path.strip()
            else None
        )
        stage = "prepare"
        try:
            payload_result = await prepare_payload(new_plugin_dir)

            stage = "validate"
            new_manifest_path = await asyncio.to_thread(
                validate_generation_manifest,
                plugin_id,
                new_plugin_dir,
            )

            if (
                request.migrate_profiles
                and old_plugin_dir is not None
                and (old_plugin_dir / "plugin.toml").is_file()
            ):
                stage = "migrate_profiles"
                await asyncio.to_thread(
                    self._migrate_profiles,
                    plugin_id,
                    old_plugin_dir / "plugin.toml",
                )

            if validate_channel_specific is not None:
                stage = "validate_channel"
                await validate_channel_specific(new_plugin_dir)

            if request.vendor_key is not None:
                resolved_vendor_key: str | None = request.vendor_key
            else:
                resolved_vendor_key = await asyncio.to_thread(
                    self._reusable_vendor_key,
                    new_plugin_dir,
                    store=store,
                    user_exec_root=catalog.user_exec_root,
                )

            stage = "stop"
            was_running = await self._is_running(plugin_id)
            if was_running:
                stopped_for_flip = True
                await self._stop_plugin(plugin_id)

            if post_stop_pre_commit is not None:
                stage = "post_stop_pre_commit"
                await post_stop_pre_commit(new_plugin_dir)

            # ---- Phase 2: Single Atomic Commit Flip ----
            stage = "commit_flip"
            now_iso = _utc_now_iso()

            def _apply_commit_flip(draft: dict[str, Any]) -> None:
                nonlocal commit_perms_changed
                commit_perms_changed = False
                entry = draft["plugins"].setdefault(plugin_id, make_default_plugin_entry())
                prev_install = entry.get("install")
                installed_at = (
                    str(prev_install["installed_at"])
                    if isinstance(prev_install, Mapping)
                    and prev_install.get("channel") == request.channel
                    and isinstance(prev_install.get("installed_at"), str)
                    and prev_install["installed_at"]
                    else now_iso
                )
                new_install: dict[str, Any] = {
                    "root_id": "user",
                    "rel_code_path": new_rel_code_path,
                    "channel": request.channel,
                    "reason": request.reason,
                    "source_detail": copy.deepcopy(request.source_detail),
                    "vendor_key": resolved_vendor_key,
                    "installed_at": installed_at,
                    "updated_at": now_iso,
                    "last_seen_at": now_iso,
                    "plugin_id": plugin_id,
                    "removed": False,
                }
                if request.package_id:
                    new_install["package_id"] = request.package_id
                if request.profile_installed is not None:
                    new_install["profile_installed"] = request.profile_installed
                entry["install"] = new_install

                if request.autostart_approved is not None:
                    entry["runtime"]["autostart_approved"] = bool(request.autostart_approved)
                    if request.autostart_approved:
                        entry["runtime"].pop("autostart_pending", None)
                    else:
                        entry["runtime"]["autostart_pending"] = True

                if request.reset_permissions_on_channel_change and (
                    not isinstance(prev_install, Mapping)
                    or prev_install.get("channel") != request.channel
                ):
                    commit_perms_changed = _reset_permissions_for_source_change_in_draft(
                        draft,
                        plugin_id,
                    )

                remove_pending_gc_in_draft(draft, new_rel_code_path)
                norm_new = normalize_rel_key(new_rel_code_path)
                norm_old = (
                    normalize_rel_key(old_rel_code_path)
                    if old_rel_code_path is not None
                    else None
                )
                if old_rel_code_path is not None and norm_old != norm_new:
                    enqueue_pending_gc_in_draft(
                        draft,
                        old_rel_code_path,
                        kind="code_gen",
                        now_iso=now_iso,
                    )
                if displaced_rel is not None:
                    norm_displaced = normalize_rel_key(displaced_rel)
                    if norm_displaced != norm_new and (
                        norm_old is None or norm_displaced != norm_old
                    ):
                        enqueue_pending_gc_in_draft(
                            draft,
                            displaced_rel,
                            kind="code_gen",
                            now_iso=now_iso,
                        )

            await asyncio.to_thread(store.mutate, _apply_commit_flip)
            committed = True
            if commit_perms_changed:
                _notify_permissions_changed(frozenset({plugin_id}))

            # ---- Phase 3: PostStart Verification ----
            if request.migrate_profiles:
                stage = "migrate_profiles"
                await asyncio.to_thread(
                    self._migrate_profiles,
                    plugin_id,
                    new_manifest_path,
                )

            stage = "invalidate_cache"
            await asyncio.to_thread(self._evict_modules, plugin_id)
            if self._refresh_registry is not None:
                stage = "refresh_registry"
                await self._refresh_registry()

            if post_commit_validate is not None:
                stage = "post_commit_validate"
                await post_commit_validate(new_plugin_dir)

            needs_deps = await asyncio.to_thread(
                self._dependencies_pending,
                new_plugin_dir,
                plugin_id=plugin_id,
                vendor_key=resolved_vendor_key,
            )
            restarted = bool(was_running and not needs_deps)
            if restarted:
                stage = "restart"
                await self._start_plugin(plugin_id)

            # ---- PostStart succeeded: revoke old hot-reload grant & run GC ----
            with suppress(Exception):
                self._revoke_hot_reload_recovery(plugin_id)

            gc_report: GarbageCollectReport | None = None
            try:
                gc_report = await asyncio.to_thread(self.gc.run)
            except Exception as gc_exc:
                logger.warning(
                    "post-commit GC failed (will retry on next startup) plugin_id={} err_type={}",
                    plugin_id,
                    type(gc_exc).__name__,
                )

            return InstallTransactionResult(
                plugin_id=plugin_id,
                rel_code_path=new_rel_code_path,
                plugin_dir=new_plugin_dir,
                old_rel_code_path=old_rel_code_path,
                vendor_key=resolved_vendor_key,
                restarted=restarted,
                rollback_status="not_needed",
                payload_result=payload_result,
                gc_report=gc_report,
            )

        except BaseException as exc:
            if on_rollback_start is not None:
                with suppress(Exception):
                    on_rollback_start()

            recovered = True
            if committed:
                # Single atomic RollbackFlip back to pre-commit HostStateStore snapshot
                now_iso = _utc_now_iso()
                rollback_flip_succeeded = False
                rollback_perms_changed = False

                def _apply_rollback_flip(draft: dict[str, Any]) -> None:
                    nonlocal rollback_perms_changed
                    before_perms = copy.deepcopy(
                        (draft["plugins"].get(plugin_id) or {}).get("permissions")
                        if isinstance(draft["plugins"].get(plugin_id), Mapping)
                        else None
                    )
                    if old_entry is not None:
                        draft["plugins"][plugin_id] = copy.deepcopy(old_entry)
                    else:
                        draft["plugins"].pop(plugin_id, None)
                    after_perms = (
                        draft["plugins"][plugin_id].get("permissions")
                        if isinstance(draft["plugins"].get(plugin_id), Mapping)
                        else None
                    )
                    rollback_perms_changed = commit_perms_changed or (
                        before_perms != after_perms
                    )
                    if old_rel_code_path is not None:
                        remove_pending_gc_in_draft(draft, old_rel_code_path)
                    if displaced_rel is not None:
                        norm_displaced = normalize_rel_key(displaced_rel)
                        norm_new = normalize_rel_key(new_rel_code_path)
                        norm_old = (
                            normalize_rel_key(old_rel_code_path)
                            if old_rel_code_path is not None
                            else None
                        )
                        if norm_displaced != norm_new and (
                            norm_old is None or norm_displaced != norm_old
                        ):
                            remove_pending_gc_in_draft(draft, displaced_rel)
                    enqueue_pending_gc_in_draft(
                        draft,
                        new_rel_code_path,
                        kind="code_gen",
                        now_iso=now_iso,
                    )

                try:
                    await asyncio.to_thread(store.mutate, _apply_rollback_flip)
                    rollback_flip_succeeded = True
                except Exception as flip_exc:
                    recovered = False
                    logger.error(
                        "rollback HostStateStore flip failed plugin_id={} err_type={}",
                        plugin_id,
                        type(flip_exc).__name__,
                    )
                else:
                    if rollback_perms_changed:
                        _notify_permissions_changed(frozenset({plugin_id}))

                try:
                    await asyncio.to_thread(self._evict_modules, plugin_id)
                except Exception as evict_exc:
                    recovered = False
                    logger.error(
                        "rollback module eviction failed plugin_id={} err_type={}",
                        plugin_id,
                        type(evict_exc).__name__,
                    )

                if self._refresh_registry is not None:
                    try:
                        await self._refresh_registry()
                    except Exception as refresh_exc:
                        recovered = False
                        logger.error(
                            "rollback registry refresh failed plugin_id={} err_type={}",
                            plugin_id,
                            type(refresh_exc).__name__,
                        )

                if was_running and recovered:
                    try:
                        await self._start_plugin(plugin_id)
                    except Exception as start_exc:
                        recovered = False
                        logger.error(
                            "rollback restart failed plugin_id={} err_type={}",
                            plugin_id,
                            type(start_exc).__name__,
                        )
                elif was_running:
                    recovered = False

                if rollback_flip_succeeded:
                    with suppress(Exception):
                        await asyncio.to_thread(self.gc.run)
            else:
                # Crash/failure before atomic flip: HostStateStore was untouched.
                await asyncio.to_thread(
                    _cleanup_uncommitted_generation,
                    new_plugin_dir,
                    exec_root=catalog.user_exec_root,
                )
                if was_running and stopped_for_flip:
                    try:
                        await self._start_plugin(plugin_id)
                    except Exception as start_exc:
                        recovered = False
                        logger.error(
                            "pre-commit rollback restart failed plugin_id={} err_type={}",
                            plugin_id,
                            type(start_exc).__name__,
                        )

            if not isinstance(exc, Exception):
                raise
            raise InstallTransactionError(
                stage=stage,
                rollback_status="completed" if recovered else "incomplete",
                cause=exc,
            ) from exc

    # ------------------------------------------------------------------
    # Uninstall (atomic HostStateStore flip + pending_gc + cache purge)
    # ------------------------------------------------------------------

    @serialized_plugin_operation
    async def uninstall(
        self,
        plugin_id: str,
        *,
        plugin_dir: Path | None = None,
        config_path: Path | None = None,
        verify_ownership: bool = True,
    ) -> UninstallTransactionResult:
        """Uninstall a managed user plugin atomically via ``HostStateStore`` + ``pending_gc``."""
        stage = "preflight"
        try:
            await asyncio.to_thread(self._check_roots_separated)
        except ValueError as exc:
            if getattr(exc, "code", "") == "PLUGIN_EXEC_STATE_ROOT_COLLISION":
                raise UninstallTransactionError(
                    code="PLUGIN_EXEC_STATE_ROOT_COLLISION",
                    message=str(exc),
                    status_code=409,
                    stage=stage,
                    details={"plugin_id": plugin_id, "error_type": type(exc).__name__},
                ) from exc
            raise

        store = self.host_state_store
        catalog = self.catalog

        resolved_config_path = config_path
        resolved_plugin_dir = plugin_dir
        if resolved_config_path is None and resolved_plugin_dir is not None:
            resolved_config_path = resolved_plugin_dir / "plugin.toml"
        if resolved_config_path is None:
            active_dir = await asyncio.to_thread(
                catalog.resolve_active_dir,
                plugin_id,
                include_projects=False,
            )
            if active_dir is not None:
                resolved_plugin_dir = active_dir
                resolved_config_path = active_dir / "plugin.toml"

        if resolved_config_path is None:
            raise UninstallTransactionError(
                code="PLUGIN_NOT_FOUND",
                message=f"Plugin '{plugin_id}' not found",
                status_code=404,
                stage=stage,
                details={"plugin_id": plugin_id, "error_type": "PluginNotFound"},
            )

        resolved_plugin_dir = resolved_config_path.parent.resolve(strict=False)

        stage = "ownership"
        if verify_ownership:
            try:
                await asyncio.to_thread(
                    require_uninstall_ownership_for_host_state,
                    runtime_plugin_id=plugin_id,
                    config_path=resolved_config_path,
                    store=store,
                    catalog=catalog,
                )
            except UninstallOwnershipError as exc:
                raise UninstallTransactionError(
                    code=exc.code,
                    message=exc.message,
                    status_code=exc.status_code,
                    stage=stage,
                    details={**exc.details, "error_type": type(exc).__name__},
                ) from exc

        if not await asyncio.to_thread(catalog.is_user_managed_code_path, resolved_plugin_dir):
            raise UninstallTransactionError(
                code="PLUGIN_DELETE_FORBIDDEN_PATH",
                message=f"Plugin '{plugin_id}' path is outside managed plugin roots",
                status_code=403,
                stage="preflight",
                details={"plugin_id": plugin_id, "error_type": "ForbiddenDeletePath"},
            )

        _root_id, old_rel_code_path = await asyncio.to_thread(
            catalog.rel_code_path_for,
            resolved_plugin_dir,
        )
        restored_builtin = (
            await asyncio.to_thread(catalog.resolve_builtin_dir, plugin_id) is not None
        )

        was_running = await self._is_running(plugin_id)
        stop_attempted = False
        try:
            stage = "stop"
            if was_running:
                stop_attempted = True
                await self._stop_plugin(plugin_id)

            stage = "commit_flip"
            now_iso = _utc_now_iso()
            preference_action: PreferenceAction = (
                "preserved" if restored_builtin else "cleared"
            )

            uninstall_perm_affected_ids: set[str] = set()

            def _apply_uninstall_flip(draft: dict[str, Any]) -> None:
                uninstall_perm_affected_ids.clear()
                norm_old = normalize_rel_key(old_rel_code_path)

                # First drop any matching aux entry for old_rel_code_path.
                remaining_aux: list[dict[str, Any]] = []
                aux = draft.get("install_source_aux_entries")
                if isinstance(aux, list):
                    for item in aux:
                        if (
                            isinstance(item, Mapping)
                            and item.get("root_id") == "user"
                            and isinstance(item.get("rel_code_path"), str)
                            and normalize_rel_key(item["rel_code_path"]) == norm_old
                        ):
                            continue
                        if isinstance(item, dict):
                            remaining_aux.append(item)

                # Clear both the runtime plugin_id entry AND any alias/declared-id
                # entry whose active user install points at old_rel_code_path.
                target_keys: list[str] = []
                if plugin_id in draft["plugins"]:
                    target_keys.append(plugin_id)
                for other_key, other_entry in list(draft["plugins"].items()):
                    if other_key == plugin_id or not isinstance(other_entry, Mapping):
                        continue
                    other_inst = other_entry.get("install")
                    if (
                        isinstance(other_inst, Mapping)
                        and other_inst.get("root_id") == "user"
                        and isinstance(other_inst.get("rel_code_path"), str)
                        and normalize_rel_key(other_inst["rel_code_path"]) == norm_old
                    ):
                        target_keys.append(other_key)

                for key in target_keys:
                    entry = draft["plugins"].get(key)
                    if not isinstance(entry, dict):
                        continue

                    if key != plugin_id:
                        # If another live installation for the declared ID still
                        # exists in aux entries, promote it instead of wiping its state.
                        promoted_idx = next(
                            (
                                idx
                                for idx, item in enumerate(remaining_aux)
                                if not bool(item.get("removed", False))
                                and str(item.get("plugin_id") or "") == key
                            ),
                            None,
                        )
                        if promoted_idx is not None:
                            entry["install"] = remaining_aux.pop(promoted_idx)
                            continue

                    key_restores_builtin = (
                        restored_builtin
                        if key == plugin_id
                        else catalog.resolve_builtin_dir(key) is not None
                    )
                    entry["install"] = None
                    if key_restores_builtin:
                        runtime = entry.setdefault("runtime", make_default_runtime_entry())
                        runtime["autostart_approved"] = True
                        runtime.pop("autostart_pending", None)
                    else:
                        entry["runtime"] = make_default_runtime_entry()

                    if _forget_permissions_in_draft(draft, key):
                        uninstall_perm_affected_ids.add(key)

                    if (
                        key in draft["plugins"]
                        and entry.get("install") is None
                        and entry.get("runtime") == make_default_runtime_entry()
                        and entry.get("permissions") == make_default_permissions_entry()
                    ):
                        draft["plugins"].pop(key, None)

                if remaining_aux:
                    draft["install_source_aux_entries"] = remaining_aux
                else:
                    draft.pop("install_source_aux_entries", None)

                enqueue_pending_gc_in_draft(
                    draft,
                    old_rel_code_path,
                    kind="code_gen",
                    now_iso=now_iso,
                )

            await asyncio.to_thread(store.mutate, _apply_uninstall_flip)
            if uninstall_perm_affected_ids:
                _notify_permissions_changed(frozenset(uninstall_perm_affected_ids))

        except BaseException as exc:
            runtime_restart: RuntimeRestart = "not_needed"
            if was_running and stop_attempted:
                try:
                    await self._start_plugin(plugin_id)
                    runtime_restart = "succeeded"
                except Exception:
                    runtime_restart = "failed"
            if not isinstance(exc, Exception) or isinstance(exc, UninstallTransactionError):
                raise
            if isinstance(exc, ServerDomainError):
                raise UninstallTransactionError(
                    code=exc.code,
                    message=exc.message,
                    status_code=exc.status_code,
                    stage=stage,
                    filesystem_rollback="not_needed",
                    runtime_restart=runtime_restart,
                    details={**exc.details, "error_type": type(exc).__name__},
                ) from exc
            raise UninstallTransactionError(
                code="PLUGIN_DELETE_FAILED",
                message=f"Failed to delete plugin '{plugin_id}'",
                status_code=500,
                stage=stage,
                filesystem_rollback="not_needed",
                runtime_restart=runtime_restart,
                details={"plugin_id": plugin_id, "error_type": type(exc).__name__},
            ) from exc

        # ---- Committed: purge caches, refresh registry, restart builtin, run GC ----
        with suppress(Exception):
            self._revoke_hot_reload_recovery(plugin_id)
        with suppress(Exception):
            await asyncio.to_thread(self._forget_consent, plugin_id)
        with suppress(Exception):
            await asyncio.to_thread(self._forget_capability_analysis, plugin_id)
        with suppress(Exception):
            await asyncio.to_thread(
                purge_uninstalled_runtime_caches,
                plugin_id,
                runtime_data_root=self._runtime_data_root,
            )
        with suppress(Exception):
            await asyncio.to_thread(self._remove_runtime_metadata, plugin_id)
        with suppress(Exception):
            await asyncio.to_thread(self._clear_llm_tools, plugin_id)
        with suppress(Exception):
            await asyncio.to_thread(self._evict_modules, plugin_id)

        if self._refresh_registry is not None:
            with suppress(Exception):
                await self._refresh_registry()

        if restored_builtin:
            with suppress(Exception):
                await asyncio.to_thread(self._schedule_capability_analysis, plugin_id)

        runtime_restart_post: RuntimeRestart = "not_needed"
        runtime_restart_error: dict[str, str] | None = None
        if was_running and restored_builtin:
            try:
                await self._start_plugin(plugin_id)
                runtime_restart_post = "succeeded"
            except Exception as exc:
                runtime_restart_post = "failed"
                runtime_restart_error = {
                    "code": "PLUGIN_BUILTIN_RESTORE_START_FAILED",
                    "message": str(exc),
                    "error_type": type(exc).__name__,
                }
                logger.error(
                    "uninstall committed but builtin restart failed plugin_id={} err_type={}",
                    plugin_id,
                    type(exc).__name__,
                )

        cleanup_pending = False
        try:
            gc_report = await asyncio.to_thread(self.gc.run)
            still_exists = await asyncio.to_thread(
                os.path.lexists,
                to_long_path(resolved_plugin_dir),
            )
            cleanup_pending = (
                old_rel_code_path in gc_report.pending_gc_failed or still_exists
            )
        except Exception:
            cleanup_pending = True
            logger.exception(
                "uninstall committed but GC cleanup is pending plugin_id={}",
                plugin_id,
            )

        return UninstallTransactionResult(
            plugin_id=plugin_id,
            plugin_dir=resolved_plugin_dir,
            deleted_from_disk=not cleanup_pending,
            deleted_profile_dir=None,
            restored_builtin=restored_builtin,
            preference_action=preference_action,
            filesystem_rollback="not_needed",
            runtime_restart=runtime_restart_post,
            cleanup_pending=cleanup_pending,
            runtime_restart_error=runtime_restart_error,
            permission_warning=None,
        )


__all__ = [
    "FilesystemRollback",
    "InstallTransactionError",
    "InstallTransactionRequest",
    "InstallTransactionResult",
    "PluginInstallationTransaction",
    "PreferenceAction",
    "RollbackStatus",
    "RuntimeRestart",
    "UninstallTransactionError",
    "UninstallTransactionResult",
    "validate_generation_manifest",
]
