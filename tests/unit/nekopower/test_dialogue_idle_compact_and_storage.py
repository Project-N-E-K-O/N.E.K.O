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
from pathlib import Path
from typing import Any

import pytest

from config import nekopower_settings as settings
from config.nekopower_settings import SPACE_TRANSCRIPT_KEPT_SECONDS, SPACE_UPKEEP_INTERVAL_SECONDS
from nekopower.host.paths import HostPaths, SYSTEM_SNAPSHOT_NAME, TRANSCRIPT_NAME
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
        assert sess.id in closed_ids
        after = await host.ledger.get_session(sess.id)
        assert after is not None and after.status == "closed"
    finally:
        await host.shutdown()
