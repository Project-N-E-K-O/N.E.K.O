"""Static anti-regression ratchet for #4902 C4 explicit openWindow({ source }) contract."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
COORDINATOR_PATH = (
    REPO_ROOT
    / "frontend"
    / "app-shell"
    / "src"
    / "chat-host"
    / "bootstrap-03-launch-coordinator.ts"
)
SCAN_ROOTS = (
    REPO_ROOT / "static",
    REPO_ROOT / "frontend" / "app-shell" / "src",
)
PRODUCTION_EXTENSIONS = frozenset({".js", ".cjs", ".mjs", ".ts", ".tsx"})
SKIP_DIR_NAMES = frozenset({"dist", "node_modules", "react", "libs", "vendor", "third_party"})
EXPECTED_LAUNCH_SOURCE_PRIORITY = {
    "auto": 0,
    "interpage": 1,
    "nekopower-ask": 2,
    "audio": 3,
    "theater": 4,
    "tutorial": 5,
    "user": 6,
}
PASSTHROUGH_EXEMPTION = (
    "frontend/app-shell/src/chat-host/minimize-and-idle-dock.ts",
    "I.launchCoordinator.openWindow(options)",
)
EXPECTED_C4_FILE_SOURCES = {
    "frontend/app-shell/src/features/app-nekopower-ask.js": ["user"],
    "static/theater/curtain/mirror.js": ["theater"],
    "static/tutorial/click-guide/home-steps.js": ["tutorial"],
    "static/tutorial/core/universal-manager.js": ["tutorial", "tutorial"],
    "static/tutorial/icebreaker/assistant-loading.js": ["tutorial"],
    "static/tutorial/icebreaker/new-user-icebreaker.js": ["tutorial"],
    "static/tutorial/yui-guide/director/chat-performance.js": ["tutorial"],
}
REGEX_PRECEDING_KEYWORDS = frozenset(
    {
        "return",
        "throw",
        "case",
        "delete",
        "void",
        "typeof",
        "yield",
        "await",
        "in",
        "instanceof",
        "of",
        "new",
        "else",
        "do",
    }
)
REGEX_PRECEDING_CHARS = frozenset("([{,;:=!&|?+-*%^~<>}")
GROUPING_PAREN_PRECEDING_CHARS = frozenset(";{}=,([?:!&|+-*%^~<>")
CONTROL_HEADER_KEYWORDS = frozenset({"if", "while", "for", "with"})
OPEN_WINDOW_DOT_RE = re.compile(r"""(?:\?\.|\.)\s*openWindow(?:\s*\))*\s*(?:\?\.)?\s*\(""")
OPEN_WINDOW_BRACKET_RE = re.compile(
    r"""\[\s*(?:'[^']*'|"[^"]*")\s*\](?:\s*\))*\s*(?:\?\.)?\s*\("""
)
STRING_LITERAL_RE = re.compile(r"""^(?:'([^'\\]*)'|"([^"\\]*)")$""")
SOURCE_ACCESSOR_RE = re.compile(
    r"""^(?:(?:async\s+)?\*?\s*)?(?:get\s+|set\s+)?(?:source|['"]source['"])\s*\("""
)


@dataclass(frozen=True)
class OpenWindowCall:
    """Single discovered member call to openWindow(...)."""

    line: int
    snippet: str
    args_text: str
    explicit_source: str | None
    violation: str | None


def _is_production_file(path: Path) -> bool:
    if path.suffix.lower() not in PRODUCTION_EXTENSIONS:
        return False
    rel = path.relative_to(REPO_ROOT)
    if any(part in SKIP_DIR_NAMES for part in rel.parts[:-1]):
        return False
    name = rel.name
    if ".test." in name or ".spec." in name or name.endswith(".min.js"):
        return False
    if name.endswith("-test-utils.cjs") or name.endswith("-test-utils.js"):
        return False
    if "test-parts" in name:
        return False
    return True


def _collect_production_files() -> list[Path]:
    files: list[Path] = []
    for root in SCAN_ROOTS:
        assert root.is_dir(), f"Expected scan root to exist: {root}"
        for path in sorted(root.rglob("*")):
            if path.is_file() and _is_production_file(path):
                files.append(path)
    return files


def _parse_launch_source_priority_from_text(text: str) -> dict[str, int]:
    """Parse every top-level entry of LAUNCH_SOURCE_PRIORITY = Object.freeze({ ... })."""
    structure, no_comment = _mask_js_source(text)
    match = re.search(r"LAUNCH_SOURCE_PRIORITY\s*=\s*Object\.freeze\s*\(\s*\{", structure)
    assert match is not None, (
        "Could not locate LAUNCH_SOURCE_PRIORITY = Object.freeze({ ... }) "
        "in bootstrap-03-launch-coordinator.ts"
    )
    brace_start = match.end() - 1
    brace_end = _find_balanced_close(structure, brace_start, "{", "}")
    assert brace_end != -1, "Unterminated LAUNCH_SOURCE_PRIORITY object literal"

    props = _extract_top_level_object_properties(
        structure[brace_start : brace_end + 1],
        no_comment[brace_start : brace_end + 1],
    )
    assert props, "Parsed zero entries from LAUNCH_SOURCE_PRIORITY"

    parsed: dict[str, int] = {}
    for kind, key_name, raw_val in props:
        assert kind == "prop", f"Unexpected non-property entry in LAUNCH_SOURCE_PRIORITY: {raw_val!r}"
        assert key_name not in parsed, f"Duplicate key in LAUNCH_SOURCE_PRIORITY: {key_name!r}"
        assert re.fullmatch(r"\d+", raw_val), (
            f"Non-integer priority for LAUNCH_SOURCE_PRIORITY[{key_name!r}]: {raw_val!r}"
        )
        parsed[key_name] = int(raw_val)
    return parsed


def _parse_launch_source_priority() -> dict[str, int]:
    return _parse_launch_source_priority_from_text(COORDINATOR_PATH.read_text(encoding="utf-8"))


def _mask_js_source(text: str) -> tuple[str, str]:
    """Return equal-length (structure_text, no_comment_text) strings for JS/TS scanning.

    structure_text masks comments, regex literals, and string contents with spaces
    (preserving newlines and outer quotes) so structural matching never triggers
    inside strings, comments, or regex literals.
    no_comment_text masks only comments with spaces while keeping strings intact.
    """
    n = len(text)
    structure = list(text)
    no_comment = list(text)
    i = 0
    prev_allows_regex = True
    template_brace_stack: list[int] = []
    in_template = False

    def blank(buf: list[str], start: int, end: int) -> None:
        for idx in range(start, end):
            if buf[idx] != "\n":
                buf[idx] = " "

    while i < n:
        ch = text[i]

        if in_template:
            if ch == "\\":
                end = min(i + 2, n)
                blank(structure, i, end)
                i = end
                continue
            if ch == "`":
                in_template = False
                prev_allows_regex = False
                i += 1
                continue
            if ch == "$" and i + 1 < n and text[i + 1] == "{":
                template_brace_stack.append(0)
                in_template = False
                prev_allows_regex = True
                i += 2
                continue
            if ch != "\n":
                structure[i] = " "
            i += 1
            continue

        if ch in " \t\r\n":
            i += 1
            continue

        # Line comment
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            start = i
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            blank(structure, start, i)
            blank(no_comment, start, i)
            continue

        # Block comment
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            start = i
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(i + 2, n)
            blank(structure, start, i)
            blank(no_comment, start, i)
            continue

        # Single or double quoted string
        if ch in ("'", '"'):
            quote = ch
            start = i
            i += 1
            while i < n:
                cur = text[i]
                if cur == "\\":
                    i = min(i + 2, n)
                    continue
                if cur == quote:
                    i += 1
                    break
                if cur == "\n":
                    break
                i += 1
            blank(structure, start + 1, max(start + 1, i - 1))
            prev_allows_regex = False
            continue

        # Template literal start
        if ch == "`":
            in_template = True
            i += 1
            continue

        # Regex literal vs division
        if ch == "/" and prev_allows_regex:
            start = i
            i += 1
            in_char_class = False
            while i < n:
                cur = text[i]
                if cur == "\\":
                    i = min(i + 2, n)
                    continue
                if cur == "[" and not in_char_class:
                    in_char_class = True
                    i += 1
                    continue
                if cur == "]" and in_char_class:
                    in_char_class = False
                    i += 1
                    continue
                if cur == "/" and not in_char_class:
                    i += 1
                    while i < n and text[i].isalpha():
                        i += 1
                    break
                if cur == "\n":
                    break
                i += 1
            blank(structure, start, i)
            prev_allows_regex = False
            continue

        # Identifier / keyword
        if ch.isalpha() or ch in ("_", "$"):
            start = i
            i += 1
            while i < n and (text[i].isalnum() or text[i] in ("_", "$")):
                i += 1
            ident = text[start:i]
            prev_allows_regex = ident in REGEX_PRECEDING_KEYWORDS
            continue

        # Number literal
        if ch.isdigit():
            i += 1
            while i < n and (text[i].isalnum() or text[i] in (".", "_")):
                i += 1
            prev_allows_regex = False
            continue

        # Braces inside template interpolation
        if template_brace_stack:
            if ch == "{":
                template_brace_stack[-1] += 1
                prev_allows_regex = True
                i += 1
                continue
            if ch == "}":
                if template_brace_stack[-1] == 0:
                    template_brace_stack.pop()
                    in_template = True
                    i += 1
                    continue
                template_brace_stack[-1] -= 1
                prev_allows_regex = True
                i += 1
                continue

        if ch in REGEX_PRECEDING_CHARS:
            prev_allows_regex = True
        elif ch in (")", "]"):
            prev_allows_regex = False
        i += 1

    return "".join(structure), "".join(no_comment)


def _find_balanced_close(structure: str, open_idx: int, open_ch: str, close_ch: str) -> int:
    depth = 0
    for idx in range(open_idx, len(structure)):
        ch = structure[idx]
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _extract_top_level_object_properties(
    obj_structure: str, obj_no_comment: str
) -> list[tuple[str, str]]:
    """Split a top-level JS object literal `{ k: v, ... }` into (key, value_text) pairs."""
    assert obj_structure.startswith("{") and obj_structure.endswith("}")
    inner_struct = obj_structure[1:-1]
    inner_raw = obj_no_comment[1:-1]
    entries: list[tuple[int, int]] = []
    depth_brace = 0
    depth_paren = 0
    depth_bracket = 0
    start = 0

    for idx, ch in enumerate(inner_struct):
        if ch == "{":
            depth_brace += 1
        elif ch == "}":
            depth_brace -= 1
        elif ch == "(":
            depth_paren += 1
        elif ch == ")":
            depth_paren -= 1
        elif ch == "[":
            depth_bracket += 1
        elif ch == "]":
            depth_bracket -= 1
        elif ch == "," and depth_brace == 0 and depth_paren == 0 and depth_bracket == 0:
            entries.append((start, idx))
            start = idx + 1
    entries.append((start, len(inner_struct)))

    props: list[tuple[str, str, str]] = []
    for seg_start, seg_end in entries:
        seg_struct = inner_struct[seg_start:seg_end]
        seg_raw = inner_raw[seg_start:seg_end]
        seg_raw_stripped = seg_raw.strip()
        if not seg_raw_stripped:
            continue
        seg_struct_stripped = seg_struct.strip()
        if seg_struct_stripped.startswith("..."):
            props.append(("spread", seg_raw_stripped, seg_raw_stripped))
            continue
        if seg_struct_stripped.startswith("["):
            props.append(("computed", seg_raw_stripped, seg_raw_stripped))
            continue
        # Find top-level ':' inside this property segment
        colon_pos = -1
        db = dp = dbr = 0
        for idx, ch in enumerate(seg_struct):
            if ch == "{":
                db += 1
            elif ch == "}":
                db -= 1
            elif ch == "(":
                dp += 1
            elif ch == ")":
                dp -= 1
            elif ch == "[":
                dbr += 1
            elif ch == "]":
                dbr -= 1
            elif ch == ":" and db == 0 and dp == 0 and dbr == 0:
                colon_pos = idx
                break
        if colon_pos == -1:
            if SOURCE_ACCESSOR_RE.match(seg_raw_stripped):
                props.append(("accessor", "source", seg_raw_stripped))
                continue
            # Shorthand property (e.g. `{ source }`) has no explicit string literal value.
            props.append(("prop", seg_raw_stripped, seg_raw_stripped))
            continue
        raw_key = seg_raw[:colon_pos].strip()
        key_match = STRING_LITERAL_RE.match(raw_key)
        key_name = (key_match.group(1) or key_match.group(2)) if key_match else raw_key
        raw_val = seg_raw[colon_pos + 1 :].strip()
        props.append(("prop", key_name, raw_val))
    return props


def _find_matching_open_paren(structure: str, close_idx: int) -> int:
    depth = 1
    idx = close_idx - 1
    while idx >= 0:
        ch = structure[idx]
        if ch == ")":
            depth += 1
        elif ch == "(":
            depth -= 1
            if depth == 0:
                return idx
        idx -= 1
    return -1


def _read_identifier_left(structure: str, end_idx: int) -> str:
    start = end_idx
    while start >= 0 and (structure[start].isalnum() or structure[start] in "_$"):
        start -= 1
    return structure[start + 1 : end_idx + 1]


def _is_valid_parenthesized_member_call(structure: str, match_start: int, open_paren: int) -> bool:
    """Confirm any `)` between `.openWindow` and `(` closes grouping parens, not a call/if header."""
    closing_parens = [idx for idx in range(match_start, open_paren) if structure[idx] == ")"]
    if not closing_parens:
        return True

    outermost_open = match_start
    for close_idx in closing_parens:
        open_idx = _find_matching_open_paren(structure, close_idx)
        if open_idx == -1 or open_idx >= match_start:
            return False
        if open_idx < outermost_open:
            outermost_open = open_idx

    pos = outermost_open - 1
    while pos >= 0 and structure[pos].isspace():
        pos -= 1
    if pos < 0:
        return True
    ch = structure[pos]
    if ch in GROUPING_PAREN_PRECEDING_CHARS:
        return True
    if ch.isalnum() or ch in "_$":
        return _read_identifier_left(structure, pos) in REGEX_PRECEDING_KEYWORDS
    if ch == ")":
        # Allow `if (cond) (host.openWindow)()` while excluding `fn()(host.openWindow)()`.
        prev_open = _find_matching_open_paren(structure, pos)
        if prev_open == -1:
            return False
        kpos = prev_open - 1
        while kpos >= 0 and structure[kpos].isspace():
            kpos -= 1
        if kpos >= 0 and (structure[kpos].isalnum() or structure[kpos] in "_$"):
            return _read_identifier_left(structure, kpos) in CONTROL_HEADER_KEYWORDS
    return False


def scan_open_window_calls(
    text: str,
    valid_sources: frozenset[str],
    *,
    rel_path: str = "<memory>",
) -> list[OpenWindowCall]:
    """Scan a JS/TS source file for all member calls to openWindow(...) and validate `source`."""
    structure, no_comment = _mask_js_source(text)
    call_open_positions: list[tuple[int, int]] = []

    for match in OPEN_WINDOW_DOT_RE.finditer(structure):
        open_paren = match.end() - 1
        if _is_valid_parenthesized_member_call(structure, match.start(), open_paren):
            call_open_positions.append((match.start(), open_paren))

    for match in OPEN_WINDOW_BRACKET_RE.finditer(structure):
        open_paren = match.end() - 1
        raw_bracket = no_comment[match.start() : match.end()]
        if re.match(r"""^\[\s*['"]openWindow['"]\s*\](?:\s*\))*\s*(?:\?\.)?\s*\($""", raw_bracket):
            if _is_valid_parenthesized_member_call(structure, match.start(), open_paren):
                call_open_positions.append((match.start(), open_paren))

    call_open_positions.sort(key=lambda item: item[0])
    calls: list[OpenWindowCall] = []

    for match_start, open_paren in call_open_positions:
        close_paren = _find_balanced_close(structure, open_paren, "(", ")")
        line_no = text.count("\n", 0, match_start) + 1
        if close_paren == -1:
            calls.append(
                OpenWindowCall(
                    line=line_no,
                    snippet=no_comment[match_start : match_start + 60].strip(),
                    args_text="",
                    explicit_source=None,
                    violation="unterminated openWindow( call",
                )
            )
            continue

        line_start = text.rfind("\n", 0, match_start) + 1
        snippet = no_comment[line_start : close_paren + 1].strip()
        args_struct = structure[open_paren + 1 : close_paren].strip()
        args_raw = no_comment[open_paren + 1 : close_paren].strip()

        if (
            rel_path == PASSTHROUGH_EXEMPTION[0]
            and args_raw == "options"
            and no_comment[line_start : close_paren + 1].rstrip().endswith(PASSTHROUGH_EXEMPTION[1])
        ):
            calls.append(
                OpenWindowCall(
                    line=line_no,
                    snippet=snippet,
                    args_text=args_raw,
                    explicit_source="<passthrough>",
                    violation=None,
                )
            )
            continue

        if not args_raw:
            calls.append(
                OpenWindowCall(
                    line=line_no,
                    snippet=snippet,
                    args_text=args_raw,
                    explicit_source=None,
                    violation="bare openWindow() without explicit { source } degrades to 'user' (priority 6)",
                )
            )
            continue

        if not args_struct.startswith("{"):
            calls.append(
                OpenWindowCall(
                    line=line_no,
                    snippet=snippet,
                    args_text=args_raw,
                    explicit_source=None,
                    violation=f"openWindow({args_raw}) must pass an object literal with explicit source",
                )
            )
            continue

        # Allow a single object literal with an optional trailing comma (`openWindow({ ... },)`),
        # while rejecting extra arguments like `openWindow({}, extra)`.
        obj_end = _find_balanced_close(args_struct, 0, "{", "}")
        trailing_args = args_struct[obj_end + 1 :].strip() if obj_end != -1 else ""
        if obj_end == -1 or trailing_args not in ("", ","):
            calls.append(
                OpenWindowCall(
                    line=line_no,
                    snippet=snippet,
                    args_text=args_raw,
                    explicit_source=None,
                    violation=f"openWindow({args_raw}) must pass a single object literal with explicit source",
                )
            )
            continue

        props = _extract_top_level_object_properties(
            args_struct[: obj_end + 1],
            args_raw[: obj_end + 1],
        )
        accessor_hits = [raw for kind, _, raw in props if kind == "accessor"]
        if accessor_hits:
            calls.append(
                OpenWindowCall(
                    line=line_no,
                    snippet=snippet,
                    args_text=args_raw,
                    explicit_source=None,
                    violation=(
                        f"openWindow({args_raw}) defines dynamic `source` accessor {accessor_hits[0]!r}"
                    ),
                )
            )
            continue

        source_indices = [
            idx for idx, (kind, key, _) in enumerate(props) if kind == "prop" and key == "source"
        ]
        if len(source_indices) != 1:
            calls.append(
                OpenWindowCall(
                    line=line_no,
                    snippet=snippet,
                    args_text=args_raw,
                    explicit_source=None,
                    violation=f"openWindow({args_raw}) is missing a single top-level explicit `source` property",
                )
            )
            continue

        source_idx = source_indices[0]
        later_overwrites = [
            raw for kind, _, raw in props[source_idx + 1 :] if kind in ("spread", "computed", "accessor")
        ]
        if later_overwrites:
            calls.append(
                OpenWindowCall(
                    line=line_no,
                    snippet=snippet,
                    args_text=args_raw,
                    explicit_source=None,
                    violation=(
                        f"openWindow({args_raw}) has trailing spread/computed entry "
                        f"{later_overwrites[0]!r} after explicit `source` that can overwrite it at runtime"
                    ),
                )
            )
            continue

        source_raw_val = props[source_idx][2]
        str_match = STRING_LITERAL_RE.match(source_raw_val)
        if str_match is None:
            calls.append(
                OpenWindowCall(
                    line=line_no,
                    snippet=snippet,
                    args_text=args_raw,
                    explicit_source=None,
                    violation=f"openWindow `source` must be a string literal in lattice, got {source_raw_val!r}",
                )
            )
            continue

        source_name = str_match.group(1) if str_match.group(1) is not None else str_match.group(2)
        if source_name not in valid_sources:
            calls.append(
                OpenWindowCall(
                    line=line_no,
                    snippet=snippet,
                    args_text=args_raw,
                    explicit_source=source_name,
                    violation=(
                        f"openWindow source {source_name!r} is not in LAUNCH_SOURCE_PRIORITY "
                        f"{sorted(valid_sources)}"
                    ),
                )
            )
            continue

        calls.append(
            OpenWindowCall(
                line=line_no,
                snippet=snippet,
                args_text=args_raw,
                explicit_source=source_name,
                violation=None,
            )
        )

    return calls


def test_launch_source_priority_lattice_matches_closed_contract():
    """Pin the closed 7-entry LAUNCH_SOURCE_PRIORITY lattice and deferred resume payload."""
    parsed = _parse_launch_source_priority()
    assert parsed == EXPECTED_LAUNCH_SOURCE_PRIORITY

    # Verify the parser also captures unquoted keys so adding e.g. `diagnostic: 7` breaks the contract.
    mutated_table = "var LAUNCH_SOURCE_PRIORITY = Object.freeze({ 'auto': 0, diagnostic: 7 });"
    assert _parse_launch_source_priority_from_text(mutated_table) == {"auto": 0, "diagnostic": 7}

    coordinator_text = COORDINATOR_PATH.read_text(encoding="utf-8")
    structure, no_comment = _mask_js_source(coordinator_text)
    fn_match = re.search(
        r"function\s+handleModelManagerHiddenChange\s*\([^)]*\)(?:\s*:\s*[^{]+)?\s*\{",
        structure,
    )
    assert fn_match is not None, "Could not locate handleModelManagerHiddenChange"
    fn_end = _find_balanced_close(structure, fn_match.end() - 1, "{", "}")
    assert fn_end != -1
    fn_struct = structure[fn_match.start() : fn_end + 1]
    fn_raw = no_comment[fn_match.start() : fn_end + 1]

    call_match = re.search(r"\bopenWindow\s*\(\s*\{", fn_struct)
    assert call_match is not None, "Could not locate resume openWindow({ ... }) call"
    obj_start = call_match.end() - 1
    obj_end = _find_balanced_close(fn_struct, obj_start, "{", "}")
    assert obj_end != -1
    resume_props = _extract_top_level_object_properties(
        fn_struct[obj_start : obj_end + 1],
        fn_raw[obj_start : obj_end + 1],
    )
    source_entries = [
        (idx, val) for idx, (kind, key, val) in enumerate(resume_props) if kind == "prop" and key == "source"
    ]
    assert len(source_entries) == 1 and source_entries[0][1] == "resumed.source", (
        f"Expected single `source: resumed.source` in handleModelManagerHiddenChange, got {resume_props}"
    )
    later_overwrites = [
        raw
        for kind, _, raw in resume_props[source_entries[0][0] + 1 :]
        if kind in ("spread", "computed", "accessor")
    ]
    assert not later_overwrites, f"Unexpected overwrite after resumed.source: {later_overwrites}"


def test_repo_wide_open_window_calls_require_explicit_valid_source():
    """Auto-discover all static/ and frontend/app-shell/src/ production files and forbid bare or invalid openWindow calls."""
    valid_sources = frozenset(_parse_launch_source_priority().keys())
    production_files = _collect_production_files()
    assert len(production_files) >= 50, (
        f"Discovery lower-bound failed: only scanned {len(production_files)} files"
    )

    violations: list[str] = []
    discovered_explicit: dict[str, list[str]] = {}
    passthrough_hits = 0

    for path in production_files:
        rel = path.relative_to(REPO_ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        calls = scan_open_window_calls(text, valid_sources, rel_path=rel)
        for call in calls:
            if call.violation:
                violations.append(f"{rel}:{call.line}: {call.violation} -> {call.snippet}")
            elif call.explicit_source == "<passthrough>":
                passthrough_hits += 1
            elif call.explicit_source is not None:
                discovered_explicit.setdefault(rel, []).append(call.explicit_source)

    assert not violations, "Invalid or bare openWindow() calls detected:\n" + "\n".join(violations)
    assert passthrough_hits == 1, f"Expected exactly 1 pass-through openWindow call, got {passthrough_hits}"
    total_explicit = sum(len(sources) for sources in discovered_explicit.values())
    assert total_explicit >= 14, (
        f"Discovery lower-bound failed: expected >= 14 explicit openWindow calls, got {total_explicit}"
    )


def test_c4_seven_files_pass_exact_semantic_launch_sources():
    """Verify all 7 C4 peripheral files (8 call sites) pass their exact lattice source."""
    valid_sources = frozenset(_parse_launch_source_priority().keys())

    for rel_path, expected_sources in EXPECTED_C4_FILE_SOURCES.items():
        file_path = REPO_ROOT / rel_path
        assert file_path.is_file(), f"Missing C4 target file: {rel_path}"
        calls = scan_open_window_calls(
            file_path.read_text(encoding="utf-8"),
            valid_sources,
            rel_path=rel_path,
        )
        violations = [call.violation for call in calls if call.violation]
        assert not violations, f"Violations in {rel_path}: {violations}"
        actual_sources = [call.explicit_source for call in calls]
        assert actual_sources == expected_sources, (
            f"{rel_path}: expected openWindow sources {expected_sources}, got {actual_sources}"
        )


@pytest.mark.parametrize(
    ("sample", "expected_violation_substring"),
    [
        ("host.openWindow();", "bare openWindow()"),
        ("host?.openWindow();", "bare openWindow()"),
        ("host.openWindow?.();", "bare openWindow()"),
        ("host?.openWindow?.();", "bare openWindow()"),
        ("(host.openWindow)();", "bare openWindow()"),
        ("((host.openWindow))();", "bare openWindow()"),
        ("await (host?.openWindow)?.();", "bare openWindow()"),
        ("if (ready) (host.openWindow)();", "bare openWindow()"),
        ("(host['openWindow'])();", "bare openWindow()"),
        ("host.openWindow(  /* comment */ );", "bare openWindow()"),
        ("host['openWindow']();", "bare openWindow()"),
        ("host['openWindow']?.();", "bare openWindow()"),
        ('host["openWindow"]();', "bare openWindow()"),
        ("host?.['openWindow']();", "bare openWindow()"),
        ("host.openWindow({});", "missing a single top-level explicit `source`"),
        ("host.openWindow({ auto: true });", "missing a single top-level explicit `source`"),
        ("host.openWindow({ nested: { source: 'tutorial' } });", "missing a single top-level explicit `source`"),
        ("host.openWindow({ ['source']: 'tutorial' });", "missing a single top-level explicit `source`"),
        ("host.openWindow({ source: 'tutorial', source: 'user' });", "missing a single top-level explicit `source`"),
        ("host.openWindow({ source: 'tutorial', ...options });", "trailing spread/computed entry"),
        ("host.openWindow({ source: 'tutorial', ...cond ? a : b });", "trailing spread/computed entry"),
        ("host.openWindow({ source: 'tutorial', ['source']: undefined });", "trailing spread/computed entry"),
        ("host.openWindow({ source: 'tutorial', [dynamicKey]: 'user' });", "trailing spread/computed entry"),
        ("host.openWindow({ source: 'tutorial', get source() { return 'user'; } });", "dynamic `source` accessor"),
        ("host.openWindow({ source });", "must be a string literal"),
        ("host.openWindow({ source: 'new_user_icebreaker' });", "not in LAUNCH_SOURCE_PRIORITY"),
        ("host.openWindow({ source: 'unknown' });", "not in LAUNCH_SOURCE_PRIORITY"),
        ("host.openWindow(undefined);", "must pass an object literal"),
        ("host.openWindow({ source: 'tutorial' }, extra);", "single object literal"),
        ("host.openWindow({ source: 'tutorial' }, { extra: 1 });", "single object literal"),
        ("host.openWindow({ source: 'tutorial' },,);", "single object literal"),
    ],
)
def test_scanner_self_test_rejects_invalid_and_bare_forms(
    sample: str, expected_violation_substring: str
):
    """Positive self-test proving the scanner catches every forbidden openWindow invocation shape."""
    valid_sources = frozenset(EXPECTED_LAUNCH_SOURCE_PRIORITY.keys())
    calls = scan_open_window_calls(sample, valid_sources)
    assert len(calls) == 1, f"Expected 1 detected call for {sample!r}, got {calls}"
    assert calls[0].violation is not None
    assert expected_violation_substring in calls[0].violation


@pytest.mark.parametrize(
    ("sample", "expected_sources"),
    [
        ("host.openWindow({ source: 'tutorial' });", ["tutorial"]),
        ("host.openWindow({ source: 'tutorial' },);", ["tutorial"]),
        ("host.openWindow({ ...options, source: 'tutorial' });", ["tutorial"]),
        ("(host.openWindow)({ source: 'tutorial' });", ["tutorial"]),
        ('host.openWindow({ source: "nekopower-ask" });', ["nekopower-ask"]),
        (
            "chatHost.openWindow({\n  source: 'theater',\n  desiredCompactState: 'input'\n});",
            ["theater"],
        ),
        ("host.openWindow({ auto: true, source: 'auto' });", ["auto"]),
        ("function openWindow() { return true; }\nopenWindow();\n(openWindow)();", []),
        ("register(host.openWindow)(arg);\nif (host.openWindow) (noop());\nfn()(host.openWindow)(arg);", []),
        ("// host.openWindow()\n/* host.openWindow() */\nconst s = 'host.openWindow()';", []),
        ("const re = /host\\.openWindow\\(\\)/;\nhost.openWindow({ source: 'user' });", ["user"]),
        ("const t = `prefix ${host.openWindow({ source: 'tutorial' })} suffix`;", ["tutorial"]),
    ],
)
def test_scanner_self_test_accepts_valid_forms_and_ignores_non_calls(
    sample: str, expected_sources: list[str]
):
    """Negative self-test proving valid calls pass and comments/strings/regexes/local funcs are ignored."""
    valid_sources = frozenset(EXPECTED_LAUNCH_SOURCE_PRIORITY.keys())
    calls = scan_open_window_calls(sample, valid_sources)
    assert [c.violation for c in calls if c.violation] == []
    assert [c.explicit_source for c in calls] == expected_sources
