"""Feedback travels through the same controller, studio queue and ledger as a draft."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import install_life
from tests.unit.test_installed_life import _locked_book, desk  # noqa: F401
from tests.unit.test_life_surface import _act, _frames, pages  # noqa: F401


async def _react(owner, frame, value, **kwargs):
    return await _act(owner, "feedback", revision=frame["revision"],
                      work_key=frame["work"]["key"], value=value, **kwargs)


@pytest.mark.parametrize("already_open", [False, True])
async def test_refused_direction_keeps_the_same_cover_available_for_feedback(pages, monkeypatch, already_open):
    open_role, _, now, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        await _act(owner, "work")
        await _act(owner, "choose_cover")
        now[0] += 2700
        await _act(owner, "leisure")
        cover = await _act(owner, "show_work")
        assert cover["work"]["complete"] and cover["work"]["feedback"] is None
        if already_open:
            await _act(owner, "opened", request_id=cover["request_id"])
        with _locked_book(HobbyLedger(*studio.identity, create=False), monkeypatch):
            refused = await _react(owner, cover, "encourage")
        assert refused["result"] == "unavailable" and refused["revision"] == cover["revision"]
        if not already_open:
            await _act(owner, "opened", request_id=cover["request_id"])
        assert studio._shown is not None
        assert (await _react(owner, cover, "encourage"))["result"] == "ok"
        assert studio._shown is None
    finally:
        await owner.aclose()


@pytest.mark.parametrize("kind", ["cover", "journal"])
async def test_current_work_has_one_reversible_choice_and_no_chat_side_effects(pages, kind):
    open_role, _, now, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        await _act(owner, "work")
        view = await _act(owner, "choose_" + kind)
        assert view["work"]["feedback"] is None
        assert view["activity"]["state"] == "creating"
        assert set(view["activity"]) == {"state", "mood", "next", "reason", "resumable"}
        assert studio.work.id not in repr(view) and studio.work.content not in repr(view)
        ledger = HobbyLedger(*studio.identity, create=False)
        original = studio.work.id
        # Two copies of the same frame cannot apply the same reaction twice.
        await asyncio.gather(_react(owner, view, "encourage"), _react(owner, view, "encourage"))
        votes = [f for f in _frames(owner.manager.websocket) if f.get("op") == "feedback"]
        assert [v["result"] for v in votes] == ["ok", "stale"]
        encouraged = votes[0]
        assert encouraged["work"]["feedback"] == "encourage"
        assert encouraged["revision"] != view["revision"]
        state, entry, _ = ledger.read_life()
        assert state.reaction(kind) == 1 and entry.work_id == original
        assert (await _react(owner, encouraged, "encourage"))["revision"] == encouraged["revision"]
        assert ledger.read_life()[1] == entry

        changed = await _react(owner, encouraged, "redirect")
        assert changed["work"]["feedback"] == "redirect"
        assert ledger.read_life()[0].reaction(kind) == -1
        cleared = await _react(owner, changed, "clear")
        assert cleared["work"]["feedback"] is None
        assert (await _react(owner, view, "redirect"))["result"] == "stale"
        assert ledger.read_life()[0].reaction(kind) == 0
        assert studio.work.id == original and studio.working

        now[0] += 2700
        finished = await _act(owner, "leisure")
        assert finished["work"]["complete"] and finished["discover"]
        assert finished["activity"]["state"] is finished["activity"]["next"] is None
        assert finished["activity"]["reason"] == "finished"
        assert (await _react(owner, finished, "encourage"))["result"] == "ok"
        assert sum(frame["discover"] for frame in _frames(owner.manager.websocket)) == 1
        assert owner.input_revision == 0
        owner.manager.render_chat_blocks.assert_not_awaited()
        owner.manager.send_status.assert_not_awaited()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("timer_first", [True, False], ids=["timer-save", "click-save"])
@pytest.mark.parametrize("seconds, result, recorded", [(90, "ok", "redirect"), (899, "ok", "redirect"), (900, "stale", None)])
async def test_feedback_during_a_save_rechecks_the_displayed_stage(pages, timer_first, seconds, result, recorded):
    open_role, _, now, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        shown = await _act(owner, "work")
        work_id = studio.work.id
        now[0] += seconds
        # Either the clock or the click itself queues the elapsed work first.
        if timer_first:
            studio._timer._run()
            assert studio.credit_only
        response = await _react(owner, shown, "redirect")
        assert response["result"] == result
        assert response["work"]["key"] == shown["work"]["key"]
        assert response["work"]["feedback"] == recorded
        book = HobbyLedger(*studio.identity, create=False)
        assert book.read().seconds == seconds
        _, entry, _ = book.read_life()
        assert (entry.work_id, entry.feedback) == (work_id, recorded)
        if result == "stale":
            assert response["revision"] != shown["revision"]
            assert (await _react(owner, response, "encourage"))["result"] == "ok"
            assert book.read_life()[1].feedback == "encourage"
    finally:
        await owner.aclose()


@pytest.mark.parametrize("seconds, result, feedback", [(60, "ok", "redirect"), (900, "stale", "encourage")])
async def test_leaving_work_before_a_stalled_credit_preserves_the_confirmed_feedback(
    pages, monkeypatch, seconds, result, feedback,
):
    open_role, _, now, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        active = await _act(owner, "work")
        rated = await _react(owner, active, "encourage")
        ledger = HobbyLedger(*studio.identity, create=False)
        with _locked_book(ledger, monkeypatch):
            now[0] += seconds
            paused = await _act(owner, "leisure")
            assert paused["result"] == "unavailable" and paused["revision"] != rated["revision"]
            assert not paused["working"] and paused["mode"] == "leisure"
            assert paused["activity"] == {**rated["activity"], "state": None}
            assert paused["work"] == rated["work"]
            for _ in install_life._BUSY_RETRIES:
                studio._retry._run()
                await studio.wait_active_save()
            assert studio.pending_seconds() == seconds and studio._retry is None

        assert (await _react(owner, rated, "redirect"))["result"] == "stale"
        assert ledger.read().seconds == 0
        response = await _react(owner, paused, "redirect")
        assert response["result"] == result and response["work"]["feedback"] == feedback
        assert (await _act(owner, "sync"))["work"] == response["work"]
        state, entry, _ = ledger.read_life()
        assert entry.feedback == feedback and entry.work_id == studio.work.id
        assert state.cover_seconds + state.journal_seconds == ledger.read().seconds == seconds
        assert not studio.working and not studio.pending_seconds()
    finally:
        await owner.aclose()


async def test_feedback_cannot_cross_a_draft_role_or_controller(pages):
    open_role, _, _, _ = pages
    a, left = open_role()
    b, right = open_role("b")
    try:
        await asyncio.gather(_act(a, "sync"), _act(b, "sync"))
        old = await _act(a, "choose_cover")
        other = await _act(b, "choose_cover")
        assert (await _react(b, old, "encourage"))["result"] == "stale"
        assert (await _react(a, other, "redirect"))["result"] == "stale"
        journal = await _act(a, "choose_journal")
        assert (await _react(a, old, "encourage"))["result"] == "stale"
        # Mixing the new revision with a previous work still cannot select that work.
        assert (await _act(a, "feedback", revision=journal["revision"], work_key=old["work"]["key"],
                           value="encourage"))["result"] == "stale"
        for value in (None, True, "approve", ["encourage"]):
            assert (await _react(a, journal, value))["result"] == "unavailable"
        previous = a.manager.websocket
        a.manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="new")
        fresh = await _act(a, "sync")
        assert fresh["work"]["key"] != journal["work"]["key"]
        assert await _react(a, journal, "redirect", socket=previous) is None
        assert (await _react(a, journal, "redirect"))["result"] == "stale"
        assert left.settled_motivation()["feedback"] is right.settled_motivation()["feedback"] is None
        assert (await _react(a, fresh, "redirect"))["result"] == "ok"
        assert (await _act(a, "choose_cover"))["work"]["feedback"] is None
        assert (await _act(a, "choose_journal"))["work"]["feedback"] == "redirect"
        assert right.settled_motivation()["feedback"] is None
    finally:
        await asyncio.gather(a.aclose(), b.aclose())


async def test_mood_alone_does_not_retire_a_page_action_but_a_due_date_does(pages):
    open_role, _, _, day = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        cover = await _act(owner, "choose_cover")
        rated = await _react(owner, cover, "redirect")
        assert rated["activity"]["mood"] == "discouraged"
        day[0] += timedelta(days=1)
        refreshed = await _act(owner, "sync")
        assert refreshed["activity"]["mood"] == "steady"
        assert refreshed["revision"] == rated["revision"]
        assert (await _react(owner, cover, "encourage"))["result"] == "stale"

        booked = await _act(owner, "reserve", revision=rated["revision"])
        assert booked["result"] == "ok"
        day[0] += timedelta(days=1)
        stale = await _act(owner, "postpone", revision=booked["revision"])
        assert stale["result"] == "stale" and stale["revision"] != booked["revision"]
        assert studio.settled_agenda().naming_day == day[0] and stale["choices"]
    finally:
        await owner.aclose()


async def test_direction_keeps_ledger_details_private_and_invalidates_a_hidden_revision(pages, monkeypatch):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        shown = await _act(owner, "choose_cover")
        info = dict(studio.settled_motivation(), decision="shelve", next="cover",
                    reason="set_aside", resumable=("journal",))
        monkeypatch.setattr(studio, "settled_motivation", lambda: info)
        revised = await _act(owner, "sync")
        assert revised["work"]["key"] == shown["work"]["key"]
        assert revised["activity"] == dict(
            state="shelved", next="cover", reason="set_aside", resumable=["journal"], mood=info["mood"],
        )
        info["revision"] += 1
        stale = await _react(owner, revised, "redirect")
        assert stale["result"] == "stale" and stale["work"] == revised["work"]
        # A shelved original remains viewable, but only its explicit recovery can reactivate it.
        info["revision"] = None
        hidden = await _act(owner, "sync")
        assert "feedback" not in hidden["work"]
        assert (await _react(owner, hidden, "encourage"))["result"] == "unavailable"
        info["work_id"] = "no-longer-current"
        unmatched = await _act(owner, "sync")
        assert unmatched["activity"] is None and "feedback" not in unmatched["work"]
    finally:
        await owner.aclose()
