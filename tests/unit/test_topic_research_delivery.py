"""Research reaches the normal topic callback. Only the model and final ACK are synthetic."""

import asyncio
import json
import time
from unittest.mock import AsyncMock

import pytest

from app.main_server.topic_research import install_local_research
from main_logic.proactive_delivery import DELIVERY_ACK_FUTURE_KEY
from main_logic.research.session import ResearchBusy
from main_logic.research.store import ResearchStore
from main_logic.role_runtime import resources
from main_logic.role_runtime.runtime import get_runtime, interrupt
from main_logic.topic import delivery
from main_logic.topic.pipeline import TopicHookPool
from nekopower.runtime.loop import AssistantMessage, ToolCall
from nekopower.runtime.model import usage_from_metadata
from tests.unit.nekopower.loop_event_helpers import FakeProvider, assistant_done
from tests.unit.test_topic_research_deadline import _capture_outer_timeout
from tests.unit.test_topic_research_prepared import (
    BRIEF, DOCS, REPORT, _candidate, _role, application as application,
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


@pytest.fixture
def bound_executor(application, monkeypatch):
    managers, path, _, _ = application
    budget = resources.InferenceBudget(max_concurrent=1)
    monkeypatch.setattr(resources, "inference_budget", budget)

    def step(content, **usage):
        return [assistant_done(AssistantMessage(
            content=content, model="fake", usage=usage_from_metadata(usage),
        ))]

    provider = FakeProvider([
        step([ToolCall(id="search", name="search", arguments={"query": "Winter"})],
             prompt_tokens=100, completion_tokens=5, prompt_tokens_details={"cached_tokens": 10}),
        step([ToolCall(id="read", name="read", arguments={"id": "2"})], output_tokens=11),
        step(json.dumps({"summary": REPORT.summary, "source_ids": ["2"]}),
             prompt_tokens=0, completion_tokens=0),
    ])
    assert install_local_research(
        managers["A"], provider=provider, model="fake", system="offline", documents=DOCS,
    )
    return TopicHookPool(signal_store_path=path), provider, budget


async def test_research_records_model_turns_once_and_serves_warm_report_while_busy(
    application, bound_executor, monkeypatch,
):
    managers, _, query, enrich = application
    pool, provider, budget = bound_executor
    role_id = get_runtime(managers["A"]).kernel.role_id
    before_turn = []
    stream = provider.stream_response

    def observe(**kwargs):
        row = budget.snapshot(role_id)["research"]
        before_turn.append((row["attempts"], row["usage_reports"], row["input_tokens"]))
        return stream(**kwargs)

    monkeypatch.setattr(provider, "stream_response", observe)
    cold = _candidate()
    assert await pool._deepen_material("A", cold, "en") == "researched"
    assert before_turn == [(1, 0, 0), (2, 1, 100), (3, 1, 100)]
    with budget.attempt("other", "proactive") as allowed:
        assert allowed
        warm = _candidate()
        assert await pool._deepen_material("A", warm, "en") == "cached"
        assert warm == cold
    stats = budget.diagnostics()["classes"]["research"]
    assert stats["attempts"] == stats["slot_ms"]["samples"] == len(provider.calls) == 3
    assert stats["usage_reports"] == 2
    assert (stats["input_tokens"], stats["output_tokens"], stats["cached_tokens"]) == (100, 5, 10)
    assert stats["busy"] == stats["active"] == 0
    assert stats["quota_owner"] == "research_session"
    assert budget.snapshot(role_id)["research"] == budget.snapshot()["research"]
    assert budget.snapshot(get_runtime(managers["B"]).kernel.role_id)["research"]["attempts"] == 0
    query.assert_not_awaited()
    enrich.assert_not_awaited()


async def test_occupied_slot_cannot_be_bypassed_with_another_model_call(application, bound_executor):
    _, _, query, enrich = application
    pool, provider, budget = bound_executor
    cold = _candidate()
    with budget.attempt("other", "proactive") as allowed:
        assert allowed
        assert await pool._deepen_material("A", cold, "en") == "busy"
    assert cold["material_hint"] == {"summary": "floor"} and not provider.calls
    assert cold["deep_search_done"]
    assert budget.snapshot()["research"]["busy"] == 1
    query.assert_not_awaited()
    enrich.assert_not_awaited()


@pytest.mark.parametrize("expected", ["timeout", "interrupted"])
async def test_busy_result_respects_total_deadline_and_interruption(
    application, bound_executor, monkeypatch, expected,
):
    managers, _, query, enrich = application
    pool, provider, budget = bound_executor
    captured = _capture_outer_timeout(monkeypatch)
    run = pool._research._run

    async def expire_at_rejection(*args, **kwargs):
        try:
            return await run(*args, **kwargs)
        except ResearchBusy:
            captured[0][1].reschedule(asyncio.get_running_loop().time())
            if expected == "interrupted":
                interrupt(managers["A"])
            raise

    monkeypatch.setattr(pool._research, "_run", expire_at_rejection)
    material = _candidate()
    with budget.attempt("other", "proactive") as allowed:
        assert allowed
        assert await pool._deepen_material("A", material, "en") == expected
    assert ("deep_search_done" in material) == (expected == "timeout")
    assert budget.snapshot()["research"]["busy"] == 1 and not provider.calls
    query.assert_not_awaited()
    enrich.assert_not_awaited()
