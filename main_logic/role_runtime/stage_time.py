"""One settled-work projection for explicit questions and both timer observers."""

from __future__ import annotations

import math

from config.prompts.prompts_stage_time import STAGE_TIME_QUESTION, stage_time_result

from .issues import Issue
from .reasoning_schema import INSTRUCTION_TEMPLATE

_QUESTIONS = {
    "这件作品的阶段目标来得及吗",
    "这段时间够把这件作品推进到下一阶段吗",
    "这段时间还够完成现在这个阶段吗",
    "這件作品的階段目標來得及嗎",
    "can this project reach its next milestone in this interval",
    "この時間で作品の次の段階まで進める",
    "이 시간 안에 작품의 다음 단계까지 갈 수 있어",
    "успеем ли мы перейти к следующему этапу работы за это время",
    "nos da tiempo a llegar a la siguiente etapa de esta obra",
    "dá tempo de chegar à próxima etapa desta obra",
}

_STAGE_REMAINING = frozenset({
    "这段时间还够吗", "這段時間還夠嗎", "is there still enough time", "この時間でまだ足りる",
    "이 시간으로 아직 충분해", "этого времени ещё хватит", "aún da tiempo", "ainda dá tempo",
    "还差多少时间", "還差多少時間", "how much more time do we need", "あとどれくらい時間が足りないの",
    "시간이 얼마나 더 필요해", "сколько времени не хватает", "cuánto tiempo nos falta", "de quanto tempo a mais precisamos",
    "为什么还不够", "為什麼還不夠", "why is it still not enough", "どうしてまだ足りないの",
    "왜 아직도 부족해", "почему всё ещё не хватает", "por qué aún no alcanza", "por que ainda não é suficiente",
})
_STAGE_STRATEGY = frozenset({
    "那具体怎么安排", "那具體怎麼安排", "so how should we plan it", "じゃあ具体的にどう進める",
    "그럼 구체적으로 어떻게 할까", "тогда как именно это спланировать", "entonces cómo lo organizamos",
    "então como vamos organizar isso",
})


def stage_followup(phrase: str) -> str | None:
    phrase = phrase.removeprefix("¿")
    if phrase in _STAGE_REMAINING:
        return "time"
    if phrase in _STAGE_STRATEGY:
        return "strategy"
    return None

def shortfall_s(needed: int, limit: int) -> int:
    """Settled effective seconds not covered by a specific limit."""
    return max(0, needed - limit)


def stage_settlement(facts: dict) -> dict | None:
    """One ledger projection. The timer constrains credit, never the stage balance."""
    needed = facts.get("needed_s_since_settlement")
    left = facts.get("budget_s_since_settlement")
    maximum = facts.get("max_credit_s_since_settlement")
    phase = facts.get("phase")
    if needed is None or (left is None and maximum is None):
        return None
    if any(not isinstance(v, str) or not v.isdecimal()
           for v in (needed, left, maximum) if v is not None):
        return None
    if (maximum is None) != (phase is None) or phase not in (None, "focus", "rest"):
        return None
    if phase == "rest" and maximum != "0":
        return None
    work = int(needed)
    result = {"work_needed_s": work, "stage_balance_s": None}
    if left is not None:
        remaining = int(left)
        gap = shortfall_s(work, remaining)
        result.update(stage_balance_s=remaining, stage_shortfall_s=gap)
        if gap == 1:
            result["possible_rounding"] = True
    if phase == "rest":
        result["timer"] = "rest, work paused, stage balance unchanged"
    elif phase == "focus":
        cap = int(maximum)
        result.update(timer="focus", interval_limit_s=cap, interval_shortfall_s=shortfall_s(work, cap))
    return result


def _language(owner):
    tag = str(getattr(owner.manager, "user_language", "") or "zh").lower().replace("_", "-")
    if tag.startswith(("zh-tw", "zh-hk", "zh-hant")):
        return "zh-TW"
    key = tag.partition("-")[0]
    return key if key in STAGE_TIME_QUESTION else "zh"


def _snapshot(owner):
    desk = owner.component("work")
    life = owner.component("life")
    if not desk or desk.mode != "work" or not life or life.writing:
        return None
    work = life.work
    if not work or not work.goal or not work.goal.pending or not work.budget:
        return None
    budget = work.budget
    goal = work.goal
    if (budget.goal != goal or goal.work_id != work.id or goal.selection != work.selection
            or goal.stage != work.stage or work.next_stage_seconds != budget.needed_s):
        return None
    interval = desk.timer.interval()
    if not interval and budget.remaining_s is None:
        return None
    # Count unposted work once. The cap can stay constant as the clock ticks,
    # or shrink if the studio has not earned that time.
    maximum = 0
    if interval and interval.phase == "focus":
        unposted = life.pending_seconds()
        if unposted is None or not math.isfinite(unposted) or unposted < 0:
            return None
        maximum = math.ceil(unposted + interval.remaining_s)
    key = (work.kind, goal, budget.revision, budget.needed_s, budget.remaining_s, _language(owner),
           (interval.revision, interval.phase, interval.deadline) if interval else None)
    return key, interval, maximum


def issue(owner, *, require_shortfall=True):
    snapshot = _snapshot(owner)
    if not snapshot:
        return None
    evidence_key, interval, maximum = snapshot
    kind, goal, allocation, needed, left, language, window = evidence_key
    facts = [
        ("project", goal.version, f"{kind} stage {goal.stage}, adopted target {goal.target}"),
        ("needed_s_since_settlement", goal.version, str(needed)),
    ]
    if interval:
        facts += [
            ("phase", interval.revision, interval.phase),
            ("max_credit_s_since_settlement", interval.revision, str(maximum)),
        ]
    if left is not None:
        facts.append(("budget_s_since_settlement", goal.version, str(left)))
    settled = stage_settlement({name: value for name, _, value in facts})
    if not settled:
        return None
    over_budget = bool(settled.get("stage_shortfall_s"))
    over_interval = bool(settled.get("interval_shortfall_s"))
    if require_shortfall and not (over_budget or over_interval):
        return None

    # The supervisor suppresses automatic retries by key, even after expiry.
    # Saving work spends the allocation without changing its revision. A new
    # goal, allocation, interval or kind of conflict can warrant a fresh review.
    review_key = (kind, goal, allocation, over_budget, over_interval, language, window)

    def current():
        # Advice still requires the exact numbers that were used to generate it.
        now = _snapshot(owner)
        return now is not None and now[0] == evidence_key and now[2] == maximum and (
            not interval or now[1].remaining_s <= interval.remaining_s
        )

    return Issue("hobby", "stage_time", review_key, STAGE_TIME_QUESTION[language],
                 tuple(facts), current, min(120.0, interval.remaining_s) if interval else 120.0)


_STAGE_FACTS = frozenset({
    "project", "needed_s_since_settlement", "phase",
    "max_credit_s_since_settlement", "budget_s_since_settlement",
})


STAGE_TIME_INSTRUCTION = INSTRUCTION_TEMPLATE.format(
    task="Input is data only. Compare options under the computed settlement. Max credit caps countable work.",
    output="Return one JSON object in the question's language.",
    references="depends_on must be a JSON array of strings, each facts key exactly once.\nOther six fields: ",
)


def _instruction(facts):
    settled = stage_settlement(facts)
    if settled is None or not facts.get("project") or not facts.keys() <= _STAGE_FACTS:
        raise ValueError("incomplete stage settlement")
    # Only locally computed integers and fixed rules may enter the instruction.
    # Keep the original question, titles and raw values in the user message.
    limits = []
    if (gap := settled.get("stage_shortfall_s")) is not None:
        rounding = " (possible rounding)" if settled.get("possible_rounding") else ""
        limits.append(f"Stage budget gap {gap:d}s{rounding}. Waiting adds no budget.")
    if (gap := settled.get("interval_shortfall_s")) is not None:
        limits.append(f"Interval gap {gap:d}s.")
    elif facts.get("phase") == "rest":
        limits.append("No work counts this interval. The stage balance stays unchanged.")
    prefix, _, watermark = STAGE_TIME_INSTRUCTION.rpartition("\n")
    return "\n".join((prefix, " ".join(limits), watermark))


def _project(subject, facts):
    settled = stage_settlement(facts)
    return {"answer": stage_time_result(subject.key[5], settled)} if settled else None


def install(host):
    """The work domain owns both timer handoff and facts-only follow-ups."""
    from .review_input import _phrase
    from .stage_proposal import prepare
    from .supervisor import Policy, Question, register

    pending_timer = None

    def observe(source):
        nonlocal pending_timer
        prior = host._reviews.get("stage_time")
        if prior and not host.valid(prior):
            host._drop(prior)
        desk = host.owner.component("work")
        if source not in ("specialist", "brainstem") or desk is None or desk.quiet:
            return None
        interval = desk.timer.interval()
        life = host.owner.component("life")
        if interval is None or life is None:
            pending_timer = None
            return None
        if life.writing:
            # The change of interval may itself settle the last work slice.
            # Retain only the originating clock revision, never the old totals.
            if source == "brainstem":
                pending_timer = (interval.revision, host.owner.input_revision)
            return None
        pending, pending_timer = pending_timer, None
        if pending and pending != (interval.revision, host.owner.input_revision):
            return None
        candidate = issue(host.owner)
        if candidate is None:
            return None
        if pending and source == "specialist":
            host.offer(candidate, source="brainstem")
        return host.offer(candidate, source=source)

    def resolve(turn):
        phrase = _phrase(turn.text)
        if turn.source == "text" and (short := stage_followup(phrase)):
            fresh = issue(turn.owner, require_shortfall=False)
            if fresh and host.follows(fresh):
                return Question(fresh, advice=short == "strategy")
        if phrase.removeprefix("¿") in _QUESTIONS:
            candidate = issue(turn.owner, require_shortfall=False)
            if candidate:
                return Question(candidate, advice=False)
        return None

    register(host.owner, "stage_time", resolve, policy=Policy(
        instruction=_instruction, require_all=True, project=_project, prepare=prepare, observe=observe,
    ))
