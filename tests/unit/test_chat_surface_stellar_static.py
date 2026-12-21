"""CI-enforced static contracts for the Stellar chat surface CSS block.

Complements tests/frontend/test_stellar_chat_surface.py (browser tests) by running
the pure-Python static guards in the PR `frontend_contract` CI shard.
"""

from __future__ import annotations

import re

import pytest

from tests.chat_styles import read_chat_styles

STELLAR_START = "===== full 聊天窗主体与功能卡：晴窗 / 星辉（开始） ====="
STELLAR_END = "===== full 聊天窗主体与功能卡：晴窗 / 星辉（结束） ====="

COLOR_LITERAL_RE = re.compile(
    r"(?:#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|\bhsla?\s*\()",
    re.IGNORECASE,
)
BOLD_WEIGHT_RE = re.compile(r"font-weight\s*:\s*(?:600|700|800|900|bold|bolder)\b", re.IGNORECASE)
SHORTHAND_BOLD_RE = re.compile(r"font\s*:\s*(?:600|700|800|900|bold)\b", re.IGNORECASE)


def _extract_stellar_block() -> str:
    text = read_chat_styles()
    start_marker = text.index(STELLAR_START)
    banner_end = text.index("*/", start_marker) + 2
    end = text.index(STELLAR_END, banner_end)
    return text[banner_end:end]


def _strip_css_comments(css: str) -> str:
    return re.sub(r"/\*[\s\S]*?\*/", "", css)


@pytest.mark.frontend_contract
def test_stellar_chat_surface_css_static_contracts() -> None:
    """Enforce Stellar design tokens, theme isolation, font presets, and shell overrides."""
    block = _strip_css_comments(_extract_stellar_block())
    assert '[data-theme="dark"]' not in block
    assert "[data-theme='dark']" not in block
    assert "avatar-tool-" not in block
    assert not COLOR_LITERAL_RE.search(block), (
        f"Hardcoded color literal found in Stellar block: {COLOR_LITERAL_RE.findall(block)}"
    )
    assert not BOLD_WEIGHT_RE.search(block), (
        f"Disallowed bold font-weight found: {BOLD_WEIGHT_RE.findall(block)}"
    )
    assert not SHORTHAND_BOLD_RE.search(block), (
        f"Disallowed bold font shorthand found: {SHORTHAND_BOLD_RE.findall(block)}"
    )
    assert "var(--nk-lit)" in block
    assert "var(--nk-paw-mask)" in block
    assert "var(--nk-star-mask)" in block
    assert "var(--nk-font-voice-hand)" in block
    assert "var(--nk-font-voice-round)" in block
    assert "var(--neko-chat-opacity-factor" in block
    assert "@media (prefers-reduced-motion: reduce)" in block
    assert "@media (max-width: 768px)" in block
    pink_refs = re.findall(r"--nk-pink\b", block)
    assert len(pink_refs) == 1, f"Unexpected --nk-pink usage outside paw mark: {len(pink_refs)}"
    assert "color-mix" not in "\n".join(line for line in block.splitlines() if "--nk-pink" in line)
    raw_ms = re.findall(r"\b\d+ms\b", block)
    assert not raw_ms, f"Hardcoded ms duration found in Stellar block: {raw_ms}"
    assert "backdrop-filter: blur(" not in block
    tooltip = re.search(
        r"(?m)^\.neko-chat-tooltip\s*\{([^{}]*)\}",
        _strip_css_comments(read_chat_styles()),
    )
    assert tooltip, "Missing the shared chat tooltip rule"
    assert "background: var(--nk-surface-solid);" in tooltip[1]
    assert not re.search(r"backdrop-filter\s*:\s*(?!none\s*;)[^;\s]", tooltip[1])
    assert ":not(.is-dragging)" in block
    assert "inset 0 0 0 var(--chat-theme-bubble-border-width" not in block
    assert (
        ':root[data-neko-chat-font-preset="system"] :is(#react-chat-window-root, .app-shell) '
        ".chat-window.chat-surface-mode-full .message-bubble-tool > :is(.message-block-text, .message-block-markdown)"
    ) in block
    assert block.count("font-size: var(--nts-font-size, var(--nk-fs-md));") >= 5
    assert "line-height: var(--nts-line-height, 1.58);" in block
    assert "line-height: var(--nts-line-height, 1.55);" in block
