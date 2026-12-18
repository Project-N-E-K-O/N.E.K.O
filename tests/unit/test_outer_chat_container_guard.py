"""Static anti-regression guard for WEB-PR-2b outer legacy chat-container cleanup."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

WEB_PR_2B_FILES = (
    "static/common_ui.js",
    "static/jukebox/music_ui.js",
    "static/jukebox/jukebox/shell.js",
    "static/live2d/live2d-ui-buttons.js",
    "static/pngtuber-core.js",
    "static/avatar/avatar-drop-intake.js",
    "static/tutorial/yui-guide/director/chat-performance.js",
    "static/tutorial/yui-guide/director/director-core.js",
    "frontend/app-shell/src/features/app-proactive.js",
)

# templates/chat.html retains its deferred WEB-PR-4 standalone inline script
# until #4908 merges; when the marker is present, guard everything before it,
# and once #4908 removes the marker, automatically tighten to the full template.
CHAT_HTML_WEB_PR_4_MARKER = "// 独立窗口：窗口级 resize / 折叠"


def _get_chat_html_guard_scope(chat_html: str) -> str:
    """Return the guarded slice of chat.html, auto-tightening after WEB-PR-4."""
    marker_idx = chat_html.find(CHAT_HTML_WEB_PR_4_MARKER)
    return chat_html[:marker_idx] if marker_idx >= 0 else chat_html

FORBIDDEN_LEGACY_GET_BY_ID_RE = re.compile(
    r"""getElementById\s*\(\s*['"`](chat-container|chatContainer|chat-content-wrapper|chat-header|toggle-chat-btn)['"`]\s*\)"""
)

GET_SIDEBAR_BY_ID_RE = re.compile(
    r"""getElementById\s*\(\s*['"`]sidebar['"`]\s*\)"""
)

# Explicit shrinking allowlist for getElementById('sidebar') under static/ and frontend/app-shell/src/:
# - model_manager pages render a real visible <aside id="sidebar" class="mm-sidebar">
# - model-display.ts and wrapup-final-guards.ts hold pre-existing defensive hide-only
#   guards outside WEB-PR-2b's 9-file budget.
ALLOWED_SIDEBAR_GET_BY_ID_FILES = frozenset(
    {
        "static/js/model_manager/page-controller.js",
        "static/mmd/mmd-init.js",
        "frontend/app-shell/src/ui/model-display.ts",
        "frontend/app-shell/src/ui/wrapup-final-guards.ts",
    }
)

FORBIDDEN_WEB_PR_2B_PATTERNS = (
    re.compile(r"#chat-container\b"),
    re.compile(r"#chatContainer\b"),
    re.compile(r"#chat-content-wrapper\b"),
    re.compile(r"#chat-header\b"),
    re.compile(r"#toggle-chat-btn\b"),
    re.compile(r"""['"`]chat-container['"`]"""),
    re.compile(r"""['"`]chatContainer['"`]"""),
    re.compile(r"""['"`]chat-content-wrapper['"`]"""),
    re.compile(r"""['"`]chat-header['"`]"""),
    re.compile(r"""['"`]toggle-chat-btn['"`]"""),
    re.compile(r"#text-input-area\b"),
    re.compile(r"""['"`]text-input-area['"`]"""),
    re.compile(r"#textInputBox\b"),
    re.compile(r"""['"`]textInputBox['"`]"""),
    re.compile(r"#screenshot-thumbnail-container\b"),
    re.compile(r"#screenshots-list\b"),
    GET_SIDEBAR_BY_ID_RE,
    re.compile(r"\b_createLegacyImageBubble\b"),
)

_SKIP_STATIC_TOP_DIRS = frozenset({"dist", "libs", "locales", "react", "vendor"})


def _iter_app_shell_production_sources() -> list[Path]:
    """Return all non-test TS/JS production files under frontend/app-shell/src/."""
    src_root = REPO_ROOT / "frontend" / "app-shell" / "src"
    if not src_root.exists():
        return []
    paths: list[Path] = []
    for path in sorted(src_root.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix not in {".ts", ".tsx", ".js", ".mjs", ".cjs"}:
            continue
        if ".test." in path.name:
            continue
        paths.append(path)
    return paths


def _iter_static_production_scripts() -> list[Path]:
    """Return all non-test JS/MJS/CJS production files under static/."""
    static_root = REPO_ROOT / "static"
    paths: list[Path] = []
    for path in sorted(static_root.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(REPO_ROOT).parts
        if len(rel_parts) >= 2 and rel_parts[1] in _SKIP_STATIC_TOP_DIRS:
            continue
        if path.suffix not in {".js", ".mjs", ".cjs"}:
            continue
        name = path.name
        if (
            ".test." in name
            or name.endswith("-test-parts.cjs")
            or name.endswith("-test-utils.cjs")
        ):
            continue
        paths.append(path)
    return paths


@pytest.mark.unit
@pytest.mark.frontend_contract
@pytest.mark.parametrize(
    "sample",
    [
        "document.getElementById('chat-container')",
        "document.getElementById ('chat-container')",
        'document.getElementById\n("chatContainer")',
        "document.getElementById( `toggle-chat-btn` )",
        "document.getElementById('chat-content-wrapper')",
        "document.getElementById('chat-header')",
    ],
)
def test_guard_matcher_rejects_legacy_chat_get_by_id(sample: str) -> None:
    """Verify the regex catches legacy chat DOM lookups across quote and whitespace styles."""
    assert FORBIDDEN_LEGACY_GET_BY_ID_RE.search(sample) is not None


@pytest.mark.unit
@pytest.mark.frontend_contract
@pytest.mark.parametrize(
    "sample",
    [
        "document.getElementById('sidebar')",
        "document.getElementById ('sidebar')",
        'document.getElementById\n("sidebar")',
    ],
)
def test_guard_matcher_rejects_sidebar_get_by_id_variants(sample: str) -> None:
    """Verify sidebar allowlist matcher handles whitespace before opening parenthesis."""
    assert GET_SIDEBAR_BY_ID_RE.search(sample) is not None


@pytest.mark.unit
@pytest.mark.frontend_contract
@pytest.mark.parametrize(
    "sample",
    [
        "document.querySelector('#chat-content-wrapper')",
        "document.querySelector('#chat-header')",
        "document.querySelector('#toggle-chat-btn')",
    ],
)
def test_nine_file_guard_rejects_legacy_css_selector_forms(sample: str) -> None:
    """Verify 9-file guard rejects CSS #id selectors for removed chat elements."""
    assert any(pattern.search(sample) is not None for pattern in FORBIDDEN_WEB_PR_2B_PATTERNS)


@pytest.mark.unit
@pytest.mark.frontend_contract
@pytest.mark.parametrize(
    "sample",
    [
        "document.getElementById('react-chat-window-root')",
        "document.getElementById('react-chat-window-shell')",
        "document.getElementById('status')",
        "this.sidebarPauseController.trackPanel(sidePanel);",
        "document.querySelector('#react-chat-window-root .composer-input')",
    ],
)
def test_guard_matcher_allows_react_chat_and_non_legacy_ids(sample: str) -> None:
    """Verify the guard does not false-positive on React chat or unrelated symbols."""
    assert FORBIDDEN_LEGACY_GET_BY_ID_RE.search(sample) is None
    assert GET_SIDEBAR_BY_ID_RE.search(sample) is None
    assert not any(pattern.search(sample) is not None for pattern in FORBIDDEN_WEB_PR_2B_PATTERNS)


@pytest.mark.unit
@pytest.mark.frontend_contract
def test_chat_html_guard_scope_auto_tightens_when_marker_removed() -> None:
    """Verify chat.html guard scans pre-marker before #4908 and full file after."""
    pre_marker = (
        f"<div>ok</div>\n{CHAT_HTML_WEB_PR_4_MARKER}\n"
        "var box = document.getElementById('chat-container');"
    )
    assert FORBIDDEN_LEGACY_GET_BY_ID_RE.search(_get_chat_html_guard_scope(pre_marker)) is None

    post_web_pr_4 = "<div>ok</div>\nvar box = document.getElementById('chat-container');"
    assert FORBIDDEN_LEGACY_GET_BY_ID_RE.search(_get_chat_html_guard_scope(post_web_pr_4)) is not None


@pytest.mark.unit
@pytest.mark.frontend_contract
def test_static_and_index_templates_have_zero_legacy_chat_container_get_by_id() -> None:
    """Enforce zero legacy chat-container DOM lookups across static/ and templates."""
    scripts = _iter_static_production_scripts()
    assert len(scripts) >= 100, f"expected >= 100 static JS files, scanned {len(scripts)}"
    app_shell_sources = _iter_app_shell_production_sources()
    assert app_shell_sources, "expected non-empty frontend/app-shell/src production sources"

    violations: list[str] = []
    sidebar_hits: list[str] = []

    for script_path in [*scripts, *app_shell_sources]:
        rel = script_path.relative_to(REPO_ROOT).as_posix()
        text = script_path.read_text(encoding="utf-8")
        match = FORBIDDEN_LEGACY_GET_BY_ID_RE.search(text)
        if match:
            violations.append(f"{rel}: {match.group(0)}")
        if GET_SIDEBAR_BY_ID_RE.search(text):
            sidebar_hits.append(rel)

    index_html = (REPO_ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    index_match = FORBIDDEN_LEGACY_GET_BY_ID_RE.search(index_html)
    if index_match:
        violations.append(f"templates/index.html: {index_match.group(0)}")
    if GET_SIDEBAR_BY_ID_RE.search(index_html):
        sidebar_hits.append("templates/index.html")

    chat_html = (REPO_ROOT / "templates" / "chat.html").read_text(encoding="utf-8")
    chat_scope = _get_chat_html_guard_scope(chat_html)
    chat_match = FORBIDDEN_LEGACY_GET_BY_ID_RE.search(chat_scope)
    if chat_match:
        violations.append(f"templates/chat.html: {chat_match.group(0)}")
    if GET_SIDEBAR_BY_ID_RE.search(chat_scope):
        sidebar_hits.append("templates/chat.html")

    assert violations == [], "Found forbidden legacy chat DOM lookups:\n" + "\n".join(violations)

    unexpected_sidebar = [rel for rel in sidebar_hits if rel not in ALLOWED_SIDEBAR_GET_BY_ID_FILES]
    assert unexpected_sidebar == [], (
        "Found unexpected getElementById('sidebar') outside allowlist:\n"
        + "\n".join(unexpected_sidebar)
    )


@pytest.mark.unit
@pytest.mark.frontend_contract
def test_web_pr_2b_cleaned_files_forbid_all_legacy_chat_dom_references() -> None:
    """Enforce zero residual legacy chat-container/sidebar references in all 9 cleaned files."""
    for rel in WEB_PR_2B_FILES:
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        for pattern in FORBIDDEN_WEB_PR_2B_PATTERNS:
            match = pattern.search(text)
            assert match is None, (
                f"{rel} must not contain legacy DOM pattern {pattern.pattern!r} "
                f"(matched: {match.group(0)!r})"
            )
