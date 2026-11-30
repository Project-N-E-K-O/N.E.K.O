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
"""The audit hook that keeps a test run from writing into this machine's real data.

Standard library only, and nothing heavier than ``os`` / ``sys`` at import:
the same file is loaded by the pytest process (``tests/real_data_write_guard.py``,
which holds the pytest side and the reasons) and, through the ``sitecustomize``
next to it, by every Python process a test starts. A child must not pay for an
import it did not ask for, and tests that list what a fresh interpreter imports
must not see product or third-party modules appear because of this.

Always loaded under the one name ``neko_real_data_write_hook``, so a process
has one copy of the state below however many conftests reach it.

What it does: ``sys.addaudithook``. For the events that create, change or
delete something by path (see ``_EVENTS``), a path that lies under one of the
real data roots is refused with ``PermissionError`` *before* the operating
system is asked, and the attempt is kept: in memory in a pytest process, as a
small JSON file in the directory the parent named otherwise. Reading is never
refused.

What it cannot see: writes that do not pass through an audited Python call
(a native library opening the file itself, a child that is not Python or that
starts without this directory on ``PYTHONPATH``), a path given relative to a
directory descriptor, and a path that reaches a root through a link the root's
own resolved form does not cover.
"""

# No ``from __future__`` import and nothing but ``os`` / ``sys`` up here: see above.
import os
import sys

APP_NAME = "N.E.K.O"
MODULE_NAME = "neko_real_data_write_hook"

# Set by the pytest process for its children: the roots it worked out (a child
# must not work them out again -- tests hand children an environment whose
# LOCALAPPDATA / XDG_* / HOME point into tmp_path, and those are not real), and
# where a child leaves what it was refused.
ROOTS_ENV = "NEKO_TEST_REAL_DATA_ROOTS"
REPORT_DIR_ENV = "NEKO_TEST_REAL_DATA_WRITE_REPORTS"

BLOCKED_MESSAGE = "a test run must not write into this machine's real N.E.K.O data (tests/real_data_write_guard.py)"

_SITE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(_SITE_DIR))

_FOLD_CASE = sys.platform == "darwin"  # normcase already folds on Windows

_roots: tuple = ()
_root_prefixes: tuple = ()
_hook_added = False
_in_pytest = False
_pytest_pid = None
_recorded: list = []
_report_dir = None
_parent_report_dir = None
_dropped_roots: tuple = ()
_sequence = [0]


def normalize(path) -> str:
    """The form paths are compared in: absolute, separators and case as the platform compares them."""
    text = os.fsdecode(path)
    if text.startswith("\\\\?\\"):
        text = "\\\\" + text[8:] if text.startswith("\\\\?\\UNC\\") else text[4:]
    full = os.path.normcase(os.path.abspath(text))
    return full.lower() if _FOLD_CASE else full


def _with_separator(root: str) -> str:
    # A volume root ("d:\\", "/") already ends in one; a second would match nothing under it.
    return root if root.endswith(os.sep) else root + os.sep


def _is_inside(path: str, root: str) -> bool:
    return path == root or path.startswith(_with_separator(root))


def encode_roots(roots) -> str:
    """The roots as one environment value that ``decode_roots`` reads back exactly.

    Joined with ``os.pathsep``, which a path may contain (":" on POSIX, ";" on
    Windows), so that character and the escape character are escaped first.
    No ``json`` here: a child must not import it at startup because of this.
    """
    escaped = "%%%02X" % ord(os.pathsep)
    return os.pathsep.join(root.replace("%", "%25").replace(os.pathsep, escaped) for root in roots)


def decode_roots(text: str) -> list:
    escaped = "%%%02X" % ord(os.pathsep)
    return [part.replace(escaped, os.pathsep).replace("%25", "%") for part in text.split(os.pathsep) if part]


# --------------------------------------------------------------------------- roots


def _windows_documents() -> list:
    found = []
    try:
        import ctypes
        import ctypes.wintypes

        buf = ctypes.create_unicode_buffer(ctypes.wintypes.MAX_PATH)
        ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf)  # CSIDL_PERSONAL, current value
        if buf.value:
            found.append(buf.value)
            drive = os.path.splitdrive(buf.value)[0]
            if drive and not os.path.exists(buf.value):
                found.extend(drive + os.sep + name for name in ("文档", "Documents", "My Documents"))
    except Exception:
        pass  # no shell API to ask (or it failed): the registry and the home directory still answer
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        ) as key:
            value = winreg.QueryValueEx(key, "Personal")[0]
        if value:
            found.append(os.path.expandvars(value))
    except Exception:
        pass  # no such registry value: the shell API and the home directory still answer
    return found


def _parents_of_real_roots(environ, home: str) -> tuple:
    """(app-data parents, every parent) the product looks under for a directory named after the app.

    The same places as ``ConfigManager``'s standard and legacy candidates
    (``utils/config_manager/storage_roots.py``) and the log directory
    candidates (``utils/logging_layout.py``), read from the machine and the
    environment as they are before any test changes them.
    """
    if sys.platform == "win32":
        app_data = [environ.get("LOCALAPPDATA", "").strip()]
        documents = _windows_documents() + [os.path.join(home, "Documents"), os.path.join(home, "文档")]
        others = [environ.get("APPDATA", "").strip()]
    elif sys.platform == "darwin":
        app_data = [os.path.join(home, "Library", "Application Support")]
        documents = [os.path.join(home, "Documents")]
        others = []
    else:
        app_data = [environ.get("XDG_DATA_HOME", "").strip(), os.path.join(home, ".local", "share")]
        documents = [environ.get("XDG_DOCUMENTS_DIR", "").strip(), os.path.join(home, "Documents")]
        others = []
    app_data = [path for path in app_data if path]
    return tuple(app_data), tuple(path for path in app_data + documents + others if path)


def _selected_root(policy_path: str):
    """The runtime root the user picked, as the app's storage policy file records it. Read only."""
    try:
        import json

        with open(policy_path, encoding="utf-8") as handle:
            selected = json.load(handle).get("selected_root")
    except Exception:
        return None
    if isinstance(selected, str) and os.path.isabs(os.path.expanduser(selected)):
        return os.path.expanduser(selected)
    return None


def compute_roots(environ=None, home=None, working_places=None) -> tuple:
    """Work out (guarded roots, roots left unguarded) for this machine, both normalized.

    A root is left unguarded when the checkout, the temp directory, the
    interpreter or the current directory lies inside it (a checkout cloned
    into ``Documents/N.E.K.O`` is the usual way): guarding it would refuse
    the test run's own files. The caller says so out loud.
    """
    environ = os.environ if environ is None else environ
    if home is None:
        home = os.path.expanduser("~")
    app_data, parents = _parents_of_real_roots(environ, home)

    candidates = [os.path.join(parent, APP_NAME) for parent in parents]
    candidates.append(os.path.join(home, "." + APP_NAME))
    for parent in app_data:
        selected = _selected_root(os.path.join(parent, APP_NAME, "state", "storage_policy.json"))
        if selected:
            candidates.append(selected)

    roots: list = []
    for candidate in candidates:
        for form in (candidate, os.path.realpath(candidate)):
            try:
                root = normalize(form)
            except Exception:
                continue
            if root not in roots:
                roots.append(root)

    if working_places is None:
        import tempfile

        working_places = (_REPO_ROOT, tempfile.gettempdir(), sys.prefix, sys.base_prefix, os.getcwd())
    places = []
    for place in working_places:
        for form in (place, os.path.realpath(place)):
            places.append(normalize(form))

    guarded = tuple(root for root in roots if not any(_is_inside(place, root) for place in places))
    dropped = tuple(root for root in roots if root not in guarded)
    return guarded, dropped


def set_roots(roots) -> None:
    global _roots, _root_prefixes
    _roots = tuple(roots)
    _root_prefixes = tuple(_with_separator(root) for root in _roots)


def roots() -> tuple:
    return _roots


def dropped_roots() -> tuple:
    return _dropped_roots


# --------------------------------------------------------------------------- the hook

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC | getattr(os, "O_TEMPORARY", 0)


def _open_targets(args):
    path, mode, flags = args[0], args[1], args[2]
    if isinstance(flags, int):
        if not flags & _WRITE_FLAGS:
            return []
    elif not (isinstance(mode, str) and any(letter in mode for letter in "wax+")):
        return []
    return [path]


def _sqlite_query_opens_no_file_for_writing(query: str) -> bool:
    """Whether the parameters of a file URI say read-only or in-memory, and nothing else.

    Whole parameters, not substrings ("xmode=ro" is another parameter), split
    on the raw separators before anything is decoded, as SQLite does:
    "mode%3Dro" is one parameter named "mode=ro" with no value. Every "mode"
    given has to say so: which of several SQLite follows is not something to
    guess here. "immutable=1" alone is not enough, the default flags still
    create a missing file.
    """
    modes = []
    for parameter in query.split("&"):
        name, _, value = parameter.partition("=")
        if "%" in parameter:
            from urllib.parse import unquote

            name, value = unquote(name), unquote(value)
        if name == "mode":
            modes.append(value)
    return bool(modes) and all(mode in ("ro", "memory") for mode in modes)


def _sqlite_targets(args):
    database = os.fsdecode(args[0])  # str, bytes, or a PathLike giving either
    if not database or database == ":memory:":
        return []
    if database.startswith("file:"):
        # The fragment goes first, as SQLite drops it: "?mode=rwc#mode=ro" opens for writing.
        path, _, query = database[5:].partition("#")[0].partition("?")
        if _sqlite_query_opens_no_file_for_writing(query):
            return []
        if path.startswith("//"):
            path = path[2:]
            path = path[path.find("/"):] if "/" in path else ""
        if "%" in path:
            from urllib.parse import unquote

            path = unquote(path)
        if os.name == "nt" and len(path) > 2 and path[0] == "/" and path[2] == ":":
            path = path[1:]
        database = path
    return [database] if database else []


def _first(args):
    return [args[0]]


def _second(args):
    return [args[1]]


def _first_two(args):
    return [args[0], args[1]]


# Every audited call that creates, changes or deletes by path. ``os.replace``
# raises ``os.rename``, ``os.unlink`` raises ``os.remove``, ``os.makedirs``
# raises ``os.mkdir`` per level, and builtin ``open`` / ``io.open`` /
# ``os.open`` / ``pathlib`` all raise ``open``.
_EVENTS = {
    "open": _open_targets,
    "os.mkdir": _first,
    "os.rmdir": _first,
    "os.remove": _first,
    "os.rename": _first_two,
    "os.truncate": _first,
    "os.utime": _first,
    "os.chmod": _first,
    "os.chown": _first,
    "os.chflags": _first,
    "os.setxattr": _first,
    "os.removexattr": _first,
    "os.link": _second,
    "os.symlink": _second,
    "shutil.rmtree": _first,
    "shutil.move": _first_two,
    "shutil.copyfile": _second,
    "shutil.copytree": _second,
    "sqlite3.connect": _sqlite_targets,
}


def guarded_path(path):
    """The normalized form of ``path`` when it lies under a real data root, else None."""
    if path is None or isinstance(path, int):
        return None
    full = normalize(path)
    if full in _roots or full.startswith(_root_prefixes):
        return full
    return None


def _hook(event, args):
    targets = _EVENTS.get(event)
    if targets is None or not _roots:
        return
    hit = None
    try:
        for candidate in targets(args):
            hit = guarded_path(candidate)
            if hit is not None:
                break
    except Exception:
        return  # arguments of a shape this does not know: not a path it can judge, and a hook must not break the call
    if hit is not None:
        _refuse(event, hit)


def _refuse(event: str, hit: str):
    try:
        _keep(_describe(event, hit))
    except Exception:
        pass  # the record could not be made or left (interpreter shutting down, report directory gone): still refuse
    raise PermissionError(13, BLOCKED_MESSAGE, hit)


def _describe(event: str, hit: str) -> dict:
    import threading
    import traceback

    frames = [frame for frame in traceback.extract_stack(limit=48) if frame.filename != __file__]
    return {
        "event": event,
        "path": hit,
        "pid": os.getpid(),
        "argv": [str(part) for part in sys.argv[:4]],
        "thread": threading.current_thread().name,
        "test": os.environ.get("PYTEST_CURRENT_TEST"),
        "in_test_process": _records_in_memory(),
        "stack": "".join(traceback.format_list(frames[-24:])),
    }


def _records_in_memory() -> bool:
    # Not in a process forked from the pytest process: it inherits this
    # module's state, and a list it appends to is its own copy. It reports
    # through the directory instead, which it inherited as well.
    return _in_pytest and os.getpid() == _pytest_pid


def _keep(record: dict) -> None:
    if _records_in_memory():
        _recorded.append(record)
    elif _report_dir:
        write_report(_report_dir, record)


def write_report(directory: str, record: dict) -> None:
    """Leave one record for the process that reads ``directory``. Complete or absent, never half."""
    import json
    import threading

    _sequence[0] += 1
    name = "%d-%d-%d" % (os.getpid(), threading.get_ident(), _sequence[0])
    partial = os.path.join(directory, name + ".part")
    with open(partial, "w", encoding="utf-8") as handle:
        json.dump(record, handle)
    os.replace(partial, os.path.join(directory, name + ".json"))


def read_reports(directory) -> list:
    """Take every complete record out of ``directory``."""
    records: list = []
    if not directory:
        return records
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return records
    if not names:
        return records
    import json

    for name in names:
        if not name.endswith(".json"):
            continue
        full = os.path.join(directory, name)
        try:
            with open(full, encoding="utf-8") as handle:
                record = json.load(handle)
            os.remove(full)
        except (OSError, ValueError):
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def take_recorded() -> list:
    """Take what this process and its children were refused since the last call."""
    records = []
    while _recorded:
        try:
            records.append(_recorded.pop(0))
        except IndexError:
            break
    records.extend(read_reports(_report_dir))
    return records


def parent_report_dir():
    return _parent_report_dir


def _add_hook() -> None:
    global _hook_added
    if _hook_added:
        return
    add = getattr(sys, "addaudithook", None)
    if add is None:
        return
    add(_hook)
    _hook_added = True


# --------------------------------------------------------------------------- installing


def install_in_child() -> None:
    """Arm the hook in a Python process a test run started (called by ``sitecustomize``).

    Only with the roots the pytest process put in the environment: an
    interpreter started for something else, with this directory on its path
    by accident, is left alone.
    """
    global _report_dir
    inherited = decode_roots(os.environ.get(ROOTS_ENV, ""))
    if not inherited:
        return
    set_roots(inherited)
    _report_dir = os.environ.get(REPORT_DIR_ENV) or None
    _add_hook()


def install_in_pytest() -> None:
    """Arm the hook in a pytest process and hand it on to the children. Idempotent.

    Roots already in the environment win: then this process is itself a child
    of a test run (an xdist worker, or a pytest a test started), and the
    environment it sees may have been rewritten for it.
    """
    global _in_pytest, _pytest_pid, _report_dir, _parent_report_dir, _dropped_roots
    if _in_pytest:
        return
    import atexit
    import shutil
    import tempfile

    inherited = decode_roots(os.environ.get(ROOTS_ENV, ""))
    if inherited:
        guarded = tuple(inherited)
    else:
        guarded, _dropped_roots = compute_roots()
    set_roots(guarded)

    _parent_report_dir = os.environ.get(REPORT_DIR_ENV) or None
    _report_dir = tempfile.mkdtemp(prefix="neko_test_real_data_writes_")
    _pytest_pid = os.getpid()

    def discard_reports(directory=_report_dir, owner=_pytest_pid):
        if os.getpid() == owner:  # a forked child that exits normally runs this too
            shutil.rmtree(directory, ignore_errors=True)

    atexit.register(discard_reports)
    # Registered second, so it runs first: the report directory is still there to be read.
    atexit.register(_hand_on_what_nobody_judged)

    _in_pytest = True
    carry_into(os.environ)
    _add_hook()


def carry_into(environ):
    """Put what arms the guard in a Python child into ``environ``; returns it.

    The roots, the directory the child reports to, and this directory first
    on ``PYTHONPATH`` ahead of whatever is there. For the environment of the
    pytest process itself, and for one a test builds for a child from scratch
    or with a ``PYTHONPATH`` of its own (``tests.process_isolation.child_process_env``).
    """
    if not _in_pytest:
        return environ
    environ[ROOTS_ENV] = encode_roots(_roots)
    environ[REPORT_DIR_ENV] = _report_dir
    # First, also when it is there already but behind something: Python runs
    # one sitecustomize, the first it finds. The one in this directory runs
    # the next one on the path afterwards, so nothing of the caller's is lost.
    # The caller's entries stay as they are and in their order. That includes
    # an empty component of a non-empty value ("helpers:" ends in one): Python
    # reads it as the child's working directory.
    here = os.path.normcase(_SITE_DIR)
    value = environ.get("PYTHONPATH", "")
    others = [
        entry
        for entry in (value.split(os.pathsep) if value else ())
        if not (entry and os.path.normcase(os.path.abspath(entry)) == here)
    ]
    environ["PYTHONPATH"] = os.pathsep.join([_SITE_DIR] + others)
    return environ


def _hand_on_what_nobody_judged() -> None:
    """At exit: refusals no test phase and no session end took.

    A process that armed the guard as a test process and never ran pytest (a
    probe calling ``isolate_test_process()``), or writes refused after the
    session ended. They go to the parent's report directory when there is a
    parent to judge them, and to stderr otherwise.
    """
    if os.getpid() != _pytest_pid:
        return
    records = take_recorded()
    if not records:
        return
    if _parent_report_dir:
        for record in records:
            try:
                write_report(_parent_report_dir, record)
            except OSError:
                break  # the parent is gone and took its directory with it
        return
    lines = ["real-data write guard: refused after the test session ended, so no test failed for it:"]
    lines.extend("  %s  %s" % (record.get("event"), record.get("path")) for record in records)
    try:
        sys.stderr.write(chr(10).join(lines) + chr(10))
    except Exception:
        pass  # stderr is closed this late in some runners; nothing else is left to tell
