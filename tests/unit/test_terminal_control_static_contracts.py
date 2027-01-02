"""Static guards for multi-terminal control (main_routers/terminal_control.py).

These fail when other code changes in a way the read-only / handover logic
would silently miss, so whoever changes it decides how terminals handle it:
a new WS action, a new way to send typed text, a new page with the chat
socket, a new shutdown signal, or a renamed hook the pre-handover check
relies on. New display messages need nothing: copying is default allow; a new
message whose handler acts on the page or a device is flagged, as is a new
page or window that opens its own chat socket.
"""

from __future__ import annotations

import re
from pathlib import Path

from main_routers import terminal_control
from scripts.check_ws_events import SOURCES
from scripts.ws_event_scan import may_send, scan_source

from tests.support.shell_template import expand_init_domains
from tests.support.websocket_source_harness import read_websocket_source, websocket_handlers
from tests.static_app_parts import production_frontend_script_paths

ROOT = Path(__file__).resolve().parents[2]


def _read(relative: str) -> str:
    from tests.static_app_parts import read_path_or_parts

    return read_path_or_parts(ROOT / relative)


def _frontend_sources() -> dict[str, str]:
    from tests.static_app_parts import load_domain_sources_manifest

    # Keep the manifest names for existing allowlists, scanning every new
    # source as well, without counting generated bundle copies a second time.
    mapped = {value: key for key, value in load_domain_sources_manifest()["files"].items()}
    sources: dict[str, str] = {}
    for path in production_frontend_script_paths():
        relative = path.relative_to(ROOT).as_posix()
        if relative.startswith("static/dist/") or "/libs/" in relative or ".min." in relative:
            continue
        sources[mapped.get(relative, relative)] = path.read_text(encoding="utf-8", errors="replace")
    return sources


# ---- G1: what is not copied to read-only pages still exists ---------------

# Copying is default allow (main_routers/terminal_control.py): a type added
# later reaches read-only pages unlisted. Only the exclusions are listed; an
# exact one that nothing sends or handles any more is stale.

def _handled_types() -> set[str]:
    return set(websocket_handlers())


def test_excluded_types_are_still_sent_or_handled() -> None:
    handled = _handled_types()
    assert len(handled) > 40, "socket handler not found; update this scan"
    # Reuse the wire checker for both typed and literal frames. An enum
    # reference alone or a send on a different protocol is not a producer.
    stale = set(terminal_control.UNMIRRORED_TYPES) - handled
    for folder in SOURCES:
        for path in (ROOT / folder).rglob("*.py"):
            if not stale:
                return
            relative = path.relative_to(ROOT)
            if "tests" in relative.parts or not may_send(source := path.read_bytes()):
                continue
            stale.difference_update(
                event.name for event in scan_source(relative, source, root=ROOT)
                if event.protocol == "WsEventType" and not event.reference_only
            )
    assert not stale, f"no longer sent or handled, drop from UNMIRRORED_TYPES: {sorted(stale)}"


def test_device_and_session_frames_are_not_copied_and_display_frames_are() -> None:
    # Spot checks of the rule on types the page handles today: an exclusion
    # prefix must not swallow display frames.
    handled = _handled_types()
    for t in ("audio_chunk", "session_started", "status", "music_play_url", "game_window_state_change",
              "capture_bridge_request", "request_screenshot", "auto_close_mic", "terminal_control"):
        assert t in handled, t
        assert not terminal_control._is_mirrored_type(t), t
    for t in ("assistant_response", "chat_blocks", "user_transcript", "plugin_view", "agent_task_update",
              "catgirl_switched", "reload_page", "mini_game_invite_options"):
        assert t in handled, t
        assert terminal_control._is_mirrored_type(t), t
    assert terminal_control._is_mirrored_type("visit_line")


# A copied frame runs its handler on read-only pages too. One that drives the
# device or the page (plays, opens, captures, reloads...) must be excluded, or
# listed below when read-only pages are meant to act on it. Found by its name
# or by device calls in its handler; display frames pass without a list.
# Only device words: generic verbs (start, open, run...) also name display
# frames, and opening or playing is caught by the handler's calls.
_DEVICE_NAME_RE = re.compile(
    r"(?:^|_)(?:play|playing|mic|voice|record|recording|capture|screenshot|camera|screen"
    r"|speech|tts|sound|video|launch|reload|navigate)(?:_|$)"
)
_DEVICE_CALL_RE = re.compile(
    r"getUserMedia|getDisplayMedia|window\.open\(|new Audio\(|\.play\(\)|AudioContext"
    r"|location\.(?:href|assign|replace|reload)"
)

# Copied on purpose although their handler acts on the page.
COPIED_ACTING_FRAMES = {
    "reload_page": "settings changed for every page: read-only pages reload too",
}


def test_copied_frames_that_act_on_the_page_are_reviewed() -> None:
    blocks = websocket_handlers()
    assert len(blocks) > 40, "socket handler not found; update this scan"
    acting = sorted(
        t for t, body in blocks.items()
        if terminal_control._is_mirrored_type(t) and (_DEVICE_NAME_RE.search(t) or _DEVICE_CALL_RE.search(body))
    )
    assert acting == sorted(COPIED_ACTING_FRAMES), (
        "these frames are copied to read-only pages, where their handler runs too. "
        "Device or session frames: add them to UNMIRRORED_TYPES (or a prefix) in "
        "main_routers/terminal_control.py; frames read-only pages should act on: "
        f"list them in COPIED_ACTING_FRAMES with the reason. Found: {acting}"
    )


# ---- G2: typed text has one way out ------------------------------------------

# A TypeScript interface member ends in a semicolon, which is not legal
# after the property value in an executable object literal.
_STREAM_DATA_SEND_RE = re.compile(r"action:\s*['\"]stream_data['\"](?!\s*;)")


def test_stream_data_scan_distinguishes_type_members_from_runtime_objects() -> None:
    assert not _STREAM_DATA_SEND_RE.search("interface Frame { action: 'stream_data'; data: string }")
    assert _STREAM_DATA_SEND_RE.search("send({ action: 'stream_data', data: frame })")
    assert _STREAM_DATA_SEND_RE.search('send({ data: frame, action: "stream_data" })')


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
    assert sends == {
        "static/app/app-buttons.js": 3,
        "static/app/app-screen.js": 1,
    }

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
    "screen_inspection_response": "screen reads come from the controller only",
    "screen_share_stopped": "screen share belongs to the controller",
    "capture_bridge_response": "screen capture comes from the controller only",
    "capture_bridge_region_response": "screen capture comes from the controller only",
    "capture_bridge_computer_use_response": "screen capture comes from the controller only",
    "browser_pairing": "pairing belongs only to the local controlling window",
    "life_surface": "studio actions and display receipts belong to the controlling window",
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
_ACTION_EQ_RE = re.compile(r"(?<![A-Za-z0-9_])action == \"([a-z0-9_]+)\"")
_ACTION_IN_RE = re.compile(r"(?<![A-Za-z0-9_])action in [({]([^)}]*)[)}]")


def _router_actions() -> set[str]:
    source = _read(_ROUTER)
    actions = set(_ACTION_EQ_RE.findall(source))
    for group in _ACTION_IN_RE.findall(source):
        actions.update(re.findall(r"\"([a-z0-9_]+)\"", group))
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
    allowed = set(re.findall(r"readonly_action == \"([a-z0-9_]+)\"", source))
    assert allowed == READONLY_ALLOWED
    assert "readonly_action == _terminals.CONTROL_TYPE" in source
    # The demoted page's music player state takes the narrow path.
    assert "elif _is_music_playback_state_message(message):" in source


# ---- G4: every page with the chat socket loads the lock ------------------------


_SCRIPT_SRC_RE = re.compile(r"""<script\b[^>]*\bsrc\s*=\s*["']([^"'?#]+)""", re.IGNORECASE)
_SOCKET_SCRIPT = "/static/dist/app-shell/init.js#websocket"
_INIT_DOMAIN_RE = re.compile(r"""\bdata-init-domain\s*=\s*["']([^"']+)""", re.I)


def _scripts_in(html: str) -> list[str]:
    """The scripts a page really loads, in order (commented-out tags left out)."""
    scripts = []
    for tag in re.findall(r"<script\b[^>]*>", expand_init_domains(html), re.I):
        match = _SCRIPT_SRC_RE.search(tag)
        if match:
            src = match.group(1)
            domains = _INIT_DOMAIN_RE.search(tag)
            if src == "/static/dist/app-shell/init.js" and domains:
                scripts.extend(f"{src}#{domain.strip()}" for domain in domains.group(1).split(","))
            else:
                scripts.append(src)
    return scripts


def _page_scripts(path: Path) -> list[str]:
    return _scripts_in(path.read_text(encoding="utf-8", errors="replace"))


def _socket_pages() -> list[Path]:
    return [path for path in sorted((ROOT / "templates").rglob("*.html")) if _SOCKET_SCRIPT in _page_scripts(path)]


def test_page_scripts_skip_commented_out_tags() -> None:
    assert {_SOCKET_SCRIPT, "/static/dist/app-shell/init.js#app-readonly-lock"} <= set(_page_scripts(ROOT / "templates" / "index.html"))
    html = '<!-- <script src="/static/dist/app-shell/init.js?v=1" data-init-domain="app-readonly-lock"></script> -->\n<script src="/static/a.js?v=2"></script>'
    assert _scripts_in(html) == ["/static/a.js"]


def test_pages_with_the_chat_socket_load_the_lock_first() -> None:
    pages = _socket_pages()
    assert {path.name for path in pages} >= {"index.html", "chat.html"}
    for path in pages:
        scripts = _page_scripts(path)
        socket_at = scripts.index(_SOCKET_SCRIPT)
        for module in ("/static/dist/app-shell/init.js#app-readonly-lock", "/static/dist/app-shell/init.js#app-terminal-control"):
            assert module in scripts, f"{path.name} opens the chat socket without {module}"
            assert scripts.index(module) < socket_at, f"{path.name} must load {module} before the websocket domain"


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


def test_demoted_socket_leaves_window_capture_before_any_wait() -> None:
    # A window capture asked while the demotion callback awaits would still
    # pick this socket, which can no longer answer it.
    source = _read(_ROUTER)
    start = source.index("async def _on_terminal_demoted")
    body = source[start:source.index("async def _on_terminal_promoted", start)]
    code = [line for line in body.splitlines()[1:] if not line.strip().startswith("#")]
    unmark = next((i for i, line in enumerate(code) if "unmark_capture_client(" in line), None)
    first_wait = next((i for i, line in enumerate(code) if "await " in line), len(code))
    assert unmark is not None, "demotion no longer unregisters the capture client"
    assert unmark < first_wait, "unregister the capture client before the first await in _on_terminal_demoted"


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
    source = read_websocket_source()
    assert re.search(r"(?m)^    function syncGameWindowStateOnWsConnect\(\) \{", source)
    onopen = source[source.index("S.socket.onopen = "):source.index("S.socket.onmessage = ")]
    assert "syncGameWindowStateOnWsConnect();" in onopen
    assert "syncGameWindowStateOnWsConnect();" in _promotion_handshake(source)
    assert not terminal_control._is_mirrored_type("game_window_state_change")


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


def test_goodbye_return_and_survey_skip_buttons_still_match() -> None:
    # While a handover is pending, goodbye return-session starts are blocked
    # programmatically via SessionControlStore (`canExecuteSessionAction`),
    # because the legacy hidden #sidebar / #returnSessionButton DOM has been
    # removed. On a read-only page the survey lets only its skip button
    # through. A renamed button would fall out of these selectors without any
    # error.
    control = _read("static/app/app-terminal-control.js")
    assert "returnSessionButton" not in control
    assert "#micButton" not in control
    assert "actionName === 'returnSession'" in control
    assert 'id="returnSessionButton"' not in _read("templates/index.html")
    assert 'id="returnSessionButton"' not in _read("templates/chat.html")
    assert '#survey-modal-overlay button[type="button"]' in _read("static/app/app-readonly-lock.js")
    from tests.static_app_parts import read_path_or_parts

    survey = read_path_or_parts(ROOT / "static/app/app-ui/bootstrap-goodbye-and-toasts.js")
    assert "skipBtn.type = 'button';" in survey
    assert "submitBtn.type = 'submit';" in survey, "only the skip button may be type=button"


# ---- The desktop app is one terminal ------------------------------------------

# Each chat socket (/ws/<character>) is a terminal. In the desktop app the chat
# window borrows the pet window's socket (the app does it for /chat pages), so
# the app counts as one terminal. A page or window that opens a chat socket of
# its own is a terminal of its own: in the desktop app one of its windows would
# be locked read-only by the other. Let it borrow the existing socket, as the
# chat window does, before listing it here.

_CHAT_SOCKET_URL_RE = re.compile(r"/ws/(?:['\"`]|\$\{)")
_CHAT_SOCKET_OPENERS = {
    "frontend/app-shell/src/websocket/connection-lifecycle.ts": "the main page's socket",
}
_CHAT_SOCKET_PAGES = {"index.html", "chat.html"}
_CHAT_WINDOW_PATH_JS = r"/^\/chat(?:_full)?(?:\/|$)/"
_CHAT_WINDOW_PATH_RE = re.compile(r"^/chat(?:_full)?(?:/|$)")
_ROUTE_RE = re.compile(r"@router\.get\(\s*['\"]([^'\"]+)['\"]")


def _socket_url_sources() -> dict[str, str]:
    sources = _frontend_sources()
    for path in sorted((ROOT / "templates").rglob("*.html")):
        sources[path.relative_to(ROOT).as_posix()] = path.read_text(encoding="utf-8", errors="replace")
    react_src = ROOT / "frontend" / "react-neko-chat" / "src"
    for path in sorted(react_src.rglob("*")):
        if path.suffix in {".ts", ".tsx", ".js", ".jsx"}:
            sources[path.relative_to(ROOT).as_posix()] = path.read_text(encoding="utf-8", errors="replace")
    return sources


def test_only_the_known_code_opens_a_chat_socket() -> None:
    openers = sorted(path for path, text in _socket_url_sources().items() if _CHAT_SOCKET_URL_RE.search(text))
    assert openers == sorted(_CHAT_SOCKET_OPENERS), (
        "a chat socket (/ws/<character>) makes a terminal; see the note above "
        f"_CHAT_SOCKET_OPENERS. Found: {openers}"
    )


def test_only_the_known_pages_load_the_chat_socket() -> None:
    pages = sorted(path.name for path in _socket_pages())
    assert pages == sorted(_CHAT_SOCKET_PAGES), (
        "a new page with the chat socket is a terminal of its own (in the desktop app, "
        f"a window locked read-only by the pet window); see the note above. Found: {pages}"
    )


def test_every_chat_page_route_is_seen_as_the_desktop_chat_window() -> None:
    # On the desktop, chat.html borrows the pet window's socket and the
    # control module tells it apart by its path. A chat route on another path
    # would be taken for a second pet window.
    assert _CHAT_WINDOW_PATH_JS in _read("static/app/app-terminal-control.js")
    pages_router = _read("main_routers/pages_router.py")
    starts = [(m.start(), m.group(1)) for m in _ROUTE_RE.finditer(pages_router)]
    chat_routes = []
    for index, (start, path) in enumerate(starts):
        end = starts[index + 1][0] if index + 1 < len(starts) else len(pages_router)
        if "templates/chat.html" in pages_router[start:end]:
            chat_routes.append(path)
    assert {"/chat", "/chat_full"} <= set(chat_routes), "chat routes not found; update this scan"
    assert [p for p in chat_routes if not _CHAT_WINDOW_PATH_RE.match(p)] == []
    elsewhere = sorted(
        path.relative_to(ROOT).as_posix() for path in (ROOT / "main_routers").rglob("*.py")
        if path.name != "pages_router.py" and "templates/chat.html" in path.read_text(encoding="utf-8", errors="replace")
    )
    assert elsewhere == [], f"chat.html is rendered outside pages_router.py: {elsewhere}"
