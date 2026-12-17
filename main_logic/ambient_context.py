"""Deliver the avatar's listening state and confirmed exclamations via read."""
from __future__ import annotations

import asyncio
import time
from uuid import uuid4

from cachetools import TTLCache

from main_logic.ambient_voice import context_text, listening_hint
from main_logic.music_context import music_context_state
from main_logic.proactive_delivery import CALLBACK_EXPIRES_AT_KEY
from utils import music_groove_meter, music_profile


def issue_receipt(manager, language, scene, group, line):
    """Only the server knows the selected line. A fetch is not proof of playback."""
    pending = getattr(manager, "_ambient_clip_receipts", None)
    if pending is None:
        pending = manager._ambient_clip_receipts = TTLCache(maxsize=16, ttl=10)
    token = uuid4().hex
    kind = "game" if scene == "game" else "music" if group == "notes" else "climax"
    pending[token] = (language, kind, line)
    return token


async def listening_evidence(manager, include_self):
    """Read only the current meter's owner. Omit uncertain or changing titles."""
    monitor = music_groove_meter.get_music_groove_monitor()
    probe = monitor.listening_probe(include_self)
    if not probe:
        manager._ambient_track_candidate = None
        return None, ""
    source = (probe.pid, probe.process, probe.started)
    if probe.process in music_groove_meter.SELF_APP_PROCESSES:
        # The shell caption is never a song. Use only confirmed player metadata.
        record = music_context_state(manager) or {}
        track = music_profile.safe_pair(record.get("name"), record.get("artist")) if record.get("state") == "playing" else ""
    else:
        track = await asyncio.to_thread(music_profile.player_caption, probe.pid, probe.process)
    current = monitor.listening_probe(include_self)
    if not current or source != (current.pid, current.process, current.started):
        return None, ""
    previous = getattr(manager, "_ambient_track_candidate", None)
    now = time.monotonic()
    if not previous or previous[:2] != (source, track) or now - previous[2] > 20:
        manager._ambient_track_candidate = (source, track, now)
        # Never attach the previous song's rolling estimate to a new title.
        changed = previous and previous[0] == source and previous[1] != track
        return None if changed else current.style, ""
    if now - previous[2] < 3:
        return None, ""
    manager._ambient_track_candidate = (source, track, now)
    return current.style, track


def report(manager, language, event, receipt=None, *, evidence=(None, "")):
    """Use the passive callback queue shared by text replies and voice swaps."""
    now = time.monotonic()
    line = ""
    hint = ""
    if event == "played":
        if not isinstance(receipt, str):
            return False
        entry = getattr(manager, "_ambient_clip_receipts", {}).pop(receipt, None)
        if not entry:
            return False
        language, kind, line = entry
        key = kind
    elif event in ("listening", "stopped"):
        kind, key = event, "listening"
        previous = getattr(manager, "_ambient_listening_state", None)
        if event == "stopped" and (not previous or previous[0] != "listening"):
            return False
        if event == "stopped":
            manager._ambient_track_candidate = None
        else:
            style, track = evidence
            if previous and previous[:2] == (event, language) and previous[4] == track:
                old = previous[3]
                if old and style and old[0] == style[0] and abs(old[1] - style[1]) <= 3:
                    style = old
            evidence = (style, track)
            hint = listening_hint(language, style, track)
        state = (event, language, now, *evidence)
        if previous and previous[:2] == state[:2] and previous[3:] == evidence and now - previous[2] < 45:
            return False
        manager._ambient_listening_state = state
    else:
        return False

    detail = f"[{time.strftime('%H:%M:%S')}] {context_text(language, kind, line)}"
    if hint:
        detail += ' ' + hint
    callback = {
        "event": "agent_task_callback",
        "origin": "event",
        "channel": "ambient_audio",
        "task_id": "ambient_" + kind,
        "status": "completed",
        "success": True,
        "summary": detail,
        "detail": detail,
        "source_kind": "system",
        "source_name": "ambient_audio",
        "delivery_mode": "passive",
        "coalesce_key": "ambient-audio:" + key,
        "metadata": {"context_type": "ambient_audio", "kind": kind},
        "context_type": "ambient_audio",
    }
    # Presence is refreshed while music plays. A closed page must not leave
    # a permanent "listening" cue. Spoken reactions remain timestamped facts.
    if key == "listening":
        callback[CALLBACK_EXPIRES_AT_KEY] = now + 90
    manager.enqueue_agent_callback(callback)
    return True
