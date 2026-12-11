"""Server re-export shim for :mod:`plugin.core.config_fingerprint`."""

from __future__ import annotations

from plugin.core.config_fingerprint import canonicalize_config, fingerprint_config

__all__ = ["canonicalize_config", "fingerprint_config"]
