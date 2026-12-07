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
