"""Theater saves wait out a briefly held cloud-apply lock, within a bound.

``_numeric_write_transaction`` retries ``CLOUDSAVE_WRITE_FENCE_ACTIVE`` while the root
mode is normal (another writer holds the cloud-apply lock for a moment), gives up with
the same error after ``_WRITE_FENCE_RETRY_SECONDS``, and never retries a write-blocking
mode (migration / restore). The save body runs only while the lock is held, so a
failed wait never writes and concurrent saves never interleave.
"""

from __future__ import annotations

from contextlib import contextmanager
import sys
import threading
import time
from pathlib import Path

import pytest

from main_routers import numeric_theater_router as router
from utils.cloudsave_runtime import MaintenanceModeError


class _ConfigManager:
    def __init__(self, root: Path):
        self.app_docs_dir = root
        self.config_dir = root / "config"
        self.local_state_dir = root.parent / (root.name + "-local-state")

    def ensure_local_state_directory(self):
        self.local_state_dir.mkdir(parents=True, exist_ok=True)
        return True

    def load_root_state(self) -> dict:
        return {"mode": "normal"}


def _transaction(manager):
    return router._numeric_write_transaction(manager, router._numeric_root(manager))


@pytest.fixture
def fast_retry(monkeypatch):
    monkeypatch.setattr(router, "_WRITE_FENCE_RETRY_INTERVAL_SECONDS", 0.01)


def _fake_fence(monkeypatch, lock: threading.Lock, mode: str = "normal", busy: threading.Event | None = None):
    """A cloud-apply fence that fails at once (like the non-blocking OS lock) while ``lock`` is held.

    ``busy`` is set after the first attempt that found the lock taken.
    """
    attempts = []

    @contextmanager
    def fence(*args, **kwargs):
        attempts.append(time.monotonic())
        if not lock.acquire(blocking=False):
            if busy is not None:
                busy.set()
            raise MaintenanceModeError(mode, operation="save", target="theater/numeric_v2")
        try:
            yield
        finally:
            lock.release()

    monkeypatch.setattr(router, "cloudsave_writable_transaction", fence)
    return attempts


def test_save_waits_for_a_briefly_held_lock_then_writes(tmp_path, monkeypatch, fast_retry):
    lock = threading.Lock()
    busy = threading.Event()
    attempts = _fake_fence(monkeypatch, lock, busy=busy)
    lock.acquire()

    def release_once_contended():
        # Release only after the save has really hit the busy lock (no fixed delay).
        busy.wait(timeout=10)
        lock.release()

    releaser = threading.Thread(target=release_once_contended)
    releaser.start()
    target = tmp_path / "save.txt"
    with _transaction(_ConfigManager(tmp_path))():
        target.write_text("saved", encoding="utf-8")
    releaser.join(timeout=10)
    assert busy.is_set()
    assert target.read_text(encoding="utf-8") == "saved"
    assert len(attempts) > 1
    # The lock is released after the body, so the next save goes through at once.
    with _transaction(_ConfigManager(tmp_path))():
        pass


def test_save_gives_up_after_the_bound_without_writing(tmp_path, monkeypatch, fast_retry):
    monkeypatch.setattr(router, "_WRITE_FENCE_RETRY_SECONDS", 0.2)
    lock = threading.Lock()
    attempts = _fake_fence(monkeypatch, lock)
    lock.acquire()
    target = tmp_path / "save.txt"
    started = time.monotonic()
    try:
        with pytest.raises(MaintenanceModeError) as caught:
            with _transaction(_ConfigManager(tmp_path))():
                target.write_text("saved", encoding="utf-8")
    finally:
        lock.release()
    elapsed = time.monotonic() - started
    # The caller sees the usual structured error instead of a silent loss or a hang.
    assert caught.value.code == "CLOUDSAVE_WRITE_FENCE_ACTIVE"
    assert 0.2 <= elapsed < 2.0
    assert not target.exists()
    # Fixed short interval between attempts, not a busy loop.
    assert len(attempts) < 0.2 / 0.01 + 2


@pytest.mark.parametrize("mode", ["maintenance_readonly", "deferred_init"])
def test_write_blocking_mode_fails_fast_without_retry(tmp_path, monkeypatch, fast_retry, mode):
    from utils.cloudsave_runtime import WRITE_BLOCKING_MODES

    assert mode in WRITE_BLOCKING_MODES
    lock = threading.Lock()
    attempts = _fake_fence(monkeypatch, lock, mode=mode)
    lock.acquire()
    try:
        with pytest.raises(MaintenanceModeError):
            with _transaction(_ConfigManager(tmp_path))():
                pass
    finally:
        lock.release()
    assert len(attempts) == 1


def test_error_inside_the_save_releases_the_lock(tmp_path, monkeypatch, fast_retry):
    lock = threading.Lock()
    _fake_fence(monkeypatch, lock)
    with pytest.raises(RuntimeError, match="disk"):
        with _transaction(_ConfigManager(tmp_path))():
            raise RuntimeError("disk")
    assert lock.acquire(blocking=False)
    lock.release()


@pytest.mark.skipif(sys.platform == "win32", reason="holds the POSIX cloud-apply lock file directly")
def test_concurrent_saves_with_the_real_fence_all_land(tmp_path, monkeypatch, fast_retry):
    """Real fence: another holder of the cloud-apply lock file blocks until all four
    theater saves have been turned away at least once; after it lets go, every save
    lands exactly once and none interleave."""
    import fcntl

    manager = _ConfigManager(tmp_path)
    manager.ensure_local_state_directory()
    # A separate open file description conflicts with this process's own flock, like
    # another process (e.g. the memory server applying a write) would.
    holder = open(manager.local_state_dir / "cloud_apply.lock", "w", encoding="utf-8")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
    from utils.cloudsave_runtime import fence as fence_module

    # Wrap the real lock acquisition: record every save thread that found the lock busy.
    contended: set[int] = set()
    all_contended = threading.Event()
    original_acquire = fence_module.acquire_cloud_apply_lock

    def acquire(*args, **kwargs):
        acquired = original_acquire(*args, **kwargs)
        if not acquired:
            contended.add(threading.get_ident())
            if len(contended) == 4:
                all_contended.set()
        return acquired

    monkeypatch.setattr(fence_module, "acquire_cloud_apply_lock", acquire)
    target = tmp_path / "log.txt"
    inside = []
    errors = []
    inside_lock = threading.Lock()

    def save(index):
        try:
            with _transaction(manager)():
                with inside_lock:
                    inside.append(index)
                    assert len(inside) == 1, "two saves inside the transaction at once"
                with target.open("a", encoding="utf-8") as handle:
                    handle.write(f"{index}\n")
                time.sleep(0.01)
                with inside_lock:
                    inside.remove(index)
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=save, args=(index,)) for index in range(4)]
    try:
        for thread in threads:
            thread.start()
        # Every save must have been turned away by the held lock before it is released.
        assert all_contended.wait(timeout=10)
        assert not target.exists()
    finally:
        # Also when an assertion above fails: let go of the lock and wait for the save
        # threads, so none keeps retrying in the background into later tests.
        fcntl.flock(holder.fileno(), fcntl.LOCK_UN)
        holder.close()
        for thread in threads:
            if thread.ident is not None:  # started
                thread.join(timeout=10)
    assert errors == []
    assert sorted(target.read_text(encoding="utf-8").split()) == ["0", "1", "2", "3"]
