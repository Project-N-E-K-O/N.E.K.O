"""User-requested work actions and bounded adjustments for the current role."""

from __future__ import annotations

import asyncio
import math

from main_logic import desk_intent
from utils.locale_text import get_locale_text

from . import expression, install_work
from .intent import Offer


def _receipt(language, key):
    return get_locale_text(language, f"companionSession.workAction.{key}", "")


def _timer_args(args):
    op = args.get("operation")
    if op in ("focus", "rest"):
        if args.keys() != {"operation", "duration_s"}:
            return None
        seconds = args["duration_s"]
        if seconds == "default":
            return op, None
        if type(seconds) is int and seconds > 0:
            return op, seconds
    elif op in ("pause", "resume", "stop") and args.keys() == {"operation"}:
        return op, None
    return None


def capture(turn: expression.Turn) -> Offer | None:
    if not turn.current():
        return None
    desk = turn.owner.component("work")
    target = desk.input_for(turn) if desk else None
    if target is None:
        return None

    state = desk.timer.read()
    timed = state.remaining_s is not None
    phase = ("paused " if state.paused else "") + state.phase if timed else "off"
    options, slots = {}, {}
    feedback = install_work.capture_feedback(turn.owner)
    if feedback:
        options["work_feedback"] = "Temporary leisure pace or reply length. Context only for short suggestions."
        slots["work_feedback"] = {
            "initiative": "optional quiet|steady|active|resume",
            "length": "optional brief|natural|expanded|resume",
            "duration_s": "optional integer seconds, default 90, max request 1800/context 90; resume needs request",
        }
    if desk.mode != "work":
        options["work_start"] = "Work together without starting a timer"
    if desk.mode != "leisure":
        options["work_leisure"] = "Enter leisure without discarding a timer or bookmark"
    options["work_timer"] = "Control a focus or rest timer, not a work estimate"
    if timed:
        slots["work_timer"] = {"operation": "resume|stop" if state.paused else "pause|stop"}
    else:
        slots["work_timer"] = {
            "operation": "focus|rest",
            "duration_s": "Required: positive whole seconds, or 'default' only if no duration given",
        }
    options["work_length"] = "Explicitly set or reset the role's ongoing reply length"
    slots["work_length"] = {"length": "brief|natural|expanded|default"}

    def current():
        return desk.input_for(turn) is target and (
            not timed or desk.timer.read().remaining_s is not None
        )

    consumed = False

    async def apply(action, args, source):
        nonlocal consumed
        if consumed or type(action) is not str or action not in options or type(args) is not dict or not current():
            return None
        consumed = True
        lang = getattr(turn.owner.manager, "user_language", None)
        if action == "work_feedback":
            if "source" in args or not feedback({"source": source, **args}) or source != "request":
                return None
            return await asyncio.to_thread(_receipt, lang, "feedback")
        if source != "request":
            return None

        if action == "work_timer":
            parsed = _timer_args(args)
            if parsed is None:
                return None
            op, seconds = parsed
            if op in ("focus", "rest"):
                if timed or desk.timer.timer_in_use():
                    return None
                started = await desk.start_timer(op, seconds, current)
                if started is None:
                    if not current():
                        return None
                    return await asyncio.to_thread(_receipt, lang, "unavailable")
                hours, remainder = divmod(math.ceil(started.remaining_s), 3600)
                minutes, seconds = divmod(remainder, 60)
                template = await asyncio.to_thread(_receipt, lang, op)
                return template.format(duration=f"{hours:02}:{minutes:02}:{seconds:02}")
            if not timed or not desk.control("sit" if op == "stop" else op):
                return None
            return await asyncio.to_thread(_receipt, lang, op)
        if action == "work_length":
            if args.keys() != {"length"} or args["length"] not in desk_intent.LENGTH_INTENTS.values():
                return None
            desk.control("length", args["length"])
            return await asyncio.to_thread(_receipt, lang, "length")
        if args:
            return None
        mode = "work" if action == "work_start" else "leisure"
        if mode == "leisure" and desk.mode == "work" and not desk.can_leave_work():
            return await asyncio.to_thread(_receipt, lang, "held")
        desk.select(mode)
        return await asyncio.to_thread(_receipt, lang, mode)

    interval = desk.timer.interval() if timed else None
    return Offer(
        options, f"mode={desk.mode or 'default'} timer={phase}", apply, slots=slots,
        focus=timed, event=("timer", interval.revision) if interval else None, target=(desk.revision,), bound=current,
    )
