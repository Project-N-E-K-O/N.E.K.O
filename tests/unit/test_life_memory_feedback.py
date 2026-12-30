"""A visible album story changes the subject without becoming a feedback card."""

import asyncio
import base64
import threading
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import hobby_memories
from main_logic.hobby_ledger import HobbyLedger, WORK_SECONDS
from tests.support.loop_waits import wait_until
from tests.unit.test_hobby_story_preview import DAY, _advance, _named_cover
from tests.unit.test_installed_stage import work_clock as work_clock
from tests.unit.test_life_journey import _action, _frames, _open_original, _send_text, window as window
from tests.unit.test_life_text_ingress import _input

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.mark.parametrize("case", ["opened", "late_receipt", "reopened", "empty", "stale", "failed", "unsettled"])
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
        elif case == "unsettled":
            # A successful read can still become unavailable before the page sends it.
            page = owner.component("life_surface").page
            monkeypatch.setattr(page, "_wait_for_save", AsyncMock(return_value=False))
        fields = {"revision": "old"} if case == "stale" else {}
        reply = await _action(owner, "show_source", memory_request="story_1", **fields)
        if case in ("stale", "failed", "unsettled"):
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


@pytest.mark.parametrize("during", ["read", "send"])
@pytest.mark.parametrize("reopen", [False, True])
async def test_a_late_album_reply_preserves_the_newer_chat_cover(window, work_clock, monkeypatch, during, reopen):
    work_clock.day = DAY
    async with window() as (owner, studio):
        manager = owner.manager
        manager._focus_inline_decision = AsyncMock(return_value=False)
        manager._send_turn_end_to_frontend = AsyncMock()
        book = HobbyLedger(*studio.identity)
        assert book.prefer("next_palette", "mint")
        source = _named_cover(book)
        story = _advance(book, book.visit(DAY, choice="journal", life=True), WORK_SECONDS)
        assert book.prefer("next_palette", "orange")
        current = _advance(book, book.visit(DAY, choice="cover", life=True), WORK_SECONDS)
        await _action(owner, "sync")
        if reopen:
            await _open_original(owner, current, "show_work")
        before = len(_frames(owner, "chat_blocks"))

        waiting = asyncio.Event()
        if during == "read":
            loop = asyncio.get_running_loop()
            release = threading.Event()
            read_pair = hobby_memories.read_pair

            def delayed_read(*args, **kwargs):
                loop.call_soon_threadsafe(waiting.set)
                assert release.wait(timeout=5)
                return read_pair(*args, **kwargs)

            monkeypatch.setattr(hobby_memories, "read_pair", delayed_read)
        else:
            release = asyncio.Event()

            async def delayed_send(frame):
                if frame.get("op") == "show_source":
                    waiting.set()
                    await release.wait()

            manager.websocket.send_json.side_effect = delayed_send

        album = asyncio.create_task(_action(owner, "show_source", memory_request="story_1"))
        try:
            await wait_until(waiting.is_set)
            await manager._process_stream_input(_input(data="/neko show"))
            await studio.settle()
            card, = _frames(owner, "chat_blocks")[before:]
            image, = card["blocks"]
            assert base64.b64decode(image["url"].split(",")[1]).decode() == current.content
            assert studio._shown is not None and not album.done()
            manager.session.stream_text.assert_not_awaited()
        finally:
            release.set()
            reply = await album

        assert reply["result"] == "ok" and reply["article"]["text"] == story.content
        assert reply["article"]["source_title"] == source.title != current.title
        assert not book.preferences()
        await _send_text(owner, "下一张封面也用这个配色")
        assert book.preferences() == {"next_palette": "orange"}
