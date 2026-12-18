"""Fit only the material handed to the real topic partition, not the saved finding."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.research.session import Brief
from main_logic.role_runtime.runtime import get_runtime
from main_logic.topic.research import ResearchBinding, TopicResearch


@pytest.mark.asyncio
@pytest.mark.parametrize("padding", ["a", "文"])
async def test_large_report_keeps_sources_in_the_published_and_cached_material(tmp_path, monkeypatch, padding):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr("main_logic.role_runtime.runtime._identity", lambda manager: "role-a")
    manager = SimpleNamespace(lanlan_name="A")
    owner = get_runtime(manager)
    brief = Brief("专辑", "zh-CN")
    summary, angle = "曲" * 640, "乐" * 160
    rows = [
        {"title": str(i) + "歌" * 159, "url": f"https://example.invalid/{i}/".ljust(1024, padding)}
        for i in range(4)
    ]

    async def execute(brief, session):
        sources = await session.request(lambda: asyncio.sleep(0, result=rows))
        return session.report(summary, angle, [session.observe(row) for row in sources])

    fallback = AsyncMock()
    research = TopicResearch(tmp_path / "signals.json", lambda name: ResearchBinding(owner, execute))
    try:
        for expected in ("researched", "cached"):
            material = {"interest": brief.interest}
            result = await research.prepare("A", material, brief.lang, current=lambda: True, fallback=fallback)
            assert result == expected
            fallback.assert_not_awaited()
            assert len(json.dumps(material, ensure_ascii=False, separators=(",", ":")).encode()) <= 8192
            assert material["online_angle"] == angle
            assert material["material_hint"]["summary"] == summary
            links = material["material_hint"]["links"]
            assert len(links) == (4 if padding == "a" else 1)
            for link, row in zip(links, rows):
                assert link["url"] == row["url"]
                assert link["title"] and row["title"].startswith(link["title"])
        saved = research._store.read("A", owner.kernel.role_id, brief)
        assert [(ref.title, ref.url) for ref in saved.sources] == [(r["title"], r["url"]) for r in rows]
    finally:
        await owner.aclose()
