"""Project live game facts and confirm lasting changes in their original match."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable

from utils.game_followup import asks_current_score, asks_last_round
from utils.game_observation import valid_fact, valid_id
from utils.game_route_state import _get_active_game_route_state, _route_heartbeat_expired, _route_liveness_at
from utils.language_utils import normalize_language_code

from . import action_confirm, actions, expression, game_handbook, game_hint, game_library, settings
from .partitions import Partition
from .runtime import interrupt
from .sessions import SessionError

_GAME = Partition("game", priority=0, ttl=4, max_bytes=1024)
_GAMES = frozenset({"soccer", "badminton", "air-basketball"})


def _language(manager):
    return normalize_language_code(getattr(manager, "user_language", None) or "en", format="full")


def _live(name, game=None):
    state = _get_active_game_route_state(name, game)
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
    # Preparing model context must not commit commands, including for mixed input.
    if last or asks_current_score(turn.text):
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
        return (games.paused != activation and choice is not None
                and games.choice is choice and choice.disabled is False)

    # A delayed frame can emit both events after ten seconds. Guard both
    # responses. Only an explicit opt-in adds a tutorial in the first window.
    tutorial = kind == "long_aim" and elapsed < 10 and settings.full_enabled()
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
    """Install game readers once per active role."""
    if owner.component("games") is None:
        owner.attach("games", _Games(owner))
        game_handbook.prime(_language(owner.manager))


async def try_routed_text(owner, state, message: dict) -> bool:
    """Game takeover claims composer text before the ordinary streaming handler."""
    from services.chat_sync.source import is_chat_input_source

    manager = owner.manager
    text = message.get("data")
    chat_input = isinstance(text, str) and bool(text.strip()) and is_chat_input_source(message.get("source"))
    interrupt(manager, source="direct" if chat_input else "synthetic")
    session = getattr(manager, "session", None)
    if (not chat_input
            or message.get("input_kind") not in (None, "", "text")
            or message.get("memory_text") not in (None, "", text)
            or message.get("sticker_items") or message.get("attachments")
            or getattr(manager, "_pending_sticker_items", None)
            or getattr(session, "_pending_images", None) or getattr(session, "_pending_plugin_images", None)
            or not owner.current()):
        return False
    return await try_local_read(owner, text, route=state, request_id=message.get("request_id"))


async def try_local_read(owner, text: str, *, on_dispatch_attempted=None, route=None, request_id=None) -> bool:
    """Handle local guides and hint choices for both ordinary and game-owned text."""
    games = owner.component("games")
    if games is None:
        return False
    manager = owner.manager
    state = _live(manager.lanlan_name)
    if (not state or state["game_type"] not in ("badminton", "soccer")
            or (route is not None and route is not state)):
        return False
    op = game_library.action(text)
    hint = None if op else game_hint.action(state, text)
    if not op and hint is None:
        return False

    from utils.locale_text import get_locale_text
    from .install_life import profile

    game = state["game_type"]
    activation = state["_route_activation_id"]
    mode = state.get("mode")
    language = _language(manager)
    ticket = actions.capture(manager, f"game.handbook.{op}" if op else "game.hints")
    socket = getattr(manager, "websocket", None)
    session = getattr(manager, "session", None)

    def same_turn():
        return (ticket.owner is owner and ticket.current() and getattr(manager, "websocket", None) is socket
                and getattr(manager, "session", None) is session)

    def same_match():
        # The hint writer also rechecks this synchronously. Look up the exact
        # route slot without iterating the event loop's active game registry.
        return (same_turn() and _live(manager.lanlan_name, game) is state and state.get("game_type") == game
                and state.get("_route_activation_id") == activation and state.get("mode") == mode)

    def current():
        return same_match() and _language(manager) == language

    async def interrupted():
        if same_turn():
            label = await asyncio.to_thread(
                get_locale_text, _language(manager), "companionSession.gameHandbook.interrupted", "",
            )
            if label and same_turn():
                await manager.send_status(label)

    controller = action_confirm.Controller(manager)

    async def confirm(key, apply):
        identity = profile(owner)

        def question():
            prompt = get_locale_text(language, "companionSession.intentConfirm." + key, "")
            if op is not None:
                title = get_locale_text(language, "companionSession.gameHandbook.source_" + game, "")
                return prompt.format(game=title) if title else ""
            return prompt

        def valid():
            # Sample the original control grant last, after the state checks.
            return current() and profile(owner) == identity and controller.current(manager)

        async def execute():
            if not valid() or not ticket.claim():
                return False
            completed = False
            try:
                completed = await apply(valid)
                return completed
            finally:
                ticket.finish("done" if completed else "failed")

        prompt = await asyncio.to_thread(question)
        return valid() and action_confirm.offer(
            owner, prompt, execute, current=valid, on_unavailable=interrupted, controller=controller,
        )

    local = hint in ("pause", "resume")
    if hint is not None and callable(on_dispatch_attempted):
        on_dispatch_attempted()
    if local and same_match() and ticket.claim():
        # This-round controls still take effect before any socket wait.
        game_hint.apply(owner, state, hint, same_match)

    if route is not None:
        await manager.send_user_activity()
    attempted = False
    if op:
        attempted = await games.handbook.show(
            owner, state, op, language, current, confirm=confirm, interrupted=interrupted,
            on_dispatch_attempted=on_dispatch_attempted,
        )
    elif same_match():
        if local:
            attempted = await _notice(manager, "hintChoice", same_match)
        else:
            async def set_preference(valid):
                selection = game_hint.apply(owner, state, hint, valid)

                def same_choice():
                    # A changed render language can still report this write.
                    return same_match() and controller.current(manager) and games.choice is selection

                if selection is not None:
                    await _notice(manager, "hintChoice", same_choice)
                    if selection.pending is not None:
                        await asyncio.shield(selection.pending)
                    if selection.saved:
                        return True
                await _notice(manager, "hintNotSaved", same_choice)
                return False

            attempted = await confirm("disableHints" if hint == "disable" else "resetHints", set_preference)

    if not attempted:
        await interrupted()
    # Ordinary streaming closes its own user turn. System cards never start one.
    if route is not None and same_turn():
        await manager._emit_agent_callback_turn_end(request_id)
    if local:
        ticket.finish("done")
    return True


async def _notice(manager, key, current):
    from utils.locale_text import get_locale_text

    def notice_language():
        return getattr(manager, "_conversation_render_language", None) or _language(manager)

    path = "companionSession.gameHandbook." + key
    locale = notice_language()
    label = await asyncio.to_thread(get_locale_text, locale, path, "")
    latest = notice_language()
    if latest != locale and current():
        label = await asyncio.to_thread(get_locale_text, latest, path, label)
    if label and current():
        if key == "hintNotSaved":
            await manager.send_status(label, message_key=path)
        else:
            await manager.send_status(label)
        return True
    return False
