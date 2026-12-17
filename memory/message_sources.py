"""Source-specific memory message identities, separate from provider protocols.

These predicates inspect persisted metadata only. They do not initialize memory
stores or import the theater runtime.
"""

from collections.abc import Iterable
from typing import Any

from utils.llm_client.messages import message_metadata


THEATER_MEMORY_SOURCE = "theater_numeric_v2"


def is_theater_memory_message(message: Any) -> bool:
    return message_metadata(message).get("source") == THEATER_MEMORY_SOURCE


def has_keyed_visit_diary(messages: Iterable[Any]) -> bool:
    """Identify keyed diaries and memos by message metadata alone.

    Their structured cards carry forget keys. Keep these messages out of
    ordinary quote selection and spans used to generate unkeyed cards.
    """
    from utils.recent_file import KEYED_CACHE_KEY_RE, RECENT_IDEMPOTENCY_META_KEY

    for message in messages or ():
        key = message_metadata(message).get(RECENT_IDEMPOTENCY_META_KEY)
        if isinstance(key, str) and KEYED_CACHE_KEY_RE.fullmatch(key) is not None:
            return True
    return False


# Lines of a finished mini game that the game archive replays into recent
# memory so the character remembers how the round went. They stay readable
# there, but fact extraction skips them: what was said inside a round is the
# game, not something to know about the user, and the round itself is kept as
# a shared-experience card (memory/experiences.py).
GAME_ARCHIVE_TAIL_SOURCE = "game_archive_tail"


def is_game_archive_tail_message(message: Any) -> bool:
    return message_metadata(message).get("source") == GAME_ARCHIVE_TAIL_SOURCE


# Where a line was said, stamped by Main on the message it sends to memory.
# Fact extraction shows it next to the line (it still reads the line: what the
# user says about themself while watching something is as true as ever).
LINE_CONTEXT_KEY = "line_context"
LINE_CONTEXT_LIVE_VISION = "live_vision"    # user line, screen or camera shared at the time
LINE_CONTEXT_SYSTEM_PUSH = "system_push"    # reply relaying a plugin push or a task result
_LINE_CONTEXT_ROLES = {
    LINE_CONTEXT_LIVE_VISION: ("human", "user"),
    LINE_CONTEXT_SYSTEM_PUSH: ("ai", "assistant"),
}


def message_line_context(message: Any, role: str) -> str:
    """The context mark of a stored message, or "" (unknown marks and wrong-role marks read as none)."""
    context = message_metadata(message).get(LINE_CONTEXT_KEY)
    if isinstance(context, str) and role in _LINE_CONTEXT_ROLES.get(context, ()):
        return context
    return ""


PLAYING_GAME_KEY = "playing_game"
MEMORY_PLAYING_GAME_KWARG = "memory_playing_game"
_PLAYING_GAME_ROLES = ("human", "user")
_GAME_ALIAS_CACHE: dict[str, frozenset[str]] | None = None


def _static_game_title_aliases() -> dict[str, frozenset[str]]:
    """Lazily load static catalog game canonical -> allowed aliases index."""
    global _GAME_ALIAS_CACHE
    if _GAME_ALIAS_CACHE is None:
        from config.activity_keywords import STATIC_GAME_TITLE_ALIASES
        _GAME_ALIAS_CACHE = STATIC_GAME_TITLE_ALIASES
    return _GAME_ALIAS_CACHE


def _message_additional_kwargs(message: Any) -> dict[str, Any]:
    """Read ``additional_kwargs`` from BaseMessage, stored dicts, or OpenAI dicts."""
    raw = getattr(message, "additional_kwargs", None)
    if isinstance(raw, dict):
        return raw
    if not isinstance(message, dict):
        return {}
    direct = message.get("additional_kwargs")
    if isinstance(direct, dict):
        return direct
    data = message.get("data")
    if isinstance(data, dict) and isinstance(data.get("additional_kwargs"), dict):
        return data["additional_kwargs"]
    return {}


def _message_role(message: Any) -> str:
    """Resolve canonical role string from BaseMessage or serialized message dict."""
    msg_type = getattr(message, "type", None)
    if isinstance(msg_type, str) and msg_type:
        return msg_type
    if isinstance(message, dict):
        val = message.get("type") or message.get("role")
        if isinstance(val, str):
            return val
    return ""


def validate_playing_game(value: Any) -> tuple[str, str] | None:
    """Validate a serialized game stamp against the static game catalog.

    Returns ``(canonical, alias)`` only when ``canonical`` is in the static
    catalog and ``alias`` belongs to that title's static aliases; returns ``None``
    early without importing ``config.activity_keywords`` when ``value`` is empty
    or structurally invalid.
    """
    if isinstance(value, str):
        canonical = value.strip()
        alias = canonical
    elif isinstance(value, dict):
        raw_canonical = value.get("canonical")
        if not isinstance(raw_canonical, str):
            return None
        canonical = raw_canonical.strip()
        if not canonical:
            return None
        raw_alias = value.get("alias")
        if raw_alias is None:
            alias = canonical
        elif isinstance(raw_alias, str):
            alias = raw_alias.strip() or canonical
        else:
            return None
    else:
        return None
    if not canonical:
        return None

    table = _static_game_title_aliases()
    allowed_aliases = table.get(canonical)
    if allowed_aliases is None or alias not in allowed_aliases:
        return None
    return canonical, alias


def message_playing_game(
    message: Any, role: str | None = None,
) -> tuple[str, str] | None:
    """Return validated ``(canonical, alias)`` stamped on a user message, or ``None``.

    Deliberately keeps startup zero-cost: returns ``None`` without importing the
    activity keyword table unless a user line actually carries ``playing_game``.
    """
    resolved_role = role if role is not None else _message_role(message)
    if resolved_role not in _PLAYING_GAME_ROLES:
        return None
    raw = _message_additional_kwargs(message).get(MEMORY_PLAYING_GAME_KWARG)
    if raw is None:
        raw = message_metadata(message).get(PLAYING_GAME_KEY)
    if raw is None:
        return None
    return validate_playing_game(raw)


def has_playing_game_context(messages: Any) -> bool:
    """True if at least one user message carries a valid catalog game stamp."""
    if not messages:
        return False
    return any(message_playing_game(msg) is not None for msg in messages)


def theater_memory_episode_key(message: Any) -> tuple[str, str]:
    """Incremental archives of one story session belong to the same episode."""
    metadata = message_metadata(message)
    return (
        str(metadata.get("story_id") or ""),
        str(metadata.get("session_id") or ""),
    )


def is_theater_episode_summary(message: Any) -> bool:
    """Identify the episode capsule a theater archive writes to ordinary memory."""
    metadata = message_metadata(message)
    return (
        metadata.get("source") == THEATER_MEMORY_SOURCE
        and metadata.get("memory_tier") == "episode_summary"
    )
