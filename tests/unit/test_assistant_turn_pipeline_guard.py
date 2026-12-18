"""Static anti-regression guards for Track 1B-A3b AssistantTurnPipeline closure."""

from __future__ import annotations

import re
from pathlib import Path

from tests.support.websocket_source_harness import WEBSOCKET_DIR
from tests.support.shell_template import expand_init_domains
from tests.static_app_parts import resolve_migrated_part_path

REPO_ROOT = Path(__file__).resolve().parents[2]
STATIC_APP_DIR = REPO_ROOT / "static" / "app"
ADAPTER_PATH = resolve_migrated_part_path(STATIC_APP_DIR / "app-chat-adapter.js")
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
    "app-character.js",
    "app-audio-capture.js",
    "app-audio-playback.js",
    "app-proactive.js",
    "app-buttons.js",
)

_STREAMING_GLOBALS_SET = frozenset(STREAMING_GLOBALS)
_GLOBALS_ALT = "|".join(re.escape(name) for name in STREAMING_GLOBALS)
_GLOBAL_ACCESS_EXPR = (
    rf"(?:window|globalThis|self)\s*"
    rf"(?:\??\.\s*(?:{_GLOBALS_ALT})\b"
    rf"|(?:\?\.)?\s*\[\s*(?:'(?:{_GLOBALS_ALT})'|\"(?:{_GLOBALS_ALT})\"|`(?:{_GLOBALS_ALT})`)\s*\])"
)
_INDEX_SUFFIX_EXPR = r"(?:\?\.)?\s*\[(?:[^\[\]]|\[[^\[\]]*\])+\]"
_ASSIGN_OP_EXPR = r"(?:(?:\+\+|--)|(?:[+\-*/%&|^]|<<|>>|>>>|\*\*|&&|\|\||\?\?)?=(?!=))"
_WINDOW_REF_RE = re.compile(rf"\b{_GLOBAL_ACCESS_EXPR}")
_WINDOW_WRITE_RE = re.compile(
    rf"(?:"
    rf"(?:\+\+|--)\s*{_GLOBAL_ACCESS_EXPR}(?:\s*\??\.\s*length\b|\s*{_INDEX_SUFFIX_EXPR})?"
    rf"|\bdelete\s+{_GLOBAL_ACCESS_EXPR}(?:\s*{_INDEX_SUFFIX_EXPR})?"
    rf"|\b{_GLOBAL_ACCESS_EXPR}\s*"
    rf"(?:"
    rf"{_ASSIGN_OP_EXPR}"
    rf"|\??\.\s*(?:push|pop|shift|unshift|splice|reverse|sort|fill|copyWithin)\s*\("
    rf"|\??\.\s*length\s*{_ASSIGN_OP_EXPR}"
    rf"|{_INDEX_SUFFIX_EXPR}\s*{_ASSIGN_OP_EXPR}"
    rf")"
    rf")"
)
_SET_INTERVAL_POLL_TARGETS: tuple[str, ...] = (
    "_realisticGeminiQueue",
    "isAssistantTextResponseInFlight",
)
_SET_INTERVAL_POLL_TARGET_RES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (target, re.compile(rf"\b{re.escape(target)}\b")) for target in _SET_INTERVAL_POLL_TARGETS
)
_BARE_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_BOUND_IDENT_RE = re.compile(r"^([A-Za-z_$][A-Za-z0-9_$]*)\s*\.\s*bind\s*\(")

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


def _mask_preserving_newlines(text: str) -> str:
    """Replace non-newline characters with spaces so line numbers stay exact."""
    return "".join("\n" if c == "\n" else " " for c in text)


def _strip_js_comments_and_mask_literals(source: str) -> str:
    """Strip JS comments and mask string/template/regex interiors while preserving bracket global keys.

    String and interpolation-free template literals immediately preceded by '[' whose exact text
    matches one of STREAMING_GLOBALS are preserved so bracket-property accesses such as
    ``window['_realisticGeminiQueue']`` remain detectable. Executable ``${...}`` expressions inside
    template literals are also preserved so writes inside interpolations are still caught.
    """
    out: list[str] = []
    i = 0
    n = len(source)
    last_token: str | None = None
    last_non_ws: str = ""
    template_expr_brace_depths: list[int] = []
    brace_depth = 0

    def _scan_template_tail(start_idx: int, preserve_if_global_key: bool) -> int:
        nonlocal last_token, last_non_ws, brace_depth
        idx = start_idx
        buf: list[str] = []
        while idx < n:
            c = source[idx]
            if c == "\\" and idx + 1 < n:
                buf.append(c)
                buf.append(source[idx + 1])
                idx += 2
                continue
            if c == "$" and idx + 1 < n and source[idx + 1] == "{":
                out.append(_mask_preserving_newlines("".join(buf)))
                out.append("${")
                idx += 2
                brace_depth += 1
                template_expr_brace_depths.append(brace_depth)
                last_token = "{"
                last_non_ws = "{"
                return idx
            if c == "`":
                body = "".join(buf)
                if preserve_if_global_key and body in _STREAMING_GLOBALS_SET:
                    out.append(body)
                else:
                    out.append(_mask_preserving_newlines(body))
                out.append("`")
                last_token = "LITERAL"
                last_non_ws = "`"
                return idx + 1
            buf.append(c)
            idx += 1
        out.append(_mask_preserving_newlines("".join(buf)))
        last_token = "LITERAL"
        return idx

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch in ("'", '"'):
            quote = ch
            preserve_key = last_non_ws == "["
            out.append(ch)
            i += 1
            buf: list[str] = []
            while i < n:
                c = source[i]
                if c == "\\" and i + 1 < n:
                    buf.append(c)
                    buf.append(source[i + 1])
                    i += 2
                    continue
                i += 1
                if c == quote:
                    break
                buf.append(c)
            body = "".join(buf)
            if preserve_key and body in _STREAMING_GLOBALS_SET:
                out.append(body)
            else:
                out.append(_mask_preserving_newlines(body))
            out.append(quote)
            last_token = "LITERAL"
            last_non_ws = quote
            continue
        if ch == "`":
            preserve_key = last_non_ws == "["
            out.append("`")
            i = _scan_template_tail(i + 1, preserve_key)
            continue
        if ch == "}" and template_expr_brace_depths and brace_depth == template_expr_brace_depths[-1]:
            template_expr_brace_depths.pop()
            brace_depth -= 1
            out.append("}")
            i = _scan_template_tail(i + 1, False)
            continue
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            out.append("  ")
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                if source[i] == "\n":
                    out.append("\n")
                else:
                    out.append(" ")
                i += 1
            if i + 1 < n:
                out.append("  ")
                i += 2
            else:
                i = n
            continue
        if ch == "/" and _can_start_regex_literal(last_token):
            out.append(ch)
            i += 1
            in_char_class = False
            while i < n:
                c = source[i]
                if c == "\\" and i + 1 < n:
                    out.append(" ")
                    out.append("\n" if source[i + 1] == "\n" else " ")
                    i += 2
                    continue
                if c == "\n":
                    out.append("\n")
                    i += 1
                    break
                if c == "[":
                    in_char_class = True
                    out.append(" ")
                elif c == "]":
                    in_char_class = False
                    out.append(" ")
                elif c == "/" and not in_char_class:
                    out.append("/")
                    i += 1
                    break
                else:
                    out.append(" ")
                i += 1
            last_token = "LITERAL"
            last_non_ws = "/"
            continue
        if ch == "{":
            brace_depth += 1
            out.append(ch)
            last_token = ch
            last_non_ws = ch
            i += 1
            continue
        if ch == "}":
            brace_depth = max(0, brace_depth - 1)
            out.append(ch)
            last_token = ch
            last_non_ws = ch
            i += 1
            continue
        if ch.isalpha() or ch in ("_", "$"):
            start = i
            while i < n and (source[i].isalnum() or source[i] in ("_", "$")):
                out.append(source[i])
                i += 1
            last_token = source[start:i]
            last_non_ws = source[i - 1]
            continue
        if ch.isdigit():
            while i < n and (source[i].isalnum() or source[i] in (".", "_")):
                out.append(source[i])
                i += 1
            last_token = "NUMBER"
            last_non_ws = source[i - 1]
            continue
        if ch in ("+", "-") and nxt == ch:
            out.append(ch)
            out.append(nxt)
            i += 2
            last_token = ch + nxt
            last_non_ws = nxt
            continue
        out.append(ch)
        if not ch.isspace():
            last_token = ch
            last_non_ws = ch
        i += 1
    return "".join(out)


def _find_balanced_close(code: str, start_idx: int, open_ch: str, close_ch: str) -> int:
    """Return index just past the matching close_ch on already-masked JS code."""
    depth = 1
    idx = start_idx
    n = len(code)
    while idx < n and depth > 0:
        ch = code[idx]
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
        idx += 1
    return idx


def _build_brace_scopes(code: str) -> list[tuple[int, int]]:
    """Return all brace-delimited lexical scopes plus the file-wide root scope."""
    scopes: list[tuple[int, int]] = [(0, len(code))]
    stack: list[int] = []
    for idx, ch in enumerate(code):
        if ch == "{":
            stack.append(idx)
        elif ch == "}" and stack:
            open_idx = stack.pop()
            scopes.append((open_idx, idx + 1))
    return scopes


def _enclosing_scopes(pos: int, scopes: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Return scopes enclosing pos sorted from innermost to outermost."""
    containing = [scope for scope in scopes if scope[0] <= pos < scope[1]]
    containing.sort(key=lambda s: (s[1] - s[0], -s[0]))
    return containing


def _split_first_call_arg(args_body: str) -> str:
    """Extract the first top-level argument from a call argument list."""
    paren = 0
    brace = 0
    bracket = 0
    for idx, ch in enumerate(args_body):
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "{":
            brace += 1
        elif ch == "}":
            brace = max(0, brace - 1)
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket = max(0, bracket - 1)
        elif ch == "," and paren == 0 and brace == 0 and bracket == 0:
            return args_body[:idx].strip()
    return args_body.strip()


_ARROW_TRAILING_CONTINUATION_RE = re.compile(
    r"(?:"
    r"(?<![+\-])(?:\+|-)"
    r"|(?:&&|\|\||\?\?|=>|===|!==|==|!=|<=|>=|<<|>>|>>>|\*\*|[=?:,.&|^*\/%<>!~])"
    r"|\b(?:typeof|void|delete|await|new|in|instanceof)"
    r")$"
)
_ARROW_LEADING_CONTINUATION_RE = re.compile(
    r"^(?:"
    r"\?\.|\.|&&|\|\||\?\?|\?|:|===|!==|==|!=|<=|>=|<<|>>|>>>|\*\*|[*/%&|^<>]"
    r"|(?:in|instanceof)\b"
    r")"
)


def _is_arrow_newline_continuation(code: str, expr_start: int, nl_idx: int) -> bool:
    """Return True when a top-level newline inside an expression-bodied arrow continues the expression."""
    before = code[expr_start:nl_idx].rstrip()
    if before and _ARROW_TRAILING_CONTINUATION_RE.search(before):
        return True
    after = code[nl_idx + 1 :].lstrip()
    if after and _ARROW_LEADING_CONTINUATION_RE.match(after):
        return True
    return False


def _extract_arrow_expr_end(code: str, expr_start: int) -> int:
    """Return end index of an expression-bodied arrow function."""
    idx = expr_start
    n = len(code)
    paren = 0
    brace = 0
    bracket = 0
    while idx < n:
        ch = code[idx]
        if ch == "(":
            paren += 1
        elif ch == ")":
            if paren == 0:
                break
            paren -= 1
        elif ch == "{":
            brace += 1
        elif ch == "}":
            if brace == 0:
                break
            brace -= 1
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            if bracket == 0:
                break
            bracket -= 1
        elif paren == 0 and brace == 0 and bracket == 0:
            if ch in (";", ","):
                break
            if ch == "\n" and not _is_arrow_newline_continuation(code, expr_start, idx):
                break
        idx += 1
    return idx


def _collect_callback_bindings(
    code: str, scopes: list[tuple[int, int]]
) -> dict[str, list[tuple[tuple[int, int], str]]]:
    """Collect named function/arrow/alias bindings mapped to their defining lexical scope."""
    bindings: dict[str, list[tuple[tuple[int, int], str]]] = {}

    def _add(name: str, decl_pos: int, body: str) -> None:
        defining_scope = _enclosing_scopes(decl_pos, scopes)[0]
        bindings.setdefault(name, []).append((defining_scope, body))

    # 1) function decl: function poll(...) { ... }
    fn_decl_re = re.compile(r"\b(?:async\s+)?function\s*\*?\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(")
    for match in fn_decl_re.finditer(code):
        name = match.group(1)
        params_end = _find_balanced_close(code, match.end(), "(", ")")
        brace_idx = params_end
        while brace_idx < len(code) and code[brace_idx].isspace():
            brace_idx += 1
        if brace_idx < len(code) and code[brace_idx] == "{":
            body_end = _find_balanced_close(code, brace_idx + 1, "{", "}")
            _add(name, match.start(), code[brace_idx:body_end])

    # 2) variable / assignment to function expression, arrow function, or identifier alias
    assign_re = re.compile(
        r"(?:\b(?:const|let|var)\s+|(?<![.\w$]))([A-Za-z_$][A-Za-z0-9_$]*)\s*=(?!=)\s*"
    )
    for match in assign_re.finditer(code):
        name = match.group(1)
        rhs_start = match.end()
        rhs = code[rhs_start:]

        fn_expr_match = re.match(
            r"(?:async\s+)?function\s*\*?(?:\s+[A-Za-z_$][A-Za-z0-9_$]*)?\s*\(", rhs
        )
        if fn_expr_match:
            params_end = _find_balanced_close(code, rhs_start + fn_expr_match.end(), "(", ")")
            brace_idx = params_end
            while brace_idx < len(code) and code[brace_idx].isspace():
                brace_idx += 1
            if brace_idx < len(code) and code[brace_idx] == "{":
                body_end = _find_balanced_close(code, brace_idx + 1, "{", "}")
                _add(name, match.start(), code[brace_idx:body_end])
            continue

        arrow_match = re.match(
            r"(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)\s*=>\s*", rhs
        )
        if arrow_match:
            body_start = rhs_start + arrow_match.end()
            if body_start < len(code) and code[body_start] == "{":
                body_end = _find_balanced_close(code, body_start + 1, "{", "}")
            else:
                body_end = _extract_arrow_expr_end(code, body_start)
            _add(name, match.start(), code[body_start:body_end])
            continue

        alias_match = re.match(r"([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:\.\s*bind\s*\(|[;,\n}])", rhs)
        if alias_match:
            _add(name, match.start(), alias_match.group(1))

    return bindings


def _resolve_callback_bodies(
    ident: str,
    call_pos: int,
    scopes: list[tuple[int, int]],
    bindings: dict[str, list[tuple[tuple[int, int], str]]],
    visited: set[str] | None = None,
) -> list[str]:
    """Resolve visible bindings for ident from innermost enclosing scope outward."""
    if visited is None:
        visited = set()
    if ident in visited:
        return []
    visited.add(ident)
    candidates = bindings.get(ident)
    if not candidates:
        return []
    for scope in _enclosing_scopes(call_pos, scopes):
        matched = [body for def_scope, body in candidates if def_scope == scope]
        if matched:
            resolved: list[str] = []
            for body in matched:
                stripped = body.strip()
                if _BARE_IDENT_RE.match(stripped):
                    resolved.append(stripped)
                    resolved.extend(
                        _resolve_callback_bodies(stripped, scope[0], scopes, bindings, visited)
                    )
                else:
                    resolved.append(body)
            return resolved
    return []


def _extract_set_interval_calls(code: str) -> list[str]:
    """Return full balanced-parenthesis argument bodies of every setInterval(...) call."""
    bodies: list[str] = []
    for match in re.finditer(r"\bsetInterval\s*\(", code):
        start = match.end()
        end = _find_balanced_close(code, start, "(", ")")
        bodies.append(code[start : max(start, end - 1)])
    return bodies


def _find_forbidden_set_interval_polls(source: str) -> list[str]:
    """Find setInterval calls polling forbidden targets via inline or in-scope named callbacks."""
    code = _strip_js_comments_and_mask_literals(source)
    scopes = _build_brace_scopes(code)
    bindings = _collect_callback_bindings(code, scopes)
    findings: list[str] = []

    for match in re.finditer(r"\bsetInterval\s*\(", code):
        call_pos = match.start()
        start = match.end()
        end = _find_balanced_close(code, start, "(", ")")
        args_body = code[start : max(start, end - 1)]
        lineno = code.count("\n", 0, call_pos) + 1

        first_arg = _split_first_call_arg(args_body)
        chunks_to_check = [first_arg]
        callback_ident: str | None = None
        if _BARE_IDENT_RE.match(first_arg):
            callback_ident = first_arg
        else:
            bound_match = _BOUND_IDENT_RE.match(first_arg)
            if bound_match:
                callback_ident = bound_match.group(1)
        if callback_ident:
            chunks_to_check.extend(_resolve_callback_bodies(callback_ident, call_pos, scopes, bindings))

        for target, target_re in _SET_INTERVAL_POLL_TARGET_RES:
            if any(target_re.search(chunk) for chunk in chunks_to_check):
                via = f" via {callback_ident}" if callback_ident and not target_re.search(first_arg) else ""
                findings.append(f"line {lineno}: setInterval polls {target}{via}")
    return findings


def test_app_chat_js_is_split_and_physically_removed() -> None:
    """Verify static/app/app-chat.js is deleted and replaced by app-music-dispatch.js."""
    assert not (STATIC_APP_DIR / "app-chat.js").exists(), "static/app/app-chat.js must be deleted"
    music_dispatch = resolve_migrated_part_path(STATIC_APP_DIR / "app-music-dispatch.js")
    assert music_dispatch.is_file(), "missing app-music-dispatch implementation"
    music_source = music_dispatch.read_text(encoding="utf-8")
    assert "window.dispatchMusicPlayDetailed" in music_source
    assert "window.cancelQueuedMusicDispatch" in music_source
    assert "window.appMusicDispatch" in music_source

    for tpl_name in ("index.html", "chat.html"):
        tpl_source = expand_init_domains((TEMPLATES_DIR / tpl_name).read_text(encoding="utf-8"))
        assert "/static/app/app-chat.js" not in tpl_source, f"{tpl_name} must not load app-chat.js"
        assert 'data-init-domain="app-music-dispatch"' in tpl_source, (
            f"{tpl_name} must load app-music-dispatch.js"
        )


def _socket_sources() -> list[Path]:
    return sorted(p for p in WEBSOCKET_DIR.rglob("*.ts") if not p.name.endswith(".test.ts"))


def _production_scripts() -> list[Path]:
    """Cover both remaining scripts and their migrated app-shell implementations."""
    paths = set(STATIC_APP_DIR.rglob("*.js"))
    for path in (REPO_ROOT / "frontend/app-shell/src").rglob("*"):
        if path.suffix in {".ts", ".js"} and not path.name.endswith((".d.ts", ".test.ts", ".test.js")):
            paths.add(path)
    return sorted(paths)


def test_no_bare_streaming_global_writes_outside_adapter() -> None:
    """Disallow bare writes to the 16 streaming globals across app sources except the chat adapter."""
    violations: list[str] = []
    for js_file in _production_scripts():
        if js_file.resolve() == ADAPTER_PATH.resolve():
            continue
        code = _strip_js_comments_and_mask_literals(js_file.read_text(encoding="utf-8"))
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
    migrated = [resolve_migrated_part_path(STATIC_APP_DIR / name) for name in MIGRATED_PERIPHERAL_FILES]
    for js_file in [*migrated, *_socket_sources()]:
        filename = js_file.relative_to(REPO_ROOT).as_posix()
        assert js_file.exists(), f"Expected peripheral file missing: {filename}"
        code = _strip_js_comments_and_mask_literals(js_file.read_text(encoding="utf-8"))
        for match in _WINDOW_REF_RE.finditer(code):
            lineno = code.count("\n", 0, match.start()) + 1
            snippet = " ".join(match.group(0).split())
            violations.append(f"{filename}:{lineno}: {snippet}")
    assert not violations, (
        "Migrated peripheral modules must not reference the 16 streaming globals directly:\n"
        + "\n".join(violations)
    )


def test_no_set_interval_polling_streaming_queue_or_inflight_flag() -> None:
    """Ensure app sources have zero setInterval loops polling queue or text-response inflight state."""
    violations: list[str] = []
    for js_file in _production_scripts():
        source = js_file.read_text(encoding="utf-8")
        rel = js_file.relative_to(REPO_ROOT).as_posix()
        for finding in _find_forbidden_set_interval_polls(source):
            violations.append(f"{rel}: {finding}")
    assert not violations, (
        "Found forbidden setInterval polling in app sources:\n" + "\n".join(violations)
    )

    buttons_code = _strip_js_comments_and_mask_literals(
        resolve_migrated_part_path(STATIC_APP_DIR / "app-buttons.js").read_text(encoding="utf-8")
    )
    fn_start = buttons_code.index("function waitForAssistantTurnEnd(")
    brace_open = buttons_code.index("{", fn_start)
    fn_end = _find_balanced_close(buttons_code, brace_open + 1, "{", "}")
    wait_fn = buttons_code[fn_start:fn_end]
    assert "setInterval" not in wait_fn, "waitForAssistantTurnEnd must not use setInterval"
    assert "AssistantTurnPipeline" in wait_fn, "waitForAssistantTurnEnd must subscribe to AssistantTurnPipeline"


def test_scanner_handles_optional_chaining_element_writes_comparisons_strings_and_named_callbacks() -> None:
    """Verify static guard catches optional chaining, element writes, and named callbacks without false positives."""
    regex_line = "const urlRe = /https?:\\/\\//; window._realisticGeminiQueue = [];"
    stripped = _strip_js_comments_and_mask_literals(regex_line)
    assert _WINDOW_WRITE_RE.search(stripped) is not None

    # CR #7: dot, bracket, and optional-chaining references/writes must all match
    access_write_samples = (
        "window['_realisticGeminiQueue'] = [];",
        'window["_realisticGeminiQueue"].push(item);',
        "globalThis[`_realisticGeminiVersion`] += 1;",
        "++self['_realisticGeminiVersion'];",
        "window?._realisticGeminiQueue?.push(item);",
        "window?.['_realisticGeminiQueue']?.splice(0, 1);",
        'globalThis?.["_realisticGeminiQueue"].length = 0;',
        "window._realisticGeminiQueue[0] = item;",
        "window?._realisticGeminiQueue?.[idx] = item;",
        "window._realisticGeminiQueue[queue.length - 1] += delta;",
        "window[`_realisticGeminiQueue`][0] = item;",
        "const s = `${window._realisticGeminiQueue = []}`;",
        "delete window._realisticGeminiQueue;",
        "delete/**/window._realisticGeminiQueue;",
        "delete/* multiline\n*/window._realisticGeminiQueue;",
    )
    for sample in access_write_samples:
        clean = _strip_js_comments_and_mask_literals(sample)
        assert _WINDOW_WRITE_RE.search(clean) is not None, f"missed write: {sample}"
        assert _WINDOW_REF_RE.search(clean) is not None, f"missed ref: {sample}"

    optional_read_samples = (
        "const q = window?._realisticGeminiQueue;",
        "const q = window?.['_realisticGeminiQueue'];",
        'const q = globalThis?.["_geminiTurnSpokenText"];',
        "const q = self?.[`_nekoAssistantTurnId`];",
    )
    for sample in optional_read_samples:
        clean = _strip_js_comments_and_mask_literals(sample)
        assert _WINDOW_REF_RE.search(clean) is not None, f"missed optional-chain ref: {sample}"
        assert _WINDOW_WRITE_RE.search(clean) is None, f"false write on optional-chain read: {sample}"

    # CR #8: read-only comparisons and text inside string/template literals must NOT trigger write errors
    non_write_samples = (
        "if (window._realisticGeminiQueue.length === 0) return;",
        "if (window._realisticGeminiQueue.length == 0) return;",
        "if (window._realisticGeminiQueue.length !== 0) return;",
        "if (window?._realisticGeminiQueue?.length != 0) return;",
        "if (window._realisticGeminiQueue[0] === item) return;",
        'const doc = "window._realisticGeminiQueue[0] = item";',
        "const doc = 'window._realisticGeminiQueue.length = 0';",
        "const doc = `window._realisticGeminiQueue = []; window['_realisticGeminiQueue'].push(x);`;",
        "const re = /window\\._realisticGeminiQueue = \\[\\]/;",
    )
    for sample in non_write_samples:
        clean = _strip_js_comments_and_mask_literals(sample)
        assert _WINDOW_WRITE_RE.search(clean) is None, f"false positive write on: {sample}"

    # CR #9: unified _find_forbidden_set_interval_polls rejects both inline and in-scope named callbacks
    inline_sample = "setInterval(function () { console.log(')'); if (isAssistantTextResponseInFlight()) {} }, 200);"
    assert _find_forbidden_set_interval_polls(inline_sample), "must reject inline callback polling"

    named_fn_decl = """
    function wrap() {
        function poll() { return isAssistantTextResponseInFlight(); }
        setInterval(poll, 200);
    }
    """
    assert _find_forbidden_set_interval_polls(named_fn_decl), "must reject named function declaration callback"

    named_arrow = """
    const pollQueue = () => window._realisticGeminiQueue.length > 0;
    setInterval(pollQueue, 100);
    """
    assert _find_forbidden_set_interval_polls(named_arrow), "must reject named arrow callback"

    named_bound_alias = """
    const checkBusy = function () { return isAssistantTextResponseInFlight(); };
    const aliased = checkBusy;
    setInterval(aliased.bind(null), 200);
    """
    assert _find_forbidden_set_interval_polls(named_bound_alias), "must reject aliased/bound named callback"

    # R4 CR: multiline arrow expression continuation must match single-line behavior
    multiline_arrow_trailing_op = """
    const pollTrailing = () => enabled &&
        isAssistantTextResponseInFlight();
    setInterval(pollTrailing, 200);
    """
    assert _find_forbidden_set_interval_polls(multiline_arrow_trailing_op), (
        "must reject multiline arrow callback continuing after trailing logical operator"
    )
    multiline_arrow_leading_op = """
    const pollLeading = () => enabled
        && isAssistantTextResponseInFlight();
    setInterval(pollLeading, 200);
    """
    assert _find_forbidden_set_interval_polls(multiline_arrow_leading_op), (
        "must reject multiline arrow callback continuing with leading logical operator"
    )
    multiline_arrow_asi_boundary = """
    const benignArrow = () => doNothing()
    const after = isAssistantTextResponseInFlight();
    setInterval(benignArrow, 200);
    """
    assert not _find_forbidden_set_interval_polls(multiline_arrow_asi_boundary), (
        "must stop expression-bodied arrow at ASI newline before unrelated next statement"
    )

    # R4 CR: aliasing a forbidden function directly must preserve its target identifier name
    direct_alias_with_def = """
    function isAssistantTextResponseInFlight() { return busy; }
    const pollDirect = isAssistantTextResponseInFlight;
    setInterval(pollDirect, 200);
    """
    assert _find_forbidden_set_interval_polls(direct_alias_with_def), (
        "must reject alias pointing directly to forbidden callback name even when body uses local flag"
    )
    direct_alias_without_def = """
    const pollExt = isAssistantTextResponseInFlight;
    setInterval(pollExt, 200);
    """
    assert _find_forbidden_set_interval_polls(direct_alias_without_def), (
        "must reject alias pointing directly to external forbidden callback name"
    )

    # R4 CR: extra arguments passed to setInterval evaluate once at registration, not as a polled callback
    extra_arg_once = """
    function logValue(v) { console.log(v); }
    setInterval(logValue, 200, isAssistantTextResponseInFlight());
    """
    assert not _find_forbidden_set_interval_polls(extra_arg_once), (
        "must not false-positive on one-time registration args after setInterval callback"
    )

    scoped_benign = """
    function otherScope() {
        function poll() { return isAssistantTextResponseInFlight(); }
        return poll;
    }
    function benignScope() {
        function poll() { return Date.now(); }
        setInterval(poll, 200);
    }
    setInterval(() => console.log("isAssistantTextResponseInFlight"), 200);
    """
    assert not _find_forbidden_set_interval_polls(scoped_benign), (
        "must not false-positive on benign in-scope callback or string literal"
    )

    multiline_samples = (
        "const a = 1;\nwindow._geminiTurnFullText\n  = 'text';",
        "window\n  ._realisticGeminiQueue\n  .push(item);",
        "window.\n  _nekoAssistantTurnId\n  = 'turn-1';",
        "window\n  ['_realisticGeminiQueue']\n  .length = 0;",
        "window\n  ?._realisticGeminiQueue\n  ?.[0] = item;",
    )
    for sample in multiline_samples:
        clean = _strip_js_comments_and_mask_literals(sample)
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
