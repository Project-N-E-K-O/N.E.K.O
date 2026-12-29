"""Exercise quiet studio controls through the installed role, writer and local artwork."""

from datetime import timedelta

import pytest

from main_logic.hobby_ledger import HobbyLedger, WORK_SECONDS
from tests.unit.test_installed_stage import work_clock  # noqa: F401
from tests.unit.test_life_journey import _action, _frames, _open_original
from tests.unit.test_life_journey import window  # noqa: F401


async def _feedback(owner, view, value):
    reply = await _action(owner, "feedback", value=value, work_key=view["work"]["key"], revision=view["revision"])
    assert reply["result"] == "ok"
    assert reply["work"]["feedback"] == (None if value == "clear" else value)
    return reply


@pytest.mark.asyncio
async def test_redirect_does_not_displace_a_joint_title_or_follow_another_draft(window, work_clock):
    async with window() as (owner, studio):
        await _action(owner, "choose_cover")
        assert (await _action(owner, "work"))["working"]
        cover = studio.work
        work_clock.seconds += 1799
        booked = await _action(owner, "reserve")
        assert booked["reserved_for"] == (work_clock.day + timedelta(days=1)).isoformat()
        rated = await _feedback(owner, booked, "redirect")
        assert rated["working"] and rated["reserved_for"] == booked["reserved_for"]

        # Cross the stage that prints the provisional title. Keep both drafts.
        work_clock.seconds += 2
        story = await _action(owner, "choose_journal")
        journal = studio.work
        assert story["work"]["kind"] == "journal" and story["work"]["feedback"] is None
        # Even with the newest page revision the old cover button belongs to the cover.
        old = await _action(owner, "feedback", value="encourage", work_key=rated["work"]["key"])
        assert old["result"] == "stale" and old["work"]["feedback"] is None
        work_clock.seconds += 21
        assert (await _action(owner, "leisure"))["reserved_for"] == booked["reserved_for"]
        owner.manager.session.stream_text.assert_not_awaited()

    work_clock.day += timedelta(days=1)
    work_clock.seconds += 36000
    async with window() as (owner, studio):
        book = HobbyLedger(*studio.identity, create=False)
        due = _frames(owner)[-1]
        assert due["work"]["kind"] == "journal" and due["work"]["feedback"] is None
        assert due["reserved_title"] == cover.title and len(due["choices"]) == 2
        different = int(due["choices"][0] == cover.title)
        chosen = await _action(owner, "choose", choice=different)
        named = book.read(cover.id)
        assert named.seconds == 1801 and named.title == due["choices"][different] != cover.title
        assert f">{named.title}</text>" in named.content
        assert chosen["reserved_for"] is None and chosen["latest_alias"] == named.title
        await _open_original(owner, named, "show_named")
        assert studio.work.id == journal.id and book.read(journal.id).seconds == 21
        resumed = await _action(owner, "choose_cover")
        assert resumed["work"]["feedback"] == "redirect" and studio.work.id == cover.id
        changed = await _feedback(owner, resumed, "encourage")
        await _feedback(owner, changed, "clear")
        assert book.read(cover.id).content == named.content and not book.preferences()
        owner.manager.session.stream_text.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("response", ["silence", "redirect", "withdraw", "reserved", "two_pieces"])
async def test_changed_interest_can_turn_a_draft_aside_but_never_overrides_a_promise(window, work_clock, response):
    if response == "two_pieces":
        # One earlier, distinct cover also received a request to try something else.
        async with window() as (owner, studio):
            studio.desk.observe("playful")
            assert (await _action(owner, "work"))["work"]["kind"] == "cover"
            work_clock.seconds += WORK_SECONDS
            first = await _action(owner, "leisure")
            assert first["work"]["complete"]
            await _feedback(owner, first, "redirect")
        work_clock.day += timedelta(days=1)
    async with window() as (owner, studio):
        # Give the role the same short-lived inclinations in every branch.
        studio.desk.observe("playful")
        assert (await _action(owner, "work"))["work"]["kind"] == "cover"
        cover = studio.work
        work_clock.seconds += 90
        idle = await _action(owner, "leisure")
        if response == "reserved":
            idle = await _action(owner, "reserve")
        if response != "silence":
            rated = await _feedback(owner, idle, "redirect")
            if response == "withdraw":
                await _feedback(owner, rated, "clear")
        assert studio.work.id == cover.id and not studio.working

    work_clock.day += timedelta(days=1)
    async with window() as (owner, studio):
        studio.desk.observe("restful")
        next_day = await _action(owner, "work")
        assert next_day["working"]
        if response in ("redirect", "two_pieces"):
            if response == "two_pieces":
                assert next_day["activity"]["state"] == "shelved"
                assert "cover" in next_day["activity"]["resumable"]
            else:
                assert next_day["activity"]["state"] == "switched"
            assert next_day["work"]["kind"] == "journal"
            await _action(owner, "choose_cover")
        if response == "reserved":
            assert next_day["choices"] and next_day["reserved_title"] == cover.title
        assert studio.work.id == cover.id and studio.work.seconds == 90
        assert not _frames(owner, "chat_blocks") and not _frames(owner, "status")
        owner.manager.session.stream_text.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [True, False], ids=["user-resumes", "returns-next-day"])
async def test_rest_is_quiet_and_work_resumes_from_the_earned_stage(window, work_clock, manual):
    # Earn tiredness through real completed work, without injecting a mood or forcing the policy.
    async with window() as (owner, studio):
        finished = []
        for kind in ("cover", "journal"):
            await _action(owner, "choose_" + kind)
            await _action(owner, "work")
            assert studio.work.kind == kind and studio.working
            work_clock.seconds += WORK_SECONDS
            await _action(owner, "leisure")
            assert studio.work.complete
            finished.append(studio.work)
        await _action(owner, "choose_cover")
        await _action(owner, "work")
        work_clock.seconds += WORK_SECONDS - 30
        await _action(owner, "leisure")
        draft = studio.work
        assert draft.seconds == WORK_SECONDS - 30 and not draft.complete
        owner.manager.session.stream_text.assert_not_awaited()

    work_clock.day += timedelta(days=1)
    async with window() as (owner, studio):
        book = HobbyLedger(*studio.identity, create=False)
        resting = await _action(owner, "work")
        assert resting["mode"] == "work" and not resting["working"]
        assert resting["activity"]["state"] == "resting"
        assert studio.desk.read()["initiative"] == "quiet"
        work_clock.seconds += 900
        refreshed = await _action(owner, "sync")
        assert not refreshed["working"] and refreshed["activity"]["state"] == "resting"
        assert len(book.shelf()) == len(finished) + 1
        assert book.read(draft.id).seconds == draft.seconds
        if manual:
            active = await _action(owner, "choose_cover")
        else:
            await _action(owner, "leisure")
            work_clock.day += timedelta(days=1)
            active = await _action(owner, "work")
        assert active["result"] == "ok"
        assert active["working"] and active["work"]["kind"] == "cover"
        assert studio.work.id == draft.id
        work_clock.seconds += 15
        await _action(owner, "leisure")
        assert book.read(draft.id).seconds == draft.seconds + 15
        for saved in finished:
            assert book.read(saved.id).content == saved.content
        assert not _frames(owner, "chat_blocks") and not _frames(owner, "status")
        owner.manager.session.stream_text.assert_not_awaited()
