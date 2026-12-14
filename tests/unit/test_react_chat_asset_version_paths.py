import re
from pathlib import Path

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


def test_canvas_version_registers_only_published_vendor_bundles():
    vendor = REPO_ROOT / "static/canvas/vendor"
    actual = {path.relative_to(vendor).as_posix() for path in pages_router._REACT_CHAT_ASSET_VERSION_PATHS
              if vendor in path.parents}
    assert actual == {"codemirror/codemirror.js", "ooxml-word/editor.js"}
