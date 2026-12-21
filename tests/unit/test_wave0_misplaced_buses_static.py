"""Static and Node-behavioral contracts for Wave 0 PR 3B misplaced bus extraction."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from main_routers import pages_router
from tests.node_harness import run_node_script

from tests.support.shell_template import expand_init_domains

ROOT = Path(__file__).resolve().parents[2]
CHAT_MIRROR_PATH = ROOT / "frontend/app-shell/src/foundation/cross-window-chat-mirror.ts"
MUSIC_UI_PATH = ROOT / "static" / "jukebox" / "music_ui.js"
SUBTITLE_PATH = ROOT / "static" / "subtitle" / "subtitle.js"
APP_JS_PATH = ROOT / "frontend/app-shell/src/foundation/app.ts"
INDEX_TEMPLATE_PATH = ROOT / "templates" / "index.html"
CHAT_TEMPLATE_PATH = ROOT / "templates" / "chat.html"
NODE_TEST_PATH = ROOT / "tests" / "frontend" / "cross_window_chat_mirror.test.cjs"


def test_cross_window_chat_mirror_and_app_tutorial_bootstrap_node_suite() -> None:
    node_path = shutil.which("node")
    if not node_path:
        pytest.skip("node not found")

    result = run_node_script(
        node_path,
        NODE_TEST_PATH.read_text(encoding="utf-8"),
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_chat_mirror_bus_extracted_out_of_music_ui_and_registered(tmp_path, monkeypatch) -> None:
    mirror_src = CHAT_MIRROR_PATH.read_text(encoding="utf-8")
    music_ui_src = MUSIC_UI_PATH.read_text(encoding="utf-8")

    # Standalone module owns the channel, IPC chat_mirror dispatch, and global API.
    for symbol in (
        "const CHAT_MIRROR_CHANNEL_NAME = 'neko_chat_ui_mirror';",
        "window.__nekoBroadcastChatMirror = broadcastChatMirror;",
        "window.__nekoMirrorChatAppend = mirrorHostAppend;",
        "window.__nekoMirrorChatUpdate = mirrorHostUpdate;",
        "event.type !== 'chat_mirror'",
    ):
        assert symbol in mirror_src, symbol

    # music_ui.js must not own the cross-window chat mirror channel or assign its globals anymore.
    for forbidden in (
        "CHAT_MIRROR_CHANNEL_NAME",
        "neko_chat_ui_mirror",
        "event.type === 'chat_mirror'",
    ):
        assert forbidden not in music_ui_src, forbidden
    for global_name in (
        "__nekoBroadcastChatMirror",
        "__nekoMirrorChatAppend",
        "__nekoMirrorChatUpdate",
    ):
        assert not re.search(rf"window\.{global_name}\s*=(?!=)", music_ui_src), global_name

    # The mirror must be active before the music UI on both surfaces.
    mirror_tag = 'data-init-domain="cross-window-chat-mirror"'
    music_src = '<script src="/static/jukebox/music_ui.js?v={{ static_asset_version }}"'
    (tmp_path / "templates").mkdir()
    expected = set()
    for template_path, shell in ((INDEX_TEMPLATE_PATH, "pet"), (CHAT_TEMPLATE_PATH, "chat")):
        raw = template_path.read_text(encoding="utf-8")
        tpl = expand_init_domains(raw)
        relative = Path(f"static/dist/app-shell/neko-{shell}-shell.iife.js")
        bundle_url = f"/{relative.as_posix()}?v={{{{ static_asset_version }}}}"
        # On Pet this script also acts as the next blocking dependency.
        music_tag = music_src + (' data-shell-dependency' if shell == "pet" else '') + '></script>'
        assert tpl.index(bundle_url) < tpl.index(mirror_tag) < tpl.index(music_tag), template_path
        # Both outputs must be registered even when the server starts before a build.
        assert ROOT / relative in pages_router._APP_SHELL_ASSET_VERSION_PATHS
        assert ROOT / relative in pages_router._YUI_GUIDE_ASSET_VERSION_PATHS
        (tmp_path / "templates" / template_path.name).write_text(raw, encoding="utf-8")
        expected.add((tmp_path / relative).resolve())

    # The literal-template scan only includes files already on disk. Exercise
    # both states against the real templates without writing into static/dist.
    monkeypatch.setattr(pages_router, "_PROJECT_ROOT", tmp_path)
    assert expected.isdisjoint(pages_router._template_static_asset_version_paths())
    for output in expected:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.touch()
    assert expected <= set(pages_router._template_static_asset_version_paths())


def test_home_tutorial_fallback_init_moved_from_subtitle_to_app() -> None:
    subtitle_src = SUBTITLE_PATH.read_text(encoding="utf-8")
    app_src = APP_JS_PATH.read_text(encoding="utf-8")

    assert "initUniversalTutorialManager" not in subtitle_src
    assert "__universalTutorialManagerInitialized" not in subtitle_src

    assert "function initUniversalTutorialManagerAfterStorageBarrier()" in app_src
    assert "waitForStorageLocationStartupBarrierInternal()" in app_src
    assert "window.__universalTutorialManagerInitialized = true;" in app_src
