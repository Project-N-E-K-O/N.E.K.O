"""Periodic cleanup of the watch-together data directory.

Runs ten minutes after startup and then once a day, on its own thread:

1. Staging folders the library already holds are deleted. A folder the library
   lacks (its save failed) is imported first; one without a timeline (the
   preparation was interrupted) is deleted once it is a day old. Folders of
   running or just finished preparations are left alone.
2. ``Library.maintain`` deletes analysis frames and evicts videos unused for
   seven days, then the least recently used ones while the library holds more
   than 1 GB. Viewing history and shared-experience memories are untouched.
"""
from __future__ import annotations

import asyncio
import shutil
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

from utils.logger_config import get_module_logger

from filelock import Timeout

from .library import JOB_ID, MAINTENANCE_WAIT_SECONDS, application_library

logger = get_module_logger(__name__, "Main")

RETENTION = timedelta(days=7)
CAPACITY_BYTES = 1024 ** 3
# Never evicted for capacity: anything played or prepared this recently.
RECENT = timedelta(hours=1)
# A video the scene opened stays playable this long even if never played.
OPENED_PROTECTION = timedelta(hours=6)
# Staging folders this fresh may still be written or saved by their preparation.
SETTLE = timedelta(hours=1)
# Interrupted preparations (no timeline) are deleted after this.
STALE_STAGING = timedelta(days=1)
INITIAL_DELAY_SECONDS = 600
INTERVAL_SECONDS = 24 * 3600
_DISCARD_PREFIX = ".discard-"

_stop = threading.Event()
_task = None
_executor = None


def _active_jobs() -> frozenset:
    """Preparation jobs this process still tracks; read on the event loop thread."""
    preparation = sys.modules.get(f"{__package__}.preparation")
    return frozenset(getattr(preparation, "jobs", None) or ())


def discard_staging_folder(folder: Path) -> bool:
    """Delete a staging folder; False if it could not be moved aside (it stays whole).

    The folder is renamed first, so a delete cut short never leaves a job
    folder holding only some of its files, which would import as a new version.
    """
    trash = folder.with_name(f"{_DISCARD_PREFIX}{folder.name}-{uuid.uuid4().hex[:8]}")
    try:
        folder.rename(trash)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    shutil.rmtree(trash, ignore_errors=True)
    return True


def _newest_change(folder: Path) -> float:
    newest = folder.stat().st_mtime
    for path in folder.rglob("*"):
        try:
            newest = max(newest, path.stat().st_mtime)
        except OSError:
            continue
    return newest


def sweep_staging(library, *, now: datetime, active=frozenset(), stop=None,
                  wait: float = MAINTENANCE_WAIT_SECONDS) -> dict:
    """Delete staging copies the library holds; see the module docstring.

    Gives up the whole run (``skipped``: ``busy``) when an import holds the library
    for ``wait`` seconds, or (``stopped``) when ``stop`` ends the wait; folders stay
    for the next run.
    """
    report = {"removed": 0, "imported": 0, "kept": 0}
    repairs = library.root / "audio-repairs"
    sources = [library.root / "preparations"]
    if repairs.is_dir():
        # scripts/repair_watch_together_audio.py stages one folder per run here.
        sources += sorted(path for path in repairs.iterdir() if path.is_dir() and not path.is_symlink())
    for source in sources:
        if not source.is_dir():
            continue
        for folder in sorted(source.iterdir()):
            if stop is not None and stop.is_set():
                return report
            if folder.name.startswith(_DISCARD_PREFIX):
                shutil.rmtree(folder, ignore_errors=True)
                continue
            if (folder.name in active or not JOB_ID.fullmatch(folder.name)
                    or folder.is_symlink() or not folder.is_dir()):
                continue
            try:
                age = now.timestamp() - _newest_change(folder)
                if age < SETTLE.total_seconds():
                    continue
                if (folder / "timeline.json").is_file():
                    if not library.holds_staged_copy(folder.name, folder, wait=wait, stop=stop):
                        library.import_sources([source], only_job=folder.name, write_report=False,
                                               wait=wait, stop=stop)
                        report["imported"] += 1
                elif age < STALE_STAGING.total_seconds():
                    continue
            except Timeout:
                # An import (here or in the migration script) held the library for a
                # minute, or a shutdown ended the wait: the rest waits for the next run.
                report["skipped"] = "stopped" if stop is not None and stop.is_set() else "busy"
                return report
            except Exception as error:
                # Kept for the next run or a manual import; the type alone names the cause.
                report["kept"] += 1
                logger.warning("watch-together staging %s kept: %s", folder.name, type(error).__name__)
                continue
            if discard_staging_folder(folder):
                report["removed"] += 1
            else:
                report["kept"] += 1
        if source.parent == repairs:
            try:
                source.rmdir()
            except OSError:
                # Folders kept for the next run remain inside; the run folder stays with them.
                pass
    return report


def run_once(library=None, *, now=None, active=frozenset(), stop=None) -> dict:
    library = library or application_library()
    now = now or datetime.now(timezone.utc)
    report = {"staging": sweep_staging(library, now=now, active=active, stop=stop, wait=MAINTENANCE_WAIT_SECONDS)}
    if report["staging"].get("skipped"):
        # The library is as busy for the eviction step; it runs tomorrow too.
        report["library"] = {"skipped": report["staging"]["skipped"]}
    elif stop is None or not stop.is_set():
        report["library"] = library.maintain(now, retention=RETENTION, capacity=CAPACITY_BYTES,
                                             recent=RECENT, opened_within=OPENED_PROTECTION, stop=stop,
                                             wait=MAINTENANCE_WAIT_SECONDS)
    return report


async def _run_periodically() -> None:
    global _executor
    await asyncio.sleep(INITIAL_DELAY_SECONDS)
    loop = asyncio.get_running_loop()
    while not _stop.is_set():
        if _executor is None:
            # Its own thread: the first run may hash a large backlog of staging copies.
            _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="watch-together-maintenance")
        task = partial(run_once, active=_active_jobs(), stop=_stop)
        try:
            logger.info("watch-together maintenance: %s", await loop.run_in_executor(_executor, task))
        except Exception as error:
            logger.warning("watch-together maintenance failed: %s", type(error).__name__)
        await asyncio.sleep(INTERVAL_SECONDS)


def schedule() -> None:
    """Start the periodic cleanup on the running loop; a no-op while it is scheduled."""
    global _task
    if _task is not None and not _task.done():
        return
    _stop.clear()
    _task = asyncio.get_running_loop().create_task(_run_periodically(), name="watch-together-maintenance")


async def stop() -> None:
    global _task, _executor
    _stop.set()
    task, _task = _task, None
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    executor, _executor = _executor, None
    if executor is not None:
        # A run in progress sees the stop flag between files and returns.
        executor.shutdown(wait=False)
