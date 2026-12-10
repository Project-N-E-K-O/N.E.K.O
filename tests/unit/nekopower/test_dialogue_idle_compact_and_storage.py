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

"""Unit tests for PR 1 dialogue directory cleanup, storage accounting, cache TTL, and idle compact."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

import pytest

from config import nekopower_settings as settings
from config.nekopower_settings import (
    SPACE_TRANSCRIPT_KEPT_SECONDS,
    SPACE_UPKEEP_INTERVAL_SECONDS,
    SPACE_WORK_DIR_KEPT_DAYS,
)
from nekopower.host.paths import DEFAULT_PROJECT, HostPaths, SYSTEM_SNAPSHOT_NAME, TRANSCRIPT_NAME
from nekopower.host.storage import format_work_dir_id, parse_work_dir_id
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, fake_model, make_host

pytestmark = pytest.mark.unit


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_dialogue_channel_slug_and_session_dir_layout(tmp_path: Path) -> None:
    paths = HostPaths(tmp_path / "nekopower")
    assert HostPaths.dialogue_channel_slug("Xiao8", "main", "main") == "main"
    assert HostPaths.dialogue_channel_slug("Xiao8", "main", "default") == "main"
    main_dir = paths.dialogue_session_dir("sess-1")
    assert main_dir == tmp_path / "nekopower" / "task_agents" / "dialogue" / "main" / "sessions" / "sess-1"

    ext_slug = HostPaths.dialogue_channel_slug("Xiao8", "qq_group", "123456")
    assert ext_slug != "main" and ext_slug.startswith("qq_group-123456-")
    assert HostPaths.dialogue_channel_slug("Xiao8", "qq_group", "123456") == ext_slug
    ext_dir = paths.dialogue_session_dir("sess-2", channel_slug=ext_slug)
    assert ext_dir.parent.name == "sessions"
    assert ext_dir.parent.parent.name == ext_slug
    assert ext_dir.parent.parent.parent.name == "dialogue"


async def test_space_keeper_cleans_old_closed_dialogue_session_and_skips_running(tmp_path: Path) -> None:
    clock = Clock(1_800_000_000.0)
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    host.space_keeper._clock = clock
    try:
        ext_slug = HostPaths.dialogue_channel_slug("Xiao8", "qq_group", "9988")
        old_time = clock.now - SPACE_TRANSCRIPT_KEPT_SECONDS - 3600.0

        closed_sess = await host.ledger.create_session(
            lanlan_name="Xiao8", kind="dialogue", project=None, runtime="builtin", status="closed"
        )
        closed_dir = host.paths.dialogue_session_dir(closed_sess.id, channel_slug=ext_slug)
        (closed_dir / "work").mkdir(parents=True, exist_ok=True)
        (closed_dir / "outputs").mkdir(parents=True, exist_ok=True)
        (closed_dir / TRANSCRIPT_NAME).write_text('{"role":"user","content":"hi"}\n', encoding="utf-8")
        (closed_dir / SYSTEM_SNAPSHOT_NAME).write_text('{"prompt_profile":"dialogue"}\n', encoding="utf-8")
        (closed_dir / "outputs" / "out.txt").write_text("tool output", encoding="utf-8")
        (closed_dir / "work" / "keep.txt").write_text("preserved work file", encoding="utf-8")
        await host.ledger.update_session(
            closed_sess.id,
            session_dir=str(closed_dir),
            workdir=str(closed_dir / "work"),
            status="closed",
            last_active_at=old_time,
        )

        # A currently running dialogue session with an old timestamp MUST NOT be cleaned mid-turn.
        running_sess = await host.ledger.create_session(
            lanlan_name="Xiao8", kind="dialogue", project=None, runtime="builtin", status="running"
        )
        running_dir = host.paths.dialogue_session_dir(running_sess.id, channel_slug=ext_slug)
        running_dir.mkdir(parents=True, exist_ok=True)
        (running_dir / TRANSCRIPT_NAME).write_text('{"role":"user","content":"active"}\n', encoding="utf-8")
        await host.ledger.update_session(
            running_sess.id,
            session_dir=str(running_dir),
            workdir=str(running_dir / "work"),
            status="running",
            last_active_at=old_time,
        )

        # Round 1 notes due line; Round 2 (>= SPACE_UPKEEP_INTERVAL_SECONDS later) cleans old closed session.
        await host.space_keeper._clean_sessions(clock.now, await host.space.read_state())
        clock.now += SPACE_UPKEEP_INTERVAL_SECONDS + 10.0
        await host.space_keeper._clean_sessions(clock.now, await host.space.read_state())

        assert not (closed_dir / TRANSCRIPT_NAME).exists()
        assert not (closed_dir / SYSTEM_SNAPSHOT_NAME).exists()
        assert not (closed_dir / "outputs").exists()
        assert (closed_dir / "work" / "keep.txt").read_text(encoding="utf-8") == "preserved work file"
        after_closed = await host.ledger.get_session(closed_sess.id)
        assert after_closed is not None and after_closed.status == "cleared"

        # Running dialogue session remained completely untouched.
        assert (running_dir / TRANSCRIPT_NAME).is_file()
        after_running = await host.ledger.get_session(running_sess.id)
        assert after_running is not None and after_running.status == "running"
    finally:
        await host.shutdown()


async def test_storage_manager_accounts_dialogue_transcripts_and_ad_hoc_workdirs(tmp_path: Path) -> None:
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    try:
        ext_slug = HostPaths.dialogue_channel_slug("Xiao8", "telegram_dm", "42")
        sess_dir = host.paths.dialogue_session_dir("dlg-1", channel_slug=ext_slug)
        (sess_dir / "work").mkdir(parents=True, exist_ok=True)
        transcript_payload = "x" * 2048
        work_payload = "y" * 1024
        (sess_dir / TRANSCRIPT_NAME).write_text(transcript_payload, encoding="utf-8")
        (sess_dir / "work" / "scratch.txt").write_text(work_payload, encoding="utf-8")

        ad_hoc_dir = host.paths.ad_hoc_work_dir("cid-abc", "Sort receipts")
        ad_hoc_dir.mkdir(parents=True, exist_ok=True)
        ad_hoc_payload = "z" * 4096
        (ad_hoc_dir / "result.bin").write_text(ad_hoc_payload, encoding="utf-8")

        # Refresh storage summary and verify buckets.
        summary = await host.storage.overview()
        cats = {item["key"]: item for item in summary["categories"]}
        assert cats["transcripts"]["bytes"] >= len(transcript_payload)
        assert cats["work_dirs"]["bytes"] >= len(work_payload) + len(ad_hoc_payload)
        # Dialogue transcripts and ad-hoc workdirs must NOT leak into "other".
        assert cats["other"]["bytes"] < len(transcript_payload)
    finally:
        await host.shutdown()


async def test_record_dialogue_usage_observes_prompt_cache_ttl(tmp_path: Path) -> None:
    clock = Clock(1_800_000_000.0)
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    host.ledger._clock = clock
    try:
        sess = await host.ledger.create_session(
            lanlan_name="Xiao8", kind="dialogue", project=None, runtime="builtin", status="running"
        )
        ok1 = await host.task_agents.record_dialogue_usage(
            sess.id,
            free=False,
            input_tokens=100,
            output_tokens=20,
            cache_read=0,
            cache_write=5000,
            base_url="https://api.example.com/v1",
            model="claude-sonnet-test",
        )
        assert ok1 is True
        clock.now += 120.0
        ok2 = await host.task_agents.record_dialogue_usage(
            sess.id,
            free=False,
            input_tokens=80,
            output_tokens=25,
            cache_read=4800,
            cache_write=0,
            base_url="https://api.example.com/v1",
            model="claude-sonnet-test",
        )
        assert ok2 is True
        raw = json.loads(host.paths.model_capabilities_json().read_text(encoding="utf-8"))
        entries = raw.get("entries") or raw
        assert entries, "expected ModelCapabilityStore to persist dialogue cache-TTL observation"
    finally:
        await host.shutdown()


async def test_dialogue_idle_compact_runs_without_commission_and_respects_active_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "TASK_AGENT_IDLE_COMPACT_ENABLED", True)
    monkeypatch.setattr(settings, "TASK_AGENT_IDLE_COMPACT_AFTER_SECONDS", 0.05)
    monkeypatch.setattr(settings, "TASK_AGENT_IDLE_COMPACT_MIN_TOKENS", 100)
    monkeypatch.setattr(settings, "TASK_AGENT_IDLE_COMPACT_REQUIRE_CACHE", False)

    started_specs: list[Any] = []
    compacted_ids: list[str] = []
    closed_ids: list[str] = []
    compacted_event = asyncio.Event()

    class _CompactFakeRuntime:
        def __init__(self, on_event: Any) -> None:
            self._on_event = on_event

        async def start(self, spec: Any) -> None:
            started_specs.append(spec)
            self._on_event({"type": "started", "session_id": spec.session_id})

        async def compact(self, session_id: str, **kwargs: Any) -> None:
            del kwargs
            compacted_ids.append(session_id)
            self._on_event(
                {"type": "usage", "session_id": session_id, "input": 50, "output": 10, "context_tokens": 60}
            )
            self._on_event({"type": "compacted", "session_id": session_id})
            self._on_event({"type": "ended", "session_id": session_id, "reason": "completed"})
            compacted_event.set()

        async def abort(self, session_id: str) -> None:
            del session_id

        async def close(self, session_id: str) -> None:
            closed_ids.append(session_id)
            self._on_event({"type": "ended", "session_id": session_id, "reason": "closed"})

        async def shutdown(self) -> None:
            return None

    host = make_host(
        tmp_path,
        None,
        runtime_factory=lambda on_event, _callbacks: _CompactFakeRuntime(on_event),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    cache_lookups: list[str] = []

    async def _cache_known(model: Any) -> bool:
        cache_lookups.append(model.model)
        return True

    # Prompt caching seen for the model: the summing-up session is told so, as a task agent's is.
    monkeypatch.setattr(host.task_agents, "model_cache_supported", _cache_known)
    try:
        # Open a pure dialogue session with ZERO Commission rows in ledger.db!
        sess = await host.ledger.create_session(
            lanlan_name="Xiao8", kind="dialogue", project=None, runtime="builtin", status="closed"
        )
        sess_dir = host.paths.dialogue_session_dir(sess.id)
        (sess_dir / "work").mkdir(parents=True, exist_ok=True)
        (sess_dir / TRANSCRIPT_NAME).write_text('{"role":"user","content":"hello"}\n', encoding="utf-8")
        await host.ledger.update_session(
            sess.id,
            session_dir=str(sess_dir),
            workdir=str(sess_dir / "work"),
            status="closed",
        )
        await host.ledger.add_usage(session_id=sess.id, context_tokens=500)

        # While a dialogue listener is registered, _in_use_excluding_clearing reports True.
        host.task_agents.register_dialogue_listener(sess.id, lambda _ev: None)
        assert host.task_agents._in_use_excluding_clearing(sess.id) is True
        # Scheduling while listener is active or cancelling via stop_dialogue_compacting prevents overlap.
        host.task_agents.unregister_dialogue_listener(sess.id)
        assert host.task_agents._in_use_excluding_clearing(sess.id) is False

        # Schedule and immediately cancel -> timer should not fire.
        await host.task_agents.schedule_dialogue_idle_compact(sess.id)
        assert await host.task_agents.stop_dialogue_compacting(sess.id) is True
        await asyncio.sleep(0.1)
        assert compacted_ids == []

        # Now schedule and let idle compact complete without any Commission row!
        await host.task_agents.schedule_dialogue_idle_compact(sess.id)
        await asyncio.wait_for(compacted_event.wait(), timeout=5.0)
        # Wait briefly for post-compact status transition to settle.
        for _ in range(50):
            refreshed = await host.ledger.get_session(sess.id)
            if refreshed is not None and refreshed.status == "closed" and sess.id not in host.task_agents._compacting:
                break
            await asyncio.sleep(0.02)

        assert compacted_ids == [sess.id]
        assert started_specs and getattr(started_specs[0], "prompt_profile", None) == "dialogue"
        assert getattr(started_specs[0], "idle_compaction", False) is True
        assert started_specs[0].cache_supported is True
        assert cache_lookups == [started_specs[0].model.model]
        assert sess.id in closed_ids
        after = await host.ledger.get_session(sess.id)
        assert after is not None and after.status == "closed"
    finally:
        await host.shutdown()


def test_parse_and_format_ad_hoc_task_work_dir_id() -> None:
    item_id = format_work_dir_id("task", DEFAULT_PROJECT, "20261203-sort-receipts-a1b2")
    assert item_id == "task:20261203-sort-receipts-a1b2"
    assert parse_work_dir_id(item_id) == ("task", DEFAULT_PROJECT, "20261203-sort-receipts-a1b2")
    for bad in ("task:", "task:../escape", "task:a/b", "task:a\\b", "task:CON"):
        with pytest.raises(ValueError):
            parse_work_dir_id(bad)


async def test_storage_manager_lists_opens_cleans_and_reaps_ad_hoc_workdirs(tmp_path: Path) -> None:
    clock = Clock(1_800_000_000.0)
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    host.storage._clock = clock
    try:
        old_ts = clock.now - (SPACE_WORK_DIR_KEPT_DAYS + 5) * 86400.0
        recent_ts = clock.now - 3600.0

        # 1. Idle expired ad-hoc workdir linked to a closed session.
        idle_sess = await host.ledger.create_session(
            lanlan_name="Xiao8",
            kind="single",
            project=DEFAULT_PROJECT,
            runtime="builtin",
            status="closed",
            title="Old receipts",
        )
        idle_dir = host.paths.ad_hoc_work_dir("cid-idle", "Old receipts", created_at=old_ts)
        idle_dir.mkdir(parents=True, exist_ok=True)
        idle_file = idle_dir / "old.txt"
        idle_file.write_text("a" * 512, encoding="utf-8")
        os.utime(idle_file, (old_ts, old_ts))
        os.utime(idle_dir, (old_ts, old_ts))
        await host.ledger.update_session(
            idle_sess.id,
            workdir=str(idle_dir),
            status="closed",
            last_active_at=old_ts,
        )

        # 2. Running ad-hoc workdir (must be refused by manual clean and auto reap).
        busy_sess = await host.ledger.create_session(
            lanlan_name="Xiao8",
            kind="single",
            project=DEFAULT_PROJECT,
            runtime="builtin",
            status="running",
            title="Active job",
        )
        busy_dir = host.paths.ad_hoc_work_dir("cid-busy", "Active job", created_at=old_ts)
        busy_dir.mkdir(parents=True, exist_ok=True)
        busy_file = busy_dir / "active.txt"
        busy_file.write_text("b" * 256, encoding="utf-8")
        os.utime(busy_file, (old_ts, old_ts))
        os.utime(busy_dir, (old_ts, old_ts))
        await host.ledger.update_session(
            busy_sess.id,
            workdir=str(busy_dir),
            status="running",
            last_active_at=old_ts,
        )

        # 3. Fresh ad-hoc workdir (manually cleanable, but spared by auto reap due to recent mtime).
        fresh_dir = host.paths.ad_hoc_work_dir("cid-fresh", "Fresh notes", created_at=recent_ts)
        fresh_dir.mkdir(parents=True, exist_ok=True)
        fresh_file = fresh_dir / "new.txt"
        fresh_file.write_text("c" * 128, encoding="utf-8")
        os.utime(fresh_file, (recent_ts, recent_ts))
        os.utime(fresh_dir, (recent_ts, recent_ts))

        idle_id = format_work_dir_id("task", DEFAULT_PROJECT, idle_dir.name)
        busy_id = format_work_dir_id("task", DEFAULT_PROJECT, busy_dir.name)
        fresh_id = format_work_dir_id("task", DEFAULT_PROJECT, fresh_dir.name)

        # Overview lists all three with accurate status, title, and reclaimable accounting.
        summary = await host.storage.overview()
        by_id = {item["id"]: item for item in summary["work_dirs"]}
        assert idle_id in by_id
        assert busy_id in by_id
        assert fresh_id in by_id
        assert by_id[idle_id]["scope"] == "task"
        assert by_id[idle_id]["project"] == DEFAULT_PROJECT
        assert by_id[idle_id]["title"] == "Old receipts"
        assert by_id[idle_id]["can_clean"] is True
        assert by_id[idle_id]["stale"] is True
        assert by_id[busy_id]["in_use"] is True
        assert by_id[busy_id]["can_clean"] is False
        assert by_id[fresh_id]["can_clean"] is True

        # resolve_open_path resolves task:<dir> safely.
        assert await host.storage.resolve_open_path("work_dir", idle_id) == idle_dir

        # Automatic reap (two-round cutoff confirmation) removes only expired idle dir, sparing busy & fresh.
        await host.storage.reap_work_dirs(clock.now, await host.space.read_state())
        clock.now += SPACE_UPKEEP_INTERVAL_SECONDS + 10.0
        await host.storage.reap_work_dirs(clock.now, await host.space.read_state())
        assert not idle_dir.exists()
        assert busy_dir.is_dir()
        assert fresh_dir.is_dir()
        assert host.paths.ad_hoc_tasks_root().is_dir()

        # Manual cleanup removes fresh dir and refuses busy dir with code="in_use".
        res = await host.storage.clean_work_dirs([fresh_id, busy_id])
        assert res["cleaned"] == [fresh_id]
        assert res["freed_bytes"] == 128
        assert res["failed"] == [{"id": busy_id, "code": "in_use"}]
        assert not fresh_dir.exists()
        assert busy_dir.is_dir()
    finally:
        await host.shutdown()


async def test_coderabbit_round2_dialogue_and_storage_regressions(tmp_path: Path) -> None:
    clock = Clock(1_800_000_000.0)
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    host.ledger._clock = clock
    host.storage._clock = clock
    try:
        # 1. ad_hoc_work_dir produces distinct dirs for different commission IDs on same day/title.
        d1 = host.paths.ad_hoc_work_dir("cid-001", "Daily sync", created_at=clock.now)
        d2 = host.paths.ad_hoc_work_dir("cid-002", "Daily sync", created_at=clock.now)
        assert d1 != d2

        # 2. Legacy task_agents/dialogue/<session_id>/ layout is counted under transcripts (not other).
        legacy_sess = await host.ledger.create_session(
            lanlan_name="Xiao8", kind="dialogue", project=None, runtime="builtin", status="closed"
        )
        legacy_dir = host.paths.root() / "task_agents" / "dialogue" / legacy_sess.id
        legacy_dir.mkdir(parents=True, exist_ok=True)
        legacy_payload = "L" * 100_000
        (legacy_dir / TRANSCRIPT_NAME).write_text(legacy_payload, encoding="utf-8")
        await host.ledger.update_session(
            legacy_sess.id,
            session_dir=str(legacy_dir),
            workdir=str(legacy_dir / "work"),
            status="closed",
            last_active_at=clock.now - SPACE_TRANSCRIPT_KEPT_SECONDS - 3600.0,
        )
        ov = await host.storage.overview()
        cats = {item["key"]: item for item in ov["categories"]}
        assert cats["transcripts"]["bytes"] >= len(legacy_payload)
        assert ov["transcripts"]["expired_count"] == 1
        assert ov["transcripts"]["expired_bytes"] == len(legacy_payload)
        assert cats["other"]["bytes"] < len(legacy_payload)

        # 3. _workdir_of keeps old ad-hoc workdir when storage settings changed and session stayed put,
        #    and relocates ONLY when session_dir actually moved to the new root.
        from types import SimpleNamespace

        old_root = tmp_path / "old_root"
        new_root = host.paths.root()
        old_sess_dir = old_root / "task_agents" / "projects" / DEFAULT_PROJECT / "sessions" / "s-move"
        old_ad_hoc = old_root / "workspaces" / "_default" / "tasks" / "20261203-job--cid1"
        comm_stub = SimpleNamespace(
            id="cid1",
            project=DEFAULT_PROJECT,
            workdir=str(old_ad_hoc),
            session_dir=str(old_sess_dir),
        )
        # Session stayed at old_sess_dir -> keep old_ad_hoc unchanged!
        assert host.task_agents._workdir_of(comm_stub, old_sess_dir) == old_ad_hoc
        # Session migrated to new_root -> relocate ad-hoc dir under new_root!
        new_sess_dir = new_root / "task_agents" / "projects" / DEFAULT_PROJECT / "sessions" / "s-move"
        assert host.task_agents._workdir_of(comm_stub, new_sess_dir) == (
            new_root / "workspaces" / "_default" / "tasks" / "20261203-job--cid1"
        )

        # 4. record_dialogue_usage uses request_started_at so generation duration does not inflate cache_ttl_low.
        dlg_sess = await host.ledger.create_session(
            lanlan_name="Xiao8", kind="dialogue", project=None, runtime="builtin", status="running"
        )
        t0 = clock.now
        # Req 1 started at t0, finished at t0+1.
        clock.now = t0 + 1.0
        await host.task_agents.record_dialogue_usage(
            dlg_sess.id,
            free=False,
            input_tokens=100,
            output_tokens=20,
            cache_read=0,
            cache_write=5000,
            base_url="https://api.example.com/v1",
            model="claude-ttl-test",
            request_started_at=t0,
        )
        # Req 2 started at t0+201 (200s after req 1 ended), finished at t0+401 (200s generation!).
        clock.now = t0 + 401.0
        await host.task_agents.record_dialogue_usage(
            dlg_sess.id,
            free=False,
            input_tokens=80,
            output_tokens=500,
            cache_read=4800,
            cache_write=0,
            base_url="https://api.example.com/v1",
            model="claude-ttl-test",
            request_started_at=t0 + 201.0,
        )
        ttl_info = await host.model_capabilities.cache_ttl_info(
            "https://api.example.com/v1", "claude-ttl-test"
        )
        low = ttl_info.get("ttl_low")
        assert low is not None and 199.0 <= low <= 201.0, f"expected ~200s lower bound (not 400s), got {ttl_info}"

        # 5. drop_idle_work() mid-turn prevents schedule_dialogue_idle_compact(sid, stops=turn_stops) from re-enabling.
        turn_stops = host.task_agents.claim_dialogue_turn(dlg_sess.id)
        assert host.task_agents._in_use_excluding_clearing(dlg_sess.id) is True
        host.task_agents.drop_idle_work()
        host.task_agents.release_dialogue_turn(dlg_sess.id)
        await host.task_agents.schedule_dialogue_idle_compact(dlg_sess.id, stops=turn_stops)
        assert dlg_sess.id not in host.task_agents._idle_timers
        assert dlg_sess.id in host.task_agents._idle_stopped

        # 6. prefix_changed=True passes gap_seconds=None so prefix changes never tighten cache_ttl_high.
        t_pc = clock.now
        clock.now = t_pc + 1.0
        await host.task_agents.record_dialogue_usage(
            dlg_sess.id,
            free=False,
            input_tokens=100,
            output_tokens=20,
            cache_read=0,
            cache_write=5000,
            base_url="https://api.example.com/v1",
            model="claude-prefix-test",
            request_started_at=t_pc,
        )
        # 250s later, prefix changed -> cache miss must NOT tighten ttl_high!
        clock.now = t_pc + 252.0
        await host.task_agents.record_dialogue_usage(
            dlg_sess.id,
            free=False,
            input_tokens=100,
            output_tokens=20,
            cache_read=0,
            cache_write=5000,
            base_url="https://api.example.com/v1",
            model="claude-prefix-test",
            request_started_at=t_pc + 251.0,
            prefix_changed=True,
        )
        pc_info = await host.model_capabilities.cache_ttl_info("https://api.example.com/v1", "claude-prefix-test")
        assert pc_info.get("ttl_high") is None

        # 7. Ad-hoc workdir referenced by an active project's prior_workdirs is protected from overview/clean/reap.
        old_ts = clock.now - (SPACE_WORK_DIR_KEPT_DAYS + 10) * 86400.0
        prior_dir = host.paths.ad_hoc_work_dir("cid-prior", "Promoted artifacts", created_at=old_ts)
        prior_dir.mkdir(parents=True, exist_ok=True)
        prior_file = prior_dir / "keep.bin"
        prior_file.write_text("P" * 512, encoding="utf-8")
        os.utime(prior_file, (old_ts, old_ts))
        os.utime(prior_dir, (old_ts, old_ts))
        await host.space.open_project("PriorHolder")
        await host.space.record_prior_workdirs("PriorHolder", [str(prior_dir)])

        prior_id = format_work_dir_id("task", DEFAULT_PROJECT, prior_dir.name)
        ov_prior = await host.storage.overview()
        prior_item = next(item for item in ov_prior["work_dirs"] if item["id"] == prior_id)
        assert prior_item["referenced_by_project"] is True
        assert prior_item["can_clean"] is False

        clean_res = await host.storage.clean_work_dirs([prior_id])
        assert clean_res["cleaned"] == [] and clean_res["failed"] == [{"id": prior_id, "code": "in_use"}]
        await host.storage.reap_work_dirs(clock.now, await host.space.read_state())
        clock.now += SPACE_UPKEEP_INTERVAL_SECONDS + 10.0
        await host.storage.reap_work_dirs(clock.now, await host.space.read_state())
        assert prior_dir.is_dir() and prior_file.is_file()

        # 8. _remember_session_topic enforces bounded LRU size (_LAST_REQUESTS_KEPT).
        from nekopower.host.task_agents.types import _LAST_REQUESTS_KEPT

        for i in range(_LAST_REQUESTS_KEPT + 10):
            host.task_agents._remember_session_topic(f"s-lru-{i}", "topic-a")
        assert len(host.task_agents._session_topics) == _LAST_REQUESTS_KEPT
        assert "s-lru-0" not in host.task_agents._session_topics
        assert f"s-lru-{_LAST_REQUESTS_KEPT + 9}" in host.task_agents._session_topics

        # 9. Summary usage (count_request=False) MUST NOT pollute dialogue cache-TTL learning.
        t_sum = clock.now
        clock.now = t_sum + 1.0
        await host.task_agents.record_dialogue_usage(
            dlg_sess.id,
            free=False,
            input_tokens=100,
            output_tokens=20,
            cache_read=0,
            cache_write=5000,
            base_url="https://api.example.com/v1",
            model="claude-summary-skip-test",
            request_started_at=t_sum,
        )
        # Slow foreground compaction summary (600s later) reports cache_read with count_request=False.
        clock.now = t_sum + 601.0
        await host.task_agents.record_dialogue_usage(
            dlg_sess.id,
            free=False,
            input_tokens=50,
            output_tokens=100,
            cache_read=4800,
            cache_write=0,
            count_request=False,
            base_url="https://api.example.com/v1",
            model="claude-summary-skip-test",
        )
        sum_info = await host.model_capabilities.cache_ttl_info(
            "https://api.example.com/v1", "claude-summary-skip-test"
        )
        assert sum_info.get("ttl_low") is None

        # 10. _find_eligible_call_evidence filters ineligible kinds/targets before LIMIT 32.
        from nekopower.host import call_audit

        c_many, _ = await host.ledger.create(
            lanlan_name="Xiao8",
            title="Many internal calls",
            dispatch_text="poll helpers",
            source="dispatch",
            route="task_agent",
        )
        cid_many = c_many.id
        async with call_audit.call(host.ledger, cid_many, "plugin", "billing:get_quota"):
            pass
        for idx in range(35):
            async with call_audit.call(host.ledger, cid_many, "session_action", f"list_sessions:{idx}"):
                pass
        async with call_audit.call(host.ledger, cid_many, "device", "builtin:keyboard_mouse:click"):
            pass
        found_ev = await host.task_agents._find_eligible_call_evidence(cid_many)
        assert found_ev is not None and found_ev[0] == "plugin" and found_ev[1] == "billing:get_quota"
    finally:
        await host.shutdown()


async def test_dialogue_turn_waits_for_existing_cleanup_hold_before_opening_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An active SpaceKeeper hold_files(_clearing) must finish before a dialogue turn opens the runtime."""
    clock = Clock(1_800_000_000.0)
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    host.ledger._clock = clock
    monkeypatch.setattr(settings, "DIALOGUE_TURN_MIN_TIMEOUT_SECONDS", 0.1)
    try:
        # 1. Create a closed bound dialogue session with an existing transcript on disk.
        _binding, sess, _created = await host.ledger.bind_channel_session(
            "Xiao8", "main", "main", runtime_set="builtin", title="main:main", duty="dialogue"
        )
        slug = host.paths.dialogue_channel_slug("Xiao8", "main", "main")
        sdir = host.paths.dialogue_session_dir(sess.id, channel_slug=slug)
        wdir = sdir / "work"
        sdir.mkdir(parents=True, exist_ok=True)
        wdir.mkdir(parents=True, exist_ok=True)
        transcript = sdir / TRANSCRIPT_NAME
        transcript.write_text('{"role":"user","content":"old"}\n', encoding="utf-8")
        await host.ledger.update_session(
            sess.id,
            session_dir=str(sdir),
            workdir=str(wdir),
            status="closed",
            last_active_at=clock.now - SPACE_TRANSCRIPT_KEPT_SECONDS - 3600.0,
        )

        # Simulate SpaceKeeper._clean_one_result acquiring hold_files(sess.id) BEFORE the turn arrives.
        assert host.task_agents.hold_files(sess.id) is True

        # Start claim + stop_dialogue_compacting concurrently (exact ChannelService entry sequence).
        turn_stops = host.task_agents.claim_dialogue_turn(sess.id)
        assert isinstance(turn_stops, int)
        # While claimed, a second hold_files attempt MUST be rejected.
        assert host.task_agents.hold_files(sess.id) is False

        wait_task = asyncio.create_task(host.task_agents.stop_dialogue_compacting(sess.id))
        await asyncio.sleep(0.05)
        assert not wait_task.done(), "stop_dialogue_compacting must wait until active _clearing hold finishes"

        # Finish the cleanup: remove transcript, mark session cleared, and release_files.
        transcript.unlink()
        await host.ledger.mark_session_cleared(sess.id)
        host.task_agents.release_files(sess.id)

        assert await asyncio.wait_for(wait_task, timeout=2.0) is True
        # While still claimed by the dialogue turn, no new cleanup hold can sneak in.
        assert host.task_agents.hold_files(sess.id) is False
        host.task_agents.release_dialogue_turn(sess.id)

        # 2. Verify full ChannelService.run_turn blocks until _clearing releases and never runs before cleanup.
        from nekopower.runtime.protocol import ModelConfig

        async def _fake_resolve_model(*_args: Any, **_kwargs: Any) -> tuple[Any, bool, dict[str, Any]]:
            return ModelConfig(model="fake-m", base_url="http://127.0.0.1:1/v1", api_key="k"), False, {}

        async def _fake_quota(*_args: Any, **_kwargs: Any) -> tuple[bool, str]:
            return True, ""

        opened_at: list[float] = []
        cleaned_at: list[float] = []

        class _FakeRuntime:
            async def start(self, spec: Any) -> None:
                opened_at.append(time.monotonic())
                assert Path(spec.session_dir).is_dir()
                assert Path(spec.workdir).is_dir()
                listener = host.task_agents._dialogue_listeners.get(spec.session_id)
                assert listener is not None
                listener({"type": "started"})

            async def prompt(self, session_id: str, text: str, **_kw: Any) -> None:
                listener = host.task_agents._dialogue_listeners.get(session_id)
                assert listener is not None
                listener({"type": "ended", "text": "clean-reply", "stop_reason": "stop"})

            async def abort(self, session_id: str) -> None:
                return None

            async def close(self, session_id: str) -> None:
                return None

        host.task_agents.resolve_dialogue_model = _fake_resolve_model  # type: ignore[method-assign]
        host.task_agents.check_dialogue_quota = _fake_quota  # type: ignore[method-assign]
        host.task_agents.dialogue_runtime = lambda: _FakeRuntime()  # type: ignore[method-assign]

        # Re-acquire cleanup hold and run full ChannelService.run_dialogue_turn concurrently.
        # Wrap stop_dialogue_compacting with an asyncio.Event so we deterministically verify
        # the turn actually entered the clearing wait before releasing the hold.
        entered_wait = asyncio.Event()
        orig_stop_compacting = host.task_agents.stop_dialogue_compacting

        async def _tracked_stop_compacting(sid: str) -> bool:
            entered_wait.set()
            return await orig_stop_compacting(sid)

        host.task_agents.stop_dialogue_compacting = _tracked_stop_compacting  # type: ignore[method-assign]
        assert host.task_agents.hold_files(sess.id) is True
        turn_task = asyncio.create_task(
            host.channels.run_dialogue_turn(
                lanlan_name="Xiao8",
                channel_kind="main",
                session_key="main",
                prompt_text="hi after clean",
                timeout_seconds=5.0,
            )
        )
        await asyncio.wait_for(entered_wait.wait(), timeout=2.0)
        await asyncio.sleep(0.02)
        assert not turn_task.done()
        assert opened_at == [], "runtime.start MUST NOT run while cleanup holds _clearing"
        # Simulate cleaner removing session_dir & marking cleared before releasing hold.
        shutil.rmtree(sdir)
        await host.ledger.mark_session_cleared(sess.id)
        cleaned_at.append(time.monotonic())
        host.task_agents.release_files(sess.id)

        result = await asyncio.wait_for(turn_task, timeout=5.0)
        assert result.ok is True and result.text == "clean-reply"
        assert len(opened_at) == 1 and opened_at[0] >= cleaned_at[0]
        final_sess = await host.ledger.get_session(sess.id)
        assert final_sess is not None and final_sess.status == "closed"

        # 3. If cleanup hold outlives timeout_seconds, turn times out cleanly without opening runtime.
        opened_at.clear()
        assert host.task_agents.hold_files(sess.id) is True
        try:
            timed_out = await host.channels.run_dialogue_turn(
                lanlan_name="Xiao8",
                channel_kind="main",
                session_key="main",
                prompt_text="hi during stuck clean",
                timeout_seconds=0.25,
            )
            assert timed_out.ok is False and timed_out.reason == "timeout"
            assert opened_at == []
            assert sess.id not in host.task_agents._dialogue_active
        finally:
            host.task_agents.release_files(sess.id)
    finally:
        await host.shutdown()


async def test_coderabbit_round2_storage_keeper_and_task_agent_regressions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover CR Round 2 fixes in storage.py, space_keeper.py, and task_agents."""
    clock = Clock(1_800_000_000.0)
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    host.ledger._clock = clock
    host.storage._clock = clock
    host.space_keeper._clock = clock
    try:
        # 1. Orphan fresh ad-hoc workdir MUST NOT be marked stale while still can_clean=True.
        fresh_orphan = host.paths.ad_hoc_work_dir("cid-fresh-orphan", "Fresh orphan", created_at=clock.now)
        fresh_orphan.mkdir(parents=True, exist_ok=True)
        fresh_orphan_f = fresh_orphan / "a.txt"
        fresh_orphan_f.write_text("hello", encoding="utf-8")
        os.utime(fresh_orphan_f, (clock.now - 60.0, clock.now - 60.0))
        os.utime(fresh_orphan, (clock.now - 60.0, clock.now - 60.0))
        ov1 = await host.storage.overview()
        orphan_item = next(
            i for i in ov1["work_dirs"] if i["id"] == format_work_dir_id("task", DEFAULT_PROJECT, fresh_orphan.name)
        )
        assert orphan_item["can_clean"] is True
        assert orphan_item["stale"] is False

        # 2. Relocated ad-hoc workdir (manual data-root move): session still matches effective path so
        #    recent session activity protects old-mtime files from automatic reap.
        old_file_ts = clock.now - (SPACE_WORK_DIR_KEPT_DAYS + 10) * 86400.0
        relocated_sess = await host.ledger.create_session(
            lanlan_name="Xiao8",
            kind="single",
            project=DEFAULT_PROJECT,
            runtime="builtin",
            status="closed",
            title="Moved root job",
        )
        old_root = tmp_path / "old_moved_root"
        new_root = host.paths.root()
        old_sdir = old_root / "task_agents" / "projects" / DEFAULT_PROJECT / "sessions" / relocated_sess.id
        new_sdir = new_root / "task_agents" / "projects" / DEFAULT_PROJECT / "sessions" / relocated_sess.id
        new_sdir.mkdir(parents=True, exist_ok=True)
        (new_sdir / TRANSCRIPT_NAME).write_text('{"role":"user","content":"ok"}\n', encoding="utf-8")
        old_ad_hoc = old_root / "workspaces" / "_default" / "tasks" / "20261203-moved--cidm1"
        new_ad_hoc = new_root / "workspaces" / "_default" / "tasks" / "20261203-moved--cidm1"
        new_ad_hoc.mkdir(parents=True, exist_ok=True)
        old_f = new_ad_hoc / "artifact.txt"
        old_f.write_text("keep me", encoding="utf-8")
        os.utime(old_f, (old_file_ts, old_file_ts))
        os.utime(new_ad_hoc, (old_file_ts, old_file_ts))
        await host.ledger.update_session(
            relocated_sess.id,
            session_dir=str(old_sdir),
            workdir=str(old_ad_hoc),
            status="closed",
            last_active_at=clock.now - 60.0,
        )
        await host.storage.reap_work_dirs(clock.now, await host.space.read_state())
        clock.now += SPACE_UPKEEP_INTERVAL_SECONDS + 10.0
        await host.storage.reap_work_dirs(clock.now, await host.space.read_state())
        assert new_ad_hoc.is_dir() and old_f.is_file()

        # 3. clean_inactive_outputs_now cleans new dialogue layout outputs/ AND clean_transcripts("expired")
        #    cleans legacy task_agents/dialogue/<session_id>/ in place.
        dlg_new = await host.ledger.create_session(
            lanlan_name="Xiao8", kind="dialogue", project=None, runtime="builtin", status="closed"
        )
        dlg_new_dir = host.paths.dialogue_session_dir(dlg_new.id, channel_slug="main")
        (dlg_new_dir / "outputs").mkdir(parents=True, exist_ok=True)
        (dlg_new_dir / "outputs" / "spill.txt").write_text("S" * 4096, encoding="utf-8")
        await host.ledger.update_session(
            dlg_new.id,
            session_dir=str(dlg_new_dir),
            workdir=str(dlg_new_dir / "work"),
            status="closed",
            last_active_at=clock.now - 3600.0,
        )
        out_clean = await host.space_keeper.clean_inactive_outputs_now()
        assert out_clean["cleaned"] >= 1
        assert not (dlg_new_dir / "outputs").exists()

        dlg_leg = await host.ledger.create_session(
            lanlan_name="Xiao8", kind="dialogue", project=None, runtime="builtin", status="closed"
        )
        dlg_leg_dir = host.paths.root() / "task_agents" / "dialogue" / dlg_leg.id
        dlg_leg_dir.mkdir(parents=True, exist_ok=True)
        (dlg_leg_dir / TRANSCRIPT_NAME).write_text("L" * 2048, encoding="utf-8")
        await host.ledger.update_session(
            dlg_leg.id,
            session_dir=str(dlg_leg_dir),
            workdir=str(dlg_leg_dir / "work"),
            status="closed",
            last_active_at=clock.now - SPACE_TRANSCRIPT_KEPT_SECONDS - 3600.0,
        )
        exp_clean = await host.storage.clean_transcripts("expired")
        assert exp_clean["cleaned"] >= 1
        assert not (dlg_leg_dir / TRANSCRIPT_NAME).exists()

        # 4. record_dialogue_usage commits ledger add_usage BEFORE awaiting _observe_prompt_cache_ttl.
        call_order: list[str] = []
        orig_add_usage = host.ledger.add_usage
        orig_observe = host.task_agents._observe_prompt_cache_ttl

        async def _rec_add_usage(*args: Any, **kwargs: Any) -> Any:
            call_order.append("add_usage")
            return await orig_add_usage(*args, **kwargs)

        async def _rec_observe(*args: Any, **kwargs: Any) -> Any:
            call_order.append("observe_ttl")
            return await orig_observe(*args, **kwargs)

        monkeypatch.setattr(host.ledger, "add_usage", _rec_add_usage)
        monkeypatch.setattr(host.task_agents, "_observe_prompt_cache_ttl", _rec_observe)
        await host.task_agents.record_dialogue_usage(
            dlg_new.id,
            free=False,
            input_tokens=10,
            output_tokens=5,
            base_url="https://api.example.com/v1",
            model="order-check-model",
        )
        assert call_order == ["add_usage", "observe_ttl"]

        # 5. _resolve_stray_topic_for_commission degrades gracefully on ledger.get failure for continues.
        from types import SimpleNamespace

        async def _boom_get(_cid: str) -> Any:
            raise OSError("transient db busy")

        monkeypatch.setattr(host.ledger, "get", _boom_get)
        stub_comm = SimpleNamespace(
            id="c-cont",
            project=None,
            session_id="s-cont-new",
            continues="c-prev",
            dispatch_text="nothing",
            user_text="nothing",
        )
        assert await host.task_agents._resolve_stray_topic_for_commission(stub_comm) is None
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_reopen_detects_prefix_change_and_storage_relocates_project_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover Codex R9 (dialogue reopen prefix_changed) and CodeRabbit R3 (relocated project workdirs)."""
    from nekopower.runtime.protocol import ModelConfig

    clock = Clock(1_800_000_000.0)
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    host.ledger._clock = clock
    host.storage._clock = clock
    host.space_keeper._clock = clock
    try:
        recorded_prefix_flags: list[bool] = []
        orig_record_usage = host.task_agents.record_dialogue_usage

        async def _capture_usage(*args: Any, **kwargs: Any) -> bool:
            recorded_prefix_flags.append(bool(kwargs.get("prefix_changed")))
            return await orig_record_usage(*args, **kwargs)

        monkeypatch.setattr(host.task_agents, "record_dialogue_usage", _capture_usage)

        class _MultiReqRuntime:
            def __init__(self) -> None:
                self._started: set[str] = set()

            async def start(self, spec: Any) -> None:
                self._started.add(spec.session_id)
                listener = host.task_agents._dialogue_listeners.get(spec.session_id)
                if listener is not None:
                    listener({"type": "started"})

            async def prompt(self, session_id: str, text: str, **kwargs: Any) -> None:
                listener = host.task_agents._dialogue_listeners.get(session_id)
                if listener is not None:
                    # First request of a newly reopened RuntimeSession always reports prefix_changed=False.
                    listener(
                        {
                            "type": "usage",
                            "input": 200,
                            "output": 40,
                            "cache_read": 0,
                            "cache_write": 200,
                            "request_started_at": clock.now,
                            "prefix_changed": False,
                        }
                    )
                    # Second request within the same turn must not inherit the reopen flag.
                    listener(
                        {
                            "type": "usage",
                            "input": 220,
                            "output": 20,
                            "cache_read": 200,
                            "cache_write": 20,
                            "request_started_at": clock.now + 1.0,
                            "prefix_changed": False,
                        }
                    )
                    listener({"type": "ended", "text": "ok", "stop_reason": "stop"})

            async def close(self, session_id: str) -> None:
                self._started.discard(session_id)

            async def abort(self, session_id: str) -> None:
                pass

        async def _fake_model(*_a: Any, **_kw: Any) -> tuple[Any, bool, dict[str, Any]]:
            return (
                ModelConfig(
                    model="reopen-prefix-model",
                    base_url="https://api.example.com/v1",
                    api_key="test-key",
                ),
                False,
                {},
            )

        async def _fake_quota(*_a: Any, **_kw: Any) -> tuple[bool, str]:
            return True, ""

        host.task_agents.resolve_dialogue_model = _fake_model  # type: ignore[method-assign]
        host.task_agents.check_dialogue_quota = _fake_quota  # type: ignore[method-assign]
        host.task_agents.dialogue_runtime = lambda: _MultiReqRuntime()  # type: ignore[method-assign]

        # Turn 1: initial prefix established -> [False, False]
        res1 = await host.channels.run_dialogue_turn(
            lanlan_name="Xiao8",
            prompt_text="hi 1",
            system_context="Context version A",
            timeout_seconds=10.0,
        )
        assert res1.ok is True
        clock.now += 60.0

        # Turn 2: same system_context across runtime reopen -> [False, False]
        res2 = await host.channels.run_dialogue_turn(
            lanlan_name="Xiao8",
            prompt_text="hi 2",
            system_context="Context version A",
            timeout_seconds=10.0,
        )
        assert res2.ok is True
        clock.now += 300.0

        # Turn 3: changed system_context across runtime reopen -> first req MUST be True, second False!
        res3 = await host.channels.run_dialogue_turn(
            lanlan_name="Xiao8",
            prompt_text="hi 3",
            system_context="Context version B (changed)",
            timeout_seconds=10.0,
        )
        assert res3.ok is True
        assert recorded_prefix_flags == [False, False, False, False, True, False]

        # Data-root relocation: active project referencing old data root's workspaces/_default/tasks/<slug>
        # must still protect the relocated directory under the current data root from auto-reap,
        # while a same-age unreferenced control directory IS actually deleted by reap_work_dirs().
        relocated_dir = host.paths.ad_hoc_work_dir("cid-reloc", "Keep me", created_at=clock.now)
        relocated_dir.mkdir(parents=True, exist_ok=True)
        keep_file = relocated_dir / "artifact.txt"
        keep_file.write_text("important\n", encoding="utf-8")
        old_mtime = clock.now - 90 * 86400
        os.utime(keep_file, (old_mtime, old_mtime))
        os.utime(relocated_dir, (old_mtime, old_mtime))

        control_dir = host.paths.ad_hoc_work_dir("cid-reap", "Drop me", created_at=clock.now)
        control_dir.mkdir(parents=True, exist_ok=True)
        control_file = control_dir / "old.txt"
        control_file.write_text("disposable\n", encoding="utf-8")
        os.utime(control_file, (old_mtime, old_mtime))
        os.utime(control_dir, (old_mtime, old_mtime))

        old_root_path = str(
            Path("Z:/migrated_old_root/nekopower/workspaces/_default/tasks") / relocated_dir.name
        )
        await host.space.touch_project("MigratedProj")
        await host.space.record_prior_workdirs("MigratedProj", [old_root_path])

        await host.storage.settings.put(auto_clean_work_dirs=True, work_dir_kept_days=7)
        ov = await host.storage.overview()
        ad_hoc_item = next(
            i for i in ov["work_dirs"] if i["id"] == format_work_dir_id("task", DEFAULT_PROJECT, relocated_dir.name)
        )
        assert ad_hoc_item["referenced_by_project"] is True
        assert ad_hoc_item["can_clean"] is False

        # Two upkeep intervals are required for _confirmed_cutoff() to arm and execute deletion.
        await host.storage.reap_work_dirs(clock.now, await host.space.read_state())
        clock.now += SPACE_UPKEEP_INTERVAL_SECONDS + 10.0
        await host.storage.reap_work_dirs(clock.now, await host.space.read_state())
        assert not control_dir.exists(), "same-age unreferenced ad-hoc dir must be reaped to prove deletion ran"
        assert keep_file.is_file(), "relocated project prior_workdirs reference must protect ad-hoc dir from reaping"

        # If a dialogue turn fails before ledger_marked_running (after claim_dialogue_turn),
        # releasing the claim must still re-schedule idle compaction when no compaction is running.
        rescheduled: list[str] = []
        orig_schedule = host.task_agents.schedule_dialogue_idle_compact

        async def _track_schedule(sid: str, **kwargs: Any) -> None:
            rescheduled.append(sid)
            await orig_schedule(sid, **kwargs)

        monkeypatch.setattr(host.task_agents, "schedule_dialogue_idle_compact", _track_schedule)
        orig_update_sess = host.ledger.update_session

        async def _fail_running(sid: str, **fields: Any) -> Any:
            if fields.get("status") == "running":
                raise OSError("transient sqlite busy")
            return await orig_update_sess(sid, **fields)

        monkeypatch.setattr(host.ledger, "update_session", _fail_running)
        failed_res = await host.channels.run_dialogue_turn(
            lanlan_name="Xiao8",
            prompt_text="fail before running",
            system_context="Context version B (changed)",
            timeout_seconds=10.0,
        )
        assert failed_res.ok is False
        assert rescheduled, "failed turn before ledger_marked_running must re-schedule idle compaction"
    finally:
        await host.shutdown()





