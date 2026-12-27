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

"""Claude Code: the ACP adapter the user installed (``claude-agent-acp``), which reads its records by itself.

Listing and reading ask for no sign-in and start no Claude Code. A session
is read with ``_session/read``, which the adapter adds to ACP: opening it
(``session/load``) writes into its record and makes it the latest in the
user's own list. Tried with claude-agent-acp 0.119.2 on 2026-12-24.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from nekopower.outside.replay import turns_of
from nekopower.outside.types import Abilities, Listed, Listing, OutsideRefused, Place, Reading, Way, seconds


class ClaudeWay(Way):
    kind = "claude-code"
    tried = True
    home_variable, home_folder = "CLAUDE_CONFIG_DIR", "~/.claude"
    abilities = Abilities(
        lists="all", reads_quietly=True, timed=False, renames=True, archives=False, deletes="with_children",
        needs_folder=False, shares="links",
    )
    shared_folders = ("projects", "file-history", "todos", "plans")

    async def list(
        self, place: Place, *, since: float | None, limit: int, folders: Sequence[str], archived: bool,
    ) -> Listing:
        rows: list[Listed] = []
        async with self.talks.acp(place, ()) as talk:
            async for item in talk.sessions(limit=limit + 1 if limit else 0, since=since):
                listed = listed_of(item)
                if listed is not None:
                    rows.append(listed)
        return Listing(rows=tuple(rows[:limit] if limit else rows), whole=not limit or len(rows) <= limit)

    async def stamp(self, place: Place, listed: Listed) -> str | None:
        async with self.talks.acp(place, ()) as talk:
            async for item in talk.sessions(cwd=listed.workdir or None):
                if item.get("sessionId") == listed.foreign_id:
                    return str(item.get("updatedAt") or "")
        raise OutsideRefused("gone")

    async def read(self, place: Place, listed: Listed) -> Reading:
        async with self.talks.acp(place, ()) as talk:
            sent = await talk.replayed("_session/read", {"sessionId": listed.foreign_id, "cwd": listed.workdir})
        return turns_of(sent)

    async def rename(self, place: Place, listed: Listed, title: str) -> None:
        async with self.talks.acp(place, ()) as talk:
            await talk.ask("session/set_title", {"sessionId": listed.foreign_id, "title": title, "cwd": listed.workdir})

    async def delete(self, place: Place, listed: Listed) -> None:
        async with self.talks.acp(place, ()) as talk:
            try:
                await talk.ask("session/delete", {"sessionId": listed.foreign_id, "cwd": listed.workdir})
            except OutsideRefused as refused:
                if refused.code != "gone":
                    raise


def listed_of(item: Mapping) -> Listed | None:
    """Return a session as ``session/list`` tells it."""
    if not isinstance(item.get("sessionId"), str) or not item["sessionId"]:
        return None
    return Listed(
        foreign_id=item["sessionId"], title=str(item.get("title") or ""), workdir=str(item.get("cwd") or ""),
        updated_at=seconds(item.get("updatedAt")),
    )
