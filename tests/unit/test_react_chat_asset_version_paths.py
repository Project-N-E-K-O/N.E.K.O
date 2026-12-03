import re
from pathlib import Path

import pytest

from main_routers import pages_router


REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES_DIR = REPO_ROOT / "templates"
REACT_CHAT_VERSIONED_ASSET_RE = re.compile(
    r"""["'](/static/[^"'?]+)\?v=\{\{\s*react_chat_asset_version\s*\}\}"""
)


def _templated_react_chat_assets() -> set[Path]:
    assets: set[Path] = set()
    for template in TEMPLATES_DIR.rglob("*.html"):
        for url in REACT_CHAT_VERSIONED_ASSET_RE.findall(template.read_text(encoding="utf-8")):
            assets.add((REPO_ROOT / url.lstrip("/")).resolve())
    return assets


def test_every_asset_stamped_with_react_chat_version_feeds_that_version():
    # An asset served with ?v={{ react_chat_asset_version }} gets an immutable
    # cache header, so a hotfix to it is only picked up when its mtime feeds
    # the version.
    assets = _templated_react_chat_assets()
    registered = {path.resolve() for path in pages_router._REACT_CHAT_ASSET_VERSION_PATHS}

    assert assets
    assert sorted(str(path) for path in assets - registered) == []


def test_reply_tail_script_is_registered():
    reply_tail = (REPO_ROOT / "static" / "app" / "app-reply-tail.js").resolve()

    assert reply_tail.is_file()
    assert reply_tail in {path.resolve() for path in pages_router._REACT_CHAT_ASSET_VERSION_PATHS}


def test_synced_chat_stylesheet_follows_the_bundle_build():
    # `vite build` writes the stylesheet as assets/style-<hash>.css and the
    # `sync-css` step copies it to the name the templates request. Skipping that
    # step leaves every page asking for a 404'd 1.7 MB stylesheet, which silently
    # drops the chat window's layout rules.
    react_chat_dir = REPO_ROOT / "static" / "react" / "neko-chat"
    if not (react_chat_dir / "assets").is_dir():
        pytest.skip("react chat bundle has not been built in this checkout")

    built = sorted((react_chat_dir / "assets").glob("style-*.css"))
    if not built:
        pytest.skip("react chat bundle has no extracted stylesheet")

    synced = react_chat_dir / "neko-chat-window.css"

    synced_bytes = synced.read_bytes() if synced.is_file() else b""
    assert synced_bytes, "run `npm run build` (or `npm run sync-css`) after rebuilding the chat bundle"

    # sync-css drops the woff/truetype copies of every KaTeX subset that also
    # ships woff2; base64 never compresses, so those copies cost ~1 MB per load.
    assert b"data:font/woff;" not in synced_bytes
    assert b"data:font/ttf;" not in synced_bytes
    assert b"data:font/woff2" in synced_bytes

def test_chat_hand_font_prefers_the_woff2_build():
    """`Neko Chat Hand` is a 15.2 MB full CJK face; the sibling woff2 is 7.3 MB.

    Chromium takes only the first supported source in the font-face, so the woff2
    must sort before the truetype copy or every cold load pays 7.9 MB extra. The
    ttf stays at the end of the list as a fallback for browsers without woff2.
    """
    root = REPO_ROOT / "frontend" / "react-neko-chat"
    styles = (root / "src" / "styles.css").read_text(encoding="utf-8")
    face_start = styles.index('@font-face')
    face_end = styles.index('}', face_start)
    face = styles[face_start:face_end]
    assert 'Yozai-Medium.woff2") format("woff2")' in face
    assert 'Yozai-Medium.ttf") format("truetype")' in face
    assert face.index("Yozai-Medium.woff2") < face.index("Yozai-Medium.ttf")
    assert (root / "public" / "assets" / "Yozai-Medium.woff2").stat().st_size > 1_000_000
