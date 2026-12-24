"""Exercise the real scanner/host fork race without starting user plugins."""
from __future__ import annotations

import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from plugin.core.host import PluginHost
from plugin.server.application.plugins.metadata_scanner import PluginMetadataScanError, scan_plugin_metadata_isolated
from utils import process_creation

from tests.support.loop_waits import WaitBudget


def _hold_inherited_descriptors(release) -> None:
    release.wait(15)


_HOST_STARTER_THREAD = "race-host-starter"


class _QueueObservingLock:
    """Report when the host starter has to wait for a busy creation window."""

    def __init__(self, host_queued: threading.Event) -> None:
        self._lock = threading.Lock()
        self._host_queued = host_queued

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        # An uncontended acquire is not queuing: if the scanner skipped the
        # window, the host must go on to fork and be caught doing so.
        if self._lock.acquire(False):
            return True
        if not blocking:
            return False
        if threading.current_thread().name == _HOST_STARTER_THREAD:
            self._host_queued.set()
        return self._lock.acquire(True, timeout)

    def release(self) -> None:
        self._lock.release()


@pytest.mark.skipif(
    not hasattr(os, "fork") or not hasattr(subprocess, "_fork_exec"),
    reason="requires the CPython POSIX fork/exec pipe implementation",
)
def test_scanner_finishes_while_a_concurrent_plugin_process_stays_alive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sibling must not retain Popen's temporary exec-error pipe writer."""
    (tmp_path / "race_plugin.py").write_text("class Plugin:\n    pass\n", encoding="utf-8")
    config = tmp_path / "plugin.toml"
    config.write_text("[plugin]\nid='race_plugin'\n", encoding="utf-8")
    context = multiprocessing.get_context("fork")
    release_child = context.Event()
    exec_window = threading.Event()
    host_decided = threading.Event()
    host_forked = threading.Event()
    window_closed = threading.Event()
    host_started = threading.Event()
    scan_finished = threading.Event()
    window_violations: list[str] = []
    errors: list[BaseException] = []
    results: list[object] = []
    real_fork_exec = subprocess._fork_exec

    def overlap_host_fork(*args, **kwargs):
        pid = real_fork_exec(*args, **kwargs)
        # At this point Popen still owns its close-on-exec error-pipe writer.
        # A bare multiprocessing fork copies it even though exec would close it.
        exec_window.set()
        # Hold the window open until the host either forks inside it (the
        # bug) or queues for creation (the fix). No timing decides the result.
        if not host_decided.wait(5):
            window_violations.append("host neither queued for creation nor forked")
        elif host_forked.is_set():
            window_violations.append("host forked inside the scanner's exec window")
        window_closed.set()
        return pid

    monkeypatch.setattr(subprocess, "_fork_exec", overlap_host_fork)
    monkeypatch.setattr(process_creation, "_creation_lock", _QueueObservingLock(host_decided))
    host = object.__new__(PluginHost)
    host.process = context.Process(target=_hold_inherited_descriptors, args=(release_child,))
    real_process_start = host.process.start

    def record_host_fork() -> None:
        real_process_start()
        host_forked.set()
        host_decided.set()

    monkeypatch.setattr(host.process, "start", record_host_fork)

    def scan():
        try:
            results.append(scan_plugin_metadata_isolated(
                plugin_id="race_plugin", module_path="race_plugin", class_name="Plugin",
                config_path=config, conf={}, pdata={}, python_requirement_paths=[tmp_path], timeout=10,
            ))
        except BaseException as error:
            errors.append(error)
        finally:
            scan_finished.set()

    def start_host():
        try:
            host._start_process()
            host_started.set()
        except BaseException as error:
            errors.append(error)

    scanner = threading.Thread(target=scan, daemon=True)
    starter = threading.Thread(target=start_host, name=_HOST_STARTER_THREAD, daemon=True)
    scanner.start()
    try:
        assert exec_window.wait(5), "scanner did not enter process creation"
        starter.start()
        assert window_closed.wait(5), "scanner's exec window did not close"
        if window_violations:
            raise AssertionError(window_violations[0])
        assert scan_finished.wait(5), (
            "metadata scan is stuck in Popen while a live sibling owns its exec-error pipe"
        )
        assert host_started.wait(5)
        assert host.process.is_alive(), "scan must complete before the sibling exits"
        assert not errors, errors
        assert len(results) == 1
    finally:
        window_closed.set()
        host_decided.set()
        release_child.set()
        if starter.ident is not None:
            starter.join(5)
        if host.process.pid is not None:
            host.process.join(5)
            if host.process.is_alive():
                host.process.kill()
                host.process.join(5)
            host.process.close()
        scanner.join(5)
    assert not scanner.is_alive()
    assert not starter.is_alive()


def test_scan_budget_includes_waiting_for_a_sibling_creation(tmp_path, monkeypatch):
    occupied = threading.Event()
    release = threading.Event()

    def occupy():
        occupied.set()
        assert release.wait(5)

    owner = threading.Thread(target=lambda: process_creation.start(SimpleNamespace(start=occupy)), daemon=True)
    owner.start()
    assert occupied.wait(3)

    def forbidden(*args, **kwargs):
        raise AssertionError("expired scan must not create a metadata worker later")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    try:
        with pytest.raises(PluginMetadataScanError) as caught:
            scan_plugin_metadata_isolated(
                plugin_id="demo", module_path="unused", class_name="Plugin",
                config_path=tmp_path / "plugin.toml", conf={}, pdata={}, timeout=0.05,
            )
        assert caught.value.error_type == "TimeoutExpired"
    finally:
        release.set()
        owner.join(3)
    assert not owner.is_alive()


def test_plugin_import_does_not_hold_the_creation_window(tmp_path):
    ready = tmp_path / "import-ready"
    release_import = tmp_path / "release-import"
    (tmp_path / "slow_import.py").write_text(
        "from pathlib import Path\nimport time\n"
        f"Path({str(ready)!r}).touch()\n"
        "deadline = time.monotonic() + 10\n"
        f"while not Path({str(release_import)!r}).exists():\n"
        "    if time.monotonic() > deadline: raise RuntimeError('test import not released')\n"
        "    time.sleep(0.01)\n"
        "class Plugin:\n    pass\n", encoding="utf-8",
    )
    config = tmp_path / "plugin.toml"
    config.write_text("[plugin]\nid='slow_import'\n", encoding="utf-8")
    errors = []

    def scan():
        try:
            scan_plugin_metadata_isolated(
                plugin_id="slow_import", module_path="slow_import", class_name="Plugin",
                config_path=config, conf={}, pdata={}, python_requirement_paths=[tmp_path], timeout=10,
            )
        except BaseException as error:
            errors.append(error)

    scanner = threading.Thread(target=scan, daemon=True)
    scanner.start()
    try:
        budget = WaitBudget(5)
        while not ready.exists() and not budget.spent():
            threading.Event().wait(0.01)
        assert ready.exists(), "metadata worker did not begin importing the plugin"
        created = []
        process_creation.start(SimpleNamespace(start=lambda: created.append(True)), deadline=time.monotonic() + 1)
        assert created == [True]
        assert scanner.is_alive(), "creation must be allowed before the slow import completes"
    finally:
        release_import.touch()
        scanner.join(5)
    assert not scanner.is_alive()
    assert not errors, errors


def test_scan_reaps_a_process_returned_after_its_creation_deadline(tmp_path, monkeypatch):
    from plugin.server.application.plugins import metadata_scanner

    processes = []

    def create(*args, **kwargs):
        process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=os.name != "nt",
        )
        processes.append(process)
        return process

    # Only the scanner's clock advances; never replace the stdlib clock shared
    # by the creation lock, psutil, timers and background framework threads.
    ticks = iter([0.0, 2.0])
    monkeypatch.setattr(metadata_scanner, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(process_creation, "popen", create)
    try:
        with pytest.raises(PluginMetadataScanError) as caught:
            scan_plugin_metadata_isolated(
                plugin_id="demo", module_path="unused", class_name="Plugin",
                config_path=tmp_path / "plugin.toml", conf={}, pdata={}, timeout=1,
            )
        assert caught.value.error_type == "TimeoutExpired"
        assert processes[0].poll() is not None
        assert processes[0].stdin.closed
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=3)
            for stream in (process.stdin, process.stdout, process.stderr):
                stream.close()


def _report_start_method(plugin_id, entry_point, report_path, downlink, uplink, token,
                         stop_event, options, **kwargs):
    assert "launcher_core.runtime" not in sys.modules
    assert "app.main_server" not in sys.modules
    # Exercise the actual process and the stop event passed to a plugin runner.
    report_path.write_text(multiprocessing.get_start_method(), encoding="utf-8")
    stop_event.set()


@pytest.mark.skipif("fork" not in multiprocessing.get_all_start_methods(), reason="requires fork")
@pytest.mark.parametrize("launcher_entry", [False, True])
def test_macos_plugin_does_not_inherit_merged_host_fork_context(tmp_path, monkeypatch, launcher_entry):
    from plugin.core import host as host_module

    if launcher_entry:
        import __main__
        from pathlib import Path
        launcher = Path(__file__).resolve().parents[4] / "launcher.py"
        assert launcher.is_file()
        # pytest-xdist workers run under execnet, whose __main__ has no
        # __file__; raising=False adds it and teardown removes it again.
        monkeypatch.setattr(__main__, "__file__", str(launcher), raising=False)
        monkeypatch.setattr(__main__, "__spec__", None, raising=False)

    # Model the merged launcher's fork default without changing the test runner's
    # global multiprocessing configuration. Also runs on Linux CI.
    monkeypatch.setattr(host_module, "multiprocessing", multiprocessing.get_context("fork"))
    monkeypatch.setattr(host_module, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(host_module, "_plugin_process_runner", _report_start_method)
    report = tmp_path / "start-method"
    host = PluginHost("probe", "probe:Plugin", report)
    try:
        host._start_process()
        host.process.join(15)
        assert host.process.exitcode == 0
        assert report.read_text(encoding="utf-8") == "spawn"
        assert host._process_stop_event.is_set()
    finally:
        if host.process.is_alive():
            host.process.kill()
            host.process.join(5)
        host.process.close()
        host.transport.close()
