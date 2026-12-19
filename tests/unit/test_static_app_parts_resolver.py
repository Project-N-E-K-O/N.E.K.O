"""Contract tests for app-shell 1B-C0 test bridges, entry alignment, and CI wiring."""

from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from main_routers import pages_router
from tests.node_harness import run_node_script
from tests.static_app_parts import (
    add_js_parts,
    add_migrated_domain_bundle,
    domain_source_paths,
    js_part_paths,
    load_domain_sources_manifest,
    read_js_parts,
    read_path_or_parts,
    resolve_migrated_part_path,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
EXPECTED_APP_SHELL_BUNDLES = (
    "neko-pet-shell.iife.js",
    "neko-chat-shell.iife.js",
    "neko-avatar-buttons-base.iife.js",
    "neko-minimized-preview.iife.js",
    "neko-guide-core.iife.js",
    "neko-chat-sync.iife.js",
    "neko-drawing-guess.iife.js",
    "neko-visit-persona.iife.js",
    "neko-terminal-boot.iife.js",
    "neko-prompt-shared.iife.js",
    "neko-agent-hud.iife.js",
    "neko-crop-overlay.iife.js",
    "neko-screen-inspection.js",
    "neko-settings-window.iife.js",
    "neko-storage-location.iife.js",
    "init.js",
)


class _FakePlaywrightPage:
    def __init__(self) -> None:
        self.script_tags: list[str] = []
        self.evaluations: list[tuple[str, Any]] = []

    def add_script_tag(self, *, path: str) -> None:
        self.script_tags.append(path)

    def evaluate(self, expression: str, arg: Any = None) -> Any:
        self.evaluations.append((expression, arg))
        return True


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_repo_domain_sources_manifest_is_valid() -> None:
    manifest = load_domain_sources_manifest()
    assert manifest["version"] == 1
    assert isinstance(manifest["domains"], dict)
    assert isinstance(manifest["directories"], dict)
    assert isinstance(manifest["files"], dict)


def test_python_resolver_reads_migrated_ts_sources_even_after_legacy_dir_removed(
    tmp_path: Path,
) -> None:
    ts_dir = tmp_path / "frontend" / "app-shell" / "src" / "interpage"
    ts_dir.mkdir(parents=True)
    part_a = ts_dir / "alpha.ts"
    part_b = ts_dir / "beta.ts"
    part_a.write_text("export interface Alpha { id: string }\nexport const A = 1 as const;\n", encoding="utf-8")
    part_b.write_text("export function pick<T extends { id: string }>(x: T): string { return x.id; }\n", encoding="utf-8")

    manifest_path = tmp_path / "frontend" / "app-shell" / "domain-sources.json"
    manifest_path.write_text(
        json.dumps(
            {
                "version": 1,
                "domains": {
                    "interpage": {
                        "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
                        "initScript": "static/dist/app-shell/init.js",
                    }
                },
                "directories": {
                    "static/app/app-interpage": {
                        "domain": "interpage",
                        "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
                        "initScript": "static/dist/app-shell/init.js",
                        "sources": [
                            "frontend/app-shell/src/interpage/alpha.ts",
                            "frontend/app-shell/src/interpage/beta.ts",
                        ],
                    }
                },
                "files": {
                    "static/app/app-interpage/beta.js": "frontend/app-shell/src/interpage/beta.ts"
                },
            }
        ),
        encoding="utf-8",
    )

    legacy_dir = tmp_path / "static" / "app" / "app-interpage"
    assert not legacy_dir.exists()

    paths = domain_source_paths(legacy_dir, repo_root=tmp_path, manifest_path=manifest_path)
    assert paths == (part_a.resolve(), part_b.resolve())

    with pytest.raises(AssertionError, match="only returns legacy .js files"):
        js_part_paths(legacy_dir, repo_root=tmp_path, manifest_path=manifest_path)

    combined = read_js_parts(legacy_dir, repo_root=tmp_path, manifest_path=manifest_path)
    assert "export interface Alpha" in combined
    assert "function pick<T extends" in combined

    via_path_or_parts = read_path_or_parts(
        legacy_dir, repo_root=tmp_path, manifest_path=manifest_path
    )
    assert via_path_or_parts == combined

    legacy_file = legacy_dir / "beta.js"
    assert resolve_migrated_part_path(
        legacy_file, repo_root=tmp_path, manifest_path=manifest_path
    ) == part_b.resolve()
    assert "function pick<T extends" in read_path_or_parts(
        legacy_file, repo_root=tmp_path, manifest_path=manifest_path
    )


def test_python_resolver_supports_hybrid_migrated_and_manifest_parts(
    tmp_path: Path,
) -> None:
    ts_file = tmp_path / "frontend" / "app-shell" / "src" / "chat-host" / "core.ts"
    ts_file.parent.mkdir(parents=True)
    ts_file.write_text("export const coreReady = true;\n", encoding="utf-8")

    legacy_dir = tmp_path / "static" / "app" / "app-react-chat-window"
    legacy_dir.mkdir(parents=True)
    remaining_js = legacy_dir / "tail.js"
    remaining_js.write_text("window.__tail = 1;\n", encoding="utf-8")
    (legacy_dir / "parts-manifest.json").write_text(
        json.dumps({"version": 1, "parts": ["tail.js"]}),
        encoding="utf-8",
    )

    manifest_path = tmp_path / "frontend" / "app-shell" / "domain-sources.json"
    manifest_path.write_text(
        json.dumps(
            {
                "version": 1,
                "domains": {},
                "directories": {
                    "static/app/app-react-chat-window": {
                        "domain": "chat-host-core",
                        "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
                        "sources": ["frontend/app-shell/src/chat-host/core.ts"],
                    }
                },
                "files": {},
            }
        ),
        encoding="utf-8",
    )

    paths = domain_source_paths(legacy_dir, repo_root=tmp_path, manifest_path=manifest_path)
    assert paths == (ts_file.resolve(), remaining_js)
    with pytest.raises(AssertionError, match="only returns legacy .js files"):
        js_part_paths(legacy_dir, repo_root=tmp_path, manifest_path=manifest_path)


def test_add_js_parts_injects_built_bundle_and_refuses_missing_or_ts_sources(
    tmp_path: Path,
) -> None:
    ts_file = tmp_path / "frontend" / "app-shell" / "src" / "ui" / "mod.ts"
    ts_file.parent.mkdir(parents=True)
    ts_file.write_text("export const uiVersion: number = 1;\n", encoding="utf-8")

    bundle = tmp_path / "static" / "dist" / "app-shell" / "neko-pet-shell.iife.js"
    init_js = tmp_path / "static" / "dist" / "app-shell" / "init.js"
    manifest_path = tmp_path / "frontend" / "app-shell" / "domain-sources.json"
    manifest_path.write_text(
        json.dumps(
            {
                "version": 1,
                "domains": {
                    "ui": {
                        "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
                        "initScript": "static/dist/app-shell/init.js",
                    }
                },
                "directories": {
                    "static/app/app-ui": {
                        "domains": ["ui", "ui-extras"],
                        "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
                        "initScript": "static/dist/app-shell/init.js",
                        "sources": ["frontend/app-shell/src/ui/mod.ts"],
                    }
                },
                "files": {},
            }
        ),
        encoding="utf-8",
    )

    legacy_dir = tmp_path / "static" / "app" / "app-ui"
    page = _FakePlaywrightPage()

    # Missing built bundle must fail loudly with build instructions.
    with pytest.raises(AssertionError, match="npm ci && npm run build --workspace frontend/app-shell"):
        add_js_parts(page, legacy_dir, repo_root=tmp_path, manifest_path=manifest_path)
    with pytest.raises(AssertionError, match="npm ci && npm run build --workspace frontend/app-shell"):
        add_migrated_domain_bundle(
            page, "ui", repo_root=tmp_path, manifest_path=manifest_path
        )

    # Attempting to pass a .ts file as bundle_path must be rejected before Chromium sees it.
    with pytest.raises(AssertionError, match="Refusing to inject TypeScript source"):
        add_migrated_domain_bundle(page, "ui", bundle_path=ts_file)

    # Once built bundles exist, add_js_parts injects only the built IIFE and activates domains.
    bundle.parent.mkdir(parents=True, exist_ok=True)
    bundle.write_text("(function(){})();\n", encoding="utf-8")
    init_js.write_text("(function(){})();\n", encoding="utf-8")

    add_js_parts(page, legacy_dir, repo_root=tmp_path, manifest_path=manifest_path)
    assert page.script_tags == [str(bundle.resolve())]
    assert all(not tag.endswith(".ts") for tag in page.script_tags)
    assert [arg for _, arg in page.evaluations] == ["ui", "ui-extras"]

    page2 = _FakePlaywrightPage()
    add_migrated_domain_bundle(
        page2, "ui", repo_root=tmp_path, manifest_path=manifest_path
    )
    assert page2.script_tags == [str(bundle.resolve())]
    assert [arg for _, arg in page2.evaluations] == ["ui"]


def test_workspace_tool_resolution_honors_hoisting_and_package_overrides(tmp_path: Path) -> None:
    """Exercise resolution separately from compilation, including in source-only CI."""
    node_path = shutil.which("node")
    if not node_path:
        pytest.skip("Node.js is required")

    shell = tmp_path / "frontend/app-shell"
    chat = tmp_path / "frontend/react-neko-chat"
    for package in (tmp_path, shell, chat):
        package.mkdir(parents=True, exist_ok=True)
        (package / "package.json").write_text('{"private": true}', encoding="utf-8")

    # Fixture packages identify their install location. Compilation of the real
    # TS leaves and shared modules below still uses esbuild or Node's own loader.
    for root, label in ((tmp_path, "root"), (chat, "chat")):
        dep = root / "node_modules/esbuild"
        dep.mkdir(parents=True)
        (dep / "index.js").write_text(
            f"module.exports = {{ source: {json.dumps(label)}, transformSync() {{ throw Error('resolver only'); }} }};\n",
            encoding="utf-8",
        )
    script = r"""
const assert = require('node:assert/strict');
const path = require('node:path');
const utils = require(__UTILS__);
const repoRoot = __TMP_ROOT__;
const missing = path.join(repoRoot, 'missing.json');
const resolve = (opts = {}) => utils.resolveEsbuild({ repoRoot, nodePath: '', ...opts });
assert.equal(resolve().source, 'root');
assert.equal(resolve({ appShellPackageJson: missing }).source, 'chat');
const disabled = { appShellPackageJson: missing, reactChatPackageJson: missing };
assert.equal(resolve({ ...disabled, nodePath: path.join(repoRoot, 'node_modules') }).source, 'root');
assert.throws(() => resolve(disabled), /Unable to resolve "esbuild".*npm ci.*repository root/);
"""
    script = script.replace("__UTILS__", json.dumps(str(REPO_ROOT / "static/app-part-test-utils.cjs")))
    result = run_node_script(node_path, script.replace("__TMP_ROOT__", json.dumps(str(tmp_path))), rerun_safe=True)
    assert result.returncode == 0, result.stderr or result.stdout


@pytest.fixture(scope="module")
def node_with_ts() -> str:
    """Node 22.12 needs esbuild. Later releases also support source-only checkouts."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required")
    helper = json.dumps(str(REPO_ROOT / "static/app-part-test-utils.cjs"))
    probe = run_node_script(
        node,
        f"const utils = require({helper});\n"
        "if (typeof require('node:module').stripTypeScriptTypes !== 'function') {\n"
        "  try { utils.resolveEsbuild(); } catch { process.exit(2); }\n"
        "}",
        rerun_safe=True,
    )
    if probe.returncode == 2:
        pytest.skip("TypeScript execution requires esbuild or Node.js >=22.13.0")
    assert probe.returncode == 0, probe.stderr or probe.stdout
    return node


def test_shared_workspace_sources_in_a_single_vm(tmp_path: Path, node_with_ts: str) -> None:
    """Workspace imports use the checkout's TS, even without npm links or when a second repo has them."""
    shell = tmp_path / "frontend/app-shell"
    shell.mkdir(parents=True)
    for workspace, file in (
        ("shared-contracts", "index.ts"),
        ("shared-contracts", "chat-surface-protocol.ts"),
        ("shared-contracts", "desktop-contract.v1.json"),
        ("shared-yui-guide", "protocol.ts"),
    ):
        target = tmp_path / "frontend" / workspace / file
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / "frontend" / workspace / file, target)

    entry = shell / "entry.ts"
    entry.write_text(
        "import { GUIDE_EVENTS } from '@neko/shared-yui-guide/protocol';\n"
        "import { GUIDE_EVENTS as relative } from '../shared-yui-guide/protocol.js';\n"
        "import { CHAT_SURFACE_COMMAND_KINDS } from '@neko/shared-contracts/chat-surface-protocol';\n"
        "import contract from '@neko/shared-contracts/desktop-contract.v1.json';\n"
        "export const version = contract.version;\n"
        "export const events = GUIDE_EVENTS;\n"
        "export const shared = GUIDE_EVENTS === relative;\n"
        "export const commands = CHAT_SURFACE_COMMAND_KINDS;\n",
        encoding="utf-8",
    )
    (shell / "invalid.ts").write_text(
        "export { CHAT_SURFACE_COMMAND_KINDS } from '@neko/shared-yui-guide/../shared-contracts/chat-surface-protocol';\n",
        encoding="utf-8",
    )
    script = r"""
const assert = require('node:assert/strict');
const path = require('node:path');
const vm = require('node:vm');
const utils = require(__UTILS__);
const repoRoot = __TMP_ROOT__;
const missing = path.join(repoRoot, 'missing.json');
const variants = [{
  repoRoot,
  appShellPackageJson: path.join(__REPO__, 'frontend/app-shell/package.json'),
  reactChatPackageJson: path.join(__REPO__, 'frontend/react-neko-chat/package.json'),
}];
if (typeof require('node:module').stripTypeScriptTypes === 'function') {
  variants.push({repoRoot, appShellPackageJson: missing, reactChatPackageJson: missing, nodePath: ''});
}
for (const opts of variants) {
  const context = vm.createContext({});
  const result = utils.runMigratedPartInContext('frontend/app-shell/entry.ts', context, opts);
  assert.equal(result.shared, true);
  assert.equal(result.version, 1);
  assert.equal(result.events.PLUGIN_DASHBOARD_READY_EVENT, 'neko:yui-guide:plugin-dashboard:ready');
  assert.ok(result.commands.length > 0);
  assert.throws(() => utils.runMigratedPartInContext('frontend/app-shell/invalid.ts', context, opts), /escapes allowed root/);
  const guide = utils.runMigratedPartInContext('frontend/app-shell/src/entries/guide-core.ts', {}, {...opts, repoRoot: __REPO__});
  assert.equal(guide.GUIDE_EVENTS.PLUGIN_DASHBOARD_READY_EVENT, result.events.PLUGIN_DASHBOARD_READY_EVENT);
}
"""
    script = script.replace("__UTILS__", json.dumps(str(REPO_ROOT / "static/app-part-test-utils.cjs")))
    script = script.replace("__REPO__", json.dumps(str(REPO_ROOT))).replace("__TMP_ROOT__", json.dumps(str(tmp_path)))
    result = run_node_script(node_with_ts, script, rerun_safe=True)
    assert result.returncode == 0, result.stderr or result.stdout


def test_node_test_utils_single_file_helpers(
    tmp_path: Path,
    node_with_ts: str,
) -> None:
    # Build a synthetic migrated workspace under tmp_path with complex TypeScript syntax.
    ts_dir = tmp_path / "frontend" / "app-shell" / "src" / "sample"
    ts_dir.mkdir(parents=True)
    (ts_dir / "helper.ts").write_text(
        "export interface Item<T> { readonly value: T }\n"
        "export const MULTIPLIER = 3 as const;\n"
        "export function scale<T extends number>(item: Item<T>): number {\n"
        "  return item.value * MULTIPLIER;\n"
        "}\n",
        encoding="utf-8",
    )
    (ts_dir / "main.ts").write_text(
        "import type { Item } from './helper';\n"
        "import { scale } from './helper';\n"
        "const sample: Item<number> = { value: 7 };\n"
        "export function compute<T extends number>(v: T): number {\n"
        "  return scale({ value: v }) + scale(sample);\n"
        "}\n"
        "(globalThis as unknown as { __computed?: number }).__computed = compute(5);\n",
        encoding="utf-8",
    )
    (ts_dir / "script-style.ts").write_text(
        "interface Box { n: number }\n"
        "const tuple = [10, 20] as const;\n"
        "const misleadingHint = \"require('not-a-module')\";\n"
        "function pickBox<T extends Box>(box: T): number { return box.n + tuple[1]; }\n"
        "window.__scriptResult = pickBox({ n: 4 });\n"
        "window.__hint = misleadingHint;\n",
        encoding="utf-8",
    )
    # Two side-effect-only TS files without import/export declaring identical top-level const/function
    # names must not collide and must not leak module-private symbols across files (moduleDetection: force).
    (ts_dir / "isolated-a.ts").write_text(
        "const sharedLocal = 'A';\n"
        "function privateHelper(): string { return sharedLocal; }\n"
        "window.__isolated = (window.__isolated || []).concat([privateHelper()]);\n",
        encoding="utf-8",
    )
    (ts_dir / "isolated-b.ts").write_text(
        "const sharedLocal = 'B';\n"
        "function privateHelper(): string { return sharedLocal; }\n"
        "window.__isolated = (window.__isolated || []).concat([privateHelper()]);\n"
        "window.__leakedPickBox = typeof (globalThis as Record<string, unknown>).pickBox;\n",
        encoding="utf-8",
    )
    # Synthetic bare dependency installed under frontend/app-shell/node_modules.
    synth_app_shell_pkg = tmp_path / "frontend" / "app-shell" / "package.json"
    synth_app_shell_pkg.write_text('{"name":"synth-app-shell","private":true}\n', encoding="utf-8")
    fake_dep_dir = tmp_path / "frontend" / "app-shell" / "node_modules" / "fake-app-shell-dep"
    fake_dep_dir.mkdir(parents=True)
    (fake_dep_dir / "package.json").write_text(
        '{"name":"fake-app-shell-dep","version":"1.0.0","main":"index.js"}\n', encoding="utf-8"
    )
    (fake_dep_dir / "index.js").write_text("module.exports = { fromAppShell: 42 };\n", encoding="utf-8")
    (ts_dir / "bare-import.ts").write_text(
        "import dep from 'fake-app-shell-dep';\n"
        "export const depValue: number = dep.fromAppShell;\n",
        encoding="utf-8",
    )

    manifest_path = tmp_path / "frontend" / "app-shell" / "domain-sources.json"
    manifest_path.write_text(
        json.dumps(
            {
                "version": 1,
                "domains": {},
                "directories": {
                    "static/app/sample-domain": {
                        "domain": "sample",
                        "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
                        "sources": [
                            "frontend/app-shell/src/sample/helper.ts",
                            "frontend/app-shell/src/sample/main.ts",
                        ],
                    },
                    "static/app/isolated-domain": {
                        "domain": "isolated",
                        "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
                        "sources": [
                            "frontend/app-shell/src/sample/isolated-a.ts",
                            "frontend/app-shell/src/sample/isolated-b.ts",
                        ],
                    },
                },
                "files": {
                    "static/app/sample-domain/main.js": "frontend/app-shell/src/sample/main.ts",
                    "static/app/sample-domain/script-style.js": "frontend/app-shell/src/sample/script-style.ts",
                    "static/app/sample-domain/bare-import.js": "frontend/app-shell/src/sample/bare-import.ts",
                },
            }
        ),
        encoding="utf-8",
    )

    node_script = (
        """
const assert = require('node:assert/strict');
const path = require('node:path');
const utils = require(__UTILS__);

const tmpRoot = __TMP_ROOT__;
const manifestPath = __MANIFEST__;
const packages = {
  appShellPackageJson: path.join(__REPO__, 'frontend/app-shell/package.json'),
  reactChatPackageJson: path.join(__REPO__, 'frontend/react-neko-chat/package.json'),
};

const dirCtx = { window: {} };
const opts = { repoRoot: tmpRoot, manifestPath, ...packages };
utils.runJsPartsInNewContext(path.join(tmpRoot, 'static', 'app', 'sample-domain'), dirCtx, opts);
assert.equal(dirCtx.__computed, 36);

const resolvedMain = utils.resolveMigratedPartPath('static/app/sample-domain/main.js', opts);
assert.ok(resolvedMain.endsWith(path.join('sample', 'main.ts')));

const rawMain = utils.readMigratedPartSource('static/app/sample-domain/main.js', opts);
assert.ok(rawMain.includes('compute<T extends number>'));

const transpiledMain = utils.readMigratedPartSource('static/app/sample-domain/main.js', {
  ...opts,
  transpile: true,
});
assert.ok(!transpiledMain.includes('<T extends number>'));

const singleModCtx = { window: {} };
const exportsObj = utils.runMigratedPartInContext('static/app/sample-domain/main.js', singleModCtx, opts);
assert.equal(exportsObj.compute(10), 51);
assert.equal(singleModCtx.__computed, 36);

// Side-effect-only TS file without import/export still executes in isolated module scope
// (matching tsconfig moduleDetection: force) while preserving window.* writes.
const scriptCtx = { window: {} };
utils.runMigratedPartInContext('static/app/sample-domain/script-style.js', scriptCtx, opts);
assert.equal(scriptCtx.window.__scriptResult, 24);
assert.equal(scriptCtx.window.__hint, "require('not-a-module')");
assert.equal(scriptCtx.pickBox, undefined);

// Two TS files without import/export sharing identical top-level const/function names must
// not collide or leak private bindings across files in runJsPartsInNewContext.
const isoCtx = { window: {} };
utils.runJsPartsInNewContext(
  path.join(tmpRoot, 'static', 'app', 'isolated-domain'),
  isoCtx,
  opts
);
assert.deepEqual(Array.from(isoCtx.window.__isolated), ['A', 'B']);
assert.equal(isoCtx.privateHelper, undefined);
assert.equal(isoCtx.window.__leakedPickBox, 'undefined');

// Bare package imports resolve via frontend/app-shell/package.json (app-shell/node_modules)
// rather than static/.
const bareCtx = { window: {} };
const bareExports = utils.runMigratedPartInContext(
  'static/app/sample-domain/bare-import.js',
  bareCtx,
  {
    repoRoot: tmpRoot,
    manifestPath,
    appShellPackageJson: path.join(tmpRoot, 'frontend', 'app-shell', 'package.json'),
    reactChatPackageJson: packages.reactChatPackageJson,
  }
);
assert.equal(bareExports.depValue, 42);
"""
        .replace("__UTILS__", json.dumps(str(REPO_ROOT / "static" / "app-part-test-utils.cjs")))
        .replace("__TMP_ROOT__", json.dumps(str(tmp_path)))
        .replace("__MANIFEST__", json.dumps(str(manifest_path)))
        .replace("__REPO__", json.dumps(str(REPO_ROOT)))
    )
    result = run_node_script(node_with_ts, node_script, rerun_safe=True)
    assert result.returncode == 0, result.stderr or result.stdout


def test_app_shell_bundle_manifest_aligned_across_build_packaging_and_router() -> None:
    build_mjs = (REPO_ROOT / "frontend" / "app-shell" / "scripts" / "build.mjs").read_text(encoding="utf-8")
    build_sh = (REPO_ROOT / "build_frontend.sh").read_text(encoding="utf-8")
    build_bat_bytes = (REPO_ROOT / "build_frontend.bat").read_bytes()
    build_bat = build_bat_bytes.decode("utf-8")
    verify_sh = (REPO_ROOT / "scripts" / "verify_frontend_build.sh").read_text(encoding="utf-8")

    # Batch scripts on Windows must keep CRLF endings.
    assert b"\r\n" in build_bat_bytes
    assert b"\n" not in build_bat_bytes.replace(b"\r\n", b"")

    nuitka_checker = _load_module("nuitka_checker_1bc0", "scripts/check_nuitka_dist.py")
    required_assets = set(nuitka_checker._REQUIRED_ASSETS)

    router_app_shell = {p.resolve() for p in pages_router._APP_SHELL_ASSET_VERSION_PATHS}
    router_yui = {p.resolve() for p in pages_router._YUI_GUIDE_ASSET_VERSION_PATHS}
    router_react = {p.resolve() for p in pages_router._REACT_CHAT_ASSET_VERSION_PATHS}

    for bundle_name in EXPECTED_APP_SHELL_BUNDLES:
        assert bundle_name in build_mjs, f"missing {bundle_name} in scripts/build.mjs"
        assert bundle_name in build_sh, f"missing {bundle_name} in build_frontend.sh"
        assert bundle_name in build_bat, f"missing {bundle_name} in build_frontend.bat"
        assert bundle_name in verify_sh, f"missing {bundle_name} in verify_frontend_build.sh"
        assert ("static/dist/app-shell", bundle_name) in required_assets, (
            f"missing ('static/dist/app-shell', {bundle_name!r}) in scripts/check_nuitka_dist.py"
        )
        expected_path = (REPO_ROOT / "static" / "dist" / "app-shell" / bundle_name).resolve()
        assert expected_path in router_app_shell
        assert expected_path in router_yui
        assert expected_path in router_react

    assert len(pages_router._APP_SHELL_ASSET_VERSION_PATHS) == len(EXPECTED_APP_SHELL_BUNDLES)


@pytest.mark.parametrize(
    "workflow", ["unit-tests", "unit-test-shards", "frontend-app-shell", "build-desktop", "build-desktop-linux"],
)
def test_frontend_install_jobs_cache_the_root_lock_once(workflow: str) -> None:
    path = REPO_ROOT / ".github" / "workflows" / f"{workflow}.yml"
    jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
    checked = []
    for name, job in jobs.items():
        if name == "build-electron":  # Separate checkout with its own lock.
            continue
        steps = job.get("steps", [])
        installs = [
            i for i, step in enumerate(steps)
            if any(line.strip().startswith(("npm ci", "./build_frontend.sh")) for line in step.get("run", "").splitlines())
        ]
        if not installs and not any(step.get("with", {}).get("cache") == "npm" for step in steps):
            continue
        checked.append(name)
        assert len(installs) == 1, name
        assert "working-directory" not in steps[installs[0]], name
        caches = [
            step["with"].get("cache-dependency-path") for step in steps[:installs[0]]
            if step.get("uses", "").startswith("actions/setup-node@") and step.get("with", {}).get("cache") == "npm"
        ]
        assert caches == ["package-lock.json"], name
    assert checked, workflow


def test_app_shell_packaging_guards_and_workflows_contract(tmp_path: Path) -> None:
    maintain = _load_module("maintain_local_1bc0", "scripts/maintain_local.py")
    assert "static/dist/app-shell" in maintain.BUILD_OUTPUTS
    assert tuple(maintain.APP_SHELL_REQUIRED_FILES) == EXPECTED_APP_SHELL_BUNDLES

    # Partial static/dist/app-shell directory (missing init.js) must be rejected by output_hashes.
    for rel in (
        "static/react/neko-chat/neko-chat-window.iife.js",
        "static/react/neko-chat/neko-chat-window.css",
        "frontend/plugin-manager/dist/index.html",
    ):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("ok", encoding="utf-8")
    for bundle_name in EXPECTED_APP_SHELL_BUNDLES[:-1]:
        target = tmp_path / "static" / "dist" / "app-shell" / bundle_name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("(function(){})();\n", encoding="utf-8")
    with pytest.raises(ValueError, match="static/dist/app-shell/init.js"):
        maintain.output_hashes(tmp_path)
    (tmp_path / "static" / "dist" / "app-shell" / "init.js").write_text(
        "(function(){})();\n", encoding="utf-8"
    )
    hashes = maintain.output_hashes(tmp_path)
    assert "static/dist/app-shell/init.js" in hashes

    from scripts.dev_launcher import frontend as dev_frontend

    assert "frontend/app-shell" not in dev_frontend.NODE_PROJECTS
    assert "app-shell" not in dev_frontend.NODE_PROJECTS

    nonascii = _load_module("nonascii_1bc0", "scripts/check_no_nonascii_asset_names.py")
    assert "frontend/app-shell/src" in nonascii.BUNDLED_ROOTS
    assert "frontend/shared-contracts" in nonascii.BUNDLED_ROOTS
    assert "frontend/shared-yui-guide" in nonascii.BUNDLED_ROOTS

    workflows = REPO_ROOT / ".github" / "workflows"
    build_shell = "npm run build --workspace=frontend/app-shell"
    for name in ("build-desktop.yml", "build-desktop-linux.yml"):
        desktop = yaml.safe_load((workflows / name).read_text(encoding="utf-8"))
        steps = desktop["jobs"]["build-python"]["steps"]
        build = next(step for step in steps if step.get("name") == "Build production frontend projects")
        assert "working-directory" not in build
        assert "./build_frontend.sh" in build["run"]
        assert "bash scripts/verify_frontend_build.sh" in build["run"]
        # Linux delegates installation to build_frontend.sh. The cross-platform
        # job uses the same root build on its Windows and macOS branch.
        commands = [line.strip() for line in build["run"].splitlines() if line.strip().startswith("npm ")]
        if name == "build-desktop.yml":
            assert commands == ["npm ci", "npm run build"]
        else:
            assert commands == []

    shards = yaml.safe_load((workflows / "unit-test-shards.yml").read_text(encoding="utf-8"))
    for job_id in ("cat-basic-interactions-browser", "minimized-message-bubble-browser"):
        steps = shards["jobs"][job_id]["steps"]
        commands = [step.get("run", "") for step in steps]
        browser = next(i for i, command in enumerate(commands) if "python -m pytest" in command)
        assert commands.index("npm ci") < commands.index(build_shell) < browser, job_id

    unit_wf = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "unit-tests.yml").read_text(encoding="utf-8")
    )
    post_merge = unit_wf["jobs"]["app-shell-checks"]
    assert post_merge["if"] == "github.event_name != 'pull_request'"
    assert post_merge["uses"] == "./.github/workflows/frontend-app-shell.yml"

    pr_wf = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "frontend-app-shell.yml").read_text(encoding="utf-8")
    )
    on_cfg = pr_wf.get("on", pr_wf.get(True))
    assert "workflow_call" in on_cfg
    steps = pr_wf["jobs"]["app-shell-checks"]["steps"]
    commands = [step["run"] for step in steps if step.get("run", "").startswith(("npm ", "node "))]
    assert commands == [
        "npm ci",
        "npm ls --all > /dev/null",
        "npm run typecheck --workspace=frontend/app-shell",
        "npm run check:playground --workspace=frontend/app-shell",
        "npm run test --workspace=frontend/app-shell",
        "node --test frontend/app-shell/scripts/check-entrypoints.test.mjs",
        build_shell,
        "node frontend/app-shell/scripts/check-entrypoints.mjs",
    ]
    emitted = next(step["run"] for step in steps if "static/dist/app-shell/$file" in step.get("run", ""))
    for filename in EXPECTED_APP_SHELL_BUNDLES:
        assert filename in emitted
    assert {
        "package.json", "package-lock.json", "frontend/plugin-manager/package.json",
        "frontend/app-shell/**", "frontend/react-neko-chat/**",
    } <= set(on_cfg["pull_request"]["paths"])
    assert "frontend/shared-contracts/**" in on_cfg["pull_request"]["paths"]
    assert "frontend/shared-yui-guide/**" in on_cfg["pull_request"]["paths"]

    for dockerfile_name in ("Dockerfile", "Dockerfile.full"):
        dockerfile_text = (REPO_ROOT / "docker" / dockerfile_name).read_text(encoding="utf-8")
        assert "COPY frontend/shared-contracts /src/frontend/shared-contracts" in dockerfile_text, (
            f"docker/{dockerfile_name} must copy frontend/shared-contracts into frontend-builder"
        )
        assert "COPY frontend/shared-yui-guide /src/frontend/shared-yui-guide" in dockerfile_text
        assert "COPY frontend/app-shell /src/frontend/app-shell" in dockerfile_text, (
            f"docker/{dockerfile_name} must copy frontend/app-shell into frontend-builder"
        )
        assert "RUN --network=none npm run build &&" in dockerfile_text, (
            f"docker/{dockerfile_name} must build frontend/app-shell in frontend-builder"
        )
        assert (
            "COPY --from=frontend-builder /src/static/dist/app-shell /app/static/dist/app-shell"
            in dockerfile_text
        ), f"docker/{dockerfile_name} must copy built static/dist/app-shell into runtime image"

    docker_ctx_test = _load_module(
        "docker_ctx_1bc0", "tests/unit/test_docker_frontend_builder_context.py"
    )
    assert "app-shell" in docker_ctx_test.FRONTENDS


def test_domain_sources_rejects_path_traversal(tmp_path: Path) -> None:
    manifest_path = tmp_path / "frontend" / "app-shell" / "domain-sources.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text(
        json.dumps(
            {
                "version": 1,
                "domains": {},
                "directories": {
                    "static/app/escape": {
                        "domain": "escape",
                        "bundle": "../outside.js",
                        "sources": ["../outside.ts"],
                    }
                },
                "files": {
                    "static/app/escape/a.js": "../outside.ts",
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="escapes repository root"):
        domain_source_paths(
            tmp_path / "static" / "app" / "escape",
            repo_root=tmp_path,
            manifest_path=manifest_path,
        )
    with pytest.raises(AssertionError, match="escapes repository root"):
        resolve_migrated_part_path(
            tmp_path / "static" / "app" / "escape" / "a.js",
            repo_root=tmp_path,
            manifest_path=manifest_path,
        )


@pytest.mark.parametrize("bad_domains", [[""], ["   "], [None], [123], ["valid", ""]])
def test_add_js_parts_rejects_invalid_domains_entries(
    tmp_path: Path, bad_domains: list[Any]
) -> None:
    bundle = tmp_path / "static" / "dist" / "app-shell" / "neko-pet-shell.iife.js"
    bundle.parent.mkdir(parents=True)
    bundle.write_text("(function(){})();\n", encoding="utf-8")

    ts_file = tmp_path / "frontend" / "app-shell" / "src" / "ui" / "mod.ts"
    ts_file.parent.mkdir(parents=True)
    ts_file.write_text("export const x = 1;\n", encoding="utf-8")

    manifest_path = tmp_path / "frontend" / "app-shell" / "domain-sources.json"
    manifest_path.write_text(
        json.dumps(
            {
                "version": 1,
                "domains": {},
                "directories": {
                    "static/app/app-ui": {
                        "domains": bad_domains,
                        "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
                        "sources": ["frontend/app-shell/src/ui/mod.ts"],
                    }
                },
                "files": {},
            }
        ),
        encoding="utf-8",
    )

    page = _FakePlaywrightPage()
    with pytest.raises(AssertionError, match="must be non-empty strings"):
        add_js_parts(
            page,
            tmp_path / "static" / "app" / "app-ui",
            repo_root=tmp_path,
            manifest_path=manifest_path,
        )


def test_node_run_js_parts_preserves_shared_module_singleton_and_js_ext_remap_and_bounds(
    tmp_path: Path,
    node_with_ts: str,
) -> None:
    ts_dir = tmp_path / "frontend" / "app-shell" / "src" / "singleton"
    ts_dir.mkdir(parents=True)
    (ts_dir / "shared.ts").write_text(
        "const g = globalThis as unknown as { __sharedRuns?: number };\n"
        "g.__sharedRuns = (g.__sharedRuns ?? 0) + 1;\n"
        "export const sharedState = { id: g.__sharedRuns };\n",
        encoding="utf-8",
    )
    # Intentionally uses TS/ESM `.js` extension pointing to `shared.ts`.
    (ts_dir / "consumerA.ts").write_text(
        "import { sharedState } from './shared.js';\n"
        "(globalThis as unknown as { __refA?: unknown }).__refA = sharedState;\n",
        encoding="utf-8",
    )
    (ts_dir / "consumerB.ts").write_text(
        "import { sharedState } from './shared';\n"
        "(globalThis as unknown as { __refB?: unknown }).__refB = sharedState;\n",
        encoding="utf-8",
    )
    (ts_dir / "escapeImport.ts").write_text(
        "import { secret } from '../../../../../outside.js';\n"
        "export const leaked = secret;\n",
        encoding="utf-8",
    )
    (ts_dir / "escapeContractImport.ts").write_text(
        "import { secret } from '@neko/shared-contracts/../../outside.js';\n"
        "export const leaked = secret;\n",
        encoding="utf-8",
    )

    manifest_path = tmp_path / "frontend" / "app-shell" / "domain-sources.json"
    manifest_path.write_text(
        json.dumps(
            {
                "version": 1,
                "domains": {},
                "directories": {
                    "static/app/singleton-domain": {
                        "domain": "singleton",
                        "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
                        "sources": [
                            "frontend/app-shell/src/singleton/consumerA.ts",
                            "frontend/app-shell/src/singleton/shared.ts",
                            "frontend/app-shell/src/singleton/consumerB.ts",
                        ],
                    }
                },
                "files": {
                    "static/app/singleton-domain/escape.js": "frontend/app-shell/src/singleton/escapeImport.ts",
                    "static/app/singleton-domain/escape-contract.js": "frontend/app-shell/src/singleton/escapeContractImport.ts",
                },
            }
        ),
        encoding="utf-8",
    )

    node_script = (
        """
const assert = require('node:assert/strict');
const path = require('node:path');
const utils = require(__UTILS__);

const tmpRoot = __TMP_ROOT__;
const manifestPath = __MANIFEST__;
const opts = {
  repoRoot: tmpRoot,
  manifestPath,
  appShellPackageJson: path.join(__REPO__, 'frontend/app-shell/package.json'),
  reactChatPackageJson: path.join(__REPO__, 'frontend/react-neko-chat/package.json'),
  nodePath: '',
};

const ctx = { window: {} };
utils.runJsPartsInNewContext(
  path.join(tmpRoot, 'static', 'app', 'singleton-domain'),
  ctx,
  opts
);
assert.equal(ctx.__sharedRuns, 1);
assert.strictEqual(ctx.__refA, ctx.__refB);
assert.equal(ctx.__refA.id, 1);

assert.throws(
  () => utils.runMigratedPartInContext('static/app/singleton-domain/escape.js', { window: {} }, opts),
  /escapes repository root/
);
assert.throws(
  () => utils.runMigratedPartInContext('static/app/singleton-domain/escape-contract.js', { window: {} }, opts),
  /escapes allowed root/
);
"""
        .replace("__UTILS__", json.dumps(str(REPO_ROOT / "static" / "app-part-test-utils.cjs")))
        .replace("__TMP_ROOT__", json.dumps(str(tmp_path)))
        .replace("__MANIFEST__", json.dumps(str(manifest_path)))
        .replace("__REPO__", json.dumps(str(REPO_ROOT)))
    )
    result = run_node_script(node_with_ts, node_script, rerun_safe=True)
    assert result.returncode == 0, result.stderr or result.stdout


def test_partial_migration_without_parts_manifest_keeps_remaining_sorted_js_and_skips_coexisting_mapped_js(
    tmp_path: Path,
    node_with_ts: str,
) -> None:
    ts_file = tmp_path / "frontend" / "app-shell" / "src" / "avatar" / "migrated.ts"
    ts_file.parent.mkdir(parents=True)
    ts_file.write_text(
        "export const migratedLoaded = true;\n"
        "(globalThis as unknown as { __order?: string[] }).__order = ['migrated-ts'];\n",
        encoding="utf-8",
    )

    legacy_dir = tmp_path / "static" / "avatar" / "avatar-ui-buttons"
    legacy_dir.mkdir(parents=True)
    legacy_b = legacy_dir / "b-legacy.js"
    legacy_a = legacy_dir / "a-legacy.js"
    coexisting_js = legacy_dir / "migrated.js"
    legacy_b.write_text("globalThis.__order.push('b-legacy');\n", encoding="utf-8")
    legacy_a.write_text("globalThis.__order.push('a-legacy');\n", encoding="utf-8")
    coexisting_js.write_text("globalThis.__order.push('DUPLICATE-SHOULD-BE-SKIPPED');\n", encoding="utf-8")

    bundle = tmp_path / "static" / "dist" / "app-shell" / "neko-avatar-buttons-base.iife.js"
    bundle.parent.mkdir(parents=True)
    bundle.write_text("(function(){})();\n", encoding="utf-8")

    manifest_path = tmp_path / "frontend" / "app-shell" / "domain-sources.json"
    manifest_path.write_text(
        json.dumps(
            {
                "version": 1,
                "domains": {},
                "directories": {
                    "static/avatar/avatar-ui-buttons": {
                        "domain": "avatar-ui-buttons-home-extras",
                        "bundle": "static/dist/app-shell/neko-avatar-buttons-base.iife.js",
                        "sources": ["frontend/app-shell/src/avatar/migrated.ts"],
                    }
                },
                "files": {
                    "static/avatar/avatar-ui-buttons/migrated.js": "frontend/app-shell/src/avatar/migrated.ts",
                },
            }
        ),
        encoding="utf-8",
    )

    # 1. Python domain_source_paths & read_js_parts include migrated TS + remaining sorted .js,
    # skipping the coexisting .js that is already mapped in manifest["files"];
    # js_part_paths explicitly rejects migrated directories.
    py_paths = domain_source_paths(legacy_dir, repo_root=tmp_path, manifest_path=manifest_path)
    assert py_paths == (ts_file.resolve(), legacy_a, legacy_b)
    with pytest.raises(AssertionError, match="only returns legacy .js files"):
        js_part_paths(legacy_dir, repo_root=tmp_path, manifest_path=manifest_path)

    # 2. Python add_js_parts injects built bundle + initDomain + remaining sorted unmigrated .js.
    page = _FakePlaywrightPage()
    add_js_parts(page, legacy_dir, repo_root=tmp_path, manifest_path=manifest_path)
    assert page.script_tags == [str(bundle.resolve()), str(legacy_a), str(legacy_b)]
    assert [arg for _, arg in page.evaluations] == ["avatar-ui-buttons-home-extras"]

    # 3. Misconfigured files[rel] pointing to an existing .ts NOT in directories[dir].sources
    # must fail loudly in Python (both domain_source_paths & add_js_parts without mutating page)
    # and in Node (domainSourcePaths & runJsPartsInNewContext).
    orphan_ts = tmp_path / "frontend" / "app-shell" / "src" / "avatar" / "orphan.ts"
    orphan_ts.write_text("export const orphan = true;\n", encoding="utf-8")
    bad_manifest_path = tmp_path / "frontend" / "app-shell" / "bad-domain-sources.json"
    bad_manifest_path.write_text(
        json.dumps(
            {
                "version": 1,
                "domains": {},
                "directories": {
                    "static/avatar/avatar-ui-buttons": {
                        "domain": "avatar-ui-buttons-home-extras",
                        "bundle": "static/dist/app-shell/neko-avatar-buttons-base.iife.js",
                        "sources": ["frontend/app-shell/src/avatar/migrated.ts"],
                    }
                },
                "files": {
                    "static/avatar/avatar-ui-buttons/migrated.js": "frontend/app-shell/src/avatar/orphan.ts",
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="not listed in directories"):
        domain_source_paths(legacy_dir, repo_root=tmp_path, manifest_path=bad_manifest_path)
    bad_page = _FakePlaywrightPage()
    with pytest.raises(AssertionError, match="not listed in directories"):
        add_js_parts(bad_page, legacy_dir, repo_root=tmp_path, manifest_path=bad_manifest_path)
    assert bad_page.script_tags == []

    # 4. Node domainSourcePaths, jsPartPaths rejection, runJsPartsInNewContext, and bad mapping guard
    # mirror Python exactly.
    node_script = (
        """
const assert = require('node:assert/strict');
const path = require('node:path');
const utils = require(__UTILS__);

const opts = {
  repoRoot: __TMP_ROOT__,
  manifestPath: __MANIFEST__,
  appShellPackageJson: path.join(__REPO__, 'frontend/app-shell/package.json'),
  reactChatPackageJson: path.join(__REPO__, 'frontend/react-neko-chat/package.json'),
  nodePath: '',
};
const legacyDir = __LEGACY_DIR__;
const actualPaths = utils.domainSourcePaths(legacyDir, opts).map((p) => path.basename(p));
assert.deepEqual(actualPaths, ['migrated.ts', 'a-legacy.js', 'b-legacy.js']);
assert.throws(() => utils.jsPartPaths(legacyDir, opts), /only returns legacy \\.js files/);

const ctx = { window: {} };
utils.runJsPartsInNewContext(legacyDir, ctx, opts);
assert.deepEqual(Array.from(ctx.__order), ['migrated-ts', 'a-legacy', 'b-legacy']);

const badOpts = { ...opts, manifestPath: __BAD_MANIFEST__ };
assert.throws(() => utils.domainSourcePaths(legacyDir, badOpts), /not listed in directories/);
assert.throws(() => utils.runJsPartsInNewContext(legacyDir, { window: {} }, badOpts), /not listed in directories/);
"""
        .replace("__UTILS__", json.dumps(str(REPO_ROOT / "static" / "app-part-test-utils.cjs")))
        .replace("__TMP_ROOT__", json.dumps(str(tmp_path)))
        .replace("__MANIFEST__", json.dumps(str(manifest_path)))
        .replace("__BAD_MANIFEST__", json.dumps(str(bad_manifest_path)))
        .replace("__REPO__", json.dumps(str(REPO_ROOT)))
        .replace("__LEGACY_DIR__", json.dumps(str(legacy_dir)))
    )
    node_result = run_node_script(node_with_ts, node_script, rerun_safe=True)
    assert node_result.returncode == 0, node_result.stderr or node_result.stdout


def test_node_ts_transpilation_tier4_builtin_fallback_without_esbuild(tmp_path: Path) -> None:
    """Verify Tier 4 Node built-in fallback works with zero node_modules / no esbuild."""
    node_path = shutil.which("node")
    if not node_path:
        pytest.skip("Node.js is required")
    probe_result = run_node_script(
        node_path,
        "process.exit(typeof require('node:module').stripTypeScriptTypes === 'function' ? 0 : 2);",
        rerun_safe=True,
    )
    if probe_result.returncode == 2:
        pytest.skip("Node.js module.stripTypeScriptTypes is unavailable on this runtime (requires >=22.13.0)")
    assert probe_result.returncode == 0, probe_result.stderr or probe_result.stdout

    sample_dir = tmp_path / "frontend" / "app-shell" / "src" / "tier4"
    sample_dir.mkdir(parents=True)

    (sample_dir / "types.ts").write_text(
        "export interface Box<T> { value: T }\nexport type Tag = 'ok' | 'err';\n",
        encoding="utf-8",
    )
    (sample_dir / "cjs-dep.cjs").write_text(
        "module.exports = { answer: 40, tag: 'cjs' };\n",
        encoding="utf-8",
    )
    (sample_dir / "side-effect.ts").write_text(
        "declare const window: Record<string, unknown>;\nwindow.__sideEffectRan = true;\n",
        encoding="utf-8",
    )
    (sample_dir / "helper.ts").write_text(
        "\n".join(
            [
                "import type { Box } from './types';",
                "export const SCALE = 3 as const;",
                "export let counter: number = 1;",
                "export function bump<T extends number>(x: T): number {",
                "  counter += x;",
                "  return counter * SCALE;",
                "}",
                "export default function wrap<T>(value: T): Box<T> {",
                "  return { value };",
                "}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (sample_dir / "reexport.ts").write_text(
        "\n".join(
            [
                "export * from './helper';",
                "export * as helperNs from './helper';",
                "export { default as wrapBox, SCALE as SCALE_ALIAS } from './helper.js';",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (sample_dir / "non-erasable.ts").write_text(
        "\n".join(
            [
                "export enum Mode { Off = 0, On = 2 }",
                "export namespace Meta { export const version = 7; }",
                "export class Holder { constructor(public readonly mode: Mode) {} }",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (sample_dir / "main.ts").write_text(
        "\n".join(
            [
                "import './side-effect';",
                "import cjsDep from './cjs-dep.cjs';",
                "import { type Tag } from './types';",
                "import { bump, SCALE_ALIAS, wrapBox, helperNs } from './reexport';",
                "declare const window: Record<string, unknown>;",
                "export const { a: [firstVal, secondVal = 5], ...restObj } = { a: [10], z: 9 };",
                "export const payloadText = 'import fake from \"nope\"; export default 1';",
                "export const tplText = `head ${`inner ${'export const fake = 1'}`} tail`;",
                "export const regexHit = (() => { const ok = true; if (ok) return /import\\s+x/.test('import x'); return false; })();",
                "export const metaFallback = import.meta ? 'ok' : 'bad';",
                "export const inlineObj = { action: 'icebreaker_page_ready' };",
                "export const tagValue: Tag = 'ok';",
                "const modeOn: number = 2;",
                "const metaVersion: number = 7;",
                "window.__tier4Result = {",
                "  cjs: cjsDep.answer + modeOn,",
                "  bumped: bump(2),",
                "  scaleAlias: SCALE_ALIAS,",
                "  wrapped: wrapBox(metaVersion).value,",
                "  nsScale: helperNs.SCALE,",
                "  destructured: [firstVal, secondVal, restObj.z],",
                "  payloadText,",
                "  tplText,",
                "  regexHit,",
                "  metaFallback,",
                "  tagValue,",
                "};",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (sample_dir / "iso-a.ts").write_text(
        "declare const window: Record<string, unknown>;\nconst shared = 'A';\nwindow.__iso = [shared];\n",
        encoding="utf-8",
    )
    (sample_dir / "iso-b.ts").write_text(
        "declare const window: Record<string, unknown>;\nconst shared = 'B';\n(window.__iso as string[]).push(shared);\n",
        encoding="utf-8",
    )
    (sample_dir / "prop-div.ts").write_text(
        "\n".join(
            [
                "const o: { default: number; delete: number; if: (n: number) => number } = {",
                "  default: 10,",
                "  delete: 10,",
                "  if: (n: number) => n,",
                "};",
                "let hits = 0;",
                "if (o.default / 2 > 1) { hits += 1; } const z1 = 6 / 2;",
                "if (o?.delete / 2 > 1) { hits += 1; } const z2 = 6 / 2;",
                "if (o.if(10) / 2 > 1) { hits += 1; } const z3 = 6 / 2;",
                "export const out = (z1 + z2 + z3) / 3;",
                "export const hitCount = hits;",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (sample_dir / "anon-default-fn.ts").write_text(
        "export default function() { return 42; }\n(globalThis as Record<string, unknown>).__ranFn = true;\n",
        encoding="utf-8",
    )
    (sample_dir / "anon-default-async-fn.ts").write_text(
        "export default async function() { return 7; }\n(globalThis as Record<string, unknown>).__ranAsyncFn = true;\n",
        encoding="utf-8",
    )
    (sample_dir / "anon-default-class.ts").write_text(
        "export default class { tag = 'plain'; }\n[1, 2].forEach((n) => { ((globalThis as Record<string, unknown>).__arr1 as number[]).push(n); });\n",
        encoding="utf-8",
    )
    (sample_dir / "anon-default-class-extends.ts").write_text(
        "class Base { base = 1; }\nexport default class extends Base { sub = 2; }\n[3, 4].map((n) => { ((globalThis as Record<string, unknown>).__arr2 as number[]).push(n); return n; });\n",
        encoding="utf-8",
    )
    (sample_dir / "order-first.ts").write_text(
        "((globalThis as Record<string, unknown>).__evalOrder as string[]).push('first');\nexport const a = 1;\n",
        encoding="utf-8",
    )
    (sample_dir / "order-second.ts").write_text(
        "((globalThis as Record<string, unknown>).__evalOrder as string[]).push('second');\n",
        encoding="utf-8",
    )
    (sample_dir / "order-third.ts").write_text(
        "((globalThis as Record<string, unknown>).__evalOrder as string[]).push('third');\nexport const c = 3;\n",
        encoding="utf-8",
    )
    (sample_dir / "order-entry.ts").write_text(
        "export { a } from './order-first';\nimport './order-second';\nexport * from './order-third';\n",
        encoding="utf-8",
    )
    (sample_dir / "type-only-elide.ts").write_text(
        "\n".join(
            [
                "import { type MissingType } from './nonexistent-types-only';",
                "export { type MissingType } from './nonexistent-types-only';",
                "import cjsDep, { type MissingType as MT } from './cjs-dep.cjs';",
                "export type Reused = MissingType | MT;",
                "export const kept: number = cjsDep.answer;",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (sample_dir / "num-dot.ts").write_text(
        "\n".join(
            [
                "export const s = 1!.toString();",
                "export const hex = 0xff!.toString(16);",
                "export const exp = 1e+2!.toString();",
                "export const subNum = ((a1e: number) => a1e-2!.toString())(10);",
                "export const identNum = ((x1: number) => x1!.toString())(9);",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (sample_dir / "obj-div-and-block-regex.ts").write_text(
        "\n".join(
            [
                "export const a = +{valueOf(){return 12}} / 2, b = 8 / 2;",
                "export const nested = { inner: { valueOf() { return 10; } } / 2 }.inner;",
                "const flag: boolean = true;",
                "export const ternaryDiv = flag ? { valueOf() { return 14; } } / 2 : { valueOf() { return 4; } } / 2;",
                "export const keyWithClass = { class: 1, val: { valueOf() { return 16; } } / 2 }.val;",
                "export const fnExprDiv = Number.isNaN(function() { return 1; } / 2), afterFnExprDiv = 10 / 2;",
                "export const nestedClassDiv = class extends class {} {} / 2, afterNestedClassDiv = 8 / 2;",
                "export const classExtendsFnDiv = class extends function() {} {} / 2, afterClassExtendsFnDiv = 8 / 2;",
                "export const classExtendsObjDiv = class extends { Base: class {} }.Base {} / 2, afterClassExtendsObjDiv = 8 / 2;",
                "export class ClassFieldDemo { class = { valueOf() { return 12; } } / 2; }; export const afterClassFieldDiv = 8 / 2;",
                "let blockHit = false;",
                "if (flag) { void 0; } /; export const fake = 1/.test('; export const fake = 1') && (blockHit = true);",
                "let bareBlockHit = false;",
                "{ const k = 1; void k; } /import/.test('import') && (bareBlockHit = true);",
                "let elseBlockHit = false;",
                "if (!flag) { void 0; } else { void 0; } /abc/.test('abc') && (elseBlockHit = true);",
                "let switchBlockHit = false;",
                "switch (1) { case 1: { void 0; } /xyz/.test('xyz') && (switchBlockHit = true); break; }",
                "let fnDeclHit = false;",
                "function declFn() { return 1; }",
                "/decl/.test('decl') && (fnDeclHit = true);",
                "void declFn;",
                "let classDeclExtendsHit = false;",
                "class DeclExtendsExpr extends class {} {}",
                "/clsdecl/.test('clsdecl') && (classDeclExtendsHit = true);",
                "void DeclExtendsExpr;",
                "let classOfHit = false;",
                "export class of {}",
                "/{/.test('{') && (classOfHit = true);",
                "let classExtendsOfHit = false;",
                "export class ExtendsOf extends of {}",
                "/{/.test('{') && (classExtendsOfHit = true);",
                "export const afterContextualClassOf = 4;",
                "export const regexChecks = [blockHit, bareBlockHit, elseBlockHit, switchBlockHit, fnDeclHit, classDeclExtendsHit, classOfHit, classExtendsOfHit];",
                "export default { valueOf() { return 20; } } / 4;",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (sample_dir / "for-await-regex.ts").write_text(
        "\n".join(
            [
                "export async function countBraceMatches(xs: AsyncIterable<string>): Promise<number> {",
                "  let hits = 0;",
                "  for await (const x of xs) /{/.test(x) && (hits += 1);",
                "  return hits;",
                "}",
                "export const b = 4;",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (sample_dir / "private-ident-extends.ts").write_text(
        "\n".join(
            [
                "export class OuterPrivateExtends {",
                "  static #extends = Object;",
                "  static #new = Object;",
                "  static hitExtends = false;",
                "  static hitNew = false;",
                "  static {",
                "    class C extends this.#extends {}",
                "    /{/.test('{') && (this.hitExtends = true);",
                "    class D extends this.#new {}",
                "    /{/.test('{') && (this.hitNew = true);",
                "    void C;",
                "    void D;",
                "  }",
                "}",
                "export const b = 4;",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (sample_dir / "temp-name-collision.ts").write_text(
        "\n".join(
            [
                "import { SCALE as importedScale } from './helper';",
                "export * from './reexport';",
                "export { SCALE as directScale } from './helper';",
                "export const __nekoImp1 = importedScale + 10;",
                "export const __nekoRe1 = importedScale + 20;",
                "export const __nekoRe2 = importedScale + 30;",
                "export const __nekoRe3 = importedScale + 40;",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    manifest_path = tmp_path / "frontend" / "app-shell" / "domain-sources.json"
    manifest_path.write_text(
        json.dumps(
            {
                "version": 1,
                "domains": {},
                "directories": {
                    "static/app/tier4-domain": {
                        "domain": "tier4-domain",
                        "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
                        "sources": [
                            "frontend/app-shell/src/tier4/main.ts",
                            "frontend/app-shell/src/tier4/iso-a.ts",
                            "frontend/app-shell/src/tier4/iso-b.ts",
                        ],
                    }
                },
                "files": {
                    "static/app/tier4-domain/main.js": "frontend/app-shell/src/tier4/main.ts",
                    "static/app/tier4-domain/non-erasable.js": "frontend/app-shell/src/tier4/non-erasable.ts",
                    "static/app/tier4-domain/prop-div.js": "frontend/app-shell/src/tier4/prop-div.ts",
                    "static/app/tier4-domain/anon-default-fn.js": "frontend/app-shell/src/tier4/anon-default-fn.ts",
                    "static/app/tier4-domain/anon-default-async-fn.js": "frontend/app-shell/src/tier4/anon-default-async-fn.ts",
                    "static/app/tier4-domain/anon-default-class.js": "frontend/app-shell/src/tier4/anon-default-class.ts",
                    "static/app/tier4-domain/anon-default-class-extends.js": "frontend/app-shell/src/tier4/anon-default-class-extends.ts",
                    "static/app/tier4-domain/order-entry.js": "frontend/app-shell/src/tier4/order-entry.ts",
                    "static/app/tier4-domain/type-only-elide.js": "frontend/app-shell/src/tier4/type-only-elide.ts",
                    "static/app/tier4-domain/num-dot.js": "frontend/app-shell/src/tier4/num-dot.ts",
                    "static/app/tier4-domain/obj-div-and-block-regex.js": "frontend/app-shell/src/tier4/obj-div-and-block-regex.ts",
                    "static/app/tier4-domain/for-await-regex.js": "frontend/app-shell/src/tier4/for-await-regex.ts",
                    "static/app/tier4-domain/private-ident-extends.js": "frontend/app-shell/src/tier4/private-ident-extends.ts",
                    "static/app/tier4-domain/temp-name-collision.js": "frontend/app-shell/src/tier4/temp-name-collision.ts",
                },
            }
        ),
        encoding="utf-8",
    )

    node_script = (
        """
const assert = require('node:assert/strict');
const path = require('node:path');
const utils = require(__UTILS__);

const tmpRoot = __TMP_ROOT__;
const manifestPath = __MANIFEST__;
const repoRoot = __REPO_ROOT__;
const missingPkg = path.join(tmpRoot, 'does-not-exist', 'package.json');
const noEsbuildOpts = {
  repoRoot: tmpRoot,
  manifestPath,
  appShellPackageJson: missingPkg,
  reactChatPackageJson: missingPkg,
  nodePath: '',
};

// 1. resolveEsbuild itself keeps its strict 3-tier diagnostic contract.
assert.throws(() => utils.resolveEsbuild(noEsbuildOpts), /Unable to resolve "esbuild"/);

// 2. .tsx still fails loudly without esbuild (Node stripTypeScriptTypes does not compile JSX).
assert.throws(
  () => utils.transpileTsSource('export const el = <div />;', 'view.tsx', noEsbuildOpts),
  /Unable to resolve "esbuild"/
);

// 3. ESM format preserves single-line object formatting while stripping annotations.
const esmSource = utils.readMigratedPartSource('static/app/tier4-domain/main.js', {
  ...noEsbuildOpts,
  transpile: true,
  format: 'esm',
});
assert.ok(esmSource.includes("{ action: 'icebreaker_page_ready' }"));
assert.ok(!esmSource.includes(': Tag'));

// 4. Full directory execution without esbuild covers erasable TS ESM->CJS and module isolation across Node 22.13+ (including Node 26+).
(async () => {
const ctx = { window: {} };
utils.runJsPartsInNewContext(path.join(tmpRoot, 'static', 'app', 'tier4-domain'), ctx, noEsbuildOpts);
assert.equal(ctx.window.__sideEffectRan, true);
assert.deepEqual(JSON.parse(JSON.stringify(ctx.window.__tier4Result)), {
  cjs: 42,
  bumped: 9,
  scaleAlias: 3,
  wrapped: 7,
  nsScale: 3,
  destructured: [10, 5, 9],
  payloadText: 'import fake from "nope"; export default 1',
  tplText: 'head inner export const fake = 1 tail',
  regexHit: true,
  metaFallback: 'ok',
  tagValue: 'ok',
});
assert.deepEqual(Array.from(ctx.window.__iso), ['A', 'B']);
assert.equal(ctx.shared, undefined);

// 4b. Non-erasable TS (enum / namespace / parameter properties) is capability-gated on an independent runtime probe (not the helper under test).
const realStrip = require('node:module').stripTypeScriptTypes;
const runtimeMajorMatch = /^v?(\\d+)/.exec(process.versions.node);
const runtimeMajor = runtimeMajorMatch ? Number(runtimeMajorMatch[1]) : 0;
let independentTransformAvailable = false;
if (runtimeMajor < 26) {
  try {
    const probeOut = realStrip('enum __IndependentTransformProbe { A = 1 }', { mode: 'transform' });
    independentTransformAvailable = typeof probeOut === 'string' && probeOut.length > 0;
  } catch (_) {
    independentTransformAvailable = false;
  }
}
assert.equal(utils.supportsNodeTypeScriptTransform(), independentTransformAvailable);
if (independentTransformAvailable) {
  const nonErasableExports = utils.runMigratedPartInContext('static/app/tier4-domain/non-erasable.js', {}, noEsbuildOpts);
  assert.equal(nonErasableExports.Mode.On, 2);
  assert.equal(nonErasableExports.Meta.version, 7);
  assert.equal(new nonErasableExports.Holder(nonErasableExports.Mode.On).mode, 2);
} else {
  assert.throws(
    () => utils.runMigratedPartInContext('static/app/tier4-domain/non-erasable.js', {}, noEsbuildOpts),
    /Non-erasable TypeScript syntax.*esbuild/
  );
}

// 4c. Deterministic Node 26+ & transform-unavailable simulation: erasable TS still works, non-erasable fails cleanly without calling removed mode: 'transform'.
let node26StripCalls = 0;
let node26TransformCalls = 0;
const node26StripSpy = (code, opts) => {
  if (opts && opts.mode === 'transform') {
    node26TransformCalls += 1;
    const err = new TypeError("The argument 'options.mode' must be 'strip'. Received 'transform'");
    err.code = 'ERR_INVALID_ARG_VALUE';
    throw err;
  }
  node26StripCalls += 1;
  return realStrip(code, opts);
};
assert.equal(
  utils.supportsNodeTypeScriptTransform({ nodeVersion: '26.0.0', stripTypeScriptTypes: node26StripSpy }),
  false
);
assert.equal(node26TransformCalls, 0);
const node26Opts = { ...noEsbuildOpts, nodeVersion: '26.0.0', stripTypeScriptTypes: node26StripSpy };
const node26Ctx = { window: {} };
utils.runMigratedPartInContext('static/app/tier4-domain/main.js', node26Ctx, node26Opts);
assert.equal(node26Ctx.window.__tier4Result.cjs, 42);
assert.ok(node26StripCalls > 0);
assert.equal(node26TransformCalls, 0);
assert.throws(
  () => utils.runMigratedPartInContext('static/app/tier4-domain/non-erasable.js', {}, node26Opts),
  /Non-erasable TypeScript syntax.*Node 26\\.0\\.0.*esbuild/
);
assert.equal(node26TransformCalls, 0);

// Transform-disabled probe on Node < 26 also falls through cleanly to actionable error.
const node24NoTransformOpts = { ...noEsbuildOpts, nodeVersion: '24.0.0', stripTypeScriptTypes: node26StripSpy };
assert.equal(
  utils.supportsNodeTypeScriptTransform({ nodeVersion: '24.0.0', stripTypeScriptTypes: node26StripSpy }),
  false
);
assert.throws(
  () => utils.runMigratedPartInContext('static/app/tier4-domain/non-erasable.js', {}, node24NoTransformOpts),
  /Non-erasable TypeScript syntax.*Node 24\\.0\\.0.*esbuild/
);

// Absent stripTypeScriptTypes (e.g. Node 22.12.0) preserves strict esbuild error diagnostic.
assert.equal(utils.supportsNodeTypeScriptTransform({ stripTypeScriptTypes: null }), false);
assert.throws(
  () => utils.runMigratedPartInContext('static/app/tier4-domain/main.js', {}, { ...noEsbuildOpts, stripTypeScriptTypes: null }),
  /Unable to resolve "esbuild"/
);

// 5. Property-access division after keyword property names (.default / ?.delete / .if()) must not corrupt regex lexing.
const propDivExports = utils.runMigratedPartInContext('static/app/tier4-domain/prop-div.js', {}, noEsbuildOpts);
assert.equal(propDivExports.out, 3);
assert.equal(propDivExports.hitCount, 3);

// 6. Anonymous `export default function/class` followed by `(...)` / `[...]` must preserve ASI declaration semantics.
const fnCtx = {};
const anonFnExports = utils.runMigratedPartInContext('static/app/tier4-domain/anon-default-fn.js', fnCtx, noEsbuildOpts);
assert.equal(typeof anonFnExports.default, 'function');
assert.equal(anonFnExports.default(), 42);
assert.equal(fnCtx.__ranFn, true);

const asyncFnCtx = {};
const anonAsyncFnExports = utils.runMigratedPartInContext('static/app/tier4-domain/anon-default-async-fn.js', asyncFnCtx, noEsbuildOpts);
assert.equal(typeof anonAsyncFnExports.default, 'function');
const asyncReturnVal = anonAsyncFnExports.default();
assert.ok(asyncReturnVal && typeof asyncReturnVal.then === 'function', 'anonymous async default export must return a Promise');
assert.equal(await asyncReturnVal, 7);
assert.equal(asyncFnCtx.__ranAsyncFn, true);

const clsCtx = { __arr1: [] };
const anonClsExports = utils.runMigratedPartInContext('static/app/tier4-domain/anon-default-class.js', clsCtx, noEsbuildOpts);
assert.equal(typeof anonClsExports.default, 'function');
assert.equal(new anonClsExports.default().tag, 'plain');
assert.deepEqual(Array.from(clsCtx.__arr1), [1, 2]);

const extCtx = { __arr2: [] };
const anonExtExports = utils.runMigratedPartInContext('static/app/tier4-domain/anon-default-class-extends.js', extCtx, noEsbuildOpts);
assert.equal(typeof anonExtExports.default, 'function');
const extInst = new anonExtExports.default();
assert.equal(extInst.base, 1);
assert.equal(extInst.sub, 2);
assert.deepEqual(Array.from(extCtx.__arr2), [3, 4]);

// 7. Interleaved `export ... from` and `import` preserve exact declaration evaluation order.
const orderCtx = { __evalOrder: [] };
const orderExports = utils.runMigratedPartInContext('static/app/tier4-domain/order-entry.js', orderCtx, noEsbuildOpts);
assert.deepEqual(Array.from(orderCtx.__evalOrder), ['first', 'second', 'third']);
assert.equal(orderExports.a, 1);
assert.equal(orderExports.c, 3);

// 8. Pure type-only named imports/re-exports elide require() (matching esbuild), while mixed default+type still requires.
const typeElideExports = utils.runMigratedPartInContext('static/app/tier4-domain/type-only-elide.js', {}, noEsbuildOpts);
assert.equal(typeElideExports.kept, 40);

// 9. Numeric literal + erased non-null assertion before `.` preserves token separation in both ESM and CJS.
const numDotEsm = utils.readMigratedPartSource('static/app/tier4-domain/num-dot.js', {
  ...noEsbuildOpts,
  transpile: true,
  format: 'esm',
});
assert.ok(numDotEsm.includes('1 .toString()'), numDotEsm);
assert.ok(!/(?<![a-zA-Z0-9_$])1\\.toString\\(\\)/.test(numDotEsm), numDotEsm);
assert.ok(numDotEsm.includes('x1.toString()'), numDotEsm);
const numDotExports = utils.runMigratedPartInContext('static/app/tier4-domain/num-dot.js', {}, noEsbuildOpts);
assert.equal(numDotExports.s, '1');
assert.equal(numDotExports.hex, 'ff');
assert.equal(numDotExports.exp, '100');
assert.equal(numDotExports.subNum, 8);
assert.equal(numDotExports.identNum, '9');

// 10. Division after object expressions vs regex literals after statement blocks both lex cleanly.
const objDivExports = utils.runMigratedPartInContext('static/app/tier4-domain/obj-div-and-block-regex.js', {}, noEsbuildOpts);
assert.equal(objDivExports.a, 6);
assert.equal(objDivExports.b, 4);
assert.equal(objDivExports.nested, 5);
assert.equal(objDivExports.ternaryDiv, 7);
assert.equal(objDivExports.keyWithClass, 8);
assert.equal(objDivExports.fnExprDiv, true);
assert.equal(objDivExports.afterFnExprDiv, 5);
assert.equal(Number.isNaN(objDivExports.nestedClassDiv), true);
assert.equal(objDivExports.afterNestedClassDiv, 4);
assert.equal(Number.isNaN(objDivExports.classExtendsFnDiv), true);
assert.equal(objDivExports.afterClassExtendsFnDiv, 4);
assert.equal(Number.isNaN(objDivExports.classExtendsObjDiv), true);
assert.equal(objDivExports.afterClassExtendsObjDiv, 4);
assert.equal(new objDivExports.ClassFieldDemo().class, 6);
assert.equal(objDivExports.afterClassFieldDiv, 4);
assert.equal(typeof objDivExports.of, 'function');
assert.equal(typeof objDivExports.ExtendsOf, 'function');
assert.equal(objDivExports.afterContextualClassOf, 4);
assert.deepEqual(Array.from(objDivExports.regexChecks), [true, true, true, true, true, true, true, true]);
assert.equal(objDivExports.default, 5);

// 10b. `for await (...)` loop header treats a following `/` as a regex literal, preserving subsequent top-level exports.
const forAwaitExports = utils.runMigratedPartInContext('static/app/tier4-domain/for-await-regex.js', {}, noEsbuildOpts);
assert.equal(forAwaitExports.b, 4);
assert.equal(await forAwaitExports.countBraceMatches(['a', '{b}', 'c', '{']), 2);

// 10c. Private identifiers `#extends` and `#new` are treated as property access, never keywords, preserving following regex literals and exports.
const privateIdentExports = utils.runMigratedPartInContext('static/app/tier4-domain/private-ident-extends.js', {}, noEsbuildOpts);
assert.equal(privateIdentExports.OuterPrivateExtends.hitExtends, true);
assert.equal(privateIdentExports.OuterPrivateExtends.hitNew, true);
assert.equal(privateIdentExports.b, 4);

// 10d. Generated import/re-export helper temps avoid colliding with user bindings named `__nekoImp1` / `__nekoRe1..3`.
const collisionExports = utils.runMigratedPartInContext('static/app/tier4-domain/temp-name-collision.js', {}, noEsbuildOpts);
assert.equal(collisionExports.__nekoImp1, 13);
assert.equal(collisionExports.__nekoRe1, 23);
assert.equal(collisionExports.__nekoRe2, 33);
assert.equal(collisionExports.__nekoRe3, 43);
assert.equal(collisionExports.directScale, 3);
assert.equal(collisionExports.SCALE_ALIAS, 3);

// 11. Real migrated static/app/app-interpage executes cleanly without esbuild.
const interpageCtx = { window: {} };
const interpageExports = utils.runMigratedPartInContext(
  'static/app/app-interpage/bootstrap-resources-and-model-reload.js',
  interpageCtx,
  {
    repoRoot,
    appShellPackageJson: missingPkg,
    reactChatPackageJson: missingPkg,
    nodePath: '',
  }
);
assert.equal(typeof interpageExports.createInterpageRuntime, 'function');
assert.equal(typeof interpageExports.initBootstrapResourcesAndModelReload, 'function');
assert.deepEqual(interpageCtx.window, {});
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        .replace("__UTILS__", json.dumps(str(REPO_ROOT / "static" / "app-part-test-utils.cjs")))
        .replace("__TMP_ROOT__", json.dumps(str(tmp_path)))
        .replace("__MANIFEST__", json.dumps(str(manifest_path)))
        .replace("__REPO_ROOT__", json.dumps(str(REPO_ROOT)))
    )
    result = run_node_script(node_path, node_script, rerun_safe=True)
    assert result.returncode == 0, result.stderr or result.stdout


def test_domain_source_paths_resolves_relative_directory_against_repo_root_not_cwd(
    tmp_path: Path,
) -> None:
    """Verify domainSourcePaths resolves relative directories against repoRoot, never process.cwd()."""
    node_path = shutil.which("node")
    if not node_path:
        pytest.skip("Node.js is required")

    target_repo = tmp_path / "target_repo"
    stale_cwd = tmp_path / "stale_cwd"

    # Target repo: two migrated directories (deleted on disk) + one unmigrated directory.
    ts_dir = target_repo / "frontend" / "app-shell" / "src" / "demo"
    ts_dir.mkdir(parents=True)
    migrated_a = ts_dir / "part-a.ts"
    migrated_b = ts_dir / "part-b.ts"
    migrated_a.write_text("export const fromTargetA = true;\n", encoding="utf-8")
    migrated_b.write_text("export const fromTargetB = true;\n", encoding="utf-8")

    manifest_path = target_repo / "frontend" / "app-shell" / "domain-sources.json"
    manifest_path.write_text(
        json.dumps(
            {
                "version": 1,
                "domains": {},
                "directories": {
                    "static/app/app-demo-manifest": {
                        "domain": "demo-manifest",
                        "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
                        "sources": ["frontend/app-shell/src/demo/part-a.ts"],
                    },
                    "static/app/app-demo-nomani": {
                        "domain": "demo-nomani",
                        "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
                        "sources": ["frontend/app-shell/src/demo/part-b.ts"],
                    },
                },
                "files": {
                    "static/app/app-demo-manifest/part-a.js": "frontend/app-shell/src/demo/part-a.ts",
                    "static/app/app-demo-nomani/part-b.js": "frontend/app-shell/src/demo/part-b.ts",
                },
            }
        ),
        encoding="utf-8",
    )

    # Target repo:
    # (1) app-demo-manifest has its own parts-manifest.json with reverse-alphabetical order
    #     ["z-first.js", "a-second.js"], proving relative-path resolution actually reads the
    #     target repo's manifest (not skipped, not alphabetical fallback, and not CWD).
    # (2) app-demo-unlisted has parts-manifest.json plus an unlisted JS file, proving the
    #     target repo's manifest strict unlisted-file guard fires on relative paths.
    # (3) app-demo-nomani has no on-disk directory in target repo (control against CWD files).
    # (4) app-legacy is an unmigrated directory.
    target_with_manifest = target_repo / "static" / "app" / "app-demo-manifest"
    target_with_manifest.mkdir(parents=True)
    target_z_first_js = target_with_manifest / "z-first.js"
    target_a_second_js = target_with_manifest / "a-second.js"
    target_z_first_js.write_text("window.__fromTargetZFirst = true;\n", encoding="utf-8")
    target_a_second_js.write_text("window.__fromTargetASecond = true;\n", encoding="utf-8")
    (target_with_manifest / "parts-manifest.json").write_text(
        json.dumps({"parts": ["z-first.js", "a-second.js"]}),
        encoding="utf-8",
    )

    target_unlisted_dir = target_repo / "static" / "app" / "app-demo-unlisted"
    target_unlisted_dir.mkdir(parents=True)
    (target_unlisted_dir / "listed.js").write_text("window.__listed = true;\n", encoding="utf-8")
    (target_unlisted_dir / "extra-unlisted.js").write_text("window.__unlisted = true;\n", encoding="utf-8")
    (target_unlisted_dir / "parts-manifest.json").write_text(
        json.dumps({"parts": ["listed.js"]}),
        encoding="utf-8",
    )

    target_unmigrated = target_repo / "static" / "app" / "app-legacy"
    target_unmigrated.mkdir(parents=True)
    target_legacy_js = target_unmigrated / "target-only.js"
    target_legacy_js.write_text("window.__fromTargetLegacy = true;\n", encoding="utf-8")

    # Separate CWD containing stale legacy files under the exact same relative paths:
    # (1) with parts-manifest.json, (2) without parts-manifest.json, (3) unmigrated directory.
    stale_with_manifest = stale_cwd / "static" / "app" / "app-demo-manifest"
    stale_with_manifest.mkdir(parents=True)
    (stale_with_manifest / "stale-manifest-part.js").write_text("// stale CWD manifest file\n", encoding="utf-8")
    (stale_with_manifest / "parts-manifest.json").write_text(
        json.dumps({"parts": ["stale-manifest-part.js"]}),
        encoding="utf-8",
    )

    stale_no_manifest = stale_cwd / "static" / "app" / "app-demo-nomani"
    stale_no_manifest.mkdir(parents=True)
    (stale_no_manifest / "stale-nomani-part.js").write_text("// stale CWD disk file\n", encoding="utf-8")
    (stale_no_manifest / "parts-manifest.json").write_text(
        json.dumps({"parts": ["stale-nomani-part.js"]}),
        encoding="utf-8",
    )

    stale_unmigrated = stale_cwd / "static" / "app" / "app-legacy"
    stale_unmigrated.mkdir(parents=True)
    (stale_unmigrated / "wrong-cwd.js").write_text("// wrong CWD legacy file\n", encoding="utf-8")

    node_script = (
        """
const assert = require('node:assert/strict');
const path = require('node:path');
const utils = require(__UTILS__);

const targetRepo = __TARGET_REPO__;
const staleCwd = __STALE_CWD__;
const expectedMigratedA = path.resolve(__EXPECTED_MIGRATED_A__);
const expectedTargetZFirst = path.resolve(__EXPECTED_TARGET_Z_FIRST__);
const expectedTargetASecond = path.resolve(__EXPECTED_TARGET_A_SECOND__);
const expectedMigratedB = path.resolve(__EXPECTED_MIGRATED_B__);
const expectedLegacy = path.resolve(__EXPECTED_LEGACY__);

process.chdir(staleCwd);

const migratedManifestPaths = utils.domainSourcePaths('static/app/app-demo-manifest', { repoRoot: targetRepo });
assert.deepEqual(
  migratedManifestPaths.map((p) => path.resolve(p)),
  [expectedMigratedA, expectedTargetZFirst, expectedTargetASecond]
);

const readManifestParts = utils.readJsParts('static/app/app-demo-manifest', { repoRoot: targetRepo });
assert.ok(readManifestParts.includes('fromTargetA'));
assert.ok(readManifestParts.includes('__fromTargetZFirst'));
assert.ok(readManifestParts.includes('__fromTargetASecond'));
assert.ok(
  readManifestParts.indexOf('__fromTargetZFirst') < readManifestParts.indexOf('__fromTargetASecond'),
  'readJsParts must preserve target parts-manifest.json order'
);
assert.ok(!readManifestParts.includes('stale CWD'));

assert.throws(
  () => utils.domainSourcePaths('static/app/app-demo-unlisted', { repoRoot: targetRepo }),
  /unlisted JavaScript parts/
);

const migratedDiskPaths = utils.domainSourcePaths('static/app/app-demo-nomani', { repoRoot: targetRepo });
assert.deepEqual(migratedDiskPaths.map((p) => path.resolve(p)), [expectedMigratedB]);

const unmigratedPaths = utils.domainSourcePaths('static/app/app-legacy', { repoRoot: targetRepo });
assert.deepEqual(unmigratedPaths.map((p) => path.resolve(p)), [expectedLegacy]);

const readLegacy = utils.readJsParts('static/app/app-legacy', { repoRoot: targetRepo });
assert.ok(readLegacy.includes('__fromTargetLegacy'));
assert.ok(!readLegacy.includes('wrong CWD'));
"""
        .replace("__UTILS__", json.dumps(str(REPO_ROOT / "static" / "app-part-test-utils.cjs")))
        .replace("__TARGET_REPO__", json.dumps(str(target_repo)))
        .replace("__STALE_CWD__", json.dumps(str(stale_cwd)))
        .replace("__EXPECTED_MIGRATED_A__", json.dumps(str(migrated_a)))
        .replace("__EXPECTED_TARGET_Z_FIRST__", json.dumps(str(target_z_first_js)))
        .replace("__EXPECTED_TARGET_A_SECOND__", json.dumps(str(target_a_second_js)))
        .replace("__EXPECTED_MIGRATED_B__", json.dumps(str(migrated_b)))
        .replace("__EXPECTED_LEGACY__", json.dumps(str(target_legacy_js)))
    )
    result = run_node_script(node_path, node_script, rerun_safe=True)
    assert result.returncode == 0, result.stderr or result.stdout
