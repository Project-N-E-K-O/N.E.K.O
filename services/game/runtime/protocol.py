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

"""Game SDK admission, state projection, control parsing and bounded counters."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, Dict

from ..visible_events import _sanitize_game_visible_line
from .pregame import _SOCCER_DIFFICULTIES, _SOCCER_MOODS

_SDK_GAME_CONTEXT_SCOPES = frozenset(
    {
        "character-public",
        "recent-chat-summary",
        "current-state",
        "pregame-context",
    }
)


_SDK_GAME_CONTEXT_SCOPE_LIMIT = 16


_SDK_GAME_MEMORY_MAX_BYTES = 256 * 1024


_SDK_AUTHOR_CONTROL_MAX_BYTES = 64 * 1024


_SDK_GAME_MEMORY_SUBMISSION_LIMIT = 16


_SDK_GAME_SPEECH_PENDING_LIMIT = 4


_SDK_GAME_SPEECH_CORRELATION_LIMIT = 8


_SDK_GAME_SPEECH_PRELOAD_TIMEOUT_SECONDS = 300.0


_SDK_GAME_ROUTE_PRELOAD_TASK_LIMIT = 8


_SDK_GAME_SPEECH_PRELOAD_CANCEL_SETTLE_SECONDS = 2.0


async def _cancel_preload_task_bounded(
    task: asyncio.Task, *, log: logging.Logger, cancel_timeout_seconds: float
) -> None:
    task.cancel()
    done, _ = await asyncio.wait(
        {task},
        timeout=cancel_timeout_seconds,
    )
    if task not in done:
        log.warning("⚠️ 小游戏语音预载任务未在取消上限内结束")
        return
    try:
        task.result()
    except (asyncio.CancelledError, Exception):
        pass


_SDK_GAME_MIRROR_PUBLISH_TIMEOUT_SECONDS = 15.0


_GAME_ROUTE_END_TOMBSTONE_TTL_SECONDS = 120.0


_GAME_ROUTE_END_TOMBSTONE_LIMIT = 256


_SDK_ROUTE_INSTANCE_ID_LIMIT = 4


_SDK_ROUTE_INSTANCE_ID_MAX_CHARS = 128


def _sdk_route_instance_ids(data: dict) -> tuple[str, ...]:
    """Return the bounded, de-duplicated route generations owned by the SDK."""
    result: list[str] = []

    def append(value: Any) -> None:
        if not isinstance(value, str):
            return
        normalized = value.strip()
        if (
            not normalized
            or len(normalized) > _SDK_ROUTE_INSTANCE_ID_MAX_CHARS
            or normalized in result
            or len(result) >= _SDK_ROUTE_INSTANCE_ID_LIMIT
        ):
            return
        result.append(normalized)

    append(data.get("sdk_route_instance_id"))
    candidates = data.get("sdk_route_instance_ids")
    if isinstance(candidates, list):
        for candidate in candidates:
            append(candidate)
    return tuple(result)


def _prune_game_route_end_tombstones(
    now: float | None = None,
    *,
    monotonic: Callable[[], float],
    tombstones: OrderedDict[tuple[str, str, str, str], float],
    limit: int,
) -> None:
    current = monotonic() if now is None else now
    expired = [key for key, expires_at in tombstones.items() if expires_at <= current]
    for key in expired:
        tombstones.pop(key, None)
    while len(tombstones) > limit:
        tombstones.popitem(last=False)


def _remember_game_route_end_before_start(
    character_name: str,
    game_type: str,
    session_id: str,
    route_instance_id: str = "",
    *,
    monotonic: Callable[[], float],
    tombstones: OrderedDict[tuple[str, str, str, str], float],
    ttl_seconds: float,
    prune_fn: Callable[[float], None],
) -> None:
    now = monotonic()
    prune_fn(now)
    key = (
        str(character_name or ""),
        str(game_type or ""),
        str(session_id or "default"),
        str(route_instance_id or ""),
    )
    tombstones.pop(key, None)
    tombstones[key] = now + ttl_seconds
    prune_fn(now)


def _consume_game_route_end_before_start(
    character_name: str,
    game_type: str,
    session_id: str,
    route_instance_id: str = "",
    *,
    monotonic: Callable[[], float],
    tombstones: OrderedDict[tuple[str, str, str, str], float],
    prune_fn: Callable[[float], None],
) -> bool:
    now = monotonic()
    prune_fn(now)
    key = (
        str(character_name or ""),
        str(game_type or ""),
        str(session_id or "default"),
        str(route_instance_id or ""),
    )
    expires_at = tombstones.pop(key, None)
    return expires_at is not None and expires_at > now


_EXTERNAL_VOICE_DEDUP_TTL_SECONDS = 30.0


_EXTERNAL_VOICE_DEDUP_MAX_ENTRIES = 64


_SSML_TAG_PATTERN = re.compile(
    r"</?(?:[a-z][\w-]*:)?(?:"
    r"speak|p|s|break|say-as|phoneme|sub|prosody|emphasis|voice|audio|mark|lang|w|token|express-as|effect"
    r")(?:\s+[^<>\n]{0,120})?\s*/?>",
    re.IGNORECASE,
)


_SOCCER_QUICK_LINE_KEYS = {
    "goal-scored",
    "goal-conceded",
    "own-goal-by-ai",
    "own-goal-by-player",
    "steal",
    "stolen",
    "player-idle",
    "player-charging-long",
    "free-ball",
    "startle-direct",
    "startle-graze",
    "zoneout",
}


_BADMINTON_QUICK_LINE_KEYS = {
    "line_in",
    "net_touch",
    "zone_in",
    "out",
    "net",
    "shot_missed",
    "game_over",
    "long_aim",
    "close_to_record",
    "new_record",
    "streak_5",
    "streak_10",
    "streak_15",
    "streak_20",
}


_BADMINTON_QUICK_LINES_CACHE_MAX = 32


_BADMINTON_CHAT_RATE_WINDOW_SECONDS = 8.0


_BADMINTON_CHAT_RATE_MAX = 10


def _normalize_quick_lines(value: Any, allowed_keys: set[str] | None = None) -> Dict[str, list[str]]:
    """Validate and trim quick-path lines; failed keys fall back to built-in copy."""
    if not isinstance(value, dict):
        return {}

    normalized: Dict[str, list[str]] = {}
    keys = allowed_keys or _SOCCER_QUICK_LINE_KEYS
    for key in keys:
        lines = value.get(key)
        if not isinstance(lines, list):
            continue
        clean_lines: list[str] = []
        for item in lines:
            if not isinstance(item, str):
                continue
            line = item.strip().replace("\n", " ")
            if not line:
                continue
            clean_lines.append(line[:24])
            if len(clean_lines) >= 4:
                break
        if clean_lines:
            normalized[key] = clean_lines
    return normalized


# Lifecycle responses to an SDK route are deliberately narrower than the
# internal route state. In particular, preGameContext may contain recent
# dialogue/memory and is only available to SDK games through the
# capability-gated context endpoint.
_SDK_LIFECYCLE_STATE_FIELDS = (
    "game_type",
    "session_id",
    "lanlan_name",
    "game_route_active",
    "before_game_external_mode",
    "before_game_external_active",
    "game_external_voice_route_active",
    "game_external_text_route_active",
    "game_input_mode",
    "activation_source",
    "external_suspended_by_game",
    "should_resume_external_on_exit",
    "game_memory_enabled",
    "game_memory_player_interaction_enabled",
    "game_memory_event_reply_enabled",
    "game_memory_archive_enabled",
    "game_memory_postgame_context_enabled",
    "game_memory_tail_count",
    "soccer_game_memory_enabled",
    "soccer_game_memory_player_interaction_enabled",
    "soccer_game_memory_event_reply_enabled",
    "soccer_game_memory_archive_enabled",
    "soccer_game_memory_postgame_context_enabled",
    "badminton_game_memory_enabled",
    "badminton_game_memory_player_interaction_enabled",
    "badminton_game_memory_event_reply_enabled",
    "badminton_game_memory_archive_enabled",
    "badminton_game_memory_postgame_context_enabled",
    "game_started",
    "game_started_at",
    "game_started_elapsed_ms",
    "game_exit_started_elapsed_ms",
    "accidental_game_entry_exit",
    "created_at",
    "last_activity",
    "heartbeat_enabled",
    "last_heartbeat_at",
    "heartbeat_interval_seconds",
    "heartbeat_timeout_seconds",
    "hidden_heartbeat_timeout_seconds",
    "page_visible",
    "visibility_state",
    "mode",
    "nekoInitiated",
    "user_language",
    "user_language_source",
)


def _public_route_state(state: dict | None) -> dict:
    if not state:
        return {"game_route_active": False}
    public = {k: v for k, v in state.items() if not str(k).startswith("_")}
    if str(state.get("_sdk_route_instance_id") or "").strip():
        # Only routes that opted into SDK generations get the capability-gated
        # projection. Built-in routes predate that gate and keep the historical
        # full shape — soccer (_applyPreGameContext) and badminton
        # (applyPreGameContext) read preGameContext straight off this response,
        # so narrowing it for them would silently drop their pregame context.
        public = {key: public[key] for key in _SDK_LIFECYCLE_STATE_FIELDS if key in public}
    public["dialog_count"] = len(state.get("game_dialog_log") or [])
    public["pending_output_count"] = len(state.get("pending_outputs") or [])
    return public


def _sdk_bounded_json_copy(value: Any, *, field: str, maximum_bytes: int) -> Any:
    """Return a detached JSON value while enforcing the public SDK byte bound."""
    try:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"{field}_not_json") from exc
    if len(encoded) > maximum_bytes:
        raise ValueError(f"{field}_too_large")
    try:
        return json.loads(encoded.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{field}_not_json") from exc


def _sdk_route_instance_error(state: dict | None, data: dict) -> dict | None:
    """Reject stale SDK capabilities once a route has a generation identity."""
    actual = str(data.get("sdk_route_instance_id") or "").strip()
    if not isinstance(state, dict):
        if not actual:
            return None
        return {
            "ok": False,
            "reason": "route_instance_id_mismatch",
            "state": _public_route_state(None),
        }
    expected = str(state.get("_sdk_route_instance_id") or "").strip()
    if not expected:
        # Routes opened by legacy callers predate generation binding and retain
        # their historical session-only compatibility.
        return None
    if actual == expected:
        return None
    return {
        "ok": False,
        "reason": "route_instance_id_mismatch",
        "state": _public_route_state(state),
    }


def _sdk_active_route_from_payload(
    game_type: str,
    data: dict,
    *,
    allow_pre_route: bool = False,
    active_state_fn: Callable[..., dict | None],
    resolve_name_fn: Callable[[Any], str],
    instance_error_fn: Callable[[dict | None, dict], dict | None],
) -> tuple[str, str, dict | None, dict | None]:
    character_name = resolve_name_fn(data.get("lanlan_name"))
    session_id = str(data.get("session_id") or data.get("sessionId") or "").strip()
    if not character_name:
        return "", session_id, None, {"ok": False, "reason": "missing_lanlan_name"}
    state = active_state_fn(character_name, game_type)
    if not state:
        if allow_pre_route:
            route_instance_error = instance_error_fn(None, data)
            if route_instance_error is not None:
                return character_name, session_id, None, route_instance_error
            return character_name, session_id, None, None
        return (
            character_name,
            session_id,
            None,
            {
                "ok": False,
                "reason": "game_route_inactive",
            },
        )
    current_session_id = str(state.get("session_id") or "")
    if not session_id:
        # Pre-SDK callers may omit session_id entirely, and the endpoints this
        # helper replaced read that as "no session assertion" rather than as a
        # mismatch. Only a caller that opted into SDK route generations has to
        # pin an exact session; everyone else adopts the active one.
        if str(data.get("sdk_route_instance_id") or "").strip():
            return (
                character_name,
                session_id,
                state,
                {
                    "ok": False,
                    "reason": "session_id_mismatch",
                    "state": _public_route_state(state),
                },
            )
        session_id = current_session_id
    elif session_id != current_session_id:
        return (
            character_name,
            session_id,
            state,
            {
                "ok": False,
                "reason": "session_id_mismatch",
                "state": _public_route_state(state),
            },
        )
    route_instance_error = (
        instance_error_fn(state, data) if state and state.get("game_route_active") else None
    )
    if route_instance_error is not None:
        return character_name, session_id, state, route_instance_error
    return character_name, session_id, state, None


def _character_route_owned_by_another_game(
    character_name: str, game_type: str, *, active_state_fn: Callable[..., dict | None]
) -> bool:
    """True when the character's active route belongs to a different game slot.

    ``_game_route_states`` is keyed by ``(character_name, game_type)`` but the sink
    every output endpoint writes to is per character. Pre-route output is a
    deliberate feature (opening-screen work before ``/route/start``), and it is
    admitted whenever *this* game's slot is empty -- which stays true for the
    whole time another game owns the character. Callers that emit to the user
    must ask this question too, or a second surface's generation-free line lands
    on the owner's stream.

    NOT A SECURITY BOUNDARY, despite how the call sites read
    (``foreign_route_owner``, ``route_owned_by_other_game``). The "ownership" it
    consults is self-asserted: the caller supplies ``lanlan_name`` and the
    ``game_type`` path segment, and anything that can reach this router can take
    a character's route outright by POSTing ``/route/start``, which carries no
    local-mutation validation -- after which this returns False for it and True
    for the real game. It guards ACCIDENTS: two surfaces open on one character,
    the second falling back to local play after its own start failed. The
    same-origin adapter is documented as a delivery mechanism rather than an
    isolation boundary (``static/game/sdk/README.md``), and that is the model
    this belongs to.

    Its cost is real and deliberate: a route whose window closed without
    ``/route/end`` keeps its slot for the heartbeat grace period, so a game
    opened during that window has its opening lines refused. The refusal is
    visible to the caller (``ok: false`` plus a reason), never silent.
    """
    if not character_name:
        return False
    if active_state_fn(character_name, game_type) is not None:
        return False
    return active_state_fn(character_name) is not None


def _game_route_stale_session_response(
    state: dict | None,
    session_id: str,
    *,
    character_name: str,
    method: str,
) -> dict | None:
    if not (state and session_id and session_id != str(state.get("session_id") or "")):
        return None

    result: dict[str, Any] = {
        "ok": True,
        "skipped": "stale_session",
        "reason": "session_id_mismatch",
        "handled": False,
        "lanlan_name": character_name,
        "method": method,
        "state": _public_route_state(state),
    }
    if method == "project_text_mirror":
        result["mirrored"] = False
    elif method == "project_tts":
        result.update(
            {
                "audio_sent": False,
                "audio_committed": False,
                "voice_source": {
                    "provider": "project_tts",
                    "method": "project_tts",
                    "skipped": "stale_session",
                },
            }
        )
    return result


def _game_route_closed_session_response(
    data: dict[str, Any],
    *,
    session_id: str,
    character_name: str,
    method: str,
) -> dict | None:
    source = str(data.get("source") or "")
    if (
        not session_id
        or not data.get("lanlan_name")
        or source not in {"game-llm-result", "game_llm", "game_route"}
    ):
        return None

    result: dict[str, Any] = {
        "ok": True,
        "skipped": "stale_session",
        "reason": "route_closed",
        "handled": False,
        "lanlan_name": character_name,
        "method": method,
        "state": _public_route_state(None),
    }
    if method == "project_text_mirror":
        result["mirrored"] = False
    elif method == "project_tts":
        result.update(
            {
                "audio_sent": False,
                "audio_committed": False,
                "voice_source": {
                    "provider": "project_tts",
                    "method": "project_tts",
                    "skipped": "stale_session",
                },
            }
        )
    return result


def _resolve_character_name(raw: Any = None, *, character_info_fn: Callable[[], dict]) -> str:
    character_name = str(raw or "").strip()
    if character_name:
        return character_name
    try:
        return str(character_info_fn().get("lanlan_name") or "").strip()
    except Exception:
        return ""


def _parse_control_instructions(
    reply: str, game_type: str = "soccer", *, is_badminton_fn: Callable[[Any], bool]
) -> Dict[str, Any]:
    """Parse structured control instructions from the reply."""
    import json as _json

    text = reply.strip()
    lines = text.split("\n")
    line_text = text
    control = {}
    json_control_seen = False

    def apply_control(parsed: Any) -> None:
        nonlocal json_control_seen
        if not isinstance(parsed, dict):
            return
        json_control_seen = True
        mood = str(parsed.get("mood") or "").strip()
        if mood in _SOCCER_MOODS:
            control["mood"] = mood
        if is_badminton_fn(game_type):
            expression = str(parsed.get("expression") or "").strip()
            intensity = str(parsed.get("intensity") or "").strip()
            difficulty = str(parsed.get("difficulty") or "").strip()
            if expression in {"cheer", "shock", "hype", "anticipate", "bored", "tease"}:
                control["expression"] = expression
            if intensity in {"low", "medium", "high"}:
                control["intensity"] = intensity
            if difficulty in _SOCCER_DIFFICULTIES:
                control["difficulty"] = difficulty
            if "reason" in parsed:
                reason = str(parsed.get("reason") or "").strip()
                if reason:
                    control["reason"] = reason[:120]
        else:
            difficulty = str(parsed.get("difficulty") or "").strip()
            if difficulty in _SOCCER_DIFFICULTIES:
                control["difficulty"] = difficulty
            if "reason" in parsed:
                reason = str(parsed.get("reason") or "").strip()
                if reason:
                    control["reason"] = reason[:120]

    # Prefer the canonical format: JSON control instructions alone on the final line.
    if len(lines) > 1 and lines[-1].strip().startswith("{") and lines[-1].strip().endswith("}"):
        try:
            parsed = _json.loads(lines[-1].strip())
            apply_control(parsed)
            if control or json_control_seen:
                line_text = "\n".join(lines[:-1]).strip()
        except _json.JSONDecodeError:
            pass

    # Tolerate models appending JSON to the dialogue line; strip it to prevent display in bubbles.
    if not json_control_seen:
        json_start = text.rfind("{")
        json_end = text.rfind("}")
        if 0 <= json_start < json_end == len(text) - 1:
            try:
                parsed = _json.loads(text[json_start : json_end + 1])
                apply_control(parsed)
                if control or json_control_seen:
                    line_text = text[:json_start].strip()
            except _json.JSONDecodeError:
                pass

    return {
        "line": _sanitize_game_visible_line(line_text),
        "control": control,
    }


def _parse_author_managed_control_instructions(reply: str) -> Dict[str, Any]:
    """Parse a game-neutral author-managed line plus trailing JSON control.

    The server deliberately does not recognize football/badminton fields here.
    The public SDK validates the returned control against the manifest contract
    before dispatching it to game code.
    """
    text = str(reply or "").strip()
    lines = text.split("\n")
    line_text = text
    control: dict[str, Any] = {}

    candidates: list[tuple[int, str]] = []
    if len(lines) > 1:
        candidates.append((text.rfind(lines[-1]), lines[-1].strip()))
    json_start = text.rfind("{")
    if json_start >= 0:
        candidates.append((json_start, text[json_start:].strip()))

    seen_offsets: set[int] = set()
    for offset, candidate in candidates:
        if offset in seen_offsets or not candidate.startswith("{") or not candidate.endswith("}"):
            continue
        seen_offsets.add(offset)
        try:
            parsed = json.loads(candidate)
        except (TypeError, ValueError):
            continue
        if not isinstance(parsed, dict):
            continue
        try:
            control = _sdk_bounded_json_copy(
                parsed,
                field="author_control",
                maximum_bytes=_SDK_AUTHOR_CONTROL_MAX_BYTES,
            )
        except ValueError:
            control = {}
        line_text = text[:offset].strip()
        break

    return {
        "line": _sanitize_game_visible_line(line_text),
        "control": control,
    }


def _strip_ssml_like_tags(text: str) -> str:
    """Remove known SSML tags before handing text to TTS."""
    line = str(text or "")
    line = _SSML_TAG_PATTERN.sub("", line)
    line = re.sub(r"\s+", " ", line).strip()
    return line[:240]


def _check_badminton_chat_rate(
    character_name: str,
    session_id: str,
    *,
    monotonic: Callable[[], float],
    windows: OrderedDict[str, list[float]],
    max_calls: int,
    window_seconds: float,
) -> bool:
    key = f"{str(character_name or '').strip()}:{str(session_id or '').strip()}"
    now = monotonic()
    cutoff = now - window_seconds
    window = [ts for ts in windows.get(key, []) if ts >= cutoff]
    if len(window) >= max_calls:
        windows[key] = window
        return False
    window.append(now)
    windows[key] = window
    windows.move_to_end(key)
    while len(windows) > 128:
        windows.popitem(last=False)
    return True
