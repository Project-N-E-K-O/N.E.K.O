"""Read live playback at the time a work observation is used."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from math import inf
from time import time


@dataclass(frozen=True, slots=True, repr=False)
class _Seat:
    manager: int
    generation: int
    controller: int
    scope: str | None


def seat(manager, previous: object | None = None) -> _Seat:
    """Keep time across a handoff, but never extend an old blank cover's permission."""
    controller = getattr(manager, "websocket", None)
    current = _Seat(
        id(manager), getattr(manager, "_reload_generation", 0),
        id(controller), getattr(controller, "_neko_action_scope", None),
    )
    # The ledger compares by identity. Re-entering after a break passes no
    # previous seat, even if the controller itself has not changed.
    return previous if isinstance(previous, _Seat) and previous == current else current


@dataclass(frozen=True, slots=True, repr=False)
class Inspiration:
    """A short-lived receipt stamp, with no track metadata or connection references."""

    seat: _Seat
    receipt: int
    confirmed: float


def capture(manager) -> Inspiration | None:
    """Bind a pending drawing to this role's confirmed playback before queuing it."""
    if not getattr(manager, "_music_confirmed_state", None):
        return None
    from starlette.websockets import WebSocketState

    from main_logic.music_context import music_context_state

    # Older pages may still report a track for conversation. Only the current
    # controller's own player can affect an original that will survive this seat.
    player = getattr(manager, "_music_playback_websocket", None)
    scope = getattr(player, "_neko_action_scope", None)
    if not isinstance(scope, str) or not scope or player is not getattr(manager, "websocket", None):
        return None
    # A close can precede the router's cleanup of the last receipt.
    if any(getattr(player, field, WebSocketState.CONNECTED) is not WebSocketState.CONNECTED
           for field in ("client_state", "application_state")):
        return None
    state = music_context_state(manager)
    if not state or state["state"] != "playing":
        return None
    # Live playback outlasts recent history. The classifier expires separately.
    # The player's start stamp identifies the track on a different clock.
    confirmed, started = state.get("confirmed_at"), state.get("playback_started_at")
    playback = (state.get("playback_window_id"), state.get("playback_id"))
    if (type(confirmed) not in (float, int) or not 0 < confirmed <= time() < inf
            or type(started) not in (float, int) or not 0 < started < inf
            or playback != getattr(manager, "_music_playback_owner_key", None)
            or started != getattr(manager, "_music_playback_owner_started_at", None)
            or (playback[1], "playing", started) != getattr(manager, "_music_playback_event_key", None)):
        return None
    # Each accepted event replaces the record, even pause -> play on the
    # same song. A repeated receipt may also hand the record to a new socket.
    return Inspiration(seat(manager), id(state), confirmed)


def category(manager, receipt: Inspiration | None) -> str | None:
    """Sample once at first drawing/colouring. Never load or start a classifier."""
    mood = sys.modules.get("utils.music_mood")
    if receipt is None or mood is None or not mood.mood_enabled() or capture(manager) != receipt:
        return None
    state = manager._music_confirmed_state
    track, name, artist = state.get("netease_id"), state.get("name"), state.get("artist")
    if not track and not (name and artist):
        return None
    key = mood.mood_track_id(track, name, artist)
    cached = mood.classifier.peek(key)
    if (mood.is_confident(cached) and cached.get("track_id") == key
            and cached.get("classifier_version") == mood.VERSION and capture(manager) == receipt):
        return cached["category"]
    return None


def listening(manager):
    """Return only a currently playing title and an already classified mood."""
    if not getattr(manager, "_music_confirmed_state", None):
        return None
    from main_logic.music_context import music_context_state
    from utils.music_mood import classifier, is_confident, mood_track_id

    state = music_context_state(manager)
    if not state or state["state"] != "playing":
        return None
    name, artist = state.get("name"), state.get("artist")
    if not isinstance(name, str) or not name.strip():
        return None
    track = {"title": " ".join(name.split())[:96]}
    if isinstance(artist, str) and artist.strip():
        track["artist"] = " ".join(artist.split())[:48]
    cached = classifier.peek(mood_track_id(state.get("netease_id"), name, artist))
    if is_confident(cached):
        track["mood"] = cached["category"]
    return track
