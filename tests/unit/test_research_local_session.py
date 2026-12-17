import asyncio
from dataclasses import replace

import pytest

from main_logic.research.session import Brief, Budget, ResearchSession
from main_logic.research.store import ResearchStore


BRIEF = Brief("album", "en", ("winter",))
SOURCE = {"title": "Winter", "url": "https://example.invalid/winter"}


async def _work(brief, session):
    row = await session.request(lambda: asyncio.sleep(0, result=SOURCE))
    key = session.observe(row)
    assert key == session.observe(row)
    return session.report("Two tracks", "Piano", ["missing", key, key], ["meme", "unsupported"])


@pytest.mark.asyncio
async def test_report_requires_observed_evidence_and_single_use():
    session = ResearchSession()
    assert session.report("claim", "angle", ["missing"]) is None
    finding = await session.run(BRIEF, _work)
    assert finding.material(BRIEF)["material_hint"]["links"] == [dict(SOURCE, type="article")]
    assert finding.media_intent == ("meme",)
    with pytest.raises(RuntimeError):
        await session.run(BRIEF, _work)

    async def fabricated(brief, task):
        await _work(brief, task)
        return replace(finding, summary="unknown")

    assert await ResearchSession().run(BRIEF, fabricated) is None


@pytest.mark.asyncio
async def test_attempt_budget_timeout_and_cancellation():
    starts = []

    async def request():
        starts.append(1)
        raise LookupError

    async def use_all(brief, session):
        for _ in range(5):
            with pytest.raises(LookupError):
                await session.request(request)

    with pytest.raises(TimeoutError):
        await ResearchSession().run(BRIEF, use_all)
    assert len(starts) == 4

    async def wait(brief, session):
        return await session.request(lambda: asyncio.sleep(60))

    for budget in (Budget(total=0.01), Budget(per_call=0.01)):
        with pytest.raises(TimeoutError):
            await ResearchSession(budget).run(BRIEF, wait)
    task = asyncio.create_task(ResearchSession().run(BRIEF, wait))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_restart_deduplication_role_cleanup_and_expiration(tmp_path):
    path = tmp_path / "evidence.db"
    now = [0.0]
    store = ResearchStore(path, clock=lambda: now[0])
    assert store.read("A", "id1", BRIEF) is None
    assert not path.exists()
    finding = await ResearchSession().run(BRIEF, _work)
    assert not store.save("A", "id1", BRIEF, finding, current=lambda: False)
    assert store.save("A", "id1", BRIEF, finding, current=lambda: True)
    assert not store.save("A", "id1", BRIEF, finding, current=lambda: True)
    reopened = ResearchStore(path, clock=lambda: now[0])
    assert reopened.read("A", "id1", BRIEF) == finding
    assert reopened.read("A", "id2", BRIEF) is None
    assert reopened.read("A", "id1", replace(BRIEF, lang="de")) is None
    assert reopened.save("B", "id2", BRIEF, finding, current=lambda: True)
    reopened.purge("A")
    assert reopened.read("A", "id1", BRIEF) is None
    assert reopened.read("B", "id2", BRIEF) == finding
    now[0] += 30 * 86400
    assert reopened.read("B", "id2", BRIEF) is None


@pytest.mark.asyncio
async def test_cache_caps(tmp_path):
    path = tmp_path / "evidence.db"
    finding = await ResearchSession().run(BRIEF, _work)
    for options in ({"max_record_bytes": 1}, {"max_bytes": 1}):
        store = ResearchStore(path, **options)
        assert not store.save("A", "one", BRIEF, finding, current=lambda: True)
    for options in ({"max_records": 1}, {"max_bytes": 280}):
        store = ResearchStore(path, **options)
        assert store.save("A", "one", BRIEF, finding, current=lambda: True)
        assert store.save("B", "two", BRIEF, finding, current=lambda: True)
        assert store.read("A", "one", BRIEF) is None
        assert store.read("B", "two", BRIEF) == finding
        store.purge()
        assert store.read("B", "two", BRIEF) is None


@pytest.mark.parametrize(
    ("angle", "summary", "expected"),
    [
        ("", "First conclusion", "First conclusion"),
        (" \t", "Next" + "x" * 156 + "tail", "Next" + "x" * 156),
        ("Keep the angle", "Unquoted conclusion", "Keep the angle"),
    ],
    ids=["empty", "blank-truncated", "existing"],
)
def test_report_projects_a_short_topic_hint_only_when_angle_missing(angle, summary, expected):
    from main_logic.research.session import Finding, Source
    from main_logic.topic.delivery import build_topic_hook_callback

    brief = Brief("Piano", "en", ("Piano",))
    evidence = Source("Fixture", "urn:fixture:note")
    finding = Finding(summary, angle, (evidence,), ())
    material = {"hook_id": "piano-1", "interest": brief.interest}
    material.update(finding.material(brief))
    callback = build_topic_hook_callback(material, lang=brief.lang)

    assert material["online_angle"] == expected
    assert expected in callback["detail"]
    if expected != summary:
        assert summary not in callback["detail"]
    assert callback["metadata"]["hook_id"] == callback["coalesce_key"] == "piano-1"
    assert material["material_hint"]["summary"] == summary
    assert material["material_hint"]["links"][0]["url"] == evidence.url
    assert finding.online_angle == angle
