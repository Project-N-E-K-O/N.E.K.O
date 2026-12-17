import json
import logging
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[2]
REACT_CHAT_ROOT = PROJECT_ROOT / "frontend" / "react-neko-chat"


def _read(relative_path: str) -> str:
    return (PROJECT_ROOT / relative_path).read_text(encoding="utf-8")


def test_react_chat_vite_config_is_not_emitted_next_to_its_source() -> None:
    node_config = json.loads(
        (REACT_CHAT_ROOT / "tsconfig.node.json").read_text(encoding="utf-8")
    )
    ignored_names = {
        line.strip()
        for line in (REACT_CHAT_ROOT / ".gitignore")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }

    assert node_config["compilerOptions"]["noEmit"] is True
    assert {"vite.config.js", "vite.config.d.ts"} <= ignored_names


def test_standalone_card_forge_sources_are_retired() -> None:
    retired_source_files = (
        PROJECT_ROOT / "frontend" / "card-forge" / "package.json",
        PROJECT_ROOT / "frontend" / "card-forge" / "src" / "App.jsx",
        PROJECT_ROOT / "local_server" / "card_forge_server" / "server.py",
        PROJECT_ROOT / "scripts" / "card_forge" / "start_card_forge.py",
        PROJECT_ROOT / "main_logic" / "card_cache" / "puller.py",
    )

    assert all(not path.exists() for path in retired_source_files)


def _run_split_server(monkeypatch, root, *, compiled=False):
    """Use the real -m entrypoint with a stand-in for the web app and listener."""
    server = Mock()
    package = SimpleNamespace(
        __path__=[str(PROJECT_ROOT / "app/main_server")],
        _get_app_root=lambda: str(root),
        _get_port_owners=lambda _: [],
        _is_port_available=lambda _: True,
        app=object(),
        cleanup=Mock(),
        get_start_config=dict,
        set_start_config=Mock(),
        logger=Mock(),
    )
    monkeypatch.setitem(sys.modules, "app.main_server", package)
    monkeypatch.setitem(sys.modules, "config", SimpleNamespace(MAIN_SERVER_PORT=48911))
    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(Config=Mock(), Server=lambda _: server))
    monkeypatch.setattr(logging.getLogger("uvicorn.access"), "filters", [])
    monkeypatch.setattr(sys, "argv", ["app.main_server"])
    runpy.run_module(
        "app.main_server.__main__",
        run_name="__main__",
        init_globals={"__compiled__": True} if compiled else {},
    )
    server.run.assert_called_once_with()
    return package.logger


@pytest.mark.parametrize("from_checkout", [True, False])
def test_split_server_uses_its_app_root_and_reports_only_missing_outputs(tmp_path, monkeypatch, from_checkout):
    from launcher_core.frontend_bundles import FRONTEND_BUNDLE_SPECS, SKIP_CHECK_ENV, rebuild_command_hint

    root = tmp_path / "checkout"
    monkeypatch.delenv(SKIP_CHECK_ENV, raising=False)
    for spec in FRONTEND_BUNDLE_SPECS:
        folder = root / spec.output_dir
        folder.mkdir(parents=True, exist_ok=True)
        for name in spec.required_files:
            (folder / name).write_bytes(b"built")

    monkeypatch.chdir(root if from_checkout else tmp_path)
    logger = _run_split_server(monkeypatch, root)
    logger.warning.assert_not_called()
    logger.info.assert_any_call(f"Serving static files from: {root / 'static'}")
    logger.info.assert_any_call(f"Serving index.html from: {root / 'templates/index.html'}")

    # A partial build can still contain the JS and plugin entrypoints.
    (root / "static/dist/app-shell/neko-chat-shell.iife.js").unlink()
    (root / "static/react/neko-chat/neko-chat-window.css").write_bytes(b"")
    logger = _run_split_server(monkeypatch, root)
    logger.warning.assert_called_once()
    warning = logger.warning.call_args.args[0]
    assert "static/dist/app-shell/neko-chat-shell.iife.js" in warning
    assert "static/react/neko-chat/neko-chat-window.css" in warning
    assert "neko-chat-window.iife.js" not in warning
    assert "plugin-manager/dist/index.html" not in warning
    assert rebuild_command_hint() in warning


@pytest.mark.parametrize("skip", ["frozen", "compiled", "configured", "no_source"])
def test_split_server_skips_frontend_diagnostic(tmp_path, monkeypatch, skip):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NEKO_SKIP_FRONTEND_BUNDLE_CHECK", raising=False)
    if skip != "no_source":
        (tmp_path / "templates").mkdir()
    if skip == "configured":
        monkeypatch.setenv("NEKO_SKIP_FRONTEND_BUNDLE_CHECK", " YES ")
    elif skip == "frozen":
        monkeypatch.setattr(sys, "frozen", True, raising=False)
    logger = _run_split_server(monkeypatch, tmp_path, compiled=skip == "compiled")
    logger.warning.assert_not_called()
