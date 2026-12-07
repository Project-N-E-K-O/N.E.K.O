"""A real runtime child process reports a messenger prompt as taken; a restarted host only continues it.

The dialogue turn runs on the built-in runtime in a child process, with a JSON pipe to the host. This
runs that path for real (no fake runtime), against a local http endpoint standing in for the model:
the child writes the turn's prompt into the session record, tells the host over the pipe, and the host
keeps the marker on the claim's rows. A second host on the same directory then resumes the claim.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from config.prompts.prompts_messenger import CHANNEL_TURN_INTERRUPTED_NOTICE
from nekopower.host.memory_bridge import MemoryBridge
from nekopower.host.service import NekoPowerHost
from tests.unit.nekopower.fake_openai_server import (
    FakeOpenAIServer,
    sse_finish,
    sse_sleep,
    sse_text,
    sse_usage,
)
from tests.unit.nekopower.host_fakes import fake_character_persona
from tests.unit.nekopower.messenger_dispatch_helpers import state_by_external

pytestmark = pytest.mark.integration_serial

_START_TEXT = "please look into the weather for the weekend"


class _Bridge(MemoryBridge):
    """Trust store stub: ``qq:10001`` is the live owner."""

    async def get_scoped_context(self, *_args: Any, **_kwargs: Any) -> str:
        return ""

    async def get_trust_profile(self, account_id: str) -> dict[str, Any]:
        return {"loaded": True, "is_owner": account_id == "qq:10001", "actor_scope": "global"}

    async def get_owner_identity(self) -> dict[str, Any]:
        return {
            "loaded": True,
            "owner_entity_id": "owner_ent_1",
            "accounts": [{"account_id": "qq:10001", "platform": "qq", "is_owner": True, "actor_scope": "global"}],
        }


def _user_texts(body: dict[str, Any]) -> list[str]:
    return [str(message.get("content")) for message in body["messages"] if message.get("role") == "user"]


async def _open_host(root: Path, base_url: str) -> NekoPowerHost:
    async def _model() -> dict[str, Any]:
        return {"model": "fake-model", "base_url": base_url, "api_key": "sk-test-only"}

    # No runtime factory: the turn runs on the default runtime, a child process.
    host = NekoPowerHost(
        root=root, enabled=lambda: True, task_agent_model=_model, memory_bridge=_Bridge(),
        character_persona_provider=fake_character_persona,
    )
    host.channel_adapter._debounce_seconds = 0.0
    await host.channel_adapter.bind_plugin_platform("qq-bridge", "qq")
    await host.channel_adapter.set_channel_policy(
        platform="qq", external_chat_id="10001", chat_type="dm", authorized=True, lanlan_name="Xiao8"
    )
    return host


async def test_the_child_process_reports_the_prompt_and_a_restart_only_continues_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The child inherits the environment: keep any system proxy away from 127.0.0.1.
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    root = tmp_path / "host"

    def respond(body: dict[str, Any]) -> list[dict[str, Any]]:
        if len(server.requests) == 1:
            # The first request is still being answered when the first host stops: a long stream of
            # small pieces that ends as soon as the client goes away.
            return [chunk for _ in range(600) for chunk in (sse_sleep(0.05), sse_text("."))] + [sse_finish()]
        return [sse_text("continued after the restart"), sse_finish(), sse_usage(12, 6)]

    with FakeOpenAIServer(respond) as server:
        host1 = await _open_host(root, server.base_url)
        host2: NekoPowerHost | None = None
        try:
            res = await host1.channel_adapter.handle_inbound(
                "qq-bridge",
                {
                    "platform": "qq",
                    "chat_type": "dm",
                    "external_chat_id": "10001",
                    "sender_id": "10001",
                    "external_message_id": "m_real_child",
                    "text": _START_TEXT,
                },
            )
            assert res["accepted"] is True

            # The marker is written while the model is still answering: it came over the pipe.
            deadline = time.monotonic() + 90.0
            state: dict[str, Any] = {}
            while time.monotonic() < deadline:
                state = await state_by_external(host1.ledger, "m_real_child")
                if state["prompt_taken_session"]:
                    break
                await asyncio.sleep(0.2)
            assert state["status"] == "running" and state["stage"] == "executing", state
            assert state["prompt_taken_session"], "the runtime's taken report never reached the host"
            # The report comes as soon as the prompt is on the record, before the request is made: wait
            # for the request, so that the first host stops while the model is answering.
            while len(server.requests) < 1 and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            assert len(server.requests) == 1

            await host1.shutdown()
            host2 = await _open_host(root, server.base_url)
            await host2.channel_adapter.recover_pending_inbound()
            await asyncio.wait_for(host2.channel_adapter.drain_pending_dispatches(), timeout=120.0)

            after = await state_by_external(host2.ledger, "m_real_child")
            assert after["status"] == "done" and after["outcome"] == "replied", after
            assert after["interruptions"] == 1
            assert len(server.requests) == 2
            # The second request continues the session: the note comes last, and the message is in the
            # history once (from the record the child wrote), not given again.
            texts = _user_texts(server.requests[1])
            assert CHANNEL_TURN_INTERRUPTED_NOTICE in texts[-1]
            assert sum(_START_TEXT in text for text in texts) == 1
            replies = await host2.ledger.run(
                lambda conn: conn.execute("SELECT COUNT(*) FROM channel_outbox WHERE semantic_key LIKE 'reply:%'").fetchone()[0]
            )
            assert replies == 1
        finally:
            if host2 is not None:
                await host2.shutdown()
            else:
                await host1.shutdown()
