"""A typed expression may nominate one settled stage shortfall, never free text."""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING
from unicodedata import normalize

from . import stage_time
from .stage_prompts import stage_time_result, time_signal

if TYPE_CHECKING:
    from main_logic.omni_offline_client._expression_proposal import ExpressionProposal
    from .expression import Turn
    from .issues import Issue


_TIME_CONCERN = re.compile(
    r"我(?:[还還]是|[现現]在)?(?:有[点點]|有些)?[担擔]心(?:[给給])?[这這]件作品(?:的|分配的|留的)"
    r"(?:[阶階]段)?工[时時](?:[预預]算)?不[够夠](?:用|完成[这這][个個][阶階]段)?"
    r"|i(?: am|'m) (?:a little )?worried (?:that )?(?:the time (?:allocated|allotted) for this milestone|this project's work time budget) (?:is too short|isn't enough)"
    r"|この作品の今の段階に割り当てた作業時間が足りるか心配(?:です)?"
    r"|이 작품의 이번 단계에 배정한 작업 시간이 부족할까 걱정(?:이에요|이야|입니다)"
    r"|я (?:немного )?боюсь,? что на этот этап работы выделено мало времени"
    r"|me preocupa que el tiempo asignado a esta etapa del proyecto no sea suficiente"
    r"|estou preocupad[oa] que o tempo reservado para esta etapa do projeto não seja suficiente", re.I,
)


_DECLINED = re.compile(
    r"[。.,，!！] *(?:[别別](?:[帮幫]我)?分析|(?:do not|don't) analy[sz]e (?:it|this)"
    r"|分析しないで(?:ください)?|분석하지 (?:마|마세요)|не анализируй(?: это)?"
    r"|no lo analices|não analise(?: isso)?)[。.!！]?\Z", re.I,
)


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


def prepare(host, turn):
    """A statement alone doesn't trigger an analysis or promote a background job."""
    if len(turn.text) > 240 or not turn.text.isprintable():
        return None
    text = normalize("NFKC", turn.text).strip().replace("’", "'")
    refusal = _DECLINED.search(text)
    sentence = text[:refusal.start()] if refusal else text
    if not _TIME_CONCERN.fullmatch(sentence.rstrip("。!.?").strip()):
        return None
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
    if not host.consider(issue, declined=bool(refusal)):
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
        item = propose(owner, issue)
        if item is not None and host.valid(item):
            host.last = item

    concern.proposal = ExpressionProposal(marker=marker, read=hint, submit=submit, topic=concern.line)
    return concern
