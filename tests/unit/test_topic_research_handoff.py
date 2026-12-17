"""A user turn can interrupt research after the report has reached SQLite."""

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.proactive_delivery import (
    DELIVERY_RETRACTED_KEY,
    ProactiveDeliveryManager,
    resolve_callback_delivery_ack,
)
from main_logic.research.session import Brief
from main_logic.research.store import ResearchStore
from main_logic.role_runtime import resources
from main_logic.role_runtime.runtime import get_runtime, interrupt
from main_logic.topic import delivery, research
from main_logic.topic.pipeline import TopicHookPool
from nekopower.runtime.loop import AssistantMessage, ToolCall
from nekopower.runtime.model import usage_from_metadata
from nekopower.runtime.tools.web import FetchedPage
from tests.fake_clock import patch_module_asyncio
from tests.unit.nekopower.loop_event_helpers import FakeProvider, assistant_done
from tests.unit.test_topic_research_delivery import bound_executor as bound_executor
from tests.unit.test_topic_research_prepared import (
    DOCS, REPORT, application as application,
)

pytestmark = pytest.mark.asyncio


async def _deliver_interrupted_report(application, monkeypatch, expected_sources):
    managers, path, derive, enrich = application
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
            if len(writes) == 1:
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
            (candidate,) = pool.get_ready_materials("A")
            links = candidate["material_hint"]["links"]
            assert [link["url"] for link in links] == [doc.url for doc in expected_sources]

            manager.release_inflight_noop()
            resolve_callback_delivery_ack(first, False)
            retry = await released.get()
            assert first[DELIVERY_RETRACTED_KEY]
            assert not pool._used_topics["A"]
            assert retry["detail"] == first["detail"]
            resolve_callback_delivery_ack(retry, True)
            await pool._trigger_tasks["A"]

            assert len(pool._used_topics["A"]) == 1 and released.empty()
    finally:
        pool._cancel_trigger("A")
        manager.reset_gate()
    # Deduplication must also hold for a fresh pool reading the on-disk receipt.
    reopened = TopicHookPool(signal_store_path=path, analyzer=analyzer, min_user_turns_for_topic=1)
    reopened.note_user_message("A", "I really like Winter.", lang="en")
    await reopened.process_now("A")
    assert analyzer.await_count == 2
    assert not reopened.get_ready_materials("A")
    assert len(reopened._used_topics["A"]) == 1
    derive.assert_not_awaited()
    enrich.assert_not_awaited()


async def test_interrupted_report_retries_from_cache_and_counts_one_delivery(
    application, bound_executor, monkeypatch,
):
    _, provider, _ = bound_executor
    await _deliver_interrupted_report(application, monkeypatch, DOCS[1:2])
    assert len(provider.calls) == 3


async def test_normal_app_uses_one_temporary_familiar_for_research_and_redelivery(
    application, monkeypatch,
):
    managers, path, _, _ = application
    manager = managers["A"]
    manager.agent_flags = {"agent_enabled": True, "user_plugin_enabled": True}
    budget = resources.InferenceBudget(max_concurrent=1)
    monkeypatch.setattr(resources, "inference_budget", budget)
    model = AsyncMock(return_value={
        "model": "fake", "base_url": "https://model.invalid/v1", "api_key": "synthetic",
    })
    monkeypatch.setattr("nekopower.host.role_models.PluginModelSlots.host_tier", model)
    tracker = Mock()
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: tracker)

    def step(content):
        usage = usage_from_metadata({"prompt_tokens": 8, "completion_tokens": 3})
        return [assistant_done(AssistantMessage(content=content, model="fake", usage=usage))]

    provider = FakeProvider([
        step([ToolCall(id="a", name="search", arguments={"query": "Winter"})]),
        step([ToolCall(id="b", name="read", arguments={"id": "1"}),
              ToolCall(id="c", name="read", arguments={"id": "2"})]),
        step([ToolCall(id="d", name="search", arguments={"query": "Lea"})]),
        step(json.dumps({"summary": REPORT.summary, "online_angle": REPORT.online_angle,
                         "source_ids": ["1", "2"]})),
    ])
    provider.aclose = AsyncMock()
    construct = Mock(return_value=provider)
    monkeypatch.setattr("nekopower.runtime.model.LLMClientProvider", construct)

    async def search(query, **kwargs):
        docs = {"Winter": DOCS[:2], "Lea": DOCS[2:]}[query]
        return {"success": True, "results": [{"title": doc.title, "url": doc.url} for doc in docs]}

    async def fetch(url):
        doc = next(doc for doc in DOCS if doc.url == url)
        return FetchedPage(url=url, status=200, kind="text", content=doc.body, truncated=False)

    monkeypatch.setattr("utils.web_scraper.search_gateway.search_via_plugin", search)
    monkeypatch.setattr("nekopower.runtime.tools.web.fetch_page", fetch)
    # No install_local_research or custom research_resolver: the application's
    # ordinary manager lookup must supply a fresh, temporary executor here.
    await _deliver_interrupted_report(application, monkeypatch, DOCS[:2])
    model.assert_awaited_once_with("memory")
    construct.assert_called_once()
    provider.aclose.assert_awaited_once()
    assert len(provider.calls) == 4
    bodies = [row.text for row in provider.calls[2][2][-2:]]
    assert all(any(doc.body in text for text in bodies) for doc in DOCS[:2])
    assert DOCS[2].title in provider.calls[3][2][-1].text
    runtime = get_runtime(manager)
    assert runtime.component("local_research") is None
    assert len(runtime.kernel.list_sessions()) == 1
    counts = budget.snapshot(runtime.kernel.role_id)["research"]
    assert counts["attempts"] == counts["usage_reports"] == tracker.record.call_count == 4
    assert counts["active"] == 0
    store = ResearchStore(path.with_suffix(".research.sqlite3"))
    assert store.read("A", runtime.kernel.role_id, Brief("Winter", "en", ("Winter",))) == REPORT
