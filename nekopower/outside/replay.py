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

"""The history of a session, sent as ACP updates (``session/load``, ``_session/read``), read as turns.

An update says nothing of turns: one begins with what the user said and
goes on to the next thing the user says. What is there of a time is what an
agent adds of itself (``_meta.timestamp``, which Qwen Code does); the
protocol has none.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from typing import Any

from nekopower.outside.types import Item, Reading, Turn, seconds


def _time_of(update: Mapping[str, Any]) -> float | None:
    meta = update.get("_meta")
    return seconds(meta.get("timestamp")) if isinstance(meta, Mapping) else None


class _Turns:
    def __init__(self) -> None:
        self.turns: list[Turn] = []
        self._items: list[dict[str, Any]] = []
        self._calls: dict[str, dict[str, Any]] = {}
        self._said = 0
        # How often each key was given: a key is told apart from an earlier one like it by its number.
        self._seen: dict[str, int] = {}

    def _key(self, wanted: str) -> str:
        count = self._seen[wanted] = self._seen.get(wanted, 0) + 1
        return wanted if count == 1 else f"{wanted}#{count}"

    def _close(self) -> None:
        if not self._items:
            return
        items = tuple(self._made(item) for item in self._items)
        said = "\n\n".join(item.text for item in items if item.type == "user")
        # By what was said where the agent numbers nothing: the same each time it is read.
        named = self._items[0]["message"] or "t:" + hashlib.sha256(said.encode("utf-8", "replace")).hexdigest()[:16]
        times = [item.at for item in items if item.at is not None]
        self.turns.append(Turn(
            key=self._key(f"turn:{named}"), items=items, at=times[0] if times else None,
            ended_at=times[-1] if times else None,
        ))
        self._items, self._calls = [], {}

    @staticmethod
    def _made(item: dict[str, Any]) -> Item:
        if item["type"] != "tool":
            return Item(key=item["key"], type=item["type"], text=item["text"], at=item["at"], steps=tuple(item.get("steps", ())))
        from nekopower.acp import updates
        from nekopower.acp.permissions import host_name_of

        facts = item["facts"]
        whole = {"content": facts.content or [], "rawOutput": facts.raw_output}
        status = item["status"]
        return Item(
            key=item["key"], type="tool", at=item["at"], tool=host_name_of(facts, "host", ()),
            tool_kind=updates.tool_kind(facts.kind), title=facts.title, args=updates.tool_arguments(facts.raw_input),
            state="ok" if status == "completed" else "failed" if status == "failed" else "stopped",
            result=updates.tool_text(whole) or _plain(facts.raw_output),
            files=tuple(updates.files_of(whole, facts.kind)), exit_code=updates.exit_code_of(facts.raw_output),
        )

    def _text(self, kind: str, update: Mapping[str, Any]) -> None:
        from nekopower.acp import updates

        text = updates.chunk_text(update)
        if not text:
            return
        message = str(update.get("messageId") or "")
        before = self._items[-1] if self._items else None
        if before is not None and before["type"] == kind and before["message"] == message:
            before["text"] += text
            return
        if kind == "user" and any(item["type"] != "user" for item in self._items):
            self._close()
        elif kind != "user" and not self._items and not self.turns:
            # Something said before the user said anything: a turn all the same.
            pass
        self._items.append({
            "type": kind, "text": text, "message": message, "at": _time_of(update),
            "key": f"{kind}:{len(self._items)}",
        })

    def take(self, update: Mapping[str, Any]) -> None:
        from nekopower.acp import updates

        kind = update.get("sessionUpdate")
        if kind == "user_message_chunk":
            self._text("user", update)
        elif kind == "agent_message_chunk":
            self._text("reply", update)
        elif kind == "agent_thought_chunk":
            self._text("thinking", update)
        elif kind in ("tool_call", "tool_call_update"):
            self._call(update)
        elif kind in ("plan", "plan_update"):
            changed = updates.plan_update(update)
            if changed is not None and changed[1]:
                self._items.append({
                    "type": "plan", "text": "", "message": "", "at": _time_of(update), "steps": changed[1],
                    "key": f"plan:{len(self._items)}",
                })

    def _call(self, update: Mapping[str, Any]) -> None:
        from nekopower.acp.permissions import CallFacts

        call_id = str(update.get("toolCallId") or "")
        if not call_id:
            return
        call = self._calls.get(call_id)
        if call is None:
            call = self._calls[call_id] = {
                "type": "tool", "facts": CallFacts(), "status": "", "message": "", "at": _time_of(update),
                "key": self._key(call_id),
            }
            self._items.append(call)
        call["facts"].merge(update)
        if isinstance(update.get("status"), str):
            call["status"] = update["status"]


def _plain(value: Any) -> str:
    """What a call gave back, where it shows nothing of itself."""
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        for name in ("output", "stdout", "text", "content", "result"):
            if isinstance(value.get(name), str) and value[name].strip():
                return value[name]
    return ""


def turns_of(sent: Iterable[Mapping[str, Any]], *, cut: bool = False) -> Reading:
    """Return the turns that a history sent as updates comes to."""
    made = _Turns()
    for update in sent:
        made.take(update)
    made._close()
    return Reading(turns=tuple(made.turns), cut=cut)
