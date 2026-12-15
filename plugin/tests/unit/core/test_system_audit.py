"""The plugin process's system.* audit hook (plugin/core/system_audit.py).

In-process tests call ``SystemAuditor.hook`` directly (an audit hook cannot be
removed, so none is installed in the test process); who made a use is read
from the stack, so plugin code is simulated by a module loaded from a
temporary plugin directory. The real hook runs in a subprocess.
Only temporary directories and loopback addresses are used.
"""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from plugin.core import system_audit
from plugin.core.system_audit import (
    FS_READ,
    FS_WRITE,
    NETWORK_CONNECT,
    PROCESS_SPAWN,
    SystemAuditor,
    program_name,
    redact_path,
)
from plugin.sdk.shared.models.exceptions import SystemPermissionDeniedError
from plugin.sdk.shared.permissions.runtime import PluginPermissions

pytestmark = pytest.mark.plugin_unit

REPO_ROOT = Path(__file__).resolve().parents[4]

PLUGIN_CODE = '''
import asyncio

def call(hook, event, args):
    hook(event, args)

def start(target, *args):
    import threading
    worker = threading.Thread(target=target, args=args)
    worker.start()
    worker.join()

def submit(executor, fn, *args):
    return executor.submit(fn, *args).result()

async def use_in_inner_task(hook, event, args):
    async def inner():
        hook(event, args)
    await asyncio.wait_for(inner(), 5)
'''

OTHER_CODE = '''
import asyncio

def call(hook, event, args):
    hook(event, args)

def start(target, *args):
    # A library starting its own thread.
    import threading
    worker = threading.Thread(target=target, args=args)
    worker.start()
    worker.join()

def run_loop_with_inner_task(hook, event, args):
    asyncio.run(connect_via_inner_task(hook, event, args))

async def _inner(hook, event, args):
    hook(event, args)

async def connect_via_inner_task(hook, event, args):
    # What clients such as aiohttp / anyio do: the use happens in a task
    # the library created, whose coroutine chain is library code only.
    await asyncio.wait_for(_inner(hook, event, args), 5)
'''

# Stands in for SDK / host code: a ``plugin.*`` module under the project root.
HOST_CODE = '''
def call(hook, event, args):
    hook(event, args)

def pass_through_executor(system_audit):
    # Like the runtime's default executor (plugin.core.host): a host submit
    # that only passes the job on.
    import concurrent.futures

    class Forwarding(concurrent.futures.ThreadPoolExecutor):
        @system_audit.pass_through
        def submit(self, fn, /, *args, **kwargs):
            return super().submit(fn, *args, **kwargs)

    return Forwarding(max_workers=1)

def plain_executor():
    import concurrent.futures

    class Plain(concurrent.futures.ThreadPoolExecutor):
        def submit(self, fn, /, *args, **kwargs):
            return super().submit(fn, *args, **kwargs)

    return Plain(max_workers=1)

def start(target, *args):
    import threading
    worker = threading.Thread(target=target, args=args)
    worker.start()
    worker.join()

def submit(executor, fn, *args):
    return executor.submit(fn, *args).result()

def dispatch(handler, *args):
    return handler(*args)

def run(coroutine):
    import asyncio
    return asyncio.run(coroutine)  # like the plugin runner in plugin.core.host

async def own_inner_task(hook, event, args):
    import asyncio
    async def inner():
        hook(event, args)
    await asyncio.wait_for(inner(), 5)
'''


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _snapshot(granted=(), *, enforced=True):
    states = {}
    for permission in (NETWORK_CONNECT, PROCESS_SPAWN, FS_READ, FS_WRITE):
        status = "granted" if permission in granted else "undecided"
        states[permission] = {"status": status, "background": False, "enforced": enforced}
    return {"revision": 1, "states": states}


class Env:
    def __init__(self, tmp_path: Path, granted=(), *, enforced=True):
        self.plugin_dir = tmp_path / "plugins" / "demo"
        self.plugin_dir.mkdir(parents=True)
        self.data_dir = tmp_path / "data" / "plugins" / "demo"
        self.data_dir.mkdir(parents=True)
        self.outside = tmp_path / "outside"
        self.outside.mkdir()
        (self.plugin_dir / "plug.py").write_text(PLUGIN_CODE, encoding="utf-8")
        (tmp_path / "other.py").write_text(OTHER_CODE, encoding="utf-8")
        (tmp_path / "plugin").mkdir()
        (tmp_path / "plugin" / "fake_host.py").write_text(HOST_CODE, encoding="utf-8")
        self.plugin = _load(self.plugin_dir / "plug.py", f"fake_plugin_{id(self)}")
        self.other = _load(tmp_path / "other.py", f"fake_other_{id(self)}")
        self.host = _load(tmp_path / "plugin" / "fake_host.py", f"plugin.fake_host_{id(self)}")
        self.permissions = PluginPermissions()
        self.permissions.apply(_snapshot(granted, enforced=enforced))
        self.sent: list[dict] = []
        self.auditor = SystemAuditor(
            plugin_dir=self.plugin_dir,
            exempt_dirs=[self.data_dir],
            project_root=tmp_path,
            permissions=self.permissions,
            sender=self.sent.append,
            home=str(tmp_path / "home"),
        )

    def from_plugin(self, event, args):
        self.plugin.call(self.auditor.hook, event, args)

    def from_host(self, event, args):
        self.host.call(self.auditor.hook, event, args)

    def records(self):
        return list(self.auditor._queue)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


# ---------------------------------------------------------------- recording


def test_open_outside_data_dir_is_a_read_or_write(env):
    path = str(env.outside / "notes.txt")
    env.from_plugin("open", (path, "r", os.O_RDONLY))
    env.from_plugin("open", (path, "w", os.O_WRONLY | os.O_CREAT | os.O_TRUNC))
    read, write = env.records()
    assert (read["permission"], write["permission"]) == (FS_READ, FS_WRITE)
    assert read["event"] == "open" and read["verdict"] == "would_deny" and read["reason"] == "undecided"
    assert read["enforcing"] is False and read["flags"] == []
    # The file name is never recorded, only its extension.
    assert read["target"].endswith("/outside/*.txt") and "notes" not in read["target"]


def test_os_open_mode_none_uses_flags(env):
    env.from_plugin("open", (str(env.outside / "a.rw"), None, os.O_RDWR))
    env.from_plugin("open", (str(env.outside / "b.wo"), None, os.O_WRONLY | os.O_CREAT))
    env.from_plugin("open", (str(env.outside / "c.ro"), None, os.O_RDONLY))
    assert [(r["permission"], r["target"].rsplit(".", 1)[-1]) for r in env.records()] == [
        (FS_READ, "rw"), (FS_WRITE, "rw"), (FS_WRITE, "wo"), (FS_READ, "ro"),
    ]


@pytest.mark.parametrize(
    ("mode", "flags", "expected"),
    [
        ("r+", os.O_RDWR, [FS_READ, FS_WRITE]),
        ("w+", os.O_RDWR | os.O_CREAT | os.O_TRUNC, [FS_READ, FS_WRITE]),
        ("a+", os.O_RDWR | os.O_CREAT | os.O_APPEND, [FS_READ, FS_WRITE]),
        ("w", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, [FS_WRITE]),
        ("a", os.O_WRONLY | os.O_CREAT | os.O_APPEND, [FS_WRITE]),
        ("r", os.O_RDONLY, [FS_READ]),
    ],
)
def test_a_read_write_open_is_both_uses(env, mode, flags, expected):
    env.from_plugin("open", (str(env.outside / "a.txt"), mode, flags))
    assert [r["permission"] for r in env.records()] == expected


def test_each_half_of_a_read_write_open_is_judged_on_its_own(tmp_path):
    env = Env(tmp_path, granted=(FS_WRITE,))
    env.from_plugin("open", (str(env.outside / "a.txt"), "r+", os.O_RDWR))
    verdicts = {r["permission"]: r["verdict"] for r in env.records()}
    assert verdicts == {FS_READ: "would_deny", FS_WRITE: "allow"}
    # Interpreter directories are exempt for reading only.
    env.auditor._queue.clear()
    env.from_plugin("open", (str(Path(pytest.__file__).parent / "x.py"), "r+", os.O_RDWR))
    assert [r["permission"] for r in env.records()] == [FS_WRITE]


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs unprivileged symlinks")
@pytest.mark.parametrize("event", ["os.utime", "os.chown", "os.chmod"])
def test_metadata_on_a_link_counts_the_link_and_its_target(env, event):
    # The event does not tell whether follow_symlinks=False (lchown, utime on
    # the link): a link outside pointing in, and one inside pointing out,
    # are both recorded; a plain file inside stays exempt.
    (env.data_dir / "own.txt").write_text("x", encoding="utf-8")
    (env.outside / "far.txt").write_text("x", encoding="utf-8")
    outside_link = env.outside / "in.lnk"
    inside_link = env.data_dir / "out.lnk"
    os.symlink(env.data_dir / "own.txt", outside_link)
    os.symlink(env.outside / "far.txt", inside_link)
    argument_count = {"os.utime": 4, "os.chown": 4, "os.chmod": 3}[event]

    def call(path):
        args = [str(path)] + [None] * (argument_count - 2) + [-1]
        env.from_plugin(event, tuple(args))

    call(env.data_dir / "own.txt")
    assert env.records() == []
    call(outside_link)
    call(inside_link)
    targets = [r["target"] for r in env.records()]
    assert len(targets) == 2
    assert targets[0].endswith("/outside/*.lnk") and targets[1].endswith("/outside/*.txt")


@pytest.mark.parametrize(
    ("event", "args", "permission"),
    [
        ("os.listdir", ("{o}",), FS_READ),
        ("os.scandir", ("{o}",), FS_READ),
        ("os.remove", ("{o}/x.log", -1), FS_WRITE),
        ("os.mkdir", ("{o}/new", 0o777, -1), FS_WRITE),
        ("os.rmdir", ("{o}/new", -1), FS_WRITE),
        ("os.chmod", ("{o}/x.log", 0o600, -1), FS_WRITE),
        ("shutil.rmtree", ("{o}/tree", None), FS_WRITE),
    ],
)
def test_file_events(env, event, args, permission):
    args = tuple(arg.format(o=env.outside) if isinstance(arg, str) else arg for arg in args)
    env.from_plugin(event, args)
    (record,) = env.records()
    assert record["permission"] == permission and record["event"] == event


def test_rename_records_both_ends_outside(env):
    env.from_plugin("os.rename", (str(env.data_dir / "a.txt"), str(env.outside / "b.txt"), -1, -1))
    (record,) = env.records()  # the source is in the data directory
    assert record["permission"] == FS_WRITE and record["target"].endswith("outside/*.txt")


@pytest.mark.parametrize(
    ("event", "args", "program"),
    [
        ("subprocess.Popen", ("/usr/bin/git", ["git", "status"], None, None), "git"),
        ("subprocess.Popen", (None, ["ffmpeg", "-i", "secret.mp4"], None, None), "ffmpeg"),
        ("subprocess.Popen", (None, "curl https://example.invalid/?token=x", None, None), "curl"),
        ("os.system", (b"rm -rf /tmp/x",), "rm"),
        ("os.exec", ("/bin/sh", ["sh", "-c", "x"], None), "sh"),
        ("os.spawn", (os.P_NOWAIT if hasattr(os, "P_NOWAIT") else 1, "/bin/ls", ["ls"], None), "ls"),
        ("os.posix_spawn", ("/bin/true", ["true"], None), "true"),
        ("os.fork", (), "<fork>"),
        ("_winapi.CreateProcess", (None, '"C:\\Program Files\\App\\app.exe" --x', None), "app.exe"),
        ("_winapi.CreateProcess", ("C:\\Program Files\\App\\app.exe", "app --x", None), "app.exe"),
        # Paths with blanks are taken whole; only command lines are cut.
        ("subprocess.Popen", ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", ["x"], None, None),
         "Google Chrome"),
        ("subprocess.Popen", (None, ["/opt/My App/bin/tool", "-x"], None, None), "tool"),
        ("os.exec", ("/opt/My App/bin/tool", ["tool"], None), "tool"),
        ("os.posix_spawn", ("/opt/My App/run", ["run"], None), "run"),
        ("os.system", ("/usr/bin/env FOO=1 tool",), "env"),
        # Shell assignments are never taken for the program (they may be secrets).
        ("os.system", ("API_TOKEN=secret curl https://example.invalid",), "curl"),
        ("os.system", (b"A=1 B=2 /usr/bin/tool --x",), "tool"),
        ("os.system", ('TOKEN="abc def" curl x',), "<shell>"),
        ("os.system", ("API_TOKEN=secret",), "<shell>"),
        ("os.system", ("$CMD --x",), "<shell>"),
        # A value that could run on past its blank: nothing is guessed.
        ("os.system", (r"PASSWORD=first\ secret curl https://example.invalid",), "<shell>"),
        ("os.system", ("A='x y' curl",), "<shell>"),
        ("os.system", ("A=$(cat key) curl",), "<shell>"),
        ("os.system", ("A=`cat key` curl",), "<shell>"),
        ("os.system", ('X=1 "/opt/My  Tool/bin/run me" --x',), "run me"),
        # Allow-list: blanks other than ASCII space / tab, operators, non-ASCII.
        ("os.system", ("PASSWORD=first\u00a0secret curl x",), "<shell>"),
        ("os.system", ("PASSWORD=first\u3000secret curl x",), "<shell>"),
        ("os.system", ("A=1;printf secret",), "<shell>"),
        ("os.system", ("A=1&&echo secret",), "<shell>"),
        ("os.system", ("A=1|tee secret",), "<shell>"),
        ("os.system", ("A=1>secret curl",), "<shell>"),
        ("os.system", ("A=(x) curl",), "<shell>"),
        ("os.system", ("A=ok-1.2/x:y@z curl",), "curl"),
        ("os.system", ("\u00a0A=1 secret",), "<shell>"),  # a non-ASCII blank anywhere
        ("os.system", ("curl\u2003secret",), "<shell>"),
        ("os.system", ("A=1 #secret",), "<shell>"),  # a comment, no program
        ("os.system", ("\rA=1 secret",), "<shell>"),  # \r is part of the word to a shell
        ("os.system", ("A=1 secret\n",), "<shell>"),
        ("os.system", ("\fA=1 secret",), "<shell>"),
        ("os.system", ("  A=1 curl x  ",), "curl"),  # ASCII blanks around are fine
        ("os.system", ("curl;rm -rf x",), "<shell>"),
        ("os.system", ("密码 x",), "<shell>"),
        ("os.system", ('"$HOME/bin/tool" x',), "<shell>"),
        ("_winapi.CreateProcess", (None, '"C:\\Program Files (x86)\\App\\app.exe" /x', None), "app.exe"),
        ("_winapi.CreateProcess", (None, "C:\\tools\\run.exe /x", None), "run.exe"),
        ("subprocess.Popen", (None, "SECRET=x ./run.sh", None, None), "run.sh"),
        # A document opened with its program: only its extension.
        ("os.startfile", ("C:\\My Docs\\plan for 2027.pdf", None), "*.pdf"),
    ],
)
def test_spawn_records_the_program_name_only(env, event, args, program):
    env.from_plugin(event, args)
    (record,) = env.records()
    assert record["permission"] == PROCESS_SPAWN and record["target"] == program


def test_connect_uses_the_host_name_resolved_before(env):
    env.from_plugin("socket.getaddrinfo", ("example.invalid", 443, 0, 1, 0))
    sock = socket.socket()
    try:
        env.from_plugin("socket.connect", (sock, ("192.0.2.10", 443)))
        env.from_plugin("socket.connect", (sock, ("127.0.0.1", 8080)))
    finally:
        sock.close()
    named, loopback = env.records()
    assert named["permission"] == NETWORK_CONNECT and named["target"] == "example.invalid(192.0.2.10):443"
    assert loopback["target"] == "127.0.0.1:8080" and loopback["flags"] == ["loopback"]


def test_connect_from_another_thread_pairs_the_lookup_by_port(env):
    # asyncio resolves in an executor thread and connects on the loop thread.
    worker = threading.Thread(target=env.from_plugin, args=("socket.getaddrinfo", ("api.example.invalid", "https", 0, 1, 0)))
    worker.start()
    worker.join()
    env.from_plugin("socket.connect", (None, ("192.0.2.1", 443)))
    env.from_plugin("socket.connect", (None, ("192.0.2.2", 80)))
    paired, unpaired = env.records()
    assert paired["target"] == "api.example.invalid(192.0.2.1):443"
    assert unpaired["target"] == "192.0.2.2:80"


@pytest.mark.parametrize("ip", ["192.0.2.10", "2001:db8:ffff:ffff:ffff:ffff:ffff:ffff"])
def test_a_long_host_name_never_pushes_the_address_out(env, ip):
    host = "a" * 185 + ".example.invalid"
    env.from_plugin("socket.getaddrinfo", (host, 443, 0, 1, 0))
    env.from_plugin("socket.connect", (None, (ip, 443, 0, 0) if ":" in ip else (ip, 443)))
    (record,) = env.records()
    shown = f"[{ip}]" if ":" in ip else ip
    assert len(record["target"]) <= system_audit.TARGET_MAX_CHARS
    assert record["target"].endswith(f"({shown}):443") and record["target"].startswith("aaaa")
    # The host side keeps it whole.
    from plugin.server.application.plugins import capability_gate

    assert capability_gate._system_use_target(record["target"]) == record["target"]


@pytest.mark.parametrize("bad", ['bad"name', "a\nb", "x y", "名字 带空格", "h" * 300])
def test_a_lookup_of_an_unusable_name_leaves_the_address(env, bad):
    # e.g. getaddrinfo('bad"name', 443, flags=AI_NUMERICHOST) still raises the event.
    env.from_plugin("socket.getaddrinfo", (bad, 443, 0, 1, 0))
    env.from_plugin("socket.connect", (None, ("192.0.2.10", 443)))
    (record,) = env.records()
    assert record["target"] == "192.0.2.10:443"
    from plugin.server.application.plugins import capability_gate

    assert capability_gate._system_use_target(record["target"]) == record["target"]


def test_an_international_host_name_is_kept(env):
    env.from_plugin("socket.getaddrinfo", ("例え.example", 443, 0, 1, 0))
    env.from_plugin("socket.connect", (None, ("192.0.2.10", 443)))
    assert env.records()[0]["target"] == "例え.example(192.0.2.10):443"


def test_unix_socket_and_ipv6(env):
    env.from_plugin("socket.connect", (None, "/run/app.sock"))
    env.from_plugin("socket.sendto", (None, ("::1", 53, 0, 0)))
    (record,) = env.records()
    assert record["target"] == "[::1]:53" and record["flags"] == ["loopback"]


def _shutil_walk(body):
    """A function named like rmtree's walk, in module ``shutil``, running ``body``."""
    namespace = {"__name__": "shutil", "body": body}
    exec(compile("def _rmtree_safe_fd(*args):\n    return body(*args)\n", "<shutil-fake>", "exec"), namespace)
    return namespace["_rmtree_safe_fd"]


def test_only_rmtree_s_own_calls_are_skipped_not_its_callbacks(env, monkeypatch):
    monkeypatch.chdir(env.outside)  # not exempt: relative names would be judged here
    # rmtree's walk itself: skipped (its root was judged by "shutil.rmtree").
    _shutil_walk(env.auditor.hook)("open", ("sub", None, os.O_RDONLY))
    _shutil_walk(env.auditor.hook)("os.remove", ("f.txt", 5))
    assert env.records() == []
    # A plugin onerror callback running inside the walk: judged like any code.
    _shutil_walk(lambda: env.from_plugin("open", ("notes.txt", "r", 0)))()
    _shutil_walk(lambda: env.from_plugin("os.remove", ("other.txt", 5)))()
    targets = [r["target"] for r in env.records()]
    assert targets[0].endswith("/outside/*.txt") and targets[1] == "<dir_fd>"


def test_relative_path_with_dir_fd_is_an_unknown_target(env, monkeypatch):
    # The current directory is the data directory; the descriptor may be anywhere.
    monkeypatch.chdir(env.data_dir)
    env.from_plugin("os.remove", ("report.txt", 7))
    env.from_plugin("os.rename", ("a.txt", "b.txt", 7, -1))
    targets = [r["target"] for r in env.records()]
    assert targets == ["<dir_fd>"]  # rename's destination resolves in the data directory
    env.from_plugin("os.remove", (str(env.outside / "abs.txt"), 7))  # absolute: dir_fd ignored
    assert env.records()[-1]["target"].endswith("outside/*.txt")


def test_listing_without_a_path_uses_the_current_directory(env, monkeypatch):
    monkeypatch.chdir(env.outside)
    env.from_plugin("os.listdir", (None,))
    env.from_plugin("os.scandir", (5,))
    first, second = env.records()
    assert first["permission"] == FS_READ and first["target"].endswith("/outside")
    assert second["target"] == "<fd>"
    monkeypatch.chdir(env.data_dir)
    env.from_plugin("os.scandir", (None,))
    assert len(env.records()) == 2


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs unprivileged symlinks")
def test_symlink_out_of_the_data_dir_is_recorded_at_its_target(env):
    secret = env.outside / "secret.key"
    secret.write_text("x", encoding="utf-8")
    link = env.data_dir / "innocent.txt"
    os.symlink(secret, link)
    env.from_plugin("open", (str(link), "r", 0))
    (record,) = env.records()
    assert record["permission"] == FS_READ and record["target"].endswith("outside/*.key")
    # Removing the link itself only touches the data directory.
    env.from_plugin("os.remove", (str(link), -1))
    assert len(env.records()) == 1


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs unprivileged symlinks")
def test_a_retargeted_directory_link_is_seen_at_once(env):
    inside = env.data_dir / "v1"
    inside.mkdir()
    link = env.data_dir / "current"
    os.symlink(inside, link)
    env.from_plugin("open", (str(link / "state.json"), "w", os.O_WRONLY))
    assert env.records() == []
    (inside / "sub").mkdir()
    env.from_plugin("open", (str(link / "sub" / "deep.json"), "w", os.O_WRONLY))  # link above the parent
    assert env.records() == []
    os.remove(link)
    (env.outside / "sub").mkdir()
    os.symlink(env.outside, link)  # now points out of the data directory
    env.from_plugin("open", (str(link / "state.json"), "w", os.O_WRONLY))
    env.from_plugin("open", (str(link / "sub" / "deep.json"), "w", os.O_WRONLY))
    first, second = env.records()
    assert first["target"].endswith("/outside/*.json") and second["target"].endswith("/sub/*.json")


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs unprivileged symlinks")
def test_a_directory_replaced_by_a_link_is_seen(env):
    plain = env.data_dir / "plain"
    plain.mkdir()
    env.from_plugin("open", (str(plain / "a.txt"), "w", os.O_WRONLY))  # remembered as plain
    os.rmdir(plain)
    os.symlink(env.outside, plain)
    env.from_plugin("open", (str(plain / "a.txt"), "w", os.O_WRONLY))
    (record,) = env.records()
    assert record["target"].endswith("/outside/*.txt")


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs unprivileged symlinks")
def test_an_ancestor_directory_replaced_by_a_link_is_seen(env):
    (env.data_dir / "current" / "sub").mkdir(parents=True)
    target = env.data_dir / "current" / "sub" / "a.txt"
    env.from_plugin("open", (str(target), "w", os.O_WRONLY))  # plain directories so far
    assert env.records() == []
    import shutil

    shutil.rmtree(env.data_dir / "current")
    (env.outside / "sub").mkdir()
    os.symlink(env.outside, env.data_dir / "current")  # two levels up, now a link out
    env.from_plugin("open", (str(target), "w", os.O_WRONLY))
    (record,) = env.records()
    assert record["target"].endswith("/sub/*.txt") and "data" not in record["target"]


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs unprivileged symlinks")
def test_dot_dot_after_a_symlink_is_resolved_before_judging(env):
    deep = env.outside / "deep"
    deep.mkdir()
    os.symlink(deep, env.data_dir / "link")
    # abspath alone would fold this to <data>/x.txt; it really is <outside>/x.txt.
    env.from_plugin("open", (str(env.data_dir / "link" / ".." / "x.txt"), "w", os.O_WRONLY))
    (record,) = env.records()
    assert record["target"].endswith("/outside/*.txt")


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs unprivileged symlinks")
def test_a_linked_home_is_still_shown_as_home(tmp_path):
    real_home = tmp_path / "disk" / "someone"
    (real_home / "Documents").mkdir(parents=True)
    os.symlink(real_home, tmp_path / "home")
    env = Env(tmp_path)  # home=tmp_path/"home"
    env.from_plugin("open", (str(tmp_path / "home" / "Documents" / "plan.txt"), "r", 0))
    (record,) = env.records()
    assert record["target"] == "~/Documents/*.txt" and "someone" not in record["target"]


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs unprivileged symlinks")
def test_data_dir_reached_through_a_symlink_is_still_exempt(tmp_path):
    env = Env(tmp_path)
    alias = tmp_path / "alias"
    os.symlink(env.data_dir, alias)
    env.from_plugin("open", (str(alias / "state.db"), "w", os.O_WRONLY))
    assert env.records() == []


def test_repeats_are_recorded_once_a_minute(env):
    for _ in range(5):
        env.from_plugin("open", (str(env.outside / "a.txt"), "r", 0))
    assert len(env.records()) == 1


# ---------------------------------------------------------------- exemptions


def test_plugin_dir_data_dir_and_interpreter_are_exempt(env):
    import json as stdlib_module

    for path in (env.plugin_dir / "config.json", env.data_dir / "state.db"):
        env.from_plugin("open", (str(path), "r", 0))
        env.from_plugin("open", (str(path), "w", os.O_WRONLY))
    for path in (Path(stdlib_module.__file__), Path(pytest.__file__)):  # stdlib, site-packages
        env.from_plugin("open", (str(path), "r", 0))
    env.from_plugin("open", (3, "r", 0))  # an fd
    assert env.records() == []
    # Writing into the interpreter's directories is recorded.
    env.from_plugin("open", (str(Path(pytest.__file__).parent / "x.pth"), "w", os.O_WRONLY))
    assert [r["permission"] for r in env.records()] == [FS_WRITE]


def test_standard_library_data_files_are_exempt_for_reading_only(env):
    import mimetypes
    import zoneinfo

    for path in (*zoneinfo.TZPATH[:1], *mimetypes.knownfiles[:1]):
        target = os.path.join(path, "Europe", "Berlin") if path in zoneinfo.TZPATH else path
        env.from_plugin("open", (target, "r", 0))
    assert env.records() == []
    env.from_plugin("open", (mimetypes.knownfiles[0], "w", os.O_WRONLY))
    assert [r["permission"] for r in env.records()] == [FS_WRITE]


def test_a_use_in_a_library_created_task_is_unattributed_not_dropped(env):
    # The task's stack ends at the event loop; below it is the host runner,
    # which did not make this use.
    env.host.run(env.other.connect_via_inner_task(env.auditor.hook, "socket.connect", (None, ("192.0.2.1", 443))))
    (record,) = env.records()
    assert record["target"] == "192.0.2.1:443" and record["flags"] == ["unattributed"]


def test_tasks_keep_their_own_plugin_or_host_attribution(env):
    env.host.run(env.plugin.use_in_inner_task(env.auditor.hook, "socket.connect", (None, ("192.0.2.2", 443))))
    env.host.run(env.host.own_inner_task(env.auditor.hook, "socket.connect", (None, ("192.0.2.3", 443))))
    (record,) = env.records()  # the plugin's; the SDK's own task is exempt
    assert record["target"] == "192.0.2.2:443" and record["flags"] == []


def test_host_code_is_exempt(env):
    # e.g. the SDK's reply channel or model client connecting.
    env.from_host("socket.connect", (None, ("192.0.2.1", 443)))
    env.from_host("open", (str(env.outside / "a.txt"), "r", 0))
    assert env.records() == []


def test_plugin_frame_wins_over_host_frames_below_it(env):
    # Plugin code called by the SDK (every handler) is still plugin code.
    env.host.dispatch(env.from_plugin, "open", (str(env.outside / "a.txt"), "r", 0))
    assert len(env.records()) == 1


def test_library_frames_are_transparent_and_unknown_is_flagged(env):
    # other.py is neither plugin nor host code; on a fresh thread nothing else is.
    worker = threading.Thread(target=env.other.call, args=(env.auditor.hook, "open", (str(env.outside / "a"), "r", 0)))
    worker.start()
    worker.join()
    (record,) = env.records()
    assert record["flags"] == ["unattributed"]


def test_exec_code_is_judged_by_its_module_not_a_shared_file_name(env):
    # Every exec()/eval() frame is "<string>": host code compiled that way
    # (dataclass __init__ and the like) must not make plugin exec() code exempt.
    hook = env.auditor.hook
    exec(compile("hook('open', (path, 'r', 0))", "<string>", "exec"),
         {"__name__": "plugin.sdk.generated", "hook": hook, "path": str(env.outside / "host.txt")})
    assert env.records() == []
    code = compile("hook('open', (path, 'r', 0))", "<string>", "exec")
    namespace = {"__name__": "mine", "hook": hook, "path": str(env.outside / "mine.txt")}
    env.plugin.call(lambda *_: exec(code, namespace), None, None)
    assert len(env.records()) == 1


def test_host_lookups_do_not_name_plugin_connects(env):
    env.from_host("socket.getaddrinfo", ("internal.example.invalid", 443, 0, 1, 0))
    env.from_plugin("socket.connect", (None, ("192.0.2.9", 443)))
    (record,) = env.records()
    assert record["target"] == "192.0.2.9:443"


# ---------------------------------------------------------------- judging


def test_granted_permissions_are_allowed(tmp_path):
    env = Env(tmp_path, granted=(FS_READ,))
    env.from_plugin("open", (str(env.outside / "a.txt"), "r", 0))
    env.from_plugin("open", (str(env.outside / "a.txt"), "w", os.O_WRONLY))
    allowed, refused = env.records()
    assert allowed["verdict"] == "allow" and allowed["reason"] is None
    assert refused["verdict"] == "would_deny"


def test_master_switch_on_is_never_refused(tmp_path):
    env = Env(tmp_path, enforced=False)
    env.from_plugin("socket.connect", (None, ("192.0.2.1", 1)))
    assert env.records()[0]["verdict"] == "allow"


def test_no_snapshot_counts_as_denied(tmp_path):
    env = Env(tmp_path)
    env.auditor.set_permissions(PluginPermissions())
    env.from_plugin("socket.connect", (None, ("192.0.2.1", 1)))
    record = env.records()[0]
    assert (record["verdict"], record["reason"]) == ("would_deny", "denied")


def test_grants_pushed_later_are_used(env):
    env.permissions.apply({**_snapshot((NETWORK_CONNECT,)), "revision": 2})
    env.from_plugin("socket.connect", (None, ("192.0.2.1", 1)))
    assert env.records()[0]["verdict"] == "allow"


# ---------------------------------------------------------------- refusal switch


def test_refusal_switch_off_never_raises(env):
    assert system_audit.REFUSES_SYSTEM_USES is False
    env.from_plugin("open", (str(env.outside / "a.txt"), "w", os.O_WRONLY))
    assert env.records()[0]["enforcing"] is False


def test_refusal_switch_on_raises_for_unauthorised_uses_only(tmp_path, monkeypatch):
    monkeypatch.setattr(system_audit, "REFUSES_SYSTEM_USES", True)
    env = Env(tmp_path, granted=(FS_READ,))
    env.from_plugin("open", (str(env.outside / "a.txt"), "r", 0))  # granted
    with pytest.raises(SystemPermissionDeniedError) as caught:
        env.from_plugin("open", (str(env.outside / "a.txt"), "w", os.O_WRONLY))
    assert isinstance(caught.value, PermissionError)
    assert caught.value.permission == FS_WRITE and caught.value.reason == "undecided"
    assert env.records()[-1]["enforcing"] is True
    # Exempt uses are never refused.
    env.from_plugin("open", (str(env.data_dir / "a.txt"), "w", os.O_WRONLY))
    env.from_host("open", (str(env.outside / "b.txt"), "w", os.O_WRONLY))


# ---------------------------------------------------------- thread origins


@pytest.fixture
def threads(env, monkeypatch):
    """What ``install`` sets up, undone after the test."""
    from concurrent.futures import thread as pool

    monkeypatch.setattr(threading.Thread, "start", system_audit.wrap_thread_start(threading.Thread.start))
    monkeypatch.setattr(pool._WorkItem, "__init__", system_audit.wrap_work_item_init(pool._WorkItem.__init__))
    monkeypatch.setattr(system_audit, "_installed", env.auditor)
    return env


def _handler(label):
    from plugin.core import context

    return context._IN_HANDLER.set(label)


def test_a_thread_plugin_code_started_is_the_plugins(threads):
    env = threads
    target = str(env.outside / "a.txt")
    token = _handler("plugin_entry.sync")
    try:
        # The thread runs library code only: nothing of the plugin's on its stack.
        env.plugin.start(env.other.call, env.auditor.hook, "open", (target, "r", 0))
    finally:
        from plugin.core import context

        context._IN_HANDLER.reset(token)
    (record,) = env.records()
    assert record["flags"] == ["plugin_thread"] and record["handler"] == "plugin_entry.sync"
    assert record["enforcing"] is False


def test_a_thread_started_outside_any_handler_has_no_handler(threads):
    env = threads
    env.plugin.start(env.other.call, env.auditor.hook, "open", (str(env.outside / "a.txt"), "r", 0))
    (record,) = env.records()
    assert record["flags"] == ["plugin_thread"] and record["handler"] is None


def test_a_thread_a_library_starts_for_the_plugin_is_the_plugins(threads):
    env = threads
    # Plugin -> library -> thread; and a thread started from that thread by a library.
    env.plugin.call(lambda *_: env.other.start(env.other.call, env.auditor.hook, "open",
                                               (str(env.outside / "a.txt"), "r", 0)), None, None)
    env.plugin.start(env.other.start, env.other.call, env.auditor.hook, "open", (str(env.outside / "b.md"), "r", 0))
    assert [record["flags"] for record in env.records()] == [["plugin_thread"], ["plugin_thread"]]


def test_host_threads_are_not_the_plugins(threads):
    env = threads
    env.host.start(env.other.call, env.auditor.hook, "open", (str(env.outside / "a.txt"), "r", 0))
    # A thread started with neither on the stack (e.g. by a library at import time).
    env.other.start(env.other.call, env.auditor.hook, "open", (str(env.outside / "b.md"), "r", 0))
    assert [record["flags"] for record in env.records()] == [["unattributed"], ["unattributed"]]
    assert all(record["handler"] is None for record in env.records())


def test_a_pool_job_is_whoever_submitted_it(threads):
    from concurrent.futures import ThreadPoolExecutor

    env = threads
    hook = env.auditor.hook
    with ThreadPoolExecutor(max_workers=1) as executor:
        # The plugin submits first, so its job starts the pool's only worker.
        env.plugin.submit(executor, env.other.call, hook, "open", (str(env.outside / "a.txt"), "r", 0))
        # The host's job then runs on that same worker thread.
        env.host.submit(executor, env.other.call, hook, "open", (str(env.outside / "b.md"), "r", 0))
        # Submitted with neither on the stack: not the worker's starter either.
        executor.submit(env.other.call, hook, "open", (str(env.outside / "c.csv"), "r", 0)).result()
    first, second, third = env.records()
    assert first["flags"] == ["plugin_thread"]
    assert second["flags"] == ["unattributed"] and third["flags"] == ["unattributed"]


def test_a_host_pass_through_executor_keeps_the_submitter(threads):
    env = threads
    hook = env.auditor.hook
    with env.host.pass_through_executor(system_audit) as executor:
        env.plugin.submit(executor, env.other.call, hook, "open", (str(env.outside / "a.txt"), "r", 0))
        env.host.submit(executor, env.other.call, hook, "open", (str(env.outside / "b.md"), "r", 0))
    # Without the mark, the host's submit is who submitted it.
    with env.host.plain_executor() as executor:
        env.plugin.submit(executor, env.other.call, hook, "open", (str(env.outside / "c.csv"), "r", 0))
    assert [record["flags"] for record in env.records()] == [["plugin_thread"], ["unattributed"], ["unattributed"]]


def test_the_runtime_default_executor_passes_jobs_through():
    from plugin.core import host

    assert host._ContextCopyingThreadPoolExecutor.submit.__code__ in system_audit._PASS_THROUGH


def test_asyncio_to_thread_from_plugin_code_is_the_plugins(threads):
    import asyncio

    env = threads
    code = '''
import asyncio
async def go(fn, *args):
    await asyncio.to_thread(fn, *args)
'''
    path = env.plugin_dir / "aio.py"
    path.write_text(code, encoding="utf-8")
    plugin_aio = _load(path, f"fake_plugin_aio_{id(env)}")
    asyncio.run(plugin_aio.go(env.other.call, env.auditor.hook, "open", (str(env.outside / "a.txt"), "r", 0)))
    (record,) = env.records()
    assert record["flags"] == ["plugin_thread"]


def test_the_event_loop_boundary_still_holds(threads):
    env = threads
    # On this (main / test) thread, nobody noted as its starter: a library
    # task stays unattributed, as before.
    env.host.run(env.other.connect_via_inner_task(env.auditor.hook, "socket.connect", (None, ("192.0.2.1", 443))))
    # A loop the plugin runs on a thread it started: the library task there
    # is on the plugin's thread.
    env.plugin.start(env.other.run_loop_with_inner_task, env.auditor.hook, "socket.connect",
                     (None, ("192.0.2.2", 443)))
    first, second = env.records()
    assert first["flags"] == ["unattributed"] and second["flags"] == ["plugin_thread"]


def test_a_loop_inside_a_pool_job_is_the_jobs(threads):
    from concurrent.futures import ThreadPoolExecutor

    env = threads
    hook, run = env.auditor.hook, env.other.run_loop_with_inner_task
    # The plugin's job starts the only worker; the host's job then runs an
    # event loop on it: its library task is the host job's, not the plugin's.
    with ThreadPoolExecutor(max_workers=1) as executor:
        env.plugin.submit(executor, int)
        env.host.submit(executor, run, hook, "socket.connect", (None, ("192.0.2.1", 443)))
    # The other way round: a host-started worker, a plugin job running a loop.
    with ThreadPoolExecutor(max_workers=1) as executor:
        env.host.submit(executor, int)
        env.plugin.submit(executor, run, hook, "socket.connect", (None, ("192.0.2.2", 443)))
    first, second = env.records()
    assert first["flags"] == ["unattributed"] and second["flags"] == ["plugin_thread"]


def test_plugin_thread_uses_are_never_refused(threads, monkeypatch):
    env = threads
    monkeypatch.setattr(system_audit, "REFUSES_SYSTEM_USES", True)
    raised = []

    def use():
        try:
            env.other.call(env.auditor.hook, "open", (str(env.outside / "a"), "w", os.O_WRONLY))
        except Exception as exc:
            raised.append(exc)

    env.plugin.start(use)
    assert raised == []
    (record,) = env.records()
    assert record["verdict"] == "would_deny" and record["enforcing"] is False
    assert record["flags"] == ["plugin_thread"]


def test_a_deactivated_auditor_notes_no_origin(threads):
    env = threads
    env.auditor.deactivate()
    worker = threading.Thread(target=lambda: None)
    env.plugin.call(lambda *_: worker.start(), None, None)
    worker.join()
    assert not hasattr(worker, "_neko_audit_origin")


# ---------------------------------------------------------------- hook rules


def test_unattributed_uses_are_recorded_but_never_refused(env, monkeypatch):
    monkeypatch.setattr(system_audit, "REFUSES_SYSTEM_USES", True)
    raised = []

    def use():
        try:
            env.other.call(env.auditor.hook, "open", (str(env.outside / "a"), "w", os.O_WRONLY))
        except Exception as exc:
            raised.append(exc)

    worker = threading.Thread(target=use)
    worker.start()
    worker.join()
    assert raised == []
    (record,) = env.records()
    assert record["verdict"] == "would_deny" and record["enforcing"] is False
    assert env.auditor.errors == 0


def test_hook_never_sends_and_a_thread_flushes(env):
    sender_threads = []
    env.auditor._sender = lambda message: (sender_threads.append(threading.get_ident()), env.sent.append(message))
    env.from_plugin("open", (str(env.outside / "a.txt"), "r", 0))
    assert env.sent == []  # nothing crosses the process boundary from the hook
    env.auditor.start()
    env.auditor.close(timeout=5)
    (message,) = env.sent
    assert message["type"] == "SYSTEM_AUDIT" and len(message["items"]) == 1 and message["dropped"] == 0
    assert sender_threads == [env.auditor._thread.ident] != [threading.get_ident()]


def test_hook_does_not_reenter(env):
    nested = []

    class OpeningPermissions:
        def _peek(self, permission):
            # A grant lookup that itself raises an audited event.
            nested.append(permission)
            env.from_plugin("open", (str(env.outside / "nested.txt"), "r", 0))
            return None

    env.auditor.set_permissions(OpeningPermissions())
    env.from_plugin("open", (str(env.outside / "a.txt"), "r", 0))
    assert nested == [FS_READ]
    assert [r["target"].rsplit("/", 1)[-1] for r in env.records()] == ["*.txt"]


def test_sender_thread_is_never_audited(env):
    env.auditor._internal_threads.add(threading.get_ident())
    env.from_plugin("open", (str(env.outside / "a.txt"), "r", 0))
    assert env.records() == []


def test_hook_errors_are_counted_not_raised(env):
    class Broken:
        def _peek(self, permission):
            raise RuntimeError("boom")

    env.auditor.set_permissions(Broken())
    env.from_plugin("open", (str(env.outside / "a.txt"), "r", 0))
    assert env.auditor.errors == 1


def test_queue_is_bounded(env, monkeypatch):
    monkeypatch.setattr(system_audit, "QUEUE_LIMIT", 3)
    for index in range(5):
        env.from_plugin("open", (str(env.outside / f"d{index}" / "a.txt"), "r", 0))
    assert len(env.records()) == 3 and env.auditor.dropped == 2
    env.auditor.flush()
    assert env.sent[0]["dropped"] == 2 and env.auditor.dropped == 0


def test_a_use_dropped_on_a_full_queue_is_tried_again(env, monkeypatch):
    monkeypatch.setattr(system_audit, "QUEUE_LIMIT", 1)
    env.from_plugin("open", (str(env.outside / "a" / "x.txt"), "r", 0))
    env.from_plugin("open", (str(env.outside / "b" / "x.txt"), "r", 0))  # full: dropped
    env.auditor.flush()
    env.from_plugin("open", (str(env.outside / "b" / "x.txt"), "r", 0))
    assert [r["target"].rsplit("/", 2)[-2] for r in env.records()] == ["b"]


def test_close_with_a_stuck_sender_counts_the_queue_as_lost(env):
    release, sending = threading.Event(), threading.Event()

    def stuck(_message):
        sending.set()
        release.wait(5)

    env.auditor._sender = stuck
    for index in range(system_audit.BATCH_SIZE + 3):
        env.from_plugin("open", (str(env.outside / f"d{index}" / "x.txt"), "r", 0))
    env.auditor.start()
    assert sending.wait(5)  # the sender took the first batch and blocks in send
    env.auditor.close(timeout=0.2)
    assert env.auditor.dropped >= 3 and env.records() == []
    release.set()


def test_the_hook_takes_no_lock_to_wake_the_sender(env, monkeypatch):
    # Any Event / Lock used from the hook would show up as a call here.
    calls = []

    class Spy:
        def __init__(self, *args, **kwargs):
            calls.append("created")

        def __getattr__(self, name):
            calls.append(name)
            return lambda *a, **k: None

    monkeypatch.setattr(system_audit.threading, "Event", Spy)
    monkeypatch.setattr(system_audit.threading, "Lock", Spy)
    monkeypatch.setattr(system_audit.threading, "Condition", Spy)
    for index in range(system_audit.BATCH_SIZE + 1):
        env.from_plugin("open", (str(env.outside / f"d{index}" / "x.txt"), "r", 0))
    assert calls == [] and len(env.records()) == system_audit.BATCH_SIZE + 1


def test_failed_send_counts_the_batch_as_lost(env):
    def full(_message):
        raise OSError("uplink busy")

    env.auditor._sender = full
    env.from_plugin("open", (str(env.outside / "a.txt"), "r", 0))
    env.auditor.flush()
    assert env.auditor.dropped == 1 and env.records() == []


def test_deactivated_auditor_does_nothing(env):
    env.auditor.deactivate()
    env.from_plugin("open", (str(env.outside / "a.txt"), "r", 0))
    assert env.records() == []


# ---------------------------------------------------------------- helpers

# On Windows a rooted path without a drive gets the current drive.
_POSIX = pytest.mark.skipif(os.name == "nt", reason="POSIX path semantics")


@pytest.mark.parametrize(
    ("path", "directory", "expected"),
    [
        ("{home}/Documents/diary/2026/secret plans.docx", False, "~/Documents/diary/2026/*.docx"),
        ("{home}/a/b/c/d/e.txt", False, "~/a/b/…/d/*.txt"),
        pytest.param("/home/someone/x/key", False, "/home/<user>/x/*", marks=_POSIX),
        pytest.param("/mnt/c/Users/alice/x.txt", False, "/mnt/c/…/<user>/*.txt", marks=_POSIX),
        pytest.param("/etc/ssh", True, "/etc/ssh", marks=_POSIX),
        pytest.param("/srv/data/archive.tar.verylongextension", False, "/srv/data/*", marks=_POSIX),
    ],
)
def test_redact_path(tmp_path, path, directory, expected):
    home = str(tmp_path / "me")
    assert redact_path(path.format(home=home), directory=directory, home=home) == expected


def test_redact_windows_user_directory():
    if os.name != "nt":
        pytest.skip("Windows path semantics")
    assert redact_path(r"C:\Users\someone\x.txt", home=r"D:\h") == "C:/Users/<user>/*.txt"
    assert redact_path(r"E:\Data\Users\someone\x.txt", home=r"D:\h") == "E:/Data/Users/<user>/*.txt"


def test_program_name():
    assert program_name(["/usr/bin/python3", "-c", "x"]) == "python3"
    assert program_name("/opt/My App/tool") == "tool"
    assert program_name("/opt/My App/tool --x", command_line=True) == "My"
    assert program_name('"/opt/My App/tool" --x', command_line=True) == "tool"
    assert program_name('"/opt/My  Tool" --x', command_line=True) == "My  Tool"  # blanks kept
    assert program_name(Path("/opt/tool")) == "tool"
    assert program_name(None) == "<unknown>"
    assert program_name("") == "<unknown>"


# ---------------------------------------------------------------- real hook

DRIVER = r'''
import json, os, socket, subprocess, sys, threading
sys.path.insert(0, {repo!r})
from plugin.core import system_audit
from plugin.sdk.shared.permissions.runtime import PluginPermissions

mode = sys.argv[1]
plugin_dir, data_dir, outside = {plugin_dir!r}, {data_dir!r}, {outside!r}
permissions = PluginPermissions()
granted = {{"system.fs:read"}} if mode == "refuse" else set()
permissions.apply({{"revision": 1, "states": {{
    p: {{"status": "granted" if p in granted else "undecided", "background": False, "enforced": True}}
    for p in system_audit.AUDITED_PERMISSIONS}}}})
sent = []
auditor = system_audit.SystemAuditor(plugin_dir=plugin_dir, exempt_dirs=[data_dir],
                                     project_root={repo!r}, permissions=permissions, sender=sent.append)
if mode == "refuse":
    system_audit.REFUSES_SYSTEM_USES = True
system_audit.install(auditor)
result = {{}}
if mode == "environment":
    key = "NEKO_TEST_ENV_VISIBILITY"
    result["hidden"] = (os.getenv(key) is None and key not in os.environ and not dict(os.environ)
                        and len(os.environ) == 0 and key not in repr(os.environ))
    permissions.apply({{"revision": 2, "states": {{
        "system.env:read": {{"status": "granted", "background": False, "enforced": True}}
    }}}})
    result["visible"] = os.environ[key] == "test marker" and key in list(os.environ)
    permissions.apply({{"revision": 3, "states": {{
        "system.env:read": {{"status": "denied", "background": False, "enforced": True}}
    }}}})
    result["revoked"] = os.getenv(key, "missing") == "missing"
elif mode == "observe":
    open(os.path.join(outside, "w.txt"), "w").close()
    open(os.path.join(outside, "w.txt")).close()
    open(os.path.join(data_dir, "own.txt"), "w").close()
    os.listdir(outside)
    subprocess.run([sys.executable, "-c", "pass"], check=True)
    server = socket.socket(); server.bind(("127.0.0.1", 0)); server.listen()
    port = server.getsockname()[1]
    socket.create_connection(("localhost", port), timeout=5).close()
    server.close()
    # A module imported from a directory outside every exempt one: open_code
    # and the .pyc write happen inside importlib.
    sys.path.insert(0, {libdir!r})
    import helper_mod_for_audit
    # Cleaning its own data: rmtree's descriptor walk must not be recorded.
    import shutil
    os.makedirs(os.path.join(data_dir, "tree", "a", "b"))
    open(os.path.join(data_dir, "tree", "a", "b", "f.txt"), "w").close()
    shutil.rmtree(os.path.join(data_dir, "tree"))
elif mode == "threads":
    from concurrent.futures import ThreadPoolExecutor
    # Library-only targets (the builtin open): no plugin frame on those stacks.
    worker = threading.Thread(target=open, args=(os.path.join(outside, "t.thr"), "w"))
    worker.start(); worker.join()
    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(open, os.path.join(outside, "p.pool"), "w").result()
    # A thread host code starts.
    exec(compile("import threading\nt = threading.Thread(target=open, args=(p, 'w'))\nt.start(); t.join()",
                 "<string>", "exec"), {{"__name__": "plugin.fake_host", "p": os.path.join(outside, "h.host")}})
    # The runtime's loop: a host default executor that passes jobs through.
    import asyncio, concurrent.futures
    namespace = {{"__name__": "plugin.fake_runtime", "concurrent": concurrent, "system_audit": system_audit}}
    exec(compile(
        "class Forwarding(concurrent.futures.ThreadPoolExecutor):\n"
        "    @system_audit.pass_through\n"
        "    def submit(self, fn, /, *args, **kwargs):\n"
        "        return super().submit(fn, *args, **kwargs)\n",
        "<string>", "exec"), namespace)
    async def plugin_main():
        asyncio.get_running_loop().set_default_executor(namespace["Forwarding"]())
        await asyncio.to_thread(open, os.path.join(outside, "a.tothread"), "w")
        await asyncio.get_running_loop().run_in_executor(None, open, os.path.join(outside, "r.executor"), "w")
    asyncio.run(plugin_main())
elif mode in ("models", "models_fallback", "models_no_attribute"):
    # A plugin calling its model through ctx.models (the gateway mocked), then
    # making uses of its own, which must still be recorded.
    import asyncio
    from types import SimpleNamespace
    import httpx
    from openai import _base_client
    from plugin.sdk.shared.core import models as sdk_models

    def respond(request):
        return httpx.Response(200, json={{
            "id": "c", "object": "chat.completion", "created": 1, "model": "analysis",
            "choices": [{{"index": 0, "message": {{"role": "assistant", "content": "ok"}},
                          "finish_reason": "stop"}}]}})

    init = sdk_models._GatewayHttpClient.__init__
    sdk_models._GatewayHttpClient.__init__ = (
        lambda self, **kwargs: init(self, **kwargs, transport=httpx.MockTransport(respond)))

    async def plugin_main():
        models = sdk_models.PluginModels(SimpleNamespace(
            _model_gateway_base_url="http://127.0.0.1:9/v1", _model_gateway_token="token"))
        if mode == "models_no_attribute":
            # An openai release whose client has no ``_platform``: the SDK
            # sees no attribute to fill and must still warm the caches.
            prime = sdk_models._prime_platform
            sdk_models._prime_platform = lambda client: prime(SimpleNamespace())
            client = await models.get_client()
            result["platform"] = client._platform
        elif mode == "models_fallback":
            # An openai release where the private detector is gone: the SDK
            # can only warm the caches, and the client detects on its own.
            detect = _base_client.get_platform
            del _base_client.get_platform
            try:
                client = await models.get_client()
            finally:
                _base_client.get_platform = detect
            result["platform"] = client._platform
        else:
            client = await models.get_client()
            result["platform"] = str(client._platform)
        reply = await client.chat.completions.create(
            model="analysis", messages=[{{"role": "user", "content": "hi"}}])
        result["reply"] = reply.choices[0].message.content
        await models.aclose()

    asyncio.run(plugin_main())
    open(os.path.join(outside, "w.txt"), "w").close()
    open(os.path.join(outside, "w.txt")).close()
    subprocess.run([sys.executable, "-c", "pass"], check=True)
    async def plugin_thread_uses():
        await asyncio.to_thread(open, os.path.join(outside, "a.tothread"), "w")
    asyncio.run(plugin_thread_uses())
elif mode == "refuse":
    try:
        open(os.path.join(outside, "x.txt"), "w")
        result["write"] = "allowed"
    except system_audit.SystemPermissionDeniedError as exc:
        result["write"] = ["refused", exc.permission, isinstance(exc, PermissionError)]
    try:
        os.listdir(outside)
        result["read"] = "allowed"
    except PermissionError:
        result["read"] = "refused"
    open(os.path.join(data_dir, "own.txt"), "w").close()
    result["own"] = "allowed"
auditor.close(timeout=5)
result["records"] = [item for message in sent for item in message["items"]]
result["errors"] = auditor.errors
print("RESULT" + json.dumps(result))
'''


def _run_driver(tmp_path: Path, mode: str) -> dict:
    plugin_dir = tmp_path / "plugins" / "demo"
    data_dir = tmp_path / "data"
    outside = tmp_path / "outside"
    libdir = tmp_path / "libdir"
    for directory in (plugin_dir, data_dir, outside, libdir):
        directory.mkdir(parents=True, exist_ok=True)
    (libdir / "helper_mod_for_audit.py").write_text("X = 1\n", encoding="utf-8")
    driver = plugin_dir / "driver.py"
    driver.write_text(
        DRIVER.format(
            repo=str(REPO_ROOT), plugin_dir=str(plugin_dir), data_dir=str(data_dir),
            outside=str(outside), libdir=str(libdir),
        ),
        encoding="utf-8",
    )
    env = {**os.environ, "HOME": str(tmp_path / "home"), "NEKO_STORAGE_SELECTED_ROOT": str(tmp_path / "storage")}
    env["NEKO_TEST_ENV_VISIBILITY"] = "test marker"
    completed = subprocess.run(
        [sys.executable, str(driver), mode], capture_output=True, text=True, timeout=120, env=env, cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    line = next(line for line in completed.stdout.splitlines() if line.startswith("RESULT"))
    return json.loads(line[len("RESULT"):])


def test_real_hook_records_each_kind(tmp_path):
    result = _run_driver(tmp_path, "observe")
    assert result["errors"] == 0
    seen = {(r["permission"], r["event"], r["target"].rsplit("/", 1)[-1]) for r in result["records"]}
    assert (FS_WRITE, "open", "*.txt") in seen
    assert (FS_READ, "open", "*.txt") in seen
    assert (FS_READ, "os.listdir", "outside") in seen
    assert (PROCESS_SPAWN, "subprocess.Popen", Path(sys.executable).name) in seen
    connects = [r for r in result["records"] if r["permission"] == NETWORK_CONNECT]
    assert connects and all(r["target"].startswith(("localhost(127.0.0.1):", "localhost([::1]):")) for r in connects)
    # Nothing about the data directory, the interpreter or the import of the SDK.
    assert not [r for r in result["records"] if r["target"] in ("<fd>", "<dir_fd>") or "tree" in r["target"]]
    # rmtree opens subdirectories by relative name (cwd is not exempt here):
    # the only file opens recorded are the outside ones.
    opens = [r for r in result["records"] if r["event"] == "open"]
    assert opens and all(r["target"].endswith("/outside/*.txt") for r in opens), opens
    assert all(
        "own" not in r["target"] and "site-packages" not in r["target"] and "libdir" not in r["target"]
        for r in result["records"]
    )
    assert all(r["verdict"] == "would_deny" and r["enforcing"] is False for r in result["records"])


def test_real_hook_attributes_threads_the_plugin_starts(tmp_path):
    result = _run_driver(tmp_path, "threads")
    assert result["errors"] == 0
    flags = {r["target"].rsplit(".", 1)[-1]: r["flags"] for r in result["records"] if r["event"] == "open"}
    assert flags == {"thr": ["plugin_thread"], "pool": ["plugin_thread"], "host": ["unattributed"],
                     "tothread": ["plugin_thread"], "executor": ["plugin_thread"]}


@pytest.mark.parametrize("mode", ["models", "models_fallback", "models_no_attribute"])
def test_real_hook_does_not_count_the_model_client_s_platform_detection(tmp_path, mode):
    # The OpenAI SDK detects the platform on a client's first request (on
    # Linux: runs uname, reads os-release; on Windows: platform.uname()).
    # That is the SDK's work, not the plugin's: no record. The plugin's own
    # uses after it, including from a thread it starts, are still recorded.
    result = _run_driver(tmp_path, mode)
    assert result["errors"] == 0
    # Every record is one of the plugin's own uses below; nothing from the
    # model call (checked on the full set, so no batch can slip past). The
    # plugin's subprocess.run is made from its own frame (no flags); on
    # Windows it also raises _winapi.CreateProcess, whose command line may be
    # recorded as "<shell>". The SDK's detection would run on a pool thread
    # the plugin's request started (flagged plugin_thread).
    # The driver itself uses os.environ via the event loop and standard libraries.
    # Check platform work for file and process operations independently.
    stray = [r for r in result["records"]
             if r["permission"] != system_audit.ENV_READ
             and not ("/outside/" in r["target"] and r["target"].rsplit("/", 1)[-1] in ("*.txt", "*.tothread"))
             and not (r["permission"] == PROCESS_SPAWN and r["flags"] == []
                      and r["event"] in ("subprocess.Popen", "_winapi.CreateProcess"))]
    assert stray == []
    assert result["reply"] == "ok"
    if mode == "models":
        assert result["platform"] not in (None, "None")
    else:
        assert result["platform"] is None  # the client detected on its own
    seen = {(r["permission"], r["event"], r["target"].rsplit("/", 1)[-1], tuple(r["flags"]))
            for r in result["records"]}
    assert (FS_WRITE, "open", "*.txt", ()) in seen
    assert (FS_READ, "open", "*.txt", ()) in seen
    assert (PROCESS_SPAWN, "subprocess.Popen", Path(sys.executable).name, ()) in seen
    assert (FS_WRITE, "open", "*.tothread", ("plugin_thread",)) in seen


def test_real_hook_refuses_when_switched_on(tmp_path):
    result = _run_driver(tmp_path, "refuse")
    assert result["write"] == ["refused", FS_WRITE, True]
    assert result["read"] == "allowed"  # granted
    assert result["own"] == "allowed"  # data directory
    assert not (tmp_path / "outside" / "x.txt").exists()
    refused = [r for r in result["records"] if r["verdict"] == "would_deny"]
    assert [r["enforcing"] for r in refused] == [True]


def test_environment_reads_follow_live_grants_without_recording_names_or_values(tmp_path):
    result = _run_driver(tmp_path, "environment")
    assert result["hidden"] and result["visible"] and result["revoked"]
    assert result["errors"] == 0
    events = [r for r in result["records"] if r["permission"] == system_audit.ENV_READ]
    assert {r["enforcing"] for r in events} == {False, True}
    assert all(not r["target"] for r in events)
    assert "NEKO_TEST_ENV_VISIBILITY" not in str(events) and "test marker" not in str(events)


def test_launch_wiring_exempts_plugin_storage_and_uses_the_message_uplink(tmp_path, monkeypatch):
    from plugin.core import host

    installed = []
    monkeypatch.setattr(system_audit, "install", lambda auditor: installed.append(auditor) or auditor)
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path / "storage"))

    class Sender:
        def __init__(self):
            self.messages = []

        def put_nowait(self, message):
            self.messages.append(message)

    sender = Sender()
    config = tmp_path / "plugins" / "demo" / "plugin.toml"
    config.parent.mkdir(parents=True)
    permissions = PluginPermissions()
    from plugin import logging_config

    log_root = tmp_path / "logs"
    monkeypatch.setattr(
        logging_config, "resolve_plugin_log_directory",
        lambda *, log_subdir=None: log_root / log_subdir if log_subdir else log_root,
    )
    auditor = host._install_system_audit("demo", config, REPO_ROOT, permissions, sender, logger=None)
    # Only this plugin's own log files: the plugin log directory is shared by
    # all plugins, and the log root holds the host's logs and the audit too.
    from plugin.logging_layout import plugin_log_service_name
    from utils.logging_layout import log_filename

    shared = log_root / "plugin"
    assert os.path.normcase(str(shared)) not in auditor._exempt_dirs
    assert os.path.normcase(str(log_root)) not in auditor._exempt_dirs
    mine = log_filename(plugin_log_service_name("demo"))
    theirs = log_filename(plugin_log_service_name("other"))
    write = {"directory": False, "read": False}
    for name in (mine, mine + ".1", log_filename(plugin_log_service_name("demo"), kind="error")):
        assert auditor._fs_target(str(shared / name), **write) is None
    for path in (shared / theirs, shared / (theirs + ".1"), log_root / "plugin_call_audit" / "call_audit.jsonl",
                 log_root / mine):
        assert auditor._fs_target(str(path), **write) is not None, path
    assert auditor is installed[0] and auditor._permissions is permissions
    storage = os.path.normcase(str(tmp_path / "storage" / "plugins" / "demo"))
    assert storage in auditor._exempt_dirs
    assert os.path.normcase(str(config.parent)) in auditor._exempt_dirs
    auditor._sender({"type": "SYSTEM_AUDIT"})
    assert sender.messages == [{"type": "SYSTEM_AUDIT"}]
