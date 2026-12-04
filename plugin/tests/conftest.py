from __future__ import annotations

# This deliberately duplicates plugin/conftest.py: plugin/tests has its own pytest.ini, and running
# `pytest plugin/tests` makes it rootdir, so confcutdir excludes the parent plugin/conftest.py.
# Running plugin/plugins/<name>/tests directly activates only the parent copy. Retain both so
# all eight test trees are guarded. Duplicate registration is harmless: the first restores and fails on drift, the second sees none.
#
# Set sys.path before any project import: these trees have different rootdirs, while the venv's
# editable .pth points to the main repository. Inserting it midway resolves early imports from the main repository and later ones
# from this copy (observed failure in main_logic.agent_event_bus).
import sys as _sys
from pathlib import Path as _Path

_REPO_ROOT = str(_Path(__file__).resolve().parents[2])
if _sys.path[:1] != [_REPO_ROOT]:
    _sys.path.insert(0, _REPO_ROOT)

# Before ANY product module is imported (this file's own imports below build the
# ConfigManager singleton during collection): telemetry opt-out, inherited storage-root
# variables dropped, logs redirected, ConfigManager root resolution pointed at a
# throwaway root. Same call as tests/conftest.py; see tests/process_isolation.py.
from tests.process_isolation import isolate_test_process as _isolate_test_process  # noqa: E402

_isolate_test_process()

# pytest discovers hooks by name in the conftest namespace, so these imports have no explicit call site;
# they are not dead code: deleting one disables that process-wide guard.
from tests.clock_guard import pytest_runtest_call  # noqa: F401,E402
# Storage-root environment guard (tests/storage_root_env_guard.py): a test that leaves
# NEKO_STORAGE_ANCHOR_ROOT / NEKO_STORAGE_CLOUDSAVE_ROOT behind (the autouse fixture below
# only resets SELECTED) would steer every later ConfigManager toward the real root.
from tests.storage_root_env_guard import (  # noqa: E402
    pytest_runtest_setup,  # noqa: F401
    pytest_runtest_teardown,  # noqa: F401
    pytest_sessionstart,  # noqa: F401
)

# xdist crash guard (tests/xdist_crash_guard.py): with --max-worker-restart 0 (Windows CI), a
# worker that crashes before reporting its collection would otherwise end the run green with no
# test run. Hooks are discovered by name; the import has no explicit call site but is not dead code.
from tests.xdist_crash_guard import (  # noqa: E402
    pytest_sessionfinish,  # noqa: F401
    pytest_testnodedown,  # noqa: F401
)

import asyncio.events as _events
import os

# Load anyio's asyncio backend now, before any test can patch asyncio. It binds
# `from asyncio import sleep` once per process, so a test that patches the
# global asyncio.sleep while the backend loads for the first time would leave
# anyio.sleep_forever() returning at once and break later TestClient WebSockets.
try:
    import anyio._backends._asyncio  # noqa: F401
except ImportError:
    # The module is private to anyio. If a release moves it, skip the preload
    # rather than fail collection of every test.
    pass
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from plugin.server.infrastructure.auth import verify_admin_code
from plugin.server.infrastructure.exceptions import register_exception_handlers
from plugin.server.routes.health import router as health_router
from plugin.server.routes.metrics import router as metrics_router
from plugin.server.routes.runs import router as runs_router



def pytest_configure(config: pytest.Config) -> None:
    # Real-data write guard (tests/real_data_write_guard.py): a test that tries to write
    # into this machine's real N.E.K.O directories fails with the path and the stack.
    # Registered as a plugin object: the pytest_runtest_* names in this conftest are taken
    # by the guards imported above, and a second hook of the same name would replace them.
    from tests import real_data_write_guard

    real_data_write_guard.register(config)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-plugin-e2e",
        action="store_true",
        default=False,
        help="run plugin e2e tests (requires browser + running UI server)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--run-plugin-e2e"):
        return

    skip_marker = pytest.mark.skip(reason="needs --run-plugin-e2e to run")
    for item in items:
        if "plugin_e2e" in item.keywords:
            item.add_marker(skip_marker)


@pytest.fixture(autouse=True)
def _isolate_plugin_runtime_root(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    from tests.storage_root_env_guard import restore_storage_root_env, snapshot_storage_root_env

    before = snapshot_storage_root_env()
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path / "runtime_data"))
    monkeypatch.delenv("NEKO_STORAGE_ANCHOR_ROOT", raising=False)
    yield
    # Starting a plugin process makes the host export its whole storage layout
    # into os.environ for the child (plugin/core/host.py:
    # _refresh_child_storage_layout_env). monkeypatch only undoes keys it saw,
    # so ANCHOR / CLOUDSAVE stayed set for the rest of the session -- and before
    # the ConfigManager singleton was isolated they named the real root.
    restore_storage_root_env(before)


@pytest.fixture(autouse=True)
def _isolate_runtime_overrides(monkeypatch: pytest.MonkeyPatch):
    """Redirect plugin runtime override persistence to an in-memory dict for tests.

    Without this, lifecycle tests could write to the real user's
    ``plugin_runtime_overrides.json`` and persist test state on the developer's
    machine.
    """
    from plugin.server.infrastructure import runtime_overrides as _ro

    fake_store: dict[str, bool] = {}

    monkeypatch.setattr(_ro, "_load_from_disk", lambda: dict(fake_store))
    monkeypatch.setattr(
        _ro,
        "_save_to_disk",
        lambda overrides: fake_store.clear() or fake_store.update(overrides),
    )
    _ro.reset_cache_for_testing()
    try:
        yield fake_store
    finally:
        _ro.reset_cache_for_testing()


@pytest.fixture(autouse=True)
def isolated_plugin_consent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Real consent, permission and report stores, isolated in a temporary directory."""
    import json
    from plugin.server.infrastructure import plugin_consent
    from plugin.server.application.plugins import (
        capability_analysis_service,
        consent_service,
    )
    from plugin.server.infrastructure.capability_reports import CapabilityReportStore

    class Manager:
        def get_runtime_config_path(self, name):
            return tmp_path / "consent" / name
        def save_json_config(self, name, data):
            path = self.get_runtime_config_path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")

    store = plugin_consent.PluginConsentStore(Manager())
    monkeypatch.setattr(plugin_consent, "consent_store", store)
    monkeypatch.setattr(consent_service, "consent_store", store)
    from plugin.server.application.plugins import permission_service
    from plugin.server.infrastructure.plugin_permissions import PluginPermissionStore

    monkeypatch.setattr(
        permission_service,
        "permission_store",
        PluginPermissionStore(
            Manager(), source_resolver=permission_service.current_source
        ),
    )
    runner = capability_analysis_service.CapabilityAnalysisService(
        CapabilityReportStore(tmp_path / "reports")
    )
    monkeypatch.setattr(capability_analysis_service, "analysis_service", runner)
    yield store
    runner.shutdown()


@pytest.fixture(autouse=True)
def _no_background_host_model_autobind(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """Keep the install hook's auto-bind thread out of unrelated tests.

    The daemon thread reads the freshly installed plugin directory; tests that
    rename or remove that directory right after install() would race it
    (Windows: WinError 5 on open handles). Tests exercising auto-bind itself
    opt out with @pytest.mark.host_model_autobind.
    """
    if request.node.get_closest_marker("host_model_autobind"):
        return
    from plugin.server.application.plugins import capability_analysis_service

    monkeypatch.setattr(
        capability_analysis_service, "_auto_bind_host_models_safe", lambda *_a, **_k: None
    )


_GIT_IDENTITY_ENV = (
    "GIT_AUTHOR_NAME",
    "GIT_AUTHOR_EMAIL",
    "GIT_AUTHOR_DATE",
    "GIT_COMMITTER_NAME",
    "GIT_COMMITTER_EMAIL",
    "GIT_COMMITTER_DATE",
)


@pytest.fixture(autouse=True)
def _isolate_git_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
):
    """Keep the developer's git identity and config out of test repos.

    Identity variables beat ``git -c user.name=...``, and a global or system
    config (signing, hooks, default branch, aliases) changes what the CLI's
    git calls see. Configuration passed through the environment
    (``GIT_CONFIG_COUNT`` with ``GIT_CONFIG_KEY_<n>`` / ``_VALUE_<n>``,
    ``GIT_CONFIG_PARAMETERS``, e.g. a ``url.*.insteadOf`` rewrite) does the
    same; the CLI forwards it on purpose, so tests must drop it here.
    Repository-locating variables exported by a git hook (``GIT_DIR``,
    ``GIT_INDEX_FILE`` ...) would point the tests' own bare git helpers at
    the outer repository. CI runners have none of these, so a test that passed
    there could fail on a developer machine.
    """
    from plugin.neko_plugin_cli.git_env import REPOSITORY_ENV_VARS

    for name in (*_GIT_IDENTITY_ENV, *REPOSITORY_ENV_VARS, "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"):
        monkeypatch.delenv(name, raising=False)
    for name in list(os.environ):
        if name.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")):
            monkeypatch.delenv(name)
    # Not under tmp_path: many tests turn tmp_path itself into the repository.
    empty_config = tmp_path_factory.getbasetemp() / "gitconfig-isolated"
    if not empty_config.exists():
        empty_config.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty_config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture(autouse=True)
def _clear_leaked_running_loop(request: pytest.FixtureRequest):
    """Temporarily clear any running event loop leaked by Playwright's greenlet
    so that sync tests see a clean ``asyncio.get_running_loop() → RuntimeError``
    environment.  Async tests are left untouched."""
    if request.node.get_closest_marker("asyncio") or getattr(
        request.node.obj, "is_coroutine", False
    ) or __import__("asyncio").iscoroutinefunction(getattr(request.node, "obj", None)):
        yield
        return
    saved = _events._get_running_loop()
    _events._set_running_loop(None)
    try:
        yield
    finally:
        _events._set_running_loop(saved)


@pytest.fixture
def plugin_test_app() -> FastAPI:
    app = FastAPI(title="plugin-test-app")
    register_exception_handlers(app)
    app.dependency_overrides[verify_admin_code] = lambda: "test-authenticated"
    app.include_router(health_router)
    app.include_router(metrics_router)
    app.include_router(runs_router)
    return app


@pytest.fixture
async def plugin_async_client(plugin_test_app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=plugin_test_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


@pytest.fixture(scope="session")
def pinned_ruff() -> None:
    """Skip a test that runs the Market CI's pinned ruff when it cannot run here.

    Probed once per session: uvx needs network to fetch the pinned version the
    first time, and without it retries until the timeout.
    """
    import shutil
    import subprocess

    from plugin.neko_plugin_cli.core.lint import RUFF_LINT_SPEC

    command = ["uvx", f"ruff=={RUFF_LINT_SPEC.version}", "--version"]
    try:
        available = shutil.which("uvx") is not None and (
            subprocess.run(command, capture_output=True, text=True, timeout=60, check=False).returncode == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        available = False
    if not available:
        pytest.skip(f"ruff {RUFF_LINT_SPEC.version} cannot be run through uvx here")
