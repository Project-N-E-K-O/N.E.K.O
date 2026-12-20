"""Pytest plugin: give a plugin's tests the imports the running plugin has.

``check --release`` loads this module with ``-p`` wherever the plugin is kept.
Its ``vendor/`` goes on ``sys.path`` the way the plugin process does it.

Market CI copies the plugin source to ``plugin/plugins/<id>`` of a N.E.K.O
checkout before it runs the plugin tests, where ``plugin.plugins.<id>`` is an
ordinary package. For a plugin kept in its own directory, that name is mapped
to the directory, without anything being written to the checkout.
"""

from __future__ import annotations

import importlib.util
import logging
import os
from pathlib import Path

from plugin.core.source_imports import (
    ensure_plugins_namespace,
    expose_plugin_vendor,
    install_source_imports,
)

PLUGIN_ID_ENV = "NEKO_PLUGIN_TEST_ID"
PLUGIN_SOURCE_ENV = "NEKO_PLUGIN_TEST_SOURCE"

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_test_helper(name: str):
    # By path: with ``import tests.x`` the name ``tests`` would be taken when
    # pytest imports a ``tests`` package of the plugin.
    spec = importlib.util.spec_from_file_location(f"_neko_check_{name}", _REPO_ROOT / "tests" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _keep_logs_out_of_user_data() -> None:
    if not (_REPO_ROOT / "tests" / "process_isolation.py").is_file():
        # The packaged CLI: no test tree, and its environment names a data root of its own.
        return
    # A shell started from the app hands its data root on, and logs go there first.
    _load_test_helper("storage_root_env_guard").clear_inherited_storage_root_env()
    _load_test_helper("process_isolation").redirect_logs()


def pytest_load_initial_conftests() -> None:
    # pytest loads conftest.py files in its own trylast implementation of
    # this hook, so the imports are in place before they import the plugin,
    # and a logger that the plugin creates on import is already redirected.
    _keep_logs_out_of_user_data()
    source = Path(os.environ[PLUGIN_SOURCE_ENV])
    plugin_id = os.environ[PLUGIN_ID_ENV]
    # Not plugin.logging_config: its first message opens log files in the user's
    # data directory. The helpers only log progress, with {} placeholders that
    # this logger would not fill in.
    logger = logging.getLogger("neko-plugin-tests")
    logger.setLevel(logging.WARNING)
    expose_plugin_vendor(source, logger)
    mounted = Path(__file__).resolve().parents[1] / "plugins" / plugin_id
    if mounted.resolve() == source.resolve():
        return
    ensure_plugins_namespace(source.parent, logger)
    install_source_imports(f"plugins.{plugin_id}", source)
