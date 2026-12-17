# -*- coding: utf-8 -*-
"""Guardrails for the autouse ``_reset_character_config_mutation_lock`` fixture.

``utils.character_memory.character_config_mutation_lock`` is imported by value
across more than a dozen routers and services. In Python 3.11, ``asyncio.Lock``
lazily binds ``_loop`` on its first contended ``acquire()`` and never clears it
on ``release()``. Without in-place reset between unit tests, whichever test in
an xdist worker contends on the singleton second fails with
``RuntimeError: ... is bound to a different event loop`` (issue #4403).

Each cross-test pair is symmetric: both tests assert a pristine lock on entry
before mutating it, so whichever test ``pytest-randomly`` schedules second fails
immediately if the conftest fixture stops resetting, under any seed.
"""
from __future__ import annotations

import asyncio

import pytest


async def _force_contention(lock) -> None:
    """Acquire ``lock`` from two coroutines with guaranteed waiter registration."""
    holder_entered = asyncio.Event()
    release_holder = asyncio.Event()
    order: list[str] = []

    async def holder() -> None:
        async with lock:
            order.append("holder_enter")
            holder_entered.set()
            await release_holder.wait()
            order.append("holder_exit")

    async def waiter() -> None:
        await holder_entered.wait()
        async with lock:
            order.append("waiter_enter")

    holder_task = asyncio.create_task(holder())
    waiter_task = asyncio.create_task(waiter())
    try:
        await asyncio.wait_for(holder_entered.wait(), timeout=2.0)
        for _ in range(100):
            if getattr(lock, "_waiters", None):
                break
            await asyncio.sleep(0)
        assert lock._waiters, "waiter never contended on character_config_mutation_lock"
        release_holder.set()
        await asyncio.wait_for(asyncio.gather(holder_task, waiter_task), timeout=2.0)
    finally:
        release_holder.set()
        for pending in (holder_task, waiter_task):
            if not pending.done():
                pending.cancel()
        await asyncio.gather(holder_task, waiter_task, return_exceptions=True)

    assert order == ["holder_enter", "holder_exit", "waiter_enter"]


async def _exercise_singleton_contention_step() -> None:
    from main_logic.self_settings import service as self_settings_service
    from main_routers.characters_router import chat_avatar as chat_avatar_route
    from utils import character_memory

    lock = character_memory.character_config_mutation_lock
    # Verify by-value importers still observe the exact same singleton object.
    assert chat_avatar_route.character_config_mutation_lock is lock
    assert self_settings_service.character_config_mutation_lock is lock

    assert lock.locked() is False
    assert lock._loop is None
    assert lock.generation == 0
    assert lock._settled is None

    await _force_contention(lock)

    assert lock.locked() is False
    assert lock._loop is asyncio.get_running_loop()
    assert lock.generation == 2
    assert lock._settled is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_config_mutation_lock_contention_does_not_leak_first():
    await _exercise_singleton_contention_step()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_config_mutation_lock_contention_does_not_leak_second():
    await _exercise_singleton_contention_step()


async def _exercise_leaked_locked_and_settled_step() -> None:
    from utils import character_memory

    lock = character_memory.character_config_mutation_lock
    assert lock.locked() is False
    assert lock._loop is None
    assert lock.generation == 0
    assert lock._settled is None

    await lock.acquire()
    waiter = asyncio.create_task(lock.wait_for_release(expected_generation=0))
    for _ in range(100):
        if lock._settled is not None:
            break
        await asyncio.sleep(0)
    assert lock._settled is not None

    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    # Deliberately leave the singleton acquired with a loop-bound _settled Event
    # so the autouse conftest backstop is exercised end-to-end.
    assert lock.locked() is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_config_mutation_lock_held_and_settled_state_does_not_leak_first():
    await _exercise_leaked_locked_and_settled_step()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_config_mutation_lock_held_and_settled_state_does_not_leak_second():
    await _exercise_leaked_locked_and_settled_step()


@pytest.mark.unit
def test_character_config_mutation_lock_reset_for_tests_rebinds_across_event_loops():
    """Calling _reset_for_tests() lets one lock instance contend on a fresh loop."""
    from utils import character_memory

    lock = character_memory._CharacterConfigMutationLock()
    assert isinstance(lock, asyncio.Lock)
    original_id = id(lock)

    loop1 = asyncio.new_event_loop()
    try:
        loop1.run_until_complete(_force_contention(lock))
        assert lock._loop is loop1
        assert lock.generation == 2
    finally:
        loop1.close()

    lock._reset_for_tests()
    assert id(lock) == original_id
    assert lock.locked() is False
    assert lock._loop is None
    assert lock._waiters is None
    assert lock.generation == 0
    assert lock._settled is None

    loop2 = asyncio.new_event_loop()
    try:
        loop2.run_until_complete(_force_contention(lock))
        assert lock._loop is loop2
        assert lock.generation == 2
    finally:
        loop2.close()
