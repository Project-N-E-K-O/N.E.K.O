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

"""Ad-hoc staff-opened member 24h idle release and failed-briefing shell cleanup."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

import config.nekopower_settings as settings
from nekopower.host.families import _idle_seconds
from nekopower.host.ledger import Ledger, MessageLimits, session_idle_lifetime
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, more, say
from tests.unit.nekopower.host_fakes import let_go, wait_status
from tests.unit.nekopower.test_host_tree_work import _by_role, _shop


HOUR = 3600.0
DAY = 86400.0


class Clock:
    def __init__(self, now: float | None = None) -> None:
        self.now = time.time() if now is None else now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
async def hosts() -> Any:
    made: list[Any] = []
    yield made
    for host in made:
        await host.shutdown()


@pytest.fixture(autouse=True)
def _quick(monkeypatch: Any) -> None:
    monkeypatch.setattr("config.nekopower_settings.WAKE_COALESCE_SECONDS", 0.0)
    monkeypatch.setattr("config.nekopower_settings.WAKE_MIN_DELAY_SECONDS", 0.05)
    monkeypatch.setattr("config.nekopower_settings.WAKE_HELD_RETRY_SECONDS", 0.05)
    monkeypatch.setattr("config.nekopower_settings.SESSION_MESSAGE_TARGET_INTERVAL_SECONDS", 0.0)


def _report(summary: str, status: str = "ready", call_id: str = "call-report") -> list[Any]:
    return [call("report", {"status": status, "summary": summary}, call_id), finish("tool_calls")]


async def _make_project_host(
    hosts: list[Any], tmp_path: Path, pick: Any, clock: Clock
) -> tuple[Any, Path]:
    host, _trees, workdir = await _shop(hosts, tmp_path, pick)
    host.ledger._clock = clock
    host.task_agents.families._clock = clock
    return host, workdir


async def test_staff_open_marks_member_adhoc_and_shelves_after_24h_freeing_slot(hosts, tmp_path, monkeypatch):
    """A member opened via staff open gets adhoc=1, shelves at 24h idle, and frees its PROJECT_MEMBERS_MAX slot."""
    assert settings.SESSION_ADHOC_MEMBER_LIFETIME_HOURS == 24
    monkeypatch.setattr(settings, "PROJECT_MEMBERS_MAX", 2)
    clock = Clock()
    open_args = {"description": "finds the fonts", "brief": "Find which fonts are used. PART-FONTS", "preset": "scout"}
    # Project has no leader configured, so the first commission opens a standing "general" member directly.
    worker = ScriptedLLM(
        [
            [more("open", open_args), finish("tool_calls")],
            [say("Waiting for the scout."), finish()],
            _report("header fixed with fonts"),
        ]
    )
    scout = ScriptedLLM([_report("Inter and Lora")])
    host, _workdir = await _make_project_host(
        hosts, tmp_path, _by_role(ScriptedLLM([]), {"PART-FONTS": scout, "header": worker}), clock
    )

    receipt = await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")
    done = await wait_status(host, receipt.commission_id, "done")
    await let_go(host)

    members = await host.ledger.members("Lan", "Shop site")
    standing_member = next(item for item in members if item.preset == "general")
    adhoc_member = next(item for item in members if item.preset == "scout")
    assert standing_member.adhoc == 0
    assert adhoc_member.adhoc == 1
    assert session_idle_lifetime(adhoc_member) == 24 * HOUR
    assert session_idle_lifetime(standing_member) == 7 * DAY
    assert session_idle_lifetime(adhoc_member, float("inf")) == float("inf")

    # Right after finishing (at 23h idle): still alive, holding one of the 2 project slots.
    clock.now = adhoc_member.last_active_at + 23 * HOUR
    assert await host.ledger.session_alive(adhoc_member) is True
    assert await host.ledger.shelved(adhoc_member) == ""
    rows_before, total_before = await host.ledger.library(lanlan_name="Lan", project="Shop site")
    assert total_before == 0 and rows_before == []
    assert _idle_seconds(adhoc_member, await host.ledger.agent_of(adhoc_member.id), clock.now) == pytest.approx(23 * HOUR)

    # At 24h idle: ad-hoc member is shelved as idle across ledger, library, resume, board, and orchestrator;
    # standing (non-adhoc) member remains active until 7 days.
    clock.now = adhoc_member.last_active_at + 24 * HOUR
    assert await host.ledger.session_alive(adhoc_member) is False
    assert await host.ledger.shelved(adhoc_member) == "idle"
    assert await host.ledger.session_alive(standing_member) is True
    assert await host.ledger.shelved(standing_member) == ""

    rows_after, total_after = await host.ledger.library(lanlan_name="Lan", project="Shop site")
    assert total_after == 1 and rows_after[0].session.id == adhoc_member.id
    assert rows_after[0].shelved == "idle"
    assert rows_after[0].since == pytest.approx(adhoc_member.last_active_at + 24 * HOUR)

    resume = await host.ledger.resume(adhoc_member.id)
    assert resume is not None and resume["shelved"] == "idle"

    adhoc_agent = await host.ledger.agent_of(adhoc_member.id)
    assert adhoc_agent is not None
    assert _idle_seconds(adhoc_member, adhoc_agent, clock.now) == float("inf")
    # In-hand infinite lifetime prevents shelving while work is under way (board.py contract).
    assert adhoc_agent.shelved(adhoc_member, clock.now, float("inf")) == ""

    # Slot is now free despite PROJECT_MEMBERS_MAX == 2: user/host can open another member.
    opened = await host.open_member("Lan", "Shop site", preset="worker", title="Footer", duty="Fixes footer")
    assert opened["session_id"]
    assert done.status == "done"


async def test_staff_open_briefing_failure_and_cancellation_cleanup_shell_immediately(hosts, tmp_path, monkeypatch):
    """When briefing or settle_model fails during staff open, the empty shell is removed and does not take a slot."""
    monkeypatch.setattr(settings, "PROJECT_MEMBERS_MAX", 2)
    clock = Clock()
    open_args = {"description": "finds the fonts", "brief": "Find fonts. PART-FONTS", "preset": "scout"}
    # Project has no leader configured, so the first commission opens a standing "general" member directly.
    worker = ScriptedLLM(
        [
            [more("open", open_args), finish("tool_calls")],
            [more("open", open_args, "call-open-2"), finish("tool_calls")],
            [say("Waiting for the scout."), finish()],
            _report("header fixed after retry"),
        ]
    )
    scout = ScriptedLLM([_report("Inter and Lora")])
    host, _workdir = await _make_project_host(
        hosts, tmp_path, _by_role(ScriptedLLM([]), {"PART-FONTS": scout, "header": worker}), clock
    )

    original_send = host.task_agents._cb_session_send
    attempts = 0

    async def fail_first_brief(session_id: str, payload: dict[str, Any], action: Any = None) -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("rate limit reached")
        return await original_send(session_id, payload, action)

    monkeypatch.setattr(host.task_agents, "_cb_session_send", fail_first_brief)

    receipt = await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")
    done = await wait_status(host, receipt.commission_id, "done")
    await let_go(host)

    # First attempt failed and cleaned up its empty shell, so retry succeeded within PROJECT_MEMBERS_MAX == 2!
    assert attempts == 2 and done.result_summary == "header fixed after retry"
    members = await host.ledger.members("Lan", "Shop site")
    assert sorted(item.preset for item in members) == ["general", "scout"]
    # Exactly one member_opened event (for the successful retry only) and zero orphan agent rows.
    opened_events = [e.payload for e in await host.ledger.events(receipt.commission_id) if e.type == "member_opened"]
    assert len(opened_events) == 1
    assert opened_events[0]["session"] == next(item.id for item in members if item.preset == "scout")
    agents_count = await host.ledger.run(lambda conn: conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0])
    sessions_count = await host.ledger.run(
        lambda conn: conn.execute("SELECT COUNT(*) FROM sessions WHERE kind IN ('project', 'line')").fetchone()[0]
    )
    assert agents_count == sessions_count

    # Cancellation during settle_model also discards the unbriefed ad-hoc shell immediately.
    worker_session = next(item for item in members if item.preset == "general")
    live_comm, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="another task",
        dispatch_text="another task",
        user_text="another task",
        source="dispatch",
        route="task_agent",
        session_id=worker_session.id,
        project="Shop site",
    )
    await host.ledger.transition(live_comm.id, "working", reason="test")
    from nekopower.host.task_agents.types import _Session

    host.task_agents._sessions[live_comm.id] = _Session(
        commission_id=live_comm.id, session_id=worker_session.id
    )
    monkeypatch.setattr(settings, "PROJECT_MEMBERS_MAX", 5)

    async def cancel_settle(_target: Any) -> None:
        raise asyncio.CancelledError()

    monkeypatch.setattr(host.task_agents, "settle_model", cancel_settle)
    before_ids = {item.id for item in await host.ledger.members("Lan", "Shop site")}
    with pytest.raises(asyncio.CancelledError):
        await host.task_agents._staff_open(live_comm, worker_session, open_args, False)
    after_ids = {item.id for item in await host.ledger.members("Lan", "Shop site")}
    assert after_ids == before_ids
    assert [e for e in await host.ledger.events(live_comm.id) if e.type == "member_opened"] == []

    # Fallback: if an in-flight handover selected the new shell (on_its_way_to is True),
    # cleanup preserves the shell, records member_opened, and reports STAFF_OPENED_NOT_BRIEFED.
    async def noop_settle(_target: Any) -> None:
        return None

    async def fail_send(_sid: str, _payload: dict[str, Any], _action: Any = None) -> dict[str, Any]:
        raise RuntimeError("briefing rejected")

    monkeypatch.setattr(host.task_agents, "settle_model", noop_settle)
    monkeypatch.setattr(host.task_agents, "_session_action", lambda _tool, cb: cb)
    monkeypatch.setattr(host.task_agents, "_cb_session_send", fail_send)
    monkeypatch.setattr(host.task_agents, "on_its_way_to", lambda _sid: True)
    before_fallback = {item.id for item in await host.ledger.members("Lan", "Shop site")}
    with pytest.raises(RuntimeError, match="briefing rejected.*It is a member of your project now and has no work"):
        await host.task_agents._staff_open(live_comm, worker_session, open_args, False)
    after_fallback = {item.id for item in await host.ledger.members("Lan", "Shop site")}
    assert len(after_fallback - before_fallback) == 1
    kept_id = next(iter(after_fallback - before_fallback))
    fallback_events = [e.payload for e in await host.ledger.events(live_comm.id) if e.type == "member_opened"]
    assert len(fallback_events) == 1 and fallback_events[0]["session"] == kept_id

    # settle_model failure when the shell cannot be discarded also records member_opened and re-raises.
    async def fail_settle(_target: Any) -> None:
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(host.task_agents, "settle_model", fail_settle)
    before_settle_kept = {item.id for item in await host.ledger.members("Lan", "Shop site")}
    with pytest.raises(RuntimeError, match="model unavailable"):
        await host.task_agents._staff_open(live_comm, worker_session, open_args, False)
    after_settle_kept = {item.id for item in await host.ledger.members("Lan", "Shop site")}
    settle_kept_id = next(iter(after_settle_kept - before_settle_kept))
    events_after_settle = [e.payload for e in await host.ledger.events(live_comm.id) if e.type == "member_opened"]
    assert [e["session"] for e in events_after_settle] == [kept_id, settle_kept_id]

    # send cancellation after a message row was committed preserves the shell, records member_opened, and re-raises.
    async def send_then_cancel(_sid: str, payload: dict[str, Any], _action: Any = None) -> dict[str, Any]:
        target_id = payload["to"]
        await host.ledger.run(
            lambda c: c.execute(
                "INSERT INTO messages (from_session, to_session, kind, body, body_hash, status, created_at) "
                "VALUES (?, ?, 'note', 'brief', 'hb', 'pending', 1.0)",
                (worker_session.id, target_id),
            )
            and None
        )
        raise asyncio.CancelledError()

    monkeypatch.setattr(host.task_agents, "settle_model", noop_settle)
    monkeypatch.setattr(host.task_agents, "on_its_way_to", lambda _sid: False)
    monkeypatch.setattr(host.task_agents, "_cb_session_send", send_then_cancel)
    before_cancel_kept = {item.id for item in await host.ledger.members("Lan", "Shop site")}
    with pytest.raises(asyncio.CancelledError):
        await host.task_agents._staff_open(live_comm, worker_session, open_args, False)
    after_cancel_kept = {item.id for item in await host.ledger.members("Lan", "Shop site")}
    cancel_kept_id = next(iter(after_cancel_kept - before_cancel_kept))
    events_after_cancel = [e.payload for e in await host.ledger.events(live_comm.id) if e.type == "member_opened"]
    assert [e["session"] for e in events_after_cancel] == [kept_id, settle_kept_id, cancel_kept_id]
    host.task_agents._sessions.pop(live_comm.id, None)


async def test_discard_unbriefed_session_guards_non_adhoc_and_referenced_sessions(tmp_path):
    """Ledger.discard_unbriefed_session only removes unreferenced ad-hoc line sessions."""
    ledger = Ledger(tmp_path / "ledger.db")
    try:
        # Regular (non-adhoc) member is refused.
        regular = await ledger.create_session(
            name="Regular member", lanlan_name="Lan", kind="line", project="Shop", workdir=str(tmp_path)
        )
        assert await ledger.discard_unbriefed_session(regular.id) is False
        assert await ledger.get_session(regular.id) is not None

        # Non-line session (even if adhoc=1 passed) is refused.
        single = await ledger.create_session(
            name="Single", lanlan_name="Lan", kind="single", workdir=str(tmp_path), adhoc=1
        )
        assert await ledger.discard_unbriefed_session(single.id) is False
        assert await ledger.get_session(single.id) is not None

        # Fresh unreferenced ad-hoc member is removed along with its agents row.
        empty_adhoc = await ledger.create_session(
            name="Empty adhoc", lanlan_name="Lan", kind="line", project="Shop", workdir=str(tmp_path), adhoc=1
        )
        assert empty_adhoc.adhoc == 1 and empty_adhoc.agent_id is not None
        assert await ledger.discard_unbriefed_session(empty_adhoc.id) is True
        assert await ledger.get_session(empty_adhoc.id) is None
        assert await ledger.agent_of(empty_adhoc.id) is None
        assert (
            await ledger.run(lambda c: c.execute("SELECT 1 FROM agents WHERE id = ?", (empty_adhoc.agent_id,)).fetchone())
            is None
        )
        # Sending to a just-discarded session with require_target=True is refused inside the same transaction.
        msg, refusal, _wait = await ledger.message_add(
            from_session=regular.id,
            from_commission=None,
            to_session=empty_adhoc.id,
            body="too late",
            depth=1,
            notify_when_done=False,
            notice_after=3600.0,
            limits=MessageLimits(target_interval=0.0, per_hour=10, queue_max=5, dedup_seconds=60.0),
            require_target=True,
        )
        assert msg is None and refusal == "unknown"

        # Ad-hoc member with a commission attached is NOT removed.
        with_commission = await ledger.create_session(
            name="Briefed adhoc", lanlan_name="Lan", kind="line", project="Shop", workdir=str(tmp_path), adhoc=1
        )
        await ledger.create(
            lanlan_name="Lan",
            title="work",
            dispatch_text="do work",
            user_text="",
            source="session",
            route="task_agent",
            session_id=with_commission.id,
        )
        assert await ledger.discard_unbriefed_session(with_commission.id) is False
        assert await ledger.get_session(with_commission.id) is not None

        # A question the main dialogue asked it (counted, then given back) sent it nothing: removed.
        asked = await ledger.create_session(
            name="Asked adhoc", lanlan_name="Lan", kind="line", project="Shop", workdir=str(tmp_path), adhoc=1
        )
        message_id, _refusal, _wait = await ledger.main_ask_record_and_check(
            to_session=asked.id, question="?", max_per_hour=40
        )
        await ledger.void_main_ask(message_id, "failed")
        assert await ledger.discard_unbriefed_session(asked.id) is True
        assert await ledger.get_session(asked.id) is None

        # Ad-hoc member with a pending message attached is NOT removed.
        with_message = await ledger.create_session(
            name="Messaged adhoc", lanlan_name="Lan", kind="line", project="Shop", workdir=str(tmp_path), adhoc=1
        )
        await ledger.run(
            lambda c: c.execute(
                "INSERT INTO messages (from_session, to_session, kind, body, body_hash, status, created_at) "
                "VALUES (?, ?, 'note', 'hi', 'h1', 'pending', 1.0)",
                (regular.id, with_message.id),
            )
            and None
        )
        assert await ledger.discard_unbriefed_session(with_message.id) is False
        assert await ledger.get_session(with_message.id) is not None

        # Ad-hoc member with a wake_request attached is NOT removed.
        with_wake = await ledger.create_session(
            name="Waking adhoc", lanlan_name="Lan", kind="line", project="Shop", workdir=str(tmp_path), adhoc=1
        )
        await ledger.run(
            lambda c: c.execute(
                "INSERT INTO wake_requests (session_id, reason, note, status, due_at, created_at) "
                "VALUES (?, 'message', '', 'pending', 100.0, 1.0)",
                (with_wake.id,),
            )
            and None
        )
        assert await ledger.discard_unbriefed_session(with_wake.id) is False
        assert await ledger.get_session(with_wake.id) is not None
    finally:
        await ledger.close()


async def test_recalling_adhoc_member_promotes_to_standing_lifetime(hosts, tmp_path):
    """Recalling an ad-hoc member keeps its session within 7d, opens a fresh one after 7d, and clears adhoc."""
    clock = Clock()
    host, workdir = await _make_project_host(hosts, tmp_path, ScriptedLLM([]), clock)

    # Case 1: Ad-hoc member shelved after 25h idle (< 7d) -> recalled in place, keeps transcript, adhoc cleared to 0.
    recent_adhoc = await host.ledger.create_session(
        name="Temp scout",
        lanlan_name="Lan",
        kind="line",
        project="Shop site",
        workdir=str(workdir),
        preset="scout",
        adhoc=1,
    )
    clock.now += 25 * HOUR
    assert await host.ledger.shelved(recent_adhoc) == "idle"

    recalled_same = await host.recall(recent_adhoc.id)
    assert recalled_same["session_id"] == recent_adhoc.id
    promoted = await host.ledger.get_session(recent_adhoc.id)
    assert promoted is not None and promoted.adhoc == 0
    clock.now += 48 * HOUR
    assert await host.ledger.session_alive(promoted) is True

    # Case 2: Ad-hoc member shelved after 8 days (>= 7d) -> recalled into a new session; both old and new have adhoc=0.
    old_adhoc = await host.ledger.create_session(
        name="Old temp scout",
        lanlan_name="Lan",
        kind="line",
        project="Shop site",
        workdir=str(workdir),
        preset="scout",
        adhoc=1,
    )
    clock.now += 8 * DAY
    assert await host.ledger.shelved(old_adhoc) == "idle"

    recalled_new = await host.recall(old_adhoc.id)
    assert recalled_new["session_id"] != old_adhoc.id
    new_session = await host.ledger.get_session(recalled_new["session_id"])
    past_session = await host.ledger.get_session(old_adhoc.id)
    assert new_session is not None and new_session.adhoc == 0
    assert past_session is not None and past_session.adhoc == 0
    clock.now += 48 * HOUR
    assert await host.ledger.session_alive(new_session) is True

    # Case 3: Ad-hoc member dismissed after 2h -> recalled in place -> adhoc cleared to 0 and survives 48h idle.
    early_adhoc = await host.ledger.create_session(
        name="Temp helper",
        lanlan_name="Lan",
        kind="line",
        project="Shop site",
        workdir=str(workdir),
        preset="scout",
        adhoc=1,
    )
    clock.now += 2 * HOUR
    await host.ledger.dismiss_agent(early_adhoc.id)
    recalled_dismissed = await host.recall(early_adhoc.id)
    assert recalled_dismissed["session_id"] == early_adhoc.id
    promoted_dismissed = await host.ledger.get_session(early_adhoc.id)
    assert promoted_dismissed is not None and promoted_dismissed.adhoc == 0
    clock.now += 48 * HOUR
    assert await host.ledger.session_alive(promoted_dismissed) is True


async def test_messaging_and_asking_expired_adhoc_member_reports_adhoc_hours(hosts, tmp_path, monkeypatch):
    """Messaging or asking an expired ad-hoc member reports the effective ad-hoc hour lifetime accurately."""
    clock = Clock()
    host, workdir = await _make_project_host(hosts, tmp_path, ScriptedLLM([]), clock)
    caller_sess = await host.ledger.create_session(
        name="Caller", lanlan_name="Lan", kind="line", project="Shop site", workdir=str(workdir), preset="worker"
    )
    caller_comm, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="caller work",
        dispatch_text="do work",
        user_text="do work",
        source="dispatch",
        route="task_agent",
        session_id=caller_sess.id,
        project="Shop site",
    )
    await host.ledger.transition(caller_comm.id, "working", reason="started")
    from nekopower.host.task_agents.types import _Session

    host.task_agents._sessions[caller_comm.id] = _Session(commission_id=caller_comm.id, session_id=caller_sess.id)
    host.task_agents._held_by[caller_sess.id] = caller_comm.id

    adhoc_target = await host.ledger.create_session(
        name="Old temp scout",
        lanlan_name="Lan",
        kind="line",
        project="Shop site",
        workdir=str(workdir),
        preset="scout",
        adhoc=1,
    )
    clock.now += 25 * HOUR
    assert await host.ledger.session_alive(adhoc_target) is False

    with pytest.raises(RuntimeError, match="24 hours"):
        await host.task_agents._cb_session_send(caller_sess.id, {"to": adhoc_target.id, "message": "hello"})
    with pytest.raises(RuntimeError, match="24 hours"):
        await host.task_agents._cb_session_ask(caller_sess.id, {"session": adhoc_target.id, "question": "status?"})

    # When SESSION_ADHOC_MEMBER_LIFETIME_HOURS exceeds SESSION_SINGLE_LIFETIME_DAYS * 24,
    # refusal wording uses the clamped effective hours from session_idle_lifetime.
    monkeypatch.setattr(settings, "SESSION_SINGLE_LIFETIME_DAYS", 1)
    monkeypatch.setattr(settings, "SESSION_ADHOC_MEMBER_LIFETIME_HOURS", 72)
    with pytest.raises(RuntimeError, match="24 hours"):
        await host.task_agents._cb_session_send(caller_sess.id, {"to": adhoc_target.id, "message": "hello"})
    with pytest.raises(RuntimeError, match="24 hours"):
        await host.task_agents._cb_session_ask(caller_sess.id, {"session": adhoc_target.id, "question": "status?"})

    host.task_agents._sessions.pop(caller_comm.id, None)
    host.task_agents._held_by.pop(caller_sess.id, None)


async def test_ledger_v20_upgrade_adds_sessions_adhoc_column_in_place(tmp_path):
    """Opening an existing v20 DB lacking sessions.adhoc adds it via _add_columns with default 0."""
    db_path = tmp_path / "v20-sessions-legacy.db"
    first = Ledger(db_path)
    existing = await first.create_session(
        name="Standing member", lanlan_name="Lan", kind="line", project="Shop", workdir=str(tmp_path)
    )
    await first.close()

    conn = sqlite3.connect(db_path)
    try:
        cols = [row[1] for row in conn.execute("PRAGMA table_info(sessions)").fetchall() if row[1] != "adhoc"]
        col_list = ", ".join(cols)
        conn.execute(f"CREATE TABLE sessions_old AS SELECT {col_list} FROM sessions")
        conn.execute("DROP TABLE sessions")
        conn.execute("ALTER TABLE sessions_old RENAME TO sessions")
        conn.execute("PRAGMA user_version = 20")
        conn.commit()
    finally:
        conn.close()

    reopened = Ledger(db_path)
    try:
        kept = await reopened.get_session(existing.id)
        assert kept is not None and kept.adhoc == 0
        version = await reopened.run(lambda c: c.execute("PRAGMA user_version").fetchone()[0])
        assert version == 22
        created = await reopened.create_session(
            name="Fresh adhoc", lanlan_name="Lan", kind="line", project="Shop", workdir=str(tmp_path), adhoc=1
        )
        assert created.adhoc == 1
    finally:
        await reopened.close()
