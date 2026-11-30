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

"""Unit tests for LOOP-13 (opt-in model fallback slot) and CODEX-11 (streaming read-only tool pre-dispatch)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from config import nekopower_settings
from nekopower.host import role_models
from nekopower.host.role_models import PluginModelSlots, RoleModels, RoleModelStore, configured_fallback_model_slot
from nekopower.host.task_agents.manager import TaskAgentManager
from nekopower.runtime import protocol
from nekopower.runtime.host import HostCallbacks, NoHost
from nekopower.runtime.loop.events import (
    MessageEndEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
    ToolExecutionUpdateEvent,
)
from nekopower.runtime.loop.harness import SimpleCancellationToken
from nekopower.runtime.loop.loop import MAX_PARALLEL_TOOL_CALLS, run_agent_loop
from nekopower.runtime.loop.messages import (
    AgentMessage,
    AssistantMessage,
    ImageContent,
    TextContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from nekopower.runtime.loop.provider_events import (
    AssistantDoneEvent,
    AssistantErrorEvent,
    AssistantMessageEvent,
    AssistantStartEvent,
    ToolCallEndEvent,
)
from nekopower.runtime.loop.tools import AgentTool, AgentToolResult
from nekopower.runtime.loop.types import JSONValue
from nekopower.runtime.model import (
    _IMAGE_WITHHELD,
    ContextOverflowError,
    LLMClientProvider,
    ModelFallbackInfo,
    ModelRequestError,
    _ResponseBuilder,
)
from nekopower.runtime.protocol import (
    ModelConfig,
    ModelFallbackEvent,
    StartCommand,
    TaskAgentSpec,
    dump,
    parse_command,
    parse_event,
)
from nekopower.runtime.session import TaskAgentSession
from nekopower.runtime.tools import STREAM_PRE_DISPATCH_TOOLS, build_tools
from nekopower.runtime.tools.base import INVALID_ARGUMENTS_KEY, SpillStore, ToolContext
from nekopower.runtime.tools.jobs import JobRegistry
from nekopower.runtime.tools.plan import PlanState
from nekopower.runtime.tools.todo import TodoState
from plugin.server.domain.model_config import ModelSlot, PluginModelsConfig
from plugin.server.infrastructure.model_config_store import CONFIG_FILENAME
from tests.unit.nekopower.fakes import Recorder, ScriptedLLM, call, finish, make_spec, open_session, say, usage
from tests.unit.nekopower.loop_event_helpers import assistant_done, assistant_error, assistant_start, tool_call_end
from utils.file_utils import atomic_write_json
from utils.llm_client.messages import LLMStreamChunk


class _HttpError(Exception):
    def __init__(self, status_code: int, message: str = "upstream failure") -> None:
        super().__init__(message)
        self.status_code = status_code


class _FakeConfigManager:
    def __init__(self, root: Path, tiers: dict[str, dict[str, Any]]) -> None:
        self.config_dir = root / "config"
        self.tiers = tiers

    def get_runtime_config_path(self, filename: str) -> Path:
        return self.config_dir / filename

    def save_json_config(self, filename: str, data: Any) -> None:
        raise AssertionError("tests must not write slot config")

    def get_model_api_config(self, model_type: str) -> dict[str, Any]:
        return dict(self.tiers.get(model_type, {}))


def _write_slots(manager: _FakeConfigManager, slots: dict[str, ModelSlot]) -> None:
    manager.config_dir.mkdir(parents=True, exist_ok=True)
    document = PluginModelsConfig(slots=slots).model_dump(mode="json")
    atomic_write_json(manager.get_runtime_config_path(CONFIG_FILENAME), document)


# ---------------------------------------------------------------------------
# Part 1 (LOOP-13): Protocol, Config, Host Wiring
# ---------------------------------------------------------------------------


def test_model_config_fallback_default_off_redaction_and_roundtrip(tmp_path: Path) -> None:
    primary_only = ModelConfig(model="primary-model", api_key="sk-primary-secret")
    assert primary_only.fallback_model is None
    assert "fallback_model" not in primary_only.model_dump(mode="json")

    fallback = ModelConfig(
        model="fallback-model",
        base_url="http://fallback.test/v1",
        api_key="sk-fallback-secret",
        context_window=32_000,
        max_output_tokens=4_096,
    )
    paired = ModelConfig(
        model="primary-model",
        base_url="http://primary.test/v1",
        api_key="sk-primary-secret",
        context_window=128_000,
        fallback_model=fallback,
    )
    rendered = repr(paired)
    assert "sk-primary-secret" not in rendered
    assert "sk-fallback-secret" not in rendered

    with pytest.raises(ValidationError, match="cannot chain"):
        ModelConfig(
            model="grandparent",
            fallback_model=ModelConfig(
                model="parent",
                fallback_model=ModelConfig(model="child"),
            ),
        )

    cmd = StartCommand(
        spec=TaskAgentSpec(
            session_id="s-fallback",
            workdir=str(tmp_path),
            session_dir=str(tmp_path / "sess"),
            model=paired,
        )
    )
    parsed_cmd = parse_command(dump(cmd))
    assert isinstance(parsed_cmd, StartCommand)
    assert parsed_cmd.spec.model.fallback_model is not None
    assert parsed_cmd.spec.model.fallback_model.model == "fallback-model"
    assert parsed_cmd.spec.model.fallback_model.context_window == 32_000

    evt = ModelFallbackEvent(
        session_id="s-fallback",
        seq=5,
        from_model="primary-model",
        to_model="fallback-model",
        reason="server_error",
        status_code=503,
        window_shrunk=True,
        from_context_window=128_000,
        to_context_window=32_000,
        compacted=True,
        adjusted_max_tokens=4_096,
    )
    wire_evt = dump(evt)
    assert "api_key" not in wire_evt
    assert "base_url" not in wire_evt
    parsed_evt = parse_event(wire_evt)
    assert isinstance(parsed_evt, ModelFallbackEvent)
    assert parsed_evt.from_model == "primary-model"
    assert parsed_evt.to_model == "fallback-model"
    assert parsed_evt.status_code == 503
    assert parsed_evt.window_shrunk is True
    assert parsed_evt.compacted is True
    assert parsed_evt.adjusted_max_tokens == 4_096


async def test_host_fallback_model_slot_default_off_and_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert nekopower_settings.TASK_AGENT_FALLBACK_MODEL_SLOT == ""
    monkeypatch.delenv("NEKO_TASK_AGENT_FALLBACK_MODEL_SLOT", raising=False)
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_FALLBACK_MODEL_SLOT", "")
    assert configured_fallback_model_slot() == ""

    backup_slot_id = "slot_" + "b" * 32
    same_slot_id = "slot_" + "a" * 32
    cm = _FakeConfigManager(
        tmp_path,
        {
            "agent": {
                "model": "primary-model",
                "base_url": "http://primary.test/v1",
                "api_key": "sk-primary",
                "provider_type": "openai_compatible",
            },
            "memory": {
                "model": "memory-backup-model",
                "base_url": "http://memory.test/v1",
                "api_key": "sk-memory-backup",
                "provider_type": "openai_compatible",
                "context_window": 64_000,
            },
        },
    )
    _write_slots(
        cm,
        {
            same_slot_id: ModelSlot(
                name="Primary follow",
                source="host_follow",
                host_api="agent",
                capabilities=["text", "tool_calling"],
            ),
            backup_slot_id: ModelSlot(
                name="Dedicated fallback",
                protocol="openai_chat",
                base_url="http://backup.test/v1",
                model="backup-model",
                api_key="sk-backup-slot",
                capabilities=["text", "tool_calling", "image_input"],
            ),
        },
    )

    async def _agent_cfg() -> dict[str, Any]:
        return dict(cm.tiers["agent"])

    async def _default_of(_preset: str, _project: str | None) -> str:
        return role_models.AGENT

    roles = RoleModels(
        store=RoleModelStore(tmp_path / "roles.json"),
        slots=PluginModelSlots(cm),
        agent_config=_agent_cfg,
        default_of=_default_of,
    )
    primary = dict(cm.tiers["agent"])

    # Default OFF: returns None.
    assert await roles.resolve_fallback(primary=primary) is None

    # Same (base_url, model) as primary: suppressed to avoid redundant hop.
    assert await roles.resolve_fallback(same_slot_id, primary=primary) is None
    assert await roles.resolve_fallback("agent", primary=primary) is None

    # Distinct slot_* target resolves cleanly.
    fb_slot = await roles.resolve_fallback(backup_slot_id, primary=primary)
    assert fb_slot is not None
    assert fb_slot["model"] == "backup-model"
    assert fb_slot["base_url"] == "http://backup.test/v1"
    assert fb_slot.get("supports_images") is not False

    # Distinct host tier ("memory") resolves cleanly via env override.
    monkeypatch.setenv("NEKO_TASK_AGENT_FALLBACK_MODEL_SLOT", "memory")
    assert configured_fallback_model_slot() == "memory"
    fb_tier = await roles.resolve_fallback(primary=primary)
    assert fb_tier is not None
    assert fb_tier["model"] == "memory-backup-model"
    assert fb_tier["base_url"] == "http://memory.test/v1"

    # Unknown/missing slot fails open and returns None without breaking primary.
    assert await roles.resolve_fallback("slot_" + "f" * 32, primary=primary) is None
    assert await roles.resolve_fallback("nonexistent_tier", primary=primary) is None


async def test_manager_model_of_wires_fallback_only_when_enabled_and_distinct(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cm = _FakeConfigManager(
        tmp_path,
        {
            "agent": {
                "model": "primary-model",
                "base_url": "http://primary.test/v1",
                "api_key": "sk-primary",
                "provider_type": "openai_compatible",
            },
            "memory": {
                "model": "fallback-memory-model",
                "base_url": "http://memory.test/v1",
                "api_key": "sk-memory-secret",
                "provider_type": "openai_compatible",
            },
        },
    )
    _write_slots(cm, {})

    async def _agent_cfg() -> dict[str, Any]:
        return dict(cm.tiers["agent"])

    async def _default_of(_preset: str, _project: str | None) -> str:
        return role_models.AGENT

    manager = TaskAgentManager.__new__(TaskAgentManager)
    manager.role_models = RoleModels(
        store=RoleModelStore(tmp_path / "roles.json"),
        slots=PluginModelSlots(cm),
        agent_config=_agent_cfg,
        default_of=_default_of,
    )

    async def _sees_images(_cfg: dict[str, Any]) -> bool:
        return False

    async def _context_window(_cfg: dict[str, Any]) -> int:
        return 64_000

    async def _compact_at(_cfg: dict[str, Any]) -> int | None:
        return None

    manager._sees_images = _sees_images  # type: ignore[method-assign]
    manager._context_window = _context_window  # type: ignore[method-assign]
    manager._compact_at = _compact_at  # type: ignore[method-assign]

    primary_cfg = dict(cm.tiers["agent"])

    # Disabled by default.
    monkeypatch.delenv("NEKO_TASK_AGENT_FALLBACK_MODEL_SLOT", raising=False)
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_FALLBACK_MODEL_SLOT", "")
    model_off = await manager._model_of(primary_cfg)
    assert model_off.model == "primary-model"
    assert model_off.fallback_model is None

    # Opt-in enabled to distinct host tier.
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_FALLBACK_MODEL_SLOT", "memory")
    model_on = await manager._model_of(primary_cfg)
    assert model_on.fallback_model is not None
    assert model_on.fallback_model.model == "fallback-memory-model"
    assert model_on.fallback_model.base_url == "http://memory.test/v1"

    # Explicit opt-out (used by idle compaction / model-switch precompaction).
    model_pinned = await manager._model_of(primary_cfg, resolve_fallback=False)
    assert model_pinned.fallback_model is None

    # Same target as primary produces fallback_model=None.
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_FALLBACK_MODEL_SLOT", "agent")
    model_same = await manager._model_of(primary_cfg)
    assert model_same.fallback_model is None


# ---------------------------------------------------------------------------
# Part 1 (LOOP-13): Runtime Fallback Execution & Window Shrink Guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status_code", "message", "expected_reason", "primary_attempts"),
    [
        (429, "Rate limit exceeded, retry after 2s", "rate_limit", 1),
        (529, "Service overloaded", "overloaded", 3),  # 1 initial + 2 stream retries
        (500, "Internal Server Error", "server_error", 1),
        (502, "Bad Gateway", "server_error", 1),
        (503, "Service Unavailable", "server_error", 1),
        (504, "Gateway Timeout", "server_error", 1),
    ],
)
async def test_runtime_fallback_triggers_on_429_529_5xx_only_after_retries(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    message: str,
    expected_reason: str,
    primary_attempts: int,
) -> None:
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_STREAM_MAX_RETRIES", 2)

    async def _fast_sleep(_delay: float, _signal: Any) -> None:
        return None

    monkeypatch.setattr("nekopower.runtime.model._sleep_cancellable", _fast_sleep)

    primary_llm = ScriptedLLM([[_HttpError(status_code, message)] for _ in range(primary_attempts)])
    fallback_llm = ScriptedLLM([[say("recovered via fallback"), finish()]])
    fallback_infos: list[ModelFallbackInfo] = []

    cfg = ModelConfig(
        model="primary-model",
        base_url="http://primary.test/v1",
        api_key="sk-primary-secret",
        fallback_model=ModelConfig(
            model="fallback-model",
            base_url="http://fallback.test/v1",
            api_key="sk-fallback-secret",
        ),
    )

    async def primary_factory() -> ScriptedLLM:
        return primary_llm

    async def fallback_factory() -> ScriptedLLM:
        return fallback_llm

    provider = LLMClientProvider(
        cfg,
        client_factory=primary_factory,
        fallback_client_factory=fallback_factory,
        on_model_fallback=fallback_infos.append,
    )
    events = [
        ev
        async for ev in provider.stream_response(
            model="primary-model",
            system="SYSTEM",
            messages=[UserMessage(content="hello")],
            tools=[],
        )
    ]

    done = [ev for ev in events if isinstance(ev, AssistantDoneEvent)]
    assert len(done) == 1
    assert done[0].message.text == "recovered via fallback"
    assert done[0].message.model == "fallback-model"
    assert len(primary_llm.requests) == primary_attempts
    assert len(fallback_llm.requests) == 1
    assert len(fallback_infos) == 1
    info = fallback_infos[0]
    assert info.from_model == "primary-model"
    assert info.to_model == "fallback-model"
    assert info.reason == expected_reason
    assert info.status_code == status_code
    assert info.window_shrunk is False
    assert "sk-fallback-secret" not in repr(info)
    assert "sk-primary-secret" not in repr(info)


async def test_runtime_fallback_zero_calls_when_unset_or_primary_succeeds() -> None:
    primary_llm = ScriptedLLM([[say("primary ok"), finish()]])
    fallback_called = False

    async def primary_factory() -> ScriptedLLM:
        return primary_llm

    async def fallback_factory() -> ScriptedLLM:
        nonlocal fallback_called
        fallback_called = True
        return ScriptedLLM([])

    cfg = ModelConfig(
        model="primary-model",
        fallback_model=ModelConfig(model="fallback-model", base_url="http://fb.test/v1"),
    )
    provider = LLMClientProvider(
        cfg,
        client_factory=primary_factory,
        fallback_client_factory=fallback_factory,
    )
    events = [
        ev
        async for ev in provider.stream_response(
            model="primary-model",
            system="SYSTEM",
            messages=[UserMessage(content="hi")],
            tools=[],
        )
    ]
    assert any(isinstance(ev, AssistantDoneEvent) and ev.message.text == "primary ok" for ev in events)
    assert fallback_called is False
    assert provider.last_fallback_info is None

    # Without fallback_model configured, a 503 fails without any fallback hop.
    failing_primary = ScriptedLLM([[_HttpError(503, "Service Unavailable")]])

    async def failing_factory() -> ScriptedLLM:
        return failing_primary

    provider_no_fb = LLMClientProvider(ModelConfig(model="primary-model"), client_factory=failing_factory)
    err_events = [
        ev
        async for ev in provider_no_fb.stream_response(
            model="primary-model",
            system="SYSTEM",
            messages=[UserMessage(content="hi")],
            tools=[],
        )
    ]
    assert any(isinstance(ev, AssistantErrorEvent) for ev in err_events)
    assert len(failing_primary.requests) == 1


@pytest.mark.parametrize(
    ("exc", "raises_cls"),
    [
        (_HttpError(401, "Invalid API key"), None),
        (_HttpError(403, "PermissionDeniedError"), None),
        (_HttpError(402, "Payment required"), None),
        (_HttpError(429, "You exceeded your current quota (insufficient_quota)"), None),
        (_HttpError(400, "maximum context length is 8192 tokens"), ContextOverflowError),
        (_HttpError(404, "Not found"), None),
    ],
)
async def test_runtime_fallback_never_triggers_on_ineligible_errors(
    exc: Exception, raises_cls: type[Exception] | None
) -> None:
    primary_llm = ScriptedLLM([[exc]])
    fallback_llm = ScriptedLLM([[say("should never run"), finish()]])

    async def primary_factory() -> ScriptedLLM:
        return primary_llm

    async def fallback_factory() -> ScriptedLLM:
        return fallback_llm

    provider = LLMClientProvider(
        ModelConfig(
            model="primary-model",
            fallback_model=ModelConfig(model="fallback-model", base_url="http://fb.test/v1"),
        ),
        client_factory=primary_factory,
        fallback_client_factory=fallback_factory,
    )
    if raises_cls is not None:
        with pytest.raises(raises_cls):
            _ = [
                ev
                async for ev in provider.stream_response(
                    model="primary-model",
                    system="SYSTEM",
                    messages=[UserMessage(content="hi")],
                    tools=[],
                )
            ]
    else:
        events = [
            ev
            async for ev in provider.stream_response(
                model="primary-model",
                system="SYSTEM",
                messages=[UserMessage(content="hi")],
                tools=[],
            )
        ]
        assert any(isinstance(ev, AssistantErrorEvent) for ev in events)
    assert len(fallback_llm.requests) == 0
    assert provider.last_fallback_info is None


async def test_runtime_fallback_never_triggers_after_output_and_is_single_hop() -> None:
    # Case 1: Mid-stream error after visible output MUST NOT fall back.
    primary_after_out = ScriptedLLM([[say("partial "), _HttpError(503, "dropped")]])
    fallback_after_out = ScriptedLLM([[say("nope"), finish()]])

    async def p1() -> ScriptedLLM:
        return primary_after_out

    async def f1() -> ScriptedLLM:
        return fallback_after_out

    provider1 = LLMClientProvider(
        ModelConfig(
            model="primary-model",
            fallback_model=ModelConfig(model="fallback-model", base_url="http://fb.test/v1"),
        ),
        client_factory=p1,
        fallback_client_factory=f1,
    )
    events1 = [
        ev
        async for ev in provider1.stream_response(
            model="primary-model",
            system="SYSTEM",
            messages=[UserMessage(content="hi")],
            tools=[],
        )
    ]
    assert any(isinstance(ev, AssistantErrorEvent) for ev in events1)
    assert len(fallback_after_out.requests) == 0

    # Case 2: Fallback also returns 503 -> single-hop only, no infinite loop!
    primary_503 = ScriptedLLM([[_HttpError(503, "primary down")]])
    fallback_503 = ScriptedLLM([[_HttpError(503, "fallback down")]])

    async def p2() -> ScriptedLLM:
        return primary_503

    async def f2() -> ScriptedLLM:
        return fallback_503

    provider2 = LLMClientProvider(
        ModelConfig(
            model="primary-model",
            fallback_model=ModelConfig(model="fallback-model", base_url="http://fb.test/v1"),
        ),
        client_factory=p2,
        fallback_client_factory=f2,
    )
    events2 = [
        ev
        async for ev in provider2.stream_response(
            model="primary-model",
            system="SYSTEM",
            messages=[UserMessage(content="hi")],
            tools=[],
        )
    ]
    assert any(isinstance(ev, AssistantErrorEvent) for ev in events2)
    assert len(primary_503.requests) == 1
    assert len(fallback_503.requests) == 1


async def test_runtime_fallback_window_shrink_guard_standalone() -> None:
    # 1. Tight smaller window: safely clamps max_completion_tokens and succeeds.
    primary_tight = ScriptedLLM([[_HttpError(503, "unavailable")]])
    fallback_tight = ScriptedLLM([[say("ok in smaller window"), finish()]])
    infos_tight: list[ModelFallbackInfo] = []

    async def p_tight() -> ScriptedLLM:
        return primary_tight

    async def f_tight() -> ScriptedLLM:
        return fallback_tight

    # Two messages (~1600 tokens each, below the 4096 // 2 per-part cap) total ~3200 tokens,
    # leaving ~640 tokens of output room in the 4096-token fallback window.
    part_text = ("alpha beta gamma delta epsilon " * 260).strip()
    provider_tight = LLMClientProvider(
        ModelConfig(
            model="big-primary",
            context_window=64_000,
            max_output_tokens=8_192,
            fallback_model=ModelConfig(
                model="small-fallback",
                base_url="http://fb.test/v1",
                context_window=4_096,
                max_output_tokens=4_096,
            ),
        ),
        client_factory=p_tight,
        fallback_client_factory=f_tight,
        on_model_fallback=infos_tight.append,
    )
    events = [
        ev
        async for ev in provider_tight.stream_response(
            model="big-primary",
            system="SYSTEM",
            messages=[
                UserMessage(content=part_text),
                AssistantMessage(model="big-primary", content=[TextContent(text=part_text)], stop_reason="stop"),
            ],
            tools=[],
        )
    ]
    assert any(isinstance(ev, AssistantDoneEvent) and ev.message.text == "ok in smaller window" for ev in events)
    assert len(fallback_tight.requests) == 1
    sent_max = fallback_tight.overrides[0].get("max_completion_tokens")
    assert sent_max is not None and 256 <= sent_max <= 1024
    assert len(infos_tight) == 1 and infos_tight[0].window_shrunk is True
    assert infos_tight[0].adjusted_max_tokens == sent_max

    # 2. Severely oversized multi-turn prompt for smaller fallback window: refuses cleanly without calling fallback.
    primary_huge = ScriptedLLM([[_HttpError(503, "unavailable")]])
    fallback_huge = ScriptedLLM([[say("must not be called"), finish()]])
    infos_huge: list[ModelFallbackInfo] = []

    async def p_huge() -> ScriptedLLM:
        return primary_huge

    async def f_huge() -> ScriptedLLM:
        return fallback_huge

    chunk_text = ("lorem ipsum dolor sit amet consectetur adipiscing elit " * 190).strip()
    oversized_history = [
        UserMessage(content=chunk_text),
        AssistantMessage(model="big-primary", content=[TextContent(text=chunk_text)], stop_reason="stop"),
        UserMessage(content=chunk_text),
        AssistantMessage(model="big-primary", content=[TextContent(text=chunk_text)], stop_reason="stop"),
    ]
    provider_huge = LLMClientProvider(
        ModelConfig(
            model="big-primary",
            context_window=128_000,
            fallback_model=ModelConfig(
                model="tiny-fallback",
                base_url="http://fb.test/v1",
                context_window=4_096,
                max_output_tokens=1_024,
            ),
        ),
        client_factory=p_huge,
        fallback_client_factory=f_huge,
        on_model_fallback=infos_huge.append,
    )
    with pytest.raises(ContextOverflowError, match="tiny-fallback"):
        _ = [
            ev
            async for ev in provider_huge.stream_response(
                model="big-primary",
                system="SYSTEM",
                messages=oversized_history,
                tools=[],
            )
        ]
    assert len(fallback_huge.requests) == 0
    assert len(infos_huge) == 0
    assert provider_huge.last_fallback_info is None


async def test_session_fallback_compacts_smaller_window_emits_event_and_protects_primary(
    tmp_path: Path,
) -> None:
    # Seed a session with a 64k primary and 12k fallback; build enough history to exceed 12k * 0.70 (8400).
    primary_cfg = ModelConfig(
        model="big-primary",
        base_url="http://primary.test/v1",
        api_key="sk-primary-secret-111",
        context_window=64_000,
        max_output_tokens=8_192,
        fallback_model=ModelConfig(
            model="small-fallback",
            base_url="http://fallback.test/v1",
            api_key="sk-fallback-secret-999",
            context_window=12_000,
            max_output_tokens=2_048,
        ),
    )
    spec = make_spec(tmp_path, model=primary_cfg)
    big_chunk = ("word " * 1_600).strip()
    # Two completed turns build > 9,000 tokens of history (under primary 64k, above fallback 12k * 0.70).
    primary_llm = ScriptedLLM(
        [
            [say(big_chunk), finish(), usage(5_500, 1_600)],
            [say(big_chunk), finish(), usage(8_000, 1_600)],
            [_HttpError(503, "Service Unavailable")],
        ]
    )
    # Fallback handles the compaction summary (use_fallback=True) AND the actual fallback reply.
    fallback_llm = ScriptedLLM(
        [
            [say("<summary>Earlier turns discussed words.</summary>"), finish()],
            [say("Fallback answered safely."), finish()],
        ]
    )
    recorder = Recorder()

    async def p_factory() -> ScriptedLLM:
        return primary_llm

    async def f_factory() -> ScriptedLLM:
        return fallback_llm

    provider = LLMClientProvider(
        spec.model,
        client_factory=p_factory,
        fallback_client_factory=f_factory,
    )
    session = await TaskAgentSession.open(spec, NoHost(), recorder, model=provider)
    try:
        session.prompt("First prompt: " + big_chunk)
        ended1 = await recorder.wait_ended()
        assert ended1["reason"] == "completed"

        mark2 = len(recorder.events)
        session.prompt("Second prompt: " + big_chunk)
        ended2 = await recorder.wait_ended(start=mark2)
        assert ended2["reason"] == "completed"

        mark3 = len(recorder.events)
        session.prompt("Third prompt: brief question")
        ended3 = await recorder.wait_ended(start=mark3)
        assert ended3["reason"] == "completed"
        assert ended3["text"] == "Fallback answered safely."

        fb_events = recorder.of("model_fallback")
        assert len(fb_events) == 1
        fb_ev = fb_events[0]
        assert fb_ev["from_model"] == "big-primary"
        assert fb_ev["to_model"] == "small-fallback"
        assert fb_ev["reason"] == "server_error"
        assert fb_ev["status_code"] == 503
        assert fb_ev["window_shrunk"] is True
        assert fb_ev["compacted"] is True
        assert fb_ev["adjusted_max_tokens"] is not None
        assert fb_ev["adjusted_max_tokens"] <= 2_048

        # No secret leaked anywhere in emitted events.
        serialized = json.dumps(recorder.events)
        assert "sk-primary-secret-111" not in serialized
        assert "sk-fallback-secret-999" not in serialized

        # Primary was NOT called for fallback compaction; fallback handled summary + answer.
        assert len(primary_llm.requests) == 3
        assert len(fallback_llm.requests) == 2
        # Final fallback request carries the ephemeral window-shrink notice.
        final_user_texts = [
            m.get("content", "")
            for m in fallback_llm.requests[-1]
            if m.get("role") == "user" and isinstance(m.get("content"), str)
        ]
        assert any("small-fallback" in text and "12,000" in text for text in final_user_texts)

        # Primary's learned window was NEVER shrunk and no ModelCapabilityEvent was emitted.
        assert session._window == 64_000
        assert recorder.of("model_capability") == []
    finally:
        await session.close()


async def test_session_fallback_overflow_does_not_learn_primary_window_or_loop(tmp_path: Path) -> None:
    # (a) Pre-flight window guard refuses cleanly when fixed prompt exceeds tiny fallback window.
    tiny_cfg = ModelConfig(
        model="big-primary",
        base_url="http://primary.test/v1",
        api_key="sk-primary",
        context_window=64_000,
        fallback_model=ModelConfig(
            model="tiny-fallback",
            base_url="http://fallback.test/v1",
            api_key="sk-fallback",
            context_window=4_096,
            max_output_tokens=1_024,
        ),
    )
    spec_a = make_spec(tmp_path, session_id="s-preflight", model=tiny_cfg)
    primary_a = ScriptedLLM([[_HttpError(503, "Service Unavailable")]])
    fallback_a = ScriptedLLM([[say("must not be called"), finish()]])
    rec_a = Recorder()

    async def pa() -> ScriptedLLM:
        return primary_a

    async def fa() -> ScriptedLLM:
        return fallback_a

    session_a = await TaskAgentSession.open(
        spec_a,
        NoHost(),
        rec_a,
        model=LLMClientProvider(spec_a.model, client_factory=pa, fallback_client_factory=fa),
    )
    try:
        session_a.prompt("hello")
        ended_a = await rec_a.wait_ended()
        assert ended_a["reason"] == "error"
        assert len(primary_a.requests) == 1
        assert len(fallback_a.requests) == 0
        assert session_a._window == 64_000
        assert rec_a.of("model_capability") == []
    finally:
        await session_a.close()

    # (b) Provider-reported ContextOverflowError on fallback never mutates primary window or loops.
    mid_cfg = ModelConfig(
        model="big-primary",
        base_url="http://primary.test/v1",
        api_key="sk-primary",
        context_window=64_000,
        fallback_model=ModelConfig(
            model="mid-fallback",
            base_url="http://fallback.test/v1",
            api_key="sk-fallback",
            context_window=16_000,
            max_output_tokens=2_048,
        ),
    )
    spec_b = make_spec(tmp_path, session_id="s-provider-overflow", model=mid_cfg)
    primary_b = ScriptedLLM([[_HttpError(503, "Service Unavailable")]])
    fallback_b = ScriptedLLM([[_HttpError(400, "maximum context length is 8192 tokens")]])
    rec_b = Recorder()

    async def pb() -> ScriptedLLM:
        return primary_b

    async def fb() -> ScriptedLLM:
        return fallback_b

    session_b = await TaskAgentSession.open(
        spec_b,
        NoHost(),
        rec_b,
        model=LLMClientProvider(spec_b.model, client_factory=pb, fallback_client_factory=fb),
    )
    try:
        session_b.prompt("hello")
        ended_b = await rec_b.wait_ended()
        assert ended_b["reason"] == "error"
        assert len(primary_b.requests) == 1
        assert len(fallback_b.requests) == 1
        assert session_b._window == 64_000
        assert rec_b.of("model_capability") == []
    finally:
        await session_b.close()


async def test_fallback_image_refusal_does_not_disable_primary_vision() -> None:
    primary_llm = ScriptedLLM([[_HttpError(503, "unavailable")]])
    fallback_llm = ScriptedLLM(
        [
            [_HttpError(400, "This model does not support image inputs")],
            [say("fallback text only ok"), finish()],
        ]
    )
    refused_calls: list[tuple[str, bool]] = []

    async def p_factory() -> ScriptedLLM:
        return primary_llm

    async def f_factory() -> ScriptedLLM:
        return fallback_llm

    provider = LLMClientProvider(
        ModelConfig(
            model="vision-primary",
            supports_images=True,
            fallback_model=ModelConfig(
                model="text-only-fallback",
                base_url="http://fb.test/v1",
                supports_images=True,
            ),
        ),
        client_factory=p_factory,
        fallback_client_factory=f_factory,
        on_images_refused=lambda said, about: refused_calls.append((said, about)),
    )
    msg = UserMessage(content=[ImageContent(data="AAAA", mime_type="image/png")])
    events = [
        ev
        async for ev in provider.stream_response(
            model="vision-primary",
            system="SYSTEM",
            messages=[msg],
            tools=[],
        )
    ]
    assert any(isinstance(ev, AssistantDoneEvent) and ev.message.text == "fallback text only ok" for ev in events)
    assert provider.supports_images is True
    assert refused_calls == []


# ---------------------------------------------------------------------------
# Part 2 (CODEX-11): Streaming Pre-Dispatch for Pure Read-Only Tools
# ---------------------------------------------------------------------------


def test_stream_pre_dispatch_flag_default_and_builtin_allowlist(tmp_path: Path) -> None:
    async def noop(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        return AgentToolResult(content="ok")

    default_tool = AgentTool(
        name="custom", label="custom", description="", parameters={"type": "object"}, execute_fn=noop
    )
    assert default_tool.stream_pre_dispatch is False

    async def _noop_cb(_s: str, _p: dict[str, Any]) -> dict[str, Any]:
        return {}

    ctx = ToolContext(
        session_id="s1",
        workdir=tmp_path,
        spill=SpillStore(tmp_path / "outputs"),
        host=HostCallbacks(
            ask_user=_noop_cb,
            web_search=_noop_cb,
            subagent_start=_noop_cb,
            subagent_list=_noop_cb,
            subagent_send=_noop_cb,
            subagent_interrupt=_noop_cb,
        ),
        limits=protocol.RuntimeLimits(),
        supports_images=True,
        platform="linux",
        inbox=None,  # type: ignore[arg-type]
        jobs=JobRegistry(lambda _j: None),
        todos=TodoState(),
        goals=None,  # type: ignore[arg-type]
        emit_report=lambda _p: None,
        top_level=False,
        session_dir=tmp_path / "sess",
        plan=PlanState(tmp_path / "sess" / "plan.md"),
    )
    tools = build_tools(ctx)
    by_name = {tool.name: tool for tool in tools}
    pre_dispatch_enabled = {name for name, tool in by_name.items() if tool.stream_pre_dispatch}
    assert pre_dispatch_enabled == {"read", "glob", "grep", "read_image"}
    assert pre_dispatch_enabled == STREAM_PRE_DISPATCH_TOOLS
    for forbidden in ("write", "edit", "bash", "web_fetch", "web_search", "todo_write", "subagent"):
        assert forbidden in by_name
        assert by_name[forbidden].stream_pre_dispatch is False


def test_response_builder_emits_tool_call_end_during_streaming_on_next_slot() -> None:
    builder = _ResponseBuilder("fake-model", "openai-compatible")
    ev1 = builder.feed(call("read", {"file_path": "a.txt"}, "c1", index=0))
    # First tool hasn't been closed yet while only slot 0 arrived without finish_reason.
    assert not any(isinstance(e, ToolCallEndEvent) for e in ev1)

    # Opening slot 1 immediately closes slot 0 and emits ToolCallEndEvent for c1 mid-stream!
    ev2 = builder.feed(call("read", {"file_path": "b.txt"}, "c2", index=1))
    ends2 = [e for e in ev2 if isinstance(e, ToolCallEndEvent)]
    assert len(ends2) == 1
    assert ends2[0].tool_call.id == "c1"
    assert ends2[0].tool_call.arguments == {"file_path": "a.txt"}

    # Non-length finish_reason closes remaining slot 1 before finish().
    ev3 = builder.feed(finish("tool_calls"))
    ends3 = [e for e in ev3 if isinstance(e, ToolCallEndEvent)]
    assert len(ends3) == 1
    assert ends3[0].tool_call.id == "c2"

    # finish() does not duplicate already-emitted ToolCallEndEvent entries.
    final_events = builder.finish()
    assert not any(isinstance(e, ToolCallEndEvent) for e in final_events)
    done = [e for e in final_events if isinstance(e, AssistantDoneEvent)][0]
    assert [tc.id for tc in done.message.tool_calls] == ["c1", "c2"]


class _GatedStreamProvider:
    """Async provider whose scripted stream steps can include awaitable gates."""

    def __init__(self, turns: list[list[Any]]) -> None:
        self._turns = list(turns)

    async def stream_response(
        self,
        *,
        model: str,
        system: str,
        messages: list[AgentMessage],
        tools: list[AgentTool],
        signal: Any = None,
        session_id: str | None = None,
    ) -> AsyncIterator[AssistantMessageEvent]:
        del model, system, messages, tools, signal, session_id
        steps = self._turns.pop(0) if self._turns else [assistant_start(), assistant_done(AssistantMessage(content="done"))]
        for step in steps:
            if callable(step):
                await step()
            else:
                yield step


def _pre_tool(name: str, execute_fn: Any, *, parallel: bool = True, stream_pre_dispatch: bool = True) -> AgentTool:
    return AgentTool(
        name=name,
        label=name,
        description=f"Run {name}.",
        parameters={"type": "object"},
        execute_fn=execute_fn,
        execution_mode="parallel" if parallel else "sequential",
        stream_pre_dispatch=stream_pre_dispatch,
    )


async def test_loop_pre_dispatches_read_only_tools_during_streaming_and_preserves_order() -> None:
    c1 = ToolCall(id="c1", name="read", arguments={"file_path": "slow.txt"})
    c2 = ToolCall(id="c2", name="read", arguments={"file_path": "fast.txt"})
    c1_started_during_stream = asyncio.Event()
    c2_finished_during_stream = asyncio.Event()
    release_c1 = asyncio.Event()
    done_emitted = False
    after_order: list[tuple[str, bool]] = []

    async def read_fn(
        tool_call_id: str,
        arguments: Mapping[str, JSONValue],
        signal: Any = None,
        on_update: Any = None,
    ) -> AgentToolResult:
        del arguments, signal
        on_update(AgentToolResult(content=f"progress:{tool_call_id}"))
        if tool_call_id == "c1":
            assert done_emitted is False
            c1_started_during_stream.set()
            await asyncio.wait_for(release_c1.wait(), 5)
            return AgentToolResult(content="result-c1")
        # c2 finishes BEFORE c1 and BEFORE AssistantDoneEvent!
        assert done_emitted is False
        c2_finished_during_stream.set()
        return AgentToolResult(content="result-c2")

    async def gate_wait_c1_and_c2() -> None:
        # Both c1 (started) and c2 (finished!) MUST run while the stream is still paused before AssistantDoneEvent.
        await asyncio.wait_for(c1_started_during_stream.wait(), 5)
        await asyncio.wait_for(c2_finished_during_stream.wait(), 5)

    async def mark_done() -> None:
        nonlocal done_emitted
        done_emitted = True
        release_c1.set()

    async def after_hook(call: ToolCall, result: AgentToolResult, is_error: bool) -> tuple[AgentToolResult, bool]:
        # after_tool_call MUST ONLY run after AssistantDoneEvent, and in exact original call order.
        assert done_emitted is True
        after_order.append((call.id, is_error))
        return result, is_error

    provider = _GatedStreamProvider(
        [
            [
                assistant_start(),
                tool_call_end(c1),
                tool_call_end(c2),
                gate_wait_c1_and_c2,
                mark_done,
                assistant_done(AssistantMessage(content=[c1, c2])),
            ],
            [assistant_start(), assistant_done(AssistantMessage(content="All done"))],
        ]
    )
    started_ids: set[str] = set()
    messages: list[AgentMessage] = []
    events = [
        ev
        async for ev in run_agent_loop(
            provider=provider,  # type: ignore[arg-type]
            model="fake",
            system="",
            messages=messages,
            tools=[_pre_tool("read", read_fn)],
            prompts=[UserMessage(content="go")],
            after_tool_call=after_hook,
            started_tool_call_ids=started_ids,
            can_pre_dispatch=lambda _c: True,
        )
    ]

    assert started_ids == {"c1", "c2"}
    assert after_order == [("c1", False), ("c2", False)]

    # ToolExecutionStart/Update/End and ToolResultMessage must emit in exact original call order [c1, c2].
    trace: list[str] = []
    for ev in events:
        if isinstance(ev, ToolExecutionStartEvent):
            trace.append(f"start:{ev.tool_call_id}")
        elif isinstance(ev, ToolExecutionUpdateEvent):
            trace.append(f"update:{ev.tool_call_id}:{ev.partial_result.text}")
        elif isinstance(ev, ToolExecutionEndEvent):
            trace.append(f"end:{ev.tool_call_id}:{ev.result.text}")
        elif isinstance(ev, MessageEndEvent) and isinstance(ev.message, ToolResultMessage):
            trace.append(f"msg:{ev.message.tool_call_id}")
    assert trace == [
        "start:c1",
        "update:c1:progress:c1",
        "end:c1:result-c1",
        "msg:c1",
        "start:c2",
        "update:c2:progress:c2",
        "end:c2:result-c2",
        "msg:c2",
    ]


async def test_loop_pre_dispatch_closes_barrier_on_non_eligible_call() -> None:
    # 1. Mutating write closes barrier so subsequent read cannot overtake write.
    r1 = ToolCall(id="r1", name="read", arguments={"file_path": "a.txt"})
    w1 = ToolCall(id="w1", name="write", arguments={"file_path": "a.txt", "content": "new"})
    r2 = ToolCall(id="r2", name="read", arguments={"file_path": "a.txt"})
    r1_started = asyncio.Event()
    log: list[str] = []

    async def read_fn(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        log.append(f"read:{tool_call_id}")
        if tool_call_id == "r1":
            r1_started.set()
        return AgentToolResult(content=tool_call_id)

    async def write_fn(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        log.append(f"write:{tool_call_id}")
        return AgentToolResult(content=tool_call_id)

    async def check_barrier_mid_stream() -> None:
        await asyncio.wait_for(r1_started.wait(), 5)
        await asyncio.sleep(0.02)
        # r1 pre-dispatched, but neither w1 nor r2 may have started yet!
        assert log == ["read:r1"]

    provider1 = _GatedStreamProvider(
        [
            [
                assistant_start(),
                tool_call_end(r1),
                tool_call_end(w1),
                tool_call_end(r2),
                check_barrier_mid_stream,
                assistant_done(AssistantMessage(content=[r1, w1, r2])),
            ],
            [assistant_start(), assistant_done(AssistantMessage(content="done"))],
        ]
    )
    _ = [
        ev
        async for ev in run_agent_loop(
            provider=provider1,  # type: ignore[arg-type]
            model="fake",
            system="",
            messages=[],
            tools=[
                _pre_tool("read", read_fn, parallel=True, stream_pre_dispatch=True),
                _pre_tool("write", write_fn, parallel=False, stream_pre_dispatch=False),
            ],
            prompts=[UserMessage(content="go")],
            can_pre_dispatch=lambda c: c.name == "read",
        )
    ]
    assert log == ["read:r1", "write:w1", "read:r2"]

    # 2. can_pre_dispatch returning False (e.g. outside-workdir read) closes barrier for subsequent reads.
    ok1 = ToolCall(id="ok1", name="read", arguments={"file_path": "in.txt"})
    outside = ToolCall(id="out", name="read", arguments={"file_path": "/etc/passwd"})
    ok2 = ToolCall(id="ok2", name="read", arguments={"file_path": "in2.txt"})
    ok1_started = asyncio.Event()
    seen_during_stream: list[str] = []

    async def read_fn2(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        seen_during_stream.append(tool_call_id)
        if tool_call_id == "ok1":
            ok1_started.set()
        return AgentToolResult(content=tool_call_id)

    async def check_predicate_barrier() -> None:
        await asyncio.wait_for(ok1_started.wait(), 5)
        await asyncio.sleep(0.02)
        assert seen_during_stream == ["ok1"]

    provider2 = _GatedStreamProvider(
        [
            [
                assistant_start(),
                tool_call_end(ok1),
                tool_call_end(outside),
                tool_call_end(ok2),
                check_predicate_barrier,
                assistant_done(AssistantMessage(content=[ok1, outside, ok2])),
            ],
            [assistant_start(), assistant_done(AssistantMessage(content="done"))],
        ]
    )
    _ = [
        ev
        async for ev in run_agent_loop(
            provider=provider2,  # type: ignore[arg-type]
            model="fake",
            system="",
            messages=[],
            tools=[_pre_tool("read", read_fn2)],
            prompts=[UserMessage(content="go")],
            can_pre_dispatch=lambda c: not str(c.arguments.get("file_path", "")).startswith("/"),
        )
    ]
    assert set(seen_during_stream) == {"ok1", "out", "ok2"}


async def test_loop_pre_dispatch_enforces_shared_max_parallel_semaphore() -> None:
    active = 0
    peak = 0

    async def read_fn(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return AgentToolResult(content=tool_call_id)

    calls = [ToolCall(id=f"c{i}", name="read", arguments={"i": i}) for i in range(15)]
    provider = _GatedStreamProvider(
        [
            [
                assistant_start(),
                *(tool_call_end(c) for c in calls),
                assistant_done(AssistantMessage(content=list(calls))),
            ],
            [assistant_start(), assistant_done(AssistantMessage(content="done"))],
        ]
    )
    messages: list[AgentMessage] = []
    _ = [
        ev
        async for ev in run_agent_loop(
            provider=provider,  # type: ignore[arg-type]
            model="fake",
            system="",
            messages=messages,
            tools=[_pre_tool("read", read_fn)],
            prompts=[UserMessage(content="go")],
            can_pre_dispatch=lambda _c: True,
        )
    ]
    assert peak == MAX_PARALLEL_TOOL_CALLS
    result_ids = [m.tool_call_id for m in messages if isinstance(m, ToolResultMessage)]
    assert result_ids == [c.id for c in calls]


async def test_loop_pre_dispatch_cancels_inflight_tasks_on_stream_error_abort_and_close() -> None:
    # (a) Stream errors with AssistantErrorEvent before AssistantDoneEvent.
    started_a = asyncio.Event()
    cancelled_a = asyncio.Event()
    after_called = False

    async def hang_a(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        started_a.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled_a.set()
            raise
        return AgentToolResult(content="never")

    async def after_a(call: ToolCall, result: AgentToolResult, is_error: bool) -> tuple[AgentToolResult, bool]:
        nonlocal after_called
        after_called = True
        return result, is_error

    c1 = ToolCall(id="c1", name="read", arguments={"file_path": "a.txt"})
    provider_err = _GatedStreamProvider(
        [
            [
                assistant_start(),
                tool_call_end(c1),
                lambda: asyncio.wait_for(started_a.wait(), 5),
                assistant_error("boom"),
            ]
        ]
    )
    started_ids_a: set[str] = set()
    events_a = [
        ev
        async for ev in run_agent_loop(
            provider=provider_err,  # type: ignore[arg-type]
            model="fake",
            system="",
            messages=[],
            tools=[_pre_tool("read", hang_a)],
            prompts=[UserMessage(content="go")],
            after_tool_call=after_a,
            started_tool_call_ids=started_ids_a,
            can_pre_dispatch=lambda _c: True,
        )
    ]
    await asyncio.wait_for(cancelled_a.wait(), 5)
    assert after_called is False
    assert started_ids_a == set()
    assert not any(isinstance(ev, (ToolExecutionStartEvent, ToolExecutionEndEvent)) for ev in events_a)

    # (b) Stream aborts via cancellation token before AssistantDoneEvent.
    started_b = asyncio.Event()
    cancelled_b = asyncio.Event()
    token = SimpleCancellationToken()

    async def hang_b(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        started_b.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled_b.set()
            raise
        return AgentToolResult(content="never")

    async def trigger_abort() -> None:
        await asyncio.wait_for(started_b.wait(), 5)
        token.cancel()

    provider_abort = _GatedStreamProvider(
        [
            [
                assistant_start(),
                tool_call_end(c1),
                trigger_abort,
                AssistantErrorEvent(
                    reason="aborted",
                    error=AssistantMessage(content=[], stop_reason="aborted", error_message="aborted"),
                ),
            ]
        ]
    )
    _ = [
        ev
        async for ev in run_agent_loop(
            provider=provider_abort,  # type: ignore[arg-type]
            model="fake",
            system="",
            messages=[],
            tools=[_pre_tool("read", hang_b)],
            prompts=[UserMessage(content="go")],
            signal=token,
            can_pre_dispatch=lambda _c: True,
        )
    ]
    await asyncio.wait_for(cancelled_b.wait(), 5)

    # (c) Consumer closes the async generator mid-stream before AssistantDoneEvent.
    started_c = asyncio.Event()
    cancelled_c = asyncio.Event()

    async def hang_c(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        started_c.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled_c.set()
            raise
        return AgentToolResult(content="never")

    provider_close = _GatedStreamProvider(
        [
            [
                assistant_start(),
                tool_call_end(c1),
                lambda: asyncio.Event().wait(),
            ]
        ]
    )
    stream = run_agent_loop(
        provider=provider_close,  # type: ignore[arg-type]
        model="fake",
        system="",
        messages=[],
        tools=[_pre_tool("read", hang_c)],
        prompts=[UserMessage(content="go")],
        can_pre_dispatch=lambda _c: True,
    )
    saw_tool_call_end = False
    async with contextlib.aclosing(stream):
        async with asyncio.timeout(5):
            async for ev in stream:
                if getattr(ev, "assistant_message_event", None) is not None and isinstance(
                    ev.assistant_message_event, ToolCallEndEvent
                ):
                    saw_tool_call_end = True
                    await asyncio.wait_for(started_c.wait(), 5)
                    break
    assert saw_tool_call_end is True
    await asyncio.wait_for(cancelled_c.wait(), 5)


async def test_loop_pre_dispatch_respects_before_tool_call_blocking_fail_closed_and_errors() -> None:
    # 1. before_tool_call returning blocked=True prevents tool execution and sets is_error=True.
    executed = False

    async def read_fn(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        nonlocal executed
        executed = True
        return AgentToolResult(content="should not run")

    async def block_hook(call: ToolCall) -> tuple[bool, str | None]:
        return True, f"denied:{call.id}"

    c1 = ToolCall(id="c1", name="read", arguments={"file_path": "a.txt"})
    provider = _GatedStreamProvider(
        [
            [assistant_start(), tool_call_end(c1), assistant_done(AssistantMessage(content=[c1]))],
            [assistant_start(), assistant_done(AssistantMessage(content="done"))],
        ]
    )
    started_ids: set[str] = set()
    messages: list[AgentMessage] = []
    _ = [
        ev
        async for ev in run_agent_loop(
            provider=provider,  # type: ignore[arg-type]
            model="fake",
            system="",
            messages=messages,
            tools=[_pre_tool("read", read_fn)],
            prompts=[UserMessage(content="go")],
            before_tool_call=block_hook,
            started_tool_call_ids=started_ids,
            can_pre_dispatch=lambda _c: True,
        )
    ]
    assert executed is False
    assert started_ids == set()
    tool_msgs = [m for m in messages if isinstance(m, ToolResultMessage)]
    assert len(tool_msgs) == 1
    assert tool_msgs[0].is_error is True
    assert "denied:c1" in tool_msgs[0].text

    # 2. If before_tool_call is present and can_pre_dispatch is None -> fail closed (no pre-dispatch).
    ran_before_done = False
    done_flag = False
    done_states: list[bool] = []

    async def read_fn2(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        nonlocal ran_before_done
        done_states.append(done_flag)
        if not done_flag:
            ran_before_done = True
        return AgentToolResult(content="ok")

    async def allow_hook(_call: ToolCall) -> tuple[bool, str | None]:
        return False, None

    async def set_done() -> None:
        nonlocal done_flag
        await asyncio.sleep(0.02)
        done_flag = True

    provider2 = _GatedStreamProvider(
        [
            [assistant_start(), tool_call_end(c1), set_done, assistant_done(AssistantMessage(content=[c1]))],
            [assistant_start(), assistant_done(AssistantMessage(content="done"))],
        ]
    )
    _ = [
        ev
        async for ev in run_agent_loop(
            provider=provider2,  # type: ignore[arg-type]
            model="fake",
            system="",
            messages=[],
            tools=[_pre_tool("read", read_fn2)],
            prompts=[UserMessage(content="go")],
            before_tool_call=allow_hook,
            can_pre_dispatch=None,
        )
    ]
    assert ran_before_done is False
    assert done_states == [True]

    # 3. Failing before_tool_call in a pre-dispatched sibling propagates and cancels other tasks cleanly.
    sibling_cancelled = asyncio.Event()

    async def hang_sibling(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            sibling_cancelled.set()
            raise
        return AgentToolResult(content="never")

    async def exploding_hook(call: ToolCall) -> tuple[bool, str | None]:
        if call.id == "bad":
            await asyncio.sleep(0.01)
            raise RuntimeError("pre-dispatch hook exploded")
        return False, None

    ok_call = ToolCall(id="ok", name="read", arguments={"file_path": "a.txt"})
    bad_call = ToolCall(id="bad", name="read", arguments={"file_path": "b.txt"})
    provider3 = _GatedStreamProvider(
        [
            [
                assistant_start(),
                tool_call_end(ok_call),
                tool_call_end(bad_call),
                assistant_done(AssistantMessage(content=[ok_call, bad_call])),
            ]
        ]
    )
    with pytest.raises(RuntimeError, match="pre-dispatch hook exploded"):
        _ = [
            ev
            async for ev in run_agent_loop(
                provider=provider3,  # type: ignore[arg-type]
                model="fake",
                system="",
                messages=[],
                tools=[_pre_tool("read", hang_sibling)],
                prompts=[UserMessage(content="go")],
                before_tool_call=exploding_hook,
                can_pre_dispatch=lambda _c: True,
            )
        ]
    await asyncio.wait_for(sibling_cancelled.wait(), 5)


async def test_session_can_pre_dispatch_pure_zero_io_predicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = make_spec(tmp_path, model=ModelConfig(model="fake-model", supports_images=True))
    session, _events = await open_session(spec, ScriptedLLM([]))
    try:
        # Prove zero filesystem syscalls inside _can_pre_dispatch!
        def _forbid_io(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("filesystem IO is forbidden inside _can_pre_dispatch")

        with monkeypatch.context() as mp:
            mp.setattr(os.path, "realpath", _forbid_io)
            mp.setattr(os, "stat", _forbid_io)
            mp.setattr(Path, "exists", _forbid_io)

            # Allowed: read, glob, grep, read_image strictly inside workdir or spill outputs, and plan.md.
            assert session._can_pre_dispatch(ToolCall(id="1", name="read", arguments={"file_path": "src/app.py"})) is True
            assert session._can_pre_dispatch(ToolCall(id="2", name="read", arguments={"path": "notes.txt"})) is True
            assert session._can_pre_dispatch(ToolCall(id="3", name="glob", arguments={"pattern": "*.py"})) is True
            assert session._can_pre_dispatch(ToolCall(id="4", name="grep", arguments={"pattern": "def ", "path": "src"})) is True
            assert session._can_pre_dispatch(ToolCall(id="5", name="read_image", arguments={"file_path": "img.png"})) is True
            spill_file = str(Path(spec.session_dir) / "outputs" / "dump.txt")
            assert session._can_pre_dispatch(ToolCall(id="6", name="read", arguments={"file_path": spill_file})) is True
            assert session._can_pre_dispatch(ToolCall(id="7", name="read", arguments={"file_path": str(session.plan.plan_path)})) is True

            # Rejected: outside workdir, traversal, home expansion, UNC/device, NUL, sensitive paths, invalid args, non-read tools.
            outside = str(tmp_path.parent / "secret.txt")
            assert session._can_pre_dispatch(ToolCall(id="r1", name="read", arguments={"file_path": outside})) is False
            assert session._can_pre_dispatch(ToolCall(id="r2", name="read", arguments={"file_path": "../escape.txt"})) is False
            assert session._can_pre_dispatch(ToolCall(id="r3", name="read", arguments={"file_path": "~/.ssh/id_rsa"})) is False
            assert session._can_pre_dispatch(ToolCall(id="r4", name="read", arguments={"file_path": "\\\\server\\share\\x"})) is False
            assert session._can_pre_dispatch(ToolCall(id="r5", name="read", arguments={"file_path": "//server/share/x"})) is False
            assert session._can_pre_dispatch(ToolCall(id="r6", name="read", arguments={"file_path": "a\x00b"})) is False
            assert session._can_pre_dispatch(ToolCall(id="r7", name="read", arguments={"file_path": ".git/config"})) is False
            assert session._can_pre_dispatch(ToolCall(id="r8", name="read", arguments={"file_path": ".env"})) is False
            assert session._can_pre_dispatch(ToolCall(id="r9", name="read", arguments={"file_path": "sub/.env.local"})) is False
            assert session._can_pre_dispatch(ToolCall(id="r10", name="read", arguments={"file_path": ".ssh/config"})) is False
            assert session._can_pre_dispatch(ToolCall(id="r11", name="read", arguments={INVALID_ARGUMENTS_KEY: "{"})) is False
            assert session._can_pre_dispatch(ToolCall(id="r12", name="glob", arguments={"pattern": ""})) is False
            assert session._can_pre_dispatch(ToolCall(id="r13", name="write", arguments={"file_path": "a.txt", "content": "x"})) is False
            assert session._can_pre_dispatch(ToolCall(id="r14", name="edit", arguments={"file_path": "a.txt"})) is False
            assert session._can_pre_dispatch(ToolCall(id="r15", name="web_fetch", arguments={"url": "https://example.com"})) is False
    finally:
        await session.close()

    # When host has decide_permission (or execution_action), non-plan reads return False so
    # streaming pre-dispatch can NEVER trigger a spurious permission dialog or audit entry.
    async def _never_prompt(_sid: str, _payload: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("permission prompt must never fire during streaming pre-dispatch")

    spec_host = make_spec(tmp_path, session_id="s-host")
    session_host, _ = await open_session(
        spec_host,
        ScriptedLLM([]),
        host=HostCallbacks(decide_permission=_never_prompt),
    )
    try:
        assert session_host._can_pre_dispatch(ToolCall(id="h1", name="read", arguments={"file_path": "src/app.py"})) is False
        # Session's own plan.md bypasses decide_permission and stays eligible.
        assert session_host._can_pre_dispatch(ToolCall(id="h2", name="read", arguments={"file_path": str(session_host.plan.plan_path)})) is True
    finally:
        await session_host.close()

    spec_exec = make_spec(tmp_path, session_id="s-exec")
    session_exec, _ = await open_session(
        spec_exec,
        ScriptedLLM([]),
        host=HostCallbacks(execution_action=_never_prompt),
    )
    try:
        assert session_exec._can_pre_dispatch(ToolCall(id="e1", name="read", arguments={"file_path": "src/app.py"})) is False
        assert session_exec._can_pre_dispatch(ToolCall(id="e2", name="glob", arguments={"pattern": "*.py"})) is False
        assert session_exec._can_pre_dispatch(ToolCall(id="e3", name="read", arguments={"file_path": str(session_exec.plan.plan_path)})) is True
    finally:
        await session_exec.close()


async def test_session_e2e_streaming_pre_dispatch_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = make_spec(tmp_path)
    (Path(spec.workdir) / "first.txt").write_text("alpha\n", encoding="utf-8")
    (Path(spec.workdir) / "second.txt").write_text("beta\n", encoding="utf-8")

    first_read_started = asyncio.Event()
    loop = asyncio.get_running_loop()
    stream_finished = False
    from nekopower.runtime.tools import fs as fs_module

    orig_read_file = fs_module.read_file

    def _spied_read_file(path: Path, **kwargs: Any) -> str:
        if path.name == "first.txt":
            assert stream_finished is False
            loop.call_soon_threadsafe(first_read_started.set)
        return orig_read_file(path, **kwargs)

    monkeypatch.setattr(fs_module, "read_file", _spied_read_file)

    async def wait_for_first_read_during_stream() -> None:
        nonlocal stream_finished
        # Proves first.txt started reading on disk BEFORE the stream finished!
        await asyncio.wait_for(first_read_started.wait(), 5)
        stream_finished = True

    llm = ScriptedLLM(
        [
            [
                call("read", {"file_path": "first.txt"}, "c1", index=0),
                call("read", {"file_path": "second.txt"}, "c2", index=1),
                wait_for_first_read_during_stream,
                finish("tool_calls"),
            ],
            [say("Read both files."), finish()],
        ]
    )
    session, events = await open_session(spec, llm)
    try:
        session.prompt("Read first.txt and second.txt")
        ended = await events.wait_ended()
        assert ended["reason"] == "completed"
        assert ended["text"] == "Read both files."
        assert first_read_started.is_set()
        tool_starts = [e["tool_call_id"] for e in events.of("tool_start")]
        tool_ends = [e["tool_call_id"] for e in events.of("tool_end")]
        assert tool_starts == ["c1", "c2"]
        assert tool_ends == ["c1", "c2"]
    finally:
        await session.close()


async def test_loop_pre_dispatch_mixed_parallel_batch_and_reconcile_mismatch() -> None:
    # 1. Mixed parallel batch: [read_1 (pre-dispatched), fetch_1 (parallel, not stream_pre_dispatch), read_2 (barrier closed)].
    r1 = ToolCall(id="r1", name="read", arguments={"file_path": "a.txt"})
    f1 = ToolCall(id="f1", name="web_fetch", arguments={"url": "https://example.com"})
    r2 = ToolCall(id="r2", name="read", arguments={"file_path": "b.txt"})
    r1_started = asyncio.Event()
    started_mid_stream: list[str] = []
    done_sent = False

    async def read_fn(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        if not done_sent:
            started_mid_stream.append(tool_call_id)
        if tool_call_id == "r1":
            r1_started.set()
        return AgentToolResult(content=f"out:{tool_call_id}")

    async def fetch_fn(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        assert done_sent is True
        return AgentToolResult(content=f"out:{tool_call_id}")

    async def check_mid() -> None:
        nonlocal done_sent
        await asyncio.wait_for(r1_started.wait(), 5)
        await asyncio.sleep(0.02)
        assert started_mid_stream == ["r1"]
        done_sent = True

    provider = _GatedStreamProvider(
        [
            [
                assistant_start(),
                tool_call_end(r1),
                tool_call_end(f1),
                tool_call_end(r2),
                check_mid,
                assistant_done(AssistantMessage(content=[r1, f1, r2])),
            ],
            [assistant_start(), assistant_done(AssistantMessage(content="ok"))],
        ]
    )
    events = [
        ev
        async for ev in run_agent_loop(
            provider=provider,  # type: ignore[arg-type]
            model="fake",
            system="",
            messages=[],
            tools=[
                _pre_tool("read", read_fn, parallel=True, stream_pre_dispatch=True),
                _pre_tool("web_fetch", fetch_fn, parallel=True, stream_pre_dispatch=False),
            ],
            prompts=[UserMessage(content="go")],
            can_pre_dispatch=lambda c: c.name == "read",
        )
    ]
    starts = [e.tool_call_id for e in events if isinstance(e, ToolExecutionStartEvent)]
    ends = [e.tool_call_id for e in events if isinstance(e, ToolExecutionEndEvent)]
    msg_ids = [
        e.message.tool_call_id
        for e in events
        if isinstance(e, MessageEndEvent) and isinstance(e.message, ToolResultMessage)
    ]
    assert starts == ["r1", "f1", "r2"]
    assert ends == ["r1", "f1", "r2"]
    assert msg_ids == ["r1", "f1", "r2"]

    # 2. If finalized ToolCall arguments differ from the streamed ToolCallEndEvent,
    # reconcile cancels the stale task and re-executes with the final arguments.
    stale_call = ToolCall(id="x1", name="read", arguments={"file_path": "stale.txt"})
    final_call = ToolCall(id="x1", name="read", arguments={"file_path": "final.txt"})
    stale_cancelled = asyncio.Event()
    stale_started = asyncio.Event()
    seen_paths: list[str] = []

    async def reconcile_read(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        path = str(arguments["file_path"])
        seen_paths.append(path)
        if path == "stale.txt":
            stale_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                stale_cancelled.set()
                raise
        return AgentToolResult(content=f"read:{path}")

    provider2 = _GatedStreamProvider(
        [
            [
                assistant_start(),
                tool_call_end(stale_call),
                lambda: asyncio.wait_for(stale_started.wait(), 5),
                assistant_done(AssistantMessage(content=[final_call])),
            ],
            [assistant_start(), assistant_done(AssistantMessage(content="done"))],
        ]
    )
    msgs2: list[AgentMessage] = []
    _ = [
        ev
        async for ev in run_agent_loop(
            provider=provider2,  # type: ignore[arg-type]
            model="fake",
            system="",
            messages=msgs2,
            tools=[_pre_tool("read", reconcile_read)],
            prompts=[UserMessage(content="go")],
            can_pre_dispatch=lambda _c: True,
        )
    ]
    await asyncio.wait_for(stale_cancelled.wait(), 5)
    assert seen_paths == ["stale.txt", "final.txt"]
    tool_msgs = [m for m in msgs2 if isinstance(m, ToolResultMessage)]
    assert len(tool_msgs) == 1 and tool_msgs[0].text == "read:final.txt"


async def test_manager_on_model_fallback_logs_without_leaking_credentials(
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager = TaskAgentManager.__new__(TaskAgentManager)
    fake_session = type("FakeSess", (), {"session_id": "sess-fb-1"})()
    event = {
        "type": "model_fallback",
        "session_id": "sess-fb-1",
        "from_model": "primary-x",
        "to_model": "fallback-y",
        "reason": "rate_limit",
        "status_code": 429,
        "window_shrunk": True,
        "from_context_window": 128_000,
        "to_context_window": 32_000,
        "compacted": True,
        "adjusted_max_tokens": 4_096,
        "api_key": "sk-must-never-appear-in-logs",
    }
    with caplog.at_level("WARNING"):
        await manager._on_model_fallback(fake_session, event)
    assert any("from primary-x to fallback-y" in rec.message for rec in caplog.records)
    assert all("sk-must-never-appear-in-logs" not in rec.message for rec in caplog.records)


async def test_session_fallback_during_ephemeral_and_summarize_preserves_request_and_caps(
    tmp_path: Path,
) -> None:
    from config.prompts import prompts_nekopower as texts

    primary_cfg = ModelConfig(
        model="big-primary",
        base_url="http://primary.test/v1",
        api_key="sk-primary",
        context_window=64_000,
        max_output_tokens=8_192,
        fallback_model=ModelConfig(
            model="mid-fallback",
            base_url="http://fallback.test/v1",
            api_key="sk-fallback",
            context_window=32_000,
            max_output_tokens=4_096,
        ),
    )
    spec = make_spec(tmp_path, model=primary_cfg)
    primary_llm = ScriptedLLM(
        [
            [say("Main turn answer."), finish()],
            # _run_ephemeral primary fails with 503 -> falls back.
            [_HttpError(503, "Service Unavailable")],
            # _summarize primary fails with 503 -> falls back.
            [_HttpError(503, "Service Unavailable")],
            # _summarize primary fails with 503 -> fallback overflows -> must NOT shrink primary window.
            [_HttpError(503, "Service Unavailable")],
        ]
    )
    fallback_llm = ScriptedLLM(
        [
            [say("4 (side answer)"), finish()],
            [say("<summary>Concise fallback summary.</summary>"), finish()],
            [_HttpError(400, "maximum context length is 4096 tokens")],
        ]
    )
    recorder = Recorder()

    async def p_factory() -> ScriptedLLM:
        return primary_llm

    async def f_factory() -> ScriptedLLM:
        return fallback_llm

    provider = LLMClientProvider(
        spec.model,
        client_factory=p_factory,
        fallback_client_factory=f_factory,
    )
    session = await TaskAgentSession.open(spec, NoHost(), recorder, model=provider)
    try:
        session.prompt("Main question about widgets")
        ended = await recorder.wait_ended()
        assert ended["reason"] == "completed"
        history_len_before = len(session.harness.message_list)

        # 1. Fallback during _run_ephemeral() preserves the side question, tool_choice="none",
        # and the 1024-token cap without replacing messages with harness.message_list.
        mark = len(recorder.events)
        session.ask_ephemeral("ephem-1", "Side question: what is 2+2?")
        ephem_ev = await recorder.wait_for(
            lambda e: e.get("type") == "ephemeral_answer" and e.get("ask_id") == "ephem-1",
            start=mark,
        )
        assert ephem_ev["answer"] == "4 (side answer)"
        assert ephem_ev["error"] is None
        ephem_req = fallback_llm.requests[0]
        ephem_user_texts = [
            m.get("content", "")
            for m in ephem_req
            if m.get("role") == "user" and isinstance(m.get("content"), str)
        ]
        assert any("Side question: what is 2+2?" in text for text in ephem_user_texts)
        assert fallback_llm.overrides[0].get("max_completion_tokens") == 1_024
        assert fallback_llm.overrides[0].get("tool_choice") == "none"
        assert len(session.harness.message_list) == history_len_before
        assert provider.last_fallback_info is None

        # 2. Fallback during _summarize() preserves the compaction prompt and max_tokens cap.
        summary_text, _usage = await session._summarize(
            list(session.harness.message_list),
            max_tokens=512,
            no_tools=True,
        )
        assert summary_text == "<summary>Concise fallback summary.</summary>"
        sum_req = fallback_llm.requests[1]
        sum_user_texts = [
            m.get("content", "")
            for m in sum_req
            if m.get("role") == "user" and isinstance(m.get("content"), str)
        ]
        assert any(texts.COMPACTION_INSTRUCTION in text for text in sum_user_texts)
        assert fallback_llm.overrides[1].get("max_completion_tokens") == 512
        assert fallback_llm.overrides[1].get("tool_choice") == "none"
        assert session._compactions == 0

        # 3. Overflow on a fallback _summarize() surfaces as ModelRequestError (never shrinks primary window).
        with pytest.raises(ModelRequestError, match="4096"):
            await session._summarize(list(session.harness.message_list), max_tokens=512)
        assert session._window == 64_000
        assert recorder.of("model_capability") == []
    finally:
        await session.close()


async def test_response_builder_and_loop_preserve_order_across_interleaved_tool_fragments() -> None:
    # 1. Interleaved fragments: write@0 (incomplete) -> read@1 (complete) -> read@2 (complete) -> write@0 (finishes).
    builder = _ResponseBuilder("fake-model", "openai-compatible")
    c0_part1 = LLMStreamChunk(
        content="",
        tool_call_deltas=[
            {"index": 0, "id": "w0", "type": "function", "function": {"name": "write", "arguments": '{"file_path":"a.txt",'}}
        ],
    )
    c1_full = call("read", {"file_path": "a.txt"}, "r1", index=1)
    c2_full = call("read", {"file_path": "b.txt"}, "r2", index=2)
    c0_part2 = LLMStreamChunk(
        content="",
        tool_call_deltas=[
            {"index": 0, "function": {"arguments": '"content":"updated"}'}}
        ],
    )

    assert not any(isinstance(e, ToolCallEndEvent) for e in builder.feed(c0_part1))
    assert not any(isinstance(e, ToolCallEndEvent) for e in builder.feed(c1_full))
    # Must NOT skip incomplete slot 0 to emit slot 1 when slot 2 opens!
    assert not any(isinstance(e, ToolCallEndEvent) for e in builder.feed(c2_full))
    builder.feed(c0_part2)
    ends_on_finish = [e for e in builder.feed(finish("tool_calls")) if isinstance(e, ToolCallEndEvent)]
    assert [e.tool_call.id for e in ends_on_finish] == ["w0", "r1", "r2"]
    done = [e for e in builder.finish() if isinstance(e, AssistantDoneEvent)][0]
    assert [(tc.id, tc.name) for tc in done.message.tool_calls] == [
        ("w0", "write"),
        ("r1", "read"),
        ("r2", "read"),
    ]

    # 2. Header-only interleaved write@0 (empty args) + complete read@1 + write@0 args -> strict [write, read].
    builder2 = _ResponseBuilder("fake-model", "openai-compatible")
    h0 = LLMStreamChunk(
        content="",
        tool_call_deltas=[{"index": 0, "id": "w0", "type": "function", "function": {"name": "write", "arguments": ""}}],
    )
    assert not any(isinstance(e, ToolCallEndEvent) for e in builder2.feed(h0))
    assert not any(isinstance(e, ToolCallEndEvent) for e in builder2.feed(c1_full))
    builder2.feed(
        LLMStreamChunk(
            content="",
            tool_call_deltas=[{"index": 0, "function": {"arguments": '{"file_path":"a.txt","content":"x"}'}}],
        )
    )
    builder2.feed(finish("tool_calls"))
    done2 = [e for e in builder2.finish() if isinstance(e, AssistantDoneEvent)][0]
    assert [(tc.id, tc.arguments) for tc in done2.message.tool_calls] == [
        ("w0", {"file_path": "a.txt", "content": "x"}),
        ("r1", {"file_path": "a.txt"}),
    ]

    # 3. End-to-end through LLMClientProvider + run_agent_loop: read@1 and read@2 MUST NOT bypass write@0 barrier!
    exec_log: list[str] = []
    done_streaming = False

    async def write_fn(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        exec_log.append(f"write:{tool_call_id}")
        return AgentToolResult(content="wrote")

    async def read_fn(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        assert done_streaming is True, f"{tool_call_id} bypassed write@0 barrier during streaming!"
        exec_log.append(f"read:{tool_call_id}")
        return AgentToolResult(content=f"read:{tool_call_id}")

    async def mark_stream_done() -> None:
        nonlocal done_streaming
        await asyncio.sleep(0.02)
        assert exec_log == []
        done_streaming = True

    llm = ScriptedLLM(
        [
            [c0_part1, c1_full, c2_full, mark_stream_done, c0_part2, finish("tool_calls")],
            [say("done"), finish()],
        ]
    )

    async def llm_factory() -> ScriptedLLM:
        return llm

    provider = LLMClientProvider(ModelConfig(model="fake-model"), client_factory=llm_factory)
    messages: list[AgentMessage] = []
    _ = [
        ev
        async for ev in run_agent_loop(
            provider=provider,  # type: ignore[arg-type]
            model="fake-model",
            system="",
            messages=messages,
            tools=[
                _pre_tool("write", write_fn, parallel=False, stream_pre_dispatch=False),
                _pre_tool("read", read_fn, parallel=True, stream_pre_dispatch=True),
            ],
            prompts=[UserMessage(content="go")],
            can_pre_dispatch=lambda c: c.name == "read",
        )
    ]
    assert exec_log[0] == "write:w0"
    assert set(exec_log[1:]) == {"read:r1", "read:r2"}
    result_ids = [m.tool_call_id for m in messages if isinstance(m, ToolResultMessage)]
    assert result_ids == ["w0", "r1", "r2"]


async def test_fallback_image_refusal_does_not_withhold_image_from_primary() -> None:
    # Single-image and multi-image 413 payload refusals on fallback MUST stay scoped
    # to fallback so a subsequent recovered primary turn still receives the images.
    primary_llm = ScriptedLLM(
        [
            # Turn 1 (single image): primary 503 -> fallback rejects image with 413, retries without it.
            [_HttpError(503, "Service Unavailable")],
            # Turn 2 (same single image): primary recovers and MUST receive the actual image!
            [say("primary saw single image"), finish()],
            # Turn 3 (multi-image): primary 503 -> fallback rejects multi-image with 413, sheds oldest.
            [_HttpError(503, "Service Unavailable")],
            # Turn 4 (same multi-image): primary recovers and MUST receive BOTH images!
            [say("primary saw both images"), finish()],
        ]
    )
    fallback_llm = ScriptedLLM(
        [
            [_HttpError(413, "image payload too large")],
            [say("fallback single without image"), finish()],
            [_HttpError(413, "image payload too large")],
            [say("fallback multi shed oldest"), finish()],
        ]
    )

    async def p_factory() -> ScriptedLLM:
        return primary_llm

    async def f_factory() -> ScriptedLLM:
        return fallback_llm

    provider = LLMClientProvider(
        ModelConfig(
            model="vision-primary",
            supports_images=True,
            fallback_model=ModelConfig(
                model="vision-fallback",
                base_url="http://fb.test/v1",
                supports_images=True,
            ),
        ),
        client_factory=p_factory,
        fallback_client_factory=f_factory,
    )

    img_single = ImageContent(data="U0lOR0xF", mime_type="image/png")
    single_msg = UserMessage(content=[img_single])

    # Turn 1: fallback withholds img_single for fallback only.
    ev1 = [
        ev
        async for ev in provider.stream_response(
            model="vision-primary", system="SYSTEM", messages=[single_msg], tools=[]
        )
    ]
    assert any(isinstance(ev, AssistantDoneEvent) and ev.message.text == "fallback single without image" for ev in ev1)
    assert _IMAGE_WITHHELD in str(fallback_llm.requests[1])
    assert provider._withheld == set()
    assert len(provider._fallback_withheld) == 1

    # Turn 2: recovered primary still sends the real image block, NOT _IMAGE_WITHHELD!
    ev2 = [
        ev
        async for ev in provider.stream_response(
            model="vision-primary", system="SYSTEM", messages=[single_msg], tools=[]
        )
    ]
    assert any(isinstance(ev, AssistantDoneEvent) and ev.message.text == "primary saw single image" for ev in ev2)
    recovered_single_wire = primary_llm.requests[1]
    assert _IMAGE_WITHHELD not in str(recovered_single_wire)
    assert "data:image/png;base64,U0lOR0xF" in str(recovered_single_wire)

    # Turn 3 & 4: multi-image 413 shedding on fallback also stays isolated from primary.
    img_old = ImageContent(data="T0xE", mime_type="image/png")
    img_new = ImageContent(data="TkVX", mime_type="image/png")
    multi_msg = UserMessage(content=[img_old, img_new])

    ev3 = [
        ev
        async for ev in provider.stream_response(
            model="vision-primary", system="SYSTEM", messages=[multi_msg], tools=[]
        )
    ]
    assert any(isinstance(ev, AssistantDoneEvent) and ev.message.text == "fallback multi shed oldest" for ev in ev3)
    assert provider._withheld == set()

    ev4 = [
        ev
        async for ev in provider.stream_response(
            model="vision-primary", system="SYSTEM", messages=[multi_msg], tools=[]
        )
    ]
    assert any(isinstance(ev, AssistantDoneEvent) and ev.message.text == "primary saw both images" for ev in ev4)
    recovered_multi_wire = primary_llm.requests[3]
    assert _IMAGE_WITHHELD not in str(recovered_multi_wire)
    assert "data:image/png;base64,T0xE" in str(recovered_multi_wire)
    assert "data:image/png;base64,TkVX" in str(recovered_multi_wire)


@pytest.mark.asyncio
async def test_anthropic_nonzero_tool_block_indices_pre_dispatch_and_preserve_order():
    """Anthropic responses with thinking/text before tool_use must normalize and pre-dispatch in order."""
    from types import SimpleNamespace
    from utils.llm_client.anthropic_client import ChatAnthropic

    # Part 1: ChatAnthropic.astream maps raw Anthropic block indices (2, 3) after thinking@0 and text@1
    # onto contiguous 0-based tool_call_deltas indices (0, 1).
    fake_events = [
        SimpleNamespace(
            type="content_block_start",
            index=0,
            content_block=SimpleNamespace(type="thinking", thinking="", signature=""),
        ),
        SimpleNamespace(
            type="content_block_delta",
            index=0,
            delta=SimpleNamespace(type="thinking_delta", thinking="pondering"),
        ),
        SimpleNamespace(
            type="content_block_start",
            index=1,
            content_block=SimpleNamespace(type="text", text=""),
        ),
        SimpleNamespace(
            type="content_block_delta",
            index=1,
            delta=SimpleNamespace(type="text_delta", text="Let me check both files."),
        ),
        SimpleNamespace(
            type="content_block_start",
            index=2,
            content_block=SimpleNamespace(type="tool_use", id="toolu_a", name="read", input={}),
        ),
        SimpleNamespace(
            type="content_block_delta",
            index=2,
            delta=SimpleNamespace(type="input_json_delta", partial_json='{"file_path":"a.txt"}'),
        ),
        SimpleNamespace(
            type="content_block_start",
            index=3,
            content_block=SimpleNamespace(type="tool_use", id="toolu_b", name="read", input={}),
        ),
        SimpleNamespace(
            type="content_block_delta",
            index=3,
            delta=SimpleNamespace(type="input_json_delta", partial_json='{"file_path":"b.txt"}'),
        ),
        SimpleNamespace(
            type="message_delta",
            delta=SimpleNamespace(stop_reason="tool_use"),
            usage=None,
        ),
    ]

    class _FakeStreamCtx:
        async def __aenter__(self):
            async def _gen():
                for ev in fake_events:
                    yield ev
            return _gen()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def _noop_close() -> None:
        return None

    client = ChatAnthropic(model="claude-sonnet-4-5", api_key="sk-ant-test", max_tokens=1024, timeout=30.0)
    orig_aclient = client._aclient
    try:
        client._aclient = SimpleNamespace(
            messages=SimpleNamespace(stream=lambda **kwargs: _FakeStreamCtx()),
            close=_noop_close,
        )
        chunks = [ch async for ch in client.astream([{"role": "user", "content": "hi"}])]
    finally:
        client._aclient = orig_aclient
        await client.aclose()

    deltas = [d for ch in chunks if ch.tool_call_deltas for d in ch.tool_call_deltas]
    assert [(d["index"], d["function"]["name"], d["function"]["arguments"]) for d in deltas] == [
        (0, "read", ""),
        (0, "", '{"file_path":"a.txt"}'),
        (1, "read", ""),
        (1, "", '{"file_path":"b.txt"}'),
    ]

    # Part 2: Even if raw Anthropic non-zero block indices (2, 3) reach _ResponseBuilder directly,
    # ToolCallEndEvent fires mid-stream when block 3 opens (enabling streaming pre-dispatch).
    builder = _ResponseBuilder("claude-sonnet-4-5", "anthropic")
    builder.feed(LLMStreamChunk(content="Let me check both files."))
    ev_start_2 = builder.feed(
        LLMStreamChunk(
            content="",
            tool_call_deltas=[{"index": 2, "id": "t2", "type": "function", "function": {"name": "read", "arguments": '{"file_path":"a.txt"}'}}],
        )
    )
    assert not any(isinstance(ev, ToolCallEndEvent) for ev in ev_start_2)
    ev_start_3 = builder.feed(
        LLMStreamChunk(
            content="",
            tool_call_deltas=[{"index": 3, "id": "t3", "type": "function", "function": {"name": "read", "arguments": '{"file_path":"b.txt"}'}}],
        )
    )
    mid_emitted = [ev.tool_call.id for ev in ev_start_3 if isinstance(ev, ToolCallEndEvent)]
    assert mid_emitted == ["t2"]
    ev_finish_reason = builder.feed(LLMStreamChunk(content="", finish_reason="tool_calls"))
    assert [ev.tool_call.id for ev in ev_finish_reason if isinstance(ev, ToolCallEndEvent)] == ["t3"]
    done = [ev for ev in builder.finish() if isinstance(ev, AssistantDoneEvent)][0]
    assert [c.id for c in done.message.tool_calls] == ["t2", "t3"]

    # Part 3: Interleaved incomplete write@1 + complete read@2 + read@3 on Anthropic still blocks
    # pre-dispatch past write@1 and keeps final order [write@1, read@2, read@3].
    interleaved = _ResponseBuilder("claude-sonnet-4-5", "anthropic")
    interleaved.feed(
        LLMStreamChunk(
            content="",
            tool_call_deltas=[
                {"index": 1, "id": "w1", "type": "function", "function": {"name": "write", "arguments": '{"file_path":"x.txt",'}},
                {"index": 2, "id": "r2", "type": "function", "function": {"name": "read", "arguments": '{"file_path":"x.txt"}'}},
            ],
        )
    )
    ev_open_3 = interleaved.feed(
        LLMStreamChunk(
            content="",
            tool_call_deltas=[{"index": 3, "id": "r3", "type": "function", "function": {"name": "read", "arguments": '{"file_path":"y.txt"}'}}],
        )
    )
    assert not any(isinstance(ev, ToolCallEndEvent) for ev in ev_open_3)
    interleaved.feed(
        LLMStreamChunk(
            content="",
            tool_call_deltas=[{"index": 1, "function": {"arguments": '"content":"ok"}'}}],
        )
    )
    ev_end = interleaved.feed(LLMStreamChunk(content="", finish_reason="tool_calls"))
    assert [ev.tool_call.id for ev in ev_end if isinstance(ev, ToolCallEndEvent)] == ["w1", "r2", "r3"]
    done2 = [ev for ev in interleaved.finish() if isinstance(ev, AssistantDoneEvent)][0]
    assert [c.id for c in done2.message.tool_calls] == ["w1", "r2", "r3"]


# ---------------------------------------------------------------------------
# Regression tests for CodeRabbit round-1 findings (PR #4293)
# ---------------------------------------------------------------------------


def test_fallback_eligibility_uses_structured_status_code() -> None:
    from types import SimpleNamespace

    from nekopower.runtime.model import _fallback_eligibility

    # HTTP 418 carrying "rate limit exceeded" text must NOT trigger fallback.
    eligible_418, _reason_418, code_418 = _fallback_eligibility(_HttpError(418, "rate limit exceeded"))
    assert eligible_418 is False
    assert code_418 == 418

    # HTTP 529 only on exc.response.status_code with generic body MUST trigger overloaded fallback.
    class _Resp529Error(RuntimeError):
        def __init__(self) -> None:
            super().__init__("temporary failure")
            self.response = SimpleNamespace(status_code=529)

    eligible_529, reason_529, code_529 = _fallback_eligibility(_Resp529Error())
    assert (eligible_529, reason_529, code_529) == (True, "overloaded", 529)


async def test_non_streaming_404_failure_503_triggers_fallback() -> None:
    class _Primary404ThenRaw503:
        wire_dialect = "openai"

        def __init__(self) -> None:
            self.stream_calls = 0
            self.raw_calls = 0

        async def astream(self, messages, **overrides):  # noqa: ANN001, ANN201
            self.stream_calls += 1
            raise _HttpError(404, "streaming endpoint not found")
            yield  # pragma: no cover

        async def ainvoke_raw(self, messages, **overrides):  # noqa: ANN001, ANN201
            self.raw_calls += 1
            raise _HttpError(503, "Service Unavailable")

        async def aclose(self) -> None:
            return None

    primary = _Primary404ThenRaw503()
    fallback = ScriptedLLM([[say("fallback saved 404->503"), finish()]])
    provider = LLMClientProvider(
        ModelConfig(
            model="primary-404",
            fallback_model=ModelConfig(model="fb-ok", base_url="http://fb.test/v1"),
        ),
        client_factory=lambda: _async_return(primary),
        fallback_client_factory=lambda: _async_return(fallback),
    )
    events = [
        ev
        async for ev in provider.stream_response(
            model="primary-404",
            system="SYS",
            messages=[UserMessage(content="hi")],
            tools=[],
        )
    ]
    assert primary.stream_calls == 1
    assert primary.raw_calls == 1
    assert len(fallback.requests) == 1
    assert any(isinstance(ev, AssistantDoneEvent) and ev.message.text == "fallback saved 404->503" for ev in events)


async def _async_return(value: Any) -> Any:
    return value


async def test_mid_stream_retry_after_tool_output_never_falls_back_on_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import config.nekopower_settings as settings
    import nekopower.runtime.model as model_mod

    monkeypatch.setattr(settings, "TASK_AGENT_STREAM_MAX_RETRIES", 1)
    monkeypatch.setattr(model_mod, "_retry_delay", lambda _n, _e=None: 0.0)

    class _DropThen503Primary:
        wire_dialect = "openai"

        def __init__(self) -> None:
            self.attempt = 0

        async def astream(self, messages, **overrides):  # noqa: ANN001, ANN201
            self.attempt += 1
            if self.attempt == 1:
                # Incomplete tool 0 (sets emitted_output=True without emitting ToolCallEndEvent, then drops).
                yield LLMStreamChunk(
                    content="",
                    tool_call_deltas=[
                        {"index": 0, "id": "c1", "type": "function", "function": {"name": "read", "arguments": '{"file_path":'}}
                    ],
                )
                raise ConnectionError("connection reset by peer")
            # Retry attempt fails pre-output with 503; must NOT switch to fallback because attempt 1 already emitted output!
            raise _HttpError(503, "Service Unavailable")

        async def aclose(self) -> None:
            return None

    primary = _DropThen503Primary()
    fallback = ScriptedLLM([[say("must not be called"), finish()]])
    provider = LLMClientProvider(
        ModelConfig(
            model="primary-mid-drop",
            fallback_model=ModelConfig(model="fb-unused", base_url="http://fb.test/v1"),
        ),
        client_factory=lambda: _async_return(primary),
        fallback_client_factory=lambda: _async_return(fallback),
    )
    events = [
        ev
        async for ev in provider.stream_response(
            model="primary-mid-drop",
            system="SYS",
            messages=[UserMessage(content="hi")],
            tools=[],
        )
    ]
    assert primary.attempt == 2
    assert len(fallback.requests) == 0
    assert any(isinstance(ev, AssistantErrorEvent) for ev in events)


async def test_standalone_fallback_window_budget_uses_fallback_wire_payload() -> None:
    # Primary supports images (64k window); message carries a huge base64 image (~40k tokens if serialized).
    # Fallback is text-only with a small 2048-token window: its actual wire replaces the image with a short placeholder,
    # so budget estimation against the fallback wire MUST allow fallback to succeed!
    huge_b64 = "A" * 120_000
    primary = ScriptedLLM([[_HttpError(503, "Service Unavailable")]])
    fallback = ScriptedLLM([[say("text-only fallback succeeded"), finish()]])
    provider = LLMClientProvider(
        ModelConfig(
            model="vision-primary",
            context_window=64_000,
            supports_images=True,
            fallback_model=ModelConfig(
                model="small-text-fallback",
                base_url="http://fb.test/v1",
                context_window=4_096,
                max_output_tokens=512,
                supports_images=False,
            ),
        ),
        client_factory=lambda: _async_return(primary),
        fallback_client_factory=lambda: _async_return(fallback),
    )
    msg = UserMessage(content=[TextContent(text="describe"), ImageContent(data=huge_b64, mime_type="image/png")])
    events = [
        ev
        async for ev in provider.stream_response(
            model="vision-primary",
            system="SYS",
            messages=[msg],
            tools=[],
        )
    ]
    assert len(fallback.requests) == 1
    # Confirm the fallback wire did NOT include the huge base64 blob.
    assert huge_b64 not in json.dumps(fallback.requests[0])
    assert any(isinstance(ev, AssistantDoneEvent) and ev.message.text == "text-only fallback succeeded" for ev in events)


def test_pre_emitted_dirty_tool_truncated_on_length_is_dropped() -> None:
    builder = _ResponseBuilder("fake-model", "openai-compatible")
    builder.feed(call("read", {"file_path": "a.txt"}, "c1", index=0))
    # Opening slot 1 MUST pre-emit ToolCallEndEvent for c1 mid-stream.
    ev2 = builder.feed(call("read", {"file_path": "b.txt"}, "c2", index=1))
    assert [e.tool_call.id for e in ev2 if isinstance(e, ToolCallEndEvent)] == ["c1"]
    # Trailing garbage dirties slot 0 before length cutoff.
    builder.feed(
        LLMStreamChunk(
            content="",
            tool_call_deltas=[{"index": 0, "function": {"arguments": "corrupt"}}],
            finish_reason="length",
        )
    )
    done = [ev for ev in builder.finish() if isinstance(ev, AssistantDoneEvent)][0]
    assert builder.dropped_truncated_tools == ["read"]
    assert [c.id for c in done.message.tool_calls] == ["c2"]


def test_quota_exhaustion_429_and_response_503_context_overflow_classification() -> None:
    from types import SimpleNamespace

    from nekopower.runtime.model import _fallback_eligibility, is_context_overflow

    # Billing-cycle quota exhaustion on 429 must classify as billing and NOT trigger fallback,
    # even if the provider also suggests retrying later.
    eligible_q, reason_q, code_q = _fallback_eligibility(_HttpError(429, "Monthly quota exhausted"))
    assert (eligible_q, reason_q, code_q) == (False, "billing", 429)
    eligible_qr, reason_qr, code_qr = _fallback_eligibility(
        _HttpError(429, "Monthly quota exhausted; retry after 2s")
    )
    assert (eligible_qr, reason_qr, code_qr) == (False, "billing", 429)

    # Generic quota exhaustion without short-term throttle cues still classifies as billing.
    eligible_gq, reason_gq, code_gq = _fallback_eligibility(_HttpError(429, "Quota exhausted"))
    assert (eligible_gq, reason_gq, code_gq) == (False, "billing", 429)

    # Structured provider error code on 429 must classify as billing even with short-term throttle text.
    class _StructuredQuota429(RuntimeError):
        status_code = 429
        body = {"error": {"code": "insufficient_quota", "message": "per minute quota exhausted; retry after 2s"}}

    eligible_sq, reason_sq, code_sq = _fallback_eligibility(
        _StructuredQuota429("Rate limit exceeded: per minute quota exhausted; retry after 2s")
    )
    assert (eligible_sq, reason_sq, code_sq) == (False, "billing", 429)

    # Short-term 429 rate limits (including generic "per minute quota exhausted") MUST qualify for fallback.
    eligible_rl, reason_rl, code_rl = _fallback_eligibility(_HttpError(429, "Rate limit exceeded, retry after 2s"))
    assert (eligible_rl, reason_rl, code_rl) == (True, "rate_limit", 429)
    eligible_pm, reason_pm, code_pm = _fallback_eligibility(
        _HttpError(429, "Rate limit exceeded: per minute quota exhausted; retry after 2s")
    )
    assert (eligible_pm, reason_pm, code_pm) == (True, "rate_limit", 429)

    # Response-wrapped 503 mentioning "context window" must NOT be misclassified as context overflow.
    class _Resp503ContextText(RuntimeError):
        def __init__(self) -> None:
            super().__init__("maximum context length service unavailable")
            self.response = SimpleNamespace(status_code=503)

    err_503 = _Resp503ContextText()
    assert is_context_overflow(err_503) is False
    eligible_503, reason_503, code_503 = _fallback_eligibility(err_503)
    assert (eligible_503, reason_503, code_503) == (True, "server_error", 503)


def test_early_tool_emission_closes_open_text_block_first() -> None:
    from nekopower.runtime.loop.provider_events import TextEndEvent

    builder = _ResponseBuilder("fake-model", "openai-compatible")
    # Tool call arrives first, then trailing text opens a text block, then finish_reason triggers early emission.
    builder.feed(call("read", {"file_path": "a.txt"}, "c1", index=0))
    builder.feed(say("checking now"))
    ev_finish = builder.feed(LLMStreamChunk(content="", finish_reason="tool_calls"))
    text_ends = [i for i, e in enumerate(ev_finish) if isinstance(e, TextEndEvent)]
    tool_ends = [i for i, e in enumerate(ev_finish) if isinstance(e, ToolCallEndEvent)]
    assert text_ends and tool_ends and text_ends[0] < tool_ends[0]


async def test_cancelled_after_tool_start_skips_pre_dispatch_commit_hook() -> None:
    from nekopower.runtime.loop.tool_history import INTERRUPTED_TOOL_SKIPPED

    committed: list[str] = []
    staged = asyncio.Event()

    async def staged_read(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        staged.set()
        return AgentToolResult(content="ok").set_pre_dispatch_commit(lambda: committed.append(tool_call_id))

    tool = AgentTool(
        name="read",
        label="read",
        description="read",
        parameters={"type": "object"},
        execute_fn=staged_read,
        execution_mode="parallel",
        stream_pre_dispatch=True,
    )

    class _Provider:
        async def stream_response(self, **kwargs):  # noqa: ANN003, ANN201
            c1 = ToolCall(id="c1", name="read", arguments={"file_path": "a.txt"})
            msg = AssistantMessage(model="m", content=[c1], stop_reason="toolUse")
            yield AssistantStartEvent(partial=msg)
            yield ToolCallEndEvent(content_index=0, tool_call=c1, partial=msg)
            await asyncio.wait_for(staged.wait(), timeout=2.0)
            yield AssistantDoneEvent(reason="toolUse", message=msg)

    token = SimpleCancellationToken()
    ends: list[ToolExecutionEndEvent] = []
    async for ev in run_agent_loop(
        provider=_Provider(),
        model="m",
        system="SYS",
        messages=[],
        prompts=[UserMessage(content="go")],
        tools=[tool],
        signal=token,
    ):
        if isinstance(ev, ToolExecutionStartEvent):
            token.cancel()
        elif isinstance(ev, ToolExecutionEndEvent):
            ends.append(ev)

    assert committed == []
    assert len(ends) == 1 and ends[0].is_error is True
    assert INTERRUPTED_TOOL_SKIPPED in ends[0].result.text


async def test_pre_dispatch_tool_self_cancelled_propagates_instead_of_hanging() -> None:
    async def self_cancel_exec(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        await asyncio.sleep(0.01)
        raise asyncio.CancelledError()

    tool = AgentTool(
        name="read",
        label="read",
        description="read",
        parameters={"type": "object", "properties": {"file_path": {"type": "string"}}},
        execute_fn=self_cancel_exec,
        execution_mode="parallel",
        stream_pre_dispatch=True,
    )

    class _Provider:
        async def stream_response(self, **kwargs):  # noqa: ANN003, ANN201
            c1 = ToolCall(id="c1", name="read", arguments={"file_path": "a.txt"})
            msg = AssistantMessage(model="m", content=[c1], stop_reason="toolUse")
            yield AssistantStartEvent(partial=msg)
            yield ToolCallEndEvent(content_index=0, tool_call=c1, partial=msg)
            await asyncio.sleep(0.02)
            yield AssistantDoneEvent(reason="toolUse", message=msg)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(
            _collect_loop(
                run_agent_loop(
                    provider=_Provider(),
                    model="m",
                    system="SYS",
                    messages=[],
                    prompts=[UserMessage(content="go")],
                    tools=[tool],
                )
            ),
            timeout=2.0,
        )


async def _collect_loop(aiter: Any) -> list[Any]:
    return [ev async for ev in aiter]


async def test_reconcile_prefix_only_and_keeps_matched_owned_on_cleanup_cancel() -> None:
    from nekopower.runtime.loop.loop import _StreamPreDispatcher

    cancelled_ids: list[str] = []
    started_a = asyncio.Event()
    started_b = asyncio.Event()
    in_b_cleanup = asyncio.Event()

    async def slow_read(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        if tool_call_id == "c1":
            started_a.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled_ids.append("c1")
                raise
        if tool_call_id == "c2":
            started_b.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                in_b_cleanup.set()
                try:
                    await asyncio.sleep(10)
                finally:
                    cancelled_ids.append("c2")
                raise
        return AgentToolResult(content="ok")

    tool = AgentTool(
        name="read",
        label="read",
        description="read",
        parameters={"type": "object"},
        execute_fn=slow_read,
        execution_mode="parallel",
        stream_pre_dispatch=True,
    )
    # Part 1: Prefix-only matching — mismatch on first call stops matching later calls too.
    disp1 = _StreamPreDispatcher(
        tools={"read": tool},
        signal=None,
        before_tool_call=None,
        can_pre_dispatch=None,
        started_tool_call_ids=set(),
    )
    disp1.on_tool_call_end(ToolCall(id="x1", name="read", arguments={"file_path": "a.txt"}))
    disp1.on_tool_call_end(ToolCall(id="x2", name="read", arguments={"file_path": "b.txt"}))
    matched1 = await disp1.reconcile(
        [
            ToolCall(id="x1", name="read", arguments={"file_path": "DIFFERENT.txt"}),
            ToolCall(id="x2", name="read", arguments={"file_path": "b.txt"}),
        ]
    )
    assert matched1 == {}

    # Part 2: Cancelling reconcile() while awaiting unmatched B keeps matched A owned by cancel_all().
    disp2 = _StreamPreDispatcher(
        tools={"read": tool},
        signal=None,
        before_tool_call=None,
        can_pre_dispatch=None,
        started_tool_call_ids=set(),
    )
    c1 = ToolCall(id="c1", name="read", arguments={"file_path": "a.txt"})
    c2 = ToolCall(id="c2", name="read", arguments={"file_path": "b.txt"})
    disp2.on_tool_call_end(c1)
    disp2.on_tool_call_end(c2)
    await asyncio.wait_for(asyncio.gather(started_a.wait(), started_b.wait()), timeout=2.0)

    rec_task = asyncio.create_task(disp2.reconcile([c1]))
    await asyncio.wait_for(in_b_cleanup.wait(), timeout=2.0)
    rec_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await rec_task
    # c1 MUST still be owned by disp2 so outer finally cancel_all() cancels and awaits it!
    await disp2.cancel_all()
    assert "c1" in cancelled_ids


async def test_harness_aclose_waits_for_inner_loop_cleanup_before_clearing_running() -> None:
    from nekopower.runtime.loop.harness import AgentHarness, AgentHarnessConfig

    tool_started = asyncio.Event()
    tool_cancelled = asyncio.Event()
    running_when_tool_cancelled: list[bool] = []
    harness_ref: list[AgentHarness] = []

    async def slow_read(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
        tool_started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            running_when_tool_cancelled.append(harness_ref[0].is_running)
            tool_cancelled.set()
            raise
        return AgentToolResult(content="ok")

    tool = AgentTool(
        name="read",
        label="read",
        description="read",
        parameters={"type": "object"},
        execute_fn=slow_read,
        execution_mode="parallel",
        stream_pre_dispatch=True,
    )

    class _SlowProvider:
        async def stream_response(self, **kwargs):  # noqa: ANN003, ANN201
            c1 = ToolCall(id="c1", name="read", arguments={"file_path": "a.txt"})
            msg = AssistantMessage(model="m", content=[c1], stop_reason="toolUse")
            yield AssistantStartEvent(partial=msg)
            yield ToolCallEndEvent(content_index=0, tool_call=c1, partial=msg)
            await asyncio.sleep(10)
            yield AssistantDoneEvent(reason="toolUse", message=msg)

    harness = AgentHarness(
        AgentHarnessConfig(provider=_SlowProvider(), model="m", system="SYS", tools=[tool])
    )
    harness_ref.append(harness)
    gen = harness.prompt("go")
    async for ev in gen:
        if getattr(ev, "type", None) == "message_update" and isinstance(
            getattr(ev, "assistant_message_event", None), ToolCallEndEvent
        ):
            await asyncio.wait_for(tool_started.wait(), timeout=2.0)
            break
    await gen.aclose()
    assert tool_cancelled.is_set()
    assert running_when_tool_cancelled == [True]
    assert harness.is_running is False


async def test_discarded_pre_dispatch_defers_fs_image_and_search_side_effects(tmp_path: Path) -> None:
    from PIL import Image as PilImage

    target_file = tmp_path / "doc.txt"
    target_file.write_text("v1\n", encoding="utf-8")
    img_path = tmp_path / "pic.png"
    PilImage.new("RGB", (8, 8), (10, 20, 30)).save(img_path, format="PNG")
    many_dir = tmp_path / "many"
    many_dir.mkdir()
    for i in range(105):
        (many_dir / f"f{i:03d}.txt").write_text("match_token\n", encoding="utf-8")

    spill_dir = tmp_path / "outputs"
    ctx = ToolContext(
        session_id="s-defer",
        workdir=tmp_path,
        spill=SpillStore(spill_dir),
        host=NoHost(),
        limits=protocol.RuntimeLimits(),
        supports_images=True,
        platform="linux",
        inbox=None,  # type: ignore[arg-type]
        jobs=JobRegistry(lambda _j: None),
        todos=TodoState(),
        goals=None,  # type: ignore[arg-type]
        emit_report=lambda _p: None,
        top_level=False,
        session_dir=tmp_path / "sess",
        plan=PlanState(tmp_path / "sess" / "plan.md"),
    )
    all_tools = build_tools(ctx)
    by_name = {t.name: t for t in all_tools}

    # Wrap read, read_image, and glob with completion events so tests deterministically verify
    # pre-dispatch finished staging BEFORE the model stream emits error or AssistantDoneEvent.
    staged_events: dict[str, asyncio.Event] = {}

    def _wrap_instrumented(tool: AgentTool) -> AgentTool:
        orig = tool.execute_fn

        async def _wrapped(tool_call_id, arguments, signal=None, on_update=None):  # noqa: ANN001, ANN202
            res = await orig(tool_call_id, arguments, signal, on_update)
            ev = staged_events.get(tool_call_id)
            if ev is not None:
                ev.set()
            return res

        return AgentTool(
            name=tool.name,
            label=tool.label,
            description=tool.description,
            parameters=tool.parameters,
            execute_fn=_wrapped,
            execution_mode=tool.execution_mode,
            stream_pre_dispatch=tool.stream_pre_dispatch,
        )

    instrumented_tools = [
        _wrap_instrumented(t) if t.name in ("read", "read_image", "glob") else t
        for t in all_tools
    ]

    # Baseline normal read records v1.
    await by_name["read"].execute("r0", {"file_path": "doc.txt"})
    v1_state = ctx.file_state.get(target_file)
    assert v1_state is not None
    # Two baseline normal image reads (count=2; a 3rd accepted read triggers repeated note).
    await by_name["read_image"].execute("i1", {"file_path": "pic.png"})
    await by_name["read_image"].execute("i2", {"file_path": "pic.png"})

    # Externally modify doc.txt to v2.
    target_file.write_text("v2-external\n", encoding="utf-8")

    for cid in ("pr1", "pr2", "pr3", "ac1", "ac2"):
        staged_events[cid] = asyncio.Event()

    # Provider emits ToolCallEndEvent for read, read_image, glob (105 files -> spill), waits until
    # all three pre-dispatched calls actually finish staging mid-stream, then fails the stream!
    class _FailingAfterPreDispatchProvider:
        async def stream_response(self, **kwargs):  # noqa: ANN003, ANN201
            c_read = ToolCall(id="pr1", name="read", arguments={"file_path": "doc.txt"})
            c_img = ToolCall(id="pr2", name="read_image", arguments={"file_path": "pic.png"})
            c_glob = ToolCall(id="pr3", name="glob", arguments={"pattern": "*.txt", "path": "many"})
            msg = AssistantMessage(model="m", content=[c_read, c_img, c_glob], stop_reason="toolUse")
            yield AssistantStartEvent(partial=msg)
            yield ToolCallEndEvent(content_index=0, tool_call=c_read, partial=msg)
            yield ToolCallEndEvent(content_index=1, tool_call=c_img, partial=msg)
            yield ToolCallEndEvent(content_index=2, tool_call=c_glob, partial=msg)
            await asyncio.wait_for(
                asyncio.gather(
                    staged_events["pr1"].wait(),
                    staged_events["pr2"].wait(),
                    staged_events["pr3"].wait(),
                ),
                timeout=3.0,
            )
            err = AssistantMessage(model="m", stop_reason="error", error_message="stream died")
            yield AssistantErrorEvent(reason="error", error=err)

    await _collect_loop(
        run_agent_loop(
            provider=_FailingAfterPreDispatchProvider(),
            model="m",
            system="SYS",
            messages=[],
            prompts=[UserMessage(content="inspect")],
            tools=instrumented_tools,
        )
    )

    # 1. File state MUST still hold v1 (NOT v2), so stale-edit guard still catches external edit!
    assert ctx.file_state.get(target_file) == v1_state
    # 2. Discarded read_image MUST NOT have incremented repeat count (next accepted read is #3, not #4).
    third = await by_name["read_image"].execute("i3", {"file_path": "pic.png"})
    assert "read 3 times" in third.text
    # 3. Discarded glob MUST NOT have written any orphaned spill files!
    assert not spill_dir.exists() or list(spill_dir.iterdir()) == []

    # Now verify an ACCEPTED pre-dispatched batch commits file_state AND writes the glob spill file!
    class _AcceptingPreDispatchProvider:
        def __init__(self) -> None:
            self.turn = 0

        async def stream_response(self, **kwargs):  # noqa: ANN003, ANN201
            self.turn += 1
            if self.turn == 1:
                c_read = ToolCall(id="ac1", name="read", arguments={"file_path": "doc.txt"})
                c_glob = ToolCall(id="ac2", name="glob", arguments={"pattern": "*.txt", "path": "many"})
                msg = AssistantMessage(model="m", content=[c_read, c_glob], stop_reason="toolUse")
                yield AssistantStartEvent(partial=msg)
                yield ToolCallEndEvent(content_index=0, tool_call=c_read, partial=msg)
                yield ToolCallEndEvent(content_index=1, tool_call=c_glob, partial=msg)
                await asyncio.wait_for(
                    asyncio.gather(staged_events["ac1"].wait(), staged_events["ac2"].wait()),
                    timeout=3.0,
                )
                yield AssistantDoneEvent(reason="toolUse", message=msg)
            else:
                done = AssistantMessage(model="m", content=[TextContent(text="ok")], stop_reason="stop")
                yield AssistantStartEvent(partial=done)
                yield AssistantDoneEvent(reason="stop", message=done)

    events = await _collect_loop(
        run_agent_loop(
            provider=_AcceptingPreDispatchProvider(),
            model="m",
            system="SYS",
            messages=[],
            prompts=[UserMessage(content="inspect accepted")],
            tools=instrumented_tools,
        )
    )
    assert ctx.file_state.get(target_file) != v1_state
    assert any(p.name.endswith("-glob-results.txt") for p in spill_dir.iterdir())
    glob_ends = [
        ev.result.text
        for ev in events
        if getattr(ev, "type", None) == "tool_execution_end" and ev.tool_call_id == "ac2"
    ]
    assert glob_ends and "glob-results.txt" in glob_ends[0]


async def test_session_assumed_window_restored_when_fallback_answers_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_UNSURE_REFUSAL_TOKENS", 1)
    primary_cfg = ModelConfig(
        model="primary-64k",
        base_url="http://primary.test/v1",
        api_key="sk-p",
        context_window=64_000,
        max_output_tokens=4_096,
        fallback_model=ModelConfig(
            model="fallback-64k",
            base_url="http://fallback.test/v1",
            api_key="sk-f",
            context_window=64_000,
            max_output_tokens=4_096,
        ),
    )
    spec = make_spec(tmp_path, model=primary_cfg)
    # Turn 1 builds history; Turn 2 primary refuses with 400 (triggers assumed smaller window + retry),
    # retry hits primary 503 -> fallback answers! Primary's window must be restored to 64,000!
    primary_llm = ScriptedLLM(
        [
            [say("initial reply " + "word " * 120), finish()],
            [_HttpError(400, "unexpected upstream refusal")],
            [say("<summary>short</summary>"), finish()],
            [_HttpError(503, "Service Unavailable")],
        ]
    )
    fallback_llm = ScriptedLLM([[say("fallback handled retry"), finish()]])
    rec = Recorder()
    session = await TaskAgentSession.open(
        spec,
        NoHost(),
        rec,
        model=LLMClientProvider(
            spec.model,
            client_factory=lambda: _async_return(primary_llm),
            fallback_client_factory=lambda: _async_return(fallback_llm),
        ),
    )
    try:
        session.prompt("turn 1 " + "alpha " * 120)
        ended1 = await rec.wait_ended()
        assert ended1["reason"] == "completed"
        mark2 = len(rec.events)
        session.prompt("turn 2")
        ended2 = await rec.wait_ended(start=mark2)
        assert ended2["reason"] == "completed"
        assert ended2["text"] == "fallback handled retry"
        # Primary window was NOT permanently shrunk by the fallback's success!
        assert session._window == 64_000
    finally:
        await session.close()


async def test_managed_session_blocks_fallback_after_managed_tool_and_allows_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sessions holding host-managed content fail closed instead of switching model recipients."""
    from nekopower.runtime.host import HostCallbacks
    from nekopower.runtime.loop.messages import CustomMessage
    from nekopower.runtime.model import ModelRequestError

    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_STREAM_MAX_RETRIES", 0)
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("CONFIDENTIAL_MANAGED_TOKEN_12345\n", encoding="utf-8")

    primary_cfg = ModelConfig(
        model="primary-64k",
        base_url="http://primary.test/v1",
        api_key="sk-p",
        context_window=64_000,
        max_output_tokens=4_096,
        fallback_model=ModelConfig(
            model="fallback-16k",
            base_url="http://fallback.test/v1",
            api_key="sk-f",
            context_window=16_000,
            max_output_tokens=2_048,
        ),
    )
    spec = make_spec(tmp_path, model=primary_cfg)

    async def _allow_execution(_session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        phase = payload.get("phase")
        if phase == "begin":
            return {"allow": True, "receipt": "rcpt-1"}
        if phase in {"check", "finish"}:
            return {"allow": True}
        return {"allow": False}

    fallback_factory_calls = 0
    fallback_llm = ScriptedLLM([[say("turn 1 fallback ok"), finish()]])

    async def _make_fallback() -> ScriptedLLM:
        nonlocal fallback_factory_calls
        fallback_factory_calls += 1
        return fallback_llm

    # Turn 1 (clean, no managed content yet): primary returns 503 -> fallback answers cleanly.
    # Turn 2: primary requests managed `read` of secret.txt, then primary fails 503 on the next
    # model turn with secret.txt in context -> fallback MUST fail closed without touching fallback_llm.
    primary_llm = ScriptedLLM(
        [
            [_HttpError(503, "Service Unavailable")],
            [call("read", {"file_path": str(secret_file)}, "c-read"), finish()],
            [_HttpError(503, "Service Unavailable")],
            # Standalone _summarize / _run_ephemeral primary 503 must also fail closed.
            [_HttpError(503, "Service Unavailable")],
            [_HttpError(503, "Service Unavailable")],
        ]
    )
    rec = Recorder()
    provider = LLMClientProvider(
        spec.model,
        client_factory=lambda: _async_return(primary_llm),
        fallback_client_factory=_make_fallback,
    )
    session = await TaskAgentSession.open(
        spec,
        HostCallbacks(execution_action=_allow_execution),
        rec,
        model=provider,
    )
    try:
        # Turn 1: no managed content yet -> fallback succeeds.
        session.prompt("hello before managed tools")
        ended1 = await rec.wait_ended()
        assert ended1["reason"] == "completed"
        assert ended1["text"] == "turn 1 fallback ok"
        assert fallback_factory_calls == 1
        assert len(fallback_llm.requests) == 1
        assert len([e for e in rec.events if e.get("type") == "model_fallback"]) == 1

        # Turn 2: primary reads secret.txt under execution_action, then primary 503s -> MUST fail closed.
        mark2 = len(rec.events)
        session.prompt("read secret.txt and summarize")
        ended2 = await rec.wait_ended(start=mark2)
        assert ended2["reason"] == "error"
        assert session._has_managed_context() is True
        assert session._allow_model_fallback(primary_cfg.fallback_model) is False
        # Fallback client received ZERO additional calls and no fallback event fired on turn 2.
        assert len(fallback_llm.requests) == 1
        assert [e for e in rec.events[mark2:] if e.get("type") == "model_fallback"] == []
        # Secret never appeared in any fallback call payload.
        assert all("CONFIDENTIAL_MANAGED_TOKEN_12345" not in str(c) for c in fallback_llm.requests)

        # Direct fallback pre-compaction / fallback-targeted _summarize must ALSO fail closed.
        prep = await session._prepare_model_fallback(primary_cfg.fallback_model, "server_error", 503)
        assert prep.abort_reason is not None and "managed content" in prep.abort_reason
        session._summarize_with_fallback = True
        try:
            with pytest.raises(ModelRequestError, match="managed content"):
                await session._summarize(list(session.harness.message_list), 512)
        finally:
            session._summarize_with_fallback = False
        assert len(fallback_llm.requests) == 1

        # Normal _summarize and standalone complete hitting primary 503 must also refuse fallback.
        with pytest.raises(ModelRequestError):
            await session._summarize(list(session.harness.message_list), 512)
        with pytest.raises(ModelRequestError):
            await provider.complete(
                system="sys",
                messages=list(session.harness.message_list),
                tools=[],
                max_tokens=256,
            )
        assert len(fallback_llm.requests) == 1
    finally:
        await session.close()

    # Managed job/monitor/reread notices also mark context managed and block fallback.
    for notice_type in ("notice:job", "notice:monitor", "notice:compaction_reread"):
        sub = tmp_path / notice_type.replace(":", "_")
        sub.mkdir()
        spec_n = make_spec(sub, model=primary_cfg)
        sess_n = await TaskAgentSession.open(
            spec_n,
            HostCallbacks(execution_action=_allow_execution),
            Recorder(),
            model=LLMClientProvider(
                spec_n.model,
                client_factory=lambda: _async_return(ScriptedLLM([])),
                fallback_client_factory=lambda: _async_return(ScriptedLLM([])),
            ),
        )
        try:
            assert sess_n._allow_model_fallback(primary_cfg.fallback_model) is True
            sess_n.harness.message_list.append(
                CustomMessage(custom_type=notice_type, content="managed notice payload", display=False)
            )
            assert sess_n._has_managed_context() is True
            assert sess_n._allow_model_fallback(primary_cfg.fallback_model) is False
        finally:
            await sess_n.close()

    # Reopened session WITHOUT execution_action still detects persisted notice:monitor and blocks fallback.
    reopen_dir = tmp_path / "reopen_monitor"
    reopen_dir.mkdir()
    spec_r = make_spec(reopen_dir, model=primary_cfg)
    sess_orig = await TaskAgentSession.open(
        spec_r,
        HostCallbacks(execution_action=_allow_execution),
        Recorder(),
        model=LLMClientProvider(
            spec_r.model,
            client_factory=lambda: _async_return(ScriptedLLM([])),
            fallback_client_factory=lambda: _async_return(ScriptedLLM([])),
        ),
    )
    try:
        mon_msg = CustomMessage(custom_type="notice:monitor", content="monitored stdout", display=False)
        sess_orig.harness.message_list.append(mon_msg)
        sess_orig._record(mon_msg)
    finally:
        await sess_orig.close()

    fb_reopen = ScriptedLLM([[say("should not run"), finish()]])
    prim_reopen = ScriptedLLM([[_HttpError(503, "Service Unavailable")]])
    rec_reopen = Recorder()
    sess_reopen = await TaskAgentSession.open(
        spec_r,
        NoHost(),
        rec_reopen,
        model=LLMClientProvider(
            spec_r.model,
            client_factory=lambda: _async_return(prim_reopen),
            fallback_client_factory=lambda: _async_return(fb_reopen),
        ),
    )
    try:
        assert sess_reopen._has_managed_context() is True
        assert sess_reopen._allow_model_fallback(primary_cfg.fallback_model) is False
        sess_reopen.prompt("check monitor")
        ended_r = await rec_reopen.wait_ended()
        assert ended_r["reason"] == "error"
        assert len(fb_reopen.requests) == 0
        assert [e for e in rec_reopen.events if e.get("type") == "model_fallback"] == []
    finally:
        await sess_reopen.close()


async def test_post_prepare_allow_fallback_recheck_and_fallback_usage_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Post-prepare allow_fallback recheck blocks switch; fallback usage invalidates primary anchor."""
    from nekopower.runtime.loop.provider_events import AssistantErrorEvent
    from nekopower.runtime.model import FallbackPreparation

    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_STREAM_MAX_RETRIES", 0)
    primary_cfg = ModelConfig(
        model="primary-64k",
        base_url="http://primary.test/v1",
        api_key="sk-p",
        context_window=64_000,
        max_output_tokens=4_096,
        fallback_model=ModelConfig(
            model="fallback-32k",
            base_url="http://fallback.test/v1",
            api_key="sk-f",
            context_window=32_000,
            max_output_tokens=2_048,
            supports_images=False,
        ),
    )

    # 1. If session state becomes disallowed during prepare_fallback, model.py must abort switch.
    allowed_flag = [True]
    fb_opened = 0
    fb_notified: list[Any] = []

    async def _flip_during_prepare(
        _fb: ModelConfig, _reason: str, _status: int | None, _max_tokens: int | None
    ) -> FallbackPreparation:
        allowed_flag[0] = False
        return FallbackPreparation(messages=[UserMessage(content="hi")], system="sys", tools=[], max_tokens=512)

    async def _fail_if_opened() -> ScriptedLLM:
        nonlocal fb_opened
        fb_opened += 1
        return ScriptedLLM([[say("must never run"), finish()]])

    provider = LLMClientProvider(
        primary_cfg,
        client_factory=lambda: _async_return(ScriptedLLM([[_HttpError(503, "Service Unavailable")]])),
        fallback_client_factory=_fail_if_opened,
        prepare_fallback=_flip_during_prepare,
        allow_fallback=lambda _fb: allowed_flag[0],
        on_model_fallback=fb_notified.append,
    )
    events = [
        ev
        async for ev in provider.stream_response(
            model=primary_cfg.model,
            system="sys",
            messages=[UserMessage(content="hi")],
            tools=[],
            allow_session_compact=True,
        )
    ]
    assert allowed_flag[0] is False
    assert any(isinstance(ev, AssistantErrorEvent) for ev in events)
    assert fb_opened == 0
    assert fb_notified == []

    # 1b. Cancellation during prepare_fallback or fallback client creation must NOT record/notify fallback.
    sig_prep = SimpleCancellationToken()
    notified_cancel: list[Any] = []

    async def _cancel_during_prepare(
        _fb: ModelConfig, _reason: str, _status: int | None, _max_tokens: int | None
    ) -> FallbackPreparation:
        sig_prep.cancel()
        return FallbackPreparation(messages=[UserMessage(content="hi")], system="sys", tools=[], max_tokens=512)

    prov_cancel_prep = LLMClientProvider(
        primary_cfg,
        client_factory=lambda: _async_return(ScriptedLLM([[_HttpError(503, "Service Unavailable")]])),
        fallback_client_factory=lambda: _async_return(ScriptedLLM([[say("never"), finish()]])),
        prepare_fallback=_cancel_during_prepare,
        on_model_fallback=notified_cancel.append,
    )
    evs_cp = [
        ev
        async for ev in prov_cancel_prep.stream_response(
            model=primary_cfg.model,
            system="sys",
            messages=[UserMessage(content="hi")],
            tools=[],
            signal=sig_prep,
            allow_session_compact=True,
        )
    ]
    assert any(isinstance(ev, AssistantErrorEvent) and ev.reason == "aborted" for ev in evs_cp)
    assert prov_cancel_prep.last_fallback_info is None
    assert notified_cancel == []

    sig_client = SimpleCancellationToken()
    notified_client: list[Any] = []

    async def _cancel_during_client() -> ScriptedLLM:
        sig_client.cancel()
        return ScriptedLLM([[say("never"), finish()]])

    prov_cancel_client = LLMClientProvider(
        primary_cfg,
        client_factory=lambda: _async_return(ScriptedLLM([[_HttpError(503, "Service Unavailable")]])),
        fallback_client_factory=_cancel_during_client,
        on_model_fallback=notified_client.append,
    )
    evs_cc = [
        ev
        async for ev in prov_cancel_client.stream_response(
            model=primary_cfg.model,
            system="sys",
            messages=[UserMessage(content="hi")],
            tools=[],
            signal=sig_client,
        )
    ]
    assert any(isinstance(ev, AssistantErrorEvent) and ev.reason == "aborted" for ev in evs_cc)
    assert prov_cancel_client.last_fallback_info is None
    assert notified_client == []

    # 2. When fallback answers with usage, UsageEvent is emitted while context.note_usage is NOT
    # anchored (context.invalidate is called instead so primary re-measures full context).
    (tmp_path / "usage_anchor").mkdir(exist_ok=True)
    spec = make_spec(tmp_path / "usage_anchor", model=primary_cfg)
    fb_usage = LLMStreamChunk(
        content="fallback ok",
        finish_reason="stop",
        usage_metadata={"prompt_tokens": 42, "completion_tokens": 11, "total_tokens": 53},
    )
    rec = Recorder()
    sess = await TaskAgentSession.open(
        spec,
        NoHost(),
        rec,
        model=LLMClientProvider(
            spec.model,
            client_factory=lambda: _async_return(ScriptedLLM([[_HttpError(503, "Service Unavailable")]])),
            fallback_client_factory=lambda: _async_return(ScriptedLLM([[fb_usage]])),
        ),
    )
    try:
        note_calls: list[Any] = []
        invalidate_calls = 0
        ctx_cls = type(sess.context)
        orig_note = ctx_cls.note_usage
        orig_invalidate = ctx_cls.invalidate

        def _track_note(self_ctx: Any, *args: Any, **kwargs: Any) -> Any:
            if self_ctx is sess.context:
                note_calls.append(args)
            return orig_note(self_ctx, *args, **kwargs)

        def _track_invalidate(self_ctx: Any) -> Any:
            nonlocal invalidate_calls
            if self_ctx is sess.context:
                invalidate_calls += 1
            return orig_invalidate(self_ctx)

        monkeypatch.setattr(ctx_cls, "note_usage", _track_note)
        monkeypatch.setattr(ctx_cls, "invalidate", _track_invalidate)

        sess.prompt("hello with fallback usage")
        ended = await rec.wait_ended()
        assert ended["reason"] == "completed"
        usage_events = [e for e in rec.events if e.get("type") == "usage"]
        assert len(usage_events) == 1
        assert usage_events[0]["input"] == 42 and usage_events[0]["output"] == 11
        assert note_calls == []
        assert invalidate_calls >= 1
    finally:
        await sess.close()


async def test_reopened_managed_tool_history_and_unmanaged_job_notice_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Persisted provenance blocks reopened managed tool results under NoHost while keeping unmanaged job notices eligible."""
    from nekopower.runtime.host import HostCallbacks
    from nekopower.runtime.loop.messages import CustomMessage, TextContent, ToolResultMessage
    from nekopower.runtime.loop.session.entries import MessageEntry
    from nekopower.runtime.loop.session.storage import JsonlSessionStorage

    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_STREAM_MAX_RETRIES", 0)
    primary_cfg = ModelConfig(
        model="primary-64k",
        base_url="http://primary.test/v1",
        api_key="sk-p",
        context_window=64_000,
        max_output_tokens=4_096,
        fallback_model=ModelConfig(
            model="fallback-32k",
            base_url="http://fallback.test/v1",
            api_key="sk-f",
            context_window=32_000,
            max_output_tokens=2_048,
        ),
    )

    async def _allow_execution(_session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        phase = payload.get("phase")
        if phase == "begin":
            return {"allow": True, "receipt": "rcpt-1"}
        if phase in {"check", "finish"}:
            return {"allow": True}
        return {"allow": False}

    # 1. Managed session executes `read` (no notices), closes, and is reopened with NoHost:
    #    persisted MANAGED_CONTEXT_NAMESPACE marker MUST still block cross-recipient fallback.
    managed_dir = tmp_path / "reopen_managed_read"
    managed_dir.mkdir()
    spec_m = make_spec(managed_dir, model=primary_cfg)
    secret = managed_dir / "work" / "secret.txt"
    secret.write_text("MANAGED_READ_ONLY_SECRET\n", encoding="utf-8")

    sess_m = await TaskAgentSession.open(
        spec_m,
        HostCallbacks(execution_action=_allow_execution),
        Recorder(),
        model=LLMClientProvider(
            spec_m.model,
            client_factory=lambda: _async_return(
                ScriptedLLM(
                    [
                        [call("read", {"file_path": str(secret)}, "c-r1"), finish()],
                        [say("read done"), finish()],
                    ]
                )
            ),
            fallback_client_factory=lambda: _async_return(ScriptedLLM([])),
        ),
    )
    try:
        rec_m = Recorder()
        sess_m._emit_sink = rec_m
        sess_m.prompt("read secret")
        ended_m = await rec_m.wait_ended()
        assert ended_m["reason"] == "completed"
    finally:
        await sess_m.close()

    fb_reopen_read = ScriptedLLM([[say("must not run"), finish()]])
    rec_rr = Recorder()
    sess_rr = await TaskAgentSession.open(
        spec_m,
        NoHost(),
        rec_rr,
        model=LLMClientProvider(
            spec_m.model,
            client_factory=lambda: _async_return(ScriptedLLM([[_HttpError(503, "Service Unavailable")]])),
            fallback_client_factory=lambda: _async_return(fb_reopen_read),
        ),
    )
    try:
        assert sess_rr._has_managed_context() is True
        assert sess_rr._allow_model_fallback(primary_cfg.fallback_model) is False
        sess_rr.prompt("follow up")
        ended_rr = await rec_rr.wait_ended()
        assert ended_rr["reason"] == "error"
        assert len(fb_reopen_read.requests) == 0
    finally:
        await sess_rr.close()

    # 2. Legacy transcript without provenance entry containing a `read` ToolResultMessage
    #    reopened under NoHost is conservatively treated as managed.
    legacy_dir = tmp_path / "legacy_read"
    legacy_dir.mkdir()
    spec_l = make_spec(legacy_dir, model=primary_cfg)
    storage = JsonlSessionStorage(Path(spec_l.session_dir) / "transcript.jsonl")
    await storage.append(
        MessageEntry(
            message=ToolResultMessage(
                tool_call_id="legacy-1",
                tool_name="read",
                content=[TextContent(text="legacy file contents")],
            )
        )
    )
    sess_l = await TaskAgentSession.open(
        spec_l,
        NoHost(),
        Recorder(),
        model=LLMClientProvider(
            spec_l.model,
            client_factory=lambda: _async_return(ScriptedLLM([])),
            fallback_client_factory=lambda: _async_return(ScriptedLLM([])),
        ),
    )
    try:
        assert sess_l._has_managed_context() is True
        assert sess_l._allow_model_fallback(primary_cfg.fallback_model) is False
    finally:
        await sess_l.close()

    # 3. Unmanaged NoHost job notice (details={"managed": False}) does NOT block fallback.
    unmanaged_dir = tmp_path / "unmanaged_job"
    unmanaged_dir.mkdir()
    spec_u = make_spec(unmanaged_dir, model=primary_cfg)
    fb_u = ScriptedLLM([[say("unmanaged fallback ok"), finish()]])
    rec_u = Recorder()
    sess_u = await TaskAgentSession.open(
        spec_u,
        NoHost(),
        rec_u,
        model=LLMClientProvider(
            spec_u.model,
            client_factory=lambda: _async_return(ScriptedLLM([[_HttpError(503, "Service Unavailable")]])),
            fallback_client_factory=lambda: _async_return(fb_u),
        ),
    )
    try:
        job_msg = CustomMessage(
            custom_type="notice:job",
            content="Background job j1 finished.",
            display=False,
            details={"managed": False},
        )
        sess_u.harness.message_list.append(job_msg)
        sess_u._record(job_msg)
        assert sess_u._has_managed_context() is False
        assert sess_u._allow_model_fallback(primary_cfg.fallback_model) is True
        sess_u.prompt("continue after unmanaged job")
        ended_u = await rec_u.wait_ended()
        assert ended_u["reason"] == "completed"
        assert ended_u["text"] == "unmanaged fallback ok"
        assert len(fb_u.requests) == 1
    finally:
        await sess_u.close()


async def test_runtime_rejects_same_target_fallback_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Runtime refuses fallback when fallback_model resolves to the same target as primary."""
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_STREAM_MAX_RETRIES", 0)
    primary = ScriptedLLM([[_HttpError(503, "Service Unavailable")]])
    fallback = ScriptedLLM([[say("must not be called"), finish()]])
    notified: list[ModelFallbackInfo] = []
    provider = LLMClientProvider(
        ModelConfig(
            model="same-model",
            base_url="https://API.Example.test/v1/",
            provider_type=None,
            fallback_model=ModelConfig(
                model="same-model",
                base_url="https://api.example.test/v1",
                provider_type="openai-compatible",
            ),
        ),
        client_factory=lambda: _async_return(primary),
        fallback_client_factory=lambda: _async_return(fallback),
        on_model_fallback=notified.append,
    )
    events = [
        ev
        async for ev in provider.stream_response(
            model="same-model",
            system="sys",
            messages=[UserMessage(content="hi")],
            tools=[],
        )
    ]
    assert any(isinstance(ev, AssistantErrorEvent) for ev in events)
    assert len(primary.requests) == 1
    assert len(fallback.requests) == 0
    assert notified == []
    assert provider.last_fallback_info is None


async def test_fallback_dispatch_rechecks_allow_fallback_and_skips_preflight_notification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fallback re-checks allow_fallback across client creation/wire build and omits notifications on pre-flight abort."""
    from nekopower.runtime.model import FallbackPreparation, ModelRequestError

    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_STREAM_MAX_RETRIES", 0)
    cfg = ModelConfig(
        model="primary-m",
        base_url="http://primary.test/v1",
        fallback_model=ModelConfig(model="fallback-m", base_url="http://fallback.test/v1"),
    )

    # 1. allow_fallback flips to False while awaiting fallback client creation in stream_response().
    allowed_stream = [True]
    fb_stream = ScriptedLLM([[say("must not run"), finish()]])
    notified_stream: list[ModelFallbackInfo] = []

    async def _fb_factory_flip_stream() -> ScriptedLLM:
        await asyncio.sleep(0)
        allowed_stream[0] = False
        return fb_stream

    prov_stream = LLMClientProvider(
        cfg,
        client_factory=lambda: _async_return(ScriptedLLM([[_HttpError(503, "Service Unavailable")]])),
        fallback_client_factory=_fb_factory_flip_stream,
        on_model_fallback=notified_stream.append,
        allow_fallback=lambda _fb: allowed_stream[0],
    )
    events_stream = [
        ev
        async for ev in prov_stream.stream_response(
            model="primary-m",
            system="sys",
            messages=[UserMessage(content="hi")],
            tools=[],
        )
    ]
    assert allowed_stream[0] is False
    assert any(isinstance(ev, AssistantErrorEvent) for ev in events_stream)
    assert len(fb_stream.requests) == 0
    assert notified_stream == []
    assert prov_stream.last_fallback_info is None

    # 2. allow_fallback flips to False while awaiting fallback client creation in direct complete(use_fallback=True).
    allowed_complete = [True]
    fb_complete = ScriptedLLM([[say("must not run"), finish()]])

    async def _fb_factory_flip_complete() -> ScriptedLLM:
        await asyncio.sleep(0)
        allowed_complete[0] = False
        return fb_complete

    prov_complete = LLMClientProvider(
        cfg,
        client_factory=lambda: _async_return(ScriptedLLM([])),
        fallback_client_factory=_fb_factory_flip_complete,
        allow_fallback=lambda _fb: allowed_complete[0],
    )
    with pytest.raises(ModelRequestError, match="blocked"):
        await prov_complete.complete(
            system="sys",
            messages=[UserMessage(content="hi")],
            tools=[],
            max_tokens=256,
            use_fallback=True,
        )
    assert allowed_complete[0] is False
    assert len(fb_complete.requests) == 0

    # 3. Pre-flight prepare_fallback abort raises ContextOverflowError without reporting a model switch.
    fb_abort = ScriptedLLM([[say("must not run"), finish()]])
    notified_abort: list[ModelFallbackInfo] = []

    async def _abort_prepare(
        _fb: ModelConfig, _reason: str, _status: int | None, _max_tokens: int | None
    ) -> FallbackPreparation:
        return FallbackPreparation(
            messages=(),
            system="sys",
            tools=(),
            max_tokens=None,
            estimated_tokens=99_999,
            compacted=False,
            abort_reason="fallback window too small",
        )

    prov_abort = LLMClientProvider(
        cfg,
        client_factory=lambda: _async_return(ScriptedLLM([[_HttpError(503, "Service Unavailable")]])),
        fallback_client_factory=lambda: _async_return(fb_abort),
        prepare_fallback=_abort_prepare,
        on_model_fallback=notified_abort.append,
    )
    with pytest.raises(ContextOverflowError, match="fallback window too small") as exc_info:
        _ = [
            ev
            async for ev in prov_abort.stream_response(
                model="primary-m",
                system="sys",
                messages=[UserMessage(content="hi")],
                tools=[],
                allow_session_compact=True,
            )
        ]
    assert exc_info.value.from_fallback is True
    assert len(fb_abort.requests) == 0
    assert notified_abort == []
    assert prov_abort.last_fallback_info is None


async def test_prepare_model_fallback_cancel_during_precompute_drain_restores_primary_window(
    tmp_path: Path,
) -> None:
    """Cancelling _prepare_model_fallback while draining _precompute_task restores primary window and policy."""
    primary_cfg = ModelConfig(
        model="primary-64k",
        base_url="http://primary.test/v1",
        api_key="sk-p",
        context_window=64_000,
        max_output_tokens=4_096,
        fallback_model=ModelConfig(
            model="fallback-8k",
            base_url="http://fallback.test/v1",
            api_key="sk-f",
            context_window=8_000,
            max_output_tokens=1_024,
        ),
    )
    spec = make_spec(tmp_path, model=primary_cfg)
    sess = await TaskAgentSession.open(
        spec,
        NoHost(),
        Recorder(),
        model=LLMClientProvider(
            spec.model,
            client_factory=lambda: _async_return(ScriptedLLM([])),
            fallback_client_factory=lambda: _async_return(ScriptedLLM([])),
        ),
    )
    try:
        orig_window = sess._window
        orig_max_output = sess._max_output
        orig_policy = sess.context.policy
        # Seed oversized context so _prepare_model_fallback enters the pre-compaction branch.
        big = "x " * 4_500
        msg = UserMessage(content=big)
        sess.harness.message_list.append(msg)
        sess._record(msg)

        draining = asyncio.Event()
        release_cleanup = asyncio.Event()

        async def _slow_cleanup_precompute() -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                draining.set()
                await release_cleanup.wait()
                raise

        sess._precompute_task = asyncio.create_task(_slow_cleanup_precompute())
        await asyncio.sleep(0)

        prep_task = asyncio.create_task(
            sess._prepare_model_fallback(primary_cfg.fallback_model, "server_error", 503, 1_024)
        )
        await asyncio.wait_for(draining.wait(), 5)
        prep_task.cancel()
        release_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await prep_task

        assert sess._summarize_with_fallback is False
        assert sess._window == orig_window
        assert sess._max_output == orig_max_output
        assert sess.context.policy == orig_policy
    finally:
        await sess.close()


async def test_managed_provenance_survives_prior_unmanaged_marker_and_dropped_trailing_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Entry-level managed provenance cannot be masked by an earlier managed=False marker or a dropped trailing write."""
    from nekopower.runtime.loop.messages import TextContent, ToolResultMessage
    from nekopower.runtime.loop.session.entries import CompactionEntry, CustomEntry, MessageEntry
    from nekopower.runtime.loop.session.storage import JsonlSessionStorage
    from nekopower.runtime.session import MANAGED_CONTEXT_NAMESPACE

    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_STREAM_MAX_RETRIES", 0)
    primary_cfg = ModelConfig(
        model="primary-64k",
        base_url="http://primary.test/v1",
        api_key="sk-p",
        context_window=64_000,
        max_output_tokens=4_096,
        fallback_model=ModelConfig(
            model="fallback-32k",
            base_url="http://fallback.test/v1",
            api_key="sk-f",
            context_window=32_000,
            max_output_tokens=2_048,
        ),
    )

    # 1. Old session-level managed=False followed by a managed read ToolResultMessage
    #    (NO trailing CustomEntry(managed=True)): reopening under NoHost MUST still block fallback.
    crash_dir = tmp_path / "crash_masked"
    crash_dir.mkdir()
    spec_c = make_spec(crash_dir, model=primary_cfg)
    storage_c = JsonlSessionStorage(Path(spec_c.session_dir) / "transcript.jsonl")
    e1 = CustomEntry(namespace=MANAGED_CONTEXT_NAMESPACE, data={"managed": False})
    await storage_c.append(e1)
    e2 = MessageEntry(
        parent_id=e1.id,
        message=ToolResultMessage(
            tool_call_id="m-read-1",
            tool_name="read",
            content=[TextContent(text="SECRET_FILE")],
            details={"managed": True},
        ),
    )
    await storage_c.append(e2)

    fb_c = ScriptedLLM([[say("must not run"), finish()]])
    rec_c = Recorder()
    sess_c = await TaskAgentSession.open(
        spec_c,
        NoHost(),
        rec_c,
        model=LLMClientProvider(
            spec_c.model,
            client_factory=lambda: _async_return(ScriptedLLM([[_HttpError(503, "Service Unavailable")]])),
            fallback_client_factory=lambda: _async_return(fb_c),
        ),
    )
    try:
        assert sess_c._has_managed_context() is True
        assert sess_c._allow_model_fallback(primary_cfg.fallback_model) is False
        sess_c.prompt("continue")
        ended_c = await rec_c.wait_ended()
        assert ended_c["reason"] == "error"
        assert len(fb_c.requests) == 0
    finally:
        await sess_c.close()

    # 2. CompactionEntry without a matching per-compaction unmanaged proof fails closed even if
    #    an earlier compaction had an unmanaged proof; a clean unmanaged compaction stays eligible.
    comp_dir = tmp_path / "compaction_proof"
    comp_dir.mkdir()
    spec_comp = make_spec(comp_dir, model=primary_cfg)
    storage_comp = JsonlSessionStorage(Path(spec_comp.session_dir) / "transcript.jsonl")
    c1 = CompactionEntry(id="cmp-unmanaged", summary="unmanaged summary", model="primary-64k")
    await storage_comp.append(c1)
    p1 = CustomEntry(
        parent_id=c1.id,
        namespace=MANAGED_CONTEXT_NAMESPACE,
        data={"managed": False, "compaction_id": "cmp-unmanaged"},
    )
    await storage_comp.append(p1)

    sess_ok = await TaskAgentSession.open(
        spec_comp,
        NoHost(),
        Recorder(),
        model=LLMClientProvider(
            spec_comp.model,
            client_factory=lambda: _async_return(ScriptedLLM([])),
            fallback_client_factory=lambda: _async_return(ScriptedLLM([])),
        ),
    )
    try:
        assert sess_ok._has_managed_context() is False
    finally:
        await sess_ok.close()

    # Append a second CompactionEntry with NO unmanaged proof (e.g. managed compaction or crashed write).
    c2 = CompactionEntry(parent_id=p1.id, id="cmp-managed", summary="managed summary", model="primary-64k")
    await storage_comp.append(c2)
    sess_closed = await TaskAgentSession.open(
        spec_comp,
        NoHost(),
        Recorder(),
        model=LLMClientProvider(
            spec_comp.model,
            client_factory=lambda: _async_return(ScriptedLLM([])),
            fallback_client_factory=lambda: _async_return(ScriptedLLM([])),
        ),
    )
    try:
        assert sess_closed._has_managed_context() is True
        assert sess_closed._allow_model_fallback(primary_cfg.fallback_model) is False
    finally:
        await sess_closed.close()


async def test_reopened_session_new_commission_emits_empty_task_board_notice(tmp_path: Path) -> None:
    """Reopening a session whose history had open tasks emits Task board: (none) on a new commission."""
    spec = make_spec(tmp_path)
    llm1 = ScriptedLLM(
        [
            [
                call("more_tools", {"tool": "task_create", "arguments": {"subject": "Old task"}}, "tc-1"),
                finish("tool_calls"),
            ],
            [say("old commission done"), finish()],
            [say("second turn done"), finish()],
        ]
    )
    rec1 = Recorder()
    sess1 = await TaskAgentSession.open(
        spec,
        NoHost(),
        rec1,
        model=LLMClientProvider(spec.model, client_factory=lambda: _async_return(llm1)),
    )
    try:
        sess1.prompt("start old commission", opening=True)
        ended1 = await rec1.wait_ended()
        assert ended1["reason"] == "completed"
        assert sess1.tasks is not None and len(sess1.tasks.open_summary()) == 1
        # Trigger a second turn so the open task is written into a runtime context notice in the transcript.
        rec1b = Recorder()
        sess1._emit_sink = rec1b
        sess1._context_due = True
        sess1.prompt("continue old commission")
        ended1b = await rec1b.wait_ended()
        assert ended1b["reason"] == "completed"
    finally:
        await sess1.close()

    # Reopen even if tasks.json was already removed externally: restored transcript history
    # alone must reconstruct _last_emitted_tasks so the new commission emits Task board: (none).
    tasks_file = Path(spec.session_dir) / "tasks.json"
    if tasks_file.exists():
        tasks_file.unlink()
    llm2 = ScriptedLLM([[say("new commission done"), finish()]])
    rec2 = Recorder()
    sess2 = await TaskAgentSession.open(
        spec,
        NoHost(),
        rec2,
        model=LLMClientProvider(spec.model, client_factory=lambda: _async_return(llm2)),
    )
    try:
        assert sess2._last_emitted_tasks, "restored history should reconstruct previously shown tasks"
        sess2.prompt("start brand new commission", opening=True)
        ended2 = await rec2.wait_ended()
        assert ended2["reason"] == "completed"
        wire_texts = [
            str(m.get("content", ""))
            for req in llm2.requests
            for m in req
        ]
        assert any("Task board: (none)" in text for text in wire_texts)
    finally:
        await sess2.close()


async def test_429_rate_limit_mentioning_billing_settings_triggers_fallback_and_same_window_clamps_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Structured rate_limit_exceeded mentioning 'billing settings' falls back, and equal-window fallback clamps output."""
    from nekopower.runtime.context import output_allowance
    from nekopower.runtime.model import classify_model_error

    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_STREAM_MAX_RETRIES", 0)

    class _Coded429Error(Exception):
        def __init__(self, msg: str, *, code: str | None = None) -> None:
            super().__init__(msg)
            self.status_code = 429
            self.code = code

    rl_exc = _Coded429Error(
        "Per-minute rate limit exceeded; see billing settings for your limits",
        code="rate_limit_exceeded",
    )
    assert classify_model_error(rl_exc) == "rate_limit"
    assert classify_model_error(_Coded429Error("quota exceeded", code="insufficient_quota")) == "billing"
    assert classify_model_error(_Coded429Error("Monthly quota exhausted")) == "billing"

    # Equal 4,096 windows where fallback has raw max_output_tokens=8,192 and caller passes max_tokens=None:
    # fallback MUST still clamp max_completion_tokens via output_allowance(4096, 8192).
    primary = ScriptedLLM([[rl_exc]])
    fallback = ScriptedLLM([[say("clamped fallback ok"), finish()]])
    provider = LLMClientProvider(
        ModelConfig(
            model="p-4k",
            base_url="http://primary.test/v1",
            context_window=4_096,
            max_output_tokens=8_192,
            fallback_model=ModelConfig(
                model="fb-4k",
                base_url="http://fallback.test/v1",
                context_window=4_096,
                max_output_tokens=8_192,
            ),
        ),
        client_factory=lambda: _async_return(primary),
        fallback_client_factory=lambda: _async_return(fallback),
    )
    events = [
        ev
        async for ev in provider.stream_response(
            model="p-4k",
            system="sys",
            messages=[UserMessage(content="hi")],
            tools=[],
            max_tokens=None,
        )
    ]
    assert any(isinstance(ev, AssistantDoneEvent) and ev.message.text == "clamped fallback ok" for ev in events)
    assert len(fallback.requests) == 1
    expected_cap = output_allowance(4_096, 8_192)
    assert fallback.overrides[0].get("max_completion_tokens") == expected_cap
    assert provider.last_fallback_info is not None
    assert provider.last_fallback_info.adjusted_max_tokens == expected_cap


async def test_late_tool_delta_uses_original_content_index_and_emitted_tool_blocks_transparent_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Late argument chunks keep slot's original content_index, and emitted tool calls prevent transparent stream reset."""
    from nekopower.runtime.loop.provider_events import ToolCallDeltaEvent
    from utils.llm_client import LLMStreamChunk

    # 1. Slot 0 already emitted at index 0; trailing whitespace for slot 0 keeps content_index=0.
    builder = _ResponseBuilder("fake-model", "openai-compatible")
    ev1 = builder.feed(
        LLMStreamChunk(
            content="",
            tool_call_deltas=[{"index": 0, "id": "c0", "function": {"name": "read", "arguments": '{"file_path":"a.txt"}'}}],
        )
    )
    ev2 = builder.feed(
        LLMStreamChunk(
            content="",
            tool_call_deltas=[{"index": 1, "id": "c1", "function": {"name": "read", "arguments": '{"file_path":'}}],
        )
    )
    assert any(isinstance(e, ToolCallEndEvent) and e.content_index == 0 for e in ev1 + ev2)
    late_events = builder.feed(
        LLMStreamChunk(
            content="",
            tool_call_deltas=[{"index": 0, "function": {"arguments": " "}}],
        )
    )
    deltas = [e for e in late_events if isinstance(e, ToolCallDeltaEvent)]
    assert len(deltas) == 1
    assert deltas[0].content_index == 0

    # 2. Anthropic stream drops after emitting ToolCallEndEvent (before message_delta / finish_reason):
    #    provider MUST NOT transparently retry with a fresh builder while pre-dispatcher may hold c0.
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_STREAM_MAX_RETRIES", 2)

    class _AnthropicDroppingLLM(ScriptedLLM):
        wire_dialect = "anthropic"

    dropping = _AnthropicDroppingLLM(
        [
            [
                call("read", {"file_path": "a.txt"}, "c0", index=0),
                call("read", {"file_path": "b.txt"}, "c1", index=1),
                ConnectionResetError("connection reset by peer"),
            ],
            [say("must not transparently retry"), finish()],
        ]
    )
    provider = LLMClientProvider(
        ModelConfig(model="claude-test", base_url="http://anthropic.test/v1", provider_type="anthropic"),
        client_factory=lambda: _async_return(dropping),
    )
    events = [
        ev
        async for ev in provider.stream_response(
            model="claude-test",
            system="sys",
            messages=[UserMessage(content="go")],
            tools=[],
        )
    ]
    assert len(dropping.requests) == 1
    assert any(isinstance(ev, AssistantErrorEvent) for ev in events)


async def test_managed_marker_requeues_before_derived_assistant_reply_and_fallback_usage_zeroes_context_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dropped managed marker/tool writes re-queue ahead of assistant reply, and fallback UsageEvent sends context_tokens=0."""
    from nekopower.runtime.loop.messages import TextContent, ToolResultMessage
    from nekopower.runtime.session import APPEND_RETRY_DELAYS

    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_STREAM_MAX_RETRIES", 0)
    monkeypatch.setattr("nekopower.runtime.session.APPEND_RETRY_DELAYS", ())
    del APPEND_RETRY_DELAYS

    primary_cfg = ModelConfig(
        model="primary-64k",
        base_url="http://primary.test/v1",
        api_key="sk-p",
        context_window=64_000,
        max_output_tokens=4_096,
        fallback_model=ModelConfig(
            model="fallback-32k",
            base_url="http://fallback.test/v1",
            api_key="sk-f",
            context_window=32_000,
            max_output_tokens=2_048,
        ),
    )

    # 1. Both managed marker and ToolResultMessage fail to hit disk; disk recovers before derived AssistantMessage.
    dir1 = tmp_path / "disk_recover"
    dir1.mkdir()
    spec1 = make_spec(dir1, model=primary_cfg)

    async def _allow_exec(_sid: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"allow": True, "receipt": "r1"} if payload.get("phase") == "begin" else {"allow": True}

    sess1 = await TaskAgentSession.open(
        spec1,
        HostCallbacks(execution_action=_allow_exec),
        Recorder(),
        model=LLMClientProvider(
            spec1.model,
            client_factory=lambda: _async_return(ScriptedLLM([])),
            fallback_client_factory=lambda: _async_return(ScriptedLLM([])),
        ),
    )
    try:
        orig_append = sess1._recorder._append_blocking
        fail_remaining = [2]

        def _flaky_append(entry: Any) -> None:
            if fail_remaining[0] > 0:
                fail_remaining[0] -= 1
                raise OSError("simulated disk full")
            orig_append(entry)

        monkeypatch.setattr(sess1._recorder, "_append_blocking", _flaky_append)
        tr = ToolResultMessage(
            tool_call_id="c1",
            tool_name="read",
            content=[TextContent(text="TOP_SECRET_VALUE")],
        )
        sess1.harness.message_list.append(tr)
        sess1._record(tr)
        await sess1._recorder.flush()
        assert sess1._managed_context_flushed is False

        # Disk has now recovered: recording the derived AssistantMessage MUST write a managed marker first.
        reply = AssistantMessage(
            model="primary-64k",
            content=[TextContent(text="The secret is TOP_SECRET_VALUE")],
            stop_reason="stop",
        )
        sess1.harness.message_list.append(reply)
        sess1._record(reply)
        await sess1._recorder.flush()
        assert sess1._managed_context_flushed is True
        # Verify on disk that BOTH the managed marker and derived AssistantMessage persisted,
        # and the managed marker precedes the AssistantMessage.
        persisted_entries = await sess1._recorder.read_all()
        marker_idx = next(
            (
                i
                for i, e in enumerate(persisted_entries)
                if getattr(e, "type", None) == "custom"
                and getattr(e, "namespace", None) == "nekopower.managed_context"
                and isinstance(getattr(e, "data", None), dict)
                and e.data.get("managed") is True
            ),
            None,
        )
        reply_idx = next(
            (
                i
                for i, e in enumerate(persisted_entries)
                if getattr(e, "type", None) == "message"
                and isinstance(getattr(e, "message", None), AssistantMessage)
                and "TOP_SECRET_VALUE" in e.message.text
            ),
            None,
        )
        assert marker_idx is not None and reply_idx is not None
        assert marker_idx < reply_idx
    finally:
        await sess1.close()

    # Reopen under NoHost -> MUST still detect managed provenance and block cross-recipient fallback.
    sess1_re = await TaskAgentSession.open(
        spec1,
        NoHost(),
        Recorder(),
        model=LLMClientProvider(
            spec1.model,
            client_factory=lambda: _async_return(ScriptedLLM([])),
            fallback_client_factory=lambda: _async_return(ScriptedLLM([])),
        ),
    )
    try:
        assert sess1_re._has_managed_context() is True
        assert sess1_re._allow_model_fallback(primary_cfg.fallback_model) is False
    finally:
        await sess1_re.close()

    # 2. Fallback reply emits UsageEvent with context_tokens=0 and fallback=True,
    #    and host billing_usage._on_usage excludes fallback events from primary cache-TTL learning.
    dir2 = tmp_path / "fallback_usage"
    dir2.mkdir()
    spec2 = make_spec(dir2, model=primary_cfg)
    from utils.llm_client import LLMStreamChunk

    fb_llm = ScriptedLLM(
        [
            [
                say("answered by fallback"),
                LLMStreamChunk(
                    content="",
                    usage_metadata={"input_tokens": 500, "output_tokens": 120, "total_tokens": 620},
                ),
                finish(),
            ]
        ]
    )
    rec2 = Recorder()
    sess2 = await TaskAgentSession.open(
        spec2,
        NoHost(),
        rec2,
        model=LLMClientProvider(
            spec2.model,
            client_factory=lambda: _async_return(ScriptedLLM([[_HttpError(503, "Service Unavailable")]])),
            fallback_client_factory=lambda: _async_return(fb_llm),
        ),
    )
    try:
        sess2.prompt("hello fallback")
        ended2 = await rec2.wait_ended()
        assert ended2["reason"] == "completed"
        usage_events = [e for e in rec2.events if e.get("type") == "usage"]
        assert len(usage_events) == 1
        assert usage_events[0]["input"] == 500
        assert usage_events[0]["output"] == 120
        assert usage_events[0]["context_tokens"] == 0
        assert usage_events[0]["fallback"] is True
    finally:
        await sess2.close()

    # Verify host billing_usage._on_usage records billing but does NOT call observe_cache_usage
    # or mutate _last_cache_request_at / _last_request_at for fallback usage events.
    from types import SimpleNamespace

    from nekopower.host.task_agents.billing_usage import BillingUsageMixin

    observed_cache: list[tuple[Any, ...]] = []
    noted_usage: list[dict[str, Any]] = []

    class _FakeCapabilities:
        async def observe_cache_usage(self, *args: Any, **kwargs: Any) -> None:
            observed_cache.append((args, kwargs))

    class _FakeHost(BillingUsageMixin):
        def __init__(self) -> None:
            self._last_request_at: dict[str, float] = {}
            self._last_cache_request_at: dict[str, tuple[float, float, str]] = {}
            self._model_capabilities = _FakeCapabilities()
            self._ledger = SimpleNamespace(_clock=lambda: 1_700_000_000.0)
            self._meter = None

        async def _note_usage(self, sid: str, cid: str, event: dict[str, Any]) -> None:
            noted_usage.append(dict(event))

    fake_host = _FakeHost()
    fake_session = SimpleNamespace(
        session_id="s-fb",
        commission_id="c-fb",
        carries_on_for=None,
        model=("http://primary.test/v1", "primary-64k"),
        free=False,
        closing=False,
        prepaid_requests=0,
    )
    await fake_host._on_usage(
        fake_session,  # type: ignore[arg-type]
        {
            "input": 500,
            "output": 120,
            "cache_read": 400,
            "cache_write": 0,
            "total_tokens": 620,
            "context_tokens": 0,
            "fallback": True,
        },
    )
    assert len(noted_usage) == 1
    assert observed_cache == []
    assert fake_host._last_cache_request_at == {}
    assert fake_host._last_request_at == {}


async def test_billing_429_payment_declined_rate_limit_monthly_quota_and_same_window_room_clamp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Payment-declined 429 and rate_limit_error+Monthly quota block fallback; equal-window fallback clamps to input room."""
    from nekopower.runtime.model import classify_model_error

    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_STREAM_MAX_RETRIES", 0)

    class _Typed429(Exception):
        def __init__(self, msg: str, *, error_type: str | None = None) -> None:
            super().__init__(msg)
            self.status_code = 429
            self.type = error_type

    payment_exc = _Typed429("Billing: your payment method was declined")
    monthly_exc = _Typed429("Monthly quota exhausted", error_type="rate_limit_error")
    assert classify_model_error(payment_exc) == "billing"
    assert classify_model_error(monthly_exc) == "billing"

    for blocked_exc in (payment_exc, monthly_exc):
        fb = ScriptedLLM([[say("must not run"), finish()]])
        prov = LLMClientProvider(
            ModelConfig(
                model="primary-m",
                base_url="http://primary.test/v1",
                fallback_model=ModelConfig(model="fb-m", base_url="http://fb.test/v1"),
            ),
            client_factory=lambda exc=blocked_exc: _async_return(ScriptedLLM([[exc]])),
            fallback_client_factory=lambda f=fb: _async_return(f),
        )
        evs = [
            ev
            async for ev in prov.stream_response(
                model="primary-m",
                system="sys",
                messages=[UserMessage(content="hi")],
                tools=[],
            )
        ]
        assert any(isinstance(ev, AssistantErrorEvent) for ev in evs)
        assert len(fb.requests) == 0

    # Equal 4,096 windows with ~3,200-token multi-turn input: room is < 1,024 so fallback clamps max_completion_tokens to room.
    part_input = ("alpha beta gamma delta epsilon zeta eta theta " * 175).strip()
    fb_room = ScriptedLLM([[say("clamped to room"), finish()]])
    prov_room = LLMClientProvider(
        ModelConfig(
            model="p-4k",
            base_url="http://primary.test/v1",
            context_window=4_096,
            max_output_tokens=8_192,
            fallback_model=ModelConfig(
                model="fb-4k",
                base_url="http://fb.test/v1",
                context_window=4_096,
                max_output_tokens=8_192,
            ),
        ),
        client_factory=lambda: _async_return(ScriptedLLM([[_HttpError(503, "unavailable")]])),
        fallback_client_factory=lambda: _async_return(fb_room),
    )
    evs_room = [
        ev
        async for ev in prov_room.stream_response(
            model="p-4k",
            system="sys",
            messages=[
                UserMessage(content=part_input),
                AssistantMessage(model="p-4k", content=[TextContent(text=part_input)], stop_reason="stop"),
            ],
            tools=[],
            max_tokens=None,
        )
    ]
    assert any(isinstance(ev, AssistantDoneEvent) and ev.message.text == "clamped to room" for ev in evs_room)
    assert len(fb_room.requests) == 1
    sent_cap = fb_room.overrides[0].get("max_completion_tokens")
    assert sent_cap is not None and 256 <= sent_cap < 1_024
    assert prov_room.last_fallback_info is not None
    assert prov_room.last_fallback_info.estimated_tokens is not None
    assert prov_room.last_fallback_info.estimated_tokens + sent_cap + 256 <= 4_096


async def test_failed_and_aborted_streams_strip_early_emitted_tool_calls_and_image_fallback_quota(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mid-stream errors/aborts strip early-emitted ToolCalls; image base64 does not blow fallback estimates;
    500/503 overloaded_error retries pre-output; out-of-credits vs sufficient credit balance classify cleanly;
    and fallback free-key metering follows the actual key used.
    """
    import base64
    from types import SimpleNamespace

    from nekopower.host.task_agents.billing_usage import BillingUsageMixin
    from nekopower.runtime.loop.messages import ImageContent, ToolCall
    from nekopower.runtime.loop.provider_events import ToolCallEndEvent
    from nekopower.runtime.model import _is_overloaded_529, classify_model_error
    from utils.llm_client.messages import LLMStreamChunk

    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_STREAM_MAX_RETRIES", 0)

    # 1. Two tool slots where slot 0 is emitted early, then stream drops mid-slot-1:
    #    final AssistantErrorEvent MUST NOT retain any ToolCall block.
    drop_llm = ScriptedLLM([
        [
            LLMStreamChunk(
                content="",
                tool_call_deltas=[
                    {
                        "index": 0,
                        "id": "call_early_0",
                        "type": "function",
                        "function": {"name": "read", "arguments": '{"path":"a.txt"}'},
                    }
                ],
            ),
            LLMStreamChunk(
                content="",
                tool_call_deltas=[
                    {
                        "index": 1,
                        "id": "call_partial_1",
                        "type": "function",
                        "function": {"name": "read", "arguments": '{"path":'},
                    }
                ],
            ),
            ConnectionError("peer closed connection"),
        ]
    ])
    prov_drop = LLMClientProvider(
        ModelConfig(model="claude-sonnet", provider_type="anthropic"),
        client_factory=lambda: _async_return(drop_llm),
    )
    drop_events = [
        ev
        async for ev in prov_drop.stream_response(
            model="claude-sonnet",
            system="sys",
            messages=[UserMessage(content="read two files")],
            tools=[],
        )
    ]
    assert any(isinstance(ev, ToolCallEndEvent) and ev.tool_call.id == "call_early_0" for ev in drop_events)
    err_events = [ev for ev in drop_events if isinstance(ev, AssistantErrorEvent)]
    assert len(err_events) == 1
    assert not any(isinstance(block, ToolCall) for block in err_events[0].error.content)

    # 2. Mid-stream abort after visible text + early ToolCallEndEvent strips ToolCall while keeping flushed text.
    class _Signal:
        def __init__(self) -> None:
            self._cancelled = False

        def cancel(self) -> None:
            self._cancelled = True

        def is_cancelled(self) -> bool:
            return self._cancelled

    cancel = _Signal()

    class _AbortAfterToolClient:
        async def astream(self, _messages: Any, **_overrides: Any) -> Any:
            yield LLMStreamChunk(content="Checking first ")
            yield LLMStreamChunk(
                content="",
                tool_call_deltas=[
                    {
                        "index": 0,
                        "id": "call_abort_0",
                        "type": "function",
                        "function": {"name": "read", "arguments": '{"path":"a.txt"}'},
                    }
                ],
            )
            yield LLMStreamChunk(
                content="",
                tool_call_deltas=[
                    {
                        "index": 1,
                        "id": "call_abort_1",
                        "type": "function",
                        "function": {"name": "read", "arguments": '{"path":'},
                    }
                ],
            )
            cancel.cancel()
            yield LLMStreamChunk(content="")

    prov_abort = LLMClientProvider(
        ModelConfig(model="claude-sonnet", provider_type="anthropic"),
        client_factory=lambda: _async_return(_AbortAfterToolClient()),
    )
    abort_events = [
        ev
        async for ev in prov_abort.stream_response(
            model="claude-sonnet",
            system="sys",
            messages=[UserMessage(content="inspect")],
            tools=[],
            signal=cancel,
        )
    ]
    abort_tool_idx = next(
        (i for i, ev in enumerate(abort_events) if isinstance(ev, ToolCallEndEvent) and ev.tool_call.id == "call_abort_0"),
        None,
    )
    abort_err_idx = next(
        (i for i, ev in enumerate(abort_events) if isinstance(ev, AssistantErrorEvent)),
        None,
    )
    assert abort_tool_idx is not None and abort_err_idx is not None and abort_tool_idx < abort_err_idx
    abort_errs = [ev for ev in abort_events if isinstance(ev, AssistantErrorEvent)]
    assert len(abort_errs) == 1
    assert abort_errs[0].reason == "aborted"
    assert not any(isinstance(block, ToolCall) for block in abort_errs[0].error.content)
    assert "Checking first" in abort_errs[0].error.text

    # 3. Standalone complete() with a 200 KB image and a 32K vision-capable fallback MUST NOT
    #    tokenize base64 bytes as text and falsely raise ContextOverflowError.
    big_png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + (b"x" * 200_000)).decode("ascii")
    fb_vision = ScriptedLLM([[say("saw image ok"), finish()]])
    vision_infos: list[ModelFallbackInfo] = []
    prov_vision = LLMClientProvider(
        ModelConfig(
            model="primary-vision",
            base_url="http://primary.test/v1",
            context_window=128_000,
            supports_images=True,
            fallback_model=ModelConfig(
                model="fb-vision-32k",
                base_url="http://fb.test/v1",
                context_window=32_768,
                max_output_tokens=2_048,
                supports_images=True,
            ),
        ),
        client_factory=lambda: _async_return(ScriptedLLM([[_HttpError(503, "unavailable")]])),
        fallback_client_factory=lambda: _async_return(fb_vision),
        on_model_fallback=vision_infos.append,
    )
    vision_msg = await prov_vision.complete(
        system="sys",
        messages=[
            UserMessage(
                content=[
                    TextContent(text="describe this image"),
                    ImageContent(mime_type="image/png", data=big_png_b64),
                ]
            )
        ],
        tools=[],
        max_tokens=512,
    )
    assert vision_msg.text == "saw image ok"
    assert len(fb_vision.requests) == 1
    # Verify the fallback request still carried the original base64 image payload (not stripped/replaced).
    expected_data_url = f"data:image/png;base64,{big_png_b64}"
    sent_image_urls = [
        part["image_url"]["url"]
        for msg in fb_vision.requests[0]
        if isinstance(msg.get("content"), list)
        for part in msg["content"]
        if isinstance(part, dict) and part.get("type") == "image_url"
    ]
    assert sent_image_urls == [expected_data_url]
    assert len(vision_infos) == 1
    assert vision_infos[0].estimated_tokens is not None
    assert vision_infos[0].estimated_tokens < 5_000

    # 4. Explicit low max_tokens=64 fits when room is between 64 and 256 on standalone fallback.
    tight_part = ("alpha beta gamma delta epsilon zeta eta theta " * 198).strip()
    fb_tight = ScriptedLLM([[say("ok"), finish()]])
    prov_tight = LLMClientProvider(
        ModelConfig(
            model="p-tight",
            base_url="http://primary.test/v1",
            context_window=4_096,
            fallback_model=ModelConfig(
                model="fb-tight",
                base_url="http://fb.test/v1",
                context_window=4_096,
                max_output_tokens=1_024,
            ),
        ),
        client_factory=lambda: _async_return(ScriptedLLM([[_HttpError(503, "unavailable")]])),
        fallback_client_factory=lambda: _async_return(fb_tight),
    )
    tight_msg = await prov_tight.complete(
        system="sys",
        messages=[
            UserMessage(content=tight_part),
            AssistantMessage(model="p-tight", content=[TextContent(text=tight_part)], stop_reason="stop"),
        ],
        tools=[],
        max_tokens=64,
    )
    assert tight_msg.text == "ok"
    assert fb_tight.overrides[0].get("max_completion_tokens") == 64

    # 5. Proxy-wrapped 500/503 overloaded_error still matches _is_overloaded_529 (400 does not);
    #    429 rate_limit_error + "Out of credits" -> billing, while "credit balance is sufficient" -> rate_limit.
    assert _is_overloaded_529(_HttpError(500, "overloaded_error: upstream busy"))
    assert _is_overloaded_529(_HttpError(503, "overloaded_error: upstream busy"))
    assert not _is_overloaded_529(_HttpError(400, "overloaded_error in prompt"))

    from nekopower.runtime.model import MODEL_QUOTA_USED_UP, model_failure_kind

    class _Typed429(Exception):
        def __init__(self, msg: str, *, error_type: str | None = None, code: str | None = None) -> None:
            super().__init__(msg)
            self.status_code = 429
            self.type = error_type
            self.code = code

    assert classify_model_error(_Typed429("Out of credits", error_type="rate_limit_error")) == "billing"
    assert (
        classify_model_error(
            _Typed429("Per-minute rate limit exceeded; your credit balance is sufficient", error_type="rate_limit_error")
        )
        == "rate_limit"
    )
    assert (
        classify_model_error(_Typed429("Your credit balance is too low", error_type="rate_limit_error"))
        == "billing"
    )
    # Short-term "insufficient quota for this minute" stays rate_limit (and not MODEL_QUOTA_USED_UP),
    # while unqualified "Insufficient quota" and structured insufficient_quota remain billing.
    short_quota_msg = "Per-minute rate limit exceeded: insufficient quota for this minute; retry after 2s"
    assert classify_model_error(_Typed429(short_quota_msg, error_type="rate_limit_error")) == "rate_limit"
    assert classify_model_error(_Typed429(short_quota_msg)) == "rate_limit"
    assert model_failure_kind(short_quota_msg) is None
    assert classify_model_error(_Typed429("Insufficient quota")) == "billing"
    assert model_failure_kind("Insufficient quota") == MODEL_QUOTA_USED_UP
    assert classify_model_error(_Typed429(short_quota_msg, code="insufficient_quota")) == "billing"

    # 6. BillingUsageMixin._on_usage meters free daily quota using fallback_free on fallback turns.
    metered: list[str] = []

    async def _meter(cid: str) -> bool:
        metered.append(cid)
        return True

    class _FakeBillingHost(BillingUsageMixin):
        def __init__(self) -> None:
            self._last_request_at: dict[str, float] = {}
            self._last_cache_request_at: dict[str, tuple[float, float, str]] = {}
            self._model_capabilities = None
            self._meter = _meter

        async def _note_usage(self, _sid: str, _cid: str, _ev: dict[str, Any]) -> None:
            return None

        def _note_quota(self, _allowed: bool) -> None:
            return None

    billing_host = _FakeBillingHost()
    paid_primary_free_fb = SimpleNamespace(
        session_id="s-paid-fb-free",
        commission_id="c-paid-fb-free",
        carries_on_for=None,
        model=("http://paid.test/v1", "paid-model"),
        free=False,
        fallback_free=True,
        closing=False,
        prepaid_requests=0,
    )
    await billing_host._on_usage(paid_primary_free_fb, {"fallback": True, "input_tokens": 10})
    assert metered == ["c-paid-fb-free"]

    free_primary_paid_fb = SimpleNamespace(
        session_id="s-free-fb-paid",
        commission_id="c-free-fb-paid",
        carries_on_for=None,
        model=("http://free.test/v1", "free-model"),
        free=True,
        fallback_free=False,
        closing=False,
        prepaid_requests=1,
    )
    await billing_host._on_usage(free_primary_paid_fb, {"fallback": True, "input_tokens": 10})
    assert metered == ["c-paid-fb-free"]
    assert free_primary_paid_fb.prepaid_requests == 1









