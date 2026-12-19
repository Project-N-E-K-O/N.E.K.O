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
that). The user can switch the limit off, or exempt single plugins. The plugin
server stamps each push it forwards, so the main server reads no setting.

The switch is kept in ``plugin_push_tool_scope.json`` under the config dir. An
exemption is part of the plugin's permission record: it holds for the install
source it was given for, and the write that uninstalls the plugin, or hands its
id to another source, takes it away. What cannot be read counts as "limited".
"""
from __future__ import annotations

import threading
from typing import Any

from plugin.logging_config import get_logger
from plugin.server.application.plugins.permission_service import (
    current_source,
    permission_record,
    permission_store,
)
from plugin.server.infrastructure.plugin_permissions import PUSH_EVERY_TOOL, PluginSource

logger = get_logger("server.plugins.push_tool_scope")

FILENAME = "plugin_push_tool_scope.json"
# Exempt until the user says otherwise, as long as they are the bundled ones:
# the reminders are the user's own requests, due later.
BUNDLED_EXEMPT = ("memo_reminder",)
_BUNDLED = PluginSource("builtin")

_lock = threading.Lock()
_own_tools_only: bool | None = None


def _config_manager() -> Any:
    from utils.config_manager import get_config_manager

    return get_config_manager()


def own_tools_only() -> bool:
    """Whether the limit is on. The first call reads the file: not for an event loop. Never raises."""
    global _own_tools_only
    with _lock:
        if _own_tools_only is None:
            try:
                # No default passed: the loader would hand it out for a failed read too.
                raw = _config_manager().load_json_config(FILENAME)
            except OSError as exc:
                if not isinstance(exc, FileNotFoundError):
                    logger.warning("push tool scope could not be read, the limit is on: error={}", type(exc).__name__)
                    return True  # read again next time
                raw = None
            except ValueError:
                logger.warning("push tool scope file is damaged, the limit is on until it is set again")
                raw = None
            value = raw.get("own_tools_only") if isinstance(raw, dict) else None
            _own_tools_only = value if isinstance(value, bool) else True
        return _own_tools_only


def set_own_tools_only(value: bool) -> None:
    """Blocking. A write that fails raises and changes nothing."""
    global _own_tools_only
    with _lock:
        _config_manager().save_json_config(FILENAME, {"own_tools_only": value})
        _own_tools_only = value


def is_exempt(plugin_id: str) -> bool:
    """Whether the user lets this plugin's pushes use every tool. Raises when the permission records cannot be read."""
    answer = permission_record(plugin_id).get(PUSH_EVERY_TOOL)
    if isinstance(answer, bool):
        return answer
    return plugin_id in BUNDLED_EXEMPT and current_source(plugin_id) == _BUNDLED


def set_exempt(plugin_id: str, value: bool) -> None:
    """Blocking; call under the plugin operation lock. Raises when it cannot be read or saved."""
    if is_exempt(plugin_id) != value:
        permission_store.set_push_every_tool(plugin_id, value, source=current_source(plugin_id))


def every_tool(plugin_id: str) -> bool:
    """What holds for a push by ``plugin_id`` right now. Never raises."""
    if not own_tools_only():
        return True
    try:
        return is_exempt(plugin_id)
    except Exception as exc:
        logger.warning("push exemption could not be read, the limit holds: error={}", type(exc).__name__)
        return False


def push_tool_scope() -> dict[str, Any]:
    """The whole setting, for the settings page. Raises like :func:`is_exempt`."""
    ids = {*BUNDLED_EXEMPT, *permission_store.push_every_tool_ids()}
    return {"own_tools_only": own_tools_only(), "exempt": [name for name in sorted(ids) if is_exempt(name)]}


def reset_cache_for_testing() -> None:
    global _own_tools_only
    with _lock:
        _own_tools_only = None
