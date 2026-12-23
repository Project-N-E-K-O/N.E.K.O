"""Thin adapter applying an installed Market selection via the character-save route.

Domain payload construction, already-active no-op detection, off-loop
verification, and launch state transitions live in
``services.model_workshop.application``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from starlette.requests import Request

from services.model_workshop.application import (
    apply_installed_selection,
    build_apply_payload,
    finalize_apply_outcome,
    is_selection_already_active,
)
from services.model_workshop.market import Launch
from services.model_workshop.paths import WorkshopError
from services.model_workshop.runtime import installed_selection
from services.model_workshop.tasks import _drain_sync
from utils.config_manager import get_reserved


def _is_catgirl_voice_busy(name: str, characters: Mapping[str, Any]) -> bool:
    """Use the same voice/start predicates as the existing voice-status API."""
    from main_logic.omni_realtime_client import OmniRealtimeClient
    from main_routers import shared_state
    from main_routers.characters_router.voice_registry import (
        _is_current_catgirl_voice_session_starting,
    )

    managers = shared_state.get_session_manager()
    manager = managers.get(name)
    return bool(
        _is_current_catgirl_voice_session_starting(name, characters, managers)
        or (
            manager
            and manager.is_active
            and (manager.input_mode == "audio" or isinstance(manager.session, OmniRealtimeClient))
        )
    )


async def _save_character_avatar(
    *,
    name: str,
    payload: Mapping[str, Any],
    guard: Any,
    verified_steam_entry: str | None,
    on_saved: Any,
) -> dict[str, Any]:
    """Invoke the original ``update_catgirl_l2d`` handler with an in-process guard."""
    from main_routers.characters_router import live2d_models as models

    raw = json.dumps(payload).encode()

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    request = Request(
        {
            "type": "http", "method": "PUT", "path": "/", "query_string": b"", "headers": [],
            "state": {
                "model_workshop_guard": guard,
                "verified_steam_entry": verified_steam_entry,
                "model_workshop_saved": on_saved,
            },
        },
        receive,
    )
    response = await models.update_catgirl_l2d(name, request)
    return json.loads(response.body)


async def apply_installed(config, launch: Launch):
    """Apply an installed Market selection through the original character-save lock."""
    from main_routers.characters_router import live2d_models as models

    return await apply_installed_selection(
        config,
        launch,
        normalize_live2d_catalog_path=models._normalize_live2d_catalog_path,
        is_voice_busy=_is_catgirl_voice_busy,
        save_character_avatar=_save_character_avatar,
        installed_selection_cm=installed_selection,
        drain_sync=_drain_sync,
    )


__all__ = [
    "Launch", "WorkshopError", "apply_installed", "build_apply_payload",
    "finalize_apply_outcome", "get_reserved", "installed_selection",
    "is_selection_already_active",
]
