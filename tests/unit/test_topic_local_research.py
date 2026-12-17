"""Hermetic tests at the ordinary material entry. No task, service or external calls."""
import asyncio
from contextlib import suppress
import json
import threading
from types import SimpleNamespace

import pytest

from app.main_server import topic_research
from main_logic.research.session import Budget
from main_logic.research.store import ResearchStore
from main_logic.role_runtime.runtime import get_runtime, interrupt
from main_logic.topic import pipeline, research as topic_research_module
from main_logic.topic.materials import enrich_topic_materials_online
from main_logic.topic.pipeline import TopicHookPool
from main_logic.topic.research import ResearchBinding, register_research_resolver
from nekopower.host.local_research import Document
from nekopower.runtime.loop import AssistantMessage, ToolCall
from tests.fake_clock import patch_module_asyncio
from tests.unit.nekopower.loop_event_helpers import FakeProvider, assistant_done


DOCS = (
    Document("Winter", "https://example.invalid/1", "Two tracks for piano"),
    Document("Credits", "https://example.invalid/2", "Composer: Alice"),
)


def _tool(index, name, **kwargs):
    call = ToolCall(id=str(index), name=name, arguments=kwargs)
    return [assistant_done(AssistantMessage(content=[call], model="fake"))]


def _reply(**extra):
    row = {"summary": "Two tracks", "online_angle": "Piano", "source_ids": ["1", "4", "99"]}
    return [assistant_done(AssistantMessage(content=json.dumps(dict(row, **extra)), model="fake"))]


def _candidate():
    return dict(interest="Winter", keywords=["Winter"], material_hint={"summary": "floor"})


@pytest.fixture
def local(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_RESEARCH", "1")
    monkeypatch.setattr("main_logic.role_runtime.runtime._identity", lambda m: "role-" + m.lanlan_name)
    managers = {name: SimpleNamespace(lanlan_name=name) for name in ("A", "B")}
    topic_research.register_topic_research(managers.get)
    fallback = []

    async def derive(**kwargs):
        fallback.append("derive")
        return "Winter"

    async def enrich(rows, **kwargs):
        fallback.append("enrich")
        return rows

    monkeypatch.setattr("main_logic.activity.llm_enrichment.derive_deep_search_query", derive)
    monkeypatch.setattr(pipeline, "enrich_topic_materials_online", enrich)
    yield managers, fallback
    register_research_resolver(None)


@pytest.mark.asyncio
async def test_role_branch_with_real_familiar_loop_and_cache(tmp_path, local):
    managers, legacy = local
    manager = managers["A"]
    audio = Document("Winter music", "https://example.invalid/music", "", "music")
    extra = Document("Winter video", "https://example.invalid/video", "", "video")
    provider = FakeProvider([
        _tool(1, "search", query="Winter"),
        _tool(2, "read", id="1"),
        _tool(3, "search", query="Credits"),
        _reply(media_intent=["music"], links=[{"url": "unobserved"}]),
    ])
    assert topic_research.install_local_research(
        manager, provider=provider, model="fake", system="offline", documents=(*DOCS, audio, extra),
    )
    owner = get_runtime(manager)
    path = tmp_path / "topic_signals.json"
    pool = TopicHookPool(signal_store_path=path)
    material = _candidate()
    await pool._deepen_material("A", material, "en")
    assert len(provider.calls) == 4
    assert DOCS[0].body in provider.calls[2][2][-1].text
    assert json.loads(provider.calls[3][2][-1].text) == [{"id": "4", "title": "Credits"}]
    assert material["media_intent"] == ["music"]
    assert [row["url"] for row in material["material_hint"]["links"]] == [d.url for d in (*DOCS, audio)]
    assert len(owner.kernel.list_sessions()) == 1
    reopened = TopicHookPool(signal_store_path=path)
    cached = _candidate()
    await reopened._deepen_material("A", cached, "en")
    await reopened._deepen_material("A", cached, "en")
    assert cached == material
    assert not legacy and len(provider.calls) == 4
    other = _candidate()
    await reopened._deepen_material("B", other, "en")
    assert legacy == ["derive", "enrich"]
    assert other["material_hint"]["summary"] == "floor"
    await reopened.purge_all_accumulated_signals_async()
    assert list(tmp_path.iterdir()) == [path.with_suffix(".research.sqlite3")]


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["NEKO_ROLE_RUNTIME", "NEKO_RESEARCH"])
async def test_disabled_and_missing_executor_restore_legacy_once(local, monkeypatch, flag):
    managers, fallback = local
    monkeypatch.delenv(flag)
    assert not topic_research.install_local_research(
        managers["A"], provider=object(), model="fake", system="offline", documents=DOCS
    )
    pool = TopicHookPool()
    material = _candidate()
    for _ in range(2):
        await pool._deepen_material("A", material, "en")
    assert material["material_hint"]["summary"] == "floor"
    assert fallback == ["derive", "enrich"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["purge", "interrupt", "timeout", "deadline", "empty", "cancel"])
async def test_stale_or_failed_work_is_not_published(tmp_path, local, monkeypatch, mode):
    managers, fallback = local
    manager = managers["A"]
    owner = get_runtime(manager)
    started = asyncio.Event()
    done = asyncio.Event()

    async def wait_in_request():
        started.set()
        await done.wait()

    async def execute(brief, session):
        key = session.observe({"title": DOCS[0].title, "url": DOCS[0].url})
        await session.request(wait_in_request)
        return session.report("new", "angle", [] if mode == "empty" else [key])

    outer_timeouts: list[tuple[float | None, asyncio.Timeout]] = []
    if mode == "deadline":
        # Trigger the real total-budget timeout deterministically once execute is
        # inside session.request, instead of racing a 50ms timer against the
        # threadpool cache read that runs before execute starts.
        real_timeout = asyncio.timeout

        def capture_timeout(delay):
            cm = real_timeout(delay)
            outer_timeouts.append((delay, cm))
            return cm

        patch_module_asyncio(monkeypatch, topic_research_module, timeout=capture_timeout)

    binding = ResearchBinding(owner, execute, Budget(
        per_call=0.05 if mode == "timeout" else 6,
        total=24,
    ))
    path = tmp_path / "topic_signals.json"
    pool = TopicHookPool(signal_store_path=path, research_resolver=lambda _: binding)
    material = _candidate()
    task = asyncio.create_task(pool._deepen_material("A", material, "en"))
    status = None
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        if mode == "purge":
            await pool.purge_accumulated_signals_async("A")
        if mode == "interrupt":
            interrupt(manager)
        if mode == "deadline":
            assert len(outer_timeouts) == 1
            delay, deadline_cm = outer_timeouts[0]
            assert delay == binding.budget.total
            deadline_cm.reschedule(asyncio.get_running_loop().time())
        if mode == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=5)
        else:
            if mode not in ("timeout", "deadline"):
                done.set()
            status = await asyncio.wait_for(task, timeout=5)
    finally:
        done.set()
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    expected_status = {
        "purge": "interrupted",
        "interrupt": "interrupted",
        "timeout": "fallback",
        "deadline": "timeout",
        "empty": "fallback",
    }
    if mode != "cancel":
        assert status == expected_status[mode]
    assert fallback == (["derive", "enrich"] if mode in ("empty", "timeout") else [])
    assert material["material_hint"]["summary"] == "floor"
    assert len(owner.kernel.list_sessions()) == 1
    assert not path.with_suffix(".research.sqlite3").exists()


@pytest.mark.asyncio
async def test_deadline_during_cache_read_skips_executor_and_fallback(tmp_path, local, monkeypatch):
    """Total deadline firing while reading the cache returns timeout without running execute or fallback."""
    managers, fallback = local
    manager = managers["A"]
    owner = get_runtime(manager)
    loop = asyncio.get_running_loop()
    read_started = threading.Event()
    read_entered = asyncio.Event()
    release_read = threading.Event()
    read_exited = threading.Event()
    executed = []

    def hold_read(self, name, role_id, brief):
        read_started.set()
        loop.call_soon_threadsafe(read_entered.set)
        try:
            release_read.wait(timeout=5)
            return None
        finally:
            read_exited.set()

    async def execute(brief, session):
        executed.append(brief.interest)
        return None

    outer_timeouts: list[tuple[float | None, asyncio.Timeout]] = []
    real_timeout = asyncio.timeout

    def capture_timeout(delay):
        cm = real_timeout(delay)
        outer_timeouts.append((delay, cm))
        return cm

    monkeypatch.setattr(ResearchStore, "read", hold_read)
    patch_module_asyncio(monkeypatch, topic_research_module, timeout=capture_timeout)

    binding = ResearchBinding(owner, execute, Budget(per_call=6, total=24))
    path = tmp_path / "topic_signals.json"
    pool = TopicHookPool(signal_store_path=path, research_resolver=lambda _: binding)
    material = _candidate()
    task = asyncio.create_task(pool._deepen_material("A", material, "en"))
    try:
        await asyncio.wait_for(read_entered.wait(), timeout=5)
        assert len(outer_timeouts) == 1
        delay, deadline_cm = outer_timeouts[0]
        assert delay == binding.budget.total
        deadline_cm.reschedule(loop.time())
        status = await asyncio.wait_for(task, timeout=5)
    finally:
        release_read.set()
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        if read_started.is_set():
            assert read_exited.wait(timeout=5)

    assert status == "timeout"
    assert executed == []
    assert fallback == []
    assert material["material_hint"]["summary"] == "floor"
    assert len(owner.kernel.list_sessions()) == 1
    assert not path.with_suffix(".research.sqlite3").exists()


@pytest.mark.asyncio
async def test_media_intent_respects_registered_kinds_only():
    calls = []

    def fetcher(kind):
        async def fetch(query, limit):
            calls.append(kind)
            return {"success": False}
        return fetch

    registry = {k: fetcher(k) for k in ("video", "meme", "music")}
    for intent, expected in ((None, ["video", "meme"]), ([], []),
                             (["music", "music", "unknown"], ["music"])):
        calls.clear()
        await enrich_topic_materials_online(
            [{"interest": "Winter", "keywords": ["Winter"]}],
            fetchers=registry, media_intent=intent,
        )
        assert calls == expected


@pytest.mark.asyncio
async def test_four_request_exhaustion_leaves_one_legacy_attempt(local):
    managers, legacy = local
    provider = FakeProvider([_tool(i, "search", query="Winter") for i in range(5)])
    assert topic_research.install_local_research(
        managers["A"], provider=provider, model="fake", system="offline", documents=DOCS,
    )
    pool = TopicHookPool()
    material = _candidate()
    await pool._deepen_material("A", material, "en")
    await pool._deepen_material("A", material, "en")
    assert len(provider.calls) == 4
    assert legacy == ["derive", "enrich"]
    assert material["material_hint"] == {"summary": "floor"}
