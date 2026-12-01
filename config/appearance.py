"""Host-owned opt-in for the private theme provider.

Market installs can match either the approved listing ID or the approved
package SHA-256, even when both are configured. Imported packages must match
the approved SHA-256.
"""

import os
import re

_APPROVED_PACKAGE = "NEKO_THEME_STUDIO_APPROVED_PACKAGE_SHA256"
_APPROVED_MARKET_ID = "NEKO_THEME_STUDIO_APPROVED_MARKET_ID"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MARKET_ID = re.compile(r"[1-9][0-9]*")


def approved_theme_package_sha256() -> str | None:
    value = os.getenv(_APPROVED_PACKAGE, "").strip().lower()
    return value if _DIGEST.fullmatch(value) else None


def approved_theme_market_id() -> str | None:
    """Return the approved listing ID in the host's configured Market."""
    value = os.getenv(_APPROVED_MARKET_ID, "").strip()
    return value if _MARKET_ID.fullmatch(value) else None


def private_appearance_enabled() -> bool:
    return approved_theme_market_id() is not None or approved_theme_package_sha256() is not None
