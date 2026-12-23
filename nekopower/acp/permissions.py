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
categories of the host. A read or write without a location counts as one
outside the working directory: better asked once too often. A ``think`` or
``switch_mode`` is let pass. Anything else, a ``fetch`` and a call of no
known kind included, is ``other``, and asked about each time, whatever the
settings allow for ``other`` without asking: it is given a reason of its
own (``high_risk_reason``), as a command that deletes is.

The name of the tool (``name`` where the agent gives one, else ``title``) is
kept for display and the record only, and decides nothing.
"""

from __future__ import annotations

import os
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
    # Code the agent wrote to call its tools from, and nothing besides (OpenCode).
    keys = ("code",) if set(raw_input) == {"code"} else ("command", "cmd", "commandLine")
    for key in keys:
        value = raw_input.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, Sequence) and not isinstance(value, str) and value and all(isinstance(part, str) for part in value):
            return shlex.join(value)
    return None


def _cwd_of(raw_input: Any, workdir: Path) -> str:
    if isinstance(raw_input, Mapping):
        for key in ("cwd", "workdir", "working_directory"):
            value = raw_input.get(key)
            if isinstance(value, str) and value.strip():
                from nekopower.runtime.tools.base import resolve_path

                return str(resolve_path(workdir, value))
    return str(workdir)


def _service_call(raw_input: Any) -> tuple[str, Any] | None:
    """Return the name and the arguments of a call of a service's tool that is told as those (Codex does), or None."""
    if not isinstance(raw_input, Mapping) or set(raw_input) != {"server", "tool", "arguments"}:
        return None
    server, tool = raw_input["server"], raw_input["tool"]
    if not isinstance(server, str) or not isinstance(tool, str) or not server or not tool:
        return None
    return f"{server}.{tool}", raw_input["arguments"]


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

    A call of a service's tool that says which, and of what kind it is no
    more than that it runs something (``_service_call``), is gone by the
    service's and the tool's name, and is no command: it is asked about each
    time, with what the tool is given.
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
        facts = replace(facts, name=called[0], kind="other", raw_input=called[1])
    kind = facts.kind or "other"
    base = Path(workdir)
    shown = {"agent_tool": facts.shown_name, "kind": kind}
    command = command_of(facts.raw_input)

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
    takes = (own_tools or {}).get(facts.name, (own_tools or {}).get(facts.title))
    if kind == "other" and takes is not None and not facts.locations and _given_only(facts.raw_input, takes):
        # One of the host's own tools: the host rules on it where it carries it out.
        return []
    if kind in _UNASKED_KINDS:
        return []
    if kind in _READ_KINDS or kind in _WRITE_KINDS:
        writes = kind in _WRITE_KINDS
        tool = "write" if writes else ("grep" if kind == "search" else "read")
        if not facts.locations:
            # Where it reads or writes is not said: as if it were outside.
            requests = [PermissionRequest(tool, "outside_write" if writes else "outside_read", workdir)]
        else:
            requests = []
            for path in dict.fromkeys(resolve_path(base, location) for location in facts.locations):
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
    return [{
        "tool": facts.shown_name,
        "category": "other",
        "arguments": dict(arguments),
        "workdir": workdir,
        "default": "ask",
        "high_risk_reason": reason,
        **shown,
    }]
