"""Platform-neutral, authenticated console discovery and lifecycle endpoints."""
from __future__ import annotations

import asyncio
from typing import Any
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from utils.instance_access import instance_key, _internal_service_identity


async def platform_state_events(registry):
    """Coalesce invalidations without polling state or exposing transport payloads."""
    changed = asyncio.Event()
    unsubscribe = registry.subscribe_changes(changed.set)
    try:
        # Subscribe before the initial event so a concurrent mutation cannot be lost.
        changed.set()
        while not registry.closed:
            await changed.wait()
            changed.clear()
            if registry.closed:
                break
            yield "event: changed\ndata: {}\n\n"
    finally:
        unsubscribe()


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

    @router.get("/platform-adapters/events")
    async def events() -> StreamingResponse:
        registry = (await get_host()).platform_adapters
        return StreamingResponse(platform_state_events(registry), media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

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




class PlatformAdmissionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    character: str = Field(min_length=1, max_length=128)
    platform: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    sender_id: str = Field(min_length=1, max_length=256)
    chat_id: str = Field(min_length=1, max_length=256)
    lease_token: str = Field(min_length=1, max_length=128)
    request_id: str = Field(min_length=1, max_length=256)
    admission_token: str = Field(default="", max_length=128)
    confirmed_unstarted: bool = False  # Signed Main-only proof; never accepted on public ingress.



def build_platform_internal_router(get_host: Any) -> APIRouter:
    """Service-proof-only live admission, separate from browser console auth."""
    router = APIRouter(prefix="/internal/platform")

    async def check(request: Request, body: PlatformAdmissionBody, *, commit_admission=False):
        key = await asyncio.to_thread(instance_key)
        if _internal_service_identity(request, key) != "internal":
            raise HTTPException(403, "internal_service_required")
        try:
            host = await get_host()
            allowed = await host.channel_adapter.authorize_owner_core(
                **body.model_dump(), commit_admission=commit_admission)
        except Exception:
            allowed = None
        return {"authorized": allowed}

    @router.post("/authorize")
    async def authorize(request: Request, body: PlatformAdmissionBody):
        return await check(request, body)

    @router.post("/admit")
    async def admit(request: Request, body: PlatformAdmissionBody):
        return await check(request, body, commit_admission=True)

    return router
