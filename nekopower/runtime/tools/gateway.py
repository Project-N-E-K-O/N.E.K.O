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

"""Tools served by the host's capability gateway.

The host runs an MCP service on the loopback address and gives every session
its own token (``TaskAgentSpec.gateway``). When a session starts, the runtime
asks the gateway for its tool list and offers those tools next to the built-in
ones; a call is forwarded to the gateway and its text comes back as the tool
result, followed by the pictures it carries (a screenshot of the desktop or
of a page). Plugin entries, MCP tools and the keyboard, mouse and browser
tools reach a task agent this way, so they are implemented once for every
runtime. Not all of them are in the list: the gateway's own search tool finds
the rest and loads a group of built-in tools, and its call tool calls any of
them by name.

This is a small MCP client: JSON-RPC 2.0 over HTTP POST, one request per
message, with ``initialize``, ``tools/list`` and ``tools/call``. It reads an
``application/json`` answer and also the single-message event stream a
standard MCP server may answer with. Permissions for these tools are decided
by the gateway, not by the runtime's own permission hook.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from config.nekopower_settings import (
    GATEWAY_CALL_ID_META_KEY,
    GATEWAY_COMMISSION_TOOL_META_KEY,
    GATEWAY_COMPACTIONS_META_KEY,
    GATEWAY_DEVICE_INTENT_META_KEY,
    GATEWAY_IDLE_DEVICE_CYCLE_META_KEY,
    GATEWAY_REPLY_META_KEY,
)
from nekopower.runtime.loop.messages import ImageContent, TextContent
from nekopower.runtime.loop.tools import AgentTool, AgentToolResult
from nekopower.runtime.tools.base import ToolCallInfo, ToolError, define_tool, run_cancellable

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = "2025-06-18"
CLIENT_NAME = "nekopower-runtime"
HANDSHAKE_TIMEOUT_SECONDS = 30.0
CONNECT_TIMEOUT_SECONDS = 5.0
_EMPTY_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}

# The one TLS configuration of this process's gateway clients; see ``_tls``.
_TLS: Any = None


async def _tls() -> Any:
    """Return the TLS configuration every request to the gateway is made with, put together once.

    A request is made with a client of its own, and a client that is given
    no configuration loads the certificate bundle anew: a tenth of a second
    and more each time, which is longer than everything else a request to
    the loopback address takes, three times over for the handshake of a
    session that is opened. So it is made when first asked for, on a thread,
    and used from then on. (Made twice by two sessions that ask at the same
    moment, which does no harm.)
    """
    global _TLS
    if _TLS is None:
        import httpx2 as httpx

        _TLS = await asyncio.to_thread(httpx.create_ssl_context, trust_env=False)
    return _TLS


MAX_IMAGES_PER_RESULT = 4
# About 6 MB of image; a screenshot is a few hundred kilobytes.
MAX_IMAGE_BASE64_CHARS = 8 * 1024 * 1024
ACCEPTED_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})


class GatewayError(Exception):
    """The gateway could not be reached or answered with an error."""


@dataclass(frozen=True, slots=True)
class GatewayResult:
    """What one tool call came back with."""

    text: str
    # Pictures the tool handed back (screenshots), in the order it gave them.
    images: tuple[ImageContent, ...]
    is_error: bool
    # The text as the blocks it came in, when it came in more than one;
    # ``text`` is these joined by line breaks. Kept apart because the runtime
    # caps a result, and cuts an old one down, with its first block apart
    # from the rest: what has to stay whole (a group of tools handed over in
    # front of what a call returned) comes first, however long what follows.
    parts: tuple[str, ...] = ()


class GatewayClient:
    """Talks to one gateway endpoint on behalf of one session."""

    def __init__(self, url: str, token: str) -> None:
        self._url = url
        self._token = token
        self._next_id = 0
        self._protocol_version: str | None = None
        # Which reply of the model the calls being made were written in.
        self._reply = 0
        # How often the session's conversation has been summed up; the
        # session keeps it current. Every call names it: what the gateway
        # handed over before a summary (a group of tools and how they are
        # used) is no longer in the conversation after it.
        self.compactions = 0
        self.commission_tools: set[str] = set()
        self.device_groups: dict[str, str] = {}
        self.device_list_dirty = False
        self._client: Any = None
        self._client_lock = asyncio.Lock()
        # Per-client in-flight request count and retired clients waiting to close
        # once their last in-flight request finishes, so one failing call never
        # closes connections actively used by concurrent gateway calls.
        self._inflight: dict[int, int] = {}
        self._retired_clients: dict[int, Any] = {}

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._protocol_version:
            headers["MCP-Protocol-Version"] = self._protocol_version
        return headers

    async def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        async with self._client_lock:
            if self._client is None:
                import httpx2 as httpx

                # The gateway is on the loopback address: no proxy, no environment.
                self._client = httpx.AsyncClient(
                    timeout=httpx.Timeout(None, connect=CONNECT_TIMEOUT_SECONDS),
                    proxy=None,
                    trust_env=False,
                    verify=await _tls(),
                )
        return self._client

    async def _retire_client(self, target: Any | None = None) -> None:
        """Detach ``target`` (or the current shared client) and close it once idle."""
        to_close: Any = None
        async with self._client_lock:
            client = target if target is not None else self._client
            if client is None:
                return
            if self._client is client:
                self._client = None
            cid = id(client)
            if self._inflight.get(cid, 0) > 0:
                self._retired_clients[cid] = client
            else:
                self._retired_clients.pop(cid, None)
                to_close = client
        if to_close is not None:
            try:
                await to_close.aclose()
            except Exception:  # noqa: BLE001 - best-effort cleanup
                pass

    async def _post(
        self,
        message: dict[str, Any],
        *,
        read_timeout: float | None,
        retry_on_transport: bool = False,
    ) -> Any:
        import httpx2 as httpx

        timeout = httpx.Timeout(read_timeout, connect=CONNECT_TIMEOUT_SECONDS)
        payload = json.dumps(message)
        attempts = 2 if retry_on_transport else 1
        response = None
        for attempt in range(attempts):
            client = await self._get_client()
            cid = id(client)
            self._inflight[cid] = self._inflight.get(cid, 0) + 1
            try:
                response = await client.post(
                    self._url, headers=self._headers(), content=payload, timeout=timeout
                )
                break
            except (httpx.RemoteProtocolError, httpx.ConnectError, httpx.ReadError) as exc:
                await self._retire_client(client)
                if attempt + 1 < attempts:
                    continue
                raise GatewayError(f"{type(exc).__name__}: {exc}") from exc
            except httpx.HTTPError as exc:
                raise GatewayError(f"{type(exc).__name__}: {exc}") from exc
            finally:
                remaining = self._inflight.get(cid, 1) - 1
                to_close: Any = None
                if remaining <= 0:
                    self._inflight.pop(cid, None)
                    to_close = self._retired_clients.pop(cid, None)
                else:
                    self._inflight[cid] = remaining
                if to_close is not None:
                    try:
                        await to_close.aclose()
                    except Exception:  # noqa: BLE001 - best-effort cleanup
                        pass
        assert response is not None
        if response.status_code == 202 or not response.content:
            return None
        if response.status_code != 200:
            raise GatewayError(f"HTTP {response.status_code}: {response.text[:200]}")
        content_type = response.headers.get("content-type", "")
        try:
            if "text/event-stream" in content_type:
                return _last_event_data(response.text)
            return response.json()
        except ValueError as exc:
            raise GatewayError(f"the gateway's answer is not JSON: {exc}") from exc

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        read_timeout: float | None,
        retry_on_transport: bool = False,
    ) -> Any:
        """Send one request and return its ``result``."""
        self._next_id += 1
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": self._next_id, "method": method}
        if params is not None:
            message["params"] = params
        answer = await self._post(
            message, read_timeout=read_timeout, retry_on_transport=retry_on_transport
        )
        if not isinstance(answer, dict):
            raise GatewayError(f"no answer to {method}")
        error = answer.get("error")
        if error:
            detail = error.get("message") if isinstance(error, dict) else error
            raise GatewayError(str(detail))
        return answer.get("result")

    async def notify(self, method: str) -> None:
        await self._post({"jsonrpc": "2.0", "method": method}, read_timeout=HANDSHAKE_TIMEOUT_SECONDS)

    async def connect(self) -> list[dict[str, Any]]:
        """Do the MCP handshake and return the tool definitions on offer."""
        result = await self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": CLIENT_NAME, "version": "1"},
            },
            read_timeout=HANDSHAKE_TIMEOUT_SECONDS,
            retry_on_transport=True,
        )
        if isinstance(result, dict) and isinstance(result.get("protocolVersion"), str):
            self._protocol_version = result["protocolVersion"]
        await self.notify("notifications/initialized")
        offered = await self.list_tools()
        self.device_groups = {
            tool["name"]: group for tool in offered
            if tool["name"] in self.commission_tools
            and isinstance(group := tool["_meta"].get(GATEWAY_DEVICE_INTENT_META_KEY), str)
        }
        return offered

    async def list_tools(
        self, *, compactions: int | None = None, wanted: tuple[str, ...] = (), idle_device_cycle: bool = False
    ) -> list[dict[str, Any]]:
        meta: dict[str, Any] = {}
        if compactions is not None:
            meta[GATEWAY_COMPACTIONS_META_KEY] = compactions
        if wanted:
            meta[GATEWAY_DEVICE_INTENT_META_KEY] = list(wanted)
        if idle_device_cycle:
            meta[GATEWAY_IDLE_DEVICE_CYCLE_META_KEY] = True
        listed = await self.request(
            "tools/list",
            {"_meta": meta} if meta else {},
            read_timeout=HANDSHAKE_TIMEOUT_SECONDS,
            retry_on_transport=True,
        )
        tools = listed.get("tools") if isinstance(listed, dict) else None
        if not isinstance(tools, list):
            raise GatewayError("tools/list did not return a list of tools")
        offered = [
            tool for tool in tools
            if isinstance(tool, dict) and isinstance(tool.get("name"), str) and tool["name"]
        ]
        self.commission_tools = {
            tool["name"] for tool in offered
            if isinstance(tool.get("_meta"), dict) and tool["_meta"].get(GATEWAY_COMMISSION_TOOL_META_KEY) is True
        }
        return offered

    def next_reply(self) -> None:
        """Note that the model has answered: the calls made from now on were written in that reply.

        Every call names its reply to the gateway. What a call's answer
        hands the model (a group of tools and how they are used) was not
        there to be read when the calls after it in the same reply were
        written, and the gateway tells those apart by this.
        """
        self._reply += 1

    async def call(self, name: str, arguments: dict[str, Any], call_id: str = "") -> GatewayResult:
        """Call one tool and return its text and pictures; waits for completion or cancellation."""
        params = {
            "name": name,
            "arguments": arguments,
            "_meta": {
                GATEWAY_REPLY_META_KEY: self._reply, GATEWAY_COMPACTIONS_META_KEY: self.compactions,
                **({GATEWAY_CALL_ID_META_KEY: call_id} if call_id else {}),
            },
        }
        # Keep read_timeout=None so long-running plugins and unbounded host-side
        # approval prompts never diverge between runtime and host (cancellation
        # terminates in-flight requests cleanly).
        result = await self.request("tools/call", params, read_timeout=None)
        if not isinstance(result, dict):
            return GatewayResult("", (), False)
        update = result.get("_meta")
        if isinstance(update, dict) and update.get(GATEWAY_DEVICE_INTENT_META_KEY) in self.device_groups.values():
            self.device_list_dirty = True
        parts: list[str] = []
        images: list[ImageContent] = []
        dropped = 0
        for item in result.get("content") or []:
            if not isinstance(item, dict):
                continue
            kind = item.get("type")
            if kind == "text":
                parts.append(str(item.get("text", "")))
            elif kind == "image":
                data = item.get("data")
                mime = item.get("mimeType")
                if (
                    isinstance(data, str)
                    and data
                    and len(data) <= MAX_IMAGE_BASE64_CHARS
                    and mime in ACCEPTED_IMAGE_TYPES
                    and len(images) < MAX_IMAGES_PER_RESULT
                ):
                    images.append(ImageContent(data=data, mime_type=mime))
                else:
                    dropped += 1
        if dropped:
            # Said rather than silently lost: the model may be waiting for a picture.
            parts.append(f"[{dropped} picture(s) of this result could not be passed on.]")
        said = tuple(part for part in parts if part)
        return GatewayResult(
            "\n".join(said), tuple(images), bool(result.get("isError")), said if len(said) > 1 else ()
        )

    async def aclose(self) -> None:
        """Close the shared loopback HTTP client and any retired clients."""
        async with self._client_lock:
            clients = list(self._retired_clients.values())
            self._retired_clients.clear()
            if self._client is not None:
                clients.append(self._client)
                self._client = None
        for client in clients:
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001 - best-effort cleanup
                pass


def _last_event_data(stream: str) -> Any:
    """Return the JSON of the last ``data:`` block of a server-sent event stream."""
    blocks: list[str] = []
    current: list[str] = []
    for line in stream.splitlines():
        if line.startswith("data:"):
            current.append(line[5:].lstrip())
        elif not line.strip() and current:
            blocks.append("\n".join(current))
            current = []
    if current:
        blocks.append("\n".join(current))
    if not blocks:
        raise ValueError("empty event stream")
    return json.loads(blocks[-1])


def build_gateway_tools(
    client: GatewayClient,
    definitions: Iterable[dict[str, Any]],
    *,
    reserved: Iterable[str] = (),
    disabled: Iterable[str] = (),
) -> list[AgentTool]:
    """Wrap the gateway's tool definitions as loop tools.

    A tool whose name a built-in tool already has is dropped, so the gateway
    can never replace a built-in tool.
    """
    taken = set(reserved)
    hidden = set(disabled)
    tools: list[AgentTool] = []
    for definition in definitions:
        name = str(definition["name"])
        if name in taken or name in hidden:
            if name in taken:
                logger.warning("gateway tool %s dropped: the name is taken", name)
            continue
        taken.add(name)
        schema = definition.get("inputSchema")
        tools.append(
            define_tool(
                {
                    "name": name,
                    "description": str(definition.get("description") or ""),
                    "parameters": schema if isinstance(schema, dict) else dict(_EMPTY_SCHEMA),
                },
                _forwarder(client, name),
            )
        )
    return tools


def _forwarder(client: GatewayClient, name: str) -> Any:
    async def forward(args: dict[str, Any], call: ToolCallInfo) -> str | AgentToolResult:
        try:
            # Aborting the run drops the request; the gateway then stops the work.
            result = await run_cancellable(client.call(name, args, call.id), call)
        except GatewayError as exc:
            raise ToolError(f"{name} failed: {exc}") from exc
        if result.is_error:
            raise ToolError(result.text or f"{name} failed")
        text = result.text or "(no output)"
        if not result.images and not result.parts:
            return text
        if result.parts:
            # One block for each, reading as ``text`` does when put together.
            blocks = [TextContent(text=f"{part}\n") for part in result.parts[:-1]]
            blocks.append(TextContent(text=result.parts[-1]))
        else:
            blocks = [TextContent(text=text)]
        # The model adapter decides how the pictures travel (or leaves a
        # placeholder for a model that cannot see them).
        return AgentToolResult(content=[*blocks, *result.images])

    return forward


async def connect_gateway(
    url: str,
    token: str,
    *,
    reserved: Iterable[str] = (),
    disabled: Iterable[str] = (),
) -> tuple[GatewayClient, list[AgentTool]]:
    """Connect to the gateway and return the client with its tools."""
    client = GatewayClient(url, token)
    try:
        definitions = await client.connect()
        return client, build_gateway_tools(client, definitions, reserved=reserved, disabled=disabled)
    except BaseException:
        await client.aclose()
        raise
