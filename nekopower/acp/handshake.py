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

"""What an agent says it can do in its answer to ``initialize``, read as what the driver uses of it.

Design document ``02``, section 4. Only two things make an agent unusable:
another protocol version than 1, and (later) a ``session/new`` that fails.
Everything else it lacks is done without: no ``session/resume`` means a
session is loaded with its history replayed, or else begun anew; no
``session/close`` means a session is let go of by ending the process; no
HTTP for tools means they are handed over through the little process of
``bridge.py``.

The catalog may take away what an agent declares and does not do well
(``Kind.withheld``); it can add nothing an agent did not declare.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

PROTOCOL_VERSION = 1

# What the client tells the agent it can do. Files and terminals stay the
# agent's own: the host reads and writes nothing for it, as with dsh.
CLIENT_CAPABILITIES: dict[str, Any] = {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}
CLIENT_INFO: dict[str, Any] = {"name": "nekopower", "version": "1"}

# The names ``Kind.withheld`` may hold.
WITHHOLDABLE = frozenset({"resume", "load", "close", "list", "http", "images"})


class HandshakeRefused(ValueError):
    """The agent cannot be used at all; the text says why."""


@dataclass(frozen=True, slots=True)
class Negotiated:
    """What is used of one agent process."""

    version: int = PROTOCOL_VERSION
    # ``session/resume``: a session is taken up again without its history being sent anew.
    resume: bool = False
    # ``session/load``: taken up again, with its history replayed as updates.
    load: bool = False
    # ``session/close``.
    close: bool = False
    # ``session/list``: the agent can tell the sessions it has.
    list: bool = False
    # Tools are handed over as an MCP service over HTTP; otherwise over standard input and output.
    http: bool = False
    # A prompt may carry pictures.
    images: bool = False
    agent_name: str = ""
    agent_version: str = ""
    # The ways the agent says one can sign in to it, by id; the host runs none of them.
    auth_methods: tuple[str, ...] = ()

    @property
    def takes_up(self) -> bool:
        """Whether a session can be gone on with in a process other than the one that began it."""
        return self.resume or self.load

    def to_json(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "resume": self.resume,
            "load": self.load,
            "close": self.close,
            "list": self.list,
            "http": self.http,
            "images": self.images,
            "agent": {"name": self.agent_name, "version": self.agent_version},
            "auth_methods": list(self.auth_methods),
        }


def initialize_params() -> dict[str, Any]:
    """Return what ``initialize`` is sent."""
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "clientCapabilities": dict(CLIENT_CAPABILITIES),
        "clientInfo": dict(CLIENT_INFO),
    }


def _declared(value: Any) -> bool:
    """Whether a capability is declared: ``true``, or an object (``{}`` says it is there)."""
    return value is True or isinstance(value, Mapping)


def negotiate(answer: Any, withheld: Collection[str] = ()) -> Negotiated:
    """Read an agent's answer to ``initialize``; raises ``HandshakeRefused`` when it cannot be used.

    ``withheld`` are capabilities the catalog says not to use although the
    agent declares them (names of ``WITHHOLDABLE``).
    """
    if not isinstance(answer, Mapping):
        raise HandshakeRefused("it answered initialize with nothing that can be read")
    version = answer.get("protocolVersion")
    if version != PROTOCOL_VERSION:
        raise HandshakeRefused(f"it speaks ACP version {version!r}, and only version {PROTOCOL_VERSION} is spoken here")
    capabilities = answer.get("agentCapabilities")
    capabilities = capabilities if isinstance(capabilities, Mapping) else {}
    sessions = capabilities.get("sessionCapabilities")
    sessions = sessions if isinstance(sessions, Mapping) else {}
    mcp = capabilities.get("mcpCapabilities")
    mcp = mcp if isinstance(mcp, Mapping) else {}
    prompts = capabilities.get("promptCapabilities")
    prompts = prompts if isinstance(prompts, Mapping) else {}
    info = answer.get("agentInfo")
    info = info if isinstance(info, Mapping) else {}
    methods = answer.get("authMethods")
    auth = tuple(
        str(method.get("id"))
        for method in (methods if isinstance(methods, list) else [])
        if isinstance(method, Mapping) and isinstance(method.get("id"), str)
    )
    kept = set(WITHHOLDABLE) - set(withheld)
    return Negotiated(
        version=PROTOCOL_VERSION,
        resume="resume" in kept and _declared(sessions.get("resume")),
        load="load" in kept and capabilities.get("loadSession") is True,
        close="close" in kept and _declared(sessions.get("close")),
        list="list" in kept and _declared(sessions.get("list")),
        http="http" in kept and mcp.get("http") is True,
        images="images" in kept and prompts.get("image") is True,
        agent_name=str(info.get("name") or "")[:100],
        agent_version=str(info.get("version") or "")[:100],
        auth_methods=auth,
    )
