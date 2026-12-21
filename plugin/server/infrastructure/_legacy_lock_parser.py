# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Tolerant parser for legacy ``plugins.lock.json`` (schema v1/v2) documents.

Used exclusively by :mod:`plugin.server.infrastructure.legacy_host_state_import`
for one-time migration into ``plugin_host_state.json``, while also exporting
shared timestamp and ``source_detail`` coercion helpers for
:mod:`plugin.server.application.install_source.manager`.

This module intentionally has **zero** imports from ``plugin.server.application``
to keep dependency direction strictly ``domain <- infrastructure <- application``.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from typing import Any

_TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
_LEGAL_CHANNELS = frozenset({"builtin", "manual", "imported", "market"})
_LEGAL_REASONS = frozenset({"user_requested", "auto_dependency"})
_LEGAL_ROOT_IDS = frozenset({"builtin", "user"})
_HEX_CHARS = frozenset("0123456789abcdef")


class LegacyLockParseError(Exception):
    """Structured parse error raised on fatal legacy ``plugins.lock.json`` failures."""

    def __init__(
        self,
        code: str,
        message: str = "",
        *,
        found_version: int | None = None,
    ) -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.found_version = found_version


def normalize_ts(value: Any, *, now: str) -> str:
    """Normalize a timestamp into UTC ``%Y-%m-%dT%H:%M:%S.%fZ``, else *now*."""
    if not isinstance(value, str):
        return now
    raw = value.strip()
    if not raw:
        return now
    candidate = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(candidate)
    except (ValueError, TypeError):
        return now
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        try:
            parsed = parsed.astimezone(timezone.utc)
        except (ValueError, OverflowError, OSError):
            return now
    try:
        return parsed.strftime(_TS_FORMAT)
    except (ValueError, OverflowError):
        return now


def coerce_non_empty_str(raw: Any, default: str = "") -> tuple[str, bool]:
    """Coerce *raw* to a non-empty string; return ``(value, is_valid_non_empty)``."""
    if isinstance(raw, str) and raw != "":
        return raw, True
    return default, False


def coerce_optional_str(raw: Any, default: str | None = None) -> tuple[str | None, bool]:
    """Coerce *raw* to ``None`` or a non-empty string."""
    if raw is None:
        return default, True
    if isinstance(raw, str):
        if raw != "":
            return raw, True
        return default, True
    return default, False


def coerce_sha256(raw: Any, *, allow_empty: bool = True) -> tuple[str, bool]:
    """Coerce a 64-char hex SHA-256 string (case-folded to lowercase)."""
    if raw is None:
        return "", allow_empty
    if isinstance(raw, str):
        stripped = raw.strip().lower()
        if not stripped:
            return "", allow_empty
        if len(stripped) == 64 and all(ch in _HEX_CHARS for ch in stripped):
            return stripped, True
    return "", False


def coerce_release_channel(raw: Any) -> tuple[str, bool]:
    """Coerce market release channel into ``"stable"`` or ``"beta"``."""
    if raw is None:
        return "stable", True
    if isinstance(raw, str):
        stripped = raw.strip().lower()
        if not stripped:
            return "stable", True
        if stripped in ("stable", "beta"):
            return stripped, True
    return "stable", False


def coerce_normalized_ts(raw: Any, *, now: str, fallback: str) -> tuple[str, bool]:
    """Normalize *raw* as ISO 8601 UTC timestamp, using *fallback* on failure."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return fallback, True
    if not isinstance(raw, str):
        return fallback, False
    candidate = raw.strip()
    iso_candidate = candidate[:-1] + "+00:00" if candidate.endswith("Z") else candidate
    try:
        parsed = datetime.fromisoformat(iso_candidate)
    except (ValueError, TypeError):
        return fallback, False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        try:
            parsed = parsed.astimezone(timezone.utc)
        except (ValueError, OverflowError, OSError):
            return fallback, False
    try:
        return parsed.strftime(_TS_FORMAT), True
    except (ValueError, OverflowError):
        return fallback, False


def coerce_optional_bool(raw: Any) -> bool | None:
    """Tolerantly coerce ``profile_installed`` from bool or string literals."""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered in ("true", "1", "yes"):
            return True
        if lowered in ("false", "0", "no"):
            return False
    return None


def parse_source_detail_dict(
    channel: str,
    raw: Any,
    *,
    installed_at: str,
    now: str,
) -> tuple[dict[str, Any] | None, bool]:
    """Parse ``source_detail`` for *channel* into a canonical JSON dict or ``None``."""
    if channel in ("builtin", "manual"):
        return None, False

    if channel == "imported":
        if not isinstance(raw, dict):
            return None, True
        package_filename, ok_fn = coerce_non_empty_str(raw.get("package_filename"))
        package_sha256, ok_sha = coerce_sha256(
            raw.get("package_sha256"), allow_empty=False
        )
        return (
            {
                "package_filename": package_filename,
                "package_sha256": package_sha256,
            },
            not (ok_fn and ok_sha),
        )

    if channel == "market":
        if not isinstance(raw, dict):
            return None, True
        plugin_market_id, ok_mid = coerce_non_empty_str(raw.get("plugin_market_id"))
        version, ok_ver = coerce_non_empty_str(raw.get("version"))
        package_url, ok_url = coerce_non_empty_str(raw.get("package_url"))
        package_sha256, ok_sha = coerce_sha256(
            raw.get("package_sha256"), allow_empty=True
        )
        payload_hash, ok_ph = coerce_optional_str(raw.get("payload_hash"), default=None)
        release_channel, ok_ch = coerce_release_channel(raw.get("channel"))
        published_at, ok_pub = coerce_normalized_ts(
            raw.get("published_at"),
            now=now,
            fallback=installed_at,
        )
        previous_version, ok_prev = coerce_optional_str(
            raw.get("previous_version"), default=None
        )
        had_warnings = not (
            ok_mid and ok_ver and ok_url and ok_sha and ok_ph and ok_ch and ok_pub and ok_prev
        )
        return (
            {
                "plugin_market_id": plugin_market_id,
                "version": version,
                "channel": release_channel,
                "package_url": package_url,
                "package_sha256": package_sha256,
                "payload_hash": payload_hash,
                "published_at": published_at,
                "previous_version": previous_version,
            },
            had_warnings,
        )

    return None, True


def parse_legacy_lock(raw: bytes) -> dict[str, Any]:
    """Parse raw bytes of a legacy ``plugins.lock.json`` (v1 or v2) file.

    Raises :class:`LegacyLockParseError` on fatal structural corruption or an
    unsupported newer schema version (> 2). Deduplicates ``(root_id,
    directory_name)`` rows keeping the one with the latest ``last_seen_at``.
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise LegacyLockParseError(
            "invalid_utf8", f"plugins.lock.json is not valid UTF-8: {exc}"
        ) from exc

    try:
        data = json.loads(text)
    except ValueError as exc:
        raise LegacyLockParseError(
            "invalid_json", f"plugins.lock.json is not valid JSON: {exc}"
        ) from exc

    if not isinstance(data, dict):
        raise LegacyLockParseError(
            "invalid_schema", "plugins.lock.json root must be a JSON object"
        )

    if "schema_version" not in data or data["schema_version"] is None:
        version = 1
    else:
        version = data["schema_version"]
    if isinstance(version, bool) or not isinstance(version, int):
        raise LegacyLockParseError(
            "invalid_schema", "plugins.lock.json missing integer schema_version"
        )
    if version > 2:
        raise LegacyLockParseError(
            "unsupported_version",
            f"unsupported schema_version={version}",
            found_version=version,
        )
    if version < 1:
        raise LegacyLockParseError(
            "invalid_schema", f"invalid schema_version={version}"
        )

    raw_entries = data.get("entries")
    if not isinstance(raw_entries, list):
        raise LegacyLockParseError(
            "invalid_schema", "plugins.lock.json 'entries' must be a list"
        )

    now = datetime.now(timezone.utc).strftime(_TS_FORMAT)
    updated_at = normalize_ts(data.get("updated_at"), now=now)
    raw_created_at = data.get("created_at")
    created_at = (
        normalize_ts(raw_created_at, now=now)
        if raw_created_at is not None
        else None
    )

    deduped: dict[tuple[str, str], dict[str, Any]] = {}
    for item in raw_entries:
        if not isinstance(item, dict):
            continue
        root_id = item.get("root_id")
        directory_name = item.get("directory_name")
        if (
            not isinstance(root_id, str)
            or root_id not in _LEGAL_ROOT_IDS
            or not isinstance(directory_name, str)
            or not directory_name.strip()
        ):
            continue
        dir_clean = directory_name.strip()

        raw_plugin_id = item.get("plugin_id")
        plugin_id = raw_plugin_id.strip() if isinstance(raw_plugin_id, str) else ""

        raw_channel = item.get("channel")
        if isinstance(raw_channel, str) and raw_channel in _LEGAL_CHANNELS:
            channel = raw_channel
        else:
            channel = "builtin" if root_id == "builtin" else "manual"
        if root_id == "builtin":
            channel = "builtin"

        raw_reason = item.get("reason")
        reason = (
            raw_reason
            if isinstance(raw_reason, str) and raw_reason in _LEGAL_REASONS
            else "user_requested"
        )

        installed_at = normalize_ts(item.get("installed_at"), now=now)
        entry_updated_at = normalize_ts(item.get("updated_at"), now=installed_at)
        if entry_updated_at < installed_at:
            entry_updated_at = installed_at
        last_seen_at = normalize_ts(item.get("last_seen_at"), now=entry_updated_at)
        if last_seen_at < entry_updated_at:
            last_seen_at = entry_updated_at

        removed = bool(item.get("removed", False))
        removed_at: str | None = None
        if removed:
            removed_at = normalize_ts(item.get("removed_at"), now=entry_updated_at)

        source_detail, _ = parse_source_detail_dict(
            channel,
            item.get("source_detail"),
            installed_at=installed_at,
            now=now,
        )

        raw_package_id = item.get("package_id", "")
        package_id = raw_package_id.strip() if isinstance(raw_package_id, str) else ""
        profile_installed = coerce_optional_bool(item.get("profile_installed"))

        parsed_entry: dict[str, Any] = {
            "root_id": root_id,
            "directory_name": dir_clean,
            "plugin_id": plugin_id,
            "channel": channel,
            "reason": reason,
            "installed_at": installed_at,
            "updated_at": entry_updated_at,
            "last_seen_at": last_seen_at,
            "removed": removed,
            "removed_at": removed_at,
            "source_detail": source_detail,
            "package_id": package_id,
            "profile_installed": profile_installed,
        }
        if item.get("bundle_ref") is not None:
            parsed_entry["bundle_ref"] = copy.deepcopy(item["bundle_ref"])

        pk = (root_id, dir_clean)
        existing = deduped.get(pk)
        if existing is None or last_seen_at >= existing["last_seen_at"]:
            deduped[pk] = parsed_entry

    return {
        "schema_version": 2,
        "updated_at": updated_at,
        "created_at": created_at,
        "entries": list(deduped.values()),
    }


__all__ = [
    "_HEX_CHARS",
    "_LEGAL_CHANNELS",
    "_LEGAL_REASONS",
    "_LEGAL_ROOT_IDS",
    "_TS_FORMAT",
    "LegacyLockParseError",
    "coerce_non_empty_str",
    "coerce_normalized_ts",
    "coerce_optional_bool",
    "coerce_optional_str",
    "coerce_release_channel",
    "coerce_sha256",
    "normalize_ts",
    "parse_legacy_lock",
    "parse_source_detail_dict",
]
