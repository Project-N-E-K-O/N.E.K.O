import json

import pytest
from playwright.sync_api import Page, expect


VOICE_CLONE_API_PROVIDERS_RESPONSE = {
    "success": True,
    "api_key_registry": {
        "qwen": {"config_field": "assistApiKeyQwen", "restricted": False},
        "qwen_intl": {"config_field": "assistApiKeyQwenIntl", "restricted": True},
        "minimax": {"config_field": "assistApiKeyMinimax", "restricted": False},
        "minimax_intl": {"config_field": "assistApiKeyMinimaxIntl", "restricted": True},
        "elevenlabs": {"config_field": "assistApiKeyElevenlabs", "restricted": True},
        "mimo": {"config_field": "assistApiKeyMimo", "restricted": False},
        "doubao_tts": {"config_field": "assistApiKeyDoubaoTts", "restricted": False},
        "glm": {"config_field": "assistApiKeyGlm", "restricted": False},
    },
    "tts_providers": [
        {
            "key": "cosyvoice",
            "aliases": [],
            "capabilities": ["clone", "design"],
            "voice_design": {
                "prompt_min": None,
                "prompt_max": 500,
                "prefix_max": 10,
                "prefix_pattern": "^[A-Za-z0-9]+$",
                "language_hints": ["ch", "en"],
            },
        },
        {
            "key": "minimax",
            "aliases": ["minimax_intl"],
            "capabilities": ["clone", "design"],
            "voice_design": {},
        },
        {
            "key": "elevenlabs",
            "aliases": [],
            "capabilities": ["clone", "design"],
            "voice_design": {"prompt_min": 20, "prompt_max": 1000},
        },
        {
            "key": "mimo",
            "aliases": [],
            "capabilities": ["clone", "design", "preset"],
            "voice_design": {},
        },
        {"key": "glm_tts", "aliases": [], "capabilities": ["clone"]},
        {"key": "vllm_omni", "aliases": [], "capabilities": ["clone", "preset"]},
    ],
}


@pytest.mark.frontend
def test_voice_clone_script_is_cache_versioned(mock_page: Page, running_server: str):
    mock_page.goto(f"{running_server}/voice_clone")
    script = mock_page.locator("script[src^='/static/js/voice_clone.js?v=']")

    expect(script).to_have_count(1)
    src = script.get_attribute("src")
    assert src and src != "/static/js/voice_clone.js?v=0"


@pytest.mark.frontend
def test_vllm_clone_configuration_warning_names_active_tts_provider(mock_page: Page, running_server: str):
    try:
        route_voice_clone_region_dependencies(
            mock_page,
            {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "CN",
                "is_mainland_china": True,
            },
        )
        mock_page.goto(f"{running_server}/voice_clone")
        mock_page.wait_for_load_state("domcontentloaded")
        mock_page.wait_for_function("window.i18next && window.i18next.isInitialized")

        warning = mock_page.evaluate(
            """() => getVllmOmniCloneConfigurationWarning({
                enableCustomApi: false,
                ttsModelProvider: 'follow_assist',
            })"""
        )
        configured_warning = mock_page.evaluate(
            """() => getVllmOmniCloneConfigurationWarning({
                enableCustomApi: true,
                ttsModelProvider: 'vllm_omni',
            })"""
        )
        legacy_enabled_warning = mock_page.evaluate(
            """() => getVllmOmniCloneConfigurationWarning({
                enableCustomApi: 'on',
                ttsModelProvider: 'vllm_omni',
            })"""
        )
        globally_disabled_warning = mock_page.evaluate(
            """() => getVllmOmniCloneConfigurationWarning({
                enableCustomApi: true,
                disableTts: 'on',
                ttsModelProvider: 'vllm_omni',
            })"""
        )

        assert "跟随通用模型供应商" in warning
        assert "「按功能单独指定模型」已关闭" in warning
        assert configured_warning == ""
        assert legacy_enabled_warning == ""
        assert "TTS 已全局关闭" in globally_disabled_warning
        assert mock_page.evaluate(
            """() => {
                setFormDisabled(true);
                return document.getElementById('vllmRefText').disabled;
            }"""
        ) is True
        mock_page.evaluate("() => setFormDisabled(false)")
    finally:
        mock_page.unroute("**/api/config/steam_language")
        mock_page.unroute("**/api/config/api_providers")
        mock_page.unroute("**/api/config/core_api")


def route_voice_clone_region_dependencies(page: Page, steam_language_payload: dict, steam_language_status: int = 200) -> None:
    page.add_init_script("localStorage.setItem('neko_tutorial_voice_clone', 'true');")
    page.route(
        "**/api/config/steam_language",
        lambda route: route.fulfill(
            status=steam_language_status,
            content_type="application/json",
            body=json.dumps(steam_language_payload),
        ),
    )
    page.route(
        "**/api/config/api_providers",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(VOICE_CLONE_API_PROVIDERS_RESPONSE),
        ),
    )
    page.route(
        "**/api/config/core_api",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({
                "success": True,
                "enableCustomApi": False,
                "ttsModelUrl": "",
                "assistApiKeyQwen": "test-qwen-key",
            }),
        ),
    )


@pytest.mark.frontend
def test_saved_design_voice_preview_uses_runtime_endpoint(mock_page: Page, running_server: str):
    preview_requests = []
    try:
        route_voice_clone_region_dependencies(
            mock_page,
            {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "CN",
                "is_mainland_china": True,
            },
        )
        mock_page.add_init_script(
            """window.__playedVoicePreviews = [];
            window.Audio = function (src) {
                // Keep the browser's event and cleanup APIs without loading the mocked audio bytes.
                const audio = document.createElement('audio');
                audio.play = () => {
                    window.__playedVoicePreviews.push(src);
                    return Promise.resolve();
                };
                return audio;
            };"""
        )
        mock_page.route(
            "**/api/characters/voices",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "voices": {
                        "mimo-design-test01": {
                            "prefix": "test01",
                            "provider": "mimo",
                            "source": "design",
                            "created_at": "2026-07-10T00:00:00",
                        },
                    },
                    "free_voices": {},
                    "pinned_voices": [],
                    "native_voices": {},
                }),
            ),
        )

        def handle_preview(route):
            preview_requests.append(route.request.url)
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "success": True,
                    "audio": "UklGRg==",
                    "mime_type": "audio/wav",
                }),
            )

        mock_page.route("**/api/characters/voice_preview?*", handle_preview)
        mock_page.goto(f"{running_server}/voice_clone")
        mock_page.wait_for_load_state("domcontentloaded")

        item = mock_page.locator('.voice-list-item[data-voice-id="mimo-design-test01"]')
        expect(item).to_be_visible()
        item.locator(".voice-preview-btn").click()
        mock_page.wait_for_function("window.__playedVoicePreviews.length === 1")

        assert len(preview_requests) == 1
        assert "voice_id=mimo-design-test01" in preview_requests[0]
        assert mock_page.evaluate("window.__playedVoicePreviews[0]") == "data:audio/wav;base64,UklGRg=="
    finally:
        mock_page.unroute("**/api/config/steam_language")
        mock_page.unroute("**/api/config/api_providers")
        mock_page.unroute("**/api/config/core_api")
        mock_page.unroute("**/api/characters/voices")
        mock_page.unroute("**/api/characters/voice_preview?*")


@pytest.mark.frontend
def test_voice_preview_error_uses_styled_notice(mock_page: Page, running_server: str):
    native_dialogs = []
    try:
        route_voice_clone_region_dependencies(
            mock_page,
            {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "CN",
                "is_mainland_china": True,
            },
        )
        mock_page.on("dialog", lambda dialog: (native_dialogs.append(dialog.message), dialog.dismiss()))
        mock_page.route(
            "**/api/characters/voices",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "voices": {},
                    "free_voices": {
                        "previewErrorTest": "preview-error-test",
                    },
                    "pinned_voices": [],
                    "native_voices": {},
                }),
            ),
        )
        mock_page.route(
            "**/api/characters/voice_preview?*",
            lambda route: route.fulfill(
                status=500,
                content_type="application/json",
                body=json.dumps({"error": "preview backend unavailable"}),
            ),
        )

        mock_page.goto(f"{running_server}/voice_clone")
        item = mock_page.locator('.voice-list-item[data-voice-id="preview-error-test"]')
        expect(item).to_be_visible()
        preview_button = item.locator(".voice-preview-btn")
        preview_button.click()

        notice = mock_page.locator(".voice-preview-notice-backdrop")
        expect(notice).to_be_visible(timeout=20000)
        expect(mock_page.locator(".voice-preview-notice-title")).to_have_text("预览")
        expect(mock_page.locator(".voice-preview-notice-message")).to_contain_text("preview backend unavailable")
        ok_button = mock_page.locator(".voice-preview-notice-ok")
        expect(ok_button).to_be_focused()
        assert native_dialogs == []

        mock_page.keyboard.press("Tab")
        expect(ok_button).to_be_focused()
        mock_page.keyboard.press("Shift+Tab")
        expect(ok_button).to_be_focused()
        mock_page.keyboard.press("Escape")
        expect(notice).to_have_count(0)
    finally:
        mock_page.unroute("**/api/config/steam_language")
        mock_page.unroute("**/api/config/api_providers")
        mock_page.unroute("**/api/config/core_api")
        mock_page.unroute("**/api/characters/voices")
        mock_page.unroute("**/api/characters/voice_preview?*")


@pytest.mark.frontend
def test_voice_clone_page_load(mock_page: Page, running_server: str):
    """Test that the voice clone page loads with all expected UI elements."""
    mock_page.on("console", lambda msg: print(f"Browser Console: {msg.text}"))
    
    mock_page.goto(f"{running_server}/voice_clone")
    
    # Wait for DOM to be ready
    mock_page.wait_for_load_state("domcontentloaded")
    
    # Verify core form elements exist
    # File input
    expect(mock_page.locator("#audioFile")).to_be_attached()
    
    # Language selector with default "ch" (Chinese)
    ref_lang = mock_page.locator("#refLanguage")
    expect(ref_lang).to_be_attached()
    expect(ref_lang).to_have_value("ch")
    
    # Custom prefix input
    expect(mock_page.locator("#prefix")).to_be_attached()
    
    # Register button
    expect(mock_page.locator(".register-voice-btn")).to_be_visible()
    
    # Result area (initially empty)
    expect(mock_page.locator("#result")).to_be_attached()
    
    # Voice list container
    expect(mock_page.locator("#voice-list-container")).to_be_attached()


@pytest.mark.frontend
def test_voice_clone_form_validation(mock_page: Page, running_server: str):
    """Test that the voice clone form validates inputs before submission."""
    mock_page.on("console", lambda msg: print(f"Browser Console: {msg.text}"))
    
    mock_page.goto(f"{running_server}/voice_clone")
    
    # Wait for page to be ready
    expect(mock_page.locator(".register-voice-btn")).to_be_visible(timeout=5000)
    
    # Select a non-default language
    mock_page.select_option("#refLanguage", "en")
    expect(mock_page.locator("#refLanguage")).to_have_value("en")
    
    # Fill in prefix
    mock_page.fill("#prefix", "test01")
    expect(mock_page.locator("#prefix")).to_have_value("test01")
    
    # Don't upload a file — just verify the form state is correct
    # The actual registration requires a real API key and audio file,
    # so we only test UI interaction here


@pytest.mark.frontend
def test_voice_clone_file_submit_preserves_existing_payload(mock_page: Page, running_server: str):
    captured = {}
    try:
        route_voice_clone_region_dependencies(
            mock_page,
            {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "CN",
                "is_mainland_china": True,
            },
        )

        def handle_voice_clone(route):
            captured["body"] = (route.request.post_data_buffer or b"").decode("latin-1")
            route.fulfill(
                status=400,
                content_type="application/json",
                body=json.dumps({"error": "test stop"}),
            )

        mock_page.route("**/api/characters/voice_clone", handle_voice_clone)
        mock_page.goto(f"{running_server}/voice_clone")
        mock_page.wait_for_load_state("domcontentloaded")
        mock_page.fill("#prefix", "clone01")
        mock_page.set_input_files(
            "#audioFile",
            {"name": "sample.wav", "mimeType": "audio/wav", "buffer": b"RIFFtest"},
        )
        mock_page.locator(".register-voice-btn").click()
        expect(mock_page.locator("#result")).to_contain_text("test stop")

        body = captured["body"]
        assert 'name="prefix"\r\n\r\nclone01' in body
        assert 'name="ref_language"\r\n\r\nch' in body
        assert 'name="provider"\r\n\r\ncosyvoice' in body
        assert 'name="file"; filename="sample.wav"' in body
        assert "voice_prompt" not in body
    finally:
        mock_page.unroute("**/api/config/steam_language")
        mock_page.unroute("**/api/config/api_providers")
        mock_page.unroute("**/api/config/core_api")
        mock_page.unroute("**/api/characters/voice_clone")


@pytest.mark.frontend
def test_voice_clone_direct_submit_preserves_existing_payload(mock_page: Page, running_server: str):
    captured = {}
    try:
        route_voice_clone_region_dependencies(
            mock_page,
            {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "CN",
                "is_mainland_china": True,
            },
        )

        def handle_voice_clone_direct(route):
            captured["body"] = route.request.post_data_json
            route.fulfill(
                status=400,
                content_type="application/json",
                body=json.dumps({"error": "test stop"}),
            )

        mock_page.route("**/api/characters/voice_clone_direct", handle_voice_clone_direct)
        mock_page.goto(f"{running_server}/voice_clone")
        mock_page.wait_for_load_state("domcontentloaded")
        mock_page.locator("#btnDirectLinkClone").click()
        mock_page.fill("#prefix", "clone02")
        mock_page.fill("#directLinkUrl", "https://example.com/sample.wav")
        mock_page.locator(".register-voice-btn").click()
        expect(mock_page.locator("#result")).to_contain_text("test stop")

        assert captured["body"] == {
            "direct_link": "https://example.com/sample.wav",
            "ref_language": "ch",
            "prefix": "clone02",
            "provider": "cosyvoice",
        }
    finally:
        mock_page.unroute("**/api/config/steam_language")
        mock_page.unroute("**/api/config/api_providers")
        mock_page.unroute("**/api/config/core_api")
        mock_page.unroute("**/api/characters/voice_clone_direct")


@pytest.mark.frontend
def test_voice_design_toggle_for_supported_providers_except_vllm_omni(mock_page: Page, running_server: str):
    try:
        route_voice_clone_region_dependencies(
            mock_page,
            {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "CN",
                "is_mainland_china": True,
            },
        )

        mock_page.goto(f"{running_server}/voice_clone")
        mock_page.wait_for_load_state("domcontentloaded")

        expect(mock_page.locator("#voiceSourceRow")).to_be_visible()
        expect(mock_page.locator("#btnVoiceSourceDesign")).to_be_visible()
        expect(mock_page.locator("#btnVoiceSourceClone")).to_contain_text("声音克隆")
        expect(mock_page.locator("#btnVoiceSourceDesign")).to_contain_text("声音设计")

        mock_page.locator("#btnVoiceSourceDesign").click()
        expect(mock_page.locator("#voiceDesignSection")).to_be_visible()
        expect(mock_page.locator("#voiceDesignHint")).to_contain_text("只描述音色")
        expect(mock_page.locator("#voiceDesignHint")).to_contain_text("声音克隆")
        expect(mock_page.locator("#voiceDesignHint")).not_to_contain_text("CosyVoice 会立即创建")
        expect(mock_page.locator("#cloneMethodRow")).to_be_hidden()
        expect(mock_page.locator("#refLanguageRow")).to_be_visible()
        expect(mock_page.locator("#refLanguageLabel")).to_contain_text("音色语言倾向")
        assert mock_page.locator("#refLanguage option[value='ch']").evaluate("(node) => !node.disabled && !node.hidden")
        assert mock_page.locator("#refLanguage option[value='en']").evaluate("(node) => !node.disabled && !node.hidden")
        assert mock_page.locator("#refLanguage option[value='ru']").evaluate("(node) => node.disabled && node.hidden")

        mock_page.evaluate(
            """() => {
                const select = document.querySelector('#voiceProvider');
                select.value = 'cosyvoice_intl';
                select.dispatchEvent(new Event('change', { bubbles: true }));
            }"""
        )
        expect(mock_page.locator("#voiceSourceRow")).to_be_hidden()
        expect(mock_page.locator("#voiceDesignSection")).to_be_hidden()
        expect(mock_page.locator("#cloneMethodRow")).to_be_visible()

        for provider in ["minimax", "minimax_intl", "elevenlabs", "mimo"]:
            mock_page.evaluate(
                """(provider) => {
                    const select = document.querySelector('#voiceProvider');
                    select.value = provider;
                    select.dispatchEvent(new Event('change', { bubbles: true }));
                }""",
                provider,
            )
            expect(mock_page.locator("#voiceSourceRow")).to_be_visible()
            expect(mock_page.locator("#btnVoiceSourceDesign")).to_be_visible()
            mock_page.locator("#btnVoiceSourceDesign").click()
            expect(mock_page.locator("#voiceDesignSection")).to_be_visible()
            expect(mock_page.locator("#cloneMethodRow")).to_be_hidden()
            expect(mock_page.locator("#refLanguageRow")).to_be_hidden()
            if provider == "elevenlabs":
                expect(mock_page.locator("#voiceDesignHint")).to_contain_text("20-1000")
            else:
                expect(mock_page.locator("#voiceDesignHint")).to_contain_text("声音克隆")

        mock_page.evaluate(
            """() => {
                const select = document.querySelector('#voiceProvider');
                select.value = 'vllm_omni';
                select.dispatchEvent(new Event('change', { bubbles: true }));
            }"""
        )
        expect(mock_page.locator("#voiceSourceRow")).to_be_hidden()
        expect(mock_page.locator("#voiceDesignSection")).to_be_hidden()
        expect(mock_page.locator("#cloneMethodRow")).to_be_visible()
    finally:
        mock_page.unroute("**/api/config/steam_language")
        mock_page.unroute("**/api/config/api_providers")
        mock_page.unroute("**/api/config/core_api")


@pytest.mark.frontend
def test_elevenlabs_design_hint_falls_back_when_constraints_are_missing(mock_page: Page, running_server: str):
    providers_response = json.loads(json.dumps(VOICE_CLONE_API_PROVIDERS_RESPONSE))
    elevenlabs = next(meta for meta in providers_response["tts_providers"] if meta["key"] == "elevenlabs")
    elevenlabs["voice_design"] = {}

    try:
        route_voice_clone_region_dependencies(
            mock_page,
            {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "CN",
                "is_mainland_china": True,
            },
        )
        mock_page.unroute("**/api/config/api_providers")
        mock_page.route(
            "**/api/config/api_providers",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(providers_response),
            ),
        )

        mock_page.goto(f"{running_server}/voice_clone")
        mock_page.wait_for_load_state("domcontentloaded")
        mock_page.evaluate(
            """() => {
                const select = document.querySelector('#voiceProvider');
                select.value = 'elevenlabs';
                select.dispatchEvent(new Event('change', { bubbles: true }));
            }"""
        )
        mock_page.locator("#btnVoiceSourceDesign").click()

        expect(mock_page.locator("#voiceDesignHint")).to_contain_text("声音克隆")
        expect(mock_page.locator("#voiceDesignHint")).not_to_contain_text("NaN")
    finally:
        mock_page.unroute("**/api/config/steam_language")
        mock_page.unroute("**/api/config/api_providers")
        mock_page.unroute("**/api/config/core_api")


@pytest.mark.frontend
def test_voice_design_submit_creates_voice_without_preview_audio_ui(mock_page: Page, running_server: str):
    captured = {}
    try:
        route_voice_clone_region_dependencies(
            mock_page,
            {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "CN",
                "is_mainland_china": True,
            },
        )
        mock_page.route(
            "**/api/characters/voices",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"voices": {}, "free_voices": {}, "pinned_voices": [], "native_voices": {}}),
            ),
        )

        def handle_voice_design(route):
            captured["body"] = route.request.post_data_json
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "voice_id": "cosy-design-1",
                    "provider": "cosyvoice",
                    "source": "design",
                }),
            )

        mock_page.route("**/api/characters/voice_design", handle_voice_design)

        mock_page.goto(f"{running_server}/voice_clone")
        mock_page.wait_for_load_state("domcontentloaded")
        mock_page.locator("#btnVoiceSourceDesign").click()
        expect(mock_page.locator("#voiceDesignPreviewText")).to_have_count(0)
        mock_page.fill("#prefix", "aria")
        mock_page.fill("#voiceDesignPrompt", "a warm clear voice")
        mock_page.locator(".register-voice-btn").click()

        expect(mock_page.locator("#result")).to_contain_text("cosy-design-1")
        expect(mock_page.locator("#result .voice-design-preview-play-btn")).to_have_count(0)
        expect(mock_page.locator("#result audio.voice-design-preview-audio")).to_have_count(0)
        assert captured["body"] == {
            "provider": "cosyvoice",
            "prefix": "aria",
            "voice_prompt": "a warm clear voice",
            "ref_language": "ch",
            "i18n_language": "zh-CN",
        }
    finally:
        mock_page.unroute("**/api/config/steam_language")
        mock_page.unroute("**/api/config/api_providers")
        mock_page.unroute("**/api/config/core_api")
        mock_page.unroute("**/api/characters/voices")
        mock_page.unroute("**/api/characters/voice_design")


@pytest.mark.frontend
def test_voice_design_rejects_underscore_prefix_before_submit(mock_page: Page, running_server: str):
    called = {"voice_design": False}
    try:
        route_voice_clone_region_dependencies(
            mock_page,
            {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "CN",
                "is_mainland_china": True,
            },
        )

        def handle_voice_design(route):
            called["voice_design"] = True
            route.fulfill(status=500, content_type="application/json", body=json.dumps({"error": "should not submit"}))

        mock_page.route("**/api/characters/voice_design", handle_voice_design)

        mock_page.goto(f"{running_server}/voice_clone")
        mock_page.wait_for_load_state("domcontentloaded")
        mock_page.wait_for_function("window.i18next && window.i18next.isInitialized")
        mock_page.locator("#btnVoiceSourceDesign").click()
        mock_page.fill("#prefix", "cosy_test6")
        mock_page.fill("#voiceDesignPrompt", "a warm clear voice")
        mock_page.locator(".register-voice-btn").click()

        expect(mock_page.locator("#result")).to_contain_text("1-10 个字符")
        expect(mock_page.locator("#result")).to_contain_text("不能包含下划线或空格")
        assert called["voice_design"] is False
    finally:
        mock_page.unroute("**/api/config/steam_language")
        mock_page.unroute("**/api/config/api_providers")
        mock_page.unroute("**/api/config/core_api")
        mock_page.unroute("**/api/characters/voice_design")


@pytest.mark.frontend
@pytest.mark.parametrize(("details", "expected_text", "unexpected_text"), [
    ({"max": 7}, "1-7 个字符", "{{max}}"),
    ({"max": None, "pattern": "^[A-Za-z0-9]+$"}, "前缀应为英文字母和数字", "1-10 个字符"),
])
def test_voice_design_server_prefix_error_renders_available_constraints(
    mock_page: Page, running_server: str, details: dict, expected_text: str, unexpected_text: str,
):
    try:
        route_voice_clone_region_dependencies(
            mock_page,
            {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "CN",
                "is_mainland_china": True,
            },
        )
        mock_page.route(
            "**/api/characters/voice_design",
            lambda route: route.fulfill(
                status=400,
                content_type="application/json",
                body=json.dumps({
                    "error": "VOICE_DESIGN_PREFIX_INVALID",
                    "code": "VOICE_DESIGN_PREFIX_INVALID",
                    "details": details,
                }),
            ),
        )

        mock_page.goto(f"{running_server}/voice_clone")
        mock_page.wait_for_load_state("domcontentloaded")
        mock_page.wait_for_function("window.i18next && window.i18next.isInitialized")
        mock_page.locator("#btnVoiceSourceDesign").click()
        mock_page.fill("#prefix", "aria")
        mock_page.fill("#voiceDesignPrompt", "a warm clear voice")
        mock_page.locator(".register-voice-btn").click()

        expect(mock_page.locator("#result")).to_contain_text(expected_text)
        expect(mock_page.locator("#result")).not_to_contain_text(unexpected_text)
    finally:
        mock_page.unroute("**/api/config/steam_language")
        mock_page.unroute("**/api/config/api_providers")
        mock_page.unroute("**/api/config/core_api")
        mock_page.unroute("**/api/characters/voice_design")


@pytest.mark.frontend
def test_voice_design_non_cosy_provider_accepts_descriptive_prefix(mock_page: Page, running_server: str):
    captured = {}
    try:
        route_voice_clone_region_dependencies(
            mock_page,
            {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "US",
                "is_mainland_china": False,
            },
        )
        mock_page.unroute("**/api/config/core_api")
        mock_page.route(
            "**/api/config/core_api",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "success": True,
                    "enableCustomApi": False,
                    "ttsModelUrl": "",
                    "assistApiKeyQwen": "test-qwen-key",
                    "assistApiKeyElevenlabs": "test-elevenlabs-key",
                }),
            ),
        )

        def handle_voice_design(route):
            captured["body"] = route.request.post_data_json
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "voice_id": "eleven-designed-1",
                    "provider": "elevenlabs",
                    "source": "design",
                }),
            )

        mock_page.route("**/api/characters/voice_design", handle_voice_design)
        mock_page.goto(f"{running_server}/voice_clone")
        mock_page.wait_for_load_state("domcontentloaded")
        mock_page.evaluate(
            """() => {
                const select = document.querySelector('#voiceProvider');
                select.value = 'elevenlabs';
                select.dispatchEvent(new Event('change', { bubbles: true }));
            }"""
        )
        mock_page.locator("#btnVoiceSourceDesign").click()
        mock_page.fill("#prefix", "warm_voice_name")
        mock_page.fill("#voiceDesignPrompt", "A warm, clear and reassuring narrator voice.")
        mock_page.locator(".register-voice-btn").click()

        expect(mock_page.locator("#result")).to_contain_text("eleven-designed-1")
        assert captured["body"]["provider"] == "elevenlabs"
        assert captured["body"]["prefix"] == "warm_voice_name"
    finally:
        mock_page.unroute("**/api/config/steam_language")
        mock_page.unroute("**/api/config/api_providers")
        mock_page.unroute("**/api/config/core_api")
        mock_page.unroute("**/api/characters/voice_design")


@pytest.mark.frontend
def test_voice_design_elevenlabs_requires_minimum_description_before_submit(mock_page: Page, running_server: str):
    called = {"voice_design": False}
    try:
        route_voice_clone_region_dependencies(
            mock_page,
            {
                "success": True,
                "steam_language": "english",
                "i18n_language": "zh-CN",
                "ip_country": "US",
                "is_mainland_china": False,
            },
        )

        def handle_voice_design(route):
            called["voice_design"] = True
            route.fulfill(status=500, content_type="application/json", body=json.dumps({"error": "should not submit"}))

        mock_page.route("**/api/characters/voice_design", handle_voice_design)

        mock_page.goto(f"{running_server}/voice_clone")
        mock_page.wait_for_load_state("domcontentloaded")
        mock_page.evaluate(
            """() => {
                const select = document.querySelector('#voiceProvider');
                select.value = 'elevenlabs';
                select.dispatchEvent(new Event('change', { bubbles: true }));
            }"""
        )
        mock_page.locator("#btnVoiceSourceDesign").click()
        expect(mock_page.locator("#voiceDesignHint")).to_contain_text("20-1000")
        mock_page.fill("#prefix", "aria")
        mock_page.fill("#voiceDesignPrompt", "too short")
        mock_page.locator(".register-voice-btn").click()

        expect(mock_page.locator("#result")).to_contain_text("至少需要 20")
        assert called["voice_design"] is False
    finally:
        mock_page.unroute("**/api/config/steam_language")
        mock_page.unroute("**/api/config/api_providers")
        mock_page.unroute("**/api/config/core_api")
        mock_page.unroute("**/api/characters/voice_design")


@pytest.mark.frontend
def test_voice_design_cosyvoice_enforces_metadata_prompt_max_before_submit(mock_page: Page, running_server: str):
    called = {"voice_design": False}
    try:
        route_voice_clone_region_dependencies(
            mock_page,
            {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "CN",
                "is_mainland_china": True,
            },
        )

        def handle_voice_design(route):
            called["voice_design"] = True
            route.fulfill(status=500, content_type="application/json", body=json.dumps({"error": "should not submit"}))

        mock_page.route("**/api/characters/voice_design", handle_voice_design)
        mock_page.goto(f"{running_server}/voice_clone")
        mock_page.wait_for_load_state("domcontentloaded")
        mock_page.locator("#btnVoiceSourceDesign").click()
        mock_page.fill("#prefix", "aria")
        mock_page.fill("#voiceDesignPrompt", "c" * 501)
        mock_page.locator(".register-voice-btn").click()

        expect(mock_page.locator("#result")).to_contain_text("最多 500")
        assert called["voice_design"] is False
    finally:
        mock_page.unroute("**/api/config/steam_language")
        mock_page.unroute("**/api/config/api_providers")
        mock_page.unroute("**/api/config/core_api")
        mock_page.unroute("**/api/characters/voice_design")


@pytest.mark.frontend
@pytest.mark.parametrize(
    "steam_language_payload, steam_language_status",
    [
        pytest.param(
            {
                "success": False,
                "steam_language": None,
                "i18n_language": None,
                "ip_country": None,
                "is_mainland_china": False,
            },
            200,
            id="region_indeterminate",
        ),
        pytest.param({"success": False, "error": "region unavailable"}, 503, id="region_request_fails"),
    ],
)
def test_voice_clone_provider_dropdown_defaults_to_mainland(
    mock_page: Page, running_server: str, steam_language_payload: dict, steam_language_status: int
):
    """Show only domestic providers when the region is unknown or the request fails."""
    route_voice_clone_region_dependencies(mock_page, steam_language_payload, steam_language_status)
    expected_providers = ["cosyvoice", "minimax", "mimo", "doubao_tts", "glm_tts", "vllm_omni"]

    mock_page.goto(f"{running_server}/voice_clone")
    mock_page.wait_for_function(
        """(expectedProviders) => {
            const select = document.querySelector('#voiceProvider');
            if (!select) return false;
            const visibleValues = Array.from(select.options)
                .filter(option => !option.disabled && !option.hidden && option.style.display !== 'none')
                .map(option => option.value);
            return visibleValues.join(',') === expectedProviders.join(',');
        }""",
        arg=expected_providers,
    )

    mock_page.locator("#voiceProvider-dropdown-trigger").click()
    values = mock_page.locator("#voiceProvider-menu .api-provider-dropdown-option").evaluate_all(
        "(nodes) => nodes.map(node => node.dataset.value)"
    )
    assert values == expected_providers


@pytest.mark.frontend
def test_voice_clone_labels_open_custom_dropdowns(mock_page: Page, running_server: str):
    route_voice_clone_region_dependencies(
        mock_page, {"success": True, "is_mainland_china": True, "ip_country": "CN"}
    )
    mock_page.goto(f"{running_server}/voice_clone")
    for field, selector in (
        ("voiceProvider", 'label[data-i18n="api.providerLabel"]'),
        ("refLanguage", "#refLanguageLabel"),
    ):
        trigger = mock_page.locator(f"#{field}-dropdown-trigger")
        expect(trigger).to_be_visible()
        label = mock_page.locator(selector)
        label.click()
        expect(trigger).to_have_accessible_name(label.inner_text().strip())
        expect(trigger).to_have_attribute("aria-expanded", "true")
        expect(mock_page.locator(f"#{field}-menu")).to_be_visible()
        mock_page.keyboard.press("Escape")
        expect(trigger).to_be_focused()


@pytest.mark.frontend
@pytest.mark.parametrize("width,height", [(1507, 1044), (1280, 720), (390, 844)])
def test_voice_night_constellation(mock_page: Page, running_server: str, monkeypatch, width, height):
    provider = next(p for p in VOICE_CLONE_API_PROVIDERS_RESPONSE["tts_providers"] if p["key"] == "cosyvoice")
    monkeypatch.setitem(provider, "voice_management", {"manual_import": True})
    route_voice_clone_region_dependencies(mock_page, {"success": True, "is_mainland_china": True})
    mock_page.set_viewport_size({"width": width, "height": height})
    mock_page.emulate_media(reduced_motion="no-preference")
    mock_page.add_init_script("localStorage.setItem('neko-dark-mode', 'true')")
    voices = {key: {"display_name": name} for key, name in (
        ("yui", "YUI（中文）"), ("playful", "俏皮女孩"), ("cute", "可爱女孩"),
    )}
    mock_page.route("**/api/characters", lambda r: r.fulfill(json={"猫娘": {"YUI": {"voice_id": "yui"}}}))
    mock_page.route("**/api/characters/voices", lambda r: r.fulfill(json={"voices": voices}))
    with mock_page.expect_response("**/assets/voice/orbit-night.webp*") as background:
        mock_page.goto(f"{running_server}/voice_clone?lanlan_name=YUI")
    assert background.value.ok
    expect(mock_page.locator("#voice-wave")).to_be_in_viewport()
    expect(mock_page.locator(".voice-list-item.selected")).to_be_visible()
    star = mock_page.locator(".voice-constellation i").first
    bounds = star.bounding_box()
    assert bounds
    mock_page.mouse.move(bounds["x"] + bounds["width"] / 2, bounds["y"] + bounds["height"] / 2)
    expect(mock_page.locator(".voice-constellation .is-lit").first).to_be_visible()
    expect(mock_page.locator(".voice-constellation .is-lit")).to_have_count(0)


@pytest.mark.frontend
def test_voice_settings_clicks_pulse_wave(mock_page: Page, running_server: str, monkeypatch):
    provider = next(p for p in VOICE_CLONE_API_PROVIDERS_RESPONSE["tts_providers"] if p["key"] == "cosyvoice")
    monkeypatch.setitem(provider, "voice_management", {"manual_import": True})
    route_voice_clone_region_dependencies(mock_page, {"success": True, "is_mainland_china": True})
    mock_page.route("**/api/characters/remote_voices**", lambda route: route.fulfill(json={"success": False}))
    mock_page.emulate_media(reduced_motion="no-preference")
    mock_page.goto(f"{running_server}/voice_clone")
    pulse = mock_page.locator("#voice-wave.is-pulsing")
    for selector in ("#voiceProvider-dropdown-trigger", "#refLanguage-dropdown-trigger", "#prefix", "#importExistingVoice"):
        expect(pulse).to_have_count(0)
        mock_page.locator(selector).click()
        expect(pulse).to_have_count(1)
        mock_page.keyboard.press("Escape")
    expect(pulse).to_have_count(0)
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.locator("#prefix").click()
    expect(pulse).to_have_count(0)


@pytest.mark.frontend
def test_doubao_tts_keybook_key_counts_as_clone_api_key(mock_page: Page, running_server: str):
    route_voice_clone_region_dependencies(
        mock_page,
        {
            "success": True,
            "steam_language": "schinese",
            "i18n_language": "zh-CN",
            "ip_country": "CN",
            "is_mainland_china": True,
        },
    )

    mock_page.goto(f"{running_server}/voice_clone")
    mock_page.wait_for_load_state("domcontentloaded")
    mock_page.wait_for_function("typeof cfgHasCloneProviderKey === 'function'")

    has_key = mock_page.evaluate(
        """() => cfgHasCloneProviderKey({
            ttsProvider: '',
            ttsModelProvider: '',
            ttsModelApiKey: '',
            assistApiKeyDoubaoTts: 'doubao-speech-key',
            assistApiKeyDoubao: ''
        }, 'doubao_tts')"""
    )

    assert has_key is True


@pytest.mark.frontend
def test_doubao_tts_clone_key_check_matches_backend_routing(mock_page: Page, running_server: str):
    route_voice_clone_region_dependencies(
        mock_page,
        {
            "success": True,
            "steam_language": "schinese",
            "i18n_language": "zh-CN",
            "ip_country": "CN",
            "is_mainland_china": True,
        },
    )

    mock_page.goto(f"{running_server}/voice_clone")
    mock_page.wait_for_load_state("domcontentloaded")
    mock_page.wait_for_function("typeof cfgHasCloneProviderKey === 'function'")

    assert mock_page.evaluate(
        """() => cfgHasCloneProviderKey({
            ttsModelProvider: '',
            ttsModelApiKey: '',
            assistApiKeyDoubaoTts: '',
            assistApiKeyDoubao: 'doubao-chat-key'
        }, 'doubao_tts')"""
    ) is False
    assert mock_page.evaluate(
        """() => cfgHasCloneProviderKey({
            ttsModelProvider: 'doubao_tts',
            ttsModelApiKey: 'doubao-speech-key',
            assistApiKeyDoubaoTts: '',
            assistApiKeyDoubao: ''
        }, 'doubao_tts')"""
    ) is False
    assert mock_page.evaluate(
        """() => cfgHasCloneProviderKey({
            ttsModelProvider: '',
            ttsModelApiKey: '',
            assistApiKeyDoubaoTts: 'doubao-speech-key',
            assistApiKeyDoubao: ''
        }, 'doubao_tts')"""
    ) is True


@pytest.mark.frontend
def test_voice_clone_localizes_free_api_native_voice_labels(mock_page: Page, running_server: str):
    """English UI must not leak backend Chinese provider or native voice names."""
    mock_page.add_init_script(
        """
        localStorage.setItem('neko_tutorial_voice_clone', 'true');
        localStorage.setItem('i18nextLng', 'en');
        """
    )
    mock_page.route(
        "**/api/config/steam_language",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({
                "success": True,
                "steam_language": "english",
                "i18n_language": "en",
                "ip_country": "US",
                "is_mainland_china": False,
            }),
        ),
    )
    mock_page.route(
        "**/api/config/page_config",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"success": True, "lanlan_name": "test-lanlan"}),
        ),
    )
    mock_page.route(
        "**/api/config/steam_language",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({
                "success": True,
                "uiLanguage": None,
                "steam_language": "english",
                "i18n_language": "en",
                "ip_country": "US",
            }),
        ),
    )
    mock_page.route(
        "**/api/config/core_api",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({
                "success": True,
                "enableCustomApi": False,
                "ttsModelUrl": "",
                "assistApiKeyQwen": "test-qwen-key",
            }),
        ),
    )
    mock_page.route(
        "**/api/config/api_providers",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(VOICE_CLONE_API_PROVIDERS_RESPONSE),
        ),
    )
    mock_page.route(
        "**/api/characters/voices",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({
                "voices": {"custom01": {"prefix": "Custom Voice", "created_at": "2026-01-01T00:00:00Z"}},
                "free_voices": {},
                "pinned_voices": [],
                "native_voices": {
                    "qingchunshaonv": {
                        "prefix": "青春少女",
                        "display_name": "青春少女",
                        "provider": "free",
                        "provider_label": "免费 API",
                    },
                    "wenrounansheng": {
                        "prefix": "温柔男声",
                        "display_name": "温柔男声",
                        "provider": "free",
                        "provider_label": "免费 API",
                    },
                },
            }),
        ),
    )

    mock_page.goto(f"{running_server}/voice_clone")
    mock_page.wait_for_load_state("domcontentloaded")
    mock_page.wait_for_function(
        """() => {
            const text = document.querySelector('#voice-list-container')?.innerText || '';
            return text.includes('Youthful Girl') && text.includes('Gentle Male Voice');
        }"""
    )

    text = mock_page.locator("#voice-list-container").inner_text()
    assert "Free API Native Voices" in text
    assert "Youthful Girl" in text
    assert "Gentle Male Voice" in text
    assert "免费 API" not in text
    assert "青春少女" not in text
    assert "温柔男声" not in text


@pytest.mark.frontend
def test_voice_clone_api_settings_entries_deeplink_keybook_provider(
    mock_page: Page, running_server: str
):
    """All four Go to API Settings entry points on /voice_clone pass the mapped Key Book provider."""
    try:
        route_voice_clone_region_dependencies(
            mock_page,
            {
                "success": True,
                "steam_language": "english",
                "i18n_language": "en",
                "ip_country": "US",
                "is_mainland_china": False,
            },
        )
        mock_page.route(
            "**/api/config/core_api",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "success": True,
                    "enableCustomApi": False,
                    "ttsModelUrl": "",
                }),
            ),
        )
        mock_page.route(
            "**/api/characters/remote_voices/context*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "success": True,
                    "provider": "elevenlabs",
                    "configured": False,
                    "capabilities": {"list": False, "import": False, "overwrite": False},
                    "context_token": "tok_test",
                }),
            ),
        )
        mock_page.goto(f"{running_server}/voice_clone")
        mock_page.wait_for_load_state("domcontentloaded")
        mock_page.wait_for_function("() => document.querySelector('#voiceProvider option[value=\"elevenlabs\"]') && !document.querySelector('#voiceProvider option[value=\"elevenlabs\"]').disabled")
        mock_page.wait_for_selector("#noApiModal", state="visible", timeout=5000)

        mock_page.evaluate("""() => {
            window.__openedApiSettings = [];
            window.__postedApiSettingsMessages = [];
            window.openOrFocusWindow = function (url, name, features) {
                window.__openedApiSettings.push({ url, name, features });
                return {
                    focus() {},
                    postMessage(payload, origin) {
                        window.__postedApiSettingsMessages.push({ payload, origin });
                    },
                };
            };
            const sel = document.getElementById('voiceProvider');
            sel.value = 'elevenlabs';
            sel.dispatchEvent(new Event('change', { bubbles: true }));
        }""")

        # 1. #noApiModal primary button (dismisses the modal overlay first)
        mock_page.click(".no-api-modal-btn")
        expect(mock_page.locator("#noApiModal")).to_be_hidden(timeout=5000)
        # 2. Header "Go to API Settings" button
        mock_page.click(".goto-api-settings-btn")
        # 3. #provider-notice banner click
        mock_page.evaluate("() => { const n = document.getElementById('provider-notice'); n.style.display = 'block'; n.click(); }")
        # 4. RemoteVoiceManager missing-key "Go to API Settings" button
        mock_page.evaluate("() => { window.RemoteVoiceManager.openImport(); }")
        mock_page.wait_for_selector(".remote-voice-dialog", timeout=5000)
        mock_page.evaluate("""() => {
            const buttons = Array.from(document.querySelectorAll('.remote-voice-dialog button.remote-voice-link'));
            buttons[buttons.length - 1].click();
            window.RemoteVoiceManager.close();
        }""")

        # 5. vllm_omni should not attach a bogus keybook provider
        mock_page.evaluate("""() => {
            const sel = document.getElementById('voiceProvider');
            sel.value = 'vllm_omni';
            sel.dispatchEvent(new Event('change', { bubbles: true }));
        }""")
        mock_page.click(".goto-api-settings-btn")

        opened = mock_page.evaluate("() => window.__openedApiSettings")
        assert len(opened) == 5
        for idx in range(4):
            assert opened[idx]["url"] == "/api_key?focus=key_book&provider=elevenlabs"
        assert opened[4]["url"] == "/api_key?focus=key_book"

        mock_page.wait_for_function(
            """() => {
                const payloads = window.__postedApiSettingsMessages.map(m => m.payload);
                return payloads.some(p => p.type === 'focus_api_key_book' && p.providerKey === 'elevenlabs')
                    && payloads.some(p => p.type === 'focus_api_key_book' && !('providerKey' in p));
            }""",
            timeout=3000,
        )
        posted = mock_page.evaluate("() => window.__postedApiSettingsMessages.map(m => m.payload)")
        eleven_payloads = [p for p in posted if p.get("type") == "focus_api_key_book" and p.get("providerKey") == "elevenlabs"]
        vllm_payloads = [p for p in posted if p.get("type") == "focus_api_key_book" and "providerKey" not in p]
        assert eleven_payloads and all(isinstance(p.get("requestId"), str) and p["requestId"] for p in eleven_payloads)
        assert vllm_payloads and all(isinstance(p.get("requestId"), str) and p["requestId"] for p in vllm_payloads)
    finally:
        mock_page.unroute("**/api/config/steam_language")
        mock_page.unroute("**/api/config/api_providers")
        mock_page.unroute("**/api/config/core_api")
        mock_page.unroute("**/api/characters/remote_voices/context*")
