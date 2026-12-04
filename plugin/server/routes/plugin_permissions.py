"""Plugin permission grants, panel data and the privacy overview.

Errors carry a stable code in ``detail.code`` and the ``X-Error-Code``
header, a displayable ``detail.message`` and ``detail.details``.
"""

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from plugin.logging_config import get_logger
from plugin.sdk.shared.permissions.catalog import PERMISSIONS
from plugin.server.application.plugins import permission_panel
from plugin.server.application.plugins.operation_lock import (
    PluginOperationBusy,
    bounded_operation_wait,
    serialized_plugin_operation,
)
from plugin.server.application.plugins.permission_service import (
    clear_permission,
    decide_permission,
    permission_record,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.error_mapping import raise_http_from_domain
from plugin.server.infrastructure.mutation_auth import require_plugin_token_mutation_access

router = APIRouter(prefix="/plugin-permissions", tags=["plugin-permissions"])
logger = get_logger("server.routes.plugin_permissions")


def _locale(locale: str | None) -> str | None:
    """The ``locale`` query parameter, as on ``/plugins``: declared reasons in
    the panel are resolved for it. An unsupported code counts as none, and the
    app language is used; a supported one is normalized (``en-US`` -> ``en``,
    ``schinese`` -> ``zh-CN``) as ``language_context`` does."""
    if not locale:
        return None
    try:
        from utils.language_utils import is_supported_language_code, normalize_language_code

        return normalize_language_code(locale, format="full") if is_supported_language_code(locale) else None
    except Exception as exc:
        # As with the app language: the panel (and a save before it) never fails over the language.
        logger.warning("locale parameter unusable, showing reasons in en: error={}", type(exc).__name__)
        return "en"


class PermissionDecision(BaseModel):
    state: Literal["granted", "denied"]
    condition: Literal["in_use", "anytime"] = "in_use"


@router.get("/catalog")
async def get_permission_catalog():
    """Risk tiers, privacy groups and per-permission facts shared with the UI."""
    return permission_panel.catalog()


@router.get("/plugins/{plugin_id}")
async def get_plugin_permissions(plugin_id: str):
    """Stored grants of one plugin."""
    try:
        record = await asyncio.to_thread(permission_record, plugin_id)
    except ServerDomainError as exc:
        raise_http_from_domain(exc, logger=logger, include_details=True)
    return {"plugin_id": plugin_id, **record}


@router.get("/plugins/{plugin_id}/panel")
async def get_plugin_permission_panel(plugin_id: str, locale: str | None = Query(default=None)):
    """Permission tab data: declaration vs. scan, decisions, counts, last use."""
    try:
        return await asyncio.to_thread(permission_panel.plugin_panel, plugin_id, locale=_locale(locale))
    except ServerDomainError as exc:
        raise_http_from_domain(exc, logger=logger, include_details=True)


@router.get("/plugins/{plugin_id}/audit")
async def get_plugin_permission_audit(
    plugin_id: str,
    permission: str | None = None,
    outcome: Literal["allowed", "would_block", "blocked"] | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(permission_panel.AUDIT_PAGE_DEFAULT, ge=1, le=permission_panel.AUDIT_PAGE_MAX),
):
    """Recorded uses of one plugin, newest first: time, operation, target
    summary and outcome only."""
    try:
        if permission is not None:
            _known_permission(permission)
        return await asyncio.to_thread(
            permission_panel.plugin_audit,
            plugin_id,
            permission=permission,
            outcome=outcome,
            offset=offset,
            limit=limit,
        )
    except ServerDomainError as exc:
        raise_http_from_domain(exc, logger=logger, include_details=True)


@router.get("/pending")
async def get_pending_permissions():
    try:
        return await asyncio.to_thread(permission_panel.pending)
    except ServerDomainError as exc:
        raise_http_from_domain(exc, logger=logger, include_details=True)


@router.get("/privacy")
async def get_privacy_overview():
    try:
        return await asyncio.to_thread(permission_panel.privacy_overview)
    except ServerDomainError as exc:
        raise_http_from_domain(exc, logger=logger, include_details=True)


@router.get("/privacy/{group_id}")
async def get_privacy_group(group_id: str):
    try:
        return await asyncio.to_thread(permission_panel.privacy_group, group_id)
    except ServerDomainError as exc:
        raise_http_from_domain(exc, logger=logger, include_details=True)


def _known_permission(permission: str) -> str:
    if permission not in PERMISSIONS:
        raise ServerDomainError(
            "PERMISSION_UNKNOWN", "Unknown permission", 404, details={"permission": permission}
        )
    return permission


@serialized_plugin_operation
async def _decide(plugin_id: str, permission: str, decision: PermissionDecision) -> None:
    await asyncio.to_thread(permission_panel.ensure_plugin_known, plugin_id)
    await asyncio.to_thread(
        permission_panel.check_condition_allowed,
        plugin_id,
        permission,
        decision.state,
        decision.condition,
    )
    await asyncio.to_thread(
        decide_permission, plugin_id, permission, decision.state, condition=decision.condition
    )
    await asyncio.to_thread(permission_panel.forget_refused, plugin_id, permission)


@serialized_plugin_operation
async def _clear(plugin_id: str, permission: str) -> None:
    await asyncio.to_thread(permission_panel.ensure_plugin_known, plugin_id)
    # Refusals listed for it are answered by this even when nothing changes:
    # the time is stored then too, so they do not come back after a restart.
    answer = await asyncio.to_thread(permission_panel.has_refused, plugin_id, permission)
    await asyncio.to_thread(clear_permission, plugin_id, permission, answer=answer)
    await asyncio.to_thread(permission_panel.forget_refused, plugin_id, permission)


def _busy() -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "code": "PLUGIN_OPERATION_BUSY",
            "message": "Another plugin operation is in progress",
            "details": {},
        },
        headers={"X-Error-Code": "PLUGIN_OPERATION_BUSY"},
    )


@router.put(
    "/plugins/{plugin_id}/permissions/{permission}",
    dependencies=[Depends(require_plugin_token_mutation_access)],
)
async def put_permission_decision(
    plugin_id: str,
    permission: str,
    body: PermissionDecision,
    locale: str | None = Query(default=None),
):
    """Allow or refuse one permission; returns the updated panel data."""
    try:
        _known_permission(permission)
        permission_panel.check_refusable(permission, body.state)
        # Before the save: nothing after it may fail a decision already stored.
        shown_locale = _locale(locale)
        with bounded_operation_wait(20.0):
            await _decide(plugin_id, permission, body)
        # Built after the operation lock is released.
        return await asyncio.to_thread(permission_panel.plugin_panel, plugin_id, locale=shown_locale)
    except PluginOperationBusy:
        raise _busy()
    except ServerDomainError as exc:
        raise_http_from_domain(exc, logger=logger, include_details=True)


@router.delete(
    "/plugins/{plugin_id}/permissions/{permission}",
    dependencies=[Depends(require_plugin_token_mutation_access)],
)
async def delete_permission_decision(
    plugin_id: str, permission: str, locale: str | None = Query(default=None)
):
    """Return one permission to undecided; returns the updated panel data."""
    try:
        _known_permission(permission)
        shown_locale = _locale(locale)
        with bounded_operation_wait(20.0):
            await _clear(plugin_id, permission)
        return await asyncio.to_thread(permission_panel.plugin_panel, plugin_id, locale=shown_locale)
    except PluginOperationBusy:
        raise _busy()
    except ServerDomainError as exc:
        raise_http_from_domain(exc, logger=logger, include_details=True)
