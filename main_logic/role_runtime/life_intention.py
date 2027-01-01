"""A single next step for the shelf, derived from committed role-local evidence."""

from __future__ import annotations


def describe(studio, *, state: dict | None = None) -> dict | None:
    """Read the studio snapshot synchronously. Never pick, credit or open a draft."""
    if state is None:
        state = studio.settled_motivation()
    if not state:
        return None
    work = studio.settled_draft()
    if state["work_id"] != (work.id if work else None):
        return None

    # A real pause takes precedence over yesterday's progress. A completed
    # piece alone says nothing about fatigue or what to make next.
    target = state["next"]
    reason = state["reason"]
    if state["decision"] == "rest" and target == "rest":
        return {"next": target, "reason": reason}
    if not work:
        return None

    # The reservation belongs to one cover even after completion. Never
    # redirect a user's current story or point to a newer, unrelated cover.
    agenda = studio.settled_agenda()
    if (work.kind == "cover" and agenda and agenda.naming_cover and agenda.naming_cover.id == work.id
            and agenda.naming_day and agenda.naming_day <= studio.today()):
        return {"next": "cover", "reason": "naming_due"}
    if work.complete:
        return {"next": None, "reason": "finished"}
    if target != work.kind:
        return None

    # Only the immediately preceding, verified allocation on this draft can
    # suggest an earlier checkpoint. A role-wide result can belong to another
    # piece. Neither estimate changes the chosen work or sets a budget.
    prior = work.prior_stage
    remaining = work.next_stage_seconds
    if (prior and prior.precedes(work) and prior.current() and remaining is not None
            and 0 < prior.delta_s < remaining):
        reason = "checkpoint"
    return {"next": target, "reason": reason}
