"""A returning role can finish its own illustration and turn back to the story."""

import base64
from datetime import date, timedelta

import pytest

from main_logic.hobby_ledger import HobbyLedger, WORK_SECONDS, cover_title_pair
from tests.unit.test_installed_stage import work_clock as work_clock
from tests.unit.test_life_journey import _action, _frames, window as window

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def test_autonomous_illustration_survives_a_break_and_stays_in_its_own_album(window, work_clock):
    # This role and calendar naturally pick a journal, then a cover. No
    # manual choice, disposition, invitation to name it, or feedback for A.
    work_clock.day = date(2026, 12, 31)
    async with window("a") as (a, desk), window("b") as (b, peer):
        await _action(b, "choose_journal")
        assert (await _action(b, "work"))["working"]
        assert (await _action(a, "work"))["working"]
        work_clock.seconds += WORK_SECONDS
        await _action(a, "leisure")
        await _action(b, "leisure")
        book = HobbyLedger(*desk.identity, create=False)
        story = book.read()
        assert story.complete and story.kind == "journal"
        assert book.read_life()[1].autonomous
        peer_story = peer.work
        assert peer_story.complete and peer_story.kind == "journal" and peer_story.id != story.id
        await _action(b, "choose_cover")
        appointment = await _action(b, "reserve")
        promised = peer.work
        assert appointment["reserved_title"] == promised.title

    work_clock.day += timedelta(days=1)
    async with window("a") as (a, desk):
        started = await _action(a, "work")
        assert started["working"] and started["work"]["kind"] == "cover"
        assert book.read_life()[1].autonomous
        work_clock.seconds += 900
        await _action(a, "leisure")
        draft = book.read()
        assert draft.seconds == 900 and not draft.complete
        assert draft.series and (draft.series.story_id, draft.series.cover_id) == (story.id, draft.id)
        assert book.read_agenda().revision == 0

    work_clock.seconds += 3600
    async with window("a") as (a, desk), window("b") as (b, peer):
        due = _frames(b)[-1]
        assert due["reserved_for"] == appointment["reserved_for"]
        assert tuple(due["choices"]) == cover_title_pair(promised.title)
        assert (await _action(a, "work"))["working"]
        assert desk.work.id == draft.id and desk.work.series == draft.series
        assert desk.work.seconds == 900 and desk.work.content == draft.content
        work_clock.seconds += WORK_SECONDS - 900
        finished = await _action(a, "leisure")
        assert finished["can_browse_album"] and not finished["working"]
        art = book.read()
        assert art.id == draft.id and art.series == draft.series and art.complete
        state = book.read_life()[0]
        assert state.cover_seconds == state.journal_seconds == WORK_SECONDS
        assert book.read(story.id).content == story.content
        assert len(book.shelf()) == 2

        latest = await _action(a, "show_source", memory_request="art", album="last")
        image = latest["article"]
        assert (image["kind"], image["title"], image["position"], image["total"]) == ("cover", art.title, 2, 2)
        assert base64.b64decode(image["image"].split(",")[1]).decode() == art.content
        assert image["related_title"] == story.title

        # Both pages have live, distinct cursors. A stale click must not move either.
        theirs = (await _action(b, "show_source", memory_request="art", album="last"))["article"]
        assert theirs["total"] == 1 and "related_title" not in theirs
        assert theirs["text"] == peer_story.content
        wrong = await _action(a, "show_source", memory_request="other", album="related", article_key=theirs["key"])
        assert wrong["result"] == "stale" and "article" not in wrong
        still_due = await _action(b, "sync")
        assert peer.work.id == promised.id and peer.work.seconds == 0
        assert still_due["choices"] == due["choices"] and still_due["reserved_for"] == due["reserved_for"]

        earlier = await _action(a, "show_source", memory_request="story", album="related", article_key=image["key"])
        page = earlier["article"]
        assert (page["kind"], page["position"], page["text"]) == ("journal", 1, story.content)
        assert page["related_title"] == art.title
        back = await _action(a, "show_source", memory_request="again", album="related", article_key=page["key"])
        assert back["article"]["image"] == image["image"]
        assert book.read().id == art.id and not desk.working
        for owner in (a, b):
            assert owner.input_revision == 0
            owner.manager.session.stream_text.assert_not_awaited()
            assert not _frames(owner, "chat_blocks")
