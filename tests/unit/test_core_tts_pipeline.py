# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""TTS worker fences across the manager and pipeline surfaces."""

import asyncio
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from main_logic import core
from main_logic.core import tts_pipeline, tts_runtime


def test_manager_and_pipeline_share_worker_readiness_and_ack_handling():
    manager = core.LLMSessionManager.__new__(core.LLMSessionManager)
    component = manager.tts_pipeline_coordinator
    manager.tts_thread = SimpleNamespace(is_alive=lambda: True)
    manager.tts_ready = False
    assert not component.is_tts_pipeline_ready
    manager.tts_ready = True
    assert manager.is_tts_pipeline_ready
    assert component.is_tts_pipeline_ready
    manager.tts_thread = None
    assert not component.is_tts_pipeline_ready

    runtime = SimpleNamespace(resolve_interrupt_ack=Mock())
    responses = Queue()
    for item in (
        ("__interrupt_ack__", 11),
        ("old-speech", b"stale"),
        ("__handler_exit__", None),
        ("__interrupt_ack__", 12),
    ):
        responses.put_nowait(item)
    manager._drain_tts_responses(responses, runtime)
    assert runtime.resolve_interrupt_ack.call_args_list == [call(11), call(12)]
    assert responses.get_nowait() == ("__handler_exit__", None)
    assert responses.empty()


@pytest.mark.asyncio
async def test_superseded_interrupt_wait_leaves_new_audio_and_releases_its_waiter():
    manager = core.LLMSessionManager.__new__(core.LLMSessionManager)
    responses = Queue()
    ack = asyncio.Event()
    waiting = asyncio.Event()
    owned = True

    def register(generation):
        assert generation == 4
        waiting.set()
        return ack

    runtime = SimpleNamespace(
        register_interrupt_ack_waiter=register,
        discard_interrupt_ack_waiter=Mock(),
    )
    interrupt = (runtime, responses, [], object(), "old", True, 4)
    task = asyncio.create_task(manager._let_tts_interrupt_land(
        interrupt, still_owned=lambda: owned,
    ))
    await asyncio.wait_for(waiting.wait(), 1)
    owned = False
    responses.put_nowait(("new", b"keep"))
    ack.set()
    await task
    runtime.discard_interrupt_ack_waiter.assert_called_once_with(4, ack)
    assert responses.get_nowait() == ("new", b"keep")


@pytest.mark.asyncio
async def test_late_timeout_patch_reaches_existing_pipeline(monkeypatch):
    manager = core.LLMSessionManager.__new__(core.LLMSessionManager)
    component = manager.tts_pipeline_coordinator
    waiter = asyncio.Event()
    runtime = SimpleNamespace(
        register_interrupt_ack_waiter=Mock(return_value=waiter),
        discard_interrupt_ack_waiter=Mock(),
    )
    timeout = Mock(wraps=asyncio.timeout)
    monkeypatch.setattr(tts_pipeline, "asyncio", SimpleNamespace(**{**vars(asyncio), "timeout": timeout}))
    monkeypatch.setattr(tts_runtime, "TTS_INTERRUPT_ACK_TIMEOUT_SECONDS", 0)
    interrupt = (runtime, Queue(), [], object(), "old", True, 2)
    await component._let_tts_interrupt_land(interrupt)
    timeout.assert_called_once_with(0)
    runtime.discard_interrupt_ack_waiter.assert_called_once_with(2, waiter)
    assert not waiter.is_set()


def test_worker_start_uses_the_same_late_bound_queue_factory_as_preloading(monkeypatch):
    manager = core.LLMSessionManager.__new__(core.LLMSessionManager)
    manager._tts_runtimes = []
    manager._tts_runtime = None
    manager._resolve_tts_worker_spec = lambda: (lambda *_: None, "", "voice", None, False, {})
    manager._cancel_tts_soft_flush = Mock()
    manager._build_tts_runtime_key = Mock(return_value=())
    # Binding the collaborator must not freeze either factory.
    pipeline = manager.tts_pipeline_coordinator
    queues = Mock(side_effect=[Queue(), RuntimeError("response queue unavailable")])
    thread = Mock()
    monkeypatch.setattr(tts_runtime, "Queue", queues)
    monkeypatch.setattr(tts_runtime, "Thread", thread)
    with pytest.raises(RuntimeError, match="response queue unavailable"):
        manager._start_tts_thread()
    assert manager.tts_pipeline_coordinator is pipeline
    assert queues.call_count == 2
    thread.assert_not_called()
    assert not manager._tts_runtimes


def test_worker_admission_reads_current_runtime_limit_before_retirement(monkeypatch):
    host = SimpleNamespace(_live_tts_runtime_count=Mock(return_value=1), _snapshot_tts_runtime=Mock())
    pipeline = core.TtsPipelineCoordinator.for_manager(host)
    monkeypatch.setattr(tts_runtime, "MAX_LIVE_TTS_RUNTIMES", 1)
    with pytest.raises(tts_runtime.TtsCapacityError):
        pipeline._start_tts_thread()
    assert host._tts_capacity_exhausted
    host._snapshot_tts_runtime.assert_not_called()
