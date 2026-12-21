"""Role-local hint choices and exact one-off questions."""

import asyncio
import re
import unicodedata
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


# Deliberately different from this-match mute and a single request for a hint.
_AUTOMATIC_HINTS = {
    normalize(line): disabled
    for disabled, lines in (
        (True, (
            "这款游戏以后只陪我玩，不主动讲攻略", "這款遊戲以後只陪我玩，不主動講攻略",
            "from now on don't give unsolicited hints in this game",
            "このゲームでは今後自分からヒントを出さないで",
            "이 게임에서는 앞으로 먼저 힌트를 주지 마",
            "в этой игре больше не давай подсказки без просьбы",
            "neste jogo não dê mais dicas sem eu pedir",
            "en este juego no me des más pistas sin que te las pida",
        )),
        (False, (
            "恢复这款游戏的默认提示", "恢復這款遊戲的預設提示",
            "restore the default hints for this game", "このゲームのヒントを初期設定に戻して",
            "이 게임의 힌트 설정을 기본값으로 되돌려 줘",
            "восстанови подсказки по умолчанию для этой игры",
            "restaure as dicas padrão deste jogo", "restablece las pistas predeterminadas de este juego",
        )),
    )
    for line in lines
}


@dataclass(slots=True)
class _Choice:
    match: tuple
    disabled: bool | None = None
    saved: bool = False
    pending: asyncio.Task | None = None


# Only in-flight writes survive a match. A quick restart must observe the
# previous choice even if it replaced the manager before the disk write.
_WRITES: dict[tuple, asyncio.Task] = {}


def choice(owner, state, *, change: bool | None = None, current=None) -> _Choice | None:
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
            saved = None
            if change is not None and current():
                # A worker can spend time queued even after the preceding write finished.
                saved = await asyncio.to_thread(game_hint_preferences.set, identity, game, change, authorized=current)
            if saved is True:
                result.disabled = change
                result.saved = True
            elif saved is None and games.choice is result:
                # An initial read or a superseded request. A real write failure
                # keeps the preference unknown rather than enabling a tutorial.
                result.disabled = await asyncio.to_thread(game_hint_preferences.read, identity, game)
        except Exception:
            pass  # Unavailable storage cannot opt the player into a tutorial.
        finally:
            if _WRITES.get(key) is result.pending:
                _WRITES.pop(key)
            result.pending = None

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


# Only whole player requests can change unsolicited help for this match.
# A direct question can still ask for details without opting back in.
_PAUSE_HINTS = {
    "别剧透", "不要剧透", "这局别剧透", "先别提示了", "别给提示了", "不要提示了", "别告诉我答案",
    "別劇透", "不要劇透", "這局別劇透", "先別提示了", "別給提示了", "不要提示了", "別告訴我答案",
    "no spoilers", "no spoilers please", "stop giving hints", "no more hints", "don't spoil it",
    "ネタバレしないで", "ヒントはもういい", "스포하지 마", "힌트 그만 줘", "без спойлеров",
    "больше не подсказывай", "sem spoilers", "pare de dar dicas", "sin spoilers", "no me des más pistas",
}
_RESUME_HINTS = {
    "可以提示了", "恢复提示", "可以給提示了", "恢復提示", "resume hints", "hints are okay now",
    "ヒントを再開して", "다시 힌트 줘", "снова подсказывай", "volte a dar dicas", "vuelve a darme pistas",
}


def action(state, line: str) -> Literal["pause", "resume", "disable", "default"] | None:
    """A persistent choice is only a proposal. Do not touch the preference here."""
    if (state["game_type"] != "badminton" or line.splitlines() != [line]
            or re.search("[?¿]", unicodedata.normalize("NFKC", line))):
        return None
    phrase = normalize(line)
    if phrase in _AUTOMATIC_HINTS:
        return "disable" if _AUTOMATIC_HINTS[phrase] else "default"
    if phrase in _PAUSE_HINTS:
        return "pause"
    if phrase in _RESUME_HINTS:
        return "resume"
    return None


def apply(owner, state, command, current) -> _Choice | None:
    """Apply a local pause, or a confirmed preference, to the original match."""
    games = owner.component("games")
    activation = state["_route_activation_id"]
    marker = activation, owner.input_revision
    if games.command != marker:
        games.command = marker
        if command in ("pause", "resume"):
            games.paused = activation if command == "pause" else None
        elif command in ("disable", "default"):
            disable = command == "disable"
            if choice(owner, state, change=disable, current=current) is None:
                games.choice = None
                if disable:
                    games.paused = activation
    return games.choice
