"""Read chat CSS for source contracts and Playwright without requiring a Vite build."""

import re
from pathlib import Path

CHAT_STYLES = Path(__file__).resolve().parents[1] / "frontend/react-neko-chat/src/styles.css"

# Later sheets deliberately override earlier rules. Pin this order in tests
# separately from Vite's entry. Naming each sheet here also lets the CI test
# selector trace a change in any one of them back to the helper's consumers.
_CASCADE = (
    "tokens-and-base.css",
    "avatar-tool-effects.css",
    "window-and-focus.css",
    "messages-and-markdown.css",
    "composer-and-audio.css",
    "full-composer.css",
    "composer-tools-and-visit.css",
    "compact-surface.css",
    "compact-tool-hangers.css",
    "compact-tool-popovers.css",
    "compact-stickers.css",
    "compact-resize-and-choices.css",
    "compact-history.css",
    "compact-stack-and-music.css",
    "compact-yarn-fold.css",
    "compact-export-and-tooltip.css",
    "avatar-tool-manager.css",
    "avatar-tool-canvas.css",
    "avatar-tool-editor.css",
    "responsive-and-dark-mode.css",
    "recommendations-and-tasks.css",
    "stellar-full-surface.css",
    "stellar-history-and-export.css",
    "stellar-cards.css",
    "stellar-responsive-and-overrides.css",
    "practice.css",
    "after-chat.css",
)


def read_chat_styles(entry: Path = CHAT_STYLES) -> str:
    """Expand the ordered local imports. Only Vite resolves the KaTeX package."""
    imports = [line.strip() for line in entry.read_text(encoding="utf-8").splitlines() if line.strip()]
    expected = ["@import 'katex/dist/katex.min.css';", *(f"@import './styles/{name}';" for name in _CASCADE)]
    assert imports == expected, f"Unexpected chat CSS cascade in {entry}: {imports!r}"

    directory = entry.parent / "styles"
    unlisted = {path.name for path in directory.glob("*.css")} - set(_CASCADE)
    assert not unlisted, f"Unlisted chat styles in {entry}: {sorted(unlisted)}"
    parts = []
    for name in _CASCADE:
        path = directory / name
        css = path.read_text(encoding="utf-8")
        assert not re.search(r"@import\b", re.sub(r"/\*.*?\*/", "", css, flags=re.S), re.I), (
            f"Move nested CSS imports from {path} to {entry}"
        )
        parts.append(css)
    return "\n".join(parts)
