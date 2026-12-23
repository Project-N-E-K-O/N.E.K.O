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

"""Core self-settings execution engine in ``main_server`` (L2).

Handles built-in ``self_settings`` 2-parameter tool calls, ask-user card
approvals, and drift-checked rollbacks. Router-layer capabilities (L3) are
pushed in through ``configure_host`` at startup by
``main_routers/self_settings_router.py`` to preserve module layering.
"""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, nullcontext
from contextvars import ContextVar
import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import inspect
import json
import os
from pathlib import Path
from typing import Any, Callable, Mapping
import uuid

from config import get_character_gender_kind
from config.prompts._gender import current_prompt_gender, prompt_character
from config.prompts.prompts_self_settings import (
    BOOL_OFF_LABEL,
    BOOL_ON_LABEL,
    CARD_REPORT_BACKUP_CLEANUP_WARNING,
    CARD_REPORT_RUNTIME_SYNC_WARNING,
    CONFLICT_DRIFT,
    DEFAULT_VALUE_LABEL,
    RESULT_APPLIED,
    RESULT_CARD_ASKED,
    RESULT_CARD_UNAVAILABLE,
    RESULT_CARD_WAITING,
    RESULT_GET_VALUE,
    RESULT_INVALID_REQUEST,
    RESULT_LIST_HEADER,
    RESULT_NOTHING_TO_UNDO,
    RESULT_REMOTE_ONLY_LOCAL,
    RESULT_ROLLED_BACK,
    RESULT_UNDO_HISTORY_NOTE,
    SELF_SETTINGS_TOOL_DESCRIPTION,
    SELF_SETTINGS_TOOL_NAME,
    SELF_SETTINGS_TOOL_REQUEST_DESCRIPTION,
    loc_self_settings,
    normalize_self_settings_lang,
    setting_human_label,
)
from config.ws_events import WsEventType
from main_logic.activity.system_signals import is_remote_backend_deployment
from main_logic.role_runtime import actions
from main_logic.role_runtime.execution import tool_action
from main_logic.self_settings import cards
from main_logic.self_settings.conflicts import ConflictChecker
from main_logic.self_settings.extractor import extract_self_settings_intent
from main_logic.self_settings.ledger import SelfSettingsLedger, get_default_ledger
from main_logic.self_settings.registry import (
    CONVERSATION_SETTING_DEFAULTS,
    PROACTIVE_PRESETS,
    PROACTIVE_WRITABLE_FIELDS,
    RiskTier,
    SETTING_SPECS,
    SettingSpec,
    effective_conversation_value,
    infer_proactive_mode,
    resolve_setting_spec,
    validate_and_coerce_value,
    value_matches,
)
from main_logic.tool_calling import ToolDefinition
from utils.character_memory import character_config_mutation_lock
from utils.cloudsave_runtime import MaintenanceModeError, assert_cloudsave_writable
from utils.config_manager import (
    delete_reserved,
    get_config_manager as _default_get_config_manager,
    get_reserved,
    set_reserved,
    strip_generated_persona_selection_prompt,
)
from utils.free_route import is_free_mainland_route
from utils.language_utils import get_global_language_full, is_supported_language_code, normalize_language_code
from utils.logger_config import get_module_logger
from utils.persona_presets import (
    build_persona_override_payload,
    get_persona_preset,
    list_persona_presets,
)
from utils.preferences import (
    aload_global_conversation_settings_snapshot,
    aload_ui_language_override,
    asave_ui_language_override,
    get_preferences_write_generation,
    save_global_conversation_settings_versioned,
    suppress_preferences_write_generation_bump,
)
from utils.recent_file import (
    RecentBackupCleanupError,
    RecentFileDeletedError,
    capture_recent_generation,
    clear_recovery_backups_unlocked,
    next_recent_context,
    queue_recent_context,
    read_recent_text_unlocked,
    recent_file_access,
    write_recent_payload,
)
from utils.screenshot_store import (
    get_screenshot_write_generation,
    is_local_save_enabled,
    set_local_save_enabled,
    suppress_screenshot_write_generation_bump,
)
from utils.voice_config import read_legacy_voice_id

logger = get_module_logger(__name__, "Main")

TOOL_NAME = SELF_SETTINGS_TOOL_NAME
_RELOAD_PERSONA_FALLBACK = "Persona settings updated, page will refresh shortly"

_CHARACTER_USER_KEY = "\u4e3b\u4eba"
_CHARACTER_CATGIRL_KEY = "\u732b\u5a18"
_CHARACTER_CURRENT_KEY = "\u5f53\u524d\u732b\u5a18"
_PROFILE_NAME_KEY = "\u6863\u6848\u540d"

_conflict_checker = ConflictChecker()
_GLOBAL_CONVERSATION_SETTINGS_LOCK = asyncio.Lock()
_SCREENSHOT_SETTING_LOCK = asyncio.Lock()
_CHARACTER_LANGUAGE_SETTING_LOCK = asyncio.Lock()
_PERSONA_PRESET_SETTING_LOCK = asyncio.Lock()
_PERSONA_PRESET_OWNERSHIP_SEQ: dict[str, int] = {}
_MISSING = object()
_UI_LANGUAGE_BROADCAST_REVISION: int = 0
_fallback_ui_language_lock: asyncio.Lock | None = None
_settings_global_write_generation: int = 0
_settings_char_write_generations: dict[str, int] = {}
_settings_noop_turn_watermarks: dict[tuple[str, str], tuple[int, tuple[float, int]]] = {}

# Late-binding L3 host hooks installed by main_routers/self_settings_router.py.
_HOST_HOOKS: dict[str, Any] = {}


@dataclass
class _WriteReceipt:
    # The shielded ledger task and its caller share just this operation's outcome.
    outcome: str = "failed"


_write_receipt: ContextVar[_WriteReceipt | None] = ContextVar("self_settings_receipt", default=None)


async def _run_cancellation_shielded(coro: Any) -> Any:
    """Run a persist+ledger unit to completion even if the caller is cancelled.

    Awaits the inner task across cancellation signals so a committed disk write
    never drops its corresponding SQLite ledger entry, then re-raises
    ``asyncio.CancelledError`` to the caller.
    """
    task = asyncio.ensure_future(coro)
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            cancelled = True
            if task.done():
                break
    if cancelled:
        if task.done() and not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.warning("self_settings shielded persist+ledger failed during cancellation: %s", exc)
        raise asyncio.CancelledError
    return result


async def _check_rollback_target_still_applied(
    active_ledger: SelfSettingsLedger,
    rollback_change_id: str | None,
) -> str | None:
    """Re-verify inside a serialized commit lock that the revert target is still applied."""
    if not rollback_change_id:
        return None
    target = await active_ledger.get_change(rollback_change_id)
    if target is None or target.get("status") != "applied":
        return "already_reverted"
    return None


def _snapshot_recent_provenance_sync(
    recent_path: Path,
    expected_generation: tuple[str, int] | None = None,
) -> str | None:
    """Return the cross-process provenance token for ``recent.json`` at change time.

    Returns ``""`` when the file is absent or empty, the UTF-8 SHA-256 hex digest when
    non-empty, or ``None`` if the file could not be inspected safely.
    """
    try:
        with recent_file_access(recent_path, expected_generation=expected_generation) as resolved:
            if not os.path.exists(resolved):
                return ""
            raw = read_recent_text_unlocked(resolved)
            if not raw.strip():
                return ""
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if isinstance(parsed, list) and not parsed:
                return ""
            return hashlib.sha256(raw.encode("utf-8")).hexdigest()
    except (RecentFileDeletedError, OSError, UnicodeDecodeError):
        return None


async def _aload_ui_language_override_strict() -> str | None:
    """Read the persisted UI language override strictly when the loader supports it."""
    if _hook_accepts_kwarg(aload_ui_language_override, "strict"):
        return await aload_ui_language_override(strict=True)
    return await aload_ui_language_override()


def _parse_hook_response_payload(res: Any) -> dict[str, Any] | None:
    """Extract a JSON dict body from a dict or Starlette/FastAPI ``JSONResponse``."""
    if isinstance(res, dict):
        return res
    raw_body = getattr(res, "body", None)
    if isinstance(raw_body, (bytes, bytearray)) and raw_body:
        try:
            parsed = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


async def _abort_ledger_change_shielded(
    active_ledger: SelfSettingsLedger,
    change_id: str | None,
) -> None:
    """Drop an in-progress ledger row whose setting write never happened (best effort).

    Only ``Exception`` is swallowed: anything else (a process dying) must leave the row
    behind, because startup reconciliation settles it from what the disk actually holds.
    """
    if not change_id:
        return
    try:
        await _run_cancellation_shielded(active_ledger.abort_in_progress_change(change_id))
    except Exception as exc:
        logger.warning("self_settings could not drop unused in-progress ledger row %s: %s", change_id, exc)


async def _abort_and_return(
    active_ledger: SelfSettingsLedger,
    change_id: str | None,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Drop the in-progress ledger row, then hand back ``payload`` unchanged."""
    await _abort_ledger_change_shielded(active_ledger, change_id)
    return payload


async def _begin_ledger_change_shielded(
    active_ledger: SelfSettingsLedger,
    **kwargs: Any,
) -> tuple[dict[str, Any] | None, str | None]:
    """Record an in-progress ledger row BEFORE the setting is written.

    Nothing has been written yet when this fails, so the caller simply stops: no disk
    change, no write-generation bump. Returns ``(row, None)`` or ``(None, error_code)``.
    """
    change_id = str(kwargs.pop("change_id", None) or f"sc-{uuid.uuid4().hex[:12]}")
    try:
        change = await _run_cancellation_shielded(active_ledger.begin_change(change_id=change_id, **kwargs))
    except asyncio.CancelledError:
        # The row may have been written before the cancellation landed; nothing else
        # will ever write the setting for it.
        await _abort_ledger_change_shielded(active_ledger, change_id)
        raise
    except RuntimeError as exc:
        if str(exc) == "revert_target_not_applied":
            return None, "already_reverted"
        logger.error("self_settings ledger write failed: %s", exc)
        return None, "ledger_write_failed"
    except Exception as exc:
        logger.error("self_settings ledger write failed: %s", exc)
        return None, "ledger_write_failed"
    return change, None


async def _finalize_ledger_change_shielded(
    active_ledger: SelfSettingsLedger,
    change_id: str,
    *,
    character_name: str,
    setting_key: str,
    target_scope: str = "global",
    turn_check_order: tuple[float, int] | None = None,
    watermark_target_value: Any = _MISSING,
    **kwargs: Any,
) -> tuple[dict[str, Any] | None, str | None]:
    """Promote an in-progress ledger row to ``applied`` once the setting is on disk.

    Shielded from cancellation. When this fails the setting is already written: the
    write generation still advances (the disk did change), the row stays ``in_progress``,
    and startup reconciliation promotes it from what the disk holds.
    """
    # The setting has already changed. Until the ledger confirms it, suppress
    # replay of both the undo request and its nested rollback without claiming
    # success. A new lookup could otherwise select a later change to this key.
    receipt = _write_receipt.get()
    if receipt is not None:
        receipt.outcome = "unknown"
    try:
        change = await _run_cancellation_shielded(active_ledger.finalize_change(change_id, **kwargs))
    except RuntimeError as exc:
        bump_settings_write_generation(character_name, scope=target_scope)
        if str(exc) == "revert_target_not_applied":
            return None, "already_reverted"
        logger.error("self_settings ledger write failed: %s", exc)
        return None, "ledger_write_failed"
    except Exception as exc:
        bump_settings_write_generation(character_name, scope=target_scope)
        logger.error("self_settings ledger write failed: %s", exc)
        return None, "ledger_write_failed"
    # Advance the concurrency fence inside the cancellation-shielded commit unit immediately
    # after both config persistence and ledger commit succeed (before lock release or notices).
    # Sidecar commits carrying ``turn_check_order`` record an originating-turn watermark so
    # earlier sidecar turns never abort newer concurrent sidecar turns; authoritative commits
    # advance ``settings_write_generation``.
    if turn_check_order is not None:
        record_turn_check_order(
            character_name,
            scope=target_scope,
            setting_key=setting_key,
            order=turn_check_order,
            target_value=(
                (change or {}).get("new_value")
                if watermark_target_value is _MISSING
                else watermark_target_value
            ),
        )
    else:
        bump_settings_write_generation(character_name, scope=target_scope)
    # A cancelled caller still waits for the shielded commit, then receives
    # CancelledError instead of the result. Never let it undo another row on retry.
    if receipt is not None:
        receipt.outcome = "done"
    return change, None


async def _clear_pending_recent_clear_shielded(
    active_ledger: SelfSettingsLedger,
    change_id: str | None,
    *,
    reason: str | None = None,
) -> None:
    """Record that the recent-history clear a change owed is done (best effort)."""
    if not change_id:
        return
    try:
        await _run_cancellation_shielded(
            active_ledger.clear_pending_recent_clear(change_id, reason=reason)
        )
    except Exception as exc:
        logger.warning("self_settings could not clear pending-recent-clear flag %s: %s", change_id, exc)


def _global_authoritative_write_generation() -> int:
    """Return the monotonic global authoritative settings-write generation."""
    return (
        _settings_global_write_generation
        + get_preferences_write_generation()
        + get_screenshot_write_generation()
    )


def get_settings_write_generation(character_name: str | None = None) -> int:
    """Return the monotonic settings-write generation for ``character_name`` (or global aggregate)."""
    base = _global_authoritative_write_generation()
    name = character_name.strip() if isinstance(character_name, str) else ""
    if name:
        return base + _settings_char_write_generations.get(name, 0)
    return base + sum(_settings_char_write_generations.values())


def _noop_watermark_bucket(character_name: str | None, *, scope: str = "global") -> str:
    name = character_name.strip() if isinstance(character_name, str) else ""
    norm_scope = (scope or "global").strip().lower()
    if norm_scope in ("global", "user") or not name:
        return "__global__"
    return name


def _noop_watermark_fields(setting_key: str, target_value: Any = None) -> tuple[str, ...]:
    """Expand composite settings into the concrete field keys used for no-op watermarks."""
    key = (setting_key or "").strip()
    if not key:
        return ()
    if key == "proactive.mode":
        if isinstance(target_value, str) and target_value in PROACTIVE_PRESETS:
            return tuple(PROACTIVE_PRESETS[target_value].keys())
        if isinstance(target_value, Mapping):
            matched = tuple(k for k in target_value if k in PROACTIVE_WRITABLE_FIELDS)
            return matched or tuple(PROACTIVE_WRITABLE_FIELDS)
        return tuple(PROACTIVE_WRITABLE_FIELDS)
    return (key,)


def record_turn_check_order(
    character_name: str | None,
    *,
    scope: str = "global",
    setting_key: str,
    order: tuple[float, int],
    target_value: Any = None,
) -> None:
    """Record a monotonic originating-turn watermark for a sidecar action on ``setting_key``."""
    fields = _noop_watermark_fields(setting_key, target_value)
    if not fields:
        return
    bucket = _noop_watermark_bucket(character_name, scope=scope)
    auth_gen = (
        _global_authoritative_write_generation()
        if bucket == "__global__"
        else get_settings_write_generation(bucket)
    )
    for field_key in fields:
        watermark_key = (bucket, field_key)
        prev = _settings_noop_turn_watermarks.get(watermark_key)
        if prev is None or prev[0] < auth_gen or (prev[0] == auth_gen and order > prev[1]):
            _settings_noop_turn_watermarks[watermark_key] = (auth_gen, order)


def is_turn_check_superseded_by_order(
    character_name: str | None,
    *,
    setting_key: str,
    order: tuple[float, int],
    target_value: Any = None,
) -> bool:
    """Return True if a newer sidecar action on any overlapping field supersedes ``order``."""
    fields = _noop_watermark_fields(setting_key, target_value)
    if not fields:
        return False
    name = character_name.strip() if isinstance(character_name, str) else ""
    global_gen = _global_authoritative_write_generation()
    char_gen = get_settings_write_generation(name) if name else global_gen
    for field_key in fields:
        global_mark = _settings_noop_turn_watermarks.get(("__global__", field_key))
        if global_mark is not None and global_mark[0] == global_gen and global_mark[1] > order:
            return True
        if name:
            char_mark = _settings_noop_turn_watermarks.get((name, field_key))
            if char_mark is not None and char_mark[0] == char_gen and char_mark[1] > order:
                return True
    return False


record_turn_check_noop_order = record_turn_check_order
is_turn_check_superseded_by_noop = is_turn_check_superseded_by_order


def bump_settings_write_generation(
    character_name: str | None = None,
    *,
    scope: str = "global",
) -> int:
    """Advance global or per-character monotonic settings-write generation after mutation or card emission."""
    global _settings_global_write_generation
    name = character_name.strip() if isinstance(character_name, str) else ""
    norm_scope = (scope or "global").strip().lower()
    if norm_scope in ("global", "user") or not name:
        _settings_global_write_generation += 1
        _settings_noop_turn_watermarks.clear()
        return get_settings_write_generation(name or None)
    _settings_char_write_generations[name] = _settings_char_write_generations.get(name, 0) + 1
    for watermark_key in [k for k in _settings_noop_turn_watermarks if k[0] == name]:
        _settings_noop_turn_watermarks.pop(watermark_key, None)
    return get_settings_write_generation(name)


def configure_host(**hooks: Any) -> None:
    """Register L3 router capabilities into the L2 self-settings engine."""
    for name, value in hooks.items():
        if value is None:
            _HOST_HOOKS.pop(name, None)
        else:
            _HOST_HOOKS[name] = value


_CARD_SEND_LOCKS: dict[tuple[str, str], asyncio.Lock] = {}
_CARD_FRAME_SEND_TIMEOUT_SECONDS = 5.0


def reset_host_for_tests() -> None:
    """Clear registered L3 hooks and reset event-loop-bound locks (intended for unit tests)."""
    global _GLOBAL_CONVERSATION_SETTINGS_LOCK
    global _SCREENSHOT_SETTING_LOCK
    global _CHARACTER_LANGUAGE_SETTING_LOCK
    global _PERSONA_PRESET_SETTING_LOCK
    global _fallback_ui_language_lock
    _HOST_HOOKS.clear()
    _persona_backup_cleanups.clear()
    _CARD_SEND_LOCKS.clear()
    _settings_noop_turn_watermarks.clear()
    _GLOBAL_CONVERSATION_SETTINGS_LOCK = asyncio.Lock()
    _SCREENSHOT_SETTING_LOCK = asyncio.Lock()
    _CHARACTER_LANGUAGE_SETTING_LOCK = asyncio.Lock()
    _PERSONA_PRESET_SETTING_LOCK = asyncio.Lock()
    _fallback_ui_language_lock = None


def _get_config_manager() -> Any:
    hook = _HOST_HOOKS.get("get_config_manager")
    if callable(hook):
        return hook()
    return _default_get_config_manager()


def resolve_session_manager(session_manager: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
    """Return the caller-supplied session manager mapping or fall back to host state."""
    if isinstance(session_manager, Mapping):
        return session_manager
    hook = _HOST_HOOKS.get("get_session_manager")
    if callable(hook):
        try:
            sm = hook()
            if isinstance(sm, Mapping):
                return sm
        except Exception as exc:
            logger.debug("self_settings host session_manager lookup failed: %s", type(exc).__name__)
    return {}


def _get_ui_language_lock() -> asyncio.Lock:
    global _fallback_ui_language_lock
    hook = _HOST_HOOKS.get("ui_language_sync_lock")
    if hook is not None:
        return hook() if callable(hook) else hook
    if _fallback_ui_language_lock is None:
        _fallback_ui_language_lock = asyncio.Lock()
    return _fallback_ui_language_lock


def _get_ugc_sync_lock() -> Any:
    hook = _HOST_HOOKS.get("ugc_sync_lock")
    if hook is not None:
        return hook() if callable(hook) else hook
    return character_config_mutation_lock


def _json_hash(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _append_profile_rename_event_fallback(profile: dict[str, Any], old_name: str, new_name: str) -> None:
    old_clean = str(old_name or "").strip()
    new_clean = str(new_name or "").strip()
    if old_clean == new_clean:
        return
    existing = get_reserved(profile, "ai_context", "rename_events", default=[])
    events = [ev for ev in existing if isinstance(ev, dict)] if isinstance(existing, list) else []
    new_event = {
        "type": "profile_rename",
        "old_name": old_clean,
        "new_name": new_clean,
        "renamed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    if events:
        last = events[-1]
        if (
            last.get("type") == new_event["type"]
            and str(last.get("old_name") or "") == old_clean
            and str(last.get("new_name") or "") == new_clean
        ):
            return
    events.append(new_event)
    set_reserved(profile, "ai_context", "rename_events", events[-20:])


async def _notify_settings_changed(
    revision: int,
    changed_keys: list[str],
    *,
    ui_language: str | None = None,
    ui_language_revision: int | None = None,
) -> None:
    """Broadcast a settings-change notice across live WebSocket windows via late-bound lookup."""
    try:
        from utils import chat_avatar_connections

        notifier = getattr(chat_avatar_connections, "notify_conversation_settings_changed", None)
        if not callable(notifier):
            return
        kwargs: dict[str, Any] = {"ui_language": ui_language}
        if ui_language_revision is not None:
            try:
                sig = inspect.signature(notifier)
                if (
                    "ui_language_revision" in sig.parameters
                    or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD
                        for p in sig.parameters.values()
                    )
                ):
                    kwargs["ui_language_revision"] = ui_language_revision
            except (TypeError, ValueError):
                kwargs["ui_language_revision"] = ui_language_revision
        res = notifier(revision, list(changed_keys), **kwargs)
        if inspect.isawaitable(res):
            await res
    except Exception as exc:
        logger.debug("self_settings WS settings broadcast skipped: %s", type(exc).__name__)


def _format_value_display(spec: SettingSpec | None, value: Any, lang: str) -> str:
    if isinstance(value, bool):
        return loc_self_settings(BOOL_ON_LABEL if value else BOOL_OFF_LABEL, lang)
    if value is None:
        return loc_self_settings(DEFAULT_VALUE_LABEL, lang)
    if isinstance(value, dict):
        if "mode" in value and isinstance(value.get("mode"), str):
            return str(value["mode"])
        parts: list[str] = []
        for k, v in value.items():
            k_label = setting_human_label(k, lang) if k in SETTING_SPECS else str(k)
            v_spec = SETTING_SPECS.get(k)
            v_disp = _format_value_display(v_spec, v, lang) if v_spec is not None else str(v)
            parts.append(f"{k_label}: {v_disp}")
        return ", ".join(parts)
    if spec is not None and spec.key == "character.persona_preset" and isinstance(value, str):
        preset = get_persona_preset(value, gender=current_prompt_gender())
        if isinstance(preset, dict):
            display = str(preset.get("display_name") or "").strip()
            if display:
                return display
    return str(value)


def build_tool_definition(lang: str = "zh", handler: Any = None) -> ToolDefinition:
    """Build the compact 2-param built-in ``self_settings`` ``ToolDefinition`` for the given locale."""
    norm_lang = normalize_self_settings_lang(lang)
    return ToolDefinition(
        name=TOOL_NAME,
        description=loc_self_settings(SELF_SETTINGS_TOOL_DESCRIPTION, norm_lang),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "get", "set", "undo"],
                },
                "request": {
                    "type": "string",
                    "description": loc_self_settings(SELF_SETTINGS_TOOL_REQUEST_DESCRIPTION, norm_lang),
                },
            },
            "required": ["action"],
        },
        handler=handler,
        metadata={"source": "builtin"},
    )


async def _collect_available_voices(cm: Any) -> dict[str, dict[str, Any]]:
    """Gather all voices currently selectable on this backend route."""
    catalog: dict[str, dict[str, Any]] = {}
    try:
        stored = await asyncio.to_thread(cm.get_voices_for_current_api, for_listing=True)
        if isinstance(stored, dict):
            for vid, meta in stored.items():
                catalog[str(vid)] = dict(meta) if isinstance(meta, dict) else {"name": str(vid)}
    except Exception as exc:
        logger.debug("self_settings stored voice listing failed: %s", type(exc).__name__)

    try:
        from utils.tts import provider_registry as tts_provider_registry
        from utils.tts.native_voice_registry import (
            get_active_realtime_native_provider_for_ui,
            get_native_voice_catalog_for_ui,
        )

        core_config = await cm.aget_core_config()
        winning = tts_provider_registry.selected_provider_key(core_config or {}, cm)
        preset_cat = (
            tts_provider_registry.preset_catalog_for_ui(winning, core_config)
            if winning
            else None
        )
        if isinstance(preset_cat, dict):
            for vid, meta in preset_cat.items():
                catalog.setdefault(str(vid), dict(meta) if isinstance(meta, dict) else {"name": str(vid)})
        elif winning is None:
            native_provider = get_active_realtime_native_provider_for_ui(cm)
            if native_provider:
                native_cat = get_native_voice_catalog_for_ui(native_provider) or {}
                for vid, meta in native_cat.items():
                    catalog.setdefault(str(vid), dict(meta) if isinstance(meta, dict) else {"name": str(vid)})
        if is_free_mainland_route(
            (core_config or {}).get("CORE_API_TYPE") == "free", (core_config or {}).get("CORE_URL"),
        ):
            from utils.api_config_loader import get_free_voices

            free_voices = get_free_voices() or {}
            for label, vid in free_voices.items():
                catalog.setdefault(str(vid), {"name": str(label)})
    except Exception as exc:
        logger.debug("self_settings provider voice catalog lookup failed: %s", type(exc).__name__)

    return catalog


async def _resolve_voice_candidate(
    cm: Any,
    raw_voice: str,
    *,
    catalog: dict[str, dict[str, Any]] | None = None,
) -> tuple[str, bool]:
    """Match a user voice id or display name against active voices and validate compatibility."""
    cleaned = str(raw_voice or "").strip()
    if not cleaned:
        return "", False

    available = catalog if catalog is not None else await _collect_available_voices(cm)
    resolved = cleaned
    if cleaned in available:
        resolved = cleaned
    else:
        lowered = cleaned.lower()
        for vid, meta in available.items():
            if vid.lower() == lowered:
                resolved = vid
                break
            candidates = (
                meta.get("name"),
                meta.get("display_name"),
                meta.get("title"),
                meta.get("voice_name"),
            )
            if any(isinstance(c, str) and c.strip().lower() == lowered for c in candidates):
                resolved = vid
                break
        else:
            matches = [
                vid
                for vid, meta in available.items()
                if any(
                    isinstance(meta.get(field), str) and lowered in meta[field].strip().lower()
                    for field in ("name", "display_name", "title", "voice_name")
                )
            ]
            if len(matches) == 1:
                resolved = matches[0]

    try:
        valid = bool(await asyncio.to_thread(cm.validate_voice_id, resolved))
    except Exception:
        valid = False
    return resolved, valid


_LEGACY_PERSONA_DISPLAY_ALIASES = {
    "经典元气猫娘": "classic_genki",
    "經典元氣貓娘": "classic_genki",
    "傲娇毒舌小猫": "tsundere_helper",
    "傲嬌毒舌小貓": "tsundere_helper",
    "傲娇炸毛小猫": "tsundere_helper",
    "傲嬌炸毛小貓": "tsundere_helper",
    "优雅全能管家": "elegant_butler",
    "優雅全能管家": "elegant_butler",
    "优雅全能执事": "elegant_butler",
    "貼心助理": "caring_assistant",
    "贴心助理": "caring_assistant",
}


def _resolve_persona_preset_candidate(raw_value: Any, lang: str) -> tuple[bool, str | None]:
    """Resolve a persona preset id or display name (``None`` clears to default)."""
    if raw_value is None:
        return True, None
    cleaned = str(raw_value).strip()
    if not cleaned:
        return True, None
    alias_target = _LEGACY_PERSONA_DISPLAY_ALIASES.get(cleaned)
    if alias_target and get_persona_preset(alias_target) is not None:
        return True, alias_target
    if get_persona_preset(cleaned) is not None:
        return True, cleaned
    # Either wording names the preset, whichever gender the card has.
    presets = [
        item
        for gender in ("female", "male")
        for item in list_persona_presets(lang=normalize_language_code(lang, format="full"), gender=gender)
    ]
    lowered = cleaned.lower()
    for item in presets:
        pid = str(item.get("preset_id") or "").strip()
        dname = str(item.get("display_name") or "").strip()
        if pid.lower() == lowered or (dname and dname.lower() == lowered):
            return True, pid
    partial = {
        str(item.get("preset_id") or "").strip()
        for item in presets
        if lowered in str(item.get("display_name") or "").strip().lower()
        or lowered in str(item.get("summary_fallback") or "").strip().lower()
    }
    if len(partial) == 1 and "" not in partial:
        return True, partial.pop()
    return False, None


def _read_character_uid(char_payload: Any) -> str | None:
    """Return the character's stored ``character_uid`` (from ``_reserved`` or legacy top-level), or None."""
    if not isinstance(char_payload, dict):
        return None
    raw = get_reserved(char_payload, "character_uid", default=None, legacy_keys=("character_uid",))
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


async def add_preset_change_genders(changes: list[dict[str, Any]]) -> None:
    """Add to each preset change the gender kind of its character, which picks the preset's name shown.

    Found by ``character_uid``: the character may be called something else now, and another one may have its old name.
    """
    changes = [change for change in changes if change["setting_key"] == "character.persona_preset"]
    if not changes:
        return
    cards_by_name = (await _get_config_manager().aload_characters()).get(_CHARACTER_CATGIRL_KEY)
    genders = {
        _read_character_uid(card): get_character_gender_kind(card)
        for card in (cards_by_name.values() if isinstance(cards_by_name, dict) else ())
        if isinstance(card, dict)
    }
    for change in changes:
        uid = (change.get("metadata") or {}).get("character_uid")
        change["target_gender"] = genders.get(uid, "") if uid else ""


def _character_cas_hash(character_uid: str | None, value: Any) -> str:
    """Hash both a character's identity (``character_uid``) and its current value for CAS."""
    return _json_hash({"uid": character_uid, "value": value})


async def _read_current_setting_state(
    spec: SettingSpec,
    character_name: str,
    *,
    session_manager: dict | None = None,
) -> dict[str, Any]:
    """Read current value, CAS token (revision or hash), and context needed for conflicts."""
    cm = _get_config_manager()
    sm = resolve_session_manager(session_manager)
    conv_snapshot = await aload_global_conversation_settings_snapshot()
    conv = dict(conv_snapshot.settings)

    if spec.storage == "proactive_mode":
        mode = infer_proactive_mode(conv)
        return {
            "value": mode,
            "raw_settings": conv,
            "conversation_settings": conv,
            "cas_revision": conv_snapshot.revision,
            "cas_hash": None,
            "target_scope": "global",
            "target_name": "",
        }

    if spec.storage == "conversation":
        return {
            "value": effective_conversation_value(conv, spec.key),
            "conversation_settings": conv,
            "cas_revision": conv_snapshot.revision,
            "cas_hash": None,
            "target_scope": "global",
            "target_name": "",
        }

    if spec.storage == "screenshot":
        current_enabled = await asyncio.to_thread(is_local_save_enabled)
        return {
            "value": current_enabled,
            "conversation_settings": conv,
            "cas_revision": None,
            "cas_hash": _json_hash(current_enabled),
            "target_scope": "global",
            "target_name": "",
        }

    if spec.storage == "ui_language":
        current_ui_lang = await aload_ui_language_override()
        effective = current_ui_lang or get_global_language_full()
        return {
            "value": effective,
            "raw_override": current_ui_lang,
            "conversation_settings": conv,
            "cas_revision": None,
            "cas_hash": _json_hash(current_ui_lang),
            "target_scope": "global",
            "target_name": "",
        }

    characters = await cm.aload_characters()

    if spec.storage == "character_language":
        char_payload = (characters.get(_CHARACTER_CATGIRL_KEY) or {}).get(character_name)
        char_uid = _read_character_uid(char_payload)
        read_hook = _HOST_HOOKS.get("read_character_language_preference")
        durable_lang: str | None = None
        durable_available = False
        if callable(read_hook):
            try:
                raw_durable = await read_hook(character_name)
                durable_available = True
                if isinstance(raw_durable, str) and is_supported_language_code(raw_durable):
                    durable_lang = normalize_language_code(raw_durable, format="full")
                elif raw_durable is None or raw_durable == "":
                    durable_lang = None
                else:
                    durable_lang = str(raw_durable)
            except Exception:
                durable_lang = None
        current_lang = durable_lang
        if not current_lang:
            mgr = sm.get(character_name)
            mgr_lang = getattr(mgr, "user_language", None) if mgr is not None else None
            if isinstance(mgr_lang, str) and is_supported_language_code(mgr_lang):
                current_lang = normalize_language_code(mgr_lang, format="full")
        cas_basis = durable_lang if durable_available else current_lang
        return {
            "value": current_lang,
            "durable_value": durable_lang,
            "durable_available": durable_available,
            "conversation_settings": conv,
            "character_payload": char_payload,
            "character_uid": char_uid,
            "cas_revision": None,
            "cas_hash": _character_cas_hash(char_uid, cas_basis),
            "target_scope": f"character:{character_name}",
            "target_name": character_name,
        }

    if spec.storage == "voice":
        char_payload = (characters.get(_CHARACTER_CATGIRL_KEY) or {}).get(character_name)
        char_uid = _read_character_uid(char_payload)
        old_voice = ""
        if isinstance(char_payload, dict):
            old_voice = read_legacy_voice_id(
                get_reserved(char_payload, "voice_id", default="", legacy_keys=("voice_id",))
            )
        starting_hook = _HOST_HOOKS.get("is_voice_session_starting")
        if callable(starting_hook):
            is_starting = bool(starting_hook(character_name, characters, sm))
        else:
            mgr = sm.get(character_name)
            is_starting = bool(
                mgr is not None
                and character_name == characters.get(_CHARACTER_CURRENT_KEY, "")
                and getattr(mgr, "is_starting", False)
                and not getattr(mgr, "is_active", False)
                and (getattr(mgr, "starting_input_mode", None) or getattr(mgr, "input_mode", "")) == "audio"
            )
        return {
            "value": old_voice,
            "conversation_settings": conv,
            "character_payload": char_payload,
            "character_uid": char_uid,
            "voice_session_starting": is_starting,
            "cas_revision": None,
            "cas_hash": _character_cas_hash(char_uid, old_voice),
            "target_scope": f"character:{character_name}",
            "target_name": character_name,
        }

    if spec.storage == "persona_preset":
        char_payload = (characters.get(_CHARACTER_CATGIRL_KEY) or {}).get(character_name)
        char_uid = _read_character_uid(char_payload)
        override = (
            get_reserved(char_payload, "persona_override", default=None)
            if isinstance(char_payload, dict)
            else None
        )
        current_preset = (
            str(override.get("preset_id") or "").strip() or None
            if isinstance(override, dict)
            else None
        )
        return {
            "value": current_preset,
            "conversation_settings": conv,
            "character_payload": char_payload,
            "character_uid": char_uid,
            "cas_revision": None,
            "cas_hash": _character_cas_hash(char_uid, override),
            "target_scope": f"character:{character_name}",
            "target_name": character_name,
        }

    if spec.storage == "user_profile":
        profile = characters.get(_CHARACTER_USER_KEY)
        profile_dict = copy.deepcopy(profile) if isinstance(profile, dict) else {}
        public_profile = {
            k: v
            for k, v in profile_dict.items()
            if k != "_reserved" and not str(k).startswith("_")
        }
        return {
            "value": public_profile,
            "conversation_settings": conv,
            "cas_revision": None,
            "cas_hash": _json_hash(profile_dict),
            "target_scope": "user",
            "target_name": str(profile_dict.get(_PROFILE_NAME_KEY) or ""),
        }

    if spec.storage == "user_rename":
        profile = characters.get(_CHARACTER_USER_KEY)
        profile_dict = profile if isinstance(profile, dict) else {}
        current_name = str(profile_dict.get(_PROFILE_NAME_KEY) or "").strip()
        return {
            "value": current_name,
            "conversation_settings": conv,
            "cas_revision": None,
            "cas_hash": _json_hash(current_name),
            "target_scope": "user",
            "target_name": current_name,
        }

    return {
        "value": None,
        "conversation_settings": conv,
        "cas_revision": None,
        "cas_hash": None,
        "target_scope": spec.scope,
        "target_name": character_name if spec.scope == "character" else "",
    }


async def read_current_setting_value(
    spec: SettingSpec,
    character_name: str,
    *,
    session_manager: dict | None = None,
) -> tuple[bool, Any]:
    """Read the current value for ``spec``; fail-soft returns ``(False, None)``.

    For ``ui.language``, returns the normalized ``raw_override`` (``None`` when
    following system default) so reset-to-default checks match ledger ``new_value``.
    """
    if spec is None or not spec.is_writable:
        return False, None
    try:
        state = await _read_current_setting_state(spec, character_name, session_manager=session_manager)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug(
            "[SelfSettings] read_current_setting_value failed key=%s err=%s",
            getattr(spec, "key", ""),
            type(exc).__name__,
        )
        return False, None
    if not isinstance(state, dict) or "value" not in state:
        return False, None
    if spec.key == "ui.language" and "raw_override" in state:
        raw_override = state.get("raw_override")
        if isinstance(raw_override, str) and is_supported_language_code(raw_override):
            return True, normalize_language_code(raw_override, format="full")
        return True, raw_override
    return True, state.get("value")


async def read_current_proactive_mode_snapshot(
    character_name: str,
    *,
    session_manager: dict | None = None,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """Read the current ``proactive.mode`` and backing conversation snapshot in one read."""
    spec = SETTING_SPECS.get("proactive.mode")
    if spec is None or not spec.is_writable:
        return False, None, None
    try:
        state = await _read_current_setting_state(spec, character_name, session_manager=session_manager)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug(
            "[SelfSettings] read_current_proactive_mode_snapshot failed err=%s",
            type(exc).__name__,
        )
        return False, None, None
    if not isinstance(state, dict) or "value" not in state:
        return False, None, None
    mode = state.get("value")
    conv = state.get("conversation_settings")
    return (
        True,
        str(mode) if isinstance(mode, str) else None,
        dict(conv) if isinstance(conv, Mapping) else None,
    )


_DEFAULT_RESET_CLAIM_TOKENS: frozenset[str] = frozenset({
    "none",
    "null",
    "default",
    "clear",
    "reset",
    "system",
    "system default",
    "system_default",
    "follow system",
    "follow_system",
    "follow system default",
    "默认",
    "預設",
    "恢复默认",
    "恢復預設",
    "系统默认",
    "系統預設",
    "跟随系统",
    "跟隨系統",
    "跟随系统默认",
    "跟隨系統預設",
    "清除",
    "デフォルト",
    "初期値",
    "システムデフォルト",
    "기본값",
    "시스템 기본값",
    "по умолчанию",
    "системный",
    "predeterminado",
    "por defecto",
    "padrão",
    "padrao",
})
_UI_LANGUAGE_AUTO_CLAIM_TOKENS: frozenset[str] = frozenset({
    "auto",
    "automatic",
    "自动",
    "自動",
})


def resolve_default_reset_value(spec: SettingSpec | None) -> tuple[bool, Any]:
    """Return ``(has_default, canonical_default)`` for a writable setting's reset-to-default target."""
    if spec is None or not spec.is_writable:
        return False, None
    if spec.key in ("ui.language", "character.persona_preset"):
        return True, None
    if spec.key == "proactive.mode":
        return True, "normal"
    if spec.default_value is not None:
        return True, spec.default_value
    if spec.key in CONVERSATION_SETTING_DEFAULTS:
        return True, CONVERSATION_SETTING_DEFAULTS[spec.key]
    return False, None


def _is_default_reset_claim_token(spec: SettingSpec, raw_value: Any) -> bool:
    if not isinstance(raw_value, str):
        return False
    cleaned = " ".join(raw_value.strip().lower().split())
    if not cleaned:
        return False
    if cleaned in _DEFAULT_RESET_CLAIM_TOKENS:
        return True
    return spec.key == "ui.language" and cleaned in _UI_LANGUAGE_AUTO_CLAIM_TOKENS


async def resolve_claimed_setting_value(
    spec: SettingSpec,
    raw_value: Any,
    *,
    character_name: str,
    lang: str,
    config_manager: Any = None,
) -> tuple[bool, Any]:
    """Resolve a ``claimed_done`` target value using the same coercion/name lookup as writes.

    Returns ``(True, canonical_value)`` only when ``raw_value`` cleanly resolves to a
    comparable canonical value; returns ``(False, None)`` when ambiguous or unresolvable
    so callers fail soft rather than flagging a valid ledger match as ``no_record``.
    """
    del character_name
    if spec is None or not spec.is_writable:
        return False, None
    if raw_value is None:
        return resolve_default_reset_value(spec)
    ok, coerced, _err = validate_and_coerce_value(spec, raw_value)
    if not ok:
        if _is_default_reset_claim_token(spec, raw_value):
            return resolve_default_reset_value(spec)
        return False, None
    norm_lang = normalize_self_settings_lang(lang)
    if spec.key == "character.voice_id":
        cm = config_manager or _get_config_manager()
        try:
            resolved_voice, voice_valid = await _resolve_voice_candidate(cm, str(coerced))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug(
                "[SelfSettings] resolve_claimed_setting_value voice lookup failed: %s",
                type(exc).__name__,
            )
            return False, None
        if not voice_valid or not resolved_voice:
            return False, None
        return True, resolved_voice
    if spec.key == "character.persona_preset":
        preset_ok, resolved_preset = _resolve_persona_preset_candidate(coerced, norm_lang)
        if not preset_ok:
            if _is_default_reset_claim_token(spec, raw_value):
                return resolve_default_reset_value(spec)
            return False, None
        return True, resolved_preset
    return True, coerced


_UNSET_EXPECTED = object()


def _hook_accepts_kwarg(hook: Any, kwarg_name: str) -> bool:
    """Return True if ``hook`` accepts keyword argument ``kwarg_name`` or ``**kwargs``."""
    try:
        sig = inspect.signature(hook)
    except (TypeError, ValueError):
        return False
    return kwarg_name in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


def _extract_ui_sync_rollback_meta(
    record: dict[str, Any] | None,
) -> tuple[str, str | None, str | None, str | None]:
    """Return ``(synced_char_name, synced_char_from, synced_char_to, synced_char_uid)`` from ledger metadata."""
    rb_meta = record.get("metadata") if isinstance(record, dict) else None
    if not isinstance(rb_meta, dict):
        return "", None, None, None
    char_name = str(rb_meta.get("synced_character_name") or "").strip()
    from_raw = rb_meta.get("synced_character_language_from")
    char_from = (
        normalize_language_code(from_raw, format="full")
        if isinstance(from_raw, str) and is_supported_language_code(from_raw)
        else None
    )
    to_raw = rb_meta.get("synced_character_language_to")
    char_to = (
        normalize_language_code(to_raw, format="full")
        if isinstance(to_raw, str) and is_supported_language_code(to_raw)
        else None
    )
    uid_raw = rb_meta.get("synced_character_uid")
    char_uid = uid_raw.strip() if isinstance(uid_raw, str) and uid_raw.strip() else None
    return char_name, char_from, char_to, char_uid


@dataclass(frozen=True)
class _PersonaBackupCleanup:
    change_id: str
    character_uid: str | None
    generation: tuple[str, int]
    scope: dict[str, os.stat_result]

    def retry(self, cm: Any, name: str) -> None:
        with recent_file_access(self.generation[0], expected_generation=self.generation) as path:
            if path != self.generation[0]:
                raise RecentFileDeletedError("Character renamed since persona change")
            assert_cloudsave_writable(cm, operation="save", target=f"memory/{name}/recent.json")
            clear_recovery_backups_unlocked(path, retry_scope=self.scope)


# Recent generations and file identities are process-local. Keep only the last
# committed clear per character, separately from the ledger's live-history debt.
_persona_backup_cleanups: dict[str, _PersonaBackupCleanup] = {}


def persona_backup_cleanup_pending(change: Mapping[str, Any]) -> bool:
    """Expose the retry flag without publishing paths or file metadata."""
    pending = _persona_backup_cleanups.get(change["lanlan_name"])
    return pending is not None and pending.change_id == change["change_id"]


async def retry_persona_backup_cleanup(change_id: str) -> dict[str, Any]:
    """Retry only the original backup selection, leaving live and queued messages alone."""
    change = await get_default_ledger().get_change(change_id)
    expired = {"success": False, "status_code": 409, "code": "backup_cleanup_unavailable"}
    if not change:
        return expired
    name = change["lanlan_name"]

    async def _retry() -> dict[str, Any]:
        async with character_config_mutation_lock:
            if not persona_backup_cleanup_pending(change):
                return expired
            pending = _persona_backup_cleanups[name]
            cm = _get_config_manager()
            try:
                characters = await cm.aload_characters(require_authoritative=True, allow_missing_default=False)
                character = characters.get(_CHARACTER_CATGIRL_KEY, {}).get(name)
                path = Path(cm.memory_dir) / name / "recent.json"
                if (
                    not isinstance(character, dict)
                    or _read_character_uid(character) != pending.character_uid
                    or capture_recent_generation(path) != pending.generation
                ):
                    raise RecentFileDeletedError("Character changed since persona change")
                await asyncio.to_thread(pending.retry, cm, name)
            except RecentFileDeletedError:
                _persona_backup_cleanups.pop(name, None)
                return expired
            except (OSError, ValueError, MaintenanceModeError) as exc:
                logger.warning("Self-settings backup cleanup retry incomplete: %s", type(exc).__name__)
                return {
                    "success": False, "status_code": 503, "code": "backup_cleanup_failed",
                    "recovery_backup_cleanup_pending": True,
                }
            _persona_backup_cleanups.pop(name, None)
            return {"success": True}

    return await _run_cancellation_shielded(_retry())


def mutation_warning_flags(result: Mapping[str, Any]) -> dict[str, bool]:
    """Keep the same post-commit warnings on confirmation and rollback responses."""
    return {
        key: True
        for key in (
            "runtime_sync_failed", "partial_success",
            "recovery_backup_cleanup_failed", "recovery_backup_cleanup_pending",
        )
        if result.get(key)
    }


def _partial_language_warnings(sync: Mapping[str, Any], lang: str) -> dict[str, Any]:
    """Distinguish leftover backups from a failed session refresh after a committed write."""
    if not sync.get("recovery_backup_cleanup_failed"):
        # Older hooks report a partial refresh without a more specific flag.
        return {"runtime_sync_failed": True}
    warnings: dict[str, Any] = {
        "partial_success": True,
        "recovery_backup_cleanup_failed": True,
        "recovery_backup_cleanup_pending": bool(sync.get("recovery_backup_cleanup_pending")),
        "notes": loc_self_settings(CARD_REPORT_BACKUP_CLEANUP_WARNING, lang),
    }
    if sync.get("session_sync_failed") or sync.get("freshness_unverified"):
        warnings["runtime_sync_failed"] = True
    return warnings


async def _apply_setting_mutation(
    spec: SettingSpec,
    target_value: Any,
    *,
    character_name: str,
    lang: str,
    via: str,
    cas_revision: int | None = None,
    cas_hash: str | None = None,
    expected_character_uid: str | None = None,
    session_manager: dict | None = None,
    ledger: SelfSettingsLedger | None = None,
    rollback_change_id: str | None = None,
    force: bool = False,
    abort_if_stale: Callable[[], bool] | None = None,
    turn_check_order: tuple[float, int] | None = None,
) -> dict[str, Any]:
    """Execute one validated setting write in-process, record ledger atomically, then broadcast."""
    cm = _get_config_manager()
    sm = resolve_session_manager(session_manager)
    active_ledger = ledger or get_default_ledger()

    async def _begin_current_change(**values: Any) -> tuple[str | None, dict[str, Any] | None]:
        """All storage types recheck the same request after SQLite yields, before writing."""
        pending, error = await _begin_ledger_change_shielded(
            active_ledger,
            character_name=character_name,
            setting_key=spec.key,
            risk=spec.risk.value,
            via=via,
            reverts_change_id=rollback_change_id,
            **values,
        )
        if error or pending is None:
            return None, {"success": False, "error": error or "ledger_write_failed"}
        change_id = str(pending["change_id"])
        try:
            stale = callable(abort_if_stale) and abort_if_stale()
        except BaseException:
            await _abort_ledger_change_shielded(active_ledger, change_id)
            raise
        if stale:
            await _abort_ledger_change_shielded(active_ledger, change_id)
            return None, {"success": False, "stale": True, "error": "stale"}
        return change_id, None

    # 1. Conversation settings (and proactive.mode presets).
    if spec.storage in ("conversation", "proactive_mode"):
        if spec.storage == "proactive_mode":
            if isinstance(target_value, dict):
                fields_payload = {
                    k: (
                        CONVERSATION_SETTING_DEFAULTS[k]
                        if v is None and k in CONVERSATION_SETTING_DEFAULTS
                        else v
                    )
                    for k, v in target_value.items()
                    if k in SETTING_SPECS and SETTING_SPECS[k].storage == "conversation"
                }
                if not fields_payload:
                    return {"success": False, "error": "empty_proactive_payload"}
            elif isinstance(target_value, str) and target_value in PROACTIVE_PRESETS:
                fields_payload = dict(PROACTIVE_PRESETS[target_value])
            else:
                return {"success": False, "error": "invalid_proactive_mode"}
        else:
            resolved_target = (
                CONVERSATION_SETTING_DEFAULTS[spec.key]
                if target_value is None and spec.key in CONVERSATION_SETTING_DEFAULTS
                else target_value
            )
            fields_payload = {spec.key: resolved_target}

        # Acquire the serialization lock BEFORE entering cancellation shielding so queued
        # waiters remain cancellable and stale turns abort cleanly before any disk write.
        conv_lock = _GLOBAL_CONVERSATION_SETTINGS_LOCK
        await conv_lock.acquire()
        try:
            is_stale_now = bool(callable(abort_if_stale) and abort_if_stale())
        except BaseException:
            conv_lock.release()
            raise
        if is_stale_now:
            conv_lock.release()
            return {"success": False, "stale": True, "error": "stale"}

        async def _commit_conversation_unit() -> dict[str, Any]:
            pending_cid: str | None = None
            disk_touched = False

            def _conversation_values(
                prev_settings: dict[str, Any], next_settings: dict[str, Any]
            ) -> tuple[Any, Any]:
                if spec.storage == "proactive_mode":
                    prev_mode = infer_proactive_mode(prev_settings)
                    prev_preset_keys = set(PROACTIVE_PRESETS.get(prev_mode, ()))
                    if prev_mode != "custom" and set(fields_payload) == prev_preset_keys:
                        old_val: Any = prev_mode
                    else:
                        old_val = {
                            k: effective_conversation_value(prev_settings, k)
                            for k in fields_payload
                        }
                    new_val: Any = target_value if isinstance(target_value, str) else dict(fields_payload)
                    return old_val, new_val
                return (
                    effective_conversation_value(prev_settings, spec.key),
                    effective_conversation_value(next_settings, spec.key),
                )

            try:
                rb_err = await _check_rollback_target_still_applied(active_ledger, rollback_change_id)
                if rb_err:
                    return {"success": False, "error": rb_err}
                if callable(abort_if_stale) and abort_if_stale():
                    return {"success": False, "stale": True, "error": "stale"}

                # Record the intent first: a crash between the write below and the
                # ledger promotion is settled at the next startup from what is on disk.
                pre_snap = await aload_global_conversation_settings_snapshot()
                if (
                    cas_revision is not None
                    and pre_snap.revision != cas_revision
                    and not (via == "turn_check" and turn_check_order is not None and not rollback_change_id)
                ):
                    if callable(abort_if_stale) and abort_if_stale():
                        return {"success": False, "stale": True, "error": "stale"}
                    return {"success": False, "drifted": True}
                pre_settings = dict(pre_snap.settings)
                begin_old, begin_new = _conversation_values(pre_settings, {**pre_settings, **fields_payload})
                pending_cid, begin_failure = await _begin_current_change(
                    target_scope="global",
                    old_value=begin_old,
                    new_value=begin_new,
                    restarts_session=spec.restarts_session,
                    clears_recent_history=spec.clears_recent_history,
                )
                if begin_failure is not None:
                    return begin_failure

                with suppress_preferences_write_generation_bump():
                    write_result = await asyncio.to_thread(
                        save_global_conversation_settings_versioned,
                        fields_payload,
                        expected_revision=cas_revision,
                        audit_origin="system",
                    )
                if (
                    write_result.conflict
                    and via == "turn_check"
                    and turn_check_order is not None
                    and not rollback_change_id
                ):
                    if callable(abort_if_stale) and abort_if_stale():
                        return await _abort_and_return(
                            active_ledger, pending_cid, {"success": False, "stale": True, "error": "stale"}
                        )
                    latest_settings = dict(write_result.snapshot.settings)
                    if all(
                        value_matches(effective_conversation_value(latest_settings, k), v)
                        for k, v in fields_payload.items()
                    ):
                        record_turn_check_order(
                            character_name,
                            scope="global",
                            setting_key=spec.key,
                            order=turn_check_order,
                            target_value=target_value,
                        )
                        unchanged_val = (
                            infer_proactive_mode(latest_settings)
                            if spec.storage == "proactive_mode"
                            else effective_conversation_value(latest_settings, spec.key)
                        )
                        return await _abort_and_return(
                            active_ledger,
                            pending_cid,
                            {"success": True, "unchanged": True, "value": unchanged_val},
                        )
                    retry_old, retry_new = _conversation_values(
                        latest_settings, {**latest_settings, **fields_payload}
                    )
                    try:
                        refreshed = await _run_cancellation_shielded(
                            active_ledger.update_in_progress_values(
                                pending_cid,
                                old_value=retry_old,
                                new_value=retry_new,
                            )
                        )
                    except Exception as exc:
                        logger.error("self_settings ledger retry baseline update failed: %s", exc)
                        refreshed = False
                    if not refreshed:
                        return await _abort_and_return(
                            active_ledger, pending_cid, {"success": False, "error": "ledger_write_failed"}
                        )
                    if callable(abort_if_stale) and abort_if_stale():
                        return await _abort_and_return(
                            active_ledger, pending_cid, {"success": False, "stale": True, "error": "stale"}
                        )
                    with suppress_preferences_write_generation_bump():
                        write_result = await asyncio.to_thread(
                            save_global_conversation_settings_versioned,
                            fields_payload,
                            expected_revision=write_result.snapshot.revision,
                            audit_origin="system",
                        )
                if write_result.conflict:
                    if callable(abort_if_stale) and abort_if_stale():
                        return await _abort_and_return(
                            active_ledger, pending_cid, {"success": False, "stale": True, "error": "stale"}
                        )
                    return await _abort_and_return(
                        active_ledger, pending_cid, {"success": False, "drifted": True}
                    )
                if not write_result.success:
                    return await _abort_and_return(
                        active_ledger, pending_cid, {"success": False, "error": "save_failed"}
                    )
                disk_touched = True

                prev_settings = dict(write_result.previous.settings) if write_result.previous is not None else {}
                next_settings = dict(write_result.snapshot.settings)
                old_val, new_val = _conversation_values(prev_settings, next_settings)

                change, ledger_err = await _finalize_ledger_change_shielded(
                    active_ledger,
                    pending_cid,
                    turn_check_order=turn_check_order,
                    watermark_target_value=target_value,
                    character_name=character_name,
                    setting_key=spec.key,
                    target_scope="global",
                    old_value=old_val,
                    new_value=new_val,
                )
            except Exception:
                if pending_cid is not None and not disk_touched:
                    await _abort_ledger_change_shielded(active_ledger, pending_cid)
                raise
            finally:
                conv_lock.release()

            # Post-commit runtime hooks run strictly AFTER releasing
            # _GLOBAL_CONVERSATION_SETTINGS_LOCK, while still inside the cancellation-shielded
            # unit so active audio pipelines stay in sync with disk even if ledger finalization
            # failed after persistence.
            runtime_sync_failed = False
            if (
                isinstance(fields_payload.get("noiseReductionEnabled"), bool)
                and next_settings.get("noiseReductionEnabled") == fields_payload["noiseReductionEnabled"]
            ):
                nr_hook = _HOST_HOOKS.get("apply_noise_reduction_if_current")
                if callable(nr_hook):
                    try:
                        await nr_hook(fields_payload["noiseReductionEnabled"])
                    except Exception as exc:
                        runtime_sync_failed = True
                        logger.warning("self_settings noise reduction sync failed: %s", exc)

            if ledger_err:
                return {"success": False, "error": ledger_err}

            await _notify_settings_changed(
                write_result.snapshot.revision,
                list(fields_payload.keys()),
            )

            result_payload: dict[str, Any] = {
                "success": True,
                "change": change,
                "old_value": old_val,
                "new_value": new_val,
                "summary": f"{_format_value_display(spec, old_val, lang)} -> {_format_value_display(spec, new_val, lang)}",
            }
            if runtime_sync_failed:
                result_payload["runtime_sync_failed"] = True
            return result_payload

        return await _run_cancellation_shielded(_commit_conversation_unit())

    # 2. Local screenshot save toggle.
    if spec.storage == "screenshot":
        if is_remote_backend_deployment():
            return {
                "success": False,
                "error": "remote_backend_unsupported",
                "error_summary": loc_self_settings(RESULT_REMOTE_ONLY_LOCAL, lang),
            }
        new_bool = bool(target_value)

        shot_lock = _SCREENSHOT_SETTING_LOCK
        await shot_lock.acquire()
        try:
            is_stale_now = bool(callable(abort_if_stale) and abort_if_stale())
        except BaseException:
            shot_lock.release()
            raise
        if is_stale_now:
            shot_lock.release()
            return {"success": False, "stale": True, "error": "stale"}

        async def _commit_screenshot_unit() -> dict[str, Any]:
            try:
                rb_err = await _check_rollback_target_still_applied(active_ledger, rollback_change_id)
                if rb_err:
                    return {"success": False, "error": rb_err}
                if callable(abort_if_stale) and abort_if_stale():
                    return {"success": False, "stale": True, "error": "stale"}
                current_enabled = await asyncio.to_thread(is_local_save_enabled)
                if cas_hash is not None and _json_hash(current_enabled) != cas_hash:
                    if (
                        via == "turn_check"
                        and turn_check_order is not None
                        and not rollback_change_id
                    ):
                        if callable(abort_if_stale) and abort_if_stale():
                            return {"success": False, "stale": True, "error": "stale"}
                        if current_enabled == new_bool:
                            record_turn_check_order(
                                character_name,
                                scope="global",
                                setting_key=spec.key,
                                order=turn_check_order,
                                target_value=new_bool,
                            )
                            return {"success": True, "unchanged": True, "value": current_enabled}
                    else:
                        return {"success": False, "drifted": True}
                if callable(abort_if_stale) and abort_if_stale():
                    return {"success": False, "stale": True, "error": "stale"}
                pending_cid, begin_failure = await _begin_current_change(
                    target_scope="global",
                    old_value=current_enabled,
                    new_value=new_bool,
                )
                if begin_failure is not None:
                    return begin_failure
                try:
                    with suppress_screenshot_write_generation_bump():
                        await asyncio.to_thread(set_local_save_enabled, new_bool)
                except Exception:
                    await _abort_ledger_change_shielded(active_ledger, pending_cid)
                    raise
                change, ledger_err = await _finalize_ledger_change_shielded(
                    active_ledger,
                    pending_cid,
                    turn_check_order=turn_check_order,
                    watermark_target_value=new_bool,
                    character_name=character_name,
                    setting_key=spec.key,
                    target_scope="global",
                )
                if ledger_err:
                    return {"success": False, "error": ledger_err}
                return {
                    "success": True,
                    "change": change,
                    "old_value": current_enabled,
                    "new_value": new_bool,
                    "summary": f"{_format_value_display(spec, current_enabled, lang)} -> {_format_value_display(spec, new_bool, lang)}",
                }
            finally:
                shot_lock.release()

        return await _run_cancellation_shielded(_commit_screenshot_unit())

    # 3. UI language (lock order: _UI_LANGUAGE_SYNC_LOCK -> character_config_mutation_lock).
    if spec.storage == "ui_language":
        lock = _get_ui_language_lock()

        async def _commit_ui_language_unit() -> dict[str, Any]:
            warnings: dict[str, Any] = {}
            pending_cid: str | None = None

            async def _begin_ui_change(
                prev_value: Any, planned_meta: dict[str, Any] | None
            ) -> dict[str, Any] | None:
                """Record the in-progress row before the first write; an error payload if it fails."""
                nonlocal pending_cid
                pending_cid, begin_failure = await _begin_current_change(
                    target_scope="global",
                    old_value=prev_value,
                    new_value=target_value,
                    restarts_session=True,
                    clears_recent_history=True,
                    metadata=planned_meta,
                )
                return begin_failure

            async with lock:
                rollback_record: dict[str, Any] | None = None
                if rollback_change_id:
                    rollback_record = await active_ledger.get_change(rollback_change_id)
                    if rollback_record is None or rollback_record.get("status") != "applied":
                        return {"success": False, "error": "already_reverted"}
                prev_override = await aload_ui_language_override()
                if cas_hash is not None and _json_hash(prev_override) != cas_hash:
                    return {"success": False, "drifted": True}
                old_display = prev_override or get_global_language_full()
                effective_after = target_value if target_value is not None else get_global_language_full()

                rb_char_name, rb_char_from, rb_char_to, rb_char_uid = _extract_ui_sync_rollback_meta(
                    rollback_record
                )
                # Whenever rollback metadata names the character synced during forward apply,
                # restore that recorded character directly instead of delegating to
                # persist_ui_language_and_sync (which would overwrite a different current
                # character if the user switched characters before rolling back). When a
                # rollback record lacks synced_character_name (legacy/corrupt metadata),
                # restore ONLY the UI language override and never mutate the current character.
                is_rollback = bool(rollback_change_id)
                use_recorded_rb_char_restore = bool(is_rollback and rb_char_name)
                check_rb_char_drift = bool(not force and use_recorded_rb_char_restore and rb_char_to)
                check_rb_char_uid = bool(not force and use_recorded_rb_char_restore and rb_char_uid)

                synced_char_name: str | None = None
                synced_char_from: str | None = None
                synced_char_to: str | None = None
                synced_char_uid: str | None = None
                apply_hook = _HOST_HOOKS.get("apply_character_language_preference")
                read_char_hook = _HOST_HOOKS.get("read_character_language_preference")

                async def _sync_character_with_compensation(
                    char_name: str,
                    char_target_lang: str,
                    *,
                    expected_language: object = _UNSET_EXPECTED,
                    expected_character_uid: str | None = None,
                ) -> tuple[bool, dict[str, Any] | None, str, bool]:
                    apply_kwargs: dict[str, Any] = {}
                    if expected_language is not _UNSET_EXPECTED and _hook_accepts_kwarg(
                        apply_hook, "expected_language"
                    ):
                        apply_kwargs["expected_language"] = expected_language
                    if expected_character_uid is not None and _hook_accepts_kwarg(
                        apply_hook, "expected_character_uid"
                    ):
                        apply_kwargs["expected_character_uid"] = expected_character_uid
                    sync_drifted = False
                    try:
                        sync_res = await apply_hook(char_name, char_target_lang, **apply_kwargs)
                    except Exception as exc:
                        if type(exc).__name__ == "LanguagePreferenceConflictError":
                            sync_drifted = True
                            sync_res = {"success": False, "conflict": True, "drifted": True}
                        else:
                            logger.warning(
                                "[%s] self_settings ui_language character sync failed: %s",
                                char_name,
                                exc,
                            )
                            sync_res = {"success": False, "error": str(exc)}
                    if isinstance(sync_res, dict) and (
                        sync_res.get("drifted") is True or sync_res.get("conflict") is True
                    ):
                        sync_drifted = True
                    sync_ok = (
                        not sync_drifted
                        and isinstance(sync_res, dict)
                        and (
                            sync_res.get("success") is True
                            or (
                                sync_res.get("partial_success") is True
                                and sync_res.get("language") == char_target_lang
                            )
                        )
                    )
                    if not sync_ok:
                        try:
                            with suppress_preferences_write_generation_bump():
                                restored = await asave_ui_language_override(prev_override)
                        except Exception as restore_exc:
                            restored = False
                            logger.error(
                                "[%s] self_settings ui_language compensation raised: %s",
                                char_name,
                                restore_exc,
                            )
                        if not restored:
                            logger.error(
                                "[%s] self_settings ui_language failed to restore override %r",
                                char_name,
                                prev_override,
                            )
                            # Disk state is now partially split (new UI override persisted while
                            # character sync failed and override restoration also failed), so
                            # advance the global write generation before releasing the lock.
                            bump_settings_write_generation(character_name, scope="global")
                            # Whenever restoring the pre-existing UI override fails, surface an
                            # explicit 500 error regardless of whether character sync reported
                            # drift or a regular sync failure (disk state is now partially split).
                            return (
                                False,
                                sync_res if isinstance(sync_res, dict) else None,
                                "ui_language_compensation_failed",
                                False,
                            )
                        if sync_drifted:
                            return (
                                False,
                                sync_res if isinstance(sync_res, dict) else None,
                                "setting_drifted",
                                True,
                            )
                        err_msg = (
                            str(sync_res.get("error") or "ui_language_sync_failed")
                            if isinstance(sync_res, dict)
                            else "ui_language_sync_failed"
                        )
                        return (
                            False,
                            sync_res if isinstance(sync_res, dict) else None,
                            err_msg,
                            False,
                        )
                    return True, sync_res, "", False

                if target_value is None or is_rollback:
                    target_char = ""
                    target_char_lang = ""
                    target_char_uid: str | None = None
                    prev_char_lang: str | None = None
                    if callable(apply_hook) and (not is_rollback or use_recorded_rb_char_restore):
                        characters = await cm.aload_characters()
                        catgirls = characters.get(_CHARACTER_CATGIRL_KEY) or {}
                        candidate_char = (
                            rb_char_name
                            if use_recorded_rb_char_restore
                            else str(characters.get(_CHARACTER_CURRENT_KEY) or "").strip()
                        )
                        candidate_lang = (
                            (rb_char_from or effective_after)
                            if use_recorded_rb_char_restore
                            else effective_after
                        )
                        if candidate_char and candidate_char in catgirls and candidate_lang:
                            target_char = candidate_char
                            target_char_lang = candidate_lang
                            target_char_uid = _read_character_uid(catgirls.get(target_char))
                            if check_rb_char_uid and target_char_uid != rb_char_uid:
                                return {
                                    "success": False,
                                    "drifted": True,
                                    "drifted_character": target_char,
                                }
                            if callable(read_char_hook):
                                pre_read_ok = False
                                raw_prev_char: Any = None
                                try:
                                    raw_prev_char = await read_char_hook(target_char)
                                    pre_read_ok = True
                                except Exception as read_exc:
                                    logger.debug(
                                        "[%s] self_settings ui_language pre-sync read failed: %s",
                                        target_char,
                                        type(read_exc).__name__,
                                    )
                                if pre_read_ok:
                                    if isinstance(raw_prev_char, str) and is_supported_language_code(
                                        raw_prev_char
                                    ):
                                        prev_char_lang = normalize_language_code(
                                            raw_prev_char, format="full"
                                        )
                                    else:
                                        prev_char_lang = raw_prev_char
                                    if check_rb_char_drift and prev_char_lang != rb_char_to:
                                        return {
                                            "success": False,
                                            "drifted": True,
                                            "current_value": prev_char_lang,
                                            "expected_value": rb_char_to,
                                            "drifted_character": target_char,
                                        }
                                elif check_rb_char_drift and not _hook_accepts_kwarg(
                                    apply_hook, "expected_language"
                                ):
                                    return {"success": False, "error": "character_language_read_failed"}
                    planned_char_meta: dict[str, Any] | None = None
                    if callable(apply_hook) and target_char and target_char_lang:
                        planned_char_meta = {
                            "synced_character_name": target_char,
                            "synced_character_language_from": prev_char_lang,
                            "synced_character_language_to": target_char_lang,
                        }
                        if target_char_uid is not None:
                            planned_char_meta["synced_character_uid"] = target_char_uid
                    begin_failure = await _begin_ui_change(prev_override, planned_char_meta)
                    if begin_failure is not None:
                        return begin_failure
                    try:
                        with suppress_preferences_write_generation_bump():
                            saved = await asave_ui_language_override(target_value)
                    except Exception:
                        await _abort_ledger_change_shielded(active_ledger, pending_cid)
                        raise
                    if not saved:
                        return await _abort_and_return(
                            active_ledger,
                            pending_cid,
                            {"success": False, "error": "ui_language_save_failed"},
                        )
                    if callable(apply_hook) and target_char and target_char_lang:
                        ok, sync_res, err_msg, sync_drifted = await _sync_character_with_compensation(
                            target_char,
                            target_char_lang,
                            expected_language=rb_char_to if check_rb_char_drift else _UNSET_EXPECTED,
                            expected_character_uid=rb_char_uid if check_rb_char_uid else None,
                        )
                        if sync_drifted:
                            drift_resp: dict[str, Any] = {
                                "success": False,
                                "drifted": True,
                                "drifted_character": target_char,
                            }
                            if rb_char_to is not None:
                                drift_resp["expected_value"] = rb_char_to
                            if isinstance(sync_res, dict) and "current_value" in sync_res:
                                drift_resp["current_value"] = sync_res["current_value"]
                            elif callable(read_char_hook):
                                try:
                                    fresh_char = await read_char_hook(target_char)
                                    drift_resp["current_value"] = (
                                        normalize_language_code(fresh_char, format="full")
                                        if isinstance(fresh_char, str)
                                        and is_supported_language_code(fresh_char)
                                        else fresh_char
                                    )
                                except Exception:
                                    pass
                            return await _abort_and_return(active_ledger, pending_cid, drift_resp)
                        if not ok:
                            if err_msg == "ui_language_compensation_failed":
                                # The override could not be put back: the disk is split and
                                # no longer matches either value.
                                try:
                                    await active_ledger.mark_abandoned(
                                        str(pending_cid), reason="ui_language_compensation_failed"
                                    )
                                except Exception as mark_exc:
                                    logger.warning(
                                        "self_settings could not mark ui_language change abandoned: %s",
                                        mark_exc,
                                    )
                                return {"success": False, "error": err_msg}
                            return await _abort_and_return(
                                active_ledger, pending_cid, {"success": False, "error": err_msg}
                            )
                        if isinstance(sync_res, dict) and (
                            sync_res.get("partial_success") is True
                            or sync_res.get("success") is not True
                        ):
                            warnings = _partial_language_warnings(sync_res, lang)
                        synced_char_name = target_char
                        synced_char_from = (
                            sync_res.get("previous_language")
                            if isinstance(sync_res, dict) and "previous_language" in sync_res
                            else prev_char_lang
                        )
                        synced_char_to = target_char_lang
                        res_uid = (
                            str(sync_res.get("character_uid") or "").strip() or None
                            if isinstance(sync_res, dict)
                            else None
                        )
                        synced_char_uid = res_uid if res_uid is not None else target_char_uid
                else:
                    persist_hook = _HOST_HOOKS.get("persist_ui_language_and_sync")
                    if callable(persist_hook):
                        characters = await cm.aload_characters()
                        catgirls = characters.get(_CHARACTER_CATGIRL_KEY) or {}
                        current_name = str(characters.get(_CHARACTER_CURRENT_KEY) or "").strip()
                        char_lang_before: str | None = None
                        if current_name and current_name in catgirls and callable(read_char_hook):
                            try:
                                char_lang_before = await read_char_hook(current_name)
                            except Exception as read_exc:
                                logger.debug(
                                    "[%s] self_settings ui_language pre-persist read failed: %s",
                                    current_name,
                                    type(read_exc).__name__,
                                )
                                char_lang_before = None
                        planned_persist_meta: dict[str, Any] | None = None
                        if current_name and current_name in catgirls:
                            planned_persist_meta = {
                                "synced_character_name": current_name,
                                "synced_character_language_from": char_lang_before,
                                "synced_character_language_to": target_value,
                            }
                            planned_uid = _read_character_uid(catgirls.get(current_name))
                            if planned_uid is not None:
                                planned_persist_meta["synced_character_uid"] = planned_uid
                        begin_failure = await _begin_ui_change(prev_override, planned_persist_meta)
                        if begin_failure is not None:
                            return begin_failure
                        with suppress_preferences_write_generation_bump():
                            res = await persist_hook(target_value)
                        status_code = getattr(res, "status_code", 200)
                        res_body = _parse_hook_response_payload(res)
                        if isinstance(res, dict):
                            ok = res.get("success") is True
                            err_msg = str(res.get("error") or "ui_language_sync_failed")
                        else:
                            ok = 200 <= status_code < 300
                            err_msg = (
                                str(res_body.get("error") or f"ui_language_sync_status_{status_code}")
                                if isinstance(res_body, dict)
                                else f"ui_language_sync_status_{status_code}"
                            )
                        if not ok:
                            rollback_succeeded = (
                                res_body.get("ui_language_rollback_succeeded")
                                if isinstance(res_body, dict)
                                else None
                            )
                            partial_persistence = bool(
                                isinstance(res_body, dict) and res_body.get("partial_persistence")
                            )
                            ui_confirmed_untouched = rollback_succeeded is True and not partial_persistence
                            if not ui_confirmed_untouched and rollback_succeeded is None and not partial_persistence:
                                try:
                                    ui_now = await _aload_ui_language_override_strict()
                                    ui_confirmed_untouched = ui_now == prev_override
                                except Exception:
                                    ui_confirmed_untouched = False
                            if ui_confirmed_untouched:
                                return await _abort_and_return(
                                    active_ledger, pending_cid, {"success": False, "error": err_msg}
                                )
                            # The hook left the new UI override on disk (or disk could not be
                            # confirmed restored): bump generation and retain the in_progress
                            # row so startup reconciliation can settle it cleanly.
                            bump_settings_write_generation(character_name, scope="global")
                            return {"success": False, "error": err_msg}
                        conv_sync = res.get("conversation_sync") if isinstance(res, dict) else None
                        if isinstance(res, dict) and (
                            res.get("partial_success") is True
                            or (
                                isinstance(conv_sync, dict)
                                and (
                                    conv_sync.get("partial_success") is True
                                    or conv_sync.get("success") is False
                                )
                            )
                        ):
                            warnings = _partial_language_warnings(
                                conv_sync if isinstance(conv_sync, dict) else res, lang,
                            )
                        reported_char = (
                            str(res.get("character_name") or "").strip()
                            if isinstance(res, dict)
                            else ""
                        )
                        resolved_char = reported_char or (current_name if current_name in catgirls else "")
                        if resolved_char:
                            synced_char_name = resolved_char
                            if isinstance(conv_sync, dict) and "previous_language" in conv_sync:
                                synced_char_from = conv_sync.get("previous_language")
                            else:
                                synced_char_from = char_lang_before
                            synced_char_to = (
                                str(conv_sync.get("language"))
                                if isinstance(conv_sync, dict) and conv_sync.get("language")
                                else target_value
                            )
                            conv_uid = (
                                str(conv_sync.get("character_uid") or "").strip() or None
                                if isinstance(conv_sync, dict)
                                else None
                            )
                            if conv_uid is not None:
                                synced_char_uid = conv_uid
                            elif resolved_char in catgirls:
                                synced_char_uid = _read_character_uid(catgirls.get(resolved_char))
                    else:
                        begin_failure = await _begin_ui_change(prev_override, None)
                        if begin_failure is not None:
                            return begin_failure
                        try:
                            with suppress_preferences_write_generation_bump():
                                saved = await asave_ui_language_override(target_value)
                        except Exception:
                            await _abort_ledger_change_shielded(active_ledger, pending_cid)
                            raise
                        if not saved:
                            return await _abort_and_return(
                                active_ledger,
                                pending_cid,
                                {"success": False, "error": "ui_language_save_failed"},
                            )

                ledger_metadata: dict[str, Any] | None = None
                if synced_char_name:
                    ledger_metadata = {
                        "synced_character_name": synced_char_name,
                        "synced_character_language_from": synced_char_from,
                        "synced_character_language_to": synced_char_to,
                    }
                    if synced_char_uid is not None:
                        ledger_metadata["synced_character_uid"] = synced_char_uid

                change, ledger_err = await _finalize_ledger_change_shielded(
                    active_ledger,
                    str(pending_cid),
                    turn_check_order=turn_check_order,
                    watermark_target_value=target_value,
                    character_name=character_name,
                    setting_key=spec.key,
                    target_scope="global",
                    metadata=ledger_metadata,
                )
                if ledger_err:
                    return {"success": False, "error": ledger_err}
                global _UI_LANGUAGE_BROADCAST_REVISION
                _UI_LANGUAGE_BROADCAST_REVISION += 1
                ui_lang_rev = _UI_LANGUAGE_BROADCAST_REVISION

            try:
                snap = await aload_global_conversation_settings_snapshot()
                await _notify_settings_changed(
                    snap.revision,
                    ["ui.language"],
                    ui_language=effective_after,
                    ui_language_revision=ui_lang_rev,
                )
            except Exception as sync_exc:
                warnings["runtime_sync_failed"] = True
                logger.warning("self_settings ui_language post-commit broadcast failed: %s", sync_exc)
            new_display = target_value if target_value is not None else _format_value_display(spec, None, lang)
            return {
                "success": True,
                "change": change,
                "old_value": prev_override,
                "new_value": target_value,
                "summary": f"{old_display} -> {new_display}",
                **warnings,
            }

        return await _run_cancellation_shielded(_commit_ui_language_unit())

    # 4. Character language preference.
    if spec.storage == "character_language":
        char_lang_lock = _CHARACTER_LANGUAGE_SETTING_LOCK
        await char_lang_lock.acquire()
        try:
            is_stale_now = bool(callable(abort_if_stale) and abort_if_stale())
        except BaseException:
            char_lang_lock.release()
            raise
        if is_stale_now:
            char_lang_lock.release()
            return {"success": False, "stale": True, "error": "stale"}

        async def _commit_character_language_unit() -> dict[str, Any]:
            pending_cid: str | None = None
            try:
                rb_err = await _check_rollback_target_still_applied(active_ledger, rollback_change_id)
                if rb_err:
                    return {"success": False, "error": rb_err}
                if callable(abort_if_stale) and abort_if_stale():
                    return {"success": False, "stale": True, "error": "stale"}
                async with character_config_mutation_lock:
                    chars_now = await cm.aload_characters()
                    char_now = (chars_now.get(_CHARACTER_CATGIRL_KEY) or {}).get(character_name)
                    if not isinstance(char_now, dict):
                        return {"success": False, "error": "character_not_found"}
                    current_uid = _read_character_uid(char_now)
                if expected_character_uid is not None and current_uid != expected_character_uid:
                    return {"success": False, "drifted": True}
                state_now = await _read_current_setting_state(spec, character_name, session_manager=sm)
                if state_now.get("character_uid") != current_uid:
                    return {"success": False, "drifted": True}
                if cas_hash is not None and state_now.get("cas_hash") != cas_hash:
                    return {
                        "success": False,
                        "drifted": True,
                        "current_value": state_now.get("value"),
                    }
                if callable(abort_if_stale) and abort_if_stale():
                    return {"success": False, "stale": True, "error": "stale"}
                old_lang = state_now.get("value")
                previous_explicit_durable: str | None = (
                    state_now.get("durable_value") if state_now.get("durable_available") else None
                )
                effective_target = target_value or get_global_language_full()
                apply_hook = _HOST_HOOKS.get("apply_character_language_preference")
                warnings: dict[str, Any] = {}
                written_uid = current_uid
                # Record the intent first. ``previous_explicit_durable`` lets startup
                # reconciliation tell "never written" from "written" for this setting.
                begin_meta: dict[str, Any] = {"previous_explicit_durable": previous_explicit_durable}
                if current_uid is not None:
                    begin_meta["character_uid"] = current_uid
                pending_cid, begin_failure = await _begin_current_change(
                    target_scope=f"character:{character_name}",
                    old_value=old_lang,
                    new_value=effective_target,
                    restarts_session=True,
                    clears_recent_history=True,
                    metadata=begin_meta,
                )
                if begin_failure is not None:
                    return begin_failure
                if callable(apply_hook):
                    apply_kwargs: dict[str, Any] = {}
                    if cas_hash is not None and _hook_accepts_kwarg(apply_hook, "expected_language"):
                        apply_kwargs["expected_language"] = (
                            state_now.get("durable_value")
                            if state_now.get("durable_available")
                            else state_now.get("value")
                        )
                    atomic_expected_uid = (
                        expected_character_uid if expected_character_uid is not None else current_uid
                    )
                    if atomic_expected_uid is not None and _hook_accepts_kwarg(
                        apply_hook, "expected_character_uid"
                    ):
                        apply_kwargs["expected_character_uid"] = atomic_expected_uid
                    try:
                        res = await apply_hook(character_name, effective_target, **apply_kwargs)
                    except Exception as exc:
                        if type(exc).__name__ == "LanguagePreferenceConflictError":
                            return await _abort_and_return(
                                active_ledger, pending_cid, {"success": False, "drifted": True}
                            )
                        return await _abort_and_return(
                            active_ledger, pending_cid, {"success": False, "error": str(exc)}
                        )
                    if isinstance(res, dict) and (res.get("drifted") is True or res.get("conflict") is True):
                        return await _abort_and_return(
                            active_ledger,
                            pending_cid,
                            {
                                "success": False,
                                "drifted": True,
                                "current_value": res.get("current_value"),
                            },
                        )
                    if not isinstance(res, dict) or (res.get("success") is not True and not res.get("partial_success")):
                        return await _abort_and_return(
                            active_ledger,
                            pending_cid,
                            {"success": False, "error": str((res or {}).get("error") or "language_apply_failed")},
                        )
                    if res.get("success") is not True and res.get("partial_success") is True:
                        warnings = _partial_language_warnings(res, lang)
                    res_uid = str(res.get("character_uid") or "").strip() or None
                    if res_uid is not None:
                        written_uid = res_uid
                    if "previous_language" in res:
                        prev_from_lock = res.get("previous_language")
                        if isinstance(prev_from_lock, str) and is_supported_language_code(prev_from_lock):
                            normalized_prev = normalize_language_code(prev_from_lock, format="full")
                            old_lang = normalized_prev
                            previous_explicit_durable = normalized_prev
                        elif prev_from_lock is not None:
                            old_lang = prev_from_lock
                            previous_explicit_durable = str(prev_from_lock)
                        else:
                            previous_explicit_durable = None
                            if old_lang is None:
                                old_lang = get_global_language_full()
                    elif old_lang is None:
                        old_lang = get_global_language_full()
                else:
                    if old_lang is None:
                        old_lang = get_global_language_full()
                    mgr = sm.get(character_name)
                    setter = getattr(mgr, "set_user_language", None) if mgr is not None else None
                    if callable(setter):
                        setter(effective_target)

                char_lang_metadata = {"character_uid": written_uid} if written_uid is not None else None
                change, ledger_err = await _finalize_ledger_change_shielded(
                    active_ledger,
                    str(pending_cid),
                    turn_check_order=turn_check_order,
                    watermark_target_value=effective_target,
                    character_name=character_name,
                    setting_key=spec.key,
                    target_scope=f"character:{character_name}",
                    old_value=old_lang,
                    new_value=effective_target,
                    metadata=char_lang_metadata,
                )
                if ledger_err:
                    return {"success": False, "error": ledger_err}
                return {
                    "success": True,
                    "change": change,
                    "old_value": old_lang,
                    "new_value": effective_target,
                    "summary": f"{old_lang or '-'} -> {effective_target}",
                    **warnings,
                }
            finally:
                char_lang_lock.release()

        return await _run_cancellation_shielded(_commit_character_language_unit())

    # 5. Character voice id.
    if spec.storage == "voice":
        voice_str = str(target_value or "").strip()
        clearing_voice = voice_str == ""

        async def _commit_voice_unit() -> dict[str, Any]:
            pending_cid: str | None = None
            async with character_config_mutation_lock:
                if callable(abort_if_stale) and abort_if_stale():
                    return {"success": False, "stale": True, "error": "stale"}
                rb_err = await _check_rollback_target_still_applied(active_ledger, rollback_change_id)
                if rb_err:
                    return {"success": False, "error": rb_err}
                characters = await cm.aload_characters()
                catgirls = characters.get(_CHARACTER_CATGIRL_KEY) or {}
                if character_name not in catgirls or not isinstance(catgirls[character_name], dict):
                    return {"success": False, "error": "character_not_found"}
                current_uid = _read_character_uid(catgirls[character_name])
                if expected_character_uid is not None and current_uid != expected_character_uid:
                    return {"success": False, "drifted": True}
                prev_voice_raw = get_reserved(
                    catgirls[character_name],
                    "voice_id",
                    default=_MISSING,
                    legacy_keys=("voice_id",),
                )
                old_voice = read_legacy_voice_id("" if prev_voice_raw is _MISSING else prev_voice_raw)
                if cas_hash is not None and _character_cas_hash(current_uid, old_voice) != cas_hash:
                    return {"success": False, "drifted": True}

                starting_hook = _HOST_HOOKS.get("is_voice_session_starting")
                if callable(starting_hook) and starting_hook(character_name, characters, sm):
                    return {"success": False, "error": "voice_session_starting"}

                if not clearing_voice:
                    valid = bool(await asyncio.to_thread(cm.validate_voice_id, voice_str))
                    if not valid:
                        return {"success": False, "error": "voice_incompatible"}

                storage_val = (
                    ""
                    if clearing_voice
                    else (
                        cm.voice_id_to_storage_value(voice_str)
                        if hasattr(cm, "voice_id_to_storage_value")
                        else voice_str
                    )
                )
                voice_metadata = {"character_uid": current_uid} if current_uid is not None else None
                pending_cid, begin_failure = await _begin_current_change(
                    target_scope=f"character:{character_name}",
                    old_value=old_voice,
                    new_value=voice_str,
                    restarts_session=True,
                    clears_recent_history=False,
                    metadata=voice_metadata,
                )
                if begin_failure is not None:
                    return begin_failure
                set_reserved(catgirls[character_name], "voice_id", storage_val)
                try:
                    await cm.asave_characters(characters)
                except Exception:
                    await _abort_ledger_change_shielded(active_ledger, pending_cid)
                    raise
                is_current = character_name == characters.get(_CHARACTER_CURRENT_KEY, "")

                change, ledger_err = await _finalize_ledger_change_shielded(
                    active_ledger,
                    pending_cid,
                    turn_check_order=turn_check_order,
                    watermark_target_value=voice_str,
                    character_name=character_name,
                    setting_key=spec.key,
                    target_scope=f"character:{character_name}",
                )
                if ledger_err:
                    return {"success": False, "error": ledger_err}

            runtime_sync_failed = False
            try:
                refresh_hook = _HOST_HOOKS.get("refresh_character_voice")
                if callable(refresh_hook):
                    await refresh_hook(
                        character_name,
                        sm,
                        is_current,
                        old_voice,
                        voice_str,
                        cleared=clearing_voice,
                    )
                else:
                    mgr = sm.get(character_name)
                    if is_current and mgr is not None and getattr(mgr, "is_active", False):
                        notify_ended = getattr(mgr, "send_session_ended_by_server", None)
                        if callable(notify_ended):
                            await notify_ended()
                        await mgr.end_session(by_server=True)
                    init_one_hook = _HOST_HOOKS.get("get_init_one_catgirl")
                    if callable(init_one_hook):
                        init_one = init_one_hook()
                        if callable(init_one):
                            await init_one(character_name, is_new=False)
            except Exception as sync_exc:
                runtime_sync_failed = True
                logger.warning("[%s] self_settings voice post-commit runtime sync failed: %s", character_name, sync_exc)

            voice_result: dict[str, Any] = {
                "success": True,
                "change": change,
                "old_value": old_voice,
                "new_value": voice_str,
                "summary": f"{old_voice or '-'} -> {voice_str or '-'}",
            }
            if runtime_sync_failed:
                voice_result["runtime_sync_failed"] = True
            return voice_result

        return await _run_cancellation_shielded(_commit_voice_unit())

    # 6. User profile (read-merge-CAS under character_config_mutation_lock).
    if spec.storage == "user_profile":
        if not isinstance(target_value, dict) or not target_value:
            return {"success": False, "error": "invalid_profile_patch"}

        async def _commit_user_profile_unit() -> dict[str, Any]:
            pending_cid: str | None = None
            async with character_config_mutation_lock:
                rb_err = await _check_rollback_target_still_applied(active_ledger, rollback_change_id)
                if rb_err:
                    return {"success": False, "error": rb_err}
                characters = await cm.aload_characters()
                prev_profile = characters.get(_CHARACTER_USER_KEY)
                prev_dict = copy.deepcopy(prev_profile) if isinstance(prev_profile, dict) else {}
                if cas_hash is not None and _json_hash(prev_dict) != cas_hash:
                    return {"success": False, "drifted": True}
                old_subset: dict[str, Any] = {}
                new_subset: dict[str, Any] = {}
                merged = copy.deepcopy(prev_dict)
                for field_name, field_val in target_value.items():
                    old_subset[field_name] = prev_dict.get(field_name, "")
                    if field_val == "" or field_val is None:
                        merged.pop(field_name, None)
                        new_subset[field_name] = ""
                    else:
                        merged[field_name] = field_val
                        new_subset[field_name] = field_val
                pending_cid, begin_failure = await _begin_current_change(
                    target_scope="user",
                    old_value=old_subset,
                    new_value=new_subset,
                )
                if begin_failure is not None:
                    return begin_failure
                characters[_CHARACTER_USER_KEY] = merged
                try:
                    await cm.asave_characters(characters)
                except Exception:
                    await _abort_ledger_change_shielded(active_ledger, pending_cid)
                    raise

                change, ledger_err = await _finalize_ledger_change_shielded(
                    active_ledger,
                    pending_cid,
                    turn_check_order=turn_check_order,
                    watermark_target_value=new_subset,
                    character_name=character_name,
                    setting_key=spec.key,
                    target_scope="user",
                )
                if ledger_err:
                    return {"success": False, "error": ledger_err}

            runtime_sync_failed = False
            reload_hook = _HOST_HOOKS.get("get_initialize_character_data")
            if callable(reload_hook):
                reloader = reload_hook()
                if callable(reloader):
                    try:
                        await reloader()
                    except Exception as sync_exc:
                        runtime_sync_failed = True
                        logger.warning("self_settings user_profile post-commit reload failed: %s", sync_exc)

            summary_parts = [f"{k}: {old_subset[k] or '-'} -> {new_subset[k] or '-'}" for k in new_subset]
            profile_result: dict[str, Any] = {
                "success": True,
                "change": change,
                "old_value": old_subset,
                "new_value": new_subset,
                "summary": "; ".join(summary_parts),
            }
            if runtime_sync_failed:
                profile_result["runtime_sync_failed"] = True
            return profile_result

        return await _run_cancellation_shielded(_commit_user_profile_unit())

    # 7. User rename (under character_config_mutation_lock -> _ugc_sync_lock + rename event).
    if spec.storage == "user_rename":
        new_name = str(target_value or "").strip()
        if not new_name:
            return {"success": False, "error": "empty_profile_name"}

        async def _commit_user_rename_unit() -> dict[str, Any]:
            pending_cid: str | None = None
            async with AsyncExitStack() as lock_stack:
                await lock_stack.enter_async_context(character_config_mutation_lock)
                ugc_lock = _get_ugc_sync_lock()
                if ugc_lock is not None and ugc_lock is not character_config_mutation_lock:
                    await lock_stack.enter_async_context(ugc_lock)
                rb_err = await _check_rollback_target_still_applied(active_ledger, rollback_change_id)
                if rb_err:
                    return {"success": False, "error": rb_err}
                characters = await cm.aload_characters()
                profile = characters.get(_CHARACTER_USER_KEY)
                if not isinstance(profile, dict):
                    return {"success": False, "error": "user_profile_missing"}
                old_name = str(profile.get(_PROFILE_NAME_KEY) or "").strip()
                if cas_hash is not None and _json_hash(old_name) != cas_hash:
                    return {"success": False, "drifted": True}
                pending_cid, begin_failure = await _begin_current_change(
                    target_scope="user",
                    old_value=old_name,
                    new_value=new_name,
                )
                if begin_failure is not None:
                    return begin_failure
                profile[_PROFILE_NAME_KEY] = new_name
                rename_event_hook = _HOST_HOOKS.get("append_profile_rename_event")
                if callable(rename_event_hook):
                    rename_event_hook(profile, old_name, new_name)
                else:
                    _append_profile_rename_event_fallback(profile, old_name, new_name)
                try:
                    await cm.asave_characters(characters)
                except Exception:
                    await _abort_ledger_change_shielded(active_ledger, pending_cid)
                    raise

                change, ledger_err = await _finalize_ledger_change_shielded(
                    active_ledger,
                    pending_cid,
                    turn_check_order=turn_check_order,
                    watermark_target_value=new_name,
                    character_name=character_name,
                    setting_key=spec.key,
                    target_scope="user",
                )
                if ledger_err:
                    return {"success": False, "error": ledger_err}

            runtime_sync_failed = False
            reload_hook = _HOST_HOOKS.get("get_initialize_character_data")
            if callable(reload_hook):
                reloader = reload_hook()
                if callable(reloader):
                    try:
                        await reloader()
                    except Exception as sync_exc:
                        runtime_sync_failed = True
                        logger.warning("self_settings user_rename post-commit reload failed: %s", sync_exc)

            rename_result: dict[str, Any] = {
                "success": True,
                "change": change,
                "old_value": old_name,
                "new_value": new_name,
                "summary": f"{old_name or '-'} -> {new_name}",
            }
            if runtime_sync_failed:
                rename_result["runtime_sync_failed"] = True
            return rename_result

        return await _run_cancellation_shielded(_commit_user_rename_unit())

    # 8. Character persona preset (memory-settlement barrier + init_one success gate).
    if spec.storage == "persona_preset":
        async def _commit_persona_preset_unit() -> dict[str, Any]:
            pending_cid: str | None = None
            async with _PERSONA_PRESET_SETTING_LOCK:
                async with character_config_mutation_lock:
                    if callable(abort_if_stale) and abort_if_stale():
                        return {"success": False, "stale": True, "error": "stale"}
                    rollback_record: dict[str, Any] | None = None
                    if rollback_change_id:
                        rollback_record = await active_ledger.get_change(rollback_change_id)
                        if rollback_record is None or rollback_record.get("status") != "applied":
                            return {"success": False, "error": "already_reverted"}
                    target_mgr = sm.get(character_name)
                    if target_mgr is not None and getattr(target_mgr, "is_starting", False):
                        return {"success": False, "error": "session_starting"}
                    characters = await cm.aload_characters()
                    char_payload = (characters.get(_CHARACTER_CATGIRL_KEY) or {}).get(character_name)
                    if not isinstance(char_payload, dict):
                        return {"success": False, "error": "character_not_found"}
                    current_uid = _read_character_uid(char_payload)
                    if expected_character_uid is not None and current_uid != expected_character_uid:
                        return {"success": False, "drifted": True}
                    prev_override_raw = get_reserved(char_payload, "persona_override", default=_MISSING)
                    prev_override = None if prev_override_raw is _MISSING else prev_override_raw
                    if cas_hash is not None and _character_cas_hash(current_uid, prev_override) != cas_hash:
                        return {"success": False, "drifted": True}
                    rb_meta = rollback_record.get("metadata") if isinstance(rollback_record, dict) else None
                    if (
                        rollback_change_id
                        and not force
                        and isinstance(rb_meta, dict)
                        and "committed_persona_override" in rb_meta
                    ):
                        rb_uid = str(rb_meta.get("character_uid") or "").strip() or None
                        expected_committed_hash = _character_cas_hash(
                            rb_uid,
                            rb_meta.get("committed_persona_override"),
                        )
                        if _character_cas_hash(current_uid, prev_override) != expected_committed_hash:
                            return {"success": False, "drifted": True}
                    old_preset_id = (
                        str(prev_override.get("preset_id") or "").strip() or None
                        if isinstance(prev_override, dict)
                        else None
                    )
                    prev_override_snapshot = (
                        _MISSING if prev_override_raw is _MISSING else copy.deepcopy(prev_override_raw)
                    )
                    prev_system_prompt_raw = get_reserved(
                        char_payload,
                        "system_prompt",
                        default=_MISSING,
                        legacy_keys=("system_prompt",),
                    )
                    prev_system_prompt_snapshot = (
                        _MISSING
                        if prev_system_prompt_raw is _MISSING
                        else copy.deepcopy(prev_system_prompt_raw)
                    )
                    system_prompt_modified = False
                    expected_system_prompt_after: Any = _MISSING
                    prev_prompt_version_raw = get_reserved(
                        char_payload,
                        "persona_prompt_version",
                        default=_MISSING,
                    )
                    prev_prompt_version_snapshot = (
                        _MISSING
                        if prev_prompt_version_raw is _MISSING
                        else copy.deepcopy(prev_prompt_version_raw)
                    )
                    prompt_version_modified = False

                    has_recorded_prev_override = (
                        isinstance(rb_meta, dict) and "previous_persona_override" in rb_meta
                    )
                    recorded_prev_override = (
                        rb_meta.get("previous_persona_override") if has_recorded_prev_override else None
                    )

                    if rollback_change_id and has_recorded_prev_override:
                        # Lossless restore of the original persona_override dict (preserving
                        # non-self_settings fields such as source="chat_sync" / prompt_guidance).
                        if recorded_prev_override is None:
                            delete_reserved(char_payload, "persona_override")
                        elif isinstance(recorded_prev_override, dict):
                            set_reserved(
                                char_payload,
                                "persona_override",
                                copy.deepcopy(recorded_prev_override),
                            )
                        else:
                            return {"success": False, "error": "invalid_persona_preset"}
                        if isinstance(rb_meta, dict) and "previous_persona_prompt_version" in rb_meta:
                            recorded_prev_ver = rb_meta.get("previous_persona_prompt_version")
                            if recorded_prev_ver is None:
                                delete_reserved(char_payload, "persona_prompt_version")
                            else:
                                set_reserved(char_payload, "persona_prompt_version", recorded_prev_ver)
                            prompt_version_modified = True
                    elif target_value is None:
                        from config.prompts.prompts_persona_v2 import PROMPT_VERSION_V1, PROMPT_VERSION_V2
                        from utils.config_manager.persona_payload import (
                            _has_custom_system_prompt,
                            _resolve_character_prompt_version,
                        )

                        preserved_version = _resolve_character_prompt_version(char_payload)
                        delete_reserved(char_payload, "persona_override")
                        if isinstance(prev_override, dict) and not _has_custom_system_prompt(char_payload):
                            if preserved_version == PROMPT_VERSION_V1:
                                set_reserved(char_payload, "persona_prompt_version", PROMPT_VERSION_V1)
                                prompt_version_modified = True
                            elif get_reserved(char_payload, "persona_prompt_version", default=None) == PROMPT_VERSION_V1:
                                set_reserved(char_payload, "persona_prompt_version", PROMPT_VERSION_V2)
                                prompt_version_modified = True
                    else:
                        from utils.config_manager.persona_payload import (
                            _has_custom_system_prompt,
                            _resolve_character_prompt_version,
                        )

                        selected_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                        current_prompt_version = _resolve_character_prompt_version(char_payload)
                        override_payload = build_persona_override_payload(
                            str(target_value),
                            source="self_settings",
                            selected_at=selected_at,
                            lang=normalize_language_code(lang, format="full"),
                            prompt_version=current_prompt_version,
                            gender=get_character_gender_kind(char_payload),
                        )
                        if override_payload is None:
                            return {"success": False, "error": "invalid_persona_preset"}
                        resolved_override_version = str(
                            override_payload.get("prompt_version") or ""
                        ).strip().lower()
                        if (
                            resolved_override_version
                            and resolved_override_version != current_prompt_version
                            and _has_custom_system_prompt(char_payload)
                        ):
                            return {"success": False, "error": "custom_system_prompt_unsupported"}
                        set_reserved(char_payload, "persona_override", override_payload)

                    stored_prompt = prev_system_prompt_raw if prev_system_prompt_raw is not _MISSING else None
                    if isinstance(stored_prompt, str) and "<NEKO_PERSONA_SELECTION>" in stored_prompt:
                        system_prompt_modified = True
                        cleaned_prompt = strip_generated_persona_selection_prompt(stored_prompt)
                        if cleaned_prompt:
                            set_reserved(char_payload, "system_prompt", cleaned_prompt)
                        else:
                            delete_reserved(char_payload, "system_prompt")
                        expected_system_prompt_after = get_reserved(
                            char_payload,
                            "system_prompt",
                            default=_MISSING,
                        )

                    written_override_raw = get_reserved(char_payload, "persona_override", default=None)
                    written_override = (
                        copy.deepcopy(written_override_raw)
                        if isinstance(written_override_raw, dict)
                        else None
                    )
                    expected_override_hash = _json_hash(written_override)
                    expected_prompt_version_after = get_reserved(
                        char_payload,
                        "persona_prompt_version",
                        default=_MISSING,
                    )
                    recent_path = Path(cm.memory_dir) / character_name / "recent.json"
                    admission_generation = capture_recent_generation(recent_path)
                    initial_recent_sha = await asyncio.to_thread(
                        _snapshot_recent_provenance_sync, recent_path, admission_generation
                    )
                    is_current = character_name == characters.get(_CHARACTER_CURRENT_KEY, "")
                    persona_metadata: dict[str, Any] = {
                        "previous_persona_override": (
                            copy.deepcopy(prev_override) if isinstance(prev_override, dict) else None
                        ),
                        "committed_persona_override": (
                            copy.deepcopy(written_override) if isinstance(written_override, dict) else None
                        ),
                    }
                    if current_uid is not None:
                        persona_metadata["character_uid"] = current_uid
                    if prompt_version_modified:
                        persona_metadata["previous_persona_prompt_version"] = (
                            None
                            if prev_prompt_version_snapshot is _MISSING
                            else copy.deepcopy(prev_prompt_version_snapshot)
                        )
                    # The change owes a recent-history clear: ``pending_recent_clear`` stays set
                    # until it is done, so a crash after the write is made good at startup.
                    # ``recent_baseline_sha256`` binds recovery to the pre-change history so a
                    # later conversation is never mistaken for it across restarts.
                    pending_cid, begin_failure = await _begin_current_change(
                        target_scope=f"character:{character_name}",
                        old_value=old_preset_id,
                        new_value=target_value,
                        restarts_session=True,
                        clears_recent_history=True,
                        metadata=persona_metadata,
                        pending_recent_clear=True,
                        recent_baseline_sha256=initial_recent_sha,
                    )
                    if begin_failure is not None:
                        return begin_failure
                    try:
                        await cm.asave_characters(characters)
                    except Exception as exc:
                        logger.warning("[%s] self_settings persona_preset save failed: %s", character_name, exc)
                        await _abort_ledger_change_shielded(active_ledger, pending_cid)
                        return {"success": False, "error": "persona_preset_apply_failed"}
                    ownership_seq = _PERSONA_PRESET_OWNERSHIP_SEQ.get(character_name, 0) + 1
                    _PERSONA_PRESET_OWNERSHIP_SEQ[character_name] = ownership_seq

                # Run session teardown, runtime reinit, and memory-settlement barriers outside
                # character_config_mutation_lock (mirroring language_preference.py) so late
                # cross_server settlement callbacks taking character_config_mutation_lock can
                # never deadlock against this coroutine waiting on the barrier.
                recent_clear_lock = asyncio.Lock()
                ledger_committed = False
                memory_settled = False
                retire_context = None
                context_retired = False
                recent_cleared = False
                recent_clear_failed = False
                backup_cleanup_failed = False

                clear_outcome: dict[str, str | None] = {"reason": None}

                def _capture_context(manager) -> None:
                    nonlocal retire_context
                    queue = getattr(manager, "sync_message_queue", None)
                    if queue is not None:
                        # Old work may still be queued even before a connector starts.
                        queue_recent_context(queue)
                        retire_context = next_recent_context()

                async def _do_clear_recent() -> None:
                    clear_outcome["reason"] = None
                    await _do_clear_recent_locked()
                    if clear_outcome["reason"]:
                        # Outside the locks: the owed clear is settled (done or superseded).
                        await _clear_pending_recent_clear_shielded(active_ledger, pending_cid)

                async def _do_clear_recent_locked() -> None:
                    nonlocal recent_cleared, recent_clear_failed, backup_cleanup_failed, context_retired
                    async with recent_clear_lock, character_config_mutation_lock:
                        if backup_cleanup_failed or context_retired:
                            # The published cutoff isolates delayed writes. Re-clearing
                            # would erase newer rows and broaden the backup selection.
                            return
                        if _PERSONA_PRESET_OWNERSHIP_SEQ.get(character_name) != ownership_seq:
                            clear_outcome["reason"] = "superseded"
                            return
                        try:
                            latest_chars = await cm.aload_characters()
                        except Exception as read_exc:
                            recent_clear_failed = True
                            logger.warning(
                                "[%s] self_settings persona_preset recent-clear ownership read failed: %s",
                                character_name,
                                read_exc,
                            )
                            return
                        latest_catgirls = latest_chars.get(_CHARACTER_CATGIRL_KEY)
                        latest_char = (
                            latest_catgirls.get(character_name)
                            if isinstance(latest_catgirls, dict)
                            else None
                        )
                        if not isinstance(latest_char, dict):
                            clear_outcome["reason"] = "superseded"
                            return
                        if _read_character_uid(latest_char) != current_uid:
                            clear_outcome["reason"] = "superseded"
                            return
                        current_override = get_reserved(latest_char, "persona_override", default=None)
                        if _json_hash(current_override) != expected_override_hash:
                            clear_outcome["reason"] = "superseded"
                            return

                        clear_hook = _HOST_HOOKS.get("clear_character_recent_history")
                        try:
                            cutoff = retire_context if memory_settled else None
                            if callable(clear_hook):
                                options = {}
                                if _hook_accepts_kwarg(clear_hook, "expected_generation"):
                                    options["expected_generation"] = admission_generation
                                if cutoff:
                                    if _hook_accepts_kwarg(clear_hook, "retire_context"):
                                        options["retire_context"] = cutoff
                                    else:
                                        cutoff = None
                                await clear_hook(cm, character_name, **options)
                            else:
                                await asyncio.to_thread(
                                    write_recent_payload,
                                    recent_path,
                                    [],
                                    expected_generation=admission_generation,
                                    retire_context=cutoff,
                                )
                        except RecentFileDeletedError:
                            clear_outcome["reason"] = "recent_deleted"
                            return
                        except RecentBackupCleanupError as exc:
                            # The file and pending queue are already empty. Settle
                            # the ledger instead of running the idle clear again.
                            backup_cleanup_failed = True
                            if exc.scope is None:
                                # An incomplete scan never authorizes a future rescan.
                                _persona_backup_cleanups.pop(character_name, None)
                            else:
                                _persona_backup_cleanups[character_name] = _PersonaBackupCleanup(
                                    pending_cid, current_uid, admission_generation, exc.scope,
                                )
                            logger.warning(
                                "self_settings persona recovery backup cleanup incomplete: errno=%s", exc.errno,
                            )
                        else:
                            _persona_backup_cleanups.pop(character_name, None)
                        context_retired = cutoff is not None
                        recent_clear_failed = False
                        recent_cleared = True
                        clear_outcome["reason"] = "cleared"

                async def _on_memory_settled() -> None:
                    nonlocal memory_settled
                    memory_settled = True
                    if ledger_committed:
                        await _do_clear_recent()

                async def _rollback_persona_override_surgically() -> bool:
                    try:
                        async with character_config_mutation_lock:
                            latest_chars = await cm.aload_characters()
                            latest_catgirls = latest_chars.get(_CHARACTER_CATGIRL_KEY)
                            latest_char = (
                                latest_catgirls.get(character_name)
                                if isinstance(latest_catgirls, dict)
                                else None
                            )
                            if not isinstance(latest_char, dict):
                                return False
                            if _read_character_uid(latest_char) != current_uid:
                                return False
                            current_override = get_reserved(latest_char, "persona_override", default=None)
                            if _json_hash(current_override) != expected_override_hash:
                                return False
                            current_prompt_ver = get_reserved(
                                latest_char,
                                "persona_prompt_version",
                                default=_MISSING,
                            )
                            if current_prompt_ver != expected_prompt_version_after:
                                return False
                            if prev_override_snapshot is _MISSING:
                                delete_reserved(latest_char, "persona_override")
                            else:
                                set_reserved(
                                    latest_char,
                                    "persona_override",
                                    copy.deepcopy(prev_override_snapshot),
                                )
                            if system_prompt_modified:
                                current_sys_prompt = get_reserved(
                                    latest_char,
                                    "system_prompt",
                                    default=_MISSING,
                                )
                                if current_sys_prompt == expected_system_prompt_after:
                                    if prev_system_prompt_snapshot is _MISSING:
                                        delete_reserved(latest_char, "system_prompt")
                                    else:
                                        set_reserved(
                                            latest_char,
                                            "system_prompt",
                                            copy.deepcopy(prev_system_prompt_snapshot),
                                        )
                            if prompt_version_modified:
                                if prev_prompt_version_snapshot is _MISSING:
                                    delete_reserved(latest_char, "persona_prompt_version")
                                else:
                                    set_reserved(
                                        latest_char,
                                        "persona_prompt_version",
                                        copy.deepcopy(prev_prompt_version_snapshot),
                                    )
                            await cm.asave_characters(latest_chars)
                            _PERSONA_PRESET_OWNERSHIP_SEQ[character_name] = (
                                _PERSONA_PRESET_OWNERSHIP_SEQ.get(character_name, 0) + 1
                            )
                            return True
                    except Exception as rb_exc:
                        logger.error(
                            "[%s] self_settings persona_preset rollback save failed: %s",
                            character_name,
                            rb_exc,
                        )
                        return False

                init_one: Any = None
                mgr: Any = None
                expected_session: Any = None
                try:
                    mgr = sm.get(character_name) if is_current else None
                    if mgr is not None:
                        async with (getattr(mgr, "websocket_lock", None) or nullcontext()):
                            old_ws = getattr(mgr, "websocket", None)
                    else:
                        old_ws = None
                    expected_session = (
                        getattr(mgr, "session", None)
                        if mgr is not None and getattr(mgr, "is_active", False)
                        else None
                    )
                    reload_sent = False
                    reload_msg = _RELOAD_PERSONA_FALLBACK
                    if expected_session is not None:
                        reload_notice_hook = _HOST_HOOKS.get("send_reload_page_notice")
                        if callable(reload_notice_hook):
                            try:
                                notice_sig = inspect.signature(reload_notice_hook)
                                accepts_code = (
                                    "message_code" in notice_sig.parameters
                                    or any(
                                        p.kind == inspect.Parameter.VAR_KEYWORD
                                        for p in notice_sig.parameters.values()
                                    )
                                )
                            except (TypeError, ValueError):
                                accepts_code = False
                            if accepts_code:
                                sent_res = await reload_notice_hook(
                                    mgr,
                                    reload_msg,
                                    message_code="RELOAD_PAGE_PERSONA",
                                )
                            else:
                                sent_res = await reload_notice_hook(mgr, reload_msg)
                            reload_sent = True if sent_res is None else bool(sent_res)
                        elif old_ws is not None and callable(getattr(old_ws, "send_json", None)):
                            await old_ws.send_json(
                                WsEventType.RELOAD_PAGE.frame(
                                    message=json.dumps(
                                        {
                                            "code": "RELOAD_PAGE_PERSONA",
                                            "details": {"message": reload_msg},
                                        }
                                    ),
                                )
                            )
                            reload_sent = True
                        if reload_sent and mgr is not None:
                            async with (getattr(mgr, "websocket_lock", None) or nullcontext()):
                                if getattr(mgr, "websocket", None) in (None, old_ws):
                                    mgr._reload_pending = True
                                    mgr._reload_generation = getattr(mgr, "_reload_generation", 0) + 1
                        try:
                            end_kwargs: dict[str, Any] = {
                                "by_server": True,
                                "expected_session": expected_session,
                            }
                            try:
                                end_sig = inspect.signature(mgr.end_session)
                                if (
                                    "after_memory_settlement" in end_sig.parameters
                                    or any(
                                        p.kind == inspect.Parameter.VAR_KEYWORD
                                        for p in end_sig.parameters.values()
                                    )
                                ):
                                    end_kwargs["after_memory_settlement"] = _on_memory_settled
                                    _capture_context(mgr)
                            except (TypeError, ValueError):
                                logger.debug(
                                    "self_settings could not inspect mgr.end_session signature; "
                                    "skipping after_memory_settlement"
                                )
                            await mgr.end_session(**end_kwargs)
                        except Exception as exc:
                            logger.warning("self_settings persona end_session error: %s", exc)

                    still_waiting_reload = False
                    if reload_sent and mgr is not None:
                        async with (getattr(mgr, "websocket_lock", None) or nullcontext()):
                            still_waiting_reload = bool(
                                getattr(mgr, "_reload_pending", False)
                                and getattr(mgr, "websocket", None) in (None, old_ws)
                            )

                    if expected_session is None:
                        live_mgr = sm.get(character_name) or mgr
                        if live_mgr is not None and getattr(live_mgr, "is_starting", False):
                            if await _rollback_persona_override_surgically():
                                await _abort_ledger_change_shielded(active_ledger, pending_cid)
                            return {"success": False, "error": "session_starting"}

                    init_one_hook = _HOST_HOOKS.get("get_init_one_catgirl")
                    init_one = init_one_hook() if callable(init_one_hook) else None
                    if callable(init_one):
                        sig_params = inspect.signature(init_one).parameters
                        accepts_varkw = any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values()
                        )
                        kwargs: dict[str, Any] = {"is_new": False}
                        if still_waiting_reload:
                            pending_generation = max(getattr(mgr, "_reload_generation", 0), 1)
                            if "reload_pending" in sig_params or accepts_varkw:
                                kwargs["reload_pending"] = True
                            elif "skip_inherit_websocket" in sig_params:
                                kwargs["skip_inherit_websocket"] = True
                        await init_one(character_name, **kwargs)
                        if still_waiting_reload:
                            new_mgr = sm.get(character_name)
                            if new_mgr is not None:
                                async with (getattr(new_mgr, "websocket_lock", None) or nullcontext()):
                                    current_ws = getattr(new_mgr, "websocket", None)
                                    if old_ws is not None and current_ws is old_ws:
                                        new_mgr.websocket = None
                                        current_ws = None
                                    if current_ws is None:
                                        new_mgr._reload_pending = True
                                        # init_one may reuse this manager or already carry the same reload.
                                        new_mgr._reload_generation = max(
                                            getattr(new_mgr, "_reload_generation", 0), pending_generation
                                        )
                except (Exception, asyncio.CancelledError) as exc:
                    logger.warning("[%s] self_settings persona_preset apply failed: %s", character_name, exc)
                    if await _rollback_persona_override_surgically():
                        await _abort_ledger_change_shielded(active_ledger, pending_cid)
                    if isinstance(exc, Exception):
                        return {"success": False, "error": "persona_preset_apply_failed"}
                    raise

                post_session_recent_sha = await asyncio.to_thread(
                    _snapshot_recent_provenance_sync, recent_path, admission_generation
                )
                finalize_persona_kwargs: dict[str, Any] = {}
                if post_session_recent_sha is not None:
                    finalize_persona_kwargs["recent_baseline_sha256"] = post_session_recent_sha

                change, ledger_err = await _finalize_ledger_change_shielded(
                    active_ledger,
                    str(pending_cid),
                    turn_check_order=turn_check_order,
                    watermark_target_value=target_value,
                    character_name=character_name,
                    setting_key=spec.key,
                    target_scope=f"character:{character_name}",
                    old_value=old_preset_id,
                    new_value=target_value,
                    **finalize_persona_kwargs,
                )
                if ledger_err:
                    return {"success": False, "error": ledger_err}

                ledger_committed = True
                runtime_sync_failed = False
                # Clear recent history ONLY after both init_one AND ledger commit succeed
                # and queued memory writes settle (or immediately as fallback if settlement
                # timed out / no manager). Only an unfenced or failed clear can
                # need a later settlement pass, still under ownership checks.
                try:
                    if expected_session is None:
                        settle_mgr = sm.get(character_name) or mgr
                        settle_idle = (
                            getattr(settle_mgr, "settle_session_memory_if_idle", None)
                            if settle_mgr is not None and not getattr(settle_mgr, "is_starting", False)
                            else None
                        )
                        if callable(settle_idle):
                            try:
                                _capture_context(settle_mgr)
                                await settle_idle(_on_memory_settled)
                            except Exception as exc:
                                logger.warning("self_settings persona idle memory settle error: %s", exc)
                            if not recent_cleared:
                                await _do_clear_recent()
                        else:
                            await _do_clear_recent()
                    else:
                        await _do_clear_recent()
                except Exception as clear_exc:
                    runtime_sync_failed = True
                    logger.warning(
                        "[%s] self_settings persona_preset post-commit recent clear failed: %s",
                        character_name,
                        clear_exc,
                    )
                if recent_clear_failed and not recent_cleared:
                    runtime_sync_failed = True

                persona_result: dict[str, Any] = {
                    "success": True,
                    "change": change,
                    "old_value": old_preset_id,
                    "new_value": target_value,
                    "summary": (
                        f"{_format_value_display(spec, old_preset_id, lang)} -> "
                        f"{_format_value_display(spec, target_value, lang)}"
                    ),
                }
                if runtime_sync_failed:
                    persona_result["runtime_sync_failed"] = True
                if backup_cleanup_failed:
                    persona_result.update(
                        partial_success=True,
                        recovery_backup_cleanup_failed=True,
                        recovery_backup_cleanup_pending=persona_backup_cleanup_pending(change),
                        notes=loc_self_settings(CARD_REPORT_BACKUP_CLEANUP_WARNING, lang),
                    )
                return persona_result

        return await _run_cancellation_shielded(_commit_persona_preset_unit())

    return {"success": False, "error": "unsupported_storage"}


def _build_diffs(
    spec: SettingSpec,
    old_value: Any,
    new_value: Any,
    *,
    old_is_inherited: bool = False,
) -> list[dict[str, Any]]:
    """Build locale-agnostic structured diff items for browser confirmation cards.

    Preserves raw value types (``bool``, ``int``, ``None``, strings, dicts) and
    marks inherited defaults via ``before_inherited=True`` so every frontend
    formats values in the active UI language rather than the character's language.
    """
    if spec.key == "user.profile" and isinstance(new_value, dict):
        old_map = old_value if isinstance(old_value, dict) else {}
        diffs: list[dict[str, Any]] = []
        for field_name, next_val in new_value.items():
            prev_val = old_map.get(field_name, "")
            prev_str = str(prev_val) if prev_val not in (None, "") else ""
            next_str = str(next_val) if next_val not in (None, "") else ""
            if prev_str != next_str:
                diffs.append({"field": field_name, "before": prev_str, "after": next_str})
        return diffs

    if value_matches(old_value, new_value):
        if old_is_inherited and new_value is not None:
            return [
                {
                    "field": spec.key,
                    "before": copy.deepcopy(old_value),
                    "before_inherited": True,
                    "after": copy.deepcopy(new_value),
                }
            ]
        return []

    diff_entry: dict[str, Any] = {
        "field": spec.key,
        "before": copy.deepcopy(old_value),
        "after": copy.deepcopy(new_value),
    }
    if old_is_inherited:
        diff_entry["before_inherited"] = True
    return [diff_entry]


def _format_fallback_diff_value(value: Any, *, inherited: bool = False) -> str:
    """Format one raw diff value into a concise single-language English fallback token."""
    if value is None:
        return "default"
    if value == "":
        return "default" if inherited else "(empty)"
    if isinstance(value, bool):
        base = "on" if value else "off"
    elif isinstance(value, dict):
        base = json.dumps(value, ensure_ascii=False, sort_keys=True)
    else:
        base = str(value)
    return f"default ({base})" if inherited else base


def _build_card_fallback_line(
    spec: SettingSpec,
    diffs: list[dict[str, Any]],
) -> str:
    """Build a concise single-language English fallback line for confirmation cards.

    Structured frontends render localized titles, setting names, diffs, and
    side-effect/conflict warnings from ``detail.setting_change`` using frontend
    locale packs. This fallback intentionally excludes backend-localized setting
    names, conflict prose, and session/history warnings.
    """
    if spec.key == "user.profile" and diffs:
        diff_parts = [
            f"{d['field']}: {_format_fallback_diff_value(d.get('before'))} -> "
            f"{_format_fallback_diff_value(d.get('after'))}"
            for d in diffs
        ]
        return f"Change {spec.key}: " + "; ".join(diff_parts)
    if diffs:
        first = diffs[0]
        before_text = _format_fallback_diff_value(
            first.get("before"),
            inherited=bool(first.get("before_inherited")),
        )
        after_text = _format_fallback_diff_value(first.get("after"))
        return f"Change {spec.key}: {before_text} -> {after_text}"
    return f"Change {spec.key}"


async def apply_approved_card(
    card: cards.PendingSettingCard,
    *,
    session_manager: dict | None = None,
    ledger: SelfSettingsLedger | None = None,
) -> dict[str, Any]:
    """Apply a user-approved confirmation card after CAS verification."""
    spec = resolve_setting_spec(card.setting_key)
    if spec is None or not spec.is_writable:
        return {"success": False, "error": "unsupported_setting"}
    bound_ledger = ledger if ledger is not None else card.ledger
    return await _admit_write(
        card.approval or actions.capture(
            resolve_session_manager(session_manager).get(card.lanlan_name), "self_settings.confirm", scope="session",
        ),
        card.question_id,
        _apply_setting_mutation,
        spec,
        card.target_value,
        character_name=card.lanlan_name,
        lang=card.lang,
        via=card.via,
        cas_revision=card.cas_revision,
        cas_hash=card.cas_hash,
        expected_character_uid=card.character_uid,
        session_manager=session_manager,
        ledger=bound_ledger,
        rollback_change_id=card.rollback_change_id,
    )


async def _withdraw_pending_cards_for_slot(
    character_name: str,
    setting_key: str,
    *,
    websocket: Any = None,
    session_manager: dict | None = None,
) -> list[str]:
    """Withdraw pending cards for ``(character_name, setting_key)`` and emit closed frames best-effort."""
    removed = cards.withdraw_for_setting(character_name, setting_key)
    if not removed:
        return []
    ws = websocket
    if ws is None:
        sm = resolve_session_manager(session_manager)
        mgr = sm.get(character_name)
        ws = getattr(mgr, "websocket", None) if mgr is not None else None
    removed_qids = [card.question_id for card in removed]
    if ws is not None:
        slot_lock = _CARD_SEND_LOCKS.setdefault((character_name or "", setting_key), asyncio.Lock())
        async with slot_lock:
            for qid in removed_qids:
                try:
                    async with asyncio.timeout(_CARD_FRAME_SEND_TIMEOUT_SECONDS):
                        await ws.send_json(cards.closed_frame(character_name, qid))
                except TimeoutError:
                    logger.warning(
                        "[%s] self_settings noop close send timed out after %.1fs (question_id=%s)",
                        character_name,
                        _CARD_FRAME_SEND_TIMEOUT_SECONDS,
                        qid,
                    )
                except Exception as exc:
                    logger.debug(
                        "[%s] self_settings noop close send failed: %s",
                        character_name,
                        type(exc).__name__,
                    )
    return removed_qids


async def _emit_confirmation_card(
    *,
    spec: SettingSpec,
    character_name: str,
    lang: str,
    via: str,
    target_value: Any,
    state: dict[str, Any],
    conflict_warnings: list[dict[str, Any]],
    websocket: Any = None,
    session_manager: dict | None = None,
    rollback_change_id: str | None = None,
    ledger: SelfSettingsLedger | None = None,
    abort_if_stale: Callable[[], bool] | None = None,
    turn_check_order: tuple[float, int] | None = None,
) -> tuple[str, bool, cards.PendingSettingCard | None]:
    """Create, push over WebSocket, and arm expiry for a confirmation card."""
    old_value = state.get("value")
    old_is_inherited = (
        (
            spec.storage == "character_language"
            and bool(state.get("durable_available"))
            and state.get("durable_value") is None
        )
        or (spec.storage == "ui_language" and state.get("raw_override") is None)
    )
    diffs = _build_diffs(spec, old_value, target_value, old_is_inherited=old_is_inherited)
    if spec.risk == RiskTier.PERSONA and not diffs:
        label = setting_human_label(spec.key, lang)
        summary = _format_value_display(spec, old_value, lang)
        return (
            loc_self_settings(RESULT_GET_VALUE, lang).format(label=label, value=summary),
            False,
            None,
        )

    label = setting_human_label(spec.key, lang)
    short_summary = _build_card_fallback_line(spec, diffs)

    sm = resolve_session_manager(session_manager)
    ws = websocket
    if ws is None:
        mgr = sm.get(character_name)
        ws = getattr(mgr, "websocket", None) if mgr is not None else None
    if ws is None:
        return loc_self_settings(RESULT_CARD_UNAVAILABLE, lang), False, None

    def _create_slot_card() -> tuple[str, cards.PendingSettingCard]:
        return cards.create_card(
            character_name=character_name,
            lang=lang,
            setting_key=spec.key,
            risk=spec.risk.value,
            via=via,
            target_name=str(state.get("target_name") or ""),
            target_value=target_value,
            old_value=old_value,
            restarts_session=spec.restarts_session,
            clears_recent_history=spec.clears_recent_history,
            conflict_warnings=conflict_warnings,
            diffs=diffs,
            short_summary=short_summary,
            cas_revision=state.get("cas_revision"),
            cas_hash=state.get("cas_hash"),
            character_uid=state.get("character_uid"),
            rollback_change_id=rollback_change_id,
            ledger=ledger,
            approval=actions.capture(sm.get(character_name), "self_settings.confirm", scope="session"),
        )

    gen_scope = str(state.get("target_scope") or spec.scope)
    slot_lock = _CARD_SEND_LOCKS.setdefault((character_name or "", spec.key), asyncio.Lock())
    has_stale_guard = callable(abort_if_stale)
    is_sidecar_card = via == "turn_check" or turn_check_order is not None
    defer_create_to_lock = is_sidecar_card and has_stale_guard
    outcome = ""
    card: cards.PendingSettingCard | None = None

    def _mark_card_emitted() -> None:
        if turn_check_order is not None:
            record_turn_check_order(
                character_name,
                scope=gen_scope,
                setting_key=spec.key,
                order=turn_check_order,
                target_value=target_value,
            )
        else:
            bump_settings_write_generation(character_name, scope=gen_scope)

    if not defer_create_to_lock:
        # Authoritative callers (including main-dialogue tool calls carrying a
        # turn-stale guard) create outside slot_lock so a newer superseding card
        # can preempt an in-flight sender before it pushes its frame.
        if has_stale_guard and abort_if_stale():
            return "", False, None
        outcome, card = _create_slot_card()

    sent = False
    superseded_before_send = False
    entered_send_guard = False
    try:
        async with slot_lock:
            if defer_create_to_lock:
                # Stale-guarded sidecar callers acquire slot_lock BEFORE create_card
                # so a stale check can never remove an authoritative card while it is mid-send.
                if abort_if_stale():
                    return "", False, None
                outcome, card = _create_slot_card()
                if outcome == cards.WAITING:
                    _mark_card_emitted()
                    return loc_self_settings(RESULT_CARD_WAITING, lang).format(label=label), True, card
            elif outcome == cards.WAITING:
                # Wait for any in-flight sender holding ``slot_lock`` to finish sending or
                # withdraw on failure/staleness before reporting WAITING or bumping generation.
                if has_stale_guard and abort_if_stale():
                    return "", False, None
                assert card is not None
                active_card = cards.get_card(card.task_id)
                if active_card is not None and active_card.question_id == card.question_id:
                    _mark_card_emitted()
                    return loc_self_settings(RESULT_CARD_WAITING, lang).format(label=label), True, active_card
                outcome, card = _create_slot_card()
                if outcome == cards.WAITING:
                    _mark_card_emitted()
                    return loc_self_settings(RESULT_CARD_WAITING, lang).format(label=label), True, card

            assert card is not None
            entered_send_guard = True
            try:
                for old_qid in card.superseded_question_ids:
                    try:
                        async with asyncio.timeout(_CARD_FRAME_SEND_TIMEOUT_SECONDS):
                            await ws.send_json(cards.closed_frame(character_name, old_qid))
                    except TimeoutError:
                        logger.warning(
                            "[%s] self_settings supersede close send timed out after %.1fs (question_id=%s)",
                            character_name,
                            _CARD_FRAME_SEND_TIMEOUT_SECONDS,
                            old_qid,
                        )
                    except Exception as exc:
                        logger.debug(
                            "[%s] self_settings supersede close send failed: %s",
                            character_name,
                            type(exc).__name__,
                        )

                # Re-verify that ``card`` is still the active pending card for this slot
                # before emitting its frame so a superseded card can never render over its successor.
                active_card = cards.get_card(card.task_id)
                if active_card is None or active_card.question_id != card.question_id:
                    superseded_before_send = True
                elif not (has_stale_guard and abort_if_stale()):
                    try:
                        async with asyncio.timeout(_CARD_FRAME_SEND_TIMEOUT_SECONDS):
                            await ws.send_json(cards.card_frame(card))
                        # The socket write yields. An old card can already be visible
                        # when its owner changes; close just that question immediately.
                        if has_stale_guard and abort_if_stale():
                            cards.withdraw(character_name, card.question_id)
                            await cards._send_closed_frame_bounded(ws, cards.closed_frame(character_name, card.question_id))
                        else:
                            sent = True
                    except TimeoutError:
                        logger.warning(
                            "[%s] self_settings card send timed out after %.1fs (question_id=%s)",
                            character_name,
                            _CARD_FRAME_SEND_TIMEOUT_SECONDS,
                            card.question_id,
                        )
                    except Exception as exc:
                        logger.warning("[%s] self_settings card send failed: %s", character_name, type(exc).__name__)
            finally:
                if sent:
                    _mark_card_emitted()
                elif not superseded_before_send:
                    cards.withdraw(character_name, card.question_id)
    except BaseException:
        if not entered_send_guard and outcome != cards.WAITING and card is not None:
            active_card = cards.get_card(card.task_id)
            if active_card is not None and active_card.question_id == card.question_id:
                cards.withdraw(character_name, card.question_id)
        raise

    if not sent:
        return loc_self_settings(RESULT_CARD_UNAVAILABLE, lang), False, None

    cards.schedule_expiry(card, session_manager=sm, websocket=ws)
    return loc_self_settings(RESULT_CARD_ASKED, lang).format(label=label), True, card


async def _handle_list_settings(
    character_name: str,
    lang: str,
    *,
    session_manager: dict | None = None,
) -> str:
    del session_manager
    conv = (await aload_global_conversation_settings_snapshot()).settings
    cm = _get_config_manager()
    characters = await cm.aload_characters()
    char_payload = (characters.get(_CHARACTER_CATGIRL_KEY) or {}).get(character_name) or {}
    user_profile = characters.get(_CHARACTER_USER_KEY) or {}

    mode = infer_proactive_mode(conv)
    voice_id = read_legacy_voice_id(
        get_reserved(char_payload, "voice_id", default="", legacy_keys=("voice_id",))
    )
    override = get_reserved(char_payload, "persona_override", default=None)
    preset_id = str(override.get("preset_id") or "").strip() if isinstance(override, dict) else ""
    ui_lang = await aload_ui_language_override() or get_global_language_full()

    rows = [
        ("proactive.mode", mode),
        ("subtitleEnabled", effective_conversation_value(conv, "subtitleEnabled")),
        ("focusModeEnabled", effective_conversation_value(conv, "focusModeEnabled")),
        ("focusCognitionEnabled", effective_conversation_value(conv, "focusCognitionEnabled")),
        ("noiseReductionEnabled", effective_conversation_value(conv, "noiseReductionEnabled")),
        ("autoMemoryRecallEnabled", effective_conversation_value(conv, "autoMemoryRecallEnabled")),
        ("independentAsrEnabled", effective_conversation_value(conv, "independentAsrEnabled")),
        ("character.voice_id", voice_id or None),
        ("ui.language", ui_lang),
        ("character.persona_preset", preset_id or None),
        ("user.rename", str(user_profile.get(_PROFILE_NAME_KEY) or "")),
    ]
    lines = [loc_self_settings(RESULT_LIST_HEADER, lang)]
    for key, val in rows:
        spec = SETTING_SPECS.get(key)
        lines.append(f"- {setting_human_label(key, lang)}: {_format_value_display(spec, val, lang)}")
    return "\n".join(lines)


def _extract_comparable_current_value(
    spec: SettingSpec,
    state: dict[str, Any],
    expected_value: Any,
) -> Any:
    current_value = state.get("value")
    if spec.key == "user.profile" and isinstance(expected_value, dict) and isinstance(current_value, dict):
        return {k: current_value.get(k, "") for k in expected_value}
    if spec.key == "proactive.mode" and isinstance(expected_value, dict):
        raw_conv = state.get("raw_settings") or {}
        return {k: effective_conversation_value(raw_conv, k) for k in expected_value}
    if spec.key == "ui.language":
        return state.get("raw_override")
    return current_value


async def rollback_change(
    change_id: str,
    *,
    force: bool = False,
    lang: str = "zh",
    session_manager: dict | None = None,
    ledger: SelfSettingsLedger | None = None,
    abort_if_stale: Callable[[], bool] | None = None,
    turn_check_order: tuple[float, int] | None = None,
) -> dict[str, Any]:
    """Roll back a recorded ledger change after drift verification (used by REST & undo)."""
    active_ledger = ledger or get_default_ledger()
    record = await active_ledger.get_change(change_id)
    if record is None:
        return {"success": False, "status_code": 404, "code": "not_found"}
    if record.get("status") != "applied":
        return {"success": False, "status_code": 409, "code": "already_reverted"}

    spec = resolve_setting_spec(record["setting_key"])
    if spec is None or not spec.is_writable:
        return {"success": False, "status_code": 400, "code": "not_rollbackable"}

    character_name = str(record.get("lanlan_name") or "")
    state = await _read_current_setting_state(spec, character_name, session_manager=session_manager)
    expected_value = record.get("new_value")
    drift_current = _extract_comparable_current_value(spec, state, expected_value)
    rec_meta = record.get("metadata") if isinstance(record.get("metadata"), dict) else None
    recorded_uid = (
        str(rec_meta.get("character_uid") or "").strip() or None
        if spec.scope == "character" and isinstance(rec_meta, dict)
        else None
    )

    if not force and recorded_uid is not None and state.get("character_uid") != recorded_uid:
        return {
            "success": False,
            "status_code": 409,
            "code": "setting_drifted",
            "current_value": drift_current,
            "expected_value": expected_value,
        }

    if not force and not value_matches(drift_current, expected_value):
        return {
            "success": False,
            "status_code": 409,
            "code": "setting_drifted",
            "current_value": drift_current,
            "expected_value": expected_value,
        }

    rollback_cas_hash = state.get("cas_hash") if not force else None
    if (
        spec.storage == "persona_preset"
        and not force
        and isinstance(rec_meta, dict)
        and "committed_persona_override" in rec_meta
    ):
        expected_cas_hash = _character_cas_hash(
            recorded_uid,
            rec_meta.get("committed_persona_override"),
        )
        if state.get("cas_hash") != expected_cas_hash:
            return {
                "success": False,
                "status_code": 409,
                "code": "setting_drifted",
                "current_value": drift_current,
                "expected_value": expected_value,
            }
        rollback_cas_hash = expected_cas_hash

    if callable(abort_if_stale) and abort_if_stale():
        return {"success": False, "status_code": 409, "code": "stale"}

    # REST rollback is independent of a chat turn. A tool undo has already
    # claimed its own request, but both paths target this precise change.
    with prompt_character(character_name):
        apply_res = await _admit_write(
            actions.capture(
                resolve_session_manager(session_manager).get(character_name), "self_settings.rollback", scope="role",
            ),
            change_id,
            _apply_setting_mutation,
            spec,
            record.get("old_value"),
            character_name=character_name,
            lang=lang,
            via="rollback",
            cas_revision=state.get("cas_revision") if not force else None,
            cas_hash=rollback_cas_hash,
            expected_character_uid=recorded_uid if not force else None,
            session_manager=session_manager,
            ledger=active_ledger,
            rollback_change_id=change_id,
            force=force,
            abort_if_stale=abort_if_stale,
            turn_check_order=turn_check_order,
        )
    if apply_res.get("stale"):
        return {"success": False, "status_code": 409, "code": "stale"}
    if apply_res.get("drifted"):
        if "current_value" in apply_res:
            fresh_current = apply_res["current_value"]
        else:
            fresh_state = await _read_current_setting_state(spec, character_name, session_manager=session_manager)
            fresh_current = _extract_comparable_current_value(spec, fresh_state, expected_value)
        drift_out: dict[str, Any] = {
            "success": False,
            "status_code": 409,
            "code": "setting_drifted",
            "current_value": fresh_current,
            "expected_value": apply_res.get("expected_value", expected_value),
        }
        if apply_res.get("drifted_character"):
            drift_out["drifted_character"] = apply_res["drifted_character"]
        return drift_out
    if not apply_res.get("success"):
        err_code = str(apply_res.get("error") or "rollback_failed")
        return {
            "success": False,
            "status_code": (
                409
                if err_code in ("already_reverted", "session_starting", "voice_session_starting")
                else 500
            ),
            "code": err_code,
        }

    reverted_record = await active_ledger.get_change(change_id)
    rollback_resp: dict[str, Any] = {
        "success": True,
        "status_code": 200,
        "change": apply_res["change"],
        "reverted_change": reverted_record,
        "summary": apply_res.get("summary", ""),
    }
    rollback_resp.update(mutation_warning_flags(apply_res))
    return rollback_resp


async def collect_extractor_hints(
    lang: str,
    *,
    config_manager: Any = None,
) -> tuple[str, str, dict[str, dict[str, Any]] | None]:
    """Collect available voice and persona preset hints for the recognition-tier extractor."""
    norm_lang = normalize_self_settings_lang(lang)
    cm = config_manager or _get_config_manager()
    voice_catalog: dict[str, dict[str, Any]] | None = None
    voices_text = ""
    presets_text = ""
    try:
        voice_catalog = await _collect_available_voices(cm)
        entries: list[str] = []
        for vid, meta in list(voice_catalog.items())[:20]:
            display = ""
            if isinstance(meta, dict):
                display = str(
                    meta.get("display_name")
                    or meta.get("name")
                    or meta.get("title")
                    or meta.get("voice_name")
                    or ""
                ).strip()
            entries.append(f"{vid}({display})" if display and display != vid else vid)
        voices_text = ", ".join(entries)
    except Exception:
        voices_text = ""
    try:
        presets = list_persona_presets(
            lang=normalize_language_code(norm_lang, format="full"), gender=current_prompt_gender(),
        )
        presets_text = ", ".join(f"{p.get('preset_id')}({p.get('display_name')})" for p in presets[:12])
    except Exception:
        presets_text = ""
    return voices_text, presets_text, voice_catalog


async def inspect_setting_for_unable(
    spec: SettingSpec,
    *,
    character_name: str,
    lang: str,
    session_manager: dict | None = None,
    config_manager: Any = None,
    requested_value: Any = None,
    requested_value_provided: bool | None = None,
) -> tuple[bool, str]:
    """Return ``(is_blocked, summary)`` for a turn-check ``unable`` verdict on ``spec``.

    Non-writable specs (``DENIED``/``GUIDED``), remote-backend screenshot saves,
    invalid or out-of-range requested target values, unresolvable persona presets,
    active voice-session startup blocks (C4), empty voice catalogs, and invalid
    requested voices all block ``can_do`` so valid refusals are accepted silently.
    """
    norm_lang = normalize_self_settings_lang(lang)
    if not spec.is_writable:
        report = _conflict_checker.check(spec, None, lang=norm_lang)
        summary = report.blocks[0].summary_for_character if report.blocks else ""
        return True, summary
    if spec.storage == "screenshot" and is_remote_backend_deployment():
        return True, loc_self_settings(RESULT_REMOTE_ONLY_LOCAL, norm_lang)

    has_requested_value = (
        bool(requested_value_provided)
        if requested_value_provided is not None
        else (requested_value is not None)
    )
    coerced_target: Any = None
    if has_requested_value:
        raw_target_value = requested_value
        if (
            raw_target_value is None
            and spec.value_type == "bool"
            and spec.default_value is not None
        ):
            raw_target_value = spec.default_value
        ok, coerced_target, _err = validate_and_coerce_value(spec, raw_target_value)
        if not ok:
            return True, loc_self_settings(RESULT_INVALID_REQUEST, norm_lang)
        if spec.key == "character.persona_preset":
            preset_ok, resolved_preset = _resolve_persona_preset_candidate(coerced_target, norm_lang)
            if not preset_ok:
                return True, loc_self_settings(RESULT_INVALID_REQUEST, norm_lang)
            coerced_target = resolved_preset

    state = await _read_current_setting_state(spec, character_name, session_manager=session_manager)
    voice_valid: bool | None = None
    if spec.key == "character.voice_id":
        cm = config_manager or _get_config_manager()
        try:
            catalog = await _collect_available_voices(cm)
            if not catalog:
                voice_valid = False
            elif has_requested_value and isinstance(coerced_target, str) and coerced_target.strip():
                resolved_voice, voice_valid = await _resolve_voice_candidate(
                    cm,
                    coerced_target.strip(),
                    catalog=catalog,
                )
                coerced_target = resolved_voice
        except Exception:
            voice_valid = None

    report = _conflict_checker.check(
        spec,
        coerced_target,
        lang=norm_lang,
        conversation_settings=state.get("conversation_settings"),
        character_payload=state.get("character_payload"),
        voice_valid=voice_valid,
        voice_session_starting=bool(state.get("voice_session_starting")),
    )
    if report.has_block:
        return True, report.blocks[0].summary_for_character
    return False, ""


def inspect_non_writable_block(spec: SettingSpec, *, lang: str) -> str:
    """Return the character-facing block summary for a ``DENIED``/``GUIDED`` spec."""
    norm_lang = normalize_self_settings_lang(lang)
    report = _conflict_checker.check(spec, None, lang=norm_lang)
    return report.blocks[0].summary_for_character if report.blocks else ""


async def _admit_write(
    ticket: actions.Ticket,
    request_id: str | None,
    operation: Callable[..., Any],
    *args: Any,
    abort_if_stale: Callable[[], bool] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """One receipt for a request, separate from its eventual card answer.

    Use the existing storage checks inside locks too. In particular, claim an
    undo before looking up the latest entry: a retry would select another row.
    """
    if not ticket.claim(request_id):
        return {"status": "stale", "stale": True, "text": "", "acted": False, "success": False}

    def stale() -> bool:
        return not ticket.current() or (abort_if_stale is not None and abort_if_stale())

    receipt = _write_receipt.get() or _WriteReceipt()
    token = _write_receipt.set(receipt)
    try:
        result = await operation(*args, abort_if_stale=stale, **kwargs)
        if result.get("status") == "card_sent":
            receipt.outcome = "accepted"
        elif result.get("success") or result.get("status") in ("applied", "rolled_back", "unchanged"):
            receipt.outcome = "done"
        return result
    finally:
        _write_receipt.reset(token)
        ticket.finish(receipt.outcome)


async def dispatch_settings_action(
    *,
    action: str,
    character_name: str,
    session_manager: dict | None,
    via: str,
    source_id: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Share admission between tool calls and structured sidecar decisions."""
    options = dict(action=action, character_name=character_name, session_manager=session_manager, via=via, **kwargs)
    if action not in ("set", "undo"):
        return await handle_self_settings_action(**options)

    pending = tool_action.get() if via == "tool" else None
    if pending is None:
        manager = resolve_session_manager(session_manager).get(character_name)
        scope = "session" if via == "turn_check" else "turn"
        capability = f"self_settings.{action}"
        if via == "turn_check":
            # A single user message can concern several independent settings.
            # Only the registered capability, never its value, selects the slot.
            spec = resolve_setting_spec(getattr(kwargs.get("pre_extracted"), "key", None))
            if spec is not None:
                capability = f"{capability}.{spec.key}"
        pending = actions.capture(manager, capability, scope=scope), source_id
    return await _admit_write(*pending, handle_self_settings_action, **options)


async def handle_self_settings_action(
    *,
    character_name: str,
    lang: str,
    action: str,
    request: str = "",
    raw_user_text: str = "",
    via: str = "tool",
    websocket: Any = None,
    session_manager: dict | None = None,
    ledger: SelfSettingsLedger | None = None,
    abort_if_stale: Callable[[], bool] | None = None,
    pre_extracted: Any = None,
    cached_voice_catalog: dict[str, dict[str, Any]] | None = None,
    turn_check_order: tuple[float, int] | None = None,
) -> dict[str, Any]:
    """Structured core handler returning text for the LLM, write flag, and metadata."""
    norm_lang = normalize_self_settings_lang(lang)
    cm = _get_config_manager()
    active_ledger = ledger or get_default_ledger()
    has_user_utterance = bool((raw_user_text or "").strip())

    def _is_stale(target_key: str = "", target_val: Any = None) -> bool:
        if callable(abort_if_stale) and abort_if_stale():
            return True
        if (
            via == "turn_check"
            and turn_check_order is not None
            and target_key
            and is_turn_check_superseded_by_order(
                character_name,
                setting_key=target_key,
                order=turn_check_order,
                target_value=target_val,
            )
        ):
            return True
        return False

    # Lazily collect available voices and persona presets only when LLM extractor runs.
    resolved_voice_catalog: dict[str, dict[str, Any]] | None = cached_voice_catalog

    async def _load_extractor_hints() -> tuple[str, str]:
        nonlocal resolved_voice_catalog
        if (action or "").strip().lower() not in ("set", "get"):
            return "", ""
        voices_text, presets_text, voice_catalog = await collect_extractor_hints(norm_lang, config_manager=cm)
        resolved_voice_catalog = voice_catalog
        return voices_text, presets_text

    if pre_extracted is not None:
        parsed = pre_extracted
    else:
        parsed = await extract_self_settings_intent(
            action=action,
            request=request,
            raw_user_text=raw_user_text,
            hints_provider=_load_extractor_hints,
            config_manager=cm,
        )
    if parsed is None:
        return {
            "status": "invalid",
            "reason": "no_setting_match",
            "text": loc_self_settings(RESULT_INVALID_REQUEST, norm_lang),
            "acted": False,
        }

    # --- LIST ---
    if parsed.action == "list":
        text = await _handle_list_settings(character_name, norm_lang, session_manager=session_manager)
        return {"status": "listed", "text": text, "acted": False}

    # --- UNDO ---
    if parsed.action == "undo":
        if parsed.key is not None:
            named_spec = resolve_setting_spec(parsed.key)
            if named_spec is None:
                return {
                    "status": "invalid",
                    "reason": "no_setting_match",
                    "text": loc_self_settings(RESULT_INVALID_REQUEST, norm_lang),
                    "acted": False,
                }
            if not named_spec.is_writable:
                report = _conflict_checker.check(named_spec, None, lang=norm_lang)
                block = report.blocks[0]
                return {
                    "status": named_spec.risk.value,
                    "code": block.code,
                    "ui_location_id": block.ui_location_id,
                    "setting_key": named_spec.key,
                    "text": block.summary_for_character,
                    "acted": False,
                }
        latest = await active_ledger.latest_revertible_change(
            character_name=character_name,
            setting_key=parsed.key,
        )
        if latest is None:
            return {
                "status": "nothing_to_undo",
                "text": loc_self_settings(RESULT_NOTHING_TO_UNDO, norm_lang),
                "acted": False,
            }
        spec = resolve_setting_spec(latest["setting_key"])
        if spec is None or not spec.is_writable:
            return {
                "status": "nothing_to_undo",
                "text": loc_self_settings(RESULT_NOTHING_TO_UNDO, norm_lang),
                "acted": False,
            }
        undo_target_val = latest.get("old_value")
        state = await _read_current_setting_state(spec, character_name, session_manager=session_manager)
        drift_item = _conflict_checker.check_drift(
            expected_value=latest["new_value"],
            current_value=_extract_comparable_current_value(spec, state, latest["new_value"]),
            check_value=True,
            lang=norm_lang,
        )
        if drift_item is not None:
            return {
                "status": "drifted",
                "code": drift_item.code,
                "setting_key": spec.key,
                "target_value": undo_target_val,
                "text": drift_item.summary_for_character,
                "acted": False,
            }
        if spec.scope == "character":
            latest_meta = latest.get("metadata") if isinstance(latest.get("metadata"), dict) else None
            recorded_uid = (
                str(latest_meta.get("character_uid") or "").strip() or None
                if isinstance(latest_meta, dict)
                else None
            )
            if recorded_uid is not None and state.get("character_uid") != recorded_uid:
                return {
                    "status": "drifted",
                    "code": "setting_drifted",
                    "setting_key": spec.key,
                    "target_value": undo_target_val,
                    "text": loc_self_settings(CONFLICT_DRIFT, norm_lang),
                    "acted": False,
                }
            if (
                spec.storage == "persona_preset"
                and isinstance(latest_meta, dict)
                and "committed_persona_override" in latest_meta
            ):
                expected_persona_cas = _character_cas_hash(
                    recorded_uid,
                    latest_meta.get("committed_persona_override"),
                )
                if state.get("cas_hash") != expected_persona_cas:
                    return {
                        "status": "drifted",
                        "code": "setting_drifted",
                        "setting_key": spec.key,
                        "target_value": undo_target_val,
                        "text": loc_self_settings(CONFLICT_DRIFT, norm_lang),
                        "acted": False,
                    }
        if spec.key == "ui.language":
            rb_char_name, _rb_char_from, rb_char_to, rb_char_uid = _extract_ui_sync_rollback_meta(latest)
            if rb_char_name and (rb_char_to or rb_char_uid):
                characters = await cm.aload_characters()
                catgirls = characters.get(_CHARACTER_CATGIRL_KEY) or {}
                if rb_char_name in catgirls:
                    if rb_char_uid and _read_character_uid(catgirls.get(rb_char_name)) != rb_char_uid:
                        return {
                            "status": "drifted",
                            "code": "setting_drifted",
                            "setting_key": spec.key,
                            "target_value": undo_target_val,
                            "text": loc_self_settings(CONFLICT_DRIFT, norm_lang),
                            "acted": False,
                        }
                    read_char_hook = _HOST_HOOKS.get("read_character_language_preference")
                    if rb_char_to and callable(read_char_hook):
                        try:
                            raw_cur_char = await read_char_hook(rb_char_name)
                            cur_char_lang = (
                                normalize_language_code(raw_cur_char, format="full")
                                if isinstance(raw_cur_char, str) and is_supported_language_code(raw_cur_char)
                                else raw_cur_char
                            )
                        except Exception:
                            apply_hook = _HOST_HOOKS.get("apply_character_language_preference")
                            if not _hook_accepts_kwarg(apply_hook, "expected_language"):
                                return {
                                    "status": "failed",
                                    "setting_key": spec.key,
                                    "target_value": undo_target_val,
                                    "text": loc_self_settings(RESULT_INVALID_REQUEST, norm_lang),
                                    "acted": False,
                                }
                            cur_char_lang = rb_char_to
                        if cur_char_lang != rb_char_to:
                            return {
                                "status": "drifted",
                                "code": "setting_drifted",
                                "setting_key": spec.key,
                                "target_value": undo_target_val,
                                "text": loc_self_settings(CONFLICT_DRIFT, norm_lang),
                                "acted": False,
                            }

        if _is_stale(spec.key, undo_target_val):
            return {"status": "stale", "setting_key": spec.key, "text": "", "acted": False}

        sidecar_order = turn_check_order if via == "turn_check" else None
        if (
            spec.risk == RiskTier.LOW
            and parsed.user_requested_this_change is True
            and has_user_utterance
        ):
            rb = await rollback_change(
                latest["change_id"],
                force=False,
                lang=norm_lang,
                session_manager=session_manager,
                ledger=active_ledger,
                abort_if_stale=lambda: _is_stale(spec.key, undo_target_val),
                turn_check_order=sidecar_order,
            )
            if not rb.get("success"):
                if rb.get("code") == "stale":
                    return {"status": "stale", "setting_key": spec.key, "text": "", "acted": False}
                if rb.get("code") == "setting_drifted":
                    return {
                        "status": "drifted",
                        "code": "concurrent_drift",
                        "setting_key": spec.key,
                        "target_value": undo_target_val,
                        "text": loc_self_settings(CONFLICT_DRIFT, norm_lang),
                        "acted": False,
                    }
                return {
                    "status": "failed",
                    "setting_key": spec.key,
                    "target_value": undo_target_val,
                    "text": loc_self_settings(RESULT_INVALID_REQUEST, norm_lang),
                    "acted": False,
                }
            notes_parts: list[str] = []
            if latest.get("clears_recent_history"):
                notes_parts.append(loc_self_settings(RESULT_UNDO_HISTORY_NOTE, norm_lang))
            runtime_sync_failed = bool(rb.get("runtime_sync_failed"))
            if runtime_sync_failed:
                notes_parts.append(loc_self_settings(CARD_REPORT_RUNTIME_SYNC_WARNING, norm_lang))
            notes = " ".join(part for part in notes_parts if part).strip()
            label = setting_human_label(spec.key, norm_lang)
            text = loc_self_settings(RESULT_ROLLED_BACK, norm_lang).format(
                label=label,
                summary=rb.get("summary", ""),
                notes=notes,
            ).strip()
            undo_result: dict[str, Any] = {
                "status": "rolled_back",
                "setting_key": spec.key,
                "text": text,
                "acted": True,
                "change": rb.get("change"),
            }
            if runtime_sync_failed:
                undo_result["runtime_sync_failed"] = True
            return undo_result

        has_stale_guard = callable(abort_if_stale) or (
            via == "turn_check" and turn_check_order is not None
        )
        card_text, emitted, card = await _emit_confirmation_card(
            spec=spec,
            character_name=character_name,
            lang=norm_lang,
            via="rollback",
            target_value=undo_target_val,
            state=state,
            conflict_warnings=[],
            websocket=websocket,
            session_manager=session_manager,
            rollback_change_id=latest["change_id"],
            ledger=ledger,
            abort_if_stale=(lambda: _is_stale(spec.key, undo_target_val)) if has_stale_guard else None,
            turn_check_order=sidecar_order,
        )
        if not emitted and _is_stale(spec.key, undo_target_val):
            return {"status": "stale", "setting_key": spec.key, "text": "", "acted": False}
        undo_card_result: dict[str, Any] = {
            "status": "card_sent" if emitted else "unavailable",
            "setting_key": spec.key,
            "text": card_text,
            "acted": emitted,
            "card": card,
        }
        if not emitted:
            undo_card_result["target_value"] = undo_target_val
        return undo_card_result

    spec = resolve_setting_spec(parsed.key)
    if spec is None:
        return {
            "status": "invalid",
            "reason": "no_setting_match",
            "text": loc_self_settings(RESULT_INVALID_REQUEST, norm_lang),
            "acted": False,
        }

    # --- GET (strictly read-only; never mutates or emits a confirmation card) ---
    if parsed.action == "get":
        if not spec.is_writable:
            report = _conflict_checker.check(spec, None, lang=norm_lang)
            block = report.blocks[0]
            return {
                "status": spec.risk.value,
                "code": block.code,
                "ui_location_id": block.ui_location_id,
                "setting_key": spec.key,
                "text": block.summary_for_character,
                "acted": False,
            }
        state = await _read_current_setting_state(spec, character_name, session_manager=session_manager)
        label = setting_human_label(spec.key, norm_lang)
        val_display = _format_value_display(spec, state.get("value"), norm_lang)
        return {
            "status": "got",
            "setting_key": spec.key,
            "text": loc_self_settings(RESULT_GET_VALUE, norm_lang).format(
                label=label,
                value=val_display,
            ),
            "value": state.get("value"),
            "acted": False,
        }

    # --- SET ---
    # Check GUIDED / DENIED immediately before validating values.
    if not spec.is_writable:
        report = _conflict_checker.check(spec, parsed.value, lang=norm_lang)
        block = report.blocks[0]
        return {
            "status": spec.risk.value,
            "code": block.code,
            "ui_location_id": block.ui_location_id,
            "setting_key": spec.key,
            "text": block.summary_for_character,
            "acted": False,
        }

    if spec.storage == "screenshot" and is_remote_backend_deployment():
        return {
            "status": "guided",
            "code": "remote_backend_unsupported",
            "ui_location_id": "desktop_settings",
            "setting_key": spec.key,
            "text": loc_self_settings(RESULT_REMOTE_ONLY_LOCAL, norm_lang),
            "acted": False,
        }

    raw_target_value = parsed.value
    if (
        raw_target_value is None
        and getattr(parsed, "value_provided", True)
        and spec.value_type == "bool"
        and spec.default_value is not None
    ):
        raw_target_value = spec.default_value

    ok, target_value, _err = validate_and_coerce_value(spec, raw_target_value)
    if not ok:
        return {
            "status": "invalid",
            "reason": "invalid_value",
            "setting_key": spec.key,
            "text": loc_self_settings(RESULT_INVALID_REQUEST, norm_lang),
            "acted": False,
        }

    state = await _read_current_setting_state(spec, character_name, session_manager=session_manager)
    voice_valid: bool | None = None
    if spec.key == "character.voice_id":
        resolved_voice, voice_valid = await _resolve_voice_candidate(
            cm,
            str(target_value),
            catalog=resolved_voice_catalog,
        )
        target_value = resolved_voice
    elif spec.key == "character.persona_preset":
        preset_ok, resolved_preset = _resolve_persona_preset_candidate(target_value, norm_lang)
        if not preset_ok:
            return {
                "status": "invalid",
                "reason": "invalid_value",
                "setting_key": spec.key,
                "text": loc_self_settings(RESULT_INVALID_REQUEST, norm_lang),
                "acted": False,
            }
        target_value = resolved_preset

    # Universal no-op early exit across all writable settings: when the requested
    # value already matches the current state, return a read-only confirmation without
    # emitting a card, writing disk, restarting sessions, clearing history, or logging a change.
    if spec.key == "user.profile":
        is_noop = not _build_diffs(spec, state.get("value"), target_value)
    elif spec.key == "ui.language":
        raw_override = state.get("raw_override")
        norm_override = (
            normalize_language_code(raw_override, format="full")
            if isinstance(raw_override, str) and is_supported_language_code(raw_override)
            else raw_override
        )
        is_noop = (
            norm_override is None
            if target_value is None
            else (norm_override is not None and value_matches(norm_override, target_value))
        )
    elif spec.storage == "character_language" and state.get("durable_available"):
        durable_val = state.get("durable_value")
        is_noop = (
            durable_val is None
            if target_value is None
            else (durable_val is not None and value_matches(durable_val, target_value))
        )
    else:
        is_noop = value_matches(state.get("value"), target_value)

    if is_noop and not (spec.key == "character.voice_id" and voice_valid is False):
        if _is_stale(spec.key, target_value):
            if via == "turn_check":
                return {"status": "stale", "setting_key": spec.key, "text": "", "acted": False}
        else:
            if via != "turn_check":
                # An authoritative no-op set still confirms the user's latest explicit intent,
                # so bump generation BEFORE awaiting card withdrawal to fence earlier turn checks.
                bump_settings_write_generation(
                    character_name,
                    scope=str(state.get("target_scope") or spec.scope),
                )
            elif turn_check_order is not None:
                # Record a monotonic per-field originating-turn watermark BEFORE awaiting
                # card withdrawal so earlier sidecar turns on overlapping fields abort as stale
                # while newer turns and unrelated keys stay unaffected.
                record_turn_check_order(
                    character_name,
                    scope=str(state.get("target_scope") or spec.scope),
                    setting_key=spec.key,
                    order=turn_check_order,
                    target_value=target_value,
                )
            await _withdraw_pending_cards_for_slot(
                character_name,
                spec.key,
                websocket=websocket,
                session_manager=session_manager,
            )
        label = setting_human_label(spec.key, norm_lang)
        summary = _format_value_display(spec, state.get("value"), norm_lang)
        return {
            "status": "unchanged",
            "setting_key": spec.key,
            "text": loc_self_settings(RESULT_GET_VALUE, norm_lang).format(label=label, value=summary),
            "value": state.get("value"),
            "acted": False,
        }

    conflict_report = _conflict_checker.check(
        spec,
        target_value,
        lang=norm_lang,
        conversation_settings=state.get("conversation_settings"),
        character_payload=state.get("character_payload"),
        voice_valid=voice_valid,
        voice_session_starting=bool(state.get("voice_session_starting")),
    )
    if conflict_report.has_block:
        block = conflict_report.blocks[0]
        return {
            "status": "blocked",
            "code": block.code,
            "ui_location_id": block.ui_location_id,
            "setting_key": spec.key,
            "target_value": target_value,
            "text": block.summary_for_character,
            "acted": False,
        }

    if _is_stale(spec.key, target_value):
        return {"status": "stale", "setting_key": spec.key, "text": "", "acted": False}

    sidecar_order = turn_check_order if via == "turn_check" else None
    # Direct apply ONLY for LOW risk when the extractor verified that the current-turn
    # user utterance genuinely requested this specific change, with no confirm_card conflict.
    if (
        spec.risk == RiskTier.LOW
        and parsed.user_requested_this_change is True
        and has_user_utterance
        and not conflict_report.requires_confirm_card
    ):
        apply_res = await _apply_setting_mutation(
            spec,
            target_value,
            character_name=character_name,
            lang=norm_lang,
            via=via,
            cas_revision=state.get("cas_revision"),
            cas_hash=state.get("cas_hash"),
            expected_character_uid=state.get("character_uid"),
            session_manager=session_manager,
            ledger=active_ledger,
            abort_if_stale=lambda: _is_stale(spec.key, target_value),
            turn_check_order=sidecar_order,
        )
        if apply_res.get("stale"):
            return {"status": "stale", "setting_key": spec.key, "text": "", "acted": False}
        if apply_res.get("unchanged"):
            unchanged_val = apply_res.get("value", target_value)
            label = setting_human_label(spec.key, norm_lang)
            summary = _format_value_display(spec, unchanged_val, norm_lang)
            return {
                "status": "unchanged",
                "setting_key": spec.key,
                "text": loc_self_settings(RESULT_GET_VALUE, norm_lang).format(label=label, value=summary),
                "value": unchanged_val,
                "acted": False,
            }
        if apply_res.get("drifted"):
            return {
                "status": "drifted",
                "code": "concurrent_drift",
                "setting_key": spec.key,
                "target_value": target_value,
                "text": loc_self_settings(CONFLICT_DRIFT, norm_lang),
                "acted": False,
            }
        if not apply_res.get("success"):
            return {
                "status": "failed",
                "setting_key": spec.key,
                "target_value": target_value,
                "text": str(apply_res.get("error_summary") or loc_self_settings(RESULT_INVALID_REQUEST, norm_lang)),
                "acted": False,
            }
        notes_parts: list[str] = []
        conflict_notes = conflict_report.summary_notes()
        if conflict_notes:
            notes_parts.append(conflict_notes)
        runtime_sync_failed = bool(apply_res.get("runtime_sync_failed"))
        if runtime_sync_failed:
            notes_parts.append(loc_self_settings(CARD_REPORT_RUNTIME_SYNC_WARNING, norm_lang))
        notes = " ".join(part for part in notes_parts if part).strip()
        label = setting_human_label(spec.key, norm_lang)
        text = loc_self_settings(RESULT_APPLIED, norm_lang).format(
            label=label,
            summary=apply_res.get("summary", ""),
            notes=notes,
        ).strip()
        applied_result: dict[str, Any] = {
            "status": "applied",
            "setting_key": spec.key,
            "text": text,
            "notes": notes,
            "acted": True,
            "change": apply_res.get("change"),
        }
        if runtime_sync_failed:
            applied_result["runtime_sync_failed"] = True
        return applied_result

    # Medium, Persona, C3 confirm_card, or unverified/missing user request -> ask-user confirmation card.
    has_stale_guard = callable(abort_if_stale) or (
        via == "turn_check" and turn_check_order is not None
    )
    card_text, emitted, card = await _emit_confirmation_card(
        spec=spec,
        character_name=character_name,
        lang=norm_lang,
        via=via,
        target_value=target_value,
        state=state,
        conflict_warnings=conflict_report.card_warnings(),
        websocket=websocket,
        session_manager=session_manager,
        ledger=ledger,
        abort_if_stale=(lambda: _is_stale(spec.key, target_value)) if has_stale_guard else None,
        turn_check_order=sidecar_order,
    )
    if not emitted and _is_stale(spec.key, target_value):
        return {"status": "stale", "setting_key": spec.key, "text": "", "acted": False}
    set_card_result: dict[str, Any] = {
        "status": "card_sent" if emitted else "unavailable",
        "setting_key": spec.key,
        "text": card_text,
        "acted": emitted,
        "card": card,
    }
    if not emitted:
        set_card_result["target_value"] = target_value
    return set_card_result


async def execute_tool_call(
    *,
    character_name: str,
    lang: str,
    arguments: dict,
    raw_user_text: str,
    via: str = "tool",
    websocket: Any = None,
    session_manager: dict | None = None,
    abort_if_stale: Callable[[], bool] | None = None,
    return_result: bool = False,
) -> tuple[str, bool] | dict[str, Any]:
    """Main-session 2-param tool entry point returning ``(text_for_llm, acted_write_or_card)`` or the full result dict."""
    args = arguments if isinstance(arguments, dict) else {}
    action = str(args.get("action") or "").strip().lower()
    request = str(args.get("request") or "").strip()

    res = await dispatch_settings_action(
        character_name=character_name,
        lang=lang,
        action=action,
        request=request,
        raw_user_text=raw_user_text or "",
        via=via,
        websocket=websocket,
        session_manager=session_manager,
        abort_if_stale=abort_if_stale,
    )
    if return_result:
        return res
    return str(res.get("text") or ""), bool(res.get("acted"))
