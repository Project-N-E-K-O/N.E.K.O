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

"""How long one commission may work, and how many messages it may be sent, in a runtime that reports no tokens.

The two limits that stand in there for the limit of tokens
(``usage_limit.py``, whose store this is one more of), as the user set
them: ``seconds`` and ``messages``, each by itself. What is not set goes by
the settings of the build (``ACP_WORK_LIMIT_SECONDS``,
``ACP_WORK_LIMIT_MESSAGES``). They are read when a commission begins, so a
change holds for those that begin after it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from nekopower.host.usage_limit import UsageLimitStore

logger = logging.getLogger(__name__)

_FILE_VERSION = 1
NAMES = ("seconds", "messages")


def defaults() -> dict[str, int]:
    from config.nekopower_settings import ACP_WORK_LIMIT_MESSAGES, ACP_WORK_LIMIT_SECONDS

    return {"seconds": int(ACP_WORK_LIMIT_SECONDS or 0), "messages": int(ACP_WORK_LIMIT_MESSAGES or 0)}


def bounds() -> dict[str, tuple[int, int]]:
    """Return the least and the most each can be set to."""
    from config.nekopower_settings import ACP_WORK_LIMIT_MESSAGES_BOUNDS, ACP_WORK_LIMIT_SECONDS_BOUNDS

    return {"seconds": ACP_WORK_LIMIT_SECONDS_BOUNDS, "messages": ACP_WORK_LIMIT_MESSAGES_BOUNDS}


def settable(name: str, value: Any) -> bool:
    least, most = bounds()[name]
    return isinstance(value, int) and not isinstance(value, bool) and least <= value <= most


class WorkLimitStore(UsageLimitStore):
    """The two limits the user set, kept in a file next to the ledger; ``get`` returns those that are set, by name."""

    def _accepts(self, value: Any) -> bool:
        return isinstance(value, Mapping) and all(
            name in NAMES and (given is None or settable(name, given)) for name, given in value.items()
        )

    def _of_file(self, raw: Mapping[str, Any]) -> Any:
        return {name: raw[name] for name in NAMES if settable(name, raw.get(name))}

    def _to_file(self, value: Any) -> dict[str, Any] | None:
        return {"version": _FILE_VERSION, **value} if value else None

    async def get(self) -> Any:
        return dict(await super().get() or {})

    async def _put(self, value: Any) -> None:
        """Change the limits that are named, None back to the default; the other stays as it is."""
        await self.get()
        if not self._known:
            # Written now, it would take the other one away.
            raise OSError("the limits set before cannot be read this moment")
        async with self._lock:
            now = {name: given for name, given in {**(self._kept or {}), **value}.items() if given is not None}
            await self._keep(now, self._path())


def view(chosen: Mapping[str, int]) -> dict[str, dict[str, int | None]]:
    """The two limits as a page shows them: what holds, what the user set, the default, and what each can be set within."""
    usual, within = defaults(), bounds()
    return {
        name: {
            "value": chosen.get(name, usual[name]) or None, "set": chosen.get(name), "default": usual[name] or None,
            "min": within[name][0], "max": within[name][1],
        }
        for name in NAMES
    }
