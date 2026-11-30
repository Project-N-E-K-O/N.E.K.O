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

"""Read-only same-origin media store and endpoint for task-agent image artifacts.

Validated image deliverables from task-agent reports are loaded off the event
loop at the main-server EventBus boundary and registered into a bounded
in-memory LRU + TTL store. The browser and Electron chat windows fetch them via
``GET /api/agent/media/{artifact_id}`` using same-origin credentials, without
ever exposing raw host filesystem paths to the frontend.
"""

from __future__ import annotations

import re
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable

from fastapi import APIRouter, HTTPException
from starlette.responses import Response

from config.nekopower_settings import (
    TASK_AGENT_MEDIA_ARTIFACT_MAX_BYTES,
    TASK_AGENT_MEDIA_STORE_MAX_BYTES,
    TASK_AGENT_MEDIA_STORE_TTL_SECONDS,
)

router = APIRouter(tags=["agent-media"])

_ARTIFACT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_ALLOWED_MEDIA_MIMES: frozenset[str] = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif"}
)


@dataclass(frozen=True, slots=True)
class AgentMediaRecord:
    """One validated raster image held in memory until TTL expiry or LRU eviction."""

    data: bytes
    mime: str
    filename: str
    expires_at: float


class AgentMediaStore:
    """Thread-safe, byte-bounded in-memory LRU + TTL store for task-agent images."""

    def __init__(
        self,
        *,
        max_bytes: int = TASK_AGENT_MEDIA_STORE_MAX_BYTES,
        max_item_bytes: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_BYTES,
        ttl_seconds: float = TASK_AGENT_MEDIA_STORE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_bytes = max(1, int(max_bytes))
        self._max_item_bytes = max(1, int(max_item_bytes))
        self._ttl_seconds = max(1.0, float(ttl_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, AgentMediaRecord] = OrderedDict()
        self._total_bytes = 0

    def _prune_expired_locked(self, now: float) -> None:
        expired = [key for key, record in self._entries.items() if record.expires_at <= now]
        for key in expired:
            removed = self._entries.pop(key)
            self._total_bytes -= len(removed.data)

    def put(
        self,
        data: bytes,
        *,
        mime: str,
        filename: str = "",
        ttl_seconds: float | None = None,
    ) -> str:
        """Store validated raster bytes and return an opaque URL-safe artifact id."""
        if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
            raise ValueError("media payload must be non-empty bytes")
        raw = bytes(data)
        if len(raw) > self._max_item_bytes or len(raw) > self._max_bytes:
            raise ValueError("media payload exceeds configured byte ceiling")
        norm_mime = str(mime or "").strip().lower()
        if norm_mime not in _ALLOWED_MEDIA_MIMES:
            raise ValueError(f"unsupported media mime type: {mime!r}")
        ttl = self._ttl_seconds if ttl_seconds is None else max(0.001, float(ttl_seconds))

        now = self._clock()
        record = AgentMediaRecord(
            data=raw,
            mime=norm_mime,
            filename=str(filename or "").strip(),
            expires_at=now + ttl,
        )
        with self._lock:
            self._prune_expired_locked(now)
            while self._entries and self._total_bytes + len(raw) > self._max_bytes:
                _, evicted = self._entries.popitem(last=False)
                self._total_bytes -= len(evicted.data)
            artifact_id = secrets.token_urlsafe(24)
            while artifact_id in self._entries:
                artifact_id = secrets.token_urlsafe(24)
            self._entries[artifact_id] = record
            self._total_bytes += len(raw)
        return artifact_id

    def get(self, artifact_id: str) -> AgentMediaRecord | None:
        """Look up a non-expired artifact record by id and refresh its LRU recency."""
        if not isinstance(artifact_id, str) or not _ARTIFACT_ID_PATTERN.match(artifact_id):
            return None
        now = self._clock()
        with self._lock:
            record = self._entries.get(artifact_id)
            if record is None:
                return None
            if record.expires_at <= now:
                self._entries.pop(artifact_id, None)
                self._total_bytes -= len(record.data)
                return None
            self._entries.move_to_end(artifact_id)
            return record

    def clear(self) -> None:
        """Remove every entry from the store."""
        with self._lock:
            self._entries.clear()
            self._total_bytes = 0

    @property
    def total_bytes(self) -> int:
        """Current byte footprint across live entries."""
        with self._lock:
            return self._total_bytes

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


_DEFAULT_STORE = AgentMediaStore()


def get_agent_media_store() -> AgentMediaStore:
    """Return the process-wide read-only task-agent media store."""
    return _DEFAULT_STORE


@router.get("/api/agent/media/{artifact_id}")
async def get_agent_media(artifact_id: str) -> Response:
    """Serve one validated task-agent image artifact from the in-memory store."""
    if not _ARTIFACT_ID_PATTERN.match(artifact_id):
        raise HTTPException(status_code=404, detail="media artifact not found")
    record = get_agent_media_store().get(artifact_id)
    if record is None or record.mime not in _ALLOWED_MEDIA_MIMES:
        raise HTTPException(status_code=404, detail="media artifact not found")
    return Response(
        content=record.data,
        media_type=record.mime,
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )
