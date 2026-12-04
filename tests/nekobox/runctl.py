"""Watching and steering a run from outside its process.

A run is one orchestrator process. Two small things in its run directory let
another process (the MCP server, a person at a shell) follow and steer it
without a channel into that process:

- ``record/progress.json`` -- rewritten by the orchestrator at every step:
  its state, process id, simulated time and day, sessions done, whether the
  stack is running. A reader also checks that the process still exists, so a
  run that died without saying so is not reported as running.
- ``control/pause`` and ``control/stop`` -- flag files. The orchestrator
  looks for them at every safe point (between sessions, between turns,
  between proactive requests, at the end of a day). ``stop`` makes it wind
  down and write its summary, like one Ctrl-C; the run can be resumed later.
  ``pause`` makes it wait where it is until the flag is removed. While it
  waits the stack stays up, so simulated time goes on at real speed and the
  background loops keep running: a paused run is a window left open, not a
  frozen clock.

Standard library only, plus psutil for the liveness check.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from tests.nekobox import filelock, paths
from tests.nekobox.atomic_io import atomic_write_json

PROGRESS_FILE = "progress.json"
CONTROL_DIR = "control"
FLAGS = ("pause", "stop")
#: In the control directory: the lock of the orchestrator at work in the run.
OWNER_LOCK_FILE = "owner.lock"
#: States in which the orchestrator process is expected to be alive.
LIVE_STATES = frozenset({"starting", "running", "paused", "finishing"})


class RunControlError(RuntimeError):
    """A run cannot be found, started or steered as asked."""


def control_dir(run_dir: Path) -> Path:
    return run_dir / CONTROL_DIR


def flag_path(run_dir: Path, flag: str) -> Path:
    if flag not in FLAGS:
        raise RunControlError(f"unknown control flag {flag!r}; known: {FLAGS}")
    return control_dir(run_dir) / flag


def set_flag(run_dir: Path, flag: str, *, note: str = "") -> Path:
    path = flag_path(run_dir, flag)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps({"set_at": dt.datetime.now().isoformat(timespec="seconds"), "note": note}).encode("utf-8"))
    return path


def clear_flag(run_dir: Path, flag: str) -> bool:
    path = flag_path(run_dir, flag)
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def flag_is_set(run_dir: Path, flag: str) -> bool:
    return flag_path(run_dir, flag).exists()


def write_progress(run_dir: Path, progress: dict[str, Any]) -> None:
    atomic_write_json(run_dir / "record" / PROGRESS_FILE, progress)


#: Orchestrators this process started, by pid. Kept so that one which has ended
#: can be seen to have ended: until its parent asks, a child that died is still
#: in the process table, and its pid alone says "exists".
_children: dict[int, subprocess.Popen] = {}


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    child = _children.get(pid)
    if child is not None and child.poll() is not None:
        del _children[pid]
        return False
    try:
        import psutil
    except ImportError:
        return True  # cannot tell; do not call a run dead on a guess
    if not psutil.pid_exists(pid):
        return False
    try:
        # Ended, and its parent (some other process) has not collected it yet.
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False
    except psutil.Error:
        return True


def hold_run(run_dir: Path) -> filelock.HeldLock | None:
    """Make this process the one orchestrator of ``run_dir``. None when another one is.

    Asked before a run directory is written to as a run under way, and above
    all before a resume puts it back to a snapshot: two orchestrators in one
    directory would restore and cut back the same files under each other.
    """
    return filelock.try_hold(
        control_dir(run_dir) / OWNER_LOCK_FILE,
        note={"pid": os.getpid(), "since": dt.datetime.now().isoformat(timespec="seconds")},
    )


def read_progress(run_dir: Path) -> dict[str, Any]:
    """The run's own account of where it is, corrected when its process is gone."""
    path = run_dir / "record" / PROGRESS_FILE
    try:
        progress = json.loads(path.read_bytes().decode("utf-8"))
    except FileNotFoundError:
        summary = run_dir / "record" / "summary.json"
        return {"state": "finished" if summary.exists() else "unknown", "run_dir": str(run_dir)}
    except ValueError:
        return {"state": "unknown", "run_dir": str(run_dir)}
    if progress.get("state") in LIVE_STATES and not _pid_alive(int(progress.get("pid") or 0)):
        progress["state"] = "died"
        progress["note"] = "the orchestrator process is gone and left no summary; the run can be resumed"
    progress["flags"] = [flag for flag in FLAGS if flag_is_set(run_dir, flag)]
    return progress


def resolve_run_dir(name: str) -> Path:
    """A run directory by its directory name (or an unambiguous start of it) below the runs directory."""
    if not name or any(part in name for part in ("/", "\\", "..")):
        raise RunControlError(f"{name!r} is not a run name")
    base = paths.runs_dir()
    exact = base / name
    if exact.is_dir():
        return exact
    matches = sorted(item for item in base.glob(f"{name}*") if item.is_dir()) if base.is_dir() else []
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise RunControlError(f"no run named {name!r} under {base}")
    raise RunControlError(f"{name!r} matches {len(matches)} runs: {[item.name for item in matches[:8]]}")


def list_run_dirs() -> list[Path]:
    base = paths.runs_dir()
    if not base.is_dir():
        return []
    return sorted((item for item in base.iterdir() if item.is_dir() and (item / "record").is_dir()), key=lambda item: item.name)


def spawn(arguments: list[str], *, log_name: str) -> dict[str, Any]:
    """Start ``python -m tests.nekobox <arguments>`` as a process of its own. Returns its pid and log file.

    Detached from the caller: the run goes on when the caller exits, and a
    Ctrl-C in the caller's console does not reach it. Its output goes to a log
    file under the data directory; stop it with the ``stop`` flag.
    """
    logs = paths.data_dir() / "launch_logs"
    logs.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    log_path = logs / f"{log_name}-{stamp}.log"
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONUTF8"] = "1"
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with open(log_path, "ab") as handle:
        process = subprocess.Popen(  # noqa: S603 - our own interpreter and module
            [sys.executable, "-m", "tests.nekobox", *arguments],
            cwd=str(paths.PROJECT_ROOT),
            env=env,
            stdout=handle,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=flags,
            start_new_session=sys.platform != "win32",
        )
    _children[process.pid] = process
    return {"pid": process.pid, "log": str(log_path), "command": ["python", "-m", "tests.nekobox", *arguments]}


__all__ = [
    "CONTROL_DIR",
    "FLAGS",
    "LIVE_STATES",
    "OWNER_LOCK_FILE",
    "PROGRESS_FILE",
    "RunControlError",
    "clear_flag",
    "control_dir",
    "flag_is_set",
    "flag_path",
    "hold_run",
    "list_run_dirs",
    "read_progress",
    "resolve_run_dir",
    "set_flag",
    "spawn",
    "write_progress",
]
