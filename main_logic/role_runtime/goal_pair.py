"""Read settled milestones from one verified snapshot."""

from main_logic.hobby_ledger import StageBudget


def _stage(stage) -> dict | None:
    budget = stage if isinstance(stage, StageBudget) else None
    goal = budget.goal if budget else stage
    if not goal or not goal.target:
        return None
    if not goal.pending:
        return {"reached": goal.target, "next_goal": "not_adopted"}
    if not budget:
        return None
    result = {"target": goal.target, "work_needed_s": budget.needed_s}
    if budget.remaining_s is not None:
        result["budget_remaining_s"] = budget.remaining_s
        result["shortfall_s"] = max(0, budget.needed_s - budget.remaining_s)
    return result


def describe(work, *, kind: str | None = None) -> dict:
    """One transaction's settled figures. Never project a receipt as another target."""
    drafts = {work.kind: work.budget or work.goal} if not work.complete or kind == work.kind else {}
    if work.other_stage:
        other, stage = work.other_stage
        drafts[other] = stage
    settled = {name: facts for name, stage in drafts.items() if (facts := _stage(stage))}
    basis = "credited work at last settlement"
    if kind:
        return {"basis": basis, kind: settled.get(kind, {"status": "no_verified_target"})}
    if set(settled) != {"journal", "cover"}:
        return {"stage_comparison": "need_two_adopted_drafts", **settled, "basis": basis}
    facts = {"stage_comparison": "ready", "basis": basis, **settled}
    needed = {name: item["work_needed_s"] for name, item in settled.items() if "work_needed_s" in item}
    if needed:
        closest = min(needed, key=needed.get)
        facts["least_work_to_next_target"] = "tie" if len(set(needed.values())) < len(needed) else closest
    return facts
