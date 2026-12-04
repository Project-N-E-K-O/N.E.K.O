"""Host settings for installing and selecting local theme packages."""

import asyncio
import json
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, StrictBool

from main_routers.local_access import is_direct_loopback_request, is_same_origin_browser_request
from main_routers.pages_router import _static_assets_ctx
from main_routers.shared_state import get_templates
from main_routers.system_router._shared import _validate_local_mutation_request
from services.theme_packages import MAX_PACKAGE_BYTES, ThemePackageError, ThemePackageStore, parse_package
from utils.config_manager import get_runtime_config_path

router = APIRouter(tags=["theme-packages"], include_in_schema=False)
_API = "/api/theme-packages"
_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_PREVIEW_FIELDS = (
    "--nts-accent",
    "--nts-chat-bg",
    "--nts-ai-bubble-bg",
    "--nts-input-bg",
    "--nts-user-bubble-bg",
    "--nts-user-bubble-gradient",
    "--nts-send-bg",
    "--nts-send-text",
)


class Selection(BaseModel):
    sha256: _Digest | None
    effects_enabled: StrictBool = False


class WebGLSelection(BaseModel):
    webgl_enabled: StrictBool


def _store() -> ThemePackageStore:
    return ThemePackageStore(Path(get_runtime_config_path("theme-packages")))


def _require_local(request: Request) -> None:
    if not is_direct_loopback_request(request):
        raise HTTPException(404)


def _require_settings_request(request: Request) -> None:
    _require_local(request)
    if request.headers.get("sec-fetch-site") != "same-origin" or not is_same_origin_browser_request(request):
        raise HTTPException(403)
    if _validate_local_mutation_request(request) is not None:
        raise HTTPException(403)


def _error(exc: ThemePackageError) -> JSONResponse:
    code = str(exc)
    status = {"tooLarge": 413, "newer": 422, "changed": 409}.get(code, 400)
    return JSONResponse({"error": code}, status, headers=_NO_STORE)


def _notify_changed(request: Request, *, selection_changed: bool = False) -> None:
    if selection_changed:
        request.app.state.theme_package_selection_revision = getattr(
            request.app.state, "theme_package_selection_revision", 0,
        ) + 1
    event = getattr(request.app.state, "theme_package_changed", None)
    request.app.state.theme_package_changed = asyncio.Event()
    if event is not None:
        event.set()


async def _package_body(request: Request) -> bytes:
    if request.headers.get("content-type") != "application/zip":
        raise ThemePackageError("invalid")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_PACKAGE_BYTES:
            raise ThemePackageError("tooLarge")
        data.extend(chunk)
    return bytes(data)


@router.get("/settings/theme-packages", dependencies=[Depends(_require_local)])
def settings_page(request: Request):
    return get_templates().TemplateResponse(request, "templates/theme_packages.html", _static_assets_ctx(), headers={
        **_NO_STORE,
        "X-Frame-Options": "SAMEORIGIN",
        "Content-Security-Policy": "frame-ancestors 'self'",
    })


@router.get(_API, dependencies=[Depends(_require_local)])
def list_packages():
    store = _store()
    active, effects_enabled = store.active_selection()
    return JSONResponse({
        "packages": store.installed(),
        "active": active.info["sha256"] if active else None,
        "effects_enabled": effects_enabled,
    }, headers=_NO_STORE)


@router.post(f"{_API}/preview", dependencies=[Depends(_require_settings_request)])
async def preview(request: Request):
    try:
        package = await run_in_threadpool(parse_package, await _package_body(request))
    except ThemePackageError as exc:
        return _error(exc)
    return JSONResponse({
        **package.info,
        "ignored_fields": package.ignored_fields,
        "preview": [
            {key: palette[key] for key in _PREVIEW_FIELDS if key in palette}
            for palette in (package.light, package.dark)
        ],
    }, headers=_NO_STORE)


@router.post(f"{_API}/install", dependencies=[Depends(_require_settings_request)])
async def install(request: Request, sha256: Annotated[str, Query(pattern=r"^[0-9a-f]{64}$")]):
    try:
        data = await _package_body(request)
        info = await run_in_threadpool(lambda: _store().install(data, sha256))
    except ThemePackageError as exc:
        return _error(exc)
    return JSONResponse(info, headers=_NO_STORE)


@router.put(f"{_API}/active", dependencies=[Depends(_require_settings_request)])
async def set_active_package(selection: Selection, request: Request):
    try:
        await run_in_threadpool(lambda: _store().set_active_package(selection.sha256, selection.effects_enabled))
    except (FileNotFoundError, ThemePackageError):
        raise HTTPException(404) from None
    _notify_changed(request, selection_changed=True)
    return Response(status_code=204, headers=_NO_STORE)


@router.get(f"{_API}/webgl", dependencies=[Depends(_require_local)])
def get_webgl_enabled():
    store = _store()
    return JSONResponse({
        "webgl_enabled": store.webgl_enabled(),
        "webgl_configured": store.webgl_configured(),
    }, headers=_NO_STORE)


@router.put(f"{_API}/webgl", dependencies=[Depends(_require_settings_request)])
async def set_webgl_enabled(
    selection: WebGLSelection,
    request: Request,
    only_if_unconfigured: Annotated[bool, Query()] = False,
):
    try:
        if only_if_unconfigured:
            await run_in_threadpool(_store().migrate_webgl_enabled, selection.webgl_enabled)
        else:
            await run_in_threadpool(_store().set_webgl_enabled, selection.webgl_enabled)
    except ThemePackageError as exc:
        return _error(exc)
    _notify_changed(request)
    return Response(status_code=204, headers=_NO_STORE)


@router.get(f"{_API}/changes", dependencies=[Depends(_require_local)])
async def selection_changes(request: Request):
    if not is_same_origin_browser_request(request):
        raise HTTPException(403)

    async def events():
        state = request.app.state
        if not hasattr(state, "theme_package_changed"):
            state.theme_package_changed = asyncio.Event()
        seen_selection_revision = None
        last_webgl_enabled = None
        while True:
            changed = state.theme_package_changed
            selection_revision = getattr(state, "theme_package_selection_revision", 0)
            webgl_enabled = _store().webgl_enabled()
            if last_webgl_enabled is None or webgl_enabled != last_webgl_enabled:
                payload = json.dumps({
                    "webgl_enabled": webgl_enabled,
                    "webgl_configured": _store().webgl_configured(),
                })
                yield f"event: webgl\ndata: {payload}\n\n"
                last_webgl_enabled = webgl_enabled
            if seen_selection_revision != selection_revision:
                yield "event: selection\ndata: updated\n\n"
            seen_selection_revision = selection_revision
            await changed.wait()

    return StreamingResponse(events(), media_type="text/event-stream", headers=_NO_STORE)


@router.get(f"{_API}/active.css", dependencies=[Depends(_require_local)])
def active_stylesheet():
    package, effects_enabled = _store().active_selection()
    return Response(package.stylesheet(effects_enabled) if package else "", media_type="text/css", headers=_NO_STORE)


@router.get(f"{_API}/image/{{digest}}/{{name}}", dependencies=[Depends(_require_local)])
def image(digest: str, name: str):
    try:
        data, mime = _store().get(digest).images[name]
    except (OSError, KeyError, ThemePackageError):
        raise HTTPException(404) from None
    return Response(data, media_type=mime, headers={**_NO_STORE, "Cross-Origin-Resource-Policy": "same-origin"})
