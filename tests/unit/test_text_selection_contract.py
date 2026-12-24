"""Static contract guards for desktop default non-selectable UI chrome.

Ensures:
1. Every full HTML document template under `templates/` loads a root (`html` or
   `body`) `user-select: none` baseline via its linked stylesheets, recursive
   CSS `@import` chain, or inline `<style>` blocks.
2. All shared foundation stylesheets (`static/css/neko-ui.css`,
   `static/css/base.css`, `frontend/plugin-manager/src/assets/base.css`) keep
   zero-specificity `:where(html, body)` defaults and universal allowlists for
   editable controls, code/mono text, and explicit `.nk-selectable` opt-ins.
3. High-value readable/copyable business surfaces (chat bubbles, memory
   browser content, common dialog bodies, toasts, storage paths, license text,
   plugin-manager logs/outputs/markdown/knowledge entries) keep explicit
   `user-select: text` (or `all`) declarations.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.chat_styles import CHAT_STYLES, read_chat_styles

pytestmark = pytest.mark.frontend_contract

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES_DIR = ROOT / "templates"

CSS_COMMENT_RE = re.compile(r"/\*[\s\S]*?\*/")
STYLE_TAG_RE = re.compile(r"<style\b[^>]*>([\s\S]*?)</style>", re.IGNORECASE)
LINK_TAG_RE = re.compile(r"<link\b[^>]*>", re.IGNORECASE)
HREF_ATTR_RE = re.compile(r"""href\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
REL_STYLESHEET_RE = re.compile(r"""rel\s*=\s*["'][^"']*\bstylesheet\b[^"']*["']""", re.IGNORECASE)
CSS_IMPORT_RE = re.compile(r"""@import\s+(?:url\(\s*)?["']([^"']+)["']\s*\)?[^;]*;""", re.IGNORECASE)
DECL_RE = re.compile(r"([a-z-]+)\s*:\s*([^;]+)", re.IGNORECASE)
DOC_ROOT_TAG_RE = re.compile(r"<(?:html|body)(?=[\s/>])", re.IGNORECASE)
DOC_PREAMBLE_TAG_RE = re.compile(r"<!doctype\b|<head(?=[\s/>])", re.IGNORECASE)


def _classify_template_html(raw: str) -> str:
    """Classify an HTML template as 'full', 'partial', or 'malformed_partial'."""
    if DOC_ROOT_TAG_RE.search(raw):
        return "full"
    if DOC_PREAMBLE_TAG_RE.search(raw):
        return "malformed_partial"
    return "partial"


def _strip_css_comments(css: str) -> str:
    return CSS_COMMENT_RE.sub("", css)


def _extract_css_rules(css: str, *, include_conditional: bool = True) -> list[tuple[str, dict[str, str]]]:
    """Parse top-level and at-rule-nested CSS selector blocks into (selector, declarations).

    When `include_conditional` is False, rules nested under conditional at-rules
    such as `@media`, `@supports`, `@container`, or `@scope` are skipped so
    print-only or viewport-scoped declarations cannot satisfy default baselines.
    """
    cleaned = _strip_css_comments(css)
    rules: list[tuple[str, dict[str, str]]] = []

    def walk(segment: str) -> None:
        i = 0
        length = len(segment)
        while i < length:
            while i < length and segment[i].isspace():
                i += 1
            if i >= length:
                break
            start = i
            while i < length and segment[i] not in "{;":
                i += 1
            if i >= length:
                break
            if segment[i] == ";":
                i += 1
                continue
            prelude = " ".join(segment[start:i].split())
            depth = 1
            body_start = i + 1
            i += 1
            while i < length and depth > 0:
                ch = segment[i]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                i += 1
            body = segment[body_start : i - 1]
            if prelude.startswith("@"):
                lowered = prelude.lower()
                if lowered.startswith("@layer"):
                    walk(body)
                elif include_conditional and lowered.startswith(("@media", "@supports", "@container", "@scope")):
                    walk(body)
                continue
            decls: dict[str, str] = {}
            for prop, val in DECL_RE.findall(body):
                decls[prop.strip().lower()] = " ".join(val.strip().lower().split())
            if prelude and decls:
                rules.append((prelude, decls))

    walk(cleaned)
    return rules


def _split_top_level_selectors(selector_list: str) -> list[str]:
    """Split a CSS selector list by top-level commas, respecting parentheses and brackets."""
    parts: list[str] = []
    buf: list[str] = []
    paren = 0
    bracket = 0
    for ch in selector_list:
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket = max(0, bracket - 1)
        if ch == "," and paren == 0 and bracket == 0:
            item = " ".join("".join(buf).split())
            if item:
                parts.append(item)
            buf = []
        else:
            buf.append(ch)
    tail = " ".join("".join(buf).split())
    if tail:
        parts.append(tail)
    return parts


def _is_root_html_or_body_selector(selector: str) -> bool:
    """Return True if a single selector targets `html` or `body` directly (not descendants)."""
    normalized = " ".join(selector.split())
    for wrapper in (":where(", ":is("):
        if normalized.startswith(wrapper) and normalized.endswith(")"):
            inner = normalized[len(wrapper) : -1]
            inner_parts = _split_top_level_selectors(inner)
            return any(_is_root_html_or_body_selector(p) for p in inner_parts)
    if re.search(r"[\s>+~]", normalized):
        return False
    return bool(re.match(r"^(?:html|body)(?:[.#:\[].*)?$", normalized, re.IGNORECASE))


def _has_root_user_select_none(css_chunks: list[str]) -> bool:
    for css in css_chunks:
        for selector_list, decls in _extract_css_rules(css, include_conditional=False):
            val = decls.get("user-select", "")
            if not val.startswith("none"):
                continue
            if any(_is_root_html_or_body_selector(sel) for sel in _split_top_level_selectors(selector_list)):
                return True
    return False


def _resolve_static_css_href(href: str) -> Path | None:
    clean = href.split("?", 1)[0].split("#", 1)[0].strip()
    if "{{" in clean or "}}" in clean:
        clean = re.sub(r"\{\{[^}]*\}\}", "", clean).strip()
    if clean.startswith("/static/"):
        return ROOT / clean.lstrip("/")
    if clean.startswith("static/"):
        return ROOT / clean
    return None


def _load_css_with_imports(css_path: Path, seen: set[Path]) -> list[str]:
    resolved = css_path.resolve()
    if resolved in seen or not resolved.exists():
        return []
    seen.add(resolved)
    text = resolved.read_text(encoding="utf-8")
    chunks: list[str] = []
    for imp in CSS_IMPORT_RE.findall(_strip_css_comments(text)):
        if imp.startswith(("http://", "https://", "//")):
            continue
        target = _resolve_static_css_href(imp) if imp.startswith("/static/") else (resolved.parent / imp)
        if target is not None:
            chunks.extend(_load_css_with_imports(target, seen))
    chunks.append(text)
    return chunks


def _collect_template_css_chunks(template_path: Path) -> list[str]:
    html = template_path.read_text(encoding="utf-8")
    chunks: list[str] = []
    seen: set[Path] = set()
    for tag in LINK_TAG_RE.findall(html):
        if not REL_STYLESHEET_RE.search(tag):
            continue
        match = HREF_ATTR_RE.search(tag)
        if not match:
            continue
        css_path = _resolve_static_css_href(match.group(1))
        if css_path is not None:
            chunks.extend(_load_css_with_imports(css_path, seen))
    for inline_css in STYLE_TAG_RE.findall(html):
        chunks.append(inline_css)
    return chunks


def _extract_vue_style_blocks(vue_path: Path) -> str:
    text = vue_path.read_text(encoding="utf-8")
    return "\n".join(STYLE_TAG_RE.findall(text))


def _find_selector_user_select_values(css: str, target_selector: str) -> list[str]:
    target_norm = " ".join(target_selector.split())
    values: list[str] = []
    for selector_list, decls in _extract_css_rules(css):
        if "user-select" not in decls:
            continue
        parts = _split_top_level_selectors(selector_list)
        if any(" ".join(part.split()) == target_norm for part in parts):
            values.append(decls["user-select"])
    return values


def test_css_rule_parser_ignores_commented_out_rules_and_parses_nested_at_rules() -> None:
    sample = """
    /* body { user-select: none; } */
    .ignored-title { color: red; }
    @media screen {
      .nested-copy { user-select: text; }
    }
    """
    assert not _has_root_user_select_none([sample])
    assert _find_selector_user_select_values(sample, ".nested-copy") == ["text"]
    assert _has_root_user_select_none([":where(html, body) { user-select: none; }"])
    assert _has_root_user_select_none(["@layer base { body { user-select: none; } }"])
    assert not _has_root_user_select_none(["body .child-only { user-select: none; }"])
    assert not _has_root_user_select_none(["@media print { body { user-select: none; } }"])
    assert not _has_root_user_select_none(["@media (max-width: 600px) { html, body { user-select: none; } }"])
    assert _classify_template_html("<header><nav>Title</nav></header>") == "partial"
    assert _classify_template_html("<head><link rel='stylesheet' href='/static/css/base.css'></head>") == "malformed_partial"
    assert _classify_template_html("<!doctype html><div>missing root</div>") == "malformed_partial"
    assert _classify_template_html("<html><body>ok</body></html>") == "full"


def test_every_full_html_template_loads_root_user_select_none_baseline() -> None:
    all_templates = sorted(TEMPLATES_DIR.rglob("*.html"))
    assert len(all_templates) >= 35, f"Expected >= 35 templates under templates/, found {len(all_templates)}"

    malformed_partials: list[str] = []
    full_docs: list[Path] = []
    missing_baseline: list[str] = []

    for tpl in all_templates:
        rel = tpl.relative_to(TEMPLATES_DIR).as_posix()
        raw = tpl.read_text(encoding="utf-8")
        kind = _classify_template_html(raw)
        if kind == "partial":
            continue
        if kind == "malformed_partial":
            malformed_partials.append(rel)
            continue
        full_docs.append(tpl)
        chunks = _collect_template_css_chunks(tpl)
        if not _has_root_user_select_none(chunks):
            missing_baseline.append(rel)

    assert len(full_docs) >= 30, f"Expected >= 30 full document templates, scanned {len(full_docs)}"
    assert malformed_partials == [], (
        f"Templates with <!doctype> or <head> but missing <html>/<body> cannot be skipped as partials: {malformed_partials}"
    )
    assert missing_baseline == [], (
        "Templates missing root html/body `user-select: none` baseline: " + ", ".join(missing_baseline)
    )


@pytest.mark.parametrize(
    ("rel_path", "extra_allowlist_tokens"),
    [
        (
            "static/css/neko-ui.css",
            [".modal-dialog:not(.visit-persona) > .modal-body", ".modal-body-markdown", ".modal-note"],
        ),
        (
            "static/css/base.css",
            [".modal-dialog:not(.visit-persona) > .modal-body", ".modal-body-markdown", ".modal-note"],
        ),
        (
            "frontend/plugin-manager/src/assets/base.css",
            [
                ".kn-mono",
                ".markdown-body",
                '[role="alert"]',
                ".el-message__content",
                ".el-message-box__message",
                ".el-alert__title",
                ".el-alert__description",
            ],
        ),
    ],
)
def test_shared_foundation_stylesheets_declare_default_none_and_core_allowlist(
    rel_path: str, extra_allowlist_tokens: list[str]
) -> None:
    css = (ROOT / rel_path).read_text(encoding="utf-8")
    rules = _extract_css_rules(css)

    root_none_rules = [
        decls
        for sel, decls in rules
        if sel == ":where(html, body)"
        and decls.get("user-select") == "none"
        and decls.get("-webkit-user-select") == "none"
    ]
    assert root_none_rules, f"{rel_path} must declare zero-specificity `:where(html, body)` user-select: none"

    allowlist_selectors: set[str] = set()
    for sel_list, decls in rules:
        if decls.get("user-select") != "text" or decls.get("-webkit-user-select") != "text":
            continue
        for sel in _split_top_level_selectors(sel_list):
            if sel.startswith(":where(") and sel.endswith(")"):
                for inner in _split_top_level_selectors(sel[len(":where(") : -1]):
                    allowlist_selectors.add(" ".join(inner.split()))
            else:
                allowlist_selectors.add(" ".join(sel.split()))

    required_core = [
        "input",
        "textarea",
        '[contenteditable]:not([contenteditable="false"])',
        "pre",
        "code",
        "kbd",
        "samp",
        ".nk-mono",
        ".nk-selectable",
    ]
    missing = [token for token in [*required_core, *extra_allowlist_tokens] if token not in allowlist_selectors]
    assert missing == [], f"{rel_path} missing selectable allowlist selectors: {missing}"


@pytest.mark.parametrize(
    ("rel_path", "selector", "expected_value"),
    [
        ("static/css/neko-ui.css", ".nk-selectable", "text"),
        ("frontend/react-neko-chat/src/styles.css", ".message-bubble", "text"),
        ("frontend/react-neko-chat/src/styles.css", ".system-chip .message-block-text", "text"),
        ("frontend/react-neko-chat/src/styles.css", ".system-chip .message-block-markdown", "text"),
        ("frontend/react-neko-chat/src/styles.css", ".compact-export-history-bubble", "text"),
        ("frontend/react-neko-chat/src/styles.css", '.compact-chat-speech[data-speech-expanded="true"] .compact-chat-speech-wrap', "text"),
        ("static/css/neko-notices.css", "#status-toast-text", "text"),
        ("static/css/neko-notices.css", ".prominent-notice-body", "text"),
        ("static/css/minimized-chat-message.css", ".neko-minimized-message-frame .neko-minimized-message-copy", "text"),
        ("static/css/memory_browser_sheet.css", ".memory-visit-notes li", "text"),
        ("static/css/memory_browser_sheet.css", ".memory-visit-facts", "text"),
        ("static/css/memory_browser_sheet.css", ".memory-visit-line-body", "text"),
        ("static/css/memory_browser_sheet.css", ".memory-habitual-excerpt", "text"),
        ("static/css/memory_browser_recent.css", ".chat-bubble", "text"),
        ("static/css/memory_browser_recent.css", ".recent-note-text", "text"),
        ("static/css/memory_browser_history.css", ".history-text", "text"),
        ("static/css/memory_browser_history.css", ".history-status-error", "text"),
        ("static/css/memory_browser_imprint.css", ".imprint-letter-text", "text"),
        ("static/css/memory_browser_imprint.css", ".imprint-timeline-text", "text"),
        ("static/css/memory_browser_profile.css", ".profile-row-text", "text"),
        ("static/css/memory_browser_profile.css", ".profile-ask-text", "text"),
        ("static/css/memory_browser_panels.css", ".storage-location-mini-value", "text"),
        ("static/css/memory_browser_panels.css", ".memory-card-fact-text", "text"),
        ("static/css/memory_browser_panels.css", ".lineage-words", "text"),
        ("static/css/memory_browser_panels.css", ".lineage-memory", "text"),
        ("static/css/storage-location.css", ".storage-location-path", "text"),
        ("static/css/storage-location.css", ".storage-location-error-text", "text"),
        ("static/css/emote_maker.css", ".builtin-license-text", "text"),
        ("static/css/theater_selector.css", ".theater-transcript-modal #theater-modal-body", "text"),
        ("static/css/character_card_manager.css", ".ccm-readonly-box", "text"),
        ("static/css/voice_clone.css", ".container-content .result", "text"),
        ("static/css/voice_clone.css", ".voice-id", "text"),
        ("static/css/voice_clone.css", ".silence-md5", "text"),
        ("static/css/voice_clone.css", ".remote-voice-id", "text"),
        ("frontend/plugin-manager/src/views/CommissionDetail.vue", ".markdown-body", "text"),
        ("frontend/plugin-manager/src/views/CommissionDetail.vue", ".overview-reason", "text"),
        ("frontend/plugin-manager/src/views/CommissionDetail.vue", ".meta-grid dd", "text"),
        ("frontend/plugin-manager/src/views/CommissionDetail.vue", ".side-answer .text", "text"),
        ("frontend/plugin-manager/src/views/CommissionDetail.vue", ".file-chip", "text"),
        ("frontend/plugin-manager/src/views/CommissionDetail.vue", ".trace-summary", "text"),
        ("frontend/plugin-manager/src/views/CommissionDetail.vue", ".diff-lines", "text"),
        ("frontend/plugin-manager/src/views/CommissionDetail.vue", ".artifact-name", "text"),
        ("frontend/plugin-manager/src/views/CommissionDetail.vue", ".artifact-caption", "text"),
        ("frontend/plugin-manager/src/views/ModelApi.vue", ".slot-model", "text"),
        ("frontend/plugin-manager/src/views/ModelApi.vue", ".endpoint", "text"),
        ("frontend/plugin-manager/src/views/ModelApi.vue", ".cell-mono", "text"),
        ("frontend/plugin-manager/src/views/ModelApi.vue", ".request-id", "text"),
        ("frontend/plugin-manager/src/components/power/PlacesTab.vue", ".item-path", "text"),
        ("frontend/plugin-manager/src/components/power/PlacesTab.vue", ".path", "text"),
        ("frontend/plugin-manager/src/components/power/PlacesTab.vue", ".confirm-list__path", "text"),
        ("frontend/plugin-manager/src/components/power/RuntimeTab.vue", ".facts dd", "text"),
        ("frontend/plugin-manager/src/agency/kindpage/KindPage.vue", ".kpage__where dd", "text"),
        ("frontend/plugin-manager/src/components/plugin/PluginDependencyDialog.vue", ".dependency-table :deep(td.dependency-col--mono .cell)", "text"),
        ("frontend/plugin-manager/src/components/runs/RunOutputReader.vue", ".json-line__tokens", "text"),
        ("frontend/plugin-manager/src/components/runs/RunOutputReader.vue", ".output-text", "text"),
        ("frontend/plugin-manager/src/components/runs/RunOutputReader.vue", ".output-link", "text"),
        ("frontend/plugin-manager/src/components/runs/RunOutput.vue", ".output-feedback__text", "text"),
        ("frontend/plugin-manager/src/components/knowledge/KnowledgeEntryDrawer.vue", ".entry-part__text", "text"),
        ("frontend/plugin-manager/src/components/knowledge/KnowledgeEntryDrawer.vue", ".entry-word", "text"),
        ("frontend/plugin-manager/src/components/knowledge/KnowledgeEntryDrawer.vue", ".entry-facts dd", "text"),
        ("frontend/plugin-manager/src/components/plugin/MarketPluginDrawer.vue", ".market-plugin-detail__readme", "text"),
        ("frontend/plugin-manager/src/components/plugin/MarketPluginDrawer.vue", ".market-plugin-detail__version p", "text"),
        ("frontend/plugin-manager/src/components/plugin/MarketPluginDrawer.vue", ".market-plugin-detail__load-error", "text"),
        ("frontend/plugin-manager/src/components/plugin/MarketConversationThread.vue", ".market-message__content p", "text"),
        ("frontend/plugin-manager/src/views/MarketFeedback.vue", ".feedback-item-body p", "text"),
        ("frontend/plugin-manager/src/views/PluginDiagnose.vue", ".diagnose__facts dd", "text"),
        ("frontend/plugin-manager/src/components/logs/LogViewer.vue", ".log-item", "text"),
        ("frontend/plugin-manager/src/components/logs/LogViewer.vue", ".log-message", "text"),
        ("frontend/plugin-manager/src/components/power/space/TranscriptPane.vue", ".text", "text"),
        ("frontend/plugin-manager/src/components/power/space/PreferencesPane.vue", ".pref-row__text", "text"),
        ("frontend/plugin-manager/src/components/runs/RunDetail.vue", ".run-summary h2", "text"),
        ("frontend/plugin-manager/src/components/runs/RunDetail.vue", ".run-summary__plugin", "text"),
        ("frontend/plugin-manager/src/components/runs/RunDetail.vue", ".run-facts dd", "text"),
        ("frontend/plugin-manager/src/components/runs/RunDetail.vue", ".run-metadata__kv dd", "text"),
        ("frontend/plugin-manager/src/components/runs/RunDetail.vue", ".run-error p", "text"),
        ("frontend/plugin-manager/src/components/authoring/AuthoringPublishGuide.vue", ".authoring-guide__summary", "text"),
        ("frontend/plugin-manager/src/components/authoring/AuthoringPublishGuide.vue", ".authoring-guide__section p", "text"),
        ("frontend/plugin-manager/src/components/plugin/PackageResultPanel.vue", ".summary-warning", "text"),
    ],
)
def test_business_copyable_regions_retain_explicit_user_select_text(
    rel_path: str, selector: str, expected_value: str
) -> None:
    path = ROOT / rel_path
    if path == CHAT_STYLES:
        css = read_chat_styles()
    elif path.suffix == ".vue":
        css = _extract_vue_style_blocks(path)
    else:
        css = path.read_text(encoding="utf-8")
    values = _find_selector_user_select_values(css, selector)
    assert any(val.startswith(expected_value) for val in values), (
        f"{rel_path}: selector `{selector}` must declare `user-select: {expected_value}`, found {values!r}"
    )


def test_expanded_compact_speech_line_disables_pointer_events() -> None:
    css = read_chat_styles()
    required_targets = (
        '.compact-chat-speech[data-speech-expanded="true"] .compact-chat-speech-line',
        '.compact-chat-speech[data-speech-expanded="true"] .compact-chat-speech-line *',
        ".compact-chat-speech-dots",
        ".compact-chat-speech-dots *",
    )
    rules = _extract_css_rules(css, include_conditional=False)
    for target in required_targets:
        found = any(
            target in _split_top_level_selectors(selector_list)
            and decls.get("pointer-events", "") == "none !important"
            for selector_list, decls in rules
        )
        assert found, (
            f"{target} must set `pointer-events: none !important` so it beats "
            "index.css surface hit-testing rules during expanded speech selection"
        )


def test_isolated_game_templates_preserve_status_and_troubleshooting_copy() -> None:
    wt_css = (ROOT / "static/game/games/watch-together/watch-together.css").read_text(encoding="utf-8")
    wt_allowlist: set[str] = set()
    for selector_list, decls in _extract_css_rules(wt_css, include_conditional=False):
        if not decls.get("user-select", "").startswith("text"):
            continue
        for sel in _split_top_level_selectors(selector_list):
            if sel.startswith(":where(") and sel.endswith(")"):
                wt_allowlist.update(_split_top_level_selectors(sel[7:-1]))
            else:
                wt_allowlist.add(sel)
    for required in ('[role="status"]', '[role="alert"]', "#warnings", "#watches", "#usage"):
        assert required in wt_allowlist, f"watch-together.css allowlist missing {required}, got {sorted(wt_allowlist)}"

    dg_html = (ROOT / "templates/drawing_guess.html").read_text(encoding="utf-8")
    assert re.search(
        r"""<strong\b[^>]*\bid=["']session-id["'][^>]*\bclass=["'][^"']*\bnk-selectable\b""",
        dg_html,
    ), "templates/drawing_guess.html #session-id must carry nk-selectable for troubleshooting copy"
