"""A resting studio has one deadline and never credits time away from its draft."""

import asyncio
from datetime import datetime, time, timedelta
from unittest.mock import AsyncMock

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import install_work
from tests.unit.test_installed_life import _locked_book, _waiting_writer, desk  # noqa: F401
from tests.unit.test_installed_work import _say
from tests.unit.test_life_earned_energy import _earn, _mode, _three_covers

pytestmark = pytest.mark.asyncio


async def _rest(studio, now, day, *, deeper=False):
    await _three_covers(studio, now, 2700 if deeper else 2619)
    if deeper:
        assert await studio.choose("cover", authorized=studio.owner.current)
        await _mode(studio, "work")
        await _earn(studio, now, 180)
        await _mode(studio, "leisure")
    day[0] += timedelta(days=1)
    await _mode(studio, "work")
    assert not studio.working and studio._timer is None and studio._rest_wake is not None
    return HobbyLedger(*studio.identity, create=False)


async def test_each_deadline_reconsiders_once_and_only_confirmed_work_earns_time(desk):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        ledger = await _rest(studio, now, day, deeper=True)
        draft = ledger.read()
        assert draft.seconds == 180
        for attempt in (1, 2):
            state = ledger.read_life()[0]
            assert state.energy == 32 and state.rest_round == attempt - 1
            wake, key = studio._rest_wake, studio._rest_key
            wait = state.rest_until - studio.wall_time()
            assert 45 * 60 <= wait <= 120 * 60
            assert wake.when() - asyncio.get_running_loop().time() == pytest.approx(wait, abs=2)
            now[0] += wait - 1
            assert await studio.refresh()
            assert studio._rest_wake is wake and not studio.working
            now[0] += 1
            studio._rest_due(key)
            studio._rest_due(key)
            await studio.settle()
            assert ledger.read().seconds == draft.seconds and ledger.read().id == draft.id
            assert studio.working is (attempt == 2)
            assert (studio._rest_wake is None) is studio.working
            assert studio.pending_seconds() == 0
        await _earn(studio, now, 10)
        assert ledger.read().seconds == 190
    finally:
        await owner.aclose()


async def test_running_timer_reschedules_after_the_wall_clock_is_corrected(desk):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        ledger = await _rest(studio, now, day, deeper=True)
        draft, before = ledger.read(), ledger.read_life()[0]
        key = studio._rest_key
        # The monotonic timer fires on schedule, but the wall clock was a month fast.
        now[0] += before.rest_until - studio.wall_time()
        day[0] -= timedelta(days=30)
        corrected = before.rest_until - timedelta(days=30).total_seconds()
        studio.wall_time = lambda: corrected
        studio._rest_due(key)
        await studio.settle()
        after = ledger.read_life()[0]
        assert 45 * 60 <= after.rest_until - corrected <= 120 * 60
        assert (after.energy, after.rest_round) == (before.energy, before.rest_round)
        assert ledger.read() == draft and studio.pending_seconds() == 0
        assert studio._rest_wake.when() - asyncio.get_running_loop().time() == pytest.approx(
            after.rest_until - corrected, abs=2,
        )
    finally:
        await owner.aclose()


async def test_reconnect_after_sleep_rechecks_a_missed_deadline_once(desk):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        book = await _rest(studio, now, day)
        original, wake, key = book.read(), studio._rest_wake, studio._rest_key
        now[0] += 3 * 3600  # Wall time moved, the event loop did not.
        await install_work.send_action_state(owner.manager, owner.manager.websocket)
        await studio.settle()
        assert wake.cancelled() and studio.working and studio.pending_seconds() == 0
        studio._rest_due(key)
        assert not studio.writing and book.read() == original
    finally:
        await owner.aclose()


async def test_legacy_reenable_reconsiders_yesterdays_rest_without_crediting_the_gap(desk):
    open_role, settings, now, day = desk
    owner, studio = open_role()
    try:
        ledger = await _rest(studio, now, day)
        original = ledger.read()
        wake = studio._rest_wake
        settings["companionHobbies"] = False
        assert not await studio.refresh() and studio.disabled
        assert wake.cancelled() and studio._rest_wake is None
        day[0] += timedelta(days=1)
        settings["companionHobbies"] = True
        assert await studio.refresh()
        assert studio.working and studio.work.id == original.id and studio.pending_seconds() == 0
        assert ledger.read().seconds == original.seconds
    finally:
        await owner.aclose()


@pytest.mark.parametrize("interrupt", ["leave", "choose", "reload"])
async def test_a_blocked_wake_cannot_overtake_a_new_intent(desk, monkeypatch, interrupt):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        ledger = await _rest(studio, now, day)
        original, before = ledger.read(), ledger.read_life()[0]
        now[0] += before.rest_until - studio.wall_time()
        with _waiting_writer(ledger, monkeypatch) as waiting:
            studio._rest_due(studio._rest_key)
            await asyncio.wait_for(waiting.wait(), 2)
            if interrupt == "leave":
                assert studio.desk.select("leisure")
            elif interrupt == "choose":
                _say(owner, "/neko journal")
            else:
                owner.manager._reload_generation = owner.reload_generation + 1
        await studio.settle()
        assert studio._rest_wake is None
        if interrupt == "choose":
            assert studio.working and studio.work.kind == "journal"
            assert ledger.read_life()[0].reason == "requested"
        else:
            assert not studio.working and ledger.read() == original and ledger.read_life()[0] == before
        if interrupt == "reload":
            # Only the real reattached controller can reclaim the elapsed deadline.
            await install_work.send_action_state(owner.manager, AsyncMock())
            assert not studio.writing and not studio.working
            await install_work.send_action_state(owner.manager, owner.manager.websocket)
            await studio.settle()
            assert studio.working and studio.work.id == original.id and studio.pending_seconds() == 0
    finally:
        await owner.aclose()


async def test_late_focus_end_and_busy_retry_keep_the_original_break_start(desk, monkeypatch):
    open_role, _, now, day = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity, create=False)
    try:
        start = datetime.combine(day[0], time(23, 50))
        studio.wall_time = lambda: start.timestamp() + now[0]
        _say(owner, "/neko focus")
        await studio.desk._pending
        await studio.settle()
        finish = studio.desk.timer.read().deadline
        day[0] += timedelta(days=1)
        now[0] = finish + 30
        with _locked_book(ledger, monkeypatch):
            studio.desk._elapsed()
            await studio.wait_active_save()
            assert studio.pending_seconds() == finish
        now[0] += 60
        await studio.settle()
        assert ledger.read().seconds == finish
        assert ledger.read_life()[0].overnight_end == start.timestamp() + finish
    finally:
        await owner.aclose()
