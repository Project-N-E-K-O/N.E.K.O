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
