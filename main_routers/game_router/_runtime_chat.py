"""Game router chat execution, control parsing, history, and passive-guard helpers."""

import asyncio
import json
import re
from collections import OrderedDict
from typing import Any, Dict, Optional
from fastapi import Request
from fastapi.responses import JSONResponse

def _validate_game_mutation_request(
    request: Request,
    data: Any = None,
) -> JSONResponse | None:
    """Reject unauthenticated/cross-site requests and explicit non-JSON Content-Type."""
    from ..system_router._shared import _validate_local_mutation_request

    raw_ct = request.headers.get("content-type", "")
    if raw_ct and raw_ct.split(";", 1)[0].strip().lower() != "application/json":
        return JSONResponse(
            {"ok": False, "reason": "unsupported_media_type"},
            status_code=415,
        )
    payload = data if isinstance(data, dict) else None
    return _validate_local_mutation_request(
        request,
        payload=payload,
        error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )
_SDK_GAME_CONTEXT_SCOPES = frozenset({
    "character-public",
    "recent-chat-summary",
    "current-state",
    "pregame-context",
})
_SDK_GAME_CONTEXT_SCOPE_LIMIT = 16
_SDK_GAME_MEMORY_MAX_BYTES = 256 * 1024
_SDK_AUTHOR_CONTROL_MAX_BYTES = 64 * 1024
_SDK_GAME_MEMORY_SUBMISSION_LIMIT = 16
_SDK_GAME_SPEECH_PENDING_LIMIT = 4
_SDK_GAME_SPEECH_CORRELATION_LIMIT = 8
_SDK_GAME_SPEECH_PRELOAD_TIMEOUT_SECONDS = 300.0
_SDK_GAME_ROUTE_PRELOAD_TASK_LIMIT = 8
_SDK_GAME_SPEECH_PRELOAD_CANCEL_SETTLE_SECONDS = 2.0


async def _cancel_preload_task_bounded(task: asyncio.Task) -> None:
    from . import runtime as _rt
    task.cancel()
    done, _ = await _rt.asyncio.wait(
        {task},
        timeout=_rt._SDK_GAME_SPEECH_PRELOAD_CANCEL_SETTLE_SECONDS,
    )
    if task not in done:
        _rt.logger.warning("⚠️ 小游戏语音预载任务未在取消上限内结束")
        return
    try:
        task.result()
    except (_rt.asyncio.CancelledError, Exception):
        pass


_SDK_GAME_MIRROR_PUBLISH_TIMEOUT_SECONDS = 15.0
_GAME_ROUTE_END_TOMBSTONE_TTL_SECONDS = 120.0
_GAME_ROUTE_END_TOMBSTONE_LIMIT = 256
_SDK_ROUTE_INSTANCE_ID_LIMIT = 4
_SDK_ROUTE_INSTANCE_ID_MAX_CHARS = 128


# A page-exit beacon can reach the backend before its already-dispatched
# route/start request enters the activation lock. Keep a short, bounded marker
# so that exact start is consumed instead of resurrecting a route after the
# page is gone. Entries are removed on match, expiry, and capacity eviction.
_game_route_end_tombstones: OrderedDict[tuple[str, str, str, str], float] = OrderedDict()


def _sdk_route_instance_ids(data: dict) -> tuple[str, ...]:
    """Return the bounded, de-duplicated route generations owned by the SDK."""
    from . import runtime as _rt
    result: list[str] = []

    def append(value: Any) -> None:
        if not isinstance(value, str):
            return
        normalized = value.strip()
        if (
            not normalized
            or len(normalized) > _rt._SDK_ROUTE_INSTANCE_ID_MAX_CHARS
            or normalized in result
            or len(result) >= _rt._SDK_ROUTE_INSTANCE_ID_LIMIT
        ):
            return
        result.append(normalized)

    append(data.get("sdk_route_instance_id"))
    candidates = data.get("sdk_route_instance_ids")
    if isinstance(candidates, list):
        for candidate in candidates:
            append(candidate)
    return tuple(result)


def _prune_game_route_end_tombstones(now: float | None = None) -> None:
    from . import runtime as _rt
    current = _rt.time.monotonic() if now is None else now
    expired = [
        key for key, expires_at in _rt._game_route_end_tombstones.items()
        if expires_at <= current
    ]
    for key in expired:
        _rt._game_route_end_tombstones.pop(key, None)
    while len(_rt._game_route_end_tombstones) > _rt._GAME_ROUTE_END_TOMBSTONE_LIMIT:
        _rt._game_route_end_tombstones.popitem(last=False)


def _remember_game_route_end_before_start(
    lanlan_name: str,
    game_type: str,
    session_id: str,
    route_instance_id: str = "",
) -> None:
    from . import runtime as _rt
    now = _rt.time.monotonic()
    _rt._prune_game_route_end_tombstones(now)
    key = (
        str(lanlan_name or ""), str(game_type or ""),
        str(session_id or "default"), str(route_instance_id or ""),
    )
    _rt._game_route_end_tombstones.pop(key, None)
    _rt._game_route_end_tombstones[key] = now + _rt._GAME_ROUTE_END_TOMBSTONE_TTL_SECONDS
    _rt._prune_game_route_end_tombstones(now)


def _consume_game_route_end_before_start(
    lanlan_name: str,
    game_type: str,
    session_id: str,
    route_instance_id: str = "",
) -> bool:
    from . import runtime as _rt
    now = _rt.time.monotonic()
    _rt._prune_game_route_end_tombstones(now)
    key = (
        str(lanlan_name or ""), str(game_type or ""),
        str(session_id or "default"), str(route_instance_id or ""),
    )
    expires_at = _rt._game_route_end_tombstones.pop(key, None)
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
    "goal-scored", "goal-conceded", "own-goal-by-ai", "own-goal-by-player",
    "steal", "stolen", "player-idle", "player-charging-long",
    "free-ball", "startle-direct", "startle-graze", "zoneout",
}


_BADMINTON_QUICK_LINE_KEYS = {
    "line_in", "net_touch", "zone_in", "out", "net",
    "shot_missed", "game_over", "long_aim", "close_to_record",
    "new_record", "streak_5", "streak_10", "streak_15", "streak_20",
}


_badminton_quick_lines_cache: OrderedDict[str, Dict[str, list[str]]] = OrderedDict()


_BADMINTON_QUICK_LINES_CACHE_MAX = 32


_badminton_chat_rate_windows: OrderedDict[str, list[float]] = OrderedDict()


_BADMINTON_CHAT_RATE_WINDOW_SECONDS = 8.0


_BADMINTON_CHAT_RATE_MAX = 10


def _game_dialog_history_user_text(item: dict, labels: dict[str, str]) -> str:
    item_type = item.get("type")
    if item_type == "user":
        text = str(item.get("text") or "").strip()
        return labels["player_line"].format(text=text) if text else ""
    if item_type == "game_event":
        kind = str(item.get("kind") or "event")
        text = str(item.get("text") or "").strip()
        if text:
            return labels["game_event_text"].format(kind=kind, text=text)
        return labels["game_event"].format(kind=kind)
    return ""


def _game_dialog_history_assistant_text(item: dict) -> str:
    from . import runtime as _rt
    item_type = item.get("type")
    if item_type == "assistant":
        line = str(item.get("line") or "").strip()
    elif item_type == "game_event":
        line = str(item.get("result_line") or "").strip()
    else:
        return ""
    return _rt._sanitize_game_visible_line(line)


def _build_game_recent_history_messages(state: dict | None, language: str | None = None) -> list:
    from . import runtime as _rt
    if not isinstance(state, dict):
        return []
    from utils.llm_client import AIMessage, HumanMessage

    labels = _rt.get_game_recent_history_message_labels(language)
    messages = []
    last_role = "system"
    dialogues = _rt._game_context_recent_dialogues(state, _rt._GAME_CONTEXT_FAILURE_VISIBLE_WINDOW_MAX_COUNT)
    if dialogues and isinstance(dialogues[-1], dict) and dialogues[-1].get("type") == "user":
        dialogues = dialogues[:-1]
    for item in dialogues:
        if not isinstance(item, dict):
            continue
        user_text = _rt._game_dialog_history_user_text(item, labels)
        assistant_text = _rt._game_dialog_history_assistant_text(item)
        if user_text:
            if last_role == "human" and messages:
                previous_content = str(getattr(messages[-1], "content", "")).rstrip()
                messages[-1].content = f"{previous_content}\n{user_text}" if previous_content else user_text
            else:
                messages.append(HumanMessage(content=user_text))
            last_role = "human"
        if assistant_text:
            if last_role == "human":
                messages.append(AIMessage(content=assistant_text))
                last_role = "ai"
            else:
                messages.append(HumanMessage(content=labels["previous_character_output"].format(text=assistant_text)))
                last_role = "human"
    return messages


def _reset_game_session_text_history_for_turn(entry: dict, route_state: dict | None) -> None:
    from . import runtime as _rt
    session = entry.get("session") if isinstance(entry, dict) else None
    if session is None:
        return
    from utils.llm_client import SystemMessage

    instructions = str(entry.get("instructions") or getattr(session, "_instructions", "") or "")
    language = _rt._entry_prompt_locale(entry)
    history = [SystemMessage(content=instructions)] if instructions else []
    history.extend(_rt._build_game_recent_history_messages(route_state, language))
    session._instructions = instructions
    session._conversation_history = history


def _normalize_quick_lines(value: Any, allowed_keys: set[str] | None = None) -> Dict[str, list[str]]:
    """Validate and trim quick-path lines; failed keys fall back to built-in copy."""
    from . import runtime as _rt
    if not isinstance(value, dict):
        return {}

    normalized: Dict[str, list[str]] = {}
    keys = allowed_keys or _rt._SOCCER_QUICK_LINE_KEYS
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
    from . import runtime as _rt
    if not state:
        return {"game_route_active": False}
    public = {k: v for k, v in state.items() if not str(k).startswith("_")}
    if str(state.get("_sdk_route_instance_id") or "").strip():
        # Only routes that opted into SDK generations get the capability-gated
        # projection. Built-in routes predate that gate and keep the historical
        # full shape — soccer (_applyPreGameContext) and badminton
        # (applyPreGameContext) read preGameContext straight off this response,
        # so narrowing it for them would silently drop their pregame context.
        public = {
            key: public[key]
            for key in _rt._SDK_LIFECYCLE_STATE_FIELDS
            if key in public
        }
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
    from . import runtime as _rt
    actual = str(data.get("sdk_route_instance_id") or "").strip()
    if not isinstance(state, dict):
        if not actual:
            return None
        return {
            "ok": False,
            "reason": "route_instance_id_mismatch",
            "state": _rt._public_route_state(None),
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
        "state": _rt._public_route_state(state),
    }


def _sdk_active_route_from_payload(
    game_type: str,
    data: dict,
    *,
    allow_pre_route: bool = False,
) -> tuple[str, str, dict | None, dict | None]:
    from . import runtime as _rt
    lanlan_name = _rt._resolve_lanlan_name(data.get("lanlan_name"))
    session_id = str(data.get("session_id") or data.get("sessionId") or "").strip()
    if not lanlan_name:
        return "", session_id, None, {"ok": False, "reason": "missing_lanlan_name"}
    state = _rt._get_active_game_route_state(lanlan_name, game_type)
    if not state:
        if allow_pre_route:
            route_instance_error = _rt._sdk_route_instance_error(None, data)
            if route_instance_error is not None:
                return lanlan_name, session_id, None, route_instance_error
            return lanlan_name, session_id, None, None
        return lanlan_name, session_id, None, {
            "ok": False,
            "reason": "game_route_inactive",
        }
    current_session_id = str(state.get("session_id") or "")
    if not session_id:
        # Pre-SDK callers may omit session_id entirely, and the endpoints this
        # helper replaced read that as "no session assertion" rather than as a
        # mismatch. Only a caller that opted into SDK route generations has to
        # pin an exact session; everyone else adopts the active one.
        if str(data.get("sdk_route_instance_id") or "").strip():
            return lanlan_name, session_id, state, {
                "ok": False,
                "reason": "session_id_mismatch",
                "state": _rt._public_route_state(state),
            }
        session_id = current_session_id
    elif session_id != current_session_id:
        return lanlan_name, session_id, state, {
            "ok": False,
            "reason": "session_id_mismatch",
            "state": _rt._public_route_state(state),
        }
    route_instance_error = (
        _rt._sdk_route_instance_error(state, data)
        if state and state.get("game_route_active")
        else None
    )
    if route_instance_error is not None:
        return lanlan_name, session_id, state, route_instance_error
    return lanlan_name, session_id, state, None


def _character_route_owned_by_another_game(lanlan_name: str, game_type: str) -> bool:
    """True when the character's active route belongs to a different game slot.

    ``_game_route_states`` is keyed by ``(lanlan_name, game_type)`` but the sink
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
    from . import runtime as _rt
    if not lanlan_name:
        return False
    if _rt._get_active_game_route_state(lanlan_name, game_type) is not None:
        return False
    return _rt._get_active_game_route_state(lanlan_name) is not None


def _game_route_stale_session_response(
    state: dict | None,
    session_id: str,
    *,
    lanlan_name: str,
    method: str,
) -> dict | None:
    from . import runtime as _rt
    if not (state and session_id and session_id != str(state.get("session_id") or "")):
        return None

    result: dict[str, Any] = {
        "ok": True,
        "skipped": "stale_session",
        "reason": "session_id_mismatch",
        "handled": False,
        "lanlan_name": lanlan_name,
        "method": method,
        "state": _rt._public_route_state(state),
    }
    if method == "project_text_mirror":
        result["mirrored"] = False
    elif method == "project_tts":
        result.update({
            "audio_sent": False,
            "audio_committed": False,
            "voice_source": {
                "provider": "project_tts",
                "method": "project_tts",
                "skipped": "stale_session",
            },
        })
    return result


def _game_route_closed_session_response(
    data: dict[str, Any],
    *,
    session_id: str,
    lanlan_name: str,
    method: str,
) -> dict | None:
    from . import runtime as _rt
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
        "lanlan_name": lanlan_name,
        "method": method,
        "state": _rt._public_route_state(None),
    }
    if method == "project_text_mirror":
        result["mirrored"] = False
    elif method == "project_tts":
        result.update({
            "audio_sent": False,
            "audio_committed": False,
            "voice_source": {
                "provider": "project_tts",
                "method": "project_tts",
                "skipped": "stale_session",
            },
        })
    return result


def _resolve_lanlan_name(raw: Any = None) -> str:
    from . import runtime as _rt
    lanlan_name = str(raw or "").strip()
    if lanlan_name:
        return lanlan_name
    try:
        return str(_rt._get_current_character_info().get("lanlan_name") or "").strip()
    except Exception:
        return ""


def _parse_control_instructions(reply: str, game_type: str = "soccer") -> Dict[str, Any]:
    """Parse structured control instructions from the reply."""
    from . import runtime as _rt
    import json as _json

    text = reply.strip()
    lines = text.split('\n')
    line_text = text
    control = {}
    json_control_seen = False

    def apply_control(parsed: Any) -> None:
        nonlocal json_control_seen
        if not isinstance(parsed, dict):
            return
        json_control_seen = True
        mood = str(parsed.get("mood") or "").strip()
        if mood in _rt._SOCCER_MOODS:
            control["mood"] = mood
        if _rt._is_badminton_game_type(game_type):
            expression = str(parsed.get("expression") or "").strip()
            intensity = str(parsed.get("intensity") or "").strip()
            difficulty = str(parsed.get("difficulty") or "").strip()
            if expression in {"cheer", "shock", "hype", "anticipate", "bored", "tease"}:
                control["expression"] = expression
            if intensity in {"low", "medium", "high"}:
                control["intensity"] = intensity
            if difficulty in _rt._SOCCER_DIFFICULTIES:
                control["difficulty"] = difficulty
            if "reason" in parsed:
                reason = str(parsed.get("reason") or "").strip()
                if reason:
                    control["reason"] = reason[:120]
        else:
            difficulty = str(parsed.get("difficulty") or "").strip()
            if difficulty in _rt._SOCCER_DIFFICULTIES:
                control["difficulty"] = difficulty
            if "reason" in parsed:
                reason = str(parsed.get("reason") or "").strip()
                if reason:
                    control["reason"] = reason[:120]

    # Prefer the canonical format: JSON control instructions alone on the final line.
    if len(lines) > 1 and lines[-1].strip().startswith('{') and lines[-1].strip().endswith('}'):
        try:
            parsed = _json.loads(lines[-1].strip())
            apply_control(parsed)
            if control or json_control_seen:
                line_text = '\n'.join(lines[:-1]).strip()
        except _json.JSONDecodeError:
            pass

    # Tolerate models appending JSON to the dialogue line; strip it to prevent display in bubbles.
    if not json_control_seen:
        json_start = text.rfind('{')
        json_end = text.rfind('}')
        if 0 <= json_start < json_end == len(text) - 1:
            try:
                parsed = _json.loads(text[json_start:json_end + 1])
                apply_control(parsed)
                if control or json_control_seen:
                    line_text = text[:json_start].strip()
            except _json.JSONDecodeError:
                pass

    return {
        'line': _rt._sanitize_game_visible_line(line_text),
        'control': control,
    }


def _parse_author_managed_control_instructions(reply: str) -> Dict[str, Any]:
    """Parse a game-neutral author-managed line plus trailing JSON control.

    The server deliberately does not recognize football/badminton fields here.
    The public SDK validates the returned control against the manifest contract
    before dispatching it to game code.
    """
    from . import runtime as _rt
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
            control = _rt._sdk_bounded_json_copy(
                parsed,
                field="author_control",
                maximum_bytes=_rt._SDK_AUTHOR_CONTROL_MAX_BYTES,
            )
        except ValueError:
            control = {}
        line_text = text[:offset].strip()
        break

    return {
        "line": _rt._sanitize_game_visible_line(line_text),
        "control": control,
    }


def _strip_ssml_like_tags(text: str) -> str:
    """Remove known SSML tags before handing text to TTS."""
    from . import runtime as _rt
    line = str(text or "")
    line = _rt._SSML_TAG_PATTERN.sub("", line)
    line = re.sub(r"\s+", " ", line).strip()
    return line[:240]


def _check_badminton_chat_rate(lanlan_name: str, session_id: str) -> bool:
    from . import runtime as _rt
    key = f"{str(lanlan_name or '').strip()}:{str(session_id or '').strip()}"
    now = _rt.time.monotonic()
    cutoff = now - _rt._BADMINTON_CHAT_RATE_WINDOW_SECONDS
    window = [ts for ts in _rt._badminton_chat_rate_windows.get(key, []) if ts >= cutoff]
    if len(window) >= _rt._BADMINTON_CHAT_RATE_MAX:
        _rt._badminton_chat_rate_windows[key] = window
        return False
    window.append(now)
    _rt._badminton_chat_rate_windows[key] = window
    _rt._badminton_chat_rate_windows.move_to_end(key)
    while len(_rt._badminton_chat_rate_windows) > 128:
        _rt._badminton_chat_rate_windows.popitem(last=False)
    return True


async def _run_game_chat(
    game_type: str,
    session_id: str,
    event: Any,
    *,
    lanlan_name: str = "",
    allow_postgame: bool = False,
    postgame_snapshot: Optional[dict] = None,
    postgame_meta_out: Optional[Dict[str, Any]] = None,
    prompt_locale: str | None = None,
    author_prompt: Dict[str, Any] | None = None,
    expected_route_state: dict | None = None,
    expected_route_instance_id: str = "",
) -> Dict[str, Any]:
    """Run A-layer game LLM for both HTTP game events and hijacked external text.

    B1/B2/B3: short-circuit if the route is mid-exit (or already
    inactive). Otherwise the chat would call ``stream_text`` against a
    session that finalize is about to close, and ``_append_game_dialog``
    afterwards would write into an already-archived state slot.

    ``allow_postgame=True`` is the legitimate exception: postgame text
    bubble runs *after* finalize on purpose (designed teardown step).
    The caller (``_deliver_postgame_text_bubble``) is responsible for
    closing the freshly-built session afterwards via
    ``_close_and_remove_session`` so the bypass doesn't leak a client.

    Postgame uses a private ``::postgame::<uuid>``-suffixed cache key so
    a racing ``/route/start`` reusing the user-facing ``session_id``
    cannot land on the same ``_game_sessions`` slot. The user-facing
    ``session_id`` is preserved for route_state lookups via
    ``_route_session_id``.
    """
    from . import runtime as _rt
    request_started_at = _rt.time.perf_counter()

    try:
        normalized_author_prompt = _rt._normalize_author_managed_prompt(author_prompt)
    except ValueError as exc:
        return {
            "error": "invalid_author_prompt",
            "message": str(exc),
            "line": "",
            "control": {},
        }

    if not event and normalized_author_prompt is None:
        return {"error": "缺少 event 字段", "line": "", "control": {}}
    lanlan_name = str(lanlan_name or "").strip()
    if isinstance(event, dict):
        event_lanlan_name = str(
            event.get("lanlan_name") or event.get("lanlanName") or ""
        ).strip()
        if event_lanlan_name:
            lanlan_name = event_lanlan_name
    _rt._append_game_session_debug_log(
        game_type,
        session_id,
        lanlan_name=lanlan_name,
        category="llm",
        event="game_chat_requested",
        message="小游戏主 LLM 请求开始",
        details={
            "allow_postgame": allow_postgame,
            "kind": event.get("kind") if isinstance(event, dict) else "",
            "round": event.get("round") if isinstance(event, dict) else None,
            "event_type": type(event).__name__,
        },
        sensitive_possible=isinstance(event, dict) and any(event.get(key) for key in ("textRaw", "userText", "userVoiceText")),
    )

    if normalized_author_prompt is None and game_type == "soccer" and isinstance(event, dict):
        balance_hint = _rt._build_soccer_balance_hint(event)
        if balance_hint:
            event = dict(event)
            event['balanceHint'] = balance_hint
    elif (
        normalized_author_prompt is None
        and _rt._is_badminton_game_type(game_type)
        and isinstance(event, dict)
    ):
        route_state = _rt._find_game_route_state_for_session(game_type, session_id, lanlan_name)
        event_mode = _rt._normalize_badminton_mode(event.get("mode") or (route_state.get("mode") if isinstance(route_state, dict) else ""))
        if event_mode == "duel":
            balance_hint = _rt._build_badminton_duel_balance_hint(event)
            if balance_hint:
                event = dict(event)
                event["mode"] = "duel"
                event["balanceHint"] = balance_hint

    chat_session_id = _rt._make_postgame_session_id(session_id) if allow_postgame else session_id

    # B1/B2: pre-create short-circuit. If the route is mid-exit (or
    # already inactive) we must not spawn a fresh ``OmniOfflineClient``
    # — that would survive past the finalize and become a permanent leak
    # since nothing else in the lifecycle would close it.
    if not allow_postgame:
        pre_state = _rt._find_game_route_state_for_session(game_type, session_id, lanlan_name)
        if expected_route_state is not None and (
            pre_state is not expected_route_state
            or (
                expected_route_instance_id
                and str((pre_state or {}).get("_sdk_route_instance_id") or "")
                != expected_route_instance_id
            )
        ):
            return {"line": "", "control": {}, "skipped": "route_superseded"}
        if isinstance(pre_state, dict) and (
            pre_state.get("_exit_flow_started")
            or pre_state.get("game_route_active") is False
        ):
            _rt.logger.info(
                "🎮 chat short-circuit (pre-create): route exiting/inactive game=%s sid=%s lanlan=%s",
                game_type, session_id, lanlan_name,
            )
            return {"line": "", "control": {}, "skipped": "route_inactive"}

    if normalized_author_prompt is not None:
        if allow_postgame:
            return {
                "error": "author_prompt_postgame_unsupported",
                "line": "",
                "control": {},
            }
        if not isinstance(pre_state, dict) or (
            pre_state.get("game_route_active") is not True
            or str(pre_state.get("session_id") or "") != str(session_id or "")
            or (expected_route_state is not None and pre_state is not expected_route_state)
            or (
                expected_route_instance_id
                and str(pre_state.get("_sdk_route_instance_id") or "")
                != expected_route_instance_id
            )
        ):
            return {"line": "", "control": {}, "skipped": "route_inactive"}

        try:
            author_result = await _rt._run_author_managed_game_chat(
                game_type,
                lanlan_name,
                normalized_author_prompt,
                prompt_locale=prompt_locale,
            )
        except _rt.asyncio.TimeoutError:
            _rt._append_game_session_debug_log(
                game_type,
                session_id,
                lanlan_name=lanlan_name,
                level="warning",
                category="llm",
                event="game_chat_timeout",
                message="作者编排的小游戏 LLM 响应超时，返回空台词",
                details={"timeout_seconds": 15.0, "prompt_mode": "author-managed"},
            )
            return {"error": "LLM 响应超时", "line": "", "control": {}}
        except Exception as exc:
            _rt.logger.error(
                "🎮 作者编排的游戏 LLM 调用失败: game=%s sid=%s error_type=%s",
                game_type,
                session_id,
                type(exc).__name__,
            )
            _rt._append_game_session_debug_log(
                game_type,
                session_id,
                lanlan_name=lanlan_name,
                level="error",
                category="llm",
                event="game_chat_exception",
                message="作者编排的小游戏主 LLM 调用失败",
                details={
                    "error_type": type(exc).__name__,
                    "prompt_mode": "author-managed",
                },
            )
            return {
                "error": "provider_unavailable",
                "reason": "provider_error",
                "error_type": type(exc).__name__,
                "line": "",
                "control": {},
            }

        post_state = _rt._find_game_route_state_for_session(game_type, session_id, lanlan_name)
        if not isinstance(post_state, dict) or (
            post_state.get("game_route_active") is not True
            or str(post_state.get("session_id") or "") != str(session_id or "")
            or post_state is not pre_state
            or (expected_route_state is not None and post_state is not expected_route_state)
            or (
                expected_route_instance_id
                and str(post_state.get("_sdk_route_instance_id") or "")
                != expected_route_instance_id
            )
        ):
            skipped = (
                "route_inactive"
                if isinstance(post_state, dict)
                and post_state.get("game_route_active") is not True
                else "route_superseded"
            )
            return {"line": "", "control": {}, "skipped": skipped}

        result = _rt._parse_author_managed_control_instructions(author_result["reply"])
        total_elapsed_ms = int((_rt.time.perf_counter() - request_started_at) * 1000)
        result["metrics"] = {
            "llm_ms": author_result["llm_ms"],
            "total_ms": total_elapsed_ms,
        }
        result["llm_source"] = author_result["source"]
        _rt.logger.info(
            "🎮 [%s:%s] 作者编排 LLM 完成: messages=%s roles=%s llm_ms=%s total_ms=%s",
            game_type,
            session_id,
            author_result["message_count"],
            ",".join(author_result["roles"]),
            author_result["llm_ms"],
            total_elapsed_ms,
        )
        _rt._append_game_session_debug_log(
            game_type,
            session_id,
            lanlan_name=lanlan_name,
            category="llm",
            event="game_chat_completed",
            message="作者编排的小游戏主 LLM 返回完成",
            details={
                "prompt_mode": "author-managed",
                "message_count": author_result["message_count"],
                "roles": author_result["roles"],
                "llm_ms": author_result["llm_ms"],
                "total_ms": total_elapsed_ms,
                "line_length": len(result.get("line") or ""),
                "control_keys": sorted((result.get("control") or {}).keys()),
            },
        )
        return result

    try:
        entry = await _rt._get_or_create_session(
            game_type, chat_session_id, lanlan_name,
            postgame_snapshot=postgame_snapshot if allow_postgame else None,
            prompt_locale=prompt_locale,
        )
    except Exception as e:
        _rt.logger.error("🎮 创建游戏 session 失败: %s", e)
        return {"error": f"创建 session 失败: {e}"}

    # Re-resolve canonical lanlan_name for state lookups.
    lanlan_name = str(entry.get("lanlan_name") or lanlan_name or "").strip()

    # Why: caller's ``finally`` (``_deliver_postgame_text_bubble``) needs
    # to reach this entry even if the awaits below raise
    # ``asyncio.CancelledError`` — which is ``BaseException``, not
    # ``Exception``, so it bypasses the structured error-result paths
    # that attach ``_postgame_entry``/``_postgame_cache_session_id``.
    # We populate a shared out-dict the caller pre-allocates so the
    # metadata is observable on every termination path (success,
    # exception, cancellation).
    if allow_postgame and postgame_meta_out is not None:
        postgame_meta_out["_postgame_entry"] = entry
        postgame_meta_out["_postgame_cache_session_id"] = chat_session_id

    # CR Major (PR #1127 r3182158697): when the post-lock route_inactive
    # short-circuit trips and our build won the race against a finalize
    # that ran during ``session.connect``, the freshly-registered entry
    # would otherwise survive until the 30-min idle sweep. We capture
    # the orphan inside the lock and close it AFTER releasing
    # ``entry['lock']`` — ``_close_and_remove_session`` re-acquires that
    # same lock, so closing through it under the lock would deadlock.
    orphan_session_to_close = None
    short_circuit_route_inactive = False
    async with entry['lock']:
        # B2: short-circuit if a finalize already kicked off (heartbeat
        # sweep, character switch, /route/end). Without this guard the
        # chat call below would still ``stream_text`` against an
        # already-closed ``OmniOfflineClient`` and append to a
        # ``pending_outputs`` / ``game_dialog_log`` slot whose archive
        # has already been written.
        if not allow_postgame:
            route_state = _rt._find_game_route_state_for_session(game_type, session_id, lanlan_name)
            if expected_route_state is not None and (
                route_state is not expected_route_state
                or (
                    expected_route_instance_id
                    and str((route_state or {}).get("_sdk_route_instance_id") or "")
                    != expected_route_instance_id
                )
            ):
                return {"line": "", "control": {}, "skipped": "route_superseded"}
            if isinstance(route_state, dict) and (
                route_state.get("_exit_flow_started")
                or route_state.get("game_route_active") is False
            ):
                _rt.logger.info(
                    "🎮 chat short-circuit: route exiting/inactive game=%s sid=%s lanlan=%s",
                    game_type, session_id, lanlan_name,
                )
                # Evict our entry IFF the cache still points at us. If
                # a peer creator already overwrote our slot, they own
                # the close.
                key = _rt._game_session_key(lanlan_name, game_type, chat_session_id)
                cached = _rt._game_sessions.get(key)
                if cached is entry:
                    _rt._game_sessions.pop(key, None)
                    create_lock = _rt._game_session_create_locks.get(key)
                    waiters = getattr(create_lock, "_waiters", None) if create_lock else None
                    if not waiters:
                        _rt._game_session_create_locks.pop(key, None)
                    orphan_session_to_close = entry.get('session')
                short_circuit_route_inactive = True

        if not short_circuit_route_inactive:
            # B1: bail if our entry has been popped from the cache (peer
            # creator overwrote us, or finalize closed the session while
            # we were waiting on entry['lock']). Continuing would call
            # ``stream_text`` on a closed client.
            current_entry = _rt._game_sessions.get(_rt._game_session_key(lanlan_name, game_type, chat_session_id))
            if current_entry is not entry:
                _rt.logger.info(
                    "🎮 chat short-circuit: entry no longer cached game=%s sid=%s lanlan=%s",
                    game_type, session_id, lanlan_name,
                )
                evicted_result: Dict[str, Any] = {"line": "", "control": {}, "skipped": "entry_evicted"}
                if allow_postgame:
                    evicted_result["_postgame_entry"] = entry
                    evicted_result["_postgame_cache_session_id"] = chat_session_id
                return evicted_result

            session = entry['session']
            reply_chunks = entry['reply_chunks']
            try:
                await _rt._refresh_game_session_instructions(
                    entry, game_type, chat_session_id, lanlan_name,
                    postgame_snapshot=postgame_snapshot if allow_postgame else None,
                    prompt_locale=prompt_locale,
                )
            except Exception as e:
                _rt.logger.error("🎮 更新游戏 session 指令失败: %s", e)
                err_result: Dict[str, Any] = {
                    "error": f"更新 session 指令失败: {e}",
                    "line": "",
                    "control": {},
                }
                if allow_postgame:
                    err_result["_postgame_entry"] = entry
                    err_result["_postgame_cache_session_id"] = chat_session_id
                return err_result

            if not allow_postgame:
                history_state = _rt._find_game_route_state_for_session(game_type, session_id, lanlan_name)
                _rt._reset_game_session_text_history_for_turn(entry, history_state)

            # Clear the previous reply.
            reply_chunks.clear()

            if game_type == "soccer" and isinstance(event, dict):
                route_state = _rt._find_game_route_state_for_session(game_type, session_id, lanlan_name)
                anger_pressure_cap = _rt._build_soccer_anger_pressure_cap(
                    event,
                    route_state,
                    lanlan_prompt=str(entry.get("lanlan_prompt") or ""),
                    language=_rt._entry_prompt_locale(entry),
                )
                if anger_pressure_cap:
                    event = dict(event)
                    event["angerPressureCap"] = anger_pressure_cap
            elif _rt._is_badminton_game_type(game_type) and isinstance(event, dict):
                route_state = _rt._find_game_route_state_for_session(game_type, session_id, lanlan_name)
                event_mode = _rt._normalize_badminton_mode(event.get("mode") or (route_state.get("mode") if isinstance(route_state, dict) else ""))
                if event_mode == "duel":
                    anger_pressure_cap = _rt._build_badminton_duel_anger_pressure_cap(
                        event,
                        route_state,
                        lanlan_prompt=str(entry.get("lanlan_prompt") or ""),
                        language=_rt._entry_prompt_locale(entry),
                    )
                    if anger_pressure_cap:
                        event = dict(event)
                        event["mode"] = "duel"
                        event["angerPressureCap"] = anger_pressure_cap

            # Format events as text for the LLM.
            import json as _json
            llm_visible_event = _rt._build_game_llm_visible_event(game_type, event)
            if isinstance(llm_visible_event, dict):
                event_payload = _json.dumps(llm_visible_event, ensure_ascii=False)
            else:
                event_payload = str(llm_visible_event)
            event_text = _rt.get_game_chat_event_user_prompt(_rt._entry_prompt_locale(entry)).format(event=event_payload)
            options, aim_current = {}, None
            if (not allow_postgame and game_type == "badminton" and isinstance(event, dict)
                    and event.get("kind") in ("long_aim", "very_long_aim")):
                from main_logic.role_runtime import settings

                if settings.enabled():
                    from main_logic.role_runtime.install_game import aim_options

                    match = _rt._find_game_route_state_for_session(game_type, session_id, lanlan_name)
                    options, aim_current = await aim_options(_rt.get_session_manager().get(lanlan_name), match, event)

            llm_started_at = _rt.time.perf_counter()
            try:
                await _rt.asyncio.wait_for(
                    session.stream_text(event_text, **options),
                    timeout=15.0,
                )
            except _rt.asyncio.TimeoutError:
                _rt.logger.warning("🎮 游戏 LLM 响应超时: game=%s sid=%s", game_type, session_id)
                _rt._append_game_session_debug_log(
                    game_type,
                    session_id,
                    lanlan_name=lanlan_name,
                    level="warning",
                    category="llm",
                    event="game_chat_timeout",
                    message="小游戏主 LLM 响应超时，返回空台词",
                    details={"timeout_seconds": 15.0},
                )
                err_result: Dict[str, Any] = {"error": "LLM 响应超时", "line": "", "control": {}}
                if allow_postgame:
                    err_result["_postgame_entry"] = entry
                    err_result["_postgame_cache_session_id"] = chat_session_id
                return err_result
            except Exception as e:
                _rt.logger.error("🎮 游戏 LLM 调用失败: %s", e)
                _rt._append_game_session_debug_log(
                    game_type,
                    session_id,
                    lanlan_name=lanlan_name,
                    level="error",
                    category="llm",
                    event="game_chat_exception",
                    message="小游戏主 LLM 调用失败",
                    details={"error_type": type(e).__name__, "error": str(e)},
                )
                err_result = {"error": f"LLM 调用失败: {e}", "line": "", "control": {}}
                if allow_postgame:
                    err_result["_postgame_entry"] = entry
                    err_result["_postgame_cache_session_id"] = chat_session_id
                return err_result

            llm_elapsed_ms = int((_rt.time.perf_counter() - llm_started_at) * 1000)
            if not allow_postgame:
                post_state = _rt._find_game_route_state_for_session(
                    game_type,
                    session_id,
                    lanlan_name,
                )
                if expected_route_state is not None and (
                    post_state is not expected_route_state
                    or (
                        expected_route_instance_id
                        and str(
                            (post_state or {}).get("_sdk_route_instance_id") or ""
                        )
                        != expected_route_instance_id
                    )
                ):
                    reply_chunks.clear()
                    return {
                        "line": "",
                        "control": {},
                        "skipped": "route_superseded",
                    }
                if isinstance(post_state, dict) and (
                    post_state.get("_exit_flow_started")
                    or post_state.get("game_route_active") is False
                ):
                    reply_chunks.clear()
                    return {
                        "line": "",
                        "control": {},
                        "skipped": "route_inactive",
                    }
                if aim_current is not None and not aim_current():
                    reply_chunks.clear()
                    return {"line": "", "control": {}, "skipped": "aim_superseded", "suppress_fallback": True}
            full_reply = ''.join(reply_chunks)

    if short_circuit_route_inactive:
        # Close the orphan session OUTSIDE entry['lock'] to avoid
        # deadlocking against any future caller that takes the same
        # lock. ``orphan_session_to_close`` is None when a peer beat us
        # to the eviction.
        if orphan_session_to_close is not None:
            try:
                await orphan_session_to_close.close()
            except Exception as e:
                _rt.logger.debug(
                    "🎮 关闭短路 game session 失败: game=%s sid=%s err=%s",
                    game_type, session_id, e, exc_info=True,
                )
        return {"line": "", "control": {}, "skipped": "route_inactive"}

    result = _rt._parse_control_instructions(full_reply, game_type=game_type)
    if game_type == "soccer" and isinstance(event, dict):
        result = _rt._apply_soccer_anger_pressure_cap(result, event)
    elif _rt._is_badminton_game_type(game_type) and isinstance(event, dict) and _rt._normalize_badminton_mode(event.get("mode")) == "duel":
        result = _rt._apply_badminton_anger_pressure_cap(result, event)
    if isinstance(event, dict) and event.get('balanceHint'):
        result['balance_hint'] = event['balanceHint']
    total_elapsed_ms = int((_rt.time.perf_counter() - request_started_at) * 1000)
    result['metrics'] = {
        'llm_ms': llm_elapsed_ms,
        'total_ms': total_elapsed_ms,
    }
    result['llm_source'] = dict(entry.get('source') or {})
    if allow_postgame:
        # Why: postgame teardown owns the lifecycle of the entry it used.
        # Hand the caller the exact entry object (identity-gated close)
        # AND the private cache key it lives under so the bubble's
        # ``finally`` evicts the correct slot — a fresh ``/route/start``
        # cannot collide with this private slot.
        result['_postgame_entry'] = entry
        result['_postgame_cache_session_id'] = chat_session_id
    event_kind = event.get("kind") if isinstance(event, dict) else ""
    _rt.logger.info(
        "🎮 [%s:%s] LLM耗时=%sms 后端总耗时=%sms 事件类型=%s 事件长度=%d 台词长度=%d",
        game_type,
        session_id,
        llm_elapsed_ms,
        total_elapsed_ms,
        event_kind or "-",
        len(event_text),
        len(str(result.get("line") or "")),
    )
    _rt._append_game_session_debug_log(
        game_type,
        session_id,
        lanlan_name=lanlan_name,
        category="llm",
        event="game_chat_completed",
        message="小游戏主 LLM 返回完成",
        details={
            "llm_ms": llm_elapsed_ms,
            "total_ms": total_elapsed_ms,
            "line_length": len(result.get("line") or ""),
            "control_keys": sorted((result.get("control") or {}).keys()) if isinstance(result.get("control"), dict) else [],
            "kind": event.get("kind") if isinstance(event, dict) else "",
            "round": event.get("round") if isinstance(event, dict) else None,
        },
    )
    return result


_PASSIVE_GUARD_ACTIONS = {
    "observe_more",
    "cancel_candidate",
    "send_rescue_hint",
    "prepare_exit_prompt",
}
_PASSIVE_GUARD_EXIT_TYPES = {"none", "surrender", "rest"}


def _passive_guard_stage_number(stage: Any) -> int:
    try:
        return int(stage)
    except Exception:
        return 0


def _normalize_passive_guard_result(value: Any, *, stage: Any, prompt_type: str) -> Dict[str, Any]:
    from . import runtime as _rt
    if not isinstance(value, dict):
        value = {}
    stage_num = _rt._passive_guard_stage_number(stage)
    prompt_type = prompt_type if prompt_type in {"surrender", "rest"} else "surrender"

    action = str(value.get("recommendedAction") or "").strip()
    if action not in _rt._PASSIVE_GUARD_ACTIONS:
        action = "observe_more"

    exit_type = str(value.get("exitPromptType") or "").strip()
    if exit_type not in _rt._PASSIVE_GUARD_EXIT_TYPES:
        exit_type = "none"

    classification = _rt._normalize_short_text(value.get("classification"), max_chars=40) or "inconclusive"
    if str(stage) in {"user_soothing", "user_recovery"} and classification in {"soothed", "recovered"}:
        action = "cancel_candidate"
        exit_type = "none"

    if action == "prepare_exit_prompt":
        if stage_num < 8:
            action = "observe_more"
            exit_type = "none"
        elif prompt_type == "rest":
            exit_type = "rest"
        else:
            exit_type = "surrender"
    else:
        exit_type = "none"

    try:
        confidence = float(value.get("confidence", 0.0))
    except Exception:
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))

    evidence = value.get("evidenceTags")
    if not isinstance(evidence, list):
        evidence = []
    evidence_tags = [
        _rt._normalize_short_text(item, max_chars=40)
        for item in evidence[:8]
    ]
    evidence_tags = [item for item in evidence_tags if item]

    return {
        "ok": True,
        "classification": classification,
        "confidence": confidence,
        "recommendedAction": action,
        "exitPromptType": exit_type,
        "evidenceTags": evidence_tags,
        "counterAction": _rt._normalize_short_text(value.get("counterAction"), max_chars=80),
        "reasonForDebug": _rt._normalize_short_text(value.get("reasonForDebug"), max_chars=160),
    }


async def _run_soccer_passive_guard_ai(data: Dict[str, Any], lanlan_name: str) -> Dict[str, Any]:
    from . import runtime as _rt
    route_state = _rt._find_game_route_state_for_session("soccer", str(data.get("session_id") or ""), lanlan_name)
    char_info = _rt._get_game_route_recognition_llm_info(lanlan_name)
    # Full locale code: short codes collapse zh-TW to zh, making the soccer Traditional Chinese template unreachable
    # (#2500 step 2). _resolve_game_prompt_locale is the full-code twin of
    # _absorb_request_language's priority chain: explicit request > explicit manager preference > render-only
    # request language > nonexplicit mgr.user_language > global cache. Only explicit request language
    # is written back to mgr.user_language.
    language = _rt._resolve_game_prompt_locale(lanlan_name, data) or char_info.get("user_language_full")
    stage = data.get("stage")
    prompt_type = str(data.get("promptType") or "surrender").strip()

    context_payload = _rt._build_game_context_prompt_payload(route_state)
    recent_dialogues = []
    if isinstance(route_state, dict):
        recent_dialogues = _rt._game_context_recent_dialogues(route_state, keep_count=15)

    payload = {
        "staticRules": {
            "schemaVersion": 1,
            "stageLessThan8CannotOpenPrompt": True,
            "ordinaryExitType": "surrender",
            "withdrawnExitType": "rest",
            "teachingNeverUsesPrompt": True,
        },
        "preGameContext": data.get("preGameContext") or (route_state or {}).get("preGameContext"),
        "contextSummaryAndSignals": context_payload,
        "recentDialogues": recent_dialogues,
        "currentState": data.get("currentState"),
        "passiveGuardState": data.get("passiveGuardState"),
        "stage": stage,
        "trigger": data.get("trigger"),
        "promptType": prompt_type,
    }
    if data.get("userSpeech"):
        # Only the sidecar sees this input; logs below intentionally do not print it.
        payload["userSpeech"] = _rt._normalize_short_text(data.get("userSpeech"), max_chars=240)

    # A decision model (or a rehost on a chat model with token probabilities)
    # first, by vendor; any miss falls back to the chat prompt below.
    from .passive_guard_decision import decide_passive_guard

    decision_started = _rt.time.monotonic()
    try:
        decided = await decide_passive_guard(data, route_state, chat_config=char_info, language=language)
    except Exception as exc:
        _rt.logger.info("🎮 PassiveGuard decision skipped: %s", type(exc).__name__)
        decided = None
    if decided is not None:
        normalized = _rt._normalize_passive_guard_result(decided, stage=stage, prompt_type=prompt_type)
        _rt.logger.info(
            "🎮 PassiveGuard 判定(决策): stage=%s prompt_type=%s action=%s exit=%s classification=%s",
            stage,
            prompt_type,
            normalized["recommendedAction"],
            normalized["exitPromptType"],
            normalized["classification"],
        )
        return normalized

    prompt_payload = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    from utils.file_utils import robust_json_loads
    from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
    from utils.token_tracker import set_call_type

    set_call_type("game_passive_guard")
    llm = await create_chat_llm_async(
        char_info["model"],
        char_info["base_url"],
        char_info["api_key"],
        provider_type=char_info.get("provider_type"),
        api_protocol=char_info.get("api_protocol"),
        max_completion_tokens=500,
        timeout=6,
    )
    async with llm:
        result = await _rt.asyncio.wait_for(
            llm.ainvoke([  # noqa: LLM_INPUT_BUDGET  # Soccer passive-guard input is bounded by compact context, capped recent dialogues, and short user speech.
                SystemMessage(content=_rt.get_soccer_passive_guard_system_prompt(language)),
                HumanMessage(content=_rt.get_soccer_passive_guard_user_prompt(language).format(payload=prompt_payload)),
            ]),
            # What is left of the time the chat alone had: a decision question
            # that missed must not make the whole answer later than before.
            timeout=max(1.0, 6.5 - (_rt.time.monotonic() - decision_started)),
        )

    raw = _rt._strip_json_fence(str(result.content or ""))
    parsed = robust_json_loads(raw)
    normalized = _rt._normalize_passive_guard_result(parsed, stage=stage, prompt_type=prompt_type)
    _rt.logger.info(
        "🎮 PassiveGuard 判定: stage=%s prompt_type=%s action=%s exit=%s classification=%s",
        stage,
        prompt_type,
        normalized["recommendedAction"],
        normalized["exitPromptType"],
        normalized["classification"],
    )
    return normalized


# ── Route endpoints ──────────────────────────────────────────────────

def _record_game_chat_result(
    state: dict | None,
    session_id: str,
    event: Any,
    result: Dict[str, Any],
) -> Dict[str, Any]:
    from . import runtime as _rt
    if not (
        state
        and state.get("session_id") == session_id
        and isinstance(event, dict)
        and not result.get("error")
        and not result.get("skipped")
    ):
        return result
    current_state = event.get("currentState")
    if isinstance(current_state, dict):
        state["last_state"] = current_state
    client_timeout_ms = event.get("client_timeout_ms")
    try:
        client_timeout_ms = int(float(client_timeout_ms))
    except (TypeError, ValueError):
        client_timeout_ms = 0
    metrics = result.get("metrics") if isinstance(result, dict) else {}
    try:
        total_ms = int(float(metrics.get("total_ms"))) if isinstance(metrics, dict) else 0
    except (TypeError, ValueError):
        total_ms = 0
    if client_timeout_ms > 0 and total_ms >= client_timeout_ms:
        result["skipped_memory"] = "client_timeout"
    else:
        _rt._append_game_dialog(state, {
            "type": "game_event",
            "kind": event.get("kind"),
            "text": event.get("textRaw") or event.get("label") or "",
            "result_line": result.get("line", ""),
            "control": result.get("control", {}),
        })
    return result


async def _run_author_managed_game_chat_request(
    game_type: str,
    data: dict,
    *,
    session_id: str,
    event: Any,
    author_prompt: Dict[str, Any],
) -> Dict[str, Any]:
    """Run the public SDK prompt path before any legacy game event adapters."""
    from . import runtime as _rt
    route_data = dict(data)
    route_data["session_id"] = session_id
    lanlan_name, authoritative_session_id, state, route_error = (
        _rt._sdk_active_route_from_payload(game_type, route_data)
    )
    if route_error is not None:
        return {
            **route_error,
            "skipped": "route_inactive",
            "handled": False,
            "line": "",
            "control": {},
            "lanlan_name": lanlan_name,
            "method": "game_chat",
        }
    if state is not None:
        _rt._update_game_memory_enabled_from_payload(state, route_data, game_type=game_type)
        if isinstance(event, dict):
            _rt._update_game_memory_enabled_from_payload(state, event, game_type=game_type)
            event = _rt._attach_game_memory_flag_to_event(event, state, game_type=game_type)
    _rt._absorb_request_language(route_data, lanlan_name)
    if state is not None:
        _rt._update_game_route_language_from_payload(state, route_data)
    prompt_locale = _rt._resolve_game_prompt_locale(lanlan_name, data=route_data)
    if isinstance(event, dict) and lanlan_name:
        event = dict(event)
        event.setdefault("lanlan_name", lanlan_name)
    result = await _rt._run_game_chat(
        game_type,
        authoritative_session_id,
        event,
        prompt_locale=prompt_locale,
        lanlan_name=lanlan_name,
        author_prompt=author_prompt,
        expected_route_state=state,
        expected_route_instance_id=str(
            (state or {}).get("_sdk_route_instance_id") or ""
        ),
    )
    return _rt._record_game_chat_result(state, authoritative_session_id, event, result)
