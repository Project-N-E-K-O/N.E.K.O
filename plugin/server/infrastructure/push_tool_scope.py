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
"""Whether a plugin's push may make the character use tools that are not its own.

A push is not the user's request, yet it used to open a turn with every tool in
reach: commentary was handed to a task agent, and a stranger's words in a
relayed live chat could start work on this computer. By default such a turn now
only has the pushing plugin's own tools (``main_logic.core.push_scope`` applies
that). The user can switch the limit off, or leave single plugins out of it.

Kept in ``plugin_push_tool_scope.json`` under the config dir. The plugin server
owns it and stamps each push it forwards, so the main server reads no setting.
A file that cannot be read counts as the default: the limit holds.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Iterable

from plugin.logging_config import get_logger

logger = get_logger("server.infrastructure.push_tool_scope")

FILENAME = "plugin_push_tool_scope.json"
# The bundled reminders are the user's own requests, due later.
DEFAULT_EXEMPT = ("memo_reminder",)
MAX_EXEMPT = 200
MAX_PLUGIN_ID_LENGTH = 200


@dataclass(frozen=True, slots=True)
class PushToolScope:
    own_tools_only: bool = True
    exempt: tuple[str, ...] = DEFAULT_EXEMPT

    def unrestricted(self, plugin_id: str) -> bool:
        return not self.own_tools_only or plugin_id in self.exempt

    def as_dict(self) -> dict[str, Any]:
        return {"own_tools_only": self.own_tools_only, "exempt": list(self.exempt)}


_lock = threading.Lock()
_write_lock = threading.Lock()
_held: PushToolScope | None = None


def clean_exempt(ids: Iterable[str]) -> tuple[str, ...]:
    """Plugin ids stripped, without blanks or repeats, in the order given."""
    return tuple(dict.fromkeys(name.strip() for name in ids if name.strip()))


def _config_manager() -> Any:
    from utils.config_manager import get_config_manager

    return get_config_manager()


def _read() -> PushToolScope:
    try:
        raw = _config_manager().load_json_config(FILENAME, default_value={})
    except FileNotFoundError:
        return PushToolScope()
    except Exception as exc:
        logger.warning("push tool scope could not be read, the limit stays on: error={}", type(exc).__name__)
        return PushToolScope()
    if not isinstance(raw, dict):
        return PushToolScope()
    own = raw.get("own_tools_only")
    exempt = raw.get("exempt")
    return PushToolScope(
        own_tools_only=own if isinstance(own, bool) else True,
        exempt=(
            clean_exempt(exempt)
            if isinstance(exempt, list) and all(isinstance(item, str) for item in exempt)
            else DEFAULT_EXEMPT
        ),
    )


def get_push_tool_scope() -> PushToolScope:
    """The setting. The first call reads the file: not for an event loop."""
    global _held
    with _lock:
        if _held is not None:
            return _held
    read = _read()  # not under ``_lock``
    with _lock:
        if _held is None:
            _held = read
        return _held


def set_push_tool_scope(*, own_tools_only: bool, exempt: Iterable[str]) -> PushToolScope:
    """Write the setting, then hold it; a write that fails raises and changes nothing. Blocking."""
    global _held
    scope = PushToolScope(own_tools_only=own_tools_only, exempt=clean_exempt(exempt))
    with _write_lock:
        _config_manager().save_json_config(FILENAME, scope.as_dict())
        with _lock:
            _held = scope
    return scope


def reset_cache_for_testing() -> None:
    global _held
    with _write_lock, _lock:
        _held = None
