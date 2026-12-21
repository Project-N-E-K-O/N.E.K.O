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

import uuid
from functools import partial
from typing import Any, Callable

from config.ws_events import WsEventType
from main_logic.role_runtime import actions
from main_logic.toolkit.registry import ActionOutcome, ActionSpec, ComponentSpec, ParamSpec
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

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


async def _handoff(
    manager: Any, ticket: actions.Ticket, payload: dict, is_stale: Callable[[], bool],
) -> ActionOutcome | None:
    """Share the effect boundary for direct and post-turn toolkit calls."""
    connections = _player_connections(manager, include_playback=True)
    if not connections:
        return ActionOutcome("no_player")
    if is_stale() or not ticket.claim():
        return ActionOutcome("stale")
    # A newer command can finish while send_json is suspended. Only the
    # latest may update pending playback or reach another window.
    manager._toolkit_music_request_id = payload["request_id"]
    receipt = actions.capture(manager, ticket.capability, scope="session")
    session = getattr(manager, "session", None)  # Legacy tickets have no session clock.
    sent = False
    try:
        if payload["op"] == "stop":
            # Supersede unresolved lookups even when there is no active player.
            manager._toolkit_music_stop_generation = getattr(manager, "_toolkit_music_stop_generation", 0) + 1
        for ws in connections:
            try:
                await ws.send_json(payload)
                delivered = True
            except Exception as exc:
                logger.debug("toolkit music command not delivered: %s", type(exc).__name__)
                delivered = False
            current = (
                manager._toolkit_music_request_id == payload["request_id"]
                and getattr(manager, "session", None) is session
                and receipt.current()
            )
            # Record the first success immediately. A later turn cannot
            # unsend it, and a second send must not undo an ended receipt.
            if delivered and not sent and current:
                manager._toolkit_music_handed_name = payload.get("name")
            sent = sent or delivered
            if not current or is_stale() or not ticket.current():
                return None if sent else ActionOutcome("stale")
        return None if sent else ActionOutcome("no_player")
    finally:
        # A successful WebSocket send is only a handoff, never proof of sound.
        ticket.finish("accepted" if sent else "failed")


def _title_matches(requested: str, candidate: str) -> bool:
    """The strict title rule of a named play (``utils.music_crawlers.requested_title_matches``)."""
    from utils.music_crawlers import requested_title_matches

    return requested_title_matches(requested, candidate)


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
        # The strict title rule applies inside each provider's race, so a
        # longer title found first cannot cancel the search that has the exact one.
        fetcher=partial(fetch_music_content, verify_audio=True, strict_title=True),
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
    ticket = actions.capture(manager, "music.play")
    if is_stale() or not ticket.allowed():
        return ActionOutcome("stale")
    stop_generation = getattr(manager, "_toolkit_music_stop_generation", 0)

    def superseded() -> bool:
        return is_stale() or getattr(manager, "_toolkit_music_stop_generation", 0) != stop_generation

    status, track = await _resolve_track(song, artist)
    if status == "not_found":
        return ActionOutcome("not_found", definitive=True)
    if status != "ok" or not isinstance(track, dict):
        return ActionOutcome("unavailable")
    name = str(track.get("name") or song)[:200]
    track_artist = str(track.get("artist") or artist)[:200]
    payload = WsEventType.MUSIC_COMMAND.frame(
        op="play",
        request_id=uuid.uuid4().hex,
        name=name,
        artist=track_artist,
        url=str(track.get("url") or "")[:_TRACK_FIELD_LIMIT],
        cover=str(track.get("cover") or "")[:_TRACK_FIELD_LIMIT],
    )
    if not payload["url"]:
        return ActionOutcome("unavailable")
    # The window that already plays music takes the new song itself; the
    # others keep music_play_url's arbitration (a window seeing another one
    # play leaves it to that one).
    failure = await _handoff(manager, ticket, payload, superseded)
    if failure is not None:
        return failure
    return ActionOutcome(
        "handed_to_player",
        definitive=True,
        values={"name": name, "artist": track_artist},
    )


async def stop(manager: Any, params: dict, is_stale: Callable[[], bool]) -> ActionOutcome:
    from main_logic.music_context import music_context_state

    state = music_context_state(manager)
    live = isinstance(state, dict) and state.get("state") in ("playing", "buffering", "paused")
    # A play handed over and neither stopped nor reported ended since: what
    # the stop ends, even when the page never sent a receipt for it.
    pending = isinstance(getattr(manager, "_toolkit_music_handed_name", None), str)
    ticket = actions.capture(manager, "music.stop")
    payload = WsEventType.MUSIC_COMMAND.frame(op="stop", request_id=uuid.uuid4().hex)
    if live and state.get("playback_id"):
        payload["playback_id"] = str(state.get("playback_id"))[:200]
    # Sent even when nothing is known to play: a player that has not
    # reported yet must still stop.
    failure = await _handoff(manager, ticket, payload, is_stale)
    if failure is not None:
        return failure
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
