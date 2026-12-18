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
from typing import Any

from nekopower.runtime_drivers import (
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

    async def _wanted(self, begun_in: str | None, parent_runtime: str | None) -> tuple[str, bool]:
        driver = self.installed_driver
        if driver is None:
            return RUNTIME_BUILTIN, begun_in == RUNTIME_BUILTIN
        for name, resumes in ((begun_in, True), (parent_runtime, False)):
            if name == RUNTIME_BUILTIN:
                return RUNTIME_BUILTIN, resumes
            if name == driver.name:
                if not await asyncio.to_thread(driver.installed):
                    return RUNTIME_BUILTIN, False
                return driver.name, resumes
        return (driver.name if await asyncio.to_thread(driver.wanted) else RUNTIME_BUILTIN), False

    async def choose(
        self, model: Any, *, begun_in: str | None = None, parent_runtime: str | None = None
    ) -> tuple[str, Any, str | None]:
        """Return the runtime name, instance, and optional reason for falling back."""
        wanted, resumes = await self._wanted(begun_in, parent_runtime)
        driver = self.driver_for(wanted)
        missing = f"{self.optional_name} is no longer installed" if begun_in == self.optional_name else None
        if driver is None:
            return RUNTIME_BUILTIN, self.builtin(), missing
        unsupported = driver.unsupported_reason(model)
        if unsupported is not None:
            # This model needs the built-in runtime. The driver has not failed.
            return RUNTIME_BUILTIN, self.builtin(), unsupported
        async with self._driver_lock:
            # The installation may have changed while waiting for retirement.
            if not await asyncio.to_thread(driver.installed):
                return RUNTIME_BUILTIN, self.builtin(), missing
            if not resumes and self._failed_at is not None and time.monotonic() - self._failed_at < driver.retry_seconds():
                return RUNTIME_BUILTIN, self.builtin(), f"{wanted} could not be used a moment ago: {self.last_error}"
            try:
                runtime = self._instance(wanted)
                await driver.prepare(runtime, model)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a failed driver must not strand the commission
                expected = driver.is_unavailable(exc)
                reason = str(exc) if expected else f"{wanted} failed: {type(exc).__name__}: {exc}"
                self.refused(reason)
                logger.warning(
                    "%s cannot be used, the built-in runtime takes the commission: %s",
                    wanted, reason, exc_info=not expected,
                )
                return RUNTIME_BUILTIN, self.builtin(), reason
            self._failed_at = None
            self.last_error = None
            return wanted, runtime, None

    def refused(self, reason: str) -> None:
        """Back off new commissions after a failed prepare or refused start."""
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
