# -*- coding: utf-8 -*-
"""Unit tests for non-interrupting sticker queueing, TTS-done flushing, and voice protection."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
    mgr.current_speech_id = "speech-1"
    mgr._tts_replay_speech_id = "speech-1" if use_tts else None
    mgr._tts_audio_done_speech_id = None
    mgr._pending_sticker_items = []
    mgr._pending_sticker_meta = None
    mgr._pending_sticker_flush_scheduled = False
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
