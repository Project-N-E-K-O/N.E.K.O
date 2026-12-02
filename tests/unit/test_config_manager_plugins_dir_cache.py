"""Regression tests for ConfigManager singleton reuse and log deduplication."""

from __future__ import annotations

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


def test_get_plugins_directory_reuses_singleton_and_logs_once(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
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
    assert probe_calls == 1

    captured = capsys.readouterr()
    assert captured.err.count("Using app data directory:") == 1


def test_get_plugins_directory_refreshes_on_storage_env_change(
    _isolated_config_manager_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changing NEKO_STORAGE_SELECTED_ROOT refreshes the owned singleton."""
    tmp_path, _appdata_dir, selected_root = _isolated_config_manager_env

    first = Path(get_plugins_directory()).resolve()
    assert first == (selected_root / "plugins").resolve()

    second_root = tmp_path / "selected_b" / "N.E.K.O"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(second_root))

    second = Path(get_plugins_directory()).resolve()
    assert second == (second_root / "plugins").resolve()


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


def test_direct_config_manager_instances_deduplicate_app_data_log(
    _isolated_config_manager_env,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Constructing multiple ConfigManager instances logs a given app data dir once."""
    ConfigManager()
    ConfigManager()

    captured = capsys.readouterr()
    assert captured.err.count("Using app data directory:") == 1

    reset_config_manager_cache()
    ConfigManager()

    captured_after_reset = capsys.readouterr()
    assert captured_after_reset.err.count("Using app data directory:") == 1
