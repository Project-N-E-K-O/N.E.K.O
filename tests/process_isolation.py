# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""What a pytest process must do before it imports any product module.

Shared by ``tests/conftest.py`` and ``plugin/tests/conftest.py`` (two
separate rootdirs, so neither sees the other's conftest). Each calls
:func:`isolate_test_process` first thing, right after putting the repo root on
``sys.path``. Order matters for every step:

- **Telemetry opt-out.** ``utils.token_tracker`` reads ``NEKO_DO_NOT_TRACK``
  once, at import; any ``TokenTracker`` built afterwards registers an atexit
  flush that POSTs usage to the production telemetry server when the process
  exits. So the variable has to be in the environment before anything imports
  the tracker. Subprocesses the tests spawn inherit it too. Tests about
  telemetry itself patch ``reporting._DO_NOT_TRACK`` and point the URL at a
  local collector (see ``tests/telemetry_capture.py``).
- **Inherited storage-root variables.** ``NEKO_STORAGE_SELECTED_ROOT`` and its
  siblings win over every directory candidate ConfigManager has. A shell
  started from the app can hand them to pytest; if they are still set when a
  module-level ``get_config_manager()`` runs during import or collection, the
  migration chain runs against the real root. The per-test guard in
  ``tests/storage_root_env_guard.py`` starts at session start, which is after
  conftest's own imports, so they are dropped here as well.
- **Log directory.** Loggers are built at import time and default to the real
  ``Documents/N.E.K.O/logs`` (and prune old files there). The directory is
  resolved in two places, and both are redirected: by the writer
  (``RobustLoggerConfig``), and by ``utils.logging_layout.resolve_log_directory``
  for whoever asks where logs are while no writer is attached. The second is
  not read-only in effect: the plugin call audit opens its files in the
  directory it is given (measured: a root-suite test that drives the plugin
  server wrote ``logs/plugin_call_audit/call_audit.jsonl`` into the real tree).
- **ConfigManager root resolution** (``tests/real_root_isolation.py``):
  module-level singletons default to ``migrate=True``.
- **Real-data write guard** (``tests/real_data_write_guard.py``), first of all:
  the steps above each close one route to the real directories; the guard
  refuses the write itself, whatever route led there, and fails the test. It
  goes in before any product module is imported so that an import-time write
  is refused too.

Measured before this existed, with the real directories swapped for a fake
tree: collecting ``plugin/tests`` alone built the ConfigManager singleton and
wrote ``config/characters.json``, ``card_faces/`` and ``memory/`` into the
"real" root and memory-server logs into ``Documents/N.E.K.O/logs``.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

TELEMETRY_OPT_OUT_ENV = "NEKO_DO_NOT_TRACK"

_REPO_ROOT = Path(__file__).resolve().parents[1]

# None until isolate_test_process() runs; then the product modules that were
# already imported at that moment (must be empty for the isolation to count).
PRODUCT_MODULES_BEFORE_ISOLATION: tuple[str, ...] | None = None
# Storage-root variables inherited by the process and dropped before import.
STORAGE_ROOT_ENV_CLEARED_BEFORE_IMPORT: dict[str, str] = {}
TEST_LOG_ROOT: Path | None = None


def _is_product_file(path: Path) -> bool:
    if not path.is_relative_to(_REPO_ROOT):
        return False
    parts = path.relative_to(_REPO_ROOT).parts
    # Test trees (tests/, plugin/tests/, plugin/plugins/<name>/tests/) and the
    # conftest modules being executed are not product code; neither is a venv
    # that lives inside the checkout.
    if "tests" in parts[:-1] or parts[-1] == "conftest.py":
        return False
    return not any(part.startswith(".") for part in parts)


def product_modules_loaded() -> tuple[str, ...]:
    """Names of imported modules whose source lives in this checkout outside ``tests/``."""
    loaded = []
    for name, module in list(sys.modules.items()):
        file = getattr(module, "__file__", None)
        if not file:
            continue
        try:
            path = Path(file).resolve()
        except (OSError, ValueError):
            continue
        if _is_product_file(path):
            loaded.append(name)
    return tuple(sorted(loaded))


def redirect_logs() -> None:
    """Send the product's log files to a directory of this process under the temp directory.

    Also what ``plugin/conftest.py`` and ``neko-plugin check --release``
    (``plugin/neko_plugin_cli/plugin_import_alias.py``) use for the plugin-owned
    test trees, where nothing else is redirected: one log line of a plugin would
    otherwise open files in the real ``Documents/N.E.K.O/logs``. Where both run,
    the directory is the same one, as its name depends only on the process.
    """
    global TEST_LOG_ROOT
    # Override only the Documents fallback of RobustLoggerConfig._get_log_directory.
    # Its env-var branch (NEKO_STORAGE_SELECTED_ROOT) stays live so tests that
    # monkeypatch that variable still see the directory they expect.
    root = Path(tempfile.gettempdir()) / f"neko_test_logs_{os.getpid()}"
    root.mkdir(parents=True, exist_ok=True)
    TEST_LOG_ROOT = root
    from utils import logger_config

    logger_config.RobustLoggerConfig._get_documents_directory = (
        lambda self, _root=root: _root
    )

    # The same override for the resolution that runs without a writer. Replaced
    # as a whole rather than through ``documents_directory``: tests of that
    # function call it directly and expect the platform's answer. Only the
    # candidates up to the one under the test root are offered (before it comes
    # the selected root, where a test set one): with none of them usable the
    # answer is still the one under the test root, never the application
    # directory, the system data directory or the home directory.
    from utils import logging_layout

    def _resolve_log_directory(*, app_name=None, log_subdir=None, _root=root):
        offered = []
        for candidate in logging_layout.log_directory_candidates(app_name, documents=_root):
            offered.append(candidate)
            if candidate.is_relative_to(_root):
                break
        return logging_layout.select_log_directory(offered) / logging_layout.log_subdirectory(log_subdir)

    logging_layout.resolve_log_directory = _resolve_log_directory


def isolate_test_process() -> None:
    """Install every process-wide isolation step. Idempotent."""
    global PRODUCT_MODULES_BEFORE_ISOLATION
    if PRODUCT_MODULES_BEFORE_ISOLATION is not None:
        return
    PRODUCT_MODULES_BEFORE_ISOLATION = product_modules_loaded()

    # Before the redirects below and before any product import: the guard works
    # out the real directories from the machine as it is, and from here on a
    # write into them is refused and recorded (in Python children as well).
    from tests import real_data_write_guard

    real_data_write_guard.install()

    os.environ[TELEMETRY_OPT_OUT_ENV] = "1"
    # Test helpers rewrite config files directly and read them back at once;
    # the hot-path read cache would serve the old text for up to two seconds.
    # tests/unit/test_config_read_cache.py turns it back on to test it.
    os.environ.setdefault("NEKO_CONFIG_READ_CACHE", "0")

    from tests import storage_root_env_guard

    STORAGE_ROOT_ENV_CLEARED_BEFORE_IMPORT.update(
        storage_root_env_guard.clear_inherited_storage_root_env()
    )

    redirect_logs()

    from utils.config_manager import ConfigManager

    from tests import real_root_isolation

    real_root_isolation.install(ConfigManager)


def child_process_env(runtime_root: Path, base: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for a Python child process a test spawns.

    A child runs no conftest, so the only isolation it inherits is
    ``NEKO_DO_NOT_TRACK`` and the real-data write guard, which refuses the
    write and fails the test but redirects nothing; importing a product module
    there builds loggers on the real ``Documents/N.E.K.O/logs`` (measured:
    theater workshop and numeric-v2 store probes). Pointing the storage-root variables at a
    per-test directory redirects those loggers and any ConfigManager the
    child builds. Set them in the child's environment only -- the test
    process itself must not carry them (tests/storage_root_env_guard.py).

    The guard is put into the result as well, whatever ``base`` holds: a
    ``base`` built from scratch, or one with a ``PYTHONPATH`` of its own, would
    otherwise start the child without it. An environment a test builds by
    hand and does not pass through here carries the guard only if it keeps
    the inherited ``PYTHONPATH`` entry and the two ``NEKO_TEST_REAL_DATA_*``
    variables.
    """
    from utils.storage.layout import NEKO_STORAGE_ANCHOR_ROOT_ENV, NEKO_STORAGE_SELECTED_ROOT_ENV

    from tests import real_data_write_guard

    env = dict(os.environ if base is None else base)
    env[NEKO_STORAGE_SELECTED_ROOT_ENV] = str(runtime_root)
    env[NEKO_STORAGE_ANCHOR_ROOT_ENV] = str(runtime_root)
    env[TELEMETRY_OPT_OUT_ENV] = "1"
    return real_data_write_guard.core.carry_into(env)
