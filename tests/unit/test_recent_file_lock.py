# -*- coding: utf-8 -*-
"""Regression tests for the recent.json file lock (issue #2528).

Covers the two defects the lock was introduced for:
(a) concurrent writers to the same recent.json overwrite each other / fail
    outright on Windows;
(b) a failed persist used to drop the batch on the floor — the next call
    reloaded the on-disk copy and the in-memory messages vanished.
"""
from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import logging
import os
import re
import sys
import threading
import time
import subprocess
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from memory.recent import CompressedRecentHistoryManager, _compute_review_capacity
from utils import recent_file
from utils.cloudsave_runtime import MaintenanceModeError
from utils.llm_client import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    messages_from_dict,
    messages_to_dict,
)

from tests.support.loop_waits import WaitBudget


def test_recent_file_lock_excludes_a_separate_process(tmp_path):
    """Main and legacy memory-server processes must share the same RMW fence."""
    path = tmp_path / 'recent.json'
    attempted, entered = tmp_path / 'attempted', tmp_path / 'entered'
    path.write_text('[]')
    script = '''
import json, sys
from pathlib import Path
from utils.recent_file import recent_file_access, read_recent_text_unlocked, write_recent_payload_unlocked
path, attempted, entered = map(Path, sys.argv[1:])
attempted.write_text('ready')
with recent_file_access(path) as locked:
    entered.write_text('entered')
    rows = json.loads(read_recent_text_unlocked(locked))
    rows.append({'from': 'child'})
    write_recent_payload_unlocked(locked, rows)
'''
    process = None
    try:
        with recent_file.recent_file_access(path) as locked:
            process = subprocess.Popen([shutil.which('uv'), 'run', '--offline', '--no-sync', 'python', '-c',
                                        script, str(path), str(attempted), str(entered)],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            deadline = time.monotonic() + 10
            while not attempted.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(.01)
            assert attempted.exists()
            time.sleep(.2)
            assert not entered.exists(), 'another process entered the recent RMW critical section'
            recent_file.write_recent_payload_unlocked(locked, [{'from': 'parent'}])
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 0, (stdout, stderr)
        assert json.loads(path.read_text()) == [{'from': 'parent'}, {'from': 'child'}]
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.communicate()


@pytest.mark.skipif(not hasattr(os, 'getuid'), reason='POSIX ownership and permissions')
def test_recent_lock_directory_is_private_and_separated_by_user(tmp_path, monkeypatch):
    import stat
    monkeypatch.setattr(recent_file.tempfile, 'gettempdir', lambda: str(tmp_path))
    lock = recent_file.recent_file_lock(tmp_path / 'Role/recent.json')
    directory = Path(lock._file.lock_file).parent
    assert directory.name == f'neko-recent-locks-{os.getuid()}'
    with lock:
        info = directory.lstat()
        assert stat.S_IMODE(info.st_mode) == 0o700
        assert info.st_uid == os.getuid()
    uid = os.getuid()
    monkeypatch.setattr(recent_file.os, 'getuid', lambda: uid + 1)
    other = recent_file.recent_file_lock(tmp_path / 'Other/recent.json')
    assert Path(other._file.lock_file).parent != directory


@pytest.mark.skipif(not hasattr(os, 'getuid'), reason='POSIX ownership and permissions')
@pytest.mark.parametrize('unsafe', ['symlink', 'permissions', 'owner'])
def test_recent_lock_rejects_untrusted_directory_without_holding_thread_lock(tmp_path, monkeypatch, unsafe):
    from types import SimpleNamespace
    monkeypatch.setattr(recent_file.tempfile, 'gettempdir', lambda: str(tmp_path))
    lock = recent_file.recent_file_lock(tmp_path / 'Role/recent.json')
    directory = Path(lock._file.lock_file).parent
    target = tmp_path / 'unrelated'
    target.mkdir()
    marker = target / 'data'
    marker.write_bytes(b'unrelated user data')
    if unsafe == 'symlink':
        directory.symlink_to(target, target_is_directory=True)
    else:
        directory.mkdir(mode=0o700)
        if unsafe == 'permissions':
            directory.chmod(0o777)
        else:
            original = recent_file.os.lstat
            def foreign_owner(path, *args, **kwargs):
                info = original(path, *args, **kwargs)
                if os.fspath(path) == str(directory):
                    return SimpleNamespace(st_mode=info.st_mode, st_uid=os.getuid() + 1)
                return info
            monkeypatch.setattr(recent_file.os, 'lstat', foreign_owner)
    with pytest.raises(recent_file.RecentLockDirectoryError, match='unsafe recent lock directory'):
        with lock:
            pytest.fail('unsafe directory was used')
    assert not lock.locked()
    assert not lock._file.is_locked
    assert marker.read_bytes() == b'unrelated user data'
    assert list(target.iterdir()) == [marker]


def test_recent_lock_supports_platform_without_getuid(tmp_path, monkeypatch):
    monkeypatch.setattr(recent_file.tempfile, 'gettempdir', lambda: str(tmp_path))
    monkeypatch.delattr(recent_file.os, 'getuid', raising=False)
    monkeypatch.setattr(recent_file, '_WINDOWS_ACCOUNT', None)
    if sys.platform != 'win32':  # No token to read the SID from here.
        monkeypatch.setattr(recent_file, '_current_token_sid', lambda: 'S-1-5-21-1000-2000-3000-1001')
    lock = recent_file.recent_file_lock(tmp_path / 'Role/recent.json')
    name = Path(lock._file.lock_file).parent.name
    assert re.fullmatch(r'neko-recent-locks-[0-9a-f]{16}', name), name
    with lock:
        assert lock.locked()
    assert not lock.locked()


def _windows_lock_directory_name(tmp_path, monkeypatch, account):
    """The lock directory name a Windows account resolves, its SID lookup answering ``account``."""
    monkeypatch.delattr(recent_file.os, 'getuid', raising=False)
    monkeypatch.setattr(recent_file, '_WINDOWS_ACCOUNT', None)
    monkeypatch.setattr(recent_file, '_current_token_sid', lambda: account)
    recent_file._LOCKS.clear()
    lock = recent_file.recent_file_lock(tmp_path / 'Role/recent.json')
    with lock:  # Usable, not only named.
        assert lock.locked()
    return Path(lock._file.lock_file).parent.name


def test_recent_lock_directory_is_separated_by_windows_account(tmp_path, monkeypatch):
    """Accounts sharing one TEMP (a sandbox account inherits the user's) never share a lock directory."""
    monkeypatch.setattr(recent_file.tempfile, 'gettempdir', lambda: str(tmp_path))
    first = _windows_lock_directory_name(tmp_path, monkeypatch, 'S-1-5-21-1000-2000-3000-1001')
    second = _windows_lock_directory_name(tmp_path, monkeypatch, 'S-1-5-21-1000-2000-3000-1002')
    again = _windows_lock_directory_name(tmp_path, monkeypatch, 'S-1-5-21-1000-2000-3000-1001')
    assert first != second
    # Every process of one account must land in the same directory, or they stop excluding each other.
    assert first == again
    # The name every Windows account used to share.
    assert 'neko-recent-locks-user' not in {first, second}


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows account SID')
def test_windows_lock_directory_follows_the_token_not_the_environment(monkeypatch):
    output = subprocess.run(['whoami', '/user', '/fo', 'csv', '/nh'], capture_output=True, check=True).stdout
    expected = output.strip().rsplit(b',', 1)[1].strip(b'"').decode('ascii')
    # A sandbox account started with the user's environment still runs under its own token.
    monkeypatch.setenv('USERNAME', 'someone-else')
    monkeypatch.setattr(recent_file, '_WINDOWS_ACCOUNT', None)
    assert recent_file._current_token_sid() == expected
    assert recent_file._lock_account() == expected
    assert recent_file._lock_account_tag() == hashlib.sha256(expected.encode()).hexdigest()[:16]


def test_windows_lock_refuses_without_a_sid(tmp_path, monkeypatch):
    """No fallback lock: a process without its SID would lock apart from the rest of its account."""
    monkeypatch.setattr(recent_file.tempfile, 'gettempdir', lambda: str(tmp_path))
    monkeypatch.delattr(recent_file.os, 'getuid', raising=False)
    monkeypatch.setattr(recent_file, '_WINDOWS_ACCOUNT', None)
    monkeypatch.setattr(recent_file, '_current_token_sid', lambda: None)
    path = tmp_path / 'Role/recent.json'
    with pytest.raises(recent_file.RecentLockDirectoryError, match='Cannot read the account SID') as caught:
        with recent_file.recent_file_access(path):
            pytest.fail('entered the critical section without the account lock')
    assert isinstance(caught.value, PermissionError)
    # No lock directory of any other name, and no half-registered lock.
    assert list(tmp_path.iterdir()) == []
    assert recent_file._LOCKS == {}
    # A failed lookup is not cached: the next call reads the SID again.
    assert recent_file._WINDOWS_ACCOUNT is None
    sid = 'S-1-5-21-1000-2000-3000-1001'
    monkeypatch.setattr(recent_file, '_current_token_sid', lambda: sid)
    with recent_file.recent_file_access(path):
        pass
    assert [entry.name for entry in tmp_path.iterdir()] == [
        'neko-recent-locks-' + hashlib.sha256(sid.encode()).hexdigest()[:16]
    ]


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows ACLs')
def test_windows_lock_directory_inherits_the_temp_acl(tmp_path, monkeypatch):
    """Not mode=0o700: its owner-only DACL locks normal launches out after one run as administrator.

    A process run as administrator makes the Administrators group the owner of what it
    creates, and a normal launch of the same account holds that group deny-only.
    """
    import win32security  # pywin32, a Windows dependency of the project.

    se_dacl_protected, inherited_ace = 0x1000, 0x10
    monkeypatch.setattr(recent_file.tempfile, 'gettempdir', lambda: str(tmp_path))
    lock = recent_file.recent_file_lock(tmp_path / 'Role/recent.json')
    with lock:
        directory = os.path.dirname(lock._file.lock_file)
    # GetNamedSecurityInfo, not GetFileSecurity: the latter drops the INHERITED_ACE flag.
    descriptor = win32security.GetNamedSecurityInfo(
        directory, win32security.SE_FILE_OBJECT, win32security.DACL_SECURITY_INFORMATION,
    )
    control, _ = descriptor.GetSecurityDescriptorControl()
    dacl = descriptor.GetSecurityDescriptorDacl()
    ace_flags = [dacl.GetAce(index)[0][1] for index in range(dacl.GetAceCount())]
    # Not protected, so it takes rules from TEMP: mode=0o700 sets a protected SYSTEM/
    # Administrators/OWNER RIGHTS DACL instead (Python 3.11.10+; earlier ones ignore the
    # mode on Windows). Which rules TEMP hands down, and whether all of them come out
    # flagged as inherited, differs from machine to machine.
    assert not control & se_dacl_protected
    assert any(flags & inherited_ace for flags in ace_flags), ace_flags


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows junctions')
def test_recent_lock_rejects_a_junction_in_place_of_its_directory(tmp_path, monkeypatch):
    """A junction passes S_ISDIR, and one re-pointed mid-lock would split the lock in two."""
    monkeypatch.setattr(recent_file.tempfile, 'gettempdir', lambda: str(tmp_path))
    lock = recent_file.recent_file_lock(tmp_path / 'Role/recent.json')
    directory = Path(lock._file.lock_file).parent
    target = tmp_path / 'elsewhere'
    target.mkdir()
    subprocess.run(['cmd', '/c', 'mklink', '/J', str(directory), str(target)], capture_output=True, check=True)
    try:
        with pytest.raises(recent_file.RecentLockDirectoryError, match='unsafe recent lock directory'):
            with lock:
                pytest.fail('lock taken through a junction')
        assert not lock.locked() and lock._holder is None
        assert list(target.iterdir()) == []
    finally:
        os.rmdir(directory)  # Removes the junction only, never what it points to.


def test_recent_lock_names_a_file_in_place_of_its_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(recent_file.tempfile, 'gettempdir', lambda: str(tmp_path))
    lock = recent_file.recent_file_lock(tmp_path / 'Role/recent.json')
    directory = Path(lock._file.lock_file).parent
    directory.write_bytes(b'not a directory')
    with pytest.raises(recent_file.RecentLockDirectoryError, match='unsafe recent lock directory') as caught:
        with lock:
            pytest.fail('lock taken without its directory')
    assert str(directory) in str(caught.value)
    assert isinstance(caught.value.__cause__, (FileExistsError, NotADirectoryError))
    assert not lock.locked() and lock._holder is None
    assert directory.read_bytes() == b'not a directory'


@pytest.mark.parametrize('stage', ['directory', 'lock file'])
def test_recent_lock_names_an_inaccessible_directory(tmp_path, monkeypatch, stage):
    monkeypatch.setattr(recent_file.tempfile, 'gettempdir', lambda: str(tmp_path))
    lock = recent_file.recent_file_lock(tmp_path / 'Role/recent.json')
    directory = os.path.dirname(lock._file.lock_file)
    denied = PermissionError(errno.EACCES, 'Access is denied', lock._file.lock_file)

    def deny(*args, **kwargs):
        raise denied

    with monkeypatch.context() as patch:
        if stage == 'directory':
            patch.setattr(recent_file.os, 'makedirs', deny)
        else:
            patch.setattr(lock, '_acquire_file', deny)
        with pytest.raises(recent_file.RecentLockDirectoryError) as caught:
            with lock:
                pytest.fail('lock taken without a usable directory')
    message = str(caught.value)
    where = 'a lock file in the recent lock directory' if stage == 'lock file' else 'the recent lock directory'
    assert f'Permission denied on {where} {directory} ' in message
    assert f'(account {recent_file._lock_account()})' in message
    assert 'Access is denied' in message
    assert isinstance(caught.value, PermissionError)
    assert caught.value.errno == errno.EACCES
    assert caught.value.__cause__ is denied
    assert not lock.locked() and lock._holder is None
    with lock:  # Nothing was left half-held.
        assert lock.locked()


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows ACLs')
def test_recent_lock_names_a_directory_this_account_cannot_create_files_in(tmp_path, monkeypatch):
    """The failure seen in production: filelock's bare ``[WinError 5]`` on the lock file."""
    monkeypatch.setattr(recent_file.tempfile, 'gettempdir', lambda: str(tmp_path))
    lock = recent_file.recent_file_lock(tmp_path / 'Role/recent.json')
    directory = os.path.dirname(lock._file.lock_file)
    os.makedirs(directory)
    sid = recent_file._current_token_sid()
    assert sid
    icacls = shutil.which('icacls') or 'icacls'
    subprocess.run([icacls, directory, '/deny', f'*{sid}:(WD)'], capture_output=True, check=True)
    try:
        with pytest.raises(recent_file.RecentLockDirectoryError) as caught:
            with lock:
                pytest.fail('lock taken in a directory that refuses new files')
    finally:
        subprocess.run([icacls, directory, '/remove:d', f'*{sid}'], capture_output=True, check=True)
    message = str(caught.value)
    assert f'recent lock directory {directory} ' in message
    # The original error keeps the lock file it was refused on.
    assert 'Original error: PermissionError: [WinError 5] ' in message
    assert os.path.basename(lock._file.lock_file) in message
    assert getattr(caught.value.__cause__, 'winerror', None) == 5
    assert not lock.locked()
    with lock:
        assert lock.locked()


# ─────────────── fixtures / helpers ───────────────


@pytest.fixture(autouse=True)
def _reset_recent_file_locks():
    """Clear the module-level lock registry around every test.

    Each test uses its own ``tmp_path``, so keys never collide; this only keeps
    a leaked/held lock from one test out of the next one.
    """
    recent_file._LOCKS.clear()
    recent_file._PENDING.clear()
    recent_file._REDIRECTS.clear()
    recent_file._DELETED.clear()
    recent_file._GENERATIONS.clear()
    recent_file._CONTENT_VERSIONS.clear()
    yield
    recent_file._LOCKS.clear()
    recent_file._PENDING.clear()
    recent_file._REDIRECTS.clear()
    recent_file._DELETED.clear()
    recent_file._GENERATIONS.clear()
    recent_file._CONTENT_VERSIONS.clear()


@pytest.fixture(autouse=True)
def _patch_cloudsave(monkeypatch):
    monkeypatch.setattr(
        "memory.recent.assert_cloudsave_writable",
        lambda *a, **kw: None,
    )


class _FakeConfig:
    """Only supplies the character recent path that update_history needs."""

    def __init__(self, character_name: str, recent_path: str):
        self._character_name = character_name
        self._recent_path = recent_path

    async def aget_character_data(self):
        return (None, None, None, None, {}, None, None, None,
                {self._character_name: self._recent_path})

    def get_character_data(self):
        return (None, None, None, None, {}, None, None, None,
                {self._character_name: self._recent_path})


def _make_manager(tmp_path: Path, character_name: str = "Xiaoba", *, path: str | None = None):
    recent_path = path or str(tmp_path / "recent.json")
    mgr = object.__new__(CompressedRecentHistoryManager)
    mgr._config_manager = _FakeConfig(character_name, recent_path)
    mgr.max_history_length = 4
    mgr.compress_threshold = 5
    mgr.log_file_path = {character_name: recent_path}
    mgr.name_mapping = {"human": "Master", "ai": character_name, "system": "SYSTEM_MESSAGE"}
    mgr.user_histories = {}
    return mgr, character_name, recent_path


def _write_disk(path: str, messages: list) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(messages_to_dict(messages), f, ensure_ascii=False)


@pytest.mark.unit
def test_authoritative_replace_invalidates_unreadable_manager_cache(
    tmp_path, monkeypatch,
):
    """A transient read failure must not resurrect content removed by another writer."""
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, [HumanMessage(content="removed-by-browser")])
    assert [m.content for m in asyncio.run(mgr.aget_recent_history(name))] == [
        "removed-by-browser"
    ]

    recent_file.write_recent_payload(path, [])
    monkeypatch.setattr(
        recent_file,
        "read_recent_text_unlocked",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            PermissionError("simulated sharing violation")
        ),
    )

    assert asyncio.run(mgr.aget_recent_history(name)) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cancelled_recent_mutation_waits_for_worker_completion():
    """Cancelling the awaiter must not detach a submitted file mutation."""
    from memory.recent import _await_recent_mutation_to_completion

    worker_entered = threading.Event()
    release_worker = threading.Event()

    def _mutation():
        worker_entered.set()
        assert release_worker.wait(3)

    operation = asyncio.create_task(
        _await_recent_mutation_to_completion(_mutation)
    )
    assert await asyncio.to_thread(worker_entered.wait, 3)
    operation.cancel()
    await asyncio.sleep(0.05)
    assert not operation.done()

    release_worker.set()
    with pytest.raises(asyncio.CancelledError):
        await operation


def _read_disk(path: str) -> list:
    with open(path, encoding="utf-8") as f:
        return messages_from_dict(json.load(f))


def _widen_write_window(monkeypatch, seconds: float = 0.02):
    """Make each persist take measurably long so interleaving is reachable.

    Without this the read-modify-write is a handful of microseconds and a 2-core
    CI box would almost never schedule two workers inside it.
    """
    real = recent_file.atomic_write_json

    def _slow(path, payload, **kwargs):
        time.sleep(seconds)
        return real(path, payload, **kwargs)

    monkeypatch.setattr(recent_file, "atomic_write_json", _slow)


def _run_on_private_loop(coro, executor: ThreadPoolExecutor | None = None):
    """Run *coro* on a throwaway event loop, optionally with its own default executor.

    tests/conftest.py applies nest_asyncio, whose ``asyncio.run()`` reuses the
    process-wide loop instead of creating one. A default executor installed on
    that loop would outlive the test, and once shut down it makes every later
    ``run_in_executor``/``to_thread`` in the same worker fail with "cannot
    schedule new futures after shutdown". The runner's teardown cancels
    leftover tasks, closes async generators and waits for the executor's
    threads before closing the loop, so nothing keeps running after the test.
    ``loop_factory`` keeps the runner from replacing (and later clearing) the
    thread's current event loop.
    """
    with asyncio.Runner(loop_factory=asyncio.new_event_loop) as runner:
        if executor is not None:
            runner.get_loop().set_default_executor(executor)
        return runner.run(coro)


def _run_with_wide_pool(coro_factory, workers: int = 8):
    """Run a coroutine with a default executor big enough for real concurrency.

    Python's default ``ThreadPoolExecutor`` is ``min(32, cpu+4)``; on a 2-core
    runner that is 6 workers, and queueing would hide the very interleaving
    these tests are about.
    """
    return _run_on_private_loop(coro_factory(), ThreadPoolExecutor(max_workers=workers))


# ─────────────── T1: concurrent update_history keeps every batch ───────────────


def test_concurrent_update_history_keeps_every_batch(tmp_path, monkeypatch):
    """Six concurrent appends against one file must all survive."""
    _widen_write_window(monkeypatch)
    mgr, name, path = _make_manager(tmp_path)
    batches = [[HumanMessage(content=f"batch-{i}")] for i in range(6)]

    async def _go():
        await asyncio.gather(*[
            mgr.update_history(batch, name, compress=False) for batch in batches
        ])

    _run_with_wide_pool(_go)

    disk = _read_disk(path)
    assert len(disk) == 6, f"每批都必须落盘，实际 {[m.content for m in disk]}"
    assert {m.content for m in disk} == {f"batch-{i}" for i in range(6)}
    assert [m.content for m in mgr.user_histories[name]] == [m.content for m in disk]
    assert mgr._pending_batches(name) == []


# ─────────────── T2: readers must not break writers (Windows) ───────────────


_HAMMER_WRITES = 20


def _hammer_readers_vs_writer(path: str, read_once) -> tuple[list[str], list[str]]:
    """Spin reader threads against a fixed number of writes; return (write, read) errors.

    Readers must spin rather than run a fixed count: a reader that finishes early
    leaves the writer alone and the collision window disappears. Measured on this
    box, spinning readers against unlocked reads fail 95/100 writes; with the
    lock in place, 0/100.
    """
    payload = [{"type": "human", "data": {"content": "x" * 300}} for _ in range(200)]
    recent_file.write_recent_payload(path, payload)

    stop = threading.Event()
    read_errors: list[str] = []
    write_errors: list[str] = []

    def _reader():
        while not stop.is_set():
            try:
                read_once()
            except Exception as exc:  # noqa: BLE001 - Tests must see every exception.
                read_errors.append(repr(exc))

    def _writer():
        try:
            for _ in range(_HAMMER_WRITES):
                try:
                    recent_file.write_recent_payload(path, payload)
                except Exception as exc:  # noqa: BLE001
                    write_errors.append(repr(exc))
        finally:
            stop.set()

    threads = [threading.Thread(target=_reader, daemon=True) for _ in range(3)]
    threads.append(threading.Thread(target=_writer))
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert stop.is_set(), "writer 没跑完，用例本身失效"
    return write_errors, read_errors


@pytest.mark.skipif(os.name != "nt", reason="裸读打断 os.replace 是 Windows 专属回归")
def test_locked_readers_do_not_break_concurrent_writers(tmp_path):
    """Readers take the same lock, so concurrent reads cannot fail the writers.

    On Windows a plain ``open()`` on the target makes ``os.replace`` raise
    PermissionError even with file_utils' busy-retry enabled. CI runs on
    windows-latest, so this actually executes there.
    """
    path = str(tmp_path / "recent.json")
    write_errors, read_errors = _hammer_readers_vs_writer(
        path, lambda: recent_file.read_recent_text(path),
    )
    assert write_errors == [], f"读者进锁后写不该失败，实际 {write_errors[:3]}"
    assert read_errors == [], f"读也不该失败，实际 {read_errors[:3]}"


@pytest.mark.skipif(os.name != "nt", reason="裸读打断 os.replace 是 Windows 专属回归")
def test_manager_reads_go_through_the_file_lock(tmp_path):
    """The manager's own read path must be inside the lock, not just the writes."""
    mgr, name, path = _make_manager(tmp_path)
    write_errors, read_errors = _hammer_readers_vs_writer(
        path, lambda: mgr._read_history_locked(path, name),
    )
    assert write_errors == [], f"manager 的读必须进锁，实际写失败 {write_errors[:3]}"
    assert read_errors == [], f"读也不该失败，实际 {read_errors[:3]}"


def test_concurrent_readers_and_writers_lose_nothing(tmp_path, monkeypatch):
    """End-to-end: mixed aget/update over one file loses no batch."""
    _widen_write_window(monkeypatch, seconds=0.01)
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, [HumanMessage(content="seed")])

    async def _go():
        writers = [
            mgr.update_history([HumanMessage(content=f"w{i}")], name, compress=False)
            for i in range(6)
        ]
        readers = [mgr.aget_recent_history(name) for _ in range(6)]
        return await asyncio.gather(*writers, *readers)

    _run_with_wide_pool(_go, workers=16)

    disk = _read_disk(path)
    assert len(disk) == 7, f"seed + 6 批全部必须在盘上，实际 {len(disk)}"
    assert mgr._pending_batches(name) == [], "任何一次写失败都会在 pending 里留痕"


def test_waiting_writer_is_rejected_after_character_delete(tmp_path):
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, [HumanMessage(content="old")])
    lock = recent_file.recent_file_lock(path)
    lock.acquire()
    errors = []

    def _waiting_writer():
        try:
            asyncio.run(mgr.update_history(
                [HumanMessage(content="stale-writer")], name, compress=False,
            ))
        except recent_file.RecentFileDeletedError as exc:
            errors.append(exc)

    writer = threading.Thread(target=_waiting_writer)
    writer.start()
    time.sleep(0.05)
    Path(path).unlink()
    recent_file.mark_recent_deleted([path])
    lock.release()
    writer.join(3)

    assert not writer.is_alive()
    assert len(errors) == 1
    assert not Path(path).exists()
    with recent_file.recent_file_lock(path):
        assert recent_file.get_recent_pending_unlocked(path) == []

    recent_file.clear_recent_deletions([path])
    asyncio.run(mgr.update_history(
        [HumanMessage(content="new-character")], name, compress=False,
    ))
    assert [message.content for message in _read_disk(path)] == ["new-character"]


def test_waiting_writer_through_renamed_alias_is_rejected_after_delete(tmp_path):
    old_path = tmp_path / "A" / "recent.json"
    new_path = tmp_path / "B" / "recent.json"
    new_path.parent.mkdir(parents=True)
    recent_file.write_recent_payload(new_path, [])
    recent_file.redirect_recent_paths([old_path], new_path)
    lock = recent_file.recent_file_lock(new_path)
    lock.acquire()
    errors = []

    def _waiting_writer():
        try:
            recent_file.write_recent_payload(old_path, [{"content": "stale"}])
        except recent_file.RecentFileDeletedError as exc:
            errors.append(exc)

    writer = threading.Thread(target=_waiting_writer)
    writer.start()
    time.sleep(0.05)
    redirects, deletion_scope, _ = (
        recent_file.fence_recent_deletions_and_clear_redirects([new_path])
    )
    new_path.unlink()
    lock.release()
    writer.join(3)

    assert not writer.is_alive()
    assert len(errors) == 1
    assert os.path.normcase(os.path.abspath(old_path)) in deletion_scope
    assert os.path.normcase(os.path.abspath(new_path)) in deletion_scope
    assert redirects
    assert not old_path.exists()
    assert not new_path.exists()


def test_reused_name_rejects_writer_waiting_on_old_redirect_target(tmp_path):
    old_path = tmp_path / "A" / "recent.json"
    renamed_path = tmp_path / "B" / "recent.json"
    renamed_path.parent.mkdir(parents=True)
    recent_file.write_recent_payload(renamed_path, [{"content": "old-character"}])
    recent_file.redirect_recent_paths([old_path], renamed_path)
    lock = recent_file.recent_file_lock(renamed_path)
    lock.acquire()
    errors = []

    def _old_writer():
        try:
            recent_file.write_recent_payload(old_path, [{"content": "delayed-old-turn"}])
        except recent_file.RecentFileDeletedError as exc:
            errors.append(exc)

    writer = threading.Thread(target=_old_writer)
    writer.start()
    time.sleep(0.05)
    recent_file.activate_recent_paths([old_path])
    recent_file.write_recent_payload(old_path, [{"content": "new-character"}])
    lock.release()
    writer.join(3)

    assert not writer.is_alive()
    assert len(errors) == 1
    assert json.loads(old_path.read_text(encoding="utf-8")) == [
        {"content": "new-character"},
    ]
    assert json.loads(renamed_path.read_text(encoding="utf-8")) == [
        {"content": "old-character"},
    ]


def test_update_captures_generation_before_first_await(tmp_path):
    """A write blocked on config refresh must retain its starting identity."""
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, [HumanMessage(content="old-character")])
    config_entered = threading.Event()
    release_config = threading.Event()

    class _BlockingConfig(_FakeConfig):
        memory_dir = tmp_path

        async def aget_character_data(self):
            config_entered.set()
            assert await asyncio.to_thread(release_config.wait, 3)
            return await super().aget_character_data()

    mgr._config_manager = _BlockingConfig(name, path)
    errors = []

    def _waiting_writer():
        try:
            asyncio.run(mgr.update_history(
                [HumanMessage(content="pre-activation-turn")], name, compress=False,
            ))
        except recent_file.RecentFileDeletedError as exc:
            errors.append(exc)

    writer = threading.Thread(target=_waiting_writer)
    writer.start()
    assert config_entered.wait(3)

    recent_file.activate_recent_paths([path])
    recent_file.write_recent_payload(
        path, messages_to_dict([HumanMessage(content="authoritative-import")]),
    )
    release_config.set()
    writer.join(3)

    assert not writer.is_alive()
    assert len(errors) == 1
    assert [message.content for message in _read_disk(path)] == ["authoritative-import"]
    assert recent_file.get_recent_pending(path) == []


def test_async_read_cannot_reset_a_new_identity_after_config_await(tmp_path):
    """A stale reader must not repair malformed bytes owned by a new identity."""
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, [HumanMessage(content="old-character")])
    config_entered = threading.Event()
    release_config = threading.Event()
    result = []

    class _BlockingConfig(_FakeConfig):
        memory_dir = tmp_path

        async def aget_character_data(self):
            config_entered.set()
            assert await asyncio.to_thread(release_config.wait, 3)
            return await super().aget_character_data()

    mgr._config_manager = _BlockingConfig(name, path)
    reader = threading.Thread(
        target=lambda: result.extend(asyncio.run(mgr.aget_recent_history(name))),
    )
    reader.start()
    assert config_entered.wait(3)

    recent_file.activate_recent_paths([path])
    malformed = "{new-identity-malformed"
    Path(path).write_text(malformed, encoding="utf-8")
    release_config.set()
    reader.join(3)

    assert not reader.is_alive()
    assert result == []
    assert Path(path).read_text(encoding="utf-8") == malformed


def test_sync_read_cannot_reset_a_new_identity_during_config_fetch(tmp_path):
    """A stale synchronous reader must not repair bytes after identity activation."""
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, [HumanMessage(content="old-character")])
    config_entered = threading.Event()
    release_config = threading.Event()
    result = []

    class _BlockingConfig(_FakeConfig):
        memory_dir = tmp_path

        def get_character_data(self):
            config_entered.set()
            assert release_config.wait(3)
            return super().get_character_data()

    mgr._config_manager = _BlockingConfig(name, path)
    reader = threading.Thread(
        target=lambda: result.extend(mgr.get_recent_history(name)),
    )
    reader.start()
    assert config_entered.wait(3)

    recent_file.activate_recent_paths([path])
    malformed = "{new-sync-identity-malformed"
    Path(path).write_text(malformed, encoding="utf-8")
    release_config.set()
    reader.join(3)

    assert not reader.is_alive()
    assert result == []
    assert Path(path).read_text(encoding="utf-8") == malformed


def test_generation_rollback_restores_only_pretransaction_writers(tmp_path):
    """Rollback accepts the restored cohort and rejects the transient cohort."""
    path = tmp_path / "Role" / "recent.json"
    path.parent.mkdir()
    recent_file.write_recent_payload(path, [])
    path_lock = recent_file.recent_file_lock(path)
    path_lock.acquire()
    entered: list[str] = []
    errors: dict[str, Exception] = {}

    def _access(label):
        try:
            with recent_file.recent_file_access(path):
                entered.append(label)
        except Exception as exc:  # noqa: BLE001 - asserted in the main thread
            errors[label] = exc

    before = threading.Thread(target=_access, args=("before",))
    before.start()
    time.sleep(0.05)
    redirects, scope, deleted, generations = recent_file.activate_recent_paths([path])
    transient_generation = recent_file.capture_recent_generation(path)
    during = threading.Thread(target=_access, args=("during",))
    during.start()
    time.sleep(0.05)

    recent_file.restore_recent_registry_state(
        list(scope), redirects, deleted, generations,
    )
    path_lock.release()
    before.join(3)
    during.join(3)

    assert entered == ["before"]
    assert isinstance(errors.get("during"), recent_file.RecentFileDeletedError)
    assert recent_file.capture_recent_generation(path)[1] == 0
    recent_file.activate_recent_paths([path])
    assert recent_file.capture_recent_generation(path) != transient_generation


def test_generation_token_cannot_be_reused_for_another_path(tmp_path):
    first = tmp_path / "A" / "recent.json"
    second = tmp_path / "B" / "recent.json"
    token = recent_file.capture_recent_generation(first)

    with pytest.raises(ValueError, match="different path"):
        with recent_file.recent_file_access(second, expected_generation=token):
            pass


def test_older_rollback_cannot_clobber_a_newer_activation(tmp_path):
    path = tmp_path / "Role" / "recent.json"
    first = recent_file.activate_recent_paths([path])
    newer = recent_file.activate_recent_paths([path])
    newer_token = recent_file.capture_recent_generation(path)

    with pytest.raises(recent_file.RecentGenerationConflictError):
        recent_file.restore_recent_registry_state(
            list(first[1]), first[0], first[2], first[3],
        )

    assert recent_file.capture_recent_generation(path) == newer_token
    recent_file.restore_recent_registry_state(
        list(newer[1]), newer[0], newer[2], newer[3],
    )
    assert recent_file.capture_recent_generation(path)[1] == first[3][
        recent_file._lock_key(path)
    ][1]


# ─────────────── T3: failed persist keeps the batch and flushes it later ───────────────


def test_failed_persist_keeps_batch_and_next_call_flushes_it(tmp_path, monkeypatch):
    """Defect (b): a failed write must not make the batch disappear."""
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, [HumanMessage(content="A"), HumanMessage(content="B")])

    real = recent_file.atomic_write_json
    state = {"failed": False}

    def _fail_once(p, payload, **kwargs):
        if not state["failed"]:
            state["failed"] = True
            raise OSError("simulated disk failure")
        return real(p, payload, **kwargs)

    monkeypatch.setattr(recent_file, "atomic_write_json", _fail_once)

    asyncio.run(mgr.update_history([HumanMessage(content="C")], name, compress=False))

    assert state["failed"] is True
    assert [m.content for m in _read_disk(path)] == ["A", "B"], "写失败 ⟹ 目标未被替换"
    assert [m.content for m in mgr.user_histories[name]] == ["A", "B", "C"]
    assert [m.content for m in mgr._pending_batches(name)] == ["C"]

    asyncio.run(mgr.update_history([HumanMessage(content="D")], name, compress=False))

    assert [m.content for m in _read_disk(path)] == ["A", "B", "C", "D"], \
        "下一次落盘必须把 C 补上，而不是让磁盘旧内容赢"
    assert mgr._pending_batches(name) == []


# ─────────────── CS-2: the compression splice re-reads under the lock ───────────────


def test_compression_splice_keeps_messages_appended_during_compression(tmp_path):
    """A batch persisted while the compression LLM runs must survive the splice.

    The appending writer is a SECOND manager instance (the UI editor, or the
    post-reload instance), so the compressing instance's in-memory view does not
    contain the new message. That is what forces the splice to re-read the file
    inside its critical section instead of trusting the pre-LLM view.
    """
    path = str(tmp_path / "recent.json")
    mgr_a, name, _ = _make_manager(tmp_path, path=path)
    mgr_b, _, _ = _make_manager(tmp_path, path=path)
    seeded = [HumanMessage(content=f"m{i}") for i in range(7)]
    _write_disk(path, seeded)

    gate = asyncio.Event()
    compressing = asyncio.Event()
    memo = SystemMessage(content="先前对话的备忘录: compressed")

    async def _blocking_compress(messages, character_name, detailed=False):
        compressing.set()
        await gate.wait()
        return (memo, "compressed")

    setattr(mgr_a, "compress_history", _blocking_compress)

    async def _go():
        captured = []

        async def _background_worker(ln, snapshot, ok, detailed, admission_generation):
            assert ok is False
            result = await mgr_a.compress_history(snapshot, ln, detailed)
            assert result is not None
            status = await mgr_a.merge_backup_memo(
                ln, snapshot, result[0], expected_generation=admission_generation,
            )
            captured.append(status)

        async def _run_deferred():
            background_tasks = []

            async def _on_done(*args):
                background_tasks.append(asyncio.create_task(_background_worker(*args)))

            await mgr_a.update_history(
                [HumanMessage(content="trigger")], name, compress=True, on_compress_done=_on_done,
            )
            assert len(background_tasks) == 1
            await asyncio.wait_for(compressing.wait(), timeout=5)
            await mgr_b.update_history([HumanMessage(content="Z")], name, compress=False)
            assert [m.content for m in _read_disk(path)][-1] == "Z"
            gate.set()
            await asyncio.wait_for(background_tasks[0], timeout=5)

        await _run_deferred()
        assert captured == ["merged"]

    asyncio.run(_go())

    final = [m.content for m in _read_disk(path)]
    # m0..m4 were compressed; m5/m6/trigger are neither in memo nor eligible for slicing away.
    assert final == [memo.content, "m5", "m6", "trigger", "Z"], \
        f"压缩期间落盘的消息与未压缩中段都必须保留，实际 {final}"


# ─────────────── T4: an unreadable file is never overwritten ───────────────


@pytest.mark.parametrize("invalid", ["{broken", "  ", "{}"])
def test_strict_history_preserves_invalid_disk_for_boundary_retry(tmp_path, monkeypatch, invalid):
    mgr, name, path = _make_manager(tmp_path)
    Path(path).write_text(invalid, encoding="utf-8")
    resets = []

    def denied(*args, **kwargs):
        resets.append(args)
        raise PermissionError("cannot replace recent history")

    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", denied)
        with pytest.raises(OSError, match="Cannot verify recent history"):
            asyncio.run(mgr.aget_recent_history(name, require_readable=True))
    # A retry must not reset the malformed file even if the write would now succeed.
    with pytest.raises(OSError, match="could not be read for settlement"):
        asyncio.run(mgr.update_history([], name, defer_summary=True, resume_boundary_id="saved"))
    assert not resets and name not in mgr.user_histories
    assert Path(path).read_text(encoding="utf-8") == invalid

    # Ordinary reads retain their recovery policy. A readable empty list is conclusive.
    assert asyncio.run(mgr.aget_recent_history(name)) == []
    assert json.loads(Path(path).read_text(encoding="utf-8")) == []
    assert asyncio.run(mgr.aget_recent_history(name, require_readable=True)) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", [b"{broken\r\n", b"", b"  ", b"{}", b"[null]", b"[\xff]\r\n"])
@pytest.mark.parametrize("empty", [True, False])
async def test_pending_boundary_recovers_only_on_repeated_corrupt_appends(tmp_path, damage, empty):
    from memory.recent import RecentHistoryPendingError, RecentSummaryBoundaryLostError

    mgr, name, path = _make_manager(tmp_path)
    Path(path).write_bytes(damage)
    initial = [] if empty else [HumanMessage("accepted")]
    with pytest.raises(RecentHistoryPendingError):
        await mgr.update_history(initial, name, compress=False, defer_summary=True, boundary_id="old")
    for index in range(2):
        with pytest.raises(RecentHistoryPendingError):
            await mgr.update_history([HumanMessage(str(index))], name, compress=False, defer_summary=True)
        # Neither a read nor a hot retry is permission to recover the file.
        await mgr.aget_recent_history(name)
        with pytest.raises(RecentHistoryPendingError):
            await mgr.update_history([], name, defer_summary=True, resume_boundary_id="old")
        assert Path(path).read_bytes() == damage
        assert not list(tmp_path.glob("recent.json.corrupt.*"))

    await mgr.update_history([HumanMessage("2")], name, compress=False, defer_summary=True)
    [backup] = tmp_path.glob("recent.json.corrupt.*")
    assert backup.read_bytes() == damage
    saved = _read_disk(path)
    assert [m.content for m in saved] == [m.content for m in initial] + ["0", "1", "2"]
    marked = [m.content for m in saved if m.metadata.get(recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY) == "old"]
    assert marked == ([] if empty else ["accepted"])
    pending = mgr._pending_batches(name)
    assert not pending and not pending.replaces_boundary
    if empty:
        with pytest.raises(RecentSummaryBoundaryLostError):
            await mgr.update_history([], name, defer_summary=True, resume_boundary_id="old")
    else:
        await mgr.update_history([], name, defer_summary=True, resume_boundary_id="old")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "io", "changed", "backup", "replace"])
async def test_full_queue_keeps_corruption_progress_without_accepting_overflow(tmp_path, monkeypatch, failure):
    from memory.recent import RECENT_PENDING_MAX_ITEMS, RecentHistoryCapacityError, RecentHistoryPendingError

    mgr, name, path = _make_manager(tmp_path)
    damage = b"[null]"
    Path(path).write_bytes(damage)
    accepted = [str(i) for i in range(RECENT_PENDING_MAX_ITEMS)]
    with pytest.raises(RecentHistoryPendingError):
        await mgr.update_history([HumanMessage(s) for s in accepted], name, compress=False, defer_summary=True)
    with pytest.raises(RecentHistoryPendingError):
        await mgr.update_history([], name, compress=False, defer_summary=True, boundary_id="old")

    async def rejected():
        with pytest.raises(RecentHistoryCapacityError):
            await mgr.update_history([HumanMessage("retry")], name, compress=False, defer_summary=True)
        queued = mgr._pending_batches(name)
        assert [m.content for m in queued] == accepted
        assert queued[-1].metadata[recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY] == "old"
        assert Path(path).read_bytes() == damage

    def unavailable(*args, **kwargs):
        raise PermissionError("busy")

    await rejected()
    await rejected()
    if failure == "changed":
        damage = b"[true]"
        Path(path).write_bytes(damage)
    if failure == "io":
        with monkeypatch.context() as fault:
            fault.setattr(recent_file, "read_recent_text_unlocked", unavailable)
            await rejected()
    if failure in {"changed", "io"}:
        # A different file or an actual I/O failure restarts the count.
        await rejected()
        await rejected()
    assert not list(tmp_path.glob("recent.json.corrupt.*"))
    if failure in {"backup", "replace"}:
        with monkeypatch.context() as fault:
            if failure == "backup":
                fault.setattr("utils.file_utils.atomic_write_bytes", unavailable)
            else:
                fault.setattr(recent_file, "write_recent_payload_unlocked", unavailable)
            await rejected()

    await mgr.update_history([HumanMessage("retry")], name, compress=False, defer_summary=True)
    [backup] = tmp_path.glob("recent.json.corrupt.*")
    assert backup.read_bytes() == damage
    saved = _read_disk(path)
    assert [m.content for m in saved] == [*accepted, "retry"]
    assert [m.content for m in saved if m.metadata.get(recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY)] == [accepted[-1]]
    assert not mgr._pending_batches(name)


def test_authoritative_clear_removes_only_own_recovery_copies(tmp_path, monkeypatch):
    path = tmp_path / "recent.json"
    other = tmp_path / "Other" / "recent.json"
    other.parent.mkdir()
    for target, raw in [(path, b"{broken"), (path, b"\xff"), (other, b"{broken")]:
        target.write_bytes(raw)
        with recent_file.recent_file_access(target) as locked:
            assert recent_file.backup_corrupt_recent_unlocked(locked, raw)
    backups = list(tmp_path.glob("recent.json.corrupt.*.bak"))
    assert len(backups) == 2
    [neighbor] = other.parent.glob("recent.json.corrupt.*.bak")
    unrelated = [tmp_path / name for name in (
        "recent.json.corrupt.0000000000000000.bak", "recent.json.corrupt.manual.bak",
        "recent.json.bak", "startup.json.corrupt.1234567890abcdef.bak",
    )]
    for file in unrelated:
        file.write_bytes(b"unrelated")
    if os.name != "nt":
        link = tmp_path / f"recent.json.corrupt.{hashlib.sha256(b'unrelated').hexdigest()[:16]}.bak"
        link.symlink_to(unrelated[0])

    # Normal writes, internal resets, and a stale clear cannot erase the backups.
    with recent_file.recent_file_access(path) as locked:
        recent_file.write_recent_payload_unlocked(locked, [])
    recent_file.write_recent_payload(path, [{"content": "current"}])
    generation = recent_file.capture_recent_generation(path)
    recent_file.activate_recent_paths([path])
    with pytest.raises(recent_file.RecentFileDeletedError):
        recent_file.write_recent_payload(path, [], expected_generation=generation)

    def denied(*args, **kwargs):
        raise PermissionError("busy")

    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", denied)
        with pytest.raises(PermissionError):
            recent_file.write_recent_payload(path, [])
    assert all(file.exists() for file in backups)
    recent_file.write_recent_payload(path, [])
    assert not any(file.exists() for file in backups)
    assert neighbor.read_bytes() == b"{broken"
    assert all(file.read_bytes() == b"unrelated" for file in unrelated)
    if os.name != "nt":
        assert link.is_symlink()


def test_repeated_clear_requires_directory_sync_even_when_backup_is_already_gone(tmp_path, monkeypatch):
    from utils import file_utils

    path = tmp_path / "recent.json"
    path.write_bytes(b"{broken")
    with recent_file.recent_file_access(path) as locked:
        assert recent_file.backup_corrupt_recent_unlocked(locked, b"{broken")
    [backup] = tmp_path.glob("recent.json.corrupt.*.bak")

    def fail_sync(directory):
        raise OSError(errno.EIO, "directory sync failed")

    with monkeypatch.context() as fault:
        fault.setattr(file_utils, "_fsync_directory", fail_sync)
        for _ in range(2):
            with pytest.raises(recent_file.RecentBackupCleanupError) as failed:
                recent_file.write_recent_payload(path, [])
            assert failed.value.errno == errno.EIO
            assert not backup.exists()
            assert json.loads(path.read_bytes()) == []
    recent_file.write_recent_payload(path, [])


def test_clear_reports_backup_unlink_failure_without_replaying_cleared_pending(tmp_path, monkeypatch):
    path = tmp_path / "recent.json"
    path.write_bytes(b"{broken")
    with recent_file.recent_file_access(path) as locked:
        assert recent_file.backup_corrupt_recent_unlocked(locked, b"{broken")
        recent_file.set_recent_pending_unlocked(locked, [HumanMessage("pending")])
    [backup] = tmp_path.glob("recent.json.corrupt.*.bak")
    unlink = os.unlink

    def deny_backup(filename, *args, **kwargs):
        if Path(filename) == backup:
            raise PermissionError("busy")
        return unlink(filename, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(os, "unlink", deny_backup)
        with pytest.raises(recent_file.RecentBackupCleanupError) as failed:
            recent_file.write_recent_payload(path, [])
        assert isinstance(failed.value.__cause__, PermissionError)
    assert json.loads(path.read_bytes()) == []
    assert not recent_file.get_recent_pending(path)
    assert backup.exists()
    recent_file.write_recent_payload(path, [])
    assert not backup.exists()


def _refuse_recent_io(*args, **kwargs):
    raise PermissionError("history busy")


async def _clear_persona_in_other_process(path, cutoff):
    from tests.process_isolation import child_process_env

    await asyncio.to_thread(subprocess.run, [
        sys.executable, "-c",
        "import sys\nfrom utils.recent_file import write_recent_payload\n"
        "write_recent_payload(sys.argv[1], [], retire_context=sys.argv[2])",
        path, cutoff,
    ], check=True, timeout=15, env=child_process_env(Path(path).parent))


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["read", "write"])
async def test_persona_clear_retires_split_server_disk_only_settlement(tmp_path, monkeypatch, failure):
    """A repeated greeting in the next persona must not inherit the old settlement."""
    from memory.recent import RecentHistoryPendingError

    mgr, name, path = _make_manager(tmp_path)
    old = recent_file.next_recent_context()
    cutoff = recent_file.next_recent_context()
    live = recent_file.next_recent_context()
    await mgr.update_history([HumanMessage("hello")], name, compress=False, recent_context=old)

    with monkeypatch.context() as fault:
        operation = "read_recent_text_unlocked" if failure == "read" else "write_recent_payload_unlocked"
        fault.setattr(recent_file, operation, _refuse_recent_io)
        with pytest.raises(RecentHistoryPendingError):
            await mgr.update_history([], name, defer_summary=True, boundary_id="old", recent_context=old)
    pending = recent_file.get_recent_pending(path)
    assert not pending and pending.disk_boundary_id == "old"
    assert pending.disk_boundary_anchor.startswith("file:" if failure == "read" else "row:")

    await _clear_persona_in_other_process(path, cutoff)
    await mgr.update_history([HumanMessage("hello")], name, compress=False, recent_context=live)
    await mgr.update_history([AIMessage("live")], name, compress=False, recent_context=live)
    assert json.loads(Path(path).read_bytes()) == messages_to_dict([HumanMessage("hello"), AIMessage("live")])
    assert not recent_file.get_recent_pending(path).replaces_boundary


@pytest.mark.asyncio
@pytest.mark.parametrize("retired", [True, False])
async def test_failed_persona_clear_filters_disk_boundary_separately_from_tail(tmp_path, monkeypatch, retired):
    """The cutoff can commit before a clear fails to replace the file."""
    from memory.recent import RecentHistoryPendingError

    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, [HumanMessage("hello")])
    old = recent_file.next_recent_context()
    cutoff = recent_file.next_recent_context()
    context = old if retired else recent_file.next_recent_context()

    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", _refuse_recent_io)
        with pytest.raises(RecentHistoryPendingError):
            await mgr.update_history([], name, defer_summary=True, boundary_id="mark", recent_context=context)
        await mgr.update_history([AIMessage("separate")], name, compress=False)
        with pytest.raises(PermissionError):
            await asyncio.to_thread(recent_file.write_recent_payload, path, [], retire_context=cutoff)

    pending = recent_file.get_recent_pending(path)
    assert [row.content for row in pending] == ["separate"]
    assert pending.disk_boundary_id == (None if retired else "mark")
    assert (pending.disk_boundary_anchor is None) == retired
    assert pending.disk_boundary_context == (None if retired else context)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["cache", "renew", "settle"])
async def test_persona_clear_retires_split_server_pending_without_dropping_new_rows(tmp_path, monkeypatch, action):
    """The legacy memory server owns pending rows in another process."""
    from memory.recent import RecentHistoryPendingError

    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, [])
    old = recent_file.next_recent_context()
    cutoff = recent_file.next_recent_context()
    live = recent_file.next_recent_context()
    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", _refuse_recent_io)
        await mgr.update_history([HumanMessage("old")], name, compress=False, recent_context=old)
        if action != "cache":
            tail = [AIMessage("old reply")] if action == "renew" else []
            with pytest.raises(RecentHistoryPendingError):
                await mgr.update_history(tail, name, defer_summary=True, boundary_id="old", recent_context=old)
            pending = recent_file.get_recent_pending(path)
            assert pending[-1].metadata[recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY] == "old"
            assert old not in json.dumps(messages_to_dict(pending))
        await mgr.update_history([HumanMessage("separate")], name, compress=False)
        before = ["old", "old reply", "separate"] if action == "renew" else ["old", "separate"]
        assert [row.content for row in recent_file.get_recent_pending(path)] == before

    await _clear_persona_in_other_process(path, cutoff)
    assert [row.content for row in recent_file.get_recent_pending(path)] == ["separate"]
    await mgr.update_history([HumanMessage("live")], name, compress=False, recent_context=live)
    expected = messages_to_dict([HumanMessage("separate"), HumanMessage("live")])
    # An empty settlement belonging to the retired lane cannot stamp the live tail.
    await mgr.update_history([], name, boundary_id="stale", defer_summary=True, recent_context=old)
    await mgr.update_history([HumanMessage("old")], name, compress=False, recent_context=old)
    assert json.loads(Path(path).read_bytes()) == expected
    assert not recent_file.get_recent_pending(path)
    # A fresh main server and another character have independent write orders.
    with recent_file.recent_file_access(path) as locked:
        assert not recent_file.is_retired_recent_context_unlocked(locked, "a" * 32 + ":0")
    with recent_file.recent_file_access(tmp_path / "other.json") as locked:
        assert not recent_file.is_retired_recent_context_unlocked(locked, old)


@pytest.mark.parametrize("damage", ["bytes", "receipt"])
def test_persona_clear_does_not_require_readable_history_or_optional_receipts(tmp_path, damage):
    path = tmp_path / "recent.json"
    path.write_bytes(b"\xff" if damage == "bytes" else b"[]")
    if damage == "receipt":
        (tmp_path / ".recent.json.write-receipts.json").write_bytes(b"{broken")
    old = recent_file.next_recent_context()
    recent_file.write_recent_payload(path, [], retire_context=old)
    assert json.loads(path.read_bytes()) == []
    with recent_file.recent_file_access(path) as locked:
        assert recent_file.is_retired_recent_context_unlocked(locked, old)


@pytest.mark.asyncio
async def test_cleanup_retry_preserves_backup_reused_by_later_recovery(tmp_path, monkeypatch):
    from memory.recent import RecentHistoryPendingError

    mgr, name, path = _make_manager(tmp_path)
    damage = b"{broken"
    for raw in (damage, b"{other"):
        Path(path).write_bytes(raw)
        with recent_file.recent_file_access(path) as locked:
            assert recent_file.backup_corrupt_recent_unlocked(locked, raw)
    copies = {p.read_bytes(): p for p in tmp_path.glob("recent.json.corrupt.*.bak")}
    unlink = os.unlink

    def busy(target, *args, **kwargs):
        if Path(target) in copies.values():
            raise PermissionError("backup busy")
        return unlink(target, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(os, "unlink", busy)
        with pytest.raises(recent_file.RecentBackupCleanupError) as failed:
            recent_file.write_recent_payload(path, [])
    scope = failed.value.scope
    assert scope is not None and set(scope) == {p.name for p in copies.values()}

    # Identical damage later reuses a verified copy without allocating another.
    Path(path).write_bytes(damage)
    with pytest.raises(RecentHistoryPendingError):
        await mgr.update_history([], name, defer_summary=True, boundary_id="later")
    for i in range(2):
        with pytest.raises(RecentHistoryPendingError):
            await mgr.update_history([HumanMessage(str(i))], name, compress=False, defer_summary=True)
    await mgr.update_history([HumanMessage("2")], name, compress=False, defer_summary=True)
    assert [m.content for m in _read_disk(path)] == ["0", "1", "2"]
    with recent_file.recent_file_access(path) as locked:
        recent_file.clear_recovery_backups_unlocked(locked, retry_scope=scope)
    assert not copies[b"{other"].exists()
    assert copies[damage].read_bytes() == damage
    recent_file.write_recent_payload(path, [])
    assert not copies[damage].exists()


@pytest.mark.parametrize("frozen", [False, True])
def test_backup_reuse_requires_a_distinct_revision_even_on_coarse_storage(tmp_path, monkeypatch, frozen):
    from tests.fake_clock import patch_module_clock

    path = tmp_path / "recent.json"
    raw = b"{broken"
    path.write_bytes(raw)
    with recent_file.recent_file_access(path) as locked:
        assert recent_file.backup_corrupt_recent_unlocked(locked, raw)
        [backup] = tmp_path.glob("recent.json.corrupt.*.bak")
        tick = 2_000_000_000
        base = backup.stat().st_mtime_ns // tick * tick
        os.utime(backup, ns=(base, base))
        original = backup.stat()
        utime = os.utime

        def coarse_clock(target, *args, **kwargs):
            if isinstance(target, str) and Path(target) == backup:
                if frozen:
                    return
                atime, mtime = kwargs["ns"]
                kwargs["ns"] = atime, mtime // tick * tick
            utime(target, *args, **kwargs)

        patch_module_clock(monkeypatch, recent_file, time_ns=lambda: base)
        monkeypatch.setattr(os, "utime", coarse_clock)
        assert recent_file.backup_corrupt_recent_unlocked(locked, raw) is not frozen
        assert (backup.stat().st_mtime_ns > original.st_mtime_ns) is not frozen
        assert path.read_bytes() == backup.read_bytes() == raw


@pytest.mark.asyncio
@pytest.mark.parametrize("sync_failure", [None, "file", "directory"])
async def test_retry_syncs_existing_corrupt_backup_without_another_copy(tmp_path, monkeypatch, sync_failure):
    from memory.recent import RecentHistoryPendingError
    from utils import file_utils

    mgr, name, path = _make_manager(tmp_path)
    raw = b"{broken" * 4096
    Path(path).write_bytes(raw)
    with pytest.raises(RecentHistoryPendingError):
        await mgr.update_history([], name, defer_summary=True, boundary_id="old")

    def no_space(*args, **kwargs):
        raise OSError(errno.ENOSPC, "no space")

    # The backup was published but the first attempt to replace recent.json failed.
    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", no_space)
        for i in range(3):
            with pytest.raises(RecentHistoryPendingError):
                await mgr.update_history([HumanMessage(str(i))], name, compress=False, defer_summary=True)
    [backup] = tmp_path.glob("recent.json.corrupt.*.bak")
    identity = backup.stat()
    assert backup.read_bytes() == raw
    synced = []
    fsync, sync_directory = os.fsync, file_utils._fsync_directory

    def sync_file(fd):
        if os.path.samestat(os.fstat(fd), identity):
            synced.append("file")
            if sync_failure == "file":
                raise OSError(errno.EIO, "file sync failed")
        fsync(fd)

    def sync_parent(directory):
        if Path(directory) == tmp_path:
            synced.append("directory")
            if sync_failure == "directory":
                raise OSError(errno.EIO, "directory sync failed")
        sync_directory(directory)

    monkeypatch.setattr(file_utils, "atomic_write_bytes", no_space)
    with monkeypatch.context() as fault:
        fault.setattr(os, "fsync", sync_file)
        fault.setattr(file_utils, "_fsync_directory", sync_parent)
        if sync_failure:
            with pytest.raises(RecentHistoryPendingError):
                await mgr.update_history([HumanMessage("3")], name, compress=False, defer_summary=True)
            assert Path(path).read_bytes() == raw
            assert [m.content for m in mgr._pending_batches(name)] == list("0123")
        else:
            await mgr.update_history([HumanMessage("3")], name, compress=False, defer_summary=True)
    assert synced[:2] == (["file"] if sync_failure == "file" else ["file", "directory"])
    if sync_failure:
        await mgr.update_history([HumanMessage("4")], name, compress=False, defer_summary=True)
    assert [m.content for m in _read_disk(path)] == list("01234" if sync_failure else "0123")
    assert not mgr._pending_batches(name)
    assert backup.read_bytes() == raw


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["backup", "write", "fence", "io", "changed", "late-fence", "collision"])
async def test_corrupt_boundary_recovery_preserves_original_and_queue_on_failure(tmp_path, monkeypatch, fault):
    from memory.recent import RecentHistoryPendingError

    mgr, name, path = _make_manager(tmp_path)
    original = b"{broken"
    Path(path).write_bytes(original)
    with pytest.raises(RecentHistoryPendingError):
        await mgr.update_history([], name, compress=False, defer_summary=True, boundary_id="old")
    for i in range(2):
        await mgr.update_history([HumanMessage(str(i))], name, compress=False)

    def denied(*args, **kwargs):
        raise PermissionError("busy")

    with monkeypatch.context() as change:
        if fault == "backup":
            change.setattr("utils.file_utils.atomic_write_bytes", denied)
        elif fault == "write":
            change.setattr(recent_file, "write_recent_payload_unlocked", denied)
        elif fault == "fence":
            change.setattr("utils.character_memory.is_character_write_fenced", lambda _: True)
        elif fault == "io":
            change.setattr(recent_file, "read_recent_text_unlocked", denied)
        elif fault == "late-fence":
            def check_fence(*args, **kwargs):
                if list(tmp_path.glob("recent.json.corrupt.*")):
                    raise MaintenanceModeError("maintenance_readonly", operation="save")

            change.setattr("memory.recent.assert_cloudsave_writable", check_fence)
        elif fault == "collision":
            backup = Path(f"{path}.corrupt.{hashlib.sha256(original).hexdigest()[:16]}.bak")
            backup.write_bytes(b"unrelated")
        else:
            original = b"{changed"
            Path(path).write_bytes(original)
        with pytest.raises(RecentHistoryPendingError):
            await mgr.update_history([HumanMessage("2")], name, compress=False, defer_summary=True)
    assert Path(path).read_bytes() == original
    assert mgr._pending_batches(name).disk_boundary_id == "old"
    assert [m.content for m in mgr._pending_batches(name)] == ["0", "1", "2"]
    backups = list(tmp_path.glob("recent.json.corrupt.*"))
    if fault == "collision":
        assert backup.read_bytes() == b"unrelated"
        backup.unlink()
    else:
        assert [b.read_bytes() for b in backups] == ([original] if fault in {"write", "late-fence"} else [])
    for i in range(3, 6):
        await mgr.update_history([HumanMessage(str(i))], name, compress=False)
        if i == 3 and fault in {"io", "changed"}:
            assert Path(path).read_bytes() == original
    assert [m.content for m in _read_disk(path)] == list("012345")
    [backup] = tmp_path.glob("recent.json.corrupt.*")
    assert backup.read_bytes() == original


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", [b"{broken", b"  ", b"{}", b"[null]", b"[\xff]\r\n"])
async def test_strict_read_distinguishes_corruption_from_io_failure(tmp_path, monkeypatch, damage):
    from memory.recent import RecentHistoryCorruptError

    mgr, name, path = _make_manager(tmp_path)
    Path(path).write_bytes(damage)
    with pytest.raises(RecentHistoryCorruptError, match="Cannot verify recent history on disk"):
        await mgr.aget_recent_history(name, require_readable=True)

    def denied(*args, **kwargs):
        raise PermissionError("sharing violation")

    monkeypatch.setattr(recent_file, "read_recent_text_unlocked", denied)
    with pytest.raises(OSError, match="Cannot verify recent history on disk") as exc:
        await mgr.aget_recent_history(name, require_readable=True)
    assert not isinstance(exc.value, RecentHistoryCorruptError)
    assert Path(path).read_bytes() == damage
    assert not list(tmp_path.glob("recent.json.corrupt.*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["syntax", "permission"])
async def test_strict_history_read_diagnostics_exclude_private_text(tmp_path, monkeypatch, caplog, failure):
    from memory import recent

    mgr, name, path = _make_manager(tmp_path)
    monkeypatch.setattr(recent, "logger", logging.getLogger(__name__))
    if failure == "syntax":
        Path(path).write_bytes(b'["private-dialogue",\n  ]')
        expected = "line=2 column=3"
        error = recent.RecentHistoryCorruptError
    else:
        def denied(*args, **kwargs):
            raise PermissionError(errno.EACCES, "private-dialogue", "private-filename")

        monkeypatch.setattr(recent_file, "read_recent_text_unlocked", denied)
        expected = f"errno={errno.EACCES}"
        error = OSError

    with caplog.at_level(logging.DEBUG, logger=__name__), pytest.raises(error):
        await mgr.aget_recent_history(name, require_readable=True)
    assert expected in caplog.text
    assert "private-" not in caplog.text
    assert not any(r.exc_info for r in caplog.records if r.name == __name__)


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", ["depth", "integer"])
async def test_json_decoder_limits_preserve_bytes_until_boundary_recovery(tmp_path, limit):
    from memory.recent import RecentHistoryCorruptError, RecentHistoryPendingError

    mgr, name, path = _make_manager(tmp_path)
    if limit == "depth":
        levels = sys.getrecursionlimit() + 1
        raw = b"[" * levels + b"]" * levels
    else:
        digits = sys.get_int_max_str_digits()
        if not digits:
            pytest.skip("Interpreter has no decimal digit limit")
        raw = b"[" + b"7" * (digits + 1) + b"]"
    Path(path).write_bytes(raw)

    # Valid JSON beyond local decoder limits must not be reset on an ordinary read.
    assert await mgr.aget_recent_history(name) == []
    assert Path(path).read_bytes() == raw
    with pytest.raises(RecentHistoryCorruptError):
        await mgr.aget_recent_history(name, require_readable=True)
    with pytest.raises(RecentHistoryPendingError):
        await mgr.update_history([HumanMessage("accepted")], name, defer_summary=True, boundary_id="old")
    for i in range(2):
        with pytest.raises(RecentHistoryPendingError):
            await mgr.update_history([HumanMessage(str(i))], name, compress=False, defer_summary=True)
        assert Path(path).read_bytes() == raw
        assert not list(tmp_path.glob("recent.json.corrupt.*"))
    await mgr.update_history([HumanMessage("2")], name, compress=False, defer_summary=True)
    [backup] = tmp_path.glob("recent.json.corrupt.*")
    assert backup.read_bytes() == raw
    assert [m.content for m in _read_disk(path)] == ["accepted", "0", "1", "2"]
    assert not mgr._pending_batches(name)


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", [b"[null]", b"[\xff]\r\n"])
async def test_pending_recovery_requires_a_boundary_and_same_bytes(tmp_path, damage):
    from memory.recent import RecentHistoryPendingError

    mgr, name, path = _make_manager(tmp_path)
    original = Path(path)
    original.write_bytes(damage)
    for i in range(3):
        with pytest.raises(RecentHistoryPendingError):
            await mgr.update_history([HumanMessage(str(i))], name, compress=False, defer_summary=True)
        assert original.read_bytes() == damage
    with pytest.raises(RecentHistoryPendingError):
        await mgr.update_history([], name, defer_summary=True, boundary_id="old")
    for i in range(3, 5):
        with pytest.raises(RecentHistoryPendingError):
            await mgr.update_history([HumanMessage(str(i))], name, compress=False, defer_summary=True)
    # Keep the same inode, size and timestamps while changing the bytes.
    before = original.stat()
    changed = damage.replace(b"null", b"true").replace(b"\xff", b"\xfe")
    original.write_bytes(changed)
    os.utime(original, ns=(before.st_atime_ns, before.st_mtime_ns))
    for i in range(5, 7):
        with pytest.raises(RecentHistoryPendingError):
            await mgr.update_history([HumanMessage(str(i))], name, compress=False, defer_summary=True)
        assert original.read_bytes() == changed
        assert not list(tmp_path.glob("recent.json.corrupt.*"))
    await mgr.update_history([HumanMessage("7")], name, compress=False, defer_summary=True)
    [backup] = tmp_path.glob("recent.json.corrupt.*")
    assert backup.read_bytes() == changed
    assert [m.content for m in _read_disk(path)] == list("01234567")


def test_unreadable_file_never_writes_and_never_wipes(tmp_path, monkeypatch):
    """A transient read failure must not be laundered into "history is empty"."""
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, [HumanMessage(content="A"), HumanMessage(content="B")])
    before = Path(path).read_bytes()

    def _unreadable(p, **kwargs):
        raise PermissionError("simulated read failure")

    monkeypatch.setattr(recent_file, "read_recent_text_unlocked", _unreadable)

    # Fresh manager: no character in user_histories means unknown view, with no assumption
    # that history is already in memory.
    assert name not in mgr.user_histories

    asyncio.run(mgr.update_history([HumanMessage(content="C")], name, compress=False))

    assert Path(path).read_bytes() == before, "读不出来时绝不能写盘"
    assert [m.content for m in mgr._pending_batches(name)] == ["C"]


def test_unreadable_reads_keep_process_pending_visible_without_duplicates(tmp_path, monkeypatch):
    mgr, name, path = _make_manager(tmp_path)
    fresh_mgr, _, _ = _make_manager(tmp_path, path=path)
    _write_disk(path, [HumanMessage(content="disk")])

    def _write_failed(*args, **kwargs):
        raise PermissionError("simulated write failure")

    monkeypatch.setattr(recent_file, "atomic_write_json", _write_failed)
    asyncio.run(mgr.update_history([HumanMessage(content="pending-1")], name, compress=False))

    def _unreadable(*args, **kwargs):
        raise PermissionError("simulated read failure")

    monkeypatch.setattr(recent_file, "read_recent_text_unlocked", _unreadable)
    assert [m.content for m in asyncio.run(mgr.aget_recent_history(name))] == [
        "disk", "pending-1",
    ]
    assert [m.content for m in asyncio.run(fresh_mgr.aget_recent_history(name))] == [
        "pending-1",
    ]

    asyncio.run(mgr.update_history([HumanMessage(content="pending-2")], name, compress=False))
    assert [m.content for m in asyncio.run(mgr.aget_recent_history(name))] == [
        "disk", "pending-1", "pending-2",
    ]
    assert [m.content for m in asyncio.run(fresh_mgr.aget_recent_history(name))] == [
        "pending-1", "pending-2",
    ]


# ─────────────── T5: the invariant the no-dedup design rests on ───────────────


def test_directory_sync_failure_does_not_requeue_visible_messages(tmp_path, monkeypatch):
    from utils import file_utils

    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, [HumanMessage(content="A")])
    with recent_file.recent_file_access(path) as locked:
        before = recent_file.get_recent_content_version_unlocked(locked)

    def fail_sync(directory):
        raise OSError("injected directory sync failure")

    with monkeypatch.context() as patch:
        patch.setattr(file_utils, "_fsync_directory", fail_sync)
        asyncio.run(mgr.update_history([HumanMessage(content="B")], name, compress=False))

    assert [m.content for m in _read_disk(path)] == ["A", "B"]
    assert mgr._pending_batches(name) == []
    with recent_file.recent_file_access(path) as locked:
        assert recent_file.get_recent_content_version_unlocked(locked) == before + 1
    asyncio.run(mgr.update_history([HumanMessage(content="C")], name, compress=False))
    assert [m.content for m in _read_disk(path)] == ["A", "B", "C"]


def test_receipt_sidecar_sync_failure_leaves_history_untouched(tmp_path, monkeypatch):
    from utils import file_utils

    path = tmp_path / "recent.json"
    path.write_text("[]")

    def fail_sync(directory):
        raise OSError("injected directory sync failure")

    monkeypatch.setattr(file_utils, "_fsync_directory", fail_sync)
    with recent_file.recent_file_access(path) as locked:
        with pytest.raises(file_utils.PublishedFileSyncError):
            recent_file.write_recent_payload_unlocked(locked, [{"new": True}], receipt=("consumer", "1"))
    assert path.read_text() == "[]"


def test_atomic_write_failure_leaves_target_byte_identical(tmp_path, monkeypatch):
    """A failed replacement leaves the original history available for replay."""
    target = tmp_path / "recent.json"
    target.write_text(json.dumps([{"keep": "me"}]), encoding="utf-8")
    before = target.read_bytes()

    import utils.file_utils as file_utils

    def _boom(*a, **k):
        raise PermissionError("target busy")

    monkeypatch.setattr(file_utils.os, "replace", _boom)

    with pytest.raises(PermissionError):
        recent_file.write_recent_payload(target, [{"clobbered": True}])

    assert target.read_bytes() == before
    leftovers = [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == [], f"tmp 必须被清掉，残留 {leftovers}"


# ─────────────── T6: the compression callback runs with no file lock held ───────────────


def test_compress_callback_runs_with_no_file_lock_held(tmp_path, monkeypatch):
    """``_notify_compress_done`` must never be invoked from inside a critical section.

    memory_server's dead-letter branch calls ``enforce_hard_cap`` straight from
    that callback, and ``enforce_hard_cap`` takes the same non-reentrant
    ``threading.Lock``. Moving the callback into any critical section is an
    un-timeout-able deadlock on a worker thread.
    """
    mgr, name, path = _make_manager(tmp_path)
    seeded = [HumanMessage(content=f"m{i}" * 40) for i in range(8)]
    _write_disk(path, seeded)
    observed: dict[str, Any] = {}

    async def _failed_compress(*a, **k):
        return None

    setattr(mgr, "compress_history", _failed_compress)

    async def _callback(character_name, snapshot, ok, detailed, admission_generation):
        observed["ok"] = ok
        observed["admission_generation"] = admission_generation
        observed["locked"] = recent_file.recent_file_lock(path).locked()
        # Exercise the actual dead-letter behavior: acquire the same lock and persist.
        await mgr.enforce_hard_cap(character_name)

    # Lower the hard cap to force trimming, making callback enforce_hard_cap actually write disk.
    import memory.recent as recent_mod
    monkeypatch.setattr(recent_mod, "RECENT_HARD_CAP_TOKENS", 20)

    async def _go():
        # wait_for fallback: moving callbacks inside the critical section makes enforce_hard_cap deadlock
        # forever on the worker's nonreentrant threading.Lock; without timeout the test hangs.
        await asyncio.wait_for(
            mgr.update_history(
                [HumanMessage(content="new")], name,
                on_compress_done=_callback,
            ),
            timeout=5,
        )

    asyncio.run(_go())

    assert observed.get("ok") is False, "压缩失败必须以 ok=False 回调"
    assert observed.get("admission_generation") == recent_file.capture_recent_generation(path)
    assert observed.get("locked") is False, "回调运行时不得持有文件锁"
    # Trimming actually persisted, proving lock acquisition and successful writing rather than a silent noop.
    assert len(_read_disk(path)) < 9


# ─────────────── T7: the lock outlives the manager instance ───────────────


def test_two_manager_instances_serialise_writes(tmp_path, monkeypatch):
    """Two managers over one file (reload window) must still exclude each other."""
    _widen_write_window(monkeypatch)
    path = str(tmp_path / "recent.json")
    mgr_a, name, _ = _make_manager(tmp_path, path=path)
    mgr_b, _, _ = _make_manager(tmp_path, path=path)
    _write_disk(path, [HumanMessage(content="seed")])

    async def _go():
        await asyncio.gather(
            mgr_a.update_history([HumanMessage(content="from-a")], name, compress=False),
            mgr_b.update_history([HumanMessage(content="from-b")], name, compress=False),
        )

    _run_with_wide_pool(_go)

    contents = [m.content for m in _read_disk(path)]
    assert sorted(contents) == ["from-a", "from-b", "seed"], \
        f"新旧实例的写都必须在盘上，实际 {contents}"


# ─────────────── T8: pending survives reload but not authoritative replacement ───────────────


def test_fresh_manager_after_reload_flushes_previous_pending(tmp_path, monkeypatch):
    """A fresh manager must retain the per-file unpersisted batch."""
    mgr1, name, path = _make_manager(tmp_path)
    _write_disk(path, [HumanMessage(content="A")])

    def _boom(*a, **k):
        raise OSError("simulated disk failure")

    real_atomic_write = recent_file.atomic_write_json
    monkeypatch.setattr(recent_file, "atomic_write_json", _boom)
    asyncio.run(mgr1.update_history([HumanMessage(content="B")], name, compress=False))
    assert [m.content for m in mgr1._pending_batches(name)] == ["B"]

    mgr2, _, _ = _make_manager(tmp_path, path=path)
    assert [m.content for m in mgr2._pending_batches(name)] == ["B"]

    monkeypatch.setattr(recent_file, "atomic_write_json", real_atomic_write)
    asyncio.run(mgr2.update_history([HumanMessage(content="C")], name, compress=False))
    assert [m.content for m in _read_disk(path)] == ["A", "B", "C"]


@pytest.mark.parametrize("seed_disk", [False, True])
def test_read_includes_pending_after_failed_persist(tmp_path, monkeypatch, seed_disk):
    """Normal and missing-file reads must preserve the unpersisted visible batch."""
    mgr, name, path = _make_manager(tmp_path)
    expected = ["pending"]
    if seed_disk:
        _write_disk(path, [HumanMessage(content="disk")])
        expected.insert(0, "disk")

    def _boom(*args, **kwargs):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(recent_file, "atomic_write_json", _boom)
    asyncio.run(
        mgr.update_history([HumanMessage(content="pending")], name, compress=False)
    )

    visible = asyncio.run(mgr.aget_recent_history(name))
    assert [message.content for message in visible] == expected
    assert [message.content for message in mgr._pending_batches(name)] == ["pending"]


def test_theater_episode_write_failure_is_not_reported_as_persisted(
    tmp_path,
    monkeypatch,
):
    """Failed archive writes leave retries to the receipt, never ordinary pending."""

    mgr, name, path = _make_manager(tmp_path)
    incoming = SystemMessage(
        content="这一周目仍在继续。",
        metadata={
            "source": "theater_numeric_v2",
            "memory_tier": "episode_summary",
            "message_kind": "episode_summary",
            "story_id": "story-persist-failure",
            "session_id": "session-persist-failure",
        },
    )
    monkeypatch.setattr(
        recent_file,
        "write_recent_payload_unlocked",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk full")),
    )

    with pytest.raises(RuntimeError, match="theater_episode_persist_failed"):
        asyncio.run(mgr.upsert_theater_episode(incoming, name))

    assert not Path(path).exists()
    assert mgr._pending_batches(name) == []


def test_theater_cache_rollback_restores_snapshot_only_without_later_writes(tmp_path):
    mgr, name, path = _make_manager(tmp_path)
    metadata = {
        "source": "theater_numeric_v2",
        "memory_tier": "episode_summary",
        "message_kind": "episode_summary",
        "story_id": "story-rollback",
        "session_id": "session-rollback",
    }
    _write_disk(path, [SystemMessage(content="暂停摘要", metadata=metadata)])
    previous = asyncio.run(mgr.aget_recent_history(name))
    asyncio.run(mgr.upsert_theater_episode(
        SystemMessage(content="完成摘要", metadata=metadata), name,
    ))
    updated = asyncio.run(mgr.aget_recent_history(name))

    asyncio.run(mgr.restore_theater_cache_snapshot(name, previous, updated))
    assert messages_to_dict(asyncio.run(mgr.aget_recent_history(name))) == messages_to_dict(previous)

    _write_disk(path, [SystemMessage(content="后续写入", metadata=metadata)])
    with pytest.raises(RuntimeError, match="theater_recent_history_changed"):
        asyncio.run(mgr.restore_theater_cache_snapshot(name, previous, updated))


def test_authoritative_replace_discards_previous_pending(tmp_path, monkeypatch):
    """A user replacement must not resurrect an older failed append."""
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, [HumanMessage(content="A")])

    def _boom(*a, **k):
        raise OSError("simulated disk failure")

    real_atomic_write = recent_file.atomic_write_json
    monkeypatch.setattr(recent_file, "atomic_write_json", _boom)
    asyncio.run(mgr.update_history([HumanMessage(content="stale")], name, compress=False))
    assert [m.content for m in mgr._pending_batches(name)] == ["stale"]

    monkeypatch.setattr(recent_file, "atomic_write_json", real_atomic_write)
    recent_file.write_recent_payload(
        path, messages_to_dict([HumanMessage(content="replacement")]),
    )
    asyncio.run(mgr.update_history([HumanMessage(content="new")], name, compress=False))
    assert [m.content for m in _read_disk(path)] == ["replacement", "new"]


def test_character_rename_moves_pending_to_new_recent_path(tmp_path):
    """Renaming storage must keep an unpersisted batch attached to the file."""
    from utils.character_memory import rename_character_memory_storage

    old_path = tmp_path / "Old" / "recent.json"
    old_path.parent.mkdir()
    _write_disk(str(old_path), [HumanMessage(content="disk")])
    with recent_file.recent_file_lock(old_path):
        recent_file.set_recent_pending_unlocked(
            old_path, [HumanMessage(content="Old说：pending")],
        )

    class _RenameConfig:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    rename_character_memory_storage(_RenameConfig(), "Old", "New")
    new_path = tmp_path / "New" / "recent.json"
    assert [m.content for m in recent_file.get_recent_pending(old_path)] == ["New说：pending"]
    assert [m.content for m in recent_file.get_recent_pending(new_path)] == ["New说：pending"]

    mgr, name, _ = _make_manager(tmp_path, "New", path=str(new_path))
    asyncio.run(mgr.update_history([HumanMessage(content="next")], name, compress=False))
    assert [m.content for m in _read_disk(str(new_path))] == ["disk", "New说：pending", "next"]


@pytest.mark.parametrize("owner", ["Old", "New"])
def test_character_rename_preserves_pending_disk_boundary(tmp_path, monkeypatch, owner):
    """An empty settlement still belongs on the disk dialogue after a rename."""
    from memory.recent import RecentHistoryPendingError
    from utils.character_memory import rename_character_memory_storage

    class _RenameConfig:
        memory_dir = project_memory_dir = tmp_path

    disk = tmp_path / owner / "recent.json"
    disk.parent.mkdir()
    manager, _, _ = _make_manager(tmp_path, owner, path=str(disk))
    key = recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY
    context = recent_file.next_recent_context()
    _write_disk(str(disk), [HumanMessage("Old说：disk", metadata={key: "previous"})])

    def fail_write(*args, **kwargs):
        raise OSError("disk busy")

    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", fail_write)
        with pytest.raises(RecentHistoryPendingError):
            asyncio.run(manager.update_history(
                [], owner, defer_summary=True, boundary_id="settled", recent_context=context,
            ))
    pending = recent_file.get_recent_pending(disk)
    assert pending == [] and pending.disk_boundary_id == "settled"

    rename_character_memory_storage(_RenameConfig(), "Old", "New")
    target = tmp_path / "New" / "recent.json"
    assert recent_file.get_recent_pending(target).disk_boundary_context == context
    fresh, name, _ = _make_manager(tmp_path, "New", path=str(target))
    asyncio.run(fresh.update_history([AIMessage("next")], name, compress=False))
    history = _read_disk(str(target))
    assert [(m.content, m.metadata.get(key)) for m in history] == [
        ("New说：disk", "settled"), ("next", None),
    ]


@pytest.mark.parametrize("source_boundary", [None, "disk", "message"])
def test_character_rename_merges_boundaries_and_restores_both_on_rollback(tmp_path, source_boundary):
    from utils.character_memory import rename_character_memory_storage, rollback_character_recent_rename

    class _RenameConfig:
        memory_dir = project_memory_dir = tmp_path

    old = tmp_path / "Old" / "recent.json"
    new = tmp_path / "New" / "recent.json"
    key = recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY
    target = recent_file.RecentPending()
    target.disk_boundary_id = "previous"
    target.disk_boundary_context = recent_file.next_recent_context()
    source = recent_file.RecentPending()
    if source_boundary == "disk":
        source.disk_boundary_id = "current"
        source.disk_boundary_context = recent_file.next_recent_context()
    else:
        source.append(HumanMessage("Old说：pending", metadata={key: "current"} if source_boundary else {}))
    with recent_file.recent_file_locks([old, new]):
        recent_file.set_recent_pending_unlocked(new, target)
        recent_file.set_recent_pending_unlocked(old, source)

    result = rename_character_memory_storage(_RenameConfig(), "Old", "New", keep_recent_locks=True)
    try:
        merged = recent_file.get_recent_pending_unlocked(new)
        expected = {None: "previous", "disk": "current", "message": None}
        assert merged.disk_boundary_id == expected[source_boundary]
        assert merged.disk_boundary_context == (source if source_boundary else target).disk_boundary_context
        if source_boundary != "disk":
            assert [message.content for message in merged] == ["New说：pending"]
        if source_boundary == "message":
            assert merged[0].metadata[key] == "current"
    finally:
        rollback_character_recent_rename(result)

    assert recent_file.get_recent_pending(new).disk_boundary_id == "previous"
    assert recent_file.get_recent_pending(new).disk_boundary_context == target.disk_boundary_context
    restored = recent_file.get_recent_pending(old)
    assert restored.disk_boundary_id == source.disk_boundary_id
    assert restored.disk_boundary_context == source.disk_boundary_context
    assert restored == source


def test_character_rename_pending_snapshot_restores_on_rollback(tmp_path):
    """A larger rename transaction can restore the exact pre-move pending state."""
    from utils.character_memory import rename_character_memory_storage

    old_path = tmp_path / "Old" / "recent.json"
    old_path.parent.mkdir()
    _write_disk(str(old_path), [HumanMessage(content="disk")])
    original = HumanMessage(content="Old说：pending")
    with recent_file.recent_file_lock(old_path):
        recent_file.set_recent_pending_unlocked(old_path, [original])

    class _RenameConfig:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    result = rename_character_memory_storage(_RenameConfig(), "Old", "New")
    from utils.character_memory import rollback_character_recent_rename
    rollback_character_recent_rename(result)

    new_path = tmp_path / "New" / "recent.json"
    assert [m.content for m in recent_file.get_recent_pending(old_path)] == ["Old说：pending"]
    assert recent_file.get_recent_pending(new_path) == []


def test_rename_into_reused_name_invalidates_obsolete_redirect(tmp_path):
    """A rename target reused later must own its physical recent file."""
    from utils.character_memory import rename_character_memory_storage

    reused_path = tmp_path / "A" / "recent.json"
    former_target = tmp_path / "B" / "recent.json"
    source_path = tmp_path / "C" / "recent.json"
    former_target.parent.mkdir()
    source_path.parent.mkdir()
    _write_disk(str(former_target), [HumanMessage(content="belongs-to-B")])
    _write_disk(str(source_path), [HumanMessage(content="belongs-to-C")])
    recent_file.redirect_recent_paths([reused_path], former_target)

    class _RenameConfig:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    rename_character_memory_storage(_RenameConfig(), "C", "A")
    recent_file.write_recent_payload(reused_path, [{"owner": "new-A"}])

    with open(reused_path, encoding="utf-8") as handle:
        assert json.load(handle) == [{"owner": "new-A"}]
    assert [m.content for m in _read_disk(str(former_target))] == ["belongs-to-B"]


def test_reused_rename_target_activates_every_storage_layout(tmp_path):
    """Nested and flat aliases in both roots must reject obsolete writers."""
    from utils.character_memory import (
        list_character_recent_paths,
        rename_character_memory_storage,
    )

    runtime_root = tmp_path / "runtime"
    project_root = tmp_path / "project"

    class _RenameConfig:
        memory_dir = runtime_root
        project_memory_dir = project_root

    source_path = runtime_root / "C" / "recent.json"
    former_target = runtime_root / "B" / "recent.json"
    source_path.parent.mkdir(parents=True)
    former_target.parent.mkdir(parents=True)
    _write_disk(str(source_path), [HumanMessage(content="belongs-to-C")])
    _write_disk(str(former_target), [HumanMessage(content="belongs-to-B")])
    reused_paths = list_character_recent_paths(_RenameConfig(), "A")
    assert len(reused_paths) == 4
    recent_file.redirect_recent_paths(reused_paths, former_target)
    old_tokens = {
        path: recent_file.capture_recent_generation(path)
        for path in reused_paths
    }

    rename_character_memory_storage(_RenameConfig(), "C", "A")

    for path, token in old_tokens.items():
        with pytest.raises(recent_file.RecentFileDeletedError):
            with recent_file.recent_file_access(
                path, expected_generation=token,
            ):
                pass
    assert [message.content for message in _read_disk(str(former_target))] == [
        "belongs-to-B",
    ]


def test_reused_rename_waits_for_access_already_inside_redirect_target(tmp_path):
    """Activation cannot commit while an obsolete alias still owns its target lock."""
    from utils.character_memory import rename_character_memory_storage

    runtime_root = tmp_path / "runtime"
    project_root = tmp_path / "project"

    class _RenameConfig:
        memory_dir = runtime_root
        project_memory_dir = project_root

    alias_path = project_root / "A" / "recent.json"
    former_target = runtime_root / "B" / "recent.json"
    source_path = runtime_root / "C" / "recent.json"
    former_target.parent.mkdir(parents=True)
    source_path.parent.mkdir(parents=True)
    _write_disk(str(former_target), [HumanMessage(content="belongs-to-B")])
    _write_disk(str(source_path), [HumanMessage(content="belongs-to-C")])
    recent_file.redirect_recent_paths([alias_path], former_target)
    access_entered = threading.Event()
    release_access = threading.Event()

    def _inside_old_access():
        with recent_file.recent_file_access(alias_path) as resolved_path:
            access_entered.set()
            assert release_access.wait(3)
            recent_file.write_recent_payload_unlocked(
                resolved_path, [{"content": "old-access-finished-first"}],
            )

    old_access = threading.Thread(target=_inside_old_access)
    old_access.start()
    assert access_entered.wait(3)
    rename = threading.Thread(
        target=rename_character_memory_storage,
        args=(_RenameConfig(), "C", "A"),
    )
    rename.start()
    time.sleep(0.05)
    assert rename.is_alive(), "rename must wait for the resolved physical target lock"

    release_access.set()
    old_access.join(3)
    rename.join(3)

    assert not old_access.is_alive()
    assert not rename.is_alive()
    assert json.loads(former_target.read_text(encoding="utf-8")) == [
        {"content": "old-access-finished-first"},
    ]
    assert [message.content for message in _read_disk(
        str(runtime_root / "A" / "recent.json"),
    )] == ["belongs-to-C"]


def test_rename_rollback_restores_target_redirect(tmp_path):
    """A failed rename must preserve routing for the still-unused target name."""
    from utils.character_memory import (
        rename_character_memory_storage,
        rollback_character_recent_rename,
    )

    reused_path = tmp_path / "A" / "recent.json"
    former_target = tmp_path / "B" / "recent.json"
    source_path = tmp_path / "C" / "recent.json"
    former_target.parent.mkdir()
    source_path.parent.mkdir()
    _write_disk(str(former_target), [HumanMessage(content="belongs-to-B")])
    _write_disk(str(source_path), [HumanMessage(content="belongs-to-C")])
    recent_file.redirect_recent_paths([reused_path], former_target)

    class _RenameConfig:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    result = rename_character_memory_storage(_RenameConfig(), "C", "A")
    rollback_character_recent_rename(result)
    recent_file.write_recent_payload(reused_path, [{"owner": "still-B"}])

    with open(former_target, encoding="utf-8") as handle:
        assert json.load(handle) == [{"owner": "still-B"}]


def test_chained_rename_rollback_restores_source_redirect(tmp_path):
    """Rolling back B-to-C must preserve an earlier A-to-B redirect."""
    from utils.character_memory import (
        rename_character_memory_storage,
        rollback_character_recent_rename,
    )

    old_alias = tmp_path / "A" / "recent.json"
    source_path = tmp_path / "B" / "recent.json"
    target_path = tmp_path / "C" / "recent.json"
    source_path.parent.mkdir()
    _write_disk(str(source_path), [HumanMessage(content="belongs-to-B")])
    recent_file.redirect_recent_paths([old_alias], source_path)

    class _RenameConfig:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    result = rename_character_memory_storage(_RenameConfig(), "B", "C")
    rollback_character_recent_rename(result)

    assert recent_file._resolve_key_unlocked(recent_file._lock_key(old_alias)) == (
        recent_file._lock_key(source_path)
    )
    assert recent_file._resolve_key_unlocked(recent_file._lock_key(target_path)) == (
        recent_file._lock_key(target_path)
    )


def test_new_character_name_invalidates_obsolete_redirect(tmp_path):
    """Every creation path can detach a name that was previously renamed away."""
    from utils.character_memory import clear_character_recent_redirects

    reused_path = tmp_path / "A" / "recent.json"
    former_target = tmp_path / "B" / "recent.json"
    older_source = tmp_path / "X" / "recent.json"
    former_target.parent.mkdir()
    _write_disk(str(former_target), [HumanMessage(content="belongs-to-B")])
    recent_file.redirect_recent_paths([older_source], reused_path)
    recent_file.redirect_recent_paths([reused_path], former_target)

    class _CreateConfig:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    clear_character_recent_redirects(_CreateConfig(), "A")
    recent_file.write_recent_payload(reused_path, [{"owner": "new-A"}])
    recent_file.write_recent_payload(older_source, [{"owner": "old-X"}])

    with open(reused_path, encoding="utf-8") as handle:
        assert json.load(handle) == [{"owner": "new-A"}]
    with open(older_source, encoding="utf-8") as handle:
        assert json.load(handle) == [{"owner": "old-X"}]
    assert [m.content for m in _read_disk(str(former_target))] == ["belongs-to-B"]


def test_character_rename_holds_recent_locks_across_physical_move(tmp_path, monkeypatch):
    """The directory move and pending migration form one recent-file transaction."""
    import utils.character_memory as character_memory

    old_path = tmp_path / "Old" / "recent.json"
    old_path.parent.mkdir()
    _write_disk(str(old_path), [HumanMessage(content="disk")])

    class _RenameConfig:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    entered = threading.Event()
    release = threading.Event()
    real_merge = character_memory._merge_directories

    def _blocking_merge(source, target):
        if source == old_path.parent:
            entered.set()
            assert release.wait(3)
        return real_merge(source, target)

    monkeypatch.setattr(character_memory, "_merge_directories", _blocking_merge)
    worker = threading.Thread(
        target=character_memory.rename_character_memory_storage,
        args=(_RenameConfig(), "Old", "New"),
    )
    worker.start()
    assert entered.wait(3)
    writer_errors: list[Exception] = []

    def _stale_writer():
        try:
            recent_file.write_recent_payload(old_path, [{"writer": "stale-old-path"}])
        except Exception as exc:  # noqa: BLE001 - surfaced in the main test thread
            writer_errors.append(exc)

    writer = threading.Thread(target=_stale_writer)
    writer.start()
    time.sleep(0.05)
    assert writer.is_alive(), "旧路径写者必须先被改名事务锁挡住"
    release.set()
    worker.join(3)
    writer.join(3)
    assert not worker.is_alive()
    assert not writer.is_alive()
    assert writer_errors == []
    assert not old_path.exists()
    with open(tmp_path / "New" / "recent.json", encoding="utf-8") as handle:
        assert json.load(handle) == [{"writer": "stale-old-path"}]


def test_delete_holds_lock_until_rollback_before_accepting_later_pending(tmp_path):
    """A delete transaction must restore state before a later writer can enter."""
    from utils.character_memory import (
        delete_character_memory_storage,
        rollback_character_recent_delete,
    )

    recent_path = tmp_path / "Role" / "recent.json"
    recent_path.parent.mkdir()
    _write_disk(str(recent_path), [HumanMessage(content="disk")])
    with recent_file.recent_file_lock(recent_path):
        recent_file.set_recent_pending_unlocked(
            recent_path, [HumanMessage(content="before-delete")],
        )

    class _DeleteConfig:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    _, transaction = delete_character_memory_storage(
        _DeleteConfig(),
        "Role",
        capture_pending=True,
        keep_recent_locks=True,
    )
    entered = threading.Event()

    def _later_writer():
        with recent_file.recent_file_access(recent_path) as resolved_path:
            current = recent_file.get_recent_pending_unlocked(resolved_path)
            recent_file.set_recent_pending_unlocked(
                resolved_path,
                current + [HumanMessage(content="during-delete")],
            )
            entered.set()

    writer = threading.Thread(target=_later_writer)
    writer.start()
    time.sleep(0.05)
    assert not entered.is_set()

    rollback_character_recent_delete(transaction)
    writer.join(3)
    assert not writer.is_alive()
    assert [m.content for m in recent_file.get_recent_pending(recent_path)] == [
        "before-delete", "during-delete",
    ]


def test_delete_rollback_restores_redirect_chain(tmp_path):
    """A failed delete of B must restore every stale path that still targets B."""
    from utils.character_memory import (
        delete_character_memory_storage,
        rollback_character_recent_delete,
    )

    old_alias = tmp_path / "A" / "recent.json"
    recent_path = tmp_path / "B" / "recent.json"
    recent_path.parent.mkdir()
    _write_disk(str(recent_path), [HumanMessage(content="belongs-to-B")])
    recent_file.redirect_recent_paths([old_alias], recent_path)

    class _DeleteConfig:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    _, transaction = delete_character_memory_storage(
        _DeleteConfig(),
        "B",
        capture_pending=True,
        keep_recent_locks=True,
    )
    rollback_character_recent_delete(transaction)

    assert recent_file._resolve_key_unlocked(recent_file._lock_key(old_alias)) == (
        recent_file._lock_key(recent_path)
    )


def test_released_delete_transaction_can_rollback_after_config_failure(tmp_path):
    from utils.character_memory import (
        delete_character_memory_storage,
        rollback_character_recent_delete,
    )

    alias_path = tmp_path / "Old" / "recent.json"
    recent_path = tmp_path / "Role" / "recent.json"
    recent_path.parent.mkdir()
    _write_disk(str(recent_path), [HumanMessage(content="disk")])
    recent_file.redirect_recent_paths([alias_path], recent_path)
    with recent_file.recent_file_lock(recent_path):
        recent_file.set_recent_pending_unlocked(
            recent_path, [HumanMessage(content="pending-before-delete")],
        )

    class _DeleteConfig:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    _, transaction = delete_character_memory_storage(
        _DeleteConfig(), "Role", capture_pending=True,
    )
    with pytest.raises(recent_file.RecentFileDeletedError):
        recent_file.write_recent_payload(recent_path, [])

    rollback_character_recent_delete(transaction)
    assert [message.content for message in recent_file.get_recent_pending(recent_path)] == [
        "pending-before-delete",
    ]
    recent_path.parent.mkdir(parents=True, exist_ok=True)
    recent_file.write_recent_payload(alias_path, [{"content": "after-rollback"}])

    assert json.loads(recent_path.read_text(encoding="utf-8")) == [
        {"content": "after-rollback"},
    ]


# ─────────────── T9: review persist failure must report exactly ('failed', None) ───────────────


class _ReviewLLM:
    def __init__(self, corrected: list[dict]):
        self._payload = json.dumps(
            {"explanation": "x", "corrected_dialogue": corrected}, ensure_ascii=False,
        )

    async def ainvoke(self, prompt: str, **kwargs: Any) -> Any:
        class _R:
            content = self._payload

        return _R()

    async def aclose(self) -> None:
        return None


def _review_snapshot() -> list:
    return [
        SystemMessage(content="先前对话的备忘录: memo"),
        HumanMessage(content="hi 1"),
        AIMessage(content="ai 1"),
        HumanMessage(content="hi 2"),
        AIMessage(content="ai 2"),
    ]


def _review_corrected() -> list[dict]:
    return [
        {"role": "SYSTEM_MESSAGE", "content": "先前对话的备忘录: memo"},
        {"role": "Master", "content": "hi 1 fixed"},
        {"role": "Xiaoba", "content": "ai 1"},
        {"role": "Master", "content": "hi 2"},
        {"role": "Xiaoba", "content": "ai 2"},
    ]


@pytest.mark.parametrize('explicit_snapshot', [False, True])
@pytest.mark.parametrize('placement', ['head', 'middle', 'only'])
def test_review_entry_preserves_theater_messages(tmp_path, monkeypatch, explicit_snapshot, placement):
    mgr, name, path = _make_manager(tmp_path)
    capsule = SystemMessage(content='theater-only-private-fiction', metadata={
        'source': 'theater_numeric_v2', 'memory_tier': 'episode_summary',
        'story_id': 'story', 'session_id': 'session', 'episode_status': 'completed',
    })
    history = [] if placement == 'only' else _review_snapshot()
    history.insert(2 if placement == 'middle' else 0, capsule)
    _write_disk(path, history)
    prompts = []
    llm = _ReviewLLM(_review_corrected())
    invoke = llm.ainvoke

    async def record_prompt(prompt):
        prompts.append(prompt)
        return await invoke(prompt)

    monkeypatch.setattr(llm, 'ainvoke', record_prompt)
    monkeypatch.setattr(mgr, '_get_review_llm', lambda: llm)
    result = asyncio.run(mgr.review_history(name, snapshot=list(history) if explicit_snapshot else None))
    persisted = _read_disk(path)
    if placement == 'only':
        assert result == ('failed', None)
        assert prompts == []
    else:
        assert result[0] == 'patched'
        assert len(prompts) == 1
        assert capsule.content not in prompts[0]
        assert any(message.content == 'hi 1 fixed' for message in persisted)
    remaining = [message for message in persisted if message.metadata.get('source') == 'theater_numeric_v2']
    assert messages_to_dict(remaining) == messages_to_dict([capsule])


def test_review_persist_failure_returns_failed_exactly(tmp_path, monkeypatch):
    """A failed review persist must report ('failed', None) — never 'white'.

    'white' runs ``_mutate_review_white``, which clears the cutoff fingerprint
    and the failure backoff and deliberately does NOT refresh ``last_review_ts``,
    so every /process would re-run a whole review LLM round with no circuit
    breaker. Hence the exact-equality assertion.
    """
    snapshot = _review_snapshot()
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, snapshot)
    setattr(mgr, "_get_review_llm", lambda: _ReviewLLM(_review_corrected()))

    def _boom(*a, **k):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(recent_file, "atomic_write_json", _boom)

    result = asyncio.run(mgr.review_history(name, snapshot=list(snapshot)))

    assert result == ('failed', None)


def test_review_unreadable_current_returns_failed_exactly(tmp_path, monkeypatch):
    """Same contract when the commit cannot read the file at all."""
    snapshot = _review_snapshot()
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, snapshot)
    setattr(mgr, "_get_review_llm", lambda: _ReviewLLM(_review_corrected()))

    def _unreadable(p, **kwargs):
        raise PermissionError("simulated read failure")

    monkeypatch.setattr(recent_file, "read_recent_text_unlocked", _unreadable)

    result = asyncio.run(mgr.review_history(name, snapshot=list(snapshot)))

    assert result == ('failed', None)


def test_review_rejects_reused_identity_with_same_snapshot(tmp_path):
    """A stale review must not invoke the LLM or patch reused bytes."""
    snapshot = _review_snapshot()
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, snapshot)
    admission_generation = recent_file.capture_recent_generation(path)

    def _unexpected_llm():
        raise AssertionError("stale review reached the LLM")

    setattr(mgr, "_get_review_llm", _unexpected_llm)

    recent_file.activate_recent_paths([path])
    _write_disk(path, snapshot)

    result = asyncio.run(mgr.review_history(
        name,
        snapshot=list(snapshot),
        expected_generation=admission_generation,
    ))

    assert result == ('failed', None)
    assert [message.content for message in _read_disk(path)] == [
        message.content for message in snapshot
    ]


def test_review_stops_before_retry_after_identity_changes(tmp_path, monkeypatch):
    """An identity change during retry backoff must prevent a second LLM call."""
    from memory import recent as recent_module

    snapshot = _review_snapshot()
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, snapshot)
    admission_generation = recent_file.capture_recent_generation(path)
    calls = 0

    class _RetryingLLM:
        async def ainvoke(self, prompt: str, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            recent_file.activate_recent_paths([path])
            raise RuntimeError("retryable")

        async def aclose(self) -> None:
            return None

    async def _no_sleep(_seconds: float) -> None:
        return None

    setattr(mgr, "_get_review_llm", _RetryingLLM)
    monkeypatch.setattr(recent_module, "openai_retry_error_types", lambda: (RuntimeError,))
    monkeypatch.setattr(recent_module.asyncio, "sleep", _no_sleep)

    result = asyncio.run(mgr.review_history(
        name,
        snapshot=list(snapshot),
        expected_generation=admission_generation,
    ))

    assert result == ('failed', None)
    assert calls == 1



class _CapRejected(Exception):
    status_code = 400


def test_review_retries_at_shared_guard_when_endpoint_rejects_review_cap(tmp_path):
    """A model whose output limit is below the review cap must still be reviewed.

    The first request asks for MEMORY_THINKING_OUTPUT_MAX_TOKENS; an endpoint
    with a 4096 limit rejects it with a 400 before generating. The review then
    retries once at LLM_OUTPUT_GUARD_MAX_TOKENS instead of failing every pass.
    """
    from config import LLM_OUTPUT_GUARD_MAX_TOKENS, MEMORY_THINKING_OUTPUT_MAX_TOKENS

    snapshot = _review_snapshot()
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, snapshot)
    caps: list[int] = []

    class _CapLimitedLLM(_ReviewLLM):
        def __init__(self, cap: int):
            super().__init__(_review_corrected())
            self._cap = cap

        async def ainvoke(self, prompt: str, **kwargs: Any) -> Any:
            if self._cap > LLM_OUTPUT_GUARD_MAX_TOKENS:
                raise _CapRejected(
                    "Error code: 400 - max_tokens is too large: "
                    f"{self._cap}. This model supports at most 4096 completion tokens."
                )
            return await super().ainvoke(prompt, **kwargs)

    def _factory(max_completion_tokens: int = MEMORY_THINKING_OUTPUT_MAX_TOKENS):
        caps.append(max_completion_tokens)
        return _CapLimitedLLM(max_completion_tokens)

    setattr(mgr, "_get_review_llm", _factory)

    status, _fingerprint = asyncio.run(mgr.review_history(name, snapshot=list(snapshot)))

    assert status == "patched"
    assert caps == [MEMORY_THINKING_OUTPUT_MAX_TOKENS, LLM_OUTPUT_GUARD_MAX_TOKENS]
    assert "hi 1 fixed" in [m.content for m in _read_disk(path)]


def test_review_fallback_cap_exhaustion_is_reported_as_output_exhausted(tmp_path):
    """After the lower-cap retry, an empty reply at that cap is output exhaustion."""
    from config import LLM_OUTPUT_GUARD_MAX_TOKENS, MEMORY_THINKING_OUTPUT_MAX_TOKENS

    snapshot = _review_snapshot()
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, snapshot)

    class _ExhaustedLLM:
        def __init__(self, cap: int):
            self._cap = cap

        async def ainvoke(self, prompt: str, **kwargs: Any) -> Any:
            if self._cap > LLM_OUTPUT_GUARD_MAX_TOKENS:
                raise _CapRejected(f"Error code: 400 - Range of max_tokens should be [1, {LLM_OUTPUT_GUARD_MAX_TOKENS}]")

            class _R:
                content = ""
                response_metadata = {
                    "finish_reason": "stop",
                    "token_usage": {"completion_tokens": LLM_OUTPUT_GUARD_MAX_TOKENS},
                }

            return _R()

        async def aclose(self) -> None:
            return None

    setattr(
        mgr,
        "_get_review_llm",
        lambda max_completion_tokens=MEMORY_THINKING_OUTPUT_MAX_TOKENS: _ExhaustedLLM(max_completion_tokens),
    )

    result = asyncio.run(mgr.review_history(name, snapshot=list(snapshot)))

    assert result == ('output_exhausted', None)

def test_review_does_not_retry_unrelated_bad_request(tmp_path):
    """Only a rejected output cap earns the lower-cap retry."""
    snapshot = _review_snapshot()
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, snapshot)
    calls = 0

    class _BadRequestLLM(_ReviewLLM):
        async def ainvoke(self, prompt: str, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            raise _CapRejected("Error code: 400 - invalid api key format")

    setattr(mgr, "_get_review_llm", lambda *a, **k: _BadRequestLLM(_review_corrected()))

    result = asyncio.run(mgr.review_history(name, snapshot=list(snapshot)))

    assert result == ('failed', None)
    assert calls == 1

# ─────────────── T10: review commit is one atomic RMW ───────────────


def test_review_commit_does_not_lose_messages_appended_during_review(tmp_path, monkeypatch):
    """A message persisted while the review LLM runs must survive the patch.

    Two independent claims are asserted:
    (1) the appended message and the patch coexist on disk — proving the commit
        works off the current file, not off the pre-LLM snapshot;
    (2) the commit's read AND its write both observe the file lock as held —
        proving they are one critical section rather than two.
    """
    snapshot = _review_snapshot()
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, snapshot)

    lock_at_read: list[bool] = []
    lock_at_write: list[bool] = []
    real_read = recent_file.read_recent_text_unlocked
    real_write = recent_file.atomic_write_json

    def _spy_read(p, **kwargs):
        lock_at_read.append(recent_file.recent_file_lock(path).locked())
        return real_read(p, **kwargs)

    def _spy_write(p, payload, **kwargs):
        lock_at_write.append(recent_file.recent_file_lock(path).locked())
        return real_write(p, payload, **kwargs)

    monkeypatch.setattr(recent_file, "read_recent_text_unlocked", _spy_read)
    monkeypatch.setattr(recent_file, "atomic_write_json", _spy_write)

    gate = asyncio.Event()
    reviewing = asyncio.Event()

    class _BlockingLLM(_ReviewLLM):
        async def ainvoke(self, prompt: str, **kwargs: Any) -> Any:
            reviewing.set()
            await gate.wait()
            return await super().ainvoke(prompt, **kwargs)

    setattr(mgr, "_get_review_llm", lambda: _BlockingLLM(_review_corrected()))

    async def _go():
        review_task = asyncio.create_task(mgr.review_history(name, snapshot=list(snapshot)))
        # Like test_compression_splice_*, review reaches its LLM only after real
        # asyncio.to_thread calls; sleep(0)'s single tick cannot synchronize this window.
        # Wait for the actual LLM call as the deterministic handshake.
        await asyncio.wait_for(reviewing.wait(), timeout=5)
        # While the review LLM waits at the gate, append a new message and confirm persistence.
        await mgr.update_history([HumanMessage(content="Z")], name, compress=False)
        assert [m.content for m in _read_disk(path)][-1] == "Z"
        gate.set()
        return await asyncio.wait_for(review_task, timeout=5)

    status, fingerprint = asyncio.run(_go())

    assert status == "patched"
    assert fingerprint is not None
    final = [m.content for m in _read_disk(path)]
    assert final[-1] == "Z", f"review 期间落盘的消息必须保留，实际 {final}"
    assert "hi 1 fixed" in final, f"review 的修改必须应用，实际 {final}"
    assert lock_at_read and all(lock_at_read), "所有读都必须在锁内发生"
    assert lock_at_write and all(lock_at_write), "所有写都必须在锁内发生"


# ─────────────── T11: the main-server writers share the same lock ───────────────


def test_main_server_recent_writers_share_the_memory_server_lock(tmp_path, monkeypatch):
    """The three main_server writers must go through the same per-path lock."""
    _widen_write_window(monkeypatch, seconds=0.01)
    path = str(tmp_path / "recent.json")
    mgr, name, _ = _make_manager(tmp_path, path=path)
    _write_disk(path, [HumanMessage(content="A: seed")])

    from utils.character_memory import rewrite_recent_file_character_name

    errors: list[BaseException] = []

    def _hammer_rename():
        # Rename reads and writes under lock. Rename back and forth to ensure real writes every round; each write
        # uses the content just read under lock and must preserve concurrent appends.
        try:
            for i in range(4):
                old, new = ("A", "B") if i % 2 == 0 else ("B", "A")
                rewrite_recent_file_character_name(Path(path), old, new)
        except BaseException as exc:  # noqa: BLE001 - Tests must see every exception.
            errors.append(exc)

    def _hammer_read():
        try:
            for _ in range(8):
                recent_file.read_recent_text(path)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    async def _go():
        await asyncio.gather(
            mgr.update_history([HumanMessage(content="w0")], name, compress=False),
            mgr.update_history([HumanMessage(content="w1")], name, compress=False),
            asyncio.to_thread(_hammer_rename),
            asyncio.to_thread(_hammer_read),
        )

    _run_on_private_loop(_go(), ThreadPoolExecutor(max_workers=16))

    assert errors == [], f"并发路径不得抛异常，实际 {errors}"
    contents = [m.content for m in _read_disk(path)]
    assert "w0" in contents and "w1" in contents, \
        f"两批 update_history 都必须在盘上，实际 {contents}"
    assert sum(c.endswith("seed") for c in contents) == 1, \
        f"改名路径不得复制或丢失原有消息，实际 {contents}"


# ─────────────── T12: no writer bypasses the single entry point ───────────────


_SKIP_DIRS = {
    ".venv", "venv", "node_modules", "tests", "deps", "build", "dist",
    "__pycache__", ".git", ".claude", ".pytest_cache", ".ruff_cache",
    "steamworks", "frontend", "docs",
}


def _iter_project_sources() -> list[Path]:
    """Every first-party .py file, pruning vendored/test trees while walking."""
    root = Path(__file__).resolve().parents[2]
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for filename in filenames:
            if filename.endswith(".py"):
                out.append(Path(dirpath) / filename)
    return out


_WRITE_PRIMITIVES = {
    "atomic_write_json",
    "atomic_write_json_async",
    "atomic_write_text",
    "atomic_write_text_async",
}


def _call_name(node) -> str:
    import ast

    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _segment(lines: list[str], node) -> str:
    """Source text of one AST node.

    Hand-rolled instead of ``ast.get_source_segment`` because that one re-splits
    the whole file per call, which turns this scan quadratic.
    """
    end_lineno = getattr(node, "end_lineno", None)
    if end_lineno is None:
        return ""
    start = node.lineno - 1
    if start == end_lineno - 1:
        return lines[start][node.col_offset:node.end_col_offset]
    chunk = [lines[start][node.col_offset:]]
    chunk.extend(lines[start + 1:end_lineno - 1])
    chunk.append(lines[end_lineno - 1][:node.end_col_offset])
    return "".join(chunk)


def test_no_recent_json_writer_bypasses_the_lock_module():
    """Auto-discover recent.json write sites; only the lock module may hold one.

    Discovery is by walking the tree, not by comparing against a hardcoded
    list — a newly added writer trips this without anyone remembering to update
    the test.

    A write-primitive call counts as a recent.json write when its destination
    expression does NOT mention ``meta`` (recent_meta.json is a different file)
    and either
      (a) the destination expression mentions ``recent`` (following one level of
          local assignment), or
      (b) the enclosing function — or the class it lives in — mentions the
          literal ``recent.json``.
    Signal (b) at class scope is what catches a new write added inside
    ``CompressedRecentHistoryManager`` whose destination is just ``file_path``.
    """
    import ast

    allowed = {Path("utils") / "recent_file.py"}
    root = Path(__file__).resolve().parents[2]
    violations: list[str] = []

    for source_path in _iter_project_sources():
        rel = source_path.relative_to(root)
        if rel in allowed:
            continue
        try:
            source = source_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "atomic_write" not in source:
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        lines = source.splitlines(keepends=True)

        # Class-scope signal: a recent.json literal in the class body marks every method's writes as recent.json writes,
        # unless the target expression explicitly identifies meta.
        recent_scope_funcs: set[int] = set()
        for cls in ast.walk(tree):
            if not isinstance(cls, ast.ClassDef):
                continue
            if "recent.json" not in _segment(lines, cls):
                continue
            for member in ast.walk(cls):
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    recent_scope_funcs.add(id(member))

        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            body = list(ast.walk(func))
            writes = [
                n for n in body
                if isinstance(n, ast.Call) and _call_name(n) in _WRITE_PRIMITIVES and n.args
            ]
            if not writes:
                continue
            in_recent_scope = (
                "recent.json" in _segment(lines, func) or id(func) in recent_scope_funcs
            )
            # Resolve one-level local assignments by recording x = <expr>, so write(x, ...)
            # can also detect recent in its target expression.
            assigned: dict[str, str] = {}
            for node in body:
                if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                        and isinstance(node.targets[0], ast.Name):
                    assigned[node.targets[0].id] = _segment(lines, node.value)
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) \
                        and node.value is not None:
                    assigned[node.target.id] = _segment(lines, node.value)

            for node in writes:
                dest = _segment(lines, node.args[0])
                resolved = f"{dest} {assigned.get(dest, '')}".lower()
                if "meta" in resolved:
                    continue  # recent_meta.json is a different file outside this lock's scope.
                named = set(re.findall(r"[\w-]+\.json", resolved))
                if named and "recent.json" not in named:
                    continue  # The target expression explicitly identifies another file, such as characters.json.
                if "recent" in resolved or in_recent_scope:
                    violations.append(
                        f"{rel.as_posix()}:{node.lineno} in {func.name}() -> {_call_name(node)}({dest})"
                    )

    assert violations == [], (
        "recent.json 的写必须收口到 utils/recent_file.py 的加锁入口，"
        f"发现绕过的写点：{violations}"
    )


# ─────────────── T13: the hard-cap tokenizer stays out of the lock ───────────────


def test_enforce_hard_cap_tokenizes_outside_the_lock(tmp_path, monkeypatch):
    """Full-history tokenization must never happen while the file lock is held."""
    mgr, name, path = _make_manager(tmp_path)
    history = [SystemMessage(content="memo")] + [
        HumanMessage(content=f"original message {i} with some length") for i in range(12)
    ]
    mgr.user_histories[name] = list(history)
    _write_disk(path, history)

    import memory.recent as recent_mod
    monkeypatch.setattr(recent_mod, "RECENT_HARD_CAP_TOKENS", 20)

    import utils.tokenize as tokenize_mod
    real_count = tokenize_mod.count_tokens
    lock_states: list[bool] = []

    def _spy(text, *a, **k):
        lock_states.append(recent_file.recent_file_lock(path).locked())
        return real_count(text, *a, **k)

    monkeypatch.setattr(tokenize_mod, "count_tokens", _spy)

    asyncio.run(mgr.enforce_hard_cap(name))

    assert lock_states, "本用例必须真的触发 tokenize"
    assert not any(lock_states), "全量 tokenize 不得在临界区内发生"
    assert len(_read_disk(path)) < len(history), "裁剪结果必须落盘"


def test_compression_merge_repeated_anchor_keeps_uncompressed_tail(tmp_path):
    """A repeated K-message anchor must not redirect CS-2 into appended data."""
    mgr, name, path = _make_manager(tmp_path)
    snapshot = [HumanMessage(content="same") for _ in range(3)]
    uncompressed_tail = [AIMessage(content=f"tail-{i}") for i in range(3)]
    appended = [HumanMessage(content="same") for _ in range(3)]
    _write_disk(path, snapshot + uncompressed_tail + appended)

    status, _, _ = mgr._merge_backup_memo_locked(
        path, name, snapshot, SystemMessage(content="memo"),
    )

    assert status == "merged"
    assert [m.content for m in _read_disk(path)] == [
        "memo", "tail-0", "tail-1", "tail-2", "same", "same", "same",
    ]


def test_review_anchor_rejects_same_prefix_with_different_full_content():
    """The 50-character display prefix is not sufficient proof of identity."""
    prefix = "x" * 50
    snapshot = [
        SystemMessage(content="old memo"),
        HumanMessage(content=prefix + "old-1"),
        AIMessage(content=prefix + "old-2"),
        HumanMessage(content=prefix + "old-3"),
    ]
    current = [
        SystemMessage(content="new memo"),
        HumanMessage(content=prefix + "new-1"),
        AIMessage(content=prefix + "new-2"),
        HumanMessage(content=prefix + "new-3"),
    ]

    assert _compute_review_capacity(snapshot, current) == (0, None)


def test_update_history_notifies_deferred_compression_without_foreground_splice(tmp_path, monkeypatch):
    """update_history never runs foreground compression or splice; it hands off with ok=False."""
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, [HumanMessage(content=f"m{i}") for i in range(7)])

    async def _forbid_compress(*_args, **_kwargs):
        raise AssertionError("foreground compress_history must not run")

    setattr(mgr, "compress_history", _forbid_compress)
    observed = []

    async def _callback(_name, _snapshot, ok, _detailed, _admission_generation):
        observed.append(ok)

    asyncio.run(mgr.update_history(
        [HumanMessage(content="new")], name, on_compress_done=_callback,
    ))

    assert observed == [False]


def test_merge_backup_memo_rereads_after_fence_before_write(tmp_path, monkeypatch):
    """A batch appended while the cloudsave fence is checked must survive merge."""
    mgr, name, path = _make_manager(tmp_path)
    writer, _, _ = _make_manager(tmp_path, path=path)
    batch = [HumanMessage(content=f"old-{i}") for i in range(4)]
    _write_disk(path, batch)
    entered = threading.Event()
    release = threading.Event()

    def _blocking_fence(*args, **kwargs):
        entered.set()
        assert release.wait(3)

    monkeypatch.setattr("memory.recent.assert_cloudsave_writable", _blocking_fence)

    async def _go():
        task = asyncio.create_task(
            mgr.merge_backup_memo(name, list(batch), SystemMessage(content="memo")),
        )
        assert await asyncio.to_thread(entered.wait, 3)
        await asyncio.to_thread(
            writer._append_and_persist_locked,
            path,
            name,
            [HumanMessage(content="append-during-merge")],
        )
        release.set()
        return await task

    assert asyncio.run(_go()) == "merged"
    assert [m.content for m in _read_disk(path)] == ["memo", "append-during-merge"]


def test_backup_memo_rejects_reused_identity_with_same_snapshot(tmp_path):
    """A memo computed for an old identity must not merge into reused bytes."""
    mgr, name, path = _make_manager(tmp_path)
    batch = [HumanMessage(content=f"old-{i}") for i in range(4)]
    _write_disk(path, batch)
    admission_generation = recent_file.capture_recent_generation(path)

    recent_file.activate_recent_paths([path])
    _write_disk(path, batch)

    status = asyncio.run(mgr.merge_backup_memo(
        name,
        list(batch),
        SystemMessage(content="stale-memo"),
        expected_generation=admission_generation,
    ))

    assert status == "moot"
    assert [message.content for message in _read_disk(path)] == [
        message.content for message in batch
    ]


def test_hard_cap_retries_when_disk_changes_before_commit(tmp_path, monkeypatch):
    """Hard-cap trimming must not overwrite a batch appended after tokenization."""
    mgr, name, path = _make_manager(tmp_path)
    writer, _, _ = _make_manager(tmp_path, path=path)
    history = [HumanMessage(content=f"old-{i} with enough text" * 10) for i in range(8)]
    _write_disk(path, history)
    entered = threading.Event()
    release = threading.Event()
    fence_calls = 0
    fence_guard = threading.Lock()

    def _blocking_first_fence(*args, **kwargs):
        nonlocal fence_calls
        with fence_guard:
            fence_calls += 1
            first = fence_calls == 1
        if first:
            entered.set()
            assert release.wait(3)

    monkeypatch.setattr("memory.recent.assert_cloudsave_writable", _blocking_first_fence)
    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 20)

    async def _go():
        task = asyncio.create_task(mgr.enforce_hard_cap(name))
        assert await asyncio.to_thread(entered.wait, 3)
        await asyncio.to_thread(
            writer._append_and_persist_locked,
            path,
            name,
            [HumanMessage(content="append-during-trim")],
        )
        release.set()
        await task

    asyncio.run(_go())
    assert _read_disk(path)[-1].content == "append-during-trim"


def test_hard_cap_commits_disk_plus_pending_and_clears_pending(tmp_path, monkeypatch):
    mgr, name, path = _make_manager(tmp_path)
    disk = [HumanMessage(content=f"disk-{i} with enough text" * 10) for i in range(6)]
    pending = [HumanMessage(content=f"pending-{i} with enough text" * 10) for i in range(2)]
    _write_disk(path, disk)
    with recent_file.recent_file_lock(path):
        recent_file.set_recent_pending_unlocked(path, pending)
    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 20)

    assert asyncio.run(mgr.enforce_hard_cap(name)) == "committed"
    assert asyncio.run(mgr.enforce_hard_cap(name)) == "skipped"

    persisted = _read_disk(path)
    assert [message.content for message in persisted[-2:]] == [
        message.content for message in pending
    ]
    assert len(persisted) < len(disk) + len(pending)
    assert recent_file.get_recent_pending(path) == []
    assert [message.content for message in mgr.user_histories[name]] == [
        message.content for message in persisted
    ]


def test_hard_cap_write_failure_preserves_pending(tmp_path, monkeypatch):
    mgr, name, path = _make_manager(tmp_path)
    disk = [HumanMessage(content=f"disk-{i} with enough text" * 10) for i in range(6)]
    pending = [HumanMessage(content="pending-must-survive" * 10)]
    _write_disk(path, disk)
    with recent_file.recent_file_lock(path):
        recent_file.set_recent_pending_unlocked(path, pending)
    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 20)
    monkeypatch.setattr(
        recent_file,
        "write_recent_payload_unlocked",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("simulated failure")),
    )

    assert asyncio.run(mgr.enforce_hard_cap(name)) == "failed"

    assert [message.content for message in _read_disk(path)] == [
        message.content for message in disk
    ]
    assert [message.content for message in recent_file.get_recent_pending(path)] == [
        message.content for message in pending
    ]


def test_hard_cap_cannot_trim_a_new_identity_with_identical_bytes(tmp_path, monkeypatch):
    mgr, name, path = _make_manager(tmp_path)
    history = [HumanMessage(content=f"same-{i} with enough text" * 10) for i in range(6)]
    _write_disk(path, history)
    gate_entered = threading.Event()
    release_gate = threading.Event()

    def _blocking_gate(*args, **kwargs):
        gate_entered.set()
        assert release_gate.wait(3)

    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 20)
    monkeypatch.setattr("memory.recent.assert_cloudsave_writable", _blocking_gate)
    errors = []

    def _run_hard_cap():
        try:
            asyncio.run(mgr.enforce_hard_cap(name))
        except Exception as exc:  # noqa: BLE001 - asserted in the main thread
            errors.append(exc)

    worker = threading.Thread(target=_run_hard_cap)
    worker.start()
    assert gate_entered.wait(3)

    recent_file.activate_recent_paths([path])
    recent_file.write_recent_payload(path, messages_to_dict(history))
    release_gate.set()
    worker.join(3)

    assert not worker.is_alive()
    assert errors == []
    assert [message.content for message in _read_disk(path)] == [
        message.content for message in history
    ]


def test_hard_cap_rejects_stale_caller_token_before_read(tmp_path, monkeypatch):
    """An old fallback cannot trim a reused identity with matching bytes."""
    mgr, name, path = _make_manager(tmp_path)
    history = [HumanMessage(content=f"same-{i} with enough text" * 10) for i in range(6)]
    _write_disk(path, history)
    admission_generation = recent_file.capture_recent_generation(path)
    recent_file.activate_recent_paths([path])
    _write_disk(path, history)
    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 20)

    asyncio.run(mgr.enforce_hard_cap(
        name,
        expected_generation=admission_generation,
    ))

    assert [message.content for message in _read_disk(path)] == [
        message.content for message in history
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [b"  ", b"{}"])
async def test_fenced_reset_keeps_ordinary_reads_and_accepted_pending_tail(tmp_path, monkeypatch, invalid):
    from memory.recent import RecentHistoryPendingError

    mgr, name, path = _make_manager(tmp_path)
    Path(path).write_bytes(invalid)

    def fence(*args, **kwargs):
        if kwargs["operation"] == "reset":
            raise MaintenanceModeError("maintenance_readonly", operation="reset")

    with monkeypatch.context() as blocked:
        blocked.setattr("memory.recent.assert_cloudsave_writable", fence)
        assert await mgr.aget_recent_history(name) == []
        with pytest.raises(RecentHistoryPendingError):
            await mgr.update_history([HumanMessage("pending")], name, compress=False, defer_summary=True)
        assert Path(path).read_bytes() == invalid
        assert [m.content for m in await mgr.aget_recent_history(name)] == ["pending"]

    await mgr.update_history([HumanMessage("next")], name, compress=False)
    assert [m.content for m in _read_disk(path)] == ["pending", "next"]
    assert not mgr._pending_batches(name)


def test_reset_maintenance_error_still_reaches_update_caller(tmp_path, monkeypatch):
    """The reset fence keeps the pre-lock MaintenanceModeError contract."""
    mgr, name, path = _make_manager(tmp_path)
    Path(path).write_text("{broken", encoding="utf-8")
    calls = 0

    def _fence(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise MaintenanceModeError(
                "maintenance_readonly", operation="reset", target="recent.json",
            )

    monkeypatch.setattr("memory.recent.assert_cloudsave_writable", _fence)

    with pytest.raises(MaintenanceModeError):
        asyncio.run(mgr.update_history([HumanMessage(content="new")], name, compress=False))
    assert Path(path).read_text(encoding="utf-8") == "{broken"


# ─────────────── lock identity ───────────────


def test_lock_is_keyed_by_file_not_by_name(tmp_path):
    """The same file reached through different spellings shares one lock."""
    target = tmp_path / "recent.json"
    a = recent_file.recent_file_lock(str(target))
    b = recent_file.recent_file_lock(target)
    c = recent_file.recent_file_lock(str(tmp_path / "sub" / ".." / "recent.json"))
    assert a is b is c
    other = recent_file.recent_file_lock(str(tmp_path / "other.json"))
    assert other is not a


@pytest.mark.skipif(os.name != "nt", reason="Windows path identity is case-insensitive")
def test_lock_key_normalizes_windows_path_case(tmp_path):
    """Case aliases of one Windows path must share the same lock."""
    target = str(tmp_path / "Recent.JSON")
    assert recent_file.recent_file_lock(target) is recent_file.recent_file_lock(target.swapcase())


def test_lock_registry_is_thread_safe(tmp_path):
    """Concurrent first-touch of one path must not mint two locks."""
    target = str(tmp_path / "recent.json")
    seen: list[threading.Lock] = []
    barrier = threading.Barrier(8)

    def _grab():
        barrier.wait()
        seen.append(recent_file.recent_file_lock(target))

    threads = [threading.Thread(target=_grab) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len({id(lock) for lock in seen}) == 1


@pytest.mark.parametrize('entry', ['single', 'access', 'multiple'])
def test_recent_lock_serializes_separate_processes(tmp_path, entry):
    import subprocess
    import sys

    path = tmp_path / 'uncreated-role' / 'recent.json'
    ready, done = tmp_path / 'ready', tmp_path / 'done'
    child = '''
import sys
from pathlib import Path
from utils.recent_file import recent_file_access,recent_file_lock
from utils.file_utils import atomic_write_json
lock=recent_file_lock(sys.argv[1])
blocked=not lock.acquire(blocking=False)
if not blocked:
    lock.release()
atomic_write_json(sys.argv[2],blocked)
with recent_file_access(sys.argv[1]):
    Path(sys.argv[3]).touch()
'''
    scope = (recent_file.recent_file_lock(path) if entry == 'single' else
             recent_file.recent_file_access(path) if entry == 'access' else
             recent_file.recent_file_locks([path, tmp_path / 'other.json']))
    process = None
    try:
        with scope:
            process = subprocess.Popen([sys.executable, '-c', child, str(path), str(ready), str(done)],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            budget = WaitBudget(5)
            while not ready.exists() and not budget.spent():
                time.sleep(0.01)
            assert ready.exists(), 'separate reader did not start'
            assert json.loads(ready.read_text()) is True, 'another process acquired the same file lock'
            assert not done.exists(), 'another process entered the protected file section'
        _, stderr = process.communicate(timeout=5)
        assert process.returncode == 0, stderr
        assert done.exists()
        assert not path.parent.exists(), 'locking a stale path must not create a character directory'
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)


def test_recent_process_lock_is_released_on_owner_exit(tmp_path):
    import subprocess
    import sys

    path, ready = tmp_path / 'recent.json', tmp_path / 'holder-ready'
    child = '''
import sys,time
from utils.recent_file import recent_file_lock
from utils.file_utils import atomic_write_json
with recent_file_lock(sys.argv[1]):
    atomic_write_json(sys.argv[2],True)
    time.sleep(30)
'''
    process = subprocess.Popen([sys.executable, '-c', child, str(path), str(ready)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    lock = recent_file.recent_file_lock(path)
    try:
        budget = WaitBudget(5)
        while not ready.exists() and not budget.spent():
            time.sleep(0.01)
        assert ready.exists()
        assert lock.acquire(blocking=False) is False
        process.kill()
        process.communicate(timeout=5)
        assert lock.acquire(timeout=3) is True
        lock.release()
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)


def test_recent_process_lock_can_be_released_by_another_worker(tmp_path):
    import subprocess
    import sys

    path = tmp_path / 'recent.json'
    lock = recent_file.recent_file_lock(path)
    lock.acquire()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(lock.release).result(timeout=3)
    child = '''
import sys
from utils.recent_file import recent_file_lock
lock=recent_file_lock(sys.argv[1])
assert lock.acquire(blocking=False)
lock.release()
'''
    subprocess.run([sys.executable, '-c', child, str(path)], check=True,
                   capture_output=True, text=True, timeout=5)


def test_recent_lock_failure_releases_both_single_and_previously_acquired_gates(tmp_path, monkeypatch):
    first = recent_file.recent_file_lock(tmp_path / 'a.json')
    second = recent_file.recent_file_lock(tmp_path / 'b.json')

    def fail(*args, **kwargs):
        raise OSError('synthetic OS lock failure')

    try:
        with monkeypatch.context() as patch:
            patch.setattr(second._file, 'acquire', fail)
            with pytest.raises(OSError, match='synthetic OS lock failure'):
                second.acquire()
            assert not second.locked()
            with pytest.raises(OSError, match='synthetic OS lock failure'):
                with recent_file.recent_file_locks([tmp_path / 'a.json', tmp_path / 'b.json']):
                    pass
            assert not first.locked() and not second.locked()
        with recent_file.recent_file_locks([tmp_path / 'a.json', tmp_path / 'b.json']):
            assert first.locked() and second.locked()
    finally:
        for lock in (first, second):
            if lock.locked():
                lock.release()


@pytest.mark.asyncio
async def test_recent_file_route_maps_deleted_identity_to_not_found(
    tmp_path, monkeypatch,
):
    """A read racing with character deletion preserves the route's 404 contract."""
    import main_routers.memory_router as memory_router
    import utils.config_manager as config_manager_module

    recent_path = tmp_path / "Role" / "recent.json"
    recent_path.parent.mkdir()
    recent_path.write_text("[]", encoding="utf-8")

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    def _raise_deleted(_path):
        raise recent_file.RecentFileDeletedError("deleted during read")

    monkeypatch.setattr(config_manager_module, "get_config_manager", lambda: _Config())
    monkeypatch.setattr(memory_router, "_read_recent_browser_snapshot", _raise_deleted)

    response = await memory_router.get_recent_file("recent_Role.json")

    assert response.status_code == 404
    assert json.loads(response.body)["error"] == "文件不存在"


@pytest.mark.asyncio
async def test_recent_file_route_includes_pending_before_authoritative_save(
    tmp_path, monkeypatch,
):
    """The browser must not erase accepted pending turns when saving its view."""
    import main_routers.memory_router as memory_router
    import utils.config_manager as config_manager_module

    recent_path = tmp_path / "Role" / "recent.json"
    recent_path.parent.mkdir()
    _write_disk(recent_path, [HumanMessage(content="disk")])
    with recent_file.recent_file_access(recent_path) as resolved_path:
        recent_file.set_recent_pending_unlocked(
            resolved_path, [HumanMessage(content="accepted-pending")],
        )

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    monkeypatch.setattr(config_manager_module, "get_config_manager", lambda: _Config())

    response = await memory_router.get_recent_file("recent_Role.json")
    payload = json.loads(response["content"])

    assert [item["data"]["content"] for item in payload] == [
        "disk",
        "accepted-pending",
    ]
    assert response["fingerprint"] == memory_router._recent_browser_fingerprint(
        response["content"],
    )


@pytest.mark.unit
def test_recent_browser_stale_save_preserves_new_pending_batch(tmp_path):
    from main_routers import memory_router
    from utils import recent_file
    from utils.llm_client import HumanMessage

    recent_path = tmp_path / "Role" / "recent.json"
    recent_path.parent.mkdir(parents=True)
    recent_file.write_recent_payload(
        recent_path,
        [{"type": "human", "data": {"content": "disk"}}],
    )
    generation = recent_file.capture_recent_generation(recent_path)
    loaded_text = memory_router._read_recent_browser_text(recent_path)
    loaded_fingerprint = memory_router._recent_browser_fingerprint(loaded_text)
    loaded_identity = memory_router._recent_browser_identity_token(recent_path)

    with recent_file.recent_file_access(recent_path) as resolved_path:
        recent_file.set_recent_pending_unlocked(
            resolved_path, [HumanMessage(content="arrived-after-read")],
        )

    result = memory_router._write_recent_browser_payload(
        recent_path,
        [{"type": "human", "data": {"content": "stale-editor"}}],
        expected_fingerprint=loaded_fingerprint,
        expected_identity_token=loaded_identity,
        expected_generation=generation,
    )

    assert result.saved is False
    assert result.fingerprint != loaded_fingerprint
    assert json.loads(recent_path.read_text(encoding="utf-8"))[0]["data"]["content"] == "disk"
    with recent_file.recent_file_access(recent_path) as resolved_path:
        pending = recent_file.get_recent_pending_unlocked(resolved_path)
    assert [message.content for message in pending] == ["arrived-after-read"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_recent_file_route_rejects_stale_browser_snapshot(tmp_path, monkeypatch):
    from main_routers import memory_router
    import utils.config_manager as config_manager_module

    recent_path = tmp_path / "Role" / "recent.json"
    recent_path.parent.mkdir(parents=True)
    recent_file.write_recent_payload(
        recent_path,
        [{"type": "human", "data": {"content": "disk"}}],
    )

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    class _Request:
        async def json(self):
            return {
                "filename": "recent_Role.json",
                "chat": [{"role": "human", "text": "stale-editor"}],
                "fingerprint": loaded["fingerprint"],
                "identity_token": loaded["identity_token"],
            }

    monkeypatch.setattr(config_manager_module, "get_config_manager", lambda: _Config())
    monkeypatch.setattr(memory_router, "assert_cloudsave_writable", lambda *a, **k: None)
    loaded = await memory_router.get_recent_file("recent_Role.json")
    with recent_file.recent_file_access(recent_path) as resolved_path:
        recent_file.set_recent_pending_unlocked(
            resolved_path, [HumanMessage(content="arrived-after-read")],
        )

    response = await memory_router.save_recent_file(_Request())

    assert response.status_code == 409
    assert json.loads(response.body)["code"] == "RECENT_FILE_CONFLICT"
    with recent_file.recent_file_access(recent_path) as resolved_path:
        pending = recent_file.get_recent_pending_unlocked(resolved_path)
    assert [message.content for message in pending] == ["arrived-after-read"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cancelled_browser_save_finishes_commit_and_correction_cancel(
    tmp_path, monkeypatch,
):
    """A cancelled request must not detach its file worker or post-save cleanup."""
    from main_routers import memory_router
    import httpx2 as httpx
    import utils.config_manager as config_manager_module

    recent_path = tmp_path / "Role" / "recent.json"
    recent_path.parent.mkdir(parents=True)
    recent_file.write_recent_payload(
        recent_path,
        [{"type": "human", "data": {"content": "disk"}}],
    )

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    class _Request:
        async def json(self):
            return {
                "filename": "recent_Role.json",
                "chat": [{"role": "human", "text": "edited"}],
                "fingerprint": loaded["fingerprint"],
                "identity_token": loaded["identity_token"],
            }

    posted = []

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, url, **_kwargs):
            posted.append(url)

    monkeypatch.setattr(config_manager_module, "get_config_manager", lambda: _Config())
    monkeypatch.setattr(memory_router, "assert_cloudsave_writable", lambda *a, **k: None)
    loaded = await memory_router.get_recent_file("recent_Role.json")
    worker_started = threading.Event()
    finish_worker = threading.Event()
    original_write = memory_router._write_recent_browser_payload

    def _blocked_write(*args, **kwargs):
        worker_started.set()
        assert finish_worker.wait(timeout=3)
        return original_write(*args, **kwargs)

    monkeypatch.setattr(memory_router, "_write_recent_browser_payload", _blocked_write)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kwargs: _Client())

    operation = asyncio.create_task(memory_router.save_recent_file(_Request()))
    while not worker_started.is_set():
        await asyncio.sleep(0)
    operation.cancel()
    await asyncio.sleep(0)
    assert not operation.done()
    finish_worker.set()

    with pytest.raises(asyncio.CancelledError):
        await operation
    assert json.loads(recent_path.read_text(encoding="utf-8"))[0]["data"]["content"] == "edited"
    assert posted and posted[0].endswith("/cancel_correction/Role")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_recent_file_route_saves_the_resolved_legacy_layout(
    tmp_path, monkeypatch,
):
    from main_routers import memory_router
    import utils.config_manager as config_manager_module

    runtime_root = tmp_path / "runtime"
    project_root = tmp_path / "project"
    project_root.mkdir()
    legacy_path = project_root / "recent_Role.json"
    recent_file.write_recent_payload(
        legacy_path,
        [{"type": "human", "data": {"content": "legacy-disk"}}],
    )

    class _Config:
        memory_dir = runtime_root
        project_memory_dir = project_root

    class _Request:
        async def json(self):
            return {
                "filename": "recent_Role.json",
                "chat": [{"role": "human", "text": "edited"}],
                "fingerprint": loaded["fingerprint"],
                "identity_token": loaded["identity_token"],
            }

    monkeypatch.setattr(config_manager_module, "get_config_manager", lambda: _Config())
    monkeypatch.setattr(memory_router, "assert_cloudsave_writable", lambda *a, **k: None)
    loaded = await memory_router.get_recent_file("recent_Role.json")

    response = await memory_router.save_recent_file(_Request())

    assert response["success"] is True
    assert not (runtime_root / "Role" / "recent.json").exists()
    saved = json.loads(legacy_path.read_text(encoding="utf-8"))
    assert saved[0]["data"]["content"] == "edited"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_recent_file_route_rejects_same_bytes_from_a_new_identity(
    tmp_path, monkeypatch,
):
    from main_routers import memory_router
    import utils.config_manager as config_manager_module

    recent_path = tmp_path / "Role" / "recent.json"
    recent_path.parent.mkdir()
    recent_file.write_recent_payload(recent_path, [])

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    class _Request:
        async def json(self):
            return {
                "filename": "recent_Role.json",
                "chat": [{"role": "human", "text": "stale-editor"}],
                "fingerprint": loaded["fingerprint"],
                "identity_token": loaded["identity_token"],
            }

    monkeypatch.setattr(config_manager_module, "get_config_manager", lambda: _Config())
    monkeypatch.setattr(memory_router, "assert_cloudsave_writable", lambda *a, **k: None)
    loaded = await memory_router.get_recent_file("recent_Role.json")
    recent_file.activate_recent_paths([recent_path])

    response = await memory_router.save_recent_file(_Request())

    assert response.status_code == 409
    assert json.loads(response.body)["code"] == "RECENT_FILE_CONFLICT"
    assert json.loads(recent_path.read_text(encoding="utf-8")) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_recent_file_route_maps_generation_race_to_conflict(
    tmp_path, monkeypatch,
):
    """An identity replacement after admission returns current CAS tokens."""
    from main_routers import memory_router
    import utils.config_manager as config_manager_module

    recent_path = tmp_path / "Role" / "recent.json"
    recent_path.parent.mkdir()
    recent_file.write_recent_payload(recent_path, [])

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    class _Request:
        async def json(self):
            return {
                "filename": "recent_Role.json",
                "chat": [{"role": "human", "text": "stale-editor"}],
                "fingerprint": loaded["fingerprint"],
                "identity_token": loaded["identity_token"],
            }

    monkeypatch.setattr(config_manager_module, "get_config_manager", lambda: _Config())
    monkeypatch.setattr(memory_router, "assert_cloudsave_writable", lambda *a, **k: None)
    loaded = await memory_router.get_recent_file("recent_Role.json")
    original_write = memory_router._write_recent_browser_payload

    def _replace_identity_before_lock(*args, **kwargs):
        recent_file.activate_recent_paths([recent_path])
        recent_file.write_recent_payload(
            recent_path,
            [{"type": "human", "data": {"content": "replacement"}}],
        )
        return original_write(*args, **kwargs)

    monkeypatch.setattr(
        memory_router,
        "_write_recent_browser_payload",
        _replace_identity_before_lock,
    )

    response = await memory_router.save_recent_file(_Request())
    payload = json.loads(response.body)

    assert response.status_code == 409
    assert payload["code"] == "RECENT_FILE_CONFLICT"
    assert payload["fingerprint"] == memory_router._recent_browser_fingerprint(
        memory_router._read_recent_browser_text(recent_path)
    )
    assert payload["identity_token"] == memory_router._recent_browser_identity_token(
        recent_path
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_stale_browser_save_does_not_recreate_deleted_character_directory(
    tmp_path, monkeypatch,
):
    """A stale editor must fail CAS before any parent directory is created."""
    from main_routers import memory_router
    import shutil
    from utils.character_memory import character_memory_exists
    import utils.config_manager as config_manager_module

    recent_path = tmp_path / "Role" / "recent.json"
    recent_path.parent.mkdir()
    recent_file.write_recent_payload(recent_path, [])

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

    class _Request:
        async def json(self):
            return {
                "filename": "recent_Role.json",
                "chat": [{"role": "human", "text": "stale-editor"}],
                "fingerprint": loaded["fingerprint"],
                "identity_token": loaded["identity_token"],
            }

    monkeypatch.setattr(config_manager_module, "get_config_manager", lambda: _Config())
    monkeypatch.setattr(memory_router, "assert_cloudsave_writable", lambda *a, **k: None)
    loaded = await memory_router.get_recent_file("recent_Role.json")
    original_capture = memory_router.capture_recent_generation

    def _delete_after_admission(path):
        generation = original_capture(path)
        shutil.rmtree(recent_path.parent)
        recent_file.activate_recent_paths([recent_path])
        return generation

    monkeypatch.setattr(
        memory_router,
        "capture_recent_generation",
        _delete_after_admission,
    )

    response = await memory_router.save_recent_file(_Request())

    assert response.status_code == 409
    assert json.loads(response.body)["code"] == "RECENT_FILE_CONFLICT"
    assert not recent_path.parent.exists()
    assert not character_memory_exists(_Config(), "Role")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_update_history_propagates_stale_identity_rejection(tmp_path, monkeypatch):
    """A rejected recent append must abort the caller's remaining persistence."""
    mgr, name, _path = _make_manager(tmp_path)

    def _reject(*_args, **_kwargs):
        raise recent_file.RecentFileDeletedError("identity replaced")

    monkeypatch.setattr(mgr, "_append_and_persist_locked", _reject)

    with pytest.raises(recent_file.RecentFileDeletedError):
        await mgr.update_history(
            [HumanMessage(content="stale turn")],
            name,
            compress=False,
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_recent_file_route_rejects_save_without_loaded_snapshot_tokens():
    from main_routers import memory_router

    class _Request:
        async def json(self):
            return {
                "filename": "recent_Role.json",
                "chat": [],
            }

    response = await memory_router.save_recent_file(_Request())

    assert response.status_code == 409
    assert "重新加载" in json.loads(response.body)["error"]


def test_review_close_failure_does_not_mask_a_valid_review(tmp_path):
    """Closing the review client is cleanup; a close error must not turn a
    valid corrected dialogue into a failed review."""
    snapshot = _review_snapshot()
    mgr, name, path = _make_manager(tmp_path)
    _write_disk(path, snapshot)

    class _CloseBoomLLM(_ReviewLLM):
        async def aclose(self) -> None:
            raise RuntimeError("close boom")

    setattr(mgr, "_get_review_llm", lambda: _CloseBoomLLM(_review_corrected()))

    result = asyncio.run(mgr.review_history(name, snapshot=list(snapshot)))

    assert result[0] == 'patched'


@pytest.mark.parametrize('broken', ['{', '{"bad":true}'])
def test_corrupt_optional_receipt_does_not_block_ordinary_save(tmp_path, broken):
    import utils.recent_file as recent
    path = tmp_path / 'recent.json'
    path.write_text('[]')
    recent_path = recent.recent_sidecar_path(path, recent._write_receipts_filename(path))
    from pathlib import Path
    Path(recent_path).write_text(broken)
    with recent.recent_file_access(path) as resolved:
        recent.write_recent_payload_unlocked(resolved, [{'role': 'user', 'content': 'saved'}])
        with pytest.raises(ValueError, match='^invalid_recent_write_receipt$'):
            recent.read_recent_write_receipt_unlocked(resolved, 'domain', 'token')
        with pytest.raises(ValueError, match='^invalid_recent_write_receipt$'):
            recent.write_recent_payload_unlocked(resolved, [], receipt=('domain', 'token'))
    assert 'saved' in path.read_text()
