"""Theater stage media routes: ``/api/theater-numeric/stage/*``.

Part of the Numeric v2 theater router (``numeric_theater_router`` includes this
router). The curtain uses them for generated scene backgrounds, music and
illustrations, the user's source consent and per-model expression bindings. Work runs
in process (``services.theater.stage_media``); the synchronous service entry points are
called through ``asyncio.to_thread`` and long jobs run on the service's own threads.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse

from main_routers.shared_state import get_config_manager
from main_routers.system_router._shared import _validate_local_mutation_request

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/stage", tags=["theater-numeric-v2"])

# Largest accepted JSON body (scene text is capped at 600 characters, bindings at a few KB).
MAX_STAGE_BODY_BYTES = 64 * 1024
_FILE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
_FILE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".webp": "image/webp", ".ogg": "audio/ogg"}
_CSRF_ERROR = {"ok": False, "reason": "csrf_validation_failed"}

_service = None
_service_lock = threading.Lock()


def _stage_service():
    """The one in-process StageMediaService (created on first use)."""
    global _service
    with _service_lock:
        if _service is None:
            from services.theater.stage_media.service import StageMediaService

            _service = StageMediaService(lambda: get_config_manager())
        return _service


def _shutdown_stage_media() -> None:
    """Take down every ACE / ffmpeg process tree the stage started."""
    if _service is None:
        return
    try:
        from services.theater.stage_media.service import shutdown

        shutdown()
    except Exception:  # noqa: BLE001
        logger.warning("theater stage: helper process cleanup failed", exc_info=True)


def _startup_stage_media() -> None:
    """A restart in the same process may start helper processes again."""
    if _service is None:
        return   # never used: shutdown() never ran, nothing to undo
    from services.theater.stage_media.service import startup

    startup()


router.add_event_handler("startup", _startup_stage_media)
router.add_event_handler("shutdown", _shutdown_stage_media)


def _error(reason: str, status_code: int) -> JSONResponse:
    return JSONResponse({"ok": False, "reason": reason}, status_code=status_code)


def _reply(result: tuple[int, dict[str, Any]]) -> JSONResponse:
    status, body = result
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


async def _call(method_name: str, *args: Any) -> JSONResponse:
    try:
        service = _stage_service()
        return _reply(await asyncio.to_thread(getattr(service, method_name), *args))
    except Exception:  # noqa: BLE001
        logger.warning("theater stage: %s failed", method_name, exc_info=True)
        return _error("stage_unavailable", 503)


async def _read_body(request: Request, maximum_bytes: int) -> tuple[str, dict[str, Any] | None]:
    """Read the bounded body and tell apart oversize, unusable JSON and a JSON object.

    The shared theater helper collapses a body it cannot parse into ``{}``, which would
    turn a truncated save request into an empty update; these stage routes need the
    difference, so the states are reported separately. Only this module reads this way:
    the other theater mutations keep using the shared helper.
    """

    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > maximum_bytes:
        return "too_large", None
    buffered = bytearray()
    async for chunk in request.stream():
        if len(chunk) > maximum_bytes - len(buffered):
            return "too_large", None
        buffered.extend(chunk)
    # '' is not a JSON object either: a client that meant to save has to send one.
    if not buffered.strip():
        return "invalid", None
    try:
        payload = json.loads(bytes(buffered))
    except (ValueError, RecursionError):
        return "invalid", None
    if not isinstance(payload, dict):
        return "invalid", None
    return "ok", payload


async def _mutation_payload(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    """Bounded JSON object body plus the theater's CSRF / origin check (same as other theater mutations)."""
    state, payload = await _read_body(request, MAX_STAGE_BODY_BYTES)
    if state == "too_large":
        return None, _error("stage_payload_too_large", 413)
    # A foreign page is refused as such whatever its body looks like.
    validation_error = _validate_local_mutation_request(request, payload=payload, error_defaults=dict(_CSRF_ERROR))
    if validation_error is not None:
        return None, validation_error
    if state != "ok":
        return None, _error("invalid_json", 400)
    payload.pop("_csrf_token", None)
    return payload, None


def _current_catgirl_name() -> str:
    """Current character name as the theater binds it ('' when unknown)."""
    try:
        from services.theater.numeric_v2_identity import numeric_v2_catgirl_binding

        return str(numeric_v2_catgirl_binding(get_config_manager()).get("catgirl_name") or "")
    except Exception:  # noqa: BLE001
        return ""


@router.get("/sources")
async def get_stage_sources():
    return await _call("sources_get")


@router.post("/sources")
async def set_stage_sources(request: Request):
    payload, error = await _mutation_payload(request)
    if error is not None:
        return error
    return await _call("sources_put", payload)


@router.get("/media")
async def list_stage_media():
    return await _call("media_list")


@router.post("/media")
async def start_stage_media(request: Request):
    payload, error = await _mutation_payload(request)
    if error is not None:
        return error
    return await _call("media_start", payload)


@router.get("/media/{media_id}")
async def get_stage_media(media_id: str):
    return await _call("media_status", media_id)


@router.post("/cg")
async def start_stage_cg(request: Request):
    payload, error = await _mutation_payload(request)
    if error is not None:
        return error
    heroine = "" if str(payload.get("heroine") or "").strip() else await asyncio.to_thread(_current_catgirl_name)
    return await _call("cg_start", payload, heroine)


@router.get("/expr-binding/{key}")
async def get_stage_expr_binding(key: str):
    return await _call("expr_binding_get", key)


@router.post("/expr-binding/{key}")
async def set_stage_expr_binding(key: str, request: Request):
    payload, error = await _mutation_payload(request)
    if error is not None:
        return error
    return await _call("expr_binding_put", key, payload)


def _media_file(name: str) -> Path | None:
    """Resolved path of one generated file inside the media dir, or None."""
    if not _FILE_NAME.fullmatch(name or "") or name.startswith(".") or ".." in name:
        return None
    suffix = Path(name).suffix.lower()
    if suffix not in _FILE_TYPES:
        return None
    media_dir = Path(_stage_service().media_dir).resolve()
    path = (media_dir / name).resolve()
    if path.parent != media_dir or not path.is_file():
        return None
    return path


@router.get("/files/{name}")
async def get_stage_file(name: str):
    try:
        path = await asyncio.to_thread(_media_file, name)
    except Exception:  # noqa: BLE001
        return _error("stage_unavailable", 503)
    if path is None:
        return _error("stage_file_not_found", 404)
    # A generated file is written once and never changed afterwards, so it may be cached.
    return FileResponse(path, media_type=_FILE_TYPES[path.suffix.lower()],
                        headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})


__all__ = ["router"]
