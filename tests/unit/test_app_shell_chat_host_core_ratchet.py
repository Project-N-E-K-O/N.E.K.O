"""Ratchet guards for the complete app-shell chat-host migration."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from launcher_core.frontend_bundles import validate_frontend_bundles
from tests.support.shell_template import expand_init_domains

REPO_ROOT = Path(__file__).resolve().parents[2]
LEGACY_CHAT_HOST_DIR = REPO_ROOT / "static" / "app" / "app-react-chat-window"
TS_CHAT_HOST_DIR = REPO_ROOT / "frontend" / "app-shell" / "src" / "chat-host"
SHARED_PROTOCOL_PATH = REPO_ROOT / "frontend" / "shared-contracts" / "chat-surface-protocol.ts"
DOMAIN_SOURCES_PATH = REPO_ROOT / "frontend" / "app-shell" / "domain-sources.json"
PET_SHELL_ENTRY = REPO_ROOT / "frontend" / "app-shell" / "src" / "entries" / "pet-shell.ts"
CHAT_SHELL_ENTRY = REPO_ROOT / "frontend" / "app-shell" / "src" / "entries" / "chat-shell.ts"
AVATAR_BASE_ENTRY = REPO_ROOT / "frontend" / "app-shell" / "src" / "entries" / "avatar-buttons-base.ts"
DIST_APP_SHELL_DIR = REPO_ROOT / "static" / "dist" / "app-shell"
TEMPLATES_DIR = REPO_ROOT / "templates"
INDEX_TEMPLATE = TEMPLATES_DIR / "index.html"
CHAT_TEMPLATE = TEMPLATES_DIR / "chat.html"
MINIMIZED_PREVIEW_HTML = REPO_ROOT / "static" / "minimized-chat-message-preview.html"

CHAT_HOST_CORE_DOMAIN = "chat-host-core"
CHAT_HOST_SURFACE_DOMAIN = "chat-host-surface"

MIGRATED_FILES_ORDERED = (
    ("yarn-ball.js", "frontend/app-shell/src/chat-host/yarn-ball.ts"),
    (
        "bootstrap-01-surface-protocol.js",
        "frontend/app-shell/src/chat-host/bootstrap-01-surface-protocol.ts",
    ),
    (
        "bootstrap-02-shell-state-machine.js",
        "frontend/app-shell/src/chat-host/bootstrap-02-shell-state-machine.ts",
    ),
    (
        "bootstrap-03-launch-coordinator.js",
        "frontend/app-shell/src/chat-host/bootstrap-03-launch-coordinator.ts",
    ),
    (
        "bootstrap-state-and-geometry.js",
        "frontend/app-shell/src/chat-host/bootstrap-state-and-geometry.ts",
    ),
    (
        "standalone-window-adapter.js",
        "frontend/app-shell/src/chat-host/standalone-window-adapter.ts",
    ),
    (
        "game-lease-bridge.js",
        "frontend/app-shell/src/chat-host/game-lease-bridge.ts",
    ),
)

SURFACE_MIGRATED_FILES_ORDERED = (
    ("geometry-and-messages.js", "frontend/app-shell/src/chat-host/geometry-and-messages.ts"),
    (
        "message-bundle-actions-and-prompts.js",
        "frontend/app-shell/src/chat-host/message-bundle-actions-and-prompts.ts",
    ),
    (
        "minimize-and-idle-dock.js",
        "frontend/app-shell/src/chat-host/minimize-and-idle-dock.ts",
    ),
    (
        "minimized-yarn-ball.js",
        "frontend/app-shell/src/chat-host/minimized-yarn-ball.ts",
    ),
    (
        "minimized-message-preview.js",
        "frontend/app-shell/src/chat-host/minimized-message-preview.ts",
    ),
    (
        "same-window-host.js",
        "frontend/app-shell/src/chat-host/same-window-host.ts",
    ),
    (
        "legacy-desktop-shim.js",
        "frontend/app-shell/src/chat-host/legacy-desktop-shim.ts",
    ),
)

FEATURE_FILES_ORDERED = (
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
ALL_MIGRATED_FILES_ORDERED = (
    *MIGRATED_FILES_ORDERED, *SURFACE_MIGRATED_FILES_ORDERED, *FEATURE_FILES_ORDERED,
)
HOST_DOMAINS = [CHAT_HOST_CORE_DOMAIN, CHAT_HOST_SURFACE_DOMAIN, "chat-host-features", "chat-host-api"]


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


def test_legacy_host_directory_was_removed():
    assert not LEGACY_CHAT_HOST_DIR.exists()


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
        "context.ts", "host-contracts.ts", "layout-contracts.ts", "message-contracts.ts",
        "bootstrap-02-shell-state-machine.ts", "bootstrap-03-launch-coordinator.ts",
    }
    for path in TS_CHAT_HOST_DIR.glob("*.ts"):
        if path.name.endswith(".test.ts"):
            continue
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
    """Verify all chat-host TS files stay strictly erasable and obey V3-6 / Appendix #8 invariants."""
    expected_chat_host_ts = sorted(
        [
            *(ts_rel for _, ts_rel in ALL_MIGRATED_FILES_ORDERED),
            *VISIT_MODULES,
            "frontend/app-shell/src/chat-host/visit-chat-types.ts",
            "frontend/app-shell/src/chat-host/context.ts",
            "frontend/app-shell/src/chat-host/host-contracts.ts",
            "frontend/app-shell/src/chat-host/layout-contracts.ts",
            "frontend/app-shell/src/chat-host/message-contracts.ts",
            "frontend/app-shell/src/chat-host/interactions.ts",
            "frontend/app-shell/src/chat-host/minimized-yarn-thread.ts",
            "frontend/app-shell/src/chat-host/index.ts",
            "frontend/app-shell/src/chat-host/surface.ts",
            "frontend/app-shell/src/chat-host/user-avatar.ts",
        ]
    )
    actual_chat_host_ts = sorted(
        path.relative_to(REPO_ROOT).as_posix()
        for path in TS_CHAT_HOST_DIR.glob("*.ts")
        if not path.name.endswith(".test.ts")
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
        assert not re.search(r"\beval\s*\(", cleaned), f"eval() forbidden in {rel_path}"
        assert not re.search(r"\bnew\s+Function\s*\(", cleaned), (
            f"new Function() forbidden in {rel_path}"
        )
        assert not re.search(r"@ts-(?:ignore|nocheck|expect-error)\b", raw), (
            f"TS suppression directive forbidden in {rel_path}"
        )
        assert not re.search(r"^\s*(?:export\s+)?(?:const\s+)?enum\s+", cleaned, re.MULTILINE), (
            f"Non-erasable TS enum forbidden for Tier-4 compatibility in {rel_path}"
        )
        assert not re.search(r"^\s*(?:export\s+)?namespace\s+", cleaned, re.MULTILINE), (
            f"Non-erasable TS namespace forbidden for Tier-4 compatibility in {rel_path}"
        )
        geom_scan = (
            _strip_named_function_block(cleaned, "readLegacyStandaloneWindowBounds")
            if rel_path == "frontend/app-shell/src/chat-host/legacy-desktop-shim.ts"
            else cleaned
        )
        assert not forbidden_geom_re.search(geom_scan), (
            f"Forbidden raw window geometry read in {rel_path}"
        )
        assert not forbidden_pet_re.search(cleaned), (
            f"Forbidden hostKind === 'pet' hardcode in {rel_path}"
        )


def test_domain_sources_and_shell_entries_register_chat_host_core_cleanly():
    """Verify domain-sources.json mappings and pet/chat shell registrations."""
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
    expected_sources = [ts_rel for _, ts_rel in ALL_MIGRATED_FILES_ORDERED]
    visit_idx = expected_sources.index("frontend/app-shell/src/chat-host/visit-chat.ts")
    expected_sources[visit_idx:visit_idx] = VISIT_MODULES
    assert dir_entry["sources"] == expected_sources

    for legacy_name, ts_rel in ALL_MIGRATED_FILES_ORDERED:
        legacy_key = f"static/app/app-react-chat-window/{legacy_name}"
        assert manifest["files"][legacy_key] == ts_rel
        assert (REPO_ROOT / ts_rel).is_file()

    pet_entry_text = PET_SHELL_ENTRY.read_text(encoding="utf-8")
    chat_entry_text = CHAT_SHELL_ENTRY.read_text(encoding="utf-8")
    assert "registerChatHostCoreDomain(registry)" in pet_entry_text
    assert "registerChatHostSurfaceDomain(registry)" in pet_entry_text
    assert "registerChatHostCoreDomain(registry)" in chat_entry_text
    assert "registerChatHostSurfaceDomain(registry)" in chat_entry_text
    for source in (pet_entry_text, chat_entry_text):
        assert "registerChatHostInteractionDomains(registry)" in source
    base_entry_text = AVATAR_BASE_ENTRY.read_text(encoding="utf-8")
    assert "chat-host" not in base_entry_text
    assert "registerChatHostCoreDomain" not in base_entry_text
    assert "registerChatHostSurfaceDomain" not in base_entry_text


def test_templates_activate_chat_host_core_without_inline_init_and_keep_order():
    """Verify index.html and chat.html load chat-host-core and chat-host-surface via zero-inline init.js in exact order."""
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
        assert "__NEKO_APP_SHELL__" not in html
        assert "initDomain(" not in html
        for legacy_name, _ in ALL_MIGRATED_FILES_ORDERED:
            assert f"/static/app/app-react-chat-window/{legacy_name}" not in html, (
                f"Deleted legacy script still referenced in {template_path.name}: {legacy_name}"
            )
        assert html.count(init_tag) == 1, f"Expected single chat-host-core init tag in {template_path.name}"
        assert html.count(surface_init_tag) == 1, f"Expected single chat-host-surface init tag in {template_path.name}"
        shell_idx = html.index(shell_bundle)
        init_idx = html.index(init_tag)
        react_idx = html.index(react_bundle_token)
        surface_idx = html.index(surface_init_tag)
        for domain in HOST_DOMAINS:
            tag = (
                '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
                f'data-init-domain="{domain}"></script>'
            )
            assert html.count(tag) == 1
        features_idx = html.index('data-init-domain="chat-host-features"')
        persona_idx = html.index('data-init-domain="visit-persona-panel"')
        api_idx = html.index('data-init-domain="chat-host-api"')
        assert shell_idx < init_idx < react_idx < surface_idx < features_idx < persona_idx < api_idx

    # Subpage templates must not activate chat-host-core or chat-host-surface.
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
    assert CHAT_HOST_CORE_DOMAIN in pet_text
    assert CHAT_HOST_CORE_DOMAIN in chat_text
    assert CHAT_HOST_SURFACE_DOMAIN in pet_text
    assert CHAT_HOST_SURFACE_DOMAIN in chat_text
    for source in (pet_text, chat_text):
        assert all(domain in source for domain in HOST_DOMAINS)
        assert "__appReactChatWindowParts" not in source

    report = validate_frontend_bundles(
        REPO_ROOT,
        exclude_bundles=("react-neko-chat", "plugin-manager"),
    )
    assert not report.issues, f"app-shell bundle validation issues: {report.issues}"
