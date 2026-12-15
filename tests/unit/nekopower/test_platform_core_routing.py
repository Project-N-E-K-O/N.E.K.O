"""Real native adapter admission/outbox, with the Main HTTP boundary stubbed."""
import json
from unittest.mock import AsyncMock

import pytest

from nekopower.host.channel import DialogueTurnResult
from tests.unit.nekopower.test_platform_owner_memory import setup, send

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def admission_args(host, source):
    import hashlib
    from tests.unit.nekopower.messenger_dispatch_helpers import store_message
    adapter = host.channel_adapter
    mid = await store_message(host.ledger, channel_slug="admission", plugin_id=source.binding_id,
        platform=source.platform, chat_type="dm", external_chat_id="owner", external_message_id="admission",
        sender_id="owner", text="hello", lanlan_name="Neko", created_at=adapter._clock(),
        status="running", stage="executing", lease_token="admission-lease", lease_host=adapter._host_instance,
        execution_backend="core", next_attempt_at=adapter._clock() + 300, trust_tier="T1", is_owner=True)
    return dict(character="Neko", platform=source.platform, sender_id="owner", chat_id="owner",
                lease_token="admission-lease", request_id=hashlib.sha256(json.dumps([f"M{mid}"],
                ensure_ascii=False, separators=(",", ":")).encode()).hexdigest())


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
        args = dict(character="Neko", platform=source.platform, sender_id="owner", chat_id="owner", lease_token=recovered.lease_token)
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
        args = await admission_args(host, source)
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


@pytest.mark.parametrize("commit", [False, True, "readmit"])
async def test_signed_admission_round_trip_rejects_console_and_wrong_path(tmp_path, monkeypatch, commit):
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
        body = await admission_args(host, source)
        path = "/internal/platform/admit" if commit else "/internal/platform/authorize"
        if commit == "readmit":
            body["confirmed_unstarted"] = True
        check = (main_routes._readmit if commit == "readmit" else
                 main_routes._admit if commit else main_routes._authorize)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url=f"http://127.0.0.1:{TOOL_SERVER_PORT}") as client:
            monkeypatch.setattr(main_routes, "get_internal_http_client", lambda: client)
            assert (await client.post(path, json=body)).status_code == 403
            wrong = internal_service_proof("test-key", "POST", "/other", port=TOOL_SERVER_PORT)
            assert (await client.post(path, json=body,
                                     headers={INTERNAL_SERVICE_HEADER: wrong})).status_code == 403
            request = OwnerDialogueRequest(**{k: v for k, v in body.items() if k != "confirmed_unstarted"}, text="hello")
            assert await check(request) is True
            await host.channel_adapter.set_channel_policy(platform=source.platform, external_chat_id="owner",
                chat_type="dm", authorized=True, lanlan_name="Other")
            assert await check(request) is False

@pytest.mark.parametrize("stage", ["default", "trust", "sql", "none"])
async def test_owner_core_authorization_fences_unbind_across_every_await(tmp_path, monkeypatch, stage):
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        args = await admission_args(host, source)
        if stage == "default":
            await host.ledger.run(lambda c: c.execute("UPDATE channel_policies SET lanlan_name=''"))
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
    assert result.reason == ("session_busy" if retry else "core_result_pending")
    assert (result.core_pending is None) is retry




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
        args = await admission_args(host, source)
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
        assert await adapter.authorize_owner_core(**args) is False




@pytest.mark.parametrize("default", ["", None, "Other", "Neko"])
@pytest.mark.parametrize("explicit", [False, True])
async def test_default_lookup_unavailable_is_not_revocation(tmp_path, default, explicit):
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        args = await admission_args(host, source)
        if not explicit:
            await host.ledger.run(lambda conn: conn.execute("DELETE FROM channel_policies"))
        adapter._default_lanlan_provider = lambda: default
        result = await adapter.authorize_owner_core(**args)
        assert result is (True if explicit or default == "Neko" else False if default else None)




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
            **await admission_args(host, source)), 1)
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
            result = await adapter.release_outbound_delivery(source.binding_id, item)
        else:
            result = await adapter.ack_outbound(source.binding_id, {**item, "status": completion, "external_msg_id": "sent"})
        assert result["ok"] is True
        assert result["changed"] is (completion == "delivered")
        memory.owner = True
        adapter._clock = lambda: 9999999999.0
        assert not (await adapter.pull_outbound(source.binding_id, {"limit": 1}))["items"]
        row = await host.ledger.run(lambda c: dict(c.execute("SELECT * FROM channel_outbox WHERE id=?", (item["outbox_id"],)).fetchone()))
        assert row["status"] == ("delivered" if completion == "delivered" else "unknown_delivery")
        assert row["lease_token"] == ""


async def test_cached_core_collection_reaches_real_outbox_exactly_once(tmp_path, monkeypatch):
    import httpx
    from contextlib import AsyncExitStack
    from fastapi import FastAPI
    from unittest.mock import Mock
    from main_routers import platform_dialogue_router as routes
    from main_logic.platform_gateway import OwnerDialogueGateway
    from nekopower.host import platform_core_client as client
    from tests.unit.test_platform_core_gateway import Manager
    from utils import instance_access
    monkeypatch.setattr(instance_access, "instance_key", lambda: "test-key")
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    monkeypatch.setattr(ExternalChannelAdapter, "_kick_channel", Mock())
    manager = Manager()
    async with AsyncExitStack() as stack:
        host, memory, source = await stack.enter_async_context(setup(tmp_path))
        adapter = host.channel_adapter
        original = manager._process_stream_input
        async def generate(message):
            await original(message)
            memory.loaded = False
        manager._process_stream_input = generate
        async def authorize(request):
            return await adapter.authorize_owner_core(**{key: getattr(request, key) for key in
                ("character", "platform", "sender_id", "chat_id", "lease_token", "request_id")})
        gateway = OwnerDialogueGateway(lambda: {"Neko": manager}, authorize)
        original_submit = gateway.submit
        requests = []
        async def submit(request):
            requests.append(request)
            memory.loaded = not request.collect_only or len(requests) >= 7
            return await original_submit(request)
        gateway.submit = submit
        app = FastAPI()
        app.include_router(routes.router)
        app.state.platform_dialogue_gateway = gateway
        adapter._owner_core_turn = client.run_owner_core_turn
        host.channels.run_dialogue_turn = AsyncMock()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))) as http:
            monkeypatch.setattr(client, "get_internal_http_client", lambda: http)
            await send(host, source, 1)
            slug = await host.ledger.run(lambda c: c.execute("SELECT channel_slug FROM channel_messages WHERE direction='in'").fetchone()[0])
            first = (await adapter._claim_next_batch(slug, debounced=True)).claim
            await adapter._process_claim(first)
            row = await host.ledger.run(lambda c: dict(c.execute("SELECT * FROM channel_messages WHERE direction='in'").fetchone()))
            checkpoint = json.loads(row["core_request_json"])
            assert row["status"] == "pending" and checkpoint["payload"]["request_id"] == requests[0].request_id
            memory.loaded = True
            await send(host, source, 2)  # Must not join the already generated batch.
            for attempt in range(6):
                # Simulate a restarted Host over the durable rows. Main retains its cached result.
                if attempt == 2:
                    await host.shutdown()
                    host, memory, source = await stack.enter_async_context(setup(tmp_path))
                    adapter = host.channel_adapter
                    adapter._owner_core_turn = client.run_owner_core_turn
                    monkeypatch.setattr(adapter, "_kick_channel", Mock())
                    host.channels.run_dialogue_turn = AsyncMock()
                memory.loaded = True
                adapter._clock = lambda due=row["next_attempt_at"]: due + 0.01
                claim = (await adapter._claim_next_batch(row["channel_slug"], debounced=True)).claim
                assert claim.ids == [row["id"]] and claim.items[0]["core_request"] == checkpoint
                await adapter._process_claim(claim)
                row = await host.ledger.run(lambda c: dict(c.execute("SELECT * FROM channel_messages WHERE id=?", (row["id"],)).fetchone()))
                assert row["status"] == ("done" if attempt == 5 else "pending"), (attempt, row["outcome"], len(requests))
        assert manager.calls == 1 and len(requests) == 7
        assert all(r.collect_only and r.request_id == requests[0].request_id for r in requests[1:])
        assert len({r.lease_token for r in requests}) == 7
        host.channels.run_dialogue_turn.assert_not_awaited()
        items = (await adapter.pull_outbound(source.binding_id, {"limit": 10}))["items"]
        assert len(items) == 1 and "Remember my favorite drink?" in items[0]["text"]
        later = await host.ledger.run(lambda c: dict(c.execute("SELECT * FROM channel_messages WHERE external_message_id='message-2'").fetchone()))
        assert later["status"] == "pending" and not json.loads(later["core_request_json"])


@pytest.mark.parametrize("explicit", [False, True])
async def test_second_owner_lookup_unavailable_is_not_quarantined(tmp_path, monkeypatch, explicit):
    from unittest.mock import Mock
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        monkeypatch.setattr(adapter, "_kick_channel", Mock())
        if not explicit:
            await host.ledger.run(lambda c: c.execute("DELETE FROM channel_policies"))
        else:
            await host.ledger.run(lambda c: c.execute("UPDATE channel_policies SET lanlan_name=''"))
        async def default():
            memory.loaded = False
            return "Neko"
        adapter._default_lanlan_provider = default
        payload = dict(platform=source.platform, chat_type="dm", external_chat_id="owner", sender_id="owner",
                       external_message_id="transient-owner", text="private fact", mentioned=True)
        result = await adapter.handle_platform_inbound(source, payload)
        rejected = await host.ledger.run(lambda c: c.execute("SELECT COUNT(*) FROM channel_inbound_rejections").fetchone()[0])
        assert rejected == 0
        if not explicit:
            assert not result["accepted"] and result["reason"] == "trust_store_unavailable"
            assert await host.ledger.run(lambda c: c.execute("SELECT COUNT(*) FROM channel_messages").fetchone()[0]) == 0
            memory.loaded = True
            adapter._default_lanlan_provider = lambda: "Neko"
            assert (await adapter.handle_platform_inbound(source, payload))["accepted"]
        else:
            assert result["accepted"]
            row = await host.ledger.run(lambda c: dict(c.execute("SELECT * FROM channel_messages").fetchone()))
            assert row["trust_tier"] == "T2" and not row["is_owner"]


@pytest.mark.parametrize("invalid", ["retired", "expired", "wrong_request", "wrong_host"])
async def test_core_admission_rejects_stale_lease_after_binding_reenabled(tmp_path, invalid):
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        args = await admission_args(host, source)
        assert await adapter.authorize_owner_core(**args) is True
        if invalid == "retired":
            await adapter.bind_plugin_platform(source.binding_id, source.platform, enabled=False, retire_inbound=True)
            await adapter.bind_plugin_platform(source.binding_id, source.platform)
        elif invalid == "expired":
            await host.ledger.run(lambda c: c.execute("UPDATE channel_messages SET next_attempt_at=0"))
        elif invalid == "wrong_host":
            await host.ledger.run(lambda c: c.execute("UPDATE channel_messages SET lease_host='old-process'"))
        else:
            args["request_id"] = "wrong-request"
        assert await adapter.authorize_owner_core(**args) is False
        from main_logic.platform_gateway import OwnerDialogueGateway, OwnerDialogueRequest
        from tests.unit.test_platform_core_gateway import Manager
        manager = Manager()
        async def authorize(request):
            return await adapter.authorize_owner_core(**args)
        result = await OwnerDialogueGateway(lambda: {"Neko": manager}, authorize).submit(
            OwnerDialogueRequest(**args, text="must not execute"))
        assert result["reason"] == "owner_not_authorized" and manager.calls == 0

@pytest.mark.parametrize('error_type', ['read', 'protocol', 'connect', 'connect_timeout'])
async def test_first_response_loss_preserves_collect_only_request(monkeypatch, error_type):
    import httpx
    from types import SimpleNamespace
    from nekopower.host import platform_core_client as client
    errors = {'read': httpx.ReadTimeout, 'protocol': httpx.RemoteProtocolError,
              'connect': httpx.ConnectError, 'connect_timeout': httpx.ConnectTimeout}
    post = AsyncMock(side_effect=errors[error_type]('lost'))
    monkeypatch.setattr(client, 'get_internal_http_client', lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(client.instance_access, 'instance_key', lambda: 'test-key')
    args = dict(character='Neko', platform='qq_official', sender_id='owner', chat_id='owner')
    result = await client.run_owner_core_turn(**args, batch=[{'id': 1, 'text': 'original'}], lease_token='first')
    first = post.call_args.kwargs['json']
    if error_type.startswith('connect'):
        assert result.reason == 'session_busy' and result.core_pending is None
        return
    assert result.reason == 'core_result_pending' and result.core_pending
    post.side_effect = None
    post.return_value = httpx.Response(200, json={'ok': True, 'started': True, 'text': 'cached'},
                                      request=httpx.Request('POST', 'http://test'))
    collected = await client.run_owner_core_turn(**args, batch=[{'id': 1, 'text': 'changed',
        'core_request': result.core_pending}], lease_token='second')
    second = post.call_args.kwargs['json']
    assert second['text'] == first['text'] == 'original'
    assert second['request_id'] == first['request_id']
    assert second['collect_only'] and second['recover_only'] and second['lease_token'] == 'second'
    assert 'collect_only' not in first and post.await_count == 2
    assert collected.ok and collected.duration_seconds == 0


@pytest.mark.parametrize("completion", ["executed", "unknown", "unstarted"])
async def test_collect_only_ignores_exhausted_generation_budget_and_is_not_charged(tmp_path, monkeypatch, completion):
    import time
    from unittest.mock import Mock
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        monkeypatch.setattr(adapter, '_kick_channel', Mock())
        checkpoint = {'payload': {'text': 'original'}, 'expires_at': time.time() + 300}
        async def invoke(**kwargs):
            if core.await_count <= 2:
                pending = kwargs['batch'][0].get('core_request') or checkpoint
                return DialogueTurnResult(ok=False, fallback=False, tool_used=True, core_pending=pending,
                                          reason='core_result_pending', duration_seconds=1)
            if completion == "executed":
                return DialogueTurnResult(ok=True, fallback=False, tool_used=True, text='cached', duration_seconds=100)
            return DialogueTurnResult(ok=False, fallback=False, tool_used=completion == "unknown",
                                      reason="core_delivery_unknown" if completion == "unknown" else "core_unstarted")
        core = AsyncMock(side_effect=invoke)
        adapter._owner_core_turn = core
        await send(host, source, 1)
        row = await host.ledger.run(lambda c: dict(c.execute("SELECT * FROM channel_messages WHERE direction='in'").fetchone()))
        claim = (await adapter._claim_next_batch(row['channel_slug'], debounced=True)).claim
        await adapter._process_claim(claim)
        row = await host.ledger.run(lambda c: dict(c.execute('SELECT * FROM channel_messages WHERE id=?', (row['id'],)).fetchone()))
        assert row['status'] == 'pending' and row['core_request_json'] != '{}'
        saved = json.loads(row['core_request_json'])
        assert {key: saved[key] for key in checkpoint} == checkpoint
        assert saved['provisional_usage_reference'].startswith('core_pending:')
        before = await host.ledger.run(lambda c: [tuple(r) for r in c.execute('SELECT * FROM budget_usage_ledger ORDER BY rowid')])
        for dimension in ('tokens', 'duration'):
            await host.governance.upsert_budget_rule(scope_kind='all', scope_value='', dimension=dimension,
                period='daily', limit_value=0, created_by='desktop_ui')
        adapter._clock = lambda: row['next_attempt_at'] + .01
        claim = (await adapter._claim_next_batch(row['channel_slug'], debounced=True)).claim
        await adapter._process_claim(claim)
        after = await host.ledger.run(lambda c: [tuple(r) for r in c.execute('SELECT * FROM budget_usage_ledger ORDER BY rowid')])
        assert before and before == after
        assert core.await_count == 2 and core.call_args.kwargs['batch'][0]['core_request'] == saved
        row = await host.ledger.run(lambda c: dict(c.execute('SELECT * FROM channel_messages WHERE id=?', (row['id'],)).fetchone()))
        assert row['status'] == 'pending' and json.loads(row['core_request_json']) == saved
        adapter._clock = lambda: row['next_attempt_at'] + .01
        claim = (await adapter._claim_next_batch(row['channel_slug'], debounced=True)).claim
        await adapter._process_claim(claim)
        after = await host.ledger.run(lambda c: [tuple(r) for r in c.execute('SELECT * FROM budget_usage_ledger ORDER BY rowid')])
        if completion == "unstarted":
            assert not after
        else:
            assert before == after
        assert core.await_count == 3 and core.call_args.kwargs['batch'][0]['core_request'] == saved
        items = (await adapter.pull_outbound(source.binding_id, {'limit': 1}))['items']
        if completion == "executed":
            assert len(items) == 1 and items[0]['text'] == 'cached'
        else:
            assert not items


@pytest.mark.parametrize('retire_first', [False, True])
async def test_core_commit_and_account_retirement_share_one_boundary(tmp_path, monkeypatch, retire_first):
    import asyncio
    from main_logic.platform_turn import OwnerTurnAccess, PlatformTurnOutput, bind_platform_turn, current_platform_turn
    from tests.unit.test_platform_core_gateway import Manager
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        args = await admission_args(host, source)
        assert await adapter.authorize_owner_core(**args)  # Earlier HTTP precheck is insufficient.
        async def retire():
            await adapter.bind_plugin_platform(source.binding_id, source.platform, enabled=False, retire_inbound=True)
            await adapter.bind_plugin_platform(source.binding_id, source.platform)
        committed, release = asyncio.Event(), asyncio.Event()
        async def admit():
            result = await adapter.authorize_owner_core(**args, commit_admission=True)
            committed.set()
            await release.wait()  # Hold the HTTP result while retirement wins/loses.
            return result
        if retire_first:
            await retire()
        manager = Manager()
        async with bind_platform_turn(manager, PlatformTurnOutput('test'), OwnerTurnAccess(), admission=admit):
            turn = current_platform_turn(manager)
            task = asyncio.create_task(turn.admit_dispatch())
            try:
                await asyncio.wait_for(committed.wait(), 2)
                if not retire_first:
                    await retire()
                release.set()
                assert await task is (not retire_first)
            finally:
                release.set()
                await task
        receipts = await host.ledger.run(lambda c: [r[0] for r in c.execute('SELECT core_admission_id FROM channel_messages')])
        assert receipts == ([args['request_id']] if not retire_first else [''])
        assert not await adapter.authorize_owner_core(**args, commit_admission=True)


async def test_core_admission_receipt_is_single_use(tmp_path):
    async with setup(tmp_path) as (host, memory, source):
        args = await admission_args(host, source)
        assert await host.channel_adapter.authorize_owner_core(**args, commit_admission=True)
        assert not await host.channel_adapter.authorize_owner_core(**args, commit_admission=True)
        assert await host.channel_adapter.authorize_owner_core(**args)  # Collection remains possible.

@pytest.mark.parametrize('state', ['bound', 'revoked', 'unavailable', 'group_only', 'different_case'])
async def test_qr_cleanup_fingerprint_requires_current_dm_owner(tmp_path, state):
    import hashlib
    async with setup(tmp_path) as (host, memory, source):
        account = 'qq_official:owner' if state != 'different_case' else 'qq_official:Owner'
        memory.get_owner_identity = AsyncMock(return_value={
            'loaded': state != 'unavailable',
            'accounts': [] if state == 'revoked' else [{'account_id': account,
                'is_owner_dm': state != 'group_only', 'is_owner': False}]})
        digest = hashlib.sha256(b'qq_official:owner').hexdigest()
        assert await host.channel_adapter.qq_qr_owner_binding_confirmed(digest) is (state == 'bound')


@pytest.mark.parametrize("change", ["none", "busy", "new_lease", "retired", "owner_revoked", "channel_revoked", "cache_lost", "cache_lost_timeout"])
async def test_lost_admission_response_recovers_only_proven_unstarted_turn(tmp_path, monkeypatch, change):
    import asyncio
    import httpx
    from dataclasses import replace
    from types import SimpleNamespace
    from fastapi import FastAPI
    from app.agent_server import api_platform_adapters as host_routes
    from main_routers import platform_dialogue_router as main_routes
    from main_logic.platform_gateway import OwnerDialogueGateway, OwnerDialogueRequest
    from main_logic.platform_turn import current_platform_turn
    from tests.unit.test_platform_core_gateway import Manager
    from config import TOOL_SERVER_PORT

    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        args = await admission_args(host, source)
        monkeypatch.setattr(host_routes, "instance_key", lambda: "test-key")
        monkeypatch.setattr(main_routes, "instance_key", lambda: "test-key")
        app = FastAPI()
        app.include_router(host_routes.build_platform_internal_router(AsyncMock(return_value=host)))
        manager = Manager()
        original = manager._process_stream_input

        async def dispatch(message):
            turn = current_platform_turn(manager)
            if not await turn.admit_dispatch():
                turn.output.dispatch_rejected = True
                return
            await original(message)

        manager._process_stream_input = dispatch
        gateway = OwnerDialogueGateway(lambda: {"Neko": manager}, main_routes._authorize,
                                       admit=main_routes._admit, readmit=main_routes._readmit)
        admissions = []
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url=f"http://127.0.0.1:{TOOL_SERVER_PORT}") as client:
            async def post(url, **kwargs):
                response = await client.post(url, **kwargs)
                if url.endswith("/admit"):
                    admissions.append(kwargs["json"])
                    if len(admissions) == 1 or (change == "cache_lost_timeout" and len(admissions) == 3):
                        assert response.json() == {"authorized": len(admissions) == 1}
                        raise httpx.ReadTimeout("response lost after transaction")
                return response

            monkeypatch.setattr(main_routes, "get_internal_http_client", lambda: SimpleNamespace(post=post))
            request = OwnerDialogueRequest(**args, text="hello")
            first = await gateway.submit(request)
            assert first["reason"] == "session_busy" and not first["started"]
            assert manager.calls == 0
            # Receipt alone and collect-only requests must not re-admit anything.
            assert await main_routes._admit(request) is False
            assert not (await gateway.submit(replace(request, collect_only=True)))["started"]
            assert len(admissions) == 2
            if change == "busy":
                manager.input_mode = "audio"
                assert (await gateway.submit(request))["reason"] == "session_busy"
                manager.input_mode = "text"
            elif change == "new_lease":
                await host.ledger.run(lambda c: c.execute(
                    "UPDATE channel_messages SET lease_token='replacement' WHERE lease_token=?", (args["lease_token"],)))
                assert not await adapter.authorize_owner_core(**args, commit_admission=True, confirmed_unstarted=True)
                request = replace(request, lease_token="replacement")
            elif change == "retired":
                await adapter.bind_plugin_platform(source.binding_id, source.platform, enabled=False, retire_inbound=True)
                await adapter.bind_plugin_platform(source.binding_id, source.platform)
            elif change == "owner_revoked":
                memory.owner = False
            elif change == "channel_revoked":
                await adapter.set_channel_policy(platform=source.platform, external_chat_id="owner",
                                                 chat_type="dm", authorized=False, lanlan_name="Neko")
            elif change in {"cache_lost", "cache_lost_timeout"}:
                gateway.entries.clear()
                # Even a fresh non-recover_only request cannot reuse the receipt.
            results = await asyncio.gather(gateway.submit(request), gateway.submit(request))
            if change in {"none", "busy", "new_lease"}:
                assert all(r["ok"] for r in results)
                assert manager.calls == 1
                assert admissions[-1]["confirmed_unstarted"] is True
                assert admissions[-1]["admission_token"] == admissions[0]["admission_token"]
                assert admissions[0]["admission_token"]
                assert sum(bool(p.get("confirmed_unstarted")) for p in admissions) == 1
                assert (await gateway.submit(request))["ok"]  # Cached, never a second dispatch.
                assert manager.calls == 1
            else:
                assert all(not r["ok"] for r in results)
                assert manager.calls == 0
                for _ in range(3):
                    assert not (await gateway.submit(request))["ok"]
                assert manager.calls == 0
                if change == "cache_lost_timeout":
                    assert any(p.get("confirmed_unstarted") for p in admissions)
                    assert admissions[-1]["admission_token"] != admissions[0]["admission_token"]
                else:
                    assert not any(p.get("confirmed_unstarted") for p in admissions)


async def test_readmission_cannot_override_a_different_receipt(tmp_path):
    async with setup(tmp_path) as (host, memory, source):
        args = await admission_args(host, source)
        await host.ledger.run(lambda c: c.execute(
            "UPDATE channel_messages SET core_admission_id='other-request' WHERE lease_token=?", (args["lease_token"],)))
        assert not await host.channel_adapter.authorize_owner_core(
            **args, commit_admission=True, confirmed_unstarted=True)


@pytest.mark.parametrize("token", ["", "wrong", "same"])
async def test_readmission_requires_original_attempt_token(tmp_path, token):
    async with setup(tmp_path) as (host, memory, source):
        args = await admission_args(host, source)
        assert await host.channel_adapter.authorize_owner_core(**args, commit_admission=True, admission_token="same")
        assert (await host.channel_adapter.authorize_owner_core(
            **args, commit_admission=True, confirmed_unstarted=True, admission_token=token)) is (token == "same")


@pytest.mark.parametrize("loss", ["dialogue", "admission"])
@pytest.mark.parametrize("resume", ["normal", "cache_lost", "budget_exhausted", "duration_budget", "partial_expiry", "all_expired", "collect_timeout"])
async def test_unstarted_durable_retry_preserves_batch_and_normal_admission(tmp_path, monkeypatch, loss, resume):
    import asyncio
    import httpx
    from types import SimpleNamespace
    from unittest.mock import Mock
    from main_logic.platform_gateway import OwnerDialogueGateway, OwnerDialogueRequest
    from main_logic.platform_turn import current_platform_turn
    from nekopower.host import platform_core_client as client
    from tests.unit.test_platform_core_gateway import Manager

    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        monkeypatch.setattr(adapter, "_kick_channel", Mock())
        manager = Manager()
        original = manager._process_stream_input
        async def dispatch(message):
            turn = current_platform_turn(manager)
            if not await turn.admit_dispatch():
                turn.output.dispatch_rejected = True
                return
            await original(message)
        manager._process_stream_input = dispatch
        def args(req):
            return dict(character=req.character, platform=req.platform, sender_id=req.sender_id,
                        chat_id=req.chat_id, request_id=req.request_id, lease_token=req.lease_token)
        collection_authorizations = 0
        async def authorize(req):
            nonlocal collection_authorizations
            if req.collect_only:
                collection_authorizations += 1
                if resume == "collect_timeout" and collection_authorizations == 2:
                    return None
            return await adapter.authorize_owner_core(**args(req))
        admissions = []
        async def admit(req, *, readmit=False):
            result = await adapter.authorize_owner_core(**args(req), commit_admission=True,
                confirmed_unstarted=readmit, admission_token=req.admission_token)
            admissions.append((req.request_id, readmit, result))
            if loss == "admission" and len(admissions) == 1:
                assert result
                manager.input_mode = "audio"  # Keep the immediate short retry busy too.
                return None
            return result
        async def readmit(req):
            return await admit(req, readmit=True)
        gateway = OwnerDialogueGateway(lambda: {"Neko": manager}, authorize, admit=admit, readmit=readmit)
        requests = []
        elapsed = [0.0]
        if resume == "duration_budget":
            import time
            monkeypatch.setattr(client, "time", SimpleNamespace(time=time.time, monotonic=lambda: elapsed[0]))
            await host.governance.upsert_budget_rule(scope_kind="all", scope_value="",
                dimension="duration", period="daily", limit_value=1, created_by="desktop_ui")
        async def post(url, *, json, **kwargs):
            requests.append(dict(json))
            result = await gateway.submit(OwnerDialogueRequest(**json))
            if loss == "dialogue" and len(requests) == 1:
                assert result["reason"] == "session_busy"
                elapsed[0] += 2.0
                raise httpx.ReadTimeout("lost response")
            return httpx.Response(200, json=result, request=httpx.Request("POST", url))
        monkeypatch.setattr(client, "get_internal_http_client", lambda: SimpleNamespace(post=post))
        monkeypatch.setattr(client.instance_access, "instance_key", lambda: "test-key")
        adapter._owner_core_turn = client.run_owner_core_turn
        if loss == "dialogue":
            manager.input_mode = "audio"
        await send(host, source, 1)
        await send(host, source, 2)
        async def rows():
            return await host.ledger.run(lambda c: [dict(r) for r in c.execute(
                "SELECT * FROM channel_messages WHERE direction='in' ORDER BY id")])
        initial = await rows()
        slug = initial[0]["channel_slug"]
        if resume == "duration_budget":
            await host.ledger.run(lambda c: host.governance._insert_budget_usage_conn(c,
                channel_slug=slug, actor_key="other", proposed_usage={"duration": .125},
                now=adapter._clock(), reference_id="unrelated"))
        first = (await adapter._claim_next_batch(slug, debounced=True)).claim
        assert first.ids == [r["id"] for r in initial]
        await adapter._process_claim(first)
        pending = await rows()
        assert all(r["status"] == "pending" and r["interruptions"] > 0 for r in pending)
        assert manager.calls == 0
        manager.input_mode = "text"
        if resume in ("partial_expiry", "all_expired"):
            from config import nekopower_settings as settings
            cutoff = pending[0]["next_attempt_at"] + .01 - settings.MESSENGER_OUTBOX_TTL_SECONDS
            await host.ledger.run(lambda c: c.executemany(
                "UPDATE channel_messages SET created_at = ? WHERE id = ?",
                [(cutoff - 1, first.ids[0]),
                 (cutoff - .5 if resume == "all_expired" else cutoff + 60, first.ids[1])]))
            if resume == "all_expired":
                adapter._clock = lambda: pending[0]["next_attempt_at"] + .01
                assert (await adapter._claim_next_batch(slug, debounced=True)).claim is None
                assert all(r["status"] == "done" for r in await rows())
                assert manager.calls == 0
                return
        if loss == "dialogue":
            assert all(r["core_request_json"] != "{}" for r in pending)
            adapter._clock = lambda: pending[0]["next_attempt_at"] + .01
            collection = (await adapter._claim_next_batch(slug, debounced=True)).claim
            assert collection.ids == first.ids
            if resume == "duration_budget":
                charged = await host.ledger.run(lambda c: [dict(r) for r in c.execute(
                    "SELECT * FROM budget_usage_ledger WHERE reference_id LIKE 'core_pending:%'")])
                assert charged and all(r["amount"] == 2.0 for r in charged)
            await adapter._process_claim(collection)
            pending = await rows()
            if resume == "collect_timeout":
                assert all(r["status"] == "pending" and r["core_request_json"] != "{}" for r in pending)
                adapter._clock = lambda: pending[0]["next_attempt_at"] + .01
                collection = (await adapter._claim_next_batch(slug, debounced=True)).claim
                assert collection.ids == first.ids
                await adapter._process_claim(collection)
                pending = await rows()
            if resume == "duration_budget":
                usage = await host.ledger.run(lambda c: [dict(r) for r in c.execute("SELECT * FROM budget_usage_ledger")])
                assert not any(r["reference_id"].startswith("core_pending:") for r in usage)
                assert any(r["reference_id"] == "unrelated" and r["amount"] == .125 for r in usage)
            assert requests[-1]["collect_only"]
            assert all(r["status"] == "pending" and r["core_request_json"] == "{}" for r in pending)
            assert manager.calls == 0
        else:
            assert len(requests) == 2  # Initial attempt plus busy short retry.
            assert all(r["core_admission_id"] == requests[0]["request_id"] for r in pending)
        await send(host, source, 3)  # New arrival must not change the pending request ID.
        if resume == "cache_lost":
            gateway.entries.clear()
        elif resume == "budget_exhausted":
            for dimension in ("tokens", "duration"):
                await host.governance.upsert_budget_rule(scope_kind="all", scope_value="",
                    dimension=dimension, period="daily", limit_value=0, created_by="desktop_ui")
        adapter._clock = lambda: pending[0]["next_attempt_at"] + .01
        recovered = (await adapter._claim_next_batch(slug, debounced=True)).claim
        assert recovered.ids == first.ids
        assert all(not item["core_request"] for item in recovered.items)
        count = len(requests)
        await adapter._process_claim(recovered)
        if resume in ("normal", "duration_budget", "partial_expiry", "collect_timeout"):
            assert requests[-1]["request_id"] == requests[0]["request_id"]
            assert requests[-1]["recover_only"] and not requests[-1].get("collect_only")
            assert requests[-1]["lease_token"] != requests[0]["lease_token"]
            assert manager.calls == 1
            assert admissions[-1][1] is (loss == "admission")
            assert admissions[-1][2] is True
            new = (await adapter._claim_next_batch(slug, debounced=True)).claim
            assert not set(first.ids).intersection(new.ids)
            await adapter._process_claim(new)
            assert manager.calls == 2
            assert len((await adapter.pull_outbound(source.binding_id, {"limit": 10}))["items"]) == 2
        elif resume == "cache_lost":
            assert manager.calls == 0
            assert all(r["outcome"] == "failed:core_delivery_unknown" for r in (await rows())[:2])
        else:
            assert len(requests) == count and manager.calls == 0
