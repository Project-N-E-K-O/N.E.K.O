"""Independent dialogue and generic identity contracts (no desktop runtime)."""
import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from config.prompts.character_dialogue import PLATFORM_DIALOGUE_BOUNDARY
from memory import trust_store
from services.owner_dialogue import OwnerDialogue, OwnerRequest, OwnerAccessDenied
from services.owner_dialogue.memory import OwnerMemoryClient

pytestmark = pytest.mark.unit


def memory():
    return SimpleNamespace(profile=AsyncMock(return_value={
        "loaded": True, "is_owner_dm": True, "entity_id": "owner", "generation": 0, "incarnation": "account-record-1"}),
        context=AsyncMock(return_value="saved memory"), recall=AsyncMock(return_value="remembered"),
        cache=AsyncMock(return_value={"status": "cached"}))


def dialogue(mem, generate):
    return OwnerDialogue(mem, persona=AsyncMock(return_value="character persona"),
        model=AsyncMock(return_value={"model": "conversation"}), generate=generate)


async def test_persona_model_memory_but_only_explicit_conversation_history():
    mem = memory()
    async def generate(config, messages, *, recall, check):
        assert config == {"model": "conversation"}
        assert messages[0]["content"] == "character persona" + PLATFORM_DIALOGUE_BOUNDARY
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
        mem.profile.return_value = {"loaded": True, "is_owner_dm": False}
    if boundary == "context":
        async def context(_):
            mem.profile.return_value = {"loaded": True, "is_owner_dm": False}
            return "secret"
        mem.context.side_effect = context
    async def generate(config, messages, *, recall, check):
        mem.profile.return_value = {"loaded": True, "is_owner_dm": False}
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
        assert await mem.recall("cat", "q")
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


async def test_memory_recall_uses_shared_renderer_off_event_loop(monkeypatch):
    import services.owner_dialogue.memory as memory_module
    from memory.recall_render import RenderedRecallBlock

    results = [{"text": "a memory", "tier": "fact", "entity": "user"}]
    response = SimpleNamespace(json=lambda: {"results": results, "internal": "not prompt text"})
    mem = OwnerMemoryClient()
    mem.request = AsyncMock(return_value=response)
    loop_thread = threading.get_ident()
    calls = []

    def render(received):
        calls.append(received)
        assert threading.get_ident() != loop_thread
        return RenderedRecallBlock(text="bounded recall", kept=1, dropped=0)

    monkeypatch.setattr(memory_module, "render_recall_block", render, raising=False)
    assert await mem.recall("cat", "q") == "bounded recall"
    assert calls == [results]
    mem.request.assert_awaited_once_with("POST", "/query_memory/cat", json={"query": "q"})


async def test_memory_recall_bounds_real_rendered_hits():
    from config import RECALL_RENDER_TOTAL_MAX_TOKENS
    from memory.recall_render import render_recall_block
    from utils.tokenize import count_tokens

    results = [{"text": "important memory " * 2000, "tier": "fact", "entity": "user"}
               for _ in range(40)]
    mem = OwnerMemoryClient()
    mem.request = AsyncMock(return_value=SimpleNamespace(
        json=lambda: {"results": results, "internal": "must-not-reach-model"}))
    rendered = await mem.recall("cat", "q")
    expected = await asyncio.to_thread(render_recall_block, results)
    assert rendered == expected.text
    assert 0 < count_tokens(rendered) <= RECALL_RENDER_TOTAL_MAX_TOKENS
    assert expected.dropped > 0
    assert "important memory" in rendered
    assert "must-not-reach-model" not in rendered


@pytest.mark.parametrize("payload", [
    {}, {"results": []}, {"results": None},
    pytest.param(
        {"results": [], "error_code": "hybrid_recall_failed"},
        id="server-soft-failure",
    ),
])
@pytest.mark.parametrize("language", ["en", "zh", "zh-TW", "ja", "ko", "ru", "es", "pt"])
async def test_memory_recall_empty_results(payload, language, monkeypatch):
    from config.prompts.prompts_memory import RECALL_MEMORY_TOOL_NO_RESULT
    monkeypatch.setattr("config._runtime.resolve_global_language", lambda: language)
    mem = OwnerMemoryClient()
    mem.request = AsyncMock(return_value=SimpleNamespace(json=lambda: payload))
    assert await mem.recall("cat", "q") == RECALL_MEMORY_TOOL_NO_RESULT[language]


@pytest.mark.parametrize("identity", ["internal", "local", None])
async def test_dm_attestation_write_policy_keeps_internal_auth(monkeypatch, identity):
    from fastapi import HTTPException, Request
    from app.memory_server import trust_identity_routes as routes
    from app.memory_server.lifecycle_gate import CharacterWriteMode, get_route_write_policy
    from utils import instance_access

    route = next(route for route in routes.app.routes
                 if getattr(route, "path", None) == "/internal/identity/owner/attest-dm")
    policy = get_route_write_policy(route)
    assert policy is not None
    assert policy.mode is CharacterWriteMode.EXEMPT
    assert policy.reason == "global trust/identity store; isolated from character memory"
    monkeypatch.setattr(instance_access, "instance_key", lambda: "test-key")
    monkeypatch.setattr(instance_access, "_internal_service_identity", lambda *_: identity)
    monkeypatch.setattr(routes, "_require_loaded_identity_pool", lambda: None)
    bind = AsyncMock(return_value={"persisted": True, "is_owner_dm": True})
    monkeypatch.setattr(trust_store, "abind_dm_owner_account", bind)
    request = Request({"type": "http", "method": "POST", "path": route.path, "headers": []})
    payload = routes.OwnerUnbindRequest(account_id="example:owner")
    if identity == "internal":
        assert await route.endpoint(request, payload) == bind.return_value
        bind.assert_awaited_once_with("example:owner")
    else:
        with pytest.raises(HTTPException) as exc:
            await route.endpoint(request, payload)
        assert exc.value.status_code == 403
        assert exc.value.detail == "internal_service_required"
        bind.assert_not_awaited()


@pytest.fixture
def identity_pool(tmp_path, monkeypatch):
    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "identity.json"))
    trust_store.reset_for_tests()
    yield tmp_path / "identity.json"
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
    assert snap.is_owner_dm_account("example:ordinary")
    assert not snap.is_owner_account("example:ordinary")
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


@pytest.mark.parametrize("language,owner_label", [("zh-CN", "宿主"), ("zh-TW", "宿主"), ("en", "the owner")])
async def test_character_template_resolves_names_without_owner_profile(language, owner_label, monkeypatch):
    from utils.dialogue_persona import configured_character_persona
    import utils.config_manager as config
    manager = SimpleNamespace(aget_dialogue_character_persona=AsyncMock(
        return_value=('{LANLAN_NAME} speaks to {MASTER_NAME}; literal {"example": 1}', '')))
    monkeypatch.setattr(config, "get_config_manager", lambda **kwargs: manager)
    prompt = await configured_character_persona("TestCat", language=language)
    assert f"TestCat speaks to {owner_label}" in prompt
    assert "{LANLAN_NAME}" not in prompt and "{MASTER_NAME}" not in prompt
    assert '{"example": 1}' in prompt
    assert "主人" not in prompt


def test_recall_tool_uses_the_neutral_host_label():
    from services.owner_dialogue.generation import _RECALL
    assert "主人" not in str(_RECALL)


@pytest.mark.parametrize("language", ["es", "pt"])
@pytest.mark.parametrize("gender", ["female", "male"])
async def test_configured_persona_uses_requested_character_gender(language, gender, monkeypatch):
    from config.prompts import _gender
    from config.prompts.prompts_sys import SESSION_INIT_PROMPT
    import utils.config_manager as config
    from utils.dialogue_persona import configured_character_persona

    selected_gender = "female" if gender == "male" else "male"
    monkeypatch.setattr(_gender, "_recorded", (
        {"Selected": selected_gender, "Requested": gender}, "Selected",
    ))
    card = 'literal ⟦she|he⟧ / {"key": 1}'
    manager = SimpleNamespace(aget_dialogue_character_persona=AsyncMock(return_value=(card, gender)))
    monkeypatch.setattr(config, "get_config_manager", lambda **kwargs: manager)
    with _gender.prompt_character("Selected"):
        prompt = await configured_character_persona("Requested", language=language)
        assert _gender.current_prompt_gender() == selected_gender
    expected = _gender.gendered(SESSION_INIT_PROMPT[language], gender).format(name="Requested")
    assert prompt == expected + card + PLATFORM_DIALOGUE_BOUNDARY
    assert expected != _gender.gendered(SESSION_INIT_PROMPT[language], selected_gender).format(name="Requested")
    manager.aget_dialogue_character_persona.assert_awaited_once_with("Requested")


async def test_configured_persona_restores_character_context_after_render_error(monkeypatch):
    from config.prompts import _gender
    import utils.config_manager as config
    from utils import dialogue_persona

    monkeypatch.setattr(_gender, "_recorded", ({"Selected": "female", "Requested": "male"}, "Selected"))
    manager = SimpleNamespace(aget_dialogue_character_persona=AsyncMock(return_value=("card", "male")))
    monkeypatch.setattr(config, "get_config_manager", lambda **kwargs: manager)

    def fail_render(*args, **kwargs):
        assert _gender.current_prompt_gender() == "male"
        raise ValueError("render_failed")

    monkeypatch.setattr(dialogue_persona, "build_character_dialogue_prompt", fail_render)
    with _gender.prompt_character("Selected"):
        with pytest.raises(ValueError, match="render_failed"):
            await dialogue_persona.configured_character_persona("Requested", language="es")
        assert _gender.current_prompt_gender() == "female"


@pytest.mark.parametrize("actor_scope", [None, "unknown", "per_conversation", "global"])
@pytest.mark.parametrize("scope_fields,global_owner,dm_owner", [
    ({}, True, True),
    ({"owner_scope": "global"}, True, True),
    ({"owner_scope": "dm_only"}, False, True),
    *[({"owner_scope": invalid}, False, False) for invalid in (
        [], {}, ["global"], {"scope": "global"}, None, True, 0, "", "DM_ONLY", "unknown",
    )],
])
async def test_owner_scope_normalization_is_tolerant_and_fail_closed(
    identity_pool, scope_fields, global_owner, dm_owner, actor_scope,
):
    from memory.identity import normalize_account_record

    raw = {"message_count": 7, "adjustment": 0.125, **scope_fields}
    record = normalize_account_record("qq:owner", raw)
    assert record["message_count"] == 7
    assert record["adjustment"] == 0.125
    assert ("owner_scope" in record) == ("owner_scope" in scope_fields)
    assert normalize_account_record("qq:owner", record) == record

    await trust_store.aload_pool()
    if actor_scope is not None:
        await trust_store.adeclare_platform_identity_scope(
            "qq", channel="onebot", actor_scope=actor_scope,
            conversation_scope="global", asserted_by="test",
        )
    await trust_store.abind_owner_account("qq:owner")
    other_entity = await trust_store.aensure_account("qq:other")
    stored = json.loads(identity_pool.read_text(encoding="utf-8"))
    owner = stored["entities"][stored["owner_entity_id"]]
    owner["accounts"]["qq:owner"] = raw
    identity_pool.write_text(json.dumps(stored), encoding="utf-8")

    # Invalid fields neither poison the pool nor become missing legacy scopes.
    # Exercise a subsequent write and reload too, not just the in-memory verdict.
    for _ in range(2):
        trust_store.reset_for_tests()
        await trust_store.aload_pool()
        snap = trust_store.trust_snapshot()
        assert snap.loaded
        assert snap.is_owner_account("qq:owner") is (global_owner and actor_scope == "global")
        assert snap.is_owner_dm_account("qq:owner") is dm_owner
        assert snap.entity_of("qq:other") == other_entity
        assert snap.trust_inputs("qq:owner") == (0.125, 7)
        assert await trust_store.aensure_account("qq:new")


@pytest.mark.parametrize("card_length", [12, 32000, 64000])
async def test_persona_budget_preserves_complete_external_boundary(card_length):
    from config import platform_settings as limits
    from config.prompts.character_dialogue import (
        PLATFORM_DIALOGUE_BOUNDARY, build_character_dialogue_prompt,
    )

    persona = build_character_dialogue_prompt("cat", "x" * card_length)
    generate = AsyncMock(return_value="reply")
    engine = dialogue(memory(), generate)
    engine.persona = AsyncMock(return_value=persona)
    await engine.reply(OwnerRequest("cat", "example:owner", "hello"))
    sent = generate.await_args.args[1][0]["content"]
    assert len(sent) <= limits.DIALOGUE_MAX_CONTEXT_CHARS
    assert sent.endswith(PLATFORM_DIALOGUE_BOUNDARY)
    assert sent.count(PLATFORM_DIALOGUE_BOUNDARY) == 1
    prefix = persona.removesuffix(PLATFORM_DIALOGUE_BOUNDARY)
    available = limits.DIALOGUE_MAX_CONTEXT_CHARS - len(PLATFORM_DIALOGUE_BOUNDARY)
    assert sent == prefix[:available] + PLATFORM_DIALOGUE_BOUNDARY


@pytest.mark.parametrize("budget_delta", [-1, 0, 1])
def test_persona_boundary_budget_edge_cases(budget_delta):
    from utils.dialogue_persona import bounded_platform_persona

    budget = len(PLATFORM_DIALOGUE_BOUNDARY) + budget_delta
    if budget_delta < 0:
        with pytest.raises(ValueError, match="dialogue_persona_budget_too_small"):
            bounded_platform_persona("persona", budget)
    else:
        assert bounded_platform_persona("persona", budget) == (
            "persona"[:budget_delta] + PLATFORM_DIALOGUE_BOUNDARY
        )


async def declare_global_platform():
    await trust_store.adeclare_platform_identity_scope(
        "example", channel="test", actor_scope="global",
        conversation_scope="global", asserted_by="test",
    )


def stored_owner_account(path, account="example:owner"):
    pool = json.loads(path.read_text(encoding="utf-8"))
    return pool["entities"][pool["owner_entity_id"]]["accounts"][account]


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("actor_scope", [None, "unknown", "per_conversation", "global"])
async def test_dm_attestation_preserves_global_grant_and_audit(identity_pool, legacy, actor_scope):
    await trust_store.aload_pool()
    if actor_scope is not None:
        await trust_store.adeclare_platform_identity_scope(
            "example", channel="test", actor_scope=actor_scope,
            conversation_scope="global", asserted_by="test",
        )
    await trust_store.abind_owner_account("example:owner", bound_by="user_ui")
    pool = json.loads(identity_pool.read_text(encoding="utf-8"))
    record = pool["entities"][pool["owner_entity_id"]]["accounts"]["example:owner"]
    record["bound_at"] = "2020-01-01T00:00:00+00:00"
    if legacy:
        record.pop("owner_scope")
    identity_pool.write_text(json.dumps(pool), encoding="utf-8")
    before = dict(record)
    trust_store.reset_for_tests()
    await trust_store.aload_pool()

    for _ in range(2):
        result = await trust_store.abind_dm_owner_account("example:owner")
        assert result["persisted"] and result["is_owner_dm"]
        assert result["is_owner"] is (actor_scope == "global")
        assert result["changed"] is False
        assert result["bound_by"] == "user_ui"
        assert stored_owner_account(identity_pool) == before
        trust_store.reset_for_tests()
        await trust_store.aload_pool()
        snap = trust_store.trust_snapshot()
        assert snap.is_owner_account("example:owner") is (actor_scope == "global")
        assert snap.is_owner_dm_account("example:owner")


@pytest.mark.parametrize("invalid", [None, [], {}, "unknown"])
async def test_dm_attestation_does_not_treat_invalid_scope_as_legacy_global(identity_pool, invalid):
    await trust_store.aload_pool()
    await declare_global_platform()
    await trust_store.abind_owner_account("example:owner")
    pool = json.loads(identity_pool.read_text(encoding="utf-8"))
    pool["entities"][pool["owner_entity_id"]]["accounts"]["example:owner"]["owner_scope"] = invalid
    identity_pool.write_text(json.dumps(pool), encoding="utf-8")
    trust_store.reset_for_tests()
    await trust_store.aload_pool()
    result = await trust_store.abind_dm_owner_account("example:owner")
    assert result["persisted"] and result["is_owner_dm"] and not result["is_owner"]
    assert stored_owner_account(identity_pool)["owner_scope"] == "dm_only"


async def test_service_provenance_pairing_refusal_and_explicit_ui_promotion(identity_pool):
    await trust_store.aload_pool()
    await declare_global_platform()
    result = await trust_store.abind_dm_owner_account("example:owner")
    assert result["persisted"] and result["is_owner_dm"] and not result["is_owner"]
    before = stored_owner_account(identity_pool)
    assert before["bound_by"] == "service_dm_attest"
    assert before["owner_scope"] == "dm_only"
    with pytest.raises(trust_store.TrustIdentityError, match="user_ui") as error:
        await trust_store.abind_owner_account("example:owner", bound_by="user_pairing_code")
    assert error.value.status_code == 409
    assert stored_owner_account(identity_pool) == before
    result = await trust_store.abind_owner_account("example:owner", bound_by="user_ui")
    assert result["persisted"] and result["is_owner"]
    assert stored_owner_account(identity_pool)["bound_by"] == "user_ui"
    trust_store.reset_for_tests()
    await trust_store.aload_pool()
    assert trust_store.trust_snapshot().is_owner_account("example:owner")


async def test_human_owner_binding_cannot_claim_service_provenance(identity_pool):
    await trust_store.aload_pool()
    with pytest.raises(trust_store.TrustIdentityError, match="invalid bound_by"):
        await trust_store.abind_owner_account("example:owner", bound_by="service_dm_attest")
    assert not trust_store.trust_snapshot().is_owner_dm_account("example:owner")


async def test_fresh_manual_pairing_still_grants_global(identity_pool):
    await trust_store.aload_pool()
    await declare_global_platform()
    result = await trust_store.abind_owner_account("example:owner", bound_by="user_pairing_code")
    assert result["persisted"] and result["is_owner"]
    assert stored_owner_account(identity_pool)["bound_by"] == "user_pairing_code"


@pytest.mark.parametrize("owner_kind", ["dm", "global"])
@pytest.mark.parametrize("operation", ["new_bind", "existing_bind", "merge_forward", "merge_reverse"])
@pytest.mark.parametrize("owner_older", [False, True])
async def test_identity_links_do_not_grant_owner_permission(
    identity_pool, owner_kind, operation, owner_older,
):
    await trust_store.aload_pool()
    await declare_global_platform()
    other = None
    if not owner_older and operation != "new_bind":
        other = await trust_store.aensure_account("example:other")
    bind = trust_store.abind_dm_owner_account if owner_kind == "dm" else trust_store.abind_owner_account
    result = await bind("example:owner")
    owner = result["owner_entity_id"]
    before = stored_owner_account(identity_pool)
    if owner_older and operation != "new_bind":
        other = await trust_store.aensure_account("example:other")
    if operation.endswith("bind"):
        await trust_store.abind_account("example:other", owner, bound_by="user_ui")
    elif operation == "merge_forward":
        await trust_store.amerge_entities(owner, other)
    else:
        await trust_store.amerge_entities(other, owner)
    for _ in range(2):
        snap = trust_store.trust_snapshot()
        assert snap.entity_of("example:owner") == snap.entity_of("example:other")
        assert snap.is_owner_dm_account("example:owner")
        assert snap.is_owner_account("example:owner") is (owner_kind == "global")
        assert not snap.is_owner_account("example:other")
        assert not snap.is_owner_dm_account("example:other")
        assert stored_owner_account(identity_pool, "example:other")["owner_scope"] is None
        assert stored_owner_account(identity_pool) == before
        trust_store.reset_for_tests()
        await trust_store.aload_pool()
    # Only a targeted owner-binding action grants the incoming account authority.
    result = await trust_store.abind_owner_account("example:other", bound_by="user_ui")
    assert result["is_owner"]


async def test_long_memory_context_keeps_latest_tail():
    from config import platform_settings as limits
    mem = memory()
    context = "old persona header" + "x" * limits.DIALOGUE_MAX_CONTEXT_CHARS + "latest conversation"
    mem.context.return_value = context
    generate = AsyncMock(return_value="reply")
    await dialogue(mem, generate).reply(OwnerRequest("cat", "example:owner", "hello"))
    sent = generate.await_args.args[1][1]["content"]
    prefix, retained = sent.split("\n", 1)
    assert prefix
    assert retained == context[-limits.DIALOGUE_MAX_CONTEXT_CHARS:]
    assert retained.endswith("latest conversation")
    assert len(retained) == limits.DIALOGUE_MAX_CONTEXT_CHARS


@pytest.mark.parametrize("actor_scope", [None, "unknown", "per_conversation", "global"])
async def test_ui_promotion_preserves_dm_access(identity_pool, actor_scope):
    await trust_store.aload_pool()
    if actor_scope is not None:
        await trust_store.adeclare_platform_identity_scope(
            "example", channel="test", actor_scope=actor_scope,
            conversation_scope="global", asserted_by="test",
        )
    assert (await trust_store.abind_dm_owner_account("example:owner"))["is_owner_dm"]
    result = await trust_store.abind_owner_account("example:owner", bound_by="user_ui")
    assert result["persisted"] and result["is_owner_dm"]
    assert result["is_owner"] is (actor_scope == "global")
    before = stored_owner_account(identity_pool)
    assert before["owner_scope"] == "global"
    assert before["bound_by"] == "user_ui"
    for _ in range(2):
        trust_store.reset_for_tests()
        await trust_store.aload_pool()
        snap = trust_store.trust_snapshot()
        assert snap.is_owner_dm_account("example:owner")
        assert snap.is_owner_account("example:owner") is (actor_scope == "global")
        assert (await trust_store.abind_dm_owner_account("example:owner"))["is_owner_dm"]
        assert stored_owner_account(identity_pool) == before


@pytest.mark.parametrize("link_first", [False, True])
async def test_first_owner_grant_does_not_authorize_colinked_accounts(identity_pool, link_first):
    await trust_store.aload_pool()
    await declare_global_platform()
    entity = await trust_store.aensure_account("example:owner")
    if link_first:
        await trust_store.abind_account("example:other", entity, bound_by="user_ui")
    assert (await trust_store.abind_owner_account("example:owner"))["is_owner"]
    if not link_first:
        await trust_store.abind_account("example:other", entity, bound_by="user_ui")
    for _ in range(2):
        snap = trust_store.trust_snapshot()
        assert snap.entity_of("example:other") == snap.entity_of("example:owner")
        assert snap.is_owner_account("example:owner")
        assert not snap.is_owner_account("example:other")
        assert not snap.is_owner_dm_account("example:other")
        assert stored_owner_account(identity_pool, "example:other")["owner_scope"] is None
        trust_store.reset_for_tests()
        await trust_store.aload_pool()
    assert (await trust_store.abind_owner_account("example:other"))["is_owner"]


async def test_pairing_cannot_promote_identity_linked_ungranted_account(identity_pool):
    await trust_store.aload_pool()
    await declare_global_platform()
    owner = await trust_store.abind_owner_account("example:owner", bound_by="user_ui")
    await trust_store.abind_account("example:linked", owner["owner_entity_id"], bound_by="user_ui")
    before = identity_pool.read_bytes()
    assert stored_owner_account(identity_pool, "example:linked")["owner_scope"] is None
    for _ in range(2):
        with pytest.raises(trust_store.TrustIdentityError, match="user_ui") as error:
            await trust_store.abind_owner_account("example:linked", bound_by="user_pairing_code")
        assert error.value.status_code == 409
        assert identity_pool.read_bytes() == before
        snap = trust_store.trust_snapshot()
        assert snap.entity_of("example:linked") == snap.entity_of("example:owner")
        assert not snap.is_owner_account("example:linked")
        assert not snap.is_owner_dm_account("example:linked")
        trust_store.reset_for_tests()
        await trust_store.aload_pool()
    # Explicit UI consent still promotes without losing the identity link.
    assert (await trust_store.abind_owner_account("example:linked", bound_by="user_ui"))["is_owner"]


@pytest.mark.parametrize("legacy", [False, True])
async def test_pairing_preserves_existing_global_grant(identity_pool, legacy):
    await trust_store.aload_pool()
    await declare_global_platform()
    await trust_store.abind_owner_account("example:owner", bound_by="user_ui")
    if legacy:
        pool = json.loads(identity_pool.read_text(encoding="utf-8"))
        pool["entities"][pool["owner_entity_id"]]["accounts"]["example:owner"].pop("owner_scope")
        identity_pool.write_text(json.dumps(pool), encoding="utf-8")
        trust_store.reset_for_tests()
        await trust_store.aload_pool()
    entity = trust_store.trust_snapshot().entity_of("example:owner")
    result = await trust_store.abind_owner_account("example:owner", bound_by="user_pairing_code")
    assert result["is_owner"] and result["is_owner_dm"]
    assert result["owner_entity_id"] == entity and result["added_accounts"] == []
    assert stored_owner_account(identity_pool)["owner_scope"] == "global"


@pytest.mark.parametrize("cap", ["characters", "messages", "malformed"])
async def test_history_caps_never_send_a_leading_orphan_answer(cap):
    from services.owner_dialogue.budget import budget_dialogue_messages
    if cap == "characters":
        history = [{"role": role, "content": str(i) + "x" * (size - 1)}
                   for i in range(3) for role, size in (("user", 8000), ("assistant", 4000))]
        expected = history[-4:]
    elif cap == "messages":
        history = [{"role": role, "content": f"turn {i}"}
                   for i in range(11) for role in ("user", "assistant")]
        history.append({"role": "user", "content": "unfinished question"})
        expected = history[-19:]
    else:
        history = [{"role": "assistant", "content": "orphan one"},
                   {"role": "assistant", "content": "orphan two"},
                   {"role": "user", "content": "question"},
                   {"role": "assistant", "content": "answer"}]
        expected = history[-2:]

    async def generate(config, messages, *, recall, check):
        result = budget_dialogue_messages(messages, {}, 131072)
        assert result == messages  # Large-window fast path must already be safe.
        assert result[2:-1] == expected
        return "reply"

    assert await dialogue(memory(), generate).reply(
        OwnerRequest("cat", "example:owner", "hello", tuple(history))) == "reply"


@pytest.mark.parametrize("field,value", [
    ("loaded", False), ("generation", None), ("generation", True),
    ("generation", -1), ("generation", "0"), ("entity_id", None),
    ("incarnation", None), ("incarnation", ""), ("incarnation", " "), ("incarnation", 1),
])
async def test_dialogue_requires_complete_authorization_snapshot(field, value):
    mem = memory()
    mem.profile.return_value = {**mem.profile.return_value, field: value}
    generate = AsyncMock(return_value="reply")
    with pytest.raises(OwnerAccessDenied):
        await dialogue(mem, generate).reply(OwnerRequest("cat", "example:owner", "hello"))
    mem.context.assert_not_awaited()
    generate.assert_not_awaited()


@pytest.mark.parametrize("field,value", [
    ("generation", 1), ("entity_id", "new-owner"), ("incarnation", "account-record-2"),
])
@pytest.mark.parametrize("boundary", ["context", "recall", "generation", "live_check"])
async def test_dialogue_rejects_changed_authorization_snapshot(field, value, boundary):
    mem = memory()
    def replace_snapshot():
        mem.profile.return_value = {**mem.profile.return_value, field: value}

    async def read_context(_):
        replace_snapshot()
        return "saved memory"

    async def read_recall(*_):
        replace_snapshot()
        return "remembered"

    async def generate_reply(config, messages, *, recall, check):
        if boundary == "recall":
            await recall("query")
        else:
            replace_snapshot()
        return "reply"

    generate = AsyncMock(side_effect=generate_reply)
    if boundary == "context":
        mem.context.side_effect = read_context
    if boundary == "recall":
        mem.recall.side_effect = read_recall
    gate = AsyncMock(side_effect=replace_snapshot) if boundary == "live_check" else None
    with pytest.raises(OwnerAccessDenied, match="owner_authorization_changed"):
        await dialogue(mem, generate).reply(
            OwnerRequest("cat", "example:owner", "hello"), live_check=gate)
    if boundary in {"context", "live_check"}:
        generate.assert_not_awaited()
    mem.cache.assert_not_awaited()


async def test_profile_exposes_durable_account_generation(identity_pool):
    await trust_store.aload_pool()
    await trust_store.abind_dm_owner_account("another:anchor")
    await trust_store.abind_dm_owner_account("example:owner")
    before = trust_store.trust_snapshot().profile("example:owner")
    assert before["generation"] == 0
    await trust_store.aunbind_owner_account("example:owner")
    await trust_store.abind_dm_owner_account("example:owner")
    after = trust_store.trust_snapshot().profile("example:owner")
    assert after["is_owner_dm"] is True
    assert after["entity_id"] == before["entity_id"]
    assert after["generation"] > before["generation"]
    assert after["incarnation"] == before["incarnation"]
    assert isinstance(after["incarnation"], str) and after["incarnation"]
    trust_store.reset_for_tests()
    await trust_store.aload_pool()
    assert trust_store.trust_snapshot().profile("example:owner")["generation"] == after["generation"]

    assert trust_store.trust_snapshot().profile("example:owner")["incarnation"] == after["incarnation"]


async def test_recreated_account_has_new_durable_incarnation(identity_pool):
    await trust_store.aload_pool()
    await declare_global_platform()
    await trust_store.abind_dm_owner_account("another:anchor")
    await trust_store.abind_dm_owner_account("example:owner")
    before = trust_store.trust_snapshot().profile("example:owner")
    await trust_store.aunbind_owner_account("example:owner")
    detached = trust_store.trust_snapshot().profile("example:owner")
    await trust_store.aforget_entity(detached["entity_id"])
    await trust_store.abind_owner_account("example:owner", bound_by="user_ui")
    after = trust_store.trust_snapshot().profile("example:owner")
    assert after["is_owner_dm"] is True
    assert after["entity_id"] == before["entity_id"]
    assert after["generation"] == before["generation"] == 0
    assert after["incarnation"] != before["incarnation"]
    trust_store.reset_for_tests()
    await trust_store.aload_pool()
    restored = trust_store.trust_snapshot().profile("example:owner")
    assert restored["incarnation"] == after["incarnation"]
    mem = memory()
    mem.profile.return_value = restored
    assert await dialogue(mem, AsyncMock(return_value="reply")).reply(
        OwnerRequest("cat", "example:owner", "hello")) == "reply"


async def test_legacy_account_incarnation_backfill_is_preserved_on_write(identity_pool):
    await trust_store.aload_pool()
    await trust_store.abind_dm_owner_account("example:owner")
    data = json.loads(identity_pool.read_text(encoding="utf-8"))
    for entity in data["entities"].values():
        for account in entity["accounts"].values():
            account.pop("incarnation", None)
    identity_pool.write_text(json.dumps(data), encoding="utf-8")
    trust_store.reset_for_tests()
    await trust_store.aload_pool()
    before = trust_store.trust_snapshot().profile("example:owner")
    assert before["incarnation"]
    await trust_store.abind_dm_owner_account("another:anchor")
    trust_store.reset_for_tests()
    await trust_store.aload_pool()
    after = trust_store.trust_snapshot().profile("example:owner")
    assert after["incarnation"] == before["incarnation"]
    assert after["is_owner_dm"] is True


@pytest.mark.parametrize("language", ["es", "pt"])
@pytest.mark.parametrize("gender", ["male", "female", ""])
@pytest.mark.parametrize("warm", [False, True])
async def test_persona_reads_durable_gender_without_desktop_initialization(
    tmp_path, monkeypatch, language, gender, warm,
):
    from contextlib import nullcontext
    from config.prompts import _gender
    from config.prompts.prompts_sys import SESSION_INIT_PROMPT
    import utils.config_manager as config
    from utils.config_manager import characters
    from utils.config_manager.reserved_schema import CHARACTER_ID_PREFIX
    from utils.dialogue_persona import configured_character_persona

    recorded = ({"Requested": "female" if gender == "male" else "male"}, "Requested") if warm else ({}, "")
    monkeypatch.setattr(_gender, "_recorded", recorded)
    card_text = 'literal ⟦she|he⟧ / {"key": 1}'
    path = tmp_path / "characters.json"
    path.write_text(json.dumps({"当前猫娘": "Requested", "猫娘": {"Requested": {
        "性别": {"male": "男", "female": "女", "": "custom"}[gender],
        "_reserved": {"character_id": CHARACTER_ID_PREFIX + "1" * 32, "system_prompt": card_text},
    }}}), encoding="utf-8")
    original = path.read_bytes()
    reads = []

    class Manager(characters.CharactersMixin):
        def get_config_path(self, filename):
            assert filename == "characters.json"
            return path

        get_runtime_config_path = get_config_path

        def _load_page_character_registry(self, name, **kwargs):
            reads.append(threading.get_ident())
            return super()._load_page_character_registry(name, **kwargs)

        def load_characters(self, **kwargs):
            pytest.fail("Read-only persona must not migrate configuration")

        def save_characters(self, *args, **kwargs):
            pytest.fail("Read-only persona must not save configuration")

    manager = Manager()
    monkeypatch.setattr(characters, "get_mutation_service", lambda _: SimpleNamespace(
        characters_reload_lock=nullcontext))

    def get_manager(*, migrate):
        assert migrate is False
        return manager

    monkeypatch.setattr(config, "get_config_manager", get_manager)
    result = await configured_character_persona("Requested", language=language)
    expected = _gender.gendered(SESSION_INIT_PROMPT[language], gender).format(name="Requested")
    assert result == expected + card_text + PLATFORM_DIALOGUE_BOUNDARY
    assert len(reads) == 1
    assert reads[0] != threading.get_ident()
    assert _gender._recorded is recorded
    assert path.read_bytes() == original
    assert manager.get_dialogue_character_prompt("Requested") == card_text
    assert await manager.aget_dialogue_character_prompt("Requested") == card_text
    assert path.read_bytes() == original


@pytest.mark.parametrize("invalid", ["missing_id", "invalid_id", "duplicate_id", "nonruntime_path"])
def test_persona_fails_closed_without_migrating_registry(tmp_path, monkeypatch, invalid):
    from contextlib import nullcontext
    from utils.config_manager import characters
    from utils.config_manager.reserved_schema import CHARACTER_ID_PREFIX

    card = {"_reserved": {"character_id": CHARACTER_ID_PREFIX + "1" * 32,
                          "system_prompt": "persona"}}
    profiles = {"Requested": card}
    if invalid == "missing_id":
        card["_reserved"].pop("character_id")
    elif invalid == "invalid_id":
        card["_reserved"]["character_id"] = "invalid"
    elif invalid == "duplicate_id":
        profiles["Other"] = card
    path = tmp_path / "characters.json"
    path.write_text(json.dumps({"当前猫娘": "Requested", "猫娘": profiles}), encoding="utf-8")
    original = path.read_bytes()

    class Manager(characters.CharactersMixin):
        def get_config_path(self, filename):
            return path

        def get_runtime_config_path(self, filename):
            return tmp_path / "runtime.json" if invalid == "nonruntime_path" else path

        def load_characters(self, **kwargs):
            pytest.fail("Read-only persona must not migrate configuration")

        def save_characters(self, *args, **kwargs):
            pytest.fail("Read-only persona must not save configuration")

    monkeypatch.setattr(characters, "get_mutation_service", lambda _: SimpleNamespace(
        characters_reload_lock=nullcontext))
    with pytest.raises(ValueError, match="character_config_not_authoritative"):
        Manager().get_dialogue_character_persona("Requested")
    assert path.read_bytes() == original


async def test_memory_recall_request_failure_is_not_reported_as_no_results():
    mem = OwnerMemoryClient()
    mem.request = AsyncMock(side_effect=RuntimeError("memory unavailable"))
    with pytest.raises(RuntimeError, match="memory unavailable"):
        await mem.recall("cat", "q")
