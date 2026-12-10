import asyncio

import pytest

from main_logic.core.tts_runtime import TtsRuntimeMixin
from main_logic.core.tts_lifecycle import TtsLifecycleMixin


class _AliveThread:
    def is_alive(self):
        return True


class _Manager(TtsRuntimeMixin, TtsLifecycleMixin):
    pass


@pytest.mark.unit
@pytest.mark.asyncio
async def test_lazy_tts_restart_rebinds_handler_to_replacement_response_queue():
    old_handler_started = asyncio.Event()
    old_handler_cancelled = asyncio.Event()
    new_handler_started = asyncio.Event()
    old_response_queue = object()
    new_response_queue = object()

    async def old_handler():
        old_handler_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            old_handler_cancelled.set()

    manager = _Manager()
    manager.tts_thread = None
    manager.tts_handler_task = asyncio.create_task(old_handler())
    manager.tts_response_queue = old_response_queue
    manager._tts_excluded_provider_keys = frozenset()

    def start_tts_thread(*, preserve_provider_exclusions=False):
        assert preserve_provider_exclusions is False
        manager.tts_response_queue = new_response_queue
        manager.tts_thread = _AliveThread()

    async def tts_response_handler():
        assert manager.tts_response_queue is new_response_queue
        new_handler_started.set()
        await asyncio.Event().wait()

    manager._start_tts_thread = start_tts_thread
    manager.tts_response_handler = tts_response_handler

    await old_handler_started.wait()
    try:
        await manager.ensure_tts_pipeline_alive()
        await asyncio.wait_for(old_handler_cancelled.wait(), timeout=0.5)
        await asyncio.wait_for(new_handler_started.wait(), timeout=0.5)
    finally:
        manager.tts_handler_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await manager.tts_handler_task


@pytest.mark.unit
@pytest.mark.asyncio
async def test_live_tts_worker_keeps_current_handler():
    handler_cancelled = asyncio.Event()

    async def current_handler():
        try:
            await asyncio.Event().wait()
        finally:
            handler_cancelled.set()

    handler_task = asyncio.create_task(current_handler())
    manager = _Manager()
    manager.tts_thread = _AliveThread()
    manager.tts_handler_task = handler_task

    try:
        await manager.ensure_tts_pipeline_alive()
        await asyncio.sleep(0)
        assert manager.tts_handler_task is handler_task
        assert handler_cancelled.is_set() is False
    finally:
        handler_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await handler_task


@pytest.mark.unit
def test_start_tts_thread_applies_registry_end_timeout_seconds(monkeypatch):
    from main_logic.core import LLMSessionManager
    from main_logic.core.tts_runtime import TTS_FRAME_WRITE_TIMEOUT_SECONDS
    from main_logic.tts_client._registry_meta import TTS_PROVIDER_REGISTRY

    started = []

    class _FakeThread:
        def __init__(self, *, target, args, daemon):
            self.target = target
            self.args = args
            self.daemon = daemon

        def start(self):
            started.append(self)

        def is_alive(self):
            return False

    monkeypatch.setattr("main_logic.core.tts_runtime.Thread", _FakeThread)
    mgr = object.__new__(LLMSessionManager)
    mgr._tts_runtimes = []
    mgr._tts_runtime = None
    mgr._tts_excluded_provider_keys = frozenset()
    mgr._tts_fallback_uses_default_voice = False
    mgr.tts_ready = False
    mgr._tts_runtime_key = None
    mgr._tts_capacity_exhausted = False
    mgr._tts_soft_flush_timer = None
    mgr._resolve_tts_worker_spec = lambda: (
        lambda *args: None,
        "",
        "gsv-voice",
        "gptsovits",
        False,
        {"base_url": "http://127.0.0.1:9881"},
    )
    mgr._build_tts_runtime_key = lambda: ("gptsovits",)
    mgr._cancel_tts_soft_flush = lambda: None

    LLMSessionManager._start_tts_thread(mgr)

    expected_ms = int(
        1000 * (TTS_PROVIDER_REGISTRY["gptsovits"].end_timeout_seconds + TTS_FRAME_WRITE_TIMEOUT_SECONDS)
    )
    assert len(started) == 1
    assert mgr._tts_runtime.audio_done_timeout_ms == expected_ms
