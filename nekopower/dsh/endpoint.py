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

"""A driver's listener on the loopback address, for its processes: those of dsh, or of a kind driven over ACP.

One listener, three services:

* ``/model/v1/chat/completions`` - the model endpoint dsh is configured
  with (``forward.py``). Guarded by a token per dsh process, which that
  process is given in its environment as the "key" of its provider and
  which stops working when the process is gone. ``/model/v1/messages`` is the
  same for a program that speaks Anthropic's Messages.
* ``/tools/mcp`` - the host's own tools as an MCP service
  (``host_tools.py``). Guarded by a token per session, which says whose
  call it is and stops working when the session is closed.
* ``/internal/plugins`` - what ``neko-dsh-plugin`` asks the host to do with
  dsh's plugins (``plugin_command.py``). Guarded by a pass per dsh process,
  which every command that process runs finds in its environment. So it is
  good for nothing else, and what may add a plugin is done only for a
  command line the user was shown and allowed (``plugins.py``).

It listens on the loopback address only, on a port the system chooses, and
is started by the first session that needs it, never at startup. Every
request has to carry a token; the tokens are made here, kept in memory and
written to no file. A request that carries an ``Origin`` header is refused
whatever else it carries: a page in a browser cannot make a cross-site
request without one, and dsh sends none.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import secrets
from collections.abc import Awaitable, Callable
from typing import Any

from nekopower.dsh.forward import CHAT, MESSAGES, ModelForwarder, respond_json
from nekopower.dsh.host_tools import HostTools
from nekopower.dsh.plugin_command import parse_request, render_answer
from nekopower.dsh.profile import PLUGINS_PASS_VARIABLE, PLUGINS_URL_VARIABLE

logger = logging.getLogger(__name__)

MODEL_PREFIX = "/model/v1"
MODEL_PATH = f"{MODEL_PREFIX}/chat/completions"
MESSAGES_PATH = f"{MODEL_PREFIX}/messages"
DEVICE_PATH = f"{MODEL_PREFIX}/device-tools"
TOOLS_PATH = "/tools/mcp"
OUTPUT_PATH = "/internal/retained-output"
PLUGINS_PATH = "/internal/plugins"
_START_TIMEOUT_SECONDS = 10.0

Send = Callable[[dict[str, Any]], Awaitable[None]]
Receive = Callable[[], Awaitable[dict[str, Any]]]
DeviceView = Callable[
    [str, str, int, bool, bool, tuple[str, ...], bool, tuple[str, ...] | None],
    Awaitable[list[str] | None],
]


# Carries out what ``neko-dsh-plugin`` was called with, given the directory it ran in and its arguments;
# returns its exit code and what it prints (``plugins.DshPlugins.serve_command``).
PluginCommand = Callable[[str, list[str]], Awaitable[tuple[int, str]]]


def _device_groups(value: Any) -> tuple[str, ...]:
    from config.nekopower_settings import BUILTIN_GROUPS

    if not isinstance(value, list) or len(value) > len(BUILTIN_GROUPS) or any(g not in BUILTIN_GROUPS for g in value):
        raise ValueError("invalid device groups")
    return tuple(value)


def _bearer(headers: dict[str, str]) -> str | None:
    authorization = headers.get("authorization", "")
    return authorization[7:].strip() if authorization.lower().startswith("bearer ") else None


async def _read_body(receive: Receive) -> bytes | None:
    """Read a request body; None when the client went away first."""
    chunks: list[bytes] = []
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return None
        chunks.append(message.get("body", b""))
        if not message.get("more_body"):
            return b"".join(chunks)


async def _wait_disconnect(receive: Receive) -> None:
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return


class LocalEndpoint:
    """Serves the model endpoint and the host's tools to the driver's dsh processes."""

    def __init__(
        self, *, forwarder: ModelForwarder | None, tools: HostTools,
        device_view: DeviceView | None = None, retained_output=None, plugin_command: PluginCommand | None = None,
    ) -> None:
        self._retained_output = retained_output
        self._plugin_command = plugin_command
        self._forwarder = forwarder
        self._tools = tools
        self._device_view = device_view
        # The "keys" the dsh processes send with their model requests.
        self._process_tokens: set[str] = set()
        # What the commands of each of those processes show to change dsh's plugins: pass -> token of the process.
        self._plugin_passes: dict[str, str] = {}
        self._session_tokens: dict[str, str] = {}
        self._by_session: dict[str, str] = {}
        self._port: int | None = None
        self._server: Any = None
        self._serve_task: asyncio.Task[Any] | None = None
        self._start_lock = asyncio.Lock()

    # -- tokens -----------------------------------------------------------

    def issue_process_token(self) -> str:
        """Return a new token for the model requests of one dsh process."""
        token = secrets.token_urlsafe(32)
        self._process_tokens.add(token)
        return token

    def revoke_process_token(self, token: str) -> None:
        self._process_tokens.discard(token)
        self._plugin_passes = {known: process for known, process in self._plugin_passes.items() if process != token}

    def plugin_variables(self, token: str) -> dict[str, str]:
        """Return what the commands of a dsh process find the host by, for ``neko-dsh-plugin``; nothing when it is not served."""
        if self._plugin_command is None or self._port is None:
            return {}
        given = secrets.token_urlsafe(32)
        self._plugin_passes[given] = token
        return {
            PLUGINS_URL_VARIABLE: f"http://127.0.0.1:{self._port}{PLUGINS_PATH}",
            PLUGINS_PASS_VARIABLE: given,
        }

    def _has_plugin_pass(self, offered: str | None) -> bool:
        given = (offered or "").encode("utf-8")
        return any(hmac.compare_digest(given, known.encode("utf-8")) for known in self._plugin_passes)

    def _process_of(self, token: str | None) -> str | None:
        """Return the process whose token this is (the token as it was issued), or None."""
        if token is None:
            return None
        offered = token.encode("utf-8")
        for known in self._process_tokens:
            if hmac.compare_digest(offered, known.encode("utf-8")):
                return known
        return None

    def _session_of(self, token: str | None) -> str | None:
        """Return the session a token is for, compared the way a process's token is."""
        if token is None:
            return None
        offered = token.encode("utf-8")
        for known, session_id in self._session_tokens.items():
            if hmac.compare_digest(offered, known.encode("utf-8")):
                return session_id
        return None

    def issue(self, session_id: str) -> str:
        """Return a new token for a session's calls of the host's tools; an older one stops working."""
        self.revoke(session_id)
        token = secrets.token_urlsafe(32)
        self._session_tokens[token] = session_id
        self._by_session[session_id] = token
        return token

    def revoke(self, session_id: str) -> None:
        token = self._by_session.pop(session_id, None)
        if token is not None:
            self._session_tokens.pop(token, None)

    # -- listener ---------------------------------------------------------

    @property
    def port(self) -> int | None:
        return self._port

    @property
    def model_url(self) -> str:
        """Return the base address dsh's provider is configured with."""
        if self._port is None:
            raise RuntimeError("the endpoint is not listening")
        return f"http://127.0.0.1:{self._port}{MODEL_PREFIX}"

    @property
    def tools_url(self) -> str:
        if self._port is None:
            raise RuntimeError("the endpoint is not listening")
        return f"http://127.0.0.1:{self._port}{TOOLS_PATH}"

    async def start(self) -> None:
        """Start listening if not yet."""
        async with self._start_lock:
            if self._port is not None:
                return
            import uvicorn

            config = uvicorn.Config(
                self._asgi,
                host="127.0.0.1",
                port=0,
                log_config=None,
                access_log=False,
                lifespan="off",
                interface="asgi3",
                proxy_headers=False,
            )
            server = uvicorn.Server(config)

            @contextlib.contextmanager
            def no_signals() -> Any:
                yield

            # The process's signal handlers belong to the servers that own the process.
            server.capture_signals = no_signals  # type: ignore[method-assign]
            task = asyncio.ensure_future(server.serve())
            loop = asyncio.get_running_loop()
            deadline = loop.time() + _START_TIMEOUT_SECONDS
            try:
                while not server.started:
                    if task.done():
                        raise RuntimeError(f"the dsh endpoint could not start: {task.exception()}")
                    if loop.time() > deadline:
                        raise RuntimeError("the dsh endpoint did not start in time")
                    await asyncio.sleep(0.01)
                sockets = [sock for listener in server.servers for sock in listener.sockets]
                if not sockets:
                    raise RuntimeError("the dsh endpoint listens nowhere")
                port = int(sockets[0].getsockname()[1])
            except BaseException:
                await _close_listener(server, task)
                raise
            self._port = port
            self._server = server
            self._serve_task = task

    async def stop(self) -> None:
        """Stop listening and drop every token."""
        self._process_tokens.clear()
        self._plugin_passes.clear()
        self._session_tokens.clear()
        self._by_session.clear()
        server, self._server = self._server, None
        task, self._serve_task = self._serve_task, None
        self._port = None
        await _close_listener(server, task)

    # -- HTTP -------------------------------------------------------------

    async def _asgi(self, scope: dict[str, Any], receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        headers = {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope.get("headers", [])}
        path = scope.get("path")
        if path not in (MODEL_PATH, MESSAGES_PATH, TOOLS_PATH, DEVICE_PATH, OUTPUT_PATH, PLUGINS_PATH):
            await respond_json(send, 404, {"error": "not found"})
            return
        if scope.get("method") != "POST":
            await send(
                {
                    "type": "http.response.start",
                    "status": 405,
                    "headers": [(b"allow", b"POST"), (b"content-length", b"0")],
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return
        if "origin" in headers:
            # Sent by a page in a browser, from wherever; never by dsh.
            await respond_json(send, 403, {"error": "requests with an Origin are not served"})
            return
        token = _bearer(headers)
        if path == PLUGINS_PATH:
            await self._serve_plugins(token, receive, send)
            return
        if path == OUTPUT_PATH:
            if self._retained_output is None:
                await respond_json(send, 404, {"error": "not found"})
                return
            process = self._process_of(token)
            if process is None:
                await respond_json(send, 401, {"error": "unknown process"})
                return
            body = await _read_body(receive)
            if body is None:
                return
            try:
                request = json.loads(body)
                if not isinstance(request, dict) or self._process_of(token) != process:
                    raise ValueError()
                work = asyncio.create_task(self._retained_output(process, request))
                gone = asyncio.create_task(_wait_disconnect(receive))
                try:
                    await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
                    if gone.done():
                        return
                    result = work.result()
                finally:
                    gone.cancel()
                    # A save may already be writing through a worker thread.
                    # Let it finish under the private store's lock.
                    if not work.done() and request.get("action") != "save":
                        work.cancel()
                    await asyncio.gather(work, gone, return_exceptions=True)
            except (ValueError, OSError, KeyError):
                await respond_json(send, 403, {"error": "output unavailable"})
                return
            await respond_json(send, 200, result)
            return
        if path in (MODEL_PATH, MESSAGES_PATH, DEVICE_PATH):
            # (A program that speaks Messages may show it the way that has.)
            process = self._process_of(token or (headers.get("x-api-key") if path == MESSAGES_PATH else None))
            if process is None:
                await respond_json(send, 401, {"error": {"message": "unknown or missing token", "type": "invalid_api_key"}})
                return
            body = await _read_body(receive)
            if body is not None and path == DEVICE_PATH:
                try:
                    payload = json.loads(body)
                    session, epoch, refresh = payload["session"], payload["epoch"], payload["refresh"]
                    idle_cycle = payload.get("idleCycle", False)
                    shown = _device_groups(payload.get("shown", []))
                    same_turn = payload.get("sameTurn", False)
                    registered = _device_groups(payload["registered"]) if "registered" in payload else None
                    if (not isinstance(session, str) or type(epoch) is not int or epoch < 1 or
                            type(refresh) is not bool or type(idle_cycle) is not bool or type(same_turn) is not bool):
                        raise ValueError("invalid device view request")
                except (KeyError, TypeError, ValueError):
                    await respond_json(send, 400, {"error": "invalid device view request"})
                    return
                from nekopower.runtime.tools.gateway import GatewayError

                try:
                    view = None
                    if self._device_view:
                        view = await self._device_view(process, session, epoch, refresh, idle_cycle, shown, same_turn, registered)
                except GatewayError:
                    await respond_json(send, 503, {"error": "device view unavailable"})
                    return
                await respond_json(send, 200, view)
            elif body is not None:
                if self._forwarder is None:
                    # Nobody here is given a model endpoint.
                    await respond_json(send, 404, {"error": "not found"})
                    return
                # A model name stands for a session of the process that asks, and of no other.
                await self._forwarder.serve(
                    process, body, receive, send, interface=MESSAGES if path == MESSAGES_PATH else CHAT, asked=headers,
                )
            return
        session_id = self._session_of(token)
        if session_id is None:
            await respond_json(send, 401, {"error": "unknown or missing token"})
            return
        body = await _read_body(receive)
        if body is None:
            return
        if self._session_of(token) != session_id:
            # Revoked while the body came in: the session was closed, and one
            # of the same id may have its tools now.
            await respond_json(send, 401, {"error": "unknown or missing token"})
            return
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            await respond_json(send, 400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            return
        # What the session is offered as of the look at the token, nothing
        # awaited in between: a session closed and opened again under the
        # same id before the call is carried out is not this one.
        work = asyncio.ensure_future(self._tools.handle(session_id, payload, offer=self._tools.offer(session_id)))
        gone = asyncio.ensure_future(_wait_disconnect(receive))
        try:
            await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                # dsh gave this call up: its turn was stopped, or the call took
                # longer than dsh waits. The work is stopped with it.
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)
                return
            try:
                answer = work.result()
            except asyncio.CancelledError:
                return
            if answer is None:
                await send({"type": "http.response.start", "status": 202, "headers": [(b"content-length", b"0")]})
                await send({"type": "http.response.body", "body": b""})
            else:
                await respond_json(send, 200, answer)
        finally:
            gone.cancel()
            if not work.done():
                work.cancel()


    async def _serve_plugins(self, offered: str | None, receive: Receive, send: Send) -> None:
        """Answer ``neko-dsh-plugin``: when what it asked for is done, however long that takes."""
        if self._plugin_command is None:
            await respond_json(send, 404, {"error": "not found"})
            return
        if not self._has_plugin_pass(offered):
            await respond_json(send, 401, {"error": "unknown or missing pass"})
            return
        body = await _read_body(receive)
        if body is None:
            return
        if not self._has_plugin_pass(offered):
            # Its dsh ended while the body came in.
            await respond_json(send, 401, {"error": "unknown or missing pass"})
            return
        try:
            asked = parse_request(body)
        except ValueError as exc:
            # Said to the command, which prints it: it is the task agent's to write the command otherwise.
            await _answer_command(send, (1, f"Nothing was done: {exc}."))
            return
        work = asyncio.ensure_future(self._plugin_command(*asked))
        gone = asyncio.ensure_future(_wait_disconnect(receive))
        try:
            await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                # The command was given up: what it asked for is stopped with it, and undone.
                return
            answer = work.result()
        finally:
            gone.cancel()
            work.cancel()
            await asyncio.gather(work, gone, return_exceptions=True)
        await _answer_command(send, answer)


async def _answer_command(send: Send, answer: tuple[int, str]) -> None:
    """Answer ``neko-dsh-plugin`` with the exit code it is to end with and what it prints: always as a success
    of the request, which is the only one the script prints the body of."""
    body = render_answer(*answer)
    headers = [(b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode("ascii"))]
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def _close_listener(server: Any, task: "asyncio.Task[Any] | None") -> None:
    """Ask a listener to stop and wait for it, cancelling it if it takes too long."""
    if server is not None:
        server.should_exit = True
    if task is None:
        return
    await asyncio.wait({task}, timeout=5.0)
    if not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    elif not task.cancelled() and task.exception() is not None:
        logger.debug("the dsh endpoint's listener ended with an error", exc_info=task.exception())
