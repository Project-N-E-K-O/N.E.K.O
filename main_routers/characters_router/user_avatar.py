"""The user's own avatar, shown in "My Profile", in chat and in exported chats.

Display only and local to this machine: it is not part of the profile card, so
it never reaches the model and does not follow cloud saves.
"""

import asyncio
import json
from pathlib import Path

from fastapi import Request
from fastapi.responses import Response

from config import get_character_gender_kind
from main_routers.shared_state import get_config_manager
from main_routers.system_router._shared import _validate_local_mutation_request
from utils.asyncio_retirement import await_completion_with_cancel
from utils.character_memory import character_config_mutation_lock
from utils.chat_avatar_connections import notify_user_avatar_changed
from utils.chat_avatar_store import NORMALIZED_MAX_BYTES, ChatAvatarError, limits, normalize_png
from utils.cloudsave_runtime import MaintenanceModeError, cloudsave_writable_transaction
from utils.config_manager.storage_roots import chat_avatar_directory
from utils.user_avatar_store import (
    PRESETS, SOURCE_MAX_PIXELS, read_record, read_uploaded_png, resolve_url, write_record,
)

from ._shared import _json_no_store_response, logger, router
from .chat_avatar import _bounded_body, _check_root, _error_response

_IMAGE_PATH = "/api/characters/master/avatar/image"


def _gender_kind(config_manager) -> str:
    characters = config_manager.load_characters()
    return get_character_gender_kind(characters.get("主人") if isinstance(characters, dict) else None)


def _payload(record: dict, gender_kind: str) -> dict:
    image_url = f"{_IMAGE_PATH}?v={record['image_id']}" if record["data_url"] else ""
    return {
        "success": True,
        "revision": record["revision"],
        "choice": record["choice"],
        "url": resolve_url(record, gender_kind, image_url),
        "custom_url": image_url,
        "presets": [{"id": key, "url": url} for key, url in PRESETS.items()],
        "limits": {**limits(), "source_max_pixels": SOURCE_MAX_PIXELS},
    }


def _read(config_manager, expected_root):
    _check_root(config_manager, expected_root)
    return _payload(read_record(chat_avatar_directory(config_manager)), _gender_kind(config_manager))


def _commit(config_manager, expected_root, change):
    # Read before writing: a failure after the write would report a saved choice as lost.
    gender_kind = _gender_kind(config_manager)
    try:
        with cloudsave_writable_transaction(config_manager, operation="user_avatar"):
            _check_root(config_manager, expected_root)
            record = write_record(chat_avatar_directory(config_manager), **change)
    except OSError as exc:
        raise ChatAvatarError("user_avatar_write_failed", 503) from exc
    return _payload(record, gender_kind)


async def broadcast_user_avatar_changed(revision: str) -> None:
    try:
        await notify_user_avatar_changed(revision)
    except Exception as exc:
        logger.warning("User avatar change notification failed: %s", type(exc).__name__)


async def _save(request: Request, read_change):
    security_error = _validate_local_mutation_request(request, error_defaults={"success": False})
    if security_error is not None:
        return security_error
    try:
        config_manager = get_config_manager()
        expected_root = Path(config_manager.app_docs_dir)
        change = await read_change()
        async with character_config_mutation_lock:
            # A disconnecting client must not release the fences while the worker is still writing.
            payload, write_cancelled = await await_completion_with_cancel(
                asyncio.to_thread(_commit, config_manager, expected_root, change))
        # What reached the disk is always announced: the page that asked may be gone and cannot do it.
        _, announce_cancelled = await await_completion_with_cancel(broadcast_user_avatar_changed(payload["revision"]))
        if write_cancelled or announce_cancelled:
            raise asyncio.CancelledError
        return _json_no_store_response(payload)
    except (ChatAvatarError, MaintenanceModeError) as exc:
        return _error_response(exc)


@router.get("/master/avatar")
async def get_user_avatar():
    try:
        config_manager = get_config_manager()
        expected_root = Path(config_manager.app_docs_dir)
        return _json_no_store_response(await asyncio.to_thread(_read, config_manager, expected_root))
    except (ChatAvatarError, MaintenanceModeError) as exc:
        return _error_response(exc)


@router.get("/master/avatar/image")
async def get_user_avatar_image(v: str = ""):
    try:
        stored = await asyncio.to_thread(read_uploaded_png, chat_avatar_directory(get_config_manager()))
    except ChatAvatarError as exc:
        return _error_response(exc)
    if stored is None:
        return _error_response(ChatAvatarError("user_avatar_image_missing", 404))
    picture, image_id = stored
    # Every place shows the user's current avatar, so an address from before a replacement still gets the new
    # picture, but nobody may keep that picture under the old address.
    return Response(picture, media_type="image/png", headers={
        "Cache-Control": "private, max-age=86400" if v == image_id else "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@router.put("/master/avatar")
async def put_user_avatar_choice(request: Request):
    async def read_change():
        try:
            data = json.loads(await _bounded_body(request, 4096))
        except (ValueError, RecursionError) as exc:
            raise ChatAvatarError("user_avatar_invalid_request", 400) from exc
        if not isinstance(data, dict) or set(data) != {"choice"} or not isinstance(data["choice"], str):
            raise ChatAvatarError("user_avatar_invalid_request", 400)
        return {"choice": data["choice"]}

    return await _save(request, read_change)


@router.put("/master/avatar/image")
async def put_user_avatar_image(request: Request):
    """The body is the cropped square PNG itself; the page crops before sending."""
    async def read_change():
        payload = await _bounded_body(request, NORMALIZED_MAX_BYTES)
        return {"data_url": await asyncio.to_thread(normalize_png, payload)}

    return await _save(request, read_change)


@router.delete("/master/avatar/image")
async def delete_user_avatar_image(request: Request, v: str = ""):
    """``v`` is the id from the picture's address: the one the user agreed to delete."""
    async def read_change():
        return {"drop_image": v}

    return await _save(request, read_change)
