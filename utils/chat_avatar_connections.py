"""Live chat notification sockets; image data is always fetched over HTTP."""

import asyncio
import json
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


async def notify_conversation_settings_changed(
    revision: int,
    changed_keys: list[str] | tuple[str, ...],
    ui_language: str | None = None,
) -> None:
    """Notify all connected chat windows to refresh conversation settings."""
    payload = json.dumps(
        {
            "type": "conversation_settings_changed",
            "revision": revision,
            "changed_keys": list(changed_keys or ()),
            "ui_language": ui_language,
        }
    )
    await _broadcast_payload(payload)
