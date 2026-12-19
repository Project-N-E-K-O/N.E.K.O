# -*- coding: utf-8 -*-
"""Unit tests for MemoryStoreStateContainer reload sharing and TimeIndexedMemory generation eviction."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.memory_server import runtime
from memory._store_state import (
    FactStoreSharedState,
    MemoryStoreStateContainer,
    PersonaSharedState,
    ReflectionSharedState,
    SubjectForgetFenceState,
)
from memory.facts import FactStore
from memory.persona import PersonaManager
from memory.reflection import ReflectionEngine
from memory.scopes import MemorySubject
from memory.timeindex import TimeIndexedMemory


def _patch_reload_surroundings(monkeypatch):
    """Isolate reload_memory_components side effects while keeping real store construction."""
    fake_cm = MagicMock()
    fake_cm.load_characters.return_value = {"猫娘": {"Neko": {}}}
    monkeypatch.setattr(runtime, "_config_manager", fake_cm)
    monkeypatch.setattr(runtime, "CompressedRecentHistoryManager", lambda: SimpleNamespace())
    monkeypatch.setattr(runtime, "ImportantSettingsManager", lambda: SimpleNamespace())
    monkeypatch.setattr(runtime, "CursorStore", lambda: SimpleNamespace())
    monkeypatch.setattr(runtime, "Outbox", lambda: SimpleNamespace())
    monkeypatch.setattr(runtime, "EventLog", lambda: SimpleNamespace())
    monkeypatch.setattr(runtime, "Reconciler", lambda _ev: SimpleNamespace())
    monkeypatch.setattr(runtime, "_register_evidence_handlers", lambda *_a, **_kw: None)
    monkeypatch.setattr(runtime, "recent_history_manager", None)
    monkeypatch.setattr(runtime, "settings_manager", None)
    monkeypatch.setattr(runtime, "time_manager", None)
    monkeypatch.setattr(runtime, "fact_store", None)
    monkeypatch.setattr(runtime, "persona_manager", None)
    monkeypatch.setattr(runtime, "reflection_engine", None)
    monkeypatch.setattr(runtime, "cursor_store", None)
    monkeypatch.setattr(runtime, "outbox", None)
    monkeypatch.setattr(runtime, "reconciler", None)
    monkeypatch.setattr(runtime, "experience_store", SimpleNamespace())
    monkeypatch.setattr(runtime, "fact_dedup_resolver", None)
    monkeypatch.setattr(runtime, "pinned_fact_store", None)
    monkeypatch.setattr(runtime, "user_profile_store", SimpleNamespace())
    monkeypatch.setattr(runtime, "event_log", SimpleNamespace())
    monkeypatch.setattr(runtime, "_deferred_time_managers", [])
    monkeypatch.setattr(
        "app.memory_server.long_term_sync.register_replay",
        lambda *_a, **_kw: None,
    )
    monkeypatch.setattr(
        "app.memory_server.long_term_sync.resume_captures",
        lambda *_a, **_kw: None,
    )
    monkeypatch.setattr(
        "memory.analytics.snapshots.register_snapshot_restore_replay",
        lambda *_a, **_kw: None,
    )
    monkeypatch.setattr(
        "app.memory_server.review.reconcile_character_derived_task_admission",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        "utils.memory_summary_alerts.areconcile_memory_config_signature",
        AsyncMock(return_value=("", False, "", 0, 0)),
    )


@pytest.mark.unit
def test_legacy_share_private_attribute_copiers_removed():
    """The 4 ad-hoc _share_* attribute copiers must be eliminated."""
    for name in (
        "_share_subject_forget_state",
        "_share_fact_store_write_state",
        "_share_reflection_write_locks",
        "_share_persona_write_state",
    ):
        assert not hasattr(runtime, name), f"{name} should be removed"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_container_keeps_facts_and_reflection_forget_fences_independent():
    """Facts and reflection stores must own separate SubjectForgetFenceState instances."""
    container = MemoryStoreStateContainer()
    assert container.facts.external_daily_call_gate is None
    assert container.facts.forget_fence is not container.reflection.forget_fence
    assert isinstance(container.facts.forget_fence, SubjectForgetFenceState)
    assert isinstance(container.reflection.forget_fence, SubjectForgetFenceState)

    fact_store = FactStore(time_indexed_memory=None, shared_state=container.facts)
    persona_manager = PersonaManager(shared_state=container.persona)
    reflection_engine = ReflectionEngine(
        fact_store, persona_manager, shared_state=container.reflection,
    )
    subject = MemorySubject.participant("qq", "42")

    # Scoped forget opens tombstones on both stores concurrently for the same subject.
    await fact_store.abegin_subject_forget("Neko", subject)
    await reflection_engine.abegin_subject_forget("Neko", subject)

    assert fact_store._subject_forget_is_active("Neko", subject)
    assert reflection_engine._subject_forget_is_active("Neko", subject)

    await fact_store.aend_subject_forget("Neko", subject)
    assert not fact_store._subject_forget_is_active("Neko", subject)
    assert reflection_engine._subject_forget_is_active("Neko", subject)

    await reflection_engine.aend_subject_forget("Neko", subject)
    assert not reflection_engine._subject_forget_is_active("Neko", subject)


@pytest.mark.unit
def test_fact_store_writes_back_external_daily_call_gate_via_facade_lock(monkeypatch):
    """FactStore.__init__ must create the gate via _facts_facade.asyncio.Lock and write it back."""
    import memory.facts as facts_facade

    created_gates = []

    class _SentinelLock(asyncio.Lock):
        def __init__(self):
            super().__init__()
            created_gates.append(self)

    fake_asyncio = SimpleNamespace(Lock=_SentinelLock)
    monkeypatch.setattr(facts_facade, "asyncio", fake_asyncio)

    shared = FactStoreSharedState()
    assert shared.external_daily_call_gate is None

    first = FactStore(time_indexed_memory=None, shared_state=shared)
    assert shared.external_daily_call_gate is first._external_daily_call_gate
    assert isinstance(shared.external_daily_call_gate, _SentinelLock)
    assert shared.external_daily_call_gate.last_call_at == 0.0
    assert len(created_gates) == 1

    # Simulate an import updating the pacing timestamp, then construct a replacement store.
    first._external_daily_call_gate.last_call_at = 987.65
    second = FactStore(time_indexed_memory=None, shared_state=shared)

    assert second._external_daily_call_gate is first._external_daily_call_gate
    assert second._external_daily_call_gate.last_call_at == 987.65
    assert len(created_gates) == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_reload_preserves_gate_locks_caches_and_prefers_test_replaced_shared_state(
    monkeypatch,
):
    """reload_memory_components prefers old._shared_state when tests replace store instances."""
    _patch_reload_surroundings(monkeypatch)
    isolated_container = MemoryStoreStateContainer()
    monkeypatch.setattr(runtime, "_store_state_container", isolated_container)

    # Simulate a test replacing module singletons with fresh standalone instances
    # that are NOT backed by runtime._store_state_container.
    old_facts = FactStore(time_indexed_memory=None)
    old_persona = PersonaManager()
    old_reflection = ReflectionEngine(old_facts, old_persona)

    old_facts._facts["Neko"] = [{"id": "f1", "text": "cached"}]
    old_facts._external_daily_call_gate.last_call_at = 4321.5
    old_fact_lock = old_facts._get_lock("Neko")
    old_persist_lock = old_facts._get_persist_alock("Neko")
    old_persona._personas["Neko"] = {"master": {"facts": ["tea"]}}
    old_persona_lock = old_persona._get_alock("Neko")
    old_resolve_lock = old_persona._get_resolve_alock("Neko")
    old_reflection_lock = old_reflection._get_alock("Neko")

    subject = MemorySubject.participant("qq", "1001")
    await old_facts.abegin_subject_forget("Neko", subject)
    await old_reflection.abegin_subject_forget("Neko", subject)
    old_tx_lock = old_facts._get_subject_forget_transaction_lock("Neko", subject)

    monkeypatch.setattr(runtime, "fact_store", old_facts)
    monkeypatch.setattr(runtime, "persona_manager", old_persona)
    monkeypatch.setattr(runtime, "reflection_engine", old_reflection)

    ok = await runtime.reload_memory_components()
    assert ok is True

    new_facts = runtime.fact_store
    new_persona = runtime.persona_manager
    new_reflection = runtime.reflection_engine
    assert new_facts is not old_facts
    assert new_persona is not old_persona
    assert new_reflection is not old_reflection

    # Must have reused the test-replaced old instances' shared states, not the unused root container.
    assert new_facts._shared_state is old_facts._shared_state
    assert new_facts._shared_state is not isolated_container.facts
    assert new_facts._external_daily_call_gate is old_facts._external_daily_call_gate
    assert new_facts._external_daily_call_gate.last_call_at == 4321.5
    assert new_facts._get_lock("Neko") is old_fact_lock
    assert new_facts._get_persist_alock("Neko") is old_persist_lock
    assert new_facts._locks_guard is old_facts._locks_guard
    assert new_facts._facts is old_facts._facts
    assert new_facts._subject_forget_is_active("Neko", subject)
    assert new_facts._get_subject_forget_transaction_lock("Neko", subject) is old_tx_lock

    assert new_persona._shared_state is old_persona._shared_state
    assert new_persona._shared_state is not isolated_container.persona
    assert new_persona._get_alock("Neko") is old_persona_lock
    assert new_persona._get_resolve_alock("Neko") is old_resolve_lock
    assert new_persona._alocks_guard is old_persona._alocks_guard
    assert new_persona._personas is old_persona._personas

    assert new_reflection._shared_state is old_reflection._shared_state
    assert new_reflection._shared_state is not isolated_container.reflection
    assert new_reflection._get_alock("Neko") is old_reflection_lock
    assert new_reflection._alocks_guard is old_reflection._alocks_guard
    assert new_reflection._subject_forget_is_active("Neko", subject)

    # A second reload continues carrying the exact same gate & state forward.
    new_facts._external_daily_call_gate.last_call_at = 5555.25
    assert await runtime.reload_memory_components() is True
    assert runtime.fact_store._external_daily_call_gate is old_facts._external_daily_call_gate
    assert runtime.fact_store._external_daily_call_gate.last_call_at == 5555.25


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["plain", "publish", "publish_failed_rebuild"])
async def test_explicit_publication_cannot_reuse_an_old_archive_view(monkeypatch, tmp_path, mode):
    from app.memory_server import outbox_infra, review, routes
    from utils.file_utils import atomic_write_json

    _patch_reload_surroundings(monkeypatch)
    monkeypatch.setattr(routes, "_published_locale_identities", {})
    monkeypatch.setattr(routes, "_pending_hot_summaries", {})
    monkeypatch.setattr(routes, "_held_new_dialog_locales", {})
    monkeypatch.setattr(outbox_infra, "_volatile_cache_repairs", {})
    monkeypatch.setattr(review, "resume_character_derived_task_admission", AsyncMock())
    monkeypatch.setattr(runtime, "_store_state_container", MemoryStoreStateContainer())
    cm = runtime._config_manager
    cm.memory_dir = str(tmp_path)
    old_facts = FactStore(time_indexed_memory=None)
    old_persona = PersonaManager()
    monkeypatch.setattr(runtime, "fact_store", old_facts)
    monkeypatch.setattr(runtime, "persona_manager", old_persona)
    old_facts._facts["Neko"] = [{"id": "old"}]
    old_persona._personas["Neko"] = {"master": {"facts": [{"id": "old"}]}}
    old_facts._facts["Other"] = keep_facts = [{"id": "keep"}]
    old_persona._personas["Other"] = keep_persona = {"master": {"facts": [{"id": "keep"}]}}
    persist = old_facts._get_persist_alock("Neko")
    persona_lock = old_persona._get_alock("Neko")
    directory = tmp_path / "Neko"
    await asyncio.to_thread(directory.mkdir)
    await asyncio.to_thread(atomic_write_json, directory / "facts.json", [{"id": "fresh"}])
    await asyncio.to_thread(
        atomic_write_json, directory / "persona.json", {"master": {"facts": [{"id": "fresh"}]}},
    )
    if mode == "publish_failed_rebuild":
        def unavailable():
            raise RuntimeError("rebuild failed after publication")

        monkeypatch.setattr(runtime, "CompressedRecentHistoryManager", unavailable)
    ok = await runtime.reload_memory_components(
        resume_derived_task_names={"Neko"} if mode != "plain" else None,
    )
    assert ok == (mode != "publish_failed_rebuild")
    facts, persona = runtime.fact_store, runtime.persona_manager
    facts._config_manager = persona._config_manager = cm
    assert facts._get_persist_alock("Neko") is persist
    assert persona._get_alock("Neko") is persona_lock
    assert facts._facts["Other"] is keep_facts
    assert persona._personas["Other"] is keep_persona
    current_facts = await facts.aload_facts("Neko")
    current_persona = await persona.apeek_persona("Neko")
    expected = "old" if mode == "plain" else "fresh"
    assert (current_facts[0]["id"], current_persona["master"]["facts"][0]["id"]) == (expected, expected)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_reload_falls_back_to_container_when_old_is_none_or_mock_or_bare(monkeypatch):
    """None, MagicMock, or __new__-constructed old components fall back to _store_state_container."""
    _patch_reload_surroundings(monkeypatch)
    fresh_container = MemoryStoreStateContainer()
    monkeypatch.setattr(runtime, "_store_state_container", fresh_container)
    monkeypatch.setattr(runtime, "fact_store", MagicMock())
    monkeypatch.setattr(runtime, "persona_manager", PersonaManager.__new__(PersonaManager))
    monkeypatch.setattr(runtime, "reflection_engine", None)

    assert await runtime.reload_memory_components() is True

    assert runtime.fact_store._shared_state is fresh_container.facts
    assert fresh_container.facts.external_daily_call_gate is runtime.fact_store._external_daily_call_gate
    assert runtime.persona_manager._shared_state is fresh_container.persona
    assert runtime.reflection_engine._shared_state is fresh_container.reflection

    # Subsequent reload shares the container's gate & locks automatically.
    runtime.fact_store._external_daily_call_gate.last_call_at = 77.5
    prev_facts = runtime.fact_store
    assert await runtime.reload_memory_components() is True
    assert runtime.fact_store is not prev_facts
    assert runtime.fact_store._shared_state is fresh_container.facts
    assert runtime.fact_store._external_daily_call_gate is prev_facts._external_daily_call_gate
    assert runtime.fact_store._external_daily_call_gate.last_call_at == 77.5


@pytest.mark.unit
@pytest.mark.asyncio
async def test_startup_init_wires_stores_to_store_state_container(monkeypatch):
    """ensure_memory_server_runtime_initialized binds all three stores to _store_state_container."""
    fresh_container = MemoryStoreStateContainer()
    fake_cm = MagicMock()
    fake_cm.memory_dir = "."
    fake_cm.ensure_memory_directory = MagicMock()
    fake_cm.aload_characters = AsyncMock(return_value={"猫娘": {}})
    fake_cm.awarmup_region_check = AsyncMock(return_value=True)

    monkeypatch.setattr(runtime, "_store_state_container", fresh_container)
    monkeypatch.setattr(runtime, "_memory_runtime_init_completed", False)
    monkeypatch.setattr(runtime, "_memory_background_tasks_started", True)
    monkeypatch.setattr(runtime, "recent_history_manager", None)
    monkeypatch.setattr(runtime, "settings_manager", None)
    monkeypatch.setattr(runtime, "time_manager", None)
    monkeypatch.setattr(runtime, "fact_store", None)
    monkeypatch.setattr(runtime, "persona_manager", None)
    monkeypatch.setattr(runtime, "reflection_engine", None)
    monkeypatch.setattr(runtime, "cursor_store", None)
    monkeypatch.setattr(runtime, "outbox", None)
    monkeypatch.setattr(runtime, "event_log", None)
    monkeypatch.setattr(runtime, "reconciler", None)
    monkeypatch.setattr(runtime, "fact_dedup_resolver", None)
    monkeypatch.setattr(runtime, "pinned_fact_store", None)
    monkeypatch.setattr(runtime, "experience_store", None)
    monkeypatch.setattr(runtime, "user_profile_store", None)
    monkeypatch.setattr(runtime, "_config_manager", fake_cm)
    monkeypatch.setattr(runtime, "is_cloudsave_disabled", lambda: True)
    monkeypatch.setattr(runtime, "CompressedRecentHistoryManager", lambda: SimpleNamespace())
    monkeypatch.setattr(runtime, "ImportantSettingsManager", lambda: SimpleNamespace())
    monkeypatch.setattr(runtime, "CursorStore", lambda: SimpleNamespace())
    monkeypatch.setattr(runtime, "Outbox", lambda: SimpleNamespace())
    monkeypatch.setattr(runtime, "EventLog", lambda: SimpleNamespace())
    monkeypatch.setattr(runtime, "Reconciler", lambda _ev: SimpleNamespace())
    monkeypatch.setattr(runtime, "_register_evidence_handlers", lambda *_a, **_kw: None)
    monkeypatch.setattr(runtime, "_spawn_background_task", lambda coro: coro.close())
    monkeypatch.setattr("memory.migrate_to_character_dirs", lambda *_a, **_kw: None)
    monkeypatch.setattr("memory.experiences.ExperienceStore", lambda _cm: SimpleNamespace())
    monkeypatch.setattr("memory.user_profile.UserProfileStore", lambda **_kw: SimpleNamespace())
    monkeypatch.setattr("memory.trust_store.aload_pool", AsyncMock(return_value=None))
    monkeypatch.setattr("app.memory_server.gates._aload_maint_state", AsyncMock(return_value=None))
    monkeypatch.setattr("app.memory_server.long_term_sync.register_replay", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        "memory.analytics.snapshots.register_snapshot_restore_replay",
        lambda *_a, **_kw: None,
    )
    monkeypatch.setattr(
        "utils.token_tracker.TokenTracker.get_instance",
        lambda: SimpleNamespace(
            start_periodic_save=lambda: None,
            record_app_start=lambda **_kw: None,
        ),
    )
    monkeypatch.setattr("utils.token_tracker.install_hooks", lambda: None)

    initialized = await runtime.ensure_memory_server_runtime_initialized(reason="unit-test")
    assert initialized is True
    assert runtime.fact_store._shared_state is fresh_container.facts
    assert fresh_container.facts.external_daily_call_gate is runtime.fact_store._external_daily_call_gate
    assert runtime.persona_manager._shared_state is fresh_container.persona
    assert runtime.reflection_engine._shared_state is fresh_container.reflection


@pytest.mark.unit
@pytest.mark.asyncio
async def test_reload_degrades_when_store_constructors_are_patched_to_custom_stubs(
    monkeypatch,
):
    """Monkeypatched store factories without a shared_state parameter must not raise TypeError."""
    _patch_reload_surroundings(monkeypatch)
    seen_calls: list[str] = []

    class _StubFactStore:
        def __init__(self, *, time_indexed_memory=None):
            seen_calls.append("facts")
            self.time_indexed_memory = time_indexed_memory

        def attach_dedup_resolver(self, _resolver):
            pass

        def attach_pinned_fact_store(self, _store):
            pass

    class _StubPersonaManager:
        def __init__(self, event_log=None):
            seen_calls.append("persona")
            self.event_log = event_log

    class _StubReflectionEngine:
        def __init__(self, fact_store, persona_manager, event_log=None):
            seen_calls.append("reflection")
            self.fact_store = fact_store
            self.persona_manager = persona_manager
            self.event_log = event_log

    monkeypatch.setattr(runtime, "FactStore", _StubFactStore)
    monkeypatch.setattr(runtime, "PersonaManager", _StubPersonaManager)
    monkeypatch.setattr(runtime, "ReflectionEngine", _StubReflectionEngine)
    monkeypatch.setattr(runtime, "fact_store", None)
    monkeypatch.setattr(runtime, "persona_manager", None)
    monkeypatch.setattr(runtime, "reflection_engine", None)

    assert await runtime.reload_memory_components() is True
    assert seen_calls == ["facts", "persona", "reflection"]
    assert isinstance(runtime.fact_store, _StubFactStore)
    assert isinstance(runtime.persona_manager, _StubPersonaManager)
    assert isinstance(runtime.reflection_engine, _StubReflectionEngine)


@pytest.mark.unit
def test_time_indexed_memory_has_active_engines_tracks_all_structures():
    """has_active_engines reflects engines, db_paths, _undisposed_pools, and __new__ instances."""
    bare = TimeIndexedMemory.__new__(TimeIndexedMemory)
    assert bare.has_active_engines() is False

    mgr = TimeIndexedMemory(recent_history_manager=None)
    assert mgr.has_active_engines() is False

    mgr.engines["Neko"] = MagicMock()
    assert mgr.has_active_engines() is True
    mgr.engines.clear()
    assert mgr.has_active_engines() is False

    mgr.db_paths["Neko"] = "/tmp/neko.db"
    assert mgr.has_active_engines() is True
    mgr.db_paths.clear()
    assert mgr.has_active_engines() is False

    mgr._undisposed_pools["Neko"] = set()
    assert mgr.has_active_engines() is False
    mgr._undisposed_pools["Neko"].add("sqlite:///tmp/neko.db")
    assert mgr.has_active_engines() is True
    mgr._undisposed_pools.clear()
    assert mgr.has_active_engines() is False


@pytest.mark.unit
def test_dispose_character_engines_evicts_empty_deferred_generations_in_place(tmp_path):
    """Empty deferred generations are evicted via late-bound in-place mutation of _deferred_time_managers."""
    from sqlalchemy import create_engine, text

    db_a = tmp_path / "a.db"
    db_b = tmp_path / "b.db"
    engine_a = create_engine(f"sqlite:///{db_a.as_posix()}")
    engine_b = create_engine(f"sqlite:///{db_b.as_posix()}")
    with engine_a.begin() as conn:
        conn.execute(text("CREATE TABLE probe (id INTEGER PRIMARY KEY)"))
    with engine_b.begin() as conn:
        conn.execute(text("CREATE TABLE probe (id INTEGER PRIMARY KEY)"))

    current = TimeIndexedMemory(recent_history_manager=None)
    single_char_gen = TimeIndexedMemory(recent_history_manager=None)
    single_char_gen.engines["Alpha"] = engine_a
    single_char_gen.db_paths["Alpha"] = str(db_a)

    multi_char_gen = TimeIndexedMemory(recent_history_manager=None)
    multi_char_gen.engines["Alpha"] = MagicMock()
    multi_char_gen.db_paths["Alpha"] = str(tmp_path / "alpha_old.db")
    multi_char_gen.engines["Beta"] = engine_b
    multi_char_gen.db_paths["Beta"] = str(db_b)

    already_empty_gen = TimeIndexedMemory(recent_history_manager=None)
    mock_gen = MagicMock()
    mock_gen.dispose_engine.return_value = False

    deferred = [single_char_gen, multi_char_gen, already_empty_gen, mock_gen]

    with patch.object(runtime, "time_manager", current), patch.object(
        runtime, "_deferred_time_managers", deferred,
    ):
        scanned, released = runtime._dispose_character_engines_across_generations("Alpha")
        assert scanned == 5
        assert released == 2
        # In-place mutation preserves list identity for facade & patch holders.
        assert runtime._deferred_time_managers is deferred
        assert single_char_gen not in deferred
        assert already_empty_gen not in deferred
        # multi_char_gen still owns Beta; mock_gen does not explicitly report False.
        assert deferred == [multi_char_gen, mock_gen]

        # Disposing Beta empties multi_char_gen and evicts it as well.
        scanned_b, released_b = runtime._dispose_character_engines_across_generations("Beta")
        assert scanned_b == 3
        assert released_b == 1
        assert runtime._deferred_time_managers is deferred
        assert deferred == [mock_gen]

    db_a.unlink()
    db_b.unlink()


@pytest.mark.unit
def test_dispose_retains_failed_generation_while_evicting_empty_sibling():
    """A generation whose disposal failed stays deferred for retries; empty siblings are evicted."""
    current = TimeIndexedMemory(recent_history_manager=None)

    failing_engine = MagicMock()
    failing_engine.dispose.side_effect = OSError("busy handle")
    failing_gen = TimeIndexedMemory(recent_history_manager=None)
    failing_gen.engines["Alpha"] = failing_engine
    failing_gen.db_paths["Alpha"] = "/tmp/failing_alpha.db"

    succeeding_engine = MagicMock()
    succeeding_gen = TimeIndexedMemory(recent_history_manager=None)
    succeeding_gen.engines["Alpha"] = succeeding_engine
    succeeding_gen.db_paths["Alpha"] = "/tmp/ok_alpha.db"

    deferred = [failing_gen, succeeding_gen]

    with patch.object(runtime, "time_manager", current), patch.object(
        runtime, "_deferred_time_managers", deferred,
    ):
        with pytest.raises(RuntimeError, match="failed to dispose character engines"):
            runtime._dispose_character_engines_across_generations("Alpha")

        assert runtime._deferred_time_managers is deferred
        assert failing_gen.has_active_engines() is True
        assert succeeding_gen.has_active_engines() is False
        assert deferred == [failing_gen]


@pytest.mark.unit
def test_prune_never_evicts_current_time_manager():
    """Even if current time_manager appears in _deferred_time_managers while empty, keep it."""
    current = TimeIndexedMemory(recent_history_manager=None)
    old_empty = TimeIndexedMemory(recent_history_manager=None)
    deferred = [current, old_empty]

    with patch.object(runtime, "time_manager", current), patch.object(
        runtime, "_deferred_time_managers", deferred,
    ):
        evicted = runtime._prune_empty_deferred_time_managers()

    assert evicted == 1
    assert deferred == [current]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_shutdown_skips_cleanup_for_empty_deferred_generations(monkeypatch):
    """shutdown_event_handler prunes already-empty deferred generations before dispatching cleanup."""
    empty_gen = TimeIndexedMemory(recent_history_manager=None)
    empty_cleanup = MagicMock()
    monkeypatch.setattr(empty_gen, "cleanup", empty_cleanup)

    active_gen = TimeIndexedMemory(recent_history_manager=None)
    active_gen.engines["Neko"] = MagicMock()
    active_cleanup = MagicMock()
    monkeypatch.setattr(active_gen, "cleanup", active_cleanup)

    current_gen = TimeIndexedMemory(recent_history_manager=None)
    current_cleanup = MagicMock()
    monkeypatch.setattr(current_gen, "cleanup", current_cleanup)

    monkeypatch.setattr(runtime, "_recent_sync_wake_task", None)
    monkeypatch.setattr(runtime, "embedding_warmup_worker", None)
    monkeypatch.setattr(runtime, "time_manager", current_gen)
    monkeypatch.setattr(runtime, "_deferred_time_managers", [empty_gen, active_gen])
    monkeypatch.setattr("app.memory_server.long_term_sync.close", AsyncMock(return_value=None))
    monkeypatch.setattr(
        "app.memory_server.knowledge_routes.stop_knowledge_runtime",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        "utils.token_tracker.TokenTracker.get_instance",
        lambda: SimpleNamespace(submit_save=lambda **_kw: None),
    )

    await runtime.shutdown_event_handler()

    empty_cleanup.assert_not_called()
    active_cleanup.assert_called_once_with()
    current_cleanup.assert_called_once_with()
    assert runtime._deferred_time_managers == []


@pytest.mark.unit
def test_evicted_generation_retracks_when_inflight_holder_opens_engine_later(
    tmp_path, monkeypatch,
):
    """An evicted generation must auto-retrack if an in-flight holder later opens a SQLite engine."""
    from sqlalchemy import create_engine, text

    monkeypatch.setattr(
        "memory.timeindex.assert_cloudsave_writable", lambda *_a, **_kw: None,
    )
    db_alpha = tmp_path / "alpha.db"
    db_beta = tmp_path / "beta.db"
    engine_alpha = create_engine(f"sqlite:///{db_alpha.as_posix()}")
    with engine_alpha.begin() as conn:
        conn.execute(text("CREATE TABLE probe (id INTEGER PRIMARY KEY)"))

    gen2 = TimeIndexedMemory(recent_history_manager=None)
    gen1 = TimeIndexedMemory(recent_history_manager=None)
    gen1.engines["Alpha"] = engine_alpha
    gen1.db_paths["Alpha"] = str(db_alpha)
    deferred = [gen1]

    with patch.object(runtime, "time_manager", gen2), patch.object(
        runtime, "_deferred_time_managers", deferred,
    ):
        scanned_a, released_a = runtime._dispose_character_engines_across_generations("Alpha")
        assert (scanned_a, released_a) == (2, 1)
        assert deferred == []
        assert gen1.has_active_engines() is False

        # An in-flight holder that captured gen1 before reload now opens Beta's SQLite DB.
        assert gen1._ensure_engine_exists("Beta", db_path=str(db_beta)) is True
        assert gen1.has_active_engines() is True
        assert deferred == [gen1]

        # Releasing Beta must scan gen1, dispose its SQLite pool, and re-evict gen1.
        scanned_b, released_b = runtime._dispose_character_engines_across_generations("Beta")
        assert (scanned_b, released_b) == (2, 1)
        assert "Beta" not in gen1.engines
        assert deferred == []

    db_alpha.unlink()
    db_beta.unlink()
    assert not db_beta.exists()


@pytest.mark.unit
def test_inflight_create_engine_blocks_mid_open_eviction(tmp_path, monkeypatch):
    """Concurrent prune must never evict a deferred generation mid-create_engine."""
    import threading
    import memory.timeindex as timeindex_mod

    monkeypatch.setattr(
        "memory.timeindex.assert_cloudsave_writable", lambda *_a, **_kw: None,
    )
    real_create_engine = timeindex_mod.create_engine
    entered_create = threading.Event()
    release_create = threading.Event()

    def _paused_create_engine(*args, **kwargs):
        entered_create.set()
        assert release_create.wait(timeout=5.0)
        return real_create_engine(*args, **kwargs)

    monkeypatch.setattr(timeindex_mod, "create_engine", _paused_create_engine)

    db_beta = tmp_path / "inflight_beta.db"
    gen2 = TimeIndexedMemory(recent_history_manager=None)
    gen1 = TimeIndexedMemory(
        recent_history_manager=None,
        on_engine_opened=runtime._retrack_deferred_time_manager,
    )
    deferred = [gen1]
    worker_result: dict[str, object] = {}

    def _open_beta():
        worker_result["ok"] = gen1._ensure_engine_exists("Beta", db_path=str(db_beta))

    with patch.object(runtime, "time_manager", gen2), patch.object(
        runtime, "_deferred_time_managers", deferred,
    ):
        worker = threading.Thread(target=_open_beta, daemon=True)
        worker.start()
        assert entered_create.wait(timeout=5.0)

        # Mid-create_engine: engines/db_paths are still empty, but in-flight counter protects gen1.
        assert "Beta" not in gen1.engines
        assert gen1.has_active_engines() is True
        assert runtime._prune_empty_deferred_time_managers() == 0
        assert deferred == [gen1]

        release_create.set()
        worker.join(timeout=5.0)
        assert not worker.is_alive()
        assert worker_result["ok"] is True
        assert "Beta" in gen1.engines
        assert deferred == [gen1]

        scanned, released = runtime._dispose_character_engines_across_generations("Beta")
        assert (scanned, released) == (2, 1)
        assert deferred == []

    db_beta.unlink()
    assert not db_beta.exists()


@pytest.mark.unit
def test_cleanup_retries_undisposed_pools_and_continues_after_sibling_error(tmp_path):
    """cleanup() retries _undisposed_pools after retain_on_failure=False and isolates errors."""
    from memory.timeindex import SQLChatMessageHistory

    db_alpha = tmp_path / "undisposed_alpha.db"
    norm_alpha, _ = TimeIndexedMemory(None)._build_sqlite_connection_string(
        str(db_alpha), readonly=False,
    )
    conn_str = f"sqlite:///{norm_alpha.replace(chr(92), '/')}"

    cached_attempts = {"count": 0}

    class _FlakyCachedEngine:
        def dispose(self):
            cached_attempts["count"] += 1
            if cached_attempts["count"] == 1:
                raise OSError("transient busy pool")

    mgr = TimeIndexedMemory(recent_history_manager=None)
    alpha_primary = MagicMock()
    beta_primary = MagicMock()
    mgr.engines["Alpha"] = alpha_primary
    mgr.db_paths["Alpha"] = str(db_alpha)
    mgr.engines["Beta"] = beta_primary
    mgr.db_paths["Beta"] = str(tmp_path / "beta.db")

    SQLChatMessageHistory._engine_cache[conn_str] = _FlakyCachedEngine()
    try:
        with pytest.raises(OSError, match="transient busy pool"):
            mgr.dispose_engine("Alpha", retain_on_failure=False)

        assert "Alpha" not in mgr.engines
        assert "Alpha" not in mgr.db_paths
        assert "Alpha" in mgr._undisposed_pools
        assert mgr.has_active_engines() is True

        # cleanup() must retry Alpha's undisposed pool and also dispose Beta.
        mgr.cleanup()
        assert cached_attempts["count"] == 2
        assert conn_str not in SQLChatMessageHistory._engine_cache
        assert not mgr._undisposed_pools
        assert "Beta" not in mgr.engines
        beta_primary.dispose.assert_called_once_with()
        assert mgr.has_active_engines() is False

        # If one character fails persistently during cleanup(), siblings still get disposed.
        failing_mgr = TimeIndexedMemory(recent_history_manager=None)
        broken_engine = MagicMock()
        broken_engine.dispose.side_effect = OSError("stuck handle")
        healthy_engine = MagicMock()
        failing_mgr.engines["A_broken"] = broken_engine
        failing_mgr.db_paths["A_broken"] = str(tmp_path / "broken.db")
        failing_mgr.engines["B_healthy"] = healthy_engine
        failing_mgr.db_paths["B_healthy"] = str(tmp_path / "healthy.db")

        with pytest.raises(OSError, match="stuck handle"):
            failing_mgr.cleanup()

        healthy_engine.dispose.assert_called_once_with()
        assert "B_healthy" not in failing_mgr.engines
    finally:
        SQLChatMessageHistory._engine_cache.pop(conn_str, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_consecutive_idle_reloads_evict_empty_generations_and_retrack_late_open(
    tmp_path, monkeypatch,
):
    """Repeated idle reloads do not accumulate empty generations, yet late opens still retrack."""
    _patch_reload_surroundings(monkeypatch)
    monkeypatch.setattr(
        "memory.timeindex.assert_cloudsave_writable", lambda *_a, **_kw: None,
    )
    monkeypatch.setattr(runtime, "_store_state_container", MemoryStoreStateContainer())

    captured_generations: list[TimeIndexedMemory] = []
    for _ in range(5):
        assert await runtime.reload_memory_components() is True
        captured_generations.append(runtime.time_manager)

    # All 4 superseded idle generations were pruned immediately on reload.
    assert runtime._deferred_time_managers == []

    # Late in-flight holder on the earliest evicted generation opens a real DB.
    db_late = tmp_path / "late_after_reloads.db"
    gen0 = captured_generations[0]
    assert gen0 is not runtime.time_manager
    assert gen0._ensure_engine_exists("LateChar", db_path=str(db_late)) is True
    assert runtime._deferred_time_managers == [gen0]

    # Shutdown cleans up the retracked generation so the SQLite file can be unlinked.
    monkeypatch.setattr(runtime, "_recent_sync_wake_task", None)
    monkeypatch.setattr(runtime, "embedding_warmup_worker", None)
    monkeypatch.setattr("app.memory_server.long_term_sync.close", AsyncMock(return_value=None))
    monkeypatch.setattr(
        "app.memory_server.knowledge_routes.stop_knowledge_runtime",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        "utils.token_tracker.TokenTracker.get_instance",
        lambda: SimpleNamespace(submit_save=lambda **_kw: None),
    )
    await runtime.shutdown_event_handler()

    assert runtime._deferred_time_managers == []
    assert "LateChar" not in gen0.engines
    db_late.unlink()
    assert not db_late.exists()


@pytest.mark.unit
def test_dekker_barrier_writable_open_racing_release_never_leaks_sqlite_handle(
    tmp_path, monkeypatch,
):
    """Writable open paused at _assert_timeindex_writable on an evicted generation is serialized by release."""
    import threading
    from unittest.mock import patch

    monkeypatch.setattr(
        "memory.timeindex.assert_cloudsave_writable", lambda *_a, **_kw: None,
    )
    db_alpha = tmp_path / "dekker_w_alpha.db"
    db_beta = tmp_path / "dekker_w_beta.db"

    fenced: set[str] = set()
    gen1 = TimeIndexedMemory(
        recent_history_manager=None,
        engine_admission_check=lambda name: name not in fenced,
        on_engine_opened=runtime._retrack_deferred_time_manager,
    )
    current = TimeIndexedMemory(
        recent_history_manager=None,
        engine_admission_check=lambda name: name not in fenced,
        on_engine_opened=runtime._retrack_deferred_time_manager,
    )
    assert gen1._ensure_engine_exists("Alpha", db_path=str(db_alpha)) is True

    deferred = [gen1]
    with (
        patch.object(runtime, "time_manager", current),
        patch.object(runtime, "_deferred_time_managers", deferred),
    ):
        # Evict gen1 after releasing Alpha.
        assert runtime._dispose_character_engines_across_generations("Alpha") == (2, 1)
        assert deferred == []

        entered_writable = threading.Event()
        allow_writable = threading.Event()
        orig_assert_writable = gen1._assert_timeindex_writable

        def _paused_assert_writable(name: str) -> None:
            if name == "Beta":
                entered_writable.set()
                assert allow_writable.wait(timeout=5.0)
            orig_assert_writable(name)

        monkeypatch.setattr(gen1, "_assert_timeindex_writable", _paused_assert_writable)

        worker_result: dict[str, object] = {}

        def _worker() -> None:
            try:
                worker_result["opened"] = gen1._ensure_engine_exists(
                    "Beta", db_path=str(db_beta), readonly=False,
                )
            except BaseException as exc:  # pragma: no cover - diagnostic capture
                worker_result["error"] = exc

        worker_thread = threading.Thread(target=_worker)
        worker_thread.start()
        assert entered_writable.wait(timeout=5.0)

        # Dekker barrier already retracked gen1 BEFORE admission/writability ran.
        assert deferred == [gen1]
        assert gen1.has_active_engines() is True

        release_result: dict[str, object] = {}
        release_done = threading.Event()

        def _release() -> None:
            try:
                fenced.add("Beta")
                release_result["counts"] = (
                    runtime._dispose_character_engines_across_generations("Beta")
                )
            except BaseException as exc:  # pragma: no cover - diagnostic capture
                release_result["error"] = exc
            finally:
                release_done.set()

        release_thread = threading.Thread(target=_release)
        release_thread.start()
        # Release must wait for gen1._get_engine_lock("Beta"), not skip gen1.
        assert release_done.wait(timeout=0.05) is False

        allow_writable.set()
        worker_thread.join(timeout=5.0)
        release_thread.join(timeout=5.0)
        assert not worker_thread.is_alive()
        assert not release_thread.is_alive()
        assert "error" not in worker_result
        assert "error" not in release_result
        assert worker_result["opened"] is True
        assert release_result["counts"] == (2, 1)
        assert "Beta" not in gen1.engines
        assert deferred == []

    db_alpha.unlink()
    db_beta.unlink()
    assert not db_beta.exists()


@pytest.mark.unit
def test_dekker_barrier_readonly_open_racing_release_never_leaks_sqlite_handle(
    tmp_path, monkeypatch,
):
    """Readonly open on an evicted generation either serializes with release or hits CharacterEngineAdmissionError."""
    import threading
    from unittest.mock import patch
    from memory.timeindex import CharacterEngineAdmissionError

    monkeypatch.setattr(
        "memory.timeindex.assert_cloudsave_writable", lambda *_a, **_kw: None,
    )
    db_alpha = tmp_path / "dekker_ro_alpha.db"
    db_beta = tmp_path / "dekker_ro_beta.db"

    # Seed db_beta on disk and immediately close its bootstrap handle.
    seed_mgr = TimeIndexedMemory(recent_history_manager=None)
    assert seed_mgr._ensure_engine_exists("Beta", db_path=str(db_beta), readonly=False) is True
    seed_mgr.dispose_engine("Beta")
    assert db_beta.is_file()

    fenced: set[str] = set()
    entered_admission = threading.Event()
    allow_admission = threading.Event()

    def _admission_check(name: str) -> bool:
        admitted = name not in fenced
        if name == "Beta" and not entered_admission.is_set():
            entered_admission.set()
            assert allow_admission.wait(timeout=5.0)
        return admitted

    gen1 = TimeIndexedMemory(
        recent_history_manager=None,
        engine_admission_check=_admission_check,
        on_engine_opened=runtime._retrack_deferred_time_manager,
    )
    current = TimeIndexedMemory(
        recent_history_manager=None,
        engine_admission_check=lambda name: name not in fenced,
        on_engine_opened=runtime._retrack_deferred_time_manager,
    )
    assert gen1._ensure_engine_exists("Alpha", db_path=str(db_alpha)) is True

    deferred = [gen1]
    with (
        patch.object(runtime, "time_manager", current),
        patch.object(runtime, "_deferred_time_managers", deferred),
    ):
        assert runtime._dispose_character_engines_across_generations("Alpha") == (2, 1)
        assert deferred == []

        # Case 1: worker reaches admission check AFTER Dekker publish; release must
        # snapshot gen1 and wait on _get_engine_lock before returning.
        worker_outcome: dict[str, object] = {}

        def _worker() -> None:
            try:
                worker_outcome["opened"] = gen1._ensure_engine_exists(
                    "Beta", db_path=str(db_beta), readonly=True,
                )
            except BaseException as exc:
                worker_outcome["error"] = exc

        worker_thread = threading.Thread(target=_worker)
        worker_thread.start()
        assert entered_admission.wait(timeout=5.0)
        assert deferred == [gen1]

        release_outcome: dict[str, object] = {}
        release_done = threading.Event()

        def _release() -> None:
            try:
                fenced.add("Beta")
                release_outcome["counts"] = (
                    runtime._dispose_character_engines_across_generations("Beta")
                )
            except BaseException as exc:  # pragma: no cover - diagnostic capture
                release_outcome["error"] = exc
            finally:
                release_done.set()

        release_thread = threading.Thread(target=_release)
        release_thread.start()
        assert release_done.wait(timeout=0.05) is False

        allow_admission.set()
        worker_thread.join(timeout=5.0)
        release_thread.join(timeout=5.0)
        assert not worker_thread.is_alive()
        assert not release_thread.is_alive()
        assert "error" not in worker_outcome
        assert "error" not in release_outcome
        # Admission already evaluated True before release fenced Beta, so the
        # worker opened the readonly engine — yet because Dekker published gen1
        # BEFORE admission ran, release snapshotted gen1, blocked on
        # _get_engine_lock, disposed the newly opened engine, and evicted gen1.
        assert worker_outcome["opened"] is True
        assert release_outcome["counts"] == (2, 1)
        assert "Beta" not in gen1.engines
        assert deferred == []

        # Case 2: once fenced and evicted, a subsequent readonly attempt raises
        # CharacterEngineAdmissionError and never opens a SQLite handle.
        with pytest.raises(CharacterEngineAdmissionError):
            gen1._ensure_engine_exists("Beta", db_path=str(db_beta), readonly=True)
        assert "Beta" not in gen1.engines
        assert runtime._prune_empty_deferred_time_managers() == 1
        assert deferred == []

    db_alpha.unlink()
    db_beta.unlink()
    assert not db_beta.exists()


@pytest.mark.unit
def test_lifecycle_gate_direct_calls_share_lock_retrack_and_prune_single_source(
    tmp_path, monkeypatch,
):
    """Direct CharacterLifecycleGate calls share lock, retrack hook, and pruning (standalone & runtime)."""
    from app.memory_server.lifecycle_gate import CharacterLifecycleGate

    monkeypatch.setattr(
        "memory.timeindex.assert_cloudsave_writable", lambda *_a, **_kw: None,
    )
    gate = CharacterLifecycleGate()
    db_alpha = tmp_path / "gate_alpha.db"
    db_beta = tmp_path / "gate_beta.db"

    gen1 = TimeIndexedMemory(recent_history_manager=None)
    current = TimeIndexedMemory(recent_history_manager=None)
    gate._owned_time_manager = current
    assert gen1._ensure_engine_exists("Alpha", db_path=str(db_alpha)) is True

    # Deferring via gate attaches the retracking callback and tracks gen1.
    gate.defer_time_manager_cleanup(gen1)
    assert gate._owned_deferred_time_managers == [gen1]
    assert gen1._on_engine_opened == gate.retrack_deferred_time_manager

    # Disposing Alpha through gate evicts now-empty gen1.
    assert gate.dispose_character_engines_across_generations("Alpha") == (2, 1)
    assert gate._owned_deferred_time_managers == []

    # Opening Beta later on evicted gen1 retracks it into the standalone gate.
    assert gen1._ensure_engine_exists("Beta", db_path=str(db_beta)) is True
    assert gate._owned_deferred_time_managers == [gen1]

    # Shutdown drain returns both gen1 and current while emptying the queue.
    drained = gate.drain_time_managers_for_shutdown()
    assert drained == [gen1, current]
    assert gate._owned_deferred_time_managers == []

    for mgr in drained:
        mgr.cleanup()
    db_alpha.unlink()
    db_beta.unlink()
    assert not db_beta.exists()
