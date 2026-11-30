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
"""The pytest process neither reports usage nor reaches the real runtime root.

See tests/process_isolation.py. plugin/tests has its own copy of the in-suite
checks (plugin/tests/unit/test_suite_isolation.py) because it is a separate
rootdir with its own conftest.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests import process_isolation
from tests.telemetry_capture import exit_flush_requests

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]


def test_isolation_ran_before_any_product_module_was_imported():
    # None = conftest never called it; a non-empty tuple = it ran after some
    # module had already built its ConfigManager / logger / tracker.
    assert process_isolation.PRODUCT_MODULES_BEFORE_ISOLATION == ()


def test_the_process_exit_flush_reports_nothing_by_default(monkeypatch):
    assert exit_flush_requests(monkeypatch) == []


def test_a_telemetry_test_can_still_opt_in_against_a_local_collector(monkeypatch):
    from utils.token_tracker import reporting

    monkeypatch.setattr(reporting, "_DO_NOT_TRACK", False)

    assert exit_flush_requests(monkeypatch) == ["/api/v1/telemetry"]


_PROBE = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
from tests import process_isolation
process_isolation.isolate_test_process()

from utils.config_manager import ConfigManager
from utils.logger_config import RobustLoggerConfig
from utils.logging_layout import resolve_log_directory
from utils.token_tracker import reporting
from tests import real_root_isolation
import neko_real_data_write_hook

print(json.dumps({
    "real_data_write_guard": [neko_real_data_write_hook._hook_added, neko_real_data_write_hook._in_pytest],
    "product_modules_before": list(process_isolation.PRODUCT_MODULES_BEFORE_ISOLATION),
    "do_not_track": reporting._DO_NOT_TRACK,
    "selected_env": os.environ.get("NEKO_STORAGE_SELECTED_ROOT"),
    "anchor_env": os.environ.get("NEKO_STORAGE_ANCHOR_ROOT"),
    "app_docs_dir": str(ConfigManager("N.E.K.O").app_docs_dir),
    "stand_in": str(real_root_isolation.isolated_app_data_root()),
    "log_documents": str(RobustLoggerConfig._get_documents_directory(None)),
    "log_dir_without_writer": str(resolve_log_directory(log_subdir="plugin_call_audit")),
    "test_log_root": str(process_isolation.TEST_LOG_ROOT),
}))
"""


def test_a_fresh_interpreter_inheriting_a_real_root_and_no_opt_out_is_isolated(tmp_path):
    # What a shell started from the app looks like: the launcher's layout
    # variables are set and nothing opts out of telemetry. In-suite checks
    # cannot see this because the suite's own process was isolated already.
    inherited_root = tmp_path / "inherited-real-root"
    env = dict(os.environ)
    env.pop("NEKO_DO_NOT_TRACK", None)
    env.pop("DO_NOT_TRACK", None)
    env["NEKO_STORAGE_SELECTED_ROOT"] = str(inherited_root)
    env["NEKO_STORAGE_ANCHOR_ROOT"] = str(inherited_root)

    result = subprocess.run(
        [sys.executable, "-c", _PROBE, str(_REPO_ROOT)],
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout.strip().splitlines()[-1])

    assert seen["product_modules_before"] == []
    # Armed by isolate_test_process itself (no conftest runs in this child), as a
    # test process: its refusals are judged, not only handed to a parent.
    assert seen["real_data_write_guard"] == [True, True]
    assert seen["do_not_track"] is True
    assert seen["selected_env"] is None
    assert seen["anchor_env"] is None
    assert Path(seen["app_docs_dir"]).is_relative_to(Path(seen["stand_in"]))
    assert seen["log_documents"] == seen["test_log_root"]
    assert Path(seen["log_dir_without_writer"]).is_relative_to(Path(seen["test_log_root"]))
    assert not inherited_root.exists()


_MUTATION_REPLAY_PROBE = """
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("check_session_handoff_mutations", sys.argv[1])
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

import pytest
pytest.main = lambda *args, **kwargs: pytest.ExitCode.OK  # the replay itself is not what is looked at
script.run_mutant("runtime_fence")

from tests import process_isolation
print(json.dumps({
    "product_modules_before": process_isolation.PRODUCT_MODULES_BEFORE_ISOLATION,
    "core_loaded": "main_logic.core.tts_runtime" in sys.modules,
}))
"""


def test_the_handoff_mutation_replay_isolates_before_it_imports_the_product(tmp_path):
    # scripts/check_session_handoff_mutations.py imports main_logic.core in each
    # child and only then calls pytest.main(), which is when conftest would
    # isolate. Without a call of its own the loggers built by those imports sit
    # in the real log directory (found there on 2026-11-30). The child gets a
    # redirected environment here, so nothing real is written either way.
    result = subprocess.run(
        [sys.executable, "-c", _MUTATION_REPLAY_PROBE, str(_REPO_ROOT / "scripts" / "check_session_handoff_mutations.py")],
        cwd=str(_REPO_ROOT),
        env=process_isolation.child_process_env(tmp_path / "runtime"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout.strip().splitlines()[-1])

    assert seen["core_loaded"] is True
    # None = it never isolated; a non-empty list = it isolated after importing.
    assert seen["product_modules_before"] == []


def test_a_log_directory_resolved_without_a_writer_is_under_the_test_root():
    # Whoever asks where logs are while no writer is attached (the plugin call
    # audit, the plugin log readers) gets the same redirect as the writer. The
    # audit opens its files there, so the real Documents tree is written
    # otherwise. (The root suite carries no selected-root variable, see
    # tests/storage_root_env_guard.py, so the Documents fallback is what answers.)
    from utils.logging_layout import resolve_log_directory

    root = process_isolation.TEST_LOG_ROOT
    assert root is not None
    assert resolve_log_directory().is_relative_to(root)
    assert resolve_log_directory(log_subdir="plugin_call_audit").is_relative_to(root)
    # What it checks of its arguments is unchanged.
    with pytest.raises(ValueError):
        resolve_log_directory(log_subdir="../escape")


def test_a_log_directory_resolved_without_a_writer_stays_under_the_test_root_when_nothing_is_usable(monkeypatch):
    # The candidates after the Documents fallback (application directory, system
    # data directory, home, temp) are the real machine's: with no candidate
    # usable the answer is still the one under the test root.
    from utils import logging_layout

    monkeypatch.setattr(logging_layout, "_can_use", lambda directory: False)

    resolved = logging_layout.resolve_log_directory(log_subdir="plugin_call_audit")

    assert resolved.is_relative_to(process_isolation.TEST_LOG_ROOT)


_CHILD_PROBE = """
import json, sys
sys.path.insert(0, sys.argv[1])
from utils.logging_layout import resolve_log_directory  # pure: resolves, writes nothing
from utils.token_tracker import reporting
print(json.dumps({"log_dir": str(resolve_log_directory()), "do_not_track": reporting._DO_NOT_TRACK}))
"""


def test_a_child_process_given_child_process_env_logs_under_the_test_root(tmp_path):
    # Children run no conftest; without this environment a child that imports
    # a product module logs into the real Documents/N.E.K.O/logs.
    root = tmp_path / "child-runtime-root"
    base = dict(os.environ)
    base.pop("NEKO_DO_NOT_TRACK", None)
    base.pop("DO_NOT_TRACK", None)

    result = subprocess.run(
        [sys.executable, "-c", _CHILD_PROBE, str(_REPO_ROOT)],
        cwd=str(_REPO_ROOT),
        env=process_isolation.child_process_env(root, base),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout.strip().splitlines()[-1])

    assert Path(seen["log_dir"]).is_relative_to(root)
    assert seen["do_not_track"] is True
    for key in ("NEKO_STORAGE_SELECTED_ROOT", "NEKO_STORAGE_ANCHOR_ROOT"):
        assert key not in os.environ, "child_process_env must not touch the test process"
