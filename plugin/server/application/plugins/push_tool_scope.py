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

An exemption is part of the plugin's permission record: it holds for the install
source it was given for, and the write that uninstalls the plugin, or hands its
id to another source, takes it away. The bundled plugins in ``BUNDLED_EXEMPT``
need none, unless the user said no; that, and the switch, are kept in
``plugin_push_tool_scope.json`` under the config dir. What cannot be read counts
as "limited".
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from typing import Any

from fastapi import HTTPException

from plugin.core.registry import is_builtin_plugin_dir
from plugin.logging_config import get_logger
from plugin.server.application.plugins.permission_service import (
    current_source,
    permission_record,
    permission_store,
)
from plugin.server.infrastructure.config_paths import get_plugin_config_path
from plugin.server.infrastructure.plugin_permissions import PUSH_EVERY_TOOL

logger = get_logger("server.plugins.push_tool_scope")

FILENAME = "plugin_push_tool_scope.json"
# The reminders are the user's own requests, due later.
BUNDLED_EXEMPT = ("memo_reminder",)


@dataclass(frozen=True, slots=True)
class _Kept:
    """What the file holds."""

    own_tools_only: bool = True
    # Those of ``BUNDLED_EXEMPT`` the user does not exempt.
    limited: tuple[str, ...] = ()


_CLOSED = _Kept(limited=BUNDLED_EXEMPT)

_lock = threading.Lock()
_held: _Kept | None = None


def _config_manager() -> Any:
    from utils.config_manager import get_config_manager

    return get_config_manager()


def _load_locked() -> _Kept:
    """Reads the file the first time. Raises ``OSError`` while it is there and cannot be read."""
    global _held
    if _held is None:
        try:
            # No default passed: the loader would hand it out for a failed read too.
            raw = _config_manager().load_json_config(FILENAME)
        except FileNotFoundError:
            raw = {}
        except ValueError:
            raw = None
        if isinstance(raw, dict):
            own, limited = raw.get("own_tools_only"), raw.get("limited", [])
            _held = _Kept(
                own_tools_only=own if isinstance(own, bool) else True,
                limited=tuple(
                    name for name in BUNDLED_EXEMPT if not isinstance(limited, list) or name in limited
                ),
            )
        else:
            logger.warning("push tool scope file is damaged, the limit is on until it is set again")
            _held = _CLOSED
    return _held


def _kept() -> _Kept:
    with _lock:
        try:
            return _load_locked()
        except OSError as exc:
            logger.warning("push tool scope could not be read, the limit is on: error={}", type(exc).__name__)
            return _CLOSED  # read again next time


def _keep(**change: Any) -> None:
    global _held
    with _lock:
        kept = replace(_load_locked(), **change)
        _config_manager().save_json_config(
            FILENAME, {"own_tools_only": kept.own_tools_only, "limited": list(kept.limited)},
        )
        _held = kept


def own_tools_only() -> bool:
    """Whether the limit is on. The first call reads a file: not for an event loop. Never raises."""
    return _kept().own_tools_only


def set_own_tools_only(value: bool) -> None:
    """Blocking. When the file cannot be read or written, raises and changes nothing."""
    _keep(own_tools_only=value)


def _bundled_exempt(plugin_id: str) -> bool:
    """Whether this is one of ``BUNDLED_EXEMPT``, and the bundled copy of it.

    By the directory it runs from: the install source is not known yet while
    the first plugins start, when a reminder that is overdue is pushed.
    """
    if plugin_id not in BUNDLED_EXEMPT:
        return False
    try:
        return is_builtin_plugin_dir(get_plugin_config_path(plugin_id).parent)
    except (HTTPException, TimeoutError):  # not there, or the registry is busy
        return False


def is_exempt(plugin_id: str) -> bool:
    """Whether the user lets this plugin's pushes use every tool. Raises when the permission records cannot be read."""
    if _bundled_exempt(plugin_id):
        return plugin_id not in _kept().limited
    return permission_record(plugin_id).get(PUSH_EVERY_TOOL) is True


def set_exempt(plugin_id: str, value: bool) -> None:
    """Blocking; call under the plugin operation lock. Raises when it cannot be read or saved."""
    if is_exempt(plugin_id) == value:
        return
    if _bundled_exempt(plugin_id):
        limited = set(_kept().limited) ^ {plugin_id}
        _keep(limited=tuple(name for name in BUNDLED_EXEMPT if name in limited))
    else:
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
    """The whole setting, for the settings page. Never raises: ``exempt`` is
    None when the permission records cannot be read, and the switch is still
    there to be seen and set."""
    try:
        ids = {*BUNDLED_EXEMPT, *permission_store.push_every_tool_ids()}
        exempt = [name for name in sorted(ids) if is_exempt(name)]
    except Exception as exc:
        logger.warning("push exemptions could not be listed: error={}", type(exc).__name__)
        exempt = None
    return {"own_tools_only": own_tools_only(), "exempt": exempt}


def reset_cache_for_testing() -> None:
    global _held
    with _lock:
        _held = None
