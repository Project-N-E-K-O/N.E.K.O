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

"""Framework-free Drawing Guess SVG repair/sanitization, drawing plans, and memory summaries.

Sunk out of ``main_routers/game_router/_drawing_guess_svg.py`` and
``main_routers/game_router/drawing_guess.py`` (Slice 2). Owns SVG XML repair,
strict SVG allowlist sanitization, structured drawing-plan validation and SVG
rendering, Drawing Guess chat/public-context builders, and consent-gated memory
summary formatting/persistence without web or upper-layer imports.
"""

from __future__ import annotations

from html.parser import HTMLParser
import json
import logging
import math
import re
from typing import Any, Callable, Iterable
from urllib.parse import quote
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr

from config.prompts.prompts_drawing_guess import (
    get_drawing_guess_event_roles,
    get_drawing_guess_scene_premise,
)
from utils.file_utils import robust_json_loads
from utils.game_route_state import (
    _get_active_game_route_state,
    _get_route_lock,
    game_route_identity_mismatch_reason,
)
from utils.logger_config import get_module_logger

from .drawing_guess_words import (
    DrawingGuessWord,
    _WORD_BY_ID,
    _normalize_guess_text,
    _normalize_locale,
    _sdk_bound_drawing_guess_session_is_current,
    _word_aliases,
    _word_public,
)

logger = get_module_logger(__name__, "Game")

MODEL_SVG_MAX_BYTES = 96_000
MODEL_SVG_MAX_ELEMENTS = 320
MODEL_SVG_MAX_DEPTH = 8
MODEL_SVG_MAX_PATHS = 160
MODEL_SVG_MAX_ATTR_LENGTH = 6_000
MODEL_SVG_MAX_CAPTION_CHARS = 300
GAME_CHAT_MAX_HISTORY_ITEMS = 16
GAME_CHAT_MAX_TEXT_CHARS = 260
MEMORY_SUMMARY_MAX_CHARS = 260
MEMORY_SUMMARY_TIMEOUT_SECONDS = 8.0
VISION_GUESS_MAX_DATA_URL_CHARS = 1_800_000
DRAWING_PLAN_VERSION = 1
DRAWING_PLAN_WIDTH = 800
DRAWING_PLAN_HEIGHT = 600
DRAWING_PLAN_MAX_BYTES = 64_000
DRAWING_PLAN_MAX_ELEMENTS = 240
DRAWING_PLAN_MAX_POINTS_PER_ELEMENT = 256
DRAWING_PLAN_MAX_TOTAL_POINTS = 4_096
DRAWING_PLAN_MAX_PATH_CHARS = 6_000
DRAWING_PLAN_MAX_PATH_COMMANDS = 512
DRAWING_PLAN_MAX_STROKE_WIDTH = 32.0

_DRAWING_PLAN_ELEMENT_TYPES = {
    "line",
    "polyline",
    "polygon",
    "rect",
    "circle",
    "ellipse",
    "path",
}
_DRAWING_PLAN_TOP_LEVEL_KEYS = frozenset(
    {
        "version",
        "width",
        "height",
        "background",
        "elements",
    }
)
_DRAWING_PLAN_COMMON_KEYS = {
    "type",
    "stroke",
    "fill",
    "stroke_width",
    "line_cap",
    "line_join",
    "opacity",
}
_DRAWING_PLAN_STYLE_ALIASES = {
    "stroke-width": "stroke_width",
    "strokeWidth": "stroke_width",
    "stroke-linecap": "line_cap",
    "strokeLinecap": "line_cap",
    "lineCap": "line_cap",
    "stroke-linejoin": "line_join",
    "strokeLinejoin": "line_join",
    "lineJoin": "line_join",
}
_DRAWING_PLAN_GEOMETRY_KEYS = {
    "line": {"x1", "y1", "x2", "y2"},
    "polyline": {"points"},
    "polygon": {"points"},
    "rect": {"x", "y", "width", "height", "rx", "ry"},
    "circle": {"cx", "cy", "r"},
    "ellipse": {"cx", "cy", "rx", "ry"},
    "path": {"d"},
}
_DRAWING_PLAN_SAFE_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_DRAWING_PLAN_SAFE_PATH_RE = re.compile(r"^[MLHVCSQTAZ0-9,.\-+\s]+$")
_DRAWING_PLAN_PATH_TOKEN_RE = re.compile(r"[MLHVCSQTAZ]|[-+]?(?:\d+(?:\.\d+)?|\.\d+)")
_DRAWING_PLAN_PATH_ARITY = {
    "M": 2,
    "L": 2,
    "H": 1,
    "V": 1,
    "C": 6,
    "S": 4,
    "Q": 4,
    "T": 2,
    "A": 7,
    "Z": 0,
}

_SVG_ALLOWED_TAGS = {
    "svg",
    "g",
    "path",
    "line",
    "polyline",
    "polygon",
    "rect",
    "circle",
    "ellipse",
}
_SVG_DRAWING_TAGS = _SVG_ALLOWED_TAGS - {"svg", "g"}
_SVG_REPAIR_LEAF_TAGS = _SVG_DRAWING_TAGS
_SVG_COMMON_ATTRS = {
    "fill",
    "stroke",
    "stroke-width",
    "stroke-linecap",
    "stroke-linejoin",
    "stroke-opacity",
    "fill-opacity",
    "opacity",
    "transform",
}
_SVG_ALLOWED_ATTRS = {
    "svg": {"viewBox", "role", "aria-hidden"},
    "g": _SVG_COMMON_ATTRS,
    "path": _SVG_COMMON_ATTRS | {"d"},
    "line": _SVG_COMMON_ATTRS | {"x1", "y1", "x2", "y2"},
    "polyline": _SVG_COMMON_ATTRS | {"points"},
    "polygon": _SVG_COMMON_ATTRS | {"points"},
    "rect": _SVG_COMMON_ATTRS | {"x", "y", "width", "height", "rx", "ry"},
    "circle": _SVG_COMMON_ATTRS | {"cx", "cy", "r"},
    "ellipse": _SVG_COMMON_ATTRS | {"cx", "cy", "rx", "ry"},
}
_SVG_NUMERIC_ATTRS = {
    "x",
    "y",
    "x1",
    "y1",
    "x2",
    "y2",
    "cx",
    "cy",
    "r",
    "rx",
    "ry",
    "width",
    "height",
    "stroke-width",
    "opacity",
    "stroke-opacity",
    "fill-opacity",
}
_SVG_SAFE_NUMBER_RE = re.compile(r"^-?(?:\d+(?:\.\d+)?|\.\d+)(?:%|px)?$")
_SVG_SAFE_VIEWBOX_RE = re.compile(
    r"^\s*-?(?:\d+(?:\.\d+)?|\.\d+)(?:\s+|-?,)\s*-?(?:\d+(?:\.\d+)?|\.\d+)"
    r"(?:\s+|-?,)\s*(?:\d+(?:\.\d+)?|\.\d+)(?:\s+|-?,)\s*(?:\d+(?:\.\d+)?|\.\d+)\s*$"
)
_SVG_SAFE_PATH_RE = re.compile(r"^[MmZzLlHhVvCcSsQqTtAa0-9,.\-+\s]+$")
_SVG_SAFE_POINTS_RE = re.compile(r"^[0-9,.\-+\s]+$")
_SVG_SAFE_TRANSFORM_RE = re.compile(r"^[A-Za-z0-9(),.\-+\s]+$")
_SVG_SAFE_RGB_RE = re.compile(
    r"^(?:rgb|rgba|hsl|hsla)\([0-9%,.\s+-]+\)$", re.IGNORECASE
)
_SVG_SAFE_COLOR_WORD_RE = re.compile(r"^[a-zA-Z]+$")
_SVG_SAFE_HEX_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")
_SVG_REPAIR_DROP_TAGS = {
    "clippath",
    "defs",
    "desc",
    "filter",
    "image",
    "lineargradient",
    "mask",
    "metadata",
    "pattern",
    "radialgradient",
    "style",
    "symbol",
    "title",
    "use",
}


def _wrap_svg(inner: str) -> str:
    """Wrap SVG drawing primitives inside the canonical 240x180 fallback canvas."""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 180" '
        'role="img" aria-hidden="true">'
        '<rect width="240" height="180" rx="18" fill="#fffdfa"/>'
        f"{inner}"
        "</svg>"
    )


def _strip_json_fence(text: str) -> str:
    """Remove an outer markdown code fence around JSON/SVG output if present."""
    value = str(text or "").strip()
    if not value.startswith("```"):
        return value
    match = re.match(r"^```[a-zA-Z0-9_-]*\s*(.+?)\s*```\s*$", value, flags=re.S)
    return match.group(1).strip() if match else value


def _truncate_text(value: Any, limit: int) -> str:
    """Normalize line endings and truncate ``value`` to ``limit`` characters."""
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) <= limit:
        return text
    return f"{text[: max(0, limit - 1)]}…"


def _normalize_memory_consent(value: Any) -> str:
    """Normalize Drawing Guess memory consent to ``summary`` or ``none``."""
    return "summary" if str(value or "").strip().lower() == "summary" else "none"


def _drawing_guess_round_memory_consent(
    data: dict[str, Any],
    *,
    sdk_route_instance_id: str,
    get_active_route_state_fn: Callable[[str, str], Any] = _get_active_game_route_state,
    mismatch_reason_fn: Callable[..., str | None] = game_route_identity_mismatch_reason,
) -> str:
    """Resolve legacy consent or the SDK host-owned memory policy."""
    if sdk_route_instance_id:
        character_name = str(data.get("lanlan_name") or "").strip()
        session_id = str(data.get("session_id") or "").strip()
        route_state = (
            get_active_route_state_fn(character_name, "drawing_guess")
            if character_name
            else None
        )
        route_matches = isinstance(route_state, dict) and not mismatch_reason_fn(
            expected_session_id=route_state.get("session_id"),
            expected_sdk_route_instance_id=route_state.get("_sdk_route_instance_id"),
            actual_session_id=session_id,
            actual_sdk_route_instance_id=sdk_route_instance_id,
        )
        memory_enabled = (
            route_matches
            and route_state.get("game_memory_enabled") is True
            and data.get("game_memory_enabled") is True
        )
        return "summary" if memory_enabled else "none"
    return _normalize_memory_consent(data.get("memory_consent"))


def _sanitize_memory_summary_text(
    value: Any, *, max_chars: int = MEMORY_SUMMARY_MAX_CHARS
) -> str:
    """Strip inline images, SVG markup, and HTML tags from a memory summary line."""
    text = str(value or "")
    text = re.sub(
        r"data:image/[^,\s]+;base64,[A-Za-z0-9+/=_-]+",
        "[image omitted]",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"<svg\b[\s\S]*?</svg>", "[drawing omitted]", text, flags=re.IGNORECASE
    )
    text = re.sub(r"<[^>]{0,200}>", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return _truncate_text(text, max_chars)


def _drawing_guess_memory_label(word: DrawingGuessWord | None, locale: str) -> str:
    """Return the localized word label for a memory summary entry."""
    if word is None:
        return ""
    return _word_public(word, locale)["label"]


def _build_drawing_guess_memory_summary(
    *,
    session: dict[str, Any],
    locale: str,
    character_name: str,
    correct: bool,
    answer: DrawingGuessWord,
    guessed_word: DrawingGuessWord | None,
    attempts: int,
) -> str:
    """Render a compact localized round summary sentence for recent memory."""
    normalized_locale = _normalize_locale(locale)
    display_name = str(character_name or session.get("lanlan_name") or "").strip()
    if not display_name:
        display_name = {
            "zh-CN": "当前角色",
            "zh-TW": "目前角色",
            "ja": "キャラクター",
            "ko": "캐릭터",
            "ru": "персонажем",
            "pt": "a personagem",
            "es": "el personaje",
        }.get(normalized_locale, "the character")

    ai_word = _WORD_BY_ID.get(str(session.get("ai_word_id") or ""))
    ai_label = _drawing_guess_memory_label(ai_word, normalized_locale)
    user_label = _drawing_guess_memory_label(answer, normalized_locale)
    guessed_label = _drawing_guess_memory_label(guessed_word, normalized_locale)
    user_guessed_ai = bool(int(session.get("user_score") or 0))
    character_guessed_user = bool(correct or int(session.get("ai_score") or 0))
    attempts_count = max(0, int(attempts or session.get("ai_guess_attempts") or 0))

    if normalized_locale == "zh-CN":
        ai_part = (
            f"{display_name}画的是「{ai_label}」，我{'猜中了' if user_guessed_ai else '没有猜中'}"
            if ai_label
            else f"{display_name}先画了一题，我{'猜中了' if user_guessed_ai else '没有猜中'}"
        )
        user_part = (
            f"我画的是「{user_label}」，{display_name}"
            f"{'猜中了' if character_guessed_user else '没有猜中'}"
        )
        if guessed_label and not character_guessed_user:
            user_part += f"，最后猜成了「{guessed_label}」"
        if attempts_count:
            user_part += f"，一共猜了 {attempts_count} 次"
        return _sanitize_memory_summary_text(
            f"我和{display_name}玩了一局你画我猜：{ai_part}；{user_part}。"
        )

    if normalized_locale == "zh-TW":
        ai_part = (
            f"{display_name}畫的是「{ai_label}」，我{'猜中了' if user_guessed_ai else '沒有猜中'}"
            if ai_label
            else f"{display_name}先畫了一題，我{'猜中了' if user_guessed_ai else '沒有猜中'}"
        )
        user_part = (
            f"我畫的是「{user_label}」，{display_name}"
            f"{'猜中了' if character_guessed_user else '沒有猜中'}"
        )
        if guessed_label and not character_guessed_user:
            user_part += f"，最後猜成了「{guessed_label}」"
        if attempts_count:
            user_part += f"，一共猜了 {attempts_count} 次"
        return _sanitize_memory_summary_text(
            f"我和{display_name}玩了一局你畫我猜：{ai_part}；{user_part}。"
        )

    if normalized_locale == "ja":
        ai_part = (
            f"{display_name}が描いたのは「{ai_label}」で、私は{'当てた' if user_guessed_ai else '当てられなかった'}"
            if ai_label
            else f"{display_name}が先に描き、私は{'当てた' if user_guessed_ai else '当てられなかった'}"
        )
        user_part = (
            f"私が描いたのは「{user_label}」で、{display_name}は"
            f"{'当てた' if character_guessed_user else '当てられなかった'}"
        )
        if guessed_label and not character_guessed_user:
            user_part += f"（最後の予想は「{guessed_label}」）"
        if attempts_count:
            user_part += f"。予想は合計 {attempts_count} 回"
        return _sanitize_memory_summary_text(
            f"{display_name}とお絵描き当てゲームを1ラウンド遊んだ：{ai_part}；{user_part}。"
        )

    if normalized_locale == "ko":
        ai_part = (
            f"{display_name}이(가) 그린 것은 ‘{ai_label}’였고 나는 "
            f"{'맞혔다' if user_guessed_ai else '맞히지 못했다'}"
            if ai_label
            else f"{display_name}이(가) 먼저 그렸고 나는 {'맞혔다' if user_guessed_ai else '맞히지 못했다'}"
        )
        user_part = (
            f"내가 그린 것은 ‘{user_label}’였고 {display_name}은(는) "
            f"{'맞혔다' if character_guessed_user else '맞히지 못했다'}"
        )
        if guessed_label and not character_guessed_user:
            user_part += f"(마지막 추측은 ‘{guessed_label}’)"
        if attempts_count:
            user_part += f". 총 {attempts_count}번 추측했다"
        return _sanitize_memory_summary_text(
            f"{display_name}과(와) 그림 맞히기 한 라운드를 했다: {ai_part}; {user_part}."
        )

    if normalized_locale == "ru":
        ai_part = (
            f"{display_name} нарисовал(а) «{ai_label}», и я "
            f"{'угадал(а)' if user_guessed_ai else 'не угадал(а)'}"
            if ai_label
            else f"{display_name} рисовал(а) первым(ой), и я "
            f"{'угадал(а)' if user_guessed_ai else 'не угадал(а)'}"
        )
        user_part = (
            f"я нарисовал(а) «{user_label}», и {display_name} "
            f"{'угадал(а)' if character_guessed_user else 'не угадал(а)'}"
        )
        if guessed_label and not character_guessed_user:
            user_part += f", последним вариантом был «{guessed_label}»"
        if attempts_count:
            user_part += f", всего попыток: {attempts_count}"
        return _sanitize_memory_summary_text(
            f"Мы сыграли с {display_name} один раунд в рисование и угадывание: {ai_part}; {user_part}."
        )

    if normalized_locale in {"pt", "es"}:
        if normalized_locale == "pt":
            ai_part = (
                f'{display_name} desenhou "{ai_label}" e eu '
                f"{'acertei' if user_guessed_ai else 'não acertei'}"
                if ai_label
                else f"{display_name} desenhou primeiro e eu "
                f"{'acertei' if user_guessed_ai else 'não acertei'}"
            )
            user_part = (
                f'eu desenhei "{user_label}" e {display_name} '
                f"{'acertou' if character_guessed_user else 'não acertou'}"
            )
            if guessed_label and not character_guessed_user:
                user_part += f', depois de chutar "{guessed_label}" por último'
            if attempts_count:
                user_part += f", em {attempts_count} tentativa{'s' if attempts_count != 1 else ''}"
            return _sanitize_memory_summary_text(
                f"Joguei uma rodada de desenho e adivinhação com {display_name}: {ai_part}; {user_part}."
            )

        ai_part = (
            f'{display_name} dibujó "{ai_label}" y yo '
            f"{'lo adiviné' if user_guessed_ai else 'no lo adiviné'}"
            if ai_label
            else f"{display_name} dibujó primero y yo "
            f"{'lo adiviné' if user_guessed_ai else 'no lo adiviné'}"
        )
        user_part = (
            f'yo dibujé "{user_label}" y {display_name} '
            f"{'lo adivinó' if character_guessed_user else 'no lo adivinó'}"
        )
        if guessed_label and not character_guessed_user:
            user_part += f', después de decir "{guessed_label}" al final'
        if attempts_count:
            user_part += (
                f", en {attempts_count} intento{'s' if attempts_count != 1 else ''}"
            )
        return _sanitize_memory_summary_text(
            f"Jugué una ronda de dibujar y adivinar con {display_name}: {ai_part}; {user_part}."
        )

    ai_part = (
        f'{display_name} drew "{ai_label}" and I {"guessed" if user_guessed_ai else "missed"} it'
        if ai_label
        else f"{display_name} drew first and I {'guessed' if user_guessed_ai else 'missed'} it"
    )
    user_part = (
        f'I drew "{user_label}" and {display_name} '
        f"{'guessed' if character_guessed_user else 'missed'} it"
    )
    if guessed_label and not character_guessed_user:
        user_part += f' after guessing "{guessed_label}"'
    if attempts_count:
        user_part += f" in {attempts_count} attempt{'s' if attempts_count != 1 else ''}"
    return _sanitize_memory_summary_text(
        f"I played a drawing guess round with {display_name}: {ai_part}; {user_part}."
    )


async def _post_drawing_guess_memory_summary(
    character_name: str,
    summary: str,
    *,
    timeout_seconds: float = MEMORY_SUMMARY_TIMEOUT_SECONDS,
    http_client_getter: Callable[[], Any] | None = None,
    memory_server_port: int | None = None,
) -> dict[str, Any]:
    """POST a sanitized Drawing Guess round summary to the memory server cache."""
    safe_character_name = str(character_name or "").strip()
    safe_summary = _sanitize_memory_summary_text(summary)
    if not safe_character_name or not safe_summary:
        return {"status": "skipped", "reason": "missing_lanlan_or_summary"}

    if memory_server_port is None:
        from config import MEMORY_SERVER_PORT

        port = MEMORY_SERVER_PORT
    else:
        port = memory_server_port
    if http_client_getter is None:
        from utils.internal_http_client import get_internal_http_client

        client = get_internal_http_client()
    else:
        client = http_client_getter()

    messages = [{"type": "human", "data": {"content": safe_summary}}]
    response = await client.post(
        f"http://127.0.0.1:{port}/cache/{quote(safe_character_name, safe='')}",
        json={"input_history": json.dumps(messages, ensure_ascii=False)},
        timeout=timeout_seconds,
    )
    data = response.json() if response.content else {}
    if not response.is_success or (
        isinstance(data, dict) and data.get("status") == "error"
    ):
        return {
            "status": "failed",
            "reason": "memory_server_error",
            "status_code": response.status_code,
        }
    return {
        "status": "written",
        "source": "memory_server_cache",
        "count": data.get("count") if isinstance(data, dict) else None,
    }


async def _maybe_write_drawing_guess_memory_summary(
    *,
    session: dict[str, Any],
    locale: str,
    character_name: str,
    correct: bool,
    answer: DrawingGuessWord,
    guessed_word: DrawingGuessWord | None,
    attempts: int,
    is_current_fn: Callable[
        [dict[str, Any]], bool
    ] = _sdk_bound_drawing_guess_session_is_current,
    build_summary_fn: Callable[..., str] = _build_drawing_guess_memory_summary,
    post_summary_fn: Callable[[str, str], Any] = _post_drawing_guess_memory_summary,
    get_route_lock_fn: Callable[[str, str], Any] = _get_route_lock,
    get_active_route_state_fn: Callable[[str, str], Any] = _get_active_game_route_state,
    log: logging.Logger | None = None,
) -> dict[str, Any]:
    """Conditionally persist a consent-gated Drawing Guess summary once per round."""
    active_log = log or logger
    if not is_current_fn(session):
        return {"status": "skipped", "reason": "stale_route_instance"}
    cached_result = session.get("memory_summary_result")
    if isinstance(cached_result, dict):
        return dict(cached_result)

    if _normalize_memory_consent(session.get("memory_consent")) != "summary":
        result = {"status": "skipped", "reason": "memory_consent_none"}
        session["memory_summary_result"] = result
        return result

    summary = build_summary_fn(
        session=session,
        locale=locale,
        character_name=character_name,
        correct=correct,
        answer=answer,
        guessed_word=guessed_word,
        attempts=attempts,
    )
    if not summary:
        result = {"status": "skipped", "reason": "empty_summary"}
        session["memory_summary_result"] = result
        return result

    async def _write_summary() -> dict[str, Any]:
        try:
            return await post_summary_fn(
                character_name or str(session.get("lanlan_name") or ""),
                summary,
            )
        except Exception as exc:
            active_log.info(
                "drawing_guess memory summary unavailable: lanlan=%s session=%s err=%s",
                character_name,
                session.get("session_id") or "",
                type(exc).__name__,
            )
            return {"status": "failed", "reason": "memory_server_unavailable"}

    generation = str(session.get("_sdk_route_instance_id") or "").strip()
    if generation:
        route_character = str(session.get("lanlan_name") or character_name or "")
        async with get_route_lock_fn(route_character, "drawing_guess"):
            if not is_current_fn(session):
                return {"status": "skipped", "reason": "stale_route_instance"}
            route_state = get_active_route_state_fn(route_character, "drawing_guess")
            if (
                not isinstance(route_state, dict)
                or route_state.get("game_memory_enabled") is not True
            ):
                result = {"status": "skipped", "reason": "memory_consent_none"}
                session["memory_summary_result"] = result
                return dict(result)
            result = await _write_summary()
            session["memory_summary_result"] = dict(result)
            return dict(result)

    result = await _write_summary()
    session["memory_summary_result"] = dict(result)
    return dict(result)


def _append_game_chat(
    session: dict[str, Any], role: str, text: Any, *, kind: str = "chat"
) -> None:
    """Append a bounded chat turn to ``session['game_chat_history']``."""
    line = _truncate_text(text, GAME_CHAT_MAX_TEXT_CHARS)
    if not line:
        return
    history = session.setdefault("game_chat_history", [])
    if not isinstance(history, list):
        history = []
        session["game_chat_history"] = history
    history.append(
        {
            "role": role,
            "kind": kind,
            "text": line,
            "phase": str(session.get("phase") or ""),
        }
    )
    del history[:-GAME_CHAT_MAX_HISTORY_ITEMS]


def _recent_game_chat_payload(session: dict[str, Any]) -> list[dict[str, str]]:
    """Return the bounded recent chat history list formatted for prompt context."""
    history = session.get("game_chat_history")
    if not isinstance(history, list):
        return []
    payload: list[dict[str, str]] = []
    for item in history[-GAME_CHAT_MAX_HISTORY_ITEMS:]:
        if not isinstance(item, dict):
            continue
        text = _truncate_text(item.get("text"), GAME_CHAT_MAX_TEXT_CHARS)
        if not text:
            continue
        payload.append(
            {
                "role": str(item.get("role") or ""),
                "kind": str(item.get("kind") or ""),
                "phase": str(item.get("phase") or ""),
                "text": text,
            }
        )
    return payload


def _drawing_guess_scene_premise(
    event: str, *, getter: Callable[[str], str] = get_drawing_guess_scene_premise
) -> str:
    """Resolve the scene premise text for a Drawing Guess dialogue event."""
    return getter(event)


def _drawing_guess_event_roles(
    event: str,
    *,
    getter: Callable[[str], dict[str, Any]] = get_drawing_guess_event_roles,
) -> dict[str, Any]:
    """Resolve drawer/guesser role metadata for a Drawing Guess dialogue event."""
    return getter(event)


def _drawing_guess_chat_public_details(
    session: dict[str, Any], locale: str, event: str
) -> dict[str, Any]:
    """Build phase-gated public/private context flags for in-game chat prompts."""
    details: dict[str, Any] = {}
    phase = str(session.get("phase") or "")
    if phase == "user_guessing":
        details["backend_judgement_is_authoritative"] = True
        details["user_guess_confirmed_correct"] = False
        details["may_announce_user_guess_success"] = False
    ai_word_id = str(session.get("ai_word_id") or "")
    if ai_word_id in _WORD_BY_ID:
        answer = _word_public(_WORD_BY_ID[ai_word_id], locale)
        if phase == "user_guessing":
            details["character_knows_own_hidden_answer"] = True
            details["character_private_answer_label"] = answer["label"]
            details["allow_character_drawing_answer_reveal"] = False
        else:
            details["character_drawing_answer_label"] = answer["label"]
            details["allow_character_drawing_answer_reveal"] = True
    if event == "word_picking_chat" or phase == "word_picking":
        details["user_is_privately_choosing_drawing_card"] = True
        details["do_not_mention_user_card_options"] = True
    if phase in {"user_drawing", "ai_guessing", "ai_guess_feedback"}:
        details["user_drawing_answer_is_hidden_from_character"] = True
    if phase == "ai_guess_feedback":
        last_guess_id = str(session.get("last_ai_guess_word_id") or "")
        if last_guess_id in _WORD_BY_ID:
            details["character_is_guessing_user_drawing"] = True
            details["last_character_guess_label"] = _word_public(
                _WORD_BY_ID[last_guess_id], locale
            )["label"]
            details["last_character_guess_was_correct"] = bool(
                session.get("last_ai_guess_correct")
            )
            details["last_character_guess_attempt"] = int(
                session.get("last_ai_guess_attempt") or 0
            )
            details["backend_judgement_is_authoritative"] = True
            details["must_not_defend_rejected_guess_as_answer"] = not details[
                "last_character_guess_was_correct"
            ]
    return details


def _parse_json_object_payload(raw: Any) -> dict[str, Any] | None:
    """Parse a JSON object string (stripping fences if needed) into a ``dict``."""
    cleaned = _strip_json_fence(str(raw or ""))
    try:
        parsed = robust_json_loads(cleaned)
    except Exception:
        parsed = None
    return parsed if isinstance(parsed, dict) else None


def _iter_balanced_json_object_candidates(raw: Any) -> Iterable[str]:
    """Yield balanced JSON-looking object substrings embedded in model prose."""
    text = _strip_json_fence(str(raw or ""))
    candidate_count = 0
    for start, char in enumerate(text):
        if char != "{":
            continue
        candidate_count += 1
        if candidate_count > 32:
            return
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(text)):
            current = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif current == "\\":
                    escaped = True
                elif current == '"':
                    in_string = False
                continue
            if current == '"':
                in_string = True
            elif current == "{":
                depth += 1
            elif current == "}":
                depth -= 1
                if depth == 0:
                    yield text[start : index + 1]
                    break
                if depth < 0:
                    break


def _drawing_plan_object_from_payload(parsed: Any) -> dict[str, Any] | None:
    """Extract the inner drawing-plan dict from either wrapped or bare JSON."""
    if not isinstance(parsed, dict):
        return None
    wrapped_plan = parsed.get("plan")
    if isinstance(wrapped_plan, dict):
        return wrapped_plan
    if set(parsed) == _DRAWING_PLAN_TOP_LEVEL_KEYS:
        return parsed
    return None


def _extract_svg_fragment(text: str) -> str:
    """Extract the first ``<svg>...</svg>`` fragment from raw text."""
    match = re.search(r"<svg\b[\s\S]*?</svg>", str(text or ""), flags=re.I)
    return match.group(0).strip() if match else ""


def _parse_model_svg_payload(raw: str) -> dict[str, Any] | None:
    """Parse a JSON or raw-SVG model response into a payload dictionary."""
    cleaned = _strip_json_fence(raw)
    try:
        parsed = robust_json_loads(cleaned)
    except Exception:
        parsed = None
    if isinstance(parsed, dict):
        return parsed
    svg = _extract_svg_fragment(cleaned)
    if svg:
        return {"svg": svg, "caption": ""}
    return None


def _bounded_vision_image_data_url(
    value: Any, *, max_chars: int = VISION_GUESS_MAX_DATA_URL_CHARS
) -> str | None:
    """Enforce the maximum string length contract on incoming vision image data URLs."""
    if not isinstance(value, str) or len(value) > max_chars:
        return None
    return value.strip() or None


def _local_xml_name(name: Any) -> str:
    """Strip XML namespace URI or prefix from a tag/attribute name."""
    text = str(name or "")
    if text.startswith("{") and "}" in text:
        text = text.rsplit("}", 1)[-1]
    if ":" in text:
        text = text.rsplit(":", 1)[-1]
    return text


def _normalize_repaired_svg_attr(name: Any) -> str:
    """Normalize HTML-parsed SVG attribute casing (notably ``viewBox``)."""
    attr = _local_xml_name(name)
    if attr.lower() == "viewbox":
        return "viewBox"
    return attr


class _SvgRepairParser(HTMLParser):
    """Build a loose SVG tree so the normal sanitizer can validate it."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.root: ET.Element | None = None
        self.stack: list[ET.Element] = []
        self.element_count = 0

    def _append_element(self, element: ET.Element, *, push: bool) -> None:
        tag = _local_xml_name(element.tag).lower()
        if self.root is None:
            if tag != "svg":
                return
            self.root = element
            if push:
                self.stack = [element]
            return
        if not self.stack:
            return
        self.stack[-1].append(element)
        if push:
            self.stack.append(element)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        local_tag = _local_xml_name(tag).lower()
        self.element_count += 1
        if self.element_count > MODEL_SVG_MAX_ELEMENTS + 8:
            return
        normalized_attrs = {
            _normalize_repaired_svg_attr(name): str(value or "")
            for name, value in attrs
            if name
        }
        self._append_element(
            ET.Element(local_tag, normalized_attrs),
            push=local_tag not in _SVG_REPAIR_LEAF_TAGS,
        )

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        local_tag = _local_xml_name(tag).lower()
        self.element_count += 1
        if self.element_count > MODEL_SVG_MAX_ELEMENTS + 8:
            return
        normalized_attrs = {
            _normalize_repaired_svg_attr(name): str(value or "")
            for name, value in attrs
            if name
        }
        self._append_element(ET.Element(local_tag, normalized_attrs), push=False)

    def handle_endtag(self, tag: str) -> None:
        local_tag = _local_xml_name(tag).lower()
        for index in range(len(self.stack) - 1, -1, -1):
            if _local_xml_name(self.stack[index].tag).lower() == local_tag:
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if self.stack and data.strip():
            current = self.stack[-1]
            current.text = f"{current.text or ''}{data}"

    def handle_entityref(self, name: str) -> None:
        self.handle_data(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.handle_data(f"&#{name};")


def _repair_svg_xml_tree(svg_text: str) -> ET.Element | None:
    """Repair loosely formed SVG markup into an ElementTree root."""
    parser = _SvgRepairParser()
    try:
        parser.feed(svg_text)
        parser.close()
    except Exception:
        return None
    return parser.root


def _is_svg_text_leak(
    value: Any, word: DrawingGuessWord, word_aliases_fn: Any = None
) -> bool:
    """Return whether an SVG string or attribute value leaks the hidden answer word."""
    raw = str(value or "").strip().lower()
    if not raw:
        return False
    compact = _normalize_guess_text(raw)
    if word_aliases_fn is None:
        word_aliases_fn = _word_aliases
    for term in word_aliases_fn(word):
        needle = str(term or "").strip().lower()
        if not needle:
            continue
        compact_needle = _normalize_guess_text(needle)
        if len(compact_needle) < 2 and not re.search(
            r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]", needle
        ):
            continue
        if needle in raw or (compact_needle and compact_needle in compact):
            return True
    return False


def _svg_attr_has_external_reference(value: str) -> bool:
    """Return whether an SVG attribute contains external URL, script, or data URIs."""
    lowered = value.lower()
    return any(
        marker in lowered
        for marker in (
            "url(",
            "http:",
            "https:",
            "javascript:",
            "data:",
            "base64",
            "href",
            "<",
            ">",
        )
    )


def _is_safe_svg_color(value: str) -> bool:
    """Return whether ``value`` is a safe static SVG color literal."""
    cleaned = value.strip()
    if cleaned in {"none", "transparent"}:
        return True
    return bool(
        _SVG_SAFE_HEX_RE.fullmatch(cleaned)
        or _SVG_SAFE_RGB_RE.fullmatch(cleaned)
        or _SVG_SAFE_COLOR_WORD_RE.fullmatch(cleaned)
    )


def _is_safe_svg_attr_value(attr: str, value: str) -> bool:
    """Validate an allowlisted SVG attribute value against strict syntax patterns."""
    cleaned = str(value or "").strip()
    if not cleaned or len(cleaned) > MODEL_SVG_MAX_ATTR_LENGTH:
        return False
    if _svg_attr_has_external_reference(cleaned):
        return False
    if attr in {"fill", "stroke"}:
        return _is_safe_svg_color(cleaned)
    if attr in _SVG_NUMERIC_ATTRS:
        return bool(_SVG_SAFE_NUMBER_RE.fullmatch(cleaned))
    if attr == "d":
        return bool(_SVG_SAFE_PATH_RE.fullmatch(cleaned))
    if attr == "points":
        return bool(_SVG_SAFE_POINTS_RE.fullmatch(cleaned))
    if attr == "viewBox":
        return bool(_SVG_SAFE_VIEWBOX_RE.fullmatch(cleaned))
    if attr == "transform":
        return bool(_SVG_SAFE_TRANSFORM_RE.fullmatch(cleaned)) and not re.search(
            r"\b(?:url|script|href|style)\b", cleaned, flags=re.I
        )
    if attr == "stroke-linecap":
        return cleaned in {"butt", "round", "square"}
    if attr == "stroke-linejoin":
        return cleaned in {"miter", "round", "bevel"}
    if attr == "role":
        return cleaned in {"img", "presentation"}
    if attr == "aria-hidden":
        return cleaned in {"true", "false"}
    return False


def _serialize_svg_element(element: ET.Element) -> str:
    """Serialize a sanitized SVG element tree into canonical XML text."""
    tag = _local_xml_name(element.tag)
    attrs = "".join(
        f" {name}={quoteattr(str(value))}" for name, value in element.attrib.items()
    )
    children = "".join(_serialize_svg_element(child) for child in list(element))
    if children:
        return f"<{tag}{attrs}>{children}</{tag}>"
    return f"<{tag}{attrs}/>"


def _is_repairable_svg_reference_reason(reason: str) -> bool:
    """Return whether a sanitizer rejection reason can be safely repaired by stripping."""
    if reason == "svg_external_reference_disallowed":
        return True
    if not reason.startswith("disallowed_svg_tag:"):
        return False
    tag = reason.rsplit(":", 1)[-1].strip().lower()
    return tag in _SVG_REPAIR_DROP_TAGS


def _strip_repairable_svg_references(element: ET.Element) -> ET.Element | None:
    """Remove droppable SVG container tags and external-reference attributes."""
    tag = _local_xml_name(element.tag)
    if tag.lower() in _SVG_REPAIR_DROP_TAGS:
        return None

    cleaned = ET.Element(tag)
    cleaned.text = element.text
    for raw_name, raw_value in element.attrib.items():
        attr = _local_xml_name(raw_name)
        value = str(raw_value or "").strip()
        if attr.lower().startswith("on"):
            continue
        if attr in {"href", "src"} or _svg_attr_has_external_reference(value):
            continue
        cleaned.set(attr, value)

    for child in list(element):
        cleaned_child = _strip_repairable_svg_references(child)
        if cleaned_child is not None:
            cleaned_child.tail = child.tail
            cleaned.append(cleaned_child)
        elif child.tail and child.tail.strip():
            cleaned.text = f"{cleaned.text or ''}{child.tail}"
    return cleaned


def _sanitize_svg_element(
    element: ET.Element,
    *,
    word: DrawingGuessWord,
    depth: int,
    counts: dict[str, int],
    is_svg_text_leak_fn: Any = None,
) -> ET.Element | None:
    """Recursively validate and rebuild an SVG element against allowlists and budgets."""
    if not isinstance(element.tag, str):
        raise ValueError("unsupported_svg_node")
    tag = _local_xml_name(element.tag)
    if tag not in _SVG_ALLOWED_TAGS:
        raise ValueError(f"disallowed_svg_tag:{tag}")
    if depth > MODEL_SVG_MAX_DEPTH:
        raise ValueError("svg_too_deep")

    counts["elements"] += 1
    if counts["elements"] > MODEL_SVG_MAX_ELEMENTS:
        raise ValueError("svg_too_many_elements")
    if tag == "path":
        counts["paths"] += 1
        if counts["paths"] > MODEL_SVG_MAX_PATHS:
            raise ValueError("svg_too_many_paths")
    if tag in _SVG_DRAWING_TAGS:
        counts["drawing_elements"] += 1

    if element.text and element.text.strip():
        raise ValueError("svg_text_content_disallowed")

    allowed_attrs = _SVG_ALLOWED_ATTRS[tag]
    attrs: dict[str, str] = {}
    for raw_name, raw_value in element.attrib.items():
        attr = _local_xml_name(raw_name)
        if attr.lower().startswith("on"):
            raise ValueError("svg_event_attr_disallowed")
        value = str(raw_value or "").strip()
        if attr in {"href", "src"} or _svg_attr_has_external_reference(value):
            raise ValueError("svg_external_reference_disallowed")
        if attr not in allowed_attrs:
            continue
        if is_svg_text_leak_fn is None:
            is_svg_text_leak_fn = _is_svg_text_leak
        if is_svg_text_leak_fn(value, word):
            raise ValueError("svg_answer_leak")
        if _is_safe_svg_attr_value(attr, value):
            attrs[attr] = value

    if tag == "svg":
        attrs = {
            "xmlns": "http://www.w3.org/2000/svg",
            "viewBox": attrs.get("viewBox") or "0 0 240 180",
            "role": "img",
            "aria-hidden": "true",
        }

    cleaned = ET.Element(tag, attrs)
    for child in list(element):
        sanitized_child = _sanitize_svg_element(
            child,
            word=word,
            depth=depth + 1,
            counts=counts,
            is_svg_text_leak_fn=is_svg_text_leak_fn,
        )
        if sanitized_child is not None:
            cleaned.append(sanitized_child)
        if child.tail and child.tail.strip():
            raise ValueError("svg_tail_text_disallowed")
    return cleaned


def _sanitize_model_svg(
    raw_svg: Any, word: DrawingGuessWord, is_svg_text_leak_fn: Any = None
) -> tuple[str | None, str]:
    """Validate, optionally repair, and serialize a model-generated SVG string."""
    svg_text = str(raw_svg or "").strip()
    if not svg_text:
        return None, "empty_svg"
    if len(svg_text.encode("utf-8", errors="ignore")) > MODEL_SVG_MAX_BYTES:
        return None, "svg_too_large"
    if is_svg_text_leak_fn is None:
        is_svg_text_leak_fn = _is_svg_text_leak
    if is_svg_text_leak_fn(svg_text, word):
        return None, "svg_answer_leak"
    success_reason = "ok"
    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError:
        root = _repair_svg_xml_tree(svg_text)
        if root is None:
            return None, "invalid_svg_xml"
        success_reason = "ok_repaired_xml"
    if _local_xml_name(root.tag) != "svg":
        return None, "missing_svg_root"

    counts = {"elements": 0, "paths": 0, "drawing_elements": 0}
    try:
        cleaned_root = _sanitize_svg_element(
            root,
            word=word,
            depth=1,
            counts=counts,
            is_svg_text_leak_fn=is_svg_text_leak_fn,
        )
    except ValueError as exc:
        reason = str(exc)
        if not _is_repairable_svg_reference_reason(reason):
            return None, reason
        repaired_root = _strip_repairable_svg_references(root)
        if repaired_root is None:
            return None, reason
        counts = {"elements": 0, "paths": 0, "drawing_elements": 0}
        try:
            cleaned_root = _sanitize_svg_element(
                repaired_root,
                word=word,
                depth=1,
                counts=counts,
                is_svg_text_leak_fn=is_svg_text_leak_fn,
            )
        except ValueError:
            return None, reason
        success_reason = "ok_repaired_external_reference"
    if cleaned_root is None or counts["drawing_elements"] <= 0:
        return None, "svg_without_drawing_elements"
    return _serialize_svg_element(cleaned_root), success_reason


def _parse_model_drawing_plan_payload(raw: Any) -> dict[str, Any] | None:
    """Extract a drawing-plan dictionary from strict JSON or prose-embedded JSON."""
    parsed = _parse_json_object_payload(raw)
    plan = _drawing_plan_object_from_payload(parsed)
    if plan is not None:
        return plan
    cleaned = _strip_json_fence(str(raw or "")).strip()
    if cleaned.startswith("{"):
        # Some otherwise complete model responses omit only the final brace of
        # the outer {"plan": ...} wrapper. Repair that one exact shape, then let
        # the normal drawing-plan sanitizer validate every nested field.
        if cleaned.endswith("}") and re.match(r'^\{\s*"plan"\s*:\s*\{', cleaned):
            repaired = _parse_json_object_payload(f"{cleaned}}}")
            if (
                isinstance(repaired, dict)
                and set(repaired) == {"plan"}
                and isinstance(repaired.get("plan"), dict)
            ):
                return repaired["plan"]
        return None
    for candidate in _iter_balanced_json_object_candidates(raw):
        parsed = _parse_json_object_payload(candidate)
        plan = _drawing_plan_object_from_payload(parsed)
        if plan is not None:
            return plan
    return None


def _normalize_drawing_plan_number(
    value: Any,
    *,
    field: str,
    minimum: float,
    maximum: float,
) -> int | float:
    """Validate and round a finite numeric drawing-plan field within bounds."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"drawing_plan_invalid_number:{field}")
    try:
        number = float(value)
    except OverflowError:
        raise ValueError(f"drawing_plan_number_out_of_range:{field}")
    if not math.isfinite(number) or number < minimum or number > maximum:
        raise ValueError(f"drawing_plan_number_out_of_range:{field}")
    rounded = round(number, 3)
    if rounded < minimum:
        rounded = math.ceil(minimum * 1000) / 1000.0
    elif rounded > maximum:
        rounded = math.floor(maximum * 1000) / 1000.0
    if rounded < minimum or rounded > maximum:
        raise ValueError(f"drawing_plan_number_out_of_range:{field}")
    if rounded == 0:
        rounded = 0.0
    if float(rounded).is_integer():
        return int(rounded)
    return rounded


def _normalize_drawing_plan_color(value: Any, *, field: str) -> str:
    """Validate a hex/none/transparent color string for a drawing plan."""
    color = str(value or "").strip()
    lowered = color.lower()
    if lowered in {"none", "transparent"}:
        return lowered
    if not color or len(color) > 7 or not _DRAWING_PLAN_SAFE_HEX_RE.fullmatch(color):
        raise ValueError(f"drawing_plan_invalid_color:{field}")
    return lowered


def _drawing_plan_visible_color(value: str) -> bool:
    """Return whether a normalized drawing-plan color is visible."""
    return value not in {"none", "transparent"}


def _drawing_plan_coordinate(
    value: Any,
    *,
    field: str,
    axis_limit: int,
    margin: float,
) -> int | float:
    """Validate a coordinate keeping stroke margins inside ``[0, axis_limit]``."""
    return _normalize_drawing_plan_number(
        value,
        field=field,
        minimum=margin,
        maximum=float(axis_limit) - margin,
    )


def _drawing_plan_svg_number(value: Any) -> str:
    """Format a validated drawing-plan number cleanly for SVG serialization."""
    number = float(value)
    if number == 0:
        return "0"
    if number.is_integer():
        return str(int(number))
    return f"{number:.3f}".rstrip("0").rstrip(".")


def _normalize_drawing_plan_path(value: Any, *, field: str) -> str:
    """Validate and normalize an absolute-command SVG path string in a drawing plan."""
    if not isinstance(value, str):
        raise ValueError(f"drawing_plan_invalid_path:{field}")
    path = value.strip()
    if (
        not path
        or len(path) > DRAWING_PLAN_MAX_PATH_CHARS
        or _DRAWING_PLAN_SAFE_PATH_RE.fullmatch(path) is None
    ):
        raise ValueError(f"drawing_plan_invalid_path:{field}")
    tokens = _DRAWING_PLAN_PATH_TOKEN_RE.findall(path)
    if "".join(tokens) != re.sub(r"[\s,]+", "", path):
        raise ValueError(f"drawing_plan_invalid_path:{field}")
    if not tokens or tokens[0] != "M":
        raise ValueError(f"drawing_plan_invalid_path:{field}")

    index = 0
    command_count = 0
    has_visible_segment = False
    normalized_segments: list[str] = []
    while index < len(tokens):
        command = tokens[index]
        if command not in _DRAWING_PLAN_PATH_ARITY:
            raise ValueError(f"drawing_plan_invalid_path:{field}")
        arity = _DRAWING_PLAN_PATH_ARITY[command]
        values = tokens[index + 1 : index + 1 + arity]
        if len(values) != arity or any(
            token in _DRAWING_PLAN_PATH_ARITY for token in values
        ):
            raise ValueError(f"drawing_plan_invalid_path:{field}")
        index += arity + 1
        command_count += 1
        if command_count > DRAWING_PLAN_MAX_PATH_COMMANDS:
            raise ValueError(f"drawing_plan_path_too_complex:{field}")
        if command not in {"M", "Z"}:
            has_visible_segment = True

        normalized_values: list[int | float] = []
        for value_index, raw_number in enumerate(values):
            number_field = f"{field}:{command}:{command_count}:{value_index}"
            if command in {"M", "L", "T", "C", "S", "Q"}:
                maximum = (
                    DRAWING_PLAN_WIDTH if value_index % 2 == 0 else DRAWING_PLAN_HEIGHT
                )
                normalized = _normalize_drawing_plan_number(
                    float(raw_number), field=number_field, minimum=0.0, maximum=maximum
                )
            elif command == "H":
                normalized = _normalize_drawing_plan_number(
                    float(raw_number),
                    field=number_field,
                    minimum=0.0,
                    maximum=DRAWING_PLAN_WIDTH,
                )
            elif command == "V":
                normalized = _normalize_drawing_plan_number(
                    float(raw_number),
                    field=number_field,
                    minimum=0.0,
                    maximum=DRAWING_PLAN_HEIGHT,
                )
            elif command == "A" and value_index in {0, 1}:
                maximum = (
                    DRAWING_PLAN_WIDTH if value_index == 0 else DRAWING_PLAN_HEIGHT
                )
                normalized = _normalize_drawing_plan_number(
                    float(raw_number), field=number_field, minimum=0.0, maximum=maximum
                )
            elif command == "A" and value_index == 2:
                normalized = _normalize_drawing_plan_number(
                    float(raw_number), field=number_field, minimum=-360.0, maximum=360.0
                )
            elif command == "A" and value_index in {3, 4}:
                normalized = _normalize_drawing_plan_number(
                    float(raw_number), field=number_field, minimum=0.0, maximum=1.0
                )
                if normalized not in {0, 1}:
                    raise ValueError(f"drawing_plan_invalid_path:{field}")
            else:
                maximum = (
                    DRAWING_PLAN_WIDTH if value_index == 5 else DRAWING_PLAN_HEIGHT
                )
                normalized = _normalize_drawing_plan_number(
                    float(raw_number), field=number_field, minimum=0.0, maximum=maximum
                )
            normalized_values.append(normalized)
        serialized = " ".join(
            _drawing_plan_svg_number(number) for number in normalized_values
        )
        normalized_segments.append(
            f"{command}{(' ' + serialized) if serialized else ''}"
        )

    if not has_visible_segment:
        raise ValueError(f"drawing_plan_invalid_path:{field}")
    return " ".join(normalized_segments)


def _sanitize_drawing_plan(raw_plan: Any) -> tuple[dict[str, Any] | None, str]:
    """Validate and normalize a structured Drawing Guess plan into canonical form."""
    if not isinstance(raw_plan, dict):
        return None, "drawing_plan_not_object"
    try:
        encoded = json.dumps(
            raw_plan, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    except (TypeError, ValueError):
        return None, "drawing_plan_not_serializable"
    if len(encoded) > DRAWING_PLAN_MAX_BYTES:
        return None, "drawing_plan_too_large"

    if set(raw_plan) != _DRAWING_PLAN_TOP_LEVEL_KEYS:
        return None, "drawing_plan_invalid_top_level_fields"
    if (
        isinstance(raw_plan.get("version"), bool)
        or raw_plan.get("version") != DRAWING_PLAN_VERSION
    ):
        return None, "drawing_plan_invalid_version"
    if (
        isinstance(raw_plan.get("width"), bool)
        or raw_plan.get("width") != DRAWING_PLAN_WIDTH
    ):
        return None, "drawing_plan_invalid_width"
    if (
        isinstance(raw_plan.get("height"), bool)
        or raw_plan.get("height") != DRAWING_PLAN_HEIGHT
    ):
        return None, "drawing_plan_invalid_height"
    try:
        background = _normalize_drawing_plan_color(
            raw_plan.get("background"), field="background"
        )
    except ValueError:
        return None, "drawing_plan_invalid_background"
    if not _drawing_plan_visible_color(background):
        return None, "drawing_plan_invalid_background"

    elements = raw_plan.get("elements")
    if not isinstance(elements, list) or not elements:
        return None, "drawing_plan_without_elements"
    if len(elements) > DRAWING_PLAN_MAX_ELEMENTS:
        return None, "drawing_plan_too_many_elements"

    sanitized_elements: list[dict[str, Any]] = []
    total_points = 0
    try:
        for index, raw_element in enumerate(elements):
            if not isinstance(raw_element, dict):
                raise ValueError(f"drawing_plan_element_not_object:{index}")
            raw_element = dict(raw_element)
            for alias, canonical in _DRAWING_PLAN_STYLE_ALIASES.items():
                if alias not in raw_element:
                    continue
                alias_value = raw_element.pop(alias)
                if canonical in raw_element and (
                    type(raw_element[canonical]) is not type(alias_value)
                    or raw_element[canonical] != alias_value
                ):
                    raise ValueError(f"drawing_plan_conflicting_style_fields:{index}")
                raw_element[canonical] = alias_value
            element_type = str(raw_element.get("type") or "").strip().lower()
            if element_type not in _DRAWING_PLAN_ELEMENT_TYPES:
                raise ValueError(f"drawing_plan_invalid_element_type:{index}")
            geometry_keys = _DRAWING_PLAN_GEOMETRY_KEYS[element_type]
            allowed_keys = _DRAWING_PLAN_COMMON_KEYS | geometry_keys
            if not set(raw_element).issubset(allowed_keys):
                raise ValueError(f"drawing_plan_extra_element_fields:{index}")

            stroke = _normalize_drawing_plan_color(
                raw_element.get("stroke", "#2f3b45"),
                field=f"elements[{index}].stroke",
            )
            fill = _normalize_drawing_plan_color(
                raw_element.get("fill", "none"),
                field=f"elements[{index}].fill",
            )
            if element_type in {"line", "polyline"} and _drawing_plan_visible_color(
                fill
            ):
                raise ValueError(f"drawing_plan_open_shape_fill_disallowed:{index}")
            if element_type in {"line", "polyline"} and not _drawing_plan_visible_color(
                stroke
            ):
                raise ValueError(f"drawing_plan_open_shape_without_stroke:{index}")
            if not _drawing_plan_visible_color(
                stroke
            ) and not _drawing_plan_visible_color(fill):
                raise ValueError(f"drawing_plan_invisible_element:{index}")
            opacity = _normalize_drawing_plan_number(
                raw_element.get("opacity", 1),
                field=f"elements[{index}].opacity",
                minimum=0.001,
                maximum=1.0,
            )

            stroke_width = _normalize_drawing_plan_number(
                raw_element.get("stroke_width", 4),
                field=f"elements[{index}].stroke_width",
                minimum=0.5,
                maximum=DRAWING_PLAN_MAX_STROKE_WIDTH,
            )
            line_cap = str(raw_element.get("line_cap", "round") or "").strip().lower()
            line_join = str(raw_element.get("line_join", "round") or "").strip().lower()
            if line_cap not in {"butt", "round", "square"}:
                raise ValueError(f"drawing_plan_invalid_line_cap:{index}")
            if line_join not in {"miter", "round", "bevel"}:
                raise ValueError(f"drawing_plan_invalid_line_join:{index}")
            margin = (
                float(stroke_width) / 2.0
                if _drawing_plan_visible_color(stroke)
                else 0.0
            )

            element: dict[str, Any] = {"type": element_type}
            if element_type == "path":
                if "d" not in raw_element:
                    raise ValueError(f"drawing_plan_missing_geometry:{index}:d")
                element["d"] = _normalize_drawing_plan_path(
                    raw_element["d"], field=f"elements[{index}].d"
                )
            elif element_type == "line":
                for field, axis_limit in (
                    ("x1", DRAWING_PLAN_WIDTH),
                    ("y1", DRAWING_PLAN_HEIGHT),
                    ("x2", DRAWING_PLAN_WIDTH),
                    ("y2", DRAWING_PLAN_HEIGHT),
                ):
                    if field not in raw_element:
                        raise ValueError(
                            f"drawing_plan_missing_geometry:{index}:{field}"
                        )
                    element[field] = _drawing_plan_coordinate(
                        raw_element[field],
                        field=f"elements[{index}].{field}",
                        axis_limit=axis_limit,
                        margin=margin,
                    )
            elif element_type in {"polyline", "polygon"}:
                points = raw_element.get("points")
                minimum_points = 2 if element_type == "polyline" else 3
                if (
                    not isinstance(points, list)
                    or not minimum_points
                    <= len(points)
                    <= DRAWING_PLAN_MAX_POINTS_PER_ELEMENT
                ):
                    raise ValueError(f"drawing_plan_invalid_points:{index}")
                total_points += len(points)
                if total_points > DRAWING_PLAN_MAX_TOTAL_POINTS:
                    raise ValueError("drawing_plan_too_many_points")
                normalized_points: list[list[int | float]] = []
                for point_index, point in enumerate(points):
                    if not isinstance(point, list) or len(point) != 2:
                        raise ValueError(
                            f"drawing_plan_invalid_point:{index}:{point_index}"
                        )
                    normalized_points.append(
                        [
                            _drawing_plan_coordinate(
                                point[0],
                                field=f"elements[{index}].points[{point_index}].x",
                                axis_limit=DRAWING_PLAN_WIDTH,
                                margin=margin,
                            ),
                            _drawing_plan_coordinate(
                                point[1],
                                field=f"elements[{index}].points[{point_index}].y",
                                axis_limit=DRAWING_PLAN_HEIGHT,
                                margin=margin,
                            ),
                        ]
                    )
                element["points"] = normalized_points
            elif element_type == "rect":
                for field in ("x", "y", "width", "height"):
                    if field not in raw_element:
                        raise ValueError(
                            f"drawing_plan_missing_geometry:{index}:{field}"
                        )
                x = _normalize_drawing_plan_number(
                    raw_element["x"],
                    field=f"elements[{index}].x",
                    minimum=margin,
                    maximum=DRAWING_PLAN_WIDTH - margin,
                )
                y = _normalize_drawing_plan_number(
                    raw_element["y"],
                    field=f"elements[{index}].y",
                    minimum=margin,
                    maximum=DRAWING_PLAN_HEIGHT - margin,
                )
                width = _normalize_drawing_plan_number(
                    raw_element["width"],
                    field=f"elements[{index}].width",
                    minimum=0.5,
                    maximum=DRAWING_PLAN_WIDTH,
                )
                height = _normalize_drawing_plan_number(
                    raw_element["height"],
                    field=f"elements[{index}].height",
                    minimum=0.5,
                    maximum=DRAWING_PLAN_HEIGHT,
                )
                if float(x) + float(width) + margin > DRAWING_PLAN_WIDTH:
                    raise ValueError(
                        f"drawing_plan_geometry_out_of_bounds:{index}:width"
                    )
                if float(y) + float(height) + margin > DRAWING_PLAN_HEIGHT:
                    raise ValueError(
                        f"drawing_plan_geometry_out_of_bounds:{index}:height"
                    )
                element.update({"x": x, "y": y, "width": width, "height": height})
                for radius_field, maximum in (
                    ("rx", float(width) / 2.0),
                    ("ry", float(height) / 2.0),
                ):
                    if radius_field in raw_element:
                        element[radius_field] = _normalize_drawing_plan_number(
                            raw_element[radius_field],
                            field=f"elements[{index}].{radius_field}",
                            minimum=0.0,
                            maximum=maximum,
                        )
            elif element_type == "circle":
                for field in ("cx", "cy", "r"):
                    if field not in raw_element:
                        raise ValueError(
                            f"drawing_plan_missing_geometry:{index}:{field}"
                        )
                radius = _normalize_drawing_plan_number(
                    raw_element["r"],
                    field=f"elements[{index}].r",
                    minimum=0.5,
                    maximum=min(DRAWING_PLAN_WIDTH, DRAWING_PLAN_HEIGHT) / 2.0,
                )
                cx = _normalize_drawing_plan_number(
                    raw_element["cx"],
                    field=f"elements[{index}].cx",
                    minimum=float(radius) + margin,
                    maximum=DRAWING_PLAN_WIDTH - float(radius) - margin,
                )
                cy = _normalize_drawing_plan_number(
                    raw_element["cy"],
                    field=f"elements[{index}].cy",
                    minimum=float(radius) + margin,
                    maximum=DRAWING_PLAN_HEIGHT - float(radius) - margin,
                )
                element.update({"cx": cx, "cy": cy, "r": radius})
            elif element_type == "ellipse":
                for field in ("cx", "cy", "rx", "ry"):
                    if field not in raw_element:
                        raise ValueError(
                            f"drawing_plan_missing_geometry:{index}:{field}"
                        )
                radius_x = _normalize_drawing_plan_number(
                    raw_element["rx"],
                    field=f"elements[{index}].rx",
                    minimum=0.5,
                    maximum=DRAWING_PLAN_WIDTH / 2.0,
                )
                radius_y = _normalize_drawing_plan_number(
                    raw_element["ry"],
                    field=f"elements[{index}].ry",
                    minimum=0.5,
                    maximum=DRAWING_PLAN_HEIGHT / 2.0,
                )
                cx = _normalize_drawing_plan_number(
                    raw_element["cx"],
                    field=f"elements[{index}].cx",
                    minimum=float(radius_x) + margin,
                    maximum=DRAWING_PLAN_WIDTH - float(radius_x) - margin,
                )
                cy = _normalize_drawing_plan_number(
                    raw_element["cy"],
                    field=f"elements[{index}].cy",
                    minimum=float(radius_y) + margin,
                    maximum=DRAWING_PLAN_HEIGHT - float(radius_y) - margin,
                )
                element.update({"cx": cx, "cy": cy, "rx": radius_x, "ry": radius_y})

            element.update(
                {
                    "stroke": stroke,
                    "fill": fill,
                    "stroke_width": stroke_width,
                    "line_cap": line_cap,
                    "line_join": line_join,
                    "opacity": opacity,
                }
            )
            sanitized_elements.append(element)
    except ValueError as exc:
        return None, str(exc)

    return {
        "version": DRAWING_PLAN_VERSION,
        "width": DRAWING_PLAN_WIDTH,
        "height": DRAWING_PLAN_HEIGHT,
        "background": background,
        "elements": sanitized_elements,
    }, "ok"


def _drawing_plan_to_svg(plan: dict[str, Any]) -> str:
    """Render a sanitized Drawing Guess plan into a static 800x600 SVG string."""
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 600" role="img" aria-hidden="true">',
        f'<rect width="800" height="600" fill={quoteattr(str(plan["background"]))}/>',
    ]
    geometry_order = {
        "line": ("x1", "y1", "x2", "y2"),
        "rect": ("x", "y", "width", "height", "rx", "ry"),
        "circle": ("cx", "cy", "r"),
        "ellipse": ("cx", "cy", "rx", "ry"),
    }
    for element in plan["elements"]:
        element_type = str(element["type"])
        attrs: list[tuple[str, str]] = []
        if element_type == "path":
            attrs.append(("d", str(element["d"])))
        elif element_type in {"polyline", "polygon"}:
            points = " ".join(
                f"{_drawing_plan_svg_number(point[0])},{_drawing_plan_svg_number(point[1])}"
                for point in element["points"]
            )
            attrs.append(("points", points))
        else:
            for field in geometry_order[element_type]:
                if field in element:
                    attrs.append((field, _drawing_plan_svg_number(element[field])))
        attrs.extend(
            (
                ("fill", str(element["fill"])),
                ("stroke", str(element["stroke"])),
                ("stroke-width", _drawing_plan_svg_number(element["stroke_width"])),
                ("stroke-linecap", str(element["line_cap"])),
                ("stroke-linejoin", str(element["line_join"])),
                ("opacity", _drawing_plan_svg_number(element.get("opacity", 1))),
            )
        )
        serialized_attrs = "".join(
            f" {name}={quoteattr(value)}" for name, value in attrs
        )
        parts.append(f"<{element_type}{serialized_attrs}/>")
    parts.append("</svg>")
    return "".join(parts)


def _validated_drawing_from_plan(
    raw_plan: Any,
    *,
    word: DrawingGuessWord,
    source: str,
    sanitizer: dict[str, Any] | None = None,
    sanitize_model_svg_fn: Any = None,
    sanitize_drawing_plan_fn: Any = None,
    drawing_plan_to_svg_fn: Any = None,
) -> tuple[dict[str, Any] | None, str]:
    """Sanitize a drawing plan, render it to SVG, and sanitize the resulting SVG."""
    if sanitize_drawing_plan_fn is None:
        sanitize_drawing_plan_fn = _sanitize_drawing_plan
    if drawing_plan_to_svg_fn is None:
        drawing_plan_to_svg_fn = _drawing_plan_to_svg
    plan, reason = sanitize_drawing_plan_fn(raw_plan)
    if plan is None:
        return None, reason
    if sanitize_model_svg_fn is None:
        sanitize_model_svg_fn = _sanitize_model_svg
    svg, svg_reason = sanitize_model_svg_fn(drawing_plan_to_svg_fn(plan), word)
    if svg is None:
        return None, f"drawing_plan_svg_{svg_reason}"
    sanitizer_payload = {"ok": True, **dict(sanitizer or {})}
    if svg_reason != "ok":
        sanitizer_payload["svg_repair"] = svg_reason
    return {
        "plan": plan,
        "svg": svg,
        "caption": "",
        "source": source,
        "sanitizer": sanitizer_payload,
    }, "ok"


sanitize_drawing_guess_svg = _sanitize_model_svg
sanitize_drawing_guess_plan = _sanitize_drawing_plan
render_drawing_guess_plan_to_svg = _drawing_plan_to_svg
validated_drawing_guess_from_plan = _validated_drawing_from_plan
build_drawing_guess_memory_summary = _build_drawing_guess_memory_summary
