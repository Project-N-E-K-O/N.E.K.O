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

"""What kind of thing a tool call does, and what it is about, for a page that shows it.

A page goes by the kind (``TOOL_KINDS``) and never by a tool's name, so a
runtime with tools of its own needs nothing of the page: it says the kind
itself (``tool_kind`` of a ``tool_start`` event), or its tools are named in
``_BY_NAME`` here. Whatever is neither is ``other``.

``ask_view`` does the same for a question a commission waits on: which kind
of thing it would do, and the one line a person reads of it.

Nothing here reads a file, the ledger or a model.
"""

from __future__ import annotations

import json
from typing import Any

from config.prompts.prompts_nekopower_partners import PARTNER_TOOL, PARTNER_TOOL_SCHEMAS

TOOL_KINDS: tuple[str, ...] = (
    "read", "search", "edit", "write", "shell", "web", "plugin", "agent", "ask", "todo", "other",
)
# Of these, the ones a question is about a path or a command for: its line is that and nothing else.
PLAIN_SUBJECT_KINDS: frozenset[str] = frozenset({"read", "edit", "write", "shell", "search"})

# The tools of the built-in runtime and of dsh, by name.
_BY_NAME: dict[str, str] = {
    "bash": "shell", "pwsh": "shell", "shell": "shell", "job_output": "shell", "job_list": "shell",
    "job_kill": "shell", "monitor": "shell",
    "read": "read", "read_image": "read", "read_session": "read", "session_read": "read",
    "glob": "search", "grep": "search", "list_sessions": "search", "session_list": "search",
    "edit": "edit", "multi_edit": "edit",
    "write": "write",
    "web_search": "web", "web_fetch": "web",
    "capability_call": "plugin", "computer": "plugin", "more_tools": "plugin",
    "subagent": "agent", "start_team": "agent", "hand_over": "agent", "message_session": "agent",
    "ask_session": "agent", "send_message": "agent", "session_send": "agent", "session_ask": "agent",
    "ask_user_question": "ask",
    "todo_write": "todo", "task_create": "todo", "task_update": "todo", "task_list": "todo", "task_get": "todo",
}
# Tools named after what they drive: the browsers.
_PLUGIN_PREFIXES: tuple[str, ...] = ("browser_", "headless_")

# What a tool was called on, by the argument that says so, the first that is there: by kind.
_SUBJECT_KEYS: dict[str, tuple[str, ...]] = {
    "read": ("file_path", "path", "session", "name"),
    "edit": ("file_path", "path"),
    "write": ("file_path", "path"),
    "shell": ("command", "job_id", "id", "description"),
    "search": ("pattern", "query", "path"),
    "web": ("url", "query"),
    "plugin": ("name", "entry", "action", "url"),
    "agent": ("description", "task", "prompt", "message", "text", "session", "agent", "name"),
    "ask": ("question",),
    "todo": ("subject", "task_id"),
    "other": ("file_path", "path", "command", "pattern", "url", "query", "name", "description", "subject"),
}
_DETAIL_KEYS: dict[str, tuple[str, ...]] = {"shell": ("cwd", "workdir", "directory"), "search": ("path", "glob")}

# What a request for approval is about (``PermissionAsk.category``), as a kind of tool call.
_ASK_CATEGORY_KIND: dict[str, str] = {
    "run_command": "shell",
    "outside_read": "read",
    "outside_write": "write",
    "workdir_files": "write",
    "keyboard_mouse": "plugin",
    "browser": "plugin",
    "headless_browser": "plugin",
    "plugin_entry": "plugin",
    "plugin_run": "plugin",
    "mcp_server": "plugin",
    "open_session": "agent",
    "open_beside": "agent",
}
_ASK_KINDS: frozenset[str] = frozenset({"permission", "confirmation", "questions", "report"})
_ONE_LINE = 300


def _line(value: Any) -> str:
    """One line of a value, short enough for a row of a page; as text SQLite can store (no half of a pair)."""
    text = " ".join(str(value or "").split())
    text = text if len(text) <= _ONE_LINE else text[: _ONE_LINE - 1] + "…"
    return text.encode("utf-8", "replace").decode("utf-8")


def reached(name: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Return the tool a call reaches and what it is given: of one that goes through the gateway to a tool of the host's, that one."""
    if name.rsplit("__", 1)[-1] == "capability_call" and args.get("name") == PARTNER_TOOL:
        inner = args.get("arguments")
        return PARTNER_TOOL, inner if isinstance(inner, dict) else {}
    return name, args


def tool_kind(name: str, given: Any = None) -> str:
    """Return the kind of a call of the tool ``name``: ``given`` where a runtime said one of ``TOOL_KINDS``."""
    if name in PARTNER_TOOL_SCHEMAS:
        # A tool of the host's, whatever kind the runtime that calls it takes it for.
        return "agent"
    if isinstance(given, str) and given in TOOL_KINDS:
        return given
    name = str(name or "")
    found = _BY_NAME.get(name)
    if found is not None:
        return found
    if name.startswith(_PLUGIN_PREFIXES) or "__" in name:
        # A browser of the built-in tools, or a tool of an MCP server (``server__tool``).
        return "plugin"
    return "other"


def arguments(raw: Any) -> dict[str, Any]:
    """Return the arguments of a call as a dict: as they are, parsed from the JSON they were kept as, or none."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (ValueError, RecursionError):
            # Not JSON, or too deep to read: nothing to go by.
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def subject_of(kind: str, args: dict[str, Any], *, title: Any = None, capability: Any = None) -> str:
    """Return what a call is about, in one line: a path, a command, the words looked for, a plugin's entry."""
    if isinstance(title, str) and title.strip():
        return _line(title)
    if kind == "plugin" and isinstance(capability, str) and capability.strip():
        return _line(capability.split(":")[-1])
    for key in _SUBJECT_KEYS.get(kind, _SUBJECT_KEYS["other"]):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return _line(value.strip().splitlines()[0] if kind == "agent" else value)
    if kind == "ask":
        items = args.get("questions")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            return _line(items[0].get("question"))
    return ""


def detail_of(kind: str, args: dict[str, Any], *, capability: Any = None) -> str:
    """Return what stands beside what a call is about: where a command ran, which plugin it is of. Empty for none."""
    if kind == "plugin" and isinstance(capability, str) and ":" in capability:
        return _line(capability.split(":")[0])
    for key in _DETAIL_KEYS.get(kind, ()):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return _line(value)
    return ""


def ask_view(question: Any) -> dict[str, Any]:
    """Return what a page shows of a question a commission waits on: ``kind``, ``tool_kind`` and ``summary``.

    ``question`` is the commission's pending question (a dict, or the JSON
    it is kept as). For a request to read, write or edit a path, or to run
    a command, the summary is the path or the command alone.
    """
    asked = arguments(question)
    kind = str(asked.get("kind") or "")
    if kind not in _ASK_KINDS:
        kind = "questions" if isinstance(asked.get("questions"), list) else "report"
    detail = asked.get("detail") if isinstance(asked.get("detail"), dict) else {}
    found: str | None = None
    if kind == "permission":
        tool = detail.get("tool")
        found = tool_kind(str(tool)) if isinstance(tool, str) and tool else None
        if found in (None, "other"):
            found = _ASK_CATEGORY_KIND.get(str(asked.get("category") or ""))
    summary = ""
    if found in PLAIN_SUBJECT_KINDS:
        for key in ("command", "file_path", "path", "pattern"):
            value = detail.get(key)
            if isinstance(value, str) and value.strip():
                summary = _line(value)
                break
    if not summary:
        text = asked.get("question")
        if not (isinstance(text, str) and text.strip()):
            items = asked.get("questions")
            text = items[0].get("question") if isinstance(items, list) and items and isinstance(items[0], dict) else ""
        if not (isinstance(text, str) and text.strip()) and kind == "permission":
            # Said of a request for approval by what it is about, never by what it would be given.
            text = " ".join(
                part for part in (str(detail.get("tool") or ""), str(asked.get("key") or "")) if part
            ) or str(asked.get("category") or "")
        summary = _line(text)
    return {"kind": kind, "tool_kind": found, "summary": summary, "question_id": _line(asked.get("id"))}


def asked_of(question: Any) -> str:
    """Return what a question asked, one thing on a line, to stand with its answer where that is shown away from it."""
    from config.nekopower_settings import TASK_AGENT_ASKED_BEFORE_MAX_TOKENS
    from utils.tokenize import truncate_to_tokens

    asked = arguments(question)
    items = asked.get("questions")
    said = [asked.get("question"), asked.get("details"), *(
        item.get("question") for item in (items if isinstance(items, list) else ()) if isinstance(item, dict)
    )]
    return truncate_to_tokens("\n".join(text.strip() for text in said if isinstance(text, str) and text.strip()), TASK_AGENT_ASKED_BEFORE_MAX_TOKENS)
