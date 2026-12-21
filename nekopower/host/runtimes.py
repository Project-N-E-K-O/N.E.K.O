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

"""Choose and own each host's task-agent runtimes (design sections 7 and 9).

A session resumes where its transcript lives. A new child follows its
parent. Other commissions prefer the installed driver when enabled and
compatible, with the built-in runtime always available as the fallback.
Selection and retirement of the installed driver share a lock, but requests
for the built-in runtime never wait behind the optional process.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from nekopower.runtime_drivers import (
    LEGACY_SESSION_RUNTIMES,
    RUNTIME_BUILTIN,
    RUNTIME_DSH,
    BuiltinDriver,
    EventSink,
    InstalledRuntimeDriver,
    InstalledRuntimeFactory as DshRuntimeFactory,
    RuntimeCapabilities,
    RuntimeDriverSPI,
    RuntimeFactory,
    default_dsh_runtime_factory as default_dsh_runtime_factory,
    installation_driver,
    recorded_capabilities,
)

logger = logging.getLogger(__name__)


class Runtimes:
    """A host-local driver registry with one optional installation."""

    def __init__(
        self,
        *,
        on_event: EventSink,
        callbacks: Callable[[], Any],
        builtin_factory: RuntimeFactory,
        driver: InstalledRuntimeDriver | None = None,
        dsh: Any = None,
        dsh_factory: DshRuntimeFactory | None = None,
    ) -> None:
        self._on_event = on_event
        self._callbacks = callbacks
        # Legacy constructor seam used by embedders that supply an installation.
        if driver is not None and (dsh is not None or dsh_factory is not None):
            raise ValueError("supply either a driver or a legacy runtime installation")
        if dsh is not None:
            driver = installation_driver(dsh, dsh_factory)
        # The host may replace its factory until first use, including during
        # a refused start. Read it lazily on the same path as every driver.
        self._builtin_factory = builtin_factory
        self._drivers: dict[str, RuntimeDriverSPI] = {
            RUNTIME_BUILTIN: BuiltinDriver(lambda sink, host: self._builtin_factory(sink, host)),
        }
        if driver is not None:
            if not driver.name or driver.name in self._drivers:
                raise ValueError("invalid optional runtime name")
            self._drivers[driver.name] = driver
        self.installed_driver = driver
        self._runtimes: dict[str, Any] = {}
        self._driver_lock = asyncio.Lock()
        self.last_error: str | None = None
        self._failed_at: float | None = None
        self._preference_probe_failed = False

    @property
    def started(self) -> bool:
        return bool(self._runtimes)

    @property
    def optional_name(self) -> str:
        # Older records may still name the optional runtime after removal.
        return self.installed_driver.name if self.installed_driver is not None else RUNTIME_DSH

    def get(self, name: str | None) -> Any:
        """Read an already-created runtime without starting it."""
        return self._runtimes.get(name or "")

    def created(self) -> list[tuple[str, Any]]:
        return list(self._runtimes.items())

    def capabilities(self, name: str | None) -> RuntimeCapabilities:
        driver = self._drivers.get(name or "")
        return driver.capabilities if driver is not None else recorded_capabilities(name)

    def session_owner(
        self, session: Any, directory: Path, legacy_probe: Callable[[Any, Path], str | None],
    ) -> str | None:
        """Confirm the ledger owner using its own receipt, even when preferences changed."""
        # A retired provider's receipt is opaque. Do not lose the ledger
        # identity and let a different driver treat this as a new session.
        # Both shipped formats remain readable without an installation.
        owner = session.runtime
        if owner and owner not in self._drivers and owner not in LEGACY_SESSION_RUNTIMES:
            return owner
        profile = self.capabilities(owner)
        if profile.owns_transcript and profile.has_transcript is not None:
            return session.runtime if profile.has_transcript(directory) else None
        # Keep both shipped formats readable when their installation is gone.
        return legacy_probe(session, directory)

    def _instance(self, name: str) -> Any:
        runtime = self._runtimes.get(name)
        if runtime is None:
            runtime = self._drivers[name].create(self._on_event, self._callbacks())
            self._runtimes[name] = runtime
        return runtime

    def builtin(self) -> Any:
        return self._instance(RUNTIME_BUILTIN)

    def driver_for(self, name: str | None) -> InstalledRuntimeDriver | None:
        """The optional driver's hooks must never run on a built-in fallback."""
        driver = self.installed_driver
        return driver if driver is not None and driver.name == name else None

    def _backoff(self, driver: InstalledRuntimeDriver, resumes: bool) -> str | None:
        if resumes or self._failed_at is None or time.monotonic() - self._failed_at >= driver.retry_seconds():
            return None
        return f"{driver.name} could not be used a moment ago: {self.last_error}"

    async def _prepare_optional(
        self, driver: InstalledRuntimeDriver, model: Any, *, owner: str | None, resumes: bool,
    ) -> tuple[Any | None, str | None]:
        """Probe outside the lock, then recheck availability after any retirement."""
        missing = f"{driver.name} is no longer installed" if resumes else None
        delay = self._backoff(driver, resumes)
        # A manual choice of builtin is not a failed attempt. Keep reading the
        # preference during process backoff, unless that probe itself failed.
        if delay is not None and (owner or self._preference_probe_failed):
            return None, delay

        def probe() -> tuple[bool, str | None] | Exception:
            # Sessions and their children keep their driver across preference
            # changes. Probe selection and model support on the same worker.
            if owner:
                selected = driver.installed()
            else:
                try:
                    selected = driver.wanted()
                except Exception as error:
                    return error  # distinguish a broken preference read from a failed start
            if not selected:
                return False, missing
            if delay is not None:
                return False, delay
            return True, driver.unsupported_reason(model)

        result = await asyncio.to_thread(probe)
        if isinstance(result, Exception):
            self._preference_probe_failed = True
            raise result
        if not owner:
            self._preference_probe_failed = False
        available, reason = result
        if not available or reason is not None:
            return None, reason
        async with self._driver_lock:
            # A sibling may have failed or removed the installation meanwhile.
            delay = self._backoff(driver, resumes)
            if delay is not None:
                return None, delay
            if not await asyncio.to_thread(driver.installed):
                return None, missing
            runtime = self._instance(driver.name)
            await driver.prepare(runtime, model)
            self._failed_at = None
            self._preference_probe_failed = False
            self.last_error = None
            return runtime, None

    async def choose(
        self, model: Any, *, begun_in: str | None = None, parent_runtime: str | None = None
    ) -> tuple[str, Any, str | None]:
        """Return the runtime name, instance, and optional reason for falling back."""
        owner = begun_in or parent_runtime
        driver = self.installed_driver
        # A different optional provider cannot read a retired owner's session.
        # Never probe it on behalf of an explicit built-in session, either.
        if driver is None or (owner and owner != driver.name):
            missing = f"{begun_in} is no longer installed" if begun_in and begun_in != RUNTIME_BUILTIN else None
            return RUNTIME_BUILTIN, self.builtin(), missing
        try:
            runtime, reason = await self._prepare_optional(driver, model, owner=owner, resumes=bool(begun_in))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - probe and prepare failures both leave the commission runnable
            expected = driver.is_unavailable(exc)
            reason = str(exc) if expected else f"{driver.name} failed: {type(exc).__name__}: {exc}"
            self.refused(reason)
            logger.warning(
                "%s cannot be used, the built-in runtime takes the commission: %s",
                driver.name, reason, exc_info=not expected,
            )
        else:
            if runtime is not None:
                return driver.name, runtime, None
        # A failure creating the built-in runtime belongs to the host.
        return RUNTIME_BUILTIN, self.builtin(), reason

    def refused(self, reason: str) -> None:
        """Back off new commissions after a failed probe, prepare or start."""
        self._failed_at = time.monotonic()
        self.last_error = reason

    async def retire(
        self,
        in_use: Callable[[], bool],
        then: Callable[[], Awaitable[Any]] | None = None,
        *,
        clear: Callable[[], Awaitable[Any]] | None = None,
    ) -> bool:
        """Serialize optional runtime shutdown and program changes with selection.

        Check ownership after waiting for prepare. The caller records the
        session owner immediately when choose returns, before yielding again.
        A user-requested restart can interrupt active sessions via clear.
        """
        async with self._driver_lock:
            if clear is not None:
                await clear()
            elif in_use():
                return False
            runtime = self._runtimes.pop(self.optional_name, None)
            if runtime is not None:
                await runtime.shutdown()
            if then is not None:
                await then()
            return True

    def take_all(self) -> list[tuple[str, Any]]:
        """Hand created runtimes over to the shutdown path."""
        runtimes, self._runtimes = list(self._runtimes.items()), {}
        return runtimes

    # Compatibility for standalone users of the original dsh API.
    @property
    def dsh_error(self) -> str | None:
        return self.last_error

    def dsh_refused(self, reason: str) -> None:
        self.refused(reason)

    async def retire_dsh(
        self,
        in_use: Callable[[], bool],
        then: Callable[[], Awaitable[Any]] | None = None,
        *,
        clear: Callable[[], Awaitable[Any]] | None = None,
    ) -> bool:
        return await self.retire(in_use, then, clear=clear)
