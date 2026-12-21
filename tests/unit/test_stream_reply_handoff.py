"""Reply handoff across typed inputs, local reads and mini-game commands."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import core
from main_logic.role_runtime import install_work
from tests.unit.test_core_game_route_memory_contract import (
    _make_callback_media_manager,
    _make_offline_session_for_callback_media,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
def chat(monkeypatch):
    session = _make_offline_session_for_callback_media()
    session.handle_interruption = AsyncMock(return_value=False)
    session.stream_text = AsyncMock()
    manager = _make_callback_media_manager(session)
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(install_work, "try_local_read", AsyncMock(return_value=True))
    manager._start_turn_context = Mock(return_value=None)
    manager._collect_turn_context = AsyncMock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    manager.send_status = AsyncMock()
    manager._send_turn_abandoned = AsyncMock()
    manager.mirror_user_input = AsyncMock()
    manager._emit_agent_callback_turn_end = AsyncMock()
    manager._push_mini_game_magic_command_launch = AsyncMock()
    manager.tts_cache_lock = asyncio.Lock()
    return manager


def _message(manager, entry):
    if entry == "read":
        manager._role_runtime = SimpleNamespace(
            current=lambda: True, input_revision=1, component=lambda _: object(),
        )
    return {
        "input_type": "text", "source": "react-chat-window", "request_id": "old",
        "data": {"read": "/neko show journal", "game": "/一起看", "text": "hello"}[entry],
    }


@pytest.mark.parametrize("entry", ["read", "game", "text"])
@pytest.mark.parametrize("rotation", ["unchanged", "carried", "overtaken"])
async def test_input_waiting_for_tts_cache_only_clears_its_own_speech(chat, entry, rotation):
    manager = chat
    manager.tts_pending_chunks.append(("old-speech", "old"))
    interrupt_landed = asyncio.Event()
    land = manager._let_tts_interrupt_land

    async def acknowledge(*args, **kwargs):
        await land(*args, **kwargs)
        interrupt_landed.set()

    manager._let_tts_interrupt_land = acknowledge
    async with asyncio.TaskGroup() as tasks:
        async with manager.tts_cache_lock:
            tasks.create_task(manager.stream_data(_message(manager, entry)))
            await asyncio.wait_for(interrupt_landed.wait(), timeout=3)
            if rotation == "carried":
                manager.current_speech_id = "carried"
                manager._carry_reply_turn("old-speech", reply_in_progress=True)
            elif rotation == "overtaken":
                # Another source of speech need not change the role input revision.
                manager.current_speech_id = "new-speech"
                manager.tts_pending_chunks.append(("new-speech", "new"))
                manager._tts_done_pending_until_ready = True

    manager.send_status.assert_not_awaited()
    manager.session.handle_interruption.assert_awaited_once_with()
    if rotation == "overtaken":
        assert manager.tts_pending_chunks == [("new-speech", "new")]
        assert manager._tts_done_pending_until_ready
        assert manager.current_speech_id == "new-speech"
        assert manager.user_activity == []
        manager.session.stream_text.assert_not_awaited()
        manager._emit_agent_callback_turn_end.assert_not_awaited()
        manager._push_mini_game_magic_command_launch.assert_not_awaited()
        manager._send_turn_abandoned.assert_awaited_once_with("old")
    else:
        assert manager.tts_pending_chunks == []
        assert manager.user_activity == ["old-speech"]
        manager._send_turn_abandoned.assert_not_awaited()
        if entry == "text":
            manager.session.stream_text.assert_awaited_once()
        else:
            manager.session.stream_text.assert_not_awaited()
            manager._emit_agent_callback_turn_end.assert_awaited_once_with("old")
            if entry == "game":
                manager._push_mini_game_magic_command_launch.assert_awaited_once()


async def test_text_retry_cannot_claim_a_replaced_session_with_unchanged_speech(chat):
    first = chat.reply_turn_coordinator.next_text_input()
    first_sid = None
    previous = chat.session
    successor = _make_offline_session_for_callback_media()
    successor.stream_text = AsyncMock()
    land = chat._let_tts_interrupt_land

    async def acknowledge(*args, **kwargs):
        nonlocal first_sid
        await land(*args, **kwargs)
        async with chat.lock:
            if chat.current_speech_id == "old-speech":
                # The earlier text claimed the old interrupt while ours waited.
                first_sid = chat.reply_turn_coordinator.claim_user_speech(first)
                return
            # Retirement can detach the old client before the sid rotates.
            chat.session = successor
            chat.tts_pending_chunks.append((chat.current_speech_id, "new"))
            chat._tts_done_pending_until_ready = True

    chat._let_tts_interrupt_land = acknowledge
    await chat.stream_data(_message(chat, "text"))

    assert chat.session is successor
    previous.stream_text.assert_not_awaited()
    successor.stream_text.assert_not_awaited()
    assert chat.current_speech_id == first_sid
    assert chat.user_activity == []
    assert chat.tts_pending_chunks == [(first_sid, "new")]
    assert chat._tts_done_pending_until_ready
    chat._send_turn_abandoned.assert_awaited_once_with("old")


@pytest.mark.parametrize("entry", ["text", "game"])
@pytest.mark.parametrize("boundary", ["_interrupt_offline_reply", "_let_tts_interrupt_land", "send_user_activity"])
async def test_late_input_cleanup_cannot_take_back_a_newer_stream(chat, entry, boundary):
    interrupted = asyncio.Event()
    release = asyncio.Event()
    step = getattr(chat, boundary)

    async def delayed(*args, **kwargs):
        result = await step(*args, **kwargs)
        if not interrupted.is_set():
            interrupted.set()
            await release.wait()
        return result

    setattr(chat, boundary, delayed)
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(chat.stream_data(_message(chat, entry)))
        await asyncio.wait_for(interrupted.wait(), timeout=3)
        await chat.stream_data({"input_type": "text", "data": "newer", "request_id": "newer"})
        successor = chat.current_speech_id
        chat.tts_pending_chunks.append((successor, "new"))
        chat._tts_done_pending_until_ready = True
        release.set()

    chat.send_status.assert_not_awaited()
    assert chat.current_speech_id == successor != "old-speech"
    assert chat.tts_pending_chunks == [(successor, "new")]
    assert chat._tts_done_pending_until_ready
    expected_activity = 2 if boundary == "send_user_activity" else 1
    assert chat.user_activity == ["old-speech"] * expected_activity
    chat.session.stream_text.assert_awaited_once()
    assert chat.session.stream_text.await_args.args[0] == "newer"
    chat._emit_agent_callback_turn_end.assert_not_awaited()
    chat._push_mini_game_magic_command_launch.assert_not_awaited()
    chat._send_turn_abandoned.assert_awaited_once_with("old")


@pytest.mark.parametrize("entry", ["read", "text", "game"])
@pytest.mark.parametrize("boundary", ["_interrupt_offline_reply", "_let_tts_interrupt_land", "send_user_activity"])
async def test_carrying_the_same_reply_does_not_abandon_the_input(chat, entry, boundary):
    step = getattr(chat, boundary)

    async def carry(*args, **kwargs):
        result = await step(*args, **kwargs)
        chat.current_speech_id = "carried"
        chat._carry_reply_turn("old-speech", reply_in_progress=True)
        return result

    setattr(chat, boundary, carry)
    await chat.stream_data(_message(chat, entry))

    chat.send_status.assert_not_awaited()
    chat._send_turn_abandoned.assert_not_awaited()
    assert chat.user_activity == ["old-speech"]
    if entry == "text":
        chat.session.stream_text.assert_awaited_once()
    else:
        chat._emit_agent_callback_turn_end.assert_awaited_once_with("old")
        if entry == "game":
            chat._push_mini_game_magic_command_launch.assert_awaited_once()


@pytest.mark.parametrize("command", [False, True])
async def test_failed_interrupt_keeps_input_and_reports_only_old_speech(chat, monkeypatch, command):
    """The hook may change during a handoff. Its interrupted sid must not."""
    from main_logic.core import streaming, turn

    manager, session = chat, chat.session
    log = Mock()
    monkeypatch.setattr(turn if command else streaming, "logger", log)
    events = []

    async def fail_to_stop(client):
        events.append(("interrupt", client))
        # A hot swap or recovery can carry the interrupted turn to another id.
        manager.current_speech_id = "carried"
        manager._carry_reply_turn("old-speech")
        raise RuntimeError("private provider detail")

    async def clear(*, still_owned=None):
        if command:
            assert still_owned is not None and still_owned()
        events.append("tts")
        manager.send_user_activity = AsyncMock(side_effect=lambda sid: events.append(("activity", sid)))

    manager._interrupt_offline_reply = fail_to_stop
    manager.audio_resampler = Mock()
    manager.audio_resampler.clear.side_effect = lambda: events.append("resample")
    manager._clear_tts_pipeline = clear
    manager.mirror_user_input = AsyncMock(side_effect=lambda *a, **kw: events.append("mirror"))
    manager._emit_agent_callback_turn_end = AsyncMock(side_effect=lambda _: events.append("seal"))
    manager._push_mini_game_magic_command_launch = AsyncMock(side_effect=lambda _: events.append("launch"))
    session.stream_text = AsyncMock(side_effect=lambda *a, **kw: events.append("reply"))

    await manager._stream_data_now({
        "input_type": "text", "data": "/一起看" if command else "hello", "request_id": "input",
    })

    manager.send_status.assert_not_awaited()
    assert events == [
        ("interrupt", session), "resample", "tts", ("activity", "old-speech"),
        *(["mirror", "seal", "launch"] if command else ["reply"]),
    ]
    assert "RuntimeError" in str(log.warning.call_args_list)
    assert "private provider detail" not in str(log.warning.call_args_list)


async def test_game_waiting_for_manual_screenshot_cannot_interrupt_newer_text(monkeypatch):
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_offline_reply_ownership import _system, _text, _wire_text_path

    session, manager, notes = _wire_text_path(monkeypatch)
    manager.input_mode = "text"
    manager._start_turn_context = Mock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    manager._push_mini_game_magic_command_launch = AsyncMock()
    speaking, finish = asyncio.Event(), asyncio.Event()
    fresh = _png_b64(24, 24)

    async def validate(data):
        if data != fresh:
            await speaking.wait()
        return data

    async def hold_reply():
        await manager.stream_data({"input_type": "user_image", "data": fresh, "request_id": "later"})
        await session.stream_image(fresh, source="plugin")
        session.set_proactive_screenshot(fresh)
        speaking.set()
        await finish.wait()

    monkeypatch.setattr(core, "process_screen_data", validate)
    session.script = [[_text("first "), hold_reply, _text("last"), _text("", "stop")]]
    photo = {"input_type": "screen", "request_id": "old", "data": _png_b64(16, 16)}
    command = _message(manager, "game")
    manager.pair_visual_input(photo)
    manager.pair_visual_input(command)
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        upload = tasks.create_task(manager.stream_data(photo))
        tasks.create_task(manager.stream_data({"input_type": "text", "data": "next", "request_id": "next"}))
        # Reserve the command's order before yielding to the newer text.
        await manager.stream_after_attachments(command, [upload], session)
        manager._push_mini_game_magic_command_launch.assert_not_awaited()
        assert manager._active_text_request_id == "next"
        assert session._pending_images == [fresh]
        assert list(manager._request_staged_images) == [("later", fresh)]
        assert session._pending_plugin_images == [fresh]
        assert session._proactive_image_to_inject == fresh
        finish.set()

    assert notes == ["first last"]
    assert [(m["data"], m.get("request_id")) for m in _system(manager)] == [
        ("turn abandoned", "old"), ("turn end", "next"),
    ]


@pytest.mark.parametrize("boundary", ["screenshot", "turn_end"])
async def test_delayed_game_cannot_replace_newer_game(monkeypatch, boundary):
    from tests.unit.test_core_game_route_memory_contract import _FakeConnectedWebSocket
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_offline_reply_ownership import _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    manager.input_mode = "text"
    old_socket = manager.websocket
    command = _message(manager, "game")
    paused, launched = asyncio.Event(), asyncio.Event()
    fresh = _png_b64(24, 24)
    seal = manager._emit_agent_callback_turn_end

    async def validate(data):
        paused.set()
        await launched.wait()
        return data

    async def pause_after_seal(request_id):
        await seal(request_id)
        if request_id == "old":
            paused.set()
            await launched.wait()

    async def launch_next():
        await paused.wait()
        manager.websocket = _FakeConnectedWebSocket()
        await manager.stream_data({"input_type": "text", "data": "/足球", "request_id": "next"})
        await session.stream_image(fresh, source="plugin")
        launched.set()

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(launch_next())
        if boundary == "screenshot":
            monkeypatch.setattr(core, "process_screen_data", validate)
            photo = {"input_type": "screen", "request_id": "old", "data": _png_b64(16, 16)}
            manager.pair_visual_input(photo)
            receipt = manager.pair_visual_input(command)
            upload = tasks.create_task(manager.stream_data(photo))
            await manager.stream_after_attachments(command, [upload], session, source_socket=old_socket)
            assert receipt.retired
        else:
            manager._emit_agent_callback_turn_end = pause_after_seal
            await manager.stream_data(command)

    # An early withdrawal may prevent this lightweight host from ever
    # creating a ledger. No attachment may survive the completed upload.
    assert not session._pending_images and not getattr(manager, "_request_staged_images", None)
    assert [m["game_type"] for m in manager.websocket.sent if m.get("action") == "open_game"] == ["soccer"]
    assert manager.websocket.sent[0] == {"type": "system", "data": "turn end agent_callback", "request_id": "next"}
    assert len(manager.websocket.sent) == 2
    old_notice = "turn abandoned" if boundary == "screenshot" else "turn end agent_callback"
    assert old_socket.sent == [{"type": "system", "data": old_notice, "request_id": "old"}]
    assert session._pending_plugin_images == [fresh]
    assert not session.requests


@pytest.mark.parametrize("voice_input", [False, True])
async def test_game_rechecks_realtime_input_after_sealing(chat, voice_input):
    session = chat.session = object.__new__(core.OmniRealtimeClient)
    session._has_server_vad = False
    session._connection_generation = 1
    session._current_turn_host_id = chat.current_speech_id
    session.get_host_turn_id = chat.read_current_speech_id
    session.on_response_done = AsyncMock()
    session.on_sid_rotate = chat.rotate_speech_id_for_response_done

    async def seal(_):
        if voice_input:
            session._note_voice_handoff_input_open()
        else:
            await session._notify_turn_finished()

    chat._emit_agent_callback_turn_end.side_effect = seal
    await chat.stream_data(_message(chat, "game"))
    chat._emit_agent_callback_turn_end.assert_awaited_once_with("old")
    chat._send_turn_abandoned.assert_not_awaited()
    if voice_input:
        assert chat.current_speech_id == "old-speech"
        chat._push_mini_game_magic_command_launch.assert_not_awaited()
        assert chat.reply_turn_coordinator._submitted_text == 0
    else:
        assert chat.current_speech_id != "old-speech"
        chat._push_mini_game_magic_command_launch.assert_awaited_once_with("watch-together")


async def test_mini_game_handoff_rechecks_live_client_after_taking_lock(monkeypatch):
    from main_logic.core import turn

    manager = _make_callback_media_manager(_make_offline_session_for_callback_media())
    manager._interrupt_offline_reply = AsyncMock()
    manager._clear_tts_pipeline = AsyncMock()
    manager.lock = asyncio.Lock()
    coordinator = manager.reply_turn_coordinator
    async with manager.lock:
        task = asyncio.create_task(coordinator.interrupt_for_text_input(mini_game_command=True))
        await asyncio.sleep(0)
        assert not task.done()
        manager.session = object.__new__(core.OmniRealtimeClient)
        manager.current_speech_id = "live"
    assert await task
    manager._interrupt_offline_reply.assert_not_awaited()
    manager._clear_tts_pipeline.assert_awaited_once_with()
    assert manager.user_activity == ["live"]

    monkeypatch.setattr(turn, "OmniOfflineClient", type(manager.session))
    manager._interrupt_offline_reply.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await coordinator.interrupt_for_text_input(mini_game_command=True)
    manager._interrupt_offline_reply.assert_awaited_once_with(manager.session)
    manager._clear_tts_pipeline.assert_awaited_once_with()
    assert manager.user_activity == ["live"]


async def test_late_tts_ack_does_not_drain_successor_audio(chat):
    manager = chat
    manager.tts_thread = SimpleNamespace(is_alive=lambda: True)
    manager._interrupt_offline_reply = AsyncMock(return_value=False)
    runtime = manager._snapshot_tts_runtime()
    successor = ("new-speech", b"next")

    def acknowledge(generation):
        manager.current_speech_id = "new-speech"
        manager.tts_response_queue.put(successor)
        runtime.resolve_interrupt_ack(generation)

    def interrupt(message):
        action, generation = message
        assert action == "__interrupt__"
        asyncio.get_running_loop().call_soon(acknowledge, generation)

    manager.tts_request_queue.put = interrupt
    await manager.stream_data(_message(manager, "text"))

    assert runtime.acked_interrupt_generation == 1
    manager.session.stream_text.assert_not_awaited()
    assert manager.tts_response_queue.messages == [successor]
    assert manager.user_activity == []


@pytest.mark.parametrize("carried", [False, True])
async def test_late_claim_respects_speech_started_under_the_lock(chat, carried):
    chat.lock = asyncio.Lock()
    entered = asyncio.Event()
    job = Mock()
    chat._start_turn_context.return_value = job

    async def activity(_):
        await chat.lock.acquire()
        entered.set()

    chat.send_user_activity = activity
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(chat.stream_data(_message(chat, "text")))
        await asyncio.wait_for(entered.wait(), timeout=3)
        chat.current_speech_id = "new"
        if carried:
            chat._carry_reply_turn("old-speech", reply_in_progress=True)
        chat.lock.release()

    chat.send_status.assert_not_awaited()
    if carried:
        chat.session.stream_text.assert_awaited_once()
        chat._send_turn_abandoned.assert_not_awaited()
        job.cancel.assert_not_called()
    else:
        assert chat.current_speech_id == "new"
        chat.session.stream_text.assert_not_awaited()
        chat._send_turn_abandoned.assert_awaited_once_with("old")
        job.cancel.assert_called_once_with()


@pytest.mark.parametrize("boundary", ["send_user_activity", "_inject_pending_user_directives", "_focus_inline_decision"])
@pytest.mark.parametrize("arrival", ["staged", "late"])
async def test_abandoned_text_cannot_discard_a_new_sessions_image(chat, monkeypatch, boundary, arrival):
    from main_logic.session_state import rotate_manager_speech_id
    from tests.unit.test_offline_provider_frame_publish import _png_b64

    chat._init_session_lifecycle_state()
    old = chat.session
    successor = _make_offline_session_for_callback_media()
    del successor.stream_image  # Use the offline client's real attachment queue.
    successor.stream_text = AsyncMock()
    photo = _png_b64(16, 16)
    monkeypatch.setattr(core, "process_screen_data", AsyncMock(return_value=photo))
    text = _message(chat, "text")
    frame = {"input_type": "user_image", "data": photo, "request_id": text["request_id"]}
    waiting = asyncio.Event()
    release = asyncio.Event()

    async def hold_old_text(*args, **kwargs):
        waiting.set()
        await release.wait()
        return False

    setattr(chat, boundary, hold_old_text)
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(chat.stream_data(text))
        await asyncio.wait_for(waiting.wait(), timeout=3)
        # A fresh session can receive the same frontend id. Each session gets
        # just one request, and only the successor receives an attachment.
        chat._session_generation += 1
        chat.session = successor
        rotate_manager_speech_id(chat, "successor-speech")
        if arrival == "staged":
            await chat.stream_data(frame)
            assert successor._pending_images == [photo]
        release.set()

    old.stream_text.assert_not_awaited()
    successor.stream_text.assert_not_awaited()
    chat.send_status.assert_not_awaited()
    if arrival == "late":
        await chat.stream_data(frame)
    assert successor._pending_images == [photo]
    assert list(chat._request_staged_images) == [(frame["request_id"], photo)]
    assert not chat._should_drop_magic_command_image(frame["request_id"])


@pytest.mark.parametrize("boundary", ["fit", "transcript"])
@pytest.mark.parametrize("voice_finishes_first", [False, True])
async def test_slow_text_cannot_displace_an_external_voice_reply(monkeypatch, boundary, voice_finishes_first):
    from main_logic.omni_offline_client import _streaming
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_offline_reply_ownership import _system, _text, _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    del manager.send_character_response
    manager.send_user_activity = AsyncMock()
    manager._start_turn_context = Mock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    manager.use_tts = True
    session.on_text_delta = manager.handle_text_data
    monkeypatch.setattr(core, "process_screen_data", AsyncMock(side_effect=lambda data: data))
    paused, resume = asyncio.Event(), asyncio.Event()
    speaking, finish = asyncio.Event(), asyncio.Event()
    target, method = (
        (_streaming, "fit_images_to_turn_budget") if boundary == "fit"
        else (manager, "handle_input_transcript")
    )
    original = getattr(target, method)

    async def delay_text(*args, **kwargs):
        paused.set()
        await resume.wait()
        return await original(*args, **kwargs)

    async def hold_voice():
        speaking.set()
        await finish.wait()

    monkeypatch.setattr(target, method, delay_text)
    session.script = [
        [_text("voice first "), hold_voice, _text("and last"), _text("", "stop")],
        [_text("stale"), _text("", "stop")],
    ]
    next_photo = _png_b64(24, 24)
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        await manager.stream_data({"input_type": "user_image", "request_id": "old", "data": _png_b64(16, 16)})
        old = tasks.create_task(manager.stream_data(_message(manager, "text")))
        await paused.wait()
        # Independent ASR interrupts at speech onset, before submitting its final.
        await manager._interrupt_offline_reply(session)
        await manager.handle_new_message()
        voice_sid = manager.current_speech_id
        voice = tasks.create_task(session.submit_external_voice_turn("voice", turn_id="asr-1"))
        await speaking.wait()
        await manager.stream_data({"input_type": "user_image", "request_id": "next", "data": next_photo})
        if voice_finishes_first:
            finish.set()
            await voice
        resume.set()
        await old
        finish.set()

    assert len(session.requests) == 1
    assert manager.current_speech_id == voice_sid
    frames = [m for m in manager.websocket.sent if m["type"] == "assistant_response"]
    assert {(m["turn_id"], m.get("request_id")) for m in frames} == {(voice_sid, None)}
    assert "".join(m["text"] for m in frames) == "voice first and last"
    assert {sid for sid, _ in manager.tts_pending_chunks} == {voice_sid}
    assert "".join(text for _, text in manager.tts_pending_chunks) == "voice first and last"
    expected = [("turn abandoned", "old"), ("turn end", None)]
    if voice_finishes_first:
        expected.reverse()
    assert [(m["data"], m.get("request_id")) for m in _system(manager)] == expected
    assert session._pending_images == [next_photo]
    assert list(manager._request_staged_images) == [("next", next_photo)]


@pytest.mark.parametrize("successor", ["carried", "pending_text"])
async def test_submitted_text_survives_a_rotation_without_a_new_reply(chat, successor):
    await chat.stream_data(_message(chat, "text"))
    check_submission = chat.session.stream_text.await_args.kwargs["check_submission"]
    async with chat.lock:
        if successor == "carried":
            previous = chat.current_speech_id
            chat.current_speech_id = "carried"
            chat._carry_reply_turn(previous)
        else:
            coordinator = chat.reply_turn_coordinator
            coordinator.claim_user_speech(coordinator.next_text_input())
    check_submission()


@pytest.mark.parametrize("proactive", [False, True])
async def test_speech_rotation_preserves_an_unrelated_text_reservation(chat, proactive):
    chat.send_user_activity = AsyncMock()
    chat._begin_reply_turn(speech_id=chat.current_speech_id, request_id="old")
    chat._active_text_request_id = "old" if proactive else "newer"
    assert await chat.handle_new_message(still_owned=(lambda: True) if proactive else None)
    assert chat._active_text_request_id == ("old" if proactive else "newer")
    chat._send_turn_abandoned.assert_not_awaited()


@pytest.mark.parametrize("boundary", [
    "_inject_pending_user_directives", "_focus_inline_decision", "handle_input_transcript",
])
@pytest.mark.parametrize("cancel_later", [False, True])
async def test_later_text_claim_cannot_revive_text_cut_by_voice(monkeypatch, boundary, cancel_later):
    from tests.unit.test_offline_reply_ownership import _system, _text, _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    manager.send_user_activity = AsyncMock()
    manager._start_turn_context = Mock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    paused, resume = asyncio.Event(), asyncio.Event()
    claimed, submit = asyncio.Event(), asyncio.Event()
    original = getattr(manager, boundary)

    async def pause_old(*args, **kwargs):
        paused.set()
        await resume.wait()
        return await original(*args, **kwargs)

    async def hold_later(text):
        if text == "next":
            claimed.set()
            await submit.wait()
        return False

    setattr(manager, boundary, pause_old)
    session.script = [[_text(reply), _text("", "stop")] for reply in ("voice reply", "next reply", "stale")]
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        old = tasks.create_task(manager.stream_data(_message(manager, "text")))
        await paused.wait()
        setattr(manager, boundary, original)
        await manager._interrupt_offline_reply(session)
        await manager.handle_new_message()
        await session.submit_external_voice_turn("voice", turn_id="asr-1")
        manager._focus_inline_decision = hold_later
        later = tasks.create_task(manager.stream_data({"input_type": "text", "data": "next", "request_id": "next"}))
        await claimed.wait()
        later_sid = manager.current_speech_id
        if cancel_later:
            later.cancel()
            with pytest.raises(asyncio.CancelledError):
                await later
        resume.set()
        await old
        before_submit = len(session.requests)
        submit.set()

    assert before_submit == 1
    assert manager.current_speech_id == later_sid
    assert [r[-1].content for r in session.requests] == (["voice"] if cancel_later else ["voice", "next"])
    notices = [("turn end", None), ("turn abandoned", "old")]
    if not cancel_later:
        notices.append(("turn end", "next"))
    assert [(m["data"], m.get("request_id")) for m in _system(manager)] == notices


@pytest.mark.parametrize("cancel_flush", [False, True])
async def test_voice_cuts_sticker_resolution_but_keeps_undispatched_fifo_tail(chat, cancel_flush):
    chat.send_user_activity = AsyncMock()
    chat._schedule_deferred_sticker_flush = Mock()
    chat._enqueue_deferred_stickers({"request_id": "stickers", "sticker_items": ["wave"]})
    resolving, resume = asyncio.Event(), asyncio.Event()

    async def stickers(items):
        resolving.set()
        await resume.wait()
        return "wave", "wave", 1

    chat._resolve_sticker_items_text = stickers
    chat._starting_session_count = 1
    chat.session_ready = False
    for text in ("old", "next"):
        await chat.stream_data({"input_type": "text", "data": text, "request_id": text})
    chat._starting_session_count = 0
    chat.session_ready = True
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        flush = tasks.create_task(chat._flush_pending_input_data())
        await resolving.wait()
        await chat.handle_new_message()
        if cancel_flush:
            flush.cancel()
            with pytest.raises(asyncio.CancelledError):
                await flush
        resume.set()
    if cancel_flush:
        await chat._flush_pending_input_data()

    chat._send_turn_abandoned.assert_awaited_once_with("old")
    assert [c.args[0] for c in chat.session.stream_text.await_args_list] == ["wave\nnext"]
    assert not chat.pending_input_data
