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

"""The rows of the sessions, as the agency lists them (``GET /console/sessions``).

Those at work and in use are the ones of the board (``Board.view``: every
project's leader and the members in use, the sessions of one commission in
use, the task agents they started, their copies); those put away are the
shelved ones (``NekoPowerHost.library``). Each row is a card of one of those,
with what the journal says of the session besides (``Journal.standing``) and
how new it is (``rev``: the latest row of ``events`` of it, of what was filed
in it, or of a change of state of a task agent that started).

Read from the ledger, the board and the journal; no model is asked.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from typing import Any

# The states of a card a row says in other words: what a git worktree has to do with it is
# told by ``unlanded`` (``board.STATES``).
_STATE: dict[str, str] = {"landing": "working", "resolving": "working", "held": "idle", "unlanded": "idle"}
_UNLANDED: frozenset[str] = frozenset({"held", "unlanded"})
_ROW_STATES: frozenset[str] = frozenset({"waiting_user", "working", "compacting", "idle", "asleep"})


def _marks(conn: sqlite3.Connection, session_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Of each session: where it was copied from, how new it is, how many it started are at work, how many ask."""
    from nekopower.host.ledger import SESSION_ROWS_PREFIX

    found: dict[str, dict[str, Any]] = {}
    for start in range(0, len(session_ids), 200):
        some = session_ids[start : start + 200]
        holes = ", ".join("?" for _ in some)
        for row in conn.execute(
            "SELECT s.id, s.parent_id, s.forked_from, s.read_cursor, "
            "(SELECT COALESCE(MAX(e.rowid), 0) FROM commissions c JOIN events e ON e.commission_id = c.id "
            " WHERE c.session_id = s.id) AS own, "
            "(SELECT COALESCE(MAX(e.rowid), 0) FROM events e WHERE e.commission_id = ? || s.id) AS itself, "
            "(SELECT COALESCE(MAX(e.rowid), 0) FROM commissions c JOIN commissions k ON k.parent_id = c.id "
            " JOIN events e ON e.commission_id = k.id WHERE c.session_id = s.id AND e.type = 'status') AS started, "
            "(SELECT COUNT(*) FROM commissions c JOIN commissions k ON k.parent_id = c.id "
            " WHERE c.session_id = s.id AND k.status IN ('queued', 'working', 'waiting_user')) AS running, "
            "(SELECT COUNT(*) FROM commissions c WHERE c.session_id = s.id AND c.status = 'waiting_user') AS asking "
            f"FROM sessions s WHERE s.id IN ({holes})",
            [SESSION_ROWS_PREFIX, *some],
        ):
            found[str(row["id"])] = {
                "parent_id": row["parent_id"],
                "forked_from": row["forked_from"],
                "rev": max(int(row["own"] or 0), int(row["itself"] or 0), int(row["started"] or 0)),
                "subagents_running": int(row["running"] or 0),
                "asks_behind": max(0, int(row["asking"] or 0) - 1),
            }
    return found


async def _commission_of(host: Any, session_id: str, card_commission: dict[str, Any] | None) -> dict[str, Any] | None:
    """The commission a row tells of: the one in hand, else the one it had last; with what it is stuck on."""
    if card_commission is not None:
        commission = await host.ledger.get(card_commission["id"])
        told = {key: card_commission.get(key) for key in ("id", "title", "status", "started_at")}
    else:
        commission = await host.ledger.last_commission(session_id)
        if commission is None:
            return None
        told = {
            "id": commission.id, "title": commission.title,
            "status": "resting" if commission.resting else commission.status, "started_at": commission.started_at,
        }
    stuck = None
    if commission is not None and commission.status == "blocked":
        stuck = await host.task_agents.stuck_on_runtime(commission)
    told["stuck_on_runtime"] = stuck
    # Which run of it this is: a stop that names it stops this one and no later (``Ledger.run_of``).
    told["run"] = await host.ledger.run_of(told["id"])
    return told


def _row(card: dict[str, Any], project: str | None, marks: dict[str, Any], standing: dict[str, Any], *, archived: bool) -> dict[str, Any]:
    state = str(card.get("state") or "asleep")
    commission = card.get("_commission")
    return {
        "id": card["id"],
        "rev": marks.get("rev", 0),
        "name": card.get("name") or "",
        "runtime": card.get("runtime") or "builtin",
        "preset": card.get("preset") or "",
        "avatar": card.get("avatar") or card.get("preset") or "general",
        "label": card.get("label") or "",
        "title": card.get("title") or "",
        "leader": bool(card.get("leader")),
        "project": project,
        "parent_id": marks.get("parent_id"),
        "forked_from": marks.get("forked_from"),
        "lanlan_name": card.get("lanlan_name"),
        "state": _STATE.get(state, state) if _STATE.get(state, state) in _ROW_STATES else "asleep",
        "subagents_running": marks.get("subagents_running", 0),
        "unread": bool(standing.get("unread")),
        "last_failed": bool(standing.get("last_failed")),
        "unlanded": state in _UNLANDED,
        "archived": archived,
        "last_active_at": card.get("last_active_at") or 0,
        "doing": card.get("doing") or standing.get("said") or "",
        "commission": commission,
        "ask": (card.get("commission") or {}).get("ask"),
        "asks_behind": marks.get("asks_behind", 0),
        "workdir": card.get("workdir"),
        "model": card.get("model"),
        "cursor": standing.get("cursor", 0),
        "read_cursor": standing.get("read_cursor", 0),
    }


async def _rows_of(host: Any, cards: list[tuple[dict[str, Any], str | None]], *, archived: bool) -> list[dict[str, Any]]:
    ids = [card["id"] for card, _project in cards]
    if not ids:
        return []
    marks = await host.ledger.run(lambda conn: _marks(conn, ids))
    standing = await host.journal.standing(ids)
    rows = []
    for card, project in cards:
        card = dict(card)
        card["_commission"] = await _commission_of(host, card["id"], card.get("commission"))
        rows.append(_row(card, project, marks.get(card["id"], {}), standing.get(card["id"], {}), archived=archived))
    return rows


def _board_cards(board: dict[str, Any]) -> list[tuple[dict[str, Any], str | None]]:
    from nekopower.host.paths import DEFAULT_PROJECT

    cards: list[tuple[dict[str, Any], str | None]] = []
    seen: set[str] = set()
    for project in board.get("projects") or ():
        name = project.get("name")
        for card in project.get("members") or ():
            if card["id"] not in seen:
                seen.add(card["id"])
                cards.append((card, None if name == DEFAULT_PROJECT else name))
    for card in board.get("loose") or ():
        if card["id"] not in seen:
            seen.add(card["id"])
            cards.append((card, None))
    return cards


def _shelved_cards(listed: dict[str, Any]) -> list[tuple[dict[str, Any], str | None]]:
    from nekopower.host.paths import DEFAULT_PROJECT

    cards = []
    for item in listed.get("familiars") or ():
        project = item.get("project")
        cards.append(
            (
                {
                    "id": item["session_id"], "name": item.get("name"), "runtime": None, "preset": item.get("preset"),
                    "avatar": item.get("avatar"), "label": item.get("label"), "title": item.get("title"),
                    "leader": item.get("kind") == "project", "lanlan_name": item.get("lanlan_name"), "state": "asleep",
                    "last_active_at": item.get("last_active_at"), "doing": "", "commission": None,
                    "workdir": None, "model": None,
                },
                None if not project or project == DEFAULT_PROJECT else project,
            )
        )
    return cards


async def listing(host: Any, *, archived: bool, before: int | None = None) -> dict[str, Any]:
    """Return ``{"sessions", "next", "cursor"}``: a page of the rows of the sessions at work and in use, or put away.

    ``cursor`` is the last row of ``events`` when it was read (read first:
    whatever changes after it is told after it). Those put away come a page
    at a time, the ones put away last first: ``next`` is the ``before`` of
    the next page, counting down what is left; None at the end.
    """
    from config.nekopower_settings import LIBRARY_PAGE_MAX_ROWS

    cursor = await host.ledger.run(
        lambda conn: int(conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0])
    )
    if not archived:
        board = await host.board(None, None, None)
        return {"sessions": await _rows_of(host, _board_cards(board), archived=False), "next": None, "cursor": cursor}
    first = await host.library(limit=LIBRARY_PAGE_MAX_ROWS, offset=0)
    total = int(first.get("total") or 0)
    offset = max(0, total - int(before)) if before is not None else 0
    listed = first if offset == 0 else await host.library(limit=LIBRARY_PAGE_MAX_ROWS, offset=offset)
    cards = _shelved_cards(listed)
    left = total - offset - len(cards)
    return {
        "sessions": await _rows_of(host, cards, archived=True),
        "next": left if left > 0 and len(cards) > 0 else None,
        "cursor": cursor,
    }


async def rows(host: Any, session_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Return the rows of the sessions named, by id: of the board, or put away. One shown in neither is left out."""
    from config.nekopower_settings import LIBRARY_PAGE_MAX_ROWS

    wanted = set(session_ids)
    if not wanted:
        return {}
    board = await host.board(None, None, None)
    cards = [(card, project) for card, project in _board_cards(board) if card["id"] in wanted]
    found = {row["id"]: row for row in await _rows_of(host, cards, archived=False)}
    rest = wanted - set(found)
    if rest:
        listed = await host.library(limit=LIBRARY_PAGE_MAX_ROWS, offset=0)
        shelved = [(card, project) for card, project in _shelved_cards(listed) if card["id"] in rest]
        found.update({row["id"]: row for row in await _rows_of(host, shelved, archived=True)})
    return found
