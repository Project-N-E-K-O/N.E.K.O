# Copyright 2025-2026 Project N.E.K.O. Team
# SPDX-License-Identifier: Apache-2.0
"""Local confirmation copy for one new capture. Never render capture arguments."""

from utils.locale_text import get_locale_text

_KEYS = {
    "overview": "screenOverview",
    "overview_region": "screenOverviewRegion",
    "window": "screenWindow",
}


def question(
    operation: str, language: str | None, role_name: str, *, window_number: int | None = None,
) -> str:
    """Use a fixed scope per operation. An empty translation cannot be offered."""
    if operation not in _KEYS:
        raise ValueError("Unsupported screen capture operation")
    if not isinstance(role_name, str) or not role_name.strip():
        return ""
    if operation == "window":
        # The overview lists up to 80 windows. Accept only a one-based position.
        if type(window_number) is not int or not 1 <= window_number <= 80:
            return ""
    elif window_number is not None:
        return ""
    template = get_locale_text(language, "companionSession.intentConfirm." + _KEYS[operation], "")
    if template.count("{role}") != 1 or (operation == "window" and template.count("{window_number}") != 1):
        return ""
    # Both confirmation views render plain text. Only the locale is a template.
    return template.format(role=role_name, window_number=window_number)
