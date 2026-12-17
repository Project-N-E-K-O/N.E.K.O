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

"""Trusted, process-local device providers selected when the host is assembled.

The host owns the permission and lease of each slot. A provider contributes
its tool schemas and a lazy driver. The desktop driver accepts cancellable
actions and releases held input. The browser driver accepts named calls with
the host's refusal and reopen checks and owns the corresponding window.
The host can call open_driver() on the event loop: construct the driver
without blocking, and defer device I/O until an action is carried out.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING, Any

from config.nekopower_settings import HEADLESS_BROWSER_IDLE_CLOSE_SECONDS
from config.prompts.prompts_nekopower_builtin import (
    BROWSER_SCREENSHOT_TOOL_NAME,
    BROWSER_TOOLS,
    COMPUTER_TOOL,
    COMPUTER_TOOL_NAME,
    HEADLESS_BROWSER_SCREENSHOT_TOOL_NAME,
    HEADLESS_BROWSER_TOOLS,
)
from nekopower.host.capabilities import (
    BUILTIN_GROUP_BROWSER,
    BUILTIN_GROUP_HEADLESS_BROWSER,
    BUILTIN_GROUP_KEYBOARD_MOUSE,
    Capability,
    builtin_tool,
)

if TYPE_CHECKING:
    from nekopower.builtin.browser.tools import BrowserTools
    from nekopower.builtin.desktop import Desktop


class DesktopDeviceProvider:
    """One computer tool dispatching by its action argument; the driver also handles release."""

    def tools(self) -> Iterable[tuple[dict[str, Any], bool]]:
        yield COMPUTER_TOOL, True

    def open_driver(self) -> Desktop:
        from nekopower.builtin.desktop import Desktop

        return Desktop()


class BrowserDeviceProvider:
    """Browser tools, their image requirements and the matching browser installation."""

    def __init__(
        self,
        *,
        headless_only: bool = False,
        fallback_endpoint: Callable[[], Awaitable[str | None]] | None = None,
        fallback_available: Callable[[], bool] | None = None,
        fallback_closer: Callable[[], Awaitable[Any]] | None = None,
        fallback_killer: Callable[[], None] | None = None,
    ) -> None:
        self._headless_only = bool(headless_only)
        self._fallback_endpoint = None if self._headless_only else fallback_endpoint
        self._fallback_available = None if self._headless_only else fallback_available
        self._fallback_closer = None if self._headless_only else fallback_closer
        self._fallback_killer = None if self._headless_only else fallback_killer

    def tools(self) -> Iterable[tuple[dict[str, Any], bool]]:
        definitions = HEADLESS_BROWSER_TOOLS if self._headless_only else BROWSER_TOOLS
        screenshot_name = (
            HEADLESS_BROWSER_SCREENSHOT_TOOL_NAME if self._headless_only else BROWSER_SCREENSHOT_TOOL_NAME
        )
        for definition in definitions:
            yield definition, definition["name"] == screenshot_name

    def installed(self) -> bool:
        """Blocking probe; neither opens a driver nor starts a browser."""
        from nekopower.builtin.browser.launcher import NoBrowserError, pick_browser
        from nekopower.builtin.browser.settings import BrowserSettingsStore

        try:
            pick_browser(BrowserSettingsStore().load().executable)
            return True
        except NoBrowserError:
            if self._fallback_available is not None and self._fallback_available():
                return True
            return False

    def open_driver(self, *, own_ports: Callable[[], Iterable[int]] | None) -> BrowserTools:
        from nekopower.builtin.browser.session import BrowserSession
        from nekopower.builtin.browser.tools import BrowserTools

        if self._headless_only:
            return BrowserTools(
                BrowserSession(own_ports=own_ports, headless_only=True, tool_prefix="headless_"),
                tool_prefix="headless_",
                idle_close_seconds=HEADLESS_BROWSER_IDLE_CLOSE_SECONDS,
            )
        return BrowserTools(
            BrowserSession(
                own_ports=own_ports,
                fallback_endpoint=self._fallback_endpoint,
                fallback_closer=self._fallback_closer,
                fallback_killer=self._fallback_killer,
            )
        )


def registered_tools(
    desktop: DesktopDeviceProvider,
    browser: BrowserDeviceProvider,
    headless_browser: BrowserDeviceProvider | None = None,
) -> dict[str, dict[str, Capability]]:
    """Bind each tool to its slot's permission and lease before any driver is opened."""
    groups: dict[str, dict[str, Capability]] = {}
    registered_names: set[str] = set()
    providers: list[tuple[str, Any]] = [
        (BUILTIN_GROUP_KEYBOARD_MOUSE, desktop),
        (BUILTIN_GROUP_BROWSER, browser),
    ]
    if headless_browser is not None:
        providers.append((BUILTIN_GROUP_HEADLESS_BROWSER, headless_browser))
    for group, provider in providers:
        tools: dict[str, Capability] = {}
        for definition, needs_images in provider.tools():
            name = definition.get("name")
            if not isinstance(name, str) or not name or name.strip() != name or name in registered_names:
                raise ValueError(f"invalid or duplicate built-in tool name {name!r}")
            tools[name] = builtin_tool(group, definition, needs_images=needs_images)
            registered_names.add(name)
        groups[group] = tools
    # The desktop driver receives an action through one tool. Browser calls
    # pass the registered tool name to the driver as well as its arguments.
    if groups[BUILTIN_GROUP_KEYBOARD_MOUSE].keys() != {COMPUTER_TOOL_NAME}:
        raise ValueError(f"the desktop provider must register exactly {COMPUTER_TOOL_NAME!r}")
    if not groups[BUILTIN_GROUP_KEYBOARD_MOUSE][COMPUTER_TOOL_NAME].needs_images:
        raise ValueError("the desktop tool requires a model that can see screenshots")
    return groups
