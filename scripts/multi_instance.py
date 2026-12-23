#!/usr/bin/env python3
# -*- coding: utf-8 -*-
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

"""Run several N.E.K.O instances (one per character) on the same machine.

This is the companion tool for the ``feat/multi-instance-local-visit`` work:

* each **profile** is a complete, isolated N.E.K.O runtime: its own data root
  (``data/`` -> config, memory, plugins, ...), runtime state / single-instance
  lock directory (``runtime/``), Electron user-data directory (``userdata/``)
  and a block of four server ports;
* a profile is initialised from an existing data root (normally your everyday
  N.E.K.O data root) and trimmed to **one character** (``当前猫娘``), so the
  per-role windows stay independent and the instance loads only that role;
* the tool can start the backend for a profile (source install: ``.venv``
  python + ``launcher.py``; a packaged install can be driven the same way via
  ``--python`` / an external launcher), optionally start the desktop shell for
  it (``--shell``), and stop it again.

A ready storage policy is written for new profiles. Without
``state/storage_policy.json`` (``first_run_completed: true``) a fresh data
root starts in ``limited-mode`` waiting for the storage-location selection.

Typical use::

    # one isolated profile per character, sharing the everyday config
    uv run python scripts/multi_instance.py init momo --role MOMO
    uv run python scripts/multi_instance.py init yui  --role YUI
    # start both backends (first one waits until its HTTP API answers)
    uv run python scripts/multi_instance.py launch momo --open-browser
    uv run python scripts/multi_instance.py launch yui  --open-browser
    # or start N profiles + the desktop shell for each (source installs where
    # the shell attaches to an already running backend)
    uv run python scripts/multi_instance.py launch-all --shell "C:\\path\\to\\N.E.K.O.exe"

See ``scripts/multi_instance.md`` for the local-visit walkthrough and design
notes. The manifest lives in ``<root>/profiles.json``; nothing here touches
the default N.E.K.O data root except reading config from it on ``init``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "N.E.K.O"
MANIFEST_NAME = "profiles.json"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
BASE_PORT = 49111
PORT_STRIDE = 100
PORT_KEYS = ("MAIN_SERVER_PORT", "MEMORY_SERVER_PORT", "TOOL_SERVER_PORT", "USER_PLUGIN_SERVER_PORT")
PORT_DELTAS = {"MAIN_SERVER_PORT": 0, "MEMORY_SERVER_PORT": 1, "TOOL_SERVER_PORT": 4, "USER_PLUGIN_SERVER_PORT": 5}
CONFIG_FILES = ("characters.json", "core_config.json", "user_preferences.json", "voice_storage.json")
ASSET_DIRS = ("live2d", "vrm", "mmd", "pngtuber", "character_cards", "card_faces", "avatar_tools")


# ── Platform paths ───────────────────────────────────────────────────────────

def default_root() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "N.E.K.O-instances"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "N.E.K.O-instances"
    return Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "N.E.K.O-instances"


def default_data_root() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / APP_NAME


def default_electron_config() -> Path | None:
    """The everyday Electron ``core_config.txt`` (used as a template)."""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        p = Path(base) / APP_NAME / "core_config.txt"
    elif sys.platform == "darwin":
        p = Path.home() / "Library" / "Application Support" / APP_NAME / "core_config.txt"
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")
        p = Path(base) / APP_NAME / "core_config.txt"
    return p if p.is_file() else None


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── Manifest ─────────────────────────────────────────────────────────────────

def load_manifest(root: Path) -> dict[str, Any]:
    path = root / MANIFEST_NAME
    if not path.is_file():
        return {"version": 1, "profiles": {}}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("profiles"), dict):
        raise SystemExit(f"{path}: unexpected manifest shape")
    return data


def save_manifest(root: Path, data: dict[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    path = root / MANIFEST_NAME
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


# ── Ports / processes ────────────────────────────────────────────────────────

def port_is_free(port: int) -> bool:
    for family, addr in ((socket.AF_INET, "127.0.0.1"),):
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            if sock.connect_ex((addr, port)) == 0:
                return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
            return True
    except OSError:
        return False


def choose_port_base(manifest: dict[str, Any]) -> int:
    used = {int(p.get("port_base", BASE_PORT)) for p in manifest["profiles"].values()}
    base = BASE_PORT
    while True:
        if base not in used and all(port_is_free(base + d) for d in (0, 1, 4)):
            return base
        base += PORT_STRIDE


def ports_for_base(base: int) -> dict[str, int]:
    return {key: base + PORT_DELTAS[key] for key in PORT_KEYS}


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in out.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def kill_tree(pid: int) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        import signal
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
            time.sleep(1.0)
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except OSError:
            pass


def http_get_json(url: str, timeout: float = 2.0) -> Any | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None


def wait_backend(port: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    url = f"http://127.0.0.1:{port}/api/config/page_config"
    while time.monotonic() < deadline:
        if http_get_json(url) is not None:
            return True
        time.sleep(1.0)
    return False


# ── Profile initialisation ───────────────────────────────────────────────────

def _pick_role(chars: dict[str, Any], role: str, keep_roles: bool, *, mutate: bool) -> dict[str, Any]:
    nekos = chars.get("猫娘")
    if not isinstance(nekos, dict) or not nekos:
        raise SystemExit("characters.json has no 猫娘 entries")
    if role not in nekos:
        raise SystemExit(f"role {role!r} not found; available: {', '.join(nekos)}")
    if not mutate:
        return chars
    if not keep_roles:
        chars["猫娘"] = {role: nekos[role]}
    chars["当前猫娘"] = role
    return chars


def cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    if not NAME_RE.fullmatch(args.name):
        raise SystemExit("profile name must be 1-32 chars of [A-Za-z0-9_-]")
    manifest = load_manifest(root)
    if args.name in manifest["profiles"] and not args.force:
        raise SystemExit(f"profile {args.name!r} already exists (use --force to rebuild)")
    source = Path(args.from_data).resolve() if args.from_data else default_data_root()
    chars_path = source / "config" / "characters.json"
    if not chars_path.is_file():
        raise SystemExit(f"source data root has no config/characters.json: {source}")
    chars = _pick_role(read_json(chars_path), args.role, args.keep_roles, mutate=True)

    prof_dir = root / args.name
    if prof_dir.exists():
        shutil.rmtree(prof_dir)
    data_root = prof_dir / "data"
    runtime_dir = prof_dir / "runtime"
    user_data = prof_dir / "userdata"
    for d in (data_root / "config", data_root / "state", runtime_dir, user_data):
        d.mkdir(parents=True, exist_ok=True)

    # Config files: copy the ones that exist. Memory is intentionally not
    # copied: each character keeps its own history from now on.
    for name in CONFIG_FILES:
        src = source / "config" / name
        if src.is_file() and name != "characters.json":
            shutil.copy2(src, data_root / "config" / name)
    write_json(data_root / "config" / "characters.json", chars)

    if args.copy_assets:
        for name in ASSET_DIRS:
            src = source / name
            if src.is_dir():
                shutil.copytree(src, data_root / name, dirs_exist_ok=True)

    # A ready storage policy: without it the first launch waits for the
    # storage-location selection (limited mode, 409 storage_startup_blocked).
    write_json(data_root / "state" / "storage_policy.json", {
        "version": 1,
        "anchor_root": str(data_root),
        "selected_root": str(data_root),
        "selection_source": "default",
        "cloudsave_strategy": "fixed_anchor",
        "first_run_completed": True,
        "updated_at": utc_now(),
    })

    # Optional visit persona (reviewed) so a local visit can start immediately.
    uid = None
    reserved = (chars["猫娘"][args.role] or {}).get("_reserved") if not args.keep_roles else None
    if isinstance(reserved, dict):
        uid = str(reserved.get("character_uid") or "") or None
    if args.visit_persona and uid:
        zero = "0" * 64
        write_json(data_root / "config" / "visit_persona" / f"{uid}.json", {
            "text": args.visit_persona,
            "source_card_hash": zero,
            "generated_at": time.time(),
            "edited": True,
            "reviewed": True,
            "private_sections": [],
            "scan_card_hash": zero,
            "scan_complete": True,
        })

    base = args.port_base or choose_port_base(manifest)
    ports = ports_for_base(base)

    # Electron-facing config for this profile (the shell reads userData's
    # core_config.txt; customPorts makes it find our backend instead of
    # spawning/attaching to the default one).
    template: dict[str, Any] = {}
    tpl_path = Path(args.electron_config).resolve() if args.electron_config else default_electron_config()
    if tpl_path and tpl_path.is_file():
        try:
            loaded = read_json(tpl_path)
            if isinstance(loaded, dict):
                template = loaded
        except ValueError:
            template = {}
    template["customPorts"] = ports
    template["customUrls"] = None
    template["apiBaseUrl"] = f"http://localhost:{ports['MAIN_SERVER_PORT']}/"
    write_json(user_data / "core_config.txt", template)
    write_json(user_data / "port_config.json", ports)

    manifest["profiles"][args.name] = {
        "name": args.name,
        "role": args.role,
        "character_uid": uid,
        "port_base": base,
        "ports": ports,
        "data_root": str(data_root),
        "runtime_dir": str(runtime_dir),
        "user_data_dir": str(user_data),
        "pid": None,
        "created_at": utc_now(),
        "source_data_root": str(source),
    }
    save_manifest(root, manifest)
    print(f"profile {args.name!r}: role={args.role} uid={uid or '-'}")
    print(f"  data     : {data_root}")
    print(f"  runtime  : {runtime_dir}")
    print(f"  electron : {user_data}")
    print(f"  ports    : main={ports['MAIN_SERVER_PORT']} memory={ports['MEMORY_SERVER_PORT']} "
          f"tool={ports['TOOL_SERVER_PORT']} plugin={ports['USER_PLUGIN_SERVER_PORT']}")
    return 0


# ── Launch / stop ────────────────────────────────────────────────────────────

def _backend_python(explicit: str | None) -> str:
    if explicit:
        return explicit
    candidates = [
        REPO_ROOT / ".venv" / "Scripts" / "python.exe",
        REPO_ROOT / ".venv" / "bin" / "python",
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    return sys.executable


def _profile_env(profile: dict[str, Any], *, social_base: str | None, livekit_dev_url: str | None,
                 allow_cloudsave: bool) -> dict[str, str]:
    env = os.environ.copy()
    for key, value in profile["ports"].items():
        env[f"NEKO_{key}"] = str(value)
    env["NEKO_STORAGE_SELECTED_ROOT"] = profile["data_root"]
    env["NEKO_STORAGE_ANCHOR_ROOT"] = profile["data_root"]
    env["NEKO_RUNTIME_STATE_DIR"] = profile["runtime_dir"]
    env["NEKO_USER_DATA_DIR"] = profile["user_data_dir"]
    env["PYTHONUTF8"] = "1"
    env.pop("NEKO_BEHIND_PROXY", None)
    env.pop("NEKO_MERGED", None)
    if allow_cloudsave:
        env.pop("NEKO_CLOUDSAVE_DISABLED", None)
    else:
        env["NEKO_CLOUDSAVE_DISABLED"] = "1"
    env["NEKO_DO_NOT_TRACK"] = "1"
    if social_base:
        env["NEKO_SOCIAL_BASE_URL"] = social_base
    if livekit_dev_url:
        env["NEKO_VISIT_DEV_LIVEKIT_URL"] = livekit_dev_url
    return env


def cmd_launch(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    manifest = load_manifest(root)
    names = list(manifest["profiles"]) if args.name == "all" else [args.name]
    if not names:
        raise SystemExit("no profiles; run `init` first")
    rc = 0
    for name in names:
        profile = manifest["profiles"].get(name)
        if not profile:
            print(f"unknown profile: {name}", file=sys.stderr)
            rc = 1
            continue
        if pid_alive(profile.get("pid")) and not args.force:
            print(f"{name}: already running (pid {profile['pid']}); use --force to restart")
            continue
        if pid_alive(profile.get("pid")):
            kill_tree(int(profile["pid"]))
            time.sleep(2.0)
        env = _profile_env(profile, social_base=args.social_base, livekit_dev_url=args.livekit_dev_url,
                           allow_cloudsave=args.allow_cloudsave)
        log_dir = root / name / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        out = open(log_dir / "launcher.out.log", "a", encoding="utf-8")
        err = open(log_dir / "launcher.err.log", "a", encoding="utf-8")
        kwargs: dict[str, Any] = {"cwd": str(REPO_ROOT), "env": env, "stdout": out, "stderr": err, "stdin": subprocess.DEVNULL}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen([_backend_python(args.python), "launcher.py"], **kwargs)
        out.close()
        err.close()
        profile["pid"] = proc.pid
        save_manifest(root, manifest)
        print(f"{name}: launcher pid={proc.pid}, waiting for http://127.0.0.1:{profile['ports']['MAIN_SERVER_PORT']} ...", flush=True)
        if not wait_backend(profile["ports"]["MAIN_SERVER_PORT"], args.wait):
            print(f"{name}: backend did NOT become ready within {args.wait}s (see {log_dir})", file=sys.stderr)
            rc = 1
            continue
        print(f"{name}: backend ready (role={profile['role']})")
        url = f"http://127.0.0.1:{profile['ports']['MAIN_SERVER_PORT']}/"
        if args.shell:
            shell_env = os.environ.copy()
            shell_env["NEKO_USER_DATA_DIR"] = profile["user_data_dir"]
            shell_env.pop("NEKO_BEHIND_PROXY", None)
            sproc = subprocess.Popen([args.shell], cwd=str(Path(args.shell).resolve().parent), env=shell_env)
            profile["shell_pid"] = sproc.pid
            save_manifest(root, manifest)
            print(f"{name}: shell pid={sproc.pid} (attaches to the backend on port {profile['ports']['MAIN_SERVER_PORT']})")
        elif args.open_browser and not args.no_browser:
            webbrowser.open(url)
            print(f"{name}: opened {url}")
        else:
            print(f"{name}: open {url} in a browser")
    return rc


def cmd_stop(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    manifest = load_manifest(root)
    names = list(manifest["profiles"]) if args.name == "all" else [args.name]
    for name in names:
        profile = manifest["profiles"].get(name)
        if not profile:
            print(f"unknown profile: {name}", file=sys.stderr)
            continue
        shell_pid = profile.get("shell_pid")
        if shell_pid and pid_alive(int(shell_pid)):
            kill_tree(int(shell_pid))
            print(f"{name}: stopped shell pid {shell_pid}")
        profile["shell_pid"] = None
        pid = profile.get("pid")
        if pid and pid_alive(int(pid)):
            kill_tree(int(pid))
            print(f"{name}: stopped pid {pid}")
        else:
            print(f"{name}: not running")
        profile["pid"] = None
    save_manifest(root, manifest)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    manifest = load_manifest(root)
    if not manifest["profiles"]:
        print("no profiles")
        return 0
    for name, profile in manifest["profiles"].items():
        alive = pid_alive(profile.get("pid"))
        port = profile["ports"]["MAIN_SERVER_PORT"]
        up = http_get_json(f"http://127.0.0.1:{port}/api/characters/current_catgirl") is not None
        state = "running" if alive and up else ("starting" if alive else "stopped")
        print(f"{name:12} role={profile['role']:8} main={port} {state} pid={profile.get('pid') or '-'}")
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    manifest = load_manifest(root)
    profile = manifest["profiles"].get(args.name)
    if not profile:
        raise SystemExit(f"unknown profile: {args.name}")
    if pid_alive(profile.get("pid")):
        if not args.force:
            raise SystemExit("profile is running; stop it first or pass --force")
        kill_tree(int(profile["pid"]))
    shutil.rmtree(root / args.name, ignore_errors=True)
    manifest["profiles"].pop(args.name, None)
    save_manifest(root, manifest)
    print(f"removed profile {args.name}")
    return 0


# ── CLI ──────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run multiple isolated N.E.K.O instances (one per character).")
    parser.add_argument("--root", default=str(default_root()), help=f"profiles root (default {default_root()})")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="create an isolated profile for one character")
    p_init.add_argument("name")
    p_init.add_argument("--role", required=True, help="character name from 猫娘")
    p_init.add_argument("--from-data", default=None, help="source data root (default: the everyday N.E.K.O data root)")
    p_init.add_argument("--keep-roles", action="store_true", help="do not trim 猫娘 to the single role")
    p_init.add_argument("--copy-assets", action="store_true", help="copy live2d/vrm/mmd/pngtuber/character_cards/... from the source")
    p_init.add_argument("--visit-persona", default=None, help="write a reviewed visit persona with this text (needs character_uid)")
    p_init.add_argument("--port-base", type=int, default=None, help="first port of the block (default: next free at 49111+100n)")
    p_init.add_argument("--electron-config", default=None, help="core_config.txt template for the shell's userData")
    p_init.add_argument("--force", action="store_true", help="rebuild the profile directory")
    p_init.set_defaults(func=cmd_init)

    p_launch = sub.add_parser("launch", help="launch one profile (or `all`)")
    p_launch.add_argument("name", help="profile name, or `all`")
    p_launch.add_argument("--python", default=None, help="python executable for the backend (default: .venv python)")
    p_launch.add_argument("--wait", type=float, default=120.0, help="seconds to wait for the backend API")
    p_launch.add_argument("--shell", default=None, help="desktop shell executable to start for this profile (N.E.K.O.exe)")
    p_launch.add_argument("--open-browser", action="store_true", help="open the profile URL in the browser (no --shell)")
    p_launch.add_argument("--no-browser", action="store_true", help=argparse.SUPPRESS)
    p_launch.add_argument("--force", action="store_true", help="restart if the recorded pid is alive")
    p_launch.add_argument("--social-base", default=None, help="NEKO_SOCIAL_BASE_URL (e.g. local Visit Servers)")
    p_launch.add_argument("--livekit-dev-url", default=None, help="NEKO_VISIT_DEV_LIVEKIT_URL (e.g. ws://127.0.0.1:7880)")
    p_launch.add_argument("--allow-cloudsave", action="store_true", help="do not set NEKO_CLOUDSave_DISABLED for this profile")
    p_launch.set_defaults(func=cmd_launch)

    p_stop = sub.add_parser("stop", help="stop one profile (or `all`)")
    p_stop.add_argument("name", help="profile name, or `all`")
    p_stop.set_defaults(func=cmd_stop)

    p_status = sub.add_parser("status", help="show profile state")
    p_status.set_defaults(func=cmd_status)

    p_remove = sub.add_parser("remove", help="delete a profile directory")
    p_remove.add_argument("name")
    p_remove.add_argument("--force", action="store_true")
    p_remove.set_defaults(func=cmd_remove)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
