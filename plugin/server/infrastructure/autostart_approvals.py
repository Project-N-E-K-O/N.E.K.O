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

"""Per-plugin auto-start approval gate backed by :class:`HostStateStore`.

Auto-start approval is stored positively as
``plugins.<plugin_id>.runtime.autostart_approved`` inside
``plugin_host_state.json``:

* :func:`mark_autostart_pending` records ``autostart_approved = False`` (and
  ``autostart_pending = True``) so newly installed third-party code cannot
  autostart until the user explicitly turns on its auto-start switch.
* :func:`clear_autostart_pending` records ``autostart_approved = True`` (and
  removes ``autostart_pending``) once explicit approval or cleanup succeeds.
* When ``HostStateStore`` is in uniform fail-closed ``corrupt_locked`` mode:
  - :func:`is_autostart_approved` returns ``False`` (or raises ``OSError``
    when ``strict=True``);
  - mutations refuse to overwrite disk and return ``False``.
"""

from __future__ import annotations

import threading
from typing import Any

from plugin.logging_config import get_logger
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.host_state_store import (
    HOST_STATE_FILENAME,
    HostStateStore,
    get_host_state_store,
    make_default_permissions_entry,
    make_default_plugin_entry,
)

logger = get_logger("server.infrastructure.autostart_approvals")

PENDING_FILENAME = HOST_STATE_FILENAME
LEGACY_PENDING_FILENAME = "plugin_autostart_pending.json"

_lock = threading.RLock()


def _store() -> HostStateStore:
    return get_host_state_store()


def _is_entry_pending(entry: dict[str, Any]) -> bool:
    """Return True iff ``entry`` represents a plugin awaiting auto-start approval."""
    runtime = entry.get("runtime")
    if not isinstance(runtime, dict):
        return False
    if runtime.get("autostart_approved") is True:
        return False
    if runtime.get("autostart_pending") is True:
        return True
    install = entry.get("install")
    if isinstance(install, dict) and install.get("root_id") == "user":
        return True
    if (
        install is None
        and runtime.get("enabled") is None
        and runtime.get("auto_start") is None
        and entry.get("permissions") == make_default_permissions_entry()
    ):
        return True
    return False


def mark_autostart_pending(plugin_id: str) -> bool:
    """Record that ``plugin_id`` awaits explicit auto-start approval.

    Sets ``autostart_approved = False`` in :class:`HostStateStore`.
    Returns whether the record is durable.
    """
    normalized = str(plugin_id or "").strip()
    if not normalized:
        return True
    with _lock:
        store = _store()

        def _mark(draft: dict[str, Any]) -> None:
            entry = draft["plugins"].setdefault(normalized, make_default_plugin_entry())
            entry["runtime"]["autostart_approved"] = False
            entry["runtime"]["autostart_pending"] = True

        try:
            store.mutate(_mark, skip_if_unchanged=True)
        except Exception as exc:
            logger.error(
                "plugin {} could not be recorded as awaiting approval in {}: {}",
                normalized,
                HOST_STATE_FILENAME,
                exc,
            )
            return False
        logger.info(
            "plugin {} installed; it will not autostart until the user enables its auto-start switch",
            normalized,
        )
        return True


def clear_autostart_pending(plugin_id: str) -> bool:
    """Clear a pending gate after explicit approval or source cleanup.

    Sets ``autostart_approved = True`` in :class:`HostStateStore`.
    Returns whether the change is durable.
    """
    normalized = str(plugin_id or "").strip()
    if not normalized:
        return True
    with _lock:
        store = _store()

        def _clear(draft: dict[str, Any]) -> None:
            entry = draft["plugins"].get(normalized)
            if not isinstance(entry, dict):
                return
            entry["runtime"]["autostart_approved"] = True
            entry["runtime"].pop("autostart_pending", None)

        try:
            store.mutate(_clear, skip_if_unchanged=True)
        except Exception as exc:
            logger.error(
                "plugin {} pending approval removal could not be persisted in {}: {}",
                normalized,
                HOST_STATE_FILENAME,
                exc,
            )
            return False
        return True


def get_autostart_pending_snapshot() -> frozenset[str]:
    """Read once for a projection of plugins awaiting explicit auto-start approval."""
    with _lock:
        store = _store()
        try:
            snap = store.snapshot()
        except ServerDomainError:
            return frozenset()
        return frozenset(
            plugin_id
            for plugin_id, entry in snap["plugins"].items()
            if isinstance(plugin_id, str)
            and isinstance(entry, dict)
            and _is_entry_pending(entry)
        )


def is_autostart_approved(plugin_id: str, *, strict: bool = False) -> bool:
    """Whether ``plugin_id`` may autostart; fail-closed on ``corrupt_locked``."""
    normalized = str(plugin_id or "").strip()
    with _lock:
        store = _store()
        try:
            snap = store.snapshot()
        except ServerDomainError as exc:
            if strict:
                raise OSError(f"Failed to read {HOST_STATE_FILENAME}: {exc.code}") from exc
            return False
        if not normalized:
            return True
        entry = snap["plugins"].get(normalized)
        if not isinstance(entry, dict):
            return True
        return not _is_entry_pending(entry)


def _reset_cache_for_testing() -> None:
    with _lock:
        _store().reset_cache()
