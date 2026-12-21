# -*- coding: utf-8 -*-
"""Unit tests for non-interrupting sticker queueing, TTS-done flushing, and voice protection."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.core.manager import LLMSessionManager
from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.omni_realtime_client import OmniRealtimeClient


def _make_manager(tmp_path: Path, *, session, use_tts: bool = True):
    mgr = LLMSessionManager.__new__(LLMSessionManager)
    stickers_dir = tmp_path / "user_stickers"
    project_root = Path(__file__).resolve().parents[2]
    mgr._config_manager = SimpleNamespace(
        app_docs_dir=tmp_path,
        anchor_root=tmp_path,
        user_stickers_dir=stickers_dir,
        project_root=project_root,
        ensure_user_stickers_directory=lambda: (stickers_dir.mkdir(parents=True, exist_ok=True), True)[1],
    )
    mgr.lanlan_name = "Yui"
    mgr.user_language = "zh-CN"
    mgr.is_active = True
    mgr.session = session
    mgr.session_ready = True
    mgr.lock = asyncio.Lock()
    mgr.input_cache_lock = asyncio.Lock()
    mgr.pending_input_data = []
    mgr._starting_session_count = 0
    mgr._reply_setup_depth = 0
    mgr._bg_tasks = set()
    mgr.pending_agent_callbacks = []
    mgr.is_hot_swap_imminent = False
    mgr.is_preparing_new_session = False
    mgr.use_tts = use_tts
    mgr.tts_thread = SimpleNamespace(is_alive=lambda: True) if use_tts else None
    mgr._tts_completion_supported = use_tts
    mgr._tts_audio_output_supported = use_tts
    mgr.current_speech_id = "speech-1"
    mgr._tts_replay_speech_id = "speech-1" if use_tts else None
    mgr._tts_audio_done_speech_id = None
    mgr._open_reply_turn = None
    mgr._pending_sticker_items = []
    mgr._pending_sticker_meta = None
    mgr._pending_sticker_flush_scheduled = False
    mgr._pending_sticker_epoch = 0
    mgr._turn_wrap_up_owed = False
    mgr._voice_turn_wrap_up_hold = None

    sent_ws: list[dict] = []

    from starlette.websockets import WebSocketState

    class _FakeWS:
        client_state = WebSocketState.CONNECTED

        async def send_json(self, payload: dict):
            sent_ws.append(payload)

    mgr.websocket = _FakeWS()
    mgr._sent_ws = sent_ws
    return mgr


@pytest.mark.asyncio
@pytest.mark.parametrize("input_type", ["user_image", "avatar_drop_image"])
async def test_swap_during_handoff_replay_abandons_only_the_stale_caption(monkeypatch, input_type):
    from main_logic import core
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_offline_reply_ownership import _bind_like_lifecycle, _client, _system, _text, _wire_text_path

    old, manager, _ = _wire_text_path(monkeypatch)
    manager.session = object.__new__(OmniRealtimeClient)
    manager._start_turn_context = Mock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    new = _client()
    _bind_like_lifecycle(manager, new)
    new.script = [[_text("answer"), _text("", "stop")]]
    first, delayed = _png_b64(16, 16), _png_b64(24, 24)
    starting, ready = asyncio.Event(), asyncio.Event()
    validating, release = asyncio.Event(), asyncio.Event()

    async def start(*args, **kwargs):
        starting.set()
        await ready.wait()
        manager.session = old
        manager.session_ready = manager.is_active = True

    async def validate(data):
        if data == delayed:
            validating.set()
            await release.wait()
        return data

    manager.end_session = AsyncMock()
    manager.start_session = start
    monkeypatch.setattr(core, "process_screen_data", validate)
    owner = {"request_id": "A", "_attachment_request_id": "socket:A"}
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        # The initiating upload stages first, then replays frames buffered during the handoff.
        tasks.create_task(manager.stream_data({"input_type": "user_image", "input_kind": "image_only", "data": first}))
        await starting.wait()
        await manager.stream_data({**owner, "input_type": input_type, "data": delayed})
        await manager.stream_data({**owner, "input_type": "text", "data": "look"})
        assert len(manager.pending_input_data) == 2
        ready.set()
        await validating.wait()
        assert old._pending_images == [first]
        manager.session = new
        release.set()

    await manager.stream_data({"request_id": "B", "input_type": "text", "data": "next"})
    assert [request[-1].content for request in new.requests] == ["next"]
    assert [(m["data"], m["request_id"]) for m in _system(manager)] == [("turn abandoned", "A"), ("turn end", "B")]
    assert not old.requests and not new._pending_images and not manager.pending_input_data


@pytest.mark.asyncio
async def test_stickers_do_not_interrupt_llm_or_tts_and_merge_on_audio_done(tmp_path, monkeypatch):
    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    offline._is_responding = True
    mgr = _make_manager(tmp_path, session=offline, use_tts=True)

    interrupt_mock = AsyncMock()
    clear_tts_mock = AsyncMock()
    user_activity_mock = AsyncMock()
    flushed_calls: list[dict] = []

    mgr._interrupt_offline_reply = interrupt_mock
    mgr._clear_tts_pipeline = clear_tts_mock
    mgr.send_user_activity = user_activity_mock
    mgr._ensure_offline_session_for_text_input = AsyncMock(return_value=True)

    # 1. Assistant is generating LLM text -> sticker 1 queues without interrupting.
    await mgr._process_stream_data_internal(
        {
            "action": "stream_data",
            "input_type": "text",
            "input_kind": "sticker",
            "sticker_items": [{"id": "builtin-cat-happy"}],
            "request_id": "req-1",
        }
    )
    assert len(mgr._pending_sticker_items) == 1
    assert interrupt_mock.await_count == 0
    assert clear_tts_mock.await_count == 0
    assert user_activity_mock.await_count == 0
    assert any(msg.get("type") == "sticker_queued" for msg in mgr._sent_ws)

    # 2. LLM finishes text, but TTS generation has NOT emitted audio_done yet ->
    #    sticker 2 ALSO queues and merges into the same batch.
    offline._is_responding = False
    await mgr._process_stream_data_internal(
        {
            "action": "stream_data",
            "input_type": "text",
            "input_kind": "sticker",
            "sticker_items": [{"id": "builtin-cat-angry"}],
            "request_id": "req-2",
        }
    )
    assert len(mgr._pending_sticker_items) == 2
    assert interrupt_mock.await_count == 0

    # 3. TTS generation finishes (audio_done) -> queued stickers flush as ONE merged turn.
    monkeypatch.setattr("utils.theater_activity.is_theater_active", lambda _name: False)
    monkeypatch.setattr("utils.external_route_registry.get_active_external_route", lambda _name: None)

    async def _capture_process(msg: dict, **_kw):
        flushed_calls.append(msg)

    mgr._process_stream_input = _capture_process
    mgr._note_tts_audio_generation_done("speech-1")

    for _ in range(10):
        await asyncio.sleep(0)
        if flushed_calls:
            break

    assert len(flushed_calls) == 1
    merged = flushed_calls[0]
    assert merged["input_kind"] == "sticker"
    assert merged["no_interrupt"] is True
    assert [it["id"] for it in merged["sticker_items"]] == [
        "builtin-cat-happy",
        "builtin-cat-angry",
    ]
    assert mgr._pending_sticker_items == []

    # Verify the merged items resolve to BOTH full AI descriptions and short memory labels.
    prompt_text, memory_text, count = await mgr._resolve_sticker_items_text(merged["sticker_items"])
    assert count == 2
    assert "粉色小花" in prompt_text
    assert "红十字怒气符号" in prompt_text
    assert "开心转圈" in memory_text and "气鼓鼓" in memory_text


@pytest.mark.asyncio
@pytest.mark.parametrize("delivery", ["queued", "merged", "requeued", "merged_requeued", "absorbed"])
async def test_deferred_sticker_photos_follow_their_websocket_turn(monkeypatch, delivery):
    from starlette.websockets import WebSocketState

    from main_logic import core
    from main_routers import terminal_control
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _text, _turn_ends, _wire_text_path
    from tests.unit.test_terminal_control import _LiveSocket, _close, _connect, _install, _until

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", Mock())
    session, manager, _ = _wire_text_path(monkeypatch)
    manager.input_mode = "text"
    manager.cleanup = AsyncMock()
    session.script = [[_text("ok"), _text("", "stop")] for _ in range(2)]
    monkeypatch.setattr(core, "process_screen_data", AsyncMock(side_effect=lambda data: data))
    monkeypatch.setattr("utils.theater_activity.is_theater_active", lambda _name: False)
    terminal_control.reset_for_tests()
    _install(monkeypatch, manager)
    socket = _LiveSocket("chat", "page")
    socket.client_state = WebSocketState.CONNECTED
    endpoint = _connect(socket)

    def photo(request_id, size):
        socket.push({
            "action": "stream_data", "input_type": "user_image", "request_id": request_id,
            "data": _png_b64(size, size),
        })

    def text(request_id, data, **fields):
        socket.push({
            "action": "stream_data", "input_type": "text", "source": "react-chat-window",
            "request_id": request_id, "data": data, **fields,
        })

    def queued():
        return [frame["request_id"] for frame in socket.frames() if frame.get("type") == "sticker_queued"]

    async def sticker(request_id):
        text(request_id, "", input_kind="sticker", sticker_items=[{"label": request_id}])
        await _until(lambda: request_id in queued())

    try:
        await _until(lambda: manager.websocket is socket)
        # Only the router knows the socket-scoped identity of each attachment.
        photo("other", 32)
        photo("wave", 16)
        session._is_responding = delivery != "requeued"
        if delivery in ("requeued", "merged_requeued"):
            resolve = manager._resolve_sticker_items_text

            async def reply_starts_during_resolution(items):
                result = await resolve(items)
                session._is_responding = True
                manager._resolve_sticker_items_text = resolve
                return result

            manager._resolve_sticker_items_text = reply_starts_during_resolution
        await sticker("wave")
        two_images = delivery in ("merged", "merged_requeued", "absorbed")
        if two_images:
            photo("smile", 24)
        if delivery in ("merged", "merged_requeued"):
            await sticker("smile")
        if delivery == "merged_requeued":
            session._is_responding = False
            manager._note_tts_audio_generation_done(manager.current_speech_id)
            await _until(lambda: len(queued()) == 3)
        assert not session.requests

        session._is_responding = False
        if delivery == "absorbed":
            text("smile", "look")
        else:
            manager._note_tts_audio_generation_done(manager.current_speech_id)
        await _until(lambda: _turn_ends(manager))
        assert len(session.requests) == 1
        expected = [(16, 16), (24, 24)] if two_images else [(16, 16)]
        assert [_decode(data).size for data in _attached_b64(session.requests)] == expected
        assert _turn_ends(manager)[0]["request_id"] == ("smile" if two_images else "wave")

        # The unrelated request staged first still owns its image.
        text("other", "later")
        await _until(lambda: len(_turn_ends(manager)) == 2)
        assert [_decode(data).size for data in _attached_b64(session.requests[-1:])] == [(32, 32)]
        assert not session.has_pending_images()
    finally:
        await _close((socket, endpoint))
        terminal_control.reset_for_tests()


@pytest.mark.asyncio
@pytest.mark.parametrize(("speaking", "queued_owner"), [
    (False, None), (True, "other:P"), (True, "chat:P"), (False, "chat:P"),
])
async def test_empty_sticker_retires_only_unclaimed_photos(monkeypatch, speaking, queued_owner):
    from main_logic import core
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_offline_reply_ownership import _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    monkeypatch.setattr(core, "process_screen_data", AsyncMock(side_effect=lambda data: data))
    empty = {
        "input_type": "text", "input_kind": "sticker", "data": "", "sticker_items": [],
        "request_id": "P", "_attachment_request_id": "chat:P",
    }
    for owner, size in (("other:P", 16), ("chat:P", 24)):
        await manager.stream_data({
            "input_type": "user_image", "data": _png_b64(size, size),
            "request_id": "P", "_attachment_request_id": owner,
        })
    photos = dict(manager._request_staged_images)
    assert set(photos) == {"other:P", "chat:P"}
    if queued_owner:
        session._is_responding = True
        await manager.stream_data(dict(empty, sticker_items=["wave"], _attachment_request_id=queued_owner))
    queued = list(getattr(manager, "_pending_sticker_items", ()))

    session._is_responding = speaking
    await manager.stream_data(empty)

    if queued_owner != "chat:P":
        del photos["chat:P"]
    assert dict(manager._request_staged_images) == photos
    assert session._pending_images == list(photos.values())
    assert getattr(manager, "_pending_sticker_items", []) == queued
    assert not session.requests


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["cancel", "error", "cached_cancel"])
async def test_failed_sticker_resolution_preserves_queued_photos_for_one_retry(monkeypatch, stop):
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _text, _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    monkeypatch.setattr("utils.theater_activity.is_theater_active", lambda _name: False)
    monkeypatch.setattr("utils.external_route_registry.get_active_external_route", lambda _name: None)
    manager.send_status = AsyncMock()

    def sticker(name, size):
        owner = f"photo-{name}"
        image = _png_b64(size, size)
        session._pending_images.append(image)
        manager._record_request_staged_image(owner, image)
        return {
            "input_type": "text", "input_kind": "sticker", "sticker_items": [name],
            "request_id": name, "_attachment_request_id": owner,
        }

    session._is_responding = True
    await manager.stream_data(sticker("old", 16))
    session._is_responding = False
    queued = list(manager._pending_sticker_items)
    assert [item["id"] for item in queued] == ["old"]
    cached = stop == "cached_cancel"
    if cached:
        manager.pending_input_data.append(sticker("new", 24))
    pending = list(manager.pending_input_data)
    photos = list(manager._request_staged_images)
    flush = manager._flush_pending_input_data if cached else manager._flush_deferred_stickers
    # Observe any immediate re-arm without letting a persistent failure spin.
    manager._fire_task = Mock(side_effect=lambda coro: coro.close())
    error = RuntimeError("resolution failed") if stop == "error" else asyncio.CancelledError()
    manager._resolve_sticker_items_text = AsyncMock(side_effect=error)
    if stop == "error":
        await flush()
    else:
        with pytest.raises(asyncio.CancelledError):
            await flush()

    expected = ["old", "new"] if cached else ["old"]
    manager._resolve_sticker_items_text.assert_awaited_once()
    attempted = manager._resolve_sticker_items_text.await_args.args[0]
    assert [item["id"] for item in attempted] == expected
    assert not session.requests
    if stop == "error":
        assert manager._pending_sticker_items == [dict(queued[0], _prepare_retry=True)]
        assert manager._pending_sticker_items[0] is not queued[0]
        assert "_prepare_retry" not in queued[0]
    else:
        assert manager._pending_sticker_items == queued
    assert manager._pending_sticker_meta["request_id"] == "old"
    assert manager.pending_input_data == pending
    assert list(manager._request_staged_images) == photos
    assert session._pending_images == [image for _, image in photos]
    assert not getattr(manager, "_pending_sticker_flush_scheduled", False)
    manager._fire_task.assert_not_called()

    # Only the cache owns the new frame. The retry must resolve each sticker once.
    manager._fire_task = asyncio.ensure_future
    manager._resolve_sticker_items_text = AsyncMock(return_value=("stickers", "stickers", len(photos)))
    session.script = [[_text("ok"), _text("", "stop")]]
    await flush()
    manager._resolve_sticker_items_text.assert_awaited_once()
    items = manager._resolve_sticker_items_text.await_args.args[0]
    assert [item["id"] for item in items] == expected
    assert len(session.requests) == 1
    assert [_decode(data).width for data in _attached_b64(session.requests)] == ([16, 24] if cached else [16])
    assert not manager.pending_input_data and not manager._pending_sticker_items
    assert not manager._request_staged_images and not session._pending_images


@pytest.mark.asyncio
@pytest.mark.parametrize("reset", [False, True])
@pytest.mark.parametrize("cancel", [False, True])
async def test_absorbed_sticker_photos_survive_failed_image_preparation(monkeypatch, reset, cancel):
    from main_logic.omni_offline_client import _streaming
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _text, _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    manager._schedule_deferred_sticker_flush = Mock()
    manager.send_status = AsyncMock()
    manager._resolve_sticker_items_text = AsyncMock(return_value=("stickers", "stickers", 1))
    fitting, release = asyncio.Event(), asyncio.Event()

    def stage(request, size, sticker=None):
        owner = f"socket:{request}"
        photo = _png_b64(size, size)
        session._pending_images.append(photo)
        manager._record_request_staged_image(owner, photo)
        if sticker:
            manager._enqueue_deferred_stickers({
                "request_id": request, "_attachment_request_id": owner, "sticker_items": [sticker],
            })
        return owner, photo

    async def fail_fit(*args):
        fitting.set()
        await release.wait()
        raise RuntimeError("image preparation failed")

    old = stage("S", 16, "old")
    stage("A", 20)
    with monkeypatch.context() as patch:
        patch.setattr(_streaming, "fit_images_to_turn_budget", fail_fit)
        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            task = tasks.create_task(manager.stream_data({
                "input_type": "text", "request_id": "A", "_attachment_request_id": "socket:A", "data": "A",
            }))
            await fitting.wait()
            assert not session._pending_images and not manager._pending_sticker_items
            if reset:
                manager._clear_pending_stickers()
            # Staging while A holds the pictures prunes their ownership records.
            new = stage("S" if reset else "T", 24, "new")
            assert list(manager._request_staged_images) == [new]
            if cancel:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                release.set()

    kept = [new] if reset else [old, new]
    assert not session.requests
    assert [item["id"] for item in manager._pending_sticker_items] == (["new"] if reset else ["old", "new"])
    assert session._pending_images == [image for _, image in kept]
    assert sorted(manager._request_staged_images) == kept
    assert all(not manager._should_drop_magic_command_image(owner) for owner, _ in kept)

    session.script = [[_text("ok"), _text("", "stop")]]
    await manager.stream_data({"input_type": "text", "request_id": "C", "data": "C"})
    assert [_decode(image).width for image in _attached_b64(session.requests)] == ([24] if reset else [16, 24])
    assert not manager._pending_sticker_items and not manager._request_staged_images and not session._pending_images


@pytest.mark.asyncio
@pytest.mark.parametrize(("stage", "interruption"), [
    ("photo", "cancel"), ("photo", "superseded"), ("resolution", "cancel"), ("resolution", "superseded"),
])
async def test_sticker_preparation_failure_allows_one_retry_per_item(monkeypatch, stage, interruption):
    from main_logic.core.reply_turn import TextSubmissionSuperseded
    from main_logic.omni_offline_client import _streaming
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_offline_reply_ownership import _text, _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    monkeypatch.setattr("utils.theater_activity.is_theater_active", lambda _name: False)
    monkeypatch.setattr("utils.external_route_registry.get_active_external_route", lambda _name: None)
    manager.send_status = AsyncMock()
    prepare = AsyncMock()
    photos = {}
    if stage == "resolution":
        manager._resolve_sticker_items_text = prepare
    else:
        manager._resolve_sticker_items_text = AsyncMock(return_value=("wave", "wave", 1))
        monkeypatch.setattr(_streaming, "fit_images_to_turn_budget", prepare)

    def enqueue(name, size):
        owner = f"socket:{name}"
        image = photos[name] = _png_b64(size, size)
        session._pending_images.append(image)
        manager._record_request_staged_image(owner, image)
        manager._enqueue_deferred_stickers({
            "request_id": name, "_attachment_request_id": owner, "sticker_items": [name],
        })

    def assert_pending(*names):
        assert [item["id"] for item in manager._pending_sticker_items] == list(names)
        assert session._pending_images == [photos[name] for name in names]
        assert sorted(manager._request_staged_images) == sorted((f"socket:{name}", photos[name]) for name in names)

    async def submit(text):
        await manager.stream_data({"input_type": "text", "data": text, "request_id": text})

    async def first_failure(*args):
        enqueue("new", 24)
        raise RuntimeError("sticker preparation failed")

    enqueue("old", 16)
    prepare.side_effect = first_failure
    with monkeypatch.context() as patch:
        # A failed automatic flush must wait for a new input, never spin.
        fire = Mock(side_effect=lambda coro: coro.close())
        patch.setattr(manager, "_fire_task", fire)
        await manager._flush_deferred_stickers()
        fire.assert_not_called()
        assert not manager._pending_sticker_flush_scheduled
    assert_pending("old", "new")

    manager._schedule_deferred_sticker_flush = Mock()
    if interruption == "cancel":
        prepare.side_effect = asyncio.CancelledError()
        with pytest.raises(asyncio.CancelledError):
            await submit("A")
    else:
        prepare.side_effect = TextSubmissionSuperseded()
        await submit("A")
    assert_pending("old", "new")

    # Only the older item has failed twice. The newcomer gets its own retry.
    prepare.side_effect = RuntimeError("sticker preparation failed")
    await submit("B")
    assert_pending("new")
    await submit("C")
    assert_pending()
    assert not session.requests

    session.script = [[_text("ok"), _text("", "stop")]]
    await submit("plain")
    assert prepare.await_count == 4
    assert len(session.requests) == 1 and session.requests[0][-1].content == "plain"


@pytest.mark.asyncio
async def test_an_empty_resolved_batch_is_terminal_and_a_retired_flush_cannot_consume_the_next_queue(monkeypatch):
    from tests.unit.test_offline_reply_ownership import _wire_text_path

    session, manager, _ = _wire_text_path(monkeypatch)
    monkeypatch.setattr("utils.theater_activity.is_theater_active", lambda _name: False)
    monkeypatch.setattr("utils.external_route_registry.get_active_external_route", lambda _name: None)
    manager._resolve_sticker_items_text = AsyncMock(return_value=("", "", 0))
    manager._fire_task = Mock()
    manager._enqueue_deferred_stickers({"request_id": "obsolete", "sticker_items": ["old"]})
    manager._schedule_deferred_sticker_flush()
    old_flush = manager._fire_task.call_args.args[0]
    manager._clear_pending_stickers()
    manager._enqueue_deferred_stickers({"request_id": "current", "sticker_items": ["deleted"]})
    manager._schedule_deferred_sticker_flush()
    new_flush = manager._fire_task.call_args.args[0]

    await old_flush
    assert manager._pending_sticker_flush_scheduled
    assert manager._pending_sticker_meta["request_id"] == "current"
    manager._resolve_sticker_items_text.assert_not_called()
    await new_flush
    manager._resolve_sticker_items_text.assert_awaited_once()
    assert not manager._pending_sticker_items and not manager._pending_sticker_flush_scheduled
    assert not session.requests


@pytest.mark.asyncio
async def test_cancelled_queue_ack_replays_only_the_remaining_cached_input(tmp_path):
    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    offline._is_responding = True
    manager = _make_manager(tmp_path, session=offline, use_tts=False)
    manager._ensure_offline_session_for_text_input = AsyncMock(return_value=True)
    manager._send_sticker_status_ack = AsyncMock(side_effect=asyncio.CancelledError())
    first = {"input_type": "text", "input_kind": "sticker", "sticker_items": ["first"], "request_id": "a"}
    later = dict(first, sticker_items=["later"], request_id="b")
    manager.pending_input_data.extend([first, later])

    with pytest.raises(asyncio.CancelledError):
        await manager._flush_pending_input_data()
    manager._send_sticker_status_ack.assert_awaited_once()
    assert manager.pending_input_data == [later]
    assert manager._pending_sticker_items == manager._extract_sticker_items(first)

    manager._send_sticker_status_ack = AsyncMock()
    await manager._flush_pending_input_data()
    assert [item["id"] for item in manager._pending_sticker_items] == ["first", "later"]
    assert not manager.pending_input_data


@pytest.mark.asyncio
async def test_stickers_flush_immediately_at_turn_end_when_tts_disabled(tmp_path, monkeypatch):
    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    offline._is_responding = False
    mgr = _make_manager(tmp_path, session=offline, use_tts=False)
    mgr._pending_sticker_items = [{"id": "builtin-cat-calm"}]
    mgr._pending_sticker_meta = {"request_id": "req-calm"}

    flushed: list[dict] = []
    monkeypatch.setattr("utils.theater_activity.is_theater_active", lambda _name: False)
    monkeypatch.setattr("utils.external_route_registry.get_active_external_route", lambda _name: None)

    async def _capture_process(msg: dict, **_kw):
        flushed.append(msg)

    mgr._process_stream_input = _capture_process
    await mgr._finalize_turn_after_emit()
    for _ in range(10):
        await asyncio.sleep(0)
        if flushed:
            break

    assert len(flushed) == 1
    assert flushed[0]["sticker_items"] == [{"id": "builtin-cat-calm"}]


@pytest.mark.asyncio
async def test_sticker_ack_accepts_legacy_wire_names_and_omits_empty_fields(tmp_path):
    mgr = _make_manager(tmp_path, session=None, use_tts=False)
    await mgr._send_sticker_status_ack("sticker_deferred", reason="voice_session_active")
    await mgr._send_sticker_status_ack(
        "sticker_queued", reason="assistant_speaking", request_id="req", queued_count=2,
    )

    assert mgr._sent_ws == [
        {"type": "sticker_deferred", "reason": "voice_session_active"},
        {"type": "sticker_queued", "reason": "assistant_speaking", "request_id": "req", "queued_count": 2},
    ]
    assert all(type(payload["type"]) is str for payload in mgr._sent_ws)


@pytest.mark.asyncio
async def test_sticker_never_tears_down_active_realtime_voice_session(tmp_path):
    realtime = OmniRealtimeClient.__new__(OmniRealtimeClient)
    mgr = _make_manager(tmp_path, session=realtime, use_tts=False)
    handoff_mock = AsyncMock(return_value=True)
    mgr._ensure_offline_session_for_text_input = handoff_mock

    await mgr._process_stream_data_internal(
        {
            "action": "stream_data",
            "input_type": "text",
            "input_kind": "sticker",
            "sticker_items": [{"id": "builtin-cat-happy"}],
            "request_id": "req-voice",
        }
    )
    assert handoff_mock.await_count == 0
    assert any(
        msg.get("type") == "sticker_deferred" and msg.get("reason") == "voice_session_active"
        for msg in mgr._sent_ws
    )


def test_clear_pending_stickers_empties_queue(tmp_path):
    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    mgr = _make_manager(tmp_path, session=offline, use_tts=False)
    mgr._pending_sticker_items = [{"id": "builtin-cat-sad"}]
    mgr._pending_sticker_meta = {"request_id": "req-sad"}
    mgr._pending_sticker_flush_scheduled = True

    mgr._clear_pending_stickers()
    assert mgr._pending_sticker_items == []
    assert mgr._pending_sticker_meta is None
    assert mgr._pending_sticker_flush_scheduled is False


@pytest.mark.asyncio
async def test_stickers_flush_after_owed_wrap_up_hold_releases_with_tts_disabled(tmp_path, monkeypatch):
    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    offline._is_responding = False
    mgr = _make_manager(tmp_path, session=offline, use_tts=False)

    flushed: list[dict] = []
    monkeypatch.setattr("utils.theater_activity.is_theater_active", lambda _name: False)
    monkeypatch.setattr("utils.external_route_registry.get_active_external_route", lambda _name: None)

    async def _capture_process(msg: dict, **_kw):
        flushed.append(msg)

    mgr._process_stream_input = _capture_process

    async def _simulated_text_turn():
        # While _with_owed_wrap_up_held is active, _reply_setup_depth == 1.
        mgr._pending_sticker_items.append({"id": "builtin-cat-happy"})
        mgr._pending_sticker_meta = {"request_id": "req-hold"}
        # Mimic OmniOfflineClient.stream_text firing response_done_callback BEFORE returning.
        await mgr._finalize_turn_after_emit()
        assert mgr._pending_sticker_flush_scheduled is False
        return "done"

    await mgr._with_owed_wrap_up_held(_simulated_text_turn())
    assert mgr._reply_setup_depth == 0

    for _ in range(10):
        await asyncio.sleep(0)
        if flushed:
            break

    assert len(flushed) == 1
    assert flushed[0]["sticker_items"] == [{"id": "builtin-cat-happy"}]


@pytest.mark.asyncio
async def test_dummy_tts_worker_does_not_block_sticker_flush(tmp_path, monkeypatch):
    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    offline._is_responding = False
    mgr = _make_manager(tmp_path, session=offline, use_tts=True)
    # DISABLE_TTS selects dummy_tts_worker: alive thread, replay speech_id set,
    # no audio_done ever arrives, completion/audio_output flags are False.
    mgr._tts_completion_supported = False
    mgr._tts_audio_output_supported = False
    mgr._tts_replay_speech_id = "speech-1"
    mgr._tts_audio_done_speech_id = None

    assert mgr._is_speaking_for_sticker() is False

    flushed: list[dict] = []
    monkeypatch.setattr("utils.theater_activity.is_theater_active", lambda _name: False)
    monkeypatch.setattr("utils.external_route_registry.get_active_external_route", lambda _name: None)

    async def _capture_process(msg: dict, **_kw):
        flushed.append(msg)

    mgr._process_stream_input = _capture_process
    mgr._pending_sticker_items = [{"id": "builtin-cat-surprise"}]

    async def _dummy_turn():
        return None

    await mgr._with_owed_wrap_up_held(_dummy_turn())
    for _ in range(10):
        await asyncio.sleep(0)
        if flushed:
            break

    assert len(flushed) == 1
    assert flushed[0]["sticker_items"] == [{"id": "builtin-cat-surprise"}]


@pytest.mark.asyncio
async def test_internal_merged_batch_preserves_17_to_24_stickers_while_client_caps_at_16(tmp_path, monkeypatch):
    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    offline._is_responding = True
    mgr = _make_manager(tmp_path, session=offline, use_tts=False)
    mgr._ensure_offline_session_for_text_input = AsyncMock(return_value=True)

    # Client single-frame limit remains 16 (even if untrusted JSON passes _internal_sticker_batch=True).
    client_20 = [{"id": "builtin-cat-happy", "label": f"c{i}"} for i in range(20)]
    extracted_client = mgr._extract_sticker_items(
        {"sticker_items": client_20, "_internal_sticker_batch": True}
    )
    assert len(extracted_client) == 16

    # Enqueue 16 stickers, then 5 more while busy -> 21 queued.
    await mgr._process_stream_data_internal(
        {
            "action": "stream_data",
            "input_type": "text",
            "input_kind": "sticker",
            "sticker_items": [{"id": "builtin-cat-happy", "label": f"s{i}"} for i in range(16)],
        }
    )
    await mgr._process_stream_data_internal(
        {
            "action": "stream_data",
            "input_type": "text",
            "input_kind": "sticker",
            "sticker_items": [{"id": "builtin-cat-angry", "label": f"s{i}"} for i in range(16, 21)],
        }
    )
    assert len(mgr._pending_sticker_items) == 21

    # Flush builds an internal batch token message so _extract_sticker_items keeps all 21 items.
    offline._is_responding = False
    monkeypatch.setattr("utils.theater_activity.is_theater_active", lambda _name: False)
    monkeypatch.setattr("utils.external_route_registry.get_active_external_route", lambda _name: None)

    replayed: list[dict] = []

    async def _capture_replay(msg: dict, **_kw):
        replayed.append(msg)

    mgr._process_stream_input = _capture_replay
    mgr._schedule_deferred_sticker_flush()
    for _ in range(10):
        await asyncio.sleep(0)
        if replayed:
            break

    assert len(replayed) == 1
    extracted_internal = mgr._extract_sticker_items(replayed[0])
    assert len(extracted_internal) == 21
    assert extracted_internal[20]["label"] == "s20"


def _wire_minimal_stream_text_stubs(mgr, captured_calls: list[dict]):
    mgr._ensure_offline_session_for_text_input = AsyncMock(return_value=True)
    mgr._start_turn_context = lambda *_a, **_kw: None
    mgr.note_user_engagement = lambda **_kw: None
    mgr._get_text_guard_max_length = lambda: 200
    mgr._interrupt_offline_reply = AsyncMock()
    mgr.audio_resampler = SimpleNamespace(clear=lambda: None)
    mgr._clear_tts_pipeline = AsyncMock()
    mgr.send_user_activity = AsyncMock()
    mgr.state = SimpleNamespace(
        mark_user_input_preempt=lambda: None,
        fire=AsyncMock(),
    )
    mgr._note_user_turn = lambda **_kw: None
    mgr._publish_user_utterance_to_plugin_bus = lambda *_a, **_kw: None
    mgr._inject_pending_user_directives = AsyncMock()
    mgr._dispatch_mini_game_invite_keyword = AsyncMock()
    mgr._focus_inline_decision = AsyncMock(return_value=False)
    mgr._collect_turn_context = AsyncMock(return_value=None)
    mgr._prune_request_staged_images = lambda: None
    mgr._push_focus_thinking = AsyncMock()
    mgr.session.update_max_response_length = lambda *_a, **_kw: None

    async def _fake_stream_text(text: str, **kwargs):
        captured_calls.append({"text": text, "kwargs": kwargs})

    mgr.session.stream_text = _fake_stream_text


@pytest.mark.asyncio
async def test_ordinary_long_text_absorbing_queued_stickers_preserves_full_text_over_500_chars(tmp_path):
    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    offline._is_responding = False
    mgr = _make_manager(tmp_path, session=offline, use_tts=False)
    captured: list[dict] = []
    _wire_minimal_stream_text_stubs(mgr, captured)

    mgr._pending_sticker_items = [{"id": "builtin-cat-happy"}]
    long_user_text = "头" + ("这是一段超过五百字的普通聊天正文内容" * 40) + "尾"
    assert len(long_user_text) > 600

    await mgr._process_stream_data_internal(
        {
            "action": "stream_data",
            "input_type": "text",
            "data": long_user_text,
            "source": "chat",
        }
    )
    assert len(captured) == 1
    sent_text = captured[0]["text"]
    hist_replacement = captured[0]["kwargs"].get("history_replacement_text") or ""
    assert long_user_text in sent_text
    assert long_user_text in hist_replacement
    assert hist_replacement.endswith("尾")
    assert "开心转圈" in hist_replacement


@pytest.mark.asyncio
async def test_sticker_requeues_if_ordinary_reply_starts_during_async_resolution(tmp_path):
    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    offline._is_responding = False
    mgr = _make_manager(tmp_path, session=offline, use_tts=False)
    captured: list[dict] = []
    _wire_minimal_stream_text_stubs(mgr, captured)

    orig_resolve = mgr._resolve_sticker_items_text

    async def _racing_resolve(items):
        res = await orig_resolve(items)
        # Simulate an ordinary reply starting while sticker resolution was awaiting.
        offline._is_responding = True
        mgr.current_speech_id = "ordinary-speech-2"
        return res

    mgr._resolve_sticker_items_text = _racing_resolve

    await mgr._process_stream_data_internal(
        {
            "action": "stream_data",
            "input_type": "text",
            "input_kind": "sticker",
            "sticker_items": [{"id": "builtin-cat-happy"}],
            "request_id": "req-race",
        }
    )
    assert captured == []
    assert mgr.current_speech_id == "ordinary-speech-2"
    assert mgr._pending_sticker_items == [{
        "id": "builtin-cat-happy", "label": "", "description": "",
        "_attachment_request_id": "req-race",
    }]
    assert any(msg.get("type") == "sticker_queued" for msg in mgr._sent_ws)


@pytest.mark.asyncio
async def test_plain_text_with_no_interrupt_still_runs_normal_interrupt_path(tmp_path):
    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    offline._is_responding = True
    mgr = _make_manager(tmp_path, session=offline, use_tts=False)
    captured: list[dict] = []
    _wire_minimal_stream_text_stubs(mgr, captured)

    await mgr._process_stream_data_internal(
        {
            "action": "stream_data",
            "input_type": "text",
            "data": "普通文字消息",
            "no_interrupt": True,
            "source": "chat",
        }
    )
    assert mgr._interrupt_offline_reply.await_count == 1
    assert len(captured) == 1


@pytest.mark.asyncio
async def test_request_end_session_clears_queued_stickers_only_after_ownership_check(tmp_path):
    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    stale_session = OmniOfflineClient.__new__(OmniOfflineClient)
    mgr = _make_manager(tmp_path, session=offline, use_tts=False)
    mgr._init_session_lifecycle_state()
    mgr._snapshot_tts_runtime = lambda: None
    mgr._retry_session_retirement = lambda _rec: None
    mgr._retire_session_locked = AsyncMock()
    mgr._pending_sticker_items = [{"id": "builtin-cat-sad"}]

    # 1. Stale expected_session is rejected without clearing current session's queued stickers.
    stale_task = mgr.request_end_session(expected_session=stale_session)
    await stale_task
    assert mgr._pending_sticker_items == [{"id": "builtin-cat-sad"}]

    # 2. Internal in-place handoff (preserve_pending_input=True) keeps queued stickers.
    mgr._retire_session_resources = AsyncMock()
    handoff_task = mgr.request_end_session(by_server=True, preserve_pending_input=True)
    await handoff_task
    assert mgr._pending_sticker_items == [{"id": "builtin-cat-sad"}]

    # 3. Direct user request_end_session() clears queued stickers.
    mgr.session = offline
    end_task = mgr.request_end_session()
    await end_task
    assert mgr._pending_sticker_items == []


@pytest.mark.asyncio
async def test_in_flight_stickers_are_discarded_when_session_ends_during_resolution_no_spin(tmp_path):
    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    offline._is_responding = False
    mgr = _make_manager(tmp_path, session=offline, use_tts=False)
    captured: list[dict] = []
    _wire_minimal_stream_text_stubs(mgr, captured)

    orig_resolve = mgr._resolve_sticker_items_text

    async def _teardown_during_resolve(items):
        res = await orig_resolve(items)
        # Simulate user ending/pausing the session while resolution was awaiting.
        mgr._clear_pending_stickers()
        mgr.is_active = False
        mgr.session = None
        return res

    mgr._resolve_sticker_items_text = _teardown_during_resolve

    await mgr._process_stream_input(
        {
            "action": "stream_data",
            "input_type": "text",
            "input_kind": "sticker",
            "sticker_items": [{"id": "builtin-cat-happy"}],
            "request_id": "req-teardown",
        }
    )

    # Stickers must be discarded cleanly, NOT requeued, and NO flush loop scheduled.
    assert captured == []
    assert mgr._pending_sticker_items == []
    assert mgr._pending_sticker_flush_scheduled is False
    assert len(mgr._bg_tasks) == 0

    # Even if items existed while inactive, _flush_deferred_stickers must NOT reschedule itself.
    mgr._pending_sticker_items = [{"id": "builtin-cat-sad"}]
    await mgr._flush_deferred_stickers()
    assert mgr._pending_sticker_flush_scheduled is False
    assert len(mgr._bg_tasks) == 0


@pytest.mark.asyncio
async def test_buffered_tts_pending_chunks_keep_sticker_deferred_until_audio_done(tmp_path):
    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    offline._is_responding = False
    mgr = _make_manager(tmp_path, session=offline, use_tts=True)
    # Reply finished before TTS worker became ready: replay speech_id is not set yet,
    # but text is buffered in tts_pending_chunks awaiting synthesis.
    mgr._tts_replay_speech_id = None
    mgr.tts_pending_chunks = [("speech-1", "还没合成完的话")]
    mgr._tts_done_pending_until_ready = True
    mgr._ensure_offline_session_for_text_input = AsyncMock(return_value=True)

    assert mgr._is_speaking_for_sticker() is True

    await mgr._process_stream_data_internal(
        {
            "action": "stream_data",
            "input_type": "text",
            "input_kind": "sticker",
            "sticker_items": [{"id": "builtin-cat-happy"}],
            "request_id": "req-pending-tts",
        }
    )
    assert len(mgr._pending_sticker_items) == 1
    assert any(msg.get("type") == "sticker_queued" for msg in mgr._sent_ws)

    # Once audio_done arrives for speech-1, speaking clears cleanly.
    mgr._tts_audio_done_speech_id = "speech-1"
    assert mgr._is_speaking_for_sticker() is False


@pytest.mark.asyncio
async def test_dropped_tts_speech_on_fatal_error_releases_queued_stickers(tmp_path, monkeypatch):
    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    offline._is_responding = False
    mgr = _make_manager(tmp_path, session=offline, use_tts=True)
    mgr._tts_replay_speech_id = None
    mgr.tts_pending_chunks = [("speech-1", "未能合成的话")]
    mgr._tts_done_pending_until_ready = True
    mgr._pending_sticker_items = [{"id": "builtin-cat-happy"}]
    mgr._pending_sticker_meta = {"request_id": "req-drop-tts"}
    mgr._game_speech_completion_waiter = None
    mgr._game_speech_delivery_state = None

    assert mgr._is_speaking_for_sticker() is True

    flushed: list[dict] = []
    monkeypatch.setattr("utils.theater_activity.is_theater_active", lambda _name: False)
    monkeypatch.setattr("utils.external_route_registry.get_active_external_route", lambda _name: None)

    async def _capture_flush(msg: dict, **_kw):
        flushed.append(msg)

    mgr._process_stream_input = _capture_flush

    # Non-retryable / API_QUOTA_TIME TTS failure clears tts_pending_chunks and calls _fail_dropped_tts_speech.
    dropped = {chunk[0] for chunk in mgr.tts_pending_chunks}
    mgr.tts_pending_chunks.clear()
    mgr._fail_dropped_tts_speech(dropped)

    assert mgr._tts_done_pending_until_ready is False
    assert mgr._is_speaking_for_sticker() is False
    for _ in range(10):
        await asyncio.sleep(0)
        if flushed:
            break
    assert len(flushed) == 1
    assert flushed[0]["sticker_items"] == [{"id": "builtin-cat-happy"}]


@pytest.mark.asyncio
async def test_same_conversation_hot_swap_keeps_ordinary_text_and_absorbed_stickers(tmp_path):
    offline1 = OmniOfflineClient.__new__(OmniOfflineClient)
    offline1._is_responding = False
    offline2 = OmniOfflineClient.__new__(OmniOfflineClient)
    offline2._is_responding = False

    mgr = _make_manager(tmp_path, session=offline1, use_tts=False)
    captured: list[dict] = []
    _wire_minimal_stream_text_stubs(mgr, captured)
    offline2.update_max_response_length = lambda *_a, **_kw: None

    async def _fake_stream_text2(text: str, **kwargs):
        captured.append({"session": "offline2", "text": text, "kwargs": kwargs})

    offline2.stream_text = _fake_stream_text2
    mgr._pending_sticker_items = [{"id": "builtin-cat-happy"}]

    orig_resolve = mgr._resolve_sticker_items_text

    async def _hot_swap_during_resolve(items):
        res = await orig_resolve(items)
        # Same-conversation hot swap replaces self.session with another active OmniOfflineClient
        # WITHOUT bumping _pending_sticker_epoch.
        mgr.session = offline2
        return res

    mgr._resolve_sticker_items_text = _hot_swap_during_resolve

    await mgr._process_stream_input(
        {
            "action": "stream_data",
            "input_type": "text",
            "data": "热切换时发出的普通文字",
            "source": "chat",
        }
    )
    assert len(captured) == 1
    assert captured[0]["session"] == "offline2"
    assert "热切换时发出的普通文字" in captured[0]["text"]
    assert "粉色小花" in captured[0]["text"]


@pytest.mark.asyncio
async def test_proactive_phase2_defers_stickers_and_flushes_on_proactive_done(tmp_path, monkeypatch):
    from main_logic.session_state import SessionEvent, SessionStateMachine

    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    offline._is_responding = False
    mgr = _make_manager(tmp_path, session=offline, use_tts=False)
    mgr._ensure_offline_session_for_text_input = AsyncMock(return_value=True)
    mgr.state = SessionStateMachine(lanlan_name="Yui")
    mgr.state.subscribe(SessionEvent.PROACTIVE_DONE, mgr._on_proactive_done_for_stickers)

    # Enter proactive Phase 2 generation (offline._is_responding stays False, _open_reply_turn is None).
    await mgr.state.fire(SessionEvent.PROACTIVE_START, round_id="r-1")
    await mgr.state.fire(SessionEvent.PROACTIVE_CLAIM, sid="proactive-sid-1", round_id="r-1")
    await mgr.state.fire(SessionEvent.PROACTIVE_PHASE2, round_id="r-1")

    assert mgr._is_speaking_for_sticker() is True
    await mgr._process_stream_input(
        {
            "action": "stream_data",
            "input_type": "text",
            "input_kind": "sticker",
            "sticker_items": [{"id": "builtin-cat-calm"}],
            "request_id": "req-proactive",
        }
    )
    # Sticker queued cleanly without preempting proactive generation!
    assert mgr.state.is_proactive_preempted() is False
    assert len(mgr._pending_sticker_items) == 1

    # Once proactive round finishes (PROACTIVE_DONE), queued sticker flushes cleanly.
    flushed: list[dict] = []
    monkeypatch.setattr("utils.theater_activity.is_theater_active", lambda _name: False)
    monkeypatch.setattr("utils.external_route_registry.get_active_external_route", lambda _name: None)

    async def _capture_flush(msg: dict, **_kw):
        flushed.append(msg)

    mgr._process_stream_input = _capture_flush
    await mgr.state.fire(SessionEvent.PROACTIVE_DONE, round_id="r-1")
    for _ in range(10):
        await asyncio.sleep(0)
        if flushed:
            break

    assert len(flushed) == 1
    assert flushed[0]["sticker_items"] == [{
        "id": "builtin-cat-calm", "label": "", "description": "",
        "_attachment_request_id": "req-proactive",
    }]
