# -*- coding: utf-8 -*-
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

"""Startup reconciliation of the self-settings ledger.

Every change is recorded as ``in_progress`` before the setting is written and promoted
to ``applied`` afterwards, so a process that dies in between leaves a row behind.
This module settles such rows once, in the background, after the main server is up:

* the setting on disk holds the new value -> the row is promoted to ``applied``;
* it still holds the old value -> the write never landed, the row is dropped;
* it holds neither -> the outcome is unknowable, the row becomes ``abandoned``
  (internal only: never listed, never offered for undo).

A persona-preset change also owes a clear of the character's recent history, which a
crash can skip. That clear is made good here once the memory server is up, but never
over a conversation that began after this process started.

The probe that decides whether there is anything to do is one indexed lookup, and no
ledger file is created when none exists, so a clean start costs next to nothing.
All blocking work runs in worker threads.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
from pathlib import Path
import time
from typing import Any, Awaitable, Callable

from config import MEMORY_SERVER_PORT
from main_logic.self_settings import service as _service
from main_logic.self_settings.ledger import (
    STATUS_APPLIED,
    STATUS_IN_PROGRESS,
    SelfSettingsLedger,
    get_default_ledger,
    get_process_owner_id,
)
from main_logic.self_settings.registry import (
    SettingSpec,
    effective_conversation_value,
    infer_proactive_mode,
    resolve_setting_spec,
    value_matches,
)
from utils.character_memory import character_config_mutation_lock
from utils.config_manager import get_reserved
from utils.language_utils import is_supported_language_code, normalize_language_code
from utils.logger_config import get_module_logger
from utils.recent_file import (
    RecentFileDeletedError,
    capture_recent_generation,
    get_recent_content_version_unlocked,
    read_recent_text_unlocked,
    recent_file_access,
    set_recent_pending_unlocked,
    write_recent_payload_unlocked,
)
from utils.voice_config import read_legacy_voice_id

logger = get_module_logger(__name__, "Main")

_UNREADABLE = object()  # the disk state could not be read just now: try again next start
_GONE = object()  # the character the change is about no longer exists (or was replaced)
_UI_SYNC_META_KEYS = (
    "synced_character_name",
    "synced_character_language_from",
    "synced_character_language_to",
    "synced_character_uid",
)

_MEMORY_READY_TIMEOUT_SECONDS = 60.0
_MISSING = object()

WaitForMemoryReady = Callable[..., Awaitable[bool]]


def _new_summary() -> dict[str, int]:
    return {
        "checked": 0,
        "applied": 0,
        "aborted": 0,
        "abandoned": 0,
        "deferred": 0,
        "recent_cleared": 0,
        "recent_skipped": 0,
    }


def _norm_language(value: Any) -> Any:
    if isinstance(value, str) and is_supported_language_code(value):
        return normalize_language_code(value, format="full")
    return value if value not in ("",) else None


# ---------------------------------------------------------------------------
# Reading what is actually on disk (read-only: nothing here writes or calls a server)
# ---------------------------------------------------------------------------


def _accepts_kwarg(fn: Any, kwarg: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return kwarg in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


async def _aload_characters_strict(cm: Any) -> dict[str, Any]:
    if _accepts_kwarg(cm.aload_characters, "require_authoritative"):
        return await cm.aload_characters(require_authoritative=True)
    return await cm.aload_characters()


def _read_locale_file_sync(path: Path) -> Any:
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return _UNREADABLE
    if not isinstance(payload, dict):
        return _UNREADABLE
    candidate = payload.get("language")
    return _norm_language(candidate) if isinstance(candidate, str) and candidate else None


def _character_payload(characters: dict[str, Any], name: str) -> dict[str, Any] | None:
    catgirls = characters.get(_service._CHARACTER_CATGIRL_KEY)
    payload = catgirls.get(name) if isinstance(catgirls, dict) else None
    return payload if isinstance(payload, dict) else None


async def _read_disk_state(spec: SettingSpec, row: dict[str, Any], cm: Any) -> Any:
    """Return what the setting of ``row`` holds on disk now (shape depends on the storage)."""
    storage = spec.storage
    name = str(row.get("lanlan_name") or "")
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    if storage in ("conversation", "proactive_mode"):
        loader = _service.aload_global_conversation_settings_snapshot
        snap = await (loader(strict=True) if _accepts_kwarg(loader, "strict") else loader())
        return dict(snap.settings)
    if storage == "screenshot":
        reader = _service.is_local_save_enabled
        if _accepts_kwarg(reader, "strict"):
            return bool(await asyncio.to_thread(reader, strict=True))
        return bool(await asyncio.to_thread(reader))
    if storage == "ui_language":
        ui_loader = _service.aload_ui_language_override
        ui_val = _norm_language(
            await (ui_loader(strict=True) if _accepts_kwarg(ui_loader, "strict") else ui_loader())
        )
        synced_name = str(meta.get("synced_character_name") or "").strip()
        if not synced_name:
            return {"ui": ui_val, "has_synced_char": False}
        characters = await _aload_characters_strict(cm)
        payload = _character_payload(characters, synced_name)
        synced_uid = str(meta.get("synced_character_uid") or "").strip() or None
        if payload is None or (
            synced_uid is not None and _service._read_character_uid(payload) != synced_uid
        ):
            return {"ui": ui_val, "has_synced_char": True, "char_gone": True, "char_locale": None}
        char_locale = await asyncio.to_thread(
            _read_locale_file_sync, Path(cm.memory_dir) / synced_name / "prompt_locale.json"
        )
        if char_locale is _UNREADABLE:
            return _UNREADABLE
        return {"ui": ui_val, "has_synced_char": True, "char_gone": False, "char_locale": char_locale}

    characters = await _aload_characters_strict(cm)
    if storage in ("user_profile", "user_rename"):
        profile = characters.get(_service._CHARACTER_USER_KEY)
        return dict(profile) if isinstance(profile, dict) else {}

    payload = _character_payload(characters, name)
    if payload is None:
        return _GONE
    recorded_uid = str(meta.get("character_uid") or "").strip() or None
    if recorded_uid is not None and _service._read_character_uid(payload) != recorded_uid:
        return _GONE
    if storage == "character_language":
        locale = await asyncio.to_thread(
            _read_locale_file_sync, Path(cm.memory_dir) / name / "prompt_locale.json"
        )
        return locale
    if storage == "voice":
        return read_legacy_voice_id(
            get_reserved(payload, "voice_id", default="", legacy_keys=("voice_id",))
        )
    if storage == "persona_preset":
        return get_reserved(payload, "persona_override", default=None)
    return _UNREADABLE


def _subset_matches(profile: dict[str, Any], expected: Any) -> bool:
    if not isinstance(expected, dict):
        return False
    for key, value in expected.items():
        actual = profile.get(key, "")
        if (actual or "") != (value or ""):
            return False
    return True


def _state_equals(spec: SettingSpec, row: dict[str, Any], actual: Any, which: str) -> bool:
    """Whether the on-disk state ``actual`` equals the row's ``old`` or ``new`` value."""
    value = row.get("old_value" if which == "old" else "new_value")
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    storage = spec.storage
    if storage == "conversation":
        return value_matches(effective_conversation_value(actual, spec.key), value)
    if storage == "proactive_mode":
        if isinstance(value, str):
            return infer_proactive_mode(actual) == value
        if isinstance(value, dict):
            return all(
                value_matches(effective_conversation_value(actual, k), v) for k, v in value.items()
            )
        return False
    if storage == "screenshot":
        return bool(actual) == bool(value)
    if storage == "ui_language":
        ui_actual = actual["ui"] if isinstance(actual, dict) else actual
        return _norm_language(ui_actual) == _norm_language(value)
    if storage == "user_profile":
        return _subset_matches(actual, value)
    if storage == "user_rename":
        return str(actual.get(_service._PROFILE_NAME_KEY) or "").strip() == str(value or "").strip()
    if storage == "character_language":
        if which == "old" and "previous_explicit_durable" in meta:
            value = meta.get("previous_explicit_durable")
        return _norm_language(actual) == _norm_language(value)
    if storage == "voice":
        return str(actual or "") == str(value or "")
    if storage == "persona_preset":
        meta_key = "previous_persona_override" if which == "old" else "committed_persona_override"
        if meta_key in meta:
            expected_override = meta.get(meta_key)
            return _service._json_hash(actual) == _service._json_hash(expected_override)
        preset = (
            str(actual.get("preset_id") or "").strip() or None if isinstance(actual, dict) else None
        )
        return preset == (value or None)
    return False


async def classify_disk_state(spec: SettingSpec, row: dict[str, Any], cm: Any) -> str:
    """Return ``"new"``, ``"new_ui_only"``, ``"old"``, ``"diverged"`` or ``"unreadable"``."""
    try:
        actual = await _read_disk_state(spec, row, cm)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("self_settings reconcile could not read %s: %s", row.get("setting_key"), exc)
        return "unreadable"
    if actual is _UNREADABLE:
        return "unreadable"
    if actual is _GONE:
        return "diverged"
    if spec.storage == "ui_language" and isinstance(actual, dict) and actual.get("has_synced_char"):
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        ui_new = _norm_language(actual["ui"]) == _norm_language(row.get("new_value"))
        ui_old = _norm_language(actual["ui"]) == _norm_language(row.get("old_value"))
        if actual.get("char_gone"):
            return "diverged"
        char_locale = actual.get("char_locale")
        char_to = _norm_language(meta.get("synced_character_language_to"))
        char_from = _norm_language(meta.get("synced_character_language_from"))
        char_matches_to = char_locale == char_to
        char_matches_from = char_locale == char_from
        both_new = ui_new and char_matches_to
        both_old = ui_old and char_matches_from
        if both_new and both_old:
            return "new" if row.get("reverts_change_id") else "old"
        if both_new:
            return "new"
        if both_old:
            return "old"
        # Forward UI change persisted while synced character still holds its prior locale:
        # promote as UI-only (stripping synced-character metadata) so normal undo still works.
        if ui_new and not ui_old and char_matches_from and not row.get("reverts_change_id"):
            return "new_ui_only"
        return "diverged"
    matches_new = _state_equals(spec, row, actual, "new")
    matches_old = _state_equals(spec, row, actual, "old")
    if matches_new and matches_old:
        # A no-op change: nothing was really written. A revert still has to be promoted so
        # its target is marked reverted.
        return "new" if row.get("reverts_change_id") else "old"
    if matches_new:
        return "new"
    if matches_old:
        return "old"
    return "diverged"


# ---------------------------------------------------------------------------
# Making good the recent-history clear a persona-preset change owes
# ---------------------------------------------------------------------------


async def _default_wait_for_memory_ready(
    *,
    timeout_seconds: float = _MEMORY_READY_TIMEOUT_SECONDS,
    stop_event: asyncio.Event | None = None,
) -> bool:
    """Poll the memory server's ``/health`` until it answers or the time runs out."""
    from utils.internal_http_client import get_internal_http_client

    deadline = time.monotonic() + timeout_seconds
    delay = 0.5
    url = f"http://127.0.0.1:{MEMORY_SERVER_PORT}/health"
    while time.monotonic() < deadline:
        if stop_event is not None and stop_event.is_set():
            return False
        try:
            response = await get_internal_http_client().get(url, timeout=2.0)
            if response.status_code == 200:
                return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Memory server is not ready yet; keep polling with backoff until timeout.
            logger.debug("self_settings reconcile waiting for memory server /health: %s", exc)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 2.0)
    return False


def _recent_snapshot_sync(recent_path: Path) -> dict[str, Any]:
    """Read ``recent.json`` once under its lock: emptiness, content hash and mtime."""
    generation = capture_recent_generation(recent_path)
    with recent_file_access(recent_path, expected_generation=generation) as resolved:
        content_version = get_recent_content_version_unlocked(resolved)
        if not os.path.exists(resolved):
            return {
                "generation": generation,
                "content_version": content_version,
                "is_empty": True,
                "sha256": None,
                "mtime": None,
            }
        raw = read_recent_text_unlocked(resolved)
        is_empty = not raw.strip()
        if not is_empty:
            try:
                parsed = json.loads(raw)
                is_empty = isinstance(parsed, list) and not parsed
            except ValueError:
                is_empty = False
        return {
            "generation": generation,
            "content_version": content_version,
            "is_empty": is_empty,
            "sha256": None if is_empty else hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            "mtime": os.stat(resolved).st_mtime,
        }


def _clear_recent_if_unchanged_sync(
    recent_path: Path,
    baseline: dict[str, Any],
    startup_wall_ts: float,
    *,
    is_session_busy: Callable[[], bool] | None = None,
) -> str:
    """Empty ``recent.json`` only if it is still the exact pre-change history and no session is active."""
    try:
        with recent_file_access(recent_path, expected_generation=baseline["generation"]) as resolved:
            if callable(is_session_busy) and is_session_busy():
                return "session_active"
            if not os.path.exists(resolved):
                return "already_empty"
            if get_recent_content_version_unlocked(resolved) != baseline.get("content_version"):
                return "recent_modified"
            raw = read_recent_text_unlocked(resolved)
            if not raw.strip():
                return "already_empty"
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if isinstance(parsed, list) and not parsed:
                return "already_empty"
            if hashlib.sha256(raw.encode("utf-8")).hexdigest() != baseline.get("sha256"):
                return "recent_modified"
            if os.stat(resolved).st_mtime > startup_wall_ts:
                return "recent_modified"
            write_recent_payload_unlocked(resolved, [])
            set_recent_pending_unlocked(resolved, [])
            return "cleared"
    except RecentFileDeletedError:
        return "recent_deleted"


def _resolve_session_mgr(session_manager: Any, name: str) -> Any:
    try:
        return _service.resolve_session_manager(session_manager).get(name)
    except Exception:
        return None


def _session_busy(session_manager: Any, name: str) -> bool:
    mgr = _resolve_session_mgr(session_manager, name)
    return bool(
        mgr is not None
        and (getattr(mgr, "is_active", False) or getattr(mgr, "is_starting", False))
    )


async def _recover_recent_clears(
    rows: list[dict[str, Any]],
    *,
    ledger: SelfSettingsLedger,
    cm: Any,
    session_manager: Any,
    startup_wall_ts: float,
    wait_for_memory_ready: WaitForMemoryReady,
    stop_event: asyncio.Event | None,
    summary: dict[str, int],
) -> None:
    """Clear the recent history an interrupted persona-preset change left behind."""
    from utils.cloudsave_runtime import MaintenanceModeError, assert_cloudsave_writable

    waiting: list[tuple[dict[str, Any], Path, dict[str, Any]]] = []
    for row in rows:
        cid = str(row["change_id"])
        name = str(row.get("lanlan_name") or "")
        expected_sha = row.get("recent_baseline_sha256")
        if expected_sha == "":
            await ledger.clear_pending_recent_clear(cid, reason="already_empty")
            summary["recent_skipped"] += 1
            continue
        if not isinstance(expected_sha, str) or not expected_sha:
            await ledger.clear_pending_recent_clear(cid, reason="recent_provenance_missing")
            summary["recent_skipped"] += 1
            continue
        recent_path = Path(cm.memory_dir) / name / "recent.json"
        try:
            baseline = await asyncio.to_thread(_recent_snapshot_sync, recent_path)
        except RecentFileDeletedError:
            await ledger.clear_pending_recent_clear(cid, reason="recent_deleted")
            summary["recent_skipped"] += 1
            continue
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("self_settings reconcile could not read recent history of %s: %s", name, exc)
            summary["deferred"] += 1
            continue
        if baseline["is_empty"]:
            await ledger.clear_pending_recent_clear(cid, reason="already_empty")
            summary["recent_skipped"] += 1
            continue
        if baseline["sha256"] != expected_sha:
            await ledger.clear_pending_recent_clear(cid, reason="recent_provenance_mismatch")
            summary["recent_skipped"] += 1
            continue
        if baseline["mtime"] is not None and baseline["mtime"] > startup_wall_ts:
            await ledger.clear_pending_recent_clear(cid, reason="new_conversation_detected")
            summary["recent_skipped"] += 1
            continue
        if _session_busy(session_manager, name):
            await ledger.clear_pending_recent_clear(cid, reason="session_active")
            summary["recent_skipped"] += 1
            continue
        waiting.append((row, recent_path, baseline))
    if not waiting:
        return

    ready = await wait_for_memory_ready(stop_event=stop_event)
    if not ready:
        summary["deferred"] += len(waiting)
        return

    for row, recent_path, baseline in waiting:
        cid = str(row["change_id"])
        name = str(row.get("lanlan_name") or "")
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        deferred_row = False
        reason: str | None = None

        async def _verify_and_clear(*, admission_serialized: bool) -> str | None:
            nonlocal deferred_row
            if not admission_serialized and _session_busy(session_manager, name):
                return "session_active"
            try:
                characters = await _aload_characters_strict(cm)
            except Exception as exc:
                logger.warning("self_settings reconcile could not read characters: %s", exc)
                deferred_row = True
                return None
            if not admission_serialized and _session_busy(session_manager, name):
                return "session_active"
            payload = _character_payload(characters, name)
            recorded_uid = str(meta.get("character_uid") or "").strip() or None
            committed = meta.get("committed_persona_override", _MISSING)
            if payload is None or (
                recorded_uid is not None and _service._read_character_uid(payload) != recorded_uid
            ):
                return "character_changed"
            if committed is not _MISSING and _service._json_hash(
                get_reserved(payload, "persona_override", default=None)
            ) != _service._json_hash(committed):
                return "persona_changed"
            try:
                assert_cloudsave_writable(
                    cm, operation="save", target=f"memory/{name}/recent.json"
                )
            except MaintenanceModeError:
                # Cloud maintenance is running: leave the flag set for the next start.
                deferred_row = True
                return None
            busy_cb = None if admission_serialized else (lambda: _session_busy(session_manager, name))
            try:
                return await asyncio.to_thread(
                    _clear_recent_if_unchanged_sync,
                    recent_path,
                    baseline,
                    startup_wall_ts,
                    is_session_busy=busy_cb,
                )
            except (OSError, UnicodeDecodeError) as exc:
                logger.warning(
                    "self_settings reconcile could not clear recent history of %s: %s", name, exc
                )
                deferred_row = True
                return None

        async with _service._PERSONA_PRESET_SETTING_LOCK:
            async with character_config_mutation_lock:
                mgr = _resolve_session_mgr(session_manager, name)
                idle_runner = getattr(mgr, "run_while_session_idle", None) if mgr is not None else None
                if callable(idle_runner):
                    admitted, outcome = await idle_runner(
                        lambda: _verify_and_clear(admission_serialized=True)
                    )
                    reason = outcome if admitted else "session_active"
                else:
                    reason = await _verify_and_clear(admission_serialized=False)
        if deferred_row:
            summary["deferred"] += 1
            continue
        await ledger.clear_pending_recent_clear(cid, reason=reason)
        if reason == "cleared":
            summary["recent_cleared"] += 1
        else:
            summary["recent_skipped"] += 1


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def _strip_ui_sync_metadata(meta: dict[str, Any] | None) -> dict[str, Any]:
    cleaned = {k: v for k, v in (meta or {}).items() if k not in _UI_SYNC_META_KEYS}
    cleaned["partial_ui_only_recovered"] = True
    return cleaned


async def _settle_in_progress(
    row: dict[str, Any],
    *,
    ledger: SelfSettingsLedger,
    cm: Any,
    summary: dict[str, int],
) -> str:
    """Settle one in-progress row; returns ``applied``/``aborted``/``abandoned``/``deferred``."""
    cid = str(row["change_id"])
    spec = resolve_setting_spec(str(row.get("setting_key") or ""))
    if spec is None:
        await ledger.mark_abandoned(cid, reason="unknown_setting")
        summary["abandoned"] += 1
        return "abandoned"
    verdict = await classify_disk_state(spec, row, cm)
    if verdict == "unreadable":
        summary["deferred"] += 1
        return "deferred"
    if verdict in ("new", "new_ui_only"):
        finalize_kwargs: dict[str, Any] = {"stamp_applied_at": False}
        if verdict == "new_ui_only":
            meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else None
            finalize_kwargs["metadata"] = _strip_ui_sync_metadata(meta)
        try:
            await ledger.finalize_change(cid, **finalize_kwargs)
        except RuntimeError as exc:
            if str(exc) == "revert_target_not_applied":
                await ledger.mark_abandoned(cid, reason="revert_target_already_reverted")
                summary["abandoned"] += 1
                return "abandoned"
            raise
        summary["applied"] += 1
        return "applied"
    if verdict == "old":
        await ledger.abort_in_progress_change(cid)
        summary["aborted"] += 1
        return "aborted"
    await ledger.mark_abandoned(cid, reason="diverged")
    summary["abandoned"] += 1
    return "abandoned"


async def reconcile_self_settings_ledger(
    *,
    config_manager: Any = None,
    ledger: SelfSettingsLedger | None = None,
    session_manager: Any = None,
    current_owner_id: str | None = None,
    startup_wall_ts: float | None = None,
    wait_for_memory_ready: WaitForMemoryReady | None = None,
    stop_event: asyncio.Event | None = None,
) -> dict[str, int]:
    """Settle ledger rows a previous process left unfinished; returns a count summary."""
    summary = _new_summary()
    active_ledger = ledger or get_default_ledger()
    owner = current_owner_id or get_process_owner_id()
    started_at = float(startup_wall_ts) if startup_wall_ts is not None else time.time()
    if not await active_ledger.has_pending_reconciliation(exclude_owner_id=owner):
        return summary

    cm = config_manager or _service._get_config_manager()
    rows = await active_ledger.list_pending_reconciliation(exclude_owner_id=owner)
    recent_rows: list[dict[str, Any]] = []
    for row in rows:
        summary["checked"] += 1
        cid = str(row["change_id"])
        spec = resolve_setting_spec(str(row.get("setting_key") or ""))
        wants_recent_clear = bool(row.get("pending_recent_clear"))
        settled_as_applied = row.get("status") == STATUS_APPLIED
        if row.get("status") == STATUS_IN_PROGRESS:
            outcome = await _settle_in_progress(row, ledger=active_ledger, cm=cm, summary=summary)
            settled_as_applied = outcome == "applied"
            if outcome == "deferred":
                continue
        if not wants_recent_clear:
            continue
        if settled_as_applied and spec is not None and spec.storage == "persona_preset":
            recent_rows.append(row)
        elif row.get("status") != STATUS_IN_PROGRESS or settled_as_applied:
            # Nothing is owed (reverted, or not a persona preset): drop the flag.
            await active_ledger.clear_pending_recent_clear(cid, reason="not_applicable")
    if recent_rows:
        await _recover_recent_clears(
            recent_rows,
            ledger=active_ledger,
            cm=cm,
            session_manager=session_manager,
            startup_wall_ts=started_at,
            wait_for_memory_ready=wait_for_memory_ready or _default_wait_for_memory_ready,
            stop_event=stop_event,
            summary=summary,
        )
    return summary


_reconcile_task: asyncio.Task[Any] | None = None
_reconcile_stop: asyncio.Event | None = None


async def _run_reconcile_quietly(
    config_manager: Any,
    ledger: SelfSettingsLedger | None,
    startup_wall_ts: float,
    stop_event: asyncio.Event,
) -> None:
    try:
        summary = await reconcile_self_settings_ledger(
            config_manager=config_manager,
            ledger=ledger,
            startup_wall_ts=startup_wall_ts,
            stop_event=stop_event,
        )
        if summary.get("checked"):
            logger.info("self_settings startup reconciliation settled leftovers: %s", summary)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("self_settings startup reconciliation failed: %s", exc, exc_info=True)


def schedule_self_settings_reconciliation(
    config_manager: Any = None,
    *,
    ledger: SelfSettingsLedger | None = None,
) -> asyncio.Task[Any] | None:
    """Start the one-shot background reconciliation (detached; a second call is a no-op)."""
    global _reconcile_task, _reconcile_stop
    if _reconcile_task is not None and not _reconcile_task.done():
        return _reconcile_task
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    _reconcile_stop = asyncio.Event()
    _reconcile_task = loop.create_task(
        _run_reconcile_quietly(config_manager, ledger, time.time(), _reconcile_stop)
    )
    return _reconcile_task


async def aclose_self_settings_reconciliation(timeout: float = 2.0) -> None:
    """Stop the background reconciliation at shutdown."""
    global _reconcile_task, _reconcile_stop
    task, _reconcile_task = _reconcile_task, None
    stop, _reconcile_stop = _reconcile_stop, None
    if stop is not None:
        stop.set()
    if task is None or task.done():
        return
    task.cancel()
    try:
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=timeout)
    except asyncio.TimeoutError:
        logger.debug("self_settings reconciliation did not stop within %.1fs", timeout)
