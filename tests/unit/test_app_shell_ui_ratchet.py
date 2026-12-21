"""Ratchet tests for Track 1B-C2 (app-ui TypeScript migration)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from tests.support.shell_template import expand_init_domains

REPO_ROOT = Path(__file__).resolve().parents[2]
LEGACY_UI_DIR = REPO_ROOT / "static" / "app" / "app-ui"
TS_UI_DIR = REPO_ROOT / "frontend" / "app-shell" / "src" / "ui"
DOMAIN_SOURCES_PATH = REPO_ROOT / "frontend" / "app-shell" / "domain-sources.json"
PET_SHELL_ENTRY = REPO_ROOT / "frontend" / "app-shell" / "src" / "entries" / "pet-shell.ts"
CHAT_SHELL_ENTRY = REPO_ROOT / "frontend" / "app-shell" / "src" / "entries" / "chat-shell.ts"
INDEX_TEMPLATE = REPO_ROOT / "templates" / "index.html"
CHAT_TEMPLATE = REPO_ROOT / "templates" / "chat.html"
PAGES_ROUTER = REPO_ROOT / "main_routers" / "pages_router.py"

EXPECTED_MODULES = (
    "bootstrap-goodbye-and-toasts",
    "model-display",
    "return-transitions",
    "return-window-drag",
    "surface-floating-controls",
    "wrapup-final-guards",
)
EXPECTED_REQUIRED_GLOBALS = ["appState"]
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
        for path in TS_UI_DIR.glob("*.ts")
        if not path.name.endswith(".test.ts")
    )


def test_legacy_app_ui_directory_is_removed():
    """Verify legacy classic-script app-ui directory and parts are gone."""
    assert not LEGACY_UI_DIR.exists(), (
        f"Legacy directory must be removed after 1B-C2 migration: {LEGACY_UI_DIR}"
    )


def test_ui_ts_modules_eliminate_legacy_part_bag_and_unsafe_eval():
    """Verify all 6 TS modules exist with zero __appUiParts, I.*, or eval."""
    ts_files = _production_ts_files()
    assert [p.stem for p in ts_files] == list(EXPECTED_MODULES)

    for ts_path in ts_files:
        text = ts_path.read_text(encoding="utf-8")
        assert "__appUiParts" not in text, f"Legacy part bag leaked in {ts_path.name}"
        assert not re.search(r"\bI\.", text), f"Legacy I.* reference leaked in {ts_path.name}"
        assert not re.search(r"\beval\s*\(", text), f"eval() forbidden in {ts_path.name}"
        assert not re.search(r"\bnew\s+Function\s*\(", text), (
            f"new Function() forbidden in {ts_path.name}"
        )


def test_ui_preserves_pointer_gate_and_yui_guide_invariants():
    """Verify #4969 pointer-gate and yui-guide invariants remain intact after TS migration."""
    surface_text = (TS_UI_DIR / "surface-floating-controls.ts").read_text(encoding="utf-8")
    for token in (
        "NekoPointerGate",
        "setGoodbyePointerBlocked",
        "clearGoodbyeBlockIfHeld",
        "clearGoodbyePointerBlocks",
        "neko:goodbye-state-cleared",
        "markDirty('all')",
    ):
        assert token in surface_text, f"Missing #4969 invariant {token!r} in surface-floating-controls.ts"

    model_display_text = (TS_UI_DIR / "model-display.ts").read_text(encoding="utf-8")
    assert "nekoYuiGuideLive2dPreparing" in model_display_text, (
        "Missing yui-guide Live2D preparing guard in model-display.ts"
    )


def test_domain_sources_manifest_and_entries_register_ui_contract():
    """Verify domain-sources.json, required globals, and both shell entrypoints."""
    manifest = json.loads(DOMAIN_SOURCES_PATH.read_text(encoding="utf-8"))
    assert manifest["version"] == 1

    domain_entry = manifest["domains"]["ui"]
    assert domain_entry["bundle"] == "static/dist/app-shell/neko-pet-shell.iife.js"
    assert domain_entry["initScript"] == "static/dist/app-shell/init.js"
    assert domain_entry["requiresGlobals"] == EXPECTED_REQUIRED_GLOBALS

    dir_entry = manifest["directories"]["static/app/app-ui"]
    assert dir_entry["domain"] == "ui"
    assert dir_entry["bundle"] == "static/dist/app-shell/neko-pet-shell.iife.js"
    assert dir_entry["initScript"] == "static/dist/app-shell/init.js"
    assert dir_entry["requiresGlobals"] == EXPECTED_REQUIRED_GLOBALS
    expected_ts_rels = [
        f"frontend/app-shell/src/ui/{name}.ts" for name in EXPECTED_MODULES
    ]
    assert dir_entry["sources"] == expected_ts_rels

    for name in EXPECTED_MODULES:
        legacy_key = f"static/app/app-ui/{name}.js"
        ts_rel = f"frontend/app-shell/src/ui/{name}.ts"
        assert manifest["files"][legacy_key] == ts_rel
        assert (REPO_ROOT / ts_rel).is_file()

    wrapup_text = (TS_UI_DIR / "wrapup-final-guards.ts").read_text(encoding="utf-8")
    for global_name in EXPECTED_REQUIRED_GLOBALS:
        assert f"'{global_name}'" in wrapup_text

    assert "registerUiDomain(registry)" in PET_SHELL_ENTRY.read_text(encoding="utf-8")
    assert "registerUiDomain(registry)" in CHAT_SHELL_ENTRY.read_text(encoding="utf-8")


def test_templates_use_zero_inline_ui_init_and_preserve_slot_order():
    """Verify index.html and chat.html load ui init.js after app-state and before downstream scripts."""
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
        'data-init-domain="ui"></script>'
    )
    predecessor_tag = 'data-init-domain="app-state"'
    successor_tags = (
        'data-init-domain="app-chat-text-utils"',
        'data-init-domain="interpage"',
    )

    for template_path, bundle_tag in cases:
        html = expand_init_domains(template_path.read_text(encoding="utf-8"))
        assert "/static/app/app-ui/" not in html, (
            f"Legacy app-ui script tag still present in {template_path.name}"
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
            f"Expected exactly one ui init.js tag in {template_path.name}"
        )

        init_idx = html.index(init_tag)
        assert predecessor_tag in html, f"Missing {predecessor_tag} in {template_path.name}"
        assert html.index(predecessor_tag) < init_idx, (
            f"{predecessor_tag} must load before ui init.js in {template_path.name}"
        )
        for successor_tag in successor_tags:
            assert successor_tag in html, f"Missing {successor_tag} in {template_path.name}"
            assert init_idx < html.index(successor_tag), (
                f"ui init.js must load before {successor_tag} in {template_path.name}"
            )


def test_pages_router_removes_legacy_ui_glob_and_tracks_app_shell_dist():
    """Verify pages_router drops legacy app-ui glob and versions all app-shell artifacts."""
    router_text = PAGES_ROUTER.read_text(encoding="utf-8")
    assert "static/app/app-ui" not in router_text

    for artifact in EXPECTED_APP_SHELL_ARTIFACTS:
        assert artifact in router_text, f"Missing app-shell artifact in pages_router.py: {artifact}"

    assert router_text.count("*_APP_SHELL_ASSET_VERSION_PATHS") >= 2
