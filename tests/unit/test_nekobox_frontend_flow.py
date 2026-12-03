"""The nekobox headless frontend against a stand-in main server on loopback.

The stand-in speaks just enough of the page protocol (``/ws/<character>`` and
``/api/config/page_config``) to check the order of what the headless frontend
sends and how it reads what comes back. The real protocol is exercised by a
nekobox run against the real main server; this keeps the client's own logic
from regressing without one.
"""
from __future__ import annotations

import asyncio
import http
import json

import pytest
import websockets

from tests.nekobox.frontend.headless import FrontendError, HeadlessFrontend

CHARACTER = "Nana"


class StandInMainServer:
    """A websocket server that answers the page-config request on the same port."""

    def __init__(self, *, fail_session: bool = False, silent_session: bool = False) -> None:
        self.received: list[dict] = []
        self.connections = 0
        self.closed = asyncio.Event()
        self.fail_session = fail_session
        self.silent_session = silent_session
        self._server = None
        self.port = 0

    async def __aenter__(self) -> "StandInMainServer":
        self._server = await websockets.serve(self._handle, "127.0.0.1", 0, process_request=self._http)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_exc) -> None:
        self._server.close()
        await self._server.wait_closed()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _http(self, connection, request):
        if request.path.startswith("/api/config/page_config"):
            body = json.dumps({"lanlan_name": CHARACTER, "autostart_csrf_token": "token-1"})
            return connection.respond(http.HTTPStatus.OK, body)
        return None

    async def _handle(self, connection) -> None:
        self.connections += 1

        async def send(payload: dict) -> None:
            await connection.send(json.dumps(payload))

        try:
            async for raw in connection:
                message = json.loads(raw)
                self.received.append(message)
                action = message.get("action")
                if action == "ping":
                    await send({"type": "pong"})
                elif action == "greeting_check":
                    await send({"type": "session_preparing", "input_mode": "text"})
                    await send({"type": "session_started", "input_mode": "text"})
                    await send({"type": "gemini_response", "text": "You are back.", "isNewMessage": True, "turn_id": "g1"})
                    await send({"type": "system", "data": "turn end agent_callback"})
                elif action == "start_session":
                    if self.silent_session:
                        continue
                    await send({"type": "session_preparing", "input_mode": "text"})
                    if self.fail_session:
                        await send({"type": "status", "message": json.dumps({"code": "MEMORY_SERVER_NOT_RUNNING"})})
                        await send({"type": "session_failed", "input_mode": "text", "request_id": message["request_id"]})
                    else:
                        await send({"type": "session_started", "input_mode": "text", "request_id": message["request_id"]})
                elif action == "stream_data":
                    request_id = message["request_id"]
                    await send({"type": "user_activity"})
                    await send({"type": "gemini_response", "text": "echo: ", "isNewMessage": True, "request_id": request_id, "turn_id": "t"})
                    await send({"type": "gemini_response", "text": message["data"], "isNewMessage": False, "request_id": request_id})
                    await send({"type": "system", "data": "turn end", "request_id": request_id})
                elif action == "end_session":
                    await send({"type": "status", "message": json.dumps({"code": "CHARACTER_LEFT"})})
        finally:
            self.closed.set()

    def actions(self) -> list[str]:
        return [message.get("action") for message in self.received if message.get("action") != "ping"]


async def test_page_load_greeting_and_turns_in_page_order():
    async with StandInMainServer() as server:
        page = HeadlessFrontend(server.url, CHARACTER)
        try:
            await page.open()
            assert page._csrf_token == "token-1"
            await page.greeting_check()
            for _ in range(100):
                if not page._turns.empty():
                    break
                await asyncio.sleep(0.02)
            greeting = page.take_unsolicited()
            assert [(turn.kind, turn.text) for turn in greeting] == [("unsolicited", "You are back.")]
            # The greeting opened a session by itself, so no start_session is sent now.
            first = await page.send_text("hello", timeout=10)
            second = await page.send_text("again", timeout=10)
            assert (first.kind, first.text, first.error) == ("reply", "echo: hello", "")
            assert second.text == "echo: again" and second.request_id != first.request_id
            assert server.actions() == ["greeting_check", "stream_data", "stream_data"]
            sent = server.received[-1]
            assert sent["input_type"] == "text" and sent["request_id"].startswith("req-")
        finally:
            await page.aclose()
        await asyncio.wait_for(server.closed.wait(), timeout=5)
        # Closing the window sends nothing first.
        assert "end_session" not in server.actions()


async def test_first_message_starts_the_text_session_exactly_once():
    async with StandInMainServer() as server:
        page = HeadlessFrontend(server.url, CHARACTER)
        try:
            await page.open()
            await page.send_text("one", timeout=10)
            await page.send_text("two", timeout=10)
            assert server.actions() == ["start_session", "stream_data", "stream_data"]
            start = server.received[0]
            assert start["input_type"] == "text" and start["new_session"] is False
            # After the server says the character left, the page starts a session again.
            await page.end_session()
            await page.send_text("three", timeout=10)
            assert server.actions()[-3:] == ["end_session", "start_session", "stream_data"]
        finally:
            await page.aclose()


async def test_reopening_the_page_forgets_the_old_session():
    async with StandInMainServer() as server:
        page = HeadlessFrontend(server.url, CHARACTER)
        try:
            await page.open()
            await page.send_text("one", timeout=10)
            await page.close()
            assert page.connected is False and page.text_session_active is False
            await page.open()
            await page.send_text("two", timeout=10)
            assert server.connections == 2
            assert server.actions() == ["start_session", "stream_data", "start_session", "stream_data"]
        finally:
            await page.aclose()


async def test_failed_session_start_is_an_error_not_a_hang():
    async with StandInMainServer(fail_session=True) as server:
        page = HeadlessFrontend(server.url, CHARACTER)
        try:
            await page.open()
            with pytest.raises(FrontendError, match="session_failed"):
                await page.send_text("hello", timeout=10)
            assert "stream_data" not in server.actions()
        finally:
            await page.aclose()


async def test_sending_without_an_open_page_is_refused():
    page = HeadlessFrontend("http://127.0.0.1:1", CHARACTER)
    try:
        with pytest.raises(FrontendError, match="not open"):
            await page.send_text("hello")
    finally:
        await page.aclose()
