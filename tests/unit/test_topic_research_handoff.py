"""A user turn can interrupt research after the report has reached SQLite."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from main_logic.proactive_delivery import (
    DELIVERY_RETRACTED_KEY,
    ProactiveDeliveryManager,
    resolve_callback_delivery_ack,
)
from main_logic.role_runtime.runtime import interrupt
from main_logic.topic import delivery, research
from main_logic.topic.pipeline import TopicHookPool
from tests.fake_clock import patch_module_asyncio
from tests.unit.test_topic_research_delivery import bound_executor as bound_executor
from tests.unit.test_topic_research_prepared import (
    DOCS, REPORT, application as application,
)


@pytest.mark.asyncio
async def test_interrupted_report_retries_from_cache_and_counts_one_delivery(
    application, bound_executor, monkeypatch,
):
    managers, path, derive, enrich = application
    _, provider, _ = bound_executor
    owner = managers["A"]
    released = asyncio.Queue()

    async def receive(callbacks):
        for callback in callbacks:
            released.put_nowait(callback)

    manager = ProactiveDeliveryManager(deliver=receive, min_gap_s=0)
    owner.proactive_manager = manager
    owner.submit_proactive_callback = manager.submit
    monkeypatch.setattr(delivery, "_session_manager_getter", managers.get)
    monkeypatch.setattr(delivery, "_topic_proactive_switch_open", lambda _: True)
    analyzer = AsyncMock(return_value=[{"interest": "Winter", "keywords": ["Winter"], "hook_id": "winter"}])
    pool = TopicHookPool(
        signal_store_path=path, analyzer=analyzer, min_user_turns_for_topic=1,
        topic_trigger=delivery.trigger_topic_hook_once,
        delivery_available=delivery.topic_hook_delivery_available,
        trigger_retry_delay_seconds=0,
    )

    # Reproduce a short user turn during the last await of topic preparation.
    # The manager can already accept speech again when preparation resumes.
    writes = []

    async def interrupt_after_save(fn, *args, **kwargs):
        result = await asyncio.to_thread(fn, *args, **kwargs)
        if fn == pool._research._store.save:
            writes.append(result)
            interrupt(owner)
        return result

    patch_module_asyncio(monkeypatch, research, to_thread=interrupt_after_save)
    pool.note_user_message("A", "Who played piano on the Winter recording?", lang="en")
    try:
        async with asyncio.timeout(5):
            await pool.process_now("A")
            first = await released.get()
            assert writes == [True]
            assert first["detail"].count(REPORT.summary) == 1
            candidate, = pool.get_ready_materials("A")
            assert [link["url"] for link in candidate["material_hint"]["links"]] == [DOCS[1].url]

            manager.release_inflight_noop()
            resolve_callback_delivery_ack(first, False)
            retry = await released.get()
            assert first[DELIVERY_RETRACTED_KEY]
            assert not pool._used_topics["A"]
            assert retry["detail"] == first["detail"]
            resolve_callback_delivery_ack(retry, True)
            await pool._trigger_tasks["A"]

            # A later heartbeat collecting the same material must not re-deliver.
            pool.note_user_message("A", "I really like Winter.", lang="en")
            await pool.process_now("A")
            assert "A" not in pool._trigger_tasks
            assert len(pool._used_topics["A"]) == 1
            assert not pool.get_ready_materials("A") and released.empty()
    finally:
        pool._cancel_trigger("A")
        manager.reset_gate()
    assert len(provider.calls) == 3
    derive.assert_not_awaited()
    enrich.assert_not_awaited()
