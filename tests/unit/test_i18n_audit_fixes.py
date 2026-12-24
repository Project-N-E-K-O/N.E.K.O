"""Regression tests for i18n audit fixes (missing keys, hardcoded UI/aria, and notice copy boundary)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import Environment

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


def _tokenize_ts_object_source(source: str) -> list[tuple[str, str]]:
    """Tokenize a TypeScript locale module cleanly without regex brace-matching."""
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(source)
    single_char_tokens = {
        "{": "LBRACE",
        "}": "RBRACE",
        "[": "LBRACKET",
        "]": "RBRACKET",
        ":": "COLON",
        ",": "COMMA",
        "+": "PLUS",
        ".": "DOT",
    }
    while i < n:
        ch = source[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            nl = source.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
            end = source.find("*/", i + 2)
            assert end != -1, "Unterminated block comment in TS locale file"
            i = end + 2
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            chars: list[str] = []
            while i < n and source[i] != quote:
                if source[i] == "\\":
                    i += 1
                    assert i < n, "Unterminated escape in TS string literal"
                    esc = source[i]
                    chars.append({"n": "\n", "r": "\r", "t": "\t"}.get(esc, esc))
                    i += 1
                else:
                    chars.append(source[i])
                    i += 1
            assert i < n and source[i] == quote, "Unterminated string literal in TS locale file"
            i += 1
            tokens.append(("STRING", "".join(chars)))
            continue
        if ch in single_char_tokens:
            tokens.append((single_char_tokens[ch], ch))
            i += 1
            continue
        if ch.isalpha() or ch in ("_", "$"):
            start = i
            i += 1
            while i < n and (source[i].isalnum() or source[i] in ("_", "$")):
                i += 1
            tokens.append(("IDENT", source[start:i]))
            continue
        if ch.isdigit():
            start = i
            i += 1
            while i < n and (source[i].isdigit() or source[i] == "."):
                i += 1
            tokens.append(("NUMBER", source[start:i]))
            continue
        tokens.append(("OTHER", ch))
        i += 1
    return tokens


@dataclass(frozen=True)
class _TsIdentifierRef:
    """Sentinel representing an unresolved identifier or member-access reference in TS."""

    name: str


def _parse_ts_default_export_object(source: str) -> dict[str, object]:
    """Parse the `export default { ... }` object literal of a TS locale pack into nested dicts."""
    tokens = _tokenize_ts_object_source(source)
    pos = -1
    for idx in range(len(tokens) - 2):
        if (
            tokens[idx] == ("IDENT", "export")
            and tokens[idx + 1] == ("IDENT", "default")
            and tokens[idx + 2][0] == "LBRACE"
        ):
            pos = idx + 2
            break
    assert pos != -1, "Could not locate `export default { ... }` in TS locale file"

    def parse_object(cursor: int) -> tuple[dict[str, object], int]:
        assert tokens[cursor][0] == "LBRACE", f"Expected '{{' at token {cursor}, got {tokens[cursor]}"
        cursor += 1
        result: dict[str, object] = {}
        while cursor < len(tokens) and tokens[cursor][0] != "RBRACE":
            key_kind, key_val = tokens[cursor]
            assert key_kind in ("IDENT", "STRING", "NUMBER"), (
                f"Expected object key at token {cursor}, got {tokens[cursor]}"
            )
            cursor += 1
            assert cursor < len(tokens) and tokens[cursor][0] == "COLON", (
                f"Expected ':' after key {key_val!r} at token {cursor}, got {tokens[cursor] if cursor < len(tokens) else None}"
            )
            cursor += 1
            val, cursor = parse_value(cursor)
            result[key_val] = val
            if cursor < len(tokens) and tokens[cursor][0] == "COMMA":
                cursor += 1
        assert cursor < len(tokens) and tokens[cursor][0] == "RBRACE", "Unterminated object literal in TS locale file"
        return result, cursor + 1

    def parse_array(cursor: int) -> tuple[list[object], int]:
        cursor += 1
        items: list[object] = []
        while cursor < len(tokens) and tokens[cursor][0] != "RBRACKET":
            val, cursor = parse_value(cursor)
            items.append(val)
            if cursor < len(tokens) and tokens[cursor][0] == "COMMA":
                cursor += 1
        assert cursor < len(tokens) and tokens[cursor][0] == "RBRACKET", "Unterminated array literal in TS locale file"
        return items, cursor + 1

    def parse_value(cursor: int) -> tuple[object, int]:
        kind, val = tokens[cursor]
        if kind == "LBRACE":
            return parse_object(cursor)
        if kind == "LBRACKET":
            return parse_array(cursor)
        if kind == "STRING":
            parts = [val]
            cursor += 1
            while cursor + 1 < len(tokens) and tokens[cursor][0] == "PLUS" and tokens[cursor + 1][0] == "STRING":
                parts.append(tokens[cursor + 1][1])
                cursor += 2
            return "".join(parts), cursor
        if kind == "NUMBER":
            return (float(val) if "." in val else int(val)), cursor + 1
        if kind == "IDENT":
            expr = [val]
            cursor += 1
            while cursor + 1 < len(tokens) and tokens[cursor][0] == "DOT" and tokens[cursor + 1][0] == "IDENT":
                expr.append(tokens[cursor + 1][1])
                cursor += 2
            if len(expr) == 1:
                if val == "true":
                    return True, cursor
                if val == "false":
                    return False, cursor
                if val in ("null", "undefined"):
                    return None, cursor
            return _TsIdentifierRef(".".join(expr)), cursor
        raise AssertionError(f"Unexpected value token at {cursor}: {tokens[cursor]}")

    parsed, _ = parse_object(pos)
    return parsed


def test_ts_locale_parser_preserves_non_string_types():
    """TS locale parser must keep numbers, booleans, nullish literals, and identifier refs non-str."""
    parsed = _parse_ts_default_export_object(
        """
        export default {
          strVal: 'hello',
          concatVal: 'foo' + 'bar',
          intVal: 123,
          floatVal: 3.14,
          boolTrue: true,
          boolFalse: false,
          nullVal: null,
          undefVal: undefined,
          refVal: importedMessages,
          memberVal: importedMessages.sub,
        }
        """
    )
    assert parsed["strVal"] == "hello"
    assert parsed["concatVal"] == "foobar"
    assert parsed["intVal"] == 123 and not isinstance(parsed["intVal"], str)
    assert parsed["floatVal"] == 3.14 and not isinstance(parsed["floatVal"], str)
    assert parsed["boolTrue"] is True and not isinstance(parsed["boolTrue"], str)
    assert parsed["boolFalse"] is False and not isinstance(parsed["boolFalse"], str)
    assert parsed["nullVal"] is None
    assert parsed["undefVal"] is None
    assert parsed["refVal"] == _TsIdentifierRef("importedMessages")
    assert not isinstance(parsed["refVal"], str)
    assert parsed["memberVal"] == _TsIdentifierRef("importedMessages.sub")
    assert not isinstance(parsed["memberVal"], str)


def test_voice_migration_notice_emits_stable_code_and_english_fallback_only(monkeypatch):
    """Backend voice migration notice must not inline bilingual or Chinese UI copy."""
    monkeypatch.setattr(core_notices, "_notified_legacy_voices", set())
    monkeypatch.setattr(core_notices, "_prominent_notice_queue", [])
    monkeypatch.setattr(core_notices, "_prominent_notice_seq", 0)

    core_notices.enqueue_voice_migration_notice(["Lan"])
    queued, cursor = core_notices.peek_prominent_notices()
    assert cursor == 1
    assert len(queued) == 1
    item = queued[0]
    assert item["code"] == "notice.voiceMigration.legacyDetected"
    assert "message_en" not in item
    assert isinstance(item["message"], str) and item["message"]
    assert not re.search(r"[\u4e00-\u9fff]", item["message"])
    assert item["details"] == {"voices": ["Lan"]}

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


def test_main_window_prominent_notice_uses_single_fallback():
    """Main window _renderProminentNotice must use a single fallback instead of bilingual branching."""
    from tests.static_app_parts import read_path_or_parts

    source = read_path_or_parts(ROOT / "static" / "app" / "app-ui" / "bootstrap-goodbye-and-toasts.js")
    render_section = source.split("function _renderProminentNotice(", 1)[1].split("const isChangelogNotice =", 1)[0]
    assert "_isUserRegionChina" not in render_section
    assert "_isChinese" not in render_section
    assert "safeT(notice.code, fallbackText)" in render_section
    assert "notice.message || notice.message_en" in render_section


@pytest.mark.parametrize(
    "template_name",
    [
        "soccer_demo.html",
        "toast.html",
        "card_maker.html",
        "live2d_parameter_editor.html",
    ],
)
def test_audited_templates_version_i18n_bootstrap_script(template_name: str):
    """Audited templates must append static_asset_version to /static/i18n-i18next.js."""
    template = Environment().from_string((ROOT / "templates" / template_name).read_text(encoding="utf-8"))
    urls = []
    for version in ("before-i18n-update", "after-i18n-update"):
        rendered = template.render(
            request=SimpleNamespace(query_params={}),
            static_asset_version=version,
            vrm_defaults={},
        )
        scripts = re.findall(r'<script\b[^>]*\bsrc="([^"]+)"', rendered)
        bootstrap_urls = [url for url in scripts if url.startswith("/static/i18n-i18next.js")]
        assert bootstrap_urls == [f"/static/i18n-i18next.js?v={version}"]
        urls.extend(bootstrap_urls)
    assert urls[0] != urls[1]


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
            'id="sticker-lock-ratio" class="lock-ratio-btn nk-btn nk-btn--tonal nk-btn--sm active" aria-pressed="true" data-i18n-title="cardExport.lockRatio"',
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
            'class="nk-status-dot nk-status-dot--primary l2d-status-dot" aria-hidden="true"',
        ],
    }
    for rel_path, needles in template_assertions.items():
        text = (ROOT / rel_path).read_text(encoding="utf-8")
        for needle in needles:
            assert needle in text, f"Expected {needle!r} in {rel_path}"
    live2d_editor_html = (ROOT / "templates/live2d_parameter_editor.html").read_text(encoding="utf-8")
    assert 'alt="提示"' not in live2d_editor_html


def test_plugin_manager_audited_keys_and_dead_file_cleanup():
    """Plugin manager fixes must keep all 8 locales populated by exact dotted path and drop hardcoded crash copy."""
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

    expected_keys = (
        "plugins.hostedUi.renderFailed",
        "plugins.hostedUi.rerender",
        "plugins.hostedUi.copyError",
        "plugins.hostedUi.openLogs",
        "plugins.argsJson",
        "plugins.invalidJsonArgs",
        "plugins.loadFailed",
        "metrics.memoryMb",
        "metrics.updatedAt",
    )
    for filename in PLUGIN_MANAGER_LOCALE_FILES:
        parsed = _parse_ts_default_export_object(
            (PLUGIN_MANAGER_LOCALES_DIR / filename).read_text(encoding="utf-8")
        )
        for dotted_key in expected_keys:
            val = _lookup_nested(parsed, dotted_key)
            assert isinstance(val, str) and val.strip(), f"{filename} has empty or non-string value for {dotted_key}"

