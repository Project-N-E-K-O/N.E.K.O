"""Plugin replacement transaction built on :class:`PluginInstallationTransaction`.

Legacy ``.upgrade-backups``, ``_carry_over_locked_vendor``, and
``_restore_manifest_adjacent_profiles`` have been removed:
* Legacy profiles are migrated once into ``state_dir/config/`` via
  :func:`migrate_profiles_to_state_dir`.
* External locked dependencies live in ``.v/<vendor_key>/`` and are bound via
  ``HostStateStore`` without copying into ``installed_dir``.
* Generation-based callers pass ``request`` + ``prepare_payload`` directly to
  :class:`PluginInstallationTransaction`. Legacy callers still passing a
  zero-arg ``install_new`` targeting ``layout.installed_dir`` are served via a
  compact generation swap helper until Stage D2 migrates them.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
import functools
import os
from pathlib import Path
import shutil
from typing import Any

from plugin import settings
from plugin.core.plugin_layout import PluginLayout
from plugin.logging_config import get_logger
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.gc import (
    PluginGarbageCollector,
    enqueue_pending_gc_in_draft,
)
from plugin.server.application.plugins.installation_transactions.transaction import (
    InstallTransactionError,
    InstallTransactionRequest,
    PluginInstallationTransaction,
    validate_generation_manifest,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.config_paths import ensure_plugin_layout_runtime_config
from plugin.server.infrastructure.config_profiles_write import (
    migrate_profiles_to_state_dir,
)
from plugin.server.infrastructure.host_state_store import get_host_state_store
from plugin.settings import get_plugin_state_root
from plugin.utils.long_path import replace_long, rmtree_long, to_long_path

logger = get_logger("server.application.plugins.installation_transactions.replace")


@dataclass(frozen=True, slots=True)
class ReplacePluginResult:
    restarted: bool
    rollback_status: str
    install_result: dict[str, object]
    backup_dir: Path | None = None
    rel_code_path: str | None = None
    plugin_dir: Path | None = None


class ReplacePluginError(RuntimeError):
    def __init__(self, *, stage: str, rollback_status: str, cause: Exception) -> None:
        super().__init__(f"{stage} failed: {cause}")
        self.stage = stage
        self.rollback_status = rollback_status
        self.cause = cause


async def _plugin_is_running(plugin_id: str) -> bool:
    if not plugin_id:
        return False
    from plugin.server.application.plugins.lifecycle_service import _plugin_is_running_sync

    return await asyncio.to_thread(_plugin_is_running_sync, plugin_id)


async def _stop_plugin(plugin_id: str) -> None:
    if not plugin_id:
        return
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

    try:
        await PluginLifecycleService().stop_plugin(plugin_id)
    except ServerDomainError as exc:
        if getattr(exc, "code", None) == "PLUGIN_NOT_RUNNING":
            return
        raise


async def _start_plugin(plugin_id: str) -> None:
    if not plugin_id:
        return
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

    await PluginLifecycleService().start_plugin(plugin_id)


def _revoke_hot_reload_recovery(plugin_id: str) -> None:
    from plugin.server.application.plugins.lifecycle_service import (
        revoke_hot_reload_recovery,
    )

    revoke_hot_reload_recovery(plugin_id)


def _snapshot_permissions(plugin_id: str):
    from plugin.server.application.plugins.permission_service import (
        PermissionSnapshot,
        snapshot_permissions,
    )

    if not plugin_id:
        return PermissionSnapshot("unusable")
    return snapshot_permissions(plugin_id)


def _drop_grants(plugin_id: str) -> bool:
    from plugin.server.application.plugins.permission_service import forget_plugin_grants

    return forget_plugin_grants((plugin_id,))


def _evict_replaced_plugin_modules(plugin_id: str) -> None:
    from plugin.core.host import evict_cached_plugin_modules
    from plugin.sdk.shared.i18n import clear_plugin_i18n_cache

    evict_cached_plugin_modules(plugin_id)
    clear_plugin_i18n_cache()


def _needs_lock_dependencies(target_dir: Path, *, plugin_id: str | None = None) -> bool:
    from plugin.server.application.plugin_lock_dependencies import dependencies_pending

    return dependencies_pending(target_dir, plugin_id=plugin_id)


def _path_is_within(path: Path, root: Path) -> bool:
    resolved_path = path.resolve(strict=False)
    resolved_root = root.resolve(strict=False)
    return resolved_path == resolved_root or resolved_root in resolved_path.parents


def _validate_replacement_targets(
    targets: tuple[Path, ...],
    *,
    state_root: Path | None = None,
) -> None:
    resolved_targets = tuple(target.resolve(strict=False) for target in targets)
    overlapping: set[Path] = set()
    for index, target in enumerate(resolved_targets):
        for other in resolved_targets[index + 1 :]:
            if target == other or target in other.parents or other in target.parents:
                overlapping.update((target, other))
    if overlapping:
        raise ValueError(
            "plugin replacement targets must be distinct and non-overlapping: "
            + ", ".join(str(path) for path in sorted(overlapping, key=str))
        )

    state_roots = {get_plugin_state_root().resolve(strict=False)}
    if state_root is not None:
        state_roots.add(state_root.resolve(strict=False))
    forbidden = [
        target
        for target in targets
        if any(
            _path_is_within(target, root) or _path_is_within(root, target)
            for root in state_roots
        )
    ]
    if forbidden:
        raise ValueError(
            "plugin persistent state paths cannot be replacement targets: "
            + ", ".join(str(path) for path in forbidden)
        )

    builtin_root = Path(settings.BUILTIN_PLUGIN_CONFIG_ROOT).resolve(strict=False)
    immutable = [
        target
        for target in targets
        if _path_is_within(target, builtin_root) or _path_is_within(builtin_root, target)
    ]
    if immutable:
        raise ValueError(
            "immutable builtin plugin paths cannot be replacement targets: "
            + ", ".join(str(path) for path in immutable)
        )


def _notify_rollback_start(callback: Callable[[], None] | None) -> None:
    if callback is None:
        return
    with suppress(Exception):
        callback()


async def _merge_directory_contents(source_dir: Path, target_dir: Path) -> None:
    if not source_dir.exists():
        return
    if not source_dir.is_dir():
        raise NotADirectoryError(source_dir)
    await asyncio.to_thread(os.makedirs, to_long_path(target_dir), exist_ok=True)
    await asyncio.to_thread(
        shutil.copytree,
        to_long_path(source_dir),
        to_long_path(target_dir),
        dirs_exist_ok=True,
    )


async def replace_plugin(
    *,
    layout: PluginLayout,
    install_new: Callable[[], Awaitable[dict[str, object]]] | None = None,
    prepare_payload: Callable[[Path], Awaitable[dict[str, Any]]] | None = None,
    transaction_request: InstallTransactionRequest | None = None,
    additional_targets: tuple[Path, ...] = (),
    preserve_targets: tuple[Path, ...] = (),
    initialize_runtime_config: bool = True,
    install_changed_permissions: Callable[[], bool] | None = None,
    restore_source_before_restart: Callable[[], Awaitable[bool]] | None = None,
    validate_backup: Callable[[Path], Awaitable[None]] | None = None,
    validate_channel_specific: Callable[[], Awaitable[None]] | None = None,
    on_rollback_start: Callable[[], None] | None = None,
) -> ReplacePluginResult:
    """Replace an installed user plugin.

    When ``prepare_payload`` and ``transaction_request`` are supplied (Stage D2+
    generation flow), delegates directly to
    :meth:`PluginInstallationTransaction.install_or_replace`.

    Legacy callers still passing zero-arg ``install_new`` are supported without
    creating ``.upgrade-backups`` or copying legacy profiles/``vendor/`` back
    into ``installed_dir`` (profiles migrate into ``state_dir/config/``).
    """
    plugin_id = layout.plugin_id
    target_dir = layout.installed_dir
    if not plugin_id:
        raise ValueError("plugin replacement requires a plugin id")

    # Fast path: unified 2-phase generation transaction
    if prepare_payload is not None and transaction_request is not None:
        tx = PluginInstallationTransaction()

        async def _channel_validator(_new_dir: Path) -> None:
            if validate_channel_specific is not None:
                await validate_channel_specific()

        try:
            tx_result = await tx.install_or_replace(
                transaction_request,
                prepare_payload=prepare_payload,
                validate_channel_specific=_channel_validator if validate_channel_specific else None,
                on_rollback_start=on_rollback_start,
            )
        except InstallTransactionError as exc:
            raise ReplacePluginError(
                stage=exc.stage,
                rollback_status=exc.rollback_status,
                cause=exc.cause,
            ) from exc
        return ReplacePluginResult(
            restarted=tx_result.restarted,
            rollback_status=tx_result.rollback_status,
            install_result=dict(tx_result.payload_result),
            backup_dir=None,
            rel_code_path=tx_result.rel_code_path,
            plugin_dir=tx_result.plugin_dir,
        )

    # Compatibility transition path for Stage D1 callers passing zero-arg install_new
    if install_new is None:
        raise ValueError("replace_plugin requires either install_new or (prepare_payload, transaction_request)")
    if not target_dir.is_dir():
        raise FileNotFoundError(f"installed plugin directory is missing: {target_dir.name}")
    targets = (target_dir, *additional_targets)
    if any(target not in targets for target in preserve_targets):
        raise ValueError("preserve targets must also be replacement targets")
    _validate_replacement_targets(
        targets,
        state_root=layout.data_dir.parent.parent,
    )

    if initialize_runtime_config:
        await asyncio.to_thread(ensure_plugin_layout_runtime_config, layout)
    if (target_dir / "plugin.toml").is_file():
        with suppress(Exception):
            await asyncio.to_thread(
                migrate_profiles_to_state_dir,
                plugin_id,
                manifest_path=layout.manifest_path,
            )

    permissions_before = await asyncio.to_thread(_snapshot_permissions, plugin_id)
    was_running = await _plugin_is_running(plugin_id)
    if was_running:
        await _stop_plugin(plugin_id)

    # Stage displaced old directory under compact .g/<8hex>/<plugin_id> (no .upgrade-backups).
    catalog = PluginCodeCatalog()
    staged_rel_path, staged_old_dir = await asyncio.to_thread(
        catalog.allocate_generation_dir,
        plugin_id,
        create=False,
    )
    staged_moved = False
    try:
        await asyncio.to_thread(os.makedirs, to_long_path(staged_old_dir.parent), exist_ok=True)
        await asyncio.to_thread(replace_long, target_dir, staged_old_dir)
        staged_moved = True
    except Exception as exc:
        _notify_rollback_start(on_rollback_start)
        recovered = True
        if was_running:
            try:
                await _start_plugin(plugin_id)
            except Exception:
                recovered = False
        raise ReplacePluginError(
            stage="stage_previous",
            rollback_status="completed" if recovered else "incomplete",
            cause=exc,
        ) from exc

    stage = "backup_validation"
    try:
        if validate_backup is not None:
            await validate_backup(staged_old_dir)
        stage = "install"
        install_result = await install_new()
        stage = "validate"
        await asyncio.to_thread(validate_generation_manifest, plugin_id, target_dir)
        if validate_channel_specific is not None:
            await validate_channel_specific()
        if target_dir in preserve_targets:
            stage = "preserve"
            await _merge_directory_contents(staged_old_dir, target_dir)
        if (target_dir / "plugin.toml").is_file():
            with suppress(Exception):
                await asyncio.to_thread(
                    migrate_profiles_to_state_dir,
                    plugin_id,
                    manifest_path=target_dir / "plugin.toml",
                )
        stage = "invalidate_cache"
        await asyncio.to_thread(_evict_replaced_plugin_modules, plugin_id)
        restarted = was_running and not await asyncio.to_thread(
            _needs_lock_dependencies,
            target_dir,
            plugin_id=plugin_id,
        )
        if restarted:
            stage = "restart"
            await _start_plugin(plugin_id)

        _revoke_hot_reload_recovery(plugin_id)

        # PostStart succeeded: enqueue displaced generation for GC and collect best-effort.
        stage = "cleanup"
        try:
            store = get_host_state_store()
            if not store.corrupt_locked:
                await asyncio.to_thread(
                    store.mutate,
                    lambda draft: enqueue_pending_gc_in_draft(
                        draft,
                        staged_rel_path,
                        kind="code_gen",
                    ),
                )
                await asyncio.to_thread(PluginGarbageCollector(catalog=catalog, host_state_store=store).run)
            else:
                await asyncio.to_thread(rmtree_long, staged_old_dir.parent, ignore_errors=True)
        except Exception as cleanup_exc:
            logger.warning(
                "post-replace GC failed (will retry on startup) plugin_id={} err_type={}",
                plugin_id,
                type(cleanup_exc).__name__,
            )

        return ReplacePluginResult(
            restarted=restarted,
            rollback_status="not_needed",
            install_result=install_result,
            backup_dir=staged_old_dir,
            plugin_dir=target_dir,
        )
    except Exception as exc:
        _notify_rollback_start(on_rollback_start)
        restored = True
        code_restored = True
        if staged_moved:
            try:
                if os.path.lexists(to_long_path(target_dir)):
                    await asyncio.to_thread(rmtree_long, target_dir)
                await asyncio.to_thread(replace_long, staged_old_dir, target_dir)
                with suppress(OSError):
                    os.rmdir(to_long_path(staged_old_dir.parent))
            except Exception as restore_exc:
                restored = False
                code_restored = False
                logger.error(
                    "plugin replacement rollback restore failed plugin_id={} err_type={}",
                    plugin_id,
                    type(restore_exc).__name__,
                )
        try:
            await asyncio.to_thread(_evict_replaced_plugin_modules, plugin_id)
        except Exception:
            restored = False

        source_restored = True
        if restore_source_before_restart is not None:
            if code_restored:
                try:
                    source_restored = bool(await restore_source_before_restart())
                except Exception:
                    source_restored = False
            else:
                source_restored = False
            if not source_restored:
                restored = False

        if code_restored and not await asyncio.to_thread(
            functools.partial(
                permissions_before.restore,
                plugin_id,
                store_may_have_changed=was_running
                or (
                    install_changed_permissions is not None
                    and install_changed_permissions()
                ),
            )
        ):
            restored = False

        if was_running and code_restored and source_restored:
            try:
                await _start_plugin(plugin_id)
            except Exception:
                restored = False
        elif was_running:
            restored = False

        if not code_restored:
            _revoke_hot_reload_recovery(plugin_id)
            await asyncio.to_thread(_drop_grants, plugin_id)

        raise ReplacePluginError(
            stage=stage,
            rollback_status="completed" if restored else "incomplete",
            cause=exc,
        ) from exc


__all__ = [
    "ReplacePluginError",
    "ReplacePluginResult",
    "replace_plugin",
]
