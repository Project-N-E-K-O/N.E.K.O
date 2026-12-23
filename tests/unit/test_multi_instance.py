# -*- coding: utf-8 -*-
"""Tests for scripts/multi_instance.py (profile creation / manifest / cleanup)."""

from __future__ import annotations

import importlib.util
import json
import sys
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
