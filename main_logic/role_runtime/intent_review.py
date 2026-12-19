"""Apply only a current, evidence-bound decision from the shared intent branch."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from . import game_issue, settings, stage_time, supervisor, time_question
from .intent import Offer
from .review_input import advice_text

_REVIEW_DESCRIPTIONS = {
    "facts": "time",
    "remaining": "same topic",
    "strategy": "follow-up advice",
    "concern": "worry about shortfall",
    "decline": "reject analysis of this work",
    "plan": "new request for advice",
}
REVIEW_KINDS = tuple(_REVIEW_DESCRIPTIONS)
_REVIEW_KIND_SLOT = ", ".join(f"{key} ({_REVIEW_DESCRIPTIONS[key]})" for key in REVIEW_KINDS)


def _receipt(reader):
    """Only a verified display projection, never instructions or an extra model turn."""
    line = reader() if reader else None
    if not line:
        return None
    return advice_text(json.loads(line).get("advice"))


def capture(turn) -> Offer | None:
    if not settings.intent_enabled() or not settings.deliberation_enabled() or not turn.current():
        return None
    owner = turn.owner
    host = owner.component("reviews")
    if host is None:
        return None
    arrived = datetime.now(timezone.utc)
    started = game_issue.time.monotonic()
    epoch = host.input_epoch
    subject = host.selected(turn)
    prior = host.last
    appointment = host.resolvers.get("appointment")
    stage = host.resolvers.get("stage_time")
    snapshot = stage_time.issue(owner, require_shortfall=False) if stage else None
    options = {}
    slots = {}
    context = []
    if subject is not None:
        purpose = subject.purpose if subject.purpose in ("appointment", "stage_time", "game_time") else "other"
        context.append("previous comparison: " + purpose)
        options["review_withdraw"] = "Explicitly decline the selected analysis, retract it or change topic"
        if prior is not None and host.valid(prior):
            options["review_follow"] = "Recall the selected comparison or its suggestion"
    if snapshot is not None:
        context.append("current adopted work stage with settled time")
        options["review_stage"] = "Ask about the current work milestone against the available time"
        slots["review_stage"] = {"kind": _REVIEW_KIND_SLOT}
    if appointment:
        options["review_time"] = "Compare a stated match duration with a stated departure or commitment, no scheduling"
        slots["review_time"] = {
            "minutes": "integer 1..1440, duration of one match",
            "leave_in": "optional integer 1..1440, time remaining in minutes, omit if clock",
            "clock": "optional local HH:MM today, omit if leave_in. Exactly one bound is required",
        }
    if not options:
        return None

    used = False

    async def apply(action, args, source):
        nonlocal used
        if (used or source != "request" or type(action) is not str or action not in options or type(args) is not dict
                or not turn.current() or not settings.intent_enabled() or not settings.deliberation_enabled()
                or owner.component("reviews") is not host or host.input_epoch is not epoch
                or host.selected(turn) is not subject):
            return None
        used = True
        if action == "review_withdraw":
            if not args:
                host.withdraw(turn, subject)
            return None
        if action == "review_follow":
            if (not args and host.last is prior and host.valid(prior)
                    and prior.issue.matches(subject)):
                return _receipt(host.resolve_intent(turn, prior.issue, None))
            return None
        if action == "review_time":
            estimate = time_question.from_decision(args)
            if estimate is None or host.resolvers.get("appointment") is not appointment:
                return None
            expected = game_issue._question(turn, estimate=estimate, arrived=arrived, started=started)
            if expected is None:
                # A corrected comparison that fits withdraws the old conflict.
                window = estimate.window(arrived, datetime.now(timezone.utc), ordered=True)
                if (window and subject and subject.purpose == "appointment"
                        and (window[0] - arrived).total_seconds() >= window[1] * 60):
                    host.withdraw(turn, subject)
                return None
            reader = host.resolve_intent(turn, expected, appointment)
            if reader is None:
                return None
            from config.prompts.prompts_stage_time import comparison_result
            # This immediate clock receipt requires no judgment read. The
            # expression reader budgets any ready advice against live facts.
            facts = {key: value for key, _, value in expected.facts}
            return comparison_result(stage_time._language(owner), facts)

        if args.keys() != {"kind"} or host.resolvers.get("stage_time") is not stage:
            return None
        current = stage_time.issue(owner, require_shortfall=False)
        if not current or not snapshot.matches(current) or not snapshot.current():
            return None
        kind = args["kind"]
        if type(kind) is not str or kind not in REVIEW_KINDS:
            return None
        if kind == "decline":
            host.decline(current)
            return None
        if kind == "concern":
            if (settings.proposals_enabled() and not owner.component("work").quiet
                    and stage_time.stage_settlement({k: v for k, _, v in current.facts}).get("stage_shortfall_s")):
                candidate = host.consider(current, declined=False)
                if candidate is not None:
                    supervisor.propose(owner, candidate)
            return None
        if kind in ("remaining", "strategy") and not host.follows(current):
            return None
        advice = kind in ("strategy", "plan")
        reader = host.resolve_intent(turn, supervisor.Question(current, advice=advice), stage)
        if not reader:
            return None
        if advice:
            return _receipt(reader)
        from config.prompts.prompts_stage_time import stage_time_result
        return stage_time_result(current.key[5], stage_time.stage_settlement(
            {k: v for k, _, v in current.facts}), display=True)

    # A topic may remain selected after its evidence expires. Only a live
    # selection earns an opportunity, never each new turn or clock sample.
    event = None
    if subject is not None and host.last_question(subject.purpose) is subject:
        event = (id(subject),)
    return Offer(options, "; ".join(context), apply, slots=slots or None,
                 focus=event is not None or snapshot is not None, event=event)
