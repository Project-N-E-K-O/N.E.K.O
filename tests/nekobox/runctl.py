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
import uuid
from pathlib import Path
from typing import Any

from tests.nekobox import filelock, paths, snapshots
from tests.nekobox.atomic_io import atomic_write_json

PROGRESS_FILE = "progress.json"
CONTROL_DIR = "control"
FLAGS = ("pause", "stop")
#: In the control directory: the lock of the orchestrator at work in the run.
OWNER_LOCK_FILE = "owner.lock"
#: In the control directory: the lock of the stack under test, held for as long as its process lives.
STACK_LOCK_FILE = "stack.lock"
#: Through this variable a launcher tells the orchestrator it starts which launch it is.
LAUNCH_TOKEN_ENV = "NEKOBOX_LAUNCH_TOKEN"
#: In the control directory: which launch the orchestrator of the run came from.
LAUNCH_FILE = "launch.json"
#: States in which the orchestrator process is expected to be alive.
LIVE_STATES = frozenset({"starting", "running", "paused", "finishing"})
#: Windows refuses to rename a file onto a name that is taken; elsewhere a rename writes over it.
RENAME_REFUSES_A_TAKEN_NAME = os.name == "nt"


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
    # Written beside and moved into place: a flag is there whole or not at all,
    # and one that somebody is looking at is replaced, never written into.
    atomic_write_json(path, {"set_at": dt.datetime.now().isoformat(timespec="seconds"), "note": note})
    return path


def clear_flag(run_dir: Path, flag: str) -> bool:
    path = flag_path(run_dir, flag)
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def clear_flag_set_before(run_dir: Path, flag: str, moment: float) -> bool:
    """Remove ``flag`` if it was set before ``moment`` (real time, seconds since the epoch). Returns whether it was.

    A flag left by an earlier leg of a run is done with once the run is
    taken up again. One set since this orchestrator came up is a request to
    this orchestrator, made while it was still getting ready, and stays.
    """
    path = flag_path(run_dir, flag)
    # Taken aside first, looked at second. Looked at where it lies and then
    # removed, a request written between the look and the removal would be
    # removed with it; a request written after the flag was taken aside is a
    # new file in its place, which nothing here touches.
    aside = path.with_name(f"{path.name}.{os.getpid()}.aside")
    try:
        os.replace(path, aside)
    except FileNotFoundError:
        return False
    except PermissionError:
        return False  # somebody has it open this instant: theirs, and new
    try:
        stale = aside.stat().st_mtime < moment
    except OSError:
        stale = True
    if not stale:
        _put_back(aside, path)
    aside.unlink(missing_ok=True)
    return stale


def _put_back(aside: Path, path: Path) -> None:
    """Put a flag that was taken aside back under its name, unless a newer request has the name by now."""
    try:
        try:
            # Linked, not moved: a link is refused when the name is taken, so
            # the newer request and what it says are never written over.
            os.link(aside, path)
        except FileExistsError:
            raise
        except OSError:
            # A file system without links.
            if RENAME_REFUSES_A_TAKEN_NAME:
                os.rename(aside, path)  # the same file, so the time it was set comes back with it
                return
            # Created exclusively, which is refused in the same way when the
            # name is taken; and given the time it was set, which is what the
            # next look at it goes by. The time is set through the handle of
            # the file just created, never through the name: by the time it
            # is set the name may belong to a newer request, and that one
            # keeps its own time. (Where a time cannot be set through a
            # handle it is left at now, which reads as "set since" to the
            # orchestrator that is keeping the flag.)
            times = aside.stat()
            with open(path, "xb") as handle:
                handle.write(aside.read_bytes())
                handle.flush()
                if os.utime in os.supports_fd:
                    os.utime(handle.fileno(), ns=(times.st_atime_ns, times.st_mtime_ns))
    except FileExistsError:
        pass  # a newer request is there already: that one stays


def flag_is_set(run_dir: Path, flag: str) -> bool:
    return flag_path(run_dir, flag).exists()


def write_progress(run_dir: Path, progress: dict[str, Any]) -> None:
    atomic_write_json(run_dir / "record" / PROGRESS_FILE, progress)


#: Two readings of one process's creation time differ by less than this.
_SAME_START_SECONDS = 2.0
#: Orchestrators this process started, by pid. Kept so that one which has ended
#: can be seen to have ended: until its parent asks, a child that died is still
#: in the process table, and its pid alone says "exists".
_children: dict[int, subprocess.Popen] = {}


def _collect_ended_children() -> None:
    """Let go of the orchestrators this process started that have ended."""
    for pid, child in list(_children.items()):
        if child.poll() is not None:
            # pop, not del: two readers at once may both have found it ended.
            _children.pop(pid, None)


def process_started(pid: int) -> float | None:
    """When the process with this id was created, as the system tells it; None when that cannot be asked."""
    try:
        import psutil

        return float(psutil.Process(pid).create_time())
    except Exception:  # noqa: BLE001 - no psutil, no such process, no permission: all "cannot tell"
        return None


def _is_python(process: Any) -> bool:
    """Whether a process is a Python interpreter; True also when that cannot be told.

    Only its executable can say that it is not one. Its name cannot: started
    through a launcher script, a process carries the script's name while the
    interpreter runs it. So a process whose executable cannot be read is
    taken for one that may be an orchestrator, whatever it is called.
    """
    try:
        executable = os.path.basename(str(process.exe() or "")).lower()
    except Exception:  # noqa: BLE001 - no permission, gone meanwhile: cannot tell
        return True
    return executable.startswith("python") if executable else True


def _pid_alive(pid: int, *, started: float | None = None) -> bool:
    """Whether the orchestrator that wrote ``pid`` (and, if it did, ``started``) is still there."""
    if pid <= 0:
        return False
    child = _children.get(pid)
    if child is not None and child.poll() is not None:
        _children.pop(pid, None)
        return False
    try:
        import psutil
    except ImportError:
        return True  # cannot tell; do not call a run dead on a guess
    if not psutil.pid_exists(pid):
        return False
    try:
        process = psutil.Process(pid)
        # Ended, and its parent (some other process) has not collected it yet.
        if process.status() == psutil.STATUS_ZOMBIE:
            return False
        # A process id is given out again. One created at another time than the
        # orchestrator said it was is some other program that got its number.
        if started is not None:
            return abs(float(process.create_time()) - float(started)) <= _SAME_START_SECONDS
        # A progress file of before creation times were noted has only the
        # number. An orchestrator is a Python process; a number that belongs to
        # anything else now is not one. (A number that went to another Python
        # process cannot be told apart this way and still counts as alive:
        # calling a live orchestrator dead would be the worse mistake.)
        return _is_python(process)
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


def note_launch(run_dir: Path) -> None:
    """Write into ``run_dir`` which launch its orchestrator came from, when a launcher said so.

    A launcher cannot tell the run directory of what it started by a process
    id. On Windows the python.exe of a virtual environment is a redirector
    that starts the interpreter as a child of its own, so the id the launcher
    holds is the redirector's and never the one the orchestrator writes down.
    The launcher hands the orchestrator a token instead, and looks for the
    directory that carries it.
    """
    token = os.environ.get(LAUNCH_TOKEN_ENV, "").strip()
    if not token:
        return
    path = control_dir(run_dir) / LAUNCH_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, {"token": token, "pid": os.getpid()})


def launch_of(run_dir: Path) -> str:
    """The token of the launch the orchestrator of ``run_dir`` came from; empty when it has none."""
    try:
        data = json.loads((control_dir(run_dir) / LAUNCH_FILE).read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return ""
    return str(data.get("token") or "") if isinstance(data, dict) else ""


def gone(pid: int) -> bool:
    """Whether ``pid`` is no longer a running process that this process started with ``spawn``."""
    process = _children.get(pid)
    return process is None or process.poll() is not None


def exit_code(pid: int) -> int | None:
    """The exit code of a process this process started with ``spawn``; None while it runs or when it is not one."""
    process = _children.get(pid)
    return None if process is None else process.poll()


def hold_stack(run_dir: Path) -> filelock.HeldLock | None:
    """Make this process the one stack under test in ``run_dir``. None while another one lives.

    The stack's process holds it from before its first write until the
    process is gone, however it goes. The orchestrator's lock says nothing
    about the stack it started: killed, the orchestrator lets go at once,
    while its stack notices seconds later and takes most of a minute to wind
    down, writing to the data root and the record as it does. Whoever takes
    the run up again asks for this lock first and lets go of it straight
    away: got, there is no stack left in the directory.
    """
    return filelock.try_hold(
        control_dir(run_dir) / STACK_LOCK_FILE,
        note={"pid": os.getpid(), "since": dt.datetime.now().isoformat(timespec="seconds")},
    )


def stack_holder(run_dir: Path) -> dict[str, Any]:
    """What the last process to hold the stack's lock in ``run_dir`` wrote about itself."""
    return filelock.read_note(control_dir(run_dir) / STACK_LOCK_FILE)


def resumable_note(run_dir: Path) -> str:
    """In words: whether a run that is not going can be taken up again, and from where.

    A day's snapshot is not always one to resume from (one taken while the
    stack was still at work is kept for its figures only), so "has a
    snapshot" is not the question. A snapshot that cannot be read does not
    stop whoever asks: the state of a run is still its state.
    """
    try:
        found = snapshots.latest_resumable(run_dir)
    except snapshots.SnapshotError as exc:
        return f"whether it can be resumed could not be read ({exc})"
    if found is None:
        return "it has no snapshot it can be resumed from"
    return f"it can be resumed from the end of day {found[0]}"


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
    if not isinstance(progress, dict) or not isinstance(progress.get("state"), str):
        return {"state": "unknown", "run_dir": str(run_dir)}  # JSON, but not a progress document
    try:
        pid = int(progress.get("pid") or 0)
        started = float(progress["pid_started"]) if progress.get("pid_started") is not None else None
    except (TypeError, ValueError, OverflowError):
        pid, started = 0, None  # not a number, or one no process can have
    if progress.get("state") in LIVE_STATES and not _pid_alive(pid, started=started):
        progress["state"] = "died"
        progress["note"] = "the orchestrator process is gone and left no summary; " + resumable_note(run_dir)
    # After the question above, which goes by the same handles: a run that
    # ended in the ordinary way is never asked about, and its handle would stay.
    _collect_ended_children()
    progress["flags"] = [flag for flag in FLAGS if flag_is_set(run_dir, flag)]
    return progress


def orchestrator_at_work(run_dir: Path) -> bool:
    """Whether an orchestrator is at work in ``run_dir`` right now: the question a resume asks.

    A run whose orchestrator holds the directory's lock says so in its
    progress, and then the lock is the answer: it is held exactly as long as
    that process lives, whatever the progress file was last able to say and
    whoever has that process's number now. A run of before the lock (or one
    whose progress cannot be read) is judged by its progress, as it was.
    """
    progress = read_progress(run_dir)
    if progress.get("owner_lock") is True:
        lock = hold_run(run_dir)
        if lock is None:
            return True
        lock.release()
        return False
    return progress.get("state") in LIVE_STATES


def resolve_run_dir(name: str) -> Path:
    """A run directory by its directory name (or an unambiguous start of it) below the runs directory."""
    # A name, not a path. Dots inside a name are the name's own ("night..shift");
    # what is refused is what would lead somewhere else.
    if not name or name in (".", "..") or any(part in name for part in ("/", "\\")):
        raise RunControlError(f"{name!r} is not a run name")
    base = paths.runs_dir()
    # Compared with the names that are there, as text: "night?" is a name that
    # no run has, not a pattern, and "." is not the runs directory itself.
    present = sorted(item for item in base.iterdir() if item.is_dir()) if base.is_dir() else []
    for item in present:
        if item.name == name:
            return item
    matches = [item for item in present if item.name.startswith(name)]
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
    # Which launch this is, for whoever looks for the run directory it makes (see note_launch).
    token = uuid.uuid4().hex
    env[LAUNCH_TOKEN_ENV] = token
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
    _collect_ended_children()
    _children[process.pid] = process
    return {
        "pid": process.pid, "log": str(log_path), "command": ["python", "-m", "tests.nekobox", *arguments],
        "launch": token,
    }


__all__ = [
    "CONTROL_DIR",
    "FLAGS",
    "LAUNCH_FILE",
    "LAUNCH_TOKEN_ENV",
    "LIVE_STATES",
    "OWNER_LOCK_FILE",
    "PROGRESS_FILE",
    "STACK_LOCK_FILE",
    "RunControlError",
    "clear_flag",
    "clear_flag_set_before",
    "control_dir",
    "exit_code",
    "flag_is_set",
    "flag_path",
    "gone",
    "hold_run",
    "hold_stack",
    "launch_of",
    "list_run_dirs",
    "note_launch",
    "orchestrator_at_work",
    "process_started",
    "read_progress",
    "resolve_run_dir",
    "resumable_note",
    "set_flag",
    "spawn",
    "stack_holder",
    "write_progress",
]
