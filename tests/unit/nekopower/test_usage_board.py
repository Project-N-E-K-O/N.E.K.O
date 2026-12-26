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

"""What the agency shows of what the task agents use (``nekopower.host.usage_board``).

The sums are held to a ledger small enough to be added up by hand, which is done in the
comments; what a request writes on record is held to a host with scripted models.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nekopower.host.ledger import SESSION_ROWS_PREFIX, Ledger
from nekopower.host.runtimes import RUNTIME_BUILTIN
from nekopower.host.usage_board import UsageBoard, daily_allowance
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say, usage
from tests.unit.nekopower.host_fakes import make_host
from tests.unit.nekopower.test_host_dsh_wiring import Installation, _dispatch, _host, _report, hosts  # noqa: F401
from tests.unit.nekopower.test_session_journal import _over

# A Thursday, at half past three in the afternoon, wherever this runs.
NOW = datetime.datetime(2026, 12, 24, 15, 30).timestamp()


def _at(day: int, hour: int, minute: int = 0) -> float:
    return datetime.datetime(2026, 12, day, hour, minute).timestamp()


def _used(fresh: int, cached: int, written: int, **more: Any) -> dict[str, Any]:
    return {"input": fresh, "cache_read": cached, "cache_write": 0, "output": written, **more}


@pytest.fixture
async def ledger(tmp_path: Path) -> Any:
    found = Ledger(tmp_path / "ledger.db")
    await found.open()
    yield found
    await found.close()


async def _written(host: Any) -> None:
    """What the host writes with nobody waiting for it is written."""
    while host.task_agents._starting:
        await asyncio.gather(*host.task_agents._starting)


def _board(ledger: Any, *, left: dict[tuple[str, str], Any] | None = None, **more: Any) -> UsageBoard:
    async def model_of_commission(_cid: str) -> dict[str, Any]:
        return {"model": "m", "base_url": "http://models.test/v1"}

    async def usage_view(commission: Any, standing: Any, _kept: Any) -> dict[str, Any]:
        return {"commission": {"requests": commission.requests}, "used": commission.tokens, "limit": 5_000_000}

    async def describe_window(_url: Any, _model: Any) -> dict[str, Any]:
        return {"window": 200_000, "compact_at": 170_000}

    async def left_of(runtime: str, account: str) -> Any:
        return (left or {}).get((runtime, account))

    host = SimpleNamespace(
        ledger=ledger,
        accounts=SimpleNamespace(left=left_of),
        task_agents=SimpleNamespace(model_of_commission=model_of_commission, usage_view=usage_view),
        model_capabilities=SimpleNamespace(describe_window=describe_window),
        **more,
    )
    return UsageBoard(host, clock=lambda: NOW)


async def _put(ledger: Any, *, sessions: list[dict[str, Any]] = (), commissions: list[dict[str, Any]] = (), rows: list[tuple] = ()) -> None:
    def insert(conn: sqlite3.Connection, table: str, values: dict[str, Any]) -> None:
        conn.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})", list(values.values()))

    def work(conn: sqlite3.Connection) -> None:
        for each in sessions:
            insert(conn, "sessions", {"lanlan_name": "Lan", "kind": "single", "status": "idle", "created_at": 1, "last_active_at": 1, "name": each["id"], **each})
        for each in commissions:
            insert(conn, "commissions", {
                "lanlan_name": "Lan", "title": each["id"], "dispatch_text": "", "source": "console", "route": "task_agent",
                "created_at": 1, "updated_at": each.get("ended_at") or NOW, "started_at": 1, **each,
            })
        for seq, (commission_id, ts, kind, payload) in enumerate(rows, 1):
            insert(conn, "events", {"commission_id": commission_id, "seq": seq, "ts": ts, "type": kind, "payload": json.dumps(payload)})

    await ledger.run(work)


async def _a_week(ledger: Any) -> None:
    """Four requests this week and one the week before, by two kinds; and what became of five commissions."""
    await _put(
        ledger,
        sessions=[{"id": "s-a", "runtime": "builtin"}, {"id": "s-d", "runtime": "dsh"}, {"id": "s-c", "runtime": "codex"}],
        commissions=[
            {"id": "a1", "session_id": "s-a", "runtime": "builtin", "status": "done", "ended_at": _at(22, 14, 40)},
            {"id": "a2", "session_id": "s-a", "runtime": "builtin", "status": "blocked", "ended_at": _at(23, 9)},
            {"id": "a3", "session_id": "s-a", "runtime": "builtin", "status": "cancelled", "ended_at": _at(23, 10)},
            {"id": "a0", "session_id": "s-a", "runtime": "builtin", "status": "done", "ended_at": _at(12, 9)},
            {"id": "d1", "session_id": "s-d", "runtime": "dsh", "status": "working"},
            {"id": "c1", "session_id": "s-c", "runtime": "codex", "status": "failed", "started_at": None, "ended_at": _at(24, 8)},
        ],
        rows=[
            # The week before: 900 + 100.
            ("a0", _at(12, 9), "usage", _used(900, 0, 100)),
            # Tuesday, two in one hour: 1000 + 200, and 100 + 1000 + 50.
            ("a1", _at(22, 14, 5), "usage", _used(1000, 0, 200)),
            ("a1", _at(22, 14, 5), "tool_end", {"text": "x" * 500}),
            ("a1", _at(22, 14, 50), "usage", _used(100, 1000, 50)),
            # Of the session itself, while nothing was under way in it: 40 + 10.
            (f"{SESSION_ROWS_PREFIX}s-a", _at(23, 3), "usage", _used(40, 0, 10, summary=True)),
            # Today, by the other kind: 500 + 60.
            ("d1", _at(24, 15), "usage", _used(500, 0, 60)),
        ],
    )


async def test_what_was_used_in_sessions_of_other_programs_is_left_off_where_it_is_not_to_be_told(ledger):
    """All that is told is as it would be without them."""
    await _a_week(ledger)
    board = UsageBoard(_board(ledger)._host, clock=lambda: NOW, outside=False)
    plain = await board.overview(7), await board.requests(7, limit=3)
    assert plain == (await _board(ledger).overview(7), await _board(ledger).requests(7, limit=3))
    await _put(
        ledger,
        sessions=[{"id": "s-o", "runtime": "codex", "kind": "outside"}],
        commissions=[{"id": "o1", "session_id": "s-o", "runtime": "codex", "status": "done", "ended_at": _at(24, 9)}],
        rows=[
            ("o1", _at(24, 15, 10), "usage", _used(90000, 0, 100)), (f"{SESSION_ROWS_PREFIX}s-o", _at(24, 15, 11), "usage", _used(40, 0, 10)),
        ],
    )
    assert (await _board(ledger).overview(7))["peak"]["commission"]["id"] == "o1"
    assert (await board.overview(7), await board.requests(7, limit=3)) == plain
    assert (await board.requests(7, session_id="s-o"))["requests"] == []


async def test_a_week_adds_up_as_it_does_by_hand(ledger):
    await _a_week(ledger)
    found = await _board(ledger).overview(7)
    assert [day["day"] for day in found["days"]] == [f"2026-12-{day}" for day in range(18, 25)]
    assert all(len(day["hours"]) == 24 for day in found["days"])
    by_day = {day["day"][-2:]: day for day in found["days"]}
    assert by_day["22"]["hours"][14] == {"requests": 2, "tokens": 1200 + 1150}
    assert by_day["23"]["hours"][3] == {"requests": 1, "tokens": 50}
    assert by_day["24"]["hours"][15] == {"requests": 1, "tokens": 560}
    assert sum(hour["requests"] for day in found["days"] for hour in day["hours"]) == 4
    assert by_day["22"]["kinds"] == {"builtin": {"requests": 2, "tokens": 2350}}
    assert by_day["24"]["kinds"] == {"dsh": {"requests": 1, "tokens": 560}}
    # Read: 1000 + 1100 + 40 + 500; written: 200 + 50 + 10 + 60.
    assert found["total"] == {"requests": 4, "tokens": 2960, "read": 2640, "cached": 1000, "written": 320}
    assert found["before"] == {"requests": 1, "tokens": 1000}
    assert found["peak"] == {
        "day": "2026-12-22", "hour": 14, "requests": 2, "tokens": 2350,
        "commission": {"id": "a1", "title": "a1", "session_id": "s-a"},
    }
    assert found["daily"] is None


async def test_each_kind_is_told_with_what_it_reports_and_nothing_made_up(ledger):
    await _a_week(ledger)
    kinds = {item["kind"]: item for item in (await _board(ledger).overview(7))["kinds"]}
    assert list(kinds) == ["builtin", "dsh", "codex"]
    builtin = kinds["builtin"]
    assert (builtin["requests"], builtin["tokens"]) == (3, 2400)
    # Of the week before, a0 is none of these; stopped is neither done nor failed.
    assert builtin["outcomes"] == {"done": 1, "failed": 1, "quiet": 1}
    assert [item["id"] for item in builtin["recent"]] == ["a1", "a2", "a3"]
    assert kinds["dsh"]["outcomes"] == {"done": 0, "failed": 0, "quiet": 0}
    # It never says what it used: not known, which is not nothing. Over before anybody was at it.
    codex = kinds["codex"]
    assert codex["reports"] == "context" and codex["cost"] is None
    assert [codex[name] for name in ("requests", "tokens", "read", "cached", "written")] == [None] * 5
    assert codex["outcomes"] == {"done": 0, "failed": 0, "quiet": 1}


async def test_a_ledger_nothing_was_done_in_is_an_empty_week(ledger):
    found = await _board(ledger).overview(3)
    assert len(found["days"]) == 3 and found["peak"] is None and found["kinds"] == []
    assert found["total"]["requests"] == found["before"]["requests"] == 0
    assert (await _board(ledger).requests(3)) == {"requests": [], "next": None}


async def test_the_requests_come_newest_first_by_pages_and_by_session(ledger):
    await _a_week(ledger)
    board = _board(ledger)
    first = await board.requests(7, limit=3)
    assert [(item["kind"], item["read"], item["cached"], item["fresh"], item["written"]) for item in first["requests"]] == [
        ("dsh", 500, 0, 500, 60), ("builtin", 40, 0, 40, 10), ("builtin", 1100, 1000, 100, 50),
    ]
    alone = first["requests"][1]
    assert alone["part"] == "summary" and alone["commission"] is None and alone["session"] == {"id": "s-a", "name": "s-a"}
    rest = await board.requests(7, limit=3, before=first["next"])
    assert [item["commission"]["id"] for item in rest["requests"]] == ["a1"] and rest["next"] is None
    assert len((await board.requests(7, session_id="s-a"))["requests"]) == 3
    assert len((await board.requests(7, kind="dsh"))["requests"]) == 1
    # Further back, the one of the week before as well.
    assert len((await board.requests(30))["requests"]) == 5


async def test_a_request_that_read_everything_anew_is_marked_only_where_the_one_before_was_reused(ledger):
    read_anew = _used(50_000, 0, 10)
    await _put(
        ledger,
        sessions=[{"id": each, "runtime": "builtin"} for each in ("s-a", "s-b", "s-c")],
        commissions=[{"id": "a1", "session_id": "s-a", "status": "working"}, {"id": "b1", "session_id": "s-b", "status": "working"}],
        rows=[
            ("a1", _at(24, 9, 0), "usage", read_anew),  # The first: nothing there was to be read again.
            ("a1", _at(24, 9, 1), "usage", _used(100, 50_000, 10)),
            ("a1", _at(24, 9, 2), "usage", _used(60_000, 0, 700, summary=True)),
            ("a1", _at(24, 9, 3), "usage", {**read_anew, "prefix_changed": True}),
            ("a1", _at(24, 9, 4), "usage", _used(900, 0, 10)),  # Too little to tell.
            # A provider that never says anything of its cache.
            ("b1", _at(24, 9, 0), "usage", read_anew),
            ("b1", _at(24, 9, 1), "usage", read_anew),
            # What a session used for no commission, as her talk does.
            (f"{SESSION_ROWS_PREFIX}s-c", _at(24, 9, 0), "usage", _used(100, 50_000, 10)),
            (f"{SESSION_ROWS_PREFIX}s-c", _at(24, 9, 1), "usage", read_anew),
        ],
    )
    assert [item["missed"] for item in (await _board(ledger).requests(1, session_id="s-c"))["requests"]] == [True, False]
    found = (await _board(ledger).requests(1, session_id="s-a"))["requests"][::-1]
    assert [item["missed"] for item in found] == [False, False, False, True, False]
    assert [item["compacted"] for item in found] == [False, False, False, True, False]
    assert not any(item["missed"] for item in (await _board(ledger).requests(1, session_id="s-b"))["requests"])


async def test_how_a_turn_goes_is_told_by_its_own_requests_and_calls(ledger):
    began = _at(24, 15, 0)
    await _put(
        ledger,
        sessions=[{"id": "s-a", "runtime": "builtin", "context_tokens": 122_000, "requests": 3}],
        commissions=[
            {"id": "a1", "session_id": "s-a", "runtime": "builtin", "status": "working", "tokens_in": 1_600_000, "requests": 3},
            {"id": "k1", "session_id": "s-a", "runtime": "codex", "status": "working", "parent_id": "a1", "name": "Helper"},
            {"id": "k2", "session_id": "s-a", "runtime": "dsh", "status": "done", "parent_id": "a1", "tokens_out": 70, "requests": 2, "ended_at": NOW},
        ],
        rows=[
            # Of the turn before: 100 written in 1 second.
            ("a1", began - 60, "turn_start", {}),
            ("a1", began - 50, "usage", _used(1000, 9000, 100, duration_ms=1000, first_output_ms=100)),
            ("a1", began - 49, "ended", {"reason": "completed"}),
            ("a1", began, "turn_start", {}),
            # 400 written in 10 seconds, and 200 in 5 by when it was asked: 600 in 15.
            ("a1", began + 10, "usage", _used(2000, 8000, 400, duration_ms=10_000, first_output_ms=2000)),
            ("a1", began + 10, "usage", _used(5, 5, 5, ephemeral=True, duration_ms=9000)),
            # Three calls side by side, 10 to 30, 20 to 40 and 22 to 25: at it for 30 seconds.
            ("a1", began + 10, "tool_start", {"tool_call_id": "x"}),
            ("a1", began + 20, "tool_start", {"tool_call_id": "y"}),
            ("a1", began + 22, "tool_start", {"tool_call_id": "w"}),
            ("a1", began + 25, "tool_end", {"tool_call_id": "w"}),
            ("a1", began + 30, "tool_end", {"tool_call_id": "x"}),
            ("a1", began + 40, "tool_end", {"tool_call_id": "y"}),
            ("a1", began + 50, "usage", _used(1000, 19_000, 200, request_started_at=began + 45)),
            # Still at it: since a minute before now.
            ("a1", NOW - 60, "tool_start", {"tool_call_id": "z"}),
        ],
    )
    found = await _board(ledger).meter("s-a")
    assert (found["kind"], found["reports"]) == ("builtin", "full")
    assert found["context"] == {"used": 122_000, "window": 200_000, "compact_at": 170_000, "cached": 19_000, "fresh": 1000}
    speed = found["speed"]
    assert speed["turn"] == {"rate": 40.0, "written": 600, "seconds": 15.0}
    assert speed["last"] == {"rate": 40.0, "written": 200, "seconds": 5.0}
    assert (speed["first_output_ms"], speed["first_output_avg_ms"]) == (None, 2000)
    assert (speed["thinking_seconds"], speed["doing_seconds"]) == (15.0, 90.0)
    assert [(item["rate"], item["reused"]) for item in speed["recent"]] == [(100.0, 0.9), (40.0, 0.8), (40.0, 0.95)]
    of_commission = found["allowance"]["commission"]
    assert (of_commission["id"], of_commission["used"], of_commission["limit"]) == ("a1", 1_600_000, 5_000_000)
    assert found["allowance"]["daily"] is None
    assert [(item["commission_id"], item["name"], item["tokens"], item["requests"]) for item in found["helpers"]] == [
        ("k1", "s-a", None, None), ("k2", "s-a", 70, 2),
    ]


async def test_the_time_the_user_takes_to_answer_is_not_told_as_time_at_work(ledger):
    began = _at(24, 13, 0)
    await _put(
        ledger,
        sessions=[{"id": each, "runtime": "builtin", "context_tokens": 1000, "requests": 1} for each in ("s-a", "s-b")],
        commissions=[
            {"id": "a1", "session_id": "s-a", "runtime": "builtin", "status": "working"},
            {"id": "b1", "session_id": "s-b", "runtime": "builtin", "status": "waiting_user"},
        ],
        rows=[
            ("a1", began, "turn_start", {}),
            ("a1", began, "usage", _used(100, 0, 10)),
            # A command of 100 seconds, and a question put 20 seconds into it that is answered two hours later.
            ("a1", began, "tool_start", {"tool_call_id": "x"}),
            ("a1", began + 20, "tool_start", {"tool_call_id": "ask"}),
            ("a1", began + 20, "status", {"from": "working", "to": "waiting_user"}),
            ("a1", began + 7220, "status", {"from": "waiting_user", "to": "working"}),
            ("a1", began + 7220, "tool_end", {"tool_call_id": "ask"}),
            ("a1", began + 7300, "tool_end", {"tool_call_id": "x"}),
            # It still waits.
            ("b1", began, "turn_start", {}),
            ("b1", began, "usage", _used(100, 0, 10)),
            ("b1", began, "tool_start", {"tool_call_id": "ask"}),
            ("b1", began + 5, "status", {"from": "working", "to": "waiting_user"}),
        ],
    )
    board = _board(ledger)
    assert [(await board.meter(each))["speed"]["doing_seconds"] for each in ("s-a", "s-b")] == [100.0, 5.0]


@pytest.mark.parametrize("unheard", [False, True], ids=["heard-all", "with-a-sentence-it-did-not-hear"])
async def test_a_turn_the_host_went_down_in_does_not_go_on_for_ever(tmp_path, unheard):
    began = _at(21, 9, 0)
    clock = SimpleNamespace(now=began)
    first = Ledger(tmp_path / "ledger.db", clock=lambda: clock.now)
    await first.open()
    session = await first.create_session(lanlan_name="Lan", kind="single", project=None, runtime="builtin", status="running")
    await _put(
        first,
        commissions=[{"id": "a1", "session_id": session.id, "runtime": "builtin", "status": "working"}],
        rows=[
            ("a1", began, "turn_start", {}),
            ("a1", began, "usage", _used(100, 0, 10)),
            ("a1", began, "tool_start", {"tool_call_id": "x"}),
            ("a1", began + 10, "tool_end", {"tool_call_id": "x"}),
            ("a1", began + 10, "tool_start", {"tool_call_id": "y"}),
            # The last that is known of it.
            ("a1", began + 25, "text", {"text": "x"}),
        ],
    )
    await first.run(lambda conn: conn.execute("UPDATE sessions SET requests = 1, context_tokens = 1000"))
    if unheard:
        clock.now = began + 25
        assert await first.to_tell_add("a1", "said", "make it blue", noted=("told", {"text": "make it blue"}))
        assert await first.unheard("a1")
    await first.close()
    # Closed for the night.
    clock.now = began + 36_000
    again = Ledger(tmp_path / "ledger.db", clock=lambda: clock.now)
    await again.open()
    try:
        assert (await again.get("a1")).status == "failed"
        last = await again.run(lambda conn: conn.execute("SELECT type FROM events WHERE commission_id = 'a1' ORDER BY seq DESC LIMIT 2").fetchall())
        assert [row["type"] for row in last] == ["status", "waits_no_more" if unheard else "text"]
        # Three days on it is told the same, and nothing of the night.
        assert (await _board(again).meter(session.id))["speed"]["doing_seconds"] == 25.0
        # Also once it was taken up again, and waits for a place.
        clock.now = began + 43_200
        assert (await again.transition("a1", "queued", reason="taken up again; waiting for a place")).applied
        assert (await _board(again).meter(session.id))["speed"]["doing_seconds"] == 25.0
    finally:
        await again.close()


async def test_a_turn_is_found_however_many_commissions_were_queued_since(ledger):
    began = _at(24, 15, 0)
    await _put(
        ledger,
        sessions=[{"id": each, "runtime": "builtin", "context_tokens": 1000, "requests": 1} for each in ("s-a", "s-b")],
        commissions=[
            {"id": "a1", "session_id": "s-a", "runtime": "builtin", "status": "working", "updated_at": began},
            *({"id": f"q{at}", "session_id": "s-a", "runtime": "builtin", "status": "queued", "updated_at": began + at, "started_at": None} for at in range(1, 5)),
            # Another session, whose latest was taken up again and waits for a place, after three that are over.
            *({"id": f"d{at}", "session_id": "s-b", "runtime": "builtin", "status": "done", "updated_at": began - at} for at in range(1, 4)),
            {"id": "b1", "session_id": "s-b", "runtime": "builtin", "status": "queued", "updated_at": began + 20},
        ],
        rows=[
            *((f"d{at}", began - 100 * at, "turn_start", {}) for at in (3, 2, 1)),
            ("a1", began, "turn_start", {}), ("a1", began + 10, "usage", _used(2000, 8000, 400, duration_ms=10_000)),
            ("b1", began, "turn_start", {}), ("b1", began + 10, "usage", _used(2000, 8000, 300, duration_ms=10_000)),
        ],
    )
    board = _board(ledger)
    assert (await board.meter("s-a"))["speed"]["turn"] == {"rate": 40.0, "written": 400, "seconds": 10.0}
    assert (await board.meter("s-b"))["speed"]["turn"] == {"rate": 30.0, "written": 300, "seconds": 10.0}


async def test_the_last_requests_are_the_last_that_were_made_whichever_commission_changed_last(ledger):
    began = _at(24, 9, 0)
    await _put(
        ledger,
        sessions=[{"id": "s-a", "runtime": "builtin", "context_tokens": 1000, "requests": 22}],
        commissions=[
            # Taken up again a moment ago, and asked for nothing since.
            {"id": "old", "session_id": "s-a", "runtime": "builtin", "status": "queued", "updated_at": NOW, "requests": 20},
            {"id": "new", "session_id": "s-a", "runtime": "builtin", "status": "done", "updated_at": began + 9000, "requests": 2},
            # Any number that failed before they asked for anything.
            *({"id": f"f{at}", "session_id": "s-a", "runtime": "builtin", "status": "failed", "updated_at": began + 9100 + at} for at in range(30)),
        ],
        rows=[
            *(("old", began + at, "usage", _used(100, 0, 10, duration_ms=1000)) for at in range(20)),
            *(("new", began + 5000 + at, "usage", _used(100, 0, 70, duration_ms=1000)) for at in range(2)),
        ],
    )
    speed = (await _board(ledger).meter("s-a"))["speed"]
    assert speed["last"]["written"] == 70
    assert [item["rate"] for item in speed["recent"]] == [10.0] * 12 + [70.0] * 2


async def test_a_kind_that_says_only_how_full_its_context_is_has_that_number_and_no_other(ledger, monkeypatch):
    from nekopower.host import usage_board

    await _put(
        ledger, sessions=[{"id": "s-c", "runtime": "codex"}, {"id": "s-e", "runtime": "codex"}],
        commissions=[
            {"id": "c1", "session_id": "s-c", "runtime": "codex", "status": "working"},
            # Any number of others that wait for their turn, or are at work and nothing was said for them, change nothing of it.
            *({"id": f"q{at}", "session_id": "s-c", "status": "queued", "started_at": None, "updated_at": NOW + at} for at in range(25)),
            *({"id": f"w{at}", "session_id": "s-c", "runtime": "codex", "status": "working", "updated_at": NOW + at} for at in range(25)),
        ],
        rows=[
            # Of the session, whichever commission it was at.
            (f"{SESSION_ROWS_PREFIX}s-c", NOW - 90, "context", {"used": 200_000, "window": 258_400}),
            (f"{SESSION_ROWS_PREFIX}s-c", NOW - 40, "context", {"used": 12_797, "window": 258_400}),
            (f"{SESSION_ROWS_PREFIX}s-e", NOW - 30, "context", {"used": 99, "window": 258_400}),
            # Begun anew: what was so before is not so any more, and nothing is known yet.
            (f"{SESSION_ROWS_PREFIX}s-e", NOW - 10, "context", {"used": 0, "window": 0}),
            (f"{SESSION_ROWS_PREFIX}s-c", NOW - 20, "session_changed", {"what": ["read"]}),
        ],
    )
    # Nor is it searched for requests it never tells of, each time the numbers are read.
    monkeypatch.setattr(usage_board, "_recent", lambda *_: pytest.fail("looked for requests"))
    found = await _board(ledger).meter("s-c")
    assert found["context"] == {"used": 12_797, "window": 258_400, "compact_at": None, "cached": None, "fresh": None}
    assert (found["reports"], found["speed"], found["allowance"]) == ("context", None, None)
    assert (await _board(ledger).meter("s-e"))["context"] is None
    # What it is made of is not known, and it made no request that is known of.
    assert await _board(ledger).context_parts("s-c") == {"parts": None, "estimated": False}
    week = await _board(ledger).overview()
    assert week["kinds"] == [] and week["total"]["requests"] == 0 and (await _board(ledger).requests())["requests"] == []


async def test_what_is_left_of_the_account_a_session_works_with_is_told_with_it(ledger):
    await _put(
        ledger, sessions=[
            {"id": "s-work", "runtime": "codex", "account": "acc_1"}, {"id": "s-own", "runtime": "codex"},
            {"id": "s-new", "wanted_runtime": "codex"}, {"id": "s-other", "runtime": "claude-code", "account": "acc_1"},
        ],
    )
    quota = {"read_at": NOW - 60, "pools": [{"id": "p", "label": None, "state": "available", "meters": []}]}
    work, own = ({"id": each, "name": name, "quota": quota} for each, name in (("acc_1", "work"), ("own", "")))
    board = _board(ledger, left={("codex", "acc_1"): work, ("codex", "own"): own})
    told = {each: (await board.meter(each))["allowance"] for each in ("s-work", "s-own", "s-new", "s-other")}
    assert told["s-work"] == {"commission": None, "own": work, "daily": None}
    # One begun before accounts were kept works with the user's own sign-in; one that never ran may get any.
    assert told["s-own"]["own"] == own and told["s-new"] is None and told["s-other"] is None


async def test_a_kind_that_has_said_nothing_yet_has_no_numbers_at_all(ledger):
    await _put(
        ledger, sessions=[{"id": "s-c", "runtime": "codex"}],
        commissions=[{"id": "c1", "session_id": "s-c", "runtime": "codex", "status": "working"}],
    )
    found = await _board(ledger).meter("s-c")
    assert found == {"kind": "codex", "reports": "context", "context": None, "speed": None, "allowance": None, "helpers": []}
    assert await _board(ledger).context_parts("s-c") == {"parts": None, "estimated": False}
    assert await _board(ledger).meter("nobody") is None
    assert await _board(ledger).context_parts("nobody") is None


async def test_a_builtin_session_that_never_ran_shows_nothing_rather_than_nought(ledger):
    await _put(ledger, sessions=[{"id": "s-a"}])
    found = await _board(ledger).meter("s-a")
    assert (found["context"], found["speed"], found["allowance"]) == (None, None, None)


def test_the_free_quota_of_today_says_how_far_the_day_is_and_which_part_runs_out_first():
    quota = {
        "limited": True, "used": 30, "limit": 300, "input_tokens": 400, "input_token_limit": 1000,
        "output_tokens": 10, "output_token_limit": 0, "exceeded": False,
    }
    found = daily_allowance(quota, NOW)
    assert found["parts"] == [{"of": "requests", "used": 30, "limit": 300}, {"of": "read", "used": 400, "limit": 1000}]
    assert found["tightest"] == "read" and found["exceeded"] is False
    # Half past three in the afternoon, of twenty-four hours.
    assert found["elapsed"] == round(15.5 / 24, 4) and found["resets_at"] == _at(25, 0)
    assert daily_allowance({"limited": False}, NOW) is None and daily_allowance(None, NOW) is None


async def test_it_is_read_beside_the_ledger_and_can_write_nothing(ledger):
    on: list[str] = []

    def write(conn: sqlite3.Connection) -> None:
        on.append(threading.current_thread().name)
        conn.execute("DELETE FROM events")

    with pytest.raises(sqlite3.OperationalError):
        await ledger.read(write)
    assert on and not on[0].startswith("nekopower-ledger") and on[0] != threading.main_thread().name


async def test_no_more_than_two_read_beside_the_ledger_at_a_time(ledger):
    lock, at_it, most = threading.Lock(), 0, 0
    go_on = threading.Event()

    def look(_conn: sqlite3.Connection) -> None:
        nonlocal at_it, most
        with lock:
            at_it += 1
            most = max(most, at_it)
        go_on.wait(5)
        with lock:
            at_it -= 1

    reading = [asyncio.create_task(ledger.read(look)) for _ in range(6)]
    while at_it < 2:
        await asyncio.sleep(0.01)
    # Those under way are given up on: nobody takes their places before the threads are done.
    for task in reading[:2]:
        task.cancel()
    await asyncio.sleep(0.05)
    go_on.set()
    told = await asyncio.gather(*reading, return_exceptions=True)
    assert [isinstance(each, asyncio.CancelledError) for each in told] == [True, True, False, False, False, False]
    assert most == 2


async def test_a_request_is_on_record_with_how_long_it_took_and_which_model_answered(hosts, tmp_path):
    llm = ScriptedLLM([[say("Look."), call("glob", {"pattern": "*.md"}), usage(100), finish("tool_calls")], _report("ready", "tidied")])
    host = _host(hosts, tmp_path, llm, Installation(), default=RUNTIME_BUILTIN)
    done = await _over(host, await _dispatch(host, "tidy the notes"))
    board = UsageBoard(host)
    [request] = (await board.requests(1))["requests"]
    assert request["commission"] == {"id": done.id, "title": done.title} and request["model"]
    assert request["read"] + request["written"] == 110 and request["part"] == "work"
    row = next(event for event in await host.ledger.events(done.id) if event.type == "usage")
    assert isinstance(row.payload["duration_ms"], int) and isinstance(row.payload["first_output_ms"], int)
    found = await board.meter(done.session_id)
    assert found["allowance"]["commission"]["used"] == 110 and found["context"]["used"] > 0
    parts = await board.context_parts(done.session_id)
    assert parts["estimated"] is True and parts["parts"]["rules"] is None and parts["parts"]["messages"] > 0


async def test_what_is_used_for_no_commission_is_on_record_with_its_session(tmp_path):
    host = make_host(tmp_path, None)
    try:
        talk = await host.ledger.create_session(lanlan_name="Lan", kind="dialogue", project=None, runtime="builtin", status="running")
        idle = await host.ledger.create_session(lanlan_name="Lan", kind="single", project=None, runtime="builtin", status="closed")
        await host.task_agents.record_dialogue_usage(
            talk.id, free=False, input_tokens=100, output_tokens=20, cache_write=5000, model="m", request_started_at=1.0,
            duration_ms=1500, first_output_ms=300,
        )
        await host.task_agents._record_service_usage(
            idle.id, {"type": "usage", "session_id": idle.id, "input": 7, "output": 3, "summary": True, "duration_ms": 2000}
        )
        await _written(host)
        board = UsageBoard(host)
        summed_up, said = (await board.requests(1))["requests"]
        assert (said["session"]["id"], said["read"], said["written"], said["model"], said["part"]) == (talk.id, 5100, 20, "m", "work")
        assert (said["seconds"], said["first_output_ms"]) == (1.5, 300)
        assert (summed_up["session"]["id"], summed_up["seconds"], summed_up["part"]) == (idle.id, 2.0, "summary")
        assert said["commission"] is summed_up["commission"] is None
        found = await board.overview(1)
        assert found["total"]["tokens"] == 5120 + 10 and found["peak"]["commission"] is None
        # Counted once more nowhere: the sessions' own counts are what they were.
        assert (await host.ledger.get_session(talk.id)).tokens == 5120
        assert (await host.ledger.get_session(idle.id)).tokens == 10
    finally:
        await host.shutdown()


async def test_nobody_waits_for_what_is_only_put_down_to_be_shown(tmp_path, monkeypatch):
    counted: list[tuple[int, int]] = []

    async def count(_key: str, read: int, written: int) -> bool:
        counted.append((read, written))
        return True

    host = make_host(tmp_path, None, task_agent_token_meter=count)
    try:
        talk = await host.ledger.create_session(lanlan_name="Lan", kind="dialogue", project=None, runtime="builtin", status="running")
        idle = await host.ledger.create_session(lanlan_name="Lan", kind="single", project=None, runtime="builtin", status="closed")
        free, write = asyncio.Event(), host.ledger.append_event

        async def held_up(*args: Any, **more: Any) -> Any:
            await free.wait()
            return await write(*args, **more)

        monkeypatch.setattr(host.ledger, "append_event", held_up)
        # The ledger takes no row: her reply goes on, and what was used is counted.
        async with asyncio.timeout(5):
            assert await host.task_agents.record_dialogue_usage(talk.id, free=True, input_tokens=100, output_tokens=20, model="m")
            await host.task_agents._record_service_usage(
                idle.id, {"type": "usage", "session_id": idle.id, "input": 7, "output": 3, "summary": True}, free=True
            )
        assert counted == [(100, 20), (7, 3)] and (await UsageBoard(host).requests(1))["requests"] == []
        free.set()
        await _written(host)
        assert [item["written"] for item in (await UsageBoard(host).requests(1))["requests"]] == [3, 20]
    finally:
        await host.shutdown()


async def test_a_picture_handed_over_is_on_the_record_of_the_commission_and_comes_with_the_report_that_ends_it(hosts, tmp_path):
    from PIL import Image

    async def draws() -> None:
        [found] = await host.ledger.run(lambda conn: conn.execute("SELECT workdir FROM commissions").fetchall())
        await asyncio.to_thread(Image.new("RGB", (4, 4)).save, Path(found["workdir"]) / "pic.png", "PNG")

    llm = ScriptedLLM([
        [call("glob", {"pattern": "*.md"}), draws, finish("tool_calls")],
        [call("report", {"status": "ready", "summary": "drawn", "artifacts": ["pic.png"]}), finish("tool_calls")],
    ])
    host = _host(hosts, tmp_path, llm, Installation(), default=RUNTIME_BUILTIN)
    done = await _over(host, await _dispatch(host, "draw me a picture"))
    assert done.status == "done"
    # What the overview reads (``board/made.ts``): there as soon as the commission is over.
    [made] = (await host.commission_artifacts(done.id))["items"]
    assert (made["name"], made["mime"], made["exists"]) == ("pic.png", "image/png", True) and made["artifact_id"]
    # The journal says when, and not what: as new as this is what was handed over.
    page = await host.journal.page(done.session_id, before=None, limit=80)
    [report] = [entry for entry in page["entries"] if entry["type"] == "report"]
    assert report["status"] == "done" and report["cursor"] > 0
