"""Role-local hint execution and optional read-only page prediction."""

import asyncio
import re
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal


def normalize(text: str) -> str:
    value = unicodedata.normalize("NFKC", text).casefold().strip().lstrip("¿").rstrip("?!。.")
    return " ".join(value.split()).replace(", ", ",")


_LIGHT = frozenset(normalize(text) for text in (
    "只要提示", "just a hint", "ヒントだけ", "힌트만", "только подсказку", "só uma dica", "solo una pista",
    "提示", "给我个提示", "给我一个提示", "给我一个轻提示", "给点线索", "要个提示", "提示我一下",
    "給我個提示", "給我一個提示", "給我一個輕提示", "給點線索", "要個提示", "提示我一下",
    "hint", "another hint please", "one more hint please", "give me a clue", "a hint please",
    "轻提示", "给个轻提示", "给我一点提示", "给个提示", "提示一下", "给点提示", "给我提示",
    "輕提示", "給個輕提示", "給我一點提示", "給個提示", "給點提示", "給我提示",
    "light hint", "give me a small hint", "hint please", "give me a hint", "a small hint",
    "ヒントをください", "軽いヒント", "힌트 주세요", "작은 힌트", "дай подсказку",
    "небольшая подсказка", "uma dica", "uma dica leve", "una pista", "una pequeña pista",
))
_STUCK = frozenset({
    "我卡住了", "我又卡住了", "我在这里卡住了", "我在這裡卡住了",
    "i'm stuck", "i’m stuck", "i am stuck", "詰まった", "막혔어", "я застрял", "я застряла",
    "travei", "me atasqué",
})


@dataclass(slots=True)
class _Choice:
    match: tuple
    disabled: bool | None = None
    pending: asyncio.Task | None = None
    on_failure: Callable[[], Awaitable[None]] | None = None


# Only in-flight writes survive a match. A quick restart must observe the
# previous choice even if it replaced the manager before the disk write.
_WRITES: dict[tuple, asyncio.Task] = {}


def choice(owner, state, *, change: bool | None = None) -> _Choice | None:
    """One lazy value per match. No file access in frame or input handlers."""
    from main_logic import game_hint_preferences
    from .install_life import profile

    game = state["game_type"]
    if (game != "badminton" or owner is None or state.get("game_started") is not True
            or state.get("game_route_active") is not True or state.get("_exit_flow_started")
            or not (identity := profile(owner))):
        return None
    key = identity, game
    match = key, state["_route_activation_id"]
    games = owner.component("games")
    cached = games.choice
    if change is None and cached is not None and cached.match == match:
        return cached

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    previous = _WRITES.get(key)
    result = _Choice(match)

    async def resolve():
        try:
            if previous is not None:
                await asyncio.shield(previous)
            if change is None:
                result.disabled = await asyncio.to_thread(game_hint_preferences.read, identity, game)
            elif await asyncio.to_thread(game_hint_preferences.set, identity, game, change):
                result.disabled = change
        except Exception:
            pass  # Unavailable storage cannot opt the player into a tutorial.
        finally:
            if _WRITES.get(key) is result.pending:
                _WRITES.pop(key)
            result.pending = None
            report, result.on_failure = result.on_failure, None
        if result.disabled is None and report is not None:
            await report()

    result.pending = loop.create_task(resolve())
    if change is not None:
        _WRITES[key] = result.pending
    games.choice = result
    return result


def charge_topic(source: str) -> dict[str, str]:
    """Only the public focus, whether or not the user has a practice note."""
    return {"source": source, "topic_only": "Charging. Mention the topic only, without keys or steps."}


def light(phrase: str) -> bool:
    """Only add a stuck preface to an explicit light request, never an answer."""
    if phrase in _LIGHT:
        return True
    parts = re.split(r"[,。.!、]", phrase, maxsplit=1)
    return len(parts) == 2 and parts[0].rstrip() in _STUCK and parts[1].lstrip(" ¿") in _LIGHT


COMMANDS = frozenset({"pause", "resume", "disable", "default"})


def apply(owner, state, command: str) -> Literal["match", "persistent"] | None:
    """Accept only a resolved operation. A pending preference is not a saved preference."""
    if state["game_type"] != "badminton" or command not in COMMANDS:
        return None
    games = owner.component("games")
    activation = state["_route_activation_id"]
    change = {"disable": True, "default": False}.get(command)
    marker = activation, owner.input_revision
    if games.command != marker:
        games.command = marker
        if change is not None:
            if choice(owner, state, change=change) is None:
                games.choice = None
                if change:
                    games.paused = activation
        else:
            games.paused = activation if command == "pause" else None
    return "persistent" if change is not None else "match"
