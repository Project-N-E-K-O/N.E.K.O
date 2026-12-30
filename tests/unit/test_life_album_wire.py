"""An album click returns one original to the requesting studio and never enters chat."""

import asyncio
import base64
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import hobby_folio, hobby_series_art
from main_logic.hobby_ledger import HobbyLedger, WORK_SECONDS
from tests.support.loop_waits import wait_until
from tests.unit.test_hobby_story_preview import DAY, _advance, _named_cover
from tests.unit.test_installed_life import desk  # noqa: F401
from tests.unit.test_life_earned_energy import _earn
from tests.unit.test_life_series_ledger import _finish
from tests.unit.test_life_surface import _act, _frames, pages  # noqa: F401


def _standalone(book):
    draft = book.visit(DAY, choice="journal")
    return book.advance(draft.id, selection=draft.selection, seconds=WORK_SECONDS, event_id=draft.id)


async def _page(owner, direction, key=None, *, reader=None):
    fields = {"article_key": key} if key is not None else {}
    if reader is not None:
        fields["album_reader"] = reader
    tag = "read_" + str(len(_frames(owner.manager.websocket)))
    reply = await _act(owner, "show_source", memory_request=tag, album=direction, **fields)
    assert reply["memory_request"] == tag and not reply["discover"]
    assert "album_reader" not in reply
    return reply


async def test_album_turns_through_completed_stories_without_replacing_the_desk(pages, monkeypatch):
    open_role, _, _, day = pages
    day[0] = DAY
    owner, studio = open_role()
    try:
        book = HobbyLedger(*studio.identity)
        first = _standalone(book)
        cover = _named_cover(book)
        last = _advance(book, book.visit(DAY, choice="journal", life=True), WORK_SECONDS)
        before = book.path.read_bytes()
        read = Mock(wraps=hobby_folio.read_page)
        monkeypatch.setattr(hobby_folio, "read_page", read)
        initial = await _act(owner, "sync")
        assert initial["can_browse_album"] and initial["work"]["source_title"] == cover.title
        assert "article" not in initial and first.content not in repr(initial)
        read.assert_not_called()
        old = await _page(owner, "first")
        assert old["work"] == initial["work"] and old["result"] == "ok"
        plain = old["article"]
        assert plain == dict(key=plain["key"], kind="journal", title=first.title,
                             created=first.created.isoformat(), text=first.content, position=1, total=2)
        assert first.id not in repr(old) and last.content not in repr(old)
        newer = (await _page(owner, "next", plain["key"]))["article"]
        assert newer["position"] == newer["total"] == 2 and newer["text"] == last.content
        assert newer["source_title"] == cover.title and newer["original_title"] == last.source.original_title
        assert base64.b64decode(newer["source_image"].split(",")[1]).decode() == cover.content
        assert cover.id not in repr(newer) and newer["key"] != plain["key"]
        assert (await _page(owner, "prev", newer["key"]))["article"]["text"] == first.content
        assert (await _page(owner, "last"))["article"]["text"] == last.content
        assert read.call_count == 4
        source = await _act(owner, "show_source", work_key=initial["work"]["key"], memory_request="legacy")
        assert source["article"]["text"] == last.content and "key" not in source["article"]
        assert "article" not in owner.component("life_surface").page.last
        assert "article" not in await _act(owner, "sync") and read.call_count == 4
        assert book.path.read_bytes() == before and studio.work.id == last.id and not studio.working
        assert owner.input_revision == 0
        owner.manager.render_chat_blocks.assert_not_awaited()
        owner.manager.send_status.assert_not_awaited()
    finally:
        await owner.aclose()


async def test_only_the_displayed_article_can_supply_an_anchor(pages, monkeypatch):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    other, empty = open_role("b")
    try:
        book = HobbyLedger(*studio.identity)
        first = _standalone(book)
        second = _standalone(book)
        await _act(owner, "sync")
        await _act(other, "sync")
        start = (await _page(owner, "first"))["article"]["key"]
        none = await _page(other, "last")
        assert none["result"] == "ok" and none["article"] is None
        assert not HobbyLedger(*empty.identity, create=False).path.exists()
        read = Mock(wraps=hobby_folio.read_page)
        monkeypatch.setattr(hobby_folio, "read_page", read)
        for target, direction, key in (
            (other, "next", start), (owner, "prev", start), (owner, "related", start),
            (owner, "next", first.id), (owner, "next", None), (owner, "unknown", start),
        ):
            stale = await _page(target, direction, key)
            assert stale["result"] == "stale" and "article" not in stale
        read.assert_not_called()
        shown = (await _page(owner, "next", start))["article"]
        read.assert_called_once_with(studio.identity, direction="next", work_id=first.id)
        assert shown["text"] == second.content
        assert (await _page(owner, "next", start))["result"] == "stale"
        await _act(owner, "choose_cover")
        assert (await _page(owner, "prev", shown["key"]))["result"] == "stale"
        read.assert_called_once()
    finally:
        await asyncio.gather(owner.aclose(), other.aclose())


async def test_two_windows_sharing_a_controller_can_turn_their_own_pages(pages):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        book = HobbyLedger(*studio.identity)
        first, last = _standalone(book), _standalone(book)
        await _act(owner, "sync")
        left = (await _page(owner, "first"))["article"]["key"]
        right = (await _page(owner, "last"))["article"]["key"]
        onward = await _page(owner, "next", left)
        back = await _page(owner, "prev", right)
        assert onward["result"] == back["result"] == "ok"
        assert onward["article"]["text"] == last.content and back["article"]["text"] == first.content
        assert (await _page(owner, "next", left))["result"] == "stale"
        assert (await _page(owner, "prev", right))["result"] == "stale"
        for _ in range(4):
            await _page(owner, "last")
        assert (await _page(owner, "next", back["article"]["key"]))["result"] == "stale"
    finally:
        await owner.aclose()


async def test_reopening_one_reader_cannot_evict_the_other_readers_middle_page(pages):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        book = HobbyLedger(*studio.identity)
        first, middle, last = (_standalone(book) for _ in range(3))
        await _act(owner, "sync")
        start = (await _page(owner, "first", reader="A"))["article"]
        left = (await _page(owner, "next", start["key"], reader="A"))["article"]
        assert left["text"] == middle.content
        for _ in range(10):
            await _page(owner, "first", reader="B")
            await _page(owner, "last", reader="B")
        reply = await _page(owner, "next", left["key"], reader="A")
        assert reply["result"] == "ok" and reply["article"]["text"] == last.content
        back = (await _page(owner, "prev", reply["article"]["key"], reader="A"))["article"]
        assert (await _page(owner, "prev", back["key"], reader="A"))["article"]["text"] == first.content
        assert (await _page(owner, "next", left["key"], reader="A"))["result"] == "stale"
    finally:
        await owner.aclose()


async def test_reader_cannot_reuse_a_replaced_key_or_another_windows_page(pages, monkeypatch):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        book = HobbyLedger(*studio.identity)
        _standalone(book)
        _standalone(book)
        await _act(owner, "sync")
        old = (await _page(owner, "first", reader="A"))["article"]["key"]
        current = (await _page(owner, "first", reader="A"))["article"]["key"]
        legacy = (await _page(owner, "first"))["article"]["key"]
        read = Mock(wraps=hobby_folio.read_page)
        monkeypatch.setattr(hobby_folio, "read_page", read)
        for key, reader in ((old, "A"), (current, "B"), (current, None), (legacy, "A")):
            assert (await _page(owner, "next", key, reader=reader))["result"] == "stale"
        for tag in ("", "!", "x" * 65, None):
            refused = await _act(owner, "show_source", memory_request="invalid", album="first", album_reader=tag)
            assert refused["result"] == "stale" and "article" not in refused
        refused = await _act(owner, "show_source", memory_request="legacy", album_reader="A")
        assert refused["result"] == "stale" and "article" not in refused
        read.assert_not_called()
        assert (await _page(owner, "next", current, reader="A"))["result"] == "ok"
        assert (await _page(owner, "next", legacy))["result"] == "ok"
    finally:
        await owner.aclose()


async def test_finished_album_stays_open_when_an_unrelated_draft_advances(pages):
    open_role, _, now, day = pages
    day[0] = date(2027, 1, 10)
    owner, studio = open_role()
    try:
        book = HobbyLedger(*studio.identity)
        for _ in range(5):
            _standalone(book)
        await _act(owner, "sync")
        await _act(owner, "choose_cover")
        await _act(owner, "work")
        await _earn(studio, now, 810)
        start = (await _page(owner, "first", reader="A"))["article"]
        reading = await _page(owner, "next", start["key"], reader="A")
        assert reading["article"]["position"] == 2 and reading["article"]["total"] == 5
        for stage, seconds in ((2, 90), (3, 900)):
            previous = reading
            await _earn(studio, now, seconds)
            await wait_until(lambda: _frames(owner.manager.websocket)[-1]["work"]["stage"] == stage)
            advanced = _frames(owner.manager.websocket)[-1]
            assert advanced["revision"] != previous["revision"] and advanced["work"]["key"] == previous["work"]["key"]
            assert advanced.get("album_continues") and "article" not in advanced
            assert "album_continues" not in owner.component("life_surface").page.last
            assert "album_continues" not in await _act(owner, "sync")
            stale = await _act(owner, "show_source", album="next", memory_request="late", album_reader="A",
                               revision=previous["revision"], article_key=previous["article"]["key"])
            assert stale["result"] == "stale" and "article" not in stale
            reading = await _page(owner, "next", previous["article"]["key"], reader="A")
            assert reading["result"] == "ok" and reading["article"]["position"] == stage + 1
        await _earn(studio, now, 900)
        await wait_until(lambda: _frames(owner.manager.websocket)[-1]["work"]["complete"])
        assert "album_continues" not in _frames(owner.manager.websocket)[-1]
        assert (await _page(owner, "prev", reading["article"]["key"], reader="A"))["result"] == "stale"
    finally:
        await owner.aclose()


async def test_shared_stage_notice_does_not_validate_an_in_flight_read(pages, monkeypatch):
    open_role, _, now, _ = pages
    owner, studio = open_role()
    try:
        book = HobbyLedger(*studio.identity)
        _standalone(book)
        _standalone(book)
        await _act(owner, "sync")
        await _act(owner, "choose_cover")
        await _act(owner, "work")
        left = (await _page(owner, "first", reader="A"))["article"]["key"]
        right = (await _page(owner, "last", reader="B"))["article"]["key"]
        loop = asyncio.get_running_loop()
        read = hobby_folio.read_page

        def read_during_progress(*args, **kwargs):
            page = read(*args, **kwargs)
            asyncio.run_coroutine_threadsafe(_earn(studio, now, 900), loop).result(timeout=5)
            return page

        socket = owner.manager.websocket
        before = len(_frames(socket))
        with monkeypatch.context() as patch:
            patch.setattr(hobby_folio, "read_page", read_during_progress)
            late = await _page(owner, "prev", right, reader="B")
        assert late["result"] == "stale" and "article" not in late and "album_continues" not in late
        update, receipt = _frames(socket)[before:]
        assert "memory_request" not in update and "op" not in update and update["album_continues"]
        assert update["revision"] == receipt["revision"] == late["revision"]
        assert (await _page(owner, "next", left, reader="A"))["result"] == "ok"
    finally:
        await owner.aclose()


async def test_only_the_finished_illustration_has_a_readable_ending(pages):
    open_role, _, now, day = pages
    day[0] = date(2026, 12, 31)
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        await _act(owner, "work")
        now[0] += WORK_SECONDS
        await _act(owner, "leisure")
        story = studio.work
        assert story.complete and story.kind == "journal"
        day[0] += timedelta(days=1)
        await _act(owner, "work")
        assert not studio.work.complete and studio.work.series.story_id == story.id
        single = (await _page(owner, "last"))["article"]
        assert single["text"] == story.content and "related_title" not in single
        now[0] += WORK_SECONDS
        finished = await _act(owner, "leisure")
        illustration = studio.work
        ending = hobby_series_art.ending(illustration.series)
        assert ending and ending not in repr(finished)
        first = (await _page(owner, "first", reader="A"))["article"]
        assert first["text"] == story.content and first["related_title"] == illustration.title
        for _ in range(10):
            await _page(owner, "last", reader="B")
        second = (await _page(owner, "related", first["key"], reader="A"))["article"]
        assert second["text"] == ending and second["kind"] == "cover"
        assert base64.b64decode(second["image"].split(",")[1]).decode() == illustration.content
        assert second["related_title"] == story.title
        assert "article" not in await _act(owner, "sync")
    finally:
        await owner.aclose()


@pytest.mark.parametrize("field", ["title", "content"])
@pytest.mark.parametrize("damage", ["damaged", b"\xe4\xbd"])
async def test_album_opens_past_a_damaged_last_story_on_first_sync(pages, field, damage):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        book = HobbyLedger(*studio.identity)
        first, last = _standalone(book), _standalone(book)
        with book._db(write=True) as db:
            if field == "title":
                db.execute("UPDATE works SET title=CAST(? AS TEXT) WHERE id=?", (damage, last.id))
            else:
                db.execute("UPDATE works SET content=CAST(? AS TEXT) WHERE id=?", (damage, last.id))
        before = book.path.read_bytes()
        assert (await _act(owner, "sync"))["can_browse_album"]
        page = (await _page(owner, "last"))["article"]
        assert page == dict(kind="unavailable", key=page["key"], position=2, total=2)
        previous = (await _page(owner, "prev", page["key"]))["article"]
        assert previous["text"] == first.content
        again = (await _page(owner, "next", previous["key"]))["article"]
        assert again == {**page, "key": again["key"]}
        assert book.path.read_bytes() == before
    finally:
        await owner.aclose()


@pytest.mark.parametrize("late_receipt", [False, True])
@pytest.mark.parametrize("broken", ["illustration", "story"])
async def test_unreadable_page_keeps_its_place_without_ending_cover_feedback(pages, monkeypatch, late_receipt, broken):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        book = HobbyLedger(*studio.identity)
        if broken == "illustration":
            day = date(2026, 12, 16)
            story = _finish(book, book.visit(day, life=True, disposition="restful"))
            missing = _finish(book, book.visit(day + timedelta(days=1), life=True, disposition="playful"))
            assert missing.series.story_id == story.id
        else:
            story, missing = _standalone(book), _standalone(book)
            _finish(book, book.visit(DAY, choice="cover", life=True))
        await _act(owner, "sync")
        card = await _act(owner, "show_work")
        if not late_receipt:
            await _act(owner, "opened", request_id=card["request_id"])
            assert studio._shown
        with book._db(write=True) as db:
            if broken == "illustration":
                db.execute("UPDATE hobby_series SET witness='damaged'")
            else:
                db.execute("UPDATE works SET content='damaged' WHERE id=?", (missing.id,))
        before = book.path.read_bytes()
        latest = await _page(owner, "last", reader="A")
        assert latest["result"] == "ok"
        page = latest["article"]
        assert page == dict(kind="unavailable", key=page["key"], position=2, total=2)
        assert page["key"] not in (story.id, missing.id)
        if late_receipt:
            await _act(owner, "opened", request_id=card["request_id"])
        assert studio._shown
        assert (await _page(owner, "related", page["key"], reader="A"))["result"] == "stale"
        first = (await _page(owner, "prev", page["key"], reader="A"))["article"]
        assert first["text"] == story.content and "related_title" not in first
        assert studio._shown is None
        with monkeypatch.context() as patch:
            patch.setattr(owner.manager.websocket.send_json, "side_effect", [OSError(), None])
            failed = await _page(owner, "next", first["key"], reader="A")
        assert failed["result"] == "unavailable" and "article" not in failed
        retry = (await _page(owner, "next", first["key"], reader="A"))["article"]
        assert retry == {**page, "key": retry["key"]} and retry["key"] != page["key"]
        assert (await _page(owner, "next", first["key"], reader="A"))["result"] == "stale"
        assert book.path.read_bytes() == before
        owner.manager.render_chat_blocks.assert_awaited_once()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("reader", [None, "A"])
async def test_unavailable_album_is_not_empty_and_does_not_spend_the_page_key(pages, reader):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        book = HobbyLedger(*studio.identity)
        _standalone(book)
        last = _standalone(book)
        await _act(owner, "sync")
        key = (await _page(owner, "first", reader=reader))["article"]["key"]
        with closing(sqlite3.connect(book.path)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            for direction, anchor in (("last", None), ("next", key)):
                refused = await _page(owner, direction, anchor, reader=reader)
                assert refused["result"] == "unavailable" and "article" not in refused
        assert (await _page(owner, "next", key, reader=reader))["article"]["text"] == last.content
    finally:
        await owner.aclose()


@pytest.mark.parametrize("reader, direction, error", [
    (None, "next", OSError), ("A", "last", TimeoutError), ("A", "next", None),
])
async def test_undelivered_page_does_not_spend_the_displayed_key(pages, monkeypatch, reader, direction, error):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        book = HobbyLedger(*studio.identity)
        first, last = _standalone(book), _standalone(book)
        await _act(owner, "sync")
        left = (await _page(owner, "first", reader=reader))["article"]["key"]
        right = (await _page(owner, "last", reader="B"))["article"]["key"]
        socket = owner.manager.websocket
        before = len(_frames(socket))
        with monkeypatch.context() as patch:
            if error:
                # Only the replacement fails. An unavailable receipt can still arrive.
                patch.setattr(socket.send_json, "side_effect", [error(), None])
            else:
                page = owner.component("life_surface").page
                patch.setattr(page, "_wait_for_save", AsyncMock(return_value=False))
            await _page(owner, direction, left if direction == "next" else None, reader=reader)
        attempts = _frames(socket)[before:]
        if error:
            assert attempts[0]["article"]["text"] == last.content
        if error is not TimeoutError:
            assert attempts[-1]["result"] == "unavailable" and "article" not in attempts[-1]
        assert (await _page(owner, "prev", right, reader="B"))["article"]["text"] == first.content
        retry = await _page(owner, "next", left, reader=reader)
        assert retry["result"] == "ok" and retry["article"]["text"] == last.content
        assert (await _page(owner, "next", left, reader=reader))["result"] == "stale"
    finally:
        await owner.aclose()


@pytest.mark.parametrize("change", ["disable", "handover"])
async def test_an_album_read_cannot_follow_a_change_of_controller_or_setting(pages, monkeypatch, change):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        _standalone(HobbyLedger(*studio.identity))
        await _act(owner, "sync")
        read_page = hobby_folio.read_page
        loop = asyncio.get_running_loop()

        def changed():
            if change == "disable":
                studio.creation_changed(False)
            else:
                owner.manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="next")

        def read(*args, **kwargs):
            page = read_page(*args, **kwargs)
            assert page
            loop.call_soon_threadsafe(changed)
            return page

        monkeypatch.setattr(hobby_folio, "read_page", read)
        old = owner.manager.websocket
        result = await _act(owner, "show_source", memory_request="in_flight", album="last")
        assert not any("article" in frame for frame in _frames(old))
        if change == "disable":
            assert result["result"] == "stale" and not result["can_browse_album"]
        else:
            assert result is None and not _frames(owner.manager.websocket)
    finally:
        await owner.aclose()


async def test_reading_the_finished_story_preserves_the_one_leisure_discovery(pages):
    open_role, _, now, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        await _act(owner, "choose_journal")
        await _act(owner, "work")
        await _earn(studio, now, WORK_SECONDS)
        await wait_until(lambda: (_frames(owner.manager.websocket)[-1].get("work") or {}).get("complete"))
        surface = owner.component("life_surface")
        assert surface.pending == studio.work.id
        assert (await _page(owner, "last"))["article"]["text"] == studio.work.content
        assert surface.pending == studio.work.id and surface.sent is None
        assert (await _act(owner, "leisure"))["discover"]
        assert not (await _act(owner, "sync"))["discover"]
    finally:
        await owner.aclose()
