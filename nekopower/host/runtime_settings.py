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

"""Which runtime new work goes to when nothing says otherwise, as the user set it.

The built-in runtime unless the user names another on the page about the
runtime; it is kept in a file next to the ledger. That file is the host's and
not the runtime's: removing a runtime does not take the setting with it, and
new work goes to the built-in one while that runtime is not there.

What an earlier build kept with the installation of dsh is not read. It had an
``auto`` ("dsh wherever it is installed"), which is the built-in runtime here,
as is whatever else names no runtime.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from nekopower.runtime_drivers import RUNTIME_BUILTIN

logger = logging.getLogger(__name__)

_FILE_VERSION = 1
# What the setting of an earlier build could say besides a name.
_AUTO = "auto"


def named(value: Any) -> str:
    """Return the runtime a stored or asked-for value names; the built-in one for ``auto`` and for what is no name."""
    name = value.strip() if isinstance(value, str) else ""
    return RUNTIME_BUILTIN if name in ("", _AUTO) else name


class RuntimeSettingsStore:
    """The runtime new work goes to, kept in a file next to the ledger; no file while nothing was set."""

    def __init__(self, path: Path | Callable[[], Path]) -> None:
        self._path_source = path
        self._lock = asyncio.Lock()

    def _path(self) -> Path:
        source = self._path_source
        return Path(source() if callable(source) else source)

    def read(self) -> str:
        """Return the runtime new work goes to. Blocking: asked for where a runtime is chosen, in a worker."""
        import json

        try:
            raw = json.loads(self._path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return RUNTIME_BUILTIN
        except (OSError, ValueError) as exc:
            logger.warning("the runtime new work goes to cannot be read (%s); it is the built-in one", type(exc).__name__)
            return RUNTIME_BUILTIN
        return named(raw.get("default") if isinstance(raw, dict) else None)

    def _write(self, name: str) -> None:
        from utils.file_utils import atomic_write_json

        path = self._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, {"version": _FILE_VERSION, "default": name})

    async def get(self) -> str:
        """Return the runtime new work goes to."""
        return await asyncio.to_thread(self.read)

    async def put(self, name: str) -> None:
        """Set the runtime new work goes to; whether there is one of that name is for the caller to know."""
        from utils.asyncio_executor import to_thread_through_cancellation

        async with self._lock:
            # A write in its thread cannot be stopped, and the next one must not begin before it is over.
            await to_thread_through_cancellation(self._write, name)
