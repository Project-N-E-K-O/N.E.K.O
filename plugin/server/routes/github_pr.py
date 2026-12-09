"""Private read-only bridge to the bundled GitHub PR plugin."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request
from filelock import Timeout as FileLockTimeout
from pydantic import BaseModel, Field

from plugin._types.exceptions import PluginError
from plugin.core.rpc import RpcClosedError
from plugin.core.state import state
from plugin.settings import BUILTIN_PLUGIN_CONFIG_ROOT
from utils.github_pr import GITHUB_PR_PLUGIN_READ_PATH
from utils.instance_access import verify_internal_service_request

if TYPE_CHECKING:
    from plugin.core.host import PluginHost

router = APIRouter()


class GitHubPRRead(BaseModel):
    url: str = Field(max_length=2048)
    head: str = Field(default="", max_length=64)
    trusted_only: bool = False


def _bundled_host() -> PluginHost | None:
    host = state.get_plugin_hosts_snapshot_cached(timeout=1.0).get("github_pr")
    if host is None or not host.is_alive():
        return None
    manifest = BUILTIN_PLUGIN_CONFIG_ROOT.resolve() / "github_pr" / "plugin.toml"
    config_path = Path(host.config_path)
    # The child loads its Python source from the manifest's containing directory.
    if config_path.parent.resolve() != manifest.parent or config_path.name != manifest.name:
        return None
    return host if config_path.resolve() == manifest else None


@router.post(GITHUB_PR_PLUGIN_READ_PATH)
async def read_github_pr(payload: GitHubPRRead, request: Request) -> dict[str, Any]:
    try:
        verified = await asyncio.to_thread(verify_internal_service_request, request)
    except (OSError, ValueError, FileLockTimeout):
        verified = False
    if not verified:
        raise HTTPException(status_code=403, detail="Internal service authorization required.")
    try:
        host = await asyncio.to_thread(_bundled_host)
        if host is None:
            raise HTTPException(status_code=503, detail="The bundled GitHub PR plugin is unavailable.")
        result = await host.trigger_host_only("pr_read", payload.model_dump(), timeout=26.0 if payload.head else 10.0)
    except (OSError, TimeoutError, PluginError, RpcClosedError) as exc:
        raise HTTPException(status_code=503, detail="The bundled GitHub PR query failed.") from exc
    if not isinstance(result, dict):
        raise HTTPException(status_code=502, detail="Invalid GitHub PR plugin response.")
    return result
