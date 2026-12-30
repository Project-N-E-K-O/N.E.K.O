"""An earned interval can be blocked with a typed draft choice queued behind it."""

from unittest.mock import Mock

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import install_life
from tests.support.loop_waits import wait_until
from tests.unit.test_installed_life import _locked_book
from tests.unit.test_installed_stage import work_clock as work_clock
from tests.unit.test_installed_work import _say
from tests.unit.test_life_journey import _action, _frames, window as window

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def _switch_in_chat(owner, studio):
    await owner.manager._process_stream_data_internal({"input_type": "text", "data": "/neko journal"})
    await studio.wait_active_save()  # Do not give the stalled queue an extra attempt.


async def _refuse_pick_and_reread(owner, studio, monkeypatch):
    """Keep the prior hidden-draft cases by also failing the one recovery read."""
    failed_read = Mock(side_effect=OSError("snapshot unavailable"))
    with monkeypatch.context() as fault:
        fault.setattr(HobbyLedger, "snapshot", failed_read)
        _say(owner, "/neko journal")
        await studio.wait_active_save()
    failed_read.assert_called_once()
    assert studio.working and studio.work is None and not studio.writing


@pytest.mark.parametrize("repeat_work", [False, True], ids=["single_pick", "repeat_work"])
async def test_refused_pick_restores_the_visible_draft_without_restarting_its_clock(
    window, work_clock, monkeypatch, repeat_work,
):
    async with window() as (owner, studio):
        await _action(owner, "choose_cover")
        await _action(owner, "work")
        book = HobbyLedger(*studio.identity, create=False)
        original = book.read()
        with _locked_book(book, monkeypatch):
            if repeat_work:
                await _refuse_pick_and_reread(owner, studio, monkeypatch)
                await wait_until(lambda: _frames(owner)[-1]["work"] is None)
            _say(owner, "/neko journal")
            if repeat_work:
                # The work request arrives before the writer can resolve the second pick.
                _say(owner, "/neko work")
            await studio.wait_active_save()
            # Reads can finish under this lock. A second visit would still be queued.
            assert studio.working and not studio.writing
            assert studio.work is not None and studio.work.id == original.id

        # Neither a sync nor the next automatic checkpoint should be needed.
        await wait_until(lambda: owner.component("life_surface").page.worker is None, 2)
        frame = _frames(owner)[-1]
        assert frame["working"] and frame["work"]["title"] == original.title
        assert studio.working and not studio.has_pending_opening and book.read() == original
        work_clock.seconds += 10
        await _action(owner, "leisure")
        assert book.read().id == original.id and book.read().seconds == 10


@pytest.mark.parametrize("action", ["work", "withdraw", "retry_only"])
async def test_only_an_explicit_work_request_reopens_after_a_busy_pick_and_failed_save(
    window, work_clock, monkeypatch, action,
):
    async with window() as (owner, studio):
        await _action(owner, "choose_cover")
        await _action(owner, "work")
        book = HobbyLedger(*studio.identity, create=False)
        original = book.read()
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", (60,))
        work_clock.seconds += 10
        with _locked_book(book, monkeypatch):
            assert (await _action(owner, "choose_journal"))["result"] == "unavailable"
            await studio.wait_active_save()
            assert studio.work == original and not studio.working

        # The old draft is visible but its paused clock cannot survive a failed save.
        failed_save = Mock(side_effect=OSError("write failed"))
        with monkeypatch.context() as fault:
            fault.setattr(HobbyLedger, "advance_interval", failed_save)
            if action == "retry_only":
                studio._retry._run()
            else:
                _say(owner, "/neko work")
                if action == "withdraw":
                    _say(owner, "/neko leisure")
            await studio.wait_active_save()
        failed_save.assert_called_once()
        assert studio.last_credit_failure and not studio.has_pending_opening
        assert studio.working is (action == "work")
        if action == "work":
            assert studio.work.id == original.id
            await wait_until(lambda: owner.component("life_surface").page.worker is None, 2)
            assert _frames(owner)[-1]["working"]
        work_clock.seconds += 5
        await _action(owner, "leisure")
        assert book.read().id == original.id
        assert book.read().seconds == (5 if action == "work" else 0)


@pytest.mark.parametrize("stalled", [True, False])
async def test_work_waiting_on_an_unstarted_pick_does_not_block_the_next_button(
    window, work_clock, monkeypatch, stalled,
):
    async with window() as (owner, studio):
        await _action(owner, "choose_cover")
        await _action(owner, "work")
        ledger = HobbyLedger(*studio.identity, create=False)
        cover = studio.work
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", () if stalled else (60,))
        with _locked_book(ledger, monkeypatch):
            await _refuse_pick_and_reread(owner, studio, monkeypatch)
            work_clock.seconds += 10
            assert not await studio.choose("journal", authorized=owner.current)
            await studio.wait_active_save()
            _say(owner, "/neko work")
            await studio.wait_active_save()
            assert studio.pending_seconds() == 10 and studio.has_pending_opening
        if not stalled:
            studio._retry._run()
            await studio.wait_active_save()
            assert studio.working and studio.work.id == cover.id
            await _action(owner, "sync")
            work_clock.seconds += 5
            studio._checkpoint()
        reply = await _action(owner, "choose_journal")
        assert not studio.writing and not studio.pending_seconds()
        assert ledger.read(cover.id).seconds == (10 if stalled else 15)
        if stalled:
            assert reply["result"] == "stale" and reply["work"]["kind"] == "cover"
            reply = await _action(owner, "choose_journal")
        assert reply["result"] == "ok" and reply["work"]["kind"] == "journal"


@pytest.mark.parametrize("op", ["leisure", "show_work", "choose_cover", "disable"])
async def test_stalled_save_and_chat_choice_recover_before_rechecking_the_button(
    window, work_clock, monkeypatch, op,
):
    async with window() as (owner, studio):
        await _action(owner, "choose_cover")
        shown = await _action(owner, "work")
        ledger = HobbyLedger(*studio.identity, create=False)
        cover = studio.work
        with _locked_book(ledger, monkeypatch):
            work_clock.seconds += 60
            await _switch_in_chat(owner, studio)
            for _ in install_life._BUSY_RETRIES:
                studio._retry._run()
                await studio.wait_active_save()
            assert studio.writing and studio._worker is studio._retry is None
            assert not studio.has_queued_visit and not studio.credit_only
            assert studio.pending_seconds() == 60 and not studio.working

        # A button for the old cover must not silently act on the journal.
        work_clock.seconds += 120
        response = await _action(owner, op, revision=shown["revision"])
        assert not studio.writing and studio.pending_seconds() == 0
        assert response["result"] == "stale" and response["revision"] != shown["revision"]
        assert response["work"]["kind"] == "journal" and response["working"]
        assert response["mode"] == "work" and response["creation_enabled"]
        assert not _frames(owner, "chat_blocks")
        assert ledger.read(cover.id).seconds == 60 and ledger.read().seconds == 0
        assert (await _action(owner, op))["result"] == "ok"
        assert ledger.read(cover.id).seconds == 60 and len(ledger.shelf()) == 2


async def test_only_a_current_click_retries_but_never_restarts_the_backoff(window, work_clock, monkeypatch):
    async with window() as (owner, studio):
        await _action(owner, "choose_cover")
        await _action(owner, "work")
        ledger = HobbyLedger(*studio.identity, create=False)
        attempts = []
        advance = HobbyLedger.advance_interval

        def track(book, *args, **kwargs):
            attempts.append(kwargs["event_id"])
            return advance(book, *args, **kwargs)

        monkeypatch.setattr(HobbyLedger, "advance_interval", track)
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", (60,))
        with _locked_book(ledger, monkeypatch):
            work_clock.seconds += 60
            await _switch_in_chat(owner, studio)
            scheduled = studio._retry
            assert (await _action(owner, "disable"))["result"] == "unavailable"
            assert studio._retry is scheduled and len(attempts) == 1
            scheduled._run()
            await studio.wait_active_save()
            assert (await _action(owner, "disable", revision="old"))["result"] == "stale"
            assert studio._worker is studio._retry is None and len(attempts) == 2
            assert (await _action(owner, "disable"))["result"] == "unavailable"
            assert studio._worker is studio._retry is None and len(attempts) == 3
        assert (await _action(owner, "disable"))["result"] == "stale"
        assert len(attempts) == 4 and len(set(attempts)) == 1
        assert ledger.read().kind == "journal" and studio.pending_seconds() == 0
        assert (await _action(owner, "disable"))["result"] == "ok"
