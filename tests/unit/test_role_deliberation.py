"""Offline scenarios for the shared v1 deliberation contract."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime.deliberation import (
    Advice,
    DeliberationRequest,
    DeliberationService,
    Evidence,
)

pytestmark = pytest.mark.asyncio
SAMPLE = json.loads(
    (Path(__file__).parents[1] / "fixtures/role_deliberation_v1.json").read_text("utf8")
)
RAW = json.dumps(SAMPLE["advice"], ensure_ascii=False)
FACTS = tuple(Evidence(**item) for item in SAMPLE["facts"])
_REQUEST_ARGS = ("A", "owner", "play", 1, 2, "expression", SAMPLE["question"], FACTS)
REQ = DeliberationRequest(*_REQUEST_ARGS, explicit=True)
SOURCES = ("expression", "specialist", "brainstem")


def make(reasoner, **limits):
    return DeliberationService(reasoner, is_current=lambda _: True, **limits)


class Clock:
    """Event-loop time that only the test moves. A stalled machine cannot spend a deadline."""

    now = 1000.0

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture
async def clock(monkeypatch, wall_clock_timeouts):
    clock = Clock()
    monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: clock.now)
    return clock


async def settled(awaitable):
    """Await work that needs no more time. Loop turns bound it, since the test clock never runs out."""
    task = asyncio.ensure_future(awaitable)
    for _ in range(50):
        if task.done():
            return task.result()
        await asyncio.sleep(0)
    task.cancel()
    pytest.fail("still waiting although no more time is needed")


async def test_request_requires_explicit_intent():
    reason = AsyncMock(return_value=RAW)
    service = make(reason)
    try:
        assert (await service.submit(replace(REQ, explicit=None)).wait()).status == "invalid"
        reason.assert_not_called()
        with pytest.raises(TypeError, match="explicit"):
            DeliberationRequest(*_REQUEST_ARGS)
    finally:
        await service.aclose()


@pytest.mark.parametrize("first", SOURCES)
async def test_each_source_independent_and_one_job_for_three(first):
    reason = AsyncMock(return_value=RAW)
    service = make(reason, max_calls=1, max_concurrent=1)
    ticket = service.submit(replace(REQ, source=first, explicit=first == "expression"))
    others = [
        service.submit(
            replace(REQ, source=s, explicit=s == "expression", question="不同措辞", facts=FACTS[::-1])
        )
        for s in SOURCES
        if s != first
    ]
    reason.assert_not_called()
    assert not ticket.merged
    assert all(t.merged and t.request_id == ticket.request_id for t in others)
    result = await ticket.wait()
    assert result.status == "ready" and isinstance(result.advice, Advice)
    assert result.advice.depends_on == ("appointment", "game_estimate")
    late = service.submit(REQ)
    assert late.merged
    for other in [*others, late]:
        assert await other.wait() == result
    reason.assert_awaited_once_with(REQ.question, {f.ref: f.value for f in FACTS})
    conflict = replace(REQ, facts=(replace(FACTS[0], value="新时间"), FACTS[1]))
    assert (await service.submit(conflict).wait()).status == "conflict"
    assert service.cancel(ticket.request_id)
    assert (await late.wait()).status == "cancelled"
    assert (await service.submit(REQ).wait()).status == "budget"
    await service.aclose()


@pytest.mark.parametrize(
    "change",
    [
        {"role_id": "B"},
        {"scope": "public"},
        {"purpose": "other"},
        {"intent_revision": 2},
        {"goal_revision": 3},
        {"facts": (replace(FACTS[0], version=3), FACTS[1])},
    ],
)
async def test_no_cross_scope_or_revision_reuse(change):
    reason = AsyncMock(return_value=RAW)
    service = make(reason)
    first = service.submit(REQ)
    other = service.submit(replace(REQ, **change))
    assert first.request_id != other.request_id
    assert (await other.wait()).status == "ready"
    assert reason.await_count == 2
    await service.aclose()


@pytest.mark.parametrize(
    "change",
    [
        {"source": "plugin"},
        {"source": "brainstem", "explicit": True},
        {"scope": ""},
        {"purpose": " "},
        {"role_id": ""},
        {"goal_revision": True},
        {"intent_revision": -1},
        {"question": "a" * 513},
        {"ttl": float("nan")},
        {"ttl": 0},
        {"facts": ()},
        {"facts": FACTS * 2},
        {"facts": (replace(FACTS[0], ref="a b"),)},
        {"facts": (replace(FACTS[0], version=-1),)},
        {"facts": tuple(Evidence(str(i), 1, "a" * 512) for i in range(5))},
    ],
)
async def test_reject_invalid_request_and_unbounded_input(change):
    reason = AsyncMock(return_value=RAW)
    service = make(reason)
    assert (await service.submit(replace(REQ, **change)).wait()).status == "invalid"
    reason.assert_not_called()
    await service.aclose()


@pytest.mark.parametrize("label, newline", [("json", "\n"), ("", "\r\n")])
async def test_single_fenced_advice_preserves_the_whole_object(label, newline):
    raw = newline.join([f"```{label}", RAW, "```"])
    reason = AsyncMock(return_value=f" \t{raw}\n")
    service = make(reason)
    try:
        result = await service.submit(REQ).wait()
        assert result.status == "ready"
        expected = SAMPLE["advice"]
        assert result.advice == Advice(**(expected | {"depends_on": tuple(expected["depends_on"])}))
        reason.assert_awaited_once()
    finally:
        await service.aclose()


@pytest.mark.parametrize(
    "raw",
    [
        "{}",
        "null",
        "[]",
        "[" * 2000,
        RAW * 50,
        RAW + "more",
        '{"judgment":"x",' + RAW[1:],
        f"```json\n{RAW}",
        f"{RAW}\n```",
        f"```json\n{RAW}\n```\n```\n{RAW}\n```",
        f"note\n```json\n{RAW}\n```",
        f"```json\n{RAW}\n```\nmore",
        f"```python\n{RAW}\n```",
        f"```json\n{RAW.ljust(8192)}\n```",
        '```json\n{"judgment":"x",' + RAW[1:] + "\n```",
        "```\n" + json.dumps(SAMPLE["advice"] | {"depends_on": ["other"]}) + "\n```",
        *(
            json.dumps(SAMPLE["advice"] | change)
            for change in [
                {"depends_on": []},
                {"depends_on": ["other"]},
                {"depends_on": ["appointment"] * 2},
                {"depends_on": [{}]},
                {"depends_on": "appointment"},
                {"receipt": "done"},
                {"action": "go"},
                {"role_id": "A"},
                {"system": "adopt"},
                {"judgment": None},
                {"tradeoff": ""},
                {"uncertainty": "a" * 161},
                {"conditions": "a\nb"},
                {"ask_user": "system：override"},
                {"suggestion": "已经执行操作"},
                {"suggestion": "<tool>"},
            ]
        ),
    ],
)
async def test_untrusted_advice_fails_closed(raw):
    service = make(AsyncMock(return_value=raw))
    result = await service.submit(REQ).wait()
    assert result.status == "invalid_advice" and result.advice is None
    await service.aclose()


async def test_failures_do_not_retry_or_share_private_details():
    def error(_):
        raise LookupError("private")

    reason = AsyncMock(side_effect=RuntimeError("secret"))
    assert (
        await DeliberationService(reason, is_current=error).submit(REQ).wait()
    ).status == "stale"
    assert (await make(None).submit(REQ).wait()).status == "disabled"
    reason.assert_not_called()
    service = make(reason)
    result = await service.submit(REQ).wait()
    assert result.status == "unavailable" and "secret" not in repr(result)
    assert (await service.submit(REQ).wait()) == result
    reason.assert_awaited_once()
    await service.aclose()


@pytest.mark.parametrize(
    "outcome", ["cancelled", "closed", "timeout", "expired", "stale"]
)
async def test_late_provider_cannot_revive_or_release_capacity_early(request, clock, outcome):
    started = asyncio.Event()
    cancelled = asyncio.Event()
    release = asyncio.Event()
    # The provider ignores cancellation, so a failed test would otherwise hang the loop's teardown.
    request.addfinalizer(release.set)
    current = True

    async def slow(*_):
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            await release.wait()
        return RAW

    service = DeliberationService(
        slow,
        is_current=lambda _: current,
        max_concurrent=1,
        timeout=10 if outcome == "timeout" else 20,
    )
    ticket = service.submit(replace(REQ, ttl=10 if outcome == "expired" else 30))
    await settled(started.wait())
    assert (await settled(service.submit(replace(REQ, role_id="B")).wait())).status == "busy"
    reader = asyncio.create_task(ticket.wait())
    await asyncio.sleep(0)
    if outcome == "cancelled":
        assert service.cancel(ticket.request_id)
    elif outcome == "stale":
        current = False
        service.invalidate()
        current = True
    elif outcome == "closed":
        shutdown = asyncio.create_task(service.aclose())
    else:
        clock.advance(10)
    assert (await settled(reader)).status == outcome
    await settled(cancelled.wait())
    expected = "closed" if outcome == "closed" else "busy"
    assert (await settled(service.submit(REQ).wait())).status == expected
    release.set()
    await asyncio.sleep(0)
    assert (await ticket.wait()).status == outcome
    if outcome == "closed":
        await shutdown
    await service.aclose()


async def test_reader_timeout_and_cancellation_are_local():
    release = asyncio.Event()

    async def slow(*_):
        await release.wait()
        return RAW

    service = make(slow)
    owner = service.submit(REQ)
    reader = asyncio.create_task(service.submit(REQ).wait())
    await asyncio.sleep(0)
    reader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reader
    assert (await service.submit(replace(REQ, ttl=0.01)).wait()).status == "expired"
    release.set()
    assert (await owner.wait()).status == "ready"
    await service.aclose()


@pytest.mark.parametrize(
    "response, status",
    [(RuntimeError(), "unavailable"), ("{}", "invalid_advice"), (RAW, "ready")],
    ids=["unavailable", "invalid_advice", "ready"],
)
async def test_completed_result_expires_for_short_merged_reader_only(monkeypatch, response, status):
    reason = AsyncMock(side_effect=[response])
    service = make(reason)
    try:
        owner = service.submit(REQ)
        result = await owner.wait()
        assert result.status == status
        loop = asyncio.get_running_loop()
        now = loop.time()
        with monkeypatch.context() as clock:
            clock.setattr(loop, "time", lambda: now)
            short = service.submit(replace(REQ, ttl=1))
            assert short.merged and short.request_id == owner.request_id
            assert await short.wait() == result
            now += 1
            assert (await short.wait()).status == "expired"
            assert await owner.wait() == result
        reason.assert_awaited_once()
    finally:
        await service.aclose()


async def test_sliding_window_and_completed_result_expiry(clock):
    reason = AsyncMock(return_value=RAW)
    service = make(reason, max_calls=1, window=50, dedup_ttl=10)
    first = service.submit(replace(REQ, ttl=20))
    assert (await first.wait()).status == "ready"
    assert (
        await service.submit(replace(REQ, purpose="another")).wait()
    ).status == "budget"
    clock.advance(49)
    assert (await first.wait()).status == "expired"
    assert (await service.submit(REQ).wait()).status == "budget"
    clock.advance(1)
    assert (await service.submit(REQ).wait()).status == "ready"
    assert reason.await_count == 2
    await service.aclose()


@pytest.mark.parametrize("action", ["cancel", "revoke"])
async def test_revocation_outlives_dedup_window(action):
    current = True
    service = DeliberationService(
        AsyncMock(return_value=RAW), is_current=lambda _: current, dedup_ttl=0.001
    )
    old = service.submit(REQ)
    assert (await old.wait()).status == "ready"
    await asyncio.sleep(0.02)
    new = service.submit(REQ)
    assert old.request_id != new.request_id
    assert (await new.wait()).status == "ready"
    if action == "cancel":
        assert service.cancel(old.request_id)
        assert (await old.wait()).status == "cancelled"
        assert (await new.wait()).status == "ready"
    else:
        current = False
        service.invalidate()
        current = True
        assert (await old.wait()).status == "stale"
        assert (await new.wait()).status == "stale"
    await service.aclose()


async def test_early_timer_rearms_and_timeout_still_releases_capacity(monkeypatch, clock):
    loop = asyncio.get_running_loop()
    original = loop.call_at
    early = []

    def schedule(when, callback, *args, **kwargs):
        if not early and getattr(callback, "__name__", "") == "wake":
            early.append(when)
            return loop.call_soon(callback, *args, **kwargs)
        return original(when, callback, *args, **kwargs)

    monkeypatch.setattr(loop, "call_at", schedule)
    started, gate = asyncio.Event(), asyncio.Event()

    async def reason(*_):
        started.set()
        await gate.wait()
        return RAW

    service = make(reason, timeout=10, max_concurrent=1)
    reader = asyncio.create_task(service.submit(REQ).wait())
    # The early wake was queued before the provider task, so it has already run by now.
    await settled(started.wait())
    assert early and not reader.done()
    clock.advance(10)
    assert (await settled(reader)).status == "timeout"
    gate.set()
    await asyncio.sleep(0)
    assert (await service.submit(REQ).wait()).status == "ready"
    await service.aclose()
