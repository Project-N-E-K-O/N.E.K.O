"""Tests for snapshot cache timeout safety and generation guards in GlobalState."""
import importlib
import threading
import time
from types import SimpleNamespace

import pytest

from plugin.core.state import GlobalState

state_module = importlib.import_module("plugin.core.state")


_CACHE_SPECS = [
    ("plugins", "plugins", "_plugins_rwlock", "get_plugins_snapshot_cached"),
    ("hosts", "plugin_hosts", "_plugin_hosts_rwlock", "get_plugin_hosts_snapshot_cached"),
    ("handlers", "event_handlers", "_event_handlers_rwlock", "get_event_handlers_snapshot_cached"),
]

_WRITE_LOCK_METHODS = {
    "plugins": "acquire_plugins_write_lock",
    "hosts": "acquire_plugin_hosts_write_lock",
    "handlers": "acquire_event_handlers_write_lock",
}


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
def test_timeout_with_ttl_expired_cache_returns_stale_and_does_not_poison(
    monkeypatch, cache_type, source_attr, lock_attr, getter_name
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

    # Expire TTL naturally while keeping timestamp > 0.0 (not explicitly invalidated).
    expired_ts = state._snapshot_cache[cache_type]["timestamp"] - state._snapshot_cache_ttl - 1.0
    assert expired_ts > 0.0
    state._snapshot_cache[cache_type]["timestamp"] = expired_ts

    warnings = []
    monkeypatch.setattr(
        state_module,
        "logger",
        SimpleNamespace(warning=lambda msg, *args: warnings.append(msg)),
    )

    thread, release = _hold_write_lock(rwlock)
    try:
        fallback = getter(timeout=0.02, force=False)
        assert fallback == {"p1": initial_value}
        # Cache timestamp must stay expired and data must not be overwritten with {}.
        assert state._snapshot_cache[cache_type]["data"] == {"p1": initial_value}
        assert state._snapshot_cache[cache_type]["timestamp"] == expired_ts
        assert any("stale cached snapshot" in msg for msg in warnings)

        source["p1"] = updated_value
        source["p2"] = updated_value
    finally:
        release.set()
        thread.join(timeout=2.0)

    # Immediately after write lock release, the next call must refresh instead of serving a poisoned {}.
    refreshed = getter(timeout=1.0)
    assert refreshed == {"p1": updated_value, "p2": updated_value}


@pytest.mark.parametrize("cache_type,source_attr,lock_attr,getter_name", _CACHE_SPECS)
def test_timeout_after_explicit_invalidation_returns_empty_without_poisoning(
    monkeypatch, cache_type, source_attr, lock_attr, getter_name
):
    state = GlobalState()
    source = getattr(state, source_attr)
    rwlock = getattr(state, lock_attr)
    getter = getattr(state, getter_name)

    initial_value = SimpleNamespace(name="v1")
    updated_value = SimpleNamespace(name="v2")
    source["p1"] = initial_value

    assert getter(timeout=1.0) == {"p1": initial_value}

    # Explicit invalidation sets timestamp=0.0 and bumps generation (e.g. plugin/host removed).
    state.invalidate_snapshot_cache(cache_type)
    assert state._snapshot_cache[cache_type]["timestamp"] == 0.0

    warnings = []
    monkeypatch.setattr(
        state_module,
        "logger",
        SimpleNamespace(warning=lambda msg, *args: warnings.append(msg)),
    )

    thread, release = _hold_write_lock(rwlock)
    try:
        fallback = getter(timeout=0.02, force=False)
        assert fallback == {}
        # Cache must remain invalidated (timestamp=0.0) and existing data slot not overwritten with {}.
        assert state._snapshot_cache[cache_type]["data"] == {"p1": initial_value}
        assert state._snapshot_cache[cache_type]["timestamp"] == 0.0
        assert any("empty snapshot" in msg for msg in warnings)

        source["p1"] = updated_value
        source["p2"] = updated_value
    finally:
        release.set()
        thread.join(timeout=2.0)

    # Immediately after write lock release, next call must refresh live state.
    refreshed = getter(timeout=1.0)
    assert refreshed == {"p1": updated_value, "p2": updated_value}


@pytest.mark.parametrize("cache_type,source_attr,lock_attr,getter_name", _CACHE_SPECS)
def test_timeout_on_cold_cache_returns_empty_without_poisoning(
    cache_type, source_attr, lock_attr, getter_name
):
    state = GlobalState()
    source = getattr(state, source_attr)
    rwlock = getattr(state, lock_attr)
    getter = getattr(state, getter_name)

    entry = SimpleNamespace(name="live")
    source["p1"] = entry

    thread, release = _hold_write_lock(rwlock)
    try:
        assert getter(timeout=0.02, force=False) == {}
        assert state._snapshot_cache[cache_type]["data"] is None
        assert state._snapshot_cache[cache_type]["timestamp"] == 0.0
    finally:
        release.set()
        thread.join(timeout=2.0)

    # Must immediately pick up live data without waiting for 500ms TTL.
    assert getter(timeout=1.0) == {"p1": entry}


@pytest.mark.parametrize("cache_type,source_attr,lock_attr,getter_name", _CACHE_SPECS)
def test_force_true_bypasses_fresh_warm_cache_and_preserves_cache_on_timeout(
    cache_type, source_attr, lock_attr, getter_name
):
    state = GlobalState()
    source = getattr(state, source_attr)
    rwlock = getattr(state, lock_attr)
    getter = getattr(state, getter_name)

    initial_value = SimpleNamespace(name="v1")
    updated_value = SimpleNamespace(name="v2")
    source["p1"] = initial_value

    # Warm cache and keep it fresh (NOT invalidated, within TTL).
    assert getter(timeout=1.0) == {"p1": initial_value}
    warm_ts = state._snapshot_cache[cache_type]["timestamp"]
    assert warm_ts > 0.0

    thread, release = _hold_write_lock(rwlock)
    try:
        # force=True must bypass the unexpired warm cache and return {} on lock timeout.
        assert getter(timeout=0.02, force=True) == {}
        # Unexpired warm cache must remain untouched (neither overwritten nor expired).
        assert state._snapshot_cache[cache_type]["data"] == {"p1": initial_value}
        assert state._snapshot_cache[cache_type]["timestamp"] == warm_ts
        source["p1"] = updated_value
    finally:
        release.set()
        thread.join(timeout=2.0)

    # force=True after write lock release refreshes the snapshot.
    assert getter(timeout=1.0, force=True) == {"p1": updated_value}


@pytest.mark.parametrize("cache_type,source_attr,lock_attr,getter_name", _CACHE_SPECS)
def test_timeout_rereads_cache_updated_or_invalidated_during_lock_wait(
    cache_type, source_attr, lock_attr, getter_name
):
    state = GlobalState()
    rwlock = getattr(state, lock_attr)
    getter = getattr(state, getter_name)

    old_entry = SimpleNamespace(name="old")
    fresh_entry = SimpleNamespace(name="fresh")

    # Case 1: Cold cache gets refreshed by another reader while this caller waits on acquire_read.
    original_acquire = rwlock.acquire_read

    def _refresh_then_timeout(timeout=None):
        gen = state._snapshot_cache_generation(cache_type)
        state._store_snapshot_cache(cache_type, {"p_fresh": fresh_entry}, time.time(), gen)
        return False

    rwlock.acquire_read = _refresh_then_timeout
    try:
        assert getter(timeout=0.02, force=False) == {"p_fresh": fresh_entry}
    finally:
        rwlock.acquire_read = original_acquire

    # Case 2: Explicitly invalidated cache gets refreshed by another reader while caller waits.
    state.invalidate_snapshot_cache(cache_type)
    rwlock.acquire_read = _refresh_then_timeout
    try:
        assert getter(timeout=0.02, force=False) == {"p_fresh": fresh_entry}
    finally:
        rwlock.acquire_read = original_acquire

    # Case 3: TTL-expired cache gets explicitly invalidated while this caller waits on acquire_read.
    state._store_snapshot_cache(
        cache_type,
        {"p_old": old_entry},
        time.time() - state._snapshot_cache_ttl - 1.0,
        state._snapshot_cache_generation(cache_type),
    )

    def _invalidate_then_timeout(timeout=None):
        state.invalidate_snapshot_cache(cache_type)
        return False

    rwlock.acquire_read = _invalidate_then_timeout
    try:
        assert getter(timeout=0.02, force=False) == {}
    finally:
        rwlock.acquire_read = original_acquire


@pytest.mark.parametrize("cache_type,source_attr,lock_attr,getter_name", _CACHE_SPECS)
def test_concurrent_invalidation_prevents_stale_cache_write(
    cache_type, source_attr, lock_attr, getter_name
):
    state = GlobalState()
    source = getattr(state, source_attr)
    rwlock = getattr(state, lock_attr)
    getter = getattr(state, getter_name)

    old_entry = SimpleNamespace(name="old")
    new_entry = SimpleNamespace(name="new")
    source["k1"] = old_entry

    original_acquire = rwlock.acquire_read

    def _acquire_and_invalidate(timeout=None):
        ok = original_acquire(timeout=timeout)
        if ok:
            # Simulate a concurrent mutation invalidating cache while this reader collects.
            state.invalidate_snapshot_cache(cache_type)
        return ok

    # Cold cache concurrent invalidation: stale snapshot must not be cached.
    rwlock.acquire_read = _acquire_and_invalidate
    try:
        snap = getter(timeout=1.0)
        assert snap == {"k1": old_entry}
        assert state._snapshot_cache[cache_type]["data"] is None
        assert state._snapshot_cache[cache_type]["timestamp"] == 0.0
    finally:
        rwlock.acquire_read = original_acquire

    # Warm cache concurrent invalidation: stale snapshot must not flip timestamp back to non-zero.
    source["k2"] = new_entry
    assert getter(timeout=1.0) == {"k1": old_entry, "k2": new_entry}
    assert state._snapshot_cache[cache_type]["timestamp"] > 0.0

    rwlock.acquire_read = _acquire_and_invalidate
    try:
        snap2 = getter(timeout=1.0, force=True)
        assert snap2 == {"k1": old_entry, "k2": new_entry}
        assert state._snapshot_cache[cache_type]["timestamp"] == 0.0
    finally:
        rwlock.acquire_read = original_acquire

    third_entry = SimpleNamespace(name="third")
    source["k3"] = third_entry
    assert getter(timeout=1.0) == {"k1": old_entry, "k2": new_entry, "k3": third_entry}


@pytest.mark.parametrize("cache_type,source_attr,lock_attr,getter_name", _CACHE_SPECS)
def test_returned_snapshot_mutation_does_not_corrupt_shared_cache(
    cache_type, source_attr, lock_attr, getter_name
):
    state = GlobalState()
    source = getattr(state, source_attr)
    rwlock = getattr(state, lock_attr)
    getter = getattr(state, getter_name)
    entry = SimpleNamespace(name="orig")
    source["p1"] = entry

    # Path 1: Cold load / fresh refresh return.
    snap_cold = getter(timeout=1.0)
    snap_cold["injected_cold"] = SimpleNamespace(name="bad")
    snap_cold.pop("p1")
    assert state._snapshot_cache[cache_type]["data"] == {"p1": entry}

    # Path 2: Warm cache hit return.
    snap_hit = getter(timeout=1.0)
    assert snap_hit == {"p1": entry}
    snap_hit["injected_hit"] = SimpleNamespace(name="bad")
    snap_hit.pop("p1")
    assert state._snapshot_cache[cache_type]["data"] == {"p1": entry}
    assert getter(timeout=1.0) == {"p1": entry}

    # Path 3: TTL-expired timeout stale-fallback return.
    expired_ts = state._snapshot_cache[cache_type]["timestamp"] - state._snapshot_cache_ttl - 1.0
    assert expired_ts > 0.0
    state._snapshot_cache[cache_type]["timestamp"] = expired_ts

    thread, release = _hold_write_lock(rwlock)
    try:
        snap_stale = getter(timeout=0.02, force=False)
        assert snap_stale == {"p1": entry}
        snap_stale["injected_stale"] = SimpleNamespace(name="bad")
        snap_stale.pop("p1")
        assert state._snapshot_cache[cache_type]["data"] == {"p1": entry}
        assert getter(timeout=0.02, force=False) == {"p1": entry}
    finally:
        release.set()
        thread.join(timeout=2.0)


@pytest.mark.parametrize("cache_type,source_attr,lock_attr,getter_name", _CACHE_SPECS)
def test_snapshot_timestamp_captured_before_releasing_read_lock(
    cache_type, source_attr, lock_attr, getter_name
):
    state = GlobalState()
    source = getattr(state, source_attr)
    rwlock = getattr(state, lock_attr)
    getter = getattr(state, getter_name)
    source["p1"] = SimpleNamespace(name="v1")

    original_release = rwlock.release_read
    release_entered_at = []

    def _delayed_release():
        release_entered_at.append(time.time())
        original_release()
        # Simulate thread preemption right after releasing the read lock.
        time.sleep(0.03)

    rwlock.release_read = _delayed_release
    try:
        assert getter(timeout=1.0) == {"p1": source["p1"]}
    finally:
        rwlock.release_read = original_release

    assert len(release_entered_at) == 1
    stored_ts = state._snapshot_cache[cache_type]["timestamp"]
    assert stored_ts > 0.0
    assert stored_ts <= release_entered_at[0]


@pytest.mark.parametrize("cache_type,source_attr,lock_attr,getter_name", _CACHE_SPECS)
def test_write_lock_mutation_without_explicit_invalidate_prevents_stale_timeout_fallback(
    cache_type, source_attr, lock_attr, getter_name
):
    state = GlobalState()
    source = getattr(state, source_attr)
    rwlock = getattr(state, lock_attr)
    getter = getattr(state, getter_name)
    write_lock_cm = getattr(state, _WRITE_LOCK_METHODS[cache_type])

    entry = SimpleNamespace(name="removed_target")
    source["p1"] = entry
    assert getter(timeout=1.0) == {"p1": entry}
    assert state._snapshot_cache[cache_type]["timestamp"] > 0.0

    # Mutate under write lock WITHOUT calling invalidate_snapshot_cache explicitly.
    with write_lock_cm():
        source.pop("p1")

    assert state._snapshot_cache[cache_type]["timestamp"] == 0.0

    # Holding write lock on a subsequent call must NOT return the removed entry.
    thread, release = _hold_write_lock(rwlock)
    try:
        assert getter(timeout=0.02, force=False) == {}
        assert state._snapshot_cache[cache_type]["timestamp"] == 0.0
    finally:
        release.set()
        thread.join(timeout=2.0)

    assert getter(timeout=1.0) == {}


@pytest.mark.parametrize("cache_type,source_attr,lock_attr,getter_name", _CACHE_SPECS)
def test_failed_write_lock_acquisition_does_not_invalidate_warm_cache(
    cache_type, source_attr, lock_attr, getter_name
):
    state = GlobalState()
    source = getattr(state, source_attr)
    rwlock = getattr(state, lock_attr)
    getter = getattr(state, getter_name)
    write_lock_cm = getattr(state, _WRITE_LOCK_METHODS[cache_type])

    entry = SimpleNamespace(name="v1")
    source["p1"] = entry
    assert getter(timeout=1.0) == {"p1": entry}
    warm_ts = state._snapshot_cache[cache_type]["timestamp"]
    warm_gen = state._snapshot_cache_generation(cache_type)

    thread, release = _hold_write_lock(rwlock)
    try:
        with pytest.raises(TimeoutError):
            with write_lock_cm(timeout=0.01):
                pass
        assert state._snapshot_cache[cache_type]["timestamp"] == warm_ts
        assert state._snapshot_cache_generation(cache_type) == warm_gen
    finally:
        release.set()
        thread.join(timeout=2.0)


def test_acquire_locks_in_order_invalidates_only_when_body_entered():
    state = GlobalState()
    state.plugins["p1"] = {"id": "p1"}
    state.plugin_hosts["p1"] = SimpleNamespace(name="h1")
    state.event_handlers["p1.e1"] = SimpleNamespace(name="e1")

    assert state.get_plugins_snapshot_cached(timeout=1.0) == {"p1": {"id": "p1"}}
    assert state.get_plugin_hosts_snapshot_cached(timeout=1.0) == {"p1": state.plugin_hosts["p1"]}
    assert state.get_event_handlers_snapshot_cached(timeout=1.0) == {"p1.e1": state.event_handlers["p1.e1"]}

    plugins_ts = state._snapshot_cache["plugins"]["timestamp"]
    plugins_gen = state._snapshot_cache_generation("plugins")

    # Failure acquiring the second lock must NOT invalidate the first lock's cache.
    thread, release = _hold_write_lock(state._plugin_hosts_rwlock)
    try:
        with pytest.raises(TimeoutError):
            with state.acquire_locks_in_order("plugins", "hosts", timeout=0.01):
                pass
        assert state._snapshot_cache["plugins"]["timestamp"] == plugins_ts
        assert state._snapshot_cache_generation("plugins") == plugins_gen
    finally:
        release.set()
        thread.join(timeout=2.0)

    # Successful acquire_locks_in_order invalidates all acquired caches on exit without explicit invalidate.
    with state.acquire_locks_in_order("plugins", "hosts", "handlers"):
        state.plugin_hosts.clear()

    assert state._snapshot_cache["plugins"]["timestamp"] == 0.0
    assert state._snapshot_cache["hosts"]["timestamp"] == 0.0
    assert state._snapshot_cache["handlers"]["timestamp"] == 0.0

    thread2, release2 = _hold_write_lock(state._plugin_hosts_rwlock)
    try:
        assert state.get_plugin_hosts_snapshot_cached(timeout=0.02, force=False) == {}
    finally:
        release2.set()
        thread2.join(timeout=2.0)
