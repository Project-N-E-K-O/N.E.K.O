"""One studio transaction owns both the new drawing and its story reference."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, timedelta

import pytest

from main_logic import hobby_ledger as ledger, hobby_memories, hobby_preview, hobby_series

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 30)
NEXT = DAY + timedelta(days=1)
ROLE = "4" * 32


def _finish(book, work):
    return book.advance_interval(
        work.id, seconds=ledger.WORK_SECONDS, selection=work.selection, event_id=work.id,
        credit_day=work.created, life=True,
    )[0]


def _rename(book, work):
    revision = book.read_agenda().revision
    for turn, (day, choice) in enumerate(((work.created, None), (None, 0))):
        assert book.change_naming(
            work.id, revision + turn, day, choice=choice, restore=False,
            today=work.created, authorized=lambda: True,
        )


def _story(book):
    cover = book.visit(DAY, choice="cover", life=True)
    _rename(book, cover)
    original = _finish(book, cover)
    story = _finish(book, book.visit(DAY, choice="journal", life=True))
    assert story.source.work_id == original.id
    return story


def _draw(book, **kwargs):
    return book.visit(NEXT, disposition="playful", life=True, music="calm", **kwargs)


@contextmanager
def _deny(book, monkeypatch, operation, unavailable):
    connect = book._db

    @contextmanager
    def blocked(**kwargs):
        with connect(**kwargs) as db:
            def authorize(action, table, *_):
                if action == operation and table == unavailable:
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            db.set_authorizer(authorize)
            yield db

    with monkeypatch.context() as patch:
        patch.setattr(book, "_db", blocked)
        yield


@pytest.mark.parametrize("unavailable", ["hobby_memories", "hobby_series"])
def test_optional_candidate_read_failure_keeps_the_new_cover_independent(tmp_path, monkeypatch, unavailable):
    book = ledger.HobbyLedger(tmp_path, ROLE)
    story = _story(book)
    prior = _finish(book, _draw(book)) if unavailable == "hobby_series" else None
    day = NEXT + timedelta(days=int(prior is not None))
    with _deny(book, monkeypatch, sqlite3.SQLITE_READ, unavailable):
        draft = book.visit(day, disposition="playful", life=True, music="calm")
    assert draft.kind == "cover" and draft.series is None and draft.seconds == 0
    reopened = ledger.HobbyLedger(tmp_path, ROLE, create=False)
    assert reopened.read() == draft and reopened.read().series is None
    assert _finish(reopened, draft).series is None
    assert reopened.read(story.id).content == story.content
    with reopened._db() as db:
        assert hobby_series.read_pair(db, draft.id) is None
        if prior:
            assert hobby_series.read_pair(db, story.id)[1].content == prior.content
            assert db.execute("SELECT count(*) FROM hobby_series").fetchone()[0] == 1
        else:
            assert not hobby_series.present(db)


def test_failed_link_insert_rolls_back_the_whole_visit(tmp_path, monkeypatch):
    book = ledger.HobbyLedger(tmp_path, ROLE)
    story = _story(book)
    before = book.read_life()
    with _deny(book, monkeypatch, sqlite3.SQLITE_INSERT, "hobby_series"):
        with pytest.raises(sqlite3.Error):
            _draw(book)
    assert book.read() == story and book.read_life() == before
    with book._db() as db:
        assert not hobby_series.present(db)
    assert _draw(book).series.story_id == story.id


@pytest.mark.parametrize("code", [sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_AUTH])
def test_candidate_failure_cannot_hide_a_busy_broken_or_lost_transaction(tmp_path, monkeypatch, code):
    book = ledger.HobbyLedger(tmp_path, ROLE)
    story = _story(book)
    failure = sqlite3.OperationalError("candidate query failed")
    failure.sqlite_errorcode = code

    def fail(db, *_):
        if code == sqlite3.SQLITE_AUTH:
            db.rollback()  # Even an optional read cannot continue a lost visit.
        raise failure

    monkeypatch.setattr(hobby_series, "_candidates", fail)
    with pytest.raises(sqlite3.OperationalError) as caught:
        _draw(book)
    assert caught.value is failure and book.read() == story
    assert len(book.shelf()) == 2


@pytest.mark.parametrize("cause", ["choice", "favorite", "next_palette", "legacy"])
def test_a_request_or_existing_draft_never_starts_a_series(tmp_path, monkeypatch, cause):
    book = ledger.HobbyLedger(tmp_path, ROLE)
    _story(book)
    monkeypatch.setattr(hobby_series, "consider", lambda *_a, **_kw: pytest.fail("not a free new cover"))
    if cause == "choice":
        cover = _draw(book, choice="cover")
    elif cause == "legacy":
        cover = book.visit(NEXT, choice="cover")
    else:
        assert book.prefer(cause, "cover" if cause == "favorite" else "mint")
        cover = _draw(book)
        assert book.prefer(cause, None)
    assert cover.kind == "cover" and cover.series is None
    assert _draw(book).id == cover.id
    assert _finish(book, cover).series is None


def test_withdrawal_then_two_windows_bind_one_exact_story(tmp_path):
    identity = tmp_path, ROLE
    book = ledger.HobbyLedger(*identity)
    story = _story(book)
    allowed = iter((True, False))
    with pytest.raises(ledger.VisitWithdrawn):
        _draw(book, authorized=lambda: next(allowed))
    assert book.read() == story
    with book._db() as db:
        assert not hobby_series.present(db)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(_draw, (book, ledger.HobbyLedger(*identity, create=False)))
    assert first == second and first.series == second.series
    assert (first.series.story_id, first.series.cover_id) == (story.id, first.id)
    assert book.read(story.id).content == story.content
    assert hobby_preview.read_works(book.path)[0].series == first.series
    with book._db() as db:
        assert db.execute("SELECT count(*) FROM hobby_series").fetchone()[0] == 1
        assert hobby_series.read_pair(db, first.id) is None


def test_ordinary_credit_never_reselects_or_queries_another_candidate(tmp_path, monkeypatch):
    book = ledger.HobbyLedger(tmp_path, ROLE)
    _story(book)
    cover = _draw(book)
    assert cover.series
    queries = []
    connect = book._db

    @contextmanager
    def trace(**kwargs):
        with connect(**kwargs) as db:
            db.set_trace_callback(queries.append)
            yield db

    monkeypatch.setattr(book, "_db", trace)
    monkeypatch.setattr(hobby_series, "consider", lambda *_a, **_kw: pytest.fail("already linked"))
    saved, earned = book.advance_interval(
        cover.id, seconds=90, event_id="clock", credit_day=NEXT, life=True,
    )
    snapshot = book.snapshot(include_life=True, include_draft=True)[0]
    assert earned == 90 and saved.content == snapshot.content == cover.content
    assert saved.series == snapshot.series == cover.series
    assert not any("FROM hobby_series" in query for query in queries)
    assert sum("JOIN hobby_series" in query for query in queries) == 2


@pytest.mark.parametrize(("named", "unavailable"), [
    (False, "hobby_series"), (True, "hobby_series"), (True, "hobby_memories"),
])
def test_optional_read_failure_keeps_the_credit_and_reopens_the_same_picture(
    tmp_path, monkeypatch, named, unavailable,
):
    book = ledger.HobbyLedger(tmp_path, ROLE if named else "2" * 32)
    if named:
        _story(book)
    else:
        _finish(book, book.visit(DAY, life=True, disposition="restful"))
    cover = _draw(book)
    assert cover.series
    initial = book.read_life()[0].cover_seconds

    interval = dict(seconds=90, event_id="credit", selection=cover.selection, credit_day=NEXT, life=True)
    with _deny(book, monkeypatch, sqlite3.SQLITE_READ, unavailable):
        settled, earned = book.advance_interval(cover.id, **interval)
        current = book.snapshot(include_life=True, include_draft=True)[0]
        assert settled.id == current.id == cover.id
        assert earned == settled.seconds == current.seconds == 90
        assert settled.series is current.series is None
        assert settled.content == current.content != cover.content

    restored, replay = book.advance_interval(cover.id, **interval)
    assert replay == 0 and restored.seconds == 90
    assert restored.series == cover.series and restored.content == cover.content
    assert book.read_life()[0].cover_seconds == initial + 90


def test_new_print_preserves_the_v1_original_palette_receipt_and_joint_naming(tmp_path):
    identity = tmp_path, ROLE
    book = ledger.HobbyLedger(*identity)
    story = _story(book)
    draft = _draw(book)
    assert book.prefer("palette", "mint")
    _rename(book, draft)
    done = _finish(book, draft)
    assert done.series and done.series.story_id == story.id and done.title != draft.title
    with book._db() as db:
        row = db.execute("SELECT * FROM works WHERE id=?", (done.id,)).fetchone()
        assert ledger.matches_template("cover", row["title"], row["content"], 4, row["edition"])
        assert ledger._ORNAMENTS["waves"] in row["content"] and ledger._ORNAMENTS["waves"] in done.content
        title, old = ledger.cover_print(
            db, done.id, row["title"], row["content"], 4, row["edition"], include_series=False,
        )
        assert title == done.title and old != done.content
        assert hobby_series.read_pair(db, story.id)[1] == done
    reopened = ledger.HobbyLedger(*identity, create=False)
    latest = hobby_preview.read_latest_completed(identity, "cover")
    assert latest == reopened.read() == done
    assert latest.sample.palette == "mint" and latest.sample.digest == ledger._digest(done.content)
    assert hobby_preview.read_progress(identity, recent=("cover", "palette"))["latest"]["palette"] == "mint"
    assert reopened.prefer("next_palette", "mint", cover_target=latest.sample)
    follow = reopened.visit(NEXT, choice="journal", life=True)
    assert follow.source.work_id == done.id
    assert reopened.change_naming(
        done.id, reopened.read_agenda().revision, None, choice=None,
        restore=True, today=NEXT, authorized=lambda: True,
    )
    assert reopened.read(done.id).title == draft.title
    assert hobby_memories.read_pair(identity, follow.id, follow.source)[1].content == done.content
