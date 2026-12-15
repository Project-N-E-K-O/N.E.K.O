from unittest.mock import AsyncMock

import pytest

from config.prompts.character_dialogue import build_character_dialogue_prompt
from config.prompts.prompts_messenger import EXTERNAL_GROUP_SYSTEM_GUIDANCE
from nekopower.host.memory_bridge import MemorySubjectSpec, SCOPE_SCOPED
from nekopower.host.templates import builtin_templates
from nekopower.runtime.protocol import ModelConfig
from nekopower.runtime.prompt import build_system_prompt
from tests.unit.nekopower.host_fakes import make_host

pytestmark = pytest.mark.unit


def wire_runtime(host, monkeypatch):
    specs = []
    class Runtime:
        async def start(self, spec):
            specs.append(spec)
            host.task_agents._dialogue_listeners[spec.session_id]({"type": "started"})

        async def prompt(self, session_id, text, **kwargs):
            host.task_agents._dialogue_listeners[session_id]({
                "type": "ended", "text": "CHARACTER REPLY", "stop_reason": "stop",
            })

        async def close(self, session_id):
            pass

        async def abort(self, session_id):
            pass

    monkeypatch.setattr(host.task_agents, "resolve_dialogue_model", AsyncMock(return_value=(
        ModelConfig(model="test", base_url="https://example.invalid/v1", api_key="test"), False, {},
    )))
    monkeypatch.setattr(host.task_agents, "check_dialogue_quota", AsyncMock(return_value=(True, "")))
    monkeypatch.setattr(host.task_agents, "dialogue_runtime", lambda: Runtime())
    return specs


def external_turn(platform="qq_official", kind="group", key="room"):
    return dict(lanlan_name="Neko", prompt_text="hello", channel_kind=f"ext_{platform}_{kind}",
                session_key=key, memory_scope=SCOPE_SCOPED,
                subjects=[MemorySubjectSpec("group", f"{platform}:{key}")],
                system_context=EXTERNAL_GROUP_SYSTEM_GUIDANCE, language="zh-TW", timeout_seconds=10)


async def test_all_external_platforms_use_character_not_messenger_and_refresh_each_turn(tmp_path, monkeypatch):
    persona = AsyncMock(side_effect=[
        build_character_dialogue_prompt("Neko", "PERSONA A", language="zh-TW"),
        build_character_dialogue_prompt("Neko", "PERSONA B", language="zh-TW"),
        build_character_dialogue_prompt("Neko", "PERSONA B", language="zh-TW"),
    ])
    host = make_host(tmp_path, character_persona_provider=persona)
    specs = wire_runtime(host, monkeypatch)
    try:
        first = await host.channels.run_dialogue_turn(**external_turn())
        second = await host.channels.run_dialogue_turn(**external_turn())
        other = await host.channels.run_dialogue_turn(**external_turn("test_platform"))
        assert first.ok and second.ok and other.ok
        assert first.session_id == second.session_id != other.session_id
        assert "PERSONA A" in specs[0].instructions
        assert "PERSONA B" in specs[1].instructions and "PERSONA A" not in specs[1].instructions
        assert specs[0].head_of != specs[1].head_of
        assert all(spec.head_of.startswith("neko-character:") for spec in specs)
        persona.assert_awaited_with("Neko", "zh-TW")
        for spec in specs:
            assert builtin_templates()["messenger"].body not in spec.instructions
            assert EXTERNAL_GROUP_SYSTEM_GUIDANCE in spec.instructions
            assert {"bash", "pwsh", "write", "hand_over", "report"}.issubset(spec.disabled_tools)
            system = build_system_prompt(tool_names=("recall_memory",), workdir="unused", platform="win32",
                                        instructions=spec.instructions, prompt_profile=spec.prompt_profile)
            assert "PERSONA" in system and "host-verified identity" in system
            assert "lightweight dialogue task agent" not in system
        binding = await host.ledger.get_channel_binding("Neko", "ext_qq_official_group", "room")
        assert not binding.memory_policy().get("owner_private_access")
    finally:
        await host.shutdown()


async def test_missing_character_never_falls_back_or_calls_model(tmp_path, monkeypatch):
    persona = AsyncMock(side_effect=RuntimeError("PRIVATE CONFIG ERROR"))
    host = make_host(tmp_path, character_persona_provider=persona)
    specs = wire_runtime(host, monkeypatch)
    try:
        result = await host.channels.run_dialogue_turn(**external_turn())
        assert not result.ok and result.reason == "character_persona_unavailable"
        assert not specs and not result.text
        from nekopower.host.channel_adapter import _is_retriable_pre_execution_reason
        assert _is_retriable_pre_execution_reason(result.reason)
        # Existing main/internal dialogue retains its existing preset and is not
        # dependent on external character loading.
        internal = await host.channels.run_dialogue_turn(lanlan_name="Neko", prompt_text="internal")
        assert internal.ok and specs[-1].head_of.startswith("messenger:")
        assert persona.await_count == 1
    finally:
        await host.shutdown()


async def test_cancelled_character_lookup_propagates_without_runtime_start(tmp_path, monkeypatch):
    import asyncio
    entered = asyncio.Event()
    async def slow_persona(name, language):
        entered.set()
        await asyncio.Event().wait()
    host = make_host(tmp_path, character_persona_provider=slow_persona)
    specs = wire_runtime(host, monkeypatch)
    task = asyncio.create_task(host.channels.run_dialogue_turn(**external_turn()))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not specs
    finally:
        task.cancel()
        await host.shutdown()


async def test_real_runtime_rebuilds_character_prompt_after_restart(tmp_path):
    from tests.unit.nekopower.fakes import ScriptedLLM, say, finish
    from tests.unit.nekopower.host_fakes import scripted_runtime

    llm = ScriptedLLM([[say("first"), finish("stop")], [say("second"), finish("stop")]])
    async def model():
        return {"model": "fake-character", "base_url": "http://127.0.0.1:9/v1",
                "api_key": "test-user", "supports_images": False}

    def make(persona_text):
        return make_host(tmp_path, task_agent_model=model,
                         runtime_factory=scripted_runtime(lambda spec: llm),
                         character_persona_provider=AsyncMock(return_value=build_character_dialogue_prompt(
                             "Neko", persona_text, language="en")))

    def system_text(request):
        messages = request
        texts = []
        for message in messages:
            if message.get("role") == "system":
                content = message.get("content")
                texts.append(content if isinstance(content, str) else "\n".join(
                    str(block.get("text", "")) for block in content if isinstance(block, dict)))
        return "\n".join(texts)

    host = make("BEFORE RESTART PERSONA")
    try:
        first = await host.channels.run_dialogue_turn(**external_turn())
        assert first.ok, first.reason
        assert "BEFORE RESTART PERSONA" in system_text(llm.requests[0])
    finally:
        await host.shutdown()
    host = make("AFTER RESTART PERSONA")
    try:
        second = await host.channels.run_dialogue_turn(**external_turn())
        assert second.ok, second.reason
        assert first.session_id == second.session_id
        latest = system_text(llm.requests[-1])
        assert "AFTER RESTART PERSONA" in latest
        assert "BEFORE RESTART PERSONA" not in latest
        assert "lightweight dialogue task agent" not in latest
        assert EXTERNAL_GROUP_SYSTEM_GUIDANCE in latest
        assert builtin_templates()["messenger"].body not in latest
    finally:
        await host.shutdown()


async def test_character_lookup_obeys_turn_deadline(tmp_path, monkeypatch):
    import asyncio
    from config import nekopower_settings as settings
    monkeypatch.setattr(settings, "DIALOGUE_TURN_MIN_TIMEOUT_SECONDS", 0.05)
    async def slow_persona(name, language):
        await asyncio.sleep(60)
    host = make_host(tmp_path, character_persona_provider=slow_persona)
    specs = wire_runtime(host, monkeypatch)
    args = external_turn()
    args["timeout_seconds"] = 0.1
    try:
        result = await asyncio.wait_for(host.channels.run_dialogue_turn(**args), 2)
        assert result.reason == "character_persona_unavailable" and not specs
    finally:
        await host.shutdown()


async def test_persona_timeout_is_retryable_before_generation(tmp_path, monkeypatch):
    import asyncio
    # Classify a timeout at the persona boundary, not a race against unrelated
    # SQLite/template setup on a loaded Windows runner. The test above covers
    # the actual turn deadline cancelling a blocked persona provider.
    unavailable = AsyncMock(side_effect=asyncio.TimeoutError)
    host = make_host(tmp_path, character_persona_provider=unavailable)
    specs = wire_runtime(host, monkeypatch)
    try:
        result = await host.channels.run_dialogue_turn(**external_turn())
        unavailable.assert_awaited_once()
        assert result.reason == "character_persona_unavailable" and not result.tool_used
        assert specs == []
    finally:
        await host.shutdown()
