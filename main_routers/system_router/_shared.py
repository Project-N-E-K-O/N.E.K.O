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

"""Shared infrastructure for the system_router package: the APIRouter
instance, logger, request-origin / CSRF / loopback validation helpers and
path-containment utilities used by several route domains.

Split out of the former monolithic ``main_routers/system_router.py``.
"""

import os
import sys
import secrets
from typing import Any
from urllib.parse import urlparse, urlsplit
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from main_routers.local_access import is_direct_loopback_request as _is_loopback_request
from ..shared_state import get_config_manager
from main_logic.activity.system_signals import is_remote_backend_deployment
from config import (
    AUTOSTART_ALLOWED_ORIGINS,
    AUTOSTART_CSRF_TOKEN,
)
from utils.file_utils import extract_unc_share as _extract_unc_share
from utils.logger_config import get_module_logger
from utils.config_manager import get_config_manager as get_runtime_config_manager
from config import APP_NAME


router = APIRouter(prefix="/api", tags=["system"])


logger = get_module_logger(__name__, "Main")


_AUTOSTART_CSRF_HEADER = "X-CSRF-Token"


def _set_no_store_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"


# Both /screenshot and /screenshot/interactive capture the backend machine's screen; deployed
# remotely, they capture the server desktop instead of the user's. Reverse proxies/tunnels can bypass loopback
# checks, so ``NEKO_ACTIVITY_TRACKER_REMOTE`` explicitly declares through an operator-controlled hard switch
# that the backend is not local; when set, reject local screenshots immediately.
#
# The implementation lives in ``main_logic/activity/system_signals.is_remote_backend_deployment``
# from PR #1015's activity tracker; reuse it rather than inventing another deployment variable.
# Retain the private alias because ``tests/unit/test_system_screenshot_router.py`` still
# calls ``system_router_module._is_remote_backend_deployment()``.
_is_remote_backend_deployment = is_remote_backend_deployment


def _json_no_store_response(content: dict, status_code: int = 200) -> JSONResponse:
    response = JSONResponse(content, status_code=status_code)
    _set_no_store_headers(response)
    return response


def _build_public_error_response(
    *,
    error_code: str,
    status_code: int,
    result: dict | None = None,
    defaults: dict | None = None,
):
    public_messages = {
        "status_failed": "Failed to read autostart status",
        "enable_failed": "Failed to enable autostart",
        "disable_failed": "Failed to disable autostart",
        "unsupported_platform": "Autostart is not supported on this platform",
        "launch_command_unavailable": "Autostart launch command is unavailable",
        "csrf_validation_failed": "Request could not be verified",
    }

    content = {}
    if defaults:
        content.update(defaults)
    if result:
        content.update(result)

    content["ok"] = False
    content["error_code"] = error_code
    content["error"] = public_messages.get(error_code, "Operation failed")
    return JSONResponse(status_code=status_code, content=content)


def _normalize_origin_value(raw_value: str | None) -> str:
    if not raw_value:
        return ""

    try:
        parsed = urlsplit(raw_value.strip())
    except ValueError:
        return ""

    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""

    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}".rstrip("/")


def _get_request_origin(request: Request) -> str:
    origin = _normalize_origin_value(request.headers.get("origin"))
    if origin:
        return origin
    return _normalize_origin_value(request.headers.get("referer"))


def _get_system_config_manager():
    try:
        return get_config_manager()
    except RuntimeError:
        # The storage bootstrap sentinel must keep working during limited startup
        # even if main_server shared_state is not fully published yet.
        return get_runtime_config_manager(APP_NAME, migrate=False)


def _get_allowed_local_origins(request: Request) -> set[str]:
    allowed_origins = {
        normalized_origin
        for origin in AUTOSTART_ALLOWED_ORIGINS
        if isinstance(origin, str)
        if (normalized_origin := _normalize_origin_value(origin))
    }
    request_origin = _normalize_origin_value(str(request.base_url))
    if request_origin:
        allowed_origins.add(request_origin)
    return allowed_origins


def _extract_local_csrf_token(
    request: Request,
    payload: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Return ``(token_supplied, token_value)`` from headers or JSON body."""
    if _AUTOSTART_CSRF_HEADER in request.headers:
        header_token = request.headers.get(_AUTOSTART_CSRF_HEADER, "")
        if header_token or not (payload is not None and "_csrf_token" in payload):
            return True, header_token
    if payload is not None and "_csrf_token" in payload:
        body_token = payload.get("_csrf_token")
        return True, body_token if isinstance(body_token, str) else ""
    return False, ""


def _is_valid_local_csrf_token(token: str) -> bool:
    """Validate ``token`` against ``AUTOSTART_CSRF_TOKEN`` in constant time."""
    return bool(
        token
        and AUTOSTART_CSRF_TOKEN
        and token.isascii()
        and AUTOSTART_CSRF_TOKEN.isascii()
        and secrets.compare_digest(token, AUTOSTART_CSRF_TOKEN)
    )


def _validate_local_mutation_request(
    request: Request,
    *,
    payload: dict[str, Any] | None = None,
    error_defaults: dict[str, Any] | None = None,
    require_csrf: bool = True,
    allow_stale_csrf: bool = False,
) -> JSONResponse | None:
    token_supplied, csrf_token = _extract_local_csrf_token(request, payload)
    has_valid_csrf = _is_valid_local_csrf_token(csrf_token)
    request_origin = _get_request_origin(request)
    allowed_origins = _get_allowed_local_origins(request)
    has_valid_origin = bool(request_origin and request_origin in allowed_origins)
    sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
    allow_tokenless = (
        not require_csrf
        and (not token_supplied or allow_stale_csrf)
        and sec_fetch_site not in {"cross-site", "same-site"}
    )

    if has_valid_origin and (has_valid_csrf or allow_tokenless):
        return None

    # Port-independent hostname fallback: Docker's internal port (such as 48911) may differ
    # from the browser Origin port (such as 1081); relax the check when the CSRF token is valid
    if has_valid_csrf and request_origin:
        parsed_origin = urlparse(request_origin)
        origin_host = parsed_origin.hostname
        if origin_host:
            for allowed in allowed_origins:
                parsed_allowed = urlparse(allowed)
                if parsed_allowed.hostname == origin_host:
                    return None

    logger.warning(
        "Rejected local mutation request due to failed CSRF/origin validation: "
        "method=%r path=%r origin=%r allowed_origins=%r has_csrf=%s referer=%r",
        request.method,
        request.url.path,
        request_origin,
        sorted(allowed_origins),
        has_valid_csrf,
        request.headers.get("referer"),
    )
    return _build_public_error_response(
        error_code="csrf_validation_failed",
        status_code=403,
        defaults=error_defaults,
    )


class LocalMutationRoute(APIRoute):
    """Take writes from this app's own pages only, checked before their body is read (uploads included)."""

    def get_route_handler(self):
        downstream = super().get_route_handler()

        async def guarded(request: Request):
            if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                rejected = _validate_local_mutation_request(request, error_defaults={"success": False})
                if rejected is not None:
                    return rejected
            return await downstream(request)

        return guarded


async def _read_json_object(request: Request) -> dict[str, object]:
    """Read a JSON request body and normalize non-object payloads to {}."""
    try:
        payload = await request.json()
    except Exception:
        return {}

    return payload if isinstance(payload, dict) else {}


def _is_path_within_base(base_dir: str, candidate_path: str) -> bool:
    """
    
    Safety check that candidate_path is inside base_dir.
    Must use os.path.commonpath to prevent path traversal attacks.
    Before calling, both paths (candidate_path and base_dir) must be converted to
    absolute paths and resolved via os.path.realpath (resolving symlinks and ./..
    relative segments).
    args:
    - base_dir: base directory (absolute path)
    - candidate_path: candidate path (absolute path)
    returns:
    - bool: True if candidate_path is inside base_dir, False otherwise
    """
    try:
        # Normalize both paths for case-insensitivity on Windows
        norm_base = os.path.normcase(os.path.realpath(base_dir))
        norm_candidate = os.path.normcase(os.path.realpath(candidate_path))
        
        # os.path.commonpath raises ValueError if paths are on different drives (Windows)
        common = os.path.commonpath([norm_base, norm_candidate])
        return common == norm_base
    except (ValueError, TypeError):
        # Different drives or invalid paths
        return False


def _is_unsafe_windows_unc_or_device_path(
    raw_path: str,
    *,
    allow_unc: bool = False,
    allowed_unc_shares: set[tuple[str, str]] | None = None,
) -> bool:
    """Reject Windows device/NT-object paths and untrusted UNC network paths without touching the filesystem."""
    unified = raw_path.replace("/", "\\")
    if unified.startswith(("\\??\\", "\\\\.\\", "\\\\?\\")):
        return True
    if not unified.startswith("\\\\"):
        return False
    if allow_unc:
        return False
    if not allowed_unc_shares:
        return True
    share = _extract_unc_share(unified)
    return share is None or share not in allowed_unc_shares


def _get_app_root():
    """
    Get the application root directory, compatible with both dev environments and PyInstaller-packaged builds.
    """
    if getattr(sys, 'frozen', False):
        if hasattr(sys, '_MEIPASS'):
            return sys._MEIPASS
        else:
            return os.path.dirname(sys.executable)
    else:
        # Source mode: this file lives at <repo>/main_routers/system_router/_shared.py,
        # so the repo root is three dirname() calls up.
        return os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
