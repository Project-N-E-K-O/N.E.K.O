"""An in-flight source read must leave a new completion for the normal leisure notice."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic import hobby_memories
from main_logic.hobby_ledger import HobbyLedger, WORK_SECONDS
from tests.support.loop_waits import wait_until
from tests.unit.test_hobby_story_preview import DAY, _named_cover
from tests.unit.test_installed_life import desk  # noqa: F401
from tests.unit.test_life_surface import _act, _frames, pages  # noqa: F401


@pytest.mark.parametrize("during", ["finish", "quiet", "refresh", "handover"])
async def test_source_reply_does_not_absorb_a_queued_discovery(pages, monkeypatch, during):
    open_role, _, now, day = pages
    day[0] = DAY
    owner, studio = open_role()
    try:
        _named_cover(HobbyLedger(*studio.identity))
        await _act(owner, "sync")
        await _act(owner, "choose_journal")
        shown = await _act(owner, "work")
        story = studio.work
        surface = owner.component("life_surface")
        socket = owner.manager.websocket
        before = len(_frames(socket))
        loop = asyncio.get_running_loop()
        read = hobby_memories.read_pair

        async def while_reading():
            if during == "refresh":
                assert await studio.refresh()
            else:
                if during == "quiet":
                    studio.desk.control("quiet", True)
                now[0] += WORK_SECONDS
                assert studio.desk.select("leisure")
                await studio.settle()
                assert surface.pending == story.id
            assert surface.page.lock.locked() and surface.page.dirty
            if during == "handover":
                owner.manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="new")

        def read_then_settle(*args):
            pair = read(*args)
            asyncio.run_coroutine_threadsafe(while_reading(), loop).result(timeout=5)
            return pair

        monkeypatch.setattr(hobby_memories, "read_pair", read_then_settle)
        await _act(owner, "show_source", memory_request="story", work_key=shown["work"]["key"])
        await wait_until(lambda: surface.page.worker is None)
        delivered = _frames(socket)[before:]
        if during == "handover":
            assert not delivered and not _frames(owner.manager.websocket)
            return
        reply = delivered[0]
        assert reply["memory_request"] == "story" and not reply["discover"]
        if during == "refresh":
            assert len(delivered) == 1 and reply["article"]["text"] == story.content
        else:
            assert reply["result"] == "stale" and not any("article" in frame for frame in delivered)
            assert surface.pending is None
            if during == "finish":
                _, notice = delivered
                assert notice["discover"] and notice["work"]["complete"] and surface.sent == story.id
                assert "op" not in notice and "memory_request" not in notice
            else:
                assert len(delivered) == 1 and surface.sent is None
                studio.desk.control("quiet", False)
            assert not (await _act(owner, "sync"))["discover"]
        owner.manager.render_chat_blocks.assert_not_awaited()
        assert not owner.input_revision
    finally:
        await owner.aclose()
