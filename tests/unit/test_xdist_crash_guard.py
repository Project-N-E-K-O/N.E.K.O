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
"""tests/xdist_crash_guard.py in a real xdist run.

Each case starts a separate pytest with two xdist workers and
``--max-worker-restart 0`` in a pytester directory whose conftest imports the
guard the same way tests/conftest.py does. A worker that dies before reporting
its collection must make the run exit 1 instead of 0 (the other worker
reported a collection) or 5 (no worker did); a run without a crash keeps 0.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

pytest_plugins = ["pytester"]
pytestmark = pytest.mark.integration_serial

REPO_ROOT = Path(__file__).resolve().parents[2]

_CONFTEST = """\
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.xdist_crash_guard import pytest_sessionfinish, pytest_testnodedown  # noqa: F401

_CRASH = {crash!r}
_WAIT_FOR = {wait_for!r}
_MARKERS = Path({markers!r})


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_node_collection_finished(node, ids):
    # Controller side: the collection of this worker has been received.
    (_MARKERS / f"collected-{{node.gateway.id}}").touch()


def pytest_collection(session):
    # Only workers get here: on the controller, xdist's own pytest_collection
    # runs first and returns True. PYTEST_XDIST_WORKER is set by xdist per worker.
    if os.environ.get("PYTEST_XDIST_WORKER") not in _CRASH:
        return
    deadline = time.monotonic() + 60
    while _WAIT_FOR and not (_MARKERS / f"collected-{{_WAIT_FOR}}").exists():
        if time.monotonic() > deadline:
            raise RuntimeError(f"{{_WAIT_FOR}} did not report its collection")
        time.sleep(0.05)
    os._exit(3)
"""

_TESTS = """\
def test_a():
    pass


def test_b():
    pass
"""


def _run(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, crash: tuple[str, ...], wait_for: str = ""):
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT))
    # Set when this test itself runs on an outer xdist worker.
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    # An ini file of its own stops the rootdir search here: CI puts --basetemp
    # inside the checkout, where the repository's pytest.ini would apply.
    pytester.makeini("[pytest]\n")
    pytester.makeconftest(_CONFTEST.format(crash=crash, wait_for=wait_for, markers=str(pytester.path)))
    pytester.makepyfile(test_guarded=_TESTS)
    # -p no:randomly / no:cacheprovider: keep the inner run independent of the
    # plugins this repository's pytest.ini configures for the outer run.
    return pytester.runpytest_subprocess(
        "-p", "xdist", "-p", "no:randomly", "-p", "no:cacheprovider",
        "-n", "2", "--max-worker-restart", "0", "-q",
    )


def test_a_worker_crash_during_collection_fails_the_run(pytester, monkeypatch):
    # gw0 dies only after the controller has received the non-empty
    # collection of gw1, so pytest alone would exit 0.
    result = _run(pytester, monkeypatch, crash=("gw0",), wait_for="gw1")
    assert result.ret == pytest.ExitCode.TESTS_FAILED, result.stdout.str()
    result.stdout.fnmatch_lines(["*xdist worker(s) gw0 crashed with --max-worker-restart 0*exit 0 is changed to 1*"])


def test_every_worker_crashing_during_collection_fails_the_run(pytester, monkeypatch):
    # No worker reports a collection, so pytest alone would exit 5.
    result = _run(pytester, monkeypatch, crash=("gw0", "gw1"))
    assert result.ret == pytest.ExitCode.TESTS_FAILED, result.stdout.str()
    result.stdout.fnmatch_lines(["*crashed with --max-worker-restart 0*exit 5 is changed to 1*"])


def test_a_run_without_a_crash_keeps_exit_0(pytester, monkeypatch):
    result = _run(pytester, monkeypatch, crash=())
    assert result.ret == pytest.ExitCode.OK, result.stdout.str()
    result.assert_outcomes(passed=2)
    assert "crashed with --max-worker-restart 0" not in result.stdout.str()


def test_the_guard_is_registered_by_tests_conftest(request):
    # The runs above import the guard through their own conftest; the CI runs
    # get it only through the import in tests/conftest.py. Both hooks must be
    # registered from there, as the very functions of tests/xdist_crash_guard.py.
    from tests import xdist_crash_guard

    conftest = (REPO_ROOT / "tests" / "conftest.py").resolve()
    plugins = [
        plugin
        for plugin in request.config.pluginmanager.get_plugins()
        if Path(getattr(plugin, "__file__", "") or "").resolve() == conftest
    ]
    assert len(plugins) == 1
    assert plugins[0].pytest_testnodedown is xdist_crash_guard.pytest_testnodedown
    assert plugins[0].pytest_sessionfinish is xdist_crash_guard.pytest_sessionfinish


class _Config:
    def __init__(self):
        self.stash = pytest.Stash()
        self.pluginmanager = SimpleNamespace(get_plugin=lambda name: None)

    def getoption(self, name, default=None):
        return 0 if name == "maxworkerrestart" else default


def test_a_crash_is_not_carried_into_the_next_session():
    # Two pytest runs in one process (pytester in-process, pytest.main) have
    # two configs; a worker crash in the first must not fail the second.
    from tests import xdist_crash_guard

    first, second = _Config(), _Config()
    xdist_crash_guard.pytest_testnodedown(SimpleNamespace(config=first, gateway=SimpleNamespace(id="gw0")), error="down")
    later = SimpleNamespace(config=second, exitstatus=pytest.ExitCode.OK)
    xdist_crash_guard.pytest_sessionfinish(later, pytest.ExitCode.OK)
    assert later.exitstatus == pytest.ExitCode.OK
    crashed = SimpleNamespace(config=first, exitstatus=pytest.ExitCode.OK)
    xdist_crash_guard.pytest_sessionfinish(crashed, pytest.ExitCode.OK)
    assert crashed.exitstatus == pytest.ExitCode.TESTS_FAILED
