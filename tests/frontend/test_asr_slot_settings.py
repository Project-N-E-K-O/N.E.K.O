import json

import pytest
from playwright.sync_api import expect

MASK = "__NEKO_SECRET_MASKED__"


def _open_screen(page, view):
    """Show one screen of the one-screen-per-step page without waiting for the swap animation.

    The page opens on its home screen; the form lives behind it: "key" holds the two
    provider dropdowns and their keys, "plans" the subscriptions, "advanced" the key
    book, the per-feature models, the TTS switch and the plugin link.
    """
    page.wait_for_function("() => !!window.nekoAiServiceHome")
    page.evaluate("view => window.nekoAiServiceHome.show(view, { instant: true })", view)
    page.wait_for_selector(f'#ai-main[data-view="{view}"]', state="attached", timeout=5000)


def _open(mock_page, running_server, core_api):
    mock_page.add_init_script("localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.route("**/api/config/core_api", lambda route: route.fulfill(json=core_api))
    mock_page.goto(running_server + "/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    # The speech-recognition card and the key book are both on the advanced screen.
    _open_screen(mock_page, "advanced")


@pytest.mark.frontend
def test_asr_slot_real_page_round_trip(mock_page, running_server):
    _open(mock_page, running_server, {
        "success": True, "coreApi": "free", "assistApi": "free",
        "api_key": "free-access", "enableCustomApi": True,
        "asrModelProvider": "custom", "asrModelTransport": "request",
        "asrModelUrl": "http://lan-box:8081/v1", "asrModelId": "gigaam-v3", "asrModelApiKey": MASK,
        "asrSlotActive": True, "asrSlotProvider": "custom", "asrSlotAvailability": "implemented",
    })
    mock_page.wait_for_function("document.getElementById('asrModelProvider').value === 'custom'")

    # The dropdown is built from the server's vendor list, follow first.
    served = mock_page.evaluate("fetch('/api/config/api_providers').then(r => r.json())")
    options = mock_page.evaluate(
        "Array.from(document.getElementById('asrModelProvider').options).map(o => o.value)"
    )
    vendors = [entry["key"] for entry in served["asr_slot_vendors"]]
    assert options[0] == "follow_core"
    assert [v for v in options[1:] if v in vendors] == [
        v for v in vendors if v in options
    ]
    assert "custom" in options

    state = mock_page.evaluate("asrSlotSettingsPayload()")
    assert state == {
        "asrModelProvider": "custom", "asrModelTransport": "request",
        "asrModelUrl": "http://lan-box:8081/v1", "asrModelId": "gigaam-v3", "asrModelApiKey": MASK,
    }

    # Moving the endpoint while the saved key is masked is refused before the POST.
    posts = []
    mock_page.route(
        "**/api/config/core_api",
        lambda route: posts.append(route.request.post_data) or route.fulfill(json={"success": True})
        if route.request.method == "POST" else route.fallback(),
    )
    mock_page.evaluate("""() => {
        const url = document.getElementById('asrModelUrl');
        url.value = 'http://other-box:8081/v1';
        url.dispatchEvent(new Event('input', {bubbles: true}));
    }""")
    assert mock_page.evaluate("validateAsrSlotSettings()")

    # A named vendor: fixed endpoint, Key Book key, no slot key.
    mock_page.evaluate("""() => {
        const select = document.getElementById('asrModelProvider');
        select.value = 'qwen';
        select.dispatchEvent(new Event('change', {bubbles: true}));
    }""")
    qwen = next(entry for entry in served["asr_slot_vendors"] if entry["key"] == "qwen")
    state = mock_page.evaluate("asrSlotSettingsPayload()")
    assert state["asrModelUrl"] == qwen["default_url"]
    assert state["asrModelId"] == qwen["default_model"]
    assert state["asrModelApiKey"] == ""
    assert mock_page.locator("#asrModelApiKey").is_disabled()
    assert mock_page.evaluate("validateAsrSlotSettings()") is None

    # The card follows realtime voice and TTS, sits left of the advanced agent
    # card, and opens full width.
    mock_page.evaluate("""() => {
        document.getElementById('custom-api-options').style.display = 'block';
        document.getElementById('custom-api-container').style.display = 'grid';
    }""")
    mock_page.set_viewport_size({"width": 1280, "height": 1000})
    bounds = mock_page.evaluate("""() => {
        const box = type => document.getElementById(type + '-model-content').parentElement.getBoundingClientRect();
        const a = box('asr'), b = box('agent-advanced'), tts = box('tts');
        return {sameRow: Math.abs(a.top - b.top) < 1, ordered: a.left < b.left, belowTts: a.top > tts.top};
    }""")
    assert bounds == {"sameRow": True, "ordered": True, "belowTts": True}
    mock_page.evaluate("toggleModelConfig('asr')")
    mock_page.wait_for_function("""() => {
        const outer = document.getElementById('custom-api-container').getBoundingClientRect();
        const inner = document.getElementById('asr-model-content').getBoundingClientRect();
        return inner.width > outer.width * 0.8 && inner.left >= outer.left - 1 && inner.right <= outer.right + 1;
    }""")

    # Clearing per-feature models returns the slot to "follow".
    mock_page.evaluate("confirmClearCustomApi()")
    assert mock_page.evaluate("asrSlotSettingsPayload().asrModelProvider") == "follow_core"
    assert json.loads(json.dumps(posts)) == []


_FOLLOW_SLOT = {
    "success": True, "coreApi": "free", "assistApi": "free",
    "api_key": "free-access", "enableCustomApi": True,
    "asrModelProvider": "follow_core", "asrModelTransport": "request",
    "asrModelUrl": "", "asrModelId": "", "asrModelApiKey": "",
}


def _choose_asr_vendor(mock_page, vendor):
    mock_page.evaluate("""vendor => {
        const select = document.getElementById('asrModelProvider');
        select.value = vendor;
        select.dispatchEvent(new Event('change', {bubbles: true}));
    }""", vendor)


def _type_asr_url(mock_page, value):
    mock_page.evaluate("""value => {
        const url = document.getElementById('asrModelUrl');
        url.value = value;
        url.dispatchEvent(new Event('input', {bubbles: true}));
    }""", value)


def _wait_asr_picker(mock_page, *, enabled):
    # The real picker button that initModelIdPicker built next to #asrModelId.
    mock_page.wait_for_function("""enabled => {
        const picker = document.getElementById('asrModelId').closest('.model-id-picker');
        const button = picker && picker.querySelector(':scope > button');
        return !!button && button.disabled === !enabled;
    }""", arg=enabled, timeout=5000)


@pytest.mark.frontend
def test_asr_model_picker_follows_the_slot_on_the_real_page(mock_page, running_server):
    _open(mock_page, running_server, _FOLLOW_SLOT)
    mock_page.wait_for_function("document.getElementById('asrModelProvider').options.length > 1")
    _wait_asr_picker(mock_page, enabled=False)

    _choose_asr_vendor(mock_page, "qwen")
    _wait_asr_picker(mock_page, enabled=True)
    _choose_asr_vendor(mock_page, "follow_core")
    _wait_asr_picker(mock_page, enabled=False)

    _choose_asr_vendor(mock_page, "custom")
    _wait_asr_picker(mock_page, enabled=False)
    _type_asr_url(mock_page, "http://lan-box:8081/v1")
    _wait_asr_picker(mock_page, enabled=True)
    _type_asr_url(mock_page, "")
    _wait_asr_picker(mock_page, enabled=False)


@pytest.mark.frontend
def test_asr_test_result_goes_away_when_its_key_book_key_changes(mock_page, running_server):
    tests = []
    mock_page.route(
        "**/api/config/test_asr_connectivity",
        lambda route: tests.append(json.loads(route.request.post_data)) or route.fulfill(json={"success": True}),
    )
    _open(mock_page, running_server, _FOLLOW_SLOT)
    mock_page.wait_for_selector("#keyBookInput_qwen", state="attached", timeout=10000)
    mock_page.wait_for_selector("#keyBookInput_openai", state="attached", timeout=10000)
    mock_page.evaluate("setMaskedInput(document.getElementById('keyBookInput_qwen'), 'sk-qwen-old')")
    _choose_asr_vendor(mock_page, "qwen")

    mock_page.evaluate("testAsrSlotConnectivity()")
    result = mock_page.locator("#asrSlotTestResult")
    expect(result).to_have_attribute("data-state", "ok")
    assert tests[-1]["api_key"] == "sk-qwen-old"

    mock_page.evaluate("expandAndScrollToKeyBook({providerKey: 'qwen'})")
    # Another vendor's key is not the one this result was for.
    mock_page.locator("#keyBookInput_openai").fill("sk-openai")
    expect(result).to_have_attribute("data-state", "ok")

    mock_page.locator("#keyBookInput_qwen").fill("sk-qwen-new")
    expect(result).to_have_attribute("data-state", "")
    expect(result).to_have_text("")


@pytest.mark.frontend
def test_asr_test_result_goes_away_when_the_core_key_it_used_changes(mock_page, running_server):
    # Core and slot on the same vendor: the Core key reaches the Key Book only
    # after its debounce, written from code with no input event of its own.
    tests = []
    mock_page.route(
        "**/api/config/test_asr_connectivity",
        lambda route: tests.append(json.loads(route.request.post_data)) or route.fulfill(json={"success": True}),
    )
    _open(mock_page, running_server, {
        **_FOLLOW_SLOT, "coreApi": "qwen", "assistApi": "qwen", "api_key": "sk-qwen-old",
    })
    mock_page.wait_for_selector("#keyBookInput_qwen", state="attached", timeout=10000)
    _choose_asr_vendor(mock_page, "qwen")

    mock_page.evaluate("testAsrSlotConnectivity()")
    result = mock_page.locator("#asrSlotTestResult")
    expect(result).to_have_attribute("data-state", "ok")
    assert tests[-1]["api_key"] == "sk-qwen-old"

    # The core key box is on the provider-and-key screen.
    _open_screen(mock_page, "key")
    core_key = mock_page.locator("#apiKeyInput")
    core_key.click()
    core_key.press("Control+A")
    core_key.press_sequentially("sk-qwen-new")
    expect(result).to_have_attribute("data-state", "")
    expect(result).to_have_text("")
    assert mock_page.evaluate("getEffectiveAssistKey('qwen', null, {useTokenPlan: false})") == "sk-qwen-new"
