"""Read and write which tools a plugin's push may make the character use."""
from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from plugin.logging_config import get_logger
from plugin.server.application.plugins.operation_lock import (
    PluginOperationBusy,
    bounded_operation_wait,
    serialized_plugin_operation,
)
from plugin.server.application.plugins.permission_panel import ensure_plugin_known
from plugin.server.application.plugins.push_tool_scope import push_tool_scope, set_exempt, set_own_tools_only
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.error_mapping import raise_http_from_domain
from plugin.server.infrastructure.mutation_auth import require_plugin_token_mutation_access

router = APIRouter(prefix="/plugin-push", tags=["plugin-push"])
logger = get_logger("server.routes.push_tool_scope")


PluginIds = Annotated[
    list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]],
    Field(max_length=200),
]


class PushToolScopeChange(BaseModel):
    """What to change; what is left out stays as it is: a page opened earlier
    would otherwise put back an exemption taken away since."""

    model_config = ConfigDict(extra="forbid")

    own_tools_only: StrictBool | None = None
    add: PluginIds = []
    remove: PluginIds = []


@serialized_plugin_operation
async def _change_exemptions(add: list[str], remove: list[str]) -> None:
    # Not for an id nobody holds: whatever is installed under it next would have it.
    for plugin_id in add:
        await asyncio.to_thread(ensure_plugin_known, plugin_id)
    for plugin_id, value in {**dict.fromkeys(add, True), **dict.fromkeys(remove, False)}.items():
        await asyncio.to_thread(set_exempt, plugin_id, value)
        # Each on its own: a later one may fail with the earlier ones in force.
        # An id to remove is whatever was sent: quoted, it cannot pass for a line of its own.
        logger.info("push exemption set: plugin={!r} exempt={}", plugin_id, value)


@router.get("/tool-scope")
async def read_scope() -> dict:
    return await asyncio.to_thread(push_tool_scope)


@router.post("/tool-scope", dependencies=[Depends(require_plugin_token_mutation_access)])
async def change_scope(body: PushToolScopeChange) -> dict:
    """Not all or nothing: after an error, read what holds. The page sends one change at a time."""
    try:
        if body.add or body.remove:
            with bounded_operation_wait(20.0):
                await _change_exemptions(body.add, body.remove)
        if body.own_tools_only is not None:
            await asyncio.to_thread(set_own_tools_only, body.own_tools_only)
        scope = await asyncio.to_thread(push_tool_scope)
    except PluginOperationBusy:
        raise HTTPException(409, {"code": "PLUGIN_OPERATION_BUSY"}) from None
    except ServerDomainError as exc:
        raise_http_from_domain(exc, logger=logger, include_details=True)
    except OSError as exc:
        logger.warning("push tool scope could not be written: error={}", type(exc).__name__)
        raise HTTPException(500, {"code": "push_tool_scope_write_failed"}) from None
    # It decides what strangers' words may set off: leave a trace of every change.
    logger.info(
        "push tool scope set: own_tools_only={} exempt_count={}",
        scope["own_tools_only"], None if scope["exempt"] is None else len(scope["exempt"]),
    )
    return scope
