# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Loopback-only API for user chat stickers and built-in cat stickers."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from main_routers.cookies_login_router import verify_local_access
from main_routers.shared_state import get_config_manager
from main_routers.system_router._shared import _validate_local_mutation_request
from utils.cloudsave_runtime import MaintenanceModeError, maintenance_error_payload
from utils.sticker_vision import describe_sticker_image, is_sticker_vision_available
from utils.user_sticker_store import (
    USER_STICKER_LIMITS,
    UserStickerStoreError,
    get_user_sticker_store,
    prepare_sticker_upload,
)

router = APIRouter(
    prefix="/api/stickers",
    tags=["stickers"],
    dependencies=[Depends(verify_local_access)],
)


class StickerUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = None
    description: str | None = None


class StickerOrderBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order: list[str] | None = None
    hiddenBuiltins: list[str] | None = None
    language: str | None = None


def _error_response(exc: UserStickerStoreError) -> JSONResponse:
    detail: dict[str, Any] = {}
    if exc.field is not None:
        detail["field"] = exc.field
    return JSONResponse(
        status_code=exc.status_code,
        content={"ok": False, "error_code": exc.code, "error": str(exc), **detail},
    )


async def _read_upload_limited(upload: UploadFile, maximum: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(min(512 * 1024, maximum + 1))
        if not chunk:
            break
        total += len(chunk)
        if total > maximum:
            raise UserStickerStoreError(
                "image_too_large",
                "Sticker image exceeds the 4 MB limit",
                status_code=413,
                field="file",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_bool_form(raw: str | None, *, default: bool = True) -> bool:
    if raw is None:
        return default
    val = raw.strip().lower()
    if val in {"0", "false", "no", "off"}:
        return False
    if val in {"1", "true", "yes", "on"}:
        return True
    return default


@router.get("")
async def list_stickers(language: str | None = None):
    cm = get_config_manager()
    store = get_user_sticker_store(cm)
    try:
        catalog = await asyncio.to_thread(store.list_stickers, language=language)
        vision_available = await asyncio.to_thread(is_sticker_vision_available, cm)
    except UserStickerStoreError as exc:
        return _error_response(exc)
    except MaintenanceModeError as exc:
        return JSONResponse(status_code=409, content=maintenance_error_payload(exc))
    return {"ok": True, "visionAvailable": vision_available, **catalog}


@router.post("")
async def create_sticker(
    request: Request,
    file: UploadFile = File(...),
    label: str | None = Form(None),
    description: str | None = Form(None),
    auto_describe: str | None = Form("true"),
    language: str | None = Form(None),
):
    rejected = _validate_local_mutation_request(request)
    if rejected is not None:
        return rejected

    cm = get_config_manager()
    store = get_user_sticker_store(cm)
    try:
        raw_bytes = await _read_upload_limited(file, USER_STICKER_LIMITS["maxImageBytes"])
        prepared = await asyncio.to_thread(prepare_sticker_upload, raw_bytes)

        user_label = label.strip() if isinstance(label, str) and label.strip() else None
        user_desc = description.strip() if isinstance(description, str) and description.strip() else None
        want_auto = _parse_bool_form(auto_describe, default=True)

        vision_status = "manual"
        final_label = user_label
        final_desc = user_desc

        if want_auto and (final_label is None or final_desc is None):
            vision = await describe_sticker_image(
                cm,
                prepared.data,
                language=language,
                filename=file.filename,
                require_label=user_label is None,
                require_description=user_desc is None,
            )
            vision_status = vision.status
            if final_label is None:
                final_label = vision.label
            if final_desc is None:
                final_desc = vision.description

        item = await asyncio.to_thread(
            store.create_sticker,
            prepared,
            label=final_label,
            description=final_desc,
            filename=file.filename,
            language=language,
            vision_status=vision_status,
        )
    except UserStickerStoreError as exc:
        return _error_response(exc)
    except MaintenanceModeError as exc:
        return JSONResponse(status_code=409, content=maintenance_error_payload(exc))
    finally:
        await file.close()

    return JSONResponse(
        status_code=201,
        content={"ok": True, "item": item, "visionStatus": vision_status},
    )


@router.put("/order")
async def update_sticker_order(request: Request, body: StickerOrderBody):
    rejected = _validate_local_mutation_request(request)
    if rejected is not None:
        return rejected

    store = get_user_sticker_store(get_config_manager())
    try:
        catalog = await asyncio.to_thread(
            store.update_preferences,
            order=body.order,
            hidden_builtins=body.hiddenBuiltins,
            language=body.language,
        )
    except UserStickerStoreError as exc:
        return _error_response(exc)
    except MaintenanceModeError as exc:
        return JSONResponse(status_code=409, content=maintenance_error_payload(exc))
    return {"ok": True, **catalog}


@router.patch("/{sticker_id}")
async def update_sticker(request: Request, sticker_id: str, body: StickerUpdateBody):
    rejected = _validate_local_mutation_request(request)
    if rejected is not None:
        return rejected

    if body.label is None and body.description is None:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error_code": "no_fields_to_update", "error": "Nothing to update"},
        )

    store = get_user_sticker_store(get_config_manager())
    try:
        item = await asyncio.to_thread(
            store.update_sticker,
            sticker_id,
            label=body.label,
            description=body.description,
        )
    except UserStickerStoreError as exc:
        return _error_response(exc)
    except MaintenanceModeError as exc:
        return JSONResponse(status_code=409, content=maintenance_error_payload(exc))
    return {"ok": True, "item": item}


@router.delete("/{sticker_id}")
async def delete_sticker(request: Request, sticker_id: str):
    rejected = _validate_local_mutation_request(request)
    if rejected is not None:
        return rejected

    store = get_user_sticker_store(get_config_manager())
    try:
        deleted_id = await asyncio.to_thread(store.delete_sticker, sticker_id)
    except UserStickerStoreError as exc:
        return _error_response(exc)
    except MaintenanceModeError as exc:
        return JSONResponse(status_code=409, content=maintenance_error_payload(exc))
    return {"ok": True, "deletedId": deleted_id}


@router.get("/{sticker_id}/file")
async def get_sticker_file(request: Request, sticker_id: str):
    store = get_user_sticker_store(get_config_manager())
    try:
        data, mime, etag = await asyncio.to_thread(store.read_sticker_file, sticker_id)
    except UserStickerStoreError as exc:
        return _error_response(exc)
    except MaintenanceModeError as exc:
        return JSONResponse(status_code=409, content=maintenance_error_payload(exc))

    quoted_etag = f'"{etag}"'
    if request.headers.get("if-none-match") == quoted_etag:
        return Response(
            status_code=304,
            headers={
                "ETag": quoted_etag,
                "Cache-Control": "private, max-age=86400",
                "X-Content-Type-Options": "nosniff",
            },
        )
    return Response(
        content=data,
        media_type=mime,
        headers={
            "ETag": quoted_etag,
            "Cache-Control": "private, max-age=86400",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
        },
    )
