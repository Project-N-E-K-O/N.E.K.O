"""Static and Node-behavioral contracts for Wave 0 PR 3B misplaced bus extraction."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from main_routers import pages_router
from tests.node_harness import run_node_script

ROOT = Path(__file__).resolve().parents[2]
CHAT_MIRROR_PATH = ROOT / "static" / "app" / "cross-window-chat-mirror.js"
MUSIC_UI_PATH = ROOT / "static" / "jukebox" / "music_ui.js"
SUBTITLE_PATH = ROOT / "static" / "subtitle" / "subtitle.js"
APP_JS_PATH = ROOT / "static" / "app" / "app.js"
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


def test_chat_mirror_bus_extracted_out_of_music_ui_and_registered() -> None:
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

    # Both templates load cross-window-chat-mirror.js before music_ui.js with static_asset_version.
    mirror_tag = '<script src="/static/app/cross-window-chat-mirror.js?v={{ static_asset_version }}"></script>'
    music_tag = '<script src="/static/jukebox/music_ui.js?v={{ static_asset_version }}"></script>'
    for template_path in (INDEX_TEMPLATE_PATH, CHAT_TEMPLATE_PATH):
        tpl = template_path.read_text(encoding="utf-8")
        assert mirror_tag in tpl, template_path
        assert music_tag in tpl, template_path
        assert tpl.index(mirror_tag) < tpl.index(music_tag), template_path

    # pages_router.py includes cross-window-chat-mirror.js in both explicit and template-collected version paths.
    resolved_mirror = CHAT_MIRROR_PATH.resolve()
    assert resolved_mirror in {p.resolve() for p in pages_router._YUI_GUIDE_ASSET_VERSION_PATHS}
    assert resolved_mirror in {p.resolve() for p in pages_router._TEMPLATE_STATIC_ASSET_VERSION_PATHS}


def test_home_tutorial_fallback_init_moved_from_subtitle_to_app() -> None:
    subtitle_src = SUBTITLE_PATH.read_text(encoding="utf-8")
    app_src = APP_JS_PATH.read_text(encoding="utf-8")

    assert "initUniversalTutorialManager" not in subtitle_src
    assert "__universalTutorialManagerInitialized" not in subtitle_src

    assert "function initUniversalTutorialManagerAfterStorageBarrier()" in app_src
    assert "waitForStorageLocationStartupBarrierInternal()" in app_src
    assert "window.__universalTutorialManagerInitialized = true;" in app_src
