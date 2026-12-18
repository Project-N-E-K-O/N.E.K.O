"""Thin HTTP adapter for Theater Market launches and package imports.

Domain launch lifecycle, remote pairing code fetch, HashRouter URL assembly,
and transactional package import orchestration live in
``services.theater.market_service``.
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Request

from main_routers import numeric_theater_router as theater
from services.theater import market_service as _svc
from services.theater.market_selection import market_story
from services.theater.numeric_v2 import NumericV2CompileError
from services.theater.numeric_v2_registry import MAX_PACKAGE_BYTES, NumericV2PackageError
from services.theater.numeric_v2_storage_transaction import run_storage_mutation
from services.theater.numeric_v2_store import numeric_v2_story_session_guard
from utils import character_memory as _character_memory

router = APIRouter(prefix="/api/theater-market", tags=["theater-market"])
_launches: dict[str, dict] = {}
_TTL = _svc.DEFAULT_LAUNCH_TTL_SECONDS
_MAX_LAUNCHES = _svc.DEFAULT_MAX_LAUNCHES
_DEFAULT_CHARACTER_LOCK = _character_memory.character_config_mutation_lock
character_config_mutation_lock = _DEFAULT_CHARACTER_LOCK


def _resolve_character_lock():
    """Respect monkeypatches on either this facade or ``utils.character_memory``."""
    if character_config_mutation_lock is not _DEFAULT_CHARACTER_LOCK:
        return character_config_mutation_lock
    return _character_memory.character_config_mutation_lock


def _current_character_id() -> str:
    return theater._current_catgirl_binding(theater.get_config_manager())["character_id"]


def _storage_hooks() -> _svc.TheaterStorageHooks:
    return _svc.TheaterStorageHooks(
        get_character_id=_current_character_id,
        get_config=lambda: theater.get_config_manager(),
        load_registry=lambda cfg: theater._registry(cfg),
        numeric_root=lambda cfg: theater._numeric_root(cfg),
        assert_story_recovered=lambda reg, sid: theater._assert_story_recovered(reg, sid),
        assert_writable=lambda cfg, target: theater._assert_numeric_writable(cfg, target),
        write_transaction=lambda cfg, root: theater._numeric_write_transaction(cfg, root),
    )


def _prune():
    _svc.prune_launches(_launches, now=time.monotonic())


def _launch(request_id):
    return _svc.get_active_launch(
        _launches, request_id, get_current_character_id=_current_character_id, now=time.monotonic()
    )


def _public(value):
    return _svc.public_launch_view(value)


def _mutation(request, payload=None):
    return theater._validate_local_mutation_request(
        request, payload=payload, error_defaults={"ok": False, "reason": "csrf_validation_failed"}
    )


@router.post("/launch")
async def create_launch(request: Request):
    payload = await theater._json_object(request)
    refused = _mutation(request, payload)
    if refused is not None:
        return refused
    try:
        return await _svc.create_market_launch(
            launches=_launches, hostname=request.url.hostname,
            origin=str(request.base_url).rstrip("/"), payload=payload,
            get_character_id=_current_character_id, market_story_fn=market_story,
            max_launches=_MAX_LAUNCHES, ttl_seconds=_TTL, now_fn=lambda: time.monotonic(),
        )
    except _svc.TheaterMarketError as error:
        return theater._error(error.reason, error.status_code)


@router.get("/launch/{request_id}")
async def launch_status(request_id: str):
    try:
        return {"ok": True, **_public(_launch(request_id))}
    except ValueError as error:
        return theater._error(str(error), 409)


@router.post("/launch/{request_id}/import")
async def import_market_story(
    request_id: str, request: Request, share_id: int, revision: int, file_sha256: str
):
    refused = _mutation(request)
    if refused is not None:
        return refused
    try:
        value = _launch(request_id)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_PACKAGE_BYTES:
                return theater._error("numeric_story_package_too_large", 413)
            raw.extend(chunk)
        return await _svc.import_market_story_package(
            launches=_launches, launch=value, request_id=request_id, raw=raw,
            share_id=share_id, revision=revision, file_sha256=file_sha256,
            hooks=_storage_hooks(), market_story_fn=market_story,
            character_lock=_resolve_character_lock(),
            storage_mutation_runner=run_storage_mutation,
            story_session_guard=numeric_v2_story_session_guard,
            validate_launch=lambda: _launch(request_id), now_fn=lambda: time.monotonic(),
        )
    except _svc.TheaterMarketError as error:
        return theater._error(error.reason, error.status_code)
    except NumericV2CompileError as error:
        return theater.JSONResponse(
            {"ok": False, "reason": "numeric_v2_contract_invalid",
             "issues": [issue.__dict__ for issue in error.issues]},
            status_code=422,
        )
    except (ValueError, NumericV2PackageError) as error:
        return theater._error(str(error), 409)
    except Exception:
        return theater._error("theater_market_unavailable", 502)
