import re
from pathlib import Path

from main_routers import pages_router
from tests.static_app_parts import load_domain_sources_manifest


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
    manifest = load_domain_sources_manifest()
    entry = manifest["domains"]["app-reply-tail"]
    assert (REPO_ROOT / manifest["files"]["static/app/app-reply-tail.js"]).is_file()
    registered = {path.resolve() for path in pages_router._REACT_CHAT_ASSET_VERSION_PATHS}
    assert len(entry["bundles"]) >= 2
    for asset in [entry["initScript"], *entry["bundles"]]:
        assert (REPO_ROOT / asset).resolve() in registered
