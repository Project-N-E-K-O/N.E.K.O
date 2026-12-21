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

"""Character/LLM info resolution, character profile formatting, and game prompt
locale precedence rules.
"""

import re
from typing import Any, Callable, Dict

from config import CHARACTER_RESERVED_FIELDS
from utils.language_utils import (
    get_global_language_full,
    is_supported_language_code,
    normalize_language_code,
)

from .common import logger

_GAME_CHARACTER_PROFILE_MAX_CHARS = 3600
_GAME_CHARACTER_PROFILE_FIELD_MAX_CHARS = 900


def _default_config_manager() -> Any:
    """Resolve the default L1 ConfigManager when no getter is injected."""
    from utils.config_manager import get_config_manager

    return get_config_manager()


def _extract_request_language_full(data: Any) -> str | None:
    """Return the normalized full locale from an explicit request language field."""
    if not isinstance(data, dict):
        return None
    raw = data.get("i18n_language") or data.get("language") or data.get("lang")
    if not raw or not is_supported_language_code(raw):
        return None
    try:
        return normalize_language_code(str(raw), format="full")
    except Exception:
        return None


def _extract_request_render_language_full(data: Any) -> str | None:
    """Return the request-only template locale without mutating session state."""
    if not isinstance(data, dict):
        return None
    raw = data.get("render_language")
    if not raw or not is_supported_language_code(raw):
        return None
    try:
        return normalize_language_code(str(raw), format="full")
    except Exception:
        return None


def _apply_request_render_language(data: Any, manager: Any, *, log: Any = None) -> str | None:
    """Apply a request-only renderer locale without promoting it to durable state."""
    active_logger = logger if log is None else log
    render_language = _extract_request_render_language_full(data)
    if not render_language or manager is None:
        return None
    try:
        setter = getattr(manager, "set_render_language", None)
        if not callable(setter):
            return None
        setter(render_language)
    except Exception:
        active_logger.debug("🎮 apply request render language failed", exc_info=True)
        return None
    return render_language


def _absorb_request_language(
    data: Any,
    character_name: str | None,
    *,
    session_manager_getter: Callable[[], Any] | None = None,
    log: Any = None,
) -> str | None:
    """Extract frontend i18n ground truth from request body and sync ``mgr.user_language``.

    Returns the normalized short code (``zh`` / ``en`` ...), or ``None`` when
    unavailable so callers can follow the fallback chain.
    """
    active_logger = logger if log is None else log
    if not isinstance(data, dict):
        return None
    raw = data.get("i18n_language") or data.get("language") or data.get("lang")
    if not raw:
        return None
    if not is_supported_language_code(raw):
        return None
    try:
        normalized_short = normalize_language_code(str(raw), format="short")
    except Exception:
        return None
    if not normalized_short:
        return None
    try:
        name = str(character_name or "").strip()
        if name and session_manager_getter is not None:
            session_manager = session_manager_getter()
            manager = session_manager.get(name) if hasattr(session_manager, "get") else None
            if manager is not None:
                normalized_full = normalize_language_code(str(raw), format="full")
                current = getattr(manager, "user_language", None)
                if normalized_full and (
                    current != normalized_full
                    or not getattr(manager, "_user_language_explicit", False)
                ):
                    setter = getattr(manager, "set_user_language", None)
                    if callable(setter):
                        setter(str(raw))
    except Exception:
        active_logger.debug("🎮 absorb request language 失败 lanlan=%s", character_name, exc_info=True)
    return normalized_short


def _resolve_game_prompt_locale(
    character_name: str | None = None,
    data: Any = None,
    *,
    absorb_request_language: bool = True,
    session_manager_getter: Callable[[], Any] | None = None,
    global_language_getter: Callable[[], str] | None = None,
    absorb_fn: Callable[[Any, str | None], str | None] | None = None,
    log: Any = None,
) -> str:
    """Resolve the full locale while preserving variants such as zh-TW.

    Priority: explicit request, explicit manager preference, request render
    fallback, non-explicit manager fallback, then process-level global language.
    ``absorb_request_language=False`` makes this a pure read.
    """
    active_logger = logger if log is None else log
    request_locale = _extract_request_language_full(data)
    if request_locale:
        if absorb_request_language:
            if absorb_fn is not None:
                absorb_fn(data, character_name)
            else:
                _absorb_request_language(
                    data,
                    character_name,
                    session_manager_getter=session_manager_getter,
                    log=active_logger,
                )
        return request_locale

    manager_locale = None
    manager_language_is_explicit = False
    try:
        name = str(character_name or "").strip()
        if name and session_manager_getter is not None:
            session_manager = session_manager_getter()
            manager = session_manager.get(name) if hasattr(session_manager, "get") else None
            language = getattr(manager, "user_language", None)
            manager_language_is_explicit = bool(
                getattr(manager, "_user_language_explicit", False)
            )
            if language and is_supported_language_code(language):
                manager_locale = normalize_language_code(str(language), format="full")
    except Exception:
        active_logger.debug(
            "🎮 赛后归档语言解析失败，使用默认 prompt 语言: lanlan=%s",
            character_name,
            exc_info=True,
        )

    if manager_language_is_explicit and manager_locale:
        return manager_locale

    render_locale = _extract_request_render_language_full(data)
    if render_locale:
        return render_locale

    if manager_locale:
        return manager_locale

    global_getter = get_global_language_full if global_language_getter is None else global_language_getter
    try:
        return normalize_language_code(
            global_getter(),
            format="full",
        ) or "en"
    except Exception:
        return "en"


def _resolve_game_prompt_language(
    character_name: str | None = None,
    data: Any = None,
    *,
    locale_resolver: Callable[[str | None, Any], str] | None = None,
) -> str:
    """Resolve the user's current short language code for game-route LLM prompts."""
    resolver = _resolve_game_prompt_locale if locale_resolver is None else locale_resolver
    return (
        normalize_language_code(
            resolver(character_name, data),
            format="short",
        )
        or "en"
    )


def _normalize_game_character_profile_value(value: Any) -> str:
    """Convert a character card field value into a compact display string."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, (dict, list, tuple, set)):
                continue
            text = str(item).strip()
            if text:
                parts.append(text)
        return "、".join(parts)
    if isinstance(value, (dict, tuple, set)):
        return ""
    return str(value).strip()


def _replace_game_character_profile_placeholders(
    text: str,
    *,
    character_name: str,
    master_name: str,
) -> str:
    """Substitute standard character/master placeholders in a profile string."""
    return (
        text.replace("{LANLAN_NAME}", character_name)
        .replace("{MASTER_NAME}", master_name)
        .replace("{{char}}", character_name)
        .replace("{{user}}", master_name)
    )


def _ordered_game_character_profile_keys(character_payload: dict[str, Any]) -> list[str]:
    """Return character payload keys respecting explicit ``_field_order`` metadata."""
    ordered: list[str] = []
    reserved = character_payload.get("_reserved")
    field_order = character_payload.get("_field_order")
    if not isinstance(field_order, list):
        field_order = reserved.get("field_order") if isinstance(reserved, dict) else None
    if isinstance(field_order, list):
        for raw_key in field_order:
            key = str(raw_key or "").strip()
            if key and key in character_payload and key not in ordered:
                ordered.append(key)
    for key in character_payload:
        if key not in ordered:
            ordered.append(key)
    return ordered


def _format_game_character_profile_prompt(
    character_payload: Any,
    *,
    character_name: str,
    master_name: str,
) -> str:
    """Render bounded markdown bullet lines from custom character card fields."""
    if not isinstance(character_payload, dict):
        return ""

    reserved_fields = set(CHARACTER_RESERVED_FIELDS) | {"档案名", "_reserved"}
    lines: list[str] = []
    total_chars = 0
    for key in _ordered_game_character_profile_keys(character_payload):
        if key in reserved_fields:
            continue
        value = _normalize_game_character_profile_value(character_payload.get(key))
        if not value:
            continue
        value = _replace_game_character_profile_placeholders(
            value,
            character_name=character_name,
            master_name=master_name,
        )
        value = re.sub(r"\s+", " ", value).strip()
        if len(value) > _GAME_CHARACTER_PROFILE_FIELD_MAX_CHARS:
            value = value[:_GAME_CHARACTER_PROFILE_FIELD_MAX_CHARS].rstrip() + "..."
        line = f"- {key}: {value}"
        if total_chars + len(line) > _GAME_CHARACTER_PROFILE_MAX_CHARS:
            break
        lines.append(line)
        total_chars += len(line) + 1
    return "\n".join(lines)


def _get_character_info(
    character_name: str | None = None,
    *,
    config_manager_getter: Callable[[], Any] | None = None,
    locale_resolver: Callable[[str | None], str] | None = None,
    language_resolver: Callable[[str | None], str] | None = None,
    legacy_current_getter: Callable[[], Dict[str, Any]] | None = None,
) -> Dict[str, Any]:
    """Resolve character metadata, persona prompt, locale, and ``game_main`` model config."""
    cm_getter = _default_config_manager if config_manager_getter is None else config_manager_getter
    resolve_locale = _resolve_game_prompt_locale if locale_resolver is None else locale_resolver
    resolve_language = (
        (lambda name=None: _resolve_game_prompt_language(name, locale_resolver=lambda n, _d=None: resolve_locale(n)))
        if language_resolver is None
        else language_resolver
    )
    try:
        config_manager = cm_getter()
    except RuntimeError:
        if legacy_current_getter is not None:
            info = dict(legacy_current_getter())
            if character_name:
                info.setdefault("lanlan_name", str(character_name or "").strip())
            info.setdefault("user_language", resolve_language(info.get("lanlan_name")))
            info.setdefault("character_profile_prompt", "")
            info.setdefault(
                "user_language_full",
                normalize_language_code(
                    str(info.get("user_language") or ""),
                    format="full",
                )
                or resolve_locale(info.get("lanlan_name")),
            )
            return info
        raise

    characters = config_manager.load_characters()
    (
        resolved_master_name,
        resolved_current_name,
        _master_basic_config,
        character_basic_config,
        _name_mapping,
        character_prompt_map,
        _time_store,
        _setting_store,
        _recent_log,
    ) = config_manager.get_character_data()
    requested_name = str(character_name or "").strip()
    configured_name = str(characters.get("当前猫娘") or resolved_current_name or "").strip()
    known_names = set(character_prompt_map.keys()) if isinstance(character_prompt_map, dict) else set()
    if requested_name and (not known_names or requested_name in known_names):
        current_name = requested_name
    elif configured_name and (not known_names or configured_name in known_names):
        current_name = configured_name
    elif requested_name:
        current_name = requested_name
    else:
        current_name = configured_name

    master_data = characters.get("主人", {})
    if not isinstance(master_data, dict):
        master_data = {}
    master_name = str(resolved_master_name or master_data.get("档案名", "玩家") or "玩家")

    character_prompt = (
        str(character_prompt_map.get(current_name, "") or "")
        .replace("{LANLAN_NAME}", current_name)
        .replace("{MASTER_NAME}", master_name)
    )
    character_payload = (
        character_basic_config.get(current_name, {})
        if isinstance(character_basic_config, dict)
        else {}
    )
    character_profile_prompt = _format_game_character_profile_prompt(
        character_payload,
        character_name=current_name,
        master_name=master_name,
    )

    conversation_config = config_manager.get_model_api_config("game_main")
    prompt_locale = resolve_locale(current_name)
    return {
        "lanlan_name": current_name,
        "master_name": master_name,
        "character_prompt": character_prompt,
        "character_profile_prompt": character_profile_prompt,
        "model": conversation_config.get("model", ""),
        "base_url": conversation_config.get("base_url", ""),
        "api_type": conversation_config.get("api_type", ""),
        "provider_type": conversation_config.get("provider_type", ""),
        "api_protocol": conversation_config.get("api_protocol", ""),
        "api_key": conversation_config.get("api_key", ""),
        "user_language": normalize_language_code(prompt_locale, format="short") or "en",
        "user_language_full": prompt_locale,
    }


def _get_game_route_tier_llm_info(
    character_name: str | None,
    model_type: str,
    *,
    character_info_getter: Callable[[str | None], Dict[str, Any]] | None = None,
    config_manager_getter: Callable[[], Any] | None = None,
) -> Dict[str, Any]:
    """Resolve character metadata overridden with the given minigame model tier."""
    char_getter = _get_character_info if character_info_getter is None else character_info_getter
    cm_getter = _default_config_manager if config_manager_getter is None else config_manager_getter
    info = dict(char_getter(character_name))
    try:
        tier_config = cm_getter().get_model_api_config(model_type) or {}
    except RuntimeError:
        return info
    model = str(tier_config.get("model") or "").strip()
    base_url = str(tier_config.get("base_url") or "").strip()
    api_key = str(tier_config.get("api_key") or "").strip()
    if not (model and base_url):
        return info
    info.update({
        "model": model,
        "base_url": base_url,
        "api_type": tier_config.get("api_type") or info.get("api_type", ""),
        "provider_type": tier_config.get("provider_type") or info.get("provider_type", ""),
        # The tier's own protocol, not the conversation slot's: the endpoint is the tier's.
        "api_protocol": tier_config.get("api_protocol", ""),
        "api_key": api_key,
    })
    return info


def _get_game_route_summary_llm_info(
    character_name: str | None = None,
    *,
    character_info_getter: Callable[[str | None], Dict[str, Any]] | None = None,
    config_manager_getter: Callable[[], Any] | None = None,
) -> Dict[str, Any]:
    """Resolve character metadata using the ``game_summary`` model tier."""
    return _get_game_route_tier_llm_info(
        character_name,
        "game_summary",
        character_info_getter=character_info_getter,
        config_manager_getter=config_manager_getter,
    )


def _get_game_route_recognition_llm_info(
    character_name: str | None = None,
    *,
    character_info_getter: Callable[[str | None], Dict[str, Any]] | None = None,
    config_manager_getter: Callable[[], Any] | None = None,
) -> Dict[str, Any]:
    """Resolve character metadata using the ``game_recognition`` model tier."""
    return _get_game_route_tier_llm_info(
        character_name,
        "game_recognition",
        character_info_getter=character_info_getter,
        config_manager_getter=config_manager_getter,
    )
