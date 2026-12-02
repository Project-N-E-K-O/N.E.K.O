"""Publish typed host appearance data with explicit plugin permission."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from config.appearance import APPEARANCE_MAX_SNAPSHOT_BYTES, APPEARANCE_SNAPSHOT_PATH, APPEARANCE_VERSION_HEADER
from plugin.core.image_store import get_image_store
from plugin.core.rpc import RpcContext, RpcRemoteError
from plugin.sdk.shared.permissions import PERMISSIONS
from plugin.server.application.install_source import InstallSourceError, get_install_source_manager
from plugin.server.application.install_source.models import SourceDetailImported, SourceDetailMarket
from plugin.server.application.plugins import permission_service
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.config_paths import _resolve_registered_plugin_config_path
from plugin.server.infrastructure.mutation_auth import _local_request
from plugin.server.infrastructure.plugin_permissions import PluginSource

_PERMISSION = PERMISSIONS["plugin_sdk.appearance:publish"].id
_LEASE_SECONDS = 10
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
    plugin_id: str
    digest: str
    deadline: float
    body: bytes


_publication: _Publication | None = None
router = APIRouter(include_in_schema=False)


def _approved_digest(plugin_id: str) -> str | None:
    manager = get_install_source_manager()
    if manager is None:
        return None
    if manager.is_degraded:
        raise InstallSourceError("INSTALL_SOURCE_UNAVAILABLE", "Plugin install source is unavailable")
    manifest = _resolve_registered_plugin_config_path(plugin_id)
    if manifest is None:
        return None
    entry = manager.entry_for_directory(manifest.parent, path_resolved=True)
    if entry is None or entry.removed or entry.root_id != "user" or entry.plugin_id != plugin_id:
        return None
    detail = entry.source_detail
    if not isinstance(detail, (SourceDetailMarket, SourceDetailImported)) or not detail.package_sha256:
        return None
    source = permission_service.install_permission_source(entry)
    if source is None:
        return None
    record = permission_service.permission_store.read(plugin_id)
    if PluginSource.from_dict(record.get("source")) != source:
        return None
    # A running theme affects the host even when the plugin panel is closed.
    grant = permission_service.record_states(record, checks_off=False)[_PERMISSION]
    return detail.package_sha256 if grant.status == "granted" and grant.background else None


async def handle_private_appearance(ctx: RpcContext, request: dict[str, object]) -> object:
    """Publish or clear a data-only snapshot using the transport-bound identity."""
    global _publication
    plugin_id = ctx.from_plugin
    try:
        digest = await asyncio.to_thread(_approved_digest, plugin_id)
    except (TimeoutError, InstallSourceError, ServerDomainError):
        raise RpcRemoteError({"code": "PLUGIN_UNAVAILABLE", "message": "Appearance permission is unavailable"}) from None
    if digest is None:
        raise RpcRemoteError({"code": "PERMISSION_DENIED", "message": "Appearance publishing requires an anytime grant"})
    if "snapshot" not in request:
        raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "Missing appearance snapshot"})
    snapshot = request["snapshot"]
    if snapshot is None:
        if _publication is not None and _publication.plugin_id == plugin_id:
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
    if len(body) > APPEARANCE_MAX_SNAPSHOT_BYTES:
        raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "Appearance snapshot exceeds its size limit"})
    _publication = _Publication(plugin_id, digest, time.monotonic() + _LEASE_SECONDS, body)
    return {"ok": True}


@router.get(APPEARANCE_SNAPSHOT_PATH)
async def private_appearance_snapshot(request: Request) -> Response:
    global _publication
    if not _local_request(request) or any(h in request.headers for h in ("origin", "referer", "sec-fetch-site")):
        raise HTTPException(status_code=404)
    checked = _publication
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if checked is None or checked.deadline <= time.monotonic():
        return Response(status_code=204, headers=headers)
    try:
        digest = await asyncio.to_thread(_approved_digest, checked.plugin_id)
    except (TimeoutError, InstallSourceError, ServerDomainError):
        return Response(status_code=503, headers=headers)
    published = _publication
    if published is None or published.deadline <= time.monotonic():
        return Response(status_code=204, headers=headers)
    if (published.plugin_id, published.digest) != (checked.plugin_id, checked.digest):
        # Another provider or package published while this check was running.
        return Response(status_code=503, headers=headers)
    if digest != published.digest:
        _publication = None
        return Response(status_code=204, headers=headers)
    headers[APPEARANCE_VERSION_HEADER] = "1"
    return Response(published.body, media_type="application/json", headers=headers)
