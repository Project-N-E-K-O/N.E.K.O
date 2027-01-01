"""Opt-in Core integration for host.py. Imported only in the standalone --core process."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from queue import Queue
import sys
import tempfile
import time
from unittest.mock import AsyncMock, patch


def prepare(out: Path):
    """Install isolation before importing any application modules."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    tempfile.tempdir = str(out.resolve())
    os.environ.pop("NEKO_CHAT_SYNC_TRACE_FILE", None)
    os.environ.pop("NEKO_TEST_REAL_DATA_ROOT", None)
    os.environ.pop("NEKO_STORAGE_SELECTED_ROOT", None)

    def offline(event, _args):
        # This host accepts browser connections. It never dials any service.
        if event in ("socket.connect", "socket.getaddrinfo"):
            raise RuntimeError("Outbound connections are disabled in the demo")

    sys.addaudithook(offline)
    from tests.process_isolation import isolate_test_process

    isolate_test_process()
    from main_logic import core
    from main_logic.core import manager, turn
    from main_logic.omni_offline_client import _client
    from tests.unit.session_handoff_harness import MemoryConfig
    from utils.llm_client import LLMStreamChunk
    from utils.token_tracker import TokenTracker
    from utils import tokenize

    # No external services or persistent originals in the disposable fixture.
    # An empty test profile must not trigger a tokenizer download.
    tokenize._ENCODERS[tokenize.PERSONA_RENDER_ENCODING] = None
    turn.save_original = AsyncMock(return_value=None)
    turn.schedule_conversation_fact_observed_best_effort = lambda *a, **kw: None
    core.dispatch_text_user_message = lambda *a, **kw: None
    core.aload_global_conversation_settings = AsyncMock(return_value={})
    TokenTracker.get_instance = staticmethod(lambda: None)

    class Reply:
        """Only the provider stream is prerecorded. The client builds its own request."""

        max_completion_tokens = 320

        async def astream(self, messages, **kwargs):
            self.record["provider_calls"] += 1
            if self.record["provider_calls"] != 1 or not any(
                getattr(msg, "content", None) == self.turn["user"] for msg in messages
            ):
                raise RuntimeError("Provider did not receive the expected input exactly once")
            await asyncio.sleep(self.turn.get("delay_ms", 450) / 1000)
            yield LLMStreamChunk(content=self.turn["reply"])
            yield LLMStreamChunk(content="", finish_reason="stop")

        async def aclose(self):
            pass

    class Chat:
        def __init__(self, ws, name, locale, uid):
            config = MemoryConfig()
            profile = {name: {"_reserved": {"character_uid": uid}}}
            config.get_character_data = lambda: ("访客", name, {}, profile, {}, {}, {}, {}, {})
            self.provider = Reply()
            with patch.object(manager, "get_config_manager", return_value=config):
                m = self.host = core.LLMSessionManager(Queue(), name, f"你叫{name}。")
            m.websocket = ws
            m.input_mode = "text"
            m.user_language = locale
            m._start_turn_context = lambda *a, **kw: None
            m._focus_inline_decision = AsyncMock(return_value=False)
            m._fire_task = lambda coro: coro.close()
            with patch.object(_client, "create_chat_llm", return_value=self.provider):
                m.session = m._create_offline_vlm_client(
                    conversation_config=config.model, vision_config={}, tool_definitions=[],
                    max_response_length=300, external_tts_enabled=False,
                )
            m.session._fire_bus_task = lambda coro: coro.close()
            self.desktop = m._get_dialogue_output()
            m._dialogue_output = self

        async def start(self):
            await self.host.session.connect(self.host.character_prompt)
            self.host.is_active = self.host.session_ready = True

        async def handle(self, frame, turn, record):
            if set(frame) != {"action", "request_id", "data", "input_type", "source"}:
                raise ValueError("Only ordinary text input is supported")
            self.provider.turn = turn
            self.provider.record = record
            record["provider_calls"] = 0
            self.fragments = []
            self.ended = False
            await self.host._process_stream_data_internal(frame)
            if not self.ended or record["provider_calls"] != 1:
                raise RuntimeError("Incomplete Core reply")

        async def send_text(self, message, **presentation):
            record = self.provider.record
            proof = message["chat_original_source"]
            if message["request_id"] != record["request_id"] or message.get("assistant_initiated"):
                raise RuntimeError("Unexpected reply owner")
            if not self.fragments:
                record.update(turn_id=message["turn_id"], origin=proof["origin"],
                              reply_ms=round(time.time() * 1000))
            self.fragments.append(message["text"])
            return await self.desktop.send_text(message, **presentation)

        async def send_turn_end(self, message, **presentation):
            record = self.provider.record
            if "".join(self.fragments) != self.provider.turn["reply"]:
                raise RuntimeError("Core text differs from the recording")
            # Supply the pre-generated waveform where the external TTS worker
            # would deliver it, preserving Core's generation ID and frame lock.
            audio = self.provider.turn["pcm"]
            record["sample_count"] = len(audio) // 2
            if audio:
                if not await self.host.send_speech(audio, speech_id=record["turn_id"]):
                    raise RuntimeError("PCM was not delivered")
                if not await self.host.send_audio_done(record["turn_id"]):
                    raise RuntimeError("Speech was not closed")
            self.ended = await self.desktop.send_turn_end(message, **presentation)
            return self.ended

        async def close(self):
            await self.host.session.close()

    return Chat
