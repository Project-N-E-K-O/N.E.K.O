"""The studio owns the clock and SQLite owns each draft. The root holds a reference."""

import asyncio
from dataclasses import replace
from datetime import date, timedelta
from threading import Event
from types import SimpleNamespace

import pytest

from main_logic.hobby_ledger import HobbyLedger, VisitWithdrawn
from main_logic.role_runtime.life_session import LifeSession
from main_logic.role_runtime.sessions import SessionError, SessionKernel

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 29)


def _role(uid="a", **limits):
    kernel = SessionKernel(uid, **limits)
    root = kernel.create("expression", priority=100, permissions={"fork", "read", "publish"})
    return SimpleNamespace(kernel=kernel, root=root, current=lambda: True)


def test_one_independent_root_per_studio_with_no_speech_or_child_grants(tmp_path):
    a, b = _role(), _role("b")
    life, other = LifeSession(a), LifeSession(b)
    assert not life.active() and not life.ended()
    assert len(a.kernel.list_sessions()) == 1
    assert life.start() and life.start() and life.active()
    assert not LifeSession(a).start()
    assert other.start()
    expression, desk = a.kernel.list_sessions()
    assert desk.kind == "life" and desk.parent_id is None and desk.priority < expression.priority
    original = HobbyLedger(tmp_path, "a").visit(DAY)
    assert life.record(original)
    handle = life._handle
    assert a.kernel.progress(handle) == {
        "work_id": original.id, "selection": original.selection, "stage": 1, "seconds": 0,
    }
    assert b.kernel.progress(handle) is None
    assert b.kernel.progress(other._handle) is None
    assert a.kernel.read(a.root, handle) is None
    with pytest.raises(SessionError):
        a.kernel.publish(handle, {"speak": True})
    with pytest.raises(SessionError):
        a.kernel.fork(handle, "write")
    a.kernel.destroy(a.root)
    assert life.active()
    life.revoke()
    life.revoke()
    assert life.ended() and not life.active() and not life.start()
    assert not a.kernel.list_sessions() and other.active()


def test_only_committed_forward_progress_for_the_selected_draft(tmp_path):
    owner = _role()
    ledger = HobbyLedger(tmp_path, "a")
    life = LifeSession(owner)
    assert life.start()
    first = ledger.visit(DAY, choice="cover")
    assert life.record(first)
    second = ledger.visit(DAY, choice="journal")
    assert life.record(second)
    updated = ledger.advance(second.id, seconds=900.125, event_id="one")
    assert life.record(updated)
    info = owner.kernel.query(life._handle)
    assert life.record(updated)
    assert not life.record(first)
    assert not life.record(second)
    assert not life.record(replace(first, selection=updated.selection))
    assert not life.record(replace(updated, id="not an id", selection=updated.selection + 1))
    assert not life.record(replace(updated, seconds=float("nan")))
    assert owner.kernel.query(life._handle) == info
    assert owner.kernel.progress(life._handle) == {
        "work_id": second.id, "selection": second.selection, "seconds": 900.125, "stage": 2,
    }
    resumed = ledger.visit(DAY, choice="cover")
    assert resumed.id == first.id and resumed.selection > updated.selection
    assert life.record(resumed) and not life.record(first)
    assert ledger.read() == resumed


def test_restart_rebuilds_from_the_book_even_if_the_last_interval_arrived_while_paused(tmp_path):
    owner = _role()
    life = LifeSession(owner)
    ledger = HobbyLedger(tmp_path, "a")
    work = ledger.visit(DAY)
    assert life.start() and life.record(work)
    old = life._handle
    life.pause()
    life.pause()
    assert not life.active() and not life.ended()
    assert owner.kernel.query(old).status == "paused"
    assert not LifeSession(owner).start()
    settled = ledger.advance(work.id, seconds=901, event_id="last")
    assert not life.record(settled)
    assert life.start() and life.record(ledger.read())
    assert life._handle.session_id == old.session_id and owner.kernel.query(old) is None
    assert owner.kernel.progress(life._handle)["seconds"] == 901
    life.revoke()
    fresh = _role()
    reopened = LifeSession(fresh)
    assert reopened.start() and fresh.kernel.progress(reopened._handle) is None
    book = HobbyLedger(tmp_path, "a", create=False)
    assert book.visit(DAY + timedelta(days=5)) == settled
    assert reopened.record(book.read())
    assert fresh.kernel.progress(reopened._handle)["seconds"] == 901


@pytest.mark.parametrize("action", ["pause", "cancel", "finish", "destroy", "replace"])
def test_external_loss_cannot_resume_or_change_a_successor(tmp_path, action):
    owner = _role()
    life = LifeSession(owner)
    work = HobbyLedger(tmp_path, "a").visit(DAY)
    assert life.start() and life.record(work)
    if action == "replace":
        life.pause()
        owner.kernel.resume(life._handle, permissions={"progress"})
    else:
        getattr(owner.kernel, action)(life._handle)
    before = owner.kernel.list_sessions()
    life.pause()
    assert life.ended() and not life.active() and not life.start() and not life.record(work)
    assert owner.kernel.list_sessions() == before
    life.revoke()
    if action == "replace":
        assert owner.kernel.list_sessions() == before


def test_transient_reload_blocks_access_without_retiring_the_desk(tmp_path):
    owner = _role()
    work = HobbyLedger(tmp_path, "a").visit(DAY)
    life = LifeSession(owner)
    assert life.start()
    owner.current = lambda: False
    assert not life.ended() and not life.active() and not life.start() and not life.record(work)
    owner.current = lambda: True
    assert life.active() and life.record(work)
    owner.current = lambda: False
    life.revoke()
    assert len(owner.kernel.list_sessions()) == 1


def test_no_preemption_on_create_or_resume_under_pressure():
    owner = _role(max_active=2)
    life = LifeSession(owner)
    kernel = owner.kernel
    for _ in range(2):
        with kernel.scoped_fork(owner.root, "another", priority=0, preemptible=True) as other:
            assert not life.start() and not life.active() and not life.ended()
            assert kernel.query(owner.root).status == kernel.query(other).status == "active"
        assert life.start() and life.active()
        life.pause()
    assert len(kernel.list_sessions()) == 2
    assert not LifeSession(_role(max_sessions=1)).start()
    assert not LifeSession(_role(max_active=1)).start()


@pytest.mark.asyncio
async def test_automatic_visit_checks_the_same_session_inside_the_ledger_transaction(tmp_path):
    owner = _role()
    life = LifeSession(owner)
    ledger = HobbyLedger(tmp_path, "a")
    draft = ledger.visit(DAY, choice="cover")
    original = ledger.advance(draft.id, seconds=2700, event_id="complete")
    loop = asyncio.get_running_loop()
    checking = asyncio.Event()
    release = Event()
    assert life.start()
    with life.watch_visit() as current:
        assert current()
    assert not current() and life.active()

    with life.watch_visit() as valid:
        def authorized():
            loop.call_soon_threadsafe(checking.set)
            assert release.wait(5)
            return valid()

        visit = asyncio.create_task(asyncio.to_thread(ledger.visit, DAY + timedelta(days=1), authorized=authorized))
        try:
            await asyncio.wait_for(checking.wait(), 5)
            owner.kernel.cancel(life._handle)
            assert not valid()
        finally:
            release.set()
        with pytest.raises(VisitWithdrawn):
            await visit
    with life.watch_visit() as inactive:
        assert not inactive()
    assert ledger.read() == original
