# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.

"""Unit tests for frontend dist bundle validation in launcher_core and dev_launcher."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

from dotenv import load_dotenv
import pytest

from launcher_core import frontend_bundles as fb
from launcher_core import runtime as launcher_runtime
from scripts import check_nuitka_dist, maintain_local
from scripts.dev_launcher import __main__ as cli
from scripts.dev_launcher import backend as backend_mod
from scripts.dev_launcher import frontend as dev_frontend
from scripts.dev_launcher.config import (
    ConfigError,
    FastGithubConfig,
    FrontendConfig,
    LaunchConfig,
    LauncherConfig,
    RepoConfig,
    UpdateConfig,
    example_toml,
    load_config,
)
from scripts.dev_launcher.errors import classify
from scripts.dev_launcher.logbus import LogBus
from scripts.dev_launcher.pipeline import KIND_FRONTEND, Pipeline
from scripts.dev_launcher.state import LaunchState
from utils.frontend_outputs import FRONTEND_WORKSPACE_INPUTS, FRONTEND_WORKSPACES

_OLD_NS = 1_700_000_000_000_000_000
_DIST_NS = 1_700_000_100_000_000_000
_NEW_NS = 1_700_000_200_000_000_000


def _write_timed(path: Path, content: str | bytes, mtime_ns: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


def _make_healthy_repo(
    root: Path,
    *,
    with_interpage: bool = False,
    pet_bundle_js: str | None = None,
    chat_bundle_js: str | None = None,
    source_ns: int = _OLD_NS,
    dist_ns: int = _DIST_NS,
) -> Path:
    """Create a complete synthetic checkout covering all three frontend pipelines."""
    # 1. app-shell sources + manifest
    _write_timed(
        root / "frontend/app-shell/package.json",
        '{"name":"@neko/app-shell"}\n',
        source_ns,
    )
    _write_timed(
        root / "frontend/app-shell/src/entries/pet-shell.ts",
        "export const pet = true;\n",
        source_ns,
    )
    _write_timed(
        root / "frontend/shared-contracts/index.ts",
        "export type AppShellDomainName = 'interpage';\n",
        source_ns,
    )
    _write_timed(
        root / "frontend/shared-yui-guide/gesture.ts",
        "export const gesture = true;\n",
        source_ns,
    )
    manifest: dict[str, object] = {
        "version": 1,
        "domains": (
            {
                "interpage": {
                    "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
                    "initScript": "static/dist/app-shell/init.js",
                    "requiresGlobals": [],
                }
            }
            if with_interpage
            else {}
        ),
        "directories": {},
        "files": {},
    }
    _write_timed(
        root / "frontend/app-shell/domain-sources.json",
        json.dumps(manifest, indent=2) + "\n",
        source_ns,
    )

    # 2. react-neko-chat sources
    _write_timed(
        root / "frontend/react-neko-chat/package.json",
        '{"name":"react-neko-chat"}\n',
        source_ns,
    )
    _write_timed(
        root / "frontend/react-neko-chat/src/App.tsx",
        "export const App = () => null;\n",
        source_ns,
    )
    _write_timed(
        root / "frontend/shared/plugin-motifs/index.ts",
        "export const MOTIFS = [];\n",
        source_ns,
    )

    # 3. plugin-manager sources + external static inputs
    _write_timed(root / "plugin/sdk/hosted-ui/index.d.ts", "export {};\n", source_ns)
    _write_timed(
        root / "frontend/plugin-manager/package.json",
        '{"name":"plugin-manager"}\n',
        source_ns,
    )
    _write_timed(
        root / "frontend/plugin-manager/src/App.vue",
        "<template><div /></template>\n",
        source_ns,
    )
    _write_timed(root / "static/plugin-ui-sdk/display.js", "window.display = 1;\n", source_ns)
    _write_timed(root / "static/css/neko-ui.css", ":root { --nk-bg: #fff; }\n", source_ns)
    _write_timed(root / "static/neko-ui.js", "window.NekoUI = {};\n", source_ns)
    _write_timed(root / "static/avatar/avatar-ui-icons.js", "window.NekoIcons = {};\n", source_ns)
    _write_timed(root / "static/assets/ui/icon.svg", "<svg></svg>\n", source_ns)
    _write_timed(root / "static/assets/tutorial/highlight/paw.png", b"\x89PNG", source_ns)
    _write_timed(root / "static/assets/tutorial/ghost-cursor/cursor.png", b"\x89PNG", source_ns)

    # Dist outputs for all three pipelines
    default_shell = (
        '(function(){var r=window.__NEKO_APP_SHELL__;r.registerDomain("interpage",{init(){}});})();\n'
        if with_interpage
        else "(function(){window.__NEKO_APP_SHELL__={registerDomain(n,d){}};})();\n"
    )
    for filename in fb.APP_SHELL_REQUIRED_FILES:
        if filename == "neko-pet-shell.iife.js":
            body = pet_bundle_js if pet_bundle_js is not None else default_shell
        elif filename == "neko-chat-shell.iife.js":
            body = chat_bundle_js if chat_bundle_js is not None else default_shell
        else:
            body = f"(function(){{/* {filename} */}})();\n"
        _write_timed(root / "static/dist/app-shell" / filename, body, dist_ns)

    _write_timed(
        root / "static/react/neko-chat/neko-chat-window.iife.js",
        "(function(){window.NekoChatWindow={};})();\n",
        dist_ns,
    )
    _write_timed(
        root / "static/react/neko-chat/neko-chat-window.css",
        ".neko-chat { display: block; }\n",
        dist_ns,
    )
    _write_timed(
        root / "frontend/plugin-manager/dist/index.html",
        (
            '<!doctype html><html><head>'
            '<link rel="stylesheet" href="/ui/assets/app-css2-abc.css">'
            '<script type="module" src="/ui/assets/main-abc.js"></script>'
            "</head><body></body></html>\n"
        ),
        dist_ns,
    )
    _write_timed(
        root / "frontend/plugin-manager/dist/assets/main-abc.js",
        "console.log('pm');\n",
        dist_ns,
    )
    _write_timed(
        root / "frontend/plugin-manager/dist/assets/app-css2-abc.css",
        "body { margin: 0; }\n",
        dist_ns,
    )

    # Templates
    index_extra = (
        '<script src="/static/dist/app-shell/neko-pet-shell.iife.js?v={{ app_shell_asset_version }}"></script>\n'
        '<script src="/static/dist/app-shell/init.js?v={{ app_shell_asset_version }}" data-init-domain="interpage"></script>\n'
        if with_interpage
        else ""
    )
    chat_extra = (
        '<script src="/static/dist/app-shell/neko-chat-shell.iife.js?v={{ app_shell_asset_version }}"></script>\n'
        '<script src="/static/dist/app-shell/init.js?v={{ app_shell_asset_version }}" data-init-domain="interpage"></script>\n'
        if with_interpage
        else ""
    )
    _write_timed(
        root / "templates/index.html",
        (
            "<!doctype html><html><head>"
            '<link rel="stylesheet" href="/static/react/neko-chat/neko-chat-window.css?v={{ react_chat_asset_version }}">'
            "</head><body>"
            '<script src="/static/react/neko-chat/neko-chat-window.iife.js?v={{ react_chat_asset_version }}"></script>\n'
            f"{index_extra}"
            "</body></html>\n"
        ),
        source_ns,
    )
    _write_timed(
        root / "templates/chat.html",
        (
            "<!doctype html><html><head>"
            '<link rel="stylesheet" href="/static/react/neko-chat/neko-chat-window.css?v={{ react_chat_asset_version }}">'
            "</head><body>"
            '<script src="/static/react/neko-chat/neko-chat-window.iife.js?v={{ react_chat_asset_version }}"></script>\n'
            f"{chat_extra}"
            "</body></html>\n"
        ),
        source_ns,
    )
    return root


def _init_git_repo(repo: Path) -> None:
    def _git(*args: str) -> None:
        completed = subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
            cwd=str(repo),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert completed.returncode == 0, completed.stderr

    _git("init", "-b", "main")
    _git("add", "-A")
    _git("commit", "-m", "initial")


def _dev_launcher_config(work: Path, **overrides) -> LauncherConfig:
    base = dict(
        repo=RepoConfig(path=work, branch="main"),
        update=UpdateConfig(enabled=False),
        frontend=FrontendConfig(),
        fastgithub=FastGithubConfig(),
        launch=LaunchConfig(enabled=False),
    )
    base.update(overrides)
    return LauncherConfig(**base)


# --------------------------------------------------------------------------- #
# Declarative spec parity
# --------------------------------------------------------------------------- #


def test_launcher_tracks_root_workspace_inputs() -> None:
    repo = Path(__file__).resolve().parents[2]
    workspaces = json.loads((repo / "package.json").read_text(encoding="utf-8"))["workspaces"]
    assert tuple(workspaces) == FRONTEND_WORKSPACES
    assert set(FRONTEND_WORKSPACE_INPUTS) == {
        "package.json", "package-lock.json", *(f"{folder}/package.json" for folder in workspaces),
    }
    assert all((repo / source).is_file() for source in FRONTEND_WORKSPACE_INPUTS)


def test_bundle_specs_cover_all_three_pipelines_and_match_repo_contracts() -> None:
    assert fb.BUNDLE_NAMES == ("app-shell", "react-neko-chat", "plugin-manager")
    assert fb.APP_SHELL_REQUIRED_FILES == (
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
    assert fb.REACT_CHAT_REQUIRED_FILES == (
        "neko-chat-window.iife.js",
        "neko-chat-window.css",
    )
    assert fb.PLUGIN_MANAGER_REQUIRED_FILES == ("index.html",)

    assert {spec.output_dir for spec in fb.FRONTEND_BUNDLE_SPECS} == set(maintain_local.BUILD_OUTPUTS)
    assert fb.APP_SHELL_REQUIRED_FILES == maintain_local.APP_SHELL_REQUIRED_FILES

    nuitka_assets = set(check_nuitka_dist._REQUIRED_ASSETS)
    for spec in fb.FRONTEND_BUNDLE_SPECS:
        for required_file in spec.required_files:
            assert (spec.output_dir, required_file) in nuitka_assets


# --------------------------------------------------------------------------- #
# Missing & empty outputs
# --------------------------------------------------------------------------- #


def test_frozen_release_rejects_each_empty_frontend_artifact(tmp_path: Path) -> None:
    for spec in fb.FRONTEND_BUNDLE_SPECS:
        for name in spec.required_files:
            artifact = tmp_path / spec.output_dir / name
            artifact.parent.mkdir(parents=True, exist_ok=True)
            artifact.write_bytes(b"")
            assert check_nuitka_dist._check_asset(tmp_path, spec.output_dir, name) == f"empty: {spec.output_dir}/{name}"
            artifact.write_bytes(b"ok")
            assert check_nuitka_dist._check_asset(tmp_path, spec.output_dir, name) is None


def test_healthy_repo_passes_full_validation(tmp_path: Path) -> None:
    _make_healthy_repo(tmp_path, with_interpage=True)

    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is True
    assert report.issues == ()
    assert report.checked_bundles == ("app-shell", "react-neko-chat", "plugin-manager")
    assert dev_frontend.frontend_outputs_missing(tmp_path) is False


@pytest.mark.parametrize(
    ("bundle", "rel_path"),
    [
        ("app-shell", "static/dist/app-shell/neko-pet-shell.iife.js"),
        ("app-shell", "static/dist/app-shell/neko-chat-shell.iife.js"),
        ("app-shell", "static/dist/app-shell/neko-avatar-buttons-base.iife.js"),
        ("app-shell", "static/dist/app-shell/neko-minimized-preview.iife.js"),
        ("app-shell", "static/dist/app-shell/neko-guide-core.iife.js"),
        ("app-shell", "static/dist/app-shell/neko-chat-sync.iife.js"),
        ("app-shell", "static/dist/app-shell/neko-drawing-guess.iife.js"),
        ("app-shell", "static/dist/app-shell/neko-visit-persona.iife.js"),
        ("app-shell", "static/dist/app-shell/neko-terminal-boot.iife.js"),
        ("app-shell", "static/dist/app-shell/neko-prompt-shared.iife.js"),
        ("app-shell", "static/dist/app-shell/neko-agent-hud.iife.js"),
        ("app-shell", "static/dist/app-shell/neko-crop-overlay.iife.js"),
        ("app-shell", "static/dist/app-shell/neko-screen-inspection.js"),
        ("app-shell", "static/dist/app-shell/neko-settings-window.iife.js"),
        ("app-shell", "static/dist/app-shell/neko-storage-location.iife.js"),
        ("app-shell", "static/dist/app-shell/init.js"),
        ("react-neko-chat", "static/react/neko-chat/neko-chat-window.iife.js"),
        ("react-neko-chat", "static/react/neko-chat/neko-chat-window.css"),
        ("plugin-manager", "frontend/plugin-manager/dist/index.html"),
        ("plugin-manager", "frontend/plugin-manager/dist/assets/main-abc.js"),
        ("plugin-manager", "frontend/plugin-manager/dist/assets/app-css2-abc.css"),
    ],
)
def test_missing_single_required_file_is_detected(tmp_path: Path, bundle: str, rel_path: str) -> None:
    _make_healthy_repo(tmp_path)
    (tmp_path / rel_path).unlink()

    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is False
    assert report.has_missing_outputs is True
    assert any(
        issue.bundle == bundle and issue.code == "missing_output" and issue.path == rel_path
        for issue in report.issues
    )
    assert dev_frontend.frontend_outputs_missing(tmp_path) is True


@pytest.mark.parametrize(
    ("bundle", "rel_path"),
    [
        ("app-shell", "static/dist/app-shell/init.js"),
        ("react-neko-chat", "static/react/neko-chat/neko-chat-window.css"),
        ("plugin-manager", "frontend/plugin-manager/dist/index.html"),
        ("plugin-manager", "frontend/plugin-manager/dist/assets/main-abc.js"),
    ],
)
def test_empty_zero_byte_dist_output_is_detected(tmp_path: Path, bundle: str, rel_path: str) -> None:
    _make_healthy_repo(tmp_path)
    _write_timed(tmp_path / rel_path, "", _DIST_NS)

    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is False
    assert report.has_missing_outputs is True
    assert any(
        issue.bundle == bundle and issue.code == "empty_output" and issue.path == rel_path
        for issue in report.issues
    )
    assert dev_frontend.frontend_outputs_missing(tmp_path) is True


def test_plugin_manager_entrypoint_rejects_parent_path_traversal(tmp_path: Path) -> None:
    _make_healthy_repo(tmp_path)
    _write_timed(tmp_path / "outside.js", "secret();\n", _DIST_NS)
    _write_timed(
        tmp_path / "frontend/plugin-manager/dist/index.html",
        '<!doctype html><html><head><script src="/ui/../../../outside.js"></script></head></html>\n',
        _DIST_NS,
    )

    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is False
    assert any(
        issue.bundle == "plugin-manager" and issue.code == "missing_output"
        for issue in report.issues
    )


# --------------------------------------------------------------------------- #
# Freshness (source mtime > dist mtime)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("bundle", "source_rel"),
    [
        ("app-shell", "frontend/app-shell/src/entries/pet-shell.ts"),
        ("app-shell", "frontend/app-shell/domain-sources.json"),
        ("app-shell", "frontend/shared-contracts/index.ts"),
        ("app-shell", "frontend/shared-yui-guide/gesture.ts"),
        ("plugin-manager", "frontend/shared-yui-guide/gesture.ts"),
        ("react-neko-chat", "frontend/react-neko-chat/src/App.tsx"),
        ("react-neko-chat", "frontend/shared-contracts/index.ts"),
        ("plugin-manager", "plugin/sdk/hosted-ui/index.d.ts"),
        ("react-neko-chat", "frontend/shared/plugin-motifs/index.ts"),
        ("plugin-manager", "frontend/plugin-manager/src/App.vue"),
        ("plugin-manager", "frontend/shared/plugin-motifs/index.ts"),
        ("plugin-manager", "static/plugin-ui-sdk/display.js"),
        ("plugin-manager", "static/css/neko-ui.css"),
        ("plugin-manager", "static/neko-ui.js"),
        ("plugin-manager", "static/avatar/avatar-ui-icons.js"),
        ("plugin-manager", "static/assets/ui/icon.svg"),
        ("plugin-manager", "static/assets/tutorial/highlight/paw.png"),
        ("plugin-manager", "static/assets/tutorial/ghost-cursor/cursor.png"),
    ],
)
def test_stale_bundle_detected_when_source_is_newer_than_dist(
    tmp_path: Path,
    bundle: str,
    source_rel: str,
) -> None:
    _make_healthy_repo(tmp_path)
    os.utime(tmp_path / source_rel, ns=(_NEW_NS, _NEW_NS))

    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is False
    assert report.has_stale_bundles is True
    assert any(
        issue.bundle == bundle and issue.code == "stale_bundle" and source_rel in issue.summary
        for issue in report.issues
    )


def _make_workspace_repo(root: Path) -> None:
    _make_healthy_repo(root)
    _write_timed(root / "package.json", json.dumps({"workspaces": FRONTEND_WORKSPACES}), _OLD_NS)
    _write_timed(root / "package-lock.json", '{"lockfileVersion": 3}', _OLD_NS)
    for name in ("shared-yui-guide", "shared-contracts"):
        _write_timed(root / f"frontend/{name}/package.json", json.dumps({"name": f"@neko/{name}"}), _OLD_NS)


def test_desktop_output_check_rejects_empty_workspace_artifacts(tmp_path: Path) -> None:
    if os.name == "nt":
        # System32\bash.exe belongs to WSL and does not share these paths.
        shell = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git/bin/bash.exe"
        bash = str(shell) if shell.is_file() else None
    else:
        bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash is unavailable")

    _make_workspace_repo(tmp_path)
    for name in ("yui-lolita", "yui-origin", "yui-sister"):
        _write_timed(tmp_path / f"static/{name}/{name}.model3.json", "{}", _OLD_NS)
        _write_timed(tmp_path / f"static/pngtuber/{name}/model.json", "{}", _OLD_NS)
    _write_timed(tmp_path / "static/pngtuber-catalog.json", "{}", _OLD_NS)
    _write_timed(tmp_path / "static/js/model_manager/pngtuber-downloads.js", "export {}", _OLD_NS)
    verifier = Path(__file__).resolve().parents[2] / "scripts/verify_frontend_build.sh"

    def verify():
        return subprocess.run(
            [bash, verifier.as_posix()], cwd=tmp_path, capture_output=True, text=True, timeout=15,
        )

    assert verify().returncode == 0
    for rel in (
        "static/react/neko-chat/neko-chat-window.iife.js",
        "static/react/neko-chat/neko-chat-window.css",
        "frontend/plugin-manager/dist/index.html",
    ):
        file = tmp_path / rel
        original = file.read_bytes()
        file.write_bytes(b"")
        failure = verify()
        assert failure.returncode != 0 and rel in failure.stderr
        file.write_bytes(original)


@pytest.mark.parametrize("source_rel", FRONTEND_WORKSPACE_INPUTS)
def test_workspace_installation_inputs_invalidate_every_dist_and_detect_noop_builds(
    tmp_path: Path, source_rel: str,
) -> None:
    _make_workspace_repo(tmp_path)
    before = fb.bundle_output_mtimes(tmp_path)
    assert fb.validate_frontend_bundles(tmp_path).ok
    os.utime(tmp_path / source_rel, ns=(_NEW_NS, _NEW_NS))

    report = fb.validate_frontend_bundles(tmp_path)
    assert {issue.bundle for issue in report.issues} == set(fb.BUNDLE_NAMES)
    assert all(issue.code == "stale_bundle" and source_rel in issue.summary for issue in report.issues)

    issues, warnings = fb.find_unrefreshed_stale_bundles(tmp_path, before_output_mtimes=before)
    assert not warnings
    assert {issue.path for issue in issues} == {path for files in before.values() for path in files}


@pytest.mark.parametrize(
    ("source_rel", "consumers"),
    [
        ("frontend/shared-contracts/index.ts", {"app-shell", "react-neko-chat"}),
        ("plugin/sdk/hosted-ui/index.d.ts", {"plugin-manager"}),
        ("frontend/shared-yui-guide/gesture.ts", {"app-shell", "plugin-manager"}),
        ("frontend/shared/plugin-motifs/index.ts", {"react-neko-chat", "plugin-manager"}),
    ],
)
def test_shared_sources_only_invalidate_bundles_that_use_them(
    tmp_path: Path, source_rel: str, consumers: set[str],
) -> None:
    _make_workspace_repo(tmp_path)
    os.utime(tmp_path / source_rel, ns=(_NEW_NS, _NEW_NS))
    report = fb.validate_frontend_bundles(tmp_path)
    assert {issue.bundle for issue in report.issues} == consumers


def test_ignored_non_build_files_do_not_trigger_staleness(tmp_path: Path) -> None:
    _make_healthy_repo(tmp_path)
    ignored = (
        ".env",
        "frontend/app-shell/node_modules/pkg/index.js",
        "frontend/app-shell/src/runtime-registry.test.ts",
        "frontend/react-neko-chat/src/App.test.tsx",
        "frontend/react-neko-chat/README.md",
        "frontend/plugin-manager/tests/e2e.spec.ts",
        "frontend/plugin-manager/playwright.config.ts",
        "frontend/plugin-manager/.gitignore",
        "frontend/plugin-manager/tsconfig.tsbuildinfo",
        "frontend/plugin-manager/.eslintcache",
        "frontend/plugin-manager/.stylelintcache",
        "frontend/plugin-manager/.prettiercache",
        "frontend/plugin-manager/vitest.cache/entry.js",
        "frontend/plugin-manager/.env.example",
        "frontend/plugin-manager/.env.development",
        "frontend/plugin-manager/.env.development.local",
        "frontend/plugin-manager/.env.test",
    )
    for rel in ignored:
        _write_timed(tmp_path / rel, "updated\n", _NEW_NS)

    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is True
    assert report.issues == ()


@pytest.mark.parametrize(
    ("bundle", "env_rel"),
    [
        ("plugin-manager", "frontend/plugin-manager/.env"),
        ("plugin-manager", "frontend/plugin-manager/.env.local"),
        ("plugin-manager", "frontend/plugin-manager/.env.production"),
        ("plugin-manager", "frontend/plugin-manager/.env.production.local"),
        ("react-neko-chat", "frontend/react-neko-chat/.env.production"),
    ],
)
def test_vite_production_env_files_trigger_staleness(
    tmp_path: Path,
    bundle: str,
    env_rel: str,
) -> None:
    _make_healthy_repo(tmp_path)
    _write_timed(tmp_path / env_rel, "VITE_API_BASE_URL=http://127.0.0.1:49999\n", _NEW_NS)

    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is False
    assert report.has_stale_bundles is True
    assert any(
        issue.bundle == bundle and issue.code == "stale_bundle" and env_rel in issue.summary
        for issue in report.issues
    )


def test_equal_source_and_dist_timestamps_are_not_stale(tmp_path: Path) -> None:
    _make_healthy_repo(tmp_path, source_ns=_DIST_NS, dist_ns=_DIST_NS)

    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is True


def test_exclude_freshness_bundles_only_defers_freshness_for_named_bundles(tmp_path: Path) -> None:
    _make_healthy_repo(tmp_path)
    os.utime(tmp_path / "frontend/plugin-manager/src/App.vue", ns=(_NEW_NS, _NEW_NS))

    deferred = fb.validate_frontend_bundles(
        tmp_path,
        exclude_freshness_bundles=("plugin-manager",),
    )
    assert deferred.ok is True

    # Other bundles are still checked for freshness.
    os.utime(tmp_path / "frontend/app-shell/src/entries/pet-shell.ts", ns=(_NEW_NS, _NEW_NS))
    still_checked = fb.validate_frontend_bundles(
        tmp_path,
        exclude_freshness_bundles=("plugin-manager",),
    )
    assert still_checked.ok is False
    assert [issue.bundle for issue in still_checked.issues] == ["app-shell"]

    # Missing outputs on the excluded-freshness bundle are still caught.
    (tmp_path / "frontend/plugin-manager/dist/index.html").unlink()
    missing = fb.validate_frontend_bundles(
        tmp_path,
        exclude_freshness_bundles=("plugin-manager",),
    )
    assert any(
        issue.bundle == "plugin-manager" and issue.code == "missing_output"
        for issue in missing.issues
    )


# --------------------------------------------------------------------------- #
# Template & domain-sources.json consistency (PR #4949 scenario)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "bundle_js",
    [
        '(function(){var e=window.__NEKO_APP_SHELL__;e.registerDomain("interpage",{init(){}});})();\n',
        "(function(){const a=1,t='interpage',b=2;window.__NEKO_APP_SHELL__.registerDomain(t,{init(){}});})();\n",
        '(function(){const C={NAME:"interpage"};window.__NEKO_APP_SHELL__?.registerDomain(C.NAME,{init(){}});})();\n',
        '(function(){window.__NEKO_APP_SHELL__["registerDomain"]("interpage",{init(){}});})();\n',
    ],
)
def test_domain_registration_detection_handles_minified_esbuild_forms(
    tmp_path: Path,
    bundle_js: str,
) -> None:
    _make_healthy_repo(
        tmp_path,
        with_interpage=True,
        pet_bundle_js=bundle_js,
        chat_bundle_js=bundle_js,
    )

    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is True, report.issues


def test_stale_app_shell_missing_interpage_domain_fails_even_with_newer_mtime(
    tmp_path: Path,
) -> None:
    old_bundle = "(function(){window.__NEKO_APP_SHELL__={registerDomain(n,d){}};})();\n"
    _make_healthy_repo(
        tmp_path,
        with_interpage=True,
        pet_bundle_js=old_bundle,
        chat_bundle_js=old_bundle,
        source_ns=_OLD_NS,
        dist_ns=_NEW_NS,
    )

    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is False
    assert report.has_stale_bundles is False
    assert report.has_contract_mismatches is True
    codes = {(issue.code, issue.path) for issue in report.issues}
    assert ("manifest_domain_missing_in_bundle", "static/dist/app-shell/neko-pet-shell.iife.js") in codes
    assert ("template_domain_missing_in_bundle", "static/dist/app-shell/neko-pet-shell.iife.js") in codes
    assert ("template_domain_missing_in_bundle", "static/dist/app-shell/neko-chat-shell.iife.js") in codes


def test_stale_chat_shell_caught_even_when_manifest_pet_shell_is_updated(tmp_path: Path) -> None:
    updated_pet = '(function(){window.__NEKO_APP_SHELL__.registerDomain("interpage",{init(){}});})();\n'
    stale_chat = "(function(){window.__NEKO_APP_SHELL__={registerDomain(n,d){}};})();\n"
    _make_healthy_repo(
        tmp_path,
        with_interpage=True,
        pet_bundle_js=updated_pet,
        chat_bundle_js=stale_chat,
    )

    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is False
    assert any(
        issue.code == "template_domain_missing_in_bundle"
        and issue.path == "static/dist/app-shell/neko-chat-shell.iife.js"
        for issue in report.issues
    )


def test_unrelated_string_literal_in_other_scope_does_not_satisfy_domain_check(
    tmp_path: Path,
) -> None:
    bundle = (
        '(function(){function a(){const t="ui";return t}'
        'function b(e){const t="interpage";e.registerDomain(t,{init(){}})}})();\n'
    )
    _make_healthy_repo(tmp_path, with_interpage=True, pet_bundle_js=bundle, chat_bundle_js=bundle)
    manifest_path = tmp_path / "frontend/app-shell/domain-sources.json"
    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_data["domains"]["ui"] = {
        "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
        "initScript": "static/dist/app-shell/init.js",
        "requiresGlobals": [],
    }
    _write_timed(manifest_path, json.dumps(manifest_data, indent=2) + "\n", _OLD_NS)
    _write_timed(
        tmp_path / "templates/index.html",
        (
            "<!doctype html><html><body>"
            '<script src="/static/dist/app-shell/neko-pet-shell.iife.js"></script>'
            '<script src="/static/dist/app-shell/init.js" data-init-domain="interpage, ui"></script>'
            "</body></html>\n"
        ),
        _OLD_NS,
    )

    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is False
    assert any(
        issue.code == "manifest_domain_missing_in_bundle" and "'ui'" in issue.summary
        for issue in report.issues
    )
    assert any(
        issue.code == "template_domain_missing_in_bundle" and "'ui'" in issue.summary
        for issue in report.issues
    )


def test_missing_or_invalid_domain_manifest_is_reported(tmp_path: Path) -> None:
    _make_healthy_repo(tmp_path, with_interpage=True)

    # 1. Missing domain-sources.json while templates activate data-init-domain
    (tmp_path / "frontend/app-shell/domain-sources.json").unlink()
    missing_report = fb.validate_frontend_bundles(tmp_path)
    assert missing_report.ok is False
    assert any(issue.code == "manifest_missing" for issue in missing_report.issues)

    # 2. Invalid JSON
    _write_timed(tmp_path / "frontend/app-shell/domain-sources.json", "{bad json", _OLD_NS)
    invalid_report = fb.validate_frontend_bundles(tmp_path)
    assert invalid_report.ok is False
    assert any(issue.code == "manifest_invalid" for issue in invalid_report.issues)

    # 3. Path traversal in manifest bundle path
    _write_timed(
        tmp_path / "frontend/app-shell/domain-sources.json",
        json.dumps(
            {
                "version": 1,
                "domains": {"interpage": {"bundle": "../outside.js"}},
                "directories": {},
                "files": {},
            }
        ),
        _OLD_NS,
    )
    traversal_report = fb.validate_frontend_bundles(tmp_path)
    assert traversal_report.ok is False
    assert any(
        issue.code == "manifest_invalid" and issue.path == "../outside.js"
        for issue in traversal_report.issues
    )


def test_template_script_ordering_and_html_comments(tmp_path: Path) -> None:
    _make_healthy_repo(tmp_path, with_interpage=True)
    # init.js placed BEFORE the shell bundle must fail; commented-out domain must be ignored.
    _write_timed(
        tmp_path / "templates/index.html",
        (
            "<!doctype html><html><body>"
            '<!-- <script src="/static/dist/app-shell/init.js" data-init-domain="ghost"></script> -->'
            '<script src="/static/dist/app-shell/init.js" data-init-domain="interpage"></script>'
            '<script src="/static/dist/app-shell/neko-pet-shell.iife.js"></script>'
            "</body></html>\n"
        ),
        _OLD_NS,
    )

    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is False
    assert any(issue.code == "template_missing_shell_bundle" for issue in report.issues)
    assert not any("ghost" in issue.summary for issue in report.issues)


def test_template_missing_react_chat_asset_reports_template_asset_missing(tmp_path: Path) -> None:
    _make_healthy_repo(tmp_path)
    (tmp_path / "static/react/neko-chat/neko-chat-window.css").unlink()

    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is False
    assert any(
        issue.bundle == "react-neko-chat"
        and issue.code == "template_asset_missing"
        and issue.path == "static/react/neko-chat/neko-chat-window.css"
        for issue in report.issues
    )


# --------------------------------------------------------------------------- #
# Frozen exemption & launcher_core.runtime preflight
# --------------------------------------------------------------------------- #


def test_frozen_builds_are_exempted_by_validator_and_runtime_preflight(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    # Empty directory would fail every source check if not frozen.
    direct = fb.validate_frontend_bundles(tmp_path, is_frozen=True)
    assert direct.ok is True
    assert direct.skipped is True
    assert direct.skip_reason == "frozen"

    monkeypatch.setattr(launcher_runtime, "IS_FROZEN", True)
    monkeypatch.setenv(fb.STRICT_CHECK_ENV, "1")
    called: list[bool] = []
    monkeypatch.setattr(
        launcher_runtime,
        "validate_frontend_bundles",
        lambda *a, **k: called.append(True) or direct,
    )
    monkeypatch.setattr(
        launcher_runtime,
        "report_startup_failure",
        lambda *a, **k: pytest.fail("frozen build must never abort on frontend bundle check"),
    )

    assert launcher_runtime._preflight_frontend_bundles(tmp_path) is True
    assert called == []
    assert capsys.readouterr().out == ""


def test_runtime_preflight_warns_without_blocking_no_node_source_run(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    _make_healthy_repo(tmp_path)
    (tmp_path / "static/dist/app-shell/init.js").unlink()

    monkeypatch.setattr(launcher_runtime, "IS_FROZEN", False)
    monkeypatch.delenv(fb.STRICT_CHECK_ENV, raising=False)
    monkeypatch.delenv(fb.SKIP_CHECK_ENV, raising=False)
    monkeypatch.delenv(fb.DEV_BUNDLES_ENV, raising=False)
    monkeypatch.setattr(
        launcher_runtime,
        "report_startup_failure",
        lambda *a, **k: pytest.fail("default source preflight must warn, not abort"),
    )

    assert launcher_runtime._preflight_frontend_bundles(tmp_path) is True
    out = capsys.readouterr().out
    assert "[Launcher] WARNING: Frontend dist bundle validation failed" in out
    assert "app-shell:missing_output" in out
    assert fb.rebuild_command_hint() in out


def test_runtime_preflight_fails_fast_when_strict_env_is_set(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    _make_healthy_repo(tmp_path)
    os.utime(tmp_path / "frontend/react-neko-chat/src/App.tsx", ns=(_NEW_NS, _NEW_NS))

    monkeypatch.setattr(launcher_runtime, "IS_FROZEN", False)
    monkeypatch.setenv(fb.STRICT_CHECK_ENV, "1")
    monkeypatch.delenv(fb.SKIP_CHECK_ENV, raising=False)
    monkeypatch.delenv(fb.DEV_BUNDLES_ENV, raising=False)
    failures: list[str] = []
    monkeypatch.setattr(
        launcher_runtime,
        "report_startup_failure",
        lambda msg, **k: failures.append(msg),
    )

    assert launcher_runtime._preflight_frontend_bundles(tmp_path) is False
    out = capsys.readouterr().out
    assert "[Launcher] ERROR: Frontend dist bundle validation failed" in out
    assert "react-neko-chat:stale_bundle" in out
    assert len(failures) == 1
    assert "react-neko-chat:stale_bundle" in failures[0]


def test_runtime_preflight_skips_for_non_frontend_dir_or_skip_env(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(launcher_runtime, "IS_FROZEN", False)
    monkeypatch.setenv(fb.STRICT_CHECK_ENV, "1")
    monkeypatch.delenv(fb.SKIP_CHECK_ENV, raising=False)
    monkeypatch.delenv(fb.DEV_BUNDLES_ENV, raising=False)

    # Empty dir without frontend/ or templates/ skips cleanly (pure backend tests).
    assert launcher_runtime._preflight_frontend_bundles(tmp_path) is True
    assert capsys.readouterr().out == ""

    # Explicit opt-out env skips even a broken source checkout.
    _make_healthy_repo(tmp_path)
    (tmp_path / "static/react/neko-chat/neko-chat-window.css").unlink()
    monkeypatch.setenv(fb.SKIP_CHECK_ENV, "1")
    assert launcher_runtime._preflight_frontend_bundles(tmp_path) is True
    assert capsys.readouterr().out == ""


# --------------------------------------------------------------------------- #
# dev_launcher build_frontend + Pipeline integration
# --------------------------------------------------------------------------- #


def _write_noop_build_script(repo: Path, body_py: str) -> str:
    runner = repo / "_fake_build.py"
    runner.write_text(body_py, encoding="utf-8")
    if sys.platform == "win32":
        script = repo / "fake_build.bat"
        script.write_text(f'@"{sys.executable}" "{runner}"\n', encoding="utf-8")
    else:
        script = repo / "fake_build.sh"
        script.write_text(
            f"#!/bin/sh\n{shlex.quote(sys.executable)} {shlex.quote(str(runner))}\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
    return script.name


def test_build_frontend_rejects_zero_exit_when_outputs_remain_broken(tmp_path: Path) -> None:
    _make_healthy_repo(tmp_path)
    (tmp_path / "static/react/neko-chat/neko-chat-window.css").unlink()
    script_name = _write_noop_build_script(tmp_path, "import sys; sys.exit(0)\n")
    config = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(build_script=script_name),
    )
    bus = LogBus()

    ok = dev_frontend.build_frontend(config, bus, dry_run=False)

    assert ok is False
    assert "产物校验未通过" in bus.text()
    assert "neko-chat-window.css" in bus.text()


def test_build_frontend_succeeds_when_script_refreshes_stale_dist(tmp_path: Path) -> None:
    _make_healthy_repo(tmp_path, with_interpage=True)
    os.utime(tmp_path / "frontend/app-shell/src/entries/pet-shell.ts", ns=(_NEW_NS, _NEW_NS))
    script_name = _write_noop_build_script(
        tmp_path,
        (
            "import os, pathlib\n"
            f"ts = {_NEW_NS + 10_000_000}\n"
            "for p in pathlib.Path('static/dist/app-shell').glob('*'):\n"
            "    os.utime(p, ns=(ts, ts))\n"
        ),
    )
    config = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(build_script=script_name),
    )
    bus = LogBus()

    ok = dev_frontend.build_frontend(config, bus, dry_run=False)

    assert ok is True
    assert "前端构建完成" in bus.text()


def test_pipeline_triggers_rebuild_when_build_would_otherwise_be_skipped_for_stale_dist(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path)
    _init_git_repo(tmp_path)
    # Local uncommitted edit newer than dist with zero git commit diff.
    os.utime(tmp_path / "frontend/react-neko-chat/src/App.tsx", ns=(_NEW_NS, _NEW_NS))

    builds: list[bool] = []
    monkeypatch.setattr(dev_frontend, "build_frontend", lambda *a, **k: builds.append(True) or True)

    result = Pipeline(_dev_launcher_config(tmp_path), LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.ok is True
    assert builds == [True]
    assert result.report.frontend_action == "build"


def test_local_workspace_lock_edit_triggers_one_build_then_reuses_fresh_outputs(
    tmp_path: Path, monkeypatch,
) -> None:
    _make_workspace_repo(tmp_path)
    _init_git_repo(tmp_path)
    os.utime(tmp_path / "package-lock.json", ns=(_NEW_NS, _NEW_NS))
    builds = []

    def rebuild(*_args, **_kwargs):
        builds.append(True)
        for outputs in fb.bundle_output_mtimes(tmp_path).values():
            for path in outputs:
                os.utime(tmp_path / path, ns=(_NEW_NS, _NEW_NS))
        return True

    monkeypatch.setattr(dev_frontend, "build_frontend", rebuild)
    monkeypatch.setattr(dev_frontend, "ensure_node_dependencies", lambda *a, **k: True)
    state = LaunchState()
    config = _dev_launcher_config(tmp_path)
    first = Pipeline(config, LogBus(), state=state).run(dry_run=False)
    assert first.ok and first.report.frontend_action == "build"
    assert fb.validate_frontend_bundles(tmp_path).ok

    # npm's hidden lock and individual installed files are generated cache entries.
    for path in ("node_modules/.package-lock.json", "node_modules/vite/dist/node/index.js"):
        _write_timed(tmp_path / path, "generated", _NEW_NS + 10_000_000)
    second = Pipeline(config, LogBus(), state=state).run(dry_run=False)
    assert second.ok and second.report.frontend_action == "skipped"
    assert builds == [True]


def test_pipeline_failed_build_with_missing_outputs_fails_fast_and_does_not_launch_backend(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path)
    _init_git_repo(tmp_path)
    (tmp_path / "static/dist/app-shell/init.js").unlink()

    monkeypatch.setattr(dev_frontend, "build_frontend", lambda *a, **k: False)
    monkeypatch.setattr(
        backend_mod.Backend,
        "try_attach",
        lambda self: pytest.fail("broken frontend dist must fail fast before try_attach"),
    )
    monkeypatch.setattr(
        backend_mod.Backend,
        "spawn",
        lambda self: pytest.fail("broken frontend dist must fail fast before spawn"),
    )

    state = LaunchState()
    config = _dev_launcher_config(tmp_path, launch=LaunchConfig(enabled=True, command=("noop",)))
    result = Pipeline(config, LogBus(), state=state).run(dry_run=False)

    assert result.ok is False
    assert result.kind == KIND_FRONTEND
    assert result.report.frontend_degraded is True
    assert any("app-shell:missing_output" in item for item in result.report.frontend_issues)
    assert state.frontend_pending is True
    assert result.failure is not None
    assert "前端构建产物" in classify(result.failure.detail)


def test_pipeline_failed_build_with_stale_bundle_fails_fast_by_default(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path)
    _init_git_repo(tmp_path)
    os.utime(tmp_path / "frontend/plugin-manager/src/App.vue", ns=(_NEW_NS, _NEW_NS))

    monkeypatch.setattr(dev_frontend, "build_frontend", lambda *a, **k: False)
    monkeypatch.setattr(
        backend_mod.Backend,
        "try_attach",
        lambda self: pytest.fail("stale frontend dist must fail fast before try_attach"),
    )

    state = LaunchState()
    config = _dev_launcher_config(tmp_path, launch=LaunchConfig(enabled=True, command=("noop",)))
    result = Pipeline(config, LogBus(), state=state).run(dry_run=False)

    assert result.ok is False
    assert result.kind == KIND_FRONTEND
    assert result.report.frontend_degraded is True
    assert any("plugin-manager:stale_bundle" in item for item in result.report.frontend_issues)
    assert state.frontend_pending is True


def test_pipeline_failed_build_with_template_domain_mismatch_fails_fast(
    tmp_path: Path,
    monkeypatch,
) -> None:
    old_bundle = "(function(){window.__NEKO_APP_SHELL__={registerDomain(n,d){}};})();\n"
    _make_healthy_repo(
        tmp_path,
        with_interpage=True,
        pet_bundle_js=old_bundle,
        chat_bundle_js=old_bundle,
        source_ns=_OLD_NS,
        dist_ns=_NEW_NS,
    )
    _init_git_repo(tmp_path)

    monkeypatch.setattr(dev_frontend, "build_frontend", lambda *a, **k: False)
    monkeypatch.setattr(
        backend_mod.Backend,
        "try_attach",
        lambda self: pytest.fail("template/domain mismatch must fail fast before try_attach"),
    )

    state = LaunchState()
    config = _dev_launcher_config(tmp_path, launch=LaunchConfig(enabled=True, command=("noop",)))
    result = Pipeline(config, LogBus(), state=state).run(dry_run=False)

    assert result.ok is False
    assert result.kind == KIND_FRONTEND
    assert result.report.frontend_degraded is True
    assert any(
        "app-shell:template_domain_missing_in_bundle" in item
        for item in result.report.frontend_issues
    )
    assert state.frontend_pending is True


def test_pipeline_warn_policy_and_cli_override_allow_degraded_startup(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path)
    _init_git_repo(tmp_path)
    os.utime(tmp_path / "frontend/react-neko-chat/src/App.tsx", ns=(_NEW_NS, _NEW_NS))

    monkeypatch.setattr(dev_frontend, "build_frontend", lambda *a, **k: False)
    monkeypatch.setattr(
        backend_mod.Backend,
        "try_attach",
        lambda self: backend_mod.HealthSnapshot(True, "inst-warn", {"MAIN_SERVER_PORT": "main"}, ()),
    )

    base_config = _dev_launcher_config(
        tmp_path,
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )
    args = cli.build_parser().parse_args(["--allow-degraded-frontend"])
    warn_config = cli.apply_overrides(base_config, args)
    assert warn_config.frontend.on_build_failure == "warn"

    bus = LogBus()
    state = LaunchState()
    result = Pipeline(warn_config, bus, state=state).run(dry_run=False)

    assert result.ok is True
    assert result.report.attached is True
    assert result.report.frontend_degraded is True
    assert any("react-neko-chat:stale_bundle" in item for item in result.report.frontend_issues)
    assert state.frontend_pending is True
    assert "on_build_failure='warn'" in bus.text()


def test_pipeline_dev_mode_defers_vite_served_staleness_but_enforces_static_bundles(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path)
    _init_git_repo(tmp_path)

    # Stale plugin-manager (served by Vite in dev mode) must NOT force a static build.
    os.utime(tmp_path / "frontend/plugin-manager/src/App.vue", ns=(_NEW_NS, _NEW_NS))
    builds: list[bool] = []
    monkeypatch.setattr(dev_frontend, "build_frontend", lambda *a, **k: builds.append(True) or False)
    dev_cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",)),
    )

    first = Pipeline(dev_cfg, LogBus(), state=LaunchState()).run(dry_run=False)
    assert first.ok is True
    assert builds == []

    # Stale app-shell (always served statically by backend) MUST trigger build and fail fast on failure.
    os.utime(tmp_path / "frontend/app-shell/src/entries/pet-shell.ts", ns=(_NEW_NS, _NEW_NS))
    second = Pipeline(dev_cfg, LogBus(), state=LaunchState()).run(dry_run=False)
    assert second.ok is False
    assert second.kind == KIND_FRONTEND
    assert builds == [True]
    assert any("app-shell:stale_bundle" in item for item in second.report.frontend_issues)


def test_config_validates_on_build_failure_and_example_toml_round_trips(tmp_path: Path) -> None:
    cfg_path = tmp_path / "dev_launcher.toml"
    cfg_path.write_text(example_toml(), encoding="utf-8")
    loaded = load_config(cfg_path)
    assert loaded.frontend.on_build_failure == "fail"

    warn_path = tmp_path / "warn.toml"
    warn_path.write_text('[repo]\npath = "x"\n[frontend]\non_build_failure = "warn"\n', encoding="utf-8")
    assert load_config(warn_path).frontend.on_build_failure == "warn"

    bad_path = tmp_path / "bad.toml"
    bad_path.write_text('[repo]\npath = "x"\n[frontend]\non_build_failure = "ignore"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="on_build_failure"):
        load_config(bad_path)


def test_parse_dev_bundles_env_strips_deduplicates_and_handles_empty() -> None:
    assert fb.parse_dev_bundles_env(None) == ()
    assert fb.parse_dev_bundles_env("") == ()
    assert fb.parse_dev_bundles_env(" , ") == ()
    assert fb.parse_dev_bundles_env(" plugin-manager , react-neko-chat, plugin-manager ") == (
        "plugin-manager",
        "react-neko-chat",
    )


def _run_preflight_in_child_env(
    repo: Path,
    child_env: dict[str, str],
    monkeypatch,
) -> tuple[bool, list[str]]:
    """Simulate ``launcher.py`` startup: replace env with ``child_env``, run ``load_dotenv(override=False)``, then preflight."""
    failures: list[str] = []
    monkeypatch.setattr(launcher_runtime, "IS_FROZEN", False)
    monkeypatch.setattr(launcher_runtime, "report_startup_failure", lambda msg, **kw: failures.append(msg))
    # Simulate only the mapping read by dotenv and preflight. Clearing the
    # process environment loses inherited empty values on Windows (including
    # GIT_CONFIG_VALUE_*), breaking later Git subprocesses in the same worker.
    with monkeypatch.context() as child:
        child.setattr(os, "environ", child_env.copy())
        dotenv_file = repo / ".env"
        if dotenv_file.is_file():
            load_dotenv(dotenv_file, override=False)
        ok = launcher_runtime._preflight_frontend_bundles(repo)
    return ok, failures


def test_dev_mode_spawn_env_syncs_vite_bundles_with_launcher_preflight_under_strict_dotenv(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    _make_healthy_repo(tmp_path)
    _init_git_repo(tmp_path)
    (tmp_path / ".env").write_text(f"{fb.STRICT_CHECK_ENV}=1\n", encoding="utf-8")
    os.utime(tmp_path / "frontend/plugin-manager/src/App.vue", ns=(_NEW_NS, _NEW_NS))

    captured_envs: list[dict[str, str]] = []
    real_popen = subprocess.Popen

    def fake_popen(command, *args, **kwargs):
        if command != ["noop"]:
            return real_popen(command, *args, **kwargs)
        captured_envs.append(dict(kwargs["env"]))
        return SimpleNamespace(stdout=io.StringIO(), poll=lambda: None)

    monkeypatch.delenv(fb.SKIP_CHECK_ENV, raising=False)
    monkeypatch.delenv(fb.STRICT_CHECK_ENV, raising=False)
    monkeypatch.delenv(fb.DEV_BUNDLES_ENV, raising=False)
    monkeypatch.setattr(backend_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, instance_id="dev-inst"),
    )
    monkeypatch.setattr(
        dev_frontend,
        "start_dev_servers",
        lambda *a, **k: [SimpleNamespace(name="plugin-manager", port=5173)],
    )

    dev_cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",)),
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )
    pipeline = Pipeline(dev_cfg, LogBus(), state=LaunchState())
    result = pipeline.run(dry_run=False)
    if pipeline.backend is not None:
        pipeline.backend.drain_events(timeout=2)

    assert result.ok is True
    assert len(captured_envs) == 1
    child_env = captured_envs[0]
    assert child_env[fb.DEV_BUNDLES_ENV] == "plugin-manager"

    # Under the spawned child env + strict .env, Vite-served plugin-manager staleness passes silently.
    capsys.readouterr()
    ok, failures = _run_preflight_in_child_env(tmp_path, child_env, monkeypatch)
    assert ok is True
    assert failures == []
    assert capsys.readouterr().out == ""

    # Static bundles outside dev_servers (app-shell) remain strictly enforced under the same child env.
    os.utime(tmp_path / "frontend/app-shell/src/entries/pet-shell.ts", ns=(_NEW_NS, _NEW_NS))
    ok_static, failures_static = _run_preflight_in_child_env(tmp_path, child_env, monkeypatch)
    assert ok_static is False
    assert len(failures_static) == 1
    assert "app-shell:stale_bundle" in failures_static[0]


def test_allow_degraded_frontend_spawn_env_suppresses_downstream_strict_dotenv_and_duplicate_banner(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    _make_healthy_repo(tmp_path)
    _init_git_repo(tmp_path)
    (tmp_path / ".env").write_text(
        f"{fb.STRICT_CHECK_ENV}=1\n{fb.SKIP_CHECK_ENV}=0\n",
        encoding="utf-8",
    )
    os.utime(tmp_path / "frontend/react-neko-chat/src/App.tsx", ns=(_NEW_NS, _NEW_NS))

    captured_envs: list[dict[str, str]] = []
    real_popen = subprocess.Popen

    def fake_popen(command, *args, **kwargs):
        if command != ["noop"]:
            return real_popen(command, *args, **kwargs)
        captured_envs.append(dict(kwargs["env"]))
        return SimpleNamespace(stdout=io.StringIO(), poll=lambda: None)

    monkeypatch.setenv(fb.STRICT_CHECK_ENV, "1")
    monkeypatch.delenv(fb.SKIP_CHECK_ENV, raising=False)
    monkeypatch.setattr(dev_frontend, "build_frontend", lambda *a, **k: False)
    monkeypatch.setattr(backend_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, instance_id="degraded-inst"),
    )

    base_config = _dev_launcher_config(
        tmp_path,
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )
    args = cli.build_parser().parse_args(["--allow-degraded-frontend"])
    warn_config = cli.apply_overrides(base_config, args)

    pipeline = Pipeline(warn_config, LogBus(), state=LaunchState())
    result = pipeline.run(dry_run=False)
    if pipeline.backend is not None:
        pipeline.backend.drain_events(timeout=2)

    assert result.ok is True
    assert result.report.frontend_degraded is True
    assert len(captured_envs) == 1
    child_env = captured_envs[0]
    assert child_env[fb.STRICT_CHECK_ENV] == "0"
    assert child_env[fb.SKIP_CHECK_ENV] == "1"

    capsys.readouterr()
    ok, failures = _run_preflight_in_child_env(tmp_path, child_env, monkeypatch)
    assert ok is True
    assert failures == []
    assert capsys.readouterr().out == ""


def test_build_mode_spawn_env_clears_inherited_dev_bundles_override(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path)
    (tmp_path / ".env").write_text(
        f"{fb.DEV_BUNDLES_ENV}=plugin-manager\n{fb.STRICT_CHECK_ENV}=1\n",
        encoding="utf-8",
    )
    os.utime(tmp_path / "frontend/plugin-manager/src/App.vue", ns=(_NEW_NS, _NEW_NS))

    monkeypatch.setenv(fb.DEV_BUNDLES_ENV, "plugin-manager")
    monkeypatch.delenv(fb.SKIP_CHECK_ENV, raising=False)
    monkeypatch.delenv(fb.STRICT_CHECK_ENV, raising=False)

    build_cfg = _dev_launcher_config(tmp_path, frontend=FrontendConfig(mode="build"))
    child_env = backend_mod.Backend(build_cfg, LogBus())._spawn_env()
    assert child_env[fb.DEV_BUNDLES_ENV] == ""

    ok, failures = _run_preflight_in_child_env(tmp_path, child_env, monkeypatch)
    assert ok is False
    assert len(failures) == 1
    assert "plugin-manager:stale_bundle" in failures[0]


def test_manifest_init_script_path_traversal_reports_manifest_invalid(tmp_path: Path) -> None:
    _make_healthy_repo(tmp_path, with_interpage=True)
    manifest = tmp_path / "frontend/app-shell/domain-sources.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "domains": {
                    "interpage": {
                        "initScript": "../escape.js",
                        "bundle": "static/dist/app-shell/neko-pet-shell.iife.js",
                    }
                },
                "directories": {},
                "files": {},
            }
        ),
        encoding="utf-8",
    )
    os.utime(manifest, ns=(_OLD_NS, _OLD_NS))

    report = fb.validate_frontend_bundles(tmp_path)
    assert report.ok is False
    assert any(
        issue.code == "manifest_invalid" and issue.path == "../escape.js"
        for issue in report.issues
    )
    assert not any(
        issue.code == "manifest_bundle_missing" and issue.path == "../escape.js"
        for issue in report.issues
    )


def test_manifest_stat_oserror_reports_missing_without_crashing(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path, with_interpage=True)
    init_target = os.path.normcase(os.path.abspath(str((tmp_path / "static/dist/app-shell/init.js").resolve())))
    bundle_target = os.path.normcase(
        os.path.abspath(str((tmp_path / "static/dist/app-shell/neko-pet-shell.iife.js").resolve()))
    )
    real_stat = Path.stat

    def flaky_stat(self: Path, *args, **kwargs):
        candidate = os.path.normcase(os.path.abspath(os.fspath(self)))
        if candidate in {init_target, bundle_target}:
            raise PermissionError("stat denied")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", flaky_stat)
    report = fb.validate_frontend_bundles(tmp_path, check_missing=False, check_freshness=False)

    assert report.ok is False
    init_issues = [
        i for i in report.issues
        if i.code == "manifest_bundle_missing" and i.path == "static/dist/app-shell/init.js"
    ]
    bundle_issues = [
        i for i in report.issues
        if i.code == "manifest_bundle_missing" and i.path == "static/dist/app-shell/neko-pet-shell.iife.js"
    ]
    assert len(init_issues) == 1
    assert "stat denied" in init_issues[0].detail
    assert len(bundle_issues) == 1
    assert "stat denied" in bundle_issues[0].detail


def test_dev_mode_enforces_stale_bundle_when_vite_fails_to_start_or_partial(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path)
    _init_git_repo(tmp_path)
    os.utime(tmp_path / "frontend/plugin-manager/src/App.vue", ns=(_NEW_NS, _NEW_NS))

    stopped_backends: list[bool] = []
    stopped_dev_lists: list[list[str]] = []

    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "stop", lambda self, **kw: stopped_backends.append(True))
    monkeypatch.setattr(backend_mod.Backend, "exited", lambda self: False)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, instance_id="dev-unserved"),
    )
    monkeypatch.setattr(dev_frontend, "start_dev_servers", lambda *a, **k: [])
    monkeypatch.setattr(
        dev_frontend,
        "stop_dev_servers",
        lambda servers, bus: stopped_dev_lists.append([s.name for s in servers]),
    )

    fail_cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",), on_build_failure="fail"),
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )
    fail_res = Pipeline(fail_cfg, LogBus(), state=LaunchState()).run(dry_run=False)
    assert fail_res.ok is False
    assert fail_res.kind == KIND_FRONTEND
    assert fail_res.report.ready is False
    assert fail_res.report.frontend_degraded is True
    assert any("plugin-manager:stale_bundle" in item for item in fail_res.report.frontend_issues)
    assert stopped_backends == [True]

    # Warn policy degrades cleanly instead of tearing down the spawned backend.
    stopped_backends.clear()
    warn_cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",), on_build_failure="warn"),
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )
    warn_res = Pipeline(warn_cfg, LogBus(), state=LaunchState()).run(dry_run=False)
    assert warn_res.ok is True
    assert warn_res.report.frontend_degraded is True
    assert any("plugin-manager:stale_bundle" in item for item in warn_res.report.frontend_issues)
    assert stopped_backends == []

    # Partial startup: plugin-manager starts, react-neko-chat fails to start and is stale -> stop both.
    os.utime(tmp_path / "frontend/react-neko-chat/src/App.tsx", ns=(_NEW_NS, _NEW_NS))
    stopped_backends.clear()
    stopped_dev_lists.clear()
    partial_server = SimpleNamespace(name="plugin-manager", port=5173)
    monkeypatch.setattr(dev_frontend, "start_dev_servers", lambda *a, **k: [partial_server])
    partial_cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(
            mode="dev",
            dev_servers=("plugin-manager", "react-neko-chat"),
            on_build_failure="fail",
        ),
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )
    partial_res = Pipeline(partial_cfg, LogBus(), state=LaunchState()).run(dry_run=False)
    assert partial_res.ok is False
    assert partial_res.kind == KIND_FRONTEND
    assert partial_res.report.frontend_degraded is True
    assert any("react-neko-chat:stale_bundle" in item for item in partial_res.report.frontend_issues)
    assert not any("plugin-manager:stale_bundle" in item for item in partial_res.report.frontend_issues)
    assert stopped_backends == [True]
    assert stopped_dev_lists == [["plugin-manager"]]


def test_dev_mode_enforces_stale_bundle_when_attaching_existing_backend_skips_vite(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path)
    _init_git_repo(tmp_path)
    os.utime(tmp_path / "frontend/plugin-manager/src/App.vue", ns=(_NEW_NS, _NEW_NS))

    stopped_backends: list[bool] = []
    monkeypatch.setattr(backend_mod.Backend, "stop", lambda self, **kw: stopped_backends.append(True))
    monkeypatch.setattr(
        backend_mod.Backend,
        "try_attach",
        lambda self: backend_mod.HealthSnapshot(True, "existing-inst", {"MAIN_SERVER_PORT": "main"}, ()),
    )

    fail_cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",), on_build_failure="fail"),
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )
    # 1. Early attach with only stale Vite bundle warns and succeeds even under on_build_failure='fail'
    #    (plugin-manager staleness is the normal steady state in dev mode; never trap attach in exit 1).
    bus_early = LogBus()
    early_res = Pipeline(fail_cfg, bus_early, state=LaunchState()).run(dry_run=False)
    assert early_res.ok is True
    assert early_res.report.attached is True
    assert early_res.report.frontend_degraded is True
    assert any("plugin-manager:stale_bundle" in item for item in early_res.report.frontend_issues)
    assert any("复用既有后端将加载旧产物" in line for line in bus_early.tail(60))
    assert stopped_backends == []

    # 2. Late attach reported via wait_until_ready(attached=True) behaves symmetrically.
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: None)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, attached=True, instance_id="late-attach"),
    )
    bus_late = LogBus()
    late_res = Pipeline(fail_cfg, bus_late, state=LaunchState()).run(dry_run=False)
    assert late_res.ok is True
    assert late_res.report.attached is True
    assert late_res.report.frontend_degraded is True
    assert any("plugin-manager:stale_bundle" in item for item in late_res.report.frontend_issues)
    assert stopped_backends == []

    # 3. Hard issue on attach (e.g. plugin-manager dist deleted between pre-check and attach)
    #    must still abort under on_build_failure='fail' without killing the attached backend.
    def _attach_after_deleting_dist(self):
        (tmp_path / "frontend/plugin-manager/dist/index.html").unlink()
        return backend_mod.HealthSnapshot(True, "existing-missing", {"MAIN_SERVER_PORT": "main"}, ())

    monkeypatch.setattr(backend_mod.Backend, "try_attach", _attach_after_deleting_dist)
    hard_fail_res = Pipeline(fail_cfg, LogBus(), state=LaunchState()).run(dry_run=False)
    assert hard_fail_res.ok is False
    assert hard_fail_res.kind == KIND_FRONTEND
    assert hard_fail_res.report.attached is True
    assert hard_fail_res.report.frontend_degraded is True
    assert any("plugin-manager:missing_output" in item for item in hard_fail_res.report.frontend_issues)
    assert stopped_backends == []


def test_dev_mode_unserved_warn_preserves_and_scopes_frontend_issues(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path)
    _init_git_repo(tmp_path)
    # Only app-shell is stale; plugin-manager dist is fresh.
    os.utime(tmp_path / "frontend/app-shell/src/entries/pet-shell.ts", ns=(_NEW_NS, _NEW_NS))

    monkeypatch.setattr(dev_frontend, "build_frontend", lambda *a, **k: False)
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: None)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, instance_id="inst-warn"),
    )
    monkeypatch.setattr(dev_frontend, "start_dev_servers", lambda *a, **k: [])

    warn_cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",), on_build_failure="warn"),
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )
    bus_fresh = LogBus()
    fresh_res = Pipeline(warn_cfg, bus_fresh, state=LaunchState()).run(dry_run=False)
    assert fresh_res.ok is True
    assert fresh_res.report.frontend_degraded is True
    assert any("app-shell:stale_bundle" in item for item in fresh_res.report.frontend_issues)
    assert not any("plugin-manager" in item for item in fresh_res.report.frontend_issues)
    assert not any("未由 Vite 热服" in line for line in bus_fresh.tail(60))

    # Now make plugin-manager stale too; both issues must be retained without overwriting app-shell.
    os.utime(tmp_path / "frontend/plugin-manager/src/App.vue", ns=(_NEW_NS, _NEW_NS))
    bus_both = LogBus()
    both_res = Pipeline(warn_cfg, bus_both, state=LaunchState()).run(dry_run=False)
    assert both_res.ok is True
    assert both_res.report.frontend_degraded is True
    assert any("app-shell:stale_bundle" in item for item in both_res.report.frontend_issues)
    assert any("plugin-manager:stale_bundle" in item for item in both_res.report.frontend_issues)
    assert any("未由 Vite 热服" in line for line in bus_both.tail(60))


def test_dev_mode_unready_attach_fallthrough_stops_newly_spawned_backend(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path)
    _init_git_repo(tmp_path)
    os.utime(tmp_path / "frontend/plugin-manager/src/App.vue", ns=(_NEW_NS, _NEW_NS))

    stopped_backends: list[bool] = []
    monkeypatch.setattr(backend_mod.Backend, "stop", lambda self, **kw: stopped_backends.append(True))
    monkeypatch.setattr(
        backend_mod.Backend,
        "try_attach",
        lambda self: backend_mod.HealthSnapshot(False, "vanished", {}, ("MAIN_SERVER_PORT",)),
    )
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: None)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, attached=False, instance_id="spawned-new"),
    )
    monkeypatch.setattr(dev_frontend, "start_dev_servers", lambda *a, **k: [])

    fail_cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",), on_build_failure="fail"),
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )
    res = Pipeline(fail_cfg, LogBus(), state=LaunchState()).run(dry_run=False)
    assert res.ok is False
    assert res.kind == KIND_FRONTEND
    assert res.report.attached is False
    assert stopped_backends == [True]


def test_unreadable_required_dist_and_template_asset_are_reported(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path)
    css_path = tmp_path / "static/react/neko-chat/neko-chat-window.css"
    css_norm = os.path.normcase(os.path.abspath(str(css_path.resolve())))
    real_open = Path.open

    def deny_css_open(self: Path, *args, **kwargs):
        if os.path.normcase(os.path.abspath(os.fspath(self))) == css_norm:
            raise PermissionError("read denied (mode 000)")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny_css_open)
    report = fb.validate_frontend_bundles(tmp_path)

    assert report.ok is False
    assert any(
        issue.bundle == "react-neko-chat"
        and issue.code == "missing_output"
        and "unreadable" in issue.summary
        and "read denied" in issue.detail
        for issue in report.issues
    )
    assert any(
        issue.bundle == "react-neko-chat"
        and issue.code == "template_asset_missing"
        and "unreadable" in issue.summary
        and "read denied" in issue.detail
        for issue in report.issues
    )


def test_manifest_nul_path_and_resolve_runtime_error_return_validation_issue(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    _make_healthy_repo(tmp_path, with_interpage=True)
    # 1. NUL byte inside JSON-escaped manifest bundle path must become manifest_invalid, not ValueError.
    _write_timed(
        tmp_path / "frontend/app-shell/domain-sources.json",
        json.dumps(
            {
                "version": 1,
                "domains": {"interpage": {"bundle": "static/dist/app-shell/bad\x00.js"}},
                "directories": {},
                "files": {},
            }
        ),
        _OLD_NS,
    )
    monkeypatch.setattr(launcher_runtime, "IS_FROZEN", False)
    monkeypatch.delenv(fb.STRICT_CHECK_ENV, raising=False)
    monkeypatch.delenv(fb.SKIP_CHECK_ENV, raising=False)
    monkeypatch.delenv(fb.DEV_BUNDLES_ENV, raising=False)

    nul_report = fb.validate_frontend_bundles(tmp_path)
    assert nul_report.ok is False
    assert any(issue.code == "manifest_invalid" for issue in nul_report.issues)
    # Non-strict runtime preflight must warn and continue rather than crashing.
    assert launcher_runtime._preflight_frontend_bundles(tmp_path) is True
    assert "manifest_invalid" in capsys.readouterr().out

    # 2. Symlink-loop RuntimeError from Path.resolve() must be converted cleanly as well.
    _make_healthy_repo(tmp_path, with_interpage=True)
    bundle_norm = os.path.normcase(
        os.path.abspath(str(tmp_path / "static/dist/app-shell/neko-pet-shell.iife.js"))
    )
    real_resolve = Path.resolve

    def loop_resolve(self: Path, *args, **kwargs):
        if os.path.normcase(os.path.abspath(os.fspath(self))) == bundle_norm:
            raise RuntimeError("Symlink loop from test")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", loop_resolve)
    loop_report = fb.validate_frontend_bundles(tmp_path)
    assert loop_report.ok is False
    assert any(issue.code == "manifest_invalid" for issue in loop_report.issues)


def test_manifest_schema_matches_js_reader_contract(tmp_path: Path) -> None:
    _make_healthy_repo(tmp_path)
    manifest_path = tmp_path / "frontend/app-shell/domain-sources.json"

    # Unsupported version (2, 1.5, and bool True) must fail.
    for bad_payload in (
        {"version": 2, "domains": {}, "directories": {}, "files": {}},
        {"version": 1.5, "domains": {}, "directories": {}, "files": {}},
        {"version": True, "domains": {}, "directories": {}, "files": {}},
        {"version": 1, "domains": {}, "files": {}},
        {"version": 1, "domains": {}, "directories": {}},
        {"version": 1, "domains": None, "directories": {}, "files": {}},
        {"version": 1, "domains": [], "directories": {}, "files": {}},
    ):
        _write_timed(manifest_path, json.dumps(bad_payload), _OLD_NS)
        rep = fb.validate_frontend_bundles(tmp_path)
        assert rep.ok is False, f"expected failure for {bad_payload}"
        assert any(issue.code == "manifest_invalid" for issue in rep.issues)

    # JSON numeric 1.0 parses as JS number 1 (1.0 === 1 in app-part-test-utils.cjs)
    # and must be accepted identically by Python validation.
    _write_timed(
        manifest_path,
        json.dumps({"version": 1.0, "domains": {}, "directories": {}, "files": {}}),
        _OLD_NS,
    )
    float_one_rep = fb.validate_frontend_bundles(tmp_path)
    assert float_one_rep.ok is True
    assert float_one_rep.issues == ()

    # Omitting 'domains' while keeping version=1, directories={}, files={} is valid
    # (matches static/app-part-test-utils.cjs loadDomainSourcesManifest).
    _write_timed(
        manifest_path,
        json.dumps({"version": 1, "directories": {}, "files": {}}),
        _OLD_NS,
    )
    omitted_domains_rep = fb.validate_frontend_bundles(tmp_path)
    assert omitted_domains_rep.ok is True
    assert omitted_domains_rep.issues == ()


def test_runtime_main_merged_mode_exits_nonzero_on_strict_preflight_failure(
    monkeypatch,
) -> None:
    monkeypatch.setenv("NEKO_LAUNCH_MODE", "merged")
    monkeypatch.setattr(launcher_runtime, "freeze_support", lambda: None)
    monkeypatch.setattr(launcher_runtime, "emit_frontend_event", lambda *a, **k: None)
    monkeypatch.setattr(launcher_runtime, "install_parent_death_guard", lambda: None)
    monkeypatch.setattr(launcher_runtime, "_acquire_single_instance_ownership", lambda: True)
    monkeypatch.setattr(launcher_runtime, "_preflight_frontend_bundles", lambda: False)
    monkeypatch.setattr(launcher_runtime, "release_single_instance_ownership", lambda: None)
    monkeypatch.setattr(launcher_runtime, "SERVERS", [])
    monkeypatch.setattr(launcher_runtime, "_owner_death_finisher", None)

    exited: list[int] = []

    class _FakeOsExit(BaseException):
        pass

    def fake_os_exit(code: int) -> None:
        exited.append(code)
        raise _FakeOsExit()

    monkeypatch.setattr(os, "_exit", fake_os_exit)
    with pytest.raises(_FakeOsExit):
        launcher_runtime.main()
    assert exited == [1]


def test_config_rejects_non_string_frontend_mode_and_on_build_failure(tmp_path: Path) -> None:
    for body, match in (
        ('[repo]\npath = "x"\n[frontend]\non_build_failure = []\n', "on_build_failure"),
        ('[repo]\npath = "x"\n[frontend]\non_build_failure = 123\n', "on_build_failure"),
        ('[repo]\npath = "x"\n[frontend]\nmode = []\n', "frontend.mode"),
        ('[repo]\npath = "x"\n[frontend]\nmode = 42\n', "frontend.mode"),
    ):
        cfg_path = tmp_path / "bad_type.toml"
        cfg_path.write_text(body, encoding="utf-8")
        with pytest.raises(ConfigError, match=match):
            load_config(cfg_path)


def test_build_frontend_accepts_future_source_mtime_on_exit_zero(tmp_path: Path) -> None:
    _make_healthy_repo(tmp_path)
    future_ns = time.time_ns() + 3600 * 1_000_000_000
    os.utime(tmp_path / "frontend/app-shell/src/entries/pet-shell.ts", ns=(future_ns, future_ns))

    script = tmp_path / ("build_frontend.bat" if sys.platform == "win32" else "build_frontend.sh")
    script.write_text("@echo off\nexit /b 0\n" if sys.platform == "win32" else "#!/bin/sh\nexit 0\n", encoding="utf-8")
    if sys.platform != "win32":
        script.chmod(0o755)

    cfg = _dev_launcher_config(tmp_path, frontend=FrontendConfig(mode="build", on_build_failure="fail"))
    bus = LogBus()
    assert dev_frontend.build_frontend(cfg, bus, dry_run=False) is True
    assert any("future mtime" in line for line in bus.tail(40))


def test_dev_no_launch_build_frontend_rejects_unrefreshed_stale_vite_bundle_and_keeps_pending(
    tmp_path: Path,
) -> None:
    _make_healthy_repo(tmp_path)
    _init_git_repo(tmp_path)
    os.utime(tmp_path / "frontend/plugin-manager/src/App.vue", ns=(_NEW_NS, _NEW_NS))

    script = tmp_path / ("build_frontend.bat" if sys.platform == "win32" else "build_frontend.sh")
    script.write_text("@echo off\nexit /b 0\n" if sys.platform == "win32" else "#!/bin/sh\nexit 0\n", encoding="utf-8")
    if sys.platform != "win32":
        script.chmod(0o755)

    state_file = tmp_path / "launch-state.json"
    initial = LaunchState(
        frontend_pending=True,
        deferred_build_projects=("frontend/plugin-manager",),
    )
    initial.save(state_file)
    cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",), on_build_failure="fail"),
        launch=LaunchConfig(enabled=False),
        state_path=state_file,
    )

    bus = LogBus()
    res = Pipeline(cfg, bus).run(dry_run=False)
    assert res.ok is False
    assert res.kind == KIND_FRONTEND
    assert any("plugin-manager:stale_bundle" in item for item in res.report.frontend_issues)
    saved = LaunchState.load(state_file)
    assert saved.frontend_pending is True
    assert saved.deferred_build_projects == ("frontend/plugin-manager",)


def test_relaunch_backend_enforces_bundle_admission_policy(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path)
    # 1. Complete dist that is merely stale (in-progress source edit during runtime)
    #    must degrade to a warning and still relaunch even under on_build_failure='fail'.
    os.utime(tmp_path / "frontend/app-shell/src/entries/pet-shell.ts", ns=(_NEW_NS, _NEW_NS))

    spawned: list[bool] = []
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: spawned.append(True))
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, instance_id="relaunch-ok"),
    )

    fail_cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(mode="build", on_build_failure="fail"),
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )
    stale_bus = LogBus()
    stale_res = Pipeline(fail_cfg, stale_bus, state=LaunchState()).relaunch_backend()
    assert stale_res.ok is True
    assert stale_res.report.frontend_degraded is True
    assert any("app-shell:stale_bundle" in item for item in stale_res.report.frontend_issues)
    assert any("将继续重启后端" in line for line in stale_bus.tail(40))
    assert spawned == [True]

    # 2. Missing dist output (hard failure) must still abort under on_build_failure='fail'
    #    and only proceed under on_build_failure='warn'.
    (tmp_path / "static/dist/app-shell/init.js").unlink()
    spawned.clear()
    missing_fail_res = Pipeline(fail_cfg, LogBus(), state=LaunchState()).relaunch_backend()
    assert missing_fail_res.ok is False
    assert missing_fail_res.kind == KIND_FRONTEND
    assert missing_fail_res.report.frontend_degraded is True
    assert any("app-shell:missing_output" in item for item in missing_fail_res.report.frontend_issues)
    assert spawned == []

    warn_cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(mode="build", on_build_failure="warn"),
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )
    missing_warn_res = Pipeline(warn_cfg, LogBus(), state=LaunchState()).relaunch_backend()
    assert missing_warn_res.ok is True
    assert missing_warn_res.report.frontend_degraded is True
    assert any("app-shell:missing_output" in item for item in missing_warn_res.report.frontend_issues)
    assert spawned == [True]

    # 3. Template/manifest contract mismatch (hard failure) must also abort under 'fail'.
    _make_healthy_repo(tmp_path)
    _write_timed(tmp_path / "frontend/app-shell/domain-sources.json", "{broken json", _OLD_NS)
    spawned.clear()
    contract_fail_res = Pipeline(fail_cfg, LogBus(), state=LaunchState()).relaunch_backend()
    assert contract_fail_res.ok is False
    assert contract_fail_res.kind == KIND_FRONTEND
    assert any("manifest_invalid" in item for item in contract_fail_res.report.frontend_issues)
    assert "domain-sources.json" in (contract_fail_res.failure.detail if contract_fail_res.failure else "")
    assert spawned == []


def test_partial_build_staggered_mtime_blocks_unrefreshed_sibling_outputs(
    tmp_path: Path,
) -> None:
    _make_healthy_repo(tmp_path)
    # Give sibling required outputs realistic staggered build timestamps:
    # file_0 = _DIST_NS, sibling = _DIST_NS + 10ms, source edit = _NEW_NS <= now.
    stagger_ns = _DIST_NS + 10_000_000
    app_sibling = tmp_path / "static/dist/app-shell/neko-chat-shell.iife.js"
    chat_sibling = tmp_path / "static/react/neko-chat/neko-chat-window.css"
    os.utime(app_sibling, ns=(stagger_ns, stagger_ns))
    os.utime(chat_sibling, ns=(stagger_ns, stagger_ns))

    os.utime(tmp_path / "frontend/app-shell/src/entries/pet-shell.ts", ns=(_NEW_NS, _NEW_NS))
    os.utime(tmp_path / "frontend/react-neko-chat/src/App.tsx", ns=(_NEW_NS, _NEW_NS))

    before = fb.bundle_output_mtimes(tmp_path)
    assert before["app-shell"]["static/dist/app-shell/neko-pet-shell.iife.js"] == _DIST_NS
    assert before["app-shell"]["static/dist/app-shell/neko-chat-shell.iife.js"] == stagger_ns
    assert before["react-neko-chat"]["static/react/neko-chat/neko-chat-window.iife.js"] == _DIST_NS
    assert before["react-neko-chat"]["static/react/neko-chat/neko-chat-window.css"] == stagger_ns

    # Simulate a broken partial build exiting 0 after refreshing ONLY the earliest
    # output file in each bundle while leaving staggered sibling outputs untouched.
    rebuilt_ns = _NEW_NS + 5_000_000_000
    os.utime(tmp_path / "static/dist/app-shell/neko-pet-shell.iife.js", ns=(rebuilt_ns, rebuilt_ns))
    os.utime(tmp_path / "static/react/neko-chat/neko-chat-window.iife.js", ns=(rebuilt_ns, rebuilt_ns))

    issues, warnings = fb.find_unrefreshed_stale_bundles(
        tmp_path,
        before_output_mtimes=before,
        now_ns=rebuilt_ns + 5_000_000_000,
    )
    issue_paths = {(issue.bundle, issue.code, issue.path) for issue in issues}
    assert ("app-shell", "stale_bundle", "static/dist/app-shell/neko-chat-shell.iife.js") in issue_paths
    assert ("react-neko-chat", "stale_bundle", "static/react/neko-chat/neko-chat-window.css") in issue_paths
    assert ("app-shell", "stale_bundle", "static/dist/app-shell/neko-pet-shell.iife.js") not in issue_paths
    assert ("react-neko-chat", "stale_bundle", "static/react/neko-chat/neko-chat-window.iife.js") not in issue_paths
    assert warnings == []

    # End-to-end build_frontend: a partial script touching only one output must fail.
    app_pet_path = tmp_path / "static/dist/app-shell/neko-pet-shell.iife.js"
    chat_js_path = tmp_path / "static/react/neko-chat/neko-chat-window.iife.js"
    os.utime(app_pet_path, ns=(_DIST_NS, _DIST_NS))
    os.utime(chat_js_path, ns=(_DIST_NS, _DIST_NS))
    script = tmp_path / ("build_frontend.bat" if sys.platform == "win32" else "build_frontend.sh")
    if sys.platform == "win32":
        script.write_text(
            "@echo off\n"
            f'"{sys.executable}" -c "import os; os.utime(r\'{app_pet_path}\'); os.utime(r\'{chat_js_path}\')"\n'
            "exit /b 0\n",
            encoding="utf-8",
        )
    else:
        script.write_text(
            "#!/bin/sh\n"
            f'"{sys.executable}" -c "import os; os.utime({str(app_pet_path)!r}); os.utime({str(chat_js_path)!r})"\n'
            "exit 0\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
    cfg = _dev_launcher_config(tmp_path, frontend=FrontendConfig(mode="build", on_build_failure="fail"))
    bus = LogBus()
    assert dev_frontend.build_frontend(cfg, bus, dry_run=False) is False
    tail = "\n".join(bus.tail(60))
    assert "neko-chat-shell.iife.js" in tail
    assert "neko-chat-window.css" in tail

    # Positive control: when EVERY lagging required output genuinely advanced during the
    # build (mid-build source edit), accept exit-0 with a warning instead of blocking.
    mid_build_output_ns = _DIST_NS + 50_000_000
    for filename in fb.APP_SHELL_REQUIRED_FILES:
        os.utime(tmp_path / "static/dist/app-shell" / filename, ns=(mid_build_output_ns, mid_build_output_ns))
    for filename in fb.REACT_CHAT_REQUIRED_FILES:
        os.utime(tmp_path / "static/react/neko-chat" / filename, ns=(mid_build_output_ns, mid_build_output_ns))
    mid_issues, mid_warnings = fb.find_unrefreshed_stale_bundles(
        tmp_path,
        before_output_mtimes=before,
        now_ns=_NEW_NS + 5_000_000_000,
    )
    assert mid_issues == []
    assert any("app-shell dist" in w and "updated during build" in w for w in mid_warnings)
    assert any("react-neko-chat dist" in w and "updated during build" in w for w in mid_warnings)


def test_future_source_mtime_does_not_mask_normal_unrefreshed_source_edit(
    tmp_path: Path,
) -> None:
    _make_healthy_repo(tmp_path)
    now_ns = time.time_ns()
    normal_src_ns = now_ns - 5_000_000_000
    future_src_ns = now_ns + 3600 * 1_000_000_000

    # Put BOTH a normal non-future source edit and a future-mtime source file in app-shell.
    normal_src = tmp_path / "frontend/app-shell/src/entries/pet-shell.ts"
    future_src = tmp_path / "frontend/app-shell/src/future-clock.ts"
    os.utime(normal_src, ns=(normal_src_ns, normal_src_ns))
    _write_timed(future_src, "export const skew = true;\n", future_src_ns)

    before = fb.bundle_output_mtimes(tmp_path)

    # 1. Build exits 0 without refreshing dist -> MUST block on normal_src, not bypass via future_src.
    issues, warnings = fb.find_unrefreshed_stale_bundles(
        tmp_path,
        before_output_mtimes=before,
        now_ns=now_ns,
    )
    assert any(
        issue.bundle == "app-shell"
        and issue.code == "stale_bundle"
        and "pet-shell.ts" in issue.summary
        for issue in issues
    )
    assert not any("future mtime" in w for w in warnings)

    # 2. Once all required app-shell outputs are rebuilt past normal_src (still behind future_src),
    #    must accept exit-0 with only a future-mtime warning.
    rebuilt_ns = now_ns - 1_000_000_000
    for filename in fb.APP_SHELL_REQUIRED_FILES:
        os.utime(tmp_path / "static/dist/app-shell" / filename, ns=(rebuilt_ns, rebuilt_ns))
    ok_issues, ok_warnings = fb.find_unrefreshed_stale_bundles(
        tmp_path,
        before_output_mtimes=before,
        now_ns=now_ns,
    )
    assert ok_issues == []
    assert any("future-clock.ts" in w and "future mtime" in w for w in ok_warnings)


def test_preflight_honors_future_clock_tolerance_while_blocking_ordinary_stale(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    _make_healthy_repo(tmp_path)
    _init_git_repo(tmp_path)
    now_ns = time.time_ns()
    future_ns = now_ns + 3600 * 1_000_000_000
    future_src = tmp_path / "frontend/app-shell/src/future-clock.ts"
    _write_timed(future_src, "export const skew = 1;\n", future_ns)

    # 1. With only a future-clock source ahead of dist, validate_frontend_bundles
    #    and strict runtime preflight must warn and allow startup rather than deadlocking.
    report = fb.validate_frontend_bundles(tmp_path, now_ns=now_ns)
    assert report.ok is True
    assert report.issues == ()
    assert any("future-clock.ts" in w and "future mtime" in w for w in report.warnings)

    monkeypatch.setattr(launcher_runtime, "IS_FROZEN", False)
    monkeypatch.setenv(fb.STRICT_CHECK_ENV, "1")
    monkeypatch.delenv(fb.SKIP_CHECK_ENV, raising=False)
    monkeypatch.delenv(fb.DEV_BUNDLES_ENV, raising=False)
    failures: list[str] = []
    monkeypatch.setattr(
        launcher_runtime,
        "report_startup_failure",
        lambda msg, **kw: failures.append(msg),
    )
    assert launcher_runtime._preflight_frontend_bundles(tmp_path) is True
    assert failures == []
    assert "future mtime" in capsys.readouterr().out

    # Subsequent build-mode launch without git changes must not loop on rebuilding.
    build_calls: list[bool] = []
    monkeypatch.setattr(dev_frontend, "build_frontend", lambda *a, **k: build_calls.append(True) or True)
    cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(mode="build", on_build_failure="fail"),
        launch=LaunchConfig(enabled=False),
    )
    bus = LogBus()
    res = Pipeline(cfg, bus, state=LaunchState()).run(dry_run=False)
    assert res.ok is True
    assert res.report.frontend_action == "skipped"
    assert build_calls == []
    assert any("future mtime" in line for line in bus.tail(40))

    # 2. Adding a normal non-future stale edit in the SAME bundle must still fail strict preflight.
    normal_ns = now_ns - 5_000_000_000
    os.utime(tmp_path / "frontend/app-shell/src/entries/pet-shell.ts", ns=(normal_ns, normal_ns))
    stale_report = fb.validate_frontend_bundles(tmp_path, now_ns=now_ns)
    assert stale_report.ok is False
    assert any(
        issue.bundle == "app-shell"
        and issue.code == "stale_bundle"
        and "pet-shell.ts" in issue.summary
        for issue in stale_report.issues
    )
    assert launcher_runtime._preflight_frontend_bundles(tmp_path) is False
    assert len(failures) == 1
    assert "stale_bundle" in failures[0]


def test_relaunch_backend_succeeds_after_future_mtime_build_and_still_blocks_later_edit(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path)
    now_ns = time.time_ns()
    future_ns = now_ns + 3600 * 1_000_000_000
    future_src = tmp_path / "frontend/app-shell/src/future-clock.ts"
    _write_timed(future_src, "export const skew = 1;\n", future_ns)

    spawned: list[bool] = []
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: spawned.append(True))
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, instance_id="relaunch-future-ok"),
    )

    fail_cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(mode="build", on_build_failure="fail"),
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )
    # 1. Storage-migration restart with only a future-clock source must succeed cleanly with warning.
    bus_ok = LogBus()
    ok_res = Pipeline(fail_cfg, bus_ok, state=LaunchState()).relaunch_backend()
    assert ok_res.ok is True
    assert ok_res.report.frontend_degraded is False
    assert spawned == [True]
    assert any("future mtime" in line for line in bus_ok.tail(40))

    # 2. A subsequent normal non-future source edit before another migration restart warns and still
    #    relaunches (complete dist is never left offline on stale_bundle), while deleting a required
    #    dist file still blocks restart under on_build_failure='fail'.
    normal_ns = now_ns - 2_000_000_000
    os.utime(tmp_path / "frontend/app-shell/src/entries/pet-shell.ts", ns=(normal_ns, normal_ns))
    stale_res = Pipeline(fail_cfg, LogBus(), state=LaunchState()).relaunch_backend()
    assert stale_res.ok is True
    assert stale_res.report.frontend_degraded is True
    assert any("app-shell:stale_bundle" in item for item in stale_res.report.frontend_issues)
    assert spawned == [True, True]

    (tmp_path / "static/dist/app-shell/neko-pet-shell.iife.js").unlink()
    blocked_res = Pipeline(fail_cfg, LogBus(), state=LaunchState()).relaunch_backend()
    assert blocked_res.ok is False
    assert blocked_res.kind == KIND_FRONTEND
    assert blocked_res.report.frontend_degraded is True
    assert any("app-shell:missing_output" in item for item in blocked_res.report.frontend_issues)
    assert spawned == [True, True]


def test_source_contract_errors_skip_futile_build_and_show_template_fix_hint(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _make_healthy_repo(tmp_path)
    _init_git_repo(tmp_path)
    # Introduce a pure source-authored contract error (undeclared data-init-domain in template).
    _write_timed(
        tmp_path / "templates/index.html",
        (
            '<script src="/static/dist/app-shell/neko-pet-shell.iife.js"></script>\n'
            '<script src="/static/dist/app-shell/init.js" data-init-domain="undeclared_xyz"></script>\n'
            '<script src="/static/react/neko-chat/neko-chat-window.iife.js"></script>\n'
            '<link rel="stylesheet" href="/static/react/neko-chat/neko-chat-window.css">\n'
        ),
        _OLD_NS,
    )

    build_calls: list[bool] = []
    monkeypatch.setattr(dev_frontend, "build_frontend", lambda *a, **k: build_calls.append(True) or True)

    fail_cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(mode="build", on_build_failure="fail"),
        launch=LaunchConfig(enabled=False),
    )
    bus = LogBus()
    res = Pipeline(fail_cfg, bus, state=LaunchState()).run(dry_run=False)
    assert res.ok is False
    assert res.kind == KIND_FRONTEND
    assert build_calls == []
    assert any("template_domain_undeclared" in item for item in res.report.frontend_issues)
    assert not any("template_domain_missing_in_bundle" in item for item in res.report.frontend_issues)
    detail = res.failure.detail if res.failure else ""
    assert "domain-sources.json" in detail
    assert fb.rebuild_command_hint() not in detail

    # Launcher banner also directs the user to fix templates / domain-sources.json.
    report = fb.validate_frontend_bundles(tmp_path)
    banner = fb.format_launcher_warning_banner(report, strict=True)
    assert "domain-sources.json" in banner
    assert fb.rebuild_command_hint() not in banner

    # Dist-fixable contract error (domain declared in manifest but missing from compiled bundle)
    # must STILL trigger build_frontend.
    _make_healthy_repo(tmp_path, with_interpage=True, pet_bundle_js="// missing registerDomain\n")
    res_buildable = Pipeline(fail_cfg, LogBus(), state=LaunchState()).run(dry_run=False)
    assert res_buildable.ok is True
    assert build_calls == [True]


def test_relaunch_backend_stale_suppresses_child_strict_preflight_only_when_degraded(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    """Degraded stale relaunch must suppress child strict preflight (including .env); healthy relaunch must not."""
    _make_healthy_repo(tmp_path)
    (tmp_path / ".env").write_text(f"{fb.STRICT_CHECK_ENV}=1\n", encoding="utf-8")
    monkeypatch.delenv(fb.STRICT_CHECK_ENV, raising=False)
    monkeypatch.delenv(fb.SKIP_CHECK_ENV, raising=False)
    monkeypatch.delenv(fb.DEV_BUNDLES_ENV, raising=False)

    captured_envs: list[dict[str, str]] = []
    ready_responses: list[backend_mod.ReadyResult] = []

    def fake_spawn(self: backend_mod.Backend) -> None:
        captured_envs.append(self._spawn_env())

    monkeypatch.setattr(backend_mod.Backend, "spawn", fake_spawn)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *_a, **_kw: ready_responses.pop(0),
    )

    cfg = _dev_launcher_config(
        tmp_path,
        frontend=FrontendConfig(mode="build", on_build_failure="fail"),
    )

    # 1. Healthy dist: relaunch must NOT suppress child preflight.
    ready_responses.append(backend_mod.ReadyResult(ready=True, instance_id="relaunch-healthy"))
    healthy_res = Pipeline(cfg, LogBus(), state=LaunchState()).relaunch_backend()
    assert healthy_res.ok is True
    assert len(captured_envs) == 1
    assert fb.STRICT_CHECK_ENV not in captured_envs[0]
    assert fb.SKIP_CHECK_ENV not in captured_envs[0]
    ok, failures = _run_preflight_in_child_env(tmp_path, captured_envs[0], monkeypatch)
    assert ok is True
    assert failures == []

    # 2. In-run source edit (pure stale_bundle) + chained startup relaunch under .env STRICT=1:
    #    both generations must suppress child strict preflight so the migrating backend stays online.
    _write_timed(tmp_path / "frontend/app-shell/src/entries/pet-shell.ts", "export const edited = 1;\n", _NEW_NS)
    captured_envs.clear()
    ready_responses.extend(
        [
            backend_mod.ReadyResult(ready=False, relaunch=True),
            backend_mod.ReadyResult(ready=True, instance_id="relaunch-stale-2"),
        ]
    )
    stale_res = Pipeline(cfg, LogBus(), state=LaunchState()).relaunch_backend()
    assert stale_res.ok is True
    assert stale_res.report.frontend_degraded is True
    assert len(captured_envs) == 2
    for env in captured_envs:
        assert env[fb.STRICT_CHECK_ENV] == "0"
        assert env[fb.SKIP_CHECK_ENV] == "1"
        capsys.readouterr()
        child_ok, child_failures = _run_preflight_in_child_env(tmp_path, env, monkeypatch)
        assert child_ok is True
        assert child_failures == []
        assert capsys.readouterr().out == ""

    # 3. Freshly corrupted domain-sources.json (both manifest_invalid and stale_bundle):
    #    relaunch must abort under fail and guide fixing domain-sources.json, not rebuilding dist.
    _write_timed(tmp_path / "frontend/app-shell/domain-sources.json", "{broken", _NEW_NS)
    captured_envs.clear()
    bad_res = Pipeline(cfg, LogBus(), state=LaunchState()).relaunch_backend()
    assert bad_res.ok is False
    assert bad_res.kind == KIND_FRONTEND
    assert captured_envs == []
    detail = bad_res.failure.detail if bad_res.failure else ""
    assert "domain-sources.json" in detail
    assert fb.rebuild_command_hint() not in detail


def test_truncated_bundle_issues_show_other_affected_packages(tmp_path: Path) -> None:
    report = fb.BundleValidationReport(tmp_path, issues=(
        fb.BundleIssue("app-shell", "stale_bundle", "pet"),
        fb.BundleIssue("app-shell", "stale_bundle", "chat"),
        fb.BundleIssue("app-shell", "stale_bundle", "avatar"),
        fb.BundleIssue("react-neko-chat", "stale_bundle", "style"),
    ))
    full = fb.format_bundle_issues(report)
    assert full == (
        "[app-shell:stale_bundle] pet",
        "[app-shell:stale_bundle] chat",
        "[app-shell:stale_bundle] avatar",
        "[react-neko-chat:stale_bundle] style",
    )
    assert fb.format_bundle_issues(report, max_issues=3) == (
        full[0], full[3], full[1], "... and 1 more frontend bundle issue(s)",
    )
    assert fb.format_bundle_issues(report, max_issues=0) == ("... and 4 more frontend bundle issue(s)",)


def _make_host_plan_repo(root: Path) -> Path:
    """The boot IIFE precedes init.js, while the host IIFE loads later."""
    _make_healthy_repo(root, with_interpage=True)
    manifest_path = root / "frontend/app-shell/domain-sources.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    boot = "static/dist/app-shell/neko-terminal-boot.iife.js"
    _write_timed(root / boot, 'shell.registerDomain("boot", {});', _DIST_NS)
    manifest["domains"]["boot"] = {"bundle": boot}
    manifest["hostPlans"] = {}
    for page, host in (("index", "pet"), ("chat", "chat")):
        bundle = f"static/dist/app-shell/neko-{host}-shell.iife.js"
        _write_timed(root / bundle, f'shell.registerDomain("interpage", {{}});shell.registerDomain("{host}", {{}});', _DIST_NS)
        manifest["domains"][host] = {"bundle": bundle}
        manifest["hostPlans"][f"{host}-all"] = [
            {"after": None, "domains": ["boot"]},
            {"after": "/static/first.js", "domains": ["interpage"]},
            {"after": "/static/second.js", "domains": [host]},
        ]
        _write_timed(
            root / f"templates/{page}.html",
            (
                f'<!doctype html><html><head><script src="/{boot}"></script>'
                f'<script data-init-domain="{host}-all" src="/static/dist/app-shell/init.js?v=1"></script>'
                f'<script src="/{bundle}"></script></head><body>'
                '<script data-shell-dependency src="/static/first.js?v={{ build }}"></script>'
                '<script src="/static/second.js#hash" data-shell-dependency></script>'
                '</body></html>'
            ),
            _OLD_NS,
        )
    return _write_timed(manifest_path, json.dumps(manifest), _OLD_NS)


def test_host_plans_validate_each_host_at_its_declared_script_boundaries(tmp_path: Path) -> None:
    _make_host_plan_repo(tmp_path)
    assert fb.validate_frontend_bundles(tmp_path).issues == ()
    template = tmp_path / "templates/index.html"
    # Commented tags are not part of the document. A module with an unrelated
    # path cannot advance the cursor either.
    html = template.read_text(encoding="utf-8")
    prefix = (
        '<head>{# <script data-shell-dependency src="/static/first.js"></script> #}'
        '<!-- <script src="/static/second.js"></script> -->'
        '<script type="module" src="/static/other.js"></script>'
    )
    _write_timed(template, html.replace("<head>", prefix), _OLD_NS)
    assert fb.validate_frontend_bundles(tmp_path).issues == ()


@pytest.mark.parametrize(
    ("original", "replacement", "hint"),
    [
        ("pet-all", "chat-all", "pet-all"),
        ("pet-all", " pet-all ", "pet-all"),
        ("pet-all", "", "pet-all"),
        ("<script data-init-domain=", "</head><body><script data-init-domain=", "init.js"),
        ("<script data-init-domain=", "<script data-shell-dependency data-init-domain=", "init.js"),
        ("<head>", '<head><script data-init-domain=""></script>', "init.js"),
        ("</body>", '<script src="/static/first.js?v=other"></script></body>', "/static/first.js"),
        ("</body>", '<script data-shell-dependency src="/static/other.js"></script></body>', "/static/other.js"),
        ("data-shell-dependency src=", "data-shell-dependency nomodule src=", "/static/first.js"),
        ("/static/first.js", "https://foreign.invalid/static/first.js", "/static/first.js"),
        ("pet-all", "pet-all,boot", "pet-all"),
        ("neko-pet-shell", "neko-chat-shell", "neko-chat-shell"),
        ('src="/static/dist/app-shell/neko-pet', 'async src="/static/dist/app-shell/neko-pet', 'neko-pet-shell'),
        (
            "</body>",
            '<script src="/static/dist/app-shell/neko-terminal-boot.iife.js?v=late"></script></body>',
            "neko-terminal-boot",
        ),
        ("<body>", '<body><script src="/static/dist/app-shell/init.js"></script>', "init.js"),
        ("data-init-domain=", "defer data-init-domain=", "init.js"),
        ("/static/first.js", "/static/missing.js", "/static/first.js"),
        ("data-shell-dependency src=", "src=", "/static/first.js"),
        ("data-shell-dependency src=", 'data-shell-dependency type="module" src=', "/static/first.js"),
        ("data-shell-dependency src=", "data-shell-dependency async src=", "/static/first.js"),
        ("data-shell-dependency src=", "data-shell-dependency defer src=", "/static/first.js"),
        ("</body>", '<script src="/static/first.js" data-shell-dependency></script></body>', "/static/first.js"),
    ],
)
def test_host_plan_rejects_wrong_entry_or_anchor(tmp_path: Path, original: str, replacement: str, hint: str) -> None:
    _make_host_plan_repo(tmp_path)
    template = tmp_path / "templates/index.html"
    html = template.read_text(encoding="utf-8")
    _write_timed(template, html.replace(original, replacement, 1), _OLD_NS)
    report = fb.validate_frontend_bundles(tmp_path)
    assert report.has_contract_mismatches
    assert any(
        issue.path == "templates/index.html" and issue.code in fb.SOURCE_CONTRACT_ISSUE_CODES
        and hint in issue.summary for issue in report.issues
    )
    assert fb.validate_frontend_bundles(tmp_path, exclude_bundles=["app-shell"]).ok


def test_host_plan_anchor_order_and_domain_declarations_are_checked(tmp_path: Path) -> None:
    path = _make_host_plan_repo(tmp_path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    steps = manifest["hostPlans"]["chat-all"]
    steps[1], steps[2] = steps[2], steps[1]
    _write_timed(path, json.dumps(manifest), _OLD_NS)
    report = fb.validate_frontend_bundles(tmp_path)
    assert any("order" in issue.summary and "/static/first.js" in issue.summary for issue in report.issues)

    steps[1], steps[2] = steps[2], steps[1]
    steps[1]["domains"] = ["not-a-domain"]
    _write_timed(path, json.dumps(manifest), _OLD_NS)
    report = fb.validate_frontend_bundles(tmp_path)
    assert any(issue.code == "template_domain_undeclared" and "not-a-domain" in issue.summary for issue in report.issues)


def test_host_plan_cannot_borrow_registration_from_a_later_or_other_host_bundle(tmp_path: Path) -> None:
    path = _make_host_plan_repo(tmp_path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    steps = manifest["hostPlans"]["chat-all"]
    steps[0]["domains"].append("interpage")
    steps[1]["domains"] = ["pet"]
    _write_timed(path, json.dumps(manifest), _OLD_NS)
    issues = fb.validate_frontend_bundles(tmp_path).issues
    for domain in ("interpage", "pet"):
        assert any(
            issue.code == "template_domain_missing_in_bundle" and f"'{domain}'" in issue.summary
            and "templates/chat.html" in issue.summary for issue in issues
        )


@pytest.mark.parametrize(
    "invalid",
    [
        None, [], {},
        [{"after": None, "domains": ["boot"]}],
        [{"after": None, "domains": []}, {"after": "/static/first.js", "domains": ["pet"]}],
        [{"domains": ["boot"]}, {"after": "/static/first.js", "domains": ["pet"]}],
        [{"after": "/static/first.js", "domains": ["boot"]}, {"after": "/static/second.js", "domains": ["pet"]}],
        [{"after": None, "domains": "boot"}, {"after": "/static/first.js", "domains": ["pet"]}],
        [{"after": None, "domains": [None]}, {"after": "/static/first.js", "domains": ["pet"]}],
        [{"after": None, "domains": ["boot"]}, {"after": None, "domains": ["pet"]}],
        [{"after": None, "domains": ["boot"]}, {"after": "/static/first.js", "domains": ["boot"]}],
        [{"after": None, "domains": ["boot"]}, {"after": "/static/first.js?v=2", "domains": ["pet"]}],
        [{"after": None, "domains": ["boot"]}, {"after": "/static/../first.js", "domains": ["pet"]}],
        [
            {"after": None, "domains": ["boot"]},
            {"after": "/static/first.js", "domains": ["pet"]},
            {"after": "/static/first.js", "domains": ["interpage"]},
        ],
    ],
)
def test_invalid_host_plans_are_source_errors(tmp_path: Path, invalid) -> None:
    path = _make_host_plan_repo(tmp_path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if invalid is None:
        manifest["hostPlans"] = invalid
    else:
        manifest["hostPlans"]["pet-all"] = invalid
    _write_timed(path, json.dumps(manifest), _OLD_NS)
    issues = fb.validate_frontend_bundles(tmp_path).issues
    assert any(issue.code == "manifest_invalid" and "hostPlans" in issue.summary for issue in issues)


def test_host_plan_registration_cache_is_per_file_and_per_preflight(tmp_path: Path, monkeypatch) -> None:
    _make_host_plan_repo(tmp_path)
    scans = []
    original = fb._registered_domains

    def record(text):
        scans.append(text)
        return original(text)

    monkeypatch.setattr(fb, "_registered_domains", record)
    assert fb.validate_frontend_bundles(tmp_path).ok
    assert len(scans) == 3  # boot, Pet and Chat, reused for all checks
    _write_timed(
        tmp_path / "static/dist/app-shell/neko-chat-shell.iife.js",
        'shell.registerDomain("interpage", {});',
        _DIST_NS,
    )
    report = fb.validate_frontend_bundles(tmp_path)
    assert any(
        issue.code == "template_domain_missing_in_bundle" and "'chat'" in issue.summary
        for issue in report.issues
    )


def test_host_plan_allows_registration_by_the_dependency_itself(tmp_path: Path) -> None:
    path = _make_host_plan_repo(tmp_path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    bundle = "/static/dist/app-shell/neko-chat-shell.iife.js"
    manifest["hostPlans"]["chat-all"][1]["after"] = bundle
    _write_timed(path, json.dumps(manifest), _OLD_NS)
    page = tmp_path / "templates/chat.html"
    text = page.read_text(encoding="utf-8").replace(
        f'<script src="{bundle}">', f'<script data-shell-dependency src="{bundle}">',
    ).replace('data-shell-dependency src="/static/first.js', 'src="/static/first.js')
    _write_timed(page, text, _OLD_NS)
    assert fb.validate_frontend_bundles(tmp_path).ok


def test_host_plan_selector_is_not_valid_on_a_legacy_subpage(tmp_path: Path) -> None:
    _make_host_plan_repo(tmp_path)
    preview = tmp_path / "templates/preview.html"
    _write_timed(preview, (tmp_path / "templates/chat.html").read_text(encoding="utf-8"), _OLD_NS)
    report = fb.validate_frontend_bundles(tmp_path)
    assert any(issue.code == "template_host_plan_invalid" and issue.path == "templates/preview.html"
               for issue in report.issues)
