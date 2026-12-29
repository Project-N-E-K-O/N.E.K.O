"""Studio motivation follows settled work, independently of the user's work mode."""

from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import install_work, life_settings
from tests.unit.test_installed_life import desk  # noqa: F401
from tests.unit.test_installed_work import _say
from tests.unit.test_life_settings import desks  # noqa: F401
from utils.conversation_settings_constants import FIRST_WORK_MARKER


async def _mode(studio, name):
    assert studio.desk.select(name)
    await studio.settle()


async def _earn(studio, now, seconds):
    assert studio.working
    now[0] += seconds
    studio._checkpoint()
    await studio.settle()


async def _three_covers(studio, now, last):
    """Two completed covers plus a third selection, all made through the installed desk."""
    for index, duration in enumerate((2700, 2700, last)):
        assert await studio.choose("cover", authorized=studio.owner.current)
        if index == 0:
            await _mode(studio, "work")
        assert studio.work.kind == "cover" and studio.work.seconds == 0
        await _earn(studio, now, duration)
    await _mode(studio, "leisure")


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [0, 0.000001])
async def test_save_boundaries_cannot_change_tomorrows_rest(desk, tmp_path, extra):
    open_role, _, now, day = desk
    initial_day = day[0]
    results = []
    for split in (False, True):
        day[0] = initial_day
        owner, studio = open_role(root=tmp_path / str(split))
        try:
            await _three_covers(studio, now, 2600)
            await _mode(studio, "work")
            for seconds in ((3.333333, 2.222222, 4.444445 + extra) if split else (10 + extra,)):
                await _earn(studio, now, seconds)
                studio._checkpoint()  # Repeated save with no new work.
                await studio.settle()
            await _mode(studio, "leisure")
            ledger = HobbyLedger(*studio.identity, create=False)
            state, _, _ = ledger.read_life()
            assert state.cover_seconds == 8010 + extra and state.cover_completed == 2
            assert state.journal_seconds == 0
            day[0] += timedelta(days=1)
            await _mode(studio, "work")
            after = studio.settled_motivation()
            assert after["energy"] == pytest.approx(35 - extra / 90, abs=1e-10)
            assert studio.working is (extra == 0)
            results.append((after["energy"], after["decision"], after["reason"]))
        finally:
            await owner.aclose()
    assert results[0] == results[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("save_before_midnight", [False, True])
async def test_midnight_during_continuous_work_is_not_a_rest(desk, save_before_midnight):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        assert await studio.choose("cover", authorized=owner.current)
        await _mode(studio, "work")
        # Start 85 seconds before midnight. One additional checkpoint on the
        # first day must not change the energy or the next day's decision.
        now[0] += 80
        if save_before_midnight:
            studio._checkpoint()
            await studio.settle()
        day[0] += timedelta(days=1)
        await _earn(studio, now, 10)
        assert studio.work.seconds == 90
        assert studio.settled_motivation()["energy"] == 99
        await _mode(studio, "leisure")
        await _mode(studio, "work")
        assert studio.settled_motivation()["energy"] == 99

        await _earn(studio, now, 2610)
        for duration in (2700, 2655):
            assert await studio.choose("cover", authorized=owner.current)
            await _earn(studio, now, duration)
        await _mode(studio, "leisure")
        day[0] += timedelta(days=1)
        for _ in range(2):
            await _mode(studio, "work")
            state = studio.settled_motivation()
            assert state["energy"] == 34.5 and state["decision"] == "rest"
            assert not studio.working
            await _mode(studio, "leisure")
        assert HobbyLedger(*studio.identity, create=False).read_life()[0].cover_seconds == 8055
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_reloading_creation_settings_during_rest_does_not_restart_the_clock(desk):
    open_role, settings, now, day = desk
    owner, studio = open_role()
    try:
        await _three_covers(studio, now, 2619)
        day[0] += timedelta(days=1)
        await _mode(studio, "work")
        assert studio.settled_motivation()["next"] == "rest"
        before = studio.work
        # A legacy editor has no live settings notification.
        settings["companionHobbies"] = False
        assert not await studio.refresh() and studio.disabled
        settings["companionHobbies"] = True
        assert await studio.refresh()
        assert not studio.working and not studio.session.active()
        now[0] += 120
        await _mode(studio, "leisure")
        assert studio.work == before
        assert studio.settled_motivation()["next"] == "rest"
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_reenabling_during_role_reload_keeps_the_committed_rest_on_reattachment(desks, monkeypatch):
    editor, owner, path, _ = desks
    path.with_name(FIRST_WORK_MARKER).touch()
    await life_settings.load(editor)
    studio = owner.component("life")
    now, day = [0], [studio.today()]
    monkeypatch.setattr(studio.desk, "clock", lambda: now[0])
    monkeypatch.setattr(studio, "today", lambda: day[0])
    await _three_covers(studio, now, 2619)
    day[0] += timedelta(days=1)
    await _mode(studio, "work")
    assert studio.settled_motivation()["decision"] == "rest"
    ledger = HobbyLedger(*studio.identity, create=False)
    original, rest = ledger.read(), ledger.read_life()
    assert await life_settings.change(editor, False, current=editor.current)
    owner.manager._reload_pending = True
    assert await life_settings.change(editor, True, current=editor.current)
    assert studio.disabled and not studio.writing
    now[0] += 120
    owner.manager._reload_pending = False
    owner.manager.websocket = controller = AsyncMock()
    await install_work.send_action_state(owner.manager, AsyncMock())
    assert studio.disabled and not studio.writing
    await install_work.send_action_state(owner.manager, controller)
    await studio.wait_active_save()
    assert not studio.disabled and not studio.working and studio._timer is None
    assert studio.desk.mode == "work" and studio.work == original
    now[0] += 120
    await _mode(studio, "leisure")
    assert ledger.read() == original and ledger.read_life() == rest


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [True, False])
async def test_rest_survives_rereads_and_reopen_but_only_a_day_off_earns_extra_recovery(desk, manual):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        await _three_covers(studio, now, 2619)
        original = studio.work
        ledger = HobbyLedger(*studio.identity, create=False)
        day[0] += timedelta(days=1)
        await _mode(studio, "work")
        rest = studio.settled_motivation()
        assert rest["decision"] == "rest" and rest["energy"] == pytest.approx(34.9)
        assert studio.desk.mode == "work" and not studio.working
        now[0] += 1800
        await studio.refresh()
        assert not studio.working and studio.settled_motivation() == rest
        await owner.aclose()
        owner, studio = open_role()
        await _mode(studio, "work")
        assert not studio.working and studio.settled_motivation() == rest
        # Rest retires the old selection once. A read and another visit on
        # the same day must not retire it again or change the original.
        assert ledger.read() == replace(original, selection=original.selection + 1)
        if manual:
            assert await studio.choose("cover", authorized=owner.current)
            assert studio.work.id == original.id and studio.working
            assert studio.settled_motivation()["energy"] == rest["energy"]
            await _earn(studio, now, 9)
        await _mode(studio, "leisure")
        day[0] += timedelta(days=1)
        await _mode(studio, "work")
        assert studio.working and studio.work.id == original.id
        assert studio.work.seconds == original.seconds + (9 if manual else 0)
        assert studio.settled_motivation()["energy"] == pytest.approx(58.8 if manual else 82.9)
        assert ledger.read_life()[0].cover_seconds == (8028 if manual else 8019)
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_pauses_duplicate_receipts_and_overrun_do_not_consume_extra_energy(desk, monkeypatch):
    open_role, _, now, day = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity, create=False)
    receipts = []
    advance = HobbyLedger.advance_interval

    def remember(book, work_id, **event):
        receipts.append(event["event_id"])
        return advance(book, work_id, **event)

    monkeypatch.setattr(HobbyLedger, "advance_interval", remember)
    try:
        _say(owner, "/neko focus")
        await studio.desk._pending
        await studio.settle()
        now[0] += 90
        studio.desk.control("pause")
        await studio.settle()
        draft = studio.work
        before = ledger.read_life()
        assert draft.seconds == 90 and before[0].energy == 99
        receipt, = receipts
        # Even with a matching current selection and a later date, a spent
        # receipt cannot earn a second interval or advance the recovery day.
        _, earned = advance(
            ledger, draft.id, selection=draft.selection, previous_seconds=draft.seconds, seconds=90,
            event_id=receipt, credit_day=day[0] + timedelta(days=1), life=True,
        )
        assert not earned and ledger.read_life() == before
        now[0] += 1800
        studio.desk.control("resume")
        await studio.settle()
        assert studio.work == draft and ledger.read_life()[0].energy == 99
        studio.desk.control("sit")
        await studio.settle()
        await _earn(studio, now, 3600)
        state, _, _ = ledger.read_life()
        assert studio.work.complete and studio.work.id == draft.id
        assert state.cover_seconds + state.journal_seconds == 2700
        assert state.cover_completed + state.journal_completed == 1
        assert state.energy == 70
    finally:
        await owner.aclose()
