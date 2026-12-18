"""Foundation migration guard for both main pages and the two small shells."""

import re
from pathlib import Path

import pytest

from tests.static_app_parts import load_domain_sources_manifest
from tests.support.shell_template import expand_init_domains

ROOT = Path(__file__).resolve().parents[2]
TERMINAL = ("app-readonly-lock", "app-terminal-control", "session-control-store")
COMMON = TERMINAL + (
    "cross-window-bus", "cross-window-chat-mirror", "app-state",
    "app-widget-interaction", "game-route-sync", "app-telemetry", "app",
    "visit-persona-panel",
)
FOUNDATION = COMMON + ("app-widget-mode",)
PAGES = {
    "index": ("pet-shell", FOUNDATION),
    "chat": ("chat-shell", COMMON),
    "drawing_guess": ("drawing-guess", ("app-state",)),
    "visit_persona": ("visit-persona", ("visit-persona-panel",)),
}


def _bundle(name: str) -> str:
    return f"static/dist/app-shell/neko-{name}.iife.js"


def test_foundation_paths_and_consuming_bundles_match_the_manifest():
    manifest = load_domain_sources_manifest()
    for domain in FOUNDATION:
        old = f"static/app/{domain}.js"
        source = f"frontend/app-shell/src/foundation/{domain}.ts"
        assert not (ROOT / old).exists()
        assert (ROOT / source).is_file()
        assert manifest["files"][old] == source
        entry = manifest["domains"][domain]
        if domain in TERMINAL:
            expected = [_bundle("terminal-boot")]
        else:
            expected = [_bundle(shell) for shell, names in PAGES.values() if domain in names]
        assert entry["bundle"] == expected[0]
        assert set(entry["bundles"]) == set(expected)
        assert entry["initScript"] == "static/dist/app-shell/init.js"


@pytest.mark.parametrize("page", tuple(PAGES))
def test_foundation_installs_at_the_classic_script_slots(page: str):
    shell, names = PAGES[page]
    html = expand_init_domains((ROOT / "templates" / f"{page}.html").read_text(encoding="utf-8"))
    tags = re.findall(r"<script\b[^>]*\bsrc=[^>]*>", html, re.I)
    bundle = f'/{_bundle(shell)}?v='
    assert sum(bundle in tag for tag in tags) == 1
    bundle_index = next(i for i, tag in enumerate(tags) if bundle in tag)
    activated = []
    for index, tag in enumerate(tags):
        assert not any(f"/static/app/{name}.js" in tag for name in FOUNDATION)
        match = re.search(r'data-init-domain="([^"]+)"', tag)
        if match and match[1] in FOUNDATION:
            if match[1] in TERMINAL:
                assert index < bundle_index
            else:
                assert bundle_index < index
            assert '/static/dist/app-shell/init.js?v={{ static_asset_version' in tag
            activated.append(match[1])
    assert tuple(activated) == names

    boot = f'/{_bundle("terminal-boot")}?v={{{{ static_asset_version }}}}'
    if page in ("index", "chat"):
        # No other external script may install a capture listener before the
        # read-only lock. The early shell registration is inert by contract.
        assert "/static/debug-health.js?" in tags[0]
        assert sum(boot in tag for tag in tags) == 1
        assert boot in tags[1]
        assert bundle_index == 2 + len(TERMINAL)
        for tag, name in zip(tags[2:bundle_index], TERMINAL, strict=True):
            assert f'data-init-domain="{name}"' in tag
    else:
        assert all(_bundle(main) not in html for main in ("pet-shell", "chat-shell", "terminal-boot"))
