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

"""A kind of the catalog as a runtime the host registers (``nekopower.runtime_drivers``).

Importing it imports neither the driver nor anything that starts a process:
what a kind can do is known from its record alone, for a session on record
that ran in it, whether it is installed or not.

What a kind can do (``capabilities_of``): it keeps what was said in its
sessions itself; its tools are its own; it takes nothing in the middle of a
turn, answers no side question and sums its conversations up itself; it
uses its own model on its own account, and reports at most how full its
context is. What it asks about before it acts is what was seen on a real
computer, and until then taken to be writes and commands only.

Of a few the host fetches the program where the user asks for it on the page
of the kind (design ``02``, section 9.4; ``install.py``). Of the others
``install`` and ``uninstall`` are refused with the reason, and the page shows
the maker's own instructions.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nekopower.acp.catalog import KINDS, Kind
from nekopower.acp.errors import AcpUnavailable
from nekopower.runtime_drivers import EventSink, RuntimeAccounts, RuntimeCapabilities, StopRuntime

if TYPE_CHECKING:
    from nekopower.acp.install import AgentPrograms

# Where a session directory notes which session of the agent is its own; ``driver.NOTE_FILE``, read without importing it.
NOTE_FILE = "acp-session.json"
NOT_INSTALLED_BY_THIS_BUILD = "installing it is left to the user in this build: see its maker's instructions"


def _has_note(directory: Path) -> bool:
    try:
        return (directory / NOTE_FILE).is_file()
    except OSError:
        return False


def capabilities_of(kind: Kind) -> RuntimeCapabilities:
    """Return what a kind can do, from its record alone."""
    return RuntimeCapabilities(
        owns_transcript=True,
        has_transcript=_has_note,
        # What the host tells a session goes into its first message, as with dsh.
        preset_in_message=True,
        counts_requests=False,
        per_session_model=False,
        native_tools=True,
        redirect=False,
        ephemeral_ask=False,
        steer_mid_turn=False,
        host_compacts=False,
        images=kind.images,
        # Not in this build: a call of the gateway may wait for the user longer than an agent waits for a tool.
        gateway=False,
        resume=kind.resume,
        usage=kind.usage,
        asks_before=kind.shown_asks_before,
        model_route="own",
        # On this system: what it asks about before it does it can hang on that.
        tried=kind.verified_here,
    )


def shipped_capabilities() -> dict[str, Callable[[], RuntimeCapabilities]]:
    """What every kind of the catalog can do, by its name, looked up when asked for."""
    return {name: (lambda kind=kind: capabilities_of(kind)) for name, kind in KINDS.items()}


class AcpKindDriver:
    """One kind of the catalog, registered beside the built-in runtime.

    ``search`` and ``environment`` are for an installation of one's own (a
    directory to look in, variables its process is given, such as the
    directory of its settings); by default it is looked for where the user
    installed it, and started with the host's environment. ``programs`` is
    where the host installs it, for a kind it does that for.
    """

    def __init__(
        self,
        kind: Kind,
        *,
        search: Sequence[str] | None = None,
        environment: Mapping[str, str] | None = None,
        factory: Callable[[EventSink, Any, "AcpKindDriver"], Any] | None = None,
        accounts: RuntimeAccounts | None = None,
        state_dir: Path | Callable[[], Path] | None = None,
        programs: "AgentPrograms | None" = None,
    ) -> None:
        from nekopower.acp.catalog import Finder

        self.kind = kind
        self.name = kind.id
        # What a page calls it; the name is the ledger's.
        self.display = kind.display
        self.capabilities = capabilities_of(kind)
        self._environment = environment
        self._programs = programs if programs is not None and programs.knows(kind.id) else None
        self.finder = Finder(
            kind, search=search, environment=environment,
            managed=None if self._programs is None else lambda: programs.found(kind),
        )
        self._factory = factory
        # The accounts registered for it, in the book of every kind; None: the user's own sign-in only.
        self.accounts = accounts
        # Where a file a kind is started with is kept.
        self._state_dir = state_dir

    # -- what the host asks of a registered runtime ------------------------

    def create(self, on_event: EventSink, host: Any) -> Any:
        if self._factory is not None:
            return self._factory(on_event, host, self)
        from nekopower.acp.driver import AcpRuntime

        return AcpRuntime(
            on_event, host, name=self.kind.display, kind=self.kind, launch=self.launch, environment=self._environment,
            accounts=self.accounts, superseded=self.superseded if self._programs is not None else None,
        )

    def superseded(self, launch: Any) -> bool:
        """Whether the next session is for another program than a process was started with. Blocking.

        The host installed another one since; or the desktop app whose program
        it drives has another, or none any more, and the user has one of their own.
        """
        try:
            ours = self._programs.found(self.kind) if self._programs is not None else None
        except AcpUnavailable:
            # Ours is of no use just now: the next is the user's own, where there is one (``Finder.look``).
            theirs = self.finder.look()[0]
            return theirs is not None and theirs.path != launch.path
        return ours is not None and (ours.path != launch.path or any(launch.env.get(name) != value for name, value in ours.env.items()))

    def launch(self) -> Any:
        """Return how to start the kind's program; raises ``AcpUnavailable`` when it is not there or not fit. Blocking."""
        from nekopower.acp.driver import AcpLaunch

        found = self.finder.found(again=True)
        return AcpLaunch(
            argv=(*found.command, *self.kind.args, *self.kind.cautious.args),
            env={**found.env, **self.kind.cautious.env, **self._settings()},
            version=found.version, path=found.path,
            # What says that it runs inside of Antigravity: it would use the sessions of the desktop app then.
            unset=tuple(name for name in os.environ if name.upper().startswith("ANTIGRAVITY_"))
            if self.kind.id == "antigravity" else (),
            through=self._through(),
            settings=found.settings,
        )

    def _through(self) -> Callable[[Any], None] | None:
        """What has a kind speak ACP that does not by itself."""
        if self.kind.id != "zcode":
            return None
        from nekopower.acp.zcode_bridge import translated

        return translated

    def _settings(self) -> dict[str, str]:
        """What a kind is started with that takes a file of the host's. Blocking."""
        if self.kind.id != "qwen-code" or self._state_dir is None:
            return {}
        source = self._state_dir
        return qwen_settings(Path(source() if callable(source) else source))

    def installed(self) -> bool:
        return self.finder.look()[0] is not None

    def unfit(self) -> AcpUnavailable | None:
        """Why its program cannot be used, as it was last looked for: its text, its code, and what goes with that. Blocking."""
        return self.finder.look()[1]

    def fitness(self) -> dict[str, Any]:
        """Its version and what is the matter with its program, as a page says it. Blocking."""
        found, unfit = self.finder.look()
        problem = None
        if found is None:
            facts = unfit.facts if unfit is not None else {}
            problem = {
                "code": (unfit.code if unfit is not None else None) or "runtime_not_installed",
                "program": facts.get("program") or self.kind.detect.names[0],
                "have": facts.get("have"), "need": facts.get("need"),
            }
        return {
            "version": found.version or None if found is not None else None,
            "min_version": self.kind.min_version or None, "problem": problem,
            # Whether it is one the host installed, and whether the host can.
            "managed": found is not None and found.managed,
            "installable": self._programs is not None and self._programs.can(self.kind),
        }

    def install_state(self) -> dict[str, Any]:
        """What there is of the host installing it (``AgentPrograms.state``); starts no session. Blocking."""
        return {"can": False, "doing": None} if self._programs is None else self._programs.state(self.kind)

    def unsupported_reason(self, model: Any) -> str | None:
        # It uses the model it was set up with, whatever the task agent model is.
        del model
        return None

    def retry_seconds(self) -> float:
        from config.nekopower_settings import ACP_RETRY_SECONDS

        return ACP_RETRY_SECONDS

    def is_unavailable(self, error: Exception) -> bool:
        return isinstance(error, AcpUnavailable)

    def approve_plugin(self, command: str, directory: str) -> None:
        # It has no plugins the host adds.
        del command, directory

    def supports_device_schemas(self, runtime: Any, model: Any) -> bool:
        del runtime, model
        return False

    def opened(self, runtime: Any, session_id: str) -> bool:
        return session_id in runtime.session_ids

    def resumed(self, runtime: Any, session_id: str) -> bool:
        return runtime.resumed(session_id)

    async def prepare(self, runtime: Any, model: Any) -> None:
        if self._programs is not None and not runtime.session_ids and not runtime.process_ids:
            # Nobody is in it and nothing of it runs: what an update left for those who were in it goes now.
            await self._tidy()
        await runtime.prepare(model)

    async def _tidy(self) -> None:
        """Remove what an update left; not while the user signs in: the window they do it in runs one of them, and then it goes later."""
        from nekopower.acp.account_book import STATE_SIGNING_IN
        from nekopower.runtime_drivers import AccountRefused

        assert self._programs is not None
        if self.accounts is not None:
            try:
                if any(account.state == STATE_SIGNING_IN for account in await self.accounts.accounts(self.kind.id)):
                    return
            except (AccountRefused, OSError):
                # Whether somebody does is not known just now.
                return
        await self._programs.tidy(self.kind)

    # -- what the console asks of it ---------------------------------------

    def forget_session(self, session_dir: Path) -> bool:
        """Remove the host's note of which session of the agent a session directory is; returns whether there was one.

        What the agent keeps of the session is in its own data, which the host
        does not touch; without the note that session is never taken up again.
        Raises ``OSError`` where the note is there and could not be removed:
        the session is then not taken for cleared, and the next attempt finds it.
        """
        try:
            (Path(session_dir) / NOTE_FILE).unlink()
        except FileNotFoundError:
            return False
        return True

    async def status(self) -> dict[str, Any]:
        """What a page shows of the kind: whether and where it is installed, and what is known of it."""
        import asyncio

        found, unfit = await asyncio.to_thread(self.finder.look, again=True)
        kind = self.kind
        return {
            "installed": found is not None,
            "reason": str(unfit) if unfit is not None else None,
            "path": (found.desktop or found.path) if found is not None else None,
            "version": found.version if found is not None else None,
            "min_version": kind.min_version or None,
            "install_help": kind.install_help,
            "asks_before": kind.shown_asks_before,
            # Seen on a real computer: which, with what, when. Empty: not yet.
            "verified": [
                {"platform": item.platform, "version": item.version, "date": item.date} for item in kind.verified
            ],
            "known_issues": list(kind.known_issues),
            "managed": found is not None and found.managed,
            "install": await asyncio.to_thread(self.install_state),
        }

    async def install(self, stop: StopRuntime, on_progress: Any = None, *, desktop: bool = False) -> None:
        """Fetch the version of it this build has. Sessions at work go on in the one they began with; the next begins in this one.

        With ``desktop`` its adapter alone, for the program the desktop app of its maker has.
        """
        from utils.asyncio_executor import finish_through_cancellation

        if self._programs is None:
            raise AcpUnavailable(NOT_INSTALLED_BY_THIS_BUILD)
        try:
            new = await self._programs.install(self.kind, on_progress, desktop=desktop)
        finally:
            # Also where it was given up a moment after it was there.
            self.finder.forget()
        if new:
            # It is there: what is left of an older one goes if nobody is in it (or later, ``prepare``),
            # and whoever has had enough of waiting does not end that half way.
            await finish_through_cancellation(stop(self._tidy))

    async def uninstall(self, stop: StopRuntime, *, purge: bool = False) -> None:
        # What was said in it, and its accounts, are not in what was installed.
        del purge
        if self._programs is None:
            raise AcpUnavailable(NOT_INSTALLED_BY_THIS_BUILD)

        async def remove() -> None:
            try:
                await self._programs.uninstall(self.kind)
            finally:
                # Before anybody goes on who waited for this: they are to find what there is now.
                self.finder.forget()

        if not await stop(remove):
            raise AcpUnavailable(f"{self.kind.display} is in use: a session is in it", code="runtime_in_use")


# What Qwen Code is started with by default: a folder is trusted only once it was chosen, and none ever was
# (``qwen_settings``). Its lowest layer of settings: the user's own are over it.
_QWEN_DEFAULTS = {"security": {"folderTrust": {"enabled": True}}}


def qwen_settings(directory: Path) -> dict[str, str]:
    """Return the variables Qwen Code is started with so that it does not read the settings of the folder it works in. Blocking.

    Those can name a command that is run as a session is opened
    (``tools.discoveryCommand``), and it trusts every folder unless it is
    told otherwise: there is no argument for it, so it is given a file.
    """
    from utils.file_utils import atomic_write_json

    directory.mkdir(parents=True, exist_ok=True)
    defaults = directory / "qwen-defaults.json"
    atomic_write_json(defaults, _QWEN_DEFAULTS)
    return {
        "QWEN_CODE_SYSTEM_DEFAULTS_PATH": str(defaults),
        # Not there, and never written.
        "QWEN_CODE_TRUSTED_FOLDERS_PATH": str(directory / "qwen-trusted-folders.json"),
    }


def catalog_drivers(
    *, accounts_root: Path | Callable[[], Path] | None = None, programs_root: Path | Callable[[], Path] | None = None,
) -> tuple[AcpKindDriver, ...]:
    """Return a driver for every kind of the catalog, in its order.

    One that was never tried on a computer of this system
    (``Kind.verified_here``) as well (owner, 2026-12-24): a page says so of it,
    and the user tells of what goes wrong. None is looked for or started.

    With ``accounts_root`` they share one book of the accounts registered for
    them, kept there (``account_book.py``); nothing is read or made before it is asked for.
    With ``programs_root`` the host can install some of them there (``install.py``).
    """
    from nekopower.acp.catalog import CATALOG

    programs = None
    if programs_root is not None:
        from nekopower.acp.install import AgentPrograms

        programs = AgentPrograms(programs_root)
    drivers = {kind.id: AcpKindDriver(kind, state_dir=accounts_root, programs=programs) for kind in CATALOG}
    if accounts_root is not None:
        from nekopower.acp.account_book import AccountBook

        book = AccountBook(
            accounts_root, find=lambda name: drivers[name].finder.found(),
            kinds={name: driver.kind for name, driver in drivers.items()},
        )
        for name, driver in drivers.items():
            if book.has_accounts(name):
                driver.accounts = book
    return tuple(drivers.values())
