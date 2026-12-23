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
first of that (``cursor``), so that it comes first. A commission that never
got to work (its runtime could not be started) has a turn all the same,
ended ``blocked``. What belongs to no turn has ``turn`` None.

Rows of a kind not known here are passed over, as the timeline does.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from nekopower.host.journal import kinds
from nekopower.host.journal.text import head, tail, units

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
# Calls that start a task agent (a row of which, ``subagent_started``, says so); of them, the one that starts several.
_STARTS_ONE = frozenset({"subagent", "start_team", "ask_session", "session_ask"})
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
        self.first: Row | None = None
        self.briefed = False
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
        # What the user redirected it with while a run was at work: that run ends for it, and the
        # words begin the one after.
        self.redirects: list[Row] = []
        # A task agent started by a call not written yet, by that call's id (the host writes that it
        # started one as the call is made, the call is written as its runtime puts it out): with the
        # calls that could have started it when it was, should no call of that id come (a runtime
        # that names its calls to the host otherwise than in what it puts out), and the turn it was in.
        self.unclaimed: dict[str, list[tuple[Row, Mapping[str, Any], list[dict[str, Any]], str | None]]] = {}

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

    def _brief(self, row: Row, who: str, human: bool, text: str, *, name: str = "") -> dict[str, Any]:
        values: dict[str, Any] = {"from": who, "human": human, "text": text}
        if name:
            values["name"] = name
        entry = self._entry("brief", row, **values)
        if self.turn is None:
            self.waiting.append(entry)
        return entry

    def _open_turn(self, row: Row) -> dict[str, Any]:
        if self.turn is not None:
            self._close_turn(row, "closed", None)
        turn_id = f"{self.facts.id}/{row.seq}"
        turn = {
            "type": "turn",
            "id": turn_id,
            "cursor": min([row.rowid, *(entry["cursor"] for entry in self.waiting)]),
            "rev": row.rowid,
            "at": min([row.ts, *(entry["at"] for entry in self.waiting)]),
            "turn": turn_id,
            "commission": self.facts.id,
            "ended_at": None,
            "end": None,
            "usage": {"requests": 0, "tokens": 0},
        }
        self.entries.append(turn)
        for entry in self.waiting:
            entry["turn"] = turn_id
            _bump(entry, row.rowid)
        self.waiting = []
        self.turn = turn
        self.reply = None
        self.unstarted = None
        self.reopened = False
        redirects, self.redirects = self.redirects, []
        for said in redirects:
            # What it was redirected with begins this turn (said while the one before was at work).
            entry = self._brief(said, "user", True, str(said.payload.get("text") or ""))
            entry["cursor"] = turn["cursor"]
            _bump(entry, row.rowid)
        return turn

    def _close_turn(
        self, row: Row, end: str, reason: str | None, code: str | None = None, *, over: bool = True
    ) -> None:
        """End the turn under way as of ``row``.

        ``over``: no more of it is to come. Not so of one ended as it is read (``finish``): rows of it
        may still come, and what is said only of a turn that is over is not said of it.
        """
        turn = self.turn
        if turn is None:
            return
        turn["ended_at"] = row.ts
        turn["end"] = end
        if reason:
            turn["reason"] = reason
        if code:
            turn["code"] = code
        _bump(turn, row.rowid)
        if over:
            self._claim_left(turn["id"], row)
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

    def _blocked_turn(self, row: Row, reason: str, code: str | None) -> None:
        """A turn for a commission that could not get to work: with what it was given, ended at once."""
        unstarted = self.unstarted
        if self.turn is None and unstarted is not None and unstarted is self.last_turn:
            # It ended already, before it could start: this says why.
            unstarted["end"], unstarted["reason"] = "blocked", reason
            if code:
                unstarted["code"] = code
            _bump(unstarted, row.rowid)
            return
        self._turn_ended_at_once(row, "blocked", reason, code)

    def _turn_ended_at_once(self, row: Row, end: str, reason: str | None, code: str | None = None) -> None:
        if self.turn is None:
            if not self.briefed and self.first is not None:
                # What it was given, as the row it was filed with (before what was said to it while it waited).
                who, human = _FROM_SOURCE.get(self.facts.source, ("host", False))
                self._brief(self.first, who, human, self.facts.given, name=self.facts.filed_by)
                self.briefed = True
            self._open_turn(row)
        self._close_turn(row, end, reason, code)

    # -- reading rows ----------------------------------------------------

    def take(self, row: Row) -> None:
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
        if self.briefed:
            return
        self.briefed = True
        who, human = _FROM_SOURCE.get(self.facts.source, ("host", False))
        entry = self._brief(row, who, human, self.facts.given, name=self.facts.filed_by)
        if self.turn is not None:
            # What it was given begins the turn it is given in, also where the host wrote something
            # of that turn before it (a question asked at its first step is written as it is asked).
            entry["cursor"] = self.turn["cursor"]

    def _on_told(self, row: Row, payload: Mapping[str, Any]) -> None:
        human = payload.get("human") is not False
        self._brief(row, "user" if human else "host", human, str(payload.get("text") or ""))

    def _on_redirected(self, row: Row, payload: Mapping[str, Any]) -> None:
        if self.turn is None:
            # Said while no run was at work: given as anything said to it then is.
            self._brief(row, "user", True, str(payload.get("text") or ""))
            return
        # The run at work ends for it: what was said begins the run after (``_open_turn``).
        self.redirects.append(row)

    def _answered_one(self) -> dict[str, Any] | None:
        """The question an answer that comes now is the answer to: the one asked, or the one just left."""
        ask = self.open_ask or self.answering
        self.open_ask = self.answering = None
        return ask

    def _on_answered(self, row: Row, payload: Mapping[str, Any]) -> None:
        # What the user said, where the row keeps it apart from what its runtime was given (an answer
        # taken up after its session closed is given as the runtime reads answers).
        said = str(payload.get("said") or payload.get("text") or "")
        ask = self._answered_one()
        if ask is not None:
            ask["state"] = "answered"
            ask["answer"] = said
            _bump(ask, row.rowid)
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
        ask["state"] = "answered"
        if payload.get("choice"):
            ask["choice"] = str(payload.get("choice"))
        ask["answer"] = str(payload.get("text") or "")
        _bump(ask, row.rowid)

    def _on_question_withdrawn(self, row: Row, payload: Mapping[str, Any]) -> None:
        ask = self._answered_one()
        if ask is None:
            return
        ask["state"] = "withdrawn"
        _bump(ask, row.rowid)

    def _on_asked(self, row: Row, payload: Mapping[str, Any]) -> None:
        self.answering = None
        if self.open_ask is not None:
            # Another in its place: the one before is no longer asked.
            self.open_ask["state"] = "withdrawn"
            _bump(self.open_ask, row.rowid)
        tool_kind = payload.get("tool_kind")
        self.open_ask = self._entry(
            "ask",
            row,
            question_id=str(payload.get("question_id") or ""),
            kind=str(payload.get("kind") or "questions"),
            tool_kind=tool_kind if tool_kind in kinds.TOOL_KINDS else None,
            summary=str(payload.get("summary") or ""),
            state="open",
        )

    def _on_status(self, row: Row, payload: Mapping[str, Any]) -> None:
        became = str(payload.get("to") or "")
        if payload.get("from") == "waiting_user" and became != "waiting_user":
            self.left_waiting = row.rowid
            if self.open_ask is not None:
                # It waits no more: the question is over as of this row (a page is told so before the
                # session's row that no longer has it). What it was answered is written after it, where so.
                ask, self.open_ask = self.open_ask, None
                ask["state"] = "withdrawn" if became in _ENDED else "answered"
                _bump(ask, row.rowid)
                self.answering = ask
        if became not in _ENDED:
            if self.ending is not None and self.turn is not None:
                # Read before this as ended as the commission did (``finish``), the turn goes on after
                # all: it, and what of it a read before this ended with it, are as new as this row.
                self._goes_on(row)
            self.ending = None
            # Taken up again: what is written of it from here on is of another start.
            self.unstarted = None
            if payload.get("from") in _ENDED or (
                payload.get("from") == "waiting_user" and self.turn is None and self.last_turn is not None
            ):
                # (Also after it waited for the user with its run over: a start of its own.)
                self.reopened = True
            return
        reason = str(payload.get("reason") or "") if became in ("failed", "blocked") else None
        if self.turn is not None:
            from nekopower.host.ledger import HOST_ENDED_REASON

            if payload.get("reason") == HOST_ENDED_REASON:
                # Put on record as the host started again (``_reconcile``): the host it was at work
                # under went away, its run never says it ended, and nothing more of this turn comes.
                self._close_turn(row, _END_OF_STATUS[became], reason)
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
                last["reason"] = reason
            _bump(last, row.rowid)

    def _on_runtime_unavailable(self, row: Row, payload: Mapping[str, Any]) -> None:
        code = payload.get("code")
        self._blocked_turn(row, str(payload.get("reason") or ""), code if isinstance(code, str) and code else None)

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
        ending, self.ending = self.ending, None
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
        kind = kinds.tool_kind(name, payload.get("tool_kind"))
        args = kinds.arguments(payload.get("args"))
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
            subject=str(payload.get("_subject") or "") or kinds.subject_of(kind, args, title=payload.get("title"), capability=capability),
            args=_preview(payload.get("args")),
            args_full=_full(self.facts.id, row.seq, "args", full.get("args")),
            result="",
            result_full=None,
            result_size=0,
        )
        detail = str(payload.get("_detail") or "") or kinds.detail_of(kind, args, capability=capability)
        if detail:
            entry["detail"] = detail
        if call_id:
            self.calls[call_id] = entry
            # A call's id may be given again: what was left out of an earlier one's whole is not of this one.
            self.broken.discard(call_id)
            self.output.pop(call_id, None)
            for started, said, _could, _turn in self.unclaimed.pop(call_id, ()):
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
        if payload.get("kept") is False:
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
    def _takes_child(entry: dict[str, Any]) -> bool:
        """Whether a call may be the one that started a task agent: one that starts one, and has none yet."""
        return entry["type"] == "tool" and entry["tool"] in _STARTS_ONE and (
            "child" not in entry or entry["tool"] in _STARTS_SEVERAL
        )

    def _could_start(self) -> list[dict[str, Any]]:
        """The calls at work now that may have started a task agent, the earliest first."""
        return [entry for entry in self.entries if entry["type"] == "tool" and entry["state"] == "running" and self._takes_child(entry)]

    def _on_subagent_started(self, row: Row, payload: Mapping[str, Any]) -> None:
        call_id = str(payload.get("tool_call_id") or "")
        holder = self.calls.get(call_id) if call_id else None
        if holder is not None and self._takes_child(holder):
            self._give_child(holder, row, payload)
            return
        if call_id and holder is None:
            # Its call is written a moment later, or never by that id: taken up then (``_on_tool_start``),
            # or else, once its turn is over, by what could have started it now (``_claim_left``).
            turn_id = self.turn["id"] if self.turn is not None else None
            self.unclaimed.setdefault(call_id, []).append((row, payload, self._could_start(), turn_id))
            return
        # Not said which call started it (a row from before that was said): the earliest call at
        # work that may have (calls side by side start theirs in the order they were made).
        holder = next(iter(self._could_start()), None)
        if holder is not None:
            self._give_child(holder, row, payload)

    def _claim_left(self, turn_id: str, row: Row) -> None:
        """At the end of a turn, give each task agent started in it by a call never written to one
        that could have started it then, the earliest that has none yet.

        (dsh names a call to the host by the number of its request, not as it puts the call out.)
        Only now is it sure no call of that id comes: what is said here is never taken back, and a
        page that read the call before is told of it by the row the turn ended at.
        """
        left: list[tuple[Row, Mapping[str, Any], list[dict[str, Any]]]] = []
        for call_id in list(self.unclaimed):
            kept = []
            for started, said, could, of_turn in self.unclaimed[call_id]:
                if of_turn == turn_id:
                    left.append((started, said, could))
                else:
                    kept.append((started, said, could, of_turn))
            if kept:
                self.unclaimed[call_id] = kept
            else:
                del self.unclaimed[call_id]
        for started, said, could in sorted(left, key=lambda item: item[0].rowid):
            holder = next((entry for entry in could if self._takes_child(entry)), None)
            if holder is not None:
                self._give_child(holder, started, said)
                _bump(holder, row.rowid)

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
        if holder["tool"] in _STARTS_SEVERAL:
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
        self._entry("notice", row, **values)

    def _on_error(self, row: Row, payload: Mapping[str, Any]) -> None:
        # What a runtime refused, said as it said it.
        self._entry("notice", row, code="runtime_error", level="error", detail=str(payload.get("message") or ""))

    # -- the end ---------------------------------------------------------

    def finish(self) -> Normalized:
        if self.turn is not None and self.ending is not None:
            # Its run never said it ended (the host went away): it ended as the commission did.
            self._close_turn(*self.ending, over=False)
        if self.open_ask is not None and self.facts.status != "waiting_user" and self.left_waiting:
            self.open_ask["state"] = "withdrawn"
            _bump(self.open_ask, self.left_waiting)
        for entry in self.entries if self.moved else ():
            # A page of the session it went to never read any of it: all of it is as new as that.
            _bump(entry, self.moved)
        entries = sorted(self.entries, key=lambda entry: (entry["cursor"], entry["type"] != "turn"))
        outlines = [outline_of(turn, [entry for entry in entries if entry["turn"] == turn["id"]]) for turn in entries if turn["type"] == "turn"]
        return Normalized(entries=entries, outlines=outlines, rev=max((entry["rev"] for entry in entries), default=0))


def normalize(facts: Facts, rows: Sequence[Row], children: Mapping[str, Child] | None = None) -> Normalized:
    """Return the entries of one commission and the outline of its turns, from its rows in the order of their ``rowid``."""
    builder = _Builder(facts, children or {})
    for row in rows:
        builder.take(row)
    return builder.finish()


def outline_of(turn: dict[str, Any], entries: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Return the outline of one turn (``TurnOutline``) from its entries."""
    brief = next((entry for entry in entries if entry["type"] == "brief"), None)
    steps = [entry for entry in entries if entry["type"] in ("tool", "thinking", "plan", "ask")]
    counted: dict[str, int] = {}
    subjects: set[tuple[str, str]] = set()
    for step in steps:
        kind = step["tool_kind"] if step["type"] == "tool" else "todo" if step["type"] == "plan" else step["type"]
        if kind in ("read", "edit", "write"):
            # By what it was done to: one file read twice is read once.
            if (kind, step.get("subject", "")) in subjects:
                continue
            subjects.add((kind, step.get("subject", "")))
        counted[kind] = counted.get(kind, 0) + 1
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
        "has_reply": any(entry["type"] == "reply" for entry in entries),
        "files_changed": len(files),
    }
