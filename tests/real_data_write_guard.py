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
"""Fail any test that tries to write into this machine's real N.E.K.O data.

The suite redirects, one by one, each way the product finds its data
directory (``tests/process_isolation.py``, ``tests/real_root_isolation.py``,
``tests/storage_root_env_guard.py``). Every one of those was added after a
developer found test leftovers among real data, and each covers the route that
was found: a route nobody has found yet writes silently. Measured on
2026-11-30: with the log writer redirected, a root-suite test still created
``logs/plugin_call_audit/call_audit.jsonl`` in the real tree, because the
directory was resolved by a second function that was not redirected.

This is the check that does not depend on knowing the route. It looks at the
destination instead: an audit hook
(``tests/real_data_write_guard_site/neko_real_data_write_hook.py``) refuses,
before the operating system is asked, any create / change / delete whose path
lies under a real data root, and the test during which it happened fails with
the path and the call stack. Reading is not refused.

Real data roots, worked out from the machine before anything is redirected:

- the app-data root: ``%LOCALAPPDATA%/N.E.K.O``, ``~/Library/Application
  Support/N.E.K.O``, ``$XDG_DATA_HOME/N.E.K.O`` and ``~/.local/share/N.E.K.O``;
- the Documents root (legacy runtime root, and where logs go by default): the
  Documents folder as the shell API and the registry report it on Windows,
  ``$XDG_DOCUMENTS_DIR`` on Linux, ``~/Documents`` everywhere, plus ``N.E.K.O``;
- the log fallbacks ``%APPDATA%/N.E.K.O`` and ``~/.N.E.K.O``;
- the runtime root the user picked, read from the app-data root's
  ``state/storage_policy.json``.

Not guarded: the fallbacks that live in the checkout or the temp directory
(``<checkout>/logs``, ``<cwd>/N.E.K.O``, ``<tmp>/N.E.K.O``), which hold no
user data.

Refusing is not enough to fail a test: the product treats an unwritable
directory as ordinary (log handlers swallow the error, ConfigManager moves on
to its next candidate), so the test would pass. Every refusal is therefore
recorded and judged when the setup, call and teardown phase of a test ends. A
phase that passed fails; a phase that already failed keeps its own reason and
gets the refusals as a report section. A refusal outside any test (import,
collection, a background thread a test left running) is judged with the next
phase to end and says so; what is left when the session ends turns the exit
status to "tests failed". What nobody judged by the time the process exits (a
write refused after the session ended, or a process that armed the guard and
never ran pytest, such as a probe calling ``isolate_test_process()``) is
handed to the parent process when there is one, and printed to stderr
otherwise. An xfail test still reports as xfailed.

Child processes: the pytest process puts ``tests/real_data_write_guard_site``
first on ``PYTHONPATH``; its ``sitecustomize`` arms the same hook in every
Python child, which leaves each refusal as a file the parent reads. So a child
is guarded when it inherits the environment, is given one built from
``os.environ``, or is given one from
``tests.process_isolation.child_process_env`` (which carries the guard
whatever it is based on) -- but not when the test builds an environment by
hand that replaces ``PYTHONPATH``, starts the child with ``-I`` / ``-E`` /
``-S``, puts a ``sitecustomize`` of its own ahead of the guard's, or the child
is not Python. (The guard's ``sitecustomize`` runs the next one on the path
after arming, so being first hides nobody else's.)
Writes made by native code without an audited Python call are not seen
either. ``child_process_env`` is still how a child is pointed at a temporary
root; the guard only catches the child that was not.

Registered from ``pytest_configure`` of ``tests/conftest.py``,
``plugin/tests/conftest.py`` and ``plugin/conftest.py`` as a plugin object of
its own: those conftests already take their ``pytest_runtest_*`` hooks by name
from other guards, and a second one of the same name would replace the first.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

PLUGIN_NAME = "neko-real-data-write-guard"

_CORE_NAME = "neko_real_data_write_hook"
_CORE_PATH = Path(__file__).resolve().parent / "real_data_write_guard_site" / f"{_CORE_NAME}.py"


def _load_core():
    # One module object per process whoever asks first: the sitecustomize of a
    # child (an xdist worker is one), tests/conftest.py, or plugin/conftest.py
    # loading this file off its path under another name.
    module = sys.modules.get(_CORE_NAME)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(_CORE_NAME, _CORE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[_CORE_NAME] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(_CORE_NAME, None)
        raise
    return module


core = _load_core()


def install() -> None:
    """Arm the guard in this pytest process and for its Python children. Idempotent."""
    core.install_in_pytest()


def _where(record: dict) -> str:
    if record.get("in_test_process"):
        process = f"测试进程 pid={record.get('pid')}"
    else:
        process = f"子进程 pid={record.get('pid')} argv={record.get('argv')}"
    test = record.get("test") or "不在任何测试里（导入 / 收集阶段，或某条测试留下的后台线程 / 子进程）"
    return f"{process}，线程 {record.get('thread')}，当时的测试：{test}"


def describe(headline: str, records: list[dict]) -> str:
    lines = [headline]
    for number, record in enumerate(records, 1):
        lines.append(f"  [{number}] {record.get('event')}  {record.get('path')}")
        lines.append(f"      发生在：{_where(record)}")
        lines.append("      调用栈：")
        lines.extend(f"        {line}" for line in str(record.get("stack") or "").rstrip().splitlines())
    lines.append(
        "写入已经被拦下，没有落盘。这些目录是这台机器上真实的用户数据（"
        + "；".join(core.roots())
        + "），测试只能写 tmp_path 或测试专用的临时根。"
    )
    lines.append(
        "怎么改：看调用栈里是哪个产品函数算出了这个目录。进程内的，按 tests/process_isolation.py 的做法把它"
        "改道，或者在测试里 monkeypatch 到 tmp_path；测试起的 Python 子进程，用 "
        "tests.process_isolation.child_process_env(tmp_path / \"runtime\") 给它环境。"
        "不要靠捕获这个 PermissionError 让测试通过。"
    )
    lines.append(
        "插件自己的测试：创建插件对象之前先写 "
        'monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path))，插件的数据就写到 tmp_path。'
        " / Plugin tests: run that line before creating the plugin object; its data then goes to tmp_path."
        " / プラグインのテストでは、プラグインのオブジェクトを作る前にこの行を実行してください。"
        "データは tmp_path に書かれます。"
    )
    return "\n".join(lines)


def _judge(item: pytest.Item, when: str, *, passed: bool) -> None:
    records = core.take_recorded()
    if not records:
        return
    text = describe(f"{item.nodeid} 的 {when} 阶段结束时，发现有代码试图往真实数据目录写东西：", records)
    if passed:
        pytest.fail(text, pytrace=False)
    # The phase already failed (or skipped): its own reason stays the outcome.
    item.add_report_section(when, PLUGIN_NAME, text)


def _judged(item: pytest.Item, when: str):
    try:
        result = yield
    except BaseException:
        _judge(item, when, passed=False)
        raise
    _judge(item, when, passed=True)
    return result


def _forward(records: list[dict], directory: str) -> None:
    for record in records:
        try:
            core.write_report(directory, record)
        except OSError:
            return


class RealDataWriteGuard:
    """The pytest side: judge what the hook refused, phase by phase."""

    # tryfirst + wrapper makes each of these the outermost wrapper of its
    # phase, so the judgement comes after every fixture and every other guard.
    # New-style wrappers: one that raises after the yield is what they are for
    # (an old-style hookwrapper doing so draws a pluggy warning per failure).
    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_setup(self, item: pytest.Item):
        return (yield from _judged(item, "setup"))

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_call(self, item: pytest.Item):
        return (yield from _judged(item, "call"))

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_teardown(self, item: pytest.Item):
        return (yield from _judged(item, "teardown"))

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session, exitstatus):
        # trylast: on an xdist controller the workers have shut down by now,
        # so what they forwarded is there to be read.
        records = core.take_recorded()
        if not records:
            return
        parent = core.parent_report_dir()
        if parent:
            # An xdist worker, or a pytest a test started: its exit status is
            # not what decides the run, so hand the records to the parent.
            _forward(records, parent)
        if session.exitstatus in (pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
        text = describe("测试会话结束时，还有没算到任何一条测试头上的、往真实数据目录写的尝试：", records)
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line(text, red=True)
        else:
            print(text)


def register(config: pytest.Config) -> None:
    """Register the guard's hooks once per pytest session, whichever conftest gets here first."""
    if config.pluginmanager.has_plugin(PLUGIN_NAME):
        return
    install()
    config.pluginmanager.register(RealDataWriteGuard(), PLUGIN_NAME)
    dropped = core.dropped_roots()
    if dropped:
        config.issue_config_time_warning(
            pytest.PytestConfigWarning(
                "这些真实数据目录没有被保护：检出目录、临时目录、解释器或当前目录就在它们里面，"
                f"拦它们会把测试自己的文件也拦掉：{list(dropped)}。把检出挪到别处再跑，守卫才管得到。"
            ),
            stacklevel=2,
        )
