"""Read approved appearance data for host-owned page rendering."""

from __future__ import annotations

import asyncio

import httpx
from fastapi import APIRouter, Depends
from fastapi.responses import Response

from config.appearance import APPEARANCE_MAX_SNAPSHOT_BYTES, APPEARANCE_SNAPSHOT_PATH, APPEARANCE_VERSION_HEADER
from config.network import resolve_user_plugin_base
from main_routers.cookies_login_router import verify_local_access
from utils.http.internal_client import get_internal_http_client

router = APIRouter(prefix="/api/appearance", include_in_schema=False)
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


@router.get("/theme.json", dependencies=[Depends(verify_local_access)])
async def appearance_snapshot() -> Response:
    """Serve only bounded data from the local plugin host."""
    url = resolve_user_plugin_base().rstrip("/") + APPEARANCE_SNAPSHOT_PATH
    try:
        async with asyncio.timeout(1), get_internal_http_client().stream(
            "GET", url, timeout=1.0, follow_redirects=False,
        ) as upstream:
            if upstream.status_code >= 500:
                return Response(status_code=503, headers=_HEADERS)
            if upstream.status_code != 200 or upstream.headers.get(APPEARANCE_VERSION_HEADER) != "1":
                return Response(status_code=204, headers=_HEADERS)
            body = bytearray()
            async for chunk in upstream.aiter_bytes():
                if len(body) + len(chunk) > APPEARANCE_MAX_SNAPSHOT_BYTES:
                    return Response(status_code=204, headers=_HEADERS)
                body.extend(chunk)
    except (TimeoutError, httpx.HTTPError):
        return Response(status_code=503, headers=_HEADERS)
    return Response(bytes(body), media_type="application/json", headers={**_HEADERS, APPEARANCE_VERSION_HEADER: "1"})
