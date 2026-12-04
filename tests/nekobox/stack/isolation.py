"""Isolation applied inside the child process, before the servers are imported.

The environment the parent builds (``tests/nekobox/stack/process.py``) already
points the storage root at the run directory and arms the real-data write
guard. Three things have no switch in the product and are closed here, by
replacing attributes at run time; no product file is edited:

- **Legacy data sweep.** ``ConfigManager`` looks for an older install under
  ``Documents/N.E.K.O`` (and the working directory) and *moves* matching
  character memory into the selected root. On a developer machine that is the
  real data. The candidate lists are emptied, the same lever
  ``tests/real_root_isolation.py`` uses for the test suite.
- **Steam.** With a Steam client running the main server would initialise
  Steamworks and sync Workshop character cards into the sandbox's
  ``characters.json``. ``STEAMWORKS()`` is made to fail, which is the path the
  product takes on a machine without Steam.
- **File modification times.** The OS stamps them in real time while the
  process reads simulated time, so "is this file older than a day" answers
  wrong by the whole shift. The few modules that ask are given a view in
  which the two sides agree (see :func:`install_mtime_shims`).
"""
from __future__ import annotations

import os as _real_os
import time as _real_time
from pathlib import Path
from typing import Any

from tests.nekobox.clock.sim_clock import SimClock

STEAM_DISABLED_MESSAGE = "Steam is disabled inside nekobox"
#: The product's region override; see :func:`force_free_route`.
FREE_ROUTE_OVERRIDE = "GEOIP_FORCE_NON_MAINLAND"


def isolate_config_manager(app_data_dir: Path) -> None:
    """Point ConfigManager's directory discovery away from this machine's real data."""
    from utils.config_manager import ConfigManager

    if getattr(ConfigManager, "_nekobox_isolated", False):
        return
    app_data_dir.mkdir(parents=True, exist_ok=True)
    ConfigManager._get_standard_data_directory_candidates = lambda self, _root=app_data_dir: [_root]
    ConfigManager._get_legacy_storage_candidates = lambda self: []
    ConfigManager._get_legacy_document_candidates = lambda self: []
    ConfigManager.get_legacy_app_root_candidates = lambda self: []
    ConfigManager._nekobox_isolated = True


def force_free_route(non_mainland: bool | None) -> list[str]:
    """Pin the free tier's entry to one region, or leave the choice to the product.

    The product picks the mainland or the overseas entry from this machine's
    exit address, and has a debug override for it in ``config/application.py``
    (None: detect, False: mainland, True: not mainland). The value is copied
    into the modules that read it when they are imported, so the copies are
    what gets set here. Returns the names that were set; empty for None.
    """
    if non_mainland is None:
        return []
    import config
    import config.application
    import utils.config_manager
    import utils.config_manager.core_config as core_config

    changed = []
    for module in (config.application, config, core_config, utils.config_manager):
        if hasattr(module, FREE_ROUTE_OVERRIDE):
            setattr(module, FREE_ROUTE_OVERRIDE, bool(non_mainland))
            changed.append(f"{module.__name__}.{FREE_ROUTE_OVERRIDE}")
    if f"{core_config.__name__}.{FREE_ROUTE_OVERRIDE}" not in changed:
        # The module that decides no longer reads the override under this name.
        raise RuntimeError(f"{core_config.__name__} has no {FREE_ROUTE_OVERRIDE}; the free route cannot be forced")
    return changed


def disable_log_retention_sweep() -> None:
    """Turn off the logger's delete-old-log-files pass.

    It compares each log file's modification time (real) with
    ``datetime.now()`` (simulated) minus 30 days, so with simulated time ahead
    of real time it tries to delete the log it has just opened. The run root
    is new for every run and the logs are part of the evidence; nothing in a
    run needs the sweep. Must be called before the first logger is built.
    """
    from utils import logger_config

    logger_config.RobustLoggerConfig._cleanup_old_logs = lambda self: None


def disable_steam() -> None:
    """Make Steamworks initialisation fail the way it does without a Steam client."""
    import steamworks

    def _refuse(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError(STEAM_DISABLED_MESSAGE)

    steamworks.STEAMWORKS.__init__ = _refuse


class _Scoped:
    """Stands in for a module inside one importing module; overrides a few names."""

    def __init__(self, real: Any, **overrides: Any) -> None:
        self._nekobox_real = real
        self._nekobox_overrides = overrides

    def __getattr__(self, name: str) -> Any:
        try:
            return self._nekobox_overrides[name]
        except KeyError:
            return getattr(self._nekobox_real, name)


def install_mtime_shims(clock: SimClock) -> list[str]:
    """Make file-age checks compare like with like. Returns what was shimmed.

    Two kinds of check exist, and they want different answers:

    - *Is this leftover abandoned?* (a temp file older than a day, a lock file
      older than 30 seconds). Abandonment is a real-time fact: a writer that
      is alive right now touched the file real seconds ago. These modules get
      a ``time`` whose ``time()`` is the real clock, so the age is real.
    - *Has the cooldown passed?* (fact archiving at most once per 24 hours,
      measured from the archive file's modification time). That is product
      behaviour the simulation should reproduce, so these modules get an
      ``os`` whose ``path.getmtime`` reports the simulated time that was
      current when the file was written.
    """
    shimmed: list[str] = []

    import utils.file_utils as file_utils
    import utils.token_tracker._shared as token_tracker_shared

    for module in (file_utils, token_tracker_shared):
        module.time = _Scoped(_real_time, time=clock.real_time)
        shimmed.append(f"{module.__name__}.time.time -> real clock")

    def sim_getmtime(path: Any) -> float:
        return clock.sim_time_of_real(_real_os.path.getmtime(path))

    scoped_os = _Scoped(_real_os, path=_Scoped(_real_os.path, getmtime=sim_getmtime))

    import memory.archive_shards as archive_shards
    import memory.facts.persistence as facts_persistence

    for module in (archive_shards, facts_persistence):
        module.os = scoped_os
        shimmed.append(f"{module.__name__}.os.path.getmtime -> simulated time of the write")
    return shimmed


__all__ = [
    "FREE_ROUTE_OVERRIDE",
    "STEAM_DISABLED_MESSAGE",
    "disable_log_retention_sweep",
    "disable_steam",
    "force_free_route",
    "install_mtime_shims",
    "isolate_config_manager",
]
