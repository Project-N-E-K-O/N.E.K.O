"""Scripted local creations, replayable earned-time events and role isolation."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
import sqlite3
import xml.etree.ElementTree as ET

import pytest

from main_logic import hobby_ledger
from main_logic.hobby_ledger import HobbyLedger

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 12)
LATER = DAY + timedelta(days=90)


def _finish(ledger, work):
    return ledger.advance(
        work.id, seconds=2700, event_id=work.id, selection=work.selection
    )


def test_autonomous_visit_needs_no_task_and_earns_nothing_while_away(tmp_path):
    ledger = HobbyLedger(tmp_path, "A")
    assert ledger.read() is None and not ledger.shelf()
    work = ledger.visit(DAY)
    assert work.kind in ("cover", "journal") and work.content
    assert ledger.visit(DAY) == work
    assert HobbyLedger(tmp_path, "A").visit(LATER) == work
    assert ledger.preferences() == {}
    assert work.seconds == 0 and work.stage == 1
    assert not work.complete
    done = _finish(ledger, work)
    assert ledger.visit(LATER) == done
    assert len(ledger.shelf()) == 1
    assert ledger.visit(LATER + timedelta(days=1)).id != work.id


def test_reentry_resumes_another_draft_before_keeping_todays_finished_work(tmp_path):
    book = HobbyLedger(tmp_path, "A")
    story = book.visit(DAY, choice="journal")
    book.advance(story.id, seconds=45.5, event_id="story-progress")
    cover = _finish(book, book.visit(DAY, choice="cover"))
    assert cover.complete

    reopened = HobbyLedger(tmp_path, "A")
    resumed = reopened.visit(DAY)
    assert resumed.id == story.id and resumed.seconds == 45.5
    assert resumed.selection > cover.selection
    assert reopened.visit(DAY) == resumed
    done = _finish(reopened, resumed)
    assert reopened.visit(DAY) == done
    assert len(reopened.shelf()) == 2


@pytest.mark.parametrize("baseline, minutes, earned, balance, gap", [
    (0, 15, 0.5, 900, 0),       # 899.5 seconds needed and available
    (59.5, 14, 0.25, 840, 1),   # a real half-second deficit
    (59, 14, 0.5, 840, 1),      # exactly one second short
    (0, 1, 60.5, 0, 840),       # already spent the entire allowance
    (60, 14, 1, 839, 0),        # exactly funded, integral
])
def test_stage_and_draft_comparison_agree_on_fractional_work(tmp_path, baseline, minutes, earned, balance, gap):
    from main_logic.role_runtime.goal_pair import describe
    from main_logic.role_runtime.stage_time import stage_settlement

    book = HobbyLedger(tmp_path, "A")
    story = book.visit(DAY, choice="journal")
    if baseline:
        story = book.advance(story.id, seconds=baseline, event_id="before-budget")
    assert book.change_stage_goal(story.goal, cancel=False)
    assert book.change_stage_budget(book.read().budget, minutes=minutes)
    budget = book.advance(story.id, seconds=earned, event_id="after-budget").budget
    assert budget.credited_s == baseline + earned and budget.baseline_s == baseline
    assert budget.remaining_s == balance
    stage = stage_settlement({
        "needed_s_since_settlement": str(budget.needed_s),
        "budget_s_since_settlement": str(budget.remaining_s),
    })
    assert stage["stage_shortfall_s"] == gap

    cover = book.visit(DAY, choice="cover")
    assert book.change_stage_goal(cover.goal, cancel=False)
    pair = describe(book.snapshot(include_draft=True)[0])
    assert pair["stage_comparison"] == "ready"
    assert pair["journal"]["shortfall_s"] == gap


def test_read_by_id_distinguishes_unselected_from_active_revision_zero(tmp_path):
    book = HobbyLedger(tmp_path, "A")
    previous = book.visit(DAY, choice="journal")
    current = book.visit(DAY, choice="cover")
    with closing(sqlite3.connect(book.path)) as db, db:
        db.execute("UPDATE book SET selection=0")

    active = book.read(current.id)
    assert active.selection == 0 and active.goal is not None and active.goal.selection == 0
    assert book.read().goal == book.snapshot()[0].goal == active.goal
    archived = book.read(previous.id)
    assert archived.selection == 0 and archived.goal is None and archived.budget is None
    resumed = book.visit(DAY, choice="journal")
    assert resumed.selection == 1 and resumed.goal == book.read(previous.id).goal
    assert book.read(current.id).goal is None


def test_switch_drafts_resume_and_reject_late_credits_even_after_return(tmp_path):
    ledger = HobbyLedger(tmp_path, "A")
    cover = ledger.visit(DAY, choice="cover")
    updated = ledger.advance(cover.id, seconds=123.25, event_id="one")
    journal = ledger.visit(DAY, choice="journal")
    assert journal.kind == "journal" and journal.stage == 1
    assert ledger.advance(cover.id, seconds=200, event_id="switched") is None
    back = HobbyLedger(tmp_path, "A").visit(LATER, choice="cover")
    assert back.selection != cover.selection
    assert back.id == cover.id and back.seconds == updated.seconds
    assert (
        ledger.advance(
            back.id, seconds=100, event_id="first-late", selection=cover.selection
        )
        is None
    )
    assert ledger.advance(back.id, seconds=100, event_id="switched") == back
    assert ledger.advance(back.id, seconds=100, event_id="one") == back
    assert ledger.visit(LATER, choice="journal").id == journal.id
    assert ledger.visit(LATER, choice="cover").content == updated.content
    assert len(ledger.shelf()) == 2


@pytest.mark.parametrize("kind, extension", [("cover", ".svg"), ("journal", ".md")])
def test_actual_stages_and_immutable_original_survive_template_changes(
    tmp_path, monkeypatch, kind, extension
):
    ledger = HobbyLedger(tmp_path, "A")
    work = ledger.visit(DAY, choice=kind)
    outputs = [work.content]
    for i in range(1, 4):
        work = ledger.advance(work.id, seconds=900, event_id=str(i))
        assert work.stage == i + 1
        outputs.append(work.content)
    assert len(set(outputs)) == 4
    assert work.complete and work.extension == extension
    if kind == "cover":
        for svg in outputs:
            assert ET.fromstring(svg).tag == "{http://www.w3.org/2000/svg}svg"
            assert "<script" not in svg and "href=" not in svg
    else:
        assert work.content.startswith("# " + work.title)
        assert len(work.content) > 80

    def no_redraw(*a):
        raise AssertionError("must read the saved original")

    monkeypatch.setattr(hobby_ledger, "_render", no_redraw)
    reopened = HobbyLedger(tmp_path, "A")
    reopened.prefer("style", "gentle")
    assert reopened.read(work.id) == work
    assert not hasattr(reopened.shelf()[0], "content")


@pytest.mark.parametrize(
    "kind, unlock", [("cover", "B  /  TRACKS"), ("journal", "另一种结尾")]
)
def test_only_distinct_completions_unlock_a_new_form(tmp_path, kind, unlock):
    ledger = HobbyLedger(tmp_path, "A")
    works = []
    for n in range(3):
        work = ledger.visit(DAY, choice=kind)
        done = _finish(ledger, work)
        works.append(done)
        assert (unlock in done.content) == (n == 2)
        assert _finish(ledger, work) == done
        skill = ledger.skills()[kind]
        assert skill.completed == n + 1 and skill.progress == min(1, (n + 1) / 2)
        assert skill.level == (1 if n == 0 else 2)
    assert len({w.title for w in works}) == 3
    assert [i.id for i in ledger.shelf(offset=1, limit=1)] == [works[1].id]
    other = "journal" if kind == "cover" else "cover"
    assert ledger.skills()[other].completed == 0


def test_preference_corrections_deletion_and_one_use_consumption(tmp_path):
    ledger = HobbyLedger(tmp_path, "A")
    ledger.prefer("favorite", "journal")
    journal = ledger.visit(DAY)
    assert journal.kind == "journal"
    ledger.prefer("favorite", "cover")
    assert ledger.visit(LATER).id == journal.id
    ledger.prefer("cover_style", "gentle")
    assert ledger.read().content == journal.content
    _finish(ledger, journal)
    cover = ledger.visit(LATER + timedelta(days=1))
    assert cover.kind == "cover"
    ledger.prefer("palette", "mint")
    ledger.prefer("next_palette", "orange")
    work = ledger.advance(cover.id, seconds=900, event_id="work")
    assert "#b8503f" in work.content
    ledger.prefer("next_palette", None)
    assert "#32796a" in ledger.read().content
    ledger.prefer("next_palette", "blue")
    other = ledger.visit(LATER, choice="journal")
    _finish(ledger, other)
    reopened = HobbyLedger(tmp_path, "A")
    assert reopened.preferences()["next_palette"] == "blue"
    done = _finish(reopened, reopened.visit(LATER, choice="cover"))
    assert "#3067a1" in done.content
    assert "next_palette" not in ledger.preferences()
    later = _finish(ledger, ledger.visit(LATER, choice="cover"))
    assert "#32796a" in later.content
    ledger.prefer("palette", None)
    assert ledger.read(done.id).content == done.content
    assert ledger.read(later.id).content == later.content
    assert "palette" not in HobbyLedger(tmp_path, "A").preferences()


@pytest.mark.parametrize("later", [None, "cover", "journal"])
@pytest.mark.parametrize("colour", ["blue", None])
def test_stale_cover_colour_cannot_change_a_later_request(tmp_path, later, colour):
    first, second = HobbyLedger(tmp_path, "A"), HobbyLedger(tmp_path, "A")
    draft = first.visit(DAY, choice="cover")
    assert first.prefer("next_palette", "mint", cover_target=draft.id) is True
    done = _finish(second, draft)
    if later:
        second.visit(LATER, choice=later)
    second.prefer("next_palette", "orange")
    before = second.snapshot()
    archived = second.read(draft.id)  # An inactive work has no live selection.
    assert archived.content == done.content
    assert first.prefer("next_palette", colour, cover_target=draft.id) is False
    assert second.snapshot() == before
    assert second.read(draft.id) == archived
    assert second.preferences() == {"next_palette": "orange"}


@pytest.mark.parametrize("missing_index", [False, True], ids=["only-current", "missing-index"])
def test_optional_draft_snapshot_preserves_the_current_book(tmp_path, missing_index):
    book = HobbyLedger(tmp_path, "A")
    if missing_index:
        story = book.visit(DAY, choice="journal")
        assert book.change_stage_goal(story.goal, cancel=False)
        assert book.change_stage_budget(book.read().budget, minutes=10)
    cover = book.visit(DAY, choice="cover")
    if missing_index:
        assert book.change_stage_goal(cover.goal, cancel=False)
        assert book.change_stage_budget(book.read().budget, minutes=20)
        kind, other = book.snapshot(include_draft=True)[0].other_stage
        assert kind == "journal" and other.goal.work_id == story.id and other.minutes == 10
        with closing(sqlite3.connect(book.path)) as db:
            db.execute("DROP INDEX draft")
            db.commit()

    reopened = HobbyLedger(tmp_path, "A", create=False)
    before = reopened.path.read_bytes()
    current = reopened.read()
    work, skills, preferences, draft = reopened.snapshot(include_draft=True)
    assert work.other_stage is None
    assert work == current and work.id == draft == cover.id
    assert (work.goal, work.budget) == (current.goal, current.budget)
    assert (work, skills, preferences, draft) == reopened.snapshot()
    assert reopened.path.read_bytes() == before


def test_target_is_the_cover_draft_even_when_a_story_is_active(tmp_path):
    ledger = HobbyLedger(tmp_path, "A")
    draft = ledger.visit(DAY, choice="cover")
    story = ledger.visit(DAY, choice="journal")
    assert ledger.snapshot()[-1] == draft.id
    assert ledger.prefer("next_palette", "blue", cover_target=story.id) is False
    assert ledger.prefer("next_palette", "orange", cover_target=draft.id) is True
    assert ledger.preferences() == {"next_palette": "orange"}
    assert ledger.read() == story
    assert ledger.prefer("next_palette", None, cover_target=draft.id) is True
    assert ledger.preferences() == {}
    with pytest.raises(ValueError):
        ledger.prefer("favorite", "cover", cover_target=draft.id)
    with pytest.raises(ValueError):
        ledger.prefer("next_palette", "blue", cover_target="")


def test_failed_save_rolls_back_slot_receipt_preference_and_skill(
    tmp_path, monkeypatch
):
    ledger = HobbyLedger(tmp_path, "A")
    ledger.prefer("next_palette", "blue")
    original = ledger.visit(DAY, choice="cover")
    render = hobby_ledger._render

    def fail_after_drawing(*args):
        render(*args)
        raise OSError("synthetic interrupted save")

    with monkeypatch.context() as patch:
        patch.setattr(hobby_ledger, "_render", fail_after_drawing)
        with pytest.raises(OSError):
            _finish(ledger, original)
        with pytest.raises(OSError):
            ledger.prefer("next_palette", None)
        with pytest.raises(OSError):
            ledger.visit(DAY, choice="journal")
    ledger = HobbyLedger(tmp_path, "A")
    assert ledger.read() == original and len(ledger.shelf()) == 1
    assert ledger.preferences() == {"next_palette": "blue"}
    assert ledger.skills()["cover"].completed == 0
    assert _finish(ledger, original).complete
    assert ledger.preferences() == {}
    assert ledger.skills()["cover"].completed == 1


def test_concurrent_accounts_counter_precision_and_content_isolation(tmp_path):
    a = HobbyLedger(tmp_path / "profile-1", "../role-one")
    b = HobbyLedger(tmp_path / "profile-1", "role-two")
    c = HobbyLedger(tmp_path / "profile-2", "../role-one")
    assert a.path.parent == tmp_path / "profile-1" / "hobbies"
    a.prefer("favorite", "cover")
    w = a.visit(DAY)
    assert b.read(w.id) is None and c.read(w.id) is None
    assert not b.preferences() and not c.preferences()
    other = b.visit(DAY, choice="cover")
    assert b.advance(w.id, seconds=1, event_id="e") is None
    assert b.advance(other.id, seconds=1, event_id="e").seconds == 1
    for i, seconds in enumerate((1356.6, 852.8, 490.6)):
        done = a.advance(w.id, seconds=seconds, event_id=f"opaque-secret-id-{i}")
    assert done.complete
    assert b.read().seconds == 1
    data = a.path.read_bytes()
    assert b"../role-one" not in data and b"opaque-secret-id" not in data


def test_two_windows_do_not_credit_the_same_time_twice(tmp_path):
    def run(_):
        ledger = HobbyLedger(tmp_path, "role")
        work = ledger.visit(DAY, choice="cover")
        return ledger.advance(
            work.id, seconds=450, event_id="one-event", selection=work.selection
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        reports = list(pool.map(run, range(8)))
    assert len(set(reports)) == 1 and reports[0].seconds == 450
    assert len(HobbyLedger(tmp_path, "role").shelf()) == 1


def test_unknown_or_misplaced_ledger_is_never_reinitialised(tmp_path):
    ledger = HobbyLedger(tmp_path, "A")
    work = ledger.visit(DAY)
    b = HobbyLedger(tmp_path, "B")
    b.path.write_bytes(ledger.path.read_bytes())
    with pytest.raises(ValueError, match="owner"):
        b.read()
    with closing(sqlite3.connect(ledger.path)) as db, db:
        db.execute("PRAGMA user_version=88")
    before = ledger.path.read_bytes()
    with pytest.raises(ValueError, match="unsupported"):
        HobbyLedger(tmp_path, "A")
    assert ledger.path.read_bytes() == before
    assert work.content.encode() in before


def test_rejected_data_never_creates_progress_or_free_text_preferences(tmp_path):
    ledger = HobbyLedger(tmp_path, "A")
    with pytest.raises(ValueError):
        ledger.visit(DAY, choice="unknown")
    with pytest.raises(ValueError):
        ledger.prefer("palette", "arbitrary conversation")
    assert not ledger.preferences()
    work = ledger.visit(DAY)
    for bad in (True, 0, -1, "2", float("inf"), float("nan"), 10**400):
        with pytest.raises(ValueError):
            ledger.advance(work.id, seconds=bad, event_id="bad")
    assert ledger.read() == work
