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

"""The agents of other makers the user had the host install: fetching, checking, removing (design ``02``, section 9.4).

All of it lies below one directory in the data root, apart from whatever the
user installed themselves::

    <data root>/nekopower/agents/
    ├─ codex/<version>/          one directory for each version: the packages below
    │   ├─ node_modules/         ``node_modules``, as their makers published them,
    │   └─ installed.json        and what is started of them
    ├─ codex/<version>_desktop/  its adapter alone, which drives the Codex of the desktop app
    ├─ claude-code/<version>/
    ├─ opencode/<version>/
    ├─ node/<version>/           the Node two of them run on, fetched once
    └─ download/                 what is being fetched, and what is being removed

What is installed is written down in ``releases.py``; every file is checked
against its size and hash before it is unpacked, and nothing of it is run
while it is installed. A version is put in its place in one step when it is
whole, so that what is there can be started. An update is another directory
beside the one before: a session at work goes on in the one it began with,
and that one is removed once nobody is in the kind (``AcpKindDriver.prepare``).

Of a kind whose program the user has already, with the desktop app of its
maker, the adapter can be installed alone (``desktop.py``). Where that
program is, is not written down: it is looked for each time. One that was
installed whole goes before such an adapter, and it is what is left to
install where the desktop app is gone.

Only the user has something installed, on the page of the kind. Nothing here
takes an address, a version or a path from whoever asks.

Not among what a change of the storage location moves, as with dsh.
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import secrets
import shutil
import stat
import tarfile
import tempfile
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any

from nekopower.acp.catalog import Found, Kind, new_enough, version_of
from nekopower.acp.desktop import DesktopCopy, DesktopPrograms
from nekopower.acp.errors import AcpUnavailable
from nekopower.acp.releases import MIN_GLIBC, MIN_MACOS, NODE_BUILDS, NODE_HOSTS, NODE_VERSION, NPM_HOSTS, RELEASES, NodeBuild, Package, Release
from nekopower.downloads import CHUNK_BYTES, DownloadFailed, Progress, fetch_checked, machine_tag, remove_path, unpack_npm
from utils.asyncio_executor import to_thread_through_cancellation

logger = logging.getLogger(__name__)

INSTALLED_FILE = "installed.json"
_MODULES = "node_modules"
_NODE = "node"
_DOWNLOAD = "download"
_GONE = "gone-"
# What Windows says of a disk that is full, besides ``ENOSPC``.
_WINDOWS_DISK_FULL = (39, 112)


@dataclass(frozen=True, slots=True)
class Installed:
    """One version of a kind that is there whole."""

    directory: Path
    version: str
    engine: str
    # The Node its adapter runs on; empty where it needs none.
    node: str
    command: tuple[str, ...]
    env: Mapping[str, str]
    # Its adapter alone: the variable that tells it where the program is, which is looked for as it is used; and ``engine`` is empty till then.
    desktop: str = ""

    @property
    def name(self) -> str:
        return self.directory.name

    @property
    def shown(self) -> str:
        return self.engine or self.version


@dataclass(frozen=True, slots=True)
class Doing:
    """How far an installation is."""

    done: int
    total: int
    # What was fetched is being unpacked, which says nothing of how far it is.
    unpacking: bool = False


class AgentPrograms:
    """The agents installed below one data root: which there are, getting one, removing it."""

    def __init__(
        self, root: Path | Callable[[], Path], *, releases: Mapping[str, Release] = RELEASES,
        node: tuple[str, Mapping[str, NodeBuild]] = (NODE_VERSION, NODE_BUILDS), transport: Any = None,
        tag: Callable[[], str | None] | None = None, desktop: DesktopPrograms | None = None,
    ) -> None:
        self._source = root
        self._desktop = desktop or DesktopPrograms()
        self._releases = releases
        self._node_version, self._node_builds = node
        # An ``httpx`` transport, for tests; None uses the network.
        self._transport = transport
        self._tag_of = tag or (lambda: machine_tag(min_macos=MIN_MACOS, min_glibc=MIN_GLIBC, only_glibc=True))
        self._known_tag: tuple[str | None] | None = None
        # For each kind: held while it is installed or removed.
        self._locks: dict[str, asyncio.Lock] = {}
        # Held while the Node they share is fetched, or one nobody needs is removed.
        self._node_lock = asyncio.Lock()
        self._doing: dict[str, Doing] = {}

    # -- what there is (blocking, but for ``knows``) -------------------------

    def root(self) -> Path:
        source = self._source
        return Path(source() if callable(source) else source)

    def knows(self, kind_id: str) -> bool:
        """Whether this is a kind the host installs, on some computers at least."""
        return kind_id in self._releases

    def _tag(self) -> str | None:
        if self._known_tag is None:
            self._known_tag = (self._tag_of(),)
        return self._known_tag[0]

    def _node_program(self, version: str) -> Path:
        return self.root() / _NODE / version / ("node.exe" if os.name == "nt" else "node")

    def installed(self, kind_id: str) -> list[Installed]:
        """Return the versions of a kind that are there whole, the one to use first: that of this build, then the newest.

        Those that are an adapter alone come after the others.
        """
        try:
            directories = [item for item in (self.root() / kind_id).iterdir() if item.is_dir() and not item.is_symlink()]
        except OSError:
            return []
        there = [found for item in directories if (found := self._read(item)) is not None]
        release = self._releases.get(kind_id)
        return sorted(
            there, reverse=True,
            key=lambda item: (
                not item.desktop, release is not None and item.name in (release.name, release.adapter_name),
                version_of(item.version) or (), version_of(item.engine) or (),
            ),
        )

    def _read(self, directory: Path) -> Installed | None:
        """Return what one directory holds; None for one that is not whole (a virus scanner took its program away, say)."""
        try:
            noted = json.loads((directory / INSTALLED_FILE).read_text(encoding="utf-8"))
            version, engine, node = (str(noted.get(key) or "") for key in ("version", "engine", "node"))
            if noted.get("desktop") is True:
                needed = [self._node_program(node), _inside(directory, noted["script"])]
                return Installed(
                    directory=directory, version=version, engine="", node=node, command=tuple(map(str, needed)), env={},
                    desktop=str(noted["variable"]),
                ) if all(path.is_file() for path in needed) else None
            program, script = _inside(directory, noted["program"]), noted.get("script")
            command: tuple[str, ...] = (str(program),)
            env: dict[str, str] = {}
            needed = [program]
            if script:
                runs, path = self._node_program(node), _inside(directory, script)
                needed += [runs, path]
                command = (str(runs), str(path))
                env[str(noted["variable"])] = str(program)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None
        if not all(path.is_file() for path in needed):
            return None
        return Installed(directory=directory, version=version, engine=engine, node=node, command=command, env=env)

    def _chosen(self, kind: Kind) -> Installed | None:
        """Return the version of a kind that is used: none older than this build takes. An adapter alone, whatever there is for it to drive."""
        least = kind.requires.min_version if kind.requires is not None else ""
        for item in self.installed(kind.id):
            if new_enough(item.version, kind.min_version) and (item.desktop or new_enough(item.engine, least)):
                return item
        return None

    @staticmethod
    def _driving(item: Installed | None, copy: DesktopCopy | None) -> Installed | None:
        """Return what is used with the program it drives; None for an adapter alone that has none to drive."""
        if item is None or not item.desktop:
            return item
        return replace(item, engine=copy.version, env={item.desktop: copy.path}) if copy is not None and copy.fits else None

    def found(self, kind: Kind) -> Found | None:
        """Return how to start what the host installed of a kind, or None where there is nothing.

        Raises ``AcpUnavailable`` where its adapter is there alone, and the
        program of the desktop app is gone (``runtime_desktop_gone``) or older
        than the adapter takes.
        """
        chosen = self._chosen(kind)
        if chosen is None:
            return None
        copy = self._desktop.look(kind) if chosen.desktop else None
        item = self._driving(chosen, copy)
        if item is None:
            program, least = kind.display, kind.desktop.min_version if kind.desktop is not None else None
            if copy is not None:
                raise AcpUnavailable(
                    f"the {kind.display} of the desktop app is {copy.version}: {least} or newer is needed",
                    code="runtime_too_old", program=program, have=copy.version, need=least,
                )
            raise AcpUnavailable(
                f"the {kind.display} of the desktop app is not there any more, or does not say its version",
                code="runtime_desktop_gone", program=program, have=None, need=None,
            )
        release = self._releases.get(kind.id)
        return Found(
            command=item.command, path=str(item.directory), version=item.shown,
            # It stays the version that was checked: it is not to fetch another by itself.
            env={**item.env, **(release.env if release is not None else {})},
            settings=release.settings if release is not None else {}, managed=True, desktop=item.env.get(item.desktop, ""),
        )

    def can(self, kind: Kind) -> bool:
        """Whether a kind is made for this computer."""
        release = self._releases.get(kind.id)
        return release is not None and self._tag() in release.platforms

    def state(self, kind: Kind) -> dict[str, Any]:
        """Return what a page shows of installing a kind.

        ``can``: it is made for this computer. ``version``, ``download_bytes``
        and ``unpacked_bytes``: what would be installed whole, without what is
        there already. ``desktop``: the program the desktop app of its maker
        has, None where there is none: its ``version``; whether the adapter
        ``fits`` it; whether it is signed in to apart from the app; and, where
        it fits, the same two of the adapter alone.
        ``installed``: the version of ours that is used, None as well while
        there is an adapter alone and nothing for it to drive; ``adapter``: ours is
        an adapter alone. ``update``: what is used is not the one of this build.
        ``doing``: how far it is.
        """
        release, tag, can = self._releases.get(kind.id), self._tag(), self.can(kind)
        download = unpacked = there = None
        copy = self._desktop.look(kind)
        if can:
            download, unpacked = self._amounts(release, tag)
        if copy is not None:
            there = {
                "version": copy.version, "fits": copy.fits, "signs_in_apart": kind.desktop.signs_in_apart,
                "download_bytes": None, "unpacked_bytes": None,
            }
            if can and copy.fits:
                there["download_bytes"], there["unpacked_bytes"] = self._amounts(release, tag, desktop=True)
        chosen = self._chosen(kind)
        item = self._driving(chosen, copy)
        doing = self._doing.get(kind.id)
        return {
            "can": can,
            "version": release.shown if release is not None else None,
            "download_bytes": download,
            "unpacked_bytes": unpacked,
            "desktop": there,
            "installed": item.shown if item is not None else None,
            "adapter": chosen is not None and bool(chosen.desktop),
            "update": can and item is not None and item.name != (release.adapter_name if item.desktop else release.name),
            "doing": None if doing is None else {
                "done_bytes": doing.done, "total_bytes": doing.total, "unpacking": doing.unpacking,
            },
        }

    def _node_missing(self, release: Release) -> bool:
        return bool(release.script) and not self._node_program(self._node_version).is_file()

    def _parts(self, release: Release, tag: str, *, desktop: bool = False) -> list[Package | NodeBuild]:
        """Return what there is to fetch; with ``desktop`` for its adapter alone."""
        node = [self._node_builds[tag]] if self._node_missing(release) else []
        return [*node, *(release.common if desktop else release.packages(tag))]

    def _amounts(self, release: Release, tag: str, *, desktop: bool = False) -> tuple[int, int]:
        """Return how much there is to fetch, and how much that is once unpacked."""
        parts = self._parts(release, tag, desktop=desktop)
        return sum(part.size for part in parts), sum(part.unpacked for part in parts)

    # -- installing ----------------------------------------------------------

    async def install(self, kind: Kind, on_progress: Progress | None = None, *, desktop: bool = False) -> bool:
        """Fetch, check and unpack the version of a kind this build has; returns False where it was there already.

        With ``desktop`` its adapter alone, for the program the desktop app of
        its maker has; ``runtime_desktop_gone`` where that is not there to be used.

        Raises ``AcpUnavailable`` with a code: ``runtime_install_platform``
        (not made for this computer), ``runtime_install_network`` (no host
        delivered a file), ``runtime_install_mismatch`` (one sent another
        file), ``runtime_install_disk`` (no room; ``short``: by how many
        bytes), ``runtime_install_busy`` (another program holds a file) or
        ``runtime_install_failed``. Nothing of it is left then, nor where it
        is cancelled, but for a Node that came whole. A second call for the
        same kind waits for the first.
        """
        release = self._releases.get(kind.id)
        async with self._locks.setdefault(kind.id, asyncio.Lock()):
            tag = await asyncio.to_thread(self._tag)
            if release is None or tag not in release.platforms:
                raise AcpUnavailable(f"{kind.display} is not made for this computer", code="runtime_install_platform")
            if desktop:
                copy = await asyncio.to_thread(self._desktop.look, kind)
                if copy is None or not copy.fits:
                    # It was there as the page was drawn: the other way takes many times as much, which the user is to be told first.
                    raise AcpUnavailable(f"the desktop app has no {kind.display} that can be used", code="runtime_desktop_gone")
            packages, name = (release.common, release.adapter_name) if desktop else (release.packages(tag), release.name)
            if any(item.name == name for item in await asyncio.to_thread(self.installed, kind.id)):
                return False
            # From here on it counts as being installed, till the ``finally`` below.
            self._doing[kind.id] = Doing(0, 0)
            work: Path | None = None
            try:
                parts = await asyncio.to_thread(partial(self._parts, release, tag, desktop=desktop))
                self._doing[kind.id] = Doing(0, sum(part.size for part in parts))
                await asyncio.to_thread(self._make_room, kind, parts)
                work = await to_thread_through_cancellation(self._begin, kind.id)
                await self._fetch(kind, release, packages, tag, work, on_progress)
                await to_thread_through_cancellation(partial(self._put_in_place, kind.id, release, tag, work, desktop=desktop))
            except AcpUnavailable:
                raise
            except DownloadFailed as exc:
                raise AcpUnavailable(str(exc), code=f"runtime_install_{exc.code}") from exc
            except (OSError, tarfile.TarError, zipfile.BadZipFile, EOFError) as exc:
                raise AcpUnavailable(
                    f"{kind.display} could not be installed: {type(exc).__name__}: {exc}", code=_code_of(exc),
                ) from exc
            finally:
                self._doing.pop(kind.id, None)
                if work is not None:
                    # Whatever came of it: also half a file, when it was cancelled in the middle.
                    await to_thread_through_cancellation(remove_path, work)
            return True

    def _make_room(self, kind: Kind, parts: Sequence[Package | NodeBuild]) -> None:
        """Refuse where the disk has no room for it. Blocking.

        Each file is removed once it is unpacked: at most the largest lies beside what is in it.
        """
        root = self.root()
        root.mkdir(parents=True, exist_ok=True)
        need = sum(part.unpacked for part in parts) + max(part.size for part in parts)
        short = need - shutil.disk_usage(root).free
        if short > 0:
            raise AcpUnavailable(
                f"{kind.display} could not be installed: the disk has {short} bytes too few free",
                code="runtime_install_disk", short=short,
            )

    def _begin(self, name: str) -> Path:
        """Return a new directory to work in, and remove what a run that was cut off left of its own. Blocking."""
        download = self.root() / _DOWNLOAD
        download.mkdir(parents=True, exist_ok=True)
        for left in download.glob(f"{name}-*"):
            remove_path(left)
        self._sweep()
        return Path(tempfile.mkdtemp(prefix=f"{name}-", dir=download))

    def _sweep(self, name: str = "", *, strict: bool = False) -> None:
        """Remove what was moved aside to be removed, and could not be then (``_take_away``): of one name, or whatever there is. Blocking."""
        for left in (self.root() / _DOWNLOAD).glob(f"{_GONE}{name}-*" if name else f"{_GONE}*"):
            remove_path(left, strict=strict)

    async def _fetch(
        self, kind: Kind, release: Release, packages: Sequence[Package], tag: str, work: Path, on_progress: Progress | None,
    ) -> None:
        """Fetch the packages of a kind and the Node it runs on, and unpack them below ``work``."""
        before = 0

        def told(fetched: int, _size: int = 0) -> None:
            now = self._doing[kind.id]
            # Another may have fetched the Node meanwhile that was counted here.
            self._doing[kind.id] = replace(now, done=min(before + fetched, now.total), unpacking=False)
            if on_progress is not None:
                on_progress(min(before + fetched, now.total), now.total)

        if release.script:
            missing = await asyncio.to_thread(self._node_missing, release)
            async with self._node_lock:
                if await asyncio.to_thread(self._node_missing, release):
                    await self._fetch_node(tag, told)
            if missing:
                before += self._node_builds[tag].size
                told(0)
        for package in packages:
            archive = work / "package.tgz"
            await fetch_checked(
                [(host, f"{host}/{package.path}") for host in NPM_HOSTS], archive, size=package.size,
                digest=package.digest, algorithm="sha512", what=package.name, transport=self._transport, on_progress=told,
            )
            before += package.size
            told(0)
            self._doing[kind.id] = replace(self._doing[kind.id], unpacking=True)
            await to_thread_through_cancellation(unpack_npm, archive, work / "whole" / _MODULES / package.name)
            await to_thread_through_cancellation(remove_path, archive)

    async def _fetch_node(self, tag: str, told: Progress) -> None:
        """Fetch the Node the adapters run on; called with its lock held."""
        build = self._node_builds[tag]
        work = await to_thread_through_cancellation(self._begin, _NODE)
        try:
            archive = work / build.file
            await fetch_checked(
                [(host, f"{host}/v{self._node_version}/{build.file}") for host in NODE_HOSTS], archive, size=build.size,
                digest=build.sha256, what="Node", transport=self._transport, on_progress=told,
            )
            await to_thread_through_cancellation(self._put_node_in_place, archive, work / "whole")
        finally:
            await to_thread_through_cancellation(remove_path, work)

    def _put_node_in_place(self, archive: Path, whole: Path) -> None:
        """Take the program and its licence out of a release of Node, and put them where they are kept. Blocking."""
        target = self._node_program(self._node_version)
        whole.mkdir()
        top = archive.name.removesuffix(".zip").removesuffix(".tar.gz")
        wanted = {f"{top}/LICENSE": "LICENSE", f"{top}/node.exe" if archive.suffix == ".zip" else f"{top}/bin/node": target.name}
        if archive.suffix == ".zip":
            with zipfile.ZipFile(archive) as bundle:
                for inside, name in wanted.items():
                    try:
                        source = bundle.open(inside)
                    except KeyError as exc:
                        raise zipfile.BadZipFile(f"{inside} is not in it") from exc
                    with source, open(whole / name, "wb") as sink:
                        shutil.copyfileobj(source, sink, CHUNK_BYTES)
        else:
            with tarfile.open(archive, "r:gz") as bundle:
                for inside, name in wanted.items():
                    try:
                        source = bundle.extractfile(inside)
                    except KeyError as exc:
                        raise tarfile.TarError(f"{inside} is not in it") from exc
                    if source is None:
                        raise tarfile.TarError(f"{inside} is no file")
                    with source, open(whole / name, "wb") as sink:
                        shutil.copyfileobj(source, sink, CHUNK_BYTES)
        _runnable(whole / target.name)
        self._swap_in(whole, target.parent)

    def _put_in_place(self, kind_id: str, release: Release, tag: str, work: Path, *, desktop: bool = False) -> None:
        """Write down what is started of what was unpacked, and move it to where it is kept. Blocking."""
        whole = work / "whole"
        package, inside = release.platforms[tag]
        program = "" if desktop else f"{_MODULES}/{package.name}/{inside}"
        script = f"{_MODULES}/{release.script}" if release.script else ""
        for needed in filter(None, (program, script)):
            if not (whole / needed).is_file():
                # Not in what its maker published, or taken away since.
                raise AcpUnavailable(f"{needed} is not among what was unpacked", code="runtime_install_failed")
        if program:
            _runnable(whole / program)
        (whole / INSTALLED_FILE).write_text(
            json.dumps({
                "version": release.version, "engine": "" if desktop else release.engine, "platform": tag, "program": program,
                "node": self._node_version if script else "", "script": script, "variable": release.variable,
                "packages": {item.name: item.version for item in (release.common if desktop else release.packages(tag))},
                "desktop": desktop, "installed_at": time.time(),
            }, indent=1),
            encoding="utf-8",
        )
        self._swap_in(whole, self.root() / kind_id / (release.adapter_name if desktop else release.name))

    def _swap_in(self, whole: Path, directory: Path) -> None:
        """Move something whole to its place, over what is left there of one that is not. Blocking."""
        from utils.file_utils import replace_with_busy_retry

        directory.parent.mkdir(parents=True, exist_ok=True)
        if directory.exists():
            # Out of the way in one step; it goes with the directory of this work.
            replace_with_busy_retry(directory, whole.with_name("broken"))
        replace_with_busy_retry(whole, directory)

    # -- removing ------------------------------------------------------------

    async def uninstall(self, kind: Kind) -> None:
        """Remove what the host installed of a kind, and the Node nobody needs then.

        Its accounts and what was said in it are elsewhere and stay. Whoever
        calls this makes sure that no session is in it; where a program of it
        runs all the same, ``AcpUnavailable`` (``runtime_install_busy``) is
        raised and nothing is removed. It is raised as well where the kind is
        gone and some of its files are not: called again, those are removed.
        """
        async with self._locks.setdefault(kind.id, asyncio.Lock()):
            try:
                await to_thread_through_cancellation(self._sweep, kind.id, strict=True)
                await to_thread_through_cancellation(self._take_away, kind.id, self.root)
            except OSError as exc:
                raise AcpUnavailable(
                    f"{kind.display} could not be removed: {type(exc).__name__}: {exc}", code="runtime_install_busy",
                ) from exc
            await self._drop_nodes()

    async def tidy(self, kind: Kind) -> None:
        """Remove the versions of a kind that are used no more. To be called with no session in it; never raises for one that stays.

        Nothing where it is being installed right now: that may take minutes, and whoever calls this does not wait for it.
        """
        lock = self._locks.setdefault(kind.id, asyncio.Lock())
        if lock.locked():
            return
        async with lock:
            await to_thread_through_cancellation(self._take_away_old, kind)
            await self._drop_nodes()

    def _take_away(self, name: str, place: Callable[[], Path]) -> None:
        """Remove one directory below a place: moved aside whole first, which fails while a program in it runs. Blocking.

        Raises ``OSError`` then, and where some of what was moved aside is held by another program (``_sweep``).
        """
        from utils.file_utils import replace_with_busy_retry

        directory = place() / name
        if not directory.exists():
            return
        download = self.root() / _DOWNLOAD
        download.mkdir(parents=True, exist_ok=True)
        # In one step: whatever has such a name is there to be removed, whoever comes upon it (``_sweep``).
        aside = download / f"{_GONE}{directory.relative_to(self.root()).parts[0]}-{secrets.token_hex(4)}"
        replace_with_busy_retry(directory, aside)
        remove_path(aside, strict=True)

    def _take_away_old(self, kind: Kind) -> None:
        # An adapter stays where the desktop app is gone or did not say its version just now: it may be back the next time.
        release, used = self._releases.get(kind.id), self._chosen(kind)
        kept = {release.name if release is not None else "", used.name if used is not None else ""}
        self._sweep()
        self._take_away_others(self.root() / kind.id, kept)

    def _take_away_others(self, place: Path, kept: set[str]) -> None:
        try:
            names = [item.name for item in place.iterdir() if item.name not in kept]
        except OSError:
            return
        for name in names:
            try:
                self._take_away(name, lambda: place)
            except OSError:
                logger.info("%s is still in use and stays for now", f"{place.name}/{name}")

    async def _drop_nodes(self) -> None:
        if self._node_lock.locked():
            # One is being fetched for another kind, which may take minutes: what nobody needs goes the next time.
            return
        async with self._node_lock:
            await to_thread_through_cancellation(self._take_away_nodes)

    def _take_away_nodes(self) -> None:
        """Remove every Node no kind runs on; the one of this build stays while something is being installed. Blocking."""
        # Looked at first: one that is put in its place in between is among what is there then.
        doing = bool(self._doing)
        needed = {item.node for kind_id in self._releases for item in self.installed(kind_id)}
        if doing:
            needed.add(self._node_version)
        self._sweep()
        self._take_away_others(self.root() / _NODE, needed)


def _inside(directory: Path, path: Any) -> Path:
    """Return a path noted of an installation; ``ValueError`` for one that leads out of it."""
    whole = os.path.normpath(os.path.join(directory, str(path)))
    if os.path.commonpath([os.path.normpath(directory), whole]) != os.path.normpath(directory):
        raise ValueError(path)
    return Path(whole)


def _runnable(path: Path) -> None:
    if os.name != "nt":
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _code_of(exc: Exception) -> str:
    """Return the code of what went wrong with the files of an installation."""
    if isinstance(exc, OSError) and (exc.errno in (errno.ENOSPC, errno.EDQUOT) or getattr(exc, "winerror", None) in _WINDOWS_DISK_FULL):
        return "runtime_install_disk"
    return "runtime_install_busy" if isinstance(exc, PermissionError) else "runtime_install_failed"
