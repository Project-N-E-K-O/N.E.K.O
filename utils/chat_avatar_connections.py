"""Live chat notification sockets; image data is always fetched over HTTP."""

import asyncio
from collections.abc import Mapping
import json
from typing import Any
import weakref

_connections = weakref.WeakSet()


def register_chat_avatar_connection(websocket):
    _connections.add(websocket)


def unregister_chat_avatar_connection(websocket):
    _connections.discard(websocket)


async def _broadcast_payload(payload: str) -> None:
    """Broadcast a JSON text payload across all connected chat sockets with a 2s timeout."""

    async def send(websocket):
        try:
            await asyncio.wait_for(websocket.send_text(payload), timeout=2.0)
        except Exception:
            # A closed/slow transport cannot invalidate a successful disk commit.
            pass

    await asyncio.gather(*(send(websocket) for websocket in list(_connections)))


async def notify_chat_avatar_changed(character_uid: str, revision: str):
    payload = json.dumps({"type": "chat_avatar_changed", "character_uid": character_uid,
                          "revision": revision})
    await _broadcast_payload(payload)


async def notify_user_avatar_changed(revision: str) -> None:
    """Tell every chat page to read the user's own avatar again."""
    await _broadcast_payload(json.dumps({"type": "user_avatar_changed", "revision": revision}))


def diff_conversation_settings_keys(
    previous_settings: Mapping[str, Any] | None,
    current_settings: Mapping[str, Any] | None,
) -> list[str]:
    """Return sorted setting keys whose persisted value or type changed."""
    prev = previous_settings if isinstance(previous_settings, Mapping) else {}
    curr = current_settings if isinstance(current_settings, Mapping) else {}
    changed: list[str] = []
    for key in sorted(set(prev.keys()) | set(curr.keys())):
        if (key in prev) != (key in curr):
            changed.append(key)
            continue
        prev_val = prev[key]
        curr_val = curr[key]
        if type(prev_val) is not type(curr_val) or prev_val != curr_val:
            changed.append(key)
    return changed


async def notify_conversation_settings_changed(
    revision: int,
    changed_keys: list[str] | tuple[str, ...],
    ui_language: str | None = None,
    ui_language_revision: int | None = None,
) -> None:
    """Notify all connected chat windows to refresh conversation settings."""
    # ui_language and ui_language_revision are part of the multi-window settings
    # broadcast contract consumed by follow-up PR 2 (self_settings).
    body: dict[str, Any] = {
        "type": "conversation_settings_changed",
        "revision": revision,
        "changed_keys": list(changed_keys or ()),
        "ui_language": ui_language,
    }
    if ui_language_revision is not None:
        body["ui_language_revision"] = ui_language_revision
    payload = json.dumps(body)
    await _broadcast_payload(payload)


async def notify_conversation_settings_write_result(result: Any) -> list[str]:
    """Broadcast a settings-change notice only when revision advanced and fields changed."""
    if not getattr(result, "success", False) or getattr(result, "conflict", False):
        return []
    snapshot = getattr(result, "snapshot", None)
    if snapshot is None:
        return []
    previous = getattr(result, "previous", None)
    if previous is not None and snapshot.revision <= previous.revision:
        return []
    changed_keys = diff_conversation_settings_keys(
        previous.settings if previous is not None else None,
        snapshot.settings,
    )
    if not changed_keys:
        return []
    await notify_conversation_settings_changed(snapshot.revision, changed_keys)
    return changed_keys
