"""A fixed window names a *specific* character, independent of the default."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import suppress

from utils.config_manager.reserved_schema import get_character_uid


CHANGED = 4409


def unique_uid(profiles, name: str) -> str | None:
    if not isinstance(profiles, dict) or not isinstance(name, str) or not name:
        return None
    profile = profiles.get(name)
    uid = get_character_uid(profile) if isinstance(profile, dict) else None
    if not uid or any(
        key != name and isinstance(row, dict) and get_character_uid(row) == uid
        for key, row in profiles.items()
    ):
        return None
    return uid


def pin(socket) -> str | None:
    """Only absence is unpinned. Empty, invalid and ambiguous pins cannot match."""
    params = getattr(socket, "query_params", None)
    if not isinstance(params, Mapping) or "character_uid" not in params:
        return None
    if hasattr(params, "getlist") and len(params.getlist("character_uid")) != 1:
        return ""
    return params["character_uid"] or ""


def matches(socket, name: str, manager) -> bool:
    uid = pin(socket)
    return uid is None or owns_uid(manager, name, uid)


def owns_uid(manager, name: str, uid: str) -> bool:
    # Reloading the same manager is allowed. It is the identity, not the
    # readiness of the runtime, that matters when a reconnect ends a reload.
    if (not uid or getattr(manager, "lanlan_name", None) != name
            or getattr(manager, "_manager_shutdown", False) is True
            or getattr(manager, "_role_runtime_retired", False) is True
            or getattr(manager, "_window_registry_uid", uid) != uid
            or getattr(manager, "_window_initial_uid", uid) != uid):
        return False
    owner = getattr(manager, "_role_runtime", None)
    if owner is not None and owner.kernel.role_id != uid:
        return False
    return unique_uid(getattr(manager, "character_basic_config", None), name) == uid


def same_character(manager, uid: str | None) -> bool:
    """Only two known, distinct identities establish a replacement."""
    original = getattr(manager, "_window_initial_uid", None)
    return uid is None or not isinstance(original, str) or original == uid


async def refresh_profiles(manager, profiles, socket, *, prewarming_session=None, prewarming_uid=None) -> None:
    """Validate a newly read snapshot before using any prompt or voice from it."""
    name = getattr(manager, "lanlan_name", None)
    uid = unique_uid(profiles, name)
    # A prewarm follows its character even when the original page was
    # unpinned and a fixed page took over during the read.
    pinned = pin(socket)
    expected = prewarming_uid if pinned is None else pinned
    if expected is None or (expected == uid and owns_uid(manager, name, expected)):
        manager.character_basic_config = profiles
        return

    # Do not detach a newer controller if the initiating socket was superseded.
    if manager.websocket is socket and pinned is not None:
        manager.websocket = None
        manager._window_registry_uid = uid
        if prewarming_session is not None:
            # FixedSessions now hides this manager from disconnect cleanup.
            # Bind retirement to the original session before close can yield.
            # Renewal reset runs in the retirement worker. It would cancel
            # this prewarm while it is still closing its own transport.
            if manager.background_preparation_task is asyncio.current_task():
                manager.background_preparation_task = None
            manager.request_end_session(by_server=True, expected_session=prewarming_session)
        # Expulsion must release the controller before a disconnect can
        # reserve it for a page that no longer belongs to this character.
        expire = getattr(socket, "_neko_expire_profile", None)
        if not callable(expire) or expire(manager) is not True:
            with suppress(Exception):
                await socket.close(code=CHANGED)
    raise asyncio.CancelledError("character changed during session preparation")


class RoleChanged(KeyError):
    """An awaited operation lost its original manager slot."""


class FixedSessions(Mapping):
    """Keep live routing across same-role reloads, including after awaits.

    The WS handler consults the shared manager map throughout dispatch and
    cleanup. For this connection a different owner is a removed slot.
    """

    def __init__(self, sessions, name, socket):
        self.sessions = sessions
        self.name = name
        self.socket = socket

    def __getitem__(self, name):
        manager = self.sessions.get(name)
        if name != self.name or not matches(self.socket, name, manager):
            raise RoleChanged(name)
        return manager

    def __iter__(self):
        if self.name in self:
            yield self.name

    def __len__(self):
        return int(self.name in self)
