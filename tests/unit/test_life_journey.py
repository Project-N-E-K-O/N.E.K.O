"""Exercise a role's actual text ingress, local originals and window receipts offline."""

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from starlette.websockets import WebSocketState

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import life_surface, runtime
from tests.support.loop_waits import wait_until
from tests.unit.test_installed_life import _studio_wall_time
from tests.unit.test_installed_stage import work_clock  # noqa: F401
from tests.unit.test_life_music import _motifs, _play
from tests.unit.test_life_music import cache  # noqa: F401


@pytest.fixture
def window(tmp_path, monkeypatch, work_clock):
    from main_logic import core
    from tests.unit.test_core_game_route_memory_contract import (
        _make_callback_media_manager, _make_offline_session_for_callback_media,
    )
    from utils import preferences

    for key in ("NEKO_ROLE_RUNTIME", "NEKO_HOBBIES", "NEKO_DELIBERATION"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *args: None)
    path = tmp_path / "user_preferences.json"
    monkeypatch.setattr(preferences, "PREFERENCES_FILE", path)
    monkeypatch.setattr(preferences, "_get_active_preferences_path", lambda: path)
    monkeypatch.setattr(preferences, "_get_preferences_write_path", lambda: str(path))
    (tmp_path / preferences.FIRST_WORK_MARKER).touch()
    work_clock.day = date(2026, 12, 17)
    wall_time = _studio_wall_time(lambda: work_clock.day, lambda: work_clock.seconds)

    @asynccontextmanager
    async def open_role(key="a"):
        manager = _make_callback_media_manager(_make_offline_session_for_callback_media())
        manager.lanlan_name = key
        manager.character_basic_config = {
            name: {"_reserved": {"character_uid": name * 32}} for name in ("a", "b")
        }
        manager._config_manager = SimpleNamespace(app_docs_dir=tmp_path)
        manager._start_turn_context = lambda *args, **kwargs: None
        manager.session.stream_text = AsyncMock()
        manager.websocket = SimpleNamespace(
            _neko_action_scope=key, client_state=WebSocketState.CONNECTED,
            query_params={"character_uid": key * 32}, send_json=AsyncMock(),
        )
        owner = runtime.get_runtime(manager)
        try:
            studio = owner.component("life")
            studio.today = lambda: work_clock.day
            studio.wall_time = wall_time
            await _action(owner, "sync")
            yield owner, studio
        finally:
            await owner.aclose()

    return open_role


async def _send_text(owner, text):
    manager = owner.manager
    before = manager.session.stream_text.await_count
    await manager._process_stream_data_internal({"input_type": "text", "data": text})
    await owner.component("life").settle()
    assert manager.session.stream_text.await_count == before + 1


def _frames(owner, kind="life_surface"):
    return [call.args[0] for call in owner.manager.websocket.send_json.await_args_list
            if call.args[0]["type"] == kind]


async def _action(owner, op, **fields):
    manager = owner.manager
    message = {"action": "life_surface", "op": op, **fields}
    before = len(_frames(owner))
    if op != "sync":
        message.setdefault("revision", _frames(owner)[-1]["revision"])
    await life_surface.handle(manager, manager.websocket, message)
    if op in ("opened", "displayed"):
        return None  # The page acknowledges a delivery without requesting another frame.
    reply, = [frame for frame in _frames(owner)[before:] if frame.get("op") == op]
    return reply


async def _open_original(owner, work, op):
    before = len(_frames(owner, "chat_blocks"))
    turns = owner.manager.session.stream_text.await_count
    receipt = await _action(owner, op)
    assert receipt["result"] == "ok"
    card, = _frames(owner, "chat_blocks")[before:]
    assert card["metadata"]["source"] == "system"
    assert card["request_id"] and card["request_id"] == receipt["request_id"]
    image, = card["blocks"]
    assert image["type"] == "image"
    assert base64.b64decode(image["url"].split(",")[1]).decode() == work.content
    await _action(owner, "opened", request_id=card["request_id"], revision=receipt["revision"])
    assert owner.manager.session.stream_text.await_count == turns


@pytest.mark.asyncio
async def test_resume_in_silence_then_open_the_finished_cover_and_change_only_the_next(window, work_clock, cache):
    # Fixed identity/date selects a cover without asking the role to start one.
    async with window() as (owner, studio):
        await _send_text(owner, "/neko prefer palette orange")
        _play(owner, cache, "joyful")
        await _send_text(owner, "一起工作吧")
        first = studio.work
        assert first.kind == "cover" and first.stage == 1
        assert studio.desk.read()["initiative"] == "quiet"
        await wait_until(lambda: _frames(owner)[-1]["working"])
        assert _frames(owner)[-1]["work"]["stage"] == 1
        assert not any(frame["discover"] for frame in _frames(owner))
        work_clock.seconds += 900
    book = HobbyLedger(*studio.identity, create=False)
    draft = book.read(first.id)
    assert draft.seconds == 900 and draft.stage == 2

    work_clock.seconds += 20 * 3600
    work_clock.day += timedelta(days=1)
    async with window() as (owner, studio):
        assert _frames(owner)[-1]["work"]["stage"] == 2
        await _send_text(owner, "一起工作吧")
        assert studio.work == draft
        work_clock.seconds += 1800
        # The regular save can finish an original while the user is still working.
        studio._timer._run()
        await studio.settle()
        await wait_until(lambda: _frames(owner)[-1]["work"]["complete"])
        original = book.read(first.id)
        assert original.complete and original.seconds == 2700 and "#40223b" in original.content
        assert _motifs(original) == {"bars"}
        assert not any(frame["discover"] for frame in _frames(owner))
        await _send_text(owner, "/neko leisure")
        await wait_until(lambda: any(frame["discover"] for frame in _frames(owner)))
        found, = [frame for frame in _frames(owner) if frame["discover"]]
        assert found["mode"] == "leisure" and found["work"]["title"] == original.title
        assert not owner.manager.sent_responses and not _frames(owner, "chat_blocks") and not _frames(owner, "status")
        await _action(owner, "displayed", revision=found["revision"])
        assert not (await _action(owner, "sync"))["discover"]
        await _open_original(owner, original, "show_work")
        await _send_text(owner, "这次标题很好下次用蓝色")
        assert book.preferences() == {"palette": "orange", "next_palette": "blue"}

    async with window() as (owner, studio):
        await _send_text(owner, "/neko leisure")
        assert not (await _action(owner, "sync"))["discover"]
        for paint in ("#142342", "#40223b"):
            work_clock.day += timedelta(days=1)
            await _send_text(owner, "/neko cover")
            await _send_text(owner, "一起工作吧")
            work_clock.seconds += 2700
            await _send_text(owner, "/neko leisure")
            assert studio.work.complete and paint in studio.work.content
            assert book.preferences() == {"palette": "orange"}
        assert book.read(first.id).content == original.content


async def _reserve_pair(owner, studio, clock):
    assert (await _action(owner, "work"))["working"]
    cover = studio.work
    clock.seconds += 120
    assert (await _action(owner, "choose_journal"))["work"]["kind"] == "journal"
    journal = studio.work
    clock.seconds += 300
    assert (await _action(owner, "leisure"))["can_reserve"]
    reserved = await _action(owner, "reserve")
    assert reserved["reserved_for"] == "2026-12-18" and reserved["choices"] is None
    assert reserved["reserved_title"] == cover.title
    owner.manager.session.stream_text.assert_not_awaited()
    return cover, journal


@pytest.mark.asyncio
async def test_naming_stays_with_the_original_across_roles_days_and_new_drafts(window, work_clock):
    async with window("a") as (owner, studio), window("b") as (other, peer):
        cover, journal = await _reserve_pair(owner, studio, work_clock)
        plan = (await _action(owner, "compare"))["plan"]
        assert plan["status"] == "local" and plan["next"] == "cover_layout"
        assert (plan["cover_needed_s"], plan["journal_needed_s"]) == (780, 600)
        assert studio.work.id == journal.id

        separate = await _action(other, "choose_cover")
        assert separate["lanlan_name"] == "b" and separate["reserved_for"] is None
        assert separate["plan"] is None and peer.work.id != cover.id
        assert peer.settled_agenda().naming_cover is None
        assert studio.settled_agenda().naming_cover.id == cover.id

    work_clock.day += timedelta(days=1)
    async with window() as (owner, studio):
        due = _frames(owner)[-1]
        assert due["can_reschedule"] and len(due["choices"]) == 2
        assert (await _action(owner, "compare"))["plan"]["next"] == "name_together"
        later = await _action(owner, "reschedule")
        assert later["reserved_for"] == "2026-12-19" and later["choices"] is None
        # A late response to Friday's choice must not name Saturday's cover.
        stale = await _action(owner, "choose", choice=0, revision=due["revision"])
        assert stale["result"] == "stale"
        assert studio.settled_agenda().latest_alias is None
        assert studio.settled_agenda().naming_day == date(2026, 12, 19)

        await _send_text(owner, "/neko cover")
        await _send_text(owner, "一起工作吧")
        work_clock.seconds += 2580
        await _send_text(owner, "/neko leisure")
        original = studio.work
        assert original.complete and original.id == cover.id
        await _send_text(owner, "/neko cover")
        newer = studio.work
        assert newer.id != original.id and not newer.complete

    work_clock.day += timedelta(days=1)
    async with window() as (owner, studio):
        due = _frames(owner)[-1]
        assert due["reserved_title"] == original.title and due["work"]["title"] == newer.title
        await _open_original(owner, original, "show_reserved")
        chosen = await _action(owner, "choose", choice=1)
        assert chosen["latest_alias"] == due["choices"][1] and chosen["reserved_for"] is None
        assert studio.settled_agenda().latest_named.id == original.id
        book = HobbyLedger(*studio.identity, create=False)
        assert book.read(original.id).content == original.content
        assert book.read(journal.id).seconds == 300 and book.read(newer.id).seconds == 0

    async with window() as (owner, studio):
        assert _frames(owner)[-1]["latest_alias"] == chosen["latest_alias"]
        assert (await _action(owner, "reserve"))["reserved_title"] == newer.title
        # Restoring the old title must not drop the new appointment.
        restored = await _action(owner, "restore")
        assert restored["latest_alias"] is None and restored["reserved_title"] == newer.title
        assert (await _action(owner, "cancel"))["reserved_for"] is None
        assert book.read(original.id).content == original.content
        assert book.read_agenda().naming_cover is None


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["cancel_and_rebook", "postpone"])
async def test_late_review_cannot_follow_a_changed_commitment(window, work_clock, monkeypatch, change):
    from main_logic.role_runtime import resources, settings
    from tests.unit.test_role_supervisor import collect, reply

    started, release, returned = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def delayed(question, facts):
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            # Simulate a provider that delivers after the replacement is committed.
            await release.wait()
        returned.set()
        return reply(question, facts)

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_DELIBERATION", "1")
    monkeypatch.setenv("NEKO_DELIBERATION_LIMIT", "12")
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    monkeypatch.setattr(settings, "configured_reasoner", lambda: delayed)
    async with window() as (owner, studio):
        cover, _ = await _reserve_pair(owner, studio, work_clock)
        assert (await _action(owner, "review"))["plan"]["status"] == "pending"
        await wait_until(started.is_set)
        try:
            if change == "postpone":
                assert (await _action(owner, "postpone"))["reserved_for"] == "2026-12-19"
            else:
                assert (await _action(owner, "cancel"))["plan"] is None
                assert (await _action(owner, "reserve"))["reserved_for"] == "2026-12-18"
        finally:
            release.set()
        await wait_until(returned.is_set)
        await collect(owner.component("reviews"))
        current = await _action(owner, "compare")
        assert current["plan"]["status"] == "available"
        assert current["plan"]["next"] == ("journal" if change == "postpone" else "cover_layout")
        assert studio.settled_agenda().naming_cover.id == cover.id
        assert not any((frame["plan"] or {}).get("advice") for frame in _frames(owner))
        assert not _frames(owner, "chat_blocks") and not owner.manager.sent_responses
        owner.manager.session.stream_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_old_profile_without_a_hobby_choice_stays_off(tmp_path, window, work_clock):
    from utils import preferences

    path = tmp_path / "user_preferences.json"
    saved = json.dumps([{"model_path": preferences.GLOBAL_CONVERSATION_KEY, "userLanguage": "zh-CN"}])
    path.write_text(saved, encoding="utf-8")
    async with window() as (owner, studio):
        await _send_text(owner, "一起工作吧")
        assert studio.desk.mode == "work"
        work_clock.seconds += 2700
        await _send_text(owner, "/neko leisure")
        assert studio.work is None and not _frames(owner, "chat_blocks")
        assert all(frame["creation_enabled"] is False and not frame["work"] and not frame["discover"]
                   for frame in _frames(owner))
    assert not HobbyLedger(*studio.identity, create=False).path.exists()
    assert path.read_text(encoding="utf-8") == saved


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", [
    "first", "start_before_ack", "sent_only", "ended", "ended_before_ack", "switched", "next_draft", "other_input",
])
async def test_opened_cover_before_chat_is_for_the_first_adjacent_input_only(window, work_clock, boundary):
    async with window() as (owner, studio):
        manager = owner.manager
        chat, manager.session = manager.session, None
        manager._session_generation = 0
        assert (await _action(owner, "work"))["working"]
        work_clock.seconds += 2700
        assert (await _action(owner, "leisure"))["discover"]
        receipt = await _action(owner, "show_work")
        card, = _frames(owner, "chat_blocks")
        assert card["request_id"] == receipt["request_id"] and card["blocks"][0]["type"] == "image"
        if boundary == "start_before_ack":
            manager.session = chat
            manager._session_generation += 1
        if boundary not in ("sent_only", "ended_before_ack"):
            await _action(owner, "opened", request_id=card["request_id"], revision=receipt["revision"])
        assert owner.input_revision == 0
        if boundary in ("ended", "ended_before_ack"):
            previous = manager.session = object()
            manager._session_generation += 1
            manager.session = None
            runtime.session_ended(manager, previous)
            if boundary == "ended_before_ack":
                await _action(owner, "opened", request_id=card["request_id"], revision=receipt["revision"])
        elif boundary == "switched":
            manager.websocket._neko_action_scope = "other-window"
        elif boundary == "next_draft":
            assert (await _action(owner, "choose_journal"))["result"] == "ok"

        if manager.session is None:
            manager.session = chat
            manager._session_generation += 1
        if boundary == "other_input":
            await _send_text(owner, "今天过得怎么样？")
        await _send_text(owner, "这次标题很好下次用蓝色")
        expected = {"next_palette": "blue"} if boundary in ("first", "start_before_ack") else {}
        assert HobbyLedger(*studio.identity, create=False).preferences() == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("already_open", [False, True])
@pytest.mark.parametrize("outcome", ["read_failed", "render_failed", "displayed"])
async def test_book_replaces_cover_feedback_only_after_delivery(window, work_clock, monkeypatch, already_open, outcome):
    async with window() as (owner, studio):
        assert (await _action(owner, "work"))["working"]
        work_clock.seconds += 2700
        assert (await _action(owner, "leisure"))["discover"]
        cover = await _action(owner, "show_work")
        assert cover["result"] == "ok" and _frames(owner, "chat_blocks")[-1]["blocks"][0]["type"] == "image"
        if already_open:
            await _action(owner, "opened", request_id=cover["request_id"], revision=cover["revision"])

        with monkeypatch.context() as patch:
            if outcome == "read_failed":
                patch.setattr(studio, "card", Mock(side_effect=OSError("album unavailable")))
            elif outcome == "render_failed":
                patch.setattr(owner.manager, "render_chat_blocks", AsyncMock(return_value=False))
            book = await _action(owner, "show_book")
        assert book["revision"] == cover["revision"]
        assert book["result"] == ("ok" if outcome == "displayed" else "unavailable")
        if not already_open:
            await _action(owner, "opened", request_id=cover["request_id"], revision=cover["revision"])

        await _send_text(owner, "这次标题很好下次用蓝色")
        expected = {} if outcome == "displayed" else {"next_palette": "blue"}
        assert HobbyLedger(*studio.identity, create=False).preferences() == expected


@pytest.mark.asyncio
async def test_book_delivery_is_not_a_receipt_for_an_unrelated_save(window, work_clock, monkeypatch):
    async with window() as (owner, studio):
        assert (await _action(owner, "work"))["working"]
        render = owner.manager.render_chat_blocks

        async def send_then_save(*args, **kwargs):
            sent = await render(*args, **kwargs)
            work_clock.seconds += 90
            studio._checkpoint()
            assert studio.writing
            return sent

        monkeypatch.setattr(owner.manager, "render_chat_blocks", send_then_save)
        reply = await _action(owner, "show_book")
        assert reply["result"] == "ok" and "request_id" not in reply
        assert len(_frames(owner, "chat_blocks")) == 1
        await studio.settle()
        assert studio.work.seconds == 90
        assert owner.component("life_surface").page.card is None


@pytest.mark.asyncio
async def test_delivered_book_retires_old_cover_even_when_the_desk_changes_during_send(window, work_clock, monkeypatch):
    async with window() as (owner, studio):
        assert (await _action(owner, "work"))["working"]
        work_clock.seconds += 2700
        assert (await _action(owner, "leisure"))["discover"]
        await _open_original(owner, studio.work, "show_work")
        render = owner.manager.render_chat_blocks

        async def send_then_change_mode(*args, **kwargs):
            sent = await render(*args, **kwargs)
            studio.desk.select("work")
            return sent

        monkeypatch.setattr(owner.manager, "render_chat_blocks", send_then_change_mode)
        reply = await _action(owner, "show_book")
        assert len(_frames(owner, "chat_blocks")) == 2
        assert reply["mode"] == "work" and "request_id" not in reply
        assert reply["result"] == "ok"
        await studio.settle()
        await _send_text(owner, "这次标题很好下次用蓝色")
        assert HobbyLedger(*studio.identity, create=False).preferences() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["choose_journal", "work", "sync"])
async def test_only_passive_window_updates_preserve_feedback_on_an_opened_cover(window, work_clock, op):
    async with window() as (owner, studio):
        assert (await _action(owner, "work"))["working"]
        work_clock.seconds += 2700
        found = await _action(owner, "leisure")
        assert found["discover"] and studio.work.complete
        await _open_original(owner, studio.work, "show_work")

        # A late badge receipt and ordinary refresh are not user requests.
        await _action(owner, "displayed", revision=found["revision"])
        assert (await _action(owner, op))["result"] == "ok"
        await _send_text(owner, "这次标题很好下次用蓝色")
        expected = {"next_palette": "blue"} if op == "sync" else {}
        assert HobbyLedger(*studio.identity, create=False).preferences() == expected
