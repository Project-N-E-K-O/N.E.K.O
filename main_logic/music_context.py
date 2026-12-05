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

"""What a reply may read about the music playing for its character.

``main_logic.music_playback`` hands every accepted player receipt to
:func:`record_music_playback`, which keeps the character's current track here
(state, title, artist, NetEase id, playback identity, the player's connection).
In a text session routine receipts stop there: they no longer queue a callback
that would bring the song into the next unrelated reply
(:func:`receipt_is_routine`). A realtime session keeps receiving them as passive
background, as before.

While that record is live (:func:`music_context_state`: playing or buffering,
or paused / ended / failed within ``MUSIC_CONTEXT_RECENT_SECONDS``, and the
player's connection still open), the offline client offers two read-only tools
on each reply (:func:`music_context_tools`):

* ``read_music_state``: the player-confirmed track, state and song mood;
* ``read_listening_context``: the same plus the avatar's listening expression
  the page observed right before this text message (bound per reply by
  :func:`bind_listening_packet`), revalidated when the tool runs.

Without a live record neither the tools nor their usage rules (carried in the
tool descriptions) reach the request. Tool results expire when the reply ends.
The song mood comes from the classifier's cache only; nothing here waits for a
classification.
"""

from __future__ import annotations

import contextvars
import math
import re
import time
from copy import deepcopy
from typing import Any, Optional

from config.music_settings import (
    LISTENING_CONTEXT_MAX_TOKENS,
    LISTENING_OBSERVATION_MAX_AGE_SECONDS,
    MUSIC_CONTEXT_RECENT_SECONDS,
    MUSIC_STATE_MAX_TOKENS,
)

_LIVE_STATES = frozenset({"playing", "buffering"})
_KNOWN_STATES = frozenset({"playing", "buffering", "paused", "ended", "error"})
# Receipts that only update the record. Errors still reach the conversation.
_ROUTINE_STATES = frozenset({"playing", "buffering", "paused", "ended"})
_LISTENING_EXPRESSION = re.compile(
    r"expressions/listening(?:-(?:joyful|tender|calm|sad|intense))?\.exp3\.json"
)
_LISTENING_FACTS_MAX = 8

# The listening packet of the text message this reply answers (see
# ``bind_listening_packet``). Unset for proactive replies.
_listening_packet: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "neko_listening_packet", default=None,
)


def _clean(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit] if isinstance(value, str) else ""


def track_netease_id(event: dict) -> Optional[int]:
    """``track.netease_id`` of a receipt: a positive int, or None."""
    track = event.get("track") if isinstance(event, dict) else None
    value = track.get("netease_id") if isinstance(track, dict) else None
    return value if type(value) is int and value > 0 else None


def receipt_is_routine(manager: Any, state: str) -> bool:
    """A receipt that only updates the record and is not delivered to the model.

    Only text sessions read the record through the listening tools. A realtime
    (voice) session has no such tools and keeps getting routine receipts as
    passive background, folded into its next hot-swap prime as before.
    """
    if state not in _ROUTINE_STATES:
        return False
    from main_logic.omni_realtime_client import OmniRealtimeClient

    return not isinstance(getattr(manager, "session", None), OmniRealtimeClient)


def record_music_playback(
    manager: Any,
    *,
    state: str,
    name: str,
    artist: str,
    netease_id: Optional[int],
    owner_key: tuple[str, str],
    started_at: Optional[float] = None,
    websocket: Any = None,
) -> None:
    """Keep the receipt that ``music_playback`` accepted as the character's current track."""
    if state not in _KNOWN_STATES:
        return
    manager._music_confirmed_state = {
        "state": state,
        "name": name,
        "artist": artist,
        "netease_id": netease_id,
        "playback_window_id": owner_key[0],
        "playback_id": owner_key[1],
        "playback_started_at": started_at,
        "confirmed_at": time.time(),
    }
    manager._music_playback_websocket = websocket


def adopt_music_playback_connection(manager: Any, websocket: Any) -> None:
    """A repeated receipt on another connection moves the record to that connection."""
    if websocket is not None and isinstance(getattr(manager, "_music_confirmed_state", None), dict):
        manager._music_playback_websocket = websocket


def clear_music_playback_connection(manager: Any, websocket: Any) -> None:
    """Forget the record when the connection that reported it closes."""
    if websocket is not None and getattr(manager, "_music_playback_websocket", None) is websocket:
        manager._music_confirmed_state = None
        manager._music_playback_websocket = None
        # The player re-reports its current state on the next connection; that
        # report must not be dropped as a duplicate of the one just forgotten.
        manager._music_playback_event_key = None


def music_context_state(manager: Any, *, now: Optional[float] = None) -> Optional[dict]:
    """The live record, or None when no playback is ongoing or recent."""
    state = getattr(manager, "_music_confirmed_state", None)
    if not isinstance(state, dict) or state.get("state") not in _KNOWN_STATES:
        return None
    if state["state"] in _LIVE_STATES:
        return state
    current = time.time() if now is None else now
    confirmed_at = state.get("confirmed_at")
    if type(confirmed_at) not in (int, float) or not math.isfinite(confirmed_at):
        return None
    return state if 0 <= current - confirmed_at <= MUSIC_CONTEXT_RECENT_SECONDS else None


def _language(manager: Any) -> str:
    return getattr(manager, "user_language", None) or ""


def _mood_line(state: dict, text: dict) -> str:
    from utils.music_mood import classifier, is_confident, mood_track_id

    result = classifier.peek(mood_track_id(state.get("netease_id"), state.get("name"), state.get("artist")))
    if not is_confident(result):
        return text["mood_unknown"]
    return text["mood"].format(
        source=text["sources"][result["source"]], mood=text["moods"][result["category"]],
    )


def _state_lines(state: dict, text: dict, now: float) -> list[str]:
    name = _clean(state.get("name"), 120)
    artist = _clean(state.get("artist"), 120)
    lines = [text["state_line"].format(
        state=text["states"][state["state"]],
        title=name or "?",
        by=text["by"].format(artist=artist) if artist else "",
    )]
    if state["state"] not in _LIVE_STATES:
        minutes = int(max(0.0, now - float(state.get("confirmed_at") or now)) // 60)
        if minutes >= 1:
            lines.append(text["age"].format(minutes=minutes))
    return lines


def music_state_text(manager: Any, *, now: Optional[float] = None) -> str:
    """The ``read_music_state`` result, or "" when there is no live record."""
    from config.prompts.prompts_music_context import get_music_context_text
    from utils.tokenize import truncate_to_tokens

    current = time.time() if now is None else now
    state = music_context_state(manager, now=current)
    if state is None:
        return ""
    text = get_music_context_text(_language(manager))
    lines = _state_lines(state, text, current)
    lines.append(_mood_line(state, text))
    return truncate_to_tokens(text["note"] + "\n" + "".join(lines), MUSIC_STATE_MAX_TOKENS)


def listening_observation(manager: Any, packet: Any, *, now: Optional[float] = None) -> str:
    """The ``read_listening_context`` result, or "" when the evidence does not hold.

    The packet must belong to this character and to the track the player is
    playing right now, and be captured after that state was confirmed and
    within ``LISTENING_OBSERVATION_MAX_AGE_SECONDS``. A pause, a new track or a
    lost player connection after the capture invalidates it.
    """
    from config.prompts.prompts_music_context import get_music_context_text
    from utils.tokenize import truncate_to_tokens

    current = time.time() if now is None else now
    state = music_context_state(manager, now=current)
    if (
        state is None
        or state.get("state") != "playing"
        or not isinstance(packet, dict)
        or packet.get("version") != 1
        or packet.get("character_name") != getattr(manager, "lanlan_name", None)
        or packet.get("playback_id") != state.get("playback_id")
    ):
        return ""
    captured = packet.get("captured_at")
    if type(captured) not in (int, float) or not math.isfinite(captured):
        return ""
    age_ms = current * 1000 - captured
    if not 0 <= age_ms <= LISTENING_OBSERVATION_MAX_AGE_SECONDS * 1000:
        return ""
    if captured < float(state.get("confirmed_at") or current) * 1000:
        return ""
    text = get_music_context_text(_language(manager))
    lines = _state_lines(state, text, current)
    lines.append(_mood_line(state, text))
    expression = packet.get("expression")
    facts = packet.get("facts")
    if isinstance(expression, str) and _LISTENING_EXPRESSION.fullmatch(expression) and isinstance(facts, list):
        observed = [
            text["facts"][fact]
            for fact in dict.fromkeys(f for f in facts[:_LISTENING_FACTS_MAX] if isinstance(f, str))
            if fact in text["facts"]
        ]
        if observed:
            lines.append(text["observed"].format(
                name=_clean(getattr(manager, "lanlan_name", ""), 80),
                facts=text["separator"].join(observed),
            ))
        else:
            lines.append(text["no_pose"])
    else:
        lines.append(text["unconfirmed"])
    return truncate_to_tokens(text["note"] + "\n" + "".join(lines), LISTENING_CONTEXT_MAX_TOKENS)


def bind_listening_packet(message: Any) -> contextvars.Token:
    """Bind the page's listening packet of this text message to the reply task.

    Only an ordinary typed chat message carries one; anything else binds None.
    The read tool revalidates it when it runs.
    """
    from services.chat_sync.source import is_chat_input_source

    packet = None
    if (
        isinstance(message, dict)
        and message.get("input_type") == "text"
        and is_chat_input_source(message.get("source"))
    ):
        candidate = message.get("listening_context")
        request_id = message.get("request_id")
        if (
            isinstance(candidate, dict)
            and isinstance(request_id, str)
            and request_id
            and candidate.get("request_id") == request_id
        ):
            packet = deepcopy(candidate)
    return _listening_packet.set(packet)


def reset_listening_packet(token: contextvars.Token) -> None:
    _listening_packet.reset(token)


def music_context_tools(manager: Any) -> tuple:
    """The two read-only tools while the record is live, else ()."""
    if music_context_state(manager) is None:
        return ()
    from config.prompts.prompts_music_context import (
        LISTENING_CONTEXT_TOOL_DESCRIPTION,
        LISTENING_CONTEXT_TOOL_NAME,
        MUSIC_STATE_TOOL_DESCRIPTION,
        MUSIC_STATE_TOOL_NAME,
        music_prompt_locale,
    )
    from main_logic.omni_offline_client import ContextTool
    from main_logic.tool_calling import ToolDefinition

    lang = music_prompt_locale(_language(manager))

    def read_state() -> dict:
        text = music_state_text(manager)
        return {"observation": text} if text else {"status": "unavailable"}

    def read_listening() -> dict:
        text = listening_observation(manager, _listening_packet.get())
        return {"observation": text} if text else {"status": "unavailable"}

    no_arguments = {"type": "object", "properties": {}}
    return (
        ContextTool(ToolDefinition(
            name=MUSIC_STATE_TOOL_NAME,
            description=MUSIC_STATE_TOOL_DESCRIPTION[lang],
            parameters=no_arguments,
        ), read_state),
        ContextTool(ToolDefinition(
            name=LISTENING_CONTEXT_TOOL_NAME,
            description=LISTENING_CONTEXT_TOOL_DESCRIPTION[lang],
            parameters=dict(no_arguments),
        ), read_listening),
    )
