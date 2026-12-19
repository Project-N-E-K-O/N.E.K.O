"""Per-turn game decisions. The model names an operation, never a game or a score."""

from __future__ import annotations

import asyncio
import math
import time

from utils.locale_text import get_locale_text

from . import game_handbook, game_hint, game_issue, install_game
from .intent import Offer


def _clock(turn, games, guess, *, ready_only=False):
    """Keep the original phase and break clocks. No prediction of a finish."""
    reviews = turn.owner.component("reviews")
    if not reviews or games.guess is not guess or not guess.conflict:
        return None
    issue = game_issue.from_game(guess.conflict)
    if issue is None:
        return None
    if ready_only:
        item = reviews._reviews.get("game_time")
        if item is None or not reviews.valid(item) or not item.issue.matches(issue):
            item = None
        # A live comparison remains a valid subject even when its cached
        # judgment is gone. Never start new reasoning on this read-only path.
        reviews._select(item, issue)
    else:
        item = reviews.offer(issue, source="expression")
    if item is not None:
        from .review_input import advice_text

        message = advice_text(reviews.read(item))
        if message:
            return message
    left = game_issue.live_remaining(guess.conflict)
    if left is not None:
        return f"⏳ {math.ceil(left[0])} s · 🎮 ≤ {math.ceil(left[1])} s"
    return None


def drawing_clock(manager, session, text, *, voice):
    """Bind to the server's live phase before the existing drawing classifier runs."""
    from . import expression, runtime, settings

    owner = getattr(manager, "_role_runtime", None)
    if owner is None or not owner.current() or not settings.deliberation_enabled():
        return None
    games = owner.component("games")
    reviews = owner.component("reviews")
    state = install_game._live(manager.lanlan_name)
    guess = games.guess if games else None
    if (not state or state["game_type"] != "drawing_guess" or not reviews or not guess
            or state.get("session_id") != session.get("session_id")
            or guess.scene != f"{state['_route_activation_id']}/{session.get('round_id')}"
            or not guess.conflict or not game_issue.from_game(guess.conflict)):
        return None
    runtime.interrupt(manager)
    turn = expression.Turn(owner, text, "voice" if voice else "text", owner.input_revision, can_read_advice=False)
    # Claim the existing subject before the drawing classifier can yield. This
    # is not a second expression turn and must not enqueue any new reasoning.
    reviews.begin_input()
    previous = reviews.last_question("game_time")
    socket = getattr(manager, "websocket", None)

    def read(action):
        if (not turn.current() or getattr(manager, "websocket", None) is not socket
                or (not text.startswith("/") and not settings.intent_enabled())
                or install_game._live(manager.lanlan_name) is not state or not settings.deliberation_enabled()
                or (action == "review_follow" and (not previous or previous.key != guess.conflict.evidence_key))):
            return None
        return _clock(turn, games, guess, ready_only=True)

    return read


def _scoreline(fact):
    if "game" in fact:
        return f'{fact["score"]["player"]} : {fact["score"]["ai"]}'
    return f'{fact["score"]} : {fact["opponent_score"]}'


def _invite(turn):
    work = turn.owner.component("work")
    if work is None or work.mode == "game" or not work.can_leave_work():
        return None
    revision = work.revision
    socket = getattr(turn.owner.manager, "websocket", None)

    async def apply(action, args, source):
        if (source == "request" and action == "game_invite" and args == {}
                and turn.current() and work.revision == revision
                and install_game._live(turn.owner.manager.lanlan_name) is None
                and getattr(turn.owner.manager, "websocket", None) is socket
                and work.can_leave_work()):
            work.select("game", invited=True)

    return Offer({"game_invite": "Invite companion to play together now, not a discussion."}, "", apply)


def capture(turn) -> Offer | None:
    owner = turn.owner
    games = owner.component("games")
    if games is None or not turn.current():
        return None
    manager = owner.manager
    name = manager.lanlan_name
    state = install_game._live(name)
    if games.ingress is not None and games.ingress != (turn.revision, games.scene(state or {})):
        return None
    if not state:
        return _invite(turn)
    game, activation, mode = state["game_type"], state["_route_activation_id"], state.get("mode")
    language = install_game._language(manager)
    sock = getattr(manager, "websocket", None)
    expires = time.monotonic() + install_game._GAME.ttl
    snapshot = state.get("last_state")
    live = install_game._score(game, snapshot, last=False)
    last = install_game._score(game, snapshot, last=True)
    sequence = snapshot.get("seq") if game not in install_game._GAMES and (live or last) else None
    guess = games.guess
    topics = game_handbook.topics(game, mode)
    target = games.handbook.target(owner, state, language)
    options, slots = {}, {}
    context = game if game in install_game._GAMES else "game"
    if live:
        options["game_score"] = "Ask for this live round's score."
    if last:
        options["game_last"] = "Recall or draw on verified details of the last completed round, including its result."
    if game == "drawing_guess" and guess and guess.conflict and game_issue.from_game(guess.conflict):
        options["game_time"] = "Compare this live round's remaining limit with the timed break."
    if topics:
        options["game_guide"] = "One-off request for help with the current game."
        slots["game_guide"] = {"topic": "|".join(sorted(topics | {"light"})) + ". light means a clue only."}
    if game == "badminton":
        options["game_hints"] = "Change unsolicited hints, not a request for help."
        allowed = "pause|resume" if turn.source == "voice" else "pause|resume|disable|default"
        slots["game_hints"] = {"choice": allowed + ". pause/resume this round. Persistent choices require explicit future intent."}
    books = {"open", "read", "hint"}
    if game in ("badminton", "soccer") and turn.source == "text":
        if target is not None:
            books.add("save" if target[5] == "open" else "forget")
            context += f"; tutorial {target[5]}"
        options["game_book"] = "Manage the displayed game tutorial or saved game notes."
        slots["game_book"] = {"operation": "|".join(sorted(books)) + ". open tutorial, read/hint saved notes."}
    if not options:
        return None

    def current():
        return (turn.current() and getattr(manager, "websocket", None) is sock
                and install_game._live(name) is state and state.get("game_type") == game
                and state.get("_route_activation_id") == activation and state.get("mode") == mode
                and install_game._language(manager) == language)

    applied = False

    async def apply(action, args, source):
        nonlocal applied
        if (applied or source != "request" or action not in options or type(args) is not dict
                or args.keys() != slots.get(action, {}).keys() or not current()
                or any(type(v) is not str for v in args.values())):
            return None
        applied = True
        if action == "game_hints":
            choice = args["choice"]
            if choice in game_hint.COMMANDS and (turn.source == "text" or choice in ("pause", "resume")):
                await install_game.execute(owner, state, "hints", choice)
        elif action == "game_book":
            op = args["operation"]
            if op in books:
                await install_game.execute(owner, state, "handbook", op,
                                           target=target if op in ("save", "forget") else None)
        elif action == "game_time":
            return _clock(turn, games, guess)
        elif games.read_revision != turn.revision and time.monotonic() < expires:
            if action in ("game_score", "game_last"):
                def unchanged():
                    latest = state.get("last_state")
                    return (current() and time.monotonic() < expires
                            and install_game._score(game, latest, last=bool(last)) == (live or last)
                            and (sequence is None or latest["seq"] == sequence))

                if unchanged() and not await games.supply(turn, state, {"game_observation": live or last}, sequence):
                    if unchanged():
                        return _scoreline(live or last)
            elif action == "game_guide":
                topic = args["topic"]
                page = game_handbook.resolve(game, mode, language, topic)
                if page is not None and not await games.supply(turn, state, {"gameTutorial": page}):
                    if not current() or time.monotonic() >= expires:
                        return None
                    if "text" in page:
                        return page["text"]
                    if topic == "light":
                        label = await asyncio.to_thread(
                            get_locale_text, language, "companionSession.gameHandbook.hint", "",
                        )
                        if current() and time.monotonic() < expires:
                            return label or None
        return None

    # New rounds and a verified result are distinct opportunities. Neither
    # heartbeat updates nor intermediate score changes start another one.
    scene = guess.scene if game == "drawing_guess" and guess else None
    shown = games.handbook.shown
    event = ("game", activation, game, scene, last is not None, shown[0] if shown else None)
    return Offer(options, context, apply, slots=slots, focus=True, event=event, target=event,
                 bound=lambda: current() and games.handbook.shown is shown and games.guess is guess)
