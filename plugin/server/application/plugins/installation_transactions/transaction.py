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
         ``installs[make_install_key("user", new_rel_code_path)]`` to
         ``.g/<new8>/<id>``, removing the replaced active user install key,
         updating ``channel`` / ``reason`` / ``source_detail`` / ``vendor_key``,
         and appending ``old_rel_code_path`` (if user-managed) to ``pending_gc``.
       - Persistent ``state_dir`` is never moved or overwritten.
    3. **PostStart / RollbackFlip**:
       - Restart the plugin if ``was_running`` and no locked dependencies are
         pending.
       - If post-commit validation or restart fails, perform ONE atomic
         :meth:`HostStateStore.mutate` flipping ``installs`` and ``plugins[id]``
         back to their pre-commit state (``old_rel_code_path``), removing
         ``old_rel_code_path`` from ``pending_gc``, enqueuing the broken
         ``.g/<new8>/<id>`` in ``pending_gc``, and restarting the old version.
       - Garbage collection of ``old_rel_code_path`` runs **only after
         PostStart succeeds**.

Uninstall:
    1. Verify ownership & managed path, stop running plugin.
    2. Single :meth:`HostStateStore.mutate` removing the ``installs`` record,
       clearing ``permissions`` and (when not restoring a builtin) ``runtime``
       overrides, while appending ``old_rel_code_path`` to ``pending_gc``.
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

from plugin.core.plugin_layout import resolve_plugin_layout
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
    find_install_by_rel_path_in_doc,
    forget_runtime_policy_plugin_in_draft,
    get_host_state_store,
    get_install_record_in_doc,
    iter_installs_in_doc,
    make_default_plugin_entry,
    make_default_runtime_entry,
    make_install_key,
)
from plugin.server.infrastructure.runtime_overrides import (
    clear_plugin_override_in_draft,
    disable_installed_autostart_in_draft,
    registered_preference_source,
    runtime_override_key,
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
    disable_autostart_on_install: bool = False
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


async def plugin_is_running(plugin_id: str) -> bool:
    """Return whether *plugin_id* currently has an active host."""
    if not plugin_id:
        return False
    from plugin.server.application.plugins.lifecycle_service import _plugin_is_running_sync

    return await asyncio.to_thread(_plugin_is_running_sync, plugin_id)


async def stop_plugin(plugin_id: str) -> None:
    """Stop *plugin_id* if running; ignore ``PLUGIN_NOT_RUNNING``."""
    if not plugin_id:
        return
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

    try:
        await PluginLifecycleService().stop_plugin(plugin_id)
    except ServerDomainError as exc:
        if getattr(exc, "code", None) == "PLUGIN_NOT_RUNNING":
            return
        raise


async def start_plugin(plugin_id: str) -> None:
    """Start *plugin_id* via :class:`PluginLifecycleService`."""
    if not plugin_id:
        return
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

    await PluginLifecycleService().start_plugin(plugin_id)


async def _dispatch_plugin_is_running(plugin_id: str) -> bool:
    return await plugin_is_running(plugin_id)


async def _dispatch_stop_plugin(plugin_id: str) -> None:
    await stop_plugin(plugin_id)


async def _dispatch_start_plugin(plugin_id: str) -> None:
    await start_plugin(plugin_id)


def _source_identity(
    channel: Any,
    source_detail: Any,
) -> tuple[str, str | None] | None:
    if not isinstance(channel, str) or not channel:
        return None
    if channel == "market":
        fp = (
            str(source_detail.get("plugin_market_id") or "").strip()
            if isinstance(source_detail, Mapping)
            else ""
        )
        return ("market", fp) if fp else None
    if channel == "imported":
        fp = (
            str(source_detail.get("package_sha256") or "").strip().lower()
            if isinstance(source_detail, Mapping)
            else ""
        )
        return ("imported", fp) if fp else None
    return (channel, None)


async def _default_refresh_registry() -> None:
    from plugin.server.application.plugins.registry_service import PluginRegistryService

    await PluginRegistryService().refresh_registry()


def _registered_generation_alias(plugin_id: str, manifest: Path) -> str | None:
    from plugin.core.state import state

    # A numeric suffix alone can also name an unrelated plugin. Both the
    # generation and the registry store absolute, resolved manifest paths.
    for runtime_id, meta in state.get_plugins_snapshot().items():
        if runtime_id.startswith(f"{plugin_id}_") and isinstance(meta, dict):
            path = meta.get("config_path")
            if isinstance(path, (str, Path)) and Path(path) == manifest:
                return runtime_id
    return None


def evict_replaced_plugin_modules(plugin_id: str) -> None:
    """Evict cached host modules and i18n cache entries for *plugin_id*."""
    from plugin.core.host import evict_cached_plugin_modules
    from plugin.sdk.shared.i18n import clear_plugin_i18n_cache

    evict_cached_plugin_modules(plugin_id)
    clear_plugin_i18n_cache()


def _default_evict_modules(plugin_id: str) -> None:
    evict_replaced_plugin_modules(plugin_id)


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

    state.runtime_registry.unregister_plugin(plugin_id)


def _default_clear_llm_tools(plugin_id: str) -> None:
    try:
        from plugin.core.state import state

        with state.acquire_plugins_write_lock():
            llm_tools = getattr(state, "llm_tools", None)
            if isinstance(llm_tools, dict):
                llm_tools.pop(plugin_id, None)
    except Exception:
        pass


def revoke_hot_reload_recovery(plugin_id: str) -> None:
    """Clear hot-reload failure recovery markers for *plugin_id*."""
    from plugin.server.application.plugins.lifecycle_service import (
        revoke_hot_reload_recovery as _impl,
    )

    _impl(plugin_id)


def _default_revoke_hot_reload_recovery(plugin_id: str) -> None:
    revoke_hot_reload_recovery(plugin_id)


def _default_forget_consent(plugin_id: str) -> None:
    from plugin.server.application.plugins.consent_service import forget_plugin

    forget_plugin(plugin_id)


def _default_forget_push_exemption(plugin_id: str) -> None:
    from plugin.server.infrastructure.push_tool_scope import forget_plugin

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


async def _drain_shielded_future(future: asyncio.Future[Any] | None) -> None:
    """Wait for an in-flight thread future to settle across repeated cancellations."""
    if future is None:
        return
    while not future.done():
        try:
            await asyncio.shield(future)
        except BaseException:
            if future.done():
                break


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
        forget_push_exemption: Callable[[str], None] | None = None,
        schedule_capability_analysis: Callable[[str], None] | None = None,
        forget_capability_analysis: Callable[[str], None] | None = None,
        runtime_data_root: Path | None = None,
        check_root_separation: bool = True,
    ) -> None:
        self._store_override = host_state_store
        self._catalog_override = catalog
        self._gc_override = gc
        self._is_running = is_running or _dispatch_plugin_is_running
        self._stop_plugin = stop_plugin or _dispatch_stop_plugin
        self._start_plugin = start_plugin or _dispatch_start_plugin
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
        self._forget_push_exemption = forget_push_exemption or _default_forget_push_exemption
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
        def _load_old_snapshot() -> tuple[
            dict[str, Any] | None,
            str | None,
            dict[str, Any] | None,
        ]:
            store.refresh_if_changed()
            snap = store.snapshot()
            entry = snap.get("plugins", {}).get(plugin_id)
            old_plugin_entry = copy.deepcopy(entry) if isinstance(entry, dict) else None
            rec = get_install_record_in_doc(snap, plugin_id, root_id="user")
            if not isinstance(rec, dict):
                return old_plugin_entry, None, None
            old_inst = copy.deepcopy(rec)
            rel = old_inst.get("rel_code_path")
            old_key = make_install_key("user", rel) if isinstance(rel, str) and rel else None
            if old_key is not None and old_key not in (snap.get("installs") or {}):
                found = find_install_by_rel_path_in_doc(
                    snap, "user", rel, include_removed=False
                )
                if found is not None:
                    old_key = found[0]
            return old_plugin_entry, old_key, old_inst

        old_entry, old_install_key, old_install = await asyncio.to_thread(_load_old_snapshot)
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
        new_host_started = False
        profiles_path: Path | None = None
        profiles_existed_before: bool | None = None
        migrate_profiles_future: asyncio.Future[Any] | None = None
        entered_post_commit_gc = False
        gc_future: asyncio.Future[Any] | None = None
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
            displaced_installs: list[tuple[str, dict[str, Any]]] = []
            previous_entries = {plugin_id: old_entry}
            track_alias_gate = request.autostart_approved is False and self._refresh_registry is not None
            previous_alias_gates: dict[str, str] = {}
            disable_autostart = request.disable_autostart_on_install and request.autostart_approved is False
            registered_source = (
                await asyncio.to_thread(registered_preference_source, plugin_id, store)
                if disable_autostart else None
            )

            def _apply_commit_flip(draft: dict[str, Any]) -> None:
                nonlocal commit_perms_changed
                commit_perms_changed = False
                displaced_installs.clear()
                installs = draft.setdefault("installs", {})
                prev_install = get_install_record_in_doc(
                    draft, plugin_id, root_id="user"
                )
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

                new_install_key = make_install_key("user", new_rel_code_path)
                if old_install_key is not None and old_install_key != new_install_key:
                    installs.pop(old_install_key, None)
                if old_rel_code_path is not None:
                    norm_old_rel = normalize_rel_key(old_rel_code_path)
                    for k, inst in iter_installs_in_doc(
                        draft, root_id="user", include_removed=False, plugin_id=plugin_id
                    ):
                        rel = inst.get("rel_code_path")
                        if (
                            k != new_install_key
                            and isinstance(rel, str)
                            and rel
                            and normalize_rel_key(rel) == norm_old_rel
                        ):
                            # Why not guard with os.path.samefile? See code_catalog.normalize_rel_key:
                            # normalized keys are unique per physical plugin directory, so all
                            # matching records represent the replaced install and stay rollback-safe
                            # in displaced_installs.
                            popped = installs.pop(k, None)
                            if isinstance(popped, dict):
                                displaced_installs.append((k, copy.deepcopy(popped)))
                if displaced_rel is not None:
                    norm_displaced_rel = normalize_rel_key(displaced_rel)
                    if norm_displaced_rel != normalize_rel_key(new_rel_code_path):
                        for k, inst in iter_installs_in_doc(
                            draft, root_id="user", include_removed=True
                        ):
                            rel = inst.get("rel_code_path")
                            if (
                                k != new_install_key
                                and isinstance(rel, str)
                                and rel
                                and normalize_rel_key(rel) == norm_displaced_rel
                            ):
                                popped = installs.pop(k, None)
                                if isinstance(popped, dict):
                                    displaced_installs.append((k, copy.deepcopy(popped)))
                installs[new_install_key] = new_install

                if request.autostart_approved is not None:
                    entry = draft["plugins"].setdefault(
                        plugin_id, make_default_plugin_entry()
                    )
                    entry["runtime"]["autostart_gate"] = (
                        "approved" if request.autostart_approved else "pending"
                    )
                    if track_alias_gate:
                        # Refresh can copy the pending gate to a yet-unknown runtime ID.
                        previous_alias_gates.update({
                            key: item["runtime"]["autostart_gate"]
                            for key, item in draft["plugins"].items()
                            if key.startswith(f"{plugin_id}_")
                        })
                    if disable_autostart:
                        source = runtime_override_key(plugin_id, new_manifest_path, conflicting=True)
                        # The install can write a scoped switch, and registry refresh
                        # can move the previous owner's bare switches before rollback.
                        owner = entry["runtime"].get("preference_source") or registered_source
                        for key in (source, owner):
                            if isinstance(key, str) and key.startswith(f"{plugin_id}:source:"):
                                previous_entries[key] = copy.deepcopy(draft["plugins"].get(key))
                        disable_installed_autostart_in_draft(
                            draft, plugin_id, source, registered_source=registered_source,
                        )

                if request.reset_permissions_on_channel_change:
                    if not isinstance(prev_install, Mapping):
                        source_changed = True
                    elif prev_install.get("channel") != request.channel:
                        source_changed = True
                    else:
                        prev_source = _source_identity(
                            prev_install.get("channel"),
                            prev_install.get("source_detail"),
                        )
                        new_source = _source_identity(
                            request.channel,
                            request.source_detail,
                        )
                        source_changed = (
                            prev_source is not None
                            and new_source is not None
                            and prev_source != new_source
                        )
                    if source_changed:
                        commit_perms_changed = _plugin_permissions.reset_permissions_for_source_change_in_draft(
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

            commit_future = asyncio.ensure_future(
                asyncio.to_thread(store.mutate, _apply_commit_flip)
            )
            try:
                await asyncio.shield(commit_future)
                committed = True
            except asyncio.CancelledError:
                while not commit_future.done():
                    try:
                        await asyncio.shield(commit_future)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                if not commit_future.cancelled() and commit_future.exception() is None:
                    committed = True
                raise

            if commit_perms_changed:
                _plugin_permissions.notify_permissions_changed(frozenset({plugin_id}))

            # ---- Phase 3: PostStart Verification ----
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
                new_host_started = True

            # ---- PostStart succeeded: migrate new profiles, revoke recovery, run GC ----
            if request.migrate_profiles:
                stage = "migrate_profiles"
                with suppress(ValueError):
                    profiles_path = (
                        resolve_plugin_layout(
                            plugin_id,
                            new_plugin_dir,
                            storage_root=self._runtime_data_root,
                        ).config_path.parent
                        / "profiles.toml"
                    )
                if profiles_path is not None:
                    profiles_existed_before = profiles_path.exists()
                migrate_profiles_future = asyncio.ensure_future(
                    asyncio.to_thread(
                        self._migrate_profiles,
                        plugin_id,
                        new_manifest_path,
                    )
                )
                await asyncio.shield(migrate_profiles_future)

            with suppress(Exception):
                self._revoke_hot_reload_recovery(plugin_id)

            # Point of no return: PostStart restart & profile migration have succeeded.
            # Why not os.walk old_plugin_dir before GC to detect partial deletion?
            # Once post-commit GC begins, the new generation is live and cancellation
            # must drain GC and settle forward rather than walking the old tree or rolling back.
            entered_post_commit_gc = True
            gc_report: GarbageCollectReport | None = None
            try:
                gc_future = asyncio.ensure_future(asyncio.to_thread(self.gc.run))
                gc_report = await asyncio.shield(gc_future)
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
            await _drain_shielded_future(migrate_profiles_future)
            await _drain_shielded_future(gc_future)

            if on_rollback_start is not None:
                with suppress(Exception):
                    on_rollback_start()

            recovered = True
            if committed:
                if entered_post_commit_gc:
                    if not isinstance(exc, Exception):
                        raise
                    raise InstallTransactionError(
                        stage=stage,
                        rollback_status="not_needed",
                        cause=exc,
                    ) from exc

                stopped_new_host = True
                if new_host_started:
                    stopped_new_host = False
                    try:
                        await self._stop_plugin(plugin_id)
                        stopped_new_host = True
                    except Exception as stop_exc:
                        recovered = False
                        logger.error(
                            "rollback failed to stop newly started plugin plugin_id={} err_type={}",
                            plugin_id,
                            type(stop_exc).__name__,
                        )

                if stopped_new_host:
                    # Single atomic RollbackFlip back to pre-commit HostStateStore snapshot
                    # only after confirming the newly started host is stopped.
                    now_iso = _utc_now_iso()
                    rollback_flip_succeeded = False
                    rollback_perms_changed = False
                    alias = None
                    if track_alias_gate:
                        alias = await asyncio.to_thread(
                            _registered_generation_alias, plugin_id, new_manifest_path,
                        )

                    def _apply_rollback_flip(draft: dict[str, Any]) -> None:
                        nonlocal rollback_perms_changed
                        before_perms = copy.deepcopy(
                            (draft["plugins"].get(plugin_id) or {}).get("permissions")
                            if isinstance(draft["plugins"].get(plugin_id), Mapping)
                            else None
                        )
                        installs = draft.setdefault("installs", {})
                        rollback_new_key = make_install_key("user", new_rel_code_path)
                        installs.pop(rollback_new_key, None)
                        if old_install_key is not None and old_install is not None:
                            installs[old_install_key] = copy.deepcopy(old_install)
                        for disp_key, disp_inst in displaced_installs:
                            if disp_key != rollback_new_key and disp_key not in installs:
                                installs[disp_key] = copy.deepcopy(disp_inst)
                        for key, previous in previous_entries.items():
                            if previous is not None:
                                draft["plugins"][key] = copy.deepcopy(previous)
                            else:
                                draft["plugins"].pop(key, None)
                        if alias is not None:
                            entry = draft["plugins"].get(alias)
                            if entry and entry["runtime"]["autostart_gate"] == "pending":
                                entry["runtime"]["autostart_gate"] = previous_alias_gates.get(alias, "none")
                                if alias not in previous_alias_gates and entry == make_default_plugin_entry():
                                    del draft["plugins"][alias]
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
                            _plugin_permissions.notify_permissions_changed(frozenset({plugin_id}))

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

                    if (
                        rollback_flip_succeeded
                        and migrate_profiles_future is not None
                        and profiles_path is not None
                        and profiles_existed_before is False
                    ):
                        try:
                            profiles_path.unlink(missing_ok=True)
                        except OSError as unlink_exc:
                            still_exists = True
                            with suppress(OSError):
                                still_exists = profiles_path.exists()
                            if still_exists:
                                recovered = False
                                logger.error(
                                    "rollback failed to remove newly created profiles.toml plugin_id={} err_type={}",
                                    plugin_id,
                                    type(unlink_exc).__name__,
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
        lifecycle_fallback: bool = False,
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
            elif lifecycle_fallback:
                resolved_config_path = await asyncio.to_thread(
                    _resolve_config_path_via_lifecycle_sync,
                    plugin_id,
                )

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
            plugin_still_active = False

            def _apply_uninstall_flip(draft: dict[str, Any]) -> None:
                nonlocal plugin_still_active
                uninstall_perm_affected_ids.clear()
                norm_old = normalize_rel_key(old_rel_code_path)
                installs = draft.setdefault("installs", {})

                affected_ids: set[str] = {plugin_id}
                keys_to_remove: list[str] = []
                for install_key, inst in iter_installs_in_doc(
                    draft, root_id="user", include_removed=True
                ):
                    rel = inst.get("rel_code_path")
                    if isinstance(rel, str) and rel and normalize_rel_key(rel) == norm_old:
                        keys_to_remove.append(install_key)
                        declared_id = str(inst.get("plugin_id") or "").strip()
                        if declared_id:
                            affected_ids.add(declared_id)

                for install_key in keys_to_remove:
                    installs.pop(install_key, None)

                still_active_user_pids: set[str] = set()
                retained_sources: set[str] = set()
                for _, inst in iter_installs_in_doc(draft, root_id="user", include_removed=False):
                    pid = str(inst.get("plugin_id") or "").strip()
                    if pid not in affected_ids:
                        continue
                    still_active_user_pids.add(pid)
                    # A newer generation in this root shares the same preference key.
                    try:
                        active_dir = catalog.resolve_rel_code_path(inst["rel_code_path"])
                    except ValueError:
                        continue
                    retained_sources.add(runtime_override_key(pid, active_dir / "plugin.toml", conflicting=True))
                plugin_still_active = plugin_id in still_active_user_pids

                for key in sorted(affected_ids):
                    source = runtime_override_key(key, resolved_plugin_dir / "plugin.toml", conflicting=True)
                    if source not in retained_sources:
                        clear_plugin_override_in_draft(draft, source)
                    if key in still_active_user_pids:
                        # A canonical copy can own the bare toggles even when
                        # another directory declares the same ID.
                        runtime = draft["plugins"].get(key, {}).get("runtime", {})
                        if source not in retained_sources and runtime.get("preference_source") == source:
                            clear_plugin_override_in_draft(draft, key)
                        continue
                    key_restores_builtin = (
                        restored_builtin
                        if key == plugin_id
                        else catalog.resolve_builtin_dir(key) is not None
                    )
                    if key_restores_builtin:
                        entry = draft["plugins"].setdefault(
                            key, make_default_plugin_entry()
                        )
                        runtime = entry.setdefault(
                            "runtime", make_default_runtime_entry()
                        )
                        runtime["autostart_gate"] = "approved"
                    else:
                        entry = draft["plugins"].get(key)
                        if isinstance(entry, dict):
                            runtime = entry["runtime"]
                            if runtime.get("preference_source") in (None, source):
                                # CLI installs in a subdirectory have a scoped
                                # preference but no managed installation record.
                                if runtime.get("autostart_gate") == "pending" and any(
                                    other != source and other.startswith(f"{key}:source:")
                                    for other in draft["plugins"]
                                ):
                                    clear_plugin_override_in_draft(draft, key)
                                else:
                                    entry["runtime"] = make_default_runtime_entry()
                            elif runtime.get("autostart_gate") == "approved":
                                # A pending gate can belong to the other copy.
                                # Resetting it to "none" would allow autostart.
                                runtime["autostart_gate"] = "none"

                    if _plugin_permissions.forget_permissions_in_draft(draft, key):
                        uninstall_perm_affected_ids.add(key)

                    forget_runtime_policy_plugin_in_draft(draft, key)

                    entry = draft["plugins"].get(key)
                    if isinstance(entry, dict) and entry == make_default_plugin_entry():
                        draft["plugins"].pop(key, None)

                enqueue_pending_gc_in_draft(
                    draft,
                    old_rel_code_path,
                    kind="code_gen",
                    now_iso=now_iso,
                )

            await asyncio.to_thread(store.mutate, _apply_uninstall_flip)
            if uninstall_perm_affected_ids:
                _plugin_permissions.notify_permissions_changed(frozenset(uninstall_perm_affected_ids))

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
        if not plugin_still_active:
            with suppress(Exception):
                await asyncio.to_thread(self._forget_consent, plugin_id)
            # A bundled plugin that is back keeps what was set for it.
            if not restored_builtin:
                with suppress(Exception):
                    await asyncio.to_thread(self._forget_push_exemption, plugin_id)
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


def build_installation_transaction(
    *,
    catalog: PluginCodeCatalog | None = None,
    host_state_store: HostStateStore | None = None,
    gc: PluginGarbageCollector | None = None,
) -> PluginInstallationTransaction:
    """Construct :class:`PluginInstallationTransaction` with live-bound runtime hooks."""
    return PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=host_state_store,
        gc=gc,
    )


UninstallPluginResult = UninstallTransactionResult
UninstallPluginError = UninstallTransactionError


def _resolve_config_path_via_lifecycle_sync(plugin_id: str) -> Path | None:
    """Fallback resolution for callers whose runtime metadata precedes catalog indexing."""
    try:
        from plugin.server.application.plugins.lifecycle_service import (
            _get_plugin_meta_sync,
            _resolve_plugin_config_path_sync,
        )

        meta = _get_plugin_meta_sync(plugin_id)
        if meta is None:
            return None
        return _resolve_plugin_config_path_sync(plugin_id, meta)
    except Exception:
        return None


async def uninstall_plugin(plugin_id: str) -> UninstallPluginResult:
    """Uninstall one managed user plugin via :class:`PluginInstallationTransaction`."""
    tx = PluginInstallationTransaction(catalog=PluginCodeCatalog())
    return await tx.uninstall(
        plugin_id,
        verify_ownership=True,
        lifecycle_fallback=True,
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
    "UninstallPluginError",
    "UninstallPluginResult",
    "UninstallTransactionError",
    "UninstallTransactionResult",
    "build_installation_transaction",
    "evict_replaced_plugin_modules",
    "plugin_is_running",
    "revoke_hot_reload_recovery",
    "start_plugin",
    "stop_plugin",
    "uninstall_plugin",
    "validate_generation_manifest",
]
