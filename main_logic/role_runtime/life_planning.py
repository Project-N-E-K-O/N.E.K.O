"""Read-only plans for two settled drafts and a shared naming date.

The shelf can always calculate a next step. Only its explicit review action
may ask for a second opinion, never a timer, a save, or a chat turn.
"""

from __future__ import annotations

from . import settings, supervisor
from .action_confirm import Controller
from .issues import Issue
from .reasoning_schema import INSTRUCTION_TEMPLATE
from .runtime import SessionScope

_PURPOSE = "life_plan"
_RULES = INSTRUCTION_TEMPLATE.format(
    task="Compare reversible next steps using only the settled facts. Preserve both drafts and the "
         "joint naming date. Never choose a title, assume future work time or change a commitment.",
    output="Reply in the requested language with exactly one JSON object.",
    references="depends_on must list every fact key once. The other fields are ",
)


class _ShelfLifetime:
    """A session may start and end between two reads of an idle shelf."""

    def __init__(self, host):
        self.host = host
        self.last_end = None

    def session_ended(self, session):
        manager = self.host.owner.manager
        active = getattr(manager, "session", None)
        # Shutdown usually detaches the client before notifying components.
        # A late notification for a previous client cannot retire its successor.
        if session is None or (active is not None and active is not session):
            return
        # Retrying shutdown of the same generation must not revoke a new idle request.
        self.last_end = getattr(manager, "_session_generation", None) or object()
        self.host.active(_PURPOSE)  # Retire the old request without waiting for a page read.


def _issue(owner, studio, agenda, today, controller):
    from utils.language_utils import normalize_language_code

    language = getattr(owner.manager, "user_language", None)
    locale = normalize_language_code(language or "zh", format="full")
    session = SessionScope(owner)
    generation = owner.reload_generation
    lifetime = owner.component(_PURPOSE)
    last_end = lifetime.last_end

    def current():
        # A connected shelf can precede the first chat session. Let that
        # session open exactly once. Ordinary chat turns don't own this view.
        return (
            lifetime.last_end == last_end
            and session.current(owner, owner.input_revision, generation, allow_start=True)
            and controller.current(owner.manager)
            and getattr(owner.manager, "user_language", None) == language
            and owner.component("life") is studio and studio.today() == today
            and studio.settled_agenda() == agenda
        )

    cover, journal = agenda.cover, agenda.journal
    # IDs stay in the host's private comparison key. No titles, raw content,
    # precise calendar dates, chat history or role identifiers go to the model.
    return Issue(
        kind="hobby", purpose=_PURPOSE,
        key=(agenda.revision, today, agenda.naming_day, cover.id, cover.seconds, journal.id, journal.seconds, locale),
        question="Work on cover layout with the title left open, or continue the short story first? "
                 f"Suggest a checkpoint, when to reconsider and what needs the user's choice. Reply in {locale}.",
        facts=(
            ("joint_cover_naming_in_days", agenda.revision, str((agenda.naming_day - today).days)),
            ("cover_to_next_stage_s", cover.stage, str(cover.next_stage_seconds)),
            ("story_to_next_stage_s", journal.stage, str(journal.next_stage_seconds)),
        ),
        current=current, ttl=120.0,
    )


def plan(owner, *, request: bool = False) -> dict | None:
    """Project a shelf read immediately, even when the optional service is slow."""
    studio = owner.component("life")
    if studio is None:
        return None
    host = owner.component("reviews")
    prior = host.active(_PURPOSE) if host else None
    agenda = studio.settled_agenda()
    if (not agenda or not agenda.naming_day or not agenda.cover or not agenda.journal
            or agenda.naming_cover != agenda.cover):
        return None
    cover, journal = agenda.cover, agenda.journal
    layout_s, story_s = cover.next_stage_seconds, journal.next_stage_seconds
    if layout_s is None or story_s is None:
        return None

    today = studio.today()
    days = (agenda.naming_day - today).days
    # Don't recommend bringing a cover to its final stage before the joint
    # decision. This is guidance only. The ledger retains all earned time.
    options = days > 0 and cover.stage < 3
    step = "name_together"
    if days > 0:
        step = "cover_layout" if options and (days == 1 or layout_s <= story_s) else "journal"
    view = dict(next=step, naming_day=agenda.naming_day.isoformat(), status="local",
                cover_needed_s=layout_s, journal_needed_s=story_s)
    if not options or not host or _PURPOSE not in host.resolvers or not settings.deliberation_enabled():
        return view
    controller = Controller(owner.manager)
    if not controller.current(owner.manager):
        return view
    if request is True:
        prior = host.offer(_issue(owner, studio, agenda, today, controller), source="expression")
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
    if host.active(_PURPOSE):
        agenda = studio.settled_agenda()
        if agenda is not None:
            host.offer(_issue(owner, studio, agenda, studio.today(), Controller(owner.manager)), source=source)


def _changed(owner):
    from . import life_surface

    if studio := owner.component("life"):
        life_surface.changed(studio)


def install(host):
    host.owner.attach(_PURPOSE, _ShelfLifetime(host))
    supervisor.register(host.owner, _PURPOSE, lambda turn: None, policy=supervisor.Policy(
        instruction=lambda facts: _RULES, require_all=True, view_changed=lambda: _changed(host.owner),
    ))
