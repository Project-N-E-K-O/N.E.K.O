from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import re

from config import MAIN_SERVER_PORT
from plugin.core.rpc import RpcContext
from plugin.logging_config import get_logger
from plugin.sdk.shared.permissions import PERMISSIONS, PLUGIN_PERMISSION_DENIED
from plugin.server.application.plugins.capability_gate import granted_capabilities
from plugin.server.domain.errors import ServerDomainError
from services.theme_packages import MAX_PACKAGE_BYTES
from utils import tool_registration_credential

logger = get_logger("server.messaging.handlers.theme_package")

_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_BASE64 = ((MAX_PACKAGE_BYTES + 2) // 3) * 4
_THEME_PACKAGES_WRITE = PERMISSIONS["plugin_sdk.theme.packages:write"].id


def _internal_http_client():
    # Keep httpx and the signed loopback client lazy: importing the HTTP app
    # must not eagerly load transport/runtime capabilities.
    from utils.http.internal_client import get_internal_http_client

    return get_internal_http_client()


def _error(code: str) -> dict[str, object]:
    return {"ok": False, "error": code}


async def _require_theme_permission(request: dict[str, object]) -> str:
    raw_plugin = request.get("from_plugin")
    plugin_id = raw_plugin.strip() if isinstance(raw_plugin, str) else ""
    if not plugin_id:
        raise ServerDomainError(
            code="INVALID_REQUEST",
            message="Missing authenticated plugin identity",
            status_code=400,
        )
    granted, read_ok = await asyncio.to_thread(granted_capabilities, plugin_id)
    if not read_ok or _THEME_PACKAGES_WRITE not in granted:
        raise ServerDomainError(
            code=PLUGIN_PERMISSION_DENIED,
            message="Plugin lacks required permission: plugin_sdk.theme.packages:write",
            status_code=403,
            details={
                "plugin_id": plugin_id,
                "permission": _THEME_PACKAGES_WRITE,
                "store_readable": bool(read_ok),
            },
        )
    return plugin_id


async def handle_theme_package_install_and_activate(
    ctx: RpcContext, request: dict[str, object]
) -> dict[str, object]:
    del ctx
    await _require_theme_permission(request)
    encoded = request.get("package_base64")
    if not isinstance(encoded, str) or not encoded:
        return _error("invalid")
    if len(encoded) > _MAX_BASE64:
        return _error("tooLarge")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return _error("invalid")
    if len(data) > MAX_PACKAGE_BYTES:
        return _error("tooLarge")

    expected = request.get("sha256")
    if expected is not None and (not isinstance(expected, str) or not _DIGEST.fullmatch(expected)):
        return _error("invalid")
    digest = hashlib.sha256(data).hexdigest()
    if isinstance(expected, str) and expected != digest:
        return _error("changed")

    effects_enabled = request.get("effects_enabled", False)
    if type(effects_enabled) is not bool:
        return _error("invalid")

    headers = {
        "Content-Type": "application/zip",
        **tool_registration_credential.headers(),
    }
    try:
        response = await _internal_http_client().post(
            f"http://127.0.0.1:{int(MAIN_SERVER_PORT)}/api/theme-packages/internal/install-and-activate",
            params={"sha256": digest, "effects_enabled": "true" if effects_enabled else "false"},
            content=data,
            headers=headers,
            timeout=30.0,
        )
    except Exception as exc:  # noqa: BLE001 - return a stable SDK error code
        logger.warning("theme package activation transport failed: %s", type(exc).__name__)
        return _error("transport")
    if response.status_code != 200:
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        code = payload.get("error") if isinstance(payload, dict) else None
        return _error(str(code) if isinstance(code, str) and code else f"http_{response.status_code}")
    try:
        payload = response.json()
    except ValueError:
        return _error("invalid_response")
    return payload if isinstance(payload, dict) else _error("invalid_response")
