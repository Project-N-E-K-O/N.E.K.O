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
While the file is there and cannot be read the limit holds for every plugin,
the bundled reminders included: the user may have taken them off the list. It
is read again at the next push, and is not written over until it can be read.
Once read, the setting is held in memory: this process is its only writer, so
what it holds is what the user last set, whatever becomes of the file.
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


class PushToolScopeUnreadable(OSError):
    """The file is there and cannot be read just now."""


# What holds meanwhile.
_CLOSED = PushToolScope(own_tools_only=True, exempt=())


def _clean(ids: Iterable[str]) -> tuple[str, ...]:
    """Plugin ids stripped, without blanks or repeats, in the order given."""
    return tuple(dict.fromkeys(name.strip() for name in ids if name.strip()))


def _config_manager() -> Any:
    from utils.config_manager import get_config_manager

    return get_config_manager()


def _read() -> PushToolScope:
    """The stored setting; the default without a file. Raises ``PushToolScopeUnreadable``."""
    try:
        # No default passed: the loader would hand it out for a failed read too.
        raw = _config_manager().load_json_config(FILENAME)
    except FileNotFoundError:
        return PushToolScope()
    except OSError as exc:
        raise PushToolScopeUnreadable(str(exc)) from exc
    except ValueError:
        raw = None
    if not isinstance(raw, dict):
        # Damaged: nothing to wait for, and saving in the settings repairs it.
        logger.warning("push tool scope file is damaged, no plugin is exempt until it is set again")
        return _CLOSED
    own = raw.get("own_tools_only")
    exempt = raw.get("exempt")
    return PushToolScope(
        own_tools_only=own if isinstance(own, bool) else True,
        exempt=(
            _clean(exempt)
            if isinstance(exempt, list) and all(isinstance(item, str) for item in exempt)
            else ()
        ),
    )


def load_push_tool_scope() -> PushToolScope:
    """The setting. The first call reads the file: not for an event loop. Raises ``PushToolScopeUnreadable``."""
    global _held
    with _lock:
        if _held is not None:
            return _held
    read = _read()  # not under ``_lock``
    with _lock:
        if _held is None:
            _held = read
        return _held


def get_push_tool_scope() -> PushToolScope:
    """What holds for a push right now. Never raises."""
    try:
        return load_push_tool_scope()
    except PushToolScopeUnreadable as exc:
        logger.warning("push tool scope could not be read, no plugin is exempt: error={}", type(exc.__cause__ or exc).__name__)
        return _CLOSED


def change_push_tool_scope(
    *, own_tools_only: bool | None = None, add: Iterable[str] = (), remove: Iterable[str] = (),
) -> PushToolScope:
    """Change what is named and leave the rest, then hold it. Blocking.

    Changes, not a whole setting: a page opened earlier would otherwise put back
    an exemption taken away since. A write that fails raises and changes nothing.
    """
    global _held
    with _write_lock:
        now = load_push_tool_scope()
        gone = set(_clean(remove))
        exempt = tuple(name for name in _clean((*now.exempt, *add)) if name not in gone)
        if len(exempt) > MAX_EXEMPT:
            raise ValueError("too many exempt plugins")
        scope = PushToolScope(
            own_tools_only=now.own_tools_only if own_tools_only is None else own_tools_only, exempt=exempt,
        )
        _config_manager().save_json_config(FILENAME, scope.as_dict())
        with _lock:
            _held = scope
    return scope


def forget_plugin(plugin_id: str) -> None:
    """Drop the exemption of an uninstalled plugin: one installed later under its id was not exempted. Blocking."""
    if plugin_id in load_push_tool_scope().exempt:
        change_push_tool_scope(remove=[plugin_id])


def reset_cache_for_testing() -> None:
    global _held
    with _write_lock, _lock:
        _held = None
