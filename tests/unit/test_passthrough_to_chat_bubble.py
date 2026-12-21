"""Tests for ``LLMSessionManager.passthrough_to_chat_bubble`` and for the
``main_server`` proactive_message → chat-render wiring that replaced it.

Background — see PR-1110 (squashed ``c49d6fe89``), the PR-4 brief, and
#2835 (``1d654e302``), which rewired the host side:

The plugin v2 schema (``plugin/sdk/shared/core/push_message_schema.py``)
defines ``visibility=["chat"]`` to mean "render the plugin's own parts
verbatim in chat", orthogonally to ``ai_behavior``. The host renders that
through :py:meth:`LLMSessionManager.render_chat_blocks` as a source-labelled
SYSTEM message, for every ``ai_behavior`` — a plugin bubble must not wear
the assistant's identity, and with ``ai_behavior="blind"`` the content never
reaches the model at all.

``passthrough_to_chat_bubble`` was the previous receiver of that branch and
has NO production caller left; the unit tests below still cover it directly,
because it remains the only way to render verbatim text *as the assistant*
without touching chat history.

Two distinguishing assertions matter:

* mirror writes to ``sync_message_queue`` (cross_server picks it up
  and may inject into chat history).
* passthrough / render_chat_blocks do NOT — frontend sees the bubble,
  LLM never does.

We construct the manager via ``__new__`` (skipping the heavy real
``__init__`` that needs a config_manager) and stub only the attributes
these helpers read: ``websocket``, ``lanlan_name``, ``sync_message_queue``.
"""

from __future__ import annotations

import os
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../../")))

from main_logic.core import LLMSessionManager  # noqa: E402


class _ClientState:
    """Stand-in for FastAPI's ``WebSocketState`` enum.

    The production code in ``passthrough_to_chat_bubble`` does:
        ws.client_state == ws.client_state.CONNECTED
    so the actual *value* of ``client_state`` must expose an attribute
    ``CONNECTED`` that compares equal to itself when ``client_state`` is
    in the connected state, and not equal when disconnected.
    """

    def __init__(self, name: str):
        self._name = name

    # Class-level ``CONNECTED`` doesn't work for the production check
    # because the check reads it off the *instance*, not the class.
    @property
    def CONNECTED(self):
        return _ClientState._connected_singleton

    def __eq__(self, other):
        return isinstance(other, _ClientState) and other._name == self._name

    def __hash__(self):
        return hash(self._name)


_ClientState._connected_singleton = _ClientState("CONNECTED")
_DISCONNECTED_STATE = _ClientState("DISCONNECTED")


class _FakeWebsocket:
    """Minimal websocket stub that mimics FastAPI's WebSocket.client_state."""

    def __init__(self, connected: bool = True):
        self.client_state = _ClientState._connected_singleton if connected else _DISCONNECTED_STATE
        self.send_json = AsyncMock()


def _make_mgr(websocket=None, sync_queue=None) -> LLMSessionManager:
    """Build a minimal LLMSessionManager that exposes only the attributes
    ``passthrough_to_chat_bubble`` reads."""
    mgr = LLMSessionManager.__new__(LLMSessionManager)
    mgr.lanlan_name = "Test"
    mgr.websocket = websocket
    # passthrough_to_chat_bubble must NOT touch sync_message_queue;
    # we wire one up so we can later assert it stays untouched.
    mgr.sync_message_queue = sync_queue if sync_queue is not None else MagicMock()
    return mgr


# ──────────────────────────────────────────────────────────────────────
# Unit: passthrough_to_chat_bubble
# ──────────────────────────────────────────────────────────────────────


@pytest.mark.unit
async def test_passthrough_writes_to_websocket_with_passthrough_metadata():
    """Connected websocket + non-empty text → send_json invoked once with
    type=assistant_response, metadata.passthrough=True, source preserved."""
    ws = _FakeWebsocket(connected=True)
    mgr = _make_mgr(websocket=ws)

    assert (
        await mgr.passthrough_to_chat_bubble(
            "hello world",
            request_id="req-1",
            turn_id="turn-1",
            source="plugin",
        )
        is True
    )

    assert ws.send_json.await_count == 1
    payload = ws.send_json.await_args.args[0]
    assert payload["type"] == "assistant_response"
    assert payload["text"] == "hello world"
    assert payload["isNewMessage"] is True
    assert payload["turn_id"] == "turn-1"
    assert payload["request_id"] == "req-1"
    assert payload["metadata"] == {"source": "plugin", "passthrough": True}


@pytest.mark.unit
async def test_passthrough_can_carry_structured_image_blocks():
    ws = _FakeWebsocket(connected=True)
    mgr = _make_mgr(websocket=ws)
    blocks = [
        {"type": "text", "text": "look"},
        {"type": "image", "url": "http://127.0.0.1:48916/media/example"},
    ]

    assert await mgr.passthrough_to_chat_bubble("look", blocks=blocks) is True

    payload = ws.send_json.await_args.args[0]
    assert payload["blocks"] == blocks


@pytest.mark.unit
async def test_passthrough_sends_image_only_blocks_without_text():
    ws = _FakeWebsocket(connected=True)
    mgr = _make_mgr(websocket=ws)
    blocks = [{"type": "image", "url": "http://127.0.0.1:48916/media/example"}]

    assert await mgr.passthrough_to_chat_bubble("", blocks=blocks) is True

    payload = ws.send_json.await_args.args[0]
    assert payload["text"] == ""
    assert payload["blocks"] == blocks


@pytest.mark.unit
async def test_render_chat_blocks_uses_a_display_only_websocket_frame():
    ws = _FakeWebsocket(connected=True)
    mgr = _make_mgr(websocket=ws)
    blocks = [{"type": "image", "url": "http://127.0.0.1:48916/media/example"}]

    assert await mgr.render_chat_blocks(
        blocks, request_id="r", source="plugin", source_name="LifeKit"
    ) is True

    payload = ws.send_json.await_args.args[0]
    assert payload == {
        "type": "chat_blocks",
        "blocks": blocks,
        "request_id": "r",
        # source_name rides along so the bubble can name its origin: a plugin
        # may write in the character's voice, and for blind pushes she has no
        # memory of the content at all.
        "metadata": {
            "source": "plugin",
            "source_name": "LifeKit",
            "passthrough": True,
        },
    }


@pytest.mark.unit
async def test_passthrough_skips_sync_message_queue():
    """KEY contract: passthrough does NOT enqueue onto sync_message_queue.

    This is what distinguishes passthrough from
    ``mirror_assistant_output`` — the latter calls
    ``send_character_response`` which writes to ``sync_message_queue``,
    causing cross_server to add an ``AIMessage`` to chat history.
    Passthrough must keep the LLM blind.
    """
    ws = _FakeWebsocket(connected=True)
    sync_queue = MagicMock()
    mgr = _make_mgr(websocket=ws, sync_queue=sync_queue)

    await mgr.passthrough_to_chat_bubble("hello", request_id="r", source="plugin")

    sync_queue.put.assert_not_called()
    sync_queue.put_nowait.assert_not_called()


@pytest.mark.unit
async def test_passthrough_handles_empty_text_no_op():
    """Empty / whitespace-only text → no websocket call, no exception."""
    ws = _FakeWebsocket(connected=True)
    mgr = _make_mgr(websocket=ws)

    assert await mgr.passthrough_to_chat_bubble("", request_id="r") is False
    assert (
        await mgr.passthrough_to_chat_bubble("   \n\t  ", request_id="r") is False
    )
    assert (
        await mgr.passthrough_to_chat_bubble(None, request_id="r")  # type: ignore[arg-type]
        is False
    )

    ws.send_json.assert_not_called()


@pytest.mark.unit
async def test_passthrough_handles_disconnected_websocket_gracefully():
    """Disconnected websocket → send_json NOT called, no exception raised."""
    ws = _FakeWebsocket(connected=False)
    mgr = _make_mgr(websocket=ws)

    # Should not raise; should not call send_json (gate guards it).
    assert (
        await mgr.passthrough_to_chat_bubble("hello", request_id="r") is False
    )
    ws.send_json.assert_not_called()


@pytest.mark.unit
async def test_passthrough_handles_missing_websocket():
    """websocket=None → silently no-op, no AttributeError."""
    mgr = _make_mgr(websocket=None)
    # Should not raise.
    assert (
        await mgr.passthrough_to_chat_bubble("hello", request_id="r") is False
    )


@pytest.mark.unit
async def test_passthrough_send_failure_is_logged_not_raised():
    """If send_json raises (transient WS error), passthrough logs + swallows."""
    ws = _FakeWebsocket(connected=True)
    ws.send_json = AsyncMock(side_effect=RuntimeError("ws boom"))
    mgr = _make_mgr(websocket=ws)

    # Should not propagate the RuntimeError.
    assert (
        await mgr.passthrough_to_chat_bubble("hello", request_id="r") is False
    )
    # send_json was attempted exactly once.
    assert ws.send_json.await_count == 1


@pytest.mark.unit
async def test_passthrough_preserves_verbatim_whitespace_in_payload():
    """Receiver-side verbatim contract: the WS payload's ``text`` field
    must equal the input EXACTLY — leading/trailing whitespace, embedded
    newlines, and indentation must all survive.

    Codex PR #1128 r3182348366: prior code did ``clean = text.strip()``
    and forwarded ``clean``, defeating the caller-side fix in
    ``main_server`` (commit 0ac9e8881) that took care to pass raw_text.
    Stripping must happen ONLY in the empty-check, never in the send path.
    """
    ws = _FakeWebsocket(connected=True)
    mgr = _make_mgr(websocket=ws)

    raw = "  hello\n\n"
    await mgr.passthrough_to_chat_bubble(raw, request_id="r", source="plugin")

    assert ws.send_json.await_count == 1
    payload = ws.send_json.await_args.args[0]
    assert payload["text"] == raw, (
        f"passthrough must NOT strip text — got {payload['text']!r}, "
        f"expected {raw!r}"
    )


@pytest.mark.unit
async def test_passthrough_synthesizes_turn_id_when_missing():
    """When neither turn_id nor request_id is provided, the method must
    synthesize a turn_id so the frontend can group chunks into one bubble.
    """
    ws = _FakeWebsocket(connected=True)
    mgr = _make_mgr(websocket=ws)

    assert await mgr.passthrough_to_chat_bubble("hi", source="plugin") is True

    payload = ws.send_json.await_args.args[0]
    assert isinstance(payload["turn_id"], str)
    assert len(payload["turn_id"]) > 0


# ──────────────────────────────────────────────────────────────────────
# Integration-ish: main_server proactive_message → chat-render wiring
# ──────────────────────────────────────────────────────────────────────
#
# Verifies that the visibility contains "chat" branch in
# ``_handle_agent_event`` invokes ``render_chat_blocks`` — not
# ``passthrough_to_chat_bubble`` — on the resolved manager. The branch is
# gated on visibility alone; ai_behavior only decides whether the same parts
# also reach the model. We don't run the main_server package wholesale —
# we extract the function under test and call it with a stubbed event +
# a stubbed manager.


@pytest.mark.unit
async def test_main_server_proactive_chat_blind_renders_system_blocks(monkeypatch):
    """main_server's _handle_agent_event with visibility=["chat"] +
    ai_behavior="blind" must call mgr.render_chat_blocks exactly once with
    the event's text, source_kind, and task_id — and must NOT reach for
    passthrough_to_chat_bubble, which would wear the assistant's identity."""
    # Late import: main_server is heavy; only import when needed.
    from app import main_server

    fake_mgr = MagicMock()
    fake_mgr.passthrough_to_chat_bubble = AsyncMock()
    fake_mgr.render_chat_blocks = AsyncMock(return_value=True)
    fake_mgr.enqueue_agent_callback = MagicMock()
    fake_mgr.trigger_agent_callbacks = AsyncMock()
    fake_mgr.websocket = None  # disable HUD send for cleanliness
    fake_mgr._pending_agent_callback_task = None

    # Force the manager resolution helpers in main_server to find our fake.
    monkeypatch.setattr("app.main_server.character_runtime._get_session_manager", lambda name: fake_mgr)
    # Also bypass ``_is_websocket_connected`` so HUD path is skipped.
    monkeypatch.setattr("app.main_server.character_runtime._is_websocket_connected", lambda ws: False)

    event = {
        "event_type": "proactive_message",
        "lanlan_name": "Test",
        "text": "verbatim line",
        "summary": "verbatim line",
        "detail": "verbatim line",
        "channel": "plugin:foo",
        "task_id": "task-42",
        "delivery_mode": "silent",
        "ai_behavior": "blind",
        "visibility": ["chat"],
        "source_kind": "plugin",
        "source_name": "foo",
        "media_parts": [],
    }

    await main_server._handle_agent_event(event)

    # System message, not an assistant bubble: blind content never reaches the
    # model, so an assistant-looking bubble claims something she never said and
    # has no memory of.
    fake_mgr.passthrough_to_chat_bubble.assert_not_awaited()
    fake_mgr.render_chat_blocks.assert_awaited_once()
    call = fake_mgr.render_chat_blocks.await_args
    assert call.args[0] == [{"type": "text", "text": "verbatim line"}]
    assert call.kwargs.get("request_id") == "task-42"
    assert call.kwargs.get("source") == "plugin"
    # The plugin's own name labels the bubble.
    assert call.kwargs.get("source_name") == "foo"
    # silent + blind → LLM channel NOT engaged
    fake_mgr.enqueue_agent_callback.assert_not_called()


@pytest.mark.unit
async def test_main_server_proactive_chat_blind_preserves_verbatim_whitespace(monkeypatch):
    """Verbatim contract: the chat render must receive the RAW event text
    with leading/trailing whitespace intact, even though the empty-check / log /
    callback paths in _handle_agent_event use a stripped local. CodeRabbit
    PR #1128 r3182231689 — pre-fix the call shared the stripped local and
    silently swallowed surrounding whitespace/newlines."""
    from app import main_server

    fake_mgr = MagicMock()
    fake_mgr.passthrough_to_chat_bubble = AsyncMock()
    fake_mgr.render_chat_blocks = AsyncMock(return_value=True)
    fake_mgr.enqueue_agent_callback = MagicMock()
    fake_mgr.trigger_agent_callbacks = AsyncMock()
    fake_mgr.websocket = None
    fake_mgr._pending_agent_callback_task = None

    monkeypatch.setattr("app.main_server.character_runtime._get_session_manager", lambda name: fake_mgr)
    monkeypatch.setattr("app.main_server.character_runtime._is_websocket_connected", lambda ws: False)

    event = {
        "event_type": "proactive_message",
        "lanlan_name": "Test",
        "text": "  hello world\n\n",
        "channel": "plugin:foo",
        "task_id": "task-verbatim",
        "delivery_mode": "silent",
        "ai_behavior": "blind",
        "visibility": ["chat"],
        "source_kind": "plugin",
        "source_name": "foo",
        "media_parts": [],
    }

    await main_server._handle_agent_event(event)

    fake_mgr.render_chat_blocks.assert_awaited_once()
    call = fake_mgr.render_chat_blocks.await_args
    # Verbatim contract survives the move: compare against the event text
    # itself, so the whitespace under test cannot be lost to escaping here.
    assert call.args[0] == [{"type": "text", "text": event["text"]}]


@pytest.mark.unit
async def test_main_server_proactive_chat_respond_renders_as_system_and_still_responds(monkeypatch):
    """Chat visibility renders; ai_behavior decides what the model does.

    respond used to render nothing at all. It now shows the plugin's text as a
    system message AND hands the callback to the proactive manager, so the
    reader sees what prompted the reply rather than only the reply.
    """
    from app import main_server

    fake_mgr = MagicMock()
    fake_mgr.passthrough_to_chat_bubble = AsyncMock()
    fake_mgr.render_chat_blocks = AsyncMock(return_value=True)
    fake_mgr.enqueue_agent_callback = MagicMock()
    fake_mgr.submit_proactive_callback = MagicMock()
    fake_mgr.trigger_agent_callbacks = AsyncMock()
    fake_mgr.websocket = None
    fake_mgr._pending_agent_callback_task = None

    monkeypatch.setattr("app.main_server.character_runtime._get_session_manager", lambda name: fake_mgr)
    monkeypatch.setattr("app.main_server.character_runtime._is_websocket_connected", lambda ws: False)

    event = {
        "event_type": "proactive_message",
        "lanlan_name": "Test",
        "text": "tell the user something",
        "channel": "plugin:foo",
        "task_id": "task-43",
        "delivery_mode": "proactive",
        "ai_behavior": "respond",
        "visibility": ["chat"],
        "source_kind": "plugin",
        "source_name": "foo",
        "media_parts": [],
    }

    await main_server._handle_agent_event(event)

    fake_mgr.passthrough_to_chat_bubble.assert_not_called()
    fake_mgr.render_chat_blocks.assert_awaited_once()
    # respond → handed to the proactive delivery manager (which enqueues +
    # triggers at release time, gated on the playback/min-gap pacing).
    fake_mgr.submit_proactive_callback.assert_called_once()
    # And NOT the old direct path — guards against a future double-dispatch
    # regression (manager + direct enqueue both firing).
    fake_mgr.enqueue_agent_callback.assert_not_called()


@pytest.mark.unit
async def test_blind_with_proactive_delivery_mode_does_not_enqueue_callback(monkeypatch):
    """Defensive contract: ``ai_behavior="blind"`` MUST never reach the
    LLM channel, even if the upstream emitter sets ``delivery_mode`` to
    "proactive" or "passive". The plugin ``proactive_bridge`` already
    maps blind→silent, but that's an indirect translation contract — a
    future direct emitter (or another bridge) could violate it. The host
    side must enforce the invariant locally.

    This test deliberately constructs a malformed-from-the-bridge event
    (blind + proactive) that today the bridge wouldn't produce, to lock
    in the host-side defense.
    """
    from app import main_server

    fake_mgr = MagicMock()
    fake_mgr.passthrough_to_chat_bubble = AsyncMock()
    fake_mgr.render_chat_blocks = AsyncMock(return_value=True)
    fake_mgr.enqueue_agent_callback = MagicMock()
    fake_mgr.trigger_agent_callbacks = AsyncMock()
    fake_mgr.websocket = None
    fake_mgr._pending_agent_callback_task = None

    monkeypatch.setattr("app.main_server.character_runtime._get_session_manager", lambda name: fake_mgr)
    monkeypatch.setattr("app.main_server.character_runtime._is_websocket_connected", lambda ws: False)

    event = {
        "event_type": "proactive_message",
        "lanlan_name": "Test",
        "text": "blind text",
        "channel": "plugin:foo",
        "task_id": "task-blind-proactive",
        # Bridge contract says blind→silent; we deliberately violate it
        # here to exercise the defensive host-side check.
        "delivery_mode": "proactive",
        "ai_behavior": "blind",
        "visibility": ["chat"],
        "source_kind": "plugin",
        "source_name": "foo",
        "media_parts": [],
    }

    await main_server._handle_agent_event(event)

    # Host-side defense must downgrade delivery_mode to silent and skip
    # the LLM enqueue path even though the event arrived as "proactive".
    fake_mgr.enqueue_agent_callback.assert_not_called()
    fake_mgr.trigger_agent_callbacks.assert_not_called()
    # Chat passthrough still fires (visibility includes "chat", behavior is blind).
    fake_mgr.render_chat_blocks.assert_awaited_once()


@pytest.mark.unit
async def test_blind_with_passive_delivery_mode_does_not_enqueue_callback(monkeypatch):
    """Symmetric to the proactive case: blind + passive must also be
    forced to silent on the host side."""
    from app import main_server

    fake_mgr = MagicMock()
    fake_mgr.passthrough_to_chat_bubble = AsyncMock()
    fake_mgr.render_chat_blocks = AsyncMock(return_value=True)
    fake_mgr.enqueue_agent_callback = MagicMock()
    fake_mgr.trigger_agent_callbacks = AsyncMock()
    fake_mgr.websocket = None
    fake_mgr._pending_agent_callback_task = None

    monkeypatch.setattr("app.main_server.character_runtime._get_session_manager", lambda name: fake_mgr)
    monkeypatch.setattr("app.main_server.character_runtime._is_websocket_connected", lambda ws: False)

    event = {
        "event_type": "proactive_message",
        "lanlan_name": "Test",
        "text": "blind passive text",
        "channel": "plugin:foo",
        "task_id": "task-blind-passive",
        "delivery_mode": "passive",
        "ai_behavior": "blind",
        "visibility": ["chat"],
        "source_kind": "plugin",
        "source_name": "foo",
        "media_parts": [],
    }

    await main_server._handle_agent_event(event)

    fake_mgr.enqueue_agent_callback.assert_not_called()
    fake_mgr.render_chat_blocks.assert_awaited_once()


@pytest.mark.unit
async def test_passthrough_uses_resolved_source_kind_from_channel(monkeypatch):
    """When the event omits ``source_kind`` but the channel implies one
    (e.g. ``computer_use`` → ``cu``), the passthrough call must use the
    locally-resolved ``source_kind`` rather than the raw event field
    with a "plugin" default — otherwise non-plugin sources get
    mislabeled as ``plugin`` in the chat bubble metadata.
    """
    from app import main_server

    fake_mgr = MagicMock()
    fake_mgr.passthrough_to_chat_bubble = AsyncMock()
    fake_mgr.render_chat_blocks = AsyncMock(return_value=True)
    fake_mgr.enqueue_agent_callback = MagicMock()
    fake_mgr.trigger_agent_callbacks = AsyncMock()
    fake_mgr.websocket = None
    fake_mgr._pending_agent_callback_task = None

    monkeypatch.setattr("app.main_server.character_runtime._get_session_manager", lambda name: fake_mgr)
    monkeypatch.setattr("app.main_server.character_runtime._is_websocket_connected", lambda ws: False)

    event = {
        "event_type": "proactive_message",
        "lanlan_name": "Test",
        "text": "computer-use blind line",
        # No source_kind on event — must be derived from channel.
        "channel": "computer_use",
        "task_id": "task-cu-1",
        "delivery_mode": "silent",
        "ai_behavior": "blind",
        "visibility": ["chat"],
        "media_parts": [],
    }

    await main_server._handle_agent_event(event)

    fake_mgr.render_chat_blocks.assert_awaited_once()
    call = fake_mgr.render_chat_blocks.await_args
    # Channel "computer_use" must resolve to source_kind="cu", NOT "plugin".
    assert call.kwargs.get("source") == "cu"


@pytest.mark.unit
async def test_main_server_proactive_hud_only_blind_does_not_invoke_passthrough(monkeypatch):
    """visibility=["hud"] + ai_behavior="blind" → HUD-only toast path,
    passthrough must NOT fire (no "chat" in visibility)."""
    from app import main_server

    fake_mgr = MagicMock()
    fake_mgr.passthrough_to_chat_bubble = AsyncMock()
    fake_mgr.render_chat_blocks = AsyncMock(return_value=True)
    fake_mgr.enqueue_agent_callback = MagicMock()
    fake_mgr.trigger_agent_callbacks = AsyncMock()
    fake_mgr.websocket = None
    fake_mgr._pending_agent_callback_task = None

    monkeypatch.setattr("app.main_server.character_runtime._get_session_manager", lambda name: fake_mgr)
    monkeypatch.setattr("app.main_server.character_runtime._is_websocket_connected", lambda ws: False)

    event = {
        "event_type": "proactive_message",
        "lanlan_name": "Test",
        "text": "hud notice",
        "channel": "plugin:foo",
        "task_id": "task-44",
        "delivery_mode": "silent",
        "ai_behavior": "blind",
        "visibility": ["hud"],
        "source_kind": "plugin",
        "source_name": "foo",
        "media_parts": [],
    }

    await main_server._handle_agent_event(event)

    fake_mgr.passthrough_to_chat_bubble.assert_not_called()
    fake_mgr.enqueue_agent_callback.assert_not_called()


# ──────────────────────────────────────────────────────────────────────
# HUD visibility-gating contract (codex P2 — PR #1128)
# ──────────────────────────────────────────────────────────────────────
#
# These tests verify the v2 visibility contract for the HUD
# ``agent_notification`` send path. Why they need their own block: prior
# tests forced the websocket to disconnected so HUD never fired anyway —
# they couldn't tell whether HUD was suppressed by visibility or by the
# socket being down. Here we attach a real (mocked) websocket and assert
# on send_json calls.


def _hud_event(visibility, ai_behavior="blind", text="hud-or-chat line"):
    """Build a proactive_message event with the requested visibility/behavior."""
    return {
        "event_type": "proactive_message",
        "lanlan_name": "Test",
        "text": text,
        "channel": "plugin:foo",
        "task_id": "task-vis",
        "delivery_mode": "silent",
        "ai_behavior": ai_behavior,
        "visibility": visibility,
        "source_kind": "plugin",
        "source_name": "foo",
        "media_parts": [],
    }


def _hud_fake_mgr():
    fake_mgr = MagicMock()
    fake_mgr.passthrough_to_chat_bubble = AsyncMock()
    fake_mgr.render_chat_blocks = AsyncMock(return_value=True)
    fake_mgr.enqueue_agent_callback = MagicMock()
    fake_mgr.trigger_agent_callbacks = AsyncMock()
    fake_mgr.websocket = MagicMock()
    fake_mgr.websocket.send_json = AsyncMock()
    fake_mgr._pending_agent_callback_task = None
    return fake_mgr


def _patch_main_server(monkeypatch, fake_mgr):
    from app import main_server  # noqa: F401  (imported by callers)

    monkeypatch.setattr("app.main_server.character_runtime._get_session_manager", lambda name: fake_mgr)
    monkeypatch.setattr("app.main_server.character_runtime._is_websocket_connected", lambda ws: True)


def _hud_send_count(fake_mgr) -> int:
    """Return count of agent_notification frames sent on the websocket."""
    return sum(
        1
        for c in fake_mgr.websocket.send_json.await_args_list
        if c.args and isinstance(c.args[0], dict) and c.args[0].get("type") == "agent_notification"
    )


@pytest.mark.unit
async def test_direct_and_proactive_hud_frames_keep_distinct_optional_fields(monkeypatch):
    from app import main_server
    from config import USER_NOTIFICATION_ERROR_MAX_CHARS
    from config.ws_events import WsEventType

    manager = _hud_fake_mgr()
    manager.lanlan_name = "Test"
    manager.master_name = "Reader"
    _patch_main_server(monkeypatch, manager)

    built = []
    frame = WsEventType.frame

    def record(event, **fields):
        payload = frame(event, **fields)
        if event is WsEventType.AGENT_NOTIFICATION:
            built.append(payload)
        return payload

    monkeypatch.setattr(WsEventType, "frame", record)
    await main_server._handle_agent_event({
        "event_type": "agent_notification", "lanlan_name": "Test",
    })
    await main_server._handle_agent_event({
        "event_type": "agent_notification", "lanlan_name": "Test",
        "text": "  direct  ", "source": "plugin", "status": "failed", "task_id": 42,
        "ui_notice": {"fallback": "Hi {MASTER_NAME}"},
        "error_message": "x" * (USER_NOTIFICATION_ERROR_MAX_CHARS + 1),
    })
    await main_server._handle_agent_event(_hud_event(["hud"], text="  Hi {LANLAN_NAME}  "))

    sent = [call.args[0] for call in manager.websocket.send_json.await_args_list]
    assert sent == built == [
        {"type": "agent_notification", "text": "", "source": "brain", "status": "error"},
        {
            "type": "agent_notification", "text": "  direct  ", "source": "plugin", "status": "failed",
            "task_id": "42", "ui_notice": {"fallback": "Hi Reader"},
            "error_message": "x" * USER_NOTIFICATION_ERROR_MAX_CHARS,
        },
        {
            "type": "agent_notification", "text": "Hi Test", "source": "brain", "status": "completed",
            "task_id": "task-vis", "hud_notice": {"kind": "plugin", "id": "foo", "name": "foo"},
        },
    ]
    assert all(type(payload["type"]) is str for payload in sent)


@pytest.mark.unit
async def test_visibility_chat_blind_chat_fires_hud_does_not(monkeypatch):
    """visibility=["chat"] + blind → chat passthrough fires, HUD does NOT.

    This is the codex P2 regression: prior code fired HUD unconditionally,
    double-rendering chat-only events as both bubble and toast.
    """
    from app import main_server

    fake_mgr = _hud_fake_mgr()
    _patch_main_server(monkeypatch, fake_mgr)

    await main_server._handle_agent_event(_hud_event(["chat"]))

    fake_mgr.render_chat_blocks.assert_awaited_once()
    assert _hud_send_count(fake_mgr) == 0


@pytest.mark.unit
async def test_visibility_hud_blind_hud_fires_chat_does_not(monkeypatch):
    """visibility=["hud"] + blind → HUD toast fires, chat passthrough does NOT."""
    from app import main_server

    fake_mgr = _hud_fake_mgr()
    _patch_main_server(monkeypatch, fake_mgr)

    await main_server._handle_agent_event(_hud_event(["hud"]))

    fake_mgr.passthrough_to_chat_bubble.assert_not_called()
    assert _hud_send_count(fake_mgr) == 1


@pytest.mark.unit
async def test_visibility_chat_and_hud_blind_both_fire(monkeypatch):
    """visibility=["chat","hud"] + blind → BOTH chat passthrough and HUD fire."""
    from app import main_server

    fake_mgr = _hud_fake_mgr()
    _patch_main_server(monkeypatch, fake_mgr)

    await main_server._handle_agent_event(_hud_event(["chat", "hud"]))

    fake_mgr.render_chat_blocks.assert_awaited_once()
    assert _hud_send_count(fake_mgr) == 1


@pytest.mark.unit
async def test_visibility_empty_explicit_blind_suppresses_hud(monkeypatch):
    """visibility=[] (explicit v2 empty) + blind → neither chat nor HUD fires.

    Per the v2 schema (`plugin/sdk/shared/core/push_message_schema.py`)
    an explicit empty list means "no verbatim user-facing render".
    """
    from app import main_server

    fake_mgr = _hud_fake_mgr()
    _patch_main_server(monkeypatch, fake_mgr)

    await main_server._handle_agent_event(_hud_event([]))

    fake_mgr.passthrough_to_chat_bubble.assert_not_called()
    assert _hud_send_count(fake_mgr) == 0


@pytest.mark.unit
async def test_visibility_absent_field_legacy_fires_hud(monkeypatch):
    """visibility field ABSENT (legacy emitter, no v2 plumbing) → HUD fires.

    Why: pre-v2 emitters that never learned about the visibility axis must
    keep their original "fire HUD by default" behavior. We distinguish
    "field absent" from "field == []" so v2 callers can opt out via [].
    """
    from app import main_server

    fake_mgr = _hud_fake_mgr()
    _patch_main_server(monkeypatch, fake_mgr)

    legacy_event = {
        "event_type": "proactive_message",
        "lanlan_name": "Test",
        "text": "legacy notice",
        "channel": "plugin:foo",
        "task_id": "task-legacy",
        "delivery_mode": "silent",
        "ai_behavior": "blind",
        # NB: no "visibility" key at all
        "source_kind": "plugin",
        "source_name": "foo",
        "media_parts": [],
    }

    await main_server._handle_agent_event(legacy_event)

    fake_mgr.passthrough_to_chat_bubble.assert_not_called()
    assert _hud_send_count(fake_mgr) == 1


def _sent_hud_notices(fake_mgr) -> list:
    return [
        c.args[0].get("hud_notice")
        for c in fake_mgr.websocket.send_json.await_args_list
        if c.args and isinstance(c.args[0], dict) and c.args[0].get("type") == "agent_notification"
    ]


_FROM_FOO = {"kind": "plugin", "id": "foo", "name": "Foo Plugin"}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        # The HUD is the only place it can be seen.
        ({}, [_FROM_FOO]),
        ({"ai_behavior": "read", "delivery_mode": "passive"}, [_FROM_FOO]),
        ({"source_label": ""}, [{**_FROM_FOO, "name": "foo"}]),
        # In the chat as well, or about to be spoken about: the status line only.
        ({"visibility": ["chat", "hud"]}, [None]),
        ({"ai_behavior": "respond", "delivery_mode": "proactive"}, [None]),
        # Never asked for the HUD: an event from before the visibility axis.
        ({"visibility": None}, [None]),
        # A task result has its own row in the task HUD.
        ({"event_type": "task_result"}, [None]),
        # Written with the old delivery="silent" / reply=False: the status line only, as before.
        ({"legacy_silent": True}, [None]),
        ({"legacy_silent": "yes"}, [_FROM_FOO]),
        ({"visibility": ["chat"]}, []),
        # What NekoPower says of itself, by topic.
        (
            {"source_kind": "system", "source_name": "", "channel": "nekopower", "ai_behavior": None,
             "metadata": {"nekopower_kind": "receipt", "nekopower_reason": "low_disk"}},
            [{"kind": "system", "id": "low_disk", "name": ""}],
        ),
    ],
)
async def test_hud_notice_marks_only_what_is_seen_nowhere_else(monkeypatch, changes, expected):
    """The task HUD pops up for a text only when the user cannot get it any other way."""
    from app import main_server

    fake_mgr = _hud_fake_mgr()
    _patch_main_server(monkeypatch, fake_mgr)
    event = {**_hud_event(["hud"]), "source_label": "Foo Plugin", **changes}

    await main_server._handle_agent_event(event)

    assert _sent_hud_notices(fake_mgr) == expected


# ──────────────────────────────────────────────────────────────────────
# NO turn-end after a plugin chat render (was codex P2 — PR #1128)
# ──────────────────────────────────────────────────────────────────────
#
# History: ``passthrough_to_chat_bubble`` sends an ``assistant_response``
# frame, which on the frontend opens an assistant turn lifecycle via
# ``ensureAssistantTurnStarted``. Without a matching ``turn end`` /
# ``turn end agent_callback`` system event, the assistant bubble stayed
# "in-progress" and proactive rescheduling never fired — so back when the
# chat-blind branch went through that helper, it had to emit a turn-end via
# :py:meth:`LLMSessionManager.handle_proactive_complete`.
#
# Since #2835 the branch sends a ``chat_blocks`` frame instead, which opens
# no assistant turn — exactly like the HUD-only branch (agent_notification).
# There is therefore no lifecycle to close on either sink, and emitting a
# turn-end would close one that never started. The tests below lock in
# "no turn-end", which is the inverse of what they originally asserted.


@pytest.mark.unit
async def test_chat_blind_render_emits_no_turn_end(monkeypatch):
    """visibility=["chat"] + blind → render_chat_blocks fires and
    handle_proactive_complete is NOT called. The chat_blocks frame opens no
    assistant turn, so there is none to close; the codex P2 regression this
    used to guard (assistant_response bubble left "in-progress") can no longer
    happen on this path.
    """
    from app import main_server

    fake_mgr = MagicMock()
    fake_mgr.passthrough_to_chat_bubble = AsyncMock()
    fake_mgr.render_chat_blocks = AsyncMock(return_value=True)
    fake_mgr.handle_proactive_complete = AsyncMock()
    fake_mgr.enqueue_agent_callback = MagicMock()
    fake_mgr.trigger_agent_callbacks = AsyncMock()
    fake_mgr.websocket = None
    fake_mgr._pending_agent_callback_task = None

    monkeypatch.setattr("app.main_server.character_runtime._get_session_manager", lambda name: fake_mgr)
    monkeypatch.setattr("app.main_server.character_runtime._is_websocket_connected", lambda ws: False)

    event = {
        "event_type": "proactive_message",
        "lanlan_name": "Test",
        "text": "blind chat line",
        "channel": "plugin:foo",
        "task_id": "task-blind-chat",
        "delivery_mode": "silent",
        "ai_behavior": "blind",
        "visibility": ["chat"],
        "source_kind": "plugin",
        "source_name": "foo",
        "media_parts": [],
    }

    await main_server._handle_agent_event(event)

    fake_mgr.render_chat_blocks.assert_awaited_once()
    # No turn-end: a system message never opened an assistant turn. The old
    # passthrough did, which is why this used to expect exactly one.
    fake_mgr.handle_proactive_complete.assert_not_awaited()


@pytest.mark.unit
async def test_chat_and_hud_blind_emits_no_turn_end(monkeypatch):
    """visibility=["chat","hud"] + blind → BOTH the chat render AND the HUD
    fire (per the existing visibility contract), and neither emits a
    turn-end: a system chat bubble opens no assistant turn, and the HUD
    never did.
    """
    from app import main_server

    fake_mgr = _hud_fake_mgr()
    fake_mgr.handle_proactive_complete = AsyncMock()
    _patch_main_server(monkeypatch, fake_mgr)

    await main_server._handle_agent_event(_hud_event(["chat", "hud"]))

    fake_mgr.render_chat_blocks.assert_awaited_once()
    assert _hud_send_count(fake_mgr) == 1
    # HUD is unchanged; the chat half is a system bubble now, and a system
    # bubble opens no assistant turn to close.
    fake_mgr.handle_proactive_complete.assert_not_awaited()


@pytest.mark.unit
async def test_hud_only_blind_does_not_emit_turn_end(monkeypatch):
    """visibility=["hud"] + blind → HUD toast fires alone. agent_notification
    on the frontend is a toast that doesn't open an assistant turn lifecycle,
    so turn-end must NOT be emitted (no lifecycle to close).
    """
    from app import main_server

    fake_mgr = _hud_fake_mgr()
    fake_mgr.handle_proactive_complete = AsyncMock()
    _patch_main_server(monkeypatch, fake_mgr)

    await main_server._handle_agent_event(_hud_event(["hud"]))

    fake_mgr.passthrough_to_chat_bubble.assert_not_called()
    assert _hud_send_count(fake_mgr) == 1
    fake_mgr.handle_proactive_complete.assert_not_called()


def _blind_chat_event(task_id: str) -> dict:
    return {
        "event_type": "proactive_message",
        "lanlan_name": "Test",
        "text": "blind chat line",
        "channel": "plugin:foo",
        "task_id": task_id,
        "delivery_mode": "silent",
        "ai_behavior": "blind",
        "visibility": ["chat"],
        "source_kind": "plugin",
        "source_name": "foo",
        "media_parts": [],
    }


@pytest.mark.unit
async def test_chat_blind_passthrough_noop_skips_turn_end(monkeypatch):
    """Real failure semantics: ``passthrough_to_chat_bubble`` SWALLOWS
    send_json failures and is a no-op when the WS is missing/disconnected
    (see ``test_passthrough_send_failure_is_logged_not_raised`` and
    ``test_passthrough_handles_disconnected_websocket_gracefully`` above).
    In every such case the helper returns ``False`` — no
    ``assistant_response`` was actually sent — so the frontend never opened
    an assistant turn lifecycle, and we must NOT emit a stray turn-end.

    The previous version of this test mocked the helper to raise, which
    missed the most-likely-leaked path: helper returns success-shape
    (``None`` under the old contract, ``False`` under the new one) but
    never sent a frame, while ``main_server`` still emitted turn-end
    based purely on absence-of-exception.
    """
    from app import main_server

    fake_mgr = MagicMock()
    # Simulate a swallowed no-op (e.g. WS disconnected mid-flight): the
    # helper returns normally but reports False to indicate nothing was
    # sent.
    fake_mgr.passthrough_to_chat_bubble = AsyncMock(return_value=False)
    fake_mgr.render_chat_blocks = AsyncMock(return_value=True)
    fake_mgr.handle_proactive_complete = AsyncMock()
    fake_mgr.enqueue_agent_callback = MagicMock()
    fake_mgr.trigger_agent_callbacks = AsyncMock()
    fake_mgr.websocket = None
    fake_mgr._pending_agent_callback_task = None

    monkeypatch.setattr("app.main_server.character_runtime._get_session_manager", lambda name: fake_mgr)
    monkeypatch.setattr("app.main_server.character_runtime._is_websocket_connected", lambda ws: False)

    await main_server._handle_agent_event(_blind_chat_event("task-blind-noop"))

    fake_mgr.render_chat_blocks.assert_awaited_once()
    fake_mgr.handle_proactive_complete.assert_not_called()


@pytest.mark.unit
async def test_chat_blind_passthrough_unexpected_raise_skips_turn_end(monkeypatch):
    """Defensive belt-and-suspenders: the production helper is supposed
    to swallow all WS failures internally (returns False, never raises),
    but ``main_server`` still wraps the call in try/except. If a future
    refactor accidentally lets an exception escape, we must still NOT
    emit a stray turn-end.
    """
    from app import main_server

    fake_mgr = MagicMock()
    fake_mgr.passthrough_to_chat_bubble = AsyncMock()
    # The system renderer is what runs now, so it is what must raise.
    fake_mgr.render_chat_blocks = AsyncMock(side_effect=RuntimeError("ws boom"))
    fake_mgr.handle_proactive_complete = AsyncMock()
    fake_mgr.enqueue_agent_callback = MagicMock()
    fake_mgr.trigger_agent_callbacks = AsyncMock()
    fake_mgr.websocket = None
    fake_mgr._pending_agent_callback_task = None

    monkeypatch.setattr("app.main_server.character_runtime._get_session_manager", lambda name: fake_mgr)
    monkeypatch.setattr("app.main_server.character_runtime._is_websocket_connected", lambda ws: False)

    await main_server._handle_agent_event(_blind_chat_event("task-blind-raise"))

    fake_mgr.render_chat_blocks.assert_awaited_once()
    fake_mgr.handle_proactive_complete.assert_not_called()


@pytest.mark.unit
async def test_chat_blind_render_real_helper_swallowed_send_skips_turn_end(monkeypatch):
    """Lower-level integration: drive the REAL ``render_chat_blocks``
    against a websocket whose ``send_json`` raises. The helper must
    swallow the exception, return False, and ``main_server`` must NOT
    call ``handle_proactive_complete``.

    This locks the end-to-end contract that motivated the bool return:
    "send_json blew up, was swallowed; no turn was ever opened on the
    frontend; do not close a phantom turn."
    """
    from app import main_server

    real_mgr = _make_mgr(websocket=_FakeWebsocket(connected=True))
    # Make send_json raise so the real helper exercises the swallow path.
    real_mgr.websocket.send_json = AsyncMock(side_effect=RuntimeError("ws boom"))
    real_mgr.handle_proactive_complete = AsyncMock()
    real_mgr.enqueue_agent_callback = MagicMock()
    real_mgr.trigger_agent_callbacks = AsyncMock()
    real_mgr._pending_agent_callback_task = None

    monkeypatch.setattr("app.main_server.character_runtime._get_session_manager", lambda name: real_mgr)
    monkeypatch.setattr("app.main_server.character_runtime._is_websocket_connected", lambda ws: False)

    await main_server._handle_agent_event(_blind_chat_event("task-blind-swallowed"))

    assert real_mgr.websocket.send_json.await_count == 1
    real_mgr.handle_proactive_complete.assert_not_called()
