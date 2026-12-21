"""Cold app resolver and independent research files, with synthetic sources only."""

import asyncio
import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.main_server import topic_research
from main_logic.research.session import Brief, Finding, Source
from main_logic.research.store import ResearchStore
from main_logic.role_runtime.runtime import get_runtime
from main_logic.topic.pipeline import TopicHookPool
from main_logic.topic.research import register_research_resolver
from nekopower.host.local_research import Document
from nekopower.runtime.loop import AssistantMessage, ToolCall
from tests.unit.nekopower.loop_event_helpers import FakeProvider, assistant_done

pytestmark = pytest.mark.asyncio

DOCS = (
    Document("Winter recording", "https://example.invalid/record", "Piano solo. See credits for artist."),
    Document("Winter credits", "https://example.invalid/credits", "Piano performed by Lea. Two takes."),
    Document("Lea discography", "https://example.invalid/lea", "Piano session archive."),
)
BRIEF = Brief("Winter", "en", ("Winter",), "Piano")
REPORT = Finding(
    "Lea played piano on Winter.", "Piano solo",
    tuple(Source(doc.title, doc.url) for doc in DOCS[:2]), (),
)


def _candidate():
    return {
        "interest": BRIEF.interest, "keywords": list(BRIEF.keywords),
        "online_angle": BRIEF.floor_angle, "material_hint": {"summary": "floor"},
    }


def _role(name="A", uid="a"):
    return SimpleNamespace(
        lanlan_name=name,
        character_basic_config={name: {"_reserved": {"character_uid": uid * 32}}},
    )


@pytest.fixture
async def application(tmp_path, monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_RESEARCH", "1")
    monkeypatch.delenv("NEKO_DELIBERATION", raising=False)
    managers = {"A": _role(), "B": _role("B", "b")}
    topic_research.register_topic_research(managers.get)
    query = AsyncMock(return_value="single")
    enrich = AsyncMock(return_value=[])
    monkeypatch.setattr("main_logic.activity.llm_enrichment.derive_deep_search_query", query)
    monkeypatch.setattr("main_logic.topic.pipeline.enrich_topic_materials_online", enrich)
    path = tmp_path / "topic_signals.json"
    try:
        yield managers, path, query, enrich
    finally:
        register_research_resolver(None)
        for manager in managers.values():
            if owner := getattr(manager, "_role_runtime", None):
                await owner.aclose()


async def test_cold_resolver_reuses_existing_report_without_binding_a_familiar(application):
    managers, path, query, enrich = application
    store = ResearchStore(path.with_suffix(".research.sqlite3"))
    assert store.save("A", "a" * 32, BRIEF, REPORT, current=lambda: True)
    pool = TopicHookPool(signal_store_path=path)
    material = _candidate()
    assert await pool._deepen_material("A", material, "en") == "cached"
    assert get_runtime(managers["A"]).component("local_research") is None
    assert material["material_hint"] == REPORT.material(BRIEF)["material_hint"]
    assert await pool._deepen_material("A", material, "en") is None
    query.assert_not_awaited()
    enrich.assert_not_awaited()
    await pool.purge_accumulated_signals_async("A")
    assert await pool._deepen_material("A", _candidate(), "en") == "missing_executor"
    query.assert_awaited_once()
    enrich.assert_awaited_once()


@pytest.mark.parametrize("prepared", ["A", "B"])
async def test_same_topic_concurrently_reuses_only_the_prepared_role(application, monkeypatch, prepared):
    managers, path, derive, enrich = application
    other = "B" if prepared == "A" else "A"
    owners = {name: get_runtime(manager) for name, manager in managers.items()}
    assert all(owner.component("local_research") is None for owner in owners.values())
    pool = TopicHookPool(signal_store_path=path)
    store = ResearchStore(path.with_suffix(".research.sqlite3"))
    assert store.save(prepared, owners[prepared].kernel.role_id, BRIEF, REPORT, current=lambda: True)
    candidates = {name: _candidate() for name in managers}

    # Keep both SQLite reads in flight until each role has opened its own branch.
    waiting = {name: asyncio.Event() for name in managers}
    release = threading.Event()
    loop = asyncio.get_running_loop()
    read = ResearchStore.read

    def hold_read(self, name, uid, brief):
        loop.call_soon_threadsafe(waiting[name].set)
        if not release.wait(5):
            raise TimeoutError("research overlap did not complete")
        return read(self, name, uid, brief)

    monkeypatch.setattr(ResearchStore, "read", hold_read)
    async with asyncio.TaskGroup() as group:
        jobs = {
            name: group.create_task(pool._deepen_material(name, material, "en"))
            for name, material in candidates.items()
        }
        try:
            async with asyncio.timeout(4):
                await asyncio.gather(*(event.wait() for event in waiting.values()))
            for owner in owners.values():
                sessions = owner.kernel.list_sessions()
                assert [s.kind for s in sessions if s.parent_id == owner.root.session_id] == ["research"]
        finally:
            release.set()

    assert jobs[prepared].result() == "cached"
    assert jobs[other].result() == "missing_executor"
    assert candidates[prepared]["material_hint"] == REPORT.material(BRIEF)["material_hint"]
    assert "deep_query" not in candidates[prepared]
    assert candidates[other]["material_hint"] == {"summary": "floor"}
    assert candidates[other]["deep_query"] == "single"
    for name, material in candidates.items():
        assert await pool._deepen_material(name, material, "en") is None
    derive.assert_awaited_once()
    enrich.assert_awaited_once()
    assert all(len(owner.kernel.list_sessions()) == 1 for owner in owners.values())


@pytest.mark.parametrize("case", [
    "name", "replacement", "language", "angle", "interest", "keywords", "expired", "missing",
    "empty", "incomplete", "off",
])
async def test_exact_match_or_original_route_once(application, monkeypatch, case):
    managers, path, query, enrich = application
    store = ResearchStore(path.with_suffix(".research.sqlite3"))
    if case == "expired":
        store.clock = lambda: 0.0
    if case != "missing":
        report = replace(REPORT, sources=()) if case == "empty" else REPORT
        assert store.save("A", "a" * 32, BRIEF, report, current=lambda: True)
    if case == "incomplete":
        with closing(sqlite3.connect(store.path)) as db, db:
            db.execute("UPDATE findings SET content_hash = 'incomplete'")
    material = _candidate()
    if case == "name":
        managers["B"] = _role("B", "a")
    if case == "replacement":
        managers["A"] = _role("A", "c")
    if case == "off":
        monkeypatch.delenv("NEKO_RESEARCH")
    if case == "interest":
        material["interest"] = "Spring"
    if case == "keywords":
        material["keywords"] = ["Winter", "Spring"]
    if case == "angle":
        material["online_angle"] = "Strings"
    pool = TopicHookPool(signal_store_path=path)
    args = "B" if case == "name" else "A", material, "ja" if case == "language" else "en"
    status = await pool._deepen_material(*args)
    assert status == (None if case == "off" else "missing_executor")
    assert await pool._deepen_material(*args) is None
    query.assert_awaited_once()
    enrich.assert_awaited_once()
    assert material["material_hint"] == {"summary": "floor"}
    if case == "missing":
        assert not store.path.exists()


async def test_read_two_bodies_follow_up_then_reopen_without_provider(application):
    managers, path, query, enrich = application

    def step(*calls):
        return [assistant_done(AssistantMessage(content=list(calls), model="fake"))]

    summary = json.dumps({
        "summary": REPORT.summary, "online_angle": REPORT.online_angle,
        "source_ids": ["1", "2", "unknown"],
        "links": [{"url": "https://example.invalid/ignored"}],
    })
    provider = FakeProvider([
        step(ToolCall(id="a", name="search", arguments={"query": "Winter"})),
        step(ToolCall(id="b", name="read", arguments={"id": "1"}),
             ToolCall(id="c", name="read", arguments={"id": "2"})),
        step(ToolCall(id="d", name="search", arguments={"query": "Lea"})),
        [assistant_done(AssistantMessage(content=summary, model="fake"))],
    ])
    assert topic_research.install_local_research(
        managers["A"], provider=provider, model="fake", system="offline", documents=DOCS,
    )
    pool = TopicHookPool(signal_store_path=path)
    material = _candidate()
    assert await pool._deepen_material("A", material, "en") == "researched"
    assert {row.text for row in provider.calls[2][2][-2:]} == {doc.body for doc in DOCS[:2]}
    assert "Lea discography" not in provider.calls[1][2][-1].text
    assert "Lea discography" in provider.calls[3][2][-1].text
    assert material["material_hint"] == REPORT.material(BRIEF)["material_hint"]
    store = ResearchStore(path.with_suffix(".research.sqlite3"))
    assert store.read("A", "a" * 32, BRIEF) == REPORT
    assert not any(doc.body.encode() in store.path.read_bytes() for doc in DOCS)
    await get_runtime(managers["A"]).aclose()
    managers["A"] = _role()
    reopened = TopicHookPool(signal_store_path=path)
    again = _candidate()
    assert await reopened._deepen_material("A", again, "en") == "cached"
    assert again == material and len(provider.calls) == 4
    query.assert_not_awaited()
    enrich.assert_not_awaited()
