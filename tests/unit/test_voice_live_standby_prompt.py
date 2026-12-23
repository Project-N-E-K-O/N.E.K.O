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
"""Live standby reuses saved dialogue, with no memory wait on the PCM path."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.core.lifecycle import LifecycleMixin
from main_logic.core.live_activation import park_live, resume_live
from main_logic.core.notify import NotifyMixin
from main_logic.omni_realtime_client import _gemini_support, _openai_live
from main_logic.voice_input.activation import ActivationState
from tests.support.asr_fakes import _Runtime
from tests.unit.test_voice_live_sessions import Socket, make_client
from utils import internal_http_client

pytestmark = [pytest.mark.asyncio, pytest.mark.integration_serial]


@pytest.fixture(scope="session", autouse=True)
def mock_memory_server():
    """Use only the in-process ASGI app or explicit stubs."""
    yield


class Host(_Runtime, NotifyMixin):
    def __init__(self, client):
        super().__init__()
        self.lanlan_name = "Lan"
        self.master_name = "Master"
        self.character_prompt = "synthetic persona"
        self.memory_server_port = 48912
        self.user_language = self._conversation_render_language = "zh-CN"
        self.is_active = self.session_ready = True
        self._asr_route_mode = "native"
        self._restart_message_handler_after_session_reconnect = AsyncMock(
            return_value=True
        )
        self.session = client
        self._voice_session_activation_runtime = SimpleNamespace(
            state=ActivationState.WAITING, output_inflight=False, pending_output_bytes=0
        )
        self._session_renewal = LifecycleMixin._create_session_renewal_coordinator(self)
        self.next_session_context_messages = [{"role": "system", "text": "future-only"}]
        self.message_cache_for_new_session = [
            {"role": "Master", "text": "红豆汤不要糖"}
        ]
        self.initial_cache_snapshot_len = 9
        self._primed_context_snapshot = [{"role": "system", "text": "swap-only"}]

    async def park(self):
        await park_live(
            self,
            self.session,
            self._capture_voice_session_activation_generation(),
            self._voice_session_activation_runtime,
            self.session._connection_generation,
        )
        assert self.session.waiting_for_voice_activation and self.session.ws is None

    async def drained(self):
        async with asyncio.timeout(5):
            while self._core_asr_cleanup_tasks:
                await asyncio.sleep(0.005)


def _line(monkeypatch, vendor):
    prompts = []
    if vendor == "openai":
        client = make_client()

        async def dial(*args, **kwargs):
            sock = Socket()
            send = sock.send

            async def record(raw):
                await send(raw)
                event = sock.sent[-1]
                if event["type"] == "session.start":
                    prompts.append(event["session"]["instructions"])

            sock.send = record
            return sock

        monkeypatch.setattr(_openai_live.websockets, "connect", dial)
    else:
        assert _gemini_support._ensure_gemini_sdk()
        monkeypatch.setattr(_gemini_support.genai, "Client", Mock())
        client = make_client("gemini-live-1", "gemini")

        async def dial_sdk(config):
            _gemini_support.types.LiveConnectConfig(**config)
            prompts.append(config["system_instruction"])
            client._gemini_context_manager = AsyncMock()
            return await client._gemini_context_manager.__aenter__()

        monkeypatch.setattr(client, "_open_gemini_live_session", dial_sdk)
    return Host(client), prompts


@pytest.mark.parametrize("vendor", ["openai", "gemini"])
async def test_saved_turn_reaches_next_live_handshake_once(
    tmp_path, monkeypatch, vendor
):
    from app.memory_server import runtime
    from main_logic import cross_server
    from tests.unit import test_behavior_notes as notes
    from tests.unit.test_sync_connector_memory_lane import _memory_routes, _turn

    host, prompts = _line(monkeypatch, vendor)
    saved = []

    async def request_seen(request):
        saved.append((request.url.path, dict(request.url.params)))

    async with _memory_routes(tmp_path, monkeypatch, request=[request_seen]) as recent:
        # Real connector, on-disk recent history and /new_dialog. Supply a
        # synthetic persona and isolate unrelated long-term memory services.
        monkeypatch.setattr(notes, "NAME", host.lanlan_name)
        recent._config_manager.load_root_state = lambda: {"mode": "normal"}
        time_store = runtime.time_manager
        notes._new_dialog_runtime(monkeypatch, tmp_path, slop_on=False)
        time_store.aget_last_conversation_time = AsyncMock(return_value=None)
        monkeypatch.setattr(runtime, "time_manager", time_store)
        monkeypatch.setattr(runtime, "recent_history_manager", recent)
        monkeypatch.setattr(
            internal_http_client,
            "get_internal_http_client",
            cross_server.get_internal_http_client,
        )
        monkeypatch.setattr(
            cross_server,
            "_publish_turn_check_with_fallback",
            AsyncMock(return_value=True),
        )
        queue = asyncio.Queue()
        host.sync_message_queue = SimpleNamespace(put=queue.put_nowait)
        lane = asyncio.create_task(
            cross_server.run_sync_connector(
                queue, host.lanlan_name, config={"bullet": False}
            )
        )
        try:
            await host.session.connect("first connection")
            for item in _turn("红豆汤不要糖", "好，留一碗原味的"):
                queue.put_nowait(item)
            await host.park()
            await host.drained()
            # Distinguish a missing wake prompt from an unsuccessful memory write.
            from tests.unit.test_sync_connector_memory_lane import _flush_memory

            flushed = await _flush_memory(queue)
            assert flushed
            history = await recent.aget_recent_history("Lan")
            assert sum("红豆汤不要糖" in str(item.content) for item in history) == 1
            assert prompts == ["first connection"]
            resumed = await resume_live(host, host.session, None)
            assert resumed
            assert prompts[1].count("红豆汤不要糖") == 1
            assert prompts[1].count("好，留一碗原味的") == 1
            assert "synthetic persona" in prompts[1]
            assert "future-only" not in prompts[1] and "swap-only" not in prompts[1]
            assert "first connection" not in prompts[1]
            assert host.initial_cache_snapshot_len == 9
            assert host.message_cache_for_new_session == [
                {"role": "Master", "text": "红豆汤不要糖"}
            ]
            assert host._primed_context_snapshot == [
                {"role": "system", "text": "swap-only"}
            ]
            assert host.next_session_context_messages == [
                {"role": "system", "text": "future-only"}
            ]
            paths = [path for path, _ in saved]
            assert paths.index("/cache/Lan") < paths.index("/new_dialog/Lan")
            assert paths.count("/new_dialog/Lan") == 1
            params = next(query for path, query in saved if path == "/new_dialog/Lan")
            assert "until" not in params and "wait_summary" not in params
        finally:
            lane.cancel()
            await asyncio.gather(lane, return_exceptions=True)
            await host.session.close()


def _stub_memory(monkeypatch, host):
    from main_logic.core._shared import OpeningPromptParts
    from tests.unit.test_cold_start_memory_flush import _Queue

    host.sync_message_queue = _Queue([], 0)
    host._user_language_explicit = True
    host._build_initial_prompt_parts = AsyncMock(
        return_value=OpeningPromptParts(head="stable:", volatile="tasks:")
    )
    memory = SimpleNamespace(get=AsyncMock())
    monkeypatch.setattr(
        internal_http_client, "get_internal_http_client", lambda: memory
    )
    return memory.get


@pytest.mark.parametrize("failure", ["flush", "empty", "offline", "timeout", "parts"])
async def test_failed_parked_refresh_preserves_the_working_prompt(monkeypatch, failure):
    from main_logic.core import live_activation

    host, prompts = _line(monkeypatch, "openai")
    read = _stub_memory(monkeypatch, host)
    if failure == "flush":
        host.sync_message_queue.drained = False
    elif failure == "empty":
        read.return_value = SimpleNamespace(is_success=True, text=" ")
    elif failure == "offline":
        read.return_value = SimpleNamespace(
            is_success=False, status_code=503, text="unavailable"
        )
    elif failure == "parts":
        host._build_initial_prompt_parts.side_effect = ValueError("synthetic")
    else:
        monkeypatch.setattr(live_activation, "_STANDBY_PROMPT_TIMEOUT", 0.1)

        async def stalled(*args, **kwargs):
            await asyncio.Event().wait()

        read.side_effect = stalled
    try:
        await host.session.connect("last good")
        await host.park()
        await host.drained()
        assert host.session.instructions == "last good"
        if failure in ("parts", "flush"):
            read.assert_not_awaited()
        else:
            read.assert_awaited_once()
            assert read.await_args.kwargs["params"] == {"render_language": "zh-CN"}
        resumed = await resume_live(host, host.session, None)
        assert resumed and prompts == ["last good", "last good"]
        host._build_initial_prompt_parts.assert_awaited_once()
    finally:
        await host.session.close()


@pytest.mark.parametrize("vendor", ["openai", "gemini"])
@pytest.mark.parametrize("change", ["wake", "role", "session", "newer_prompt"])
async def test_parked_read_can_neither_delay_nor_overwrite_a_successor(
    monkeypatch, vendor, change
):
    from contextlib import nullcontext

    host, prompts = _line(monkeypatch, vendor)
    read = _stub_memory(monkeypatch, host)
    client = host.session
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(*args, **kwargs):
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            # Model a reader that still returns a result after cancellation.
            await release.wait()
        return SimpleNamespace(is_success=True, text="stale history")

    read.side_effect = slow
    try:
        await client.connect("previous")
        await host.park()
        await asyncio.wait_for(started.wait(), 2)
        assert not host._core_voice_session_swap_lock.locked()
        if change == "wake":
            if vendor == "gemini":
                client.pending_wake_summary = (
                    "match",
                    "score",
                    lambda: nullcontext(True),
                )
            resumed = await asyncio.wait_for(resume_live(host, client, None), 1)
            assert resumed
            assert prompts[1] == (
                "previous\nscore" if vendor == "gemini" else "previous"
            )
            assert client.instructions == "previous"
        elif change == "role":
            host.lanlan_name = "Someone else"
        elif change == "session":
            host.session = SimpleNamespace(instructions="replacement")
        else:
            client.instructions = "independent change"
        release.set()
        await host.drained()
        assert client.instructions == (
            "independent change" if change == "newer_prompt" else "previous"
        )
        assert "stale history" not in host.session.instructions
        assert client._standby_prompt_task is None
        read.assert_awaited_once()
    finally:
        release.set()
        await host.drained()
        await client.close()


async def test_repeated_wake_replaces_history_instead_of_appending(monkeypatch):
    host, prompts = _line(monkeypatch, "openai")
    read = _stub_memory(monkeypatch, host)
    read.side_effect = [
        SimpleNamespace(is_success=True, text="saved one"),
        SimpleNamespace(is_success=True, text="saved one and two"),
    ]
    try:
        await host.session.connect("previous")
        for _ in range(2):
            await host.park()
            await host.drained()
            resumed = await resume_live(host, host.session, None)
            assert resumed
        assert len(prompts) == 3
        assert prompts[-1].count("saved one") == 1 and "one and two" in prompts[-1]
        assert "previous" not in prompts[-1]
        assert read.await_count == 2
    finally:
        await host.session.close()
