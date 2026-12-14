# -*- coding: utf-8 -*-
"""Unit tests for agent runtime intent persistence + restore flow.

Scope:
1. ``app.agent_runtime_intent``: roundtrip / schema / cache isolation
2. The reason codes for input that cannot be sent (``nekopower.builtin.desktop``)
3. Master-switch semantics: ``set_agent_enabled(False)`` no longer wipes
   sub flags (issue: cycling the master gate used to forget user intent
   for every sub feature)
4. Gate-fail branch: gate-fail does NOT touch ``user_plugin_enabled``
   anymore (plugins don't depend on the agent LLM)
5. Intent writes: ``_persist_intent=True`` hooks fire on explicit toggles;
   ``_persist_intent=False`` (restore replay) does not re-write intent
6. Restore: ``_maybe_restore_agent_intent`` once-flag + escape hatch; the
   keyboard-and-mouse and browser switches come back without the agent
   model being asked anything, and a switch that cannot come on keeps the
   user's intent
7. User-plugin readiness: transient registry failures preserve the ON intent;
   only confirmed empty registries auto-disable the sub-switch
"""

from __future__ import annotations

import asyncio
import builtins
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def isolated_intent_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Redirect agent_runtime_intent JSON I/O to a tmp dir + reset the
    module's in-process cache. Yields the directory the JSON would land in."""
    from app import agent_runtime_intent as ari

    # Backing store: fake config_manager that proxies load/save to tmp_path.
    store_file = tmp_path / ari.INTENT_FILENAME

    class _FakeCM:
        def load_json_config(self, filename, default_value=None):
            path = tmp_path / filename
            if not path.exists():
                if default_value is not None:
                    import copy
                    return copy.deepcopy(default_value)
                raise FileNotFoundError(str(path))
            return json.loads(path.read_text(encoding="utf-8"))

        def save_json_config(self, filename, data, *, bypass_write_fence: bool = False):
            path = tmp_path / filename
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _get_cm():
        return _FakeCM()

    monkeypatch.setattr("utils.config_manager.get_config_manager", _get_cm)
    ari.reset_cache_for_testing()
    yield store_file
    ari.reset_cache_for_testing()


# ---------------------------------------------------------------------------
# 1. agent_runtime_intent module
# ---------------------------------------------------------------------------


def test_intent_set_get_clear_roundtrip(isolated_intent_store: Path):
    from app import agent_runtime_intent as ari

    assert ari.load_intent() == {}
    ari.set_intent("analyzer_enabled", True)
    ari.set_intent("computer_use_enabled", False)

    # Round-trip the cache by forcing reload from disk.
    ari.reset_cache_for_testing()
    assert ari.load_intent() == {
        "analyzer_enabled": True,
        "computer_use_enabled": False,
    }
    assert ari.get_intent("analyzer_enabled") is True
    assert ari.get_intent("computer_use_enabled") is False
    assert ari.get_intent("user_plugin_enabled") is None

    ari.clear_intent("analyzer_enabled")
    assert ari.get_intent("analyzer_enabled") is None
    assert ari.load_intent() == {"computer_use_enabled": False}


def test_intent_rejects_unknown_keys(isolated_intent_store: Path):
    """Schema closure: unknown keys are silently dropped on write/read so
    a malformed file from a future version can't bork restore."""
    from app import agent_runtime_intent as ari

    ari.set_intent("bogus_key", True)  # type: ignore[arg-type]
    assert ari.get_intent("bogus_key") is None  # type: ignore[arg-type]
    assert ari.load_intent() == {}


def test_intent_set_same_value_is_noop(isolated_intent_store: Path):
    """Writing the same value twice should not re-touch disk — useful when
    restore re-applies an unchanged state."""
    from app import agent_runtime_intent as ari

    ari.set_intent("analyzer_enabled", True)
    mtime_after_first = isolated_intent_store.stat().st_mtime_ns

    # Same value: should short-circuit before save_to_disk.
    ari.set_intent("analyzer_enabled", True)
    mtime_after_second = isolated_intent_store.stat().st_mtime_ns

    assert mtime_after_first == mtime_after_second


def test_intent_coerces_malformed_payload(
    isolated_intent_store: Path, tmp_path: Path
):
    """Stale/garbage JSON values must not crash startup — invalid entries
    are filtered out, valid ones still load."""
    from app import agent_runtime_intent as ari

    isolated_intent_store.write_text(
        json.dumps({
            "analyzer_enabled": True,
            "computer_use_enabled": "yes",    # wrong type → drop
            "bogus": True,                     # unknown key → drop
            "openclaw_enabled": True,          # key of a removed feature, left by an older version → drop
            42: True,                          # non-str key → won't survive JSON anyway
        }),
        encoding="utf-8",
    )
    ari.reset_cache_for_testing()
    assert ari.load_intent() == {"analyzer_enabled": True}


# ---------------------------------------------------------------------------
# 2. Reason codes: input that cannot be sent
# ---------------------------------------------------------------------------


# The reason the keyboard-and-mouse switch is refused with when input cannot
# be sent comes from ``nekopower.builtin.desktop``: pyautogui is imported on
# first use and a failed import is classified.


def _pyautogui_failed_to_import(monkeypatch: pytest.MonkeyPatch, error: Exception):
    from nekopower.builtin import desktop

    monkeypatch.setattr(desktop, "_pyautogui", None)
    monkeypatch.setattr(desktop, "_import_error", error)
    # Importing must not change this process's DPI awareness in a test run.
    monkeypatch.setattr(desktop, "_dpi_awareness_set", True)
    return desktop


def test_pyautogui_display_error_is_not_reported_as_missing(monkeypatch: pytest.MonkeyPatch):
    desktop = _pyautogui_failed_to_import(
        monkeypatch,
        Exception("DisplayConnectionError: Authorization required, but no authorization protocol specified"),
    )

    assert desktop.pyautogui_unavailable_reason() == "AGENT_PYAUTOGUI_DISPLAY_UNAVAILABLE"


def test_pyautogui_macos_pyobjc_error_has_dedicated_reason(monkeypatch: pytest.MonkeyPatch):
    desktop = _pyautogui_failed_to_import(
        monkeypatch, AssertionError("You must first install pyobjc-core and pyobjc")
    )

    assert desktop.pyautogui_unavailable_reason() == "AGENT_PYAUTOGUI_MACOS_PYOBJC_MISSING"


def test_pyautogui_generic_import_failure_is_not_reported_as_missing(monkeypatch: pytest.MonkeyPatch):
    desktop = _pyautogui_failed_to_import(
        monkeypatch, RuntimeError("dlopen failed while importing pyautogui backend")
    )

    assert desktop.pyautogui_unavailable_reason() == "AGENT_PYAUTOGUI_IMPORT_FAILED"


def test_pyautogui_lazy_import_can_recover_after_initial_failure(monkeypatch: pytest.MonkeyPatch):
    desktop = _pyautogui_failed_to_import(monkeypatch, Exception("previous display failure"))
    fake_pyautogui = SimpleNamespace(size=lambda: (3840, 2400))
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "pyautogui":
            return fake_pyautogui
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    assert desktop.load_pyautogui() is fake_pyautogui
    assert desktop._import_error is None
    assert desktop.Desktop().available() == (True, "")


def test_input_that_cannot_be_sent_is_reported_with_its_reason(monkeypatch: pytest.MonkeyPatch):
    desktop = _pyautogui_failed_to_import(monkeypatch, Exception("not tried yet"))
    real_import = builtins.__import__

    def failing_import(name, *args, **kwargs):
        if name == "pyautogui":
            raise ModuleNotFoundError("No module named 'pyautogui'", name="pyautogui")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", failing_import)

    assert desktop.Desktop().available() == (False, "AGENT_PYAUTOGUI_NOT_INSTALLED")


def test_points_on_the_model_scale_stay_away_from_the_failsafe_corners():
    from nekopower.builtin.desktop import COORDINATE_MAX, ScaledInput

    class FakeBackend:
        def __init__(self):
            self.calls = []

        def click(self, *args, **kwargs):
            self.calls.append(("click", args))

        def moveTo(self, *args, **kwargs):
            self.calls.append(("moveTo", args))

    backend = FakeBackend()
    gui = ScaledInput(backend, 1920, 1080)

    gui.click(0, 0)
    gui.click(COORDINATE_MAX, COORDINATE_MAX)

    # pyautogui aborts everything once the pointer is in a corner of the screen.
    assert backend.calls == [
        ("moveTo", (4, 4)),
        ("click", (4, 4)),
        ("moveTo", (1915, 1075)),
        ("click", (1915, 1075)),
    ]


# ---------------------------------------------------------------------------
# 3. Master switch semantics: set_agent_enabled(False) preserves sub flags
# ---------------------------------------------------------------------------


class _Desktop:
    """Stands in for ``nekopower.builtin.desktop.Desktop``: says whether input can be sent."""

    def __init__(self) -> None:
        self.input_ready: tuple[bool, str] = (True, "")

    def available(self) -> tuple[bool, str]:
        return self.input_ready


@pytest.fixture
def desktop(monkeypatch: pytest.MonkeyPatch) -> _Desktop:
    """Whether the keyboard and mouse can be used is the probe of the agent
    model plus input that can be sent. The second half would import
    pyautogui; this answers in its place."""
    from app.agent_server import nekopower_builtins

    fake = _Desktop()
    monkeypatch.setattr(nekopower_builtins.provider, "_desktop", fake)
    return fake


@pytest.fixture
def agent_state_isolation(monkeypatch: pytest.MonkeyPatch, desktop: _Desktop):
    """Snapshot/restore the relevant global state on app.agent_server.Modules
    so tests can mutate freely. Also stubs out the side-effectful calls
    inside set_agent_enabled/set_agent_flags that need full process state
    (ZMQ bridge, plugin lifecycle, etc)."""
    from app.agent_server import api_routes as srv

    backup_analyzer_enabled = srv.Modules.analyzer_enabled
    backup_analyzer_profile = dict(srv.Modules.analyzer_profile)
    backup_agent_flags = dict(srv.Modules.agent_flags)
    backup_user_plugin_lifecycle_seq = srv.Modules.user_plugin_lifecycle_seq
    backup_browser_use_lifecycle_seq = srv.Modules.browser_use_lifecycle_seq
    backup_capability = {
        k: dict(v) for k, v in srv.Modules.capability_cache.items()
    }
    backup_notification = srv.Modules.notification
    srv.Modules.notification = None

    async def _noop_async(*args, **kwargs):
        return None

    async def _noop_admin(*args, **kwargs):
        return {"success": True}

    async def _plugin_lifecycle_started_ok(*args, **kwargs):
        # Must return True so the background _bg_plugin_enable task in
        # set_agent_flags doesn't flip ``user_plugin_enabled`` back to
        # False and create a race against the test's assertions.
        return True

    async def _user_plugin_registry_ready(*args, **kwargs):
        return {
            "status": "ready",
            "plugin_count": 1,
            "empty_responses": 0,
            "last_error": "",
        }

    monkeypatch.setattr("app.agent_server.nekopower_mount.restore_platform_connections", _noop_async)
    monkeypatch.setattr(srv, "_emit_agent_status_update", _noop_async)
    monkeypatch.setattr(srv, "_ensure_plugin_lifecycle_stopped", _noop_async)
    monkeypatch.setattr(srv, "_ensure_plugin_lifecycle_started", _plugin_lifecycle_started_ok)
    monkeypatch.setattr(srv, "_check_user_plugin_registry_readiness", _user_plugin_registry_ready)
    monkeypatch.setattr(srv, "admin_control", _noop_admin)
    monkeypatch.setattr(srv, "_bump_state_revision", lambda: 0)
    # The agent model is set up and a browser is found, unless a test says
    # otherwise: whether the tools can be used asks the configuration through
    # the package, and looks for a browser on this computer.
    ready_gate = {"ready": True, "reasons": [], "is_free_version": False}
    monkeypatch.setattr("app.agent_server._check_agent_api_gate", lambda: dict(ready_gate))
    monkeypatch.setattr("app.agent_server.capabilities._browser_dependency_status", lambda: (True, ""))
    monkeypatch.setattr(srv, "_browser_dependency_status", lambda: (True, ""))

    yield srv

    srv.Modules.analyzer_enabled = backup_analyzer_enabled
    srv.Modules.analyzer_profile = backup_analyzer_profile
    srv.Modules.agent_flags = backup_agent_flags
    srv.Modules.user_plugin_lifecycle_seq = backup_user_plugin_lifecycle_seq
    srv.Modules.browser_use_lifecycle_seq = backup_browser_use_lifecycle_seq
    srv.Modules.capability_cache = backup_capability
    srv.Modules.notification = backup_notification


@pytest.mark.asyncio
async def test_set_agent_enabled_off_preserves_sub_flags(
    agent_state_isolation, isolated_intent_store: Path
):
    """Master gate OFF must NOT clear sub-flag user intent. The fix lets a
    user cycle the master toggle without re-ticking every sub feature."""
    srv = agent_state_isolation

    srv.Modules.analyzer_enabled = True
    srv.Modules.agent_flags["computer_use_enabled"] = True
    srv.Modules.agent_flags["browser_use_enabled"] = True
    srv.Modules.agent_flags["user_plugin_enabled"] = True

    await srv.agent_command({
        "command": "set_agent_enabled",
        "enabled": False,
        "_persist_intent": False,
    })

    assert srv.Modules.analyzer_enabled is False
    # Sub flags survive — this is the core semantic fix
    assert srv.Modules.agent_flags["computer_use_enabled"] is True
    assert srv.Modules.agent_flags["browser_use_enabled"] is True
    assert srv.Modules.agent_flags["user_plugin_enabled"] is True


@pytest.mark.asyncio
async def test_master_on_restarts_preserved_user_plugin_lifecycle(
    agent_state_isolation,
    isolated_intent_store: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    srv = agent_state_isolation
    starts: list[bool] = []

    async def _record_start(*, should_start=None):
        if should_start is not None and not should_start():
            return False
        starts.append(True)
        return True

    monkeypatch.setattr(srv, "_ensure_plugin_lifecycle_started", _record_start)
    srv.Modules.analyzer_enabled = False
    srv.Modules.agent_flags["user_plugin_enabled"] = True
    before = set(srv.Modules._persistent_tasks)

    with patch.object(
        srv,
        "_check_agent_api_gate",
        return_value={"ready": True, "reasons": [], "is_free_version": False},
    ):
        await srv.agent_command({
            "command": "set_agent_enabled",
            "enabled": True,
            "_persist_intent": False,
        })

    await _await_new_agent_tasks(srv, before)

    assert srv.Modules.analyzer_enabled is True
    assert srv.Modules.agent_flags["user_plugin_enabled"] is True
    assert starts == [True]


@pytest.mark.asyncio
async def test_stale_master_off_cannot_stop_reenabled_master_lifecycle(
    agent_state_isolation,
    isolated_intent_store: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    srv = agent_state_isolation
    admin_waiting = asyncio.Event()
    release_admin = asyncio.Event()
    stops: list[bool] = []

    async def _delayed_admin(*args, **kwargs):
        admin_waiting.set()
        await release_admin.wait()
        return {"success": True}

    async def _conditional_stop(*, should_stop=None):
        if should_stop is not None and not should_stop():
            return
        stops.append(True)

    monkeypatch.setattr(srv, "admin_control", _delayed_admin)
    monkeypatch.setattr(srv, "_ensure_plugin_lifecycle_stopped", _conditional_stop)
    srv.Modules.analyzer_enabled = True
    srv.Modules.agent_flags["user_plugin_enabled"] = True

    master_off = asyncio.create_task(srv.agent_command({
        "command": "set_agent_enabled",
        "enabled": False,
        "_persist_intent": False,
    }))
    await admin_waiting.wait()

    before_enable = set(srv.Modules._persistent_tasks)
    with patch.object(
        srv,
        "_check_agent_api_gate",
        return_value={"ready": True, "reasons": [], "is_free_version": False},
    ):
        await srv.agent_command({
            "command": "set_agent_enabled",
            "enabled": True,
            "_persist_intent": False,
        })
    await _await_new_agent_tasks(srv, before_enable)

    release_admin.set()
    await master_off

    assert srv.Modules.analyzer_enabled is True
    assert srv.Modules.agent_flags["user_plugin_enabled"] is True
    assert stops == []


@pytest.mark.asyncio
async def test_the_switch_brings_the_plugins_on_with_it_and_leaves_the_device_switches_alone(
    agent_state_isolation, isolated_intent_store: Path
):
    """One switch for all of it: switched on, the plugins are on, whatever was kept of their own switch.

    The keyboard and mouse and the browser stay as they were: they say what
    a task agent may touch on this computer, and are switched on by hand.
    What is kept for the plugins says "on" from then: the user switched
    them on with it, whatever they had kept of the plugins' own switch.
    """
    srv = agent_state_isolation
    from app.agent_runtime_intent import get_intent, set_intent

    # Switched off by its own switch some time ago.
    set_intent("user_plugin_enabled", False)
    assert srv.Modules.agent_flags.get("user_plugin_enabled") is not True
    before = set(srv.Modules._persistent_tasks)
    with patch.object(
        srv, "_check_agent_api_gate", return_value={"ready": True, "reasons": [], "is_free_version": False},
    ):
        answer = await srv.agent_command({"command": "set_agent_enabled", "enabled": True})
    await _await_new_agent_tasks(srv, before)

    assert answer["success"] is True and srv.Modules.analyzer_enabled is True
    assert srv.Modules.agent_flags["user_plugin_enabled"] is True
    assert srv.Modules.agent_flags.get("computer_use_enabled") is not True
    assert srv.Modules.agent_flags.get("browser_use_enabled") is not True
    # Kept for the plugins as well: a restore brings them on, and an older "off" of theirs is over.
    assert get_intent("analyzer_enabled") is True and get_intent("user_plugin_enabled") is True


@pytest.mark.asyncio
async def test_gate_fail_preserves_user_plugin_enabled(
    agent_state_isolation, isolated_intent_store: Path
):
    """Agent LLM gate failure (endpoint not configured) is the gate for
    CU/BU — but NOT user_plugin, which runs on its own
    plugin lifecycle and doesn't touch the agent LLM."""
    srv = agent_state_isolation

    # Gate FAILS:
    srv.Modules.analyzer_enabled = True
    fake_gate = {"ready": False, "reasons": ["AGENT_ENDPOINT_NOT_CONFIGURED"]}

    with patch.object(srv, "_check_agent_api_gate", return_value=fake_gate):
        # User attempts to enable CU + user_plugin simultaneously. CU must
        # be rejected (LLM-coupled), user_plugin must proceed.
        await srv.set_agent_flags({
            "computer_use_enabled": True,
            "user_plugin_enabled": True,
            "_persist_intent": False,
        })

    # CU was rejected
    assert srv.Modules.agent_flags["computer_use_enabled"] is False
    # user_plugin was let through (in-memory flag set to True by handler,
    # background _bg_plugin_enable runs but we don't care about its outcome here).
    assert srv.Modules.agent_flags["user_plugin_enabled"] is True


class _UserPluginRegistryResponse:
    def __init__(self, status_code: int, payload: object):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _UserPluginRegistryClient:
    outcomes: list[object] = []
    instances = 0

    def __init__(self, *args, **kwargs):
        type(self).instances += 1

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, url: str):
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.mark.asyncio
async def test_user_plugin_registry_check_does_not_treat_timeouts_as_empty(
    monkeypatch: pytest.MonkeyPatch,
):
    from app.agent_server import api_routes as srv

    timeout_error = srv.httpx.ReadTimeout("plugin registry busy")
    _UserPluginRegistryClient.outcomes = [
        _UserPluginRegistryResponse(200, {"plugins": []}),
        timeout_error,
        srv.httpx.ReadTimeout("plugin registry busy"),
        srv.httpx.ReadTimeout("plugin registry busy"),
    ]
    _UserPluginRegistryClient.instances = 0
    monkeypatch.setattr(srv.httpx, "AsyncClient", _UserPluginRegistryClient)
    monkeypatch.setattr(srv, "_USER_PLUGIN_REGISTRY_CHECK_INTERVAL_S", 0)

    result = await srv._check_user_plugin_registry_readiness()

    assert result["status"] == "unavailable"
    assert result["empty_responses"] == 1
    assert _UserPluginRegistryClient.instances == 1


@pytest.mark.asyncio
async def test_user_plugin_registry_check_requires_repeated_valid_empty_responses(
    monkeypatch: pytest.MonkeyPatch,
):
    from app.agent_server import api_routes as srv

    _UserPluginRegistryClient.outcomes = [
        _UserPluginRegistryResponse(200, {"plugins": []})
        for _ in range(srv._USER_PLUGIN_EMPTY_CONFIRMATIONS)
    ]
    monkeypatch.setattr(srv.httpx, "AsyncClient", _UserPluginRegistryClient)
    monkeypatch.setattr(srv, "_USER_PLUGIN_REGISTRY_CHECK_INTERVAL_S", 0)

    result = await srv._check_user_plugin_registry_readiness()

    assert result["status"] == "empty"
    assert result["empty_responses"] == srv._USER_PLUGIN_EMPTY_CONFIRMATIONS


@pytest.mark.asyncio
async def test_user_plugin_registry_check_has_an_overall_timeout(
    monkeypatch: pytest.MonkeyPatch,
):
    from app.agent_server import api_routes as srv

    never_responds = asyncio.Event()

    class _HangingUserPluginRegistryClient(_UserPluginRegistryClient):
        async def get(self, url: str):
            await never_responds.wait()

    monkeypatch.setattr(srv.httpx, "AsyncClient", _HangingUserPluginRegistryClient)
    monkeypatch.setattr(srv, "_USER_PLUGIN_REGISTRY_CHECK_INTERVAL_S", 0)
    monkeypatch.setattr(srv, "_USER_PLUGIN_REGISTRY_CHECK_MAX_DURATION_S", 0.01)

    result = await srv._check_user_plugin_registry_readiness()

    assert result["status"] == "unavailable"
    assert result["last_error"] == "overall timeout (0.01s)"


async def _await_new_agent_tasks(srv, before: set[asyncio.Task]) -> None:
    tasks = set(srv.Modules._persistent_tasks) - before
    assert tasks
    await asyncio.gather(*tasks)


@pytest.mark.asyncio
async def test_user_plugin_registry_unavailable_keeps_switch_enabled(
    agent_state_isolation,
    isolated_intent_store: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    srv = agent_state_isolation

    async def _registry_unavailable():
        return {
            "status": "unavailable",
            "plugin_count": 0,
            "empty_responses": 0,
            "last_error": "ReadTimeout",
        }

    monkeypatch.setattr(srv, "_check_user_plugin_registry_readiness", _registry_unavailable)
    srv.Modules.analyzer_enabled = True
    srv.Modules.agent_flags["user_plugin_enabled"] = False
    before = set(srv.Modules._persistent_tasks)

    await srv.set_agent_flags({
        "user_plugin_enabled": True,
        "_persist_intent": False,
    })
    await _await_new_agent_tasks(srv, before)

    assert srv.Modules.agent_flags["user_plugin_enabled"] is True
    assert json.loads(srv.Modules.notification)["code"] == "AGENT_PLUGIN_SERVER_ERROR"
    assert srv.Modules.capability_cache["user_plugin"]["ready"] is True


@pytest.mark.asyncio
async def test_user_plugin_confirmed_empty_registry_disables_switch(
    agent_state_isolation,
    isolated_intent_store: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    srv = agent_state_isolation
    stopped: list[bool] = []

    async def _registry_empty():
        return {
            "status": "empty",
            "plugin_count": 0,
            "empty_responses": srv._USER_PLUGIN_EMPTY_CONFIRMATIONS,
            "last_error": "empty plugin list",
        }

    async def _record_stop(*args, **kwargs):
        stopped.append(True)

    monkeypatch.setattr(srv, "_check_user_plugin_registry_readiness", _registry_empty)
    monkeypatch.setattr(srv, "_ensure_plugin_lifecycle_stopped", _record_stop)
    srv.Modules.analyzer_enabled = True
    srv.Modules.agent_flags["user_plugin_enabled"] = False
    before = set(srv.Modules._persistent_tasks)

    await srv.set_agent_flags({
        "user_plugin_enabled": True,
        "_persist_intent": False,
    })
    await _await_new_agent_tasks(srv, before)

    assert srv.Modules.agent_flags["user_plugin_enabled"] is False
    assert json.loads(srv.Modules.notification)["code"] == "AGENT_NO_PLUGINS_FOUND"
    assert stopped == [True]


@pytest.mark.asyncio
async def test_stale_user_plugin_empty_result_cannot_disable_newer_enable(
    agent_state_isolation,
    isolated_intent_store: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    srv = agent_state_isolation
    first_probe_started = asyncio.Event()
    release_first_probe = asyncio.Event()
    probe_calls = 0
    stopped: list[bool] = []

    async def _sequenced_registry_check():
        nonlocal probe_calls
        probe_calls += 1
        if probe_calls == 1:
            first_probe_started.set()
            await release_first_probe.wait()
            return {
                "status": "empty",
                "plugin_count": 0,
                "empty_responses": srv._USER_PLUGIN_EMPTY_CONFIRMATIONS,
                "last_error": "empty plugin list",
            }
        return {
            "status": "ready",
            "plugin_count": 19,
            "empty_responses": 0,
            "last_error": "",
        }

    async def _record_stop(*args, **kwargs):
        stopped.append(True)

    monkeypatch.setattr(srv, "_check_user_plugin_registry_readiness", _sequenced_registry_check)
    monkeypatch.setattr(srv, "_ensure_plugin_lifecycle_stopped", _record_stop)
    srv.Modules.analyzer_enabled = True
    srv.Modules.agent_flags["user_plugin_enabled"] = False

    before_first = set(srv.Modules._persistent_tasks)
    await srv.set_agent_flags({
        "user_plugin_enabled": True,
        "_persist_intent": False,
    })
    first_tasks = set(srv.Modules._persistent_tasks) - before_first
    assert first_tasks
    await first_probe_started.wait()

    before_second = set(srv.Modules._persistent_tasks)
    await srv.set_agent_flags({
        "user_plugin_enabled": True,
        "_persist_intent": False,
    })
    second_tasks = set(srv.Modules._persistent_tasks) - before_second
    assert second_tasks
    await asyncio.gather(*second_tasks)

    release_first_probe.set()
    await asyncio.gather(*first_tasks)

    assert srv.Modules.agent_flags["user_plugin_enabled"] is True
    assert srv.Modules.user_plugin_lifecycle_seq >= 2
    assert stopped == []


@pytest.mark.asyncio
async def test_pending_user_plugin_enable_cannot_restart_after_master_off(
    agent_state_isolation,
    isolated_intent_store: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    srv = agent_state_isolation
    start_waiting = asyncio.Event()
    release_start = asyncio.Event()
    lifecycle_started: list[bool] = []

    async def _delayed_start(*, should_start=None):
        start_waiting.set()
        await release_start.wait()
        if should_start is not None and not should_start():
            return False
        lifecycle_started.append(True)
        return True

    monkeypatch.setattr(srv, "_ensure_plugin_lifecycle_started", _delayed_start)
    srv.Modules.agent_flags["user_plugin_enabled"] = False
    srv.Modules.analyzer_enabled = True
    before = set(srv.Modules._persistent_tasks)

    await srv.set_agent_flags({
        "user_plugin_enabled": True,
        "_persist_intent": False,
    })
    enable_tasks = set(srv.Modules._persistent_tasks) - before
    assert enable_tasks
    await start_waiting.wait()

    await srv.agent_command({
        "command": "set_agent_enabled",
        "enabled": False,
        "_persist_intent": False,
    })
    release_start.set()
    await asyncio.gather(*enable_tasks)

    assert srv.Modules.analyzer_enabled is False
    assert srv.Modules.agent_flags["user_plugin_enabled"] is True
    assert lifecycle_started == []


@pytest.mark.asyncio
async def test_user_plugin_enable_is_deferred_while_master_is_off(
    agent_state_isolation,
    isolated_intent_store: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    srv = agent_state_isolation
    starts: list[bool] = []

    async def _record_start(*args, **kwargs):
        starts.append(True)
        return True

    monkeypatch.setattr(srv, "_ensure_plugin_lifecycle_started", _record_start)
    srv.Modules.analyzer_enabled = False
    srv.Modules.agent_flags["user_plugin_enabled"] = False
    before = set(srv.Modules._persistent_tasks)

    await srv.set_agent_flags({
        "user_plugin_enabled": True,
        "_persist_intent": False,
    })
    await _await_new_agent_tasks(srv, before)

    assert srv.Modules.agent_flags["user_plugin_enabled"] is True
    assert starts == []


@pytest.mark.asyncio
async def test_lifecycle_start_waits_for_in_progress_shutdown(
    monkeypatch: pytest.MonkeyPatch,
):
    from app.agent_server import plugin_host
    from plugin.server import lifecycle

    shutdown_entered = asyncio.Event()
    release_shutdown = asyncio.Event()
    startup_calls: list[bool] = []
    backup_started = plugin_host._shared.Modules.plugin_lifecycle_started
    backup_lock = plugin_host._shared.Modules._plugin_lifecycle_lock

    async def _delayed_shutdown():
        shutdown_entered.set()
        await release_shutdown.wait()

    async def _record_startup():
        startup_calls.append(True)

    monkeypatch.setattr(lifecycle, "shutdown", _delayed_shutdown)
    monkeypatch.setattr(lifecycle, "startup", _record_startup)
    plugin_host._shared.Modules.plugin_lifecycle_started = True
    plugin_host._shared.Modules._plugin_lifecycle_lock = asyncio.Lock()
    stopping: asyncio.Task | None = None
    starting: asyncio.Task | None = None

    try:
        stopping = asyncio.create_task(
            plugin_host._ensure_plugin_lifecycle_stopped()
        )
        await shutdown_entered.wait()

        starting = asyncio.create_task(
            plugin_host._ensure_plugin_lifecycle_started()
        )
        await asyncio.sleep(0)
        assert startup_calls == []

        release_shutdown.set()
        await asyncio.gather(stopping, starting)

        assert startup_calls == [True]
        assert plugin_host._shared.Modules.plugin_lifecycle_started is True
    finally:
        release_shutdown.set()
        pending = [
            task for task in (stopping, starting)
            if task is not None and not task.done()
        ]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        plugin_host._shared.Modules.plugin_lifecycle_started = backup_started
        plugin_host._shared.Modules._plugin_lifecycle_lock = backup_lock


@pytest.mark.asyncio
async def test_lifecycle_stop_waits_for_in_progress_startup(
    monkeypatch: pytest.MonkeyPatch,
):
    from app.agent_server import plugin_host
    from plugin.server import lifecycle

    startup_entered = asyncio.Event()
    release_startup = asyncio.Event()
    shutdown_calls: list[bool] = []
    backup_started = plugin_host._shared.Modules.plugin_lifecycle_started
    backup_lock = plugin_host._shared.Modules._plugin_lifecycle_lock

    async def _delayed_startup():
        startup_entered.set()
        await release_startup.wait()

    async def _record_shutdown():
        shutdown_calls.append(True)

    monkeypatch.setattr(lifecycle, "startup", _delayed_startup)
    monkeypatch.setattr(lifecycle, "shutdown", _record_shutdown)
    plugin_host._shared.Modules.plugin_lifecycle_started = False
    plugin_host._shared.Modules._plugin_lifecycle_lock = asyncio.Lock()
    starting: asyncio.Task | None = None
    stopping: asyncio.Task | None = None

    try:
        starting = asyncio.create_task(
            plugin_host._ensure_plugin_lifecycle_started()
        )
        await startup_entered.wait()

        stopping = asyncio.create_task(
            plugin_host._ensure_plugin_lifecycle_stopped()
        )
        await asyncio.sleep(0)
        assert shutdown_calls == []

        release_startup.set()
        await asyncio.gather(starting, stopping)

        assert shutdown_calls == [True]
        assert plugin_host._shared.Modules.plugin_lifecycle_started is False
    finally:
        release_startup.set()
        pending = [
            task for task in (starting, stopping)
            if task is not None and not task.done()
        ]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        plugin_host._shared.Modules.plugin_lifecycle_started = backup_started
        plugin_host._shared.Modules._plugin_lifecycle_lock = backup_lock


# ---------------------------------------------------------------------------
# 4. Intent writes on explicit toggles
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_agent_enabled_writes_intent(
    agent_state_isolation, isolated_intent_store: Path
):
    """Explicit toggle (default _persist_intent=True) writes intent file."""
    from app import agent_runtime_intent as ari

    srv = agent_state_isolation

    # The gate passes, so the master switch works out whether the tools can be used.
    with patch.object(srv, "_check_agent_api_gate", return_value={"ready": True, "reasons": [], "is_free_version": False}):
        await srv.agent_command({
            "command": "set_agent_enabled",
            "enabled": True,
        })

    assert ari.get_intent("analyzer_enabled") is True

    with patch.object(srv, "_check_agent_api_gate", return_value={"ready": True, "reasons": [], "is_free_version": False}):
        await srv.agent_command({
            "command": "set_agent_enabled",
            "enabled": False,
        })

    assert ari.get_intent("analyzer_enabled") is False


@pytest.mark.asyncio
async def test_persist_intent_false_does_not_write(
    agent_state_isolation, isolated_intent_store: Path
):
    """Restore replay path passes _persist_intent=False; that must NOT
    write back to the intent file (which would be a self-rewriting loop)."""
    from app import agent_runtime_intent as ari

    srv = agent_state_isolation
    ari.set_intent("analyzer_enabled", True)
    # Pollute cache so we'd notice unintended overwrite.
    initial = ari.load_intent()

    with patch.object(srv, "_check_agent_api_gate", return_value={"ready": True, "reasons": [], "is_free_version": False}):
        await srv.agent_command({
            "command": "set_agent_enabled",
            "enabled": False,
            "_persist_intent": False,
        })

    # Replay with _persist_intent=False must leave intent unchanged.
    assert ari.load_intent() == initial


@pytest.mark.asyncio
async def test_input_that_cannot_be_sent_rejects_the_switch_and_persists_no_intent(
    agent_state_isolation, isolated_intent_store: Path, desktop
):
    """The agent model is set up, yet the keyboard and mouse cannot be driven
    here: the switch stays off, says why, and no True intent is written."""
    from app import agent_runtime_intent as ari

    srv = agent_state_isolation
    srv.Modules.analyzer_enabled = True
    desktop.input_ready = (False, "AGENT_PYAUTOGUI_DISPLAY_UNAVAILABLE")

    with patch.object(srv, "_check_agent_api_gate", return_value={"ready": True, "reasons": [], "is_free_version": False}):
        await srv.set_agent_flags({"computer_use_enabled": True})

    assert srv.Modules.agent_flags["computer_use_enabled"] is False
    assert json.loads(srv.Modules.notification) == {
        "code": "AGENT_CU_UNAVAILABLE",
        "details": {"reason_code": "AGENT_PYAUTOGUI_DISPLAY_UNAVAILABLE"},
    }
    assert srv.Modules.capability_cache["computer_use"] == {
        "ready": False,
        "reason": "AGENT_PYAUTOGUI_DISPLAY_UNAVAILABLE",
    }
    assert ari.get_intent("computer_use_enabled") is None


@pytest.mark.asyncio
async def test_explicit_disable_always_persists_false_intent(
    agent_state_isolation, isolated_intent_store: Path
):
    """User explicitly disabling a flag must write False intent, even
    without capability check (disable doesn't need a probe)."""
    from app import agent_runtime_intent as ari

    srv = agent_state_isolation
    srv.Modules.analyzer_enabled = True
    srv.Modules.agent_flags["computer_use_enabled"] = True

    with patch.object(srv, "_check_agent_api_gate", return_value={"ready": True, "reasons": [], "is_free_version": False}):
        await srv.set_agent_flags({"computer_use_enabled": False})

    assert srv.Modules.agent_flags["computer_use_enabled"] is False
    assert ari.get_intent("computer_use_enabled") is False


# ---------------------------------------------------------------------------
# 5. _maybe_restore_agent_intent: once flag + escape hatch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_restore_once_flag_blocks_duplicate_runs(
    agent_state_isolation, isolated_intent_store: Path, monkeypatch: pytest.MonkeyPatch
):
    """Once flag must prevent duplicate restore from concurrent
    greeting_check signals from N WebSockets."""
    from app.agent_server import api_routes as srv_mod
    srv_mod._reset_intent_restore_for_testing()

    call_count = {"n": 0}

    async def _fake_do_restore():
        call_count["n"] += 1

    monkeypatch.setattr(srv_mod, "_do_restore_agent_intent", _fake_do_restore)

    await asyncio.gather(
        srv_mod._maybe_restore_agent_intent(),
        srv_mod._maybe_restore_agent_intent(),
        srv_mod._maybe_restore_agent_intent(),
    )
    assert call_count["n"] == 1


@pytest.mark.asyncio
async def test_restore_escape_hatch_via_env(
    agent_state_isolation, isolated_intent_store: Path, monkeypatch: pytest.MonkeyPatch
):
    """NEKO_DISABLE_AGENT_AUTO_RESTORE=1 must skip restore entirely."""
    from app.agent_server import api_routes as srv_mod
    srv_mod._reset_intent_restore_for_testing()

    monkeypatch.setenv("NEKO_DISABLE_AGENT_AUTO_RESTORE", "1")
    called = {"n": 0}

    async def _fake_do_restore():
        called["n"] += 1

    monkeypatch.setattr(srv_mod, "_do_restore_agent_intent", _fake_do_restore)

    await srv_mod._maybe_restore_agent_intent()
    assert called["n"] == 0
    assert srv_mod._intent_restore_finished is True


@pytest.mark.asyncio
async def test_restore_finished_flag_only_after_replay_completes(
    agent_state_isolation, isolated_intent_store: Path, monkeypatch: pytest.MonkeyPatch
):
    """``intent_restore_finished`` (served by GET /agent/flags) must stay False
    while the replay is still running and turn True once it ends, including
    when the replay raises."""
    from app.agent_server import api_routes as srv_mod
    srv_mod._reset_intent_restore_for_testing()

    seen_during_replay = {}

    async def _fake_do_restore():
        seen_during_replay["finished"] = srv_mod._intent_restore_finished
        flags = await srv_mod.get_agent_flags()
        seen_during_replay["served"] = flags["intent_restore_finished"]
        raise RuntimeError("replay failed")

    monkeypatch.setattr(srv_mod, "_do_restore_agent_intent", _fake_do_restore)

    assert (await srv_mod.get_agent_flags())["intent_restore_finished"] is False
    await srv_mod._maybe_restore_agent_intent()
    assert seen_during_replay == {"finished": False, "served": False}
    assert (await srv_mod.get_agent_flags())["intent_restore_finished"] is True


@pytest.mark.asyncio
async def test_restore_finished_flag_waits_for_background_replay_tasks(
    agent_state_isolation, isolated_intent_store: Path, monkeypatch: pytest.MonkeyPatch
):
    """The keyboard-and-mouse / browser and user-plugin replays run as background tasks that can
    still write flags after ``_do_restore_agent_intent`` returns; the flag must
    stay False until they end (even when one of them raises)."""
    from app.agent_server import api_routes as srv_mod
    srv_mod._reset_intent_restore_for_testing()

    release = asyncio.Event()

    async def _slow_replay_write():
        await release.wait()
        raise RuntimeError("replay failed")

    async def _fake_do_restore():
        srv_mod._intent_restore_background_tasks.append(asyncio.create_task(_slow_replay_write()))

    monkeypatch.setattr(srv_mod, "_do_restore_agent_intent", _fake_do_restore)

    await srv_mod._maybe_restore_agent_intent()
    await asyncio.sleep(0)
    assert (await srv_mod.get_agent_flags())["intent_restore_finished"] is False

    release.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert (await srv_mod.get_agent_flags())["intent_restore_finished"] is True


@pytest.fixture
def model_clients(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Every chat client built for a model, recorded instead of built: a restore asks the agent model nothing."""
    built: list[dict] = []

    def record(**options):
        built.append(options)
        return SimpleNamespace()

    async def record_async(**options):
        return record(**options)

    monkeypatch.setattr("utils.llm_client.create_chat_llm", record)
    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", record_async)
    return built


@pytest.mark.asyncio
async def test_restore_puts_the_switches_back_without_asking_the_model_and_keeps_intent(
    agent_state_isolation, isolated_intent_store: Path, monkeypatch: pytest.MonkeyPatch, model_clients
):
    """The switches the user left on come back through the same path a manual
    toggle takes; the agent model is sent nothing first, and the intent file
    is not written (``_persist_intent`` False)."""
    from app import agent_runtime_intent as ari
    from app.agent_server import api_routes as srv_mod

    ari.set_intent("computer_use_enabled", True)
    ari.set_intent("browser_use_enabled", True)
    # Not a Wayland session: that one asks for the screen to be shared again
    # instead of switching the flag back on (covered below).
    monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    srv_mod.Modules.analyzer_enabled = True
    srv_mod.Modules.agent_flags.update(computer_use_enabled=False, browser_use_enabled=False)
    # Whatever the restore writes of the intent is seen here: it is to write none.
    written: list = []
    monkeypatch.setattr(ari, "set_intent", lambda *args, **kwargs: written.append(args))

    with patch.object(srv_mod, "_check_agent_api_gate", return_value={"ready": True, "reasons": [], "is_free_version": False}):
        await srv_mod._restore_tool_flags({"computer_use_enabled": True, "browser_use_enabled": True})

    assert srv_mod.Modules.agent_flags["computer_use_enabled"] is True
    assert srv_mod.Modules.agent_flags["browser_use_enabled"] is True
    assert srv_mod.Modules.capability_cache["computer_use"] == {"ready": True, "reason": ""}
    assert srv_mod.Modules.capability_cache["browser_use"] == {"ready": True, "reason": ""}
    assert ari.get_intent("computer_use_enabled") is True
    assert ari.get_intent("browser_use_enabled") is True
    assert written == []
    assert model_clients == []


@pytest.mark.asyncio
async def test_a_switch_that_cannot_come_back_at_start_says_why_and_keeps_the_intent(
    agent_state_isolation, isolated_intent_store: Path, monkeypatch: pytest.MonkeyPatch, model_clients
):
    """No browser on this computer now: the browser switch stays off for this
    run and says why, and the user's choice is kept for a later start. (A
    failed probe used to clear it for good.)"""
    from app import agent_runtime_intent as ari
    from app.agent_server import api_routes as srv_mod

    ari.set_intent("browser_use_enabled", True)
    monkeypatch.setattr("app.agent_server.capabilities._browser_dependency_status", lambda: (False, "AGENT_BROWSER_NOT_FOUND"))
    srv_mod.Modules.analyzer_enabled = True
    written: list = []
    monkeypatch.setattr(ari, "set_intent", lambda *args, **kwargs: written.append(args))

    with patch.object(srv_mod, "_check_agent_api_gate", return_value={"ready": True, "reasons": [], "is_free_version": False}):
        await srv_mod._restore_tool_flags({"browser_use_enabled": True})

    assert srv_mod.Modules.agent_flags["browser_use_enabled"] is False
    assert json.loads(srv_mod.Modules.notification) == {
        "code": "AGENT_BU_UNAVAILABLE",
        "details": {"reason_code": "AGENT_BROWSER_NOT_FOUND"},
    }
    assert ari.get_intent("browser_use_enabled") is True
    assert written == []
    assert model_clients == []


@pytest.mark.asyncio
async def test_wayland_restore_requires_fresh_screen_authorization(
    agent_state_isolation, isolated_intent_store: Path, monkeypatch: pytest.MonkeyPatch
):
    from app import agent_runtime_intent as ari
    from app.agent_server import api_routes as srv_mod

    monkeypatch.setattr(srv_mod.sys, "platform", "linux")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    ari.set_intent("computer_use_enabled", True)
    srv_mod.Modules.analyzer_enabled = True

    await srv_mod._restore_tool_flags({"computer_use_enabled": True})

    assert srv_mod.Modules.agent_flags["computer_use_enabled"] is False
    assert srv_mod.Modules.capability_cache["computer_use"] == {"ready": True, "reason": ""}
    assert json.loads(srv_mod.Modules.notification)["code"] == "AGENT_SCREEN_SHARE_REQUIRED"
    assert ari.get_intent("computer_use_enabled") is True


@pytest.mark.asyncio
async def test_wayland_restore_keeps_unavailable_computer_use_disabled(
    agent_state_isolation, isolated_intent_store: Path, monkeypatch: pytest.MonkeyPatch, desktop
):
    from app.agent_server import api_routes as srv_mod

    monkeypatch.setattr(srv_mod.sys, "platform", "linux")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    srv_mod.Modules.analyzer_enabled = True
    # The model is set up; it is input that cannot be sent on this display.
    desktop.input_ready = (False, "AGENT_PYAUTOGUI_DISPLAY_UNAVAILABLE")

    await srv_mod._restore_tool_flags({"computer_use_enabled": True})

    assert srv_mod.Modules.capability_cache["computer_use"] == {
        "ready": False,
        "reason": "AGENT_PYAUTOGUI_DISPLAY_UNAVAILABLE",
    }
    assert srv_mod.Modules.agent_flags["computer_use_enabled"] is False
    assert srv_mod.Modules.notification is None


@pytest.mark.asyncio
async def test_restore_skipped_when_master_intent_off(
    agent_state_isolation, isolated_intent_store: Path, monkeypatch: pytest.MonkeyPatch
):
    """Per Codex P1: if persisted intent has ``analyzer_enabled=False`` but
    sub flags True (a legitimate state now that master OFF preserves sub
    intent), restore must NOT spin up plugin lifecycle / LLM probe — master
    is the runtime gate. Sub-flag intents stay in the file untouched."""
    from app import agent_runtime_intent as ari
    from app.agent_server import api_routes as srv_mod

    ari.set_intent("analyzer_enabled", False)
    ari.set_intent("computer_use_enabled", True)
    ari.set_intent("browser_use_enabled", True)
    ari.set_intent("user_plugin_enabled", True)

    # If any of these get called, the master-gate skip was missed.
    agent_command_calls = []
    set_flags_calls = []
    llm_dependent_calls = []
    user_plugin_calls = []

    async def _fake_agent_command(payload):
        agent_command_calls.append(payload)
        return {"success": True}

    async def _fake_set_flags(payload):
        set_flags_calls.append(payload)
        return {"success": True}

    async def _fake_llm_dependent(intent):
        llm_dependent_calls.append(intent)

    async def _fake_user_plugin():
        user_plugin_calls.append(True)

    monkeypatch.setattr(srv_mod, "agent_command", _fake_agent_command)
    monkeypatch.setattr(srv_mod, "set_agent_flags", _fake_set_flags)
    monkeypatch.setattr(srv_mod, "_restore_tool_flags", _fake_llm_dependent)
    monkeypatch.setattr(srv_mod, "_restore_user_plugin", _fake_user_plugin)

    await srv_mod._do_restore_agent_intent()

    # Nothing should fire when master intent is False
    assert agent_command_calls == []
    assert set_flags_calls == []
    assert llm_dependent_calls == []
    assert user_plugin_calls == []

    # Sub-flag intents untouched — they stay so next master ON re-activates
    assert ari.get_intent("computer_use_enabled") is True
    assert ari.get_intent("browser_use_enabled") is True
    assert ari.get_intent("user_plugin_enabled") is True
    assert ari.get_intent("analyzer_enabled") is False


@pytest.mark.asyncio
async def test_restore_skipped_when_master_intent_never_set(
    agent_state_isolation, isolated_intent_store: Path, monkeypatch: pytest.MonkeyPatch
):
    """When master intent is None (never toggled), default-deny: don't spin
    up sub components. User can turn master on explicitly to activate them."""
    from app import agent_runtime_intent as ari
    from app.agent_server import api_routes as srv_mod

    # Master intent NOT set; sub flags set.
    ari.set_intent("user_plugin_enabled", True)
    assert ari.get_intent("analyzer_enabled") is None

    user_plugin_calls = []

    async def _fake_user_plugin():
        user_plugin_calls.append(True)

    monkeypatch.setattr(srv_mod, "_restore_user_plugin", _fake_user_plugin)

    await srv_mod._do_restore_agent_intent()
    assert user_plugin_calls == []


@pytest.mark.asyncio
async def test_restore_proceeds_when_master_intent_on(
    agent_state_isolation, isolated_intent_store: Path, monkeypatch: pytest.MonkeyPatch
):
    """Sanity counter-test: master=True + user_plugin=True must trigger
    user_plugin restore. (Pairs with the master-OFF skip test above.)"""
    from app import agent_runtime_intent as ari
    from app.agent_server import api_routes as srv_mod

    ari.set_intent("analyzer_enabled", True)
    ari.set_intent("user_plugin_enabled", True)

    user_plugin_calls = []

    async def _fake_agent_command(payload):
        return {"success": True}

    async def _fake_user_plugin():
        user_plugin_calls.append(True)

    monkeypatch.setattr(srv_mod, "agent_command", _fake_agent_command)
    monkeypatch.setattr(srv_mod, "_restore_user_plugin", _fake_user_plugin)

    await srv_mod._do_restore_agent_intent()
    # Give the parallel task a tick to schedule
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert user_plugin_calls == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize(("kept", "plugins_on"), [(False, False), (None, True), (True, True)])
async def test_a_restore_at_start_leaves_plugins_the_user_switched_off_as_they_are(
    agent_state_isolation, isolated_intent_store: Path, kept, plugins_on
):
    """Replaying the switch at start is not the user switching it on.

    Plugins the user switched off by their own switch stay off; where
    nothing was kept of that switch, they come on with the one for all.
    """
    srv = agent_state_isolation
    import app.agent_runtime_intent as ari

    ari.set_intent("analyzer_enabled", True)
    if kept is not None:
        ari.set_intent("user_plugin_enabled", kept)
    before = set(srv.Modules._persistent_tasks)
    with patch.object(
        srv, "_check_agent_api_gate", return_value={"ready": True, "reasons": [], "is_free_version": False},
    ):
        answer = await srv.agent_command({"command": "set_agent_enabled", "enabled": True, "_persist_intent": False})
    # Whatever it started (nothing, where the plugins stay off).
    await asyncio.gather(*(set(srv.Modules._persistent_tasks) - before))

    assert answer["success"] is True and srv.Modules.analyzer_enabled is True
    assert bool(srv.Modules.agent_flags.get("user_plugin_enabled")) is plugins_on
    # What was kept is as it was.
    assert ari.get_intent("user_plugin_enabled") is kept


@pytest.mark.asyncio
async def test_get_agent_flags_serves_saved_intent(
    agent_state_isolation, isolated_intent_store: Path
):
    """GET /agent/flags serves the saved switch intents so the page can tell a
    switch the user turned off (intent False) from one the backend put off after
    a failed start (intent unchanged)."""
    from app import agent_runtime_intent as ari
    from app.agent_server import api_routes as srv_mod

    assert (await srv_mod.get_agent_flags())["intent"] == {}
    ari.set_intent("analyzer_enabled", True)
    ari.set_intent("user_plugin_enabled", False)
    served = (await srv_mod.get_agent_flags())["intent"]
    assert served == {"analyzer_enabled": True, "user_plugin_enabled": False}
    served["user_plugin_enabled"] = True
    assert ari.get_intent("user_plugin_enabled") is False, "served intent must be a copy"


@pytest.mark.asyncio
async def test_master_saved_intent_starts_qq_restore_once(agent_state_isolation, isolated_intent_store, monkeypatch):
    from unittest.mock import AsyncMock
    srv = agent_state_isolation
    restore = AsyncMock()
    monkeypatch.setattr("app.agent_server.nekopower_mount.restore_platform_connections", restore)
    srv.Modules.analyzer_enabled = False
    payload = {"command": "set_agent_enabled", "enabled": True, "_persist_intent": False}
    await srv.agent_command(payload)
    await asyncio.sleep(0)
    restore.assert_awaited_once()
    await srv.agent_command(payload)
    await asyncio.sleep(0)
    restore.assert_awaited_once()


@pytest.mark.asyncio
async def test_master_off_notifies_platforms_before_awaiting_teardown(agent_state_isolation, monkeypatch):
    from app.agent_server import nekopower_mount

    srv = agent_state_isolation
    events = []
    srv.Modules.analyzer_enabled = True

    def notify():
        assert srv.Modules.analyzer_enabled is False
        events.append("platforms")

    async def teardown(payload):
        assert payload == {"action": "end_all"}
        assert events == ["platforms"]
        events.append("teardown")

    monkeypatch.setattr(nekopower_mount, "notify_platform_enabled_changed", notify)
    monkeypatch.setattr(srv, "admin_control", teardown)
    await srv.agent_command({"command": "set_agent_enabled", "enabled": False, "_persist_intent": False})
    assert events == ["platforms", "teardown"]


@pytest.mark.asyncio
async def test_legacy_disable_notifies_platforms_before_teardown(monkeypatch):
    from app.agent_server import api_routes, nekopower_mount

    command = api_routes.admin_control
    modules = SimpleNamespace(analyzer_enabled=True, analyzer_profile={})
    events = []
    monkeypatch.setattr(api_routes, "Modules", modules)
    monkeypatch.setattr(api_routes, "forget_turns_for_task_agents", lambda: None)

    def notify():
        assert modules.analyzer_enabled is False
        events.append("platforms")

    async def teardown(payload):
        assert payload == {"action": "end_all"}
        assert events == ["platforms"]
        events.append("teardown")

    monkeypatch.setattr(nekopower_mount, "notify_platform_enabled_changed", notify)
    monkeypatch.setattr(api_routes, "admin_control", teardown)
    result = await command({"action": "disable_analyzer"})
    assert result["analyzer_enabled"] is False
    assert events == ["platforms", "teardown"]


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["legacy", "modern"])
async def test_enable_entrypoints_share_one_platform_restore_edge(
        agent_state_isolation, isolated_intent_store, monkeypatch, first):
    from unittest.mock import AsyncMock
    from app.agent_server import nekopower_mount
    srv = agent_state_isolation
    # The isolation fixture stubs admin_control for unrelated teardown; use the
    # registered legacy endpoint to exercise its real enable implementation.
    legacy_enable = next(route.endpoint for route in srv.app.routes
                         if getattr(route, "path", None) == "/admin/control")
    restored = asyncio.Event()
    async def restore():
        assert srv.Modules.analyzer_enabled is True
        restored.set()
    restore = AsyncMock(side_effect=restore)
    monkeypatch.setattr(nekopower_mount, "restore_platform_connections", restore)
    srv.Modules.analyzer_enabled = False
    async def enable(kind):
        if kind == "legacy":
            result = await legacy_enable({"action": "enable_analyzer"})
        else:
            result = await srv.agent_command({"command": "set_agent_enabled", "enabled": True,
                                              "_persist_intent": False})
        assert result["success"]
    await enable(first)
    await asyncio.wait_for(restored.wait(), 2)
    await enable("modern" if first == "legacy" else "legacy")
    await enable(first)
    restore.assert_awaited_once()

async def test_end_all_does_not_cancel_a_newer_restore(agent_state_isolation, monkeypatch):
    from unittest.mock import AsyncMock
    from app.agent_server import api_routes, nekopower_mount
    srv = agent_state_isolation
    command = next(r.endpoint for r in srv.app.routes if getattr(r, 'path', None) == '/admin/control')
    stopping, release_stop, restoring, finish_restore = (asyncio.Event() for _ in range(4))
    async def stop(*args):
        stopping.set()
        await release_stop.wait()
        return 0
    async def restore():
        restoring.set()
        await finish_restore.wait()
    monkeypatch.setattr(api_routes, 'stop_everything', stop)
    monkeypatch.setattr(nekopower_mount, 'restore_platform_connections', restore)
    monkeypatch.setattr(api_routes, '_close_browser_at_end_all', AsyncMock())
    monkeypatch.setattr(api_routes.builtin_provider, 'browser_window_stays', lambda: False)
    monkeypatch.setattr(api_routes.builtin_provider, 'released', AsyncMock())
    srv.Modules.analyzer_enabled = False
    old = asyncio.create_task(asyncio.Event().wait())
    srv.Modules._background_tasks.add(old)
    shutdown = asyncio.create_task(command({'action': 'end_all'}))
    try:
        await asyncio.wait_for(stopping.wait(), 2)
        api_routes._enable_analyzer_with_platform_restore({})
        await asyncio.wait_for(restoring.wait(), 2)
        new = next(t for t in srv.Modules._background_tasks if t is not old)
        release_stop.set()
        await asyncio.wait_for(shutdown, 2)
        assert old.cancelled()
        assert not new.done() and new in srv.Modules._background_tasks
        finish_restore.set()
        await asyncio.wait_for(new, 2)
    finally:
        release_stop.set()
        finish_restore.set()
        await asyncio.gather(shutdown, old, return_exceptions=True)
