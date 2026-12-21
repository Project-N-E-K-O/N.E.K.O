"""Synthetic topic runs through the application's default familiar binding."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.main_server.topic_research import install_local_research
from main_logic.role_runtime import resources
from main_logic.role_runtime.runtime import get_runtime
from main_logic.topic.pipeline import TopicHookPool
from nekopower.host.local_research import Document
from nekopower.runtime.tools.web import fetch_page
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say, usage
from tests.unit.test_topic_research_prepared import _candidate, application as application

pytestmark = pytest.mark.asyncio


async def test_ordinary_host_picks_memory_only_for_enabled_roles(application, monkeypatch):
    managers, path, derive, enrich = application
    model = AsyncMock(return_value=None)
    monkeypatch.setattr("nekopower.host.role_models.PluginModelSlots.host_tier", model)
    pool = TopicHookPool(signal_store_path=path)
    manager = managers["A"]
    manager.agent_flags = {"agent_enabled": True, "user_plugin_enabled": True}
    status = await pool._deepen_material("A", _candidate(), "en")
    model.assert_awaited_once_with("memory")
    assert status == "fallback"
    derive.assert_awaited_once()
    enrich.assert_awaited_once()
    for agent, plugin in ((True, False), (False, True), (False, False)):
        manager.agent_flags.update(agent_enabled=agent, user_plugin_enabled=plugin)
        await pool._deepen_material("A", _candidate(), "en")
    assert model.await_count == 1
    assert derive.await_count == enrich.await_count == 4


@pytest.fixture
def transport(application, monkeypatch):
    managers, path, derive, enrich = application
    managers["A"].agent_flags = {"agent_enabled": True, "user_plugin_enabled": True}
    config = {"model": "fake", "base_url": "https://example.invalid", "api_key": "test"}
    monkeypatch.setattr("nekopower.host.role_models.PluginModelSlots.host_tier", AsyncMock(return_value=config))
    llm = ScriptedLLM()
    llm.aclose = AsyncMock()
    create_client = AsyncMock(return_value=llm)
    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", create_client)
    search = AsyncMock(return_value={"success": True, "results": [
        {"title": "Opening", "url": "https://example.invalid/opening"},
        {"title": "Never read", "url": "https://example.invalid/unread"},
    ]})
    read = AsyncMock(return_value=SimpleNamespace(
        status=200, kind="html", content="<p>Winter starts on a bass note.</p>",
    ))
    monkeypatch.setattr("utils.web_scraper.search_gateway.search_via_plugin", search)
    monkeypatch.setattr("nekopower.runtime.tools.web.fetch_page", read)
    tracker = Mock()
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: tracker)
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    return SimpleNamespace(
        llm=llm, create=create_client, read=read, search=search, tracker=tracker, derive=derive, enrich=enrich,
        pool=TopicHookPool(signal_store_path=path), manager=managers["A"],
    )


def _search_and_read(llm):
    llm.add(call("search", {"query": "Winter"}, "s"), finish("tool_calls"), usage(100))
    llm.add(call("read", {"id": "1"}, "r"), finish("tool_calls"), usage(120))


async def test_real_model_adapter_receives_only_read_tools_and_observed_citations(transport):
    host = transport
    _search_and_read(host.llm)
    host.llm.add(say(json.dumps({"summary": "Bass note.", "source_ids": ["1", "2", "unknown"]})),
                 finish(), usage(160))
    material = _candidate()
    assert await host.pool._deepen_material("A", material, "en") == "researched"
    assert material["material_hint"]["links"] == [
        {"title": "Opening", "type": "article", "url": "https://example.invalid/opening"}
    ]
    host.read.assert_awaited_once_with("https://example.invalid/opening", skip_proxied=True)
    assert "Winter starts on a bass note" in str(host.llm.last_request())
    assert _candidate()["online_angle"] not in str(host.llm.requests[0])
    assert len(host.llm.requests) == host.llm.closed_streams == 3
    assert {item["function"]["name"] for item in host.llm.overrides[0]["tools"]} == {"search", "read"}
    assert host.create.await_args.kwargs["max_retries"] == 0
    assert host.create.await_args.kwargs["timeout"] == 6
    host.llm.aclose.assert_awaited_once()
    assert host.tracker.record.call_count == 3
    assert sum(c.kwargs["prompt_tokens"] for c in host.tracker.record.call_args_list) == 380
    assert await host.pool._deepen_material("A", _candidate(), "en") == "cached"
    host.create.assert_awaited_once()
    host.derive.assert_not_awaited()
    host.enrich.assert_not_awaited()


@pytest.mark.parametrize("case", ["empty", "not_found", "timeout", "unread", "unknown", "omitted"])
async def test_web_source_must_be_read_before_it_can_support_a_report(transport, case, monkeypatch):
    host = transport
    _search_and_read(host.llm)
    if case == "empty":
        host.read.return_value.content = ""
    if case == "omitted":
        monkeypatch.setattr("bs4.BeautifulSoup", Mock(side_effect=RecursionError()))
    if case == "not_found":
        host.read.return_value.status = 404
    if case == "timeout":
        host.read.side_effect = TimeoutError()
    key = {"unknown": "999", "unread": "2"}.get(case, "1")
    host.llm.add(say(json.dumps({"summary": "I made it up.", "source_ids": [key]})), finish())
    material = _candidate()
    assert await host.pool._deepen_material("A", material, "en") == "fallback"
    assert material["material_hint"] == {"summary": "floor"}
    host.derive.assert_awaited_once()
    host.enrich.assert_awaited_once()
    host.llm.aclose.assert_awaited_once()


async def test_search_content_does_not_replace_a_normally_read_page(transport, monkeypatch):
    host = transport
    row = host.search.return_value["results"][0]
    row.update(backend="anysearch", content="Short snippet", abstract="Short snippet")
    extract = AsyncMock(return_value="Other text")
    monkeypatch.setattr("utils.web_scraper.research_extract.extract_anysearch_page", extract)
    _search_and_read(host.llm)
    host.llm.add(say(json.dumps({"summary": "Intro.", "source_ids": ["1"]})), finish())
    assert await host.pool._deepen_material("A", _candidate(), "en") == "researched"
    assert "Winter starts on a bass note" in str(host.llm.last_request())
    assert "Short snippet" not in str(host.llm.last_request())
    extract.assert_not_awaited()
    host.search.assert_awaited_once_with("Winter", limit=6, research_sources=True)


@pytest.mark.parametrize(
    "origin", ["anysearch", "other", "missing", "empty", "cancelled", "expired", "unknown_age"],
)
async def test_research_reads_only_eligible_results_through_their_own_provider(
    transport, monkeypatch, origin,
):
    host = transport
    row = host.search.return_value["results"][0]
    row.update(abstract="Search result", content="Search result")
    if origin != "missing":
        row["backend"] = "other" if origin == "other" else "anysearch"
    clock = 119.0
    if origin != "unknown_age":
        row["research_expires_at"] = 120.0
    monkeypatch.setattr("nekopower.host.topic_agent.monotonic", lambda: clock)

    def select_route(_parts):
        nonlocal clock
        if origin == "expired":
            clock = 122.0
        return "configured"

    extract = AsyncMock(return_value="" if origin == "empty" else "Independent article")
    if origin == "cancelled":
        extract.side_effect = asyncio.CancelledError
    monkeypatch.setattr("utils.web_scraper.research_extract.extract_anysearch_page", extract)
    monkeypatch.setattr("nekopower.runtime.tools.web.fetch_page", fetch_page)
    monkeypatch.setattr("nekopower.runtime.tools.web.select_proxy", select_route)
    client = Mock(side_effect=AssertionError("No client expected for this source"))
    monkeypatch.setattr("httpx2.AsyncClient", client)
    _search_and_read(host.llm)
    host.llm.add(say(json.dumps({"summary": "Found.", "source_ids": ["1", "2"]})), finish())
    material = _candidate()
    if origin == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await host.pool._deepen_material("A", material, "en")
        host.llm.aclose.assert_awaited_once()
    elif origin == "anysearch":
        assert await host.pool._deepen_material("A", material, "en") == "researched"
        assert "Independent article" in str(host.llm.last_request())
        assert "Independent article" not in str(host.llm.requests[1])
        assert "Search result" not in str(host.llm.last_request())
        assert [link["url"] for link in material["material_hint"]["links"]] == [row["url"]]
        host.derive.assert_not_awaited()
        assert await host.pool._deepen_material("A", _candidate(), "en") == "cached"
    else:
        assert await host.pool._deepen_material("A", material, "en") == "fallback"
        assert material["material_hint"] == {"summary": "floor"}
        host.derive.assert_awaited_once()
    if origin in {"other", "missing", "expired", "unknown_age"}:
        extract.assert_not_awaited()
    else:
        extract.assert_awaited_once_with(row["url"])
    client.assert_not_called()


async def test_ordinary_familiar_preserves_the_configured_route(monkeypatch):
    import httpx2 as httpx

    monkeypatch.setattr("nekopower.runtime.tools.web.select_proxy", lambda _parts: "configured")
    monkeypatch.setattr(httpx, "create_ssl_context", Mock())
    factory = Mock(side_effect=RuntimeError("Reached the normal client"))
    monkeypatch.setattr(httpx, "AsyncClient", factory)
    with pytest.raises(RuntimeError, match="Reached the normal client"):
        await fetch_page("https://example.invalid/article")
    assert factory.call_args.kwargs["proxy"] == "configured"


@pytest.mark.parametrize("replacement", ["same", "reloaded", "changed"])
async def test_interrupted_read_retries_only_for_the_original_role(
    application, transport, monkeypatch, replacement,
):
    from main_logic.role_runtime.runtime import interrupt
    from tests.unit.test_topic_research_prepared import _role

    managers = application[0]
    host, pool = transport, transport.pool
    candidate = dict(_candidate(), hook_id="winter", status="pending")
    other = dict(interest="Spring", hook_id="flowers", status="pending")
    pool._materials.update(A=[candidate], B=[other])
    retry = Mock()
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(pool, "_topic_trigger", send)
    monkeypatch.setattr(pool, "_delivery_available_now", lambda *args, **kwargs: True)
    monkeypatch.setattr(pool, "_reschedule_trigger_retry", retry)

    async def interrupt_read(*args, **kwargs):
        interrupt(host.manager)
        return host.read.return_value

    _search_and_read(host.llm)
    host.read.side_effect = interrupt_read
    await pool._run_trigger_when_available("A", candidate, "en")
    assert candidate["status"] == "pending" and not candidate.get("deep_search_done")
    retry.assert_called_once()
    send.assert_not_awaited()
    host.read.side_effect = None
    if replacement != "same":
        await get_runtime(host.manager).aclose()
        managers["A"] = _role("A", "a" if replacement == "reloaded" else "c")
        managers["A"].agent_flags = dict(host.manager.agent_flags)
    _search_and_read(host.llm)
    host.llm.add(say('{"summary": "Piano.", "source_ids": ["1"]}'), finish())

    await pool._run_trigger_when_available(*retry.call_args.args)
    if replacement == "changed":
        assert host.create.await_count == host.search.await_count == host.read.await_count == 1
        send.assert_not_awaited()
        assert candidate["status"] == "skipped" and not pool._used_topics["A"]
    else:
        assert host.create.await_count == host.search.await_count == host.read.await_count == 2
        assert send.await_count == 1 and candidate["status"] == "used"
        assert "_topic_role_id" not in send.await_args.kwargs["material"]
    assert not pool._materials["A"] and pool._materials["B"] == [other]
    host.derive.assert_not_awaited()


async def test_disabling_plugin_mid_read_prevents_another_model_turn_or_fallback(transport):
    host = transport
    _search_and_read(host.llm)

    async def disable(url, *, skip_proxied):
        assert skip_proxied
        host.manager.agent_flags["user_plugin_enabled"] = False
        return SimpleNamespace(kind="text", status=200, content="not for the model")

    host.read.side_effect = disable
    assert await host.pool._deepen_material("A", _candidate(), "en") == "interrupted"
    assert len(host.llm.requests) == 2
    host.llm.aclose.assert_awaited_once()
    host.derive.assert_not_awaited()
    host.enrich.assert_not_awaited()


async def test_cancellation_closes_ephemeral_client_and_releases_shared_slot(transport):
    host = transport
    inside = asyncio.Event()

    async def wait_for_cancel():
        inside.set()
        await asyncio.Future()

    host.llm.add(wait_for_cancel)
    running = asyncio.create_task(host.pool._deepen_material("A", _candidate(), "en"))
    await asyncio.wait_for(inside.wait(), timeout=5)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert host.llm.closed_streams == 1
    host.llm.aclose.assert_awaited_once()
    stats = resources.inference_budget.diagnostics()["classes"]["research"]
    assert stats["active"] == 0 and stats["cancelled"] == 1
    host.derive.assert_not_awaited()


async def test_one_research_turn_does_not_replay_a_stream_as_a_second_request(transport):
    host = transport
    host.llm.ainvoke_raw = AsyncMock(side_effect=RuntimeError("second request"))
    refused = RuntimeError("unavailable")
    refused.status_code = 404
    host.llm.add(refused)
    assert await host.pool._deepen_material("A", _candidate(), "en") == "fallback"
    assert len(host.llm.requests) == 1
    host.llm.ainvoke_raw.assert_not_awaited()
    host.derive.assert_awaited_once()
    host.enrich.assert_awaited_once()


async def test_research_estimates_the_last_wire_input_before_another_send(transport, monkeypatch):
    host = transport
    _search_and_read(host.llm)
    # The two estimates would exceed the cumulative limit after reserving
    # the old single query. Do not send the second model request.
    estimate = Mock(side_effect=[13_000, 10_000])
    monkeypatch.setattr("nekopower.runtime.model._estimate_wire_tokens", estimate)
    assert await host.pool._deepen_material("A", _candidate(), "en") == "fallback"
    assert len(host.llm.requests) == 1
    host.read.assert_not_awaited()
    host.enrich.assert_awaited_once()
    host.derive.assert_awaited_once()
    assert host.tracker.record.call_count == 1


def _install_winter_snapshot(manager):
    from tests.unit.nekopower.loop_event_helpers import FakeProvider
    from tests.unit.test_topic_local_research import _reply, _tool

    provider = FakeProvider([
        _tool(1, "search", query="Winter"),
        _tool(2, "read", id="1"),
        _reply(summary="Local draft."),
    ])
    docs = (Document("Winter", "https://example.invalid/notebook", "Local draft."),)
    assert install_local_research(manager, provider=provider, model="fake", system="offline", documents=docs)
    return provider


async def test_switching_to_a_snapshot_does_not_reuse_or_replace_the_online_report(application, transport):
    from tests.unit.test_topic_research_prepared import _role

    host = transport
    managers = application[0]
    _search_and_read(host.llm)
    host.llm.add(say('{"summary": "Online edition.", "source_ids": ["1"]}'), finish())
    web = dict(_candidate(), hook_id="online", status="pending")
    host.pool._materials["A"] = [web]
    assert await host.pool._deepen_material("A", web, "en") == "researched"
    assert "_research_source" not in host.pool.get_ready_materials("A")[0]
    local = _install_winter_snapshot(host.manager)
    assert not host.pool.get_ready_materials("A")
    note = _candidate()
    assert await host.pool._deepen_material("A", note, "en") == "researched"
    assert note["material_hint"]["summary"] == "Local draft."
    assert [row["url"] for row in note["material_hint"]["links"]] == ["https://example.invalid/notebook"]
    assert await host.pool._deepen_material("A", _candidate(), "en") == "cached"
    assert len(local.calls) == 3
    await get_runtime(host.manager).aclose()
    managers["A"] = _role()
    managers["A"].agent_flags = dict(host.manager.agent_flags)
    again = _candidate()
    assert await host.pool._deepen_material("A", again, "en") == "cached"
    assert again["material_hint"] == web["material_hint"]
    host.search.assert_awaited_once()
    host.derive.assert_not_awaited()


def _wire_research_opener(application, host, monkeypatch, session):
    from main_logic.proactive_delivery import DELIVERY_ACK_FUTURE_KEY
    from main_logic.topic.delivery import build_topic_hook_callback
    from tests.unit.test_proactive_sm_integration import _make_mgr

    manager = _make_mgr(session=session)
    manager.lanlan_name = "A"
    manager.character_basic_config = host.manager.character_basic_config
    manager.agent_flags = host.manager.agent_flags
    application[0]["A"] = manager
    manager.topic_hook_delivery_allowed = lambda: True
    manager.send_topic_hint = AsyncMock(return_value=True)
    manager.send_cancel_topic_hint = AsyncMock()
    receipt = asyncio.get_running_loop().create_future()

    async def send(*, character_name, material, lang):
        callback = build_topic_hook_callback(material, lang=lang)
        callback[DELIVERY_ACK_FUTURE_KEY] = receipt
        return await manager._deliver_agent_callbacks_text([callback])

    monkeypatch.setattr(host.pool, "_topic_trigger", send)
    monkeypatch.setattr(host.pool, "_delivery_available_now", lambda *args, **kwargs: True)
    _search_and_read(host.llm)
    host.llm.add(say('{"summary": "Online edition.", "source_ids": ["1"]}'), finish())
    report = dict(_candidate(), hook_id="winter", status="pending")
    host.pool._materials["A"] = [report]
    return manager, report, receipt


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("phase", ["hint", "preload", "retry", "unchanged"])
async def test_research_release_before_each_text_attempt(
    application, transport, monkeypatch, phase, provider,
):
    import httpx2 as httpx
    from openai import APIConnectionError

    from main_logic.omni_offline_client import _genai_support, _lifecycle
    from tests.fake_clock import patch_module_asyncio
    from tests.unit.test_offline_ephemeral_tool_rounds import _seeded, _text_step
    from tests.unit.test_offline_turn_cancellation_e2e import _client

    monkeypatch.setattr(_genai_support, "_GENAI_AVAILABLE", True)
    host = transport
    session = _seeded(_client(provider))
    session.script = [_text_step(provider, "Winter!")]
    manager, report, receipt = _wire_research_opener(application, host, monkeypatch, session)

    async def hint(**kwargs):
        await asyncio.sleep(0)
        if phase == "hint":
            _install_winter_snapshot(manager)
        return True

    async def preload(_name):
        await asyncio.sleep(0)
        if phase == "preload":
            _install_winter_snapshot(manager)

    async def fail_first_attempt():
        if provider == "gemini":
            # Gemini can switch to its compatibility route without backoff.
            manager.agent_flags["agent_enabled"] = False
        raise APIConnectionError(request=httpx.Request("POST", "https://model.invalid/"))

    async def backoff(delay):
        if delay:
            manager.agent_flags["agent_enabled"] = False

    corpus = Mock(apreload=AsyncMock(side_effect=preload))
    monkeypatch.setattr("memory.anti_repeat.get_anti_repeat_corpus", lambda: corpus)
    if phase == "retry":
        session.script = [[fail_first_attempt], _text_step("openai", "Winter!")]
        patch_module_asyncio(monkeypatch, _lifecycle, sleep=backoff)

    manager.send_topic_hint.side_effect = hint
    await host.pool._run_trigger_when_available("A", report, "en")

    manager.send_topic_hint.assert_awaited_once()
    if phase != "unchanged":
        assert len(session.requests) == (1 if phase == "retry" else 0)
        manager.send_cancel_topic_hint.assert_awaited_once()
        assert report["status"] == "skipped" and not host.pool._used_topics["A"]
        assert not manager.pending_agent_callbacks
    else:
        assert len(session.requests) == 1 and "Online edition." in str(session.requests[0])
        manager.send_cancel_topic_hint.assert_not_awaited()
        assert report["status"] == "used"
    assert receipt.result() is (phase == "unchanged")


@pytest.mark.parametrize("withdrawn", [True, False])
async def test_research_cache_rejection_resends_only_a_still_live_opener(
    application, transport, monkeypatch, withdrawn,
):
    from tests.unit.test_offline_ephemeral_tool_rounds import _seeded
    from tests.unit.test_offline_turn_cancellation_e2e import _client
    from tests.unit.test_prompt_cache_wave0_contract import _FakeAPIError
    from utils.llm_client import create_chat_llm
    from utils.llm_client.cache_control import _has_openai_cache_control

    host = transport
    session = _seeded(_client())
    manager, report, receipt = _wire_research_opener(application, host, monkeypatch, session)
    calls = []

    async def stream():
        choice = SimpleNamespace(delta=SimpleNamespace(content="Winter!"), finish_reason="stop")
        yield SimpleNamespace(choices=[choice], usage=None)

    async def create(**params):
        calls.append(_has_openai_cache_control(params["messages"]))
        if len(calls) == 1:
            if withdrawn:
                manager.agent_flags["user_plugin_enabled"] = False
            raise _FakeAPIError("unknown field cache_control", status_code=400)
        return stream()

    monkeypatch.setattr("memory.anti_repeat.get_anti_repeat_corpus", lambda: Mock(apreload=AsyncMock()))
    session.llm = create_chat_llm(
        "qwen3.8-flash", "https://model.invalid/v1", "fake", api_protocol="qwen", explicit_cache=True,
    )
    try:
        session.llm._aclient.chat.completions.create = create
        await host.pool._run_trigger_when_available("A", report, "en")
        assert calls == ([True] if withdrawn else [True, False])
        assert receipt.result() is not withdrawn
        assert manager.send_cancel_topic_hint.await_count == int(withdrawn)
        assert bool(host.pool._used_topics["A"]) is not withdrawn
        assert not manager.pending_agent_callbacks
    finally:
        session.llm.close()


@pytest.mark.parametrize("flag", ["agent_enabled", "user_plugin_enabled"])
async def test_prepared_snapshot_follows_the_roles_switches(transport, monkeypatch, flag):
    host = transport
    _install_winter_snapshot(host.manager)
    report = dict(_candidate(), hook_id="draft", status="pending")
    host.pool._materials["A"] = [report]
    assert await host.pool._deepen_material("A", report, "en") == "researched"
    host.manager.agent_flags[flag] = False
    trigger = AsyncMock(return_value=True)
    monkeypatch.setattr(host.pool, "_delivery_available_now", lambda *args, **kwargs: True)
    monkeypatch.setattr(host.pool, "_topic_trigger", trigger)
    await host.pool._run_trigger_when_available("A", report, "en")
    trigger.assert_not_awaited()
    assert report["status"] == "skipped"
    host.create.assert_not_awaited()
    host.derive.assert_not_awaited()


async def test_explicit_snapshot_wins_and_second_install_is_a_noop(transport):
    host = transport
    manager = host.manager
    docs = (Document("Local", "https://example.invalid/local", "Winter"),)
    assert install_local_research(manager, provider=object(), model="fake", system="read", documents=docs)
    binding = get_runtime(manager).component("local_research")
    assert not install_local_research(manager, provider=object(), model="fake", system="other", documents=docs)
    assert host.pool._research._binding("A") is binding
    host.create.assert_not_awaited()


async def test_turn_slot_is_released_if_loop_consumer_stops_mid_stream(transport, monkeypatch):
    async def stop_early(*, provider, model, system, messages, tools, **kwargs):
        stream = provider.stream_response(model=model, system=system, messages=messages, tools=tools)
        # Hold the iterator beyond the call just like an early-exiting consumer.
        transport.stalled = stream
        yield await anext(stream)
        yield await anext(stream)

    monkeypatch.setattr("nekopower.host.local_research.run_agent_loop", stop_early)
    assert await transport.pool._deepen_material("A", _candidate(), "en") == "fallback"
    assert resources.inference_budget.snapshot()["research"]["active"] == 0
    transport.llm.aclose.assert_awaited_once()


@pytest.mark.parametrize("wrapper, expected", [
    ("```json\n{}\n```", "researched"),
    ("```\n{}\n```", "researched"),
    ("```json\n{}\n``` extra", "fallback"),
])
async def test_only_a_complete_json_report_is_allowed(transport, wrapper, expected):
    host = transport
    _search_and_read(host.llm)
    content = json.dumps({"summary": "Bass note.", "source_ids": ["1"]})
    host.llm.add(say(wrapper.format(content)), finish())
    assert await host.pool._deepen_material("A", _candidate(), "en") == expected


async def test_fallback_does_not_jump_a_slot_taken_during_client_close(transport, monkeypatch):
    host = transport
    budget = resources.InferenceBudget(max_concurrent=1)
    monkeypatch.setattr(resources, "inference_budget", budget)
    host.llm.add(say("{}"), finish())
    closing = asyncio.Event()
    resume = asyncio.Event()

    async def pause():
        closing.set()
        await resume.wait()

    host.llm.aclose.side_effect = pause
    material = _candidate()
    pending = asyncio.create_task(host.pool._deepen_material("A", material, "en"))
    await asyncio.wait_for(closing.wait(), timeout=5)
    with budget.attempt("B", "proactive") as admitted:
        assert admitted
        resume.set()
        assert await pending == "busy"
    assert material["material_hint"] == {"summary": "floor"}
    host.derive.assert_not_awaited()
    host.enrich.assert_not_awaited()
    assert budget.snapshot()["research"]["attempts"] == 1


async def test_single_query_only_holds_the_shared_slot_while_deriving(transport):
    host = transport
    host.llm.add(say("{}"), finish())
    active = []

    async def derive(**kwargs):
        active.append(resources.inference_budget.snapshot()["research"]["active"])
        return "winter"

    async def enrich(rows, **kwargs):
        active.append(resources.inference_budget.snapshot()["research"]["active"])
        return rows

    host.derive.side_effect = derive
    host.enrich.side_effect = enrich
    assert await host.pool._deepen_material("A", _candidate(), "en") == "fallback"
    assert active == [1, 0]


@pytest.mark.parametrize("switch", ["agent_enabled", "user_plugin_enabled", "NEKO_RESEARCH"])
@pytest.mark.parametrize("gate_open", [True, False])
async def test_disabling_research_drains_prepared_batch_even_if_delivery_closed(
    transport, monkeypatch, switch, gate_open,
):
    host = transport
    pool = host.pool
    _search_and_read(host.llm)
    host.llm.add(say('{"summary": "Piano.", "source_ids": ["1"]}'), finish())
    old = dict(_candidate(), hook_id="winter", status="pending")
    pool._materials["A"] = [old, dict(old, hook_id="tracks")]
    assert await pool._deepen_material("A", old, "en") == "researched"

    if switch == "NEKO_RESEARCH":
        monkeypatch.delenv(switch)
    else:
        host.manager.agent_flags[switch] = False
    trigger = AsyncMock()
    retry = Mock()
    monkeypatch.setattr(pool, "_topic_trigger", trigger)
    monkeypatch.setattr(pool, "_delivery_available_now", lambda name: gate_open)
    monkeypatch.setattr(pool, "_reschedule_trigger_retry", retry)
    assert not pool.get_ready_materials("A")
    await pool._run_trigger_when_available("A", old, "en")
    assert old["status"] == "skipped" and not pool._materials["A"]
    assert not pool._used_topics["A"]
    trigger.assert_not_awaited()
    retry.assert_not_called()
    host.derive.assert_not_awaited()
    host.enrich.assert_not_awaited()
    assert await pool._deepen_material("A", _candidate(), "en") is None
    host.derive.assert_awaited_once()
    host.enrich.assert_awaited_once()


@pytest.mark.parametrize("phase", ["before_delivery", "refused", "error", "role_replaced"])
async def test_unavailable_research_preserves_only_the_same_roles_ordinary_topic(
    application, transport, monkeypatch, phase,
):
    import time

    from tests.unit.test_topic_research_prepared import _role

    host = transport
    pool = host.pool
    managers = application[0]
    _search_and_read(host.llm)
    host.llm.add(say('{"summary": "Piano.", "source_ids": ["1"]}'), finish())
    cutoff = time.time()
    pool._signal_store.note_turn("A", actor="user", text="Music and flowers", now=cutoff)
    report = dict(_candidate(), hook_id="winter", status="pending", _signal_cutoff_at=cutoff)
    ordinary = dict(interest="Flowers", hook_id="garden", status="pending", _signal_cutoff_at=cutoff)
    pool._materials["A"] = [report, ordinary]
    assert await pool._deepen_material("A", report, "en") == "researched"

    async def trigger(**kwargs):
        sent = kwargs["material"]
        if sent["hook_id"] == "garden":
            assert sent["_topic_release_available"]()
            assert "_topic_role_id" not in sent and "_research_summary" not in sent
            assert "Piano." not in str(sent)
            return True
        assert sent["_topic_release_available"]()
        host.manager.agent_flags["agent_enabled"] = False
        assert not sent["_topic_release_available"]()
        if phase == "error":
            raise RuntimeError("delivery unavailable")
        return False

    if phase == "before_delivery":
        await get_runtime(host.manager).aclose()
        managers["A"] = _role()
        managers["A"].agent_flags = {"agent_enabled": False, "user_plugin_enabled": False}
    retry = Mock()
    sent = AsyncMock(side_effect=trigger)
    monkeypatch.setattr(pool, "_topic_trigger", sent)
    monkeypatch.setattr(pool, "_delivery_available_now", lambda *args, **kwargs: True)
    monkeypatch.setattr(pool, "_reschedule_trigger_retry", retry)
    await pool._run_trigger_when_available("A", report, "en")
    assert report["status"] == "skipped"
    assert pool._materials["A"] == [ordinary]
    assert pool._signal_store.last_turn_at("A") is not None and not pool._used_topics["A"]
    retry.assert_called_once_with("A", ordinary, "en")
    assert "_topic_role_id" not in pool.get_ready_materials("A")[0]
    if phase == "role_replaced":
        await get_runtime(managers["A"]).aclose()
        managers["A"] = _role("A", "c")
        managers["A"].agent_flags = {"agent_enabled": False}
        assert not pool.get_ready_materials("A")
    else:
        managers["A"].agent_flags.update(agent_enabled=True, user_plugin_enabled=True)
        if phase != "before_delivery":
            assert not sent.await_args.kwargs["material"]["_topic_release_available"]()
    await pool._run_trigger_when_available("A", ordinary, "en")
    assert not pool._materials["A"]
    if phase == "role_replaced":
        assert not pool._used_topics["A"]
        assert sent.await_count == 1
    else:
        assert ordinary["status"] == "used" and len(pool._used_topics["A"]) == 1
        assert pool._signal_store.last_turn_at("A") is None
        assert sent.await_count == (1 if phase == "before_delivery" else 2)
    host.create.assert_awaited_once()
    host.derive.assert_not_awaited()


@pytest.mark.parametrize("failure", ["refused", "error"])
async def test_closed_while_waiting_for_delivery_never_requeues_a_prepared_report(
    transport, monkeypatch, failure,
):
    host = transport
    pool = host.pool
    _search_and_read(host.llm)
    host.llm.add(say('{"summary": "Piano.", "source_ids": ["1"]}'), finish())
    candidate = dict(_candidate(), hook_id="winter", status="pending")
    pool._materials["A"] = [candidate]

    async def trigger(**kwargs):
        can_release = kwargs["material"]["_topic_release_available"]
        assert can_release()
        host.manager.agent_flags["agent_enabled"] = False
        assert not can_release()
        if failure == "error":
            raise RuntimeError("delivery unavailable")
        return False

    retry = Mock()
    monkeypatch.setattr(pool, "_topic_trigger", trigger)
    monkeypatch.setattr(pool, "_delivery_available_now", lambda *args, **kwargs: True)
    monkeypatch.setattr(pool, "_reschedule_trigger_retry", retry)
    await pool._run_trigger_when_available("A", candidate, "en")
    assert candidate["status"] == "skipped"
    assert not pool._materials["A"] and not pool._used_topics["A"]
    retry.assert_not_called()
