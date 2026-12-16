"""Tests for snapshot cache timeout safety and generation guards in GlobalState."""
import threading
from types import SimpleNamespace

import pytest

from plugin.core.state import GlobalState


_CACHE_SPECS = [
    ("plugins", "plugins", "_plugins_rwlock", "get_plugins_snapshot_cached"),
    ("hosts", "plugin_hosts", "_plugin_hosts_rwlock", "get_plugin_hosts_snapshot_cached"),
    ("handlers", "event_handlers", "_event_handlers_rwlock", "get_event_handlers_snapshot_cached"),
]


def _hold_write_lock(rwlock):
    acquired = threading.Event()
    release = threading.Event()

    def _worker():
        assert rwlock.acquire_write(timeout=2.0)
        try:
            acquired.set()
            release.wait(timeout=5.0)
        finally:
            rwlock.release_write()

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    assert acquired.wait(timeout=2.0), "writer thread failed to acquire write lock"
    return thread, release


@pytest.mark.parametrize("cache_type,source_attr,lock_attr,getter_name", _CACHE_SPECS)
def test_timeout_with_warm_cache_returns_stale_and_does_not_poison(
    cache_type, source_attr, lock_attr, getter_name
):
    state = GlobalState()
    source = getattr(state, source_attr)
    rwlock = getattr(state, lock_attr)
    getter = getattr(state, getter_name)

    initial_value = SimpleNamespace(name="v1")
    updated_value = SimpleNamespace(name="v2")
    source["p1"] = initial_value

    warm = getter(timeout=1.0)
    assert warm == {"p1": initial_value}

    state.invalidate_snapshot_cache(cache_type)
    thread, release = _hold_write_lock(rwlock)
    try:
        fallback = getter(timeout=0.02, force=False)
        assert fallback == {"p1": initial_value}
        # Cache timestamp must stay expired (0.0) and data must not be overwritten with {}.
        assert state._snapshot_cache[cache_type]["data"] == {"p1": initial_value}
        assert state._snapshot_cache[cache_type]["timestamp"] == 0.0

        source["p1"] = updated_value
        source["p2"] = updated_value
    finally:
        release.set()
        thread.join(timeout=2.0)

    # Immediately after write lock release, the next call must refresh instead of serving a poisoned {}.
    refreshed = getter(timeout=1.0)
    assert refreshed == {"p1": updated_value, "p2": updated_value}


@pytest.mark.parametrize("cache_type,source_attr,lock_attr,getter_name", _CACHE_SPECS)
def test_timeout_on_cold_cache_or_force_returns_empty_without_poisoning(
    cache_type, source_attr, lock_attr, getter_name
):
    state = GlobalState()
    source = getattr(state, source_attr)
    rwlock = getattr(state, lock_attr)
    getter = getattr(state, getter_name)

    entry = SimpleNamespace(name="live")
    source["p1"] = entry

    # Cold cache timeout
    thread, release = _hold_write_lock(rwlock)
    try:
        assert getter(timeout=0.02, force=False) == {}
        assert state._snapshot_cache[cache_type]["data"] is None
    finally:
        release.set()
        thread.join(timeout=2.0)

    # Must immediately pick up live data without waiting for 500ms TTL.
    assert getter(timeout=1.0) == {"p1": entry}

    # force=True timeout on warm cache returns {} without overwriting cached entry or refreshing timestamp.
    state.invalidate_snapshot_cache(cache_type)
    thread2, release2 = _hold_write_lock(rwlock)
    try:
        assert getter(timeout=0.02, force=True) == {}
        assert state._snapshot_cache[cache_type]["data"] == {"p1": entry}
        assert state._snapshot_cache[cache_type]["timestamp"] == 0.0
    finally:
        release2.set()
        thread2.join(timeout=2.0)

    assert getter(timeout=1.0) == {"p1": entry}


def test_handlers_concurrent_invalidation_prevents_stale_cache_write():
    state = GlobalState()
    old_handler = SimpleNamespace(name="old")
    new_handler = SimpleNamespace(name="new")
    state.event_handlers["h1"] = old_handler

    original_acquire = state._event_handlers_rwlock.acquire_read

    def _acquire_and_invalidate(timeout=None):
        ok = original_acquire(timeout=timeout)
        if ok:
            # Simulate a concurrent registration invalidating handlers while this reader collects.
            state.invalidate_snapshot_cache("handlers")
        return ok

    state._event_handlers_rwlock.acquire_read = _acquire_and_invalidate
    try:
        snap = state.get_event_handlers_snapshot_cached(timeout=1.0)
        assert snap == {"h1": old_handler}
        # Because generation advanced during collection, stale snapshot must NOT be cached.
        assert state._snapshot_cache["handlers"]["data"] is None
    finally:
        state._event_handlers_rwlock.acquire_read = original_acquire

    state.event_handlers["h2"] = new_handler
    fresh = state.get_event_handlers_snapshot_cached(timeout=1.0)
    assert fresh == {"h1": old_handler, "h2": new_handler}


@pytest.mark.parametrize("cache_type,source_attr,lock_attr,getter_name", _CACHE_SPECS)
def test_returned_snapshot_mutation_does_not_corrupt_shared_cache(
    cache_type, source_attr, lock_attr, getter_name
):
    state = GlobalState()
    source = getattr(state, source_attr)
    getter = getattr(state, getter_name)
    entry = SimpleNamespace(name="orig")
    source["p1"] = entry

    snap = getter(timeout=1.0)
    snap["injected"] = SimpleNamespace(name="bad")
    snap.pop("p1")

    assert getter(timeout=1.0) == {"p1": entry}
