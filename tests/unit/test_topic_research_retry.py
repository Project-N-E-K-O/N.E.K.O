"""A scheduled delivery retry may prepare an interrupted topic again, not a spent one."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.research.store import ResearchStore
from main_logic.role_runtime.runtime import interrupt
from main_logic.topic.pipeline import TopicHookPool
from tests.unit.test_topic_research_prepared import _candidate, application as application

pytestmark = pytest.mark.asyncio


async def test_user_input_during_cache_lookup_allows_only_the_next_scheduled_attempt(application, monkeypatch):
    managers, path, derive, enrich = application
    enrich.return_value = [{"material_hint": {"summary": "deep"}}]
    trigger = AsyncMock(return_value=False)
    gate = Mock(side_effect=[True, False, True, True, True, True])
    pool = TopicHookPool(signal_store_path=path, delivery_available=gate, topic_trigger=trigger)
    retry = Mock()
    monkeypatch.setattr(pool, "_reschedule_trigger_retry", retry)
    candidate = dict(_candidate(), hook_id="winter", status="pending")
    pool._materials["A"] = [candidate]

    loop = asyncio.get_running_loop()
    reads = []

    def lookup(*args):
        reads.append("lookup")
        if len(reads) == 1:
            loop.call_soon_threadsafe(interrupt, managers["A"])

    monkeypatch.setattr(ResearchStore, "read", lookup)
    await pool._run_trigger_when_available("A", candidate, "en")
    retry.assert_called_once_with("A", candidate, "en")
    trigger.assert_not_awaited()
    derive.assert_not_awaited()
    enrich.assert_not_awaited()
    assert reads == ["lookup"]
    assert candidate["material_hint"] == {"summary": "floor"}

    # A fresh trigger can prepare. A subsequent delivery retry reuses that result.
    await pool._run_trigger_when_available("A", candidate, "en")
    await pool._run_trigger_when_available("A", candidate, "en")
    assert reads == ["lookup", "lookup"]
    derive.assert_awaited_once()
    enrich.assert_awaited_once()
    assert trigger.await_count == 2
    for call in trigger.await_args_list:
        assert call.kwargs["material"]["material_hint"] == {"summary": "deep"}


async def test_delivery_retry_does_not_renew_a_spent_research_deadline(application, monkeypatch):
    _, path, derive, enrich = application
    pool = TopicHookPool(signal_store_path=path)
    prepare = AsyncMock(return_value="timeout")
    monkeypatch.setattr(pool._research, "prepare", prepare)
    candidate = _candidate()
    assert await pool._deepen_material("A", candidate, "en") == "timeout"
    assert await pool._deepen_material("A", candidate, "en") is None
    prepare.assert_awaited_once()
    derive.assert_not_awaited()
    enrich.assert_not_awaited()
    assert candidate["material_hint"] == {"summary": "floor"}
