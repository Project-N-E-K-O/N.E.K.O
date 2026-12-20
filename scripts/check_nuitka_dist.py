# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Sanity-check a Nuitka standalone dist directory.

Run after ``build_nuitka.bat`` (local) or the ``build-desktop.yml`` Nuitka step
(CI). Exits non-zero on the first missing critical asset, before signing or
packaging into Electron.

## What it catches

- ``--include-data-dir=`` silently dropped files that Nuitka treats as code
  (e.g., the historical ``plugin/neko-plugin-cli/`` bug where ``--include-data-dir``
  filtered out ``.py`` and only ``docs/*.md`` reached dist).
- Whole top-level directories missing because of file-lock collisions in
  ``rmdir /s /q dist\\Xiao8`` followed by ``move dist\\launcher.dist dist\\Xiao8``
  nesting on top of the leftover (each such collision turns into a partial,
  half-broken bundle that boots but lacks config/static/templates).
- With --frontend-source, missing, stale or unexpected files in any of the three
  frontend output directories, including lazily loaded chunks with hashed names.
- Built-in plugins that lost their ``plugin.toml`` (means the plugin scanner
  will produce zero plugins at runtime).

- A pinned plugin-tools uv that cannot download the CPython patch release
  this build is frozen from (packaged plugin tool preparation would fail).
  This is the one check that needs the network; it is skipped with a warning
  when uv is not on PATH or the pinned uv or its list cannot be fetched.

## What it does NOT do

- Does not launch the exe. That's expensive, platform-specific, and would
  drag in a network of subprocesses.
- Does not check compiled-into-exe Python modules (no way to enumerate them
  from outside the binary). Coverage of that surface lives in:
  - ``tests/unit/test_no_hyphen_python_packages.py`` — the source-level lint
  - the L3 doc rule in CLAUDE.md
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tomllib
from pathlib import Path


# Critical asset manifest: relative paths that **must** exist under the dist root. The second item is a filename pattern list;
# None means "the directory only needs to be non-empty"; otherwise it must contain at least one file matching the pattern.
_REQUIRED_ASSETS: tuple[tuple[str, str | None], ...] = (
    ("projectneko_server.exe", None),  # Main entry-point executable (platform must be renamed on macOS/Linux)
    ("config", "core_config.json"),
    ("config", "characters.json"),
    ("config", "api_providers.json"),
    # changelog/.md and survey/.json are data files; --include-package=config bundles only .py files and omits them;
    # verify they exist in dist or /api/changelog and /api/survey (Steam-only) will read nothing after packaging.
    ("config/changelog", None),
    ("config/surveys", None),
    # Localized character seed directory config/characters/<locale>.json (PR #1282). --include-package=config
    # bundles only .py files and omits this directory; verify at least one locale JSON is present or character seeds fall back to the wrong language for non-default users.
    ("config/characters", "*.json"),
    ("static", None),
    # Vendored MMD libraries must ship with their upstream license notices.
    ("static/libs", "three-mmd.module.js"),
    ("static/libs", "three-mmd-physics-ammo.module.js"),
    ("static/libs", "THIRD_PARTY_NOTICES.md"),
    ("static/libs/licenses", "THREE-MMD-LICENSE.txt"),
    ("static/libs/licenses", "BABYLON-MMD-LICENSE.txt"),
    # Vendor SDKs for the peer-to-peer transfer page are loaded lazily by transport (pinned versions, bundled with the app, never fetched from a CDN) along with their licenses.
    ("static/libs", "trtc.js"),
    ("static/libs", "livekit-client.umd.js"),
    ("static/libs/licenses", "TRTC.LICENSE"),
    ("static/libs/licenses", "LIVEKIT.LICENSE"),
    ("static/libs", "fflate.umd.js"),
    ("static/libs/licenses", "FFLATE-LICENSE.txt"),
    ("static/libs/spine", "spine-webgl-4.3.13.min.js"),
    ("static/libs/spine", "SPINE-RUNTIMES-LICENSE-4.3.13.txt"),
    ("static/js", "emote_template_zip_worker.js"),
    ("static/js", "emote_template_client_store.js"),
    # Built-in Live2D models: source archives are assets/<name>.tar.gz, and build_frontend extracts them to static/<name>/.
    # The default character uses yui-lolita, which is also the fallback and tutorial model if loading fails; yui-origin and yui-sister are bundled too.
    # Checking only model3.json does not catch a partial extraction — moc3 and textures are required for loading, so assert all of them.
    ("static/yui-lolita", "yui-lolita.model3.json"),
    ("static/yui-lolita", "yui-lolita.moc3"),
    ("static/yui-lolita/yui-lolita.4096", "texture_00.png"),
    ("static/yui-origin", "yui-origin.model3.json"),
    ("static/yui-origin", "yui-origin.moc3"),
    ("static/yui-origin/yui-origin.4096", "texture_00.png"),
    ("static/yui-sister", "yui-sister.model3.json"),
    ("static/yui-sister", "yui-sister.moc3"),
    ("static/yui-sister/yui-sister.4096", "texture_00.png"),
    ("static/pngtuber/yui-lolita", "model.json"),
    ("static/pngtuber/yui-origin", "model.json"),
    ("static/pngtuber/yui-sister", "model.json"),
    ("static", "pngtuber-catalog.json"),
    ("static/js/model_manager", "pngtuber-downloads.js"),
    # Pre-composed familiar sprites for the floating task HUD (generated by frontend/plugin-manager/scripts/build-hud-familiar-sprites.cjs).
    # The manifest is required here; _check_hud_familiar_sprites checks every sprite it lists, since one stray .webp would pass a glob.
    ("static/assets/familiars/hud", "manifest.json"),
    # React chat-window build artifacts (in a gitignored directory); if missing, chat panels in index.html/chat.html return 404.
    # Vite emits the stylesheet and the IIFE independently. Validate both public asset paths.
    ("static/react/neko-chat", "neko-chat-window.iife.js"),
    ("static/react/neko-chat", "neko-chat-window.css"),
    # App shell IIFE bundles (in a gitignored directory); if missing, migrated domains
    # fail to register or activate across index.html, chat.html, subpages, and preview windows.
    ("static/dist/app-shell", "neko-pet-shell.iife.js"),
    ("static/dist/app-shell", "neko-chat-shell.iife.js"),
    ("static/dist/app-shell", "neko-avatar-buttons-base.iife.js"),
    ("static/dist/app-shell", "neko-minimized-preview.iife.js"),
    ("static/dist/app-shell", "neko-guide-core.iife.js"),
    ("static/dist/app-shell", "neko-chat-sync.iife.js"),
    ("static/dist/app-shell", "neko-drawing-guess.iife.js"),
    ("static/dist/app-shell", "neko-visit-persona.iife.js"),
    ("static/dist/app-shell", "neko-terminal-boot.iife.js"),
    ("static/dist/app-shell", "neko-prompt-shared.iife.js"),
    ("static/dist/app-shell", "neko-agent-hud.iife.js"),
    ("static/dist/app-shell", "neko-crop-overlay.iife.js"),
    ("static/dist/app-shell", "neko-screen-inspection.js"),
    ("static/dist/app-shell", "neko-settings-window.iife.js"),
    ("static/dist/app-shell", "neko-storage-location.iife.js"),
    ("static/dist/app-shell", "init.js"),
    ("templates", None),
    ("templates", "emote_template_license.html"),
    ("assets", None),
    # Built-in theater stories are JSON data; including the services package only bundles Python modules.
    # Offline model assets: prepare_*.py scripts download these before Nuitka; weights are not checked in, and frozen builds have no runtime download path;
    # if omitted, local endpoint detection, speaker recognition, and vector memory silently degrade. CI also checks every file ("Verify bundled
    # offline assets"); this check catches silent drift such as a missing directory or weights. For embeddings, assert the actual file:
    # an interrupted download can leave only an empty profile subdirectory in data/embedding_models, which passes the non-empty-directory check.
    # Check only int8: CI prepares --variant both, while local Steam builds include int8 only (fp32 weights are 810MB,
    # adding ~370MB to the final compressed package, which is not worthwhile for a fallback used by very few CPUs). This is a
    # shared gate, so require only the asset both environments guarantee; CI separately enforces fp32 in the build-desktop.yml
    # "Verify bundled offline assets" step.
    ("data/embedding_models/local-text-retrieval-v1", "tokenizer.json"),
    ("data/embedding_models/local-text-retrieval-v1/onnx", "model_quantized.onnx"),
    ("data/embedding_models/local-text-retrieval-v1/onnx", "model_quantized.onnx_data"),
    ("main_logic/asr_client/endpointing/models", "silero_vad.onnx"),
    ("main_logic/asr_client/endpointing/models", "smart_turn_v3.onnx"),
    ("main_logic/asr_client/speaker_shadow/models", "campplus-zh-en-advanced.onnx"),
    # bilibili-api-dev imports PyCryptodomeX through the ``Cryptodome`` namespace.
    # Its native cipher modules cannot be compiled into the main executable, so
    # their absence here proves the QR-login dependency closure is incomplete.
    ("Cryptodome/Cipher", "_raw_aes.*"),
    ("frontend/plugin-manager/dist", "index.html"),
    ("plugin/plugins", None),
    ("static/plugin-ui-sdk", "display.js"),
    # Skill staged by prepare_nuitka_plugins.py prepare plus the guide
    # templates; without them the frozen workbench cannot scaffold the agent kit.
    ("plugin/neko_plugin_cli/agent_kit", "SKILL.md"),
    ("plugin/neko_plugin_cli/templates/agent_guides", "AGENTS.md.tmpl"),
    ("plugin/neko_plugin_cli/templates/agent_guides", "CLAUDE.md.tmpl"),
)

# Every subdirectory in the bundled plugins directory must contain plugin.toml; catches cases where the entire ``plugin/plugins``
# directory is included via ``--include-data-dir`` as an empty shell.
_PLUGIN_TOML_REQUIRED_PARENT = "plugin/plugins"

# These plugins are distributed exclusively through the plugin marketplace.
# Shipping one here would recreate a read-only built-in copy that conflicts
# with market installation and upgrades using the same plugin ID.
_MARKETPLACE_ONLY_PLUGIN_IDS = frozenset(
    {"neko_warthunder", "study_companion", "galgame_plugin"}
)


def _plugin_manifest_id(manifest_path: Path) -> str | None:
    try:
        with manifest_path.open("rb") as file_obj:
            manifest = tomllib.load(file_obj)
    except (OSError, tomllib.TOMLDecodeError):
        return None

    plugin = manifest.get("plugin")
    if not isinstance(plugin, dict):
        return None
    plugin_id = plugin.get("id")
    if not isinstance(plugin_id, str):
        return None
    normalized = plugin_id.strip()
    return normalized or None


def _check_asset(dist_root: Path, rel: str, must_contain: str | None) -> str | None:
    p = dist_root / rel
    if rel.endswith(".exe") or rel.endswith(".bin"):
        # Platform-specific: .exe on Windows, no extension on Linux/macOS. Allow a fallback.
        if not p.exists():
            stem = p.with_suffix("")
            if stem.exists():
                p = stem
        if not p.is_file() or p.stat().st_size == 0:
            return f"missing or empty: {rel} (also tried {p.with_suffix('').name})"
        return None
    if not p.exists():
        return f"missing: {rel}"
    if must_contain is None:
        if p.is_dir() and not any(p.iterdir()):
            return f"empty directory: {rel}"
        return None
    target = p / must_contain
    if "*" in must_contain:
        matches = list(p.glob(must_contain))
        if not matches:
            return f"no file matching {must_contain} in {rel}/"
        return None
    if not target.is_file():
        return f"missing: {rel}/{must_contain}"
    # Check the copy in the frozen distribution, even when the source build
    # was healthy. Empty JS, CSS or HTML still yields a blank window.
    if rel in {"static/dist/app-shell", "static/react/neko-chat", "frontend/plugin-manager/dist"}:
        if target.stat().st_size == 0:
            return f"empty: {rel}/{must_contain}"
    return None


_HUD_SPRITES_DIR = "static/assets/familiars/hud"


def _check_hud_familiar_sprites(dist_root: Path) -> list[str]:
    """Every sprite listed in the HUD familiar manifest must ship as <name>.webp next to it."""
    sprites_dir = dist_root / _HUD_SPRITES_DIR
    manifest_path = sprites_dir / "manifest.json"
    if not manifest_path.is_file():
        return []  # reported by _REQUIRED_ASSETS
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"unreadable {_HUD_SPRITES_DIR}/manifest.json: {exc}"]
    names = manifest.get("sprites") if isinstance(manifest, dict) else None
    if not isinstance(names, list) or not names:
        return [f"{_HUD_SPRITES_DIR}/manifest.json lists no sprites"]
    missing = [str(name) for name in names if not (sprites_dir / f"{name}.webp").is_file()]
    if missing:
        shown = ", ".join(missing[:8]) + (" ..." if len(missing) > 8 else "")
        return [f"missing {len(missing)} HUD familiar sprite(s) in {_HUD_SPRITES_DIR}/: {shown}"]
    return []


def _check_plugin_tomls(dist_root: Path) -> list[str]:
    plugins_dir = dist_root / _PLUGIN_TOML_REQUIRED_PARENT
    if not plugins_dir.is_dir():
        # _check_asset above already reports this; do not duplicate the check.
        return []
    issues: list[str] = []
    plugin_subdirs = [p for p in plugins_dir.iterdir() if p.is_dir()]
    if not plugin_subdirs:
        issues.append(f"no plugin subdirectories under {_PLUGIN_TOML_REQUIRED_PARENT}/")
        return issues
    for sub in plugin_subdirs:
        if sub.name.startswith("_"):
            continue
        manifest_path = sub / "plugin.toml"
        manifest_id = _plugin_manifest_id(manifest_path)
        if (
            sub.name in _MARKETPLACE_ONLY_PLUGIN_IDS
            or manifest_id in _MARKETPLACE_ONLY_PLUGIN_IDS
        ):
            issues.append(
                f"marketplace-only plugin bundled: {sub.relative_to(dist_root).as_posix()}"
            )
            continue
        if not manifest_path.is_file():
            issues.append(f"plugin missing plugin.toml: {sub.relative_to(dist_root).as_posix()}")
    return issues


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_plugin_stage(dist_root: Path, stage_root: Path) -> list[str]:
    """Require the installed plugin payload to exactly match the filtered stage."""

    installed_root = dist_root / _PLUGIN_TOML_REQUIRED_PARENT
    if not stage_root.is_dir():
        return [f"plugin stage does not exist: {stage_root}"]
    if not installed_root.is_dir():
        return []  # The regular required-asset check reports this more clearly.

    return _compare_asset_trees(stage_root, installed_root, "plugin payload")


def _compare_asset_trees(stage_root: Path, installed_root: Path, label: str) -> list[str]:
    """Compare exact relative names and contents, including files not named by an entrypoint."""
    staged_files = {
        path.relative_to(stage_root).as_posix(): path
        for path in stage_root.rglob("*")
        if path.is_file()
    }
    installed_files = {
        path.relative_to(installed_root).as_posix(): path
        for path in installed_root.rglob("*")
        if path.is_file()
    }

    issues: list[str] = []
    missing = sorted(staged_files.keys() - installed_files.keys())
    unexpected = sorted(installed_files.keys() - staged_files.keys())
    if missing:
        issues.append(f"{label} missing {len(missing)} staged file(s): {missing[:5]}")
    if unexpected:
        issues.append(f"{label} contains {len(unexpected)} unstaged file(s): {unexpected[:5]}")

    mismatched = [
        relative
        for relative in sorted(staged_files.keys() & installed_files.keys())
        if _file_digest(staged_files[relative]) != _file_digest(installed_files[relative])
    ]
    if mismatched:
        issues.append(f"{label} changed after staging ({len(mismatched)} file(s)): {mismatched[:5]}")
    return issues


def _check_frontend_stage(dist_root: Path, source_root: Path) -> list[str]:
    """Compare the fresh workspace outputs to their frozen runtime copies."""
    repository_root = Path(__file__).resolve().parents[1]
    if str(repository_root) not in sys.path:
        sys.path.insert(0, str(repository_root))
    from launcher_core.frontend_bundles import FRONTEND_BUNDLE_SPECS, _check_spec_required_outputs

    issues: list[str] = []
    for spec in FRONTEND_BUNDLE_SPECS:
        source = source_root / spec.output_dir
        installed = dist_root / spec.output_dir
        label = f"frontend output {spec.output_dir}"
        try:
            if not source.is_dir() or not installed.is_dir():
                missing = source if not source.is_dir() else installed
                issues.append(f"{label} directory missing: {missing}")
                continue
            if source.samefile(installed):
                issues.append(f"{label} must be a separate packaged copy")
                continue
            # An equally incomplete pair must not pass. The launcher also
            # resolves plugin-manager asset URLs from the generated index.
            issues.extend(
                f"frontend source: {issue.summary}" for issue in _check_spec_required_outputs(source_root, spec)
            )
            issues.extend(_compare_asset_trees(source, installed, label))
        except OSError as exc:
            issues.append(f"{label} comparison failed: {exc}")
    return issues


def _plugin_tool_check_skipped(reason: str) -> list[str]:
    # Fetching the pinned uv or its list needs PyPI; a transient outage must not
    # fail an otherwise good build. Only a list without this patch release fails.
    print(f"[WARN] {reason}; skipped the plugin-tools Python check", file=sys.stderr)
    return []


def _pypi_lacks_uv_release(version: str) -> bool:
    """True only when PyPI answers that this uv release does not exist."""
    import http.client
    import json
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(f"https://pypi.org/pypi/uv/{version}/json", timeout=30):
            return False
    except urllib.error.HTTPError as exc:
        with exc:
            if exc.code != 404:
                return False
            # A proxy's own 404 page is not PyPI saying the release is missing.
            try:
                body = json.loads(exc.read(4096))
            except (OSError, ValueError, http.client.HTTPException):
                return False
            return isinstance(body, dict) and body.get("message") == "Not Found"
    except (OSError, ValueError, http.client.HTTPException):
        return False  # Unreachable: the caller only warns.


def _check_plugin_tool_python() -> list[str]:
    """The pinned uv must be able to download this build's exact CPython.

    A packaged server prepares its plugin tools with a pinned uv and the
    CPython patch release it runs on (see
    plugin/server/infrastructure/plugin_tool_runtime.py). uv carries its list
    of downloadable Pythons inside each release, while the build's Python patch
    floats with setup-python; when the build picks up a patch the pinned uv does
    not know, every packaged plugin tool preparation would fail. Run with the build
    interpreter, which is the one the dist is frozen from.
    """
    import json
    import os
    import shutil
    import subprocess

    repository_root = Path(__file__).resolve().parents[1]
    if str(repository_root) not in sys.path:
        sys.path.insert(0, str(repository_root))
    from plugin.server.infrastructure.plugin_tool_runtime import (
        _PYTHON_RELEASE_PREFIXES,
        packaged_python_request,
        pinned_uv_version,
    )

    uv = shutil.which("uv")
    if uv is None:
        print("[WARN] uv not found on PATH; skipped the plugin-tools Python check", file=sys.stderr)
        return []
    version = pinned_uv_version()
    request = packaged_python_request()
    env = dict(os.environ)
    # Read the list built into the pinned release, as the packaged server does.
    for name in ("UV_PYTHON_DOWNLOADS", "UV_PYTHON_DOWNLOADS_JSON_URL", "UV_OFFLINE"):
        env.pop(name, None)
    command = [
        uv, "tool", "run", "--no-config", "--from", f"uv=={version}", "uv",
        "python", "list", request, "--only-downloads", "--show-urls", "--output-format", "json", "--no-config",
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=300, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return _plugin_tool_check_skipped(f"could not run uv {version} to list Python downloads: {exc}")
    if result.returncode:
        detail = (result.stderr or result.stdout).strip().splitlines()[-1:] or [""]
        if _pypi_lacks_uv_release(version):
            return [
                f"pinned uv {version} is not published (PyPI has no such release); packaged plugin tool "
                "preparation, which downloads that release from GitHub, would fail. Fix PINNED_UV_VERSION "
                "in plugin_tool_runtime.py."
            ]
        return _plugin_tool_check_skipped(
            f"uv {version} could not list Python downloads (exit {result.returncode}): {detail[0]}"
        )
    try:
        downloads = json.loads(result.stdout)
    except ValueError:
        downloads = None
    if not isinstance(downloads, list):
        return _plugin_tool_check_skipped(f"uv {version} printed an unreadable Python download list")
    current = ".".join(str(part) for part in sys.version_info[:3])
    listed = [
        item for item in downloads
        if isinstance(item, dict) and item.get("implementation") == "cpython" and item.get("version") == current
    ]
    if not listed:
        return [
            f"pinned uv {version} cannot download {request}; packaged plugin tool "
            "preparation would fail. Raise PINNED_UV_VERSION in plugin_tool_runtime.py to a uv release "
            "that lists this Python patch (or pin the build's Python patch)."
        ]
    if not any(isinstance(item.get("url"), str) and item["url"].startswith(_PYTHON_RELEASE_PREFIXES) for item in listed):
        # The runtime still installs it then, but uv downloads it from that
        # host itself, bypassing the plugin market's download routes.
        return [
            f"pinned uv {version} lists {request} at a host plugin_tool_runtime.py does not map to GitHub; "
            "packaged servers would bypass the download routes. Add its prefix to _PYTHON_RELEASE_PREFIXES."
        ]
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "dist_root",
        nargs="?",
        default="dist/Xiao8",
        help="Path to Nuitka standalone dist root (default: dist/Xiao8)",
    )
    parser.add_argument(
        "--plugin-stage",
        type=Path,
        help=(
            "Filtered built-in plugin stage produced by prepare_nuitka_plugins.py; "
            "when provided, the installed plugin payload must match it exactly"
        ),
    )
    parser.add_argument(
        "--frontend-source",
        type=Path,
        help="Repository root containing the three freshly built frontend outputs to compare with this dist",
    )
    args = parser.parse_args(argv)

    dist_root = Path(args.dist_root).resolve()
    if not dist_root.is_dir():
        print(f"[FAIL] dist root does not exist or is not a directory: {dist_root}", file=sys.stderr)
        return 1

    issues: list[str] = []
    optional_root = dist_root / "static/pngtuber"
    if any((path / ".neko-pngtuber-locks").exists() for path in (optional_root, optional_root.parent)):
        issues.append("PNGTuber installation lock files must not be bundled")
    optional_name = r"yui-chibi(?:-[0-9a-f]{16})?"
    optional_artifact = re.compile(rf"(?:{optional_name}|\.{optional_name}\.backup|\.{optional_name}\.[0-9a-f]{{32}}\.tmp)", re.IGNORECASE)
    if optional_root.is_dir() and any(optional_artifact.fullmatch(path.name) for path in optional_root.iterdir()):
        issues.append("optional YUI Chibi assets must not be bundled; use the optional resource download")
    for rel, contains in _REQUIRED_ASSETS:
        problem = _check_asset(dist_root, rel, contains)
        if problem:
            issues.append(problem)

    issues.extend(_check_hud_familiar_sprites(dist_root))
    issues.extend(_check_plugin_tomls(dist_root))
    if args.plugin_stage is not None:
        issues.extend(_check_plugin_stage(dist_root, args.plugin_stage.resolve()))
    if args.frontend_source is not None:
        issues.extend(_check_frontend_stage(dist_root, args.frontend_source.resolve()))
    issues.extend(_check_plugin_tool_python())

    if issues:
        print(f"[FAIL] Nuitka dist verification failed for {dist_root}:", file=sys.stderr)
        for it in issues:
            print(f"  - {it}", file=sys.stderr)
        print(
            "\nHints:\n"
            "  - 'missing config/static/templates' often means rmdir on dist\\Xiao8 "
            "failed (file lock from a previous run); kill all neko/projectneko "
            "processes and rebuild.\n"
            "  - 'plugin missing plugin.toml' means --include-data-dir=plugin/plugins "
            "ran but the source dir is empty/wrong.\n"
            "  - For Python packages that were missing on import (e.g., the historical "
            "neko-plugin-cli case), see tests/unit/test_no_hyphen_python_packages.py "
            "and the 'Nuitka packaging caveats' section in CLAUDE.md.",
            file=sys.stderr,
        )
        return 1

    print(f"[OK] Nuitka dist looks healthy: {dist_root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
