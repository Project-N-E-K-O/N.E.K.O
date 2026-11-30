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
"""tests/real_data_write_guard.py: what is refused, what is not, and how a test fails.

Nothing here can write into the real directories even with the guard broken:
the probes aimed at a real root open a file inside a directory that does not
exist (refused by the guard, or "no such directory" without it), and every
other case runs against a stand-in root under tmp_path that is added to the
guarded roots for the test.

A test that provokes a refusal takes the record back out
(``core.take_recorded()``) and checks it; one that forgot would be failed by
the guard itself. The real pytest runs are in
tests/unit/test_real_data_write_guard_runs.py.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from tests import process_isolation, real_data_write_guard

pytestmark = pytest.mark.unit

core = real_data_write_guard.core


@pytest.fixture
def stand_in_root(tmp_path):
    """A directory guarded like a real data root for this test, holding one file of "user data"."""
    root = tmp_path / "machine" / core.APP_NAME
    (root / "memory").mkdir(parents=True)
    (root / "characters.json").write_text("user data", encoding="utf-8")
    database = sqlite3.connect(root / "memory" / "facts.db")
    database.execute("create table facts (text)")
    database.commit()
    database.close()
    before = core.roots()
    core.set_roots((*before, core.normalize(root)))
    try:
        yield root
    finally:
        core.set_roots(before)


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(root).as_posix(): (path.read_bytes() if path.is_file() else None)
        for path in sorted(root.rglob("*"))
    }


def _one_record() -> dict:
    records = core.take_recorded()
    assert len(records) == 1, records
    return records[0]


# --------------------------------------------------------------------------- wiring


def test_the_guard_is_armed_and_judges_every_phase(request):
    assert process_isolation.PRODUCT_MODULES_BEFORE_ISOLATION == ()
    assert core.roots(), "no real data root is guarded on this machine"
    plugin = request.config.pluginmanager.get_plugin(real_data_write_guard.PLUGIN_NAME)
    assert isinstance(plugin, real_data_write_guard.RealDataWriteGuard)
    hook = request.config.pluginmanager.hook
    for name in ("pytest_runtest_setup", "pytest_runtest_call", "pytest_runtest_teardown", "pytest_sessionfinish"):
        owners = [impl.plugin for impl in getattr(hook, name).get_hookimpls()]
        assert plugin in owners, name


def test_python_children_are_handed_the_roots_and_the_hook():
    assert core.decode_roots(os.environ[core.ROOTS_ENV]) == list(core.roots())
    assert Path(os.environ[core.REPORT_DIR_ENV]).is_dir()
    site_dir = Path(real_data_write_guard.__file__).resolve().parent / "real_data_write_guard_site"
    assert os.path.samefile(os.environ["PYTHONPATH"].split(os.pathsep)[0], site_dir)
    assert sorted(path.name for path in site_dir.glob("*.py")) == ["neko_real_data_write_hook.py", "sitecustomize.py"]


def test_the_roots_the_product_would_use_on_this_machine_are_guarded():
    # The product's own resolution, taken before the suite redirected it, must
    # land inside what the guard worked out by itself.
    from config import APP_NAME
    from tests import real_root_isolation
    from utils import logging_layout
    from utils.config_manager import ConfigManager

    assert core.APP_NAME == APP_NAME
    manager = ConfigManager.__new__(ConfigManager)
    parents = [logging_layout.documents_directory()]
    for name in ("_get_standard_data_directory_candidates", "_get_legacy_document_candidates"):
        parents.extend(real_root_isolation._ORIGINALS[name](manager))

    known = set(core.roots()) | set(core.dropped_roots())
    for parent in parents:
        assert core.normalize(Path(parent) / APP_NAME) in known, parent


def test_plugin_conftest_registers_the_same_guard_for_the_plugin_owned_test_trees():
    # plugin/plugins/<name>/tests pass through plugin/conftest.py only. It loads
    # the guard off its path, as a second module; the state must be the one above.
    import importlib.util

    path = Path(__file__).resolve().parents[2] / "plugin" / "conftest.py"
    spec = importlib.util.spec_from_file_location("_plugin_conftest_under_test", path)
    conftest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(conftest)

    class _PluginManager:
        def __init__(self):
            self.registered = {}

        def has_plugin(self, name):
            return name in self.registered

        def register(self, plugin, name):
            self.registered[name] = plugin

    class _Config:
        pluginmanager = _PluginManager()

        def issue_config_time_warning(self, warning, stacklevel):
            pass

    conftest.pytest_configure(_Config())
    conftest.pytest_configure(_Config())  # a second conftest reaching it registers nothing more

    registered = _Config.pluginmanager.registered
    assert list(registered) == [real_data_write_guard.PLUGIN_NAME]
    assert type(registered[real_data_write_guard.PLUGIN_NAME]).__name__ == "RealDataWriteGuard"
    assert conftest._REAL_DATA_WRITE_GUARD.core is core


# --------------------------------------------------------------------------- real roots


def test_a_write_under_each_real_root_is_refused_and_recorded(request):
    for root in core.roots():
        # The directory does not exist: without the guard this is FileNotFoundError, and nothing is created.
        target = os.path.join(root, f"real-data-write-guard-probe-{uuid.uuid4().hex}", "probe.txt")
        with pytest.raises(PermissionError) as refused:
            with open(target, "w", encoding="utf-8"):
                pass
        assert core.BLOCKED_MESSAGE in str(refused.value)

        record = _one_record()
        assert record["event"] == "open"
        assert record["path"] == core.normalize(target)
        assert record["in_test_process"] is True
        assert record["pid"] == os.getpid()
        assert request.node.name in record["test"]
        assert "test_a_write_under_each_real_root_is_refused_and_recorded" in record["stack"]
        assert "neko_real_data_write_hook" not in record["stack"]


def test_reading_under_a_real_root_is_not_refused():
    for root in core.roots():
        missing = os.path.join(root, f"real-data-write-guard-probe-{uuid.uuid4().hex}.txt")
        with pytest.raises(FileNotFoundError):
            with open(missing, encoding="utf-8"):
                pass
        assert os.path.exists(missing) is False
    assert core.take_recorded() == []


# --------------------------------------------------------------------------- what counts as a write

_WRITES = {
    "open w": lambda root, out: open(root / "new.txt", "w"),
    "open a": lambda root, out: open(root / "characters.json", "a"),
    "open r+": lambda root, out: open(root / "characters.json", "r+"),
    "open x": lambda root, out: open(root / "new.txt", "x"),
    "open wb in a subdirectory": lambda root, out: open(root / "memory" / "new.bin", "wb"),
    "Path.write_text": lambda root, out: (root / "characters.json").write_text("{}", encoding="utf-8"),
    "Path.touch": lambda root, out: (root / "new.txt").touch(),
    "os.open creating": lambda root, out: os.open(root / "new.txt", os.O_CREAT | os.O_WRONLY),
    "os.mkdir": lambda root, out: os.mkdir(root / "logs"),
    "os.makedirs": lambda root, out: os.makedirs(root / "logs" / "plugin_call_audit", exist_ok=True),
    "os.makedirs of what exists": lambda root, out: os.makedirs(root / "memory", exist_ok=True),
    "mkdir of the root itself": lambda root, out: root.mkdir(parents=True, exist_ok=True),
    "os.remove": lambda root, out: os.remove(root / "characters.json"),
    "Path.unlink": lambda root, out: (root / "characters.json").unlink(),
    "os.rmdir": lambda root, out: os.rmdir(root / "memory"),
    "os.rename out": lambda root, out: os.rename(root / "characters.json", out / "moved.json"),
    "os.replace in": lambda root, out: os.replace(out / "outside.txt", root / "characters.json"),
    "os.utime": lambda root, out: os.utime(root / "characters.json"),
    "os.chmod": lambda root, out: os.chmod(root / "characters.json", 0o400),
    "os.truncate": lambda root, out: os.truncate(root / "characters.json", 0),
    "shutil.rmtree": lambda root, out: shutil.rmtree(root),
    "shutil.copyfile in": lambda root, out: shutil.copyfile(out / "outside.txt", root / "copied.txt"),
    "shutil.move out": lambda root, out: shutil.move(str(root / "memory"), str(out / "memory")),
    "sqlite3.connect": lambda root, out: sqlite3.connect(root / "memory" / "facts.db"),
    "sqlite3.connect new": lambda root, out: sqlite3.connect(str(root / "new.db")),
    "sqlite3.connect uri": lambda root, out: sqlite3.connect((root / "memory" / "facts.db").as_uri(), uri=True),
    # What SQLite opens for writing whatever the rest of the URI looks like.
    "sqlite3.connect uri, read-only in the fragment": lambda root, out: sqlite3.connect(
        (root / "new.db").as_uri() + "?mode=rwc#mode=ro", uri=True
    ),
    "sqlite3.connect uri, read-only only in the fragment": lambda root, out: sqlite3.connect(
        (root / "new.db").as_uri() + "?cache=private#&mode=ro", uri=True
    ),
    "sqlite3.connect uri, read-only in another parameter": lambda root, out: sqlite3.connect(
        (root / "new.db").as_uri() + "?mode=rwc&xmode=ro", uri=True
    ),
    "sqlite3.connect uri, read-only only in another parameter": lambda root, out: sqlite3.connect(
        (root / "new.db").as_uri() + "?xmode=ro", uri=True
    ),
    "sqlite3.connect uri, read-only inside an encoded name": lambda root, out: sqlite3.connect(
        (root / "new.db").as_uri() + "?mode%3Dro", uri=True
    ),
    "sqlite3.connect uri, in-memory inside an encoded name": lambda root, out: sqlite3.connect(
        (root / "new.db").as_uri() + "?mode%3Dmemory", uri=True
    ),
    "sqlite3.connect uri, an encoded separator in the value": lambda root, out: sqlite3.connect(
        (root / "new.db").as_uri() + "?cache=private%26mode=ro", uri=True
    ),
    "sqlite3.connect uri, two modes": lambda root, out: sqlite3.connect(
        (root / "new.db").as_uri() + "?mode=ro&mode=rwc", uri=True
    ),
    "sqlite3.connect uri, immutable only": lambda root, out: sqlite3.connect(
        (root / "new.db").as_uri() + "?immutable=1", uri=True
    ),
    "bytes path": lambda root, out: open(os.fsencode(root / "new.txt"), "w"),
    "sqlite3.connect bytes path": lambda root, out: sqlite3.connect(os.fsencode(root / "new.db")),
    "sqlite3.connect path-like giving bytes": lambda root, out: sqlite3.connect(_BytesPath(root / "new.db")),
    "relative path": lambda root, out: _from_inside(root, lambda: open("new.txt", "w")),
    "upward path": lambda root, out: open(root / "memory" / ".." / "new.txt", "w"),
}


class _BytesPath:
    """A path object whose ``__fspath__`` answers in bytes; the standard library accepts those."""

    def __init__(self, path: Path):
        self._path = os.fsencode(path)

    def __fspath__(self) -> bytes:
        return self._path


def _from_inside(root: Path, action):
    before = os.getcwd()
    os.chdir(root)
    try:
        return action()
    finally:
        os.chdir(before)


# The standard library takes the refusal for "it is already there" and returns
# normally. Still recorded: on a machine where the directory is missing the
# same call creates it.
_REFUSED_WITHOUT_AN_ERROR = {"os.makedirs of what exists", "mkdir of the root itself"}


@pytest.mark.parametrize("name", sorted(_WRITES))
def test_a_write_under_a_guarded_root_is_refused_before_it_happens(name, stand_in_root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "outside.txt").write_text("from a test", encoding="utf-8")
    before = _tree(stand_in_root)

    try:
        _WRITES[name](stand_in_root, outside)
    except PermissionError as error:
        assert core.BLOCKED_MESSAGE in str(error)
        assert name not in _REFUSED_WITHOUT_AN_ERROR
    else:
        assert name in _REFUSED_WITHOUT_AN_ERROR, "the write was not refused"

    assert _tree(stand_in_root) == before
    assert sorted(path.name for path in outside.iterdir()) == ["outside.txt"]
    records = core.take_recorded()
    assert records, "the refusal was not recorded"
    for record in records:
        assert Path(record["path"]).is_relative_to(Path(core.normalize(stand_in_root)))
        assert record["event"] in core._EVENTS


def test_reading_under_a_guarded_root_is_not_refused(stand_in_root):
    assert (stand_in_root / "characters.json").read_text(encoding="utf-8") == "user data"
    with open(stand_in_root / "characters.json", "rb") as handle:
        assert handle.read() == b"user data"
    descriptor = os.open(stand_in_root / "characters.json", os.O_RDONLY)
    os.close(descriptor)
    assert sorted(os.listdir(stand_in_root)) == ["characters.json", "memory"]
    assert (stand_in_root / "memory").is_dir()
    os.stat(stand_in_root / "characters.json")
    shutil.copyfile(stand_in_root / "characters.json", stand_in_root.parent / "copy.json")
    for parameters in ("?mode=ro", "?cache=private&mode=ro", "?mode=ro#fragment", "?m%6Fde=r%6F"):
        database = sqlite3.connect((stand_in_root / "memory" / "facts.db").as_uri() + parameters, uri=True)
        try:
            assert database.execute("select count(*) from facts").fetchone() == (0,)
        finally:
            database.close()
    sqlite3.connect((stand_in_root / "new.db").as_uri() + "?mode=memory", uri=True).close()
    assert not (stand_in_root / "new.db").exists()

    assert core.take_recorded() == []


def test_writing_next_to_a_guarded_root_is_not_refused(stand_in_root, tmp_path):
    # Same parent, and a name that only starts like the root's.
    sibling = stand_in_root.parent / f"{core.APP_NAME}-backup"
    sibling.mkdir()
    (sibling / "characters.json").write_text("{}", encoding="utf-8")
    (stand_in_root.parent / "notes.txt").write_text("x", encoding="utf-8")
    (tmp_path / "elsewhere.txt").write_text("x", encoding="utf-8")
    os.replace(tmp_path / "elsewhere.txt", tmp_path / "renamed.txt")
    sqlite3.connect(":memory:").close()
    sqlite3.connect(tmp_path / "scratch.db").close()

    assert core.take_recorded() == []


def test_a_refusal_is_an_ordinary_unwritable_directory_to_the_caller(stand_in_root):
    # PermissionError is what the product already handles for a directory it
    # cannot write; this is why refusing alone would let the test pass.
    try:
        (stand_in_root / "logs").mkdir()
    except OSError as error:
        assert isinstance(error, PermissionError)
        assert error.errno == 13
        assert error.filename == core.normalize(stand_in_root / "logs")
    else:
        pytest.fail("the write was not refused")
    assert _one_record()["event"] == "os.mkdir"


# --------------------------------------------------------------------------- judgement


class _Item:
    nodeid = "tests/unit/test_example.py::test_example"

    def __init__(self):
        self.sections = []

    def add_report_section(self, when, key, content):
        self.sections.append((when, key, content))


def _run_phase(phase: str, during, error: BaseException | None = None) -> _Item:
    """Drive one phase wrapper by hand: ``during`` happens inside it, then it passes or raises ``error``."""
    item = _Item()
    wrapper = getattr(real_data_write_guard.RealDataWriteGuard(), f"pytest_runtest_{phase}")(item=item)
    next(wrapper)
    during()
    try:
        if error is None:
            wrapper.send(None)
        else:
            wrapper.throw(error)
    except StopIteration:
        pass
    return item


def _swallowed_write(target: Path):
    def write():
        try:
            target.write_text("x", encoding="utf-8")
        except OSError:
            pass  # what a log handler or a directory probe does with it

    return write


@pytest.mark.parametrize("phase", ["setup", "call", "teardown"])
def test_a_phase_that_passed_fails_when_a_write_was_refused_during_it(phase, stand_in_root):
    target = stand_in_root / "logs.txt"

    with pytest.raises(pytest.fail.Exception) as failure:
        _run_phase(phase, _swallowed_write(target))

    text = str(failure.value)
    assert f"{_Item.nodeid} 的 {phase} 阶段" in text
    assert f"open  {core.normalize(target)}" in text
    assert "调用栈" in text and "_swallowed_write" in text
    assert core.normalize(stand_in_root) in text
    assert "child_process_env" in text
    assert failure.value.pytrace is False
    assert core.take_recorded() == []


def test_a_phase_that_already_failed_keeps_its_own_reason(stand_in_root):
    target = stand_in_root / "logs.txt"
    own_failure = AssertionError("the test's own failure")
    item = _Item()
    wrapper = real_data_write_guard.RealDataWriteGuard().pytest_runtest_call(item=item)
    next(wrapper)
    _swallowed_write(target)()

    with pytest.raises(AssertionError) as raised:
        wrapper.throw(own_failure)

    assert raised.value is own_failure
    assert [(when, key) for when, key, _ in item.sections] == [("call", real_data_write_guard.PLUGIN_NAME)]
    assert core.normalize(target) in item.sections[0][2]
    assert core.take_recorded() == []


def test_a_phase_without_a_refused_write_is_left_alone(stand_in_root, tmp_path):
    item = _run_phase("call", _swallowed_write(tmp_path / "fine.txt"))

    assert item.sections == []
    assert (tmp_path / "fine.txt").read_text(encoding="utf-8") == "x"


def test_a_write_refused_outside_any_test_is_judged_with_the_next_phase(stand_in_root, monkeypatch):
    with monkeypatch.context() as outside_a_test:
        outside_a_test.delenv("PYTEST_CURRENT_TEST")
        _swallowed_write(stand_in_root / "import-time.txt")()

    with pytest.raises(pytest.fail.Exception) as failure:
        _run_phase("setup", lambda: None)

    assert "不在任何测试里" in str(failure.value)


def test_a_process_forked_from_the_test_process_reports_through_the_directory(stand_in_root, monkeypatch):
    # A fork inherits this module's state, "I am the pytest process" included,
    # and what it appends to the in-memory list stays in its own copy. Seen
    # from the hook, a fork is: same state, another pid.
    with monkeypatch.context() as forked:
        forked.setattr(core, "_pytest_pid", os.getpid() + 1)
        _swallowed_write(stand_in_root / "forked.txt")()

    assert core._recorded == []
    record = _one_record()  # read back from the report directory
    assert record["path"] == core.normalize(stand_in_root / "forked.txt")
    assert record["in_test_process"] is False


# --------------------------------------------------------------------------- children

_CHILD_WRITE = """
import os, sys
for target in sys.argv[1:]:
    try:
        open(target, "w").close()
    except PermissionError:
        print("refused", os.getpid())
    except FileNotFoundError:
        print("not guarded", os.getpid())
    else:
        print("written", os.getpid())
"""


def _child_output(code: str, *args: str, env: dict[str, str], cwd: Path) -> str:
    result = subprocess.run(
        [sys.executable, "-c", code, *args],
        cwd=str(cwd), env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _child(code: str, *args: str, env: dict[str, str], cwd: Path) -> list[str]:
    """The words the child printed (verdicts and pids; never a path, which may hold spaces)."""
    return _child_output(code, *args, env=env, cwd=cwd).split()


def test_a_python_child_is_refused_and_tells_the_test_process(request, stand_in_root, tmp_path):
    # The child's roots are the ones in its environment, so the stand-in goes there.
    env = dict(os.environ)
    env[core.ROOTS_ENV] = core.encode_roots([core.normalize(stand_in_root)])
    target = stand_in_root / "child.txt"

    verdict, pid = _child(_CHILD_WRITE, str(target), env=env, cwd=tmp_path)

    assert verdict == "refused"
    assert not target.exists()
    record = _one_record()
    assert record["event"] == "open"
    assert record["path"] == core.normalize(target)
    assert record["in_test_process"] is False
    assert record["pid"] == int(pid) != os.getpid()
    assert request.node.name in record["test"]
    assert "子进程" in real_data_write_guard.describe("x", [record])


def test_a_python_child_that_inherits_the_environment_guards_the_real_roots(tmp_path):
    # Directories that do not exist: "not guarded" instead of a file when the hook is missing.
    targets = [
        os.path.join(root, f"real-data-write-guard-probe-{uuid.uuid4().hex}", "probe.txt") for root in core.roots()
    ]

    printed = _child(_CHILD_WRITE, *targets, env=dict(os.environ), cwd=tmp_path)

    assert printed[0::2] == ["refused"] * len(targets)
    records = core.take_recorded()
    assert sorted(record["path"] for record in records) == sorted(core.normalize(target) for target in targets)
    assert all(record["in_test_process"] is False for record in records)


def test_a_child_given_child_process_env_is_still_guarded(stand_in_root, tmp_path):
    env = process_isolation.child_process_env(tmp_path / "runtime")
    env[core.ROOTS_ENV] = core.encode_roots([core.normalize(stand_in_root)])

    verdict, _ = _child(_CHILD_WRITE, str(stand_in_root / "child.txt"), env=env, cwd=tmp_path)

    assert verdict == "refused"
    assert _one_record()["in_test_process"] is False


# Imports nothing itself, so whatever the hook pulled in shows.
def test_child_process_env_carries_the_guard_whatever_the_base_holds(stand_in_root, tmp_path):
    # A caller's own PYTHONPATH used to replace the entry that arms the child.
    site_dir = Path(real_data_write_guard.__file__).resolve().parent / "real_data_write_guard_site"
    own_path = dict(os.environ, PYTHONPATH=str(tmp_path))
    from_scratch = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME") if key in os.environ}

    for base in (own_path, from_scratch):
        before = dict(base)
        env = process_isolation.child_process_env(tmp_path / "runtime", base)

        assert base == before  # the caller's mapping is left as it was
        assert core.decode_roots(env[core.ROOTS_ENV]) == list(core.roots())
        assert env[core.REPORT_DIR_ENV] == os.environ[core.REPORT_DIR_ENV]
        entries = env["PYTHONPATH"].split(os.pathsep)
        assert os.path.samefile(entries[0], site_dir)
        assert entries[1:] == (base["PYTHONPATH"].split(os.pathsep) if base.get("PYTHONPATH") else [])
        assert not any(os.path.samefile(entry, site_dir) for entry in entries[1:] if os.path.exists(entry))

    env = process_isolation.child_process_env(tmp_path / "runtime", own_path)
    env[core.ROOTS_ENV] = core.encode_roots([core.normalize(stand_in_root)])
    verdict, _ = _child(_CHILD_WRITE, str(stand_in_root / "child.txt"), env=env, cwd=tmp_path)

    assert verdict == "refused"
    assert _one_record()["in_test_process"] is False


_CHILD_WRITE_AND_MARKER = _CHILD_WRITE + """
import sitecustomize
print("marker", os.environ.get("NEKO_TEST_OTHER_SITECUSTOMIZE"))
print(os.path.basename(os.path.dirname(sitecustomize.__file__)))
"""


def test_a_sitecustomize_of_the_callers_runs_as_well_as_the_guards(stand_in_root, tmp_path):
    # Python imports one sitecustomize. The guard's goes first and then runs
    # the next one, so a test that gives its child one keeps it and the child
    # is guarded: wherever the caller put the guard's directory, or left it out.
    site_dir = str(Path(real_data_write_guard.__file__).resolve().parent / "real_data_write_guard_site")
    theirs = tmp_path / "their-site"
    theirs.mkdir()
    (theirs / "sitecustomize.py").write_text(
        "import os, sys\n"
        "assert sys.modules[__name__].__file__ == __file__  # it is the module of that name while it runs\n"
        "os.environ['NEKO_TEST_OTHER_SITECUSTOMIZE'] = __name__ + ':' + os.path.basename(os.path.dirname(__file__))\n",
        encoding="utf-8",
    )
    target = stand_in_root / "child.txt"

    for python_path in (str(theirs), os.pathsep.join([str(theirs), site_dir]), os.pathsep.join([site_dir, str(theirs)])):
        env = process_isolation.child_process_env(tmp_path / "runtime", dict(os.environ, PYTHONPATH=python_path))
        first, *rest = env["PYTHONPATH"].split(os.pathsep)
        assert os.path.samefile(first, site_dir) and rest == [str(theirs)], python_path
        env[core.ROOTS_ENV] = core.encode_roots([core.normalize(stand_in_root)])

        printed = _child(_CHILD_WRITE_AND_MARKER, str(target), env=env, cwd=tmp_path)

        assert printed[0] == "refused", python_path
        # Theirs ran, and is what the name gives afterwards.
        assert printed[2:] == ["marker", "sitecustomize:their-site", "their-site"], python_path
        assert not target.exists()
        assert _one_record()["path"] == core.normalize(target)


def test_an_empty_python_path_entry_still_means_the_working_directory_of_the_child(stand_in_root, tmp_path):
    # "helpers:" ends in an empty component, which Python reads as the child's
    # working directory. It is kept, so a sitecustomize the caller left there
    # still runs, after the guard's.
    site_dir = str(Path(real_data_write_guard.__file__).resolve().parent / "real_data_write_guard_site")
    helpers = tmp_path / "helpers"
    helpers.mkdir()
    theirs = tmp_path / "their-site"
    theirs.mkdir()
    (theirs / "sitecustomize.py").write_text(
        "import os\nos.environ['NEKO_TEST_OTHER_SITECUSTOMIZE'] = __name__ + ':' + os.path.basename(os.path.dirname(__file__))\n",
        encoding="utf-8",
    )
    target = stand_in_root / "child.txt"

    env = process_isolation.child_process_env(tmp_path / "runtime", dict(os.environ, PYTHONPATH=str(helpers) + os.pathsep))
    first, *rest = env["PYTHONPATH"].split(os.pathsep)
    assert os.path.samefile(first, site_dir) and rest == [str(helpers), ""]
    for empty in ({}, {"PYTHONPATH": ""}):
        assert process_isolation.child_process_env(tmp_path / "runtime", empty)["PYTHONPATH"] == first
    env[core.ROOTS_ENV] = core.encode_roots([core.normalize(stand_in_root)])

    printed = _child(_CHILD_WRITE_AND_MARKER, str(target), env=env, cwd=theirs)

    assert printed[0] == "refused"
    assert printed[2:] == ["marker", "sitecustomize:their-site", "their-site"]
    assert not target.exists()
    assert _one_record()["path"] == core.normalize(target)


_ARMED_WITHOUT_PYTEST = """
import sys
import neko_real_data_write_hook as hook  # loaded by sitecustomize already

hook.install_in_pytest()  # what tests.process_isolation.isolate_test_process() does
try:
    open(sys.argv[1], "w").close()
except OSError:
    pass  # the product swallowing it
print(hook._in_pytest, len(hook._recorded))
"""


def test_a_child_armed_as_a_test_process_that_never_runs_pytest_hands_its_refusals_on(stand_in_root, tmp_path):
    # A probe that calls isolate_test_process() has no test phase and no
    # session end to judge what it was refused: it would keep it to itself.
    env = dict(os.environ)
    env[core.ROOTS_ENV] = core.encode_roots([core.normalize(stand_in_root)])
    target = stand_in_root / "probe.txt"

    assert _child(_ARMED_WITHOUT_PYTEST, str(target), env=env, cwd=tmp_path) == ["True", "1"]

    assert not target.exists()
    record = _one_record()
    assert record["path"] == core.normalize(target)
    assert record["pid"] != os.getpid()


_CHILD_MODULES = "import sys; print(' '.join(sorted(sys.modules)))"


def test_the_hook_adds_only_itself_to_what_a_fresh_interpreter_imports(tmp_path):
    # Tests that list a fresh interpreter's imports (startup import boundaries)
    # must not see anything pulled in by the guard.
    def modules(env):
        result = subprocess.run(
            [sys.executable, "-c", _CHILD_MODULES],
            cwd=str(tmp_path), env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        assert result.returncode == 0, result.stderr
        return set(result.stdout.split())

    bare = dict(os.environ)
    bare.pop("PYTHONPATH")
    before = modules(bare)

    # An interpreter that ships a sitecustomize of its own has that name loaded either way.
    assert modules(dict(os.environ)) - before == {"neko_real_data_write_hook"} | ({"sitecustomize"} - before)


def test_a_child_of_the_test_run_is_armed_from_the_directory_of_the_guard(tmp_path):
    # Not by the name sitecustomize: where the interpreter ships one of its
    # own, the guard's runs it and the name gives that one afterwards.
    code = "import neko_real_data_write_hook as hook; print(hook._hook_added); print(hook.__file__)"
    site_dir = Path(real_data_write_guard.__file__).resolve().parent / "real_data_write_guard_site"

    # Whole lines: a checkout path may hold spaces.
    armed, loaded = _child_output(code, env=dict(os.environ), cwd=tmp_path).strip().splitlines()

    assert armed == "True"
    assert os.path.samefile(loaded, site_dir / "neko_real_data_write_hook.py")


def test_a_root_whose_path_holds_the_list_separator_reaches_a_child_whole(tmp_path):
    # ":" on POSIX and ";" on Windows are legal in a directory name; split
    # naively, the child would guard two paths that are not the root.
    root = tmp_path / f"data{os.pathsep}100%25" / core.APP_NAME
    root.mkdir(parents=True)
    guarded = core.normalize(root)
    plain = core.normalize(tmp_path / "plain" / core.APP_NAME)
    encoded = core.encode_roots([guarded, plain])
    assert core.decode_roots(encoded) == [guarded, plain]
    assert core.decode_roots("") == []

    env = dict(os.environ)
    env[core.ROOTS_ENV] = encoded
    target = root / "child.txt"

    verdict, _ = _child(_CHILD_WRITE, str(target), env=env, cwd=tmp_path)

    assert verdict == "refused"
    assert not target.exists()
    assert _one_record()["path"] == core.normalize(target)


def test_an_interpreter_that_is_not_a_child_of_a_test_run_is_left_alone(stand_in_root, tmp_path):
    # The directory on PYTHONPATH by accident, no roots in the environment: no hook.
    env = dict(os.environ)
    del env[core.ROOTS_ENV]
    target = tmp_path / "plain.txt"
    code = "import neko_real_data_write_hook as hook, sys; open(sys.argv[1], 'w').close(); print(hook._hook_added)"

    assert _child(code, str(target), env=env, cwd=tmp_path) == ["False"]
    assert target.exists()


# --------------------------------------------------------------------------- working out the roots


def _machine(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    """(environment, home, app-data parent) of a made-up machine on this platform."""
    home = tmp_path / "home"
    if sys.platform == "win32":
        app_data = tmp_path / "local-app-data"
        return {"LOCALAPPDATA": str(app_data), "APPDATA": str(tmp_path / "roaming")}, home, app_data
    if sys.platform == "darwin":
        return {}, home, home / "Library" / "Application Support"
    app_data = tmp_path / "xdg-data"
    return {"XDG_DATA_HOME": str(app_data), "XDG_DOCUMENTS_DIR": str(tmp_path / "xdg-documents")}, home, app_data


def test_the_roots_are_the_app_data_documents_and_fallback_directories(tmp_path):
    environ, home, app_data = _machine(tmp_path)

    guarded, dropped = core.compute_roots(environ, str(home), working_places=(str(tmp_path / "checkout"),))

    assert dropped == ()
    expected = [app_data / core.APP_NAME, home / "Documents" / core.APP_NAME, home / f".{core.APP_NAME}"]
    if sys.platform == "win32":
        expected.append(tmp_path / "roaming" / core.APP_NAME)
    elif sys.platform != "darwin":
        expected += [tmp_path / "xdg-documents" / core.APP_NAME, home / ".local" / "share" / core.APP_NAME]
    for root in expected:
        assert core.normalize(root) in guarded, root


def test_the_runtime_root_the_user_picked_is_guarded(tmp_path):
    environ, home, app_data = _machine(tmp_path)
    picked = tmp_path / "another-drive" / core.APP_NAME
    policy = app_data / core.APP_NAME / "state" / "storage_policy.json"
    policy.parent.mkdir(parents=True)
    policy.write_text(json.dumps({"version": 1, "selected_root": str(picked)}), encoding="utf-8")

    guarded, _ = core.compute_roots(environ, str(home), working_places=(str(tmp_path / "checkout"),))

    assert core.normalize(picked) in guarded


@pytest.mark.parametrize("policy_text", ["not json", "[]", '{"selected_root": 7}', '{"selected_root": "relative/root"}'])
def test_an_unreadable_storage_policy_changes_nothing(policy_text, tmp_path):
    environ, home, app_data = _machine(tmp_path)
    without, _ = core.compute_roots(environ, str(home), working_places=(str(tmp_path / "checkout"),))
    policy = app_data / core.APP_NAME / "state" / "storage_policy.json"
    policy.parent.mkdir(parents=True)
    policy.write_text(policy_text, encoding="utf-8")

    assert core.compute_roots(environ, str(home), working_places=(str(tmp_path / "checkout"),))[0] == without


def test_a_root_that_holds_the_checkout_is_left_unguarded_and_named(tmp_path):
    # A checkout cloned into Documents/N.E.K.O: guarding that root would refuse the run's own files.
    environ, home, app_data = _machine(tmp_path)
    documents_root = home / "Documents" / core.APP_NAME

    guarded, dropped = core.compute_roots(environ, str(home), working_places=(str(documents_root / "tests"),))

    assert core.normalize(documents_root) in dropped
    assert core.normalize(documents_root) not in guarded
    assert core.normalize(app_data / core.APP_NAME) in guarded


def test_a_volume_root_as_the_picked_root_covers_what_is_under_it(tmp_path):
    # "D:\\" or "/" already ends in a separator. Nothing is armed with it here:
    # a whole volume guarded for real would refuse this run's own files.
    volume = core.normalize(os.path.splitdrive(os.path.abspath(tmp_path))[0] + os.sep)
    under = core.normalize(tmp_path / "config" / "characters.json")
    assert volume.endswith(os.sep)
    assert core._is_inside(under, volume)
    assert under.startswith(core._with_separator(volume))
    assert core._with_separator(core.normalize(tmp_path)) == core.normalize(tmp_path) + os.sep

    environ, home, app_data = _machine(tmp_path)
    policy = app_data / core.APP_NAME / "state" / "storage_policy.json"
    policy.parent.mkdir(parents=True)
    policy.write_text(json.dumps({"selected_root": volume}), encoding="utf-8")

    elsewhere, _ = core.compute_roots(environ, str(home), working_places=())
    here, dropped = core.compute_roots(environ, str(home), working_places=(str(tmp_path / "checkout"),))

    assert volume in elsewhere
    # The checkout lives on that volume: guarding it would refuse the run itself.
    assert volume in dropped and volume not in here


def test_no_real_root_of_this_run_holds_its_own_working_directories(tmp_path):
    for place in (Path(__file__).resolve(), tmp_path, Path(sys.prefix)):
        assert core.guarded_path(place) is None, place
