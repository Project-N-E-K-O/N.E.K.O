"""Research reaches the normal topic callback. Only the model and final ACK are synthetic."""

import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from main_logic.proactive_delivery import DELIVERY_ACK_FUTURE_KEY
from main_logic.research.store import ResearchStore
from main_logic.topic import delivery
from main_logic.topic.pipeline import TopicHookPool
from tests.unit.test_topic_research_prepared import (
    BRIEF, REPORT, _candidate, _role, application as application,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture
def delivery_case(application, monkeypatch):
    managers, path, query, enrich = application
    submitted = asyncio.Queue()
    for mgr in managers.values():
        mgr.submit_proactive_callback = lambda callback, **kw: submitted.put_nowait(callback)
    monkeypatch.setattr(delivery, "_session_manager_getter", managers.get)
    monkeypatch.setattr(delivery, "_topic_proactive_switch_open", lambda _: True)
    store = ResearchStore(path.with_suffix(".research.sqlite3"))
    assert store.save("A", "a" * 32, BRIEF, REPORT, current=lambda: True)
    pool = TopicHookPool(
        signal_store_path=path,
        min_user_turns_for_topic=1,
        topic_trigger=delivery.trigger_topic_hook_once,
        delivery_available=delivery.topic_hook_delivery_available,
    )
    for name in managers:
        pool._materials[name] = [dict(_candidate(), hook_id="winter", status="pending")]
    return pool, submitted


async def test_cached_conclusion_delivered_once_after_ack(delivery_case, application):
    pool, submitted = delivery_case
    _, _, query, enrich = application
    candidate = pool._materials["A"][0]
    pool._schedule_trigger("A", candidate, "en")
    first = pool._trigger_tasks["A"]
    try:
        async with asyncio.timeout(4):
            callback = await submitted.get()
            assert candidate["status"] == "pending"
            assert callback["_topic_release_available"]()
            assert callback["detail"].count(REPORT.summary) == 1
            assert "Online supplement" not in callback["detail"]
            assert "example.invalid" not in callback["detail"]
            assert "a" * 32 not in str(pool.get_ready_materials("A"))
            pool._schedule_trigger("A", candidate, "en")
            assert pool._trigger_tasks["A"] is first and not pool._used_topics["A"]
            callback[DELIVERY_ACK_FUTURE_KEY].set_result(True)
            await first
    finally:
        pool._cancel_trigger("A")
    assert candidate["status"] == "used" and not pool.get_ready_materials("A")
    assert len(pool._used_topics["A"]) == 1 and submitted.empty()
    query.assert_not_awaited()
    enrich.assert_not_awaited()


async def test_prepared_report_waits_for_same_role_reload(delivery_case, application):
    pool, submitted = delivery_case
    managers, _, query, enrich = application
    manager = managers["A"]
    pool.note_user_message("A", "Winter recording", lang="en")
    candidate = pool._materials["A"][0]
    candidate["_signal_cutoff_at"] = pool._signal_store.last_turn_at("A")
    assert await pool._deepen_material("A", candidate, "en") == "cached"

    manager._reload_pending = True
    manager._reload_generation = 1
    pool._trigger_retry_delay_seconds = 0
    try:
        async with asyncio.timeout(4):
            await pool._run_trigger_when_available("A", candidate, "en")
            assert candidate["status"] == "pending" and submitted.empty()
            assert pool._signal_store.last_turn_at("A") == candidate["_signal_cutoff_at"]
            assert not pool.get_ready_materials("A")
            retry = pool._trigger_tasks["A"]
            manager._reload_pending = False
            callback = await submitted.get()
            assert callback["detail"].count(REPORT.summary) == 1
            assert callback["_topic_release_available"]()
            callback[DELIVERY_ACK_FUTURE_KEY].set_result(True)
            await retry
    finally:
        pool._cancel_trigger("A")
    assert candidate["status"] == "used" and len(pool._used_topics["A"]) == 1
    assert submitted.empty() and "A" not in pool._trigger_tasks
    query.assert_not_awaited()
    enrich.assert_not_awaited()


async def test_report_is_not_released_to_a_replacement_role(delivery_case, application):
    pool, submitted = delivery_case
    managers, _, _, _ = application
    candidate = pool._materials["A"][0]
    async with asyncio.timeout(4), asyncio.TaskGroup() as group:
        group.create_task(pool._run_trigger_when_available("A", candidate, "en"))
        callback = await submitted.get()
        previous = managers["A"]
        previous._reload_pending = True
        assert not callback["_topic_release_available"]()
        await previous._role_runtime.aclose()
        managers["A"] = _role("A", "c")
        managers["A"].submit_proactive_callback = previous.submit_proactive_callback
        assert not callback["_topic_release_available"]()
        assert not pool.get_ready_materials("A")
        callback[DELIVERY_ACK_FUTURE_KEY].set_result(False)
    pool._cancel_trigger("A")
    assert not pool._used_topics["A"]


async def test_replaced_role_drops_entire_batch_and_collects_new_topics(delivery_case, application):
    pool, submitted = delivery_case
    managers, _, _, _ = application
    old = pool._materials["A"][0]
    old["_signal_cutoff_at"] = time.time() - 1
    pool._signal_store.note_turn("A", actor="user", text="Winter recording", now=old["_signal_cutoff_at"])
    pool._materials["A"].append(dict(old, hook_id="second", interest="Winter credits"))
    assert await pool._deepen_material("A", old, "en") == "cached"

    previous = managers["A"]
    await previous._role_runtime.aclose()
    managers["A"] = _role("A", "c")
    managers["A"].submit_proactive_callback = previous.submit_proactive_callback
    assert not pool.get_ready_materials("A")
    pool.note_user_message("A", "Spring flowers in my garden", lang="en")
    pool._analyzer = AsyncMock(return_value=[{"interest": "Spring flowers", "hook_id": "spring"}])

    async with asyncio.timeout(4):
        await pool._run_trigger_when_available("A", old, "en")
        assert old["status"] == "skipped" and submitted.empty() and not pool._used_topics["A"]
        await pool.process_now("A")
        pool._analyzer.assert_awaited_once()
        signals = pool._analyzer.await_args.kwargs["global_signals"]
        assert "Spring flowers" in signals and "Winter recording" not in signals
        callback = await submitted.get()
        assert callback["summary"] == "Spring flowers" and REPORT.summary not in callback["detail"]
        callback[DELIVERY_ACK_FUTURE_KEY].set_result(True)
        await pool._trigger_tasks["A"]
    assert len(pool._used_topics["A"]) == 1 and submitted.empty()
    assert pool.get_ready_materials("B")


async def test_other_role_uses_single_query_and_ordinary_angle(delivery_case, application):
    pool, submitted = delivery_case
    _, _, query, enrich = application
    enrich.return_value = [{"material_hint": {"summary": "single fact"}, "online_angle": "Other angle"}]
    candidate = pool._materials["B"][0]
    async with asyncio.timeout(4), asyncio.TaskGroup() as group:
        group.create_task(pool._run_trigger_when_available("B", candidate, "en"))
        callback = await submitted.get()
        assert "Other angle" in callback["detail"]
        assert REPORT.summary not in callback["detail"]
        callback[DELIVERY_ACK_FUTURE_KEY].set_result(True)
    query.assert_awaited_once()
    enrich.assert_awaited_once()
    assert candidate["status"] == "used" and submitted.empty()
