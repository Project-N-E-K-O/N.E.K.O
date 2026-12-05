"""Transactional uninstall backed by :class:`PluginInstallationTransaction`.

Uninstall flips active install state atomically in :class:`HostStateStore` and
enqueues displaced user generations into ``pending_gc`` for
:class:`PluginGarbageCollector`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.installation_transactions.transaction import (
    FilesystemRollback,
    PluginInstallationTransaction,
    PreferenceAction,
    RuntimeRestart,
    UninstallTransactionError,
    UninstallTransactionResult,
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
    catalog = PluginCodeCatalog()
    active_dir = await asyncio.to_thread(
        catalog.resolve_active_dir,
        plugin_id,
        include_projects=False,
    )
    config_path: Path | None = (
        active_dir / "plugin.toml" if active_dir is not None else None
    )
    if config_path is None:
        config_path = await asyncio.to_thread(
            _resolve_config_path_via_lifecycle_sync,
            plugin_id,
        )
    tx = PluginInstallationTransaction(catalog=catalog)
    return await tx.uninstall(
        plugin_id,
        config_path=config_path,
        verify_ownership=True,
    )


__all__ = [
    "FilesystemRollback",
    "PreferenceAction",
    "RuntimeRestart",
    "UninstallPluginError",
    "UninstallPluginResult",
    "uninstall_plugin",
]
