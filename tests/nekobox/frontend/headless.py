"""A headless frontend: what the browser page does to the main server, without a browser.

Drives the real main server over the same two channels the page uses:

- the websocket ``/ws/<character>``: ``start_session`` (text), ``stream_data``
  per message and per attached picture, ``greeting_check`` after connecting,
  ``proactive_vision_consent``, ``screenshot_response`` when the server asks
  for the screen, ``ping``, ``end_session``;
- HTTP: ``/api/config/page_config`` on load, ``/api/emotion/analysis`` after
  each reply, ``/api/get_window_title`` and ``/api/proactive_chat`` when the
  proactive timer fires.

What it mirrors from ``static/app``:

- ``start_session`` is sent on the user's first message, not on page load, and
  only while the page believes no text session is active (every
  ``start_session`` retires the current session on the server).
- After the server ends an idle session silently, the page still believes the
  session is active and just sends ``stream_data``; the server reopens it.
- Closing the window sends nothing: the socket just closes, and the server's
  cleanup settles memory.
- A reply is complete at ``{"type": "system", "data": "turn end"}``; a
  ``response_discarded`` drops the text received so far.
- A picture goes out before the text it belongs to, as its own
  ``stream_data`` with ``input_type: "user_image"``, a JPEG data URL and the
  same request id as the text (``static/app/app-buttons.js``).
- With screen access granted the proactive request carries the modes
  ``vision`` and ``window``, a screenshot of at most 1280x720 as a JPEG data
  URL and the active window's title; before it writes its message the server
  asks for a fresh screenshot over the websocket and the page answers
  (``static/app/app-proactive.js``, ``app-websocket.js``).

The page's features (the new-user tour and icebreaker, persona presets,
settings cards, recommendations, songs) live in
:mod:`tests.nekobox.frontend.features`. This module only carries their
requests (:meth:`HeadlessFrontend.call`) and keeps the frames meant for them
apart from the conversation (:meth:`HeadlessFrontend.take_ui_frames`); the
turn end of a spoken icebreaker line is not a reply and is dropped.

There is no screen here: :meth:`HeadlessFrontend.set_screen` is given the
picture that is on the simulated user's screen, from the run's picture
library, and that is what "capturing the screen" returns.

What it does not do: render anything, load a model (the page waits for the
avatar before ``greeting_check``; here it is sent right after connecting),
mask its own window out of a screenshot or report the avatar's position on
it (there is neither), or send the page's bookkeeping actions that have no
effect on a text conversation (``reply_tail_capabilities``, ``visit_bind``,
``capture_bridge_status``).
"""
from __future__ import annotations

import asyncio
import base64
import json
import random
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx
import websockets

START_SESSION_TIMEOUT_SECONDS = 15.0  # the page's own limit (static/app/app-buttons.js)
PING_INTERVAL_SECONDS = 30.0

_TURN_END_MARKERS = ("turn end", "turn abandoned")
#: The turn end the server sends after speaking an icebreaker line (``/api/icebreaker/speak``): no text
#: comes with it, and the page does not take it for a reply.
ICEBREAKER_SPEECH_PREFIX = "icebreaker-tts-"
#: Frames for the page's features rather than for the conversation; kept for
#: :mod:`tests.nekobox.frontend.features` to read (see :meth:`HeadlessFrontend.take_ui_frames`).
UI_FRAME_TYPES = frozenset({"nekopower_question", "conversation_settings_changed", "reload_page"})
#: The only picture format the server takes from the page.
JPEG_DATA_URL_PREFIX = "data:image/jpeg;base64,"
#: The page keeps an attached picture below this size (``PENDING_IMAGE_MAX_JPEG_BYTES``).
MAX_ATTACHED_JPEG_BYTES = 700 * 1024
#: The page looks at the screen for proactive chat at most this often, unless the settings say otherwise
#: (``proactiveVisionInterval``, whose default this is).
MIN_SECONDS_BETWEEN_SCREEN_LOOKS = 10.0


def jpeg_data_url(jpeg: bytes) -> str:
    """A JPEG as the data URL the page would send. Refuses what is not a JPEG."""
    if jpeg[:3] != b"\xff\xd8\xff":
        raise FrontendError("only JPEG pictures can be sent: the server refuses every other format")
    return JPEG_DATA_URL_PREFIX + base64.b64encode(jpeg).decode("ascii")


@dataclass(frozen=True)
class PendingReply:
    """A user message that has been sent and whose reply is still to come."""

    request_id: str
    started: float


class FrontendError(RuntimeError):
    """The main server did not behave the way the page expects."""


class PartlySentError(FrontendError):
    """A message with pictures broke off after some of its pictures had gone out.

    The text never went, so the message was not said. The pictures that did
    go are with the server all the same, under ``request_id``.
    """

    def __init__(self, message: str, *, images_sent: int, request_id: str) -> None:
        super().__init__(message)
        self.images_sent = images_sent
        self.request_id = request_id


@dataclass
class Turn:
    """One assistant turn as the page would have shown it."""

    kind: str  # "reply" | "unsolicited"
    request_id: str | None = None
    turn_id: str | None = None
    text: str = ""
    bubbles: int = 0
    discarded: int = 0
    statuses: list[str] = field(default_factory=list)
    end_marker: str = ""
    real_seconds: float = 0.0
    first_text_real_seconds: float | None = None
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "request_id": self.request_id,
            "turn_id": self.turn_id,
            "text": self.text,
            "bubbles": self.bubbles,
            "discarded": self.discarded,
            "statuses": list(self.statuses),
            "end_marker": self.end_marker,
            "real_seconds": round(self.real_seconds, 3),
            "first_text_real_seconds": (
                None if self.first_text_real_seconds is None else round(self.first_text_real_seconds, 3)
            ),
            "error": self.error,
        }


class HeadlessFrontend:
    """One open "page" of the application for one character."""

    def __init__(self, main_url: str, character_name: str, *, language: str = "zh-CN", rng: random.Random | None = None) -> None:
        self.main_url = main_url.rstrip("/")
        self.character_name = character_name
        self.language = language
        self._rng = rng or random.Random()
        self._http = httpx.AsyncClient(base_url=self.main_url, timeout=httpx.Timeout(30.0), trust_env=False)
        self._ws: Any = None
        self._reader: asyncio.Task | None = None
        self._pinger: asyncio.Task | None = None
        self._csrf_token = ""
        self._request_seq = 0
        # What the page believes; see the module docstring.
        self.text_session_active = False
        self._session_events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._turns: asyncio.Queue[Turn] = asyncio.Queue()
        #: Turns the server pushed on its own that were met while waiting for a reply.
        self._unsolicited: list[Turn] = []
        self._assembling: Turn | None = None
        self._assembling_started = 0.0
        self._pending_statuses: list[str] = []
        self.message_counts: dict[str, int] = {}
        self.status_log: list[dict[str, Any]] = []
        self.closed_by_server = ""
        #: Whether the user lets NEKO look at the screen (the page's setting
        #: ``proactiveVisionEnabled``; on by default for a first start in China).
        self.vision_enabled = False
        #: The picture on the screen right now, as a JPEG data URL; None for none.
        self._screen: str | None = None
        #: When the page last looked at the screen for proactive chat (the caller's clock); None for not yet.
        #: A page loaded anew starts so (``_lastProactiveChatScreenTime``); a socket that reconnects keeps it.
        self.last_screen_look: float | None = None
        #: Answers to the server's screenshot requests: (request id, what was sent).
        self.screenshot_requests: list[dict[str, Any]] = []
        self._background: set[asyncio.Task] = set()
        #: Frames of ``UI_FRAME_TYPES`` not taken yet, in the order they came.
        self._ui_frames: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ page load

    @property
    def connected(self) -> bool:
        return self._ws is not None and self._reader is not None and not self._reader.done()

    @property
    def window_open(self) -> bool:
        """True from a successful :meth:`open` until :meth:`close`, also after the server dropped the socket."""
        return self._ws is not None

    def _origin_headers(self) -> dict[str, str]:
        headers = {"Origin": self.main_url}
        if self._csrf_token:
            headers["X-CSRF-Token"] = self._csrf_token
        return headers

    async def open(self) -> None:
        """Load the page: fetch the page config, then connect the websocket."""
        if self.connected:
            return
        # Whatever goes wrong while loading the page is one failure of this
        # page, to be reported as such: a caller that handles FrontendError must
        # not be passed by a library's own exception type and lose the whole run.
        try:
            response = await self._http.get("/api/config/page_config", params={"lanlan_name": self.character_name})
            response.raise_for_status()
            page_config = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise FrontendError(f"loading the page configuration failed: {type(exc).__name__}: {exc}") from exc
        if not isinstance(page_config, dict):
            raise FrontendError(f"the page configuration is not an object: {str(page_config)[:120]!r}")
        self._csrf_token = str(page_config.get("autostart_csrf_token") or "")
        served_name = page_config.get("lanlan_name")
        if served_name and served_name != self.character_name:
            raise FrontendError(f"main server serves character {served_name!r}, expected {self.character_name!r}")
        ws_url = self.main_url.replace("http://", "ws://", 1) + "/ws/" + quote(self.character_name, safe="")
        try:
            # proxy=None: the websockets library would otherwise take a proxy
            # from the environment (or, on Windows, the system settings), and a
            # proxy cannot reach a port on this machine's loopback. The HTTP
            # client above ignores the environment for the same reason.
            self._ws = await websockets.connect(
                ws_url, max_size=None, open_timeout=20, ping_interval=None, proxy=None
            )
        except (websockets.exceptions.WebSocketException, OSError) as exc:
            # A refused handshake, a rejected status, a timeout (TimeoutError is an OSError).
            raise FrontendError(f"connecting the websocket failed: {type(exc).__name__}: {exc}") from exc
        self.closed_by_server = ""
        self.text_session_active = False
        self._reader = asyncio.create_task(self._read_loop(), name="nekobox-frontend-reader")
        self._pinger = asyncio.create_task(self._ping_loop(), name="nekobox-frontend-ping")
        # The page tells the server where screen access stands once the socket is open.
        await self._send({"action": "proactive_vision_consent", "enabled": bool(self.vision_enabled)})

    async def close(self) -> list[Turn]:
        """Close the window: the socket goes away, nothing is sent first.

        Returns the turns nobody had taken yet and forgets them: finished ones
        that arrived late, and -- with ``error`` set -- one that was still
        streaming when the window closed. Nothing of this page is left behind
        for the next one to find and mistake for its greeting.
        """
        # A socket that is already gone before this close was not closed by this
        # close. Noted now, while that can still be told: once the reader below
        # is cancelled it never gets to report a disconnect it had not handled
        # yet, and after our own close every socket has a close code.
        ended_before_this_close = getattr(self._ws, "close_code", None) is not None
        for task in (self._pinger, self._reader, *self._background):
            if task is not None:
                task.cancel()
        if self._background:
            await asyncio.gather(*self._background, return_exceptions=True)
            self._background.clear()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:  # noqa: BLE001 - closing a socket the server already dropped
                # There is nothing to do about a close that failed: the socket is gone either way.
                pass
        for task in (self._pinger, self._reader):
            if task is not None:
                await asyncio.gather(task, return_exceptions=True)
        # The server's close frame can also arrive in the same breath as this
        # close; the protocol knows whose close frame came first.
        protocol = getattr(self._ws, "protocol", None)
        if not self.closed_by_server and (ended_before_this_close or getattr(protocol, "close_rcvd_then_sent", None)):
            self.closed_by_server = self._close_description() or "closed"
        self._ws = None
        self._reader = None
        self._pinger = None
        self.text_session_active = False
        self._assembling = None
        leftover = self.take_unsolicited()
        self._ui_frames.clear()
        self._pending_statuses = []
        while not self._session_events.empty():
            self._session_events.get_nowait()
        return leftover

    async def aclose(self) -> list[Turn]:
        """Close the window if it is still open, and the HTTP client. Returns what :meth:`close` returned."""
        try:
            return await self.close()
        finally:
            await self._http.aclose()

    # ----------------------------------------------------------------- websocket

    async def _send(self, payload: dict[str, Any]) -> None:
        if self._ws is None:
            raise FrontendError("the page is not open")
        try:
            await self._ws.send(json.dumps(payload, ensure_ascii=False))
        except (websockets.exceptions.WebSocketException, OSError) as exc:
            # Most often ConnectionClosed: the server dropped the socket and
            # this is the first send since. One failed exchange, not a crash.
            raise FrontendError(f"sending on the websocket failed: {type(exc).__name__}: {exc}") from exc

    async def _ping_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(PING_INTERVAL_SECONDS)
                await self._send({"action": "ping"})
        except (asyncio.CancelledError, FrontendError):
            return

    async def _read_loop(self) -> None:
        try:
            async for raw in self._ws:
                if isinstance(raw, (bytes, bytearray)):
                    self.message_counts["<binary>"] = self.message_counts.get("<binary>", 0) + 1
                    continue
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    self._on_message(message)
        except websockets.ConnectionClosed:
            # An abnormal end: no close frame (1006) or an error code.
            self.closed_by_server = self._close_description() or "1006"
        except asyncio.CancelledError:
            raise  # this page is closing the window itself
        except OSError as exc:
            self.closed_by_server = f"error {type(exc).__name__}"
        else:
            # An ordinary close from the server (1000, 1001) raises nothing: the
            # iteration just ends. It is the server's doing all the same.
            self.closed_by_server = self._close_description() or "closed"
        finally:
            if self._assembling is not None:
                self._finish_turn("connection closed", error="connection closed mid-turn")

    def _close_description(self) -> str:
        """The socket's close code and reason, as ``"1000 bye"``; empty while it is open."""
        code = getattr(self._ws, "close_code", None)
        if code is None:
            return ""
        return f"{code} {getattr(self._ws, 'close_reason', '') or ''}".strip()

    def _on_message(self, message: dict[str, Any]) -> None:
        kind = str(message.get("type"))
        self.message_counts[kind] = self.message_counts.get(kind, 0) + 1
        if kind == "gemini_response":
            turn = self._assembling
            if turn is None:
                turn = Turn(kind="unsolicited")
                self._assembling = turn
                self._assembling_started = time.perf_counter()
                turn.statuses.extend(self._pending_statuses)
                self._pending_statuses = []
            if message.get("request_id") and not turn.request_id:
                turn.request_id = str(message["request_id"])
                turn.kind = "reply"
            if message.get("turn_id") and not turn.turn_id:
                turn.turn_id = str(message["turn_id"])
            text = message.get("text")
            if isinstance(text, str) and text:
                if message.get("isNewMessage"):
                    turn.bubbles += 1
                    if turn.text:
                        turn.text += "\n"
                if turn.first_text_real_seconds is None:
                    turn.first_text_real_seconds = time.perf_counter() - self._assembling_started
                turn.text += text
        elif kind == "response_discarded":
            if self._assembling is not None:
                self._assembling.text = ""
                self._assembling.bubbles = 0
                self._assembling.discarded += 1
        elif kind in UI_FRAME_TYPES:
            self._ui_frames.append(message)
        elif kind == "system":
            data = str(message.get("data") or "")
            if data.startswith(_TURN_END_MARKERS):
                if str(message.get("request_id") or "").startswith(ICEBREAKER_SPEECH_PREFIX):
                    # The end of a spoken icebreaker line: its text was the page's own, not a reply.
                    # Dropped also while a reply is coming in: it is not that reply's end.
                    self.message_counts["icebreaker_speech_end"] = self.message_counts.get("icebreaker_speech_end", 0) + 1
                    return
                if self._assembling is None:
                    # A turn end with no text: an error path or a cooldown.
                    self._assembling = Turn(kind="unsolicited")
                    self._assembling_started = time.perf_counter()
                    self._assembling.statuses.extend(self._pending_statuses)
                    self._pending_statuses = []
                if message.get("request_id") and not self._assembling.request_id:
                    self._assembling.request_id = str(message["request_id"])
                    self._assembling.kind = "reply"
                self._finish_turn(data)
        elif kind == "status":
            code = self._status_code(message)
            self.status_log.append({"code": code, "at_real": time.time()})
            if code in ("CHARACTER_LEFT", "CHARACTER_SWITCHING_TERMINAL"):
                self.text_session_active = False
            if self._assembling is not None:
                self._assembling.statuses.append(code)
            else:
                self._pending_statuses.append(code)
        elif kind == "request_screenshot":
            # The server wants a fresh look at the screen before it writes its
            # proactive message. Answered on its own task: this is the reader.
            task = asyncio.get_running_loop().create_task(self._answer_screenshot_request(message))
            self._background.add(task)
            task.add_done_callback(self._background.discard)
        elif kind in ("session_preparing", "session_started", "session_failed", "session_ended_by_server"):
            if kind == "session_started":
                self.text_session_active = True
            elif kind in ("session_failed", "session_ended_by_server"):
                self.text_session_active = False
            self._session_events.put_nowait(message)

    @staticmethod
    def _status_code(message: dict[str, Any]) -> str:
        raw = message.get("message")
        if isinstance(raw, str):
            try:
                inner = json.loads(raw)
            except ValueError:
                return raw[:80]
            if isinstance(inner, dict) and inner.get("code"):
                return str(inner["code"])
        return "UNKNOWN"

    def _finish_turn(self, marker: str, *, error: str = "") -> None:
        turn = self._assembling
        if turn is None:
            return
        self._assembling = None
        turn.end_marker = marker
        turn.error = error
        turn.real_seconds = time.perf_counter() - self._assembling_started
        self._turns.put_nowait(turn)

    def _next_request_id(self, prefix: str = "req") -> str:
        # Same shape as the page's ids: req-<milliseconds>-<six base36 characters>.
        self._request_seq += 1
        suffix = "".join(self._rng.choice("0123456789abcdefghijklmnopqrstuvwxyz") for _ in range(6))
        return f"{prefix}-{int(time.time() * 1000)}-{suffix}"

    # ------------------------------------------------------------------- actions

    async def greeting_check(self, *, is_switch: bool = False) -> None:
        """What the page sends once the socket is open and the avatar has loaded."""
        await self._send(
            {"action": "greeting_check", "is_switch": is_switch, "render_language": self.language, "reason": "ws-open"}
        )

    async def _ensure_text_session(self) -> None:
        if self.text_session_active:
            return
        request_id = self._next_request_id("session")
        while not self._session_events.empty():
            self._session_events.get_nowait()
        await self._send(
            {"action": "start_session", "input_type": "text", "new_session": False, "request_id": request_id}
        )
        deadline = time.perf_counter() + START_SESSION_TIMEOUT_SECONDS
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                # The page gives up and tells the server to drop the half-started session.
                await self._send({"action": "end_session"})
                raise FrontendError("start_session got no answer in 15 seconds")
            try:
                event = await asyncio.wait_for(self._session_events.get(), timeout=remaining)
            except asyncio.TimeoutError:
                continue
            kind = event.get("type")
            if kind == "session_started":
                return
            if kind == "session_failed":
                raise FrontendError(f"session_failed (statuses so far: {self._pending_statuses[-3:]})")

    async def send_text(self, text: str, *, timeout: float = 240.0) -> Turn:
        """Send one user message and wait for the reply to it."""
        return await self.wait_reply(await self.begin_text(text), timeout=timeout)

    async def begin_text(self, text: str, *, images: list[bytes] | None = None) -> PendingReply:
        """Send one user message, without waiting for the reply.

        ``images`` are JPEG pictures attached to the message. They go first,
        each as its own frame, then the text, all under one request id: the
        order and shape of the page. Once this returns the message is with
        the server: it is part of the conversation whatever becomes of the
        answer. Raises :class:`FrontendError` when it could not be sent, and
        :class:`PartlySentError` when pictures had gone out before it broke off.
        """
        if not self.connected:
            raise FrontendError("the page is not open")
        attachments = []
        for jpeg in images or []:
            if len(jpeg) > MAX_ATTACHED_JPEG_BYTES:
                raise FrontendError(
                    f"a picture of {len(jpeg)} bytes is larger than the page would send ({MAX_ATTACHED_JPEG_BYTES})"
                )
            attachments.append(jpeg_data_url(jpeg))
        await self._ensure_text_session()
        request_id = self._next_request_id()
        started = time.perf_counter()
        images_sent = 0
        try:
            for data_url in attachments:
                await self._send(
                    {"action": "stream_data", "data": data_url, "input_type": "user_image", "request_id": request_id}
                )
                images_sent += 1
            await self._send({"action": "stream_data", "data": text, "input_type": "text", "request_id": request_id})
        except FrontendError as exc:
            if images_sent:
                # Not the same as "nothing went out", and the caller has to be able to tell.
                raise PartlySentError(str(exc), images_sent=images_sent, request_id=request_id) from exc
            raise
        return PendingReply(request_id=request_id, started=started)

    async def wait_reply(self, pending: PendingReply, *, timeout: float = 240.0) -> Turn:
        """Wait for the reply to a message sent with :meth:`begin_text`."""
        request_id, started = pending.request_id, pending.started
        deadline = started + timeout
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return Turn(kind="reply", request_id=request_id, error="timeout", real_seconds=timeout)
            if not self.connected and self._turns.empty():
                return Turn(
                    kind="reply",
                    request_id=request_id,
                    error=f"connection closed by server ({self.closed_by_server})",
                    real_seconds=time.perf_counter() - started,
                )
            try:
                turn = await asyncio.wait_for(self._turns.get(), timeout=min(remaining, 1.0))
            except asyncio.TimeoutError:
                continue
            if turn.request_id == request_id:
                turn.real_seconds = time.perf_counter() - started
                return turn
            if turn.request_id is None and not turn.text and turn.statuses:
                # The server ended the turn without a reply (memory cooldown, an upstream error).
                turn.kind = "reply"
                turn.request_id = request_id
                turn.error = turn.error or ("no reply: " + ",".join(turn.statuses))
                turn.real_seconds = time.perf_counter() - started
                return turn
            # Not the answer to this message: a proactive message or greeting
            # that finished while waiting (no request id), or the late answer to
            # an earlier message that timed out (its own request id, which it
            # keeps so the caller can tell the two apart).
            self._unsolicited.append(turn)

    def take_unsolicited(self) -> list[Turn]:
        """Turns nobody was waiting for since the last call.

        Mostly what the server pushed on its own (greeting, proactive chat);
        those have no ``request_id``. A turn that has one is the late answer to
        a message whose wait had already timed out.
        """
        turns = list(self._unsolicited)
        self._unsolicited.clear()
        while not self._turns.empty():
            turns.append(self._turns.get_nowait())
        return turns

    def take_ui_frames(self) -> list[dict[str, Any]]:
        """Frames for the page's features (``UI_FRAME_TYPES``) since the last call, in order. Closing forgets them."""
        frames, self._ui_frames = self._ui_frames, []
        return frames

    @property
    def turn_in_progress(self) -> bool:
        return self._assembling is not None

    async def end_session(self) -> None:
        """Explicitly end the session (the page does this on a failed start and on a few buttons)."""
        await self._send({"action": "end_session"})
        self.text_session_active = False

    # ---------------------------------------------------------------------- HTTP

    async def call(
        self, method: str, path: str, *, json_body: Any = None, params: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> tuple[int | None, Any]:
        """One request of the page's features: (status, body), never an exception.

        Sent with the page's origin and token. A refusal for a stale token
        (403 ``csrf_validation_failed``) makes the page read the token again
        and send once more, as its features do. ``status`` is None when the
        request did not get through; the body is then ``{"error": ...}``.
        """
        for attempt in (1, 2):
            try:
                response = await self._http.request(
                    method, path, json=json_body, params=params, headers=self._origin_headers(),
                    timeout=httpx.Timeout(timeout),
                )
            except httpx.HTTPError as exc:
                return None, {"error": f"{type(exc).__name__}: {exc}"}
            body = _json_or_text(response)
            stale_token = (
                response.status_code == 403 and isinstance(body, dict)
                and "csrf_validation_failed" in (str(body.get("error_code")), str(body.get("reason")))
            )
            if attempt == 1 and stale_token and await self._read_token_again():
                continue
            return response.status_code, body
        raise AssertionError("unreachable")

    async def _read_token_again(self) -> bool:
        try:
            response = await self._http.get("/api/config/page_config", params={"lanlan_name": self.character_name})
            data = response.json()
        except (httpx.HTTPError, ValueError):
            return False
        token = str(data.get("autostart_csrf_token") or "") if isinstance(data, dict) else ""
        if not token:
            return False
        self._csrf_token = token
        return True

    async def analyze_emotion(self, text: str) -> dict[str, Any]:
        """The call the page makes after every reply to pick the avatar's expression."""
        try:
            response = await self._http.post(
                "/api/emotion/analysis",
                json={"text": text, "lanlan_name": self.character_name},
                headers=self._origin_headers(),
            )
            return {"status": response.status_code, "body": _json_or_text(response)}
        except httpx.HTTPError as exc:
            return {"status": None, "error": f"{type(exc).__name__}: {exc}"}

    # -------------------------------------------------------------------- screen

    def set_screen(self, jpeg: bytes | None) -> None:
        """What is on the simulated user's screen from now on: a JPEG, or None for nothing to show."""
        self._screen = jpeg_data_url(jpeg) if jpeg else None

    @property
    def screen_shown(self) -> bool:
        return self._screen is not None

    async def _answer_screenshot_request(self, message: dict[str, Any]) -> None:
        """The page's answer to ``request_screenshot``: the screen, a refusal, or silence."""
        request_id = message.get("request_id")
        reply: dict[str, Any] | None
        if not self.vision_enabled:
            reply = {"action": "screenshot_response", "data": "", "declined": True}
        elif self._screen is None:
            # The page stays silent when it cannot capture; the server times out.
            reply = None
        else:
            reply = {"action": "screenshot_response", "data": self._screen}
        if reply is not None and isinstance(request_id, str) and request_id:
            reply["request_id"] = request_id
        self.screenshot_requests.append(
            {
                "request_id": request_id,
                "answered": "declined" if reply and reply.get("declined") else "picture" if reply else "nothing",
                "at_real": time.time(),
            }
        )
        if reply is None:
            return
        try:
            await self._send(reply)
        except FrontendError:
            # The socket went away while the server was waiting; its own timeout handles that.
            return

    async def window_title(self) -> str | None:
        """What the page gets from ``/api/get_window_title``; None when there is none."""
        try:
            response = await self._http.get("/api/get_window_title", headers=self._origin_headers())
            data = response.json()
        except (httpx.HTTPError, ValueError):
            return None
        if isinstance(data, dict) and data.get("success") and data.get("window_title"):
            return str(data["window_title"])
        return None

    async def proactive_chat(
        self, *, enabled_modes: list[str], base_interval_seconds: float, now: float | None = None,
        is_music_occupied: bool = False, mini_game_invite_enabled: bool = True, theater_invite_enabled: bool = True,
        vision_chat_enabled: bool = True, vision_interval_seconds: float = MIN_SECONDS_BETWEEN_SCREEN_LOOKS,
    ) -> dict[str, Any]:
        """One firing of the page's proactive-chat timer. The message itself arrives on the websocket.

        With screen access granted and ``vision_chat_enabled`` (the settings'
        switch for chat about the screen) the modes ``vision`` and ``window`` are
        added in front, as on the page, and dropped again one by one when
        there is no picture to capture or no window title to read, or when
        the last look at the screen was less than ``vision_interval_seconds``
        ago (the settings' ``proactiveVisionInterval``). When they
        were added and no mode is left once they dropped out, the page sends
        nothing, whatever the invitation switches say: the answer then has
        ``skipped`` and no status. ``now`` is the caller's clock in seconds
        (the simulated one, in a run); without it the machine's clock is
        used. ``is_music_occupied`` and the switches are what the page's
        features say (see :mod:`tests.nekobox.frontend.features`); nothing
        plays here, ever.
        """
        modes = list(enabled_modes)
        screenshot: str | None = None
        title: str | None = None
        moment = time.time() if now is None else float(now)
        looked_long_enough_ago = self.last_screen_look is None or moment - self.last_screen_look >= vision_interval_seconds
        if self.vision_enabled and vision_chat_enabled and looked_long_enough_ago:
            screenshot = self._screen
            title = await self.window_title()
            if screenshot is not None or title:
                self.last_screen_look = moment
        modes = (["vision"] if screenshot else []) + (["window"] if title else []) + [
            mode for mode in modes if mode not in ("vision", "window")
        ]
        sent = {"enabled_modes": modes, "screenshot": bool(screenshot), "window_title": title}
        if self.vision_enabled and vision_chat_enabled and not modes:
            return {"status": None, "skipped": "no_mode_left", "body": {}, "sent": sent}
        body: dict[str, Any] = {
            "lanlan_name": self.character_name,
            "enabled_modes": modes,
            "is_playing_music": False,
            "is_music_occupied": bool(is_music_occupied),
            "current_track": None,
            "music_cooldown": False,
            "theater_invite_enabled": bool(theater_invite_enabled),
            "mini_game_invite_enabled": bool(mini_game_invite_enabled),
            "base_interval_seconds": base_interval_seconds,
            "i18n_language": self.language,
            "render_language": self.language,
        }
        if screenshot:
            body["screenshot_data"] = screenshot
            body["screenshot_allow_desktop_fallback"] = True
        if title:
            body["window_title"] = title
        try:
            response = await self._http.post(
                "/api/proactive_chat", json=body, headers=self._origin_headers(), timeout=httpx.Timeout(120.0)
            )
            return {"status": response.status_code, "body": _json_or_text(response), "sent": sent}
        except httpx.HTTPError as exc:
            return {"status": None, "error": f"{type(exc).__name__}: {exc}", "sent": sent}

    async def token_usage(self, days: int = 30) -> dict[str, Any]:
        response = await self._http.get("/api/token-usage", params={"days": days})
        response.raise_for_status()
        return response.json()


def _json_or_text(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return response.text[:500]


__all__ = [
    "FrontendError",
    "HeadlessFrontend",
    "JPEG_DATA_URL_PREFIX",
    "MAX_ATTACHED_JPEG_BYTES",
    "PartlySentError",
    "PendingReply",
    "Turn",
    "jpeg_data_url",
]
