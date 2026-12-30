"""A visible album story changes the subject without becoming a feedback card."""

from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import hobby_memories
from main_logic.hobby_ledger import HobbyLedger, WORK_SECONDS
from tests.unit.test_hobby_story_preview import DAY, _advance, _named_cover
from tests.unit.test_installed_stage import work_clock as work_clock
from tests.unit.test_life_journey import _action, _frames, _open_original, _send_text, window as window

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.mark.parametrize("case", ["opened", "late_receipt", "reopened", "empty", "stale", "failed"])
async def test_only_a_displayed_story_ends_the_previous_cover_reference(window, work_clock, monkeypatch, case):
    work_clock.day = DAY
    async with window() as (owner, studio):
        owner.manager._focus_inline_decision = AsyncMock(return_value=False)
        book = HobbyLedger(*studio.identity)
        if case != "empty":
            assert book.prefer("next_palette", "mint")
            source = _named_cover(book)
            story = _advance(book, book.visit(DAY, choice="journal", life=True), WORK_SECONDS)
            assert story.source.work_id == source.id
        assert book.prefer("next_palette", "orange")
        current = _advance(book, book.visit(DAY, choice="cover", life=True), WORK_SECONDS)
        assert not book.preferences()
        await _action(owner, "sync")
        card = await _action(owner, "show_work")
        if case != "late_receipt":
            await _action(owner, "opened", request_id=card["request_id"])

        if case == "failed":
            monkeypatch.setattr(hobby_memories, "read_pair", Mock(side_effect=OSError("album unavailable")))
        fields = {"revision": "old"} if case == "stale" else {}
        reply = await _action(owner, "show_source", memory_request="story_1", **fields)
        if case in ("stale", "failed"):
            assert reply["result"] == ("stale" if case == "stale" else "unavailable")
            assert "article" not in reply
        elif case == "empty":
            assert reply["result"] == "ok" and reply["article"] is None
        else:
            assert reply["article"]["text"] == story.content
            assert reply["article"]["source_title"] == source.title != current.title
        assert len(_frames(owner, "chat_blocks")) == 1

        if case == "late_receipt":
            await _action(owner, "opened", request_id=card["request_id"], revision=card["revision"])
        if case == "reopened":
            await _open_original(owner, current, "show_work")
        await _send_text(owner, "下一张封面也用这个配色")
        expected = {} if case in ("opened", "late_receipt") else {"next_palette": "orange"}
        assert book.preferences() == expected
