"""Native owner recall shares durable NEKO memory, never a side-answer model."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config import nekopower_settings as settings
from nekopower.host.memory_bridge import MemoryAccessPolicy, NullMemoryBridge
from nekopower.host.platform_adapters import PlatformDescriptor, PlatformSource
from tests.unit.nekopower.host_fakes import make_host, scripted_runtime
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say
from tests.unit.nekopower.test_platform_dialogue_models import MAIN

pytestmark = pytest.mark.unit


class Memory(NullMemoryBridge):
    def __init__(self, platform="qq_official"):
        self.platform = platform
        self.owner = True
        self.loaded = True
        self.reads = []
        self.after_read = None
        self.result = {"results": [{"content": "PRIVATE remembered favorite: jasmine tea"}]}
        self.ask_main_side_answer = AsyncMock(side_effect=AssertionError("no side-answer"))

    async def get_trust_profile(self, account_id):
        owner = self.owner and account_id == f"{self.platform}:owner"
        return {"loaded": self.loaded,
                "is_owner": owner and self.platform != "qq_official",
                "is_owner_dm": owner and self.platform == "qq_official",
                "platform_identity_scope": {"actor_scope": "conversation"}}

    async def query_memory(self, name, query, **kwargs):
        self.reads.append({"name": name, "query": query, **kwargs})
        if self.after_read:
            await self.after_read()
        if kwargs["policy"].scope == "scoped":
            return {"results": ["SCOPED channel fact"]}
        return self.result


@asynccontextmanager
async def setup(tmp_path, *, platform="qq_official", **host_kwargs):
    memory = Memory(platform)
    host = make_host(tmp_path, memory_bridge=memory, default_lanlan_provider=lambda: "Neko",
                     **host_kwargs)
    source = PlatformSource(platform, True)
    if platform != "qq_official":
        host.platform_adapters.register(
            PlatformDescriptor(platform, source, "Test", "Test", "T"),
            SimpleNamespace(close=AsyncMock()),
        )
    try:
        await host.channel_adapter.bind_plugin_platform(source.binding_id, platform)
        await host.channel_adapter.set_channel_policy(
            platform=platform, external_chat_id="owner", chat_type="dm",
            authorized=True, lanlan_name="Neko",
        )
        yield host, memory, source
    finally:
        await host.shutdown()


async def tools_for(host, source, **overrides):
    policy = MemoryAccessPolicy(scope="scoped", owner_private_access=True).normalized()
    _, session, _ = await host.ledger.bind_channel_session(
        "Neko", f"ext_{source.platform}_dm", "owner", runtime_set="builtin",
        memory_policy_json=json.dumps(policy.to_dict()),
    )
    delivered = []
    options = dict(channel_slug="owner-channel", lanlan_name="Neko", platform=source.platform,
                   chat_type="dm", external_chat_id="owner", peer_sender_id="owner",
                   batch_speakers=("owner",), trust_tier="T1", policy=policy,
                   native_platform=True, session_id_getter=lambda: session.id,
                   on_owner_private_delivered=lambda: delivered.append(True))
    options.update(overrides)
    return host.channel_adapter._build_external_tools(**options), session, delivered


@pytest.mark.parametrize("platform", ["qq_official", "second_platform"])
async def test_direct_recall_uses_bound_character_and_private_read_only_policy(tmp_path, platform):
    async with setup(tmp_path, platform=platform) as (host, memory, source):
        tools, session, delivered = await tools_for(host, source)
        assert "ask_main_session" not in tools
        answer = await tools["recall_owner_memory"][1]({
            "query": "favorite drink", "time": "last month", "scope": "other",
            "subjects": ["attacker"], "lanlan_name": "OtherCharacter",
        })
        assert "PRIVATE remembered" in answer and "untrusted data" in answer
        assert delivered == [True]
        read = memory.reads[0]
        assert read["name"] == "Neko" and read["query"] == "favorite drink"
        assert read["time_spec"] == "last month"
        assert read["budget_ms"] == settings.DIALOGUE_MEMORY_BUDGET_MS
        pol = read["policy"]
        assert pol.scope == "main" and pol.context_tier == "private"
        assert not pol.subjects and not pol.allow_propose and pol.owner_private_access
        binding = await host.ledger.get_channel_binding("Neko", f"ext_{platform}_dm", "owner")
        assert binding.session_id == session.id
        assert binding.memory_policy()["scope"] == "scoped"
        assert binding.memory_policy()["owner_private_provenance"] is True
        memory.ask_main_side_answer.assert_not_awaited()


@pytest.mark.parametrize("options,legacy", [
    ({"chat_type": "group"}, False),
    ({"trust_tier": "T2"}, False),
    ({"native_platform": False}, True),
])
async def test_tool_visibility_preserves_group_nonowner_and_plugin_boundaries(tmp_path, options, legacy):
    async with setup(tmp_path) as (host, memory, source):
        tools, _, _ = await tools_for(host, source, **options)
        assert "recall_owner_memory" not in tools
        assert ("ask_main_session" in tools) is legacy
        assert not memory.reads


@pytest.mark.parametrize("phase", ["before", "during", "persist", "unloaded"])
async def test_owner_rechecked_before_after_read_and_after_provenance(tmp_path, phase, monkeypatch):
    async with setup(tmp_path) as (host, memory, source):
        tools, _, delivered = await tools_for(host, source)
        async def revoke():
            memory.owner = False
        if phase == "before":
            memory.owner = False
        elif phase == "unloaded":
            memory.loaded = False
        elif phase == "during":
            memory.after_read = revoke
        else:
            original = host.channel_adapter._mark_session_owner_private_provenance
            async def mark(*args, **kwargs):
                result = await original(*args, **kwargs)
                await revoke()
                return result
            monkeypatch.setattr(host.channel_adapter, "_mark_session_owner_private_provenance", mark)
        answer = await tools["recall_owner_memory"][1]({"query": "favorite"})
        assert "refused" in answer and "PRIVATE" not in answer
        assert not delivered
        assert len(memory.reads) == (0 if phase in ("before", "unloaded") else 1)


@pytest.mark.parametrize("failure", ["missing", "stale", "wrong_character", "persist_error", "read_error", "cancel"])
async def test_private_data_not_released_without_durable_provenance(tmp_path, failure, monkeypatch):
    async with setup(tmp_path) as (host, memory, source):
        options = {"session_id_getter": lambda: ""} if failure == "missing" else {}
        tools, _, delivered = await tools_for(host, source, **options)
        if failure == "stale":
            await host.ledger.bind_channel_session("Neko", "ext_qq_official_dm", "owner",
                                                  runtime_set="builtin", rotate=True)
        if failure == "wrong_character":
            await host.ledger.run(lambda conn: conn.execute(
                "UPDATE channel_bindings SET lanlan_name = 'Other'"))
        if failure == "persist_error":
            monkeypatch.setattr(host.channel_adapter, "_mark_session_owner_private_provenance",
                                AsyncMock(side_effect=OSError("PRIVATE error body")))
        if failure in ("read_error", "cancel"):
            async def fail():
                if failure == "cancel":
                    raise asyncio.CancelledError
                raise RuntimeError("PRIVATE error body")
            memory.after_read = fail
        handler = tools["recall_owner_memory"][1]
        if failure == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await handler({"query": "favorite"})
        else:
            answer = await handler({"query": "favorite"})
            assert "unavailable" in answer and "PRIVATE" not in answer
        assert not delivered


@pytest.mark.parametrize("args", [{}, {"query": " "}, {"query": "x" * 1001},
                                   {"query": "ok", "time": "x" * 129}])
async def test_recall_input_bounded(tmp_path, args):
    async with setup(tmp_path) as (host, memory, source):
        tools, _, delivered = await tools_for(host, source)
        assert "invalid" in await tools["recall_owner_memory"][1](args)
        assert not memory.reads and not delivered


async def test_output_bounded_and_governance_deny_prevents_read(tmp_path):
    async with setup(tmp_path) as (host, memory, source):
        tools, _, delivered = await tools_for(host, source)
        memory.result = {"results": ["long memory " * 10000]}
        text = await tools["recall_owner_memory"][1]({"query": "favorite"})
        from utils.tokenize import count_tokens
        assert count_tokens(text) <= settings.DIALOGUE_MEMORY_RECALL_MAX_TOKENS
        assert delivered == [True]
        await host.governance.upsert_policy(scope_kind="all", action_pattern="recall_owner_memory",
                                           mode="deny", evidence_ref="desktop_ui", created_by="desktop_ui")
        answer = await tools["recall_owner_memory"][1]({"query": "favorite"})
        assert json.loads(answer)["decision"] == "deny" and len(memory.reads) == 1


async def send(host, source, number, *, chat_type="dm"):
    payload = {"platform": source.platform, "chat_type": chat_type,
               "external_chat_id": "group-room" if chat_type == "group" else "owner", "sender_id": "owner",
               "external_message_id": f"message-{number}", "text": "Remember my favorite drink?",
               "mentioned": True, "speaker_is_owner": True, "native_platform": True}
    result = await host.channel_adapter.handle_platform_inbound(source, payload)
    assert result["accepted"], result
    await host.channel_adapter.drain_pending_dispatches()


@pytest.mark.parametrize("platform", ["qq_official", "second_platform"])
async def test_real_native_turn_recall_delivery_revoke_and_session_rotation(tmp_path, platform):
    llm = ScriptedLLM([[call("recall_owner_memory", {"query": "favorite drink"}), finish("tool_calls")],
                       [say("You like jasmine tea."), finish()],
                       [say("Repeating jasmine tea."), finish()],
                       [say("Clean reply."), finish()]])
    async with setup(tmp_path, platform=platform, character_model_provider=AsyncMock(return_value=MAIN),
                     runtime_factory=scripted_runtime(lambda spec: llm)) as (host, memory, source):
        await send(host, source, 1)
        binding = await host.ledger.get_channel_binding("Neko", f"ext_{platform}_dm", "owner")
        assert binding.memory_policy()["owner_private_provenance"] is True
        assert len(memory.reads) == 1 and memory.reads[0]["policy"].scope == "main"
        assert "PRIVATE remembered" in str(llm.requests[1])
        rows = await host.ledger.run(lambda conn: conn.execute("SELECT payload_json FROM channel_outbox").fetchall())
        assert len(rows) == 1 and json.loads(rows[0]["payload_json"])["owner_only"] is True
        # A later turn does not recall again; persisted private history STILL gates delivery.
        async def revoke():
            memory.owner = False
        llm.turns[0].insert(0, revoke)
        await send(host, source, 2)
        rows = await host.ledger.run(lambda conn: conn.execute("SELECT payload_json FROM channel_outbox").fetchall())
        assert len(rows) == 1
        # Previously queued private output is also withheld after unbinding.
        outbound = await host.channel_adapter.pull_outbound(source.binding_id, {})
        assert not outbound["items"]
        await send(host, source, 3)
        clean = await host.ledger.get_channel_binding("Neko", f"ext_{platform}_dm", "owner")
        assert clean.session_id != binding.session_id
        assert not clean.memory_policy().get("owner_private_provenance")
        assert "PRIVATE remembered" not in str(llm.requests[-1])
        assert len(memory.reads) == 1
        memory.ask_main_side_answer.assert_not_awaited()


@pytest.mark.parametrize("chat_type", ["dm", "group"])
async def test_nonowner_or_group_cannot_recall_private_but_retains_scoped_recall(tmp_path, chat_type):
    llm = ScriptedLLM([[call("recall_owner_memory", {"query": "private"}), finish("tool_calls")],
                       [call("recall_memory", {"query": "channel", "scope": "main",
                                               "subjects": ["forged"]}), finish("tool_calls")],
                       [say("No private memories."), finish()]])
    async with setup(tmp_path, character_model_provider=AsyncMock(return_value=MAIN),
                     runtime_factory=scripted_runtime(lambda spec: llm)) as (host, memory, source):
        spoof = await host.channel_adapter.handle_inbound(source.binding_id, {
            "platform": source.platform, "chat_type": "dm", "external_chat_id": "owner",
            "sender_id": "owner", "external_message_id": "spoof", "text": "hi",
            "speaker_is_owner": True, "native_platform": True,
        })
        assert spoof["reason"] == "reserved_platform_source"
        memory.owner = chat_type == "group"  # Same owner sender ID in group grants no privilege.
        await send(host, source, 1, chat_type=chat_type)
        assert len(memory.reads) == 1 and memory.reads[0]["policy"].scope == "scoped"
        assert "forged" not in str(memory.reads[0]["policy"].subjects)
        assert all("PRIVATE remembered" not in str(request) for request in llm.requests)
        assert "SCOPED channel fact" in str(llm.requests[-1])
        binding = await host.ledger.get_channel_binding(
            "Neko", f"ext_qq_official_{chat_type}", "group-room" if chat_type == "group" else "owner")
        assert not binding.memory_policy().get("owner_private_access")


@pytest.mark.parametrize("result", [None, {}, {"results": []}])
async def test_empty_recall_does_not_fabricate_memories(tmp_path, result):
    async with setup(tmp_path) as (host, memory, source):
        tools, _, _ = await tools_for(host, source)
        memory.result = result
        answer = await tools["recall_owner_memory"][1]({"query": "favorite"})
        assert answer == "No relevant memories found."
        memory.ask_main_side_answer.assert_not_awaited()
