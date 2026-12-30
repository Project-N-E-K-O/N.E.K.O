"""The lesson supplies the opener, not the WebSocket's session setup."""

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import WebSocketDisconnect

from main_routers import websocket_router as router


@pytest.mark.parametrize(
    ("reason", "switch", "new_character", "expected"),
    [
        ("yui15-after-chat", False, False, None),
        ("yui15-after-chat", False, True, None),
        ("yui15-after-chat", True, False, "ordinary"),
        ("tutorial-completed", False, False, "ordinary"),
        ("tutorial-skipped", False, True, "new-character"),
        ("ws-open", False, False, "ordinary"),
    ],
)
def test_lesson_opener_retains_language_agent_restore_and_focus(monkeypatch, reason, switch, new_character, expected):
    class Session:
        pending_agent_callbacks = []
        websocket = None
        set_user_language = Mock()
        resync_focus_for_new_window = AsyncMock()
        cleanup = AsyncMock()

    class Socket:
        client = "lesson-test"
        sent = False

        async def accept(self):
            pass

        async def receive_text(self):
            if self.sent:
                raise WebSocketDisconnect()
            self.sent = True
            return json.dumps({
                "action": "greeting_check", "reason": reason, "is_switch": switch,
                "language": "ja", "render_language": "zh-CN",
            })

    session, ids = Session(), {}
    restore, schedule = AsyncMock(), Mock()
    character = AsyncMock(return_value=new_character)
    monkeypatch.setattr(router, "get_config_manager", object)
    monkeypatch.setattr(router, "get_session_manager", lambda: {"Test": session})
    monkeypatch.setattr(router, "get_session_id", lambda: ids)
    monkeypatch.setattr(router, "_ws_disconnect_time", {})
    monkeypatch.setattr(router, "_ws_active_count", {})
    monkeypatch.setattr(router, "_publish_agent_intent_restore_signal", restore)
    monkeypatch.setattr(router, "_fire_task", lambda coro: coro.close())
    monkeypatch.setattr(router, "has_new_character_greeting_pending", character)
    monkeypatch.setattr(router, "_schedule_greeting_task", schedule)

    asyncio.run(router.websocket_endpoint(Socket(), "Test"))
    session.set_user_language.assert_any_call("ja")
    restore.assert_called_once_with("Test", new_session=True)
    session.resync_focus_for_new_window.assert_called_once_with()
    if expected is None:
        character.assert_not_called()
        schedule.assert_not_called()
    else:
        schedule.assert_called_once()
        assert schedule.call_args.args[:2] == ("Test", expected)
