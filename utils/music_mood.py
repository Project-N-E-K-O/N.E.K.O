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

"""Whole-track song mood from the song's own text.

One recognition-tier call per new track: title, artist, tags and the public
NetEase lyrics of ``netease_id``. No conversation, memory, audio, cover, signed
media URL or account cookie is sent. Results live in a bounded in-memory cache;
nothing is persisted.

Only the page asks for a classification (``POST /api/music/mood``), when a
track becomes audible. Replies never wait for one: the listening tools read the
cache through :meth:`MusicMoodClassifier.peek` and report "not determined"
when there is nothing there yet.

Set ``NEKO_MUSIC_MOOD_ENABLED=0`` before launching to switch the lyrics fetch
and the model call off.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import time
from collections import OrderedDict, deque
from typing import Any, Callable, Optional

from pydantic import BaseModel, Field

from config.music_settings import (
    MUSIC_MOOD_CACHE_MAX_ITEMS,
    MUSIC_MOOD_CACHE_TTL_SECONDS,
    MUSIC_MOOD_INPUT_MAX_TOKENS,
    MUSIC_MOOD_MAX_PENDING,
    MUSIC_MOOD_MAX_STARTS_PER_MINUTE,
    MUSIC_MOOD_MIN_CONFIDENCE,
    MUSIC_MOOD_MODEL_TIMEOUT_SECONDS,
    MUSIC_MOOD_OUTPUT_MAX_TOKENS,
    MUSIC_MOOD_TOTAL_TIMEOUT_SECONDS,
    MUSIC_MOOD_UNKNOWN_TTL_SECONDS,
)
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

VERSION = "lyrics-mood-v1"
CATEGORIES = frozenset({"joyful", "tender", "calm", "sad", "intense", "unknown"})
SOURCES = frozenset({"lyrics_text_model", "tags_text_model"})
_LYRICS_URL = "https://music.163.com/api/song/lyric"
_LYRICS_MAX_BYTES = 65536
_LYRICS_MIN_CHARS = 80
_LYRICS_MAX_CHARS = 8000
# Lyrics describe the words, not the sound: never let them claim more.
_CONFIDENCE_CAP = {"lyrics_text_model": 0.78, "tags_text_model": 0.68}
_MARKER_RUN = re.compile(r"={3,}")


def _clean(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


class MoodTrack(BaseModel):
    """What the page may submit. The track identity is derived here."""

    name: str = Field(default="", max_length=200)
    artist: str = Field(default="", max_length=200)
    netease_id: Optional[int] = Field(default=None, gt=0, lt=10**20)
    tags: list[str] = Field(default_factory=list, max_length=12)

    @property
    def track_id(self) -> str:
        return mood_track_id(self.netease_id, self.name, self.artist)

    def evidence(self) -> dict:
        return {
            "name": _clean(self.name, 200),
            "artist": _clean(self.artist, 200),
            "tags": [_clean(tag, 60) for tag in self.tags if _clean(tag, 60)],
        }


def mood_track_id(netease_id: Any, name: Any, artist: Any) -> str:
    """Stable identity of a track: the NetEase id, else its title and artist."""
    if type(netease_id) is int and netease_id > 0:
        return f"netease:{netease_id}"
    return "metadata:" + json.dumps(
        [_clean(name, 200), _clean(artist, 200)], ensure_ascii=False,
    )


def mood_enabled() -> bool:
    return os.environ.get("NEKO_MUSIC_MOOD_ENABLED", "1").strip().lower() not in {
        "0", "false", "off", "no",
    }


def unknown(track_id: str, reason: str) -> dict:
    return {
        "track_id": track_id,
        "category": "unknown",
        "valence": 0.0,
        "arousal": 0.5,
        "confidence": 0.0,
        "source": "none",
        "reason": reason,
        "classifier_version": VERSION,
    }


def normalize(track_id: str, data: Any, source: str) -> dict:
    """Validate the model's answer; raise on anything malformed."""
    if not isinstance(data, dict) or data.get("category") not in CATEGORIES:
        raise ValueError("invalid category")
    result = unknown(track_id, "classified")
    for key, low, high in (("valence", -1, 1), ("arousal", 0, 1), ("confidence", 0, 1)):
        value = float(data[key])
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError("invalid dimension")
        result[key] = value
    result.update(category=data["category"], source=source)
    result["confidence"] = min(result["confidence"], _CONFIDENCE_CAP[source])
    if result["category"] == "unknown":
        result["confidence"] = 0.0
    return result


def is_confident(result: Any) -> bool:
    """A usable mood: a known category from a model source above the floor."""
    if not isinstance(result, dict):
        return False
    confidence = result.get("confidence")
    return (
        result.get("category") in CATEGORIES - {"unknown"}
        and result.get("source") in SOURCES
        and type(confidence) in (int, float)
        and MUSIC_MOOD_MIN_CONFIDENCE <= confidence <= 1
    )


async def fetch_lyrics(track: MoodTrack) -> str:
    """Public lyrics of ``track.netease_id`` from a fixed origin, no credentials."""
    if not track.netease_id:
        return ""
    import httpx2 as httpx

    async with httpx.AsyncClient(
        timeout=5, follow_redirects=False, headers={"Referer": "https://music.163.com/"},
    ) as client:
        async with client.stream(
            "GET", _LYRICS_URL,
            params={"id": track.netease_id, "lv": -1, "kv": -1, "tv": -1},
        ) as response:
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > _LYRICS_MAX_BYTES:
                    raise ValueError("lyrics too large")
    data = json.loads(bytes(body))
    lrc = data.get("lrc") if isinstance(data, dict) else None
    text = lrc.get("lyric", "") if isinstance(lrc, dict) else ""
    if not isinstance(text, str):
        return ""
    # Drop LRC time tags and credit lines ("作词 : …").
    lines = [
        line.strip() for line in re.sub(r"\[[^\]]*\]", "", text).splitlines()
    ]
    lines = [line for line in lines if line and not re.match(r"^[^:：]{1,12}\s*[:：]", line)]
    return "\n".join(lines)[:_LYRICS_MAX_CHARS]


def _payload(track: MoodTrack, lyrics: str) -> str:
    from utils.tokenize import truncate_to_tokens

    body = json.dumps({**track.evidence(), "lyrics": lyrics}, ensure_ascii=False)
    # Song text must not close the data block it rides in.
    body = _MARKER_RUN.sub("==", body)
    return truncate_to_tokens(body, MUSIC_MOOD_INPUT_MAX_TOKENS)


async def infer_text(track: MoodTrack, lyrics: str) -> dict:
    from config.prompts.prompts_music_mood import (
        MUSIC_MOOD_DATA_FOOTER,
        MUSIC_MOOD_DATA_HEADER,
        MUSIC_MOOD_SYSTEM_PROMPT,
    )
    from utils.config_manager import get_config_manager
    from utils.file_utils import robust_json_loads
    from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
    from utils.token_tracker import set_call_type

    config = await get_config_manager().aget_model_api_config("recognition")
    if not isinstance(config, dict) or not config.get("model"):
        raise RuntimeError("recognition model unavailable")
    payload = await asyncio.to_thread(_payload, track, lyrics)
    llm = await create_chat_llm_async(
        config["model"],
        config.get("base_url"),
        config.get("api_key"),
        provider_type=config.get("provider_type"),
        api_protocol=config.get("api_protocol"),
        timeout=MUSIC_MOOD_MODEL_TIMEOUT_SECONDS,
        max_completion_tokens=MUSIC_MOOD_OUTPUT_MAX_TOKENS,
    )
    set_call_type("music_mood")
    async with llm:
        response = await llm.ainvoke([
            SystemMessage(content=MUSIC_MOOD_SYSTEM_PROMPT),
            HumanMessage(content=f"{MUSIC_MOOD_DATA_HEADER}\n{payload}\n{MUSIC_MOOD_DATA_FOOTER}"),
        ])
    text = str(getattr(response, "content", "") or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    return robust_json_loads(text)


class MusicMoodClassifier:
    """Bounded cache + single-flight + start-rate limit around one classification."""

    def __init__(
        self,
        lyrics: Callable = fetch_lyrics,
        infer: Callable = infer_text,
        clock: Callable[[], float] = time.monotonic,
        timeout: float = MUSIC_MOOD_TOTAL_TIMEOUT_SECONDS,
    ):
        self.lyrics, self.infer, self.clock, self.timeout = lyrics, infer, clock, timeout
        # track_id -> (expires_at, evidence fingerprint, result)
        self.cache: OrderedDict[str, tuple[float, str, dict]] = OrderedDict()
        self.pending: dict[str, asyncio.Task] = {}
        self.starts: deque[float] = deque()

    @staticmethod
    def _fingerprint(track: MoodTrack) -> str:
        raw = json.dumps([VERSION, track.netease_id, track.evidence()], sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def peek(self, track_id: str) -> Optional[dict]:
        """The cached result of ``track_id`` if still fresh. Never starts work."""
        entry = self.cache.get(track_id)
        if entry is None or entry[0] <= self.clock():
            return None
        return dict(entry[2])

    async def classify(self, track: MoodTrack) -> dict:
        track_id = track.track_id
        if not mood_enabled():
            return unknown(track_id, "disabled")
        fingerprint = self._fingerprint(track)
        now = self.clock()
        cached = self.cache.get(track_id)
        if cached and cached[0] > now and cached[1] == fingerprint:
            self.cache.move_to_end(track_id)
            return {**cached[2], "cache_hit": True}
        running = self.pending.get(fingerprint)
        if running is not None:
            return {**await asyncio.shield(running), "cache_hit": False}
        while self.starts and self.starts[0] < now - 60:
            self.starts.popleft()
        if len(self.pending) >= MUSIC_MOOD_MAX_PENDING or len(self.starts) >= MUSIC_MOOD_MAX_STARTS_PER_MINUTE:
            return unknown(track_id, "rate_limited")
        self.starts.append(now)
        task = asyncio.create_task(self._run(track, track_id, fingerprint))
        self.pending[fingerprint] = task
        return {**await asyncio.shield(task), "cache_hit": False}

    async def _run(self, track: MoodTrack, track_id: str, fingerprint: str) -> dict:
        try:
            async with asyncio.timeout(self.timeout):
                try:
                    lyrics = await self.lyrics(track)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("music mood: lyrics unavailable (%s)", type(exc).__name__)
                    lyrics = ""
                if len(lyrics) < _LYRICS_MIN_CHARS and not track.evidence()["tags"]:
                    result = unknown(track_id, "insufficient_evidence")
                else:
                    source = "lyrics_text_model" if len(lyrics) >= _LYRICS_MIN_CHARS else "tags_text_model"
                    result = normalize(track_id, await self.infer(track, lyrics), source)
        except TimeoutError:
            result = unknown(track_id, "timeout")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.info("music mood: classification failed (%s)", type(exc).__name__)
            result = unknown(track_id, "classification_failed")
        finally:
            self.pending.pop(fingerprint, None)
        ttl = MUSIC_MOOD_CACHE_TTL_SECONDS if result["category"] != "unknown" else MUSIC_MOOD_UNKNOWN_TTL_SECONDS
        self.cache[track_id] = (self.clock() + ttl, fingerprint, result)
        self.cache.move_to_end(track_id)
        while len(self.cache) > MUSIC_MOOD_CACHE_MAX_ITEMS:
            self.cache.popitem(last=False)
        return result


classifier = MusicMoodClassifier()
