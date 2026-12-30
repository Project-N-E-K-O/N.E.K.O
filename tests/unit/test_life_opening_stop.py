"""A stop may cross its own preparation result, never another page or decision."""

import asyncio

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import life_settings, life_surface
from tests.support.loop_waits import wait_until
from tests.unit.test_installed_stage import work_clock  # noqa: F401
from tests.unit.test_installed_work import _say
from tests.unit.test_life_journey import _action, _frames, window  # noqa: F401
from utils import preferences


@pytest.mark.parametrize("op", ["disable", "leisure"])
@pytest.mark.parametrize("failed", [False, True], ids=["ready", "failed"])
@pytest.mark.parametrize("intervening", [None, "sync", "input", "settings", "restart", "choose", "retry", "handover"])
async def test_the_preparing_page_can_stop_only_its_own_opening_once(window, monkeypatch, op, failed, intervening):
    async with window() as (owner, studio):
        release = asyncio.Event()
        perform = studio._perform

        async def hold(change):
            if change.command == "visit":
                await release.wait()
            await perform(change)

        monkeypatch.setattr(studio, "_perform", hold)
        if failed:
            def refuse(*args, **kwargs):
                raise OSError("local writer unavailable")

            visit = HobbyLedger.visit
            monkeypatch.setattr(HobbyLedger, "visit", refuse)
        try:
            pending = await _action(owner, "work")
            assert pending["opening"] == "pending"
            opening = studio.active_opening
            assert opening
        finally:
            release.set()
        if failed:
            await wait_until(lambda: _frames(owner)[-1].get("opening") == "failed")
            assert not studio.working and not _frames(owner)[-1]["working"]
            monkeypatch.setattr(HobbyLedger, "visit", visit)
        else:
            await wait_until(lambda: _frames(owner)[-1]["working"])
        assert studio.confirmed_opening(opening) is (not failed)
        assert _frames(owner)[-1]["revision"] != pending["revision"]
        if intervening == "sync":
            await _action(owner, "sync")
        elif intervening == "input":
            _say(owner, "good morning")
        elif intervening == "settings":
            saved = await preferences.asave_global_conversation_settings_versioned({"companionFocus": False})
            assert saved.success
            await life_settings.load(owner)
        elif intervening == "restart":
            _say(owner, "/neko leisure")
            _say(owner, "/neko work")
            await studio.settle()
        elif intervening == "choose":
            assert await studio.choose("journal", authorized=owner.current)
        elif intervening == "retry":
            studio.ensure_work(entering=True)
            await studio.settle()
        elif intervening == "handover":
            owner.manager.websocket._neko_action_scope = "next"
            await _action(owner, "sync")

        reply = await _action(owner, op, revision=pending["revision"])
        if intervening:
            assert reply["result"] == "stale" and reply["mode"] == "work" and reply["creation_enabled"]
            assert studio.working is (not failed or intervening in ("restart", "choose", "retry"))
        else:
            assert reply["result"] == "ok" and not reply["working"] and "opening" not in reply
            assert not reply["creation_enabled"] if op == "disable" else reply["mode"] == "leisure"
            duplicate = await _action(owner, op, revision=pending["revision"])
            assert duplicate["result"] == "stale"


async def test_completion_at_the_timeout_boundary_is_still_confirmed(window, monkeypatch):
    async with window() as (owner, studio):
        wait = life_surface._Page._wait_for_save

        async def deadline(page, *, op=None):
            settled = await wait(page, op=op)
            # The writer has committed, but the shielded waiter just timed out.
            return False if op == "work" else settled

        monkeypatch.setattr(life_surface._Page, "_wait_for_save", deadline)
        reply = await _action(owner, "work")
        assert studio.working and reply["working"] and reply["result"] == "ok"
        assert "opening" not in reply
