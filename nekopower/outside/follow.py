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

"""What is new of a session since it was read last, as rows of the ledger.

A session of another program goes on while this one looks on: it is read
again, whole, and what was not there before is written after what was. That
is worked out here, from what is noted of the last reading (``mark``) and
what was read now, and from nothing else. The rows are those a task agent's
own work leaves (``nekopower.host.journal.entries`` reads both the same
way), each with the time the other program gives it (``AT``) where it does.

Only the last turn written may still have grown. A turn that is not where
it was, or something written that says something else now, means that the
other program changed what was said (went back, made a summary of it):
``broken``, and whoever keeps the rows says what becomes of them.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from typing import Any

from nekopower.outside.types import RESULT_MAX_CHARS, TEXT_MAX_CHARS, Item, Reading, Turn, shortened

# When something was said, as the other program tells it: the row's own time is when it was written here.
AT = "_at"
# That it does not tell.
UNTIMED = "_untimed"
# In place of the number of the row a ``thinking_end`` is about: the row right before it.
THE_ROW_BEFORE = "previous"

_ENDS = {"done": "completed", "stopped": "aborted", "failed": "error"}

Rows = list[tuple[str, dict[str, Any]]]


@dataclass(slots=True)
class Followed:
    rows: Rows = field(default_factory=list)
    mark: dict[str, Any] = field(default_factory=dict)
    # What was written before is no longer what is there: nothing is to be written after it.
    broken: bool = False


def digest(text: str) -> str:
    """Return what tells a text from another, however its spaces and line breaks came through."""
    return hashlib.sha256(" ".join(text.split()).encode("utf-8", "replace")).hexdigest()[:20]


def _row(kind: str, at: float | None, payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    return kind, {**payload, **({AT: at} if at is not None else {UNTIMED: True})}


def _text_of(item: Item) -> str:
    return shortened(item.text, TEXT_MAX_CHARS)


def _begins(item: Item) -> Rows:
    """The rows of an item that was not written before."""
    if item.type == "user":
        return [_row("told", item.at, {"text": _text_of(item), "human": True})]
    if item.type == "reply":
        return [_row("reply_start", item.at, {}), _row("text", item.at, {"text": _text_of(item)})]
    if item.type == "thinking":
        return [
            _row("thinking", item.at, {}),
            _row("thinking_end", item.at, {"of": THE_ROW_BEFORE, "text": _text_of(item)}),
        ]
    if item.type == "plan":
        return [_row("plan", item.at, {"steps": [dict(step) for step in item.steps]})]
    if item.type == "compacted":
        return [_row("compacted", item.at, {"summary": _text_of(item)})]
    if item.type == "notice":
        return [_row("notice", item.at, {"code": "agent_notice", "level": "info", "detail": _text_of(item)})]
    started: dict[str, Any] = {
        "tool_name": item.tool or "tool", "tool_call_id": item.key, "args": dict(item.args), "title": item.title or None,
    }
    if item.tool_kind:
        started["tool_kind"] = item.tool_kind
    return [_row("tool_start", item.at, started), *_tool_ends(item)]


def _tool_ends(item: Item) -> Rows:
    if item.state in ("running", "stopped"):
        # One that never ended ends with its turn.
        return []
    ended: dict[str, Any] = {
        "tool_name": item.tool or "tool", "tool_call_id": item.key, "is_error": item.state == "failed",
        "text": shortened(item.result, RESULT_MAX_CHARS),
    }
    if item.files:
        ended["files"] = [dict(entry) for entry in item.files]
    if item.exit_code is not None:
        ended["exit_code"] = item.exit_code
    return [_row("tool_end", item.at, ended)]


def _noted(item: Item) -> list[Any]:
    """What is kept of an item written: its key, its type, how far it had come, and what it said."""
    if item.type == "tool":
        # One that was cut off as it was read may have been at work: its end can still come.
        return [item.key, item.type, 0 if item.state in ("running", "stopped") else 1, ""]
    if item.type == "plan":
        return [item.key, item.type, 1, digest(repr([dict(step) for step in item.steps]))]
    text = _text_of(item)
    return [item.key, item.type, len(text), digest(text)]


def _grown(item: Item, had: list[Any]) -> Rows | None:
    """The rows of what an item has more than when it was written; None where it is no longer the same."""
    if had[1] != item.type:
        return None
    if item.type == "tool":
        return _tool_ends(item) if not had[2] else []
    if _noted(item) == had:
        return []
    if item.type == "plan":
        return _begins(item)
    text = _text_of(item)
    if item.type == "reply" and len(text) > had[2] and digest(text[: had[2]]) == had[3]:
        return [_row("text", item.at, {"text": text[had[2]:]})]
    return None


def _ripe(turn: Turn) -> Sequence[Item]:
    """The items of a turn that can be written: a thought that may still be going on waits."""
    if turn.end is None and turn.items and turn.items[-1].type == "thinking":
        return turn.items[:-1]
    return turn.items


def _ended(turn: Turn) -> Rows:
    if turn.end is None:
        return []
    ended: dict[str, Any] = {"reason": _ENDS[turn.end]}
    if turn.error:
        ended["error"] = shortened(turn.error, 2000)
    return [_row("ended", turn.ended_at if turn.ended_at is not None else turn.at, ended)]


def _whole(turn: Turn) -> Rows:
    rows = [_row("turn_start", turn.at, {})]
    for item in _ripe(turn):
        rows.extend(_begins(item))
    return [*rows, *_ended(turn)]


def _mark(turn: Turn, *, passed: bool) -> dict[str, Any]:
    return {
        "last": turn.key,
        "over": turn.end is not None,
        # Of one that was passed over nothing was written: nothing of it is compared.
        "items": None if passed else [_noted(item) for item in _ripe(turn)],
    }


def follow(
    mark: dict[str, Any], reading: Reading, *, passed: Callable[[Sequence[Turn]], Collection[str]] = lambda _turns: (),
) -> Followed:
    """Return what is to be written of ``reading`` after what ``mark`` says was written, and the mark then.

    ``passed`` is given the turns that are new here, and returns the keys of
    those that are on record already: what a task agent of the host was given is.
    """
    turns = reading.turns
    last = mark.get("last")
    result = Followed(mark=dict(mark))
    if last is None:
        fresh: Sequence[Turn] = turns
    else:
        at = next((index for index in range(len(turns) - 1, -1, -1) if turns[index].key == last), None)
        if at is None:
            result.broken = True
            return result
        grown = _last_turn(turns[at], mark)
        if grown is None:
            result.broken = True
            return result
        # (One that was taken for over and goes on, with nothing to write yet, is over still for whoever reads what was
        # written: what comes of it begins a turn of its own.)
        if grown or (turns[at].end is not None and not mark.get("over")):
            result.rows.extend(grown)
            result.mark = _mark(turns[at], passed=mark.get("items") is None)
        fresh = turns[at + 1:]
    known = passed(fresh) if fresh else ()
    for turn in fresh:
        skipped = turn.key in known
        if not skipped:
            result.rows.extend(_whole(turn))
        result.mark = _mark(turn, passed=skipped)
    return result


def _last_turn(turn: Turn, mark: dict[str, Any]) -> Rows | None:
    """The rows of what the last turn written has more now; None where what was written of it is no longer so."""
    had = mark.get("items")
    if not isinstance(had, list):
        return []
    items = _ripe(turn)
    if len(items) < len(had):
        return None
    rows: Rows = []
    for index, noted in enumerate(had):
        item = items[index]
        if item.key != noted[0]:
            return None
        more = _grown(item, noted)
        if more is None or (more and item.type == "reply" and index != len(had) - 1):
            return None
        rows.extend(more)
    for item in items[len(had):]:
        rows.extend(_begins(item))
    if mark.get("over"):
        # It was taken for over, and went on: what came since is shown as a turn of its own.
        return [_row("turn_start", turn.at, {}), *rows, *_ended(turn)] if rows else rows
    return [*rows, *_ended(turn)]


def latest(reading: Reading, most: int) -> Reading:
    """Return the latest turns of a reading that come to no more than ``most`` rows; ``cut`` where some were left out."""
    kept: list[Turn] = []
    rows = 0
    for turn in reversed(reading.turns):
        rows += len(_whole(turn))
        if kept and rows > most:
            return Reading(turns=tuple(reversed(kept)), cut=True)
        kept.append(turn)
    return reading
