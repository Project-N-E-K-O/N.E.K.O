"""Regression tests for ConfigManager singleton reuse and log deduplication."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

import plugin.settings as plugin_settings
import utils.config_manager as config_manager_module
from utils.config_manager import (
    ConfigManager,
    get_config_manager,
    get_plugins_directory,
    reset_config_manager_cache,
)


@pytest.fixture(autouse=True)
def _isolated_config_manager_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate ConfigManager roots and reset singleton/log caches around each test."""
    appdata_dir = tmp_path / "appdata"
    appdata_dir.mkdir(parents=True, exist_ok=True)
    selected_root = tmp_path / "selected_a" / "N.E.K.O"
    anchor_root = tmp_path / "anchor" / "N.E.K.O"
    # The runtime root exists, as it does after first-run setup; a missing root is a
    # cache miss in get_plugins_directory() and is covered by its own test.
    selected_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("LOCALAPPDATA", str(appdata_dir))
    monkeypatch.setenv("APPDATA", str(appdata_dir))
    monkeypatch.setenv("XDG_DATA_HOME", str(appdata_dir))
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(selected_root))
    monkeypatch.setenv("NEKO_STORAGE_ANCHOR_ROOT", str(anchor_root))
    monkeypatch.delenv("_NEKO_MAIN_SERVER_INITIALIZED", raising=False)
    monkeypatch.setattr(
        ConfigManager,
        "_get_legacy_storage_candidates",
        lambda self: [],
    )
    monkeypatch.setattr(
        ConfigManager,
        "_get_legacy_document_candidates",
        lambda self: [],
    )

    reset_config_manager_cache()
    try:
        yield tmp_path, appdata_dir, selected_root
    finally:
        reset_config_manager_cache()


def test_get_plugins_directory_reuses_singleton(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated get_plugins_directory / get_plugin_state_root calls reuse one instance."""
    _tmp_path, _appdata_dir, selected_root = _isolated_config_manager_env
    original_get_docs = ConfigManager._get_documents_directory
    probe_calls = 0

    def counting_get_docs(self):
        nonlocal probe_calls
        probe_calls += 1
        return original_get_docs(self)

    monkeypatch.setattr(ConfigManager, "_get_documents_directory", counting_get_docs)

    first = get_plugins_directory()
    second = get_plugins_directory()
    third = plugin_settings.get_plugin_state_root()

    expected = (selected_root / "plugins").resolve()
    assert Path(first).resolve() == expected
    assert Path(second).resolve() == expected
    assert third == expected
    # One probe means one construction, hence at most one app-data announcement
    # (the per-path dedup itself is covered by the direct test below).
    assert probe_calls == 1


def test_get_plugins_directory_follows_storage_env_without_replacing_singleton(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A different NEKO_STORAGE_SELECTED_ROOT is honored without swapping the global singleton."""
    tmp_path, _appdata_dir, selected_root = _isolated_config_manager_env

    first = Path(get_plugins_directory()).resolve()
    assert first == (selected_root / "plugins").resolve()
    singleton = get_config_manager(migrate=False)

    second_root = tmp_path / "selected_b" / "N.E.K.O"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(second_root))

    second = Path(get_plugins_directory()).resolve()
    assert second == (second_root / "plugins").resolve()
    # Modules hold the singleton in module-level variables; it must never be swapped implicitly.
    assert get_config_manager(migrate=False) is singleton
    assert config_manager_module._config_manager is singleton


@pytest.mark.parametrize("split_anchor", [False, True])
def test_get_config_manager_survives_host_storage_env_refresh(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
    split_anchor: bool,
) -> None:
    """Re-exporting the current storage layout (as the plugin host does) keeps the same instance."""
    from utils.storage_layout import build_storage_layout, export_storage_layout_to_env

    tmp_path, _appdata_dir, _selected_root = _isolated_config_manager_env
    # Start from a non-canonical spelling so the re-export changes the raw env string.
    # Build it as a raw string: pathlib would collapse a "." component before str().
    raw_selected_root = str(tmp_path / "selected_a") + os.sep + "." + os.sep + "N.E.K.O"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", raw_selected_root)

    original_get_docs = ConfigManager._get_documents_directory
    probe_calls = 0

    def counting_get_docs(self):
        nonlocal probe_calls
        probe_calls += 1
        return original_get_docs(self)

    monkeypatch.setattr(ConfigManager, "_get_documents_directory", counting_get_docs)

    first = get_config_manager(migrate=False)
    first_plugins = Path(get_plugins_directory())

    refreshed_env: dict[str, str] = {}
    export_storage_layout_to_env(
        build_storage_layout(
            selected_root=first.app_docs_dir,
            anchor_root=first.anchor_root,
            policy_anchor_root=tmp_path / "policy" if split_anchor else first.anchor_root,
            source="active_runtime",
        ),
        environ=refreshed_env,
    )
    assert refreshed_env["NEKO_STORAGE_SELECTED_ROOT"] != raw_selected_root
    for key, value in refreshed_env.items():
        monkeypatch.setenv(key, value)

    assert get_config_manager(migrate=False) is first
    assert Path(get_plugins_directory()) == first_plugins
    assert config_manager_module._config_manager is first
    # No throwaway ConfigManager was built after the re-export: still a single probe.
    assert probe_calls == 1


class _RecordingLock:
    """Re-entrant lock wrapper that tracks how deeply the lock is entered."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.depth = 0

    def __enter__(self):
        self._lock.__enter__()
        self.depth += 1
        return self

    def __exit__(self, *exc_info):
        self.depth -= 1
        return self._lock.__exit__(*exc_info)


def test_get_plugins_directory_acquires_singleton_under_lock(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The app-name check and singleton acquisition happen in one lock section.

    Otherwise another thread could install a singleton for a different app between
    the check and get_config_manager(), and the default app would get its plugins dir.
    """
    recording_lock = _RecordingLock()
    monkeypatch.setattr(config_manager_module, "_config_manager_lock", recording_lock)

    original_get_config_manager = config_manager_module.get_config_manager
    lock_held: list[bool] = []

    def spying_get_config_manager(*args, **kwargs):
        lock_held.append(recording_lock.depth > 0)
        return original_get_config_manager(*args, **kwargs)

    monkeypatch.setattr(config_manager_module, "get_config_manager", spying_get_config_manager)

    get_plugins_directory()
    get_plugins_directory()

    assert lock_held == [True, True]


def test_get_config_manager_preserves_monkeypatched_singleton(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Externally patched _config_manager is never overwritten by env-key checks."""
    tmp_path, _appdata_dir, _selected_root = _isolated_config_manager_env

    class FakeManager:
        app_name = "N.E.K.O"
        plugins_dir = tmp_path / "fake_plugins"

        def ensure_plugins_directory(self) -> bool:
            self.plugins_dir.mkdir(parents=True, exist_ok=True)
            return True

    fake = FakeManager()
    monkeypatch.setattr(config_manager_module, "_config_manager", fake)
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path / "other" / "N.E.K.O"))

    assert get_config_manager(migrate=False) is fake
    assert get_plugins_directory() == fake.plugins_dir


def test_get_plugins_directory_does_not_reuse_singleton_of_other_app(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A singleton owned by another app name must not serve the default app's plugins dir."""
    tmp_path, _appdata_dir, _selected_root = _isolated_config_manager_env

    class OtherAppManager:
        app_name = "OtherApp"
        plugins_dir = tmp_path / "other_app_plugins"

        def ensure_plugins_directory(self) -> bool:
            self.plugins_dir.mkdir(parents=True, exist_ok=True)
            return True

    other = OtherAppManager()
    monkeypatch.setattr(config_manager_module, "_config_manager", other)

    default_dir = Path(get_plugins_directory()).resolve()
    explicit_dir = Path(get_plugins_directory(config_manager_module.APP_NAME)).resolve()

    assert default_dir != other.plugins_dir.resolve()
    assert explicit_dir == default_dir
    assert Path(get_plugins_directory("OtherApp")) == other.plugins_dir
    # The externally installed singleton is left untouched.
    assert config_manager_module._config_manager is other


def test_get_plugins_directory_falls_back_to_ensure_when_probe_raises(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An OSError from the is_dir() fast path (e.g. EACCES) goes to ensure_plugins_directory()."""
    tmp_path, _appdata_dir, _selected_root = _isolated_config_manager_env
    blocked_dir = tmp_path / "blocked_plugins"
    ensure_calls: list[bool] = []

    class FakeManager:
        app_name = config_manager_module.APP_NAME
        plugins_dir = blocked_dir

        def ensure_plugins_directory(self) -> bool:
            ensure_calls.append(True)
            return False

    monkeypatch.setattr(config_manager_module, "_config_manager", FakeManager())

    original_is_dir = Path.is_dir

    def raising_is_dir(self):
        if self == blocked_dir:
            raise PermissionError(13, "Permission denied", str(self))
        return original_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", raising_is_dir)

    assert get_plugins_directory() == blocked_dir
    assert ensure_calls == [True]


def test_get_plugins_directory_treats_root_normalization_failure_as_miss(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If comparing the selected root raises, fall back to a throwaway manager instead of failing."""
    tmp_path, _appdata_dir, _selected_root = _isolated_config_manager_env
    singleton = get_config_manager(migrate=False)
    singleton_plugins = Path(singleton.plugins_dir)

    import utils.storage_policy as storage_policy

    def raising_paths_equal(left, right):
        raise RuntimeError("Symlink loop from 'loop'")

    monkeypatch.setattr(storage_policy, "paths_equal", raising_paths_equal)
    fallback_plugins = tmp_path / "fallback_plugins"

    class FallbackManager:
        def __init__(self, app_name=None) -> None:
            self.app_name = app_name
            self.plugins_dir = fallback_plugins

        def ensure_plugins_directory(self) -> bool:
            fallback_plugins.mkdir(parents=True, exist_ok=True)
            return True

    monkeypatch.setattr(config_manager_module, "ConfigManager", FallbackManager)

    assert get_plugins_directory() == fallback_plugins
    assert get_plugins_directory() == fallback_plugins
    # The singleton is left untouched.
    assert config_manager_module._config_manager is singleton
    assert Path(singleton.plugins_dir) == singleton_plugins


def test_get_plugins_directory_treats_anchor_env_change_as_miss(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A different anchor root bypasses the singleton instead of returning its stale plugins dir."""
    tmp_path, _appdata_dir, _selected_root = _isolated_config_manager_env
    singleton = get_config_manager(migrate=False)
    singleton_plugins = Path(get_plugins_directory())

    fallback_plugins = tmp_path / "anchor_b_plugins"

    class FallbackManager:
        def __init__(self, app_name=None) -> None:
            self.app_name = app_name
            self.plugins_dir = fallback_plugins

        def ensure_plugins_directory(self) -> bool:
            fallback_plugins.mkdir(parents=True, exist_ok=True)
            return True

    monkeypatch.setattr(config_manager_module, "ConfigManager", FallbackManager)

    # Same anchor (re-exported in canonical form): still the singleton.
    monkeypatch.setenv("NEKO_STORAGE_ANCHOR_ROOT", str(singleton.anchor_root))
    assert Path(get_plugins_directory()) == singleton_plugins

    monkeypatch.setenv("NEKO_STORAGE_ANCHOR_ROOT", str(tmp_path / "anchor_b" / "N.E.K.O"))
    assert get_plugins_directory() == fallback_plugins
    assert config_manager_module._config_manager is singleton


def test_get_plugins_directory_resolves_fresh_when_selected_root_unpinned(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without NEKO_STORAGE_SELECTED_ROOT the root follows the storage policy, so every
    call resolves a fresh manager (as on main) and no singleton is created or reused."""
    monkeypatch.delenv("NEKO_STORAGE_SELECTED_ROOT", raising=False)
    original_get_docs = ConfigManager._get_documents_directory
    probe_calls = 0

    def counting_get_docs(self):
        nonlocal probe_calls
        probe_calls += 1
        return original_get_docs(self)

    monkeypatch.setattr(ConfigManager, "_get_documents_directory", counting_get_docs)

    get_plugins_directory()
    assert config_manager_module._config_manager is None
    get_plugins_directory()
    assert probe_calls == 2

    # An existing singleton is not reused either.
    singleton = get_config_manager(migrate=False)
    calls_before = probe_calls
    get_plugins_directory()
    assert probe_calls == calls_before + 1
    assert config_manager_module._config_manager is singleton


def test_get_plugins_directory_does_not_reuse_recovery_mode_singleton(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A singleton built while the committed root was unavailable is always re-resolved."""
    singleton = get_config_manager(migrate=False)
    singleton_plugins = Path(get_plugins_directory())
    assert Path(get_plugins_directory()) == singleton_plugins

    original_get_docs = ConfigManager._get_documents_directory
    probe_calls = 0

    def counting_get_docs(self):
        nonlocal probe_calls
        probe_calls += 1
        return original_get_docs(self)

    monkeypatch.setattr(ConfigManager, "_get_documents_directory", counting_get_docs)
    monkeypatch.setattr(singleton, "recovery_committed_root_unavailable", True)

    get_plugins_directory()
    assert probe_calls == 1
    assert config_manager_module._config_manager is singleton


def test_get_plugins_directory_does_not_reuse_unavailable_root(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reuse follows is_runtime_root_available (readable/searchable), not mere existence."""
    import utils.storage_policy as storage_policy

    singleton = get_config_manager(migrate=False)
    get_plugins_directory()

    original_get_docs = ConfigManager._get_documents_directory
    probe_calls = 0

    def counting_get_docs(self):
        nonlocal probe_calls
        probe_calls += 1
        return original_get_docs(self)

    monkeypatch.setattr(ConfigManager, "_get_documents_directory", counting_get_docs)
    # Simulate a root that still exists but lost read/search permission.
    monkeypatch.setattr(storage_policy, "is_runtime_root_available", lambda value: False)

    get_plugins_directory()
    assert probe_calls == 1
    assert config_manager_module._config_manager is singleton


def test_get_plugins_directory_re_resolves_when_cached_root_vanishes(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A vanished cached runtime root (e.g. unmounted drive) is re-resolved, not recreated."""
    import shutil

    tmp_path, _appdata_dir, selected_root = _isolated_config_manager_env
    singleton = get_config_manager(migrate=False)
    assert Path(get_plugins_directory()) == Path(singleton.plugins_dir)

    shutil.rmtree(selected_root)
    fallback_plugins = tmp_path / "recovered_plugins"

    class FallbackManager:
        def __init__(self, app_name=None) -> None:
            self.app_name = app_name
            self.plugins_dir = fallback_plugins

        def ensure_plugins_directory(self) -> bool:
            fallback_plugins.mkdir(parents=True, exist_ok=True)
            return True

    monkeypatch.setattr(config_manager_module, "ConfigManager", FallbackManager)

    assert get_plugins_directory() == fallback_plugins
    # The stale tree is not recreated through the cached manager.
    assert not selected_root.exists()
    assert config_manager_module._config_manager is singleton


def test_get_plugins_directory_vanished_root_with_env_still_selecting_it(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real ConfigManager: if the env still selects the vanished root, a fresh resolution
    returns that root again (pre-existing behavior) and the singleton is not reused or replaced."""
    import shutil

    _tmp_path, _appdata_dir, selected_root = _isolated_config_manager_env
    original_get_docs = ConfigManager._get_documents_directory
    probe_calls = 0

    def counting_get_docs(self):
        nonlocal probe_calls
        probe_calls += 1
        return original_get_docs(self)

    monkeypatch.setattr(ConfigManager, "_get_documents_directory", counting_get_docs)

    singleton = get_config_manager(migrate=False)
    expected = (selected_root / "plugins").resolve()
    assert Path(get_plugins_directory()).resolve() == expected
    assert probe_calls == 1

    shutil.rmtree(selected_root)

    assert Path(get_plugins_directory()).resolve() == expected
    # A fresh manager resolved the root (no singleton reuse) ...
    assert probe_calls == 2
    # ... and, as before this PR, the env-selected root is recreated by the ensure path.
    assert expected.is_dir()
    assert config_manager_module._config_manager is singleton


def test_app_data_directory_log_is_deduplicated_per_path(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The app-data announcement is emitted once per path, across instances and created/existing.

    Drives ``_log_app_data_directory_once`` directly with a recorder: tests/conftest.py
    stubs the root resolution session-wide, so the real probe always lands on one shared
    per-worker root and stderr from ConfigManager() is not a reliable signal here.
    """
    tmp_path, _appdata_dir, _selected_root = _isolated_config_manager_env
    logged: list[str] = []
    monkeypatch.setattr(ConfigManager, "_log", lambda self, msg: logged.append(msg))

    first = ConfigManager()
    second = ConfigManager()
    first._verbose = True
    second._verbose = True
    logged.clear()

    announced_dir = tmp_path / "announced_root"
    first._log_app_data_directory_once(announced_dir, created=True)
    second._log_app_data_directory_once(announced_dir, created=False)
    first._log_app_data_directory_once(announced_dir, created=False)
    assert len(logged) == 1
    assert "Using app data directory (created):" in logged[0]

    other_dir = tmp_path / "other_root"
    second._log_app_data_directory_once(other_dir, created=False)
    assert len(logged) == 2

    reset_config_manager_cache()
    first._log_app_data_directory_once(announced_dir, created=False)
    assert len(logged) == 3
    assert "Using app data directory:" in logged[2]


@pytest.mark.skipif(not hasattr(os, "fork"), reason="fork semantics are POSIX-only")
def test_forked_child_gets_fresh_config_manager_lock(_isolated_config_manager_env) -> None:
    """A child forked while another thread holds the singleton lock can still take it."""
    import threading

    held = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with config_manager_module._config_manager_lock:
            held.set()
            release.wait(timeout=30)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    assert held.wait(timeout=10)

    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if pid == 0:  # pragma: no cover - runs in the forked child
        try:
            os.close(read_fd)
            acquired = config_manager_module._config_manager_lock.acquire(timeout=5)
            os.write(write_fd, b"1" if acquired else b"0")
        finally:
            os._exit(0)

    os.close(write_fd)
    try:
        child_acquired = os.read(read_fd, 1)
    finally:
        os.close(read_fd)
        os.waitpid(pid, 0)
        release.set()
        thread.join(timeout=10)

    assert child_acquired == b"1"


def test_get_plugins_directory_probes_outside_singleton_lock(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Storage env and root-availability filesystem probes run outside _config_manager_lock."""
    import utils.storage_policy as storage_policy

    recording_lock = _RecordingLock()
    monkeypatch.setattr(config_manager_module, "_config_manager_lock", recording_lock)

    paths_equal_locked: list[bool] = []
    usable_locked: list[bool] = []
    get_cm_locked: list[bool] = []

    original_paths_equal = storage_policy.paths_equal
    original_usable = storage_policy.is_runtime_root_available
    original_get_cm = config_manager_module.get_config_manager

    def spy_paths_equal(left, right):
        paths_equal_locked.append(recording_lock.depth > 0)
        return original_paths_equal(left, right)

    def spy_usable(value):
        usable_locked.append(recording_lock.depth > 0)
        return original_usable(value)

    def spy_get_cm(*args, **kwargs):
        get_cm_locked.append(recording_lock.depth > 0)
        return original_get_cm(*args, **kwargs)

    monkeypatch.setattr(storage_policy, "paths_equal", spy_paths_equal)
    monkeypatch.setattr(storage_policy, "is_runtime_root_available", spy_usable)
    monkeypatch.setattr(config_manager_module, "get_config_manager", spy_get_cm)

    # First call initializes the singleton; second call runs the env + usability probes.
    get_plugins_directory()
    get_plugins_directory()

    assert paths_equal_locked and all(held is False for held in paths_equal_locked)
    assert usable_locked and all(held is False for held in usable_locked)
    assert get_cm_locked == [True, True]


def test_get_plugins_directory_slow_probe_does_not_block_get_config_manager(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slow filesystem probe in get_plugins_directory() must not stall get_config_manager()."""
    import utils.storage_policy as storage_policy

    singleton = get_config_manager(migrate=False)
    probe_entered = threading.Event()
    release_probe = threading.Event()
    original_usable = storage_policy.is_runtime_root_available

    def blocking_usable(value):
        probe_entered.set()
        assert release_probe.wait(timeout=10)
        return original_usable(value)

    monkeypatch.setattr(storage_policy, "is_runtime_root_available", blocking_usable)

    t1_result: list[Path] = []
    t1_error: list[Exception] = []

    def run_plugins_dir() -> None:
        try:
            t1_result.append(Path(get_plugins_directory()))
        except Exception as exc:  # pragma: no cover - surfaced by assertion
            t1_error.append(exc)

    thread1 = threading.Thread(target=run_plugins_dir, daemon=True)
    thread1.start()
    try:
        assert probe_entered.wait(timeout=10)

        t2_result: list[object] = []

        def run_get_cm() -> None:
            t2_result.append(get_config_manager(migrate=False))

        thread2 = threading.Thread(target=run_get_cm, daemon=True)
        thread2.start()
        thread2.join(timeout=5)
        assert not thread2.is_alive(), "get_config_manager() stalled behind slow root probe"
        assert t2_result == [singleton]
    finally:
        release_probe.set()
        thread1.join(timeout=10)

    assert not t1_error
    assert t1_result == [Path(singleton.plugins_dir)]


def test_get_plugins_directory_rechecks_singleton_identity_after_probe(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If _config_manager changes during lock-free probing, the new singleton state governs."""
    import utils.storage_policy as storage_policy

    tmp_path, _appdata_dir, selected_root = _isolated_config_manager_env

    class StaleManager:
        app_name = config_manager_module.APP_NAME
        app_docs_dir = selected_root
        anchor_root = tmp_path / "anchor" / "N.E.K.O"
        plugins_dir = tmp_path / "stale_a_plugins"
        recovery_committed_root_unavailable = False

        def ensure_plugins_directory(self) -> bool:
            self.plugins_dir.mkdir(parents=True, exist_ok=True)
            return True

    class OtherAppManager:
        app_name = "OtherApp"
        app_docs_dir = selected_root
        anchor_root = tmp_path / "anchor" / "N.E.K.O"
        plugins_dir = tmp_path / "other_app_plugins"
        recovery_committed_root_unavailable = False

        def ensure_plugins_directory(self) -> bool:
            self.plugins_dir.mkdir(parents=True, exist_ok=True)
            return True

    stale = StaleManager()
    other = OtherAppManager()
    monkeypatch.setattr(config_manager_module, "_config_manager", stale)

    probe_entered = threading.Event()
    release_probe = threading.Event()

    def paused_usable(_value):
        probe_entered.set()
        assert release_probe.wait(timeout=10)
        return True

    monkeypatch.setattr(storage_policy, "is_runtime_root_available", paused_usable)

    result_box: list[Path] = []
    error_box: list[Exception] = []

    def worker() -> None:
        try:
            result_box.append(Path(get_plugins_directory()))
        except Exception as exc:  # pragma: no cover - surfaced by assertion
            error_box.append(exc)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        assert probe_entered.wait(timeout=10)
        with config_manager_module._config_manager_lock:
            config_manager_module._config_manager = other
    finally:
        release_probe.set()
        thread.join(timeout=10)

    assert not error_box
    assert result_box
    resolved = result_box[0].resolve()
    assert resolved != stale.plugins_dir.resolve()
    assert resolved != other.plugins_dir.resolve()
    assert resolved == (selected_root / "plugins").resolve()


def test_get_config_manager_serializes_concurrent_migrations_without_blocking_non_migrating_getters(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent migrate=True callers serialize migration without blocking migrate=False."""
    migration_entered = threading.Event()
    release_migration = threading.Event()
    migration_finished = threading.Event()
    t2_contending = threading.Event()
    t2_done = threading.Event()
    calls = 0

    class ContendingMigrationLock:
        """RLock wrapper signaling once a second thread attempts to acquire the migration lock."""

        def __init__(self) -> None:
            self._lock = threading.RLock()
            self._entries = 0
            self._count_lock = threading.Lock()

        def __enter__(self):
            with self._count_lock:
                self._entries += 1
                entry_no = self._entries
            if entry_no >= 2:
                t2_contending.set()
            self._lock.__enter__()
            return self

        def __exit__(self, *exc_info):
            return self._lock.__exit__(*exc_info)

    monkeypatch.setattr(
        config_manager_module,
        "_config_manager_migration_lock",
        ContendingMigrationLock(),
    )

    def slow_migrate(self) -> None:
        nonlocal calls
        calls += 1
        migration_entered.set()
        assert release_migration.wait(timeout=10)

    def finish_migrate(self) -> None:
        migration_finished.set()

    monkeypatch.setattr(ConfigManager, "migrate_config_files", slow_migrate)
    for name in (
        "migrate_default_card_faces",
        "migrate_memory_files",
        "migrate_openclaw_url_port",
        "migrate_renamed_tiers",
        "migrate_retired_model_ids",
    ):
        monkeypatch.setattr(ConfigManager, name, lambda self: None)
    monkeypatch.setattr(ConfigManager, "migrate_legacy_documents_memory", finish_migrate)

    t1_out: list[object] = []
    t2_out: list[object] = []
    t2_observed_finished: list[bool] = []
    errors: list[Exception] = []

    def run_t1() -> None:
        try:
            t1_out.append(get_config_manager(migrate=True))
        except Exception as exc:  # pragma: no cover - surfaced by assertion
            errors.append(exc)

    def run_t2() -> None:
        try:
            res = get_config_manager(migrate=True)
            t2_observed_finished.append(migration_finished.is_set())
            t2_out.append(res)
        except Exception as exc:  # pragma: no cover - surfaced by assertion
            errors.append(exc)
        finally:
            t2_done.set()

    thread1 = threading.Thread(target=run_t1, daemon=True)
    thread2 = threading.Thread(target=run_t2, daemon=True)
    t2_started = False
    thread1.start()
    try:
        assert migration_entered.wait(timeout=10)
        thread2.start()
        t2_started = True

        # Non-migrating callers must not wait behind the migration lock.
        fast_cm: list[object] = []
        fast_plugins: list[Path] = []

        def run_fast() -> None:
            fast_cm.append(get_config_manager(migrate=False))
            fast_plugins.append(Path(get_plugins_directory()))

        fast_thread = threading.Thread(target=run_fast, daemon=True)
        fast_thread.start()
        fast_thread.join(timeout=5)
        assert not fast_thread.is_alive(), "migrate=False / get_plugins_directory() blocked on migration"
        assert len(fast_cm) == 1
        assert len(fast_plugins) == 1

        # Confirm thread2 actually entered contention on the migration lock and stayed blocked.
        assert t2_contending.wait(timeout=10)
        assert not t2_done.is_set()
    finally:
        release_migration.set()
        thread1.join(timeout=10)
        if t2_started:
            thread2.join(timeout=10)

    assert not errors
    assert calls == 1
    assert t1_out and t2_out and t1_out[0] is t2_out[0]
    assert t2_observed_finished == [True]
    assert config_manager_module._config_manager_migrated is True


def test_get_config_manager_reset_before_migration_returns_migrated_new_instance(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reset between singleton creation and migration must migrate and return the new singleton."""
    migrated_instances: list[object] = []

    def record_migrate(self) -> None:
        migrated_instances.append(self)

    monkeypatch.setattr(ConfigManager, "migrate_config_files", record_migrate)
    for name in (
        "migrate_default_card_faces",
        "migrate_memory_files",
        "migrate_openclaw_url_port",
        "migrate_renamed_tiers",
        "migrate_retired_model_ids",
        "migrate_legacy_documents_memory",
    ):
        monkeypatch.setattr(ConfigManager, name, lambda self: None)

    original_ensure = config_manager_module._ensure_config_manager_migrated
    seen_initial: list[object] = []

    def reset_once_before_migrating(app_name=None, *, create_if_missing: bool = False):
        if not seen_initial:
            seen_initial.append(config_manager_module._config_manager)
            reset_config_manager_cache()
        return original_ensure(app_name, create_if_missing=create_if_missing)

    monkeypatch.setattr(
        config_manager_module,
        "_ensure_config_manager_migrated",
        reset_once_before_migrating,
    )

    result = get_config_manager(migrate=True)

    assert len(seen_initial) == 1
    assert result is not None
    assert result is not seen_initial[0]
    assert result is config_manager_module._config_manager
    assert migrated_instances == [result]
    assert config_manager_module._config_manager_migrated is True


def test_get_config_manager_reset_during_migration_does_not_crash_or_poison_new_singleton(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resetting during migration must not crash the in-flight run or mark a newer singleton migrated."""
    migration_entered = threading.Event()
    release_migration = threading.Event()
    calls_by_instance: list[tuple[str, object]] = []

    def step_config(self) -> None:
        calls_by_instance.append(("config", self))
        if len([step for step, _ in calls_by_instance if step == "config"]) == 1:
            migration_entered.set()
            assert release_migration.wait(timeout=10)

    def step_legacy(self) -> None:
        calls_by_instance.append(("legacy", self))

    monkeypatch.setattr(ConfigManager, "migrate_config_files", step_config)
    monkeypatch.setattr(ConfigManager, "migrate_legacy_documents_memory", step_legacy)
    for name in (
        "migrate_default_card_faces",
        "migrate_memory_files",
        "migrate_openclaw_url_port",
        "migrate_renamed_tiers",
        "migrate_retired_model_ids",
    ):
        monkeypatch.setattr(ConfigManager, name, lambda self: None)

    t1_result: list[object] = []
    t1_error: list[Exception] = []

    def run_t1() -> None:
        try:
            t1_result.append(get_config_manager(migrate=True))
        except Exception as exc:  # pragma: no cover - surfaced by assertion
            t1_error.append(exc)

    thread1 = threading.Thread(target=run_t1, daemon=True)
    thread1.start()
    singleton_b = None
    try:
        assert migration_entered.wait(timeout=10)
        singleton_a = config_manager_module._config_manager
        assert singleton_a is not None

        # Reset and create a new singleton while thread1 is still migrating singleton_a.
        reset_config_manager_cache()
        assert config_manager_module._config_manager is None
        singleton_b = get_config_manager(migrate=False)
        assert singleton_b is not singleton_a
        assert config_manager_module._config_manager_migrated is False
    finally:
        release_migration.set()
        thread1.join(timeout=10)

    assert not t1_error
    assert t1_result == [singleton_a]
    assert ("legacy", singleton_a) in calls_by_instance
    # Finishing singleton_a's migration must NOT flip _config_manager_migrated for singleton_b.
    assert config_manager_module._config_manager is singleton_b
    assert config_manager_module._config_manager_migrated is False

    migrated_b = get_config_manager(migrate=True)
    assert migrated_b is singleton_b
    assert ("config", singleton_b) in calls_by_instance
    assert ("legacy", singleton_b) in calls_by_instance
    assert config_manager_module._config_manager_migrated is True


def test_get_config_manager_migration_reentry_on_same_thread_does_not_recurse(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Re-entering get_config_manager(migrate=True) during migration returns the in-progress instance."""
    calls = 0
    reentered_instances: list[object] = []

    def reentrant_migrate(self) -> None:
        nonlocal calls
        calls += 1
        reentered_instances.append(get_config_manager(migrate=True))

    monkeypatch.setattr(ConfigManager, "migrate_config_files", reentrant_migrate)
    for name in (
        "migrate_default_card_faces",
        "migrate_memory_files",
        "migrate_openclaw_url_port",
        "migrate_renamed_tiers",
        "migrate_retired_model_ids",
        "migrate_legacy_documents_memory",
    ):
        monkeypatch.setattr(ConfigManager, name, lambda self: None)

    result = get_config_manager(migrate=True)

    assert calls == 1
    assert reentered_instances == [result]
    assert config_manager_module._config_manager_migrated is True


@pytest.mark.skipif(not hasattr(os, "fork"), reason="fork semantics are POSIX-only")
def test_forked_child_gets_fresh_config_manager_migration_lock(_isolated_config_manager_env) -> None:
    """A child forked while another thread holds the migration lock can still take it."""
    held = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with config_manager_module._config_manager_migration_lock:
            held.set()
            release.wait(timeout=30)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    assert held.wait(timeout=10)

    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if pid == 0:  # pragma: no cover - runs in the forked child
        try:
            os.close(read_fd)
            acquired = config_manager_module._config_manager_migration_lock.acquire(timeout=5)
            os.write(write_fd, b"1" if acquired else b"0")
        finally:
            os._exit(0)

    os.close(write_fd)
    try:
        child_acquired = os.read(read_fd, 1)
    finally:
        os.close(read_fd)
        os.waitpid(pid, 0)
        release.set()
        thread.join(timeout=10)

    assert child_acquired == b"1"


def test_get_config_manager_recovery_mode_skips_migration_lock(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recovery-mode singletons return under _config_manager_lock without queueing on migration."""
    singleton = get_config_manager(migrate=False)
    monkeypatch.setattr(singleton, "recovery_committed_root_unavailable", True)

    migration_entered = threading.Event()
    release_migration = threading.Event()

    def hold_migration_lock() -> None:
        with config_manager_module._config_manager_migration_lock:
            migration_entered.set()
            release_migration.wait(timeout=10)

    holder = threading.Thread(target=hold_migration_lock, daemon=True)
    holder.start()
    try:
        assert migration_entered.wait(timeout=10)
        done = threading.Event()
        result: list[object] = []
        errors: list[Exception] = []

        def read_recovery_singleton() -> None:
            try:
                result.append(get_config_manager(migrate=True))
            except Exception as exc:  # pragma: no cover - surfaced by assertion
                errors.append(exc)
            finally:
                done.set()

        reader = threading.Thread(target=read_recovery_singleton, daemon=True)
        reader.start()
        try:
            assert done.wait(timeout=5), (
                "recovery-mode get_config_manager blocked on _config_manager_migration_lock"
            )
            reader.join(timeout=5)
        finally:
            release_migration.set()

        assert not errors
        assert result == [singleton]
        assert config_manager_module._config_manager_migrated is False
    finally:
        release_migration.set()
        holder.join(timeout=10)
