"""The visible source button must not follow a draft switch queued in chat."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import hobby_memories
from main_logic.role_runtime import install_life, life_surface
from tests.unit.test_installed_life import _locked_book
from tests.unit.test_installed_stage import work_clock as work_clock
from tests.unit.test_life_journey import _action, _frames, window as window
from tests.unit.test_life_memory_roundtrip import _new_chapter, _old_profile

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def _stalled_switch(owner, studio, clock, monkeypatch):
    book = _old_profile(*studio.identity)
    story = _new_chapter(*studio.identity)
    await _action(owner, "sync")
    await _action(owner, "work")
    owner.manager._focus_inline_decision = AsyncMock(return_value=False)
    with _locked_book(book, monkeypatch):
        clock.seconds += 60
        await owner.manager._process_stream_data_internal({"input_type": "text", "data": "/neko cover"})
        await studio.wait_active_save()
        for _ in install_life._BUSY_RETRIES:
            studio._retry._run()
            await studio.wait_active_save()
        assert studio.writing and studio._worker is studio._retry is None
        assert studio.pending_seconds() == 60
    # No panel action preceded the click. The last frame still offers the
    # interrupted journal, even though the conversation asked for the cover.
    await asyncio.sleep(0)
    shown = _frames(owner)[-1]
    assert shown["can_read_memory"] and shown["work"]["source_title"] == story.source.title
    return book, story, dict(memory_request="story_1", revision=shown["revision"], work_key=shown["work"]["key"])


async def test_source_click_settles_a_stalled_choice_without_reading_the_replacement(window, work_clock, monkeypatch):
    async with window() as (owner, studio):
        book, story, request = await _stalled_switch(owner, studio, work_clock, monkeypatch)
        reader = Mock(wraps=hobby_memories.read_pair)
        monkeypatch.setattr(hobby_memories, "read_pair", reader)
        end_reference = Mock(wraps=studio.end_reference)
        monkeypatch.setattr(studio, "end_reference", end_reference)
        work_clock.seconds += 30
        reply = await _action(owner, "show_source", **request)
        assert reply["memory_request"] == request["memory_request"]
        assert reply["result"] == "stale" and "article" not in reply
        reader.assert_not_called()
        end_reference.assert_not_called()
        assert not studio.writing and studio.pending_seconds() == 0
        assert book.read(story.id).seconds == story.seconds + 60
        assert reply["work"]["kind"] == "cover" and studio.work.id == book.read_agenda().naming_cover.id
        selected = await _action(owner, "choose_journal")
        current = await _action(owner, "show_source", memory_request="story_2", work_key=selected["work"]["key"])
        assert current["article"]["text"] == story.content and studio.work.id == story.id
        reader.assert_called_once_with(studio.identity, story.id, story.source)


@pytest.mark.parametrize("invalid", [{"memory_request": "!"}, {"revision": "old"}, {"work_key": "other"}])
async def test_invalid_source_click_never_wakes_the_writer(window, work_clock, monkeypatch, invalid):
    async with window() as (owner, studio):
        book, story, request = await _stalled_switch(owner, studio, work_clock, monkeypatch)
        manager = owner.manager
        message = {"action": "life_surface", "op": "show_source", **request, **invalid}
        await life_surface.handle(manager, manager.websocket, message)
        await studio.wait_active_save()
        assert studio.writing and studio._retry is studio._worker is None
        assert studio.pending_seconds() == 60 and book.read() == story
        assert all("article" not in frame for frame in _frames(owner))


async def test_replacement_page_does_not_inherit_a_source_read_waiting_for_a_save(window, work_clock, monkeypatch):
    async with window() as (owner, studio):
        book, story, request = await _stalled_switch(owner, studio, work_clock, monkeypatch)
        manager = owner.manager
        old = manager.websocket
        sent = old.send_json.await_count
        wait = studio.wait_active_save
        reader = Mock(wraps=hobby_memories.read_pair)

        async def replace_window():
            await wait()
            manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="replacement")

        monkeypatch.setattr(hobby_memories, "read_pair", reader)
        monkeypatch.setattr(studio, "wait_active_save", replace_window)
        await life_surface.handle(manager, old, {"action": "life_surface", "op": "show_source", **request})
        assert manager.websocket is not old and book.read(story.id).seconds == story.seconds + 60
        reader.assert_not_called()
        assert old.send_json.await_count == sent
        manager.websocket.send_json.assert_not_awaited()
