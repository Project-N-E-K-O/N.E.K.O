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

"""Words looked for in what was said, in every session: what each was given, told and answered, and what it replied.

A file of its own beside the ledger (``HostPaths.journal_search``), which
holds nothing the ledger does not have: it can be removed at any time and is
made anew, is in no backup and does not move with the data root. No thoughts
and no output of tools are in it, and nothing here is given to a model.

It is filled when somebody looks for something, and never otherwise: what was
written to ``events`` since the last time is read then, by commission, the one
that changed last first (``_fill``). That takes a moment the first time, so
an answer waits for it no longer than ``WAIT_SECONDS`` and says whether all
was looked through (``whole``); the rest is read on meanwhile. The entries
are made as the journal makes them (``entries.normalize``), so that one that
is found here is there under the same id; and only what a page shows as said
is in the file (``texts_of``), as a person who looks for it goes there next.

Everything in the file is done on one thread of its own, and the ledger is
read beside its writing thread (``Ledger.read``).

Each character of a script that does not part its words is a word here
(``_spaced``), and what is looked for is found where those stand one after
the other: the way they are cut needs no dictionary, and one character is
enough to look for. A word of the other scripts is found by its beginning.
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
import unicodedata
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from nekopower.host.journal.entries import Facts, Normalized, normalize
from nekopower.host.journal.reader import facts_of, rows_of
from nekopower.host.outside_records import OUTSIDE_PREFIX

T = TypeVar("T")


class SearchUnavailable(RuntimeError):
    """What was said cannot be looked through: the file can neither be read nor made anew (the disk is full, say)."""


# How long an answer waits for what is not in the file yet, in seconds.
WAIT_SECONDS = 1.5
# How many sessions an answer tells of at a time, how many places of each, and how many of one that is asked for alone.
PAGE_SESSIONS = 20
PLACES_EACH = 3
PLACES_OF_ONE = 100
# About how many rows of the ledger, and how many commissions at the most, are read at a time.
_ROWS_AT_A_TIME = 3000
_COMMISSIONS_AT_A_TIME = 60
# How long the thread that has the file puts texts in it at a stretch, in seconds: who looks for something waits for no more than that.
_SLICE_SECONDS = 0.2
# How much of a text is shown around what was found, in characters, and how much of that before it.
_SHOWN = 120
_BEFORE = 14

# Another one where what is in the file, or how it is cut, is another: the file is made anew.
_VERSION = 1
_SCHEMA = (
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID",
    # The commissions read further than all of them were (``meta.upto``), and how far.
    "CREATE TABLE taken (commission TEXT PRIMARY KEY, upto INTEGER NOT NULL) WITHOUT ROWID",
    # (AUTOINCREMENT: a number is never given again, so one held between two looks is of nothing else by the second.)
    "CREATE TABLE said (id INTEGER PRIMARY KEY AUTOINCREMENT, commission TEXT NOT NULL, entry TEXT NOT NULL, turn TEXT, "
    "cursor INTEGER NOT NULL, at REAL NOT NULL, what TEXT NOT NULL, who TEXT NOT NULL, text TEXT NOT NULL)",
    "CREATE INDEX said_by_commission ON said (commission)",
    "CREATE VIRTUAL TABLE words USING fts5(text, content='', tokenize='unicode61 remove_diacritics 2')",
)

# Rows of which only that they are there counts (a reply ends with one): what is in them is not read.
_ONLY_THERE: tuple[str, ...] = ("tool_start", "tool_update", "tool_end", "thinking_end", "usage", "context", "work", "plan")

# (Without what the full-text index takes for a mark: the kana's dots and hyphen, and what stands for a voiced sound alone.)
_ALONE = "\u3005-\u3007\u3040-\u3098\u309d-\u309f\u30a1-\u30fa\u30fc-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U0003ffff"
_CHARACTER = re.compile(f"[{_ALONE}]")
_WORD = re.compile(f"[{_ALONE}]|[^\\W_{_ALONE}]+")


def _folds() -> dict[int, str]:
    """One letter for each that is written with a mark or in another case, where Python would make two of it or leave the mark."""
    found = {}
    for code in range(0xC0, 0x2000):
        parts = unicodedata.normalize("NFD", chr(code))
        if len(parts) > 1 and all(unicodedata.category(mark) == "Mn" for mark in parts[1:]):
            found[code] = parts[0]
    return found


_FOLDS = _folds()


def _folded(text: str) -> str:
    """``text`` without marks and capitals, as long as it is: what is found in one is at the same place in the other."""
    plain = text.translate(_FOLDS).lower()
    return plain if len(plain) == len(text) else text


def _spaced(text: str) -> str:
    """``text`` as it is put among the words: each character that is a word by itself stands alone."""
    return _CHARACTER.sub(r" \g<0> ", text)


def _unmarked(text: str) -> str:
    """What a task agent said without the marks of its Markdown that stand in the midst of a sentence: a page does not show them."""
    return text.replace("`", "").replace("**", "")


def _plain(text: str) -> str:
    """``text`` on one line, and such that SQLite can keep it (no half of a pair)."""
    return " ".join(text.replace("\0", " ").split()).encode("utf-8", "replace").decode("utf-8")


@dataclass(frozen=True, slots=True)
class Sought:
    """What somebody looks for: all of its parts are in one text."""

    match: str
    shown: re.Pattern[str]

    @classmethod
    def of(cls, words: str) -> "Sought | None":
        """What ``words`` asks for; None where there is no word in it."""
        matches, patterns = [], []
        for part in _plain(words).split():
            tokens = _WORD.findall(_folded(part))
            if not tokens:
                continue
            quoted = _spaced(part).replace('"', '""')
            # The last word may be the beginning of a longer one.
            matches.append(f'"{quoted}"' + ("" if _CHARACTER.match(tokens[-1]) else " *"))
            begins = "" if _CHARACTER.match(tokens[0]) else f"(?<![^\\W_{_ALONE}])"
            # Two words are parted by something; a character that is one by itself need not be.
            pattern = begins + re.escape(tokens[0])
            for before, token in zip(tokens, tokens[1:]):
                pattern += ("[\\W_]*" if _CHARACTER.match(before) or _CHARACTER.match(token) else "[\\W_]+") + re.escape(token)
            patterns.append(pattern)
        if not matches:
            return None
        return cls(" AND ".join(matches), re.compile("|".join(sorted(patterns, key=len, reverse=True))))

    def pieces(self, text: str) -> list[dict[str, Any]]:
        """The part of ``text`` where the first of it stands, in pieces that say whether they are what was looked for."""
        plain = _folded(text)
        first = self.shown.search(plain)
        at = first.start() if first is not None else 0
        begin = max(0, at - _BEFORE)
        if begin and (space := text.find(" ", begin, at)) >= 0:
            # Not from the midst of a word, where words are parted.
            begin = space + 1
        end = min(len(text), begin + _SHOWN)
        pieces: list[dict[str, Any]] = []

        def put(piece: str, found: bool) -> None:
            if piece:
                pieces.append({"text": piece, "found": found})

        put("…" if begin else "", False)
        upto = begin
        for hit in self.shown.finditer(plain, begin, end):
            put(text[upto : hit.start()], False)
            put(text[hit.start() : hit.end()], True)
            upto = hit.end()
        put(text[upto:end] + ("…" if end < len(text) else ""), False)
        return pieces


# -- what is read of the ledger -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Text:
    """Something that was said, as it is kept in the file."""

    entry: str
    turn: str | None
    cursor: int
    at: float
    what: str
    who: str
    text: str


@dataclass(frozen=True, slots=True)
class _Plan:
    """What the ledger has that the file does not."""

    # Its last row; and the first and the last of the host's own, by which it is known for the same ledger.
    top: int
    ends: str
    # The commissions something was written of since: the last row of each, and how many there are; the latest first.
    changed: tuple[tuple[str, int, int], ...]
    # The sessions of other programs that are in the file, and were removed from the ledger since.
    gone: tuple[str, ...]


def _plan(conn: sqlite3.Connection, upto: int, ends: str, theirs: Sequence[str]) -> _Plan | None:
    """What was written after the row ``upto``; None where this is not the ledger that was read up to there.

    ``theirs``: the sessions of other programs that are in the file. They
    alone are ever removed from the ledger (``outside_records``).
    """
    def end(which: str) -> list[Any] | None:
        row = conn.execute(
            f"SELECT rowid, commission_id, seq, ts FROM events WHERE commission_id NOT LIKE ? ORDER BY rowid {which} LIMIT 1",
            (f"{OUTSIDE_PREFIX}%",),
        ).fetchone()
        return list(row) if row is not None else None

    def still_there(row: list[Any]) -> bool:
        found = conn.execute("SELECT rowid, commission_id, seq, ts FROM events WHERE rowid = ?", (row[0],)).fetchone()
        return found is not None and list(found) == row

    begins = end("ASC")
    top = int(conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0])
    if upto:
        first, last = json.loads(ends)
        # (An earlier copy of it that was gone on with begins as it did, and has something else where that ended.)
        if first != begins or top < upto or (last is not None and not still_there(last)):
            return None
    changed = conn.execute(
        "SELECT e.commission_id, MAX(e.rowid), COUNT(*) FROM events e LEFT JOIN commissions c ON c.id = e.commission_id "
        "WHERE e.rowid > ? AND (COALESCE(c.session_id, '') != '' OR e.commission_id LIKE ?) "
        "GROUP BY e.commission_id ORDER BY MAX(e.rowid) DESC",
        (upto, f"{OUTSIDE_PREFIX}_%"),
    ).fetchall()
    gone = tuple(
        each for each in theirs if conn.execute("SELECT 1 FROM events WHERE commission_id = ? LIMIT 1", (each,)).fetchone() is None
    )
    return _Plan(top, json.dumps([begins, end("DESC")]), tuple((str(row[0]), int(row[1]), int(row[2])) for row in changed), gone)


def texts_of(made: Normalized) -> list[_Text]:
    """What was said among the entries of a commission: by the user or whoever gave it, and by the task agent.

    Of a turn in which it said nothing itself, what it reported last is what
    it said; of any other, what it reported is not shown
    (``turnView`` of ``frontend/plugin-manager/src/agency/journal/turns.ts``).
    """
    found = []
    spoke = {entry["turn"] for entry in made.entries if entry["type"] == "reply" and entry["text"].strip()}
    reported = {
        entry["turn"]: entry["id"] for entry in made.entries
        if entry["type"] == "report" and entry["status"] != "progress" and entry["turn"] not in spoke
    }
    for entry in made.entries:
        kind = entry["type"]
        if kind == "brief" and entry.get("gone") is not True:
            what, who, text = "brief", str(entry["from"]), entry["text"]
        elif kind == "reply" or (kind == "report" and reported.get(entry["turn"]) == entry["id"]):
            what, who, text = "reply", "", _unmarked(entry["text"])
        elif kind == "ask":
            what, who, text = "answer", "user", str(entry.get("answer") or "")
        else:
            continue
        text = _plain(text)
        if text:
            found.append(_Text(entry["id"], entry["turn"], entry["cursor"], float(entry["at"] or 0.0), what, who, text))
    return found


def _read(conn: sqlite3.Connection, commission_ids: list[str]) -> list[tuple[str, int, list[_Text]]]:
    """What was said in each of these commissions, and the last row it was read to."""
    facts = facts_of(conn, commission_ids)
    rows = rows_of(conn, commission_ids, without=_ONLY_THERE)
    found = []
    for commission_id in commission_ids:
        of = facts.get(commission_id)
        if of is None and commission_id.startswith(OUTSIDE_PREFIX):
            of = Facts(id=commission_id, source="outside", dispatch_text="", status="done")
        mine = rows[commission_id]
        texts = texts_of(normalize(of, mine)) if of is not None and mine else []
        found.append((commission_id, mine[-1].rowid if mine else 0, texts))
    return found


def _sessions_of(
    conn: sqlite3.Connection, commission_ids: Iterable[str], outside: bool, on_board: Collection[str] = ()
) -> dict[str, str]:
    """The session each of these commissions is shown in; those that are shown in none are left out.

    A page shows the session a task agent works in now, also one put away
    (``journal.listing``), those ``on_board`` (with the task agents these
    started and their copies, for as long as they are there), and with
    ``outside`` those the user has in other programs and did not hide.
    """
    from nekopower.host.ledger import AGENT_KINDS, SESSION_KIND_DIALOGUE, SESSION_KIND_OUTSIDE

    kinds = [kind for kind in AGENT_KINDS if kind != SESSION_KIND_DIALOGUE and (outside or kind != SESSION_KIND_OUTSIDE)]
    shown = {
        str(row[0]) for row in conn.execute(
            "SELECT s.id FROM sessions s JOIN agents a ON a.id = s.agent_id AND a.session_id = s.id "
            f"WHERE s.kind IN ({', '.join('?' for _ in kinds)})",
            kinds,
        )
    }
    shown.update(on_board)
    found: dict[str, str] = {}
    wanted = set(commission_ids)
    theirs = sorted(each[len(OUTSIDE_PREFIX) :] for each in wanted if each.startswith(OUTSIDE_PREFIX))
    mine = sorted(each for each in wanted if not each.startswith(OUTSIDE_PREFIX))
    for start in range(0, len(mine), 400):
        some = mine[start : start + 400]
        for row in conn.execute(f"SELECT id, session_id FROM commissions WHERE id IN ({', '.join('?' for _ in some)})", some):
            if row[1] in shown:
                found[str(row[0])] = str(row[1])
    for start in range(0, len(theirs) if outside else 0, 400):
        some = theirs[start : start + 400]
        found.update({
            f"{OUTSIDE_PREFIX}{row[0]}": str(row[0]) for row in conn.execute(
                f"SELECT id, hidden, deleting_at FROM outside_sessions WHERE id IN ({', '.join('?' for _ in some)})", some
            )
            if str(row[0]) in shown or (not row[1] and row[2] is None)
        })
    return found


def _removed(conn: sqlite3.Connection, matching: Iterable[tuple[int, str, int]]) -> set[int]:
    """The numbers of those texts whose row the ledger has no more, whatever became of it, and which the file has still.

    Only what was read of a session of another program is ever removed: it was
    deleted, let go of, or written anew by its own program. The file hears of
    that after the ledger, and later still where something went wrong.
    """
    theirs = [each for each in matching if each[1].startswith(OUTSIDE_PREFIX)]
    rows = sorted({cursor for _number, _commission, cursor in theirs})
    there: set[tuple[int, str]] = set()
    for start in range(0, len(rows), 400):
        some = rows[start : start + 400]
        there.update(
            (int(row[0]), str(row[1]))
            for row in conn.execute(f"SELECT rowid, commission_id FROM events WHERE rowid IN ({', '.join('?' for _ in some)}) AND type != 'notice'", some)
        )
    return {number for number, commission, cursor in theirs if (cursor, commission) not in there}


def _taken_back(conn: sqlite3.Connection, upto: int, taken: Mapping[str, int]) -> set[str]:
    """The commissions something was taken back in after the row the file read them to: what it has of them may be that very thing."""
    return {
        str(row[0]) for row in conn.execute(
            "SELECT commission_id, MAX(rowid) FROM events WHERE rowid > ? AND type = 'taken_back' GROUP BY commission_id", (upto,)
        )
        if int(row[1]) > taken.get(str(row[0]), 0)
    }


# -- the file -------------------------------------------------------------------------------------


def _is_spoiled(failure: BaseException) -> bool:
    """Whether the file itself is what is wrong (not a database, damaged, a table missing, taken away while it was open), and not the disk or a lock."""
    if not isinstance(failure, sqlite3.DatabaseError):
        return False
    code = getattr(failure, "sqlite_errorcode", None) or 0
    return (
        code & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
        or code == sqlite3.SQLITE_READONLY_DBMOVED
        or "no such table" in str(failure)
    )


class _File:
    """The file of what was said. Each call runs on the thread of whoever has it (``JournalSearch._on``)."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._conn: sqlite3.Connection | None = None

    def conn(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        self._path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._conn = self._opened()
        except sqlite3.DatabaseError as failure:
            if not _is_spoiled(failure):
                raise
            self.remove()
            self._conn = self._opened()
        return self._conn

    def _opened(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._path), isolation_level=None, check_same_thread=False)
        try:
            # (One connection has it: no log beside it. What is lost with the power is read again.)
            conn.execute("PRAGMA synchronous=NORMAL")
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version != _VERSION:
                if conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone() is not None:
                    conn.close()
                    self.remove()
                    conn = sqlite3.connect(str(self._path), isolation_level=None, check_same_thread=False)
                    conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("BEGIN IMMEDIATE")
                for statement in _SCHEMA:
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version={_VERSION}")
                conn.execute("COMMIT")
        except BaseException:
            conn.close()
            raise
        return conn

    @property
    def there(self) -> bool:
        return self._conn is not None or self._path.exists()

    def close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            conn.close()

    def remove(self) -> None:
        """Remove it: it is made anew when it is next asked for."""
        self.close()
        for name in (self._path.name, f"{self._path.name}-journal"):
            self._path.with_name(name).unlink(missing_ok=True)

    def _written(self, work: Callable[[sqlite3.Connection], T]) -> T:
        conn = self.conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            result = work(conn)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return result

    # -- how far it goes --

    def upto(self) -> tuple[int, str]:
        """The row of the ledger everything was read to, and which ledger that is."""
        held = dict(self.conn().execute("SELECT key, value FROM meta").fetchall())
        return int(held.get("upto") or 0), held.get("ends") or "[null, null]"

    def taken(self) -> dict[str, int]:
        """The row each commission was read to that a filling, which did not come to its end, read further than all were."""
        return {str(row[0]): int(row[1]) for row in self.conn().execute("SELECT commission, upto FROM taken")}

    def not_taken(self, changed: Sequence[tuple[str, int, int]]) -> list[tuple[str, int, int]]:
        """Of these, the ones not read as far yet by a filling that did not come to its end."""
        taken = self.taken()
        return [each for each in changed if taken.get(each[0], 0) < each[1]]

    def all_taken(self, plan: _Plan) -> None:
        def work(conn: sqlite3.Connection) -> None:
            conn.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (("upto", str(plan.top)), ("ends", plan.ends)),
            )
            conn.execute("DELETE FROM taken WHERE upto <= ?", (plan.top,))

        self._written(work)

    # -- what is in it --

    @staticmethod
    def _out(conn: sqlite3.Connection, rows: Iterable[tuple[int, str]], until: float) -> bool:
        """Take these texts out; False where some may be left, as it is ``until`` by then."""
        for number, text in rows:
            # (The words keep no text: they are taken out by what was put in.)
            conn.execute("INSERT INTO words (words, rowid, text) VALUES ('delete', ?, ?)", (number, _spaced(text)))
            conn.execute("DELETE FROM said WHERE id = ?", (number,))
            if time.monotonic() > until:
                return False
        return True

    def take(self, read: Sequence[tuple[str, int, list[_Text]]]) -> bool:
        """Have in it what was said in each of these commissions, in place of what it had of them.

        False where it is not all in it after ``_SLICE_SECONDS``: given the same again, it goes on.
        """
        until = time.monotonic() + _SLICE_SECONDS

        def work(conn: sqlite3.Connection) -> bool:
            for commission, upto, texts in read:
                had = {
                    _Text(*row[1:]): (int(row[0]), str(row[7]))
                    for row in conn.execute(
                        "SELECT id, entry, turn, cursor, at, what, who, text FROM said WHERE commission = ?", (commission,)
                    )
                }
                now = dict.fromkeys(texts)
                if not self._out(conn, [row for text, row in had.items() if text not in now], until):
                    return False
                for text in now:
                    if text in had:
                        continue
                    number = conn.execute(
                        "INSERT INTO said (commission, entry, turn, cursor, at, what, who, text) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (commission, text.entry, text.turn, text.cursor, text.at, text.what, text.who, text.text),
                    ).lastrowid
                    conn.execute("INSERT INTO words (rowid, text) VALUES (?, ?)", (number, _spaced(text.text)))
                    if time.monotonic() > until:
                        return False
                conn.execute(
                    "INSERT INTO taken (commission, upto) VALUES (?, ?) ON CONFLICT (commission) DO UPDATE SET upto = excluded.upto",
                    (commission, upto),
                )
            return True

        return self._written(work)

    def forget(self, commissions: Iterable[str]) -> bool:
        """Have nothing in it of these commissions. False where that is not done after ``_SLICE_SECONDS``, as with ``take``."""
        until = time.monotonic() + _SLICE_SECONDS

        def work(conn: sqlite3.Connection) -> bool:
            for commission in commissions:
                rows = conn.execute("SELECT id, text FROM said WHERE commission = ?", (commission,)).fetchall()
                if not self._out(conn, rows, until):
                    return False
                conn.execute("DELETE FROM taken WHERE commission = ?", (commission,))
            return True

        return self._written(work)

    def theirs(self) -> list[str]:
        """The sessions of other programs something is in it of."""
        return [
            str(row[0]) for row in self.conn().execute(
                "SELECT DISTINCT commission FROM said WHERE commission > ? AND commission < ?",
                (OUTSIDE_PREFIX, OUTSIDE_PREFIX[:-1] + chr(ord(OUTSIDE_PREFIX[-1]) + 1)),
            )
        ]

    def matching(self, sought: Sought) -> list[tuple[int, str, int]]:
        """The numbers of all texts it is found in, with the commission and the row of each, the latest first."""
        return [
            (int(row[0]), str(row[1]), int(row[2]))
            for row in self.conn().execute(
                "SELECT s.id, s.commission, s.cursor FROM words JOIN said s ON s.id = words.rowid WHERE words MATCH ? "
                "ORDER BY s.at DESC, s.cursor DESC",
                (sought.match,),
            )
        ]

    def places(self, numbers: Sequence[int], sought: Sought) -> dict[int, dict[str, Any]]:
        """Of these texts, what a page is told of each. One that was replaced meanwhile is left out."""
        found = {}
        for start in range(0, len(numbers), 400):
            some = numbers[start : start + 400]
            for row in self.conn().execute(
                "SELECT id, commission, entry, turn, cursor, at, what, who, text FROM said "
                f"WHERE id IN ({', '.join('?' for _ in some)})",
                some,
            ):
                found[int(row[0])] = {
                    "commission": row[1], "entry": row[2], "turn": row[3], "cursor": row[4], "at": row[5],
                    "what": row[6], "from": row[7], "pieces": sought.pieces(row[8]),
                }
        return found


class JournalSearch:
    """Looks for words in what was said in the sessions, and keeps the file that is looked in."""

    def __init__(self, ledger: Any, path: Callable[[], Path]) -> None:
        self._ledger = ledger
        self._path = path
        self._file: _File | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._filling: asyncio.Task[None] | None = None
        # Held from where the ledger is read to where that is in the file: what is forgotten in between would come back.
        self._reading = asyncio.Lock()
        self._closed = False

    async def _on(self, work: Callable[[_File], T]) -> T:
        """Run ``work`` on the thread that has the file."""
        if self._closed:
            raise RuntimeError("what was said is looked through no more")
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nekopower-search")

        def call() -> T:
            if self._file is None:
                self._file = _File(self._path())
            return work(self._file)

        try:
            return await asyncio.get_running_loop().run_in_executor(self._executor, call)
        except (sqlite3.Error, OSError) as failure:
            if _is_spoiled(failure):
                raise
            raise SearchUnavailable(type(failure).__name__) from failure

    async def _through(self, work: Callable[[_File], bool]) -> None:
        """Have ``work`` done a stretch at a time, until it says it is through: whoever looks for something gets in between."""
        while not await self._on(work):
            pass

    # -- filling it --

    async def _fill(self) -> None:
        (upto, ends), theirs = await self._on(lambda file: (file.upto(), file.theirs()))
        plan = await self._ledger.read(lambda conn: _plan(conn, upto, ends, theirs))
        if plan is None:
            # Another ledger than the one it was made of.
            await self._on(_File.remove)
            plan = await self._ledger.read(lambda conn: _plan(conn, 0, "", ()))
        if plan.gone:
            async with self._reading:
                await self._through(lambda file: file.forget(plan.gone))
        left = await self._on(lambda file: file.not_taken(plan.changed))
        while left:
            some, rows = [], 0
            while left and len(some) < _COMMISSIONS_AT_A_TIME and rows < _ROWS_AT_A_TIME:
                commission, _top, many = left.pop(0)
                some.append(commission)
                rows += many
            async with self._reading:
                read = await self._ledger.read(lambda conn, ids=some: _read(conn, ids))
                await self._through(lambda file, found=read: file.take(found))
        await self._on(lambda file: file.all_taken(plan))

    async def _filled(self) -> None:
        try:
            await self._fill()
        except sqlite3.DatabaseError as failure:
            if not _is_spoiled(failure):
                raise
            await self._on(_File.remove)
            try:
                await self._fill()
            except sqlite3.DatabaseError as again:
                raise SearchUnavailable(type(again).__name__) from again

    async def _caught_up(self) -> bool:
        """Have in the file what is on record by now; False where that takes longer than ``WAIT_SECONDS`` (it goes on)."""
        loop = asyncio.get_running_loop()
        until = loop.time() + WAIT_SECONDS
        while True:
            # One that was under way may have looked before the last was written.
            mine = self._filling is None or self._filling.done()
            if mine:
                self._filling = asyncio.ensure_future(self._filled())
                # (Told to whoever waits for it; where nobody does any more, to nobody.)
                self._filling.add_done_callback(lambda task: task.cancelled() or task.exception())
            filling = self._filling
            assert filling is not None
            done, _ = await asyncio.wait({filling}, timeout=max(0.0, until - loop.time()))
            if not done:
                return False
            if mine:
                filling.result()
                return True

    # -- looking in it --

    async def find(
        self, words: str, *, outside: bool, on_board: Collection[str] = (), session: str | None = None, offset: int = 0
    ) -> dict[str, Any]:
        """Return ``{"found", "next", "whole"}``: the sessions in which ``words`` were said, the one where that was last first.

        Each with how many texts they are in (``total``) and the latest
        places (``places``); more of them of one ``session`` that is asked
        for alone. ``offset`` goes on from where an answer ended (``next``;
        None at the end): in the sessions, or in the places of the one asked
        for alone. ``on_board``: the sessions that are on the board, the ones
        there alone among them. Without ``outside``, nothing of the sessions
        the user has in other programs. ``whole`` is False while not all that
        is on record was looked through: asked again, it tells of more.

        Raises ``SearchUnavailable`` where the file cannot be had.
        """
        sought = Sought.of(words)
        if sought is None:
            return {"found": [], "next": None, "whole": True}
        whole = await self._caught_up()
        try:
            matching, (upto_row, _ends), taken = await self._on(lambda file: (file.matching(sought), file.upto(), file.taken()))
        except sqlite3.DatabaseError as failure:
            if not _is_spoiled(failure):
                raise
            # Found out only now: it is made anew, and is asked again.
            await self._on(_File.remove)
            return {"found": [], "next": None, "whole": False}
        shown_in, removed, taken_back = await self._ledger.read(
            lambda conn: (
                _sessions_of(conn, {each[1] for each in matching}, outside, on_board), _removed(conn, matching), _taken_back(conn, upto_row, taken)
            )
        )
        # What is held back for that is told once the file has heard of it: until then this is not all there is.
        whole = whole and not any(commission in taken_back for _number, commission, _cursor in matching)
        by_session: dict[str, list[int]] = {}
        for number, commission, _cursor in matching:
            of = shown_in.get(commission)
            if of is not None and number not in removed and commission not in taken_back and (session is None or of == session):
                by_session.setdefault(of, []).append(number)
        if session is None:
            page = {of: all_of_it[:PLACES_EACH] for of, all_of_it in list(by_session.items())[offset : offset + PAGE_SESSIONS]}
            upto, among = offset + len(page), len(by_session)
        else:
            page = {of: all_of_it[offset : offset + PLACES_OF_ONE] for of, all_of_it in by_session.items()}
            upto, among = offset + sum(map(len, page.values())), sum(map(len, by_session.values()))
        numbers = [number for some in page.values() for number in some]
        of_number = {number: commission for number, commission, _cursor in matching}
        # (Made anew in between, the file may have given a number to something else that was said.)
        places = {
            number: place for number, place in (await self._on(lambda file: file.places(numbers, sought))).items()
            if place["commission"] == of_number[number]
        }
        found = [
            {"session": of, "total": len(by_session[of]), "places": [places[number] for number in some if number in places]}
            for of, some in page.items()
        ]
        return {"found": [each for each in found if each["places"]], "next": upto if upto < among else None, "whole": whole}

    async def forget_theirs(self, outside_id: str) -> None:
        """Forget what was said in a session of another program, once it is removed from the ledger. Where there is no file, none is made."""
        async with self._reading:
            await self._through(lambda file: file.forget([f"{OUTSIDE_PREFIX}{outside_id}"]) if file.there else True)

    async def close(self) -> None:
        """End what is under way and close the file."""
        self._closed = True
        filling, self._filling = self._filling, None
        if filling is not None and not filling.done():
            filling.cancel()
            await asyncio.wait({filling})
        executor, self._executor = self._executor, None
        if executor is not None:
            file, self._file = self._file, None
            try:
                if file is not None:
                    await asyncio.get_running_loop().run_in_executor(executor, file.close)
            finally:
                executor.shutdown(wait=False)
