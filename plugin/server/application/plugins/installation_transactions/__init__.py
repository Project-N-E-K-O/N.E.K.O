"""Transaction primitives for plugin installation lifecycle operations."""

from .manual_takeover import (
    is_manual_takeover_entry,
    local_manual_takeover_confirmation_token,
    manual_takeover_snapshot_sha256,
)
from .ownership import (
    UninstallOwnershipError,
    can_neko_uninstall,
    require_uninstall_ownership_for_host_state,
)
from .transaction import (
    FilesystemRollback,
    InstallTransactionError,
    InstallTransactionRequest,
    InstallTransactionResult,
    PluginInstallationTransaction,
    PreferenceAction,
    RollbackStatus,
    RuntimeRestart,
    UninstallTransactionError,
    UninstallTransactionResult,
    build_installation_transaction,
    evict_replaced_plugin_modules,
    plugin_is_running,
    revoke_hot_reload_recovery,
    start_plugin,
    stop_plugin,
    validate_generation_manifest,
)
from .uninstall import (
    UninstallPluginError,
    UninstallPluginResult,
    uninstall_plugin,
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
    "UninstallOwnershipError",
    "UninstallPluginError",
    "UninstallPluginResult",
    "UninstallTransactionError",
    "UninstallTransactionResult",
    "build_installation_transaction",
    "can_neko_uninstall",
    "evict_replaced_plugin_modules",
    "is_manual_takeover_entry",
    "local_manual_takeover_confirmation_token",
    "manual_takeover_snapshot_sha256",
    "plugin_is_running",
    "require_uninstall_ownership_for_host_state",
    "revoke_hot_reload_recovery",
    "start_plugin",
    "stop_plugin",
    "uninstall_plugin",
    "validate_generation_manifest",
]
