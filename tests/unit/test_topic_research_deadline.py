"""Hermetic tests for TopicResearch.prepare total-deadline boundary handling.

Exercises the real TopicHookPool -> TopicResearch.prepare -> TopicResearch._run
-> Partition.work/wait_read -> ResearchSession / ResearchStore pipeline when the
outer total budget expires in the same event-loop turn before asyncio's timer
callback cancels the outer task.
"""
from __future__ import annotations

import asyncio
from contextlib import suppress
from types import SimpleNamespace

import pytest

from app.main_server import topic_research
from main_logic.research.session import Brief, Budget, Finding, Source
from main_logic.research.store import ResearchStore
from main_logic.role_runtime.runtime import get_runtime, interrupt
from main_logic.topic import pipeline, research as topic_research_module
from main_logic.topic.pipeline import TopicHookPool
from main_logic.topic.research import ResearchBinding, register_research_resolver
from tests.fake_clock import patch_module_asyncio


def _candidate() -> dict:
    return {
        "interest": "Winter",
        "keywords": ["Winter"],
        "material_hint": {"summary": "floor"},
    }


def _brief() -> Brief:
    return Brief("Winter", "en", ("Winter",), "")


def _finding(*, media_intent: tuple[str, ...] = ("video",)) -> Finding:
    return Finding(
        summary="Researched winter summary",
        online_angle="Winter angle",
        sources=(Source("Winter", "https://example.invalid/1", "article"),),
        media_intent=media_intent,
    )


class _WaitReadProxy:
    """Thin proxy over the research Partition that fires a hook when wait_read exits."""

    def __init__(self, target, on_exit):
        self._target = target
        self._on_exit = on_exit

    def __getattr__(self, name):
        return getattr(self._target, name)

    async def wait_read(self, *args, **kwargs):
        try:
            result = await self._target.wait_read(*args, **kwargs)
        except BaseException:
            self._on_exit()
            raise
        self._on_exit()
        return result


def _capture_outer_timeout(monkeypatch, **extra_asyncio_overrides):
    """Capture the real asyncio.Timeout created by TopicResearch.prepare."""
    real_timeout = asyncio.timeout
    captured: list[tuple[float | None, asyncio.Timeout]] = []

    def spy_timeout(delay):
        cm = real_timeout(delay)
        captured.append((delay, cm))
        return cm

    patch_module_asyncio(
        monkeypatch,
        topic_research_module,
        timeout=spy_timeout,
        **extra_asyncio_overrides,
    )
    return captured


@pytest.fixture
async def env(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_RESEARCH", "1")
    monkeypatch.setattr(
        "main_logic.role_runtime.runtime._identity",
        lambda m: "role-" + m.lanlan_name,
    )
    managers = {name: SimpleNamespace(lanlan_name=name) for name in ("A", "B")}
    topic_research.register_topic_research(managers.get)
    fallback: list[str] = []

    async def derive(**kwargs):
        fallback.append("derive")
        return "Winter"

    async def enrich(rows, **kwargs):
        fallback.append("enrich")
        return [dict(rows[0], material_hint={"summary": "deep-fallback"})]

    monkeypatch.setattr("main_logic.activity.llm_enrichment.derive_deep_search_query", derive)
    monkeypatch.setattr(pipeline, "enrich_topic_materials_online", enrich)
    try:
        yield managers, fallback
    finally:
        register_research_resolver(None)
        for manager in managers.values():
            if owner := getattr(manager, "_role_runtime", None):
                await owner.aclose()


@pytest.mark.asyncio
async def test_cache_miss_reaching_deadline_skips_executor_and_fallback(tmp_path, env, monkeypatch):
    """When store.read finishes at the total deadline, neither execute nor fallback starts."""
    managers, fallback = env
    owner = get_runtime(managers["A"])
    loop = asyncio.get_running_loop()
    executed: list[bool] = []
    real_to_thread = asyncio.to_thread
    captured: list[tuple[float | None, asyncio.Timeout]] = []

    async def expire_after_cache_read(fn, *args, **kwargs):
        res = await real_to_thread(fn, *args, **kwargs)
        assert len(captured) == 1
        captured[0][1].reschedule(loop.time())
        return res

    captured = _capture_outer_timeout(monkeypatch, to_thread=expire_after_cache_read)

    async def execute(brief, session):
        executed.append(True)
        return None

    binding = ResearchBinding(owner, execute, Budget(per_call=6.0, total=24.0))
    path = tmp_path / "topic_signals.json"
    pool = TopicHookPool(signal_store_path=path, research_resolver=lambda _: binding)
    material = _candidate()

    status = await asyncio.wait_for(pool._deepen_material("A", material, "en"), timeout=5)

    assert len(captured) == 1
    assert captured[0][0] == binding.budget.total
    assert status == "timeout"
    assert executed == []
    assert fallback == []
    assert material["material_hint"]["summary"] == "floor"
    assert len(owner.kernel.list_sessions()) == 1
    assert not path.with_suffix(".research.sqlite3").exists()
    assert await pool._deepen_material("A", material, "en") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "inner_timeout",
        "empty_result",
        "missing_executor",
        "finding_with_local_media",
        "cached_hit",
    ],
)
async def test_wait_read_exiting_at_deadline_blocks_fallback_and_publication(
    tmp_path, env, monkeypatch, case
):
    """If wait_read finishes at/after the total deadline, skip fallback, media fetch, and publish."""
    managers, fallback = env
    owner = get_runtime(managers["A"])
    loop = asyncio.get_running_loop()
    path = tmp_path / "topic_signals.json"
    sqlite_path = path.with_suffix(".research.sqlite3")
    executed: list[bool] = []
    enrich_calls: list[list[dict]] = []
    media_calls: list[str] = []
    published: list[dict] = []

    real_publish = owner.kernel.publish

    def spy_publish(branch, payload, **kwargs):
        published.append(dict(payload))
        return real_publish(branch, payload, **kwargs)

    monkeypatch.setattr(owner.kernel, "publish", spy_publish)

    real_enrich = topic_research_module.enrich_topic_materials_online

    async def spy_enrich(rows, **kwargs):
        enrich_calls.append(list(rows))
        return await real_enrich(rows, **kwargs)

    monkeypatch.setattr(topic_research_module, "enrich_topic_materials_online", spy_enrich)

    if case == "cached_hit":
        store = ResearchStore(sqlite_path)
        assert store.save("A", owner.kernel.role_id, _brief(), _finding(), current=lambda: True)

    async def fetch_video(query, limit):
        media_calls.append(query)
        return {"success": True, "url": "https://example.invalid/video", "title": "Video"}

    async def execute(brief, session):
        executed.append(True)
        if case == "inner_timeout":
            raise TimeoutError("research budget exhausted")
        if case == "empty_result":
            return None
        key = session.observe({"title": "Winter", "url": "https://example.invalid/1"})

        async def ok():
            return "ok"

        await session.request(ok)
        return session.report(
            "Researched winter summary",
            "Winter angle",
            [key],
            media_intent=("video",),
        )

    captured = _capture_outer_timeout(monkeypatch)

    def expire_on_wait_read_exit():
        assert len(captured) == 1
        captured[0][1].reschedule(loop.time())

    monkeypatch.setattr(
        topic_research_module,
        "_PARTITION",
        _WaitReadProxy(topic_research_module._PARTITION, expire_on_wait_read_exit),
    )

    binding = ResearchBinding(
        owner,
        None if case == "missing_executor" else execute,
        Budget(per_call=6.0, total=24.0),
        local_media={"video": fetch_video}
        if case in ("finding_with_local_media", "cached_hit")
        else None,
    )
    pool = TopicHookPool(signal_store_path=path, research_resolver=lambda _: binding)
    material = _candidate()

    status = await asyncio.wait_for(pool._deepen_material("A", material, "en"), timeout=5)

    assert len(captured) == 1
    assert captured[0][0] == binding.budget.total
    assert status == "timeout"
    assert fallback == []
    assert enrich_calls == []
    assert media_calls == []
    assert published == []
    assert material["material_hint"]["summary"] == "floor"
    assert len(owner.kernel.list_sessions()) == 1
    if case == "cached_hit":
        assert executed == []
    else:
        assert not sqlite_path.exists()
    assert await pool._deepen_material("A", material, "en") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("with_store", [False, True])
async def test_local_media_overrunning_deadline_never_publishes(
    tmp_path, env, monkeypatch, with_store
):
    """If local_media enrichment finishes at/after the total deadline, do not publish or save."""
    managers, fallback = env
    owner = get_runtime(managers["A"])
    loop = asyncio.get_running_loop()
    media_calls: list[str] = []
    published: list[dict] = []

    real_publish = owner.kernel.publish

    def spy_publish(branch, payload, **kwargs):
        published.append(dict(payload))
        return real_publish(branch, payload, **kwargs)

    monkeypatch.setattr(owner.kernel, "publish", spy_publish)
    captured = _capture_outer_timeout(monkeypatch)
    real_enrich = topic_research_module.enrich_topic_materials_online

    async def enrich_overrunning_deadline(rows, **kwargs):
        enriched = await real_enrich(rows, **kwargs)
        assert len(captured) == 1
        captured[0][1].reschedule(loop.time())
        return enriched

    monkeypatch.setattr(
        topic_research_module,
        "enrich_topic_materials_online",
        enrich_overrunning_deadline,
    )

    async def fetch_video(query, limit):
        media_calls.append(query)
        return {"success": True, "url": "https://example.invalid/video", "title": "Video"}

    async def execute(brief, session):
        key = session.observe({"title": "Winter", "url": "https://example.invalid/1"})

        async def ok():
            return "ok"

        await session.request(ok)
        return session.report(
            "Researched winter summary",
            "Winter angle",
            [key],
            media_intent=("video",),
        )

    path = (tmp_path / "topic_signals.json") if with_store else None
    binding = ResearchBinding(
        owner,
        execute,
        Budget(per_call=6.0, total=24.0),
        local_media={"video": fetch_video},
    )
    pool = TopicHookPool(signal_store_path=path, research_resolver=lambda _: binding)
    material = _candidate()

    status = await asyncio.wait_for(pool._deepen_material("A", material, "en"), timeout=5)

    assert status == "timeout"
    assert media_calls == ["Winter"]
    assert fallback == []
    assert published == []
    assert material["material_hint"]["summary"] == "floor"
    assert len(owner.kernel.list_sessions()) == 1
    if path is not None:
        assert not path.with_suffix(".research.sqlite3").exists()
    assert await pool._deepen_material("A", material, "en") is None


@pytest.mark.asyncio
async def test_fallback_overrunning_deadline_preserves_floor_and_returns_timeout(
    tmp_path, env, monkeypatch
):
    """If fallback completes at/after the total deadline, keep floor and return timeout."""
    managers, fallback = env
    owner = get_runtime(managers["A"])
    loop = asyncio.get_running_loop()
    captured = _capture_outer_timeout(monkeypatch)

    async def execute(brief, session):
        return None

    async def late_enrich(rows, **kwargs):
        fallback.append("enrich")
        assert len(captured) == 1
        captured[0][1].reschedule(loop.time())
        return [dict(rows[0], material_hint={"summary": "late-fallback"})]

    monkeypatch.setattr(pipeline, "enrich_topic_materials_online", late_enrich)
    path = tmp_path / "topic_signals.json"
    binding = ResearchBinding(owner, execute, Budget(per_call=6.0, total=24.0))
    pool = TopicHookPool(signal_store_path=path, research_resolver=lambda _: binding)
    material = _candidate()

    status = await asyncio.wait_for(pool._deepen_material("A", material, "en"), timeout=5)

    assert status == "timeout"
    assert fallback == ["derive", "enrich"]
    assert material["material_hint"]["summary"] == "floor"
    assert len(owner.kernel.list_sessions()) == 1
    assert not path.with_suffix(".research.sqlite3").exists()
    assert await pool._deepen_material("A", material, "en") is None


@pytest.mark.asyncio
async def test_cache_save_overrunning_deadline_preserves_floor_and_returns_timeout(
    tmp_path, env, monkeypatch
):
    """If store.save completes at/after the total deadline, keep floor and return timeout."""
    managers, fallback = env
    owner = get_runtime(managers["A"])
    loop = asyncio.get_running_loop()
    real_to_thread = asyncio.to_thread
    save_calls: list[bool] = []
    captured: list[tuple[float | None, asyncio.Timeout]] = []

    async def expire_after_cache_save(fn, *args, **kwargs):
        res = await real_to_thread(fn, *args, **kwargs)
        if getattr(fn, "__name__", None) == "save":
            save_calls.append(True)
            assert len(captured) == 1
            captured[0][1].reschedule(loop.time())
        return res

    captured = _capture_outer_timeout(monkeypatch, to_thread=expire_after_cache_save)

    async def execute(brief, session):
        key = session.observe({"title": "Winter", "url": "https://example.invalid/1"})

        async def ok():
            return "ok"

        await session.request(ok)
        return session.report("Researched winter summary", "Winter angle", [key])

    path = tmp_path / "topic_signals.json"
    binding = ResearchBinding(owner, execute, Budget(per_call=6.0, total=24.0))
    pool = TopicHookPool(signal_store_path=path, research_resolver=lambda _: binding)
    material = _candidate()

    status = await asyncio.wait_for(pool._deepen_material("A", material, "en"), timeout=5)

    assert save_calls == [True]
    assert status == "timeout"
    assert fallback == []
    assert material["material_hint"]["summary"] == "floor"
    assert len(owner.kernel.list_sessions()) == 1
    assert await pool._deepen_material("A", material, "en") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage",
    ["inner_timeout", "local_media_cancelled", "local_media_boundary", "cache_save", "fallback"],
)
async def test_interruption_still_takes_priority_over_deadline_boundary(
    tmp_path, env, monkeypatch, stage
):
    """Interruption must keep precedence over timeout so deep_search_done is cleared for retry."""
    managers, fallback = env
    manager = managers["A"]
    owner = get_runtime(manager)
    loop = asyncio.get_running_loop()
    real_to_thread = asyncio.to_thread
    save_calls: list[bool] = []
    captured: list[tuple[float | None, asyncio.Timeout]] = []

    if stage == "cache_save":
        async def interrupt_after_cache_save(fn, *args, **kwargs):
            res = await real_to_thread(fn, *args, **kwargs)
            if getattr(fn, "__name__", None) == "save":
                save_calls.append(True)
                assert len(captured) == 1
                interrupt(manager)
                captured[0][1].reschedule(loop.time())
            return res

        captured = _capture_outer_timeout(monkeypatch, to_thread=interrupt_after_cache_save)
    else:
        captured = _capture_outer_timeout(monkeypatch)

    async def fetch_video(query, limit):
        if stage == "local_media_cancelled":
            interrupt(manager)
            captured[0][1].reschedule(loop.time())
        return {"success": True, "url": "https://example.invalid/video", "title": "Video"}

    if stage == "local_media_boundary":
        real_enrich = topic_research_module.enrich_topic_materials_online

        async def interrupted_enrich(rows, **kwargs):
            enriched = await real_enrich(rows, **kwargs)
            interrupt(manager)
            captured[0][1].reschedule(loop.time())
            return enriched

        monkeypatch.setattr(
            topic_research_module, "enrich_topic_materials_online", interrupted_enrich
        )

    async def execute(brief, session):
        if stage == "inner_timeout":
            raise TimeoutError("research budget exhausted")
        if stage == "fallback":
            return None
        key = session.observe({"title": "Winter", "url": "https://example.invalid/1"})

        async def ok():
            return "ok"

        await session.request(ok)
        return session.report(
            "Researched winter summary",
            "Winter angle",
            [key],
            media_intent=("video",),
        )

    if stage == "inner_timeout":
        def interrupt_and_expire():
            interrupt(manager)
            captured[0][1].reschedule(loop.time())

        monkeypatch.setattr(
            topic_research_module,
            "_PARTITION",
            _WaitReadProxy(topic_research_module._PARTITION, interrupt_and_expire),
        )

    if stage == "fallback":
        async def interrupted_late_enrich(rows, **kwargs):
            fallback.append("enrich")
            interrupt(manager)
            captured[0][1].reschedule(loop.time())
            return [dict(rows[0], material_hint={"summary": "late-fallback"})]

        monkeypatch.setattr(pipeline, "enrich_topic_materials_online", interrupted_late_enrich)

    path = tmp_path / "topic_signals.json"
    binding = ResearchBinding(
        owner,
        execute,
        Budget(per_call=6.0, total=24.0),
        local_media={"video": fetch_video}
        if stage in ("local_media_cancelled", "local_media_boundary")
        else None,
    )
    pool = TopicHookPool(signal_store_path=path, research_resolver=lambda _: binding)
    material = _candidate()

    status = await asyncio.wait_for(pool._deepen_material("A", material, "en"), timeout=5)

    assert status == "interrupted"
    assert material["material_hint"]["summary"] == "floor"
    assert "deep_search_done" not in material
    assert len(owner.kernel.list_sessions()) == 1
    if stage == "cache_save":
        assert save_calls == [True]
    else:
        assert not path.with_suffix(".research.sqlite3").exists()


@pytest.mark.asyncio
async def test_per_call_timeout_within_total_budget_still_runs_fallback(tmp_path, env):
    """A per_call timeout before the total deadline must still run and apply fallback."""
    managers, fallback = env
    owner = get_runtime(managers["A"])
    done = asyncio.Event()

    async def execute(brief, session):
        await session.request(done.wait)
        return None

    path = tmp_path / "topic_signals.json"
    binding = ResearchBinding(owner, execute, Budget(per_call=0.05, total=24.0))
    pool = TopicHookPool(signal_store_path=path, research_resolver=lambda _: binding)
    material = _candidate()

    task = asyncio.create_task(pool._deepen_material("A", material, "en"))
    try:
        status = await asyncio.wait_for(task, timeout=5)
    finally:
        done.set()
        if not task.done():
            task.cancel()
            with suppress(BaseException):
                await task

    assert status == "fallback"
    assert fallback == ["derive", "enrich"]
    assert material["material_hint"]["summary"] == "deep-fallback"
    assert len(owner.kernel.list_sessions()) == 1
    assert not path.with_suffix(".research.sqlite3").exists()
