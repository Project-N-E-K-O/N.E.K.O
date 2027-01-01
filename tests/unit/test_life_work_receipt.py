"""A studio click has one receipt even when the associated local save is slow."""

import asyncio
import json

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import install_life
from tests.support.loop_waits import wait_until
from tests.unit.test_installed_life import _locked_book, _waiting_writer, desk  # noqa: F401
from tests.unit.test_installed_stage import work_clock  # noqa: F401
from tests.unit.test_installed_work import _say
from tests.unit.test_life_journey import _action, window  # noqa: F401
from tests.unit.test_life_surface import _act, _frames, pages  # noqa: F401


async def test_withdrawn_page_pick_preserves_a_later_explicit_work_request(desk, monkeypatch):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    try:
        _say(owner, "/neko cover")
        await studio.settle()
        book = HobbyLedger(*studio.identity, create=False)
        original, page = book.read(), owner.manager.websocket
        with _waiting_writer(book, monkeypatch) as waiting:
            pick = asyncio.create_task(studio.choose("journal", authorized=lambda: owner.manager.websocket is page))
            await asyncio.wait_for(waiting.wait(), 2)
            _say(owner, "/neko work")
            opening = studio.active_opening
            assert opening
            owner.manager.websocket = object()
            now[0] += 20
        assert not await pick
        await studio.settle()
        assert studio.confirmed_opening(opening) and studio.working
        assert studio.pending_seconds() == 0 and book.read() == original
    finally:
        await owner.aclose()


@pytest.mark.parametrize("order", ["two_picks", "pick_then_work"])
@pytest.mark.parametrize("loaded", [True, False])
async def test_work_survives_the_whole_queue_of_refused_picks(desk, monkeypatch, order, loaded):
    open_role, _, now, day = desk
    owner, studio = open_role()
    entered, release = asyncio.Event(), asyncio.Event()
    perform, picks = studio._perform, []

    async def hold(change):
        if change.command == "choose_journal":
            picks.append(change)
            entered.set()
            await release.wait()
        await perform(change)

    try:
        book = HobbyLedger(*studio.identity)
        if loaded:
            _say(owner, "/neko cover")
            await studio.settle()
        else:
            book.visit(day[0], choice="cover")  # Previous run, not yet loaded into this session.
        original = book.read()
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", (0.2, 0.4))
        monkeypatch.setattr(studio, "_perform", hold)
        with _locked_book(book, monkeypatch):
            if order == "two_picks":
                _say(owner, "/neko work")
                await studio.wait_active_save()
                assert studio._retry is not None
            _say(owner, "/neko journal")
            await wait_until(entered.is_set)
            if order == "two_picks":
                result = _say(owner, "/neko journal")
            else:
                _say(owner, "/neko work")
            now[0] += 30
            release.set()
            await studio.wait_active_save()
            assert not studio.working and studio.pending_seconds() == 0
            now[0] += 90
        await wait_until(lambda: not studio.writing, 2)
        assert studio.working and book.read().id == original.id
        assert len(picks) == (2 if order == "two_picks" else 1)
        if order == "two_picks":
            assert json.loads(result())["studio"] == "unavailable"
        now[0] += 10
        _say(owner, "/neko leisure")
        await studio.settle()
        assert book.read().seconds == 10
    finally:
        release.set()
        await owner.aclose()


@pytest.mark.parametrize("outcome", ["failed", "leisure", "disable", "journal", "io_error"])
async def test_failed_pick_keeps_the_original_page_receipt_until_settled(window, monkeypatch, outcome):
    async with window() as (owner, studio):
        release = asyncio.Event()
        perform = studio._perform

        async def hold(change):
            if change.command == "visit":
                await release.wait()
            await perform(change)

        _say(owner, "/neko cover")
        await studio.settle()
        book = HobbyLedger(*studio.identity, create=False)
        await _action(owner, "sync")
        monkeypatch.setattr(studio, "_perform", hold)
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", (60,))
        with _locked_book(book, monkeypatch):
            try:
                pending = await _action(owner, "work")
                assert pending["opening"] == "pending"
                opening = studio.active_opening
            finally:
                release.set()
            await studio.wait_active_save()
            if outcome == "io_error":
                def fail_pick(change):
                    assert change.command == "choose_journal"
                    raise OSError("cannot save the new draft")

                monkeypatch.setattr(studio, "_apply", fail_pick)
            _say(owner, "/neko journal")
            await studio.wait_active_save()
            if outcome == "io_error":
                assert not studio.writing and not studio.working
                assert studio.opening_status(opening) == "failed"
                await wait_until(lambda: _frames(owner.manager.websocket)[-1].get("opening") == "failed")
                return
            assert studio._retry is not None
            assert studio.opening_status(opening) == "pending"
            if outcome == "failed":
                studio._retry._run()
                await studio.wait_active_save()
                await wait_until(lambda: _frames(owner.manager.websocket)[-1].get("opening") == "failed")
                assert studio.opening_status(opening) == "failed"
            assert not studio.working and not studio.pending_seconds()
        if outcome in ("leisure", "disable"):
            stopped = await _action(owner, outcome, revision=pending["revision"])
            assert stopped["result"] == "ok" and "opening" not in stopped
            assert not studio.working and studio._retry is None
        elif outcome == "journal":
            _say(owner, "/neko journal")
            await studio.settle()
            assert studio.working and studio.work.kind == "journal"
            assert studio.opening_status(opening) is None
            assert not studio.can_stop_opening(opening)


@pytest.mark.parametrize("op", ["leisure", "disable", "work"])
async def test_preparing_controls_still_target_the_opening_while_a_pick_is_waiting(window, monkeypatch, op):
    async with window() as (owner, studio):
        visit, picking, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        perform = studio._perform

        async def hold(change):
            if change.command == "visit":
                await visit.wait()
            if change.command == "choose_journal":
                picking.set()
                await release.wait()
            await perform(change)

        _say(owner, "/neko cover")
        await studio.settle()
        book = HobbyLedger(*studio.identity, create=False)
        original = book.read()
        await _action(owner, "sync")
        monkeypatch.setattr(studio, "_perform", hold)
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", (60,))
        with _locked_book(book, monkeypatch):
            try:
                pending = await _action(owner, "work")
                assert pending["opening"] == "pending"
                opening = studio.active_opening
                visit.set()
                await studio.wait_active_save()
                _say(owner, "/neko journal")
                await wait_until(picking.is_set)
                reply = await _action(owner, op, revision=pending["revision"])
            finally:
                visit.set()
                release.set()
                await studio.wait_active_save()
            assert reply["result"] == "ok" and not reply["working"]
            if op == "work":
                assert reply["opening"] == "pending" and studio.opening_status(opening) == "pending"
            else:
                assert "opening" not in reply
                assert reply["mode"] == "leisure" if op == "leisure" else not reply["creation_enabled"]
                assert studio._retry is None
        if op == "leisure":
            # The failed pick finished after the stop reply. No sync or new click.
            await wait_until(lambda: _frames(owner.manager.websocket)[-1]["work"] is not None)
            restored = _frames(owner.manager.websocket)[-1]
            assert restored["work"]["title"] == original.title and "op" not in restored
        await studio.settle()
        assert studio.working is (op == "work")
        assert book.read() == original and studio.pending_seconds() == 0


async def test_unstarted_pick_behind_a_busy_credit_cannot_consume_a_later_work_request(desk, monkeypatch):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    try:
        _say(owner, "/neko work")
        _say(owner, "/neko cover")
        await studio.settle()
        book = HobbyLedger(*studio.identity, create=False)
        original = book.read()
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", (60,))
        with _locked_book(book, monkeypatch):
            now[0] += 10
            assert not await studio.choose("journal", authorized=owner.current)
            await studio.wait_active_save()
            assert studio.pending_seconds() == 10 and studio._retry is not None
            _say(owner, "/neko leisure")
            _say(owner, "/neko work")
            await studio.wait_active_save()
            assert not studio.working
        now[0] += 70
        studio._retry._run()
        await studio.wait_active_save()
        assert studio.working and book.read().id == original.id and book.read().seconds == 10
        now[0] += 5
        _say(owner, "/neko leisure")
        await studio.settle()
        assert book.read().seconds == 15
    finally:
        await owner.aclose()


async def test_work_receipt_does_not_misreport_a_slow_successful_opening(pages, monkeypatch):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    perform = studio._perform

    async def slow_opening(change):
        if change.command == "visit":
            await asyncio.sleep(0.4)
        await perform(change)

    try:
        await _act(owner, "sync")
        monkeypatch.setattr(studio, "_perform", slow_opening)
        reply = await _act(owner, "work")
        await studio.wait_active_save()
        assert studio.working and len(HobbyLedger(*studio.identity, create=False).shelf()) == 1
        assert reply["op"] == "work" and reply["result"] == "ok" and reply["mode"] == "work"
        assert reply.get("opening") == "pending" and not reply["working"]
        await wait_until(lambda: _frames(owner.manager.websocket)[-1]["working"])
        ready = _frames(owner.manager.websocket)[-1]
        assert ready["work"]["title"] == studio.work.title and "opening" not in ready
        assert [frame for frame in _frames(owner.manager.websocket) if frame.get("op") == "work"] == [reply]
    finally:
        await owner.aclose()


@pytest.mark.parametrize("enabled", [True, False])
async def test_failed_opening_is_distinct_from_work_without_creation(pages, monkeypatch, enabled):
    open_role, settings, _, _ = pages
    settings["companionHobbies"] = enabled
    owner, studio = open_role()

    def refuse(*args, **kwargs):
        raise OSError("local writer unavailable")

    try:
        await _act(owner, "sync")
        monkeypatch.setattr(HobbyLedger, "visit", refuse)
        reply = await _act(owner, "work")
        assert reply["mode"] == "work" and not reply["working"] and not studio.writing
        assert "opening" not in reply
        assert reply["result"] == ("unavailable" if enabled else "ok")
    finally:
        await owner.aclose()


async def test_queued_retry_has_no_running_opening_receipt(pages, monkeypatch):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", (60,))
        with _locked_book(HobbyLedger(*studio.identity), monkeypatch):
            reply = await _act(owner, "work")
            assert reply["result"] == "unavailable" and not reply["working"]
            assert "opening" not in reply
            assert studio._retry is not None and studio.has_queued_visit
            assert studio.active_opening is None
    finally:
        await owner.aclose()


@pytest.mark.parametrize("outcome", ["failure", "chat_withdrawal", "stop_after_reply"])
async def test_an_unfinished_opening_can_be_withdrawn_and_never_claims_creation(pages, monkeypatch, outcome):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    entered, release = asyncio.Event(), asyncio.Event()
    perform = studio._perform

    async def hold(change):
        if change.command == "visit":
            entered.set()
            await release.wait()
            if outcome == "failure":
                raise OSError("local writer unavailable")
        await perform(change)

    try:
        await _act(owner, "sync")
        monkeypatch.setattr(studio, "_perform", hold)
        click = asyncio.create_task(_act(owner, "work"))
        await wait_until(entered.is_set)
        assert studio.active_opening is not None
        if outcome == "chat_withdrawal":
            _say(owner, "/neko leisure")
            assert studio.active_opening is None
            release.set()
        reply = await asyncio.wait_for(click, 1)
        assert not reply["working"] and reply["work"] is None
        assert not owner.component("life_surface").page.lock.locked()
        if outcome == "chat_withdrawal":
            assert reply["mode"] == "leisure" and reply["result"] == "stale" and "opening" not in reply
        else:
            assert reply["result"] == "ok" and reply["opening"] == "pending"
        if outcome == "stop_after_reply":
            stop = await asyncio.wait_for(_act(owner, "leisure"), 1)
            assert stop["mode"] == "leisure" and studio.active_opening is None and "opening" not in stop
        release.set()
        await studio.wait_active_save()
        if outcome == "failure":
            await wait_until(lambda: _frames(owner.manager.websocket)[-1].get("opening") == "failed")
            assert "op" not in _frames(owner.manager.websocket)[-1]
        else:
            assert "opening" not in _frames(owner.manager.websocket)[-1]
        assert not studio.working and not any(f["working"] for f in _frames(owner.manager.websocket))
        assert not HobbyLedger(*studio.identity, create=False).path.exists()
    finally:
        release.set()
        await owner.aclose()


async def test_pending_opening_ends_when_the_last_sqlite_retry_fails(pages, monkeypatch):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    release = asyncio.Event()
    perform = studio._perform

    async def hold(change):
        if change.command == "visit":
            await release.wait()
        await perform(change)

    try:
        await _act(owner, "sync")
        monkeypatch.setattr(studio, "_perform", hold)
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", (60,))
        book = HobbyLedger(*studio.identity)
        with _locked_book(book, monkeypatch):
            reply = await asyncio.wait_for(_act(owner, "work"), 1)
            assert reply["opening"] == "pending"
            release.set()
            await studio.wait_active_save()
            assert studio._retry is not None
            studio._retry._run()
            await studio.wait_active_save()
            assert studio.writing and studio._worker is studio._retry is None
            await wait_until(lambda: _frames(owner.manager.websocket)[-1].get("opening") == "failed")
            assert not any(frame["working"] for frame in _frames(owner.manager.websocket))
        assert book.read() is None
        recovered = await _act(owner, "work")
        assert recovered["working"] and "opening" not in recovered and len(book.shelf()) == 1
    finally:
        release.set()
        await owner.aclose()


async def test_a_new_work_request_can_follow_a_withdrawn_opening(pages, monkeypatch):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    release = asyncio.Event()
    perform = studio._perform

    async def hold(change):
        if change.command == "visit" and not release.is_set():
            await release.wait()
            raise OSError("withdrawn writer failed")
        await perform(change)

    try:
        await _act(owner, "sync")
        monkeypatch.setattr(studio, "_perform", hold)
        first = await _act(owner, "work")
        assert first["opening"] == "pending"
        stopped = await _act(owner, "leisure")
        assert stopped["mode"] == "leisure" and "opening" not in stopped
        again = await _act(owner, "work")
        assert again["opening"] == "pending" and again["revision"] != first["revision"]
        release.set()
        await wait_until(lambda: _frames(owner.manager.websocket)[-1]["working"])
        assert not any(f.get("opening") == "failed" for f in _frames(owner.manager.websocket))
        assert len(HobbyLedger(*studio.identity, create=False).shelf()) == 1
    finally:
        release.set()
        await owner.aclose()
