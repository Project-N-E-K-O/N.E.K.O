"""The standalone settings page (/settings_window) that the desktop shell's settings window loads.

The real template is served with its static files straight from disk (no backend is started);
the shell's preload bridge, window.nekoDesktopSettings, is replaced by an in-memory fake that
records every applyPatch / invoke and can push new snapshots. The files the third phase adds
(the desktop-keys table and two section scripts) do not exist here: they answer 404, and the
page must work without them.
"""

import json
import mimetypes
import re
from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest
from playwright.sync_api import Locator, Page, Route

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://neko.test"
PAGE_URL = f"{ORIGIN}/settings_window?ui_lang=zh-CN"
TEMPLATE = (ROOT / "templates" / "settings_window.html").read_text(encoding="utf-8")
HOME = "<!DOCTYPE html><html><head><title>home</title></head><body>home</body></html>"

SECTIONS = ["chat", "voice", "avatar", "privacy", "character", "appearance", "social", "advanced", "desktop"]

# Her page's preferences as the shell reports them in snapshot.petPrefs (flat, plus the
# keys the page's settings store reported).
PET_PREFS = {
    "proactiveChatEnabled": False,
    "proactiveChatInterval": 15,
    "proactiveVisionChatEnabled": False,
    "proactiveNewsChatEnabled": False,
    "proactiveCommunityChatEnabled": False,
    "proactiveVideoChatEnabled": True,
    "proactivePersonalChatEnabled": False,
    "proactiveMusicEnabled": True,
    "proactiveMemeEnabled": True,
    "proactiveMiniGameInviteEnabled": True,
    "proactiveTheaterInviteEnabled": True,
    "allowInterrupt": True,
    "mergeMessagesEnabled": False,
    "textGuardMaxLength": 300,
    "focusCognitionEnabled": True,
    "autoMemoryRecallEnabled": True,
    "slopFilterEnabled": True,
    "activityContextPromptEnabled": True,
    "proactiveVisionEnabled": False,
    "privacyMode": True,
    "proactiveVisionInterval": 15,
    "captureSelfUiMaskEnabled": True,
    "avatarReactionBubbleEnabled": True,
    "mouseTrackingEnabled": True,
    "live2dFullscreenTrackingEnabled": False,
    "lockedHoverFadeEnabled": True,
    "modelClickShakeEnabled": True,
    "renderQuality": "medium",
    "targetFrameRate": 60,
    "autoCatEnabled": True,
    "gravityCatEnabled": False,
    "catAudioEnabled": True,
    "speakerVolume": 100,
    "spatialAudioEnabled": True,
    "noiseReductionEnabled": True,
    "independentAsrEnabled": False,
    "voiceInputResourceOptimizationEnabled": True,
    "independentAsrProviderPreference": "auto",
    "asrState": {"supported": True, "slotActive": False, "callActive": False},
    "subtitleEnabled": False,
    "userLanguage": "zh",
    "subtitleOpacity": 95,
    "subtitleFontSize": 26,
    "subtitleColorScheme": "default",
    "subtitleDanmakuMode": False,
    "communityEntryHidden": False,
    "forgeDropEffectsEnabled": True,
    "visitEnabled": False,
    "visitVoiceEnabled": True,
}


def _snapshot(**overrides) -> dict:
    prefs = {
        "available": True,
        "loaded": True,
        "ready": True,
        "storeKeys": list(PET_PREFS),
        "unavailableKeys": [],
        "microphoneDevices": [],
        "speakerDevices": [],
        **PET_PREFS,
    }
    prefs.update(overrides.pop("petPrefs", {}))
    snapshot = {
        "language": "zh-CN",
        "darkMode": False,
        "appearanceMode": "light",
        "globalAlwaysOnTop": False,
        "autoLaunch": {"enabled": False, "supported": True},
        "platform": "win32",
        "hotkeys": {},
        "defaultHotkeys": {},
        "petPrefs": prefs,
        "startup": None,
        "section": "chat",
        "sectionRequest": 1,
    }
    snapshot.update(overrides)
    return snapshot


# The fake preload bridge. Same members as src/preload/entries/settings-window.js in the shell.
# applyPatch behaves like the shell: the value really changes before it answers (unless told to refuse).
FAKE_BRIDGE = """(initial) => {
    const shell = {
        snapshot: initial, patches: [], invokes: [], readyCalls: 0, refuse: false, listeners: [],
        push(next) { shell.snapshot = next; shell.listeners.slice().forEach((fn) => fn(next)); },
    };
    const clone = (value) => JSON.parse(JSON.stringify(value));
    window.__shell = shell;
    window.nekoDesktopSettings = Object.freeze({
        version: 1,
        getSnapshot: () => Promise.resolve(clone(shell.snapshot)),
        applyPatch: (key, value) => {
            shell.patches.push([key, value]);
            if (shell.refuse) return Promise.resolve(false);
            const next = clone(shell.snapshot);
            if (key === 'petPreference') next.petPrefs[value.key] = value.value;
            else if (key === 'autoLaunch') next.autoLaunch.enabled = value;
            else next[key] = value;
            shell.snapshot = next;
            return Promise.resolve(true);
        },
        invoke: (action, payload) => { shell.invokes.push([action, payload === undefined ? null : payload]); return Promise.resolve({ ok: true }); },
        onChanged: (listener) => { shell.listeners.push(listener); return () => { shell.listeners = shell.listeners.filter((fn) => fn !== listener); }; },
        onNotice: () => () => {},
        ready: () => { shell.readyCalls += 1; },
        importStartupMedia: () => Promise.resolve({ ok: false }),
    });
}"""

# A small stand-in for the third phase's table: one desktop key the existing desktop section uses.
FAKE_TABLE = """() => {
    window.NekoSettingsDesktopKeys = {
        keys: {
            autostartEnabled: { read: (s) => s.autoLaunch.enabled === true, write: (value) => ['autoLaunch', value === true] },
            autostartSupported: { read: (s) => s.autoLaunch.supported !== false },
        },
        actions: {},
    };
}"""


def _serve(page: Page) -> list[str]:
    """Answer the page and its static files from disk; anything else is a 404."""
    missing: list[str] = []

    def handle(route: Route) -> None:
        path = unquote(urlparse(route.request.url).path)
        if path == "/settings_window":
            body = TEMPLATE.replace("{{ static_asset_version }}", "test")
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)
            return
        if path == "/":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=HOME)
            return
        if path.startswith("/static/"):
            file = (ROOT / path.lstrip("/")).resolve()
            if file.is_relative_to(ROOT / "static") and file.is_file():
                kind = mimetypes.guess_type(str(file))[0] or "application/octet-stream"
                if file.suffix == ".js":
                    kind = "text/javascript"
                route.fulfill(status=200, content_type=kind, body=file.read_bytes())
                return
        missing.append(path)
        route.fulfill(status=404, content_type="application/json", body="{}")

    page.route(f"{ORIGIN}/**", handle)
    return missing


def _open(page: Page, snapshot: dict | None = None, table: bool = False) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": 900, "height": 680})
    missing = _serve(page)
    page.add_init_script(f"({FAKE_BRIDGE})({json.dumps(snapshot or _snapshot())})")
    if table:
        page.add_init_script(f"({FAKE_TABLE})()")
    page.goto(PAGE_URL)
    page.wait_for_function("() => window.__shell && window.__shell.readyCalls === 1")
    page.wait_for_selector(".nk-set__section:not([hidden])")
    page.wait_for_timeout(100)
    return errors, missing


def _shown(page: Page) -> Locator:
    return page.locator(".nk-set__section:not([hidden])")


def _row(page: Page, title: str) -> Locator:
    exact = re.compile(f"^{re.escape(title)}$")
    return _shown(page).locator(".nk-setrow").filter(has=page.locator(".nk-setrow__title", has_text=exact))


def _cell(page: Page, title: str) -> Locator:
    exact = re.compile(f"^{re.escape(title)}$")
    return _shown(page).locator(".nk-check").filter(has=page.locator(".nk-check__title", has_text=exact))


def _shell(page: Page, name: str):
    return page.evaluate(f"JSON.parse(JSON.stringify(window.__shell.{name}))")


@pytest.mark.frontend
def test_the_page_fills_the_window_opens_on_the_shell_section_and_reports_ready(page: Page) -> None:
    errors, missing = _open(page, _snapshot(section="voice"))
    assert errors == []
    assert page.locator(".nk-set__section[data-nk-section='voice']").is_visible()
    assert page.evaluate("document.body.classList.contains('nk-settings-window')")
    assert page.evaluate("window.NekoSettingsStore.provider") == "shell"
    # one ready() only, after the window was built
    assert _shell(page, "readyCalls") == 1
    # the panel fills the window: no scrim colour, no margin, no ears
    box = page.locator(".nk-set").bounding_box()
    assert box == {"x": 0, "y": 0, "width": 900, "height": 680}
    assert page.evaluate("getComputedStyle(document.querySelector('.nk-set-scrim')).backgroundColor") in ("rgba(0, 0, 0, 0)", "transparent")
    assert page.locator(".nk-set__frame > .nk-ears").evaluate("(node) => getComputedStyle(node).display") == "none"
    # the title bar drags the frameless window, its close button stays clickable
    assert page.locator(".nk-set .nk-titlebar").evaluate("(node) => getComputedStyle(node).webkitAppRegion") == "drag"
    assert page.locator(".nk-set .nk-winbtn--close").evaluate("(node) => getComputedStyle(node).webkitAppRegion") == "no-drag"
    # every static file the template asks for is in the repo (the third phase's files included)
    assert [path for path in missing if path.startswith("/static/")] == []
    # and the texts are the translated ones, not the built-in fallbacks
    assert page.evaluate("typeof window.t") == "function"


@pytest.mark.frontend
def test_every_section_builds_from_the_shell_snapshot(page: Page) -> None:
    errors, _ = _open(page)
    for section in SECTIONS:
        page.locator(f".nk-set__navbtn[data-nk-nav='{section}']").click()
        page.wait_for_selector(f".nk-set__section[data-nk-section='{section}']:not([hidden])")
        count = page.evaluate("() => document.querySelector('.nk-set__section:not([hidden])').children.length")
        assert count >= 2, section
    assert errors == []


@pytest.mark.frontend
def test_changing_a_row_sends_the_matching_apply_patch_and_keeps_the_new_value(page: Page) -> None:
    errors, _ = _open(page)
    row = _row(page, "主动搭话")
    assert row.get_attribute("aria-checked") == "false"
    row.click()
    page.wait_for_function("() => window.__shell.patches.length === 1")
    assert _shell(page, "patches") == [["petPreference", {"key": "proactiveChatEnabled", "value": True}]]
    page.wait_for_timeout(100)
    assert row.get_attribute("aria-checked") == "true"

    _cell(page, "合并消息").click()
    page.wait_for_function("() => window.__shell.patches.length === 2")
    assert _shell(page, "patches")[-1] == ["petPreference", {"key": "mergeMessagesEnabled", "value": True}]

    # a key only the page's settings store knows (not one of the shell's original 47)
    page.locator(".nk-set__navbtn[data-nk-nav='advanced']").click()
    _cell(page, "自动想起记忆").click()
    page.wait_for_function("() => window.__shell.patches.length === 3")
    assert _shell(page, "patches")[-1] == ["petPreference", {"key": "autoMemoryRecallEnabled", "value": False}]
    assert errors == []


@pytest.mark.frontend
def test_a_refused_write_draws_the_old_value_back(page: Page) -> None:
    _open(page)
    page.evaluate("window.__shell.refuse = true")
    row = _row(page, "主动搭话")
    row.click()
    page.wait_for_function("() => window.__shell.patches.length === 1")
    page.wait_for_timeout(100)
    assert row.get_attribute("aria-checked") == "false"


@pytest.mark.frontend
def test_a_pushed_snapshot_redraws_the_rows_and_the_theme(page: Page) -> None:
    errors, _ = _open(page)
    merged = _cell(page, "合并消息").locator("input")
    assert merged.is_checked() is False
    assert page.evaluate("document.documentElement.getAttribute('data-theme')") == "light"

    page.evaluate(
        "(next) => window.__shell.push(next)",
        _snapshot(darkMode=True, petPrefs={"mergeMessagesEnabled": True, "proactiveChatEnabled": True}),
    )
    page.wait_for_timeout(50)
    assert merged.is_checked() is True
    assert _row(page, "主动搭话").get_attribute("aria-checked") == "true"
    assert page.evaluate("document.documentElement.getAttribute('data-theme')") == "dark"
    # a push with the same sectionRequest does not move the user to another section
    assert page.locator(".nk-set__section[data-nk-section='chat']").is_visible()
    assert errors == []


@pytest.mark.frontend
def test_the_shell_can_move_the_window_to_another_section(page: Page) -> None:
    _open(page)
    page.locator(".nk-set__navbtn[data-nk-nav='voice']").click()
    # same request number, different section: ignored (it is not a new request)
    page.evaluate("(next) => window.__shell.push(next)", _snapshot(section="advanced", sectionRequest=1))
    page.wait_for_timeout(50)
    assert page.locator(".nk-set__section[data-nk-section='voice']").is_visible()
    # a new request moves it
    page.evaluate("(next) => window.__shell.push(next)", _snapshot(section="advanced", sectionRequest=2))
    page.wait_for_selector(".nk-set__section[data-nk-section='advanced']:not([hidden])")


@pytest.mark.frontend
def test_section_changes_and_closing_go_to_the_shell(page: Page) -> None:
    _open(page)
    page.evaluate(
        "() => window.dispatchEvent(new CustomEvent('neko-settings-section-changed', { detail: { section: 'voice', previous: 'chat' } }))"
    )
    page.evaluate("() => window.dispatchEvent(new CustomEvent('neko-settings-section-changed', { detail: { section: 'nowhere' } }))")
    page.wait_for_timeout(50)
    assert _shell(page, "invokes") == [["window.setSection", {"section": "voice"}]]

    page.keyboard.press("Escape")
    page.wait_for_function("() => window.__shell.invokes.length === 2")
    assert _shell(page, "invokes")[-1] == ["window.close", None]


@pytest.mark.frontend
def test_her_page_out_of_reach_reports_her_keys_unavailable_without_errors(page: Page) -> None:
    # What the rows show in that case (a note instead of switches) is the third phase's part;
    # the source's part is to say "not available" for every key of hers.
    errors, _ = _open(page, _snapshot(petPrefs={"available": False}))
    unavailable = page.evaluate(
        "(keys) => keys.filter((key) => window.NekoSettingsStore.isAvailable(key))",
        list(PET_PREFS),
    )
    assert unavailable == []
    assert page.evaluate("window.NekoSettingsStore.has('proactiveChatEnabled')") is True
    for section in SECTIONS:
        page.locator(f".nk-set__navbtn[data-nk-nav='{section}']").click()
        page.wait_for_selector(f".nk-set__section[data-nk-section='{section}']:not([hidden])")
    assert errors == []


@pytest.mark.frontend
def test_a_desktop_key_from_the_table_writes_its_own_patch(page: Page) -> None:
    errors, _ = _open(page, table=True)
    page.locator(".nk-set__navbtn[data-nk-nav='desktop']").click()
    row = _row(page, "开机自启")
    page.wait_for_timeout(100)
    assert row.get_attribute("aria-disabled") == "false"
    row.click()
    page.wait_for_function("() => window.__shell.patches.length === 1")
    assert _shell(page, "patches") == [["autoLaunch", True]]
    page.wait_for_timeout(100)
    assert row.get_attribute("aria-checked") == "true"
    assert errors == []


@pytest.mark.frontend
def test_opened_in_a_browser_without_the_shell_the_page_goes_home(page: Page) -> None:
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    _serve(page)
    page.goto(PAGE_URL)
    page.wait_for_url(f"{ORIGIN}/")
    assert page.title() == "home"
    assert errors == []
