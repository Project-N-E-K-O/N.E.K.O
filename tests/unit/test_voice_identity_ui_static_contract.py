from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from tests.node_harness import run_node_script


ROOT = Path(__file__).resolve().parents[2]
LOCALES = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")

pytestmark = pytest.mark.frontend_contract


def _contrast_ratio(foreground: str, background: str) -> float:
    def luminance(color: str) -> float:
        channels = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
        linear = [
            channel / 12.92
            if channel <= 0.04045
            else ((channel + 0.055) / 1.055) ** 2.4
            for channel in channels
        ]
        return sum(
            coefficient * channel
            for coefficient, channel in zip(
                (0.2126, 0.7152, 0.0722), linear, strict=True
            )
        )

    lighter, darker = sorted(
        (luminance(foreground), luminance(background)), reverse=True
    )
    return (lighter + 0.05) / (darker + 0.05)


def _literal_string_set(source: str, assignment_name: str) -> set[str]:
    for node in ast.parse(source).body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == assignment_name
            for target in node.targets
        ):
            continue
        if not isinstance(node.value, ast.Set):
            raise AssertionError(f"{assignment_name} must remain a set literal")
        return {
            element.value
            for element in node.value.elts
            if isinstance(element, ast.Constant) and isinstance(element.value, str)
        }
    raise AssertionError(f"{assignment_name} not found")


def test_voice_identity_page_is_routed_and_available_in_settings_window() -> None:
    pages = (ROOT / "main_routers/pages_router.py").read_text(encoding="utf-8")
    server = (ROOT / "app/main_server/__init__.py").read_text(encoding="utf-8")
    popup = (ROOT / "static/avatar/avatar-ui-popup.js").read_text(encoding="utf-8")

    assert '@router.get("/voice_identity", response_class=HTMLResponse)' in pages
    assert '"templates/voice_identity.html"' in pages
    assert "/voice_identity" in _literal_string_set(
        server, "_MAIN_LIMITED_MODE_ALLOWED_PAGE_PATHS"
    )
    assert "finalUrl.startsWith('/voice_identity')" in popup
    assert "windowName = 'neko_voice_identity'" in popup
    assert "icon: '/static/icons/voice_clone_icon.png'" in popup
    assert (ROOT / "static/icons/voice_clone_icon.png").is_file()
    assert "menuItem.setAttribute('role', 'button')" in popup
    assert "menuItem.tabIndex = 0" in popup
    assert "menuItem.addEventListener('keydown'" in popup
    assert "e.key !== 'Enter' && e.key !== ' '" in popup
    assert 'static/js/voice_identity.js' in pages
    assert 'static/css/voice_identity.css' in pages

    api_index = popup.index("id: 'api-keys'")
    identity_index = popup.index("id: 'voice-identity'")
    memory_index = popup.index("id: 'memory'")
    assert api_index < identity_index < memory_index


def test_settings_menu_hides_voice_identity_only_when_off_without_cleanup() -> None:
    popup = (ROOT / "static/avatar/avatar-ui-popup.js").read_text(encoding="utf-8")
    helper = popup[
        popup.index("function hideAvatarVoiceIdentityEntryWhenDisabled") : popup.index(
            "function clearAvatarSidePanelHoverState"
        )
    ]
    menu_items = popup[
        popup.index("ManagerProto._createSettingsMenuItems = function") : popup.index(
            "ManagerProto.renderScreenSourceList = async function"
        )
    ]

    assert "fetch('/api/voice-identity/status'" in helper
    assert "status.runtime_mode === 'off'" in helper
    # Stored biometric data must stay reachable for disable/delete cleanup.
    assert "status.has_profile !== true" in helper
    assert "status.requested_enabled !== true" in helper
    assert "menuItem.style.display = 'none'" in helper
    assert ".catch(() => { })" in helper
    assert "if (item.id === 'voice-identity')" in menu_items
    assert "hideAvatarVoiceIdentityEntryWhenDisabled(menuItem)" in menu_items


def test_settings_menu_icons_are_decorative_for_button_names() -> None:
    popup = (ROOT / "static/avatar/avatar-ui-popup.js").read_text(encoding="utf-8")
    menu_item = popup[
        popup.index("ManagerProto._createMenuItem = function") : popup.index(
            "ManagerProto._createSettingsMenuItems = function"
        )
    ]

    assert "iconImg.alt = '';" in menu_item
    assert "iconImg.setAttribute('aria-hidden', 'true')" in menu_item
    assert "iconImg.alt = item.label;" not in menu_item
    assert "menuItem.querySelector('img').alt" not in menu_item


def test_voice_identity_header_keeps_title_bounded() -> None:
    stylesheet = (ROOT / "static/css/voice_identity.css").read_text(encoding="utf-8")
    title = re.search(r"\.voice-identity-header h2\s*\{([^}]*)\}", stylesheet)
    assert title is not None
    assert "min-width: 0" in title.group(1)
    assert "overflow-x: clip" in title.group(1)
    assert "overflow-y: visible" in title.group(1)
    assert "text-overflow: ellipsis" in title.group(1)
    assert "white-space: nowrap" in title.group(1)


def test_voice_identity_template_is_a_four_segment_enrollment_flow() -> None:
    template = (ROOT / "templates/voice_identity.html").read_text(encoding="utf-8")
    stylesheet = (ROOT / "static/css/voice_identity.css").read_text(encoding="utf-8")
    neko_ui_css = (ROOT / "static/css/neko-ui.css").read_text(encoding="utf-8")

    light_theme = re.search(
        r':root,\s*\[data-theme="light"\]\s*\{(?P<body>.*?)\n\}',
        neko_ui_css,
        re.DOTALL,
    )
    dark_theme = re.search(
        r'\[data-theme="dark"\]\s*\{(?P<body>.*?)\n\}',
        neko_ui_css,
        re.DOTALL,
    )
    assert light_theme is not None
    assert dark_theme is not None

    def css_color(theme: re.Match[str], name: str) -> str:
        match = re.search(
            rf"--{name}:\s*(#[0-9a-fA-F]{{6}})", theme.group("body")
        )
        assert match is not None
        return match.group(1)

    assert '<title data-i18n="voiceIdentity.pageTitle">Owner 声纹</title>' in template
    assert 'class="voice-identity-shell container"' in template
    assert 'class="voice-identity-header container-header page-title-bar nk-page-header"' in template
    assert 'class="container-content"' in template
    assert 'data-neko-window-control="pin"' in template
    assert 'id="voice-identity-start"' in template
    assert 'id="voice-identity-finish"' in template
    assert 'data-i18n="voiceIdentity.finish"' in template
    assert 'id="voice-identity-next"' in template
    assert 'data-i18n="voiceIdentity.nextSegment"' in template
    assert 'id="voice-identity-progress"' in template
    assert 'aria-labelledby="voice-identity-step-title"' in template
    assert 'id="voice-identity-step-title" tabindex="-1"' in template
    assert 'id="voice-identity-prompt"' in template
    assert 'id="voice-identity-result"' in template
    assert 'id="voice-identity-result-title"' in template
    assert 'id="voice-identity-match-percent"' in template
    assert 'id="voice-identity-score-help"' not in template
    assert 'id="voice-identity-result-status"' in template
    assert 'id="voice-identity-result-next"' in template
    assert 'id="voice-identity-result-close"' in template
    assert 'id="voice-identity-result-done"' in template
    assert 'id="voice-identity-eyebrow"' in template
    assert 'id="voice-identity-rule-note"' in template
    assert 'id="voice-identity-actions"' in template
    assert 'role="status" aria-live="polite" aria-atomic="true"></blockquote>' in template
    assert 'id="voice-identity-voice-state"' in template
    assert 'id="voice-identity-start-label">开始录制第 1 段</span>' in template
    assert '点击「开始录制第 1 段」' in template
    assert 'id="voice-identity-capture-status" hidden' in template
    assert 'id="voice-identity-profile-controls"' in template
    assert 'id="voice-identity-filter-controls"' in template
    assert 'id="voice-identity-profile-manage"' in template
    assert 'id="voice-identity-profile-actions"' in template
    assert 'aria-labelledby="voice-filter-title"' in template
    assert 'aria-describedby="voice-filter-help"' in template
    assert 'role="status" aria-live="polite" aria-atomic="true"' in template
    assert "segment-progress" in template
    assert template.count('data-step="') == 4
    assert "voice-identity-record" not in template
    assert "embedding" not in template.lower()
    assert "verification-score" in template

    assert "/static/css/neko-ui.css" in template
    assert "/static/css/neko-page.css" in template
    switch_focus_match = re.search(
        r"\.switch\s+input:focus-visible\s*\+\s*\.switch-track\s*\{([^}]*)\}",
        stylesheet,
        re.DOTALL,
    )
    assert switch_focus_match is not None
    assert "outline: 2px solid var(--nk-primary-ink-base)" in switch_focus_match.group(1)
    def composite_rgba_on_hex(rgba_match: re.Match[str], base_hex: str) -> str:
        r, g, b = (int(rgba_match.group(i)) for i in (1, 2, 3))
        alpha = float(rgba_match.group(4))
        br, bg, bb = (int(base_hex[i : i + 2], 16) for i in (1, 3, 5))
        cr = round(r * alpha + br * (1.0 - alpha))
        cg = round(g * alpha + bg * (1.0 - alpha))
        cb = round(b * alpha + bb * (1.0 - alpha))
        return f"#{cr:02x}{cg:02x}{cb:02x}"

    for theme, step_token in (
        (light_theme, "nk-ink"),
        (dark_theme, "nk-primary-ink-base"),
    ):
        assert _contrast_ratio(
            css_color(theme, "nk-ink"),
            css_color(theme, "nk-surface-solid"),
        ) >= 4.5
        assert _contrast_ratio(
            css_color(theme, "nk-ink-2"),
            css_color(theme, "nk-surface-solid"),
        ) >= 4.5
        assert _contrast_ratio(
            css_color(theme, "nk-primary-ink-base"),
            css_color(theme, "nk-surface-solid"),
        ) >= 4.5
        assert _contrast_ratio(
            css_color(theme, "nk-ok"),
            css_color(theme, "nk-surface-solid"),
        ) >= 4.5
        soft_match = re.search(
            r"--nk-primary-soft:\s*rgb\(\s*(\d+)\s+(\d+)\s+(\d+)\s*/\s*([0-9.]+)\s*\)",
            theme.group("body"),
        )
        assert soft_match is not None
        step_bg = composite_rgba_on_hex(soft_match, css_color(theme, "nk-surface-solid"))
        assert _contrast_ratio(css_color(theme, step_token), step_bg) >= 4.5
    assert re.search(
        r"\.resource-progress-step\s*\{[^}]*background:\s*var\(--nk-primary-soft\)[^}]*color:\s*var\(--nk-ink\)",
        stylesheet,
        re.DOTALL,
    )
    assert re.search(
        r'\[data-theme="dark"\]\s+\.resource-progress-step\s*\{[^}]*color:\s*var\(--nk-primary-ink-base\)',
        stylesheet,
        re.DOTALL,
    )
    assert re.search(
        r"\.primary-button\s*\{[^}]*color:\s*var\(--nk-on-lit\)[^}]*background:\s*var\(--nk-lit\)",
        stylesheet,
        re.DOTALL,
    )
    assert re.search(
        r"\.segment-progress\s+span\.active,\s*\.segment-progress\s+span\.current\s*\{[^}]*color:\s*var\(--nk-on-lit\)[^}]*background:\s*var\(--nk-lit\)",
        stylesheet,
        re.DOTALL,
    )
    assert re.search(
        r"\.voice-activity-state\s*\{[^}]*color:\s*var\(--nk-ink-2\)",
        stylesheet,
        re.DOTALL,
    )
    assert re.search(
        r"\.capture-status\.voice-detected\s+\.voice-activity-state\s*\{[^}]*color:\s*var\(--nk-ok\)",
        stylesheet,
        re.DOTALL,
    )
    assert re.search(
        r"\.capture-status\s*\{[^}]*background:\s*var\(--nk-surface-2\)",
        stylesheet,
        re.DOTALL,
    )
    assert re.search(
        r"\.voice-identity-header\s*\{[^}]*padding:\s*13px 24px 12px",
        stylesheet,
        re.DOTALL,
    )
    assert "/static/js/voice_identity.js" in template
    assert "/static/css/voice_identity.css" in template


def test_voice_identity_enrollment_focus_target_is_programmatically_focusable() -> None:
    template = (ROOT / "templates/voice_identity.html").read_text(encoding="utf-8")
    stylesheet = (ROOT / "static/css/voice_identity.css").read_text(encoding="utf-8")

    assert 'id="voice-identity-step-title" tabindex="-1"' in template
    assert "#voice-identity-step-title:focus-visible" in stylesheet


def test_browser_capture_is_one_click_audio_worklet_pcm16_and_cancels_on_close() -> None:
    script = (ROOT / "static/js/voice_identity.js").read_text(encoding="utf-8")
    processor = (ROOT / "static/audio-processor.js").read_text(encoding="utf-8")

    for contract in (
        "navigator.mediaDevices.getUserMedia",
        "AudioContext",
        "AudioWorkletNode",
        "audioWorklet.addModule(",
        "AUDIO_PROCESSOR_CACHE_VERSION",
        "Int16Array",
        "TARGET_SAMPLE_RATE = 48000",
        "REFERENCE_RECORDING_MS = 3000",
        "VERIFICATION_RECORDING_MS = 5000",
        "capturePcm16(recordingDurationMs)",
        "API_ROOT = '/api/voice-identity'",
        "'/enrollment/start'",
        "'/enrollment/segment'",
        "'/enrollment/cancel'",
        "'/profile'",
        "'/filter'",
        "X-Voice-Identity-Enrollment",
        "X-Voice-Identity-Profile",
        "audio/pcm;format=pcm_s16le;rate=48000;channels=1",
        "X-Voice-Audio-Contract",
        "X-CSRF-Token",
        "window.nekoBeforeWindowClose",
        "pagehide",
        "keepalive: true",
    ):
        assert contract in script

    assert "maxRecordingMs + CAPTURE_TIMEOUT_GRACE_MS" in script
    assert "processor.port.postMessage({ type: 'flush' })" in script
    assert "processor.port.postMessage({ type: 'shutdown' })" in script
    assert "typeof processor.port.close === 'function'" in script
    assert "activeRecordingBody" in script
    assert "startAbort" in script
    assert "flush_complete" in script
    assert "capturedSamples <= 0" in script
    assert "state.profileId || createProfileId()" in script
    assert "['has_profile', 'profile_available', 'available']" in script
    assert "const replacementConfirmed = segmentRequestPending" in script
    assert "state.profileRevision !== profileRevisionBefore" in script
    assert "MediaRecorder" not in script
    assert "createScriptProcessor" not in script
    assert "'/enrollment/verify'" not in script
    assert "'/enrollment/commit'" not in script
    assert "readingPrompt${index}" in script
    assert "ready_to_commit" not in script
    assert "embedding" not in script.lower()
    assert "completionResult" in script
    assert "enrollmentVerification" in script
    assert "window.addEventListener('localechange', render)" in script
    assert "reconcileStatus({ timeoutMs: CANCEL_STATUS_TIMEOUT_MS })" in script
    assert "needsLowPass = this.targetSampleRate < this.originalSampleRate" in processor
    assert "createLowPassFilter()" in processor
    assert "applyLowPassFilter(audioData)" in processor
    assert "const sourceData = this.applyLowPassFilter(audioData)" in processor
    assert "Array.from(" not in processor
    assert ".concat(" not in processor
    assert "resampleInputSize" not in processor
    assert "resampleBufferIndex" not in processor
    assert "extended.slice" not in processor
    assert "audioData[audioData.length - 1]" not in processor


def test_voice_identity_lowpass_is_causal_across_worklet_blocks() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required for audio processor behavioural contract")
    script = textwrap.dedent(
        """
        const fs = require('fs');
        global.AudioWorkletProcessor = class {};
        global.registerProcessor = (_name, processorClass) => {
          global.AudioProcessor = processorClass;
        };
        eval(fs.readFileSync('static/audio-processor.js', 'utf8'));

        const processor = new global.AudioProcessor({
          processorOptions: {
            originalSampleRate: 48000,
            targetSampleRate: 16000,
          },
        });
        processor.lowPassTaps = new Float32Array([0, 0, 1]);
        processor.lowPassHistory = new Float32Array(2);
        processor.lowPassHistoryFilled = 0;

        const first = Array.from(
          processor.applyLowPassFilter(new Float32Array([1, 2]))
        );
        const second = Array.from(
          processor.applyLowPassFilter(new Float32Array([3, 4]))
        );

        if (JSON.stringify(first) !== JSON.stringify([0, 0])) {
          throw new Error(`first block used fabricated future samples: ${first}`);
        }
        if (JSON.stringify(second) !== JSON.stringify([1, 2])) {
          throw new Error(`second block did not consume prior history: ${second}`);
        }
        """
    )
    result: subprocess.CompletedProcess[str] = run_node_script(
        node,
        script,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_voice_identity_resampler_preserves_phase_across_worklet_blocks() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required for audio processor behavioural contract")
    script = textwrap.dedent(
        """
        const fs = require('fs');
        global.AudioWorkletProcessor = class {};
        global.registerProcessor = (_name, processorClass) => {
          global.AudioProcessor = processorClass;
        };
        eval(fs.readFileSync('static/audio-processor.js', 'utf8'));

        const processor = new global.AudioProcessor({
          processorOptions: {
            originalSampleRate: 44100,
            targetSampleRate: 16000,
          },
        });
        processor.applyLowPassFilter = (audioData) => audioData;

        const makeRamp = (start, length) => {
          const data = new Float32Array(length);
          for (let i = 0; i < length; i++) {
            data[i] = start + i;
          }
          return data;
        };

        const first = processor.resampleAudio(makeRamp(0, 1412));
        const second = processor.resampleAudio(makeRamp(1412, 1412));
        const expectedSecondFirst = 512 * 44100 / 16000;

        if (first.length !== 512) {
          throw new Error(`unexpected first block sample count: ${first.length}`);
        }
        if (second.length !== 513) {
          throw new Error(`unexpected second block sample count: ${second.length}`);
        }
        if (Math.abs(second[0] - expectedSecondFirst) > 0.0001) {
          throw new Error(
            `resampler restarted at ${second[0]} instead of ${expectedSecondFirst}`
          );
        }
        """
    )
    result: subprocess.CompletedProcess[str] = run_node_script(
        node,
        script,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_voice_identity_route_is_reserved_for_character_profiles() -> None:
    backend = (ROOT / "utils/character_name.py").read_text(encoding="utf-8")
    frontend = (
        ROOT / "static/js/character_card_manager/character-data-and-transfer.js"
    ).read_text(encoding="utf-8")
    backend_routes = backend.split("RESERVED_ROUTE_NAMES = frozenset({", 1)[1].split(
        "})", 1
    )[0]
    frontend_routes = frontend.split(
        "CHARACTER_PROFILE_RESERVED_ROUTE_NAMES = new Set([", 1
    )[1].split("]);", 1)[0]
    assert '"voice_identity"' in backend_routes
    assert "'voice_identity'" in frontend_routes


def test_all_locales_define_complete_voice_identity_copy() -> None:
    required = {
        "pageTitle",
        "title",
        "profileStatus",
        "localOnly",
        "privacyTitle",
        "privacyBody",
        "activeRecordingBody",
        "recordingRule",
        "setupGuideTitle",
        "setupGuideVoiceNotesTitle",
        "setupGuideDismiss",
        "setupGuideResources",
        "setupGuideInput",
        "setupGuideEnrollment",
        "enrollAndEnable",
        "recording",
        "cancel",
        "delete",
        "reenroll",
        "filterLabel",
        "filterHelp",
        "recordingSeconds",
        "saving",
        "profileReady",
        "profileSavedDisabled",
        "profileMissing",
        "reasonDisabled",
        "reasonModelUnavailable",
        "reasonProfileIncompatible",
        "reasonSecureStorageUnavailable",
        "reasonEnrollmentActive",
        "reasonRuntimeDegraded",
        "reasonUnsupportedAsrRoute",
        "featureDisabled",
        "enrollmentComplete",
        "microphoneDenied",
        "requestFailed",
        "deleteConfirm",
        "retryConnection",
        "verificationResultTitle",
        "verificationScoreLabel",
        "verificationSavedStatus",
        "profileManageToggle",
        "verificationNextStepEnabled",
        "verificationNextStepDisabled",
        "verificationNextStepPending",
        "verificationCloseWindow",
        "verificationManageSettings",
    }
    required_segment_keys = {
        "readingPrompt1",
        "readingPrompt2",
        "readingPrompt3",
        "readingPrompt4",
        "readingPromptLabel",
        "segmentProgress",
        "nextSegment",
        "retrySegment",
        "finish",
        "finishTooSoon",
        "voiceWaiting",
        "voiceDetected",
        "voiceQuiet",
        "errorSpeechTooShort",
        "errorSilence",
        "errorSevereClipping",
        "errorAudioTooLong",
        "errorIncompleteCapture",
        "errorVoiceSamplesInconsistent",
    }
    for locale in LOCALES:
        payload = json.loads(
            (ROOT / "static/locales" / f"{locale}.json").read_text(encoding="utf-8")
        )
        copy = payload["voiceIdentity"]
        assert copy["recordReference"].replace("{{index}}", "1") in copy["setupGuideEnrollment"], locale
        assert required <= set(copy)
        assert required_segment_keys <= set(copy)
        assert all(isinstance(copy[key], str) and copy[key].strip() for key in required)
        assert payload["settings"]["menu"]["voiceIdentity"]


def test_locale_bootstrap_declares_a_non_empty_locale_cache_key() -> None:
    # This checks only that voiceprint copy shipped after cache key 2026-08-07-credentials-console-guide,
    # a stable negative assertion. Keep it; never pin current value, forcing edits after unrelated
    # increments (as static/yui-guide-day1-systray-intro.test.cjs once did).
    # Generic version constraints (shape, no old-value reuse, ?v= at both load sites, increments on key-structure
    # changes) live in tests/unit/test_locale_cache_bust_contract.py.
    bootstrap = (ROOT / "static/i18n-i18next.js").read_text(encoding="utf-8")
    locale_version = re.search(r"const\s+LOCALE_VERSION\s*=\s*'([^']+)'", bootstrap)
    assert locale_version and locale_version.group(1).strip()
    assert locale_version.group(1) != "2026-08-07-credentials-console-guide"
