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
"""The plugin suite neither reports usage nor reaches the real runtime root.

plugin/tests is its own rootdir, so tests/conftest.py never runs here; its
conftest calls the same tests/process_isolation.py. The helper itself is
covered in tests/unit/test_pytest_process_isolation.py; these check that this
conftest wires it in, and early enough.
"""

import os

import pytest

from tests import process_isolation, real_data_write_guard, real_root_isolation, storage_root_env_guard
from tests.telemetry_capture import exit_flush_requests

pytestmark = pytest.mark.plugin_unit


def test_isolation_ran_before_any_product_module_was_imported():
    # Collecting this suite builds the ConfigManager singleton (and runs its
    # migration) through conftest's own imports, so "installed somewhere in
    # conftest" is not enough: it has to precede all of them.
    assert process_isolation.PRODUCT_MODULES_BEFORE_ISOLATION == ()


def test_the_process_exit_flush_reports_nothing_by_default(monkeypatch):
    assert exit_flush_requests(monkeypatch) == []


def test_no_config_manager_can_reach_a_real_documents_tree():
    from utils.config_manager import ConfigManager

    config_manager = ConfigManager("N.E.K.O")

    assert config_manager._get_standard_data_directory_candidates() == [
        real_root_isolation.isolated_app_data_root()
    ]
    assert config_manager._get_legacy_storage_candidates() == []
    assert config_manager._get_legacy_document_candidates() == []
    assert config_manager.get_legacy_app_root_candidates() == []


def test_logs_do_not_fall_back_to_the_real_documents_tree():
    from utils.logger_config import RobustLoggerConfig

    assert RobustLoggerConfig._get_documents_directory(None) == process_isolation.TEST_LOG_ROOT


def test_a_log_directory_resolved_without_a_writer_does_not_fall_back_to_the_real_documents_tree(monkeypatch):
    # The plugin call audit and the plugin log readers resolve it this way, and the
    # audit opens its files there. Every test here runs with a selected root set
    # (conftest's autouse fixture), which answers first; without it the Documents
    # fallback must still be the test root.
    from utils.logging_layout import resolve_log_directory

    monkeypatch.delenv("NEKO_STORAGE_SELECTED_ROOT", raising=False)

    assert resolve_log_directory(log_subdir="plugin_call_audit").is_relative_to(process_isolation.TEST_LOG_ROOT)


def test_plugin_conftest_alone_keeps_the_logs_of_a_plugin_out_of_the_real_tree(tmp_path, monkeypatch):
    # Plain pytest on plugin/plugins/<name>/tests: neither tests/conftest.py nor
    # plugin/tests/conftest.py runs there, only plugin/conftest.py. Without its
    # redirect the guard refuses the log file and fails the test.
    import subprocess
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[3]
    (tmp_path / "test_demo.py").write_text(
        "def test_demo():\n"
        "    from plugin.logging_config import get_logger\n\n"
        "    get_logger('demo').info('hello')\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("NEKO_STORAGE_SELECTED_ROOT", raising=False)
    command = [sys.executable, "-m", "pytest", "-c", str(repo_root / "pytest.ini"), "--rootdir", str(tmp_path)]
    command += ["--confcutdir", str(tmp_path), "-p", "plugin.conftest", str(tmp_path)]

    run = subprocess.run(command, cwd=repo_root, capture_output=True, text=True, encoding="utf-8", errors="replace")

    assert run.returncode == 0, run.stdout + run.stderr


def test_the_storage_root_env_guard_wraps_every_test(request):
    hook = request.config.pluginmanager.hook
    for name in ("pytest_runtest_setup", "pytest_runtest_teardown", "pytest_sessionstart"):
        functions = [impl.function for impl in getattr(hook, name).get_hookimpls()]
        assert getattr(storage_root_env_guard, name) in functions, name


def test_the_real_data_write_guard_judges_every_test(request):
    # Registered by this conftest's pytest_configure (tests/real_data_write_guard.py).
    plugin = request.config.pluginmanager.get_plugin(real_data_write_guard.PLUGIN_NAME)
    assert isinstance(plugin, real_data_write_guard.RealDataWriteGuard)
    hook = request.config.pluginmanager.hook
    for name in ("pytest_runtest_setup", "pytest_runtest_call", "pytest_runtest_teardown", "pytest_sessionfinish"):
        assert plugin in [impl.plugin for impl in getattr(hook, name).get_hookimpls()], name


def test_a_write_under_a_real_data_root_is_refused_here_too():
    import uuid

    core = real_data_write_guard.core
    assert core.roots()
    for root in core.roots():
        # The directory does not exist: without the guard this is FileNotFoundError, and nothing is created.
        target = os.path.join(root, f"real-data-write-guard-probe-{uuid.uuid4().hex}", "probe.txt")
        with pytest.raises(PermissionError):
            with open(target, "w", encoding="utf-8"):
                pass
    # Taken back out and checked; left in place they would fail this test.
    assert [record["event"] for record in core.take_recorded()] == ["open"] * len(core.roots())


@pytest.mark.skipif(not hasattr(os, "fork"), reason="fork exists on POSIX only")
def test_a_write_refused_in_a_forked_child_reaches_this_process():
    # Plugin processes can be forked from the test process. A fork inherits the
    # guard's state; its refusals must still arrive here to fail the test.
    import uuid

    core = real_data_write_guard.core
    target = os.path.join(core.roots()[0], f"real-data-write-guard-probe-{uuid.uuid4().hex}", "probe.txt")
    child = os.fork()
    if child == 0:
        # Never returns into pytest: whatever happens, the finally ends this copy of the process.
        code = 2
        try:
            try:
                with open(target, "w", encoding="utf-8"):
                    pass
            except PermissionError:
                code = 0
            except OSError:
                code = 1
        finally:
            os._exit(code)
    _, status = os.waitpid(child, 0)

    assert os.waitstatus_to_exitcode(status) == 0
    records = core.take_recorded()
    assert [(record["pid"], record["in_test_process"]) for record in records] == [(child, False)]
    assert records[0]["path"] == core.normalize(target)


def test_plugin_pytest_ini_does_not_hardcode_relative_basetemp():
    import configparser
    from pathlib import Path

    ini_path = Path(__file__).resolve().parents[1] / "pytest.ini"
    parser = configparser.ConfigParser()
    parser.read(ini_path, encoding="utf-8")
    addopts = parser.get("pytest", "addopts", fallback="")
    assert "--basetemp" not in addopts


def test_plugin_pytest_ini_cache_dir_has_no_parent_traversal():
    """pytest >= 9.2 rejects cache_dir paths containing `..`."""
    import configparser
    from pathlib import Path, PurePosixPath, PureWindowsPath

    ini_path = Path(__file__).resolve().parents[1] / "pytest.ini"
    parser = configparser.ConfigParser()
    parser.read(ini_path, encoding="utf-8")
    cache_dir = parser.get("pytest", "cache_dir", fallback="").strip()
    assert cache_dir, "plugin/tests/pytest.ini should configure cache_dir"
    assert ".." not in PurePosixPath(cache_dir).parts
    assert ".." not in PureWindowsPath(cache_dir).parts
