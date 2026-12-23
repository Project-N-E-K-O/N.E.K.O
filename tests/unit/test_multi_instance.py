# -*- coding: utf-8 -*-
"""Tests for scripts/multi_instance.py (profile creation / manifest / cleanup)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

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
            {"shell_pid": shell.pid, "shell_token": token}))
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
