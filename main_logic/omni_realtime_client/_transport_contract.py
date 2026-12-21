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
"""Realtime and continuous voice transport contracts.

``OmniRealtimeClient`` supports multiple wire transports with different session
semantics:

* ``RealtimeTransportKind.WEBSOCKET`` -- OpenAI Realtime and OpenAI-compatible
  WebSocket providers (GPT, GLM, Qwen, StepFun, Grok, and Lanlan free routes).
  These speak JSON events over ``self.ws`` and serialize client-initiated
  responses through ``RealtimeResponseArbiter``.
* ``RealtimeTransportKind.GEMINI_LIVE`` -- Google GenAI Live SDK sessions over
  ``self._gemini_session`` / ``self._gemini_context_manager``. These do not
  accept JSON wire events, do not use the WebSocket response arbiter, and
  cannot update tools or clear audio buffers via ``session.update``.

* OpenAI Live uses a dedicated continuous session. Its JSON is not the
  Realtime event vocabulary; it never enters the Realtime response arbiter.

Adapters are stateless singletons resolved dynamically from the client's
transport mode so minimal ``__new__`` test doubles and runtime mode fixtures
remain accurate without cached adapter drift.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol, runtime_checkable


class RealtimeTransportKind(str, Enum):
    """Concrete wire transport backing an ``OmniRealtimeClient`` session."""

    WEBSOCKET = "websocket"
    GEMINI_LIVE = "gemini_live"
    OPENAI_LIVE = "openai_live"
    GEMINI_DUPLEX = "gemini_duplex"


@dataclass(frozen=True, slots=True)
class RealtimeTransportCapabilities:
    """Immutable transport-layer capability flags shared across providers."""

    kind: RealtimeTransportKind
    uses_json_events: bool
    uses_response_arbiter: bool
    supports_separate_passive_swap_prime: bool
    supports_async_native_image_rejection: bool
    supports_clear_audio_buffer: bool
    supports_mid_session_tool_update: bool


WEBSOCKET_TRANSPORT_CAPABILITIES = RealtimeTransportCapabilities(
    kind=RealtimeTransportKind.WEBSOCKET,
    uses_json_events=True,
    uses_response_arbiter=True,
    supports_separate_passive_swap_prime=True,
    supports_async_native_image_rejection=True,
    supports_clear_audio_buffer=True,
    supports_mid_session_tool_update=True,
)

GEMINI_LIVE_TRANSPORT_CAPABILITIES = RealtimeTransportCapabilities(
    kind=RealtimeTransportKind.GEMINI_LIVE,
    uses_json_events=False,
    uses_response_arbiter=False,
    supports_separate_passive_swap_prime=False,
    supports_async_native_image_rejection=False,
    supports_clear_audio_buffer=False,
    supports_mid_session_tool_update=False,
)


@runtime_checkable
class RealtimeTransportAdapter(Protocol):
    """Symmetric transport interface implemented by WebSocket and Gemini Live."""

    kind: RealtimeTransportKind
    capabilities: RealtimeTransportCapabilities

    def live_handle(self, client: Any) -> Any | None:
        """Return the active provider handle owned by the current connection."""

    def is_connected(self, client: Any) -> bool:
        """Whether this transport currently holds an attached provider handle."""

    def seize_teardown_handles(self, client: Any) -> tuple[Any | None, Any | None]:
        """Synchronously detach active transport handles for teardown."""

    async def connect(
        self,
        client: Any,
        instructions: str,
        *,
        native_audio: bool = True,
    ) -> None:
        """Open the underlying transport and configure the session."""

    async def run_receive_loop(self, client: Any) -> None:
        """Run the receive loop for this transport."""

    async def send_audio_pcm16(
        self,
        client: Any,
        audio_chunk: bytes,
        *,
        handoff_input_sequence: int,
        raise_on_error: bool = False,
        require_output_commit: bool = False,
    ) -> bool | None:
        """Send one 16kHz PCM audio chunk over this transport."""

    async def clear_audio_buffer(self, client: Any) -> None:
        """Clear server-side input audio buffer if the transport supports it."""

    async def cancel_response(
        self,
        client: Any,
        *,
        wait: bool = False,
        timeout: float = 3.0,
        send_guard: Any = None,
    ) -> None:
        """Cancel the currently active model response on this transport."""

    async def release_retired_connection(
        self,
        client: Any,
        ws: Any,
        gemini_context: Any = None,
        gemini_close_task: Any = None,
    ) -> None:
        """Physically release the transport resources detached for teardown."""

    async def finish_close(
        self,
        client: Any,
        ws: Any,
        gemini_context: Any,
        gemini_close_task: Any,
        retired_gemini_contexts: tuple[Any, ...],
    ) -> None:
        """Run the final transport-specific teardown step of ``close()``."""


class WebSocketRealtimeTransportAdapter:
    """Adapter for OpenAI-compatible JSON-over-WebSocket realtime sessions."""

    kind: RealtimeTransportKind = RealtimeTransportKind.WEBSOCKET
    capabilities: RealtimeTransportCapabilities = WEBSOCKET_TRANSPORT_CAPABILITIES

    def live_handle(self, client: Any) -> Any | None:
        return getattr(client, "ws", None)

    def is_connected(self, client: Any) -> bool:
        return self.live_handle(client) is not None

    def seize_teardown_handles(self, client: Any) -> tuple[Any | None, Any | None]:
        ws, client.ws = client.ws, None
        return ws, None

    async def connect(
        self,
        client: Any,
        instructions: str,
        *,
        native_audio: bool = True,
    ) -> None:
        await client._connect_websocket(instructions, native_audio=native_audio)

    async def run_receive_loop(self, client: Any) -> None:
        await client.handle_messages()

    async def send_audio_pcm16(
        self,
        client: Any,
        audio_chunk: bytes,
        *,
        handoff_input_sequence: int,
        raise_on_error: bool = False,
        require_output_commit: bool = False,
    ) -> bool | None:
        return await client._stream_audio_websocket(
            audio_chunk,
            handoff_input_sequence=handoff_input_sequence,
            require_output_commit=require_output_commit,
        )

    async def clear_audio_buffer(self, client: Any) -> None:
        await client._clear_audio_buffer_websocket()

    async def cancel_response(
        self,
        client: Any,
        *,
        wait: bool = False,
        timeout: float = 3.0,
        send_guard: Any = None,
    ) -> None:
        await client._cancel_response_websocket(
            wait=wait,
            timeout=timeout,
            send_guard=send_guard,
        )

    async def release_retired_connection(
        self,
        client: Any,
        ws: Any,
        gemini_context: Any = None,
        gemini_close_task: Any = None,
    ) -> None:
        await client._release_retired_websocket_connection(ws)

    async def finish_close(
        self,
        client: Any,
        ws: Any,
        gemini_context: Any,
        gemini_close_task: Any,
        retired_gemini_contexts: tuple[Any, ...],
    ) -> None:
        await client._release_retired_connection(ws, gemini_context, gemini_close_task)


class GeminiLiveRealtimeTransportAdapter:
    """Adapter for google-genai Gemini Live SDK realtime sessions."""

    kind: RealtimeTransportKind = RealtimeTransportKind.GEMINI_LIVE
    capabilities: RealtimeTransportCapabilities = GEMINI_LIVE_TRANSPORT_CAPABILITIES

    def live_handle(self, client: Any) -> Any | None:
        return getattr(client, "_gemini_session", None)

    def is_connected(self, client: Any) -> bool:
        return self.live_handle(client) is not None

    def seize_teardown_handles(self, client: Any) -> tuple[Any | None, Any | None]:
        ws, client.ws = client.ws, None
        return ws, getattr(client, "_gemini_context_manager", None)

    async def connect(
        self,
        client: Any,
        instructions: str,
        *,
        native_audio: bool = True,
    ) -> None:
        await client._connect_gemini(instructions, native_audio)
        client._response_arbiter.reset_connection_state()

    async def run_receive_loop(self, client: Any) -> None:
        await client._handle_messages_gemini()

    async def send_audio_pcm16(
        self,
        client: Any,
        audio_chunk: bytes,
        *,
        handoff_input_sequence: int,
        raise_on_error: bool = False,
        require_output_commit: bool = False,
    ) -> bool | None:
        await client._stream_audio_gemini(
            audio_chunk,
            raise_on_error=raise_on_error,
        )
        return True if require_output_commit else None

    async def clear_audio_buffer(self, client: Any) -> None:
        client._clear_audio_buffer_gemini()

    async def cancel_response(
        self,
        client: Any,
        *,
        wait: bool = False,
        timeout: float = 3.0,
        send_guard: Any = None,
    ) -> None:
        await client._cancel_response_gemini(send_guard=send_guard)

    async def release_retired_connection(
        self,
        client: Any,
        ws: Any,
        gemini_context: Any = None,
        gemini_close_task: Any = None,
    ) -> None:
        await client._release_retired_gemini_connection(
            ws,
            gemini_context,
            gemini_close_task,
        )

    async def finish_close(
        self,
        client: Any,
        ws: Any,
        gemini_context: Any,
        gemini_close_task: Any,
        retired_gemini_contexts: tuple[Any, ...],
    ) -> None:
        await client._finish_close_gemini(
            gemini_close_task,
            retired_gemini_contexts,
        )


WEBSOCKET_TRANSPORT_ADAPTER = WebSocketRealtimeTransportAdapter()
GEMINI_LIVE_TRANSPORT_ADAPTER = GeminiLiveRealtimeTransportAdapter()


def resolve_realtime_transport_adapter(client: Any) -> RealtimeTransportAdapter:
    """Resolve the active transport adapter from ``client`` without stale caching."""

    if getattr(client, "_is_gemini_duplex", False) is True:
        from ._gemini_duplex import GEMINI_DUPLEX_TRANSPORT_ADAPTER

        return GEMINI_DUPLEX_TRANSPORT_ADAPTER
    if getattr(client, "_is_gemini", False):
        return GEMINI_LIVE_TRANSPORT_ADAPTER
    if getattr(client, "_is_openai_live", False) is True:
        from ._openai_live import OPENAI_LIVE_TRANSPORT_ADAPTER

        return OPENAI_LIVE_TRANSPORT_ADAPTER
    return WEBSOCKET_TRANSPORT_ADAPTER
