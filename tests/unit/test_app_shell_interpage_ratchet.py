"""Ratchet tests for Track 1B-C1 (app-interpage TypeScript migration)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from tests.support.shell_template import expand_init_domains

REPO_ROOT = Path(__file__).resolve().parents[2]
LEGACY_INTERPAGE_DIR = REPO_ROOT / "static" / "app" / "app-interpage"
TS_INTERPAGE_DIR = REPO_ROOT / "frontend" / "app-shell" / "src" / "interpage"
DOMAIN_SOURCES_PATH = REPO_ROOT / "frontend" / "app-shell" / "domain-sources.json"
PET_SHELL_ENTRY = REPO_ROOT / "frontend" / "app-shell" / "src" / "entries" / "pet-shell.ts"
CHAT_SHELL_ENTRY = REPO_ROOT / "frontend" / "app-shell" / "src" / "entries" / "chat-shell.ts"
INDEX_TEMPLATE = REPO_ROOT / "templates" / "index.html"
CHAT_TEMPLATE = REPO_ROOT / "templates" / "chat.html"
PAGES_ROUTER = REPO_ROOT / "main_routers" / "pages_router.py"

EXPECTED_MODULES = (
    "bootstrap-resources-and-model-reload",
    "composer-voice-sync",
    "cross-window-broadcast-and-bridge",
    "guide-message-relay",
    "guide-overlay",
    "guide-targets",
    "listeners-and-api",
)
EXPECTED_REQUIRED_GLOBALS = ["appState", "nekoCrossWindowBus", "YuiGuideCommon"]
EXPECTED_APP_SHELL_ARTIFACTS = (
    "static/dist/app-shell/neko-pet-shell.iife.js",
    "static/dist/app-shell/neko-chat-shell.iife.js",
    "static/dist/app-shell/neko-avatar-buttons-base.iife.js",
    "static/dist/app-shell/neko-minimized-preview.iife.js",
    "static/dist/app-shell/neko-guide-core.iife.js",
    "static/dist/app-shell/neko-chat-sync.iife.js",
    "static/dist/app-shell/neko-drawing-guess.iife.js",
    "static/dist/app-shell/neko-visit-persona.iife.js",
    "static/dist/app-shell/neko-terminal-boot.iife.js",
    "static/dist/app-shell/neko-prompt-shared.iife.js",
    "static/dist/app-shell/neko-agent-hud.iife.js",
    "static/dist/app-shell/neko-crop-overlay.iife.js",
    "static/dist/app-shell/neko-screen-inspection.js",
    "static/dist/app-shell/neko-settings-window.iife.js",
    "static/dist/app-shell/neko-storage-location.iife.js",
    "static/dist/app-shell/init.js",
)


def _production_ts_files() -> list[Path]:
    return sorted(
        path
        for path in TS_INTERPAGE_DIR.glob("*.ts")
        if not path.name.endswith(".test.ts")
    )


def test_legacy_app_interpage_directory_is_removed():
    """Verify legacy classic-script app-interpage directory and parts are gone."""
    assert not LEGACY_INTERPAGE_DIR.exists(), (
        f"Legacy directory must be removed after 1B-C1 migration: {LEGACY_INTERPAGE_DIR}"
    )


def test_interpage_ts_modules_eliminate_legacy_part_bag_and_unsafe_eval():
    """Verify all 7 TS modules exist with zero __appInterpageParts, I.*, or eval."""
    ts_files = _production_ts_files()
    assert [p.stem for p in ts_files] == list(EXPECTED_MODULES)

    for ts_path in ts_files:
        text = ts_path.read_text(encoding="utf-8")
        assert "__appInterpageParts" not in text, f"Legacy part bag leaked in {ts_path.name}"
        assert not re.search(r"\bI\.", text), f"Legacy I.* reference leaked in {ts_path.name}"
        assert not re.search(r"\beval\s*\(", text), f"eval() forbidden in {ts_path.name}"
        assert not re.search(r"\bnew\s+Function\s*\(", text), (
            f"new Function() forbidden in {ts_path.name}"
        )


def test_interpage_closes_c4_open_window_source_at_all_three_sites():
    """Verify #4902 C4: all 3 openWindow calls pass explicit source and zero bare calls remain."""
    for ts_path in _production_ts_files():
        text = ts_path.read_text(encoding="utf-8")
        assert not re.search(r"\bopenWindow\s*\(\s*\)", text), (
            f"Bare openWindow() without source found in {ts_path.name}"
        )

    bridge_text = (TS_INTERPAGE_DIR / "cross-window-broadcast-and-bridge.ts").read_text(
        encoding="utf-8"
    )
    relay_text = (TS_INTERPAGE_DIR / "guide-message-relay.ts").read_text(encoding="utf-8")

    bridge_matches = re.findall(
        r"host\.openWindow\s*\(\s*\{\s*source:\s*'tutorial'\s*\}\s*\)",
        bridge_text,
    )
    relay_matches = re.findall(
        r"host\.openWindow\s*\(\s*\{\s*source:\s*'tutorial'\s*\}\s*\)",
        relay_text,
    )
    assert len(bridge_matches) == 2, (
        f"Expected 2 explicit tutorial openWindow calls in cross-window-broadcast-and-bridge.ts, got {len(bridge_matches)}"
    )
    assert len(relay_matches) == 1, (
        f"Expected 1 explicit tutorial openWindow call in guide-message-relay.ts, got {len(relay_matches)}"
    )


def test_domain_sources_manifest_and_entries_register_interpage_contract():
    """Verify domain-sources.json, required globals, and both shell entrypoints."""
    manifest = json.loads(DOMAIN_SOURCES_PATH.read_text(encoding="utf-8"))
    assert manifest["version"] == 1

    domain_entry = manifest["domains"]["interpage"]
    assert domain_entry["bundle"] == "static/dist/app-shell/neko-pet-shell.iife.js"
    assert domain_entry["initScript"] == "static/dist/app-shell/init.js"
    assert domain_entry["requiresGlobals"] == EXPECTED_REQUIRED_GLOBALS

    dir_entry = manifest["directories"]["static/app/app-interpage"]
    assert dir_entry["domain"] == "interpage"
    assert dir_entry["bundle"] == "static/dist/app-shell/neko-pet-shell.iife.js"
    assert dir_entry["initScript"] == "static/dist/app-shell/init.js"
    assert dir_entry["requiresGlobals"] == EXPECTED_REQUIRED_GLOBALS
    expected_ts_rels = [
        f"frontend/app-shell/src/interpage/{name}.ts" for name in EXPECTED_MODULES
    ]
    assert dir_entry["sources"] == expected_ts_rels

    for name in EXPECTED_MODULES:
        legacy_key = f"static/app/app-interpage/{name}.js"
        ts_rel = f"frontend/app-shell/src/interpage/{name}.ts"
        assert manifest["files"][legacy_key] == ts_rel
        assert (REPO_ROOT / ts_rel).is_file()

    listeners_text = (TS_INTERPAGE_DIR / "listeners-and-api.ts").read_text(encoding="utf-8")
    for global_name in EXPECTED_REQUIRED_GLOBALS:
        assert f"'{global_name}'" in listeners_text

    assert "registerInterpageDomain(registry)" in PET_SHELL_ENTRY.read_text(encoding="utf-8")
    assert "registerInterpageDomain(registry)" in CHAT_SHELL_ENTRY.read_text(encoding="utf-8")


def test_templates_use_zero_inline_app_shell_init_and_preserve_slot_order():
    """Verify index.html and chat.html mount bundles in head and init.js after required globals."""
    cases = (
        (
            INDEX_TEMPLATE,
            '<script src="/static/dist/app-shell/neko-pet-shell.iife.js?v={{ static_asset_version }}"></script>',
        ),
        (
            CHAT_TEMPLATE,
            '<script src="/static/dist/app-shell/neko-chat-shell.iife.js?v={{ static_asset_version }}"></script>',
        ),
    )
    init_tag = (
        '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
        'data-init-domain="interpage"></script>'
    )
    required_predecessor_tags = (
        'data-init-domain="cross-window-bus"',
        'data-init-domain="app-state"',
        '/static/tutorial/yui-guide/common.js?v={{ static_asset_version }}',
    )

    for template_path, bundle_tag in cases:
        html = expand_init_domains(template_path.read_text(encoding="utf-8"))
        assert "/static/app/app-interpage/" not in html, (
            f"Legacy app-interpage script tag still present in {template_path.name}"
        )
        assert "__NEKO_APP_SHELL__" not in html, (
            f"Inline __NEKO_APP_SHELL__ activation forbidden in {template_path.name}"
        )
        assert "initDomain(" not in html, (
            f"Inline initDomain() activation forbidden in {template_path.name}"
        )

        head_match = re.search(r"<head\b[^>]*>(.*?)</head>", html, flags=re.DOTALL | re.IGNORECASE)
        assert head_match is not None
        assert bundle_tag in head_match.group(1), (
            f"Expected {bundle_tag} inside <head> of {template_path.name}"
        )
        assert html.count(init_tag) == 1, (
            f"Expected exactly one interpage init.js tag in {template_path.name}"
        )

        init_idx = html.index(init_tag)
        for pred in required_predecessor_tags:
            assert pred in html, f"Missing required global script {pred} in {template_path.name}"
            assert html.index(pred) < init_idx, (
                f"{pred} must load before interpage init.js in {template_path.name}"
            )


def test_pages_router_removes_legacy_interpage_glob_and_tracks_app_shell_dist():
    """Verify pages_router drops legacy app-interpage glob and versions all app-shell artifacts."""
    router_text = PAGES_ROUTER.read_text(encoding="utf-8")
    assert "static/app/app-interpage" not in router_text

    for artifact in EXPECTED_APP_SHELL_ARTIFACTS:
        assert artifact in router_text, f"Missing app-shell artifact in pages_router.py: {artifact}"

    assert router_text.count("*_APP_SHELL_ASSET_VERSION_PATHS") >= 2
