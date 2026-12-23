"""Framework-free domain orchestration for applying installed Market model selections.

Sunk out of ``main_routers/model_market_application.py``. Builds character-save
payloads, evaluates already-active no-op detection and role commit guards,
verifies local/Steam installations off the event loop, and finalizes launch
state transitions without importing ``fastapi``, ``starlette``,
``main_routers``, ``main_logic``, or ``app``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import unquote

from utils.config_manager import get_reserved

from .market import Launch
from .paths import WorkshopError
from .runtime import installed_selection
from .tasks import _drain_sync


def build_apply_payload(launch: Launch) -> dict[str, Any]:
    """Build the character-avatar update payload for an installed launch selection."""
    if launch.phase != "installed" or not launch.result:
        raise WorkshopError("model_market_not_installed")
    result = launch.result
    kind = result["model_format"]
    payload: dict[str, Any] = (
        {"model_type": "live2d", "live2d": result["name"]}
        if kind == "live2d"
        else {"model_type": "live3d", kind: result["url"]}
    )
    if launch.steam_id:
        # A source-qualified URL and item ID keep same-named assets in different libraries distinct.
        payload["item_id"] = launch.steam_id
        if kind == "live2d":
            payload["live2d"] = result["url"]
        elif kind == "mmd" and launch.steam_install:
            entry = launch.steam_install.entry
            # MMD preferences use the raw model path. Its renderer also accepts old escaped URLs,
            # so a filename containing a literal %xx must keep its escaped representation.
            if unquote(entry) == entry:
                payload["mmd"] = f"/workshop/{launch.steam_id}/{entry}"
    return payload


def is_selection_already_active(
    launch: Launch,
    characters: Mapping[str, Any],
    payload: Mapping[str, Any],
    *,
    normalize_live2d_catalog_path: Callable[[Any], str],
) -> bool:
    """Return True when the target role already uses this exact model and asset source."""
    result = launch.result or {}
    kind = result["model_format"]
    avatar = get_reserved(characters["猫娘"][launch.name], "avatar", default={})
    active = avatar.get("model_type") == ("live2d" if kind == "live2d" else "live3d")
    active = active and (kind == "live2d" or avatar.get("live3d_sub_type") == kind)
    current_path = avatar.get(kind, {}).get("model_path")
    # Live2D persistence deliberately strips the URL prefix; use its existing
    # catalog normalization while retaining the source check against name collisions.
    if kind == "live2d":
        normalized = normalize_live2d_catalog_path(current_path)
        if isinstance(current_path, str) and (
            current_path.startswith("/") or "://" in current_path
        ):
            normalized = unquote(normalized)
        # The existing API also persists a bare managed directory identity.
        same_path = normalized in {
            result["name"],
            unquote(normalize_live2d_catalog_path(result["url"])),
        }
    elif launch.steam_id and kind == "mmd":
        # An earlier client may already have saved the URL for this same selection.
        same_path = current_path in (payload["mmd"], result["url"])
    else:
        same_path = current_path == (
            unquote(result["url"])
            if launch.steam_id and kind == "vrm"
            else result["url"]
        )
    if launch.steam_id:
        same_source = (
            avatar.get("asset_source") == "steam_workshop"
            and str(avatar.get("asset_source_id")) == launch.steam_id
        )
        if kind == "live2d":
            same_path = normalized == unquote(
                normalize_live2d_catalog_path(result["url"])
            )
    else:
        same_source = avatar.get("asset_source") == "local_imported"
    return bool(active and same_source and same_path)


def finalize_apply_outcome(
    launch: Launch,
    data: Mapping[str, Any],
) -> dict[str, Any]:
    """Update launch state from the character-save response and return its public receipt."""
    if not data.get("success"):
        if launch.phase == "saved":
            # Runtime refresh failed after persistence; never claim rollback or
            # overwrite a newer binding by trying to "undo" this real save.
            launch.error = "model_market_refresh_failed"
            return launch.public()
        code = data.get("error_code") or "model_market_apply_failed"
        if code != "market_auth_pending":
            launch.phase = "blocked"
        raise WorkshopError(code)
    if launch.phase != "completed":
        launch.phase = "saved"
    return launch.public()


async def apply_installed_selection(
    config: Any,
    launch: Launch,
    *,
    normalize_live2d_catalog_path: Callable[[Any], str],
    is_voice_busy: Callable[[str, Mapping[str, Any]], bool],
    save_character_avatar: Callable[..., Awaitable[Mapping[str, Any]]],
    verify_steam_install: Callable[[Launch], Any] | None = None,
    installed_selection_cm: Callable[..., Any] = installed_selection,
    drain_sync: Callable[[Callable[[], Any]], Awaitable[Any]] = _drain_sync,
) -> dict[str, Any]:
    """Coordinate off-loop installation verification, role commit gate, and avatar save."""
    payload = build_apply_payload(launch)
    result = launch.result

    def check_role(characters: Mapping[str, Any]) -> bool:
        # The original save calls this inside its lock. A no-op selection must
        # not write configuration, reset model settings or refresh the runtime.
        if is_selection_already_active(
            launch,
            characters,
            payload,
            normalize_live2d_catalog_path=normalize_live2d_catalog_path,
        ):
            launch.result = {**result, "already_active": True}
            launch.phase = "completed"
            return True
        if is_voice_busy(launch.name, characters):
            raise WorkshopError("model_market_voice_busy")
        # This is the role commit gate, distinct from the installer's file gate.
        # Cancellation after this point reports the real save result, not rollback.
        launch.phase = "applying"
        return False

    async def guard(actual: Any, characters: Mapping[str, Any]) -> bool:
        if actual is not config:
            raise WorkshopError("model_market_target_changed")

        async def commit_gate() -> bool:
            launch.check(config, characters)
            return check_role(characters)

        loop = asyncio.get_running_loop()

        def verify() -> bool:
            # The worker owns the lifecycle lock through the small Main gate;
            # release it before the original asynchronous character save.
            if launch.steam_id:
                if verify_steam_install is not None:
                    verify_steam_install(launch)
                else:
                    from . import steam as _steam

                    _steam.verify_install(launch)
                return asyncio.run_coroutine_threadsafe(commit_gate(), loop).result()
            with installed_selection_cm(config, result):
                return asyncio.run_coroutine_threadsafe(commit_gate(), loop).result()

        return await drain_sync(verify)

    data = await save_character_avatar(
        name=launch.name,
        payload=payload,
        guard=guard,
        verified_steam_entry=launch.steam_install.entry if launch.steam_install else None,
        on_saved=lambda: launch.saved(config),
    )
    return finalize_apply_outcome(launch, data)
