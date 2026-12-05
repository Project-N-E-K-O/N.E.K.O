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

"""Record confirmed music-player state for later conversation context."""

from __future__ import annotations

import math
from typing import Any

from main_logic.music_context import (
    adopt_music_playback_connection,
    music_context_state,
    receipt_is_routine,
    record_music_playback,
)
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

_PLAYBACK_STATES = frozenset({"playing", "buffering", "paused", "ended", "error"})
_PLAYBACK_FAILURE_REASONS = frozenset(
    {
        "load_timeout",
        "media_error",
        "missing_audio",
        "player_error",
        "track_too_long",
    }
)
# The player accepts ids up to JavaScript's Number.MAX_SAFE_INTEGER.
_MAX_NETEASE_ID = 2**53 - 1


def _clean_playback_text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _clean_playback_started_at(value: Any) -> float | None:
    try:
        started_at = float(value)
    except (TypeError, ValueError):
        return None
    return started_at if math.isfinite(started_at) and started_at > 0 else None


def _clean_netease_id(value: Any) -> int | None:
    # Only a positive JSON integer is a song id; bool is an int subclass.
    if type(value) is not int or not 0 < value <= _MAX_NETEASE_ID:
        return None
    return value


def handle_music_playback_state(
    manager: Any, event: dict[str, Any], *, websocket: Any = None,
) -> bool:
    """Store a player-confirmed state without waking the LLM immediately.

    In a text session routine states only update the character's listening
    record (``main_logic.music_context``), which the reply reads on demand; a
    failure is also queued for the conversation.
    """
    state = _clean_playback_text(event.get("state"), 16).lower()
    if state not in _PLAYBACK_STATES:
        return False

    track = event.get("track")
    track = track if isinstance(track, dict) else {}
    name = _clean_playback_text(track.get("name"), 120)
    artist = _clean_playback_text(track.get("artist"), 120)
    netease_id = _clean_netease_id(track.get("netease_id"))
    playback_id = _clean_playback_text(event.get("playback_id"), 512)
    playback_window_id = _clean_playback_text(event.get("playback_window_id"), 128)
    playback_started_at = _clean_playback_started_at(event.get("playback_started_at"))
    failure_reason = _clean_playback_text(event.get("reason"), 32).lower()
    if state != "error":
        failure_reason = ""
    elif failure_reason not in _PLAYBACK_FAILURE_REASONS:
        failure_reason = "unknown"
    if not playback_id or not playback_window_id or playback_started_at is None:
        return False

    owner_key = (playback_window_id, playback_id)
    current_owner_key = getattr(manager, "_music_playback_owner_key", None)
    current_started_at = getattr(manager, "_music_playback_owner_started_at", None)
    if current_started_at is not None and (
        playback_started_at < current_started_at
        or (
            playback_started_at == current_started_at
            and owner_key != current_owner_key
        )
    ):
        return False
    if playback_started_at > (current_started_at or 0):
        manager._music_playback_owner_key = owner_key
        manager._music_playback_owner_started_at = playback_started_at

    event_key = (playback_id, state, playback_started_at)
    if getattr(manager, "_music_playback_event_key", None) == event_key:
        # The player re-reported on a new connection before the old one closed.
        adopt_music_playback_connection(manager, websocket)
        return False
    manager._music_playback_event_key = event_key

    record_music_playback(
        manager,
        state=state,
        name=name,
        artist=artist,
        netease_id=netease_id,
        owner_key=owner_key,
        started_at=playback_started_at,
        websocket=websocket,
    )
    if receipt_is_routine(manager, state):
        return True

    if state == "error":
        logger.warning(
            "[%s] 音乐播放器报告失败: reason=%s",
            getattr(manager, "lanlan_name", "") or "unknown",
            failure_reason,
        )
    return _enqueue_playback_callback(
        manager,
        state=state,
        name=name,
        artist=artist,
        playback_id=playback_id,
        playback_window_id=playback_window_id,
        playback_started_at=playback_started_at,
        failure_reason=failure_reason,
        netease_id=netease_id,
    )


def queue_live_record_for_voice(manager: Any) -> bool:
    """Hand a new realtime session the track its character is playing.

    Text sessions read the listening record through their tools, so routine
    receipts that arrived before a voice session existed were not queued.
    The voice session reads the record as passive background instead, on the
    same hot-swap prime a queued receipt would have used.
    """
    record = music_context_state(manager)
    if record is None or record.get("state") == "error":
        # Errors were queued when they arrived.
        return False
    started_at = record.get("playback_started_at")
    return _enqueue_playback_callback(
        manager,
        state=record["state"],
        name=record.get("name") or "",
        artist=record.get("artist") or "",
        playback_id=record.get("playback_id") or "",
        playback_window_id=record.get("playback_window_id") or "",
        playback_started_at=started_at if isinstance(started_at, float) else 0.0,
        failure_reason="",
        netease_id=record.get("netease_id"),
    )


def _enqueue_playback_callback(
    manager: Any,
    *,
    state: str,
    name: str,
    artist: str,
    playback_id: str,
    playback_window_id: str,
    playback_started_at: float,
    failure_reason: str,
    netease_id: int | None,
) -> bool:
    title = f"《{name}》" if name else "所选歌曲"
    by_artist = f"（{artist}）" if artist else ""
    facts = {
        "playing": f"播放器已确认开始播放{title}{by_artist}。",
        "buffering": f"播放器正在缓冲{title}{by_artist}，暂时没有声音。",
        "paused": f"播放器当前已暂停{title}{by_artist}。",
        "ended": f"播放器已结束播放{title}{by_artist}。",
        "error": f"播放器未能正常播放{title}{by_artist}。",
    }
    detail = facts[state]
    callback = {
        "event": "agent_task_callback",
        "origin": "event",
        "task_id": playback_id or "music_playback",
        "channel": "music_playback",
        "status": "completed",
        "success": state != "error",
        "summary": detail,
        "detail": detail,
        "source_kind": "music",
        "source_name": "music_player",
        "delivery_mode": "passive",
        "priority": 10,
        "coalesce_key": f"music-playback-state:{getattr(manager, 'lanlan_name', '')}",
        "metadata": {
            "context_type": "music_playback",
            "state": state,
            "playback_id": playback_id,
            "playback_window_id": playback_window_id,
            "playback_started_at": playback_started_at,
            "failure_reason": failure_reason,
            **({"netease_id": netease_id} if netease_id is not None else {}),
        },
        "context_type": "music_playback",
    }

    enqueue = getattr(manager, "enqueue_agent_callback", None)
    if not callable(enqueue):
        return False
    enqueue(callback)
    return True
