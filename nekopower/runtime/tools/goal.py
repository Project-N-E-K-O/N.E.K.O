# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Goals and the ``create_goal`` / ``get_goal`` / ``update_goal`` tools.

A goal keeps a session working: when a run ends and the goal is still active,
the session starts another round by itself (see ``guards.GoalRoundDriver``).
Rules and wording follow dsh ``packages/goal``:

* ``create``, ``edit``, ``pause`` and ``resume`` need a run the user gave text
  to, on a top-level session.
* ``complete`` and ``blocked`` are also allowed inside the goal's own automatic
  round; ``blocked`` only from the third consecutive round on.
* A goal loaded from a saved transcript, or whose run was aborted, is
  *disarmed*: it stays active but starts no round until it is resumed.

One difference: dsh lets only the user resume a paused goal, through its own
interface. The driver interface here has no such command, so ``resume`` from a
run the user gave text to is accepted for a paused goal as well.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from config.prompts.prompts_nekopower import (
    GOAL_BLOCKED_AFTER_ROUNDS,
    GOAL_STOP_FEEDBACK_PREFIX,
    goal_blocked_wrapup,
    goal_complete_wrapup,
)
from nekopower.runtime.loop.tools import AgentTool
from nekopower.runtime.tools.base import (
    ToolAborted,
    ToolCallInfo,
    ToolContext,
    ToolError,
    define_tool,
    run_cancellable,
)

GoalPhase = Literal["active", "paused", "blocked", "complete"]
GoalActivation = Literal["armed", "disarmed"]

GOAL_NAMESPACE = "nekopower.goal"


@dataclass(slots=True)
class Goal:
    id: str
    revision: int
    objective: str
    phase: GoalPhase
    rounds_started: int
    max_goal_rounds: int
    activation: GoalActivation
    blocked_code: str | None = None
    blocked_message: str | None = None
    eval_rejections: int = 0
    wrapup_eval_rejections: int = 0
    deferred: bool = False

    def to_json(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "revision": self.revision,
            "objective": self.objective,
            "phase": self.phase,
            "rounds_started": self.rounds_started,
            "max_goal_rounds": self.max_goal_rounds,
            "activation": self.activation,
            "blocked_code": self.blocked_code,
            "blocked_message": self.blocked_message,
        }
        if self.eval_rejections:
            payload["eval_rejections"] = self.eval_rejections
        if self.wrapup_eval_rejections:
            payload["wrapup_eval_rejections"] = self.wrapup_eval_rejections
        if self.deferred:
            payload["deferred"] = True
        return payload


class GoalState:
    """The goal of one session, if it has one."""

    def __init__(
        self,
        *,
        default_rounds: int,
        max_rounds: int,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.current: Goal | None = None
        self._default_rounds = default_rounds
        self._max_rounds = max_rounds
        self._on_change = on_change

    # -- persistence ----------------------------------------------------------

    def to_json(self) -> dict[str, Any]:
        return {"goal": self.current.to_json() if self.current is not None else None}

    def restore(self, data: object) -> None:
        """Load a saved goal.

        An active goal restored from disk always comes back disarmed and
        explicitly deferred until a genuine human turn or manual resume,
        preventing autonomous goal rounds from firing after a cold restart.
        """
        payload = data.get("goal") if isinstance(data, dict) else None
        if not isinstance(payload, dict):
            self.current = None
            return
        try:
            phase = payload["phase"]
            self.current = Goal(
                id=str(payload["id"]),
                revision=int(payload["revision"]),
                objective=str(payload["objective"]),
                phase=phase,
                rounds_started=int(payload["rounds_started"]),
                max_goal_rounds=int(payload["max_goal_rounds"]),
                activation="disarmed",
                blocked_code=payload.get("blocked_code"),
                blocked_message=payload.get("blocked_message"),
                eval_rejections=max(0, int(payload.get("eval_rejections", 0) or 0)),
                wrapup_eval_rejections=max(0, int(payload.get("wrapup_eval_rejections", 0) or 0)),
                deferred=bool(phase == "active" or payload.get("deferred", False)),
            )
        except (KeyError, TypeError, ValueError):
            self.current = None

    def _changed(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def drop(self) -> None:
        """Forget the goal, whatever phase it is in."""
        if self.current is None:
            return
        self.current = None
        self._changed()

    # -- operations -----------------------------------------------------------

    def _rounds(self, requested: object) -> int:
        if requested is None:
            return min(self._default_rounds, self._max_rounds)
        if isinstance(requested, bool) or not isinstance(requested, (int, float)):
            raise ToolError("max_goal_rounds must be a positive integer")
        if float(requested) != int(requested) or int(requested) < 1:
            raise ToolError("max_goal_rounds must be a positive integer")
        if int(requested) > self._max_rounds:
            raise ToolError(f"max_goal_rounds must be at most {self._max_rounds}")
        return int(requested)

    def create(self, objective: str, max_rounds: object = None) -> Goal:
        if not objective.strip():
            raise ToolError("objective must be a non-empty string")
        current = self.current
        if current is not None and current.phase in ("active", "paused"):
            raise ToolError(
                f'goal "{current.id}" is still {current.phase}; complete it or edit it instead of '
                "creating another"
            )
        self.current = Goal(
            id=f"goal-{uuid.uuid4().hex[:12]}",
            revision=1,
            objective=objective,
            phase="active",
            rounds_started=0,
            max_goal_rounds=self._rounds(max_rounds),
            activation="armed",
        )
        self._changed()
        return self.current

    def require(self, goal_id: str, revision: object) -> Goal:
        """Return the current goal if ``goal_id`` and ``revision`` name it exactly."""
        if (
            not goal_id
            or goal_id != goal_id.strip()
            or isinstance(revision, bool)
            or not isinstance(revision, (int, float))
            or float(revision) != int(revision)
            or int(revision) < 1
        ):
            raise ToolError("goal_id must be non-empty and revision must be a positive safe integer")
        current = self.current
        if current is None:
            raise ToolError("there is no current goal")
        if current.id != goal_id or current.revision != int(revision):
            raise ToolError(
                "goal_id and revision do not match the current goal; call get_goal and retry with "
                "the values it returns"
            )
        return current

    def _bump(self, goal: Goal) -> Goal:
        goal.revision += 1
        self._changed()
        return goal

    def edit(self, goal: Goal, objective: str | None, max_rounds: object) -> Goal:
        if objective is None and max_rounds is None:
            raise ToolError("goal edit requires objective and/or max_goal_rounds")
        # Checked before anything is changed: a rejected edit leaves the goal as
        # it was, in memory as well as in what was saved.
        rounds = self._rounds(max_rounds) if max_rounds is not None else None
        if objective is not None:
            goal.objective = objective
        if rounds is not None:
            goal.max_goal_rounds = rounds
        return self._bump(goal)

    def pause(self, goal: Goal) -> Goal:
        if goal.phase != "active":
            raise ToolError(f"only an active goal can be paused; this goal is {goal.phase}")
        goal.phase = "paused"
        goal.activation = "disarmed"
        goal.deferred = False
        return self._bump(goal)

    def resume(self, goal: Goal) -> Goal:
        if goal.phase not in ("active", "paused"):
            raise ToolError(f"a {goal.phase} goal cannot be resumed; create a new goal instead")
        if goal.rounds_started >= goal.max_goal_rounds:
            raise ToolError(
                f'goal "{goal.id}" exhausted {goal.max_goal_rounds} goal rounds; increase '
                "max_goal_rounds before resuming"
            )
        goal.phase = "active"
        goal.activation = "armed"
        goal.deferred = False
        return self._bump(goal)

    def complete(self, goal: Goal) -> Goal:
        if goal.phase not in ("active", "paused"):
            raise ToolError(f"this goal is already {goal.phase}")
        goal.phase = "complete"
        goal.activation = "disarmed"
        goal.deferred = False
        return self._bump(goal)

    def block(self, goal: Goal, code: str, message: str) -> Goal:
        if goal.phase not in ("active", "paused"):
            raise ToolError(f"this goal is already {goal.phase}")
        goal.phase = "blocked"
        goal.activation = "disarmed"
        goal.deferred = False
        goal.blocked_code = code
        goal.blocked_message = message
        return self._bump(goal)

    def clear_deferral(self) -> bool:
        """Clear cold-restart deferral once genuine human input arrives."""
        goal = self.current
        if goal is None or not goal.deferred:
            return False
        goal.deferred = False
        self._changed()
        return True

    def disarm(self) -> None:
        """Stop automatic rounds without changing the goal's phase."""
        goal = self.current
        if goal is not None and goal.activation == "armed":
            goal.activation = "disarmed"
            self._changed()

    def begin_round(self, goal: Goal) -> int:
        """Count one automatic round and return its number."""
        goal.rounds_started += 1
        self._changed()
        return goal.rounds_started

    # -- model-facing view ----------------------------------------------------

    def view(self) -> dict[str, Any]:
        goal = self.current
        if goal is None:
            return {"goal": None}
        body: dict[str, Any] = {
            "id": goal.id,
            "revision": goal.revision,
            "objective": goal.objective,
            "phase": goal.phase,
            "roundsStarted": goal.rounds_started,
            "maxGoalRounds": goal.max_goal_rounds,
        }
        if goal.deferred:
            body["deferred"] = True
        if goal.blocked_code is not None and goal.blocked_message is not None:
            body["blockedReason"] = {"code": goal.blocked_code, "message": goal.blocked_message}
        return {"goal": body, "activation": goal.activation}


def _render(state: GoalState) -> str:
    return json.dumps(state.view(), ensure_ascii=False, separators=(",", ":"))


async def evaluate_goal_stop(
    ctx: ToolContext,
    goal: Goal,
    *,
    proposed_action: str,
    proposed_reason: str = "",
    call: ToolCallInfo | None = None,
) -> str | None:
    """Ask the host's independent zero-tool evaluator whether stopping is warranted.

    Returns ``None`` when stopping is approved, impossible, cap-exhausted, or
    unavailable (fail-open). Returns actionable feedback text when the
    evaluator rejects a premature stop.
    """
    import asyncio
    import logging

    from config.nekopower_settings import GOAL_EVALUATOR_MAX_REJECTIONS

    if "goal_evaluate" not in ctx.host.capabilities:
        return None
    is_wrapup = proposed_action == "wrap_up"
    rejections = goal.wrapup_eval_rejections if is_wrapup else goal.eval_rejections
    if rejections >= GOAL_EVALUATOR_MAX_REJECTIONS:
        return None
    redacted = ctx.goal_redacted() if ctx.goal_redacted is not None else False
    evidence = ctx.goal_evidence() if ctx.goal_evidence is not None else ""
    safe_objective = (
        f"(goal {goal.id}: objective omitted in managed session)" if redacted else goal.objective
    )
    safe_reason = "(omitted: managed session)" if redacted else proposed_reason
    payload = {
        "goal_id": goal.id,
        "objective": safe_objective,
        "proposed_action": proposed_action,
        "proposed_reason": safe_reason,
        "rounds_started": goal.rounds_started,
        "max_goal_rounds": goal.max_goal_rounds,
        "evidence": evidence,
    }
    try:
        coro = ctx.host.call(ctx.session_id, "goal_evaluate", payload)
        reply = await run_cancellable(coro, call) if call is not None else await coro
    except (asyncio.CancelledError, ToolAborted):
        raise
    except Exception:  # noqa: BLE001 - fail-open so evaluator outages never trap sessions
        logging.getLogger(__name__).warning("goal stop evaluator failed; failing open", exc_info=True)
        return None
    if not isinstance(reply, dict):
        return None
    if reply.get("ok") is True or reply.get("impossible") is True:
        return None
    if reply.get("ok") is False:
        if is_wrapup:
            goal.wrapup_eval_rejections += 1
            count = goal.wrapup_eval_rejections
        else:
            goal.eval_rejections += 1
            count = goal.eval_rejections
        ctx.goals._changed()
        reason = str(reply.get("reason") or "verification criteria not yet established").strip()
        return (
            f"{GOAL_STOP_FEEDBACK_PREFIX}{reason} "
            f"(stop verification rejection {count}/{GOAL_EVALUATOR_MAX_REJECTIONS})"
        )
    return None


def build_goal_tools(ctx: ToolContext) -> list[AgentTool]:
    """Build the three goal tools, which a session reaches through ``more_tools`` (the group ``goal``)."""
    from config.prompts.prompts_nekopower_tools import ON_DEMAND_GROUPS

    schemas = {name: {"name": name, **schema} for name, schema in ON_DEMAND_GROUPS["goal"]["tools"].items()}
    state = ctx.goals
    inbox = ctx.inbox

    def direct_human() -> bool:
        return ctx.top_level and inbox.in_direct_human_turn()

    def require_direct_human() -> None:
        if not direct_human():
            raise ToolError("this goal operation requires a direct human turn on a top-level agent")

    async def get_goal(args: dict[str, Any], call: ToolCallInfo) -> str:
        del args, call
        return _render(state)

    async def create_goal(args: dict[str, Any], call: ToolCallInfo) -> str:
        del call
        require_direct_human()
        if ctx.plan is not None and ctx.plan.active:
            raise ToolError("cannot create a goal while plan mode is active; exit plan mode first")
        state.create(str(args["objective"]), args.get("max_goal_rounds"))
        return _render(state)

    async def update_goal(args: dict[str, Any], call: ToolCallInfo) -> str:
        goal = state.require(str(args["goal_id"]), args["revision"])
        action = str(args["action"])
        if action == "edit":
            require_direct_human()
            objective = args.get("objective") or None
            rounds = args.get("max_goal_rounds") or None
            state.edit(goal, str(objective) if objective is not None else None, rounds)
            return _render(state)
        if action == "pause":
            require_direct_human()
            state.pause(goal)
            return _render(state)
        if action == "resume":
            require_direct_human()
            state.resume(goal)
            return _render(state)

        in_round = False
        if not direct_human():
            in_round = inbox.in_goal_round(goal.id, goal.revision, goal.rounds_started)
            if not in_round:
                raise ToolError(
                    "complete and blocked require a direct human turn or the current goal round"
                )
        reason = str(args.get("blocked_reason") or "").strip()
        if action == "blocked":
            if not reason:
                raise ToolError("blocked_reason is required with action blocked")
            if in_round and goal.rounds_started < GOAL_BLOCKED_AFTER_ROUNDS:
                raise ToolError(
                    f"blocked requires at least {GOAL_BLOCKED_AFTER_ROUNDS} consecutive goal "
                    f"rounds; current round is {goal.rounds_started}"
                )
        if action in ("complete", "blocked") and "goal_evaluate" in ctx.host.capabilities:
            feedback = await evaluate_goal_stop(
                ctx,
                goal,
                proposed_action=action,
                proposed_reason=reason,
                call=call,
            )
            if feedback is not None:
                raise ToolError(feedback)
        objective_json = json.dumps(goal.objective, ensure_ascii=False)
        if action == "complete":
            state.complete(goal)
            wrapup = goal_complete_wrapup(objective_json)
        else:
            state.block(goal, "model-reported", reason)
            wrapup = goal_blocked_wrapup(objective_json, json.dumps(reason, ensure_ascii=False))
        if in_round:
            inbox.deliver_notice("goal", wrapup)
        return _render(state)

    return [
        define_tool(schemas["create_goal"], create_goal),
        define_tool(schemas["get_goal"], get_goal),
        define_tool(schemas["update_goal"], update_goal),
    ]
