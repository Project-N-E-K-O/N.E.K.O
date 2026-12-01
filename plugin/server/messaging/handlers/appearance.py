"""Private appearance input for the reviewed Theme Studio package."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from config.appearance import approved_theme_market_id, approved_theme_package_sha256
from plugin.core.image_store import get_image_store
from plugin.core.rpc import RpcContext, RpcRemoteError
from plugin.server.application.install_source import InstallSourceError, get_install_source_manager
from plugin.server.application.install_source.models import SourceDetailImported, SourceDetailMarket
from plugin.server.infrastructure.config_paths import _resolve_registered_plugin_config_path
from plugin.server.infrastructure.mutation_auth import _local_request

_THEME_PLUGIN_ID = "neko_theme_studio"
_LEASE_SECONDS = 10
_MAX_RECORD_BYTES = 4096
_MAX_IMAGE_BYTES = 4 * 1024 * 1024
_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})

_Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")]
_Opacity = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class _Palette(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    accent: _Color | None = None
    surface: _Color | None = None
    text: _Color | None = None
    assistant_bubble: _Color | None = None
    user_bubble: _Color | None = None
    panel_opacity: _Opacity | None = None
    bubble_opacity: _Opacity | None = None
    tint: _Color | None = None
    blur_px: Annotated[int, Field(ge=0, le=24)] | None = None
    background_image_id: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None


class _Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    version: Literal[1]
    light: _Palette
    dark: _Palette


@dataclass(frozen=True, slots=True)
class _Publication:
    digest: str
    deadline: float
    body: bytes


_publication: _Publication | None = None
router = APIRouter(include_in_schema=False)


def _approved_digest(plugin_id: str) -> str | None:
    if plugin_id != _THEME_PLUGIN_ID:
        return None
    expected_digest = approved_theme_package_sha256()
    expected_market_id = approved_theme_market_id()
    if expected_digest is None and expected_market_id is None:
        return None
    manager = get_install_source_manager()
    if manager is None or manager.is_degraded:
        return None
    try:
        manifest = _resolve_registered_plugin_config_path(plugin_id)
        entry = manager.entry_for_directory(manifest.parent, path_resolved=True) if manifest is not None else None
    except (TimeoutError, InstallSourceError):
        return None
    if entry is None or entry.removed or entry.root_id != "user" or entry.plugin_id != plugin_id:
        return None
    detail = entry.source_detail
    if entry.channel == "market" and isinstance(detail, SourceDetailMarket):
        # Market installs verify the package against the catalog before recording it.
        # The digest still binds each snapshot to the package currently installed.
        if detail.plugin_market_id == expected_market_id and detail.package_sha256:
            return detail.package_sha256
        actual = detail.package_sha256
    elif entry.channel == "imported" and isinstance(detail, SourceDetailImported):
        actual = detail.package_sha256
    else:
        return None
    return expected_digest if actual == expected_digest else None


async def handle_private_appearance(ctx: RpcContext, request: dict[str, object]) -> object:
    """Publish or clear a data-only snapshot using the transport-bound identity."""
    global _publication
    digest = await asyncio.to_thread(_approved_digest, ctx.from_plugin)
    if digest is None:
        raise RpcRemoteError({"code": "PERMISSION_DENIED", "message": "Private appearance provider is not approved"})
    if "snapshot" not in request:
        raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "Missing appearance snapshot"})
    snapshot = request["snapshot"]
    if snapshot is None:
        _publication = None
        return {"ok": True}
    try:
        parsed = _Snapshot.model_validate(snapshot)
    except ValidationError:
        raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "Invalid appearance snapshot"}) from None
    for palette in (parsed.light, parsed.dark):
        if palette.background_image_id is not None:
            image = get_image_store().get(palette.background_image_id)
            if image is None or image.mime not in _IMAGE_TYPES or len(image.data) > _MAX_IMAGE_BYTES:
                raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "Unknown or unsupported appearance image"})
    body = parsed.model_dump_json(exclude_none=True).encode("utf-8")
    if len(body) > _MAX_RECORD_BYTES:
        raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "Appearance snapshot exceeds its size limit"})
    _publication = _Publication(digest, time.monotonic() + _LEASE_SECONDS, body)
    return {"ok": True}


@router.get("/_internal/appearance/snapshot")
async def private_appearance_snapshot(request: Request) -> Response:
    if not _local_request(request) or any(h in request.headers for h in ("origin", "referer", "sec-fetch-site")):
        raise HTTPException(status_code=404)
    published = _publication
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if published is None or published.deadline <= time.monotonic():
        return Response(status_code=204, headers=headers)
    digest = await asyncio.to_thread(_approved_digest, _THEME_PLUGIN_ID)
    published = _publication
    if published is None or digest != published.digest or published.deadline <= time.monotonic():
        return Response(status_code=204, headers=headers)
    headers["X-Neko-Appearance-Version"] = "1"
    return Response(published.body, media_type="application/json", headers=headers)
