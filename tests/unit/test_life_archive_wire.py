"""The shelf reads old drafts on demand, independently of its current work."""

import asyncio
import base64
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import hobby_archive
from main_logic.hobby_ledger import HobbyLedger
from tests.unit.test_hobby_archive import _archive_one
from tests.unit.test_installed_life import desk  # noqa: F401
from tests.unit.test_life_surface import _act, pages  # noqa: F401


async def test_archive_empty_and_unavailable_are_distinct_and_never_create_a_book(pages, monkeypatch):
    open_role, settings, _, _ = pages
    owner, studio = open_role()
    page = Mock(wraps=hobby_archive.page)
    monkeypatch.setattr(hobby_archive, "page", page)
    try:
        first = await _act(owner, "sync")
        assert first["can_browse_archive"] and "archive" not in first
        page.assert_not_called()
        empty = await _act(owner, "archive", archive_request="shelf_1")
        assert empty["result"] == "ok" and empty["archive"] is None
        assert empty["archive_request"] == "shelf_1"
        page.assert_called_once_with(studio.identity, offset=0, limit=1)
        page.side_effect = ValueError
        refused = await _act(owner, "archive", archive_request="shelf_2")
        assert refused["result"] == "unavailable" and "archive" not in refused
        assert refused["archive_request"] == "shelf_2"
        settings["companionHobbies"] = False
        assert not (await _act(owner, "sync"))["can_browse_archive"]
        disabled = await _act(owner, "archive", archive_request="shelf_3")
        assert disabled["result"] == "unavailable" and disabled["archive_request"] == "shelf_3"
        assert page.call_count == 2
        assert not HobbyLedger(*studio.identity, create=False).path.exists()
        owner.manager.render_chat_blocks.assert_not_awaited()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("unavailable", [True, False])
async def test_pending_cover_is_replaced_only_when_the_archive_opens(pages, monkeypatch, unavailable):
    open_role, _, now, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        await _act(owner, "work")
        await _act(owner, "choose_cover")
        now[0] += 2700
        assert (await _act(owner, "leisure"))["work"]["complete"]
        cover = await _act(owner, "show_work")
        if unavailable:
            monkeypatch.setattr(hobby_archive, "page", Mock(side_effect=OSError("shelf unavailable")))
        shelf = await _act(owner, "archive", archive_request="shelf_1")
        assert shelf["revision"] == cover["revision"]
        assert shelf["result"] == ("unavailable" if unavailable else "ok")
        await _act(owner, "opened", request_id=cover["request_id"], revision=cover["revision"])
        assert (studio._shown is not None) == unavailable
    finally:
        await owner.aclose()


async def test_each_archive_page_opens_its_own_read_only_original(pages, monkeypatch):
    open_role, _, _, day = pages
    owner, studio = open_role()
    book = HobbyLedger(*studio.identity)
    try:
        saved = [_archive_one(book, day[0] - timedelta(days=3 - i), kind)
                 for i, kind in enumerate(("cover", "journal", "cover"))]
        read = Mock(wraps=hobby_archive.read)
        monkeypatch.setattr(hobby_archive, "read", read)
        opened = Mock(wraps=studio.opened)
        monkeypatch.setattr(studio, "opened", opened)
        await _act(owner, "sync")
        live = await _act(owner, "choose_cover")
        before = book.read(), book.skills(), book.preferences(), book.read_life()
        current = studio.work
        nav = {}
        seen = set()
        for index, work in enumerate(reversed(saved)):
            view = await _act(owner, "archive", archive_request=f"turn_{index}", **nav)
            assert view["result"] == "ok" and view["work"] == live["work"]
            row = view["archive"]
            assert row == dict(key=row["key"], title=work.title, kind=work.kind, stage=work.stage,
                               created=work.created.isoformat(), seconds=work.seconds, position=index + 1,
                               has_prev=index > 0, has_next=index < len(saved) - 1)
            assert row["key"] not in seen and work.id not in repr(view) and work.content not in repr(view)
            seen.add(row["key"])
            assert read.call_count == index
            if nav:
                stale = await _act(owner, "show_archive", archive_key=nav["archive_key"], archive_request="late")
                assert stale["result"] == "stale" and stale["archive_request"] == "late"
            card = await _act(owner, "show_archive", archive_key=row["key"], archive_request=f"open_{index}")
            assert card["result"] == "ok" and card["archive_request"] == f"open_{index}"
            assert "archive" not in card and card["work"] == live["work"]
            read.assert_called_with(studio.identity, work.id)
            rendered = owner.manager.render_chat_blocks.await_args
            assert rendered.kwargs["source"] == "system" and rendered.kwargs["request_id"] == card["request_id"]
            label, original = rendered.args[0]
            assert label["plain_text"] and work.created.isoformat() in label["text"]
            if work.kind == "cover":
                assert base64.b64decode(original["url"].split(",")[1]).decode() == work.content
            else:
                assert original["plain_text"] and original["text"] == work.content
            await _act(owner, "opened", request_id=card["request_id"])
            assert owner.component("life_surface").opened == card["request_id"]
            opened.assert_not_called()
            assert studio.work is current and owner.input_revision == 0
            nav = dict(archive_key=row["key"], direction="older")
        assert (await _act(owner, "archive", **nav))["result"] == "stale"
        again = await _act(owner, "archive", archive_key=nav["archive_key"], direction="newer")
        assert again["archive"]["position"] == 2
        assert read.call_count == len(saved)
        assert before == (book.read(), book.skills(), book.preferences(), book.read_life())
        assert "archive" not in await _act(owner, "sync")
    finally:
        await owner.aclose()


async def test_cursor_is_invalidated_by_a_work_or_controller_change(pages, monkeypatch):
    open_role, _, _, day = pages
    a, studio = open_role()
    b, other = open_role("b")
    try:
        _archive_one(HobbyLedger(*studio.identity), day[0])
        await asyncio.gather(_act(a, "sync"), _act(b, "sync"))
        row = (await _act(a, "archive"))["archive"]
        assert (await _act(b, "show_archive", archive_key=row["key"]))["result"] == "stale"
        assert not HobbyLedger(*other.identity, create=False).path.exists()
        await _act(a, "choose_journal")
        assert (await _act(a, "show_archive", archive_key=row["key"]))["result"] == "stale"
        row = (await _act(a, "archive"))["archive"]
        read = hobby_archive.read

        def transfer(*args):
            work = read(*args)
            a.manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="replacement")
            return work

        monkeypatch.setattr(hobby_archive, "read", transfer)
        assert await _act(a, "show_archive", archive_key=row["key"]) is None
        await _act(a, "sync")
        assert (await _act(a, "show_archive", archive_key=row["key"]))["result"] == "stale"
        a.manager.render_chat_blocks.assert_not_awaited()
        b.manager.render_chat_blocks.assert_not_awaited()
    finally:
        await asyncio.gather(a.aclose(), b.aclose())
