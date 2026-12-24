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

"""The sessions of other programs as the ledger has them: a list of them, and what was read of each.

Design document ``08``, section 2. Two things, both in the ledger's file:

* ``outside_sessions``: a row for each session the user has in another
  program. It can be asked for again at any time; what is only here is what
  the user did here (hidden, a name the other program does not take).
* rows of ``events`` under ``outside:<id>`` (``OUTSIDE_PREFIX``): what was
  said and done in it, as far as it was read. No commission has such an id,
  so nothing that reads by commission comes upon them; the journal of the
  session does (``nekopower.host.journal``). Under the prefix alone are the
  rows that say the list changed.

The id of a row is one a session of the host could have. Once the user goes
on with it here, the session made for that has the same id: what was said
before and what is said since are one journal.

**Rows of events are removed here, and nowhere else.** The ``rowid`` of an
event is how new everything a page shows is, and SQLite gives a number again
once the row that had the highest is gone (``events`` has no integer key of
its own). So a transaction that removes any writes one first, and never
removes the last there is; and the ledger is never vacuumed, which numbers
the rows anew.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from nekopower.outside.follow import THE_ROW_BEFORE, UNTIMED
from nekopower.outside.types import Listed

# In place of a commission, for the rows of a session of another program (``events.commission_id``).
OUTSIDE_PREFIX = "outside:"
# The longest name of a session (``rename_agent``).
_NAME_MAX_CHARS = 64
# How many are handed to a page at a time, at most.
PAGE_MAX = 10_000

OUTSIDE_SCHEMA = """
CREATE TABLE IF NOT EXISTS outside_sessions (
    id TEXT PRIMARY KEY,
    runtime TEXT NOT NULL,
    foreign_id TEXT NOT NULL,
    account TEXT NOT NULL DEFAULT 'own',
    accounts TEXT NOT NULL DEFAULT '[]',
    title TEXT NOT NULL DEFAULT '',
    own_title TEXT NOT NULL DEFAULT '',
    first_words TEXT NOT NULL DEFAULT '',
    workdir TEXT NOT NULL DEFAULT '',
    project TEXT NOT NULL DEFAULT '',
    created_at REAL,
    updated_at REAL,
    archived INTEGER NOT NULL DEFAULT 0,
    hidden INTEGER NOT NULL DEFAULT 0,
    only_read INTEGER NOT NULL DEFAULT 0,
    ours INTEGER NOT NULL DEFAULT 0,
    seen_at REAL NOT NULL,
    missing_since REAL,
    mark TEXT NOT NULL DEFAULT '{}',
    epoch INTEGER NOT NULL DEFAULT 0,
    stamp TEXT NOT NULL DEFAULT '',
    opened_at REAL,
    continued_at REAL,
    deleting_at REAL,
    card_title TEXT NOT NULL DEFAULT '',
    times TEXT NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX IF NOT EXISTS outside_sessions_by_foreign ON outside_sessions (runtime, foreign_id);
CREATE INDEX IF NOT EXISTS outside_sessions_by_time ON outside_sessions (updated_at);
"""


@dataclass(frozen=True, slots=True)
class Outside:
    """One row of ``outside_sessions``."""

    id: str
    runtime: str
    foreign_id: str
    # Whose it is gone on with; and all it was seen in.
    account: str
    accounts: tuple[str, ...]
    title: str
    # What the user calls it here, where the other program does not take a name.
    own_title: str
    first_words: str
    workdir: str
    project: str
    created_at: float | None
    updated_at: float | None
    archived: bool
    hidden: bool
    # It can be looked at, and nothing else.
    only_read: bool
    # The session of a task agent of the host's own: never listed.
    ours: bool
    seen_at: float
    # Since when its program lists it no more.
    missing_since: float | None
    mark: dict[str, Any]
    # How often what was read of it was written anew from its beginning.
    epoch: int
    stamp: str
    opened_at: float | None
    continued_at: float | None
    deleting_at: float | None
    # The title that the card of the session of the host's got with a name: another there is one the user wrote.
    card_title: str = ""
    # When it was changed last in each account it is in: each may have a copy of its own.
    times: dict[str, float] = field(default_factory=dict)

    @property
    def found_as(self) -> str:
        """The account it is looked at as: the one it is gone on with as, unless its sessions are with another's now."""
        return self.account if self.account in self.accounts or not self.accounts else self.accounts[0]

    @property
    def shown_title(self) -> str:
        return self.own_title or self.title or self.first_words

    @property
    def listed(self) -> Listed:
        """As the way of its kind takes it."""
        return Listed(
            foreign_id=self.foreign_id, title=self.title, workdir=self.workdir, created_at=self.created_at,
            updated_at=self.updated_at, archived=self.archived, first_words=self.first_words, only_read=self.only_read,
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id, "runtime": self.runtime, "account": self.account, "accounts": list(self.accounts),
            "title": self.shown_title, "workdir": self.workdir, "project": self.project,
            "created_at": self.created_at, "updated_at": self.updated_at, "archived": self.archived,
            "hidden": self.hidden, "missing": self.missing_since is not None, "epoch": self.epoch,
            "continued": self.continued_at is not None, "only_read": self.only_read,
        }


def _named(held: Outside, *, by_user: bool = False) -> dict[str, str]:
    """What the session of the host that goes on with one is called; empty where it has no name. One the user gave it is cut later."""
    from nekopower.host.ledger.schema import _card_line

    title, by_user = " ".join(held.shown_title.split()), by_user or bool(held.own_title)
    if not title:
        return {}
    return {
        "name": title[: _NAME_MAX_CHARS if by_user else 40].rstrip(), "title": _card_line("title", title),
        "title_by": "user" if by_user else "creator",
    }


def _times_of(accounts: Sequence[str], times: Mapping[str, float]) -> dict[str, Any]:
    """What is written of when a session was changed, once it is in these accounts alone.

    By what is known of them: when it was in another says nothing of it any
    more. One of which it is not known is as old as can be, until it is told
    of again: no list of the last so many days has to have it.
    """
    left = {name: times.get(name, 0.0) for name in accounts}
    return {"times": json.dumps(left), "updated_at": max(left.values(), default=0.0) or None}


def _loaded(text: Any, otherwise: Any) -> Any:
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return otherwise
    return value if isinstance(value, type(otherwise)) else otherwise


def _outside(row: sqlite3.Row | None) -> Outside | None:
    if row is None:
        return None
    values = dict(row)
    values["accounts"] = tuple(str(item) for item in _loaded(values["accounts"], []))
    values["mark"] = _loaded(values["mark"], {})
    values["times"] = _loaded(values["times"], {})
    for name in ("archived", "hidden", "only_read", "ours"):
        values[name] = bool(values[name])
    return Outside(**values)


@dataclass(slots=True)
class OurTurns:
    """What the host's own task agent did in a session that is not passed over there yet."""

    # The last row of ``events`` this comes to, for ``mark["ours"]``.
    upto: int = 0
    # Something is under way in it.
    busy: bool = False
    # When each run began and when it was last heard of, by the host's clock. Each is a turn there, and one more
    # for whatever the user said while it was at work (``told`` of them at the most).
    runs: list[tuple[float, float]] = field(default_factory=list)
    told: int = 0
    # What the user said in all of them.
    said: tuple[str, ...] = ()


def key_of(outside_id: str) -> str:
    return f"{OUTSIDE_PREFIX}{outside_id}"


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class OutsideRecords:
    """Reads and writes them, each call in one transaction on the ledger's thread."""

    def __init__(self, ledger: Any) -> None:
        self._ledger = ledger
        self._begun_at = ledger._clock()
        # What the user did to a session from here, and when, by its kind and its id there: a list that was asked for
        # before that tells of it as it was.
        self._dropped: dict[tuple[str, str], float] = {}
        self._touched: dict[tuple[str, str], float] = {}
        # How many sessions were taken for another account's from then on, as they were gone from the one they were looked at in.
        self.handed_on = 0

    # -- the list -----------------------------------------------------------

    async def put(
        self, runtime: str, account: str, rows: Sequence[Listed], *, whole: bool, since: float | None, archived: bool,
        projects: Mapping[str, str], ours: frozenset[str] = frozenset(), asked_at: float | None = None,
    ) -> bool:
        """Take in what one place told; returns whether anything a page shows changed.

        ``whole``: every session changed after ``since`` (archived ones among
        them where ``archived``) is among ``rows``: one that is on record of
        this account alone and is not is gone there. ``projects``: which
        project of the host each folder is. ``ours``: the sessions of the
        host's own task agents. ``asked_at``: when the place was asked, for
        what was done here meanwhile.
        """
        ledger = self._ledger

        def work(conn: sqlite3.Connection) -> bool:
            from nekopower.host.ledger import new_session_id

            now = ledger._clock()
            changed = False
            told: set[str] = set()
            before = asked_at if asked_at is not None else now
            for listed in rows:
                told.add(listed.foreign_id)
                about = (runtime, listed.foreign_id)
                known = _outside(conn.execute(
                    "SELECT * FROM outside_sessions WHERE runtime = ? AND foreign_id = ?", (runtime, listed.foreign_id)
                ).fetchone())
                is_ours = listed.foreign_id in ours and (known is None or known.continued_at is None)
                if known is None:
                    if self._dropped.get(about, -1.0) >= before:
                        # Deleted from here since it was asked.
                        continue
                    conn.execute(
                        "INSERT INTO outside_sessions (id, runtime, foreign_id, account, accounts, title, first_words, "
                        "workdir, project, created_at, updated_at, archived, only_read, ours, seen_at, times) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (new_session_id(), runtime, listed.foreign_id, account, json.dumps([account]), listed.title,
                         listed.first_words, listed.workdir, projects.get(listed.workdir, ""), listed.created_at,
                         listed.updated_at, int(listed.archived), int(listed.only_read), int(is_ours), now,
                         json.dumps({account: listed.updated_at} if listed.updated_at is not None else {})),
                    )
                    changed = changed or not is_ours
                    continue
                accounts = known.accounts if account in known.accounts else (*known.accounts, account)
                values: dict[str, Any] = {
                    "accounts": json.dumps(list(accounts)), "title": listed.title or known.title,
                    "times": json.dumps({**known.times, account: listed.updated_at} if listed.updated_at is not None else known.times),
                    "first_words": listed.first_words or known.first_words, "workdir": listed.workdir or known.workdir,
                    "project": projects.get(listed.workdir or known.workdir, ""),
                    "created_at": listed.created_at or known.created_at,
                    # One seen in several places: as new as it is in any of them.
                    "updated_at": max(listed.updated_at or 0.0, known.updated_at or 0.0) or None,
                    "archived": int(listed.archived), "only_read": int(listed.only_read), "ours": int(known.ours or is_ours), "missing_since": None,
                }
                if self._touched.get(about, -1.0) >= before:
                    # Given another name, or put away, from here since it was asked.
                    del values["title"], values["archived"]
                elif known.shown_title and account != (known.account if known.account in accounts else accounts[0]):
                    # In several accounts, each with a copy that may be called otherwise: it is what it is in the one it
                    # is looked at in (``found_as``), whichever is asked last, and also where that one is not to be asked.
                    del values["title"], values["first_words"], values["archived"]
                if known.deleting_at is not None and known.deleting_at < self._begun_at:
                    # The host went away as it was being deleted, and it is there still: it was not.
                    values["deleting_at"] = None
                was = conn.execute("SELECT * FROM outside_sessions WHERE id = ?", (known.id,)).fetchone()
                if any(was[name] != value for name, value in values.items()):
                    changed = changed or not (known.ours or is_ours)
                self._write(conn, known.id, {**values, "seen_at": now})
                self._name_as_shown(conn, known)
            if whole:
                for row in conn.execute(
                    "SELECT * FROM outside_sessions WHERE runtime = ? AND missing_since IS NULL "
                    "AND (updated_at IS NULL OR updated_at >= ?)" + ("" if archived else " AND archived = 0"),
                    (runtime, since if since is not None else 0.0),
                ).fetchall():
                    gone = _outside(row)
                    assert gone is not None
                    if gone.foreign_id in told or account not in gone.accounts:
                        continue
                    # By when it was changed in this one: that another has a later copy is no reason for this to tell of it.
                    at = gone.times.get(account, gone.updated_at if len(gone.accounts) == 1 else None)
                    if since is not None and (at < since if at is not None else len(gone.accounts) > 1):
                        # (Or it is not known when, and only that it was in some of them: it may be older than was asked for.)
                        continue
                    changed = True
                    others = [name for name in gone.accounts if name != account]
                    if others:
                        # Not this account's any more, and another's still: it is gone on with as that one.
                        self._write(conn, gone.id, {"accounts": json.dumps(others), **_times_of(others, gone.times)})
                        if gone.account == account:
                            self.handed_on += 1
                            self._write(conn, gone.id, {"account": others[0]})
                            conn.execute(
                                "UPDATE sessions SET account = ? WHERE id = ? AND account = ?", (others[0], gone.id, account)
                            )
                    elif gone.deleting_at is not None and gone.continued_at is None:
                        # The user deleted it there from here, and the host went away before it was removed here.
                        self._drop(conn, gone)
                    else:
                        self._write(conn, gone.id, {"missing_since": now})
            if changed:
                self._list_changed(conn)
            return changed

        return await ledger.run(work)

    async def settle_accounts(
        self, runtime: str, *, there: frozenset[str], linked: frozenset[str], own: str, parted: frozenset[str] = frozenset(),
    ) -> None:
        """Put right in which accounts the sessions of a kind are, by the accounts there are now (``there``).

        ``linked``: those that have the sessions of the user's ``own``: what
        was in them is there. ``parted``: those that were just given their
        own again, with a copy of each that is gone on with as them. One that
        is in no account any more, as the one it was in was removed, is gone.
        As whom one is gone on with stays as it was for as long as there is
        such an account.
        """

        def work(conn: sqlite3.Connection) -> None:
            now, changed = self._ledger._clock(), False
            for row in conn.execute(
                "SELECT id, account, accounts, times, missing_since FROM outside_sessions WHERE runtime = ? AND ours = 0", (runtime,)
            ).fetchall():
                had = _loaded(row["accounts"], [])
                has = list(dict.fromkeys(own if name in linked else name for name in had if name in there))
                if row["account"] in parted and row["account"] not in has and row["missing_since"] is None:
                    has.append(row["account"])
                values: dict[str, Any] = {}
                if has and has != had:
                    values["accounts"] = json.dumps(has)
                    times: dict[str, float] = {}
                    for name, at in _loaded(row["times"], {}).items():
                        name = own if name in linked else name
                        if name in has:
                            # Which of them is there now is not known here: by the later one, it might be taken for gone.
                            times[name] = min(at, times.get(name, at))
                    values["times"] = json.dumps(times)
                    if any(name not in there for name in had):
                        values.update(_times_of(has, times))
                if has and row["account"] not in there:
                    values["account"] = has[0]
                    conn.execute(
                        "UPDATE sessions SET account = ? WHERE id = ? AND account = ?", (has[0], row["id"], row["account"])
                    )
                if not has and row["missing_since"] is None:
                    values["missing_since"] = now
                if values:
                    self._write(conn, str(row["id"]), values)
                    changed = True
            if changed:
                self._list_changed(conn)

        await self._ledger.run(work)

    def _name_as_shown(self, conn: sqlite3.Connection, was: Outside, *, by_user: bool = False) -> None:
        """Give the session of the host that goes on with one the name the list has, where that is another than it ``was``.

        The title on its card goes along, unless the user wrote another
        there: only the user changes that, and does so there.
        """
        held = _outside(conn.execute("SELECT * FROM outside_sessions WHERE id = ?", (was.id,)).fetchone())
        if held is None or held.continued_at is None or (held.shown_title == was.shown_title and not by_user):
            return
        named = _named(held, by_user=by_user)
        row = conn.execute("SELECT lanlan_name, agent_id, name, title, title_by FROM sessions WHERE id = ?", (held.id,)).fetchone()
        if not named or row is None:
            return
        # (Its own name keeps nothing from it.)
        conn.execute("UPDATE sessions SET name = id WHERE id = ?", (held.id,))
        name = self._ledger._free_name(conn, row["lanlan_name"], named["name"])
        conn.execute("UPDATE sessions SET name = ? WHERE id = ?", (name, held.id))
        conn.execute("UPDATE agents SET name = ? WHERE id = ?", (name, row["agent_id"]))
        if row["title_by"] != "user" or (by_user and row["title"] == held.card_title):
            conn.execute(
                "UPDATE sessions SET title = ?, title_by = ? WHERE id = ?", (named["title"], named["title_by"], held.id)
            )
            self._write(conn, held.id, {"card_title": named["title"]})
        if name != row["name"] or held.shown_title != was.shown_title:
            self._ledger._session_changed(conn, held.id, "name")

    async def name_taken(self, session_id: str, name: str) -> bool:
        """Whether another session of the same character has a name."""
        return await self._ledger.run(lambda conn: conn.execute(
            "SELECT 1 FROM sessions s JOIN sessions mine ON mine.id = ? AND s.lanlan_name = mine.lanlan_name "
            "WHERE s.name = ? AND s.id != mine.id LIMIT 1", (session_id, name),
        ).fetchone() is not None)

    async def called(self, name: str) -> bool:
        """Whether a session of another program is shown by a name or a title, ignoring case: gone on with here or not."""
        wanted = " ".join(name.split()).casefold()

        def work(conn: sqlite3.Connection) -> bool:
            # Compared here and not in SQL, which folds the case of ASCII letters only.
            rows = conn.execute(
                "SELECT name AS shown FROM sessions WHERE kind = 'outside' "
                "UNION ALL SELECT title FROM sessions WHERE kind = 'outside' "
                "UNION ALL SELECT COALESCE(NULLIF(own_title, ''), NULLIF(title, ''), first_words) "
                "FROM outside_sessions WHERE ours = 0 AND deleting_at IS NULL"
            )
            return any(" ".join(str(row["shown"] or "").split()).casefold() == wanted for row in rows)

        return bool(wanted) and await self._ledger.run(work)

    @staticmethod
    def _write(conn: sqlite3.Connection, outside_id: str, values: Mapping[str, Any]) -> None:
        names = ", ".join(f"{name} = ?" for name in values)
        conn.execute(f"UPDATE outside_sessions SET {names} WHERE id = ?", (*values.values(), outside_id))

    def _list_changed(self, conn: sqlite3.Connection) -> None:
        """Put on record that the list changed: one row, however much of it did."""
        self._ledger._event(conn, OUTSIDE_PREFIX, "outside_listed", {})

    async def told_anew(self) -> None:
        """Say that every place was asked: a page looks at how that went."""
        await self._ledger.run(self._list_changed)

    async def update(self, outside_id: str, **values: Any) -> Outside | None:
        """Write columns of a row that a page shows; returns the row as it is then."""

        def work(conn: sqlite3.Connection) -> Outside | None:
            was = _outside(conn.execute("SELECT * FROM outside_sessions WHERE id = ?", (outside_id,)).fetchone())
            self._write(conn, outside_id, values)
            if was is not None and values.keys() & {"title", "own_title"}:
                # (Only the user gives one another name from here.)
                self._name_as_shown(conn, was, by_user=True)
            self._list_changed(conn)
            held = _outside(conn.execute("SELECT * FROM outside_sessions WHERE id = ?", (outside_id,)).fetchone())
            if held is not None and values.keys() & {"title", "archived"}:
                self._touched[held.runtime, held.foreign_id] = self._ledger._clock()
            return held

        return await self._ledger.run(work)

    async def note(self, outside_id: str, **values: Any) -> None:
        """Write columns no page shows."""
        await self._ledger.run(lambda conn: self._write(conn, outside_id, values))

    async def get(self, outside_id: str) -> Outside | None:
        return await self._ledger.run(
            lambda conn: _outside(conn.execute("SELECT * FROM outside_sessions WHERE id = ?", (outside_id,)).fetchone())
        )

    async def those(self, ids: Iterable[str]) -> dict[str, Outside]:
        wanted = sorted({str(item) for item in ids if item})

        def work(conn: sqlite3.Connection) -> dict[str, Outside]:
            found = {}
            for start in range(0, len(wanted), 400):
                some = wanted[start : start + 400]
                holes = ", ".join("?" for _ in some)
                for row in conn.execute(f"SELECT * FROM outside_sessions WHERE id IN ({holes})", some):
                    held = _outside(row)
                    assert held is not None
                    found[held.id] = held
            return found

        return await self._ledger.run(work) if wanted else {}

    async def listing(
        self, *, runtimes: Sequence[str] = (), without: Sequence[str] = (), account: str = "", project: str | None = None, since: float | None = None,
        archived: bool = False, hidden: bool = False, find: str = "", limit: int = PAGE_MAX,
    ) -> dict[str, Any]:
        """Return ``{"sessions", "total", "kinds"}``: the rows asked for, the latest first, how many there are of them, and of each kind.

        ``runtimes``: of these kinds only; ``without``: of any but these.
        How many there are is told of every kind all the same.
        ``since``: changed after that. One of which no time is known is
        always among them. ``hidden``: those the user put out of sight, and
        no others. Not those the user goes on with here, which are among the
        host's own sessions for as long as those are shown
        (``SESSION_SINGLE_LIFETIME_DAYS``, or until they are put away).
        """
        from config.nekopower_settings import SESSION_SINGLE_LIFETIME_DAYS
        from nekopower.host.ledger import UNDER_WAY_STATUSES

        at_hand = sorted(UNDER_WAY_STATUSES)
        clauses = [
            "ours = 0", "deleting_at IS NULL", "hidden = ?",
            "NOT (continued_at IS NOT NULL AND EXISTS (SELECT 1 FROM sessions s LEFT JOIN agents a ON a.id = s.agent_id "
            "WHERE s.id = outside_sessions.id AND ((a.dismissed_at IS NULL AND "
            "MAX(s.last_active_at, COALESCE(a.recalled_at, 0)) >= ?) OR EXISTS (SELECT 1 FROM commissions c "
            f"WHERE c.session_id = s.id AND c.status IN ({', '.join('?' for _ in at_hand)})))))",
        ]
        params: list[Any] = [int(hidden), self._ledger._clock() - SESSION_SINGLE_LIFETIME_DAYS * 86400.0, *at_hand]
        if not archived:
            clauses.append("archived = 0")
        if since is not None:
            clauses.append("(updated_at IS NULL OR updated_at >= ?)")
            params.append(since)
        if account:
            clauses.append("EXISTS (SELECT 1 FROM json_each(accounts) WHERE value = ?)")
            params.append(account)
        if project is not None:
            clauses.append("project = ?")
            params.append(project)
        if find.strip():
            clauses.append(
                "(title LIKE ? ESCAPE '\\' OR own_title LIKE ? ESCAPE '\\' OR first_words LIKE ? ESCAPE '\\' "
                "OR workdir LIKE ? ESCAPE '\\')"
            )
            params.extend([_like(find.strip())] * 4)
        where = " AND ".join(clauses)
        chosen = where
        chosen_params = list(params)
        if runtimes:
            chosen += f" AND runtime IN ({', '.join('?' for _ in runtimes)})"
            chosen_params.extend(runtimes)
        if without:
            chosen += f" AND runtime NOT IN ({', '.join('?' for _ in without)})"
            chosen_params.extend(without)

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
            kinds = {
                str(row["runtime"]): int(row["many"])
                for row in conn.execute(f"SELECT runtime, COUNT(*) AS many FROM outside_sessions WHERE {where} GROUP BY runtime", params)
            }
            total = sum(many for name, many in kinds.items() if (not runtimes or name in runtimes) and name not in without)
            rows = conn.execute(
                f"SELECT * FROM outside_sessions WHERE {chosen} ORDER BY COALESCE(updated_at, seen_at) DESC, id LIMIT ?",
                (*chosen_params, max(1, min(int(limit), PAGE_MAX))),
            ).fetchall()
            return {"sessions": [held for held in map(_outside, rows) if held is not None], "total": total, "kinds": kinds}

        return await self._ledger.run(work)

    # -- what was read of one -------------------------------------------------

    async def follow(
        self, outside_id: str, rows: Sequence[tuple[str, dict[str, Any]]], mark: Mapping[str, Any], *, stamp: str,
        anew: bool = False,
    ) -> int:
        """Write what is new of a session, and how far it was read; ``anew``: in place of all that was written. Returns the last row.

        Of one that was deleted while it was read nothing is written.
        """
        ledger = self._ledger
        key = key_of(outside_id)

        def work(conn: sqlite3.Connection) -> int:
            held = conn.execute("SELECT deleting_at FROM outside_sessions WHERE id = ?", (outside_id,)).fetchone()
            if held is None or held["deleting_at"] is not None:
                return 0
            had = int(conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events WHERE commission_id = ?", (key,)).fetchone()[0])
            if anew:
                # Written first: the number of the highest row there was is never given again.
                self._list_changed(conn)
            seq = 0
            for kind, payload in rows:
                if payload.get("of") == THE_ROW_BEFORE:
                    payload = {**payload, "of": seq}
                seq = ledger._event(conn, key, kind, payload)
            if anew:
                self._emptied(conn, key, had)
            elif rows:
                self._trim(conn, key)
            self._write(conn, outside_id, {"mark": json.dumps(dict(mark), ensure_ascii=False), "stamp": stamp})
            if anew:
                conn.execute("UPDATE outside_sessions SET epoch = epoch + 1 WHERE id = ?", (outside_id,))
            return int(conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events WHERE commission_id = ?", (key,)).fetchone()[0])

        return await ledger.run(work)

    def _emptied(self, conn: sqlite3.Connection, key: str, upto: int) -> None:
        """Remove what was written of a session up to a row. Where nothing came after it, a row that says so does: a page that shows it is told by one."""
        if conn.execute("SELECT 1 FROM events WHERE commission_id = ? AND rowid > ? LIMIT 1", (key, upto)).fetchone() is None:
            self._ledger._event(conn, key, "outside_anew", {})
        conn.execute("DELETE FROM events WHERE commission_id = ? AND rowid <= ?", (key, upto))

    @staticmethod
    def _trim(conn: sqlite3.Connection, key: str) -> None:
        """Keep the latest ``OUTSIDE_ROWS_MAX`` rows of a session that went on and on, from the beginning of a turn; now and then, not with each row."""
        from config.nekopower_settings import OUTSIDE_ROWS_MAX

        many = int(conn.execute("SELECT COUNT(*) FROM events WHERE commission_id = ?", (key,)).fetchone()[0])
        if many <= OUTSIDE_ROWS_MAX * 1.1:
            return
        first = conn.execute(
            "SELECT MIN(rowid) FROM events WHERE commission_id = ? AND type = 'turn_start' AND rowid >= "
            "(SELECT rowid FROM events WHERE commission_id = ? ORDER BY rowid DESC LIMIT 1 OFFSET ?)",
            (key, key, OUTSIDE_ROWS_MAX - 1),
        ).fetchone()[0]
        if first is None:
            # All of it is one turn: that is kept whole.
            return
        last = conn.execute("SELECT MAX(rowid) FROM events WHERE commission_id = ? AND rowid < ?", (key, first)).fetchone()[0]
        conn.execute("DELETE FROM events WHERE commission_id = ? AND rowid < ?", (key, last))
        # The one before what is kept says in its place that there was more.
        conn.execute(
            "UPDATE events SET type = 'notice', payload = ? WHERE rowid = ?",
            (json.dumps({"code": "outside_cut", "level": "info", UNTIMED: True}), last),
        )

    async def clear(self, outside_id: str) -> None:
        """Remove what was read of a session; it is read anew when somebody looks at it."""

        def work(conn: sqlite3.Connection) -> None:
            key = key_of(outside_id)
            self._emptied(conn, key, int(conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events WHERE commission_id = ?", (key,)).fetchone()[0]))
            self._write(conn, outside_id, {"mark": "{}", "stamp": "", "opened_at": None})
            conn.execute("UPDATE outside_sessions SET epoch = epoch + 1 WHERE id = ?", (outside_id,))

        await self._ledger.run(work)

    async def unread_since(self, before: float) -> list[str]:
        """Return the sessions whose text is here and was not looked at since ``before``, but for those it may be the only copy of."""
        return await self._ledger.run(lambda conn: [
            str(row["id"]) for row in conn.execute(
                "SELECT id FROM outside_sessions WHERE opened_at IS NOT NULL AND opened_at < ? "
                "AND continued_at IS NULL AND missing_since IS NULL", (before,),
            )
        ])

    async def behind(self, outside_id: str, on: bool) -> None:
        """Note whether something may have been said there that was not read before a task agent of the host's went on in it."""

        def work(conn: sqlite3.Connection) -> None:
            row = conn.execute("SELECT mark FROM outside_sessions WHERE id = ?", (outside_id,)).fetchone()
            mark = _loaded(row["mark"], {}) if row is not None else {}
            if bool(mark.get("behind")) != on:
                mark["behind"] = on
                self._write(conn, outside_id, {"mark": json.dumps(mark, ensure_ascii=False)})

        await self._ledger.run(work)

    async def our_turns(self, outside_id: str) -> OurTurns:
        """Return what the host's own task agent did in a session since the mark was moved past it."""

        def work(conn: sqlite3.Connection) -> OurTurns:
            from nekopower.host.ledger import UNDER_WAY_STATUSES

            row = conn.execute("SELECT mark FROM outside_sessions WHERE id = ?", (outside_id,)).fetchone()
            upto = _loaded(row["mark"], {}).get("ours") if row is not None else 0
            upto = upto if type(upto) is int else 0
            holes = ", ".join("?" for _ in UNDER_WAY_STATUSES)
            found = OurTurns(upto=upto, busy=conn.execute(
                f"SELECT 1 FROM commissions WHERE session_id = ? AND status IN ({holes}) AND resting_since IS NULL LIMIT 1",
                (outside_id, *sorted(UNDER_WAY_STATUSES)),
            ).fetchone() is not None)
            said: list[str] = []
            seen: set[str] = set()
            at_work = False
            for event in conn.execute(
                "SELECT c.id, c.user_text, c.dispatch_text, e.rowid AS number, e.ts, e.type, e.payload FROM commissions c "
                "JOIN events e ON e.commission_id = c.id WHERE c.session_id = ? AND e.rowid > ? ORDER BY e.rowid",
                (outside_id, upto),
            ):
                found.upto = max(found.upto, int(event["number"]))
                if event["id"] not in seen:
                    seen.add(event["id"])
                    said.append(str(event["user_text"] or event["dispatch_text"] or ""))
                if event["type"] == "turn_start":
                    found.runs.append((float(event["ts"]), float(event["ts"])))
                    at_work = True
                    continue
                if event["type"] == "told":
                    said.append(str(_loaded(event["payload"], {}).get("text") or ""))
                    found.told += 1
                if at_work:
                    # Until it ended, or else until the last that was heard of it.
                    found.runs[-1] = (found.runs[-1][0], float(event["ts"]))
                    at_work = event["type"] != "ended"
            found.said = tuple(text for text in said if text.strip())
            return found

        return await self._ledger.run(work)

    async def under_way(self, outside_id: str) -> bool:
        """Whether a task agent of the host's has something in hand in a session, waiting for its turn among it."""

        def work(conn: sqlite3.Connection) -> bool:
            from nekopower.host.ledger import UNDER_WAY_STATUSES

            some = sorted(UNDER_WAY_STATUSES)
            return conn.execute(
                f"SELECT 1 FROM commissions WHERE session_id = ? AND status IN ({', '.join('?' for _ in some)}) LIMIT 1",
                (outside_id, *some),
            ).fetchone() is not None

        return await self._ledger.run(work)

    # -- going on with one ------------------------------------------------------

    async def go_on(self, outside_id: str, *, lanlan_name: str) -> Any:
        """Make the session of the host that goes on with one, of the same id; returns it (the one there is, where it was made before)."""
        ledger = self._ledger

        def work(conn: sqlite3.Connection) -> Any:
            from nekopower.host.ledger.schema import SESSION_KIND_OUTSIDE, _session

            made = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (outside_id,)).fetchone())
            if made is not None:
                # Put away since: that the user says something in it brings it back.
                if conn.execute(
                    "UPDATE agents SET dismissed_at = NULL, recalled_at = ? WHERE id = ? AND dismissed_at IS NOT NULL",
                    (ledger._clock(), made.agent_id),
                ).rowcount:
                    ledger._session_changed(conn, made.id, "archived")
                self._list_changed(conn)
                return made
            held = _outside(conn.execute("SELECT * FROM outside_sessions WHERE id = ?", (outside_id,)).fetchone())
            if held is None:
                raise LookupError(outside_id)
            now = ledger._clock()
            values = {
                "id": held.id, "lanlan_name": lanlan_name, "kind": SESSION_KIND_OUTSIDE,
                **(_named(held) or {"name": held.runtime, "title": "", "title_by": "creator"}),
                "project": held.project or None, "workdir": held.workdir or None,
                "wanted_runtime": held.runtime, "account": held.account,
            }
            session = ledger._insert_session(conn, values)
            self._write(conn, held.id, {"continued_at": now, "hidden": 0, "card_title": session.title})
            self._list_changed(conn)
            return session

        return await ledger.run(work)

    # -- the end of one -----------------------------------------------------------

    def _drop(self, conn: sqlite3.Connection, held: Outside) -> None:
        self._list_changed(conn)
        key = key_of(held.id)
        if held.continued_at is None:
            conn.execute("DELETE FROM events WHERE commission_id = ?", (key,))
            conn.execute("DELETE FROM outside_sessions WHERE id = ?", (held.id,))
        else:
            # What the user did in it here is a session of the host's, which is kept as long as any and is not
            # gone on with: of this one it stays on record that it was deleted.
            now = self._ledger._clock()
            self._emptied(conn, key, int(conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events WHERE commission_id = ?", (key,)).fetchone()[0]))
            self._write(conn, held.id, {
                "mark": "{}", "stamp": "", "missing_since": held.missing_since or now, "deleting_at": held.deleting_at or now,
            })
            conn.execute("UPDATE outside_sessions SET epoch = epoch + 1 WHERE id = ?", (held.id,))
            conn.execute(
                "UPDATE agents SET dismissed_at = ? WHERE session_id = ? AND dismissed_at IS NULL", (now, held.id),
            )
            self._ledger._session_changed(conn, held.id, "archived")
        self._dropped[held.runtime, held.foreign_id] = self._ledger._clock()

    async def elsewhere(self, ids: Iterable[str]) -> frozenset[str]:
        """Those of some ids, of sessions or of commissions, that are of a session of another program."""
        wanted = sorted({str(item) for item in ids if item})

        def work(conn: sqlite3.Connection) -> set[str]:
            found: set[str] = set()
            for start in range(0, len(wanted), 400):
                some = wanted[start : start + 400]
                holes = ", ".join("?" for _ in some)
                rows = conn.execute(
                    # (It has none of the host's tools, so nothing in a session of the host's came of it.)
                    f"SELECT c.id FROM commissions c JOIN outside_sessions o ON o.id = c.session_id WHERE c.id IN ({holes}) "
                    f"UNION SELECT id FROM outside_sessions WHERE id IN ({holes})",
                    (*some, *some),
                )
                found.update(str(row[0]) for row in rows)
            return found

        return frozenset(await self._ledger.run(work)) if wanted else frozenset()

    async def gone_on_with(self) -> frozenset[str]:
        """The ids of all sessions of other programs in which the user ever said something here."""
        return frozenset(await self._ledger.run(lambda conn: [
            str(row[0]) for row in conn.execute("SELECT id FROM sessions WHERE kind = 'outside'")
        ]))

    async def drop(self, outside_id: str) -> None:
        """Remove a session from the list, with what was read of it."""

        def work(conn: sqlite3.Connection) -> None:
            held = _outside(conn.execute("SELECT * FROM outside_sessions WHERE id = ?", (outside_id,)).fetchone())
            if held is not None:
                self._drop(conn, held)

        await self._ledger.run(work)
