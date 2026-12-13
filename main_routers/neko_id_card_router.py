# -*- coding: utf-8 -*-
"""Neko ID card API.

Renders an ID card for a catgirl on demand and returns it as PNG. Everything
happens locally: no model call, no network, no file the caller can point at.
"""

from __future__ import annotations

import io
import os
import tempfile

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response

from main_routers.cookies_login_router import verify_local_access
from utils.neko_id_card_render import render_back, render_card

router = APIRouter(
    prefix="/api/neko-id-card",
    tags=["neko-id-card"],
    dependencies=[Depends(verify_local_access)],
)

_MAX_TEXT = 64
_MAX_AGE = 999


def _clean(value: str, fallback: str = "") -> str:
    text = (value or "").strip()
    if not text:
        return fallback
    return text[:_MAX_TEXT]


def _render_png(side: str, name: str, race: str, age: str, self_call: str) -> bytes:
    handle, path = tempfile.mkstemp(prefix="neko_id_card_", suffix=".png")
    os.close(handle)
    try:
        if side == "back":
            render_back(name=name, out_path=path)
        else:
            render_card(name=name, race=race, age=age, self_call=self_call, out_path=path)
        with open(path, "rb") as fh:
            return fh.read()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


@router.get("/image")
async def get_id_card_image(
    name: str = Query(..., description="猫娘名字"),
    age: str = Query(..., description="年龄"),
    race: str = Query("猫娘", description="种族"),
    self_call: str = Query("本喵", description="自称"),
    side: str = Query("front", pattern="^(front|back)$", description="正面或反面"),
) -> Response:
    """Return one side of the card as PNG."""
    clean_name = _clean(name)
    if not clean_name:
        return JSONResponse(status_code=400, content={"ok": False, "error": "name is required"})

    clean_age = _clean(age)
    if not clean_age.isdigit() or not 0 < int(clean_age) < _MAX_AGE:
        return JSONResponse(status_code=400, content={"ok": False, "error": "age must be a number"})

    try:
        payload = _render_png(
            side=side,
            name=clean_name,
            race=_clean(race, "猫娘"),
            age=clean_age,
            self_call=_clean(self_call, "本喵"),
        )
    except Exception as exc:  # rendering must fail loudly, not silently
        return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})

    filename = f"neko_id_card_{side}.png"
    return Response(
        content=payload,
        media_type="image/png",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )
