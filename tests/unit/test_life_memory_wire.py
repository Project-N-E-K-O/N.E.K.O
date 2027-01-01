"""Only an explicit shelf click returns one story and its own cover, never a chat card."""

import asyncio
import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from main_logic import hobby_memories
from main_logic.hobby_ledger import HobbyLedger, WORK_SECONDS
from tests.unit.test_hobby_story_preview import DAY, _advance, _named_cover
from tests.unit.test_installed_life import desk  # noqa: F401
from tests.unit.test_life_surface import _act, _frames, pages  # noqa: F401


async def test_original_pair_is_on_demand_and_never_replaces_the_current_print(pages, monkeypatch):
    open_role, _, _, day = pages
    day[0] = DAY
    owner, studio = open_role()
    book = HobbyLedger(*studio.identity)
    read = Mock(wraps=hobby_memories.read_pair)
    monkeypatch.setattr(hobby_memories, "read_pair", read)
    try:
        cover = _named_cover(book)
        await _act(owner, "sync")
        view = await _act(owner, "choose_journal")
        story = studio.work
        assert view["can_read_memory"] and view["work"]["source_title"] == cover.title
        assert story.source.original_title != cover.title and cover.title in story.content
        assert story.content not in repr(view) and cover.id not in repr(view)
        key = view["work"]["key"]
        assert (await _act(owner, "show_source", memory_request="missing"))["result"] == "stale"
        read.assert_not_called()
        before = book.path.read_bytes()
        result = await _act(owner, "show_source", memory_request="this", work_key=key)
        read.assert_called_once_with(studio.identity, story.id, story.source)
        assert result["memory_request"] == "this" and result["result"] == "ok"
        article = result["article"]
        assert article["text"] == story.content and article["source_title"] == cover.title
        assert article["original_title"] == story.source.original_title
        assert base64.b64decode(article["source_image"].split(",")[1]).decode() == cover.content
        assert book.path.read_bytes() == before and studio.work is story
        assert "article" not in owner.component("life_surface").page.last
        assert "article" not in await _act(owner, "sync")
        owner.manager.render_chat_blocks.assert_not_awaited()

        # Return after completion, with a different cover on the desk.
        done = _advance(book, story, WORK_SECONDS)
        await owner.aclose()
        owner, studio = open_role()
        await _act(owner, "sync")
        another = await _act(owner, "choose_cover")
        assert "source_title" not in another["work"] and studio.work.id != cover.id
        assert (await _act(owner, "show_source", memory_request="late", work_key=key))["result"] == "stale"
        latest = await _act(owner, "show_source", memory_request="latest")
        read.assert_called_with(studio.identity, None, None, strict=True)
        assert latest["work"] == another["work"] and latest["article"]["text"] == done.content
        assert latest["article"]["source_image"] == article["source_image"]
        assert owner.input_revision == 0 and not studio.working
        owner.manager.render_chat_blocks.assert_not_awaited()
        owner.manager.send_status.assert_not_awaited()
    finally:
        await owner.aclose()


async def test_no_source_and_a_lost_or_replaced_source_never_invent_a_pair(pages, monkeypatch):
    open_role, _, _, day = pages
    day[0] = DAY
    owner, studio = open_role()
    other, empty = open_role("b")
    try:
        _named_cover(HobbyLedger(*studio.identity))
        await asyncio.gather(_act(owner, "sync"), _act(other, "sync"))
        view = await _act(owner, "choose_journal")
        key = view["work"]["key"]
        stale = await _act(other, "show_source", work_key=key, memory_request="other")
        assert stale["result"] == "stale" and "article" not in stale
        assert (await _act(other, "show_source", memory_request="empty"))["article"] is None
        assert not HobbyLedger(*empty.identity, create=False).path.exists()
        read = hobby_memories.read_pair
        monkeypatch.setattr(hobby_memories, "read_pair", lambda *_: None)
        refused = await _act(owner, "show_source", work_key=key, memory_request="lost")
        assert refused["result"] == "unavailable" and "article" not in refused

        def transfer(*args):
            pair = read(*args)
            owner.manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="replacement")
            return pair

        monkeypatch.setattr(hobby_memories, "read_pair", transfer)
        assert await _act(owner, "show_source", work_key=key, memory_request="handoff") is None
        assert not _frames(owner.manager.websocket)
        owner.manager.render_chat_blocks.assert_not_awaited()
    finally:
        await asyncio.gather(owner.aclose(), other.aclose())


async def test_disabling_creation_with_a_read_in_flight_drops_the_pair(pages, monkeypatch):
    open_role, settings, _, day = pages
    day[0] = DAY
    owner, studio = open_role()
    try:
        _named_cover(HobbyLedger(*studio.identity))
        await _act(owner, "sync")
        view = await _act(owner, "choose_journal")
        read = hobby_memories.read_pair
        loop = asyncio.get_running_loop()

        def disable(*args):
            pair = read(*args)
            loop.call_soon_threadsafe(studio.creation_changed, False)
            return pair

        reader = Mock(side_effect=disable)
        monkeypatch.setattr(hobby_memories, "read_pair", reader)
        reply = await _act(owner, "show_source", work_key=view["work"]["key"], memory_request="in-flight")
        assert reply["result"] == "stale" and "article" not in reply
        settings["companionHobbies"] = False
        assert not (await _act(owner, "sync"))["can_read_memory"]
        assert (await _act(owner, "show_source", memory_request="off"))["result"] == "unavailable"
        reader.assert_called_once()
    finally:
        await owner.aclose()
