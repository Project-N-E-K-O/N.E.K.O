"""Consolidated app-shell migration ratchet contracts.

Covers legacy directory removals, erasable TS invariants, domain-sources.json
contracts, template slot order, pages_router asset versioning, and built bundle
checks for avatar (base + home/desktop), interpage, ui, foundation, and
chat-host migrations.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import unquote

import pytest

from launcher_core.frontend_bundles import validate_frontend_bundles
from main_routers import pages_router
from tests.static_app_parts import load_domain_sources_manifest
from tests.support.shell_template import expand_init_domains

REPO_ROOT = Path(__file__).resolve().parents[2]
TS_APP_SHELL_SRC = REPO_ROOT / "frontend" / "app-shell" / "src"
TS_AVATAR_DIR = TS_APP_SHELL_SRC / "avatar"
TS_INTERPAGE_DIR = TS_APP_SHELL_SRC / "interpage"
TS_UI_DIR = TS_APP_SHELL_SRC / "ui"
TS_CHAT_HOST_DIR = TS_APP_SHELL_SRC / "chat-host"
SHARED_PROTOCOL_PATH = REPO_ROOT / "frontend" / "shared-contracts" / "chat-surface-protocol.ts"
DOMAIN_SOURCES_PATH = REPO_ROOT / "frontend" / "app-shell" / "domain-sources.json"
PET_SHELL_ENTRY = TS_APP_SHELL_SRC / "entries" / "pet-shell.ts"
CHAT_SHELL_ENTRY = TS_APP_SHELL_SRC / "entries" / "chat-shell.ts"
AVATAR_BASE_ENTRY = TS_APP_SHELL_SRC / "entries" / "avatar-buttons-base.ts"
PAGES_ROUTER_PATH = REPO_ROOT / "main_routers" / "pages_router.py"
DIST_APP_SHELL_DIR = REPO_ROOT / "static" / "dist" / "app-shell"
TEMPLATES_DIR = REPO_ROOT / "templates"
INDEX_TEMPLATE = TEMPLATES_DIR / "index.html"
CHAT_TEMPLATE = TEMPLATES_DIR / "chat.html"
MINIMIZED_PREVIEW_HTML = REPO_ROOT / "static" / "minimized-chat-message-preview.html"

LEGACY_AVATAR_DIR = REPO_ROOT / "static" / "avatar" / "avatar-ui-buttons"
LEGACY_INTERPAGE_DIR = REPO_ROOT / "static" / "app" / "app-interpage"
LEGACY_UI_DIR = REPO_ROOT / "static" / "app" / "app-ui"
LEGACY_CHAT_HOST_DIR = REPO_ROOT / "static" / "app" / "app-react-chat-window"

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

CAT_REGISTRY_DOMAIN = "cat-resource-registry"
AVATAR_BASE_DOMAIN = "avatar-ui-buttons-base"
HOME_EXTRAS_DOMAIN = "avatar-ui-buttons-home-extras"
DESKTOP_WINDOW_DOMAIN = "avatar-ui-buttons-desktop-window"
DESKTOP_WINDOW_REQUIRED_GLOBALS = [
    "_createNekoIdleDragSampleSession",
    "_recordNekoIdleDragSample",
    "_getNekoIdleDragReleaseVelocity",
]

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
ALL_HOME_DESKTOP_FILES = {**MIGRATED_HOME_EXTRAS, **MIGRATED_DESKTOP_WINDOW}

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
ALL_DELETED_AVATAR_JS_MAP: dict[str, str] = {
    **DELETED_BASE_JS_MAP,
    **ALL_HOME_DESKTOP_FILES,
}
EXPECTED_AVATAR_BASE_TS_MODULES = (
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

INTERPAGE_MODULES = (
    "bootstrap-resources-and-model-reload",
    "composer-voice-sync",
    "cross-window-broadcast-and-bridge",
    "guide-message-relay",
    "guide-overlay",
    "guide-targets",
    "listeners-and-api",
)
INTERPAGE_REQUIRED_GLOBALS = ["appState", "nekoCrossWindowBus", "YuiGuideCommon"]

UI_MODULES = (
    "bootstrap-goodbye-and-toasts",
    "model-display",
    "return-transitions",
    "return-window-drag",
    "surface-floating-controls",
    "wrapup-final-guards",
)
UI_REQUIRED_GLOBALS = ["appState"]

TERMINAL = ("app-readonly-lock", "app-terminal-control", "session-control-store")
COMMON = TERMINAL + (
    "cross-window-bus",
    "cross-window-chat-mirror",
    "app-state",
    "app-widget-interaction",
    "game-route-sync",
    "app-telemetry",
    "app",
    "visit-persona-panel",
)
FOUNDATION = COMMON + ("app-widget-mode",)
FOUNDATION_PAGES = {
    "index": ("pet-shell", FOUNDATION),
    "chat": ("chat-shell", COMMON),
    "drawing_guess": ("drawing-guess", ("app-state",)),
    "visit_persona": ("visit-persona", ("visit-persona-panel",)),
}

CHAT_HOST_CORE_DOMAIN = "chat-host-core"
CHAT_HOST_SURFACE_DOMAIN = "chat-host-surface"
CHAT_HOST_CORE_FILES = (
    ("yarn-ball.js", "frontend/app-shell/src/chat-host/yarn-ball.ts"),
    ("bootstrap-01-surface-protocol.js", "frontend/app-shell/src/chat-host/bootstrap-01-surface-protocol.ts"),
    ("bootstrap-02-shell-state-machine.js", "frontend/app-shell/src/chat-host/bootstrap-02-shell-state-machine.ts"),
    ("bootstrap-03-launch-coordinator.js", "frontend/app-shell/src/chat-host/bootstrap-03-launch-coordinator.ts"),
    ("bootstrap-state-and-geometry.js", "frontend/app-shell/src/chat-host/bootstrap-state-and-geometry.ts"),
    ("standalone-window-adapter.js", "frontend/app-shell/src/chat-host/standalone-window-adapter.ts"),
    ("game-lease-bridge.js", "frontend/app-shell/src/chat-host/game-lease-bridge.ts"),
)
CHAT_HOST_SURFACE_FILES = (
    ("geometry-and-messages.js", "frontend/app-shell/src/chat-host/geometry-and-messages.ts"),
    ("message-bundle-actions-and-prompts.js", "frontend/app-shell/src/chat-host/message-bundle-actions-and-prompts.ts"),
    ("minimize-and-idle-dock.js", "frontend/app-shell/src/chat-host/minimize-and-idle-dock.ts"),
    ("minimized-yarn-ball.js", "frontend/app-shell/src/chat-host/minimized-yarn-ball.ts"),
    ("minimized-message-preview.js", "frontend/app-shell/src/chat-host/minimized-message-preview.ts"),
    ("same-window-host.js", "frontend/app-shell/src/chat-host/same-window-host.ts"),
    ("legacy-desktop-shim.js", "frontend/app-shell/src/chat-host/legacy-desktop-shim.ts"),
)
CHAT_HOST_FEATURE_FILES = (
    ("minimized-message-view.js", "frontend/app-shell/src/chat-host/minimized-message-view.ts"),
    ("cat-local-chat-lexicon.js", "frontend/app-shell/src/chat-host/cat-local-chat-lexicon.ts"),
    ("cat-local-chat.js", "frontend/app-shell/src/chat-host/cat-local-chat.ts"),
    ("visit-chat.js", "frontend/app-shell/src/chat-host/visit-chat.ts"),
    ("resize-drag-and-api.js", "frontend/app-shell/src/chat-host/resize-drag-and-api.ts"),
)
VISIT_MODULES = [
    "frontend/app-shell/src/chat-host/visit-chat-messages.ts",
    "frontend/app-shell/src/chat-host/visit-chat-invitations.ts",
]
ALL_CHAT_HOST_FILES = (
    *CHAT_HOST_CORE_FILES,
    *CHAT_HOST_SURFACE_FILES,
    *CHAT_HOST_FEATURE_FILES,
)
HOST_DOMAINS = [
    CHAT_HOST_CORE_DOMAIN,
    CHAT_HOST_SURFACE_DOMAIN,
    "chat-host-features",
    "chat-host-api",
]


def _production_ts_files(directory: Path, *, recursive: bool = False) -> list[Path]:
    iterator = directory.rglob("*.ts") if recursive else directory.glob("*.ts")
    return sorted(path for path in iterator if not path.name.endswith(".test.ts"))


def _strip_ts_comments(source: str) -> str:
    no_block = re.sub(r"/\*[\s\S]*?\*/", "", source)
    return re.sub(r"(^|[^:\\])//[^\n]*", r"\1", no_block)


def _strip_named_function_block(source: str, fn_name: str) -> str:
    marker = f"function {fn_name}()"
    idx = source.find(marker)
    if idx < 0:
        return source
    brace_start = source.find("{", idx)
    if brace_start < 0:
        return source
    depth = 0
    for pos in range(brace_start, len(source)):
        ch = source[pos]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[:idx] + source[pos + 1 :]
    return source


def _bundle_path(name: str) -> str:
    return f"static/dist/app-shell/neko-{name}.iife.js"


def _assert_erasable_ts(rel_path: str, text: str, *, check_suppression: bool = False) -> None:
    assert not re.search(r"\beval\s*\(", text), f"eval() forbidden in {rel_path}"
    assert not re.search(r"\bnew\s+Function\s*\(", text), f"new Function() forbidden in {rel_path}"
    if check_suppression:
        assert not re.search(r"@ts-(?:ignore|nocheck|expect-error)\b", text), (
            f"TS suppression directive forbidden in {rel_path}"
        )
    assert not re.search(r"^\s*(?:export\s+)?(?:const\s+)?enum\s+", text, re.MULTILINE), (
        f"Non-erasable TS enum forbidden for Tier-4 compatibility in {rel_path}"
    )
    assert not re.search(r"^\s*(?:export\s+)?namespace\s+", text, re.MULTILINE), (
        f"Non-erasable TS namespace forbidden for Tier-4 compatibility in {rel_path}"
    )


def _assert_no_inline_shell_init(html: str, label: str) -> None:
    assert "__NEKO_APP_SHELL__" not in html, f"Inline __NEKO_APP_SHELL__ forbidden in {label}"
    assert "initDomain(" not in html, f"Inline initDomain() forbidden in {label}"


def _assert_pages_router_tracks_app_shell_dist(legacy_substr: str) -> None:
    router_text = PAGES_ROUTER_PATH.read_text(encoding="utf-8")
    assert legacy_substr not in router_text
    for artifact in EXPECTED_APP_SHELL_ARTIFACTS:
        assert artifact in router_text, f"Missing app-shell artifact in pages_router.py: {artifact}"
    assert router_text.count("*_APP_SHELL_ASSET_VERSION_PATHS") >= 2


# ---------------------------------------------------------------------------
# Avatar (home-extras, desktop-window, base, subpages)
# ---------------------------------------------------------------------------


def test_legacy_migrated_directories_are_removed():
    """Verify all migrated legacy classic-script directories are deleted."""
    for legacy_dir in (
        LEGACY_AVATAR_DIR,
        LEGACY_INTERPAGE_DIR,
        LEGACY_UI_DIR,
        LEGACY_CHAT_HOST_DIR,
    ):
        assert not legacy_dir.exists(), f"Legacy directory must be removed: {legacy_dir}"


def test_avatar_home_desktop_ts_modules_exist_and_stay_strictly_erasable():
    """Verify all 10 home/desktop TS modules exist and avoid unsafe/non-erasable syntax."""
    expected_ts_rels = sorted(
        [
            *ALL_HOME_DESKTOP_FILES.values(),
            "frontend/app-shell/src/avatar/home-extras/index.ts",
            "frontend/app-shell/src/avatar/desktop-window/index.ts",
        ]
    )
    actual_files: list[Path] = []
    for subdir in ("home-extras", "desktop-window"):
        target_dir = TS_AVATAR_DIR / subdir
        if target_dir.is_dir():
            actual_files.extend(_production_ts_files(target_dir, recursive=True))
    actual_ts_rels = sorted(path.relative_to(REPO_ROOT).as_posix() for path in actual_files)
    assert actual_ts_rels == expected_ts_rels

    for ts_rel in expected_ts_rels:
        _assert_erasable_ts(ts_rel, (REPO_ROOT / ts_rel).read_text(encoding="utf-8"))


def test_avatar_base_ts_modules_exist_and_stay_strictly_erasable():
    """Verify all avatar base TS modules exist, ban suppressions, and stay strictly erasable."""
    actual_rels: list[str] = []
    for subdir in ("cat-resource-registry", "floating-controls", "cat-playground"):
        target_dir = TS_AVATAR_DIR / subdir
        assert target_dir.is_dir(), f"Missing avatar TS directory: {target_dir}"
        actual_rels.extend(
            path.relative_to(REPO_ROOT).as_posix()
            for path in _production_ts_files(target_dir, recursive=True)
        )
    assert sorted(actual_rels) == sorted(EXPECTED_AVATAR_BASE_TS_MODULES)

    for rel_path in EXPECTED_AVATAR_BASE_TS_MODULES:
        _assert_erasable_ts(
            rel_path,
            (REPO_ROOT / rel_path).read_text(encoding="utf-8"),
            check_suppression=True,
        )


def test_domain_sources_and_entries_register_complete_avatar_contract():
    """Verify domain-sources.json mappings and shell registrations for all avatar domains."""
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
        for path in _production_ts_files(TS_AVATAR_DIR, recursive=True)
    )
    assert sorted(dir_entry["sources"]) == all_avatar_ts
    for source_rel in dir_entry["sources"]:
        assert (REPO_ROOT / source_rel).is_file(), f"Missing TS source: {source_rel}"

    for legacy_name, ts_rel in ALL_DELETED_AVATAR_JS_MAP.items():
        legacy_key = f"static/avatar/avatar-ui-buttons/{legacy_name}"
        assert manifest["files"][legacy_key] == ts_rel
        assert ts_rel in dir_entry["sources"]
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
    assert "registerAvatarUiButtonsHomeExtrasDomain" not in chat_entry_src
    assert "registerAvatarUiButtonsDesktopWindowDomain" not in chat_entry_src

    pet_entry_src = PET_SHELL_ENTRY.read_text(encoding="utf-8")
    assert "registerCatResourceRegistryDomain(registry)" in pet_entry_src
    assert "registerAvatarUiButtonsBaseDomain(registry)" in pet_entry_src
    assert "registerAvatarUiButtonsHomeExtrasDomain(registry)" in pet_entry_src
    assert "registerAvatarUiButtonsDesktopWindowDomain(registry)" in pet_entry_src


def test_pages_router_removed_legacy_glob_and_tracks_all_app_shell_bundles():
    """Verify pages_router.py removed _AVATAR_UI_BUTTON_ASSET_PATHS and versions all app-shell outputs."""
    router_src = PAGES_ROUTER_PATH.read_text(encoding="utf-8")
    assert "_AVATAR_UI_BUTTON_ASSET_PATHS" not in router_src
    assert "static/avatar/avatar-ui-buttons" not in router_src
    assert not hasattr(pages_router, "_AVATAR_UI_BUTTON_ASSET_PATHS")

    expected_app_shell_paths = {REPO_ROOT / rel for rel in EXPECTED_APP_SHELL_ARTIFACTS}
    assert set(pages_router._APP_SHELL_ASSET_VERSION_PATHS) == expected_app_shell_paths
    assert expected_app_shell_paths <= set(pages_router._YUI_GUIDE_ASSET_VERSION_PATHS)
    assert expected_app_shell_paths <= set(pages_router._REACT_CHAT_ASSET_VERSION_PATHS)
    assert set(pages_router._CHARACTER_CARD_MANAGER_JS_PATHS) <= set(
        pages_router._YUI_GUIDE_ASSET_VERSION_PATHS
    )


def test_templates_avatar_slot_order_isolation_and_zero_inline_init():
    """Verify avatar init slots across index.html, chat.html, and all 6 subpage templates."""
    for template_path in sorted(TEMPLATES_DIR.glob("*.html")):
        html = template_path.read_text(encoding="utf-8")
        assert "/static/avatar/avatar-ui-buttons/" not in html, (
            f"Legacy avatar-ui-buttons script tag leaked in {template_path.name}"
        )
        if template_path.name != "index.html":
            assert HOME_EXTRAS_DOMAIN not in html, (
                f"Unexpected home-only domain {HOME_EXTRAS_DOMAIN} in {template_path.name}"
            )
            assert DESKTOP_WINDOW_DOMAIN not in html, (
                f"Unexpected home-only domain {DESKTOP_WINDOW_DOMAIN} in {template_path.name}"
            )

    index_html = expand_init_domains(INDEX_TEMPLATE.read_text(encoding="utf-8"))
    _assert_no_inline_shell_init(index_html, "index.html")
    pet_bundle_tag = (
        '<script src="/static/dist/app-shell/neko-pet-shell.iife.js'
        '?v={{ static_asset_version }}"></script>'
    )
    head_match = re.search(r"<head\b[^>]*>(.*?)</head>", index_html, flags=re.DOTALL | re.IGNORECASE)
    assert head_match is not None
    assert pet_bundle_tag in head_match.group(1)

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
        < index_html.index('data-init-domain="app-desktop-window-sensing"')
        < index_html.index(desktop_init_tag)
        < index_html.index('data-init-domain="ui"')
    )

    chat_html = expand_init_domains(CHAT_TEMPLATE.read_text(encoding="utf-8"))
    _assert_no_inline_shell_init(chat_html, "chat.html")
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
        _assert_no_inline_shell_init(html, tpl_name)
        assert "/static/dist/app-shell/neko-pet-shell.iife.js" not in html
        assert "/static/dist/app-shell/neko-chat-shell.iife.js" not in html
        expected_bundle = (
            '<script src="/static/dist/app-shell/neko-avatar-buttons-base.iife.js'
            f'?v={version_expr}"></script>'
        )
        expected_init = (
            f'<script src="/static/dist/app-shell/init.js?v={version_expr}" '
            f'data-init-domain="{AVATAR_BASE_DOMAIN}"></script>'
        )
        assert html.count(expected_bundle) == 1
        assert html.count(expected_init) == 1
        assert html.index(expected_bundle) < html.index(expected_init)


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
        assert base_bundle.stat().st_size < pet_bundle.stat().st_size * 0.65, (
            f"neko-avatar-buttons-base.iife.js ({base_bundle.stat().st_size}B) grew too close "
            f"to neko-pet-shell.iife.js ({pet_bundle.stat().st_size}B)"
        )
        base_text = base_bundle.read_text(encoding="utf-8")
        for forbidden_domain in (
            HOME_EXTRAS_DOMAIN,
            DESKTOP_WINDOW_DOMAIN,
            "neko-interpage",
        ):
            assert forbidden_domain not in base_text
        report = validate_frontend_bundles(
            REPO_ROOT,
            exclude_bundles=("react-neko-chat", "plugin-manager"),
        )
        assert not report.issues, f"app-shell bundle validation issues: {report.issues}"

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
            if not (REPO_ROOT / src_path.lstrip("/")).is_file():
                missing_assets.append(f"{tpl_name} -> {src_path}")
    assert not missing_assets, f"Missing static script assets (404 risk): {missing_assets}"


# ---------------------------------------------------------------------------
# Interpage
# ---------------------------------------------------------------------------


def test_interpage_ts_modules_eliminate_legacy_part_bag_and_unsafe_eval():
    """Verify all 7 interpage TS modules exist with zero __appInterpageParts, I.*, or eval."""
    ts_files = _production_ts_files(TS_INTERPAGE_DIR)
    assert [p.stem for p in ts_files] == list(INTERPAGE_MODULES)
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
    for ts_path in _production_ts_files(TS_INTERPAGE_DIR):
        text = ts_path.read_text(encoding="utf-8")
        assert not re.search(r"\bopenWindow\s*\(\s*\)", text), (
            f"Bare openWindow() without source found in {ts_path.name}"
        )

    bridge_text = (TS_INTERPAGE_DIR / "cross-window-broadcast-and-bridge.ts").read_text(encoding="utf-8")
    relay_text = (TS_INTERPAGE_DIR / "guide-message-relay.ts").read_text(encoding="utf-8")
    bridge_matches = re.findall(r"host\.openWindow\s*\(\s*\{\s*source:\s*'tutorial'\s*\}\s*\)", bridge_text)
    relay_matches = re.findall(r"host\.openWindow\s*\(\s*\{\s*source:\s*'tutorial'\s*\}\s*\)", relay_text)
    assert len(bridge_matches) == 2
    assert len(relay_matches) == 1


def test_domain_sources_manifest_and_entries_register_interpage_contract():
    """Verify domain-sources.json, required globals, and both shell entrypoints for interpage."""
    manifest = json.loads(DOMAIN_SOURCES_PATH.read_text(encoding="utf-8"))
    assert manifest["version"] == 1
    domain_entry = manifest["domains"]["interpage"]
    assert domain_entry["bundle"] == "static/dist/app-shell/neko-pet-shell.iife.js"
    assert domain_entry["initScript"] == "static/dist/app-shell/init.js"
    assert domain_entry["requiresGlobals"] == INTERPAGE_REQUIRED_GLOBALS

    dir_entry = manifest["directories"]["static/app/app-interpage"]
    assert dir_entry["domain"] == "interpage"
    assert dir_entry["bundle"] == "static/dist/app-shell/neko-pet-shell.iife.js"
    assert dir_entry["initScript"] == "static/dist/app-shell/init.js"
    assert dir_entry["requiresGlobals"] == INTERPAGE_REQUIRED_GLOBALS
    assert dir_entry["sources"] == [f"frontend/app-shell/src/interpage/{name}.ts" for name in INTERPAGE_MODULES]

    for name in INTERPAGE_MODULES:
        legacy_key = f"static/app/app-interpage/{name}.js"
        ts_rel = f"frontend/app-shell/src/interpage/{name}.ts"
        assert manifest["files"][legacy_key] == ts_rel
        assert (REPO_ROOT / ts_rel).is_file()

    listeners_text = (TS_INTERPAGE_DIR / "listeners-and-api.ts").read_text(encoding="utf-8")
    for global_name in INTERPAGE_REQUIRED_GLOBALS:
        assert f"'{global_name}'" in listeners_text
    assert "registerInterpageDomain(registry)" in PET_SHELL_ENTRY.read_text(encoding="utf-8")
    assert "registerInterpageDomain(registry)" in CHAT_SHELL_ENTRY.read_text(encoding="utf-8")


def test_templates_use_zero_inline_app_shell_init_and_preserve_interpage_slot_order():
    """Verify index.html and chat.html mount bundles in head and interpage init.js after globals."""
    cases = (
        (INDEX_TEMPLATE, '<script src="/static/dist/app-shell/neko-pet-shell.iife.js?v={{ static_asset_version }}"></script>'),
        (CHAT_TEMPLATE, '<script src="/static/dist/app-shell/neko-chat-shell.iife.js?v={{ static_asset_version }}"></script>'),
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
        assert "/static/app/app-interpage/" not in html
        _assert_no_inline_shell_init(html, template_path.name)
        head_match = re.search(r"<head\b[^>]*>(.*?)</head>", html, flags=re.DOTALL | re.IGNORECASE)
        assert head_match is not None and bundle_tag in head_match.group(1)
        assert html.count(init_tag) == 1
        init_idx = html.index(init_tag)
        for pred in required_predecessor_tags:
            assert pred in html and html.index(pred) < init_idx


def test_pages_router_removes_legacy_interpage_glob_and_tracks_app_shell_dist():
    """Verify pages_router drops legacy app-interpage glob and versions all app-shell artifacts."""
    _assert_pages_router_tracks_app_shell_dist("static/app/app-interpage")


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------


def test_ui_ts_modules_eliminate_legacy_part_bag_and_unsafe_eval():
    """Verify all 6 UI TS modules exist with zero __appUiParts, I.*, or eval."""
    ts_files = _production_ts_files(TS_UI_DIR)
    assert [p.stem for p in ts_files] == list(UI_MODULES)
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
        assert token in surface_text
    model_display_text = (TS_UI_DIR / "model-display.ts").read_text(encoding="utf-8")
    assert "nekoYuiGuideLive2dPreparing" in model_display_text


def test_domain_sources_manifest_and_entries_register_ui_contract():
    """Verify domain-sources.json, required globals, and both shell entrypoints for ui."""
    manifest = json.loads(DOMAIN_SOURCES_PATH.read_text(encoding="utf-8"))
    assert manifest["version"] == 1
    domain_entry = manifest["domains"]["ui"]
    assert domain_entry["bundle"] == "static/dist/app-shell/neko-pet-shell.iife.js"
    assert domain_entry["initScript"] == "static/dist/app-shell/init.js"
    assert domain_entry["requiresGlobals"] == UI_REQUIRED_GLOBALS

    dir_entry = manifest["directories"]["static/app/app-ui"]
    assert dir_entry["domain"] == "ui"
    assert dir_entry["bundle"] == "static/dist/app-shell/neko-pet-shell.iife.js"
    assert dir_entry["initScript"] == "static/dist/app-shell/init.js"
    assert dir_entry["requiresGlobals"] == UI_REQUIRED_GLOBALS
    assert dir_entry["sources"] == [f"frontend/app-shell/src/ui/{name}.ts" for name in UI_MODULES]

    for name in UI_MODULES:
        legacy_key = f"static/app/app-ui/{name}.js"
        ts_rel = f"frontend/app-shell/src/ui/{name}.ts"
        assert manifest["files"][legacy_key] == ts_rel
        assert (REPO_ROOT / ts_rel).is_file()

    wrapup_text = (TS_UI_DIR / "wrapup-final-guards.ts").read_text(encoding="utf-8")
    for global_name in UI_REQUIRED_GLOBALS:
        assert f"'{global_name}'" in wrapup_text
    assert "registerUiDomain(registry)" in PET_SHELL_ENTRY.read_text(encoding="utf-8")
    assert "registerUiDomain(registry)" in CHAT_SHELL_ENTRY.read_text(encoding="utf-8")


def test_templates_use_zero_inline_ui_init_and_preserve_slot_order():
    """Verify index.html and chat.html load ui init.js after app-state and before downstream scripts."""
    cases = (
        (INDEX_TEMPLATE, '<script src="/static/dist/app-shell/neko-pet-shell.iife.js?v={{ static_asset_version }}"></script>'),
        (CHAT_TEMPLATE, '<script src="/static/dist/app-shell/neko-chat-shell.iife.js?v={{ static_asset_version }}"></script>'),
    )
    init_tag = (
        '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
        'data-init-domain="ui"></script>'
    )
    for template_path, bundle_tag in cases:
        html = expand_init_domains(template_path.read_text(encoding="utf-8"))
        assert "/static/app/app-ui/" not in html
        _assert_no_inline_shell_init(html, template_path.name)
        head_match = re.search(r"<head\b[^>]*>(.*?)</head>", html, flags=re.DOTALL | re.IGNORECASE)
        assert head_match is not None and bundle_tag in head_match.group(1)
        assert html.count(init_tag) == 1
        init_idx = html.index(init_tag)
        assert html.index('data-init-domain="app-state"') < init_idx
        for successor_tag in ('data-init-domain="app-chat-text-utils"', 'data-init-domain="interpage"'):
            assert init_idx < html.index(successor_tag)


def test_pages_router_removes_legacy_ui_glob_and_tracks_app_shell_dist():
    """Verify pages_router drops legacy app-ui glob and versions all app-shell artifacts."""
    _assert_pages_router_tracks_app_shell_dist("static/app/app-ui")


# ---------------------------------------------------------------------------
# Foundation
# ---------------------------------------------------------------------------


def test_foundation_paths_and_consuming_bundles_match_the_manifest():
    manifest = load_domain_sources_manifest()
    for domain in FOUNDATION:
        old = f"static/app/{domain}.js"
        source = f"frontend/app-shell/src/foundation/{domain}.ts"
        assert not (REPO_ROOT / old).exists()
        assert (REPO_ROOT / source).is_file()
        assert manifest["files"][old] == source
        entry = manifest["domains"][domain]
        if domain in TERMINAL:
            expected = [_bundle_path("terminal-boot")]
        else:
            expected = [_bundle_path(shell) for shell, names in FOUNDATION_PAGES.values() if domain in names]
        assert entry["bundle"] == expected[0]
        assert set(entry["bundles"]) == set(expected)
        assert entry["initScript"] == "static/dist/app-shell/init.js"


@pytest.mark.parametrize("page", tuple(FOUNDATION_PAGES))
def test_foundation_installs_at_the_classic_script_slots(page: str):
    shell, names = FOUNDATION_PAGES[page]
    html = expand_init_domains((TEMPLATES_DIR / f"{page}.html").read_text(encoding="utf-8"))
    tags = re.findall(r"<script\b[^>]*\bsrc=[^>]*>", html, re.I)
    bundle = f"/{_bundle_path(shell)}?v="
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
            assert "/static/dist/app-shell/init.js?v={{ static_asset_version" in tag
            activated.append(match[1])
    assert tuple(activated) == names

    boot = f'/{_bundle_path("terminal-boot")}?v={{{{ static_asset_version }}}}'
    if page in ("index", "chat"):
        assert "/static/debug-health.js?" in tags[0]
        assert sum(boot in tag for tag in tags) == 1
        assert boot in tags[1]
        assert bundle_index == 2 + len(TERMINAL)
        for tag, name in zip(tags[2:bundle_index], TERMINAL, strict=True):
            assert f'data-init-domain="{name}"' in tag
    else:
        assert all(_bundle_path(main) not in html for main in ("pet-shell", "chat-shell", "terminal-boot"))


# ---------------------------------------------------------------------------
# Chat Host Core
# ---------------------------------------------------------------------------


def test_private_host_context_does_not_publish_the_legacy_parts_bag():
    """Cover production callers outside both chat shells, including inline scripts."""
    skipped_dirs = {"node_modules", "dist", "build", "target", "vendor", "tests", "test", "__pycache__"}
    source_extensions = {".js", ".cjs", ".mjs", ".ts", ".tsx", ".jsx", ".html", ".vue", ".py"}
    for directory, dirs, filenames in os.walk(REPO_ROOT):
        dirs[:] = [name for name in dirs if not name.startswith(".") and name not in skipped_dirs]
        for name in filenames:
            path = Path(directory) / name
            if path.suffix not in source_extensions or ".test." in name or ".spec." in name:
                continue
            assert b"__appReactChatWindowParts" not in path.read_bytes(), path.relative_to(REPO_ROOT)


def test_private_host_context_keeps_checked_domain_bindings():
    """Catch installer casts that could bypass the compile-time contract tests."""
    typed_boundaries = {
        "context.ts",
        "host-contracts.ts",
        "layout-contracts.ts",
        "message-contracts.ts",
        "bootstrap-02-shell-state-machine.ts",
        "bootstrap-03-launch-coordinator.ts",
    }
    for path in _production_ts_files(TS_CHAT_HOST_DIR):
        source = _strip_ts_comments(path.read_text(encoding="utf-8"))
        if path.name in typed_boundaries:
            assert not re.search(r"\bany\b|\[\s*\w+\s*:\s*string\s*\]\s*:", source), path
        assert not re.search(
            r"\bas\s+(?:ChatHost(?:Bindings|Context|CoreParts)|ApiHost|MessageHost|LocalChatHost|VisitChatContext)\b"
            r"|\bI\s*:\s*(?:any\b|Record\s*<)"
            r"|\bI\s*=\s*(?:get|resolve)ChatHostContext\([^;\n]*\)\s+as\b"
            r"|\bnew\s+Proxy\s*\(",
            source,
        ), path
    bootstrap = (TS_CHAT_HOST_DIR / "bootstrap-state-and-geometry.ts").read_text(encoding="utf-8")
    core_parts = bootstrap.split("export interface ChatHostCoreParts {", 1)[1].split("\n}", 1)[0]
    assert not re.search(r"\bany\b|\[\s*\w+\s*:\s*string\s*\]", _strip_ts_comments(core_parts))


def test_new_chat_host_ts_modules_are_strictly_erasable_and_uphold_host_invariants():
    """Verify all chat-host TS files stay strictly erasable and obey geometry/hostKind invariants."""
    expected_chat_host_ts = sorted(
        [
            *(ts_rel for _, ts_rel in ALL_CHAT_HOST_FILES),
            *VISIT_MODULES,
            "frontend/app-shell/src/chat-host/visit-chat-types.ts",
            "frontend/app-shell/src/chat-host/context.ts",
            "frontend/app-shell/src/chat-host/host-contracts.ts",
            "frontend/app-shell/src/chat-host/layout-contracts.ts",
            "frontend/app-shell/src/chat-host/message-contracts.ts",
            "frontend/app-shell/src/chat-host/interactions.ts",
            "frontend/app-shell/src/chat-host/minimized-yarn-thread.ts",
            "frontend/app-shell/src/chat-host/face-typing-relay.ts",
            "frontend/app-shell/src/chat-host/seat-caption.ts",
            "frontend/app-shell/src/chat-host/index.ts",
            "frontend/app-shell/src/chat-host/surface.ts",
            "frontend/app-shell/src/chat-host/user-avatar.ts",
        ]
    )
    actual_chat_host_ts = sorted(
        path.relative_to(REPO_ROOT).as_posix() for path in _production_ts_files(TS_CHAT_HOST_DIR)
    )
    assert actual_chat_host_ts == expected_chat_host_ts
    assert SHARED_PROTOCOL_PATH.is_file()

    all_ts_rels = [*expected_chat_host_ts, SHARED_PROTOCOL_PATH.relative_to(REPO_ROOT).as_posix()]
    forbidden_geom_re = re.compile(
        r"\b(?:window|targetWindow|self|globalThis)\.(screenX|screenY|screenLeft|screenTop|outerWidth|outerHeight)\b"
    )
    forbidden_pet_re = re.compile(
        r"""hostKind\s*===?\s*['"]pet['"]|['"]pet['"]\s*===?\s*hostKind"""
    )
    for rel_path in all_ts_rels:
        raw = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
        cleaned = _strip_ts_comments(raw)
        assert "__appReactChatWindowParts" not in cleaned, rel_path
        _assert_erasable_ts(rel_path, cleaned)
        assert not re.search(r"@ts-(?:ignore|nocheck|expect-error)\b", raw), (
            f"TS suppression directive forbidden in {rel_path}"
        )
        geom_scan = (
            _strip_named_function_block(cleaned, "readLegacyStandaloneWindowBounds")
            if rel_path == "frontend/app-shell/src/chat-host/legacy-desktop-shim.ts"
            else cleaned
        )
        assert not forbidden_geom_re.search(geom_scan), f"Forbidden raw window geometry read in {rel_path}"
        assert not forbidden_pet_re.search(cleaned), f"Forbidden hostKind === 'pet' hardcode in {rel_path}"


def test_domain_sources_and_shell_entries_register_chat_host_core_cleanly():
    """Verify domain-sources.json mappings and pet/chat shell registrations for chat-host."""
    manifest = json.loads(DOMAIN_SOURCES_PATH.read_text(encoding="utf-8"))
    assert manifest["version"] == 1
    for domain_name in HOST_DOMAINS:
        domain_entry = manifest["domains"][domain_name]
        assert domain_entry["bundle"] == "static/dist/app-shell/neko-pet-shell.iife.js"
        assert domain_entry["bundles"] == [
            "static/dist/app-shell/neko-pet-shell.iife.js",
            "static/dist/app-shell/neko-chat-shell.iife.js",
        ]
        assert domain_entry["initScript"] == "static/dist/app-shell/init.js"
        assert domain_entry["requiresGlobals"] == []

    dir_entry = manifest["directories"]["static/app/app-react-chat-window"]
    assert dir_entry["domain"] == CHAT_HOST_CORE_DOMAIN
    assert dir_entry["domains"] == HOST_DOMAINS
    assert dir_entry["bundle"] == "static/dist/app-shell/neko-pet-shell.iife.js"
    assert dir_entry["bundles"] == [
        "static/dist/app-shell/neko-pet-shell.iife.js",
        "static/dist/app-shell/neko-chat-shell.iife.js",
    ]
    assert dir_entry["initScript"] == "static/dist/app-shell/init.js"
    assert dir_entry["requiresGlobals"] == []
    expected_sources = [ts_rel for _, ts_rel in ALL_CHAT_HOST_FILES]
    visit_idx = expected_sources.index("frontend/app-shell/src/chat-host/visit-chat.ts")
    expected_sources[visit_idx:visit_idx] = VISIT_MODULES
    assert dir_entry["sources"] == expected_sources

    for legacy_name, ts_rel in ALL_CHAT_HOST_FILES:
        legacy_key = f"static/app/app-react-chat-window/{legacy_name}"
        assert manifest["files"][legacy_key] == ts_rel
        assert (REPO_ROOT / ts_rel).is_file()

    pet_entry_text = PET_SHELL_ENTRY.read_text(encoding="utf-8")
    chat_entry_text = CHAT_SHELL_ENTRY.read_text(encoding="utf-8")
    for source in (pet_entry_text, chat_entry_text):
        assert "registerChatHostCoreDomain(registry)" in source
        assert "registerChatHostSurfaceDomain(registry)" in source
        assert "registerChatHostInteractionDomains(registry)" in source
    base_entry_text = AVATAR_BASE_ENTRY.read_text(encoding="utf-8")
    assert "chat-host" not in base_entry_text
    assert "registerChatHostCoreDomain" not in base_entry_text
    assert "registerChatHostSurfaceDomain" not in base_entry_text


def test_templates_activate_chat_host_core_without_inline_init_and_keep_order():
    """Verify index.html and chat.html load chat-host domains via zero-inline init.js in exact order."""
    init_tag = (
        '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
        f'data-init-domain="{CHAT_HOST_CORE_DOMAIN}"></script>'
    )
    surface_init_tag = (
        '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
        f'data-init-domain="{CHAT_HOST_SURFACE_DOMAIN}"></script>'
    )
    react_bundle_token = "/static/react/neko-chat/neko-chat-window.iife.js?v={{ react_chat_asset_version }}"
    for template_path, shell_bundle in (
        (INDEX_TEMPLATE, "/static/dist/app-shell/neko-pet-shell.iife.js?v={{ static_asset_version }}"),
        (CHAT_TEMPLATE, "/static/dist/app-shell/neko-chat-shell.iife.js?v={{ static_asset_version }}"),
    ):
        html = expand_init_domains(template_path.read_text(encoding="utf-8"))
        _assert_no_inline_shell_init(html, template_path.name)
        for legacy_name, _ in ALL_CHAT_HOST_FILES:
            assert f"/static/app/app-react-chat-window/{legacy_name}" not in html
        assert html.count(init_tag) == 1
        assert html.count(surface_init_tag) == 1
        for domain in HOST_DOMAINS:
            tag = (
                '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
                f'data-init-domain="{domain}"></script>'
            )
            assert html.count(tag) == 1
        assert (
            html.index(shell_bundle)
            < html.index(init_tag)
            < html.index(react_bundle_token)
            < html.index(surface_init_tag)
            < html.index('data-init-domain="chat-host-features"')
            < html.index('data-init-domain="visit-persona-panel"')
            < html.index('data-init-domain="chat-host-api"')
        )

    for template_path in sorted(TEMPLATES_DIR.glob("*.html")):
        if template_path.name in {"index.html", "chat.html"}:
            continue
        html = template_path.read_text(encoding="utf-8")
        assert all(domain not in html for domain in HOST_DOMAINS), template_path.name

    preview_html = MINIMIZED_PREVIEW_HTML.read_text(encoding="utf-8")
    assert "script-src 'self'" in preview_html
    assert re.findall(r"<script\b[^>]*>.*?</script>", preview_html, flags=re.I | re.S) == [
        '<script src="/static/dist/app-shell/neko-minimized-preview.iife.js"></script>',
        '<script src="/static/dist/app-shell/init.js" data-init-domain="minimized-message-view"></script>',
    ]


def test_built_app_shell_bundles_validate_cleanly_with_chat_host_core():
    """Verify built app-shell dist passes launcher_core validation when present."""
    pet_bundle = DIST_APP_SHELL_DIR / "neko-pet-shell.iife.js"
    chat_bundle = DIST_APP_SHELL_DIR / "neko-chat-shell.iife.js"
    if not pet_bundle.is_file() or not chat_bundle.is_file():
        return
    pet_text = pet_bundle.read_text(encoding="utf-8")
    chat_text = chat_bundle.read_text(encoding="utf-8")
    assert CHAT_HOST_CORE_DOMAIN in pet_text and CHAT_HOST_CORE_DOMAIN in chat_text
    assert CHAT_HOST_SURFACE_DOMAIN in pet_text and CHAT_HOST_SURFACE_DOMAIN in chat_text
    for source in (pet_text, chat_text):
        assert all(domain in source for domain in HOST_DOMAINS)
        assert "__appReactChatWindowParts" not in source
    report = validate_frontend_bundles(
        REPO_ROOT,
        exclude_bundles=("react-neko-chat", "plugin-manager"),
    )
    assert not report.issues, f"app-shell bundle validation issues: {report.issues}"
