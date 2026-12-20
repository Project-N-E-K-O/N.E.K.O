"""Compatibility imports for the Market archive preview API."""

from plugin.server.application.plugins.market_install.preview import (
    InstalledUpgradeInputs,
    MarketUpgradePreview,
    PermissionChange,
    build_upgrade_preview,
)

__all__ = ["InstalledUpgradeInputs", "MarketUpgradePreview", "PermissionChange", "build_upgrade_preview"]
