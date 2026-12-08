"""Static guards for multi-terminal control (main_routers/terminal_control.py).

These fail when other code changes in a way the read-only / handover logic
would silently miss, so whoever changes it decides how terminals handle it:
a new message type the page displays, a new WS action, a new way to send
typed text, a new page with the chat socket, a new shutdown signal, or a
renamed hook the pre-handover check relies on.
"""

from __future__ import annotations

import re
from pathlib import Path

from main_routers import terminal_control

ROOT = Path(__file__).resolve().parents[2]


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def _frontend_sources() -> dict[str, str]:
    sources: dict[str, str] = {}
    for path in sorted((ROOT / "static").rglob("*.js")):
        relative = path.relative_to(ROOT).as_posix()
        if "/libs/" in relative or ".min." in relative:
            continue
        sources[relative] = path.read_text(encoding="utf-8", errors="replace")
    return sources


# ---- G1: every message type the page handles is classified for copying ------

# Handled by the main page's socket handler but not copied to read-only pages.
NOT_COPIED = {
    # Already sent to every connection, read-only pages included.
    "chat_avatar_changed": "broadcast to all connections (utils/chat_avatar_connections.py)",
    "conversation_settings_changed": "broadcast to all connections (utils/chat_avatar_connections.py)",
    "emotion": "copied by its own path (emotion.py calls terminal_control.mirror_emotion)",
    "terminal_control": "the multi-terminal protocol itself, sent per terminal",
    "status": "status codes change local state (e.g. stop recording); never copied",
    # Only meaningful to the controller's own page.
    "activity_context_prompt": "asks about the controller machine's activity",
    "avatar_interaction_ack": "ack of the controller's own avatar interaction",
    "reviewed_input_activity": "controller's own input bookkeeping",
    "screen_share_error": "the controller's own screen share",
    "session_started": "session control of the controller's input panel",
    "session_preparing": "session control of the controller's input panel",
    "session_failed": "session control of the controller's input panel",
    "session_ended_by_server": "session control of the controller's input panel",
    "auto_close_mic": "the controller's microphone",
    "request_screenshot": "screenshots are taken on the controller only (privacy)",
    "capture_bridge_request": "screen capture on the controller only (privacy)",
    "capture_bridge_region_request": "screen capture on the controller only (privacy)",
    "capture_bridge_computer_use_request": "screen capture on the controller only (privacy)",
    # Drive this one device: sound, music, game windows, VMC.
    "audio_chunk": "read-only pages play no sound",
    "audio_done": "read-only pages play no sound",
    "cozy_audio": "read-only pages play no sound",
    "game_route_speech_cancel": "cancels the controller's buffered game speech audio",
    "music_play_url": "read-only pages play no music",
    "music_command": "the music tool sends it to the playing page and the controller itself",
    "music_allowlist_add": "read-only pages play no music",
    "jukebox_control": "read-only pages play no music",
    "game_window_state_change": "game windows open on the controller only",
    "vmc_state_changed": "VMC is driven by the controller's page",
}

_HANDLED_TYPE_RE = re.compile(r"(?<!typeof )response\.type === '([a-z0-9_]+)'")


def _handled_types() -> set[str]:
    return set(_HANDLED_TYPE_RE.findall(_read("static/app/app-websocket.js")))


def _is_copied(message_type: str) -> bool:
    return message_type in terminal_control.MIRRORED_TYPES or message_type.startswith(
        terminal_control.MIRRORED_TYPE_PREFIXES
    )


def test_every_message_type_the_page_handles_is_classified_for_copying() -> None:
    # Read-only pages should see what the controller sees. A new type handled
    # in static/app/app-websocket.js must either join MIRRORED_TYPES in
    # main_routers/terminal_control.py (its read-only handling only displays)
    # or be listed in NOT_COPIED with the reason. Only the main socket handler
    # is scanned; a type handled elsewhere is not caught here.
    handled = _handled_types()
    assert len(handled) > 40, "socket handler not found; update this scan"
    unclassified = sorted(t for t in handled if not _is_copied(t) and t not in NOT_COPIED)
    assert unclassified == [], f"classify these for read-only pages: {unclassified}"


def test_classification_lists_have_no_stale_entries() -> None:
    handled = _handled_types()
    assert sorted(t for t in terminal_control.MIRRORED_TYPES if t not in handled) == []
    assert sorted(t for t in NOT_COPIED if t not in handled) == []
    assert sorted(t for t in NOT_COPIED if _is_copied(t)) == []


# ---- G2: typed text has one way out ------------------------------------------

_STREAM_DATA_SEND_RE = re.compile(r"action:\s*['\"]stream_data['\"]")


def test_typed_text_is_sent_from_one_place() -> None:
    # Typed text is never echoed back, so the router copies it to read-only
    # pages where the controller's stream_data arrives (mirror_user_text). A new
    # way of sending text (another action, or a second sender) would not be
    # copied: route it through the existing sender or copy it too.
    sends = {
        path: len(_STREAM_DATA_SEND_RE.findall(text))
        for path, text in _frontend_sources().items()
        if _STREAM_DATA_SEND_RE.search(text)
    }
    assert sends == {"static/app/app-buttons.js": 3, "static/app/app-screen.js": 1}

    buttons = _read("static/app/app-buttons.js")
    text_sends = re.findall(r"action:\s*'stream_data',\s*data:\s*text,\s*input_type:\s*'text'", buttons)
    assert len(text_sends) == 1
    assert "input_type: 'text'" not in _read("static/app/app-screen.js")


# ---- G3: every WS action has a read-only decision ------------------------------

# Read-only terminals may send these (besides the terminal_control requests).
READONLY_ALLOWED = {"ping", "telemetry", "reply_tail_capabilities"}

# Dropped from read-only terminals without a reply.
READONLY_DROPPED = {
    "start_session": "starts the shared session",
    "stream_data": "input to the shared session",
    "end_session": "ends the shared session",
    "pause_session": "controls the shared session",
    "avatar_interaction": "input to the shared session",
    "voice_input_control": "microphone control of the shared session",
    "voice_identity_control": "microphone control of the shared session",
    "voice_play_start": "playback state is reported by the controller only",
    "voice_play_end": "playback state is reported by the controller only",
    "screenshot_response": "screenshots come from the controller only",
    "screen_share_stopped": "screen share belongs to the controller",
    "capture_bridge_response": "screen capture comes from the controller only",
    "capture_bridge_region_response": "screen capture comes from the controller only",
    "capture_bridge_computer_use_response": "screen capture comes from the controller only",
    "reviewed_input_activity": "controller's own input bookkeeping",
    "proactive_vision_invalidate": "proactive vision follows the controller",
    # Connect-time handshakes: re-sent by the page when it takes control.
    "capture_bridge_status": "re-sent on promotion",
    "proactive_vision_consent": "re-sent on promotion",
    "language_update": "re-sent on promotion",
    "visit_bind": "re-sent on promotion; read-only pages do not bind visits",
    "greeting_check": "greeting follows the controller",
    "cat_greeting_check": "greeting follows the controller",
    "goodbye_state": "goodbye is set by the controller",
    "visit_debrief_chip_ack": "visit actions follow the controller",
    "visit_speech_progress": "visit actions follow the controller",
}

_ROUTER = "main_routers/websocket_router.py"
_ACTION_EQ_RE = re.compile(r"(?<![A-Za-z_])action == \"([a-z_]+)\"")
_ACTION_IN_RE = re.compile(r"(?<![A-Za-z_])action in [({]([^)}]*)[)}]")


def _router_actions() -> set[str]:
    source = _read(_ROUTER)
    actions = set(_ACTION_EQ_RE.findall(source))
    for group in _ACTION_IN_RE.findall(source):
        actions.update(re.findall(r"\"([a-z_]+)\"", group))
    return actions


def test_every_ws_action_has_a_readonly_decision() -> None:
    # Read-only terminals are default-deny, so a new action is already safe;
    # this makes its author decide whether a read-only page needs to send it.
    actions = _router_actions()
    assert len(actions) > 20, "router actions not found; update this scan"
    undecided = sorted(a for a in actions if a not in READONLY_ALLOWED
                       and a not in READONLY_DROPPED and a != "music_playback_state")
    assert undecided == [], f"decide these for read-only terminals: {undecided}"
    assert sorted(a for a in READONLY_DROPPED if a not in actions) == []


def test_readonly_branch_allows_only_the_listed_actions() -> None:
    source = _read(_ROUTER)
    allowed = set(re.findall(r"readonly_action == \"([a-z_]+)\"", source))
    assert allowed == READONLY_ALLOWED
    assert "readonly_action == _terminals.CONTROL_TYPE" in source
    # The demoted page's music player state takes the narrow path.
    assert "elif _is_music_playback_state_message(message):" in source


# ---- G4: every page with the chat socket loads the lock ------------------------


def test_pages_with_the_chat_socket_load_the_lock_first() -> None:
    pages = [
        path for path in sorted((ROOT / "templates").rglob("*.html"))
        if "/static/app/app-websocket.js" in path.read_text(encoding="utf-8", errors="replace")
    ]
    assert {path.name for path in pages} >= {"index.html", "chat.html"}
    for path in pages:
        html = path.read_text(encoding="utf-8", errors="replace")
        socket_at = html.index("/static/app/app-websocket.js")
        for module in ("/static/app/app-readonly-lock.js", "/static/app/app-terminal-control.js"):
            assert module in html, f"{path.name} opens the chat socket without {module}"
            assert html.index(module) < socket_at, f"{path.name} must load {module} before app-websocket.js"


# ---- G5: the shutdown signal still goes through sendBeacon ---------------------

_SHUTDOWN_PATH = "/api/beacon/shutdown"
_SHUTDOWN_SENDERS = {
    "static/js/api_key_settings.js",
    "static/js/character_card_manager/sync-and-legacy-memory.js",
}


def test_child_window_shutdown_signal_uses_send_beacon() -> None:
    # Closing these pages sends the shutdown beacon; with --open-browser the
    # server quits. When control is handed over the controller closes them and
    # swallows that one beacon (closeWindowQuietly in app-terminal-control.js).
    # Another page sending it, or sending it another way, would get through.
    users = {
        path for path, text in _frontend_sources().items()
        if _SHUTDOWN_PATH in text and path != "static/app/app-terminal-control.js"
    }
    assert users == _SHUTDOWN_SENDERS
    beacon = f"navigator.sendBeacon('{_SHUTDOWN_PATH}'"
    character = _read("static/js/character_card_manager/sync-and-legacy-memory.js")
    assert character.count(beacon) == character.count(_SHUTDOWN_PATH) > 0
    # The API key page falls back to fetch only when sendBeacon reports failure;
    # the swallowing filter reports success.
    api_key = _read("static/js/api_key_settings.js")
    assert api_key.count(beacon) == 1
    assert api_key.count(_SHUTDOWN_PATH) == 2
    assert re.search(r"if \(!success\) \{[^}]*fetch\('/api/beacon/shutdown'", api_key)
    control = _read("static/app/app-terminal-control.js")
    assert re.search(r"=== SHUTDOWN_BEACON_PATH\) return true;", control)


# ---- G6: hooks of the pre-handover check still exist ---------------------------

# (name used by app-terminal-control.js, file that must still define it, pattern)
_HANDOVER_HOOKS = [
    ("_openedWindows", "static/common_dialogs.js", r"window\._openedWindows = "),
    ("showConfirm", "static/common_dialogs.js", r"window\.showConfirm = function"),
    ("hasUnsavedChanges", "static/js/model_manager/page-bridge.js", r"window\.hasUnsavedChanges = true"),
    ("isModelManagerSettingsWaiting", "static/js/model_manager/page-bridge.js",
     r"(?m)^function isModelManagerSettingsWaiting\("),
    ("save-position-btn", "templates/model_manager.html", r"id=\"save-position-btn\""),
    ("_memoryHasUnsavedChanges", "static/js/memory_browser.js",
     r"Object\.defineProperty\(window, '_memoryHasUnsavedChanges'"),
    ("_memoryImportInProgress", "static/js/memory_browser.js", r"window\._memoryImportInProgress = true"),
    ("closeMemoryBrowser", "static/js/memory_browser.js", r"window\.closeMemoryBrowser = closeMemoryBrowser"),
    ("memory-unsaved-switch-dialog", "templates/memory_browser.html", r"id=\"memory-unsaved-switch-dialog\""),
]


def test_pre_handover_check_hooks_still_exist() -> None:
    # Unsaved model settings or memory edits are asked about before control is
    # handed over. If one of these is renamed or removed, the check reads it as
    # "nothing unsaved" and closes the window, losing the edits.
    control = _read("static/app/app-terminal-control.js")
    for name, path, pattern in _HANDOVER_HOOKS:
        assert name in control, f"app-terminal-control.js no longer uses {name}; update this list"
        assert re.search(pattern, _read(path)), f"{path} no longer defines {name}"
    model_manager = _read("templates/model_manager.html")
    assert "/static/common_dialogs.js" in model_manager
    assert "/static/js/model_manager/page-bridge.js" in model_manager
    assert "/static/js/memory_browser.js" in _read("templates/memory_browser.html")


# ---- Promotion re-runs connect-time state the controller alone is told about -


def _promotion_handshake(source: str) -> str:
    start = source.index("window.nekoResendConnectHandshake = function")
    return source[start:source.index("\n    };\n", start)]


def test_promotion_reconciles_the_game_route_like_onopen() -> None:
    # game_window_state_change goes to the controller only and is not copied, so
    # a page that was read-only while a game started or ended has a stale game
    # route. It is re-read from /api/game/route/active on connect and again when
    # the page gains control.
    source = _read("static/app/app-websocket.js")
    assert re.search(r"(?m)^    function syncGameWindowStateOnWsConnect\(\) \{", source)
    onopen = source[source.index("S.socket.onopen = "):source.index("S.socket.onmessage = ")]
    assert "syncGameWindowStateOnWsConnect();" in onopen
    assert "syncGameWindowStateOnWsConnect();" in _promotion_handshake(source)
    assert "game_window_state_change" in NOT_COPIED


# ---- The desktop chat window counts the card as a clickable island -----------


def test_desktop_chat_window_counts_the_terminal_card_as_an_island() -> None:
    # Outside the islands it reports, the desktop chat window lets clicks pass
    # through to the desktop. The card lives outside the React root, so the
    # island collector has to list it, as it lists the theater dialog.
    collector = _read("static/app/app-react-chat-window/geometry-and-messages.js")
    surface = collector[collector.index("function collectCompactSurfaceGeometryItems"):]
    assert "!element.classList.contains('neko-terminal-queue-card')" in surface
    control = _read("static/app/app-terminal-control.js")
    assert "var CARD_ID = 'neko-terminal-queue-card';" in control
    assert "card.setAttribute('data-compact-geometry-owner', 'surface');" in control
    assert "neko:compact-interaction-geometry-refresh" in control


def test_card_reads_the_chat_bar_through_the_host_public_api() -> None:
    # The card sits on the desktop compact chat bar. The chat host deletes its
    # internal parts object once loaded, so the bar has to come from the public
    # window.reactChatWindowHost, which must keep exporting these readers.
    host = _read("static/app/app-react-chat-window/resize-drag-and-api.js")
    exported = host[host.index("Object.assign(window.reactChatWindowHost, {"):]
    for name in ("getChatSurfaceMode", "isDesktopHomeCompactSurfaceRoute", "getCompactSurfaceBaseRect"):
        assert re.search(rf"\n        {name}: ", exported), f"reactChatWindowHost no longer exports {name}"
    control = _read("static/app/app-terminal-control.js")
    assert "__appReactChatWindowParts" not in control
    assert "var host = window.reactChatWindowHost;" in control


# ---- The floating mic button asks for control in one click -----------------


def test_floating_mic_button_id_still_matches_the_input_selector() -> None:
    # On a read-only page the floating mic button (on the model, also in the
    # desktop pet window) asks for control in one click; other locked clicks
    # there take two. Both modules find it by its id suffix, which comes from
    # the avatar button factory: a renamed id would silently make it a
    # two-click button in the pet window.
    buttons = _read("static/avatar/avatar-ui-buttons/methods-buttons.js")
    assert "btn.id = `${prefix}-btn-${config.id}`;" in buttons
    assert re.search(r"\n\s+id: 'mic',", buttons)
    selector = '[id$="-btn-mic"]'
    assert selector in _read("static/app/app-readonly-lock.js")
    assert selector in _read("static/app/app-terminal-control.js")
