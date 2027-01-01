"""Exercise studio metadata in the real v1 book. Never create another database."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, timedelta
from threading import Barrier

import pytest

from main_logic import hobby_life as life
from main_logic.hobby_ledger import WORK_SECONDS, HobbyLedger
from main_logic.hobby_motivation import Motivation

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 29)


def vote(ledger, work, revision, reaction, *, allowed=True, day=DAY):
    return life.react(ledger, work, revision, reaction, day=day, authorized=lambda: allowed)


def test_each_live_transaction_checks_both_tables_once(tmp_path, monkeypatch):
    ledger = HobbyLedger(tmp_path, "a")
    transactions = []
    connect = ledger._db

    @contextmanager
    def traced(**kwargs):
        checks = []
        with connect(**kwargs) as db:
            db.set_trace_callback(lambda sql: checks.append(sql) if "sqlite_master" in sql
                                  and ("hobby_life" in sql or "hobby_choices" in sql) else None)
            yield db
        transactions.append(len(checks))

    monkeypatch.setattr(ledger, "_db", traced)
    work = ledger.visit(DAY, life=True)
    ledger.advance_interval(work.id, seconds=4, credit_day=DAY, event_id="credit", life=True)
    _, current, _ = ledger.read_life()
    assert vote(ledger, work, current.revision, "encourage")
    assert transactions == [1, 1, 1, 1]


def test_legacy_zero_progress_draft_is_never_inferred_to_be_autonomous(tmp_path):
    ledger = HobbyLedger(tmp_path, "a")
    old = ledger.visit(DAY)
    before = ledger.path.read_bytes()
    assert ledger.read_life() == (Motivation(), life.Entry(old.id), ())
    with ledger._db(write=True) as db:
        store = life.Store(db)
        store.update(Motivation())
        store.insert(old.id, manual=False)
        assert store.entry(old.id).protected and not store.rest(old.id)
        store.protect(old.id)
        assert db.total_changes == 0
    assert ledger.path.read_bytes() == before
    assert vote(ledger, old, 0, "encourage")
    assert ledger.read_life()[1].origin is None
    assert ledger.read() == old
    with ledger._db() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert not life.Store(db).rest(old.id)


@pytest.mark.parametrize("manual", [True, False])
def test_origin_does_not_change_after_manual_recovery_or_reopen(tmp_path, manual):
    ledger = HobbyLedger(tmp_path, "a")
    work = ledger.visit(DAY, choice="cover" if manual else None, life=True)
    original = ledger.read_life()[1]
    assert original.autonomous is not manual and original.protected is manual
    with ledger._db(write=True) as db:
        store = life.Store(db)
        assert store.rest(work.id) is not manual
        assert not store.rest(work.id)
    reopened = HobbyLedger(tmp_path, "a", create=False)
    assert reopened.read_life()[2] == (() if manual else (work.kind,))
    resumed = reopened.visit(DAY + timedelta(days=1), choice=work.kind, life=True)
    assert resumed.id == work.id and resumed.content == work.content
    _, item, resting = reopened.read_life()
    assert item.origin == original.origin and item.protected and not item.rested and not resting
    with reopened._db(write=True) as db:
        store = life.Store(db)
        store.protect(work.id)
        assert not store.rest(work.id)
        assert db.total_changes == 0


def test_only_earned_progress_and_one_reversible_reaction_survive_reopening(tmp_path):
    ledger = HobbyLedger(tmp_path, "a")
    work = ledger.visit(DAY, life=True)
    first = ledger.read_life()[1]
    assert vote(ledger, work, first.revision, "encourage")
    vote_revision = first.revision + 1
    assert not vote(ledger, work, vote_revision, "encourage")
    assert not vote(ledger, work, first.revision, "redirect")
    interval = dict(seconds=90.25, event_id="single", credit_day=DAY, life=True)
    assert ledger.advance_interval(work.id, **interval)[1] == 90.25
    assert ledger.advance_interval(work.id, **interval)[1] == 0
    reopened = HobbyLedger(tmp_path, "a", create=False)
    state, item, _ = reopened.read_life()
    assert state.reaction(work.kind) == 1 and item.revision == vote_revision
    assert state.cover_seconds + state.journal_seconds == 90.25
    assert vote(reopened, work, vote_revision, "redirect")
    assert reopened.read_life()[0].reaction(work.kind) == -1
    assert vote(reopened, work, vote_revision + 1, None)
    neutral, cleared, _ = reopened.read_life()
    assert neutral.reaction(work.kind) == 0 and cleared.feedback is None and neutral.energy == state.energy
    assert not vote(ledger, work, first.revision, "encourage")
    finished, earned = ledger.advance_interval(
        work.id, seconds=WORK_SECONDS, event_id="finish", credit_day=DAY, life=True,
    )
    assert finished.complete and earned == WORK_SECONDS - 90.25
    completed = ledger.read_life()[0]
    assert completed.cover_seconds + completed.journal_seconds == WORK_SECONDS
    assert completed.cover_completed + completed.journal_completed == 1
    with ledger._db(write=True) as db:
        store = life.Store(db)
        assert not store.rest(work.id)
        assert db.execute("SELECT count(*) FROM hobby_life").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM hobby_choices").fetchone()[0] == 1
        store.update(completed)
        assert db.total_changes == 0


def test_two_controllers_at_one_revision_commit_exactly_one_reaction(tmp_path):
    one = HobbyLedger(tmp_path, "a")
    work = one.visit(DAY, life=True)
    two = HobbyLedger(tmp_path, "a", create=False)
    barrier = Barrier(2, timeout=5)

    def click(book):
        revision = book.read_life()[1].revision
        barrier.wait()
        return vote(book, work, revision, "encourage")

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(click, (one, two))) == [False, True]
    assert one.read_life()[0].reaction(work.kind) == 1


def test_recent_redirection_can_outweigh_a_long_history_and_clear_restores_the_previous_window(tmp_path):
    ledger = HobbyLedger(tmp_path, "a")
    story = ledger.visit(DAY, choice="journal", life=True)
    assert vote(ledger, story, ledger.read_life()[1].revision, "encourage")
    for number in range(30):
        day = DAY + timedelta(days=number)
        art = ledger.visit(day, choice="cover", life=True)
        version = ledger.read_life()[1].revision
        reaction = "encourage" if number < 20 else "redirect"
        assert vote(ledger, art, version, reaction, day=day)
        if number == 20:
            current = ledger.read_life()[0]
            assert current.cover_feedback == 4 and current.latest_reaction == "redirect"
            assert vote(ledger, art, version + 1, None, day=day)
            cleared = ledger.read_life()[0]
            assert cleared.cover_feedback == 6 and cleared.latest_reaction is None
            assert vote(ledger, art, version + 2, reaction, day=day)
        _, earned = ledger.advance_interval(
            art.id, seconds=WORK_SECONDS, event_id=art.id, credit_day=day, life=True,
        )
        assert earned == WORK_SECONDS
    state = HobbyLedger(tmp_path, "a", create=False).read_life()[0]
    assert state.cover_feedback == -6 and state.journal_feedback == 1


def test_old_feedback_cannot_be_removed_from_a_later_stage_by_another_writer(tmp_path):
    ledger = HobbyLedger(tmp_path, "a")
    shown = ledger.visit(DAY, choice="cover", life=True)
    assert vote(ledger, shown, ledger.read_life()[1].revision, "encourage")
    revision = ledger.read_life()[1].revision
    other = HobbyLedger(tmp_path, "a", create=False)
    latest, _ = other.advance_interval(
        shown.id, seconds=WORK_SECONDS, event_id="finish", credit_day=DAY, life=True,
    )
    before = other.read_life()
    assert latest.complete and latest.selection == shown.selection
    assert before[1].revision == revision
    assert not vote(ledger, shown, revision, None)
    assert ledger.read_life() == before
    assert vote(ledger, latest, revision, None)


def test_feedback_cannot_follow_another_role_or_a_reselection(tmp_path):
    a, b = HobbyLedger(tmp_path, "a"), HobbyLedger(tmp_path, "b")
    work = a.visit(DAY, choice="cover", life=True)
    b.visit(DAY, choice="cover", life=True)
    revision = a.read_life()[1].revision
    assert not vote(b, work, revision, "encourage")
    assert not vote(a, work, revision, "encourage", allowed=False)
    a.visit(DAY, choice="journal", life=True)
    assert not vote(a, work, revision, "redirect")
    again = a.visit(DAY, choice="cover", life=True)
    assert again.id == work.id and again.selection != work.selection
    assert not vote(a, work, revision, "encourage")
    assert a.read_life()[0].cover_feedback == b.read_life()[0].cover_feedback == 0
    assert vote(a, again, revision, "encourage")


def test_v1_reselection_survives_a_reopen_and_a_feedback_edit_before_the_next_visit(tmp_path):
    ledger = HobbyLedger(tmp_path, "a")
    first = ledger.visit(DAY, life=True, interest="cover")
    assert first.kind == "cover" and not ledger.read_life()[1].protected
    other = ledger.visit(DAY, choice="journal")
    # The v1 selector knows nothing about the optional studio tables.
    with ledger._db(write=True) as db:
        db.execute("UPDATE book SET active=?,selection=selection+1", (first.id,))
    restored = HobbyLedger(tmp_path, "a", create=False)
    selected = restored.read()
    assert selected.selection == other.selection + 1
    assert vote(restored, selected, restored.read_life()[1].revision, "redirect")
    restored.visit(DAY + timedelta(days=1), life=True, interest="journal")
    with restored._db() as db:
        item = life.Store(db).entry(first.id)
        assert item.protected and not item.rested and item.feedback == "redirect"
    assert restored.read(first.id).content == first.content


def test_v1_roundtrip_through_a_shelved_draft_protects_it_before_another_start(tmp_path):
    ledger = HobbyLedger(tmp_path, "a")
    first = ledger.visit(DAY, life=True, interest="cover")
    second = ledger.visit(DAY, choice="journal", life=True)
    with ledger._db(write=True) as db:
        assert life.Store(db).rest(first.id)
        # An older release still selected drafts by kind. It would leave no
        # record of a user's takeover except for the two selection changes.
        for work in (first, second):
            db.execute("UPDATE book SET active=?,selection=selection+1", (work.id,))
    ledger.advance(second.id, seconds=WORK_SECONDS, event_id="legacy-finish")
    reopened = HobbyLedger(tmp_path, "a", create=False)
    reopened.visit(DAY + timedelta(days=1), life=True, interest=first.kind)
    with reopened._db() as db:
        item = life.Store(db).entry(first.id)
        assert item.protected and not item.rested
    assert reopened.read(first.id).content == first.content


@pytest.mark.parametrize("legacy", [False, True])
def test_same_kind_successor_never_inherits_an_archived_response(tmp_path, legacy):
    from main_logic import hobby_archive

    ledger = HobbyLedger(tmp_path, "a")
    first = ledger.visit(DAY, life=True, interest="cover")
    original, _ = ledger.advance_interval(
        first.id, seconds=300, credit_day=DAY, event_id="first", life=True,
    )
    assert vote(ledger, original, ledger.read_life()[1].revision, "redirect")
    ledger.visit(DAY, choice="journal", life=True)
    with ledger._db(write=True) as db:
        store = life.Store(db)
        assert store.rest(first.id)
        assert hobby_archive.seal(db, first.id, store=store)
        prior = store.entry(first.id)
    newer = ledger.visit(DAY + timedelta(days=8), choice=first.kind, life=not legacy)
    assert newer.id != original.id and newer.kind == original.kind
    state, current, _ = ledger.read_life()
    assert state.cover_feedback == -1 and current.feedback is None
    assert not vote(ledger, first, prior.revision, "encourage")
    assert vote(ledger, newer, current.revision, "encourage")
    assert ledger.read_life()[0].cover_feedback == 0
    assert vote(ledger, newer, current.revision + 1, None)
    assert ledger.read_life()[0].cover_feedback == -1
    with ledger._db() as db:
        assert life.Store(db).entry(first.id) == prior
    archived = hobby_archive.read((tmp_path, "a"), first.id)
    assert archived.content == original.content and archived.seconds == 300


def test_vote_and_role_state_rollback_together(tmp_path, monkeypatch):
    ledger = HobbyLedger(tmp_path, "a")
    work = ledger.visit(DAY, life=True)
    before = ledger.read_life()

    def failed(*args):
        raise sqlite3.OperationalError("failed commit")

    monkeypatch.setattr(life.Store, "update", failed)
    with pytest.raises(sqlite3.OperationalError):
        vote(ledger, work, before[1].revision, "encourage")
    assert ledger.read_life() == before and ledger.read() == work


@pytest.mark.parametrize("table", ["hobby_choices", "hobby_life"])
def test_unknown_metadata_is_not_overwritten(tmp_path, table):
    ledger = HobbyLedger(tmp_path, "a")
    old = ledger.visit(DAY)
    with ledger._db(write=True) as db:
        db.execute(f"CREATE TABLE {table}(future TEXT)")
    before = ledger.path.read_bytes()
    assert not vote(ledger, old, 0, "encourage")
    assert ledger.read_life() == (Motivation(), life.Entry(old.id), ())
    assert ledger.read() == old and ledger.path.read_bytes() == before
