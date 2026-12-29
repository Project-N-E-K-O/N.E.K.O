"""A shelf review belongs to the decision at click time, not to a 90-second save."""

import asyncio
import json
from datetime import timedelta

import pytest

from main_logic.hobby_ledger import WORK_SECONDS, HobbyLedger
from main_logic.role_runtime import install_life, install_work, issues, life_surface, resources
from tests.support.loop_waits import wait_until
from tests.unit.test_dedicated_judgment import dedicated as dedicated
from tests.unit.test_installed_life import _locked_book
from tests.unit.test_installed_stage import work_clock as work_clock
from tests.unit.test_installed_work import _say
from tests.unit.test_life_journey import _action, _frames, _reserve_pair, _send_text, window as window
from tests.unit.test_role_supervisor import collect

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def _save(owner, studio, clock, *, remaining=90):
    # Observe the unsolicited frame. A sync here could hide a stale panel.
    count = len(_frames(owner))
    clock.seconds += remaining
    studio._timer._run()
    await studio.settle()
    await wait_until(lambda: len(_frames(owner)) > count)
    return _frames(owner)[-1]["plan"]


async def _ready(owner):
    await collect(owner.component("reviews"))
    await wait_until(lambda: _frames(owner)[-1]["plan"]["status"] == "ready")
    return _frames(owner)[-1]["plan"]


def _hold_response(client):
    started, release = asyncio.Event(), asyncio.Event()
    answer = client.ainvoke.side_effect

    async def respond(messages):
        started.set()
        await release.wait()
        return await answer(messages)

    client.ainvoke.side_effect = respond
    return started, release


async def test_busy_shelf_offers_a_manual_retry_without_starting_it_on_refresh(
    window, work_clock, dedicated, monkeypatch,
):
    factory, client = dedicated
    pool = resources.InferenceBudget(max_concurrent=1)
    monkeypatch.setattr(resources, "inference_budget", pool)
    async with window() as (owner, studio):
        await _reserve_pair(owner, studio, work_clock)
        await _action(owner, "work")
        initial = (await _action(owner, "compare"))["plan"]
        assert initial["status"] == "available" and initial["journal_needed_s"] == 600
        host = owner.component("reviews")
        with pool.attempt("peer", "game") as occupied:
            assert occupied
            assert (await _action(owner, "review"))["plan"]["status"] == "pending"
            await collect(host)
            await wait_until(lambda: _frames(owner)[-1]["plan"]["status"] != "pending")
            retry = _frames(owner)[-1]
            assert "op" not in retry and pool.snapshot()["deliberation"]["busy"] == 1
        # Only "available" shows the shelf's fee-labelled review button.
        assert retry["plan"] == initial
        assert (await _action(owner, "sync"))["plan"] == initial
        latest = await _save(owner, studio, work_clock)
        assert latest == {**initial, "journal_needed_s": 510}
        assert (await _action(owner, "compare"))["plan"] == latest
        await collect(host)
        factory.assert_not_called()
        client.ainvoke.assert_not_called()
        assert pool.snapshot()["deliberation"]["attempts"] == 0

        started, release = _hold_response(client)
        first = len(_frames(owner))
        try:
            pending = (await _action(owner, "review"))["plan"]
            assert pending == {**latest, "status": "pending"}
            await wait_until(started.is_set)
            review = host.active("life_plan")
            expiry = review.timer
            assert (await _action(owner, "review"))["plan"] == pending
            # Retiring the busy review must not briefly expose a second button.
            assert all(frame["plan"] == pending for frame in _frames(owner)[first:])
        finally:
            release.set()
        ready = await _ready(owner)
        assert all(frame["plan"] in (pending, ready) for frame in _frames(owner)[first:])
        assert ready["journal_needed_s"] == 510 and ready["advice"]["suggestion"] == "Wait"
        _, request = client.ainvoke.await_args.args[0]
        assert json.loads(request.content)["facts"]["story_to_next_stage_s"] == "510"
        monkeypatch.setattr(issues, "monotonic", lambda: review.issue._start + 119.99)
        assert (await _action(owner, "review"))["plan"] == ready
        assert host.active("life_plan") is review and review.timer is expiry and not expiry.cancelled()
        factory.assert_awaited_once()
        client.ainvoke.assert_awaited_once()
        counts = pool.snapshot()["deliberation"]
        assert counts["busy"] == counts["attempts"] == counts["usage_reports"] == 1
        owner.manager.session.stream_text.assert_not_awaited()


@pytest.mark.parametrize("state", ["pending", "ready", "unconfigured"])
async def test_ordinary_save_updates_the_panel_without_restarting_or_extending_advice(
    window, work_clock, dedicated, monkeypatch, state,
):
    factory, client = dedicated
    if state == "unconfigured":
        monkeypatch.delenv("NEKO_DELIBERATION_MODEL")
    started, release = _hold_response(client)
    async with window() as (owner, studio):
        _, story = await _reserve_pair(owner, studio, work_clock)
        assert (await _action(owner, "work"))["working"]
        initial = (await _action(owner, "compare"))["plan"]
        assert initial["journal_needed_s"] == 600
        factory.assert_not_called()
        # Ask one second before the save in the pending case. The provider
        # need not outlive its own timeout to overlap an ordinary checkpoint.
        remaining = 1 if state == "pending" else 90
        work_clock.seconds += 90 - remaining
        requested = (await _action(owner, "review"))["plan"]
        if state == "unconfigured":
            assert initial["status"] == "local" and requested == initial
            assert await _save(owner, studio, work_clock) == {**initial, "journal_needed_s": 510}
            factory.assert_not_called()
            client.ainvoke.assert_not_called()
            assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 0
            return

        assert requested["status"] == "pending"
        await wait_until(started.is_set)
        review = owner.component("reviews").active("life_plan")
        expiry = review.timer
        try:
            if state == "ready":
                release.set()
                await _ready(owner)
            monkeypatch.setattr(issues, "monotonic", lambda: review.issue._start + remaining)
            saved = await _save(owner, studio, work_clock, remaining=remaining)
            assert HobbyLedger(*studio.identity, create=False).read(story.id).seconds == 390
            assert saved["status"] == state and saved["journal_needed_s"] == 510
            assert saved["next"] == initial["next"]
            assert (await _action(owner, "review"))["plan"] == saved
        finally:
            release.set()
        ready = await _ready(owner)
        assert ready["journal_needed_s"] == 510 and ready["advice"]["suggestion"] == "Wait"
        _, request = client.ainvoke.await_args.args[0]
        assert json.loads(request.content)["facts"]["story_to_next_stage_s"] == "600"

        # A second click just before expiry must not buy another two minutes.
        monkeypatch.setattr(issues, "monotonic", lambda: review.issue._start + 119.99)
        for op in ("sync", "review"):
            frame = await _action(owner, op)
            assert frame["result"] == "ok" and frame["plan"] == ready
        assert not expiry.cancelled()
        monkeypatch.setattr(issues, "monotonic", lambda: review.issue._start + 120)
        expiry._run()
        await wait_until(lambda: _frames(owner)[-1]["plan"]["status"] == "available")
        assert _frames(owner)[-1]["plan"] == {**initial, "journal_needed_s": 510}
        factory.assert_awaited_once()
        client.ainvoke.assert_awaited_once()
        counts = resources.inference_budget.snapshot()["deliberation"]
        assert counts["attempts"] == counts["usage_reports"] == 1
        owner.manager.session.stream_text.assert_not_awaited()


@pytest.mark.parametrize("change", ["stage", "priority", "postpone", "choose_cover"])
async def test_changed_decision_withdraws_visible_advice_without_a_second_call(window, work_clock, dedicated, change):
    async with window() as (owner, studio):
        await _reserve_pair(owner, studio, work_clock)
        if change == "priority":
            # Two days left. The story is closer until cover work overtakes it.
            await _action(owner, "postpone")
            await _action(owner, "choose_cover")
        if change in ("stage", "priority"):
            await _action(owner, "work")
            work_clock.seconds += 510 if change == "stage" else 120
            await _action(owner, "leisure")
            await _action(owner, "work")
        assert (await _action(owner, "compare"))["plan"]["status"] == "available"
        assert (await _action(owner, "review"))["plan"]["status"] == "pending"
        before = await _ready(owner)
        if change in ("stage", "priority"):
            after = await _save(owner, studio, work_clock)
            if change == "stage":
                assert (before["journal_needed_s"], after["journal_needed_s"]) == (90, 900)
                assert studio.work.stage == 2 and after["next"] == before["next"]
            else:
                assert (before["next"], after["next"]) == ("journal", "cover_layout")
                assert studio.work.stage == 1
        else:
            frame = await _action(owner, change)
            assert frame["result"] == "ok"
            after = frame["plan"]
        assert after["status"] == "available" and "advice" not in after
        assert (await _action(owner, "sync"))["plan"] == after
        dedicated[1].ainvoke.assert_awaited_once()
        owner.manager.session.stream_text.assert_not_awaited()


async def test_entering_work_does_not_withdraw_the_same_draft_while_the_visit_commits(window, work_clock, dedicated):
    async with window() as (owner, studio):
        await _reserve_pair(owner, studio, work_clock)
        await _action(owner, "compare")
        await _action(owner, "review")
        ready = await _ready(owner)
        await _send_text(owner, "一起工作吧")
        await wait_until(lambda: _frames(owner)[-1]["working"])
        assert _frames(owner)[-1]["plan"] == ready
        dedicated[1].ainvoke.assert_awaited_once()


@pytest.mark.parametrize("op", ["sync", "show_work", "work", "leisure", "disable"])
async def test_controller_recovers_the_last_save_after_exhausting_retries(window, work_clock, monkeypatch, op):
    async with window() as (owner, studio):
        await _action(owner, "work")
        ledger = HobbyLedger(*studio.identity, create=False)
        draft = studio.work.id
        with _locked_book(ledger, monkeypatch):
            work_clock.seconds += 60
            await _action(owner, "leisure")
            assert not studio.working and studio._timer is None
            retry = studio._retry
            assert retry is not None
            assert (await _action(owner, "sync"))["result"] == "unavailable"
            assert studio._retry is retry and not retry.cancelled()
            for _ in install_life._BUSY_RETRIES:
                studio._retry._run()
                await studio.wait_active_save()
            assert studio._retry is studio._worker is None and studio.pending_seconds() == 60
            assert ledger.read(draft).seconds == 0

        # Only a current controller request can restart the idle queue.
        assert (await _action(owner, "work", revision="old"))["result"] == "stale"
        assert studio.pending_seconds() == 60 and studio._worker is None
        response = await _action(owner, op)
        assert response["result"] == "ok"
        assert not studio.writing and studio.pending_seconds() == 0
        assert (await _action(owner, "sync"))["result"] == "ok"
        assert ledger.read(draft).seconds == 60
        assert len(_frames(owner, "chat_blocks")) == int(op == "show_work")
        owner.manager.session.stream_text.assert_not_awaited()


@pytest.mark.parametrize("seconds", [120, WORK_SECONDS])
@pytest.mark.parametrize("op", ["leisure", "disable", "sync"])
async def test_stop_precedes_a_stalled_visit(window, work_clock, monkeypatch, seconds, op):
    async with window() as (owner, studio):
        ledger = HobbyLedger(*studio.identity)
        original = ledger.visit(work_clock.day - timedelta(days=1), choice="cover")
        original = ledger.advance(original.id, seconds=seconds, event_id="yesterday")
        assert (await _action(owner, "sync"))["work"]["title"] == original.title
        with _locked_book(ledger, monkeypatch):
            await _action(owner, "work")
            for _ in install_life._BUSY_RETRIES:
                studio._retry._run()
                await studio.wait_active_save()
            assert studio.writing and studio._retry is studio._worker is None

        assert (await _action(owner, "leisure", revision="old"))["result"] == "stale"
        assert studio.desk.mode == "work" and studio._worker is None
        if op == "sync":
            _say(owner, "/neko leisure")
        reply = await _action(owner, op)
        await studio.wait_active_save()
        assert reply["result"] == "ok" and not studio.writing
        assert not studio.working and studio._timer is None
        if op == "disable":
            assert not reply["creation_enabled"] and reply["work"] is None
        else:
            assert reply["mode"] == "leisure" and reply["work"]["title"] == original.title
        work_clock.seconds += 60
        owner.manager.session.stream_text.assert_not_awaited()
    assert ledger.read() == original and len(ledger.shelf()) == 1


@pytest.mark.parametrize("case", ["leisure", "sync", "depart", "disable"])
async def test_withdrawn_visit_restores_the_original_after_the_reply_timeout(
    window, work_clock, monkeypatch, case,
):
    async with window() as (owner, studio):
        cover, journal = await _reserve_pair(owner, studio, work_clock)
        ledger = HobbyLedger(*studio.identity, create=False)
        original = _frames(owner)[-1]
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", (60,))
        with _locked_book(ledger, monkeypatch):
            assert (await _action(owner, "work"))["result"] == "unavailable"
            assert studio._retry is not None and studio.work is None

        entered, release = asyncio.Event(), asyncio.Event()
        perform = studio._perform
        calls = []

        async def hold_visit(change):
            calls.append(change.command)
            if change.command == "visit":
                entered.set()
                await release.wait()
            await perform(change)

        monkeypatch.setattr(studio, "_perform", hold_visit)
        studio._retry._run()
        writer = studio._worker
        try:
            await wait_until(entered.is_set)
            if case == "sync":
                _say(owner, "/neko leisure")
            reply = await asyncio.wait_for(_action(owner, "sync" if case == "sync" else "leisure"), 2)
            assert reply["result"] == "unavailable" and reply["mode"] == "leisure"
            assert not writer.done() and not studio.working
            count = len(_frames(owner))
            if case == "depart":
                owner.component("life_surface").depart(owner.manager.websocket)
            elif case == "disable":
                studio.creation_changed(False)
        finally:
            release.set()
            await writer

        # No new click or sync. The page must recover from the save notification alone.
        if case in ("leisure", "sync"):
            await wait_until(lambda: _frames(owner)[-1]["work"] is not None)
            frame, = _frames(owner)[count:]
            assert "op" not in frame and frame["work"]["title"] == journal.title
            assert frame["reserved_title"] == cover.title and frame["reserved_for"] == original["reserved_for"]
            assert calls == ["visit", "refresh"]
        else:
            assert calls == ["visit"] and studio.work is None
        assert not studio.working and studio._timer is None and studio.pending_seconds() == 0
        assert ledger.read(cover.id).seconds == 120 and ledger.read(journal.id).seconds == 300
        assert ledger.read_agenda().naming_cover.id == cover.id
        owner.manager.session.stream_text.assert_not_awaited()


async def test_only_an_explicit_work_click_renews_a_stalled_opening(window, monkeypatch):
    async with window() as (owner, studio):
        ledger = HobbyLedger(*studio.identity)
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", ())
        with _locked_book(ledger, monkeypatch):
            await _action(owner, "work")
        assert (await _action(owner, "show_work"))["result"] == "unavailable"
        assert studio._worker is None and not studio.working and ledger.read() is None
        assert (await _action(owner, "work"))["result"] == "ok"
        assert studio.working and len(ledger.shelf()) == 1


@pytest.mark.parametrize("op", ["leisure", "disable", "disable_after_lock"])
async def test_stop_with_a_visit_behind_earned_time(window, work_clock, monkeypatch, op):
    async with window() as (owner, studio):
        await _action(owner, "work")
        ledger = HobbyLedger(*studio.identity, create=False)
        draft = studio.work.id
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", ())
        with _locked_book(ledger, monkeypatch):
            work_clock.seconds += 60
            _say(owner, "/neko leisure")
            _say(owner, "/neko work")
            await studio.wait_active_save()
            assert studio.pending_seconds() == 60 and ledger.read(draft).seconds == 0
            if op == "disable_after_lock":
                op = "disable"
                assert (await _action(owner, op))["result"] == "unavailable"
                assert studio.pending_seconds() == 60
        assert (await _action(owner, op))["result"] == "ok"
        assert not studio.working and not studio.writing
        assert ledger.read(draft).seconds == 60 and len(ledger.shelf()) == 1


@pytest.mark.parametrize("request_kind", ["choice", "preference", "again", "cancel", "idle"])
async def test_chat_during_recovery_only_retries_live_writes(window, work_clock, monkeypatch, request_kind):
    async with window() as (owner, studio):
        await _action(owner, "work")
        ledger = HobbyLedger(*studio.identity, create=False)
        draft = studio.work.id
        opening = request_kind in ("again", "cancel", "idle")
        if opening:
            await _action(owner, "leisure")
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", (60,))
        with _locked_book(ledger, monkeypatch):
            work_clock.seconds += 60
            await _action(owner, "work" if opening else "leisure")
            studio._retry._run()
            await studio.wait_active_save()
            assert studio.writing and studio._retry is studio._worker is None
            studio.resume_stalled_save()
            if request_kind == "choice":
                _say(owner, "/neko journal")
            elif request_kind == "preference":
                _say(owner, "/neko prefer palette orange")
            elif request_kind != "idle":
                _say(owner, "/neko work")
                if request_kind == "cancel":
                    _say(owner, "/neko leisure")
            await studio.wait_active_save()
            if request_kind in ("idle", "cancel"):
                assert studio._retry is None and not studio.working
                return
            assert studio._retry is not None

        studio._retry._run()
        await studio.wait_active_save()
        assert not studio.writing and studio.working == opening
        assert ledger.read(draft).seconds == (0 if opening else 60)
        assert ledger.read().kind == ("journal" if request_kind == "choice" else "cover")
        if request_kind == "preference":
            assert ledger.preferences()["palette"] == "orange"


@pytest.mark.parametrize("case", ["resume", "last_retry", "new_save"])
async def test_recovery_applies_only_to_the_saves_already_queued(window, work_clock, monkeypatch, case):
    async with window() as (owner, studio):
        await _action(owner, "work")
        ledger = HobbyLedger(*studio.identity, create=False)
        draft = studio.work.id
        # Manually advance the one scheduled retry so the last ordinary
        # attempt and a controller recovery can be tested independently.
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", (60,))
        with _locked_book(ledger, monkeypatch):
            work_clock.seconds += 30
            studio._checkpoint()
            if case != "new_save":
                work_clock.seconds += 15
                studio.desk.select("leisure")
            await studio.wait_active_save()
            assert studio._retry is not None
            if case != "last_retry":
                studio._retry._run()
                await studio.wait_active_save()
                assert studio._retry is None

        # The first slice commits. Only the second one is still busy.
        advance = HobbyLedger.advance_interval
        attempts = []

        def busy_second(book, work_id, **kwargs):
            attempts.append(kwargs["previous_seconds"])
            if kwargs["previous_seconds"] == 30:
                raise install_life.LedgerBusy()
            return advance(book, work_id, **kwargs)

        with monkeypatch.context() as blocked:
            blocked.setattr(HobbyLedger, "advance_interval", busy_second)
            if case == "resume":
                assert (await _action(owner, "sync"))["result"] == "unavailable"
            elif case == "last_retry":
                studio._retry._run()
            else:
                studio.resume_stalled_save()
                work_clock.seconds += 15
                studio.desk.select("leisure")
            await studio.wait_active_save()
            assert attempts == [0, 30]
            assert ledger.read(draft).seconds == 30 and studio.pending_seconds() == 15

        if case == "resume":
            assert studio._retry is None
            assert (await _action(owner, "sync"))["result"] == "ok"
        else:
            assert studio._retry is not None
            studio._retry._run()
            await studio.wait_active_save()
        assert ledger.read(draft).seconds == 45 and not studio.writing


@pytest.mark.parametrize("arrival", ["leave_work", "still_busy", "busy_again", "refresh"])
async def test_new_credit_behind_a_blocked_recovery(window, work_clock, monkeypatch, arrival):
    async with window() as (owner, studio):
        await _action(owner, "work")
        ledger = HobbyLedger(*studio.identity, create=False)
        draft = studio.work.id
        monkeypatch.setattr(install_life, "_BUSY_RETRIES", (60, 60))
        with _locked_book(ledger, monkeypatch):
            for seconds in (30, 15):
                work_clock.seconds += seconds
                studio._checkpoint()
            await studio.wait_active_save()
            for _ in install_life._BUSY_RETRIES:
                studio._retry._run()
                await studio.wait_active_save()
        assert studio._retry is None and studio.pending_seconds() == 45

        # Pause the second old slice before it encounters the lock again.
        entered, release = asyncio.Event(), asyncio.Event()
        perform = studio._perform

        async def hold_second(change) -> None:
            if change.credit_for and change.credit_for[2] == 30:
                entered.set()
                await release.wait()
            if arrival == "busy_again" and change.credit_for and change.credit_for[2] == 45:
                with _locked_book(ledger, monkeypatch):
                    await perform(change)
            else:
                await perform(change)

        monkeypatch.setattr(studio, "_perform", hold_second)
        sync = asyncio.create_task(_action(owner, "sync"))
        try:
            await wait_until(entered.is_set)
            assert ledger.read(draft).seconds == 30
            with _locked_book(ledger, monkeypatch):
                if arrival == "refresh":
                    studio.request_refresh()
                else:
                    work_clock.seconds += 10
                    studio.desk.select("leisure")
                release.set()
                assert (await sync)["result"] == "unavailable"
                await studio.wait_active_save()
                assert ledger.read(draft).seconds == 30
                if arrival == "refresh":
                    assert studio.pending_seconds() == 15
                    assert studio._retry is None
                else:
                    assert studio._retry is not None and studio.pending_seconds() == 25
                if arrival == "still_busy":
                    for _ in install_life._BUSY_RETRIES:
                        studio._retry._run()
                        await studio.wait_active_save()
                    assert studio._retry is None and ledger.read(draft).seconds == 30
        finally:
            release.set()
            await sync

        if arrival == "leave_work":
            # The last ten seconds must reach disk without another user action.
            studio._retry._run()
            await studio.wait_active_save()
        else:
            if arrival == "busy_again":
                # The old slice succeeds before the new slice hits a second
                # lock. Do not grant a second retry sequence at that boundary.
                for _ in install_life._BUSY_RETRIES:
                    studio._retry._run()
                    await studio.wait_active_save()
                assert studio._retry is None and ledger.read(draft).seconds == 45
                monkeypatch.setattr(studio, "_perform", perform)
            assert (await _action(owner, "sync"))["result"] == "ok"
        assert not studio.writing and studio.pending_seconds() == 0
        assert ledger.read(draft).seconds == (45 if arrival == "refresh" else 55)


async def test_expiry_reaches_the_page_even_when_it_starts_a_slow_reread(
    window, work_clock, dedicated, monkeypatch,
):
    async with window() as (owner, studio):
        await _reserve_pair(owner, studio, work_clock)
        await _action(owner, "compare")
        await _action(owner, "review")
        await _ready(owner)
        page = owner.component("life_surface").page
        await wait_until(lambda: page.worker is None)
        review = owner.component("reviews").active("life_plan")
        count = len(_frames(owner))
        entered, release = asyncio.Event(), asyncio.Event()
        perform = studio._perform

        async def hold_read(change):
            assert change.command == "refresh"
            entered.set()
            await release.wait()
            await perform(change)

        # Model a missed snapshot update. The page still shows its last
        # delivered advice when expiry is the first event able to start a read.
        studio._clear("pending")
        page.restore_pending = True
        monkeypatch.setattr(studio, "_perform", hold_read)
        monkeypatch.setattr(issues, "monotonic", lambda: review.issue._start + 120)
        try:
            review.timer._run()
            await wait_until(entered.is_set)
            await wait_until(lambda: len(_frames(owner)) > count, timeout=1)
            frame, = _frames(owner)[count:]
            assert studio.writing and frame["plan"] is None and "op" not in frame
        finally:
            release.set()
            await studio.wait_active_save()

        await wait_until(lambda: _frames(owner)[-1]["work"] is not None)
        assert _frames(owner)[-1]["plan"]["status"] == "available"
        dedicated[1].ainvoke.assert_awaited_once()


@pytest.mark.parametrize("boundary", ["current", "disabled", "handoff"])
async def test_expiry_while_a_save_stays_queued_only_clears_the_current_view(
    window, work_clock, dedicated, monkeypatch, boundary,
):
    async with window() as (owner, studio):
        await _reserve_pair(owner, studio, work_clock)
        await _action(owner, "work")
        await _action(owner, "compare")
        await _action(owner, "review")
        await _ready(owner)
        review = owner.component("reviews").active("life_plan")
        shown = _frames(owner)[-1]
        attempts = []

        def busy(*args, **kwargs):
            attempts.append(kwargs["event_id"])
            raise install_life.LedgerBusy()

        with monkeypatch.context() as blocked:
            # Exhaust retries without real sleeps. No save or further user
            # action should be necessary to withdraw an expired suggestion.
            blocked.setattr(HobbyLedger, "advance_interval", busy)
            work_clock.seconds += 90
            studio._timer._run()
            await asyncio.shield(studio._worker)
            for _ in install_life._BUSY_RETRIES:
                studio._retry._run()
                await asyncio.shield(studio._worker)
            assert studio._retry is None and studio.writing and studio.pending_seconds() == 90
            if boundary == "current":
                for op in ("sync", "show_work"):
                    blocked_click = await _action(owner, op)
                    assert blocked_click["result"] == "unavailable"
                    assert blocked_click["plan"] == shown["plan"] and blocked_click["work"] == shown["work"]
                # One try per explicit request, without a fresh retry sequence.
                assert len(attempts) == 1 + len(install_life._BUSY_RETRIES) + 2
                assert studio._retry is None and not _frames(owner, "chat_blocks")
            assert len(set(attempts)) == 1
            writes = len(attempts)
            count = len(_frames(owner))
            blocked.setattr(issues, "monotonic", lambda: review.issue._start + 120)
            review.timer._run()
            if boundary == "handoff":
                owner.manager.websocket._neko_action_scope = "replacement"
            elif boundary == "disabled":
                blocked.setenv("NEKO_HOBBIES", "0")
            await owner.component("life_surface").page.worker
            assert len(attempts) == writes
            if boundary == "handoff":
                assert len(_frames(owner)) == count
            elif boundary == "disabled":
                hidden, = _frames(owner)[count:]
                assert not hidden["creation_enabled"]
                assert hidden["plan"] is hidden["work"] is hidden["reserved_for"] is None
            else:
                withdrawn, = _frames(owner)[count:]
                assert withdrawn["plan"] is None
                assert withdrawn["work"] == shown["work"] and withdrawn["working"]
                assert withdrawn["reserved_title"] == shown["reserved_title"]
                assert withdrawn["reserved_for"] == shown["reserved_for"]
                assert withdrawn["revision"] == shown["revision"] and withdrawn["can_compare"]
                assert not withdrawn["discover"] and "op" not in withdrawn
        await studio.settle()
        assert studio.work.seconds == 390
        if boundary == "current":
            await wait_until(lambda: _frames(owner)[-1]["plan"] is not None)
            assert _frames(owner)[-1]["plan"]["status"] == "available"
            assert _frames(owner)[-1]["plan"]["journal_needed_s"] == 510
        dedicated[1].ainvoke.assert_awaited_once()


@pytest.mark.parametrize("case", [
    "progress", "stage", "timeout", "mixed", "handoff", "expired", "reordered", "first_review",
])
async def test_controller_click_during_a_save(window, work_clock, dedicated, monkeypatch, case):
    async with window() as (owner, studio):
        await _reserve_pair(owner, studio, work_clock)
        if case == "reordered":
            await _action(owner, "postpone")
            await _action(owner, "choose_cover")
        await _action(owner, "work")
        if case in ("stage", "reordered"):
            work_clock.seconds += 510 if case == "stage" else 120
            await _action(owner, "leisure")
            await _action(owner, "work")
        await _action(owner, "compare")
        if case == "expired":
            await _action(owner, "review")
            await _ready(owner)
            review = owner.component("reviews").active("life_plan")
        seen = _frames(owner)[-1]
        entered, release = asyncio.Event(), asyncio.Event()
        selected = install_work.selected

        async def delayed(feature):
            entered.set()
            await release.wait()
            return await selected(feature)

        monkeypatch.setattr(install_work, "selected", delayed)
        work_clock.seconds += 90
        studio._timer._run()
        await wait_until(entered.is_set)
        writer = studio._worker
        if case == "mixed":
            studio.request_refresh()
        manager = owner.manager
        op = "review" if case in ("expired", "reordered", "timeout", "first_review") else "show_work"
        if case == "first_review":
            start = issues.monotonic() - 0.1
            monkeypatch.setattr(issues, "monotonic", lambda: start)
        before = len(_frames(owner))
        click = asyncio.create_task(life_surface.handle(manager, manager.websocket, {
            "action": "life_surface", "op": op, "revision": seen["revision"],
        }))
        try:
            await asyncio.sleep(0)  # The request is now waiting for the current save.
            if case in ("timeout", "mixed"):
                await wait_until(click.done, timeout=1)
                assert not writer.done()
            elif case == "handoff":
                manager.websocket._neko_action_scope = "replacement"
            elif case == "expired":
                monkeypatch.setattr(issues, "monotonic", lambda: review.issue._start + 120)
                review.timer._run()
            elif case == "first_review":
                monkeypatch.setattr(issues, "monotonic", lambda: start + 0.1)
        finally:
            release.set()
            await asyncio.gather(click, writer)

        responses = [f for f in _frames(owner)[before:] if f.get("op") == op]
        if case == "handoff":
            assert not responses
        else:
            response, = responses
            if case == "progress":
                assert response["result"] == "ok" and response["plan"]["journal_needed_s"] == 510
            elif case == "first_review":
                assert response["result"] == "ok" and response["plan"]["status"] == "pending"
                assert (await _ready(owner))["journal_needed_s"] == 510
                assert owner.component("reviews").active("life_plan").issue._start == start
            elif case in ("timeout", "mixed"):
                assert response["result"] == "unavailable"
                assert (response["work"] == seen["work"]) == (case == "timeout")
            else:
                assert response["result"] == "stale"
        assert len(_frames(owner, "chat_blocks")) == int(case == "progress")
        await collect(owner.component("reviews"))
        assert dedicated[1].ainvoke.await_count == int(case in ("expired", "first_review"))
        assert not studio.writing and studio.pending_seconds() == 0


@pytest.mark.parametrize("push_first", [False, True], ids=["before-push", "after-push"])
@pytest.mark.parametrize("story_seconds", [210, 300], ids=["priority-changes", "same-priority"])
async def test_review_button_tracks_the_displayed_priority_across_a_committed_save(
    window, work_clock, dedicated, monkeypatch, push_first, story_seconds,
):
    async with window() as (owner, studio):
        await _action(owner, "work")
        work_clock.seconds += 180
        await _action(owner, "choose_journal")
        work_clock.seconds += story_seconds
        await _action(owner, "choose_cover")
        await _action(owner, "reserve")
        booked = await _action(owner, "postpone")
        shown = await _action(owner, "compare")
        assert shown["revision"] == booked["revision"]
        assert shown["plan"]["next"] == "journal" and shown["plan"]["status"] == "available"
        assert shown["plan"]["cover_needed_s"] == 720
        assert shown["plan"]["journal_needed_s"] == 900 - story_seconds

        # The ledger has committed but the previous button may still be on
        # screen, or its click in transit after the new frame was sent.
        page = owner.component("life_surface").page
        await wait_until(lambda: page.worker is None)
        release = asyncio.Event()
        push = page._push

        async def delayed_push():
            await release.wait()
            await push()

        monkeypatch.setattr(page, "_push", delayed_push)
        try:
            work_clock.seconds += 90
            studio._timer._run()
            await studio.settle()
            assert not studio.writing and studio.work.stage == 1 and studio.work.seconds == 270
            if push_first:
                release.set()
                await page.worker
                assert _frames(owner)[-1]["plan"]["cover_needed_s"] == 630
            else:
                assert _frames(owner)[-1] == shown
            response = await _action(owner, "review", revision=shown["revision"])
        finally:
            release.set()

        await collect(owner.component("reviews"))
        if story_seconds == 210:
            dedicated[0].assert_not_called()
            dedicated[1].ainvoke.assert_not_called()
            assert response["result"] == "stale" and response["revision"] != shown["revision"]
            assert response["plan"]["next"] == "cover_layout" and response["plan"]["status"] == "available"
            response = await _action(owner, "review", revision=response["revision"])
        else:
            assert response["revision"] == shown["revision"] and response["plan"]["next"] == "journal"
        assert response["result"] == "ok" and response["plan"]["status"] == "pending"
        assert (await _ready(owner))["cover_needed_s"] == 630
        dedicated[1].ainvoke.assert_awaited_once()
