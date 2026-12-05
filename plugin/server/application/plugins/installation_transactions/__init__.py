"""Transaction primitives for plugin installation lifecycle operations."""

from .manual_takeover import (
    is_manual_takeover_entry,
    local_manual_takeover_confirmation_token,
    manual_takeover_snapshot_sha256,
)
from .ownership import (
    UninstallOwnershipError,
    can_neko_uninstall,
    require_uninstall_ownership,
    require_uninstall_ownership_for_host_state,
)
from .replace import ReplacePluginError, ReplacePluginResult, replace_plugin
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
    validate_generation_manifest,
)
from .uninstall import (
    UninstallPluginError,
    UninstallPluginResult,
    retry_deferred_plugin_code_cleanup_sync,
    retry_deferred_profile_cleanup_sync,
    uninstall_plugin,
)

__all__ = [
    "FilesystemRollback",
    "InstallTransactionError",
    "InstallTransactionRequest",
    "InstallTransactionResult",
    "PluginInstallationTransaction",
    "PreferenceAction",
    "ReplacePluginError",
    "ReplacePluginResult",
    "RollbackStatus",
    "RuntimeRestart",
    "UninstallOwnershipError",
    "UninstallPluginError",
    "UninstallPluginResult",
    "UninstallTransactionError",
    "UninstallTransactionResult",
    "can_neko_uninstall",
    "is_manual_takeover_entry",
    "local_manual_takeover_confirmation_token",
    "manual_takeover_snapshot_sha256",
    "replace_plugin",
    "require_uninstall_ownership",
    "require_uninstall_ownership_for_host_state",
    "retry_deferred_plugin_code_cleanup_sync",
    "retry_deferred_profile_cleanup_sync",
    "uninstall_plugin",
    "validate_generation_manifest",
]
