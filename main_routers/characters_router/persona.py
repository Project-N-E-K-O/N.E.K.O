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

"""Persona presets, onboarding state and per-character persona
selection endpoints.

Split out of the former monolithic ``main_routers/characters_router.py``.
"""

from ._shared import _json_no_store_response, _read_json_object_or_400, logger, router
from . import crud as _crud_module
from .crud import _clear_character_recent_history
from .notify import send_reload_page_notice

import asyncio
from contextlib import nullcontext
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from fastapi import Request
from fastapi.responses import JSONResponse
from services.chat_sync import host as _chat_sync_host
from ..shared_state import (
    get_config_manager,
    get_session_manager,
    get_init_one_catgirl,
)
from utils.cloudsave_runtime import assert_cloudsave_writable
from utils.config_manager import (
    delete_reserved,
    get_reserved,
    set_reserved,
    strip_generated_persona_selection_prompt,
)
from config.prompts.prompts_chara import get_lanlan_prompt, is_default_prompt
from config.prompts.prompts_persona_v2 import (
    PROMPT_VERSION_V1,
    PROMPT_VERSION_V2,
    SUPPORTED_PROMPT_VERSIONS,
    preset_supports_v1_fallback,
)
from utils.config_manager.persona_payload import (
    _has_custom_system_prompt,
    _resolve_character_prompt_version,
)
from utils.initial_personality_state import (
    clear_manual_personality_reselect,
    load_initial_personality_state,
    mark_manual_personality_reselect,
    mark_initial_personality_state,
)
from utils.language_utils import is_supported_language_code, normalize_language_code
from utils.llm_client.messages import message_metadata, messages_from_dict
from utils.persona_presets import (
    build_persona_override_payload,
    get_persona_preset,
    get_persona_prompt_guidance,
    list_persona_presets,
)
from utils.recent_file import (
    RETIRED_KEYS_FILENAME,
    capture_recent_generation,
    get_recent_content_version_unlocked,
    get_recent_pending_unlocked,
    keyed_entry_keys,
    read_recent_text_unlocked,
    read_retired_keys_unlocked,
    recent_file_access,
    recent_sidecar_path,
    set_recent_pending_unlocked,
    write_recent_payload_unlocked,
    write_recent_sidecar_unlocked,
)

_DEFAULT_CLEAR_CHARACTER_RECENT_HISTORY = _clear_character_recent_history
_THEATER_MEMORY_SOURCE = "theater_numeric_v2"
_THEATER_RETRACTIONS_FILENAME = "theater_retractions.json"
_THEATER_PREVIOUS_EPISODE = "_theater_previous_episode"


def _build_persona_selection_payload(character_payload: dict) -> dict:
    override = get_reserved(character_payload, "persona_override", default=None)
    prompt_version = _resolve_character_prompt_version(character_payload)
    has_custom_prompt = _has_custom_system_prompt(character_payload)
    if not isinstance(override, dict):
        return {
            "mode": "default",
            "preset_id": "",
            "source": "",
            "selected_at": "",
            "profile": {},
            "prompt_version": prompt_version,
            "supports_v1_fallback": not has_custom_prompt,
            "has_custom_system_prompt": has_custom_prompt,
        }

    preset_id = str(override.get("preset_id") or "").strip()
    profile = override.get("profile")
    preset_available = bool(preset_id and get_persona_preset(preset_id) is not None)
    return {
        "mode": "override",
        "preset_id": preset_id,
        "source": str(override.get("source") or "").strip(),
        "selected_at": str(override.get("selected_at") or "").strip(),
        "profile": dict(profile) if isinstance(profile, dict) else {},
        "prompt_version": prompt_version,
        "supports_v1_fallback": (
            (not has_custom_prompt)
            and preset_available
            and preset_supports_v1_fallback(preset_id)
        ),
        "has_custom_system_prompt": has_custom_prompt,
    }


def _normalize_persona_request_language(raw_language: object) -> str | None:
    """Normalize the UI language carried by a persona selection request; invalid values stay None so downstream keeps its existing fallback."""
    raw = str(raw_language or "").strip()
    if not raw or not is_supported_language_code(raw):
        return None
    return normalize_language_code(raw, format="full")


def _get_persona_request_language(request: Request) -> str | None:
    """Extract the persona preset language from query params or Accept-Language."""
    language = request.query_params.get("language") or request.query_params.get("i18n_language")
    if language:
        normalized = _normalize_persona_request_language(language)
        if normalized is not None:
            return normalized
    accept_lang = request.headers.get("Accept-Language", "")
    if accept_lang:
        for language_part in accept_lang.split(","):
            normalized = _normalize_persona_request_language(language_part.split(";")[0].strip())
            if normalized is not None:
                return normalized
    return None


def _get_persona_payload_request_language(payload: object, request: Request) -> str | None:
    """Prefer the request-body language; fall back to query params and headers when invalid or missing."""
    body_language = None
    if isinstance(payload, dict):
        body_language = payload.get("i18n_language") or payload.get("language")
    if body_language:
        normalized = _normalize_persona_request_language(body_language)
        if normalized is not None:
            return normalized
    return _get_persona_request_language(request)


def _has_generated_persona_selection_prompt(prompt_text: object) -> bool:
    return isinstance(prompt_text, str) and "<NEKO_PERSONA_SELECTION>" in prompt_text


def _has_stale_generated_persona_prompt(character_payload: dict) -> bool:
    if not isinstance(character_payload, dict):
        return False
    return _has_generated_persona_selection_prompt(get_reserved(
        character_payload,
        "system_prompt",
        default=None,
        legacy_keys=("system_prompt",),
    ))


# Persona fields whose change can alter what the model sees. ``selected_at``
# and ``source`` are bookkeeping, except that a ``chat_sync`` source switches
# prompt resolution to the stored guidance (checked separately).
_PERSONA_SELECTION_BOOKKEEPING_KEYS = ("selected_at", "source")

# Stored override sources that must always take the full path:
# - chat_sync: prompt resolution uses the stored guidance, so a local
#   re-selection changes what the model sees.
# - self_settings: the AI-initiated switch clears recent history later, only
#   while the override hash is unchanged; touching selected_at in that window
#   would cancel the pending clear without clearing anything here. Reverts
#   restore older sources, so the ledger is checked as well
#   (``_has_pending_self_settings_change``).
_PERSONA_SOURCES_WITHOUT_SHORTCUT = frozenset({"chat_sync", "self_settings"})

# Characters whose live session may not match the saved persona: a rollback
# could not rebuild it, the manager was kept instead of recreated (session
# still starting, or ending it failed), or chat_sync cleared an override without
# restarting an active session. Same-value shortcuts are disabled for them until
# a refresh recreates the manager. In-process only: a restart rebuilds from config.
_PERSONA_RUNTIME_UNSYNCED: set[str] = set()
_PERSONA_RUNTIME_UNSYNCED_TOKENS: dict[str, tuple[int, bool]] = {}
_PERSONA_RUNTIME_UNSYNCED_SEQ = 0


def _mark_persona_runtime_unsynced(name: str, *, profile_pull: bool = False) -> int | None:
    """Record that ``name``'s live runtime may not match its saved persona.

    A pull may clear its own generation after a confirmed refresh, including on retry.
    Other persona operations retain ownership of any pre-existing mark.
    """
    global _PERSONA_RUNTIME_UNSYNCED_SEQ
    if not name:
        return None
    was_unsynced = name in _PERSONA_RUNTIME_UNSYNCED
    _PERSONA_RUNTIME_UNSYNCED.add(name)
    _PERSONA_RUNTIME_UNSYNCED_SEQ += 1
    token = _PERSONA_RUNTIME_UNSYNCED_SEQ
    previous = _PERSONA_RUNTIME_UNSYNCED_TOKENS.get(name)
    owned_by_pull = profile_pull and (not was_unsynced or (previous is not None and previous[1]))
    _PERSONA_RUNTIME_UNSYNCED_TOKENS[name] = (token, owned_by_pull)
    return token if not was_unsynced or owned_by_pull else None


def _pending_persona_pull_token(name: str, *, create: bool = False) -> int | None:
    if create:
        return _mark_persona_runtime_unsynced(name, profile_pull=True)
    mark = _PERSONA_RUNTIME_UNSYNCED_TOKENS.get(name)
    return mark[0] if mark and mark[1] else None


def _discard_persona_runtime_unsynced(name: str) -> None:
    """Unconditionally clear ``name``'s unsynced state after a confirmed persona refresh or clean rollback."""
    if not name:
        return
    _PERSONA_RUNTIME_UNSYNCED.discard(name)
    _PERSONA_RUNTIME_UNSYNCED_TOKENS.pop(name, None)


def _clear_persona_runtime_unsynced(name: str, token: int | None) -> None:
    """Clear ``name``'s unsynced mark only if ``token`` still matches the latest mark."""
    if not name or token is None:
        return
    current = _PERSONA_RUNTIME_UNSYNCED_TOKENS.get(name)
    if current is not None and current[0] == token:
        _PERSONA_RUNTIME_UNSYNCED.discard(name)
        _PERSONA_RUNTIME_UNSYNCED_TOKENS.pop(name, None)


_chat_sync_host.install_persona_runtime_unsynced_marker(
    mark_persona_runtime_unsynced=lambda name: _mark_persona_runtime_unsynced(name),
    pending_persona_pull_token=_pending_persona_pull_token,
    clear_persona_runtime_unsynced=lambda name, token: _clear_persona_runtime_unsynced(name, token),
)


def _is_same_persona_reselection(
    name: str,
    existing_override: object,
    new_override: dict,
    source: str,
    character_payload: dict,
) -> bool:
    """Return True when a PUT only re-confirms the already active preset.

    Onboarding always takes the full path (it is the first-run flow and owns
    the onboarding state). Any content difference (e.g. profile text built for
    another language), a synced override, or a stale generated prompt that the
    full path would strip all count as a real change.
    """
    if source == "onboarding":
        return False
    if name in _PERSONA_RUNTIME_UNSYNCED:
        return False
    if not isinstance(existing_override, dict) or not isinstance(new_override, dict):
        return False
    if str(existing_override.get("source") or "").strip() in _PERSONA_SOURCES_WITHOUT_SHORTCUT:
        return False
    if _has_stale_generated_persona_prompt(character_payload):
        return False

    def _content(override: dict) -> dict:
        return {
            key: value
            for key, value in override.items()
            if key not in _PERSONA_SELECTION_BOOKKEEPING_KEYS
        }

    return _content(existing_override) == _content(new_override)


async def _has_pending_self_settings_change(name: str) -> bool:
    """Return True if a self_settings change for ``name`` is unfinished or still owes a recent clear.

    That flow clears recent history later, only while the stored override is
    unchanged, so a same-value write in between would cancel the clear. Read
    failures count as pending, which falls back to the full (clearing) path.
    """
    try:
        from main_logic.self_settings.ledger import get_default_ledger

        rows = await get_default_ledger().list_pending_reconciliation()
    except Exception as e:
        logger.warning(f"读取 self_settings 待处理记录失败，人格重选按完整路径处理: {e}")
        return True
    return any(str(row.get("lanlan_name") or "") == name for row in rows)


def _clear_stale_generated_persona_prompt(character_payload: dict) -> None:
    if not isinstance(character_payload, dict):
        return
    stored_prompt = get_reserved(
        character_payload,
        "system_prompt",
        default=None,
        legacy_keys=("system_prompt",),
    )
    if _has_generated_persona_selection_prompt(stored_prompt):
        cleaned_prompt = strip_generated_persona_selection_prompt(stored_prompt)
        if cleaned_prompt:
            set_reserved(character_payload, "system_prompt", cleaned_prompt)
        else:
            delete_reserved(character_payload, "system_prompt")


def _read_theater_retraction_fingerprints_unlocked(recent_path: str) -> dict | None:
    """Read theater retraction and story-forget tombstones under the recent.json lock.

    Returns ``None`` on I/O failure so rollback fails closed on theater entries
    rather than risking resurrecting a forgotten story.
    """
    sidecar = recent_sidecar_path(recent_path, _THEATER_RETRACTIONS_FILENAME)
    try:
        with open(sidecar, "r", encoding="utf-8") as handle:
            raw = handle.read()
    except FileNotFoundError:
        return {"entries": {}, "forgotten": {}}
    except OSError:
        return None
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        return {"entries": {}, "forgotten": {}}
    if not isinstance(payload, dict):
        return {"entries": {}, "forgotten": {}}

    entries_map: dict[str, tuple] = {}
    raw_entries = payload.get("entries")
    if isinstance(raw_entries, list):
        for item in raw_entries:
            if not isinstance(item, dict):
                continue
            req_id = str(item.get("archive_request_id") or "")
            if not req_id:
                continue
            through_attempt = item.get("through_attempt")
            rev = item.get("archive_through_revision")
            entries_map[req_id] = (
                through_attempt
                if isinstance(through_attempt, int) and not isinstance(through_attempt, bool)
                else None,
                str(item.get("story_id") or ""),
                str(item.get("session_id") or ""),
                rev if isinstance(rev, int) and not isinstance(rev, bool) else None,
                item.get("retracted_at"),
            )

    forgotten_map: dict[str, tuple] = {}
    raw_forgotten = payload.get("forgotten_stories")
    if isinstance(raw_forgotten, list):
        for item in raw_forgotten:
            if not isinstance(item, dict):
                continue
            story_id = str(item.get("story_id") or "")
            if not story_id:
                continue
            forgotten_map[story_id] = (
                item.get("forget_marker"),
                item.get("forgotten_at"),
            )

    return {"entries": entries_map, "forgotten": forgotten_map}


def _matches_theater_retraction(meta: dict, retractions) -> bool:
    """Return True if a theater message matches any retraction tombstone."""
    story_id = str(meta.get("story_id") or "")
    session_id = str(meta.get("session_id") or "")
    rev = meta.get("archive_through_revision")
    req_id = str(meta.get("archive_request_id") or "")
    attempt = meta.get("archive_attempt")
    for r_req_id, (through_attempt, r_story, r_session, r_rev, _retracted_at) in retractions:
        matches_request = bool(req_id) and req_id == r_req_id and (
            through_attempt is None
            or not isinstance(attempt, int)
            or isinstance(attempt, bool)
            or attempt <= through_attempt
        )
        matches_episode = (
            bool(r_story)
            and bool(r_session)
            and r_rev is not None
            and story_id == r_story
            and session_id == r_session
            and isinstance(rev, int)
            and not isinstance(rev, bool)
            and rev == r_rev
        )
        if matches_request or matches_episode:
            return True
    return False


def _filter_retracted_theater_messages(
    messages: list,
    before: dict | None,
    now: dict | None,
) -> list:
    """Drop theater entries forgotten or retracted between snapshot and rollback."""
    if not messages:
        return []
    if before is None or now is None:
        return [
            entry for entry in messages
            if message_metadata(entry).get("source") != _THEATER_MEMORY_SOURCE
        ]

    before_forgotten = before["forgotten"]
    newly_forgotten_stories = {
        story_id
        for story_id, fp in now["forgotten"].items()
        if before_forgotten.get(story_id) != fp
    }
    before_entries = before["entries"]
    all_current_retractions = list(now["entries"].items())
    new_retractions = [
        (req_id, fp)
        for req_id, fp in all_current_retractions
        if before_entries.get(req_id) != fp
    ]
    if not newly_forgotten_stories and not new_retractions:
        return list(messages)

    filtered: list = []
    for entry in messages:
        meta = message_metadata(entry)
        if meta.get("source") != _THEATER_MEMORY_SOURCE:
            filtered.append(entry)
            continue
        story_id = str(meta.get("story_id") or "")
        if story_id and story_id in newly_forgotten_stories:
            continue
        session_id = str(meta.get("session_id") or "")
        rev = meta.get("archive_through_revision")
        if not _matches_theater_retraction(meta, new_retractions):
            filtered.append(entry)
            continue
        backup = meta.get(_THEATER_PREVIOUS_EPISODE)
        if isinstance(backup, dict):
            backup_meta = message_metadata(backup)
            backup_story = str(backup_meta.get("story_id") or "")
            backup_session = str(backup_meta.get("session_id") or "")
            backup_rev = backup_meta.get("archive_through_revision")
            if (
                backup_story == story_id
                and backup_session == session_id
                and backup_story not in newly_forgotten_stories
                and isinstance(backup_rev, int)
                and not isinstance(backup_rev, bool)
                and backup_rev > 0
                and isinstance(rev, int)
                and not isinstance(rev, bool)
                and backup_rev < rev
                and not _matches_theater_retraction(backup_meta, all_current_retractions)
            ):
                if isinstance(entry, dict):
                    filtered.append(backup)
                else:
                    restored_objs = messages_from_dict([backup])
                    if restored_objs:
                        filtered.append(restored_objs[0])
    return filtered


async def _clear_character_recent_history_with_snapshot(
    config_manager,
    character_name: str,
) -> dict | None:
    """Atomically snapshot and clear ``recent.json`` inside one file lock.

    When tests monkeypatch ``_clear_character_recent_history``, delegate to the
    patched callable directly with its original 2 positional arguments so test
    doubles observe the exact existing contract.
    """
    if (
        _clear_character_recent_history is not _DEFAULT_CLEAR_CHARACTER_RECENT_HISTORY
        or _crud_module._clear_character_recent_history is not _DEFAULT_CLEAR_CHARACTER_RECENT_HISTORY
    ):
        clear_fn = (
            _clear_character_recent_history
            if _clear_character_recent_history is not _DEFAULT_CLEAR_CHARACTER_RECENT_HISTORY
            else _crud_module._clear_character_recent_history
        )
        await clear_fn(config_manager, character_name)
        return None

    recent_path = Path(config_manager.memory_dir) / character_name / "recent.json"
    expected_generation = capture_recent_generation(recent_path)
    assert_cloudsave_writable(
        config_manager,
        operation="save",
        target=f"memory/{character_name}/recent.json",
    )

    def _snapshot_and_clear() -> dict | None:
        with recent_file_access(
            recent_path, expected_generation=expected_generation
        ) as resolved_path:
            snapshot: dict | None = None
            if os.path.exists(resolved_path):
                try:
                    payload = json.loads(read_recent_text_unlocked(resolved_path))
                except Exception as exc:
                    logger.warning("快照角色近期对话失败，跳过回滚恢复: name=%s err=%s", character_name, exc)
                    payload = None
                if isinstance(payload, list):
                    pending = copy.deepcopy(get_recent_pending_unlocked(resolved_path))
                    if payload or pending:
                        try:
                            retired_before: set[str] | None = set(read_retired_keys_unlocked(resolved_path))
                        except (OSError, ValueError, RecursionError):
                            retired_before = None
                        retractions_before = _read_theater_retraction_fingerprints_unlocked(resolved_path)
                        snapshot = {
                            "payload": payload,
                            "pending": pending,
                            "expected_generation": expected_generation,
                            "retired_before": retired_before,
                            "retractions_before": retractions_before,
                        }
            write_recent_payload_unlocked(resolved_path, [])
            set_recent_pending_unlocked(resolved_path, [])
            if snapshot is not None:
                snapshot["cleared_content_version"] = get_recent_content_version_unlocked(resolved_path)
            return snapshot

    return await asyncio.to_thread(_snapshot_and_clear)


async def _restore_character_recent_history(
    config_manager,
    character_name: str,
    snapshot: dict | None,
) -> None:
    """Restore a pre-clear ``recent.json`` snapshot when a persona update rolls back."""
    if snapshot is None:
        return
    memory_dir = getattr(config_manager, "memory_dir", None)
    if memory_dir is None:
        return
    recent_path = Path(memory_dir) / character_name / "recent.json"
    payload = snapshot["payload"]
    pending = snapshot["pending"]
    expected_generation = snapshot["expected_generation"]
    retired_before = snapshot["retired_before"]
    retractions_before = snapshot.get("retractions_before")
    cleared_content_version = snapshot.get("cleared_content_version")

    def _write_restore() -> None:
        with recent_file_access(
            recent_path, expected_generation=expected_generation
        ) as resolved_path:
            if (
                cleared_content_version is not None
                and get_recent_content_version_unlocked(resolved_path) != cleared_content_version
            ):
                return
            if os.path.exists(resolved_path):
                try:
                    current = json.loads(read_recent_text_unlocked(resolved_path))
                except (OSError, ValueError, RecursionError):
                    current = None
                # Only restore when the file still holds the empty list written by our clear
                # and no newer pending messages have arrived since.
                if current != [] or get_recent_pending_unlocked(resolved_path):
                    return
            retractions_now = _read_theater_retraction_fingerprints_unlocked(resolved_path)
            restored_payload = _filter_retracted_theater_messages(
                payload, retractions_before, retractions_now
            )
            restored_pending = _filter_retracted_theater_messages(
                pending, retractions_before, retractions_now
            )
            if not restored_payload and not restored_pending:
                return
            write_recent_payload_unlocked(resolved_path, restored_payload)
            if restored_pending:
                set_recent_pending_unlocked(resolved_path, restored_pending)
            if retired_before is not None:
                restored_keys = keyed_entry_keys(restored_payload) - retired_before
                if restored_keys:
                    sidecar = recent_sidecar_path(resolved_path, RETIRED_KEYS_FILENAME)
                    if os.path.exists(sidecar):
                        try:
                            retired_now = read_retired_keys_unlocked(resolved_path)
                        except (OSError, ValueError, RecursionError):
                            retired_now = None
                        if retired_now is not None:
                            changed = False
                            for key in restored_keys:
                                if retired_now.pop(key, None) is not None:
                                    changed = True
                            if changed:
                                write_recent_sidecar_unlocked(
                                    resolved_path, RETIRED_KEYS_FILENAME, retired_now
                                )

    try:
        await asyncio.to_thread(_write_restore)
    except Exception as exc:
        logger.error("回滚人格设定时恢复近期对话失败: name=%s err=%s", character_name, exc)


async def _rollback_character_persona_selection_change(
    config_manager,
    previous_characters: dict,
    *,
    name: str = "",
    runtime_touched: bool = False,
    was_runtime_unsynced: bool = True,
    recent_snapshot: dict | None = None,
    preserve_conversation: bool = False,
) -> None:
    await config_manager.asave_characters(previous_characters)
    if name and recent_snapshot is not None:
        await _restore_character_recent_history(config_manager, name, recent_snapshot)
    if not runtime_touched:
        if name and not was_runtime_unsynced:
            _discard_persona_runtime_unsynced(name)
        return
    # The session may already run the new persona. Rebuild it from the restored
    # config so a later same-value request (which skips the refresh) cannot
    # leave the runtime out of sync with the saved settings.
    try:
        await _refresh_session_and_track_runtime_sync(name, previous_characters, preserve_conversation=preserve_conversation)
    except Exception as e:
        logger.error(f"回滚人格设定后重建会话失败: {e}")


async def _refresh_character_session_after_persona_change(name: str, characters: dict, *, preserve_conversation: bool = False) -> bool:
    """Restart the active session and recreate the manager without inheriting a dying reload WS.

    Returns True when the runtime is known to follow the saved config: the
    manager was recreated, or there is none. A retained manager (session still
    starting, or still active because ending it failed) only gets a best-effort
    hot update, so it is reported as not confirmed.
    """
    session_manager = get_session_manager()
    is_current_catgirl = (name == characters.get('当前猫娘', ''))
    mgr = session_manager[name] if is_current_catgirl and name in session_manager else None
    # Recovery must never end a chat which started while the reviewed card was being saved.
    expected_session = getattr(mgr, "session", None) if mgr and not preserve_conversation and mgr.is_active else None
    old_websocket = getattr(mgr, "websocket", None) if mgr is not None else None
    reload_sent = False
    if expected_session is not None:
        reload_sent = bool(await send_reload_page_notice(mgr, "人格设定已更新，页面即将刷新"))
        if reload_sent:
            # The frontend delays location.reload() by ~2.5s after receiving reload_page.
            # Mark reload pending before re-initializing so the new manager does not inherit
            # the dying WebSocket and flush proactive callbacks into the page about to reload.
            ws_lock = getattr(mgr, "websocket_lock", None)
            async with (ws_lock if ws_lock is not None else nullcontext()):
                if getattr(mgr, "websocket", None) in (None, old_websocket):
                    mgr._reload_pending = True
                    mgr._reload_generation = getattr(mgr, "_reload_generation", 0) + 1
        try:
            await mgr.end_session(by_server=True, expected_session=expected_session)
        except Exception as e:
            logger.error(f"结束 session 时出错: {e}")

    initialize_one_character = get_init_one_catgirl()
    manager_before_init = session_manager.get(name)
    refreshed = await initialize_one_character(name, is_new=False)
    manager_after_init = session_manager.get(name)
    runtime_confirmed = refreshed if isinstance(refreshed, bool) else manager_after_init is None or manager_after_init is not manager_before_init
    if reload_sent:
        refreshed_mgr = session_manager.get(name)
        if refreshed_mgr is not None:
            ws_lock = getattr(refreshed_mgr, "websocket_lock", None)
            async with (ws_lock if ws_lock is not None else nullcontext()):
                current_ws = getattr(refreshed_mgr, "websocket", None)
                if old_websocket is not None and current_ws is old_websocket:
                    refreshed_mgr._reload_pending = True
                    refreshed_mgr._reload_generation = (
                        getattr(refreshed_mgr, "_reload_generation", 0) + 1
                    )
                    refreshed_mgr.websocket = None
                elif refreshed_mgr is mgr and current_ws is None:
                    refreshed_mgr._reload_pending = True
                    refreshed_mgr._reload_generation = max(
                        getattr(refreshed_mgr, "_reload_generation", 0), 1
                    )
    return runtime_confirmed


async def _refresh_session_and_track_runtime_sync(name: str, characters: dict, *, preserve_conversation: bool = False) -> bool:
    """Refresh the session and record whether the runtime now follows the saved config.

    The character is marked unsynced before the refresh starts, so an exception
    anywhere (including a failed rollback save afterwards) keeps the shortcuts off.
    """
    _mark_persona_runtime_unsynced(name)
    confirmed = await _refresh_character_session_after_persona_change(name, characters, preserve_conversation=preserve_conversation)
    if confirmed:
        _discard_persona_runtime_unsynced(name)
    return confirmed


@router.get('/persona-presets')
async def list_persona_presets_route(request: Request):
    include_legacy = str(request.query_params.get("include_legacy") or "").strip().lower() in {
        "1",
        "true",
    }
    return _json_no_store_response({
        "success": True,
        "presets": list_persona_presets(
            lang=_get_persona_request_language(request),
            include_legacy=include_legacy,
        ),
    })


@router.get('/persona-onboarding-state')
async def get_persona_onboarding_state():
    config_manager = get_config_manager()
    state = await asyncio.to_thread(load_initial_personality_state, config_manager)
    return _json_no_store_response({
        "success": True,
        "state": state,
    })


@router.post('/persona-onboarding-state')
async def set_persona_onboarding_state(request: Request):
    payload, error_response = await _read_json_object_or_400(request)
    if error_response is not None:
        return error_response
    config_manager = get_config_manager()
    status_in = str((payload or {}).get("status") or "").strip()
    state = await asyncio.to_thread(
        mark_initial_personality_state,
        status_in,
        config_manager=config_manager,
    )
    # Telemetry: key onboarding-funnel step. Use normalized state["status"],
    # never raw request status_in: mark_initial_personality_state reduces status to
    # a small enum (pending / completed / skipped etc.). Clients may send arbitrary status strings,
    # but storage falls back to pending. Raw values would turn arbitrary input into distinct
    # onboarding_step dimensions, polluting funnel slices and consuming instrument-key budgets (same
    # lesson as lanlan_name: raw client input must not enter dimensions) (Codex).
    _norm_status = (state.get("status") if isinstance(state, dict) else None) or "unknown"
    try:
        from utils.instrument import event as _instr_event, counter as _instr_counter
        _instr_event("onboarding_step", status=str(_norm_status)[:32])
        _instr_counter("onboarding_step", status=str(_norm_status)[:32])
    except Exception:
        # Telemetry failure must never affect onboarding endpoints: losing one event is preferable to
        # blocking character selection. Avoid logging too, so import failures cannot flood logs.
        pass
    return {
        "success": True,
        "state": state,
    }


@router.post('/persona-reselect-current')
async def request_current_character_persona_reselect():
    config_manager = get_config_manager()
    characters = await config_manager.aload_characters()
    current_character_name = str(characters.get('当前猫娘') or '').strip()
    if not current_character_name:
        return JSONResponse({'success': False, 'error': '当前没有可用角色'}, status_code=400)

    state = await asyncio.to_thread(
        mark_manual_personality_reselect,
        current_character_name,
        config_manager=config_manager,
    )
    return {
        "success": True,
        "state": state,
    }


@router.delete('/persona-reselect-current')
async def clear_current_character_persona_reselect():
    config_manager = get_config_manager()
    state = await asyncio.to_thread(
        clear_manual_personality_reselect,
        config_manager=config_manager,
    )
    return {
        "success": True,
        "state": state,
    }


def _persona_selection_with_recovery(name: str, card: dict) -> dict:
    from services.chat_sync.builtin_yui import recovery_available
    # Every authoritative preset read/clear carries the recovery state of that same saved card.
    return {"success": True, "selection": _build_persona_selection_payload(card),
            "builtin_recovery_available": recovery_available(name, card)}


@router.get('/character/{name}/persona-selection')
async def get_character_persona_selection(name: str):
    config_manager = get_config_manager()
    characters = await config_manager.aload_characters()
    character_payload = (characters.get('猫娘') or {}).get(name)
    if not isinstance(character_payload, dict):
        return JSONResponse({'success': False, 'error': '角色不存在'}, status_code=404)

    return _json_no_store_response(_persona_selection_with_recovery(name, character_payload))


@router.put('/character/{name}/persona-selection')
async def update_character_persona_selection(name: str, request: Request):
    # Serialize raw persona writes and their rollback with normal card saves and
    # passive sync apply; an old whole-config snapshot must not erase a new edit.
    from utils.character_memory import character_config_mutation_lock
    async with character_config_mutation_lock:
        return await _update_character_persona_selection_serialized(name, request)


async def _update_character_persona_selection_serialized(name: str, request: Request):
    payload, error_response = await _read_json_object_or_400(request)
    if error_response is not None:
        return error_response
    preset_id = str((payload or {}).get("preset_id") or "").strip()
    source = str((payload or {}).get("source") or "").strip()
    raw_prompt_version = (payload or {}).get("prompt_version")
    requested_version: str | None = None
    if raw_prompt_version is not None and str(raw_prompt_version).strip():
        candidate_version = str(raw_prompt_version).strip().lower()
        if candidate_version not in SUPPORTED_PROMPT_VERSIONS:
            return JSONResponse(
                {
                    "success": False,
                    "error_code": "invalid_prompt_version",
                    "error": "Invalid prompt_version; expected 'v1' or 'v2'",
                },
                status_code=400,
            )
        requested_version = candidate_version

    preset = get_persona_preset(preset_id)
    if preset is None:
        return JSONResponse({'success': False, 'error': '无效的人格预设'}, status_code=400)

    config_manager = get_config_manager()
    characters = await config_manager.aload_characters()
    character_payload = (characters.get('猫娘') or {}).get(name)
    if not isinstance(character_payload, dict):
        return JSONResponse({'success': False, 'error': '角色不存在'}, status_code=404)

    current_version = _resolve_character_prompt_version(character_payload)
    selected_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    request_language = _get_persona_payload_request_language(payload, request)
    effective_version = requested_version or current_version
    override_payload = build_persona_override_payload(
        preset_id,
        source=source,
        selected_at=selected_at,
        lang=request_language,
        prompt_version=effective_version,
    )
    if override_payload is None:
        return JSONResponse({'success': False, 'error': '无效的人格预设'}, status_code=400)

    resolved_override_version = str(override_payload.get("prompt_version") or "").strip().lower()
    if (
        (
            (requested_version is not None and requested_version != current_version)
            or (resolved_override_version and resolved_override_version != current_version)
        )
        and _has_custom_system_prompt(character_payload)
    ):
        return JSONResponse(
            {
                "success": False,
                "error_code": "custom_system_prompt_unsupported",
                "error": "Custom system prompt cards do not support v1/v2 switching",
            },
            status_code=400,
        )

    previous_characters = copy.deepcopy(characters)
    existing_override = get_reserved(character_payload, "persona_override", default=None)
    if (
        _is_same_persona_reselection(name, existing_override, override_payload, source, character_payload)
        and not await _has_pending_self_settings_change(name)
    ):
        # Re-confirming the preset that is already active changes nothing the
        # model sees, so keep recent history and the live session; only record
        # the new selection time. ``source`` intentionally keeps how the preset
        # was first chosen.
        refreshed_override = copy.deepcopy(existing_override)
        refreshed_override["selected_at"] = selected_at
        set_reserved(character_payload, "persona_override", refreshed_override)
        try:
            await config_manager.asave_characters(characters)
            if source == "manual_reselect":
                await asyncio.to_thread(
                    clear_manual_personality_reselect,
                    config_manager=config_manager,
                )
        except Exception:
            await _rollback_character_persona_selection_change(config_manager, previous_characters)
            raise
        return {
            "success": True,
            "selection": _build_persona_selection_payload(character_payload),
        }

    set_reserved(character_payload, "persona_override", override_payload)
    _clear_stale_generated_persona_prompt(character_payload)
    runtime_touched = False
    recent_cleared = False
    recent_snapshot: dict | None = None
    was_runtime_unsynced = name in _PERSONA_RUNTIME_UNSYNCED
    # From the first save until a confirmed refresh, the saved persona may not
    # match the live session; keep the shortcuts off for the whole window.
    _mark_persona_runtime_unsynced(name)
    try:
        await config_manager.asave_characters(characters)
        recent_snapshot = await _clear_character_recent_history_with_snapshot(config_manager, name)
        recent_cleared = True
        runtime_touched = True
        await _refresh_session_and_track_runtime_sync(name, characters)
        if source == "manual_reselect":
            await asyncio.to_thread(
                clear_manual_personality_reselect,
                config_manager=config_manager,
            )
        elif source == "onboarding":
            await asyncio.to_thread(
                mark_initial_personality_state,
                "completed",
                config_manager=config_manager,
            )
    except Exception:
        await _rollback_character_persona_selection_change(
            config_manager,
            previous_characters,
            name=name,
            runtime_touched=runtime_touched,
            was_runtime_unsynced=was_runtime_unsynced,
            recent_snapshot=recent_snapshot if recent_cleared else None,
        )
        raise

    return {
        "success": True,
        "selection": _build_persona_selection_payload(character_payload),
    }


@router.delete('/character/{name}/persona-selection')
async def clear_character_persona_selection(name: str):
    # Clearing a preset shares the same raw-settings transaction boundary.
    from utils.character_memory import character_config_mutation_lock
    async with character_config_mutation_lock:
        return await _clear_character_persona_selection_serialized(name)


async def _clear_character_persona_selection_serialized(name: str):
    config_manager = get_config_manager()
    characters = await config_manager.aload_characters()
    character_payload = (characters.get('猫娘') or {}).get(name)
    if not isinstance(character_payload, dict):
        return JSONResponse({'success': False, 'error': '角色不存在'}, status_code=404)

    if (
        get_reserved(character_payload, "persona_override", default=None) is None
        and not _has_stale_generated_persona_prompt(character_payload)
        and name not in _PERSONA_RUNTIME_UNSYNCED
    ):
        # Nothing to clear: the character already follows its card defaults.
        return _persona_selection_with_recovery(name, character_payload)

    previous_characters = copy.deepcopy(characters)
    existing_override = get_reserved(character_payload, "persona_override", default=None)
    preserved_version = _resolve_character_prompt_version(character_payload)
    delete_reserved(character_payload, "persona_override")
    if isinstance(existing_override, dict) and not _has_custom_system_prompt(character_payload):
        if preserved_version == PROMPT_VERSION_V1:
            set_reserved(character_payload, "persona_prompt_version", PROMPT_VERSION_V1)
            stored_prompt = get_reserved(
                character_payload,
                "system_prompt",
                default=None,
                legacy_keys=("system_prompt",),
            )
            if stored_prompt is not None and is_default_prompt(stored_prompt):
                set_reserved(
                    character_payload,
                    "system_prompt",
                    get_lanlan_prompt(version=PROMPT_VERSION_V1),
                )
        elif get_reserved(character_payload, "persona_prompt_version", default=None) == PROMPT_VERSION_V1:
            set_reserved(character_payload, "persona_prompt_version", PROMPT_VERSION_V2)
            stored_prompt = get_reserved(
                character_payload,
                "system_prompt",
                default=None,
                legacy_keys=("system_prompt",),
            )
            if stored_prompt is not None and is_default_prompt(stored_prompt):
                set_reserved(
                    character_payload,
                    "system_prompt",
                    get_lanlan_prompt(version=PROMPT_VERSION_V2),
                )
    _clear_stale_generated_persona_prompt(character_payload)
    runtime_touched = False
    recent_cleared = False
    recent_snapshot: dict | None = None
    was_runtime_unsynced = name in _PERSONA_RUNTIME_UNSYNCED
    # From the first save until a confirmed refresh, the saved persona may not
    # match the live session; keep the shortcuts off for the whole window.
    _mark_persona_runtime_unsynced(name)
    try:
        await config_manager.asave_characters(characters)
        recent_snapshot = await _clear_character_recent_history_with_snapshot(config_manager, name)
        recent_cleared = True
        runtime_touched = True
        await _refresh_session_and_track_runtime_sync(name, characters)
    except Exception:
        await _rollback_character_persona_selection_change(
            config_manager,
            previous_characters,
            name=name,
            runtime_touched=runtime_touched,
            was_runtime_unsynced=was_runtime_unsynced,
            recent_snapshot=recent_snapshot if recent_cleared else None,
        )
        raise

    return _persona_selection_with_recovery(name, character_payload)


@router.get('/character/{name}/persona-prompt-version')
async def get_character_persona_prompt_version(name: str):
    """Return the character card's current v1/v2 prompt version metadata."""
    config_manager = get_config_manager()
    characters = await config_manager.aload_characters()
    character_payload = (characters.get('猫娘') or {}).get(name)
    if not isinstance(character_payload, dict):
        return JSONResponse(
            {"success": False, "error_code": "character_not_found", "error": "Character not found"},
            status_code=404,
        )
    from services.chat_sync.builtin_yui import recovery_available, recovery_preview
    recovery = recovery_preview(name, character_payload)
    return _json_no_store_response({
        **({"builtin_recovery": recovery} if recovery else {}),
        **({"builtin_recovery_available": True} if recovery or recovery_available(name, character_payload) else {}),
        "success": True,
        "selection": _build_persona_selection_payload(character_payload),
    })


@router.post('/character/{name}/restore-builtin-yui')
async def restore_builtin_yui(name: str, request: Request):
    """Apply only the explicitly reviewed card; recovery never clears chat or recent memory."""
    from services.chat_sync.builtin_yui import recovery_preview, restore_native
    from utils.character_memory import character_config_mutation_lock

    body, error = await _read_json_object_or_400(request)
    if error is not None:
        return error
    async with character_config_mutation_lock:
        config = get_config_manager()
        characters = await config.aload_characters()
        card = characters.get("猫娘", {}).get(name)
        preview = recovery_preview(name, card) if isinstance(card, dict) else None
        if not preview or preview["proof"] != body.get("proof"):
            return JSONResponse({"success": False, "error_code": "character_profile_changed"}, status_code=409)
        manager = (get_session_manager() or {}).get(name)
        # Recovery must rebuild the persona. Even a silent active session retains its old manager.
        if getattr(manager, "is_active", False) or getattr(manager, "is_starting", False) or _chat_sync_host.conversation_busy(manager):
            return JSONResponse({"success": False, "error_code": "character_profile_busy"}, status_code=423)
        previous = copy.deepcopy(characters)
        restore_native(card, preview["locale"])
        await config.asave_characters(characters)
        try:
            confirmed = await _refresh_session_and_track_runtime_sync(name, characters, preserve_conversation=True)
        except Exception:
            await _rollback_character_persona_selection_change(config, previous, name=name, runtime_touched=True, preserve_conversation=True)
            raise
        if not confirmed:
            await _rollback_character_persona_selection_change(config, previous, name=name, runtime_touched=True, preserve_conversation=True)
            return JSONResponse({"success": False, "error_code": "character_profile_busy"}, status_code=423)
        return {"success": True, "selection": _build_persona_selection_payload(card)}


@router.put('/character/{name}/persona-prompt-version')
async def update_character_persona_prompt_version(name: str, request: Request):
    """Toggle a character card between v2 (default) and v1 (legacy) built-in persona prompts."""
    from utils.character_memory import character_config_mutation_lock
    async with character_config_mutation_lock:
        return await _update_character_persona_prompt_version_serialized(name, request)


async def _update_character_persona_prompt_version_serialized(name: str, request: Request):
    payload, error_response = await _read_json_object_or_400(request)
    if error_response is not None:
        return error_response

    raw_version = str((payload or {}).get("prompt_version") or "").strip().lower()
    if raw_version not in SUPPORTED_PROMPT_VERSIONS:
        return JSONResponse(
            {
                "success": False,
                "error_code": "invalid_prompt_version",
                "error": "Invalid prompt_version; expected 'v1' or 'v2'",
            },
            status_code=400,
        )

    config_manager = get_config_manager()
    characters = await config_manager.aload_characters()
    character_payload = (characters.get('猫娘') or {}).get(name)
    if not isinstance(character_payload, dict):
        return JSONResponse(
            {"success": False, "error_code": "character_not_found", "error": "Character not found"},
            status_code=404,
        )

    if _has_custom_system_prompt(character_payload):
        return JSONResponse(
            {
                "success": False,
                "error_code": "custom_system_prompt_unsupported",
                "error": "Custom system prompt cards do not support v1/v2 switching",
            },
            status_code=400,
        )

    override = get_reserved(character_payload, "persona_override", default=None)
    if isinstance(override, dict):
        preset_id = str(override.get("preset_id") or "").strip()
        if not preset_id or get_persona_preset(preset_id) is None:
            return JSONResponse(
                {
                    "success": False,
                    "error_code": "preset_prompt_version_unsupported",
                    "error": "This persona preset is not available locally for version switching",
                },
                status_code=400,
            )
        if raw_version == "v1" and not preset_supports_v1_fallback(preset_id):
            return JSONResponse(
                {
                    "success": False,
                    "error_code": "v1_fallback_unsupported",
                    "error": "This persona preset does not have a v1 version",
                },
                status_code=400,
            )

    current_version = _resolve_character_prompt_version(character_payload)
    if (
        current_version == raw_version
        and not _has_stale_generated_persona_prompt(character_payload)
        and name not in _PERSONA_RUNTIME_UNSYNCED
        and not await _has_pending_self_settings_change(name)
    ):
        return {
            "success": True,
            "selection": _build_persona_selection_payload(character_payload),
        }

    previous_characters = copy.deepcopy(characters)
    request_language = _get_persona_payload_request_language(payload, request)
    if isinstance(override, dict):
        updated_override = copy.deepcopy(override)
        preset_id = str(updated_override.get("preset_id") or "").strip()
        refreshed_guidance = get_persona_prompt_guidance(
            preset_id,
            lang=request_language,
            version=raw_version,
        )
        if not refreshed_guidance:
            return JSONResponse(
                {
                    "success": False,
                    "error_code": "preset_prompt_version_unsupported",
                    "error": "This persona preset is not available locally for version switching",
                },
                status_code=400,
            )
        updated_override["prompt_version"] = raw_version
        updated_override["prompt_guidance"] = refreshed_guidance
        if updated_override.get("source") == "chat_sync":
            updated_override["source"] = "user_selection"
        set_reserved(character_payload, "persona_override", updated_override)
        set_reserved(character_payload, "persona_prompt_version", raw_version)
    else:
        set_reserved(character_payload, "persona_prompt_version", raw_version)
        stored_prompt = get_reserved(
            character_payload,
            "system_prompt",
            default=None,
            legacy_keys=("system_prompt",),
        )
        if stored_prompt is None or is_default_prompt(stored_prompt):
            set_reserved(
                character_payload,
                "system_prompt",
                get_lanlan_prompt(lang=request_language, version=raw_version),
            )

    # An explicit selector change also applies to an unchanged, separately imported base.
    reference = get_reserved(character_payload, "synced_yui_reference")
    if isinstance(reference, dict) and reference.get("version") in SUPPORTED_PROMPT_VERSIONS:
        set_reserved(character_payload, "synced_yui_reference", "version", raw_version)

    _clear_stale_generated_persona_prompt(character_payload)
    runtime_touched = False
    recent_cleared = False
    recent_snapshot: dict | None = None
    was_runtime_unsynced = name in _PERSONA_RUNTIME_UNSYNCED
    _mark_persona_runtime_unsynced(name)
    try:
        await config_manager.asave_characters(characters)
        recent_snapshot = await _clear_character_recent_history_with_snapshot(config_manager, name)
        recent_cleared = True
        runtime_touched = True
        await _refresh_session_and_track_runtime_sync(name, characters)
    except Exception:
        await _rollback_character_persona_selection_change(
            config_manager,
            previous_characters,
            name=name,
            runtime_touched=runtime_touched,
            was_runtime_unsynced=was_runtime_unsynced,
            recent_snapshot=recent_snapshot if recent_cleared else None,
        )
        raise

    return {
        "success": True,
        "selection": _build_persona_selection_payload(character_payload),
    }
