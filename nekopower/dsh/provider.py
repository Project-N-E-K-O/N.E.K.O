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

"""dsh's host-side adapter. Importing it must not import the heavy ACP driver."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection
from pathlib import Path
from typing import Any

from nekopower.runtime_drivers import (
    RUNTIME_DSH,
    EventSink,
    InstalledRuntimeFactory,
    NativeActions,
    RuntimeCapabilities,
    StopRuntime,
)


def _gated_tools() -> Collection[str]:
    from .profile import GATED_TOOLS

    return GATED_TOOLS


def _has_transcript(directory: Path) -> bool:
    from .profile import SESSION_FILE

    try:
        return (directory / SESSION_FILE).is_file()
    except OSError:
        return False


CAPABILITIES = RuntimeCapabilities(
    owns_transcript=True,
    has_transcript=_has_transcript,
    transcript_reason="dsh",
    preset_in_message=True,
    counts_requests=False,
    per_session_model=False,
    compaction_is_activity=True,
    native_actions=NativeActions("dsh_native", "dsh-stock", _gated_tools),
    native_tools=True,
    redirect=False,
    ephemeral_ask=False,
    steer_mid_turn=False,
    host_compacts=False,
    images=False,
    # Its guard plugin has every tool ask first.
    asks_before="every_tool",
    model_route="forwarded",
)


def plugin_permission_category(command: str) -> str | None:
    from .plugin_command import adds_plugin

    return "dsh_plugin_add" if adds_plugin(command) else None


class DshDriver:
    """The installation belongs to the host. Runtime instances belong to Runtimes."""

    name = RUNTIME_DSH
    # What a page calls it, as its maker writes it (the same as ``frontend/plugin-manager/src/agency/kinds.ts``).
    display = "DeepSeek Harness"
    capabilities = CAPABILITIES

    def __init__(
        self, installation: Any, factory: InstalledRuntimeFactory | None = None, *, root: Any = None,
    ) -> None:
        if installation is None:
            from .install import DshInstallation

            installation = DshInstallation(root)
        self.installation = installation
        self._factory = factory

    def create(self, on_event: EventSink, host: Any) -> Any:
        if self._factory is not None:
            return self._factory(on_event, host, self.installation)
        from nekopower.dsh import DshRuntime

        return DshRuntime(
            on_event, host, launch=self.installation.launch,
            plugin_command=self.installation.plugin_manager.serve_command,
        )

    def installed(self) -> bool:
        return self.installation.installed()

    def unsupported_reason(self, model: Any) -> str | None:
        from .forward import unsupported_reason

        return unsupported_reason(model)

    def retry_seconds(self) -> float:
        from config.nekopower_settings import DSH_RETRY_SECONDS

        return DSH_RETRY_SECONDS

    def is_unavailable(self, error: Exception) -> bool:
        from nekopower.dsh import DshUnavailable

        return isinstance(error, DshUnavailable)

    def approve_plugin(self, command: str, directory: str) -> None:
        self.installation.plugin_manager.approve(command, directory)

    def supports_device_schemas(self, runtime: Any, model: Any) -> bool:
        supports = getattr(runtime, "supports_device_schemas", None)
        return supports is not None and supports(model)

    def opened(self, runtime: Any, session_id: str) -> bool:
        return session_id in runtime.session_ids

    def resumed(self, runtime: Any, session_id: str) -> bool:
        return runtime.resumed(session_id)

    async def prepare(self, runtime: Any, model: Any) -> None:
        # This checks that the process loaded its permission guard.
        await runtime.prepare(model)

    # Installation and plugin changes belong to this provider. The host
    # supplies the lifecycle callbacks because it owns the live sessions.

    def bind_plugin_restart(self, restart: Callable[[bool], Awaitable[bool]]) -> None:
        self.installation.plugin_manager.bind(restart)

    def forget_session(self, session_dir: Path) -> bool:
        return self.installation.forget_session(session_dir)

    async def status(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.installation.status)

    @staticmethod
    async def _while_stopped(stop: StopRuntime, work: Callable[[], Awaitable[Any]]) -> None:
        if not await stop(work):
            from nekopower.dsh import DshUnavailable

            raise DshUnavailable("dsh is in use: a commission is running in it")

    async def install(self, stop: StopRuntime, on_progress: Any = None, *, desktop: bool = False) -> None:
        del desktop  # No desktop app has it.
        # An installation already at the requested version needs no restart.
        if not await asyncio.to_thread(self.installed):
            await self._while_stopped(stop, lambda: self.installation.install(on_progress))

    async def uninstall(self, stop: StopRuntime, *, purge: bool = False) -> None:
        await self._while_stopped(stop, lambda: self.installation.uninstall(purge=purge))

    async def plugins(self, runtime: Any) -> dict[str, Any]:
        running = list(runtime.running_plugins) if runtime is not None else []
        manager = self.installation.plugin_manager
        if await asyncio.to_thread(self.installed):
            await manager.look()
        return await asyncio.to_thread(manager.overview, running)

    async def restart_for_plugins(
        self, now: bool, stop: StopRuntime, interrupt: Callable[[str, str], Awaitable[Any]],
    ) -> bool:
        async def clear() -> None:
            await interrupt(self.name, "dsh was ended to start it again with other plugins")

        # Interrupt commissions only when the user explicitly requests it.
        return await stop(clear=clear if now else None)

    async def close_plugins(self) -> None:
        await self.installation.plugin_manager.aclose()
