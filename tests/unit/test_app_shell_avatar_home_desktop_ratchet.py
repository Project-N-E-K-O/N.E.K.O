"""Ratchet tests for Track 1B-C4a (avatar home-extras and desktop-window TS migration)."""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
LEGACY_AVATAR_DIR = REPO_ROOT / "static" / "avatar" / "avatar-ui-buttons"
TS_AVATAR_DIR = REPO_ROOT / "frontend" / "app-shell" / "src" / "avatar"
DOMAIN_SOURCES_PATH = REPO_ROOT / "frontend" / "app-shell" / "domain-sources.json"
PET_SHELL_ENTRY = REPO_ROOT / "frontend" / "app-shell" / "src" / "entries" / "pet-shell.ts"
CHAT_SHELL_ENTRY = REPO_ROOT / "frontend" / "app-shell" / "src" / "entries" / "chat-shell.ts"
TEMPLATES_DIR = REPO_ROOT / "templates"
INDEX_TEMPLATE = TEMPLATES_DIR / "index.html"

RETAINED_BASE_JS_PARTS = (
    "cat-resource-registry.js",
    "core.js",
    "idle-assets-and-question.js",
    "idle-playground.js",
    "idle-actions-and-audio.js",
    "idle-drag-and-subactions.js",
    "idle-journey-and-presentation.js",
    "idle-cat-mind-observations.js",
    "methods-setup.js",
    "methods-buttons.js",
    "methods-return.js",
    "methods-state-and-cleanup.js",
)

MIGRATED_HOME_EXTRAS = {
    "collision-deformation.js": "frontend/app-shell/src/avatar/home-extras/collision-deformation.ts",
    "edge-peek-controller.js": "frontend/app-shell/src/avatar/home-extras/edge-peek-controller.ts",
    "cat-edge-lift.js": "frontend/app-shell/src/avatar/home-extras/cat-edge-lift.ts",
    "cat-art-input.js": "frontend/app-shell/src/avatar/home-extras/cat-art-input.ts",
}

MIGRATED_DESKTOP_WINDOW = {
    "idle-desktop-window-gravity.js": "frontend/app-shell/src/avatar/desktop-window/idle-desktop-window-gravity.ts",
    "idle-desktop-window-interactions.js": "frontend/app-shell/src/avatar/desktop-window/idle-desktop-window-interactions.ts",
    "idle-desktop-window-top-edge.js": "frontend/app-shell/src/avatar/desktop-window/idle-desktop-window-top-edge.ts",
    "idle-desktop-window-edge-peek.js": "frontend/app-shell/src/avatar/desktop-window/idle-desktop-window-edge-peek.ts",
}

ALL_MIGRATED_FILES = {**MIGRATED_HOME_EXTRAS, **MIGRATED_DESKTOP_WINDOW}

HOME_EXTRAS_DOMAIN = "avatar-ui-buttons-home-extras"
DESKTOP_WINDOW_DOMAIN = "avatar-ui-buttons-desktop-window"
DESKTOP_WINDOW_REQUIRED_GLOBALS = [
    "_createNekoIdleDragSampleSession",
    "_recordNekoIdleDragSample",
    "_getNekoIdleDragReleaseVelocity",
]


def _production_ts_files() -> list[Path]:
    result: list[Path] = []
    for subdir in ("home-extras", "desktop-window"):
        target_dir = TS_AVATAR_DIR / subdir
        if target_dir.is_dir():
            result.extend(
                path
                for path in target_dir.rglob("*.ts")
                if not path.name.endswith(".test.ts")
            )
    return sorted(result)


def test_migrated_legacy_files_removed_and_12_base_parts_preserved():
    """Verify the 8 migrated JS files are deleted while the 12 base parts remain intact."""
    for legacy_name in ALL_MIGRATED_FILES:
        legacy_path = LEGACY_AVATAR_DIR / legacy_name
        assert not legacy_path.exists(), (
            f"Legacy script must be removed after 1B-C4a migration: {legacy_path}"
        )

    remaining_js = sorted(p.name for p in LEGACY_AVATAR_DIR.glob("*.js"))
    assert remaining_js == sorted(RETAINED_BASE_JS_PARTS)


def test_avatar_ts_modules_exist_and_stay_strictly_erasable():
    """Verify all 10 TS modules exist, ban eval/Function, and avoid non-erasable TS syntax."""
    expected_ts_rels = sorted(
        [
            *ALL_MIGRATED_FILES.values(),
            "frontend/app-shell/src/avatar/home-extras/index.ts",
            "frontend/app-shell/src/avatar/desktop-window/index.ts",
        ]
    )
    actual_ts_rels = sorted(
        path.relative_to(REPO_ROOT).as_posix() for path in _production_ts_files()
    )
    assert actual_ts_rels == expected_ts_rels

    for ts_rel in expected_ts_rels:
        text = (REPO_ROOT / ts_rel).read_text(encoding="utf-8")
        assert not re.search(r"\beval\s*\(", text), f"eval() forbidden in {ts_rel}"
        assert not re.search(r"\bnew\s+Function\s*\(", text), (
            f"new Function() forbidden in {ts_rel}"
        )
        assert not re.search(r"^\s*(?:export\s+)?(?:const\s+)?enum\s+", text, re.MULTILINE), (
            f"Non-erasable TS enum forbidden for Tier-4 compatibility in {ts_rel}"
        )
        assert not re.search(r"^\s*(?:export\s+)?namespace\s+", text, re.MULTILINE), (
            f"Non-erasable TS namespace forbidden for Tier-4 compatibility in {ts_rel}"
        )


def test_domain_sources_manifest_and_shell_entries_contract():
    """Verify domain-sources.json mappings, directories exclusion, and pet-shell registration."""
    manifest = json.loads(DOMAIN_SOURCES_PATH.read_text(encoding="utf-8"))
    assert manifest["version"] == 1

    home_entry = manifest["domains"][HOME_EXTRAS_DOMAIN]
    assert home_entry["bundle"] == "static/dist/app-shell/neko-pet-shell.iife.js"
    assert home_entry["initScript"] == "static/dist/app-shell/init.js"
    assert home_entry["requiresGlobals"] == []

    desktop_entry = manifest["domains"][DESKTOP_WINDOW_DOMAIN]
    assert desktop_entry["bundle"] == "static/dist/app-shell/neko-pet-shell.iife.js"
    assert desktop_entry["initScript"] == "static/dist/app-shell/init.js"
    assert desktop_entry["requiresGlobals"] == DESKTOP_WINDOW_REQUIRED_GLOBALS

    assert "static/avatar/avatar-ui-buttons" not in manifest["directories"], (
        "static/avatar/avatar-ui-buttons must NOT be registered in directories while 12 base JS files remain"
    )

    for legacy_name, ts_rel in ALL_MIGRATED_FILES.items():
        legacy_key = f"static/avatar/avatar-ui-buttons/{legacy_name}"
        assert manifest["files"][legacy_key] == ts_rel
        assert (REPO_ROOT / ts_rel).is_file()

    pet_entry_text = PET_SHELL_ENTRY.read_text(encoding="utf-8")
    assert "registerAvatarUiButtonsHomeExtrasDomain(registry)" in pet_entry_text
    assert "registerAvatarUiButtonsDesktopWindowDomain(registry)" in pet_entry_text

    chat_entry_text = CHAT_SHELL_ENTRY.read_text(encoding="utf-8")
    assert "registerAvatarUiButtonsHomeExtrasDomain" not in chat_entry_text
    assert "registerAvatarUiButtonsDesktopWindowDomain" not in chat_entry_text


def test_index_template_slot_order_and_zero_inline_init():
    """Verify templates/index.html replaces all 8 script tags with exact zero-inline init slots."""
    html = INDEX_TEMPLATE.read_text(encoding="utf-8")

    for legacy_name in ALL_MIGRATED_FILES:
        assert f"/static/avatar/avatar-ui-buttons/{legacy_name}" not in html, (
            f"Legacy script tag still present in index.html: {legacy_name}"
        )

    assert "__NEKO_APP_SHELL__" not in html
    assert "initDomain(" not in html

    bundle_tag = (
        '<script src="/static/dist/app-shell/neko-pet-shell.iife.js'
        '?v={{ static_asset_version }}"></script>'
    )
    head_match = re.search(r"<head\b[^>]*>(.*?)</head>", html, flags=re.DOTALL | re.IGNORECASE)
    assert head_match is not None
    assert bundle_tag in head_match.group(1)

    home_init_tag = (
        '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
        f'data-init-domain="{HOME_EXTRAS_DOMAIN}"></script>'
    )
    desktop_init_tag = (
        '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
        f'data-init-domain="{DESKTOP_WINDOW_DOMAIN}"></script>'
    )
    assert html.count(home_init_tag) == 1
    assert html.count(desktop_init_tag) == 1

    # Slot 1: after cat-resource-registry.js and before core.js
    registry_idx = html.index("/static/avatar/avatar-ui-buttons/cat-resource-registry.js")
    home_init_idx = html.index(home_init_tag)
    core_idx = html.index("/static/avatar/avatar-ui-buttons/core.js")
    assert registry_idx < home_init_idx < core_idx

    # Slot 2: after app-desktop-window-sensing.js and before ui init.js
    sensing_idx = html.index("/static/app/app-desktop-window-sensing.js")
    desktop_init_idx = html.index(desktop_init_tag)
    ui_init_idx = html.index('data-init-domain="ui"')
    assert sensing_idx < desktop_init_idx < ui_init_idx

    # All 12 retained base JS parts remain loaded in index.html.
    prev_idx = -1
    for part_name in RETAINED_BASE_JS_PARTS:
        idx = html.index(f"/static/avatar/avatar-ui-buttons/{part_name}")
        assert idx > prev_idx, f"Retained base part out of order in index.html: {part_name}"
        prev_idx = idx


def test_other_templates_do_not_reference_home_only_avatar_domains():
    """Verify chat.html and all subpage templates do not load home-only avatar domains."""
    for template_path in sorted(TEMPLATES_DIR.glob("*.html")):
        if template_path.name == "index.html":
            continue
        html = template_path.read_text(encoding="utf-8")
        assert HOME_EXTRAS_DOMAIN not in html, (
            f"Unexpected home-only domain {HOME_EXTRAS_DOMAIN} in {template_path.name}"
        )
        assert DESKTOP_WINDOW_DOMAIN not in html, (
            f"Unexpected home-only domain {DESKTOP_WINDOW_DOMAIN} in {template_path.name}"
        )
