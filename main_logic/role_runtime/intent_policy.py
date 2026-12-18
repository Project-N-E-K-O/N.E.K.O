"""Confirmation policy for semantic actions. Explicit commands bypass this route."""

from __future__ import annotations

from main_logic.companion_feedback import valid_decision
from utils.locale_text import get_locale_text

from . import intent_life, intent_review, intent_stage, intent_work
from .expression import Turn


def _require(valid):
    if not valid:
        # A missing target or an invalid operation must never mean "go ahead".
        raise ValueError("Invalid or unavailable intent action")


def _bookmark(turn, action, args, ask):
    desk = turn.owner.component("work")
    _require(desk is not None and desk.mode == "work")
    note = desk.timer.bookmark
    active = note is not None and note.current(desk)
    if action == "bookmark_save":
        _require(not active and args.keys() == {"fragment"} and type(args["fragment"]) is str)
        return None  # The writer also requires a unique input span and an empty slot.
    _require(active)
    if action in ("bookmark_read", "bookmark_clear"):
        _require(not args)
        return ask("bookmarkClear") if action == "bookmark_clear" else None
    _require(not note.dismissed and args.keys() == {"operation"})
    op = args["operation"]
    if action == "bookmark_hint":
        _require(op in ("hint", "next_step", "stuck"))
        return None
    _require(action == "bookmark_reminder")
    if op in ("remind", "on-stuck"):
        return None
    if op == "dismiss":
        return ask("bookmarkDismiss")
    if op == "cancel-stuck":
        _require(note.on_stuck)
        return ask("bookmarkStuck")
    _require(op == "cancel" and (note.reminder is not None or note.on_stuck))
    return ask("bookmarkCancel")


def _stage(turn, action, args, ask, label):
    _require(intent_stage._valid(action, args))
    if action in ("stage_read", "stage_compare"):
        return None
    stage = turn.owner.component("stage")
    _require(turn.source == "text" and stage is not None and stage.life.desk.mode == "work")
    work = stage.life.settled_draft()
    _require(work and work.goal and not work.complete and work.kind in ("journal", "cover"))
    title = label("album.story" if work.kind == "journal" else "album.cover")
    if action == "stage_adopt":
        _require(not work.goal.pending)
        return ask("stageAdopt", work=title, stage=work.goal.stage + 1)
    _require(work.goal.pending)
    if action == "stage_cancel":
        return ask("stageCancel", work=title, stage=work.goal.target)
    _require(action == "stage_budget" and work.budget is not None)
    if args["op"] == "clear":
        _require(work.budget.minutes is not None)
        return ask("budgetClear", work=title, stage=work.goal.target)
    return ask("budgetSet", work=title, stage=work.goal.target, minutes=args["minutes"])


def _life(turn, action, args, ask, label):
    if action == "life_read":
        _require(args.keys() == {"target"} and args["target"] in (*intent_life._READS, *intent_life._PAIRS))
        return None
    studio = turn.owner.component("life")
    _require(turn.source == "text" and studio is not None and not studio._closed and studio.desk.mode != "game")
    if action == "life_choose":
        _require(args.keys() == {"kind"} and args["kind"] in intent_life._KINDS)
        return None  # The previous draft remains available.
    title = None
    if action == "life_feedback":
        sample = studio.shown_cover(turn)
        _require(sample is not None and args.keys() <= {"palette", "future_title", "separate_text"}
                 and type(args.get("separate_text", False)) is bool)
        value = args.get("palette")
        _require(value in (*intent_life._COLORS, "same"))
        if "future_title" in args:
            title = args["future_title"]
            _require(title in ("gentle", "playful"))
        if value != "same" or title:
            _require(sample.draft is None)
        if value == "same":
            value = sample.palette
        _require(value in intent_life._COLORS)
        overwrite = sample.draft is not None or sample.previous is not None
    else:
        _require(action == "life_prefer" and all(type(v) is str for v in args.values())
                 and args.get("field") != "style" and intent_life._preference(args))
        field, value = args["field"], args["value"]
        if args["scope"] == "future":
            name = label("studio." + field)
            if value == "clear":
                return ask("prefClear", field=name)
            key = {"cover": "album.cover", "journal": "album.story"}.get(value, "studio." + value)
            return ask("prefSet", field=name, value=label(key))
        if value == "clear":
            return ask("nextClear")
        # A different active hobby can still have a cover draft on the shelf.
        # Only the studio's published snapshot can prove that the slot is empty.
        overwrite = studio.last_cover_state() != (None, None)
    color = label("studio." + value)
    if title:
        return ask("coverAndTitle", value=color, style=label("studio." + title))
    return ask("nextSet", value=color) if overwrite else None


def _game(turn, action, args, ask, label):
    from . import install_game

    owner = turn.owner
    manager = owner.manager
    state = install_game._live(manager.lanlan_name)
    _require(state and state.get("game_type") in ("soccer", "badminton"))
    game = state["game_type"]
    if action == "game_hints":
        _require(game == "badminton" and args.keys() == {"choice"})
        if args["choice"] in ("pause", "resume"):
            return None
        _require(turn.source == "text" and args["choice"] in ("disable", "default"))
        return ask("disableHints" if args["choice"] == "disable" else "resetHints")
    _require(action == "game_book" and game in ("badminton", "soccer") and turn.source == "text"
             and args.keys() == {"operation"})
    op = args["operation"]
    if op in ("open", "read", "hint"):
        return None
    games = owner.component("games")
    _require(games and op in ("save", "forget"))
    target = games.handbook.target(owner, state, install_game._language(manager))
    _require(target is not None and ((op == "save" and target[5] == "open")
                                     or (op == "forget" and target[5] in ("saved", "read"))))
    return ask("bookSave" if op == "save" else "bookForget", game=label("gameHandbook.source_" + game))


def confirmation(turn: Turn, action: str, args: dict) -> str | None:
    """Return a question or allow a temporary/read-only action. Raise on invalid input.

    Check again after a response. Only the captured domain can execute and verify
    that its actual target hasn't been replaced. Never include model free text.
    """
    _require(turn.current() and type(action) is str and type(args) is dict)
    language = getattr(turn.owner.manager, "user_language", None)

    def label(key):
        text = get_locale_text(language, "companionSession." + key, "")
        _require(text.strip())
        return text

    def ask(key, **fields):
        text = label("intentConfirm." + key).format(**fields)
        _require(0 < len(text) <= 512)
        return text

    if action == "work_length":
        _require(args.keys() == {"length"} and args["length"] in ("brief", "natural", "expanded", "default"))
        return ask("length", value=label("intentConfirm." + args["length"]))
    if action.startswith("bookmark_"):
        return _bookmark(turn, action, args, ask)
    if action.startswith("stage_"):
        return _stage(turn, action, args, ask, label)
    if action.startswith("life_"):
        return _life(turn, action, args, ask, label)
    if action in ("game_hints", "game_book"):
        return _game(turn, action, args, ask, label)
    if action == "work_feedback":
        _require("source" not in args and valid_decision({"source": "request", **args}))
    elif action == "work_timer":
        _require(intent_work._timer_args(args) is not None)
    elif action in ("work_start", "work_leisure", "game_invite", "game_score", "game_last", "game_time",
                    "review_withdraw", "review_follow", "viewing_invite", "viewing_replay", "viewing_position"):
        _require(not args)
    elif action == "game_guide":
        _require(args.keys() == {"topic"} and type(args["topic"]) is str)
    elif action == "review_stage":
        _require(args.keys() == {"kind"} and args["kind"] in intent_review.REVIEW_KINDS)
    elif action == "review_time":
        from .time_question import from_decision
        _require(from_decision(args) is not None)
    else:
        raise ValueError("Unknown intent action")
    return None
