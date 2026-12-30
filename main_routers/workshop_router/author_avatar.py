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

"""Steam Workshop author avatars, loaded separately from subscription metadata."""

import asyncio
import io
import re
from weakref import WeakValueDictionary

from cachetools import TTLCache
from fastapi.responses import Response
from PIL import Image

from ..shared_state import get_steamworks
from . import ugc
from ._shared import logger, router


_avatars = TTLCache(maxsize=256, ttl=3600)
_unavailable = TTLCache(maxsize=256, ttl=10)
_avatar_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
_AVATAR_TIMEOUT = 3.0


def _read_avatar_png(owner: int) -> bytes | None:
    from steamworks._native_avatar import read_medium_avatar

    rgba = read_medium_avatar(owner)
    if not rgba:
        return None
    output = io.BytesIO()
    Image.frombytes("RGBA", (64, 64), rgba).save(output, format="PNG")
    return output.getvalue()


async def _load_avatar(owner: int) -> bytes | None:
    steam = get_steamworks()
    if steam is None:
        return None

    from steamworks._native_avatar import request_avatar

    waited = False
    while await asyncio.to_thread(request_avatar, owner):
        waited = True
        await asyncio.sleep(0.1)
        if get_steamworks() is not steam:
            return None
        steam.run_callbacks()

    if not waited:
        if get_steamworks() is not steam:
            return None
        return await asyncio.to_thread(_read_avatar_png, owner)

    # Steam can expose a 64x64 placeholder just after the persona arrives.
    # Give the image time to load, then retry once if empty. A missing image
    # can also mean the author has no avatar.
    for _ in range(2):
        await asyncio.sleep(0.5)
        if get_steamworks() is not steam:
            return None
        steam.run_callbacks()
        png = await asyncio.to_thread(_read_avatar_png, owner)
        if png:
            return png
    return None


@router.get("/author/{steam_id}/avatar")
async def get_workshop_author_avatar(steam_id: str) -> Response:
    """Serve only authors seen in Workshop results. Empty responses keep the initial."""
    if not re.fullmatch(r"[1-9][0-9]{16}", steam_id) or not any(
        entry.get("steamIDOwner") == steam_id for entry in ugc._ugc_details_cache.values()
    ):
        return Response(status_code=404, headers={"Cache-Control": "no-store"})

    # The same creator can appear on several cards and in the details dialog.
    async with _avatar_locks.setdefault(steam_id, asyncio.Lock()):
        png = _avatars.get(steam_id)
        if png is None and steam_id not in _unavailable:
            try:
                async with asyncio.timeout(_AVATAR_TIMEOUT):
                    png = await _load_avatar(int(steam_id))
            except Exception:
                logger.debug("Steam Workshop avatar unavailable", exc_info=True)
            if png:
                _avatars[steam_id] = png
            else:
                _unavailable[steam_id] = True
    if not png:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})
