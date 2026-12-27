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

"""The entries of a session's journal, made of the rows of the ledger as they are read.

``normalize`` takes the rows of one commission (``events``, by ``rowid``) and
returns its entries and the outline of its turns, in the shape of
``frontend/plugin-manager/src/agency/journal/types.ts`` and of
``docs/design/nekopower-agency/03-session-journal-and-stream.md`` section 4.
Nothing written is changed: the same rows give the same entries.

Every entry says where it begins (``cursor``, the ``rowid`` of its first
row) and how new it is (``rev``, the ``rowid`` of the latest row that went
into it): a call that ends, a question that is answered, a turn that ends
and a task agent it started whose state changed all make it newer. Its id
stays as it grows.

A turn runs from a ``turn_start`` row, which the host writes as a run of
the session shows itself at work, to the ``ended`` row of that run. What was
said to the commission while no turn was under way goes into the turn that
follows it (it is what that turn was started with); a turn is as old as the
first of that (``cursor``), so that it comes first. What the commission was
given is told with the time it was filed (``at``), also where it waited for
its turn. A commission that never got to work (its runtime could not be
started) has a turn all the same, ended ``blocked``. What belongs to no turn
has ``turn`` None.

Rows of a kind not known here are passed over, as the timeline does.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from nekopower.host.journal import kinds
from nekopower.host.journal.text import head, tail, units
from nekopower.host.media_artifacts import artifact_id

# How much of a text an entry carries, in UTF-16 code units.
PREVIEW_UNITS = 4000
# How much of what a turn was told its outline carries.
OUTLINE_BRIEF_UNITS = 200

# Who a commission is from, by its source (``ledger.SOURCES``).
_FROM_SOURCE: dict[str, tuple[str, bool]] = {
    "dispatch": ("character", False),
    "promised": ("character", False),
    "task_agent": ("familiar", False),
    "session": ("familiar", False),
    "ask": ("familiar", False),
    "cron": ("schedule", False),
    "console": ("user", True),
    # What the user said to another program, before this one went on with it or beside it.
    "outside": ("user", True),
}
# How a run ended (``EndedEvent.reason``), as a turn ends.
_END_OF_RUN: dict[str, str] = {"completed": "done", "aborted": "stopped", "error": "failed", "closed": "closed"}
# How a commission ended, as a turn ends: of a turn its run did not end (the host went away meanwhile).
_END_OF_STATUS: dict[str, str] = {"done": "done", "failed": "failed", "cancelled": "stopped", "blocked": "blocked"}
_REPORT_STATUS: dict[str, str] = {
    "progress": "progress", "waiting": "need_reply", "ready": "done", "blocked": "blocked", "failed": "failed",
}
# Rows that are a notice, by the code a page has words for.
_NOTICES: dict[str, tuple[str, str]] = {
    "woken": ("woken", "info"),
    "runtime_fallback": ("runtime_fallback", "warn"),
    "model_fallback": ("model_fallback", "warn"),
    "capability_denied": ("capability_denied", "warn"),
    "queued": ("queued", "info"),
    "lesson": ("lesson", "info"),
    "runtime_changed": ("runtime_changed", "info"),
}
# The notice that a task agent it started has handed back what it found or did.
CHILD_RESULT = "child_result"
# The notice that stands where something it said or did could not be put on record.
NOT_ON_RECORD = "not_on_record"
# A child's state, by the status of the commission it was started for.
_CHILD_STATE: dict[str, str] = {
    "queued": "working", "working": "working", "waiting_user": "waiting_user",
    "done": "done", "failed": "failed", "blocked": "failed", "cancelled": "failed",
}
_ENDED = frozenset({"done", "failed", "cancelled", "blocked"})
# The longest a call's output is kept whole as it runs (``fulltext.FullTexts.put``), in bytes.
_OUTPUT_KEPT_MAX = 4 * 1024 * 1024
# Calls an entry of their own tells of already: a report, and a lesson noted.
_TOLD_OTHERWISE = frozenset({"report", "note_lesson"})
# The tool of the host's one call of which starts several task agents.
_STARTS_SEVERAL = frozenset({"start_team"})
_DENIED_MARKS = ("permission denied",)


@dataclass(frozen=True, slots=True)
class Row:
    """One row of ``events``."""

    rowid: int
    seq: int
    ts: float
    type: str
    payload: Mapping[str, Any]


def _asked_by(payload: Mapping[str, Any]) -> dict[str, Any]:
    """``request``: the number of the page's request that what was said came with, where it had one."""
    number = payload.get("_request")
    return {"request": number} if isinstance(number, str) and number else {}


@dataclass(frozen=True, slots=True)
class Facts:
    """What the journal needs of a commission besides its rows."""

    id: str
    source: str
    dispatch_text: str
    status: str
    # The name of the task agent that filed it, of one a task agent started.
    filed_by: str = ""
    # The user's own words, where they came with it.
    user_text: str = ""
    # Whoever put down last how it stands is this host, as it runs now: a run of it that did not say it ended is
    # under way. (Not of one an earlier host left so: that run went away with it.)
    here: bool = False

    @property
    def given(self) -> str:
        """What it was given, as a brief shows it: what the user wrote to a session in the agency is kept
        whole only as their words (``dispatch_text`` is cut short)."""
        return (self.user_text or self.dispatch_text) if self.source == "console" else self.dispatch_text


@dataclass(frozen=True, slots=True)
class Child:
    """A task agent a commission started, as an entry tells of it: by the commission it was started for."""

    commission_id: str
    session_id: str
    name: str
    preset: str
    avatar: str
    runtime: str
    status: str
    # The ``rowid`` of its latest change of status.
    rev: int


@dataclass(slots=True)
class Normalized:
    entries: list[dict[str, Any]] = field(default_factory=list)
    outlines: list[dict[str, Any]] = field(default_factory=list)
    # The latest of what the entries are at; 0 with none.
    rev: int = 0


def _bump(entry: dict[str, Any], rowid: int) -> None:
    if rowid > entry["rev"]:
        entry["rev"] = rowid


def _full(commission_id: str, seq: int, name: str, size: Any) -> dict[str, Any] | None:
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        return None
    return {"commission": commission_id, "seq": seq, "field": name, "size": size}


def _preview(value: Any) -> str:
    if isinstance(value, str):
        return head(value, PREVIEW_UNITS)
    if value is None:
        return ""
    import json

    return head(json.dumps(value, ensure_ascii=False, default=str), PREVIEW_UNITS)


def _files(value: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if not isinstance(value, list):
        return found
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            continue
        status = item.get("status") if item.get("status") in ("added", "modified", "deleted", "renamed") else "modified"
        found.append(
            {
                "path": item["path"],
                "status": status,
                "added": item.get("added") if isinstance(item.get("added"), int) else None,
                "deleted": item.get("deleted") if isinstance(item.get("deleted"), int) else None,
                "patch": item.get("patch") if isinstance(item.get("patch"), str) else None,
            }
        )
    return found


def _code_of(reason: str | None) -> str | None:
    """The code of why a turn ended, of what the host itself puts down in one set sentence: a page has words of its own for it."""
    from nekopower.host.ledger import HOST_ENDED_REASON, HOST_SHUT_DOWN_REASON
    from nekopower.runtime.protocol import PROCESS_EXITED_ERROR

    return {
        PROCESS_EXITED_ERROR: "process_exited",
        # Closed by the user, or gone some other way: found out as it starts again.
        HOST_SHUT_DOWN_REASON: "host_ended", HOST_ENDED_REASON: "host_ended",
    }.get(reason or "")


def _say_why(turn: dict[str, Any], reason: str, code: str | None = None) -> None:
    """Put down why a turn ended, and its code: a code from before is of another reason."""
    turn["reason"] = reason
    code = code or _code_of(reason)
    if code:
        turn["code"] = code
    else:
        turn.pop("code", None)


def _denied(text: str) -> bool:
    plain = text.strip().lower()
    if plain.startswith("error:"):
        plain = plain[len("error:") :].strip()
    return plain.startswith(_DENIED_MARKS)


class _Builder:
    def __init__(self, facts: Facts, children: Mapping[str, Child]) -> None:
        self.facts = facts
        self.children = children
        self.entries: list[dict[str, Any]] = []
        self.turn: dict[str, Any] | None = None
        self.last_turn: dict[str, Any] | None = None
        # What was said while no turn was under way: it goes into the next one.
        self.waiting: list[dict[str, Any]] = []
        self.reply: dict[str, Any] | None = None
        self.thoughts: dict[int, dict[str, Any]] = {}
        self.calls: dict[str, dict[str, Any]] = {}
        # Of each call still running, the end of its output (no more than a preview), and those
        # of which a piece was left out of the whole.
        self.output: dict[str, str] = {}
        self.broken: set[str] = set()
        self.open_ask: dict[str, Any] | None = None
        # A question the commission stopped waiting on, whose answer is written after that (a report's).
        self.answering: dict[str, Any] | None = None
        self.left_waiting = 0
        # The row by which the commission last ended.
        self.over = 0
        self.first: Row | None = None
        # A session of another program was given nothing by the host: each of its turns says what the user said.
        self.briefed = facts.source == "outside"
        # How the commission ended while its run went on (its run ends a moment later, and the turn with it).
        self.ending: tuple[Row, str, str | None] | None = None
        # The latest row by which it was moved into the session it is in: all of it is new there from it.
        self.moved = 0
        # The turn of a commission that ended before it got to work, while it is its latest: what is
        # written of that after (why it could not start, that its run is over) is of this one.
        self.unstarted: dict[str, Any] | None = None
        # Taken up again after it ended, with no turn since: ending again before it gets to work is
        # a turn of its own.
        self.reopened = False
        # What the user said and it was not told as it ended (``status``), by the entry that shows it: marked so
        # until the commission goes on, which it is told it with. Of one that is done it stays so.
        self.unsaid: set[str] = set()
        # Those of them nobody is to be told any more, whatever becomes of the commission.
        self.given_up: set[str] = set()
        # What the user said to one it goes on with, which that did not hear (``to_tell_carry``): put down as this one is
        # started, it was said before all that was said to this one, and where a turn begins it stands there; before what the
        # commission was given (0) or after it (2).
        self.carried: dict[str, int] = {}
        # What the user said and is still to be heard, by the ledger: shown so (``unheard``) while somebody is about to hear it.
        self.waits: set[str] = set()
        # The question an answer is shown with, by what the answer's own entry would be called.
        self.answers: dict[str, dict[str, Any]] = {}
        # What the user redirected it with: it begins the next turn, and is shown from there on (its
        # runtime may still refuse it, ``_on_error``: what was shown could not be taken back).
        self.redirects: list[Row] = []
        # A task agent started by a call not written yet, by that call's id: the host writes that it
        # started one as the call is made, the call is written as its runtime puts it out.
        self.unclaimed: dict[str, list[tuple[Row, Mapping[str, Any]]]] = {}
        # Of what a turn begins with, which comes first, by the entry's id: they may be at one row.
        self.ranks: dict[str, int] = {}
        # The last row that was read.
        self.latest = 0

    # -- making entries --------------------------------------------------

    def _entry(self, entry_type: str, row: Row, /, *, id_: str | None = None, **values: Any) -> dict[str, Any]:
        entry = {
            "type": entry_type,
            "id": id_ or f"{self.facts.id}:{row.seq}",
            "cursor": row.rowid,
            "rev": row.rowid,
            "at": row.ts,
            "turn": self.turn["id"] if self.turn is not None else None,
            "commission": self.facts.id,
            **values,
        }
        self.entries.append(entry)
        return entry

    def _brief(self, row: Row, who: str, human: bool, text: str, *, name: str = "", id_: str | None = None, **more: Any) -> dict[str, Any]:
        values: dict[str, Any] = {"from": who, "human": human, "text": text, **more}
        if name:
            values["name"] = name
        entry = self._entry("brief", row, id_=id_, **values)
        if entry["id"] in self.unsaid or entry["id"] in self.given_up:
            entry["unsaid"] = True
        if entry["id"] in self.given_up:
            entry["given_up"] = True
        if self.turn is None:
            self.waiting.append(entry)
        return entry

    def _given(self, row: Row) -> dict[str, Any]:
        """The brief that tells what the commission was given, made at ``row``. Once.

        By the row it was filed with, whichever row it is made at: it is the
        same one while it waits for its turn and in the turn it begins. It
        was said when it was filed, also where work on it began later.
        """
        self.briefed = True
        who, human = _FROM_SOURCE.get(self.facts.source, ("host", False))
        first = self.first or row
        asked = _asked_by(first.payload)
        if asked and first.type == "created":
            # The run it was filed for (``Ledger.run_of``): what a page that takes it back is to stop, and none since.
            asked["run"] = first.rowid
        given = self._brief(
            row, who, human, self.facts.given, name=self.facts.filed_by, id_=f"{self.facts.id}:{first.seq}", given=True, **asked,
        )
        if first.type == "created":
            given["at"] = first.ts
        return given

    def _open_turn(self, row: Row) -> dict[str, Any]:
        if self.turn is not None:
            self._close_turn(row, "closed", None)
        turn_id = f"{self.facts.id}/{row.seq}"
        turn = {
            "type": "turn",
            "id": turn_id,
            "cursor": min([row.rowid, *(entry["cursor"] for entry in self.waiting)]),
            "rev": row.rowid,
            # (What is carried along was said to another, whenever that was.)
            "at": min([row.ts, *(entry["at"] for entry in self.waiting if entry["id"] not in self.carried)]),
            "turn": turn_id,
            "commission": self.facts.id,
            "ended_at": None,
            "end": None,
            "usage": {"requests": 0, "tokens": 0},
        }
        self.entries.append(turn)
        self.turn = turn
        self.reply = None
        self.unstarted = None
        self.reopened = False
        waiting, self.waiting = self.waiting, []
        redirects, self.redirects = self.redirects, []
        # It begins with what the commission was given, where it was not told that yet, and then with
        # what was said to it since, in the order it was said. All of it as of this row: a page that
        # looks on is told of it at once and in this order.
        said = [
            *waiting,
            *(self._brief(each, "user", True, str(each.payload.get("text") or ""), **_asked_by(each.payload)) for each in redirects),
        ]
        if not self.briefed:
            said.append(self._given(row))
        for rank, entry in enumerate(self._as_said(said)):
            entry["turn"] = turn_id
            # (What it was given, and what is carried along, may be of later rows than what was said to it while it waited.)
            is_first = entry.get("given") or entry["id"] in self.carried
            entry["cursor"] = turn["cursor"] if is_first else max(entry["cursor"], turn["cursor"])
            _bump(entry, row.rowid)
            self.ranks[entry["id"]] = rank
        return turn

    def _as_said(self, entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """Return what a commission is told as it begins in the order it was said, whenever it was put down."""
        return sorted(entries, key=lambda entry: (1 if entry.get("given") else self.carried.get(entry["id"], 3), entry["cursor"]))

    def _close_turn(self, row: Row, end: str, reason: str | None, code: str | None = None) -> None:
        turn = self.turn
        if turn is None:
            return
        turn["ended_at"] = row.ts
        turn["end"] = end
        if reason or code:
            _say_why(turn, reason or "", code)
        _bump(turn, row.rowid)
        # No call of this turn is written after it.
        self.unclaimed.clear()
        for call in self.calls.values():
            if call["turn"] == turn["id"] and call["state"] == "running":
                call["state"] = "interrupted"
                call["ended_at"] = row.ts
                call["result_size"] = None
                _bump(call, row.rowid)
        for thought in self.thoughts.values():
            if thought["turn"] == turn["id"] and thought["ended_at"] is None:
                thought["ended_at"] = row.ts
                _bump(thought, row.rowid)
        self.thoughts.clear()
        self.last_turn, self.turn, self.reply = turn, None, None

    def _goes_on(self, row: Row) -> None:
        """Make the turn under way, and what of it ``_close_turn`` would end with it, as new as ``row``."""
        turn = self.turn
        if turn is None:
            return
        _bump(turn, row.rowid)
        for call in self.calls.values():
            if call["turn"] == turn["id"] and call["state"] == "running":
                _bump(call, row.rowid)
        for thought in self.thoughts.values():
            if thought["turn"] == turn["id"] and thought["ended_at"] is None:
                _bump(thought, row.rowid)

    def _blocked_turn(self, row: Row, reason: str, code: str | None, more: Mapping[str, Any], at_work: bool) -> None:
        """A turn for a commission that could not get to work: with what it was given, ended at once.

        Of one that was ``at_work``, the turn that ended is what this is said
        of. ``more`` goes with the code.
        """
        ended = self.last_turn
        if at_work and self.turn is None and ended is not None:
            ended["end"] = "blocked"
            _say_why(ended, reason, code)
            ended.update(more)
            _bump(ended, row.rowid)
            return
        self._could_not_start(row, reason, code)
        if self.last_turn is not None:
            self.last_turn.update(more)

    def _could_not_start(self, row: Row, reason: str, code: str | None) -> None:
        """The turn of a commission that never got to work: the one that ended before it could, or one of its own."""
        unstarted = self.unstarted
        if self.turn is None and unstarted is not None and unstarted is self.last_turn:
            # It ended already, before it could start: this says why.
            unstarted["end"] = "blocked"
            _say_why(unstarted, reason, code)
            _bump(unstarted, row.rowid)
            return
        self._turn_ended_at_once(row, "blocked", reason, code)

    def _turn_ended_at_once(self, row: Row, end: str, reason: str | None, code: str | None = None) -> None:
        if self.turn is None:
            if not self.briefed and self.first is not None:
                # What it was given, as the row it was filed with (before what was said to it while it waited).
                self._given(self.first)
            self._open_turn(row)
        self._close_turn(row, end, reason, code)

    # -- reading rows ----------------------------------------------------

    def take(self, row: Row) -> None:
        self.latest = row.rowid
        if self.first is None:
            self.first = row
        handler = getattr(self, f"_on_{row.type}", None)
        if handler is not None:
            handler(row, row.payload)
            return
        notice = _NOTICES.get(row.type)
        if notice is not None:
            self._notice(row, *notice)

    def _notice(self, row: Row, code: str, level: str) -> None:
        payload = row.payload
        params: dict[str, Any] = {}
        detail = ""
        if row.type == "model_fallback":
            params["model"] = str(payload.get("to_model") or "")
            detail = str(payload.get("reason") or "")
        elif row.type == "runtime_changed":
            params["runtime"] = str(payload.get("runtime") or "")
        elif row.type == "runtime_fallback":
            params["runtime"] = str(payload.get("runtime") or payload.get("to") or "")
            detail = str(payload.get("reason") or "")
        elif row.type == "capability_denied":
            params["capability"] = str(payload.get("capability") or "")
            detail = str(payload.get("reason") or "")
        values: dict[str, Any] = {"code": code, "level": level}
        if params:
            values["params"] = params
        if detail:
            values["detail"] = detail
        self._entry("notice", row, **values)

    def _on_moved_to_session(self, row: Row, payload: Mapping[str, Any]) -> None:
        self.moved = max(self.moved, row.rowid)

    def _on_turn_start(self, row: Row, payload: Mapping[str, Any]) -> None:
        self._open_turn(row)

    def _on_opened(self, row: Row, payload: Mapping[str, Any]) -> None:
        # (A turn begins with it already, ``_open_turn``; one from before turns were written has none.)
        if not self.briefed:
            self._given(row)

    def _on_told(self, row: Row, payload: Mapping[str, Any]) -> None:
        human = payload.get("human") is not False
        # ``unheard``: the task agent has none of it yet, and may never have, should the user take it back.
        entry = self._brief(row, "user" if human else "host", human, str(payload.get("text") or ""), **_asked_by(payload))
        if payload.get("_earlier"):
            # ``earlier``: said to an earlier commission, and to this one with what it was given; the user said nothing just then.
            entry["earlier"] = True
            entry["at"] = float(payload.get("_said_at") or row.ts)
            self.carried[entry["id"]] = 0 if payload["_earlier"] == "first" else 2
            if payload.get("_asked"):
                # An answer: what was asked stands with that commission alone.
                entry["asked"] = str(payload["_asked"])
        if payload.get("_waits") is True:
            self.waits.add(entry["id"])
            entry["unheard"] = True

    def _on_waits_no_more(self, row: Row, payload: Mapping[str, Any]) -> None:
        of = payload.get("of")
        ids = {f"{self.facts.id}:{seq}" for seq in (of if isinstance(of, list) else ())}
        self.waits -= ids
        # (Those alone: this may be written once the commission is over, or stuck, and says nothing of the rest.)
        self._show_as_waiting(row, ids, False)
        if payload.get("void") is True:
            # Nor was it heard: nobody is to be told it any more, whatever becomes of the commission.
            self.given_up |= ids
            for entry in filter(None, map(self._shown_as, ids)):
                if "given_up" not in entry:
                    entry["unsaid"] = entry["given_up"] = True
                    _bump(entry, row.rowid)

    def _shown_as(self, id_: str) -> dict[str, Any] | None:
        """The entry that shows what the user said in a row: of an answer, that of its question."""
        return self.answers.get(id_) or next((each for each in self.entries if each["type"] == "brief" and each["id"] == id_), None)

    def _show_as_waiting(self, row: Row, ids: set[str], waits: bool) -> None:
        """Show these of what the user said as still to be heard, or not any more."""
        for entry in self.entries:
            if entry["id"] not in ids or waits == ("unheard" in entry):
                continue
            if waits:
                entry["unheard"] = True
            else:
                del entry["unheard"]
            _bump(entry, row.rowid)

    def _on_taken_back(self, row: Row, payload: Mapping[str, Any]) -> None:
        if "text" in payload:
            # What was said, and is no ``told`` any more: it stood where it was said until it was taken back (below).
            self._on_told(row, payload)
            return
        if "of" in payload:
            self._gone(row, f"{self.facts.id}:{payload['of']}")
            return
        if payload.get("to"):
            # That it was taken up again, and with it that what waited before that was no more to be shown as not said:
            # a page has that as of a later row, and takes this for what it is only as of one later still.
            for entry in self.entries:
                if entry.get("unsaid"):
                    _bump(entry, row.rowid)
        never = self.unstarted
        if payload.get("all") is not True or self.turn is not None or never is None or never is not self.last_turn:
            return
        # The user took it back before it began: nothing of it is told.
        self.entries = [entry for entry in self.entries if entry["turn"] not in (None, never["id"])]

    def _gone(self, row: Row, id_: str) -> None:
        """The user took back what they said: nothing of it is told. A page that has it in a turn is told that it is ``gone``; between turns it is not there."""
        self.waits.discard(id_)
        entry = next((each for each in self.entries if each["id"] == id_), None)
        if entry is None:
            return
        if entry["turn"] is None:
            self.entries = [each for each in self.entries if each is not entry]
            self.waiting = [each for each in self.waiting if each is not entry]
            return
        entry.pop("unheard", None)
        entry.pop("unsaid", None)
        entry.update(gone=True, text="")
        _bump(entry, row.rowid)

    def _on_redirected(self, row: Row, payload: Mapping[str, Any]) -> None:
        self.redirects.append(row)

    def _answered_one(self, question_id: str = "") -> dict[str, Any] | None:
        """The question an answer that comes now is the answer to: the one asked, or the one just left; where the answer names another, that one."""
        ask = self.open_ask or self.answering
        if question_id and (ask is None or ask["question_id"] not in ("", question_id)):
            # One asked before, whose answer is put on record late: what is asked now waits on.
            return next((each for each in self.entries if each["type"] == "ask" and each["question_id"] == question_id), None)
        self.open_ask = self.answering = None
        return ask

    def _asked_no_more(self, ask: dict[str, Any], state: str, row: Row) -> None:
        """A question is answered, or withdrawn, as ``row`` says. Since when nobody waits for its answer is of the first row that says so."""
        ask["state"] = state
        if ask["ended_at"] is None:
            ask["ended_at"] = row.ts
        _bump(ask, row.rowid)

    def _on_answered(self, row: Row, payload: Mapping[str, Any]) -> None:
        # What the user said, where the row keeps it apart from what its runtime was given (an answer
        # taken up after its session closed is given as the runtime reads answers).
        said = str(payload.get("said") or payload.get("text") or "")
        ask = self._answered_one(str(payload.get("_question") or ""))
        if ask is not None:
            self.answers[f"{self.facts.id}:{row.seq}"] = ask
            # (Else shown with its question already, as the tool that asked was given it (``tool_answered``): it was
            # not told after all, and is told the session as the user's words.)
            if ask.get("answer") is None:
                self._asked_no_more(ask, "answered", row)
                ask["answer"] = said
            return
        if payload.get("asked_by_tool") is True:
            # What a copy was answered, put on record to go back with the commission: the question
            # it answers says so already (``tool_answered``); nothing the user said besides.
            return
        self._brief(row, "user", True, said)

    def _on_tool_answered(self, row: Row, payload: Mapping[str, Any]) -> None:
        ask = self._answered_one()
        if ask is None:
            return
        self._asked_no_more(ask, "answered", row)
        if payload.get("choice"):
            ask["choice"] = str(payload.get("choice"))
        ask["answer"] = str(payload.get("text") or "")

    def _on_question_withdrawn(self, row: Row, payload: Mapping[str, Any]) -> None:
        ask = self._answered_one()
        if ask is not None:
            self._asked_no_more(ask, "withdrawn", row)

    def _on_asked(self, row: Row, payload: Mapping[str, Any]) -> None:
        self.answering = None
        if self.open_ask is not None:
            # Another in its place: the one before is no longer asked.
            self._asked_no_more(self.open_ask, "withdrawn", row)
        tool_kind = payload.get("tool_kind")
        self.open_ask = self._entry(
            "ask",
            row,
            question_id=str(payload.get("question_id") or ""),
            kind=str(payload.get("kind") or "questions"),
            tool_kind=tool_kind if tool_kind in kinds.TOOL_KINDS else None,
            summary=str(payload.get("summary") or ""),
            state="open",
            ended_at=None,
        )

    def _on_status(self, row: Row, payload: Mapping[str, Any]) -> None:
        self._stands(row, payload)
        # Over, or stuck, nobody is about to hear it: what was not said is told by ``unsaid``. Taken up again, it is.
        self._show_as_waiting(row, self.waits, payload.get("to") not in _ENDED)
        untold = payload.get("_untold")
        unsaid = {f"{self.facts.id}:{seq}" for seq in untold} if isinstance(untold, list) else set()
        if payload.get("to") in ("done", "cancelled"):
            self.waits.clear()
        for changed in (unsaid ^ self.unsaid) - self.given_up:
            entry = self._shown_as(changed)
            if entry is None:
                continue
            if changed in unsaid:
                entry["unsaid"] = True
            else:
                entry.pop("unsaid", None)
            _bump(entry, row.rowid)
        self.unsaid = unsaid

    def _stands(self, row: Row, payload: Mapping[str, Any]) -> None:
        became = str(payload.get("to") or "")
        if payload.get("from") == "waiting_user" and became != "waiting_user":
            self.left_waiting = row.rowid
            if self.open_ask is not None:
                # It waits no more: the question is over as of this row (a page is told so before the
                # session's row that no longer has it). What it was answered is written after it, where so.
                ask, self.open_ask = self.open_ask, None
                self._asked_no_more(ask, "withdrawn" if became in _ENDED else "answered", row)
                self.answering = ask
        if became not in _ENDED:
            if self.ending is not None and self.turn is not None:
                # Read before this as ended as the commission did (``finish``), the turn goes on after
                # all: it, and what of it a read before this ended with it, are as new as this row.
                self._goes_on(row)
            self.ending = None
            # Taken up again: what is written of it from here on is of another start.
            self.unstarted = None
            if became == "queued" and payload.get("from") in ("failed", "blocked"):
                # What the user said that it is taken up for waits, as what they gave it did the first time.
                self._notice(row, "queued", "info")
            if payload.get("from") in _ENDED or (
                payload.get("from") == "waiting_user" and self.turn is None and self.last_turn is not None
            ):
                # (Also after it waited for the user with its run over: a start of its own.)
                self.reopened = True
            return
        self._handed_over(row, payload.get("_made") or ())
        self.over = row.rowid
        reason = str(payload.get("reason") or "") if became in ("failed", "blocked") else None
        if self.turn is not None:
            from nekopower.host.ledger import HOST_ENDED_REASON

            if payload.get("reason") == HOST_ENDED_REASON:
                # Put on record as the host started again (``_reconcile``): the host it was at work
                # under went away, its run never says it ended, and nothing more of this turn comes.
                self._close_turn(row, _END_OF_STATUS[became], reason)
                if self.redirects:
                    # Nor does the run it was redirected to.
                    self._turn_ended_at_once(row, _END_OF_STATUS[became], reason)
                return
            # Its run ends a moment later (``ended``): the turn ends with that, as this says.
            self.ending = (row, _END_OF_STATUS[became], reason)
            return
        last = self.last_turn
        if self.redirects or ((last is None or self.reopened) and became != "done"):
            # It ended before it got to work (could not be started, stopped while it waited, no room),
            # or before the run it was redirected to did: what it was given (or redirected with) and
            # how it ended are a turn all the same.
            self._turn_ended_at_once(row, _END_OF_STATUS[became], reason)
            self.unstarted = self.last_turn
            return
        if last is not None and last["end"] == "done" and became in ("failed", "blocked"):
            # Its run was over, and what it came to is that it did not get done.
            last["end"] = _END_OF_STATUS[became]
            if reason:
                _say_why(last, reason)
            _bump(last, row.rowid)

    def _on_runtime_unavailable(self, row: Row, payload: Mapping[str, Any]) -> None:
        code = payload.get("code")
        self._blocked_turn(
            row, str(payload.get("reason") or ""), code if isinstance(code, str) and code else None,
            {name: payload[name] for name in ("account", "resets_at") if name in payload}, payload.get("at_work") is True,
        )

    def _on_ended(self, row: Row, payload: Mapping[str, Any]) -> None:
        reason = str(payload.get("reason") or "")
        if self.turn is None:
            redirected_to = bool(self.redirects) and payload.get("redirected") is not True
            if not redirected_to and (reason != "error" or not (self.waiting or self.last_turn is None)):
                return
            # A run that failed before it showed itself at work, or one redirected to that ended so:
            # a turn all the same (what it was redirected with is in it).
            self._open_turn(row)
        end = _END_OF_RUN.get(reason, "closed")
        said = str(payload.get("error") or "") if end == "failed" else None
        ending = self.ending
        if not (self.redirects and payload.get("redirected") is True):
            # (What the commission came to is said of the run it is redirected to as well: that one ends next.)
            self.ending = None
        if ending is not None and ending[1] != "done":
            # What the commission came to says more than that its run went to its end.
            end, said = ending[1], ending[2] or said
        self._close_turn(row, end, said)
        if ending is not None and self.redirects and payload.get("redirected") is not True:
            # The commission ended before the run it was redirected to began (none is begun once it
            # has): what it was redirected with, and how it ended, are a turn all the same.
            self._turn_ended_at_once(row, ending[1], ending[2])

    def _on_usage(self, row: Row, payload: Mapping[str, Any]) -> None:
        if self.turn is None:
            return
        usage = self.turn["usage"]
        usage["requests"] += 1
        total = payload.get("total_tokens")
        if not isinstance(total, int) or total <= 0:
            total = sum(value for key in ("input", "output") if isinstance(value := payload.get(key), int))
        usage["tokens"] += max(0, int(total))
        _bump(self.turn, row.rowid)

    def _on_reply_start(self, row: Row, payload: Mapping[str, Any]) -> None:
        self.reply = self._entry("reply", row, text="")

    def _on_text(self, row: Row, payload: Mapping[str, Any]) -> None:
        text = str(payload.get("text") or "")
        if self.reply is None:
            self.reply = self._entry("reply", row, text=text)
            return
        self.reply["text"] += text
        _bump(self.reply, row.rowid)

    def _on_thinking(self, row: Row, payload: Mapping[str, Any]) -> None:
        self.reply = None
        self.thoughts[row.seq] = self._entry("thinking", row, text="", full=None, ended_at=None)

    def _on_thinking_end(self, row: Row, payload: Mapping[str, Any]) -> None:
        of = payload.get("of")
        thought = self.thoughts.pop(of, None) if isinstance(of, int) else None
        if thought is None:
            return
        thought["text"] = str(payload.get("text") or "")
        thought["ended_at"] = row.ts
        if payload.get("full"):
            thought["full"] = _full(self.facts.id, of, "text", payload.get("size"))
        _bump(thought, row.rowid)

    def _on_tool_start(self, row: Row, payload: Mapping[str, Any]) -> None:
        self.reply = None
        name = str(payload.get("tool_name") or "")
        call_id = str(payload.get("tool_call_id") or "")
        args = kinds.arguments(payload.get("args"))
        reaches, given = kinds.reached(name, args)
        kind = kinds.tool_kind(reaches, payload.get("tool_kind"))
        if name in _TOLD_OTHERWISE:
            # What ends it is of no entry either (a call's id may be given again).
            self.calls.pop(call_id, None)
            return
        kept_steps = payload.get("_steps")
        if name == "todo_write" and isinstance(kept_steps, list):
            # Its arguments were too long for the row: the list as it was kept beside them.
            self._entry("plan", row, steps=[dict(item) for item in kept_steps if isinstance(item, dict)])
            self.calls.pop(call_id, None)
            return
        if name == "todo_write" and isinstance(args.get("todos"), list):
            # The list is the call: shown as the plan it is.
            steps = [
                {
                    "text": str(item.get("content") or item.get("text") or ""),
                    "status": item.get("status") if item.get("status") in ("pending", "in_progress", "completed") else "pending",
                }
                for item in args["todos"]
                if isinstance(item, dict)
            ]
            self._entry("plan", row, steps=steps)
            self.calls.pop(call_id, None)
            return
        capability = payload.get("capability_target")
        full = payload.get("_full") if isinstance(payload.get("_full"), dict) else {}
        entry = self._entry(
            "tool",
            row,
            call_id=call_id,
            tool=name,
            tool_kind=kind,
            state="running",
            ended_at=None,
            subject=str(payload.get("_subject") or "") or kinds.subject_of(kind, given, title=None if reaches in kinds.PARTNER_TOOL_SCHEMAS else payload.get("title"), capability=capability),
            args=_preview(payload.get("args")),
            args_full=_full(self.facts.id, row.seq, "args", full.get("args")),
            result="",
            result_full=None,
            result_size=0,
        )
        detail = str(payload.get("_detail") or "") or kinds.detail_of(kind, given, capability=capability)
        if detail:
            entry["detail"] = detail
        if call_id:
            self.calls[call_id] = entry
            # A call's id may be given again: what was left out of an earlier one's whole is not of this one.
            self.broken.discard(call_id)
            self.output.pop(call_id, None)
            for started, said in self.unclaimed.pop(call_id, ()):
                # What it started, written before it was (``_on_subagent_started``).
                if self._takes_child(entry):
                    self._give_child(entry, started, said)

    def _on_tool_update(self, row: Row, payload: Mapping[str, Any]) -> None:
        call = self.calls.get(str(payload.get("tool_call_id") or ""))
        if call is None or call["state"] != "running":
            return
        text = str(payload.get("text") or "")
        shown = tail(self.output.get(call["call_id"], "") + text, PREVIEW_UNITS)
        self.output[call["call_id"]] = shown
        if payload.get("kept") is False or payload.get("_after", call["result_size"]) != call["result_size"]:
            # A piece is not in the whole: this one, or one before it of which there is no row.
            self.broken.add(call["call_id"])
        start = payload.get("offset")
        size = (start if isinstance(start, int) and start >= 0 else 0) + units(text)
        call["result"] = shown
        # How far the output has come, whether or not there is a whole to read: what a page has of it goes as far.
        call["result_size"] = size
        seq = int(call["id"].rsplit(":", 1)[1])
        # Said to be whole only where it may be: output that could be longer than one whole may be
        # (three bytes a unit at most) stops being added to its file at that length.
        kept_whole = size * 3 <= _OUTPUT_KEPT_MAX and call["call_id"] not in self.broken
        call["result_full"] = _full(self.facts.id, seq, "output", size) if size > units(shown) and kept_whole else None
        _bump(call, row.rowid)

    def _on_tool_end(self, row: Row, payload: Mapping[str, Any]) -> None:
        call = self.calls.get(str(payload.get("tool_call_id") or ""))
        if call is None:
            return
        text = str(payload.get("text") or "")
        if payload.get("denied") is True or (payload.get("is_error") and _denied(text)):
            call["state"] = "denied"
        else:
            call["state"] = "failed" if payload.get("is_error") else "ok"
        call["ended_at"] = row.ts
        call["result_size"] = None
        kept_tail = payload.get("_tail")
        call["result"] = head(str(kept_tail), PREVIEW_UNITS) if isinstance(kept_tail, str) else head(text, PREVIEW_UNITS)
        full = payload.get("_full") if isinstance(payload.get("_full"), dict) else {}
        seq = int(call["id"].rsplit(":", 1)[1])
        call["result_full"] = _full(self.facts.id, seq, "result", full.get("result"))
        if isinstance(payload.get("exit_code"), int) and not isinstance(payload.get("exit_code"), bool):
            call["exit_code"] = payload["exit_code"]
        files = _files(payload.get("files"))
        if not files and call["state"] == "ok" and call["tool_kind"] in ("edit", "write") and call["subject"]:
            files = [{"path": call["subject"], "status": "modified", "added": None, "deleted": None, "patch": None}]
        if files:
            call["files"] = files
        self.output.pop(call["call_id"], None)
        _bump(call, row.rowid)

    @staticmethod
    def _starts_several(entry: dict[str, Any]) -> bool:
        """Whether a call may start several task agents: a team, or a piece of code that calls the host's tools as often as it likes."""
        return entry["tool"] in _STARTS_SEVERAL or entry["tool_kind"] != "agent"

    def _takes_child(self, entry: dict[str, Any]) -> bool:
        """Whether one more task agent may be on a call: it has none yet, or starts several."""
        return "child" not in entry or self._starts_several(entry)

    def _on_subagent_started(self, row: Row, payload: Mapping[str, Any]) -> None:
        call_id = str(payload.get("tool_call_id") or "")
        if not call_id:
            # Not said which call started it (a row from before that was said): on none, as it is not
            # guessed at. It is found among the sessions.
            return
        holder = self.calls.get(call_id)
        if holder is None or holder["state"] != "running":
            # Its call is written a moment later (one of that id that is over is another call), and it
            # is put on that call then (``_on_tool_start``). A runtime that names its calls to the host
            # otherwise than in what it puts out (dsh: by the number of the request) never writes one:
            # it is on none, and is found among the sessions.
            self.unclaimed.setdefault(call_id, []).append((row, payload))
        elif self._takes_child(holder):
            self._give_child(holder, row, payload)

    def _give_child(self, holder: dict[str, Any], row: Row, payload: Mapping[str, Any]) -> None:
        child = self.children.get(str(payload.get("commission_id") or ""))
        name = str(payload.get("name") or (child.name if child is not None else ""))
        if child is None:
            shown = {
                "session_id": "", "name": name, "preset": "", "avatar": "",
                "runtime": str(payload.get("runtime") or "builtin"), "state": "working",
            }
        else:
            shown = {
                "session_id": child.session_id,
                "name": child.name or name,
                "preset": child.preset,
                "avatar": child.avatar,
                "runtime": child.runtime or "builtin",
                "state": _CHILD_STATE.get(child.status, "working"),
            }
            _bump(holder, child.rev)
        holder.setdefault("child", shown)
        if self._starts_several(holder):
            # A call that starts several: every one of them, the first first (``child`` is the first).
            holder.setdefault("children", []).append(shown)
        _bump(holder, row.rowid)

    def _on_report(self, row: Row, payload: Mapping[str, Any]) -> None:
        self.reply = None
        self._entry(
            "report",
            row,
            status=_REPORT_STATUS.get(str(payload.get("status") or ""), "progress"),
            text=str(payload.get("summary") or ""),
            artifacts=[],
        )

    def _handed_over(self, row: Row, made: Sequence[Mapping[str, Any]]) -> None:
        """What was handed over with an end stands with what was said of that end: the last report since the end before it, if any."""
        told = next((
            entry for entry in reversed(self.entries)
            if entry["type"] == "report" and entry["status"] in ("done", "blocked", "failed") and entry["cursor"] > self.over
        ), None)
        if not made or told is None:
            return
        told["artifacts"] = [
            {
                "id": artifact_id(at, item), "name": str(item.get("filename") or "image"),
                "mime": str(item.get("mime") or ""), "bytes": int(item.get("size_bytes") or 0),
            }
            for at, item in enumerate(made)
        ]
        _bump(told, row.rowid)

    def _on_plan(self, row: Row, payload: Mapping[str, Any]) -> None:
        steps = [
            {
                "text": str(item.get("text") or ""),
                "status": item.get("status") if item.get("status") in ("pending", "in_progress", "completed") else "pending",
            }
            for item in payload.get("steps") or []
            if isinstance(item, dict)
        ]
        self._entry("plan", row, steps=steps)

    def _on_compacted(self, row: Row, payload: Mapping[str, Any]) -> None:
        if payload.get("staged"):
            return
        before = payload.get("tokens_before")
        self._entry(
            "compacted",
            row,
            tokens_before=before if isinstance(before, int) and before > 0 else None,
            summary=str(payload.get("summary") or ""),
        )

    def _on_notice(self, row: Row, payload: Mapping[str, Any]) -> None:
        level = payload.get("level") if payload.get("level") in ("info", "warn", "error") else "info"
        values: dict[str, Any] = {"code": str(payload.get("code") or "agent_notice"), "level": level}
        if isinstance(payload.get("params"), dict) and payload["params"]:
            values["params"] = dict(payload["params"])
        if payload.get("detail"):
            values["detail"] = str(payload["detail"])
        if values["code"] == CHILD_RESULT:
            # (One that ended before it was started in any runtime is on record with none.)
            values["params"]["runtime"] = values["params"].get("runtime") or "builtin"
        if values["code"] == NOT_ON_RECORD:
            # Between what it said before and what it said after it.
            self.reply = None
        entry = self._entry("notice", row, **values)
        if values["code"] == CHILD_RESULT and self.turn is None:
            # What it hands back begins the next turn.
            self.waiting.append(entry)

    def _on_retrying(self, row: Row, payload: Mapping[str, Any]) -> None:
        # How it stands until the next entry of its own: whether it still does is for the page to see.
        self.reply = None
        self._entry("retrying", row)

    def _on_error(self, row: Row, payload: Mapping[str, Any]) -> None:
        if payload.get("command") == "redirect":
            # It never took that one, and goes on as it was: the one of the number it names, which need
            # not be the last. The last where it names none, or where the row says none (one from before
            # that was said).
            serial = payload.get("serial")
            refused = next(
                (said for said in reversed(self.redirects) if serial is None or said.payload.get("serial") in (serial, None)), None
            )
            self.redirects = [said for said in self.redirects if said is not refused]
        # What a runtime refused, said as it said it.
        self._entry("notice", row, code="runtime_error", level="error", detail=str(payload.get("message") or ""))

    # -- the end ---------------------------------------------------------

    def finish(self) -> Normalized:
        if self.turn is not None and self.ending is not None:
            # Its run did not say it ended: it ended as the commission did. Either the host went away, or the run is
            # at work still, though what it was for is over: many a task agent has a word to say once it reported.
            turn = self.turn
            self._close_turn(*self.ending)
            if self.facts.here:
                turn["running"] = True
        if not self.briefed and self.first is not None and self.turn is None and self.last_turn is None and self.facts.status not in _ENDED:
            # It has not begun: what it was given stands before that, as new as anything of it.
            _bump(self._given(self.first), self.latest)
        if self.open_ask is not None and self.facts.status != "waiting_user" and self.left_waiting:
            # (Put on record once nobody waited for it any more: for no while, as far as that says.)
            self.open_ask.update(state="withdrawn", ended_at=self.open_ask["at"])
            _bump(self.open_ask, self.left_waiting)
        carried = [entry["rev"] for entry in self.waiting if entry["id"] in self.carried]
        if carried:
            # No turn began with these yet: each stands for itself on a page, which goes by their rows alone. So they
            # change places among those rows, and a page that has one where it stood is told.
            rows = sorted(entry["cursor"] for entry in self.waiting)
            for entry, at in zip(self._as_said(self.waiting), rows):
                if entry["cursor"] != at:
                    entry["cursor"] = at
                    _bump(entry, max(carried))
        for entry in self.entries if self.moved else ():
            # A page of the session it went to never read any of it: all of it is as new as that.
            _bump(entry, self.moved)
        entries = sorted(
            self.entries, key=lambda entry: (entry["cursor"], entry["type"] != "turn", self.ranks.get(entry["id"], 0))
        )
        outlines = [outline_of(turn, [entry for entry in entries if entry["turn"] == turn["id"]]) for turn in entries if turn["type"] == "turn"]
        return Normalized(entries=entries, outlines=outlines, rev=max((entry["rev"] for entry in entries), default=0))


def normalize(facts: Facts, rows: Sequence[Row], children: Mapping[str, Child] | None = None) -> Normalized:
    """Return the entries of one commission and the outline of its turns, from its rows in the order of their ``rowid``."""
    builder = _Builder(facts, children or {})
    for row in rows:
        builder.take(row)
    return builder.finish()


def reports_as_replies(entries: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Return the reports that are what a task agent said at the end of a turn, by the turn: the id of the entry.

    What it reported last is that where it said nothing itself after it.
    What it said before is no answer, however shortly before: many say what
    they are about to do, or that they are done, and then only report. Only
    where its last words before it are the report word for word is it not
    shown once more. One that says it again after it reported (the agents
    of other makers do) has said it itself.

    Known only once the turn is over, and its run with it (``running``):
    until then it may still say it. The page, the line of a session and the search all go by this, the page in
    code of its own (``turnView`` of
    ``frontend/plugin-manager/src/agency/journal/turns.ts``).
    """
    found: dict[str, str] = {}
    over: set[str] = set()
    # By turn, what it said last.
    said: dict[str, str] = {}
    for entry in entries:
        turn, kind = entry["turn"], entry["type"]
        if turn is None:
            continue
        if kind == "turn" and entry["end"] is not None and "running" not in entry:
            over.add(turn)
        elif kind == "reply" and entry["text"].strip():
            said[turn] = entry["text"].strip()
            found.pop(turn, None)
        elif kind == "report" and entry["status"] != "progress" and entry["text"].strip():
            if said.get(turn) == entry["text"].strip():
                found.pop(turn, None)
            else:
                found[turn] = entry["id"]
    return {turn: entry_id for turn, entry_id in found.items() if turn in over}


def outline_of(turn: dict[str, Any], entries: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Return the outline of one turn (``TurnOutline``) from its entries."""
    briefs = [entry for entry in entries if entry["type"] == "brief" and "gone" not in entry]
    # What it was given, and not what was said before that and is told with it.
    brief = next((entry for entry in briefs if entry.get("given")), briefs[0] if briefs else None)
    steps = [entry for entry in entries if entry["type"] in ("tool", "thinking", "plan", "ask")]
    counted: dict[str, int] = {}
    subjects: set[tuple[str, str]] = set()
    for step in steps:
        kind = step["tool_kind"] if step["type"] == "tool" else "todo" if step["type"] == "plan" else step["type"]
        if kind in ("edit", "write") and step["state"] in ("failed", "denied"):
            # Not changed, whatever was tried.
            continue
        if kind in ("read", "edit", "write"):
            # By what it was done to: one file read twice is read once.
            if (kind, step.get("subject", "")) in subjects:
                continue
            subjects.add((kind, step.get("subject", "")))
        # Of a team, every one that was sent.
        counted[kind] = counted.get(kind, 0) + (max(1, len(step.get("children", ()))) if kind == "agent" else 1)
    files = {item["path"] for entry in entries for item in entry.get("files", ())}
    return {
        "turn": turn["id"],
        "commission": turn["commission"],
        "first": turn["cursor"],
        "last": max(entry["cursor"] for entry in entries),
        "rev": max(entry["rev"] for entry in entries),
        "at": turn["at"],
        "ended_at": turn["ended_at"],
        "end": turn["end"],
        "from": brief["from"] if brief is not None else "host",
        "human": brief["human"] if brief is not None else False,
        "brief": head(brief["text"], OUTLINE_BRIEF_UNITS) if brief is not None else "",
        "steps": len(steps),
        "kinds": counted,
        "failed": sum(1 for step in steps if step.get("state") == "failed"),
        "has_reply": any(entry["type"] == "reply" for entry in entries) or bool(reports_as_replies(entries)),
        "files_changed": len(files),
        **({"running": True} if "running" in turn else {}),
    }
