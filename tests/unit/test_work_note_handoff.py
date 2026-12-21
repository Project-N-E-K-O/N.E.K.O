"""Bookmark delivery under the real same-role terminal handover protocol."""

import asyncio
import gc
import weakref
from types import SimpleNamespace
from uuid import uuid4

import pytest
from starlette.websockets import WebSocketState

from main_logic.role_runtime import work_note
from main_routers import terminal_control as terminals
from tests.unit.test_terminal_control import _LiveSocket, _settle
from tests.unit.test_work_note_ingress import desk as desk

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
async def windows(desk):
    owner, now = desk
    manager = owner.manager
    name = manager.lanlan_name
    roster = dict(session_id_map={}, session_manager={name: manager})
    a, b = _LiveSocket("A", "A"), _LiveSocket("B", "B")
    a.client_state = b.client_state = WebSocketState.CONNECTED
    manager.websocket = a
    # Use the actual status writer, card renderer and read-only mirror.
    del manager.render_chat_blocks, manager.send_status
    terminals.reset_for_tests()
    try:
        first = terminals.admit(name, a, uuid4(), **roster)
        second = terminals.admit(name, b, uuid4(), **roster)

        async def switch():
            old, new = (first, second) if manager.websocket is a else (second, first)
            assert await terminals._switch(terminals._rosters[name], new, old=old)
            assert manager.websocket is new.websocket

        async def send(text):
            await manager._process_stream_input({
                "input_type": "text", "source": "react-chat-window",
                "request_id": uuid4().hex, "data": text,
            })
            await _settle()

        await send("/neko bookmark save Next step: Compare drafts")
        assert owner.component("work").timer.bookmark is not None
        yield owner, now, a, b, send, switch
    finally:
        await owner.aclose()
        terminals.reset_for_tests()


def cards(socket):
    return [f["blocks"][0]["text"] for f in socket.frames() if f["type"] == "chat_blocks"]


@pytest.mark.parametrize("returned", [False, True])
async def test_old_read_does_not_follow_control_across_translation(windows, monkeypatch, returned):
    owner, _, a, b, send, switch = windows
    original = asyncio.to_thread

    async def translate(fn, *args, **kwargs):
        if fn is work_note._reply and args[1] == "savedText":
            await switch()
            if returned:
                await switch()
        return await original(fn, *args, **kwargs)

    before = cards(a), cards(b)
    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "to_thread", translate)
        await send("/neko bookmark read")
    assert (cards(a), cards(b)) == before
    await send("/neko bookmark read")
    current, reader = (a, b) if returned else (b, a)
    assert "Compare drafts" in cards(current)[-1]
    assert cards(reader) == before[1 if returned else 0]
    owner.manager.session.stream_text.assert_not_awaited()


async def test_private_card_is_not_mirrored_but_ordinary_cards_are(windows):
    owner, _, a, b, send, _ = windows
    await send("/neko bookmark read")
    assert "Compare drafts" in cards(a)[-1]
    await owner.manager.render_chat_blocks([{"type": "text", "text": "Shared"}], source="system")
    await _settle()
    assert cards(b) == ["Shared"]


@pytest.mark.parametrize("returned", [True, False])
async def test_queued_command_cannot_move_to_the_next_grant(windows, returned):
    owner, _, a, b, send, switch = windows
    manager = owner.manager
    manager._pending_input_flush_active = True
    try:
        await manager.stream_data({
            "input_type": "text", "source": "react-chat-window",
            "request_id": uuid4().hex, "data": "/neko bookmark clear",
        })
    finally:
        manager._pending_input_flush_active = False
    assert len(manager.pending_input_data) == 1
    before = cards(a), cards(b)
    await switch()
    if returned:
        await switch()
    await manager._flush_pending_input_data()
    await _settle()
    assert manager.pending_input_data == []
    assert (cards(a), cards(b)) == before
    await send("/neko bookmark read")
    assert "Compare drafts" in cards(a if returned else b)[-1]
    manager.session.stream_text.assert_not_awaited()


@pytest.mark.parametrize("change", ["before", "translating", "returned", "renewed"])
async def test_focus_alert_follows_role_but_bookmark_reservation_does_not(windows, monkeypatch, change):
    owner, now, a, b, send, switch = windows
    work = owner.component("work")
    await send("/neko focus")
    if work._pending is not None:
        await work._pending
    await send("/neko bookmark remind")
    original = asyncio.to_thread

    async def translate(fn, *args, **kwargs):
        if fn is work_note._reply and args[1] == "return":
            await switch()
        return await original(fn, *args, **kwargs)

    if change == "translating":
        monkeypatch.setattr(asyncio, "to_thread", translate)
    else:
        await switch()
        if change == "returned":
            await switch()
        elif change == "renewed":
            await send("/neko bookmark remind")
    now[0] += 1500
    work._elapsed()
    await work._notify
    work._elapsed()
    await _settle()
    current, reader = (a, b) if change == "returned" else (b, a)
    message, = [f["message"] for f in current.frames() if f["type"] == "status"]
    assert "专注结束" in message and ("思路书签" in message) == (change == "renewed")
    assert "Compare drafts" not in message
    assert not any(f["type"] == "status" for f in reader.frames())


async def test_stuck_reservation_requires_the_current_grant(windows):
    owner, _, a, b, send, switch = windows
    await send("/neko bookmark on-stuck")
    await switch()
    await send("我卡住了")
    assert not cards(b)
    owner.manager.session.stream_text.assert_awaited_once()
    await send("/neko bookmark on-stuck")
    await send("我卡住了")
    assert "Compare drafts" in cards(b)[-1]
    assert not owner.component("work").timer.bookmark.on_stuck
    assert all("Compare drafts" not in card for card in cards(a))


@pytest.mark.parametrize("returned", [False, True])
async def test_superseded_bookmark_releases_only_its_own_request(windows, monkeypatch, returned):
    """The new controller can start an avatar reply while the old card is translating."""
    from collections import deque
    from unittest.mock import AsyncMock

    from tests.unit.test_avatar_interaction_payload_contract import _fist_payload
    from tests.unit.test_offline_reply_ownership import _bind_like_lifecycle, _client, _text

    owner, _, a, b, send, switch = windows
    manager = owner.manager
    del manager._send_turn_end_to_frontend
    session = manager.session = _client()
    _bind_like_lifecycle(manager, session)
    manager._recent_avatar_interaction_ids = deque(maxlen=32)
    manager._recent_avatar_interaction_id_set = set()
    manager._avatar_interaction_gate_lock = asyncio.Lock()
    manager._last_avatar_interaction_at = manager._last_avatar_interaction_speak_at = 0
    manager.avatar_interaction_cooldown_ms = manager.avatar_interaction_speak_cooldown_ms = 0
    manager._proactive_write_lock = asyncio.Lock()
    manager._finalize_turn_after_emit = AsyncMock()
    manager.send_avatar_interaction_ack = AsyncMock()
    manager._note_ai_turn = lambda *args, **kwargs: None
    manager._fire_task = asyncio.ensure_future
    await send("/neko bookmark save Draft")
    started, resume = asyncio.Event(), asyncio.Event()
    chunks = []

    async def delta(text, *args, **kwargs):
        chunks.append(text)
        manager._current_ai_turn_text += text

    async def pause():
        started.set()
        await resume.wait()

    session.on_text_delta = delta
    session.script = [[_text("first"), pause, _text("second"), _text("", "stop")]]
    original = asyncio.to_thread
    reading = asyncio.Event()

    async def translate(fn, *args, **kwargs):
        if fn is work_note._reply and args[1] == "savedText":
            reading.set()
            await started.wait()
        return await original(fn, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", translate)
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        old_read = tasks.create_task(manager.stream_data({
            "input_type": "text", "source": "react-chat-window",
            "data": "/neko bookmark read", "request_id": "old",
        }))
        await reading.wait()
        await switch()
        if returned:
            await switch()
        reply = tasks.create_task(manager.handle_avatar_interaction(_fist_payload("poke")))
        await old_read
        resume.set()
    assert "".join(chunks) == "firstsecond"
    assert reply.result()["accepted"]
    assert [f["data"] for f in a.frames() if f.get("request_id") == "old"] == ["turn abandoned"]
    if not returned:
        assert all(f.get("request_id") != "old" for f in b.frames())


@pytest.mark.parametrize("outcome", ["pending", "stuck", "cancel-stuck", "timer"])
async def test_bookmark_does_not_retain_a_departed_connection(outcome):
    manager = SimpleNamespace(websocket=_LiveSocket(), session=object())
    manager.websocket._neko_action_scope = "initial"
    previous = weakref.ref(manager.websocket)
    interval = SimpleNamespace(phase="focus", revision=1)
    timer = SimpleNamespace(interval=lambda: interval, remind=True)
    work = SimpleNamespace(owner=SimpleNamespace(manager=manager), timer=timer, clock=lambda: 0, mode="work")
    note = timer.bookmark = work_note.Bookmark(work, "Next step: Compare drafts")
    try:
        if outcome == "timer":
            note.answer(work, "remind")
            assert work_note.take_reminder(work, work_note.reminder(work, interval))
        else:
            note.answer(work, "on-stuck")
            if outcome != "pending":
                note.answer(work, outcome)
        assert note.has_reminders() == (outcome == "pending")
        manager.websocket = _LiveSocket()
        gc.collect()
        assert previous() is None
    finally:
        note.close()
