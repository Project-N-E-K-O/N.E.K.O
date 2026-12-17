"""Bind explicit stage decisions to the active work, using the existing studio writer."""
from __future__ import annotations

import asyncio
import json

from . import expression, goal_pair, stage_budget_intent, stage_goal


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

        def update(ledger, active):
            if not current() or not _allowed(active, action):
                return False
            if action in ("adopt", "cancel"):
                return ledger.change_stage_goal(active.goal, cancel=action == "cancel", authorized=current)
            return ledger.change_stage_budget(active.budget, minutes=minutes, authorized=current)

        result = "pending"

        async def commit():
            nonlocal result
            result = "not_executed"
            if current() and await life.update_stage(work, update):
                result = "applied"

        if edit:
            task = asyncio.get_running_loop().create_task(commit(), name="role-stage")
            self._pending.add(task)
            task.add_done_callback(self._pending.discard)

        def read():
            if not current():
                return None
            if edit and not task.done():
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
