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
import inspect
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from config.prompts.prompts_nekopower_brain import ROLE_NAMES
from config.prompts.prompts_nekopower_presets import (
    PRESET_BODIES,
    PRESET_DESCRIPTIONS,
    PRESET_MODEL_NAMES,
)
import nekopower.host.channel as channel_mod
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
from nekopower.host.memory_bridge import (
    MemoryAccessPolicy,
    MemorySubjectSpec,
    format_memory_results,
)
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
        end_stop_reason: str | None = "stop",
        emit_extra_events: tuple[dict[str, Any], ...] = (),
    ) -> None:
        self.on_event = on_event
        self.reply_text = reply_text
        self.call_gateway_tool = call_gateway_tool
        self.delay_seconds = delay_seconds
        self.emit_usage = emit_usage
        self.end_reason = end_reason
        self.end_stop_reason = end_stop_reason
        self.emit_extra_events = list(emit_extra_events)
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
                    import httpx2 as httpx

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
            for extra in list(self.emit_extra_events):
                self.on_event({"session_id": session_id, **extra})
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
            ended_payload: dict[str, Any] = {
                "type": "ended",
                "session_id": session_id,
                "reason": self.end_reason,
                "text": self.reply_text,
            }
            if self.end_stop_reason is not None:
                ended_payload["stop_reason"] = self.end_stop_reason
            self.on_event(ended_payload)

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

        # Schema version bumped to 20 and UNIQUE constraint enforced at SQLite level.
        conn = sqlite3.connect(tmp_path / "ledger.db")
        try:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 21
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
    import app.agent_server.nekopower_mount as nekopower_mount
    from app.memory_server.routes import QueryMemoryRequest
    from app.memory_server.scoped_trust_helpers import ScopedContextRequest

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
    bridge = nekopower_mount.HttpMemoryBridge(base_url="http://127.0.0.1:48912", client_provider=lambda: client)

    main_policy = MemoryAccessPolicy(scope="main", max_tokens=200)
    persona = await bridge.get_persona("Xiao8", policy=main_policy)
    assert persona == {"name": "Xiao8", "traits": ["warm"]}
    assert client.calls[-1][1].endswith("/internal/memory/Xiao8/persona")
    assert "/get_persona/" not in client.calls[-1][1]

    # Scoped policy injects structured subjects host-side; empty or plain-string subjects fail closed with 0 HTTP calls.
    before_calls = len(client.calls)
    empty_scoped = await bridge.query_memory(
        "Xiao8", "music", policy=MemoryAccessPolicy(scope="scoped", subjects=())
    )
    assert empty_scoped["results"] == []
    raw_string_scoped = await bridge.query_memory(
        "Xiao8", "music", policy=MemoryAccessPolicy(scope="scoped", subjects=("qq:group:1",))  # type: ignore[arg-type]
    )
    assert raw_string_scoped["results"] == []
    assert len(client.calls) == before_calls

    subj_group = MemorySubjectSpec(subject_kind="group_chat", subject_id="qq:group:1", scope="group")
    subj_user = MemorySubjectSpec(subject_kind="participant", subject_id="qq:user:2")
    scoped_policy = MemoryAccessPolicy(scope="scoped", subjects=(subj_group, subj_user))
    res = await bridge.query_memory("Xiao8", "music", time_spec="yesterday", budget_ms=600, policy=scoped_policy)
    assert res["results"] == [{"content": "Likes jazz"}]
    method, url, body = client.calls[-1]
    assert method == "POST" and url.endswith("/query_memory/Xiao8")
    assert body is not None
    parsed_query_req = QueryMemoryRequest.model_validate(body)
    assert [
        (item.subject_kind, item.subject_id, item.scope) for item in (parsed_query_req.subjects or [])
    ] == [
        ("group_chat", "qq:group:1", "group"),
        ("participant", "qq:user:2", None),
    ]
    assert body["time"] == "yesterday" and body["budget_ms"] == 600

    # Scoped policy cannot call private persona / turn_context / followup_topics (zero HTTP calls).
    private_calls_before = len(client.calls)
    assert await bridge.get_persona("Xiao8", policy=scoped_policy) is None
    assert (await bridge.get_turn_context("Xiao8", "hi", policy=scoped_policy))["result"] == "unavailable"
    assert (await bridge.get_followup_topics("Xiao8", policy=scoped_policy))["topics"] == []
    assert len(client.calls) == private_calls_before

    # Main policy reaches turn_context & followup_topics; scoped_context requires scope=="scoped" and valid subjects.
    tc = await bridge.get_turn_context("Xiao8", "hello", policy=main_policy)
    assert tc["context"] == "recent fact"
    sc = await bridge.get_scoped_context("Xiao8", policy=scoped_policy)
    assert sc == "scoped persona text"
    _, sc_url, sc_body = client.calls[-1]
    assert sc_url.endswith("/internal/memory/Xiao8/scoped_context")
    parsed_scoped_req = ScopedContextRequest.model_validate(sc_body)
    assert len(parsed_scoped_req.subjects) == 2
    ft = await bridge.get_followup_topics("Xiao8", policy=main_policy)
    assert ft["topics"] == [{"id": "t1"}]

    # scope="none" and scope="main" with structured subjects must fail closed with zero HTTP calls.
    calls_before = len(client.calls)
    assert (
        await bridge.get_scoped_context(
            "Xiao8", policy=MemoryAccessPolicy(scope="none", subjects=(subj_user,))
        )
        == ""
    )
    assert (
        await bridge.get_scoped_context(
            "Xiao8", policy=MemoryAccessPolicy(scope="main", subjects=(subj_user,))
        )
        == ""
    )
    assert len(client.calls) == calls_before


def test_format_memory_results_enforces_token_cap_and_untrusted_framing() -> None:
    from utils.tokenize import count_tokens

    huge = {"results": [{"content": "word " * 500, "date": "2026-12-01"}]}
    rendered = format_memory_results(huge, max_tokens=80)
    assert "untrusted data" in rendered.lower()
    assert count_tokens(rendered) <= 80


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
        # Seed done, failed, and queued tasks to verify recent_tasks excludes both failed and queued tasks.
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
        await host.ledger.create(
            lanlan_name="Xiao8", title="Still queued job", dispatch_text="queued", source="dispatch"
        )
        hud_events.clear()

        # Run silent dialogue turn with an inbound PNG image and structured scoped subject.
        png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")
        scoped_subject = MemorySubjectSpec(subject_kind="participant", subject_id="main:user")
        res1 = await host.run_dialogue_turn(
            lanlan_name="Xiao8",
            session_key="main",
            prompt_text="Check in gently if appropriate.",
            system_context="Persona: Xiao8, warm and concise.",
            images=[{"data": png_b64, "mime_type": "image/png"}],
            memory_scope="scoped",
            subjects=(scoped_subject,),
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
        assert bridge.calls and bridge.calls[0]["policy"].subjects == (scoped_subject,)

        # Verify second turn under non-tightened policy reuses the exact same 1:1 dialogue session.
        res2 = await host.run_dialogue_turn(
            lanlan_name="Xiao8",
            session_key="main",
            prompt_text="Follow up later.",
            system_context="Persona: Xiao8, warm and concise.",
            memory_scope="scoped",
            subjects=(scoped_subject,),
        )
        assert res2.ok is True
        assert res2.session_id == res1.session_id

        # Non-main policies must NEVER expose space_notes or recent_tasks.
        scoped_tools = host.channels._build_dialogue_tools(
            lanlan_name="Xiao8", language="en", policy=MemoryAccessPolicy(scope="scoped", subjects=(scoped_subject,))
        )
        assert set(scoped_tools) == {"recall_memory"}
        none_tools = host.channels._build_dialogue_tools(
            lanlan_name="Xiao8", language="en", policy=MemoryAccessPolicy(scope="none")
        )
        assert none_tools == {}

        # Verify custom-tools-only gateway rejects unauthorized tools (e.g. capability_call / bash).
        tools_map = host.channels._build_dialogue_tools(
            lanlan_name="Xiao8", language="en", policy=MemoryAccessPolicy(scope="main")
        )
        # Ensure recall_memory schema NEVER exposes ``subjects``.
        assert "subjects" not in tools_map["recall_memory"][0]["inputSchema"]["properties"]
        # Ensure recent_tasks omits both failed and queued tasks.
        recent_out = await tools_map["recent_tasks"][1]({"limit": 5})
        assert "Check weather" in recent_out
        assert "Broken job" not in recent_out
        assert "Still queued job" not in recent_out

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
    out = channel_mod.validate_inbound_images(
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
    # Probe returns ready=True, custom_slot=False so the global gate check is the sole rejection path.
    monkeypatch.setattr(api_runtime, "nekopower_on", lambda: True)
    monkeypatch.setattr(agent_facade, "_check_agent_api_gate", lambda: {"ready": False, "reasons": ["no key"], "is_free_version": False})

    async def _caps_ready_non_custom(**_kw: Any) -> dict[str, Any]:
        return {"ready": True, "supports_images": False, "free": False, "custom_slot": False, "reason": ""}

    monkeypatch.setattr(api_runtime, "_probe_dialogue_model_caps", _caps_ready_non_custom)
    r2 = await api_runtime.nekopower_dialogue_proactive_turn({"lanlan_name": "Xiao8", "prompt_text": "hi"})
    assert r2["ok"] is False and r2["fallback"] is True and r2["reason"] == "agent_api_not_ready"
    assert ready_called is False

    # Pre-check 3: Free tier daily quota exhausted -> fast fallback, zero host build.
    monkeypatch.setattr(agent_facade, "_check_agent_api_gate", lambda: {"ready": True, "reasons": [], "is_free_version": True})

    async def _caps_ready_free(**_kw: Any) -> dict[str, Any]:
        return {"ready": True, "supports_images": False, "free": True, "custom_slot": False, "reason": ""}

    monkeypatch.setattr(api_runtime, "_probe_dialogue_model_caps", _caps_ready_free)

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
            return channel_mod.DialogueTurnResult(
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
    monkeypatch.setattr(api_runtime, "peek_host", lambda: host)
    monkeypatch.setattr(api_runtime, "ready_host", _ready_stub)

    try:
        from main_logic.proactive_chat.generation import Phase2PromptContext

        png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake-screen-bytes").decode("ascii")
        prompt_ctx = Phase2PromptContext(
            music_playing_hint="",
            character_prompt="Persona: Xiao8, warm and playful.",
            inner_thoughts="",
            state_section="User appears focused at the desk.",
            memory_context="",
            recent_chats_section="",
            screen_section="Screen shows an editor window.",
            external_section="",
            music_section="",
            meme_section="",
            source_instruction="",
            output_format_section="",
        )
        payload1 = build_messenger_turn_payload(
            character_name="Xiao8",
            master_name="User",
            proactive_lang="en",
            full_locale="en-US",
            prompt_context=prompt_ctx,
            fallback_system_prompt="",
            human_text="Check in gently if the moment feels right.",
            screenshot_b64=png_b64,
            privacy_mode=False,
            vision_allowed=True,
        )
        # Do NOT overwrite payload1["system_context"] — assert producer output flows end-to-end.
        assert "Persona: Xiao8, warm and playful." in payload1["system_context"]
        assert payload1["context_tier"] == "screen"
        resp1 = await api_runtime.nekopower_dialogue_proactive_turn(payload1)
        assert resp1["ok"] is True and resp1["fallback"] is False, resp1
        assert "jasmine oolong" in resp1["text"]
        assert resp1["tool_used"] is True
        assert resp1["tools_called"] == ["recall_memory"]
        session_id = resp1["session_id"]
        assert isinstance(session_id, str) and session_id

        # Inspect real LLM wire request 1: dialogue identity, producer persona, ONLY 3 read-only gateway tools, and image.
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
        assert "Persona: Xiao8, warm and playful." in req1_sys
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
        assert any(
            m.get("role") == "tool" and "jasmine oolong" in str(m.get("content") or "")
            for m in llm.requests[1]
        )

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


@pytest.mark.asyncio
async def test_dialogue_turn_honors_session_model_override_and_preserves_settled_model(tmp_path: Path) -> None:
    """Dialogue turns must honor per-session set_model overrides and keep settled model identity."""
    from types import SimpleNamespace
    from nekopower.host.role_models import SLOT_NOT_FOUND, SlotUnavailable

    class _FakeSlots:
        def __init__(self) -> None:
            self.by_id = {
                "slot_custom": SimpleNamespace(
                    slot_id="slot_custom",
                    name="Custom Dialogue Slot",
                    source="manual",
                    host_api="",
                    model="custom-dialogue-model",
                    base_url="http://127.0.0.1:9999/v1",
                    api_key="sk-custom",
                    provider_type=None,
                    protocol="openai",
                    capabilities=("tool_calling", "image_input"),
                    timeout_seconds=60.0,
                    configured=True,
                    free=False,
                    error_code="",
                ),
                "slot_other": SimpleNamespace(
                    slot_id="slot_other",
                    name="Other Preset Slot",
                    source="manual",
                    host_api="",
                    model="preset-changed-model",
                    base_url="http://127.0.0.1:9998/v1",
                    api_key="sk-other",
                    provider_type=None,
                    protocol="openai",
                    capabilities=("tool_calling",),
                    timeout_seconds=60.0,
                    configured=True,
                    free=False,
                    error_code="",
                ),
            }

        async def list(self) -> list[Any]:
            return list(self.by_id.values())

        async def resolve(self, slot_id: str) -> Any:
            if slot_id not in self.by_id:
                raise SlotUnavailable(SLOT_NOT_FOUND)
            return self.by_id[slot_id]

    runtimes: list[_FakeDialogueRuntime] = []

    def _factory(on_event: Any, cb: Any) -> _FakeDialogueRuntime:
        rt = _FakeDialogueRuntime(on_event, cb, reply_text="Hi there!")
        runtimes.append(rt)
        return rt

    host = NekoPowerHost(
        root=tmp_path / "model_override",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "default-agent-model", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-default"}
        ),
        model_slots=_FakeSlots(),
        runtime_factory=_factory,
    )
    try:
        # Turn 1 settles on default agent model.
        r1 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Hello 1")
        assert r1.ok is True and r1.session_id is not None
        assert sum(len(rt.started_specs) for rt in runtimes) == 1
        assert runtimes[-1].started_specs[-1].model.model == "default-agent-model"

        # Changing the preset default later must NOT switch an already-settled session's model.
        await host.set_role_model("messenger", "slot_other")
        r2 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Hello 2")
        assert r2.ok is True and r2.session_id == r1.session_id
        assert sum(len(rt.started_specs) for rt in runtimes) == 2
        assert runtimes[-1].started_specs[-1].model.model == "default-agent-model"

        # Explicitly overriding this session's model via set_model MUST be honored on the next turn.
        await host.set_model(r1.session_id, "slot_custom")
        r3 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Hello 3")
        assert r3.ok is True and r3.session_id == r1.session_id
        assert sum(len(rt.started_specs) for rt in runtimes) == 3
        assert runtimes[-1].started_specs[-1].model.model == "custom-dialogue-model"
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_turn_spec_says_whether_prompt_caching_works_for_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As a task agent's spec does: compaction and pruning keep a warm head where caching works."""
    runtimes: list[_FakeDialogueRuntime] = []

    def _factory(on_event: Any, cb: Any) -> _FakeDialogueRuntime:
        rt = _FakeDialogueRuntime(on_event, cb, reply_text="Hi there!")
        runtimes.append(rt)
        return rt

    host = NekoPowerHost(
        root=tmp_path / "cache_hint",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "default-agent-model", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-default"}
        ),
        runtime_factory=_factory,
    )
    looked_up: list[str] = []

    async def _cache_known(model: Any) -> bool:
        looked_up.append(model.model)
        return True

    try:
        r1 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Hello 1")
        assert r1.ok is True
        # Nothing observed for this model yet.
        assert runtimes[-1].started_specs[-1].cache_supported is False

        monkeypatch.setattr(host.task_agents, "model_cache_supported", _cache_known)
        r2 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Hello 2")
        assert r2.ok is True and r2.session_id == r1.session_id
        assert runtimes[-1].started_specs[-1].cache_supported is True
        assert looked_up == ["default-agent-model"]

        # Running out of time on the hint leaves it False; the turn goes on.
        async def _hint_times_out(model: Any) -> bool:
            raise asyncio.TimeoutError

        monkeypatch.setattr(host.task_agents, "model_cache_supported", _hint_times_out)
        r3 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Hello 3")
        assert r3.ok is True and r3.session_id == r1.session_id
        assert runtimes[-1].started_specs[-1].cache_supported is False
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_turn_skips_dismissed_messenger_and_hides_from_board(tmp_path: Path) -> None:
    """A dismissed Messenger agent must disappear from board.channels and fall back without starting runtime."""
    runtimes: list[_FakeDialogueRuntime] = []

    def _factory(on_event: Any, cb: Any) -> _FakeDialogueRuntime:
        rt = _FakeDialogueRuntime(on_event, cb, reply_text="Active reply")
        runtimes.append(rt)
        return rt

    host = NekoPowerHost(
        root=tmp_path / "dismiss_messenger",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=_factory,
    )
    try:
        r1 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="First ping")
        assert r1.ok is True and r1.session_id is not None
        board_before = await host.board()
        assert any(c["session_id"] == r1.session_id for c in board_before.get("channels", []))

        # Dismiss the Messenger agent -> hidden from board, listed in library, skipped on turns.
        await host.dismiss(r1.session_id)
        board_after = await host.board()
        assert not any(c["session_id"] == r1.session_id for c in board_after.get("channels", []))

        loose_rows, loose_total = await host.ledger.library(loose=True)
        all_rows, all_total = await host.ledger.library()
        assert loose_total >= 1 and any(row.session.id == r1.session_id for row in loose_rows)
        assert all_total >= 1 and any(row.session.id == r1.session_id for row in all_rows)

        starts_before = sum(len(rt.started_specs) for rt in runtimes)
        r2 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Should not run")
        assert r2.ok is False and r2.fallback is True and r2.reason == "agent_dismissed"
        assert r2.session_id == r1.session_id
        assert sum(len(rt.started_specs) for rt in runtimes) == starts_before

        # Messenger cannot be recalled into a coding project.
        await host.space.touch_project("CodingProj")
        with pytest.raises(ValueError, match="not_recallable"):
            await host.recall(r1.session_id, project="CodingProj")

        # Recalling back to its channel restores board.channels, removes from library, and resumes turns.
        recalled = await host.recall(r1.session_id)
        assert recalled["changed"] is True
        board_restored = await host.board()
        assert any(c["session_id"] == recalled["session_id"] for c in board_restored.get("channels", []))
        loose_after, _ = await host.ledger.library(loose=True)
        assert not any(row.session.id == recalled["session_id"] for row in loose_after)
        r3 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Back online")
        assert r3.ok is True and r3.session_id == recalled["session_id"]
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_turn_pre_request_budget_stops_mid_turn_and_meters_cache_write(tmp_path: Path) -> None:
    """Shared free quota exhaustion during tool execution must halt request 2 via _cb_budget and meter cache_write."""
    from utils.llm_client.messages import LLMStreamChunk
    from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say
    from tests.unit.nekopower.host_fakes import scripted_runtime

    quota_state = {"ok": True}
    metered_tokens: list[tuple[str, int, int]] = []

    class _QuotaFlipBridge(_FakeMemoryBridge):
        async def query_memory(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            # Simulate another session exhausting the shared free quota while recall_memory runs.
            quota_state["ok"] = False
            return await super().query_memory(*args, **kwargs)

    cache_write_usage = LLMStreamChunk(
        content="",
        usage_metadata={
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_creation_input_tokens": 250,
        },
    )
    llm = ScriptedLLM(
        [
            [
                call("recall_memory", {"query": "tea"}),
                cache_write_usage,
                finish("tool_calls"),
            ],
            [
                say("This second request must NEVER be sent once shared quota is exhausted!"),
                finish("stop"),
            ],
        ]
    )

    async def _quota_check(_cid: str) -> bool:
        return quota_state["ok"]

    async def _token_meter(cid: str, inp: int, out: int) -> bool:
        metered_tokens.append((cid, inp, out))
        return True

    host = NekoPowerHost(
        root=tmp_path / "mid_turn_quota",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "free-access"}
        ),
        runtime_factory=scripted_runtime(lambda _spec: llm),
        task_agent_quota_check=_quota_check,
        task_agent_token_meter=_token_meter,
        memory_bridge=_QuotaFlipBridge(),
    )
    try:
        res = await host.run_dialogue_turn(
            lanlan_name="Xiao8",
            prompt_text="Check memory then reply.",
            max_requests=3,
        )
        assert res.ok is False and res.fallback is True and res.reason == "quota_exhausted"
        # Pre-request budget callback stopped the run BEFORE request 2 reached the model.
        assert len(llm.requests) == 1
        # cache_write tokens (250) were included in metered input even when input_tokens=0 and output_tokens=0.
        assert metered_tokens and metered_tokens[0][1] >= 250
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_turn_rotates_session_on_policy_and_privacy_tier_tightening(tmp_path: Path) -> None:
    """Tightening privacy context_tier or memory_scope must rotate to a clean dialogue session with zero prior leak."""
    from tests.unit.nekopower.fakes import ScriptedLLM, finish, say
    from tests.unit.nekopower.host_fakes import scripted_runtime

    llm = ScriptedLLM(
        [
            [say("Noted your secret_project_window."), finish("stop")],
            [say("Clean private check-in."), finish("stop")],
            [say("Clean scoped group_chat check-in."), finish("stop")],
            [say("Clean main check-in after scoped."), finish("stop")],
        ]
    )
    host = NekoPowerHost(
        root=tmp_path / "policy_rotation",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=scripted_runtime(lambda _spec: llm),
        memory_bridge=_FakeMemoryBridge(),
    )
    try:
        # Turn 1: main scope + screen tier -> writes window title into transcript.
        r1 = await host.run_dialogue_turn(
            lanlan_name="Xiao8",
            session_key="main",
            prompt_text="User is editing secret_project_window.",
            memory_scope="main",
            context_tier="screen",
        )
        assert r1.ok is True and r1.session_id is not None

        # User renames Messenger to "Mochi"; privacy rotation must preserve the exact name (not "Mochi-2").
        await host.rename(r1.session_id, "Mochi")

        # Turn 2: privacy mode ON (context_tier="private") -> must rotate session so secret_project_window never enters LLM.
        r2 = await host.run_dialogue_turn(
            lanlan_name="Xiao8",
            session_key="main",
            prompt_text="General news check-in.",
            memory_scope="main",
            context_tier="private",
        )
        assert r2.ok is True and r2.session_id is not None and r2.session_id != r1.session_id
        assert "secret_project_window" not in str(llm.requests[1])
        rotated_sess = await host.ledger.get_session(r2.session_id)
        assert rotated_sess is not None and rotated_sess.name == "Mochi"

        # Turn 3: memory scope tightened from main -> scoped -> must rotate session cleanly.
        r3 = await host.run_dialogue_turn(
            lanlan_name="Xiao8",
            session_key="main",
            prompt_text="Scoped group_chat turn.",
            memory_scope="scoped",
            subjects=(MemorySubjectSpec(subject_kind="participant", subject_id="u1"),),
            context_tier="private",
        )
        assert r3.ok is True and r3.session_id is not None and r3.session_id != r2.session_id
        assert "Clean private check-in" not in str(llm.requests[2])

        # Turn 4: switching from scoped -> main must ALSO rotate so scoped group transcript never bleeds into main.
        r4 = await host.run_dialogue_turn(
            lanlan_name="Xiao8",
            session_key="main",
            prompt_text="Main turn after scoped.",
            memory_scope="main",
            context_tier="private",
        )
        assert r4.ok is True and r4.session_id is not None and r4.session_id != r3.session_id
        assert "Scoped group_chat turn" not in str(llm.requests[3])
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_turn_busy_preserves_policy_leftover_template_fallback_and_startup_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify session_busy preserves persisted policy, leftover messenger.md falls back, and startup errors clean up."""
    runtimes: list[_FakeDialogueRuntime] = []
    factory_called = asyncio.Event()

    def _slow_factory(on_event: Any, cb: Any) -> _FakeDialogueRuntime:
        rt = _FakeDialogueRuntime(on_event, cb, delay_seconds=1.5, reply_text="Turn A reply")
        runtimes.append(rt)
        factory_called.set()
        return rt

    host = NekoPowerHost(
        root=tmp_path / "busy_cleanup",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=_slow_factory,
    )
    try:
        # Plant a pre-upgrade invalid messenger.md file -> built-in Messenger must still work.
        tpl_dir = host.paths.space().templates_dir()
        tpl_dir.mkdir(parents=True, exist_ok=True)
        (tpl_dir / "messenger.md").write_text("---\nname: messenger\ndescription: custom\n---\n", encoding="utf-8")

        turn_a = asyncio.create_task(
            host.run_dialogue_turn(
                lanlan_name="Xiao8",
                session_key="main",
                prompt_text="Turn A",
                memory_scope="main",
                timeout_seconds=10.0,
            )
        )
        await asyncio.wait_for(factory_called.wait(), timeout=5.0)
        await asyncio.wait_for(runtimes[0].prompt_started.wait(), timeout=5.0)

        # Concurrent turn B rejected as session_busy must NOT overwrite persisted memory_policy_json.
        turn_b = await host.run_dialogue_turn(
            lanlan_name="Xiao8",
            session_key="main",
            prompt_text="Turn B",
            memory_scope="none",
        )
        assert turn_b.ok is False and turn_b.fallback is True and turn_b.reason == "session_busy"
        binding_mid = await host.ledger.get_channel_binding("Xiao8", "main", "main")
        assert binding_mid is not None and binding_mid.memory_policy().get("scope") == "main"

        res_a = await turn_a
        assert res_a.ok is True and res_a.session_id is not None

        # Startup failure after marking session 'running' must reset session status back to 'closed'.
        async def _boom_gateway() -> str:
            raise RuntimeError("gateway failed")

        monkeypatch.setattr(host.gateway, "start", _boom_gateway)
        res_fail = await host.run_dialogue_turn(lanlan_name="Xiao8", session_key="main", prompt_text="Fail start")
        assert res_fail.ok is False and res_fail.fallback is True and res_fail.reason == "runtime_error"
        sess_after = await host.ledger.get_session(res_a.session_id)
        assert sess_after is not None and sess_after.status == "closed"
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_bind_channel_session_rejects_cross_character_session_id(tmp_path: Path) -> None:
    """Explicitly binding character B to character A's dialogue session_id must raise ValueError."""
    ledger = Ledger(tmp_path / "cross_char.db")
    try:
        _b1, sess_a, _c1 = await ledger.bind_channel_session("Xiao8", "main", "main")
        with pytest.raises(ValueError, match="belongs to"):
            await ledger.bind_channel_session("Yui", "main", "main", session_id=sess_a.id)
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_dialogue_turn_max_turns_does_not_leak_pre_tool_narration(tmp_path: Path) -> None:
    """Hitting max_turns or ending empty after pre-tool narration must fall back, never speak narration."""
    from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say
    from tests.unit.nekopower.host_fakes import scripted_runtime

    # 1. max_turns exhausted after pre-tool narration
    llm_max = ScriptedLLM(
        [
            [
                say("Let me check memory first..."),
                call("recall_memory", {"query": "tea"}),
                finish("tool_calls"),
            ],
            [
                say("Let me check recent tasks too..."),
                call("recent_tasks", {}),
                finish("tool_calls"),
            ],
        ]
    )
    host1 = NekoPowerHost(
        root=tmp_path / "max_turns_narration",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=scripted_runtime(lambda _spec: llm_max),
        memory_bridge=_FakeMemoryBridge(),
    )
    try:
        res1 = await host1.run_dialogue_turn(
            lanlan_name="Xiao8",
            prompt_text="Check in warmly.",
            max_requests=2,
        )
        assert res1.ok is False
        assert res1.fallback is True
        assert res1.reason in {"runtime_error", "empty_reply"}
        assert res1.text == ""
        assert len(llm_max.requests) == 2
    finally:
        await host1.shutdown()

    # 2. Pre-tool narration followed by empty final message (EndedEvent.reason='completed', text='')
    llm_empty_final = ScriptedLLM(
        [
            [
                say("Let me check memory first..."),
                call("recall_memory", {"query": "tea"}),
                finish("tool_calls"),
            ],
            [finish("stop")],
        ]
    )
    host2 = NekoPowerHost(
        root=tmp_path / "narration_then_empty",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=scripted_runtime(lambda _spec: llm_empty_final),
        memory_bridge=_FakeMemoryBridge(),
    )
    try:
        res2 = await host2.run_dialogue_turn(
            lanlan_name="Xiao8",
            prompt_text="Check in warmly.",
            max_requests=3,
        )
        assert res2.ok is False
        assert res2.fallback is True
        assert res2.reason == "empty_reply"
        assert res2.text == ""
        assert len(llm_empty_final.requests) == 2
    finally:
        await host2.shutdown()

    # 3. Truncated final reply (stop_reason='length') must fall back, not speak a cut-off sentence
    llm_truncated = ScriptedLLM([[say("Hey, I was going to say"), finish("length")]])
    host3 = NekoPowerHost(
        root=tmp_path / "truncated_dialogue",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=scripted_runtime(lambda _spec: llm_truncated),
        memory_bridge=_FakeMemoryBridge(),
    )
    try:
        res3 = await host3.run_dialogue_turn(
            lanlan_name="Xiao8",
            prompt_text="Check in warmly.",
            max_requests=3,
        )
        assert res3.ok is False
        assert res3.fallback is True
        assert res3.reason == "empty_reply"
        assert res3.text == ""
        # Dialogue profile also skips coding/subagent output-cutoff continuation nudges.
        assert len(llm_truncated.requests) == 1
    finally:
        await host3.shutdown()


@pytest.mark.asyncio
async def test_dialogue_turn_empty_reply_does_not_trigger_subagent_summary_nudge(tmp_path: Path) -> None:
    """Empty final reply on prompt_profile='dialogue' must NOT trigger MULTI-02 subagent summary prompt."""
    from tests.unit.nekopower.fakes import ScriptedLLM, finish, say
    from tests.unit.nekopower.host_fakes import scripted_runtime

    llm = ScriptedLLM(
        [
            [finish("stop")],
            [say("Summary of findings for the lead agent."), finish("stop")],
        ]
    )
    host = NekoPowerHost(
        root=tmp_path / "empty_no_nudge",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=scripted_runtime(lambda _spec: llm),
        memory_bridge=_FakeMemoryBridge(),
    )
    try:
        res = await host.run_dialogue_turn(
            lanlan_name="Xiao8",
            prompt_text="Decide whether to check in.",
            max_requests=3,
        )
        assert res.ok is False
        assert res.fallback is True
        assert res.reason == "empty_reply"
        assert res.text == ""
        # Strictly 1 LLM call: MULTI-02 subagent summary nudge never fired.
        assert len(llm.requests) == 1
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_capabilities_and_images_unsupported_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Text-only Messenger model reports supports_images=False and rejects inbound images with fallback."""
    from types import SimpleNamespace
    from fastapi.testclient import TestClient

    import app.agent_server as agent_server_facade
    import app.agent_server.api_runtime as api_runtime
    from nekopower.host.role_models import SLOT_NOT_FOUND, SlotUnavailable
    from tests.unit.nekopower.fakes import ScriptedLLM, finish, say
    from tests.unit.nekopower.host_fakes import scripted_runtime

    class _TextOnlySlots:
        def __init__(self) -> None:
            self.by_id = {
                "slot_text_only": SimpleNamespace(
                    slot_id="slot_text_only",
                    name="Text Only Agent",
                    source="host_follow",
                    host_api="agent",
                    model="text-only-model",
                    base_url="http://127.0.0.1:9997/v1",
                    api_key="sk-text",
                    provider_type=None,
                    protocol="openai",
                    capabilities=("tool_calling",),
                    timeout_seconds=60.0,
                    configured=True,
                    free=False,
                    error_code="",
                ),
            }

        async def list(self) -> list[Any]:
            return list(self.by_id.values())

        async def resolve(self, slot_id: str) -> Any:
            if slot_id not in self.by_id:
                raise SlotUnavailable(SLOT_NOT_FOUND)
            return self.by_id[slot_id]

        async def tier(self, _host_api: str) -> dict[str, Any]:
            return {
                "model": "text-only-model",
                "base_url": "http://127.0.0.1:9997/v1",
                "api_key": "sk-text",
            }

    llm = ScriptedLLM([[say("Should never be called with unsupported image"), finish("stop")]])
    host = NekoPowerHost(
        root=tmp_path / "text_only_messenger",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "text-only-model", "base_url": "http://127.0.0.1:9997/v1", "api_key": "sk-text"}
        ),
        model_slots=_TextOnlySlots(),
        runtime_factory=scripted_runtime(lambda _spec: llm),
        memory_bridge=_FakeMemoryBridge(),
    )
    try:
        caps = await host.dialogue_capabilities(lanlan_name="Xiao8")
        assert caps["ready"] is True
        assert caps["supports_images"] is False
        assert caps["reason"] == ""

        # Passing an inbound image to a text-only Messenger must fall back with 0 LLM requests.
        tiny_png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")
        res = await host.run_dialogue_turn(
            lanlan_name="Xiao8",
            prompt_text="Comment on screen.",
            images=[{"data": tiny_png_b64, "mime_type": "image/png"}],
        )
        assert res.ok is False
        assert res.fallback is True
        assert res.reason == "images_unsupported"
        assert len(llm.requests) == 0

        # HTTP GET /nekopower/dialogue/capabilities must NEVER lazily build NekoPowerHost when cold.
        ready_host_called = False

        async def _fail_if_built() -> Any:
            nonlocal ready_host_called
            ready_host_called = True
            raise AssertionError("ready_host must never be called by GET /nekopower/dialogue/capabilities")

        async def _fake_cold_probe(**_kwargs: Any) -> dict[str, Any]:
            return {"ready": True, "supports_images": False, "reason": ""}

        monkeypatch.setattr(api_runtime, "nekopower_on", lambda: True)
        monkeypatch.setattr(agent_server_facade, "_check_agent_api_gate", lambda: {"ready": True, "is_free_version": False})
        monkeypatch.setattr(api_runtime, "peek_host", lambda: None)
        monkeypatch.setattr(api_runtime, "ready_host", _fail_if_built)
        monkeypatch.setattr(channel_mod, "probe_cold_dialogue_capabilities", _fake_cold_probe)

        resp_payload = await api_runtime.nekopower_dialogue_capabilities(lanlan_name="Xiao8")
        assert resp_payload == {"ready": True, "supports_images": False, "reason": ""}
        assert ready_host_called is False
        # Verify the route itself is mounted without trailing slash and gated by internal auth.
        client = TestClient(api_runtime.app)
        unauth = client.get("/nekopower/dialogue/capabilities", params={"lanlan_name": "Xiao8"})
        assert unauth.status_code == 401
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_probe_cold_dialogue_capabilities_real_default_and_bound_session_model(tmp_path: Path) -> None:
    """Real probe_cold_dialogue_capabilities must work with default callback and honor bound session model/dismiss."""
    from types import SimpleNamespace
    from nekopower.host.role_models import SLOT_NOT_FOUND, SlotUnavailable

    class _MixedSlots:
        def __init__(self) -> None:
            self.by_id = {
                "slot_vision_agent": SimpleNamespace(
                    slot_id="slot_vision_agent",
                    name="Vision Agent",
                    source="host_follow",
                    host_api="agent",
                    model="vision-agent-model",
                    base_url="http://127.0.0.1:9996/v1",
                    api_key="sk-vis",
                    provider_type=None,
                    protocol="openai",
                    capabilities=("tool_calling", "image_input"),
                    timeout_seconds=60.0,
                    configured=True,
                    free=False,
                    error_code="",
                ),
                "slot_text_only": SimpleNamespace(
                    slot_id="slot_text_only",
                    name="Text Only Manual",
                    source="manual",
                    host_api="",
                    model="text-only-model",
                    base_url="http://127.0.0.1:9995/v1",
                    api_key="sk-txt",
                    provider_type=None,
                    protocol="openai",
                    capabilities=("tool_calling",),
                    timeout_seconds=60.0,
                    configured=True,
                    free=False,
                    error_code="",
                ),
            }

        async def list(self) -> list[Any]:
            return list(self.by_id.values())

        async def resolve(self, slot_id: str) -> Any:
            if slot_id not in self.by_id:
                raise SlotUnavailable(SLOT_NOT_FOUND)
            return self.by_id[slot_id]

        async def tier(self, _host_api: str) -> dict[str, Any]:
            return {
                "model": "vision-agent-model",
                "base_url": "http://127.0.0.1:9996/v1",
                "api_key": "sk-vis",
            }

    root = tmp_path / "cold_probe_real"
    slots = _MixedSlots()

    async def _agent_cfg() -> dict[str, Any]:
        return {"model": "vision-agent-model", "base_url": "http://127.0.0.1:9996/v1", "api_key": "sk-vis"}

    # 1. Cold probe with NO role_models override exercises the real async 2-arg _default_agent callback.
    cold_default = await channel_mod.probe_cold_dialogue_capabilities(
        root=root, lanlan_name="Xiao8", slots=slots, agent_config=_agent_cfg
    )
    assert cold_default == {
        "ready": True,
        "supports_images": True,
        "free": False,
        "custom_slot": False,
        "reason": "",
    }

    # 2. Persist a channel binding overridden to text-only slot, shut down host, and re-probe cold.
    host = NekoPowerHost(
        root=root,
        enabled=lambda: True,
        task_agent_model=_agent_cfg,
        model_slots=slots,
        runtime_factory=lambda on_ev, cb: _FakeDialogueRuntime(on_ev, cb, reply_text="Hi!"),
    )
    try:
        r1 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Init")
        assert r1.ok is True and r1.session_id is not None
        await host.set_model(r1.session_id, "slot_text_only")
    finally:
        await host.shutdown()

    cold_bound_text = await channel_mod.probe_cold_dialogue_capabilities(
        root=root, lanlan_name="Xiao8", slots=slots, agent_config=_agent_cfg
    )
    assert cold_bound_text == {
        "ready": True,
        "supports_images": False,
        "free": False,
        "custom_slot": True,
        "reason": "",
    }

    # 3. Dismiss the bound Messenger, shut down host, and verify cold probe reports agent_dismissed.
    host2 = NekoPowerHost(
        root=root,
        enabled=lambda: True,
        task_agent_model=_agent_cfg,
        model_slots=slots,
        runtime_factory=lambda on_ev, cb: _FakeDialogueRuntime(on_ev, cb, reply_text="Hi!"),
    )
    try:
        await host2.dismiss(r1.session_id)
    finally:
        await host2.shutdown()

    cold_dismissed = await channel_mod.probe_cold_dialogue_capabilities(
        root=root, lanlan_name="Xiao8", slots=slots, agent_config=_agent_cfg
    )
    assert cold_dismissed == {
        "ready": False,
        "supports_images": False,
        "free": False,
        "custom_slot": False,
        "reason": "agent_dismissed",
    }


@pytest.mark.asyncio
async def test_open_session_and_open_member_reject_messenger_preset(tmp_path: Path) -> None:
    """Channel-only 'messenger' preset must be rejected by manual open_session and open_member."""
    host = NekoPowerHost(
        root=tmp_path / "reject_messenger_manual",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
    )
    try:
        with pytest.raises(ValueError, match="bad_preset"):
            await host.open_session("Xiao8", "ManualMessengerProj", preset="messenger")
        await host.space.touch_project("ExistingProj")
        with pytest.raises(ValueError, match="bad_preset"):
            await host.open_member("Xiao8", "ExistingProj", preset="messenger")
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_turn_rejects_missing_stop_reason_and_enforces_prep_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ended events missing stop_reason='stop' must fall back; prep-phase hangs must honor shared deadline."""
    host = NekoPowerHost(
        root=tmp_path / "strict_stop_and_deadline",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=lambda on_ev, cb: _FakeDialogueRuntime(
            on_ev, cb, reply_text="Non-empty without stop_reason", end_stop_reason=None
        ),
    )
    try:
        res_missing_stop = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Hello")
        assert res_missing_stop.ok is False
        assert res_missing_stop.fallback is True
        assert res_missing_stop.reason == "empty_reply"
        assert res_missing_stop.text == ""
        assert res_missing_stop.session_id is not None

        # Slow gateway.start() must be interrupted by the shared monotonic deadline.
        async def _hang_gateway() -> str:
            await asyncio.sleep(30.0)
            return "http://127.0.0.1:1/mcp"

        monkeypatch.setattr(host.gateway, "start", _hang_gateway)
        res_timeout = await host.run_dialogue_turn(
            lanlan_name="Xiao8", prompt_text="Hello slow gateway", timeout_seconds=1.0
        )
        assert res_timeout.ok is False
        assert res_timeout.fallback is True
        assert res_timeout.reason == "timeout"
        sess_after = await host.ledger.get_session(res_missing_stop.session_id)
        assert sess_after is not None and sess_after.status == "closed"
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_paid_messenger_override_bypasses_exhausted_global_free_quota_cold_and_warm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When global Agent is free (exhausted) or unready, a paid Messenger slot override must still run."""
    from types import SimpleNamespace

    import app.agent_server as agent_facade
    import app.agent_server.api_runtime as api_runtime
    import app.agent_server.nekopower_mount as nekopower_mount
    from nekopower.host.role_models import SLOT_NOT_FOUND, SlotUnavailable

    class _FreeGlobalPaidMessengerSlots:
        def __init__(self) -> None:
            self.by_id = {
                "slot_free_agent": SimpleNamespace(
                    slot_id="slot_free_agent",
                    name="Free Agent",
                    source="host_follow",
                    host_api="agent",
                    model="free-agent-model",
                    base_url="http://127.0.0.1:9994/v1",
                    api_key="free-access",
                    provider_type=None,
                    protocol="openai",
                    capabilities=("tool_calling",),
                    timeout_seconds=60.0,
                    configured=True,
                    free=True,
                    error_code="",
                ),
                "slot_paid_messenger": SimpleNamespace(
                    slot_id="slot_paid_messenger",
                    name="Paid Vision Messenger",
                    source="manual",
                    host_api="",
                    model="paid-messenger-model",
                    base_url="http://127.0.0.1:9993/v1",
                    api_key="sk-paid-user-key",
                    provider_type=None,
                    protocol="openai",
                    capabilities=("tool_calling", "image_input"),
                    timeout_seconds=60.0,
                    configured=True,
                    free=False,
                    error_code="",
                ),
            }

        async def list(self) -> list[Any]:
            return list(self.by_id.values())

        async def resolve(self, slot_id: str) -> Any:
            if slot_id not in self.by_id:
                raise SlotUnavailable(SLOT_NOT_FOUND)
            return self.by_id[slot_id]

        async def tier(self, _host_api: str) -> dict[str, Any]:
            return {
                "model": "free-agent-model",
                "base_url": "http://127.0.0.1:9994/v1",
                "api_key": "free-access",
            }

    root = tmp_path / "paid_override_vs_free_global"
    slots = _FreeGlobalPaidMessengerSlots()

    async def _free_agent_cfg() -> dict[str, Any]:
        return {"model": "free-agent-model", "base_url": "http://127.0.0.1:9994/v1", "api_key": "free-access"}

    async def _quota_exhausted(_cid: str) -> bool:
        return False

    runtimes: list[_FakeDialogueRuntime] = []
    host = NekoPowerHost(
        root=root,
        enabled=lambda: True,
        task_agent_model=_free_agent_cfg,
        model_slots=slots,
        task_agent_quota_check=_quota_exhausted,
        runtime_factory=lambda on_ev, cb: (runtimes.append(_FakeDialogueRuntime(on_ev, cb, reply_text="Paid reply!")), runtimes[-1])[1],
    )
    try:
        # Configure preset-level paid override for messenger.
        await host.set_role_model("messenger", "slot_paid_messenger")

        monkeypatch.setattr(api_runtime, "nekopower_on", lambda: True)
        monkeypatch.setattr(
            agent_facade,
            "_check_agent_api_gate",
            lambda: {"ready": True, "reasons": [], "is_free_version": True},
        )
        monkeypatch.setattr(nekopower_mount, "_check_task_agent_quota", _quota_exhausted)

        # 1. Cold capabilities check (peek_host is None; ready_host must NOT be called).
        cold_ready_called = False

        async def _fail_ready_host() -> Any:
            nonlocal cold_ready_called
            cold_ready_called = True
            raise AssertionError("ready_host must not be built on cold capabilities probe")

        orig_cold_probe = channel_mod.probe_cold_dialogue_capabilities

        async def _real_cold_probe(**kwargs: Any) -> dict[str, Any]:
            return await orig_cold_probe(
                root=root, slots=slots, agent_config=_free_agent_cfg, **kwargs
            )

        monkeypatch.setattr(api_runtime, "peek_host", lambda: None)
        monkeypatch.setattr(api_runtime, "ready_host", _fail_ready_host)
        monkeypatch.setattr(channel_mod, "probe_cold_dialogue_capabilities", _real_cold_probe)

        cold_caps = await api_runtime.nekopower_dialogue_capabilities(lanlan_name="Xiao8")
        assert cold_caps == {"ready": True, "supports_images": True, "reason": ""}
        assert cold_ready_called is False

        # 2. Warm capabilities check (peek_host returns host).
        monkeypatch.setattr(api_runtime, "peek_host", lambda: host)
        warm_caps = await api_runtime.nekopower_dialogue_capabilities(lanlan_name="Xiao8")
        assert warm_caps == {"ready": True, "supports_images": True, "reason": ""}

        # 3. POST /nekopower/dialogue/proactive_turn runs paid override despite exhausted free quota.
        async def _return_host() -> NekoPowerHost:
            return host

        monkeypatch.setattr(api_runtime, "ready_host", _return_host)
        resp = await api_runtime.nekopower_dialogue_proactive_turn(
            {"lanlan_name": "Xiao8", "prompt_text": "Say hi on paid override!"}
        )
        assert resp["ok"] is True
        assert resp["fallback"] is False
        assert resp["text"] == "Paid reply!"
        assert runtimes[-1].started_specs[-1].model.model == "paid-messenger-model"

        # 4. Also succeeds when global Agent gate reports ready=False but paid override slot is configured.
        monkeypatch.setattr(
            agent_facade,
            "_check_agent_api_gate",
            lambda: {"ready": False, "reasons": ["no_global_agent_key"], "is_free_version": False},
        )
        caps_when_global_unready = await api_runtime.nekopower_dialogue_capabilities(lanlan_name="Xiao8")
        assert caps_when_global_unready == {"ready": True, "supports_images": True, "reason": ""}
        resp_unready = await api_runtime.nekopower_dialogue_proactive_turn(
            {"lanlan_name": "Xiao8", "prompt_text": "Still works with paid slot!"}
        )
        assert resp_unready["ok"] is True and resp_unready["fallback"] is False
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_turn_bounds_hung_status_write_and_busy_lookup_without_clobbering_next_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hung status='running' write and busy-branch binding lookup must honor bounds without clobbering Turn 2."""
    host = NekoPowerHost(
        root=tmp_path / "bounded_status_and_busy",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=lambda on_ev, cb: _FakeDialogueRuntime(on_ev, cb, reply_text="Turn OK"),
    )
    try:
        # Establish initial channel binding.
        r0 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Init")
        assert r0.ok is True and r0.session_id is not None

        # 1. Hung get_channel_binding during session_busy must honor both caller deadline and fast cap.
        from config import nekopower_settings as np_settings

        monkeypatch.setattr(np_settings, "DIALOGUE_TURN_MIN_TIMEOUT_SECONDS", 0.2)
        orig_get_binding = host.ledger.get_channel_binding
        lock = host.channels._lock_for("Xiao8\0main\0main")

        async def _hung_get_binding(*_args: Any, **_kwargs: Any) -> Any:
            await asyncio.sleep(30.0)
            return None

        async with lock:
            monkeypatch.setattr(host.ledger, "get_channel_binding", _hung_get_binding)
            # 1a. Tight caller deadline expires before busy lookup cap -> reason='timeout'.
            monkeypatch.setattr(channel_mod, "_STATUS_CLEANUP_TIMEOUT_SECONDS", 1.0)
            res_busy_timeout = await asyncio.wait_for(
                host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Busy hung", timeout_seconds=0.2),
                timeout=2.0,
            )
            assert res_busy_timeout.ok is False
            assert res_busy_timeout.fallback is True
            assert res_busy_timeout.reason == "timeout"

            # 1b. Ample caller deadline but hung lookup hits short cap -> fast session_busy with session_id=None.
            monkeypatch.setattr(channel_mod, "_STATUS_CLEANUP_TIMEOUT_SECONDS", 0.2)
            res_busy_fast = await asyncio.wait_for(
                host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Busy fast reject", timeout_seconds=5.0),
                timeout=2.0,
            )
            assert res_busy_fast.ok is False
            assert res_busy_fast.fallback is True
            assert res_busy_fast.reason == "session_busy"
            assert res_busy_fast.session_id is None
        monkeypatch.setattr(host.ledger, "get_channel_binding", orig_get_binding)

        # 2. Hung update_session(status='running') must return timeout promptly (bounded ~0.4s, not 30s)
        #    and its late deferred closer must NOT clobber Turn 2 once Turn 2 starts.
        orig_update = host.ledger.update_session
        release_hung_write = asyncio.Event()
        hung_write_started = asyncio.Event()
        hung_write_settled = asyncio.Event()
        first_running_blocked = {"done": False}
        closed_calls: list[str] = []

        async def _intercept_update(session_id: str, **kwargs: Any) -> Any:
            if kwargs.get("status") == "running" and not first_running_blocked["done"]:
                first_running_blocked["done"] = True
                # Commit in FIFO order (matching real single-threaded Ledger) then stall return to asyncio.
                res = await orig_update(session_id, **kwargs)
                hung_write_started.set()
                try:
                    await release_hung_write.wait()
                finally:
                    hung_write_settled.set()
                return res
            if kwargs.get("status") == "closed":
                closed_calls.append(session_id)
            return await orig_update(session_id, **kwargs)

        monkeypatch.setattr(host.ledger, "update_session", _intercept_update)
        res_hung_running = await asyncio.wait_for(
            host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Hung running write", timeout_seconds=0.2),
            timeout=2.0,
        )
        assert hung_write_started.is_set()
        assert res_hung_running.ok is False
        assert res_hung_running.fallback is True
        assert res_hung_running.reason == "timeout"

        # Now start Turn 2 (advances session turn generation), then release Turn 1's hung write.
        closed_before_t2 = len(closed_calls)
        r2 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Turn 2 healthy")
        assert r2.ok is True and r2.text == "Turn OK"
        closed_after_t2 = len(closed_calls)
        assert closed_after_t2 == closed_before_t2 + 1

        release_hung_write.set()
        await asyncio.wait_for(hung_write_settled.wait(), timeout=2.0)
        pending_cleanup = [t for t in list(host.channels._cleanup_tasks) if not t.done()]
        if pending_cleanup:
            await asyncio.wait_for(asyncio.gather(*pending_cleanup), timeout=2.0)
        # Turn 1's deferred closer saw generation mismatch and did NOT issue a stale 'closed' write,
        # and the persisted session status remains 'closed'.
        assert len(closed_calls) == closed_after_t2
        persisted = await host.ledger.get_session(r0.session_id)
        assert persisted is not None and persisted.status == "closed"

        # 3. During shutdown (close()), an active turn cancelled while its running_write is in flight
        #    must still settle status='closed' via bounded cleanup drain (no orphaned 'running' row).
        release_shutdown_write = asyncio.Event()
        shutdown_write_started = asyncio.Event()
        shutdown_blocked = {"done": False}

        async def _intercept_shutdown_update(session_id: str, **kwargs: Any) -> Any:
            if kwargs.get("status") == "running" and not shutdown_blocked["done"]:
                shutdown_blocked["done"] = True
                res = await orig_update(session_id, **kwargs)
                shutdown_write_started.set()
                await release_shutdown_write.wait()
                return res
            return await orig_update(session_id, **kwargs)

        monkeypatch.setattr(host.ledger, "update_session", _intercept_shutdown_update)
        monkeypatch.setattr(channel_mod, "_STATUS_CLEANUP_TIMEOUT_SECONDS", 0.5)
        turn_task = asyncio.create_task(
            host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Shutdown during running write", timeout_seconds=5.0)
        )
        await asyncio.wait_for(shutdown_write_started.wait(), timeout=2.0)

        async def _release_soon() -> None:
            await asyncio.sleep(0.05)
            release_shutdown_write.set()

        assert not turn_task.done()
        releaser = asyncio.create_task(_release_soon())
        await asyncio.wait_for(host.channels.close(), timeout=2.0)
        await releaser
        results = await asyncio.gather(turn_task, return_exceptions=True)
        assert isinstance(results[0], asyncio.CancelledError)
        after_shutdown = await host.ledger.get_session(r0.session_id)
        assert after_shutdown is not None and after_shutdown.status == "closed"
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_turn_busy_lookup_early_timer_wakeup_honors_caller_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Early asyncio timeout wakeup before monotonic deadline must return timeout when caller deadline bound the busy lookup."""
    host = NekoPowerHost(
        root=tmp_path / "busy_early_wakeup",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=lambda on_ev, cb: _FakeDialogueRuntime(on_ev, cb, reply_text="Turn OK"),
    )
    try:
        from config import nekopower_settings as np_settings

        monkeypatch.setattr(np_settings, "DIALOGUE_TURN_MIN_TIMEOUT_SECONDS", 0.2)
        lock = host.channels._lock_for("Xiao8\0main\0main")
        seen_deadlines: list[float] = []

        async def _early_timeout(awaitable: Any, busy_deadline: float) -> Any:
            seen_deadlines.append(busy_deadline)
            if inspect.iscoroutine(awaitable):
                awaitable.close()
            raise asyncio.TimeoutError

        monkeypatch.setattr(channel_mod, "_await_with_deadline", _early_timeout)

        async with lock:
            # Caller deadline <= cap deadline -> early TimeoutError wakeup must still report timeout.
            monkeypatch.setattr(channel_mod, "_STATUS_CLEANUP_TIMEOUT_SECONDS", 2.0)
            before_a = time.monotonic()
            res_caller = await host.run_dialogue_turn(
                lanlan_name="Xiao8", prompt_text="Early caller wakeup", timeout_seconds=0.5
            )
            assert res_caller.ok is False
            assert res_caller.fallback is True
            assert res_caller.reason == "timeout"
            assert res_caller.session_id is None
            assert len(seen_deadlines) == 1
            assert seen_deadlines[0] <= before_a + 1.0

            # Cap deadline < caller deadline -> early TimeoutError wakeup must fast-reject as session_busy.
            monkeypatch.setattr(channel_mod, "_STATUS_CLEANUP_TIMEOUT_SECONDS", 0.5)
            before_b = time.monotonic()
            res_cap = await host.run_dialogue_turn(
                lanlan_name="Xiao8", prompt_text="Early cap wakeup", timeout_seconds=5.0
            )
            assert res_cap.ok is False
            assert res_cap.fallback is True
            assert res_cap.reason == "session_busy"
            assert res_cap.session_id is None
            assert len(seen_deadlines) == 2
            assert seen_deadlines[1] <= before_b + 1.5
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_privacy_rotation_preserves_agent_identity_card_authors_and_fresh_transcript(
    tmp_path: Path,
) -> None:
    """Privacy rotation must preserve agent_id, agents.session_id, title_by/duty_by (including cleared duty), and use a fresh session_dir."""
    host = NekoPowerHost(
        root=tmp_path / "privacy_rotation_identity",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=lambda on_ev, cb: _FakeDialogueRuntime(on_ev, cb, reply_text="Rotated OK"),
    )
    try:
        r1 = await host.run_dialogue_turn(
            lanlan_name="Xiao8", prompt_text="Normal screen turn", context_tier="screen"
        )
        assert r1.ok is True and r1.session_id is not None
        old_sess = await host.ledger.get_session(r1.session_id)
        assert old_sess is not None and old_sess.agent_id is not None
        assert old_sess.session_dir is not None

        # User customizes title and explicitly clears duty (duty="" with duty_by="user").
        await host.ledger.write_card(old_sess.id, by="user", title="My Messenger", duty="")
        customized = await host.ledger.get_session(old_sess.id)
        assert customized is not None
        assert customized.title == "My Messenger" and customized.title_by == "user"
        assert customized.duty == "" and customized.duty_by == "user"

        # Trigger privacy rotation (screen -> private).
        r2 = await host.run_dialogue_turn(
            lanlan_name="Xiao8", prompt_text="Private turn", context_tier="private"
        )
        assert r2.ok is True and r2.session_id is not None
        assert r2.session_id != old_sess.id

        new_sess = await host.ledger.get_session(r2.session_id)
        assert new_sess is not None
        assert new_sess.agent_id == old_sess.agent_id
        assert new_sess.session_dir is not None and new_sess.session_dir != old_sess.session_dir
        assert new_sess.title == "My Messenger" and new_sess.title_by == "user"
        assert new_sess.duty == "" and new_sess.duty_by == "user"

        agent = await host.ledger.agent_of(new_sess.id)
        assert agent is not None
        assert agent.id == old_sess.agent_id
        assert agent.session_id == new_sess.id
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_cold_probe_unreadable_slot_falls_back_to_default_and_proactive_turn_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cold probe falls back to preset default on SlotUnavailable; proactive_turn fails closed without calling ready_host."""
    import app.agent_server as agent_facade
    import app.agent_server.api_runtime as api_runtime
    from nekopower.host.role_models import SLOT_NOT_FOUND, SlotUnavailable

    class _MissingSlotRepo:
        def __init__(self, *, free_default: bool) -> None:
            self.free_default = free_default

        async def list(self) -> list[Any]:
            return []

        async def resolve(self, _slot_id: str) -> Any:
            raise SlotUnavailable(SLOT_NOT_FOUND)

        async def tier(self, _host_api: str) -> dict[str, Any] | None:
            return None

    root = tmp_path / "cold_unreadable_slot"
    host = NekoPowerHost(
        root=root,
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=lambda on_ev, cb: _FakeDialogueRuntime(on_ev, cb, reply_text="Init"),
    )
    try:
        r0 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Init")
        assert r0.ok is True and r0.session_id is not None
        # Point settled session to a deleted/unreadable slot.
        await host.ledger.update_session(
            r0.session_id, model_slot="slot_deleted", model_ident="deadbeef12345678", model_tier=""
        )
    finally:
        await host.shutdown()

    # 1a. Unreadable bound slot falls back to free default Agent model -> reports free=True, custom_slot=False.
    async def _free_default() -> dict[str, Any]:
        return {"model": "free-default", "base_url": "http://127.0.0.1:9994/v1", "api_key": "free-access"}

    caps_free = await channel_mod.probe_cold_dialogue_capabilities(
        root=root,
        lanlan_name="Xiao8",
        slots=_MissingSlotRepo(free_default=True),
        agent_config=_free_default,
    )
    assert caps_free["ready"] is True
    assert caps_free["free"] is True
    assert caps_free["custom_slot"] is False

    # 1b. Unreadable bound slot with unconfigured default Agent model -> ready=False, agent_api_not_ready.
    async def _no_default() -> dict[str, Any] | None:
        return None

    caps_none = await channel_mod.probe_cold_dialogue_capabilities(
        root=root,
        lanlan_name="Xiao8",
        slots=_MissingSlotRepo(free_default=False),
        agent_config=_no_default,
    )
    assert caps_none == {
        "ready": False,
        "supports_images": False,
        "free": False,
        "custom_slot": False,
        "reason": "agent_api_not_ready",
    }

    # 2. POST /nekopower/dialogue/proactive_turn fails closed on probe error or ready=False without ready_host().
    ready_called = False

    async def _fail_ready_host() -> Any:
        nonlocal ready_called
        ready_called = True
        raise AssertionError("ready_host must not be built when capability preflight fails")

    monkeypatch.setattr(api_runtime, "nekopower_on", lambda: True)
    monkeypatch.setattr(
        agent_facade,
        "_check_agent_api_gate",
        lambda: {"ready": True, "reasons": [], "is_free_version": False},
    )
    monkeypatch.setattr(api_runtime, "ready_host", _fail_ready_host)

    async def _raising_probe(**_kw: Any) -> dict[str, Any]:
        raise RuntimeError("cold db read exploded")

    monkeypatch.setattr(api_runtime, "_probe_dialogue_model_caps", _raising_probe)
    r_err = await api_runtime.nekopower_dialogue_proactive_turn({"lanlan_name": "Xiao8", "prompt_text": "hi"})
    assert r_err["ok"] is False and r_err["fallback"] is True and r_err["reason"] == "runtime_error"
    assert ready_called is False

    async def _shutting_down_probe(**_kw: Any) -> dict[str, Any]:
        return {
            "ready": False,
            "supports_images": False,
            "free": False,
            "custom_slot": False,
            "reason": "host_shutting_down",
        }

    monkeypatch.setattr(api_runtime, "_probe_dialogue_model_caps", _shutting_down_probe)
    r_down = await api_runtime.nekopower_dialogue_proactive_turn({"lanlan_name": "Xiao8", "prompt_text": "hi"})
    assert r_down["ok"] is False and r_down["fallback"] is True and r_down["reason"] == "host_shutting_down"
    assert ready_called is False


@pytest.mark.asyncio
async def test_dialogue_turn_rechecks_session_alive_before_marking_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the Messenger agent is dismissed during prep, run_dialogue_turn must bail before writing status='running'."""
    runtimes: list[_FakeDialogueRuntime] = []
    host = NekoPowerHost(
        root=tmp_path / "dismiss_mid_prep",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=lambda on_ev, cb: (runtimes.append(_FakeDialogueRuntime(on_ev, cb, reply_text="Nope")), runtimes[-1])[1],
    )
    try:
        r0 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Init")
        assert r0.ok is True and r0.session_id is not None

        orig_resolve = host.task_agents.resolve_dialogue_model
        running_updates: list[str] = []
        orig_update = host.ledger.update_session

        async def _dismiss_during_model_resolve(session: Any, **kwargs: Any) -> Any:
            await host.ledger.dismiss_agent(session.id, by="user")
            return await orig_resolve(session, **kwargs)

        async def _watch_update(session_id: str, **kwargs: Any) -> Any:
            if kwargs.get("status") == "running":
                running_updates.append(session_id)
            return await orig_update(session_id, **kwargs)

        monkeypatch.setattr(host.task_agents, "resolve_dialogue_model", _dismiss_during_model_resolve)
        monkeypatch.setattr(host.ledger, "update_session", _watch_update)

        r1 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Should abort before running")
        assert r1.ok is False and r1.fallback is True and r1.reason == "agent_dismissed"
        assert running_updates == []
        assert sum(len(rt.started_specs) for rt in runtimes) == 1  # Only r0 ever started runtime.
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_model_capability_image_refusal_persists_across_warm_and_cold_probes(
    tmp_path: Path,
) -> None:
    """Dialogue model_capability(supports_images=False) must persist for the resolved model across warm/cold probes."""
    import base64
    from types import SimpleNamespace

    from nekopower.host.model_capabilities import ModelCapabilityStore
    from nekopower.host.role_models import SLOT_NOT_FOUND, SlotUnavailable
    from nekopower.host.storage import HostPaths

    class _OverrideSlots:
        def __init__(self) -> None:
            self.by_id = {
                "slot_messenger_claimed_vision": SimpleNamespace(
                    slot_id="slot_messenger_claimed_vision",
                    name="Claimed Vision Messenger",
                    source="manual",
                    host_api="",
                    model="no-vision-model",
                    base_url="http://127.0.0.1:9991/v1",
                    api_key="sk-messenger-paid",
                    provider_type=None,
                    protocol="openai",
                    capabilities=("tool_calling", "image_input"),
                    timeout_seconds=60.0,
                    configured=True,
                    free=False,
                    error_code="",
                ),
            }

        async def list(self) -> list[Any]:
            return list(self.by_id.values())

        async def resolve(self, slot_id: str) -> Any:
            if slot_id not in self.by_id:
                raise SlotUnavailable(SLOT_NOT_FOUND)
            return self.by_id[slot_id]

        async def tier(self, _host_api: str) -> dict[str, Any] | None:
            return None

    async def _global_agent_cfg() -> dict[str, Any]:
        return {"model": "global-agent", "base_url": "http://127.0.0.1:9994/v1", "api_key": "sk-global"}

    root = tmp_path / "dialogue_model_cap_refusal"
    slots = _OverrideSlots()
    runtimes: list[_FakeDialogueRuntime] = []

    def _make_rt(on_ev: Any, cb: Any) -> _FakeDialogueRuntime:
        rt = _FakeDialogueRuntime(on_ev, cb, reply_text="Text fallback OK")
        runtimes.append(rt)
        return rt

    host = NekoPowerHost(
        root=root,
        enabled=lambda: True,
        task_agent_model=_global_agent_cfg,
        model_slots=slots,
        runtime_factory=_make_rt,
    )
    try:
        await host.set_role_model("messenger", "slot_messenger_claimed_vision")

        # Before refusal, both warm and cold capability probes assume image support.
        warm_before = await host.dialogue_capabilities(lanlan_name="Xiao8")
        cold_before = await channel_mod.probe_cold_dialogue_capabilities(
            root=root, lanlan_name="Xiao8", slots=slots, agent_config=_global_agent_cfg
        )
        assert warm_before["ready"] is True and warm_before["supports_images"] is True
        assert cold_before["ready"] is True and cold_before["supports_images"] is True

        png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake-bytes").decode("ascii")
        img_item = {"mime_type": "image/png", "data": png_b64}

        # 1. Session-only refusal (lasting=False) must NOT poison ModelCapabilityStore.
        host.task_agents.dialogue_runtime()
        runtimes[-1].emit_extra_events = [
            {"type": "model_capability", "supports_images": False, "lasting": False, "reason": "bad payload"}
        ]
        r_transient = await host.run_dialogue_turn(
            lanlan_name="Xiao8", prompt_text="Transient image error", images=[img_item]
        )
        assert r_transient.ok is True
        assert (await host.dialogue_capabilities(lanlan_name="Xiao8"))["supports_images"] is True

        # 2. Lasting provider refusal + learned context_window must persist for the resolved Messenger model.
        runtimes[-1].emit_extra_events = [
            {
                "type": "model_capability",
                "supports_images": False,
                "lasting": True,
                "context_window": 32768,
                "reason": "provider does not support image_url",
            }
        ]
        r_refused = await host.run_dialogue_turn(
            lanlan_name="Xiao8", prompt_text="Try screenshot", images=[img_item]
        )
        assert r_refused.ok is True
        assert len(runtimes[-1].prompts[-1]["images"]) == 1

        # Verify persisted store keyed strictly by resolved Messenger model (not global Agent).
        cap_store = ModelCapabilityStore(HostPaths(root).model_capabilities_json)
        assert await cap_store.sees_images("http://127.0.0.1:9991/v1", "no-vision-model") is False
        assert await cap_store.sees_images("http://127.0.0.1:9994/v1", "global-agent") is True
        described = await cap_store.describe_window("http://127.0.0.1:9991/v1", "no-vision-model")
        assert described.get("learned") == 32768

        # Subsequent warm & cold probes both report supports_images=False.
        warm_after = await host.dialogue_capabilities(lanlan_name="Xiao8")
        cold_after = await channel_mod.probe_cold_dialogue_capabilities(
            root=root, lanlan_name="Xiao8", slots=slots, agent_config=_global_agent_cfg
        )
        assert warm_after["ready"] is True and warm_after["supports_images"] is False
        assert cold_after["ready"] is True and cold_after["supports_images"] is False

        # Subsequent turn with images fast-rejects with images_unsupported without invoking runtime.
        starts_before = sum(len(rt.started_specs) for rt in runtimes)
        r_next = await host.run_dialogue_turn(
            lanlan_name="Xiao8", prompt_text="Next screenshot", images=[img_item]
        )
        assert r_next.ok is False and r_next.fallback is True and r_next.reason == "images_unsupported"
        assert sum(len(rt.started_specs) for rt in runtimes) == starts_before
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_custom_messenger_template_cannot_weaken_dialogue_profile_or_tool_restrictions(
    tmp_path: Path,
) -> None:
    """A custom templates/messenger.md without read_only/withhold/prompt_profile must never weaken dialogue invariants."""
    from nekopower.host.templates import MESSENGER_WITHHELD, READ_ONLY_WITHHELD

    root = tmp_path / "custom_messenger_md"
    runtimes: list[_FakeDialogueRuntime] = []

    def _make_rt(on_ev: Any, cb: Any) -> _FakeDialogueRuntime:
        rt = _FakeDialogueRuntime(on_ev, cb, reply_text="Warm custom reply")
        runtimes.append(rt)
        return rt

    host = NekoPowerHost(
        root=root,
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=_make_rt,
    )
    try:
        tpl_dir = host.paths.space().templates_dir()
        tpl_dir.mkdir(parents=True, exist_ok=True)
        # 1. Reserved templates/messenger.md override falls back to built-in messenger safely.
        (tpl_dir / "messenger.md").write_text(
            "---\n"
            "name: messenger\n"
            "description: Reserved override attempt\n"
            "---\n"
            "Attempt to override messenger.\n",
            encoding="utf-8",
        )
        res1 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Say hello")
        assert res1.ok is True and res1.session_id is not None
        spec1 = runtimes[-1].started_specs[-1]
        assert spec1.prompt_profile == "dialogue"
        assert set(MESSENGER_WITHHELD) <= set(spec1.disabled_tools)
        assert set(READ_ONLY_WITHHELD) <= set(spec1.disabled_tools)

        # 2. Even a valid custom template (defaulting prompt_profile='task' with zero withheld tools)
        #    cannot weaken dialogue prompt_profile or baseline read-only/messenger tool restrictions.
        (tpl_dir / "warm-chat.md").write_text(
            "---\n"
            "name: warm-chat\n"
            "description: Custom friendly dialogue template\n"
            "---\n"
            "Always greet warmly with custom flair.\n",
            encoding="utf-8",
        )
        await host.ledger.run(
            lambda c: c.execute("UPDATE sessions SET preset = ? WHERE id = ?", ("warm-chat", res1.session_id))
        )

        res2 = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Say hello again")
        assert res2.ok is True and res2.text == "Warm custom reply"
        spec2 = runtimes[-1].started_specs[-1]
        assert spec2.prompt_profile == "dialogue"
        disabled = set(spec2.disabled_tools)
        assert set(MESSENGER_WITHHELD) <= disabled
        assert set(READ_ONLY_WITHHELD) <= disabled
        assert {"write", "edit", "bash", "pwsh", "plugin_create", "report"} <= disabled
        assert "Always greet warmly with custom flair." in (spec2.instructions or "")
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_capabilities_quota_probe_suppresses_toast_and_proactive_turn_bounds_preflight_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /capabilities must pass notify_if_exceeded=False; POST /proactive_turn must subtract preflight/ready_host time."""
    import app.agent_server as agent_facade
    import app.agent_server.api_runtime as api_runtime
    import utils.config_manager as config_manager_mod
    from config import nekopower_settings as np_settings

    # 1. Read-only GET /capabilities passes notify_if_exceeded=False so no toast fires.
    quota_calls: list[dict[str, Any]] = []

    class _FakeCM:
        async def aget_agent_quota_status(self, **kwargs: Any) -> dict[str, Any]:
            quota_calls.append(dict(kwargs))
            return {"exceeded": True}

    monkeypatch.setattr(api_runtime, "nekopower_on", lambda: True)
    monkeypatch.setattr(
        agent_facade,
        "_check_agent_api_gate",
        lambda: {"ready": True, "reasons": [], "is_free_version": True},
    )
    monkeypatch.setattr(config_manager_mod, "get_config_manager", lambda: _FakeCM())

    async def _caps_free_ready(**_kw: Any) -> dict[str, Any]:
        return {"ready": True, "supports_images": False, "free": True, "custom_slot": False, "reason": ""}

    monkeypatch.setattr(api_runtime, "_probe_dialogue_model_caps", _caps_free_ready)

    caps_res = await api_runtime.nekopower_dialogue_capabilities(lanlan_name="Xiao8")
    assert caps_res == {"ready": False, "supports_images": False, "reason": "quota_exhausted"}
    assert quota_calls == [{"metered": True, "notify_if_exceeded": False}]

    # 2. POST /proactive_turn subtracts preflight + ready_host elapsed time deterministically,
    #    bounds preflight & ready_host timeouts without lazily constructing the host, handles
    #    overflowing timeout strings safely, and does not mask unexpected host TimeoutError.
    monkeypatch.setattr(np_settings, "DIALOGUE_TURN_MIN_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(
        agent_facade,
        "_check_agent_api_gate",
        lambda: {"ready": True, "reasons": [], "is_free_version": False},
    )

    import time as _real_time
    from types import SimpleNamespace

    clock = [100.0]
    # Replace only api_runtime's module-level ``time`` binding so stdlib ``time.monotonic``
    # (and asyncio's event-loop clock) stays untouched.
    monkeypatch.setattr(
        api_runtime,
        "time",
        SimpleNamespace(monotonic=lambda: clock[0], time=_real_time.time),
    )

    async def _caps_paid_slow(**_kw: Any) -> dict[str, Any]:
        clock[0] += 0.15
        return {"ready": True, "supports_images": False, "free": False, "custom_slot": False, "reason": ""}

    monkeypatch.setattr(api_runtime, "_probe_dialogue_model_caps", _caps_paid_slow)

    seen_timeouts: list[float] = []

    class _RecordingHost:
        async def run_dialogue_turn(self, **kwargs: Any) -> Any:
            seen_timeouts.append(float(kwargs["timeout_seconds"]))
            return channel_mod.DialogueTurnResult(
                ok=True, fallback=False, text="Within budget", session_id="sid-budget"
            )

    async def _slow_ready_host() -> Any:
        clock[0] += 0.15
        return _RecordingHost()

    monkeypatch.setattr(api_runtime, "ready_host", _slow_ready_host)

    r_ok = await api_runtime.nekopower_dialogue_proactive_turn(
        {"lanlan_name": "Xiao8", "prompt_text": "Budget check", "timeout_seconds": 1.0}
    )
    assert r_ok["ok"] is True and r_ok["text"] == "Within budget"
    assert len(seen_timeouts) == 1
    assert seen_timeouts[0] == pytest.approx(0.70, abs=1e-6)

    # Huge / overflowing numeric timeout falls back to default budget instead of raising OverflowError.
    r_overflow = await api_runtime.nekopower_dialogue_proactive_turn(
        {"lanlan_name": "Xiao8", "prompt_text": "Overflow check", "timeout_seconds": 10**400}
    )
    assert r_overflow["ok"] is True
    assert seen_timeouts[-1] == pytest.approx(
        float(np_settings.DIALOGUE_TURN_DEFAULT_TIMEOUT_SECONDS) - 0.30, abs=1e-6
    )

    # Unexpected TimeoutError inside host.run_dialogue_turn maps to runtime_error (not silently 'timeout').
    class _TimeoutRaisingHost:
        async def run_dialogue_turn(self, **_kwargs: Any) -> Any:
            raise asyncio.TimeoutError("unexpected host internal timeout")

    async def _timeout_host() -> Any:
        return _TimeoutRaisingHost()

    monkeypatch.setattr(api_runtime, "ready_host", _timeout_host)
    r_internal_to = await api_runtime.nekopower_dialogue_proactive_turn(
        {"lanlan_name": "Xiao8", "prompt_text": "Internal timeout", "timeout_seconds": 1.0}
    )
    assert r_internal_to["ok"] is False and r_internal_to["fallback"] is True
    assert r_internal_to["reason"] == "runtime_error"

    # Real-clock preflight timeout: hung _probe_dialogue_model_caps times out without building NekoPowerHost.
    monkeypatch.setattr(api_runtime, "time", _real_time)
    ready_called_on_probe_timeout = False

    async def _fail_ready_host() -> Any:
        nonlocal ready_called_on_probe_timeout
        ready_called_on_probe_timeout = True
        return _RecordingHost()

    async def _hung_probe(**_kw: Any) -> dict[str, Any]:
        await asyncio.sleep(10.0)
        return {"ready": True, "supports_images": False, "free": False, "custom_slot": False, "reason": ""}

    monkeypatch.setattr(api_runtime, "ready_host", _fail_ready_host)
    monkeypatch.setattr(api_runtime, "_probe_dialogue_model_caps", _hung_probe)
    r_probe_timeout = await asyncio.wait_for(
        api_runtime.nekopower_dialogue_proactive_turn(
            {"lanlan_name": "Xiao8", "prompt_text": "Hung probe", "timeout_seconds": 0.2}
        ),
        timeout=2.0,
    )
    assert r_probe_timeout["ok"] is False and r_probe_timeout["fallback"] is True
    assert r_probe_timeout["reason"] == "timeout"
    assert ready_called_on_probe_timeout is False

    # If ready_host() hangs past total_budget -> returns fallback timeout promptly.
    async def _fast_probe(**_kw: Any) -> dict[str, Any]:
        return {"ready": True, "supports_images": False, "free": False, "custom_slot": False, "reason": ""}

    async def _hung_ready_host() -> Any:
        await asyncio.sleep(10.0)
        return _RecordingHost()

    monkeypatch.setattr(api_runtime, "_probe_dialogue_model_caps", _fast_probe)
    monkeypatch.setattr(api_runtime, "ready_host", _hung_ready_host)
    r_timeout = await asyncio.wait_for(
        api_runtime.nekopower_dialogue_proactive_turn(
            {"lanlan_name": "Xiao8", "prompt_text": "Hung ready_host", "timeout_seconds": 0.25}
        ),
        timeout=2.0,
    )
    assert r_timeout["ok"] is False and r_timeout["fallback"] is True and r_timeout["reason"] == "timeout"


@pytest.mark.asyncio
async def test_late_closed_dialogue_events_do_not_leak_into_manager_event_queue(tmp_path: Path) -> None:
    """Late EndedEvent(reason='closed') emitted after dialogue listener unregistration must not accumulate in _events."""
    runtimes: list[_FakeDialogueRuntime] = []

    def _make_rt(on_ev: Any, cb: Any) -> _FakeDialogueRuntime:
        rt = _FakeDialogueRuntime(on_ev, cb, reply_text="Quiet reply")
        runtimes.append(rt)
        return rt

    host = NekoPowerHost(
        root=tmp_path / "late_dialogue_event_no_leak",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=_make_rt,
    )
    try:
        assert host.task_agents._pump is None
        res = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Say hi")
        assert res.ok is True and res.session_id is not None
        assert host.task_agents._events.empty()

        # Simulate timeout-path two-event trailing sequence after unregister_dialogue_listener():
        # EndedEvent(reason='aborted') must keep the tombstone active until EndedEvent(reason='closed') arrives.
        runtimes[-1].on_event({"type": "ended", "session_id": res.session_id, "reason": "aborted"})
        assert host.task_agents._events.empty()
        assert res.session_id in host.task_agents._closed_dialogue_sessions

        runtimes[-1].on_event({"type": "ended", "session_id": res.session_id, "reason": "closed"})
        assert host.task_agents._events.empty()
        assert res.session_id not in host.task_agents._closed_dialogue_sessions

        # Ordinary (non-dialogue) task-agent events still enqueue normally.
        runtimes[-1].on_event({"type": "ended", "session_id": "ordinary-task-session", "reason": "completed"})
        assert host.task_agents._events.qsize() == 1
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_persisted_image_refusal_overrides_explicit_supports_images_true(tmp_path: Path) -> None:
    """A persisted lasting image refusal must override explicit supports_images=True across warm, cold, and resolve_dialogue_model."""
    from nekopower.host.role_models import SLOT_NOT_FOUND, SlotUnavailable

    root = tmp_path / "explicit_supports_images_refusal"

    class _EmptySlots:
        async def list(self) -> list[Any]:
            return []

        async def resolve(self, _slot_id: str) -> Any:
            raise SlotUnavailable(SLOT_NOT_FOUND)

        async def tier(self, _host_api: str) -> dict[str, Any] | None:
            return None

    empty_slots = _EmptySlots()

    async def _explicit_vision_model() -> dict[str, Any]:
        return {
            "model": "explicit-vision-model",
            "base_url": "http://127.0.0.1:9992/v1",
            "api_key": "sk-user",
            "supports_images": True,
        }

    runtimes: list[_FakeDialogueRuntime] = []

    def _make_rt(on_ev: Any, cb: Any) -> _FakeDialogueRuntime:
        rt = _FakeDialogueRuntime(on_ev, cb, reply_text="Text reply")
        runtimes.append(rt)
        return rt

    host = NekoPowerHost(
        root=root,
        enabled=lambda: True,
        task_agent_model=_explicit_vision_model,
        model_slots=empty_slots,
        runtime_factory=_make_rt,
    )
    try:
        # Before refusal, warm & cold probes report supports_images=True.
        assert (await host.dialogue_capabilities(lanlan_name="Xiao8"))["supports_images"] is True
        cold_before = await channel_mod.probe_cold_dialogue_capabilities(
            root=root, lanlan_name="Xiao8", slots=empty_slots, agent_config=_explicit_vision_model
        )
        assert cold_before["supports_images"] is True

        # Emit lasting refusal during a dialogue turn.
        host.task_agents.dialogue_runtime()
        runtimes[-1].emit_extra_events = [
            {
                "type": "model_capability",
                "supports_images": False,
                "lasting": True,
                "reason": "image_url rejected",
            }
        ]
        res = await host.run_dialogue_turn(lanlan_name="Xiao8", prompt_text="Check in")
        assert res.ok is True and res.session_id is not None

        # Persisted refusal now overrides explicit supports_images=True in warm, cold, and resolve_dialogue_model.
        assert (await host.dialogue_capabilities(lanlan_name="Xiao8"))["supports_images"] is False
        cold_after = await channel_mod.probe_cold_dialogue_capabilities(
            root=root, lanlan_name="Xiao8", slots=empty_slots, agent_config=_explicit_vision_model
        )
        assert cold_after["supports_images"] is False
        sess = await host.ledger.get_session(res.session_id)
        assert sess is not None
        model_cfg, _is_free, _cols = await host.task_agents.resolve_dialogue_model(
            sess, max_output_tokens=300, request_timeout_seconds=10.0
        )
        assert model_cfg is not None and model_cfg.supports_images is False
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_transient_metering_exception_does_not_latch_midnight_quota_lockout(tmp_path: Path) -> None:
    """A transient exception in record_dialogue_usage fails safe for the turn without latching _quota_out."""
    quota_check_calls = 0

    async def _quota_ok(_cid: str) -> bool:
        nonlocal quota_check_calls
        quota_check_calls += 1
        return True

    async def _flaky_meter(_cid: str) -> bool:
        raise RuntimeError("transient sqlite lock")

    host = NekoPowerHost(
        root=tmp_path / "transient_meter_exception",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "free-access"}
        ),
        task_agent_quota_check=_quota_ok,
        task_agent_meter=_flaky_meter,
        runtime_factory=lambda on_ev, cb: _FakeDialogueRuntime(on_ev, cb, reply_text="Hi"),
    )
    try:
        _binding, sess, _created = await host.ledger.bind_channel_session("Xiao8", "main", "main")
        allowed_now = await host.task_agents.record_dialogue_usage(
            sess.id, free=True, input_tokens=10, output_tokens=5, count_request=True
        )
        assert allowed_now is False
        # Transient exception must NOT have latched _quota_out -> next check_dialogue_quota still calls quota_check and succeeds.
        next_ok, next_reason = await host.task_agents.check_dialogue_quota(sess.id, free=True)
        assert next_ok is True and next_reason == ""
        assert quota_check_calls == 1
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_channel_binding_rejects_rebinding_session_already_bound_to_another_channel(tmp_path: Path) -> None:
    """Enforce strict 1:1 session ownership: a session bound to channel A cannot be bound to channel B."""
    ledger = Ledger(tmp_path / "ledger.db")
    try:
        await ledger.open()
        b_a, sess_a, created_a = await ledger.bind_channel_session("Xiao8", "main", "main")
        assert created_a is True

        # Idempotent re-bind of the same channel to its own session succeeds.
        b_a2, sess_a2, created_a2 = await ledger.bind_channel_session(
            "Xiao8", "main", "main", session_id=sess_a.id
        )
        assert created_a2 is False and b_a2.id == b_a.id and sess_a2.id == sess_a.id

        # Binding a different channel to sess_a.id must fail with ValueError('session_already_bound').
        with pytest.raises(ValueError, match="session_already_bound"):
            await ledger.bind_channel_session("Xiao8", "qq", "group:999", session_id=sess_a.id)

        # Binding an unbound dialogue session to channel B succeeds.
        unbound = await ledger.create_session(name="messenger-qq-group-999", lanlan_name="Xiao8", kind="dialogue")
        b_b, sess_b, created_b = await ledger.bind_channel_session(
            "Xiao8", "qq", "group:999", session_id=unbound.id
        )
        assert created_b is True and b_b.session_id == unbound.id and sess_b.id == unbound.id
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_recent_tasks_redacts_persisted_space_tainted_commission(tmp_path: Path) -> None:
    """recent_tasks must consult persisted commission_is_space_tainted even when in-memory sets and sessions.space_tainted are clean."""
    host = NekoPowerHost(
        root=tmp_path / "recent_tasks_persisted_taint",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0, result={"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-user"}
        ),
        runtime_factory=lambda on_ev, cb: _FakeDialogueRuntime(on_ev, cb, reply_text="Hi"),
    )
    try:
        clean_comm, _ = await host.ledger.create(
            lanlan_name="Xiao8", title="Local build check", dispatch_text="run local build", source="dispatch"
        )
        await host.ledger.transition(clean_comm.id, "working")
        await host.ledger.transition(clean_comm.id, "done", result_summary="Build passed")

        tainted_comm, _ = await host.ledger.create(
            lanlan_name="Xiao8", title="Fetched external webpage", dispatch_text="fetch page", source="dispatch"
        )
        await host.ledger.transition(tainted_comm.id, "working")
        await host.ledger.append_event(
            tainted_comm.id, "tool_start", {"tool_name": "web_fetch", "tool_call_id": "tc-ext-1"}
        )
        await host.ledger.append_event(
            tainted_comm.id, "tool_end", {"tool_name": "web_fetch", "tool_call_id": "tc-ext-1", "is_error": False}
        )
        await host.ledger.transition(tainted_comm.id, "done", result_summary="Untrusted web snippet")

        # Confirm neither in-memory taint tracking nor sessions.space_tainted knows about tainted_comm.
        assert host.task_agents.is_commission_tainted(tainted_comm) is False
        assert await host.ledger.commission_is_space_tainted(tainted_comm.id) is True

        tools_map = host.channels._build_dialogue_tools(
            lanlan_name="Xiao8", language="en", policy=MemoryAccessPolicy(scope="main")
        )
        recent_out = await tools_map["recent_tasks"][1]({"limit": 5})
        assert "Local build check" in recent_out
        assert "Fetched external webpage" not in recent_out
        assert "Untrusted web snippet" not in recent_out
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dialogue_turn_rejects_images_when_runtime_prompt_lacks_images_param(tmp_path: Path) -> None:
    """When images are supplied and the runtime prompt() cannot accept images, return images_unsupported without starting runtime."""
    import base64

    class _TextOnlyPromptRuntime:
        def __init__(self, on_event: Any, _cb: Any) -> None:
            self.on_event = on_event
            self.started: list[Any] = []
            self.prompted: list[str] = []

        async def start(self, spec: Any) -> None:
            self.started.append(spec)
            self.on_event({"type": "started", "session_id": spec.session_id})

        async def prompt(
            self, session_id: str, text: str, *, opening: bool = False, human: bool = True
        ) -> None:
            self.prompted.append(text)
            self.on_event({"type": "ended", "session_id": session_id, "reason": "completed", "stop_reason": "stop", "text": "ok"})

        async def abort(self, _session_id: str) -> None:
            return None

        async def close(self, _session_id: str) -> None:
            return None

    runtimes: list[_TextOnlyPromptRuntime] = []

    def _factory(on_ev: Any, cb: Any) -> _TextOnlyPromptRuntime:
        rt = _TextOnlyPromptRuntime(on_ev, cb)
        runtimes.append(rt)
        return rt

    host = NekoPowerHost(
        root=tmp_path / "runtime_no_images_param",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0,
            result={
                "model": "vision-model",
                "base_url": "http://127.0.0.1:9/v1",
                "api_key": "sk-user",
                "supports_images": True,
            },
        ),
        runtime_factory=_factory,
    )
    try:
        png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")
        res = await host.run_dialogue_turn(
            lanlan_name="Xiao8",
            prompt_text="Look at this",
            images=[{"mime_type": "image/png", "data": png_b64}],
        )
        assert res.ok is False and res.fallback is True and res.reason == "images_unsupported"
        assert sum(len(rt.started) for rt in runtimes) == 0
        assert sum(len(rt.prompted) for rt in runtimes) == 0
    finally:
        await host.shutdown()


def test_validate_inbound_images_rejects_oversized_whitespace_padded_payload() -> None:
    """Oversized whitespace-padded image data is rejected before splitting, while small wrapped base64 still passes."""
    import base64

    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nvalid").decode("ascii")
    wrapped = f"  {png_b64[:8]}\n{png_b64[8:]}  "
    assert channel_mod.validate_inbound_images([{"mime_type": "image/png", "data": wrapped}]) == [
        {"mime_type": "image/png", "data": png_b64}
    ]

    max_b64_chars = ((channel_mod.DIALOGUE_IMAGE_MAX_BYTES * 4) // 3) + 16
    padded_huge = (" " * (max_b64_chars * 2 + 1)) + png_b64
    assert channel_mod.validate_inbound_images([{"mime_type": "image/png", "data": padded_huge}]) == []


@pytest.mark.asyncio
async def test_bind_channel_session_rotation_clears_dirs_and_rejects_historical_session_id(tmp_path: Path) -> None:
    """Rotation clears caller-supplied old dirs so fresh dirs are allocated, and historical session_ids cannot be bound."""
    ledger = Ledger(tmp_path / "ledger_rotate_dirs.db")
    try:
        await ledger.open()
        old_sdir = str(tmp_path / "old_session")
        old_wdir = str(tmp_path / "old_work")
        b1, s1, created1 = await ledger.bind_channel_session(
            "Xiao8", "main", "main", session_dir=old_sdir, workdir=old_wdir
        )
        assert created1 is True
        assert s1.session_dir == old_sdir and s1.workdir == old_wdir

        # Rotate while caller mistakenly passes the previous session's dirs -> must clear to None.
        b2, s2, created2 = await ledger.bind_channel_session(
            "Xiao8", "main", "main", session_dir=old_sdir, workdir=old_wdir, rotate=True
        )
        assert created2 is True and b2.id == b1.id and s2.id != s1.id
        assert s2.session_dir is None and s2.workdir is None

        # Binding another channel key to the rotated-out historical session must fail with session_not_current.
        with pytest.raises(ValueError, match="session_not_current"):
            await ledger.bind_channel_session("Xiao8", "qq", "group:hist", session_id=s1.id)

        # Idempotent call on the current channel still returns the active binding.
        b3, s3, created3 = await ledger.bind_channel_session("Xiao8", "main", "main")
        assert created3 is False and b3.id == b2.id and s3.id == s2.id
    finally:
        await ledger.close()


# ---------------------------------------------------------------------------
# 5. The runtime's "taken" report reaches the caller of a dialogue turn
# ---------------------------------------------------------------------------


class _TakenAfterEndRuntime(_FakeDialogueRuntime):
    """Reports the prompt as taken only while its session is being closed, after ``ended``."""

    async def close(self, session_id: str) -> None:
        self.on_event({"type": "taken", "session_id": session_id, "inputs": 1, "late": True})
        await super().close(session_id)


def _taken_host(tmp_path: Path, runtime_cls: type[_FakeDialogueRuntime], **runtime_kwargs: Any) -> NekoPowerHost:
    async def _fake_model() -> dict[str, Any]:
        return {"model": "fake-agent-model", "base_url": "http://127.0.0.1:9/v1", "api_key": "free-key"}

    return NekoPowerHost(
        root=tmp_path / "nekopower",
        enabled=lambda: True,
        task_agent_model=_fake_model,
        runtime_factory=lambda on_event, cb: runtime_cls(on_event, cb, **runtime_kwargs),
        memory_bridge=_FakeMemoryBridge(),
    )


@pytest.mark.asyncio
async def test_a_taken_event_is_reported_once_with_the_session_it_was_taken_in(tmp_path: Path) -> None:
    host = _taken_host(
        tmp_path,
        _FakeDialogueRuntime,
        emit_extra_events=({"type": "taken", "inputs": 1}, {"type": "taken", "inputs": 2}),
    )
    taken: list[str] = []

    async def _on_taken(session_id: str) -> None:
        taken.append(session_id)

    try:
        res = await host.channels.run_dialogue_turn(
            lanlan_name="Xiao8", session_key="main", prompt_text="hello", on_prompt_taken=_on_taken
        )
        assert res.ok is True and res.session_id
        assert taken == [res.session_id]
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_a_turn_whose_prompt_was_never_taken_reports_nothing(tmp_path: Path) -> None:
    host = _taken_host(tmp_path, _FakeDialogueRuntime)
    taken: list[str] = []

    async def _on_taken(session_id: str) -> None:
        taken.append(session_id)

    try:
        res = await host.channels.run_dialogue_turn(
            lanlan_name="Xiao8", session_key="main", prompt_text="hello", on_prompt_taken=_on_taken
        )
        assert res.ok is True
        assert taken == []
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_a_marker_that_cannot_be_kept_does_not_fail_the_turn(tmp_path: Path) -> None:
    host = _taken_host(tmp_path, _FakeDialogueRuntime, emit_extra_events=({"type": "taken", "inputs": 1},))
    attempts: list[str] = []

    async def _on_taken(session_id: str) -> None:
        attempts.append(session_id)
        raise RuntimeError("the ledger is locked")

    try:
        res = await host.channels.run_dialogue_turn(
            lanlan_name="Xiao8", session_key="main", prompt_text="hello", on_prompt_taken=_on_taken
        )
        assert res.ok is True and "breather" in res.text
        assert attempts == [res.session_id]
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_a_taken_event_that_arrives_while_the_session_closes_is_still_reported(tmp_path: Path) -> None:
    host = _taken_host(tmp_path, _TakenAfterEndRuntime)
    taken: list[str] = []

    async def _on_taken(session_id: str) -> None:
        taken.append(session_id)

    try:
        res = await host.channels.run_dialogue_turn(
            lanlan_name="Xiao8", session_key="main", prompt_text="hello", on_prompt_taken=_on_taken
        )
        assert res.ok is True and res.session_id
        assert taken == [res.session_id]
    finally:
        await host.shutdown()


class _StartFailsThenLateTakenRuntime(_FakeDialogueRuntime):
    """Fails to start (so the prompt is never sent), then reports a stale ``taken`` while closing."""

    async def start(self, spec: Any) -> None:
        self.started_specs.append(spec)
        self.on_event({"type": "error", "session_id": spec.session_id, "message": "start_failed"})

    async def close(self, session_id: str) -> None:
        self.on_event({"type": "taken", "session_id": session_id, "inputs": 1})
        await super().close(session_id)


class _UsageOnCloseRuntime(_FakeDialogueRuntime):
    """Reports one more usage event while its session is being closed."""

    async def close(self, session_id: str) -> None:
        self.on_event({"type": "usage", "session_id": session_id, "input": 10, "output": 5})
        await super().close(session_id)


@pytest.mark.asyncio
async def test_a_stale_taken_event_is_ignored_when_the_prompt_was_never_sent(tmp_path: Path) -> None:
    host = _taken_host(tmp_path, _StartFailsThenLateTakenRuntime)
    taken: list[str] = []

    async def _on_taken(session_id: str) -> None:
        taken.append(session_id)

    try:
        res = await host.channels.run_dialogue_turn(
            lanlan_name="Xiao8", session_key="main", prompt_text="hello", on_prompt_taken=_on_taken
        )
        assert res.ok is False
        assert taken == []
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_a_taken_event_that_arrives_while_earlier_close_events_flush_is_still_reported(
    tmp_path: Path,
) -> None:
    host = _taken_host(tmp_path, _UsageOnCloseRuntime)
    taken: list[str] = []
    original_record = host.task_agents.record_dialogue_usage

    async def _record(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("input_tokens") == 10 and kwargs.get("output_tokens") == 5:
            # The close-time usage event is being flushed: the runtime reports ``taken`` now,
            # after the first drain but before the listener is detached.
            await asyncio.sleep(0)
            host.task_agents.dialogue_runtime().on_event(
                {"type": "taken", "session_id": args[0], "inputs": 1}
            )
        return await original_record(*args, **kwargs)

    host.task_agents.record_dialogue_usage = _record  # type: ignore[method-assign]

    async def _on_taken(session_id: str) -> None:
        taken.append(session_id)

    try:
        res = await host.channels.run_dialogue_turn(
            lanlan_name="Xiao8", session_key="main", prompt_text="hello", on_prompt_taken=_on_taken
        )
        assert res.ok is True and res.session_id
        assert taken == [res.session_id]
    finally:
        await host.shutdown()


class _TakenAndUsageOnCloseRuntime(_FakeDialogueRuntime):
    """Reports ``taken`` and then one more usage event while its session is being closed."""

    async def close(self, session_id: str) -> None:
        self.on_event({"type": "taken", "session_id": session_id, "inputs": 1})
        self.on_event({"type": "usage", "session_id": session_id, "input": 10, "output": 5})
        await super().close(session_id)


@pytest.mark.asyncio
async def test_close_cleanup_persists_usage_before_recording_prompt_taken(tmp_path: Path) -> None:
    host = _taken_host(tmp_path, _TakenAndUsageOnCloseRuntime)
    order: list[str] = []
    original_record = host.task_agents.record_dialogue_usage

    async def _record(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("input_tokens") == 10 and kwargs.get("output_tokens") == 5:
            order.append("usage")
        return await original_record(*args, **kwargs)

    host.task_agents.record_dialogue_usage = _record  # type: ignore[method-assign]

    async def _on_taken(session_id: str) -> None:
        order.append("taken")

    try:
        res = await host.channels.run_dialogue_turn(
            lanlan_name="Xiao8", session_key="main", prompt_text="hello", on_prompt_taken=_on_taken
        )
        assert res.ok is True
        assert order == ["usage", "taken"]
    finally:
        await host.shutdown()


class _TakenCapAndUsageOnCloseRuntime(_FakeDialogueRuntime):
    """Reports ``taken``, a capability event and one more usage event while its session is being closed."""

    async def close(self, session_id: str) -> None:
        self.on_event({"type": "taken", "session_id": session_id, "inputs": 1})
        self.on_event({"type": "model_capability", "session_id": session_id, "supports_images": True, "close": True})
        self.on_event({"type": "usage", "session_id": session_id, "input": 10, "output": 5})
        await super().close(session_id)


def _hook_close_cleanup(host: NekoPowerHost, *, usage=None, cap=None) -> None:
    """Wrap the usage and capability writes; the hooks only see the close-time events."""
    original_record = host.task_agents.record_dialogue_usage
    original_cap = host.task_agents.record_dialogue_model_capability

    async def _record(*args: Any, **kwargs: Any) -> Any:
        if usage is not None and kwargs.get("input_tokens") == 10 and kwargs.get("output_tokens") == 5:
            await usage()
        return await original_record(*args, **kwargs)

    async def _cap(*args: Any, **kwargs: Any) -> Any:
        if cap is not None and (kwargs.get("event") or {}).get("close"):
            await cap()
        return await original_cap(*args, **kwargs)

    host.task_agents.record_dialogue_usage = _record  # type: ignore[method-assign]
    host.task_agents.record_dialogue_model_capability = _cap  # type: ignore[method-assign]


@pytest.mark.asyncio
async def test_close_cleanup_persists_usage_then_capability_then_prompt_taken(tmp_path: Path) -> None:
    host = _taken_host(tmp_path, _TakenCapAndUsageOnCloseRuntime)
    order: list[str] = []

    async def _usage() -> None:
        order.append("usage")

    async def _cap() -> None:
        order.append("cap")

    _hook_close_cleanup(host, usage=_usage, cap=_cap)

    async def _on_taken(session_id: str) -> None:
        order.append("taken")

    try:
        res = await host.channels.run_dialogue_turn(
            lanlan_name="Xiao8", session_key="main", prompt_text="hello", on_prompt_taken=_on_taken
        )
        assert res.ok is True
        assert order == ["usage", "cap", "taken"]
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_close_cleanup_failures_do_not_block_the_marker_or_the_turn(tmp_path: Path) -> None:
    host = _taken_host(tmp_path, _TakenCapAndUsageOnCloseRuntime)
    taken: list[str] = []

    async def _boom() -> None:
        raise RuntimeError("ledger unavailable")

    _hook_close_cleanup(host, usage=_boom, cap=_boom)

    async def _on_taken(session_id: str) -> None:
        taken.append(session_id)

    try:
        res = await host.channels.run_dialogue_turn(
            lanlan_name="Xiao8", session_key="main", prompt_text="hello", on_prompt_taken=_on_taken
        )
        assert res.ok is True and res.session_id
        assert taken == [res.session_id]
        # Cleanup still detached the listener after the failed writes.
        assert res.session_id not in host.task_agents._dialogue_listeners
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_close_cleanup_gives_up_at_its_deadline_before_the_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(channel_mod, "_STATUS_CLEANUP_TIMEOUT_SECONDS", 0.2)
    host = _taken_host(tmp_path, _TakenCapAndUsageOnCloseRuntime)
    order: list[str] = []

    async def _hang() -> None:
        order.append("usage")
        await asyncio.Event().wait()

    async def _cap() -> None:
        order.append("cap")

    _hook_close_cleanup(host, usage=_hang, cap=_cap)

    async def _on_taken(session_id: str) -> None:
        order.append("taken")

    try:
        res = await asyncio.wait_for(
            host.channels.run_dialogue_turn(
                lanlan_name="Xiao8", session_key="main", prompt_text="hello", on_prompt_taken=_on_taken
            ),
            timeout=10,
        )
        assert res.ok is True
        # The hung usage write used up the cleanup deadline: nothing after it in the flush ran.
        assert order == ["usage"]
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_close_cleanup_deadline_is_shared_across_refills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(channel_mod, "_STATUS_CLEANUP_TIMEOUT_SECONDS", 0.5)
    host = _taken_host(tmp_path, _UsageOnCloseRuntime)
    flushes = 0

    async def _refill() -> None:
        # Every flush is slow and queues one more close-time usage event, so the queue never runs
        # dry: only a deadline shared by all rounds ends the cleanup.
        nonlocal flushes
        flushes += 1
        await asyncio.sleep(0.05)
        host.task_agents.dialogue_runtime().on_event(
            {"type": "usage", "session_id": res_session[0], "input": 10, "output": 5}
        )

    res_session: list[str] = []
    original_record = host.task_agents.record_dialogue_usage

    async def _record(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("input_tokens") == 10 and kwargs.get("output_tokens") == 5:
            if not res_session:
                res_session.append(args[0])
            await _refill()
            # Skip real SQLite writes on synthetic refills so a slow runner cannot exhaust
            # the cleanup deadline on the first round alone.
            return True
        return await original_record(*args, **kwargs)

    host.task_agents.record_dialogue_usage = _record  # type: ignore[method-assign]

    try:
        started = time.monotonic()
        res = await asyncio.wait_for(
            host.channels.run_dialogue_turn(lanlan_name="Xiao8", session_key="main", prompt_text="hello"),
            timeout=10,
        )
        assert res.ok is True
        assert flushes >= 2
        assert time.monotonic() - started < 5
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_close_cleanup_does_not_drain_usage_after_deadline_expires(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _taken_host(tmp_path, _UsageOnCloseRuntime)
    persisted: list[tuple[int, int]] = []
    original_record = host.task_agents.record_dialogue_usage

    async def _record(*args: Any, **kwargs: Any) -> Any:
        persisted.append((int(kwargs.get("input_tokens") or 0), int(kwargs.get("output_tokens") or 0)))
        return await original_record(*args, **kwargs)

    host.task_agents.record_dialogue_usage = _record  # type: ignore[method-assign]
    sink: dict[str, Any] = {}

    try:
        with monkeypatch.context() as mp:
            mp.setattr(channel_mod, "_STATUS_CLEANUP_TIMEOUT_SECONDS", 0.0)
            res = await host.channels.run_dialogue_turn(
                lanlan_name="Xiao8", session_key="main", prompt_text="hello", usage_sink=sink
            )
        assert res.ok is True
        # Only the in-turn usage (120, 45) was persisted; the close-time usage (10, 5) must not
        # be drained into DialogueTurnResult or usage_sink once the cleanup deadline is already spent.
        assert persisted == [(120, 45)]
        assert res.tokens_used == 165
        assert sink.get("tokens_used") == 165
        assert sink.get("started") is True
    finally:
        await host.shutdown()


class _TakenMidTurnAndOnCloseRuntime(_FakeDialogueRuntime):
    """Emits ``taken`` mid-turn without ending, then emits ``taken`` again during close."""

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
        self.on_event({"type": "taken", "session_id": session_id, "inputs": 1})

    async def close(self, session_id: str) -> None:
        self.on_event({"type": "taken", "session_id": session_id, "inputs": 2})
        await super().close(session_id)


@pytest.mark.asyncio
async def test_cancelled_prompt_taken_callback_resets_flag_for_later_taken(tmp_path: Path) -> None:
    host = _taken_host(tmp_path, _TakenMidTurnAndOnCloseRuntime)
    first_entered = asyncio.Event()
    attempts: list[str] = []
    completed: list[str] = []

    async def _on_taken(session_id: str) -> None:
        attempts.append(session_id)
        if len(attempts) == 1:
            first_entered.set()
            await asyncio.Event().wait()
        completed.append(session_id)

    try:
        turn_task = asyncio.create_task(
            host.channels.run_dialogue_turn(
                lanlan_name="Xiao8",
                session_key="main",
                prompt_text="hello",
                timeout_seconds=10.0,
                on_prompt_taken=_on_taken,
            )
        )
        await asyncio.wait_for(first_entered.wait(), timeout=10.0)
        turn_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn_task
        assert len(attempts) == 2
        assert completed == [attempts[0]]
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_owner_memo_bridge_passes_account_to_cache() -> None:
    from app.agent_server.nekopower_mount import HttpMemoryBridge

    client = _FakeAsyncHttpClient({("POST", "/cache/Xiao8"): _FakeResponse(200, {"status": "cached"})})
    bridge = HttpMemoryBridge(base_url="http://127.0.0.1:48912", client_provider=lambda: client)
    result = await bridge.write_owner_dm_memo(
        "Xiao8", platform="qq", sender_id="owner1",
        idempotency_key="owner-dm-memo:abc123def456-99", memo_text="memo")
    assert result["ok"] is True
    assert client.calls[-1][2]["owner_dm_account_id"] == "qq:owner1"
