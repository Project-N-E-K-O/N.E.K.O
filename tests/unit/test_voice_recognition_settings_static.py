import json
import re
from pathlib import Path

from tests.static_app_parts import resolve_migrated_part_path


ROOT = Path(__file__).resolve().parents[2]
APP_STATE = ROOT / "static" / "app" / "app-state.js"
APP_SETTINGS = ROOT / "static" / "app" / "app-settings.js"
APP_AUDIO_CAPTURE = resolve_migrated_part_path(ROOT / "static" / "app" / "app-audio-capture.js")
AVATAR_MENU = ROOT / "static" / "avatar" / "avatar-ui-menu.js"
SETTINGS_STORE = ROOT / "static" / "app" / "app-settings-store.js"
ASR_RUNTIME = ROOT / "main_logic" / "core" / "asr_runtime.py"
LOCALE_DIR = ROOT / "static" / "locales"
LOCALES = ("en", "es", "ja", "ko", "pt", "ru", "zh-CN", "zh-TW")


def _settings_asr_card() -> str:
    """The voice recognition card of the settings window's Voice section."""
    menu = AVATAR_MENU.read_text(encoding="utf-8")
    return menu.split("// 独立语音识别：总开关是卡头", maxsplit=1)[1].split(
        "function buildAvatarSection(", maxsplit=1
    )[0]


def _store_key(name: str) -> str:
    """One key of the settings read/write layer: what reading and writing it does.

    The card only says which rows exist and when they can be clicked; what a write
    must do (bookkeeping during a call, saving) lives here, shared with any other
    place that changes the same setting.
    """
    store = SETTINGS_STORE.read_text(encoding="utf-8")
    body = store.split(f"\n        {name}: {{\n", maxsplit=1)[1]
    return body.split("\n        },\n", maxsplit=1)[0]


def test_new_profile_independent_asr_defaults_off_without_becoming_authoritative() -> None:
    state = APP_STATE.read_text(encoding="utf-8")

    assert "independentAsrEnabled: false" in state
    assert "coreApiSupportsIndependentAsr: null" in state
    assert "voiceInputResourceOptimizationEnabled: true" in state
    assert "settingsHydrated: false" in state
    assert "independentAsrAuthoritative: false" in state
    assert "voiceInputResourceOptimizationAuthoritative: false" in state


def test_voice_settings_preserve_explicit_false_during_boot_merge() -> None:
    settings = APP_SETTINGS.read_text(encoding="utf-8")

    assert "settings.independentAsrEnabled ?? false" in settings
    assert "settings.voiceInputResourceOptimizationEnabled ?? true" in settings
    assert "settings.independentAsrEnabled || true" not in settings
    assert "settings.voiceInputResourceOptimizationEnabled || true" not in settings


def test_reset_defaults_match_new_profile_voice_defaults() -> None:
    settings = APP_SETTINGS.read_text(encoding="utf-8")
    reset_defaults = settings.split(
        "function _defaultConversationSettingsForReset()",
        maxsplit=1,
    )[1].split("function _serverSettingsForMerge", maxsplit=1)[0]

    assert "independentAsrEnabled: false" in reset_defaults
    assert "voiceInputResourceOptimizationEnabled: true" in reset_defaults


def test_backend_defaults_missing_independent_asr_preference_off() -> None:
    runtime = ASR_RUNTIME.read_text(encoding="utf-8")

    assert 'settings.get("independentAsrEnabled", False)' in runtime


def test_resource_optimization_uses_only_the_canonical_shared_setting_key() -> None:
    settings = APP_SETTINGS.read_text(encoding="utf-8")

    assert "'voiceInputResourceOptimizationEnabled'" in settings
    assert (
        "voiceInputResourceOptimizationEnabled: "
        "S.voiceInputResourceOptimizationEnabled"
    ) in settings
    assert (
        "voiceInputResourceOptimizationEnabled: currentVoiceResourceOptimization"
    ) in settings
    assert "voice_input_resource_optimization_enabled" not in settings


def test_voice_recognition_lives_only_in_the_settings_window() -> None:
    """The voice panel no longer carries the row or its sub-window (it lives
    in the full settings only). The settings card takes over, and what a change
    to these settings must do stays in the capture module, shared with that card."""
    source = APP_AUDIO_CAPTURE.read_text(encoding="utf-8")
    card = _settings_asr_card()

    for removed in (
        "openVoiceRecognitionSubwindow",
        "'voice-recognition'",
        "neko-mic-voice-subwindow",
        "neko-voice-recognition-status",
        "asrActionRow",
        "updateVoiceRecognitionUi",
    ):
        assert removed not in source

    # Save locally first, then publish the server sync for start_session to await.
    assert "window.persistVoiceSettingChange = persistVoiceSettingChange;" in source
    assert "window.appSettings.saveSettings({ skipServerSync: true });" in source
    assert "S.pendingSettingsSyncPromise = syncPromise;" in source
    assert "window.markVoiceSettingsPending = markVoiceSettingsPending;" in source
    assert "window.settleVoiceSettingsPending = settleVoiceSettingsPending;" in source

    assert "titleKey: 'microphone.independentAsr'" in card
    # The card writes through the read/write layer; the layer does the bookkeeping.
    assert "key: 'independentAsrEnabled'," in card
    assert "key: 'voiceInputResourceOptimizationEnabled'," in card
    store = SETTINGS_STORE.read_text(encoding="utf-8")
    assert "const markVoicePending = (activeRoute) => call('markVoiceSettingsPending', activeRoute);" in store
    assert "if (typeof window.persistVoiceSettingChange === 'function') window.persistVoiceSettingChange();" in store
    write = _store_key("independentAsrEnabled")
    # A change made during a call records which route that call is really on,
    # before the value changes, and only then is the change marked and saved.
    assert "S.voiceChatActive === true" in write
    assert "S.independentAsrActive === true" in write
    assert (
        write.index("const activeRoute = ")
        < write.index("S.independentAsrEnabled = value === true;")
        < write.index("markVoicePending(activeRoute);")
        < write.index("return persistVoice();")
    )
    # A line that cannot use independent recognition keeps the saved preference untouched.
    assert write.index("if (supportsIndependentAsr() === false) return false;") < write.index("const activeRoute = ")
    for other in ("voiceInputResourceOptimizationEnabled", "independentAsrProviderPreference"):
        other_write = _store_key(other)
        assert other_write.index("markVoicePending();") < other_write.index("return persistVoice();"), other

    for legacy_name in (
        "createVoicePanel",
        "openVoicePanel",
        "closeVoicePanel",
        "positionVoicePanel",
        "togglePinnedVoicePanel",
        "voiceBridge",
        "voicePanelPinned",
    ):
        assert legacy_name not in source

    assert not re.search(
        r"document\.addEventListener\(\s*['\"]pointerdown['\"]", source
    )
    assert not re.search(
        r"window\.addEventListener\(\s*['\"](?:resize|scroll)['\"]", source
    )


def test_browser_capture_disables_native_agc_and_records_effective_setting() -> None:
    source = APP_AUDIO_CAPTURE.read_text(encoding="utf-8")

    # Desktop/enrollment input delegates gain to backend DSP. The 16k formal
    # path bypasses DSP and retains browser AGC; runtime tests cover both.
    microphone_input = (ROOT / "static" / "js" / "microphone-input.js").read_text(
        encoding="utf-8"
    )
    assert "autoGainControl: false" in microphone_input
    assert "autoGainControl: targetSampleRate === 16000" in source
    assert "track.getSettings()" in source
    assert "autoGainControl: settings.autoGainControl" in source


def test_cross_window_voice_settings_publish_a_shared_pending_route_snapshot() -> None:
    state = APP_STATE.read_text(encoding="utf-8")
    settings = APP_SETTINGS.read_text(encoding="utf-8")
    audio_capture = APP_AUDIO_CAPTURE.read_text(encoding="utf-8")

    assert "voiceSettingsPendingUntilEpoch: null" in state
    assert "pendingVoiceRouteIndependentAsr: null" in state
    assert "S.voiceSettingsPendingUntilEpoch" in settings
    assert "S.pendingVoiceRouteIndependentAsr" in settings
    assert "neko:voice-settings-pending-changed" in settings
    assert "S.voiceSettingsPendingUntilEpoch" in audio_capture
    assert "S.pendingVoiceRouteIndependentAsr" in audio_capture
    assert "neko:voice-settings-pending-changed" in audio_capture


def test_voice_recognition_copy_keeps_native_and_fail_closed_routes_distinct() -> None:
    source = APP_AUDIO_CAPTURE.read_text(encoding="utf-8")
    menu = AVATAR_MENU.read_text(encoding="utf-8")
    card = _settings_asr_card()

    # The free line (recognition is built in) and a stopped independent route
    # (no silent switch to another one) are two different status lines.
    assert "'microphone.voiceRecognitionNativeCoreHint'" in card
    assert "'avatarMenu.settings.voice.asrBlocked'" in card
    # "Stopped in this call" comes from the capture lifecycle, read through the layer's state for this card.
    assert "if (asrOn() && asrState().blockedThisCall === true) return ['avatarMenu.settings.voice.asrBlocked'" in card
    assert "blockedThisCall: S.voiceInputLifecycleState === 'blocked'," in _store_key("asrState")
    zh = json.loads((LOCALE_DIR / "zh-CN.json").read_text(encoding="utf-8"))
    assert "不会自动换成别的识别" in zh["avatarMenu"]["settings"]["voice"]["asrBlocked"]
    for text in (source, menu):
        assert "当前核心使用 Omni 原生语音识别" not in text
        assert "语音输入已关闭" not in text
        assert "自动回退到 Omni" not in text
        assert "自动选择其他识别服务" not in text


def test_voice_recognition_popover_keys_match_across_all_locales() -> None:
    required = {
        "noiseReduction",
        "noiseReductionHint",
        "independentAsr",
        "independentAsrSummary",
        "independentAsrSummaryGeneric",
        "independentAsrNative",
        "voiceRecognitionSettings",
        "voiceRecognitionDisabled",
        "voiceRecognitionDisabledHint",
        "voiceRecognitionNativeCoreHint",
        "voiceRecognitionUnavailable",
        "voiceRecognitionStatusReady",
        "voiceRecognitionSettingsPending",
        "voiceResourceOptimization",
        "voiceResourceOptimizationHintOn",
        "voiceResourceOptimizationHintOff",
        "localAsr",
        "localAsrHint",
        "localAsrDependencyMissing",
    }

    key_sets: list[set[str]] = []
    for locale_name in LOCALES:
        locale = json.loads(
            (LOCALE_DIR / f"{locale_name}.json").read_text(encoding="utf-8")
        )
        microphone = locale["microphone"]
        assert required <= set(microphone), locale_name
        assert "RNNoise" not in microphone["noiseReductionHint"]
        assert "Silero" not in microphone["noiseReductionHint"]
        key_sets.append(set(microphone))

    assert all(keys == key_sets[0] for keys in key_sets[1:])


def test_native_core_hint_describes_the_free_api_in_all_locales() -> None:
    # One short line under the card head, no technical terms (design spec copy rules).
    expected = {
        "en": "Not used on the free line",
        "es": "No se usa en la línea gratuita",
        "ja": "無料回線では使いません",
        "ko": "무료 회선에서는 쓰이지 않아요",
        "pt": "Não é usado na linha gratuita",
        "ru": "Не для бесплатной линии",
        "zh-CN": "免费线路用不上这几项",
        "zh-TW": "免費線路用不上這幾項",
    }

    assert set(expected) == set(LOCALES)

    for locale_name, expected_hint in expected.items():
        locale = json.loads(
            (LOCALE_DIR / f"{locale_name}.json").read_text(encoding="utf-8")
        )
        assert locale["microphone"]["voiceRecognitionNativeCoreHint"] == expected_hint


def test_async_asr_status_copy_uses_the_caller_provider_key() -> None:
    for locale_name in LOCALES:
        locale = json.loads(
            (LOCALE_DIR / f"{locale_name}.json").read_text(encoding="utf-8")
        )
        microphone = locale["microphone"]
        for key in (
            "independentAsrActive",
            "independentAsrProviderUnavailable",
        ):
            assert "{{providerKey}}" in microphone[key], (locale_name, key)
            assert "{{provider}}" not in microphone[key], (locale_name, key)


def test_local_asr_preference_is_a_shared_conversation_setting() -> None:
    state = APP_STATE.read_text(encoding="utf-8")
    settings = APP_SETTINGS.read_text(encoding="utf-8")
    runtime = ASR_RUNTIME.read_text(encoding="utf-8")
    reset_defaults = settings.split(
        "function _defaultConversationSettingsForReset()",
        maxsplit=1,
    )[1].split("function _serverSettingsForMerge", maxsplit=1)[0]

    assert "independentAsrProviderPreference: 'auto'" in state
    assert "independentAsrProviderPreference: 'auto'" in reset_defaults
    assert "'independentAsrProviderPreference'" in settings
    assert (
        "independentAsrProviderPreference: currentIndependentAsrProviderPreference"
    ) in settings
    # Core forwards the persisted value; the provider literal itself must
    # stay below the Core ASR bridge (scripts/check_core_contracts.py).
    assert '"independentAsrProviderPreference"' in runtime
    assert "faster_whisper" not in runtime


def test_frontend_provider_preference_values_match_the_backend_allowlist() -> None:
    from utils.conversation_settings_constants import (
        INDEPENDENT_ASR_PROVIDER_PREFERENCES,
    )

    settings = APP_SETTINGS.read_text(encoding="utf-8")
    body = settings.split(
        "function _normalizeIndependentAsrProviderPreference(value)",
        maxsplit=1,
    )[1].split("}", maxsplit=1)[0]
    match = re.search(r"return \[([^\]]*)\]\.indexOf\(value\)", body)
    assert match is not None
    values = set(re.findall(r"'([^']*)'", match.group(1)))
    assert values == set(INDEPENDENT_ASR_PROVIDER_PREFERENCES)


def test_local_asr_toggle_follows_the_independent_asr_gate() -> None:
    card = _settings_asr_card()
    local_setting = card.split("function ensureLocalAsr()", maxsplit=1)[1].split(
        "syncAsr();\n        // 线路能不能用独立识别", maxsplit=1
    )[0]

    assert "'microphone.localAsr'" in local_setting
    assert "'microphone.localAsrHint'" in local_setting
    assert "enabled ? 'faster_whisper' : 'auto'" in local_setting
    # A speech-recognition slot from API settings also makes it inapplicable.
    assert "isDisabled: () => (slotActive() || !asrOn()) && !localAsrChosen()" in local_setting
    # A saved "on" choice can always be switched off.
    assert "if (enabled && (slotActive() || !asrOn())) return undefined;" in local_setting
    assert "return sset('independentAsrProviderPreference', enabled ? 'faster_whisper' : 'auto');" in local_setting
    # Only the two values the backend allows are ever stored.
    assert "value === 'faster_whisper' ? 'faster_whisper' : 'auto'" in _store_key("independentAsrProviderPreference")
    # Hidden unless the dependency is installed or the preference is already on.
    assert "const offered = asrState().localAsrAvailable === true || localAsrChosen();" in local_setting
    assert "localAsrAvailable: S.localAsrAvailable === true" in _store_key("asrState")
    assert "if (localAsr) { localAsr.remove(); localAsr = null; }" in local_setting
    # A capability refresh or a hydrated preference that lands while the window is open
    # re-decides whether the option is there (every sync runs ensureLocalAsr).
    assert "ensureLocalAsr();" in card.split("const syncAsr = () => {", maxsplit=1)[1].split("};", maxsplit=1)[0]
    assert "'neko:core-api-capability-changed'" in card
    assert "'neko:conversation-settings-hydrated'" in card
    assert "localAsrAvailable: null" in APP_STATE.read_text(encoding="utf-8")
    websocket = (ROOT / "static" / "app" / "app-websocket.js").read_text(
        encoding="utf-8"
    )
    assert "data.localAsrAvailable" in websocket


def test_dependency_missing_status_has_its_own_toast() -> None:
    websocket = (ROOT / "static" / "app" / "app-websocket.js").read_text(
        encoding="utf-8"
    )
    assert "statusCode === 'ASR_INDEPENDENT_DEPENDENCY_MISSING'" in websocket
    assert "window.t('microphone.localAsrDependencyMissing')" in websocket


def _independent_asr_status_block() -> str:
    websocket = (ROOT / "static" / "app" / "app-websocket.js").read_text(
        encoding="utf-8"
    ).replace(chr(13) + chr(10), chr(10))
    return websocket.split(
        "if (statusCode && statusCode.indexOf('ASR_INDEPENDENT_') === 0)", 1
    )[1].split("if (statusCode === 'TTS_CONNECTION_FAILED')", 1)[0]


def test_preparing_status_informs_without_tearing_the_route_down() -> None:
    block = _independent_asr_status_block()
    preparing = block.split("if (statusCode === 'ASR_INDEPENDENT_PREPARING')", 1)[1]
    preparing = preparing.split("return;", 1)[0]
    assert "window.t('microphone.localAsrPreparing')" in preparing
    assert "tearDownBlockedVoiceRoute" not in preparing
    # Handled before the terminal-failure tail, which would tear it down.
    assert block.index("'ASR_INDEPENDENT_PREPARING'") < block.index(
        "tearDownBlockedVoiceRoute();"
    )


def _toast_helper(name: str) -> str:
    websocket = (ROOT / "static" / "app" / "app-websocket.js").read_text(
        encoding="utf-8"
    ).replace(chr(13) + chr(10), chr(10))
    return websocket.split(f"function {name}(reason) {{", 1)[1].split(
        chr(10) + "    }", 1
    )[0]


def test_failure_reasons_map_to_their_own_guidance() -> None:
    helper = _toast_helper("independentAsrReasonToastText")
    for reason, key in (
        ("ASR_LOCAL_MODEL_LOAD_FAILED", "microphone.localAsrModelLoadFailed"),
        ("ASR_LOCAL_DEPENDENCY_MISSING", "microphone.localAsrDependencyMissing"),
        ("ASR_PROVIDER_WARMUP_TIMEOUT", "microphone.localAsrWarmupTimeout"),
        ("ASR_PROVIDER_QUEUE_TIMEOUT", "microphone.localAsrQueueTimeout"),
    ):
        branch = helper.split(f"reason === '{reason}'", 1)[1].split("}", 1)[0]
        assert f"t('{key}')" in branch, reason
    # Other reasons have no text of their own ...
    assert helper.rstrip().endswith("return '';")
    # ... and where a message is always needed, fall back to the generic one.
    wrapper = _toast_helper("independentAsrFailureToastText")
    assert "independentAsrReasonToastText(reason)" in wrapper
    assert "microphone.independentAsrFallback" in wrapper


def test_terminal_failure_status_uses_its_reason_before_the_generic_text() -> None:
    # Only a reason with guidance of its own pre-empts the per-code toasts; a
    # cloud failure reason keeps e.g. "temporarily unavailable".
    block = _independent_asr_status_block()
    terminal = block.split("tearDownBlockedVoiceRoute();", 1)[1]
    assert "independentAsrReasonToastText(" in terminal
    assert "independentAsrFailureToastText(" not in terminal
    branch = terminal.split("if (reasonToastText) {", 1)[1].split("return;", 1)[0]
    assert "showStatusToast(reasonToastText" in branch
    assert terminal.index("if (reasonToastText) {") < terminal.index(
        "microphone.independentAsrProviderUnavailable"
    )


def test_local_model_copy_exists_in_every_locale_and_names_hf_endpoint() -> None:
    for locale in LOCALES:
        microphone = json.loads(
            (LOCALE_DIR / f"{locale}.json").read_text(encoding="utf-8")
        )["microphone"]
        assert microphone.get("localAsrPreparing"), locale
        assert microphone.get("localAsrReloading"), locale
        assert microphone.get("localAsrReady"), locale
        assert "HF_ENDPOINT" in microphone.get("localAsrModelLoadFailed", ""), locale
        assert "HF_ENDPOINT" in microphone.get("localAsrWarmupTimeout", ""), locale
        # The raw status code must never be what a user sees.
        errors = json.loads(
            (LOCALE_DIR / f"{locale}.json").read_text(encoding="utf-8")
        )["errors"]
        assert "HF_ENDPOINT" in errors.get("ASR_PROVIDER_WARMUP_TIMEOUT", ""), locale
        # A decode queued behind another session is not a model download: its
        # text must not send the user to HF_ENDPOINT.
        for text in (
            microphone.get("localAsrQueueTimeout", ""),
            errors.get("ASR_PROVIDER_QUEUE_TIMEOUT", ""),
        ):
            assert text, locale
            assert "HF_ENDPOINT" not in text, locale


def test_provider_preference_handshake_authority_mirrors_the_other_asr_keys() -> None:
    state = APP_STATE.read_text(encoding="utf-8")
    settings = APP_SETTINGS.read_text(encoding="utf-8")

    assert "independentAsrProviderPreferenceAuthoritative: false" in state
    # Granted by a merged server GET, an explicit local change, or an
    # explicit cross-window change -- never by an unrelated save.
    compact = " ".join(settings.split())
    assert (
        "S.voiceInputResourceOptimizationAuthoritative = true; "
        "S.independentAsrProviderPreferenceAuthoritative = true;"
    ) in compact
    assert (
        "if (_dirtySettingsKeys.has('independentAsrProviderPreference')) { "
        "S.independentAsrProviderPreferenceAuthoritative = true;"
    ) in compact
    assert "providerPreferenceValueIsStale" in settings


def test_settings_hydrated_event_fires_after_the_server_merge() -> None:
    # The open voice panel re-decides its local-ASR switch on this event; fired
    # before the merge it would still read the boot default preference.
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / "static" / "app" / "app-settings.js").read_text(
        encoding="utf-8"
    )
    assert source.count("neko:conversation-settings-hydrated") == 1
    assert "new CustomEvent('neko:conversation-settings-hydrated')" in source
    # Both anchors live in the same GET-merge callback: the merge log line comes
    # after every server value is copied into S, and the telemetry broadcast is
    # the callback's documented "all settings merged" point.
    merged_log_at = source.index("已从服务器合并对话设置")
    telemetry_at = source.index("new CustomEvent('neko:telemetry-branch-resolved'")
    boot_merge_block = source[merged_log_at:telemetry_at]
    assert "_dispatchConversationSettingsHydrated();" in boot_merge_block


def test_server_authoritative_provider_preference_is_not_filtered_as_stale() -> None:
    # A peer window's server merge carries the provider preference as a
    # server-authoritative key (not an explicit change); discarding it as stale
    # would pin this window to an outdated preference forever.
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / "static" / "app" / "app-settings.js").read_text(
        encoding="utf-8"
    )
    start = source.index("const providerPreferenceValueIsStale = !!meta")
    stale_rule = source[start:source.index(";", start)]
    assert "!providerPreferenceServerAuthoritative" in stale_rule
    authoritative = source[
        source.index("const providerPreferenceServerAuthoritative = !!meta"):start
    ]
    assert "meta.serverAuthoritativeKeys.indexOf(providerPreferenceKey) !== -1" in authoritative
    assert "Number.isInteger(meta.serverRevision)" in authoritative


def test_adopted_server_provider_preference_reconciles_the_open_panel() -> None:
    # The adopted value gets no handshake authority, but the voice panel must
    # still hear about it through the pending-change event.
    source = APP_SETTINGS.read_text(encoding="utf-8")
    candidate_start = source.index("const providerPreferenceServerCandidate =")
    candidate = source[candidate_start:source.index(";", candidate_start)]
    assert "providerPreferenceValueDiffers" in candidate
    assert "providerPreferenceServerAuthoritative" in candidate
    # Decided only after the stale / revision checks have run and the survivors
    # were applied, so a dropped older snapshot reports nothing pending.
    start = source.index("const providerPreferenceAdoptedFromServer =")
    rule = source[start:source.index(";", start)]
    assert "providerPreferenceServerCandidate" in rule
    assert "Object.prototype.hasOwnProperty.call(incoming, providerPreferenceKey)" in rule
    assert source.index("const changed = applySharedRuntimeSettings(incoming);") < start
    gate_start = source.index("|| providerPreferenceAdoptedFromServer")
    gate = source[gate_start:source.index("neko:voice-settings-pending-changed", gate_start)]
    assert "window.dispatchEvent(new CustomEvent(" in gate
    # No authority is granted for it.
    authority = source[
        source.index("if (providerPreferenceChangedByOtherWindow) {"):gate_start
    ]
    assert "providerPreferenceAdoptedFromServer" not in authority


def test_asr_slot_overrides_the_voice_recognition_switches() -> None:
    """A slot from API settings runs on every Core; the settings card says so and its
    independent-ASR switches stop looking like they choose the route."""
    card = _settings_asr_card()

    assert "const slotActive = () => asrState().slotActive === true;" in card
    assert "const slotUnavailable = () => asrState().slotUnavailable === true;" in card
    state_for_card = _store_key("asrState")
    assert "const slotActive = S.asrSlotActive === true;" in state_for_card
    assert "slotUnavailable: slotActive && !!S.asrSlotAvailability && S.asrSlotAvailability !== 'implemented'," in state_for_card
    # The master switch and the local-recognition choice do nothing while a slot is set;
    # resource optimization still applies to the slot's route.
    assert "isDisabled: () => independentAsrUnavailable() || slotActive()," in card
    assert "isDisabled: () => !asrOn() && !slotActive()," in card
    # An unusable slot is reported before any other status: voice will stop.
    assert card.index("if (slotUnavailable())") < card.index("if (slotActive()) return")
    assert card.index("if (slotActive()) return") < card.index("'avatarMenu.settings.voice.asrPending'")
    state = APP_STATE.read_text(encoding="utf-8")
    assert "asrSlotActive: null" in state
    for locale in LOCALES:
        strings = json.loads((LOCALE_DIR / f"{locale}.json").read_text(encoding="utf-8"))
        voice = strings["avatarMenu"]["settings"]["voice"]
        for key in ("asrSlotUnavailable", "asrSlotActive", "asrPending", "asrBlocked"):
            assert voice.get(key), (locale, key)
            # One short status line: no trailing full stop.
            assert not voice[key].rstrip().endswith(("。", ".")), (locale, key)


