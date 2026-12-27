"""The settings window fed by another source of values.

The desktop app will show the settings in a window of its own. That window has no
avatar manager and none of the page's globals (appState, saveNEKOSettings, the old
toggle items): the same UI code has to build every section and read and write
through whatever was swapped into NekoSettingsStore.use(). Inside the pet page this
path is never taken, so it is exercised here against a fake source: an in-memory
table whose writes are asynchronous and answered when the test says so.
"""

import re
from pathlib import Path

import pytest
from playwright.sync_api import Locator, Page

from tests.static_app_parts import add_migrated_domain_bundle

ROOT = Path(__file__).resolve().parents[2]
STYLES = [
    ROOT / "static" / "css" / "neko-ui.css",
    ROOT / "static" / "css" / "neko-avatar-menu.css",
]
SCRIPTS = [
    ROOT / "static" / "avatar" / "avatar-ui-icons.js",
    ROOT / "static" / "neko-ui.js",
    ROOT / "static" / "app" / "app-settings-store.js",
    ROOT / "static" / "avatar" / "avatar-ui-menu.js",
    # The sections below the divider register themselves from files of their own. With this
    # fake source only "desktop" shows: shortcuts and "about" need values only the shell has.
    ROOT / "static" / "avatar" / "avatar-ui-menu-app.js",
    ROOT / "static" / "avatar" / "avatar-ui-menu-hotkeys.js",
]

SECTIONS = ["chat", "voice", "avatar", "privacy", "character", "appearance", "social", "advanced", "desktop"]

TOPIC_KEYS = [
    "proactiveVisionChatEnabled",
    "proactiveNewsChatEnabled",
    "proactiveCommunityChatEnabled",
    "proactiveVideoChatEnabled",
    "proactivePersonalChatEnabled",
    "proactiveMusicEnabled",
    "proactiveMemeEnabled",
    "proactiveTheaterInviteEnabled",
]

# What the fake source holds. Features the window must cope without are simply absent:
# edge peek, the two opacities, the yarn ball, the visit crop.
VALUES = {
    "proactiveChatEnabled": False,
    "proactiveChatInterval": 15,
    **{key: False for key in TOPIC_KEYS},
    "allowInterrupt": True,
    "mergeMessagesEnabled": False,
    "textGuardMaxLength": 300,
    "focusCognitionEnabled": True,
    "autoMemoryRecallEnabled": True,
    "slopFilterEnabled": True,
    "activityContextPromptEnabled": True,
    "proactiveVisionEnabled": False,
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
    "speakerMuted": False,
    "sfxVolume": 100,
    "sfxMuted": False,
    "spatialAudioEnabled": True,
    "noiseReductionEnabled": True,
    "microphoneGainDb": 0,
    "selectedMicrophoneId": "",
    "selectedSpeakerId": "",
    "independentAsrEnabled": False,
    "voiceInputResourceOptimizationEnabled": True,
    "independentAsrProviderPreference": "auto",
    "asrState": {
        "supported": True, "slotActive": False, "slotUnavailable": False, "callActive": False,
        "pendingNextCall": False, "blockedThisCall": False, "localAsrAvailable": False,
    },
    "subtitleEnabled": False,
    "userLanguage": "zh",
    "subtitleOpacity": 95,
    "subtitleFontSize": 26,
    "subtitleColorScheme": "default",
    "subtitleDanmakuMode": False,
    "theme": "light",
    "powerEntryHidden": False,
    "communityEntryHidden": False,
    "forgeDropEffectsEnabled": True,
    "visitEnabled": False,
    "visitVoiceEnabled": True,
    "autostartEnabled": False,
    "autostartSupported": False,
}

# An in-memory source with the same shape as the page's own provider. Every write is
# recorded; with `hold` on, a write stays unanswered until the test settles it.
FAKE_SOURCE = """(values) => {
    const fake = {
        values, writes: [], previews: [], pending: [], reads: {}, hold: false,
        settle(ok) {
            const next = fake.pending.shift();
            if (!next) throw new Error('no write is waiting for an answer');
            if (ok) fake.values[next.key] = next.value;
            next.resolve(ok);
        },
    };
    fake.provider = {
        name: 'fake',
        keys: () => Object.keys(fake.values),
        has: (key) => Object.prototype.hasOwnProperty.call(fake.values, key),
        isAvailable: (key) => Object.prototype.hasOwnProperty.call(fake.values, key),
        settlesLater: () => true,
        get: (key) => { fake.reads[key] = (fake.reads[key] || 0) + 1; return fake.values[key]; },
        preview: (key, value) => { fake.previews.push([key, value]); },
        set: (key, value) => {
            fake.writes.push([key, value]);
            return new Promise((resolve) => {
                fake.pending.push({ key, value, resolve });
                if (!fake.hold) fake.settle(true);
            });
        },
        read: () => Promise.resolve(Object.assign({ provider: 'fake' }, fake.values)),
    };
    window.__fake = fake;
    window.NekoSettingsStore.use(fake.provider);
}"""


def _install(page: Page, **overrides) -> list[str]:
    """A blank page with the styles and scripts of the settings window and nothing else of the app."""
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": 1280, "height": 900})
    page.set_content("<body></body>")
    for style in STYLES:
        page.add_style_tag(path=str(style))
    for script in SCRIPTS:
        if script.stem == "app-settings-store":
            add_migrated_domain_bundle(page, "app-settings-store")
        else:
            page.add_script_tag(path=str(script))
    # The page really is bare: this is what the code under test must not lean on.
    assert page.evaluate(
        "['appState', 'live2dManager', 'saveNEKOSettings', 'CHAT_MODE_CONFIG', 'appVolume'].filter((name) => name in window)"
    ) == []
    values = {key: value for key, value in {**VALUES, **overrides}.items() if value is not None}
    page.evaluate(FAKE_SOURCE, values)
    return errors


def _open(page: Page, section: str) -> None:
    page.evaluate("(section) => { window.NekoAvatarMenu.openSettings(null, 'live2d', section); }", section)
    page.wait_for_selector(f".nk-set__section[data-nk-section='{section}']:not([hidden])")
    # Let the entrance animation finish so clicks land where the rows end up. Its length is a
    # theme variable, so wait for the animations themselves rather than a fixed time.
    page.evaluate(
        "() => Promise.all(Array.from(document.querySelectorAll('.nk-set-scrim, .nk-set-scrim *'))"
        ".flatMap((node) => node.getAnimations()).filter((animation) => {"
        " const timing = animation.effect && animation.effect.getComputedTiming();"
        " return timing && Number.isFinite(timing.endTime); })"
        ".map((animation) => animation.finished.catch(() => {})))"
    )
    page.wait_for_timeout(120)


def _shown(page: Page) -> Locator:
    return page.locator(".nk-set__section:not([hidden])")


def _row(page: Page, title: str) -> Locator:
    exact = re.compile(f"^{re.escape(title)}$")
    return _shown(page).locator(".nk-setrow").filter(has=page.locator(".nk-setrow__title", has_text=exact))


def _cell(page: Page, title: str) -> Locator:
    exact = re.compile(f"^{re.escape(title)}$")
    return _shown(page).locator(".nk-check").filter(has=page.locator(".nk-check__title", has_text=exact))


def _titles(page: Page) -> list[str]:
    return page.evaluate(
        """() => Array.from(document.querySelectorAll(
            '.nk-set__section:not([hidden]) .nk-setrow__title, .nk-set__section:not([hidden]) .nk-check__title'
        )).filter((node) => node.getClientRects().length > 0).map((node) => node.textContent.trim())"""
    )


def _writes(page: Page) -> list:
    return page.evaluate("window.__fake.writes")


def _settle(page: Page, ok: bool) -> None:
    page.evaluate("(ok) => window.__fake.settle(ok)", ok)
    page.wait_for_timeout(50)


@pytest.mark.frontend
def test_every_section_builds_without_a_manager_and_the_app_group_sits_below_a_divider(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    built = {}
    for section in SECTIONS:
        page.locator(f".nk-set__navbtn[data-nk-nav='{section}']").click()
        page.wait_for_selector(f".nk-set__section[data-nk-section='{section}']:not([hidden])")
        built[section] = page.evaluate(
            "() => document.querySelector('.nk-set__section:not([hidden])').children.length"
        )
    assert errors == []
    # Each section has at least its big title plus something under it.
    assert all(count >= 2 for count in built.values()), built
    nav = page.evaluate(
        """() => Array.from(document.querySelector('.nk-set__nav').children)
            .filter((node) => !node.classList.contains('nk-scrollhint'))
            .map((node) => node.classList.contains('nk-set__navsep') ? '|' : node.getAttribute('data-nk-nav'))"""
    )
    assert nav == ["chat", "voice", "avatar", "privacy", "character", "appearance", "social", "advanced", "|", "desktop"]
    assert page.locator(".nk-set__navsep").get_attribute("role") == "separator"


@pytest.mark.frontend
def test_settings_search_finds_both_quality_rows_without_changing_any_setting(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    assert page.locator(".nk-set__section").count() == 1
    page.keyboard.press("Control+f")
    search = page.get_by_role("combobox", name="搜索全部设置")
    assert search.evaluate("node => node === document.activeElement")
    search.fill("画质")
    results = page.get_by_role("listbox")
    assert results.locator(".nk-set__result-category").all_text_contents() == ["形象", "喵宇宙"]
    assert _shown(page).get_attribute("data-nk-section") == "chat"
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    assert not results.is_visible()
    assert search.input_value() == ""
    assert _shown(page).get_attribute("data-nk-section") == "social"
    assert _shown(page).locator(".nk-set__match [data-neko-visit-tier]").is_visible()

    page.keyboard.press("Control+f")
    search.fill("画质")
    results.locator(".nk-set__result-title").first.click(position={"x": 5, "y": 8})
    assert _shown(page).get_attribute("data-nk-section") == "avatar"
    assert _shown(page).locator('.nk-set__match .nk-track [aria-checked="true"]:focus').is_visible()
    assert page.locator(".nk-set__section").count() == len(SECTIONS)
    assert _writes(page) == []
    assert errors == []


@pytest.mark.frontend
@pytest.mark.parametrize("title", ["她的音量", "系统音效"])
def test_settings_search_focuses_the_volume_slider_without_toggling_mute(page: Page, title: str) -> None:
    errors = _install(page)
    _open(page, "chat")
    search = page.get_by_role("combobox", name="搜索全部设置")
    search.fill(title)
    search.press("Enter")
    row = _row(page, title)
    assert row.locator("input.nk-slider:focus").is_visible()
    assert _writes(page) == []
    page.keyboard.press("Enter")
    page.keyboard.press("Space")
    assert _writes(page) == []
    page.keyboard.press("Shift+Tab")
    assert row.locator(".nk-mutebtn:focus").is_visible()
    assert errors == []


@pytest.mark.frontend
def test_settings_search_keeps_a_keyboard_marker_after_the_highlight_fades(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    search = page.get_by_role("combobox", name="搜索全部设置")
    search.fill("串门")
    search.press("Enter")
    row = _row(page, "串门")
    assert row.evaluate("node => node.matches(':focus-visible') && getComputedStyle(node).outlineStyle === 'none'")
    _shown(page).locator(".nk-set__match").wait_for(state="detached", timeout=5000)
    assert row.evaluate("node => getComputedStyle(node, '::after').content !== 'none'")
    page.keyboard.press("Tab")
    assert row.evaluate("node => getComputedStyle(node, '::after').content === 'none'")
    assert page.evaluate("document.activeElement.matches(':focus-visible')")
    assert _writes(page) == []
    assert errors == []


@pytest.mark.frontend
def test_settings_search_matches_descriptions_and_skips_unavailable_items(page: Page) -> None:
    errors = _install(page, visitEnabled=None)
    page.set_viewport_size({"width": 390, "height": 640})
    _open(page, "appearance")
    search = page.get_by_role("combobox", name="搜索全部设置")
    field = page.locator(".nk-titlebar .nk-set__search").bounding_box()
    close = page.locator(".nk-titlebar .nk-winbtn--close").bounding_box()
    assert close["y"] + close["height"] <= field["y"]
    assert field["y"] + field["height"] <= page.locator(".nk-set__nav").bounding_box()["y"]
    search.fill("画质")
    results = page.get_by_role("listbox")
    assert results.locator(".nk-set__result-category").all_text_contents() == ["形象"]
    assert results.evaluate("node => node.getBoundingClientRect().right <= innerWidth")
    search.fill("xyz-no-match")
    assert results.get_by_role("status").is_visible()
    search.press("Escape")
    assert not results.is_visible()
    assert _shown(page).get_attribute("data-nk-section") == "appearance"
    search.fill("声音跟着")
    results.get_by_role("option", name=re.compile("空间音频")).click()
    assert _shown(page).get_attribute("data-nk-section") == "voice"
    assert _shown(page).locator(".nk-check.nk-set__match input").is_checked()
    assert _writes(page) == []
    assert errors == []


@pytest.mark.frontend
def test_chat_rows_write_their_own_keys(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")

    _row(page, "主动搭话").click()
    assert _writes(page) == [["proactiveChatEnabled", True]]

    # Without the old topic items there is one cell per topic, in the usual order.
    topics = _shown(page).locator(".nk-topics .nk-check")
    assert topics.count() == len(TOPIC_KEYS)
    page.evaluate("window.__fake.writes.length = 0")
    for index in range(len(TOPIC_KEYS)):
        topics.nth(index).click()
    assert _writes(page) == [[key, True] for key in TOPIC_KEYS]

    page.evaluate("window.__fake.writes.length = 0")
    _cell(page, "允许打断").click()
    _cell(page, "合并消息").click()
    assert _writes(page) == [["allowInterrupt", False], ["mergeMessagesEnabled", True]]
    assert errors == []


@pytest.mark.frontend
def test_a_switch_shows_the_new_value_at_once_and_goes_back_when_the_write_fails(page: Page) -> None:
    _install(page)
    _open(page, "chat")
    page.evaluate("window.__fake.hold = true")
    row = _row(page, "主动搭话")
    cell = _cell(page, "合并消息")
    assert row.get_attribute("aria-checked") == "false"

    row.click()
    cell.click()
    # Not answered yet: both already show what the user picked.
    assert row.get_attribute("aria-checked") == "true"
    assert cell.locator("input").is_checked() is True
    assert page.evaluate("window.__fake.values.proactiveChatEnabled") is False

    _settle(page, False)   # the switch: refused
    _settle(page, True)    # the check cell: accepted
    assert row.get_attribute("aria-checked") == "false"
    assert cell.locator("input").is_checked() is True

    row.click()
    _settle(page, True)
    assert row.get_attribute("aria-checked") == "true"
    assert page.evaluate("window.__fake.values.proactiveChatEnabled") is True


@pytest.mark.frontend
def test_a_step_track_and_a_slider_stay_on_the_new_value_while_the_write_is_out(page: Page) -> None:
    # Re-reading the source right after the write would snap them back to the old value until the answer comes.
    _install(page)
    _open(page, "advanced")
    page.evaluate("window.__fake.hold = true")

    track = _row(page, "回复长度上限")
    track.locator(".nk-track button", has_text=re.compile("^详细$")).click()
    assert track.locator(".nk-track button[aria-checked='true']").inner_text().strip() == "详细"
    _settle(page, False)
    assert track.locator(".nk-track button[aria-checked='true']").inner_text().strip() == "适中"

    slider = _row(page, "感知间隔").locator("input.nk-slider")
    slider.evaluate(
        """(input) => {
            input.value = '60';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.dispatchEvent(new Event('change', { bubbles: true }));
        }"""
    )
    assert slider.input_value() == "60"
    assert _row(page, "感知间隔").locator(".nk-setrow__value").inner_text().strip() == "60 秒"
    _settle(page, True)
    assert slider.input_value() == "60"
    assert _writes(page) == [["textGuardMaxLength", 600], ["proactiveVisionInterval", 60]]


@pytest.mark.frontend
def test_a_value_changed_elsewhere_redraws_its_own_row_and_no_other(page: Page) -> None:
    _install(page)
    _open(page, "chat")
    merged = _cell(page, "合并消息").locator("input")
    assert merged.is_checked() is False

    reads = page.evaluate(
        """() => {
            const fake = window.__fake;
            fake.values.mergeMessagesEnabled = true;
            fake.reads = {};
            window.NekoSettingsStore.notifyExternalChange('mergeMessagesEnabled');
            return Object.assign({}, fake.reads);
        }"""
    )
    assert merged.is_checked() is True
    # The store reads the key once to report it, the row once to redraw. Nothing else was looked at.
    assert set(reads) == {"mergeMessagesEnabled"}

    # "Something changed, not sure what" (settings synced in from elsewhere): everything redraws.
    reads = page.evaluate(
        """() => {
            const fake = window.__fake;
            fake.values.allowInterrupt = false;
            fake.values.proactiveChatEnabled = true;
            fake.reads = {};
            window.NekoSettingsStore.notifyExternalChange();
            return Object.assign({}, fake.reads);
        }"""
    )
    assert _cell(page, "允许打断").locator("input").is_checked() is False
    assert _row(page, "主动搭话").get_attribute("aria-checked") == "true"
    assert {"allowInterrupt", "proactiveChatEnabled", "mergeMessagesEnabled", "proactiveChatInterval"} <= set(reads)


# A stand-in for the pet page's popup manager: even if it still exposes the legacy
# _createSettingsToggleItem builder (kept for tutorial/preview compatibility), the
# declarative in-page settings window must bypass it and bind straight to NekoSettingsStore.
FAKE_LEGACY_MANAGER = """() => {
    window.__legacyBuildCalls = [];
    window.__legacyClicks = [];
    window.__manager = {
        _createSettingsToggleItem(toggle) {
            window.__legacyBuildCalls.push(toggle.id);
            const item = document.createElement('div');
            const checkbox = document.createElement('input');
            checkbox.type = 'checkbox';
            const label = document.createElement('label');
            label.textContent = toggle.label;
            item.append(checkbox, label);
            item._nekoUpdateSettingsToggleStyle = () => { item.dataset.styled = String(checkbox.checked); };
            item.addEventListener('click', () => {
                checkbox.checked = !checkbox.checked;
                window.__legacyClicks.push([toggle.id, checkbox.checked]);
            });
            return item;
        },
    };
}"""


@pytest.mark.frontend
def test_old_toggles_in_the_in_page_window_follow_values_that_change_while_it_is_open(page: Page) -> None:
    # The quick popup is closed while the window is open, so its own catch-up never runs.
    _install(page)
    page.evaluate(FAKE_LEGACY_MANAGER)
    page.evaluate("() => { window.NekoAvatarMenu.openSettings(window.__manager, 'live2d', 'chat'); }")
    page.wait_for_selector(".nk-set__section[data-nk-section='chat']:not([hidden])")
    assert page.evaluate("window.__legacyBuildCalls") == []

    merged_cell = _cell(page, "合并消息")
    interrupt_cell = _cell(page, "允许打断")
    merged = merged_cell.locator("input")
    interrupt = interrupt_cell.locator("input")
    assert merged_cell.get_attribute("id") == "live2d-toggle-merge-messages"
    assert merged_cell.get_attribute("role") is None
    assert merged.get_attribute("id") == "live2d-merge-messages"
    assert merged.get_attribute("data-neko-setting") == "mergeMessagesEnabled"
    assert interrupt_cell.get_attribute("id") == "live2d-toggle-focus-mode"
    assert interrupt_cell.get_attribute("role") is None
    assert interrupt.get_attribute("id") == "live2d-focus-mode"
    assert interrupt.get_attribute("data-neko-setting") == "allowInterrupt"
    assert merged.is_checked() is False
    assert interrupt.is_checked() is True

    page.evaluate(
        """() => {
            window.__fake.values.mergeMessagesEnabled = true;
            window.__fake.values.allowInterrupt = false;
            window.NekoSettingsStore.notifyExternalChange();
        }"""
    )
    assert merged.is_checked() is True
    assert interrupt.is_checked() is False
    assert merged_cell.get_attribute("aria-checked") is None
    assert interrupt_cell.get_attribute("aria-checked") is None

    # A click now writes directly to NekoSettingsStore without invoking any legacy toggle builder/click.
    page.evaluate("window.__fake.writes.length = 0")
    interrupt_cell.evaluate("(item) => item.click()")
    merged_cell.evaluate("(item) => item.click()")
    assert page.evaluate("window.__legacyClicks") == []
    assert _writes(page) == [["allowInterrupt", True], ["mergeMessagesEnabled", False]]


@pytest.mark.frontend
def test_advanced_rows_write_their_own_keys_with_the_right_kind_of_value(page: Page) -> None:
    errors = _install(page)
    _open(page, "advanced")

    for title in ("凝神模式", "自动想起记忆", "自然表达"):
        _cell(page, title).click()
    assert _writes(page) == [
        ["focusCognitionEnabled", False],
        ["autoMemoryRecallEnabled", False],
        ["slopFilterEnabled", False],
    ]

    # Subtitles: the master switch heads its card, which is dimmed while it is off.
    page.evaluate("window.__fake.writes.length = 0")
    master = _row(page, "字幕翻译")
    card = master.locator("xpath=ancestor::section[contains(@class, 'nk-groupcard')]")
    master.scroll_into_view_if_needed()
    assert card.get_attribute("data-nk-off") == "true"
    master.click()
    page.wait_for_timeout(50)
    assert card.get_attribute("data-nk-off") == "false"

    _cell(page, "弹幕模式").click()
    # Only a preference of what the panel beside her shows: the master switch of NekoPower is none of these keys.
    _cell(page, "隐藏喵能力入口").click()

    language = _row(page, "字幕语言")
    language.locator(".nk-select").click()
    page.locator(".nk-select__option", has_text=re.compile("^日本語$")).click()

    _row(page, "字号").locator(".nk-track button", has_text=re.compile("^较大$")).click()

    scheme = _row(page, "配色")
    scheme.scroll_into_view_if_needed()
    scheme.locator(".nk-select").click()
    page.locator(".nk-select__option", has_text=re.compile("^蓝$")).click()

    _row(page, "不透明度").locator("input.nk-slider").evaluate(
        """(input) => {
            input.value = '50';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.dispatchEvent(new Event('change', { bubbles: true }));
        }"""
    )
    page.wait_for_timeout(50)

    assert _writes(page) == [
        ["subtitleEnabled", True],
        ["subtitleDanmakuMode", True],
        ["powerEntryHidden", True],
        ["userLanguage", "ja"],
        ["subtitleFontSize", 34],
        ["subtitleColorScheme", "blue"],
        ["subtitleOpacity", 50],
    ]
    kinds = page.evaluate("window.__fake.writes.map(([key, value]) => typeof value)")
    assert kinds == ["boolean", "boolean", "boolean", "string", "number", "string", "number"]
    assert errors == []


@pytest.mark.frontend
def test_autostart_is_shown_but_cannot_be_used_where_it_is_not_supported(page: Page) -> None:
    _install(page)
    _open(page, "desktop")
    row = _row(page, "开机自启")
    hint = row.locator(".nk-setrow__hint")
    page.wait_for_timeout(100)   # the section asks the source once for the current status

    assert row.get_attribute("aria-disabled") == "true"
    assert hint.inner_text().strip() == "只在桌面版里可用"
    assert "nk-setrow__hint--note" in (hint.get_attribute("class") or "")
    assert hint.evaluate("(node) => getComputedStyle(node).fontStyle") == "italic"
    row.click(force=True)
    assert _writes(page) == []

    # The same row once the desktop shell says it can do it.
    page.evaluate(
        """() => {
            window.__fake.values.autostartSupported = true;
            window.NekoSettingsStore.notifyExternalChange('autostartSupported');
        }"""
    )
    assert row.get_attribute("aria-disabled") == "false"
    assert hint.inner_text().strip() == "开机后自动启动 N.E.K.O"
    assert "nk-setrow__hint--note" not in (hint.get_attribute("class") or "")
    row.click()
    page.wait_for_timeout(50)
    assert _writes(page) == [["autostartEnabled", True]]
    assert row.get_attribute("aria-checked") == "true"


@pytest.mark.frontend
def test_rows_for_features_the_source_does_not_have_are_left_out(page: Page) -> None:
    errors = _install(page)
    _open(page, "avatar")
    avatar = _titles(page)
    assert "跟踪鼠标" in avatar and "画质" in avatar
    assert "贴边探身" not in avatar and "隐身模式" not in avatar

    page.locator(".nk-set__navbtn[data-nk-nav='appearance']").click()
    appearance = _titles(page)
    assert "主题" in appearance
    assert "菜单不透明度" not in appearance and "聊天条不透明度" not in appearance

    page.locator(".nk-set__navbtn[data-nk-nav='advanced']").click()
    assert "毛线球重量" not in _titles(page)

    # "Save screenshots locally" is still read and written by the old toggle item only.
    page.locator(".nk-set__navbtn[data-nk-nav='privacy']").click()
    privacy = _titles(page)
    assert "截图遮住聊天记录" in privacy
    assert "保存截图到本地" not in privacy
    assert errors == []


@pytest.mark.frontend
def test_the_same_rows_appear_once_the_source_has_the_feature(page: Page) -> None:
    # The control for the test above: the rows are missing because of the source, not for some other reason.
    _install(page, edgePeekEnabled=True, edgePeekStealthEnabled=False, menuOpacity=80, chatOpacity=60, yarnMass=1.0)
    _open(page, "avatar")
    assert {"贴边探身", "隐身模式"} <= set(_titles(page))
    page.locator(".nk-set__navbtn[data-nk-nav='appearance']").click()
    assert {"菜单不透明度", "聊天条不透明度"} <= set(_titles(page))
    page.locator(".nk-set__navbtn[data-nk-nav='advanced']").click()
    assert "毛线球重量" in _titles(page)

    # Dragging previews through the source and saves on release.
    page.locator(".nk-set__navbtn[data-nk-nav='appearance']").click()
    slider = _row(page, "菜单不透明度").locator("input.nk-slider")
    slider.evaluate(
        """(input) => {
            input.value = '40';
            input.dispatchEvent(new Event('input', { bubbles: true }));
        }"""
    )
    assert page.evaluate("window.__fake.previews") == [["menuOpacity", 40]]
    assert _writes(page) == []
    slider.evaluate("(input) => input.dispatchEvent(new Event('change', { bubbles: true }))")
    assert _writes(page) == [["menuOpacity", 40]]


def _open_standalone(page: Page, section: str) -> None:
    # The desktop settings window has no avatar prefix and no manager.
    page.evaluate("(section) => { window.NekoAvatarMenu.openSettings(null, 'settings', section); }", section)
    page.wait_for_selector(f".nk-set__section[data-nk-section='{section}']:not([hidden])")
    page.wait_for_timeout(120)


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("kind", "shown", "hidden"),
    [("live2d", "全屏跟踪", "局部跟踪"), ("vrm", "局部跟踪", "全屏跟踪"), ("mmd", "局部跟踪", "全屏跟踪")],
)
def test_the_standalone_window_picks_the_tracking_switch_by_the_avatar_kind(page: Page, kind, shown, hidden) -> None:
    errors = _install(page, avatarKind=kind, humanoidLocalTrackingEnabled=False)
    _open_standalone(page, "avatar")
    titles = _titles(page)
    assert shown in titles and hidden not in titles, titles
    assert errors == []


@pytest.mark.frontend
def test_without_an_avatar_kind_the_tracking_switch_follows_the_prefix(page: Page) -> None:
    _install(page, humanoidLocalTrackingEnabled=False)
    _open_standalone(page, "avatar")
    assert not {"全屏跟踪", "局部跟踪"} & set(_titles(page))


@pytest.mark.frontend
def test_the_visit_card_follows_whether_the_source_has_the_visit_switches(page: Page) -> None:
    # The standalone window does not load the visit module: the card is shown from the source alone.
    _install(page)
    _open_standalone(page, "social")
    with_visit = _titles(page)
    assert "串门" in with_visit and "串门时出声" in with_visit

    _install(page, visitEnabled=None, visitVoiceEnabled=None)
    _open_standalone(page, "social")
    assert "串门" not in _titles(page)


@pytest.mark.frontend
def test_volume_rows_go_through_the_source_when_the_page_has_no_playback_module(page: Page) -> None:
    errors = _install(page)
    _open(page, "voice")
    row = _row(page, "她的音量")
    slider = row.locator("input.nk-slider")
    assert row.locator(".nk-volume__value").inner_text().strip() == "100%"

    # Mute: one write, and the readout follows once it is answered.
    row.locator(".nk-mutebtn").click()
    page.wait_for_timeout(50)
    assert _writes(page) == [["speakerMuted", True]]
    assert page.evaluate("window.__fake.values.speakerMuted") is True
    assert slider.get_attribute("data-tone") == "muted"

    sfx = _row(page, "系统音效")
    sfx.locator(".nk-mutebtn").click()
    page.wait_for_timeout(50)
    assert _writes(page)[-1] == ["sfxMuted", True]
    assert errors == []


@pytest.mark.frontend
def test_changes_after_the_window_is_closed_reach_nothing_and_raise_nothing(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    page.locator(".nk-set__navbtn[data-nk-nav='advanced']").click()
    page.evaluate("window.NekoAvatarMenu.closeSettings()")
    page.wait_for_selector(".nk-set", state="detached")

    reads = page.evaluate(
        """() => {
            const fake = window.__fake;
            const store = window.NekoSettingsStore;
            // First round: the rows notice they are off the page and stop listening.
            store.notifyExternalChange();
            fake.reads = {};
            // Second round: nobody is left to read anything.
            fake.values.mergeMessagesEnabled = true;
            store.notifyExternalChange('mergeMessagesEnabled');
            store.notifyExternalChange();
            return Object.assign({}, fake.reads);
        }"""
    )
    # Only the store itself reads the key it reports; no row does.
    assert reads == {"mergeMessagesEnabled": 1}
    assert errors == []

    # And the window can be opened again afterwards.
    _open(page, "chat")
    assert _cell(page, "合并消息").locator("input").is_checked() is True
    assert errors == []


# ── The two items under "独立语音识别" fold away when neither can be used ──
# They show while at least one of them can be clicked: the master switch is on, the AI service
# names its own recognizer (resource optimisation still works), or local recognition is chosen
# (it can always be unchosen). Otherwise the card is just its head row.

ASR_STATE = {
    "supported": True, "slotActive": False, "slotUnavailable": False, "callActive": False,
    "pendingNextCall": False, "blockedThisCall": False, "localAsrAvailable": True,
}

# Every transition the block under the head row starts, recorded from before the window opens.
WATCH_ASR_BLOCK = """() => {
    window.__revealRuns = [];
    document.addEventListener('transitionrun', (event) => {
        if (event.target.classList && event.target.classList.contains('nk-setreveal')) {
            window.__revealRuns.push(event.propertyName);
        }
    }, true);
}"""


def _asr_block(page: Page) -> dict:
    return page.evaluate(
        """() => {
            const node = document.querySelector('.nk-set__section:not([hidden]) .nk-setreveal');
            const titles = Array.from(node.querySelectorAll('.nk-check__title'))
                .filter((title) => title.getClientRects().length > 0).map((title) => title.textContent.trim());
            return {
                hidden: node.hidden,
                display: getComputedStyle(node).display,
                revealing: node.classList.contains('is-revealing'),
                titles,
                runs: (window.__revealRuns || []).slice().sort(),
            };
        }"""
    )


def _settled_block(page: Page) -> dict:
    page.wait_for_function(
        "() => !document.querySelector('.nk-set__section:not([hidden]) .nk-setreveal.is-revealing')"
    )
    return _asr_block(page)


def _focus_lands_in_block(page: Page, presses: int = 4) -> bool:
    """Tab onward from the master switch row and report whether focus ever lands in the folded block."""
    _row(page, "独立语音识别").focus()
    hits = False
    for _ in range(presses):
        page.keyboard.press("Tab")
        hits = hits or page.evaluate(
            "() => !!document.activeElement && !!document.activeElement.closest('.nk-setreveal')"
        )
    return hits


@pytest.mark.frontend
def test_asr_items_are_folded_away_while_the_master_switch_is_off(page: Page) -> None:
    errors = _install(page, asrState=ASR_STATE, independentAsrEnabled=False)
    page.evaluate(WATCH_ASR_BLOCK)
    _open(page, "voice")
    block = _asr_block(page)
    assert block["hidden"] is True and block["display"] == "none", block
    assert {"智能资源优化", "本地语音识别"}.isdisjoint(_titles(page))
    assert _focus_lands_in_block(page) is False
    # Drawn as it is when the window opens: no transition.
    assert block["runs"] == [] and block["revealing"] is False
    assert errors == []


@pytest.mark.frontend
def test_asr_items_unfold_with_a_transition_when_the_master_switch_is_turned_on(page: Page) -> None:
    errors = _install(page, asrState=ASR_STATE, independentAsrEnabled=False)
    page.evaluate(WATCH_ASR_BLOCK)
    _open(page, "voice")
    _row(page, "独立语音识别").click()
    assert _writes(page) == [["independentAsrEnabled", True]]
    block = _settled_block(page)
    assert block["hidden"] is False and block["display"] != "none", block
    assert block["titles"] == ["智能资源优化", "本地语音识别"]
    assert {"height", "opacity"} <= set(block["runs"]), block
    assert _focus_lands_in_block(page) is True

    # And back: folds away with a transition, then nothing in it can be reached.
    page.evaluate("window.__revealRuns = []")
    page.mouse.move(0, 0)
    _row(page, "独立语音识别").click()
    assert _asr_block(page)["revealing"] is True
    block = _settled_block(page)
    assert block["hidden"] is True and block["display"] == "none", block
    assert {"height", "opacity"} <= set(block["runs"]), block
    assert _focus_lands_in_block(page) is False
    assert errors == []


@pytest.mark.frontend
def test_asr_items_are_drawn_without_a_transition_when_the_window_opens_on(page: Page) -> None:
    errors = _install(page, asrState=ASR_STATE, independentAsrEnabled=True)
    page.evaluate(WATCH_ASR_BLOCK)
    _open(page, "voice")
    block = _asr_block(page)
    assert block["hidden"] is False and block["titles"] == ["智能资源优化", "本地语音识别"], block
    # Coming back to the section is not a change either.
    page.locator(".nk-set__navbtn[data-nk-nav='chat']").click()
    page.locator(".nk-set__navbtn[data-nk-nav='voice']").click()
    page.wait_for_timeout(100)
    block = _asr_block(page)
    assert block["runs"] == [] and block["revealing"] is False, block
    assert errors == []


@pytest.mark.frontend
def test_asr_items_are_folded_away_where_the_route_cannot_use_them(page: Page) -> None:
    # The free route recognises on its own; even a stored "on" does not bring the items back.
    errors = _install(page, asrState={**ASR_STATE, "supported": False}, independentAsrEnabled=True)
    _open(page, "voice")
    assert _asr_block(page)["hidden"] is True
    assert _row(page, "独立语音识别").locator(".nk-setrow__hint").inner_text().strip() == "免费线路用不上这几项"
    assert errors == []


@pytest.mark.frontend
def test_asr_items_stay_while_the_ai_service_names_its_own_recognizer(page: Page) -> None:
    # The master switch does not apply then, but resource optimisation can still be changed.
    errors = _install(page, asrState={**ASR_STATE, "slotActive": True}, independentAsrEnabled=False)
    _open(page, "voice")
    assert _asr_block(page)["hidden"] is False
    assert _cell(page, "智能资源优化").locator("input").is_enabled()
    assert errors == []


@pytest.mark.frontend
@pytest.mark.parametrize("supported", [True, False])
def test_chosen_local_recognition_stays_so_it_can_be_unchosen(page: Page, supported: bool) -> None:
    errors = _install(
        page, asrState={**ASR_STATE, "supported": supported},
        independentAsrEnabled=False, independentAsrProviderPreference="faster_whisper",
    )
    page.evaluate(WATCH_ASR_BLOCK)
    _open(page, "voice")
    assert _asr_block(page)["hidden"] is False
    local = _cell(page, "本地语音识别")
    assert local.locator("input").is_checked() and local.locator("input").is_enabled()

    local.click()
    assert _writes(page) == [["independentAsrProviderPreference", "auto"]]
    # Nothing can be clicked any more, but it does not vanish under the pointer that just clicked it.
    page.wait_for_timeout(50)
    assert _asr_block(page)["hidden"] is False
    page.mouse.move(0, 0)
    block = _settled_block(page)
    assert block["hidden"] is True and "height" in block["runs"], block
    assert errors == []


@pytest.mark.frontend
def test_asr_items_fold_at_once_when_motion_is_reduced(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    errors = _install(page, asrState=ASR_STATE, independentAsrEnabled=False)
    page.evaluate(WATCH_ASR_BLOCK)
    _open(page, "voice")
    _row(page, "独立语音识别").click()
    # Dimming the block when the switch goes off is an opacity change of its own; only the fold is checked here.
    block = _asr_block(page)
    assert block["hidden"] is False and block["revealing"] is False and "height" not in block["runs"], block
    page.mouse.move(0, 0)
    _row(page, "独立语音识别").click()
    block = _asr_block(page)
    assert block["hidden"] is True and block["display"] == "none" and "height" not in block["runs"], block
    assert errors == []


# ---------------------------------------------------------------------------
# The last step of a settings track row sticks out past the control (the line is shifted so that
# its dot sits 32px inside the control's right edge), and the control clips 20px out. Its focus
# ring has to stay inside that, around what can be seen of the step: the name and the dot.

# The longest names a frame-rate row gets (ru), which make each step about 144px wide.
WIDE_STEP_NAMES = ["30fps", "45fps", "60fps", "Без ограничений (VSync)"]

FOCUS_RING = """(row) => {
    const ctl = row.querySelector('.nk-setrow__ctl').getBoundingClientRect();
    const margin = parseFloat(getComputedStyle(row.querySelector('.nk-setrow__ctl')).overflowClipMargin) || 0;
    const button = document.activeElement;
    const name = button.querySelector('span');
    const text = document.createRange();
    text.selectNodeContents(name);
    const rings = [button, name].map((node) => {
        const style = getComputedStyle(node);
        if (style.outlineStyle === 'none' || parseFloat(style.outlineWidth) === 0) return null;
        const out = parseFloat(style.outlineOffset) + parseFloat(style.outlineWidth);
        const rect = node.getBoundingClientRect();
        return { left: rect.left - out, right: rect.right + out, top: rect.top - out, bottom: rect.bottom + out };
    }).filter(Boolean);
    const words = text.getBoundingClientRect();
    return {
        last: button === row.querySelector('.nk-track > button:last-of-type'),
        rings,
        clip: { left: ctl.left - margin, right: ctl.right + margin, top: ctl.top - margin, bottom: ctl.bottom + margin },
        dot: ctl.right - 32,
        button: button.getBoundingClientRect().bottom,
        words: { left: words.left, right: words.right, top: words.top, bottom: words.bottom },
    };
}"""


@pytest.mark.frontend
def test_the_focus_ring_of_the_last_step_stays_inside_the_control(page: Page) -> None:
    errors = _install(page, targetFrameRate=60)
    _open(page, "avatar")
    row = _row(page, "帧率")
    row.evaluate(
        "(row, names) => row.querySelectorAll('.nk-track > button > span').forEach((node, index) => {"
        " node.textContent = names[index]; })",
        WIDE_STEP_NAMES,
    )
    steps = row.locator(".nk-track > button")
    steps.nth(2).focus()
    page.keyboard.press("ArrowRight")
    ring = row.evaluate(FOCUS_RING)
    assert ring["last"] is True
    assert len(ring["rings"]) == 1, ring
    drawn, clip = ring["rings"][0], ring["clip"]
    # Nothing of the ring is clipped away.
    assert clip["left"] <= drawn["left"] and drawn["right"] <= clip["right"], ring
    assert clip["top"] <= drawn["top"] and drawn["bottom"] <= clip["bottom"], ring
    # It goes round the name and the dot under it.
    words = ring["words"]
    assert drawn["left"] < words["left"] and words["right"] < drawn["right"], ring
    assert drawn["left"] < ring["dot"] - 4 and ring["dot"] + 4 < drawn["right"], ring
    assert drawn["top"] < words["top"] and ring["button"] <= drawn["bottom"], ring
    # Moving the focus there does not move the name.
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowRight")
    assert row.evaluate(FOCUS_RING)["words"] == words
    assert errors == []
