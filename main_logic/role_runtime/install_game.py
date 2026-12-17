"""Project live game facts into turns that can read them. Only typed commands change hints."""

from __future__ import annotations

import asyncio
import json
import time

from utils.game_followup import asks_current_score, asks_last_round
from utils.game_observation import valid_fact, valid_id
from utils.game_route_state import _get_active_game_route_state
from utils.language_utils import normalize_language_code

from . import expression, game_handbook, game_hint, game_library
from .partitions import Partition
from .sessions import SessionError

_GAME = Partition("game", priority=0, ttl=4, max_bytes=1024)
_GAMES = frozenset({"soccer", "badminton", "air-basketball"})


def _language(manager):
    return normalize_language_code(getattr(manager, "user_language", None) or "en", format="full")


def _live(name):
    state = _get_active_game_route_state(name)
    if (not state or state.get("game_started") is not True or state.get("_exit_flow_started")
            or not valid_id(state.get("game_type")) or not valid_id(state.get("_route_activation_id"))):
        return None
    # A route can remain mounted after a hidden game stops reporting.
    at = state.get("last_heartbeat_at")
    if type(at) not in (int, float) or not 0 <= time.time() - at < _GAME.ttl:
        return None
    return state


def _score(game, snapshot, *, last):
    if type(snapshot) is not dict:
        return None
    if game in _GAMES:
        # Partial frames and ordinary chats cannot establish a result.
        score = snapshot.get("score")
        if (last or type(score) is not dict
                or not all(type(score.get(k)) is int and 0 <= score[k] <= 99999 for k in ("player", "ai"))):
            return None
        return {"game": game, "score": {"player": score["player"], "ai": score["ai"]}}

    # A plugin's local v1 event supplies structured numbers only. Its name,
    # transport fields, extra state and free text are never part of the answer.
    fact = snapshot.get("fact")
    if (snapshot.get("type") != "game_observation" or type(snapshot.get("version")) is not int
            or snapshot["version"] != 1 or type(snapshot.get("seq")) is not int or snapshot["seq"] < 0
            or not valid_fact(fact) or (fact["phase"] == "finished") != last):
        return None
    return dict(fact)


def _prepare(turn: expression.Turn) -> expression.Reader | None:
    if not turn.can_read_advice or not 0 < len(turn.text) <= 120:
        return None
    owner = turn.owner
    name = owner.manager.lanlan_name
    state = _live(name)
    if state is None:
        return None
    game = state["game_type"]
    activation = state["_route_activation_id"]
    mode = state.get("mode")
    language = _language(owner.manager)
    last = asks_last_round(turn.text)
    sequence = None
    if turn.source == "text" and game_hint.apply(owner, state, turn.text):
        payload = {"game_reaction": {"hints": False, "spoilers": False, "claim_preference_saved": False}}
    elif last or asks_current_score(turn.text):
        snapshot = state.get("last_state")
        fact = _score(game, snapshot, last=last)
        if not fact:
            return None
        if game not in _GAMES:
            sequence = snapshot["seq"]
        payload = {"game_observation": fact}
    else:
        fact = game_handbook.page(game, mode, language, turn.text)
        if not fact:
            return None
        payload = {"gameTutorial": fact}

    expires = time.monotonic() + _GAME.ttl

    def read():
        if (not turn.current() or time.monotonic() >= expires or _live(name) is not state
                or state.get("_route_activation_id") != activation or state.get("game_type") != game
                or state.get("mode") != mode or _language(owner.manager) != language):
            return None
        if "game_observation" in payload:
            # A heartbeat replaces the dictionary even when the score is unchanged.
            latest = state.get("last_state")
            if _score(game, latest, last=last) != payload["game_observation"]:
                return None
            if sequence is not None and latest["seq"] != sequence:
                return None
        # The request can be retried or abandoned. Never hold a branch while
        # waiting for the caller, and never publish the user's own input.
        try:
            with _GAME.work(owner, preemptible=True) as branch:
                rev = owner.kernel.publish(branch, payload, ttl=_GAME.ttl, expected_revision=0)
                observed = owner.kernel.read(owner.root, branch, revision=rev, max_bytes=_GAME.max_bytes)
                if observed and turn.current():
                    return json.dumps(observed, ensure_ascii=False, separators=(",", ":"))
        except SessionError:
            return None
        return None

    return read


class _Games:
    def __init__(self, owner):
        self.handbook = game_library.Handbook()
        self.guess = None
        self.paused = None
        self.command = None
        self.choice = None
        self.revoke = expression.register(owner, "games", _prepare, priority=60)

    async def aclose(self):
        if self.choice and self.choice.pending:
            await asyncio.shield(self.choice.pending)


async def aim_options(manager, state, event) -> dict:
    """Only enrich the already scheduled first long-aim reaction."""
    owner = getattr(manager, "_role_runtime", None)
    games = owner.component("games") if owner else None
    if games is None or not state or _live(manager.lanlan_name) is not state:
        return {}
    snapshot = event.get("currentState")
    elapsed = event.get("aim_duration")
    mode = state.get("mode")
    if (state["game_type"] != "badminton" or event.get("kind") != "long_aim"
            or type(elapsed) not in (int, float) or not 6 <= elapsed < 10
            or type(snapshot) is not dict or snapshot.get("game") != "badminton"
            or mode not in ("duel", "spectator") or event.get("mode") != mode or snapshot.get("mode") != mode):
        return {}
    activation = state["_route_activation_id"]
    choice = None if games.paused == activation else game_hint.choice(owner, state)
    if choice and choice.pending is not None:
        # This is an automatic background reaction only. An unknown preference
        # never grants an unsolicited hint. Cache a late read for the next cue.
        await asyncio.wait({choice.pending}, timeout=0.1)

    def read():
        if (not owner.current() or _live(manager.lanlan_name) is not state
                or state.get("_route_activation_id") != activation or state.get("mode") != mode):
            return None
        if (games.paused == activation or choice is None or games.choice is not choice
                or choice.disabled is not False):
            return '{"game_reaction":{"hints":false,"spoilers":false}}'
        return json.dumps({"gameTutorial": game_hint.charge_topic("badminton.startTutorial.charge")},
                          separators=(",", ":"))

    from main_logic.omni_offline_client import TurnContext

    options = {"turn_context": TurnContext(advice_locale=getattr(manager, "user_language", None))}
    expression.attach(options, read)
    return options


def install(owner) -> None:
    """The composition root calls this only for an opted-in role."""
    if owner.component("games") is None:
        owner.attach("games", _Games(owner))
        game_handbook.prime(_language(owner.manager))


async def try_local_read(owner, text: str, *, on_dispatch_attempted=None) -> bool:
    """Only whole, typed handbook commands may bypass a model request."""
    games = owner.component("games")
    if games is None or not (op := game_library.action(text)):
        return False
    manager = owner.manager
    state = _live(manager.lanlan_name)
    if not state or state["game_type"] not in ("badminton", "soccer"):
        return False
    game = state["game_type"]
    activation = state["_route_activation_id"]
    language = _language(manager)
    session = manager.session
    revision = owner.input_revision

    def current():
        return (owner.current() and owner.input_revision == revision and manager.session is session
                and _live(manager.lanlan_name) is state and state.get("game_type") == game
                and state.get("_route_activation_id") == activation and _language(manager) == language)

    await games.handbook.show(
        owner, state, op, language, current, on_dispatch_attempted=on_dispatch_attempted,
    )
    return True
