"""Server re-export shim for :mod:`plugin.core.config_merge`."""

from __future__ import annotations

from plugin.core.config_merge import (
    DELETE_MARKER,
    RESERVED_TOP_LEVEL_SECTIONS,
    deep_merge,
    strip_reserved_sections,
)

__all__ = [
    "DELETE_MARKER",
    "RESERVED_TOP_LEVEL_SECTIONS",
    "deep_merge",
    "strip_reserved_sections",
]
