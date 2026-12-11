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
"""Read-only chat history browsing endpoints for the memory browser."""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from services.chat_history.store import HistoryUnavailable, browse
from utils.config_manager import get_config_manager


async def local_access(request: Request, response: Response) -> None:
    """Require local or authorized instance browser access and disable caching."""
    from main_routers.local_access import validate_local_browser_request

    response.headers["Cache-Control"] = "no-store"
    err = validate_local_browser_request(request)
    if err is not None:
        status_code, error_code, _message = err
        raise HTTPException(status_code=status_code, detail=error_code)


router = APIRouter(
    prefix="/api/chat-history",
    tags=["chat-history"],
    dependencies=[Depends(local_access)],
)


async def _allowed_characters() -> list[str]:
    """Return sorted character names known to config or the runtime memory root."""
    cm = get_config_manager()
    data = await cm.aload_characters()
    catgirls = data.get("猫娘", {}) if isinstance(data, dict) else {}
    allowed = {name for name in catgirls if isinstance(name, str) and name}

    memory_dir = getattr(cm, "memory_dir", None)
    if memory_dir:
        from main_routers.memory_router.paths import (
            extract_catgirl_name_from_recent_filename,
            iter_recent_memory_files,
        )

        recent_files = await asyncio.to_thread(
            iter_recent_memory_files, Path(memory_dir)
        )
        for filename in recent_files:
            name = extract_catgirl_name_from_recent_filename(filename)
            if name:
                allowed.add(name)

    return sorted(allowed)


def _read_page(character: str, **options) -> dict:
    """Read one bounded history page from the runtime memory directory."""
    cm = get_config_manager()
    return browse(cm.memory_dir, character, **options)


@router.get("/characters")
async def list_characters() -> dict[str, list[str]]:
    """List characters eligible for read-only chat history browsing."""
    return {"characters": await _allowed_characters()}


@router.get("/messages")
async def get_messages(
    character: str = Query(min_length=1, max_length=200),
    day: date | None = None,
    q: str = Query(default="", max_length=200),
    role: Literal["all", "user", "assistant"] = "all",
    cursor: int = Query(default=0, ge=0),
    limit: int = Query(default=30, ge=1, le=100),
    order: Literal["asc", "desc"] = "desc",
    anchor: int | None = Query(default=None, ge=1),
) -> dict:
    """Browse, search, or fetch same-session context from saved chat history."""
    if character not in await _allowed_characters():
        raise HTTPException(status_code=404, detail="character_not_found")
    try:
        return await asyncio.to_thread(
            _read_page,
            character,
            day=day.isoformat() if day else None,
            query=q.strip(),
            role=role,
            cursor=cursor,
            limit=limit,
            order=order,
            anchor=anchor,
        )
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid_character") from None
    except LookupError:
        raise HTTPException(status_code=404, detail="message_not_found") from None
    except (HistoryUnavailable, OSError):
        raise HTTPException(status_code=503, detail="history_unavailable") from None
