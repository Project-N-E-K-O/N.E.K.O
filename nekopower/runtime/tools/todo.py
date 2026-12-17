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

"""The ``todo_write`` tool; texts follow dsh ``packages/todo/tool-todo``."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from nekopower.runtime.loop.tools import AgentTool
from nekopower.runtime.tools.base import ToolCallInfo, ToolContext, ToolError, define_tool

STATUSES = ("pending", "in_progress", "completed")


class TodoState:
    """The session's current task list. ``None`` means no list was written."""

    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        self.items: list[dict[str, str]] | None = None
        self._on_change = on_change

    def write(self, raw: list[dict[str, Any]]) -> list[dict[str, str]]:
        todos: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in raw:
            content = str(item.get("content", "")).strip()
            if not content:
                raise ToolError("invalid todo: `content` must be a non-empty string")
            if content in seen:
                raise ToolError(
                    f"invalid todos: duplicate content {json.dumps(content, ensure_ascii=False)}"
                )
            seen.add(content)
            entry: dict[str, str] = {"content": content, "status": str(item["status"])}
            raw_active = item.get("active_form")
            if isinstance(raw_active, str) and raw_active.strip():
                entry["active_form"] = raw_active.strip()
            todos.append(entry)
        self.items = todos
        if self._on_change is not None:
            self._on_change()
        return todos

    def clear(self) -> None:
        """Drop the list, as if none had been written."""
        if self.items is None:
            return
        self.items = None
        if self._on_change is not None:
            self._on_change()

    def restore(self, items: object) -> None:
        if items is None:
            # Saved by ``clear``: what was written before it no longer counts.
            self.items = None
        elif isinstance(items, list):
            restored: list[dict[str, str]] = []
            for item in items:
                if isinstance(item, dict) and "content" in item and item.get("status") in STATUSES:
                    entry: dict[str, str] = {"content": str(item["content"]), "status": str(item["status"])}
                    raw_active = item.get("active_form")
                    if isinstance(raw_active, str) and raw_active.strip():
                        entry["active_form"] = raw_active.strip()
                    restored.append(entry)
            self.items = restored

    def open_items(self) -> list[dict[str, str]]:
        """Return the list while anything on it is unfinished, else nothing."""
        items = self.items or []
        if any(item["status"] != "completed" for item in items):
            return list(items)
        return []

    def active_doing(self) -> str | None:
        """Return the active display phrase for the first ``in_progress`` item, if any."""
        for item in self.items or ():
            if item.get("status") == "in_progress":
                active = str(item.get("active_form") or "").strip()
                content = str(item.get("content") or "").strip()
                if active or content:
                    return active or content
        return None


def build_todo_tool(ctx: ToolContext, schemas: dict[str, dict[str, Any]]) -> list[AgentTool]:
    async def todo_write(args: dict[str, Any], call: ToolCallInfo) -> str:
        del call
        todos = ctx.todos.write(list(args["todos"]))
        counts = {status: sum(1 for todo in todos if todo["status"] == status) for status in STATUSES}
        return (
            f"Updated todo list: {counts['pending']} pending, {counts['in_progress']} in progress, "
            f"{counts['completed']} completed."
        )

    return [define_tool(schemas["todo_write"], todo_write)]
