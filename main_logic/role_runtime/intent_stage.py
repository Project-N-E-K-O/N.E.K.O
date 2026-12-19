"""Offer only actions supported by the selected draft and its settled ledger."""
from __future__ import annotations

from config.prompts.prompts_stage_time import _duration
from utils.locale_text import get_locale_text

from . import settings
from .expression import Turn
from .intent import Offer
from .stage_time import _language


def _valid(action, args):
    if type(args) is not dict:
        return False
    if action in ("stage_adopt", "stage_cancel"):
        return not args
    if action == "stage_read":
        return args.keys() == {"kind"} and args["kind"] in ("current", "journal", "cover")
    if action == "stage_compare":
        return args.keys() == {"scope"} and args["scope"] in ("ask", "follow")
    if action == "stage_budget":
        if args == {"op": "clear"}:
            return True
        return (args.keys() == {"op", "minutes"} and args["op"] == "set"
                and type(args["minutes"]) is int and 1 <= args["minutes"] <= 1440)
    return False


def _receipt(language, kind, action, args, facts):
    def line(key, **values):
        return get_locale_text(language, f"companionSession.stageAction.{key}", "").format(**values)

    def label(draft):
        name = "story" if draft == "journal" else "cover"
        return get_locale_text(language, f"companionSession.album.{name}", "")

    def progress(draft, item):
        title = label(draft)
        if item.get("reached"):
            return line("reached", work=title, stage=item["reached"])
        if not item.get("target"):
            return line("noGoal", work=title)
        parts = [line("target", work=title, stage=item["target"], time=_duration(language, item["work_needed_s"]))]
        left = item.get("budget_remaining_s")
        parts.append(line("noBudget") if left is None else line("balance", time=_duration(language, left)))
        if item.get("shortfall_s"):
            parts.append(line("shortfall", time=_duration(language, item["shortfall_s"])))
        return " ".join(parts)

    if action == "stage_read":
        draft = kind if args["kind"] == "current" else args["kind"]
        return progress(draft, facts[draft])
    if action == "stage_compare":
        if facts.get("stage_comparison") != "ready":
            return line("needPair")
        parts = [progress(name, facts[name]) for name in ("journal", "cover")]
        closest = facts.get("least_work_to_next_target")
        if closest:
            parts.append(line("tie") if closest == "tie" else line("closest", work=label(closest)))
        return "\n".join(parts)
    if facts["project_request"] != "applied":
        return line("notApplied")
    if action == "stage_budget":
        if args["op"] == "clear":
            return line("cleared", work=label(kind))
        return line("allocated", work=label(kind), time=_duration(language, args["minutes"] * 60))
    return line("adopted" if action == "stage_adopt" else "cancelled", work=label(kind))


def capture(turn: Turn) -> Offer | None:
    if not settings.intent_enabled() or not turn.current():
        return None
    owner = turn.owner
    stage = owner.component("stage")
    if not stage or stage.life.desk.mode != "work":
        return None
    work = stage.life.settled_draft()
    if work is None or work.goal is None:
        return None
    scope = stage.bind()
    desk_revision = stage.life.desk.revision
    options = {
        "stage_read": "Inspect a draft's adopted milestone or its settled work allowance.",
        "stage_compare": "Compare the milestones and remaining work of the journal and cover drafts.",
    }
    slots = {
        "stage_read": {"kind": "current, journal (story), or cover"},
        "stage_compare": {"scope": "ask for both drafts explicitly, follow for a prior comparison"},
    }
    goal = work.goal
    context = f"Draft={work.kind}, goal={goal.pending}, prior comparison={stage.can_follow(work)}."
    if turn.source == "text" and not work.complete:
        if not goal.pending:
            options["stage_adopt"] = "Explicitly adopt the next stage of this draft as its goal."
        else:
            options["stage_cancel"] = "Explicitly cancel this draft's goal and its allowance."
            if work.budget is not None:
                options["stage_budget"] = "Explicitly change this draft's milestone work allowance, not a timer."
                slots["stage_budget"] = {
                    "op": "set or clear the allowance only",
                    "minutes": "integer 1..1440 from an explicit duration for set only, omit for clear",
                }
                context += f" Budget={work.budget.minutes is not None}."

    used = False

    def bound():
        return (stage.scope is scope and settings.intent_enabled() and stage.current(turn, work)
                and stage.life.desk.revision == desk_revision)

    async def apply(action, args, source):
        nonlocal used
        if used or not bound():
            return None
        used = True
        if (source != "request" or type(action) is not str or action not in options
                or not _valid(action, args)):
            return None
        if action == "stage_budget" and args["op"] == "clear" and work.budget.minutes is None:
            return None
        args = args.copy()
        facts = await stage.apply(turn, work, action, args)
        if not settings.intent_enabled() or not turn.current() or not facts:
            return None
        return _receipt(_language(owner), work.kind, action, args, facts)

    # Time accrual and switching back to this desk do not change the user's decision.
    event = None
    if goal.pending:
        event = (goal.work_id, goal.version, work.budget.revision if work.budget else None)
    target = (desk_revision, work.kind, goal, work.budget.revision if work.budget else None)
    return Offer(options, context, apply, slots, focus=True, event=event, target=target, bound=bound)
