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
from pathlib import Path
from typing import Any, Callable

from fastapi import HTTPException

from plugin.core.registry import is_builtin_plugin_dir
from plugin.logging_config import get_logger
from plugin.server.application.plugins.permission_service import (
    SOURCE_UNKNOWN,
    SourceUnreadable,
    current_source,
    permission_store,
    read_source,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.config_paths import (
    _registered_plugin_config_candidates,
    get_plugin_config_path,
)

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


_lock = threading.Lock()
_held: _Kept | None = None


def _config_manager() -> Any:
    from utils.config_manager import get_config_manager

    return get_config_manager()


def _load_locked() -> _Kept:
    """Call with ``_lock`` held. Reads the file the first time; raises ``OSError`` while it cannot."""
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
            _held = _Kept(limited=BUNDLED_EXEMPT)
    return _held


def _keep(change: Callable[[_Kept], _Kept]) -> None:
    """Blocking. When the file cannot be read or written, raises and changes nothing."""
    global _held
    with _lock:
        kept = change(_load_locked())
        _config_manager().save_json_config(
            FILENAME, {"own_tools_only": kept.own_tools_only, "limited": list(kept.limited)},
        )
        _held = kept


def own_tools_only() -> bool:
    """Whether the limit is on. The first call reads a file: not for an event loop. Never raises."""
    with _lock:
        try:
            return _load_locked().own_tools_only
        except OSError as exc:
            logger.warning("push tool scope could not be read, the limit is on: error={}", type(exc).__name__)
            return True


def set_own_tools_only(value: bool) -> None:
    _keep(lambda kept: replace(kept, own_tools_only=value))


def _is_bundled_exempt(plugin_id: str) -> bool:
    """Whether this is one of ``BUNDLED_EXEMPT``, and the bundled copy of it. Raises when the registry is busy.

    By the directory it runs from: the install source is not known yet while
    the first plugins start, when a reminder that is overdue is pushed. What is
    registered and what is running both count, also when the files are gone: a
    lookup would then go on to the bundled copy.
    """
    if plugin_id not in BUNDLED_EXEMPT:
        return False
    paths = [Path(path) for path in _registered_plugin_config_candidates(plugin_id) if path]
    if not paths:
        try:
            paths = [get_plugin_config_path(plugin_id)]
        except HTTPException:  # not there
            return False
    return all(is_builtin_plugin_dir(path.parent) for path in paths)


def is_exempt(plugin_id: str) -> bool:
    """Whether the user lets this plugin's pushes use every tool. Raises when that cannot be read."""
    if _is_bundled_exempt(plugin_id):
        with _lock:
            return plugin_id not in _load_locked().limited
    return permission_store.pushes_every_tool(plugin_id, source=current_source(plugin_id))


def set_exempt(plugin_id: str, value: bool) -> None:
    """Blocking; call under the plugin operation lock. Raises when it cannot be read or saved.

    Written also when it seems to hold already: what cannot be told just now
    reads as "not exempt", and the user's no would be lost.
    """
    if _is_bundled_exempt(plugin_id):
        _keep(lambda kept: replace(kept, limited=tuple(
            name for name in BUNDLED_EXEMPT if (not value if name == plugin_id else name in kept.limited)
        )))
    elif value:
        try:
            source = read_source(plugin_id)
        except SourceUnreadable as exc:
            # Kept as given to a plugin without a source, it would show as on and lapse later.
            raise ServerDomainError(
                SOURCE_UNKNOWN, "the plugin's install source cannot be read right now", 409,
                details={"plugin_id": plugin_id},
            ) from exc
        permission_store.set_push_every_tool(plugin_id, True, source=source)
    else:
        permission_store.set_push_every_tool(plugin_id, False, source=None)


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
    None when it cannot be read, and the switch is still there to be seen and set."""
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
