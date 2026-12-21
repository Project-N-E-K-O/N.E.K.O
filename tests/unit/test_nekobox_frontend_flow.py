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

import httpx2 as httpx
import pytest
import websockets

from tests.nekobox.frontend.headless import (
    PartlySentError,
    JPEG_DATA_URL_PREFIX,
    MAX_ATTACHED_JPEG_BYTES,
    FrontendError,
    HeadlessFrontend,
    jpeg_data_url,
)

CHARACTER = "Nana"


class StandInMainServer:
    """A websocket server that answers the page-config request on the same port."""

    def __init__(
        self, *, fail_session: bool = False, silent_session: bool = False, page_config: str | None = None,
        refuse_socket: bool = False,
    ) -> None:
        self.page_config = page_config
        self.refuse_socket = refuse_socket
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
            return connection.respond(http.HTTPStatus.OK, body if self.page_config is None else self.page_config)
        if self.refuse_socket:
            return connection.respond(http.HTTPStatus.FORBIDDEN, "no")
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
                    await send({"type": "assistant_response", "text": "You are back.", "isNewMessage": True, "turn_id": "g1"})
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
                elif action == "stream_data" and message.get("input_type") != "text":
                    # A picture is queued until the text of the same request arrives.
                    continue
                elif action == "ask_for_screen":
                    await send({"type": "request_screenshot", "request_id": message.get("round")})
                elif action == "stream_data":
                    request_id = message["request_id"]
                    await send({"type": "user_activity"})
                    await send({"type": "assistant_response", "text": "echo: ", "isNewMessage": True, "request_id": request_id, "turn_id": "t"})
                    await send({"type": "assistant_response", "text": message["data"], "isNewMessage": False, "request_id": request_id})
                    await send({"type": "system", "data": "turn end", "request_id": request_id})
                elif action == "push":
                    # A whole message nobody asked for, then the start of another.
                    await send({"type": "assistant_response", "text": "are you there?", "isNewMessage": True, "turn_id": "p1"})
                    await send({"type": "system", "data": "turn end"})
                    await send({"type": "assistant_response", "text": "half a sen", "isNewMessage": True, "turn_id": "p2"})
                elif action == "drop":
                    await connection.close()
                elif action == "say_half_then_close":
                    # Half a message, then an ordinary close (code 1000), as the
                    # product's ``websocket.close()`` sends it.
                    await send({"type": "assistant_response", "text": "I was just say", "isNewMessage": True, "turn_id": "h1"})
                    await connection.close()
                elif action == "say_half_then_vanish":
                    await send({"type": "assistant_response", "text": "I was just say", "isNewMessage": True, "turn_id": "h2"})
                    connection.transport.abort()  # no close frame at all
                elif action == "end_session":
                    await send({"type": "status", "message": json.dumps({"code": "CHARACTER_LEFT"})})
        finally:
            self.closed.set()

    def actions(self) -> list[str]:
        """What the page sent, without its keep-alive and its screen-consent report."""
        quiet = ("ping", "proactive_vision_consent")
        return [message.get("action") for message in self.received if message.get("action") not in quiet]

    def of(self, action: str) -> list[dict]:
        return [message for message in self.received if message.get("action") == action]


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
            start = server.of("start_session")[0]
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


async def _until(condition, *, seconds: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + seconds
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "condition not met in time"
        await asyncio.sleep(0.01)


async def test_closing_the_page_hands_over_what_nobody_took_and_keeps_nothing():
    async with StandInMainServer() as server:
        page = HeadlessFrontend(server.url, CHARACTER)
        try:
            await page.open()
            await page._send({"action": "push"})
            await _until(lambda: page.turn_in_progress)
            leftover = await page.close()
            assert [(turn.text, turn.error) for turn in leftover] == [
                ("are you there?", ""),
                ("half a sen", "connection closed mid-turn"),
            ]
            assert page.take_unsolicited() == []
            # A new page starts clean: nothing of the old one turns up in it.
            await page.open()
            await page.send_text("hello", timeout=10)
            assert page.take_unsolicited() == []
            assert await page.close() == []
        finally:
            await page.aclose()


async def test_a_socket_the_server_dropped_is_a_failed_exchange_not_a_crash():
    async with StandInMainServer() as server:
        page = HeadlessFrontend(server.url, CHARACTER)
        try:
            await page.open()
            await page._send({"action": "drop"})
            await _until(lambda: not page.connected)
            # The socket object is still there; the first send since finds it closed.
            assert page._ws is not None
            with pytest.raises(FrontendError, match="sending on the websocket failed: ConnectionClosed"):
                await page.greeting_check()
            with pytest.raises(FrontendError, match="not open"):
                await page.send_text("hello", timeout=5)
        finally:
            await page.aclose()


async def test_a_page_that_does_not_load_is_a_frontend_error_whatever_the_cause():
    async with StandInMainServer(page_config="<html>not json</html>") as server:
        page = HeadlessFrontend(server.url, CHARACTER)
        try:
            with pytest.raises(FrontendError, match="page configuration"):
                await page.open()
        finally:
            await page.aclose()
    async with StandInMainServer(page_config="[1, 2]") as server:
        page = HeadlessFrontend(server.url, CHARACTER)
        try:
            with pytest.raises(FrontendError, match="not an object"):
                await page.open()
        finally:
            await page.aclose()
    async with StandInMainServer(refuse_socket=True) as server:
        page = HeadlessFrontend(server.url, CHARACTER)
        try:
            with pytest.raises(FrontendError, match="connecting the websocket failed"):
                await page.open()
            assert page.connected is False
        finally:
            await page.aclose()
    page = HeadlessFrontend("http://127.0.0.1:1", CHARACTER)
    try:
        with pytest.raises(FrontendError, match="loading the page configuration failed"):
            await page.open()
    finally:
        await page.aclose()


async def test_the_page_reaches_the_local_stack_whatever_proxy_the_environment_names(monkeypatch):
    # With a proxy in the environment (and loopback not excluded) the websockets
    # library would send the connection to the proxy, which cannot reach a port
    # on this machine. The page configuration would load and the socket would not.
    for name in ("no_proxy", "NO_PROXY", "ws_proxy", "WS_PROXY", "all_proxy", "ALL_PROXY", "https_proxy", "HTTPS_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    async with StandInMainServer() as server:
        page = HeadlessFrontend(server.url, CHARACTER)
        try:
            await page.open()
            reply = await page.send_text("hello", timeout=10)
            assert reply.text == "echo: hello"
        finally:
            await page.aclose()


async def test_the_page_knows_when_it_was_the_server_that_closed_the_socket():
    # An ordinary close from the server ends the read loop without an error,
    # so "who closed it" must not hang on an exception being raised.
    for action, expected in (("say_half_then_close", "1000"), ("say_half_then_vanish", "1006")):
        async with StandInMainServer() as server:
            page = HeadlessFrontend(server.url, CHARACTER)
            try:
                await page.open()
                assert page.closed_by_server == ""
                await page._send({"action": action})
                await _until(lambda: not page.connected)
                assert page.closed_by_server.startswith(expected), (action, page.closed_by_server)
                assert page.window_open is True  # the window is still there; only the socket went
                leftover = await page.close()
                assert [(turn.text, turn.error) for turn in leftover] == [("I was just say", "connection closed mid-turn")]
                assert page.closed_by_server.startswith(expected)  # still known after the window closes
                # A page opened afresh starts with a clean slate.
                await page.open()
                assert page.closed_by_server == ""
            finally:
                await page.aclose()


async def test_a_window_the_user_closes_is_not_blamed_on_the_server():
    async with StandInMainServer() as server:
        page = HeadlessFrontend(server.url, CHARACTER)
        try:
            await page.open()
            await page._send({"action": "push"})
            await _until(lambda: page.turn_in_progress)
            leftover = await page.close()
            assert [turn.error for turn in leftover] == ["", "connection closed mid-turn"]
            assert page.closed_by_server == ""
        finally:
            await page.aclose()


class _WoundDownSocket:
    """A socket around the moment the window closes.

    ``code_before`` is its close code when the close begins (None: still
    open). ``server_first`` is the protocol's record of whose close frame came
    first, None when there were not two close frames.
    """

    def __init__(self, *, code_before: int | None, code_after: int, server_first: bool | None) -> None:
        self.close_code = code_before
        self.close_reason = "going away" if code_after == 1000 else ""
        self._code_after = code_after
        self.protocol = type("Protocol", (), {"close_rcvd_then_sent": server_first})()

    async def close(self) -> None:
        if self.close_code is None:
            self.close_code = self._code_after


async def test_who_closed_the_socket_is_told_apart_also_when_the_reader_never_saw_it():
    # The reader is cancelled when the window closes. A disconnect it had not
    # got round to handling has to be recognised some other way, and a close
    # of our own must never be mistaken for one.
    cases = (
        # The connection was cut (no close frame) and the reader had not noticed yet.
        ({"code_before": 1006, "code_after": 1006, "server_first": None}, "1006"),
        # The server's close frame and ours crossed; the server's came first.
        ({"code_before": None, "code_after": 1000, "server_first": True}, "1000 going away"),
        # We closed, the server answered: an ordinary closing of the window.
        ({"code_before": None, "code_after": 1000, "server_first": False}, ""),
        # We closed and the server never answered the handshake: 1006 afterwards, but ours.
        ({"code_before": None, "code_after": 1006, "server_first": None}, ""),
    )
    for socket, expected in cases:
        page = HeadlessFrontend("http://127.0.0.1:1", CHARACTER)
        try:
            page._ws = _WoundDownSocket(**socket)
            assert await page.close() == []
            assert page.closed_by_server == expected, socket
        finally:
            await page.aclose()


# ------------------------------------------------------------ pictures and screen

JPEG = b"\xff\xd8\xff\xe0" + b"picture-bytes" * 8


async def test_a_picture_goes_out_first_under_the_request_id_of_its_text():
    async with StandInMainServer() as server:
        page = HeadlessFrontend(server.url, CHARACTER)
        try:
            await page.open()
            reply = await page.wait_reply(await page.begin_text("look at this", images=[JPEG, JPEG + b"2"]), timeout=10)
            assert reply.text == "echo: look at this"
            frames = server.of("stream_data")
            assert [frame["input_type"] for frame in frames] == ["user_image", "user_image", "text"]
            assert len({frame["request_id"] for frame in frames}) == 1
            assert frames[0]["data"] == jpeg_data_url(JPEG) and frames[0]["data"].startswith(JPEG_DATA_URL_PREFIX)
            # The session was started once, before the first frame.
            assert server.actions() == ["start_session", "stream_data", "stream_data", "stream_data"]
            # What the server would refuse is refused here, before anything is sent.
            before = len(server.received)
            with pytest.raises(FrontendError, match="only JPEG"):
                await page.begin_text("a png", images=[b"\x89PNG\r\n\x1a\n" + b"0" * 32])
            with pytest.raises(FrontendError, match="larger than the page would send"):
                await page.begin_text("too big", images=[JPEG + b"0" * MAX_ATTACHED_JPEG_BYTES])
            assert len(server.received) == before
        finally:
            await page.aclose()


async def test_a_message_that_breaks_off_after_its_pictures_says_how_many_had_gone_out():
    async with StandInMainServer() as server:
        page = HeadlessFrontend(server.url, CHARACTER)
        try:
            await page.open()
            await page.wait_reply(await page.begin_text("hello"), timeout=10)  # the text session is up
            real_send = page._send

            async def text_does_not_go(payload):
                if payload.get("input_type") == "text":
                    raise FrontendError("sending on the websocket failed: ConnectionClosed")
                await real_send(payload)

            page._send = text_does_not_go
            with pytest.raises(PartlySentError, match="ConnectionClosed") as caught:
                await page.begin_text("look at these", images=[JPEG, JPEG + b"2"])
            assert caught.value.images_sent == 2 and caught.value.request_id
            await _until(lambda: len([frame for frame in server.of("stream_data") if frame["input_type"] == "user_image"]) == 2)
            pictures = [frame for frame in server.of("stream_data") if frame["input_type"] == "user_image"]
            # They are with the server, under the request id the error names; the text is not.
            assert {frame["request_id"] for frame in pictures} == {caught.value.request_id}
            assert [frame["data"] for frame in server.of("stream_data") if frame["input_type"] == "text"] == ["hello"]

            async def nothing_goes(payload):
                raise FrontendError("sending on the websocket failed: ConnectionClosed")

            # When not even the first picture went, it is the plain error: nothing is with the server.
            page._send = nothing_goes
            with pytest.raises(FrontendError) as plain:
                await page.begin_text("look", images=[JPEG])
            assert not isinstance(plain.value, PartlySentError)
            page._send = real_send
        finally:
            await page.aclose()


async def test_the_page_reports_screen_consent_when_the_socket_opens():
    async with StandInMainServer() as server:
        for granted in (False, True):
            page = HeadlessFrontend(server.url, CHARACTER)
            page.vision_enabled = granted
            try:
                await page.open()
                await page.send_text("hi", timeout=10)
            finally:
                await page.aclose()
        assert [message["enabled"] for message in server.of("proactive_vision_consent")] == [False, True]


async def test_a_request_for_the_screen_is_answered_with_it_declined_or_left_alone():
    async with StandInMainServer() as server:
        page = HeadlessFrontend(server.url, CHARACTER)
        page.vision_enabled = True
        page.set_screen(JPEG)
        try:
            await page.open()
            await page._send({"action": "ask_for_screen", "round": "round-1"})
            await _until(lambda: server.of("screenshot_response"))
            answer = server.of("screenshot_response")[0]
            assert answer == {"action": "screenshot_response", "data": jpeg_data_url(JPEG), "request_id": "round-1"}

            # Nothing on the screen: the page stays silent and the server's own timeout decides.
            page.set_screen(None)
            assert page.screen_shown is False
            await page._send({"action": "ask_for_screen", "round": "round-2"})
            await _until(lambda: len(page.screenshot_requests) == 2)
            assert len(server.of("screenshot_response")) == 1

            # Screen access withdrawn: an explicit refusal, with the request's id.
            page.vision_enabled = False
            page.set_screen(JPEG)
            await page._send({"action": "ask_for_screen", "round": "round-3"})
            await _until(lambda: len(server.of("screenshot_response")) == 2)
            assert server.of("screenshot_response")[1] == {
                "action": "screenshot_response", "data": "", "declined": True, "request_id": "round-3",
            }
            assert [entry["answered"] for entry in page.screenshot_requests] == ["picture", "nothing", "declined"]
        finally:
            await page.aclose()


def _page_with_http(handler) -> HeadlessFrontend:
    page = HeadlessFrontend("http://127.0.0.1:1", CHARACTER)
    page._http = httpx.AsyncClient(base_url=page.main_url, transport=httpx.MockTransport(handler))
    page._csrf_token = "token-1"
    return page


async def test_a_proactive_request_carries_the_screen_only_when_she_lets_it_look():
    seen: list[dict] = []
    title = {"success": True, "window_title": "Stardew Valley"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/get_window_title":
            return httpx.Response(200, json=title)
        seen.append({"body": json.loads(request.content), "origin": request.headers.get("origin"), "csrf": request.headers.get("x-csrf-token")})
        return httpx.Response(200, json={"success": True, "action": "chat", "reason_code": "CHAT_DELIVERED"})

    page = _page_with_http(handler)
    try:
        # Screen access not granted: the request of a page that may not look.
        result = await page.proactive_chat(enabled_modes=["video", "music", "meme"], base_interval_seconds=15.0, now=1000.0)
        assert seen[0]["body"]["enabled_modes"] == ["video", "music", "meme"]
        assert "screenshot_data" not in seen[0]["body"] and "window_title" not in seen[0]["body"]
        assert result["sent"] == {"enabled_modes": ["video", "music", "meme"], "screenshot": False, "window_title": None}
        assert seen[0]["origin"] == page.main_url and seen[0]["csrf"] == "token-1"

        page.vision_enabled = True
        page.set_screen(JPEG)
        result = await page.proactive_chat(enabled_modes=["video", "music", "meme"], base_interval_seconds=15.0, now=1000.0)
        body = seen[1]["body"]
        # Screen modes first, as the page builds the list; the picture as a JPEG data URL.
        assert body["enabled_modes"] == ["vision", "window", "video", "music", "meme"]
        assert body["screenshot_data"] == jpeg_data_url(JPEG) and body["screenshot_allow_desktop_fallback"] is True
        assert body["window_title"] == "Stardew Valley" and body["base_interval_seconds"] == 15.0
        assert body["lanlan_name"] == CHARACTER and body["is_playing_music"] is False
        assert result["sent"]["screenshot"] is True and result["sent"]["window_title"] == "Stardew Valley"

        # The page looks at the screen at most every ten seconds of its own clock.
        await page.proactive_chat(enabled_modes=["video"], base_interval_seconds=15.0, now=1005.0)
        assert seen[2]["body"]["enabled_modes"] == ["video"] and "screenshot_data" not in seen[2]["body"]
        await page.proactive_chat(enabled_modes=["video"], base_interval_seconds=15.0, now=1010.0)
        assert seen[3]["body"]["enabled_modes"] == ["vision", "window", "video"]

        # No window title to read: that mode alone is dropped. No picture: likewise.
        title.update(success=False)
        await page.proactive_chat(enabled_modes=["video"], base_interval_seconds=15.0, now=1100.0)
        assert seen[4]["body"]["enabled_modes"] == ["vision", "video"] and "window_title" not in seen[4]["body"]
        title.update(success=True)
        page.set_screen(None)
        await page.proactive_chat(enabled_modes=["video"], base_interval_seconds=15.0, now=1200.0)
        assert seen[5]["body"]["enabled_modes"] == ["window", "video"] and "screenshot_data" not in seen[5]["body"]

        # Chat about the screen turned off in the settings: the page does not look, access or not.
        page.set_screen(JPEG)
        result = await page.proactive_chat(enabled_modes=["video"], base_interval_seconds=15.0, now=1300.0,
                                           vision_chat_enabled=False)
        assert seen[6]["body"]["enabled_modes"] == ["video"]
        assert "screenshot_data" not in seen[6]["body"] and "window_title" not in seen[6]["body"]
        assert result["sent"]["screenshot"] is False

        # The screen was all it had to talk about, and neither a picture nor a title came: the page sends nothing,
        # invitations or not. So when it looked too short a while ago.
        page.set_screen(None)
        title.update(success=False)
        result = await page.proactive_chat(enabled_modes=[], base_interval_seconds=15.0, now=1400.0)
        assert result["skipped"] == "no_mode_left" and result["status"] is None and len(seen) == 7
        title.update(success=True)
        await page.proactive_chat(enabled_modes=[], base_interval_seconds=15.0, now=1500.0)
        assert seen[7]["body"]["enabled_modes"] == ["window"]
        result = await page.proactive_chat(enabled_modes=[], base_interval_seconds=15.0, now=1505.0)
        assert result["skipped"] == "no_mode_left" and len(seen) == 8
        # Not allowed to look: the invitations alone still make a request.
        page.vision_enabled = False
        await page.proactive_chat(enabled_modes=[], base_interval_seconds=15.0, now=1600.0)
        assert seen[8]["body"]["enabled_modes"] == []
    finally:
        await page._http.aclose()


async def test_a_proactive_request_looks_at_the_screen_only_as_often_as_the_settings_say():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/get_window_title":
            return httpx.Response(200, json={"success": True, "window_title": "Stardew Valley"})
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"success": True, "action": "chat", "reason_code": "CHAT_DELIVERED"})

    page = _page_with_http(handler)
    page.vision_enabled = True
    page.set_screen(JPEG)
    try:
        # A page that has not looked yet looks, however early its clock and however long the interval.
        await page.proactive_chat(enabled_modes=["video"], base_interval_seconds=15.0, now=1000.0,
                                  vision_interval_seconds=3600.0)
        assert seen[0]["enabled_modes"] == ["vision", "window", "video"]
        # A minute on: past the default ten seconds, not past the hour the settings ask for.
        await page.proactive_chat(enabled_modes=["video"], base_interval_seconds=15.0, now=1060.0,
                                  vision_interval_seconds=3600.0)
        assert seen[1]["enabled_modes"] == ["video"] and "screenshot_data" not in seen[1]
        await page.proactive_chat(enabled_modes=["video"], base_interval_seconds=15.0, now=4600.0,
                                  vision_interval_seconds=3600.0)
        assert seen[2]["enabled_modes"] == ["vision", "window", "video"]
    finally:
        await page._http.aclose()


async def test_a_proactive_request_that_cannot_be_sent_is_an_answer_not_an_exception():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("the stack is gone")

    page = _page_with_http(handler)
    try:
        result = await page.proactive_chat(enabled_modes=["video"], base_interval_seconds=15.0)
        assert result["status"] is None and "ConnectError" in result["error"] and result["sent"]["enabled_modes"] == ["video"]
        assert await page.window_title() is None
    finally:
        await page._http.aclose()
