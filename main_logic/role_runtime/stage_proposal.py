"""A typed expression may nominate one settled stage shortfall, never free text."""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING

from config.prompts.prompts_stage_time import stage_time_result, time_signal

from . import stage_time

if TYPE_CHECKING:
    from main_logic.omni_offline_client._expression_proposal import ExpressionProposal
    from .expression import Turn
    from .issues import Issue


@dataclass(slots=True)
class Concern:
    turn: Turn
    line: str
    issue: Issue | None = None
    proposal: ExpressionProposal | None = None

    def __call__(self):
        if self.issue and (self.issue.remaining() <= 0 or not self.issue.current()):
            return None
        return self.line if self.turn.current() else None


def prepare(host, turn, *, declined: bool):
    """Optional legacy signal for an already classified concern, never a sentence matcher."""
    refusal = declined
    owner = turn.owner
    desk = owner.component("work")
    if not desk or desk.mode != "work":
        return None
    observation = {
        "this_turn": "declined_analysis" if refusal else "sharing_a_worry",
        "reply": "reassurance",
        "new_actions": [],
        "no_promises": ["monitor", "reminder", "completion"],
    }
    concern = Concern(turn, json.dumps({"role_observation": observation}, separators=(",", ":")))
    issue = stage_time.issue(owner)
    facts = {key: value for key, _, value in issue.facts} if issue else {}
    settled = stage_time.stage_settlement(facts)
    if not refusal and not (settled and settled.get("stage_shortfall_s")):
        issue = None
    issue = host.consider(issue, declined=bool(refusal))
    if issue is None:
        return concern

    from main_logic.omni_offline_client._expression_proposal import ExpressionProposal
    from .supervisor import propose

    language = issue.key[5]
    marker = chr(0xE000 + secrets.randbelow(0x1900))
    line = time_signal(language, marker, budget_s=settled["stage_balance_s"], needed_s=settled["work_needed_s"])
    observation["answer"] = stage_time_result(language, settled, totals=False)
    concern.line = json.dumps({"role_observation": observation}, separators=(",", ":"), ensure_ascii=False)
    concern.issue = issue
    session = owner.manager.session

    def hint():
        if (owner.manager.session is session and turn.current()
                and issue.remaining() > 0 and issue.current()):
            return line
        return None

    def submit():
        propose(owner, issue)

    concern.proposal = ExpressionProposal(marker=marker, read=hint, submit=submit, topic=concern.line)
    return concern
