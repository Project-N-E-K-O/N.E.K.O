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
"""tests/real_data_write_guard.py in real pytest runs.

Each case starts a separate pytest in a pytester directory whose conftest
arms and registers the guard the way plugin/conftest.py does. The inner run is
told, through the environment a child inherits its roots from, that a stand-in
directory under tmp_path is the real data root; the tests in it try to write
there in the ways that matter (with the error swallowed, from a Python child,
in a fixture's teardown, in a test that fails anyway) and must be failed for it,
serially and on xdist workers. The pieces are covered one by one in
tests/unit/test_real_data_write_guard.py.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests import real_data_write_guard

pytest_plugins = ["pytester"]
pytestmark = pytest.mark.integration_serial

core = real_data_write_guard.core

_CONFTEST = """\
import importlib.util
import os

_spec = importlib.util.spec_from_file_location("_real_data_write_guard", {guard!r})
_guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_guard)
_guard.install()


def pytest_configure(config):
    _guard.register(config)


def pytest_sessionfinish(session):
    if os.environ.get("NEKO_GUARD_TEST_LATE_WRITE"):
        try:
            open(os.path.join({root!r}, "late.txt"), "w")
        except OSError:
            pass
"""

_TESTS = """\
import os
import subprocess
import sys

import pytest

ROOT = {root!r}


def _swallowed_write(name):
    try:
        with open(os.path.join(ROOT, name), "w") as handle:
            handle.write("from a test")
    except OSError:
        pass


def test_reads():
    with open(os.path.join(ROOT, "characters.json")) as handle:
        assert handle.read() == "user data"


def test_writes_elsewhere(tmp_path):
    (tmp_path / "scratch.txt").write_text("x")


def test_swallowed_write():
    _swallowed_write("swallowed.txt")


def test_child_write():
    code = "import sys\\ntry:\\n    open(sys.argv[1], 'w')\\nexcept OSError:\\n    pass\\n"
    subprocess.run([sys.executable, "-c", code, os.path.join(ROOT, "child.txt")], check=True)


@pytest.fixture
def writes_on_teardown():
    yield
    _swallowed_write("teardown.txt")


def test_teardown_write(writes_on_teardown):
    pass


def test_fails_on_its_own():
    _swallowed_write("failing.txt")
    assert 1 + 1 == 3
"""

_QUIET_TESTS = """\
def test_nothing_to_report():
    pass
"""


def _prepare(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, tests: str) -> Path:
    root = pytester.path / "machine" / core.APP_NAME
    root.mkdir(parents=True)
    (root / "characters.json").write_text("user data", encoding="utf-8")
    # The inner run and everything it starts take their roots from here.
    monkeypatch.setenv(core.ROOTS_ENV, core.encode_roots([core.normalize(root)]))
    # Set when this test itself runs on an outer xdist worker.
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.setenv("PYTHONUTF8", "1")
    # An ini file of its own stops the rootdir search here: CI puts --basetemp
    # inside the checkout, where the repository's pytest.ini would apply.
    pytester.makeini("[pytest]\n")
    pytester.makeconftest(_CONFTEST.format(guard=real_data_write_guard.__file__, root=str(root)))
    pytester.makepyfile(test_guarded=tests.format(root=str(root)))
    return root


def _run(pytester: pytest.Pytester, *args: str):
    # -p no:randomly / no:cacheprovider: keep the inner run independent of the
    # plugins this repository's pytest.ini configures for the outer run.
    return pytester.runpytest_subprocess("-p", "no:randomly", "-p", "no:cacheprovider", "-q", "-rA", *args)


@pytest.mark.parametrize("xdist", [(), ("-p", "xdist", "-n", "2")], ids=["serial", "xdist"])
def test_tests_that_write_into_the_real_root_fail_and_nothing_is_written(pytester, monkeypatch, xdist):
    root = _prepare(pytester, monkeypatch, _TESTS)

    result = _run(pytester, *xdist)

    out = result.stdout.str()
    assert result.ret == pytest.ExitCode.TESTS_FAILED, out
    # test_teardown_write passes its call and errors in teardown.
    result.assert_outcomes(passed=3, failed=3, errors=1)
    result.stdout.fnmatch_lines_random([
        "PASSED test_guarded.py::test_reads",
        "PASSED test_guarded.py::test_writes_elsewhere",
        "PASSED test_guarded.py::test_teardown_write",
        "FAILED test_guarded.py::test_swallowed_write*",
        "FAILED test_guarded.py::test_child_write*",
        "FAILED test_guarded.py::test_fails_on_its_own*",
        "ERROR test_guarded.py::test_teardown_write*",
    ])
    guarded = core.normalize(root)
    for name, phase in (("swallowed.txt", "call"), ("child.txt", "call"), ("teardown.txt", "teardown")):
        assert f"open  {guarded}{os.sep}{name}" in out, name
        assert f"的 {phase} 阶段结束时" in out
    assert "子进程 pid=" in out
    # The test that fails anyway keeps its own reason and carries the refusal as a section.
    assert "assert (1 + 1) == 3" in out
    assert f"Captured {real_data_write_guard.PLUGIN_NAME} call" in out
    assert f"open  {guarded}{os.sep}failing.txt" in out

    assert sorted(path.name for path in root.iterdir()) == ["characters.json"]
    assert (root / "characters.json").read_text(encoding="utf-8") == "user data"
    # Everything was judged inside the inner run; nothing is left for this test.
    assert core.take_recorded() == []


def test_a_write_refused_after_the_last_test_fails_the_session(pytester, monkeypatch):
    root = _prepare(pytester, monkeypatch, _QUIET_TESTS)
    monkeypatch.setenv("NEKO_GUARD_TEST_LATE_WRITE", "1")

    result = _run(pytester)

    out = result.stdout.str()
    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.TESTS_FAILED, out
    assert "测试会话结束时" in out
    assert f"open  {core.normalize(root / 'late.txt')}" in out
    assert sorted(path.name for path in root.iterdir()) == ["characters.json"]
    # The inner run is a child of this test's process, so it also hands the
    # record up, the way an xdist worker hands it to its controller.
    records = core.take_recorded()
    assert [record["path"] for record in records] == [core.normalize(root / "late.txt")]


def test_a_run_that_stays_out_of_the_real_root_keeps_exit_0(pytester, monkeypatch):
    _prepare(pytester, monkeypatch, _QUIET_TESTS)

    result = _run(pytester)

    assert result.ret == pytest.ExitCode.OK, result.stdout.str()
    result.assert_outcomes(passed=1)
    assert core.take_recorded() == []
