# -*- coding: utf-8 -*-
"""Neko ID card API.

Renders an ID card for a catgirl on demand and returns it as PNG. Everything
happens locally: no model call, no network, no file the caller can point at.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import os
import re
import tempfile

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response

from main_routers.cookies_login_router import verify_local_access
from utils.neko_id_card_render import generate_card_no, render_back, render_card

router = APIRouter(
    prefix="/api/neko-id-card",
    tags=["neko-id-card"],
    dependencies=[Depends(verify_local_access)],
)

_MAX_TEXT = 64
_MAX_AGE = 999
_CARD_NO_RE = re.compile(r"^[0-9]{17}[0-9X]$")
_ISSUE_DATE_RE = re.compile(r"^[0-9]{4}\.[0-9]{2}\.[0-9]{2}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _clean(value: str, fallback: str = "") -> str:
    text = _CONTROL_RE.sub("", value or "").strip()
    if not text:
        return fallback
    return text[:_MAX_TEXT]


def _bad_request(message: str) -> JSONResponse:
    return JSONResponse(status_code=400, content={"ok": False, "error": message})


def _valid_issue_date(value: str) -> bool:
    if not _ISSUE_DATE_RE.match(value):
        return False
    try:
        _dt.datetime.strptime(value, "%Y.%m.%d")
    except ValueError:
        return False
    return True


def _render_png(
    side: str,
    name: str,
    race: str,
    age: str,
    self_call: str,
    card_no: str,
    issue_date: str,
) -> bytes:
    handle, path = tempfile.mkstemp(prefix="neko_id_card_", suffix=".png")
    os.close(handle)
    try:
        if side == "back":
            render_back(
                name=name,
                card_no=card_no,
                issue_date=issue_date,
                age=age,
                out_path=path,
            )
        else:
            render_card(
                name=name,
                race=race,
                age=age,
                self_call=self_call,
                issue_date=issue_date,
                card_no=card_no,
                out_path=path,
            )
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
    card_no: str = Query("", description="复用的证件号，留空则新生成"),
    issue_date: str = Query("", description="复用的签发日期，格式 YYYY.MM.DD"),
) -> Response:
    """Return one side of the card as PNG.

    The response carries the card number and issue date in headers so the other
    side can be requested with the same identity.
    """
    clean_name = _clean(name)
    if not clean_name:
        return _bad_request("name is required")

    clean_age = _clean(age)
    try:
        age_value = int(clean_age)
    except (TypeError, ValueError):
        return _bad_request("age must be a number")
    if not 0 < age_value < _MAX_AGE:
        return _bad_request("age must be a number")

    clean_card_no = (card_no or "").strip().upper()
    if not clean_card_no.isascii():
        return _bad_request("card_no must be ASCII digits")
    if clean_card_no and not _CARD_NO_RE.match(clean_card_no):
        return _bad_request("card_no must be 18 digits")

    clean_issue_date = (issue_date or "").strip()
    if not clean_issue_date.isascii():
        return _bad_request("issue_date must be ASCII")
    if clean_issue_date and not _valid_issue_date(clean_issue_date):
        return _bad_request("issue_date must be YYYY.MM.DD")

    if clean_card_no and clean_issue_date:
        used_card_no, used_issue_date = clean_card_no, clean_issue_date
    elif clean_card_no or clean_issue_date:
        return _bad_request("card_no and issue_date must be given together")
    else:
        used_card_no, used_issue_date = generate_card_no(clean_name, str(age_value), clean_issue_date or None)

    try:
        payload = await asyncio.to_thread(
            _render_png,
            side=side,
            name=clean_name,
            race=_clean(race, "猫娘"),
            age=str(age_value),
            self_call=_clean(self_call, "本喵"),
            card_no=used_card_no,
            issue_date=used_issue_date,
        )
    except Exception as exc:  # rendering must fail loudly, not silently
        return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})

    filename = f"neko_id_card_{side}.png"
    return Response(
        content=payload,
        media_type="image/png",
        headers={
            "Content-Disposition": f'inline; filename="{filename}"',
            "X-Neko-Card-No": used_card_no,
            "X-Neko-Issue-Date": used_issue_date,
        },
    )
