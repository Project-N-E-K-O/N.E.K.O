"""The registered role desk drives local interests using only credited work and explicit choices."""

import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import install_stage
from main_logic.role_runtime.life_agenda import NamingEdit
from tests.unit.test_installed_life import _locked_book, _waiting_writer, desk  # noqa: F401
from tests.unit.test_installed_stage import ADOPT, answer_stage_offer
from tests.unit.test_installed_work import _say

pytestmark = pytest.mark.asyncio


async def _mode(studio, mode):
    assert studio.desk.select(mode)
    await studio.settle()


async def test_reading_and_offline_time_do_not_credit_the_original(desk):
    open_role, _, now, day = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity, create=False)
    try:
        assert not await studio.refresh() and not ledger.path.exists()
        await _mode(studio, "work")
        original = studio.work
        assert studio.settled_motivation()["work_id"] == original.id
        now[0] += 90
        studio._timer._run()
        await studio.settle()
        state, entry, _ = ledger.read_life()
        assert state.cover_seconds + state.journal_seconds == 90
        assert entry.autonomous and entry.work_id == original.id
        assert await studio.refresh()
        assert ledger.read_life()[0] == state
        now[0] += 15
    finally:
        await owner.aclose()
    day[0] += timedelta(days=3)
    now[0] += 3 * 86400
    returning, desk2 = open_role()
    try:
        assert await desk2.refresh()
        assert desk2.work.id == original.id and desk2.work.seconds == 105
        state = ledger.read_life()[0]
        assert state.cover_seconds + state.journal_seconds == 105
        assert not desk2.working and desk2.pending_seconds() == 0
        await _mode(desk2, "work")
        assert desk2.work.id == original.id
        assert ledger.read_life()[0].energy > state.energy
        assert not returning.input_revision
    finally:
        await returning.aclose()


async def test_rest_keeps_the_focus_timer_and_original_until_manual_selection(desk):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        # Actual credited intervals leave too little energy after one night.
        await _mode(studio, "work")
        for seconds in (2700, 2700, 2660):
            assert await studio.choose("cover", authorized=owner.current)
            now[0] += seconds
            studio._timer._run()
            await studio.settle()
        await _mode(studio, "leisure")
        original = studio.work
        day[0] += timedelta(days=1)
        now[0] += 86400
        _say(owner, "/neko focus")
        await studio.desk._pending
        await studio.settle()
        assert studio.settled_motivation()["decision"] == "rest"
        assert studio.desk.mode == "work" and studio.desk.timer.timer_in_use()
        assert not studio.working and not studio.session.active() and studio._timer is None
        # Retire the old clock, retaining exactly the same original and credit.
        resting = replace(original, selection=original.selection + 1)
        assert studio.work == resting
        ledger = HobbyLedger(*studio.identity, create=False)

        def stale_credit(event):
            assert ledger.advance_interval(
                original.id, selection=original.selection, previous_seconds=original.seconds,
                seconds=10, event_id=event, credit_day=day[0], life=True,
            ) == (None, 0)
            assert ledger.read() == resting

        stale_credit("during-rest")
        # The selected draft remains editable even before a passive refresh.
        install_stage.install(owner)
        _say(owner, ADOPT)
        assert await answer_stage_offer(owner) == "applied"
        assert studio.work.goal.pending and not studio.working
        now[0] += 120
        assert await studio.refresh() and studio.work == resting
        assert await studio.reconsider("encourage", authorized=owner.current)
        assert not studio.working and studio.pending_seconds() == 0
        assert await studio.choose("cover", authorized=owner.current)
        assert studio.working and studio.work == resting
        stale_credit("after-resume")
        now[0] += 7
        await _mode(studio, "leisure")
        assert studio.work.id == original.id and studio.work.seconds == 2667
    finally:
        await owner.aclose()


@pytest.mark.parametrize("promised", [False, True])
async def test_autonomous_change_keeps_a_return_path_and_respects_a_naming_date(desk, promised):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        for seconds in (2700, 60):
            studio.desk.observe("playful")
            await _mode(studio, "work")
            assert studio.work.kind == "cover"
            now[0] += seconds
            await _mode(studio, "leisure")
            assert await studio.reconsider("redirect", authorized=owner.current)
            day[0] += timedelta(days=1)
        draft = studio.work
        if promised:
            appointment = NamingEdit(draft.id, studio.settled_agenda().revision, day[0])
            assert await studio.update_agenda(appointment, authorized=owner.current)
        studio.desk.observe("restful")
        await _mode(studio, "work")
        view = studio.settled_motivation()
        if promised:
            assert studio.work.id == draft.id and not view["resumable"]
            assert studio.settled_agenda().naming_cover.id == draft.id
        else:
            assert view["decision"] == "shelve" and tuple(view["resumable"]) == ("cover",)
            assert studio.work.kind == "journal"
            now[0] += 12
            assert await studio.choose("cover", authorized=owner.current)
            assert studio.work.id == draft.id and studio.work.seconds == draft.seconds
            assert not studio.settled_motivation()["resumable"]
        assert not owner.input_revision and not owner.manager.send_status.await_count
    finally:
        await owner.aclose()


async def test_same_selection_feedback_is_once_only_and_reversible_across_reopens(desk):
    open_role, _, _, _ = desk
    a, first = open_role()
    b, second = open_role()
    c, unrelated = open_role("b")
    try:
        assert await first.choose("cover", authorized=a.current)
        assert await second.refresh()
        sent = await asyncio.gather(
            first.reconsider("encourage", authorized=a.current),
            second.reconsider("encourage", authorized=b.current),
        )
        ledger = HobbyLedger(*first.identity, create=False)
        assert sum(sent) == 1 and ledger.read_life()[0].cover_feedback == 1
        assert not unrelated.settled_motivation()
        assert await second.reconsider("redirect", authorized=b.current)
        assert not await first.reconsider(None, authorized=a.current)
        assert ledger.read_life()[0].cover_feedback == -1
        assert await first.reconsider(None, authorized=a.current)
        assert ledger.read_life()[0].cover_feedback == 0
        assert not await first.reconsider(None, authorized=a.current)
    finally:
        await asyncio.gather(a.aclose(), b.aclose(), c.aclose())


async def test_a_reopened_view_does_not_keep_last_months_mood_or_erase_feedback(desk):
    open_role, _, _, day = desk
    owner, studio = open_role()
    try:
        assert await studio.choose("journal", authorized=owner.current)
        assert await studio.reconsider("redirect", authorized=owner.current)
        assert studio.settled_motivation()["mood"] == "discouraged"
        ledger = HobbyLedger(*studio.identity, create=False)
        before = ledger.read_life()
    finally:
        await owner.aclose()
    day[0] += timedelta(days=31)
    owner, studio = open_role()
    try:
        assert await studio.refresh()
        view = studio.settled_motivation()
        assert view["mood"] == "steady" and view["feedback"] == "redirect"
        assert ledger.read_life() == before
        assert not studio.working and not studio.pending_seconds()
    finally:
        await owner.aclose()


async def test_failed_or_withdrawn_feedback_never_replays_or_switches_the_draft(desk, monkeypatch):
    open_role, _, _, _ = desk
    owner, studio = open_role()
    try:
        assert await studio.choose("journal", authorized=owner.current)
        original = studio.work
        ledger = HobbyLedger(*studio.identity, create=False)
        with _locked_book(ledger, monkeypatch):
            assert not await studio.reconsider("redirect", authorized=owner.current)
        assert studio.work == original and studio._retry is None
        allowed = True
        with _waiting_writer(ledger, monkeypatch) as waiting:
            task = asyncio.create_task(studio.reconsider("encourage", authorized=lambda: allowed))
            await asyncio.wait_for(waiting.wait(), 2)
            allowed = False
        assert not await task and studio.settled_motivation()["feedback"] is None
        assert await studio.refresh() and studio.work == original
        assert not studio.working and ledger.read_life()[0].journal_feedback == 0
    finally:
        await owner.aclose()
