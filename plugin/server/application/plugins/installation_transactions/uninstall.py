"""Transactional uninstall backed by :class:`PluginInstallationTransaction`.

All legacy ``.uninstall-backups``, ``committed.json``, and
``package_profile_cleanup.json`` multi-file saga machinery has been removed in
favor of a single atomic :meth:`HostStateStore.mutate` flip + ``pending_gc``
collection via :class:`PluginGarbageCollector`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from plugin.logging_config import get_logger
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.gc import PluginGarbageCollector
from plugin.server.application.plugins.installation_transactions.transaction import (
    FilesystemRollback,
    PluginInstallationTransaction,
    PreferenceAction,
    RuntimeRestart,
    UninstallTransactionError,
    UninstallTransactionResult,
)

logger = get_logger("server.application.plugins.installation_transactions.uninstall")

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


# Stage D2 cleanup shim: kept so lifecycle_service.py / lifecycle.py imports do
# not break mid-wave before Stage D2 switches startup directly to PluginGarbageCollector.
def retry_deferred_profile_cleanup_sync() -> int:
    """No-op Stage D2 shim (``package_profile_cleanup.json`` was removed)."""
    return 0


# Stage D2 cleanup shim: delegates directly to PluginGarbageCollector().run().
def retry_deferred_plugin_code_cleanup_sync() -> int:
    """Stage D2 shim forwarding deferred code cleanup to :class:`PluginGarbageCollector`."""
    try:
        report = PluginGarbageCollector().run()
        return report.total_deleted
    except Exception as exc:
        logger.warning("uninstall: GC cleanup shim failed: {}", exc)
        return 0


__all__ = [
    "FilesystemRollback",
    "PreferenceAction",
    "RuntimeRestart",
    "UninstallPluginError",
    "UninstallPluginResult",
    "retry_deferred_plugin_code_cleanup_sync",
    "retry_deferred_profile_cleanup_sync",
    "uninstall_plugin",
]
