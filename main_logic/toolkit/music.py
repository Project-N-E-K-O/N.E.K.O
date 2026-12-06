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

"""The ``music`` component of the toolkit: ``play``, ``stop`` and ``status``.

``play`` resolves one named song with the strict title/artist match of
``utils.music_crawlers`` (through ``main_logic.music_requests``) and hands the
track to the page's player with a ``music_command`` message. The result says
the track was handed over, never that it plays: the player's own receipts
(``main_logic.music_playback``) are the only evidence of playback.

``status`` replaces the two listening tools that used to ride a reply while
music played. It returns the listening observation of this text message when
that evidence holds, else the player-confirmed state, and its result expires
when the reply ends.
"""

from __future__ import annotations

import time
import uuid
from functools import partial
from typing import Any, Callable

from main_logic.toolkit.registry import ActionOutcome, ActionSpec, ComponentSpec, ParamSpec
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

# A play handed over this recently may not have a receipt yet; a stop must
# still reach the player then.
_PENDING_PLAY_SECONDS = 30.0
_TRACK_FIELD_LIMIT = 4096


def _player_connections(manager: Any, *, include_playback: bool) -> list:
    """Connections to tell, de-duplicated: the one that reported playback first."""
    found = []
    candidates = []
    if include_playback:
        candidates.append(getattr(manager, "_music_playback_websocket", None))
    candidates.append(getattr(manager, "websocket", None))
    for ws in candidates:
        if ws is not None and hasattr(ws, "send_json") and all(ws is not seen for seen in found):
            found.append(ws)
    return found


async def _send(connections: list, payload: dict) -> bool:
    sent = False
    for ws in connections:
        try:
            await ws.send_json(payload)
            sent = True
        except Exception as exc:
            logger.debug("toolkit music command not delivered: %s", type(exc).__name__)
    return sent


# What may follow the requested title in a candidate's name: a version or
# edition tag such as "晴天 (Live)" or "Song - Remastered 2011".
_BRACKET_TAG_OPENERS = "([（【「『《〈"
_SEPARATOR_TAG_OPENERS = "-—–_·"


def _title_matches(requested: str, candidate: str) -> bool:
    """Whether ``candidate`` is the requested song itself, possibly with a version tag.

    Stricter than the search's own pick: "One" does not match "One More Time".
    """
    from utils.music_crawlers import _normalize_song_match_text

    wanted = _normalize_song_match_text(requested)
    if not wanted:
        return False
    name = candidate.strip()
    # The title body is compared as the search compares titles (case,
    # apostrophes, punctuation and spaces aside); what follows it in the
    # candidate's own text must then be nothing or a version tag.
    for end in range(1, len(name) + 1):
        if _normalize_song_match_text(name[:end]) != wanted:
            continue
        tail = name[end:]
        rest = tail.lstrip().casefold()
        if not rest or rest[:1] in _BRACKET_TAG_OPENERS:
            return True
        # A dash or "feat." tag stands apart: "One - Live", not "One-Eyed".
        if tail[:1].isspace() and (
            rest[:1] in _SEPARATOR_TAG_OPENERS or rest.startswith(("feat.", "feat ", "ft.", "ft "))
        ):
            return True
    return False


async def _resolve_track(song: str, artist: str) -> tuple[str, dict | None]:
    """Strictly resolve one named song. Returns ``(status, track)``."""
    from main_logic.music_requests import MusicRequest, fetch_music_request
    from utils.music_audio import filter_playable_candidates
    from utils.music_crawlers import fetch_music_content

    request = MusicRequest(
        keyword=" ".join(part for part in (song, artist) if part),
        song_name=song,
        song_artist=artist,
    )
    result = await fetch_music_request(
        request,
        limit=5,
        fetcher=partial(fetch_music_content, verify_audio=True),
        include_failure=True,
        bypass_recommendation_dedupe=True,
    )
    if not isinstance(result, dict):
        return "unavailable", None
    if not result.get("success") or not result.get("data"):
        return ("not_found" if result.get("error_code") == "track_not_found" else "unavailable"), None
    try:
        playable = await filter_playable_candidates(result["data"])
    except Exception as exc:
        logger.warning("toolkit music playability check failed: %s", type(exc).__name__)
        return "unavailable", None
    if not playable:
        return "unavailable", None
    # The search already checked the artist when one was given; the title
    # is checked again here, as it may accept a longer title.
    named = [track for track in playable if isinstance(track, dict) and _title_matches(song, str(track.get("name") or ""))]
    if not named:
        return "not_found", None
    return "ok", named[0]


async def play(manager: Any, params: dict, is_stale: Callable[[], bool]) -> ActionOutcome:
    song = str(params.get("song") or "").strip()[:200]
    artist = str(params.get("artist") or "").strip()[:200]
    if not _player_connections(manager, include_playback=True):
        return ActionOutcome("no_player")
    stop_generation = getattr(manager, "_toolkit_music_stop_generation", 0)
    status, track = await _resolve_track(song, artist)
    if status == "not_found":
        return ActionOutcome("not_found", definitive=True)
    if status != "ok" or not isinstance(track, dict):
        return ActionOutcome("unavailable")
    if is_stale() or getattr(manager, "_toolkit_music_stop_generation", 0) != stop_generation:
        # The turn moved on, or a stop came while the song was looked up.
        return ActionOutcome("stale")
    name = str(track.get("name") or song)[:200]
    track_artist = str(track.get("artist") or artist)[:200]
    payload = {
        "type": "music_command",
        "op": "play",
        "request_id": uuid.uuid4().hex,
        "name": name,
        "artist": track_artist,
        "url": str(track.get("url") or "")[:_TRACK_FIELD_LIMIT],
        "cover": str(track.get("cover") or "")[:_TRACK_FIELD_LIMIT],
    }
    if not payload["url"]:
        return ActionOutcome("unavailable")
    # The window that already plays music takes the new song itself; the
    # others keep music_play_url's arbitration (a window seeing another one
    # play leaves it to that one).
    if not await _send(_player_connections(manager, include_playback=True), payload):
        return ActionOutcome("no_player")
    manager._toolkit_music_handed_at = time.monotonic()
    return ActionOutcome(
        "handed_to_player",
        definitive=True,
        values={"name": name, "artist": track_artist},
    )


async def stop(manager: Any, params: dict, is_stale: Callable[[], bool]) -> ActionOutcome:
    from main_logic.music_context import music_context_state

    state = music_context_state(manager)
    live = isinstance(state, dict) and state.get("state") in ("playing", "buffering", "paused")
    handed_at = getattr(manager, "_toolkit_music_handed_at", None)
    pending = isinstance(handed_at, float) and 0 <= time.monotonic() - handed_at <= _PENDING_PLAY_SECONDS
    connections = _player_connections(manager, include_playback=True)
    if not connections:
        return ActionOutcome("no_player")
    if is_stale():
        return ActionOutcome("stale")
    # A play of this or an earlier turn still looking up its song must not
    # start after this stop.
    manager._toolkit_music_stop_generation = getattr(manager, "_toolkit_music_stop_generation", 0) + 1
    payload = {"type": "music_command", "op": "stop", "request_id": uuid.uuid4().hex}
    if live and state.get("playback_id"):
        payload["playback_id"] = str(state.get("playback_id"))[:200]
    # Sent even when nothing is known to play: a player that has not
    # reported yet must still stop.
    if not await _send(connections, payload):
        return ActionOutcome("no_player")
    manager._toolkit_music_handed_at = None
    return ActionOutcome("stopped" if (live or pending) else "nothing_playing", definitive=True)


async def status(manager: Any, params: dict, is_stale: Callable[[], bool]) -> ActionOutcome:
    from main_logic.music_context import current_listening_packet, listening_observation, music_state_text

    text = listening_observation(manager, current_listening_packet()) or music_state_text(manager)
    output = {"observation": text} if text else {"status": "unavailable"}
    return ActionOutcome("observation" if text else "unavailable", output=output)


COMPONENT = ComponentSpec(
    name="music",
    params=(
        ParamSpec("song", {"type": "string"}),
        ParamSpec("artist", {"type": "string"}),
    ),
    actions=(
        ActionSpec("play", play, acts=True, required=("song",), optional=("artist",)),
        ActionSpec("stop", stop, acts=True),
        ActionSpec("status", status, acts=False, expires_with_reply=True),
    ),
)
