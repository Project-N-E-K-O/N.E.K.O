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

"""Persisted colony map positions for the console's familiar colony view.

Stored in ``<data root>/nekopower/colony_layout.json`` as::

    {"version": 1, "positions": {"<session_id>": {"x": 24.5, "y": 58.0}}}

Coordinates are percentages ``[0.0, 100.0]`` within a territory canvas.
Unreadable files fall back to an empty layout on read; writes are atomic and
never block the event loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_FILE_VERSION = 1
_MAX_ENTRIES = 500
_MAX_KEY_LEN = 128


def sanitize_positions(raw: Any) -> dict[str, dict[str, float]]:
    """Validate and normalize a mapping of ``session_id -> {x, y}`` coordinates."""
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, dict[str, float]] = {}
    for key, pos in raw.items():
        if len(cleaned) >= _MAX_ENTRIES:
            break
        if not isinstance(key, str) or not key.strip() or len(key) > _MAX_KEY_LEN:
            continue
        if not isinstance(pos, dict):
            continue
        x, y = pos.get("x"), pos.get("y")
        if (
            isinstance(x, bool)
            or isinstance(y, bool)
            or not isinstance(x, (int, float))
            or not isinstance(y, (int, float))
        ):
            continue
        try:
            fx, fy = float(x), float(y)
        except (OverflowError, ValueError):
            continue
        if not (math.isfinite(fx) and math.isfinite(fy)):
            continue
        cleaned[key.strip()] = {
            "x": round(min(100.0, max(0.0, fx)), 2),
            "y": round(min(100.0, max(0.0, fy)), 2),
        }
    return cleaned


class ColonyLayoutStore:
    """Async store for colony canvas coordinates under ``colony_layout.json``."""

    def __init__(self, path: Path | Callable[[], Path]) -> None:
        self._path_source = path
        self._lock = asyncio.Lock()

    def _path(self) -> Path:
        source = self._path_source
        return Path(source() if callable(source) else source)

    def _read_sync(self, path: Path | None = None) -> dict[str, dict[str, float]]:
        target = path or self._path()
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            logger.warning("colony layout cannot be read (%s); using default positions", type(exc).__name__)
            return {}
        if not isinstance(raw, dict):
            return {}
        return sanitize_positions(raw.get("positions"))

    async def get(self) -> dict[str, dict[str, float]]:
        """Return saved positions, or an empty dict if none exist or the file is unreadable."""
        return await asyncio.to_thread(self._read_sync)

    async def put(self, positions: dict[str, Any]) -> dict[str, dict[str, float]]:
        """Atomically persist sanitized colony positions and return the stored map."""
        from utils.file_utils import atomic_write_json_async

        cleaned = sanitize_positions(positions)
        async with self._lock:
            target = self._path()
            await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
            await atomic_write_json_async(target, {"version": _FILE_VERSION, "positions": cleaned})
        return cleaned

    async def patch(self, updates: dict[str, Any]) -> dict[str, dict[str, float]]:
        """Atomically merge delta position updates and explicit ``None`` deletions into the stored map."""
        from utils.file_utils import atomic_write_json_async

        if not isinstance(updates, dict):
            return await self.get()
        deletions: set[str] = set()
        upserts_raw: dict[str, Any] = {}
        for key, val in updates.items():
            if not isinstance(key, str) or not key.strip() or len(key) > _MAX_KEY_LEN:
                continue
            clean_key = key.strip()
            if val is None:
                deletions.add(clean_key)
            else:
                upserts_raw[clean_key] = val
        cleaned_upserts = sanitize_positions(upserts_raw)
        async with self._lock:
            target = self._path()
            current = await asyncio.to_thread(self._read_sync, target)
            for key in deletions:
                current.pop(key, None)
            for key, pos in cleaned_upserts.items():
                if key in current:
                    del current[key]
                while len(current) >= _MAX_ENTRIES:
                    current.pop(next(iter(current)))
                current[key] = pos
            await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
            await atomic_write_json_async(target, {"version": _FILE_VERSION, "positions": current})
        return current
