"""Installed desk, real queued ledger and role sessions under a synthetic clock."""

import asyncio
from datetime import timedelta
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import install_life, life_settings, life_surface, runtime
from main_logic.role_runtime.install_game import _GAME
from main_logic.role_runtime.life_agenda import NamingEdit
from main_logic.role_runtime.sessions import SessionKernel
from tests.support.loop_waits import wait_until
from tests.unit.test_installed_life import _locked_book, _show, _waiting_writer
from tests.unit.test_installed_life import desk  # noqa: F401
from tests.unit.test_installed_work import _say

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("read", ["desk", "book", "card", "refresh", "preference", "appointment"])
async def test_a_read_after_refused_admission_cannot_silently_start_the_clock(desk, monkeypatch, read):
    open_role, _, now, day = desk
    monkeypatch.setattr(runtime, "SessionKernel", partial(SessionKernel, max_active=2, clock=lambda: now[0]))
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)
    cover = ledger.visit(day[0], choice="cover")
    try:
        with _GAME.work(owner, preemptible=True):
            _say(owner, "/neko work")
            await studio.settle()
            assert not studio.working
        now[0] = 100
        if read == "card":
            await _show(owner, "/neko show cover")
        elif read == "refresh":
            assert await studio.refresh()
        elif read == "appointment":
            assert await studio.update_agenda(NamingEdit(cover.id, 0, day[0]), authorized=owner.current)
        else:
            _say(owner, "/neko " + ("prefer palette mint" if read == "preference" else read))
            await studio.settle()
        assert studio.work.id == cover.id and not studio.session.active()
        now[0] += 100
        assert studio.pending_seconds() == 0
        if read == "refresh":
            studio.desk.select("work")
        else:
            _say(owner, "/neko work")
        await studio.settle()
        assert studio.working and studio.work.seconds == 0
        now[0] += 7
    finally:
        await owner.aclose()
    assert ledger.read(cover.id).seconds == 7


async def test_reenabling_restores_existing_agendas_to_live_desks_without_starting_work(desk, monkeypatch):
    from utils import preferences

    open_role, settings, now, day = desk
    monkeypatch.setattr(preferences, "aload_global_conversation_settings_snapshot", AsyncMock(
        return_value=SimpleNamespace(settings=settings, revision=1),
    ))
    a, left = open_role()
    b, right = open_role("b")
    c, sleeping = open_role("c")
    monkeypatch.setattr(sleeping, "_submit", Mock(wraps=sleeping._submit))
    try:
        expected = []
        for owner, studio in ((a, left), (b, right)):
            studio.desk.select("leisure")
            assert await studio.choose("cover", authorized=owner.current)
            edit = NamingEdit(studio.work.id, 0, day[0] + timedelta(days=1))
            assert await studio.update_agenda(edit, authorized=owner.current)
            await life_surface.handle(owner.manager, owner.manager.websocket, {"op": "sync"})
            expected.append((studio.work, studio.settled_agenda()))
        assert expected[0][0].id != expected[1][0].id
        settings["companionHobbies"] = False
        await life_settings.load(a)
        assert left.work is None and right.work is None
        now[0] += 3600
        settings["companionHobbies"] = True
        await life_settings.load(a)
        await asyncio.gather(left.settle(), right.settle())
        for studio, before in zip((left, right), expected, strict=True):
            assert (studio.work, studio.settled_agenda()) == before
            assert not studio.session.active() and studio.pending_seconds() == 0
        sleeping._submit.assert_not_called()
    finally:
        await asyncio.gather(a.aclose(), b.aclose(), c.aclose())


async def test_creation_toggle_is_independent_of_focus_and_never_backfills(desk):
    open_role, settings, now, _ = desk
    owner, studio = open_role()
    try:
        _say(owner, "/neko focus")
        await studio.desk._pending
        await studio.settle()
        original = studio.work
        now[0] += 90
        studio._timer._run()
        await studio.settle()
        assert studio.working and studio.work.seconds == 90
        now[0] += 15
        settings["companionHobbies"] = False
        studio.creation_changed(False)
        assert studio.disabled and studio.work is None and not studio.session.active()
        assert not studio.working and studio.pending_seconds() == 0
        assert studio.desk.mode == "work" and studio.desk.timer.timer_in_use()
        now[0] += 300
        assert not await studio.refresh()
        assert not await studio.choose("journal", authorized=owner.current)
        settings["companionHobbies"] = True
        studio.creation_changed(True)
        await studio.settle()
        assert studio.working and studio.work.id == original.id and studio.work.seconds == 90
        studio.creation_changed(True)
        assert not studio.writing
        now[0] += 5
        studio.desk.select("leisure")
        await studio.settle()
        assert studio.work.seconds == 95
        assert not studio.working and not studio.session.active()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("action", ["off_on", "handoff", "cancel"])
async def test_stale_selection_cannot_reappear_after_waiting_for_the_writer(desk, monkeypatch, action):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)
    try:
        _say(owner, "/neko work")
        await studio.settle()
        first = studio.work
        allowed = True
        with _waiting_writer(ledger, monkeypatch) as waiting:
            kind = "journal" if first.kind == "cover" else "cover"
            choose = asyncio.create_task(studio.choose(kind, authorized=lambda: allowed))
            await asyncio.wait_for(waiting.wait(), 2)
            now[0] += 20
            if action == "off_on":
                studio.creation_changed(False)
                studio.creation_changed(True)
            elif action == "handoff":
                allowed = False
            else:
                choose.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await choose
        if not choose.cancelled():
            assert not await choose
        await studio.settle()
        assert ledger.read().id == first.id
        assert studio.working and studio.pending_seconds() == 0
        now[0] += 10
        studio.desk.select("leisure")
        await studio.settle()
        assert ledger.read().seconds == 10
    finally:
        await owner.aclose()


@pytest.mark.parametrize("action", ["busy", "deadline", "cancel"])
async def test_an_unsuccessful_visit_does_not_keep_a_live_session(desk, monkeypatch, action):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)
    try:
        # Open the existing file before holding the lock. We want to block
        # the visit transaction, not schema initialization in the constructor.
        assert not await studio.refresh()
        if action == "busy":
            monkeypatch.setattr(install_life, "_BUSY_RETRIES", ())
            with _locked_book(ledger, monkeypatch):
                _say(owner, "/neko work")
                await asyncio.shield(studio._worker)
        else:
            with _waiting_writer(ledger, monkeypatch) as waiting:
                _say(owner, "/neko work")
                await asyncio.wait_for(waiting.wait(), 2)
                if action == "cancel":
                    owner.kernel.cancel(studio.session._handle)
                else:
                    _say(owner, "/neko focus")
                    await studio.desk._pending
                    now[0] += 1501
            await studio.settle()
        assert ledger.read() is None and not studio.working
        assert not any(row.kind == "life" and row.status == "active" for row in owner.kernel.list_sessions())
    finally:
        await owner.aclose()


async def test_cancelling_a_queued_choice_resumes_only_the_original_draft(desk, monkeypatch):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    ready, release = asyncio.Event(), asyncio.Event()
    perform = studio._perform

    async def delay_read(change):
        if change.command == "hobby_book":
            ready.set()
            await release.wait()
        await perform(change)

    try:
        studio.desk.select("work")
        await studio.settle()
        first = studio.work
        monkeypatch.setattr(studio, "_perform", delay_read)
        _say(owner, "/neko book")
        await asyncio.wait_for(ready.wait(), 2)
        now[0] += 10
        kind = "journal" if first.kind == "cover" else "cover"
        task = asyncio.create_task(studio.choose(kind, authorized=owner.current))
        await wait_until(lambda: not studio.working, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        now[0] += 500
        release.set()
        await studio.settle()
        assert studio.working and studio.work.id == first.id and studio.work.seconds == 10
        now[0] += 5
        studio.desk.select("leisure")
        await studio.settle()
        assert studio.work.seconds == 15
    finally:
        release.set()
        await owner.aclose()


async def test_agenda_survives_switching_and_restart_but_reading_never_starts_work(desk):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        assert not await studio.refresh()
        assert not HobbyLedger(*studio.identity, create=False).path.exists()
        assert await studio.choose("cover", authorized=owner.current)
        cover = studio.work.id
        assert await studio.choose("journal", authorized=owner.current)
        journal = studio.work.id
        assert not studio.session.active()
        studio.desk.select("work")
        await studio.settle()
        current = studio.settled_agenda()
        assert (current.cover.id, current.journal.id) == (cover, journal)
        now[0] += 20
        when = day[0] + timedelta(days=1)
        edit = NamingEdit(cover, current.revision, when)
        assert await studio.update_agenda(edit, authorized=owner.current)
        assert edit.committed and studio.work.seconds == 20
        assert not await studio.update_agenda(edit, authorized=owner.current)
        saved = studio.settled_agenda()
        _say(owner, "/neko book")
        assert studio.settled_agenda() == saved
        await studio.settle()
        assert studio.settled_agenda().naming_day == when
    finally:
        await owner.aclose()
    now[0] += 86400
    day[0] = when
    owner, studio = open_role()
    other, idle = open_role("b")
    try:
        assert await studio.refresh()
        assert studio.settled_agenda().naming_cover.id == cover
        assert studio.work.id == journal and studio.work.seconds == 20
        assert not any(row.kind == "life" for row in owner.kernel.list_sessions())
        assert not await idle.refresh() and idle.settled_agenda() is None
        assert not await studio.update_agenda(NamingEdit(cover, current.revision), authorized=owner.current)
        assert await studio.update_agenda(NamingEdit(cover, saved.revision), authorized=owner.current)
        assert studio.settled_agenda().naming_day is None and not studio.working
    finally:
        await asyncio.gather(owner.aclose(), other.aclose())


async def test_a_failed_snapshot_does_not_undo_the_committed_naming_receipt(desk, monkeypatch):
    open_role, _, _, day = desk
    owner, studio = open_role()
    try:
        assert await studio.choose("cover", authorized=owner.current)
        edit = NamingEdit(studio.work.id, 0, day[0])

        def unavailable(*args, **kwargs):
            raise OSError("snapshot unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(HobbyLedger, "snapshot", unavailable)
            assert await studio.update_agenda(edit, authorized=owner.current)
        assert edit.committed and studio.settled_agenda() is None
        assert await studio.refresh()
        assert studio.settled_agenda().revision == 1
        assert studio.settled_agenda().naming_day == day[0]
    finally:
        await owner.aclose()
