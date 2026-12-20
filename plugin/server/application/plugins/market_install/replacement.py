"""Validate a Market replacement under the same operation lock as local imports."""

from __future__ import annotations

import asyncio
import dataclasses
import secrets
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from plugin.core.plugin_layout import PluginLayout
from plugin.server.application.install_source import InstallSourceManager, LockEntry
from plugin.server.application.plugin_cli.paths import PluginCliPathPolicy
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.installation_transactions import (
    InstallTransactionRequest,
    InstallTransactionResult,
    build_installation_transaction,
    is_manual_takeover_entry,
)
from plugin.server.application.plugins.operation_lock import serialized_plugin_operation
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.host_state_store import HostStateStore, get_host_state_store

from .preview import InstalledUpgradeInputs
from .source import _find_active_user_entry, _market_entry_fingerprint
from .tasks import _TaskError


def make_market_replacement(
    *,
    bind_permission: Callable[[str, LockEntry], object],
    read_manual_snapshot: Callable[..., str],
    notify: Callable[[dict[str, Any]], Awaitable[object]],
) -> Callable[..., Awaitable[InstallTransactionResult]]:
    """Bind host operations once, keeping all revalidation within the plugin lock."""

    @serialized_plugin_operation
    async def _replace_market_plugin_transaction(
        *,
        manager: InstallSourceManager,
        expected_plugin_id: str,
        original_entry: LockEntry,
        original_entry_fingerprint: tuple[object, ...],
        installed_package_id: str,
        plugin_dir: Path,
        layout: PluginLayout,
        prepare_payload: Callable[[Path], Awaitable[dict[str, Any]]],
        transaction_request: InstallTransactionRequest,
        catalog: PluginCodeCatalog | None = None,
        host_state_store: HostStateStore | None = None,
        post_commit_validate_channel: Callable[[Path], Awaitable[None]] | None = None,
        on_rollback_start: Callable[[], None] | None = None,
        manual_snapshot_sha256: str = "",
        preview_inputs: InstalledUpgradeInputs | None = None,
    ) -> InstallTransactionResult:
        """Revalidate and replace under the shared plugin filesystem lock."""

        _ = layout
        reload_install_source = getattr(manager, "load", None)
        if callable(reload_install_source):
            await asyncio.to_thread(reload_install_source)
        active_entry = _find_active_user_entry(manager, expected_plugin_id)
        original_is_manual = is_manual_takeover_entry(original_entry)
        if active_entry is None or (
            active_entry.plugin_id != original_entry.plugin_id
            or active_entry.directory_name != original_entry.directory_name
            or (
                not original_is_manual
                and (getattr(active_entry, "package_id", "") or active_entry.plugin_id)
                != installed_package_id
            )
            or _market_entry_fingerprint(active_entry) != original_entry_fingerprint
        ):
            raise _TaskError(
                code="plugin_upgrade_plan_changed",
                message="plugin installation changed while the package was downloading",
                http_status=409,
            )
        if preview_inputs is not None:
            try:
                live_inputs = await asyncio.to_thread(InstalledUpgradeInputs.read, plugin_dir)
            except (OSError, ValueError):
                live_inputs = None
            if live_inputs != preview_inputs:
                raise _TaskError(
                    code="plugin_upgrade_plan_changed",
                    message="Installed plugin metadata changed after the upgrade preview",
                    http_status=409,
                )
        if original_is_manual:
            live_snapshot = await asyncio.to_thread(
                read_manual_snapshot,
                entry=active_entry,
                target_dir=plugin_dir,
            )
            if not manual_snapshot_sha256 or not secrets.compare_digest(
                manual_snapshot_sha256,
                live_snapshot,
            ):
                raise _TaskError(
                    code="manual_takeover_plan_changed",
                    message="manual plugin changed after takeover confirmation",
                    http_status=409,
                )

            async def validate_manual_backup(backup_dir: Path) -> None:
                staged_snapshot = await asyncio.to_thread(
                    read_manual_snapshot,
                    entry=active_entry,
                    target_dir=backup_dir,
                )
                if not secrets.compare_digest(
                    manual_snapshot_sha256,
                    staged_snapshot,
                ):
                    raise ServerDomainError(
                        code="MANUAL_TAKEOVER_PLAN_CHANGED",
                        message="manual plugin changed while it was being stopped",
                        status_code=409,
                    )

        else:
            validate_manual_backup = None
        # Before anything changes: a grant record without a source yet is bound
        # to the source of the entry validated above (not looked up again), so
        # the Market source recorded for the new package is a source change
        # rather than a first binding. A failed save, or an incomplete entry with
        # a source-less grant, stops the replacement here, unchanged.
        try:
            await asyncio.to_thread(
                bind_permission, active_entry.plugin_id, active_entry
            )
        except ServerDomainError as exc:
            raise _TaskError(
                code=exc.code.lower(),
                message=exc.message,
                http_status=exc.status_code,
            ) from exc

        resolved_store = host_state_store
        if resolved_store is None:
            mgr_store = getattr(manager, "host_state_store", None)
            resolved_store = (
                mgr_store if isinstance(mgr_store, HostStateStore) else get_host_state_store()
            )
        resolved_catalog = catalog
        if resolved_catalog is None:
            policy = PluginCliPathPolicy.from_settings()
            resolved_catalog = PluginCodeCatalog(
                user_exec_root=policy.user_plugins_root,
                builtin_root=policy.builtin_plugins_root,
                host_state_store=resolved_store,
            )

        old_rel_code_path: str | None = None
        if plugin_dir.is_dir() and await asyncio.to_thread(
            resolved_catalog.is_user_managed_code_path,
            plugin_dir,
        ):
            with suppress(ValueError):
                _, old_rel_code_path = await asyncio.to_thread(
                    resolved_catalog.rel_code_path_for,
                    plugin_dir,
                )

        async def _post_stop_pre_commit(_new_plugin_dir: Path) -> None:
            if original_is_manual and validate_manual_backup is not None:
                await validate_manual_backup(plugin_dir)

        effective_request = (
            dataclasses.replace(transaction_request, displaced_rel_code_path=old_rel_code_path)
            if old_rel_code_path is not None and transaction_request.displaced_rel_code_path is None
            else transaction_request
        )

        tx = build_installation_transaction(
            catalog=resolved_catalog,
            host_state_store=resolved_store,
        )
        try:
            result = await tx.install_or_replace(
                effective_request,
                prepare_payload=prepare_payload,
                post_stop_pre_commit=_post_stop_pre_commit if original_is_manual else None,
                post_commit_validate=post_commit_validate_channel,
                on_rollback_start=on_rollback_start,
            )
        finally:
            if callable(reload_install_source) and isinstance(
                getattr(manager, "host_state_store", None), HostStateStore
            ):
                with suppress(Exception):
                    await asyncio.to_thread(reload_install_source)

        await notify(dict(result.payload_result))
        return result

    return _replace_market_plugin_transaction
