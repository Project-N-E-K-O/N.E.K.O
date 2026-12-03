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

"""Host-managed appearance API (``/api/appearance``).

Themes live as ``.neko-theme`` packages owned by the host: the editor plugin
hands raw package bytes to ``POST /themes/import``, the host validates,
unpacks and compiles them (see :mod:`app.main_server.theme_store`), and the
browser polls ``GET /theme.json`` for the compiled snapshot. The plugin holds
no appearance state of its own.

Routes:

* ``GET /theme.json``        -- active snapshot (204 when none is active)
* ``GET /themes``            -- stored themes ``[{id, name, active}]``
* ``POST /themes/import``    -- upload a ``.neko-theme`` package
* ``POST /themes/reset``     -- deactivate the active theme
* ``GET /bg/{image_id}`      -- content-addressed background image
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response

from app.main_server import theme_store
from main_routers.cookies_login_router import verify_local_access
from main_routers.local_access import is_direct_loopback_request
from main_routers.system_router._shared import _validate_local_mutation_request

router = APIRouter(prefix="/api/appearance", include_in_schema=False)

_VERSION_HEADER = "X-Neko-Appearance-Version"
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _local_only_error() -> JSONResponse:
    return JSONResponse(status_code=403, content={"success": False, "reason": "not_local"})


def _validate_mutation(request: Request) -> JSONResponse | None:
    """Loopback + CSRF gate for mutating routes; returns a rejection response or None."""
    if not is_direct_loopback_request(request):
        return _local_only_error()
    return _validate_local_mutation_request(
        request, error_defaults={"success": False, "reason": "csrf_validation_failed"}
    )


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    """HTTP ``If-None-Match`` comparison (single tag, tag list, or ``*``)."""
    if not if_none_match:
        return False
    if if_none_match.strip() == "*":
        return True
    return any(candidate.strip() == etag for candidate in if_none_match.split(","))


@router.get("/theme.json", dependencies=[Depends(verify_local_access)])
async def get_theme_snapshot(request: Request) -> Response:
    payload = theme_store.active_snapshot_payload()
    if payload is None:
        # No active theme: the loader keeps the built-in palette untouched.
        return Response(status_code=204)
    # The browser revalidates every few seconds; a content-hash ETag lets
    # unchanged themes answer with a 304 so the client skips JSON parsing and
    # the ~260 material-variable validations. 304 responses are only sent to
    # requests that carry If-None-Match, which pre-ETag clients never do.
    # The host caches the serialised body, its ETag and the parsed snapshot per
    # file stamp, so a poll costs two stats instead of a read + sha256.
    _snapshot, body, etag = payload
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers={"ETag": etag})
    headers = dict(_HEADERS)
    headers[_VERSION_HEADER] = "1"
    headers["ETag"] = etag
    return Response(content=body, media_type="application/json", headers=headers)


@router.get("/themes", dependencies=[Depends(verify_local_access)])
async def list_stored_themes() -> Response:
    return JSONResponse(theme_store.list_themes())


@router.post("/themes/import")
async def import_theme_package(
    request: Request, package: UploadFile = File(..., description="theme package")
) -> Response:
    rejected = _validate_mutation(request)
    if rejected is not None:
        return rejected

    if not package.filename or not package.filename.endswith(".neko-theme"):
        await package.close()
        return JSONResponse(
            status_code=400,
            content={"success": False, "reason": "not_a_theme_package"},
        )

    try:
        data = await package.read(theme_store.MAX_PACKAGE_BYTES + 1)
    finally:
        await package.close()

    try:
        result = await asyncio.to_thread(theme_store.import_package, data)
    except theme_store.ThemeValidationError as exc:
        return JSONResponse(
            status_code=400,
            content={"success": False, "reason": exc.reason},
        )
    return JSONResponse({"success": True, "theme_id": result["theme_id"], "name": result["name"]})


@router.post("/themes/reset")
async def reset_theme_package(request: Request) -> Response:
    rejected = _validate_mutation(request)
    if rejected is not None:
        return rejected
    await asyncio.to_thread(theme_store.reset)
    return JSONResponse({"success": True})


@router.get("/bg/{image_id}", dependencies=[Depends(verify_local_access)])
async def get_background_image(image_id: str) -> Response:
    resolved = theme_store.resolve_image_with_mime(image_id)
    if resolved is None:
        return JSONResponse(status_code=404, content={"success": False, "reason": "not_found"})
    path, media_type = resolved
    return FileResponse(
        path,
        media_type=media_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=31536000, immutable",
        },
    )
