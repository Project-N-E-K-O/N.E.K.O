"""Read-only plans for two settled drafts and a shared naming date.

The shelf can always calculate a next step. Only its explicit review action
may ask for a second opinion, never a timer, a save, or a chat turn.
"""

from __future__ import annotations

from dataclasses import replace

from . import settings, supervisor
from .action_confirm import Controller
from .issues import Issue
from .reasoning_schema import INSTRUCTION_TEMPLATE
from .runtime import FirstSessionScope
from .sessions import SessionBusy

_PURPOSE = "life_plan"
_RULES = INSTRUCTION_TEMPLATE.format(
    task="Compare reversible next steps using only the settled facts. Preserve both drafts and the "
         "joint naming date. Never choose a title, assume future work time or change a commitment.",
    output="Reply in the requested language with exactly one JSON object.",
    references="depends_on must list every fact key once. The other fields are ",
)


class _ShelfLifetime:
    """Withdraw a stale request without waiting for a page read."""

    def __init__(self, host):
        self.host = host

    def session_ended(self, session):
        self.host.active(_PURPOSE)


def next_step(agenda, today):
    """The local decision shared by the displayed plan and its action version."""
    if (not agenda or not agenda.naming_day or not agenda.cover or not agenda.journal
            or agenda.naming_cover != agenda.cover):
        return None
    layout_s = agenda.cover.next_stage_seconds
    story_s = agenda.journal.next_stage_seconds
    if layout_s is None or story_s is None:
        return None
    days = (agenda.naming_day - today).days
    if days <= 0:
        return "name_together"
    # Leave the title open before the joint decision. The ledger still
    # credits all earned time even if the user chooses to finish the cover.
    if agenda.cover.stage < 3 and (days == 1 or layout_s <= story_s):
        return "cover_layout"
    return "journal"


def _same_stage(previous, current):
    return (current.seconds >= previous.seconds and current.stage == previous.stage
            and replace(current, seconds=previous.seconds) == previous)


def _issue(owner, studio, agenda, today, controller, step):
    from utils.language_utils import normalize_language_code

    language = getattr(owner.manager, "user_language", None)
    locale = normalize_language_code(language or "zh", format="full")
    session = FirstSessionScope(owner)
    generation = owner.reload_generation
    selected = studio.work.id, studio.work.selection
    last = agenda

    def current():
        nonlocal last
        # A connected shelf can precede the first chat session. Let that
        # session open exactly once. Ordinary chat turns don't own this view.
        if not (
            session.current(owner, owner.input_revision, generation)
            and controller.current(owner.manager)
            and getattr(owner.manager, "user_language", None) == language
            and owner.component("life") is studio and studio.today() == today
        ):
            return False
        now = studio.settled_agenda(allow_credit=True, allow_visit=True)
        if now is None:
            # Keep only the original ticket while an automatic visit retries.
            # plan() requires a settled agenda before it can display an answer.
            return studio.writing and studio.retrying_visit(selected)
        if (next_step(now, today) != step or now.revision != agenda.revision
                or now.naming_day != agenda.naming_day
                or (studio.work.id, studio.work.selection) != selected
                or not _same_stage(last.cover, now.cover)
                or not _same_stage(last.journal, now.journal)):
            return False
        # Observe monotonic progress, never rewrite the request's cited facts.
        last = now
        return True

    cover, journal = agenda.cover, agenda.journal
    # IDs stay in the host's private comparison key. No titles, raw content,
    # precise calendar dates, chat history or role identifiers go to the model.
    return Issue(
        kind="hobby", purpose=_PURPOSE,
        key=(agenda.revision, today, agenda.naming_day, selected, cover.id, cover.seconds,
             journal.id, journal.seconds, locale),
        question="Work on cover layout with the title left open, or continue the short story first? "
                 f"Suggest a checkpoint, when to reconsider and what needs the user's choice. Reply in {locale}.",
        facts=(
            ("joint_cover_naming_in_days", agenda.revision, str((agenda.naming_day - today).days)),
            ("cover_to_next_stage_s", cover.stage, str(cover.next_stage_seconds)),
            ("story_to_next_stage_s", journal.stage, str(journal.next_stage_seconds)),
        ),
        current=current, ttl=120.0,
    )


def plan(owner, *, request: bool = False, requested_at: float | None = None) -> dict | None:
    """Project a shelf read immediately, even when the optional service is slow."""
    studio = owner.component("life")
    if studio is None:
        return None
    host = owner.component("reviews")
    prior = host.active(_PURPOSE) if host else None
    agenda = studio.settled_agenda()
    today = studio.today()
    step = next_step(agenda, today)
    if step is None:
        return None
    options = agenda.naming_day > today and agenda.cover.stage < 3
    view = dict(next=step, naming_day=agenda.naming_day.isoformat(), status="local",
                cover_needed_s=agenda.cover.next_stage_seconds, journal_needed_s=agenda.journal.next_stage_seconds)
    if (not options or not host or _PURPOSE not in host.resolvers or not settings.deliberation_enabled()
            or not owner.kernel.supports_children(2)):
        return view
    controller = Controller(owner.manager)
    if not controller.current(owner.manager):
        return view
    # Busy is a refusal before dispatch. Keep the manual action available,
    # leaving the supervisor's record in place until the user asks again.
    if prior is not None and prior.status == "busy":
        prior = None
    if request is True and prior is None:
        issue = _issue(owner, studio, agenda, today, controller, step)
        if requested_at is not None:
            # Waiting for an active credit write spends the original window.
            issue = replace(issue, _start=min(issue._start, requested_at))
        try:
            prior = host.offer(issue, source="expression", raise_on_busy=True)
        except SessionBusy:
            view["status"] = "available"
            return view
        if prior is None:
            return view
    if prior is None:
        view["status"] = "available"
    elif prior.status == "pending":
        view["status"] = "pending"
    elif advice := host.read(prior):
        view["status"] = "ready"
        view["advice"] = {k: v for k, v in advice.items() if k != "depends_on"}
    return view


def refresh(owner, *, source: str) -> None:
    """A matching desk or clock observation only joins a manual request."""
    host = owner.component("reviews")
    studio = owner.component("life")
    if not host or not studio or source not in ("specialist", "brainstem"):
        return
    # Disabling creation clears the committed view synchronously. Retire its
    # request even if an unrelated reader is draining, before a re-enable can
    # load the same appointment and make the old evidence appear current.
    if studio.writing and not studio.disabled:
        return
    if prior := host.active(_PURPOSE):
        # active() verified the current selection, stages and local order.
        # Join the original facts and deadline even after a clock settlement.
        host.offer(prior.issue, source=source)


def has_active_review(owner) -> bool:
    """Check the registered shelf decision without admitting a new request."""
    host = owner.component("reviews")
    return host is not None and host.active(_PURPOSE) is not None


def _changed(owner):
    from . import life_surface

    if studio := owner.component("life"):
        life_surface.changed(studio, review_changed=True)


def install(host):
    host.owner.attach(_PURPOSE, _ShelfLifetime(host))
    supervisor.register(host.owner, _PURPOSE, lambda turn: None, policy=supervisor.Policy(
        instruction=lambda facts: _RULES, require_all=True, view_changed=lambda: _changed(host.owner),
    ))
