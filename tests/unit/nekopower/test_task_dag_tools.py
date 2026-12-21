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

"""Persistent Task DAG on-demand tools (more_tools group ``tasks``), boundaries, board, and team wiring."""

from __future__ import annotations

import asyncio
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from config import nekopower_settings as settings
from config.prompts import prompts_nekopower as texts
from config.prompts.prompts_nekopower_tools import ON_DEMAND_GROUPS
from nekopower.host.board import doing_of
from nekopower.runtime.host import HostCallbacks, NoHost
from nekopower.runtime.protocol import RuntimeLimits
from nekopower.runtime.tools.base import SessionInbox, SpillStore, ToolContext, ToolError
from nekopower.runtime.tools.goal import GoalState
from nekopower.runtime.tools.jobs import JobRegistry
from nekopower.runtime.tools.tasks import TASKS_FILENAME, TaskDagStore, TaskStoreCorruptError, build_task_tools
from nekopower.runtime.tools.todo import TodoState
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, make_spec, more, open_session, say
from tests.unit.nekopower.test_host_tree_work import (  # noqa: F401 - fixtures used by name
    _by_role,
    _dispatch,
    _one_after_the_other,
    _report,
    _shop,
    hosts,
    wait_status,
)
from utils.tokenize import count_tokens

pytestmark = pytest.mark.unit


def _offered(llm: ScriptedLLM) -> dict[str, dict[str, Any]]:
    return {tool["function"]["name"]: tool["function"] for tool in llm.overrides[0]["tools"]}


def _tool_ends(events: Any) -> dict[str, dict[str, Any]]:
    return {end["tool_call_id"]: end for end in events.of("tool_end")}


def _dummy_commission(title: str = "Refactor auth") -> Any:
    return SimpleNamespace(title=title)


# ---------------------------------------------------------------------------
# Core TaskDagStore semantics
# ---------------------------------------------------------------------------


def test_task_create_monotonic_ids_and_persistence_across_reload(tmp_path: Path) -> None:
    path = tmp_path / TASKS_FILENAME
    store = TaskDagStore(path)
    store.load()

    t1 = store.create(subject="Design schema", description="Define JSON structure")
    t2 = store.create(subject="Write tests", active_form="Writing tests")
    assert (t1.id, t2.id) == ("1", "2")
    assert path.is_file()

    deleted, unblocked = store.update(task_id="2", status="deleted")
    assert deleted.status == "deleted" and unblocked == []

    # Deleted IDs must never be reused.
    t3 = store.create(subject="Implement tools")
    assert t3.id == "3"

    # Reload into a brand-new store instance preserves highest_id and tasks.
    reloaded = TaskDagStore(path)
    reloaded.load()
    snap = reloaded.snapshot()
    assert snap.highest_id == 3
    assert sorted(snap.tasks) == ["1", "3"]
    t4 = reloaded.create(subject="Verify snapshots")
    assert t4.id == "4"


def test_bidirectional_blocks_and_blocked_by_sync(tmp_path: Path) -> None:
    store = TaskDagStore(tmp_path / TASKS_FILENAME)
    t1 = store.create(subject="Step 1")
    t2 = store.create(subject="Step 2", blocked_by=[t1.id])
    t3 = store.create(subject="Step 0", blocks=[t1.id])
    assert (t2.id, t3.id) == ("2", "3")

    snap = store.snapshot()
    assert snap.tasks["3"].blocks == ["1"]
    assert snap.tasks["1"].blocked_by == ["3"]
    assert snap.tasks["1"].blocks == ["2"]
    assert snap.tasks["2"].blocked_by == ["1"]

    # Adding and removing edges keeps both sides symmetric.
    store.update(task_id="3", add_blocks=["2"])
    snap = store.snapshot()
    assert snap.tasks["3"].blocks == ["1", "2"]
    assert snap.tasks["2"].blocked_by == ["1", "3"]

    store.update(task_id="2", remove_blocked_by=["3"])
    snap = store.snapshot()
    assert snap.tasks["3"].blocks == ["1"]
    assert snap.tasks["2"].blocked_by == ["1"]

    # Unknown reference raises ToolError and leaves state untouched.
    before = json.loads((tmp_path / TASKS_FILENAME).read_text(encoding="utf-8"))
    with pytest.raises(ToolError, match="#99 does not exist"):
        store.update(task_id="1", add_blocks=["99"])
    assert json.loads((tmp_path / TASKS_FILENAME).read_text(encoding="utf-8")) == before


def test_cycle_detection_rejects_direct_and_transitive_cycles(tmp_path: Path) -> None:
    path = tmp_path / TASKS_FILENAME
    store = TaskDagStore(path)
    t1 = store.create(subject="A")
    t2 = store.create(subject="B", blocked_by=[t1.id])
    t3 = store.create(subject="C", blocked_by=[t2.id])
    before = path.read_text(encoding="utf-8")

    # Self-dependency.
    with pytest.raises(ToolError, match="cycle"):
        store.update(task_id=t1.id, add_blocked_by=[t1.id])
    assert path.read_text(encoding="utf-8") == before

    # Direct 2-cycle on update.
    with pytest.raises(ToolError, match="cycle"):
        store.update(task_id=t1.id, add_blocked_by=[t2.id])
    assert path.read_text(encoding="utf-8") == before

    # Transitive 3-cycle: 1 -> 2 -> 3 -> 1.
    with pytest.raises(ToolError, match="cycle"):
        store.update(task_id=t3.id, add_blocks=[t1.id])
    assert path.read_text(encoding="utf-8") == before

    # Cycle on create (simultaneously blocking and blocked_by same task).
    with pytest.raises(ToolError, match="cycle"):
        store.create(subject="Bad", blocks=[t1.id], blocked_by=[t1.id])
    assert path.read_text(encoding="utf-8") == before

    # Transitive cycle on create: 1 -> 2 -> 3, new task blocked_by 3 and blocks 1.
    with pytest.raises(ToolError, match="cycle"):
        store.create(subject="Loop", blocks=[t1.id], blocked_by=[t3.id])
    assert path.read_text(encoding="utf-8") == before


def test_task_update_partial_fields_metadata_merge_and_delete_cascade(tmp_path: Path) -> None:
    store = TaskDagStore(tmp_path / TASKS_FILENAME)
    t1 = store.create(
        subject="Build API",
        description="Initial spec",
        owner="alice",
        metadata={"priority": "high", "drop_me": True},
    )
    t2 = store.create(subject="Build UI", blocked_by=[t1.id])
    t3 = store.create(subject="Ship release", blocked_by=[t2.id])

    # Partial update modifies only supplied fields and merges metadata (None deletes key).
    updated, _ = store.update(
        task_id=t1.id,
        active_form="Building API",
        metadata={"drop_me": None, "pr": 42},
    )
    assert updated.subject == "Build API"
    assert updated.description == "Initial spec"
    assert updated.owner == "alice"
    assert updated.active_form == "Building API"
    assert updated.metadata == {"priority": "high", "pr": 42}

    # Non-finite metadata float is rejected.
    with pytest.raises(ToolError, match="finite"):
        store.update(task_id=t1.id, metadata={"score": float("nan")})

    # Empty update is rejected.
    with pytest.raises(ToolError, match="at least one field"):
        store.update(task_id=t1.id)

    # Deleting #1 cascades cleanup to #2 and unblocks #2.
    deleted, unblocked = store.update(task_id=t1.id, status="deleted")
    assert deleted.status == "deleted"
    assert unblocked == [t2.id]
    snap = store.snapshot()
    assert t1.id not in snap.tasks
    assert snap.tasks[t2.id].blocked_by == []
    assert snap.tasks[t3.id].blocked_by == [t2.id]


def test_task_complete_auto_unblocks_and_list_get_formatting(tmp_path: Path) -> None:
    store = TaskDagStore(tmp_path / TASKS_FILENAME)
    t1 = store.create(subject="Write core", active_form="Writing core", owner="alice")
    t2 = store.create(subject="Add docs", blocked_by=[t1.id], owner="bob")
    store.update(task_id=t1.id, status="in_progress")

    before_list = store.list_tasks()
    assert "#1 [in_progress] Write core (Writing core) [owner: alice]" in before_list
    assert "#2 [pending] Add docs [owner: bob] [blocked by: #1]" in before_list
    assert store.active_doing() == "Writing core"

    # Completing #1 automatically unblocks #2.
    _, unblocked = store.update(task_id=t1.id, status="completed")
    assert unblocked == [t2.id]

    after_list = store.list_tasks(include_completed=False)
    assert "#1" not in after_list
    assert "#2 [pending] Add docs [owner: bob] [ready]" in after_list
    assert store.list_tasks(owner="alice", status="completed").startswith("#1 [completed]")
    assert store.list_tasks(owner="nobody") == "(no matching tasks)"

    details = store.get_task(t2.id)
    assert "Task #2 [pending]" in details
    assert "Subject: Add docs" in details
    assert "Blocked by: #1" in details
    assert "State: ready (no open blockers)" in details


def test_concurrent_multi_thread_writes_preserve_monotonic_ids_and_valid_json(tmp_path: Path) -> None:
    path = tmp_path / TASKS_FILENAME
    workers = 8
    per_worker = 4
    barrier = threading.Barrier(workers)

    def _run_worker(worker_idx: int) -> list[str]:
        store = TaskDagStore(path, shared=True)
        barrier.wait()
        ids: list[str] = []
        for step in range(per_worker):
            created = store.create(subject=f"w{worker_idx}-s{step}", owner=f"worker-{worker_idx}")
            store.update(task_id=created.id, status="in_progress", actor=f"worker-{worker_idx}")
            store.update(task_id=created.id, status="completed", actor=f"worker-{worker_idx}")
            ids.append(created.id)
        return ids

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_run_worker, range(workers)))

    all_ids = [tid for group in results for tid in group]
    expected_total = workers * per_worker
    assert len(all_ids) == expected_total
    assert sorted(int(tid) for tid in all_ids) == list(range(1, expected_total + 1))

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["highest_id"] == expected_total
    assert len(payload["tasks"]) == expected_total
    assert all(task["status"] == "completed" for task in payload["tasks"])


def test_corrupt_file_recovery_and_symlink_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / TASKS_FILENAME
    path.write_text("{not valid json", encoding="utf-8")

    store = TaskDagStore(path)
    # Startup load recovers gracefully without crashing the session.
    store.load()
    assert store.open_tasks() == []
    # Explicit write still surfaces corruption rather than silently clobbering.
    with pytest.raises(TaskStoreCorruptError):
        store.create(subject="Should fail on corrupt file")

    # Symlink refusal.
    sym_path = tmp_path / "sym_tasks.json"
    sym_store = TaskDagStore(sym_path)
    monkeypatch.setattr(os.path, "islink", lambda p: Path(p) == sym_path)
    with pytest.raises(ToolError, match="symbolic link"):
        sym_store.create(subject="No symlinks")


def test_open_summary_respects_token_budget_cap(tmp_path: Path) -> None:
    store = TaskDagStore(tmp_path / TASKS_FILENAME)
    for i in range(40):
        store.create(subject=f"Implement subsystem component number {i} with full verification")
    budget = 120
    lines = store.open_summary(max_tokens=budget)
    assert lines
    assert lines[-1].startswith("... (+") and "more_tools task_list" in lines[-1]
    assert count_tokens("\n".join(lines)) <= budget

    # Tiny budgets where even the full footer cannot fit must still stay within budget.
    for tiny_budget in (1, 5, 12):
        tiny_lines = store.open_summary(max_tokens=tiny_budget)
        assert count_tokens("\n".join(tiny_lines)) <= tiny_budget


async def test_diskless_store_does_not_deadlock_sync_or_through_build_task_tools(tmp_path: Path) -> None:
    # Direct synchronous lifecycle on TaskDagStore(None).
    store = TaskDagStore(None)
    store.load()
    t1 = store.create(subject="Step A", active_form="Doing A")
    t2 = store.create(subject="Step B", blocked_by=[t1.id])
    assert (t1.id, t2.id) == ("1", "2")
    assert "#1 [pending] Step A [ready]" in store.list_tasks()
    assert "Subject: Step B" in store.get_task(t2.id)

    updated, unblocked = store.update(task_id=t1.id, status="completed")
    assert updated.status == "completed" and unblocked == [t2.id]
    deleted, _ = store.update(task_id=t2.id, status="deleted")
    assert deleted.status == "deleted"
    store.clear()
    t3 = store.create(subject="Step C")
    assert t3.id == "3"

    # Async tool invocation via build_task_tools when ToolContext has no session_dir
    # (exercises _resolve_store() fallback to TaskDagStore(None) + asyncio.to_thread).
    ctx = ToolContext(
        session_id="diskless",
        workdir=tmp_path,
        spill=SpillStore(tmp_path / "outputs"),
        host=NoHost(),
        limits=RuntimeLimits(),
        supports_images=False,
        platform="linux",
        inbox=SessionInbox(),
        jobs=JobRegistry(lambda _n: None),
        todos=TodoState(),
        goals=GoalState(default_rounds=5, max_rounds=10),
        emit_report=lambda _p: None,
        top_level=True,
        session_dir=None,
    )
    by_name = {tool.name: tool for tool in build_task_tools(ctx)}
    assert ctx.tasks is not None and ctx.tasks.path is None

    async def _call(tool_name: str, args: dict[str, Any]) -> str:
        res = await asyncio.wait_for(by_name[tool_name].execute(f"call-{tool_name}", args), timeout=5.0)
        return res.text

    created_text = await _call("task_create", {"subject": "In-memory item", "active_form": "Running in-memory"})
    assert "#1 [pending] In-memory item" in created_text
    updated_text = await _call("task_update", {"task_id": "1", "status": "in_progress"})
    assert "#1 [in_progress] In-memory item" in updated_text
    listed_text = await _call("task_list", {})
    assert "#1 [in_progress] In-memory item" in listed_text
    got_text = await _call("task_get", {"task_id": "1"})
    assert "Task #1 [in_progress]" in got_text


def test_pending_commission_clear_serialized_before_subsequent_mutation_and_reads(tmp_path: Path) -> None:
    path = tmp_path / TASKS_FILENAME
    store = TaskDagStore(path, shared=False)
    old1 = store.create(subject="Previous commission task 1")
    old2 = store.create(subject="Previous commission task 2", blocked_by=[old1.id])
    assert (old1.id, old2.id) == ("1", "2")

    # 1. Exact race sequence: clear_in_memory() -> create() -> delayed persist_clear(epoch).
    epoch = store.clear_in_memory()
    assert len(json.loads(path.read_text(encoding="utf-8"))["tasks"]) == 2
    new_task = store.create(subject="New commission task")
    assert new_task.id == "3"
    # Delayed persist_clear(epoch) must be an idempotent no-op that preserves #3.
    store.persist_clear(epoch)

    reloaded = TaskDagStore(path, shared=False)
    reloaded.load()
    snap = reloaded.snapshot()
    assert snap.highest_id == 3
    assert list(snap.tasks) == ["3"]
    assert snap.tasks["3"].subject == "New commission task"

    # 2. Failed create linking to a cleared task must reject (not read stale disk state).
    epoch_bad = store.clear_in_memory()
    with pytest.raises(ToolError, match="#3 does not exist"):
        store.create(subject="Should not link to cleared task", blocked_by=["3"])
    store.persist_clear(epoch_bad)
    assert json.loads(path.read_text(encoding="utf-8"))["tasks"] == []

    # 3. Direct reads/updates/load right after clear_in_memory() (before persist_clear) see empty board.
    t4 = store.create(subject="Transient task")
    assert t4.id == "4"
    epoch_read = store.clear_in_memory()
    assert store.list_tasks() == "(no tasks)"
    with pytest.raises(ToolError, match="task #4 not found"):
        store.get_task("4")
    with pytest.raises(ToolError, match="task #4 not found"):
        store.update(task_id="4", status="completed")
    assert store.refresh_if_changed() is False
    store.persist_clear(epoch_read)
    disk_after = json.loads(path.read_text(encoding="utf-8"))
    assert disk_after["tasks"] == [] and disk_after["highest_id"] == 4

    # 4. load() right after clear_in_memory() flushes instead of resurrecting stale disk tasks.
    t5 = store.create(subject="Before reload")
    assert t5.id == "5"
    epoch_load = store.clear_in_memory()
    store.load()
    assert store.open_tasks() == []
    store.persist_clear(epoch_load)
    disk_reloaded = json.loads(path.read_text(encoding="utf-8"))
    assert disk_reloaded["tasks"] == [] and disk_reloaded["highest_id"] == 5


# ---------------------------------------------------------------------------
# On-demand more_tools wiring and session lifecycle
# ---------------------------------------------------------------------------


async def test_tasks_mounted_only_in_more_tools_with_zero_top_level_tools(tmp_path: Path) -> None:
    llm = ScriptedLLM([
        [
            call("more_tools", {"group": "tasks"}, "g1", index=0),
            more("task_create", {"subject": "Parse config", "active_form": "Parsing config"}, "c1", index=1),
            more("task_create", {"subject": "Validate config", "blocked_by": ["1"]}, "c2", index=2),
            more("task_update", {"task_id": "1", "status": "completed"}, "u1", index=3),
            more("task_list", {"include_completed": False}, "l1", index=4),
            more("task_get", {"task_id": "2"}, "get1", index=5),
            # Validation runs against task_create's own schema before execution.
            more("task_create", {}, "bad1", index=6),
            finish("tool_calls"),
        ],
        [say("all done"), finish()],
    ])
    spec = make_spec(tmp_path, top_level=True)
    session, events = await open_session(spec, llm, HostCallbacks())
    try:
        session.prompt("plan work")
        await events.wait_ended()
    finally:
        await session.close()

    offered = _offered(llm)
    assert not ({"task_create", "task_update", "task_list", "task_get"} & set(offered))
    assert "- tasks:" in offered["more_tools"]["description"]
    assert ON_DEMAND_GROUPS["tasks"]["line"] in offered["more_tools"]["description"]

    ends = _tool_ends(events)
    assert ends["g1"]["text"].startswith(f"Group tasks. {ON_DEMAND_GROUPS['tasks']['guidance']}")
    for name in ("task_create", "task_update", "task_list", "task_get"):
        assert f"\n{name}: " in ends["g1"]["text"]
    assert not ends["c1"]["is_error"] and "#1 [pending] Parse config" in ends["c1"]["text"]
    assert not ends["c2"]["is_error"] and "[blocked by: #1]" in ends["c2"]["text"]
    assert not ends["u1"]["is_error"] and "Unblocked: #2" in ends["u1"]["text"]
    assert "#2 [pending] Validate config [ready]" in ends["l1"]["text"]
    assert "Task #2 [pending]" in ends["get1"]["text"]
    assert ends["bad1"]["is_error"] and "task_create needs subject" in ends["bad1"]["text"]

    # Persisted on disk in session_dir/tasks.json.
    persisted = json.loads((Path(spec.session_dir) / TASKS_FILENAME).read_text(encoding="utf-8"))
    assert persisted["highest_id"] == 2
    assert [item["status"] for item in persisted["tasks"]] == ["completed", "pending"]


async def test_session_reloads_and_reanchors_open_tasks_across_compaction(tmp_path: Path) -> None:
    spec = make_spec(tmp_path, top_level=True)
    # Seed persistent board on disk as from an earlier run.
    seed = TaskDagStore(Path(spec.session_dir) / TASKS_FILENAME)
    t1 = seed.create(subject="Finished step")
    seed.update(task_id=t1.id, status="completed")
    t2 = seed.create(subject="Active migration", active_form="Migrating DB")
    seed.update(task_id=t2.id, status="in_progress")
    seed.create(subject="Run smoke suite", blocked_by=[t2.id])

    llm = ScriptedLLM([
        [say("continuing"), finish()],
        [say("after compaction"), finish()],
    ])
    session, events = await open_session(spec, llm, HostCallbacks())
    try:
        session.prompt("continue")
        await events.wait_ended()

        # First request injects reloaded open tasks into <runtime_context> (and omits completed #1).
        first_req = json.dumps(llm.requests[0])
        assert "Task board:" in first_req
        assert "#2 [in_progress] Active migration (Migrating DB)" in first_req
        assert "#3 [pending] Run smoke suite [blocked by: #2]" in first_req
        assert "Finished step" not in first_req

        # Compaction reloads disk state and appends notice:tasks (<task-board>) re-anchor.
        await session._after_compaction(tell=True)
        anchored = [
            msg
            for msg in session.harness.message_list
            if getattr(msg, "custom_type", "") == "notice:tasks"
        ]
        assert len(anchored) == 1
        assert texts.TASK_DAG_COMPACTION_HEADER in anchored[0].content
        assert "#2 [in_progress] Active migration" in anchored[0].content
        assert "#3 [pending] Run smoke suite [blocked by: #2]" in anchored[0].content

        # Next turn does not duplicate the exact same open task lines inside <runtime_context>.
        mark = len(events.events)
        session.prompt("next step")
        await events.wait_ended(start=mark)
        second_ctx = [
            m["content"]
            for m in llm.requests[1]
            if isinstance(m.get("content"), str) and "<runtime_context>" in m["content"]
        ]
        assert second_ctx and "Task board:" not in second_ctx[-1]
    finally:
        await session.close()


async def test_idle_reminder_includes_open_dag_tasks_and_resets_on_task_update(tmp_path: Path) -> None:
    spec = make_spec(tmp_path, top_level=True)
    (Path(spec.workdir) / "a.txt").write_text("hello\n", encoding="utf-8")
    holder: dict[str, Any] = {}

    async def _bump_idle_counter() -> None:
        session = holder["session"]
        session._turns_since_task_write = settings.TASK_AGENT_TODO_NUDGE_TURNS
        session._turns_since_task_nudge = settings.TASK_AGENT_TODO_NUDGE_TURNS

    llm = ScriptedLLM([
        [more("task_create", {"subject": "Long refactor"}, "c1"), finish("tool_calls")],
        [_bump_idle_counter, call("read", {"file_path": "a.txt"}, "r1"), finish("tool_calls")],
        [more("task_update", {"task_id": "1", "status": "in_progress"}, "u1"), finish("tool_calls")],
        [call("read", {"file_path": "a.txt"}, "r2"), finish("tool_calls")],
        [say("done"), finish()],
    ])
    session, events = await open_session(spec, llm, HostCallbacks())
    holder["session"] = session
    try:
        session.prompt("work")
        await events.wait_ended()

        # Request 2 (right after read r1) receives TASK_DAG_IDLE_NUDGE once; request 3 updates the task,
        # resetting the counter so request 4 carries only that single prior nudge (no second nudge).
        assert json.dumps(llm.requests[2]).count(texts.TASK_DAG_IDLE_NUDGE) == 1
        assert json.dumps(llm.requests[4]).count(texts.TASK_DAG_IDLE_NUDGE) == 1
        assert session._turns_since_task_write < settings.TASK_AGENT_TODO_NUDGE_TURNS
    finally:
        await session.close()


async def test_idle_reminder_leaves_out_entries_the_host_keeps_for_team_members(tmp_path: Path) -> None:
    from nekopower.runtime.tools.tasks import TEAM_MEMBER_KEY

    spec = make_spec(tmp_path, top_level=True)
    (Path(spec.workdir) / "a.txt").write_text("hello\n", encoding="utf-8")
    holder: dict[str, Any] = {}

    async def _kept_only() -> None:
        # Open, but kept by the host: its status follows the member it is for.
        session = holder["session"]
        await asyncio.to_thread(
            session.tasks.create, subject="repairs the links", owner="links",
            metadata={TEAM_MEMBER_KEY: "c-links"}, status="in_progress",
        )
        session._turns_since_task_write = settings.TASK_AGENT_TODO_NUDGE_TURNS
        session._turns_since_task_nudge = settings.TASK_AGENT_TODO_NUDGE_TURNS

    async def _one_of_its_own() -> None:
        await asyncio.to_thread(holder["session"].tasks.create, subject="check the footer")

    llm = ScriptedLLM([
        [_kept_only, call("read", {"file_path": "a.txt"}, "r1"), finish("tool_calls")],
        [_one_of_its_own, call("read", {"file_path": "a.txt"}, "r2"), finish("tool_calls")],
        [say("done"), finish()],
    ])
    session, events = await open_session(spec, llm, HostCallbacks())
    holder["session"] = session
    try:
        session.prompt("work")
        await events.wait_ended()

        # Nothing to remind of while the only open entry is the host's; once one of its own is open, it is reminded.
        assert texts.TASK_DAG_IDLE_NUDGE not in json.dumps(llm.requests[1])
        assert json.dumps(llm.requests[2]).count(texts.TASK_DAG_IDLE_NUDGE) == 1
    finally:
        await session.close()


async def test_idle_reminder_combines_open_todos_and_dag_tasks(tmp_path: Path) -> None:
    spec = make_spec(tmp_path, top_level=True)
    (Path(spec.workdir) / "b.txt").write_text("hi\n", encoding="utf-8")
    holder: dict[str, Any] = {}

    async def _arm_both() -> None:
        session = holder["session"]
        session.todos.write([{"content": "Verify rollout", "status": "in_progress"}])
        session._turns_since_todo_write = settings.TASK_AGENT_TODO_NUDGE_TURNS
        session._turns_since_todo_nudge = settings.TASK_AGENT_TODO_NUDGE_TURNS
        session._turns_since_task_write = settings.TASK_AGENT_TODO_NUDGE_TURNS
        session._turns_since_task_nudge = settings.TASK_AGENT_TODO_NUDGE_TURNS

    llm = ScriptedLLM([
        [more("task_create", {"subject": "Track migration"}, "c1"), finish("tool_calls")],
        [_arm_both, call("read", {"file_path": "b.txt"}, "r1"), finish("tool_calls")],
        [say("noted"), finish()],
    ])
    session, events = await open_session(spec, llm, HostCallbacks())
    holder["session"] = session
    try:
        session.prompt("work")
        await events.wait_ended()
        assert texts.TODO_AND_TASKS_IDLE_NUDGE in json.dumps(llm.requests[2])
    finally:
        await session.close()


async def test_leave_behind_clears_private_board_but_preserves_shared_board(tmp_path: Path) -> None:
    # Private top-level session: _leave_behind clears tasks while preserving highest_id.
    private_dir = tmp_path / "private"
    private_dir.mkdir()
    private_spec = make_spec(private_dir, top_level=True)
    private_session, _ = await open_session(private_spec, ScriptedLLM([[say("ok"), finish()]]), HostCallbacks())
    try:
        assert private_session.tasks is not None
        private_session.tasks.create(subject="Old commission task")
        private_session._leave_behind()
        await private_session.flush()
        assert private_session.tasks.open_tasks() == []
        disk = json.loads((Path(private_spec.session_dir) / TASKS_FILENAME).read_text(encoding="utf-8"))
        assert disk["tasks"] == [] and disk["highest_id"] == 1
    finally:
        await private_session.close()

    # Shared team worker: _leave_behind must NEVER clear the shared board.
    shared_path = tmp_path / "shared_tasks.json"
    shared_store = TaskDagStore(shared_path, shared=True)
    shared_store.create(subject="Shared team item", owner="alice")

    worker_dir = tmp_path / "worker"
    worker_dir.mkdir()
    worker_spec = make_spec(
        worker_dir,
        top_level=False,
        task_board_path=str(shared_path),
        task_owner="alice",
    )
    worker_session, _ = await open_session(worker_spec, ScriptedLLM([[say("ok"), finish()]]), HostCallbacks())
    try:
        worker_session._leave_behind()
        await worker_session.flush()
        disk = json.loads(shared_path.read_text(encoding="utf-8"))
        assert len(disk["tasks"]) == 1 and disk["tasks"][0]["subject"] == "Shared team item"
    finally:
        await worker_session.close()


async def test_leader_detects_external_worker_mutation_in_runtime_context(tmp_path: Path) -> None:
    spec = make_spec(tmp_path, top_level=True)
    board_path = Path(spec.session_dir) / TASKS_FILENAME

    async def _mutate_as_worker() -> None:
        worker_store = TaskDagStore(board_path, shared=True)
        worker_store.update(task_id="1", status="completed", actor="worker-a")
        worker_store.create(subject="Follow-up discovered by worker", owner="worker-a", actor="worker-a")

    llm = ScriptedLLM([
        [more("task_create", {"subject": "Assigned to worker", "owner": "worker-a"}, "c1"), finish("tool_calls")],
        [_mutate_as_worker, call("read", {"file_path": "note.txt"}, "r1"), finish("tool_calls")],
        [say("saw update"), finish()],
    ])
    (tmp_path / "note.txt").write_text("hi\n", encoding="utf-8")
    session, events = await open_session(spec, llm, HostCallbacks())
    try:
        session.prompt("coordinate")
        await events.wait_ended()
        # Request 2 is built right after the worker mutated tasks.json during request 1's turn.
        latest_ctx = [
            m["content"]
            for m in llm.requests[2]
            if isinstance(m.get("content"), str) and "<runtime_context>" in m["content"]
        ]
        assert latest_ctx and "Follow-up discovered by worker" in latest_ctx[-1]
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# Access & safety boundaries
# ---------------------------------------------------------------------------


async def test_fork_withheld_tools_blocks_task_writes_and_allows_reads(tmp_path: Path) -> None:
    assert "task_create" in settings.TASK_AGENT_FORK_WITHHELD_TOOLS
    assert "task_update" in settings.TASK_AGENT_FORK_WITHHELD_TOOLS
    assert "task_list" not in settings.TASK_AGENT_FORK_WITHHELD_TOOLS
    assert "task_get" not in settings.TASK_AGENT_FORK_WITHHELD_TOOLS

    spec = make_spec(
        tmp_path,
        top_level=True,
        disabled_tools=list(settings.TASK_AGENT_FORK_WITHHELD_TOOLS),
    )
    TaskDagStore(Path(spec.session_dir) / TASKS_FILENAME).create(subject="Existing task")

    llm = ScriptedLLM([
        [
            more("task_list", {}, "l1", index=0),
            more("task_get", {"task_id": "1"}, "g1", index=1),
            more("task_create", {"subject": "Should fail"}, "c1", index=2),
            more("task_update", {"task_id": "1", "status": "completed"}, "u1", index=3),
            finish("tool_calls"),
        ],
        [say("inspected only"), finish()],
    ])
    session, events = await open_session(spec, llm, HostCallbacks())
    try:
        session.prompt("inspect tasks")
        await events.wait_ended()
    finally:
        await session.close()

    more_desc = _offered(llm)["more_tools"]["description"]
    tasks_line = next(line for line in more_desc.split("\n") if line.startswith("- tasks:"))
    assert tasks_line.endswith(" Not for this session: task_create, task_update.")

    ends = _tool_ends(events)
    assert not ends["l1"]["is_error"] and "#1 [pending] Existing task" in ends["l1"]["text"]
    assert not ends["g1"]["is_error"] and "Subject: Existing task" in ends["g1"]["text"]
    assert ends["c1"]["is_error"] and "task_create is not available right now" in ends["c1"]["text"]
    assert ends["u1"]["is_error"] and "task_update is not available right now" in ends["u1"]["text"]


async def test_plan_mode_allows_task_dag_tools_matching_todo_write(tmp_path: Path) -> None:
    async def _approve_plan(_session_id: str, _payload: dict[str, Any]) -> dict[str, Any]:
        return {"approved": True}

    host = HostCallbacks(plan_approval=_approve_plan)
    llm = ScriptedLLM([
        [call("enter_plan_mode", {"reason": "plan refactor"}, "p1"), finish("tool_calls")],
        [
            more("task_create", {"subject": "Plan step 1"}, "c1", index=0),
            more("task_update", {"task_id": "1", "status": "in_progress"}, "u1", index=1),
            more("task_list", {}, "l1", index=2),
            more("task_get", {"task_id": "1"}, "g1", index=3),
            call("todo_write", {"todos": [{"content": "Plan step 1", "status": "in_progress"}]}, "t1", index=4),
            call("write", {"file_path": "outside.txt", "content": "nope"}, "w1", index=5),
            finish("tool_calls"),
        ],
        [say("planned"), finish()],
    ])
    spec = make_spec(tmp_path, top_level=True)
    session, events = await open_session(spec, llm, host)
    try:
        session.prompt("plan this", human=True)
        await events.wait_ended()
    finally:
        await session.close()

    ends = _tool_ends(events)
    assert not ends["p1"]["is_error"]
    assert not ends["c1"]["is_error"]
    assert not ends["u1"]["is_error"]
    assert not ends["l1"]["is_error"]
    assert not ends["g1"]["is_error"]
    assert not ends["t1"]["is_error"]
    assert ends["w1"]["is_error"] and not (Path(spec.workdir) / "outside.txt").exists()


async def test_ordinary_subagent_child_has_no_tasks_group_and_cannot_mutate(tmp_path: Path) -> None:
    llm = ScriptedLLM([
        [more("task_create", {"subject": "Nope"}, "c1"), finish("tool_calls")],
        [say("done"), finish()],
    ])
    spec = make_spec(tmp_path, top_level=False)
    session, events = await open_session(spec, llm, HostCallbacks(session_list=lambda _s, _p: _async_dict({"text": "none"})))
    try:
        session.prompt("work")
        await events.wait_ended()
    finally:
        await session.close()

    more_desc = _offered(llm)["more_tools"]["description"]
    assert "- tasks:" not in more_desc
    ends = _tool_ends(events)
    assert ends["c1"]["is_error"]
    assert not (Path(spec.session_dir) / TASKS_FILENAME).exists()


async def _async_dict(value: dict[str, Any]) -> dict[str, Any]:
    return value


async def test_shared_team_board_worker_owner_scoping_and_readonly_child(tmp_path: Path) -> None:
    board_path = tmp_path / "team_tasks.json"
    leader_store = TaskDagStore(board_path, shared=True)
    leader_store.create(subject="Unassigned task")
    leader_store.create(subject="Bob's task", owner="bob")

    # Writable worker "alice" can inspect all tasks, auto-claim unassigned, update own,
    # create unassigned/own tasks, and is blocked from mutating Bob's task or assigning to Bob.
    alice_llm = ScriptedLLM([
        [
            more("task_list", {}, "l1", index=0),
            more("task_update", {"task_id": "1", "status": "in_progress"}, "claim1", index=1),
            more("task_update", {"task_id": "2", "status": "completed"}, "steal1", index=2),
            more("task_update", {"task_id": "2", "status": "deleted"}, "del_bob", index=3),
            more("task_create", {"subject": "Assign bob", "owner": "bob"}, "assign_bob", index=4),
            more("task_create", {"subject": "Alice subtask", "owner": "alice", "blocked_by": ["2"]}, "own_create", index=5),
            finish("tool_calls"),
        ],
        [say("alice done"), finish()],
    ])
    alice_dir = tmp_path / "alice"
    alice_dir.mkdir()
    alice_spec = make_spec(
        alice_dir,
        top_level=False,
        task_board_path=str(board_path),
        task_owner="alice",
    )
    alice, alice_events = await open_session(alice_spec, alice_llm, HostCallbacks())
    try:
        alice.prompt("work on team board")
        await alice_events.wait_ended()
    finally:
        await alice.close()

    ends = _tool_ends(alice_events)
    assert "#1 [pending] Unassigned task" in ends["l1"]["text"] and "#2 [pending] Bob's task" in ends["l1"]["text"]
    assert not ends["claim1"]["is_error"] and "[owner: alice]" in ends["claim1"]["text"]
    assert ends["steal1"]["is_error"] and 'owned by "bob"' in ends["steal1"]["text"]
    assert ends["del_bob"]["is_error"] and 'owned by "bob"' in ends["del_bob"]["text"]
    assert ends["assign_bob"]["is_error"] and "shared task board restriction" in ends["assign_bob"]["text"]
    assert not ends["own_create"]["is_error"] and "#3 [pending] Alice subtask [owner: alice] [blocked by: #2]" in ends["own_create"]["text"]

    # Read-only team member can inspect shared board but cannot create/update.
    scout_llm = ScriptedLLM([
        [
            more("task_list", {}, "sl1", index=0),
            more("task_create", {"subject": "Scout write"}, "sc1", index=1),
            more("task_update", {"task_id": "1", "status": "completed"}, "su1", index=2),
            finish("tool_calls"),
        ],
        [say("scout done"), finish()],
    ])
    scout_dir = tmp_path / "scout"
    scout_dir.mkdir()
    scout_spec = make_spec(
        scout_dir,
        top_level=False,
        task_board_path=str(board_path),
        task_owner="scout",
        disabled_tools=["task_create", "task_update"],
    )
    scout, scout_events = await open_session(scout_spec, scout_llm, HostCallbacks())
    try:
        scout.prompt("read board")
        await scout_events.wait_ended()
    finally:
        await scout.close()

    scout_ends = _tool_ends(scout_events)
    assert not scout_ends["sl1"]["is_error"] and "#2 [pending] Bob's task" in scout_ends["sl1"]["text"]
    assert scout_ends["sc1"]["is_error"] and "task_create is not available right now" in scout_ends["sc1"]["text"]
    assert scout_ends["su1"]["is_error"] and "task_update is not available right now" in scout_ends["su1"]["text"]


# ---------------------------------------------------------------------------
# todo_write active_form + board.py rendering
# ---------------------------------------------------------------------------


def test_todo_write_active_form_backward_compatible_and_restored() -> None:
    state = TodoState()
    # Without active_form: exact legacy shape preserved.
    state.write([{"content": "Run tests", "status": "in_progress"}])
    assert state.items == [{"content": "Run tests", "status": "in_progress"}]
    assert state.active_doing() == "Run tests"

    # With active_form: preserved and preferred by active_doing.
    state.write([
        {"content": "Write code", "status": "completed", "active_form": "Writing code"},
        {"content": "Run tests", "status": "in_progress", "active_form": "Running unit tests"},
    ])
    assert state.items == [
        {"content": "Write code", "status": "completed", "active_form": "Writing code"},
        {"content": "Run tests", "status": "in_progress", "active_form": "Running unit tests"},
    ]
    assert state.active_doing() == "Running unit tests"

    restored = TodoState()
    restored.restore(state.items)
    assert restored.items == state.items
    assert restored.active_doing() == "Running unit tests"


def test_board_doing_of_prefers_active_form_for_todo_and_task_dag() -> None:
    comm = _dummy_commission("Ship DAG")

    # todo_write prefers active_form over content.
    calls_todo = (
        {"tool_name": "read", "args": json.dumps({"file_path": "a.py"})},
        {
            "tool_name": "todo_write",
            "args": json.dumps({
                "todos": [{"content": "Run tests", "status": "in_progress", "active_form": "Running tests"}]
            }),
        },
    )
    assert doing_of(comm, calls_todo) == "Ship DAG · Running tests · read: a.py"

    # task_update via more_tools surfaces active_form and is treated as _NOT_A_STEP.
    calls_dag = (
        {"tool_name": "more_tools", "args": json.dumps({"tool": "task_update", "arguments": {"task_id": "1", "status": "in_progress", "active_form": "Implementing DAG"}})},
        {"tool_name": "edit", "args": json.dumps({"file_path": "tasks.py"})},
    )
    assert doing_of(comm, calls_dag) == "Ship DAG · Implementing DAG · edit: tasks.py"

    # Newer task_update refining active_form without repeating status is picked up.
    calls_refined = (
        {"tool_name": "more_tools", "args": json.dumps({"tool": "task_update", "arguments": {"task_id": "1", "active_form": "Verifying DAG tests"}})},
        {"tool_name": "more_tools", "args": json.dumps({"tool": "task_update", "arguments": {"task_id": "1", "status": "in_progress"}})},
    )
    assert doing_of(comm, calls_refined) == "Ship DAG · Verifying DAG tests"

    # Completing the task clears its active label instead of showing stale progress.
    calls_completed = (
        {"tool_name": "more_tools", "args": json.dumps({"tool": "task_update", "arguments": {"task_id": "1", "status": "completed"}})},
        {"tool_name": "more_tools", "args": json.dumps({"tool": "task_update", "arguments": {"task_id": "1", "status": "in_progress", "active_form": "Stale work"}})},
    )
    assert doing_of(comm, calls_completed) == "Ship DAG"

    # Truncated JSON on more_tools task_update still extracts active_form via _read_cut.
    truncated = '{"tool": "task_update", "arguments": {"task_id": "1", "status": "in_progress", "active_form": "Building index", "description": "very long'
    assert doing_of(comm, ({"tool_name": "more_tools", "args": truncated},)) == "Ship DAG · Building index"


# ---------------------------------------------------------------------------
# Host start_team integration
# ---------------------------------------------------------------------------


async def test_start_team_wires_shared_task_board_to_writable_and_readonly_members(hosts: Any, tmp_path: Path) -> None:
    parts = [
        {"name": "builder", "description": "builds the module", "brief": "Build module. ROLE-BUILDER"},
        {"name": "reviewer", "preset": "scout", "description": "inspects tasks", "brief": "Inspect tasks. ROLE-SCOUT"},
    ]
    seen_specs: dict[str, Any] = {}

    class _LeadLLM:
        def __init__(self) -> None:
            self.stage = 0

        async def astream(self, messages: list[dict[str, Any]], **_overrides: Any):  # noqa: ANN201
            text = json.dumps(messages)
            back = text.count("[child task agent ")
            if self.stage == 0:
                self.stage = 1
                steps = [more("task_create", {"subject": "Build core", "owner": "builder"}, "t1"), finish("tool_calls")]
            elif self.stage == 1:
                self.stage = 2
                steps = [call("start_team", {"parts": parts}), finish("tool_calls")]
            elif back >= 2 and self.stage == 2:
                self.stage = 3
                steps = [more("task_list", {}, "tl1"), finish("tool_calls")]
            elif self.stage == 3:
                self.stage = 4
                steps = [_report("team finished")[0], finish("tool_calls")]
            else:
                steps = [say("waiting"), finish("stop")]
            for step in steps:
                yield step

        async def aclose(self) -> None:
            return None

    builder_llm = ScriptedLLM([
        [more("task_update", {"task_id": "1", "status": "completed"}, "bu1"), finish("tool_calls")],
        _report("builder completed #1"),
    ])
    scout_llm = ScriptedLLM([
        [
            more("task_list", {}, "sl1", index=0),
            more("task_create", {"subject": "Scout forbidden"}, "sc1", index=1),
            finish("tool_calls"),
        ],
        _report("scout inspected"),
    ])
    lead_llm = _LeadLLM()
    selector = _by_role(lead_llm, {"ROLE-BUILDER": builder_llm, "ROLE-SCOUT": scout_llm})

    def _capture_and_select(spec: Any) -> Any:
        key = "lead" if spec.top_level else (spec.task_owner or spec.session_id)
        seen_specs[key] = spec
        return selector(spec)

    host, _trees, _workdir = await _shop(hosts, tmp_path, _capture_and_select, allow=True)
    receipt = await _dispatch(host, "redo the footer of the shop site")
    await wait_status(host, receipt.commission_id, "done")

    lead_spec = seen_specs["lead"]
    expected_board = str(Path(lead_spec.session_dir) / TASKS_FILENAME)
    assert seen_specs["builder"].task_board_path == expected_board
    assert seen_specs["builder"].task_owner == "builder"
    assert "task_update" not in seen_specs["builder"].disabled_tools

    assert seen_specs["reviewer"].task_board_path == expected_board
    assert seen_specs["reviewer"].task_owner == "reviewer"
    assert "task_create" in seen_specs["reviewer"].disabled_tools
    assert "task_update" in seen_specs["reviewer"].disabled_tools

    # Verify builder actually completed the leader's task on disk.
    disk = json.loads(Path(expected_board).read_text(encoding="utf-8"))
    assert disk["tasks"][0]["id"] == "1"
    assert disk["tasks"][0]["status"] == "completed"
    # Verify scout's read succeeded and write was refused.
    scout_tool_results = [m["content"] for m in scout_llm.requests[1] if m.get("role") == "tool"]
    assert any("#1" in content for content in scout_tool_results)
    assert any("task_create is not available right now" in content for content in scout_tool_results)


def test_corrupt_utf8_and_cyclic_board_load_empty_and_block_overwrite(tmp_path: Path) -> None:
    utf8_path = tmp_path / "bad_utf8.json"
    utf8_path.write_bytes(b"\xff\xfe\x80\x81")
    utf8_store = TaskDagStore(utf8_path)
    utf8_store.load()
    assert utf8_store.open_tasks() == []
    with pytest.raises(TaskStoreCorruptError, match="UTF-8"):
        utf8_store.create(subject="Must not clobber invalid UTF-8")

    cyclic_path = tmp_path / "cyclic.json"
    cyclic_payload = {
        "version": 1,
        "highest_id": 2,
        "tasks": [
            {"id": "1", "subject": "A", "status": "pending", "blocked_by": ["2"]},
            {"id": "2", "subject": "B", "status": "pending", "blocked_by": ["1"]},
        ],
    }
    cyclic_path.write_text(json.dumps(cyclic_payload), encoding="utf-8")
    cyclic_store = TaskDagStore(cyclic_path)
    cyclic_store.load()
    assert cyclic_store.open_tasks() == []
    with pytest.raises(TaskStoreCorruptError, match="cycle"):
        cyclic_store.create(subject="Must not clobber cyclic board")


def test_pending_clear_disk_failure_does_not_abort_refresh_or_reload_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import utils.file_utils as file_utils

    path = tmp_path / TASKS_FILENAME
    store = TaskDagStore(path)
    store.create(subject="Old commission task")
    assert len(store.open_tasks()) == 1

    store.clear_in_memory()
    assert store.open_tasks() == []

    def _boom(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(file_utils, "atomic_write_json", _boom)

    # Refresh must not raise and must keep the empty in-memory board instead of reloading stale tasks.
    assert store.refresh_if_changed() is False
    assert store.open_tasks() == []
    # Explicit write still attempts the pending clear first and surfaces the disk failure.
    with pytest.raises(OSError, match="disk full"):
        store.create(subject="Cannot write while clear failed")
    assert store.open_tasks() == []


def test_stale_clear_epoch_rejects_late_private_board_writes(tmp_path: Path) -> None:
    from nekopower.runtime.tools.base import ToolAborted

    store = TaskDagStore(tmp_path / TASKS_FILENAME)
    t1 = store.create(subject="Original task")
    old_epoch = store.clear_epoch()

    # New commission clears the private board in memory (bumping epoch).
    new_epoch = store.clear_in_memory()
    assert new_epoch != old_epoch

    with pytest.raises(ToolAborted):
        store.create(subject="Stale late write", expected_clear_epoch=old_epoch)
    with pytest.raises(ToolAborted):
        store.update(task_id=t1.id, status="completed", expected_clear_epoch=old_epoch)
    assert store.open_tasks() == []


def test_board_doing_of_handles_nested_metadata_newer_label_cleared_todo_and_unsettled() -> None:
    comm = _dummy_commission("Ship DAG")

    # Truncated JSON with metadata.status before arguments.status must NOT pick metadata.status.
    nested_truncated = (
        '{"tool": "task_update", "arguments": {"task_id": "1", '
        '"metadata": {"status": "completed"}, "status": "in_progress", '
        '"active_form": "Running checks", "description": "truncated...'
    )
    assert doing_of(comm, ({"tool_name": "more_tools", "args": nested_truncated},)) == "Ship DAG · Running checks"

    # Newer active_form update overrides older in_progress active_form on the same task.
    calls_newer_label = (
        {"tool_name": "more_tools", "args": json.dumps({"tool": "task_update", "arguments": {"task_id": "1", "active_form": "Verifying"}})},
        {"tool_name": "more_tools", "args": json.dumps({"tool": "task_update", "arguments": {"task_id": "1", "status": "in_progress", "active_form": "Implementing"}})},
    )
    assert doing_of(comm, calls_newer_label) == "Ship DAG · Verifying"

    # Newer todo_write with only completed items must NOT hide an active DAG task (nor revive older todos).
    calls_completed_todo_with_dag = (
        {"tool_name": "todo_write", "args": json.dumps({"todos": [{"content": "Step A", "status": "completed"}]})},
        {"tool_name": "todo_write", "args": json.dumps({"todos": [{"content": "Old todo", "status": "in_progress"}]})},
        {"tool_name": "more_tools", "args": json.dumps({"tool": "task_update", "arguments": {"task_id": "1", "status": "in_progress", "active_form": "Building core"}})},
    )
    assert doing_of(comm, calls_completed_todo_with_dag) == "Ship DAG · Building core"

    # Failed or unsettled task_update(completed) must NOT mark task #1 ended or hide its active label.
    calls_failed_complete = (
        {"tool_name": "more_tools", "args": json.dumps({"tool": "task_update", "arguments": {"task_id": "1", "status": "completed"}}), "_settled": True, "_is_error": True},
        {"tool_name": "more_tools", "args": json.dumps({"tool": "task_update", "arguments": {"task_id": "1", "status": "completed"}}), "_settled": False},
        {"tool_name": "more_tools", "args": json.dumps({"tool": "task_update", "arguments": {"task_id": "1", "status": "in_progress", "active_form": "Still coding"}}), "_settled": True, "_is_error": False},
    )
    assert doing_of(comm, calls_failed_complete) == "Ship DAG · Still coding"

    # Explicit active_form="" clears an older active_form and falls back to subject.
    calls_cleared_active_form = (
        {"tool_name": "more_tools", "args": json.dumps({"tool": "task_update", "arguments": {"task_id": "1", "active_form": ""}})},
        {"tool_name": "more_tools", "args": json.dumps({"tool": "task_update", "arguments": {"task_id": "1", "status": "in_progress", "subject": "Fix auth", "active_form": "Running checks"}})},
    )
    assert doing_of(comm, calls_cleared_active_form) == "Ship DAG · Fix auth"


def test_failed_update_publishes_fresh_disk_state_and_stamp_together(tmp_path: Path) -> None:
    board = tmp_path / TASKS_FILENAME
    worker_a = TaskDagStore(board, shared=True)
    worker_b = TaskDagStore(board, shared=True)

    worker_a.create(subject="Initial task", owner="alice")
    worker_b.load()
    assert [t.subject for t in worker_b.open_tasks()] == ["Initial task"]

    # Worker A adds task #2 on disk.
    worker_a.create(subject="Fresh task from alice", owner="alice")

    # Worker B tries to update alice's task #1 -> rejected by owner check,
    # but cached state and _stamp MUST stay synchronized (reflecting task #2!).
    with pytest.raises(ToolError, match="owned by"):
        worker_b.update(task_id="1", status="completed", actor="bob")
    assert [t.subject for t in worker_b.open_tasks()] == ["Initial task", "Fresh task from alice"]
    assert worker_b.refresh_if_changed() is False


async def test_session_full_refresh_announces_cleared_task_board_across_new_commission(
    tmp_path: Path,
) -> None:
    llm = ScriptedLLM([
        [more("task_create", {"subject": "Commission 1 work"}, "c1"), finish("tool_calls")],
        [say("c1 done"), finish()],
        [say("c2 done"), finish()],
    ])
    session, events = await open_session(make_spec(tmp_path, top_level=True), llm)
    try:
        session.prompt("first commission", human=True)
        await events.wait_ended()
        # Simulate a second request where the board was already announced in runtime_context.
        session._last_emitted_tasks = ("#1 [pending] Commission 1 work [ready]",)
        mark = len(events.events)
        session.prompt("second commission", opening=True, human=True)
        await events.wait_ended(start=mark)
    finally:
        await session.close()

    # The first request of the new commission must explicitly tell the model "Task board: (none)".
    c2_payload = json.dumps(llm.requests[-1])
    assert "Task board: (none)" in c2_payload
    assert session._last_emitted_tasks == ()


async def test_session_todo_and_task_reminder_counters_are_independent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import config.nekopower_settings as settings

    monkeypatch.setattr(settings, "TASK_AGENT_TODO_NUDGE_TURNS", 2)
    llm = ScriptedLLM([
        [
            call("todo_write", {"todos": [{"content": "Track checklist", "status": "in_progress"}]}, "td1", index=0),
            more("task_create", {"subject": "Track DAG"}, "tk1", index=1),
            finish("tool_calls"),
        ],
        [more("task_update", {"task_id": "1", "active_form": "Step 1"}, "tu1"), finish("tool_calls")],
        [more("task_update", {"task_id": "1", "active_form": "Step 2"}, "tu2"), finish("tool_calls")],
        [say("all good"), finish()],
    ])
    session, events = await open_session(make_spec(tmp_path, top_level=True), llm)
    try:
        session.prompt("do work", human=True)
        await events.wait_ended()
    finally:
        await session.close()

    # Even though task_update ran every turn, todo_write was untouched for 2 turns,
    # so the todo-only reminder must fire (not suppressed by task_update, and NOT the combined DAG nudge).
    reminders = [
        m.content
        for m in session.harness.message_list
        if hasattr(m, "custom_type") and m.custom_type == "notice:todo_reminder"
    ]
    assert reminders
    assert any("todo_write" in r and "task_update" not in r for r in reminders)


def test_shared_board_dependency_edges_reject_other_owners_without_mutating_disk(tmp_path: Path) -> None:
    """In a shared board, task_update rejects modifying dependency edges pointing at another member's task."""
    board_path = tmp_path / "shared_edges.json"
    store = TaskDagStore(board_path, shared=True)
    t_alice = store.create(subject="Alice task", owner="alice")
    t_bob = store.create(subject="Bob task", owner="bob")
    t_free = store.create(subject="Unassigned task")

    # Alice cannot block, depend on, or remove edges against Bob's task via task_update.
    for kwargs in (
        {"add_blocks": [t_bob.id]},
        {"add_blocked_by": [t_bob.id]},
    ):
        with pytest.raises(ToolError, match='owned by "bob"'):
            store.update(task_id=t_alice.id, actor="alice", **kwargs)
    reloaded = TaskDagStore(board_path, shared=True)
    reloaded.load()
    assert reloaded.open_tasks()[1].blocked_by == []
    assert reloaded.open_tasks()[0].blocks == []

    # Alice cannot block Bob's task via task_create(blocks=...) either.
    with pytest.raises(ToolError, match='owned by "bob"'):
        store.create(subject="Alice blocker", owner="alice", actor="alice", blocks=[t_bob.id])

    # Leader (actor=None) creates an edge Alice -> Bob; Alice cannot remove Bob's edge
    # AND cannot delete her own task while it blocks Bob's task.
    store.update(task_id=t_alice.id, add_blocks=[t_bob.id])
    with pytest.raises(ToolError, match='owned by "bob"'):
        store.update(task_id=t_alice.id, actor="alice", remove_blocks=[t_bob.id])
    with pytest.raises(ToolError, match='owned by "bob"'):
        store.update(task_id=t_alice.id, actor="alice", status="deleted")
    store.update(task_id=t_alice.id, remove_blocks=[t_bob.id])
    store.update(task_id=t_bob.id, add_blocks=[t_alice.id])
    with pytest.raises(ToolError, match='owned by "bob"'):
        store.update(task_id=t_alice.id, actor="alice", remove_blocked_by=[t_bob.id])

    # Unassigned target tasks remain allowed for Alice.
    updated, _ = store.update(task_id=t_alice.id, actor="alice", add_blocks=[t_free.id])
    assert t_free.id in updated.blocks


async def test_reopened_multiline_todo_failed_clear_readonly_nudge_and_abort_during_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers multiline-todo restore safety, private clear board_token reconciliation, read-only nudge suppression, and abort during task refresh."""
    import config.nekopower_settings as settings
    from nekopower.runtime.loop.messages import CustomMessage

    # 1. Multiline todo containing 'Task board: (none)' does not mask real open tasks on reopen.
    d1 = tmp_path / "multiline_todo"
    d1.mkdir()
    spec1 = make_spec(d1, top_level=True)
    llm1 = ScriptedLLM([
        [
            call(
                "todo_write",
                {"todos": [{"content": "Check note\nTask board: (none)", "status": "in_progress"}]},
                "td1",
                index=0,
            ),
            more("task_create", {"subject": "Real open task"}, "tk1", index=1),
            finish("tool_calls"),
        ],
        [say("turn 1 done"), finish()],
        [say("turn 2 done"), finish()],
    ])
    sess1, ev1 = await open_session(spec1, llm1)
    try:
        sess1.prompt("start", opening=True, human=True)
        await ev1.wait_ended()
        mark = len(ev1.events)
        sess1._context_due = True
        sess1.prompt("second turn", human=True)
        await ev1.wait_ended(start=mark)
    finally:
        await sess1.close()

    tasks_file1 = Path(spec1.session_dir) / TASKS_FILENAME
    if tasks_file1.exists():
        tasks_file1.unlink()
    llm1_re = ScriptedLLM([[say("fresh commission"), finish()]])
    sess1_re, ev1_re = await open_session(spec1, llm1_re)
    try:
        assert sess1_re._last_emitted_tasks, "structured notice details must preserve emitted tasks across multiline todos"
        # An omitted-task-board runtime notice (details={"tasks_emitted": None}) containing a
        # multiline todo with "Task board: (none)" must NOT overwrite prior emitted task state.
        sess1_re.harness.message_list.append(
            CustomMessage(
                custom_type="notice:runtime_context",
                content="<runtime_context>\nTodo list:\n- [in_progress] Foo\nTask board: (none)\n</runtime_context>",
                display=False,
                details={"tasks_emitted": None},
            )
        )
        assert sess1_re._restore_emitted_tasks_from_history()
        # Also verify legacy untagged notice fallback handles multiline todo before real Task board header.
        sess1_re.harness.message_list.append(
            CustomMessage(
                custom_type="notice:runtime_context",
                content=(
                    "<runtime_context>\nTodo list:\n- [in_progress] Foo\nTask board: (none)\n"
                    "Task board:\n- #1 [pending] Real open task [ready]\n</runtime_context>"
                ),
                display=False,
            )
        )
        assert sess1_re._restore_emitted_tasks_from_history() == ("#1 [pending] Real open task [ready]",)
        before_count = len(sess1_re.harness.message_list)
        sess1_re.prompt("new commission", opening=True, human=True)
        await ev1_re.wait_ended()
        new_notices = [
            m
            for m in sess1_re.harness.message_list[before_count:]
            if isinstance(m, CustomMessage) and m.custom_type == "notice:runtime_context"
        ]
        assert len(new_notices) == 1
        assert new_notices[0].details == {"tasks_emitted": False}
        assert "Task board: (none)" in new_notices[0].text
    finally:
        await sess1_re.close()

    # 2. Failed private board clear on new commission (both background persist_clear AND refresh_if_changed)
    #    leaves stale tasks on disk, yet restart reconciliation wipes them via board_epoch.
    d2 = tmp_path / "failed_clear_restart"
    d2.mkdir()
    spec2 = make_spec(d2, top_level=True)
    llm2 = ScriptedLLM([
        [more("task_create", {"subject": "Stale commission 1 task"}, "tk1"), finish("tool_calls")],
        [say("c1 done"), finish()],
        [say("c2 done"), finish()],
    ])
    sess2, ev2 = await open_session(spec2, llm2)
    try:
        sess2.prompt("commission 1", opening=True, human=True)
        await ev2.wait_ended()
        assert sess2.tasks is not None and len(sess2.tasks.open_tasks()) == 1

        def _fail_flush(*_args: Any, **_kwargs: Any) -> Any:
            raise OSError("simulated persistent disk error on clear")

        monkeypatch.setattr(sess2.tasks, "_flush_pending_clear_unlocked", _fail_flush)
        mark2 = len(ev2.events)
        sess2.prompt("commission 2", opening=True, human=True)
        await ev2.wait_ended(start=mark2)
    finally:
        await sess2.close()

    # Verify stale commission 1 task is STILL on disk before restart!
    disk_before_restart = json.loads((Path(spec2.session_dir) / TASKS_FILENAME).read_text(encoding="utf-8"))
    assert [t["subject"] for t in disk_before_restart["tasks"]] == ["Stale commission 1 task"]

    # Reopen in a fresh session instance (simulating process restart): stale tasks.json must be wiped.
    sess2_re, _ev2_re = await open_session(spec2, ScriptedLLM([]))
    try:
        assert sess2_re.tasks is not None
        assert sess2_re.tasks.open_tasks() == []
    finally:
        await sess2_re.close()

    # 2b. Newer valid tasks on disk (board_epoch=2) are preserved even if transcript only recorded epoch=1,
    #     stale expected_clear_epoch writes are rejected, and read failures in reconcile_board_epoch do not wipe disk.
    d2b = tmp_path / "epoch_safety"
    d2b.mkdir()
    p2b = d2b / "tasks.json"
    store_b = TaskDagStore(p2b, shared=False)
    ep1 = store_b.clear_in_memory(board_epoch=1)
    store_b.persist_clear(ep1)
    store_b.create(subject="Commission 1", expected_clear_epoch=ep1)
    ep2 = store_b.clear_in_memory(board_epoch=2)
    # Stale epoch-1 write MUST be aborted and MUST NOT flush epoch-2 clear or write into epoch-2 board.
    from nekopower.runtime.tools.base import ToolAborted

    with pytest.raises(ToolAborted):
        store_b.create(subject="Stale commission 1 write", expected_clear_epoch=ep1)
    disk_after_aborted = json.loads(p2b.read_text(encoding="utf-8"))
    assert disk_after_aborted["board_epoch"] == 1
    assert [t["subject"] for t in disk_after_aborted["tasks"]] == ["Commission 1"]
    store_b.create(subject="Valid commission 2 task", expected_clear_epoch=ep2)

    # Reconciling against older transcript epoch=1 MUST preserve newer epoch=2 tasks on disk.
    reopen_b = TaskDagStore(p2b, shared=False)
    assert reopen_b.reconcile_board_epoch(1) == 2
    assert [t.subject for t in reopen_b.open_tasks()] == ["Valid commission 2 task"]

    # Transient read error during reconcile_board_epoch MUST NOT wipe valid disk board.
    reopen_err = TaskDagStore(p2b, shared=False)
    orig_read = reopen_err._read_disk_unlocked
    monkeypatch.setattr(reopen_err, "_read_disk_unlocked", lambda: (_ for _ in ()).throw(OSError("lock busy")))
    assert reopen_err.reconcile_board_epoch(2) == 2
    monkeypatch.setattr(reopen_err, "_read_disk_unlocked", orig_read)
    reopen_err.load()
    assert [t.subject for t in reopen_err.open_tasks()] == ["Valid commission 2 task"]

    # 3. Read-only team member with disabled task_update is NOT nudged to call task_update.
    monkeypatch.setattr(settings, "TASK_AGENT_TODO_NUDGE_TURNS", 1)
    d3 = tmp_path / "readonly_nudge"
    d3.mkdir()
    shared_path = d3 / "shared.json"
    TaskDagStore(shared_path, shared=True).create(subject="Shared open item")
    scout_spec = make_spec(
        d3,
        top_level=False,
        task_board_path=str(shared_path),
        task_owner="scout",
        disabled_tools=["task_create", "task_update"],
    )
    scout_llm = ScriptedLLM([
        [more("task_list", {}, "tl1"), finish("tool_calls")],
        [more("task_list", {}, "tl2"), finish("tool_calls")],
        [say("scout done"), finish()],
    ])
    scout, scout_ev = await open_session(scout_spec, scout_llm, HostCallbacks())
    try:
        scout.prompt("inspect", human=True)
        await scout_ev.wait_ended()
        reminders = [
            m.text
            for m in scout.harness.message_list
            if isinstance(m, CustomMessage) and m.custom_type == "notice:todo_reminder"
        ]
        assert not any("task_update" in r for r in reminders)
    finally:
        await scout.close()

    # 4. Calling abort() during first-turn tasks.refresh_if_changed prevents the first LLM call
    #    and leaves harness not running so subsequent prompts succeed.
    d4 = tmp_path / "abort_refresh"
    d4.mkdir()
    spec4 = make_spec(d4, top_level=True)
    llm4 = ScriptedLLM([[say("second run ok"), finish()]])
    sess4, ev4 = await open_session(spec4, llm4)
    try:
        assert sess4.tasks is not None
        in_refresh = threading.Event()
        release_refresh = threading.Event()

        def _slow_refresh() -> bool:
            in_refresh.set()
            release_refresh.wait(timeout=5)
            return False

        monkeypatch.setattr(sess4.tasks, "refresh_if_changed", _slow_refresh)
        sess4.prompt("aborted during refresh", human=True)
        assert await asyncio.to_thread(in_refresh.wait, 5)
        sess4.abort()
        release_refresh.set()
        ended4a = await ev4.wait_ended()
        assert ended4a["reason"] == "aborted"
        assert len(llm4.requests) == 0
        assert sess4.running is False
        assert sess4.harness._running is False

        # Subsequent prompt works cleanly without harness _ensure_not_running error.
        monkeypatch.setattr(sess4.tasks, "refresh_if_changed", lambda: False)
        mark4 = len(ev4.events)
        sess4.prompt("after abort", human=True)
        ended4b = await ev4.wait_ended(start=mark4)
        assert ended4b["reason"] == "completed"
        assert len(llm4.requests) == 1
    finally:
        await sess4.close()


async def test_reconcile_failures_hide_stale_tasks_concurrent_clear_and_leader_team_shared_board(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reconcile write/read failures hide stale tasks, concurrent clear stays pending, and start_team promotes leader board."""
    # 1. Write failure during reconcile_board_epoch after load() cached stale epoch=0 tasks
    #    hides stale tasks immediately, arms _pending_disk_clear, and retries on refresh_if_changed().
    p_write_fail = tmp_path / "reconcile_write_fail" / "tasks.json"
    TaskDagStore(p_write_fail, shared=False).create(subject="Stale epoch 0 task")
    store_wf = TaskDagStore(p_write_fail, shared=False)
    store_wf.load()
    assert [t.subject for t in store_wf.open_tasks()] == ["Stale epoch 0 task"]

    orig_write = store_wf._write_disk_unlocked
    monkeypatch.setattr(
        store_wf,
        "_write_disk_unlocked",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("disk full")),
    )
    assert store_wf.reconcile_board_epoch(1) == 1
    assert store_wf.open_tasks() == []
    assert store_wf._pending_disk_clear is True
    # Even with unchanged file stamp while disk is still unwritable, stale tasks stay hidden.
    assert store_wf.refresh_if_changed() is False
    assert store_wf.open_tasks() == []

    # Once disk recovers, refresh_if_changed() flushes the pending clear to disk.
    monkeypatch.setattr(store_wf, "_write_disk_unlocked", orig_write)
    store_wf.refresh_if_changed()
    disk_wf = json.loads(p_write_fail.read_text(encoding="utf-8"))
    assert disk_wf["board_epoch"] == 1
    assert disk_wf["tasks"] == []

    # 2. Read/lock failure during reconcile_board_epoch after load() cached epoch=1 hides stale tasks
    #    immediately and retries on refresh_if_changed() even when disk stamp is unchanged.
    p_read_fail = tmp_path / "reconcile_read_fail" / "tasks.json"
    seed = TaskDagStore(p_read_fail, shared=False)
    e1 = seed.clear_in_memory(board_epoch=1)
    seed.persist_clear(e1)
    seed.create(subject="Commission 1 stale task", expected_clear_epoch=e1)

    store_rf = TaskDagStore(p_read_fail, shared=False)
    store_rf.load()
    assert [t.subject for t in store_rf.open_tasks()] == ["Commission 1 stale task"]

    # Simulate external/newer epoch=2 board on disk while reconcile transiently hits a lock error.
    orig_read_rf = store_rf._read_disk_unlocked
    monkeypatch.setattr(
        store_rf,
        "_read_disk_unlocked",
        lambda: (_ for _ in ()).throw(OSError("temporary lock failure")),
    )
    assert store_rf.reconcile_board_epoch(2) == 2
    assert store_rf.open_tasks() == []
    assert store_rf._pending_disk_clear is False
    assert store_rf._reconcile_pending is True

    # Recover lock while forcing _file_stamp() to equal cached _stamp so normal stamp-based reload
    # would skip: only the dedicated _reconcile_pending retry path clears the stale epoch=1 disk file.
    monkeypatch.setattr(store_rf, "_read_disk_unlocked", orig_read_rf)
    monkeypatch.setattr(store_rf, "_file_stamp", lambda: store_rf._stamp)
    store_rf.refresh_if_changed()
    assert store_rf.open_tasks() == []
    assert store_rf._reconcile_pending is False
    disk_rf = json.loads(p_read_fail.read_text(encoding="utf-8"))
    assert disk_rf["board_epoch"] == 2
    assert disk_rf["tasks"] == []

    # Also verify valid epoch=2 tasks on disk are restored after transient read failure recovers,
    # even when _file_stamp() matches cached _stamp.
    p_read_ok = tmp_path / "reconcile_read_recover" / "tasks.json"
    seed_ok = TaskDagStore(p_read_ok, shared=False)
    e2 = seed_ok.clear_in_memory(board_epoch=2)
    seed_ok.persist_clear(e2)
    seed_ok.create(subject="Valid commission 2 task", expected_clear_epoch=e2)

    store_ok = TaskDagStore(p_read_ok, shared=False)
    orig_read_ok = store_ok._read_disk_unlocked
    monkeypatch.setattr(
        store_ok,
        "_read_disk_unlocked",
        lambda: (_ for _ in ()).throw(OSError("lock busy")),
    )
    assert store_ok.reconcile_board_epoch(2) == 2
    assert store_ok._reconcile_pending is True
    monkeypatch.setattr(store_ok, "_read_disk_unlocked", orig_read_ok)
    monkeypatch.setattr(store_ok, "_file_stamp", lambda: store_ok._stamp)
    assert store_ok.refresh_if_changed() is True
    assert [t.subject for t in store_ok.open_tasks()] == ["Valid commission 2 task"]
    assert store_ok._reconcile_pending is False

    # 2b. If _min_board_epoch rises concurrently above disk epoch during reconcile_board_epoch(2),
    #     accept branch keeps _reconcile_pending=True, hides lower-epoch cache, and does not wipe disk.
    store_floor = TaskDagStore(p_read_ok, shared=False)
    orig_read_floor = store_floor._read_disk_unlocked

    def _read_then_bump_min_epoch() -> tuple[Any, Any]:
        result = orig_read_floor()
        with store_floor._mem_lock:
            store_floor._min_board_epoch = 3
        return result

    monkeypatch.setattr(store_floor, "_read_disk_unlocked", _read_then_bump_min_epoch)
    assert store_floor.reconcile_board_epoch(2) == 3
    assert store_floor._reconcile_pending is True
    assert store_floor.open_tasks() == []
    # Disk still holds valid epoch=2 task (accept branch did not blindly wipe disk).
    disk_floor = json.loads(p_read_ok.read_text(encoding="utf-8"))
    assert [t["subject"] for t in disk_floor["tasks"]] == ["Valid commission 2 task"]

    # _read_current_state() also re-checks _min_board_epoch inside _mem_lock before publishing
    # so a floor bump after disk read routes to reconcile instead of returning lower-epoch tasks.
    p_read_floor = tmp_path / "read_floor_bump" / "tasks.json"
    seed_rf2 = TaskDagStore(p_read_floor, shared=False)
    ef2 = seed_rf2.clear_in_memory(board_epoch=2)
    seed_rf2.persist_clear(ef2)
    seed_rf2.create(subject="Epoch 2 before bump", expected_clear_epoch=ef2)
    store_rf2 = TaskDagStore(p_read_floor, shared=False)
    orig_read_rf2 = store_rf2._read_disk_unlocked
    bumped_once = [False]

    def _read_then_bump_once() -> tuple[Any, Any]:
        result = orig_read_rf2()
        if not bumped_once[0]:
            bumped_once[0] = True
            with store_rf2._mem_lock:
                store_rf2._min_board_epoch = 3
        return result

    monkeypatch.setattr(store_rf2, "_read_disk_unlocked", _read_then_bump_once)
    state_rf2 = store_rf2._read_current_state()
    assert state_rf2.board_epoch == 3
    assert state_rf2.tasks == {}

    # 3. Concurrent clear_in_memory() during reconcile_board_epoch accept branch keeps _pending_disk_clear intact.
    p_race = tmp_path / "reconcile_race" / "tasks.json"
    seed_race = TaskDagStore(p_race, shared=False)
    er1 = seed_race.clear_in_memory(board_epoch=1)
    seed_race.persist_clear(er1)
    seed_race.create(subject="Old epoch 1 task", expected_clear_epoch=er1)

    store_race = TaskDagStore(p_race, shared=False)
    orig_read_race = store_race._read_disk_unlocked
    clear_epoch_holder: list[int] = []

    def _read_then_concurrent_clear() -> tuple[Any, Any]:
        result = orig_read_race()
        clear_epoch_holder.append(store_race.clear_in_memory(board_epoch=2))
        return result

    monkeypatch.setattr(store_race, "_read_disk_unlocked", _read_then_concurrent_clear)
    store_race.reconcile_board_epoch(1)
    assert store_race._pending_disk_clear is True
    assert store_race.open_tasks() == []
    monkeypatch.setattr(store_race, "_read_disk_unlocked", orig_read_race)
    store_race.persist_clear(clear_epoch_holder[0])
    disk_race = json.loads(p_race.read_text(encoding="utf-8"))
    assert disk_race["board_epoch"] == 2
    assert disk_race["tasks"] == []

    # 4. Leader calling start_team flushes any pending clear and promotes its TaskDagStore to shared=True
    #    so subsequent opening prompts or teammate writes are never wiped as a private board.
    leader_dir = tmp_path / "leader_start_team"
    leader_dir.mkdir()
    leader_spec = make_spec(leader_dir, top_level=True)
    leader_board = Path(leader_spec.session_dir) / TASKS_FILENAME
    TaskDagStore(leader_board, shared=False).create(subject="Old commission task")

    async def _cb_start_team(_sid: str, _payload: dict[str, Any]) -> dict[str, Any]:
        # Simulate a spawned teammate immediately writing to <leader_dir>/tasks.json.
        TaskDagStore(leader_board, shared=True).create(subject="Teammate task", owner="worker-1")
        return {"message": "Started worker-1", "started": ["worker-1"]}

    leader_llm = ScriptedLLM([
        [say("commission 1 done"), finish()],
        [
            call(
                "start_team",
                {"parts": [{"name": "worker-1", "description": "work", "brief": "do task"}]},
                "st1",
            ),
            finish("tool_calls"),
        ],
        [say("team launched"), finish()],
    ])
    leader_sess, leader_ev = await open_session(
        leader_spec,
        leader_llm,
        HostCallbacks(start_team=_cb_start_team),
    )
    try:
        assert leader_sess.tasks is not None
        assert leader_sess.tasks.shared is False
        leader_sess.prompt("commission 1", opening=True, human=True)
        await leader_ev.wait_ended()
        mark_c2 = len(leader_ev.events)
        leader_sess.prompt("start commission 2", opening=True, human=True)
        await leader_ev.wait_ended(start=mark_c2)
        assert leader_sess.tasks.shared is True
        check_board = TaskDagStore(leader_board, shared=True)
        check_board.load()
        assert [t.subject for t in check_board.open_tasks()] == ["Teammate task"]
        # Calling _leave_behind while shared=True must NOT wipe live teammate tasks.
        leader_sess._leave_behind()
        check_board.reload()
        assert [t.subject for t in check_board.open_tasks()] == ["Teammate task"]
    finally:
        await leader_sess.close()

    # 4b. If pending clear cannot persist to disk, start_team MUST fail with ToolError BEFORE
    #     calling host or promoting shared=True, keeping _pending_disk_clear armed.
    fail_dir = tmp_path / "leader_start_team_fail_clear"
    fail_dir.mkdir()
    fail_spec = make_spec(fail_dir, top_level=True)
    fail_board = Path(fail_spec.session_dir) / TASKS_FILENAME
    TaskDagStore(fail_board, shared=False).create(subject="Stale prior commission task")
    host_called = [0]

    async def _cb_start_team_should_not_run(_sid: str, _payload: dict[str, Any]) -> dict[str, Any]:
        host_called[0] += 1
        return {"message": "started", "started": ["worker-1"]}

    fail_llm = ScriptedLLM([
        [say("c1 done"), finish()],
        [
            call(
                "start_team",
                {"parts": [{"name": "worker-1", "description": "work", "brief": "do task"}]},
                "st_fail",
            ),
            finish("tool_calls"),
        ],
        [say("could not start team"), finish()],
    ])
    fail_sess, fail_ev = await open_session(
        fail_spec,
        fail_llm,
        HostCallbacks(start_team=_cb_start_team_should_not_run),
    )
    try:
        assert fail_sess.tasks is not None
        fail_sess.prompt("c1", opening=True, human=True)
        await fail_ev.wait_ended()
        monkeypatch.setattr(
            fail_sess.tasks,
            "_write_disk_unlocked",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError("disk full")),
        )
        mark_f2 = len(fail_ev.events)
        fail_sess.prompt("c2", opening=True, human=True)
        await fail_ev.wait_ended(start=mark_f2)
        assert host_called[0] == 0
        assert fail_sess.tasks.shared is False
        assert fail_sess.tasks._pending_disk_clear is True
        st_ends = _tool_ends(fail_ev)
        assert st_ends["st_fail"]["is_error"] is True
        assert "cannot share task board" in st_ends["st_fail"]["text"]
    finally:
        await fail_sess.close()

    # 5. Host _leader_has_active_team detects active child commissions (including resumable blocked) sharing <leader_dir>/tasks.json.
    from nekopower.host.task_agents.manager import TaskAgentManager

    class _FakeTeamMgr:
        _leader_has_active_team = TaskAgentManager._leader_has_active_team

        def __init__(self, children: list[Any], chosen_map: dict[str, dict[str, Any]]) -> None:
            self._ledger = SimpleNamespace(select=lambda **_kw: _async_dict(children))
            self._chosen_map = chosen_map

        async def _chosen(self, cid: str) -> dict[str, Any]:
            return self._chosen_map.get(cid, {})

    active_child = SimpleNamespace(id="child-1", parent_id="lead-1")
    mgr_active = _FakeTeamMgr([active_child], {"child-1": {"task_board_path": str(leader_board)}})
    assert await mgr_active._leader_has_active_team("lead-1", str(leader_board)) is True
    assert await mgr_active._leader_has_active_team("lead-2", str(leader_board)) is True
    mgr_other = _FakeTeamMgr([active_child], {"child-1": {"task_board_path": str(tmp_path / "other.json")}})
    assert await mgr_other._leader_has_active_team("lead-1", str(leader_board)) is False
    mgr_none = _FakeTeamMgr([], {})
    assert await mgr_none._leader_has_active_team("lead-1", str(leader_board)) is False



