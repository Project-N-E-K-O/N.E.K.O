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

"""The plugins of one dsh installation: adding, removing and switching them, and what is known of them.

A dsh plugin is an npm package that declares a ``dsh.bundle``. Which ones dsh
loads is a list in its profile's ``package.json`` (``dsh.profile.bundles``);
``dsh plugin add`` has pnpm install a package and puts it on that list, and
``remove`` takes both away. The optional plugins inside dsh's own program
(``DSH_OFFICIAL_PLUGINS``) only have to be put on it. dsh reads the list when
it starts and at no other time: after a change it is started again
(``_apply``), at once when no commission is in it, otherwise when the last
one has left it or the user asks for it.

**A plugin runs inside the dsh process, with everything that process may do
and without a sandbox.** Nothing is added or switched on for the first time
unless the caller says that the user was told so and agreed (``confirmed``).
What they agreed to is noted in ``plugins.json`` (``_confirm``), and only a
dsh whose plugins are all noted there is let do more than work on the files of
a commission (``profile.has_only_confirmed_plugins``). So a plugin added past
the host, by hand or by a command the user did not see, does not slip in:
commissions in dsh lose their commands until the user confirms it too, by
switching it on here, or removes it.

Two ways lead here: the console (``app/agent_server/api_console.py``) and the
command a task agent in dsh has (``plugin_command``), which hands its
arguments to the host. One operation runs at a time. One that fails, is
stopped or takes too long leaves the list of packages as it was.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import logging
import os
import re
import stat
import sys
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nekopower.dsh import pnpm, profile
from nekopower.dsh.download import remove_path
from nekopower.dsh.plugin_command import HARMLESS_COMMANDS, LISTING_COMMANDS, LOCAL_COMMANDS, adding_calls
from nekopower.dsh.profile import OWN_BUNDLES, PROFILE, REGISTRY_FILE, DshPluginError, DshUnavailable, PluginState
from utils.asyncio_executor import to_thread_through_cancellation

logger = logging.getLogger(__name__)

# What the console asks for; what a task agent's command asks for is a ``COMMAND_ACTION``.
ACTIONS: tuple[str, ...] = ("install", "remove", "enable", "disable", "restart")
COMMAND_ACTION = "command"

# A package of the npm registry: its name and, behind an ``@``, a version, a range of one word or a tag.
# Nothing else pnpm would take (an address, a repository, an option, an alias) gets through.
_PACKAGE = re.compile(
    r"(?P<name>(?:@[a-z0-9~-][a-z0-9._~-]*/)?[a-z0-9~][a-z0-9._~-]*)(?:@[0-9A-Za-z^~*][0-9A-Za-z.^~*+_-]*)?"
)
_NAME_LENGTH = 214  # npm's own limit
# The pnpm commands that are followed by the packages to add.
_ADDING_COMMANDS = ("add", "install", "i")
# A path that is meant from where the command runs: one that starts with a dot, or any behind ``file:``
# or ``link:`` that is not whole.
# A path that cannot be told where it leads from what the user was shown: on a drive but from whatever directory
# is current there, from a home directory, or behind a name the package is to have (``mine@file:../x``), which
# pnpm takes from the directory of the profile.
_UNPLACED = re.compile(
    r"(?:[^\s:]+@)?(?:(?:file|link):)?(?:[A-Za-z]:(?![/\\])|~)|[^\s:]+@(?:(?:file|link):(?![/\\]|[A-Za-z]:[/\\])|\.)"
)
# On Windows also one from the root of whatever drive is current: a slash in front, unless it is the first of two
# that a server and its share follow (``\\server\share``).
_ROOTED = re.compile(r"(?:[^\s:]+@)?(?:(?:file|link):)?[/\\](?![/\\][^/\\]+[/\\][^/\\])")
# A name given to what follows it (``mine@file:/x``, ``mine@npm:other``): what the package is installed as.
_ALIAS = re.compile(r"((?:@[^\s/@]+/)?[^\s/@:]+)@(?![0-9A-Za-z^~*][0-9A-Za-z.^~*+_-]*$)")
_RELATIVE = re.compile(r"(file:|link:)(?![/\\]|[A-Za-z]:)(.+)|()(\.{1,2}(?:[/\\].*)?)")
_SKIPPED = re.compile(r'skipping profile bundle ("(?:[^"\\]|\\.)*"): (.*)')
_LAYER = re.compile(r"# == (.+)")
_LOCK_POLL_SECONDS = 0.05
# How long a stopped dsh and its pnpm get to be gone.
_STOP_SECONDS = 15.0
# How much of what dsh said is told with an error.
_SAID_CHARS = 1500

# What dsh and pnpm say of a package that cannot be used, whichever registry it comes from: no other is tried.
_REFUSALS: tuple[tuple[str, str], ...] = (
    ("is incompatible with dsh", "dsh_plugin_incompatible"),
    ("ERR_PNPM_IGNORED_BUILDS", "dsh_plugin_build_scripts"),
    ("ERR_PNPM_NO_MATURE_MATCHING_VERSION", "dsh_plugin_too_new"),
    ("ERR_PNPM_UNSUPPORTED_PLATFORM", "dsh_plugin_platform"),
)
# Another registry may have what this one has not.
_FAILURES: tuple[tuple[str, str], ...] = (
    ("ERR_PNPM_FETCH_404", "dsh_plugin_not_found"),
    ("ERR_PNPM_NO_MATCHING_VERSION", "dsh_plugin_not_found"),
    ("ERR_PNPM_META_FETCH_FAIL", "dsh_plugin_network"),
    ("ERR_PNPM_TARBALL", "dsh_plugin_network"),
    ("ERR_PNPM_FETCH", "dsh_plugin_network"),
)


@dataclass(slots=True)
class Operation:
    """One change of the plugins, as a page shows it; the last one stays until the next begins."""

    action: str
    package: str
    # "running", "done", "failed" or "cancelled".
    state: str = "running"
    # What it is at: "starting", "pnpm" (being fetched), "packages" (dsh and pnpm at work), "checking"
    # (what dsh loads), "applying" (dsh being ended). Adding and removing can be stopped until "applying".
    phase: str = "starting"
    downloaded_bytes: int | None = None
    download_bytes: int | None = None
    error_code: str | None = None
    error: str | None = None
    # Whether dsh was ended for it, so that the next commission has it: False while one is in dsh.
    applied: bool | None = None
    started_at: float = 0.0
    finished_at: float | None = None


@dataclass(slots=True)
class _Loads:
    """What dsh said of the plugins it was asked about: which it loads, and why it skips the others."""

    of: tuple[PluginState, ...]
    layers: frozenset[str] = frozenset()
    skipped: dict[str, str] = field(default_factory=dict)
    # Why dsh would not start with them at all.
    broken: str | None = None
    # When it gave no answer in time (monotonic), which says nothing about them.
    unanswered_at: float | None = None


@dataclass(slots=True)
class _Saved:
    """The files an operation writes, as they were before it: pnpm's two, and the note of what was confirmed."""

    files: dict[Path, bytes | None]
    sources: dict[str, str]
    # The ``package.json`` of each package that was installed.
    installed: dict[str, dict[str, Any]]


class DshPlugins:
    """The plugins of one ``DshInstallation``."""

    def __init__(self, installation: Any, *, transport: Any = None) -> None:
        self._installation = installation
        # An ``httpx`` transport, for tests; None uses the network.
        self._transport = transport
        # Ends dsh so that it starts with what is on now: given whether to do so although a commission is in
        # it; returns whether it was ended. Without a host nothing runs, and the next start reads the list.
        self._end_dsh: Callable[[bool], Awaitable[bool]] | None = None
        self._operation: Operation | None = None
        self._task: asyncio.Task[None] | None = None
        # The part of the operation that can be stopped, and whether it has been told to.
        self._part: asyncio.Task[Any] | None = None
        self._part_stopped = False
        self._loads: _Loads | None = None
        self._looking: asyncio.Task[None] | None = None
        # Held while dsh is asked what it loads, from wherever: its program is not to be removed under it.
        self._check_lock = asyncio.Lock()
        # What the user allowed to be added by a command, until that command asks for it: when, where it was
        # to run, and its arguments.
        self._approved: list[tuple[float, str, tuple[str, ...]]] = []

    def bind(self, end_dsh: Callable[[bool], Awaitable[bool]]) -> None:
        """Set what ends dsh for a change of the plugins to count (``_end_dsh``)."""
        self._end_dsh = end_dsh

    # -- files (all of this is blocking) -----------------------------------

    def registry(self) -> Path:
        return self._installation.root() / REGISTRY_FILE

    def _directory(self) -> Path:
        return profile.profile_dir(self._installation.home())

    def _manifest(self) -> dict[str, Any]:
        """Return the profile's ``package.json``; raises ``DshPluginError`` for one that cannot be read."""
        try:
            package = json.loads((self._directory() / "package.json").read_text(encoding="utf-8"))
            bundles = package["dsh"]["profile"]["bundles"]
            if isinstance(bundles, list) and all(isinstance(name, str) for name in bundles):
                return package
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise DshPluginError("dsh_plugin_profile", f"the plugin list of dsh cannot be read: {exc}") from exc
        raise DshPluginError("dsh_plugin_profile", "the plugin list of dsh cannot be read: it is no list of names")

    def state(self) -> tuple[PluginState, ...]:
        """Return the plugins dsh would be started with now."""
        return profile.plugin_state(self._installation.home(), self.registry())

    def _confirm(self, plugins: dict[str, str | None]) -> None:
        """Note plugins the user agreed to, each with where it is from."""
        now = time.time()
        self._rewrite_registry(
            lambda noted: noted.update({name: {"source": source, "confirmed_at": now} for name, source in plugins.items()})
        )

    def _forget(self, names: Collection[str]) -> None:
        """Drop what was noted of plugins that are gone: added again, they are confirmed again."""
        if names:
            self._rewrite_registry(lambda noted: [noted.pop(name, None) for name in names])

    def _rewrite_registry(self, change: Callable[[dict[str, Any]], Any]) -> None:
        from utils.file_utils import atomic_write_json

        path = self.registry()
        # Only what counts as confirmed is kept; an entry that cannot be made out is none, and is not written back.
        counted = profile.confirmed_plugins(path)
        noted = json.loads(path.read_text(encoding="utf-8"))["plugins"] if counted else {}
        kept = {name: noted[name] for name in counted}
        change(kept)
        atomic_write_json(path, {"plugins": kept})

    def forget_all(self) -> None:
        """Drop every confirmation; for an uninstall that removes the plugins themselves."""
        remove_path(self.registry(), strict=True)

    def _save(self) -> _Saved:
        directory = self._directory()
        files: dict[Path, bytes | None] = {}
        for path in (directory / "package.json", directory / "pnpm-lock.yaml", self.registry()):
            try:
                files[path] = path.read_bytes()
            except FileNotFoundError:
                files[path] = None
        sources = profile.dependencies_of(self._manifest())
        return _Saved(files, sources, self._installed(sources))

    def _installed(self, names: Iterable[str]) -> dict[str, dict[str, Any]]:
        home = self._installation.home()
        return {name: profile.installed_manifest(home, name) for name in names}

    def _undo_packages(self, saved: _Saved) -> None:
        """Undo what dsh and pnpm wrote in an operation that failed.

        Needed even when it looks as if nothing was installed: pnpm keeps a
        package whose install script it did not run among the dependencies,
        and then fails every later command over it. What it added to
        ``node_modules`` it takes away itself, the next time it runs; what it
        replaced there is ``_undo``'s.
        """
        from utils.file_utils import atomic_write_bytes

        directory = self._directory()
        with _profile_lock(directory):
            for path, data in saved.files.items():
                if data is None:
                    remove_path(path, strict=True)
                elif not path.is_file() or path.read_bytes() != data:
                    atomic_write_bytes(path, data)
        # Names the pnpm that was running when dsh was stopped, which is gone as well.
        remove_path(directory / ".plugin-manager" / "run.json")
        self._tidy()

    def _switch(self, name: str, on: bool) -> bool:
        """Put a plugin on dsh's list, behind the others, or take it off; returns whether that changed anything."""
        from utils.file_utils import atomic_write_bytes

        directory = self._directory()
        with _profile_lock(directory):
            package = self._manifest()
            bundles = package["dsh"]["profile"]["bundles"]
            if (name in bundles) is on:
                return False
            package["dsh"]["profile"]["bundles"] = [*bundles, name] if on else [item for item in bundles if item != name]
            # As dsh writes it.
            text = json.dumps(package, ensure_ascii=False, indent=2) + "\n"
            atomic_write_bytes(directory / "package.json", text.encode("utf-8"))
        return True

    def _tidy(self) -> None:
        """Remove what dsh and pnpm leave behind: old logs, links to packages that are gone, an empty install."""
        from config.nekopower_settings import DSH_PLUGIN_LOGS_KEPT

        directory = self._directory()
        try:
            logs = list((directory / ".plugin-manager" / "logs").glob("operation-*"))
            logs.sort(key=lambda item: item.stat().st_mtime, reverse=True)
        except OSError:
            logs = []
        for old in logs[DSH_PLUGIN_LOGS_KEPT:]:
            remove_path(old)
        try:
            wanted = profile.dependencies_of(self._manifest())
        except DshPluginError:
            return
        modules = directory / "node_modules"
        if not wanted:
            remove_path(modules)
            remove_path(directory / "pnpm-lock.yaml")
            return
        for name, path in _packages_in(modules):
            if name not in wanted and _is_link(path):
                with contextlib.suppress(OSError):
                    os.unlink(path)

    # -- what is known -----------------------------------------------------

    def listing(self, running: Iterable[tuple[PluginState, ...]] = ()) -> list[dict[str, Any]]:
        """Blocking: return the plugins added to dsh; ``running`` is what each dsh process was started with.

        Read from the files of dsh's profile; no dsh process is needed. A
        plugin runs inside the dsh process with everything that process may
        do, and without a sandbox: whoever shows this list, or adds to it,
        has to say so.
        """
        from config.nekopower_settings import DSH_OFFICIAL_PLUGINS

        try:
            package = self._manifest()
        except DshPluginError:
            return []
        home = self._installation.home()
        sources = profile.dependencies_of(package)
        enabled = [name for name in package["dsh"]["profile"]["bundles"] if name not in OWN_BUNDLES]
        confirmed = profile.confirmed_plugins(self.registry())
        state = self.state()
        now = {plugin[0]: plugin for plugin in state}
        started = [{plugin[0]: plugin for plugin in process} for process in running]
        loads = self._loads if self._loads is not None and self._loads.of == state else None
        listed = []
        for name in dict.fromkeys([*sources, *enabled]):
            if name in OWN_BUNDLES:
                continue
            source = sources.get(name)
            if source is None:
                origin = "official" if name in DSH_OFFICIAL_PLUGINS else "unknown"
            else:
                origin = "local" if source.startswith(("link:", "file:")) else "package"
            load, reason = _load_of(name, loads) if name in enabled else (None, None)
            listed.append(
                {
                    "name": name,
                    # As it was asked for: a range of versions, or where it is.
                    "version": source or "",
                    "installed_version": str(profile.installed_manifest(home, name).get("version") or "") or None,
                    "source": origin,
                    "enabled": name in enabled,
                    "confirmed": name in confirmed and confirmed[name] == source,
                    "load": load,
                    "load_error": reason,
                    "pending_restart": any(process.get(name) != now.get(name) for process in started),
                }
            )
        return listed

    def overview(self, running: Iterable[tuple[PluginState, ...]] = ()) -> dict[str, Any]:
        """Blocking: return all a page shows of the plugins."""
        from config.nekopower_settings import DSH_OFFICIAL_PLUGINS

        processes = list(running)
        plugins = self.listing(processes)
        enabled = {plugin["name"] for plugin in plugins if plugin["enabled"]}
        home = self._installation.home()
        state = self.state()
        return {
            "plugins": plugins,
            "official_plugins": [{"name": name, "enabled": name in enabled} for name in DSH_OFFICIAL_PLUGINS],
            "plugin_operation": dataclasses.asdict(self._operation) if self._operation is not None else None,
            # A dsh that is running was started with others than these.
            "plugins_pending_restart": any(process != state for process in processes),
            # False: something in dsh's profile was not confirmed to the host, and a commission in dsh can only
            # work on the files of its directory. A profile dsh has yet to make holds nothing of the kind.
            "plugins_confirmed": not profile.profile_dir(home).exists()
            or profile.has_only_confirmed_plugins(home, self.registry()),
            # What the first plugin that is fetched costs on top of itself; None: no pnpm is built for this system.
            "pnpm_bytes": self._pnpm_bytes(),
        }

    def _pnpm_bytes(self) -> int | None:
        files = pnpm.files_for(self._installation.platform())
        if files is None:
            return None
        return 0 if pnpm.ready(self._installation.root()) else sum(int(item["size"]) for item in files)

    async def look(self) -> None:
        """Have dsh say what it loads, behind the caller, when that is not known of the plugins that are on."""
        from config.nekopower_settings import DSH_PLUGIN_LOOK_AGAIN_SECONDS

        state = await asyncio.to_thread(self.state)
        if not state or self.busy or self._installation.changing:
            return
        if self._loads is not None and self._loads.of == state:
            unanswered_at = self._loads.unanswered_at
            if unanswered_at is None or time.monotonic() - unanswered_at < DSH_PLUGIN_LOOK_AGAIN_SECONDS:
                return
        if self._looking is None or self._looking.done():
            self._looking = asyncio.ensure_future(self._look_quietly())

    async def _look_quietly(self) -> None:
        try:
            await self._check()
        except DshUnavailable:
            logger.debug("dsh is gone, its plugins were not looked at")

    async def _check(self) -> _Loads:
        """Have dsh say what it would load if it were started now, without starting it."""
        async with self._check_lock:
            if self._installation.changing:
                raise DshUnavailable("dsh is being installed or removed")
            return await self._check_now()

    async def _check_now(self) -> _Loads:
        from config.nekopower_settings import DSH_PLUGIN_CHECK_SECONDS

        state = await asyncio.to_thread(self.state)
        try:
            code, said, complaints = await self._dsh(["--profile", PROFILE, "--dump-config"], within=DSH_PLUGIN_CHECK_SECONDS)
        except (TimeoutError, OSError) as exc:
            logger.warning("dsh did not say what it loads (exc_type=%s)", type(exc).__name__)
            loads = _Loads(state, unanswered_at=time.monotonic())
        else:
            if code == 0:
                layers = {name for line in _LAYER.findall(said) for name in re.split(r", patched by |, ", line.strip())}
                skipped = {json.loads(name): reason.strip() for name, reason in _SKIPPED.findall(complaints)}
                loads = _Loads(state, frozenset(layers), skipped)
            else:
                loads = _Loads(state, broken=_tail(complaints or said) or f"dsh ended with code {code}")
        self._loads = loads
        return loads

    # -- operations --------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self, action: str, package: str = "", *, confirmed: bool = False) -> Operation:
        """Begin an operation and return it; how it goes is read from ``overview``.

        ``install`` takes a package of the npm registry (a name, maybe with a
        version) or the path of a directory on this computer, the others the
        name of a plugin (``restart`` none). Raises ``DshPluginError`` when it
        cannot begin, and then nothing is done: among others when something
        would be switched on that the user has not confirmed and ``confirmed``
        is not set.
        """
        if action not in ACTIONS:
            raise ValueError(f"unknown action {action!r}")
        if not await asyncio.to_thread(self._installation.installed):
            raise DshPluginError("dsh_not_installed", "dsh is not installed")
        if action == "install":
            name, argument = await asyncio.to_thread(_parse_package, package)
            if not confirmed:
                raise _unconfirmed(package)
            return self._begin(action, package, lambda operation: self._install(operation, name, argument))
        if action == "restart":
            return self._begin(action, "", self._restart)
        self._refuse_when_busy()
        try:
            await self._ready_profile()
        except DshUnavailable as exc:
            raise DshPluginError("dsh_plugin_busy", str(exc)) from exc
        if action == "remove":
            await asyncio.to_thread(self._removable, package)
            return self._begin(action, package, lambda operation: self._remove(operation, package))
        if action == "enable":
            source = await asyncio.to_thread(self._enablable, package, confirmed)
            return self._begin(action, package, lambda operation: self._enable(operation, package, source))
        await asyncio.to_thread(self._known, package)
        return self._begin(action, package, lambda operation: self._disable(operation, package))

    def _refuse_when_busy(self) -> None:
        if self.busy:
            raise DshPluginError("dsh_plugin_busy", "another change of the plugins is under way")
        if self._installation.changing:
            raise DshPluginError("dsh_plugin_busy", "dsh itself is being installed or removed")

    def _begin(self, action: str, package: str, work: Callable[[Operation], Awaitable[None]]) -> Operation:
        """Start an operation; nothing is awaited between the look whether it may and its being the one under way."""
        self._refuse_when_busy()
        operation = Operation(action, package, started_at=time.time())
        self._operation = operation
        self._task = asyncio.ensure_future(self._carry_out(operation, work))
        return operation

    async def _carry_out(self, operation: Operation, work: Callable[[Operation], Awaitable[None]]) -> None:
        try:
            await work(operation)
            operation.state = "done"
        except asyncio.CancelledError:
            operation.state, operation.error_code = "cancelled", "dsh_plugin_cancelled"
            raise
        except DshPluginError as exc:
            operation.state = "cancelled" if exc.code == "dsh_plugin_cancelled" else "failed"
            operation.error_code, operation.error = exc.code, str(exc)
        except Exception as exc:  # noqa: BLE001 - shown to whoever asked for it, with the reason
            operation.state, operation.error_code = "failed", "dsh_plugin_failed"
            operation.error = f"{type(exc).__name__}: {exc}"
            logger.warning("changing the plugins of dsh failed", exc_info=True)
        finally:
            operation.finished_at = time.time()

    def cancel(self) -> bool:
        """Stop the operation under way; returns False when there is none, or it is past what can be stopped.

        What it had changed is put back before it counts as over.
        """
        if self._part is None or self._part.done() or self._part_stopped:
            return False
        # Once only: a second time would cut short how it cleans up.
        self._part_stopped = True
        self._part.cancel()
        return True

    async def _stoppable(self, work: Awaitable[None]) -> None:
        """Await ``work``, which ``cancel`` and the time an operation may take end."""
        from config.nekopower_settings import DSH_PLUGIN_SECONDS

        self._part_stopped = False
        part = self._part = asyncio.ensure_future(work)
        late = False
        try:
            await asyncio.wait({part}, timeout=DSH_PLUGIN_SECONDS)
            late = self.cancel()
            await asyncio.wait({part})
        except asyncio.CancelledError:
            # The host is shutting down.
            self.cancel()
            await asyncio.wait({part})
            raise
        finally:
            self._part = None
        if part.cancelled():
            if late:
                raise DshPluginError("dsh_plugin_timeout", f"it was stopped after {DSH_PLUGIN_SECONDS:.0f} seconds")
            raise DshPluginError("dsh_plugin_cancelled", "it was stopped")
        part.result()

    async def stop_looking(self) -> None:
        """End a dsh that is only asked what it loads, and wait for one asked so otherwise: its program is about to go.

        Called with dsh being removed (``changing``), so that no other is asked afterwards.
        """
        if self._looking is not None and not self._looking.done():
            self._looking.cancel()
            await asyncio.wait({self._looking})
        async with self._check_lock:
            pass

    async def _loads_now(self) -> _Loads:
        """Return what dsh says it loads as things are; asked only when that is not known."""
        state = await asyncio.to_thread(self.state)
        if self._loads is not None and self._loads.of == state and self._loads.unanswered_at is None:
            return self._loads
        return await self._check()

    async def settled(self) -> None:
        """Wait until no operation is under way."""
        if self._task is not None:
            await asyncio.wait({self._task})

    async def aclose(self) -> None:
        """Stop what is under way and wait for it: no pnpm outlives the host."""
        self.cancel()
        await self.stop_looking()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.wait({self._task})

    async def _install(self, operation: Operation, name: str, argument: str) -> None:
        async def packages() -> None:
            await self._ready_profile()
            await self._packages(operation, ["add", argument], confirmed=True, target=name)

        await self._stoppable(packages())
        await self._apply(operation)

    async def _remove(self, operation: Operation, name: str) -> None:
        await self._stoppable(self._packages(operation, ["remove", name], confirmed=False))
        await self._apply(operation)

    async def _enable(self, operation: Operation, name: str, source: str | None) -> None:
        # Whether dsh started before: if not, that this keeps it from starting cannot be told.
        before = await self._loads_now()
        # Noted first: the other way round, a host that ended in between
        # would leave dsh with a plugin nobody confirmed.
        await to_thread_through_cancellation(self._confirm, {name: source})
        switched = await to_thread_through_cancellation(self._switch, name, True)
        operation.phase = "checking"
        loads = await self._check()
        if loads.broken is not None and not switched:
            # It was on already: whatever keeps dsh from starting, it is not this.
            raise DshPluginError("dsh_plugin_breaks_dsh", f"dsh does not start with the plugins that are on: {loads.broken}")
        if loads.broken is not None and before.broken is None:
            await to_thread_through_cancellation(self._switch, name, False)
            await self._check()
            raise DshPluginError(
                "dsh_plugin_breaks_dsh", f"dsh does not start with it, so it was switched off again: {loads.broken}"
            )
        # (When dsh did not start before either, it stays as asked; what dsh says is shown with the plugins.)
        await self._apply(operation)

    async def _disable(self, operation: Operation, name: str) -> None:
        # What the user confirmed stays confirmed: it is switched on again without asking.
        await to_thread_through_cancellation(self._switch, name, False)
        operation.phase = "checking"
        await self._check()
        await self._apply(operation)

    async def _restart(self, operation: Operation) -> None:
        operation.phase = "applying"
        if self._end_dsh is not None:
            operation.applied = await self._end_dsh(True)
        operation.phase = "checking"
        await self._check()

    async def _apply(self, operation: Operation) -> None:
        """Have dsh started anew with what is on now, unless a commission is in it: then that waits."""
        operation.phase = "applying"
        if self._end_dsh is None:
            return
        try:
            operation.applied = await self._end_dsh(False)
        except Exception:  # noqa: BLE001 - the change itself is made; it counts from the next start on
            operation.applied = False
            logger.warning("dsh could not be ended for a change of its plugins", exc_info=True)

    # -- what may be done (blocking) ---------------------------------------

    def _known(self, name: str) -> str | None:
        """Return where a plugin is from; raises ``DshPluginError`` for one dsh does not have."""
        from config.nekopower_settings import DSH_OFFICIAL_PLUGINS

        package = self._manifest()
        sources = profile.dependencies_of(package)
        if name not in OWN_BUNDLES and (
            name in sources or name in DSH_OFFICIAL_PLUGINS or name in package["dsh"]["profile"]["bundles"]
        ):
            return sources.get(name)
        raise DshPluginError("dsh_plugin_unknown", f"dsh has no plugin {name!r}")

    def _removable(self, name: str) -> None:
        from config.nekopower_settings import DSH_OFFICIAL_PLUGINS

        if self._known(name) is None:
            if name in DSH_OFFICIAL_PLUGINS:
                raise DshPluginError("dsh_plugin_official", f"{name} is part of dsh: it can only be switched off")
            raise DshPluginError("dsh_plugin_unknown", f"{name!r} is on the list but not installed: switch it off")

    def _enablable(self, name: str, confirmed: bool) -> str | None:
        from config.nekopower_settings import DSH_OFFICIAL_PLUGINS

        source = self._known(name)
        if source is not None:
            self._usable(name)
        elif name not in DSH_OFFICIAL_PLUGINS:
            raise DshPluginError("dsh_plugin_unknown", f"{name!r} is not installed")
        known = profile.confirmed_plugins(self.registry())
        if not confirmed and (name not in known or known[name] != source):
            raise _unconfirmed(name)
        return source

    def _usable(self, name: str) -> None:
        """Raise ``DshPluginError`` unless an installed package is a plugin for this system.

        dsh installs a package that is none and only warns, and the version
        in use does not look at the systems a plugin says it is for.
        """
        bundle = _bundle_of(profile.installed_manifest(self._installation.home(), name))
        if bundle is None:
            raise DshPluginError("dsh_plugin_not_bundle", f"{name} is no dsh plugin: it declares no dsh.bundle")
        platforms = bundle.get("platforms")
        # ``sys.platform`` names the three systems dsh runs on as Node.js does.
        if platforms is not None and (not isinstance(platforms, list) or sys.platform not in platforms):
            raise DshPluginError("dsh_plugin_platform", f"{name} is not for this system ({sys.platform})")

    # -- dsh and pnpm ------------------------------------------------------

    async def _ready_profile(self) -> None:
        """Have dsh make its profile when it never ran: before, there is nothing to add to."""
        manifest = await asyncio.to_thread(self._directory) / "package.json"
        if await asyncio.to_thread(manifest.is_file):
            return
        loads = await self._check()
        if not await asyncio.to_thread(manifest.is_file):
            raise DshPluginError("dsh_plugin_profile", f"dsh did not make its profile: {loads.broken or 'it gave no reason'}")

    async def _packages(
        self,
        operation: Operation,
        arguments: Sequence[str],
        *,
        confirmed: bool,
        target: str | None = None,
        named: Collection[str] = (),
    ) -> str:
        """Run ``dsh plugin`` with a pnpm command and note what came of it; returns what dsh said.

        ``target`` is the plugin an install is about, which is then switched
        on and must be usable; ``named`` are those a command asked to add,
        which the user agreed to though they may have been there already.
        Whatever goes wrong, also when dsh would not start with what this
        brought, and when it is cancelled, the packages are put back as they
        were. (Not what was removed: the user wants that gone, and what dsh
        says of the plugins that stay is shown with them.)
        """
        root = await asyncio.to_thread(self._installation.root)
        tag = await asyncio.to_thread(self._installation.platform)

        def progress(fetched: int, total: int) -> None:
            operation.phase, operation.downloaded_bytes, operation.download_bytes = "pnpm", fetched, total

        delivered = await pnpm.fetch(root, tag, transport=self._transport, on_progress=progress)
        operation.phase = "packages"
        fetches, may_fetch = await asyncio.to_thread(_fetches, arguments)
        online = fetches or may_fetch
        try:
            registries = await pnpm.registries_for(root, fetches=online, first=delivered, transport=self._transport)
        except DshPluginError:
            if fetches:
                raise
            # None answers, and the directories may need none: as for a command that fetches nothing.
            online = False
            registries = await pnpm.registries_for(root, fetches=False, transport=self._transport)
        # Whether dsh started before: if not, what this brings cannot be told to be what keeps it from it.
        before = await self._loads_now() if confirmed or target is not None else None
        saved = await asyncio.to_thread(self._save)
        try:
            output = await self._try_registries(root, arguments, registries, saved, fetches=online)
            brought = await to_thread_through_cancellation(self._accept, saved, confirmed, target, named)
            operation.phase = "checking"
            loads = await self._check()
            if loads.broken is not None and brought and (before is None or before.broken is None):
                raise DshPluginError("dsh_plugin_breaks_dsh", f"dsh does not start with it: {loads.broken}")
        except BaseException:
            await self._undo(root, saved, [*named, *([target] if target is not None else [])])
            raise
        # It stands: nothing takes it back any more.
        self._part_stopped = True
        await asyncio.to_thread(self._tidy)
        return output

    async def _undo(self, root: Path, saved: _Saved, touched: Collection[str] = ()) -> None:
        """Put the packages back as they were before an operation that failed, their contents included.

        A plugin that was to be replaced may be another version by now, or
        gone, and dsh would load it as the one that is listed and confirmed.
        pnpm installs what the lockfile says again, out of its store; a
        plugin that is not back after that is switched off. ``touched`` are
        those that were there and that the operation was to add anew: what
        pnpm put in their place may say the same of itself, and the list need
        not show it yet when it was stopped.
        """
        from config.nekopower_settings import DSH_PLUGIN_REPAIR_SECONDS

        def replaced() -> list[str]:
            now = self._installed(saved.sources)
            return [name for name, manifest in saved.installed.items() if now[name] != manifest]

        def from_elsewhere() -> list[str]:
            """Those installed from another source by now, whose ``package.json`` may be the same."""
            try:
                now = profile.dependencies_of(self._manifest())
            except DshPluginError:
                return list(saved.sources)
            return [name for name, source in saved.sources.items() if name in now and now[name] != source]

        # Nothing stops it from here on: cut short, it would leave what it is there to mend.
        self._part_stopped = True
        unsure = [*await to_thread_through_cancellation(from_elsewhere), *(n for n in touched if n in saved.sources)]
        await to_thread_through_cancellation(self._undo_packages, saved)
        if not unsure and not await to_thread_through_cancellation(replaced):
            return
        registry = await to_thread_through_cancellation(pnpm.remembered_registry, root)
        try:
            code, _said, complaints = await self._dsh(
                ["plugin", "--profile", PROFILE, "install", "--frozen-lockfile"],
                path=(pnpm.program_dir(root),),
                extra=pnpm.environment(root, registry, fetches=False),
                within=DSH_PLUGIN_REPAIR_SECONDS,
            )
            repaired = code == 0
            if not repaired:
                logger.warning("the plugins of dsh could not be put back (code %s)", code)
        except (TimeoutError, OSError, DshUnavailable) as exc:
            repaired = False
            logger.warning("the plugins of dsh could not be put back (exc_type=%s)", type(exc).__name__)
        # It may have been ended in the middle, or have written what it thinks right.
        await to_thread_through_cancellation(self._undo_packages, saved)
        # What does not say it is what it was is not; what came from elsewhere is not known to be back unless pnpm
        # put the lockfile's back.
        wrong = await to_thread_through_cancellation(replaced)
        for name in dict.fromkeys([*wrong, *([] if repaired else unsure)]):
            logger.warning("a plugin of dsh may not be what it was before a change that failed; it is switched off")
            await to_thread_through_cancellation(self._switch, name, False)

    async def _try_registries(
        self, root: Path, arguments: Sequence[str], registries: Sequence[str], saved: _Saved, *, fetches: bool
    ) -> str:
        tries: list[str | None] = [*registries] or [None]
        while True:
            registry = tries.pop(0)
            code, said, complaints = await self._dsh(
                ["plugin", "--profile", PROFILE, *arguments],
                path=(pnpm.program_dir(root),),
                extra=pnpm.environment(root, registry, fetches=fetches),
            )
            output = "\n".join(text for text in (said.strip(), complaints.strip()) if text)
            if code == 0:
                if registry is not None and fetches:
                    await asyncio.to_thread(pnpm.remember_registry, root, registry)
                return output
            failure, final = _failure_of(output, code)
            if final or not tries:
                raise failure
            await to_thread_through_cancellation(self._undo_packages, saved)

    def _accept(self, saved: _Saved, confirmed: bool, target: str | None, named: Collection[str]) -> list[str]:
        """Blocking: look at what an operation installed, and note what the user agreed to with it.

        Returns the plugins it brought that are on.
        """
        home = self._installation.home()
        sources = profile.dependencies_of(self._manifest())
        changed = [name for name, source in sources.items() if saved.sources.get(name) != source]
        # And what was installed anew where the list still says the same (an update within its range).
        installed = self._installed(name for name in saved.installed if name in sources)
        changed += [name for name, manifest in installed.items() if manifest != saved.installed[name]]
        if target is not None:
            if target not in sources:
                raise DshPluginError("dsh_plugin_failed", f"{target} was not installed")
            self._usable(target)
            named = [*named, target]
        changed = list(dict.fromkeys([*changed, *(name for name in named if name in sources)]))
        plugins = {name: sources[name] for name in changed if _bundle_of(profile.installed_manifest(home, name)) is not None}
        for name in plugins:
            self._usable(name)
        if confirmed and plugins:
            self._confirm(plugins)
        if target is not None:
            # dsh switches on what it did not have before, and leaves what it had as it was.
            self._switch(target, True)
        self._forget([name for name in saved.sources if name not in sources])
        enabled = self._manifest()["dsh"]["profile"]["bundles"]
        return [name for name in plugins if name in enabled]

    async def _dsh(
        self,
        arguments: Sequence[str],
        *,
        path: tuple[Path, ...] = (),
        extra: dict[str, str] | None = None,
        within: float | None = None,
    ) -> tuple[int, str, str]:
        """Run dsh for something else than to serve sessions; returns its exit code and what it wrote.

        Given up (cancelled, or past ``within``), it is ended with everything
        it started before this returns.
        """
        from config.nekopower_settings import DSH_PLUGIN_OUTPUT_BYTES
        from nekopower.runtime.tools.procs import OutputBuffer, spawn

        def prepare() -> tuple[tuple[str, ...] | None, Path, dict[str, str]]:
            home = self._installation.home()
            environment = profile.child_environment(os.environ, home=home, token="", path=path, extra=extra)
            return self._installation.program(), profile.start_directory(home), environment

        program, directory, environment = await asyncio.to_thread(prepare)
        if program is None:
            raise DshUnavailable("dsh is not installed")
        out, err = (OutputBuffer(DSH_PLUGIN_OUTPUT_BYTES, lambda: None) for _ in range(2))
        process = await spawn([*program, *arguments], cwd=str(directory), env=environment, stdout=out, stderr=err)
        try:
            async with asyncio.timeout(within):
                await process.wait()
        except BaseException:
            process.kill()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), _STOP_SECONDS)
            raise
        return int(process.returncode or 0), out.read_from(0)[0], err.read_from(0)[0]

    # -- the command of a task agent ---------------------------------------

    def approve(self, command: str, directory: str) -> None:
        """Note that the user allowed a command line which adds plugins: each such call in it, once.

        Called by the host with the very command the user was shown, and the
        directory it is run in.
        """
        now = time.monotonic()
        self._approved += [(now, directory, call) for call in adding_calls(command)]

    async def _take_approval(self, arguments: tuple[str, ...], directory: str) -> bool:
        """Use up what the user allowed, when it is this; returns whether it was.

        A relative path is another plugin in another directory: it counts
        only where the command they were shown was to run, not where a
        ``cd`` in it, or the command of another commission, leads.
        """
        from config.nekopower_settings import DSH_PLUGIN_APPROVAL_SECONDS

        since = time.monotonic() - DSH_PLUGIN_APPROVAL_SECONDS
        self._approved = [approval for approval in self._approved if approval[0] >= since]
        relative = any(_RELATIVE.fullmatch(argument) for argument in arguments)
        for approval in list(self._approved):
            _, where, call = approval
            if call != arguments:
                continue
            if relative and not (where and await asyncio.to_thread(_same_directory, where, directory)):
                continue
            # Looked at again: another call may have used it up meanwhile.
            if approval in self._approved:
                self._approved.remove(approval)
                return True
        return False

    async def serve_command(self, directory: str, arguments: Sequence[str]) -> tuple[int, str]:
        """Carry out what a task agent called ``neko-dsh-plugin`` for; returns its exit code and what it prints.

        ``directory`` is where the command ran. Cancelled when the command
        was given up: the operation then ends with it.
        """
        given = tuple(arguments)
        word = given[0].lower() if given else ""
        if not word:
            return 1, "Say what to do: add <package>, remove <plugin>, or list."
        if any(_unplaced(argument) for argument in given):
            return 1, "Nothing was done: give a directory by its full path."
        if word in LISTING_COMMANDS:
            return 0, await asyncio.to_thread(self._listed)
        if self.busy:
            return 1, "Another change of dsh's plugins is under way. Nothing was done; try again once it is through."
        if not await asyncio.to_thread(self._installation.installed):
            return 1, "dsh is not installed. Nothing was done."
        adds = word not in HARMLESS_COMMANDS
        if adds and not await self._take_approval(given, directory):
            return 1, (
                "The user has not allowed this, so nothing was done. They are asked about the command line that is run: "
                "call neko-dsh-plugin in it directly, with every word written out (no variable, loop or script file), "
                "and a directory by its full path."
            )
        said: list[str] = []

        async def work(operation: Operation) -> None:
            async def packages() -> None:
                await self._ready_profile()
                anchored = [_anchored(argument, directory) for argument in given]
                named = await asyncio.to_thread(_asked_to_add, anchored)
                said.append(await self._packages(operation, anchored, confirmed=adds, named=named))

            await self._stoppable(packages())
            await self._apply(operation)

        try:
            operation = self._begin(COMMAND_ACTION, " ".join(given), work)
        except DshPluginError as exc:
            return 1, f"Nothing was done: {exc}."
        try:
            await self.settled()
        except asyncio.CancelledError:
            self.cancel()
            raise
        if operation.state != "done":
            return 1, "\n".join([*said, f"It did not work: {operation.error or operation.state}"])
        when = "dsh loads it from its next start on" + ("." if operation.applied else ", not in this session.")
        return 0, "\n".join([*said, when] if adds else said)

    def _listed(self) -> str:
        lines = []
        for item in self.listing():
            version = item["installed_version"] or item["version"]
            lines.append(" ".join(part for part in (item["name"], version, "(on)" if item["enabled"] else "(off)") if part))
        return "\n".join(lines) or "dsh has no plugins."


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _unconfirmed(package: str) -> DshPluginError:
    return DshPluginError(
        "dsh_plugin_unconfirmed",
        f"{package!r} runs inside dsh with all its rights and no sandbox; the user has to be told and agree first",
    )


def _bundle_of(manifest: Any) -> dict[str, Any] | None:
    """Return what a package declares of itself as a dsh plugin, or None when it is none."""
    declared = manifest.get("dsh") if isinstance(manifest, dict) else None
    bundle = declared.get("bundle") if isinstance(declared, dict) else None
    return bundle if isinstance(bundle, dict) and bundle.get("patch") is not None else None


def _parse_package(text: Any) -> tuple[str, str]:
    """Blocking: return the name of what is to be installed, and what pnpm is asked for it by."""
    given = text.strip() if isinstance(text, str) else ""
    path = Path(given)
    if given and path.is_absolute():
        try:
            # Made whole, so that the same directory is always from the same place.
            path = path.resolve()
            manifest = json.loads((path / "package.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = None
        name = manifest.get("name") if isinstance(manifest, dict) else None
        match = _PACKAGE.fullmatch(name) if isinstance(name, str) else None
        if match is None or match["name"] != name or len(name) > _NAME_LENGTH:
            raise DshPluginError("dsh_plugin_bad_package", "the directory holds no package.json with the name of a package")
        if _bundle_of(manifest) is None:
            raise DshPluginError("dsh_plugin_not_bundle", f"{name} is no dsh plugin: it declares no dsh.bundle")
        return name, str(path)
    match = _PACKAGE.fullmatch(given)
    if match is None or len(match["name"]) > _NAME_LENGTH:
        raise DshPluginError(
            "dsh_plugin_bad_package",
            "give the name of an npm package, maybe with a version, or the full path of a directory on this computer",
        )
    return match["name"], given


def _anchored(argument: str, directory: str) -> str:
    """Return an argument with a path relative to where the command ran made whole: dsh runs elsewhere."""
    match = _RELATIVE.fullmatch(argument)
    if match is None:
        return argument
    return (match[1] or "") + os.path.abspath(os.path.join(directory, match[2] or match[4]))


def _same_directory(left: str, right: str) -> bool:
    """Blocking: whether two paths are the same directory, links resolved."""
    return os.path.normcase(os.path.realpath(left)) == os.path.normcase(os.path.realpath(right))


def _unplaced(argument: str, *, windows: bool = os.name == "nt") -> bool:
    """Whether an argument is a path that cannot be told where it leads (``_UNPLACED``, and ``_ROOTED`` on Windows)."""
    return _UNPLACED.match(argument) is not None or (windows and _ROOTED.match(argument) is not None)


def _asked_to_add(arguments: Sequence[str]) -> list[str]:
    """Blocking: return the names of the packages a command asks to add, as far as they can be read from it."""
    words = [re.sub("^(?:link|file):", "", argument) for argument in arguments if not argument.startswith("-")]
    names = []
    for word in words[1:] if words and words[0].lower() in _ADDING_COMMANDS else ():
        alias = _ALIAS.match(word)
        if alias is not None and _PACKAGE.fullmatch(alias[1]) is not None:
            # Installed as the name in front, whatever comes behind it.
            names.append(alias[1])
            continue
        with contextlib.suppress(DshPluginError):
            names.append(_parse_package(word)[0])
    return names


def _fetches(arguments: Sequence[str]) -> tuple[bool, bool]:
    """Blocking: whether a pnpm command needs a registry, and whether it may need one.

    Neither to look or remove, nor for directories, which it links. With
    ``file:`` in front it copies one and installs what that depends on:
    nothing, for many, and then it does without.
    """
    if arguments[0].lower() in LOCAL_COMMANDS:
        return False, False
    named = [argument for argument in arguments[1:] if not argument.startswith("-")]
    places = [re.sub("^(?:link|file):", "", name) for name in named]
    if not places or not all(os.path.isabs(place) and os.path.isdir(place) for place in places):
        return True, True
    return False, any(name.startswith("file:") for name in named)


def _tail(text: str) -> str:
    """Return the end of what dsh wrote, where the reason is."""
    return text.strip()[-_SAID_CHARS:]


def _failure_of(output: str, code: int) -> tuple[DshPluginError, bool]:
    """Return the error dsh's output tells of, and whether another registry would change nothing."""
    for listed, final in ((_REFUSALS, True), (_FAILURES, False)):
        for mark, error in listed:
            if mark in output:
                return DshPluginError(error, _tail(output)), final
    return DshPluginError("dsh_plugin_failed", _tail(output) or f"dsh ended with code {code}"), False


def _load_of(name: str, loads: _Loads | None) -> tuple[str, str | None]:
    """Return whether dsh loads a plugin that is on, and what it says when not.

    ``empty``: dsh takes it, but nothing of it has a part in a dsh that
    serves ACP (a plugin for dsh's own pages, say).
    """
    if loads is None or loads.unanswered_at is not None:
        return "unchecked", None
    if loads.broken is not None:
        return "failed", loads.broken
    if name in loads.skipped:
        return "skipped", loads.skipped[name]
    return ("loaded" if name in loads.layers else "empty"), None


def _is_link(path: Path) -> bool:
    """Whether a path is a link, the kind Windows calls a junction included."""
    try:
        found = os.lstat(path)
    except OSError:
        return False
    junction = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    return stat.S_ISLNK(found.st_mode) or (junction is not None and getattr(found, "st_reparse_tag", 0) == junction)


def _packages_in(modules: Path) -> Iterator[tuple[str, Path]]:
    """Yield the packages directly in a ``node_modules``, those below a scope included."""
    try:
        entries = list(modules.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.name.startswith("@") and not _is_link(entry):
            with contextlib.suppress(OSError):
                yield from [(f"{entry.name}/{inner.name}", inner) for inner in entry.iterdir()]
        elif not entry.name.startswith("."):
            yield entry.name, entry


@contextlib.contextmanager
def _profile_lock(directory: Path) -> Iterator[None]:
    """Blocking: hold the lock dsh takes to write a profile's ``package.json``.

    A file beside it that holds the id of the process that made it; dsh keeps
    it for as long as its pnpm runs. One whose process is gone is taken over
    the way dsh does it, so that a dsh that was killed locks nobody out.
    """
    from config.nekopower_settings import DSH_PLUGIN_LOCK_SECONDS
    from utils.file_utils import unlink_tolerating_replace

    path = directory / "package.json.lock"
    deadline = time.monotonic() + DSH_PLUGIN_LOCK_SECONDS
    while True:
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
            break
        except FileExistsError:
            if _take_over(path):
                continue
        except PermissionError:
            # On Windows also while the last holder's file is being deleted.
            if os.name != "nt":
                raise
        if time.monotonic() >= deadline:
            raise DshPluginError("dsh_plugin_locked", "dsh is changing its plugins itself right now")
        time.sleep(_LOCK_POLL_SECONDS)
    try:
        try:
            os.write(handle, f"{os.getpid()}\n".encode("ascii"))
        finally:
            os.close(handle)
        yield
    finally:
        unlink_tolerating_replace(path, missing_ok=True)


def _take_over(path: Path) -> bool:
    """Blocking: remove a lock whose process is gone; returns whether it did."""
    record = _record_of_the_gone(path)
    if record is None:
        return False
    # Whoever else found the same record is kept out by this file, so that
    # a lock taken since is never the one that is removed.
    claim = path.with_name(f"{path.name}.takeover-{hashlib.sha256(record).hexdigest()[:16]}")
    try:
        os.close(os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except OSError:
        return False
    try:
        if _record_of_the_gone(path) != record:
            return False
        path.unlink(missing_ok=True)
        return True
    except OSError:
        return False
    finally:
        with contextlib.suppress(OSError):
            claim.unlink(missing_ok=True)


def _record_of_the_gone(path: Path) -> bytes | None:
    """Blocking: return what a lock says when the process it names is gone."""
    import psutil

    try:
        record = path.read_bytes()
    except OSError:
        return None
    if not re.fullmatch(rb"[0-9]{1,10}\n", record):
        # Being written, or not one of these: it proves nothing.
        return None
    holder = int(record)
    return record if holder > 0 and not psutil.pid_exists(holder) else None
