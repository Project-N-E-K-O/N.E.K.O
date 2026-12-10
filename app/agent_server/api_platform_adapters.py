"""Platform-neutral, authenticated console discovery and lifecycle endpoints."""
from __future__ import annotations

import asyncio
import json
from typing import Any
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from config import nekopower_settings as settings
from utils.instance_access import instance_key, _internal_service_identity


def register_platform_adapter_routes(router: APIRouter, get_host: Any) -> None:
    async def registry_and_adapter(adapter_id: str) -> tuple[Any, Any]:
        registry = (await get_host()).platform_adapters
        try:
            return registry, registry.get(adapter_id)
        except KeyError:
            raise HTTPException(404, {"code": "platform_adapter_not_found"}) from None

    @router.get("/platform-adapters")
    async def catalog() -> dict:
        registry = (await get_host()).platform_adapters
        return {"adapters": await registry.snapshots()}

    @router.get("/platform-adapters/{adapter_id}")
    async def status(adapter_id: str) -> dict:
        registry, _ = await registry_and_adapter(adapter_id)
        return await registry.snapshot(adapter_id)

    async def control(adapter_id: str, method: str) -> dict:
        registry, _ = await registry_and_adapter(adapter_id)
        try:
            return await registry.control(adapter_id, method)
        except Exception:
            # Never serialize transport exceptions, credentials, IDs or upstream bodies.
            raise HTTPException(503, {"code": "platform_adapter_action_failed"}) from None

    @router.post("/platform-adapters/{adapter_id}/start")
    async def start(adapter_id: str) -> dict:
        return await control(adapter_id, "start")

    @router.post("/platform-adapters/{adapter_id}/stop")
    async def stop(adapter_id: str) -> dict:
        return await control(adapter_id, "stop")


class PlatformSpeechBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message_id: int = Field(gt=0, strict=True)
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    transcripts: dict[str, str] = Field(max_length=settings.PLATFORM_INPUT_MAX_ATTACHMENTS)
    media_complete: bool | None = Field(default=None, strict=True)

    @field_validator("transcripts")
    @classmethod
    def bound_transcripts(cls, value):
        for index, text in value.items():
            if (not index.isascii() or not index.isdigit() or len(index) > 3
                    or str(int(index)) != index
                    or not 0 <= int(index) < settings.PLATFORM_INPUT_MAX_ATTACHMENTS
                    or not text.strip() or len(text) > settings.PLATFORM_CORE_MAX_TEXT_CHARS):
                raise ValueError("invalid_speech")
        return value


class PlatformAdmissionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    character: str = Field(min_length=1, max_length=128)
    platform: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    sender_id: str = Field(min_length=1, max_length=256)
    chat_id: str = Field(min_length=1, max_length=256)
    speech: list[PlatformSpeechBody] = Field(default_factory=list, max_length=settings.PLATFORM_MEDIA_MAX_MESSAGES)

    @field_validator("speech")
    @classmethod
    def bound_speech(cls, value):
        if len(json.dumps([item.model_dump() for item in value], ensure_ascii=False)) > settings.PLATFORM_MEDIA_WIRE_CHARS:
            raise ValueError("speech_too_large")
        return value


def build_platform_internal_router(get_host: Any) -> APIRouter:
    """Service-proof-only live admission, separate from browser console auth."""
    router = APIRouter(prefix="/internal/platform")

    @router.post("/authorize")
    async def authorize(request: Request, body: PlatformAdmissionBody):
        key = await asyncio.to_thread(instance_key)
        if _internal_service_identity(request, key) != "internal":
            raise HTTPException(403, "internal_service_required")
        try:
            host = await get_host()
            allowed = await host.channel_adapter.authorize_owner_core(**body.model_dump())
        except Exception:
            allowed = None
        return {"authorized": allowed}

    return router
