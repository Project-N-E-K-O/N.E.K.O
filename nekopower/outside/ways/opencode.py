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

"""OpenCode: its own service for the list and what is done with it, its own command for what was said.

``opencode serve`` is started on a port of its own, on this computer only
and with a password made for it. A session is read with ``opencode session
export``: opening it over ACP fails where its folder is gone, and tells no
times. Sessions and sign-in are in one database, which only OpenCode itself
opens. Tried with OpenCode 2.6.7 on 2026-12-24.
"""

from __future__ import annotations

import base64
import json
import re
import secrets
import time
from collections.abc import Mapping, Sequence
from typing import Any

from nekopower.outside.talk import HttpTalk, checked_id, served
from nekopower.outside.types import Abilities, Item, Listed, Listing, OutsideRefused, Place, Reading, Turn, Way, seconds, silent_for

_PAGE = 100
# A turn nothing was written of for so long, in seconds, was cut off. A single command may take a while.
_SILENT_SECONDS = 1800.0
_ADDRESS = re.compile(r"listening on (http://[^\s]+)")
_KINDS = {
    "read": "read", "grep": "search", "glob": "search", "list": "search", "edit": "edit", "patch": "edit", "apply_patch": "edit",
    "multiedit": "edit", "write": "write", "bash": "shell", "shell": "shell", "webfetch": "web", "websearch": "web",
    "task": "agent", "todowrite": "todo", "todoread": "todo", "question": "ask",
}
_ENDS = {"error": "failed", "failed": "failed", "interrupted": "stopped", "aborted": "stopped", "cancelled": "stopped"}


class OpenCodeWay(Way):
    kind = "opencode"
    tried = True
    home_variable, home_folder = "XDG_DATA_HOME", "~/.local/share"
    abilities = Abilities(
        lists="all", reads_quietly=True, timed=True, renames=True, archives=True, deletes="with_children", needs_folder=True,
    )

    def _service(self, place: Place):
        async def begin() -> HttpTalk:
            password = secrets.token_urlsafe(24)
            said = base64.b64encode(f"opencode:{password}".encode()).decode()

            def ready(line: str) -> tuple[str, Mapping[str, str]] | None:
                found = _ADDRESS.search(line)
                return (found.group(1), {"Authorization": f"Basic {said}"}) if found else None

            return await served(
                place, ("serve", "--port", "0", "--hostname", "127.0.0.1"), ready=ready,
                environment={**place.environment, "OPENCODE_SERVER_PASSWORD": password},
            )

        return self.talks.talk(place, "serve", begin)

    async def list(
        self, place: Place, *, since: float | None, limit: int, folders: Sequence[str], archived: bool,
    ) -> Listing:
        rows: list[Listed] = []
        cursor = ""
        async with self._service(place) as service:
            while True:
                asked = {"cursor": cursor} if cursor else {} if archived else {"archived": "false"}
                answer = await service.ask("GET", "/api/session", params={"limit": _PAGE, **asked})
                page = answer.get("data") if isinstance(answer, Mapping) else None
                if not isinstance(page, list):
                    # Not a list with nothing in it: whatever it has would be taken for gone.
                    raise OutsideRefused("failed", "/api/session: no list")
                for item in page:
                    listed = _listed(item)
                    if listed is None:
                        continue
                    if since is not None and listed.updated_at is not None and listed.updated_at < since:
                        # The latest come first.
                        return Listing(rows=tuple(rows))
                    if limit and len(rows) >= limit:
                        return Listing(rows=tuple(rows), whole=False)
                    rows.append(listed)
                after = answer.get("cursor") if isinstance(answer, Mapping) else None
                after = after.get("next") if isinstance(after, Mapping) else after
                if not page or not isinstance(after, str) or not after:
                    return Listing(rows=tuple(rows))
                if after == cursor:
                    # The same place again would go on for ever, and what comes after it is not told.
                    return Listing(rows=tuple(rows), whole=False)
                cursor = after

    async def stamp(self, place: Place, listed: Listed) -> str | None:
        async with self._service(place) as service:
            answer = await service.ask("GET", f"/api/session/{checked_id(listed.foreign_id)}")
        session = answer.get("data", answer) if isinstance(answer, Mapping) else {}
        times = session.get("time") if isinstance(session, Mapping) else None
        if not isinstance(times, Mapping):
            return None
        return f"{times.get('updated')}:{times.get('idle')}:{silent_for(seconds(times.get('updated')), _SILENT_SECONDS)}"

    async def read(self, place: Place, listed: Listed) -> Reading:
        try:
            said = await self.talks.run(place, ("session", "export", checked_id(listed.foreign_id)), timeout=180.0)
        except OutsideRefused as refused:
            if refused.code == "failed":
                # The command fails alike for any reason. Asked for by its id, one that is not there is said to be gone.
                await self.stamp(place, listed)
            raise
        try:
            # What it says besides (that it is exporting) is on the other stream.
            value = json.loads(said[said.index("{"):])
        except ValueError as exc:
            raise OutsideRefused("gone" if "not found" in said.lower() else "failed", said[:300]) from exc
        return Reading(turns=tuple(turns_in(value.get("messages") if isinstance(value, Mapping) else None)))

    async def rename(self, place: Place, listed: Listed, title: str) -> None:
        await self._change(place, listed, {"title": title})

    async def archive(self, place: Place, listed: Listed, on: bool) -> None:
        await self._change(place, listed, {"archived": on})

    async def _change(self, place: Place, listed: Listed, what: Mapping[str, Any]) -> None:
        async with self._service(place) as service:
            await service.ask("PATCH", f"/api/session/{checked_id(listed.foreign_id)}", body=dict(what))

    async def delete(self, place: Place, listed: Listed) -> None:
        async with self._service(place) as service:
            try:
                await service.ask("DELETE", f"/api/session/{checked_id(listed.foreign_id)}")
            except OutsideRefused as refused:
                if refused.code != "gone":
                    raise


def _listed(item: Any) -> Listed | None:
    if not isinstance(item, Mapping) or not isinstance(item.get("id"), str) or item.get("parentID"):
        # One another session started is part of that one.
        return None
    times = item.get("time")
    times = times if isinstance(times, Mapping) else {}
    where = item.get("location")
    folder = where.get("directory") if isinstance(where, Mapping) else item.get("directory")
    return Listed(
        foreign_id=item["id"], title=str(item.get("title") or ""), workdir=str(folder or ""),
        created_at=seconds(times.get("created")), updated_at=seconds(times.get("updated")) or seconds(times.get("created")),
        archived=bool(times.get("archived") or item.get("archived")),
    )


def turns_in(messages: Any, *, now: float | None = None) -> list[Turn]:
    """Return the turns of an export: each begins with what the user said, and is over once it says it is idle.

    One that does not say so is under way, unless nothing was written of it
    for a good while: then its program went in the middle of it.
    """
    turns: list[Turn] = []
    held: list[Mapping[str, Any]] = []

    def close(end: Any) -> None:
        if held:
            turns.append(_turn(list(held), end))
            held.clear()

    for message in messages if isinstance(messages, list) else []:
        if not isinstance(message, Mapping) or not isinstance(message.get("id"), str):
            continue
        kind = message.get("type") or message.get("role")
        if kind == "user" and any(item.get("type") != "user" for item in held):
            close("done")
        if kind == "idle":
            outcome = str(message.get("outcome") or "")
            close(_ENDS.get(outcome, "done"))
            continue
        held.append(message)
    # Nothing says it is over: it is under way, unless its last words say otherwise.
    last = max((at for message in held for name in ("created", "completed") if (at := _at(message, name)) is not None), default=None)
    cut_off = last is not None and (time.time() if now is None else now) - last > _SILENT_SECONDS
    close("done" if held and held[-1].get("finish") in ("stop", "end_turn") else "stopped" if cut_off else None)
    return turns


def _at(message: Mapping[str, Any], name: str = "created") -> float | None:
    times = message.get("time")
    return seconds(times.get(name)) if isinstance(times, Mapping) else None


def _turn(messages: list[Mapping[str, Any]], end: Any) -> Turn:
    items: list[Item] = []
    error = ""
    for message in messages:
        key, at = message["id"], _at(message)
        kind = message.get("type")
        if kind == "user":
            files = [str(file.get("name") or file.get("uri") or "") for file in message.get("files") or [] if isinstance(file, Mapping)]
            text = "\n".join([str(message.get("text") or ""), *(f"[{name}]" for name in files if name)]).strip()
            items.append(Item(key=key, type="user", text=text, at=at))
        elif kind == "compaction":
            items.append(Item(key=key, type="compacted", at=at, text=str(message.get("summary") or "")))
        elif kind == "assistant":
            for index, part in enumerate(message.get("content") or []):
                made = _part(part, f"{key}:{index}", at, over=end is not None) if isinstance(part, Mapping) else None
                if made is not None:
                    items.append(made)
            failure = message.get("error")
            if isinstance(failure, Mapping):
                error = str(failure.get("message") or failure.get("type") or "")
    return Turn(
        key=messages[0]["id"], items=tuple(items), at=_at(messages[0]),
        ended_at=_at(messages[-1], "completed") or _at(messages[-1]), end=end, error=error if end == "failed" else "",
    )


def _part(part: Mapping[str, Any], key: str, at: float | None, *, over: bool) -> Item | None:
    kind = part.get("type")
    if kind in ("text", "reasoning"):
        text = str(part.get("text") or "")
        if not text.strip():
            return None
        return Item(key=key, type="reply" if kind == "text" else "thinking", text=text, at=_at(part) or at)
    if kind != "tool":
        return None
    state = part.get("state")
    state = state if isinstance(state, Mapping) else {}
    status = str(state.get("status") or "")
    name = str(part.get("name") or "tool")
    given = state.get("input")
    shown = "\n".join(
        str(piece.get("text")) for piece in state.get("content") or [] if isinstance(piece, Mapping) and isinstance(piece.get("text"), str)
    )
    failure = state.get("error")
    detail = state.get("metadata")
    code = detail.get("exit", detail.get("exitCode")) if isinstance(detail, Mapping) else None
    return Item(
        key=str(part.get("id") or key), type="tool", at=_at(part) or at, tool=name, tool_kind=_KINDS.get(name, ""),
        args=dict(given) if isinstance(given, Mapping) else {},
        state="failed" if status in ("error", "failed") else "ok" if status in ("completed", "done") else "stopped" if over else "running",
        result=shown or (str(failure.get("message") or "") if isinstance(failure, Mapping) else str(failure or "")),
        exit_code=code if type(code) is int else None,
    )
