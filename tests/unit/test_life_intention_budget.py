"""A desk refresh has no authority to open, credit or announce a draft."""

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import life_surface
from tests.unit.test_installed_stage import work_clock as work_clock
from tests.unit.test_life_journey import _action, _frames, window as window


@pytest.mark.unit
@pytest.mark.asyncio
async def test_idle_reads_and_repeat_save_reuse_the_published_studio_view(window, work_clock, monkeypatch):
    async with window() as (owner, studio):
        assert (await _action(owner, "work"))["working"]
        draft = studio.work
        page = owner.component("life_surface").page
        transactions = []
        original = HobbyLedger._db

        def counted(ledger, **options):
            transactions.append(options.get("write", False))
            return original(ledger, **options)

        monkeypatch.setattr(HobbyLedger, "_db", counted)
        sent = len(_frames(owner))

        async def save():
            timer = studio._timer
            assert timer is not None
            timer._run()
            timer.cancel()
            await studio.settle()
            if page.worker:
                await page.worker

        # The normal 90-second checkpoint already writes the interval and
        # reads the shelf and stage result. No separate activity transaction.
        work_clock.seconds += 90
        await save()
        assert studio.work.id == draft.id and studio.work.seconds == 90
        assert transactions.count(True) == 1
        assert transactions.count(False) <= 2
        transactions.clear()

        # Duplicate notifications and a save with no new work must not
        # count another interval or redisplay the same stage.
        for _ in range(3):
            life_surface.changed(studio)
            await page.worker
        await save()
        assert transactions == []
        assert len(_frames(owner)) == sent
        assert studio.work.seconds == 90
        owner.manager.session.stream_text.assert_not_awaited()
