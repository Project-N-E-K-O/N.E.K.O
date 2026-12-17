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

from __future__ import annotations

from pathlib import Path
from typing import Any

from utils.cloudsave_runtime import (
    ROOT_MODE_DEFERRED_INIT,
    ROOT_MODE_MAINTENANCE_READONLY,
    cloudsave_disabled_reason,
    is_cloudsave_disabled_due_to_local_state_unavailable,
)
from .policy import resolve_anchor_root, should_require_storage_selection
from .migration import (
    can_accept_paused_migration_target,
    is_retained_root_cleanup_available,
    is_storage_migration_pending,
    load_storage_migration,
    matches_retained_hobby,
    migration_transaction_root,
    root_has_user_content,
)
from utils.logger_config import get_module_logger
from utils.root_state_lock import root_state_transaction

logger = get_module_logger(__name__)

# Normal mode:
# Block web UI for storage location selection only on actual first selection, pending migration checkpoints, or recovery.
DEVELOPMENT_ALWAYS_REQUIRE_SELECTION = False
STORAGE_LOCATION_STAGE = "stage3_web_restart"
STORAGE_STATUS_POLL_INTERVAL_MS = 1200
STORAGE_STARTUP_BLOCKING_REASONS = frozenset(
    {
        "selection_required",
        "migration_pending",
        "recovery_required",
    }
)


def _normalize_path(value: Path | str) -> str:
    return str(Path(value).expanduser().resolve(strict=False))


def _collect_legacy_sources(
    config_manager,
    *,
    current_root: Path,
    anchor_root: Path,
    actual_current_root: Path | None = None,
) -> list[str]:
    legacy_sources: list[str] = []
    seen: set[str] = {_normalize_path(current_root), _normalize_path(anchor_root)}
    if actual_current_root is not None:
        seen.add(_normalize_path(actual_current_root))

    try:
        candidates = config_manager.get_legacy_app_root_candidates()
    except Exception as exc:
        logger.warning("Failed to collect legacy storage root candidates: %s", exc)
        return legacy_sources

    for candidate in candidates:
        try:
            path = Path(candidate)
            normalized = _normalize_path(path)
            if normalized in seen:
                continue
            # Counts the entries only the migration knows (pngtuber, jukebox,
            # ...) too, so an old root holding just those is still offered.
            if not root_has_user_content(path, config_manager=config_manager):
                continue
        except Exception as exc:
            logger.warning("Skipping legacy storage root candidate %r: %s", candidate, exc)
            continue
        seen.add(normalized)
        legacy_sources.append(normalized)

    return legacy_sources


def _extract_last_error(last_migration_result: str) -> str:
    result = (last_migration_result or "").strip()
    lowered = result.lower()
    token = lowered.split(":", 1)[0]
    if token in {"failed", "unavailable", "selected_root_unavailable"}:
        return result
    return ""


def derive_storage_blocking_reason(
    *,
    selection_required: bool,
    migration_pending: bool,
    recovery_required: bool,
) -> str:
    if migration_pending:
        return "migration_pending"
    if recovery_required:
        return "recovery_required"
    if selection_required:
        return "selection_required"
    return ""


def _visible_retained_hobbies(checkpoint: dict[str, Any]) -> dict[str, list[str]]:
    """A missing or unavailable display path cannot block choosing the original root."""
    result: dict[str, list[str]] = {"retained_hobby_paths": [], "unverified_hobby_paths": []}
    paths = checkpoint.get("retained_hobby_paths")
    if not isinstance(paths, list):
        return result
    parent = Path(str(checkpoint.get("target_root") or "")) / "companion"
    receipts = checkpoint.get("retained_hobby_receipts")
    for value in paths:
        if not isinstance(value, str):
            continue
        path = Path(value)
        if path.parent != parent or not path.name.startswith("hobbies.neko-kept-"):
            continue
        try:
            if not path.is_dir():
                continue
            # A remount may change the reported numbers. Offer the historical
            # location for inspection without treating it as the original object.
            if isinstance(receipts, dict) and value in receipts and (
                not isinstance(receipts[value], dict) or not matches_retained_hobby(path, receipts[value])
            ):
                result["unverified_hobby_paths"].append(value)
            else:
                result["retained_hobby_paths"].append(value)
        except OSError:
            # Keep the confirmed receipt. The next status poll can try again.
            continue
    return result


def _build_migration_payload(migration_checkpoint: dict[str, Any] | None, last_migration_result: str) -> dict[str, Any]:
    checkpoint = migration_checkpoint if isinstance(migration_checkpoint, dict) else {}
    error_message = str(checkpoint.get("error_message") or "").strip()
    accepted = checkpoint.get("accepted_existing_target") is True

    def _opt_normalize(value: Any) -> str:
        raw_value = str(value or "").strip()
        return _normalize_path(raw_value) if raw_value else ""

    return {
        "status": str(checkpoint.get("status") or "").strip(),
        "source_root": _opt_normalize(checkpoint.get("source_root")),
        "target_root": _opt_normalize(checkpoint.get("target_root")),
        "selection_source": str(checkpoint.get("selection_source") or "").strip(),
        "requested_at": str(checkpoint.get("requested_at") or "").strip(),
        "started_at": str(checkpoint.get("started_at") or "").strip(),
        "updated_at": str(checkpoint.get("updated_at") or "").strip(),
        "committed_at": str(checkpoint.get("committed_at") or "").strip(),
        "completed_at": str(checkpoint.get("completed_at") or "").strip(),
        "accepted_existing_target": accepted,
        "backup_root": "" if accepted else _opt_normalize(checkpoint.get("backup_root")),
        "retained_source_root": "" if accepted else _opt_normalize(checkpoint.get("retained_source_root")),
        "retained_source_mode": "" if accepted else str(checkpoint.get("retained_source_mode") or "").strip(),
        "error_code": str(checkpoint.get("error_code") or "").strip(),
        # The maintenance view names the transaction directory (.smtx/<txid
        # prefix>) that holds the original data after a publish conflict.
        "txid": str(checkpoint.get("txid") or "").strip(),
        "transaction_root": migration_transaction_root(checkpoint),
        **_visible_retained_hobbies(checkpoint),
        "can_accept_target": can_accept_paused_migration_target(checkpoint),
        "error_message": error_message,
        "last_error": error_message or _extract_last_error(last_migration_result),
    }


def _derive_legacy_cleanup_pending(
    *,
    root_state: dict[str, Any],
    migration_payload: dict[str, Any],
    current_root: Path,
    anchor_root: Path,
) -> bool:
    # Accepted targets retain transaction data for manual recovery, never
    # a verified copy of the source eligible for legacy cleanup.
    if migration_payload.get("accepted_existing_target") is True:
        return False
    if bool(root_state.get("legacy_cleanup_pending")):
        return True
    if str(root_state.get("last_migration_backup") or "").strip():
        return True

    retained_root = str(
        migration_payload.get("retained_source_root")
        or migration_payload.get("backup_root")
        or root_state.get("last_migration_backup")
        or ""
    ).strip()
    if not is_retained_root_cleanup_available(
        retained_root,
        current_root=current_root,
        anchor_root=anchor_root,
        target_root=str(migration_payload.get("target_root") or "").strip(),
        require_exists=True,
        allow_anchor_root=True,
    ):
        return False

    migration_completed = str(migration_payload.get("status") or "").strip() == "completed"
    return bool(migration_completed)


def _reconcile_legacy_cleanup_pending_root_state(
    config_manager,
    *,
    root_state: dict[str, Any],
    derived_legacy_cleanup_pending: bool,
) -> dict[str, Any]:
    if bool(root_state.get("legacy_cleanup_pending")) == bool(derived_legacy_cleanup_pending):
        return root_state

    try:
        with root_state_transaction():
            # Reread under lock, never overwrite with caller's pre-image. Mutation routes may have written root_state
            # between caller load and here (rollback is typical); direct dict(root_state)
            # would erase that update, as /status overwriting rollback in PR #2598.
            current_state = config_manager.load_root_state()
            if not isinstance(current_state, dict):
                current_state = root_state
            if bool(current_state.get("legacy_cleanup_pending")) == bool(derived_legacy_cleanup_pending):
                return current_state

            updated_root_state = dict(current_state)
            updated_root_state["legacy_cleanup_pending"] = bool(derived_legacy_cleanup_pending)
            config_manager.save_root_state(updated_root_state)
            return updated_root_state
    except Exception as exc:
        logger.warning(
            "_reconcile_legacy_cleanup_pending_root_state: config_manager.save_root_state failed: %s",
            exc,
        )
        return root_state


def _should_require_selection(config_manager, *, current_root: Path) -> bool:
    # Retain one optional development debug switch only; default uses production logic,
    # requiring selection only on actual first use/recovery.
    if DEVELOPMENT_ALWAYS_REQUIRE_SELECTION:
        return True
    return should_require_storage_selection(config_manager, current_root=current_root)


def _load_bootstrap_root_state(config_manager) -> tuple[dict[str, Any] | None, str]:
    """Keep an unreadable state distinct from a missing file (a legitimate first run)."""
    try:
        # Only the paired loader retries a Windows sharing violation and lets
        # us validate the original JSON before trusting a recovery override.
        load_pair = getattr(config_manager, "load_root_state_with_raw", None)
        if callable(load_pair):
            state, raw = load_pair()
        else:
            state = raw = config_manager.load_root_state()
        if not isinstance(state, dict) or not isinstance(raw, dict):
            raise ValueError("root_state must be a JSON object")
        return state, ""
    except OSError:
        return None, "storage_state_unreadable"
    except (ValueError, RecursionError):
        return None, "storage_state_invalid"


def build_storage_location_bootstrap_payload(
    config_manager,
    *,
    persist_reconcile: bool = False,
    recovery_pending: bool = False,
) -> dict[str, Any]:
    """Build the storage-location bootstrap payload.

    Read routes pass the main server's recovery barrier in recovery_pending.
    Mutations check the disk state itself so a repaired root can be confirmed.

    ``persist_reconcile`` decides whether a drifted ``legacy_cleanup_pending``
    flag is written back to root_state.json. It defaults to False so that read
    endpoints stay read-only: this payload backs ``GET /bootstrap``,
    ``GET /status`` (the storage page polls it on a 1200ms timer), ``GET /diagnostics``,
    ``GET /retained-source`` and ``POST /exit``, none of which hold
    ``_storage_mutation_lock``. A write from there races the mutation routes'
    rollback and can clobber it wholesale, which is what stopped the offload in
    PR #2598. Only callers already holding that lock pass True.

    The returned payload carries the freshly derived flag either way — turning
    persistence off changes what lands on disk, not what the client sees.
    """
    current_root = Path(config_manager.app_docs_dir).expanduser().resolve(strict=False)
    display_current_root = Path(
        getattr(config_manager, "reported_current_root", current_root)
    ).expanduser().resolve(strict=False)
    anchor_root = resolve_anchor_root(config_manager, current_root=current_root)
    disabled = is_cloudsave_disabled_due_to_local_state_unavailable()
    root_state, error_code = (None, "") if disabled else _load_bootstrap_root_state(config_manager)
    if root_state is None:
        # The explicit cloud-save opt-out permits startup. A failed read
        # cannot authorize startup, selection, or cleanup from a checkpoint.
        return {
            "current_root": _normalize_path(display_current_root),
            "recommended_root": _normalize_path(anchor_root),
            "legacy_sources": [],
            "anchor_root": _normalize_path(anchor_root),
            "cloudsave_root": _normalize_path(anchor_root / "cloudsave"),
            "selection_required": False,
            "migration_pending": False,
            "recovery_required": bool(error_code),
            "blocking_reason": "recovery_required" if error_code else "",
            "legacy_cleanup_pending": False,
            "last_known_good_root": _normalize_path(current_root) if disabled else "",
            "last_error_summary": error_code,
            "migration": _build_migration_payload(None, ""),
            "stage": STORAGE_LOCATION_STAGE,
            "poll_interval_ms": STORAGE_STATUS_POLL_INTERVAL_MS,
            **({"cloudsave_disabled": True, "cloudsave_disabled_reason": cloudsave_disabled_reason()}
               if disabled else {"error_code": error_code}),
        }

    root_mode = str(root_state.get("mode") or "")
    last_migration_result = str(root_state.get("last_migration_result") or "")
    migration_checkpoint = load_storage_migration(
        config_manager,
        anchor_root=anchor_root,
    )

    selection_required = _should_require_selection(config_manager, current_root=current_root)
    migration_pending = is_storage_migration_pending(migration_checkpoint)
    recovery_required = root_mode == ROOT_MODE_DEFERRED_INIT or (
        recovery_pending and not selection_required and not migration_pending
    )
    migration_payload = _build_migration_payload(
        migration_checkpoint,
        last_migration_result,
    )
    previous = root_state.get("last_hobby_handoff")
    if not migration_checkpoint and isinstance(previous, dict):
        migration_payload.update(_visible_retained_hobbies(previous))
    last_error_summary = migration_payload.get("last_error", "")
    legacy_cleanup_pending = _derive_legacy_cleanup_pending(
        root_state=root_state,
        migration_payload=migration_payload,
        current_root=current_root,
        anchor_root=anchor_root,
    )
    if persist_reconcile:
        root_state = _reconcile_legacy_cleanup_pending_root_state(
            config_manager,
            root_state=root_state,
            derived_legacy_cleanup_pending=legacy_cleanup_pending,
        )

    return {
        "current_root": _normalize_path(display_current_root),
        "recommended_root": _normalize_path(anchor_root),
        "legacy_sources": _collect_legacy_sources(
            config_manager,
            current_root=display_current_root,
            actual_current_root=current_root,
            anchor_root=anchor_root,
        ),
        "anchor_root": _normalize_path(anchor_root),
        "cloudsave_root": _normalize_path(anchor_root / "cloudsave"),
        "maintenance_readonly": root_mode.strip() == ROOT_MODE_MAINTENANCE_READONLY,
        "selection_required": selection_required,
        "migration_pending": migration_pending,
        "recovery_required": recovery_required,
        "blocking_reason": derive_storage_blocking_reason(
            selection_required=selection_required,
            migration_pending=migration_pending,
            recovery_required=recovery_required,
        ),
        "legacy_cleanup_pending": legacy_cleanup_pending,
        "last_known_good_root": _normalize_path(root_state.get("last_known_good_root") or current_root),
        "last_error_summary": str(last_error_summary or "").strip(),
        "migration": migration_payload,
        "stage": STORAGE_LOCATION_STAGE,
        "poll_interval_ms": STORAGE_STATUS_POLL_INTERVAL_MS,
    }


def get_storage_startup_blocking_reason_readonly(config_manager) -> str:
    if is_cloudsave_disabled_due_to_local_state_unavailable():
        return ""

    current_root = Path(config_manager.app_docs_dir).expanduser().resolve(strict=False)
    anchor_root = resolve_anchor_root(config_manager, current_root=current_root)
    root_state, _ = _load_bootstrap_root_state(config_manager)
    if root_state is None:
        return "recovery_required"
    root_mode = str(root_state.get("mode") or "")
    migration_checkpoint = load_storage_migration(
        config_manager,
        anchor_root=anchor_root,
    )

    return derive_storage_blocking_reason(
        selection_required=_should_require_selection(config_manager, current_root=current_root),
        migration_pending=is_storage_migration_pending(migration_checkpoint),
        recovery_required=root_mode == ROOT_MODE_DEFERRED_INIT,
    )


def get_storage_startup_blocking_reason(config_manager) -> str:
    return str(get_storage_startup_blocking_reason_readonly(config_manager) or "").strip()


def is_storage_startup_blocked(config_manager) -> bool:
    return get_storage_startup_blocking_reason(config_manager) in STORAGE_STARTUP_BLOCKING_REASONS
