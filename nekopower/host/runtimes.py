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

"""The registry of a host's task agent runtimes, and which one a session goes to (design sections 7 and 9).

The built-in runtime is always there; any number of others are registered
beside it. Which one a session is opened in is settled in this order
(``Runtimes.destination``): the one that holds what was said in it, the one it
was asked for by name, the one of the task agent that started it, and the one
new work goes to by default. A runtime that was not asked for by name and
cannot be used leaves the commission to the built-in one, with the reason. One
that was asked for is not replaced: the caller is told (``RuntimeUnavailable``).

Each optional runtime has its own lock and its own backoff, so that one that
takes its time, fails or is being replaced holds up nothing but itself.
Requests for the built-in runtime never wait behind any of them.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from nekopower.runtime_drivers import (
    LEGACY_SESSION_RUNTIMES,
    RUNTIME_BUILTIN,
    RUNTIME_DSH as RUNTIME_DSH,
    BUILTIN_CAPABILITIES,
    UNKNOWN_CAPABILITIES,
    BuiltinDriver,
    EventSink,
    InstalledRuntimeDriver,
    InstalledRuntimeFactory,
    RuntimeCapabilities,
    RuntimeDriverSPI,
    RuntimeFactory,
    default_dsh_runtime_factory as default_dsh_runtime_factory,
    dsh_driver,
    recorded_capabilities,
)

logger = logging.getLogger(__name__)

# What settled where a session is opened; see ``Runtimes.destination``.
Origin = Literal["owner", "asked", "parent", "default"]
# Why a session cannot be asked to run in a runtime, by the code a page is given.
RUNTIME_REFUSALS: dict[str, str] = {
    "runtime_unknown": "there is no runtime of that name",
    "runtime_not_installed": "it is not installed",
    "runtime_uncounted": "it does not count model requests, and this preset may make only so many",
    "runtime_one_model": "its sessions all use the task agent model, and this one has a model of its own",
}


def unfit_for(capabilities: RuntimeCapabilities, template: Any, *, own_model: bool) -> str | None:
    """Return why a runtime cannot hold a session to what its preset asks of it (``RUNTIME_REFUSALS``), or None.

    ``own_model``: it is sent to another model than the task agent model of the main app.
    """
    if template.max_requests is not None and not capabilities.counts_requests:
        return "runtime_uncounted"
    if own_model and not capabilities.per_session_model:
        return "runtime_one_model"
    return None


class RuntimeUnavailable(RuntimeError):
    """The runtime a session was asked to be opened in cannot take it; ``runtime`` is its name, ``reason`` why.

    ``code`` says why as a page has words for it (``REFUSAL_CODES``); None
    where no code says it, and the reason is shown as it is. ``more`` is
    what goes with the code (the account it is about, say).
    """

    def __init__(self, runtime: str, reason: str, code: str | None = None, more: Mapping[str, Any] | None = None) -> None:
        super().__init__(f"it was to run in {runtime}, which cannot take it: {reason}")
        self.runtime = runtime
        self.reason = reason
        self.code = code if code in REFUSAL_CODES else getattr(reason, "code", None)
        self.more: dict[str, Any] = dict(more if more is not None else getattr(reason, "more", None) or {})


# Why a session cannot be worked on for the account it works with in its runtime. Another
# runtime does not take such a session over by itself: it is for the user to see to the account.
# (``account_or_network``: it asks for a sign-in, and does so when it is offline as well.)
# Or that account is the model the user set up with the host, and it cannot use that one (``accounts.host_model_refusal``).
HOST_MODEL_REFUSALS: Mapping[str, str] = {
    "host_model_unsupported": "it cannot use the model set up with the host",
    "host_model_none": "no model is set up with the host",
    "host_model_chatgpt": "the model set up with the host is reached through a ChatGPT subscription, which it is not given",
    "host_model_free": "it cannot use the free model of the host for now",
    "host_model_gemini": "it cannot speak Gemini's own interface, which the model set up with the host is reached through",
    "host_model_interface": "it cannot speak the interface the model set up with the host is reached through",
}
ACCOUNT_REFUSALS: frozenset[str] = frozenset(
    {"account_needs_login", "account_or_network", "account_gone", "account_quota", *HOST_MODEL_REFUSALS}
)
# Why a session the user began in another program cannot be gone on with (design ``08``, section 7):
# its program has it no more, or takes none up, or has it open just now, or lets nobody else go on with
# it; the folder it was in is not there.
OUTSIDE_REFUSALS: frozenset[str] = frozenset(
    {"outside_gone", "outside_not_taken_up", "outside_folder_gone", "outside_in_use", "outside_only_read"}
)
# Why a runtime that was asked for by name could not take a session, as a page says it
# (``journal-contract.md`` 3.6): those of ``RUNTIME_REFUSALS``; that its program could not be
# started, is too old, does not say how old it is, runs on a Node too old for it, was the one of
# a desktop app that has it no more, or is busy being installed; and what is the matter with the account.
REFUSAL_CODES: frozenset[str] = frozenset(
    {
        *RUNTIME_REFUSALS, *ACCOUNT_REFUSALS, "runtime_not_started", "runtime_too_old", "runtime_version_unknown",
        "runtime_node_too_old", "runtime_desktop_gone", "runtime_busy", *OUTSIDE_REFUSALS,
    }
)


class Said(str):
    """Why a runtime cannot be used, with the code of it (``REFUSAL_CODES``) and what goes with that: equal to the words alone."""

    code: str | None = None
    more: Mapping[str, Any]

    def __new__(cls, text: str, code: str | None, more: Mapping[str, Any] | None = None) -> "Said":
        made = super().__new__(cls, text)
        made.code = code if code in REFUSAL_CODES else None
        made.more = dict(more or {})
        return made


@dataclass(frozen=True, slots=True)
class Destination:
    """The runtime a session is to be opened in, and what settled that."""

    name: str
    by: Origin

    @property
    def firm(self) -> bool:
        """Whether that one is meant and no other: it is tried although it failed a moment ago."""
        return self.by in ("owner", "asked")


@dataclass(slots=True)
class _DriverState:
    """What is known of one optional runtime from its last uses."""

    # Held while the runtime is made ready for a commission, and while it is ended or its
    # program is changed: neither happens during the other.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_error: str | None = None
    failed_at: float | None = None

    def refused(self, reason: str) -> None:
        self.failed_at = time.monotonic()
        self.last_error = reason

    def worked(self) -> None:
        self.failed_at = None
        self.last_error = None


class Runtimes:
    """The runtimes of one host: the built-in one, and the optional ones registered beside it."""

    # The one that takes a commission another could not (``fallback``).
    fallback_name = RUNTIME_BUILTIN

    def __init__(
        self,
        *,
        on_event: EventSink,
        callbacks: Callable[[], Any],
        builtin_factory: RuntimeFactory,
        drivers: Iterable[InstalledRuntimeDriver] = (),
        default: Callable[[], str] | None = None,
        dsh: Any = None,
        dsh_factory: InstalledRuntimeFactory | None = None,
    ) -> None:
        """``default`` tells the runtime new work goes to (blocking; the built-in one when it is left out).

        ``dsh`` and ``dsh_factory`` are short for a registration of dsh, for
        embedders that supply an installation and no driver.
        """
        self._on_event = on_event
        self._callbacks = callbacks
        optional = tuple(drivers)
        if optional and (dsh is not None or dsh_factory is not None):
            raise ValueError("supply either drivers or a legacy runtime installation")
        if dsh is not None:
            optional = (dsh_driver(dsh, dsh_factory),)
        # The host may replace its factory until first use, including during
        # a refused start. Read it lazily on the same path as every driver.
        self._builtin_factory = builtin_factory
        self._drivers: dict[str, RuntimeDriverSPI] = {
            RUNTIME_BUILTIN: BuiltinDriver(lambda sink, host: self._builtin_factory(sink, host)),
        }
        self._optional: dict[str, InstalledRuntimeDriver] = {}
        self._states: dict[str, _DriverState] = {}
        for driver in optional:
            if not driver.name or driver.name in self._drivers:
                raise ValueError(f"invalid name of an optional runtime {driver.name!r}")
            self._drivers[driver.name] = self._optional[driver.name] = driver
            self._states[driver.name] = _DriverState()
        self._default = default
        self._runtimes: dict[str, Any] = {}

    # -- what is registered -----------------------------------------------

    @property
    def started(self) -> bool:
        return bool(self._runtimes)

    def names(self) -> tuple[str, ...]:
        """Return every registered runtime, the built-in one first."""
        return tuple(self._drivers)

    def optional_drivers(self) -> tuple[InstalledRuntimeDriver, ...]:
        """Return the drivers registered beside the built-in one, in the order they were given."""
        return tuple(self._optional.values())

    def driver_for(self, name: str | None) -> InstalledRuntimeDriver | None:
        """The optional driver of that name. None for the built-in runtime, which none of their hooks are run on."""
        return self._optional.get(name or "")

    def get(self, name: str | None) -> Any:
        """Read an already-created runtime without starting it."""
        return self._runtimes.get(name or "")

    def created(self) -> list[tuple[str, Any]]:
        return list(self._runtimes.items())

    def capabilities(self, name: str | None) -> RuntimeCapabilities:
        """What the runtime a session is on record with can do; the built-in one's where none is."""
        driver = self._drivers.get(name or RUNTIME_BUILTIN)
        return driver.capabilities if driver is not None else recorded_capabilities(name)

    def live_capabilities(self, name: str | None) -> RuntimeCapabilities:
        """What the runtime a session is open in can do for it; nothing while it is open in none (no name)."""
        return self.capabilities(name) if name else UNKNOWN_CAPABILITIES

    def live_view(self, session_id: str) -> Any:
        """A read-only look into a session that is open in a runtime of this process; None where there is none.

        A runtime offers it by a method of that name, and one that has none
        (it runs in a process of its own, say) is asked nothing.
        """
        for _name, runtime in self.created():
            look = getattr(runtime, "live_view", None)
            view = look(session_id) if look is not None else None
            if view is not None:
                return view
        return None

    def session_owner(
        self, session: Any, directory: Path, legacy_probe: Callable[[Any, Path], str | None],
    ) -> str | None:
        """Confirm the ledger owner using its own receipt, even when preferences changed. Blocking."""
        # A retired provider's receipt is opaque. Do not lose the ledger
        # identity and let a different driver treat this as a new session.
        # Both shipped formats remain readable without an installation.
        owner = session.runtime
        if owner and owner not in self._drivers and owner not in LEGACY_SESSION_RUNTIMES:
            return owner
        profile = self.capabilities(owner)
        receipt = profile.has_transcript
        if receipt is None and owner in self._optional and not profile.owns_transcript:
            # Its record is the host's to read, so it is the one the built-in runtime keeps.
            receipt = BUILTIN_CAPABILITIES.has_transcript
        if receipt is not None and (owner in self._optional or profile.owns_transcript):
            return owner if receipt(directory) else None
        # Keep both shipped formats readable when their installation is gone.
        return legacy_probe(session, directory)

    # -- choosing one -----------------------------------------------------

    def default_name(self) -> str:
        """Return the runtime new work goes to when nothing says otherwise. Blocking.

        A default that cannot be read is the built-in runtime: new work is
        not to wait for a settings file.
        """
        if self._default is None:
            return RUNTIME_BUILTIN
        try:
            return self._default() or RUNTIME_BUILTIN
        except Exception:  # noqa: BLE001 - the built-in runtime is always there
            logger.warning("the runtime new work goes to could not be read; the built-in one takes it", exc_info=True)
            return RUNTIME_BUILTIN

    async def destination(
        self, *, begun_in: str | None = None, asked: str | None = None, parent_runtime: str | None = None
    ) -> Destination:
        """Settle which runtime a session is to be opened in; whether it can take it is found out by ``choose``.

        ``begun_in`` is the one that holds what was said in it, ``asked``
        the one it was asked for by name, ``parent_runtime`` that of the
        task agent that started it. The first of them there is decides, and
        without any the default does.
        """
        if begun_in:
            return Destination(begun_in, "owner")
        if asked:
            return Destination(asked, "asked")
        if parent_runtime:
            return Destination(parent_runtime, "parent")
        return Destination(await asyncio.to_thread(self.default_name), "default")

    async def choose(self, model: Any, where: Destination) -> tuple[str, Any, str | None]:
        """Make the runtime a session goes to ready for it; return its name, itself, and why it is not ``where``.

        The reason is None where it is that one, and where nothing is lost
        by it being another: the default is not installed, say. Raises
        ``RuntimeUnavailable`` when a runtime that was asked for by name
        cannot take the session.
        """
        if where.name == RUNTIME_BUILTIN:
            return RUNTIME_BUILTIN, self.builtin(), None
        driver = self._optional.get(where.name)
        if driver is None:
            # No other driver is asked: it cannot read the sessions of this one.
            runtime, reason = None, self._missing(where)
        else:
            runtime, reason = await self._ready(driver, model, where)
        if runtime is not None:
            return where.name, runtime, None
        if where.by == "asked":
            raise RuntimeUnavailable(
                where.name, reason or "it cannot be used", "runtime_unknown" if driver is None else getattr(reason, "code", None)
            )
        # A failure creating the built-in runtime belongs to the host.
        return (*self.fallback(), reason)

    def fallback(self) -> tuple[str, Any]:
        """Return the runtime that takes a commission another one could not, by name and itself."""
        return self.fallback_name, self.builtin()

    def _missing(self, where: Destination) -> str | None:
        if where.by == "owner":
            return Said(f"{where.name} is no longer installed", "runtime_not_installed")
        return Said(f"{where.name} is not installed", "runtime_not_installed") if where.by == "asked" else None

    def _unfit(self, driver: InstalledRuntimeDriver, where: Destination) -> str | None:
        """Return why a runtime's program is not there to be used, as far as it matters (``_missing``). Blocking."""
        look = getattr(driver, "unfit", None)
        unfit = look() if look is not None and where.firm else None
        code = getattr(unfit, "code", None)
        if unfit is None or code in (None, "runtime_not_installed"):
            return self._missing(where)
        # It is there, and not fit to be used: which it is, is what the user has to know.
        return Said(str(unfit), code, getattr(unfit, "facts", None))

    def _backoff(self, driver: InstalledRuntimeDriver, where: Destination) -> str | None:
        state = self._states[driver.name]
        if where.firm or state.failed_at is None or time.monotonic() - state.failed_at >= driver.retry_seconds():
            return None
        return f"{driver.name} could not be used a moment ago: {state.last_error}"

    async def _ready(
        self, driver: InstalledRuntimeDriver, model: Any, where: Destination
    ) -> tuple[Any | None, str | None]:
        """Return the runtime made ready, or None with the reason; whatever a probe or it raises is a reason."""
        try:
            return await self._prepare(driver, model, where)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - probe and prepare failures both leave the commission to be decided on
            expected = driver.is_unavailable(exc)
            reason = str(exc) if expected else f"{driver.name} failed: {type(exc).__name__}: {exc}"
            self.refused(driver.name, reason)
            logger.warning("%s cannot be used: %s", driver.name, reason, exc_info=not expected)
            code = getattr(exc, "code", None) if expected else None
            return None, Said(reason, code or "runtime_not_started", getattr(exc, "facts", None) if expected else None)

    async def _prepare(
        self, driver: InstalledRuntimeDriver, model: Any, where: Destination
    ) -> tuple[Any | None, str | None]:
        """Probe outside the lock, then recheck availability after any retirement."""
        delay = self._backoff(driver, where)
        if delay is not None:
            return None, delay

        def probe() -> tuple[bool, str | None]:
            return (True, driver.unsupported_reason(model)) if driver.installed() else (False, self._unfit(driver, where))

        available, reason = await asyncio.to_thread(probe)
        if not available or reason is not None:
            return None, reason
        state = self._states[driver.name]
        async with state.lock:
            # A sibling may have failed or removed the installation meanwhile.
            delay = self._backoff(driver, where)
            if delay is not None:
                return None, delay
            if not await asyncio.to_thread(driver.installed):
                return None, await asyncio.to_thread(self._unfit, driver, where)
            runtime = self._instance(driver.name)
            await driver.prepare(runtime, model)
            state.worked()
            return runtime, None

    def _instance(self, name: str) -> Any:
        runtime = self._runtimes.get(name)
        if runtime is None:
            runtime = self._drivers[name].create(self._on_event, self._callbacks())
            self._runtimes[name] = runtime
        return runtime

    def builtin(self) -> Any:
        return self._instance(RUNTIME_BUILTIN)

    # -- what became of one -----------------------------------------------

    def refused(self, name: str, reason: str) -> None:
        """Back off new commissions from a runtime after a failed probe, prepare or start."""
        state = self._states.get(name)
        if state is not None:
            state.refused(reason)

    def last_error_of(self, name: str) -> str | None:
        """Return why a runtime could not be used the last time it was to be; None where it could, or was never tried."""
        state = self._states.get(name)
        return state.last_error if state is not None else None

    async def retire(
        self,
        name: str,
        in_use: Callable[[], bool],
        then: Callable[[], Awaitable[Any]] | None = None,
        *,
        clear: Callable[[], Awaitable[Any]] | None = None,
    ) -> bool:
        """Serialize the end of an optional runtime, and a change of its program, with its selection.

        Check ownership after waiting for prepare. The caller records the
        session owner immediately when choose returns, before yielding again.
        A user-requested restart can interrupt active sessions via clear.
        Raises ``KeyError`` for a name no optional runtime has.
        """
        state = self._states[name]
        async with state.lock:
            if clear is not None:
                await clear()
            elif in_use():
                return False
            runtime = self._runtimes.pop(name, None)
            if runtime is not None:
                await runtime.shutdown()
            if then is not None:
                await then()
                # Its program is another now, or gone: what the one before failed on says nothing of it.
                state.worked()
            return True

    def take_all(self) -> list[tuple[str, Any]]:
        """Hand created runtimes over to the shutdown path."""
        runtimes, self._runtimes = list(self._runtimes.items()), {}
        return runtimes
