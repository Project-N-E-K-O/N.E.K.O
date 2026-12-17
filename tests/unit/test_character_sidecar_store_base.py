# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit tests for CharacterSidecarStoreBase and the L1 sidecar lifecycle registry."""

from __future__ import annotations

import ast
import importlib
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from memory import (
    anti_repeat,
    anti_repeat_effects,
    startup_greeting_history,
    user_directives,
)
from memory.sidecar_store import CharacterSidecarStoreBase
from utils import character_memory


_SIDECAR_SPECS = [
    pytest.param(
        anti_repeat,
        "AntiRepeatCorpus",
        "_GLOBAL_CORPUS",
        "get_anti_repeat_corpus",
        "anti_repeat_corpus.json",
        id="anti_repeat",
    ),
    pytest.param(
        anti_repeat_effects,
        "AntiRepeatEffectStore",
        "_GLOBAL_STORE",
        "get_anti_repeat_effect_store",
        "anti_repeat_effects.json",
        id="anti_repeat_effects",
    ),
    pytest.param(
        startup_greeting_history,
        "StartupGreetingHistory",
        "_GLOBAL_HISTORY",
        "get_startup_greeting_history",
        "startup_greetings.json",
        id="startup_greeting_history",
    ),
    pytest.param(
        user_directives,
        "UserDirectivesManager",
        "_GLOBAL_MANAGER",
        "get_user_directives_manager",
        "user_directives.json",
        id="user_directives",
    ),
]


def _make_config_manager(tmp_path: Path):
    cm = MagicMock()
    cm.memory_dir = str(tmp_path)
    cm.app_docs_dir = str(tmp_path)
    cm.load_root_state.return_value = {"mode": "normal"}
    return cm


def _build_store(mod, class_name: str, tmp_path: Path):
    cls = getattr(mod, class_name)
    cm = _make_config_manager(tmp_path)
    if class_name == "StartupGreetingHistory":
        return cls(cm)
    store = cls()
    store._config_manager = cm
    return store


def test_l1_character_memory_has_no_memory_imports_or_hardcoded_evictor_table():
    """L1 utils/character_memory.py must never reverse-import memory.* or hardcode evictors."""
    source = Path("utils/character_memory.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not (
                    alias.name == "memory" or alias.name.startswith("memory.")
                ), f"forbidden L1->L2 import: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not (
                mod == "memory" or mod.startswith("memory.")
            ), f"forbidden L1->L2 import: {mod}"
    assert not hasattr(character_memory, "_CHARACTER_RUNTIME_CACHE_EVICTORS")


def test_l1_registry_idempotent_overwrite_and_importlib_reload(
    tmp_path: Path, monkeypatch
):
    """Re-registering the same module_name or calling importlib.reload must overwrite idempotently."""
    module_name = "_synthetic_sidecar_reload_test_mod"
    module_file = tmp_path / f"{module_name}.py"
    module_file.write_text(
        "from utils.character_memory import register_character_sidecar_lifecycle\n"
        "EVENTS = []\n"
        "VERSION = 1\n"
        "register_character_sidecar_lifecycle(\n"
        "    __name__,\n"
        "    evict=lambda *names: EVENTS.append((VERSION, 'evict', names)),\n"
        "    retire=lambda *names: EVENTS.append((VERSION, 'retire', names)),\n"
        "    revive=lambda *names: EVENTS.append((VERSION, 'revive', names)),\n"
        ")\n",
        encoding="utf-8",
    )

    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    loaded = importlib.import_module(module_name)
    try:
        assert module_name in character_memory._REGISTERED_SIDECAR_LIFECYCLE_HANDLERS

        character_memory.evict_character_runtime_caches("Neko")
        assert loaded.EVENTS == [(1, "evict", ("Neko",))]

        # Update module source (distinct byte length so Python invalidates .pyc
        # even within a coarse filesystem mtime tick) and reload.
        module_file.write_text(
            "from utils.character_memory import register_character_sidecar_lifecycle\n"
            "EVENTS = []\n"
            "VERSION = 2  # reloaded version\n"
            "register_character_sidecar_lifecycle(\n"
            "    __name__,\n"
            "    evict=lambda *names: EVENTS.append((VERSION, 'evict', names)),\n"
            "    retire=lambda *names: EVENTS.append((VERSION, 'retire', names)),\n"
            "    revive=lambda *names: EVENTS.append((VERSION, 'revive', names)),\n"
            ")\n",
            encoding="utf-8",
        )
        importlib.invalidate_caches()
        reloaded = importlib.reload(loaded)
        assert (
            list(character_memory._REGISTERED_SIDECAR_LIFECYCLE_HANDLERS).count(
                module_name
            )
            == 1
        )
        character_memory.retire_character_runtime_caches("Neko")
        character_memory.revive_character_runtime_caches("Neko")
        assert reloaded.EVENTS == [
            (2, "retire", ("Neko",)),
            (2, "revive", ("Neko",)),
        ]
    finally:
        character_memory.unregister_character_sidecar_lifecycle(module_name)
        sys.modules.pop(module_name, None)


def test_l1_registry_isolates_failing_handler_and_validates_inputs():
    """One failing sidecar callback must not prevent sibling handlers from running."""
    seen: list[tuple[str, tuple[str, ...]]] = []

    def _boom(*_names: str) -> None:
        raise RuntimeError("boom")

    character_memory.register_character_sidecar_lifecycle(
        "_test_sidecar_boom",
        evict=_boom,
        retire=_boom,
        revive=_boom,
    )
    character_memory.register_character_sidecar_lifecycle(
        "_test_sidecar_ok",
        evict=lambda *n: seen.append(("evict", n)),
        retire=lambda *n: seen.append(("retire", n)),
        revive=lambda *n: seen.append(("revive", n)),
    )
    try:
        character_memory.evict_character_runtime_caches("A")
        character_memory.retire_character_runtime_caches("B")
        character_memory.revive_character_runtime_caches("C")
        assert seen == [
            ("evict", ("A",)),
            ("retire", ("B",)),
            ("revive", ("C",)),
        ]
    finally:
        character_memory.unregister_character_sidecar_lifecycle("_test_sidecar_boom")
        character_memory.unregister_character_sidecar_lifecycle("_test_sidecar_ok")

    with pytest.raises(ValueError):
        character_memory.register_character_sidecar_lifecycle(
            "", evict=lambda *_: None, retire=lambda *_: None, revive=lambda *_: None
        )
    with pytest.raises(TypeError):
        character_memory.register_character_sidecar_lifecycle(
            "_bad", evict=None, retire=lambda *_: None, revive=lambda *_: None  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError):
        character_memory._run_character_cache_evictors(("A",), mode="invalid")


@pytest.mark.parametrize(
    ("mod", "class_name", "global_attr", "getter_name", "filename"),
    _SIDECAR_SPECS,
)
def test_all_four_sidecars_inherit_base_and_register_with_l1(
    mod, class_name, global_attr, getter_name, filename
):
    cls = getattr(mod, class_name)
    assert issubclass(cls, CharacterSidecarStoreBase)
    assert mod.__name__ in character_memory._REGISTERED_SIDECAR_LIFECYCLE_HANDLERS
    assert getattr(mod, "_SIDECAR_FILENAME") == filename


@pytest.mark.parametrize(
    ("mod", "class_name", "global_attr", "getter_name", "filename"),
    _SIDECAR_SPECS,
)
def test_all_four_sidecars_preserve_three_state_lifecycle_semantics(
    tmp_path: Path, mod, class_name, global_attr, getter_name, filename
):
    """Verify exact evict / retire / revive semantics across all 4 sidecar stores."""
    store = _build_store(mod, class_name, tmp_path)
    name = "Mimi"
    sentinel_cache = {"sentinel": True}

    # 1. LIVE identity: revive_character must NOT drop cache or advance sequence fence.
    store._cache[name] = sentinel_cache
    store._staged_seq[name] = 5
    store._written_seq[name] = 2

    store.revive_character(name)

    assert store._cache.get(name) is sentinel_cache
    assert store._staged_seq[name] == 5
    assert store._written_seq[name] == 2
    assert name not in store._retired

    # 2. retire_character: drops cache, advances fence, marks retired, forbids makedirs.
    store.retire_character(name)

    assert name not in store._cache
    assert store._staged_seq[name] == 5
    assert store._written_seq[name] == 5
    assert name in store._retired
    assert store._write_file_path(name) is None
    assert not (tmp_path / name).exists()

    # 3. Retired identity with stale cache reloaded before rmtree:
    #    revive_character lifts retirement AND drops the stale retired cache.
    store._cache[name] = {"stale_deleted_identity": True}
    store._staged_seq[name] = 7
    store._written_seq[name] = 5

    store.revive_character(name)

    assert name not in store._retired
    assert name not in store._cache
    assert store._written_seq[name] == 7
    resolved_path = store._write_file_path(name)
    assert resolved_path == str(tmp_path / name / filename)
    assert (tmp_path / name).is_dir()

    # 4. evict_character: drops cache, advances fence, and lifts retirement.
    store.retire_character(name)
    assert name in store._retired
    store._cache[name] = {"loaded": True}
    store._staged_seq[name] = 9

    store.evict_character(name)

    assert name not in store._cache
    assert store._written_seq[name] == 9
    assert name not in store._retired


@pytest.mark.parametrize(
    ("mod", "class_name", "global_attr", "getter_name", "filename"),
    _SIDECAR_SPECS,
)
def test_all_four_sidecars_enforce_write_fence_and_memory_root_confinement(
    tmp_path: Path, mod, class_name, global_attr, getter_name, filename
):
    """Write fence and path-traversal checks must block writes before ensure_character_dir."""
    store = _build_store(mod, class_name, tmp_path)

    # Unsafe names must never create directories.
    for unsafe in (".", "..", "nested/child", "nested\\child"):
        assert store._write_file_path(unsafe) is None

    # Active process-wide write fence must refuse writes even for a live name.
    character_memory.set_character_write_fence("Fenced", fenced=True)
    try:
        assert store._write_file_path("Fenced") is None
        assert not (tmp_path / "Fenced").exists()
    finally:
        character_memory.set_character_write_fence("Fenced", fenced=False)

    # Once unfenced, writes are permitted again.
    target = store._write_file_path("Fenced")
    assert target == str(tmp_path / "Fenced" / filename)
    assert (tmp_path / "Fenced").is_dir()


@pytest.mark.parametrize(
    ("mod", "class_name", "global_attr", "getter_name", "filename"),
    _SIDECAR_SPECS,
)
def test_all_four_sidecars_late_bind_pending_retirements_monkeypatch(
    tmp_path: Path, monkeypatch, mod, class_name, global_attr, getter_name, filename
):
    """Monkeypatching mod._PENDING_RETIREMENTS or clearing it (as conftest does) must work."""
    cm = _make_config_manager(tmp_path)
    monkeypatch.setattr(mod, "get_config_manager", lambda: cm)

    # 1. Retire before singleton exists -> writes into the monkeypatched module set.
    replacement_pending: set[str] = set()
    monkeypatch.setattr(mod, global_attr, None)
    monkeypatch.setattr(mod, "_PENDING_RETIREMENTS", replacement_pending)

    character_memory.retire_character_runtime_caches("GhostBeforeBoot")
    assert "GhostBeforeBoot" in replacement_pending
    assert getattr(mod, global_attr) is None

    store = getattr(mod, getter_name)()
    assert "GhostBeforeBoot" in store._retired
    assert store._write_file_path("GhostBeforeBoot") is None

    # 2. Pre-seeded monkeypatched set is honored on fresh singleton construction.
    monkeypatch.setattr(mod, global_attr, None)
    monkeypatch.setattr(mod, "_PENDING_RETIREMENTS", {"PreSeeded"})

    store2 = getattr(mod, getter_name)()
    assert "PreSeeded" in store2._retired
    assert "GhostBeforeBoot" not in store2._retired

    # 3. Clearing mod._PENDING_RETIREMENTS (conftest autouse pattern) clears pending state.
    mod._PENDING_RETIREMENTS.clear()
    monkeypatch.setattr(mod, global_attr, None)

    store3 = getattr(mod, getter_name)()
    assert "PreSeeded" not in store3._retired


@pytest.mark.parametrize(
    ("mod", "class_name", "global_attr", "getter_name", "filename"),
    _SIDECAR_SPECS,
)
def test_all_four_sidecars_late_bind_atomic_write_json_monkeypatch(
    tmp_path: Path, monkeypatch, mod, class_name, global_attr, getter_name, filename
):
    """Monkeypatching mod.atomic_write_json AFTER construction must intercept writes."""
    store = _build_store(mod, class_name, tmp_path)
    calls: list[tuple[str, object]] = []

    def _spy(path, payload, **kwargs):
        calls.append((str(path), payload))

    monkeypatch.setattr(mod, "atomic_write_json", _spy)

    if class_name == "UserDirectivesManager":
        store.record("Neko", locale="zh", kind="ban_topic", term="加班", now=1000.0)
    else:
        store._flush_snapshot("Neko", {"version": 1, "marker": class_name}, 1)

    assert len(calls) == 1
    assert calls[0][0] == str(tmp_path / "Neko" / filename)


def test_base_sequence_fence_and_write_fence_cache_pop(tmp_path: Path):
    """Out-of-order snapshots are dropped by seq, and write-fence refusal pops cache only when configured."""
    cm = _make_config_manager(tmp_path)
    store = CharacterSidecarStoreBase(
        filename="sample.json",
        config_manager=cm,
        log_prefix="[Sample]",
        pop_cache_on_write_fence=True,
    )

    store._flush_snapshot("Neko", {"seq": 2}, 2)
    store._flush_snapshot("Neko", {"seq": 1}, 1)
    persisted = json.loads((tmp_path / "Neko" / "sample.json").read_text(encoding="utf-8"))
    assert persisted == {"seq": 2}
    assert store._written_seq["Neko"] == 2

    # Write-fence refusal pops _cache when pop_cache_on_write_fence=True and raises on raise_on_error.
    store._cache["Neko"] = {"in_memory": True}
    character_memory.set_character_write_fence("Neko", fenced=True)
    try:
        with pytest.raises(RuntimeError, match="refused the write"):
            store._flush_snapshot("Neko", {"seq": 3}, 3, raise_on_error=True)
        assert "Neko" not in store._cache
        assert store._written_seq["Neko"] == 3
    finally:
        character_memory.set_character_write_fence("Neko", fenced=False)


def test_detached_flush_sync_fallback_contract(tmp_path: Path):
    """Without a running event loop, detached_sync_fallback controls whether flush runs inline."""
    cm = _make_config_manager(tmp_path)
    no_fallback = CharacterSidecarStoreBase(
        filename="no_fallback.json",
        config_manager=cm,
        detached_sync_fallback=False,
    )
    with_fallback = CharacterSidecarStoreBase(
        filename="with_fallback.json",
        config_manager=cm,
        detached_sync_fallback=True,
    )

    no_fallback.flush_staged_detached(("Neko", {"ok": True}, 1))
    assert not (tmp_path / "Neko" / "no_fallback.json").exists()

    with_fallback.flush_staged_detached(("Neko", {"ok": True}, 1))
    assert (tmp_path / "Neko" / "with_fallback.json").is_file()


@pytest.mark.parametrize(
    ("mod", "class_name", "global_attr", "getter_name", "filename"),
    _SIDECAR_SPECS,
)
def test_all_four_sidecars_support_new_without_init_for_path_resolution(
    tmp_path: Path, mod, class_name, global_attr, getter_name, filename
):
    """Test fixtures that instantiate via cls.__new__(cls) must still resolve sidecar paths."""
    cls = getattr(mod, class_name)
    store = cls.__new__(cls)
    store._config_manager = _make_config_manager(tmp_path)
    store._retired = set()
    assert store._file_path("Neko") == str(tmp_path / "Neko" / filename)
    assert store._write_file_path("Neko") == str(tmp_path / "Neko" / filename)


@pytest.mark.parametrize(
    ("mod", "class_name", "global_attr", "getter_name", "filename"),
    _SIDECAR_SPECS,
)
def test_all_four_sidecars_pre_construction_retire_then_revive_clears_pending(
    tmp_path: Path, monkeypatch, mod, class_name, global_attr, getter_name, filename
):
    """Retiring then reviving before singleton creation leaves the name live on first build."""
    cm = _make_config_manager(tmp_path)
    monkeypatch.setattr(mod, "get_config_manager", lambda: cm)
    monkeypatch.setattr(mod, global_attr, None)
    monkeypatch.setattr(mod, "_PENDING_RETIREMENTS", set())

    character_memory.retire_character_runtime_caches("Ephemeral")
    assert "Ephemeral" in mod._PENDING_RETIREMENTS
    assert getattr(mod, global_attr) is None

    character_memory.revive_character_runtime_caches("Ephemeral")
    assert "Ephemeral" not in mod._PENDING_RETIREMENTS
    assert getattr(mod, global_attr) is None

    store = getattr(mod, getter_name)()
    assert "Ephemeral" not in store._retired
    assert store._write_file_path("Ephemeral") == str(tmp_path / "Ephemeral" / filename)


@pytest.mark.parametrize(
    ("mod", "evict_attr", "retire_attr", "revive_attr"),
    [
        pytest.param(
            anti_repeat,
            "evict_cached_anti_repeat_corpus",
            "retire_cached_anti_repeat_corpus",
            "revive_cached_anti_repeat_corpus",
            id="anti_repeat",
        ),
        pytest.param(
            anti_repeat_effects,
            "evict_cached_anti_repeat_effects",
            "retire_cached_anti_repeat_effects",
            "revive_cached_anti_repeat_effects",
            id="anti_repeat_effects",
        ),
        pytest.param(
            startup_greeting_history,
            "evict_cached_startup_greeting_history",
            "retire_cached_startup_greeting_history",
            "revive_cached_startup_greeting_history",
            id="startup_greeting_history",
        ),
        pytest.param(
            user_directives,
            "evict_cached_user_directives",
            "retire_cached_user_directives",
            "revive_cached_user_directives",
            id="user_directives",
        ),
    ],
)
def test_l1_dispatch_observes_monkeypatched_module_lifecycle_hooks(
    monkeypatch, mod, evict_attr, retire_attr, revive_attr
):
    """L1 character_memory dispatch resolves module lifecycle hooks via late binding."""
    seen: list[tuple[str, tuple[str, ...]]] = []
    monkeypatch.setattr(mod, evict_attr, lambda *n: seen.append(("evict", n)))
    monkeypatch.setattr(mod, retire_attr, lambda *n: seen.append(("retire", n)))
    monkeypatch.setattr(mod, revive_attr, lambda *n: seen.append(("revive", n)))

    character_memory.evict_character_runtime_caches("PatchTarget")
    character_memory.retire_character_runtime_caches("PatchTarget")
    character_memory.revive_character_runtime_caches("PatchTarget")

    assert seen == [
        ("evict", ("PatchTarget",)),
        ("retire", ("PatchTarget",)),
        ("revive", ("PatchTarget",)),
    ]


