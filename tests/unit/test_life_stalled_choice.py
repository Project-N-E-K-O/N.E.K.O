"""An earned interval can be blocked with a typed draft choice queued behind it."""

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import install_life
from tests.unit.test_installed_life import _locked_book
from tests.unit.test_installed_stage import work_clock as work_clock
from tests.unit.test_life_journey import _action, _frames, window as window

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def _switch_in_chat(owner, studio):
    await owner.manager._process_stream_data_internal({"input_type": "text", "data": "/neko journal"})
    await studio.wait_active_save()  # Do not give the stalled queue an extra attempt.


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
