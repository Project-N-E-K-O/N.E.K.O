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

"""The program of a kind that the desktop app of its maker brings along (design ``02``, section 9.4).

Whoever has the desktop app of Claude or of Codex has the large part of the
kind on their computer: what is missing is the adapter, of a few megabytes.
The host installs that alone then (``install.py``), and the adapter drives
the program where it lies. It is not copied, changed or updated by the host.

Where it lies is written down with each kind (``catalog.Desktop``), and is
looked for anew before every process: the app puts each version of it in a
directory of its own, and removes the ones before. A program that is there is
asked its version before it is used. One that does not say it (it may not be
run by others, or is broken) is taken for not being there.

Nothing else of the app is looked at: not its settings, not who is signed in to it.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from nekopower.acp.catalog import Desktop, Kind, ask_version, expanded, new_enough, number_of, version_of

logger = logging.getLogger(__name__)

# Below it Windows notes for each user which apps of its Store they have, and where: the directory that holds them
# all cannot be listed by a user.
_STORE_PACKAGES = (
    r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"
)
# How long one that did not say its version is not asked again: this many seconds, or this many times as long as it took to
# say nothing. A virus scanner has a new one for a moment only; one that hangs is not to hold up every look.
_SILENT_KEPT_SECONDS = 5.0
_SILENT_KEPT_TIMES = 4


@dataclass(frozen=True, slots=True)
class DesktopCopy:
    """The program of a kind as a desktop app has it."""

    path: str
    # The number alone.
    version: str
    # Whether it is new enough for the adapter.
    fits: bool


def store_package(name: str, publisher: str) -> list[tuple[str, str]]:
    """Return the versions of an app of the Windows Store this user has: the full name of each, and its directory. Blocking."""
    if sys.platform != "win32":
        return []
    import winreg

    there: list[tuple[str, str]] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STORE_PACKAGES) as packages:
            for index in range(winreg.QueryInfoKey(packages)[0]):
                full = winreg.EnumKey(packages, index)
                if not (full.startswith(f"{name}_") and full.endswith(f"__{publisher}")):
                    continue
                try:
                    with winreg.OpenKey(packages, full) as package:
                        there.append((full, str(winreg.QueryValueEx(package, "PackageRootFolder")[0])))
                except OSError:
                    continue
    except OSError:
        # None of the Store, or one was removed as they were gone through.
        logger.debug("the apps of the Windows Store could not be listed", exc_info=True)
    return there


def _newest_first(found: Iterable[tuple[str, Path]]) -> list[Path]:
    """Return programs in the order of the version their directories are named by, then of their age."""
    def age(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    return [path for _name, path in sorted(found, key=lambda item: (version_of(item[0]) or (), age(item[1])), reverse=True)]


class DesktopPrograms:
    """The programs the desktop apps on this computer have, for the kinds of the catalog that say where."""

    def __init__(
        self, *, packages: Callable[[str, str], Sequence[tuple[str, str]]] = store_package,
        ask: Callable[..., str] = ask_version,
    ) -> None:
        self._packages = packages
        self._ask = ask
        self._lock = threading.Lock()
        # By its path: which file it was, what it said, and till when that holds where it said nothing.
        self._said: dict[str, tuple[tuple[int, int], str, float]] = {}

    def look(self, kind: Kind) -> DesktopCopy | None:
        """Return the program to use for a kind: the first that is new enough, else the newest there is; None for none. Blocking.

        A file is asked its version once: a page may look every second.
        """
        if kind.desktop is None:
            return None
        old: DesktopCopy | None = None
        # One at a time: they would ask the same program.
        with self._lock:
            for path in self._programs(kind.desktop):
                version = self._version(path, kind.desktop)
                if version is None:
                    continue
                copy = DesktopCopy(path=str(path), version=version, fits=new_enough(version, kind.desktop.min_version))
                if copy.fits:
                    return copy
                if old is None or (version_of(version) or ()) > (version_of(old.version) or ()):
                    old = copy
        return old

    def _programs(self, desktop: Desktop) -> Iterator[Path]:
        for name, publisher, inside in desktop.packages:
            yield from _newest_first((full, Path(root) / inside) for full, root in self._packages(name, publisher))
        for base, pattern in desktop.places:
            directory = Path(expanded(base))
            if not directory.is_absolute():
                # A variable this system does not have.
                continue
            try:
                there = [(path.relative_to(directory).as_posix(), path) for path in directory.glob(pattern)]
            except OSError:
                continue
            yield from _newest_first(there)

    def _version(self, path: Path, desktop: Desktop) -> str | None:
        """Return the version a program says it is; None for one that is not there or does not say."""
        from config.native_runtime import env_without_secrets
        from nekopower.runtime.tools.procs import env_for_task_agent_subprocess

        try:
            if not path.is_file():
                return None
            about = path.stat()
        except OSError:
            return None
        file = (about.st_mtime_ns, about.st_size)
        kept = self._said.get(str(path))
        began = time.monotonic()
        if kept is not None and kept[0] == file and (kept[1] or began < kept[2]):
            return kept[1] or None
        # As any program is asked: with nobody's secrets.
        said = self._ask((str(path),), desktop.version_args, env_without_secrets(env_for_task_agent_subprocess(os.environ)))
        version = number_of(said) or ""
        now = time.monotonic()
        self._said[str(path)] = (file, version, now + max(_SILENT_KEPT_SECONDS, _SILENT_KEPT_TIMES * (now - began)))
        return version or None
