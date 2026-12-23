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
* the tool can start a profile (a small long-lived *owner* process keeps
  ``launcher.py`` as its child — the runtime never outlives its parent — and
  the command returns once the HTTP API answers), optionally start the desktop
  shell for it (``--shell``), and stop it again.

A ready storage policy is written for new profiles. Without
``state/storage_policy.json`` (``first_run_completed: true``) a fresh data
root starts in ``limited-mode`` waiting for the storage-location selection.

Typical use::

    # one isolated profile per character, sharing the everyday config
    uv run python scripts/multi_instance.py init momo --role MOMO
    uv run python scripts/multi_instance.py init yui  --role YUI
    # start both (first one waits until its HTTP API answers)
    uv run python scripts/multi_instance.py launch momo --open-browser
    uv run python scripts/multi_instance.py launch yui  --open-browser
    # or start N profiles + the desktop shell for each (source installs where
    # the shell attaches to an already running backend)
    uv run python scripts/multi_instance.py launch all --shell "C:\\path\\to\\N.E.K.O.exe"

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
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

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
PROCESS_FIELDS = (("owner_pid", "owner_token"), ("pid", "pid_token"), ("shell_pid", "shell_token"))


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
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


@contextmanager
def _manifest_lock(root: Path) -> Iterator[None]:
    """Cross-process lock around every read-modify-write of the manifest."""
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / (MANIFEST_NAME + ".lock")
    fh = open(lock_path, "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"\0")
                fh.flush()
            deadline = time.monotonic() + 20.0
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise SystemExit(f"timed out waiting for manifest lock: {lock_path}")
                    time.sleep(0.05)
            try:
                yield
            finally:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


def update_manifest(root: Path, mutate: Callable[[dict[str, Any]], Any]) -> Any:
    """Locked read → mutate → write. Never keep the dict across a wait."""
    with _manifest_lock(root):
        manifest = load_manifest(root)
        result = mutate(manifest)
        save_manifest(root, manifest)
        return result


def _update_profile_fields(manifest: dict[str, Any], name: str, fields: dict[str, Any]) -> bool:
    profile = manifest["profiles"].get(name)
    if profile is None:
        return False
    profile.update(fields)
    return True


def read_json(path: Path) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


# ── Processes ────────────────────────────────────────────────────────────────

def _proc_start_token(pid: Any) -> str | None:
    """A value identifying *this incarnation* of ``pid`` (process creation time).

    ``None`` means the process does not exist (or is a zombie).  An integer
    pid alone is not an identity: the OS may reuse it after the process exits,
    so every signal is guarded by a token stored when the process was started.
    """
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return None
    if pid_i <= 0:
        return None
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k32.GetExitCodeProcess.restype = wintypes.BOOL
            k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
            k32.GetProcessTimes.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            handle = k32.OpenProcess(0x1000, False, pid_i)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return None
            try:
                code = wintypes.DWORD()
                if not k32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
                    return None  # not STILL_ACTIVE
                creation = wintypes.FILETIME()
                exit_time = wintypes.FILETIME()
                kernel = wintypes.FILETIME()
                user = wintypes.FILETIME()
                if not k32.GetProcessTimes(
                    handle, ctypes.byref(creation), ctypes.byref(exit_time),
                    ctypes.byref(kernel), ctypes.byref(user),
                ):
                    return None
                return f"{creation.dwHighDateTime:08x}{creation.dwLowDateTime:08x}"
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return None
    try:
        stat = Path(f"/proc/{pid_i}/stat").read_text(encoding="utf-8", errors="replace")
        after = stat.rsplit(")", 1)[1].split()
        if not after or after[0] == "Z":
            return None
        return after[19]  # field 22: starttime, stable for the process lifetime
    except (OSError, IndexError):
        pass
    try:
        res = subprocess.run(
            ["ps", "-o", "stat=,lstart=", "-p", str(pid_i)],
            capture_output=True, text=True, timeout=5,
        )
        text = res.stdout.strip()
        if res.returncode != 0 or not text:
            return None
        if text.split(None, 1)[0].startswith("Z"):
            return None
        return text
    except Exception:
        return None


def _alive(pid: Any, token: Any = None) -> bool:
    """True only when *pid* is alive **and** its start token matches ours."""
    if pid in (None, "", 0) or token in (None, ""):
        return False
    current = _proc_start_token(pid)
    return current is not None and str(current) == str(token)


def _live_roles(profile: dict[str, Any]) -> list[tuple[str, int]]:
    live: list[tuple[str, int]] = []
    for label, kp, kt in (("owner", "owner_pid", "owner_token"),
                          ("backend", "pid", "pid_token"),
                          ("shell", "shell_pid", "shell_token")):
        if _alive(profile.get(kp), profile.get(kt)):
            live.append((label, int(profile[kp])))
    return live


def _terminate(pid: int, token: str, *, group: bool) -> None:
    if not _alive(pid, token):
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        return
    import signal

    def _signal(sig: int) -> None:
        try:
            if group:
                pgid = os.getpgid(pid)
                if pgid == pid:
                    os.killpg(pgid, sig)
                    return
            os.kill(pid, sig)
        except OSError:
            pass

    _signal(signal.SIGTERM)
    deadline = time.monotonic() + 4.0
    while time.monotonic() < deadline and _alive(pid, token):
        time.sleep(0.1)
    if _alive(pid, token):
        _signal(signal.SIGKILL)


def _shutdown_profile(profile: dict[str, Any], root: Path, *, timeout: float = 12.0) -> bool:
    """Stop owner/backend/shell (token-verified) and wait until they are gone."""
    name = profile.get("name")
    for label, kp, kt, group in (("owner", "owner_pid", "owner_token", True),
                                 ("backend", "pid", "pid_token", False),
                                 ("shell", "shell_pid", "shell_token", True)):
        pid, tok = profile.get(kp), profile.get(kt)
        if not pid:
            continue
        if not tok:
            if _proc_start_token(pid) is not None:
                print(f"warning: {label} pid {pid} has no recorded start token; not signalling it",
                      file=sys.stderr)
            continue
        if _alive(pid, tok):
            _terminate(int(pid), str(tok), group=group)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and _live_roles(profile):
        time.sleep(0.2)
    still = _live_roles(profile)
    still_labels = {label for label, _ in still}
    fields: dict[str, Any] = {}
    for label, kp, kt in (("owner", "owner_pid", "owner_token"),
                          ("backend", "pid", "pid_token"),
                          ("shell", "shell_pid", "shell_token")):
        if label not in still_labels:
            fields[kp] = None
            fields[kt] = None
    if name:
        update_manifest(root, lambda m: _update_profile_fields(m, name, fields))
    if still:
        print(f"{name or '?'}: still running after stop: "
              + ", ".join(f"{lbl} pid {pid}" for lbl, pid in still), file=sys.stderr)
        return False
    return True


# ── Ports / HTTP ─────────────────────────────────────────────────────────────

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


def http_get_json(url: str, timeout: float = 2.0) -> Any | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None


def wait_backend(port: int, timeout: float, *, watch_pid: int | None = None) -> bool:
    deadline = time.monotonic() + timeout
    url = f"http://127.0.0.1:{port}/api/config/page_config"
    while time.monotonic() < deadline:
        if watch_pid is not None and _proc_start_token(watch_pid) is None:
            return False  # owner died: nothing is coming up any more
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
    initial = load_manifest(root)
    existing = initial["profiles"].get(args.name)
    if existing is not None and not args.force:
        raise SystemExit(f"profile {args.name!r} already exists (use --force to rebuild)")
    if existing is not None and _live_roles(existing):
        if not _shutdown_profile(dict(existing), root):
            raise SystemExit(f"profile {args.name!r} is running and could not be stopped; nothing rebuilt")
    source = Path(args.from_data).resolve() if args.from_data else default_data_root()
    chars_path = source / "config" / "characters.json"
    if not chars_path.is_file():
        raise SystemExit(f"source data root has no config/characters.json: {source}")
    chars = _pick_role(read_json(chars_path), args.role, args.keep_roles, mutate=True)

    with _manifest_lock(root):
        manifest = load_manifest(root)
        existing = manifest["profiles"].get(args.name)
        if existing is not None and not args.force:
            raise SystemExit(f"profile {args.name!r} already exists (use --force to rebuild)")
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
            "owner_pid": None,
            "owner_token": None,
            "pid": None,
            "pid_token": None,
            "shell_pid": None,
            "shell_token": None,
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


# ── Launch / owner helper / stop ─────────────────────────────────────────────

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


def cmd_owner(args: argparse.Namespace) -> int:
    """Long-lived owner process for one profile's launcher (hidden command).

    The launcher watches its parent's lifetime and stops when that parent
    exits, so the CLI cannot start ``launcher.py`` as its own child and return.
    This helper stays alive for the launcher's whole lifetime and is what gets
    recorded in the manifest.
    """
    root = Path(args.root).resolve()
    profile = load_manifest(root)["profiles"].get(args.name)
    if not profile:
        print(f"_owner: unknown profile {args.name}", file=sys.stderr)
        return 2
    env = _profile_env(
        profile,
        social_base=args.social_base or None,
        livekit_dev_url=args.livekit_dev_url or None,
        allow_cloudsave=args.allow_cloudsave,
    )
    self_token = _proc_start_token(os.getpid()) or ""
    update_manifest(root, lambda m: _update_profile_fields(m, args.name, {
        "owner_pid": os.getpid(),
        "owner_token": self_token,
    }))
    try:
        child = subprocess.Popen(
            [_backend_python(args.python or None), "launcher.py"],
            cwd=str(REPO_ROOT), env=env, stdin=subprocess.DEVNULL,
        )
    except OSError as exc:
        print(f"_owner: failed to start launcher.py: {exc}", file=sys.stderr)
        update_manifest(root, lambda m: _update_profile_fields(m, args.name, {
            "owner_pid": None, "owner_token": None,
        }))
        return 1
    child_token = _proc_start_token(child.pid) or ""
    update_manifest(root, lambda m: _update_profile_fields(m, args.name, {
        "pid": child.pid,
        "pid_token": child_token,
    }))
    rc = child.wait()

    def _clear(manifest: dict[str, Any]) -> None:
        entry = manifest["profiles"].get(args.name)
        if not entry:
            return
        if entry.get("pid") == child.pid:
            entry["pid"] = None
            entry["pid_token"] = None
        if entry.get("owner_pid") == os.getpid():
            entry["owner_pid"] = None
            entry["owner_token"] = None

    try:
        update_manifest(root, _clear)
    except Exception:
        pass
    return int(rc)


def cmd_launch(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    manifest = load_manifest(root)
    names = list(manifest["profiles"]) if args.name == "all" else [args.name]
    if not names:
        raise SystemExit("no profiles; run `init` first")
    rc = 0
    script = Path(__file__).resolve()
    for name in names:
        profile = load_manifest(root)["profiles"].get(name)
        if not profile:
            print(f"unknown profile: {name}", file=sys.stderr)
            rc = 1
            continue
        live = _live_roles(profile)
        if live and not args.force:
            print(f"{name}: already running ({', '.join(f'{lbl} pid {pid}' for lbl, pid in live)}); "
                  "use --force to restart")
            continue
        if live:
            if not _shutdown_profile(dict(profile), root):
                print(f"{name}: could not stop the running instance", file=sys.stderr)
                rc = 1
                continue
            profile = load_manifest(root)["profiles"].get(name)
            if not profile:
                print(f"{name}: profile disappeared during restart", file=sys.stderr)
                rc = 1
                continue

        log_dir = root / name / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        owner_cmd = [
            sys.executable, str(script), "--root", str(root), "_owner", name,
            "--python", args.python or "",
            "--social-base", args.social_base or "",
            "--livekit-dev-url", args.livekit_dev_url or "",
        ]
        if args.allow_cloudsave:
            owner_cmd.append("--allow-cloudsave")
        out = open(log_dir / "launcher.out.log", "a", encoding="utf-8")
        err = open(log_dir / "launcher.err.log", "a", encoding="utf-8")
        kwargs: dict[str, Any] = {
            "cwd": str(REPO_ROOT), "env": os.environ.copy(),
            "stdout": out, "stderr": err, "stdin": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
            )
        else:
            kwargs["start_new_session"] = True
        try:
            owner = subprocess.Popen(owner_cmd, **kwargs)
        finally:
            out.close()
            err.close()
        owner_token = _proc_start_token(owner.pid) or ""
        # The owner records its own identity (on Windows a venv python.exe is
        # a stub that launches the real interpreter, so the Popen pid may not
        # be the process that runs _owner).  Fall back to the Popen pid only
        # if the owner has not managed to register itself.
        registered = False
        register_deadline = time.monotonic() + 3.0
        while time.monotonic() < register_deadline:
            current = load_manifest(root)["profiles"].get(name) or {}
            if current.get("owner_pid") and _alive(current.get("owner_pid"), current.get("owner_token")):
                registered = True
                break
            if owner.poll() is not None:
                break
            time.sleep(0.1)
        if not registered:
            update_manifest(root, lambda m: _update_profile_fields(m, name, {
                "owner_pid": owner.pid,
                "owner_token": owner_token,
            }))
        current = load_manifest(root)["profiles"].get(name) or {}
        effective_owner = int(current.get("owner_pid") or owner.pid)
        port = int(profile["ports"]["MAIN_SERVER_PORT"])
        print(f"{name}: owner pid={effective_owner}, waiting for http://127.0.0.1:{port} ...", flush=True)
        if not wait_backend(port, float(args.wait), watch_pid=effective_owner):
            print(f"{name}: backend did NOT become ready within {args.wait}s (see {log_dir})",
                  file=sys.stderr)
            current = load_manifest(root)["profiles"].get(name)
            if current:
                _shutdown_profile(dict(current), root)
            rc = 1
            continue
        print(f"{name}: backend ready (role={profile['role']})")
        url = f"http://127.0.0.1:{port}/"
        if args.shell:
            shell_env = os.environ.copy()
            shell_env["NEKO_USER_DATA_DIR"] = profile["user_data_dir"]
            shell_env.pop("NEKO_BEHIND_PROXY", None)
            shell_kwargs: dict[str, Any] = {
                "cwd": str(Path(args.shell).resolve().parent), "env": shell_env,
            }
            if sys.platform != "win32":
                shell_kwargs["start_new_session"] = True
            try:
                sproc = subprocess.Popen([args.shell], **shell_kwargs)
            except OSError as exc:
                print(f"{name}: failed to start shell: {exc}", file=sys.stderr)
                rc = 1
                continue
            shell_token = _proc_start_token(sproc.pid) or ""
            update_manifest(root, lambda m: _update_profile_fields(m, name, {
                "shell_pid": sproc.pid,
                "shell_token": shell_token,
            }))
            print(f"{name}: shell pid={sproc.pid} (attaches to the backend on port {port})")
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
        profile = load_manifest(root)["profiles"].get(name)
        if not profile:
            print(f"unknown profile: {name}", file=sys.stderr)
            continue
        live = _live_roles(profile)
        if not live:
            print(f"{name}: not running")
            update_manifest(root, lambda m: _update_profile_fields(m, name, {
                k: None for pair in PROCESS_FIELDS for k in pair
            }))
            continue
        label = ", ".join(f"{lbl} pid {pid}" for lbl, pid in live)
        if _shutdown_profile(dict(profile), root):
            print(f"{name}: stopped {label}")
        else:
            print(f"{name}: could not stop {label}", file=sys.stderr)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    manifest = load_manifest(root)
    if not manifest["profiles"]:
        print("no profiles")
        return 0
    for name, profile in manifest["profiles"].items():
        live = dict(_live_roles(profile))
        port = profile["ports"]["MAIN_SERVER_PORT"]
        up = http_get_json(f"http://127.0.0.1:{port}/api/characters/current_catgirl") is not None
        backend_alive = "owner" in live or "backend" in live
        state = "running" if backend_alive and up else ("starting" if backend_alive else "stopped")
        pids = " ".join(f"{lbl}={pid}" for lbl, pid in live.items()) or "pids=-"
        print(f"{name:12} role={profile['role']:8} main={port} {state} {pids}")
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    profile = load_manifest(root)["profiles"].get(args.name)
    if not profile:
        raise SystemExit(f"unknown profile: {args.name}")
    live = _live_roles(profile)
    if live:
        if not args.force:
            raise SystemExit("profile is running; stop it first or pass --force")
        if not _shutdown_profile(dict(profile), root):
            raise SystemExit("could not stop the running profile; nothing removed")
    with _manifest_lock(root):
        manifest = load_manifest(root)
        current = manifest["profiles"].get(args.name)
        if current and _live_roles(current):
            raise SystemExit("profile started again while removing; stop it first")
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
    p_init.add_argument("--force", action="store_true", help="rebuild the profile directory (stops it first if running)")
    p_init.set_defaults(func=cmd_init)

    p_launch = sub.add_parser("launch", help="launch one profile (or `all`)")
    p_launch.add_argument("name", help="profile name, or `all`")
    p_launch.add_argument("--python", default=None, help="python executable for the backend (default: .venv python)")
    p_launch.add_argument("--wait", type=float, default=120.0, help="seconds to wait for the backend API")
    p_launch.add_argument("--shell", default=None, help="desktop shell executable to start for this profile (N.E.K.O.exe)")
    p_launch.add_argument("--open-browser", action="store_true", help="open the profile URL in the browser (no --shell)")
    p_launch.add_argument("--no-browser", action="store_true", help=argparse.SUPPRESS)
    p_launch.add_argument("--force", action="store_true", help="stop a running profile (owner, backend and shell) and restart")
    p_launch.add_argument("--social-base", default=None, help="NEKO_SOCIAL_BASE_URL (e.g. local Visit Servers)")
    p_launch.add_argument("--livekit-dev-url", default=None, help="NEKO_VISIT_DEV_LIVEKIT_URL (e.g. ws://127.0.0.1:7880)")
    p_launch.add_argument("--allow-cloudsave", action="store_true", help="do not set NEKO_CLOUDSAVE_DISABLED for this profile")
    p_launch.set_defaults(func=cmd_launch)

    p_owner = sub.add_parser("_owner", help=argparse.SUPPRESS)
    p_owner.add_argument("name")
    p_owner.add_argument("--python", default=None)
    p_owner.add_argument("--social-base", default=None)
    p_owner.add_argument("--livekit-dev-url", default=None)
    p_owner.add_argument("--allow-cloudsave", action="store_true")
    p_owner.set_defaults(func=cmd_owner)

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
