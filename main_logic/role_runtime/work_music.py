"""Read live playback at the time a work observation is used."""

from __future__ import annotations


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
