# -*- coding: utf-8 -*-
"""Tests for scripts/multi_instance.py (profile creation / manifest / cleanup)."""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "multi_instance.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("neko_multi_instance", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("neko_multi_instance", module)
    spec.loader.exec_module(module)
    return module


mi = _load_module()

UID_A = "a" * 32
UID_B = "b" * 32


def _make_source(root: Path) -> Path:
    cfg = root / "config"
    cfg.mkdir(parents=True)
    (cfg / "characters.json").write_text(json.dumps({
        "主人": {"昵称": "人类"},
        "猫娘": {
            "ALPHA": {"昵称": "ALPHA", "_reserved": {"character_uid": UID_A}},
            "BETA": {"昵称": "BETA", "_reserved": {"character_uid": UID_B}},
        },
        "当前猫娘": "ALPHA",
    }, ensure_ascii=False), encoding="utf-8")
    (cfg / "core_config.json").write_text(json.dumps({"coreApi": "free"}), encoding="utf-8")
    (cfg / "user_preferences.json").write_text("[]", encoding="utf-8")
    return root


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_ports_for_base_offsets():
    assert mi.ports_for_base(49611) == {
        "MAIN_SERVER_PORT": 49611,
        "MEMORY_SERVER_PORT": 49612,
        "TOOL_SERVER_PORT": 49615,
        "USER_PLUGIN_SERVER_PORT": 49616,
    }


def test_choose_port_base_skips_used_and_busy(monkeypatch):
    manifest = {"profiles": {"a": {"port_base": 49611}}}
    # 49111 is busy (e.g. another app); the next block 49211 is free.
    monkeypatch.setattr(mi, "port_is_free", lambda port: port != 49111)
    assert mi.choose_port_base(manifest) == 49211


def test_init_creates_trimmed_isolated_profile(tmp_path, capsys):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"

    rc = mi.main([
        "--root", str(root), "init", "beta",
        "--role", "BETA", "--from-data", str(source),
        "--port-base", "49611",
        "--visit-persona", "我是 BETA，一只测试猫娘。",
    ])
    assert rc == 0
    profile = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert profile["role"] == "BETA"
    assert profile["ports"]["MAIN_SERVER_PORT"] == 49611
    assert profile["character_uid"] == UID_B
    assert profile["build_id"]
    assert not list(root.glob(".rebuild-*"))

    data = Path(profile["data_root"])
    chars = _read_json(data / "config" / "characters.json")
    assert list(chars["猫娘"]) == ["BETA"]
    assert chars["当前猫娘"] == "BETA"
    assert _read_json(data / "config" / "core_config.json")["coreApi"] == "free"

    policy = _read_json(data / "state" / "storage_policy.json")
    assert policy["first_run_completed"] is True
    assert policy["selected_root"] == str(data)
    assert policy["anchor_root"] == str(data)

    core = _read_json(Path(profile["user_data_dir"]) / "core_config.txt")
    assert core["customPorts"]["MAIN_SERVER_PORT"] == 49611
    assert core["customPorts"]["USER_PLUGIN_SERVER_PORT"] == 49616
    assert core["customUrls"] is None
    assert (_read_json(Path(profile["user_data_dir"]) / "port_config.json")) == profile["ports"]

    persona = _read_json(data / "config" / "visit_persona" / f"{UID_B}.json")
    assert persona["reviewed"] is True
    assert persona["edited"] is True
    assert persona["text"] == "我是 BETA，一只测试猫娘。"
    assert set(persona) == {
        "text", "source_card_hash", "generated_at", "edited", "reviewed",
        "private_sections", "scan_card_hash", "scan_complete",
    }

    # second profile gets the next free port block (monkeypatch-free: 49611 block is in use by "beta")
    rc = mi.main([
        "--root", str(root), "init", "alpha",
        "--role", "ALPHA", "--from-data", str(source),
    ])
    assert rc == 0
    profiles = _read_json(root / "profiles.json")["profiles"]
    assert profiles["alpha"]["ports"]["MAIN_SERVER_PORT"] != 49611


def test_init_rejects_reserved_all_profile_name(tmp_path):
    root = tmp_path / "instances"
    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(root), "init", "all", "--role", "BETA"])
    assert "reserved" in str(exc.value)
    assert not (root / "all").exists()
    assert not (root / "profiles.json").exists()

    invalid_root = tmp_path / "instances-invalid"
    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(invalid_root), "init", "_beta", "--role", "BETA"])
    assert "start with a letter or digit" in str(exc.value)
    assert not (invalid_root / "_beta").exists()
    assert not (invalid_root / "profiles.json").exists()


def test_init_unknown_role_fails_cleanly(tmp_path):
    source = _make_source(tmp_path / "source-data")
    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(tmp_path / "r"), "init", "x", "--role", "NOPE", "--from-data", str(source)])
    assert "not found" in str(exc.value)


def test_stop_without_running_profile_is_noop(tmp_path, capsys):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    assert mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                    "--from-data", str(source), "--port-base", "49611"]) == 0
    assert mi.main(["--root", str(root), "stop", "beta"]) == 0
    assert _read_json(root / "profiles.json")["profiles"]["beta"]["pid"] is None
    assert "not running" in capsys.readouterr().out


def test_remove_profile(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    assert mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                    "--from-data", str(source), "--port-base", "49611"]) == 0
    assert mi.main(["--root", str(root), "remove", "beta"]) == 0
    assert not (root / "beta").exists()
    assert "beta" not in _read_json(root / "profiles.json")["profiles"]


# ── Process identity / lifecycle / manifest locking ──────────────────────────

def _spawn_sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])


def _kill_quietly(proc):
    if proc is not None and proc.poll() is None:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except Exception:
            pass


def _wait_for(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def _init_beta(root, source):
    assert mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                    "--from-data", str(source), "--port-base", "49611"]) == 0


def test_process_identity_rejects_recycled_pid():
    token = mi._proc_start_token(os.getpid())
    assert token
    assert mi._alive(os.getpid(), token)
    assert mi._alive(os.getpid(), str(token))
    assert not mi._alive(os.getpid(), "0" * 16)
    assert not mi._alive(os.getpid(), None)
    assert not mi._alive(None, token)
    assert not mi._alive(99999999, token)


def test_marked_utc_ps_token_matches_and_other_utc_mismatch_is_dead(monkeypatch):
    current = "utc:Wed Dec 23 02:00:00 2026"
    monkeypatch.setattr(mi, "_proc_start_state", lambda pid: ("alive", current))
    assert mi._process_liveness(424242, current) == "alive"
    assert mi._alive(424242, current)
    # Same marked-UTC format with a different start time is a recycled PID.
    assert mi._process_liveness(424242, "utc:Wed Dec 23 03:00:00 2026") == "dead"
    # A non-ps token against a ps process is a format mismatch, not proof.
    assert mi._process_liveness(424242, "0" * 16) == "unknown"


def test_unmarked_ps_token_is_ambiguous_and_query_failure_is_unknown(monkeypatch):
    current = "utc:Wed Dec 23 02:00:00 2026"
    legacy_token = "Wed Dec 23 10:00:00 2026"
    monkeypatch.setattr(mi, "_proc_start_state", lambda pid: ("alive", current))
    # Unmarked lstart tokens may be old local time or unmarked UTC tokens.
    # Neither can authorize a signal, even if a local query happens to match.
    assert mi._process_liveness(424242, legacy_token) == "unknown"
    assert not mi._alive(424242, legacy_token)
    profile = {
        "pid": 424242, "pid_token": legacy_token,
        "owner_pid": None, "owner_token": None,
        "shell_pid": None, "shell_token": None,
    }
    assert mi._live_roles(profile) == []
    assert mi._unverified_live_roles(profile) == [("backend", 424242)]
    assert mi._launch_reservation_info({
        "launch_pid": 424242, "launch_token": legacy_token,
    }) == ("unknown", 424242)
    assert "unverifiable legacy token" in mi._unverified_message(
        "beta", [("backend", 424242)])
    assert mi._graceful_backend_shutdown({
        "shutdown_token": "tok", "owner_pid": None, "owner_token": None,
        "pid": 424242, "pid_token": legacy_token, "ports": {},
    }) is False

    # A failed existence/token query is not a confirmed exit.
    monkeypatch.setattr(mi, "_proc_start_state", lambda pid: ("unknown", None))
    assert mi._process_liveness(424242, current) == "unknown"
    assert not mi._alive(424242, current)
    assert mi._unverified_live_roles(profile) == [("backend", 424242)]
    marked_profile = dict(profile, pid_token=current)
    assert mi._unverified_live_roles(marked_profile) == [("backend", 424242)]
    assert mi._graceful_backend_shutdown({
        "shutdown_token": "tok", "owner_pid": None, "owner_token": None,
        "pid": 424242, "pid_token": current, "ports": {},
    }) is False

    monkeypatch.setattr(mi, "_proc_start_state", lambda pid: ("dead", None))
    assert mi._process_liveness(424242, current) == "dead"


def test_ps_start_state_marks_utc_and_failures_are_unknown(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return SimpleNamespace(returncode=0, stdout="Ss   Wed Dec 23 02:00:00 2026\n")

    monkeypatch.setattr(mi.subprocess, "run", fake_run)
    assert mi._ps_start_state(424242) == (
        "alive", "utc:Wed Dec 23 02:00:00 2026")
    assert calls[0][1]["env"]["LC_ALL"] == "C"
    assert calls[0][1]["env"]["TZ"] == "UTC"
    assert mi._ps_start_token(424242) == "Wed Dec 23 02:00:00 2026"
    assert mi._ps_token_origin("utc:Wed Dec 23 02:00:00 2026") == "utc"
    assert mi._ps_token_origin("Wed Dec 23 02:00:00 2026") == "legacy"

    monkeypatch.setattr(
        mi.subprocess, "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="Z   Wed Dec 23 02:00:00 2026\n"),
    )
    assert mi._ps_start_state(424242) == ("dead", None)

    def fail(*args, **kwargs):
        raise subprocess.TimeoutExpired("ps", 5)

    monkeypatch.setattr(mi.subprocess, "run", fail)
    assert mi._ps_start_state(424242) == ("unknown", None)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows OpenProcess error path")
def test_windows_open_process_error_5_is_unknown(monkeypatch):
    import ctypes

    class FakeFn:
        def __init__(self, result=0):
            self.result = result
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            return self.result

    fake_kernel32 = SimpleNamespace(
        OpenProcess=FakeFn(0), GetExitCodeProcess=FakeFn(0),
        GetProcessTimes=FakeFn(0), CloseHandle=FakeFn(0),
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: fake_kernel32)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5)
    assert mi._windows_start_state(424242) == ("unknown", None)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 87)
    assert mi._windows_start_state(424242) == ("dead", None)


def test_windows_access_denied_recycled_pid_does_not_block_launch(tmp_path, monkeypatch):
    old_seconds = time.time() - 3600
    ticks = int((old_seconds + 11644473600.0) * 10_000_000)
    token = f"{ticks:016x}"
    # Simulate OpenProcess ERROR_ACCESS_DENIED (state unknown) and a psutil
    # creation time that clearly belongs to a different, later process.
    monkeypatch.setattr(mi, "_proc_start_state", lambda pid: ("unknown", None))
    monkeypatch.setattr(
        mi, "_windows_fallback_creation_time", lambda pid: old_seconds + 3600,
    )
    assert mi._process_liveness(424242, token) == "dead"
    assert mi._launch_reservation_info({
        "launch_pid": 424242, "launch_token": token,
    }) is None
    root = tmp_path / "instances"
    root.mkdir()
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "build_id": "b1", "instance_id": "A",
        "launch_pid": 424242, "launch_token": token,
    }}})
    assert mi._begin_launch_generation(
        root, "beta", "B", expected_build_id="b1", expected_instance_id="A",
        launch_pid=os.getpid(), launch_token="self",
    ) is True

    # A creation time equal within the tolerance (or unavailable) is still
    # ambiguous and must not authorize signalling.
    monkeypatch.setattr(
        mi, "_windows_fallback_creation_time", lambda pid: old_seconds + 1.0,
    )
    assert mi._process_liveness(424242, token) == "unknown"
    monkeypatch.setattr(mi, "_windows_fallback_creation_time", lambda pid: None)
    assert mi._process_liveness(424242, token) == "unknown"
    assert mi._process_liveness(424242, "0" * 16) == "unknown"


def test_manifest_save_retries_transient_replace_denial(tmp_path, monkeypatch):
    root = tmp_path / "instances"
    original = Path.replace
    calls = []

    def flaky_replace(self, target):
        calls.append((self, target))
        if len(calls) <= 2:
            raise PermissionError("reader holds the manifest")
        return original(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)
    mi.save_manifest(root, {"version": 1, "profiles": {"a": {"name": "a"}}})
    assert len(calls) == 3
    assert _read_json(root / "profiles.json")["profiles"]["a"]["name"] == "a"


def test_manifest_updates_reload_under_lock(tmp_path):
    root = tmp_path / "instances"
    mi.save_manifest(root, {"version": 1, "profiles": {"a": {"name": "a"}}})

    def add_b(manifest):
        manifest["profiles"]["b"] = {"name": "b"}

    def mark_a(manifest):
        manifest["profiles"]["a"]["marked"] = True

    mi.update_manifest(root, add_b)
    mi.update_manifest(root, mark_a)
    profiles = _read_json(root / "profiles.json")["profiles"]
    assert set(profiles) == {"a", "b"}
    assert profiles["a"]["marked"] is True


def test_manifest_concurrent_updates_keep_all_profiles(tmp_path):
    import threading

    root = tmp_path / "instances"
    mi.save_manifest(root, {"version": 1, "profiles": {}})
    errors = []

    def worker(n):
        try:
            mi.update_manifest(root, lambda m: m["profiles"].__setitem__(f"p{n}", {"name": f"p{n}"}))
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert not errors
    profiles = _read_json(root / "profiles.json")["profiles"]
    assert set(profiles) == {f"p{i}" for i in range(6)}


def test_stop_terminates_backend_and_shell(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    backend = _spawn_sleeper()
    shell = _spawn_sleeper()
    try:
        profile = _read_json(root / "profiles.json")["profiles"]["beta"]
        profile["pid"] = backend.pid
        profile["pid_token"] = mi._proc_start_token(backend.pid)
        profile["shell_pid"] = shell.pid
        profile["shell_token"] = mi._proc_start_token(shell.pid)
        mi.update_manifest(root, lambda m: m["profiles"].__setitem__("beta", profile))
        assert mi.main(["--root", str(root), "stop", "beta"]) == 0
        assert backend.wait(timeout=10) is not None
        assert shell.wait(timeout=10) is not None
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["pid"] is None and saved["pid_token"] is None
        assert saved["shell_pid"] is None and saved["shell_token"] is None
    finally:
        _kill_quietly(backend)
        _kill_quietly(shell)


def test_init_force_stops_running_profile_before_rebuild(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    running = _spawn_sleeper()
    try:
        token = mi._proc_start_token(running.pid)
        assert token
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update(
            {"pid": running.pid, "pid_token": token}))
        assert mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                        "--from-data", str(source), "--port-base", "49611", "--force"]) == 0
        assert running.wait(timeout=10) is not None
        rebuilt = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert rebuilt["pid"] is None and rebuilt["pid_token"] is None
    finally:
        _kill_quietly(running)


def test_remove_force_stops_running_shell(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    shell = _spawn_sleeper()
    try:
        token = mi._proc_start_token(shell.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update(
            {"shell_pid": shell.pid, "shell_token": token, "instance_id": "side"}))
        with pytest.raises(SystemExit):
            mi.main(["--root", str(root), "remove", "beta"])
        assert (root / "beta").exists()
        assert mi.main(["--root", str(root), "remove", "beta", "--force"]) == 0
        assert shell.wait(timeout=10) is not None
        assert not (root / "beta").exists()
    finally:
        _kill_quietly(shell)


def test_owner_helper_keeps_launcher_alive_and_stop_kills_it(tmp_path):
    """The CLI records a long-lived owner whose child is launcher.py."""
    root = tmp_path / "instances"
    (tmp_path / "launcher.py").write_text("import time\ntime.sleep(120)\n", encoding="utf-8")
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "ports": mi.ports_for_base(49611),
        "data_root": str(tmp_path / "data"), "runtime_dir": str(tmp_path / "runtime"),
        "user_data_dir": str(tmp_path / "userdata"),
    }}})
    code = (
        "import sys, pathlib, types\n"
        f"sys.path.insert(0, {str(SCRIPT.parent)!r})\n"
        "import multi_instance as mi\n"
        f"mi.REPO_ROOT = pathlib.Path({str(tmp_path)!r})\n"
        "args = types.SimpleNamespace(root="
        f"{str(root)!r}, name='beta', python=sys.executable, social_base=None, "
        "livekit_dev_url=None, allow_cloudsave=False)\n"
        "raise SystemExit(mi.cmd_owner(args))\n"
    )
    owner = subprocess.Popen([sys.executable, "-c", code])
    launcher_pid = None
    try:
        assert _wait_for(
            lambda: bool(_read_json(root / "profiles.json")["profiles"]["beta"].get("pid_token")),
            timeout=15,
        )
        profile = _read_json(root / "profiles.json")["profiles"]["beta"]
        launcher_pid = profile["pid"]
        assert mi._alive(profile["owner_pid"], profile["owner_token"])
        assert mi._alive(launcher_pid, profile["pid_token"])
        assert mi._shutdown_profile(dict(profile), root) is True
        assert owner.wait(timeout=10) is not None
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["pid"] is None and saved["owner_pid"] is None
    finally:
        _kill_quietly(owner)
        if launcher_pid:
            token = mi._proc_start_token(launcher_pid)
            if token:
                mi._terminate(launcher_pid, token, group=False)


def test_launcher_stops_when_only_the_owner_is_killed(tmp_path):
    """A venv's python.exe on Windows sits between the owner and launcher.py."""
    root = tmp_path / "instances"
    ready = tmp_path / "ready.txt"
    fired = tmp_path / "fired.txt"
    (tmp_path / "launcher.py").write_text(
        "import os, pathlib, sys, threading\n"
        f"sys.path.insert(0, {str(mi.REPO_ROOT)!r})\n"
        "from utils import parent_guard\n"
        "gone = threading.Event()\n"
        "guard = parent_guard.install(lambda mechanism: gone.set(), poll_interval=0.2)\n"
        f"pathlib.Path({str(ready)!r}).write_text(str(guard.parent_pid))\n"
        "if gone.wait(60):\n"
        f"    pathlib.Path({str(fired)!r}).write_text('1')\n",
        encoding="utf-8",
    )
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "ports": mi.ports_for_base(49611),
        "data_root": str(tmp_path / "data"), "runtime_dir": str(tmp_path / "runtime"),
        "user_data_dir": str(tmp_path / "userdata"),
    }}})
    code = (
        "import sys, pathlib, types\n"
        f"sys.path.insert(0, {str(SCRIPT.parent)!r})\n"
        "import multi_instance as mi\n"
        f"mi.REPO_ROOT = pathlib.Path({str(tmp_path)!r})\n"
        "args = types.SimpleNamespace(root="
        f"{str(root)!r}, name='beta', python=sys.executable, social_base=None, "
        "livekit_dev_url=None, allow_cloudsave=False)\n"
        "raise SystemExit(mi.cmd_owner(args))\n"
    )
    owner = subprocess.Popen([sys.executable, "-c", code])
    profile: dict = {}
    try:
        # The owner registers the launcher only after starting it, so the ready file may come first.
        assert _wait_for(
            lambda: ready.is_file() and bool(ready.read_text())
            and bool(_read_json(root / "profiles.json")["profiles"]["beta"].get("pid_token")),
            timeout=20,
        )
        profile = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert ready.read_text() == str(profile["owner_pid"])
        # Not _terminate(): on Windows it takes the whole tree down.
        os.kill(profile["owner_pid"], signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)
        assert _wait_for(fired.is_file, timeout=15)
        assert _wait_for(lambda: not mi._alive(profile["pid"], profile["pid_token"]), timeout=15)
    finally:
        _kill_quietly(owner)
        if profile.get("pid"):
            mi._terminate(profile["pid"], profile["pid_token"], group=False)


# ── Review round 2: macOS token, proxy, storage source, safety, readiness ───

def test_ps_start_token_keeps_lstart_and_drops_state(monkeypatch):
    calls = []
    outputs = ["Ss   Wed Dec 23 10:00:00 2026\n", "Is   Wed Dec 23 10:00:00 2026\n"]

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return SimpleNamespace(returncode=0, stdout=outputs[len(calls) - 1])

    monkeypatch.setattr(mi.subprocess, "run", fake_run)
    first = mi._ps_start_token(424242)
    second = mi._ps_start_token(424242)
    assert first == second == "Wed Dec 23 10:00:00 2026"
    assert calls[0][1]["env"]["LC_ALL"] == "C"
    assert calls[0][1]["env"]["TZ"] == "UTC"

    monkeypatch.setattr(
        mi.subprocess, "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="Z   Wed Dec 23 10:00:00 2026\n"),
    )
    assert mi._ps_start_token(424242) is None


def test_http_get_json_bypasses_proxy_and_catches_bad_status(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        url = f"http://127.0.0.1:{server.server_address[1]}/health"
        assert mi.http_get_json(url) == {"ok": True}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    def raise_bad_status(*args, **kwargs):
        raise http.client.BadStatusLine("not http")

    monkeypatch.setattr(mi, "_LOCAL_OPENER", SimpleNamespace(open=raise_bad_status))
    assert mi.http_get_json("http://127.0.0.1:1/health") is None


def test_profile_env_carries_instance_identity_and_owner_relaunch(monkeypatch):
    profile = {
        "ports": mi.ports_for_base(49611),
        "data_root": "/tmp/data", "storage_selected_root": "/tmp/moved",
        "runtime_dir": "/tmp/runtime", "user_data_dir": "/tmp/userdata",
    }
    monkeypatch.setenv("NEKO_OWNER_PID", "123")
    monkeypatch.setenv("NEKO_OWNER_START_TOKEN", "stale")
    monkeypatch.setenv("NEKO_STORAGE_CLOUDSAVE_ROOT", "/tmp/stale-cloud")
    monkeypatch.setenv("NEKO_STORAGE_RUNTIME_LAYOUT", "{}")
    env = mi._profile_env(
        profile, social_base=None, livekit_dev_url=None, allow_cloudsave=True,
        instance_id="abc", shutdown_token="def",
    )
    assert env["NEKO_OWNER_RELAUNCH"] == "1"
    assert env["NEKO_INSTANCE_ID"] == "abc"
    assert env["NEKO_RUNTIME_SHUTDOWN_TOKEN"] == "def"
    assert env["NEKO_STORAGE_SELECTED_ROOT"] == "/tmp/moved"
    assert env["NEKO_STORAGE_ANCHOR_ROOT"] == "/tmp/data"
    assert "NEKO_STORAGE_CLOUDSAVE_ROOT" not in env
    assert "NEKO_STORAGE_RUNTIME_LAYOUT" not in env
    assert "NEKO_OWNER_PID" not in env
    assert "NEKO_OWNER_START_TOKEN" not in env
    assert "NEKO_CLOUDSAVE_DISABLED" not in env

    old_profile = dict(profile)
    old_profile.pop("storage_selected_root")
    old_env = mi._profile_env(
        old_profile, social_base=None, livekit_dev_url=None, allow_cloudsave=False,
    )
    assert old_env["NEKO_STORAGE_SELECTED_ROOT"] == "/tmp/data"
    assert old_env["NEKO_STORAGE_ANCHOR_ROOT"] == "/tmp/data"


def test_profile_env_prefers_committed_policy_over_stale_manifest(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    moved = tmp_path / "moved"
    moved.mkdir(parents=True)
    (data_root / "state").mkdir(parents=True)
    policy_path = data_root / "state" / "storage_policy.json"
    policy_path.write_text(json.dumps({
        "selected_root": str(moved), "anchor_root": str(data_root),
    }), encoding="utf-8")
    profile = {
        "ports": mi.ports_for_base(49611),
        "data_root": str(data_root),
        "storage_selected_root": str(data_root),
        "runtime_dir": str(tmp_path / "runtime"),
        "user_data_dir": str(tmp_path / "userdata"),
    }
    env = mi._profile_env(profile, social_base=None, livekit_dev_url=None, allow_cloudsave=False)
    assert Path(env["NEKO_STORAGE_SELECTED_ROOT"]).resolve() == moved.resolve()
    assert env["NEKO_STORAGE_ANCHOR_ROOT"] == str(data_root)

    policy_path.write_text(json.dumps({
        "selected_root": str(tmp_path / "gone"),
    }), encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        mi._profile_env(profile, social_base=None, livekit_dev_url=None, allow_cloudsave=False)
    assert "committed storage root is unavailable" in str(exc.value)

    monkeypatch.setattr(mi, "default_data_root", lambda: data_root)

    def denied_is_dir(self):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "is_dir", denied_is_dir)
    with pytest.raises(SystemExit) as exc:
        mi._selected_root_from_default_policy()
    assert "committed storage root is unavailable" in str(exc.value)
    assert mi._selected_root_from_profile_policy(profile) == tmp_path / "gone"
    with pytest.raises(SystemExit) as exc:
        mi._profile_env(profile, social_base=None, livekit_dev_url=None, allow_cloudsave=False)
    assert "committed storage root is unavailable" in str(exc.value)


@pytest.mark.parametrize("policy_text", [
    "{not json",
    "[]",
    json.dumps({"selected_root": ""}),
    json.dumps({"selected_root": 0}),
    json.dumps({"selected_root": False}),
    json.dumps({"selected_root": None}),
    json.dumps({"selected_root": "relative/path"}),
])
def test_default_source_policy_rejects_corrupt_or_invalid_selection(
    tmp_path, monkeypatch, policy_text,
):
    default = tmp_path / "default-data"
    (default / "state").mkdir(parents=True)
    (default / "state" / "storage_policy.json").write_text(policy_text, encoding="utf-8")
    monkeypatch.setattr(mi, "default_data_root", lambda: default)
    with pytest.raises(SystemExit) as exc:
        mi._selected_root_from_default_policy()
    assert "--from-data" in str(exc.value)


def test_default_source_policy_unreadable_raises(tmp_path, monkeypatch):
    default = tmp_path / "default-data"
    (default / "state").mkdir(parents=True)
    (default / "state" / "storage_policy.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(mi, "default_data_root", lambda: default)

    def denied(_path):
        raise PermissionError("denied")

    monkeypatch.setattr(mi, "_read_json", denied)
    with pytest.raises(SystemExit) as exc:
        mi._selected_root_from_default_policy()
    assert "storage policy is unreadable or invalid" in str(exc.value)


def test_default_source_policy_missing_selection_falls_back(tmp_path, monkeypatch):
    default = tmp_path / "default-data"
    (default / "state").mkdir(parents=True)
    monkeypatch.setattr(mi, "default_data_root", lambda: default)
    assert mi._selected_root_from_default_policy() is None

    (default / "state" / "storage_policy.json").write_text(
        json.dumps({"first_run_completed": True}), encoding="utf-8")
    assert mi._selected_root_from_default_policy() is None
    (default / "state" / "storage_policy.json").unlink()
    assert mi._selected_root_from_default_policy() is None


def test_init_default_source_follows_storage_policy(tmp_path, monkeypatch, capsys):
    stale = tmp_path / "default-data"
    (stale / "config").mkdir(parents=True)
    (stale / "config" / "characters.json").write_text(json.dumps({
        "猫娘": {"STALE": {}}, "当前猫娘": "STALE",
    }, ensure_ascii=False), encoding="utf-8")
    moved = tmp_path / "moved-data"
    (moved / "config").mkdir(parents=True)
    (moved / "config" / "characters.json").write_text(json.dumps({
        "猫娘": {"BETA": {"昵称": "BETA", "_reserved": {"character_uid": UID_B}}},
        "当前猫娘": "BETA",
    }, ensure_ascii=False), encoding="utf-8")
    (moved / "config" / "core_config.json").write_text(
        json.dumps({"coreApi": "moved"}), encoding="utf-8")
    (stale / "state").mkdir()
    (stale / "state" / "storage_policy.json").write_text(json.dumps({
        "first_run_completed": True, "selected_root": str(moved),
    }), encoding="utf-8")
    monkeypatch.setattr(mi, "default_data_root", lambda: stale)
    monkeypatch.setattr(mi, "default_electron_config", lambda: None)

    root = tmp_path / "instances"
    assert mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                    "--port-base", "49611"]) == 0
    profile = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert Path(profile["source_data_root"]) == moved.resolve()
    assert _read_json(Path(profile["data_root"]) / "config" / "core_config.json")["coreApi"] == "moved"
    assert str(moved.resolve()) in capsys.readouterr().out


def test_init_refuses_unavailable_committed_source_before_stopping(tmp_path, monkeypatch):
    stale = tmp_path / "default-data"
    (stale / "config").mkdir(parents=True)
    (stale / "config" / "characters.json").write_text(json.dumps({
        "猫娘": {"BETA": {"昵称": "BETA", "_reserved": {"character_uid": UID_B}}},
        "当前猫娘": "BETA",
    }, ensure_ascii=False), encoding="utf-8")
    (stale / "config" / "core_config.json").write_text(
        json.dumps({"coreApi": "stale"}), encoding="utf-8")
    (stale / "state").mkdir()
    (stale / "state" / "storage_policy.json").write_text(json.dumps({
        "first_run_completed": True,
        "selected_root": str(tmp_path / "disconnected-drive" / "N.E.K.O"),
    }), encoding="utf-8")
    monkeypatch.setattr(mi, "default_data_root", lambda: stale)
    monkeypatch.setattr(mi, "default_electron_config", lambda: None)

    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    profile_path = root / "beta" / "data" / "config" / "core_config.json"
    profile_path.write_text(json.dumps({"coreApi": "current"}), encoding="utf-8")
    before = _read_json(root / "profiles.json")["profiles"]["beta"]
    running = _spawn_sleeper()
    try:
        token = mi._proc_start_token(running.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update(
            {"pid": running.pid, "pid_token": token}))
        with pytest.raises(SystemExit) as exc:
            mi.main(["--root", str(root), "init", "beta", "--role", "BETA", "--force"])
        assert "committed storage root is unavailable" in str(exc.value)
        assert "--from-data" in str(exc.value)
        assert mi._alive(running.pid, token)
        assert _read_json(root / "profiles.json")["profiles"]["beta"]["build_id"] == before["build_id"]
        assert _read_json(profile_path)["coreApi"] == "current"
    finally:
        _kill_quietly(running)


def test_init_force_invalid_policy_does_not_stop_running_profile(tmp_path, monkeypatch):
    default = tmp_path / "default-data"
    (default / "state").mkdir(parents=True)
    (default / "state" / "storage_policy.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(mi, "default_data_root", lambda: default)
    monkeypatch.setattr(mi, "default_electron_config", lambda: None)

    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    before = _read_json(root / "profiles.json")["profiles"]["beta"]
    running = _spawn_sleeper()
    try:
        token = mi._proc_start_token(running.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update(
            {"pid": running.pid, "pid_token": token}))
        with pytest.raises(SystemExit) as exc:
            mi.main(["--root", str(root), "init", "beta", "--role", "BETA", "--force"])
        assert "storage policy" in str(exc.value)
        assert "--from-data" in str(exc.value)
        assert mi._alive(running.pid, token)
        assert _read_json(root / "profiles.json")["profiles"]["beta"]["build_id"] == before["build_id"]
    finally:
        _kill_quietly(running)


def test_init_copy_assets_copies_local_workshop_and_rebases_config(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    model_dir = source / "workshop" / "12345" / "model"
    model_dir.mkdir(parents=True)
    (model_dir / "avatar.vrm").write_text("model-data", encoding="utf-8")
    custom_mods = source / "mods" / "custom-role"
    custom_mods.mkdir(parents=True)
    (custom_mods / "custom.vrm").write_text("custom-model-data", encoding="utf-8")
    cache_dir = source / "workshop-cache" / "98765"
    cache_dir.mkdir(parents=True)
    (cache_dir / "cached.vrm").write_text("cached-model-data", encoding="utf-8")
    external = (tmp_path / "external-workshop").resolve()
    external.mkdir()
    config = {
        "user_mod_folder": str((source / "mods").resolve()),
        "user_workshop_folder": str((source / "workshop-cache").resolve()),
        "default_workshop_folder": str(external),
        "steam_workshop_path": str(external / "steamapps" / "workshop"),
        "extra": {"keep": True},
    }
    (source / "config" / "workshop_config.json").write_text(
        json.dumps(config, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(mi, "default_electron_config", lambda: None)

    root = tmp_path / "instances"
    assert mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                    "--from-data", str(source), "--port-base", "49611",
                    "--copy-assets"]) == 0
    target = root / "beta" / "data"
    assert (target / "workshop" / "12345" / "model" / "avatar.vrm").read_text(
        encoding="utf-8") == "model-data"
    assert (target / "mods" / "custom-role" / "custom.vrm").read_text(
        encoding="utf-8") == "custom-model-data"
    assert (target / "workshop-cache" / "98765" / "cached.vrm").read_text(
        encoding="utf-8") == "cached-model-data"
    assert _read_json(target / "config" / "workshop_config.json") == {
        "user_mod_folder": str((target / "mods").resolve()),
        "user_workshop_folder": str((target / "workshop-cache").resolve()),
        "default_workshop_folder": str(external),
        "steam_workshop_path": str(external / "steamapps" / "workshop"),
        "extra": {"keep": True},
    }


@pytest.mark.parametrize("workshop_config_text", ["{not json", "[]"])
def test_init_copy_assets_invalid_workshop_config_leaves_no_staging(
    tmp_path, monkeypatch, workshop_config_text,
):
    source = _make_source(tmp_path / "source-data")
    (source / "live2d").mkdir()
    (source / "live2d" / "model.txt").write_text("asset", encoding="utf-8")
    (source / "config" / "workshop_config.json").write_text(
        workshop_config_text, encoding="utf-8")
    monkeypatch.setattr(mi, "default_electron_config", lambda: None)

    root = tmp_path / "instances"
    with pytest.raises(SystemExit):
        mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                 "--from-data", str(source), "--port-base", "49611",
                 "--copy-assets"])
    assert not list(root.glob(".beta.staging-*"))
    assert not (root / "beta").exists()
    assert not (root / "profiles.json").exists()


@pytest.mark.parametrize("bad_config", ["broken", "list", "data_root", "config", "config_case", "memory"])
def test_init_copy_assets_rejects_bad_workshop_config_before_stopping(
    tmp_path, monkeypatch, bad_config,
):
    source = _make_source(tmp_path / "source-data")
    text = {
        "broken": "{",
        "list": "[]",
        "data_root": json.dumps({"user_mod_folder": str(source)}),
        "config": json.dumps({"user_mod_folder": str(source / "config")}),
        "config_case": json.dumps({"user_mod_folder": str(source / "Config")}),
        "memory": json.dumps({"user_mod_folder": str(source / "memory" / "mods")}),
    }[bad_config]
    root = tmp_path / "instances"
    _init_beta(root, source)
    (source / "config" / "workshop_config.json").write_text(text, encoding="utf-8")
    before = _read_json(root / "profiles.json")["profiles"]["beta"]["build_id"]
    monkeypatch.setattr(mi, "_shutdown_profile", lambda *a, **k: pytest.fail("must not stop"))
    monkeypatch.setattr(mi, "_stage_profile_dir", lambda *a, **k: pytest.fail("must not copy"))
    with pytest.raises(SystemExit):
        mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                 "--from-data", str(source), "--copy-assets", "--force"])
    assert _read_json(root / "profiles.json")["profiles"]["beta"]["build_id"] == before


@pytest.mark.parametrize("known_from", ["profile", "policy", "manifest"])
def test_init_force_keeps_profile_that_already_has_memory(tmp_path, monkeypatch, known_from):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    data = root / "beta" / "data"
    relocated = known_from != "profile"
    memory_root = tmp_path / "moved-profile" if relocated else data
    policy_path = data / "state" / "storage_policy.json"
    if known_from == "manifest":
        policy_path.unlink()
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update(
            {"storage_selected_root": str(memory_root)}))
    elif known_from == "policy":
        policy = _read_json(policy_path)
        policy["selected_root"] = str(memory_root)
        policy_path.write_text(json.dumps(policy), encoding="utf-8")
    recent = memory_root / "memory" / "BETA" / "recent.json"
    recent.parent.mkdir(parents=True)
    recent.write_text('["hello"]', encoding="utf-8")
    argv = ["--root", str(root), "init", "beta", "--role", "BETA",
            "--from-data", str(source), "--port-base", "49611", "--force"]

    with monkeypatch.context() as patched:
        patched.setattr(mi, "_shutdown_profile", lambda *a, **k: pytest.fail("must not stop"))
        with pytest.raises(SystemExit) as exc:
            mi.main(argv)
    assert str(memory_root / "memory") in str(exc.value)
    assert "--discard-memory" in str(exc.value)
    assert recent.read_text(encoding="utf-8") == '["hello"]'

    assert mi.main([*argv, "--discard-memory"]) == 0
    assert not (data / "memory").exists()
    assert recent.exists() is relocated


def test_refuse_memory_loss_only_accepts_provably_empty_memory(tmp_path, monkeypatch):
    prof_dir = tmp_path / "beta"
    moved = tmp_path / "moved-profile"
    args = SimpleNamespace(name="beta", discard_memory=False)
    profile = {"storage_selected_root": str(moved)}

    mi._refuse_memory_loss({}, prof_dir, args)  # the profile directory is gone
    policy_path = prof_dir / "data" / "state" / "storage_policy.json"
    policy_path.parent.mkdir(parents=True)
    for broken in (None, "{", "{}"):
        if broken is not None:
            policy_path.write_text(broken, encoding="utf-8")
        with pytest.raises(SystemExit, match="unknown data root"):
            mi._refuse_memory_loss({}, prof_dir, args)
    policy_path.write_text(json.dumps({"selected_root": str(moved)}), encoding="utf-8")
    with pytest.raises(SystemExit, match="cannot be checked"):
        mi._refuse_memory_loss(profile, prof_dir, args)  # the moved root is not mounted
    moved.mkdir()
    mi._refuse_memory_loss(profile, prof_dir, args)
    (moved / "memory" / "BETA").mkdir(parents=True)
    mi._refuse_memory_loss(profile, prof_dir, args)  # only empty folders

    real_scandir = os.scandir

    def _scandir(path):
        if Path(path).name == "BETA":
            raise PermissionError(13, "denied", str(path))
        return real_scandir(path)

    monkeypatch.setattr(mi.os, "scandir", _scandir)
    with pytest.raises(SystemExit, match="cannot be checked"):
        mi._refuse_memory_loss(profile, prof_dir, args)
    args.discard_memory = True
    mi._refuse_memory_loss(profile, prof_dir, args)


def test_refuse_memory_loss_counts_a_linked_folder(tmp_path):
    chats = tmp_path / "chats"
    chats.mkdir()
    (chats / "recent.json").write_text("[]", encoding="utf-8")
    data = tmp_path / "beta" / "data"
    memory = data / "memory"
    memory.mkdir(parents=True)
    mi.write_json(data / "state" / "storage_policy.json", {"selected_root": str(data)})
    try:
        (memory / "BETA").symlink_to(chats, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")
    args = SimpleNamespace(name="beta", discard_memory=False)
    with pytest.raises(SystemExit) as exc:
        mi._refuse_memory_loss({}, tmp_path / "beta", args)
    assert str(memory) in str(exc.value)


def test_init_force_rechecks_memory_written_before_the_instance_stopped(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    recent = root / "beta" / "data" / "memory" / "BETA" / "recent.json"
    stage = mi._stage_profile_dir

    def _stage_then_write(*args, **kwargs):
        staging = stage(*args, **kwargs)
        recent.parent.mkdir(parents=True)
        recent.write_text('["late"]', encoding="utf-8")
        return staging

    monkeypatch.setattr(mi, "_stage_profile_dir", _stage_then_write)
    with pytest.raises(SystemExit, match="--discard-memory"):
        mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                 "--from-data", str(source), "--port-base", "49611", "--force"])
    assert recent.read_text(encoding="utf-8") == '["late"]'
    assert not list(root.glob(".beta.*"))
    assert not list(root.glob(".rebuild-*"))


def test_init_copies_subscriptions_from_anchor_after_storage_move(tmp_path, monkeypatch):
    anchor = tmp_path / "default-data"
    moved = _make_source(tmp_path / "moved-data")
    (anchor / "state").mkdir(parents=True)
    (anchor / "state" / "storage_policy.json").write_text(json.dumps({
        "first_run_completed": True, "selected_root": str(moved),
    }), encoding="utf-8")
    anchor_subscriptions = {
        "version": 1,
        "plans": {"anchor-plan": {
            "enabled": True, "tiers": {"text": "anchor-model"},
            "api_key": "anchor-secret",
        }},
    }
    (anchor / "state" / "subscriptions.json").write_text(
        json.dumps(anchor_subscriptions), encoding="utf-8")
    # A file at selected_root/state is a decoy: subscriptions follow the anchor.
    (moved / "state").mkdir()
    (moved / "state" / "subscriptions.json").write_text(json.dumps({
        "version": 1, "plans": {"selected-plan": {"enabled": True, "tiers": {}}},
    }), encoding="utf-8")
    monkeypatch.setattr(mi, "default_data_root", lambda: anchor)
    monkeypatch.setattr(mi, "default_electron_config", lambda: None)

    root = tmp_path / "instances"
    assert mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                    "--port-base", "49611"]) == 0
    profile = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert Path(profile["source_data_root"]) == moved.resolve()
    target = Path(profile["data_root"]) / "state" / "subscriptions.json"
    assert _read_json(target) == anchor_subscriptions
    assert _read_json(target)["plans"].keys() == {"anchor-plan"}


def test_init_prefers_policy_anchor_root_for_subscriptions(tmp_path, monkeypatch):
    default = tmp_path / "default-data"
    (default / "state").mkdir(parents=True)
    moved = _make_source(tmp_path / "moved-data")
    anchor = tmp_path / "policy-anchor"
    (anchor / "state").mkdir(parents=True)
    (default / "state" / "storage_policy.json").write_text(json.dumps({
        "first_run_completed": True, "selected_root": str(moved),
        "anchor_root": str(anchor),
    }), encoding="utf-8")
    policy_subscriptions = {
        "version": 1,
        "plans": {"policy-anchor-plan": {
            "enabled": True, "tiers": {"text": "policy-model"},
            "api_key": "policy-secret",
        }},
    }
    (anchor / "state" / "subscriptions.json").write_text(
        json.dumps(policy_subscriptions), encoding="utf-8")
    # The default data root's own state file is a decoy; the policy's
    # committed anchor_root wins.
    (default / "state" / "subscriptions.json").write_text(json.dumps({
        "version": 1, "plans": {"default-decoy": {"enabled": True, "tiers": {}}},
    }), encoding="utf-8")
    monkeypatch.setattr(mi, "default_data_root", lambda: default)
    monkeypatch.setattr(mi, "default_electron_config", lambda: None)

    root = tmp_path / "instances"
    assert mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                    "--port-base", "49611"]) == 0
    profile = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert Path(profile["source_data_root"]) == moved.resolve()
    target = Path(profile["data_root"]) / "state" / "subscriptions.json"
    assert _read_json(target) == policy_subscriptions


def test_init_refuses_unregistered_directory(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    target = root / "beta"
    target.mkdir(parents=True)
    keep = target / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    for force in (False, True):
        argv = ["--root", str(root), "init", "beta", "--role", "BETA",
                "--from-data", str(source), "--port-base", "49611"]
        if force:
            argv.append("--force")
        with pytest.raises(SystemExit) as exc:
            mi.main(argv)
        assert "not created by this tool" in str(exc.value)
        assert keep.read_text(encoding="utf-8") == "keep"
    assert not (root / "profiles.json").exists()


def test_init_rejects_source_inside_target_and_target_inside_source(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)

    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                 "--from-data", str(root / "beta" / "data"),
                 "--port-base", "49611", "--force"])
    assert "inside target profile directory" in str(exc.value)
    assert (root / "beta" / "data" / "config" / "characters.json").is_file()
    assert "beta" in _read_json(root / "profiles.json")["profiles"]

    inner_root = source / "instances"
    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(inner_root), "init", "alpha", "--role", "ALPHA",
                 "--from-data", str(source), "--port-base", "49611"])
    assert "must not be inside the source data root" in str(exc.value)
    assert not (inner_root / "alpha").exists()


def test_init_force_validates_role_before_stopping(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    running = _spawn_sleeper()
    try:
        token = mi._proc_start_token(running.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update(
            {"pid": running.pid, "pid_token": token}))
        with pytest.raises(SystemExit) as exc:
            mi.main(["--root", str(root), "init", "beta", "--role", "NOPE",
                     "--from-data", str(source), "--force"])
        assert "not found" in str(exc.value)
        assert mi._alive(running.pid, token)
    finally:
        _kill_quietly(running)


def test_init_rejects_duplicate_and_out_of_range_port_base(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)

    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(root), "init", "alpha", "--role", "ALPHA",
                 "--from-data", str(source), "--port-base", "49611"])
    assert "overlaps registered profile" in str(exc.value)

    for bad in (0, -5, 65536, 70000):
        with pytest.raises(SystemExit) as exc:
            mi.main(["--root", str(root), "init", "gamma", "--role", "ALPHA",
                     "--from-data", str(source), "--port-base", str(bad)])
        assert "65535" in str(exc.value)


def test_wait_for_launch_ready_requires_record_and_health_identity(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    profile = {"runtime_dir": str(runtime), "ports": mi.ports_for_base(49611)}
    record = {
        "state": "ready", "instance_id": "abc", "pid": os.getpid(),
        "ports": {"MAIN_SERVER_PORT": 51001, "MEMORY_SERVER_PORT": 51002, "TOOL_SERVER_PORT": 51005},
        "internal_ports": {"USER_PLUGIN_SERVER_PORT": 51006},
    }
    (runtime / "launcher.json").write_text(json.dumps(record), encoding="utf-8")
    seen = []

    def fake_health(port, timeout=2.0):
        seen.append(port)
        if port == 51001:
            return {"service": "main", "instance_id": "abc"}
        return None

    monkeypatch.setattr(mi, "fetch_health", fake_health)
    result = mi.wait_for_launch_ready(profile, "abc", 2.0)
    assert result is not None
    _record, ports = result
    assert ports == {
        "MAIN_SERVER_PORT": 51001, "MEMORY_SERVER_PORT": 51002,
        "TOOL_SERVER_PORT": 51005, "USER_PLUGIN_SERVER_PORT": 51006,
    }
    assert seen == [51001]

    (runtime / "launcher.json").write_text(
        json.dumps(dict(record, instance_id="other")), encoding="utf-8")
    assert mi.wait_for_launch_ready(profile, "abc", 0.3) is None

    (runtime / "launcher.json").write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setattr(
        mi, "fetch_health",
        lambda port, timeout=2.0: {"service": "main", "instance_id": "someone-else"},
    )
    assert mi.wait_for_launch_ready(profile, "abc", 0.3) is None


def test_wait_for_launch_ready_ignores_unknown_owner_query(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    profile = {"runtime_dir": str(runtime), "ports": mi.ports_for_base(49611)}
    (runtime / "launcher.json").write_text(json.dumps({
        "state": "ready", "instance_id": "abc", "pid": os.getpid(),
        "ports": {"MAIN_SERVER_PORT": 51001, "MEMORY_SERVER_PORT": 51002, "TOOL_SERVER_PORT": 51005},
        "internal_ports": {"USER_PLUGIN_SERVER_PORT": 51006},
    }), encoding="utf-8")
    monkeypatch.setattr(mi, "_proc_start_state", lambda pid: ("unknown", None))
    monkeypatch.setattr(
        mi, "fetch_health",
        lambda port, timeout=2.0: {"service": "main", "instance_id": "abc"}
        if port == 51001 else None,
    )
    result = mi.wait_for_launch_ready(profile, "abc", 2.0, watch_pid=424242)
    assert result is not None
    assert result[1]["MAIN_SERVER_PORT"] == 51001


def test_stop_unknown_profile_returns_nonzero(tmp_path, capsys):
    root = tmp_path / "instances"
    root.mkdir()
    assert mi.main(["--root", str(root), "stop", "nope"]) != 0
    assert "unknown profile" in capsys.readouterr().err


def test_launch_missing_shell_fails_before_starting(tmp_path):
    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(tmp_path / "instances"), "launch", "momo",
                 "--shell", str(tmp_path / "missing.exe")])
    assert "shell executable not found" in str(exc.value)


def test_launch_resolves_relative_shell_path(tmp_path, monkeypatch, capsys):
    (tmp_path / "shell.exe").write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    rc = mi.main(["--root", str(tmp_path / "instances"), "launch", "momo",
                  "--shell", "shell.exe"])
    assert rc == 1
    assert "unknown profile" in capsys.readouterr().err


def test_launch_shell_gets_isolated_profile_env_without_shutdown_token(
    tmp_path, monkeypatch,
):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    shell = tmp_path / "shell.exe"
    shell.write_bytes(b"")
    for key, value in {
        "NEKO_RUNTIME_SHUTDOWN_TOKEN": "caller-shutdown-secret",
        "NEKO_INSTANCE_ID": "caller-instance",
        "NEKO_BEHIND_PROXY": "1",
        "NEKO_OWNER_PID": "123",
        "NEKO_OWNER_START_TOKEN": "stale-owner-token",
        "NEKO_STORAGE_CLOUDSAVE_ROOT": "/tmp/stale-cloud",
        "NEKO_CLOUDSAVE_DISABLED": "0",
    }.items():
        monkeypatch.setenv(key, value)

    actual = mi.ports_for_base(49611)
    captured = {}

    class FakeProc:
        def __init__(self, pid):
            self.pid = pid

        def poll(self):
            return None

    registration_threads = []

    def fake_popen(cmd, **kwargs):
        assert "_owner" in cmd
        captured["owner_kwargs"] = kwargs
        pid = os.getpid()
        token = mi._proc_start_token(pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "owner_pid": pid, "owner_token": token,
        }))
        return FakeProc(pid)

    def fake_wait(profile, instance_id, timeout, watch_pid=None):
        def register_launcher():
            time.sleep(0.1)
            token = mi._proc_start_token(os.getpid())
            mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
                "pid": os.getpid(), "pid_token": token,
            }))

        thread = threading.Thread(target=register_launcher)
        registration_threads.append(thread)
        thread.start()
        return {"state": "ready", "pid": os.getpid()}, dict(actual)

    def fake_spawn(root_, name_, instance_id_, shell_path_, shell_env):
        captured["env"] = shell_env
        return FakeProc(os.getpid())

    monkeypatch.setattr(mi.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(mi, "wait_for_launch_ready", fake_wait)
    monkeypatch.setattr(mi, "_spawn_shell_for_generation", fake_spawn)
    assert mi.main([
        "--root", str(root), "launch", "beta", "--shell", str(shell),
        "--social-base", "http://127.0.0.1:48990",
        "--livekit-dev-url", "ws://127.0.0.1:7880",
    ]) == 0
    for thread in registration_threads:
        thread.join(timeout=2.0)
    env = captured["env"]
    profile = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert profile["ports"] == actual
    assert env["NEKO_USER_DATA_DIR"] == profile["user_data_dir"]
    assert env["NEKO_RUNTIME_STATE_DIR"] == profile["runtime_dir"]
    assert env["NEKO_STORAGE_ANCHOR_ROOT"] == profile["data_root"]
    assert Path(env["NEKO_STORAGE_SELECTED_ROOT"]).resolve() == Path(profile["data_root"]).resolve()
    assert {key: env[f"NEKO_{key}"] for key in profile["ports"]} == {
        key: str(value) for key, value in profile["ports"].items()
    }
    assert env["NEKO_SOCIAL_BASE_URL"] == "http://127.0.0.1:48990"
    assert env["NEKO_VISIT_DEV_LIVEKIT_URL"] == "ws://127.0.0.1:7880"
    assert env["NEKO_CLOUDSAVE_DISABLED"] == "1"
    assert env["NEKO_DO_NOT_TRACK"] == "1"
    assert env["NEKO_OWNER_RELAUNCH"] == "1"
    assert "NEKO_RUNTIME_SHUTDOWN_TOKEN" not in env
    assert "NEKO_INSTANCE_ID" not in env
    assert "NEKO_BEHIND_PROXY" not in env
    assert "NEKO_OWNER_PID" not in env
    assert "NEKO_OWNER_START_TOKEN" not in env
    assert "NEKO_STORAGE_CLOUDSAVE_ROOT" not in env
    owner_kwargs = captured["owner_kwargs"]
    if sys.platform == "win32":
        assert owner_kwargs["creationflags"] == (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        assert owner_kwargs["start_new_session"] is True


def test_launch_fallback_owner_refreshes_after_helper_registration(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    shell = tmp_path / "shell.exe"
    shell.write_bytes(b"")
    actual = mi.ports_for_base(49611)
    captured = {}
    real_owner_pid = os.getpid()
    real_owner_token = mi._proc_start_token(real_owner_pid)
    fallback_pid = 999999

    class FakeProc:
        def __init__(self, pid):
            self.pid = pid

        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        assert "_owner" in cmd
        return FakeProc(fallback_pid)

    def fake_wait(profile, instance_id, timeout, watch_pid=None):
        # The slow helper registers itself after the CLI's wrapper fallback.
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "owner_pid": real_owner_pid, "owner_token": real_owner_token,
            "pid": real_owner_pid, "pid_token": real_owner_token,
        }))
        return {"state": "ready", "pid": real_owner_pid}, dict(actual)

    def fake_spawn(root_, name_, instance_id_, shell_path_, shell_env):
        captured["env"] = shell_env
        return FakeProc(real_owner_pid)

    monkeypatch.setattr(mi, "OWNER_REGISTER_WAIT_S", 0.05)
    monkeypatch.setattr(mi.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(mi, "wait_for_launch_ready", fake_wait)
    monkeypatch.setattr(mi, "_spawn_shell_for_generation", fake_spawn)

    assert mi.main([
        "--root", str(root), "launch", "beta", "--shell", str(shell),
    ]) == 0
    profile = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert profile["ports"] == actual
    assert profile["owner_pid"] == real_owner_pid
    assert profile["pid"] == real_owner_pid
    assert captured["env"]["NEKO_USER_DATA_DIR"] == profile["user_data_dir"]


def test_launch_generation_change_does_not_stop_successor(tmp_path, monkeypatch, capsys):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    successor = _spawn_sleeper()
    actual = mi.ports_for_base(49611)
    cleanup_calls = []

    class FakeProc:
        def __init__(self, pid):
            self.pid = pid

        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        assert "_owner" in cmd
        pid = os.getpid()
        token = mi._proc_start_token(pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "owner_pid": pid, "owner_token": token,
        }))
        return FakeProc(pid)

    def fake_wait(profile, instance_id, timeout, watch_pid=None):
        token = mi._proc_start_token(successor.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "pid": successor.pid, "pid_token": token,
        }))
        return {"state": "ready", "pid": 999999, "ports": {}}, dict(actual)

    monkeypatch.setattr(mi, "_cleanup_failed_launch",
                        lambda *args, **kwargs: cleanup_calls.append(args))
    monkeypatch.setattr(mi.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(mi, "wait_for_launch_ready", fake_wait)

    try:
        assert mi.main(["--root", str(root), "launch", "beta", "--no-browser"]) == 1
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["pid"] == successor.pid
        assert successor.poll() is None
        assert cleanup_calls == []
        err = capsys.readouterr().err
        assert "without stopping the current instance" in err
        assert "run `status` and `stop` before retrying the launch" in err
    finally:
        _kill_quietly(successor)


def test_launch_port_commit_oserror_keeps_ready_backend(tmp_path, monkeypatch, capsys):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    backend = _spawn_sleeper()
    actual = mi.ports_for_base(49611)
    cleanup_calls = []

    class FakeProc:
        def __init__(self, pid):
            self.pid = pid

        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        assert "_owner" in cmd
        pid = os.getpid()
        token = mi._proc_start_token(pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "owner_pid": pid, "owner_token": token,
        }))
        return FakeProc(pid)

    def fake_wait(profile, instance_id, timeout, watch_pid=None):
        token = mi._proc_start_token(backend.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "pid": backend.pid, "pid_token": token,
        }))
        return {"state": "ready", "pid": backend.pid, "ports": {}}, dict(actual)

    def failing_electron(_entry, _ports):
        raise OSError("disk full")

    monkeypatch.setattr(mi, "_cleanup_failed_launch",
                        lambda *args, **kwargs: cleanup_calls.append(args))
    monkeypatch.setattr(mi.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(mi, "wait_for_launch_ready", fake_wait)
    monkeypatch.setattr(mi, "_write_electron_ports", failing_electron)

    try:
        assert mi.main(["--root", str(root), "launch", "beta", "--no-browser"]) == 1
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["pid"] == backend.pid
        assert saved["instance_id"] is not None
        assert backend.poll() is None
        assert cleanup_calls == []
        assert mi._port_handoff_journal_path(root, "beta").is_file()
        err = capsys.readouterr().err
        assert "failed to commit ready ports" in err
        assert "left running" in err
    finally:
        _kill_quietly(backend)


def test_shutdown_requests_runtime_endpoint_and_kills_shell(tmp_path):
    root = tmp_path / "instances"
    root.mkdir()
    marker = tmp_path / "shutdown-request.json"
    port_file = tmp_path / "port.txt"
    script = tmp_path / "fake_backend.py"
    script.write_text(
        "import http.server, json, pathlib, threading, time\n"
        f"port_file = pathlib.Path({str(port_file)!r})\n"
        f"marker = pathlib.Path({str(marker)!r})\n"
        "class Handler(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        if self.path != '/health':\n"
        "            self.send_response(404)\n"
        "            self.end_headers()\n"
        "            return\n"
        "        body = json.dumps({'service': 'main', 'instance_id': 'iid'}).encode()\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', 'application/json')\n"
        "        self.send_header('Content-Length', str(len(body)))\n"
        "        self.end_headers()\n"
        "        self.wfile.write(body)\n"
        "    def do_POST(self):\n"
        "        headers = self.headers\n"
        "        ok = (self.path == '/api/runtime/shutdown'\n"
        "              and headers.get('X-Neko-Runtime-Shutdown-Token') == 'tok'\n"
        "              and headers.get('X-Neko-Instance-Id') == 'iid')\n"
        "        if ok:\n"
        "            marker.write_text(json.dumps(dict(headers)), encoding='utf-8')\n"
        "            body = b'{\"success\": true}'\n"
        "            self.send_response(202)\n"
        "            self.send_header('Content-Type', 'application/json')\n"
        "            self.send_header('Content-Length', str(len(body)))\n"
        "            self.end_headers()\n"
        "            self.wfile.write(body)\n"
        "            threading.Thread(target=lambda: (time.sleep(0.2), self.server.shutdown()), daemon=True).start()\n"
        "        else:\n"
        "            body = b'{\"success\": false}'\n"
        "            self.send_response(403)\n"
        "            self.send_header('Content-Length', str(len(body)))\n"
        "            self.end_headers()\n"
        "            self.wfile.write(body)\n"
        "    def log_message(self, *args):\n"
        "        pass\n"
        "server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)\n"
        "port_file.write_text(str(server.server_address[1]))\n"
        "server.serve_forever()\n",
        encoding="utf-8",
    )
    backend = subprocess.Popen([sys.executable, str(script)])
    shell = _spawn_sleeper()
    try:
        assert _wait_for(lambda: port_file.is_file() and bool(port_file.read_text()), timeout=15)
        port = int(port_file.read_text())
        profile = {
            "name": "beta", "role": "BETA", "instance_id": "iid", "shutdown_token": "tok",
            "ports": {"MAIN_SERVER_PORT": port},
            "pid": backend.pid, "pid_token": mi._proc_start_token(backend.pid),
            "shell_pid": shell.pid, "shell_token": mi._proc_start_token(shell.pid),
        }
        mi.save_manifest(root, {"version": 1, "profiles": {"beta": profile}})
        assert mi._shutdown_profile(dict(profile), root) is True
        assert backend.wait(timeout=10) is not None
        assert shell.wait(timeout=10) is not None
        headers = json.loads(marker.read_text(encoding="utf-8"))
        assert headers["X-Neko-Runtime-Shutdown-Token"] == "tok"
        assert headers["X-Neko-Instance-Id"] == "iid"
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["pid"] is None and saved["shell_pid"] is None
        assert saved["shutdown_token"] is None and saved["instance_id"] is None
        assert saved["stopping"] is False
    finally:
        _kill_quietly(backend)
        _kill_quietly(shell)


def test_port_handoff_journal_recovers_interrupted_commit(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
        "instance_id": "iid", "pid": 43210, "pid_token": "launcher-token",
    }))
    before = _read_json(root / "profiles.json")["profiles"]["beta"]
    old_ports = before["ports"]
    actual = mi.ports_for_base(51011)
    original = mi._write_electron_ports

    def failing(entry, ports):
        raise OSError("disk full")

    monkeypatch.setattr(mi, "_write_electron_ports", failing)
    with pytest.raises(OSError):
        mi._commit_launch_ready(
            root, "beta", "iid", actual, observed_launcher_pid=43210,
        )
    journal = mi._port_handoff_journal_path(root, "beta")
    assert journal.is_file()
    journal_data = _read_json(journal)
    assert journal_data["launcher_pid"] == 43210
    assert journal_data["launcher_token"] == "launcher-token"
    assert _read_json(root / "profiles.json")["profiles"]["beta"]["ports"] == old_ports

    monkeypatch.setattr(mi, "_write_electron_ports", original)
    assert mi.main(["--root", str(root), "status"]) == 0
    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved["ports"] == actual
    user_data = Path(saved["user_data_dir"])
    assert _read_json(user_data / "core_config.txt")["customPorts"] == actual
    assert _read_json(user_data / "port_config.json") == actual
    assert not journal.exists()


def test_port_handoff_journal_for_old_generation_is_discarded(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    before = _read_json(root / "profiles.json")["profiles"]["beta"]
    journal = mi._port_handoff_journal_path(root, "beta")
    mi.write_json(journal, {
        "name": "beta", "instance_id": "old", "ports": mi.ports_for_base(51011),
    })
    mi._recover_pending_port_handoffs(root)
    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved["ports"] == before["ports"]
    user_data = Path(saved["user_data_dir"])
    assert _read_json(user_data / "core_config.txt")["customPorts"] == before["ports"]
    assert not journal.exists()


def test_port_handoff_journal_from_previous_launcher_is_discarded_for_successor(
    tmp_path,
):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    before = _read_json(root / "profiles.json")["profiles"]["beta"]
    mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
        "instance_id": "iid", "build_id": "b1",
        "pid": 999999, "pid_token": "successor-launcher-token",
    }))
    stale_ports = mi.ports_for_base(51311)
    assert stale_ports != before["ports"]
    user_data = Path(before["user_data_dir"])
    mi._write_electron_ports(before, stale_ports)
    journal = mi._port_handoff_journal_path(root, "beta")
    mi.write_json(journal, {
        "name": "beta", "instance_id": "iid", "build_id": "b1",
        "launcher_pid": 888888, "launcher_token": "previous-launcher-token",
        "ports": stale_ports,
    })

    assert mi.main(["--root", str(root), "status"]) == 0

    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved["ports"] == before["ports"]
    user_data = Path(saved["user_data_dir"])
    assert _read_json(user_data / "core_config.txt")["customPorts"] == before["ports"]
    assert _read_json(user_data / "port_config.json") == before["ports"]
    assert not journal.exists()


def test_legacy_port_handoff_journal_recovers_with_matching_ready_launcher(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    before = _read_json(root / "profiles.json")["profiles"]["beta"]
    sleeper = _spawn_sleeper()
    try:
        token = mi._proc_start_token(sleeper.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "instance_id": "iid", "build_id": "b1",
            "pid": sleeper.pid, "pid_token": token,
        }))
        ports = mi.ports_for_base(51411)
        runtime = Path(before["runtime_dir"])
        runtime.mkdir(parents=True, exist_ok=True)
        (runtime / "launcher.json").write_text(json.dumps({
            "state": "ready", "instance_id": "iid", "pid": sleeper.pid,
            "ports": {
                "MAIN_SERVER_PORT": ports["MAIN_SERVER_PORT"],
                "MEMORY_SERVER_PORT": ports["MEMORY_SERVER_PORT"],
                "TOOL_SERVER_PORT": ports["TOOL_SERVER_PORT"],
            },
            "internal_ports": {
                "USER_PLUGIN_SERVER_PORT": ports["USER_PLUGIN_SERVER_PORT"],
            },
        }), encoding="utf-8")
        journal = mi._port_handoff_journal_path(root, "beta")
        mi.write_json(journal, {
            "name": "beta", "instance_id": "iid", "build_id": "b1",
            "ports": ports,
        })

        mi._recover_pending_port_handoffs(root)

        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["ports"] == ports
        user_data = Path(saved["user_data_dir"])
        assert _read_json(user_data / "core_config.txt")["customPorts"] == ports
        assert not journal.exists()
    finally:
        _kill_quietly(sleeper)


def test_legacy_port_handoff_journal_kept_for_ready_launcher_with_other_ports(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    before = _read_json(root / "profiles.json")["profiles"]["beta"]
    sleeper = _spawn_sleeper()
    try:
        token = mi._proc_start_token(sleeper.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "instance_id": "iid", "build_id": "b1",
            "pid": sleeper.pid, "pid_token": token,
        }))
        ready_ports = mi.ports_for_base(51511)
        runtime = Path(before["runtime_dir"])
        runtime.mkdir(parents=True, exist_ok=True)
        (runtime / "launcher.json").write_text(json.dumps({
            "state": "ready", "instance_id": "iid", "pid": sleeper.pid,
            "ports": {
                "MAIN_SERVER_PORT": ready_ports["MAIN_SERVER_PORT"],
                "MEMORY_SERVER_PORT": ready_ports["MEMORY_SERVER_PORT"],
                "TOOL_SERVER_PORT": ready_ports["TOOL_SERVER_PORT"],
            },
            "internal_ports": {
                "USER_PLUGIN_SERVER_PORT": ready_ports["USER_PLUGIN_SERVER_PORT"],
            },
        }), encoding="utf-8")
        journal = mi._port_handoff_journal_path(root, "beta")
        mi.write_json(journal, {
            "name": "beta", "instance_id": "iid", "build_id": "b1",
            "ports": mi.ports_for_base(51411),
        })

        mi._recover_pending_port_handoffs(root)

        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["ports"] == before["ports"]
        user_data = Path(saved["user_data_dir"])
        assert _read_json(user_data / "core_config.txt")["customPorts"] == before["ports"]
        assert journal.exists()
    finally:
        _kill_quietly(sleeper)


def test_port_handoff_journal_kept_when_launcher_identity_cleared_then_stop_recovers(
    tmp_path,
):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    before = _read_json(root / "profiles.json")["profiles"]["beta"]
    mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
        "instance_id": "iid", "build_id": "b1",
        "pid": None, "pid_token": None,
    }))
    ports = mi.ports_for_base(51611)
    journal = mi._port_handoff_journal_path(root, "beta")
    mi.write_json(journal, {
        "name": "beta", "instance_id": "iid", "build_id": "b1",
        "launcher_pid": 888888, "launcher_token": "previous-launcher-token",
        "ports": ports,
    })

    mi._recover_pending_port_handoffs(root)

    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved["instance_id"] == "iid"
    assert saved["ports"] == before["ports"]
    user_data = Path(saved["user_data_dir"])
    assert _read_json(user_data / "core_config.txt")["customPorts"] == before["ports"]
    assert journal.exists()

    assert mi.main(["--root", str(root), "stop", "beta"]) == 0

    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved["instance_id"] is None
    assert saved["ports"] == ports
    assert _read_json(user_data / "core_config.txt")["customPorts"] == ports
    assert _read_json(user_data / "port_config.json") == ports
    assert not journal.exists()


def test_commit_survives_port_journal_cleanup_failure(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
        "instance_id": "iid", "pid": 43210, "pid_token": "launcher-token",
    }))
    actual = mi.ports_for_base(51011)
    journal = mi._port_handoff_journal_path(root, "beta")
    original_unlink = Path.unlink

    def failing_unlink(self, *args, **kwargs):
        if self.name == journal.name:
            raise PermissionError("journal is locked")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)
    committed = mi._commit_launch_ready(
        root, "beta", "iid", actual, observed_launcher_pid=43210,
    )
    assert committed is not None and committed["ports"] == actual
    assert journal.exists()
    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved["ports"] == actual
    assert _read_json(Path(saved["user_data_dir"]) / "core_config.txt")["customPorts"] == actual

    monkeypatch.setattr(Path, "unlink", original_unlink)
    mi._recover_pending_port_handoffs(root)
    assert not journal.exists()


def test_stop_all_does_not_wait_for_port_handoff_repair(tmp_path, monkeypatch, capsys):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    first = _spawn_sleeper()
    second = _spawn_sleeper()
    try:
        first_token = mi._proc_start_token(first.pid)
        second_token = mi._proc_start_token(second.pid)
        mi.update_manifest(root, lambda m: m["profiles"].update({
            "beta": {
                **m["profiles"]["beta"],
                "build_id": "b1", "instance_id": "iid",
                "pid": first.pid, "pid_token": first_token,
            },
            "gamma": {
                "name": "gamma", "role": "GAMMA", "build_id": "g1", "instance_id": "gid",
                "ports": mi.ports_for_base(51111),
                "pid": second.pid, "pid_token": second_token,
            },
        }))
        before = _read_json(root / "profiles.json")["profiles"]["beta"]
        journal = mi._port_handoff_journal_path(root, "beta")
        mi.write_json(journal, {
            "name": "beta", "instance_id": "iid", "build_id": "b1",
            "launcher_pid": first.pid, "launcher_token": first_token,
            "ports": mi.ports_for_base(51011),
        })
        original = mi._write_electron_ports

        def locked(entry, ports):
            raise OSError("core_config is locked")

        monkeypatch.setattr(mi, "_write_electron_ports", locked)
        assert mi.main(["--root", str(root), "stop", "all"]) == 0
        assert first.wait(timeout=10) is not None
        assert second.wait(timeout=10) is not None
        assert journal.exists()
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["instance_id"] is None and saved["ports"] == before["ports"]
        assert "continuing without repairing ports" in capsys.readouterr().err

        monkeypatch.setattr(mi, "_write_electron_ports", original)
        assert mi.main(["--root", str(root), "status"]) == 0
        assert not journal.exists()
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["ports"] == mi.ports_for_base(51011)
    finally:
        _kill_quietly(first)
        _kill_quietly(second)


def test_write_electron_ports_preserves_core_config_on_read_failure(tmp_path, monkeypatch):
    user_data = tmp_path / "userdata"
    user_data.mkdir()
    core = user_data / "core_config.txt"
    ports = mi.ports_for_base(51011)
    profile = {"user_data_dir": str(user_data)}

    core.write_text("{broken", encoding="utf-8")
    with pytest.raises(OSError):
        mi._write_electron_ports(profile, ports)
    assert core.read_text(encoding="utf-8") == "{broken"

    core.write_text('{"marker": "keep"}', encoding="utf-8")
    original = mi.read_json

    def denied(path):
        raise PermissionError("locked")

    monkeypatch.setattr(mi, "read_json", denied)
    with pytest.raises(OSError):
        mi._write_electron_ports(profile, ports)
    assert core.read_text(encoding="utf-8") == '{"marker": "keep"}'

    monkeypatch.setattr(mi, "read_json", original)
    mi._write_electron_ports(profile, ports)
    saved = _read_json(core)
    assert saved["marker"] == "keep" and saved["customPorts"] == ports


def test_owner_relaunches_launcher_after_storage_restart(tmp_path):
    root = tmp_path / "instances"
    data_root = tmp_path / "data"
    moved = tmp_path / "moved-data"
    (tmp_path / "launcher.py").write_text(
        "import json, os, pathlib, time\n"
        "runs = pathlib.Path(__file__).with_name('runs.txt')\n"
        "n = int(runs.read_text()) if runs.exists() else 0\n"
        "runs.write_text(str(n + 1))\n"
        "if n == 0:\n"
        "    time.sleep(1.0)\n"
        "    state = pathlib.Path(os.environ['NEKO_STORAGE_SELECTED_ROOT']) / 'state'\n"
        "    state.mkdir(parents=True, exist_ok=True)\n"
        "    (state / 'root_state.json').write_text(json.dumps({\n"
        "        'mode': 'maintenance_readonly',\n"
        "        'last_migration_result': 'restart_pending:test',\n"
        "    }), encoding='utf-8')\n"
        f"    (state / 'storage_policy.json').write_text(json.dumps({{"
        f"'selected_root': {str(moved)!r}, 'anchor_root': {str(data_root)!r}}}), encoding='utf-8')\n"
        f"    pathlib.Path({str(moved)!r}).mkdir(parents=True, exist_ok=True)\n"
        "    raise SystemExit(0)\n"
        f"pathlib.Path({str(tmp_path / 'env.json')!r}).write_text(json.dumps({{"
        "'selected': os.environ.get('NEKO_STORAGE_SELECTED_ROOT'), "
        "'anchor': os.environ.get('NEKO_STORAGE_ANCHOR_ROOT'), "
        "'owner_pid': os.environ.get('NEKO_OWNER_PID')}), encoding='utf-8')\n"
        "time.sleep(120)\n",
        encoding="utf-8",
    )
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "instance_id": "iid",
        "ports": mi.ports_for_base(49611),
        "data_root": str(data_root), "runtime_dir": str(tmp_path / "runtime"),
        "user_data_dir": str(tmp_path / "userdata"),
    }}})
    code = (
        "import sys, pathlib, types\n"
        f"sys.path.insert(0, {str(SCRIPT.parent)!r})\n"
        "import multi_instance as mi\n"
        f"mi.REPO_ROOT = pathlib.Path({str(tmp_path)!r})\n"
        "args = types.SimpleNamespace(root="
        f"{str(root)!r}, name='beta', python=sys.executable, social_base=None, "
        "livekit_dev_url=None, allow_cloudsave=False, instance_id='iid', shutdown_token='tok')\n"
        "raise SystemExit(mi.cmd_owner(args))\n"
    )
    owner = subprocess.Popen([sys.executable, "-c", code])
    runs = tmp_path / "runs.txt"
    first_pid = None
    try:
        assert _wait_for(
            lambda: runs.is_file() and runs.read_text() == "1"
            and bool(_read_json(root / "profiles.json")["profiles"]["beta"].get("pid_token")),
            timeout=15,
        )
        first = _read_json(root / "profiles.json")["profiles"]["beta"]
        first_pid = first["pid"]
        assert mi._alive(first["pid"], first["pid_token"])

        def second_ready():
            if not runs.is_file() or runs.read_text() != "2":
                return False
            current = _read_json(root / "profiles.json")["profiles"]["beta"]
            return (current.get("pid") != first_pid
                    and mi._alive(current.get("pid"), current.get("pid_token")))

        assert _wait_for(second_ready, timeout=15)
        second = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert second["pid"] != first_pid
        assert mi._alive(second["pid"], second["pid_token"])
        env_file = tmp_path / "env.json"
        assert _wait_for(lambda: env_file.is_file(), timeout=5)
        env_info = _read_json(env_file)
        assert Path(env_info["selected"]).resolve() == moved.resolve()
        assert Path(env_info["anchor"]).resolve() == data_root.resolve()
        assert env_info["owner_pid"] == str(second["owner_pid"])
        assert _read_json(root / "profiles.json")["profiles"]["beta"][
            "storage_selected_root"] == str(moved)
        assert mi._shutdown_profile(dict(second), root) is True
        assert owner.wait(timeout=10) is not None
    finally:
        _kill_quietly(owner)
        current = _read_json(root / "profiles.json")["profiles"]["beta"]
        if current.get("pid"):
            token = mi._proc_start_token(current["pid"])
            if token:
                mi._terminate(current["pid"], token, group=False)
        if first_pid:
            token = mi._proc_start_token(first_pid)
            if token:
                mi._terminate(first_pid, token, group=False)


# ── Review round 3: unknown identity, stale records, generation ownership ───

def test_wait_for_launch_ready_ignores_stale_record_and_old_backend_health(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    profile = {"runtime_dir": str(runtime), "ports": mi.ports_for_base(49611)}
    stale = {
        "state": "ready", "instance_id": "old", "pid": os.getpid(),
        "ports": {"MAIN_SERVER_PORT": 51001, "MEMORY_SERVER_PORT": 51002, "TOOL_SERVER_PORT": 51005},
        "internal_ports": {"USER_PLUGIN_SERVER_PORT": 51006},
    }
    (runtime / "launcher.json").write_text(json.dumps(stale), encoding="utf-8")
    calls = []

    def old_health(port, timeout=2.0):
        calls.append(port)
        return {"service": "main", "instance_id": "old"}

    monkeypatch.setattr(mi, "fetch_health", old_health)
    assert mi.wait_for_launch_ready(profile, "new-instance", 0.3) is None

    fresh = dict(stale, instance_id="new-instance", ports={
        "MAIN_SERVER_PORT": 51011, "MEMORY_SERVER_PORT": 51012, "TOOL_SERVER_PORT": 51015,
    })
    (runtime / "launcher.json").write_text(json.dumps(fresh), encoding="utf-8")
    monkeypatch.setattr(
        mi, "fetch_health",
        lambda port, timeout=2.0: {"service": "main", "instance_id": "new-instance"}
        if port == 51011 else None,
    )
    result = mi.wait_for_launch_ready(profile, "new-instance", 2.0)
    assert result is not None
    assert result[1]["MAIN_SERVER_PORT"] == 51011


def test_legacy_pid_without_token_blocks_destructive_commands(tmp_path, capsys):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    sleeper = _spawn_sleeper()
    try:
        def drop_token(manifest):
            manifest["profiles"]["beta"]["pid"] = sleeper.pid
            manifest["profiles"]["beta"].pop("pid_token", None)

        mi.update_manifest(root, drop_token)
        assert mi.main(["--root", str(root), "stop", "beta"]) != 0
        assert "no start token" in capsys.readouterr().err
        assert _read_json(root / "profiles.json")["profiles"]["beta"]["pid"] == sleeper.pid
        assert mi._proc_start_token(sleeper.pid) is not None

        with pytest.raises(SystemExit) as exc:
            mi.main(["--root", str(root), "remove", "beta", "--force"])
        assert "no start token" in str(exc.value)
        assert (root / "beta").exists()
        assert "beta" in _read_json(root / "profiles.json")["profiles"]

        with pytest.raises(SystemExit) as exc:
            mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                     "--from-data", str(source), "--port-base", "49611", "--force"])
        assert "no start token" in str(exc.value)
        assert (root / "beta" / "data" / "config" / "characters.json").is_file()

        rc = mi.main(["--root", str(root), "launch", "beta", "--force", "--no-browser"])
        assert rc != 0
        assert "no start token" in capsys.readouterr().err
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved.get("owner_pid") is None and saved.get("instance_id") is None
        assert mi._proc_start_token(sleeper.pid) is not None
    finally:
        _kill_quietly(sleeper)


@pytest.mark.parametrize(
    ("pid_token", "proc_state"),
    [
        ("Wed Dec 23 10:00:00 2026", ("alive", "utc:Wed Dec 23 02:00:00 2026")),
        ("utc:Wed Dec 23 02:00:00 2026", ("unknown", None)),
    ],
)
def test_unverifiable_identity_blocks_lifecycle_commands(
    tmp_path, monkeypatch, capsys, pid_token, proc_state,
):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    sleeper = _spawn_sleeper()
    try:
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update(
            {"pid": sleeper.pid, "pid_token": pid_token}))
        monkeypatch.setattr(mi, "_proc_start_state", lambda pid: proc_state)
        assert mi.main(["--root", str(root), "stop", "beta"]) != 0
        assert "no start token" in capsys.readouterr().err
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["pid"] == sleeper.pid and saved["pid_token"] == pid_token
        assert sleeper.poll() is None

        with pytest.raises(SystemExit) as exc:
            mi.main(["--root", str(root), "remove", "beta", "--force"])
        assert "no start token" in str(exc.value)
        assert (root / "beta").exists()
        with pytest.raises(SystemExit) as exc:
            mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                     "--from-data", str(source), "--port-base", "49611", "--force"])
        assert "no start token" in str(exc.value)
        assert (root / "beta" / "data" / "config" / "characters.json").is_file()
        assert mi.main([
            "--root", str(root), "launch", "beta", "--force", "--no-browser",
        ]) != 0
        assert "no start token" in capsys.readouterr().err
        assert sleeper.poll() is None
    finally:
        _kill_quietly(sleeper)


def test_shutdown_keeps_newer_registration(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    old = _spawn_sleeper()
    new = _spawn_sleeper()
    try:
        old_token = mi._proc_start_token(old.pid)
        new_token = mi._proc_start_token(new.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "pid": old.pid, "pid_token": old_token,
        }))
        snapshot = _read_json(root / "profiles.json")["profiles"]["beta"]
        original_terminate = mi._terminate

        def terminate_and_register(pid, token, *, group):
            original_terminate(pid, token, group=group)
            if pid == old.pid:
                mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
                    "pid": new.pid, "pid_token": new_token,
                    "owner_pid": None, "owner_token": None,
                    "shell_pid": None, "shell_token": None,
                    "stopping": False,
                }))

        monkeypatch.setattr(mi, "_terminate", terminate_and_register)
        assert mi._shutdown_profile(dict(snapshot), root) is False
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["pid"] == new.pid
        assert saved["pid_token"] == new_token
        assert mi._alive(new.pid, new_token)
    finally:
        _kill_quietly(old)
        _kill_quietly(new)


def test_shutdown_aborts_when_ports_change_after_snapshot(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    sleeper = _spawn_sleeper()
    try:
        token = mi._proc_start_token(sleeper.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update(
            {"pid": sleeper.pid, "pid_token": token}))
        snapshot = _read_json(root / "profiles.json")["profiles"]["beta"]
        new_ports = mi.ports_for_base(49711)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update(
            {"ports": new_ports}))
        assert mi._shutdown_profile(dict(snapshot), root) is False
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["ports"] == new_ports
        assert saved["pid"] == sleeper.pid and saved.get("stopping") is False
        assert sleeper.poll() is None
    finally:
        _kill_quietly(sleeper)


def test_shutdown_uses_ready_record_ports_before_manifest_commit(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    sleeper = _spawn_sleeper()
    try:
        token = mi._proc_start_token(sleeper.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "instance_id": "iid", "pid": sleeper.pid, "pid_token": token,
            "shutdown_token": "tok",
        }))
        profile = _read_json(root / "profiles.json")["profiles"]["beta"]
        alt_ports = mi.ports_for_base(49711)
        runtime_dir = Path(profile["runtime_dir"])
        runtime_dir.mkdir(parents=True, exist_ok=True)
        (runtime_dir / "launcher.json").write_text(json.dumps({
            "state": "ready", "instance_id": "iid", "pid": sleeper.pid,
            "ports": {
                "MAIN_SERVER_PORT": alt_ports["MAIN_SERVER_PORT"],
                "MEMORY_SERVER_PORT": alt_ports["MEMORY_SERVER_PORT"],
                "TOOL_SERVER_PORT": alt_ports["TOOL_SERVER_PORT"],
            },
            "internal_ports": {"USER_PLUGIN_SERVER_PORT": alt_ports["USER_PLUGIN_SERVER_PORT"]},
        }), encoding="utf-8")
        monkeypatch.setattr(
            mi, "fetch_health",
            lambda port, timeout=2.0: {"service": "main", "instance_id": "iid"}
            if port == alt_ports["MAIN_SERVER_PORT"] else None,
        )
        captured = []
        monkeypatch.setattr(
            mi, "_graceful_backend_shutdown",
            lambda shutdown_profile: captured.append(shutdown_profile["ports"]) or True,
        )
        terminated = []
        monkeypatch.setattr(
            mi, "_terminate", lambda *args, **kwargs: terminated.append(args))
        # The manifest still has the pre-restart ports; the ready successor is
        # on the alternate ports.  Stop must use the actual ports for graceful
        # shutdown instead of falling back to a hard kill.
        assert mi._shutdown_profile(dict(profile), root, timeout=0.1) is False
        assert captured == [alt_ports]
        assert terminated == []
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["pid"] == sleeper.pid and saved["pid_token"] == token
        assert sleeper.poll() is None
    finally:
        _kill_quietly(sleeper)


@pytest.mark.parametrize("port_files_locked", [False, True])
def test_status_uses_ready_launcher_ports_before_manifest_commit(
    tmp_path, monkeypatch, capsys, port_files_locked,
):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    sleeper = _spawn_sleeper()
    try:
        token = mi._proc_start_token(sleeper.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "instance_id": "iid", "pid": sleeper.pid, "pid_token": token,
        }))
        profile = _read_json(root / "profiles.json")["profiles"]["beta"]
        alt_ports = mi.ports_for_base(49711)
        runtime_dir = Path(profile["runtime_dir"])
        runtime_dir.mkdir(parents=True, exist_ok=True)
        (runtime_dir / "launcher.json").write_text(json.dumps({
            "state": "ready", "instance_id": "iid", "pid": sleeper.pid,
            "ports": {
                "MAIN_SERVER_PORT": alt_ports["MAIN_SERVER_PORT"],
                "MEMORY_SERVER_PORT": alt_ports["MEMORY_SERVER_PORT"],
                "TOOL_SERVER_PORT": alt_ports["TOOL_SERVER_PORT"],
            },
            "internal_ports": {
                "USER_PLUGIN_SERVER_PORT": alt_ports["USER_PLUGIN_SERVER_PORT"],
            },
        }), encoding="utf-8")
        journal = mi._port_handoff_journal_path(root, "beta")
        if port_files_locked:
            mi.write_json(journal, {
                "name": "beta", "instance_id": "iid", "build_id": profile["build_id"],
                "launcher_pid": sleeper.pid, "launcher_token": token, "ports": alt_ports,
            })

            def locked(_entry, _ports):
                raise OSError("core_config is locked")

            monkeypatch.setattr(mi, "_write_electron_ports", locked)
        calls = []
        monkeypatch.setattr(
            mi, "fetch_health",
            lambda port, timeout=2.0: (
                calls.append(port) or (
                    {"service": "main", "instance_id": "iid"}
                    if port == alt_ports["MAIN_SERVER_PORT"] else None
                )
            ),
        )

        assert mi.main(["--root", str(root), "status"]) == 0
        assert journal.exists() is port_files_locked
        out = capsys.readouterr().out
        assert f"main={alt_ports['MAIN_SERVER_PORT']} running" in out
        assert alt_ports["MAIN_SERVER_PORT"] in calls
    finally:
        _kill_quietly(sleeper)


def test_graceful_wait_keeps_waiting_through_transient_unknown(monkeypatch):
    profile = {
        "owner_pid": 111, "owner_token": "owner-token",
        "pid": 222, "pid_token": "backend-token",
        "shutdown_token": "tok", "instance_id": "iid",
        "ports": {"MAIN_SERVER_PORT": 12345},
    }
    calls = []
    states = iter([
        "alive", "alive",       # initial _states before POST
        "unknown", "dead",      # one transient query failure during wait
        "dead", "dead",         # both confirmed stopped
    ])

    def fake_state(pid, token):
        calls.append((pid, token))
        return next(states)

    monkeypatch.setattr(mi, "_process_liveness", fake_state)
    monkeypatch.setattr(
        mi, "fetch_health",
        lambda port, timeout=2.0: {"service": "main", "instance_id": "iid"},
    )
    monkeypatch.setattr(mi, "_post_json", lambda *args, **kwargs: (202, {"success": True}))
    assert mi._graceful_backend_shutdown(profile, timeout=2.0) is True
    assert len(calls) == 6


def test_shutdown_does_not_clear_when_final_identity_is_unknown(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    sleeper = _spawn_sleeper()
    try:
        token = mi._proc_start_token(sleeper.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "instance_id": "iid", "pid": sleeper.pid, "pid_token": token,
        }))
        profile = _read_json(root / "profiles.json")["profiles"]["beta"]
        calls = []

        def first_alive_then_unknown(pid, token):
            calls.append((pid, token))
            return "alive" if len(calls) == 1 else "unknown"

        monkeypatch.setattr(mi, "_process_liveness", first_alive_then_unknown)
        terminated = []
        monkeypatch.setattr(
            mi, "_terminate", lambda *args, **kwargs: terminated.append(args))
        assert mi._shutdown_profile(dict(profile), root, timeout=0.1) is False
        assert terminated == []
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["pid"] == sleeper.pid and saved["pid_token"] == token
        assert sleeper.poll() is None
    finally:
        _kill_quietly(sleeper)


def test_stop_queries_each_role_once_and_keeps_live_record(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    sleeper = _spawn_sleeper()
    try:
        token = mi._proc_start_token(sleeper.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "pid": sleeper.pid, "pid_token": token,
        }))
        calls = []

        def first_alive_then_failure(pid, token):
            calls.append((pid, token))
            return "alive" if len(calls) == 1 else "unknown"

        monkeypatch.setattr(mi, "_process_liveness", first_alive_then_failure)
        shutdowns = []
        monkeypatch.setattr(
            mi, "_shutdown_profile",
            lambda profile, r: shutdowns.append(profile["name"]) or True,
        )
        assert mi.main(["--root", str(root), "stop", "beta"]) == 0
        assert len(calls) == 1
        assert shutdowns == ["beta"]
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["pid"] == sleeper.pid and saved["pid_token"] == token
        assert sleeper.poll() is None
    finally:
        _kill_quietly(sleeper)


def test_shutdown_rechecks_shell_registered_after_snapshot(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    backend = _spawn_sleeper()
    shell = _spawn_sleeper()
    try:
        backend_token = mi._proc_start_token(backend.pid)
        shell_token = mi._proc_start_token(shell.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "pid": backend.pid, "pid_token": backend_token,
        }))
        snapshot = _read_json(root / "profiles.json")["profiles"]["beta"]
        original_terminate = mi._terminate

        def terminate_and_register(pid, token, *, group):
            original_terminate(pid, token, group=group)
            if pid == backend.pid:
                mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
                    "shell_pid": shell.pid, "shell_token": shell_token,
                }))

        monkeypatch.setattr(mi, "_terminate", terminate_and_register)
        assert mi._shutdown_profile(dict(snapshot), root) is False
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["shell_pid"] == shell.pid
        assert mi._alive(shell.pid, shell_token)
    finally:
        _kill_quietly(backend)
        _kill_quietly(shell)


def test_stale_stop_snapshot_does_not_mark_new_generation_stopping(tmp_path):
    root = tmp_path / "instances"
    old = _spawn_sleeper()
    new = _spawn_sleeper()
    try:
        old_token = mi._proc_start_token(old.pid)
        new_token = mi._proc_start_token(new.pid)
        mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
            "name": "beta", "role": "BETA", "build_id": "b1",
            "instance_id": "new", "pid": new.pid, "pid_token": new_token,
            "stopping": False,
        }}})
        stale = {
            "name": "beta", "role": "BETA", "build_id": "b1",
            "instance_id": "old", "pid": old.pid, "pid_token": old_token,
            "stopping": False,
        }
        assert mi._shutdown_profile(dict(stale), root) is False
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["instance_id"] == "new"
        assert saved["stopping"] is False
        assert saved["pid"] == new.pid
        assert mi._alive(new.pid, new_token)
        assert mi._alive(old.pid, old_token)
    finally:
        _kill_quietly(old)
        _kill_quietly(new)


def test_graceful_shutdown_requires_matching_health_identity(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        mi, "fetch_health",
        lambda port, timeout=2.0: {"service": "main", "instance_id": "other"},
    )
    monkeypatch.setattr(
        mi, "_post_json",
        lambda *args, **kwargs: calls.append((args, kwargs)) or (0, None),
    )
    profile = {
        "instance_id": "iid", "shutdown_token": "tok",
        "ports": {"MAIN_SERVER_PORT": 51001},
        "pid": os.getpid(), "pid_token": mi._proc_start_token(os.getpid()),
    }
    assert mi._graceful_backend_shutdown(profile, timeout=0.1) is False
    assert calls == []


def test_clear_helper_keeps_fields_of_newer_registration(tmp_path):
    root = tmp_path / "instances"
    snapshot = {
        "name": "beta", "instance_id": "gen-1", "shutdown_token": "tok-1",
        "pid": 111, "pid_token": "a", "owner_pid": 222, "owner_token": "b",
        "shell_pid": 333, "shell_token": "c", "stopping": True,
    }
    current = {
        "name": "beta", "instance_id": "gen-2", "shutdown_token": "tok-2",
        "pid": 444, "pid_token": "d", "owner_pid": 555, "owner_token": "e",
        "shell_pid": 666, "shell_token": "f", "stopping": False,
    }
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": current}})
    mi._clear_profile_process_fields(
        root, "beta", snapshot, {"owner", "backend", "shell"}, clear_instance=True,
    )
    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved == current


def test_failed_launch_cleanup_only_stops_own_generation(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
        "instance_id": "new-owner", "pid": 123, "pid_token": "tok",
    }))
    called = []
    monkeypatch.setattr(
        mi, "_shutdown_profile",
        lambda profile, r: called.append(profile.get("instance_id")) or True,
    )
    mi._cleanup_failed_launch(root, "beta", "old-failed")
    assert called == []
    mi._cleanup_failed_launch(root, "beta", "new-owner")
    assert called == ["new-owner"]


def test_init_force_invalid_source_does_not_stop_running_profile(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    running = _spawn_sleeper()
    try:
        token = mi._proc_start_token(running.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "pid": running.pid, "pid_token": token,
        }))
        with pytest.raises(SystemExit) as exc:
            mi.main(["--root", str(root), "init", "beta", "--role", "BETA",
                     "--from-data", str(tmp_path / "missing"), "--force"])
        assert "no config/characters.json" in str(exc.value)
        assert mi._alive(running.pid, token)
    finally:
        _kill_quietly(running)


# ── Review round 4: generation commit, remove/retry, rebuild recovery ───────

def test_remove_rejects_new_launch_after_stop(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    running = _spawn_sleeper()
    try:
        token = mi._proc_start_token(running.pid)
        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update(
            {"instance_id": "old", "pid": running.pid, "pid_token": token}))

        def fake_shutdown(profile, root, **kwargs):
            mi.update_manifest(root, lambda m: m["profiles"]["beta"].update(
                {"instance_id": "new", "pid": None, "pid_token": None}))
            return True

        monkeypatch.setattr(mi, "_shutdown_profile", fake_shutdown)
        with pytest.raises(SystemExit) as exc:
            mi.main(["--root", str(root), "remove", "beta", "--force"])
        assert "profile changed while removing" in str(exc.value)
        assert (root / "beta").exists()
    finally:
        _kill_quietly(running)


def test_remove_keeps_manifest_when_directory_removal_fails(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)

    def failing_rmtree(path, *args, **kwargs):
        target = Path(path)
        if target.exists():
            (target / "partial.txt").write_text("partial", encoding="utf-8")
        raise OSError("file in use")

    monkeypatch.setattr(mi.shutil, "rmtree", failing_rmtree)
    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(root), "remove", "beta"])
    assert "could not remove profile directory completely" in str(exc.value)
    assert "beta" in _read_json(root / "profiles.json")["profiles"]
    assert (root / "beta" / "partial.txt").is_file()
    assert mi._remove_journal_path(root, "beta").exists()


def test_commit_launch_ready_checks_generation(tmp_path):
    root = tmp_path / "instances"
    user_data = root / "beta" / "userdata"
    user_data.mkdir(parents=True)
    old_ports = mi.ports_for_base(49611)
    new_ports = mi.ports_for_base(49711)
    (user_data / "core_config.txt").write_text(json.dumps({
        "customPorts": old_ports, "marker": "keep",
    }), encoding="utf-8")
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "instance_id": "B", "ports": old_ports,
        "pid": 43210, "pid_token": "launcher-token",
        "user_data_dir": str(user_data),
    }}})

    assert mi._commit_launch_ready(
        root, "beta", "A", new_ports, observed_launcher_pid=43210,
    ) is None
    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved["ports"] == old_ports
    core = _read_json(user_data / "core_config.txt")
    assert core["customPorts"] == old_ports and core["marker"] == "keep"

    mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({"stopping": True}))
    assert mi._commit_launch_ready(
        root, "beta", "B", new_ports, observed_launcher_pid=43210,
    ) is None
    assert _read_json(root / "profiles.json")["profiles"]["beta"]["ports"] == old_ports
    mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({"stopping": False}))

    committed = mi._commit_launch_ready(
        root, "beta", "B", new_ports, observed_launcher_pid=43210,
    )
    assert committed is not None and committed["ports"] == new_ports
    assert _read_json(root / "profiles.json")["profiles"]["beta"]["ports"] == new_ports
    assert _read_json(user_data / "core_config.txt")["customPorts"] == new_ports
    assert _read_json(user_data / "port_config.json") == new_ports


def test_commit_launch_ready_rejects_previous_launcher_observation(tmp_path):
    root = tmp_path / "instances"
    user_data = root / "beta" / "userdata"
    user_data.mkdir(parents=True)
    old_ports = mi.ports_for_base(49611)
    new_ports = mi.ports_for_base(49711)
    (user_data / "core_config.txt").write_text(json.dumps({
        "customPorts": old_ports, "marker": "keep",
    }), encoding="utf-8")
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "instance_id": "B", "ports": old_ports,
        "pid": 222, "pid_token": "successor-token",
        "user_data_dir": str(user_data),
    }}})

    assert mi._commit_launch_ready(
        root, "beta", "B", new_ports, observed_launcher_pid=111,
    ) is None

    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved["ports"] == old_ports and saved["pid"] == 222
    core = _read_json(user_data / "core_config.txt")
    assert core["customPorts"] == old_ports and core["marker"] == "keep"
    journal = mi._port_handoff_journal_path(root, "beta")
    assert not journal.exists()


def test_commit_launch_ready_waits_bounded_for_unregistered_launcher(
    tmp_path, monkeypatch,
):
    root = tmp_path / "instances"
    user_data = root / "beta" / "userdata"
    user_data.mkdir(parents=True)
    old_ports = mi.ports_for_base(49611)
    new_ports = mi.ports_for_base(49711)
    (user_data / "core_config.txt").write_text(json.dumps({
        "customPorts": old_ports, "marker": "keep",
    }), encoding="utf-8")
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "instance_id": "B", "ports": old_ports,
        "owner_pid": 111, "owner_token": "owner-token", "pid": None,
        "user_data_dir": str(user_data),
    }}})
    monkeypatch.setattr(mi, "LAUNCHER_REGISTRATION_WAIT_S", 0.2)

    assert mi._commit_launch_ready(
        root, "beta", "B", new_ports,
        observed_launcher_pid=43210,
        expected_owner_pid=111, expected_owner_token="owner-token",
    ) is None

    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved["ports"] == old_ports and saved["pid"] is None
    core = _read_json(user_data / "core_config.txt")
    assert core["customPorts"] == old_ports and core["marker"] == "keep"
    assert not mi._port_handoff_journal_path(root, "beta").exists()


def test_commit_launch_ready_rejects_changed_owner_without_waiting(
    tmp_path, monkeypatch,
):
    root = tmp_path / "instances"
    user_data = root / "beta" / "userdata"
    user_data.mkdir(parents=True)
    old_ports = mi.ports_for_base(49611)
    new_ports = mi.ports_for_base(49711)
    (user_data / "core_config.txt").write_text(json.dumps({
        "customPorts": old_ports, "marker": "keep",
    }), encoding="utf-8")
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "instance_id": "B", "ports": old_ports,
        "owner_pid": 222, "owner_token": "other-owner", "pid": None,
        "user_data_dir": str(user_data),
    }}})
    from tests.fake_clock import patch_module_clock

    sleeps = []
    patch_module_clock(monkeypatch, mi, sleep=lambda delay: sleeps.append(delay))

    assert mi._commit_launch_ready(
        root, "beta", "B", new_ports,
        observed_launcher_pid=43210,
        expected_owner_pid=111, expected_owner_token="owner-token",
    ) is None
    assert sleeps == []

    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved["ports"] == old_ports and saved["pid"] is None
    core = _read_json(user_data / "core_config.txt")
    assert core["customPorts"] == old_ports and core["marker"] == "keep"
    assert not mi._port_handoff_journal_path(root, "beta").exists()


def test_recover_pending_rebuild_rolls_back_uncommitted_swap(tmp_path):
    root = tmp_path / "instances"
    target = root / "beta"
    target.mkdir(parents=True)
    (target / "old.txt").write_text("old", encoding="utf-8")
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "build_id": "old",
        "ports": mi.ports_for_base(49611),
    }}})
    backup = root / ".beta.old-123"
    os.replace(target, backup)
    staging = root / ".beta.staging-123"
    staging.mkdir()
    (staging / "new.txt").write_text("new", encoding="utf-8")
    os.replace(staging, target)
    journal = mi._rebuild_journal_path(root, "beta")
    mi.write_json(journal, {
        "name": "beta", "target": str(target), "staging": str(staging),
        "backup": str(backup), "old_existed": True, "old_build_id": "old",
        "new_entry": {"name": "beta", "build_id": "new"},
    })

    assert mi.main(["--root", str(root), "status"]) == 0
    assert (root / "beta" / "old.txt").read_text(encoding="utf-8") == "old"
    assert not (root / "beta" / "new.txt").exists()
    assert not backup.exists() and not journal.exists()
    assert _read_json(root / "profiles.json")["profiles"]["beta"]["build_id"] == "old"


def test_recover_pending_rebuild_finishes_committed_cleanup(tmp_path):
    root = tmp_path / "instances"
    target = root / "beta"
    target.mkdir(parents=True)
    (target / "new.txt").write_text("new", encoding="utf-8")
    backup = root / ".beta.old-456"
    backup.mkdir()
    (backup / "old.txt").write_text("old", encoding="utf-8")
    journal = mi._rebuild_journal_path(root, "beta")
    mi.write_json(journal, {
        "name": "beta", "target": str(target), "staging": str(root / ".beta.staging-456"),
        "backup": str(backup), "old_existed": True, "old_build_id": "old",
        "new_entry": {"name": "beta", "build_id": "new"},
    })
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "build_id": "new",
        "ports": mi.ports_for_base(49611),
    }}})

    assert mi.main(["--root", str(root), "status"]) == 0
    assert (root / "beta" / "new.txt").read_text(encoding="utf-8") == "new"
    assert not backup.exists() and not journal.exists()


def test_recover_pending_rebuild_discards_uncommitted_new_profile(tmp_path):
    root = tmp_path / "instances"
    target = root / "alpha"
    target.mkdir(parents=True)
    (target / "new.txt").write_text("new", encoding="utf-8")
    journal = mi._rebuild_journal_path(root, "alpha")
    mi.write_json(journal, {
        "name": "alpha", "target": str(target), "staging": str(root / ".alpha.staging-789"),
        "backup": None, "old_existed": False, "old_build_id": None,
        "new_entry": {"name": "alpha", "build_id": "new"},
    })
    mi.save_manifest(root, {"version": 1, "profiles": {}})

    assert mi.main(["--root", str(root), "status"]) == 0
    assert not target.exists()
    assert not journal.exists()


def test_recovery_rollback_failure_blocks_command_until_repaired(tmp_path, monkeypatch):
    root = tmp_path / "instances"
    target = root / "beta"
    target.mkdir(parents=True)
    (target / "new.txt").write_text("new", encoding="utf-8")
    backup = root / ".beta.old-1"
    backup.mkdir()
    (backup / "old.txt").write_text("old", encoding="utf-8")
    journal = mi._rebuild_journal_path(root, "beta")
    mi.write_json(journal, {
        "name": "beta", "target": str(target), "staging": str(root / ".beta.staging-1"),
        "backup": str(backup), "old_existed": True, "old_build_id": "old",
        "new_entry": {"name": "beta", "build_id": "new"},
    })
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "build_id": "old",
        "ports": mi.ports_for_base(49611),
    }}})
    original_replace = mi.os.replace

    def failing_replace(src, dst):
        if Path(src) == backup and Path(dst) == target:
            raise OSError("backup is busy")
        return original_replace(src, dst)

    monkeypatch.setattr(mi.os, "replace", failing_replace)
    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(root), "status"])
    assert "cannot recover interrupted rebuild" in str(exc.value)
    assert journal.exists() and backup.exists() and not target.exists()

    monkeypatch.setattr(mi.os, "replace", original_replace)
    assert mi.main(["--root", str(root), "status"]) == 0
    assert (root / "beta" / "old.txt").read_text(encoding="utf-8") == "old"
    assert not journal.exists() and not backup.exists()


def test_remove_rebuild_journal_only_deletes_own_build(tmp_path):
    root = tmp_path / "instances"
    root.mkdir()
    journal = mi._rebuild_journal_path(root, "beta")
    mi.write_json(journal, {
        "name": "beta", "staging": str(root / ".beta.staging-1-B"), "backup": None,
        "new_entry": {"name": "beta", "build_id": "B"},
    })
    mi._remove_rebuild_journal(root, "beta", "A")
    assert journal.exists()
    mi._remove_rebuild_journal(root, "beta", "B")
    assert not journal.exists()


# ── Review round 5: recovery blocking, manifest ownership, generation shell ──

def test_unreadable_rebuild_journal_blocks_command(tmp_path):
    root = tmp_path / "instances"
    root.mkdir()
    journal = mi._rebuild_journal_path(root, "beta")
    journal.write_text("{not json", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(root), "status"])
    assert "cannot read rebuild journal" in str(exc.value)
    assert journal.exists()


def test_recovery_committed_cleanup_failure_blocks_command(tmp_path, monkeypatch):
    root = tmp_path / "instances"
    target = root / "beta"
    target.mkdir(parents=True)
    backup = root / ".beta.old-9"
    backup.mkdir()
    (backup / "old.txt").write_text("old", encoding="utf-8")
    journal = mi._rebuild_journal_path(root, "beta")
    mi.write_json(journal, {
        "name": "beta", "target": str(target), "staging": str(root / ".beta.staging-9"),
        "backup": str(backup), "old_existed": True, "old_build_id": "old",
        "new_entry": {"name": "beta", "build_id": "new"},
    })
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "build_id": "new",
        "ports": mi.ports_for_base(49611),
    }}})

    def failing_rmtree(path, *args, **kwargs):
        raise OSError("backup is locked")

    monkeypatch.setattr(mi.shutil, "rmtree", failing_rmtree)
    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(root), "status"])
    assert "cannot clean up backup directory" in str(exc.value)
    assert journal.exists() and backup.exists()


def test_recovery_uncommitted_new_profile_cleanup_failure_blocks_command(tmp_path, monkeypatch):
    root = tmp_path / "instances"
    target = root / "alpha"
    target.mkdir(parents=True)
    (target / "new.txt").write_text("new", encoding="utf-8")
    journal = mi._rebuild_journal_path(root, "alpha")
    mi.write_json(journal, {
        "name": "alpha", "target": str(target), "staging": str(root / ".alpha.staging-1"),
        "backup": None, "old_existed": False, "old_build_id": None,
        "new_entry": {"name": "alpha", "build_id": "new"},
    })
    mi.save_manifest(root, {"version": 1, "profiles": {}})

    def failing_rmtree(path, *args, **kwargs):
        raise OSError("directory is locked")

    monkeypatch.setattr(mi.shutil, "rmtree", failing_rmtree)
    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(root), "status"])
    assert "cannot clean up uncommitted profile directory" in str(exc.value)
    assert journal.exists() and target.exists()


def test_recovery_does_not_resurrect_profile_removed_after_committed_rebuild(tmp_path):
    root = tmp_path / "instances"
    backup = root / ".beta.old-10"
    backup.mkdir(parents=True)
    (backup / "old.txt").write_text("old", encoding="utf-8")
    journal = mi._rebuild_journal_path(root, "beta")
    mi.write_json(journal, {
        "name": "beta", "target": str(root / "beta"),
        "staging": str(root / ".beta.staging-10"), "backup": str(backup),
        "old_existed": True, "old_build_id": "old",
        "new_entry": {"name": "beta", "build_id": "new"},
    })
    mi.save_manifest(root, {"version": 1, "profiles": {}})

    assert mi.main(["--root", str(root), "status"]) == 0
    assert not (root / "beta").exists()
    assert not backup.exists() and not journal.exists()


def test_remove_resolves_pending_journal_under_same_lock(tmp_path):
    root = tmp_path / "instances"
    target = root / "beta"
    target.mkdir(parents=True)
    (target / "new.txt").write_text("new", encoding="utf-8")
    backup = root / ".beta.old-11"
    backup.mkdir()
    (backup / "old.txt").write_text("old", encoding="utf-8")
    journal = mi._rebuild_journal_path(root, "beta")
    mi.write_json(journal, {
        "name": "beta", "target": str(target), "staging": str(root / ".beta.staging-11"),
        "backup": str(backup), "old_existed": True, "old_build_id": "old",
        "new_entry": {"name": "beta", "build_id": "new"},
    })
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "build_id": "new",
        "ports": mi.ports_for_base(49611),
    }}})

    assert mi.cmd_remove(SimpleNamespace(root=str(root), name="beta", force=False)) == 0
    assert not target.exists() and not backup.exists() and not journal.exists()
    assert "beta" not in _read_json(root / "profiles.json")["profiles"]
    mi._recover_pending_rebuilds(root)
    assert not target.exists()


def test_remove_rejects_concurrent_rebuild_with_empty_instance_id(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    _init_beta(root, source)
    original_views = mi._role_views
    triggered = {"done": False}

    def fake_views(profile):
        result = original_views(profile)
        if not triggered["done"]:
            triggered["done"] = True
            mi.update_manifest(root, lambda m: m["profiles"]["beta"].update(
                {"build_id": "new-build"}))
        return result

    monkeypatch.setattr(mi, "_role_views", fake_views)
    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(root), "remove", "beta"])
    assert "profile was rebuilt while removing" in str(exc.value)
    assert (root / "beta").exists()


def test_spawn_shell_checks_generation_and_records_under_lock(tmp_path, monkeypatch):
    root = tmp_path / "instances"
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "instance_id": "B",
    }}})
    calls = []
    real_popen = mi.subprocess.Popen

    def fake_popen(cmd, **kwargs):
        calls.append(cmd)
        return real_popen([sys.executable, "-c", "import time; time.sleep(120)"])

    monkeypatch.setattr(mi.subprocess, "Popen", fake_popen)
    shell = tmp_path / "shell.exe"
    shell.write_bytes(b"")
    assert mi._spawn_shell_for_generation(root, "beta", "A", shell, {}) is None
    assert calls == []

    mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({"stopping": True}))
    assert mi._spawn_shell_for_generation(root, "beta", "B", shell, {}) is None
    assert calls == []
    mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({"stopping": False}))

    sproc = mi._spawn_shell_for_generation(root, "beta", "B", shell, {})
    try:
        assert sproc is not None and len(calls) == 1
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["shell_pid"] == sproc.pid
        assert mi._alive(sproc.pid, saved["shell_token"])
    finally:
        _kill_quietly(sproc)


# ── Review round 6: init journal order, live-process rollback guard, removal journal ──

def test_init_resolves_pending_rebuild_journal_before_writing_its_own(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    target = root / "beta"
    target.mkdir(parents=True)
    (target / "new-marker.txt").write_text("new", encoding="utf-8")
    backup = root / ".beta.old-1-old"
    backup.mkdir()
    (backup / "old.txt").write_text("old", encoding="utf-8")
    journal = mi._rebuild_journal_path(root, "beta")
    mi.write_json(journal, {
        "name": "beta", "target": str(target),
        "staging": str(root / ".beta.staging-1-old"), "backup": str(backup),
        "old_existed": True, "old_build_id": "old",
        "new_entry": {"name": "beta", "build_id": "new"},
    })
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "build_id": "old",
        "ports": mi.ports_for_base(49611),
    }}})
    args = SimpleNamespace(
        root=str(root), name="beta", role="BETA", from_data=str(source),
        keep_roles=False, copy_assets=False, visit_persona=None,
        port_base=49611, electron_config=None, force=True, discard_memory=False,
    )
    assert mi.cmd_init(args) == 0
    assert not list(root.glob(".beta.old-*"))
    assert not list(root.glob(".beta.staging-*"))
    assert not journal.exists()
    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved["build_id"] != "old" and saved["role"] == "BETA"


def test_init_resolves_pending_remove_journal_under_lock(tmp_path):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    target = root / "beta"
    target.mkdir(parents=True)
    (target / "old-marker.txt").write_text("old", encoding="utf-8")
    journal = mi._remove_journal_path(root, "beta")
    mi.write_json(journal, {"name": "beta", "build_id": "old", "instance_id": None})
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "build_id": "old",
        "ports": mi.ports_for_base(49611),
    }}})
    args = SimpleNamespace(
        root=str(root), name="beta", role="BETA", from_data=str(source),
        keep_roles=False, copy_assets=False, visit_persona=None,
        port_base=49611, electron_config=None, force=True, discard_memory=False,
    )
    assert mi.cmd_init(args) == 0
    assert not journal.exists()
    assert not (root / "beta" / "old-marker.txt").exists()
    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved["build_id"] != "old" and saved["role"] == "BETA"


@pytest.mark.parametrize("with_token", [True, False])
def test_recovery_blocks_rollback_while_processes_alive(tmp_path, with_token):
    root = tmp_path / "instances"
    target = root / "beta"
    target.mkdir(parents=True)
    (target / "new.txt").write_text("new", encoding="utf-8")
    backup = root / ".beta.old-2-old"
    backup.mkdir()
    (backup / "old.txt").write_text("old", encoding="utf-8")
    journal = mi._rebuild_journal_path(root, "beta")
    mi.write_json(journal, {
        "name": "beta", "target": str(target),
        "staging": str(root / ".beta.staging-2-old"), "backup": str(backup),
        "old_existed": True, "old_build_id": "old",
        "new_entry": {"name": "beta", "build_id": "new"},
    })
    running = _spawn_sleeper()
    try:
        entry = {
            "name": "beta", "role": "BETA", "build_id": "old",
            "ports": mi.ports_for_base(49611), "pid": running.pid,
        }
        if with_token:
            entry["pid_token"] = mi._proc_start_token(running.pid)
        mi.save_manifest(root, {"version": 1, "profiles": {"beta": entry}})
        with pytest.raises(SystemExit) as exc:
            mi.main(["--root", str(root), "status"])
        assert ("still running" in str(exc.value)) if with_token else ("have no start token" in str(exc.value))
        assert (root / "beta" / "new.txt").is_file()
        assert backup.exists() and journal.exists()
        assert mi._alive(running.pid, entry.get("pid_token")) if with_token else True

        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update(
            {"pid": None, "pid_token": None}))
        assert mi.main(["--root", str(root), "status"]) == 0
        assert (root / "beta" / "old.txt").is_file()
        assert not (root / "beta" / "new.txt").exists()
        assert not backup.exists() and not journal.exists()
    finally:
        _kill_quietly(running)


def test_old_format_journal_without_profile_does_not_restore(tmp_path):
    root = tmp_path / "instances"
    backup = root / ".beta.old-3-old"
    backup.mkdir(parents=True)
    (backup / "old.txt").write_text("old", encoding="utf-8")
    journal = mi._rebuild_journal_path(root, "beta")
    mi.write_json(journal, {
        "name": "beta", "target": str(root / "beta"),
        "staging": str(root / ".beta.staging-3-old"), "backup": str(backup),
        "new_entry": {"name": "beta", "build_id": "new"},
    })
    mi.save_manifest(root, {"version": 1, "profiles": {}})
    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(root), "status"])
    assert "predates old-entry fields" in str(exc.value)
    assert backup.exists() and journal.exists()
    assert not (root / "beta").exists()


@pytest.mark.parametrize("target_exists", [True, False])
def test_pending_remove_journal_finishes_removal_on_next_command(tmp_path, target_exists):
    root = tmp_path / "instances"
    target = root / "beta"
    if target_exists:
        target.mkdir(parents=True)
        (target / "partial.txt").write_text("partial", encoding="utf-8")
    journal = mi._remove_journal_path(root, "beta")
    mi.write_json(journal, {"name": "beta", "build_id": "b1", "instance_id": None})
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "build_id": "b1",
        "ports": mi.ports_for_base(49611),
    }}})
    assert mi.main(["--root", str(root), "status"]) == 0
    assert not target.exists()
    assert not journal.exists()
    assert "beta" not in _read_json(root / "profiles.json")["profiles"]


def test_pending_remove_journal_blocks_launch_when_deletion_fails(tmp_path, monkeypatch):
    root = tmp_path / "instances"
    target = root / "beta"
    target.mkdir(parents=True)
    (target / "partial.txt").write_text("partial", encoding="utf-8")
    journal = mi._remove_journal_path(root, "beta")
    mi.write_json(journal, {"name": "beta", "build_id": "b1", "instance_id": None})
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "build_id": "b1",
        "ports": mi.ports_for_base(49611),
    }}})

    def failing_rmtree(path, *args, **kwargs):
        raise OSError("file is locked")

    monkeypatch.setattr(mi.shutil, "rmtree", failing_rmtree)
    with pytest.raises(SystemExit) as exc:
        mi.main(["--root", str(root), "launch", "beta"])
    assert "cannot finish pending removal" in str(exc.value)
    assert journal.exists() and target.exists()
    assert "beta" in _read_json(root / "profiles.json")["profiles"]


# ── Review round 7: init rollback check, stop bypass, launch/owner/remove race ──

def test_init_rollback_failure_keeps_journal_for_retry(tmp_path, monkeypatch):
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    prof_dir = root / "gamma"
    original_rmtree = mi.shutil.rmtree
    original_save = mi.save_manifest

    def selective_rmtree(path, *args, **kwargs):
        if Path(path) == prof_dir:
            raise OSError("profile dir is busy")
        return original_rmtree(path, *args, **kwargs)

    def failing_save_manifest(*args, **kwargs):
        raise OSError("manifest save failed")

    monkeypatch.setattr(mi.shutil, "rmtree", selective_rmtree)
    monkeypatch.setattr(mi, "save_manifest", failing_save_manifest)
    args = SimpleNamespace(
        root=str(root), name="gamma", role="BETA", from_data=str(source),
        keep_roles=False, copy_assets=False, visit_persona=None,
        port_base=49611, electron_config=None, force=False,
    )
    with pytest.raises(OSError) as exc:
        mi.cmd_init(args)
    assert "manifest save failed" in str(exc.value)
    journal = mi._rebuild_journal_path(root, "gamma")
    assert journal.exists() and prof_dir.exists()
    if (root / "profiles.json").exists():
        assert "gamma" not in _read_json(root / "profiles.json")["profiles"]

    monkeypatch.setattr(mi.shutil, "rmtree", original_rmtree)
    monkeypatch.setattr(mi, "save_manifest", original_save)
    assert mi.main(["--root", str(root), "status"]) == 0
    assert not prof_dir.exists() and not journal.exists()


def test_stop_is_allowed_when_rebuild_recovery_blocked_by_live_process(tmp_path):
    root = tmp_path / "instances"
    target = root / "beta"
    target.mkdir(parents=True)
    (target / "new.txt").write_text("new", encoding="utf-8")
    backup = root / ".beta.old-4-old"
    backup.mkdir()
    (backup / "old.txt").write_text("old", encoding="utf-8")
    journal = mi._rebuild_journal_path(root, "beta")
    mi.write_json(journal, {
        "name": "beta", "target": str(target),
        "staging": str(root / ".beta.staging-4-old"), "backup": str(backup),
        "old_existed": True, "old_build_id": "old",
        "new_entry": {"name": "beta", "build_id": "new"},
    })
    running = _spawn_sleeper()
    try:
        mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
            "name": "beta", "role": "BETA", "build_id": "old",
            "ports": mi.ports_for_base(49611),
            "pid": running.pid, "pid_token": mi._proc_start_token(running.pid),
        }}})
        assert mi.main(["--root", str(root), "stop", "beta"]) == 0
        assert running.wait(timeout=10) is not None
        # main() retries recovery after the successful stop.
        assert (root / "beta" / "old.txt").is_file()
        assert not (root / "beta" / "new.txt").exists()
        assert not backup.exists() and not journal.exists()
    finally:
        _kill_quietly(running)


def test_stop_is_allowed_when_remove_recovery_blocked_by_live_process(tmp_path):
    root = tmp_path / "instances"
    target = root / "beta"
    target.mkdir(parents=True)
    (target / "partial.txt").write_text("partial", encoding="utf-8")
    journal = mi._remove_journal_path(root, "beta")
    mi.write_json(journal, {"name": "beta", "build_id": "b1", "instance_id": None})
    running = _spawn_sleeper()
    try:
        mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
            "name": "beta", "role": "BETA", "build_id": "b1",
            "ports": mi.ports_for_base(49611),
            "pid": running.pid, "pid_token": mi._proc_start_token(running.pid),
        }}})
        assert mi.main(["--root", str(root), "stop", "beta"]) == 0
        assert running.wait(timeout=10) is not None
        assert not target.exists() and not journal.exists()
        assert "beta" not in _read_json(root / "profiles.json")["profiles"]
    finally:
        _kill_quietly(running)


def test_begin_launch_generation_refuses_pending_removal(tmp_path):
    root = tmp_path / "instances"
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "instance_id": None,
        "ports": mi.ports_for_base(49611),
    }}})
    journal = mi._remove_journal_path(root, "beta")
    mi.write_json(journal, {"name": "beta", "build_id": "b1", "instance_id": None})
    token = mi._proc_start_token(os.getpid())
    assert mi._begin_launch_generation(
        root, "beta", "new", expected_build_id=None, expected_instance_id=None,
        launch_pid=os.getpid(), launch_token=token,
    ) is False
    assert _read_json(root / "profiles.json")["profiles"]["beta"]["instance_id"] is None
    journal.unlink()
    assert mi._begin_launch_generation(
        root, "beta", "new", expected_build_id=None, expected_instance_id=None,
        launch_pid=os.getpid(), launch_token=token,
    ) is True
    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved["instance_id"] == "new" and saved["owner_pid"] is None
    assert saved["launch_pid"] == os.getpid() and saved["launch_token"] == token


def test_begin_launch_generation_refuses_active_reservation_and_live_processes(tmp_path):
    root = tmp_path / "instances"
    running = _spawn_sleeper()
    try:
        running_token = mi._proc_start_token(running.pid)
        mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
            "name": "beta", "role": "BETA", "build_id": "b1", "instance_id": "A",
            "launch_pid": running.pid, "launch_token": running_token,
        }}})
        own_token = mi._proc_start_token(os.getpid())
        assert mi._begin_launch_generation(
            root, "beta", "B", expected_build_id="b1", expected_instance_id="A",
            launch_pid=os.getpid(), launch_token=own_token,
        ) is False
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["instance_id"] == "A" and saved["launch_pid"] == running.pid

        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "launch_pid": None, "launch_token": None,
            "pid": running.pid, "pid_token": running_token,
        }))
        assert mi._begin_launch_generation(
            root, "beta", "B", expected_build_id="b1", expected_instance_id="A",
            launch_pid=os.getpid(), launch_token=own_token,
        ) is False
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["instance_id"] == "A" and saved["pid"] == running.pid

        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "pid": None, "pid_token": None,
        }))
        assert mi._begin_launch_generation(
            root, "beta", "B", expected_build_id="b1", expected_instance_id="stale",
            launch_pid=os.getpid(), launch_token=own_token,
        ) is False
        assert mi._begin_launch_generation(
            root, "beta", "B", expected_build_id="stale", expected_instance_id="A",
            launch_pid=os.getpid(), launch_token=own_token,
        ) is False
        assert mi._begin_launch_generation(
            root, "beta", "B", expected_build_id="b1", expected_instance_id="A",
            launch_pid=os.getpid(), launch_token=own_token,
        ) is True
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["instance_id"] == "B" and saved["launch_pid"] == os.getpid()
    finally:
        _kill_quietly(running)


def test_begin_launch_generation_replaces_dead_reservation(tmp_path):
    root = tmp_path / "instances"
    dead = _spawn_sleeper()
    dead_token = mi._proc_start_token(dead.pid)
    _kill_quietly(dead)
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "build_id": "b1", "instance_id": "A",
        "launch_pid": dead.pid, "launch_token": dead_token,
    }}})
    assert mi._begin_launch_generation(
        root, "beta", "B", expected_build_id="b1", expected_instance_id="A",
        launch_pid=os.getpid(), launch_token=mi._proc_start_token(os.getpid()),
    ) is True
    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert saved["instance_id"] == "B" and saved["launch_pid"] == os.getpid()


def test_owner_registration_requires_existing_generation(tmp_path):
    root = tmp_path / "instances"
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "instance_id": "B",
    }}})
    assert mi._owner_register(root, "beta", "A", {"pid": 1}) is False
    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert "pid" not in saved
    assert mi._owner_register(root, "beta", "B", {"pid": 2}) is True
    assert _read_json(root / "profiles.json")["profiles"]["beta"]["pid"] == 2
    mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({"stopping": True}))
    assert mi._owner_register(root, "beta", "B", {"pid": 3}) is False
    assert mi._owner_register_fallback(root, "beta", "B", {"pid": 4}) is False
    assert _read_json(root / "profiles.json")["profiles"]["beta"]["pid"] == 2


def test_owner_registration_rejects_pending_rebuild_or_remove_journal(tmp_path):
    root = tmp_path / "instances"
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "instance_id": "B",
    }}})
    rebuild = mi._rebuild_journal_path(root, "beta")
    mi.write_json(rebuild, {"name": "beta", "build_id": "b1"})
    assert mi._owner_register(root, "beta", "B", {"owner_pid": 1}) is False
    rebuild.unlink()
    remove = mi._remove_journal_path(root, "beta")
    mi.write_json(remove, {"name": "beta", "build_id": "b1", "instance_id": "B"})
    assert mi._owner_register(root, "beta", "B", {"owner_pid": 1}) is False
    remove.unlink()
    assert mi._owner_register(root, "beta", "B", {"owner_pid": 1}) is True
    assert _read_json(root / "profiles.json")["profiles"]["beta"]["owner_pid"] == 1


def test_fallback_owner_registration_checks_generation_and_live_owner(tmp_path):
    root = tmp_path / "instances"
    owner = _spawn_sleeper()
    try:
        owner_token = mi._proc_start_token(owner.pid)
        mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
            "name": "beta", "instance_id": "B",
            "owner_pid": owner.pid, "owner_token": owner_token,
        }}})
        assert mi._owner_register_fallback(
            root, "beta", "B", {"owner_pid": 2, "owner_token": "x"},
        ) is True
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["owner_pid"] == owner.pid and saved["owner_token"] == owner_token

        mi.update_manifest(root, lambda m: m["profiles"]["beta"].update({
            "owner_pid": None, "owner_token": None,
        }))
        assert mi._owner_register_fallback(
            root, "beta", "A", {"owner_pid": 2, "owner_token": "y"},
        ) is False
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved.get("owner_pid") is None

        rebuild = mi._rebuild_journal_path(root, "beta")
        mi.write_json(rebuild, {"name": "beta", "build_id": "b1"})
        assert mi._owner_register_fallback(
            root, "beta", "B", {"owner_pid": 2, "owner_token": "y"},
        ) is False
        rebuild.unlink()
        assert mi._owner_register_fallback(
            root, "beta", "B", {"owner_pid": 2, "owner_token": "y"},
        ) is True
        saved = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert saved["owner_pid"] == 2
    finally:
        _kill_quietly(owner)


def test_owner_does_not_launch_when_generation_mismatches(tmp_path):
    root = tmp_path / "instances"
    (tmp_path / "launcher.py").write_text(
        "import pathlib\npathlib.Path(__file__).with_name('runs.txt').write_text('ran')\n",
        encoding="utf-8",
    )
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "instance_id": "B",
        "ports": mi.ports_for_base(49611), "data_root": str(tmp_path / "data"),
        "runtime_dir": str(tmp_path / "runtime"), "user_data_dir": str(tmp_path / "userdata"),
    }}})
    code = (
        "import sys, pathlib, types\n"
        f"sys.path.insert(0, {str(SCRIPT.parent)!r})\n"
        "import multi_instance as mi\n"
        f"mi.REPO_ROOT = pathlib.Path({str(tmp_path)!r})\n"
        "args = types.SimpleNamespace(root="
        f"{str(root)!r}, name='beta', python=sys.executable, social_base=None, "
        "livekit_dev_url=None, allow_cloudsave=False, instance_id='A')\n"
        "raise SystemExit(mi.cmd_owner(args))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 1
    assert not (tmp_path / "runs.txt").exists()


def test_choose_port_base_exhaustion_raises(monkeypatch):
    monkeypatch.setattr(mi, "port_is_free", lambda port: False)
    with pytest.raises(SystemExit) as exc:
        mi.choose_port_base({"profiles": {}})
    assert "no free port block" in str(exc.value)


def test_init_staging_tree_is_private_before_copying_config(tmp_path, monkeypatch):
    if os.name != "posix":
        pytest.skip("POSIX file modes only")
    source = _make_source(tmp_path / "source-data")
    root = tmp_path / "instances"
    seen = []
    original_copy = mi._copy_private_file
    original_copyfileobj = mi.shutil.copyfileobj

    def spy_copy(src, dst):
        staging = next(p for p in dst.parents if p.name.startswith(".beta.staging-"))
        seen.append(("dir", staging.stat().st_mode & 0o777))
        original_copy(src, dst)
        seen.append(("file", dst.stat().st_mode & 0o777))

    def spy_copyfileobj(fsrc, fdst, *args, **kwargs):
        seen.append(("stream", os.fstat(fdst.fileno()).st_mode & 0o777))
        return original_copyfileobj(fsrc, fdst, *args, **kwargs)

    monkeypatch.setattr(mi, "_copy_private_file", spy_copy)
    monkeypatch.setattr(mi.shutil, "copyfileobj", spy_copyfileobj)
    _init_beta(root, source)
    assert ("dir", 0o700) in seen
    assert ("stream", 0o600) in seen
    saved = _read_json(root / "profiles.json")["profiles"]["beta"]
    assert Path(saved["data_root"]).parent.stat().st_mode & 0o777 == 0o700
    assert (Path(saved["data_root"]) / "config" / "core_config.json").stat().st_mode & 0o777 == 0o600


def test_manifest_permissions_are_private_on_posix(tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX file modes only")
    root = tmp_path / "instances"
    mi.save_manifest(root, {"version": 1, "profiles": {}})
    assert (root / "profiles.json").stat().st_mode & 0o777 == 0o600


def test_manifest_temp_is_born_0600_before_chmod_fallback(tmp_path, monkeypatch):
    if os.name != "posix":
        pytest.skip("POSIX file modes only")
    root = tmp_path / "instances"
    seen = []
    original_restrict = mi._restrict_file_permissions

    def check(path, mode):
        seen.append((Path(path).name, Path(path).stat().st_mode & 0o777))
        original_restrict(path, mode)

    monkeypatch.setattr(mi, "_restrict_file_permissions", check)
    old_umask = os.umask(0o022)
    try:
        mi.save_manifest(root, {"version": 1, "profiles": {}})
    finally:
        os.umask(old_umask)
    assert seen and seen[0][1] == 0o600
    assert (root / "profiles.json").stat().st_mode & 0o777 == 0o600


def test_owner_relaunch_carries_storage_layout_and_commits_new_ports(tmp_path):
    root = tmp_path / "instances"
    runtime = tmp_path / "runtime"
    userdata = tmp_path / "userdata"
    data_root = tmp_path / "data"
    moved = tmp_path / "moved-data"
    cloud = tmp_path / "cloudsave"
    (tmp_path / "launcher.py").write_text(
        "import http.server, json, os, pathlib, time\n"
        f"runtime = pathlib.Path({str(runtime)!r})\n"
        f"moved = {str(moved)!r}\n"
        f"cloud = {str(cloud)!r}\n"
        f"env_file = pathlib.Path({str(tmp_path / 'env.json')!r})\n"
        "runs = pathlib.Path(__file__).with_name('runs.txt')\n"
        "n = int(runs.read_text()) if runs.exists() else 0\n"
        "runs.write_text(str(n + 1))\n"
        "if n == 0:\n"
        f"    print('NEKO_EVENT ' + json.dumps({{'event': 'storage_migration_restart', "
        f"'payload': {{'relaunch': 'owner', 'layout': {{'selected_root': moved, "
        f"'anchor_root': {str(data_root)!r}, 'cloudsave_root': cloud}}}}}}), flush=True)\n"
        "    raise SystemExit(0)\n"
        "time.sleep(0.8)\n"
        "class Handler(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        if self.path != '/health':\n"
        "            self.send_response(404)\n"
        "            self.end_headers()\n"
        "            return\n"
        "        body = json.dumps({'service': 'main', 'instance_id': 'iid'}).encode()\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', 'application/json')\n"
        "        self.send_header('Content-Length', str(len(body)))\n"
        "        self.end_headers()\n"
        "        self.wfile.write(body)\n"
        "    def log_message(self, *args):\n"
        "        pass\n"
        "runtime.mkdir(parents=True, exist_ok=True)\n"
        "server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)\n"
        "port = server.server_address[1]\n"
        "record = {\n"
        "    'state': 'ready', 'instance_id': 'iid', 'pid': os.getpid(),\n"
        "    'parent_pid': os.getppid(),\n"
        "    'ports': {'MAIN_SERVER_PORT': port, 'MEMORY_SERVER_PORT': port + 1,\n"
        "              'TOOL_SERVER_PORT': port + 5},\n"
        "    'internal_ports': {'USER_PLUGIN_SERVER_PORT': port + 6},\n"
        "}\n"
        "(runtime / 'launcher.json').write_text(json.dumps(record), encoding='utf-8')\n"
        "env_file.write_text(json.dumps({\n"
        "    'NEKO_STORAGE_SELECTED_ROOT': os.environ.get('NEKO_STORAGE_SELECTED_ROOT'),\n"
        "    'NEKO_STORAGE_ANCHOR_ROOT': os.environ.get('NEKO_STORAGE_ANCHOR_ROOT'),\n"
        "    'NEKO_STORAGE_CLOUDSAVE_ROOT': os.environ.get('NEKO_STORAGE_CLOUDSAVE_ROOT'),\n"
        "}), encoding='utf-8')\n"
        "server.serve_forever()\n",
        encoding="utf-8",
    )
    old_ports = mi.ports_for_base(49611)
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "instance_id": "iid", "build_id": "b1",
        "ports": old_ports, "data_root": str(data_root),
        "storage_selected_root": str(data_root),
        "runtime_dir": str(runtime), "user_data_dir": str(userdata),
    }}})
    code = (
        "import os, sys, pathlib, types\n"
        "os.environ['NEKO_OWNER_RELAUNCH_READY_TIMEOUT'] = '0.3'\n"
        f"sys.path.insert(0, {str(SCRIPT.parent)!r})\n"
        "import multi_instance as mi\n"
        f"mi.REPO_ROOT = pathlib.Path({str(tmp_path)!r})\n"
        "args = types.SimpleNamespace(root="
        f"{str(root)!r}, name='beta', python=sys.executable, social_base=None, "
        "livekit_dev_url=None, allow_cloudsave=False, instance_id='iid', shutdown_token='tok')\n"
        "raise SystemExit(mi.cmd_owner(args))\n"
    )
    owner = subprocess.Popen([sys.executable, "-c", code])
    try:
        def relaunched():
            if not (runtime / "launcher.json").is_file() or not (tmp_path / "env.json").is_file():
                return False
            current = _read_json(root / "profiles.json")["profiles"]["beta"]
            return (
                current.get("storage_selected_root") == str(moved.resolve())
                and current["ports"]["MAIN_SERVER_PORT"] != old_ports["MAIN_SERVER_PORT"]
                and (userdata / "core_config.txt").is_file()
            )

        assert _wait_for(relaunched, timeout=25)
        current = _read_json(root / "profiles.json")["profiles"]["beta"]
        env_info = _read_json(tmp_path / "env.json")
        assert env_info["NEKO_STORAGE_SELECTED_ROOT"] == str(moved.resolve())
        assert env_info["NEKO_STORAGE_ANCHOR_ROOT"] == str(data_root)
        assert env_info["NEKO_STORAGE_CLOUDSAVE_ROOT"] == str(cloud)
        core = _read_json(userdata / "core_config.txt")
        assert core["customPorts"]["MAIN_SERVER_PORT"] == current["ports"]["MAIN_SERVER_PORT"]
        assert core["apiBaseUrl"] == f"http://localhost:{current['ports']['MAIN_SERVER_PORT']}/"
        assert _read_json(userdata / "port_config.json") == current["ports"]
        assert mi._shutdown_profile(dict(current), root) is True
        assert owner.wait(timeout=10) is not None
    finally:
        _kill_quietly(owner)
        current = _read_json(root / "profiles.json")["profiles"]["beta"]
        if current.get("pid"):
            token = mi._proc_start_token(current["pid"])
            if token:
                mi._terminate(current["pid"], token, group=False)


def test_owner_relaunches_on_delegation_event_even_with_normal_root_state(tmp_path):
    root = tmp_path / "instances"
    data_root = tmp_path / "data"
    (tmp_path / "launcher.py").write_text(
        "import json, os, pathlib, time\n"
        "runs = pathlib.Path(__file__).with_name('runs.txt')\n"
        "n = int(runs.read_text()) if runs.exists() else 0\n"
        "runs.write_text(str(n + 1))\n"
        "if n == 0:\n"
        "    time.sleep(1.0)\n"
        "    state = pathlib.Path(os.environ['NEKO_STORAGE_SELECTED_ROOT']) / 'state'\n"
        "    state.mkdir(parents=True, exist_ok=True)\n"
        "    (state / 'root_state.json').write_text(json.dumps({\n"
        "        'mode': 'normal',\n"
        "        'last_migration_result': 'completed:test',\n"
        "    }), encoding='utf-8')\n"
        "    print('NEKO_EVENT ' + json.dumps({\n"
        "        'event': 'storage_migration_restart',\n"
        "        'payload': {'relaunch': 'owner'},\n"
        "    }), flush=True)\n"
        "    raise SystemExit(0)\n"
        "time.sleep(120)\n",
        encoding="utf-8",
    )
    mi.save_manifest(root, {"version": 1, "profiles": {"beta": {
        "name": "beta", "role": "BETA", "instance_id": "iid",
        "ports": mi.ports_for_base(49611),
        "data_root": str(data_root), "runtime_dir": str(tmp_path / "runtime"),
        "user_data_dir": str(tmp_path / "userdata"),
    }}})
    code = (
        "import sys, pathlib, types\n"
        f"sys.path.insert(0, {str(SCRIPT.parent)!r})\n"
        "import multi_instance as mi\n"
        f"mi.REPO_ROOT = pathlib.Path({str(tmp_path)!r})\n"
        "args = types.SimpleNamespace(root="
        f"{str(root)!r}, name='beta', python=sys.executable, social_base=None, "
        "livekit_dev_url=None, allow_cloudsave=False, instance_id='iid')\n"
        "raise SystemExit(mi.cmd_owner(args))\n"
    )
    owner = subprocess.Popen([sys.executable, "-c", code])
    runs = tmp_path / "runs.txt"
    first_pid = None
    try:
        assert _wait_for(
            lambda: runs.is_file() and runs.read_text() == "1"
            and bool(_read_json(root / "profiles.json")["profiles"]["beta"].get("pid_token")),
            timeout=15,
        )
        first = _read_json(root / "profiles.json")["profiles"]["beta"]
        first_pid = first["pid"]

        def second_ready():
            if not runs.is_file() or runs.read_text() != "2":
                return False
            current = _read_json(root / "profiles.json")["profiles"]["beta"]
            return (current.get("pid") != first_pid
                    and mi._alive(current.get("pid"), current.get("pid_token")))

        assert _wait_for(second_ready, timeout=15)
        second = _read_json(root / "profiles.json")["profiles"]["beta"]
        assert mi._shutdown_profile(dict(second), root) is True
        assert owner.wait(timeout=10) is not None
    finally:
        _kill_quietly(owner)
        current = _read_json(root / "profiles.json")["profiles"]["beta"]
        if current.get("pid"):
            token = mi._proc_start_token(current["pid"])
            if token:
                mi._terminate(current["pid"], token, group=False)
        if first_pid:
            token = mi._proc_start_token(first_pid)
            if token:
                mi._terminate(first_pid, token, group=False)
