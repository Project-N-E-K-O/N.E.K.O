"""Rest is settled at the first visit, including a pick from the leisure page."""

from datetime import datetime, time, timedelta
from unittest.mock import Mock

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import work_music
from tests.unit.test_installed_stage import work_clock  # noqa: F401
from tests.unit.test_life_journey import _action
from tests.unit.test_life_journey import window  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("pick,expired", [(None, True), ("cover", True), ("journal", True), ("cover", False)])
async def test_first_rest_recovery_is_independent_of_picking_in_leisure(window, work_clock, monkeypatch, pick, expired):
    async with window() as (owner, studio):
        for seconds in (2700, 2700, 2619):
            await _action(owner, "choose_cover")
            assert (await _action(owner, "work"))["working"]
            work_clock.seconds += seconds
            await _action(owner, "leisure")
        draft = studio.work
        book = HobbyLedger(*studio.identity, create=False)
        # Start the first break just before midnight, so tomorrow alone does not prove expiry.
        tomorrow = work_clock.day + timedelta(days=1)
        work_clock.seconds += datetime.combine(tomorrow, time(23, 59)).timestamp() - studio.wall_time()
        work_clock.day = tomorrow
        assert (await _action(owner, "work"))["activity"]["state"] == "resting"
        await _action(owner, "leisure")
        rest, _, _ = book.read_life()
        assert rest.rest_round == 0 and rest.energy == pytest.approx(34.9)
        assert rest.rest_until > studio.wall_time() + 120
        work_clock.seconds += rest.rest_until - studio.wall_time() + 1 if expired else 120
        work_clock.day += timedelta(days=1)

    async with window() as (owner, studio):
        expected = rest.energy + 24 + (24 if expired else 0)
        if pick:
            assert (await _action(owner, "leisure"))["mode"] == "leisure"
            with monkeypatch.context() as local:
                capture = Mock(return_value=None)
                local.setattr(work_music, "capture", capture)
                choice = await _action(owner, "choose_" + pick)
                assert choice["result"] == "ok" and choice["mode"] == "leisure" and not choice["working"]
                capture.assert_not_called()
            assert book.read_life()[0].energy == pytest.approx(expected)
        for _ in range(2):
            assert (await _action(owner, "work"))["working"]
            assert studio.work.kind == (pick or "cover")
            await _action(owner, "leisure")
            state, _, _ = book.read_life()
            assert state.energy == pytest.approx(expected) and state.rest_until is None
            assert state.cover_seconds == 8019 and state.journal_seconds == 0
            assert book.read(draft.id).seconds == draft.seconds
