"""Static contracts for the restyled full-form composer.

The full chat surface keeps its structure and behaviour; only the composer
area is restyled with the shared design-language variables. These checks keep
the restyle scoped, variable-driven and image-free.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.chat_styles import read_chat_styles

ROOT = Path(__file__).resolve().parents[2]
FULL_SURFACE_PATH = ROOT / "frontend" / "react-neko-chat" / "src" / "FullChatSurface.tsx"
AUDIO_COMPOSER_PATH = ROOT / "frontend" / "react-neko-chat" / "src" / "composer" / "AudioMessageComposer.tsx"
ICONS_PATH = ROOT / "static" / "avatar" / "avatar-ui-icons.js"
CHAT_TEMPLATE_PATH = ROOT / "templates" / "chat.html"

BLOCK_START = "===== full 形态输入区：晴窗 / 星辉（开始） ====="
BLOCK_END = "/* ===== full 形态输入区：晴窗 / 星辉（结束） ===== */"
FULL_SCOPES = (
    ":root footer.composer-panel.chat-surface-mode-full",
    "#react-chat-window-shell footer.composer-panel.chat-surface-mode-full",
)

# Tool buttons in the live full composer: (class suffix, NekoIcon name).
FULL_TOOL_BUTTONS = (
    ("image", "image-add"),
    ("screenshot", "screenshot"),
    ("choices", "choices"),
    ("translate", "translate"),
    ("music", "music"),
    ("props", "props"),
)


def _full_block() -> str:
    source = read_chat_styles()
    assert source.count(BLOCK_START) == 1
    assert source.count(BLOCK_END) == 1
    block = source.split(BLOCK_START, 1)[1].split(BLOCK_END, 1)[0]
    # Drop the header comment: rules start after its closing marker.
    return block.split("*/", 1)[1]


def _strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


def _rules(css: str) -> list[tuple[str, str]]:
    """Return (selector, body) pairs, descending into @media blocks."""
    css = _strip_comments(css)
    rules: list[tuple[str, str]] = []
    for media_body in re.findall(r"@media[^{]*\{((?:[^{}]*\{[^{}]*\})*)\s*\}", css):
        rules.extend(_rules(media_body))
    css = re.sub(r"@media[^{]*\{(?:[^{}]*\{[^{}]*\})*\s*\}", "", css)
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        rules.append((" ".join(selector.split()), body))
    return rules


def _top_level_selectors(selector: str) -> list[str]:
    """Split a selector list on commas that are not inside :is()/:not()/:has()."""
    parts: list[str] = []
    depth = 0
    current = ""
    for char in selector:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if char == "," and depth == 0:
            parts.append(current.strip())
            current = ""
            continue
        current += char
    parts.append(current.strip())
    return parts


def _live_full_surface_source() -> str:
    """Return FullChatSurface source (only the full surface lives in this file)."""
    source = FULL_SURFACE_PATH.read_text(encoding="utf-8")
    assert "isCompactSurface" not in source
    return source


def test_full_composer_rules_stay_inside_the_full_footer_scope() -> None:
    rules = _rules(_full_block())
    assert len(rules) > 40
    for selector, _ in rules:
        for part in _top_level_selectors(selector):
            assert part.startswith(FULL_SCOPES), f"rule escapes the full composer scope: {part}"


def test_full_composer_rules_use_design_variables_not_literal_colors() -> None:
    rules = _rules(_full_block())
    for selector, body in rules:
        assert "data-theme" not in selector, f"no per-theme selector in the full composer: {selector}"
        for declaration in filter(None, (item.strip() for item in body.split(";"))):
            name, _, value = declaration.partition(":")
            name = name.strip()
            # mask 里的 #000 只表示「不透明」，不是颜色
            if name in {"mask-image", "-webkit-mask-image"}:
                continue
            assert not re.search(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", value), (
                f"literal colour in full composer: {selector} {{ {declaration} }}"
            )


def test_full_composer_keeps_theme_package_priority() -> None:
    block = _strip_comments(_full_block())
    for expected in (
        "var(--chat-theme-composer-fill, color-mix(in srgb, var(--nk-surface-sunken)",
        "var(--chat-theme-composer-edge, var(--nk-line))",
        "var(--nts-input-text, var(--nk-ink))",
        "var(--nts-input-placeholder, var(--nk-ink-3))",
        "var(--nts-button-bg, transparent)",
        "var(--nts-button-text, var(--nk-icon))",
        "var(--nts-button-hover-bg, var(--nk-primary-soft))",
        "var(--nts-popover-bg, var(--nk-glass-sky))",
        "var(--nts-send-bg, var(--nk-lit))",
        "var(--nts-send-text, var(--nk-on-lit-mark))",
        "var(--nts-radius, var(--nk-r-card))",
    ):
        assert expected in block, expected


def test_full_composer_tool_buttons_use_line_icons_and_own_classes() -> None:
    source = _live_full_surface_source()
    # The tool nodes shared by the expanded row and the overflow menu, and the live bottom bar.
    tool_nodes = source.split("const translateButtonNode = (", 1)[1].split("const choiceLayerNode = (", 1)[0]
    bottom_bar = source.split('className="composer-bottom-bar"', 1)[1]
    live_composer = tool_nodes + bottom_bar
    for suffix, icon in FULL_TOOL_BUTTONS:
        assert f"composer-tool-btn--{suffix}" in live_composer, suffix
        # Entry icons; the ones that toggle add nk-icon--mono while their button is on.
        assert re.search(rf'<NekoIcon name="{re.escape(icon)}" entry className=(?:"composer-tool-icon"|{{`composer-tool-icon\$\{{)', live_composer), icon
    assert '<NekoIcon name="more" className="composer-tool-icon" />' in bottom_bar
    for retired_png in (
        "/static/icons/import_image_icon.png",
        "/static/icons/screenshot_new_icon.png",
        "/static/icons/translate_icon.png",
        "/static/icons/jukebox_icon.png",
        "/static/icons/emoji_icon.png",
        "/static/icons/send_new_icon.png",
    ):
        assert retired_png not in live_composer, retired_png
    assert "composer-galgame-btn-glyph" not in tool_nodes

    css = _full_block()
    # The draft identified buttons by image URL; the product keys styles off classes instead.
    assert "img[src*=" not in css
    assert ".composer-tool-icon" in css


def test_full_send_button_draws_the_paw_from_the_style_library_mask() -> None:
    source = _live_full_surface_source()
    send_button = source.split('<button className="send-button-circle" type="submit"', 1)[1].split("</button>", 1)[0]
    assert "<img" not in send_button
    assert 'className="send-button-paw"' in send_button
    css = _strip_comments(_full_block())
    paw_rule = re.search(r"\.send-button-paw \{([^}]*)\}", css)
    assert paw_rule and "var(--nk-paw-mask)" in paw_rule.group(1)


def test_mic_uses_the_shared_icon_entry_in_full_and_line_only_in_compact() -> None:
    audio_source = AUDIO_COMPOSER_PATH.read_text(encoding="utf-8")
    assert '<NekoIcon name="mic" entry={entryMic} className="audio-message-mic-icon" />' in audio_source
    # Only the full surface asks for the entry (papercut) mic; compact passes nothing.
    app_source = (ROOT / "frontend" / "react-neko-chat" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert "entryMic={props.chatSurfaceMode === 'full'}" in app_source
    assert "entryMic={dispatch.isFull}" in app_source
    # The old CSS-drawn microphone is gone; the shared icon is the only one.
    assert "audio-message-mic-glyph" not in audio_source
    styles = _strip_comments(read_chat_styles())
    assert "audio-message-mic-glyph" not in styles
    assert re.search(r"(?m)^\.audio-message-mic-icon \{\s*display: block;", styles)
    # Full form: 22px entry icon (papercut by day, line by night).
    css = _strip_comments(_full_block())
    assert re.search(r"\.audio-message-mic-icon \{\s*width: 22px;\s*height: 22px;", css)
    # Compact form: 20px small icon, line only in both themes (no entry, so no hidden papercut layer).
    assert re.search(r"\.compact-chat-surface-frame \.audio-message-mic-icon \{\s*width: 20px;\s*height: 20px;", styles)
    assert "--nk-icon-cut: 0" not in styles


def test_new_line_icons_live_in_the_shared_icon_set() -> None:
    icons = ICONS_PATH.read_text(encoding="utf-8")
    for _, name in FULL_TOOL_BUTTONS + (("more", "more"), ("mic", "mic")):
        assert re.search(rf"(?m)^\s*'?{re.escape(name)}'?: '<", icons), name
    assert "path: function (name)" in icons


def test_chat_template_no_longer_pins_the_full_input_shell_border() -> None:
    template = CHAT_TEMPLATE_PATH.read_text(encoding="utf-8")
    assert not re.search(r"\.composer-input-shell\s*\{[^}]*!important", template)


def test_reply_options_keep_to_one_line_and_scroll_on_hover() -> None:
    """A long suggested reply is cut with an ellipsis and scrolls while hovered; it never wraps, in either chat form."""
    styles = _strip_comments(read_chat_styles())
    text_rules = [
        (selector, body)
        for selector, body in _rules(styles)
        if re.search(r"\.composer-galgame-option-text(?:-inner)?$", selector)
    ]
    assert any("white-space: nowrap" in body and "text-overflow: ellipsis" in body for _, body in text_rules)
    for selector, body in text_rules:
        assert "white-space: normal" not in body and "line-clamp" not in body, selector
    # The full window has no scroll of its own: the page-wide one must not skip its options.
    skip = (ROOT / "static" / "neko-ui.js").read_text(encoding="utf-8").split("const HOVER_SCROLL_SKIP =", 1)[1].split(";", 1)[0]
    skipped = [part.strip() for part in "".join(re.findall(r"'([^']*)'", skip)).split(",")]
    assert ".composer-galgame-option" not in skipped


def test_reply_options_drop_the_ellipsis_while_swiped_on_touch() -> None:
    """Chromium never paints what an ellipsis replaced, so a swiped option must clip instead or it reveals blank space."""
    styles = _strip_comments(read_chat_styles())
    touch = [body for body in re.findall(r"@media \(hover: none\) \{(.*?)\n\}", styles, re.S) if ".composer-galgame-option-text" in body]
    assert len(touch) == 1
    # An option focused from a keyboard keeps scrolling by itself, which needs the base rules.
    assert len(re.findall(r"\.composer-galgame-option:not\(:focus-visible\) \.composer-galgame-option-text(?:-inner)? \{", touch[0])) == 2
    assert touch[0].count("{") == 2
    rule = re.search(r"\.composer-galgame-option-text \{([^}]*)\}", touch[0]).group(1)
    assert "overflow-x: auto" in rule
    # The resting value is clip, so a browser without scroll timelines still shows the whole text.
    assert "text-overflow: clip" in rule
    # Longhands only: a CSS minifier may fold the timeline into the shorthand, which Chromium then rejects.
    assert "animation-name: composer-option-swipe-reveal" in rule and "animation-timeline: scroll(self inline)" in rule
    assert "animation:" not in rule


def test_tool_tray_names_get_a_third_line_on_touch() -> None:
    """Hover scrolling never runs on touch, so the tray keeps the roomier wrapping there."""
    styles = _strip_comments(read_chat_styles())
    touch = re.findall(r"@media \(hover: none\) \{\s*\.compact-tool-tray-label \{([^}]*)\}\s*\}", styles)
    assert len(touch) == 1
    assert "-webkit-line-clamp: 3" in touch[0] and "overflow-wrap: anywhere" in touch[0]


def test_popover_labels_wrap_on_touch() -> None:
    """A tap on a popover cell already uses the tool, so touch has to show the whole name at rest."""
    styles = _strip_comments(read_chat_styles())
    touch = "".join(re.findall(r"@media \(hover: none\) \{(.*?)\n\}", styles, re.S))
    # Unscoped on purpose: the games and the plugin quick actions sit in different grids but share this label.
    for label in (r"\.compact-tool-pop-cell-label", r"\.compact-plugin-pop-status"):
        rule = re.search(r"\n\s*" + label + r" \{([^}]*)\}", touch)
        assert rule, label
        assert "white-space: normal" in rule.group(1) and "overflow-wrap: anywhere" in rule.group(1)
    # Without this a short popover squeezes the rows back to one line and wrapped names land on the next row.
    assert re.search(r"\.compact-plugin-qa-grid \{\s*grid-auto-rows: max-content;", touch)
    # Same specificity as the resting one-line rule, so the touch rule has to come after it.
    rules = re.findall(r"\n\s*\.compact-tool-pop-cell-label \{([^}]*)\}", styles)
    assert "white-space: nowrap" in rules[0] and "white-space: normal" in rules[-1]
