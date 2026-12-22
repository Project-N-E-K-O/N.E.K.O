"""Preparation outlives a cancelled caller, but never starts its model request."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from main_logic.proactive_chat import contracts
from main_logic.proactive_chat.attention import DispatchSkipped, ProactiveDispatch
from main_logic.role_runtime import resources
from tests.unit.test_proactive_attention import pool as pool


class _Client:
    def __init__(self):
        self.entered = False
        self.aclose = AsyncMock()

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, *exc):
        await self.aclose()


async def _request(build, pool):
    make = ProactiveDispatch("A", lambda: True).wrap(build)
    async with await make():
        assert pool.diagnostics()["deliberation_setup"]["active"] == 0
        assert pool.snapshot()["proactive"]["active"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_preparation_hands_off_or_propagates_build_error(pool, fail):
    client = _Client()

    async def build():
        assert pool.diagnostics()["deliberation_setup"]["active"] == 1
        if fail:
            raise ValueError("build failed")
        return client

    if fail:
        with pytest.raises(ValueError, match="build failed"):
            await _request(build, pool)
        client.aclose.assert_not_awaited()
    else:
        await _request(build, pool)
        assert client.entered
        client.aclose.assert_awaited_once_with()
    assert pool.diagnostics()["deliberation_setup"]["active"] == 0
    assert pool.snapshot()["proactive"]["active"] == 0
    assert pool.snapshot()["proactive"]["attempts"] == int(not fail)


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True], ids=["late-client", "late-error"])
async def test_cancelled_caller_leaves_preparation_until_build_finishes(pool, fail):
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    finished = loop.create_future()
    client = _Client()

    async def build():
        started.set()
        # The underlying work can finish even if the caller is cancelled.
        await asyncio.shield(finished)
        if fail:
            raise ValueError("late build error")
        return client

    errors = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _, context: errors.append(context))
    try:
        with pool.prepare_deliberation() as peer:
            assert peer
            task = asyncio.create_task(_request(build, pool))
            try:
                await asyncio.wait_for(started.wait(), 1)
                task.cancel()
                done, _ = await asyncio.wait({task}, timeout=1)
                assert task in done, "cancellation waited for build completion"
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert not finished.done()
                with pool.prepare_deliberation() as spare:
                    assert not spare, "released a slot while its build was still running"
            finally:
                finished.set_result(None)
            async with asyncio.timeout(1):
                while pool.diagnostics()["deliberation_setup"]["active"] != 1:
                    await asyncio.sleep(0)
                await asyncio.sleep(0)
            if fail:
                client.aclose.assert_not_awaited()
            else:
                client.aclose.assert_awaited_once_with()
            assert not client.entered
            assert pool.snapshot()["proactive"]["attempts"] == 0
            assert not errors
        assert pool.diagnostics()["deliberation_setup"]["active"] == 0
    finally:
        loop.set_exception_handler(previous)


async def _wait_for_preparations(pool):
    async with asyncio.timeout(1):
        while pool.diagnostics()["deliberation_setup"]["active"]:
            await asyncio.sleep(0)
        await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [True, False], ids=["cancelled", "stale"])
async def test_preempted_before_builder_starts(pool, cancel):
    current = True
    build = AsyncMock(return_value=_Client())
    prepare = ProactiveDispatch("A", lambda: current).wrap(build)

    async def request():
        async with await prepare():
            pytest.fail("a preempted request entered the client")

    def preempt():
        nonlocal current
        if cancel:
            task.cancel()
        else:
            current = False

    # Run the caller first, then preempt it before its newly scheduled worker.
    task = asyncio.create_task(request())
    asyncio.get_running_loop().call_soon(preempt)
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(DispatchSkipped) as exc:
            await task
        assert exc.value.reason == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
    await _wait_for_preparations(pool)
    build.assert_not_awaited()
    assert pool.snapshot()["proactive"]["attempts"] == 0


@pytest.mark.asyncio
async def test_cancellation_at_return_closes_unclaimed_client_once(pool):
    client = _Client()

    async def build():
        caller.cancel()
        return client

    caller = asyncio.create_task(_request(build, pool))
    with pytest.raises(asyncio.CancelledError):
        await caller
    await _wait_for_preparations(pool)
    assert not client.entered
    client.aclose.assert_awaited_once_with()
    assert pool.snapshot()["proactive"]["attempts"] == 0


@pytest.mark.asyncio
async def test_four_cancelled_builders_block_fifth_until_finished(monkeypatch):
    budget = resources.InferenceBudget()
    monkeypatch.setattr(resources, "inference_budget", budget)
    clients = []
    full = asyncio.Event()
    gate = asyncio.get_running_loop().create_future()

    async def build():
        client = _Client()
        clients.append(client)
        if len(clients) == 4:
            full.set()
        await asyncio.shield(gate)
        return client

    callers = [asyncio.create_task(_request(build, budget)) for _ in range(4)]
    probe = AsyncMock(return_value=_Client())
    try:
        await asyncio.wait_for(full.wait(), 1)
        for task in callers:
            task.cancel()
        _, pending = await asyncio.wait(callers, timeout=1)
        assert not pending and all(task.cancelled() for task in callers)
        assert budget.diagnostics()["deliberation_setup"]["active"] == 4
        with pytest.raises(DispatchSkipped) as exc:
            await _request(probe, budget)
        assert exc.value.reason == contracts.PROACTIVE_REASON_PASS_BUSY
        probe.assert_not_awaited()
        assert budget.snapshot()["proactive"]["attempts"] == 0
    finally:
        gate.set_result(None)
        await asyncio.gather(*callers, return_exceptions=True)

    await _wait_for_preparations(budget)
    for client in clients:
        assert not client.entered
        client.aclose.assert_awaited_once_with()
    await _request(probe, budget)
    probe.assert_awaited_once_with()
    probe.return_value.aclose.assert_awaited_once_with()
    assert budget.snapshot()["proactive"]["attempts"] == 1
