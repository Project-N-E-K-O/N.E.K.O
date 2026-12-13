"""A Steam client that never answers must not hang the backend.

Right after a Windows boot, Steam may still be updating or logging in.
``SteamAPI_Init`` then waits without a timeout, and it runs on every startup.
"""
from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

import pytest

import steamworks
from steamworks.exceptions import SteamConnectionException, SteamNotRunningException


def _unloaded_steamworks(steam_init):
    """A STEAMWORKS whose native library is replaced, without loading the real one."""
    handle = steamworks.STEAMWORKS.__new__(steamworks.STEAMWORKS)
    handle._loaded = True
    handle._steam_api_cdll = None
    handle._cdll = SimpleNamespace(SteamInit=steam_init)
    handle.IsSteamRunning = lambda: True
    return handle


@pytest.fixture(autouse=True)
def _isolated_native_init(monkeypatch):
    monkeypatch.setattr(steamworks, "_native_init_guard", threading.Lock())
    monkeypatch.setattr(steamworks, "STEAM_INIT_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(steamworks, "_registered_steam_process_is_stale", lambda: False)


@pytest.mark.unit
def test_hung_init_times_out_then_fails_fast_then_recovers(monkeypatch):
    release = threading.Event()
    calls = []

    def _steam_init():
        calls.append(1)
        release.wait(10)
        return 0

    handle = _unloaded_steamworks(_steam_init)
    try:
        with pytest.raises(SteamConnectionException, match="did not respond"):
            handle.initialize()

        # A second native call must not start while the first one is still stuck,
        # and later lazy attempts must not wait for the timeout again.
        monkeypatch.setattr(steamworks, "STEAM_INIT_TIMEOUT_SECONDS", 10)
        started = time.monotonic()
        with pytest.raises(SteamConnectionException, match="still waiting"):
            _unloaded_steamworks(_steam_init).initialize()
        assert time.monotonic() - started < 5
        assert calls == [1]
    finally:
        release.set()

    # The client finally answered: the guard is free and a retry works.
    assert steamworks._native_init_guard.acquire(timeout=5)
    steamworks._native_init_guard.release()
    assert handle.initialize() is True
    assert calls == [1, 1]


@pytest.mark.unit
def test_startup_attempt_waits_for_a_pending_call_within_its_own_timeout(monkeypatch):
    """The launcher gave up shortly before Steam answered; main's startup init must still connect."""
    release = threading.Event()
    running = []
    overlaps = []

    def _steam_init():
        overlaps.append(len(running))
        running.append(1)
        release.wait(10)
        running.pop()
        return 0

    with pytest.raises(SteamConnectionException, match="did not respond"):
        _unloaded_steamworks(_steam_init).initialize()

    # Still stuck: the wait ends within the timeout and starts no second native call.
    started = time.monotonic()
    with pytest.raises(SteamConnectionException, match="still waiting"):
        _unloaded_steamworks(_steam_init).initialize(wait_for_pending=True)
    assert 0.15 < time.monotonic() - started < 5
    assert overlaps == [0]

    monkeypatch.setattr(steamworks, "STEAM_INIT_TIMEOUT_SECONDS", 10)
    threading.Timer(0.1, release.set).start()
    assert _unloaded_steamworks(_steam_init).initialize(wait_for_pending=True) is True
    assert overlaps == [0, 0]


@pytest.mark.unit
@pytest.mark.parametrize("quiet", [False, True])
def test_only_the_startup_attempt_waits_for_a_pending_call(monkeypatch, quiet):
    from app import main_server

    waits = []

    class _FakeSteamworks:
        def initialize(self, *, wait_for_pending=False):
            waits.append(wait_for_pending)
            raise SteamConnectionException("still waiting")

    monkeypatch.setattr(steamworks, "STEAMWORKS", _FakeSteamworks)
    assert main_server.initialize_steamworks(quiet=quiet) is None
    assert waits == [not quiet]


@pytest.mark.unit
def test_native_result_and_error_still_reach_the_caller():
    with pytest.raises(SteamConnectionException, match="Not logged on"):
        _unloaded_steamworks(lambda: 3).initialize()

    def _access_violation():
        raise OSError("exception: access violation reading 0x0")

    with pytest.raises(OSError, match="access violation"):
        _unloaded_steamworks(_access_violation).initialize()
    assert _unloaded_steamworks(lambda: 0).initialize() is True


@pytest.mark.unit
def test_stale_steam_pid_never_reaches_the_native_init(monkeypatch):
    monkeypatch.setattr(steamworks, "_registered_steam_process_is_stale", lambda: True)
    calls = []
    with pytest.raises(SteamNotRunningException, match="stale"):
        _unloaded_steamworks(lambda: calls.append(1) or 0).initialize()
    assert calls == []


@pytest.mark.unit
@pytest.mark.skipif(sys.platform != "win32", reason="reads the Windows registry")
@pytest.mark.parametrize(("name", "stale"), [("steam.exe", False), ("Steam.exe", False), ("SteamChina.exe", False), ("svchost.exe", True)])
def test_stale_check_compares_the_registered_process_name(monkeypatch, name, stale):
    import winreg

    import psutil

    monkeypatch.undo()
    monkeypatch.setattr(winreg, "OpenKey", lambda *_args: _NullKey())
    monkeypatch.setattr(winreg, "QueryValueEx", lambda *_args: (4321, winreg.REG_DWORD))
    monkeypatch.setattr(psutil, "Process", lambda pid: SimpleNamespace(name=lambda: name))
    assert steamworks._registered_steam_process_is_stale() is stale


class _NullKey:
    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False
