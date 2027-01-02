"""A declined naming edit is retried by the user, never by the clock."""

import asyncio
from datetime import timedelta
from unittest.mock import Mock

import pytest

from main_logic.hobby_ledger import HobbyLedger, LedgerBusy
from tests.unit.test_installed_life import _locked_book, _waiting_writer, desk  # noqa: F401
from tests.unit.test_life_surface import _act, pages  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("operation", ["reserve", "choose"])
@pytest.mark.parametrize("cause", ["ledger", "sqlite"])
async def test_busy_naming_keeps_the_same_leisure_controls_for_a_manual_retry(pages, monkeypatch, operation, cause):
    open_role, _, _, day = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        await _act(owner, "leisure")
        view = await _act(owner, "choose_cover")
        options = {}
        if operation == "choose":
            await _act(owner, "reserve")
            day[0] += timedelta(days=1)
            view = await _act(owner, "sync")
            assert view["choices"]
            options = {"choice": 1}
        else:
            assert view["can_reserve"]
        ledger = HobbyLedger(*studio.identity, create=False)
        before = ledger.read_agenda()
        with monkeypatch.context() as patch:
            if cause == "ledger":
                denied = Mock(side_effect=LedgerBusy)
                patch.setattr(HobbyLedger, "change_naming", denied)
                failed = await _act(owner, operation, **options)
                denied.assert_called_once()
            else:
                with _locked_book(ledger, patch):
                    failed = await _act(owner, operation, **options)
        assert failed["result"] == "unavailable"
        assert not studio.writing and studio._retry is None and not studio.working
        assert ledger.read_agenda() == before
        for key in ("work", "revision", "choices", "can_reserve", "reserved_for"):
            assert failed[key] == view[key]
        retried = await _act(owner, operation, revision=view["revision"], **options)
        assert retried["result"] == "ok"
        after = ledger.read_agenda()
        assert after.revision == before.revision + 1
        if operation == "reserve":
            assert after.naming_day == day[0] + timedelta(days=1)
        else:
            assert after.latest_alias == view["choices"][1] and after.naming_day is None
    finally:
        await owner.aclose()


async def test_busy_reservation_reflects_the_new_selection_instead_of_republishing_the_old_cover(pages, monkeypatch):
    open_role, _, _, day = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        await _act(owner, "leisure")
        cover = await _act(owner, "choose_cover")
        ledger = HobbyLedger(*studio.identity, create=False)
        journal = ledger.visit(day[0], choice="journal")
        with _locked_book(ledger, monkeypatch):
            failed = await _act(owner, "reserve")
        assert failed["result"] == "unavailable" and failed["work"]["kind"] == "journal"
        assert studio.work.id == journal.id and failed["revision"] != cover["revision"]
        assert (await _act(owner, "reserve", revision=cover["revision"]))["result"] == "stale"
        assert ledger.read_agenda().naming_day is None
    finally:
        await owner.aclose()


async def test_a_pending_naming_edit_cannot_restore_a_disabled_desk(pages, monkeypatch):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        await _act(owner, "leisure")
        await _act(owner, "choose_cover")
        ledger = HobbyLedger(*studio.identity, create=False)
        with _waiting_writer(ledger, monkeypatch) as waiting:
            attempt = asyncio.create_task(_act(owner, "reserve"))
            await asyncio.wait_for(waiting.wait(), 2)
            studio.creation_changed(False)
        failed = await attempt
        assert failed["result"] == "unavailable" and failed["work"] is None
        assert not failed["can_reserve"] and not failed["choices"]
        assert studio.disabled and studio.work is None and ledger.read_agenda().naming_day is None
    finally:
        await owner.aclose()
