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

"""Whether the disks NekoPower works on have room for new work.

Two kinds of disk count: the one its own data is on (every task writes
there: what was said, outputs, working copies), and the one a task's project
is on. Below ``DISK_LOW_FREE_BYTES`` the console says so; below
``DISK_BLOCK_FREE_BYTES`` nothing new is begun. Work under way is never
touched, nor are answers, stops and questions about it.

Every way in from outside asks the same ``DiskGate.refuse``: a sentence
dispatched in the main dialogue (``TaskBrain``) and a scheduled job that is
due (``CronScheduler``). A disk that cannot be read holds nothing up.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

LEVEL_OK = "ok"
LEVEL_LOW = "low"
LEVEL_BLOCKED = "blocked"

_GIB = 1024**3


@dataclass(frozen=True, slots=True)
class DiskShortage:
    """A disk with too little room for new work."""

    # As the user knows it: ``C:`` on Windows, the mount point elsewhere.
    disk: str
    free: int
    needed: int
    # Whether NekoPower's own data is on it, which holds up every task; else
    # only the work on that disk is held up, and cleaning up that data does not help.
    data: bool

    @property
    def reason(self) -> str:
        """Return what a receipt gives as the reason (``NO_CAPABILITY_REASONS``)."""
        return "low_disk" if self.data else "low_disk_project"

    def words(self) -> dict[str, str]:
        """Return what a sentence about it is filled with."""
        # Rounded down: "3.0 GB left, 3 GB needed" would read as enough.
        free = math.floor(max(0, self.free) / _GIB * 10) / 10
        return {"disk": self.disk, "free": f"{free:.1f} GB", "needed": f"{self.needed / _GIB:g} GB"}


def disk_level(free: int) -> str:
    """Return how a disk with ``free`` bytes left stands: ``ok``, ``low`` or ``blocked``."""
    from config.nekopower_settings import DISK_BLOCK_FREE_BYTES, DISK_LOW_FREE_BYTES

    if free < DISK_BLOCK_FREE_BYTES:
        return LEVEL_BLOCKED
    return LEVEL_LOW if free < DISK_LOW_FREE_BYTES else LEVEL_OK


def read_disk_free(path: Path) -> tuple[str, int] | None:
    """Blocking: return the disk ``path`` is on and its free bytes; None when that cannot be read."""
    from nekopower.host.storage import _disk_usage_of

    try:
        # A directory may be a link to another disk: the disk it leads to counts.
        real = Path(os.path.realpath(path))
        usage = _disk_usage_of(real)
        if usage is None:
            return None
        mount = real
        while not os.path.ismount(mount) and mount.parent != mount:
            mount = mount.parent
    except (OSError, ValueError):
        return None
    name = str(mount)
    return name.rstrip("\\/") or name, usage["free"]


class DiskGate:
    """Says whether new work may begin, and tells the user when it may not."""

    def __init__(
        self,
        data_root: Callable[[], Path],
        *,
        workdir_of: Callable[[str], Awaitable[str | None]] | None = None,
        project_workdirs: Callable[[], Awaitable[list[tuple[str, str]]]] | None = None,
        tell: Callable[[str, DiskShortage], Awaitable[None]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._data_root = data_root
        self._workdir_of = workdir_of
        self._project_workdirs = project_workdirs
        self._tell = tell
        self._clock = clock
        # Disk -> when the user was last told that it holds new work up.
        self._told: dict[str, float] = {}
        # Path -> the reading of it under way. One that does not answer keeps
        # its thread after it was given up on; asked about again, it gets no other.
        self._reading: dict[str, asyncio.Future[tuple[str, int] | None]] = {}

    async def _free_on(self, path: Path | str) -> tuple[str, int] | None:
        from config.nekopower_settings import DISK_READ_SECONDS

        key = str(path)
        reading = self._reading.get(key)
        if reading is None:
            reading = asyncio.ensure_future(asyncio.to_thread(read_disk_free, Path(path)))
            self._reading[key] = reading

            def over(done: asyncio.Future[tuple[str, int] | None]) -> None:
                self._reading.pop(key, None)
                if not done.cancelled():
                    done.exception()  # seen to, though nobody may wait for it any more

            reading.add_done_callback(over)
        try:
            return await asyncio.wait_for(asyncio.shield(reading), DISK_READ_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a disk that cannot be read (a drive that is gone, say) holds nothing up
            logger.debug("free disk space could not be read (exc_type=%s)", type(exc).__name__)
            return None

    async def _free_in_data_root(self) -> tuple[str, int] | None:
        try:
            root = self._data_root()
        except Exception as exc:  # noqa: BLE001 - as a disk that cannot be read
            logger.debug("the data root could not be told (exc_type=%s)", type(exc).__name__)
            return None
        return await self._free_on(root)

    async def shortage(
        self, *, project: str | None = None, directories: Iterable[str | None] = ()
    ) -> DiskShortage | None:
        """Return the disk that keeps new work from beginning, or None when there is room.

        Of several, the one NekoPower's data is on, which holds everything up; else the fullest.

        ``project`` is the project the work is for, where that is known, and
        ``directories`` where else it works.
        """
        from config.nekopower_settings import DISK_BLOCK_FREE_BYTES, DISK_LOW_FREE_BYTES

        wanted = {str(item) for item in directories if item}
        if project and self._workdir_of is not None:
            try:
                workdir = await self._workdir_of(project)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a project that cannot be read holds nothing up
                logger.debug("where a project works could not be read (exc_type=%s)", type(exc).__name__)
                workdir = None
            if workdir:
                wanted.add(workdir)
        found = await asyncio.gather(self._free_in_data_root(), *(self._free_on(item) for item in sorted(wanted)))
        data_disk = found[0][0] if found[0] is not None else None
        shortest: DiskShortage | None = None
        for room in found:
            if room is None:
                continue
            disk, free = room
            if free >= DISK_LOW_FREE_BYTES:
                # It has room to spare again, and not just a little over the
                # limit and back: the next time it runs out, the user is told anew.
                self._told.pop(disk, None)
            if free >= DISK_BLOCK_FREE_BYTES:
                continue
            short = DiskShortage(disk, free, DISK_BLOCK_FREE_BYTES, disk == data_disk)
            if shortest is None or (not short.data, short.free) < (not shortest.data, shortest.free):
                shortest = short
        return shortest

    async def refuse(
        self,
        lanlan_name: str,
        *,
        project: str | None = None,
        directories: Iterable[str | None] = (),
    ) -> DiskShortage | None:
        """Return what keeps new work from beginning (``shortage``), having told the user; None lets it begin."""
        from config.nekopower_settings import DISK_NOTICE_INTERVAL_SECONDS

        short = await self.shortage(project=project, directories=directories)
        if short is None or self._tell is None:
            return short
        now = self._clock()
        last = self._told.get(short.disk)
        if last is not None and now - last < DISK_NOTICE_INTERVAL_SECONDS:
            return short
        self._told[short.disk] = now
        try:
            await self._tell(lanlan_name, short)
        except asyncio.CancelledError:
            self._told.pop(short.disk, None)
            raise
        except Exception:  # noqa: BLE001 - not told this time: told with the next refusal
            self._told.pop(short.disk, None)
            logger.warning("telling the user that a disk is full failed", exc_info=True)
        return short

    async def overview(self) -> dict[str, Any]:
        """Return how the disks stand, for the console: the worst level, and each disk that is low."""
        from config.nekopower_settings import DISK_BLOCK_FREE_BYTES, DISK_LOW_FREE_BYTES

        projects: list[tuple[str, str]] = []
        if self._project_workdirs is not None:
            try:
                projects = await self._project_workdirs()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the data disk is told of all the same
                logger.debug("the projects could not be read (exc_type=%s)", type(exc).__name__)
        workdirs = sorted({workdir for _name, workdir in projects})
        data, *others = await asyncio.gather(
            self._free_in_data_root(), *(self._free_on(workdir) for workdir in workdirs)
        )
        disks: dict[str, dict[str, Any]] = {}

        def seen(room: tuple[str, int]) -> dict[str, Any]:
            disk, free = room
            return disks.setdefault(
                disk, {"disk": disk, "free": free, "level": disk_level(free), "data": False, "projects": []}
            )

        if data is not None:
            seen(data)["data"] = True
        room_in = dict(zip(workdirs, others))
        for name, workdir in projects:
            room = room_in.get(workdir)
            if room is not None:
                seen(room)["projects"].append(name)
        low = sorted(
            (item for item in disks.values() if item["level"] != LEVEL_OK), key=lambda item: item["free"]
        )
        return {
            # The one with the least room is the worst.
            "level": low[0]["level"] if low else LEVEL_OK,
            "low_bytes": DISK_LOW_FREE_BYTES,
            "block_bytes": DISK_BLOCK_FREE_BYTES,
            "disks": low,
        }
