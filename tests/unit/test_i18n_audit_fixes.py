"""Regression tests for i18n audit fixes (missing keys, hardcoded UI/aria, and notice copy boundary)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from main_logic.core import notices as core_notices

ROOT = Path(__file__).resolve().parents[2]
STATIC_LOCALES_DIR = ROOT / "static" / "locales"
PLUGIN_MANAGER_LOCALES_DIR = ROOT / "frontend" / "plugin-manager" / "src" / "i18n" / "locales"

STATIC_LOCALE_FILES = ("en.json", "es.json", "ja.json", "ko.json", "pt.json", "ru.json", "zh-CN.json", "zh-TW.json")
PLUGIN_MANAGER_LOCALE_FILES = ("en-US.ts", "es.ts", "ja.ts", "ko.ts", "pt.ts", "ru.ts", "zh-CN.ts", "zh-TW.ts")


def _lookup_nested(data: dict, dotted_key: str):
    cur = data
    for part in dotted_key.split("."):
        assert isinstance(cur, dict) and part in cur, f"Missing key {dotted_key!r} at segment {part!r}"
        cur = cur[part]
    return cur


def test_voice_migration_notice_emits_stable_code_and_english_fallback_only():
    """Backend voice migration notice must not inline bilingual or Chinese UI copy."""
    core_notices._notified_legacy_voices.clear()
    _, cursor_before = core_notices.peek_prominent_notices()
    if cursor_before:
        core_notices.drain_prominent_notices(cursor_before)

    try:
        core_notices.enqueue_voice_migration_notice(["Lan"])
        queued, cursor = core_notices.peek_prominent_notices()
        assert len(queued) == 1
        item = queued[0]
        assert item["code"] == "notice.voiceMigration.legacyDetected"
        assert "message_en" not in item
        assert isinstance(item["message"], str) and item["message"]
        assert not re.search(r"[\u4e00-\u9fff]", item["message"])
        assert item["details"] == {"voices": ["Lan"]}
    finally:
        _, cur = core_notices.peek_prominent_notices()
        if cur:
            core_notices.drain_prominent_notices(cur)
        core_notices._notified_legacy_voices.clear()

    for filename in STATIC_LOCALE_FILES:
        data = json.loads((STATIC_LOCALES_DIR / filename).read_text(encoding="utf-8"))
        val = _lookup_nested(data, "notice.voiceMigration.legacyDetected")
        assert isinstance(val, str) and val.strip()


def test_toast_template_resolves_prominent_notice_code_via_i18n():
    """Standalone Electron toast window must translate notice.code through translateText."""
    source = (ROOT / "templates" / "toast.html").read_text(encoding="utf-8")
    prominent_section = source.split("function renderProminentNotice(", 1)[1].split("function showProminentNotice(", 1)[0]
    assert "notice.code" in prominent_section
    assert "translateText(notice.code, fallbackText)" in prominent_section


def test_main_frontend_audited_keys_and_templates_are_localized():
    """Audited templates must declare data-i18n-* markers and all referenced keys must exist in 8 locales."""
    required_keys = [
        "live2d.pngtuber",
        "cardExport.lockRatio",
        "voice.voiceSource",
        "voice.cloneMethod",
        "badminton.audio.controls",
        "voiceIdentity.step1Aria",
        "voiceIdentity.step2Aria",
        "voiceIdentity.step3Aria",
        "voiceIdentity.step4Aria",
        "emoteMaker.previewTitle",
        "emoteMaker.canvasToolsAria",
        "emoteMaker.previewCanvasAria",
        "emoteMaker.animatedPreviewCanvasAria",
        "emoteMaker.zoomOut",
        "emoteMaker.zoomIn",
        "emoteMaker.newGroupHelpAria",
        "soccer.debugControls.moodRow",
        "soccer.debugControls.difficultyRow",
        "soccer.debugControls.controlRow",
    ]
    for filename in STATIC_LOCALE_FILES:
        data = json.loads((STATIC_LOCALES_DIR / filename).read_text(encoding="utf-8"))
        for key in required_keys:
            val = _lookup_nested(data, key)
            assert isinstance(val, str) and val.strip(), f"{filename} has empty value for {key}"

    template_assertions = {
        "templates/emote_maker.html": [
            'data-i18n-aria="emoteMaker.previewTitle"',
            'class="workspace-tools" role="group" data-i18n-aria="emoteMaker.canvasToolsAria"',
            'data-i18n-aria="emoteMaker.previewCanvasAria"',
            'data-i18n-aria="emoteMaker.animatedPreviewCanvasAria"',
            'data-i18n-aria="emoteMaker.zoomOut"',
            'data-i18n-aria="emoteMaker.zoomIn"',
            'data-i18n-aria="emoteMaker.newGroupHelpAria"',
        ],
        "templates/card_maker.html": [
            'id="sticker-lock-ratio" class="lock-ratio-btn active" data-i18n-title="cardExport.lockRatio"',
        ],
        "templates/voice_clone.html": [
            'data-i18n-aria="voice.voiceSource"',
            'data-i18n-aria="voice.cloneMethod"',
        ],
        "templates/voice_identity.html": [
            'data-step="1" data-i18n-aria="voiceIdentity.step1Aria"',
            'data-step="2" data-i18n-aria="voiceIdentity.step2Aria"',
            'data-step="3" data-i18n-aria="voiceIdentity.step3Aria"',
            'data-step="4" data-i18n-aria="voiceIdentity.step4Aria"',
        ],
        "templates/badminton_demo.html": [
            'id="game-audio-controls" role="group" data-i18n-aria="badminton.audio.controls"',
        ],
        "templates/soccer_demo.html": [
            'class="mood-debug-row" role="group" data-i18n-aria="soccer.debugControls.moodRow"',
            'class="mood-debug-row" role="group" data-i18n-aria="soccer.debugControls.difficultyRow"',
            'class="mood-debug-row" role="group" data-i18n-aria="soccer.debugControls.controlRow"',
            '<script src="/static/i18n-i18next.js?v={{ static_asset_version }}"></script>',
        ],
        "templates/live2d_parameter_editor.html": [
            'src="/static/icons/reminder_icon.png?v=1" alt="" aria-hidden="true"',
        ],
    }
    for rel_path, needles in template_assertions.items():
        text = (ROOT / rel_path).read_text(encoding="utf-8")
        for needle in needles:
            assert needle in text, f"Expected {needle!r} in {rel_path}"


def test_plugin_manager_audited_keys_and_dead_file_cleanup():
    """Plugin manager fixes must keep all 8 locales populated and drop hardcoded crash copy."""
    board_src = (
        ROOT / "frontend" / "plugin-manager" / "src" / "components" / "power" / "home" / "FamiliarBoard.vue"
    ).read_text(encoding="utf-8")
    assert "power.roles.advice.messenger" in board_src
    assert "power.roleModels.advice.messenger" not in board_src

    tsx_src = (
        ROOT / "frontend" / "plugin-manager" / "src" / "components" / "plugin" / "hosted" / "tsxRuntime.ts"
    ).read_text(encoding="utf-8")
    for literal in ("插件界面渲染失败", "重新渲染", "复制错误", "查看日志"):
        assert literal not in tsx_src

    assert not (
        ROOT / "frontend" / "plugin-manager" / "src" / "components" / "plugin" / "packageResultDisplay.ts"
    ).exists()

    expected_tokens = (
        "renderFailed:",
        "rerender:",
        "copyError:",
        "openLogs:",
        "argsJson:",
        "invalidJsonArgs:",
        "loadFailed:",
        "memoryMb:",
        "updatedAt:",
    )
    for filename in PLUGIN_MANAGER_LOCALE_FILES:
        src = (PLUGIN_MANAGER_LOCALES_DIR / filename).read_text(encoding="utf-8")
        for token in expected_tokens:
            assert token in src, f"{filename} missing {token}"
