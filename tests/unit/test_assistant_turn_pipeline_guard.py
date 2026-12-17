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
_GLOBAL_ACCESS_EXPR = (
    rf"(?:window|globalThis|self)\s*"
    rf"(?:\.\s*(?:{_GLOBALS_ALT})\b"
    rf"|\[\s*(?:'(?:{_GLOBALS_ALT})'|\"(?:{_GLOBALS_ALT})\"|`(?:{_GLOBALS_ALT})`)\s*\])"
)
_WINDOW_REF_RE = re.compile(rf"\b{_GLOBAL_ACCESS_EXPR}")
_WINDOW_WRITE_RE = re.compile(
    rf"(?:"
    rf"(?:\+\+|--)\s*{_GLOBAL_ACCESS_EXPR}"
    rf"|"
    rf"\b{_GLOBAL_ACCESS_EXPR}\s*"
    rf"(?:"
    rf"(?:\+\+|--)"
    rf"|(?:[+\-*/%&|^]|&&|\|\||\?\?)?=(?!=)"
    rf"|\.\s*(?:push|pop|shift|unshift|splice)\s*\("
    rf"|\.\s*length\s*="
    rf")"
    rf")"
)
_SET_INTERVAL_POLL_TARGETS: tuple[str, ...] = (
    "_realisticGeminiQueue",
    "isAssistantTextResponseInFlight",
)

_REGEX_PREFIX_KEYWORDS = frozenset({
    "return",
    "case",
    "throw",
    "in",
    "instanceof",
    "typeof",
    "void",
    "delete",
    "new",
    "of",
    "else",
    "do",
    "yield",
    "await",
})
_REGEX_PREFIX_PUNCT = frozenset("([{,;:=!&|^~+-*/%?<>")


def _can_start_regex_literal(last_token: str | None) -> bool:
    """Return True when a '/' token can begin a JS regex literal rather than division."""
    if last_token is None:
        return True
    if last_token in _REGEX_PREFIX_KEYWORDS:
        return True
    return len(last_token) == 1 and last_token in _REGEX_PREFIX_PUNCT


def _strip_js_comments_preserving_strings(source: str) -> str:
    """Remove // and /* */ comments while keeping string, template, and regex literals intact."""
    out: list[str] = []
    i = 0
    n = len(source)
    last_token: str | None = None
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = source[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    out.append(source[i + 1])
                    i += 2
                    continue
                i += 1
                if c == quote:
                    break
            last_token = "LITERAL"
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
        if ch == "/" and _can_start_regex_literal(last_token):
            out.append(ch)
            i += 1
            in_char_class = False
            while i < n:
                c = source[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    out.append(source[i + 1])
                    i += 2
                    continue
                if c == "\n":
                    i += 1
                    break
                if c == "[":
                    in_char_class = True
                elif c == "]":
                    in_char_class = False
                elif c == "/" and not in_char_class:
                    i += 1
                    break
                i += 1
            last_token = "LITERAL"
            continue
        if ch.isalpha() or ch in ("_", "$"):
            start = i
            while i < n and (source[i].isalnum() or source[i] in ("_", "$")):
                out.append(source[i])
                i += 1
            last_token = source[start:i]
            continue
        if ch.isdigit():
            while i < n and (source[i].isalnum() or source[i] in (".", "_")):
                out.append(source[i])
                i += 1
            last_token = "NUMBER"
            continue
        if ch in ("+", "-") and nxt == ch:
            out.append(ch)
            out.append(nxt)
            i += 2
            last_token = ch + nxt
            continue
        out.append(ch)
        if not ch.isspace():
            last_token = ch
        i += 1
    return "".join(out)


def _find_balanced_close(code: str, start_idx: int, open_ch: str, close_ch: str) -> int:
    """Return index just past the matching close_ch, skipping string/template/regex literals."""
    depth = 1
    idx = start_idx
    n = len(code)
    last_token: str | None = open_ch
    while idx < n and depth > 0:
        ch = code[idx]
        if ch in ("'", '"', "`"):
            quote = ch
            idx += 1
            while idx < n:
                c = code[idx]
                if c == "\\" and idx + 1 < n:
                    idx += 2
                    continue
                idx += 1
                if c == quote:
                    break
            last_token = "LITERAL"
            continue
        if ch == "/" and _can_start_regex_literal(last_token):
            idx += 1
            in_char_class = False
            while idx < n:
                c = code[idx]
                if c == "\\" and idx + 1 < n:
                    idx += 2
                    continue
                if c == "\n":
                    idx += 1
                    break
                if c == "[":
                    in_char_class = True
                elif c == "]":
                    in_char_class = False
                elif c == "/" and not in_char_class:
                    idx += 1
                    break
                idx += 1
            last_token = "LITERAL"
            continue
        if ch == open_ch:
            depth += 1
            last_token = ch
            idx += 1
            continue
        if ch == close_ch:
            depth -= 1
            last_token = ch
            idx += 1
            continue
        if ch.isalpha() or ch in ("_", "$"):
            start = idx
            while idx < n and (code[idx].isalnum() or code[idx] in ("_", "$")):
                idx += 1
            last_token = code[start:idx]
            continue
        if ch.isdigit():
            while idx < n and (code[idx].isalnum() or code[idx] in (".", "_")):
                idx += 1
            last_token = "NUMBER"
            continue
        if not ch.isspace():
            last_token = ch
        idx += 1
    return idx


def _extract_set_interval_calls(code: str) -> list[str]:
    """Return full balanced-parenthesis argument bodies of every setInterval(...) call."""
    bodies: list[str] = []
    for match in re.finditer(r"\bsetInterval\s*\(", code):
        start = match.end()
        end = _find_balanced_close(code, start, "(", ")")
        bodies.append(code[start : max(start, end - 1)])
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
        rel = js_file.relative_to(REPO_ROOT).as_posix()
        for match in _WINDOW_WRITE_RE.finditer(code):
            lineno = code.count("\n", 0, match.start()) + 1
            snippet = " ".join(match.group(0).split())
            violations.append(f"{rel}:{lineno}: {snippet}")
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
        for match in _WINDOW_REF_RE.finditer(code):
            lineno = code.count("\n", 0, match.start()) + 1
            snippet = " ".join(match.group(0).split())
            violations.append(f"static/app/{filename}:{lineno}: {snippet}")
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
    fn_end = _find_balanced_close(buttons_code, brace_open + 1, "{", "}")
    wait_fn = buttons_code[fn_start:fn_end]
    assert "setInterval" not in wait_fn, "waitForAssistantTurnEnd must not use setInterval"
    assert "AssistantTurnPipeline" in wait_fn, "waitForAssistantTurnEnd must subscribe to AssistantTurnPipeline"


def test_scanner_handles_regex_literals_bracket_access_and_string_parens() -> None:
    """Verify the static scanner catches regex-line writes, bracket access, and quoted parens."""
    regex_line = "const urlRe = /https?:\\/\\//; window._realisticGeminiQueue = [];"
    stripped = _strip_js_comments_preserving_strings(regex_line)
    assert _WINDOW_WRITE_RE.search(stripped) is not None

    bracket_samples = (
        "window['_realisticGeminiQueue'] = [];",
        'window["_realisticGeminiQueue"].push(item);',
        "globalThis[`_realisticGeminiVersion`] += 1;",
        "++self['_realisticGeminiVersion'];",
    )
    for sample in bracket_samples:
        assert _WINDOW_WRITE_RE.search(sample) is not None, f"missed write: {sample}"
        assert _WINDOW_REF_RE.search(sample) is not None, f"missed ref: {sample}"

    interval_sample = "setInterval(function () { console.log(')'); if (isAssistantTextResponseInFlight()) {} }, 200);"
    bodies = _extract_set_interval_calls(_strip_js_comments_preserving_strings(interval_sample))
    assert len(bodies) == 1
    assert "isAssistantTextResponseInFlight" in bodies[0]

    multiline_samples = (
        "const a = 1;\nwindow._geminiTurnFullText\n  = 'text';",
        "window\n  ._realisticGeminiQueue\n  .push(item);",
        "window.\n  _nekoAssistantTurnId\n  = 'turn-1';",
        "window\n  ['_realisticGeminiQueue']\n  .length = 0;",
    )
    for sample in multiline_samples:
        clean = _strip_js_comments_preserving_strings(sample)
        write_match = _WINDOW_WRITE_RE.search(clean)
        ref_match = _WINDOW_REF_RE.search(clean)
        assert write_match is not None, f"missed multiline write: {sample!r}"
        assert ref_match is not None, f"missed multiline ref: {sample!r}"
        assert clean.count("\n", 0, write_match.start()) + 1 >= 1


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
