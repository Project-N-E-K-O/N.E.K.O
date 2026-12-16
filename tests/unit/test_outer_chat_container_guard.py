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
    "static/app/app-proactive.js",
)

# templates/chat.html retains its deferred WEB-PR-4 standalone inline script
# until #4908 merges; guard everything before this marker now and tighten to the
# full template once #4908 lands.
CHAT_HTML_WEB_PR_4_MARKER = "// 独立窗口：窗口级 resize / 折叠"

FORBIDDEN_LEGACY_GET_BY_ID_RE = re.compile(
    r"""getElementById\(\s*['"`](chat-container|chatContainer|chat-content-wrapper|chat-header|toggle-chat-btn)['"`]\s*\)"""
)

GET_SIDEBAR_BY_ID_RE = re.compile(
    r"""getElementById\(\s*['"`]sidebar['"`]\s*\)"""
)

# Explicit shrinking allowlist for getElementById('sidebar') under static/:
# - model_manager pages render a real visible <aside id="sidebar" class="mm-sidebar">
# - model-display.js and wrapup-final-guards.js hold pre-existing defensive hide-only
#   guards outside WEB-PR-2b's 9-file budget.
ALLOWED_SIDEBAR_GET_BY_ID_FILES = frozenset(
    {
        "static/js/model_manager/page-controller.js",
        "static/mmd/mmd-init.js",
        "static/app/app-ui/model-display.js",
        "static/app/app-ui/wrapup-final-guards.js",
    }
)

FORBIDDEN_WEB_PR_2B_PATTERNS = (
    re.compile(r"#chat-container\b"),
    re.compile(r"#chatContainer\b"),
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

_SKIP_STATIC_TOP_DIRS = frozenset({"libs", "locales", "react", "vendor"})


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
        'document.getElementById("chatContainer")',
        "document.getElementById( `toggle-chat-btn` )",
        "document.getElementById('chat-content-wrapper')",
        "document.getElementById('chat-header')",
    ],
)
def test_guard_matcher_rejects_legacy_chat_get_by_id(sample: str) -> None:
    """Verify the regex catches legacy chat DOM lookups across quote styles."""
    assert FORBIDDEN_LEGACY_GET_BY_ID_RE.search(sample) is not None


@pytest.mark.unit
@pytest.mark.frontend_contract
@pytest.mark.parametrize(
    "sample",
    [
        "document.getElementById('react-chat-window-root')",
        "document.getElementById('react-chat-window-shell')",
        "document.getElementById('status')",
        "this.sidebarPauseController.trackPanel(sidePanel);",
    ],
)
def test_guard_matcher_allows_react_chat_and_non_legacy_ids(sample: str) -> None:
    """Verify the guard does not false-positive on React chat or unrelated symbols."""
    assert FORBIDDEN_LEGACY_GET_BY_ID_RE.search(sample) is None
    assert GET_SIDEBAR_BY_ID_RE.search(sample) is None


@pytest.mark.unit
@pytest.mark.frontend_contract
def test_static_and_index_templates_have_zero_legacy_chat_container_get_by_id() -> None:
    """Enforce zero legacy chat-container DOM lookups across static/ and templates."""
    scripts = _iter_static_production_scripts()
    assert len(scripts) >= 100, f"expected >= 100 static JS files, scanned {len(scripts)}"

    violations: list[str] = []
    sidebar_hits: list[str] = []

    for script_path in scripts:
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
    marker_idx = chat_html.find(CHAT_HTML_WEB_PR_4_MARKER)
    assert marker_idx > 0, "templates/chat.html WEB-PR-4 marker missing"
    chat_pre_marker = chat_html[:marker_idx]
    chat_match = FORBIDDEN_LEGACY_GET_BY_ID_RE.search(chat_pre_marker)
    if chat_match:
        violations.append(f"templates/chat.html (pre-marker): {chat_match.group(0)}")
    if GET_SIDEBAR_BY_ID_RE.search(chat_pre_marker):
        sidebar_hits.append("templates/chat.html (pre-marker)")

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
