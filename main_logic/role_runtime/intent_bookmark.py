"""Offer actions for one local work bookmark without projecting any saved text."""

from __future__ import annotations

from . import settings, work_note
from .expression import Turn
from .intent import Offer


def _reminders(desk, note):
    """Only bind operations with a live target."""
    choices = {}
    interval = desk.timer.interval()
    if interval and interval.phase == "focus" and desk.timer.remind and note.reminder != interval.revision:
        choices["remind"] = "at the current focus deadline"
    if note.on_stuck:
        choices["cancel-stuck"] = "withdraw just the one-shot help"
    else:
        # Local execution explains a missing field without sharing the note.
        choices["on-stuck"] = "one clue when stuck"
    if note.reminder is not None or note.on_stuck:
        choices["cancel"] = "cancel bookmark reminders only"
    choices["dismiss"] = "disable all bookmark hints"
    return choices


def capture(turn: Turn) -> Offer | None:
    if not settings.intent_enabled():
        return None
    desk = turn.owner.component("work")
    if desk is None or desk.mode != "work" or not turn.current():
        return None
    note = work_note._active(desk)
    revision = desk.revision

    def current():
        return (settings.intent_enabled() and turn.current() and turn.owner.component("work") is desk
                and desk.mode == "work" and desk.revision == revision)

    if note is None:
        if turn.source != "text" or work_note.parse(turn.text, working=True) is not None:
            return None
        return _save_offer(turn.text, desk, current)

    options = {
        "bookmark_read": "Show this bookmark locally.",
        "bookmark_clear": "Delete the current work bookmark on a direct unambiguous instruction only.",
    }
    slots = {}
    hints = {}
    reminders = {}
    if not note.dismissed:
        hints = {"hint": "local clue", "next_step": "recorded next step only"}
        if note.on_stuck:
            hints["stuck"] = "reporting the difficulty covered by a pending one-shot reminder"
        reminders = _reminders(desk, note)
        options["bookmark_hint"] = "Request help from the work bookmark."
        if note.on_stuck:
            options["bookmark_hint"] += " One report of being stuck is already authorized."
        options["bookmark_reminder"] = "Change this bookmark's reminders or hints. Never the timer."
        for action, choices in (("bookmark_hint", hints), ("bookmark_reminder", reminders)):
            slots[action] = {"operation": " | ".join(f"{op}: {label}" for op, label in choices.items())}

    state = (note.reminder, note.stuck_id, note.dismissed, note.last_hint)
    used = False

    def bound():
        return (current() and desk.timer.bookmark is note and note.current(desk)
                and state == (note.reminder, note.stuck_id, note.dismissed, note.last_hint))

    async def apply(action, args, source):
        nonlocal used
        if (used or source != "request" or type(action) is not str or action not in options
                or type(args) is not dict or args.keys() != slots.get(action, {}).keys() or not bound()):
            return None
        if action in slots:
            op = args["operation"]
            choices = hints if action == "bookmark_hint" else reminders
            if type(op) is not str or op not in choices:
                return None
        else:
            op = "clear" if action == "bookmark_clear" else "read"
        used = True
        from .install_work import selected

        if await selected("focus") is not True or not bound():
            return None
        if op == "remind" and op not in _reminders(desk, note):
            return None
        # Destructive operations reach this point only after the host's
        # confirmation. Never second-guess that decision from punctuation.
        await work_note.execute(desk, work_note.Command(op), local=True, current=current)

    return Offer(
        options, "Local work bookmark.", apply, slots or None, focus=True,
        event=("bookmark", note.stuck_id) if note.on_stuck else None,
        target=(note.identity, revision, state), bound=bound,
    )


def _save_offer(text, desk, current):
    """Only accept one literal span from this ordinary text input. Never edit a saved note."""
    used = False

    async def apply(action, args, source):
        nonlocal used
        if (used or source != "request" or action != "bookmark_save"
                or type(args) is not dict or args.keys() != {"fragment"}
                or not current() or desk.timer.bookmark is not None):
            return None
        used = True
        fragment = args["fragment"]
        if (type(fragment) is not str or not work_note.valid_text(fragment)
                or fragment.strip() == text.strip()):
            return None
        # find/rfind also detect overlapping candidates. Copy from the user,
        # never from a generated summary or another turn.
        start = text.find(fragment)
        if start < 0 or start != text.rfind(fragment):
            return None
        from .install_work import selected

        if await selected("focus") is not True or not current() or desk.timer.bookmark is not None:
            return None
        command = work_note.Command("save", text[start:start + len(fragment)])
        await work_note.execute(desk, command, local=True, current=current)

    return Offer(
        {"bookmark_save": "Explicitly bookmark a specified passage supplied in this message, never earlier material."},
        "No work bookmark.", apply,
        {"bookmark_save": {"fragment": "Unique exact substring to keep, excluding the request. No paraphrase."}},
    )
