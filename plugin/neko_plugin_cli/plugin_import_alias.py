"""Pytest plugin: give a plugin's tests the imports the running plugin has.

``check --release`` loads this module with ``-p`` wherever the plugin is kept.
Its ``vendor/`` goes on ``sys.path`` the way the plugin process does it.

Market CI copies the plugin source to ``plugin/plugins/<id>`` of a N.E.K.O
checkout before it runs the plugin tests, where ``plugin.plugins.<id>`` is an
ordinary package. For a plugin kept in its own directory, that name is mapped
to the directory, without anything being written to the checkout.
"""

from __future__ import annotations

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


def pytest_load_initial_conftests() -> None:
    # pytest loads conftest.py files in its own trylast implementation of
    # this hook, so the imports are in place before they import the plugin.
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
