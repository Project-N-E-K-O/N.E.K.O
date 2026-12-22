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
known kind included, is ``other``, and asked about.

The name of the tool (``name`` where the agent gives one, else ``title``) is
kept for display and the record only, and decides nothing.
"""

from __future__ import annotations

import os
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ALLOW_ONCE = "allow_once"
REJECT_ONCE = "reject_once"
CANCELLED: dict[str, Any] = {"outcome": {"outcome": "cancelled"}}

# The kinds of a tool call that are let pass without asking.
_UNASKED_KINDS = frozenset({"think", "switch_mode"})
_READ_KINDS = frozenset({"read", "search"})
_WRITE_KINDS = frozenset({"edit", "delete", "move"})
# The longest command shown to whoever is asked, in characters; it is a bound on memory, not on a model's input.
_COMMAND_MAX_CHARS = 8_000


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
            paths = [
                str(item["path"]) for item in locations
                if isinstance(item, Mapping) and isinstance(item.get("path"), str) and item["path"].strip()
            ]
            if paths:
                self.locations = paths
        if call.get("rawInput") is not None:
            self.raw_input = call["rawInput"]

    @property
    def shown_name(self) -> str:
        """The name the call is shown and recorded under."""
        return self.name or self.title or "tool"


def command_of(raw_input: Any) -> str | None:
    """Return the command a call runs, as it is given in its input, or None where it gives none."""
    if isinstance(raw_input, str):
        return raw_input.strip() or None
    if not isinstance(raw_input, Mapping):
        return None
    for key in ("command", "cmd", "commandLine"):
        value = raw_input.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:_COMMAND_MAX_CHARS]
        if isinstance(value, Sequence) and not isinstance(value, str) and value and all(isinstance(part, str) for part in value):
            return shlex.join(value)[:_COMMAND_MAX_CHARS]
    return None


def _cwd_of(raw_input: Any, workdir: Path) -> str:
    if isinstance(raw_input, Mapping):
        for key in ("cwd", "workdir", "working_directory"):
            value = raw_input.get(key)
            if isinstance(value, str) and value.strip():
                from nekopower.runtime.tools.base import resolve_path

                return str(resolve_path(workdir, value))
    return str(workdir)


def request_of(facts: CallFacts, workdir: str) -> dict[str, Any] | None:
    """Return what the host is asked about a call (``decide_permission``), or None for one that is let pass."""
    from nekopower.runtime.permissions import (
        PermissionRequest,
        default_permission_decision,
        is_destructive_command,
        is_inside,
        is_sensitive_write_path,
    )
    from nekopower.runtime.tools.base import resolve_path

    kind = facts.kind or "other"
    base = Path(workdir)
    shown = {"agent_tool": facts.shown_name, "kind": kind}
    if kind in _UNASKED_KINDS:
        return None
    if kind in _READ_KINDS or kind in _WRITE_KINDS:
        writes = kind in _WRITE_KINDS
        tool = "write" if writes else ("grep" if kind == "search" else "read")
        if not facts.locations:
            # Where it reads or writes is not said: as if it were outside.
            request = PermissionRequest(tool, "outside_write" if writes else "outside_read", workdir)
        else:
            paths = [resolve_path(base, path) for path in facts.locations]
            outside = [path for path in paths if not is_inside(path, base)]
            # The first outside the working directory, where one is: that decides the category.
            path = outside[0] if outside else paths[0]
            sensitive = next((reason for reason in (is_sensitive_write_path(item) for item in paths) if reason), None)
            if outside:
                category = "outside_write" if writes else "outside_read"
            else:
                category = "workdir_files"
            request = PermissionRequest(
                tool, category, workdir, path=str(path), high_risk_reason=sensitive if writes else None
            )
        payload = {**request.to_json(), "default": default_permission_decision(request)}
        if len(facts.locations) > 1:
            payload["paths"] = [str(resolve_path(base, path)) for path in facts.locations]
        return {**payload, **shown}
    if kind == "execute":
        command = command_of(facts.raw_input) or facts.title or ""
        shell = "pwsh" if os.name == "nt" else "bash"
        request = PermissionRequest(
            shell, "run_command", workdir, command=command, cwd=_cwd_of(facts.raw_input, base),
            high_risk_reason=is_destructive_command(command, shell=shell) if command else None,
        )
        return {**request.to_json(), "default": default_permission_decision(request), **shown}
    arguments = facts.raw_input if isinstance(facts.raw_input, Mapping) else (
        {"input": facts.raw_input} if facts.raw_input is not None else {}
    )
    return {
        "tool": facts.shown_name,
        "category": "other",
        "arguments": dict(arguments),
        "workdir": workdir,
        "default": "ask",
        **shown,
    }
