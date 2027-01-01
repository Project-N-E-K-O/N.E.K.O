"""Controller actions only, using the ordinary role, desk, ledger and page protocol."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import install_work, life_surface
from tests.support.loop_waits import wait_until
from tests.unit.test_installed_life import _locked_book, desk  # noqa: F401
from tests.unit.test_installed_work import _say
from utils import preferences


def _frames(socket):
    return [call.args[0] for call in socket.send_json.await_args_list
            if call.args[0].get("type") == "life_surface"]


async def _act(owner, op, *, socket=None, revision=None, **fields):
    socket = socket or owner.manager.websocket
    frames = _frames(socket)
    if op != "sync" and revision is None:
        revision = frames[-1]["revision"]
    await life_surface.handle(owner.manager, socket, {
        "action": "life_surface", "op": op, "revision": revision, **fields,
    })
    after = _frames(socket)
    if len(after) == len(frames):
        return None
    return after[-1]


@pytest.fixture
def pages(desk, monkeypatch):
    open_role, settings, now, day = desk
    monkeypatch.setattr(preferences, "aload_global_conversation_settings_snapshot", AsyncMock(
        return_value=SimpleNamespace(revision=1, settings=settings),
    ))
    return open_role, settings, now, day


async def test_leisure_page_retains_draft_after_a_failed_chat_preference(pages, monkeypatch):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        await _act(owner, "choose_cover")
        before = await _act(owner, "leisure")
        book = HobbyLedger(*studio.identity, create=False)
        with _locked_book(book, monkeypatch):
            result = _say(owner, "/neko cover blue")
            await studio.settle()
        assert not book.preferences() and "unavailable" in result()
        assert studio.work == book.read() and not studio.working
        assert _frames(owner.manager.websocket)[-1]["work"] == before["work"]
    finally:
        await owner.aclose()


async def test_work_to_leisure_distinguishes_sent_displayed_opened_and_feedback(pages):
    open_role, _, now, _ = pages
    owner, studio = open_role()
    mgr = owner.manager
    try:
        initial = await _act(owner, "sync")
        assert initial["mode"] is None and not initial["work"]
        active = await _act(owner, "work")
        assert active["working"] and active["work"]["stage"] == 1
        cover = await _act(owner, "choose_cover")
        assert cover["work"]["kind"] == "cover" and cover["working"]
        now[0] += 2700
        idle = await _act(owner, "leisure")
        assert idle["discover"] and not idle["working"] and idle["work"]["complete"]
        mgr.render_chat_blocks.assert_not_awaited()
        mgr.send_status.assert_not_awaited()
        assert owner.input_revision == 0
        state = owner.component("life_surface")
        assert state.sent == studio.work.id and state.displayed is state.opened is None
        assert not (await _act(owner, "sync"))["discover"]
        assert not await _act(owner, "displayed", revision=cover["revision"])
        assert state.displayed is None
        assert not await _act(owner, "displayed")
        assert state.displayed == state.sent
        receipt = await _act(owner, "show_work")
        card = mgr.render_chat_blocks.await_args
        assert card.kwargs["source"] == "system" and card.args[0][0]["type"] == "image"
        assert card.kwargs["request_id"] == receipt["request_id"]
        assert studio._shown is state.opened is None
        await _act(owner, "opened", request_id="hobby:life:other")
        assert studio._shown is state.opened is None
        await _act(owner, "opened", request_id=receipt["request_id"])
        assert studio._shown and state.opened == receipt["request_id"]
        book = await _act(owner, "show_book")
        assert mgr.render_chat_blocks.await_args.args[0][0]["type"] == "text"
        await _act(owner, "opened", request_id=book["request_id"])
        assert studio._shown is None
        assert sum(f["discover"] for f in _frames(mgr.websocket)) == 1
    finally:
        await owner.aclose()


@pytest.mark.parametrize("slow", [False, True])
async def test_sync_briefly_joins_a_visit_started_in_chat_without_cancelling_it(pages, monkeypatch, slow):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    entered, release = asyncio.Event(), asyncio.Event()
    selected = install_work.selected

    async def hold_visit(feature):
        if feature == "hobbies":
            entered.set()
            await release.wait()
        return await selected(feature)

    try:
        await _act(owner, "sync")
        monkeypatch.setattr(install_work, "selected", hold_visit)
        _say(owner, "/neko work")
        await wait_until(entered.is_set)
        writer = studio._worker
        if not slow:
            asyncio.get_running_loop().call_soon(release.set)
        # Check the actual deadline without timing a busy CI machine.
        timeout = Mock(wraps=asyncio.timeout)
        with monkeypatch.context() as patch:
            patch.setattr(asyncio, "timeout", timeout)
            frame = await asyncio.wait_for(_act(owner, "sync"), 2)
        if slow:
            timeout.assert_any_call(0.25)
            assert frame["result"] == "unavailable" and not writer.done()
            release.set()
            await writer
            await wait_until(lambda: _frames(owner.manager.websocket)[-1]["working"])
        else:
            assert frame["result"] == "ok" and frame["working"] and frame["work"]
        assert studio.working and not studio.writing
    finally:
        release.set()
        await owner.aclose()


async def test_leisure_cancels_the_visit_without_holding_the_page_for_a_slow_credit(pages, monkeypatch):
    open_role, _, now, _ = pages
    owner, studio = open_role()
    entered, release = asyncio.Event(), asyncio.Event()
    perform = studio._perform

    async def hold_credit(change):
        if change.command == "credit":
            entered.set()
            await release.wait()
        await perform(change)

    try:
        await _act(owner, "sync")
        await _act(owner, "work")
        draft = studio.work.id
        ledger = HobbyLedger(*studio.identity, create=False)
        monkeypatch.setattr(studio, "_perform", hold_credit)
        now[0] += 60
        _say(owner, "/neko leisure")
        await wait_until(entered.is_set)
        writer = studio._worker
        _say(owner, "/neko work")
        assert studio.has_queued_visit and studio.pending_seconds() == 60

        timeout = Mock(wraps=asyncio.timeout)
        with monkeypatch.context() as patch:
            patch.setattr(asyncio, "timeout", timeout)
            frame = await asyncio.wait_for(_act(owner, "leisure"), 2)
        timeout.assert_any_call(0.25)
        assert frame["op"] == "leisure" and frame["result"] == "unavailable"
        assert frame["mode"] == "leisure" and not frame["working"]
        assert not writer.done() and not owner.component("life_surface").page.lock.locked()
        assert ledger.read(draft).seconds == 0

        now[0] += 90
        release.set()
        await writer
        await wait_until(lambda: _frames(owner.manager.websocket)[-1]["work"] is not None)
        assert ledger.read(draft).seconds == 60 and len(ledger.shelf()) == 1
        assert not studio.working and not studio.writing and studio._timer is None
    finally:
        release.set()
        await owner.aclose()


async def test_quiet_skips_discovery_and_reconnect_does_not_repeat_it(pages):
    open_role, _, now, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        await _act(owner, "work")
        studio.desk.control("quiet", True)
        now[0] += 2700
        assert not (await _act(owner, "leisure"))["discover"]
        studio.desk.control("quiet", False)
        owner.manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="new")
        view = await _act(owner, "sync")
        assert view["work"]["complete"] and not view["discover"]
        assert owner.component("life_surface").sent is None
        assert not (await _act(owner, "show_work"))["discover"]
    finally:
        await owner.aclose()


async def test_role_scope_and_revision_guard_all_naming_actions(pages):
    open_role, _, _, day = pages
    a, studio = open_role()
    b, other = open_role("b")
    try:
        a0, b0 = await asyncio.gather(_act(a, "sync"), _act(b, "sync"))
        assert a0["revision"] != b0["revision"]
        assert (await _act(a, "work", revision=b0["revision"]))["result"] == "stale"
        first = await _act(a, "choose_cover")
        assert first["can_reserve"] and not first["working"]
        booked = await _act(a, "reserve")
        assert booked["reserved_for"] == (day[0] + timedelta(days=1)).isoformat()
        assert booked["can_postpone"] and not booked["can_reschedule"]
        later = await _act(a, "postpone")
        assert later["reserved_for"] == (day[0] + timedelta(days=2)).isoformat()
        assert (await _act(a, "postpone", revision=booked["revision"]))["result"] == "stale"
        assert other.work is None and not (await _act(b, "sync"))["reserved_for"]
        assert not (await _act(a, "choose_journal"))["working"]
        original = studio.settled_agenda().naming_cover
        await _act(a, "show_reserved")
        assert a.manager.render_chat_blocks.await_args.args[0][0]["alt"] == original.title
        previous = a.manager.websocket
        current = a.manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="transfer")
        current_view = await _act(a, "sync")
        assert current_view["reserved_for"] == later["reserved_for"]
        assert await _act(a, "cancel", socket=previous) is None
        assert (await _act(a, "cancel", revision=later["revision"]))["result"] == "stale"
        assert studio.settled_agenda().naming_cover == original
        current._neko_action_scope = "transferred-again"
        assert await _act(a, "cancel") is None
        await _act(a, "sync")
        assert not (await _act(a, "cancel"))["reserved_for"]
    finally:
        await asyncio.gather(a.aclose(), b.aclose())


async def test_original_in_flight_never_crosses_controller_handoff(pages, monkeypatch):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        await _act(owner, "choose_journal")
        card = studio.card

        def transfer(op):
            result = card(op)
            owner.manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="new")
            return result

        monkeypatch.setattr(studio, "card", transfer)
        assert await _act(owner, "show_work") is None
        owner.manager.render_chat_blocks.assert_not_awaited()
        assert not _frames(owner.manager.websocket)
        assert owner.component("life_surface").opened is None
    finally:
        await owner.aclose()


async def test_disconnected_failure_notice_does_not_replay_the_action(pages, monkeypatch):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        view = await _act(owner, "choose_journal")
        card = Mock(side_effect=OSError)
        monkeypatch.setattr(studio, "card", card)
        send = AsyncMock(side_effect=ConnectionError)
        monkeypatch.setattr(owner.manager.websocket, "send_json", send)
        await _act(owner, "show_work", revision=view["revision"])
        card.assert_called_once_with("show_work")
        send.assert_awaited_once()
        assert send.await_args.args[0]["result"] == "unavailable"
        assert owner.component("life_surface").opened is None
    finally:
        await owner.aclose()


async def test_overnight_sync_keeps_the_work_key_and_shows_the_named_cover_after_switch(pages):
    open_role, _, now, day = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        day[0] += timedelta(days=1)
        assert (await _act(owner, "work"))["working"]  # No appointment yet.
        await _act(owner, "choose_cover")
        booked = await _act(owner, "reserve")
        now[0] += 2700
        shown = await _act(owner, "leisure")
        assert shown["discover"] and not shown["choices"]
        day[0] += timedelta(days=1)
        fresh = await _act(owner, "sync")
        assert not fresh["discover"] and fresh["work"]["key"] == shown["work"]["key"]
        assert fresh["choices"] and fresh["revision"] != shown["revision"]
        await _act(owner, "displayed", revision=shown["revision"])
        assert owner.component("life_surface").displayed == studio.work.id
        journal = await _act(owner, "choose_journal")
        assert journal["work"]["kind"] == "journal"
        index = int(journal["choices"][0] == booked["reserved_title"])
        assert (await _act(owner, "choose", choice=True))["result"] == "unavailable"
        named = await _act(owner, "choose", choice=index)
        assert named["latest_alias"] == journal["choices"][index] and not named["reserved_for"]
        assert named["work"] == journal["work"]
        assert (await _act(owner, "show_named"))["result"] == "ok"
        block, = owner.manager.render_chat_blocks.await_args.args[0]
        assert block["type"] == "image" and block["alt"] == named["latest_alias"]
        assert studio.work.kind == "journal"
        assert not (await _act(owner, "restore"))["latest_alias"]
        assert (await _act(owner, "show_named"))["result"] == "unavailable"
        owner.manager.render_chat_blocks.assert_awaited_once()
    finally:
        await owner.aclose()


async def test_slow_background_send_is_cancelled_on_replacement_and_retirement(pages):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    gate = asyncio.Event()
    started = asyncio.Event()

    async def stalled(frame):
        if frame["type"] == "life_surface" and not frame.get("op"):
            started.set()
            await gate.wait()

    try:
        for scope in ("first", "second"):
            started.clear()
            owner.manager.websocket = SimpleNamespace(send_json=AsyncMock(side_effect=stalled), _neko_action_scope=scope)
            assert (await _act(owner, "sync"))["result"] == "ok"
            if scope == "second":
                await wait_until(worker.cancelled)
            studio.desk.select("work")
            await studio.settle()
            await wait_until(started.is_set)
            page = owner.component("life_surface").page
            worker = page.worker
            assert worker and not worker.done()
            studio.desk.select("leisure")
            await studio.settle()
            assert page.worker is worker
        await owner.aclose()
        await wait_until(worker.cancelled)
    finally:
        gate.set()
        await owner.aclose()
