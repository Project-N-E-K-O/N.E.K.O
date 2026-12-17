"""Static anti-regression guards for Track 1B-A3b AssistantTurnPipeline closure."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
STATIC_APP_DIR = REPO_ROOT / "static" / "app"
ADAPTER_PATH = STATIC_APP_DIR / "app-chat-adapter.js"
TEMPLATES_DIR = REPO_ROOT / "templates"

STREAMING_GLOBALS: tuple[str, ...] = (
    "_realisticGeminiQueue",
    "_realisticGeminiVersion",
    "_realisticProcessingOwner",
    "_isProcessingRealisticQueue",
    "_realisticGeminiBuffer",
    "_geminiTurnFullText",
    "_geminiTurnEndSealed",
    "currentGeminiMessage",
    "currentTurnGeminiBubbles",
    "currentTurnGeminiAttachments",
    "_pendingMusicCommand",
    "_turnIsStructured",
    "_structuredGeminiStreaming",
    "_geminiTurnSpokenText",
    "_geminiTurnSpokenSplit",
    "_nekoAssistantTurnId",
)

MIGRATED_PERIPHERAL_FILES: tuple[str, ...] = (
    "app.js",
    "app-websocket.js",
    "app-character.js",
    "app-audio-capture.js",
    "app-audio-playback.js",
    "app-proactive.js",
    "app-buttons.js",
)

_GLOBALS_ALT = "|".join(re.escape(name) for name in STREAMING_GLOBALS)
_WINDOW_REF_RE = re.compile(rf"\b(?:window|globalThis|self)\s*\.\s*(?:{_GLOBALS_ALT})\b")
_WINDOW_WRITE_RE = re.compile(
    rf"(?:"
    rf"(?:\+\+|--)\s*(?:window|globalThis|self)\s*\.\s*(?:{_GLOBALS_ALT})\b"
    rf"|"
    rf"\b(?:window|globalThis|self)\s*\.\s*(?:{_GLOBALS_ALT})\b\s*"
    rf"(?:"
    rf"(?:\+\+|--)"
    rf"|(?:[+\-*/%&|^]|&&|\|\||\?\?)?=(?!=)"
    rf"|\.(?:push|pop|shift|unshift|splice)\s*\("
    rf"|\.length\s*="
    rf")"
    rf")"
)
_SET_INTERVAL_POLL_TARGETS: tuple[str, ...] = (
    "_realisticGeminiQueue",
    "isAssistantTextResponseInFlight",
)


def _strip_js_comments_preserving_strings(source: str) -> str:
    """Remove // and /* */ comments while keeping string/template/regex literals intact."""
    out: list[str] = []
    i = 0
    n = len(source)
    in_single = False
    in_double = False
    in_template = False
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if in_single:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if in_template:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "`":
                in_template = False
            i += 1
            continue
        if ch == "'":
            in_single = True
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            out.append(ch)
            i += 1
            continue
        if ch == "`":
            in_template = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                if source[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _extract_set_interval_calls(code: str) -> list[str]:
    """Return full balanced-parenthesis argument bodies of every setInterval(...) call."""
    bodies: list[str] = []
    for match in re.finditer(r"\bsetInterval\s*\(", code):
        start = match.end()
        depth = 1
        idx = start
        n = len(code)
        while idx < n and depth > 0:
            ch = code[idx]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            idx += 1
        bodies.append(code[start : max(start, idx - 1)])
    return bodies


def test_app_chat_js_is_split_and_physically_removed() -> None:
    """Verify static/app/app-chat.js is deleted and replaced by app-music-dispatch.js."""
    assert not (STATIC_APP_DIR / "app-chat.js").exists(), "static/app/app-chat.js must be deleted"
    music_dispatch = STATIC_APP_DIR / "app-music-dispatch.js"
    assert music_dispatch.exists(), "static/app/app-music-dispatch.js must exist"
    music_source = music_dispatch.read_text(encoding="utf-8")
    assert "window.dispatchMusicPlayDetailed" in music_source
    assert "window.cancelQueuedMusicDispatch" in music_source
    assert "window.appMusicDispatch" in music_source

    for tpl_name in ("index.html", "chat.html"):
        tpl_source = (TEMPLATES_DIR / tpl_name).read_text(encoding="utf-8")
        assert "/static/app/app-chat.js" not in tpl_source, f"{tpl_name} must not load app-chat.js"
        assert "/static/app/app-music-dispatch.js" in tpl_source, (
            f"{tpl_name} must load app-music-dispatch.js"
        )


def test_no_bare_streaming_global_writes_outside_adapter() -> None:
    """Disallow bare writes to the 16 streaming globals across static/app/ except app-chat-adapter.js."""
    violations: list[str] = []
    for js_file in sorted(STATIC_APP_DIR.rglob("*.js")):
        if js_file.resolve() == ADAPTER_PATH.resolve():
            continue
        code = _strip_js_comments_preserving_strings(js_file.read_text(encoding="utf-8"))
        for lineno, line in enumerate(code.splitlines(), start=1):
            for match in _WINDOW_WRITE_RE.finditer(line):
                rel = js_file.relative_to(REPO_ROOT).as_posix()
                violations.append(f"{rel}:{lineno}: {match.group(0).strip()}")
    assert not violations, (
        "Found bare writes to the 16 streaming globals outside app-chat-adapter.js:\n"
        + "\n".join(violations)
    )


def test_migrated_peripheral_files_have_zero_bare_streaming_global_references() -> None:
    """Ensure all migrated peripheral modules use AssistantTurnPipeline instead of bare globals."""
    violations: list[str] = []
    for filename in MIGRATED_PERIPHERAL_FILES:
        js_file = STATIC_APP_DIR / filename
        assert js_file.exists(), f"Expected peripheral file missing: {filename}"
        code = _strip_js_comments_preserving_strings(js_file.read_text(encoding="utf-8"))
        for lineno, line in enumerate(code.splitlines(), start=1):
            for match in _WINDOW_REF_RE.finditer(line):
                violations.append(f"static/app/{filename}:{lineno}: {match.group(0)}")
    assert not violations, (
        "Migrated peripheral modules must not reference the 16 streaming globals directly:\n"
        + "\n".join(violations)
    )


def test_no_set_interval_polling_streaming_queue_or_inflight_flag() -> None:
    """Ensure static/app/ has zero setInterval loops polling queue or text-response inflight state."""
    violations: list[str] = []
    for js_file in sorted(STATIC_APP_DIR.rglob("*.js")):
        code = _strip_js_comments_preserving_strings(js_file.read_text(encoding="utf-8"))
        rel = js_file.relative_to(REPO_ROOT).as_posix()
        for body in _extract_set_interval_calls(code):
            for target in _SET_INTERVAL_POLL_TARGETS:
                if target in body:
                    violations.append(f"{rel}: setInterval polls {target}")
    assert not violations, (
        "Found forbidden setInterval polling in static/app/:\n" + "\n".join(violations)
    )

    buttons_code = _strip_js_comments_preserving_strings(
        (STATIC_APP_DIR / "app-buttons.js").read_text(encoding="utf-8")
    )
    fn_start = buttons_code.index("function waitForAssistantTurnEnd(")
    brace_open = buttons_code.index("{", fn_start)
    depth = 1
    idx = brace_open + 1
    while idx < len(buttons_code) and depth > 0:
        if buttons_code[idx] == "{":
            depth += 1
        elif buttons_code[idx] == "}":
            depth -= 1
        idx += 1
    wait_fn = buttons_code[fn_start:idx]
    assert "setInterval" not in wait_fn, "waitForAssistantTurnEnd must not use setInterval"
    assert "AssistantTurnPipeline" in wait_fn, "waitForAssistantTurnEnd must subscribe to AssistantTurnPipeline"


def test_adapter_owns_pipeline_apis_and_compat_shims() -> None:
    """Confirm app-chat-adapter.js exposes explicit pipeline APIs and compatibility shims."""
    adapter_source = ADAPTER_PATH.read_text(encoding="utf-8")
    for symbol in (
        "window.AssistantTurnPipeline",
        "whenDrained:",
        "captureSwitchSnapshot:",
        "restoreSwitchSnapshot:",
        "stopOutputOnSessionEnd:",
        "discardCurrentTurn:",
        "flushAndSealTurnEnd:",
        "resetForRecordingStop:",
        "ensureUserDisplayName",
        "checkAndUnlockFirstDialogueAchievement",
    ):
        assert symbol in adapter_source, f"Expected {symbol} in app-chat-adapter.js"
