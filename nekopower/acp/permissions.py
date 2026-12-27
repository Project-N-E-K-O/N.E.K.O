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

"""What an agent's request for permission is about, and how the host's answer is put to it.

Design document ``02``, section 5.

**Which option is chosen** goes by the option's ``kind``, never by its id:
an agent names its options as it likes. An allowance is ``allow_once``,
whatever the host decided (once, for the session, always: to the agent
these are the same). ``allow_always`` is never chosen: the agent would keep
that allowance itself, where the host cannot take it back. Where the agent
offers no ``allow_once``, an allowance becomes a refusal. A refusal is
``reject_once``, or, where there is none, ``cancelled``; so is every request
of a turn that was stopped.

**What it is about** goes by the call's ``kind`` and ``locations``, and by
the command in ``rawInput`` for one that runs a command, into the five
categories of the host. A read or search that says no location is about the
path it is given (``_place_given``: Claude Code says none of a ``Grep``); a
read without either, and a write without a location, counts as one outside
the working directory: better asked once too often. A ``think`` or
``switch_mode`` is let pass. Anything else, a ``fetch`` and a call of no
known kind included, is ``other``, and asked about each time, whatever the
settings allow for ``other`` without asking: it is given a reason of its
own (``high_risk_reason``), as a command that deletes is.

The name of the tool (``name`` where the agent gives one, else ``title``) is
kept for display and the record only, and decides nothing.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

ALLOW_ONCE = "allow_once"
REJECT_ONCE = "reject_once"
CANCELLED: dict[str, Any] = {"outcome": {"outcome": "cancelled"}}

# The kinds of a tool call that are let pass without asking.
_UNASKED_KINDS = frozenset({"think", "switch_mode"})
_READ_KINDS = frozenset({"read", "search"})
# Why a call of these kinds is asked about each time; shown with the question.
_FETCH_REASON = "it fetches something from the network"
_UNKNOWN_REASON = "the agent did not say what kind of action this is"
_WRITE_KINDS = frozenset({"edit", "delete", "move"})


def _option_of(options: Any, kind: str) -> str | None:
    """Return the id of the first option of this kind an agent offered, or None."""
    if not isinstance(options, list):
        return None
    for option in options:
        if isinstance(option, Mapping) and option.get("kind") == kind and isinstance(option.get("optionId"), str):
            return option["optionId"]
    return None


def answer(options: Any, allow: bool) -> dict[str, Any]:
    """Return what the agent is answered: the option the host's decision comes to among those it offered."""
    chosen = _option_of(options, ALLOW_ONCE if allow else REJECT_ONCE)
    if chosen is None and allow:
        # Not to be had once: refused rather than allowed for good.
        chosen = _option_of(options, REJECT_ONCE)
    if chosen is None:
        return dict(CANCELLED)
    return {"outcome": {"outcome": "selected", "optionId": chosen}}


@dataclass(slots=True)
class CallFacts:
    """What is known of one tool call: from its announcement, and the updates and requests about it since."""

    title: str = ""
    name: str = ""
    kind: str = ""
    locations: list[str] = field(default_factory=list)
    raw_input: Any = None
    # What it shows of itself, as the last update that said so gave it, and what it gave back.
    content: list[Any] | None = None
    raw_output: Any = None
    # Where it reads or writes as it last said, the lines too; None where it says nothing of that.
    places: list[Any] | None = None
    # The name the host was told it under (``host_name_of``); empty until it is told of.
    told: str = ""

    def merge(self, call: Any) -> None:
        """Take in what a ``tool_call``, ``tool_call_update`` or a permission request's ``toolCall`` says."""
        if not isinstance(call, Mapping):
            return
        if isinstance(call.get("title"), str) and call["title"]:
            self.title = call["title"]
        if isinstance(call.get("name"), str) and call["name"]:
            self.name = call["name"]
        if isinstance(call.get("kind"), str) and call["kind"]:
            self.kind = call["kind"]
        locations = call.get("locations")
        if isinstance(locations, list):
            # Given, even empty, it is what holds now: an empty list says no place is known.
            self.places = list(locations)
            self.locations = [
                str(item["path"]) for item in locations
                if isinstance(item, Mapping) and isinstance(item.get("path"), str) and item["path"].strip()
            ]
        if call.get("rawInput") is not None:
            self.raw_input = call["rawInput"]
        if isinstance(call.get("content"), list):
            self.content = list(call["content"])
        if call.get("rawOutput") is not None:
            self.raw_output = call["rawOutput"]

    @property
    def shown_name(self) -> str:
        """The name the call is shown and recorded under."""
        return self.name or self.title or "tool"


def command_of(raw_input: Any) -> str | None:
    """Return the command a call runs, whole, as it is given in its input, or None where it gives none.

    Never cut: what is checked and shown is what runs.
    """
    if isinstance(raw_input, str):
        return raw_input.strip() or None
    if not isinstance(raw_input, Mapping):
        return None
    for key in ("command", "cmd", "commandLine"):
        value = raw_input.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, Sequence) and not isinstance(value, str) and value and all(isinstance(part, str) for part in value):
            return shlex.join(value)
    return None


def _cwd_said(raw_input: Any) -> str | None:
    """Return the directory a call says it runs in, as it says it, or None where it says none."""
    if isinstance(raw_input, Mapping):
        for key in ("cwd", "workdir", "working_directory"):
            value = raw_input.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return None


def _cwd_of(raw_input: Any, workdir: Path) -> str:
    said = _cwd_said(raw_input)
    if said is None:
        return str(workdir)
    from nekopower.runtime.tools.base import resolve_path

    return str(resolve_path(workdir, said))


def _place_given(raw_input: Any, workdir: Path) -> list[str]:
    """Return where a call reads by the ``path`` (or ``file_path``) it is given, or nothing where it is given none, or both.

    Nothing either where it is not certain which place its tool takes that
    for: an address (``file://``), a path from a directory the call names
    itself (whichever that is), or one that goes back (``..``) out of a link, which leads beside the link
    or beside what it links to.
    """
    from nekopower.runtime.tools.base import resolve_path

    named = [raw_input[key] for key in ("path", "file_path") if raw_input.get(key) is not None] if isinstance(raw_input, Mapping) else []
    path = named[0] if len(named) == 1 else None
    if not isinstance(path, str) or not path.strip() or "://" in path:
        return []
    given = os.path.expanduser(path.strip())
    if not os.path.isabs(given) and _cwd_said(raw_input) is not None:
        return []
    place = resolve_path(workdir, path)
    if os.path.realpath(os.path.join(workdir, given)) != os.path.realpath(place):
        return []
    return [str(place)]


def _service_call(raw_input: Any) -> tuple[str, str, Any] | None:
    """Return the service, the tool and the arguments of a call that is told as those (Codex does), or None."""
    if not isinstance(raw_input, Mapping) or set(raw_input) != {"server", "tool", "arguments"}:
        return None
    server, tool = raw_input["server"], raw_input["tool"]
    if not isinstance(server, str) or not isinstance(tool, str) or not server or not tool:
        return None
    return server, tool, raw_input["arguments"]


def given_to(facts: CallFacts) -> Any:
    """Return what a call gives the tool it calls."""
    called = _service_call(facts.raw_input)
    return called[2] if called is not None else facts.raw_input


def unsaid(facts: CallFacts) -> bool:
    """Whether a call was announced before what it is given is known: with nothing, or as a command without the command.

    Claude Code and OpenCode announce a call as its model begins to write it,
    and say what it is given in an update after that.
    """
    raw = facts.raw_input
    if raw is None:
        return True
    if not isinstance(raw, Mapping):
        return False
    return not raw or (facts.kind == "execute" and command_of(raw) is None and _service_call(raw) is None)


# What an agent's code calls its tools by (OpenCode): the service, then the tool.
_CODE_CALL = re.compile(r"""\btools\s*(?:\.\s*(\w+)|\[\s*["']([^"']+)["']\s*\])\s*\.\s*(\w+)""")


def calls_in_code(facts: CallFacts, service: str, tool: str) -> bool:
    """Whether a call is of a piece of code that calls this tool of this service (OpenCode)."""
    code = facts.raw_input.get("code") if isinstance(facts.raw_input, Mapping) else None
    return isinstance(code, str) and any((call[1] or call[2], call[3]) == (service, tool) for call in _CODE_CALL.finditer(code))


def _calls_only(code: str, service: str, tools: Collection[str]) -> bool:
    """Whether all the tools a piece of code speaks of are these of this service; what it cannot tell apart is another."""
    rest = _CODE_CALL.sub(lambda call: "" if (call[1] or call[2]) == service and call[3] in tools else call[0], code)
    return re.search(r"\btools\b", rest) is None


def host_name_of(facts: CallFacts, service: str, own: Collection[str]) -> str:
    """Return the name the host is told a call under, which is what it goes by.

    It takes what came from outside (the web, a service the user connected)
    by the tool's name, as the built-in runtime and dsh have them
    (``is_external_taint_tool``): each agent's own name for such a call is
    turned into that one. The host's own tools (``own``, of ``service``) go
    by their bare names. What the agent calls it stays its ``title``.
    """
    name = facts.name
    called = _service_call(facts.raw_input)
    if called is not None:
        name = f"mcp__{called[0]}__{called[1]}"
    prefix = f"mcp__{service}__"
    if name.startswith(prefix) and name[len(prefix):] in own:
        return name[len(prefix):]
    if name.startswith("mcp__"):
        return name
    raw = facts.raw_input if isinstance(facts.raw_input, Mapping) else {}
    plain = re.sub(r"[^a-z]", "", name.lower())
    if plain == "websearch" or raw.get("type") == "webSearch":
        return "web_search"
    if plain == "webfetch" or facts.kind == "fetch":
        return "web_fetch"
    if "mcpresource" in plain:
        # Claude Code's own tools for what a service offers to be read (``ReadMcpResourceTool``).
        return f"mcp__{name}"
    code = raw.get("code")
    if set(raw) == {"code"} and isinstance(code, str) and not _calls_only(code, service, set(own) - {"web_search"}):
        # It may bring in anything the services it calls give back.
        return f"mcp__{facts.shown_name}"
    if not name and facts.kind == "execute":
        # Titled with the command itself, whole: that is its title.
        return "shell"
    return facts.shown_name


def _given_only(raw_input: Any, takes: Collection[str]) -> bool:
    """Whether what a call was given is nothing, or only what a tool with these parameters takes."""
    if raw_input is None:
        return True
    return isinstance(raw_input, Mapping) and set(raw_input) <= set(takes)


def requests_of(
    facts: CallFacts, workdir: str, *, own_tools: Mapping[str, Collection[str]] | None = None,
) -> list[dict[str, Any]]:
    """Return what the host is asked about a call (``decide_permission``): one request each; none for one that is let pass.

    A call that reads or writes several files is asked about once for each
    of them, and allowed only if every one is: the host rules on one path at
    a time (the files task agents keep, the worktrees, other sessions'
    records), and one path standing for all would let the others by.

    A call that carries a command (``command_of``) is asked about as one,
    whatever kind it says it is of. One of the host's own tools is let
    pass: the host rules on what it does where it carries it out. It is one
    by its name and by what it is given, which is only what that tool
    takes (``own_tools``: name -> parameters), and it says of no files it
    touches: a call that says it is one and is given anything else, or
    names files (a path, say), is asked about as any other.

    One that only reads or searches, and says no location, is asked about by
    the path it is given (``_place_given``), as if it had said that. One that
    writes is not, nor what a call that runs a command says it reads: what
    these are given is not known to be all they touch.

    A call of a service's tool, whether it is told as one (``_service_call``)
    or by its name, is no command, whatever it is given: what the user lets
    commands do says nothing of it. Nor is code an agent calls its tools from
    (OpenCode), which the rules for commands cannot read. Each is asked about
    every time, and shown whole.
    """
    from nekopower.runtime.permissions import (
        PermissionRequest,
        default_permission_decision,
        is_destructive_command,
        is_inside,
        is_sensitive_write_path,
    )
    from nekopower.runtime.tools.base import resolve_path

    called = _service_call(facts.raw_input)
    if called is not None:
        facts = replace(facts, name=f"{called[0]}.{called[1]}", kind="other", raw_input=called[2])
    raw = facts.raw_input
    coded = isinstance(raw, Mapping) and set(raw) == {"code"}
    kind = "other" if coded or facts.name.startswith("mcp__") else facts.kind or "other"
    base = Path(workdir)
    shown = {"agent_tool": facts.shown_name, "kind": kind}
    command = None if called is not None or facts.name.startswith("mcp__") else command_of(facts.raw_input)

    def run(command: str) -> dict[str, Any]:
        shell = "pwsh" if os.name == "nt" else "bash"
        request = PermissionRequest(
            shell, "run_command", workdir, command=command, cwd=_cwd_of(facts.raw_input, base),
            high_risk_reason=is_destructive_command(command, shell=shell) if command else None,
        )
        return {**request.to_json(), "default": default_permission_decision(request), **shown}

    if kind != "execute" and command:
        # Whatever it says it is, it runs a command: asked about as that, and as the
        # files it says it reads or writes besides.
        said = (
            requests_of(replace(facts, raw_input=None), workdir)
            if kind in _READ_KINDS or kind in _WRITE_KINDS else []
        )
        return [*said, run(command)]
    # By its title only where it gives no name: what names another tool is that one, whatever it is titled.
    takes = (own_tools or {}).get(facts.name or facts.title)
    if kind == "other" and takes is not None and not facts.locations and _given_only(facts.raw_input, takes):
        # One of the host's own tools: the host rules on it where it carries it out.
        return []
    if kind in _UNASKED_KINDS:
        return []
    if kind in _READ_KINDS or kind in _WRITE_KINDS:
        writes = kind in _WRITE_KINDS
        tool = "write" if writes else ("grep" if kind == "search" else "read")
        locations = facts.locations or ([] if writes else _place_given(raw, base))
        if not locations:
            # Where it reads or writes is not said: as if it were outside.
            requests = [PermissionRequest(tool, "outside_write" if writes else "outside_read", workdir)]
        else:
            requests = []
            for path in dict.fromkeys(resolve_path(base, location) for location in locations):
                if is_inside(path, base):
                    category = "workdir_files"
                else:
                    category = "outside_write" if writes else "outside_read"
                sensitive = is_sensitive_write_path(path) if writes else None
                requests.append(PermissionRequest(tool, category, workdir, path=str(path), high_risk_reason=sensitive))
        return [{**request.to_json(), "default": default_permission_decision(request), **shown} for request in requests]
    if kind == "execute":
        return [run(command or facts.title or "")]
    arguments = facts.raw_input if isinstance(facts.raw_input, Mapping) else (
        {"input": facts.raw_input} if facts.raw_input is not None else {}
    )
    # What it does is not one of the kinds the host knows how far to trust: asked each time.
    reason = _FETCH_REASON if kind == "fetch" else _UNKNOWN_REASON
    # The user is shown what it is given with its name, in the field the host words a question from.
    code = arguments["code"] if called is None and coded else None
    said = code if isinstance(code, str) else json.dumps(arguments, ensure_ascii=False, default=str)
    given = {"command": f"{facts.shown_name} {said}"} if arguments else {}
    return [{
        **given,
        "tool": facts.shown_name,
        "category": "other",
        "arguments": dict(arguments),
        "workdir": workdir,
        "default": "ask",
        "high_risk_reason": reason,
        **shown,
    }]
