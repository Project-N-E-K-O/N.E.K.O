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

"""REST router and L3 host wiring for the self-settings engine.

Endpoints (no trailing slashes):
- ``GET  /api/self-settings/changes``
- ``POST /api/self-settings/changes/{change_id}/retry-backup-cleanup``
- ``POST /api/self-settings/changes/{change_id}/rollback``
- ``GET  /api/self-settings/questions``
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from main_logic.self_settings import cards
from main_logic.self_settings.ledger import get_default_ledger
from main_logic.self_settings.service import (
    add_preset_change_genders,
    configure_host,
    mutation_warning_flags,
    persona_backup_cleanup_pending,
    retry_persona_backup_cleanup,
    rollback_change,
)
from main_routers.local_access import (
    is_local_or_instance_authorized_request,
    validate_local_browser_request,
)
from main_routers.shared_state import (
    get_config_manager,
    get_init_one_catgirl,
    get_initialize_character_data,
    get_session_manager,
)
from utils.language_utils import get_global_language_full
from utils.logger_config import get_module_logger

router = APIRouter(prefix="/api/self-settings", tags=["self-settings"])
logger = get_module_logger(__name__, "Main")


def _install_self_settings_host_hooks() -> None:
    """Install late-binding L3 router helpers into the L2 self-settings engine."""

    async def _apply_noise_reduction(enabled: bool) -> None:
        from main_routers.config_router import preferences as _cfg_prefs

        await _cfg_prefs._apply_noise_reduction_if_current(enabled)

    def _get_ui_lang_lock() -> Any:
        from main_routers.config_router import language as _cfg_lang

        return _cfg_lang._UI_LANGUAGE_SYNC_LOCK

    async def _persist_ui_language(normalized: str) -> Any:
        from main_routers.config_router import language as _cfg_lang

        return await _cfg_lang._persist_ui_language_and_sync(normalized)

    _unset_expected = object()

    async def _apply_char_language(
        name: str,
        language: str,
        *,
        expected_language: object = _unset_expected,
        expected_character_uid: str | None = None,
    ) -> dict[str, Any]:
        from main_routers.characters_router import language_preference as _char_lang

        kwargs: dict[str, Any] = {}
        if expected_language is not _unset_expected:
            kwargs["expected_language"] = expected_language
        if expected_character_uid is not None:
            kwargs["expected_character_uid"] = expected_character_uid
        return await _char_lang.apply_character_language_preference(
            name,
            language,
            **kwargs,
        )

    async def _read_char_language(name: str) -> str | None:
        from main_routers.characters_router import language_preference as _char_lang

        lang, _order = await _char_lang._read_durable_locale(name)
        return lang

    async def _refresh_voice(
        name: str,
        session_manager: dict[str, Any],
        is_current_catgirl: bool,
        old_voice_id: str,
        voice_id: str,
        *,
        cleared: bool = False,
    ) -> dict[str, Any]:
        from main_routers.characters_router import voice_registry as _voice_registry

        return await _voice_registry._refresh_character_voice(
            name,
            session_manager,
            is_current_catgirl,
            old_voice_id,
            voice_id,
            cleared=cleared,
        )

    def _voice_starting(name: str, characters: dict[str, Any], session_manager: dict[str, Any]) -> bool:
        from main_routers.characters_router import voice_registry as _voice_registry

        return bool(
            _voice_registry._is_current_catgirl_voice_session_starting(
                name, characters, session_manager
            )
        )

    async def _send_reload(
        mgr: Any,
        message: str,
        message_code: str | None = None,
    ) -> bool:
        from main_routers.characters_router import notify as _char_notify

        return bool(
            await _char_notify.send_reload_page_notice(
                mgr,
                message,
                message_code=message_code,
            )
        )

    async def _clear_recent(
        config_manager: Any,
        name: str,
        *,
        expected_generation: tuple[str, int] | None = None,
        retire_context: str | None = None,
    ) -> None:
        from main_routers.characters_router import crud as _char_crud

        await _char_crud._clear_character_recent_history(
            config_manager,
            name,
            expected_generation=expected_generation,
            retire_context=retire_context,
        )

    def _append_rename_event(profile: dict[str, Any], old_name: str, new_name: str) -> None:
        from main_routers.characters_router import crud as _char_crud

        _char_crud._append_profile_rename_event(profile, old_name, new_name)

    def _get_ugc_lock() -> Any:
        from main_routers import workshop_router as _workshop

        return _workshop._ugc_sync_lock

    def _get_session_manager() -> Any:
        return get_session_manager()

    def _get_config_manager() -> Any:
        return get_config_manager()

    def _get_init_one_catgirl() -> Any:
        return get_init_one_catgirl()

    def _get_initialize_character_data() -> Any:
        return get_initialize_character_data()

    configure_host(
        get_session_manager=_get_session_manager,
        get_config_manager=_get_config_manager,
        get_init_one_catgirl=_get_init_one_catgirl,
        get_initialize_character_data=_get_initialize_character_data,
        apply_noise_reduction_if_current=_apply_noise_reduction,
        ui_language_sync_lock=_get_ui_lang_lock,
        persist_ui_language_and_sync=_persist_ui_language,
        apply_character_language_preference=_apply_char_language,
        read_character_language_preference=_read_char_language,
        refresh_character_voice=_refresh_voice,
        is_voice_session_starting=_voice_starting,
        send_reload_page_notice=_send_reload,
        clear_character_recent_history=_clear_recent,
        append_profile_rename_event=_append_rename_event,
        ugc_sync_lock=_get_ugc_lock,
    )


_install_self_settings_host_hooks()


def _guard_request(request: Request, *, changes: bool = False) -> JSONResponse | None:
    """Refuse a request that is not the user's own; one that ``changes`` something also brings JSON and the token of this launch.

    The console asks for changes through the plugin server, which adds the token (``console_proxy``).
    """
    if not is_local_or_instance_authorized_request(request):
        return JSONResponse(
            {"success": False, "code": "local_access_required", "error": "Forbidden: local access only"},
            status_code=403,
        )
    rejection = validate_local_browser_request(request, require_json=changes)
    if rejection is not None:
        status_code, code, message = rejection
        return JSONResponse(
            {"success": False, "code": code, "error": message},
            status_code=status_code,
        )
    if changes:
        from main_routers.system_router import _shared as system_shared

        if not system_shared._is_valid_local_csrf_token(
            request.headers.get(system_shared._AUTOSTART_CSRF_HEADER, "")
        ):
            return JSONResponse(
                {"success": False, "code": "csrf_validation_failed", "error": "Request could not be verified"},
                status_code=403,
            )
    return None


@router.get("/changes")
async def list_self_settings_changes(
    request: Request,
    limit: int = 50,
    lanlan_name: str | None = None,
    status: str | None = None,
):
    """List recent self-settings changes stored in the local SQLite ledger."""
    denied = _guard_request(request)
    if denied is not None:
        return denied
    safe_limit = max(1, min(int(limit), 500))
    changes = await get_default_ledger().list_changes(
        limit=safe_limit,
        character_name=(lanlan_name or "").strip() or None,
        status=(status or "").strip() or None,
    )
    for change in changes:
        if persona_backup_cleanup_pending(change):
            change["recovery_backup_cleanup_pending"] = True
    await add_preset_change_genders(changes)
    return {"success": True, "changes": changes}


@router.post("/changes/{change_id}/retry-backup-cleanup")
async def retry_self_settings_backup_cleanup(change_id: str, request: Request):
    """Retry a pending persona cleanup by change ID. The server owns the entire selection."""
    denied = _guard_request(request, changes=True)
    if denied is not None:
        return denied
    try:
        payload = await request.json()
    except ValueError:
        payload = None
    if payload != {}:
        return JSONResponse({"success": False, "code": "expected_empty_object"}, status_code=400)
    result = await retry_persona_backup_cleanup(change_id)
    status_code = result.pop("status_code", 200)
    return JSONResponse(result, status_code=status_code)


@router.get("/questions")
async def list_self_settings_questions(request: Request):
    """List currently waiting self-settings confirmation cards (works with NekoPower off)."""
    denied = _guard_request(request)
    if denied is not None:
        return denied
    return {"success": True, "questions": cards.waiting_rows()}


@router.post("/changes/{change_id}/rollback")
async def rollback_self_settings_change(change_id: str, request: Request):
    """Roll back a previously recorded self-settings change, returning 409 on drift unless forced."""
    denied = _guard_request(request, changes=True)
    if denied is not None:
        return denied

    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(
            {"success": False, "code": "invalid_json", "error": "Request body must be valid JSON"},
            status_code=400,
        )
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        return JSONResponse(
            {"success": False, "code": "invalid_json", "error": "Request body must be a JSON object"},
            status_code=400,
        )

    force_raw = payload.get("force", False)
    if not isinstance(force_raw, bool):
        return JSONResponse(
            {"success": False, "code": "invalid_force", "error": "force must be a boolean"},
            status_code=400,
        )

    try:
        lang = get_global_language_full()
    except Exception:
        lang = "zh-CN"

    result = await rollback_change(
        change_id,
        force=force_raw,
        lang=lang,
    )
    status_code = int(result.get("status_code") or (200 if result.get("success") else 500))
    if result.get("success"):
        resp = {
            "success": True,
            "change": result["change"],
            "reverted_change": result["reverted_change"],
        }
        resp.update(mutation_warning_flags(result))
        return resp
    if status_code == 409 and result.get("code") == "setting_drifted":
        return JSONResponse(
            {
                "success": False,
                "code": "setting_drifted",
                "current_value": result.get("current_value"),
                "expected_value": result.get("expected_value"),
            },
            status_code=409,
        )
    return JSONResponse(
        {
            "success": False,
            "code": str(result.get("code") or "rollback_failed"),
        },
        status_code=status_code,
    )
