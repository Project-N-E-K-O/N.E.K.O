"""Project predicted game facts and execute verified commands within the owning round."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass

from utils.game_followup import asks_current_score, asks_last_round
from utils.game_observation import valid_fact, valid_id
from utils.game_route_state import _get_active_game_route_state, _route_heartbeat_expired, _route_liveness_at
from utils.language_utils import normalize_language_code

from . import expression, game_handbook, game_hint, game_library
from .partitions import Partition
from .runtime import SessionScope, interrupt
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
    # Page liveness follows the route. Each prepared reader has its own shorter deadline.
    now = time.time()
    if (state.get("heartbeat_enabled") is False or not 0 < _route_liveness_at(state) <= now
            or _route_heartbeat_expired(state, now)):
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


@dataclass
class _PendingFact:
    """Only the current reply can claim this result. Never wait for it."""

    revision: int
    scene: tuple
    expires: float
    payload: dict | None = None
    sequence: int | None = None
    requested: bool = False
    projected: asyncio.Event | None = None


def _prepare(turn: expression.Turn) -> expression.Reader | None:
    if not turn.can_read_advice or not turn.text:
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
    games = owner.component("games")
    ready = _PendingFact(turn.revision, games.scene(state), time.monotonic() + _GAME.ttl)
    last = asks_last_round(turn.text)
    # Preparing model context must not commit commands, including for mixed input.
    if last or asks_current_score(turn.text):
        snapshot = state.get("last_state")
        fact = _score(game, snapshot, last=last)
        if fact:
            ready.payload = {"game_observation": fact}
            if game not in _GAMES:
                ready.sequence = snapshot["seq"]
    else:
        fact = game_handbook.page(game, mode, language, turn.text)
        if fact:
            ready.payload = {"gameTutorial": fact}
    if ready.payload is None:
        from . import settings

        if not settings.intent_enabled():
            return None
    games.pending_fact = ready

    from main_logic.omni_offline_client._turn_context import AdviceProjection

    def read(available):
        ready.requested = True
        try:
            return project(available)
        finally:
            if ready.projected is not None:
                ready.projected.set()

    def project(available):
        payload = ready.payload
        if (not payload or not turn.current() or time.monotonic() >= ready.expires or _live(name) is not state
                or state.get("_route_activation_id") != activation or state.get("game_type") != game
                or state.get("mode") != mode or _language(owner.manager) != language):
            return None
        if "game_observation" in payload:
            # A heartbeat replaces the dictionary even when the score is unchanged.
            latest = state.get("last_state")
            observed = payload["game_observation"]
            if _score(game, latest, last=observed.get("phase") == "finished") != observed:
                return None
            if ready.sequence is not None and latest["seq"] != ready.sequence:
                return None
        # The request can be retried or abandoned. Never hold a branch while
        # waiting for the caller, and never publish the user's own input.
        try:
            with _GAME.work(owner, preemptible=True) as branch:
                rev = owner.kernel.publish(branch, payload, ttl=_GAME.ttl, expected_revision=0)
                observed = owner.kernel.read(owner.root, branch, revision=rev, max_bytes=_GAME.max_bytes)
                if observed and turn.current():
                    line = json.dumps(observed, ensure_ascii=False, separators=(",", ":"))
                    # Keep the local receipt when recall leaves too little room.
                    if len(line.encode("utf-8")) <= available:
                        games.read_revision = turn.revision
                        return line
        except SessionError:
            return None
        return None

    return AdviceProjection(read)


class _Games:
    def __init__(self, owner):
        self.owner = owner
        self.ingress = None
        self.handbook = game_library.Handbook()
        self.guess = None
        self.paused = None
        self.command = None
        self.read_revision = None
        self.pending_fact = None
        self.choice = None
        self.revoke = expression.register(owner, "games", _prepare, priority=60)

    async def supply(self, turn, state, payload, sequence=None):
        """Only the background receipt waits. The prompt reader stays synchronous."""
        pending = self.pending_fact
        if (not turn.can_read_advice or pending is None or pending.requested
                or pending.revision != turn.revision or pending.scene != self.scene(state)
                or time.monotonic() >= pending.expires):
            return False
        pending.payload = payload
        pending.sequence = sequence
        pending.projected = asyncio.Event()
        try:
            # A different subject may win, or the prompt may have no room at
            # all. Leave time for the local card within the original fact TTL.
            async with asyncio.timeout(min(0.5, pending.expires - time.monotonic())):
                await pending.projected.wait()
        except TimeoutError:
            # No projection in time. The caller may still deliver the local card.
            pass
        finally:
            pending.projected = None
            if self.read_revision != turn.revision:
                # A later retry must not repeat a fact handed to the card.
                pending.payload = None
        return self.read_revision == turn.revision

    def scene(self, state):
        """Only identity and timing, never the raw game state or chat history."""
        return (state.get("_route_activation_id"), state.get("game_type"), state.get("mode"),
                _language(self.owner.manager), id(getattr(self.owner.manager, "websocket", None)),
                self.guess.scene if self.guess else None)

    def interrupt(self):
        # Bind before any deferred dispatch. A fast restart may replace the round
        # before the intent worker even starts to take its snapshot.
        from . import settings

        self.ingress = self.pending_fact = None
        if settings.intent_enabled():
            state = _live(self.owner.manager.lanlan_name)
            self.ingress = (self.owner.input_revision, self.scene(state or {}))

    async def aclose(self):
        if self.choice and self.choice.pending:
            await asyncio.shield(self.choice.pending)


async def aim_options(manager, state, event) -> tuple[dict, Callable[[], bool] | None]:
    """Prepare a long-aim reaction and keep its delivery tied to this hint choice."""
    owner = getattr(manager, "_role_runtime", None)
    games = owner.component("games") if owner else None
    if games is None or not state or _live(manager.lanlan_name) is not state:
        return {}, None
    snapshot = event.get("currentState")
    elapsed = event.get("aim_duration")
    mode = state.get("mode")
    kind = event.get("kind")
    if (state["game_type"] != "badminton" or kind not in ("long_aim", "very_long_aim")
            or type(elapsed) not in (int, float) or not 6 <= elapsed < float("inf")
            or type(snapshot) is not dict or snapshot.get("game") != "badminton"
            or mode not in ("duel", "spectator") or event.get("mode") != mode or snapshot.get("mode") != mode):
        return {}, None
    activation = state["_route_activation_id"]
    command = games.command
    choice = None if games.paused == activation else game_hint.choice(owner, state)
    if choice and choice.pending is not None:
        # This is an automatic background reaction only. An unknown preference
        # never grants an unsolicited hint. Cache a late read for the next cue.
        await asyncio.wait({choice.pending}, timeout=0.1)

    def same_match():
        return (owner.current() and _live(manager.lanlan_name) is state
                and state.get("_route_activation_id") == activation and state.get("mode") == mode)

    def current():
        # A later hint command supersedes this reply even if the old setting is restored.
        return same_match() and games.command == command

    def hints_allowed():
        # Never volunteer a hint while this input may be revoking it.
        pending = getattr(owner.component("expression"), "intent_task", None)
        return ((pending is None or pending.done()) and games.paused != activation and choice is not None
                and games.choice is choice and choice.disabled is False)

    # A delayed frame can emit both events after ten seconds. Guard both
    # responses, but only the first window can add a tutorial.
    tutorial = kind == "long_aim" and elapsed < 10
    if not tutorial and hints_allowed():
        return {}, current

    def read():
        if not same_match():
            return None
        if not tutorial or not hints_allowed():
            return '{"game_reaction":{"hints":false,"spoilers":false}}'
        return json.dumps({"gameTutorial": game_hint.charge_topic("badminton.startTutorial.charge")},
                          separators=(",", ":"))

    from main_logic.omni_offline_client import TurnContext

    options = {"turn_context": TurnContext(advice_locale=getattr(manager, "user_language", None))}
    expression.attach(options, read)
    return options, current


def install(owner) -> None:
    """The composition root calls this only for an opted-in role."""
    if owner.component("games") is None:
        owner.attach("games", _Games(owner))
        game_handbook.prime(_language(owner.manager))


async def try_routed_text(owner, state, message: dict) -> bool:
    """Game takeover claims composer text before the ordinary streaming handler."""
    from services.chat_sync.source import is_chat_input_source

    manager = owner.manager
    interrupt(manager)
    text = message.get("data")
    session = getattr(manager, "session", None)
    if (not isinstance(text, str) or not is_chat_input_source(message.get("source"))
            or message.get("input_kind") not in (None, "", "text")
            or message.get("memory_text") not in (None, "", text)
            or message.get("sticker_items") or message.get("attachments")
            or getattr(manager, "_pending_sticker_items", None)
            or getattr(session, "_pending_images", None) or getattr(session, "_pending_plugin_images", None)
            or not owner.current()):
        return False
    if await try_local_read(owner, text, route=state, request_id=message.get("request_id")):
        return True
    dispatch_routed(owner, state, text, "text")
    return False


def dispatch_routed(owner, state, text, source):
    """The game owns this accepted input. The main text pipeline won't see it."""
    if (owner is None or not owner.current() or _live(owner.manager.lanlan_name) is not state
            or not text.strip() or text.lstrip().startswith("/neko ")):
        return
    from . import settings
    if settings.intent_enabled():
        from .intent_routing import dispatch
        dispatch(expression.Turn(owner, text, source, owner.input_revision, can_read_advice=False), domain="game")


async def try_local_read(owner, text: str, *, on_dispatch_attempted=None, route=None, request_id=None) -> bool:
    """Handle local guides and hint choices for both ordinary and game-owned text."""
    if not isinstance(text, str) or len(text) > 64 or len(text.splitlines()) != 1:
        return False
    words = text.casefold().split()
    if len(words) != 3 or words[0] != "/neko":
        return False
    group, action = words[1:]
    if not ((group == "handbook" and action in game_library.COMMANDS)
            or (group == "hints" and action in game_hint.COMMANDS)):
        return False
    state = _live(owner.manager.lanlan_name)
    if state is None or (route is not None and route is not state):
        return False
    return await execute(owner, state, group, action, route=route, request_id=request_id,
                         on_dispatch_attempted=on_dispatch_attempted)


async def execute(owner, state, group, action, *, target=None, route=None, request_id=None,
                  on_dispatch_attempted=None):
    """One delivery and write path for local commands and accepted decisions."""
    games = owner.component("games")
    manager = owner.manager
    if (games is None or not owner.current() or _live(manager.lanlan_name) is not state
            or state["game_type"] not in ("badminton", "soccer")):
        return False
    op = action if group == "handbook" and action in game_library.COMMANDS else None
    choice_scope = game_hint.apply(owner, state, action) if group == "hints" else None
    if not op and choice_scope is None:
        return False
    if choice_scope is not None and callable(on_dispatch_attempted):
        # The choice is already in effect or queued. A cancelled notice must not replay it.
        on_dispatch_attempted()

    game = state["game_type"]
    activation = state["_route_activation_id"]
    language = _language(manager)
    scope = SessionScope(owner)
    revision, generation = owner.input_revision, owner.reload_generation
    socket = getattr(manager, "websocket", None)

    from utils.locale_text import get_locale_text

    def same_turn():
        return scope.current(owner, revision, generation) and getattr(manager, "websocket", None) is socket

    def same_match():
        return (same_turn() and _live(manager.lanlan_name) is state and state.get("game_type") == game
                and state.get("_route_activation_id") == activation)

    def current():
        return same_match() and _language(manager) == language

    if route is not None:
        await manager.send_user_activity()
    attempted = False
    if op:
        attempted = await games.handbook.show(
            owner, state, op, language, current, target=target, on_dispatch_attempted=on_dispatch_attempted,
        )
    elif same_match():
        selection = games.choice
        persistent = choice_scope == "persistent"

        def same_choice():
            return same_match() and (not persistent or games.choice is selection)

        def notice_language():
            # Status toasts can use a different language from the character's dialogue.
            return getattr(manager, "_conversation_render_language", None) or _language(manager)

        async def notice(key):
            path = "companionSession.gameHandbook." + key
            locale = notice_language()
            label = await asyncio.to_thread(get_locale_text, locale, path, "")
            # Refresh the wording once if the UI changed during lookup. Language
            # does not invalidate a save result. Never replay the write or notice.
            latest = notice_language()
            if latest != locale and same_choice():
                label = await asyncio.to_thread(get_locale_text, latest, path, label)
            if label and same_choice():
                if key == "hintNotSaved":
                    await manager.send_status(label, message_key=path)
                else:
                    await manager.send_status(label)
                return True
            return False

        async def failed():
            await notice("hintNotSaved")

        if persistent and (selection is None or (selection.pending is None and selection.disabled is None)):
            attempted = await notice("hintNotSaved")
        else:
            attempted = await notice("hintChoice")
            # A fast write can finish during the acknowledgement. Register
            # only after it, so an error can never precede its acceptance.
            if persistent and same_choice():
                if selection.pending is not None:
                    selection.on_failure = failed
                elif selection.disabled is None:
                    await failed()

    # A game or language change can invalidate the card while the original
    # chat turn still needs feedback. Never replay a claimed command in a new game.
    if not attempted and same_turn():
        label = await asyncio.to_thread(
            get_locale_text, _language(manager), "companionSession.gameHandbook.interrupted", "",
        )
        if label and same_turn():
            await manager.send_status(label)
    # Ordinary streaming closes its own user turn. System cards never start one.
    if route is not None and same_turn():
        await manager._emit_agent_callback_turn_end(request_id)
    return True
