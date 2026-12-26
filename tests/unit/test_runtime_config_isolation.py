# -*- coding: utf-8 -*-
"""Guardrails for the autouse ``_reset_runtime_network_config`` fixture in conftest.

``launcher_core.runtime._reload_runtime_config_from_env`` reloads ``config.network``
and ``config`` in place, which rewrites ``AUTOSTART_CSRF_TOKEN`` alongside the
negotiated ports and ``INSTANCE_ID``. If a unit test triggers that reload without
restoring the full module namespaces, ``config.AUTOSTART_CSRF_TOKEN`` drifts away
from the import-time snapshot held by ``main_routers.system_router._shared`` and
later router tests in the same xdist worker fail with 403 Forbidden (issues #4310,
#4313).

Each test pair is symmetric: both tests assert they cannot observe the other's
marker before planting their own, so whichever test pytest-randomly schedules
second fails immediately if the fixture stops restoring, under any seed.
"""
from __future__ import annotations

import importlib

import pytest


_DIRECT_MARKER_A = "<neko-runtime-config-direct-marker-a>"
_DIRECT_MARKER_B = "<neko-runtime-config-direct-marker-b>"
_DIRECT_MARKERS = (_DIRECT_MARKER_A, _DIRECT_MARKER_B)
_EXTRA_ATTR = "_neko_runtime_config_isolation_sentinel"

_RELOAD_MARKER_A = "neko-runtime-config-reload-marker-a"
_RELOAD_MARKER_B = "neko-runtime-config-reload-marker-b"
_RELOAD_MARKERS = (_RELOAD_MARKER_A, _RELOAD_MARKER_B)


def _assert_no_direct_leak() -> None:
    import config
    import config.network as network_config

    assert config.AUTOSTART_CSRF_TOKEN not in _DIRECT_MARKERS
    assert network_config.AUTOSTART_CSRF_TOKEN not in _DIRECT_MARKERS
    assert not hasattr(network_config, _EXTRA_ATTR)


def _plant_direct_mutation(marker: str) -> None:
    import config
    import config.network as network_config

    config.AUTOSTART_CSRF_TOKEN = marker
    network_config.AUTOSTART_CSRF_TOKEN = marker
    setattr(network_config, _EXTRA_ATTR, marker)


@pytest.mark.unit
def test_runtime_network_config_direct_mutation_does_not_leak_first():
    _assert_no_direct_leak()
    _plant_direct_mutation(_DIRECT_MARKER_A)


@pytest.mark.unit
def test_runtime_network_config_direct_mutation_does_not_leak_second():
    _assert_no_direct_leak()
    _plant_direct_mutation(_DIRECT_MARKER_B)


def _run_unguarded_reload_step(monkeypatch: pytest.MonkeyPatch, marker: str) -> None:
    import config
    import config.network as network_config
    from launcher_core import runtime as launcher
    from main_routers.system_router import _shared as system_shared

    # Verify the previous test did not drift config.AUTOSTART_CSRF_TOKEN away
    # from the token system_router._shared validates incoming mutations against.
    assert config.AUTOSTART_CSRF_TOKEN not in _RELOAD_MARKERS
    assert network_config.AUTOSTART_CSRF_TOKEN not in _RELOAD_MARKERS
    assert system_shared._is_valid_local_csrf_token(config.AUTOSTART_CSRF_TOKEN) is True

    monkeypatch.setattr(launcher, "INSTANCE_ID", launcher.INSTANCE_ID)
    monkeypatch.setattr(launcher, "MAIN_SERVER_PORT", launcher.MAIN_SERVER_PORT)
    monkeypatch.setattr(launcher, "MEMORY_SERVER_PORT", launcher.MEMORY_SERVER_PORT)
    monkeypatch.setattr(launcher, "TOOL_SERVER_PORT", launcher.TOOL_SERVER_PORT)
    monkeypatch.delenv("NEKO_AUTOSTART_CSRF_TOKEN", raising=False)
    monkeypatch.setenv("NEKO_INSTANCE_ID", marker)

    # Deliberately reload without local namespace restoration so the conftest
    # autouse backstop is exercised end-to-end.
    launcher._reload_runtime_config_from_env()

    reloaded_config = importlib.import_module("config")
    assert reloaded_config.AUTOSTART_CSRF_TOKEN == marker
    assert network_config.AUTOSTART_CSRF_TOKEN == marker


@pytest.mark.unit
def test_runtime_config_reload_csrf_does_not_leak_first(monkeypatch: pytest.MonkeyPatch):
    _run_unguarded_reload_step(monkeypatch, _RELOAD_MARKER_A)


@pytest.mark.unit
def test_runtime_config_reload_csrf_does_not_leak_second(monkeypatch: pytest.MonkeyPatch):
    _run_unguarded_reload_step(monkeypatch, _RELOAD_MARKER_B)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("instance_id", "csrf_token", "shared"),
    [(None, None, False), ("", "", False), ("given", None, True), (None, "given", True)],
)
def test_a_token_counts_as_shared_only_when_the_process_was_given_one(monkeypatch, instance_id, csrf_token, shared):
    import config.network as network_config

    for name, value in (("NEKO_INSTANCE_ID", instance_id), ("NEKO_AUTOSTART_CSRF_TOKEN", csrf_token)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    importlib.reload(network_config)

    assert network_config.AUTOSTART_CSRF_TOKEN_IS_SHARED is shared
    assert (network_config.AUTOSTART_CSRF_TOKEN == "given") is shared


@pytest.mark.unit
@pytest.mark.parametrize("before", [None, ""])
def test_the_launcher_gives_every_server_a_shared_token(monkeypatch, before):
    """Also where the variable is there but empty: a server that was given none asks for none."""
    import os

    import config
    from launcher_core import runtime as launcher

    monkeypatch.delenv("NEKO_AUTOSTART_CSRF_TOKEN", raising=False)
    # Set first, so that what the launcher writes is taken back after the test.
    monkeypatch.setenv("NEKO_INSTANCE_ID", "")
    if before is None:
        monkeypatch.delenv("NEKO_INSTANCE_ID")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "")
    for name in ("MAIN_SERVER_PORT", "MEMORY_SERVER_PORT", "TOOL_SERVER_PORT"):
        monkeypatch.setattr(launcher, name, getattr(launcher, name))
    monkeypatch.setattr(launcher, "INSTANCE_ID", "")
    monkeypatch.setattr(launcher, "LAUNCH_ID", "")

    launcher._initialize_launcher_context()
    given = launcher.INSTANCE_ID
    assert given and os.environ["NEKO_INSTANCE_ID"] == given

    # What each server does first, with the environment it inherits.
    launcher._reload_runtime_config_from_env()
    assert config.AUTOSTART_CSRF_TOKEN == given
    assert config.AUTOSTART_CSRF_TOKEN_IS_SHARED is True
