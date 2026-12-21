from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from plugin.core.communication import PluginCommunicationResourceManager
from plugin.core.state import state
from plugin.server.routes import plugin_ui


pytestmark = pytest.mark.plugin_unit


class _RecordingLogger:
    def __init__(self) -> None:
        self.infos: list[str] = []
        self.warnings: list[str] = []
        self.exceptions: list[str] = []

    def info(self, msg: str, *args) -> None:
        self.infos.append(msg.format(*args) if args else msg)

    def warning(self, msg: str, *args) -> None:
        self.warnings.append(msg.format(*args) if args else msg)

    def exception(self, msg: str, *args) -> None:
        self.exceptions.append(msg.format(*args) if args else msg)


def _make_comm_manager(plugin_id: str) -> tuple[PluginCommunicationResourceManager, _RecordingLogger]:
    rec_logger = _RecordingLogger()
    mgr = PluginCommunicationResourceManager(
        plugin_id=plugin_id,
        transport=SimpleNamespace(),  # type: ignore[arg-type]
        logger=rec_logger,
    )
    return mgr, rec_logger


def test_static_ui_register_accepts_contained_dir_and_rejects_traversal(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    static_dir = plugin_dir / "static"
    static_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    (static_dir / "index.html").write_text("<html>ok</html>", encoding="utf-8")

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    (outside_dir / "index.html").write_text("<html>secret</html>", encoding="utf-8")

    plugins_backup = dict(state.plugins)
    hosts_backup = dict(state.plugin_hosts)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
            }
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()

        mgr, rec_logger = _make_comm_manager("demo")

        # 1. Path traversal via '..' must be rejected and never stored.
        asyncio.run(
            mgr._handle_static_ui_register(
                {
                    "type": "STATIC_UI_REGISTER",
                    "plugin_id": "demo",
                    "config": {
                        "enabled": True,
                        "directory": str(plugin_dir / ".." / "outside"),
                    },
                }
            )
        )
        assert "static_ui_config" not in state.plugins["demo"]
        assert any("rejected" in w.lower() for w in rec_logger.warnings)

        # 2. Direct outside absolute path must be rejected.
        rec_logger.warnings.clear()
        asyncio.run(
            mgr._handle_static_ui_register(
                {
                    "type": "STATIC_UI_REGISTER",
                    "plugin_id": "demo",
                    "config": {
                        "enabled": True,
                        "directory": str(outside_dir),
                    },
                }
            )
        )
        assert "static_ui_config" not in state.plugins["demo"]
        assert any("rejected" in w.lower() for w in rec_logger.warnings)

        # 3. Non-existent directory or file path must be rejected.
        asyncio.run(
            mgr._handle_static_ui_register(
                {
                    "type": "STATIC_UI_REGISTER",
                    "plugin_id": "demo",
                    "config": {
                        "enabled": True,
                        "directory": str(config_path),
                    },
                }
            )
        )
        assert "static_ui_config" not in state.plugins["demo"]

        # 4. Valid contained directory is accepted and stored with resolved path.
        asyncio.run(
            mgr._handle_static_ui_register(
                {
                    "type": "STATIC_UI_REGISTER",
                    "plugin_id": "demo",
                    "config": {
                        "enabled": True,
                        "directory": str(static_dir),
                        "index_file": "index.html",
                    },
                }
            )
        )
        stored = state.plugins["demo"].get("static_ui_config")
        assert isinstance(stored, dict)
        assert stored["directory"] == str(static_dir.resolve())

        # 5. Subsequent invalid registration must not overwrite valid config.
        asyncio.run(
            mgr._handle_static_ui_register(
                {
                    "type": "STATIC_UI_REGISTER",
                    "plugin_id": "demo",
                    "config": {
                        "enabled": True,
                        "directory": str(outside_dir),
                    },
                }
            )
        )
        assert state.plugins["demo"]["static_ui_config"]["directory"] == str(static_dir.resolve())

        # 6. Mismatched plugin_id in message is rejected.
        rec_logger.warnings.clear()
        asyncio.run(
            mgr._handle_static_ui_register(
                {
                    "type": "STATIC_UI_REGISTER",
                    "plugin_id": "other_plugin",
                    "config": {
                        "enabled": True,
                        "directory": str(static_dir),
                    },
                }
            )
        )
        assert any("mismatch" in w.lower() for w in rec_logger.warnings)

        # 7. Plugin with missing config_path cannot register static UI.
        with state.acquire_plugins_write_lock():
            state.plugins["no_cfg"] = {"id": "no_cfg"}
        no_cfg_mgr, no_cfg_logger = _make_comm_manager("no_cfg")
        asyncio.run(
            no_cfg_mgr._handle_static_ui_register(
                {
                    "type": "STATIC_UI_REGISTER",
                    "plugin_id": "no_cfg",
                    "config": {"enabled": True, "directory": str(static_dir)},
                }
            )
        )
        assert "static_ui_config" not in state.plugins["no_cfg"]
        assert any("rejected" in w.lower() for w in no_cfg_logger.warnings)
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()
            state.plugin_hosts.update(hosts_backup)


def test_static_ui_register_rejects_symlink_escape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    plugin_dir.mkdir()
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    (outside_dir / "index.html").write_text("<html>secret</html>", encoding="utf-8")

    plugins_backup = dict(state.plugins)
    hosts_backup = dict(state.plugin_hosts)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
            }
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()

        mgr, rec_logger = _make_comm_manager("demo")

        # Deterministic symlink-escape simulation (works even when OS restricts symlinks).
        fake_link = plugin_dir / "static_link"
        fake_link.mkdir()
        real_resolve = Path.resolve

        def _sim_resolve(self: Path, strict: bool = False) -> Path:
            if self == fake_link:
                return real_resolve(outside_dir, strict=strict)
            return real_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", _sim_resolve)
        asyncio.run(
            mgr._handle_static_ui_register(
                {
                    "type": "STATIC_UI_REGISTER",
                    "plugin_id": "demo",
                    "config": {"enabled": True, "directory": str(fake_link)},
                }
            )
        )
        assert "static_ui_config" not in state.plugins["demo"]
        assert any("rejected" in w.lower() for w in rec_logger.warnings)
        monkeypatch.undo()

        # Real OS symlink check when supported.
        real_link = plugin_dir / "real_symlink"
        try:
            real_link.symlink_to(outside_dir, target_is_directory=True)
        except (OSError, NotImplementedError):
            return

        rec_logger.warnings.clear()
        asyncio.run(
            mgr._handle_static_ui_register(
                {
                    "type": "STATIC_UI_REGISTER",
                    "plugin_id": "demo",
                    "config": {"enabled": True, "directory": str(real_link)},
                }
            )
        )
        assert "static_ui_config" not in state.plugins["demo"]
        assert any("rejected" in w.lower() for w in rec_logger.warnings)
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()
            state.plugin_hosts.update(hosts_backup)


def test_plugin_ui_index_blocks_symlink_escape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    static_dir = plugin_dir / "static"
    static_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")

    secret_file = tmp_path / "secret.html"
    secret_file.write_text("<html>TOP_SECRET</html>", encoding="utf-8")

    app = FastAPI()
    app.include_router(plugin_ui.router)

    plugins_backup = dict(state.plugins)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "static_ui_config": {
                    "enabled": True,
                    "directory": str(static_dir),
                    "index_file": "index.html",
                },
            }

        # Deterministic symlink-escape simulation for index.html.
        index_path = static_dir / "index.html"
        index_path.write_text("<html>placeholder</html>", encoding="utf-8")
        resolved_static = static_dir.resolve(strict=True)
        target_index = resolved_static / "index.html"
        real_resolve = Path.resolve

        def _sim_index_escape(self: Path, strict: bool = False) -> Path:
            if self == target_index:
                return real_resolve(secret_file, strict=strict)
            return real_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", _sim_index_escape)
        with TestClient(app) as client:
            response = client.get("/plugin/demo/ui/")
        assert response.status_code == 403
        assert "TOP_SECRET" not in response.text
        monkeypatch.undo()

        # Valid index.html is served normally.
        with TestClient(app) as client:
            ok_response = client.get("/plugin/demo/ui/")
        assert ok_response.status_code == 200
        assert "placeholder" in ok_response.text

        # Real OS symlink check when supported.
        index_path.unlink()
        try:
            index_path.symlink_to(secret_file)
        except (OSError, NotImplementedError):
            return

        with TestClient(app) as client:
            sym_response = client.get("/plugin/demo/ui/")
        assert sym_response.status_code == 403
        assert "TOP_SECRET" not in sym_response.text
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)


def test_i18n_bundle_cache_is_lru_bounded(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    i18n_dir = plugin_dir / "i18n"
    i18n_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")

    total_bundles = plugin_ui._I18N_BUNDLE_CACHE_MAXSIZE + 8
    locales = [f"loc{i:03d}" for i in range(total_bundles)]
    for loc in locales:
        (i18n_dir / f"{loc}.json").write_text(json.dumps({"k": loc}), encoding="utf-8")

    app = FastAPI()
    app.include_router(plugin_ui.router)

    plugins_backup = dict(state.plugins)
    with plugin_ui._I18N_BUNDLE_CACHE_LOCK:
        cache_backup = list(plugin_ui._I18N_BUNDLE_CACHE.items())
        plugin_ui._I18N_BUNDLE_CACHE.clear()
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
            }

        with TestClient(app) as client:
            # Fill exactly to maxsize.
            for loc in locales[: plugin_ui._I18N_BUNDLE_CACHE_MAXSIZE]:
                resp = client.get(f"/plugin/demo/ui-api/i18n/{loc}.json")
                assert resp.status_code == 200
                assert resp.json() == {"k": loc}

            assert len(plugin_ui._I18N_BUNDLE_CACHE) == plugin_ui._I18N_BUNDLE_CACHE_MAXSIZE

            # Touch loc000 so it becomes MRU; loc001 becomes LRU.
            hit_resp = client.get("/plugin/demo/ui-api/i18n/loc000.json")
            assert hit_resp.status_code == 200

            # Request one more locale: loc001 should be evicted, loc000 retained.
            extra_loc = locales[plugin_ui._I18N_BUNDLE_CACHE_MAXSIZE]
            extra_resp = client.get(f"/plugin/demo/ui-api/i18n/{extra_loc}.json")
            assert extra_resp.status_code == 200

            assert len(plugin_ui._I18N_BUNDLE_CACHE) == plugin_ui._I18N_BUNDLE_CACHE_MAXSIZE
            loc000_path = (i18n_dir / "loc000.json").resolve()
            loc001_path = (i18n_dir / "loc001.json").resolve()
            assert loc000_path in plugin_ui._I18N_BUNDLE_CACHE
            assert loc001_path not in plugin_ui._I18N_BUNDLE_CACHE

            # Load remaining locales and verify cache never exceeds maxsize.
            for loc in locales[plugin_ui._I18N_BUNDLE_CACHE_MAXSIZE + 1 :]:
                resp = client.get(f"/plugin/demo/ui-api/i18n/{loc}.json")
                assert resp.status_code == 200
            assert len(plugin_ui._I18N_BUNDLE_CACHE) == plugin_ui._I18N_BUNDLE_CACHE_MAXSIZE
    finally:
        with plugin_ui._I18N_BUNDLE_CACHE_LOCK:
            plugin_ui._I18N_BUNDLE_CACHE.clear()
            for k, v in cache_backup:
                plugin_ui._I18N_BUNDLE_CACHE[k] = v
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)
