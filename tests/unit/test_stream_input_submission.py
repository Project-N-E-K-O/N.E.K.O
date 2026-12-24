"""Dispatch ownership at realtime completion and text submission boundaries."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import core
from tests.unit.test_stream_reply_handoff import _message, chat  # noqa: F401

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.mark.parametrize("successor", ["none", "injection", "input", "output", "speech"])
async def test_game_waiting_for_tts_distinguishes_response_done_from_takeover(chat, successor):
    session = object.__new__(core.OmniRealtimeClient)
    chat.session = session
    session._has_server_vad = False
    session._current_turn_host_id = chat.current_speech_id
    session.get_host_turn_id = chat.read_current_speech_id
    session.on_response_done = AsyncMock()
    session.on_sid_rotate = chat.rotate_speech_id_for_response_done
    session._connection_generation = 1
    entered = asyncio.Event()
    land = chat._let_tts_interrupt_land

    async def ack(*args, **kwargs):
        await land(*args, **kwargs)
        entered.set()

    chat._let_tts_interrupt_land = ack
    async with asyncio.TaskGroup() as tasks:
        async with chat.tts_cache_lock:
            tasks.create_task(chat.stream_data(_message(chat, "game")))
            await asyncio.wait_for(entered.wait(), timeout=3)
            if successor == "injection":
                await chat.rotate_speech_id_for_response_done()
            else:
                await session._notify_turn_finished()
                session.on_response_done.assert_awaited_once()
                if successor == "input":
                    session._note_voice_handoff_input_open()
                if successor == "output":
                    session._is_responding = True
                if successor == "speech":
                    chat.tts_pending_chunks.append((chat.current_speech_id, "new"))

    assert chat.current_speech_id != "old-speech"
    assert chat._toolkit_turn_lineage(chat.current_speech_id) == [chat.current_speech_id]
    chat.send_status.assert_not_awaited()
    if successor == "none":
        chat._send_turn_abandoned.assert_not_awaited()
        chat._emit_agent_callback_turn_end.assert_awaited_once_with("old")
        chat._push_mini_game_magic_command_launch.assert_awaited_once_with("watch-together")
        assert chat.user_activity == ["old-speech"]
    else:
        chat._send_turn_abandoned.assert_awaited_once_with("old")
        chat._emit_agent_callback_turn_end.assert_not_awaited()
        chat._push_mini_game_magic_command_launch.assert_not_awaited()
        assert not chat.user_activity
        if successor == "speech":
            assert chat.tts_pending_chunks == [(chat.current_speech_id, "new")]


@pytest.mark.parametrize("first_progress", ["waiting_for_tts", "preparing", "submitted"])
async def test_two_texts_interrupting_the_same_speech_keep_the_newer_request(monkeypatch, first_progress):
    from tests.unit.test_offline_reply_ownership import _system, _text, _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    del manager.send_character_response
    session.on_text_delta = manager.handle_text_data
    manager.use_tts = True
    manager.tts_pending_chunks.append(("old-speech", "old"))
    expected = ["A", "B"] if first_progress == "submitted" else ["B"]
    session.script = [[_text("answer " + t), _text("", "stop")] for t in expected]
    waiting = asyncio.Queue()
    preparing, resume = asyncio.Event(), asyncio.Event()
    land = manager._let_tts_interrupt_land

    async def wait_for_old_speech(*args, **kwargs):
        await land(*args, **kwargs)
        if manager.current_speech_id == "old-speech":
            release = asyncio.Event()
            waiting.put_nowait(release)
            await release.wait()

    async def decide(text):
        if text == "A" and first_progress == "preparing":
            preparing.set()
            await resume.wait()
        return False

    manager._start_turn_context = Mock(return_value=None)
    manager._let_tts_interrupt_land = wait_for_old_speech
    manager._focus_inline_decision = decide
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        first = tasks.create_task(manager.stream_data({"input_type": "text", "data": "A", "request_id": "req-A"}))
        release_first = await waiting.get()
        second = tasks.create_task(manager.stream_data({"input_type": "text", "data": "B", "request_id": "req-B"}))
        release_second = await waiting.get()
        if first_progress != "waiting_for_tts":
            release_first.set()
            if first_progress == "submitted":
                await first
            else:
                await preparing.wait()
        before_second = manager.current_speech_id
        release_second.set()
        await second
        second_sid = manager.current_speech_id
        release_first.set()
        resume.set()

    transcripts = [m["data"] for m in manager.sync_message_queue.messages if m["type"] == "user"]
    assert [(m["data"], m["request_id"]) for m in transcripts] == [(t, "req-" + t) for t in expected]
    frames = [m for m in manager.websocket.sent if m["type"] == "assistant_response"]
    assert [m["request_id"] for m in frames if m["isNewMessage"]] == ["req-" + t for t in expected]
    assert manager.current_speech_id == second_sid != before_second
    assert "".join(m["text"] for m in frames if m["turn_id"] == second_sid) == "answer B"
    assert {sid for sid, _ in manager.tts_pending_chunks} == {second_sid}
    assert "".join(text for _, text in manager.tts_pending_chunks) == "answer B"
    assert manager.user_activity[-1] == before_second
    notices = [("turn end", "req-" + t) for t in expected]
    if first_progress != "submitted":
        notices.append(("turn abandoned", "req-A"))
    assert [(m["data"], m["request_id"]) for m in _system(manager)] == notices
    assert manager._active_text_request_id is None
    assert manager._open_reply_turn is None


@pytest.mark.parametrize("standalone", [False, True])
async def test_manual_photo_waits_for_its_consumer_without_reordering_text(monkeypatch, standalone):
    from main_routers import websocket_router as router
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _system, _text, _wire_text_path

    session, manager, notes = _wire_text_path(monkeypatch)
    manager._start_turn_context = Mock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    session.script = [[_text("answer B"), _text("", "stop")]]
    validating, release = asyncio.Event(), asyncio.Event()

    async def validate(data):
        validating.set()
        await release.wait()
        return data

    monkeypatch.setattr(core, "process_screen_data", validate)
    first = {"request_id": "A", "_attachment_request_id": "socket:A"}
    photo = {"input_type": "screen", "data": _png_b64(16, 16)}
    photo.update({"input_kind": "image_only"} if standalone else first)
    second = {"input_type": "text", "data": "B", "request_id": "B", "_attachment_request_id": "socket:B"}
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        monkeypatch.setattr(router, "_fire_task", tasks.create_task)
        assert await router._queue_visual_input(manager, photo)
        await validating.wait()
        if standalone:
            assert await router._queue_visual_input(manager, second)
        else:
            assert await router._queue_visual_input(manager, {**first, "input_type": "text", "data": "A"})
            assert not await router._queue_visual_input(manager, second)
            await tasks.create_task(manager.stream_data(second))
            assert notes == ["answer B"]
        release.set()

    assert len(session.requests) == 1
    expected = [("turn end", "B")]
    if standalone:
        assert [_decode(img).size for img in _attached_b64(session.requests)] == [(16, 16)]
    else:
        assert session.requests[0][-1].content == "B"
        expected.append(("turn abandoned", "A"))
    assert [(m["data"], m["request_id"]) for m in _system(manager)] == expected
    assert not session._pending_images and not manager._request_staged_images


@pytest.mark.parametrize("takeover", ["voice", "close"])
@pytest.mark.parametrize("bound", [False, True])
async def test_retired_text_stops_waiting_for_a_shared_photo(monkeypatch, takeover, bound):
    from main_routers import websocket_router as router
    from tests.unit.test_core_game_route_memory_contract import _FakeConnectedWebSocket
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _bind_like_lifecycle, _client, _drain, _text, _wire_text_path

    old, manager, _ = _wire_text_path(monkeypatch)
    old.close = AsyncMock()
    manager._register_connection(old)
    source = manager.websocket
    shared = _png_b64(16, 16)
    validating, release = asyncio.Event(), asyncio.Event()

    async def validate(data):
        if data == shared:
            validating.set()
            await release.wait()
        return data

    monkeypatch.setattr(core, "process_screen_data", validate)
    owner = {"request_id": "A", "_attachment_request_id": "old:A"}
    if bound:
        await manager.stream_data({**owner, "input_type": "user_image", "data": _png_b64(24, 24)})
        assert len(old._pending_images) == 1

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        monkeypatch.setattr(router, "_fire_task", tasks.create_task)
        assert await router._queue_visual_input(manager, {
            "input_type": "screen", "input_kind": "image_only", "request_id": "photo", "data": shared,
        })
        await validating.wait()
        assert await router._queue_visual_input(manager, {**owner, "input_type": "text", "data": "A"})
        await asyncio.sleep(0)  # Reserve A's input order and suspend on the photo.
        manager.websocket = _FakeConnectedWebSocket()
        if takeover == "voice":
            manager.reply_turn_coordinator.release_text_for_voice()
        else:
            await manager._close_owned_session(old)
            old.close.assert_awaited_once()
        await _drain()
        before_release = list(source.sent)
        if takeover == "close":
            manager.session = _client()
            _bind_like_lifecycle(manager, manager.session)
        release.set()

    assert not manager.websocket.sent and not old.requests
    assert old._pending_images == ([shared] if takeover == "voice" else [])
    current = manager.session
    current.script = [[_text("ok"), _text("", "stop")]]
    await manager.stream_data({"input_type": "text", "request_id": "B", "data": "B"})
    assert len(current.requests) == 1
    if takeover == "voice":
        assert [_decode(image).width for image in _attached_b64(current.requests)] == [16]
    else:
        assert current.requests[0][-1].content == "B"
    assert not current._pending_images and not manager._request_staged_images
    assert before_release == source.sent == [{"type": "system", "data": "turn abandoned", "request_id": "A"}]


@pytest.mark.parametrize("fresh_bound", [False, True])
@pytest.mark.parametrize(("slow_kind", "replace_socket"), [
    ("screen", False), ("screen", True), ("camera", True),
    ("user_image", False), ("avatar_drop_image", True),
])
async def test_swapped_photo_caption_abandons_only_the_old_input(
    monkeypatch, slow_kind, replace_socket, fresh_bound,
):
    from main_routers import websocket_router as router
    from tests.unit.test_core_game_route_memory_contract import _FakeConnectedWebSocket
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_offline_reply_ownership import _client, _system, _wire_text_path

    old, manager, _ = _wire_text_path(monkeypatch)
    original_socket = manager.websocket
    new = _client()
    owner = {"request_id": "A", "_attachment_request_id": "socket:A"}
    staged, slow, fresh = (_png_b64(size, size) for size in (16, 24, 32))
    validating, release = asyncio.Event(), asyncio.Event()

    async def validate(data):
        if data == slow:
            validating.set()
            await release.wait()
        return data

    monkeypatch.setattr(core, "process_screen_data", validate)
    other = _png_b64(16, 16)  # Same pixels, another request.
    await manager.stream_data({
        "request_id": "B", "_attachment_request_id": "socket:B", "input_type": "user_image", "data": other,
    })
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        monkeypatch.setattr(router, "_fire_task", tasks.create_task)
        if slow_kind == "screen":
            # Already staged when the caption is scheduled. Swap before its task starts.
            await manager.stream_data({**owner, "input_type": "user_image", "data": staged})
        else:
            # The first image lands after scheduling, while the caption waits for both.
            assert await router._queue_visual_input(manager, {**owner, "input_type": "screen", "data": staged})
        assert await router._queue_visual_input(manager, {**owner, "input_type": slow_kind, "data": slow})
        if slow_kind == "screen":
            await validating.wait()
        caption = {**owner, "input_type": "text", "data": "look"}
        assert await router._queue_visual_input(manager, caption, websocket=original_socket)
        await validating.wait()
        assert old._pending_images == [other, staged]
        manager.session = new
        if replace_socket:
            manager.websocket = _FakeConnectedWebSocket()
            manager._active_text_request_id = "A"
        fresh_key = "new:A" if replace_socket else "socket:A"
        photo = {**owner, "_attachment_request_id": fresh_key, "input_type": "user_image", "data": fresh}
        if not fresh_bound:
            photo["input_kind"] = "image_only"  # Leaves the old ledger unpruned.
        await manager.stream_data(photo)
        release.set()

    notices = [m for m in original_socket.sent if m["type"] == "system"]
    assert [(m["data"], m["request_id"]) for m in notices] == [("turn abandoned", "A")]
    if replace_socket:
        assert not _system(manager)
        assert manager._active_text_request_id == "A"
    assert not old.requests and not new.requests
    assert new._pending_images == [fresh]
    assert len(old._pending_images) == 1 and old._pending_images[0] is other
    assert list(manager._request_staged_images) == ([(fresh_key, fresh)] if fresh_bound else [])
    assert not manager._should_drop_magic_command_image(fresh_key)


@pytest.mark.parametrize("kind", ["user_image", "avatar_drop_image"])
@pytest.mark.parametrize(("voice", "outcome"), [
    (False, "empty"), (False, "error"), (False, "valid"),
    (True, "empty"), (True, "error"), (True, "valid"), (True, "retry"),
])
async def test_photo_caption_survives_its_own_offline_handoff(monkeypatch, kind, voice, outcome):
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _system, _text, _wire_text_path

    offline, manager, _ = _wire_text_path(monkeypatch)
    offline.script = [[_text("answer"), _text("", "stop")]]
    manager._start_turn_context = Mock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    if voice:
        manager.session = object.__new__(core.OmniRealtimeClient)

    async def start(*args, **kwargs):
        manager.session = offline
        manager.session_ready = manager.is_active = True

    manager.start_session = AsyncMock(side_effect=start)
    manager.end_session = AsyncMock()
    photo = _png_b64(16, 16)
    validate = AsyncMock(return_value=None if outcome == "empty" else photo)
    if outcome == "error":
        validate.side_effect = ValueError("invalid photo")
    monkeypatch.setattr(core, "process_screen_data", validate)
    owner = {"request_id": "A", "_attachment_request_id": "socket:A"}
    if outcome == "retry":
        manager.session_start_failure_count = manager.session_start_max_failures
    await manager.stream_data({**owner, "input_type": kind, "data": photo})
    if voice and outcome != "valid":
        manager.end_session.assert_not_awaited()
    manager.session_start_failure_count = 0
    await manager.stream_data({**owner, "input_type": "text", "data": "caption"})

    assert manager.start_session.await_count == int(voice)
    assert len(offline.requests) == 1
    content = offline.requests[0][-1].content
    if outcome == "valid":
        assert [_decode(image).size for image in _attached_b64(offline.requests)] == [(16, 16)]
        assert content[-1] == {"type": "text", "text": "caption"}
    else:
        assert content == "caption"
    assert [(m["data"], m["request_id"]) for m in _system(manager)] == [("turn end", "A")]


@pytest.mark.parametrize("kind", ["user_image", "avatar_drop_image"])
async def test_reconnect_during_photo_validation_keeps_the_new_voice_connection(monkeypatch, kind):
    from tests.unit.test_offline_reply_ownership import _system, _wire_text_path

    _, manager, _ = _wire_text_path(monkeypatch)
    voice = manager.session = object.__new__(core.OmniRealtimeClient)
    voice._connection_generation = 7
    manager._ensure_offline_session_for_text_input = AsyncMock(return_value=False)

    async def reconnect(data):
        voice._connection_generation += 1
        return data

    monkeypatch.setattr(core, "process_screen_data", reconnect)
    owner = {"request_id": "A", "_attachment_request_id": "socket:A"}
    await manager.stream_data({**owner, "input_type": kind, "data": "photo"})
    await manager.stream_data({**owner, "input_type": "text", "data": "old caption"})
    manager._ensure_offline_session_for_text_input.assert_not_awaited()
    assert manager.session is voice and voice._connection_generation == 8
    assert [(m["data"], m["request_id"]) for m in _system(manager)] == [("turn abandoned", "A")]


async def test_focus_handoff_cannot_send_an_old_caption_with_a_new_photo(monkeypatch):
    from main_logic.session_state import rotate_manager_speech_id
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_offline_reply_ownership import _client, _system, _wire_text_path

    old, manager, _ = _wire_text_path(monkeypatch)
    new = _client()
    new.stream_text = AsyncMock()
    manager._start_turn_context = Mock(return_value=None)
    monkeypatch.setattr(core, "process_screen_data", AsyncMock(side_effect=lambda data: data))
    owner = {"request_id": "A", "_attachment_request_id": "socket:A"}
    stale, fresh = _png_b64(16, 16), _png_b64(24, 24)

    async def swap_during_focus(_text):
        manager.session = new
        previous = manager.current_speech_id
        rotate_manager_speech_id(manager, "carried")
        manager._carry_reply_turn(previous)
        await manager.stream_data({**owner, "input_type": "user_image", "data": fresh})
        return False

    manager._focus_inline_decision = swap_during_focus
    await manager.stream_data({**owner, "input_type": "user_image", "data": stale})
    assert old._pending_images == [stale]
    await manager.stream_data({**owner, "input_type": "text", "data": "old caption"})

    new.stream_text.assert_not_awaited()
    assert not old.requests and not old._pending_images and not old._request_staged_images
    assert new._pending_images == [fresh]
    assert list(manager._request_staged_images) == [("socket:A", fresh)]
    assert not manager._should_drop_magic_command_image("socket:A")
    assert [(m["data"], m.get("request_id")) for m in _system(manager)] == [("turn abandoned", "A")]


@pytest.mark.parametrize(("queued_sticker", "boundary"), [
    (False, "command_check"), (True, "resolve_stickers"),
    (False, "fit"), (True, "fit"), (True, "transcript"),
])
async def test_slow_photo_cannot_take_back_a_newer_visible_reply(monkeypatch, queued_sticker, boundary):
    from main_logic.omni_offline_client import _streaming
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _system, _text, _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    del manager.send_character_response
    session.on_text_delta = manager.handle_text_data
    manager.use_tts = True
    manager._start_turn_context = Mock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    monkeypatch.setattr(core, "process_screen_data", AsyncMock(side_effect=lambda data: data))
    paused, resume_input = asyncio.Event(), asyncio.Event()
    streaming, finish = asyncio.Event(), asyncio.Event()
    if queued_sticker:
        manager._resolve_sticker_items_text = AsyncMock(return_value=("wave", "wave", 1))
    target, method = {
        # Simulate a yielding command check that ultimately declines the ordinary text.
        "command_check": (manager, "_maybe_handle_mini_game_magic_command"),
        "resolve_stickers": (manager, "_resolve_sticker_items_text"),
        "fit": (_streaming, "fit_images_to_turn_budget"),
        "transcript": (manager, "handle_input_transcript"),
    }[boundary]
    original = getattr(target, method)

    async def pause_first_input(*args, **kwargs):
        if not paused.is_set():
            paused.set()
            await resume_input.wait()
        return await original(*args, **kwargs)

    async def pause_reply():
        streaming.set()
        await finish.wait()

    async def submit(request, size):
        await manager.stream_data({"input_type": "user_image", "request_id": request, "data": _png_b64(size, size)})
        await manager.stream_data({"input_type": "text", "request_id": request, "data": request})

    monkeypatch.setattr(target, method, pause_first_input)
    if queued_sticker:
        # Hold automatic replay so the next ordinary text can consume the restored sticker.
        manager._schedule_deferred_sticker_flush = Mock()
        sticker_photo = _png_b64(32, 32)
        sticker = {"request_id": "S", "_attachment_request_id": "socket:S"}
        await manager.stream_data({**sticker, "input_type": "user_image", "data": sticker_photo})
        manager._enqueue_deferred_stickers({**sticker, "sticker_items": ["wave"]})
    session.script = [
        [_text("answer B first "), pause_reply, _text("and last"), _text("", "stop")],
        [_text("answer C"), _text("", "stop")],
    ]
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        first = tasks.create_task(submit("A", 16))
        await paused.wait()
        if queued_sticker:
            assert not manager._pending_sticker_items
            # Sticker resolution precedes dequeuing either of A's images.
            assert len(session._pending_images) == (2 if boundary == "resolve_stickers" else 0)
        tasks.create_task(submit("B", 24))
        await streaming.wait()
        second_sid = manager.current_speech_id
        assert any(
            m["type"] == "assistant_response" and m["request_id"] == "B" and m["text"]
            for m in manager.websocket.sent
        )
        resume_input.set()
        await first
        finish.set()

    if boundary in ("command_check", "resolve_stickers"):
        assert [call.args[0] for call in manager._start_turn_context.call_args_list] == ["B"]
    assert len(session.requests) == 1
    assert [_decode(image).size for image in _attached_b64(session.requests)] == [(24, 24)]
    assert [part["text"] for part in session.requests[0][-1].content if part["type"] == "text"] == ["B"]
    frames = [m for m in manager.websocket.sent if m["type"] == "assistant_response"]
    assert {(m["request_id"], m["turn_id"]) for m in frames} == {("B", second_sid)}
    assert "".join(m["text"] for m in frames) == "answer B first and last"
    assert {sid for sid, _ in manager.tts_pending_chunks} == {second_sid}
    assert "".join(text for _, text in manager.tts_pending_chunks) == "answer B first and last"
    assert [(m["data"], m["request_id"]) for m in _system(manager)] == [("turn abandoned", "A"), ("turn end", "B")]

    if queued_sticker and boundary == "transcript":
        # History already owns the sticker even though A never began generating.
        assert not manager._pending_sticker_items
        await manager.stream_data({"input_type": "text", "request_id": "C", "data": "C"})
        assert session.requests[1][-1].content == "C"
    elif queued_sticker:
        assert [item["id"] for item in manager._pending_sticker_items] == ["wave"]
        assert list(manager._request_staged_images) == [("socket:S", sticker_photo)]
        await manager.stream_data({"input_type": "text", "request_id": "C", "data": "C"})
        assert len(session.requests) == 2
        assert [_decode(image).size for image in _attached_b64(session.requests[1:])] == [(32, 32)]
        content = session.requests[1][-1].content
        assert [part["text"] for part in content if part["type"] == "text"] == ["wave\nC"]
        assert not manager._pending_sticker_items
    assert not session._pending_images and not manager._request_staged_images


@pytest.mark.parametrize("boundary", ["_inject_pending_user_directives", "_focus_inline_decision",
                                      "_collect_turn_context", "_push_focus_thinking"])
@pytest.mark.parametrize("successor", ["new_text", "same_turn", "other_speech"])
async def test_only_a_submitted_newer_turn_displaces_text(chat, boundary, successor):
    arrived = asyncio.Event()
    release = asyncio.Event()
    marker = Mock()
    chat._focus_inline_decision = AsyncMock(return_value=boundary == "_push_focus_thinking")
    chat._inject_pending_user_directives = AsyncMock()
    chat._push_focus_thinking = AsyncMock()
    original = getattr(chat, boundary)

    async def pause(*args, **kwargs):
        if not arrived.is_set():
            arrived.set()
            await release.wait()
        return await original(*args, **kwargs)

    setattr(chat, boundary, pause)
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(chat._process_stream_input(
            _message(chat, "text"), on_dispatch_attempted=marker,
        ))
        await asyncio.wait_for(arrived.wait(), timeout=3)
        if successor == "new_text":
            await chat.stream_data({"input_type": "text", "data": "newer", "request_id": "newer"})
        else:
            original_sid = chat.current_speech_id
            chat.current_speech_id = "rotated"
            if successor == "same_turn":
                chat._carry_reply_turn(original_sid, reply_in_progress=True)
        release.set()

    chat.send_status.assert_not_awaited()
    chat._emit_agent_callback_turn_end.assert_not_awaited()
    if successor == "same_turn":
        marker.assert_called_once_with()
        chat.session.stream_text.assert_awaited_once()
        assert chat.session.stream_text.await_args.args[0] == "hello"
        chat._send_turn_abandoned.assert_not_awaited()
    else:
        marker.assert_not_called()
        chat._send_turn_abandoned.assert_awaited_once_with("old")
        if successor == "new_text":
            chat.session.stream_text.assert_awaited_once()
            assert chat.session.stream_text.await_args.args[0] == "newer"
            assert chat._active_text_request_id == "newer"
        else:
            chat.session.stream_text.assert_not_awaited()
            assert chat._active_text_request_id is None


async def test_cancelled_later_text_setup_does_not_displace_the_first(chat):
    entered = asyncio.Event()
    release = asyncio.Event()
    marker = Mock()

    async def focus(text):
        if text == "hello":
            entered.set()
            await release.wait()
        else:
            raise asyncio.CancelledError
        return False

    chat._focus_inline_decision = focus
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(chat._process_stream_input(
            _message(chat, "text"), on_dispatch_attempted=marker,
        ))
        await asyncio.wait_for(entered.wait(), timeout=3)
        with pytest.raises(asyncio.CancelledError):
            await chat.stream_data({"input_type": "text", "data": "cancel", "request_id": "newer"})
        release.set()
    chat.session.stream_text.assert_awaited_once()
    assert chat.session.stream_text.await_args.args[0] == "hello"
    chat._send_turn_abandoned.assert_not_awaited()
    marker.assert_called_once_with()


async def test_newer_live_generation_keeps_its_request_and_only_one_turn_end(monkeypatch):
    from tests.unit.test_offline_reply_ownership import _system, _text, _turn_ends, _wire_text_path

    session, manager, notes = _wire_text_path(monkeypatch)
    focus = asyncio.Event()
    resume = asyncio.Event()
    streaming = asyncio.Event()
    finish = asyncio.Event()
    marker = Mock()

    async def decide(text):
        if text == "hello":
            focus.set()
            await resume.wait()
        return False

    async def live():
        streaming.set()
        await finish.wait()

    manager._focus_inline_decision = decide
    session.script = [[_text("live"), live, _text("", "stop")]]
    async with asyncio.TaskGroup() as tasks:
        old = tasks.create_task(manager._process_stream_input(
            _message(manager, "text"), on_dispatch_attempted=marker,
        ))
        await asyncio.wait_for(focus.wait(), timeout=3)
        tasks.create_task(manager.stream_data({"input_type": "text", "data": "next", "request_id": "next"}))
        await asyncio.wait_for(streaming.wait(), timeout=3)
        resume.set()
        await asyncio.wait_for(old, timeout=3)
        assert manager._active_text_request_id == "next"
        assert manager._open_reply_turn.request_id == "next"
        finish.set()

    marker.assert_not_called()
    assert notes == ["live"]
    assert _system(manager) == [
        {"type": "system", "data": "turn abandoned", "request_id": "old"},
        {"type": "system", "data": "turn end", "request_id": "next"},
    ]
    assert _turn_ends(manager) == [{"type": "system", "data": "turn end", "request_id": "next"}]
    assert manager._active_text_request_id is None


async def test_cancelled_dispatch_marker_keeps_older_submission_and_allows_retry(chat):
    entered = asyncio.Event()
    resume = asyncio.Event()
    marker = Mock(side_effect=asyncio.CancelledError)

    async def decide(text):
        if text == "hello":
            entered.set()
            await resume.wait()
        return False

    chat._focus_inline_decision = decide
    second = {"input_type": "text", "data": "second", "request_id": "retry"}
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(chat.stream_data(_message(chat, "text")))
        await asyncio.wait_for(entered.wait(), timeout=3)
        with pytest.raises(asyncio.CancelledError):
            await chat._process_stream_input(second, on_dispatch_attempted=marker)
        resume.set()
    marker.assert_called_once_with()
    retried = Mock()
    await chat._process_stream_input(second, on_dispatch_attempted=retried)
    retried.assert_called_once_with()
    assert [call.args[0] for call in chat.session.stream_text.await_args_list] == ["hello", "second"]
    chat._send_turn_abandoned.assert_not_awaited()


@pytest.mark.parametrize("boundary", ["_let_tts_interrupt_land", "send_user_activity"])
async def test_text_preempts_assistant_speech_claimed_during_setup(chat, boundary):
    from main_logic.session_state import rotate_manager_speech_id

    step = getattr(chat, boundary)

    async def greeting(*args, **kwargs):
        result = await step(*args, **kwargs)
        async with chat.lock:
            rotate_manager_speech_id(chat, "greeting", assistant_initiated=True)
        return result

    setattr(chat, boundary, greeting)
    await chat.stream_data(_message(chat, "text"))
    chat.session.stream_text.assert_awaited_once()
    chat._send_turn_abandoned.assert_not_awaited()
    assert chat.current_speech_id != "greeting"
    assert chat.state.preempt_marked


@pytest.mark.parametrize("still_speaking", [False, True])
@pytest.mark.parametrize("boundary", ["_focus_inline_decision", "_collect_turn_context", "handle_input_transcript"])
async def test_text_is_answered_when_an_announcement_starts_during_its_setup(monkeypatch, boundary, still_speaking):
    """The announcement claims the speech after the text did, before the model is asked."""
    from types import SimpleNamespace

    from main_logic.session_state import SessionStateMachine
    from tests.unit.test_offline_reply_ownership import _system, _text, _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    del manager.send_character_response
    session.on_text_delta = manager.handle_text_data
    manager.state = SessionStateMachine(lanlan_name="Lan")
    manager.is_active = manager.session_ready = True
    manager.message_handler_task = None
    manager.use_tts = False
    manager._proactive_write_lock = asyncio.Lock()
    manager.proactive_manager = SimpleNamespace(min_gap_s=2.0, release_inflight_noop=lambda: None)
    manager.lifecycle_bus = SimpleNamespace(emit=lambda *args, **kwargs: None)
    manager.is_goodbye_silent = lambda: False
    manager._start_turn_context = Mock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    manager._collect_turn_context = AsyncMock(return_value=None)
    spoke, answered = asyncio.Event(), asyncio.Event()

    async def pause():
        spoke.set()
        if still_speaking:
            await answered.wait()

    async def finish():
        answered.set()

    session.script = [
        [_text("timer"), pause, _text(" is up"), _text("", "stop")],
        [_text("answer"), finish, _text("", "stop")],
    ]
    step = getattr(manager, boundary)
    announcements = []

    async def announce(*args, **kwargs):
        result = await step(*args, **kwargs)
        if not announcements:
            manager.pending_agent_callbacks.append({
                "summary": "timer", "detail": "timer", "status": "completed", "channel": "user_plugin",
                "origin": "event", "delivery_mode": "proactive", "_callback_delivery_id": "d1",
            })
            announcements.append(asyncio.create_task(manager.trigger_agent_callbacks()))
            await spoke.wait()
            if not still_speaking:
                await announcements[0]
        return result

    setattr(manager, boundary, announce)
    async with asyncio.timeout(5):
        await manager.stream_data({"input_type": "text", "data": "hello", "request_id": "req-user"})
        await announcements[0]

    frames = [m for m in manager.websocket.sent if m["type"] == "assistant_response"]
    assert "".join(m["text"] for m in frames if m["turn_id"] == manager.current_speech_id) == "answer"
    notices = [(m["data"], m.get("request_id")) for m in _system(manager)]
    assert ("turn end", "req-user") in notices
    assert not any(data == "turn abandoned" for data, _ in notices)
    assert {"hello", "answer"} <= {m.content for m in session._conversation_history}


@pytest.mark.parametrize("claimed_by", ["announcement", "voice"])
@pytest.mark.parametrize("during", ["_focus_inline_decision", "lookup"])
async def test_context_looked_up_for_a_text_survives_an_announcement(chat, monkeypatch, claimed_by, during):
    from main_logic import turn_context
    from main_logic.session_state import rotate_manager_speech_id

    async def claim():
        async with chat.lock:
            rotate_manager_speech_id(chat, "other", assistant_initiated=claimed_by == "announcement")

    async def decide(_text):
        if during == "_focus_inline_decision":
            await claim()
        return False

    async def lookup(_job):
        if during == "lookup":
            await claim()
        return {}

    found = turn_context.TurnContext(ephemeral="remembered")
    job = turn_context.TurnContextJob(started=0.0, deadline=0.0, language="en")
    job.session = chat.session
    chat._start_turn_context = Mock(return_value=job)
    chat._focus_inline_decision = decide
    monkeypatch.setattr(turn_context, "collect_turn_context", lookup)
    monkeypatch.setattr(turn_context, "abuild_turn_context", AsyncMock(return_value=found))
    monkeypatch.setattr(turn_context, "describe", lambda *_: "")
    chat.__dict__.pop("_collect_turn_context", None)
    await chat.stream_data(_message(chat, "text"))
    if claimed_by == "voice":
        chat.session.stream_text.assert_not_awaited()
    else:
        assert chat.session.stream_text.await_args.kwargs["turn_context"] is found


async def test_realtime_terminal_during_mirror_still_launches_game(chat):
    session = object.__new__(core.OmniRealtimeClient)
    chat.session = session
    session._has_server_vad = False
    session._current_turn_host_id = chat.current_speech_id
    session.get_host_turn_id = chat.read_current_speech_id
    session.on_response_done = AsyncMock()
    session.on_sid_rotate = chat.rotate_speech_id_for_response_done

    async def mirror(*args, **kwargs):
        await session._notify_turn_finished()

    chat.mirror_user_input.side_effect = mirror
    await chat.stream_data(_message(chat, "game"))
    chat._send_turn_abandoned.assert_not_awaited()
    chat._emit_agent_callback_turn_end.assert_awaited_once_with("old")
    chat._push_mini_game_magic_command_launch.assert_awaited_once_with("watch-together")


@pytest.mark.parametrize(("input_type", "retirement"), [
    ("screen", "disconnect"), ("camera", "disconnect"),
    ("screen", "evict"), ("camera", "discard"),
    ("user_image", "evict"), ("avatar_drop_image", "discard"),
    ("user_image", "superseded"), ("screen", "superseded"),
])
async def test_retired_upload_cannot_return_after_its_drop_marker_expires(monkeypatch, input_type, retirement):
    from main_routers import websocket_router as router
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _text, _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    session.script = [[_text("answer"), _text("", "stop")]]
    stale, fresh = _png_b64(16, 16), _png_b64(24, 24)
    expected = [fresh]
    validating, release = asyncio.Event(), asyncio.Event()

    async def validate(data):
        if data == stale:
            validating.set()
            await release.wait()
        return data

    monkeypatch.setattr(core, "process_screen_data", validate)
    monkeypatch.setattr("main_logic.core.turn._MAGIC_COMMAND_IMAGE_DROP_REQUEST_MAX", 1)
    frame = {"input_type": input_type, "request_id": "A", "_attachment_request_id": "old:A", "data": stale}
    successor = {"request_id": "A", "_attachment_request_id": "new:A"}
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        if retirement == "disconnect":
            monkeypatch.setattr(router, "_fire_task", tasks.create_task)
            assert await router._queue_visual_input(manager, frame, waiting={})
        else:
            tasks.create_task(manager.stream_data(frame))
        await validating.wait()
        if retirement == "evict":
            # The next upload evicts the slow one from Core's caption queue.
            monkeypatch.setattr("main_logic.core.streaming._MAX_UNCAPTIONED_REQUESTS", 1)
        elif retirement == "superseded":
            # The caption has already claimed the pending upload when B takes over.
            deciding, resume = asyncio.Event(), asyncio.Event()

            async def focus(text):
                if text == "A":
                    deciding.set()
                    await resume.wait()
                return False

            manager._focus_inline_decision = focus
            caption = tasks.create_task(manager.stream_data({**frame, "input_type": "text", "data": "A"}))
            await deciding.wait()
            await manager.stream_data({"input_type": "text", "request_id": "B", "data": "B"})
            assert session.requests[0][-1].content == "B"
            expected.insert(0, _png_b64(32, 32))
            await manager.stream_data({**frame, "input_kind": "image_only", "data": expected[0]})
            resume.set()
            await caption
        else:
            manager.discard_text_attachments("old:A")
        await manager.stream_data({**successor, "input_type": "user_image", "data": fresh})
        assert manager._should_drop_magic_command_image("old:A")
        manager.discard_text_attachments("other")
        assert not manager._should_drop_magic_command_image("old:A")
        release.set()

    assert session._pending_images == expected
    assert list(manager._request_staged_images) == [("new:A", fresh)]
    await manager.stream_data({**successor, "input_type": "text", "data": "look"})
    sent = _attached_b64(session.requests[-1:])
    assert [_decode(image).size for image in sent] == [_decode(image).size for image in expected]
    assert not session._pending_images and not manager._request_staged_images


@pytest.mark.parametrize("cancel", [False, True])
async def test_retired_photo_stays_out_of_replay_after_validation_stalls(monkeypatch, cancel):
    from tests.unit.test_offline_reply_ownership import _wire_text_path
    from tests.unit.test_offline_provider_frame_publish import _png_b64

    session, manager, _ = _wire_text_path(monkeypatch)
    entered, release = asyncio.Event(), asyncio.Event()
    photo = _png_b64(16, 16)

    async def validate(data):
        entered.set()
        await release.wait()
        return data

    monkeypatch.setattr(core, "process_screen_data", validate)
    monkeypatch.setattr("main_logic.core.turn._MAGIC_COMMAND_IMAGE_DROP_REQUEST_MAX", 1)
    manager.pending_input_data.append({
        "input_type": "user_image", "data": photo, "request_id": "same", "_attachment_request_id": "old:same",
    })
    async with asyncio.TaskGroup() as tasks:
        replay = tasks.create_task(manager._flush_pending_input_data())
        await asyncio.wait_for(entered.wait(), 3)
        manager.discard_text_attachments("old:same")
        manager.discard_text_attachments("other")
        assert not manager._should_drop_magic_command_image("old:same")
        if cancel:
            replay.cancel()
        release.set()
    assert not manager.pending_input_data
    assert not session._pending_images


@pytest.mark.parametrize("order", ["append", "requeue"])
async def test_sticker_limit_retires_only_fully_evicted_photos(chat, order):
    from main_logic.core._shared import _MAX_QUEUED_STICKER_ITEMS

    def batch(owner, count):
        return {
            "input_type": "text", "input_kind": "sticker", "request_id": "same",
            "_attachment_request_id": owner,
            "sticker_items": [{"id": "cat", "_attachment_request_id": "unrelated"}] * count,
        }

    chat.session._pending_images = []
    for owner in ("partial", "out", "unrelated"):
        chat.session._pending_images.append(owner)
        chat._record_request_staged_image(owner, owner)

    first = batch("first", 16)
    partial = batch("partial", 10)
    last = batch("out", 1)
    if order == "append":
        for message in (first, partial, last):
            chat._enqueue_deferred_stickers(message)
    else:
        chat._enqueue_deferred_stickers(partial)
        chat._enqueue_deferred_stickers(last)
        chat._requeue_deferred_stickers_front(chat._extract_sticker_items(first), first)

    assert len(chat._pending_sticker_items) == _MAX_QUEUED_STICKER_ITEMS
    assert chat.session._pending_images == ["partial", "unrelated"]
    assert chat._should_drop_magic_command_image("out")
    assert not chat._should_drop_magic_command_image("partial")
    chat._clear_pending_stickers()
    assert chat.session._pending_images == ["unrelated"]


@pytest.mark.parametrize(("stop", "queued", "kept"), [
    ("error", ["a", "b"], ["sticker-photo"]),
    ("cancel", ["a", "b", "c"], ["sticker-photo"]),
    ("epoch_reset", ["c"], []),
    ("cancel_replay", ["a", "b"], ["sticker-photo", "text-photo"]),
    ("epoch_reset_replay", ["c"], ["text-photo"]),
    ("cancel_inject_replay", ["a", "b"], ["sticker-photo", "text-photo"]),
    ("epoch_reset_inject_replay", ["c"], ["text-photo"]),
])
async def test_absorbed_stickers_keep_their_photos_when_text_setup_stops(monkeypatch, stop, queued, kept):
    from tests.unit.test_offline_reply_ownership import _text, _wire_text_path
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64

    session, manager, _ = _wire_text_path(monkeypatch)
    manager._schedule_deferred_sticker_flush = Mock()
    manager.send_status = AsyncMock()
    text = dict(_message(manager, "text"), _attachment_request_id="text-photo")
    manager._enqueue_deferred_stickers({
        "request_id": "stickers", "_attachment_request_id": "sticker-photo", "sticker_items": ["a", "b"],
    })
    photos = {"sticker-photo": _png_b64(16, 16), "text-photo": _png_b64(17, 17)}
    for owner, image in photos.items():
        session._pending_images.append(image)
        manager._record_request_staged_image(owner, image)

    entered, release = asyncio.Event(), asyncio.Event()

    async def pause(*args):
        entered.set()
        await release.wait()
        raise RuntimeError("resolution failed")

    async def resolve(items):
        prompt = ",".join(item["id"] for item in items)
        return prompt, prompt, len(items)

    if "inject" in stop:
        manager._resolve_sticker_items_text = resolve
        manager._inject_pending_user_directives = pause
    else:
        manager._resolve_sticker_items_text = pause
    replay = stop.endswith("_replay")
    if replay:
        manager.pending_input_data.append(text)
    async with asyncio.TaskGroup() as tasks:
        task = tasks.create_task(manager._flush_pending_input_data() if replay else manager.stream_data(text))
        await asyncio.wait_for(entered.wait(), 3)
        assert not manager._pending_sticker_items
        if stop.startswith("epoch_reset"):
            manager._clear_pending_stickers()
        if stop == "cancel" or stop.startswith("epoch_reset"):
            manager._enqueue_deferred_stickers({"request_id": "later", "sticker_items": ["c"]})
        if stop == "error":
            release.set()
        else:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    assert not session.requests
    assert [item["id"] for item in manager._pending_sticker_items] == queued
    assert manager._pending_sticker_meta["request_id"] == ("later" if "c" in queued else "stickers")
    assert list(manager._request_staged_images) == [(owner, photos[owner]) for owner in kept]
    assert session._pending_images == [photos[owner] for owner in kept]
    for owner in photos:
        assert manager._should_drop_magic_command_image(owner) == (owner not in kept)

    if replay:
        assert manager.pending_input_data == [text]
        manager._inject_pending_user_directives = AsyncMock()
        manager._resolve_sticker_items_text = resolve
        session.script = [[_text("ok"), _text("", "stop")]]
        await manager._flush_pending_input_data()
        assert len(session.requests) == 1
        content = session.requests[0][-1].content
        assert [part["text"] for part in content if part["type"] == "text"] == [f"{','.join(queued)}\nhello"]
        assert [_decode(image).size for image in _attached_b64(session.requests)] == [
            _decode(photos[owner]).size for owner in kept
        ]
        assert not manager.pending_input_data and not manager._pending_sticker_items
        assert not manager._request_staged_images and not session._pending_images


async def test_superseded_text_returns_stickers_and_never_sends_its_picture(monkeypatch):
    from tests.unit.test_offline_reply_ownership import _text, _wire_text_path
    from tests.unit.test_offline_provider_frame_publish import _png_b64

    session, manager, _ = _wire_text_path(monkeypatch)
    manager._schedule_deferred_sticker_flush = Mock()
    manager._resolve_sticker_items_text = AsyncMock(return_value=("stickers", "stickers", 2))
    manager._pending_sticker_items = [{"id": "a"}, {"id": "b"}]
    manager._pending_sticker_meta = {"request_id": "stickers"}
    image = _png_b64(16, 16)
    later = (" " + image).strip()  # Equal data from two unrelated requests.
    assert later == image and later is not image
    for request, picture in (("old", image), ("later", later)):
        session._pending_images.append(picture)
        manager._record_request_staged_image(request, picture)
    entered = asyncio.Event()
    resume = asyncio.Event()

    async def focus(text):
        if text != "newer":
            entered.set()
            await resume.wait()
        return False

    manager._focus_inline_decision = focus
    session.script = [[_text("new answer"), _text("", "stop")]]
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(manager.stream_data(_message(manager, "text")))
        await asyncio.wait_for(entered.wait(), timeout=3)
        await manager.stream_data({"input_type": "text", "data": "newer", "request_id": "newer"})
        manager._pending_sticker_items.append({"id": "c"})
        resume.set()

    assert len(session.requests) == 1
    assert "image_url" not in str(session.requests[0])
    assert manager._pending_sticker_items == [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    assert manager._pending_sticker_meta["request_id"] == "stickers"
    assert len(session._pending_images) == 1 and session._pending_images[0] is later
    assert list(manager._request_staged_images) == [("later", later)]
    assert manager._should_drop_magic_command_image("old")
    assert not manager._should_drop_magic_command_image("later")


async def test_image_only_is_consumed_once_without_stealing_another_requests_photo(monkeypatch):
    from tests.unit.test_offline_reply_ownership import _text, _wire_text_path
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _has_image_parts, _png_b64

    session, manager, _ = _wire_text_path(monkeypatch)
    session.script = [[_text("ok"), _text("", "stop")]]
    monkeypatch.setattr(core, "process_screen_data", AsyncMock(side_effect=lambda data: data))
    reserved = _png_b64(16, 16)
    await manager.stream_data({"input_type": "user_image", "request_id": "bound", "data": reserved})
    await manager.stream_data({
        "input_type": "user_image", "input_kind": "image_only",
        "request_id": "photo", "data": _png_b64(24, 24),
    })
    assert len(session._pending_images) == 2 and not session.requests
    await manager.stream_data({"input_type": "text", "data": "look", "request_id": "first"})
    assert len(_attached_b64(session.requests)) == 1
    assert session._pending_images == [reserved]
    await manager.stream_data({"input_type": "text", "data": "again", "request_id": "second"})
    assert len(session.requests) == 2 and not _has_image_parts(session.requests[-1:])
    assert list(manager._request_staged_images) == [("bound", reserved)]


@pytest.mark.parametrize("failure", ["vision", "prepare", "cancel"])
async def test_terminal_text_releases_only_its_attachments_and_rejects_late_frames(monkeypatch, failure):
    from tests.unit.test_offline_reply_ownership import _text, _wire_text_path
    from tests.unit.test_offline_provider_frame_publish import _has_image_parts, _png_b64

    session, manager, _ = _wire_text_path(monkeypatch)
    manager.send_status = AsyncMock()
    session.script = [[_text("ok"), _text("", "stop")]]
    image = _png_b64(16, 16)
    later = (" " + image).strip()
    assert image == later and image is not later
    monkeypatch.setattr(core, "process_screen_data", AsyncMock(side_effect=lambda data: data))
    frame = {"input_type": "user_image", "request_id": "old", "data": image}
    await manager.stream_data(frame)
    await manager.stream_data({**frame, "request_id": "later", "data": later})
    assert len(session._pending_images) == 2

    async def fail_switch(*args, **kwargs):
        # Another turn prunes the ledger while the failed request's picture
        # is temporarily outside the queue. The client will roll it back.
        manager._prune_request_staged_images()
        raise OSError("switch failed")

    if failure == "vision":
        session.vision_model = "fake"
        session.switch_model = AsyncMock(side_effect=fail_switch)
    else:
        error = asyncio.CancelledError() if failure == "cancel" else RuntimeError("setup failed")
        manager._inject_pending_user_directives = AsyncMock(side_effect=error)

    text = _message(manager, "text")
    if failure == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await manager.stream_data(text)
    else:
        await manager.stream_data(text)
        manager.send_status.assert_awaited_once()
    if failure == "vision":
        session.switch_model.assert_awaited_once()
    assert not session.requests
    assert len(session._pending_images) == 1 and session._pending_images[0] is later
    assert list(manager._request_staged_images) == [("later", later)]

    await manager.stream_data(frame)  # A late frame must not resurrect a terminal request.
    assert len(session._pending_images) == 1 and session._pending_images[0] is later
    manager._inject_pending_user_directives = AsyncMock()
    session.vision_model = None
    await manager.stream_data({**text, "request_id": "unrelated"})
    await manager.stream_data(text)  # A bare same-id retry must not reuse the expired frame.
    assert len(session.requests) == 2
    assert all(not _has_image_parts([request]) for request in session.requests)
    assert len(session._pending_images) == 1 and session._pending_images[0] is later


async def test_failed_text_does_not_remove_unattributed_images(chat):
    image, unbound = object(), object()
    chat.session._pending_images.extend([image, unbound])
    chat._record_request_staged_image("old", image)
    chat._inject_pending_user_directives = AsyncMock(side_effect=RuntimeError("setup failed"))
    await chat.stream_data(_message(chat, "text"))
    chat.send_status.assert_awaited_once()
    assert chat.session._pending_images == [unbound]
    assert not chat._request_staged_images


async def test_failed_text_cannot_discard_a_successors_attachment_with_the_same_id(chat):
    from tests.unit.test_core_game_route_memory_contract import _make_offline_session_for_callback_media

    successor = _make_offline_session_for_callback_media()
    photo = object()

    async def restart(*args, **kwargs):
        chat.session = successor
        successor._pending_images.append(photo)
        chat._record_request_staged_image("old", photo)
        raise RuntimeError("old setup failed")

    chat._inject_pending_user_directives = restart
    await chat.stream_data(_message(chat, "text"))
    assert chat.session is successor
    assert successor._pending_images == [photo]
    assert list(chat._request_staged_images) == [("old", photo)]
    assert not chat._should_drop_magic_command_image("old")


@pytest.mark.parametrize("boundary", [
    "send_user_activity", "_inject_pending_user_directives", "_focus_inline_decision", "_push_focus_thinking",
])
async def test_cancelled_abandon_notice_replays_only_untouched_pending_text(monkeypatch, boundary):
    from main_logic.session_state import rotate_manager_speech_id
    from tests.unit.test_offline_reply_ownership import _text, _wire_text_path
    from tests.unit.test_offline_provider_frame_publish import _png_b64

    session, manager, _ = _wire_text_path(monkeypatch)
    session.script = [[_text("ok"), _text("", "stop")]]
    monkeypatch.setattr(core, "process_screen_data", AsyncMock(return_value=_png_b64(16, 16)))
    manager._schedule_deferred_sticker_flush = Mock()
    manager._enqueue_deferred_stickers({"request_id": "stickers", "sticker_items": ["a"]})
    manager._resolve_sticker_items_text = AsyncMock(return_value=("sticker", "sticker", 1))
    tail = {"input_type": "text", "data": "tail", "request_id": "next"}
    manager.pending_input_data.extend([
        {"input_type": "user_image", "request_id": "old", "data": "fixture"},
        _message(manager, "text"), tail,
    ])
    waiting = asyncio.Event()
    send = manager.websocket.send_json

    async def block_notice(frame):
        if frame.get("data") == "turn abandoned" and frame.get("request_id") == "old":
            waiting.set()
            await asyncio.Future()
        await send(frame)

    async def take_over(*args):
        if not waiting.is_set():
            rotate_manager_speech_id(manager, "another-speaker")
        return False

    manager.websocket.send_json = block_notice
    manager._focus_inline_decision = AsyncMock(return_value=boundary == "_push_focus_thinking")
    setattr(manager, boundary, take_over)
    async with asyncio.TaskGroup() as tasks:
        flush = tasks.create_task(manager._flush_pending_input_data())
        await asyncio.wait_for(waiting.wait(), timeout=3)
        assert manager._should_drop_magic_command_image("old")
        assert not session._pending_images and not manager._request_staged_images
        flush.cancel()
        with pytest.raises(asyncio.CancelledError):
            await flush

    replay = list(manager.pending_input_data)
    assert not session.requests
    assert [item["id"] for item in manager._pending_sticker_items] == ["a"]
    await asyncio.wait_for(manager._flush_pending_input_data(), timeout=3)
    assert [request[-1].content for request in session.requests] == ["sticker\ntail"]
    assert replay == [tail] and not manager.pending_input_data and not manager._pending_sticker_items


async def test_cancelled_sticker_error_notice_does_not_replay_a_caption_without_its_photo(monkeypatch):
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_offline_reply_ownership import _text, _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    monkeypatch.setattr(core, "process_screen_data", AsyncMock(return_value=_png_b64(16, 16)))
    manager._schedule_deferred_sticker_flush = Mock()
    manager._enqueue_deferred_stickers({"request_id": "stickers", "sticker_items": ["a"]})
    manager._resolve_sticker_items_text = AsyncMock(side_effect=RuntimeError("resolution failed"))
    manager.send_status = AsyncMock(side_effect=asyncio.CancelledError())
    tail = {"input_type": "text", "data": "tail", "request_id": "next"}
    manager.pending_input_data.extend([
        {"input_type": "user_image", "request_id": "old", "data": "fixture"},
        _message(manager, "text"), tail,
    ])

    with pytest.raises(asyncio.CancelledError):
        await manager._flush_pending_input_data()
    manager._resolve_sticker_items_text.assert_awaited_once()
    manager.send_status.assert_awaited_once()
    assert not session.requests and not session._pending_images and not manager._request_staged_images
    assert manager.pending_input_data == [tail]

    manager._resolve_sticker_items_text = AsyncMock(return_value=("sticker", "sticker", 1))
    session.script = [[_text("ok"), _text("", "stop")]]
    await manager._flush_pending_input_data()
    assert [request[-1].content for request in session.requests] == ["sticker\ntail"]
    assert not manager.pending_input_data and not manager._pending_sticker_items


async def test_cancelled_pending_text_replays_with_its_original_attachment(monkeypatch):
    from tests.unit.test_offline_reply_ownership import _text, _wire_text_path
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _png_b64

    session, manager, _ = _wire_text_path(monkeypatch)
    session.script = [[_text("ok"), _text("", "stop")]]
    image = _png_b64(16, 16)
    monkeypatch.setattr(core, "process_screen_data", AsyncMock(return_value=image))
    text = _message(manager, "text")
    manager.pending_input_data.extend([
        {"input_type": "user_image", "request_id": "old", "data": image}, text,
    ])
    manager._inject_pending_user_directives = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await manager._flush_pending_input_data()
    assert manager.pending_input_data == [text]
    assert session._pending_images == [image]
    assert list(manager._request_staged_images) == [("old", image)]
    assert not session.requests

    manager._inject_pending_user_directives = AsyncMock()
    await manager._flush_pending_input_data()
    assert len(session.requests) == 1 and len(_attached_b64(session.requests)) == 1
    assert not manager.pending_input_data
    assert not session._pending_images
    assert not manager._request_staged_images


@pytest.mark.parametrize("new_replay", [False, True])
async def test_late_tts_clear_only_discards_interrupted_replay_and_echo(chat, new_replay):
    chat._remember_pending_ai_voice_echo("old-speech", "old")
    chat._remember_tts_replay_chunk("old-speech", "old")
    chat._confirmed_ai_voice_echo_audio_speech_ids.update({"old-speech", "new"})
    entered = asyncio.Event()
    land = chat._let_tts_interrupt_land

    async def acknowledge(*args, **kwargs):
        await land(*args, **kwargs)
        entered.set()

    chat._let_tts_interrupt_land = acknowledge
    async with asyncio.TaskGroup() as tasks:
        async with chat.tts_cache_lock:
            task = tasks.create_task(chat._clear_tts_pipeline())
            await asyncio.wait_for(entered.wait(), timeout=3)
            chat.current_speech_id = "new"
            chat._remember_pending_ai_voice_echo("new", "keep")
            if new_replay:
                chat._remember_tts_replay_chunk("new", "keep")

    assert task.result() is False
    assert chat._pending_ai_voice_echo_text == "keep"
    assert chat._confirmed_ai_voice_echo_audio_speech_ids == {"new"}
    assert chat._tts_replay_chunks == ([("new", "keep")] if new_replay else [])


@pytest.mark.parametrize("pause_before_binding", [False, True])
@pytest.mark.parametrize("submit_second", [False, True])
async def test_interleaved_text_delivers_each_visible_reply_under_its_own_request(
    monkeypatch, pause_before_binding, submit_second,
):
    from tests.unit.test_offline_reply_ownership import _system, _text, _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    del manager.send_character_response  # Use the production UI publisher and its speech guard.
    session.on_text_delta = manager.handle_text_data
    manager.use_tts = True
    session.script = [
        [_text("answer A"), _text("", "stop")],
        [_text("answer B"), _text("", "stop")],
    ]
    manager.send_status = AsyncMock()
    first_ready, second_ready = asyncio.Event(), asyncio.Event()
    start_first, start_second = asyncio.Event(), asyncio.Event()

    async def before_binding():
        if pause_before_binding and not first_ready.is_set():
            first_ready.set()
            await start_first.wait()

    async def decide(text):
        if text == "A" and not pause_before_binding:
            first_ready.set()
            await start_first.wait()
        if text == "B":
            second_ready.set()
            await start_second.wait()
        return False

    manager._inject_pending_user_directives = before_binding
    manager._focus_inline_decision = decide
    async with asyncio.TaskGroup() as tasks:
        first = tasks.create_task(manager.stream_data({"input_type": "text", "data": "A", "request_id": "req-A"}))
        await asyncio.wait_for(first_ready.wait(), timeout=3)
        first_sid = manager.current_speech_id
        second = tasks.create_task(manager.stream_data({"input_type": "text", "data": "B", "request_id": "req-B"}))
        await asyncio.wait_for(second_ready.wait(), timeout=3)
        second_sid = manager.current_speech_id
        assert first_sid != second_sid
        start_first.set()
        await asyncio.wait_for(first, timeout=3)
        first_audio = list(manager.tts_pending_chunks)
        pending_request = manager._active_text_request_id
        pending_reply = manager._open_reply_turn
        if submit_second:
            start_second.set()
        else:
            second.cancel()

    expected = ["A", "B"] if submit_second else ["A"]
    manager.send_status.assert_not_awaited()
    transcripts = [m["data"] for m in manager.sync_message_queue.messages if m["type"] == "user"]
    assert [(m["data"], m.get("request_id")) for m in transcripts] == [(t, "req-" + t) for t in expected]
    frames = [m for m in manager.websocket.sent if m["type"] == "assistant_response"]
    expected_ids = {"req-A": first_sid}
    if submit_second:
        expected_ids["req-B"] = second_sid
    assert all(m["turn_id"] == expected_ids[m["request_id"]] for m in frames)
    assert [m["request_id"] for m in frames if m["isNewMessage"]] == list(expected_ids)
    for t in expected:
        assert "".join(m["text"] for m in frames if m["request_id"] == "req-" + t) == "answer " + t
    assert {sid for sid, _ in first_audio} == {first_sid}
    assert "".join(text for _, text in first_audio) == "answer A"
    if submit_second:
        assert {sid for sid, _ in manager.tts_pending_chunks} == {second_sid}
        assert "".join(text for _, text in manager.tts_pending_chunks) == "answer B"
    assert _system(manager) == [
        {"type": "system", "data": "turn end", "request_id": "req-" + t} for t in expected
    ]
    assert pending_request == "req-B"
    assert pending_reply.request_id == "req-B"
    assert manager._active_text_request_id is None
    assert manager._open_reply_turn is None


@pytest.mark.parametrize("second", ["cancel", "submit"])
@pytest.mark.parametrize("guard", ["retry", "truncated", "too_long"])
async def test_live_discard_owns_recovery_while_a_newer_request_is_only_preparing(
    monkeypatch, guard, second,
):
    import json
    from tests.unit.test_offline_reply_ownership import _LONG_BODY, _system, _text, _wire_text_path

    session, manager, notes = _wire_text_path(monkeypatch)
    del manager.send_character_response
    session.on_text_delta = manager.handle_text_data
    session.enable_response_guard = True
    session.max_response_rerolls = 1 if guard == "retry" else 0
    manager._get_text_guard_max_length = lambda: 8
    manager.use_tts = True
    manager.send_status = AsyncMock()
    ready = {name: asyncio.Event() for name in ("A", "B")}
    release = {name: asyncio.Event() for name in ("A", "B")}

    async def decide(text):
        ready[text].set()
        await release[text].wait()
        return False

    manager._focus_inline_decision = decide
    body = _LONG_BODY
    session.script = [[_text(body), _text("", "stop")]]
    if guard == "retry":
        session.script.append([_text("ok"), _text("", "stop")])
    session.script.append([_text("next"), _text("", "stop")])
    discard = manager.handle_response_discarded
    owners = []

    async def checked(*args, **kwargs):
        owner = kwargs["reply_turn"]
        owners.append((owner, session._active_reply_owner, manager._active_text_request_id))
        if guard == "truncated":
            # The current client normally commits a readable prefix directly.
            # Exercise the explicit truncation callback on this same live generation.
            args = (*args[:4], '{"code":"RESPONSE_LENGTH_TRUNCATED","text":"你好。"}')
        await discard(*args, **kwargs)

    manager.handle_response_discarded = checked
    async with asyncio.TaskGroup() as tasks:
        first = tasks.create_task(manager.stream_data({"input_type": "text", "data": "A", "request_id": "a"}))
        await asyncio.wait_for(ready["A"].wait(), timeout=3)
        later = tasks.create_task(manager.stream_data({"input_type": "text", "data": "B", "request_id": "b"}))
        await asyncio.wait_for(ready["B"].wait(), timeout=3)
        release["A"].set()
        await asyncio.wait_for(first, timeout=3)
        assert manager._active_text_request_id == "b"
        assert manager._open_reply_turn.request_id == "b"
        if second == "submit":
            release["B"].set()
        else:
            later.cancel()

    manager.send_status.assert_not_awaited()
    assert len(owners) == 1
    reply, live, reserved = owners[0]
    assert reply is live and reply.request_id == "a" and reserved == "b"
    notices = [m for m in manager.websocket.sent if m["type"] == "response_discarded"]
    assert [m["request_id"] for m in notices] == ["a"]
    assert notices[0]["will_retry"] == (guard == "retry")
    assert [m["data"] for m in manager.sync_message_queue.messages if m["type"] == "system"].count(
        "response_discarded_clear"
    ) == 1
    if guard != "retry":
        payload = json.loads(notices[0]["message"])
        assert payload["code"] == ("RESPONSE_LENGTH_TRUNCATED" if guard == "truncated" else "RESPONSE_TOO_LONG")
    published = manager.websocket.sent[manager.websocket.sent.index(notices[0]) + 1:]
    answer = [m for m in published if m["type"] == "assistant_response" and m.get("request_id") == "a"]
    assert {m["turn_id"] for m in answer} == {reply.speech_id}
    recovered = "".join(m["text"] for m in answer)
    assert recovered and recovered != body
    assert notes[0] == recovered
    if guard == "retry":
        assert recovered == "ok"
    if guard == "truncated":
        assert recovered == "你好。"
    assert [m["request_id"] for m in _system(manager) if m["data"] == "turn end"] == (
        ["a", "b"] if second == "submit" else ["a"]
    )
    assert manager._active_text_request_id is None


@pytest.mark.parametrize("boundary", ["handle_response_discarded", "_finish_tts_clear"])
async def test_late_discard_from_displaced_generator_cannot_recover_over_new_text(monkeypatch, boundary):
    from tests.unit.test_offline_reply_ownership import _LONG_BODY, _system, _text, _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    del manager.send_character_response
    session.on_text_delta = manager.handle_text_data
    session.enable_response_guard = True
    session.max_response_rerolls = 0
    manager._get_text_guard_max_length = lambda: 8
    manager.use_tts = True
    paused, resume = asyncio.Event(), asyncio.Event()
    discard = getattr(manager, boundary)
    first_ready, second_ready = asyncio.Event(), asyncio.Event()
    start_first, start_second = asyncio.Event(), asyncio.Event()
    newer_live, finish = asyncio.Event(), asyncio.Event()

    async def decide(text):
        if text == "A":
            first_ready.set()
            await start_first.wait()
        else:
            second_ready.set()
            await start_second.wait()
        return False

    async def wait_discard(*args, **kwargs):
        paused.set()
        await resume.wait()
        await discard(*args, **kwargs)

    async def park_newer():
        newer_live.set()
        await finish.wait()

    manager._focus_inline_decision = decide
    session.script = [[_text(_LONG_BODY), _text("", "stop")], [_text("next!"), park_newer, _text("", "stop")]]
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        first = tasks.create_task(manager.stream_data({"input_type": "text", "data": "A", "request_id": "a"}))
        await first_ready.wait()
        tasks.create_task(manager.stream_data({"input_type": "text", "data": "B", "request_id": "b"}))
        await second_ready.wait()
        setattr(manager, boundary, wait_discard)
        start_first.set()
        await paused.wait()
        start_second.set()
        await newer_live.wait()
        assert session._active_reply_owner.request_id == "b"
        sid = manager.current_speech_id
        manager.tts_pending_chunks.append((sid, "keep"))
        manager._tts_done_pending_until_ready = True
        resume.set()
        await first
        assert (sid, "keep") in manager.tts_pending_chunks
        assert manager._tts_done_pending_until_ready
        assert manager.current_speech_id == sid
        assert manager._active_text_request_id == "b"
        finish.set()

    # At the later boundary the original notice already landed before B started.
    notices = [m for m in manager.websocket.sent if m["type"] == "response_discarded"]
    assert [m["request_id"] for m in notices] == (["a"] if boundary == "_finish_tts_clear" else [])
    assert sum(m.get("data") == "response_discarded_clear" for m in manager.sync_message_queue.messages) == len(notices)
    assert all(m["request_id"] == "b" for m in manager.websocket.sent if m["type"] == "assistant_response")
    assert [(m["data"], m.get("request_id")) for m in _system(manager)] == [
        ("turn abandoned", "a"), ("turn end", "b"),
    ]
