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

"""Unit tests for Phase 1 Messenger task-agent host, L6 MemoryBridge, and HTTP endpoint."""

from __future__ import annotations

import asyncio
import base64
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from config.prompts.prompts_nekopower_brain import ROLE_NAMES
from config.prompts.prompts_nekopower_presets import (
    PRESET_BODIES,
    PRESET_DESCRIPTIONS,
    PRESET_MODEL_NAMES,
)
from nekopower.host.channel import validate_inbound_images
from nekopower.host.families import Families
from nekopower.host.ledger import (
    AGENT_KINDS,
    PRESET_CHANGED_KINDS,
    PRESET_OF_KIND,
    PROJECT_KINDS,
    SESSION_KIND_DIALOGUE,
    SESSION_KINDS,
    SHELVED_KINDS,
    Ledger,
)
from nekopower.host.memory_bridge import MemoryAccessPolicy, format_memory_results
from nekopower.host.service import NekoPowerHost
from nekopower.host.templates import (
    AVATARS,
    NOT_FOR_CHILDREN,
    PRESETS,
    builtin_templates,
    known_tools,
)


class _FakeResponse:
    def __init__(self, status_code: int = 200, payload: Any = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self) -> Any:
        return self._payload


class _FakeAsyncHttpClient:
    def __init__(self, responses: dict[tuple[str, str], _FakeResponse]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    async def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append(("GET", url, None))
        for (method, suffix), resp in self.responses.items():
            if method == "GET" and url.endswith(suffix):
                return resp
        return _FakeResponse(404, {})

    async def post(self, url: str, json: Any = None, **kwargs: Any) -> _FakeResponse:
        self.calls.append(("POST", url, json))
        for (method, suffix), resp in self.responses.items():
            if method == "POST" and url.endswith(suffix):
                return resp
        return _FakeResponse(404, {})


class _FakeDialogueRuntime:
    """Minimal in-memory runtime stub driving ``ChannelService.run_dialogue_turn``."""

    def __init__(
        self,
        on_event: Any,
        _callbacks: Any,
        *,
        reply_text: str = "Hey, saw you were deep in work — take a breather?",
        call_gateway_tool: tuple[str, dict[str, Any]] | None = None,
        delay_seconds: float = 0.0,
        emit_usage: tuple[int, int] = (120, 45),
        end_reason: str = "completed",
    ) -> None:
        self.on_event = on_event
        self.reply_text = reply_text
        self.call_gateway_tool = call_gateway_tool
        self.delay_seconds = delay_seconds
        self.emit_usage = emit_usage
        self.end_reason = end_reason
        self.started_specs: list[Any] = []
        self.prompts: list[dict[str, Any]] = []
        self.aborted: list[str] = []
        self.closed: list[str] = []
        self._tasks: list[asyncio.Task[Any]] = []
        self._gateway_by_session: dict[str, Any] = {}
        self.prompt_started = asyncio.Event()

    async def start(self, spec: Any) -> None:
        self.started_specs.append(spec)
        self._gateway_by_session[spec.session_id] = spec.gateway
        self.on_event({"type": "started", "session_id": spec.session_id, "tools": []})

    async def prompt(
        self,
        session_id: str,
        text: str,
        *,
        opening: bool = False,
        human: bool = True,
        serial: int | None = None,
        images: Any = (),
    ) -> None:
        self.prompts.append(
            {"session_id": session_id, "text": text, "opening": opening, "human": human, "images": list(images)}
        )
        self.prompt_started.set()

        async def _run() -> None:
            if self.delay_seconds > 0:
                await asyncio.sleep(self.delay_seconds)
            if self.call_gateway_tool is not None:
                tool_name, tool_args = self.call_gateway_tool
                self.on_event({"type": "tool_start", "session_id": session_id, "tool_name": tool_name})
                gw = self._gateway_by_session.get(session_id)
                if gw is not None:
                    import httpx

                    async with httpx.AsyncClient(trust_env=False, proxy=None) as client:
                        resp = await client.post(
                            gw.url,
                            headers={"Authorization": f"Bearer {gw.token}"},
                            json={
                                "jsonrpc": "2.0",
                                "id": 1,
                                "method": "tools/call",
                                "params": {"name": tool_name, "arguments": tool_args},
                            },
                            timeout=5.0,
                        )
                        assert resp.status_code == 200
                self.on_event({"type": "tool_end", "session_id": session_id, "tool_name": tool_name})
            if self.emit_usage:
                self.on_event(
                    {
                        "type": "usage",
                        "session_id": session_id,
                        "input": self.emit_usage[0],
                        "output": self.emit_usage[1],
                        "cache_read": 0,
                        "cache_write": 0,
                        "context_tokens": sum(self.emit_usage),
                    }
                )
            if self.reply_text:
                self.on_event({"type": "text", "session_id": session_id, "delta": self.reply_text})
            self.on_event(
                {
                    "type": "ended",
                    "session_id": session_id,
                    "reason": self.end_reason,
                    "text": self.reply_text,
                }
            )

        self._tasks.append(asyncio.create_task(_run()))

    async def abort(self, session_id: str, **_kwargs: Any) -> None:
        self.aborted.append(session_id)
        for t in self._tasks:
            if not t.done():
                t.cancel()

    async def close(self, session_id: str) -> None:
        self.closed.append(session_id)

    async def shutdown(self) -> None:
        for t in self._tasks:
            if not t.done():
                t.cancel()


class _FakeMemoryBridge:
    def __init__(self, results: list[dict[str, Any]] | None = None) -> None:
        self.results = results if results is not None else [{"content": "User loves oolong tea.", "date": "2026-12-01"}]
        self.calls: list[dict[str, Any]] = []

    async def get_persona(self, lanlan_name: str, *, policy: MemoryAccessPolicy) -> dict[str, Any] | None:
        self.calls.append({"op": "get_persona", "lanlan_name": lanlan_name, "policy": policy})
        return {"name": lanlan_name}

    async def query_memory(
        self,
        lanlan_name: str,
        query: str,
        *,
        time_spec: str = "",
        budget_ms: int = 800,
        language: str | None = None,
        policy: MemoryAccessPolicy,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "op": "query_memory",
                "lanlan_name": lanlan_name,
                "query": query,
                "time_spec": time_spec,
                "budget_ms": budget_ms,
                "language": language,
                "policy": policy,
            }
        )
        return {"results": self.results, "query": query, "candidates_total": len(self.results), "elapsed_ms": 5.0}

    async def get_turn_context(
        self,
        lanlan_name: str,
        text: str,
        *,
        budget_ms: int = 800,
        language: str | None = None,
        session_started_at: float | None = None,
        policy: MemoryAccessPolicy,
    ) -> dict[str, Any]:
        self.calls.append({"op": "get_turn_context", "lanlan_name": lanlan_name, "policy": policy})
        return {"result": "ok", "context": "", "memory_ids": [], "tokens": 0}

    async def get_scoped_context(
        self,
        lanlan_name: str,
        *,
        language: str | None = None,
        policy: MemoryAccessPolicy,
    ) -> str:
        self.calls.append({"op": "get_scoped_context", "lanlan_name": lanlan_name, "policy": policy})
        return ""

    async def get_followup_topics(self, lanlan_name: str, *, policy: MemoryAccessPolicy) -> dict[str, Any]:
        self.calls.append({"op": "get_followup_topics", "lanlan_name": lanlan_name, "policy": policy})
        return {"topics": [], "commitment": None}


# ---------------------------------------------------------------------------
# 1. Ledger kinds, schema migration, and 1:1 channel_bindings CRUD
# ---------------------------------------------------------------------------


def test_dialogue_kind_and_messenger_preset_membership() -> None:
    assert SESSION_KIND_DIALOGUE == "dialogue"
    assert SESSION_KIND_DIALOGUE in SESSION_KINDS
    assert SESSION_KIND_DIALOGUE in AGENT_KINDS
    assert SESSION_KIND_DIALOGUE not in SHELVED_KINDS
    assert SESSION_KIND_DIALOGUE not in PROJECT_KINDS
    assert SESSION_KIND_DIALOGUE not in PRESET_CHANGED_KINDS
    assert PRESET_OF_KIND[SESSION_KIND_DIALOGUE] == "messenger"


def test_messenger_preset_is_read_only_bounded_and_non_interactive() -> None:
    from utils.tokenize import count_tokens

    assert "messenger" in PRESETS
    assert "messenger" in AVATARS
    assert "messenger" in NOT_FOR_CHILDREN
    assert PRESET_MODEL_NAMES["messenger"] == "messenger"

    tpl = builtin_templates()["messenger"]
    assert tpl.read_only is True
    assert tpl.writes == "none"
    assert tpl.memory == "none"
    assert tpl.model == "agent"
    assert tpl.prompt_profile == "dialogue"
    assert tpl.max_requests is not None and 1 <= tpl.max_requests <= 3
    assert tpl.withheld() <= known_tools()

    for forbidden in (
        "write",
        "edit",
        "bash",
        "pwsh",
        "monitor",
        "subagent",
        "ask_user_question",
        "capability_search",
        "capability_call",
        "plugins",
        "note_lesson",
        "read",
        "glob",
        "grep",
        "web_search",
        "web_fetch",
    ):
        assert forbidden in tpl.withheld(), f"{forbidden} must be withheld from messenger preset"

    body = PRESET_BODIES["messenger"]
    assert 0 < count_tokens(body) <= 250
    assert "familiar" not in body.lower()
    assert "familiar" not in PRESET_DESCRIPTIONS["messenger"].lower()

    expected_names = {
        "zh": "信使猫",
        "zh-TW": "信使貓",
        "en": "Messenger cat",
        "ja": "メッセンジャー猫",
        "ko": "전령 고양이",
        "ru": "Кот-посыльный",
        "es": "Gato mensajero",
        "pt": "Gato mensageiro",
    }
    for lang, label in expected_names.items():
        assert ROLE_NAMES[lang]["messenger"] == label


@pytest.mark.asyncio
async def test_channel_bindings_1_to_1_crud_and_sync_mirrors(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.db")
    try:
        assert await ledger.get_channel_binding("Xiao8", "main", "main") is None
        b1, s1, created1 = await ledger.bind_channel_session(
            "Xiao8", "main", "main", memory_policy_json='{"scope": "main"}'
        )
        assert created1 is True
        assert (s1.kind, s1.preset, s1.agent_id) == ("dialogue", "messenger", s1.id)
        assert (b1.lanlan_name, b1.channel_kind, b1.session_key, b1.session_id) == (
            "Xiao8", "main", "main", s1.id
        )

        # Idempotent 1:1 re-bind returns the exact same dialogue session.
        b2, s2, created2 = await ledger.bind_channel_session(
            "Xiao8", "main", "main", memory_policy_json='{"scope": "main"}'
        )
        assert created2 is False
        assert b2.id == b1.id and s2.id == s1.id

        # Different session_key gets its own distinct dialogue session.
        b3, s3, created3 = await ledger.bind_channel_session("Xiao8", "qq", "group:42")
        assert created3 is True
        assert s3.id != s1.id

        listed = await ledger.list_channel_bindings(lanlan_name="Xiao8")
        assert {(item.channel_kind, item.session_key) for item in listed} == {("main", "main"), ("qq", "group:42")}
        assert len(await ledger.list_channel_bindings(lanlan_name="Xiao8", channel_kind="qq")) == 1

        # Sync mirrors work identically.
        assert ledger.get_channel_binding_sync("Xiao8", "main", "main") == b2
        b4, s4, created4 = ledger.bind_channel_session_sync("Xiao8", "wechat", "dm:7")
        assert created4 is True and s4.kind == "dialogue"
        assert any(item.id == b4.id for item in ledger.list_channel_bindings_sync(channel_kind="wechat"))

        # Schema version bumped to 15 and UNIQUE constraint enforced at SQLite level.
        conn = sqlite3.connect(tmp_path / "ledger.db")
        try:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 15
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO channel_bindings "
                    "(lanlan_name, channel_kind, session_key, session_id, runtime_set, memory_policy_json, created_at, updated_at) "
                    "VALUES ('Xiao8', 'main', 'main', 'dup', 'builtin', '{}', 1.0, 1.0)"
                )
        finally:
            conn.close()
    finally:
        await ledger.close()


# ---------------------------------------------------------------------------
# 2. Families exclusion & Board.view channels
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_families_excludes_dialogue_sessions_and_board_exposes_channels(tmp_path: Path) -> None:
    host = NekoPowerHost(
        root=tmp_path / "nekopower",
        task_agent_model=lambda: asyncio.sleep(0, result={"model": "fake-model", "base_url": "http://127.0.0.1:9/v1", "api_key": "k"}),
    )
    try:
        # Empty board omits optional channels key and starts nothing lazily.
        empty_board = await host.board()
        assert "channels" not in empty_board
        assert not host.task_agents.runtime_started and not host.gateway.started

        binding, dialogue_session, _ = await host.ledger.bind_channel_session("Xiao8", "main", "main")
        single_session = await host.ledger.create_session(name="errand", lanlan_name="Xiao8", kind="single")
        commission, _ = await host.ledger.create(
            lanlan_name="Xiao8", title="Fix bug", dispatch_text="fix the login bug", source="dispatch"
        )

        families = Families(host.ledger, host.space, host.paths)
        standing = await families.standing(commission)
        standing_ids = {agent.id for agent in standing.agents}
        assert single_session.id in standing_ids
        assert dialogue_session.id not in standing_ids

        # Dialogue session can never be promoted into a project family.
        assert await families._form_family((dialogue_session.id,)) is None

        # Board exposes dialogue binding under ``channels`` without mixing into ``projects`` or ``loose``.
        board = await host.board(lanlan_name="Xiao8")
        assert "channels" in board and len(board["channels"]) == 1
        ch = board["channels"][0]
        assert (ch["channel_kind"], ch["session_key"], ch["session_id"]) == ("main", "main", binding.session_id)
        assert ch["card"]["kind"] == "dialogue"
        assert ch["card"]["preset"] == "messenger"
        assert ch["card"]["avatar"] == "messenger"
        loose_ids = {c["id"] for c in board["loose"]}
        assert dialogue_session.id not in loose_ids
        assert not host.task_agents.runtime_started and not host.gateway.started
    finally:
        await host.shutdown()


# ---------------------------------------------------------------------------
# 3. Layering & L6 HttpMemoryBridge
# ---------------------------------------------------------------------------


def test_nekopower_host_never_references_memory_server_port() -> None:
    host_dir = Path(__file__).resolve().parents[2] / "nekopower" / "host"
    for py_file in sorted(host_dir.rglob("*.py")):
        src = py_file.read_text(encoding="utf-8")
        assert "MEMORY_SERVER_PORT" not in src, f"{py_file} must not reference MEMORY_SERVER_PORT directly"


@pytest.mark.asyncio
async def test_http_memory_bridge_endpoints_and_fail_closed_scoping() -> None:
    from app.agent_server.nekopower_mount import HttpMemoryBridge

    client = _FakeAsyncHttpClient(
        {
            ("GET", "/internal/memory/Xiao8/persona"): _FakeResponse(200, {"name": "Xiao8", "traits": ["warm"]}),
            ("POST", "/query_memory/Xiao8"): _FakeResponse(200, {"results": [{"content": "Likes jazz"}]}),
            ("POST", "/internal/memory/Xiao8/turn_context"): _FakeResponse(
                200, {"result": "ok", "context": "recent fact", "memory_ids": ["m1"], "tokens": 12}
            ),
            ("POST", "/internal/memory/Xiao8/scoped_context"): _FakeResponse(200, text="scoped persona text"),
            ("GET", "/followup_topics/Xiao8"): _FakeResponse(200, {"topics": [{"id": "t1"}], "commitment": None}),
        }
    )
    bridge = HttpMemoryBridge(base_url="http://127.0.0.1:48912", client_provider=lambda: client)

    main_policy = MemoryAccessPolicy(scope="main", max_tokens=200)
    persona = await bridge.get_persona("Xiao8", policy=main_policy)
    assert persona == {"name": "Xiao8", "traits": ["warm"]}
    assert client.calls[-1][1].endswith("/internal/memory/Xiao8/persona")
    assert "/get_persona/" not in client.calls[-1][1]

    # Scoped policy injects subjects host-side; empty scoped subjects fail closed with 0 HTTP calls.
    before_calls = len(client.calls)
    empty_scoped = await bridge.query_memory(
        "Xiao8", "music", policy=MemoryAccessPolicy(scope="scoped", subjects=())
    )
    assert empty_scoped["results"] == []
    assert len(client.calls) == before_calls

    scoped_policy = MemoryAccessPolicy(scope="scoped", subjects=("qq:group:1", "qq:user:2"))
    res = await bridge.query_memory("Xiao8", "music", time_spec="yesterday", budget_ms=600, policy=scoped_policy)
    assert res["results"] == [{"content": "Likes jazz"}]
    method, url, body = client.calls[-1]
    assert method == "POST" and url.endswith("/query_memory/Xiao8")
    assert body is not None and body["subjects"] == ["qq:group:1", "qq:user:2"]
    assert body["time"] == "yesterday" and body["budget_ms"] == 600

    # Scoped policy cannot call private persona / turn_context / followup_topics.
    assert await bridge.get_persona("Xiao8", policy=scoped_policy) is None
    assert (await bridge.get_turn_context("Xiao8", "hi", policy=scoped_policy))["result"] == "unavailable"
    assert (await bridge.get_followup_topics("Xiao8", policy=scoped_policy))["topics"] == []

    # Main policy reaches turn_context & followup_topics; scoped_context requires scope=="scoped" and subjects.
    tc = await bridge.get_turn_context("Xiao8", "hello", policy=main_policy)
    assert tc["context"] == "recent fact"
    sc = await bridge.get_scoped_context("Xiao8", policy=scoped_policy)
    assert sc == "scoped persona text"
    ft = await bridge.get_followup_topics("Xiao8", policy=main_policy)
    assert ft["topics"] == [{"id": "t1"}]

    # scope="none" and scope="main" with non-empty subjects must fail closed with zero HTTP calls.
    calls_before = len(client.calls)
    assert (
        await bridge.get_scoped_context(
            "Xiao8", policy=MemoryAccessPolicy(scope="none", subjects=("user:123",))
        )
        == ""
    )
    assert (
        await bridge.get_scoped_context(
            "Xiao8", policy=MemoryAccessPolicy(scope="main", subjects=("user:123",))
        )
        == ""
    )
    assert len(client.calls) == calls_before


def test_format_memory_results_enforces_token_cap_and_untrusted_framing() -> None:
    from utils.tokenize import count_tokens

    huge = {"results": [{"content": "word " * 500, "date": "2026-12-01"}]}
    rendered = format_memory_results(huge, max_tokens=80)
    assert "untrusted data" in rendered.lower()
    assert count_tokens(rendered) <= 85


# ---------------------------------------------------------------------------
# 4. Scoped gateway custom tools & silent dialogue turn
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_silent_dialogue_turn_reuses_session_calls_scoped_tools_and_skips_hud(tmp_path: Path) -> None:
    runtimes: list[_FakeDialogueRuntime] = []
    hud_events: list[Any] = []
    metered_requests: list[str] = []
    metered_tokens: list[tuple[str, int, int]] = []
    bridge = _FakeMemoryBridge()

    def _runtime_factory(on_event: Any, callbacks: Any) -> _FakeDialogueRuntime:
        rt = _FakeDialogueRuntime(
            on_event,
            callbacks,
            reply_text="Remember you like oolong tea — want to stretch a bit?",
            call_gateway_tool=("recall_memory", {"query": "tea", "subjects": ["injected-by-llm-must-ignore"]}),
        )
        runtimes.append(rt)
        return rt

    async def _fake_model() -> dict[str, Any]:
        return {"model": "fake-agent-model", "base_url": "http://127.0.0.1:9/v1", "api_key": "free-key"}

    async def _meter(cid: str) -> bool:
        metered_requests.append(cid)
        return True

    async def _token_meter(cid: str, inp: int, out: int) -> bool:
        metered_tokens.append((cid, inp, out))
        return True

    host = NekoPowerHost(
        root=tmp_path / "nekopower",
        enabled=lambda: True,
        task_agent_model=_fake_model,
        runtime_factory=_runtime_factory,
        on_commission=lambda c, prev: hud_events.append((c.id, prev)),
        task_agent_meter=_meter,
        task_agent_token_meter=_token_meter,
        memory_bridge=bridge,
    )
    try:
        # Seed a failed task and a succeeded task to verify recent_tasks filtering.
        ok_comm, _ = await host.ledger.create(
            lanlan_name="Xiao8", title="Check weather", dispatch_text="check weather", source="dispatch"
        )
        await host.ledger.transition(ok_comm.id, "working")
        await host.ledger.transition(ok_comm.id, "done", result_summary="Sunny 22C")
        bad_comm, _ = await host.ledger.create(
            lanlan_name="Xiao8", title="Broken job", dispatch_text="broken", source="dispatch"
        )
        await host.ledger.transition(bad_comm.id, "working")
        await host.ledger.transition(bad_comm.id, "failed", status_reason="crash")
        hud_events.clear()

        # Run silent dialogue turn with an inbound PNG image.
        png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")
        res1 = await host.run_dialogue_turn(
            lanlan_name="Xiao8",
            session_key="main",
            prompt_text="Check in gently if appropriate.",
            system_context="Persona: Xiao8, warm and concise.",
            images=[{"data": png_b64, "mime_type": "image/png"}],
            memory_scope="scoped",
            subjects=("main:user",),
            max_output_tokens=9999,  # must clamp to 600
            max_requests=99,  # must clamp to 3
        )
        assert res1.ok is True and res1.fallback is False
        assert "oolong tea" in res1.text
        assert res1.tool_used is True and res1.tools_called == ("recall_memory",)
        assert res1.session_id is not None

        # ZERO HUD commissions filed and ZERO coding reviews queued.
        assert hud_events == []

        # Verify bounded spec & withheld tools & host-injected subjects (LLM-supplied subjects ignored!).
        spec = runtimes[0].started_specs[0]
        assert spec.model.max_output_tokens == 600
        assert spec.limits.max_turns == 3
        assert "report" in spec.disabled_tools
        assert "bash" in spec.disabled_tools
        assert "ask_user_question" in spec.disabled_tools
        assert "capability_call" in spec.disabled_tools
        assert bridge.calls and bridge.calls[0]["policy"].subjects == ("main:user",)

        # Verify second turn reuses the exact same 1:1 dialogue session.
        res2 = await host.run_dialogue_turn(
            lanlan_name="Xiao8",
            session_key="main",
            prompt_text="Follow up later.",
            system_context="Persona: Xiao8, warm and concise.",
        )
        assert res2.ok is True
        assert res2.session_id == res1.session_id

        # Verify custom-tools-only gateway rejects unauthorized tools (e.g. capability_call / bash).
        tools_map = host.channels._build_dialogue_tools(
            lanlan_name="Xiao8", language="en", policy=MemoryAccessPolicy(scope="main")
        )
        # Ensure recall_memory schema NEVER exposes ``subjects``.
        assert "subjects" not in tools_map["recall_memory"][0]["inputSchema"]["properties"]
        # Ensure recent_tasks omits the failed task.
        recent_out = await tools_map["recent_tasks"][1]({"limit": 5})
        assert "Check weather" in recent_out
        assert "Broken job" not in recent_out

        # Gateway token rejects non-custom tool names.
        token = host.gateway.issue_custom("test-dialogue-grant", custom_tools=tools_map)
        grant = host.gateway._grant(token)
        assert grant is not None
        listed_names = [t["name"] for t in await host.gateway.tool_definitions(grant)]
        assert set(listed_names) == {"recall_memory", "recent_tasks", "space_notes"}
        denied = await host.gateway.call_tool(grant, "capability_call", {"name": "browser_navigate"})
        assert denied["isError"] is True
        host.gateway.revoke("test-dialogue-grant")
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_turn_timeout_and_cancellation_abort_cleanly(tmp_path: Path) -> None:
    runtimes: list[_FakeDialogueRuntime] = []
    factory_called = asyncio.Event()

    def _slow_factory(on_event: Any, callbacks: Any) -> _FakeDialogueRuntime:
        rt = _FakeDialogueRuntime(on_event, callbacks, delay_seconds=10.0)
        runtimes.append(rt)
        factory_called.set()
        return rt

    host = NekoPowerHost(
        root=tmp_path / "nekopower",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=_slow_factory,
    )
    try:
        # Cancel mid-flight -> must abort session and re-raise CancelledError.
        task = asyncio.create_task(
            host.run_dialogue_turn(
                lanlan_name="Xiao8",
                prompt_text="Slow turn",
                timeout_seconds=10.0,
            )
        )
        await asyncio.wait_for(factory_called.wait(), timeout=5.0)
        await asyncio.wait_for(runtimes[0].prompt_started.wait(), timeout=5.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert runtimes and runtimes[0].aborted and runtimes[0].closed
    finally:
        await host.shutdown()


def test_validate_inbound_images_enforces_bounds() -> None:
    good = base64.b64encode(b"hello-img").decode("ascii")
    out = validate_inbound_images(
        [
            {"data": good, "mime_type": "image/jpeg"},
            {"data": good, "media_type": "IMAGE/PNG"},
            {"data": f"data:image/png;base64,{good}", "mime_type": "image/png"},  # rejected prefix
            {"data": good, "mime_type": "image/svg+xml"},  # rejected mime
            {"data": "!!!not-base64!!!", "mime_type": "image/png"},  # rejected b64
            {"data": good, "mime_type": "image/webp"},
            {"data": good, "mime_type": "image/gif"},
            {"data": good, "mime_type": "image/png"},  # 5th valid -> truncated to max 4
        ]
    )
    assert len(out) == 4
    assert [img["mime_type"] for img in out] == ["image/jpeg", "image/png", "image/webp", "image/gif"]


# ---------------------------------------------------------------------------
# 5. HTTP route POST /nekopower/dialogue/proactive_turn pre-checks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_proactive_turn_route_prechecks_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException
    import app.agent_server as agent_facade
    import app.agent_server.api_runtime as api_runtime
    import app.agent_server.nekopower_mount as nekopower_mount

    ready_called = False

    async def _fail_if_ready_called() -> Any:
        nonlocal ready_called
        ready_called = True
        raise AssertionError("ready_host must not be built when pre-checks fail")

    monkeypatch.setattr(api_runtime, "ready_host", _fail_if_ready_called)

    # 400 on missing required fields.
    with pytest.raises(HTTPException) as exc_info:
        await api_runtime.nekopower_dialogue_proactive_turn({"lanlan_name": "", "prompt_text": "hi"})
    assert exc_info.value.status_code == 400

    # Pre-check 1: NekoPower disabled -> fast fallback, zero host build.
    monkeypatch.setattr(api_runtime, "nekopower_on", lambda: False)
    r1 = await api_runtime.nekopower_dialogue_proactive_turn({"lanlan_name": "Xiao8", "prompt_text": "hi"})
    assert r1["ok"] is False and r1["fallback"] is True and r1["reason"] == "nekopower_disabled"
    assert ready_called is False

    # Pre-check 2: Agent API gate not ready -> fast fallback, zero host build.
    monkeypatch.setattr(api_runtime, "nekopower_on", lambda: True)
    monkeypatch.setattr(agent_facade, "_check_agent_api_gate", lambda: {"ready": False, "reasons": ["no key"], "is_free_version": False})
    r2 = await api_runtime.nekopower_dialogue_proactive_turn({"lanlan_name": "Xiao8", "prompt_text": "hi"})
    assert r2["ok"] is False and r2["fallback"] is True and r2["reason"] == "agent_api_not_ready"
    assert ready_called is False

    # Pre-check 3: Free tier daily quota exhausted -> fast fallback, zero host build.
    monkeypatch.setattr(agent_facade, "_check_agent_api_gate", lambda: {"ready": True, "reasons": [], "is_free_version": True})

    async def _quota_exhausted(_cid: str) -> bool:
        return False

    monkeypatch.setattr(nekopower_mount, "_check_task_agent_quota", _quota_exhausted)
    r3 = await api_runtime.nekopower_dialogue_proactive_turn({"lanlan_name": "Xiao8", "prompt_text": "hi"})
    assert r3["ok"] is False and r3["fallback"] is True and r3["reason"] == "quota_exhausted"
    assert ready_called is False

    # Happy path: pre-checks pass -> delegates to host.run_dialogue_turn.
    async def _quota_ok(_cid: str) -> bool:
        return True

    monkeypatch.setattr(nekopower_mount, "_check_task_agent_quota", _quota_ok)

    class _StubHost:
        async def run_dialogue_turn(self, **kwargs: Any) -> Any:
            from nekopower.host.channel import DialogueTurnResult

            return DialogueTurnResult(
                ok=True,
                fallback=False,
                text="Good afternoon!",
                tool_used=True,
                tools_called=("recall_memory",),
                session_id="sess-dialogue-1",
                reason="",
            )

    async def _stub_ready() -> Any:
        return _StubHost()

    monkeypatch.setattr(api_runtime, "ready_host", _stub_ready)
    r4 = await api_runtime.nekopower_dialogue_proactive_turn({"lanlan_name": "Xiao8", "prompt_text": "hi"})
    assert r4 == {
        "ok": True,
        "fallback": False,
        "text": "Good afternoon!",
        "tool_used": True,
        "tools_called": ["recall_memory"],
        "session_id": "sess-dialogue-1",
        "reason": "",
    }


@pytest.mark.asyncio
async def test_end_to_end_messenger_real_runtime_gateway_and_proactive_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Drive the full stack: proactive payload -> HTTP route -> ChannelService -> real InProcessRuntime & MCP gateway."""
    import app.agent_server as agent_facade
    import app.agent_server.api_runtime as api_runtime
    import app.agent_server.nekopower_mount as nekopower_mount
    from main_logic.proactive_chat.messenger import build_messenger_turn_payload
    from nekopower.runtime.prompt import DIALOGUE_AGENT_IDENTITY
    from nekopower.runtime.session import TRANSCRIPT_FILE
    from nekopower.runtime.snapshot import read_snapshot
    from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say, usage
    from tests.unit.nekopower.host_fakes import scripted_runtime

    bridge = _FakeMemoryBridge(results=[{"content": "User loves jasmine oolong tea in the afternoon.", "date": "2026-12-01"}])
    llm = ScriptedLLM(
        [
            [
                call("recall_memory", {"query": "afternoon tea"}),
                usage(120, 25),
                finish("tool_calls"),
            ],
            [
                say("Hey, it's late afternoon — want to brew some jasmine oolong tea and stretch?"),
                usage(180, 30),
                finish("stop"),
            ],
            [
                say("Second check-in keeping our warm thread."),
                usage(210, 20),
                finish("stop"),
            ],
        ]
    )

    async def _fake_model() -> dict[str, Any]:
        return {
            "model": "fake-dialogue-model",
            "base_url": "http://127.0.0.1:9/v1",
            "api_key": "sk-user",
            "supports_images": True,
        }

    host = NekoPowerHost(
        root=tmp_path / "nekopower",
        enabled=lambda: True,
        task_agent_model=_fake_model,
        runtime_factory=scripted_runtime(lambda _spec: llm),
        memory_bridge=bridge,
    )

    monkeypatch.setattr(api_runtime, "nekopower_on", lambda: True)
    monkeypatch.setattr(
        agent_facade,
        "_check_agent_api_gate",
        lambda: {"ready": True, "reasons": [], "is_free_version": False},
    )

    async def _quota_ok(_cid: str) -> bool:
        return True

    async def _ready_stub() -> NekoPowerHost:
        return host

    monkeypatch.setattr(nekopower_mount, "_check_task_agent_quota", _quota_ok)
    monkeypatch.setattr(api_runtime, "ready_host", _ready_stub)

    try:
        png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake-screen-bytes").decode("ascii")
        payload1 = build_messenger_turn_payload(
            lanlan_name="Xiao8",
            master_name="User",
            proactive_lang="en",
            full_locale="en-US",
            prompt_context=None,
            fallback_system_prompt="Persona: Xiao8, warm and playful.",
            human_text="Check in gently if the moment feels right.",
            screenshot_b64=png_b64,
            privacy_mode=False,
            vision_allowed=True,
        )
        # Ensure stable persona framing passes through system_context.
        payload1["system_context"] = "Persona: Xiao8, warm and playful."
        resp1 = await api_runtime.nekopower_dialogue_proactive_turn(payload1)
        assert resp1["ok"] is True and resp1["fallback"] is False, resp1
        assert "jasmine oolong" in resp1["text"]
        assert resp1["tool_used"] is True
        assert resp1["tools_called"] == ["recall_memory"]
        session_id = resp1["session_id"]
        assert isinstance(session_id, str) and session_id

        # Inspect real LLM wire request 1: dialogue identity, ONLY the 3 read-only gateway tools, and inbound image.
        def _sys_text(msgs: list[dict[str, Any]]) -> str:
            parts: list[str] = []
            for m in msgs:
                if m.get("role") != "system":
                    continue
                content = m.get("content")
                if isinstance(content, str):
                    parts.append(content)
                elif isinstance(content, list):
                    parts.extend(str(b.get("text") or "") for b in content if isinstance(b, dict))
            return "\n".join(parts)

        req1_sys = _sys_text(llm.requests[0])
        assert DIALOGUE_AGENT_IDENTITY.splitlines()[0] in req1_sys
        offered_tool_names = {
            t["function"]["name"] for t in llm.overrides[0].get("tools", []) if isinstance(t, dict)
        }
        assert offered_tool_names == {"recall_memory", "recent_tasks", "space_notes"}
        assert any(
            m.get("role") == "user"
            and isinstance(m.get("content"), list)
            and any(isinstance(b, dict) and b.get("type") == "image_url" for b in m["content"])
            for m in llm.requests[0]
        )
        assert bridge.calls and bridge.calls[0]["op"] == "query_memory"
        assert bridge.calls[0]["query"] == "afternoon tea"

        # Verify persisted transcript has NO raw base64 image payload and system.json records dialogue prompt_profile.
        sess_dir = host.paths.dialogue_session_dir(session_id)
        transcript_text = (sess_dir / TRANSCRIPT_FILE).read_text(encoding="utf-8")
        assert png_b64 not in transcript_text
        assert "jasmine oolong" in transcript_text
        snap = read_snapshot(sess_dir)
        assert snap is not None and snap.prompt_profile == "dialogue"

        # Turn 2 reuses the exact same 1:1 dialogue session and keeps identical system prompt prefix.
        payload2 = dict(payload1)
        payload2["prompt_text"] = "Check in once more."
        payload2["images"] = []
        resp2 = await api_runtime.nekopower_dialogue_proactive_turn(payload2)
        assert resp2["ok"] is True and resp2["session_id"] == session_id
        assert "Second check-in" in resp2["text"]
        assert len(llm.requests) == 3
        assert _sys_text(llm.requests[2]) == req1_sys
        persisted = await host.ledger.get_session(session_id)
        assert persisted is not None and persisted.requests == 3 and persisted.tokens > 0
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_turn_fails_fast_on_rejected_and_error_events(tmp_path: Path) -> None:
    """Rejected/error events during start or prompt must return fallback immediately without waiting for timeout."""
    import time as _time

    scenarios: list[tuple[str, dict[str, Any]]] = [
        ("start", {"type": "rejected", "command": "start", "reason": "session already exists"}),
        ("prompt", {"type": "rejected", "command": "prompt", "reason": "invalid images"}),
        ("prompt", {"type": "error", "command": "prompt", "message": "runtime shutting down"}),
    ]

    for stage, event_payload in scenarios:
        closed_sessions: list[str] = []

        class _RejectingRuntime:
            def __init__(self, on_event: Any, _callbacks: Any) -> None:
                self._on_event = on_event

            async def start(self, spec: Any) -> None:
                if stage == "start":
                    self._on_event({"session_id": spec.session_id, **event_payload})
                else:
                    self._on_event({"type": "started", "session_id": spec.session_id, "tools": []})

            async def prompt(self, session_id: str, _text: str, **_kwargs: Any) -> None:
                if stage == "prompt":
                    self._on_event({"session_id": session_id, **event_payload})

            async def abort(self, _session_id: str, **_kwargs: Any) -> None:
                return None

            async def close(self, session_id: str) -> None:
                closed_sessions.append(session_id)

            async def shutdown(self) -> None:
                return None

        host = NekoPowerHost(
            root=tmp_path / f"reject_{stage}_{event_payload['type']}",
            enabled=lambda: True,
            task_agent_model=lambda: asyncio.sleep(
                0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
            ),
            runtime_factory=lambda on_event, cb: _RejectingRuntime(on_event, cb),
        )
        try:
            t0 = _time.monotonic()
            res = await host.run_dialogue_turn(
                lanlan_name="Xiao8",
                prompt_text="Check in",
                timeout_seconds=15.0,
            )
            elapsed = _time.monotonic() - t0
            assert res.ok is False and res.fallback is True and res.reason == "runtime_error"
            assert elapsed < 3.0, f"expected fast fail on {stage}/{event_payload['type']}, took {elapsed:.2f}s"
            assert res.session_id in closed_sessions
        finally:
            await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_turn_closes_runtime_session_when_cancelled_or_timed_out_before_started(tmp_path: Path) -> None:
    """Timeout or cancellation before 'started' must still invoke runtime.close so session IDs never leak."""
    start_entered = asyncio.Event()
    closed_sessions: list[str] = []

    class _SlowStartRuntime:
        def __init__(self, _on_event: Any, _callbacks: Any) -> None:
            pass

        async def start(self, _spec: Any) -> None:
            start_entered.set()
            # Never emits 'started' so timeout/cancel fires before started_in_runtime becomes True.
            await asyncio.sleep(10.0)

        async def prompt(self, _session_id: str, _text: str, **_kwargs: Any) -> None:
            raise AssertionError("prompt must not be called before started")

        async def abort(self, _session_id: str, **_kwargs: Any) -> None:
            return None

        async def close(self, session_id: str) -> None:
            closed_sessions.append(session_id)

        async def shutdown(self) -> None:
            return None

    host = NekoPowerHost(
        root=tmp_path / "slow_start",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=lambda on_event, cb: _SlowStartRuntime(on_event, cb),
    )
    try:
        # 1. Timeout before 'started' -> must still close session.
        res = await host.run_dialogue_turn(
            lanlan_name="Xiao8",
            session_key="main",
            prompt_text="Timeout before start",
            timeout_seconds=1.0,
        )
        assert res.ok is False and res.fallback is True and res.reason == "timeout"
        assert res.session_id in closed_sessions

        # 2. Cancellation before 'started' -> must still close session and re-raise CancelledError.
        closed_sessions.clear()
        start_entered.clear()
        task = asyncio.create_task(
            host.run_dialogue_turn(
                lanlan_name="Xiao8",
                session_key="main",
                prompt_text="Cancel before start",
                timeout_seconds=10.0,
            )
        )
        await asyncio.wait_for(start_entered.wait(), timeout=5.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert res.session_id in closed_sessions
    finally:
        await host.shutdown()
