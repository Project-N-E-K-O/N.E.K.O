"""Builtin messenger console endpoints; inherit console token authorization."""
from __future__ import annotations

from typing import Any
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from nekopower.host.messenger_settings import SettingsConflict


class QQConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_id: str = Field(min_length=1, max_length=32)
    client_secret: str | None = Field(default=None, max_length=512)
    sandbox: StrictBool = False
    revision: int = Field(ge=0, strict=True)


class QQRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0, strict=True)


class QQAutoConnect(QQRevision):
    auto_connect: StrictBool


class QQSession(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


def register_builtin_messenger_routes(router: APIRouter, get_host: Any) -> None:
    async def qq_adapter() -> Any:
        host = await get_host()
        try:
            return host.platform_adapters.get("qq-official")
        except KeyError:
            raise HTTPException(404, {"code": "platform_adapter_not_found"}) from None

    async def call(method: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return await method(*args, **kwargs)
        except SettingsConflict:
            raise HTTPException(409, {"code": "settings_changed_reload"}) from None
        except ValueError as exc:
            code = str(exc).split(":", 1)[0]
            raise HTTPException(409 if code in {"platform_already_bound", "stop_before_configuring"} else 400,
                                {"code": code}) from None
        except (OSError, RuntimeError):
            raise HTTPException(503, {"code": "messenger_settings_unavailable"}) from None

    @router.get("/adapters/qq-official")
    async def status() -> dict:
        adapter = await qq_adapter()
        return await call(adapter.snapshot)

    @router.post("/adapters/qq-official/config")
    async def configure(body: QQConfig) -> dict:
        adapter = await qq_adapter()
        return await call(adapter.configure, **body.model_dump())

    @router.post("/adapters/qq-official/auto-connect")
    async def auto_connect(body: QQAutoConnect) -> dict:
        adapter = await qq_adapter()
        return await call(adapter.set_auto_connect, **body.model_dump())

    @router.post("/adapters/qq-official/start")
    async def start() -> dict:
        adapter = await qq_adapter()
        return await call(adapter.start)

    @router.post("/adapters/qq-official/stop")
    async def stop() -> dict:
        adapter = await qq_adapter()
        return await call(adapter.stop)

    @router.post("/adapters/qq-official/qr/start")
    async def qr_start(body: QQRevision) -> dict:
        adapter = await qq_adapter()
        return await call(adapter.qr_start, **body.model_dump())

    @router.post("/adapters/qq-official/qr/poll")
    async def qr_poll(body: QQSession) -> dict:
        adapter = await qq_adapter()
        return await call(adapter.qr_poll, **body.model_dump())

    @router.post("/adapters/qq-official/qr/cancel")
    async def qr_cancel(body: QQSession) -> dict:
        adapter = await qq_adapter()
        return await call(adapter.qr_cancel, **body.model_dump())
