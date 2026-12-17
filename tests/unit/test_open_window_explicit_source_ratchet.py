"""Static anti-regression ratchet for #4902 C4 explicit openWindow({ source }) contract."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
COORDINATOR_PATH = (
    REPO_ROOT
    / "static"
    / "app"
    / "app-react-chat-window"
    / "bootstrap-03-launch-coordinator.js"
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
    "static/app/app-react-chat-window/minimize-and-idle-dock.js",
    "I.launchCoordinator.openWindow(options)",
)
EXPECTED_C4_FILE_SOURCES = {
    "static/app/app-nekopower-ask.js": ["nekopower-ask"],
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
OPEN_WINDOW_DOT_RE = re.compile(r"(?:\?\.|\.)\s*openWindow\s*(?:\?\.)?\s*\(")
OPEN_WINDOW_BRACKET_RE = re.compile(
    r"\[\s*(?:'[^']*'|" + r'"[^"]*"' + r")\s*\]\s*(?:\?\.)?\s*\("
)
STRING_LITERAL_RE = re.compile(r"""^(?:'([^'\\]*)'|"([^"\\]*)")$""")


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


def _parse_launch_source_priority() -> dict[str, int]:
    text = COORDINATOR_PATH.read_text(encoding="utf-8")
    match = re.search(
        r"LAUNCH_SOURCE_PRIORITY\s*=\s*Object\.freeze\(\s*\{(.*?)\}\s*\)",
        text,
        flags=re.DOTALL,
    )
    assert match is not None, "Could not locate LAUNCH_SOURCE_PRIORITY in bootstrap-03-launch-coordinator.js"
    entries = re.findall(r"""['"]([a-z0-9-]+)['"]\s*:\s*(\d+)""", match.group(1))
    assert entries, "Parsed zero entries from LAUNCH_SOURCE_PRIORITY"
    return {name: int(priority) for name, priority in entries}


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

    props: list[tuple[str, str]] = []
    for seg_start, seg_end in entries:
        seg_struct = inner_struct[seg_start:seg_end]
        seg_raw = inner_raw[seg_start:seg_end]
        if not seg_raw.strip():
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
            # Shorthand property (e.g. `{ source }`) has no explicit string literal value.
            key_name = seg_raw.strip()
            props.append((key_name, key_name))
            continue
        raw_key = seg_raw[:colon_pos].strip()
        key_match = STRING_LITERAL_RE.match(raw_key)
        key_name = (key_match.group(1) or key_match.group(2)) if key_match else raw_key
        raw_val = seg_raw[colon_pos + 1 :].strip()
        props.append((key_name, raw_val))
    return props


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
        call_open_positions.append((match.start(), match.end() - 1))

    for match in OPEN_WINDOW_BRACKET_RE.finditer(structure):
        raw_bracket = no_comment[match.start() : match.end()]
        if re.match(r"""^\[\s*['"]openWindow['"]\s*\]\s*(?:\?\.)?\s*\($""", raw_bracket):
            call_open_positions.append((match.start(), match.end() - 1))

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

        # Reject multi-argument or non-single-object calls like `openWindow({}, extra)`.
        if _find_balanced_close(args_struct, 0, "{", "}") != len(args_struct) - 1:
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

        props = _extract_top_level_object_properties(args_struct, args_raw)
        source_vals = [val for key, val in props if key == "source"]
        if len(source_vals) != 1:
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

        str_match = STRING_LITERAL_RE.match(source_vals[0])
        if str_match is None:
            calls.append(
                OpenWindowCall(
                    line=line_no,
                    snippet=snippet,
                    args_text=args_raw,
                    explicit_source=None,
                    violation=f"openWindow `source` must be a string literal in lattice, got {source_vals[0]!r}",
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
    """Pin the closed 7-entry LAUNCH_SOURCE_PRIORITY lattice in bootstrap-03-launch-coordinator.js."""
    parsed = _parse_launch_source_priority()
    assert parsed == EXPECTED_LAUNCH_SOURCE_PRIORITY

    coordinator_text = COORDINATOR_PATH.read_text(encoding="utf-8")
    assert "source: resumed.source," in coordinator_text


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
        ("host.openWindow(  /* comment */ );", "bare openWindow()"),
        ("host['openWindow']();", "bare openWindow()"),
        ("host['openWindow']?.();", "bare openWindow()"),
        ('host["openWindow"]();', "bare openWindow()"),
        ("host?.['openWindow']();", "bare openWindow()"),
        ("host.openWindow({});", "missing a single top-level explicit `source`"),
        ("host.openWindow({ auto: true });", "missing a single top-level explicit `source`"),
        ("host.openWindow({ nested: { source: 'tutorial' } });", "missing a single top-level explicit `source`"),
        ("host.openWindow({ source });", "must be a string literal"),
        ("host.openWindow({ source: 'new_user_icebreaker' });", "not in LAUNCH_SOURCE_PRIORITY"),
        ("host.openWindow({ source: 'unknown' });", "not in LAUNCH_SOURCE_PRIORITY"),
        ("host.openWindow(undefined);", "must pass an object literal"),
        ("host.openWindow({ source: 'tutorial' }, extra);", "single object literal"),
        ("host.openWindow({ source: 'tutorial' }, { extra: 1 });", "single object literal"),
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
        ('host.openWindow({ source: "nekopower-ask" });', ["nekopower-ask"]),
        (
            "chatHost.openWindow({\n  source: 'theater',\n  desiredCompactState: 'input'\n});",
            ["theater"],
        ),
        ("host.openWindow({ auto: true, source: 'auto' });", ["auto"]),
        ("function openWindow() { return true; }\nopenWindow();", []),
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
