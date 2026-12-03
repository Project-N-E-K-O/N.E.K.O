# -*- coding: utf-8 -*-
"""Unit tests for P2-4: read-only side-ask fork and Goal cold-restore deferral & no-progress auto-block."""

from __future__ import annotations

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
