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

"""Codex: its App Server, which the ACP adapter the user installed starts (``codex-acp cli app-server``).

Not over ACP: the App Server tells more (archived ones, when each thing was
said), and asks for no sign-in to list and read. What it is asked is in
its own documents (``codex-rs/app-server/README.md``); tried with Codex
0.179.0 on 2026-12-24, cut off from the network.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from nekopower.outside.talk import RpcTalk, _begun
from nekopower.outside.types import Abilities, Item, Listed, Listing, OutsideRefused, Place, Reading, Turn, Way, seconds

# Where a thread began: those of a person at a program of theirs. Not the ones another thread started, a
# review, or a run of ``codex exec`` in a script.
_SOURCES = ("cli", "vscode", "appServer", "unknown")
_PAGE = 100
_ENDS = {"completed": "done", "interrupted": "stopped", "failed": "failed", "inProgress": None}
_CHANGES = {"add": "added", "delete": "deleted", "update": "modified"}


class CodexWay(Way):
    kind = "codex"
    tried = True
    home_variable, home_folder = "CODEX_HOME", "~/.codex"
    abilities = Abilities(
        lists="all", reads_quietly=True, timed=True, renames=True, archives=True, deletes="with_children",
        needs_folder=False, shares="links",
    )
    shared_folders = ("sessions", "archived_sessions")

    def _server(self, place: Place):
        async def greet(talk: RpcTalk) -> None:
            await talk.ask("initialize", {
                "clientInfo": {"name": "nekopower", "version": "1"}, "capabilities": {"experimentalApi": True},
            })
            talk.tell("initialized", {})

        async def begin() -> RpcTalk:
            return await _begun(
                RpcTalk(), [*place.command, "cli", "app-server"], str(Path.home()), place.environment, greet,
            )

        return self.talks.talk(place, "app-server", begin)

    async def list(
        self, place: Place, *, since: float | None, limit: int, folders: Sequence[str], archived: bool,
    ) -> Listing:
        rows: list[Listed] = []
        async with self._server(place) as server:
            whole = await self._page_through(server, rows, since, limit, False)
            if archived:
                whole = await self._page_through(server, rows, since, limit, True) and whole
                rows.sort(key=lambda listed: listed.updated_at or 0.0, reverse=True)
        if limit and len(rows) > limit:
            rows, whole = rows[:limit], False
        return Listing(rows=tuple(rows), whole=whole)

    async def _page_through(self, server: Any, rows: list[Listed], since: float | None, limit: int, archived: bool) -> bool:
        """Add its sessions, the one last in use first, to ``rows``; returns whether all that were asked for are among them."""
        try:
            told, whole = await self._sorted_by("recency_at", server, since, limit, archived)
        except OutsideRefused as refused:
            if refused.code not in ("gone", "failed"):
                raise
            # One that does not know of that yet: by when each was changed last.
            told, whole = await self._sorted_by("updated_at", server, since, limit, archived)
        rows.extend(told)
        return whole

    async def _sorted_by(
        self, order: str, server: Any, since: float | None, limit: int, archived: bool,
    ) -> tuple[list[Listed], bool]:
        cursor: str | None = None
        told: list[Listed] = []
        while True:
            answer = await server.ask("thread/list", {
                "limit": _PAGE, "sourceKinds": list(_SOURCES), "modelProviders": [], "archived": archived,
                # Left to itself it goes by when they were begun: an old one that is in use still would come late.
                "sortKey": order, "sortDirection": "desc", **({"cursor": cursor} if cursor else {}),
            }, timeout=120.0)
            threads = answer.get("data")
            if not isinstance(threads, list):
                # Not a list with nothing in it: whatever it has would be taken for gone.
                raise OutsideRefused("failed", "thread/list: no list")
            page = [listed for thread in threads if (listed := _listed(thread, archived)) is not None]
            fresh = [listed for listed in page if since is None or listed.updated_at is None or listed.updated_at >= since]
            told.extend(fresh)
            if limit and len(told) >= limit:
                return told[:limit], False
            before, cursor = cursor, answer.get("nextCursor")
            if cursor and cursor == before:
                # The same place again would go on for ever, and what comes after it is not told.
                return told, False
            if not cursor or (page and not fresh):
                # The rest are older than all of this page.
                return told, True

    async def _about(self, server: Any, method: str, listed: Listed, **what: Any) -> Any:
        """Ask something about a session, and find out whether that is why where it is refused: it is not said in a code."""
        try:
            return await server.ask(method, {"threadId": listed.foreign_id, **what}, timeout=120.0)
        except OutsideRefused as refused:
            if refused.code != "failed":
                raise
            there: list[Listed] = []
            for archived in (False, True):
                await self._page_through(server, there, None, 0, archived)
            if any(row.foreign_id == listed.foreign_id for row in there):
                raise
            raise OutsideRefused("gone", refused.detail) from refused

    async def stamp(self, place: Place, listed: Listed) -> str | None:
        async with self._server(place) as server:
            answer = await self._about(server, "thread/read", listed, includeTurns=False)
        thread = answer.get("thread") or {}
        return f"{thread.get('updatedAt')}:{(thread.get('status') or {}).get('type')}"

    async def read(self, place: Place, listed: Listed) -> Reading:
        async with self._server(place) as server:
            answer = await self._about(server, "thread/read", listed, includeTurns=True)
        turns = (answer.get("thread") or {}).get("turns") or []
        return Reading(turns=tuple(_turn(turn) for turn in turns if isinstance(turn, Mapping) and turn.get("id")))

    async def rename(self, place: Place, listed: Listed, title: str) -> None:
        async with self._server(place) as server:
            await self._about(server, "thread/name/set", listed, name=title)

    async def archive(self, place: Place, listed: Listed, on: bool) -> None:
        async with self._server(place) as server:
            await self._about(server, "thread/archive" if on else "thread/unarchive", listed)

    async def delete(self, place: Place, listed: Listed) -> None:
        async with self._server(place) as server:
            try:
                await self._about(server, "thread/delete", listed)
            except OutsideRefused as refused:
                if refused.code != "gone":
                    raise


def _listed(thread: Any, archived: bool) -> Listed | None:
    if not isinstance(thread, Mapping) or not isinstance(thread.get("id"), str) or thread.get("ephemeral"):
        return None
    preview = thread.get("preview")
    return Listed(
        foreign_id=thread["id"], title=str(thread.get("name") or ""), workdir=str(thread.get("cwd") or ""),
        created_at=seconds(thread.get("createdAt")),
        updated_at=seconds(thread.get("recencyAt")) or seconds(thread.get("updatedAt")),
        archived=archived, first_words=" ".join(str(preview or "").split())[:300],
    )


def _turn(turn: Mapping[str, Any]) -> Turn:
    began = seconds(turn.get("startedAt"))
    status = str(turn.get("status") or "completed")
    error = turn.get("error")
    items = []
    for item in turn.get("items") or []:
        made = _item(item, began, over=status != "inProgress") if isinstance(item, Mapping) else None
        if made is not None:
            items.append(made)
    return Turn(
        key=str(turn["id"]), items=tuple(items), at=began, ended_at=seconds(turn.get("completedAt")),
        end=_ENDS.get(status, "done"), error=str(error.get("message") or "") if isinstance(error, Mapping) else "",
    )


def _said(content: Any) -> str:
    parts = []
    for piece in content if isinstance(content, list) else []:
        if not isinstance(piece, Mapping):
            continue
        if piece.get("type") == "text":
            parts.append(str(piece.get("text") or ""))
        elif piece.get("type") in ("skill", "mention"):
            parts.append(f"@{piece.get('name') or piece.get('path') or ''}")
        elif piece.get("type") in ("localImage", "localAudio"):
            parts.append(f"[{piece.get('path') or ''}]")
        elif piece.get("type") in ("image", "audio"):
            parts.append(f"[{piece['type']}]")
    return "\n".join(part for part in parts if part)


def _state(item: Mapping[str, Any], over: bool) -> Any:
    status = item.get("status")
    if status == "inProgress":
        return "stopped" if over else "running"
    return "failed" if status in ("failed", "declined") else "ok"


def _item(item: Mapping[str, Any], began: float | None, *, over: bool) -> Item | None:
    kind, key = item.get("type"), str(item.get("id") or "")
    if not key:
        return None
    at = seconds(item.get("startedAtMs")) or seconds(item.get("completedAtMs")) or began
    if kind == "userMessage":
        return Item(key=key, type="user", text=_said(item.get("content")), at=at)
    if kind == "agentMessage":
        return Item(key=key, type="reply", text=str(item.get("text") or ""), at=at)
    if kind == "reasoning":
        text = "\n\n".join(str(part) for part in (item.get("summary") or item.get("content") or []))
        return Item(key=key, type="thinking", text=text, at=at) if text.strip() else None
    if kind == "plan":
        return Item(key=key, type="reply", text=str(item.get("text") or ""), at=at)
    if kind == "contextCompaction":
        return Item(key=key, type="compacted", at=at)
    if kind == "commandExecution":
        code = item.get("exitCode")
        return Item(
            key=key, type="tool", at=at, tool="shell", tool_kind="shell",
            args={"command": str(item.get("command") or ""), "cwd": str(item.get("cwd") or "")},
            state=_state(item, over), result=str(item.get("aggregatedOutput") or ""),
            exit_code=code if type(code) is int else None,
        )
    if kind == "fileChange":
        files = tuple(_file(change) for change in item.get("changes") or [] if isinstance(change, Mapping) and change.get("path"))
        return Item(
            key=key, type="tool", at=at, tool="edit", tool_kind="edit", title=", ".join(entry["path"] for entry in files)[:300],
            state=_state(item, over), files=files,
        )
    if kind in ("mcpToolCall", "dynamicToolCall"):
        where = str(item.get("server") or item.get("namespace") or "")
        failure = item.get("error")
        arguments = item.get("arguments")
        return Item(
            key=key, type="tool", at=at, tool="__".join(part for part in ("mcp", where, str(item.get("tool") or "")) if part),
            tool_kind="plugin", args=dict(arguments) if isinstance(arguments, Mapping) else {}, state=_state(item, over),
            result=str(failure.get("message") or "") if isinstance(failure, Mapping)
            else _given_back((item.get("result") or {}).get("content") if isinstance(item.get("result"), Mapping) else item.get("contentItems")),
        )
    if kind == "webSearch":
        return Item(key=key, type="tool", at=at, tool="web_search", tool_kind="web", args={"query": str(item.get("query") or "")})
    if kind == "collabAgentToolCall":
        return Item(
            key=key, type="tool", at=at, tool="subagent", tool_kind="agent", args={"prompt": str(item.get("prompt") or "")},
            title=str(item.get("tool") or ""), state=_state(item, over),
        )
    if kind == "imageView":
        return Item(key=key, type="tool", at=at, tool="read", tool_kind="read", args={"path": str(item.get("path") or "")})
    if kind in ("enteredReviewMode", "exitedReviewMode"):
        return Item(key=key, type="notice", text=str(item.get("review") or ""), at=at) if item.get("review") else None
    # What a hook put in, a pause, a picture it made: of the program's own doing.
    return None


def _given_back(content: Any) -> str:
    return "\n".join(
        str(part.get("text")) for part in content if isinstance(part, Mapping) and isinstance(part.get("text"), str)
    ) if isinstance(content, list) else ""


def _file(change: Mapping[str, Any]) -> dict[str, Any]:
    kind = change.get("kind")
    patch = str(change.get("diff") or "")
    body = [line for line in patch.splitlines() if not line.startswith(("+++", "---", "@@"))]
    status = _CHANGES.get(str(kind.get("type") if isinstance(kind, Mapping) else kind), "modified")
    whole = status in ("added", "deleted") and not patch.lstrip().startswith(("@@", "---", "diff "))
    # Of a file that is new or gone it tells the text, and no difference.
    lines = len(patch.splitlines()) if whole else 0
    return {
        "path": str(change["path"]), "status": status,
        "added": lines if whole and status == "added" else sum(1 for line in body if line.startswith("+")) if not whole else 0,
        "deleted": lines if whole and status == "deleted" else sum(1 for line in body if line.startswith("-")) if not whole else 0,
        "patch": None if whole else patch[:200_000] or None,
    }
