"""Host-owned opt-in for the private theme provider."""

import os
import re

_APPROVED_PACKAGE = "NEKO_THEME_STUDIO_APPROVED_PACKAGE_SHA256"
_DIGEST = re.compile(r"[0-9a-f]{64}")


def approved_theme_package_sha256() -> str | None:
    value = os.getenv(_APPROVED_PACKAGE, "").strip().lower()
    return value if _DIGEST.fullmatch(value) else None
