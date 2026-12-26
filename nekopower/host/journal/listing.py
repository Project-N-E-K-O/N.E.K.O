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
use, the task agents they started, their copies), and those that take work
but are on the board no more (a session of one commission is there for three
days after its last use, and shelved after seven: ``_idle_cards``), and those
the user wants at the top though they were out of use for longer (``_pinned``); those put
away are the shelved ones (``NekoPowerHost.library``). Each row is a card of one of those,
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
# A git worktree that is still there for the user to see to: also one that waits for its pull request, and one they
# keep. Of several the first of these is told (as ``board.tree_of`` has it).
_TREE_LEFT: tuple[str, ...] = ("held", "unlanded", "pr_open", "kept")
_ROW_STATES: frozenset[str] = frozenset({"waiting_user", "working", "compacting", "idle", "asleep"})


def _marks(conn: sqlite3.Connection, session_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Of each session: where it was copied from, how new it is, how many it started are at work, how many ask, how its worktree stands."""
    from nekopower.host.ledger import SESSION_ROWS_PREFIX
    from nekopower.host.outside_records import OUTSIDE_PREFIX

    found: dict[str, dict[str, Any]] = {}
    for start in range(0, len(session_ids), 200):
        some = session_ids[start : start + 200]
        holes = ", ".join("?" for _ in some)
        for row in conn.execute(
            "SELECT s.id, s.kind, s.project, s.parent_id, s.forked_from, s.read_cursor, s.account, "
            "EXISTS (SELECT 1 FROM agents a WHERE a.session_id = s.id) AS lasts, "
            # (One the user put away is at the top of nothing until it is recalled.)
            "(SELECT a.pinned_at FROM agents a WHERE a.session_id = s.id AND a.dismissed_at IS NULL) AS pinned_at, "
            "COALESCE(NULLIF(s.runtime, ''), NULLIF(s.wanted_runtime, '')) AS runtime, "
            "(SELECT COALESCE(MAX(e.rowid), 0) FROM commissions c JOIN events e ON e.commission_id = c.id "
            " WHERE c.session_id = s.id) AS own, "
            "(SELECT COALESCE(MAX(e.rowid), 0) FROM events e WHERE e.commission_id = ? || s.id) AS itself, "
            "(SELECT COALESCE(MAX(e.rowid), 0) FROM events e WHERE e.commission_id = ? || s.id) AS outside, "
            "(SELECT COALESCE(MAX(e.rowid), 0) FROM commissions c JOIN commissions k ON k.parent_id = c.id "
            " JOIN events e ON e.commission_id = k.id WHERE c.session_id = s.id AND e.type IN ('status', 'taken_back')) AS started, "
            "(SELECT COUNT(*) FROM commissions c JOIN commissions k ON k.parent_id = c.id "
            " WHERE c.session_id = s.id AND k.status IN ('queued', 'working', 'waiting_user')) AS running, "
            "(SELECT COUNT(*) FROM commissions c WHERE c.session_id = s.id AND c.status = 'waiting_user') AS asking "
            f"FROM sessions s WHERE s.id IN ({holes})",
            [SESSION_ROWS_PREFIX, OUTSIDE_PREFIX, *some],
        ):
            found[str(row["id"])] = {
                "outside": row["kind"] == "outside",
                "project": row["project"],
                "runtime": row["runtime"],
                "account": row["account"],
                "lasts": bool(row["lasts"]),
                "pinned_at": row["pinned_at"],
                "parent_id": row["parent_id"],
                "forked_from": row["forked_from"],
                "rev": max(int(row["own"] or 0), int(row["itself"] or 0), int(row["outside"] or 0), int(row["started"] or 0)),
                "subagents_running": int(row["running"] or 0),
                "asks_behind": max(0, int(row["asking"] or 0) - 1),
                "tree": None,
            }
        # (Not of its card: only one on the board has a worktree on it.)
        for row in conn.execute(
            f"SELECT session_id, state FROM worktrees WHERE state IN ({', '.join('?' for _ in _TREE_LEFT)}) AND session_id IN ({holes})",
            [*_TREE_LEFT, *some],
        ):
            marks = found.get(str(row["session_id"]))
            if marks is not None and (marks["tree"] is None or _TREE_LEFT.index(row["state"]) < _TREE_LEFT.index(marks["tree"])):
                marks["tree"] = row["state"]
    return found


async def _commission_of(host: Any, session_id: str, card_commission: dict[str, Any] | None) -> dict[str, Any] | None:
    """The commission a row tells of: the one in hand, else the one it had last; with what it is stuck on."""
    if card_commission is not None:
        commission_id = card_commission["id"]
    else:
        last = await host.ledger.last_commission(session_id)
        if last is None:
            return None
        commission_id = last.id
    # (All of one moment, whatever it was at as the card was made.)
    commission, run, status_rev = await host.ledger.get_as_of(commission_id)
    if commission is None:
        return None
    return {
        "id": commission.id, "title": commission.title,
        "status": "resting" if commission.resting else commission.status, "started_at": commission.started_at,
        "stuck_on_runtime": await host.task_agents.stuck_on_runtime(commission) if commission.status == "blocked" else None,
        # The user handed it over in the agency: that it is over is told there, and by nobody else.
        "by_user": commission.source == "console",
        # Since which row of the ledger it stands so: that it is over is told once of each, and of none from before the page came up.
        "status_rev": status_rev,
        # Which run of it this is: a stop that names it stops this one and no later (``Ledger.run_of``).
        "run": run,
    }


def _row(card: dict[str, Any], project: str | None, marks: dict[str, Any], standing: dict[str, Any], *, archived: bool) -> dict[str, Any]:
    state = str(card.get("state") or "asleep")
    commission = card.get("_commission")
    return {
        "id": card["id"],
        "rev": marks.get("rev", 0),
        "name": card.get("name") or "",
        "runtime": card.get("runtime") or marks.get("runtime") or "builtin",
        # The account it works with there; None in a runtime that is given none, and until it is known which.
        "account": marks.get("account") or None,
        "preset": card.get("preset") or "",
        "avatar": card.get("avatar") or card.get("preset") or "general",
        "label": card.get("label") or "",
        "title": card.get("title") or "",
        "leader": bool(card.get("leader")),
        # (One of another program is a member of none, and is shown with the project whose folder it is in.)
        "project": marks.get("project") if marks.get("outside") else project,
        # It goes on in a session the user has in another program: that program has it as well.
        "outside": bool(marks.get("outside")),
        "parent_id": marks.get("parent_id"),
        "forked_from": marks.get("forked_from"),
        "lanlan_name": card.get("lanlan_name"),
        "state": _STATE.get(state, state) if _STATE.get(state, state) in _ROW_STATES else "asleep",
        "subagents_running": marks.get("subagents_running", 0),
        "unread": bool(standing.get("unread")),
        "last_failed": bool(standing.get("last_failed")),
        "unlanded": state in _UNLANDED,
        "tree": marks.get("tree"),
        # A task agent of its own, and not one another started for a part of its work, or a copy: these are in the list for a while only.
        "lasts": bool(marks.get("lasts")),
        # Since when the user wants it at the top of the list; None for one they do not. (Only one that lasts can be there.)
        "pinned_at": marks.get("pinned_at"),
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


async def _rows_of(
    host: Any, cards: list[tuple[dict[str, Any], str | None]], *, archived: bool, read_at: int
) -> list[dict[str, Any]]:
    """The rows of these cards. ``read_at``: the last row of ``events`` before the cards were read.

    A row says it is no newer than that (``rev``), whatever was written while it
    was put together: what changed meanwhile comes newer, and is not covered by
    what was read before it.
    """
    ids = [card["id"] for card, _project in cards]
    if not ids:
        return []
    # How each commission stands is read before its worktree: that the user is to see to what is in that is put down first, and that the
    # commission stands still for it after. So none is told as stuck without the changes it left.
    commissions = {card["id"]: await _commission_of(host, card["id"], card.get("commission")) for card, _project in cards}
    marks = await host.ledger.run(lambda conn: _marks(conn, ids))
    for found in marks.values():
        found["rev"] = min(found["rev"], read_at)
    standing = await host.journal.standing(ids)
    rows = []
    for card, project in cards:
        card = dict(card)
        card["_commission"] = commissions[card["id"]]
        mark = marks.get(card["id"])
        if mark is not None:
            mark["account"] = await host.accounts.named(mark["runtime"], mark["account"])
        rows.append(_row(card, project, marks.get(card["id"], {}), standing.get(card["id"], {}), archived=archived))
    return rows


def _not_on_board(conn: sqlite3.Connection, shown: set[str], since: float) -> list[Any]:
    """The sessions that may be shelved by time and were in use since ``since``: those the board may leave out."""
    from nekopower.host.ledger import SHELVED_KINDS
    from nekopower.host.ledger.schema import _session

    kinds = sorted(SHELVED_KINDS)
    # In use last when it was last active or recalled, whichever is later: as shelving counts it.
    used = "MAX(s.last_active_at, COALESCE(a.recalled_at, 0))"
    rows = conn.execute(
        f"SELECT s.* FROM sessions s LEFT JOIN agents a ON a.id = s.agent_id "
        f"WHERE s.kind IN ({', '.join('?' for _ in kinds)}) AND s.status != 'cleared' "
        f"AND {used} >= ? ORDER BY {used} DESC",
        (*kinds, since),
    ).fetchall()
    return [found for found in (_session(row) for row in rows) if found is not None and found.id not in shown]


async def _idle_cards(host: Any, shown: set[str]) -> list[tuple[dict[str, Any], str | None]]:
    """Cards of the sessions that take work and are on the board no more: idle, as a card says it of one at rest.

    A session of one commission is on the board for ``BOARD_RECENT_SECONDS``
    after its last use (and only so many of them), a member while it is the
    one its project was last in use with; either is shelved only once
    ``SESSION_SINGLE_LIFETIME_DAYS`` are over. Between the two it is here.
    """
    import asyncio

    from config.nekopower_settings import SESSION_SINGLE_LIFETIME_DAYS
    from nekopower.host.board import card_of
    from nekopower.host.paths import DEFAULT_PROJECT

    since = host.ledger._clock() - SESSION_SINGLE_LIFETIME_DAYS * 86400.0
    sessions = await host.ledger.run(lambda conn: _not_on_board(conn, shown, since))
    kept = [session for session in sessions if not await host.ledger.shelved(session)]
    if not kept:
        return []
    store = host.task_agents.templates
    wanted = {session.project if session.project != DEFAULT_PROJECT else None for session in kept}

    def listings() -> dict[str | None, dict[str, Any]]:
        return {name: {item.name: item for item in store.listing(name)} for name in wanted}

    try:
        templates = await asyncio.to_thread(listings)
    except Exception:  # noqa: BLE001 - shown without what their templates say
        templates = {}
    cards = []
    for session in kept:
        scope = session.project if session.project != DEFAULT_PROJECT else None
        card = card_of(session, None, (), templates.get(scope, {}).get(session.preset), session.model_name or None)
        cards.append((card, scope))
    return cards


def _pinned(conn: sqlite3.Connection) -> list[str]:
    """The sessions the user wants at the top of the list, but for those they put away since."""
    return [
        str(row["session_id"]) for row in conn.execute(
            "SELECT session_id FROM agents WHERE pinned_at IS NOT NULL AND dismissed_at IS NULL"
        )
    ]


def on_board(board: dict[str, Any]) -> set[str]:
    """The sessions that are on it, by id: with the task agents these started and their copies."""
    return {card["id"] for card, _project in _board_cards(board)}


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

    from nekopower.host.ledger import SESSION_KIND_DIALOGUE

    cards = []
    for item in listed.get("familiars") or ():
        if item.get("kind") == SESSION_KIND_DIALOGUE:
            # A messenger's: never listed (paged by the library as it pages; this page is shorter).
            continue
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
        cards = _board_cards(await host.board(None, None, None))
        cards.extend(await _idle_cards(host, {card["id"] for card, _project in cards}))
        found = await _rows_of(host, cards, archived=False, read_at=cursor)
        shown = {card["id"] for card, _project in cards}
        kept = [each for each in await host.ledger.run(_pinned) if each not in shown]
        if kept:
            # Wanted at the top, though out of use for long: there as one that is put away where it was shelved for that,
            # and as one at rest where it is not (one of another program never is).
            at_rest, put_away = await _cards_by_id(host, kept)
            found.extend(await _rows_of(host, at_rest, archived=False, read_at=cursor))
            found.extend(await _rows_of(host, put_away, archived=True, read_at=cursor))
        return {"sessions": found, "next": None, "cursor": cursor}
    first = await host.library(limit=LIBRARY_PAGE_MAX_ROWS, offset=0)
    total = int(first.get("total") or 0)
    offset = max(0, total - int(before)) if before is not None else 0
    listed = first if offset == 0 else await host.library(limit=LIBRARY_PAGE_MAX_ROWS, offset=offset)
    cards = _shelved_cards(listed)
    # Gone on by what the library handed over, a messenger's among it: not by what is shown of it.
    read = len(listed.get("familiars") or ())
    left = total - offset - read
    return {
        "sessions": await _rows_of(host, cards, archived=True, read_at=cursor),
        "next": left if left > 0 and read > 0 else None,
        "cursor": cursor,
    }


async def rows(host: Any, session_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Return the rows of the sessions named, by id: of the board, or else by each on record (at rest, or put away).

    One shown nowhere (no task agent's, or cleared) is left out.
    """
    wanted = set(session_ids)
    if not wanted:
        return {}
    read_at = await host.ledger.run(
        lambda conn: int(conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0])
    )
    shown = _board_cards(await host.board(None, None, None))
    cards = [(card, project) for card, project in shown if card["id"] in wanted]
    found = {row["id"]: row for row in await _rows_of(host, cards, archived=False, read_at=read_at)}
    rest = sorted(wanted - set(found))
    if rest:
        at_rest, put_away = await _cards_by_id(host, rest)
        found.update({row["id"]: row for row in await _rows_of(host, at_rest, archived=False, read_at=read_at)})
        found.update({row["id"]: row for row in await _rows_of(host, put_away, archived=True, read_at=read_at)})
    return found


async def who(host: Any, session_ids: Iterable[str], board: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return who works in the sessions named, by id: what a page draws one by, and nothing of how it stands.

    Of those that are on this ``board``, in a list or put away; ``rows``
    tells the rest of them, and has their journals read for that.
    """
    wanted = set(session_ids)
    there = [(card, project) for card, project in _board_cards(board) if card["id"] in wanted]
    at_rest, put_away = await _cards_by_id(host, sorted(wanted - {card["id"] for card, _project in there}))
    marks = await host.ledger.get_sessions([card["id"] for card, _project in (*there, *at_rest, *put_away)])
    found = {}
    for cards, archived in ((there, False), (at_rest, False), (put_away, True)):
        for card, project in cards:
            session = marks[card["id"]]
            found[session.id] = {
                "id": session.id, "name": card.get("name") or "", "preset": card.get("preset") or "",
                "avatar": card.get("avatar") or card.get("preset") or "general",
                "runtime": session.runtime or session.wanted_runtime or "builtin",
                "project": session.project if session.kind == "outside" else project,
                "outside": session.kind == "outside", "archived": archived,
            }
    return found


async def _cards_by_id(host: Any, session_ids: list[str]) -> tuple[list[Any], list[Any]]:
    """Cards of sessions off the board, by id: those at rest, and those put away (shelved). Of task agents only."""
    import asyncio

    from nekopower.host.board import card_of
    from nekopower.host.ledger import AGENT_KINDS, SESSION_KIND_DIALOGUE
    from nekopower.host.paths import DEFAULT_PROJECT

    found = await host.ledger.get_sessions(session_ids)
    agents = await host.ledger.agents_of(session_ids)
    # The same sessions the lists have: of task agents, none of a dialogue (a messenger's, never listed),
    # and only the one its task agent works in (one it was recalled out of is in no list any more).
    sessions = [
        session
        for session in found.values()
        if session.kind in AGENT_KINDS
        and session.kind != SESSION_KIND_DIALOGUE
        and (agent := agents.get(session.id)) is not None
        and agent.session_id == session.id
    ]
    if not sessions:
        return [], []
    store = host.task_agents.templates
    wanted = {session.project if session.project != DEFAULT_PROJECT else None for session in sessions}

    def listings() -> dict[str | None, dict[str, Any]]:
        return {name: {item.name: item for item in store.listing(name)} for name in wanted}

    try:
        templates = await asyncio.to_thread(listings)
    except Exception:  # noqa: BLE001 - shown without what their templates say
        templates = {}
    at_rest: list[Any] = []
    put_away: list[Any] = []
    for session in sessions:
        scope = session.project if session.project != DEFAULT_PROJECT else None
        shelved = await host.ledger.shelved(session)
        card = card_of(session, None, (), templates.get(scope, {}).get(session.preset), session.model_name or None, shelved=shelved)
        (put_away if shelved else at_rest).append((card, scope))
    return at_rest, put_away
