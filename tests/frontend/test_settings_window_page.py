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
from playwright.sync_api import Browser, Locator, Page, Route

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
    "avatarBubbleTextEnabled": True,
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
    "powerEntryHidden": False,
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
    let resolveReady;
    const readyPromise = new Promise((resolve) => { resolveReady = resolve; });
    const shell = {
        snapshot: initial, patches: [], invokes: [], readyCalls: 0, refuse: false, listeners: [],
        readyPromise,
        push(next) { shell.snapshot = next; shell.listeners.slice().forEach((fn) => fn(next)); },
    };
    const clone = (value) => JSON.parse(JSON.stringify(value));
    window.__shell = shell;
    window.nekoDesktopSettings = Object.freeze({
        version: 1,
        getSnapshot: () => {
            if (window.__snapshotGate) return window.__snapshotGate.then(() => clone(shell.snapshot));
            return Promise.resolve(clone(shell.snapshot));
        },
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
        ready: () => {
            shell.readyCalls += 1;
            resolveReady();
        },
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
    # Older shells have no native controls bridge.
    assert page.locator(".nk-titlebar__ctl button").count() == 1
    assert page.locator(".nk-set .nk-winbtn--close").evaluate("(node) => getComputedStyle(node).webkitAppRegion") == "no-drag"
    # every static file the template asks for is in the repo (the third phase's files included)
    assert [path for path in missing if path.startswith("/static/")] == []
    # and the texts are the translated ones, not the built-in fallbacks
    assert page.evaluate("typeof window.t") == "function"


@pytest.mark.frontend
def test_settings_title_bar_controls_the_desktop_window(page: Page) -> None:
    page.add_init_script("""{
        let pinned = true, maximized = false;
        window.nekoWindowControl = {
            getPinState: async () => ({ available: true, pinned }),
            togglePin: async () => {
                pinned = !pinned;
                return { available: true, pinned };
            },
            minimize: async () => { window.__minimized = true; },
            maximize: async () => {
                maximized = !maximized;
                return { ok: true, isMaximized: maximized };
            },
            isMaximized: async () => maximized,
        };
    }""")
    errors, _ = _open(page)
    controls = page.locator(".nk-titlebar .neko-window-controls")
    buttons = controls.locator("button")
    assert buttons.evaluate_all(
        """nodes => nodes.map(node => node.querySelector('svg').dataset.nkIcon)"""
    ) == ["pin", "win-min", "win-max", "x"]
    assert buttons.evaluate_all(
        """nodes => nodes.every(node => getComputedStyle(node).webkitAppRegion === 'no-drag'
            && node.offsetWidth === 30 && node.offsetHeight === 30 && node.getAttribute('aria-label'))"""
    )
    for width in (900, 780):
        page.set_viewport_size({"width": width, "height": 680})
        search = page.locator(".nk-set__searchbox").bounding_box()
        assert search["x"] + search["width"] < controls.bounding_box()["x"]

    pin = controls.locator('[data-neko-window-control="pin"]')
    assert pin.get_attribute("aria-pressed") == "true"
    pin.click()
    assert pin.get_attribute("aria-pressed") == "false"
    controls.locator('[data-neko-window-control="minimize"]').click()
    assert page.evaluate("window.__minimized") is True
    maximize = controls.locator('[data-neko-window-control="maximize"]')
    for icon, label in (("win-restore", "common.restore"), ("win-max", "common.maximize")):
        maximize.click()
        assert maximize.locator("svg:visible").get_attribute("data-nk-icon") == icon
        assert maximize.get_attribute("data-i18n-aria") == label
    controls.locator(".nk-winbtn--close").click()
    assert _shell(page, "invokes") == [["window.close", None]]
    assert errors == []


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
def test_settings_search_only_reports_the_selected_section_to_the_shell(page: Page) -> None:
    errors, _ = _open(page, _snapshot(section="voice"))
    box = page.locator(".nk-titlebar .nk-set__searchbox")
    assert box.evaluate("node => getComputedStyle(node).webkitAppRegion") == "no-drag"
    assert box.locator("kbd").is_visible()
    field = box.bounding_box()
    title = _shown(page).locator(".nk-set__title").bounding_box()
    close = page.locator(".nk-titlebar .nk-winbtn--close").bounding_box()
    assert abs(field["x"] - title["x"]) < 1
    assert field["y"] + field["height"] < title["y"]
    assert field["y"] <= close["y"] < field["y"] + field["height"]
    assert field["x"] + field["width"] < close["x"]
    _row(page, "麦克风").locator(".nk-select").click()
    page.keyboard.press("Control+f")
    search = page.get_by_role("combobox", name="搜索全部设置")
    assert not box.locator("kbd").is_visible()
    search.fill("画质")
    page.wait_for_selector(".nk-select__menu", state="detached")
    search.dispatch_event("keydown", {"key": "Enter", "isComposing": True})
    assert _shown(page).get_attribute("data-nk-section") == "voice"
    assert _shell(page, "invokes") == []
    search.press("Enter")
    assert _shown(page).get_attribute("data-nk-section") == "avatar"
    assert box.locator("kbd").is_visible()
    assert _shell(page, "invokes") == [["window.setSection", {"section": "avatar"}]]
    assert not _shell(page, "patches")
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


@pytest.mark.frontend
def test_inset_shell_frame_and_enter_motion_follow_theme_contract(page: Page, browser: Browser) -> None:
    # 1. 星辉（夜间）：保留 1.5px 描边且不撑大 900x680 尺寸，外壳走纯内发光 nk-edge-ignite-inset，
    #    面板本体零位移原位暗处显影（backwards 结束后不残留 filter），不出现外扩被裁阴影。
    #    入场定时器前冻结模拟时钟，再显式推进 60ms 释放，避免 1400ms 落定定时器在慢 CI 下提前触发。
    errors = _open_with_paused_enter_clock(page, _snapshot(darkMode=True, appearanceMode="dark"))
    assert errors == []
    page.clock.fast_forward(60)
    assert page.evaluate("document.body.classList.contains('nk-settings-window--entered')") is True
    assert page.evaluate("document.body.classList.contains('nk-settings-window--settled')") is False
    box = page.locator(".nk-set").bounding_box()
    assert box == {"x": 0, "y": 0, "width": 900, "height": 680}

    dark_state = page.evaluate("""() => {
        const frame = document.querySelector('.nk-set__frame');
        const panel = document.querySelector('.nk-set');
        const panelStyle = getComputedStyle(panel);
        const afterStyle = getComputedStyle(frame, '::after');
        const shellAnim = frame.getAnimations({ subtree: true }).find((a) => a.animationName === 'nk-edge-ignite-inset');
        let peakShadow = '';
        if (shellAnim) {
            const timing = shellAnim.effect.getComputedTiming();
            shellAnim.pause();
            shellAnim.currentTime = (Number(timing.duration) || 760) * 0.22;
            peakShadow = getComputedStyle(frame, '::after').boxShadow;
            shellAnim.play();
        }
        return {
            strokeToken: panelStyle.getPropertyValue('--nk-stroke').trim(),
            borderTopStyle: panelStyle.borderTopStyle,
            borderTopWidth: panelStyle.borderTopWidth,
            borderTopColor: panelStyle.borderTopColor,
            panelAnimName: panelStyle.animationName,
            panelFillMode: panelStyle.animationFillMode,
            afterRadius: afterStyle.borderRadius,
            afterAnimName: afterStyle.animationName,
            hasShellAnim: Boolean(shellAnim),
            peakShadow,
        };
    }""")
    assert dark_state["strokeToken"] == "1.5px"
    assert dark_state["borderTopStyle"] == "solid"
    assert float(dark_state["borderTopWidth"].removesuffix("px")) >= 1.0
    assert dark_state["borderTopColor"] == "rgba(190, 186, 255, 0.55)"
    assert dark_state["panelAnimName"] == "nk-ignite"
    assert dark_state["panelFillMode"] == "backwards"
    assert dark_state["afterRadius"] == "0px"
    assert dark_state["afterAnimName"] == "nk-edge-ignite-inset"
    assert dark_state["hasShellAnim"] is True
    assert "rgb(255, 208, 116)" in dark_state["peakShadow"]
    # 所有发光层均为 inset，不依赖窗外透明余量
    shadows = [part.strip() for part in re.split(r",(?![^(]*\))", dark_state["peakShadow"]) if part.strip()]
    assert len(shadows) >= 2
    assert all("inset" in part for part in shadows), dark_state["peakShadow"]

    # 2. 黑金配色（夜间底）：自动继承 nk-edge-ignite-inset，且峰值颜色自动切到黑金亮金 #ffe3a0
    bg_state = page.evaluate("""() => {
        document.documentElement.setAttribute('data-nk-palette', 'blackgold');
        const frame = document.querySelector('.nk-set__frame');
        const panel = document.querySelector('.nk-set');
        const shellAnim = frame.getAnimations({ subtree: true }).find((a) => a.animationName === 'nk-edge-ignite-inset');
        let peakShadow = '';
        if (shellAnim) {
            const timing = shellAnim.effect.getComputedTiming();
            shellAnim.pause();
            shellAnim.currentTime = (Number(timing.duration) || 760) * 0.22;
            peakShadow = getComputedStyle(frame, '::after').boxShadow;
            shellAnim.play();
        }
        return {
            borderTopColor: getComputedStyle(panel).borderTopColor,
            afterAnimName: getComputedStyle(frame, '::after').animationName,
            peakShadow,
        };
    }""")
    assert bg_state["borderTopColor"] == "rgba(232, 196, 120, 0.55)"
    assert bg_state["afterAnimName"] == "nk-edge-ignite-inset"
    assert "rgb(255, 227, 160)" in bg_state["peakShadow"]

    # 3. 晴窗（日间）：1.5px 晴空蓝描边，外壳走 nk-sheen 漫斜光且零发光、面板不做整窗位移
    light_ctx = browser.new_context()
    try:
        light_page = light_ctx.new_page()
        errors_light = _open_with_paused_enter_clock(light_page, _snapshot(darkMode=False, appearanceMode="light"))
        assert errors_light == []
        light_page.clock.fast_forward(60)
        assert light_page.evaluate("document.body.classList.contains('nk-settings-window--entered')") is True
        assert light_page.evaluate("document.body.classList.contains('nk-settings-window--settled')") is False
        light_state = light_page.evaluate("""() => {
            const frame = document.querySelector('.nk-set__frame');
            const panel = document.querySelector('.nk-set');
            const panelStyle = getComputedStyle(panel);
            const afterStyle = getComputedStyle(frame, '::after');
            return {
                strokeToken: panelStyle.getPropertyValue('--nk-stroke').trim(),
                borderTopStyle: panelStyle.borderTopStyle,
                borderTopWidth: panelStyle.borderTopWidth,
                borderTopColor: panelStyle.borderTopColor,
                panelAnimName: panelStyle.animationName,
                afterRadius: afterStyle.borderRadius,
                afterAnimName: afterStyle.animationName,
                afterBoxShadow: afterStyle.boxShadow,
            };
        }""")
        assert light_state["strokeToken"] == "1.5px"
        assert light_state["borderTopStyle"] == "solid"
        assert float(light_state["borderTopWidth"].removesuffix("px")) >= 1.0
        assert light_state["borderTopColor"] == "rgb(104, 170, 232)"
        assert light_state["panelAnimName"] == "none"
        assert light_state["afterRadius"] == "0px"
        assert light_state["afterAnimName"] == "nk-sheen"
        assert light_state["afterBoxShadow"] == "none"
    finally:
        light_ctx.close()

    # 4. 减少动效下全部入场动画关闭、直接到位
    rm_ctx = browser.new_context(reduced_motion="reduce")
    try:
        rm_page = rm_ctx.new_page()
        errors_rm = _open_with_paused_enter_clock(rm_page, _snapshot(darkMode=True, appearanceMode="dark"))
        assert errors_rm == []
        rm_state = rm_page.evaluate("""() => {
            const frame = document.querySelector('.nk-set__frame');
            const panel = document.querySelector('.nk-set');
            const titlebar = document.querySelector('.nk-set .nk-titlebar');
            return {
                arming: document.body.classList.contains('nk-settings-window--arming'),
                afterAnim: getComputedStyle(frame, '::after').animationName,
                panelAnim: getComputedStyle(panel).animationName,
                titleAnim: getComputedStyle(titlebar, '::after').animationName,
            };
        }""")
        assert rm_state == {"arming": False, "afterAnim": "none", "panelAnim": "none", "titleAnim": "none"}
    finally:
        rm_ctx.close()


def _open_with_paused_enter_clock(page: Page, snapshot: dict, visibility_script: str | None = None) -> list[str]:
    """Load the page and i18n under a ticking clock, then pause before enter timers are scheduled."""
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": 900, "height": 680})
    page.clock.install(time="2026-01-01T00:00:00Z")
    _serve(page)
    if visibility_script:
        page.add_init_script(visibility_script)
    page.add_init_script("window.__snapshotGate = new Promise((resolve) => { window.__releaseSnapshot = resolve; });")
    page.add_init_script(f"({FAKE_BRIDGE})({json.dumps(snapshot)})")
    page.goto(PAGE_URL)
    page.wait_for_function(
        "() => window.i18n && window.i18n.isInitialized === true"
        " && window.__shell && typeof window.__releaseSnapshot === 'function'"
    )
    page.clock.pause_at("2026-01-01T00:05:00Z")
    page.evaluate("""async () => {
        window.__releaseSnapshot();
        await window.__shell.readyPromise;
    }""")
    return errors


@pytest.mark.frontend
def test_hidden_window_arms_enter_motion_until_visible_and_snapshot_push_does_not_replay(page: Page) -> None:
    errors = _open_with_paused_enter_clock(
        page,
        _snapshot(darkMode=True, appearanceMode="dark"),
        """
            window.__fakeHidden = true;
            Object.defineProperty(document, 'hidden', { configurable: true, get: () => window.__fakeHidden });
            Object.defineProperty(document, 'visibilityState', {
                configurable: true,
                get: () => (window.__fakeHidden ? 'hidden' : 'visible'),
            });
        """,
    )

    # 窗口尚未 show 时：所有入场动画暂停在起始帧（不先全亮再骤暗），且面板保持 opacity: 1
    armed = page.evaluate("""() => {
        const frame = document.querySelector('.nk-set__frame');
        const panel = document.querySelector('.nk-set');
        const section = document.querySelector('.nk-set__section:not([hidden])');
        return {
            arming: document.body.classList.contains('nk-settings-window--arming'),
            entered: document.body.classList.contains('nk-settings-window--entered'),
            afterAnim: getComputedStyle(frame, '::after').animationName,
            afterPlayState: getComputedStyle(frame, '::after').animationPlayState,
            panelPlayState: getComputedStyle(panel).animationPlayState,
            panelFilter: getComputedStyle(panel).filter,
            panelOpacity: getComputedStyle(panel).opacity,
            sectionPlayState: section ? getComputedStyle(section).animationPlayState : null,
        };
    }""")
    assert armed["arming"] is True
    assert armed["entered"] is False
    assert armed["afterAnim"] == "nk-edge-ignite-inset"
    assert armed["afterPlayState"] == "paused"
    assert armed["panelPlayState"] == "paused"
    assert armed["panelFilter"] == "brightness(0.3)"
    assert armed["panelOpacity"] == "1"
    assert armed["sectionPlayState"] == "paused"

    # 壳调用 win.show() 让窗口变为可见：立刻解除 arming 并恢复播放内发光金边
    page.evaluate("""() => {
        window.__fakeHidden = false;
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    released = page.evaluate("""async () => {
        const frame = document.querySelector('.nk-set__frame');
        const panel = document.querySelector('.nk-set');
        const anim = frame.getAnimations({ subtree: true }).find((a) => a.animationName === 'nk-edge-ignite-inset');
        if (anim) {
            await anim.ready;
            window.__firstShellAnim = anim;
        }
        return {
            arming: document.body.classList.contains('nk-settings-window--arming'),
            entered: document.body.classList.contains('nk-settings-window--entered'),
            afterPlayState: getComputedStyle(frame, '::after').animationPlayState,
            panelPlayState: getComputedStyle(panel).animationPlayState,
            startTime: anim ? anim.startTime : null,
        };
    }""")
    assert released["arming"] is False
    assert released["entered"] is True
    assert released["afterPlayState"] == "running"
    assert released["panelPlayState"] == "running"
    assert released["startTime"] is not None

    # 同主题后台快照推送不得重新挂回 arming 或重启外壳金边动画
    page.evaluate("(next) => window.__shell.push(next)", _snapshot(darkMode=True, appearanceMode="dark"))
    after_push = page.evaluate("""() => {
        const frame = document.querySelector('.nk-set__frame');
        const anim = frame.getAnimations({ subtree: true }).find((a) => a.animationName === 'nk-edge-ignite-inset');
        return {
            arming: document.body.classList.contains('nk-settings-window--arming'),
            sameInstance: anim === window.__firstShellAnim,
            startTime: anim ? anim.startTime : null,
        };
    }""")
    assert after_push["arming"] is False
    assert after_push["sameInstance"] is True
    assert after_push["startTime"] == released["startTime"]

    # 首次入场落定（--settled）后在窗口内切换主题：不再重播整窗暗处显影或外壳闪烁
    page.clock.fast_forward(1500)
    assert page.evaluate("document.body.classList.contains('nk-settings-window--settled')") is True
    page.evaluate("(next) => window.__shell.push(next)", _snapshot(darkMode=False, appearanceMode="light"))
    page.evaluate("(next) => window.__shell.push(next)", _snapshot(darkMode=True, appearanceMode="dark"))
    settled_after_switch = page.evaluate("""() => {
        const frame = document.querySelector('.nk-set__frame');
        const panel = document.querySelector('.nk-set');
        return {
            afterAnim: getComputedStyle(frame, '::after').animationName,
            panelAnim: getComputedStyle(panel).animationName,
            panelFilter: getComputedStyle(panel).filter,
        };
    }""")
    assert settled_after_switch == {"afterAnim": "none", "panelAnim": "none", "panelFilter": "none"}
    assert errors == []


@pytest.mark.frontend
def test_hidden_window_enter_fallback_timer_releases_if_visibility_event_is_missed(page: Page) -> None:
    errors = _open_with_paused_enter_clock(
        page,
        _snapshot(darkMode=True, appearanceMode="dark"),
        """
            Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
            Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
        """,
    )
    assert page.evaluate("document.body.classList.contains('nk-settings-window--arming')") is True

    # 400ms 时仍低于 450ms 隐藏态兜底，保持暂停；超过 450ms 即使没收到 visibilitychange / focus 也必须释放暂缓态
    page.clock.fast_forward(400)
    assert page.evaluate("document.body.classList.contains('nk-settings-window--arming')") is True
    page.clock.fast_forward(100)
    assert page.evaluate("document.body.classList.contains('nk-settings-window--entered')") is True
    assert page.evaluate("document.body.classList.contains('nk-settings-window--arming')") is False
    assert errors == []


@pytest.mark.frontend
def test_unfocused_initially_painted_window_waits_for_focus_and_replays_shell_only_after_late_focus(page: Page) -> None:
    # 模拟 Electron 默认 paintWhenInitiallyHidden:true 下的窗口：document.hidden === false 但尚未获焦
    errors = _open_with_paused_enter_clock(
        page,
        _snapshot(darkMode=True, appearanceMode="dark"),
        """
            window.__fakeFocused = false;
            Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
            Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
            document.hasFocus = () => window.__fakeFocused;
        """,
    )

    # 200ms 时仍低于 300ms 未获焦兜底：保持暂停态等待真实 focus
    page.clock.fast_forward(200)
    assert page.evaluate("document.body.classList.contains('nk-settings-window--arming')") is True

    # 超过 300ms 仍未获焦：走兜底先解除暂停；但短窗口期内首次真正获焦应只补播外壳金边与标题流光，不把面板再压暗
    page.clock.fast_forward(150)
    assert page.evaluate("document.body.classList.contains('nk-settings-window--arming')") is False
    assert page.evaluate("document.body.classList.contains('nk-settings-window--entered')") is True

    page.evaluate("""() => {
        window.__fakeFocused = true;
        window.dispatchEvent(new Event('focus'));
    }""")
    replayed = page.evaluate("""() => {
        const frame = document.querySelector('.nk-set__frame');
        const panel = document.querySelector('.nk-set');
        const titlebar = document.querySelector('.nk-set .nk-titlebar');
        return {
            reigniting: document.body.classList.contains('nk-settings-window--reigniting'),
            afterAnim: getComputedStyle(frame, '::after').animationName,
            titleAnim: getComputedStyle(titlebar, '::after').animationName,
            panelAnim: getComputedStyle(panel).animationName,
            panelFilter: getComputedStyle(panel).filter,
        };
    }""")
    assert replayed == {
        "reigniting": True,
        "afterAnim": "nk-edge-ignite-inset",
        "titleAnim": "nk-streak",
        "panelAnim": "none",
        "panelFilter": "none",
    }

    # 补播播完落定后清理 --reigniting 并挂上 --settled
    page.clock.fast_forward(1500)
    assert page.evaluate("document.body.classList.contains('nk-settings-window--reigniting')") is False
    assert page.evaluate("document.body.classList.contains('nk-settings-window--settled')") is True
    assert errors == []
