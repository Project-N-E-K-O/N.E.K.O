"""Real native adapter admission/outbox, with the Main HTTP boundary stubbed."""
import json
from unittest.mock import AsyncMock

import pytest

from nekopower.host.channel import DialogueTurnResult
from tests.unit.nekopower.test_platform_owner_memory import setup, send

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.mark.parametrize("platform", ["qq_official", "second_platform"])
async def test_native_owner_goes_to_core_and_uses_existing_owner_only_outbox(tmp_path, platform):
    async with setup(tmp_path, platform=platform) as (host, memory, source):
        core = AsyncMock(return_value=DialogueTurnResult(
            ok=True, fallback=False, text="same desktop reply", tool_used=True, session_id="core:Neko"))
        host.channel_adapter._owner_core_turn = core
        legacy = AsyncMock(side_effect=AssertionError("must not generate in legacy executor"))
        host.channels.run_dialogue_turn = legacy
        await send(host, source, 1)
        core.assert_awaited_once()
        legacy.assert_not_awaited()
        assert core.await_args.kwargs["character"] == "Neko"
        assert core.await_args.kwargs["sender_id"] == "owner"
        rows = await host.ledger.run(lambda conn: conn.execute("SELECT payload_json FROM channel_outbox").fetchall())
        assert len(rows) == 1
        payload = json.loads(rows[0]["payload_json"])
        assert payload["owner_only"] is True
        assert payload["text"] == "same desktop reply"


@pytest.mark.parametrize("chat_type,owner", [("group", True), ("dm", False)])
async def test_group_and_nonowner_stay_scoped(tmp_path, chat_type, owner):
    async with setup(tmp_path) as (host, memory, source):
        memory.owner = owner
        core = AsyncMock()
        host.channel_adapter._owner_core_turn = core
        host.channels.run_dialogue_turn = AsyncMock(return_value=DialogueTurnResult(ok=True, fallback=False, text="scoped"))
        await send(host, source, 2, chat_type=chat_type)
        core.assert_not_awaited()


async def test_failed_core_never_falls_back_to_second_generation(tmp_path):
    async with setup(tmp_path) as (host, memory, source):
        host.channel_adapter._owner_core_turn = AsyncMock(return_value=DialogueTurnResult(
            ok=False, fallback=False, tool_used=True, reason="core_delivery_unknown"))
        host.channels.run_dialogue_turn = AsyncMock()
        await send(host, source, 3)
        host.channels.run_dialogue_turn.assert_not_awaited()
        assert host.channel_adapter._owner_core_turn.await_count == 1


async def test_native_core_batch_splits_at_character_limit_without_losing_overflow():
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    rows = [{"id": i, "event_id": f"M{i}", "sender_id": "owner", "plugin_id": "@host:qq_official",
             "platform": "qq_official", "chat_type": "dm", "text": "a" * 4000} for i in range(5)]
    first, remaining = ExternalChannelAdapter._split_fitting_batch(rows, max_tokens=100000)
    assert len(first) == 3 and len(remaining) == 2
    assert first + remaining == rows


async def test_recovered_native_claim_keeps_request_identity_apart_from_new_pending(tmp_path, monkeypatch):
    import time
    import httpx
    from types import SimpleNamespace
    from nekopower.host import platform_core_client as client
    from tests.unit.nekopower.messenger_dispatch_helpers import store_message
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        slug = "native-restart-test"
        base = dict(channel_slug=slug, plugin_id=source.binding_id, platform=source.platform,
                    chat_type="dm", external_chat_id="owner", sender_id="owner", lanlan_name="Neko",
                    text="message", created_at=time.time(), trust_tier="T1", is_owner=True)
        first = await store_message(host.ledger, **base, external_message_id="m1", status="running",
                                    stage="executing", lease_host="old-host", lease_token="old-lease", attempts=1)
        second = await store_message(host.ledger, **base, external_message_id="m2")
        recovered = (await adapter._claim_next_batch(slug, debounced=True)).claim
        assert recovered.interrupted and recovered.ids == [first]
        assert await host.ledger.run(lambda conn: conn.execute("SELECT status FROM channel_messages WHERE id=?", (second,)).fetchone()[0]) == "pending"
        post = AsyncMock(return_value=httpx.Response(200, json={"ok": True, "started": True, "text": "reply"},
            request=httpx.Request("POST", "http://test")))
        monkeypatch.setattr(client, "get_internal_http_client", lambda: SimpleNamespace(post=post))
        args = dict(character="Neko", platform=source.platform, sender_id="owner", chat_id="owner")
        await client.run_owner_core_turn(**args, batch=[{"id": first, "event_id": f"M{first}", "text": "message"}])
        await client.run_owner_core_turn(**args, batch=recovered.items)
        assert post.call_args_list[0].kwargs["json"]["request_id"] == post.call_args_list[1].kwargs["json"]["request_id"]
        assert post.call_args_list[0].kwargs["json"]["recover_only"] is False
        assert post.call_args_list[1].kwargs["json"]["recover_only"] is True


async def test_qr_only_owner_does_not_receive_governance_tools(tmp_path):
    from tests.unit.nekopower.test_platform_owner_memory import tools_for
    async with setup(tmp_path) as (host, memory, source):
        tools, _, _ = await tools_for(host, source)
        assert "manage_governance" not in tools and "resolve_approval" not in tools


@pytest.mark.parametrize("initial_owner", [True, False])
async def test_unknown_ingress_verdict_is_sealed_on_first_definitive_dispatch(tmp_path, monkeypatch, initial_owner):
    from unittest.mock import Mock
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        kick = adapter._kick_channel
        monkeypatch.setattr(adapter, "_kick_channel", Mock())
        memory.loaded = False
        result = await adapter.handle_platform_inbound(source, {"platform": source.platform, "chat_type": "dm",
            "external_chat_id": "owner", "sender_id": "owner", "external_message_id": "unknown", "text": "I prefer tea"})
        assert result["accepted"]
        row = await host.ledger.run(lambda conn: dict(conn.execute("SELECT * FROM channel_messages WHERE external_message_id='unknown'").fetchone()))
        assert json.loads(row["content_json"])["owner_verification_pending"]
        memory.loaded = True
        memory.owner = initial_owner
        adapter._owner_core_turn = AsyncMock(return_value=DialogueTurnResult(ok=True, fallback=False, text="reply"))
        host.channels.run_dialogue_turn = AsyncMock(return_value=DialogueTurnResult(ok=True, fallback=False, text="reply"))
        kick(row["channel_slug"])
        await adapter.drain_pending_dispatches()
        row = await host.ledger.run(lambda conn: dict(conn.execute("SELECT * FROM channel_messages WHERE external_message_id='unknown'").fetchone()))
        assert row["is_owner"] == int(initial_owner)
        assert row["trust_tier"] == ("T1" if initial_owner else "T2")
        assert not json.loads(row["content_json"]).get("owner_verification_pending")
        if initial_owner:
            sent = adapter._owner_core_turn.await_args.kwargs["batch"][0]
            assert sent["content"] == json.loads(row["content_json"])
            assert sent["trust_tier"] == "T1" and sent["is_owner"]
        else:
            adapter._owner_core_turn.assert_not_awaited()

@pytest.mark.parametrize("change", ["channel", "character", "binding", "owner", "unavailable", "default"])
async def test_owner_core_admission_checks_live_host_policy(tmp_path, change):
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        args = dict(character="Neko", platform=source.platform, sender_id="owner", chat_id="owner")
        assert await adapter.authorize_owner_core(**args) is True
        if change in {"channel", "character", "default"}:
            await adapter.set_channel_policy(platform=source.platform, external_chat_id="owner", chat_type="dm",
                authorized=change != "channel", lanlan_name="Other" if change == "character" else "Neko")
            if change == "default":
                await host.ledger.run(lambda conn: conn.execute("DELETE FROM channel_policies"))
                adapter._default_lanlan_provider = lambda: "Other"
        elif change == "binding":
            await adapter.bind_plugin_platform(source.binding_id, source.platform, enabled=False)
        elif change == "owner":
            memory.owner = False
        else:
            memory.loaded = False
        assert await adapter.authorize_owner_core(**args) is (None if change == "unavailable" else False)


async def test_signed_admission_round_trip_rejects_console_and_wrong_path(tmp_path, monkeypatch):
    import httpx
    from fastapi import FastAPI
    from app.agent_server import api_platform_adapters as routes
    from main_routers import platform_dialogue_router as main_routes
    from main_logic.platform_gateway import OwnerDialogueRequest
    from config import TOOL_SERVER_PORT
    from utils.instance_access import INTERNAL_SERVICE_HEADER, internal_service_proof
    async with setup(tmp_path) as (host, memory, source):
        monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
        monkeypatch.setattr(main_routes, "instance_key", lambda: "test-key")
        app = FastAPI()
        app.include_router(routes.build_platform_internal_router(AsyncMock(return_value=host)))
        body = dict(character="Neko", platform=source.platform, sender_id="owner", chat_id="owner")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url=f"http://127.0.0.1:{TOOL_SERVER_PORT}") as client:
            monkeypatch.setattr(main_routes, "get_internal_http_client", lambda: client)
            assert (await client.post("/internal/platform/authorize", json=body)).status_code == 403
            wrong = internal_service_proof("test-key", "POST", "/other", port=TOOL_SERVER_PORT)
            assert (await client.post("/internal/platform/authorize", json=body,
                                     headers={INTERNAL_SERVICE_HEADER: wrong})).status_code == 403
            request = OwnerDialogueRequest(**body, request_id="request", text="hello")
            assert await main_routes._authorize(request) is True
            await host.channel_adapter.set_channel_policy(platform=source.platform, external_chat_id="owner",
                chat_type="dm", authorized=True, lanlan_name="Other")
            assert await main_routes._authorize(request) is False

@pytest.mark.parametrize("stage", ["default", "trust", "sql", "none"])
async def test_owner_core_authorization_fences_unbind_across_every_await(tmp_path, monkeypatch, stage):
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        if stage == "default":
            await host.ledger.run(lambda c: c.execute("UPDATE channel_policies SET lanlan_name=''"))
        args = dict(character="Neko", platform=source.platform, sender_id="owner", chat_id="owner")
        async def revoke():
            memory.owner = False
            await adapter.expire_outbox_for_owner_unbind(source.platform + ":owner")
        async def default():
            if stage == "default":
                await revoke()
            return "Neko"
        adapter._default_lanlan_provider = default
        original_status = adapter._live_owner_status
        async def status(*args):
            result = await original_status(*args)
            if stage == "trust":
                await revoke()
            return result
        monkeypatch.setattr(adapter, "_live_owner_status", status)
        original_run = host.ledger.run
        async def run(work, *args, **kwargs):
            result = await original_run(work, *args, **kwargs)
            if stage == "sql" and work.__name__ == "work":
                memory.owner = False
                adapter._owner_unbind_epoch[(source.platform, "owner")] += 1
            return result
        monkeypatch.setattr(host.ledger, "run", run)
        assert await adapter.authorize_owner_core(**args) is (stage == "none")


@pytest.mark.parametrize("retire", [True, False])
async def test_account_replacement_invalidates_pending_and_running_claims(tmp_path, monkeypatch, retire):
    import asyncio
    from unittest.mock import Mock
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        await adapter.set_channel_policy(platform=source.platform, external_chat_id="group", chat_type="group",
            authorized=True, lanlan_name="Neko", respond_mode="mention_only")
        entered, release = asyncio.Event(), asyncio.Event()
        async def generate(**kwargs):
            entered.set()
            await release.wait()
            return DialogueTurnResult(ok=True, fallback=False, text="old account reply")
        host.channels.run_dialogue_turn = AsyncMock(side_effect=generate)
        payload = dict(platform=source.platform, chat_type="group", external_chat_id="group",
                       sender_id="member", text="hello", mentioned=True)
        assert (await adapter.handle_platform_inbound(source, dict(payload, external_message_id="running")))["accepted"]
        await asyncio.wait_for(entered.wait(), 5)
        monkeypatch.setattr(adapter, "_kick_channel", Mock())
        assert (await adapter.handle_platform_inbound(source, dict(payload, external_message_id="pending")))["accepted"]
        await adapter.bind_plugin_platform(source.binding_id, source.platform, enabled=False, retire_inbound=retire)
        await adapter.bind_plugin_platform(source.binding_id, source.platform)
        release.set()
        await adapter.drain_pending_dispatches()
        rows = await host.ledger.run(lambda c: [dict(r) for r in c.execute(
            "SELECT status, outcome, lease_token FROM channel_messages WHERE external_message_id IN ('running','pending')")])
        outbox = await host.ledger.run(lambda c: c.execute("SELECT COUNT(*) FROM channel_outbox").fetchone()[0])
        if retire:
            assert len(rows) == 2 and all(r["status"] == "done" and r["outcome"] == "unauthorized" and not r["lease_token"] for r in rows)
            assert outbox == 0
        else:
            assert outbox > 0


@pytest.mark.parametrize("oversize", [False, True])
async def test_reference_only_client_sends_canonical_words_outside_media_budget(tmp_path, monkeypatch, oversize):
    import httpx
    from types import SimpleNamespace
    from nekopower.host import platform_core_client as client
    from config import nekopower_settings as settings
    post = AsyncMock(return_value=httpx.Response(200, json={"ok": True, "started": True, "text": "reply"},
        request=httpx.Request("POST", "http://test")))
    monkeypatch.setattr(client, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(client.instance_access, "instance_key", lambda: "test-key")
    content = {"text": "Yes, that one", "reference": {"text": "somebody else's words"}}
    if oversize:
        content["attachments"] = [{"type": "image", "url": "https://example.com/image"}]
        monkeypatch.setattr(settings, "PLATFORM_MEDIA_WIRE_CHARS", 1)
    result = await client.run_owner_core_turn(character="Neko", platform="qq_official", sender_id="owner", chat_id="owner",
        batch=[{"id": 1, "text": 'Yes, that one [reference JSON and guidance]', "content": content}])
    assert result.ok
    body = post.call_args.kwargs["json"]
    assert "contents" not in body
    assert body["memory_text"] == "Yes, that one"


@pytest.mark.parametrize("failure,retry", [("pool", True), ("proof", True), ("read", False), ("other403", False), ("server", False)])
async def test_core_http_retry_only_when_definitely_not_started(monkeypatch, failure, retry):
    import httpx
    from types import SimpleNamespace
    from nekopower.host import platform_core_client as client
    if failure in {"pool", "read"}:
        error = httpx.PoolTimeout("busy") if failure == "pool" else httpx.ReadTimeout("unknown")
        post = AsyncMock(side_effect=error)
    else:
        post = AsyncMock(return_value=httpx.Response(500 if failure == "server" else 403,
            json={"detail": "internal_service_required" if failure == "proof" else "other"},
            request=httpx.Request("POST", "http://test")))
    monkeypatch.setattr(client, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(client.instance_access, "instance_key", lambda: "test-key")
    result = await client.run_owner_core_turn(character="Neko", platform="qq_official", sender_id="owner", chat_id="owner",
        batch=[{"id": 1, "text": "hello"}])
    assert not result.ok
    assert result.tool_used is (not retry)
    assert result.reason == ("session_busy" if retry else "core_delivery_unknown")


async def test_oversized_media_metadata_keeps_supplied_speech(monkeypatch):
    import httpx
    from types import SimpleNamespace
    from nekopower.host import platform_core_client as client
    from config import nekopower_settings as settings
    post = AsyncMock(return_value=httpx.Response(200, json={"ok": True, "started": True, "text": "reply"},
        request=httpx.Request("POST", "http://test")))
    monkeypatch.setattr(client, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(client.instance_access, "instance_key", lambda: "test-key")
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_WIRE_CHARS", 1)
    batch = [
        {"id": 1, "text": "rendered speech", "content": {"text": "", "attachments": [{"type": "audio", "transcript": "tea"}]}},
        {"id": 2, "text": "correction", "content": {"text": "coffee", "reference": {"text": "other person's words"}}},
    ]
    result = await client.run_owner_core_turn(character="Neko", platform="qq_official", sender_id="owner", chat_id="owner", batch=batch)
    assert result.ok
    body = post.call_args.kwargs["json"]
    assert "contents" not in body and body["memory_text"] == "tea\ncoffee"
    post.reset_mock()
    monkeypatch.setattr(settings, "PLATFORM_CORE_MAX_TEXT_CHARS", 100)
    batch[0]["content"]["attachments"][0]["transcript"] = "voice" * 100
    result = await client.run_owner_core_turn(character="Neko", platform="qq_official", sender_id="owner", chat_id="owner", batch=batch)
    assert result.reason == "invalid_core_input"
    post.assert_not_awaited()


@pytest.mark.parametrize("retire", [True, False])
async def test_account_replacement_retires_approval_waiters(tmp_path, monkeypatch, retire):
    import time
    from unittest.mock import Mock
    from nekopower.host.inbound_state import resolve_approval_waiters_conn
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        monkeypatch.setattr(adapter, "_kick_channel", Mock())
        await adapter.set_channel_policy(platform=source.platform, external_chat_id="group", chat_type="group",
            authorized=True, lanlan_name="Neko", respond_mode="mention_only")
        result = await adapter.handle_platform_inbound(source, dict(
            platform=source.platform, chat_type="group", external_chat_id="group",
            sender_id="member", text="hello", mentioned=True, external_message_id="approval-waiter"))
        assert result["accepted"]
        await host.ledger.run(lambda c: c.execute(
            "UPDATE channel_messages SET status = 'awaiting_approval', approval_id = 'old-card', "
            "lease_token = 'old-lease' WHERE external_message_id = 'approval-waiter'"))
        await adapter.bind_plugin_platform(source.binding_id, source.platform, enabled=False, retire_inbound=retire)
        await adapter.bind_plugin_platform(source.binding_id, source.platform)
        resumed = await host.ledger.run(lambda c: resolve_approval_waiters_conn(c,
            approval_id="old-card", action_kind="dialogue_turn", decision="approved", now=time.time()))
        row = await host.ledger.run(lambda c: dict(c.execute(
            "SELECT id, status, outcome, lease_token, turn_approved_by FROM channel_messages "
            "WHERE external_message_id = 'approval-waiter'").fetchone()))
        if retire:
            assert resumed == []
            assert row["status"] == "done" and row["outcome"] == "unauthorized"
            assert not row["lease_token"]
        else:
            assert resumed == [row["id"]]
            assert row["status"] == "pending" and row["turn_approved_by"] == "old-card"


@pytest.mark.parametrize("stage", ["initial", "default", "trust", "sql", "error"])
async def test_owner_core_admission_rechecks_live_master_switch(tmp_path, monkeypatch, stage):
    state = {"on": stage != "initial"}
    def enabled():
        if stage == "error":
            raise RuntimeError("switch unavailable")
        return state["on"]
    async with setup(tmp_path, enabled=enabled) as (host, memory, source):
        adapter = host.channel_adapter
        if stage == "default":
            await host.ledger.run(lambda c: c.execute("UPDATE channel_policies SET lanlan_name=''"))
        async def default():
            if stage == "default":
                state["on"] = False
            return "Neko"
        adapter._default_lanlan_provider = default
        original_status = adapter._live_owner_status
        async def status(*args):
            result = await original_status(*args)
            if stage == "trust":
                state["on"] = False
            return result
        monkeypatch.setattr(adapter, "_live_owner_status", status)
        original_run = host.ledger.run
        async def run(work, *args, **kwargs):
            result = await original_run(work, *args, **kwargs)
            if stage == "sql" and work.__name__ == "work":
                state["on"] = False
            return result
        monkeypatch.setattr(host.ledger, "run", run)
        assert await adapter.authorize_owner_core(character="Neko", platform=source.platform,
            sender_id="owner", chat_id="owner") is False


async def test_switch_off_during_media_denies_real_gateway_admission(tmp_path):
    from main_logic.platform_gateway import OwnerDialogueGateway, OwnerDialogueRequest
    from tests.unit.test_platform_core_gateway import Manager
    state = {"on": True}
    async with setup(tmp_path, enabled=lambda: state["on"]) as (host, memory, source):
        manager = Manager()
        async def authorize(req):
            return await host.channel_adapter.authorize_owner_core(character=req.character,
                platform=req.platform, sender_id=req.sender_id, chat_id=req.chat_id)
        async def resolve(*args):
            state["on"] = False
            return {"transcripts": [[]], "media_texts": [""], "guidance": "", "images": []}
        gateway = OwnerDialogueGateway(lambda: {"Neko": manager}, authorize, resolve_media=resolve)
        result = await gateway.submit(OwnerDialogueRequest("Neko", source.platform, "owner", "owner",
            "event", "media", contents=[{"attachments": [{"type": "image"}]}]))
        assert result["reason"] == "owner_not_authorized" and result["started"] is False
        assert manager.calls == 0


@pytest.mark.parametrize("default", ["", None, "Other", "Neko"])
@pytest.mark.parametrize("explicit", [False, True])
async def test_default_lookup_unavailable_is_not_revocation(tmp_path, default, explicit):
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        if not explicit:
            await host.ledger.run(lambda conn: conn.execute("DELETE FROM channel_policies"))
        adapter._default_lanlan_provider = lambda: default
        result = await adapter.authorize_owner_core(character="Neko", platform=source.platform,
                                                    sender_id="owner", chat_id="owner")
        assert result is (True if explicit or default == "Neko" else False if default else None)


async def test_native_ingress_tier_and_media_count_are_batch_boundaries():
    from config import nekopower_settings as settings
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    rows = [{"id": i, "event_id": f"M{i}", "sender_id": "owner", "plugin_id": "@host:qq_official",
             "platform": "qq_official", "chat_type": "dm", "text": "hi", "trust_tier": "T1", "is_owner": True,
             "content": {"text": "hi", "attachments": [{"type": "audio", "url": "voice"}]}} for i in range(33)]
    first, tail = ExternalChannelAdapter._split_fitting_batch(rows, max_tokens=100000)
    limit = settings.PLATFORM_INPUT_MAX_ATTACHMENTS
    assert first == rows[:limit] and tail == rows[limit:]
    # With one attachment in the batch, the independent message-count cap applies.
    rows = [row if i == 0 else {**row, "content": {"text": "hi"}} for i, row in enumerate(rows)]
    first, tail = ExternalChannelAdapter._split_fitting_batch(rows, max_tokens=100000)
    assert len(first) == 32 and tail == rows[32:]
    rows[1] = {**rows[1], "trust_tier": "T2", "is_owner": False}
    first, tail = ExternalChannelAdapter._split_fitting_batch(rows, max_tokens=100000)
    assert first == rows[:1] and tail == rows[1:]


@pytest.mark.parametrize("interrupted", [False, True])
async def test_old_nonowner_input_never_gains_core_and_recovery_never_switches_backend(tmp_path, interrupted):
    import time
    from tests.unit.nekopower.messenger_dispatch_helpers import store_message
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        adapter._owner_core_turn = AsyncMock(return_value=DialogueTurnResult(ok=True, fallback=False, text="core"))
        host.channels.run_dialogue_turn = AsyncMock(return_value=DialogueTurnResult(ok=True, fallback=False, text="scoped"))
        slug = "ingress-recovery"
        mid = await store_message(host.ledger, channel_slug=slug, plugin_id=source.binding_id,
            platform=source.platform, chat_type="dm", external_chat_id="owner", sender_id="owner", lanlan_name="Neko",
            text="voice", created_at=time.time(), trust_tier="T1" if interrupted else "T2", is_owner=interrupted,
            external_message_id="old", status="running" if interrupted else "pending",
            stage="executing" if interrupted else "", lease_host="previous", lease_token="previous-lease", attempts=1)
        if interrupted:
            memory.owner = False
            await host.ledger.run(lambda c: c.execute("UPDATE channel_messages SET execution_backend='core' WHERE id=?", (mid,)))
        claim = (await adapter._claim_next_batch(slug, debounced=True)).claim
        await adapter._process_claim(claim)
        adapter._owner_core_turn.assert_not_awaited()
        if interrupted:
            host.channels.run_dialogue_turn.assert_not_awaited()
        else:
            host.channels.run_dialogue_turn.assert_awaited_once()
            assert host.channels.run_dialogue_turn.await_args.kwargs["owner_private_access"] is False
        row = await host.ledger.run(lambda c: c.execute("SELECT status,execution_backend FROM channel_messages WHERE id=?", (mid,)).fetchone())
        assert row[0] == "done"
        assert row[1] == ("core" if interrupted else "scoped")


@pytest.mark.parametrize("recovered", [True, False])
async def test_unconfigured_native_dm_retries_unavailable_owner_before_storage(tmp_path, monkeypatch, recovered):
    from unittest.mock import Mock
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        await host.ledger.run(lambda conn: conn.execute("DELETE FROM channel_policies"))
        monkeypatch.setattr(adapter, "_kick_channel", Mock())
        monkeypatch.setattr(adapter, "_retry_base_delay", 0)
        verdict = AsyncMock(side_effect=[(False, False), (False, False), (True, True), (True, True)]
                            if recovered else None, return_value=(False, False))
        monkeypatch.setattr(adapter, "_live_owner_status", verdict)
        result = await adapter.handle_platform_inbound(source, {"platform": source.platform, "chat_type": "dm",
            "external_chat_id": "owner", "sender_id": "owner", "external_message_id": "transient", "text": "private"})
        assert result["accepted"] is recovered
        if not recovered:
            assert result["reason"] == "trust_store_unavailable"
        count = await host.ledger.run(lambda c: c.execute("SELECT count(*) FROM channel_messages").fetchone()[0])
        assert count == int(recovered)


async def test_same_lease_core_retry_refreshes_durable_speech_and_backend(tmp_path, monkeypatch):
    from nekopower.host import channel_adapter as module
    monkeypatch.setattr(module, "_SESSION_BUSY_RETRY_SECONDS", 0)
    async with setup(tmp_path) as (host, memory, source):
        calls = 0
        async def core(**kwargs):
            nonlocal calls
            calls += 1
            item = kwargs["batch"][0]
            row = await host.ledger.run(lambda c: c.execute("SELECT execution_backend,content_json FROM channel_messages WHERE id=?", (item["id"],)).fetchone())
            assert row[0] == "core"
            if calls == 1:
                content = json.loads(row[1])
                content["host_audio_transcripts"] = {"0": "durable speech"}
                await host.ledger.run(lambda c: c.execute("UPDATE channel_messages SET content_json=? WHERE id=?", (json.dumps(content), item["id"])))
                return DialogueTurnResult(ok=False, fallback=False, reason="session_busy")
            assert item["content"]["host_audio_transcripts"] == {"0": "durable speech"}
            return DialogueTurnResult(ok=True, fallback=False, text="reply")
        host.channel_adapter._owner_core_turn = core
        await host.channel_adapter.handle_platform_inbound(source, {"platform": source.platform, "chat_type": "dm",
            "external_chat_id": "owner", "sender_id": "owner", "external_message_id": "audio-retry", "text": "caption",
            "attachments": [{"type": "audio", "url": "https://example.com/voice.wav"}]})
        await host.channel_adapter.drain_pending_dispatches()
        assert calls == 2


@pytest.mark.parametrize("backend", ["core", ""])
async def test_interrupted_native_core_recovers_only_with_durable_lane(tmp_path, backend):
    import time
    from tests.unit.nekopower.messenger_dispatch_helpers import store_message
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        adapter._owner_core_turn = AsyncMock(return_value=DialogueTurnResult(ok=True, fallback=False, text="recovered"))
        host.channels.run_dialogue_turn = AsyncMock()
        slug = "core-recovery-lane"
        mid = await store_message(host.ledger, channel_slug=slug, plugin_id=source.binding_id,
            platform=source.platform, chat_type="dm", external_chat_id="owner", sender_id="owner", lanlan_name="Neko",
            text="original", created_at=time.time(), trust_tier="T1", is_owner=True,
            external_message_id="recover", status="running", stage="executing",
            lease_host="previous", lease_token="previous-lease", attempts=1)
        await host.ledger.run(lambda c: c.execute("UPDATE channel_messages SET execution_backend=? WHERE id=?", (backend, mid)))
        claim = (await adapter._claim_next_batch(slug, debounced=True)).claim
        assert claim.interrupted
        await adapter._process_claim(claim)
        host.channels.run_dialogue_turn.assert_not_awaited()
        if backend:
            adapter._owner_core_turn.assert_awaited_once()
            item = adapter._owner_core_turn.await_args.kwargs["batch"][0]
            assert item["interruptions"] > 0 and item["execution_backend"] == "core"
        else:
            adapter._owner_core_turn.assert_not_awaited()
        row = await host.ledger.run(lambda c: c.execute("SELECT status,execution_backend FROM channel_messages WHERE id=?", (mid,)).fetchone())
        assert tuple(row) == ("done", backend)


async def test_explicit_owner_character_never_waits_on_default(tmp_path):
    import asyncio
    async with setup(tmp_path) as (host, memory, source):
        default = AsyncMock(side_effect=lambda: asyncio.Event().wait())
        host.channel_adapter._default_lanlan_provider = default
        result = await asyncio.wait_for(host.channel_adapter.authorize_owner_core(
            character="Neko", platform=source.platform, sender_id="owner", chat_id="owner"), 1)
        assert result is True
        default.assert_not_called()


@pytest.mark.parametrize("inbound_backend,notice_backend", [("scoped", ""), ("scoped", "scoped"), ("", "scoped")])
async def test_recovered_scoped_batch_with_piggyback_notice(tmp_path, inbound_backend, notice_backend):
    import time
    from tests.unit.nekopower.messenger_dispatch_helpers import store_message
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        memory.owner = False
        adapter._owner_core_turn = AsyncMock()
        async def run(**kwargs):
            await kwargs["prompt_builder"]("scoped-session", False)
            return DialogueTurnResult(ok=True, fallback=False, text="recovered scoped reply")
        host.channels.run_dialogue_turn = AsyncMock(side_effect=run)
        slug = "scoped-piggyback-recovery"
        base = dict(channel_slug=slug, plugin_id=source.binding_id, platform=source.platform,
            chat_type="dm", external_chat_id="owner", sender_id="owner", lanlan_name="Neko",
            created_at=time.time(), trust_tier="T2", status="running", stage="executing",
            lease_host="previous", lease_token="same-previous-lease", attempts=1)
        mid = await store_message(host.ledger, **base, external_message_id="incoming", text="hello",
                                  execution_backend=inbound_backend)
        wake = await store_message(host.ledger, **base, external_message_id="notice", text="Permission updated",
                                   direction="system", execution_backend=notice_backend)
        claim = (await adapter._claim_next_batch(slug, debounced=True)).claim
        assert claim.interrupted and {it["id"] for it in claim.items} == {mid, wake}
        await adapter._process_claim(claim)
        adapter._owner_core_turn.assert_not_awaited()
        rows = await host.ledger.run(lambda c: c.execute("SELECT payload_json FROM channel_outbox").fetchall())
        if inbound_backend:
            host.channels.run_dialogue_turn.assert_awaited_once()
            assert len(rows) == 1 and json.loads(rows[0][0])["text"] == "recovered scoped reply"
        else:
            host.channels.run_dialogue_turn.assert_not_awaited()
            assert not rows


async def test_native_stranger_after_trust_retry_still_enters_approval_list(tmp_path, monkeypatch):
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        await host.ledger.run(lambda c: c.execute("DELETE FROM channel_policies"))
        monkeypatch.setattr(adapter, "_retry_base_delay", 0)
        monkeypatch.setattr(adapter, "_live_owner_status", AsyncMock(side_effect=[(False, False), (False, True), (False, True)]))
        result = await adapter.handle_platform_inbound(source, {"platform": source.platform, "chat_type": "dm",
            "external_chat_id": "stranger", "sender_id": "stranger", "external_message_id": "rejected", "text": "private body"})
        assert result == {"accepted": False, "reason": "unauthorized_dm"}
        rows = await host.ledger.run(lambda c: c.execute("SELECT sender_id,reason FROM channel_inbound_rejections").fetchall())
        assert [tuple(row) for row in rows] == [("stranger", "unauthorized_dm")]
        assert await host.ledger.run(lambda c: c.execute("SELECT count(*) FROM channel_messages").fetchone()[0]) == 0


@pytest.mark.parametrize("count", [1, 7])
async def test_scoped_asr_overflow_rejects_only_individual_oversize(tmp_path, monkeypatch, count):
    from unittest.mock import Mock
    from nekopower.host import platform_core_client
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        monkeypatch.setattr(adapter, "_kick_channel", Mock())
        memory.owner = False
        model = AsyncMock(return_value=DialogueTurnResult(ok=True, fallback=False, text="reply"))
        host.channels.run_dialogue_turn = model
        host.channels.capabilities = AsyncMock(return_value={"supports_images": False})
        async def resolve(**kwargs):
            for item in kwargs["batch"]:
                item["media_text"] = "evidence"
                item["speech"] = ["recognized speech " * (2500 if count == 1 else 400)]
            return []
        monkeypatch.setattr(platform_core_client, "resolve_batch_media", resolve)
        for i in range(count):
            result = await adapter.handle_platform_inbound(source, {"platform": source.platform, "chat_type": "group",
                "external_chat_id": "group-room", "sender_id": "owner", "external_message_id": f"voice-{i}",
                "mentioned": True, "text": "", "attachments": [{"type": "audio", "url": "https://example.com/a.wav"}]})
            assert result["accepted"], result
        slug = await host.ledger.run(lambda c: c.execute("SELECT channel_slug FROM channel_messages LIMIT 1").fetchone()[0])
        claim = (await adapter._claim_next_batch(slug, debounced=True)).claim
        assert len(claim.items) == count
        await adapter._process_claim(claim)
        while (next_claim := (await adapter._claim_next_batch(slug, debounced=True)).claim) is not None:
            await adapter._process_claim(next_claim)
        if count == 1:
            model.assert_not_awaited()
        else:
            assert model.await_count == 2
        rows = await host.ledger.run(lambda c: c.execute("SELECT payload_json FROM channel_outbox").fetchall())
        from config.prompts.prompts_platform_input import get_platform_input_too_long_reply
        from utils.language_utils import get_global_language_full
        if count == 1:
            assert len(rows) == 1 and json.loads(rows[0][0])["text"] == get_platform_input_too_long_reply(get_global_language_full())
        else:
            assert len(rows) == 2 and all(json.loads(row[0])["text"] == "reply" for row in rows)
        assert await host.ledger.run(lambda c: c.execute("SELECT count(*) FROM channel_messages WHERE direction='in' AND status='done'").fetchone()[0]) == count
        assert (await adapter._claim_next_batch(slug, debounced=True)).claim is None


async def test_new_piggyback_notice_stamps_scoped_execution_lane(tmp_path):
    import time
    from tests.unit.nekopower.messenger_dispatch_helpers import store_message
    async with setup(tmp_path) as (host, memory, source):
        memory.owner = False
        adapter = host.channel_adapter
        slug = "new-piggyback-lane"
        base = dict(channel_slug=slug, plugin_id=source.binding_id, platform=source.platform,
            chat_type="dm", external_chat_id="owner", sender_id="owner", lanlan_name="Neko",
            created_at=time.time(), trust_tier="T2")
        mid = await store_message(host.ledger, **base, external_message_id="incoming", text="hello")
        wake = await store_message(host.ledger, **base, external_message_id="notice", text="Permission updated", direction="system")
        async def run(**kwargs):
            prompt = await kwargs["prompt_builder"]("scoped-session", False)
            assert "Permission updated" in prompt
            rows = await host.ledger.run(lambda c: c.execute(
                "SELECT execution_backend,lease_token,status FROM channel_messages WHERE id IN (?,?)", (mid, wake)).fetchall())
            assert len(rows) == 2 and len({row[1] for row in rows}) == 1
            assert all(row[0] == "scoped" and row[2] == "running" for row in rows)
            return DialogueTurnResult(ok=True, fallback=False, text="reply")
        host.channels.run_dialogue_turn = AsyncMock(side_effect=run)
        claim = (await adapter._claim_next_batch(slug, debounced=True)).claim
        assert [item["id"] for item in claim.items] == [mid]
        await adapter._process_claim(claim)
        host.channels.run_dialogue_turn.assert_awaited_once()


async def test_only_last_pending_message_has_media_preserves_both_chunks():
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    rows = [{"id": i, "event_id": f"M{i}", "sender_id": "owner", "plugin_id": "@host:qq_official",
             "platform": "qq_official", "chat_type": "dm", "text": "hi", "trust_tier": "T1", "is_owner": True,
             "content": {"text": "hi", "attachments": []}} for i in range(33)]
    rows[-1]["content"]["attachments"] = [{"type": "audio", "url": "voice"}]
    first, tail = ExternalChannelAdapter._split_fitting_batch(rows, max_tokens=100000)
    assert first == rows[:32] and tail == rows[32:]
    second, empty = ExternalChannelAdapter._split_fitting_batch(tail, max_tokens=100000)
    assert first + second == rows and not empty


@pytest.mark.parametrize("core_ok", [False, True])
async def test_core_turn_does_not_taint_existing_scoped_session(tmp_path, monkeypatch, core_ok):
    from tests.unit.nekopower.host_fakes import scripted_runtime
    from tests.unit.nekopower.fakes import ScriptedLLM, finish, say
    from tests.unit.nekopower.test_platform_dialogue_models import MAIN
    from nekopower.host import channel_adapter
    monkeypatch.setattr(channel_adapter, "_SESSION_BUSY_RETRY_SECONDS", 0)
    llm = ScriptedLLM([[say("scoped before"), finish()], [say("scoped after"), finish()]])
    async with setup(tmp_path, character_model_provider=AsyncMock(return_value=MAIN),
                     runtime_factory=scripted_runtime(lambda spec: llm)) as (host, memory, source):
        memory.owner = False
        await send(host, source, 100)
        before = await host.ledger.get_channel_binding("Neko", "ext_qq_official_dm", "owner")
        assert before is not None and not before.memory_policy().get("owner_private_provenance")
        memory.owner = True
        host.channel_adapter._owner_core_turn = AsyncMock(return_value=DialogueTurnResult(
            ok=core_ok, fallback=False, text="private desktop reply" if core_ok else "",
            reason="" if core_ok else "session_busy", session_id="core:Neko" if core_ok else ""))
        await send(host, source, 101)
        after_core = await host.ledger.get_channel_binding("Neko", "ext_qq_official_dm", "owner")
        assert after_core.session_id == before.session_id
        assert not after_core.memory_policy().get("owner_private_provenance")
        if core_ok:
            rows = await host.ledger.run(lambda c: c.execute("SELECT payload_json FROM channel_outbox").fetchall())
            reply = next(json.loads(row[0]) for row in rows if "private desktop reply" in row[0])
            assert reply["owner_only"] is True
        else:
            # Settle the deliberately busy pending input before testing the next independent turn.
            await host.ledger.run(lambda c: c.execute("UPDATE channel_messages SET status='done' WHERE external_message_id='message-101'"))
        memory.owner = False
        await send(host, source, 102)
        after = await host.ledger.get_channel_binding("Neko", "ext_qq_official_dm", "owner")
        assert after.session_id == before.session_id
        assert "scoped before" in str(llm.requests[-1])


async def test_image_only_budget_rejection_does_not_request_voice_recordings(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from config import nekopower_settings as settings
    from nekopower.host import platform_core_client
    from utils import tokenize
    from utils.language_utils import get_global_language_full
    from config.prompts.prompts_platform_input import get_platform_input_too_long_reply
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        monkeypatch.setattr(adapter, "_kick_channel", Mock())
        monkeypatch.setattr(settings, "DIALOGUE_PROMPT_TEXT_MAX_TOKENS", 4000)
        monkeypatch.setattr(tokenize, "count_tokens", lambda text: len(text.encode("utf-8")))
        memory.owner = False
        model = AsyncMock()
        host.channels.run_dialogue_turn = model
        host.channels.capabilities = AsyncMock(return_value={"supports_images": False})
        async def resolve(**kwargs):
            for item in kwargs["batch"]:
                item["media_text"] = "image unavailable"
                item["speech"] = []
            return []
        monkeypatch.setattr(platform_core_client, "resolve_batch_media", resolve)
        result = await adapter.handle_platform_inbound(source, {"platform": source.platform, "chat_type": "group",
            "external_chat_id": "group-room", "sender_id": "owner", "external_message_id": "long-image",
            "mentioned": True, "text": "x" * 4000, "attachments": [{"type": "image", "url": "https://example.com/i.png"}]})
        assert result["accepted"], result
        slug = await host.ledger.run(lambda c: c.execute("SELECT channel_slug FROM channel_messages LIMIT 1").fetchone()[0])
        claim = (await adapter._claim_next_batch(slug, debounced=True)).claim
        await adapter._process_claim(claim)
        model.assert_not_awaited()
        rows = await host.ledger.run(lambda c: c.execute("SELECT payload_json FROM channel_outbox").fetchall())
        assert len(rows) == 1
        assert json.loads(rows[0][0])["text"] == get_platform_input_too_long_reply(get_global_language_full())
        assert "语音" not in get_platform_input_too_long_reply("zh-CN")
        assert "recording" not in get_platform_input_too_long_reply("en")


@pytest.mark.parametrize("boundary", ["six_transcripts", "note_fits", "note_overflows", "canonical_limit"])
async def test_compact_ingress_reaches_core_and_reply_without_losing_words(tmp_path, monkeypatch, boundary):
    from unittest.mock import Mock
    import httpx
    from fastapi import FastAPI
    from config import nekopower_settings as settings
    from config.prompts.prompts_platform_input import PLATFORM_CONTENT_COMPACT_NOTE
    from main_logic.platform_gateway import OwnerDialogueGateway
    from main_logic.platform_turn import current_platform_turn
    from main_routers import platform_dialogue_router as routes
    from nekopower.host import platform_core_client as client
    from tests.unit.test_platform_core_gateway import Manager
    from utils import instance_access
    from utils.platform_media import PlatformMediaResolver

    limit = settings.PLATFORM_CORE_MAX_TEXT_CHARS
    note_size = len(PLATFORM_CONTENT_COMPACT_NOTE) + 1
    word_count = {"six_transcripts": 12005, "note_fits": limit - note_size,
                  "note_overflows": limit - note_size + 1, "canonical_limit": limit}[boundary]
    count = 6 if boundary == "six_transcripts" else 7
    body = "b" * (word_count - 14007) if count == 7 else ""
    attachments = [{"type": "audio", "transcript": str(i) * 2000} for i in range(count)]
    expected = "\n".join(filter(None, [body, *(a["transcript"] for a in attachments)]))
    assert len(expected) == word_count
    monkeypatch.setattr(instance_access, "instance_key", lambda: "test-key")
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    manager = Manager()
    async def reply(message):
        assert message["memory_text"] == expected
        assert message["data"].startswith(expected)
        turn = current_platform_turn(manager)
        await turn.output.send_text({"type": "gemini_response", "request_id": message["request_id"],
                                     "text": "complete reply"})
        await turn.output.send_turn_end({"data": "turn end", "request_id": message["request_id"]})
    manager._process_stream_input = AsyncMock(side_effect=reply)
    resolver = PlatformMediaResolver(AsyncMock(), downloader=AsyncMock())
    gateway = OwnerDialogueGateway(lambda: {"Neko": manager}, AsyncMock(return_value=True),
                                   resolve_media=resolver.resolve)
    gateway.submit = AsyncMock(wraps=gateway.submit)
    app = FastAPI()
    app.include_router(routes.router)
    app.state.platform_dialogue_gateway = gateway
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        monkeypatch.setattr(adapter, "_kick_channel", Mock())
        adapter._owner_core_turn = client.run_owner_core_turn
        result = await adapter.handle_platform_inbound(source, {
            "platform": source.platform, "chat_type": "dm", "external_chat_id": "owner",
            "sender_id": "owner", "external_message_id": "boundary", "text": body,
            "attachments": attachments})
        assert result["accepted"], result
        row = await host.ledger.run(lambda c: c.execute(
            "SELECT channel_slug,text FROM channel_messages WHERE direction='in'").fetchone())
        compact = expected + "\n" + PLATFORM_CONTENT_COMPACT_NOTE
        assert row["text"] == (compact if len(compact) <= limit else expected)
        claim = (await adapter._claim_next_batch(row["channel_slug"], debounced=True)).claim
        assert claim is not None
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as http:
            monkeypatch.setattr(client, "get_internal_http_client", lambda: http)
            await adapter._process_claim(claim)
        gateway.submit.assert_awaited_once()
        wire = gateway.submit.await_args.args[0]
        assert wire.text == row["text"] and len(wire.text) <= limit
        assert wire.memory_text == expected
        manager._process_stream_input.assert_awaited_once()
        resolver.downloader.assert_not_awaited()
        rows = await host.ledger.run(lambda c: c.execute("SELECT payload_json FROM channel_outbox").fetchall())
        assert len(rows) == 1
        assert json.loads(rows[0][0])["text"] == "complete reply"


@pytest.mark.parametrize("completion", ["failed", "release", "delivered"])
@pytest.mark.parametrize("authorized_dm", [False, True])
async def test_owner_unbind_retires_fenced_reply_without_losing_delivery_ack(tmp_path, completion, authorized_dm):
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        adapter._owner_core_turn = AsyncMock(return_value=DialogueTurnResult(
            ok=True, fallback=False, text="old owner reply", tool_used=True))
        if not authorized_dm:
            await host.ledger.run(lambda c: c.execute("DELETE FROM channel_policies"))
        await send(host, source, 1)
        item = (await adapter.pull_outbound(source.binding_id, {"limit": 1}))["items"][0]
        assert (await adapter.begin_outbound_delivery(source.binding_id, item))["ok"]
        memory.owner = False
        assert await adapter.expire_outbox_for_owner_unbind(source.platform + ":owner") == 1
        if completion == "release":
            await adapter.release_outbound_delivery(source.binding_id, item)
        else:
            await adapter.ack_outbound(source.binding_id, {**item, "status": completion, "external_msg_id": "sent"})
        memory.owner = True
        adapter._clock = lambda: 9999999999.0
        assert not (await adapter.pull_outbound(source.binding_id, {"limit": 1}))["items"]
        row = await host.ledger.run(lambda c: dict(c.execute("SELECT * FROM channel_outbox WHERE id=?", (item["outbox_id"],)).fetchone()))
        assert row["status"] == ("delivered" if completion == "delivered" else "unknown_delivery")
        assert row["lease_token"] == ""


async def test_cached_core_collection_reaches_real_outbox_exactly_once(tmp_path, monkeypatch):
    import httpx
    from fastapi import FastAPI
    from main_routers import platform_dialogue_router as routes
    from main_logic.platform_gateway import OwnerDialogueGateway
    from nekopower.host import platform_core_client as client
    from tests.unit.test_platform_core_gateway import Manager
    from utils import instance_access
    monkeypatch.setattr(instance_access, "instance_key", lambda: "test-key")
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    manager = Manager()
    auth = AsyncMock(return_value=True)
    original = manager._process_stream_input
    async def generate(message):
        await original(message)
        auth.return_value = None
    manager._process_stream_input = generate
    gateway = OwnerDialogueGateway(lambda: {"Neko": manager}, auth)
    original_submit = gateway.submit
    requests = []
    async def submit(request):
        requests.append(request)
        if request.collect_only:
            auth.return_value = True
        return await original_submit(request)
    gateway.submit = submit
    app = FastAPI()
    app.include_router(routes.router)
    app.state.platform_dialogue_gateway = gateway
    async with setup(tmp_path) as (host, memory, source):
        host.channel_adapter._owner_core_turn = client.run_owner_core_turn
        host.channels.run_dialogue_turn = AsyncMock()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))) as http:
            monkeypatch.setattr(client, "get_internal_http_client", lambda: http)
            await send(host, source, 1)
        assert manager.calls == 1 and len(requests) == 2
        assert requests[1].collect_only and requests[0].request_id == requests[1].request_id
        host.channels.run_dialogue_turn.assert_not_awaited()
        items = (await host.channel_adapter.pull_outbound(source.binding_id, {"limit": 10}))["items"]
        assert len(items) == 1 and "Remember my favorite drink?" in items[0]["text"]
