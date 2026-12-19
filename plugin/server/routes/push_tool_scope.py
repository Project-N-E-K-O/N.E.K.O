"""Read and write which tools a plugin's push may make the character use."""
from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from plugin.logging_config import get_logger
from plugin.server.infrastructure.mutation_auth import require_plugin_token_mutation_access
from plugin.server.infrastructure.push_tool_scope import (
    MAX_EXEMPT,
    MAX_PLUGIN_ID_LENGTH,
    change_push_tool_scope,
    load_push_tool_scope,
)

router = APIRouter(prefix="/plugin-push", tags=["plugin-push"])
logger = get_logger("server.routes.push_tool_scope")


PluginIds = Annotated[
    list[Annotated[str, StringConstraints(max_length=MAX_PLUGIN_ID_LENGTH)]], Field(max_length=MAX_EXEMPT)
]


class PushToolScopeChange(BaseModel):
    """What to change; what is left out stays as it is."""

    model_config = ConfigDict(extra="forbid")

    own_tools_only: StrictBool | None = None
    add: PluginIds = []
    remove: PluginIds = []


@router.get("/tool-scope")
async def read_scope() -> dict:
    try:
        return (await asyncio.to_thread(load_push_tool_scope)).as_dict()
    except OSError:
        raise HTTPException(503, {"code": "push_tool_scope_unreadable"}) from None


@router.post("/tool-scope", dependencies=[Depends(require_plugin_token_mutation_access)])
async def change_scope(body: PushToolScopeChange) -> dict:
    try:
        scope = await asyncio.to_thread(
            change_push_tool_scope, own_tools_only=body.own_tools_only, add=body.add, remove=body.remove,
        )
    except ValueError:
        raise HTTPException(422, {"code": "push_tool_scope_too_many"}) from None
    except OSError as exc:
        logger.warning("push tool scope could not be written: error={}", type(exc).__name__)
        raise HTTPException(500, {"code": "push_tool_scope_write_failed"}) from None
    # It decides what strangers' words may set off: leave a trace of every change.
    logger.warning(
        "push tool scope set: own_tools_only={} exempt_count={}", scope.own_tools_only, len(scope.exempt),
    )
    return scope.as_dict()
