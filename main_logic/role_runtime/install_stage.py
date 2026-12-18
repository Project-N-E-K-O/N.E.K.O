"""Bind a structured stage choice to a role's existing, serialized studio writer."""
from __future__ import annotations

import json

from . import expression, goal_pair, settings
from .runtime import SessionScope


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


class _Stage:
    def __init__(self, life):
        self.life = life
        self._last = None
        self._pair = None
        self.scope = None
        self._generation = None

    def _attached(self):
        owner = self.life.owner
        return self.scope and self.scope.current(owner, owner.input_revision, self._generation)

    def bind(self):
        # Reusing the same transport object cannot undo session_ended().
        if not self._attached():
            self._pair = self._last = None
            self._generation = self.life.owner.reload_generation
            self.scope = SessionScope(self.life.owner)
        return self.scope

    def prepare(self, turn: expression.Turn):
        """Project only an accepted result, and only while the original turn can still read it."""
        if not settings.intent_enabled() or self.life.desk.mode != "work" or not turn.can_read_advice:
            return None

        def read():
            if (self._last and self._last[0] == turn.revision and turn.current()
                    and settings.intent_enabled() and self._attached()):
                facts = self._last[1]()
                if facts:
                    return json.dumps({"role_observation": facts}, separators=(",", ":"))
            return None

        return read

    def can_follow(self, work):
        return self._pair == (work.goal, work.budget, work.other_stage)

    def current(self, turn, work):
        return (turn.owner is self.life.owner and turn.current() and self.life.desk.mode == "work"
                and self.life.settled_draft() is work)

    async def apply(self, turn, work, action, args):
        """Consume once per accepted turn. The snapshot is captured before deciding."""
        if not self.current(turn, work) or (self._last and self._last[0] == turn.revision):
            return None
        if action in ("stage_compare", "stage_read"):
            if action == "stage_compare":
                if args["scope"] == "follow" and not self.can_follow(work):
                    return None
                facts = goal_pair.describe(work)
                if facts["stage_comparison"] == "ready":
                    self._pair = (work.goal, work.budget, work.other_stage)
                else:
                    self._pair = None
            elif args["kind"] == "current":
                facts = goal_pair.describe(work, kind=work.kind)
                facts.update(_facts(work))
            else:
                facts = goal_pair.describe(work, kind=args["kind"])

            def read():
                if self.life.desk.mode != "work":
                    return None
                if self.life.settled_draft() is not work:
                    return {"stage_comparison": "unverified"}
                return facts

            self._last = turn.revision, read
            return facts

        scope = self.scope

        def authorized():
            return (self.scope is scope and settings.intent_enabled() and turn.current()
                    and self.life.desk.mode == "work")

        def update(ledger, active):
            # The studio also compares the goal, selection and budget revision
            # after posting earned time, inside the existing writer.
            if not authorized() or active.complete:
                return False
            if action in ("stage_adopt", "stage_cancel"):
                return ledger.change_stage_goal(active.goal, cancel=action == "stage_cancel", authorized=authorized)
            if action == "stage_budget" and active.budget is not None:
                return ledger.change_stage_budget(active.budget, minutes=args.get("minutes"), authorized=authorized)
            return False

        status = "pending"

        def receipt():
            if not authorized():
                return None
            active = self.life.settled_draft()
            facts = {"project_request": status}
            if (status == "applied" and active and active.goal and active.id == work.id
                    and active.selection == work.selection):
                facts.update(_facts(active))
            return facts

        self._last = turn.revision, receipt
        applied = await self.life.update_stage(work, update)
        status = "applied" if applied else "not_executed"
        return receipt()

    def interrupt(self):
        self._last = None

    def session_ended(self, session):
        owner = self.life.owner
        if session is getattr(owner.manager, "session", None) or not self._attached():
            self._pair = self._last = self.scope = None

    async def settle(self):
        await self.life.settle()


def install(owner):
    life = owner.component("life")
    if life is None or owner.component("stage") is not None:
        return
    stage = owner.attach("stage", _Stage(life))
    expression.register(owner, "stage", stage.prepare, priority=52)
