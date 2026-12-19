"""Explicit host switches. Importing this module starts no services."""

from __future__ import annotations

import os

from config.session_settings import role_runtime_enabled as enabled


def browser_extension() -> str | None:
    if enabled() and os.getenv("NEKO_BROWSER_VIEWING") == "1":
        value = os.getenv("NEKO_BROWSER_COMPANION_EXTENSION_ID", "")
        if len(value) == 32 and all("a" <= c <= "p" for c in value):
            return value
    return None


def intent_enabled() -> bool:
    return enabled() and os.getenv("NEKO_INTENT_DECISIONS") == "1"


def deliberation_enabled() -> bool:
    return enabled() and os.getenv("NEKO_DELIBERATION") == "1"


def proposals_enabled() -> bool:
    return deliberation_enabled() and os.getenv("NEKO_DELIBERATION_PROPOSALS") == "1"


_reasoner_factory = None


def configure_reasoner_factory(factory) -> None:
    """Install a lazy factory or reset it with None. It must not retain role state."""
    if factory is not None and not callable(factory):
        raise TypeError("Expected a reasoner factory")
    global _reasoner_factory
    _reasoner_factory = factory


def has_reasoner_factory() -> bool:
    """An installed host may intentionally decline a role or be temporarily unavailable."""
    return _reasoner_factory is not None


def configured_reasoner():
    factory = _reasoner_factory
    if not deliberation_enabled() or factory is None or os.getenv("NEKO_OFFLINE_REVIEW") == "1":
        return None
    return factory()
