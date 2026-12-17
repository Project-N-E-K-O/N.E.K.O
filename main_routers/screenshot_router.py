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

"""
Screenshot Router

Persists screenshots captured in the web UI to the user's local Pictures
folder and prunes captures older than the retention window.

Endpoints:

    GET /api/screenshot/available -- whether local screenshot saving is available and enabled
    GET /api/screenshot/settings -- read the local-save toggle
    POST /api/screenshot/settings -- update the local-save toggle
    POST /api/screenshot/save -- store a ``data:image/...;base64,`` payload

URL convention: routes declared WITHOUT trailing slash. See
``main_routers/characters_router.py`` docstring or
``.agent/rules/neko-guide.md`` (section on trailing API URL slashes) for rationale;
enforced by ``scripts/check_api_trailing_slash.py``.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from main_logic.activity.system_signals import (
    is_remote_backend_deployment as _is_remote_backend_deployment,
)
from main_routers.local_access import (
    is_direct_loopback_request as _is_loopback_request,
    is_same_origin_browser_request as _is_same_origin_browser,
)
from main_routers.shared_state import get_config_manager
from utils.logger_config import get_module_logger
from utils.screenshot_store import (
    MAX_DATA_URL_CHARS,
    is_local_save_enabled,
    save_data_url_image,
    set_local_save_enabled,
    start_screenshot_janitor,
)

router = APIRouter(prefix="/api/screenshot", tags=["screenshot"])
logger = get_module_logger(__name__, "Main")


class SaveScreenshotRequest(BaseModel):
    """A single screenshot encoded as an image data URL."""

    model_config = ConfigDict(extra="forbid")

    data: str = Field(..., min_length=1, max_length=MAX_DATA_URL_CHARS)


class ScreenshotSettingsRequest(BaseModel):
    """The local-save toggle."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool


def _is_local_host_request(request: Request) -> bool:
    """Require a direct loopback peer on a non-remote backend deployment."""
    return not _is_remote_backend_deployment() and _is_loopback_request(request)


@router.get("/available")
async def screenshot_available(request: Request):
    """Whether this client can write screenshots to the server's local disk."""
    available = bool(_is_local_host_request(request) and _is_same_origin_browser(request))
    enabled = await asyncio.to_thread(is_local_save_enabled) if available else False
    return {"available": available, "enabled": enabled}


@router.get("/settings")
async def get_screenshot_settings(request: Request):
    if not _is_local_host_request(request):
        return JSONResponse({"success": False, "error": "local_access_required"}, status_code=403)
    enabled = await asyncio.to_thread(is_local_save_enabled)
    return {"success": True, "enabled": enabled}


@router.post("/settings")
async def update_screenshot_settings(payload: ScreenshotSettingsRequest, request: Request):
    if not _is_local_host_request(request):
        return JSONResponse({"success": False, "error": "local_access_required"}, status_code=403)
    if not _is_same_origin_browser(request):
        return JSONResponse({"success": False, "error": "cross_origin_request_rejected"}, status_code=403)
    await asyncio.to_thread(set_local_save_enabled, payload.enabled)
    return {"success": True, "enabled": payload.enabled}


@router.post("/save")
async def save_screenshot(payload: SaveScreenshotRequest, request: Request):
    if not _is_local_host_request(request):
        return JSONResponse({"success": False, "error": "local_access_required"}, status_code=403)
    if not _is_same_origin_browser(request):
        return JSONResponse({"success": False, "error": "cross_origin_request_rejected"}, status_code=403)
    if not await asyncio.to_thread(is_local_save_enabled):
        return JSONResponse({"success": False, "error": "disabled"}, status_code=403)

    config_manager = get_config_manager()
    try:
        path = await asyncio.to_thread(
            save_data_url_image,
            payload.data,
            config_manager=config_manager,
        )
    except ValueError as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=400)
    except OSError:
        logger.warning("failed to save screenshot", exc_info=True)
        return JSONResponse({"success": False, "error": "save_failed"}, status_code=500)

    start_screenshot_janitor(config_manager)
    return {"success": True, "path": str(path)}
