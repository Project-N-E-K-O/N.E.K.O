"""Fixed, localized background for a single reply after a short tutorial scene."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

_AFTER = Path(__file__).resolve().parents[1] / "static/tutorial/yui15/after"
_EPISODES = Path(__file__).resolve().parents[1] / "static/tutorial/icebreaker/episodes"
_MAX_FILE_BYTES = 32 * 1024
_MAX_EPISODE_BYTES = 256 * 1024
EPISODE_PREFIX = "icebreaker-yui15-"
_BRANCHES = {
    1: ("ear", "cushion", "other"),
    7: ("photo", "declined"),
    13: ("both", "one"),
}


@dataclass(frozen=True)
class Scene:
    day: int
    branch: str
    references: dict[str, str]


def allowed(day: object, branch: object) -> bool:
    return (type(day) is int and 1 <= day <= 14 and isinstance(branch, str)
            and branch in _BRANCHES.get(day, ("default",)))


def valid_episode(day: object, branch: object, session_id: object) -> bool:
    if not allowed(day, branch) and not (type(day) is int and day == 15 and branch in ("A", "B")):
        return False
    return (isinstance(session_id, str)
            and re.fullmatch(rf"{EPISODE_PREFIX}{day}-{branch}-[0-9a-f]{{32}}", session_id) is not None)


def _read(directory: Path, day: int, limit: int) -> dict:
    with (directory / f"{day:02}.json").open("rb") as source:
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Oversized tutorial file")
    rows = json.loads(raw.decode("utf-8"))
    if not isinstance(rows, dict):
        raise ValueError("Invalid tutorial file")
    return rows


def _short(value: object) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > 128
            or len(value.encode("utf-8")) > 256 or not value.replace("　", " ").isprintable()):
        raise ValueError("Invalid tutorial text")
    return value.strip()


def load_scene(day: int, branch: str) -> Scene | None:
    """Read once at begin, off the request loop. No provider call or turn-time I/O."""
    if not allowed(day, branch):
        return None
    from config.prompts.prompts_turn_context import TUTORIAL_CHAT_GUIDANCE, TUTORIAL_CHAT_LINE

    try:
        rows = _read(_AFTER, day, _MAX_FILE_BYTES)
        references = {}
        for locale, guidance in TUTORIAL_CHAT_GUIDANCE.items():
            row = rows["zh-CN" if locale == "zh" else locale]
            if day in _BRANCHES:
                row = row[branch]
            parts = [guidance, _short(row["context"])]
            # An improvised candy response was already delivered as a real reply.
            if (day, branch) != (1, "other"):
                parts.append(TUTORIAL_CHAT_LINE[locale].format(line=_short(row["line"])))
            references[locale] = " ".join(parts)
        return Scene(day, branch, references)
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        # Missing or incomplete bundled copy must not break ordinary chat.
        return None


def load_exchange(day: int, branch: str, path: str) -> dict[str, str] | None:
    """Only the chosen option and the resulting line. Never retain the script tree."""
    from config.prompts.prompts_turn_context import TUTORIAL_CHAT_EXCHANGE

    if (type(day) is not int or not 1 <= day <= 15 or not isinstance(path, str)
            or not re.fullmatch("[AB]{1,3}", path)):
        return None
    try:
        nodes = _read(_EPISODES, day, _MAX_EPISODE_BYTES)
        root = _read(_AFTER, day, _MAX_FILE_BYTES) if len(path) == 1 else None
        exchanges = {}
        for locale, frame in TUTORIAL_CHAT_EXCHANGE.items():
            language = "zh-CN" if locale == "zh" else locale
            script = nodes[language][branch]
            if root is None:
                parent = script[path[:-1]]
            elif branch == "default":
                parent = root[language]
            else:
                parent = root[language][branch]
            replies = parent["replies"]
            if not isinstance(replies, list) or len(replies) != 2:
                return None
            exchanges[locale] = frame.format(
                reply=_short(replies["AB".index(path[-1])]), line=_short(script[path]["line"]),
            )
        return exchanges or None
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        return None
