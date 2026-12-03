"""Pure reply-policy decisions for the neko_reply plugin.

The module deliberately has no SDK, network, or QQ imports so the decision
table can be unit-tested without a host: a message plus the resolved settings
yields either a send decision or a named refusal reason.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import random
from typing import Any

CHAT_TYPES = frozenset({"group", "private"})
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


@dataclass(frozen=True)
class PolicyResult:
    """Outcome of one reply-policy evaluation."""

    send: bool
    reason: str


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in _TRUE_VALUES
    return default


def _as_float(value: Any, default: float) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return default
    return default


def _as_words(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        raw = value.replace("，", ",").split(",")
    elif isinstance(value, (list, tuple)):
        raw = [str(item) for item in value]
    else:
        raw = []
    return tuple(word.strip() for word in raw if word and word.strip())


def _probability(root: Mapping[str, Any], key: str, default: float) -> float:
    reply = root.get("reply")
    if not isinstance(reply, Mapping):
        return default
    return min(1.0, max(0.0, _as_float(reply.get(key, default), default)))


def _hit(words: tuple[str, ...], content: str) -> bool:
    content = content.casefold()
    return any(word.casefold() in content for word in words)


def decide(
    message: Mapping[str, Any],
    settings: Mapping[str, Any],
    *,
    rng: random.Random | None = None,
) -> PolicyResult:
    """Decide whether ``message`` should receive a generated reply.

    ``settings`` is the plugin's resolved config (``connection``/``persona``/
    ``reply``/``models``). ``rng`` is injectable so callers and tests can make
    probability decisions deterministic.
    """
    rng = rng or random.Random()
    message_type = str(message.get("message_type") or "").strip()
    if message_type not in CHAT_TYPES:
        return PolicyResult(False, "not_a_chat_message")

    content = str(message.get("content") or "").strip()
    if not content:
        return PolicyResult(False, "empty_content")

    reply = settings.get("reply")
    if not isinstance(reply, Mapping):
        reply = {}

    wake_words = _as_words(reply.get("wake_words"))
    if _hit(wake_words, content):
        return PolicyResult(True, "wake_word")

    if message_type == "group" and _as_bool(message.get("is_at_bot")):
        return PolicyResult(True, "at_bot")

    preference_words = _as_words(reply.get("preference_keywords"))
    preference = _probability(settings, "preference_probability", 0.9)
    if _hit(preference_words, content):
        if rng.random() < preference:
            return PolicyResult(True, "preference_keyword")
        return PolicyResult(False, "preference_probability")

    if message_type == "group":
        chance = _probability(settings, "group_probability", 0.3)
        label = "group_probability"
    else:
        chance = _probability(settings, "private_probability", 1.0)
        label = "private_probability"
    if rng.random() < chance:
        return PolicyResult(True, label)
    return PolicyResult(False, label)


def split_bubbles(text: str, separator: str) -> list[str]:
    """Split one model reply into sendable bubbles, dropping empty pieces."""
    if not separator:
        separator = "||"
    pieces = [piece.strip() for piece in text.split(separator)]
    return [piece for piece in pieces if piece]
