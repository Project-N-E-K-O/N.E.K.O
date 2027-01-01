"""Only a committed break can rearm the studio after a refused operation."""

import asyncio
import json
import sqlite3
from functools import partial
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import install_life, install_work, runtime
from main_logic.role_runtime.install_game import _GAME
from main_logic.role_runtime.sessions import SessionKernel
from tests.unit.test_installed_life import _locked_book, _show, _waiting_writer, desk  # noqa: F401
from tests.unit.test_installed_work import _say
from tests.unit.test_life_earned_energy import _earn
from tests.unit.test_life_rest_wake import _rest

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("failure", ["preference", "show", "twice"])
async def test_resting_desk_recovers_after_a_failed_chat_command_once(desk, monkeypatch, failure):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        book = await _rest(studio, now, day)
        original, deadline = book.read(), studio._rest_deadline()
        calls = []
        snapshot = HobbyLedger.snapshot

        def read(self, **kwargs):
            calls.append("read")
            if failure == "twice" or (failure == "show" and len(calls) == 1):
                raise OSError("busy reader")
            return snapshot(self, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(HobbyLedger, "snapshot", read)
            if failure == "preference":
                with _locked_book(book, monkeypatch):
                    result = _say(owner, "/neko cover blue")
                    await studio.settle()
                assert not book.preferences()
                assert json.loads(result()) == {"studio": "unavailable"}
            else:
                await _show(owner, "/neko show")
                assert owner.manager.render_chat_blocks.await_count == 1
        assert calls == ["read"] * (1 if failure == "preference" else 2)
        if failure == "twice":
            assert not studio.writing and not studio.working and studio._rest_wake is None
            assert await studio.refresh()
        assert studio._rest_wake and studio._rest_deadline() == deadline
        assert studio.work == original and not studio.working
        now[0] += deadline - studio.wall_time()
        studio._rest_due(studio._rest_key)
        await studio.settle()
        assert studio.working and studio.pending_seconds() == 0
        assert book.read().seconds == original.seconds
    finally:
        await owner.aclose()


@pytest.mark.parametrize("command", ["wake", "button", "chat"])
async def test_broken_visit_recovers_only_the_persisted_break(desk, monkeypatch, command):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        book = await _rest(studio, now, day)
        original, deadline = book.read(), studio._rest_deadline()
        error = OSError if command == "wake" else sqlite3.OperationalError
        with monkeypatch.context() as patch:
            visit = Mock(side_effect=error("cannot write"))
            patch.setattr(HobbyLedger, "visit", visit)
            if command == "wake":
                now[0] += deadline - studio.wall_time()
                studio._rest_due(studio._rest_key)
            elif command == "button":
                assert not await studio.choose("journal", authorized=owner.current)
            else:
                result = _say(owner, "/neko journal")
            await studio.settle()
            visit.assert_called_once()
        assert studio._rest_wake and studio._rest_deadline() == deadline
        assert studio.work == original and not studio.working and not studio.writing
        if command == "chat":
            assert json.loads(result()) == {"studio": "unavailable"}
        wait = install_life._HEARTBEAT if command == "wake" else deadline - studio.wall_time()
        assert studio._rest_wake.when() - asyncio.get_running_loop().time() == pytest.approx(wait, abs=2)
        now[0] += wait
        studio._rest_due(studio._rest_key)
        await studio.settle()
        assert studio.working and studio.pending_seconds() == 0
        assert book.read() == original
    finally:
        await owner.aclose()


@pytest.mark.parametrize("failure", ["settings", "capacity", "busy"])
async def test_due_rest_recovers_without_a_second_user_action(desk, monkeypatch, failure):
    open_role, _, now, day = desk
    monkeypatch.setattr(runtime, "SessionKernel", partial(SessionKernel, max_active=2, clock=lambda: now[0]))
    owner, studio = open_role()
    try:
        book = await _rest(studio, now, day)
        original = book.read()
        deadline = book.read_life()[0].rest_until
        now[0] += deadline - studio.wall_time()

        async def wake():
            studio._rest_due(studio._rest_key)
            await studio.wait_active_save()

        if failure == "settings":
            with monkeypatch.context() as patch:
                patch.setattr(install_work, "selected", AsyncMock(return_value=None))
                await wake()
        elif failure == "capacity":
            with _GAME.work(owner, preemptible=True):
                await wake()
        else:
            with _locked_book(book, monkeypatch):
                await wake()
                for _ in install_life._BUSY_RETRIES:
                    assert studio._retry is not None
                    studio._retry._run()
                    await studio.wait_active_save()

        retry = studio._rest_wake
        assert retry and retry.when() - asyncio.get_running_loop().time() >= 1
        assert not studio.writing and not studio.session.active() and studio.work == original
        assert book.read_life()[0].rest_until == deadline and studio.pending_seconds() == 0
        studio.resume_rest()
        assert retry is studio._rest_wake and not studio.writing
        now[0] += 150
        key = studio._rest_key
        studio._rest_due(key)
        studio._rest_due(key)
        await studio.wait_active_save()
        assert studio.working and studio._rest_wake is None and studio.pending_seconds() == 0
        assert book.read().id == original.id and book.read().seconds == original.seconds
        await _earn(studio, now, 10)
        assert book.read().seconds == original.seconds + 10
        owner.manager.send_status.assert_not_awaited()
        owner.manager.render_chat_blocks.assert_not_awaited()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("reason", ["busy", "withdrawn"])
async def test_refused_pick_preserves_the_rest_not_the_request(desk, monkeypatch, reason):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        book = await _rest(studio, now, day)
        original, old_key = book.read(), studio._rest_key
        if reason == "busy":
            with _locked_book(book, monkeypatch):
                assert not await studio.choose("journal", authorized=owner.current)
        else:
            allowed = Mock(side_effect=[True, False])
            assert not await studio.choose("journal", authorized=allowed)
            assert allowed.call_count == 2
        assert studio._rest_wake and studio._rest_key == old_key
        assert studio.work == original and not studio.working and not studio.writing
        studio._rest_due(old_key)
        assert not studio.writing  # A cancelled callback cannot start a visit.
        now[0] += old_key[1] - studio.wall_time()
        studio._rest_due(studio._rest_key)
        await studio.wait_active_save()
        assert studio.working and studio._rest_wake is None and studio.work.id == original.id
        assert studio.work.seconds == original.seconds and studio.pending_seconds() == 0
        assert all(work.kind != "journal" for work in book.shelf())
    finally:
        await owner.aclose()


@pytest.mark.parametrize("outcome", ["busy", "withdrawn", "chosen"])
async def test_pick_replaces_a_busy_wake_without_inheriting_its_provisional_seat(desk, monkeypatch, outcome):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        book = await _rest(studio, now, day)
        original, key = book.read(), studio._rest_key
        now[0] += key[1] - studio.wall_time()
        with _locked_book(book, monkeypatch):
            studio._rest_due(key)
            await studio.wait_active_save()
            retry = studio._retry
            assert retry is not None and studio.has_queued_visit and not studio.working
            if outcome == "busy":
                assert not await studio.choose("journal", authorized=owner.current)
        if outcome == "withdrawn":
            allowed = Mock(side_effect=[True, False])
            assert not await studio.choose("journal", authorized=allowed)
            assert allowed.call_count == 2
        elif outcome == "chosen":
            assert await studio.choose("journal", authorized=owner.current)
        assert retry.cancelled() and not studio.writing
        if outcome == "chosen":
            assert studio.working and studio.work.kind == "journal" and studio._rest_wake is None
            await _earn(studio, now, 10)
            assert book.read().seconds == 10 and book.read(original.id).seconds == original.seconds
            return
        assert not studio.working and not studio.session.active() and studio._timer is None
        assert studio._rest_wake is not None and studio._rest_key == key
        now[0] += 90
        assert studio.pending_seconds() == 0 and studio.work == original and book.read() == original
        studio._rest_due(studio._rest_key)
        await studio.wait_active_save()
        assert studio.working and studio.work.id == original.id and studio.pending_seconds() == 0
        await _earn(studio, now, 10)
        assert book.read().seconds == original.seconds + 10
    finally:
        await owner.aclose()


async def test_work_behind_a_refused_rest_pick_recovers_the_deadline_after_a_failed_refresh(desk, monkeypatch):
    open_role, _, now, day = desk
    owner, studio = open_role()
    reading, fail_read = asyncio.Event(), asyncio.Event()
    picking, release = asyncio.Event(), asyncio.Event()
    unlocked = asyncio.Event()
    perform = studio._perform

    async def hold(change):
        if change.command == "refresh":
            reading.set()
            await fail_read.wait()
            raise OSError("transient read failure")
        if change.command == "choose_journal":
            picking.set()
            await release.wait()
        if change.command == "visit":
            await unlocked.wait()
        await perform(change)

    try:
        book = await _rest(studio, now, day)
        original, key = book.read(), studio._rest_key
        monkeypatch.setattr(studio, "_perform", hold)
        assert studio.request_refresh()
        await asyncio.wait_for(reading.wait(), 2)
        pick = asyncio.create_task(studio.choose("journal", authorized=owner.current))
        try:
            await asyncio.sleep(0)  # The pick was made while the break was still visible.
            fail_read.set()
            await asyncio.wait_for(picking.wait(), 2)
            assert studio.work is None
            assert studio.desk.select("work")
            with _locked_book(book, monkeypatch):
                release.set()
                assert not await pick
        finally:
            release.set()
            fail_read.set()
            unlocked.set()
            await pick
        await studio.wait_active_save()
        assert studio._rest_key == key and studio._rest_wake is not None
        assert not studio.working and not studio.pending_seconds() and book.read() == original
        now[0] += key[1] - studio.wall_time()
        studio._rest_due(studio._rest_key)
        await studio.wait_active_save()
        assert studio.working and studio.work.id == original.id and not studio.pending_seconds()
    finally:
        fail_read.set()
        release.set()
        await owner.aclose()


async def test_reconnected_controller_can_reclaim_a_break_while_an_old_pick_waits(desk, monkeypatch):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        book = await _rest(studio, now, day)
        original, old = book.read(), studio._rest_key
        manager, previous = owner.manager, owner.manager.websocket
        with _waiting_writer(book, monkeypatch) as waiting:
            pick = asyncio.create_task(studio.choose("journal", authorized=lambda: manager.websocket is previous))
            await asyncio.wait_for(waiting.wait(), 2)
            manager.websocket = AsyncMock()
            manager._reload_generation = owner.reload_generation + 1
            await install_work.send_action_state(manager, manager.websocket)
            now[0] += old[1] - studio.wall_time()
            assert studio._rest_key == (owner.reload_generation, old[1])
            studio._rest_due(studio._rest_key)
            assert studio._rest_wake and not studio.has_queued_visit
        assert not await pick
        await studio.wait_active_save()
        assert not studio.working and studio.work == original
        now[0] += 150
        studio._rest_due(studio._rest_key)
        await studio.wait_active_save()
        assert studio.working and studio.work.id == original.id and studio.pending_seconds() == 0
    finally:
        await owner.aclose()


@pytest.mark.parametrize("boundary", ["leave", "off", "retire", "reload", "deadline", "switch"])
async def test_an_unchanged_elapsed_decision_never_spins_or_follows_a_replaced_visit(desk, monkeypatch, boundary):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        book = await _rest(studio, now, day)
        original = book.read()
        now[0] += studio._rest_key[1] - studio.wall_time()
        with monkeypatch.context() as patch:
            # The store still returns the very same elapsed decision.
            decide = Mock(side_effect=[None, AssertionError("unbounded immediate reconsideration")])
            patch.setattr(HobbyLedger, "visit", decide)
            studio._rest_due(studio._rest_key)
            await studio.wait_active_save()
            decide.assert_called_once()
        retry, key = studio._rest_wake, studio._rest_key
        assert retry and retry.when() - asyncio.get_running_loop().time() >= 1
        assert not studio.writing and not studio.working
        if boundary == "leave":
            assert studio.desk.select("leisure")
        elif boundary == "off":
            studio.creation_changed(False)
        elif boundary == "retire":
            await owner.aclose()
        elif boundary == "reload":
            owner.manager._reload_generation = owner.reload_generation + 1
        elif boundary == "deadline":
            studio._deadline = now[0] + 1
        else:
            assert await studio.choose("journal", authorized=owner.current)
        now[0] += 150
        studio._rest_due(key)
        assert retry.cancelled() and not studio.writing and studio._rest_wake is None
        if boundary == "switch":
            assert studio.working and studio.work.kind == "journal"
        else:
            assert not studio.working and not studio.pending_seconds() and book.read() == original
    finally:
        await owner.aclose()


async def test_a_committed_switch_without_a_view_must_not_restore_the_old_rest(desk, monkeypatch):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        book = await _rest(studio, now, day)
        original, key = book.read(), studio._rest_key
        with monkeypatch.context() as patch:
            patch.setattr(HobbyLedger, "snapshot", Mock(side_effect=OSError("read failed after commit")))
            assert await studio.choose("journal", authorized=owner.current)
        chosen = book.read()
        assert chosen.kind == "journal" and chosen.id != original.id
        studio._rest_due(key)
        assert studio._rest_wake is None and studio.work is None and studio.working
        await _earn(studio, now, 10)
        assert book.read().id == chosen.id and book.read().seconds == 10
        assert book.read(original.id).seconds == original.seconds
    finally:
        await owner.aclose()


@pytest.mark.parametrize("failure", ["snapshot", "twice", "projection"])
async def test_committed_longer_rest_recovers_a_failed_read_without_repeating_the_visit(desk, monkeypatch, failure):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        book = await _rest(studio, now, day, deeper=True)
        old = studio._rest_key
        original = book.read()
        now[0] += old[1] - studio.wall_time()
        visit, snapshot = HobbyLedger.visit, HobbyLedger.snapshot
        calls = []

        def track(self, *args, **kwargs):
            calls.append("visit")
            return visit(self, *args, **kwargs)

        def recover(self, **kwargs):
            calls.append("read")
            if failure == "projection" and calls.count("read") == 1:
                with monkeypatch.context() as patch:
                    patch.setattr(HobbyLedger, "_life_view", Mock(side_effect=OSError("decision unavailable")))
                    return snapshot(self, **kwargs)
            if calls.count("read") <= (2 if failure == "twice" else 1):
                raise OSError("transient failure after commit")
            return snapshot(self, **kwargs)

        monkeypatch.setattr(HobbyLedger, "visit", track)
        monkeypatch.setattr(HobbyLedger, "snapshot", recover)
        studio._rest_due(old)
        await studio.wait_active_save()
        assert calls == ["visit", "read", "read"]
        if failure == "twice":
            assert not studio.writing and not studio.working and studio._rest_wake is None
            assert await studio.refresh()
            assert calls == ["visit", "read", "read", "read"]
        state = book.read_life()[0]
        assert state.rest_round == 1 and state.rest_until > old[1]
        assert studio._rest_wake and studio._rest_key[1] == state.rest_until
        assert studio.work == original and not studio.working and studio.pending_seconds() == 0
    finally:
        await owner.aclose()
