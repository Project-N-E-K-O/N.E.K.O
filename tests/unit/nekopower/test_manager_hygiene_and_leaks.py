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

"""Unit tests for TaskAgentManager leak cleanup, budget hook wiring, fence symmetry, table pruning, and ask cap persistence."""

from __future__ import annotations

import asyncio
import dataclasses
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import config.nekopower_settings as settings
from nekopower.host.governance_schema import LIMIT_REGISTRY
from nekopower.host.ledger import Ledger
from nekopower.host.service import NekoPowerHost
from nekopower.host.task_agents.types import _Session
from nekopower.runtime.protocol import ModelConfig
from nekopower.runtime.session import TaskAgentSession
from tests.support.loop_waits import WaitBudget
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    let_go,
    make_host,
    scripted_runtime,
    wait_status,
)
from tests.unit.nekopower.test_side_ask_and_goal_guards import _CapturingFakeModel


def _host_with(tmp_path: Path, pick: Any) -> NekoPowerHost:
    """Build a test host whose runtime uses ``pick`` (a callable or a ScriptedLLM)."""
    picker = pick if callable(pick) else (lambda _spec: pick)
    return make_host(
        tmp_path,
        runtime_factory=scripted_runtime(picker),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )


@pytest.fixture
async def hosts() -> Any:
    made: list[NekoPowerHost] = []
    yield made
    for host in made:
        await host.shutdown()


def _report(summary: str, call_id: str = "call-report") -> list[Any]:
    return [call("report", {"status": "ready", "summary": summary}, call_id), finish("tool_calls")]


async def test_side_ask_uses_host_dir_and_cleans_up_when_close_is_cancelled(hosts, tmp_path, monkeypatch):
    """side_ask stores temp forks under HostPaths.side_ask_temp_dir() and deletes them even on CancelledError."""
    worker = ScriptedLLM([_report("done")])
    host = _host_with(tmp_path, worker)
    hosts.append(host)

    receipt = await host.dispatch("initial task", lanlan_name="Lan", lang="en")
    done = await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    assert done.session_id

    # 1. Normal side_ask creates its temp dir under host-owned sideask/ and removes it cleanly.
    seen_dirs: list[Path] = []
    real_open = TaskAgentSession.open

    async def spy_open(spec: Any, callbacks: Any, emit: Any, model: Any = None) -> Any:
        seen_dirs.append(Path(spec.session_dir))
        return await real_open(spec, callbacks, emit, model=model)

    monkeypatch.setattr(TaskAgentSession, "open", spy_open)
    res = await host.task_agents.side_ask(
        done.session_id, "what happened?", model_override=_CapturingFakeModel("side answer")
    )
    assert res["answer"] == "side answer"
    assert len(seen_dirs) == 1
    assert seen_dirs[0].parent == host.paths.side_ask_temp_dir()
    assert not seen_dirs[0].exists()
    assert host.task_agents._side_ask_dirs == set()

    # 2. If session_obj.close() raises CancelledError during teardown, temp_dir is still removed.
    created_cancel_dirs: list[Path] = []

    async def cancelling_close_open(spec: Any, callbacks: Any, emit: Any, model: Any = None) -> Any:
        session_obj = await real_open(spec, callbacks, emit, model=model)
        created_cancel_dirs.append(Path(spec.session_dir))

        orig_close = session_obj.close

        async def cancel_on_close() -> None:
            try:
                await orig_close()
            finally:
                raise asyncio.CancelledError()

        monkeypatch.setattr(session_obj, "close", cancel_on_close)
        return session_obj

    monkeypatch.setattr(TaskAgentSession, "open", cancelling_close_open)
    with pytest.raises(asyncio.CancelledError):
        await host.task_agents.side_ask(
            done.session_id, "second question?", model_override=_CapturingFakeModel("second answer")
        )
    assert len(created_cancel_dirs) == 1
    assert not created_cancel_dirs[0].exists()
    assert host.task_agents._side_ask_dirs == set()

    # 3. Cancelling side_ask while _make_side_ask_dir is still running in its worker thread
    # waits for directory creation to finish before rmtree, leaving no orphan directory on disk.
    import threading
    import nekopower.host.task_agents.manager as mgr_mod

    started_evt = threading.Event()
    release_evt = threading.Event()
    orig_to_thread = mgr_mod.asyncio.to_thread

    async def blocking_mkdir_to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
        if getattr(fn, "__name__", "") == "_make_side_ask_dir":
            def _delayed() -> None:
                started_evt.set()
                release_evt.wait(timeout=5.0)
                fn(*args, **kwargs)

            return await orig_to_thread(_delayed)
        return await orig_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(mgr_mod.asyncio, "to_thread", blocking_mkdir_to_thread)
    ask_task = asyncio.create_task(
        host.task_agents.side_ask(
            done.session_id, "third question?", model_override=_CapturingFakeModel("third answer")
        )
    )
    await asyncio.to_thread(started_evt.wait, 5.0)
    assert started_evt.is_set()
    try:
        ask_task.cancel()
        await asyncio.sleep(0.05)
        assert not ask_task.done()
    finally:
        release_evt.set()
    with pytest.raises(asyncio.CancelledError):
        await ask_task
    side_root = host.paths.side_ask_temp_dir()
    assert not side_root.exists() or list(side_root.iterdir()) == []
    assert host.task_agents._side_ask_dirs == set()


async def test_reconcile_orphan_dirs_runs_lazily_and_protects_live_and_work_dirs(hosts, tmp_path):
    """Orphan dir cleanup never runs at startup, sweeps crash leftovers, and preserves live/recorded/work dirs."""
    host = _host_with(tmp_path, ScriptedLLM([]))
    hosts.append(host)

    # Startup invariant: constructor must not touch disk or schedule orphan sweep.
    assert host._orphan_dirs_looked_at is None

    # Create valid ledger session + legacy commission row.
    recorded_sess = await host.ledger.create_session(
        name="Recorded", lanlan_name="Lan", kind="single", project="_daily", workdir=str(tmp_path)
    )
    recorded_dir = host.paths.session_dir(recorded_sess.id, "_daily")
    recorded_dir.mkdir(parents=True, exist_ok=True)
    (recorded_dir / "transcript.jsonl").write_text("{}\n", encoding="utf-8")

    legacy_comm, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="legacy",
        dispatch_text="legacy",
        user_text="legacy",
        source="dispatch",
        route="task_agent",
        project="_daily",
    )
    legacy_dir = host.paths.session_dir(legacy_comm.id, "_daily")
    legacy_dir.mkdir(parents=True, exist_ok=True)

    # Create crash-leftover sideask dir + live tracked sideask dir.
    side_root = host.paths.side_ask_temp_dir()
    stale_side = side_root / "neko-sideask-stale123"
    stale_side.mkdir(parents=True, exist_ok=True)
    (stale_side / "transcript.jsonl").write_text("{}\n", encoding="utf-8")
    live_side = side_root / "neko-sideask-live456"
    live_side.mkdir(parents=True, exist_ok=True)
    import os

    host.task_agents._side_ask_dirs.add(os.path.normcase(os.path.normpath(str(live_side))))

    # Create unrecorded orphan fork dir, in-flight registering fork dir, and unrecorded dir with user files in work/.
    orphan_fork = host.paths.session_dir("orphan-fork-001", "_daily")
    orphan_fork.mkdir(parents=True, exist_ok=True)
    (orphan_fork / "transcript.jsonl").write_text("{}\n", encoding="utf-8")

    inflight_fork = host.paths.session_dir("inflight-fork-002", "_daily")
    inflight_fork.mkdir(parents=True, exist_ok=True)
    host.task_agents._registering_forks.add("inflight-fork-002")

    with_user_work = host.paths.session_dir("unrecorded-with-work-003", "_daily")
    (with_user_work / "work").mkdir(parents=True, exist_ok=True)
    (with_user_work / "work" / "notes.txt").write_text("keep me", encoding="utf-8")

    report = await host.task_agents.reconcile_orphan_dirs()
    assert str(stale_side) in report["side_ask_removed"]
    assert str(orphan_fork) in report["fork_removed"]
    assert not stale_side.exists()
    assert not orphan_fork.exists()
    assert live_side.exists()
    assert recorded_dir.exists()
    assert legacy_dir.exists()
    assert inflight_fork.exists()
    assert with_user_work.exists() and (with_user_work / "work" / "notes.txt").exists()

    # Cleanup test guards and verify _first_use schedules the background sweep once.
    host.task_agents._side_ask_dirs.clear()
    host.task_agents._registering_forks.clear()

    # Race check (Codex P1): a fork created during disk scan that finishes registering and
    # leaves _registering_forks while known_session_dir_refs runs must still be protected by live_mid.
    race_fork_id = "race-fork-mid"
    race_fork_dir = host.paths.session_dir(race_fork_id, "_daily")
    orig_known = host.ledger.known_session_dir_refs
    orig_to_thread = asyncio.to_thread

    async def racing_to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
        if getattr(fn, "__name__", "") == "_scan_candidates":
            race_fork_dir.mkdir(parents=True, exist_ok=True)
            (race_fork_dir / "transcript.jsonl").write_text("{}\n", encoding="utf-8")
            host.task_agents._registering_forks.add(race_fork_id)
        return await orig_to_thread(fn, *args, **kwargs)

    async def racing_known() -> tuple[set[str], set[str]]:
        # Snapshot ledger BEFORE registration commits, then clear _registering_forks
        # before reconcile_orphan_dirs resumes to capture live_after.
        res = await orig_known()
        host.task_agents._registering_forks.discard(race_fork_id)
        return res

    host.ledger.known_session_dir_refs = racing_known  # type: ignore[method-assign]
    try:
        import nekopower.host.task_agents.manager as mgr_mod

        orig_mgr_to_thread = mgr_mod.asyncio.to_thread
        mgr_mod.asyncio.to_thread = racing_to_thread  # type: ignore[assignment]
        try:
            race_report = await host.task_agents.reconcile_orphan_dirs()
        finally:
            mgr_mod.asyncio.to_thread = orig_mgr_to_thread  # type: ignore[assignment]
    finally:
        host.ledger.known_session_dir_refs = orig_known  # type: ignore[method-assign]
    assert str(race_fork_dir) not in race_report["fork_removed"]
    assert race_fork_dir.exists()

    host._first_use()
    assert host._orphan_dirs_looked_at is not None
    await host._orphan_dirs_looked_at


async def test_governance_budget_change_immediately_starts_queued_commissions(hosts, tmp_path, monkeypatch):
    """GovernanceStore on_budget_changed wakes channels AND refreshes TaskAgentManager concurrency limit."""
    monkeypatch.setattr(settings, "TASK_AGENT_MAX_CONCURRENT", 1)
    monkeypatch.setitem(
        LIMIT_REGISTRY,
        "task_agent_max_concurrent",
        dataclasses.replace(LIMIT_REGISTRY["task_agent_max_concurrent"], default=1.0, min_value=1.0),
    )
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    second_started = asyncio.Event()

    async def hold_first() -> None:
        first_started.set()
        await release_first.wait()

    async def mark_second() -> None:
        second_started.set()

    call_no = 0

    def _pick(_spec: Any) -> ScriptedLLM:
        nonlocal call_no
        call_no += 1
        if call_no == 1:
            return ScriptedLLM([[hold_first, *_report("first done")]])
        return ScriptedLLM([[mark_second, *_report("second done")]])

    host = _host_with(tmp_path, _pick)
    hosts.append(host)
    # Remove fixed test max_concurrent override so governance limit applies.
    host.task_agents._max_concurrent = None

    kicked_channels: list[str] = []

    async def fake_kick_channels() -> int:
        kicked_channels.append("kicked")
        raise RuntimeError("transient channel wake error")

    monkeypatch.setattr(host.channel_adapter, "kick_pending_channels", fake_kick_channels)

    r1 = await host.dispatch("FIRST-TASK hold slot 1", lanlan_name="Lan", lang="en")
    await asyncio.wait_for(first_started.wait(), timeout=5.0)
    r2 = await host.dispatch("SECOND-TASK queued", lanlan_name="Lan", lang="en")
    # Wait until r2 is visibly queued because limit is 1.
    budget = WaitBudget(5.0)
    while r2.commission_id not in host.task_agents.queued and not budget.spent():
        await asyncio.sleep(0.02)
    assert r2.commission_id in host.task_agents.queued
    assert not second_started.is_set()

    # Grant a temporary concurrency bonus via governance -> triggers on_budget_changed immediately,
    # even though channel_adapter.kick_pending_channels raised an exception (fault isolation).
    await host.governance.apply_limit_bonus(
        limit_key="task_agent_max_concurrent",
        scope_key="global",
        delta=1,
        duration_hours=1.0,
        reason="temporary burst",
    )
    await asyncio.wait_for(second_started.wait(), timeout=5.0)
    assert kicked_channels == ["kicked"]
    assert host.task_agents.limit == 2

    release_first.set()
    await wait_status(host, r1.commission_id, "done")
    await wait_status(host, r2.commission_id, "done")
    await let_go(host)


async def test_requeueing_and_answering_closed_clean_up_on_cancellation_and_release_error(hosts, tmp_path, monkeypatch):
    """_requeueing and _answering_closed never leak IDs on pre-start cancellation or _release failure."""
    host = _host_with(tmp_path, ScriptedLLM([]))
    hosts.append(host)
    mgr = host.task_agents

    # 1. _requeueing: cancelling the spawned queueing task before _requeue starts still discards cid.
    sess = await host.ledger.create_session(name="S", lanlan_name="Lan", kind="single", workdir=str(tmp_path))
    comm, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="t1",
        dispatch_text="t1",
        user_text="t1",
        source="dispatch",
        route="task_agent",
        session_id=sess.id,
    )
    mgr._session_of[comm.id] = sess.id
    # Occupy the session slot so _take_up_again chooses the _requeue path.
    mgr._sessions[comm.id] = _Session(commission_id=comm.id, session_id=sess.id)

    spawned_tasks: list[asyncio.Task[Any]] = []
    real_spawn = mgr._spawn

    def cancel_immediately_spawn(coro: Any) -> asyncio.Task[Any]:
        task = real_spawn(coro)
        spawned_tasks.append(task)
        task.cancel()
        return task

    monkeypatch.setattr(mgr, "_spawn", cancel_immediately_spawn)
    with pytest.raises(asyncio.CancelledError):
        await mgr._take_up_again(comm.id, "follow up")
    assert len(spawned_tasks) == 1
    await asyncio.gather(*spawned_tasks, return_exceptions=True)
    assert comm.id not in mgr._requeueing
    mgr._sessions.pop(comm.id, None)

    # 2. _answering_closed: failure inside _release cleans up _answering_closed immediately.
    monkeypatch.setattr(mgr, "_spawn", real_spawn)

    async def boom_release(_cid: str) -> None:
        raise RuntimeError("release failed")

    monkeypatch.setattr(mgr, "_release", boom_release)
    with pytest.raises(RuntimeError, match="release failed"):
        await mgr._release_and_handoff_closed_answer(comm.id, kept="my answer")
    assert comm.id not in mgr._answering_closed

    # 3. _answering_closed: pre-start cancellation of spawned _answer_closed task also discards cid.
    async def noop_release(_cid: str) -> None:
        return None

    monkeypatch.setattr(mgr, "_release", noop_release)
    spawned_tasks.clear()
    monkeypatch.setattr(mgr, "_spawn", cancel_immediately_spawn)
    assert await mgr._release_and_handoff_closed_answer(comm.id, kept="my answer") is True
    assert len(spawned_tasks) == 1
    await asyncio.gather(*spawned_tasks, return_exceptions=True)
    assert comm.id not in mgr._answering_closed

    # 4. _answering_closed: once an old handoff releases its claim, its queued done_callback
    # must NOT clear a newer claim acquired by a subsequent _answer_closed call.
    monkeypatch.setattr(mgr, "_spawn", real_spawn)
    reclaimed = asyncio.Event()

    async def fake_answer_closed_with_reclaim(
        cid: str,
        _text: str,
        *,
        claimed: bool = False,
        release_claim: Any = None,
        **_kw: Any,
    ) -> bool:
        assert claimed and release_claim is not None
        # Release old claim, then immediately simulate a newer caller re-claiming cid
        # BEFORE the old task's done_callback runs on the event loop.
        release_claim()
        assert cid not in mgr._answering_closed
        mgr._answering_closed.add(cid)
        reclaimed.set()
        return False

    monkeypatch.setattr(mgr, "_answer_closed", fake_answer_closed_with_reclaim)
    assert await mgr._release_and_handoff_closed_answer(comm.id, kept="old answer") is True
    await asyncio.wait_for(reclaimed.wait(), timeout=5.0)
    await asyncio.sleep(0)  # allow old handoff's done_callback to fire
    assert comm.id in mgr._answering_closed
    mgr._answering_closed.discard(comm.id)

    # 5. _answering_closed overlapping handoff: if an earlier _answer_closed still holds
    # _answering_closed while a freshly opened session accepts held_answer and closes,
    # _release_and_handoff_closed_answer must STILL hand off the accepted answer and keep
    # _answering_closed active after the earlier claim releases.
    earlier_release = mgr._claim_answering_closed(comm.id)
    assert comm.id in mgr._answering_closed and mgr._answering_closed_refs.get(comm.id) == 1

    handoff_started = asyncio.Event()
    handoff_gate = asyncio.Event()
    handed_texts: list[str] = []

    async def fake_overlapping_answer_closed(
        cid: str,
        text: str,
        *,
        claimed: bool = False,
        release_claim: Any = None,
        **_kw: Any,
    ) -> bool:
        assert claimed and release_claim is not None
        handed_texts.append(text)
        handoff_started.set()
        try:
            await handoff_gate.wait()
        finally:
            release_claim()
        return True

    monkeypatch.setattr(mgr, "_answer_closed", fake_overlapping_answer_closed)
    assert await mgr._release_and_handoff_closed_answer(comm.id, kept="accepted second answer") is True
    await asyncio.wait_for(handoff_started.wait(), timeout=5.0)
    assert handed_texts == ["accepted second answer"]
    assert mgr._answering_closed_refs.get(comm.id) == 2

    # Earlier _answer_closed unwinds: fence MUST stay active for the overlapping handoff.
    earlier_release()
    assert comm.id in mgr._answering_closed
    assert mgr._answering_closed_refs.get(comm.id) == 1

    # Overlapping handoff finishes: both _answering_closed and _answering_closed_refs clear cleanly.
    handoff_gate.set()
    await let_go(host)
    assert comm.id not in mgr._answering_closed
    assert comm.id not in mgr._answering_closed_refs


async def test_memory_tables_prune_on_terminal_settle_and_keep_owed_usage_locks(hosts, tmp_path, monkeypatch):
    """Terminal commissions prune _session_of and idle per-session tables while preserving owed-usage locks."""
    host = _host_with(tmp_path, ScriptedLLM([_report("all done")]))
    hosts.append(host)
    mgr = host.task_agents

    receipt = await host.dispatch("run once", lanlan_name="Lan", lang="en")
    done = await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    sid = done.session_id
    assert sid is not None

    # Terminal commission pruned from _session_of; idle session tables pruned too.
    assert done.id not in mgr._session_of
    assert sid not in mgr._usage_locks
    assert sid not in mgr._context_written
    assert sid not in mgr._idle_schedule_gen
    assert sid not in mgr._session_taint_gen

    # Bump taint gen and prune when idle with no in-flight persistence.
    mgr._bump_session_taint_gen(sid)
    assert sid in mgr._session_taint_gen
    mgr._prune_idle_session_state(sid)
    assert sid not in mgr._session_taint_gen

    # When usage write fails and remains in _usage_owed, lock and context_written stay preserved until settled.
    orig_add_usage = host.ledger.add_usage

    async def fail_add_usage(**_kw: Any) -> None:
        raise RuntimeError("db busy")

    monkeypatch.setattr(host.ledger, "add_usage", fail_add_usage)
    await mgr._note_usage(sid, done.id, {"input": 10, "output": 5, "context_tokens": 1234})
    assert (sid, done.id) in mgr._usage_owed
    assert sid in mgr._usage_locks

    # Once owed usage succeeds, idle pruning drops both lock and context_written cleanly.
    monkeypatch.setattr(host.ledger, "add_usage", orig_add_usage)
    await mgr._write_owed_usage(sid)
    await let_go(host)
    assert (sid, done.id) not in mgr._usage_owed
    assert sid not in mgr._usage_locks
    assert sid not in mgr._context_written

    # _tree_probes evicts expired entries; _landing_locks removes entries after exit.
    monkeypatch.setattr(settings, "TREE_PROBE_SECONDS", 10.0)
    mgr._tree_probes["stale-dir"] = (time.monotonic() - 100.0, True)

    async def fake_probe(_home: str) -> Any:
        return SimpleNamespace(usable=True)

    monkeypatch.setattr(mgr.worktrees, "probe", fake_probe)
    await mgr.tree_possible("Shop", str(tmp_path))
    assert "stale-dir" not in mgr._tree_probes
    assert len(mgr._tree_probes) == 1

    # _landing_locks ref-counted pruning.
    from nekopower.host.worktrees import MergeResult

    async def fake_merge_back(_handle: Any, *_args: Any) -> Any:
        return MergeResult("landed", detail="ok")

    monkeypatch.setattr(mgr.worktrees, "merge_back", fake_merge_back)
    fake_tree_row = SimpleNamespace(id="t1", session_id="", project="Shop", project_dir=str(tmp_path))
    res = await mgr._merge_back(fake_tree_row, SimpleNamespace(kind="copy"), landing=None)
    assert res is not None and res.status == "landed"
    assert mgr._landing_locks == {}
    assert mgr._landing_lock_refs == {}


async def test_ask_max_requests_persists_across_restart_and_v20_inplace_upgrade(hosts, tmp_path):
    """ask_max_requests persists on commissions, survives manager restart, and upgrades v20 ledgers in place."""
    # 1. Verify v20 in-place upgrade adds ask_max_requests without bumping schema version.
    db_path = tmp_path / "legacy_v20.db"
    ledger_init = Ledger(db_path)
    await ledger_init.open()
    await ledger_init.close()

    with sqlite3.connect(db_path) as conn:
        cols = [row[1] for row in conn.execute("PRAGMA table_info(commissions)").fetchall()]
        assert "ask_max_requests" in cols
        keep_cols = [c for c in cols if c != "ask_max_requests"]
        col_list = ", ".join(keep_cols)
        conn.execute(f"CREATE TABLE commissions_old AS SELECT {col_list} FROM commissions")
        conn.execute("DROP TABLE commissions")
        conn.execute("ALTER TABLE commissions_old RENAME TO commissions")
        conn.execute(
            "INSERT INTO commissions (id, lanlan_name, title, dispatch_text, user_text, source, route, status, "
            "status_reason, created_at, updated_at, host_instance, requests, tokens_in, tokens_out, "
            "tokens_cache_read, tokens_cache_write, usage_refused, origin_trust_tier) "
            "VALUES ('old-ask', 'Lan', 't', 'q', '', 'ask', 'task_agent', 'failed', '', 1.0, 1.0, 'h', "
            "0, 0, 0, 0, 0, 0, 'T0')"
        )
        conn.commit()

    upgraded = Ledger(db_path)
    try:
        old_row = await upgraded.get("old-ask")
        assert old_row is not None and old_row.ask_max_requests is None

        # Invalid ask_max_requests values are rejected; column is immutable via update().
        with pytest.raises(ValueError, match="positive integer"):
            await upgraded.create(
                lanlan_name="Lan", title="bad", dispatch_text="q", source="ask", route="task_agent", ask_max_requests=0
            )
        with pytest.raises(ValueError, match="positive integer"):
            await upgraded.create(
                lanlan_name="Lan", title="bad", dispatch_text="q", source="ask", route="task_agent", ask_max_requests=True
            )
        persisted, _ = await upgraded.create(
            lanlan_name="Lan", title="good", dispatch_text="q", source="ask", route="task_agent", ask_max_requests=9
        )
        assert persisted.ask_max_requests == 9
        with pytest.raises(ValueError):
            await upgraded.update(persisted.id, ask_max_requests=12)
    finally:
        await upgraded.close()

    # 2. End-to-end: _cb_session_ask persists governed session_ask_max_requests onto the ledger row,
    # and both opening & spec enforce it even after restart (_ask_dialogue_fork_max_requests empty).
    host = _host_with(tmp_path / "host", ScriptedLLM([]))
    hosts.append(host)
    expected_cap = int(settings.SESSION_ASK_MAX_REQUESTS) + 5
    await host.governance.apply_limit_bonus(
        limit_key="session_ask_max_requests",
        scope_key="global",
        delta=5,
        duration_hours=1.0,
        reason="larger ask budget",
    )
    parent_sess = await host.ledger.create_session(
        name="Parent", lanlan_name="Lan", kind="single", runtime="builtin", workdir=str(tmp_path)
    )
    parent_comm, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="parent",
        dispatch_text="parent",
        user_text="parent",
        source="dispatch",
        route="task_agent",
        status="working",
        session_id=parent_sess.id,
    )
    target_sess = await host.ledger.create_session(
        name="Target", lanlan_name="Lan", kind="single", runtime="builtin", workdir=str(tmp_path)
    )
    await host.ledger.create(
        lanlan_name="Lan",
        title="target work",
        dispatch_text="target work",
        user_text="target work",
        source="dispatch",
        route="task_agent",
        status="working",
        session_id=target_sess.id,
    )
    fork_sess = await host.ledger.create_session(
        name="Target/fork",
        lanlan_name="Lan",
        kind="fork",
        runtime="builtin",
        forked_from=target_sess.id,
        workdir=str(tmp_path),
    )
    host.task_agents._held_by[parent_sess.id] = parent_comm.id
    host.task_agents._sessions[parent_comm.id] = _Session(commission_id=parent_comm.id, session_id=parent_sess.id)
    submitted: list[Any] = []

    async def fake_fork(*_args: Any, **_kwargs: Any) -> Any:
        return fork_sess

    async def fake_submit(child: Any, **_kwargs: Any) -> bool:
        submitted.append(child)
        return True

    host.task_agents.fork_session = fake_fork  # type: ignore[method-assign]
    host.task_agents.submit = fake_submit  # type: ignore[method-assign]
    ask_res = await host.task_agents._cb_session_ask(
        parent_sess.id, {"session": target_sess.id, "question": "what did you see?"}
    )
    assert ask_res["message"]
    assert len(submitted) == 1
    ask_comm = await host.ledger.get(submitted[0].id)
    assert ask_comm is not None and ask_comm.ask_max_requests == expected_cap
    host.task_agents._sessions.pop(parent_comm.id, None)
    host.task_agents._held_by.pop(parent_sess.id, None)

    # Simulate fresh process after restart: in-memory table is completely empty.
    host.task_agents._ask_dialogue_fork_max_requests.clear()

    opening_text = await host.task_agents._opening_of_question(ask_comm)
    assert str(expected_cap) in opening_text

    spec = await host.task_agents._spec(
        ask_comm,
        fork_sess,
        ModelConfig(model="fake-model"),
        workdir=str(tmp_path),
        session_dir=str(tmp_path),
        gateway=None,
    )
    assert spec.limits.max_turns == expected_cap
