"""Source-specific memory message identities, separate from provider protocols.

These predicates inspect persisted metadata only. They do not initialize memory
stores or import the theater runtime.
"""

from typing import Any

from utils.llm_client.messages import message_metadata


THEATER_MEMORY_SOURCE = "theater_numeric_v2"


def is_theater_memory_message(message: Any) -> bool:
    return message_metadata(message).get("source") == THEATER_MEMORY_SOURCE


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
