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

"""Shared constants, exception types, availability gates, character-name
auditing and sensitive-value scanning for the cloudsave runtime package.

Split out of the former monolithic ``utils/cloudsave_runtime.py``.
"""

from __future__ import annotations

import logging
import os
import re
import time
import unicodedata
from datetime import datetime, timezone
from typing import Any

from utils.character_name import PROFILE_NAME_MAX_UNITS, validate_character_name


# Keep the historical logger name of the pre-split monolithic module so
# existing logging configuration and log filtering keep working.
logger = logging.getLogger("utils.cloudsave_runtime")


ROOT_MODE_NORMAL = "normal"


ROOT_MODE_BOOTSTRAP_IMPORTING = "bootstrap_importing"


ROOT_MODE_BOOTSTRAP_READONLY = "bootstrap_readonly"


ROOT_MODE_DEFERRED_INIT = "deferred_init"


ROOT_MODE_MAINTENANCE_READONLY = "maintenance_readonly"


CLOUDSAVE_DISABLED_ENV = "NEKO_CLOUDSAVE_DISABLED"


CLOUDSAVE_DISABLED_LOCAL_STATE_UNAVAILABLE = "local_state_unavailable"


# Local deletion safety net for cloudsave exports:
# - Hold back propagating sudden local disappearances of managed memory files
#   for 30s so transient antivirus/editor temp-replace glitches never erase cloud copies.
# - Trip a circuit-breaker before propagating mass deletions exceeding the per-sync
#   file quota (set above len(MANAGED_MEMORY_FILENAMES) so one character's files
#   cannot falsely trip it) or dropping >= 50% of untombstoned, non-renamed characters
#   in a single sync.
CLOUDSAVE_DELETE_GRACE_SECONDS = 30.0
CLOUDSAVE_MAX_DELETES_PER_SYNC = 24
CLOUDSAVE_MAX_CHARACTER_DELETE_RATIO = 0.5


WRITE_BLOCKING_MODES = frozenset(
    {
        ROOT_MODE_BOOTSTRAP_IMPORTING,
        ROOT_MODE_BOOTSTRAP_READONLY,
        ROOT_MODE_DEFERRED_INIT,
        ROOT_MODE_MAINTENANCE_READONLY,
    }
)


SENSITIVE_TOKENS = (
    "api_key",
    "authorization",
    "bearer",
    "cookie",
    "token",
    "sk-",
)


SENSITIVE_KEY_NAMES = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "cookie",
        "cookies",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "session_token",
        "auth_token",
        "bearer_token",
        "sessionid",
        "session_id",
    }
)


SENSITIVE_VALUE_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9][A-Za-z0-9._-]{12,}\b"),
    re.compile(r"\bbearer\s+[A-Za-z0-9._-]{12,}\b", re.IGNORECASE),
    re.compile(r"\b(?:api[_\-\s]*key|authorization|cookie|token)\s*[:=]\s*[^\s]{8,}\b", re.IGNORECASE),
)


GLOBAL_CONVERSATION_KEY = "__global_conversation__"


MANAGED_MEMORY_FILENAMES = (
    "recent.json",
    # Theater session numbers survive hot-memory eviction and cloud restores.
    "theater_runs.json",
    "settings.json",
    "facts.json",
    "facts_archive.json",
    # Persistent privacy cutoffs must travel with event-sourced archive
    # shards; otherwise a cloud restore could make pre-forget snapshots
    # eligible for subject restore again.
    "subject_forget_tombstones.json",
    # External-import per-day idempotency sidecar (optional: only characters with imported days lacking fact carriers).
    # Must share facts.json cloudsave sync/rollback unit: sidecars track processed fingerprints of empty-extraction /
    # all-dedup days; independently syncing/rolling back them and facts desynchronizes ledger,
    # so hash/upload/delete/restore together (missing files skipped with is_file/exists).
    "external_import_state.json",
    # Pinned important facts (memory/pinned_facts.py): what the user asked to
    # be remembered, so it travels with facts.json. Its store keeps no cache,
    # so an apply that rewrites it needs no eviction hook.
    "pinned_facts.json",
    # Shared experiences (memory/experiences.py): what the user and the
    # character watched, played and did together. Summarized from
    # conversations that are compressed away afterwards, so it cannot be
    # rebuilt. Its store keeps no cache (every write re-reads the file), so an
    # apply that rewrites it needs no eviction hook. The cards moved to
    # experience_cold/ stay on this disk, like every other cold shard.
    "shared_experiences.json",
    # The user's allow / suppress choices on the habitual-phrase avoid list
    # (memory/habitual_phrases.py). Unlike habitual_phrases.json, which is
    # recomputed from time_indexed.db, they cannot be rebuilt. The store reads
    # the file on every use, so an apply that rewrites it needs no eviction hook.
    "habitual_phrase_overrides.json",
    "prompt_locale.json",
    "scoped_prompt_locales.json",
    "persona.json",
    "persona_corrections.json",
    "reflections.json",
    "reflections_archive.json",
    "surfaced.json",
    "time_indexed.db",
)


# Local bookkeeping of keyed scoped_history writes (app/memory_server/idempotency.py
# owns the names). It never travels with a cloud snapshot, but whenever a
# download / snapshot import rewrites a character's memory it is reset too:
# kept, it would treat writes the restore rolled back as done / staged and
# never redo them (maintainer decision of 2026-10-05). The key records and
# staging files are deleted; the forget tombstones keep their fences (a
# pre-forget request must stay blocked) and lose only their "erased"
# completion markers, so a replayed forget erases the restored data again.
KEYED_WRITE_BOOKKEEPING_FILENAMES = ("idempotency_keys.json",)
KEYED_WRITE_STAGING_DIRNAME = "idempotency_staging"
KEYED_WRITE_TOMBSTONES_FILENAME = "scoped_tombstones.json"


def keyed_write_bookkeeping_paths(character_dir) -> set:
    """Existing keyed-write bookkeeping files of one character directory (staging files included)."""
    from pathlib import Path

    character_dir = Path(character_dir)
    found = {character_dir / name for name in KEYED_WRITE_BOOKKEEPING_FILENAMES if (character_dir / name).is_file()}
    staging = character_dir / KEYED_WRITE_STAGING_DIRNAME
    if staging.is_dir():
        found |= {entry for entry in staging.iterdir() if entry.is_file()}
    return found


def keyed_tombstones_without_completion(character_dir):
    """The character's forget tombstones with every ``erased_epoch`` dropped, or None to leave the file alone.

    None when there is no tombstone file, it cannot be parsed or it is not an
    object (left as it is: the memory server reads a damaged file as
    "fence unknown" and fails closed), or nothing would change.
    """
    import json
    from pathlib import Path

    path = Path(character_dir) / KEYED_WRITE_TOMBSTONES_FILENAME
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    changed = False
    stripped = {}
    for key, row in data.items():
        if isinstance(row, dict) and "erased_epoch" in row:
            row = {name: value for name, value in row.items() if name != "erased_epoch"}
            changed = True
        stripped[key] = row
    return stripped if changed else None


MANAGED_CLOUDSAVE_PREFIXES = (
    "characters/",
    "catalog/",
    "profiles/",
    "bindings/",
    "memory/",
    "overrides/",
    "meta/",
)


LEGACY_RUNTIME_DIR_NAMES = (
    "config",
    "memory",
    "plugins",
    "live2d",
    "vrm",
    "mmd",
    # Completed model-workshop records belong to the runtime root alongside
    # model resources; empty private infrastructure is handled by its probe.
    "model_workshop",
    "workshop",
    "theater",
    "character_cards",
    "card_faces",
    "chat_avatars",
    "user_stickers",
    "avatar_tools",
    "cloudsave",
    "cloudsave_backups",
    ".cloudsave_staging",
)


# Runtime directories use dot-prefixed staging for atomic updates (e.g. avatar_tools
# ``.<tool-id>.backup`` / ``.<tool-id>.updating``). Interrupted updates may leave
# these as an item's sole copy, so user-content scans must not skip dot-prefixed entries,
# or bootstrap treats target root as empty and replaces it without backup.
#
# Patterns must exactly match module transaction naming: too broad treats unrelated hidden
# entries (e.g. ``.cache.backup``) as content, blocking legitimate migration; too narrow
# misses genuine sole copies, silently deleting again. Recognize ``.deleting.unverified`` too:
# moved deletion target is unverified; adjacent ``.deleting`` may hold concurrent newer version.
# ``.uploading`` and ordinary ``.deleting`` lacking unverified authorization remain non-content.
_AVATAR_TOOL_ID_PATTERN_SOURCE = (
    r"local-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)
TRANSACTIONAL_RUNTIME_ENTRY_PATTERNS = {
    "avatar_tools": re.compile(
        rf"^\.{_AVATAR_TOOL_ID_PATTERN_SOURCE}\.(?:backup|updating|deleting\.unverified)$"
    ),
}


NON_RUNTIME_CONTENT_DIR_NAMES = {
    "cloudsave",
    "cloudsave_backups",
    ".cloudsave_staging",
}


LEGACY_OPTIONAL_STATE_FILES = (
    "cloudsave_local_state.json",
)


TARGET_OPTIONAL_STATE_FILES = (
    "root_state.json",
    "cloudsave_local_state.json",
    "character_tombstones.json",
)


ROOT_CONFIG_MERGE_FILES = (
    "core_config.json",
    "voice_storage.json",
    "workshop_config.json",
)


RUNTIME_ASSET_DIR_NAMES = (
    "plugins",
    "live2d",
    "vrm",
    "mmd",
    "workshop",
    "character_cards",
    "card_faces",
    "chat_avatars",
    "user_stickers",
    "avatar_tools",
)


class MaintenanceModeError(RuntimeError):
    """Raised when a write is attempted while the global cloudsave fence is active."""

    def __init__(self, mode: str, *, operation: str = "write", target: str = ""):
        self.mode = str(mode or ROOT_MODE_NORMAL)
        self.operation = str(operation or "write")
        self.target = str(target or "")
        self.code = "CLOUDSAVE_WRITE_FENCE_ACTIVE"
        detail = f"{self.operation} blocked while root_state.mode={self.mode}"
        if self.target:
            detail = f"{detail} ({self.target})"
        super().__init__(detail)


class CloudsaveOperationError(RuntimeError):
    """Raised when a cloudsave operation cannot proceed safely."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        character_name: str = "",
        details: dict[str, Any] | None = None,
    ):
        self.code = str(code or "CLOUDSAVE_OPERATION_FAILED")
        self.character_name = str(character_name or "")
        self.details = dict(details) if isinstance(details, dict) else {}
        super().__init__(message)


class CloudsaveDeadlineExceeded(RuntimeError):
    """Raised when a cloudsave job exceeds its pre-apply time budget."""

    def __init__(self, operation: str, stage: str):
        self.operation = str(operation or "cloudsave")
        self.stage = str(stage or "unknown")
        self.code = "CLOUDSAVE_DEADLINE_EXCEEDED"
        super().__init__(f"{self.operation} exceeded deadline before stage={self.stage}")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _assert_deadline_not_exceeded(
    deadline_monotonic: float | None,
    *,
    operation: str,
    stage: str,
) -> None:
    if deadline_monotonic is None:
        return
    if time.monotonic() <= float(deadline_monotonic):
        return
    raise CloudsaveDeadlineExceeded(operation=operation, stage=stage)


def is_cloudsave_provider_available(config_manager) -> bool:
    """Centralize provider availability so future remote probes only need one hook."""
    if is_cloudsave_disabled():
        return False
    override = getattr(config_manager, "cloudsave_provider_available", None)
    if override is None:
        return True
    return bool(override)


def cloudsave_disabled_reason() -> str:
    return str(os.environ.get(CLOUDSAVE_DISABLED_ENV) or "").strip()


def is_cloudsave_disabled() -> bool:
    return bool(cloudsave_disabled_reason())


def is_cloudsave_disabled_due_to_local_state_unavailable() -> bool:
    return cloudsave_disabled_reason() == CLOUDSAVE_DISABLED_LOCAL_STATE_UNAVAILABLE


def _raise_cloudsave_disabled(operation: str, *, character_name: str = "") -> None:
    reason = cloudsave_disabled_reason() or "unknown"
    raise CloudsaveOperationError(
        "CLOUDSAVE_PROVIDER_UNAVAILABLE",
        f"Cloudsave is disabled for this session ({reason}); skipped {operation}.",
        character_name=character_name,
    )


def _normalize_audit_name(raw_name: Any) -> str:
    return unicodedata.normalize("NFC", str(raw_name or "").strip())


def audit_cloudsave_character_names(
    character_names: list[str] | tuple[str, ...],
    tombstone_names: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    entries_by_key: dict[str, list[dict[str, Any]]] = {}

    def _record_entry(source: str, raw_name: Any):
        original = "" if raw_name is None else str(raw_name)
        trimmed = original.strip()
        normalized = _normalize_audit_name(original)

        if original != trimmed:
            errors.append({
                "type": "trimmed_whitespace",
                "source": source,
                "name": original,
            })

        validation = validate_character_name(
            trimmed,
            # Cloudsave paths legitimately use names like "N.E.K.O" in both
            # directory names and legacy "*.json" mirrors. Keep the broader
            # filesystem safety checks, but allow embedded dots here.
            allow_dots=True,
            max_units=PROFILE_NAME_MAX_UNITS,
        )
        if validation.code not in {None, "reserved_route_name"}:
            errors.append({
                "type": "invalid_name",
                "source": source,
                "name": original,
                "code": validation.code,
                "invalid_char": validation.invalid_char,
            })

        if trimmed and normalized != trimmed:
            warnings.append({
                "type": "normalization_changed",
                "source": source,
                "name": original,
                "normalized_name": normalized,
            })

        if normalized:
            casefold_key = normalized.casefold()
            entries_by_key.setdefault(casefold_key, []).append({
                "source": source,
                "name": original,
                "normalized_name": normalized,
            })

    for name in character_names:
        _record_entry("character", name)
    for name in tombstone_names:
        _record_entry("tombstone", name)

    for casefold_key, entries in entries_by_key.items():
        normalized_names = {entry["normalized_name"] for entry in entries}
        original_names = {entry["name"] for entry in entries}
        if len(entries) > 1 and (len(normalized_names) > 1 or len(original_names) > 1):
            errors.append({
                "type": "casefold_conflict",
                "casefold_key": casefold_key,
                "entries": entries,
            })

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
    }


def _raise_for_name_audit(audit_result: dict[str, Any], *, context: str) -> None:
    errors = audit_result.get("errors") or []
    if not errors:
        return

    rendered_errors = []
    for error in errors[:5]:
        error_type = error.get("type")
        if error_type == "casefold_conflict":
            rendered_errors.append(
                "casefold_conflict:"
                + ",".join(f"{entry.get('source')}={entry.get('name')}" for entry in error.get("entries") or [])
            )
        elif error_type == "invalid_name":
            rendered_errors.append(
                f"invalid_name:{error.get('source')}={error.get('name')}({error.get('code')})"
            )
        else:
            rendered_errors.append(f"{error_type}:{error.get('source')}={error.get('name')}")
    raise ValueError(f"{context} character name audit failed: {'; '.join(rendered_errors)}")


def _ensure_local_state_directory_or_raise(config_manager, context: str) -> None:
    if config_manager.ensure_local_state_directory():
        return
    if hasattr(config_manager, "_raise_local_state_directory_error"):
        config_manager._raise_local_state_directory_error(context)
    diagnostic = getattr(config_manager, "_last_local_state_directory_error", None)
    if diagnostic is not None:
        raise diagnostic
    raise OSError("failed to ensure local state directory")


def scan_for_sensitive_values(payload: Any, *, path: str = "$") -> list[str]:
    """Scan nested payloads for obviously sensitive key/value markers."""
    findings: list[str] = []

    if isinstance(payload, dict):
        for key, value in payload.items():
            key_str = str(key)
            normalized_key = re.sub(r"[\s\-]+", "_", key_str.strip().lower())
            normalized_key = re.sub(r"_+", "_", normalized_key).strip("_")
            if normalized_key in SENSITIVE_KEY_NAMES:
                findings.append(f"{path}.{key_str}")
            findings.extend(scan_for_sensitive_values(value, path=f"{path}.{key_str}"))
        return findings

    if isinstance(payload, list):
        for index, item in enumerate(payload):
            findings.extend(scan_for_sensitive_values(item, path=f"{path}[{index}]"))
        return findings

    if isinstance(payload, str):
        value = payload.strip()
        if any(pattern.search(value) for pattern in SENSITIVE_VALUE_PATTERNS):
            findings.append(path)
    return findings


# Public alias for a helper consumed outside the package
# (``utils/steam_cloud_bundle.py``).
assert_deadline_not_exceeded = _assert_deadline_not_exceeded
