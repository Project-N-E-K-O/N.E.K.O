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

"""What the agency shows of what the task agents use (docs/design/nekopower-agency/04-agency-ui.md 7, 8 and 11).

Three things, each worked out when a page asks for it and never otherwise:

* ``meter``: of one session, how full its conversation is, how fast it is
  now, and what it may still use;
* ``overview``: of the last days, what was used by the hour and by kind of
  task agent, and what became of the commissions of each kind;
* ``requests``: of the last days, every request, the newest first.

Read from the ledger. A request is a ``usage`` row of ``events``: what its
runtime said it used, as the provider counted it, with the moment it ended.
One made for a commission is among the rows of that commission; one made for
none (a session summed up while idle, a messenger, a side question) among
those of its session (``SESSION_ROWS_PREFIX``). What takes long to add up is
read on a connection of its own, off the event loop and off the ledger's
thread (``Ledger.read``). No model is asked and nothing is written.

Of a kind that says nothing of its requests, how full the context of its
sessions is may be told all the same: the latest ``context`` row among those
of the session, as its runtime said it.

A number a kind of task agent does not report is None, never 0: what a kind
reports is known from its capabilities (``RuntimeCapabilities.usage``), and a
request that leaves something out (a runtime that does not say when it asked)
leaves it out here.

How it is counted:

* what a request used is all that was sent and all that came back, read from a
  cache or not: what the limit of a commission goes by (``Commission.tokens``);
* how fast is what came back over how long the whole request took, the wait for
  the first of it included. Without the wait it would be what a model writes
  out loud: one that thinks without showing it would seem to write hundreds
  of times as fast as it does;
* a request ``missed`` what the one before had read when it read a good deal,
  next to nothing of it from the cache, and its session had read from the cache
  before: neither a first request, nor one of a provider that says nothing of
  its cache;
* hours and days are those of the clock of this computer, as the day of the
  free quota is.
"""

from __future__ import annotations

import datetime
import heapq
import json
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

logger = logging.getLogger(__name__)

# How many days an overview goes back at most, and when a page does not say.
DAYS_MAX = 30
DAYS = 7
# How many of the latest requests of a session are told one by one.
RECENT = 14
# How many commissions of a session, the latest that changed first, its newest request and turn are looked for in.
_COMMISSIONS_LOOKED_AT = 20
# How many commissions of a kind are told one by one.
OUTCOMES = 60
REQUESTS_PAGE = 50
REQUESTS_PAGE_MAX = 200
# From how much read on a request is one that could have read most of it from the cache, and
# the part of it read from there below which it is taken to have read none.
_REUSE_LEAST = 4_000
_REUSE_SHARE = 0.1
# A request that took longer than this is one the clock was changed in.
_SECONDS_MAX = 6 * 3600.0
# How far before the moment asked for rows are looked for: rows are in the order they were
# written in, their times only as long as the clock was not set back.
_CLOCK_SLACK = 86400.0
# Hours begin at whole quarters of an hour of the epoch, whatever the time zone.
_SLOT = 900
_CHUNK = 400
# What a commission ran in; of one never begun, what its session did, or was asked to.
_KIND = "COALESCE(NULLIF(c.runtime, ''), NULLIF(s.runtime, ''), NULLIF(s.wanted_runtime, ''), 'builtin')"

# ``{"limited", "used", "limit", ...}`` of ``get_agent_quota_status``: given whether the
# model that is asked about is the free one (None: the one the agent has now).
FreeQuota = Callable[[bool | None], Awaitable[Mapping[str, Any] | None]]


def _number(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _whole(value: Any) -> int:
    return max(0, int(_number(value)))


def _payload(text: Any) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _seconds(ended_at: float, used: Mapping[str, Any]) -> float | None:
    """How long a request took; None where its runtime did not say."""
    took = used.get("duration_ms")
    if isinstance(took, (int, float)) and not isinstance(took, bool) and took > 0:
        return float(took) / 1000.0
    began = used.get("request_started_at")
    if isinstance(began, (int, float)) and not isinstance(began, bool) and 0 < ended_at - began <= _SECONDS_MAX:
        return ended_at - float(began)
    return None


def _rate(written: float, seconds: float | None) -> float | None:
    return round(written / seconds, 1) if seconds and written > 0 else None


def _read(used: Mapping[str, Any]) -> int:
    return _whole(used.get("input")) + _whole(used.get("cache_read")) + _whole(used.get("cache_write"))


def _part(used: Mapping[str, Any]) -> str:
    """What a request was for: the work, summing the conversation up, or a question beside it."""
    if used.get("summary") is True:
        return "summary"
    return "aside" if used.get("ephemeral") is True else "work"


def _first_row_since(conn: sqlite3.Connection, since: float) -> int:
    """The ``rowid`` rows of ``events`` as new as ``since`` begin at. Rows are only ever added: found by halving."""
    last = conn.execute("SELECT MAX(rowid) AS last FROM events").fetchone()["last"]
    low, high = 1, int(last or 0) + 1
    since -= _CLOCK_SLACK
    while low < high:
        middle = (low + high) // 2
        row = conn.execute("SELECT rowid, ts FROM events WHERE rowid >= ? ORDER BY rowid LIMIT 1", (middle,)).fetchone()
        if row is None or float(row["ts"]) >= since:
            high = middle
        else:
            low = int(row["rowid"]) + 1
    return low


def _chunks(ids: Iterable[str]) -> Iterable[list[str]]:
    found = sorted(set(ids))
    for start in range(0, len(found), _CHUNK):
        yield found[start : start + _CHUNK]


def daily_allowance(quota: Mapping[str, Any] | None, now: float) -> dict[str, Any] | None:
    """What of the free quota of today is used, as a page shows it; None where nothing is limited."""
    if not quota or quota.get("limited") is not True:
        return None
    parts = [
        {"of": of, "used": _whole(quota.get(used)), "limit": _whole(quota.get(limit))}
        for of, used, limit in (
            ("requests", "used", "limit"),
            ("read", "input_tokens", "input_token_limit"),
            ("written", "output_tokens", "output_token_limit"),
        )
        if _whole(quota.get(limit)) > 0
    ]
    if not parts:
        return None
    today = datetime.datetime.fromtimestamp(now).date()
    began, ends = _midnight(today), _midnight(today + datetime.timedelta(days=1))
    return {
        "parts": parts,
        "tightest": max(parts, key=lambda part: part["used"] / part["limit"])["of"],
        "elapsed": round(min(1.0, max(0.0, (now - began) / (ends - began))), 4),
        "resets_at": ends,
        "exceeded": quota.get("exceeded") is True,
    }


def _midnight(day: datetime.date) -> float:
    return datetime.datetime.combine(day, datetime.time.min).timestamp()


class UsageBoard:
    """Reads the numbers a page of the agency shows. Holds nothing: one is made for each question.

    ``host`` is a ``NekoPowerHost``; ``free_quota`` tells where today's free
    quota stands, None where there is nobody to tell it.
    """

    def __init__(
        self, host: Any, free_quota: FreeQuota | None = None, *, clock: Callable[[], float] = time.time, outside: bool = True,
    ) -> None:
        self._host = host
        self._ledger = host.ledger
        self._free_quota = free_quota
        self._clock = clock
        # Whether what was used in the sessions of other programs is told of too (not to a page on another computer).
        self._outside = outside

    # -- one session -------------------------------------------------------

    async def meter(self, session_id: str) -> dict[str, Any] | None:
        """Return ``{"kind", "reports", "context", "speed", "allowance", "helpers"}`` of a session; None for an unknown one."""
        from nekopower.runtime_drivers import HOST_ACCOUNT, RUNTIME_BUILTIN, recorded_capabilities, spending_of

        found = await self._ledger.usage_in_hand(session_id)
        if found is None:
            return None
        session, held, latest, standing = found
        kind = session.runtime or (latest.runtime if latest is not None else None) or session.wanted_runtime or RUNTIME_BUILTIN
        can = recorded_capabilities(kind)
        now = self._clock()
        spending = spending_of(kind, session.account, can)
        counted = spending.counted
        rows = await self._ledger.read(lambda conn: _of_session(conn, session_id, latest.id if latest else None, now, counted))
        told: dict[str, Any] = {
            "kind": kind, "reports": spending.usage, "context": None, "speed": None, "allowance": None,
            "helpers": rows["helpers"],
        }
        own = await self._own(kind, session)
        if not counted:
            told["context"] = rows["context"]
            told["allowance"] = {"commission": None, "own": own, "daily": None} if own is not None else None
        else:
            # One that uses the host's model in the program of another maker is told by that how full its context is, and
            # the host counts the rest. Of any other, what such a program said was before it came to where it is now.
            said = rows["context"] if session.account == HOST_ACCOUNT else None
            told["context"] = said or await self._context(session, latest, can, rows["last"])
            told["speed"] = rows["speed"]
            told["allowance"] = await self._allowance(session, held or latest, standing, own)
        return told

    async def _context(self, session: Any, latest: Any, can: Any, last: Mapping[str, Any] | None) -> dict[str, Any] | None:
        used = _whole(session.context_tokens)
        if used <= 0 and session.requests > 0 and not can.owns_transcript:
            # Summed up since its last request: how long it is now is told by its next one, and is estimated until then.
            parts = await self._host.session_context(session.id)
            used = _whole((parts or {}).get("total_used"))
        if used <= 0:
            return None
        window = await self._window(latest)
        if window is None:
            return None
        return {
            "used": used,
            "window": window["window"],
            "compact_at": window["compact_at"] if can.host_compacts else None,
            "cached": _whole(last.get("cache_read")) if last is not None else None,
            "fresh": _whole(last.get("input")) + _whole(last.get("cache_write")) if last is not None else None,
        }

    async def _window(self, commission: Any) -> dict[str, Any] | None:
        """What sessions with the model of a commission are managed for; None where that cannot be told."""
        if commission is None:
            return None
        try:
            model = await self._host.task_agents.model_of_commission(commission.id)
            if model and model.get("model"):
                return await self._host.model_capabilities.describe_window(model.get("base_url"), model.get("model"))
        except Exception:  # noqa: BLE001 - the rest is told all the same
            logger.warning("reading the window of a session failed", exc_info=True)
        return None

    async def _own(self, kind: str, session: Any) -> dict[str, Any] | None:
        """What is left of the user's account the session works with, as its agent said it last; None where nothing is said of one."""
        from nekopower.host.familiar_accounts import OWN

        # (One begun before accounts were kept works with the user's own sign-in.)
        account = session.account or (OWN if session.runtime else "")
        try:
            return await self._host.accounts.left(kind, account) if account else None
        except Exception:  # noqa: BLE001 - the rest is told all the same
            logger.warning("reading what is left of an account failed", exc_info=True)
            return None

    async def _allowance(self, session: Any, commission: Any, standing: Any, own: dict[str, Any] | None) -> dict[str, Any] | None:
        of_commission = None
        if commission is not None:
            if standing is None:
                standing = await self._ledger.usage_standing(commission.id)
            usage = await self._host.task_agents.usage_view(commission, standing, session)
            of_commission = {
                "id": commission.id,
                "title": commission.title,
                "status": "resting" if commission.resting else commission.status,
                # Of all the work it belongs to, which is what the limit is of.
                "used": usage["used"],
                "limit": usage["limit"],
                "requests": usage["commission"]["requests"],
                "started_at": commission.started_at,
                "ended_at": commission.ended_at,
            }
        daily = await self._daily(True) if session.model_free else None
        if of_commission is None and daily is None and own is None:
            return None
        return {"commission": of_commission, "own": own, "daily": daily}

    async def _daily(self, metered: bool | None) -> dict[str, Any] | None:
        if self._free_quota is None:
            return None
        try:
            return daily_allowance(await self._free_quota(metered), self._clock())
        except Exception:  # noqa: BLE001 - the rest is told all the same
            logger.warning("reading the free quota of today failed", exc_info=True)
            return None

    async def context_parts(self, session_id: str) -> dict[str, Any] | None:
        """Return ``{"parts", "estimated"}``: what a session's conversation is made of; None for an unknown one.

        Only of a session whose conversation the host holds: ``parts`` is
        None for any other. ``rules`` is None where it cannot be told
        from ``brief`` (a session that is not open).
        """
        from nekopower.runtime_drivers import recorded_capabilities, spending_of

        session = await self._ledger.get_session(session_id)
        if session is None:
            return None
        kind = session.runtime or session.wanted_runtime
        can = recorded_capabilities(kind)
        found = None
        if spending_of(kind, session.account, can).counted and not can.owns_transcript and session.requests > 0:
            found = await self._host.session_context(session_id)
        if found is None:
            return {"parts": None, "estimated": False}
        estimated = found.get("estimated") is True
        rules = _whole(found.get("space_brief"))
        return {
            "parts": {
                "messages": _whole(found.get("messages")),
                "tools": _whole(found.get("tools")),
                "rules": rules if rules or not estimated else None,
                "brief": _whole(found.get("system")),
                "free": _whole(found.get("free")),
                "reserve": _whole(found.get("compact_buffer")),
            },
            "estimated": estimated,
        }

    # -- the last days -----------------------------------------------------

    async def overview(self, days: int = DAYS) -> dict[str, Any]:
        """Return what was used in the last ``days`` days, today the last of them, by the hour and by kind."""
        now = self._clock()
        found = await self._ledger.read(lambda conn: _overview(conn, now, max(1, min(int(days), DAYS_MAX)), self._outside))
        return {**found, "daily": await self._daily(None)}

    async def requests(
        self, days: int = DAYS, *, before: int | None = None, limit: int = REQUESTS_PAGE,
        kind: str | None = None, session_id: str | None = None,
    ) -> dict[str, Any]:
        """Return ``{"requests", "next"}``: the requests of the last ``days`` days before the row ``before``, the newest first."""
        today = datetime.datetime.fromtimestamp(self._clock()).date()
        since = _midnight(today - datetime.timedelta(days=max(1, min(int(days), DAYS_MAX)) - 1))
        limit = max(1, min(int(limit), REQUESTS_PAGE_MAX))
        return await self._ledger.read(lambda conn: _requests(conn, since, before, limit, kind, session_id, self._outside))


# -- read off the event loop, on a connection that only reads ----------------


def _of_session(conn: sqlite3.Connection, session_id: str, commission_id: str | None, now: float, counted: bool) -> dict[str, Any]:
    """The latest requests of a session, how its latest turn went, and the task agents its commission started.

    Of a kind whose requests are not told one by one (``counted``), how full its context is in place of the first two.
    That is there as well where such a kind uses the host's model: it says so itself, and the host counts its requests.
    """
    if not counted:
        return {"context": _context_told(conn, session_id), "helpers": _helpers(conn, commission_id) if commission_id else []}
    recent = _recent(conn, session_id)
    turn = _latest_turn(conn, session_id, now)
    speed = None
    if recent:
        ended_at, last = recent[-1]
        took = _seconds(ended_at, last)
        written = _whole(last.get("output"))
        speed = {
            "turn": turn["rate"],
            "last": (
                {"rate": _rate(written, took), "written": written, "seconds": round(took, 1)}
                if took is not None and _rate(written, took) is not None else None
            ),
            "first_output_ms": last.get("first_output_ms"),
            "first_output_avg_ms": turn["first_output_avg_ms"],
            "thinking_seconds": turn["thinking_seconds"],
            "doing_seconds": turn["doing_seconds"],
            "recent": [
                {
                    "at": at,
                    "rate": _rate(_whole(used.get("output")), _seconds(at, used)),
                    "reused": round(_whole(used.get("cache_read")) / _read(used), 3) if _read(used) else None,
                }
                for at, used in recent
            ],
        }
    return {
        "context": _context_told(conn, session_id),
        "last": recent[-1][1] if recent else None,
        "speed": speed,
        "helpers": _helpers(conn, commission_id) if commission_id else [],
    }


def _context_told(conn: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    """How full the context of a session is, as its runtime said it last; None where it never did.

    It says no more than that: not when it sums up, nor what a request found in its cache.
    """
    from nekopower.host.ledger import SESSION_ROWS_PREFIX

    row = conn.execute(
        "SELECT payload FROM events WHERE commission_id = ? AND type = 'context' ORDER BY seq DESC LIMIT 1",
        (f"{SESSION_ROWS_PREFIX}{session_id}",),
    ).fetchone()
    told = _payload(row["payload"]) if row is not None else {}
    used, window = _whole(told.get("used")), _whole(told.get("window"))
    if not used or not window:
        return None
    return {"used": used, "window": window, "compact_at": None, "cached": None, "fresh": None}


def _recent(conn: sqlite3.Connection, session_id: str) -> list[tuple[float, dict[str, Any]]]:
    """The last requests of a session made for its work, the first first."""
    # Side by side, for the newest may be of any of them: one that was taken up again and waits is the
    # latest that changed, and may have been asked for nothing since. (Each is read from its end; those that made
    # no request at all come last, so that any number of them takes no other's place.)
    commissions = conn.execute(
        "SELECT id FROM commissions WHERE session_id = ? ORDER BY requests = 0, updated_at DESC LIMIT ?",
        (session_id, _COMMISSIONS_LOOKED_AT),
    ).fetchall()
    newest_first = heapq.merge(
        *(
            conn.execute(
                "SELECT rowid, ts, payload FROM events WHERE commission_id = ? AND type = 'usage' ORDER BY seq DESC", (row["id"],)
            )
            for row in commissions
        ),
        key=lambda each: -each["rowid"],
    )
    found: list[tuple[float, dict[str, Any]]] = []
    for each in newest_first:
        used = _payload(each["payload"])
        if _part(used) == "work" and used.get("fallback") is not True:
            found.append((float(each["ts"]), used))
            if len(found) >= RECENT:
                break
    return found[::-1]


def _latest_turn(conn: sqlite3.Connection, session_id: str, now: float) -> dict[str, Any]:
    """How the turn a session began last went: how fast, and how long it was thinking and at what it does."""
    from nekopower.host.ledger import HOST_ENDED_REASON

    told: dict[str, Any] = {"rate": None, "first_output_avg_ms": None, "thinking_seconds": None, "doing_seconds": None}
    began = None
    for row in conn.execute(
        # Those never begun come last: any number of them may have been queued since. (One taken up again waits too, and had its turns.)
        "SELECT id FROM commissions WHERE session_id = ? ORDER BY started_at IS NULL, updated_at DESC LIMIT ?",
        (session_id, _COMMISSIONS_LOOKED_AT),
    ).fetchall():
        start = conn.execute(
            "SELECT rowid, commission_id, seq FROM events WHERE commission_id = ? AND type = 'turn_start' ORDER BY seq DESC LIMIT 1",
            (row["id"],),
        ).fetchone()
        if start is not None and (began is None or start["rowid"] > began["rowid"]):
            began = start
    if began is None:
        return told
    written = seconds = 0.0
    waits: list[float] = []
    under_way: dict[str, float] = {}
    spans: list[tuple[float, float]] = []
    # While it waits for the user, whatever it waits in: that is not its own time.
    waits_since: float | None = None
    asked: list[tuple[float, float]] = []
    # Since when it is in hand no more. Of a turn the host went down in there is no end on record, only that.
    left: float | None = None
    over: float | None = None
    for row in conn.execute(
        "SELECT seq, ts, type, CASE WHEN type = 'status' AND json_valid(payload) THEN json_extract(payload, '$.reason') END AS why, "
        "CASE WHEN type = 'usage' THEN payload WHEN NOT json_valid(payload) THEN NULL "
        "WHEN type = 'status' THEN json_extract(payload, '$.to') ELSE json_extract(payload, '$.tool_call_id') END AS said FROM events "
        "WHERE commission_id = ? AND seq > ? AND type IN ('usage', 'tool_start', 'tool_end', 'status', 'ended') ORDER BY seq",
        (began["commission_id"], began["seq"]),
    ):
        at = float(row["ts"])
        if row["type"] == "ended":
            over = at
            break
        if row["type"] == "usage":
            used = _payload(row["said"])
            took = _seconds(at, used)
            if _part(used) == "work" and took is not None:
                seconds += took
                written += _whole(used.get("output"))
                if isinstance(used.get("first_output_ms"), int):
                    waits.append(used["first_output_ms"])
        elif row["type"] == "status":
            if waits_since is not None:
                asked.append((waits_since, at))
            waits_since = at if row["said"] == "waiting_user" else None
            if row["said"] in ("working", "waiting_user"):
                left = None
            elif left is None:
                # (Taken up again, it may wait for a place for long: that is not the time it was put down.)
                left = at if row["why"] != HOST_ENDED_REASON else _last_before(conn, began["commission_id"], row["seq"])
        elif row["type"] == "tool_start":
            under_way[str(row["said"] or "")] = at
        elif (since := under_way.pop(str(row["said"] or ""), None)) is not None:
            spans.append((since, at))
    # Still at them, or left at them when the turn ended.
    until = next((at for at in (over, left) if at is not None), now)
    spans.extend((since, until) for since in under_way.values())
    if waits_since is not None:
        asked.append((waits_since, until))
    if seconds > 0:
        rate = _rate(written, seconds)
        told["rate"] = {"rate": rate, "written": int(written), "seconds": round(seconds, 1)} if rate is not None else None
        told["thinking_seconds"] = round(seconds, 1)
    told["first_output_avg_ms"] = int(sum(waits) / len(waits)) if waits else None
    told["doing_seconds"] = round(_covered([*spans, *asked]) - _covered(asked), 1)
    return told


def _last_before(conn: sqlite3.Connection, commission_id: str, seq: int) -> float:
    """When the last row before this one of a commission was written.

    That a host went down is written by the next one as it starts, however much later that is: it was at work until about here.
    (And with that, in a row before it, what is not to be had back any more: ``_transition``.)
    """
    return float(
        conn.execute(
            "SELECT ts FROM events WHERE commission_id = ? AND seq < ? AND type != 'waits_no_more' ORDER BY seq DESC LIMIT 1", (commission_id, seq)
        ).fetchone()["ts"]
    )


def _covered(spans: list[tuple[float, float]]) -> float:
    """How long at least one of these went on: what goes on side by side is counted once."""
    total, reached = 0.0, float("-inf")
    for began, ended in sorted(spans):
        if ended > reached:
            total += ended - max(began, reached)
            reached = ended
    return total


def _helpers(conn: sqlite3.Connection, commission_id: str) -> list[dict[str, Any]]:
    from nekopower.runtime_drivers import spending_of

    helpers = []
    for row in conn.execute(
        f"SELECT c.id, c.session_id, c.status, c.resting_since, c.requests, "
        "c.tokens_in + c.tokens_out + c.tokens_cache_read + c.tokens_cache_write AS tokens, "
        f"COALESCE(NULLIF(s.name, ''), c.name, '') AS name, COALESCE(s.preset, '') AS preset, {_KIND} AS kind, "
        "COALESCE(s.account, '') AS account "
        "FROM commissions c LEFT JOIN sessions s ON s.id = c.session_id WHERE c.parent_id = ? ORDER BY c.created_at, c.rowid",
        (commission_id,),
    ):
        counted = spending_of(row["kind"], row["account"]).counted
        helpers.append(
            {
                "commission_id": row["id"], "session_id": row["session_id"], "name": row["name"], "kind": row["kind"],
                "preset": row["preset"],
                "status": "resting" if row["status"] == "working" and row["resting_since"] is not None else row["status"],
                "tokens": int(row["tokens"]) if counted else None,
                "requests": int(row["requests"]) if counted else None,
            }
        )
    return helpers


def _kinds_of(conn: sqlite3.Connection, commission_ids: Iterable[str]) -> dict[str, str]:
    """Which kind of task agent each of these commissions was worked on by; of a session's own rows, its session's."""
    from nekopower.host.ledger import SESSION_ROWS_PREFIX

    kinds: dict[str, str] = {}
    ids = set(commission_ids)
    sessions = {each[len(SESSION_ROWS_PREFIX) :] for each in ids if each.startswith(SESSION_ROWS_PREFIX)}
    for some in _chunks(ids):
        holes = ", ".join("?" for _ in some)
        for row in conn.execute(
            f"SELECT c.id, {_KIND} AS kind FROM commissions c LEFT JOIN sessions s ON s.id = c.session_id WHERE c.id IN ({holes})", some
        ):
            kinds[row["id"]] = row["kind"]
    for some in _chunks(sessions):
        holes = ", ".join("?" for _ in some)
        for row in conn.execute(
            "SELECT s.id, COALESCE(NULLIF(s.runtime, ''), NULLIF(s.wanted_runtime, ''), 'builtin') AS kind "
            f"FROM sessions s WHERE s.id IN ({holes})", some
        ):
            kinds[f"{SESSION_ROWS_PREFIX}{row['id']}"] = row["kind"]
    return kinds


def _elsewhere(conn: sqlite3.Connection) -> set[str]:
    """What the rows are of that belong to sessions the user goes on with from another program: their commissions, and they themselves."""
    from nekopower.host.ledger import SESSION_ROWS_PREFIX

    return {str(row[0]) for row in conn.execute(
        "SELECT c.id FROM commissions c JOIN sessions s ON s.id = c.session_id WHERE s.kind = 'outside' "
        "UNION ALL SELECT ? || id FROM sessions WHERE kind = 'outside'", (SESSION_ROWS_PREFIX,)
    )}


def _overview(conn: sqlite3.Connection, now: float, days: int, outside: bool) -> dict[str, Any]:
    from nekopower.host.ledger import ENDED_STATUSES
    from nekopower.runtime_drivers import RUNTIME_BUILTIN, spending_of

    today = datetime.datetime.fromtimestamp(now).date()
    first = today - datetime.timedelta(days=days - 1)
    since, earlier = _midnight(first), _midnight(first - datetime.timedelta(days=days))
    amounts = ("input", "cache_read", "cache_write", "output")
    groups = conn.execute(
        f"SELECT CAST(ts / {_SLOT} AS INTEGER) AS slot, commission_id, COUNT(*) AS requests, "
        + ", ".join(f"COALESCE(SUM(json_extract(payload, '$.{name}')), 0) AS {name}" for name in amounts)
        + " FROM events WHERE rowid >= ? AND type = 'usage' AND ts >= ? AND ts <= ? AND json_valid(payload) "
        "GROUP BY slot, commission_id",
        (_first_row_since(conn, earlier), earlier, now),
    ).fetchall()
    left_off = set() if outside else _elsewhere(conn)
    groups = [row for row in groups if row["commission_id"] not in left_off]
    kind_of = _kinds_of(conn, (row["commission_id"] for row in groups))
    shown = {
        (first + datetime.timedelta(days=at)).isoformat(): {"hours": [{"requests": 0, "tokens": 0} for _ in range(24)], "kinds": {}}
        for at in range(days)
    }
    total = {"requests": 0, "tokens": 0, "read": 0, "cached": 0, "written": 0}
    before = {"requests": 0, "tokens": 0}
    kinds: dict[str, dict[str, Any]] = {}
    in_hour: dict[tuple[str, int], dict[str, int]] = {}
    for row in groups:
        requests, written, cached = int(row["requests"]), int(row["output"]), int(row["cache_read"])
        read = int(row["input"]) + cached + int(row["cache_write"])
        tokens = read + written
        at = row["slot"] * _SLOT
        if at < since:
            before["requests"] += requests
            before["tokens"] += tokens
            continue
        when = datetime.datetime.fromtimestamp(at)
        day = when.date().isoformat()
        kind = kind_of.get(row["commission_id"], RUNTIME_BUILTIN)
        of_kind = kinds.setdefault(kind, {"requests": 0, "tokens": 0, "read": 0, "cached": 0, "written": 0})
        for counted in (total, of_kind):
            counted["requests"] += requests
            counted["tokens"] += tokens
            counted["read"] += read
            counted["cached"] += cached
            counted["written"] += written
        of_day = shown[day]
        for counted in (of_day["hours"][when.hour], of_day["kinds"].setdefault(kind, {"requests": 0, "tokens": 0})):
            counted["requests"] += requests
            counted["tokens"] += tokens
        of_hour = in_hour.setdefault((day, when.hour), {})
        of_hour[row["commission_id"]] = of_hour.get(row["commission_id"], 0) + tokens
    ended: dict[str, list[dict[str, Any]]] = {}
    marks = ", ".join("?" for _ in ENDED_STATUSES)
    for row in conn.execute(
        f"SELECT c.id, c.title, c.session_id, c.status, c.started_at, COALESCE(c.ended_at, c.updated_at) AS at, {_KIND} AS kind "
        "FROM commissions c LEFT JOIN sessions s ON s.id = c.session_id "
        f"WHERE c.route = 'task_agent' AND c.status IN ({marks}) AND COALESCE(c.ended_at, c.updated_at) >= ? ORDER BY at, c.rowid",
        (*sorted(ENDED_STATUSES), since),
    ):
        if row["id"] in left_off:
            continue
        # Stopped by the user, or over before anybody was at it: neither done nor failed.
        quiet = row["status"] == "cancelled" or row["started_at"] is None
        outcome = "done" if row["status"] == "done" else "quiet" if quiet else "failed"
        ended.setdefault(row["kind"], []).append(
            {"id": row["id"], "title": row["title"], "session_id": row["session_id"], "outcome": outcome, "at": row["at"]}
        )
    of_kinds = []
    for kind in {*kinds, *ended}:
        # Of a kind that tells nothing by itself, what was counted is of those of it that used the host's model: it is
        # told then. (On the user's own account there no request is counted, and none is among ``kinds``.)
        reports = "full" if kind in kinds else spending_of(kind, None).usage
        # Of a kind that reports nothing it is not known what it used, and that is not nothing.
        used = kinds.get(kind) or (dict.fromkeys(total, 0) if reports == "full" else dict.fromkeys(total))
        commissions = ended.get(kind, [])
        of_kinds.append(
            {
                "kind": kind,
                "reports": reports,
                **used,
                "outcomes": {name: sum(item["outcome"] == name for item in commissions) for name in ("done", "failed", "quiet")},
                "recent": commissions[-OUTCOMES:],
                "own": None,
                # No kind says what it was charged yet.
                "cost": None,
            }
        )
    of_kinds.sort(key=lambda item: (-(item["tokens"] or 0), -len(item["recent"]), item["kind"]))
    return {
        "since": since,
        "until": now,
        "days": [{"day": day, **each} for day, each in shown.items()],
        "total": total,
        "before": before,
        "peak": _peak(conn, shown, in_hour),
        "kinds": of_kinds,
    }


def _peak(conn: sqlite3.Connection, shown: dict[str, Any], in_hour: dict[tuple[str, int], dict[str, int]]) -> dict[str, Any] | None:
    """The hour most was used in, and the commission most of that was for (None: it was for none)."""
    if not in_hour:
        return None
    (day, hour), commissions = max(in_hour.items(), key=lambda item: (sum(item[1].values()), item[0]))
    most = max(commissions, key=lambda each: commissions[each])
    row = conn.execute("SELECT id, title, session_id FROM commissions WHERE id = ?", (most,)).fetchone()
    return {"day": day, "hour": hour, **shown[day]["hours"][hour], "commission": dict(row) if row is not None else None}


def _requests(
    conn: sqlite3.Connection, since: float, before: int | None, limit: int, kind: str | None, session_id: str | None,
    outside: bool,
) -> dict[str, Any]:
    from nekopower.host.ledger import SESSION_ROWS_PREFIX

    # A row of a session itself is of no commission: its session is in its name.
    of_session = f"COALESCE(c.session_id, CASE WHEN c.id IS NULL THEN substr(e.commission_id, {len(SESSION_ROWS_PREFIX) + 1}) END)"
    where, values = "", []
    if before is not None:
        where += " AND e.rowid < ?"
        values.append(int(before))
    if kind:
        where += f" AND {_KIND} = ?"
        values.append(kind)
    if session_id:
        where += f" AND {of_session} = ?"
        values.append(session_id)
    if not outside:
        where += " AND COALESCE(s.kind, '') != 'outside'"
    rows = conn.execute(
        f"SELECT e.rowid AS id, e.commission_id, e.seq, e.ts, e.payload, c.id AS cid, c.title, s.id AS sid, s.name, {_KIND} AS kind "
        "FROM events e LEFT JOIN commissions c ON c.id = e.commission_id "
        f"LEFT JOIN sessions s ON s.id = {of_session} "
        f"WHERE e.rowid >= ? AND e.type = 'usage' AND e.ts >= ?{where} ORDER BY e.rowid DESC LIMIT ?",
        (_first_row_since(conn, since), since, *values, limit + 1),
    ).fetchall()
    told = []
    for row in rows[:limit]:
        used = _payload(row["payload"])
        part, read, cached, took = _part(used), _read(used), _whole(used.get("cache_read")), _seconds(float(row["ts"]), used)
        written = _whole(used.get("output"))
        told.append(
            {
                "id": int(row["id"]),
                "at": float(row["ts"]),
                "kind": row["kind"],
                "session": {"id": row["sid"], "name": row["name"]} if row["sid"] else None,
                "commission": {"id": row["cid"], "title": row["title"]} if row["cid"] else None,
                "read": read,
                "cached": cached,
                "fresh": read - cached,
                "written": written,
                "thought": used.get("reasoning") if isinstance(used.get("reasoning"), int) else None,
                "seconds": round(took, 1) if took is not None else None,
                "first_output_ms": used.get("first_output_ms"),
                "rate": _rate(written, took),
                "context": _whole(used.get("context_tokens")) or None,
                "window": _whole(used.get("context_window")) or None,
                "model": used.get("model") or None,
                "part": part,
                "fallback": used.get("fallback") is True,
                "missed": (
                    part == "work" and read >= _REUSE_LEAST and cached < read * _REUSE_SHARE
                    and used.get("fallback") is not True and _reused_before(conn, row["sid"], int(row["id"]))
                ),
                "compacted": part == "work" and used.get("prefix_changed") is True and _summed_up_before(conn, row),
            }
        )
    return {"requests": told, "next": told[-1]["id"] if len(rows) > limit else None}


def _reused_before(conn: sqlite3.Connection, session_id: str | None, row: int) -> bool:
    """Whether a request of a session before this row, for a commission or for none, read anything from the cache."""
    from nekopower.host.ledger import SESSION_ROWS_PREFIX

    return session_id is not None and conn.execute(
        "SELECT 1 FROM events WHERE commission_id IN (SELECT id FROM commissions WHERE session_id = ? UNION ALL SELECT ?) AND rowid < ? "
        "AND type = 'usage' AND json_valid(payload) AND json_extract(payload, '$.cache_read') > 0 LIMIT 1",
        (session_id, f"{SESSION_ROWS_PREFIX}{session_id}", row),
    ).fetchone() is not None


def _summed_up_before(conn: sqlite3.Connection, row: sqlite3.Row) -> bool:
    """Whether the request before this one of the same commission summed the conversation up."""
    last = conn.execute(
        "SELECT payload FROM events WHERE commission_id = ? AND seq < ? AND type = 'usage' ORDER BY seq DESC LIMIT 1",
        (row["commission_id"], row["seq"]),
    ).fetchone()
    return last is not None and _part(_payload(last["payload"])) == "summary"
