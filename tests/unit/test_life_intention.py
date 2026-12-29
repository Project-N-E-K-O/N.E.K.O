"""The shelf reads real saved work and never opens a model or a new draft."""

from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from main_logic.hobby_ledger import WORK_SECONDS, HobbyLedger
from main_logic.role_runtime.life_agenda import NamingEdit
from main_logic.role_runtime.life_intention import describe
from tests.unit.test_installed_life import desk as desk
from tests.unit.test_life_surface import _act, pages as pages

DAY = date(2026, 12, 17)


def _desk(book, *, action="resume", reason="continue", today=DAY):
    work = book.snapshot(include_draft=True, include_stage_result=True)[0]
    choice = dict(
        work_id=work.id if work else None, decision=action, reason=reason,
        next="rest" if action == "rest" else work.kind if work and not work.complete else None,
    )
    return SimpleNamespace(
        today=lambda: today,
        settled_motivation=lambda: choice,
        settled_draft=lambda: work,
        settled_agenda=lambda: work.agenda if work else None,
    )


@pytest.mark.parametrize("minutes, reason", [(10, "checkpoint"), (15, "continue"), (20, "continue")])
def test_only_a_verified_overrun_suggests_an_earlier_checkpoint(tmp_path, minutes, reason):
    book = HobbyLedger(tmp_path, "a")
    draft = book.visit(DAY, choice="journal")
    assert book.change_stage_goal(draft.goal, cancel=False)
    assert book.change_stage_budget(book.snapshot()[0].budget, minutes=minutes)
    book.advance(draft.id, seconds=940, event_id="first")
    reopened = HobbyLedger(tmp_path, "a", create=False)
    desk = _desk(reopened)
    saved = desk.settled_draft()
    assert saved.prior_stage.delta_s == 900 - minutes * 60
    assert saved.next_stage_seconds == 860
    assert describe(desk) == {"next": "journal", "reason": reason}
    # Another draft cannot borrow the earlier result, even with the same role.
    book.visit(DAY, choice="cover")
    assert describe(_desk(book, action="switch", reason="try_another")) == {
        "next": "cover", "reason": "try_another",
    }
    book.visit(DAY, choice="journal")
    assert describe(_desk(book)) == {"next": "journal", "reason": reason}
    assert book.change_stage_goal(book.snapshot()[0].goal, cancel=False)
    assert describe(_desk(book)) == {"next": "journal", "reason": "continue"}
    assert book.snapshot()[0].budget.minutes is None


def test_an_old_checkpoint_cannot_follow_the_draft_forever(tmp_path, monkeypatch):
    book = HobbyLedger(tmp_path, "a")
    draft = book.visit(DAY, choice="cover")
    assert book.change_stage_goal(draft.goal, cancel=False)
    assert book.change_stage_budget(book.snapshot()[0].budget, minutes=10)
    book.advance(draft.id, seconds=900, event_id="first")
    desk = _desk(book)
    assert describe(desk)["reason"] == "checkpoint"
    book.advance(draft.id, seconds=600, event_id="later")
    assert describe(_desk(book))["reason"] == "continue"
    settled = desk.settled_draft().prior_stage.settled
    monkeypatch.setattr("main_logic.hobby_ledger.time", lambda: settled + 7 * 86400)
    assert describe(desk)["reason"] == "continue"


def test_due_naming_stays_with_its_cover_and_does_not_rename_or_overrule_a_story(tmp_path):
    book = HobbyLedger(tmp_path, "a")
    cover = book.visit(DAY, choice="cover")
    due = DAY + timedelta(days=1)
    assert NamingEdit(cover.id, 0, due).apply(book, today=DAY, authorized=lambda: True)
    assert describe(_desk(book, reason="commitment")) == {"next": "cover", "reason": "commitment"}
    assert describe(_desk(book, today=due)) == {"next": "cover", "reason": "naming_due"}
    book.visit(due, choice="journal")
    assert describe(_desk(book, today=due, reason="requested")) == {"next": "journal", "reason": "requested"}
    book.visit(due, choice="cover")
    book.advance(cover.id, seconds=2700, event_id="finish")
    assert describe(_desk(book, today=due))["reason"] == "naming_due"
    assert book.read_agenda().naming_day == due and book.read_agenda().latest_alias is None
    assert NamingEdit(cover.id, 1).apply(book, today=due, authorized=lambda: True)
    assert describe(_desk(book, today=due)) == {"next": None, "reason": "finished"}


def test_only_the_committed_decision_can_explain_a_rest_or_a_switch(tmp_path):
    book = HobbyLedger(tmp_path, "a")
    assert describe(_desk(book, action="rest", reason="fatigue")) == {"next": "rest", "reason": "fatigue"}
    book.visit(DAY, choice="cover")
    for action, reason in (("create", "feedback"), ("resume", "requested"), ("shelve", "set_aside")):
        desk = _desk(book, action=action, reason=reason)
        state = desk.settled_motivation()
        before = state.copy()
        del desk.settled_motivation  # The caller already read this frame's state.
        assert describe(desk, state=state) == {"next": "cover", "reason": reason}
        assert state == before
    state["work_id"] = "another"
    assert describe(desk, state=state) is None
    desk.settled_motivation = lambda: None
    assert describe(desk) is None


@pytest.mark.asyncio
async def test_installed_studio_recovers_only_the_same_drafts_earned_checkpoint(pages):
    open_role, _, now, day = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        initial = await _act(owner, "choose_journal")
        story = studio.work.id
        assert initial["activity"]["next"] == "journal" and initial["activity"]["reason"] == "requested"
        assert await studio.update_stage(
            studio.work, lambda book, work, valid: book.change_stage_goal(work.goal, cancel=False, authorized=valid),
        )
        assert await studio.update_stage(
            studio.work, lambda book, work, valid: book.change_stage_budget(work.budget, minutes=10, authorized=valid),
        )
        await _act(owner, "sync")
        assert (await _act(owner, "work"))["working"]
        now[0] += 940
        current = (await _act(owner, "leisure"))["activity"]
        assert current["next"] == "journal" and current["reason"] == "checkpoint"
        assert studio.work.prior_stage.delta_s == 300 and studio.work.seconds == 940
    finally:
        await owner.aclose()

    day[0] += timedelta(days=1)
    now[0] += 86400
    other, restored = open_role()
    try:
        reopened = (await _act(other, "sync"))["activity"]
        assert restored.work.id == story and not restored.working
        assert reopened["next"] == "journal" and reopened["reason"] == "checkpoint"
        selected = (await _act(other, "choose_cover"))["activity"]
        assert selected["next"] == "cover" and selected["reason"] == "requested"
        assert not other.input_revision and not other.manager.send_status.await_count
    finally:
        await other.aclose()


@pytest.mark.asyncio
async def test_practice_can_tip_a_close_choice_without_forcing_the_next_work(pages, tmp_path):
    open_role, _, now, day = pages

    async def next_work(role, kind):
        # Hold identity, date and earned time constant. Give no feedback and
        # no standing preference. Only the earlier piece differs between runs.
        root = tmp_path / kind
        day[0], now[0] = DAY, 0
        owner, studio = open_role(role, root=root)
        try:
            await _act(owner, "sync")
            await _act(owner, "choose_" + kind)
            await _act(owner, "work")
            now[0] += WORK_SECONDS
            finished = await _act(owner, "leisure")
            assert finished["work"]["complete"] and finished["activity"]["next"] is None
            original = studio.work
        finally:
            await owner.aclose()

        day[0] += timedelta(days=1)
        now[0] += 86400
        returning, studio = open_role(role, root=root)
        try:
            await _act(returning, "sync")
            frame = await _act(returning, "work")
            assert frame["working"] and frame["work"]["kind"] == studio.work.kind
            assert frame["activity"]["next"] == studio.work.kind
            assert frame["activity"]["reason"] not in (None, "feedback", "requested")
            assert studio.work.id != original.id and studio.work.seconds == 0
            assert frame["work"]["feedback"] is None and not returning.input_revision
            return studio.work.kind, frame["activity"]["reason"]
        finally:
            await returning.aclose()

    choices = [
        (await next_work(role, "cover"), await next_work(role, "journal"))
        for role in "abcd12345"
    ]
    assert (("cover", "practice"), ("journal", "practice")) in choices, choices
    assert any(cover[0] == journal[0] for cover, journal in choices), choices


@pytest.mark.parametrize("claim", ["reserve", "name", "new"])
def test_claim_from_an_older_shelf_prevents_replacing_a_parked_cover(tmp_path, monkeypatch, claim):
    from main_logic import hobby_archive, hobby_life
    from main_logic.hobby_ledger import cover_title_pair
    from tests.unit.test_life_protected_drafts import DAY as created, ROLE, _next_day, _prepare, _redirect

    book = HobbyLedger(tmp_path, ROLE)
    draft = _prepare(book)
    _redirect(book, created)
    story = _next_day(book)
    assert story.kind == "journal" and book.read_life()[2] == ("cover",)
    today = created + timedelta(days=1)
    later = today + timedelta(days=8)
    finished, _ = book.advance_interval(
        story.id, selection=story.selection, seconds=WORK_SECONDS, event_id="finish-story", credit_day=today, life=True,
    )
    assert finished.complete

    if claim != "new":
        # A v1 window can name the parked cover without selecting it. Its
        # transaction predates the optional protection flag on a choice.
        with monkeypatch.context() as legacy:
            legacy.setattr(hobby_life.Store, "protect", lambda self, work_id: None)
            old = HobbyLedger(tmp_path, ROLE, create=False)
            when = later if claim == "reserve" else today
            assert NamingEdit(draft.id, 0, when).apply(old, today=today, authorized=lambda: True)
            if claim == "name":
                choice = 1 - cover_title_pair(draft.title).index(draft.title)
                assert NamingEdit(draft.id, 1, choice=choice).apply(old, today=today, authorized=lambda: True)
    assert book.read().selection == finished.selection
    saved = book.read(draft.id)
    assert "cover" in book.read_life()[2]
    picked = book.visit(later, life=True, interest="cover", disposition="playful")
    if claim == "new":
        assert picked.kind == "cover" and picked.id != draft.id and picked.seconds == 0
        assert hobby_archive.read((tmp_path, ROLE), draft.id).content == saved.content
        state, entry, _ = book.read_life()
        assert entry.work_id == picked.id and entry.feedback is None
        assert state.next == "cover" and state.reason == "fresh_start"
        assert describe(_desk(book, action=state.decision, reason=state.reason)) == {
            "next": "cover", "reason": "fresh_start",
        }
    else:
        assert picked.kind == "journal"
        assert book.read(draft.id).content == saved.content
        assert hobby_archive.read((tmp_path, ROLE), draft.id) is None
        agenda = book.read_agenda()
        if claim == "reserve":
            assert agenda.naming_day == later and agenda.naming_cover.id == draft.id
        else:
            assert agenda.latest_named.id == draft.id and agenda.latest_alias == saved.title
