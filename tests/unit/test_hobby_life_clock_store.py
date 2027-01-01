"""The strict v1 motivation record and the optional recovery clock must be independently readable."""

import json
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import date, timedelta

import pytest

from main_logic.hobby_ledger import WORK_SECONDS, HobbyLedger
from main_logic.hobby_life import Store
from main_logic.hobby_motivation import Motivation

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 14)
NEXT = DAY + timedelta(days=1)
END = 1_797_278_190
BREAK = 8 * 3600
CLOCK_KEYS = {"overnight_end", "rest_until", "rest_round"}


def overnight(book):
    for i in (2, 1, 0):
        work = book.visit(DAY, choice="cover", life=True)
        book.advance_interval(
            work.id, life=True, credit_day=DAY if i else NEXT, seconds=WORK_SECONDS if i else 90,
            at=END - i * WORK_SECONDS, event_id=work.id,
        )
    return book.read()


def legacy_record(book):
    with book._db() as db:
        raw, = db.execute("SELECT state FROM hobby_life").fetchone()
    data = json.loads(raw)
    # A previous binary passes every key to its strict dataclass constructor.
    assert data.keys() == asdict(Motivation()).keys() - CLOCK_KEYS
    return data


def test_previous_reader_can_continue_the_same_draft_without_losing_practice(tmp_path):
    book = HobbyLedger(tmp_path, "a")
    work = overnight(book)
    old = legacy_record(book)
    assert (old["energy"], old["cover_seconds"], old["cover_completed"]) == (39, 5490, 2)
    # An earlier install updates the original two records but cannot carry
    # forward the timestamp. Reading it again must not award an unearned break.
    old.update(energy=38, cover_seconds=5580)
    with book._db(write=True) as db:
        db.execute("UPDATE works SET seconds=seconds+90 WHERE id=?", (work.id,))
        db.execute("UPDATE hobby_life SET state=?", (json.dumps(old),))
    reopened = HobbyLedger(tmp_path, "a", create=False)
    reopened.visit(NEXT, choice="cover", life=True, at=END + BREAK)
    state = reopened.read_life()[0]
    assert state.overnight_end is None and reopened.read().seconds == 180
    assert (state.energy, state.cover_seconds, state.cover_completed) == (38, 5580, 2)


@pytest.mark.parametrize("older", ["work_only", "state_only", "switch_back"])
def test_stale_time_is_not_revived_by_a_legacy_write(tmp_path, older):
    book = HobbyLedger(tmp_path, "a")
    work = overnight(book)
    if older == "work_only":
        book.advance(work.id, seconds=90, event_id="earlier-clock")
    elif older == "state_only":
        raw = legacy_record(book)
        raw["journal_seconds"] += 90
        with book._db(write=True) as db:
            db.execute("UPDATE hobby_life SET state=?", (json.dumps(raw),))
    else:
        book.visit(NEXT, choice="journal")
        book.visit(NEXT, choice="cover")
    assert book.read_life()[0].overnight_end is None
    book.visit(NEXT, choice="cover", life=True, at=END + BREAK)
    assert book.read_life()[0].energy == 39


def test_eight_hours_count_from_the_latest_real_credit_and_settle_once(tmp_path):
    book = HobbyLedger(tmp_path, "a")
    work = overnight(book)
    book.advance_interval(
        work.id, seconds=90, event_id="last", credit_day=NEXT, at=END + 90, life=True,
    )
    # A real, new-version selection is valid even though it changes the active work.
    book.visit(NEXT, choice="journal", life=True, at=END + BREAK)
    pending = book.read_life()[0]
    assert pending.energy == 38 and pending.overnight_end == END + 90
    for extra in (0, 90):
        reopened = HobbyLedger(tmp_path, "a", create=False)
        reopened.visit(NEXT, choice="journal", life=True, at=END + 90 + BREAK + extra)
        result = reopened.read_life()[0]
        assert result.overnight_end is None and result.energy == 62
    with book._db() as db:
        assert db.execute("SELECT count(*) FROM hobby_clock").fetchone()[0] == 0


def test_selection_reconciliation_cannot_revalidate_an_old_clock(tmp_path):
    book = HobbyLedger(tmp_path, "a")
    overnight(book)
    book.visit(NEXT, choice="journal")
    with book._db(write=True) as db:
        store = Store(db)
        assert store.read().overnight_end is None
        store.reconcile()
    assert book.read_life()[0].overnight_end is None


def test_rest_rounds_do_not_extend_the_old_json_or_write_on_unchanged_reads(tmp_path):
    book = HobbyLedger(tmp_path, "a")
    overnight(book)
    for step in (0, 1, 3):
        with book._db(write=True) as db:
            store = Store(db)
            state = replace(store.read(), next="rest", decision="rest", reason="fatigue",
                            rest_until=END + (step + 1) * 3600, rest_round=step)
            store.update(state)
        assert book.read_life()[0] == state
        assert legacy_record(book)["next"] == "rest"
        with book._db(write=True) as db:
            store = Store(db)
            store.update(store.read())
            assert db.total_changes == 0
    with book._db(write=True) as db:
        db.execute("UPDATE hobby_clock SET rest_round=99")
    # An invalid timer can disable the catch-up but cannot reset a healthy history.
    restored = book.read_life()[0]
    assert restored.rest_until is None and restored.cover_seconds == 5490


def test_untriggered_and_settled_clocks_do_not_add_statements_to_a_heartbeat(tmp_path, monkeypatch):
    book = HobbyLedger(tmp_path, "a")
    work = book.visit(DAY, life=True, choice="cover")
    queries = []
    connect = book._db

    @contextmanager
    def trace(**kwargs):
        with connect(**kwargs) as db:
            db.set_trace_callback(queries.append)
            yield db

    monkeypatch.setattr(book, "_db", trace)

    def tick(number, day, at):
        queries.clear()
        book.advance_interval(work.id, seconds=90, event_id=str(number), credit_day=day, at=at, life=True)
        writes = [q for q in queries if q.startswith(("INSERT", "DELETE", "UPDATE")) and "hobby_clock" in q]
        return len([q for q in queries if q.startswith("SELECT")]), len(writes)

    count, writes = tick(1, DAY, END - 90)
    assert writes == 0 and not any("CREATE TABLE hobby_clock" in q for q in queries)
    assert tick(2, NEXT, END) == (count, 1)
    assert tick(3, NEXT, END + 90) == (count, 1)
    assert tick(3, NEXT, END + 90)[1] == 0
    book.visit(NEXT, life=True, choice="cover", at=END + 90 + BREAK)
    assert tick(4, NEXT, END + 2 * BREAK) == (count, 0)
