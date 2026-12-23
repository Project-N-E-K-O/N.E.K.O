"""Output ports for Core dialogue, independent of a desktop connection.

This is a delivery seam, not an external-input API. Selecting an output does not
select a history, grant memory/tool access, disable TTS, or create a new session.
A future platform ingress must establish those boundaries before using Core.
Only host code may supply an output; never deserialize one from an input message.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Protocol

from config.ws_events import WsEventType


class DialogueOutput(Protocol):
    """A session-owned delivery target. False means not delivered, not fallback.

    Payloads retain the existing Core event schema during this migration. Ports
    must not mutate them: the same events also belong to the memory sync lane.
    Exceptions and cancellation propagate to Core's existing delivery boundary.
    Implementations must not redirect failed deliveries to a different target.
    ``desktop_payload`` preserves legacy wire shapes for exceptional entry points;
    non-desktop ports use the complete canonical message instead.
    """

    async def send_text(
        self,
        message: Mapping[str, Any],
        *,
        ui_enabled: bool = True,
        tts_enabled: bool = True,
        tts_cutover: bool = False,
    ) -> bool: ...

    async def send_turn_end(
        self, message: Mapping[str, Any], *, desktop_payload: Mapping[str, Any] | None = None,
    ) -> bool: ...


class WebSocketDialogueOutput:
    """Desktop adapter; resolve the current connection at delivery time.

    Keep the existing locking contract: text sends use the connection lock;
    terminal notifications do not acquire it (session retirement can own it).
    Wire-only presentation flags never enter the history event. The capability
    resolver is supplied by Core, retaining its existing compatibility rules.
    """

    def __init__(
        self,
        websocket: Callable[[], Any],
        lock: Callable[[], Any],
        supports_capability: Callable[[Any, str], bool],
    ) -> None:
        self._websocket = websocket
        self._lock = lock
        self._supports_capability = supports_capability

    def _connected_socket(self):
        socket = self._websocket()
        if (
            socket
            and hasattr(socket, "client_state")
            and socket.client_state == socket.client_state.CONNECTED
        ):
            return socket
        return None

    async def send_text(
        self,
        message: Mapping[str, Any],
        *,
        ui_enabled: bool = True,
        tts_enabled: bool = True,
        tts_cutover: bool = False,
    ) -> bool:
        async def deliver() -> bool:
            socket = self._connected_socket()
            if socket is None:
                return False
            payload = dict(message)
            if (
                (not ui_enabled or not tts_enabled or tts_cutover)
                and self._supports_capability(socket, "spoken_delta")
            ):
                if not ui_enabled:
                    payload["ui_enabled"] = False
                if not tts_enabled:
                    payload["tts_enabled"] = False
                if tts_cutover:
                    payload["tts_cutover"] = True
            await socket.send_json(payload)
            return True

        lock = self._lock()
        if lock:
            async with lock:
                return await deliver()
        return await deliver()

    async def send_turn_end(
        self, message: Mapping[str, Any], *, desktop_payload: Mapping[str, Any] | None = None,
    ) -> bool:
        if desktop_payload is not None:
            payload = dict(desktop_payload)
        elif message["data"] == "turn end":
            payload = WsEventType.SYSTEM.frame(
                data="turn end",
                request_id=message.get("request_id"),
            )
            if "meta" in message:
                payload["meta"] = message["meta"]
        else:
            payload = dict(message)
        socket = self._connected_socket()
        if socket is None:
            return False
        await socket.send_json(payload)
        return True
