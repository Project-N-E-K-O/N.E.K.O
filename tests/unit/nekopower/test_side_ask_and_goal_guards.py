# -*- coding: utf-8 -*-
"""Unit tests for P2-4: read-only side-ask fork and Goal cold-restore deferral & no-progress auto-block."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from config.prompts.prompts_nekopower import SIDE_CONVERSATION_BOUNDARY
from nekopower.runtime.guards import GoalNoProgressGuard, next_goal_round
from nekopower.runtime.loop.messages import AssistantMessage, TextContent, UserMessage
from nekopower.runtime.loop.session import CustomEntry, MessageEntry
from nekopower.runtime.loop.session.jsonl import entry_to_json_line
from nekopower.runtime.tools.goal import GOAL_NAMESPACE, GoalState
from nekopower.runtime.transcript_io import (
    TRANSCRIPT_ARCHIVE_FILE as TRANSCRIPT_ARCHIVE_NAME,
    TRANSCRIPT_FILE as TRANSCRIPT_NAME,
    compress_transcript,
)
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host
from tests.unit.nekopower.plugin_server_fake import FakePluginServer


def test_goal_cold_restore_sets_deferred_and_blocks_auto_continuation():
    """Restoring an active goal from disk disarms and defers it until cleared by human input or resume."""
    state = GoalState(default_rounds=5, max_rounds=10)
    goal = state.create("finish quarterly migration")
    assert goal.phase == "active"
    assert goal.activation == "armed"
    assert goal.deferred is False
    saved = state.to_json()

    restored = GoalState(default_rounds=5, max_rounds=10)
    restored.restore(saved)
    assert restored.current is not None
    assert restored.current.phase == "active"
    assert restored.current.activation == "disarmed"
    assert restored.current.deferred is True
    assert restored.view()["goal"]["deferred"] is True
    assert next_goal_round(restored) is None

    # Even if activation is toggled while still deferred, next_goal_round refuses to run.
    restored.current.activation = "armed"
    assert next_goal_round(restored) is None

    # Explicit deferral clear / resume lifts the cold-restart gate.
    assert restored.clear_deferral() is True
    assert restored.current.deferred is False
    assert "deferred" not in restored.view()["goal"]
    next_round = next_goal_round(restored)
    assert next_round is not None


def test_goal_no_progress_guard_trips_on_empty_and_varying_all_error_rounds():
    """GoalNoProgressGuard blocks after 3 consecutive empty rounds or 3 rounds of 100% tool errors."""
    guard = GoalNoProgressGuard(limit=3)

    # 3 consecutive empty (zero-tool) rounds trip the brake.
    assert guard.observe_round(tool_calls_count=0, all_tools_errored=False) is False
    assert guard.observe_round(tool_calls_count=0, all_tools_errored=False) is False
    assert guard.observe_round(tool_calls_count=0, all_tools_errored=False) is True
    assert guard.last_reason == "empty_rounds"

    # A round with at least one successful tool resets the streak.
    assert guard.observe_round(tool_calls_count=2, all_tools_errored=False) is False
    assert guard.streak == 0

    # 3 consecutive all-error rounds with varying or empty error signatures STILL trip the brake.
    assert guard.observe_round(tool_calls_count=1, all_tools_errored=True, error_signature="err-t1") is False
    assert guard.observe_round(tool_calls_count=1, all_tools_errored=True, error_signature="err-t2") is False
    assert guard.observe_round(tool_calls_count=1, all_tools_errored=True, error_signature="") is True
    assert guard.last_reason == "all_tools_failed"


class _CapturingFakeModel:
    """Fake runtime model capturing tool definitions & messages for side-ask assertions."""

    def __init__(self, reply_text: str) -> None:
        self.reply_text = reply_text
        self.calls: list[dict[str, Any]] = []

    async def stream_response(self, *, system, messages, tools, **_kwargs):
        from nekopower.runtime.loop.provider_events import (
            AssistantDoneEvent,
            AssistantStartEvent,
            TextDeltaEvent,
        )

        self.calls.append(
            {
                "system": system,
                "messages": list(messages),
                "tool_names": [t.name for t in (tools or [])],
            }
        )
        msg = AssistantMessage(
            content=[TextContent(text=self.reply_text)],
            stop_reason="stop",
        )
        yield AssistantStartEvent(partial=msg)
        yield TextDeltaEvent(content_index=0, delta=self.reply_text, partial=msg)
        yield AssistantDoneEvent(reason="stop", message=msg)

    async def complete(self, **kwargs):
        return AssistantMessage(content=[TextContent(text=self.reply_text)], stop_reason="stop")


@pytest.mark.asyncio
async def test_side_ask_readonly_fork_reads_archived_session_without_mutation(monkeypatch, tmp_path):
    """``side_ask`` forks an idle/compressed session read-only, strips goals/mutating tools, and cleans up."""
    server = FakePluginServer.install(monkeypatch)
    host = make_host(tmp_path, server, decision_llm=FakeDecisionLLM())
    try:
        sess = await host.ledger.create_session(
            kind="project", project="demo", lanlan_name="Lan", workdir=str(tmp_path)
        )
        sess_dir = host.task_agents.session_dir_of(sess)
        sess_dir.mkdir(parents=True, exist_ok=True)

        # Seed parent transcript with history AND an active armed goal, then compress to .jsonl.gz.
        u = MessageEntry(message=UserMessage(content="We chose PostgreSQL 16 for billing."))
        a = MessageEntry(parent_id=u.id, message=AssistantMessage(content="Noted: PostgreSQL 16 for billing."))
        gs = GoalState(default_rounds=5, max_rounds=10)
        gs.create("migrate billing tables")
        g_entry = CustomEntry(parent_id=a.id, namespace=GOAL_NAMESPACE, data=gs.to_json())
        (sess_dir / TRANSCRIPT_NAME).write_text(
            "".join(entry_to_json_line(item) for item in (u, a, g_entry)),
            encoding="utf-8",
        )
        assert compress_transcript(sess_dir) is not None
        archived_path = sess_dir / TRANSCRIPT_ARCHIVE_NAME
        before_bytes = archived_path.read_bytes()

        # 1) Zero-tool side-ask against archived/idle session.
        fake_no_tools = _CapturingFakeModel("You chose PostgreSQL 16 for billing.")
        res1 = await host.task_agents.side_ask(
            sess.id,
            "Which database did we pick?",
            allow_tools=False,
            model_override=fake_no_tools,
        )
        assert res1["mode"] == "readonly_fork"
        assert res1["read_only"] is True
        assert res1["answer"] == "You chose PostgreSQL 16 for billing."
        assert len(fake_no_tools.calls) == 1
        assert fake_no_tools.calls[0]["tool_names"] == []
        last_user_msg = fake_no_tools.calls[0]["messages"][-1]
        assert SIDE_CONVERSATION_BOUNDARY in str(last_user_msg.content)

        # 2) Read-only tools enabled: ONLY read/glob/grep(/read_image), never write/edit/bash/pwsh/subagent/goal.
        fake_ro_tools = _CapturingFakeModel("Checked safely in read-only mode.")
        res2 = await host.task_agents.side_ask(
            sess.id,
            "Double check the config file?",
            allow_tools=True,
            model_override=fake_ro_tools,
        )
        assert res2["answer"] == "Checked safely in read-only mode."
        offered = set(fake_ro_tools.calls[0]["tool_names"])
        assert offered <= {"read", "glob", "grep", "read_image"}
        assert {"read", "glob", "grep"} <= offered
        assert not (offered & {"write", "edit", "bash", "pwsh", "subagent", "goal", "todo_write"})

        # Parent transcript remains untouched and still compressed.
        assert not (sess_dir / TRANSCRIPT_NAME).exists()
        assert archived_path.read_bytes() == before_bytes
    finally:
        await host.shutdown()


class _MeteredUsageFakeModel:
    """Fake runtime model that reports token usage on each response."""

    def __init__(self, replies: list[str], *, input_tokens: int = 120, output_tokens: int = 45) -> None:
        self.replies = list(replies)
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.calls = 0

    async def stream_response(self, *, system, messages, tools, **_kwargs):
        from nekopower.runtime.loop.messages import Usage
        from nekopower.runtime.loop.provider_events import (
            AssistantDoneEvent,
            AssistantStartEvent,
            TextDeltaEvent,
        )

        self.calls += 1
        text = self.replies.pop(0) if self.replies else "ok"
        msg = AssistantMessage(
            content=[TextContent(text=text)],
            stop_reason="stop",
            usage=Usage(input=self.input_tokens, output=self.output_tokens),
        )
        yield AssistantStartEvent(partial=msg)
        yield TextDeltaEvent(content_index=0, delta=text, partial=msg)
        yield AssistantDoneEvent(reason="stop", message=msg)

    async def complete(self, **kwargs):
        return AssistantMessage(content=[TextContent(text="ok")], stop_reason="stop")


@pytest.mark.asyncio
async def test_side_ask_fork_enforces_budget_free_quota_and_records_usage(monkeypatch, tmp_path):
    """Forked ``side_ask`` checks commission usage limit + free quota and bills ``UsageEvent`` into ledger & meter."""
    server = FakePluginServer.install(monkeypatch)
    meter_calls: list[str] = []
    token_meter_calls: list[tuple[str, int, int]] = []
    quota_allowed = [True]

    async def _meter(key: str) -> bool:
        meter_calls.append(key)
        return quota_allowed[0]

    async def _token_meter(key: str, inp: int, out: int) -> bool:
        token_meter_calls.append((key, inp, out))
        return True

    host = make_host(tmp_path, server, decision_llm=FakeDecisionLLM())
    host.task_agents._meter = _meter
    host.task_agents._token_meter = _token_meter
    try:
        sess = await host.ledger.create_session(
            kind="project", project="demo", lanlan_name="Lan", workdir=str(tmp_path)
        )
        commission, _ = await host.ledger.create(
            lanlan_name="Lan",
            title="billing check",
            dispatch_text="billing check",
            source="dispatch",
            route="task_agent",
            session_id=sess.id,
        )
        await host.ledger.transition(commission.id, "working")

        sess_dir = host.task_agents.session_dir_of(sess)
        sess_dir.mkdir(parents=True, exist_ok=True)
        u = MessageEntry(message=UserMessage(content="Track usage carefully."))
        a = MessageEntry(parent_id=u.id, message=AssistantMessage(content="Understood."))
        (sess_dir / TRANSCRIPT_NAME).write_text(
            "".join(entry_to_json_line(item) for item in (u, a)), encoding="utf-8"
        )

        # Force choice.free = True so free quota + token metering paths are exercised.
        from types import SimpleNamespace

        async def _fake_session_model(_kept, *, record: bool = False):
            return SimpleNamespace(
                slot="",
                model="fake-free",
                ident="fake-free",
                config={"model": "fake-free"},
                fallback="",
                tier="",
                free=True,
            )

        monkeypatch.setattr(host.task_agents, "session_model", _fake_session_model)

        # 1) Normal fork records UsageEvent into ledger (both session & commission) and free meters.
        model = _MeteredUsageFakeModel(["Tracked!"], input_tokens=150, output_tokens=50)
        res = await host.task_agents.side_ask(
            sess.id, "Status?", allow_tools=False, model_override=model
        )
        assert res["answer"] == "Tracked!"
        assert len(meter_calls) == 1
        assert token_meter_calls == [(commission.id, 150, 50)]
        standing = await host.ledger.usage_standing(commission.id)
        assert standing is not None
        assert standing.used >= 200
        # And is among the requests the usage page lists, as a question beside the work.
        from nekopower.host.usage_board import UsageBoard

        await asyncio.gather(*host.task_agents._starting)
        [request] = (await UsageBoard(host).requests(1))["requests"]
        assert (request["part"], request["read"], request["written"]) == ("aside", 150, 50)
        assert request["session"]["id"] == sess.id
        # With how long it took and which model answered.
        [row] = [event.payload for event in await host.ledger.events(f"session:{sess.id}") if event.type == "usage"]
        assert isinstance(row["duration_ms"], int) and row["model"] and request["model"] == row["model"]

        # 2) When commission token budget is exhausted, side_ask rejects before calling the model.
        async def _low_limit() -> int:
            return 100

        monkeypatch.setattr(host.task_agents, "_usage_limit", _low_limit)
        model_blocked = _MeteredUsageFakeModel(["Should not run"])
        with pytest.raises(RuntimeError, match="token budget exhausted"):
            await host.task_agents.side_ask(
                sess.id, "Blocked?", allow_tools=False, model_override=model_blocked
            )
        assert model_blocked.calls == 0

        # 3) Lift token limit, deny free quota -> rejects with daily free quota exhausted.
        async def _high_limit() -> int:
            return 100_000

        monkeypatch.setattr(host.task_agents, "_usage_limit", _high_limit)
        quota_allowed[0] = False
        with pytest.raises(RuntimeError, match="daily free quota exhausted"):
            await host.task_agents.side_ask(
                sess.id, "Quota blocked?", allow_tools=False, model_override=model_blocked
            )
        assert model_blocked.calls == 0
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_side_ask_console_rejects_non_bool_allow_tools_and_router_proxy_forwards_console_csrf(monkeypatch):
    """Console API strictly validates ``allow_tools`` as bool; agent_router forwards to ``/console/...`` with CSRF token."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.agent_server.api_console import build_console_router
    from config import AUTOSTART_CSRF_TOKEN
    import main_routers.agent_router as agent_router_mod

    class _DummyHost:
        def __init__(self) -> None:
            self.called = False

        async def side_ask(self, *args, **kwargs):
            self.called = True
            return {"answer": "ok"}

    dummy_host = _DummyHost()

    async def _get_host():
        return dummy_host

    app = FastAPI()
    app.include_router(build_console_router(_get_host, lambda: AUTOSTART_CSRF_TOKEN))
    client = TestClient(app)

    bad_resp = client.post(
        "/console/sessions/sess-1/side_ask",
        json={"question": "hi", "allow_tools": "false"},
        headers={"X-CSRF-Token": AUTOSTART_CSRF_TOKEN},
    )
    assert bad_resp.status_code == 400
    assert dummy_host.called is False

    ok_resp = client.post(
        "/console/sessions/sess-1/side_ask",
        json={"question": "hi", "allow_tools": False},
        headers={"X-CSRF-Token": AUTOSTART_CSRF_TOKEN},
    )
    assert ok_resp.status_code == 200
    assert dummy_host.called is True

    # Verify main_routers/agent_router.py proxy hits /console/sessions/<quoted>/side_ask with X-CSRF-Token.
    captured: dict[str, Any] = {}

    class _FakeResp:
        status_code = 200

        def json(self):
            return {"success": True, "answer": "proxied"}

    class _FakeClient:
        async def post(self, url, *, json=None, headers=None, timeout=None):
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers
            return _FakeResp()

    monkeypatch.setattr(agent_router_mod, "_remote_backend_block", lambda: None)
    monkeypatch.setattr(agent_router_mod, "_get_http_client", lambda: _FakeClient())
    resp = await agent_router_mod.proxy_session_side_ask("sess/with space", {"question": "ping"})
    assert resp.status_code == 200
    assert captured["url"].endswith("/console/sessions/sess%2Fwith%20space/side_ask")
    assert captured["headers"] == {"X-CSRF-Token": AUTOSTART_CSRF_TOKEN}


@pytest.mark.asyncio
async def test_side_ask_relocated_workdir_and_deferred_free_quota_charge(monkeypatch, tmp_path):
    """Side-ask resolves relocated session workdir via ``_workdir_of`` and does not charge free quota if fork fails."""
    from types import SimpleNamespace

    server = FakePluginServer.install(monkeypatch)
    meter_calls: list[str] = []

    async def _meter(key: str) -> bool:
        meter_calls.append(key)
        return True

    host = make_host(tmp_path, server, decision_llm=FakeDecisionLLM())
    host.task_agents._meter = _meter

    async def _fake_session_model(_kept, *, record: bool = False):
        return SimpleNamespace(
            slot="",
            model="fake-free",
            ident="fake-free",
            config={"model": "fake-free"},
            fallback="",
            tier="",
            free=True,
        )

    monkeypatch.setattr(host.task_agents, "session_model", _fake_session_model)
    try:
        # 1) When session has no readable transcript, fork fails BEFORE free meter is charged.
        empty_sess = await host.ledger.create_session(
            kind="project", project="empty-proj", lanlan_name="Lan", workdir=str(tmp_path)
        )
        with pytest.raises(LookupError):
            await host.task_agents.side_ask(empty_sess.id, "Anything yet?", allow_tools=False)
        assert meter_calls == []

        # 1b) Even with a readable transcript, if fork_record itself fails (ForkError), free meter is NOT charged.
        from nekopower.runtime import fork as fork_mod
        from nekopower.runtime.fork import ForkError

        fork_fail_sess = await host.ledger.create_session(
            kind="project", project="fork-fail-proj", lanlan_name="Lan", workdir=str(tmp_path)
        )
        fork_fail_dir = host.task_agents.session_dir_of(fork_fail_sess)
        fork_fail_dir.mkdir(parents=True, exist_ok=True)
        u0 = MessageEntry(message=UserMessage(content="Seed turn."))
        (fork_fail_dir / TRANSCRIPT_NAME).write_text(entry_to_json_line(u0), encoding="utf-8")

        def _boom_fork(_src, _dst):
            raise ForkError("simulated disk full during fork")

        with monkeypatch.context() as mp:
            mp.setattr(fork_mod, "fork_record", _boom_fork)
            with pytest.raises(LookupError, match="simulated disk full during fork"):
                await host.task_agents.side_ask(fork_fail_sess.id, "Will this charge?", allow_tools=False)
        assert meter_calls == []

        # 2) Relocated data folder: kept.workdir points to an old stale path inside old workspace,
        # while session_dir_of points to the new relocated directory.
        old_data = tmp_path / "old-data-root"
        stale_workdir = old_data / "sessions" / "sess-moved" / "work"
        sess = await host.ledger.create_session(
            kind="project", project="moved-proj", lanlan_name="Lan", workdir=str(stale_workdir)
        )
        source_dir = host.task_agents.session_dir_of(sess)
        source_dir.mkdir(parents=True, exist_ok=True)
        u = MessageEntry(message=UserMessage(content="Where is the file?"))
        a = MessageEntry(parent_id=u.id, message=AssistantMessage(content="Right here."))
        (source_dir / TRANSCRIPT_NAME).write_text(
            "".join(entry_to_json_line(item) for item in (u, a)), encoding="utf-8"
        )

        relocated_dir = tmp_path / "relocated-workdir"
        relocated_dir.mkdir()
        monkeypatch.setattr(
            host.task_agents,
            "_workdir_of",
            lambda _kept, _src: str(relocated_dir),
        )

        observed_specs: list[Any] = []
        from nekopower.runtime.session import TaskAgentSession

        real_open = TaskAgentSession.open

        async def _spy_open(spec, callbacks, emit, *, model=None):
            observed_specs.append(spec)
            return await real_open(spec, callbacks, emit, model=model)

        monkeypatch.setattr(TaskAgentSession, "open", staticmethod(_spy_open))

        fake_model = _CapturingFakeModel("Found relocated workdir.")
        res = await host.task_agents.side_ask(
            sess.id, "Check workdir", allow_tools=True, model_override=fake_model
        )
        assert res["answer"] == "Found relocated workdir."
        assert len(observed_specs) == 1
        assert Path(observed_specs[0].workdir) == relocated_dir
        assert len(meter_calls) == 1
    finally:
        await host.shutdown()
