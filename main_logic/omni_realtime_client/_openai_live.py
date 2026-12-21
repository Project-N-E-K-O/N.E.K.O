# -- coding: utf-8 --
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
"""OpenAI Live primary WebSocket. Keep the Realtime event stream and its arbiter separate."""

from __future__ import annotations

import asyncio
import base64
import json
import math
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import websockets
from websockets.exceptions import ConnectionClosed

from ._live_dialogue import LiveDelegation, LiveDialogue, LiveResult
from ._live_judgment import LiveJudgment
from ._live_updates import LiveUpdates
from ._shared import logger
from ._transport_contract import (
    RealtimeTransportCapabilities,
    RealtimeTransportKind,
    WebSocketRealtimeTransportAdapter,
)


def remote_plaintext(base_url):
    """Only warn on an explicitly configured non-loopback plaintext endpoint."""
    from utils.loopback import is_loopback_peer_host

    parsed = urlsplit(base_url)
    return parsed.scheme == "ws" and not is_loopback_peer_host(parsed.hostname)


def _endpoint(base_url):
    # Keep the configured host and reverse-proxy prefix. Live takes no model query.
    parsed = urlsplit(base_url)
    if (
        parsed.scheme not in ("wss", "ws")
        or not parsed.netloc
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "Live requires a WebSocket base URL without a query or fragment"
        )
    path = parsed.path.rstrip("/")
    if path.endswith("/realtime"):
        path = path.removesuffix("/realtime") + "/live/sessions"
    elif not path.endswith("/live/sessions"):
        raise ValueError("Expected a Realtime or Live sessions endpoint")
    return urlunsplit(parsed._replace(path=path))


class LiveConnection:
    """State is bound to one physical socket, including during replacement."""

    def __init__(self, client, socket):
        self.client = client
        self.socket = socket
        self.updates = LiveUpdates(self)
        self.dialogue = LiveDialogue(
            client, self.current, output_caption=self.updates.output_caption,
            on_admitted=self._admitted,
        )
        self.judgment = None
        self._judging = None
        self.closing = False
        self.closed = asyncio.Event()
        self.receiver = None
        self._reader_released = asyncio.Event()
        self.pending = set()
        self.delegations = set()
        self.seconds = 0.0
        self.final_usage = False
        self.generation = None

    def current(self):
        return (
            self.client.ws is self
            and not self.closing
            and not self.closed.is_set()
            and self.generation == self.client._connection_generation
        )

    async def send(self, kind, *, event_id=None, **data):
        await self.socket.send(
            json.dumps({"type": kind, "event_id": event_id or uuid4().hex, **data})
        )

    async def start(self, instructions):
        await self.send(
            "session.start",
            session={
                "model": self.client.model,
                "instructions": instructions,
                "audio": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "output": {"voice": self.client.voice or "marin"},
                },
                "delegation": {"type": "client"},
                "store": False,
            },
        )
        async with asyncio.timeout(15):
            ready = json.loads(await self.socket.recv())
            if not isinstance(ready, dict) or ready.get("type") != "session.started":
                raise ConnectionError("Live session start was not acknowledged")

    async def append(self, content, *, announce=False, delegation_id=None):
        return await self.updates.submit(
            content, announce=announce, delegation_id=delegation_id
        )

    async def typed_input(self, text):
        # https://developers.openai.com/api/docs/guides/live-delegation#reply-to-a-typed-message-aloud
        return await self.updates.submit(text, typed=True)

    def _admitted(self, text):
        judge = getattr(self.client, "on_live_intent", None)
        if judge is None or not self.current():
            return
        if self._judging is not None and not self._judging.done():
            self._judging.cancel()
        self.judgment = LiveJudgment(self, text)
        self._judging = asyncio.create_task(self.judgment.run(judge))
        self.track(self._judging)

    async def _delegate(self, request_id, offset, input_epoch):
        # A delegation has a timestamp, not a transcript. It can arrive before
        # the input does. Never call the backend on provisional/rejected speech.
        callback = self.client.on_live_delegation
        if callback is None or input_epoch != self.dialogue.input_epoch:
            return
        deadline = await self.dialogue.wait_for_delegation_input(offset, input_epoch)
        if deadline is None:
            return
        revision = self.dialogue.revision

        def current():
            return (
                self.current() and self.dialogue.input_ready.is_set()
                and input_epoch == self.dialogue.input_epoch
                and self.dialogue.revision == revision and not self.dialogue.muted
                and self.dialogue.committed_input_current()
            )

        async with asyncio.timeout_at(deadline):
            if not current():
                return
            text = self.dialogue.delegation_text(offset)
            if not text or len(text) > 500:
                return
            request = LiveDelegation(request_id, offset, text)
            judgment = self.judgment
            if judgment is not None and judgment.text == text and judgment.current():
                await judgment.read(request, deadline=deadline)
                return
            result = await callback(request)
        if isinstance(result, LiveResult) and current():
            submitted = await self.updates.submit(
                result.content, announce=result.announce, delegation_id=request_id, guard=current
            )
            if submitted and current():
                self.client._note_live_result_sent()

    def track(self, task):
        self.pending.add(task)
        task.add_done_callback(self._submitted)

    def _submitted(self, task):
        self.pending.discard(task)
        if not task.cancelled():
            task.exception()  # A delegate failure cannot terminate the media loop.

    def _usage(self, event):
        usage = event.get("usage", {})
        if not isinstance(usage, dict):
            raise ValueError("Invalid Live usage")
        seconds = usage.get("seconds")
        if (
            type(seconds) in (int, float)
            and math.isfinite(seconds)
            and seconds >= self.seconds
        ):
            self.seconds = seconds
            self.final_usage = event["type"] == "session.closed"
            if self.generation == self.client._connection_generation:
                self.client.live_usage_seconds = seconds
                self.client.live_usage_final = self.final_usage

    async def handle(self, event):
        if not isinstance(event, dict):
            raise ValueError("Invalid Live frame")
        kind = event.get("type")
        if kind in ("session.usage.updated", "session.closed"):
            self._usage(event)
            if kind == "session.closed":
                self.updates.disconnected()
                self.closed.set()
            return
        if not self.current():
            return
        if kind in ("session.thinking.appended", "session.commentary.appended"):
            self.updates.receipt(event)
            return
        if kind == "session.input_transcript.delta":
            self.updates.finish()
        start = event.get("start_ms")
        if kind in ("session.output_audio.delta", "session.output_transcript.delta"):
            if type(start) is int and start < self.dialogue.output_floor:
                return
        if kind == "session.output_audio.delta":
            delivered = await self.dialogue.audio(
                base64.b64decode(event["delta"], validate=True)
            )
            if delivered:
                self.updates.native_audio_sent(start)
        elif kind in (
            "session.input_transcript.delta",
            "session.output_transcript.delta",
        ):
            user = kind == "session.input_transcript.delta"
            if (
                user and isinstance(event.get("delta"), str) and event["delta"]
                and self.dialogue.timeline.separates(
                    self.dialogue.user.parts, start, event.get("end_ms")
                )
            ):
                epoch = self.dialogue.input_epoch
                await self.dialogue.commit_input()
                if not self.current() or self.dialogue.input_epoch != epoch:
                    return
            self.dialogue.transcript(event, user=user)
            if kind == "session.output_transcript.delta":
                await self.dialogue.flush_captions()
        elif kind == "session.delegation.created":
            entry = event.get("delegation")
            if not isinstance(entry, dict):
                raise ValueError("Invalid Live delegation")
            request_id, offset = entry.get("id"), event.get("offset_ms")
            if (
                entry.get("target") == "client"
                and type(offset) is int
                and offset >= 0
                and isinstance(request_id, str)
                and request_id
                and request_id not in self.delegations
            ):
                self.delegations.add(request_id)
                if self.dialogue.external_input is None:
                    self.dialogue.note_delegation(offset)
                task = asyncio.create_task(
                    self._delegate(request_id, offset, self.dialogue.input_epoch)
                )
                self.track(task)
        elif kind == "error" and not self.updates.reject(event):
            raise ConnectionError("Live session returned an error")

    async def read_prime_receipts(self, done):
        """No listener yet. Process control frames only, never pre-promote audio."""
        while not done.done() and self.current():
            try:
                event = json.loads(await self.socket.recv())
                if not isinstance(event, dict) or event.get("type") not in (
                    "session.thinking.appended",
                    "session.commentary.appended",
                    "session.usage.updated",
                    "session.closed",
                    "error",
                ):
                    raise ConnectionError("Unexpected output while priming Live context")
                await self.handle(event)
            except ValueError:
                raise ConnectionError("Invalid Live control frame while priming") from None
        if not done.done():
            done.set_result(False)

    async def run(self):
        async with self.updates.prime_lock:
            if self.receiver is not None:
                raise RuntimeError("Live already has an event consumer")
            if not self.current():
                return
            self._reader_released.clear()
            self.receiver = asyncio.current_task()
        try:
            while self.current():
                deadline = self.dialogue.input_deadline or self.dialogue.deadline
                if deadline is not None and self.dialogue.clock() >= deadline:
                    await self.dialogue.settle()
                    continue
                try:
                    wait = (
                        None
                        if deadline is None
                        else max(0, deadline - self.dialogue.clock())
                    )
                    async with asyncio.timeout(wait):
                        raw = await self.socket.recv()
                except TimeoutError:
                    # recv() is cancellation-safe. A quiet gap is a local
                    # conversation boundary, never a command to the provider.
                    if deadline is None:
                        raise
                    continue
                await self.handle(json.loads(raw))
        except Exception as exc:
            # Do not log raw provider frames or callback exception contents.
            logger.warning("Live receive loop failed (%s)", type(exc).__name__)
        finally:
            self.updates.disconnected()
            self.receiver = None
            self._reader_released.set()
        if self.client.ws is self and not self.closing:
            self.dialogue.close_observation("unknown")
            await self.client._recover_receive_loop_disconnect(
                self,
                self.generation,
                "Live session ended",
                status_code="CHARACTER_DISCONNECTED",
            )

    async def close(self):
        self.closing = True
        self.updates.disconnected()
        self.dialogue.close_observation("unknown")
        for task in tuple(self.pending):
            task.cancel()
        try:
            if not self.closed.is_set():
                async with asyncio.timeout(2):
                    await self.send("session.close")
                    # A detached reader can be draining its last recv. It owns
                    # that event until it returns or the host cancels it.
                    if self.receiver and self.receiver is not asyncio.current_task():
                        # The host can do more work after run(), including
                        # waiting for our close. Only wait for the recv owner.
                        await self._reader_released.wait()
                    async with self.updates.prime_lock:
                        while not self.closed.is_set():
                            await self.handle(json.loads(await self.socket.recv()))
        except (TimeoutError, OSError, ValueError, ConnectionClosed) as exc:
            # Do not conflate incomplete session shutdown with a later
            # WebSocket close-handshake failure or log provider payloads.
            if not self.closed.is_set():
                logger.info("GPT-Live close unconfirmed (%s)", type(exc).__name__)
        finally:
            await self.socket.close()
            if self.closed.is_set() and getattr(self.socket, "close_code", None) == 1006:
                logger.info("GPT-Live session ended before abnormal WebSocket shutdown")


class OpenAILiveTransportAdapter(WebSocketRealtimeTransportAdapter):
    kind = RealtimeTransportKind.OPENAI_LIVE
    capabilities = RealtimeTransportCapabilities(
        kind=kind,
        uses_json_events=False,
        uses_response_arbiter=False,
        supports_separate_passive_swap_prime=True,
        supports_async_native_image_rejection=False,
        supports_clear_audio_buffer=False,
        supports_mid_session_tool_update=False,
    )

    async def connect(self, client, instructions, *, native_audio=True):
        socket = await websockets.connect(
            _endpoint(client.base_url),
            additional_headers={"Authorization": f"Bearer {client.api_key}"},
            close_timeout=2,
        )
        connection = LiveConnection(client, socket)
        try:
            await connection.start(instructions)
        except BaseException:
            await socket.close()
            raise
        client.ws = connection
        client._on_connection_attached()
        connection.generation = client._connection_generation
        client.live_usage_seconds = 0.0
        client.live_usage_final = False
        client.instructions = instructions
        client._fatal_error_occurred = False
        client._clear_uplink_resampler()
        if client._audio_processor is not None:
            client._audio_processor.reset()

    async def run_receive_loop(self, client):
        if client.ws is not None:
            await client.ws.run()

    async def send_audio_pcm16(
        self,
        client,
        audio_chunk,
        *,
        handoff_input_sequence,
        ingress_route_identity=None,
        raise_on_error=False,
        require_output_commit=False,
    ):
        connection = client.ws
        if connection is None or not connection.current():
            return False if require_output_commit else None
        if handoff_input_sequence > getattr(
            client, "_voice_handoff_sent_input_sequence", 0
        ):
            # A live mic must not wait for (or get credited to) a nudge.
            connection.updates.finish()
        audio = client._resample_uplink(audio_chunk)
        if not audio:
            client._rollback_voice_handoff_input_open(handoff_input_sequence)
            return None
        await connection.send(
            "session.input_audio.append", audio=base64.b64encode(audio).decode("ascii")
        )
        if not connection.current():
            return False if require_output_commit else None
        loud = handoff_input_sequence > getattr(client, "_voice_handoff_sent_input_sequence", 0)
        samples = len(audio) // 2
        client._note_voice_handoff_audio_append(
            samples=samples,
            input_sequence=handoff_input_sequence,
        )
        end = client._voice_handoff_audio_samples
        connection.dialogue.timeline.sent(
            (end - samples) // 24, end // 24, handoff_input_sequence, ingress_route_identity,
            loud=loud,
            # Ignore resampler tails produced by digitally silent input.
            soft=not loud and audio_chunk.count(0) < len(audio_chunk),
        )
        if loud and connection.dialogue.input_ready.is_set():
            connection.dialogue.notify_input_change()
        return True if require_output_commit else None

    async def clear_audio_buffer(self, client):
        # There is no input_audio_buffer on the continuous protocol.
        return None

    async def cancel_response(
        self, client, *, wait=False, timeout=3.0, send_guard=None
    ):
        if client.ws is not None and (send_guard is None or send_guard()):
            client.ws.updates.finish()
            client.ws.dialogue.interrupt()


OPENAI_LIVE_TRANSPORT_ADAPTER = OpenAILiveTransportAdapter()
