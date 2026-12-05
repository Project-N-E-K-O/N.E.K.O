"""The workbench build's tools for checking uv.lock files (no real tool layer)."""

from __future__ import annotations

import dataclasses
from pathlib import Path
import threading

import pytest

from plugin.server.application.plugin_cli import service
from plugin.server.infrastructure import plugin_tool_runtime as tool_runtime

pytestmark = pytest.mark.plugin_unit


def _plugin(tmp_path: Path, dependencies: str) -> Path:
    directory = tmp_path / "demo"
    directory.mkdir()
    (directory / "pyproject.toml").write_text(
        f'[project]\nname = "demo"\nversion = "0.1.0"\ndependencies = {dependencies}\n', encoding="utf-8",
    )
    (directory / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    return directory


def _failing(**_kwargs):
    raise tool_runtime.ToolRuntimeError("download_failed", "offline")


def test_a_lock_with_nothing_to_install_prepares_no_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(tool_runtime, "prepare_tool_runtime", lambda **_kwargs: pytest.fail("must not prepare"))
    assert service._lock_check_tools([_plugin(tmp_path, '["n-e-k-o"]')], threading.Event()) == {}


def test_the_prepared_tools_check_the_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(tool_runtime, "prepare_tool_runtime", lambda **_kwargs: tool_runtime.ToolRuntime(
        "/tools/python", "/tools/uv", {"PATH": "/tools"}, None, True))
    assert service._lock_check_tools([_plugin(tmp_path, '["orjson"]')], threading.Event()) == {
        "uv_executable": "/tools/uv", "python": "/tools/python", "lock_env": {"PATH": "/tools"}}


@pytest.mark.parametrize("packaged", [True, False])
def test_without_the_tools_a_packaged_server_refuses_and_a_checkout_falls_back(tmp_path, monkeypatch, packaged):
    monkeypatch.setattr(tool_runtime, "prepare_tool_runtime", _failing)
    status = dataclasses.replace(tool_runtime.read_tool_runtime_status(), packaged=packaged)
    monkeypatch.setattr(tool_runtime, "read_tool_runtime_status", lambda: status)
    tools = service._lock_check_tools([_plugin(tmp_path, '["orjson"]')], threading.Event())
    if packaged:
        # Its own executable is not a Python: the builder's defaults would misreport the lock.
        assert "download_failed" in tools["lock_tools_error"]
    else:
        assert tools == {}
