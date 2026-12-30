"""A pending stop is successful only when no save is being mistaken for cleanup."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.hobby_ledger import HobbyLedger
from tests.support.loop_waits import wait_until
from tests.unit.test_installed_stage import work_clock  # noqa: F401
from tests.unit.test_installed_work import _say
from tests.unit.test_life_journey import _action, _frames, window  # noqa: F401
from utils import preferences


@pytest.mark.parametrize("op", ["leisure", "disable"])
async def test_settled_fractional_intervals_do_not_block_stopping_a_slow_opening(
    window, work_clock, monkeypatch, op,
):
    async with window() as (owner, studio):
        await _action(owner, "work")
        book = HobbyLedger(*studio.identity, create=False)
        # Let both intervals enter the same writer before it gets a turn.
        work_clock.seconds += 12.3
        _say(owner, "/neko leisure")
        _say(owner, "/neko work")
        work_clock.seconds += 7.9
        _say(owner, "/neko leisure")
        assert studio.pending_seconds() == pytest.approx(20.2)
        await studio.settle()
        assert book.read().seconds == 20.2 and not studio.writing
        outstanding = studio.pending_seconds()
        await _action(owner, "sync")

        release = asyncio.Event()
        perform = studio._perform

        async def hold(change):
            if change.command == "visit":
                await release.wait()
            await perform(change)

        monkeypatch.setattr(studio, "_perform", hold)
        try:
            pending = await _action(owner, "work")
            reply = await _action(owner, op, revision=pending["revision"])
            assert reply["result"] == "ok"
            assert outstanding == 0 and pending["opening"] == "pending"
            assert not reply["working"] and "opening" not in reply
            if op == "leisure":
                assert reply["mode"] == "leisure"
            else:
                assert not reply["creation_enabled"]
        finally:
            release.set()
            await studio.settle()
        assert book.read().seconds == 20.2 and studio.pending_seconds() == 0


async def test_one_unsettled_microsecond_survives_a_larger_save(window, work_clock, monkeypatch):
    async with window() as (owner, studio):
        await _action(owner, "work")
        book = HobbyLedger(*studio.identity, create=False)
        waiting, release = asyncio.Event(), asyncio.Event()
        perform = studio._perform

        async def hold_last(change):
            if change.command == "credit" and change.seconds == 0.000001:
                waiting.set()
                await release.wait()
            await perform(change)

        monkeypatch.setattr(studio, "_perform", hold_last)
        try:
            work_clock.seconds += 12.3
            studio._checkpoint()
            work_clock.seconds += 0.000001
            _say(owner, "/neko leisure")
            await wait_until(waiting.is_set)
            assert book.read().seconds == 12.3
            assert studio.pending_seconds() == 0.000001
        finally:
            release.set()
            await studio.settle()
        assert book.read().seconds == 12.300001 and studio.pending_seconds() == 0


@pytest.mark.parametrize("case", ["leisure", "disable", "reread", "preference", "settings_failure"])
async def test_only_withdrawn_opening_cleanup_may_outlive_a_successful_stop(window, monkeypatch, case):
    async with window() as (owner, studio):
        release, cleanup = asyncio.Event(), asyncio.Event()
        perform = studio._perform
        if case == "reread":
            original = HobbyLedger(*studio.identity).visit(studio.today(), choice="journal")

        async def hold(change):
            if change.command == "visit":
                await release.wait()
            if change.command == "refresh" and case == "reread":
                await cleanup.wait()
            await perform(change)

        monkeypatch.setattr(studio, "_perform", hold)
        try:
            pending = await _action(owner, "work")
            assert pending["opening"] == "pending"
            if case == "settings_failure":
                monkeypatch.setattr(preferences, "asave_global_conversation_settings_versioned",
                                    AsyncMock(side_effect=OSError("settings unavailable")))
            if case == "preference":
                _say(owner, "/neko prefer palette orange")
            op = "disable" if case in ("disable", "settings_failure") else "leisure"
            click = asyncio.create_task(_action(owner, op, revision=pending["revision"]))
            if case == "reread":
                await wait_until(lambda: studio.active_opening is None)
                release.set()
            reply = await asyncio.wait_for(click, 2)
            assert reply["result"] == ("unavailable" if case in ("preference", "settings_failure") else "ok")
            assert studio.writing and not studio.working and not studio.pending_seconds()
            if op == "leisure":
                assert reply["mode"] == "leisure"
            else:
                assert reply["creation_enabled"] is (case == "settings_failure")
            assert "opening" not in reply and not reply["working"]
        finally:
            release.set()
            cleanup.set()
            await studio.settle()
        if case == "reread":
            await wait_until(lambda: _frames(owner)[-1]["work"] is not None)
            assert studio.work.id == original.id
        assert [frame for frame in _frames(owner) if frame.get("op") == op] == [reply]


@pytest.mark.parametrize("save", ["slow", "failed", "saved"])
async def test_preparing_stop_crossing_completion_reports_the_earned_interval(window, work_clock, monkeypatch, save):
    async with window() as (owner, studio):
        opened, saved = asyncio.Event(), asyncio.Event()
        perform = studio._perform

        async def hold(change):
            if change.command == "visit":
                await opened.wait()
            if change.command == "credit" and save == "slow":
                await saved.wait()
            await perform(change)

        monkeypatch.setattr(studio, "_perform", hold)
        try:
            pending = await _action(owner, "work")
            assert pending["opening"] == "pending"
            opened.set()
            await wait_until(lambda: _frames(owner)[-1]["working"])
            book = HobbyLedger(*studio.identity, create=False)
            work_clock.seconds += 35
            with monkeypatch.context() as patch:
                if save == "failed":
                    patch.setattr(HobbyLedger, "advance_interval", Mock(side_effect=OSError("no write")))
                reply = await _action(owner, "leisure", revision=pending["revision"])
            assert reply["mode"] == "leisure" and not reply["working"]
            assert reply["result"] == ("ok" if save == "saved" else "unavailable")
            assert book.read().seconds == (35 if save == "saved" else 0)
        finally:
            opened.set()
            saved.set()
            await studio.settle()
        assert book.read().seconds == (0 if save == "failed" else 35)
        if save == "failed":
            assert reply["work"]["title"] == book.read().title
            assert (await _action(owner, "work"))["working"]
            work_clock.seconds += 10
            assert (await _action(owner, "leisure"))["result"] == "ok"
            assert book.read().seconds == 10


async def test_disable_does_not_lose_a_failed_interval_ahead_of_the_visit(window, work_clock, monkeypatch):
    async with window() as (owner, studio):
        await _action(owner, "work")
        book = HobbyLedger(*studio.identity, create=False)
        entered, release = asyncio.Event(), asyncio.Event()
        perform, withdraw = studio._perform, studio.withdraw_opening

        async def hold(change):
            if change.command == "credit":
                entered.set()
                await release.wait()
                raise OSError("no write")
            await perform(change)

        def stop():
            withdraw()
            release.set()

        monkeypatch.setattr(studio, "_perform", hold)
        monkeypatch.setattr(studio, "withdraw_opening", stop)
        try:
            work_clock.seconds += 35
            _say(owner, "/neko leisure")
            _say(owner, "/neko work")
            await wait_until(entered.is_set)
            assert studio.has_queued_visit and studio.pending_seconds() == 35
            reply = await _action(owner, "disable")
            assert reply["result"] == "unavailable" and reply["creation_enabled"]
            assert book.read().seconds == 0
        finally:
            release.set()
