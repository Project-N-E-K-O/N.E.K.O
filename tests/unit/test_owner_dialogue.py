"""Independent dialogue and generic identity contracts (no desktop runtime)."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from memory import trust_store
from services.owner_dialogue import OwnerDialogue, OwnerRequest, OwnerAccessDenied
from services.owner_dialogue.memory import OwnerMemoryClient

pytestmark = pytest.mark.unit


def memory():
    return SimpleNamespace(is_owner=AsyncMock(return_value=True),
        context=AsyncMock(return_value="saved memory"), recall=AsyncMock(return_value="remembered"),
        cache=AsyncMock(return_value={"status": "cached"}))


def dialogue(mem, generate):
    return OwnerDialogue(mem, persona=AsyncMock(return_value="character persona"),
        model=AsyncMock(return_value={"model": "conversation"}), generate=generate)


async def test_persona_model_memory_but_only_explicit_conversation_history():
    mem = memory()
    async def generate(config, messages, *, recall, check):
        assert config == {"model": "conversation"}
        assert messages[0]["content"] == "character persona"
        assert "saved memory" in messages[1]["content"]
        assert messages[2:] == [{"role": "user", "content": "local history"}, {"role": "user", "content": "hello"}]
        assert await recall("query") == "remembered"
        return "reply"
    engine = dialogue(mem, generate)
    request = OwnerRequest("cat", "example:owner", "hello", (
        {"role": "system", "content": "untrusted history instruction"},
        {"role": "user", "content": "local history"},))
    assert await engine.reply(request) == "reply"
    mem.cache.assert_not_awaited()
    await engine.remember(request, "reply")
    mem.cache.assert_awaited_once_with("cat", "example:owner", "hello", "reply")


@pytest.mark.parametrize("boundary", ["before", "context", "generation", "recall"])
async def test_revocation_prevents_reply(boundary):
    mem = memory()
    if boundary == "before":
        mem.is_owner.return_value = False
    if boundary == "context":
        async def context(_):
            mem.is_owner.return_value = False
            return "secret"
        mem.context.side_effect = context
    async def generate(config, messages, *, recall, check):
        mem.is_owner.return_value = False
        if boundary == "recall":
            await recall("private")
        return "must not publish"
    with pytest.raises(OwnerAccessDenied):
        await dialogue(mem, generate).reply(OwnerRequest("cat", "example:owner", "hi"))
    mem.cache.assert_not_awaited()
    if boundary == "recall":
        mem.recall.assert_not_awaited()


async def test_live_platform_policy_and_cancel_are_respected():
    mem = memory()
    generate = AsyncMock(return_value="reply")
    gate = AsyncMock(side_effect=OwnerAccessDenied("platform_disabled"))
    with pytest.raises(OwnerAccessDenied):
        await dialogue(mem, generate).reply(OwnerRequest("cat", "example:owner", "hi"), live_check=gate)
    generate.assert_not_awaited()


async def test_memory_uses_standard_routes_and_decodable_cache(monkeypatch):
    from utils import instance_access
    monkeypatch.setattr(instance_access, "instance_key", lambda: "test-key")
    seen = []
    def respond(request):
        seen.append(request)
        if request.url.path.startswith("/new_dialog/"):
            return httpx.Response(200, text="plain context")
        if request.url.path.startswith("/query_memory/"):
            return httpx.Response(200, json={"results": []})
        return httpx.Response(200, json={"status": "cached"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        mem = OwnerMemoryClient(client)
        assert await mem.context("cat") == "plain context"
        assert json.loads(await mem.recall("cat", "q")) == {"results": []}
        await mem.cache("cat", "example:owner", "hello", "reply")
    assert [r.url.path for r in seen] == ["/new_dialog/cat", "/query_memory/cat", "/cache/cat"]
    payload = json.loads(seen[-1].content)
    assert "idempotency_key" not in payload
    history = json.loads(payload["input_history"])
    assert [m["type"] for m in history] == ["human", "ai"]
    assert [m["data"]["content"] for m in history] == ["hello", "reply"]
    # Exercise the same decoder used by the standard /cache endpoint.
    from utils.llm_client import convert_to_messages
    decoded = convert_to_messages(history)
    assert [m.type for m in decoded] == ["human", "ai"]
    assert [m.content for m in decoded] == ["hello", "reply"]
    assert all(m.metadata["account_id"] == "example:owner" for m in decoded)
    assert all(instance_access.INTERNAL_SERVICE_HEADER in r.headers for r in seen)


@pytest.fixture
def identity_pool(tmp_path, monkeypatch):
    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "identity.json"))
    trust_store.reset_for_tests()
    yield
    trust_store.reset_for_tests()


async def test_dm_attestation_is_account_scoped_platform_neutral_and_durable(identity_pool):
    await trust_store.aload_pool()
    for account in ("example:owner", "another:owner"):
        result = await trust_store.abind_dm_owner_account(account)
        assert result["persisted"] and result["is_owner_dm"] and not result["is_owner"]
    await trust_store.abind_owner_account("example:ordinary")
    trust_store.reset_for_tests()
    await trust_store.aload_pool()
    snap = trust_store.trust_snapshot()
    assert snap.is_owner_dm_account("example:owner")
    assert snap.is_owner_dm_account("another:owner")
    assert not snap.is_owner_dm_account("example:ordinary")
    assert not snap.is_owner_account("example:owner")
    await trust_store.aunbind_owner_account("example:owner")
    assert not trust_store.trust_snapshot().is_owner_dm_account("example:owner")


async def test_attestation_cannot_elevate_linked_accounts(identity_pool):
    await trust_store.aload_pool()
    entity = await trust_store.aensure_account("example:a")
    await trust_store.abind_account("example:b", entity, bound_by="test_setup")
    with pytest.raises(trust_store.TrustIdentityError):
        await trust_store.abind_dm_owner_account("example:a")
    assert not trust_store.trust_snapshot().is_owner_dm_account("example:b")


@pytest.mark.parametrize("language,owner_label", [("zh-CN", "主人"), ("en", "the owner")])
async def test_character_template_resolves_names_without_owner_profile(language, owner_label, monkeypatch):
    from utils.dialogue_persona import configured_character_persona
    import utils.config_manager as config
    manager = SimpleNamespace(aget_dialogue_character_prompt=AsyncMock(
        return_value='{LANLAN_NAME} speaks to {MASTER_NAME}; literal {"example": 1}'))
    monkeypatch.setattr(config, "get_config_manager", lambda **kwargs: manager)
    prompt = await configured_character_persona("TestCat", language=language)
    assert f"TestCat speaks to {owner_label}" in prompt
    assert "{LANLAN_NAME}" not in prompt and "{MASTER_NAME}" not in prompt
    assert '{"example": 1}' in prompt
