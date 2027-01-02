"""Bind explicit stage decisions to the active work, using the existing studio writer."""
from __future__ import annotations

import asyncio
import json

from utils.locale_text import get_locale_text

from . import action_confirm, actions, expression, goal_pair, stage_budget_intent, stage_goal


def _facts(work) -> dict:
    goal = work.goal
    status = "pending" if goal.pending else "reached" if goal.target else "none"
    facts = {"stage_goal": status, "stage": goal.stage, "target_stage": goal.target}
    budget = work.budget
    if not budget:
        return facts
    if budget.minutes is None:
        facts["stage_budget"] = "cleared" if budget.revision else "unset"
    else:
        facts.update(
            stage_budget="active", minutes=budget.minutes, remaining_s=budget.remaining_s,
            work_needed_s=budget.needed_s, basis="credited work at last settlement",
        )
    return facts


def _line(facts: dict):
    return json.dumps({"role_observation": facts}, separators=(",", ":"))


def _allowed(work, action):
    if action in ("read", "compare"):
        return True
    if work.complete:
        return False
    if action == "adopt":
        return not work.goal.pending
    if action == "cancel":
        return work.goal.pending
    return (
        work.goal.pending and work.budget is not None
        and (action == "set" or (action == "clear" and work.budget.minutes is not None))
    )


def _question(language, work, action, minutes):
    # Describe the exact edit without exposing the draft, user message or notes.
    field = "album.story" if work.kind == "journal" else "album.cover"
    label = get_locale_text(language, "companionSession." + field, "")
    name = {"adopt": "stageAdopt", "cancel": "stageCancel", "clear": "budgetClear", "set": "budgetSet"}[action]
    pattern = get_locale_text(language, "companionSession.intentConfirm." + name, "")
    target = work.goal.stage + 1 if action == "adopt" else work.goal.target
    return pattern.format(work=label, stage=target, minutes=minutes) if label else ""


class _Stage:
    def __init__(self, life):
        self.life = life
        self._last = None
        self._pending = set()
        self._pair = None

    def _drafts(self, turn, action, named):
        life = self.life
        work = life.settled_draft()
        missing = _line({"stage_comparison": "unverified"})
        if action == "ask":
            self._pair = None
        if life.desk.mode != "work" or work is None:
            return lambda: missing
        key = (work.goal, work.budget, work.other_stage)
        if action == "follow" and self._pair != key:
            return lambda: missing
        facts = goal_pair.describe(work, kind=named[0] if named else None)
        line = _line(facts)

        def read():
            if not turn.current() or life.desk.mode != "work":
                return None
            if life.settled_draft() is not work:
                return missing
            if action == "ask" and facts["stage_comparison"] == "ready":
                self._pair = key
            return line

        return read

    def prepare(self, turn: expression.Turn):
        if turn.source != "text" or not turn.current():
            return None
        pair = goal_pair.classify(turn.text)
        named = None if pair else goal_pair.named_read(turn.text)
        if pair or named:
            return self._drafts(turn, pair, named)
        goal_action = stage_goal.action(turn.text)
        intent = (goal_action, None) if goal_action else stage_budget_intent.parse(turn.text)
        if not intent:
            return None
        if self._last and self._last[0] == turn.revision:
            return self._last[1]
        action, minutes = intent
        life = self.life
        desk = life.desk
        work = life.work
        edit = action not in ("read", "compare")
        unavailable = _line({"project_request": "not_executed" if edit else "unverified"})
        if desk.mode != "work" or not work or not work.goal or not _allowed(work, action):
            return lambda: unavailable

        def current():
            return turn.current() and desk.mode == "work"

        result = "not_executed"

        if edit:
            controller = action_confirm.Controller(turn.owner.manager)
            ticket = actions.capture(turn.owner.manager, "studio.stage")
            desk_revision = desk.revision
            language = getattr(turn.owner.manager, "user_language", None)
            question = _question(language, work, action, minutes)

            def same_draft():
                # Elapsed time may advance while the card is visible. Only a
                # changed target or budget invalidates the specific proposal.
                latest = life.work
                return (current() and desk.revision == desk_revision
                        and latest is not None and latest.id == work.id
                        and latest.selection == work.selection and latest.goal == work.goal
                        and getattr(latest.budget, "revision", None) == getattr(work.budget, "revision", None)
                        and _allowed(latest, action))

            def update(ledger, active, writable):
                def authorized():
                    # Recheck the queued edit's original opt-in after acquiring
                    # the write lock. Re-enabling creation cannot revive it.
                    return writable() and current() and controller.current(turn.owner.manager)

                if not authorized() or not _allowed(active, action):
                    return False
                if action in ("adopt", "cancel"):
                    return ledger.change_stage_goal(active.goal, cancel=action == "cancel", authorized=authorized)
                return ledger.change_stage_budget(active.budget, minutes=minutes, authorized=authorized)

            async def write():
                # The studio, not the HTTP request, owns the accepted edit and
                # its receipt. Closing the page cannot make a committed edit fail.
                nonlocal result
                try:
                    applied = await life.update_stage(work, update)
                    result = "applied" if applied else "not_executed"
                    return applied
                finally:
                    if result == "pending":
                        result = "unverified"
                    ticket.finish("done" if result == "applied" else "failed")

            async def commit():
                nonlocal result
                if not same_draft() or not ticket.claim():
                    return False
                result = "pending"
                task = asyncio.create_task(write(), name="role-stage")
                self._pending.add(task)
                task.add_done_callback(self._pending.discard)
                return await asyncio.shield(task)

            if action_confirm.offer(turn.owner, question, commit, current=same_draft, controller=controller):
                result = "offered"

        def read():
            if not current():
                return None
            if result == "offered":
                pending = action_confirm.pending(turn.owner)
                return _line({"project_request": "pending" if pending else "not_executed"})
            if result == "pending":
                return _line({"project_request": "pending"})
            active = life.work
            if (not active or not active.goal or active.id != work.id
                    or active.selection != work.selection or life.writing):
                return _line({"project_request": result}) if edit else unavailable
            facts = _facts(active)
            if edit:
                facts["project_request"] = result
            return _line(facts)

        self._last = turn.revision, read
        return read

    def interrupt(self):
        self._last = None

    async def settle(self):
        if self._pending:
            await asyncio.gather(*self._pending)

    async def aclose(self):
        await self.settle()


def install(owner):
    """Installed after life. Readers run synchronously; only accepted edits enqueue I/O."""
    life = owner.component("life")
    if life is None or owner.component("stage") is not None:
        return
    stage = owner.attach("stage", _Stage(life))
    expression.register(owner, "stage", stage.prepare, priority=52)
