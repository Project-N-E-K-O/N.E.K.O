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

"""What an agent says in a session (``session/update``), read as what the runtime's events carry.

Design document ``02``, sections 5.2 and 8, with the events and keys the
session journal added to the runtime protocol (the second pull request of
the agency work). Only the standard fields of ACP v1 are read; of what an
agent adds under ``_meta``, one thing, where the catalog says its kind has it.

* ``agent_message_chunk``: ``text``. Pieces of one reply come with the same
  ``messageId``; a reply that gives none goes on until a tool is called.
* ``agent_thought_chunk``: ``thinking``.
* ``tool_call`` and ``tool_call_update``: ``tool_start`` (with ``tool_kind``,
  ``title``, ``locations``), ``tool_update`` (what was added to what the
  call shows) and ``tool_end`` (with the files it changed, ``files``, its
  exit code where it gives one, and ``denied`` where the host refused it).
* ``plan``, ``plan_update`` and ``plan_removed``: ``plan``, the whole list
  of steps each time.
* ``current_mode_update``, ``config_option_update`` of a mode,
  ``subagent_update`` and ``notice``: ``notice``.
* ``usage_update``: ``context``, how full the context is. Not ``usage``,
  which is one model request. What it says of costs is not told: on a
  subscription that is no money anybody pays.
* ``session_info_update``, of a kind that says so there (``Kind.says_retrying``):
  ``retrying``, that it cannot reach its service and tries again by itself.

Not told: what the user said, commands, titles, compactions, and the rest.
"""

from __future__ import annotations

import difflib
from collections.abc import Mapping
from typing import Any

# ACP's kinds of a tool call, as the journal's kinds of a step.
TOOL_KINDS = {
    "read": "read",
    "search": "search",
    "edit": "edit",
    "delete": "edit",
    "move": "edit",
    "execute": "shell",
    "fetch": "web",
}
# The most text one tool result is told with, in characters: a bound on memory and on the event's size, not on a model's input.
_TOOL_TEXT_MAX_CHARS = 20_000
# A change of a file larger than this, in characters or lines, is told without its lines: comparing
# them takes too long for the loop it is done on (difflib slows down quickly with many like lines).
_DIFF_MAX_CHARS = 400_000
_DIFF_MAX_LINES = 4_000
# More tokens than any context has: whatever says so is wrong.
_CONTEXT_MOST = 1_000_000_000
_PLAN_STATUSES = frozenset({"pending", "in_progress", "completed"})


def chunk_text(update: Mapping[str, Any]) -> str:
    """Return the text of a chunk of a message, or ``""`` for one that carries none (a picture, say)."""
    content = update.get("content")
    if isinstance(content, Mapping) and content.get("type") == "text":
        return str(content.get("text") or "")
    return ""


def tool_kind(kind: str) -> str:
    """Return the journal's kind of a step for ACP's kind of a call."""
    return TOOL_KINDS.get(kind, "other")


def tool_text(update: Mapping[str, Any]) -> str:
    """Return what a tool call shows of itself: its text blocks, and the files it changed."""
    parts: list[str] = []
    content = update.get("content")
    for item in content if isinstance(content, list) else []:
        if not isinstance(item, Mapping):
            continue
        if item.get("type") == "content":
            inner = item.get("content")
            if isinstance(inner, Mapping) and inner.get("type") == "text":
                parts.append(str(inner.get("text") or ""))
        elif item.get("type") == "diff" and isinstance(item.get("path"), str):
            # What changed is told in ``files``; the text says which file.
            parts.append(f"changed {item['path']}")
    return "\n".join(parts)[:_TOOL_TEXT_MAX_CHARS]


def has_content(update: Mapping[str, Any]) -> bool:
    return isinstance(update.get("content"), list)


def tool_arguments(raw_input: Any) -> dict[str, Any]:
    """Return a call's input as the arguments of a ``tool_start`` event."""
    if isinstance(raw_input, Mapping):
        return dict(raw_input)
    return {} if raw_input is None else {"input": raw_input}


def locations_of(update: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """Return where a call reads or writes, as ``tool_start`` tells it; None where it says nothing."""
    locations = update.get("locations")
    if not isinstance(locations, list):
        return None
    told = []
    for item in locations:
        if isinstance(item, Mapping) and isinstance(item.get("path"), str) and item["path"]:
            line = item.get("line")
            told.append({"path": item["path"], "line": line if type(line) is int else None})
    return told


def files_of(update: Mapping[str, Any], kind: str = "") -> list[dict[str, Any]]:
    """Return the files a call changed, from the ``diff`` blocks it shows, as ``tool_end`` tells them.

    A diff says nothing of a file being removed: one that is emptied looks
    the same. So a file is told as deleted only by a call of kind ``delete``.
    """
    files: list[dict[str, Any]] = []
    # What is left to compare, over every file of the call: a call may change many.
    chars_left, lines_left = _DIFF_MAX_CHARS, _DIFF_MAX_LINES
    content = update.get("content")
    for item in content if isinstance(content, list) else []:
        if not isinstance(item, Mapping) or item.get("type") != "diff" or not isinstance(item.get("path"), str):
            continue
        old, new = item.get("oldText"), item.get("newText")
        old_text = old if isinstance(old, str) else None
        new_text = new if isinstance(new, str) else ""
        if kind == "delete":
            status = "deleted"
        elif old_text is None:
            status = "added"
        else:
            status = "modified"
        added = deleted = None
        patch = None
        # The characters first: a text too large is not split into lines at all.
        chars = len(old_text or "") + len(new_text)
        small = chars <= chars_left
        before = (old_text or "").splitlines(keepends=True) if small else []
        after = new_text.splitlines(keepends=True) if small else []
        if small and len(before) + len(after) <= lines_left:
            chars_left -= chars
            lines_left -= len(before) + len(after)
            lines = list(difflib.unified_diff(before, after, fromfile=f"a/{item['path']}", tofile=f"b/{item['path']}"))
            # The first two lines name the files; a line of the text may start with "+++" or "---" all the same.
            body = [line for line in lines[2:] if not line.startswith("@@")]
            added = sum(1 for line in body if line.startswith("+"))
            deleted = sum(1 for line in body if line.startswith("-"))
            patch = "".join(line if line.endswith("\n") else line + "\n" for line in lines)
        files.append({"path": item["path"], "status": status, "added": added, "deleted": deleted, "patch": patch})
    return files


def exit_code_of(raw_output: Any) -> int | None:
    """Return the exit code a call's output gives, where it gives one as a field of its own."""
    if isinstance(raw_output, Mapping):
        for key in ("exit_code", "exitCode"):
            value = raw_output.get(key)
            if type(value) is int:
                return value
    return None


def plan_entries(entries: Any) -> list[dict[str, str]]:
    """Return the steps of a plan as ``plan`` tells them."""
    steps = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("content"), str):
            continue
        status = entry.get("status")
        steps.append({"text": entry["content"], "status": status if status in _PLAN_STATUSES else "pending"})
    return steps


def plan_update(update: Mapping[str, Any]) -> tuple[str, list[dict[str, str]] | None] | None:
    """Return which plan an update is about and its steps now (None: it was removed); None for none.

    ``plan`` is the one plan of a session (its id ``""``); ``plan_update``
    and ``plan_removed`` name theirs.
    """
    kind = update.get("sessionUpdate")
    if kind == "plan":
        return "", plan_entries(update.get("entries"))
    if kind == "plan_removed":
        plan_id = update.get("planId")
        return (plan_id, None) if isinstance(plan_id, str) else None
    if kind == "plan_update":
        plan = update.get("plan")
        if not isinstance(plan, Mapping) or not isinstance(plan.get("planId"), str):
            return None
        if plan.get("type") == "items":
            return plan["planId"], plan_entries(plan.get("entries"))
        if plan.get("type") == "markdown" and isinstance(plan.get("content"), str):
            # A plan written as a text: one step, which is the text.
            return plan["planId"], [{"text": plan["content"], "status": "in_progress"}]
    return None


def context_of(update: Mapping[str, Any]) -> tuple[int, int] | None:
    """Return how much of its context a session uses, and how much there is, from a ``usage_update``; None where that is not said.

    Nothing used is taken for not said: a session that is at work has used
    some, and a page shows no 0 for what is not known. Nor is a number that
    no context has.
    """
    used, size = update.get("used"), update.get("size")
    if type(used) is not int or type(size) is not int or not 0 < used <= _CONTEXT_MOST or not 0 < size <= _CONTEXT_MOST:
        return None
    return used, size


def is_retrying(update: Mapping[str, Any], flag: tuple[str, ...]) -> bool:
    """Whether a ``session_info_update`` says that the agent tries again by itself: what its kind has for that is set.

    ``flag``: where it is in the update's ``_meta`` (``Kind.says_retrying``). It
    is true there (an error that the agent gives up on has the same shape, and
    the flag not set), or something is told there of the next try. What the
    agent says of it in words is not looked at. Nothing there says nothing: an
    agent takes away what it told of a try as it makes it, and that is no sign
    that it got through.
    """
    told: Any = update.get("_meta")
    for key in flag:
        told = told.get(key) if isinstance(told, Mapping) else None
    return bool(flag) and (told is True or (isinstance(told, Mapping) and bool(told)))


def mode_of(update: Mapping[str, Any]) -> str | None:
    """Return the mode a session is in now, from a ``current_mode_update`` or a ``config_option_update`` of its mode."""
    kind = update.get("sessionUpdate")
    if kind == "current_mode_update":
        mode = update.get("currentModeId")
        return mode if isinstance(mode, str) else None
    if kind == "config_option_update":
        for option in update.get("configOptions") or []:
            if isinstance(option, Mapping) and option.get("category") == "mode":
                value = option.get("currentValue")
                return value if isinstance(value, str) else None
    return None
