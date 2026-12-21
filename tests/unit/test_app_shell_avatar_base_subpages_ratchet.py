"""Ratchet guards for Track 1B-C4c (complete deletion of legacy avatar-ui-buttons JS + unified app-shell cutover)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from tests.support.shell_template import expand_init_domains
from urllib.parse import unquote

from launcher_core.frontend_bundles import validate_frontend_bundles
from main_routers import pages_router

REPO_ROOT = Path(__file__).resolve().parents[2]
LEGACY_AVATAR_DIR = REPO_ROOT / "static" / "avatar" / "avatar-ui-buttons"
TS_AVATAR_DIR = REPO_ROOT / "frontend" / "app-shell" / "src" / "avatar"
DOMAIN_SOURCES_PATH = REPO_ROOT / "frontend" / "app-shell" / "domain-sources.json"
AVATAR_BASE_ENTRY = REPO_ROOT / "frontend" / "app-shell" / "src" / "entries" / "avatar-buttons-base.ts"
CHAT_SHELL_ENTRY = REPO_ROOT / "frontend" / "app-shell" / "src" / "entries" / "chat-shell.ts"
PET_SHELL_ENTRY = REPO_ROOT / "frontend" / "app-shell" / "src" / "entries" / "pet-shell.ts"
PAGES_ROUTER_PATH = REPO_ROOT / "main_routers" / "pages_router.py"
DIST_APP_SHELL_DIR = REPO_ROOT / "static" / "dist" / "app-shell"
TEMPLATES_DIR = REPO_ROOT / "templates"
INDEX_TEMPLATE = TEMPLATES_DIR / "index.html"
CHAT_TEMPLATE = TEMPLATES_DIR / "chat.html"

DELETED_BASE_JS_MAP: dict[str, str] = {
    "cat-resource-registry.js": "frontend/app-shell/src/avatar/cat-resource-registry/cat-resource-registry.ts",
    "core.js": "frontend/app-shell/src/avatar/floating-controls/core.ts",
    "idle-assets-and-question.js": "frontend/app-shell/src/avatar/cat-playground/idle-assets-and-question.ts",
    "idle-playground.js": "frontend/app-shell/src/avatar/cat-playground/idle-playground.ts",
    "idle-actions-and-audio.js": "frontend/app-shell/src/avatar/cat-playground/idle-actions-and-audio.ts",
    "idle-drag-and-subactions.js": "frontend/app-shell/src/avatar/cat-playground/idle-drag-and-subactions.ts",
    "idle-journey-and-presentation.js": "frontend/app-shell/src/avatar/cat-playground/idle-journey-and-presentation.ts",
    "idle-cat-mind-observations.js": "frontend/app-shell/src/avatar/cat-playground/idle-cat-mind-observations.ts",
    "methods-setup.js": "frontend/app-shell/src/avatar/floating-controls/methods-setup.ts",
    "methods-buttons.js": "frontend/app-shell/src/avatar/floating-controls/methods-buttons.ts",
    "methods-return.js": "frontend/app-shell/src/avatar/floating-controls/methods-return.ts",
    "methods-state-and-cleanup.js": "frontend/app-shell/src/avatar/floating-controls/methods-state-and-cleanup.ts",
}

DELETED_HOME_DESKTOP_JS_MAP: dict[str, str] = {
    "collision-deformation.js": "frontend/app-shell/src/avatar/home-extras/collision-deformation.ts",
    "edge-peek-controller.js": "frontend/app-shell/src/avatar/home-extras/edge-peek-controller.ts",
    "cat-edge-lift.js": "frontend/app-shell/src/avatar/home-extras/cat-edge-lift.ts",
    "cat-art-input.js": "frontend/app-shell/src/avatar/home-extras/cat-art-input.ts",
    "idle-desktop-window-gravity.js": "frontend/app-shell/src/avatar/desktop-window/idle-desktop-window-gravity.ts",
    "idle-desktop-window-interactions.js": "frontend/app-shell/src/avatar/desktop-window/idle-desktop-window-interactions.ts",
    "idle-desktop-window-top-edge.js": "frontend/app-shell/src/avatar/desktop-window/idle-desktop-window-top-edge.ts",
    "idle-desktop-window-edge-peek.js": "frontend/app-shell/src/avatar/desktop-window/idle-desktop-window-edge-peek.ts",
}

ALL_DELETED_AVATAR_JS_MAP: dict[str, str] = {
    **DELETED_BASE_JS_MAP,
    **DELETED_HOME_DESKTOP_JS_MAP,
}

EXPECTED_NEW_TS_MODULES = (
    "frontend/app-shell/src/avatar/cat-resource-registry/cat-resource-registry.ts",
    "frontend/app-shell/src/avatar/cat-resource-registry/index.ts",
    "frontend/app-shell/src/avatar/cat-playground/actions/action-state.ts",
    "frontend/app-shell/src/avatar/cat-playground/drag/animation.ts",
    "frontend/app-shell/src/avatar/cat-playground/drag/journey-state.ts",
    "frontend/app-shell/src/avatar/cat-playground/drag/presentation.ts",
    "frontend/app-shell/src/avatar/cat-playground/drag/return-controls.ts",
    "frontend/app-shell/src/avatar/cat-playground/interaction/action-events.ts",
    "frontend/app-shell/src/avatar/cat-playground/interaction/assets-and-sound.ts",
    "frontend/app-shell/src/avatar/cat-playground/interaction/question-mark.ts",
    "frontend/app-shell/src/avatar/cat-playground/interaction/runtime-gates.ts",
    "frontend/app-shell/src/avatar/cat-playground/journey/appearance.ts",
    "frontend/app-shell/src/avatar/cat-playground/journey/presentation-bridge.ts",
    "frontend/app-shell/src/avatar/cat-playground/journey/walk.ts",
    "frontend/app-shell/src/avatar/cat-playground/playground/physics.ts",
    "frontend/app-shell/src/avatar/cat-playground/playground/runtime.ts",
    "frontend/app-shell/src/avatar/cat-playground/playground/scene.ts",
    "frontend/app-shell/src/avatar/floating-controls/cat-resources.ts",
    "frontend/app-shell/src/avatar/floating-controls/viewport.ts",
    "frontend/app-shell/src/avatar/floating-controls/constants.ts",
    "frontend/app-shell/src/avatar/floating-controls/core.ts",
    "frontend/app-shell/src/avatar/floating-controls/index.ts",
    "frontend/app-shell/src/avatar/floating-controls/methods-buttons.ts",
    "frontend/app-shell/src/avatar/floating-controls/methods-return.ts",
    "frontend/app-shell/src/avatar/floating-controls/methods-setup.ts",
    "frontend/app-shell/src/avatar/floating-controls/methods-state-and-cleanup.ts",
    "frontend/app-shell/src/avatar/floating-controls/state.ts",
    "frontend/app-shell/src/avatar/cat-playground/idle-actions-and-audio.ts",
    "frontend/app-shell/src/avatar/cat-playground/idle-assets-and-question.ts",
    "frontend/app-shell/src/avatar/cat-playground/idle-cat-mind-observations.ts",
    "frontend/app-shell/src/avatar/cat-playground/idle-drag-and-subactions.ts",
    "frontend/app-shell/src/avatar/cat-playground/idle-journey-and-presentation.ts",
    "frontend/app-shell/src/avatar/cat-playground/idle-playground.ts",
)

SUBPAGE_VERSION_CONTRACTS: dict[str, str] = {
    "card_maker.html": "{{ static_asset_version | default('0') }}",
    "character_card_manager.html": "{{ static_asset_version | default('0') }}",
    "drawing_guess.html": "{{ static_asset_version }}",
    "live2d_parameter_editor.html": "{{ static_asset_version | default('0') }}",
    "model_manager.html": "{{ static_asset_version | default('0') }}",
    "soccer_demo.html": "{{ static_asset_version | default('0') }}",
}

ALL_TRANSITION_TEMPLATES = (
    "index.html",
    "chat.html",
    *SUBPAGE_VERSION_CONTRACTS.keys(),
)

CAT_REGISTRY_DOMAIN = "cat-resource-registry"
AVATAR_BASE_DOMAIN = "avatar-ui-buttons-base"
HOME_EXTRAS_DOMAIN = "avatar-ui-buttons-home-extras"
DESKTOP_WINDOW_DOMAIN = "avatar-ui-buttons-desktop-window"


def test_legacy_avatar_ui_buttons_directory_is_completely_deleted():
    """Ratchet: static/avatar/avatar-ui-buttons/ must not exist or resurrect any legacy JS files."""
    assert not LEGACY_AVATAR_DIR.exists(), (
        f"Legacy directory must be completely removed after 1B-C4c: {LEGACY_AVATAR_DIR}"
    )


def test_new_avatar_base_ts_modules_exist_and_stay_strictly_erasable():
    """Verify all 16 avatar base TS modules exist, ban eval/Function/ts-ignore, and stay strictly erasable."""
    actual_rels: list[str] = []
    for subdir in ("cat-resource-registry", "floating-controls", "cat-playground"):
        target_dir = TS_AVATAR_DIR / subdir
        assert target_dir.is_dir(), f"Missing avatar TS directory: {target_dir}"
        for path in target_dir.rglob("*.ts"):
            if not path.name.endswith(".test.ts"):
                actual_rels.append(path.relative_to(REPO_ROOT).as_posix())

    assert sorted(actual_rels) == sorted(EXPECTED_NEW_TS_MODULES)

    for rel_path in EXPECTED_NEW_TS_MODULES:
        text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
        assert not re.search(r"\beval\s*\(", text), f"eval() forbidden in {rel_path}"
        assert not re.search(r"\bnew\s+Function\s*\(", text), (
            f"new Function() forbidden in {rel_path}"
        )
        assert not re.search(r"@ts-(?:ignore|nocheck|expect-error)\b", text), (
            f"TS suppression directive forbidden in {rel_path}"
        )
        assert not re.search(r"^\s*(?:export\s+)?(?:const\s+)?enum\s+", text, re.MULTILINE), (
            f"Non-erasable TS enum forbidden for Tier-4 compatibility in {rel_path}"
        )
        assert not re.search(r"^\s*(?:export\s+)?namespace\s+", text, re.MULTILINE), (
            f"Non-erasable TS namespace forbidden for Tier-4 compatibility in {rel_path}"
        )


def test_domain_sources_and_entries_register_complete_avatar_directory_and_20_files():
    """Verify domain-sources.json maps static/avatar/avatar-ui-buttons directory and all 20 deleted JS files."""
    manifest = json.loads(DOMAIN_SOURCES_PATH.read_text(encoding="utf-8"))
    assert manifest["version"] == 1

    reg_entry = manifest["domains"][CAT_REGISTRY_DOMAIN]
    assert reg_entry["bundle"] == "static/dist/app-shell/neko-avatar-buttons-base.iife.js"
    assert reg_entry["bundles"] == [
        "static/dist/app-shell/neko-avatar-buttons-base.iife.js",
        "static/dist/app-shell/neko-chat-shell.iife.js",
        "static/dist/app-shell/neko-pet-shell.iife.js",
    ]
    assert reg_entry["initScript"] == "static/dist/app-shell/init.js"
    assert reg_entry["requiresGlobals"] == []

    base_entry = manifest["domains"][AVATAR_BASE_DOMAIN]
    assert base_entry["bundle"] == "static/dist/app-shell/neko-avatar-buttons-base.iife.js"
    assert base_entry["bundles"] == [
        "static/dist/app-shell/neko-avatar-buttons-base.iife.js",
        "static/dist/app-shell/neko-pet-shell.iife.js",
    ]
    assert base_entry["initScript"] == "static/dist/app-shell/init.js"
    assert base_entry["requiresGlobals"] == []

    dir_entry = manifest["directories"]["static/avatar/avatar-ui-buttons"]
    assert dir_entry["domain"] == AVATAR_BASE_DOMAIN
    assert dir_entry["bundle"] == "static/dist/app-shell/neko-avatar-buttons-base.iife.js"
    assert dir_entry["initScript"] == "static/dist/app-shell/init.js"
    assert dir_entry["requiresGlobals"] == []

    all_avatar_ts = sorted(
        path.relative_to(REPO_ROOT).as_posix()
        for path in TS_AVATAR_DIR.rglob("*.ts")
        if not path.name.endswith(".test.ts")
    )
    assert sorted(dir_entry["sources"]) == all_avatar_ts
    for source_rel in dir_entry["sources"]:
        assert (REPO_ROOT / source_rel).is_file(), f"Missing TS source: {source_rel}"

    for legacy_name, ts_rel in ALL_DELETED_AVATAR_JS_MAP.items():
        legacy_key = f"static/avatar/avatar-ui-buttons/{legacy_name}"
        assert manifest["files"][legacy_key] == ts_rel, (
            f"Missing or mismatched domain-sources file mapping for {legacy_key}"
        )
        assert ts_rel in dir_entry["sources"], (
            f"Mapped target {ts_rel} must be listed in directories['static/avatar/avatar-ui-buttons'].sources"
        )
        assert (REPO_ROOT / ts_rel).is_file()

    base_entry_src = AVATAR_BASE_ENTRY.read_text(encoding="utf-8")
    assert "registerCatResourceRegistryDomain(registry)" in base_entry_src
    assert "registerAvatarUiButtonsBaseDomain(registry)" in base_entry_src
    for forbidden in ("interpage", "wrapup-final-guards", "home-extras", "desktop-window"):
        assert forbidden not in base_entry_src, (
            f"Lightweight avatar-buttons-base entry must not import {forbidden!r}"
        )

    chat_entry_src = CHAT_SHELL_ENTRY.read_text(encoding="utf-8")
    assert "registerCatResourceRegistryDomain(registry)" in chat_entry_src
    assert "registerAvatarUiButtonsBaseDomain" not in chat_entry_src

    pet_entry_src = PET_SHELL_ENTRY.read_text(encoding="utf-8")
    assert "registerCatResourceRegistryDomain(registry)" in pet_entry_src
    assert "registerAvatarUiButtonsBaseDomain(registry)" in pet_entry_src


def test_pages_router_removed_legacy_glob_and_tracks_all_app_shell_bundles():
    """Verify pages_router.py removed _AVATAR_UI_BUTTON_ASSET_PATHS and versions all app-shell outputs."""
    router_src = PAGES_ROUTER_PATH.read_text(encoding="utf-8")
    assert "_AVATAR_UI_BUTTON_ASSET_PATHS" not in router_src
    assert "static/avatar/avatar-ui-buttons" not in router_src
    assert not hasattr(pages_router, "_AVATAR_UI_BUTTON_ASSET_PATHS")

    expected_app_shell_paths = {
        REPO_ROOT / "static/dist/app-shell/neko-pet-shell.iife.js",
        REPO_ROOT / "static/dist/app-shell/neko-chat-shell.iife.js",
        REPO_ROOT / "static/dist/app-shell/neko-avatar-buttons-base.iife.js",
        REPO_ROOT / "static/dist/app-shell/neko-minimized-preview.iife.js",
        REPO_ROOT / "static/dist/app-shell/neko-guide-core.iife.js",
        REPO_ROOT / "static/dist/app-shell/neko-chat-sync.iife.js",
        REPO_ROOT / "static/dist/app-shell/neko-drawing-guess.iife.js",
        REPO_ROOT / "static/dist/app-shell/neko-visit-persona.iife.js",
        REPO_ROOT / "static/dist/app-shell/neko-terminal-boot.iife.js",
        REPO_ROOT / "static/dist/app-shell/neko-prompt-shared.iife.js",
        REPO_ROOT / "static/dist/app-shell/neko-agent-hud.iife.js",
        REPO_ROOT / "static/dist/app-shell/neko-crop-overlay.iife.js",
        REPO_ROOT / "static/dist/app-shell/neko-screen-inspection.js",
        REPO_ROOT / "static/dist/app-shell/neko-settings-window.iife.js",
        REPO_ROOT / "static/dist/app-shell/neko-storage-location.iife.js",
        REPO_ROOT / "static/dist/app-shell/init.js",
    }
    assert set(pages_router._APP_SHELL_ASSET_VERSION_PATHS) == expected_app_shell_paths
    assert expected_app_shell_paths <= set(pages_router._YUI_GUIDE_ASSET_VERSION_PATHS)
    assert expected_app_shell_paths <= set(pages_router._REACT_CHAT_ASSET_VERSION_PATHS)
    assert set(pages_router._CHARACTER_CARD_MANAGER_JS_PATHS) <= set(
        pages_router._YUI_GUIDE_ASSET_VERSION_PATHS
    )


def test_all_templates_ban_legacy_avatar_ui_buttons_and_use_zero_inline_app_shell_tags():
    """Verify zero /static/avatar/avatar-ui-buttons/ references across all templates and exact init order."""
    for template_path in sorted(TEMPLATES_DIR.glob("*.html")):
        html = template_path.read_text(encoding="utf-8")
        assert "/static/avatar/avatar-ui-buttons/" not in html, (
            f"Legacy avatar-ui-buttons script tag leaked in {template_path.name}"
        )

    index_html = expand_init_domains(INDEX_TEMPLATE.read_text(encoding="utf-8"))
    assert "__NEKO_APP_SHELL__" not in index_html
    assert "initDomain(" not in index_html
    pet_bundle_tag = (
        '<script src="/static/dist/app-shell/neko-pet-shell.iife.js'
        '?v={{ static_asset_version }}"></script>'
    )
    reg_init_tag = (
        '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
        f'data-init-domain="{CAT_REGISTRY_DOMAIN}"></script>'
    )
    home_init_tag = (
        '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
        f'data-init-domain="{HOME_EXTRAS_DOMAIN}"></script>'
    )
    base_init_tag = (
        '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
        f'data-init-domain="{AVATAR_BASE_DOMAIN}"></script>'
    )
    desktop_init_tag = (
        '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
        f'data-init-domain="{DESKTOP_WINDOW_DOMAIN}"></script>'
    )
    for tag in (pet_bundle_tag, reg_init_tag, home_init_tag, base_init_tag, desktop_init_tag):
        assert index_html.count(tag) == 1, f"Expected exact once in index.html: {tag}"
    assert (
        index_html.index(pet_bundle_tag)
        < index_html.index(reg_init_tag)
        < index_html.index(home_init_tag)
        < index_html.index(base_init_tag)
        < index_html.index(desktop_init_tag)
    )

    chat_html = expand_init_domains(CHAT_TEMPLATE.read_text(encoding="utf-8"))
    assert "__NEKO_APP_SHELL__" not in chat_html
    assert "initDomain(" not in chat_html
    assert "/static/dist/app-shell/neko-avatar-buttons-base.iife.js" not in chat_html
    assert "/static/dist/app-shell/neko-pet-shell.iife.js" not in chat_html

    chat_bundle_tag = (
        '<script src="/static/dist/app-shell/neko-chat-shell.iife.js'
        '?v={{ static_asset_version }}"></script>'
    )
    chat_init_tag = (
        '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
        f'data-init-domain="{CAT_REGISTRY_DOMAIN}"></script>'
    )
    assert chat_html.count(chat_init_tag) == 1
    assert chat_html.index(chat_bundle_tag) < chat_html.index(chat_init_tag)

    for tpl_name, version_expr in SUBPAGE_VERSION_CONTRACTS.items():
        html = (TEMPLATES_DIR / tpl_name).read_text(encoding="utf-8")
        assert "__NEKO_APP_SHELL__" not in html, f"Inline registry access leaked in {tpl_name}"
        assert "initDomain(" not in html, f"Inline initDomain() leaked in {tpl_name}"
        assert "/static/dist/app-shell/neko-pet-shell.iife.js" not in html, (
            f"Subpage {tpl_name} must NOT pull in full neko-pet-shell.iife.js"
        )
        assert "/static/dist/app-shell/neko-chat-shell.iife.js" not in html, (
            f"Subpage {tpl_name} must NOT pull in neko-chat-shell.iife.js"
        )

        expected_bundle = (
            '<script src="/static/dist/app-shell/neko-avatar-buttons-base.iife.js'
            f'?v={version_expr}"></script>'
        )
        expected_init = (
            f'<script src="/static/dist/app-shell/init.js?v={version_expr}" '
            f'data-init-domain="{AVATAR_BASE_DOMAIN}"></script>'
        )
        assert html.count(expected_bundle) == 1, f"Missing or duplicate base bundle tag in {tpl_name}"
        assert html.count(expected_init) == 1, f"Missing or duplicate base init tag in {tpl_name}"
        assert html.index(expected_bundle) < html.index(expected_init), (
            f"Base bundle must load before init.js in {tpl_name}"
        )


def test_lightweight_base_bundle_size_and_zero_404_assets_across_all_8_templates():
    """Verify all 8 templates have zero missing /static scripts and built base bundle stays lightweight."""
    has_built_app_shell = (DIST_APP_SHELL_DIR / "neko-avatar-buttons-base.iife.js").is_file()

    if has_built_app_shell:
        base_bundle = DIST_APP_SHELL_DIR / "neko-avatar-buttons-base.iife.js"
        pet_bundle = DIST_APP_SHELL_DIR / "neko-pet-shell.iife.js"
        init_script = DIST_APP_SHELL_DIR / "init.js"
        assert base_bundle.stat().st_size > 0
        assert pet_bundle.is_file() and pet_bundle.stat().st_size > 0
        assert init_script.is_file() and init_script.stat().st_size > 0

        # Lightweight subpage bundle must stay significantly smaller than full pet-shell.
        assert base_bundle.stat().st_size < pet_bundle.stat().st_size * 0.65, (
            f"neko-avatar-buttons-base.iife.js ({base_bundle.stat().st_size}B) grew too close "
            f"to neko-pet-shell.iife.js ({pet_bundle.stat().st_size}B)"
        )

        base_text = base_bundle.read_text(encoding="utf-8")
        for forbidden_domain in (
            "avatar-ui-buttons-home-extras",
            "avatar-ui-buttons-desktop-window",
            "neko-interpage",
        ):
            assert forbidden_domain not in base_text, (
                f"Unexpected pet-shell token {forbidden_domain!r} found in lightweight base bundle"
            )

        # Verify launcher_core frontend bundle validator reports zero app-shell issues.
        report = validate_frontend_bundles(
            REPO_ROOT,
            exclude_bundles=("react-neko-chat", "plugin-manager"),
        )
        assert not report.issues, f"app-shell bundle validation issues: {report.issues}"

    # Every tracked static <script src="/static/..."> across all 8 transition templates must exist on disk.
    # Separately built gitignored bundles (/static/react/neko-chat/, and /static/dist/app-shell/ on pure-Python CI)
    # are excluded only when not built in the current checkout.
    static_script_re = re.compile(r'<script\b[^>]*\bsrc="(/static/[^"?#]+)')
    missing_assets: list[str] = []
    for tpl_name in ALL_TRANSITION_TEMPLATES:
        html = (TEMPLATES_DIR / tpl_name).read_text(encoding="utf-8")
        for match in static_script_re.finditer(html):
            raw_src = match.group(1)
            if "{{" in raw_src or "{%" in raw_src:
                continue
            src_path = unquote(raw_src)
            if src_path.startswith("/static/react/neko-chat/"):
                continue
            if not has_built_app_shell and src_path.startswith("/static/dist/app-shell/"):
                continue
            disk_path = REPO_ROOT / src_path.lstrip("/")
            if not disk_path.is_file():
                missing_assets.append(f"{tpl_name} -> {src_path}")

    assert not missing_assets, f"Missing static script assets (404 risk): {missing_assets}"
