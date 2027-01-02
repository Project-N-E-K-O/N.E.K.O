"""A live stop belongs to the displayed studio visit, not the most recent chat turn."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from main_logic.hobby_ledger import HobbyLedger
from tests.support.loop_waits import wait_until
from tests.unit.test_installed_stage import work_clock  # noqa: F401
from tests.unit.test_installed_work import _say
from tests.unit.test_life_journey import _action, _frames, window  # noqa: F401


@pytest.mark.parametrize("op", ["leisure", "disable"])
@pytest.mark.parametrize("case", ["chat", "replacement", "finished", "failed"])
async def test_stop_requires_the_same_pending_visit_even_before_the_next_push(window, monkeypatch, op, case):
    async with window() as (owner, studio):
        release = asyncio.Event()
        perform = studio._perform

        async def hold(change):
            if change.command == "visit":
                await release.wait()
                if case == "failed":
                    raise OSError("local writer unavailable")
            await perform(change)

        monkeypatch.setattr(studio, "_perform", hold)
        try:
            pending = await _action(owner, "work", work_request="first")
            opening = studio.active_opening
            assert opening and pending["opening"] == "pending" and pending["work_request"] == "first"
            revision = owner.input_revision
            if case != "replacement":
                manager = owner.manager
                manager._focus_inline_decision = AsyncMock(return_value=False)
                await manager._process_stream_data_internal({"input_type": "text", "data": "good morning"})
                assert owner.input_revision > revision and studio.active_opening == opening
            else:
                # Re-enter before the withdrawn visit lets the writer run again.
                studio.withdraw_opening()
                studio.ensure_work()
                assert owner.input_revision == revision and studio.active_opening not in (None, opening)
            assert _frames(owner)[-1]["revision"] == pending["revision"]
            if case in ("finished", "failed"):
                # The server may finish the visit while the click waits for
                # the page lock, before the window has seen the outcome.
                page = owner.component("life_surface").page
                await wait_until(lambda: page.worker is None)
                async with page.lock:
                    click = asyncio.create_task(_action(owner, op, revision=pending["revision"]))
                    await asyncio.sleep(0)
                    release.set()
                    await studio.settle()
                    assert studio.can_stop_opening(opening) and page.opening == opening
            else:
                click = asyncio.create_task(_action(owner, op, revision=pending["revision"]))
                await wait_until(lambda: click.done() or studio.active_opening is None)
        finally:
            release.set()
        reply = await click
        await studio.settle()
        if case == "chat":
            assert reply["result"] == "ok" and "opening" not in reply
            assert reply["mode"] == "leisure" if op == "leisure" else not reply["creation_enabled"]
            assert not studio.working and not HobbyLedger(*studio.identity, create=False).path.exists()
        else:
            assert reply["result"] == "stale" and reply["creation_enabled"] and reply["mode"] == "work"
            assert studio.working is (case != "failed")
        duplicate = await _action(owner, op, revision=pending["revision"])
        assert duplicate["result"] == "stale"


@pytest.mark.parametrize("during_write", ["chat", "credit", "new_visit"])
async def test_accepted_stop_follows_only_the_same_visit_during_settings_write(
    window, work_clock, monkeypatch, during_write,
):
    from utils import preferences

    async with window() as (owner, studio):
        release = asyncio.Event()
        perform = studio._perform

        async def hold(change):
            if change.command == "visit":
                await release.wait()
            await perform(change)

        monkeypatch.setattr(studio, "_perform", hold)
        try:
            pending = await _action(owner, "work")
            assert pending["opening"] == "pending"
        finally:
            release.set()
        await wait_until(lambda: _frames(owner)[-1]["working"])
        save = preferences.asave_global_conversation_settings_versioned
        current = []

        async def delayed_save(*args, **kwargs):
            current.append(kwargs["still_current"]())
            if during_write == "chat":
                revision = owner.input_revision
                manager = owner.manager
                manager._focus_inline_decision = AsyncMock(return_value=False)
                await manager._process_stream_data_internal({"input_type": "text", "data": "good morning"})
                assert owner.input_revision > revision
            elif during_write == "credit":
                work_clock.seconds += 20
                studio._timer._run()
                assert studio.credit_only
            else:
                _say(owner, "/neko leisure")
                _say(owner, "/neko work")
                await studio.settle()
            current.append(kwargs["still_current"]())
            return await save(*args, **kwargs)

        monkeypatch.setattr(preferences, "asave_global_conversation_settings_versioned", delayed_save)
        reply = await _action(owner, "disable", revision=pending["revision"])
        assert current == [True, during_write != "new_visit"]
        if during_write == "new_visit":
            assert reply["result"] != "ok" and reply["creation_enabled"] and studio.working
            return
        assert reply["result"] == "ok" and not reply["creation_enabled"]
        assert not studio.working
