"""Contract tests for static/app/app-react-chat-window/parts-manifest.json and part loaders."""

import json
import re
import shutil
from pathlib import Path

import pytest

from tests.node_harness import run_node_script
from tests.static_app_parts import domain_source_paths, js_part_paths, load_domain_sources_manifest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
APP_REACT_CHAT_WINDOW_DIR = PROJECT_ROOT / "static" / "app" / "app-react-chat-window"
MANIFEST_PATH = APP_REACT_CHAT_WINDOW_DIR / "parts-manifest.json"
INDEX_TEMPLATE_PATH = PROJECT_ROOT / "templates" / "index.html"
CHAT_TEMPLATE_PATH = PROJECT_ROOT / "templates" / "chat.html"
PART_SCRIPT_SRC_RE = re.compile(
    r"""<script\b[^>]*\bsrc="(/static/app/app-react-chat-window/[^"]+)"[^>]*></script>"""
)
VERSIONED_PART_SRC_RE = re.compile(
    r"""^/static/app/app-react-chat-window/([^"?]+)\?v=\{\{\s*react_chat_asset_version\s*\}\}$"""
)


def _extract_template_part_names(template_path: Path) -> list[str]:
    srcs = PART_SCRIPT_SRC_RE.findall(template_path.read_text(encoding="utf-8"))
    names: list[str] = []
    for src in srcs:
        match = VERSIONED_PART_SRC_RE.match(src)
        assert match, (
            f"{template_path.name} has unversioned or malformed app-react-chat-window script src: {src}"
        )
        names.append(match.group(1))
    return names


def test_parts_manifest_matches_disk_and_template_script_order():
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert data.get("version") == 1
    manifest_parts = data["parts"]
    assert isinstance(manifest_parts, list) and manifest_parts
    assert len(manifest_parts) == len(set(manifest_parts))

    disk_parts = sorted(path.name for path in APP_REACT_CHAT_WINDOW_DIR.glob("*.js"))
    assert sorted(manifest_parts) == disk_parts

    index_parts = _extract_template_part_names(INDEX_TEMPLATE_PATH)
    chat_parts = _extract_template_part_names(CHAT_TEMPLATE_PATH)
    assert index_parts == manifest_parts
    assert chat_parts == manifest_parts

    domain_manifest = load_domain_sources_manifest()
    migrated_sources = [
        Path(src).name
        for src in domain_manifest["directories"]["static/app/app-react-chat-window"]["sources"]
    ]
    assert migrated_sources.index("bootstrap-01-surface-protocol.ts") < migrated_sources.index(
        "bootstrap-02-shell-state-machine.ts"
    )
    assert migrated_sources.index("bootstrap-02-shell-state-machine.ts") < migrated_sources.index(
        "bootstrap-03-launch-coordinator.ts"
    )
    assert migrated_sources.index("bootstrap-03-launch-coordinator.ts") < migrated_sources.index(
        "bootstrap-state-and-geometry.ts"
    )
    assert manifest_parts.index("visit-chat.js") < manifest_parts.index("resize-drag-and-api.js")


def _setup_manifest_fixture_dirs(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    custom_dir = tmp_path / "with-manifest"
    custom_dir.mkdir()
    (custom_dir / "z-first.js").write_text("// first\n", encoding="utf-8")
    (custom_dir / "a-second.js").write_text("// second\n", encoding="utf-8")
    (custom_dir / "parts-manifest.json").write_text(
        json.dumps({"version": 1, "parts": ["z-first.js", "a-second.js"]}),
        encoding="utf-8",
    )

    fallback_dir = tmp_path / "without-manifest"
    fallback_dir.mkdir()
    (fallback_dir / "z-part.js").write_text("// z\n", encoding="utf-8")
    (fallback_dir / "a-part.js").write_text("// a\n", encoding="utf-8")

    unlisted_dir = tmp_path / "unlisted-part"
    unlisted_dir.mkdir()
    (unlisted_dir / "a.js").write_text("// a\n", encoding="utf-8")
    (unlisted_dir / "b.js").write_text("// b\n", encoding="utf-8")
    (unlisted_dir / "parts-manifest.json").write_text(
        json.dumps({"version": 1, "parts": ["a.js"]}),
        encoding="utf-8",
    )

    missing_dir = tmp_path / "missing-part"
    missing_dir.mkdir()
    (missing_dir / "a.js").write_text("// a\n", encoding="utf-8")
    (missing_dir / "parts-manifest.json").write_text(
        json.dumps({"version": 1, "parts": ["a.js", "ghost.js"]}),
        encoding="utf-8",
    )

    return custom_dir, fallback_dir, unlisted_dir, missing_dir


def test_python_part_loader_follows_manifest_order_and_rejects_drift(tmp_path: Path):
    manifest_parts = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))["parts"]
    domain_manifest = load_domain_sources_manifest()
    migrated_names = [
        Path(src).name
        for src in domain_manifest["directories"]["static/app/app-react-chat-window"]["sources"]
    ]
    with pytest.raises(AssertionError, match="registered in domain-sources.json"):
        js_part_paths(APP_REACT_CHAT_WINDOW_DIR)
    py_names = [path.name for path in domain_source_paths(APP_REACT_CHAT_WINDOW_DIR)]
    assert py_names == [*migrated_names, *manifest_parts]
    assert py_names != sorted(py_names), "manifest order must govern over alphabetical order"

    custom_dir, fallback_dir, unlisted_dir, missing_dir = _setup_manifest_fixture_dirs(tmp_path)
    assert [path.name for path in js_part_paths(custom_dir)] == ["z-first.js", "a-second.js"]
    assert [path.name for path in js_part_paths(fallback_dir)] == ["a-part.js", "z-part.js"]
    with pytest.raises(AssertionError, match="unlisted JavaScript parts"):
        js_part_paths(unlisted_dir)
    with pytest.raises(AssertionError, match="manifest part missing on disk"):
        js_part_paths(missing_dir)


def test_node_part_loader_follows_manifest_order_and_rejects_drift(tmp_path: Path):
    node_path = shutil.which("node")
    if not node_path:
        pytest.skip("Node.js is required")

    manifest_parts = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))["parts"]
    domain_manifest = load_domain_sources_manifest()
    migrated_names = [
        Path(src).name
        for src in domain_manifest["directories"]["static/app/app-react-chat-window"]["sources"]
    ]
    expected_real_names = [*migrated_names, *manifest_parts]
    custom_dir, fallback_dir, unlisted_dir, missing_dir = _setup_manifest_fixture_dirs(tmp_path)

    node_script = (
        """
const assert = require('node:assert/strict');
const path = require('node:path');
const { domainSourcePaths, jsPartPaths } = require(__UTILS__);

const expectedReal = __EXPECTED_REAL__;
assert.throws(() => jsPartPaths(__REAL_DIR__), /registered in domain-sources\\.json/);
const actualReal = domainSourcePaths(__REAL_DIR__).map((p) => path.basename(p));
assert.deepEqual(actualReal, expectedReal);

assert.deepEqual(
  jsPartPaths(__CUSTOM_DIR__).map((p) => path.basename(p)),
  ['z-first.js', 'a-second.js']
);
assert.deepEqual(
  jsPartPaths(__FALLBACK_DIR__).map((p) => path.basename(p)),
  ['a-part.js', 'z-part.js']
);
assert.throws(() => jsPartPaths(__UNLISTED_DIR__), /unlisted JavaScript parts/);
assert.throws(() => jsPartPaths(__MISSING_DIR__), /manifest part missing on disk/);
"""
        .replace("__UTILS__", json.dumps(str(PROJECT_ROOT / "static" / "app-part-test-utils.cjs")))
        .replace("__EXPECTED_REAL__", json.dumps(expected_real_names))
        .replace("__REAL_DIR__", json.dumps(str(APP_REACT_CHAT_WINDOW_DIR)))
        .replace("__CUSTOM_DIR__", json.dumps(str(custom_dir)))
        .replace("__FALLBACK_DIR__", json.dumps(str(fallback_dir)))
        .replace("__UNLISTED_DIR__", json.dumps(str(unlisted_dir)))
        .replace("__MISSING_DIR__", json.dumps(str(missing_dir)))
    )
    result = run_node_script(node_path, node_script, rerun_safe=True)
    assert result.returncode == 0, result.stderr or result.stdout


def test_migrated_host_parts_preserve_single_state_source_and_host_drag_probes():
    dock_source = (APP_REACT_CHAT_WINDOW_DIR / "minimize-and-idle-dock.js").read_text(encoding="utf-8")
    resize_source = (APP_REACT_CHAT_WINDOW_DIR / "resize-drag-and-api.js").read_text(encoding="utf-8")
    geometry_source = (APP_REACT_CHAT_WINDOW_DIR / "geometry-and-messages.js").read_text(encoding="utf-8")
    actions_source = (APP_REACT_CHAT_WINDOW_DIR / "message-bundle-actions-and-prompts.js").read_text(encoding="utf-8")

    assert "sameWindowInitialMinimizedConsumed" not in dock_source
    assert "I.minimized =" not in geometry_source
    assert "I.minimized =" not in actions_source
    assert "I.minimized =" not in resize_source
    assert "if (I.minimized && I.isSameWindowChatHost()) I.state.chatSurfaceMode = 'minimized';" not in resize_source

    # Guardrail from #4889 / #74: keep optional host-drag probes intact for Phase 2.
    assert "typeof api.beginHostDrag === 'function'" in resize_source
    assert "typeof api.moveHostDrag === 'function'" in resize_source
    assert "typeof hostDragApi.endHostDrag === 'function'" in resize_source
