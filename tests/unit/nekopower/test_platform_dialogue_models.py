"""Native platform/main-character routing, with no real account or model calls."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from nekopower.host.platform_adapters import PlatformDescriptor, PlatformSource
from app.agent_server.platforms.catalog import builtin_platform_definitions
from nekopower.host.role_models import _choice
from tests.unit.nekopower.host_fakes import make_host, scripted_runtime
from tests.unit.nekopower.test_platform_character_dialogue import external_turn

pytestmark = pytest.mark.unit

MAIN = {
    "model": "character-model",
    "base_url": "https://character.invalid/v1",
    "api_key": "private-character-key",
    "provider_type": "openai_compatible",
    "supports_images": False,
}
AGENT = {
    "model": "agent-model",
    "base_url": "https://agent.invalid/v1",
    "api_key": "private-agent-key",
}


async def bind(host, platform="qq_official", *, owner=None, enabled=True, kind="group"):
    if platform != "qq_official":
        source = PlatformSource(platform)
        host.platform_adapters.register(
            PlatformDescriptor(platform, source, "Test", "Test", "T"),
            SimpleNamespace(close=AsyncMock()),
        )
    await host.channel_adapter.bind_plugin_platform(
        owner or f"@host:{platform}", platform, enabled=enabled
    )
    _, session, _ = await host.ledger.bind_channel_session(
        "Neko",
        f"ext_{platform}_{kind}",
        "room",
        runtime_set="builtin",
        memory_policy_json='{"scope":"scoped"}',
    )
    return session


@pytest.mark.parametrize("platform", ["qq_official", "another_platform"])
@pytest.mark.parametrize("kind", ["dm", "group"])
async def test_native_defaults_follow_character_not_messenger_preset(
    tmp_path, platform, kind
):
    provider = AsyncMock(return_value=MAIN)
    agent = AsyncMock(return_value=AGENT)
    host = make_host(
        tmp_path, character_model_provider=provider, task_agent_model=agent
    )
    try:
        session = await bind(host, platform, kind=kind)
        config, free, columns = await host.task_agents.resolve_dialogue_model(
            session, max_output_tokens=512, request_timeout_seconds=12
        )
        assert config.model == MAIN["model"] and config.api_key == MAIN["api_key"]
        assert config.max_output_tokens == 512 and config.request_timeout_seconds == 12
        assert config.max_retries == 0 and config.fallback_model is None
        assert columns["model_tier"] == "conversation" and not free
        assert MAIN["api_key"] not in str(columns) and MAIN["base_url"] not in str(
            columns
        )
        kept = await host.ledger.get_session(session.id)
        assert kept.model_tier == "conversation" and kept.model_name == MAIN["model"]
        agent.assert_not_awaited()
        assert (await host.task_agents._idle_model(session.id))["model"] == MAIN[
            "model"
        ]
        # A host setting edit applies next turn, not in a silent background migration.
        provider.return_value = {**MAIN, "model": "updated-character"}
        assert await host.task_agents._idle_model(session.id) is None
        choice = await host.task_agents.session_model(kept)
        assert choice.name == "updated-character"
        assert (await host.task_agents._idle_model(session.id))[
            "model"
        ] == "updated-character"
    finally:
        await host.shutdown()


@pytest.mark.parametrize(
    "owner,enabled", [("ordinary-plugin", True), ("@host:qq_official", False)]
)
async def test_prefix_or_plugin_binding_does_not_grant_main_model(
    tmp_path, owner, enabled
):
    provider = AsyncMock(return_value=MAIN)
    host = make_host(
        tmp_path,
        character_model_provider=provider,
        task_agent_model=AsyncMock(return_value=AGENT),
    )
    try:
        session = await bind(host, owner=owner, enabled=enabled)
        choice = await host.task_agents.session_model(session)
        assert choice.name == AGENT["model"]
        provider.assert_not_awaited()
        _, unbound, _ = await host.ledger.bind_channel_session(
            "Neko", "ext_fake_group", "room", runtime_set="builtin"
        )
        assert (await host.task_agents.session_model(unbound)).name == AGENT["model"]
        provider.assert_not_awaited()
    finally:
        await host.shutdown()


async def test_existing_messenger_session_migrates_but_user_override_wins(tmp_path):
    provider = AsyncMock(return_value=MAIN)
    host = make_host(
        tmp_path,
        character_model_provider=provider,
        task_agent_model=AsyncMock(return_value=AGENT),
    )
    try:
        session = await bind(host)
        old = _choice("", True, AGENT)
        await host.ledger.keep_model(session.id, session.preset, **old.columns())
        kept = await host.ledger.get_session(session.id)
        assert (await host.task_agents.session_model(kept)).name == MAIN["model"]
        custom = _choice("custom", False, {**AGENT, "model": "user-picked"}, tier="")
        await host.ledger.set_model(session.id, "custom", **custom.columns())
        kept = await host.ledger.get_session(session.id)
        host.task_agents.role_models.again = AsyncMock(return_value=custom)
        assert (await host.task_agents.session_model(kept)).name == "user-picked"
        assert provider.await_count == 1
        await host.ledger.set_model(session.id, "")
        kept = await host.ledger.get_session(session.id)
        assert (await host.task_agents.session_model(kept)).name == MAIN["model"]
    finally:
        await host.shutdown()


@pytest.mark.parametrize(
    "bad",
    [None, {}, {**MAIN, "base_url": "file:///private"}, RuntimeError("PRIVATE KEY")],
)
async def test_native_config_unavailable_never_falls_back_to_agent(
    tmp_path, bad, caplog
):
    provider = (
        AsyncMock(side_effect=bad)
        if isinstance(bad, Exception)
        else AsyncMock(return_value=bad)
    )
    agent = AsyncMock(return_value=AGENT)
    host = make_host(
        tmp_path, character_model_provider=provider, task_agent_model=agent
    )
    start = AsyncMock()
    host.task_agents.dialogue_runtime = lambda: SimpleNamespace(start=start)
    try:
        await bind(host)
        result = await host.channels.run_dialogue_turn(**external_turn())
        assert not result.ok and result.reason == "character_api_not_ready"
        from nekopower.host.channel_adapter import _is_retriable_pre_execution_reason

        assert _is_retriable_pre_execution_reason(result.reason)
        start.assert_not_awaited()
        agent.assert_not_awaited()
        assert "PRIVATE KEY" not in caplog.text
    finally:
        await host.shutdown()


async def test_restart_and_disabled_binding_do_not_send_history_to_task_model(tmp_path):
    host = make_host(tmp_path, character_model_provider=AsyncMock(return_value=MAIN))
    try:
        session = await bind(host)
        await host.task_agents.session_model(session)
    finally:
        await host.shutdown()
    agent = AsyncMock(return_value=AGENT)
    host = make_host(
        tmp_path,
        character_model_provider=AsyncMock(return_value=MAIN),
        task_agent_model=agent,
    )
    try:
        kept = await host.ledger.get_session(session.id)
        assert (await host.task_agents.session_model(kept)).name == MAIN["model"]
        await host.channel_adapter.bind_plugin_platform(
            "@host:qq_official", "qq_official", enabled=False
        )
        assert (await host.task_agents.session_model(kept)).config is None
        assert await host.task_agents._idle_model(session.id) is None
        agent.assert_not_awaited()
    finally:
        await host.shutdown()


async def test_real_runtime_receives_character_model_and_records_free_quota(tmp_path):
    from tests.unit.nekopower.fakes import ScriptedLLM, say, finish

    llm = ScriptedLLM([[say("hello"), finish("stop")]])
    specs = []

    def client(spec):
        specs.append(spec)
        return llm

    host = make_host(
        tmp_path,
        character_model_provider=AsyncMock(
            return_value={**MAIN, "api_key": "free-access"}
        ),
        runtime_factory=scripted_runtime(client),
    )
    quota = AsyncMock(return_value=(True, ""))
    host.task_agents.check_dialogue_quota = quota
    try:
        await bind(host)
        result = await host.channels.run_dialogue_turn(**external_turn())
        assert result.ok, result.reason
        assert specs[0].model.model == MAIN["model"]
        assert specs[0].head_of.startswith("neko-character:")
        assert specs[0].prompt_profile == "dialogue"
        assert {"bash", "edit", "write", "capability_call"}.issubset(
            specs[0].disabled_tools
        )
        quota.assert_awaited_once_with(result.session_id, free=True)
        kept = await host.ledger.get_session(result.session_id)
        assert kept.model_free == 1
    finally:
        await host.shutdown()


async def test_model_lookup_cancellation_propagates(tmp_path):
    entered = asyncio.Event()

    async def provider():
        entered.set()
        await asyncio.Event().wait()

    host = make_host(tmp_path, character_model_provider=provider)
    try:
        session = await bind(host)
        task = asyncio.create_task(host.task_agents.session_model(session))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        await host.shutdown()


async def test_proactive_http_cannot_spoof_platform_channel(monkeypatch):
    from app.agent_server import api_runtime

    monkeypatch.setattr(api_runtime, "nekopower_on", lambda: True)
    ready = AsyncMock(side_effect=AssertionError("must not build host"))
    monkeypatch.setattr(api_runtime, "ready_host", ready)
    result = await api_runtime.nekopower_dialogue_proactive_turn(
        {
            "lanlan_name": "Neko",
            "prompt_text": "hello",
            "channel_kind": "ext_qq_official_group",
        }
    )
    assert result["reason"] == "external_channel_requires_adapter"
    ready.assert_not_awaited()


async def test_config_provider_reads_fresh_desktop_conversation_snapshot(monkeypatch):
    from utils import config_manager
    from utils.dialogue_model import configured_character_model

    manager = SimpleNamespace(
        aensure_region_resolved=AsyncMock(),
        aget_core_config=AsyncMock(side_effect=[{"generation": 1}, {"generation": 2}]),
        aget_model_api_config=AsyncMock(side_effect=[MAIN, {**MAIN, "model": "new"}]),
    )
    monkeypatch.setattr(config_manager, "get_config_manager", lambda **kwargs: manager)
    assert (await configured_character_model())["model"] == MAIN["model"]
    assert (await configured_character_model())["model"] == "new"
    assert manager.aget_model_api_config.await_args_list[0].args == ("conversation",)
    assert manager.aget_model_api_config.await_args_list[0].kwargs == {
        "core_config": {"generation": 1}
    }
    assert manager.aget_model_api_config.await_args_list[1].kwargs == {
        "core_config": {"generation": 2}
    }
    assert manager.aensure_region_resolved.await_count == 2


async def test_model_lookup_obeys_turn_timeout(tmp_path, monkeypatch):
    from config import nekopower_settings as settings

    monkeypatch.setattr(settings, "DIALOGUE_TURN_MIN_TIMEOUT_SECONDS", 0.05)
    cancelled = asyncio.Event()

    async def provider():
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    host = make_host(tmp_path, character_model_provider=provider)
    start = AsyncMock()
    host.task_agents.dialogue_runtime = lambda: SimpleNamespace(start=start)
    try:
        await bind(host)
        result = await asyncio.wait_for(
            host.channels.run_dialogue_turn(**{**external_turn(), "timeout_seconds": 0.1}), 3
        )
        assert result.reason == "timeout"
        assert cancelled.is_set()
        start.assert_not_awaited()
    finally:
        await host.shutdown()


async def test_native_free_quota_denial_never_starts_runtime(tmp_path):
    host = make_host(
        tmp_path,
        character_model_provider=AsyncMock(
            return_value={**MAIN, "api_key": "free-access"}
        ),
    )
    quota = AsyncMock(return_value=(False, "quota_exhausted"))
    host.task_agents.check_dialogue_quota = quota
    start = AsyncMock()
    host.task_agents.dialogue_runtime = lambda: SimpleNamespace(start=start)
    try:
        await bind(host)
        result = await host.channels.run_dialogue_turn(**external_turn())
        assert result.reason == "quota_exhausted"
        assert quota.await_args.kwargs == {"free": True}
        start.assert_not_awaited()
    finally:
        await host.shutdown()


async def test_removed_platform_registry_never_reverts_existing_session(tmp_path):
    from nekopower.host.platform_adapters import PlatformAdapterRegistry
    from nekopower.host.platform_dialogue_models import PlatformDialogueModels

    provider = AsyncMock(return_value=MAIN)
    host = make_host(tmp_path, character_model_provider=provider)
    try:
        session = await bind(host)
        await host.task_agents.session_model(session)
        host.task_agents.set_platform_dialogue_models(
            PlatformDialogueModels(host.ledger, PlatformAdapterRegistry(), provider)
        )
        kept = await host.ledger.get_session(session.id)
        assert (await host.task_agents.session_model(kept)).config is None
        assert provider.await_count == 1
    finally:
        await host.shutdown()


async def test_real_runtime_uses_updated_main_model_next_turn_and_after_restart(
    tmp_path,
):
    from tests.unit.nekopower.fakes import ScriptedLLM, say, finish

    llm = ScriptedLLM(
        [
            [say("one"), finish("stop")],
            [say("two"), finish("stop")],
            [say("three"), finish("stop")],
        ]
    )
    specs = []

    def client(spec):
        specs.append(spec)
        return llm

    provider = AsyncMock(return_value=MAIN)

    def make():
        return make_host(
            tmp_path,
            character_model_provider=provider,
            runtime_factory=scripted_runtime(client),
        )

    host = make()
    try:
        await bind(host)
        first = await host.channels.run_dialogue_turn(**external_turn())
        assert first.ok, first.reason
        provider.return_value = {
            **MAIN,
            "model": "updated-main",
            "base_url": "https://new.invalid/v1",
        }
        second = await host.channels.run_dialogue_turn(**external_turn())
        assert second.ok, second.reason
        assert first.session_id == second.session_id
        assert [spec.model.model for spec in specs] == [MAIN["model"], "updated-main"]
    finally:
        await host.shutdown()
    host = make()
    try:
        third = await host.channels.run_dialogue_turn(**external_turn())
        assert third.ok, third.reason
        assert third.session_id == first.session_id
        assert specs[-1].model.model == "updated-main"
        assert len(llm.requests) == 3
    finally:
        await host.shutdown()


@pytest.mark.parametrize("protocol", [None, "kimi_code", "chat_template"])
async def test_character_protocol_reaches_runtime_client(tmp_path, monkeypatch, protocol):
    from utils import config_manager, llm_client
    from utils.dialogue_model import configured_character_model
    from nekopower.runtime.model import LLMClientProvider
    raw = {**MAIN, "api_protocol": protocol}
    manager = SimpleNamespace(aensure_region_resolved=AsyncMock(), aget_core_config=AsyncMock(return_value={}),
                              aget_model_api_config=AsyncMock(return_value=raw))
    monkeypatch.setattr(config_manager, "get_config_manager", lambda **kwargs: manager)
    host = make_host(tmp_path, character_model_provider=configured_character_model)
    factory = AsyncMock(return_value=object())
    monkeypatch.setattr(llm_client, "create_chat_llm_async", factory)
    try:
        session = await bind(host)
        config, _, _ = await host.task_agents.resolve_dialogue_model(
            session, max_output_tokens=512, request_timeout_seconds=12)
        assert config.api_protocol == protocol
        await LLMClientProvider(config)._get_client()
        assert factory.await_args.kwargs.get("api_protocol") == protocol
        if protocol is None:
            assert "api_protocol" not in factory.await_args.kwargs
    finally:
        await host.shutdown()


@pytest.mark.parametrize("kind", ["group", "dm"])
@pytest.mark.parametrize("vision", [True, False])
async def test_first_native_media_capability_uses_character_without_creating_session(tmp_path, kind, vision):
    provider = AsyncMock(return_value={**MAIN, "supports_images": vision})
    agent = AsyncMock(return_value={**AGENT, "supports_images": not vision})
    host = make_host(tmp_path, character_model_provider=provider, task_agent_model=agent)
    try:
        await host.channel_adapter.bind_plugin_platform("@host:qq_official", "qq_official")
        host.task_agents._sees_images = AsyncMock(return_value=True)
        args = dict(lanlan_name="Neko", channel_kind=f"ext_qq_official_{kind}", session_key="room")
        first = await host.channels.capabilities(**args)
        assert first["ready"] is True
        assert first["supports_images"] is vision
        assert await host.ledger.get_channel_binding("Neko", args["channel_kind"], "room") is None
        await bind(host, kind=kind)
        assert await host.channels.capabilities(**args) == first
        agent.assert_not_awaited()
    finally:
        await host.shutdown()


@pytest.mark.parametrize("owner,enabled,native", [("@host:qq_official", True, True),
    ("@host:qq_official", False, False), ("plugin", True, False)])
async def test_first_native_capability_needs_real_binding_not_task_model(tmp_path, owner, enabled, native):
    provider = AsyncMock(return_value={**MAIN, "supports_images": True})
    host = make_host(tmp_path, character_model_provider=provider, task_agent_model=AsyncMock(return_value=None))
    try:
        host.task_agents._sees_images = AsyncMock(return_value=True)
        await host.channel_adapter.bind_plugin_platform(owner, "qq_official", enabled=enabled)
        caps = await host.channels.capabilities(lanlan_name="Neko", channel_kind="ext_qq_official_group", session_key="room")
        assert caps["ready"] is native and caps["supports_images"] is native
        if not native:
            provider.assert_not_awaited()
        assert await host.ledger.get_channel_binding("Neko", "ext_qq_official_group", "room") is None
    finally:
        await host.shutdown()


@pytest.mark.parametrize("native", [True, False])
async def test_cold_persisted_conversation_route_does_not_use_task_model(tmp_path, monkeypatch, native):
    from nekopower.host.channel import probe_cold_dialogue_capabilities
    from utils import dialogue_model
    host = make_host(tmp_path, character_model_provider=AsyncMock(return_value=MAIN))
    try:
        session = await bind(host, enabled=native)
        await host.ledger.update_session(session.id, model_tier="conversation", model_slot="", model_ident="old-model")
    finally:
        await host.shutdown()
    monkeypatch.setattr(dialogue_model, "configured_character_model", AsyncMock(return_value=MAIN))
    agent = AsyncMock(side_effect=AssertionError("cold conversation must not use task model"))
    result = await probe_cold_dialogue_capabilities(platform_definitions=builtin_platform_definitions(), root=tmp_path / "nekopower", lanlan_name="Neko",
        channel_kind="ext_qq_official_group", session_key="room", agent_config=agent)
    assert result["ready"] is native
    if not native:
        assert result["reason"] == "character_api_not_ready"
    agent.assert_not_awaited()


async def test_cold_binding_survives_missing_adapter_table(tmp_path):
    import sqlite3
    from nekopower.host.channel import _read_cold_channel_binding
    path = tmp_path / "cold.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE channel_bindings(lanlan_name, channel_kind, session_key, session_id);
            CREATE TABLE sessions(id,agent_id,preset,model_set,model_slot,model_ident,model_tier);
            CREATE TABLE agents(id,session_id,dismissed_at);
            INSERT INTO channel_bindings VALUES('Neko','ext_qq_official_group','room','s');
            INSERT INTO sessions VALUES('s','a','conversation','builtin','slot','chosen','conversation');
            INSERT INTO agents VALUES('a','s',123);
        """)
    result = _read_cold_channel_binding(path, "Neko", "ext_qq_official_group", "room")
    assert result["dismissed_at"] == 123 and result["model_ident"] == "chosen"
    assert result["native"] is False


@pytest.mark.parametrize("owner,enabled", [("@host:qq_official", True), ("@host:qq_official", False), ("plugin", True)])
@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("platform", ["qq_official", "legacy"])
async def test_first_native_cold_and_hot_model_capabilities_match(tmp_path, monkeypatch, owner, enabled, existing, platform):
    owner = owner.replace("qq_official", platform)
    kind = f"ext_{platform}_group"
    from nekopower.host.channel import probe_cold_dialogue_capabilities
    from utils import dialogue_model
    provider = AsyncMock(return_value=MAIN)
    monkeypatch.setattr(dialogue_model, "configured_character_model", provider)
    host = make_host(tmp_path, character_model_provider=provider, task_agent_model=AsyncMock(return_value=None))
    try:
        if existing:
            await host.channel_adapter.bind_plugin_platform(owner, platform, enabled=enabled)
            _, session, _ = await host.ledger.bind_channel_session(
                "Neko", kind, "room", runtime_set="builtin", memory_policy_json='{"scope":"scoped"}')
            await host.ledger.update_session(session.id, model_tier="agent", model_ident="old-task-model")
        else:
            await host.channel_adapter.bind_plugin_platform(owner, platform, enabled=enabled)
        cold = await probe_cold_dialogue_capabilities(platform_definitions=builtin_platform_definitions(), root=tmp_path / "nekopower", lanlan_name="Neko",
            channel_kind=kind, session_key="room", agent_config=AsyncMock(return_value=None))
        hot = await host.channels.capabilities(lanlan_name="Neko", channel_kind=kind, session_key="room")
        assert cold == hot
        assert cold["ready"] is (owner == "@host:qq_official" and enabled)
        if not existing:
            assert await host.ledger.get_channel_binding("Neko", kind, "room") is None
    finally:
        await host.shutdown()
