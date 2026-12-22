"""Regression cases for the local research partition and its optional cache."""

import sqlite3
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.research.store import ResearchStore
from main_logic.role_runtime.runtime import get_runtime
from main_logic.topic.pipeline import TopicHookPool
from main_logic.topic.research import ResearchBinding
from tests.unit.test_topic_research_prepared import BRIEF, REPORT, _candidate, _role

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def role(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    owner = get_runtime(_role())
    try:
        yield owner
    finally:
        await owner.aclose()


async def _report(brief, session):
    async with session.turn():
        ids = [session.observe({"title": ref.title, "url": ref.url}) for ref in REPORT.sources]
    return session.report(REPORT.summary, REPORT.online_angle, ids)


def _pool(tmp_path, owner, execute, monkeypatch):
    signals = tmp_path / "topic_signals.json"
    binding = ResearchBinding(owner, execute)
    pool = TopicHookPool(signal_store_path=signals, research_resolver=lambda name: binding)
    monkeypatch.setattr(pool, "_deepen_single", AsyncMock())
    return pool, ResearchStore(signals.with_suffix(".research.sqlite3"))


@pytest.mark.parametrize("error", [sqlite3.OperationalError("busy"), OSError("full")])
async def test_optional_write_failure_keeps_the_published_report(tmp_path, role, monkeypatch, error):
    pool, store = _pool(tmp_path, role, _report, monkeypatch)
    save = Mock(side_effect=error)
    monkeypatch.setattr(ResearchStore, "save", save)
    candidate = _candidate()

    assert await pool._deepen_material("A", candidate, "en") == "researched"
    save.assert_called_once()
    pool._deepen_single.assert_not_awaited()
    assert candidate["material_hint"] == REPORT.material(BRIEF)["material_hint"]
    assert not store.path.exists()


@pytest.mark.parametrize("fault", ["database", "filesystem"])
async def test_optional_read_failure_uses_the_executor(tmp_path, role, monkeypatch, fault):
    pool, store = _pool(tmp_path, role, _report, monkeypatch)
    if fault == "database":
        store.path.write_bytes(b"broken sqlite file")
    else:
        monkeypatch.setattr(ResearchStore, "read", Mock(side_effect=OSError("read failed")))
    candidate = _candidate()

    assert await pool._deepen_material("A", candidate, "en") == "researched"
    pool._deepen_single.assert_not_awaited()
    assert candidate["material_hint"] == REPORT.material(BRIEF)["material_hint"]


async def test_reload_between_checks_discards_stale_report(tmp_path, role, monkeypatch):
    async def reload(brief, session):
        result = await _report(brief, session)
        role.manager._reload_generation = role.reload_generation + 1
        return result

    pool, store = _pool(tmp_path, role, reload, monkeypatch)
    candidate = _candidate()
    assert await pool._deepen_material("A", candidate, "en") == "interrupted"
    pool._deepen_single.assert_not_awaited()
    assert candidate["material_hint"] == {"summary": "floor"}
    assert not store.path.exists()
    assert get_runtime(role.manager) is role


@pytest.mark.parametrize("scope", ["A", None])
async def test_failed_clear_hides_cache_until_explicit_retry(tmp_path, role, monkeypatch, scope):
    pool, store = _pool(tmp_path, role, None, monkeypatch)
    uid = role.kernel.role_id
    assert store.save("A", uid, BRIEF, REPORT, current=lambda: True)
    with monkeypatch.context() as patch:
        patch.setattr(ResearchStore, "purge", Mock(side_effect=sqlite3.OperationalError("busy")))
        pool._research.purge(scope)

    assert store.read("A", uid, BRIEF) == REPORT
    assert await pool._deepen_material("A", _candidate(), "en") == "missing_executor"
    await pool._research.purge_async(scope)
    assert store.read("A", uid, BRIEF) is None

    assert store.save("A", uid, BRIEF, REPORT, current=lambda: True)
    assert await pool._deepen_material("A", _candidate(), "en") == "cached"
