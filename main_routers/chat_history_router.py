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
from utils.character_memory import is_legacy_vector_store_dir
from utils.config_manager import get_config_manager

_SQLITE_INT64_MAX = (1 << 63) - 1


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


def _discover_memory_dir_characters(memory_root: Path) -> set[str]:
    """Collect character names from recent files and non-symlink time_indexed.db folders."""
    from main_routers.memory_router.paths import (
        extract_catgirl_name_from_recent_filename,
        iter_recent_memory_files,
    )

    found: set[str] = set()
    try:
        for filename in iter_recent_memory_files(memory_root):
            name = extract_catgirl_name_from_recent_filename(filename)
            if name:
                found.add(name)
    except OSError:
        # Best-effort: unreadable recent files must not hide configured or archive-only characters.
        pass

    try:
        if not memory_root.exists() or not memory_root.is_dir():
            return found
        children = list(memory_root.iterdir())
    except OSError:
        return found

    for child in children:
        name = child.name
        if (
            not name
            or name in (".", "..")
            or len(name) > 200
            or any(ch in name for ch in "/\\\0")
        ):
            continue
        try:
            if (
                child.is_symlink()
                or not child.is_dir()
                or is_legacy_vector_store_dir(memory_root, name)
            ):
                continue
            db_path = child / "time_indexed.db"
            if db_path.is_file() and not db_path.is_symlink():
                found.add(name)
        except OSError:
            continue

    return found


async def _allowed_characters() -> list[str]:
    """Return sorted character names known to config or the runtime memory root."""
    cm = get_config_manager()
    data = await cm.aload_characters()
    catgirls = data.get("猫娘", {}) if isinstance(data, dict) else {}
    allowed = {name for name in catgirls if isinstance(name, str) and name}

    memory_dir = getattr(cm, "memory_dir", None)
    if memory_dir:
        allowed.update(
            await asyncio.to_thread(_discover_memory_dir_characters, Path(memory_dir))
        )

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
    cursor: int = Query(default=0, ge=0, le=_SQLITE_INT64_MAX),
    limit: int = Query(default=30, ge=1, le=100),
    order: Literal["asc", "desc"] = "desc",
    anchor: int | None = Query(default=None, ge=1, le=_SQLITE_INT64_MAX),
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
