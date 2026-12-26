"""The settings window as the desktop app shows it: fed by the shell.

In the desktop app the settings live in a window of their own. Its values come from the
shell (window.nekoDesktopSettings): a snapshot, applyPatch for single values, invoke for
the rest. The real bridge and the real source are in another repository and another
worktree; here a stand-in (tests/frontend/settings_fake_shell.js) plays the shell, follows
its rules, and records every call it gets.

What is checked: the desktop-only rows inside her own sections, the three sections below
the divider (desktop, shortcuts, about), what each control sends to the shell, and that
the window shows what the shell says is true rather than what was clicked. The last test
group loads the same scripts without the shell: nothing desktop-only may appear there.
"""

import base64
import json
import re
from pathlib import Path

import pytest
from playwright.sync_api import Locator, Page

from tests.static_app_parts import add_migrated_domain_bundle

from .test_settings_store_window import FAKE_SOURCE, VALUES

ROOT = Path(__file__).resolve().parents[2]
STYLES = [
    ROOT / "static" / "css" / "neko-ui.css",
    ROOT / "static" / "css" / "neko-avatar-menu.css",
    ROOT / "static" / "css" / "neko-avatar-menu-app.css",
]
FAKE_SHELL = ROOT / "tests" / "frontend" / "settings_fake_shell.js"
# The order the templates load them in. The stand-in shell goes where the real source would.
SCRIPTS_BEFORE_SHELL = [
    ROOT / "static" / "avatar" / "avatar-ui-icons.js",
    ROOT / "static" / "neko-ui.js",
]
SCRIPTS_AFTER_SHELL = [
    ROOT / "static" / "avatar" / "avatar-ui-menu.js",
    ROOT / "static" / "avatar" / "avatar-ui-menu-app.js",
    ROOT / "static" / "avatar" / "avatar-ui-menu-hotkeys.js",
]

HER_SECTIONS = ["chat", "voice", "avatar", "privacy", "character", "appearance", "social", "advanced"]

# Rows and cells that exist only when the values come from the shell, by section.
DESKTOP_ONLY = {
    "chat": ["回车发送后自动收起", "聊天窗口形态"],
    "voice": ["语音时自动共享屏幕"],
    "avatar": ["启动后默认形态", "离开后形态", "锁定并悬停虚化", "恢复默认模型"],
    "appearance": ["聊天框字体", "界面语言"],
    "social": ["喵宇宙账号"],
}

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
GIF_1X1 = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")

DEFAULT_PORTS = {
    "MAIN_SERVER_PORT": 48911,
    "MEMORY_SERVER_PORT": 48912,
    "TOOL_SERVER_PORT": 48915,
    "USER_PLUGIN_SERVER_PORT": 48916,
}


def _install(page: Page, shell: bool = True, snapshot: dict | None = None) -> list[str]:
    """A blank page with the settings window's styles and scripts; with the stand-in shell unless told not to."""
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": 1280, "height": 900})
    page.set_content("<body></body>")
    for style in STYLES:
        page.add_style_tag(path=str(style))
    for script in SCRIPTS_BEFORE_SHELL:
        page.add_script_tag(path=str(script))
    add_migrated_domain_bundle(page, "app-settings-store")
    add_migrated_domain_bundle(page, "app-settings-desktop-keys")
    if shell:
        page.add_script_tag(path=str(FAKE_SHELL))
        assert page.evaluate("window.NekoSettingsStore.provider") == "fake-shell"
        if snapshot:
            page.evaluate("(partial) => { window.__nekoFakeShell.patchSnapshot(partial).pushChange(); }", snapshot)
    else:
        # A browser: the same scripts, no shell. The values come from a plain in-memory source
        # that knows none of the desktop keys (it stands for the page's own provider).
        page.evaluate(FAKE_SOURCE, dict(VALUES))
    for script in SCRIPTS_AFTER_SHELL:
        page.add_script_tag(path=str(script))
    return errors


def _open(page: Page, section: str) -> None:
    page.evaluate("(section) => { window.NekoAvatarMenu.openSettings(null, 'live2d', section); }", section)
    page.wait_for_selector(f".nk-set__section[data-nk-section='{section}']:not([hidden])")
    # Let the entrance animation finish (its length is a theme variable, so wait for the
    # animations themselves rather than a fixed time), and the answers to what the section
    # asked on opening come back.
    page.evaluate(
        "() => Promise.all(Array.from(document.querySelectorAll('.nk-set-scrim, .nk-set-scrim *'))"
        ".flatMap((node) => node.getAnimations()).filter((animation) => {"
        " const timing = animation.effect && animation.effect.getComputedTiming();"
        " return timing && Number.isFinite(timing.endTime); })"
        ".map((animation) => animation.finished.catch(() => {})))"
    )
    page.wait_for_timeout(120)


def _go(page: Page, section: str) -> None:
    page.locator(f".nk-set__navbtn[data-nk-nav='{section}']").click()
    page.wait_for_selector(f".nk-set__section[data-nk-section='{section}']:not([hidden])")
    _settle(page)


def _settle(page: Page, ms: int = 80) -> None:
    """The stand-in answers on a timer, like a real round trip to the shell: give it a moment."""
    page.wait_for_timeout(ms)


def _shown(page: Page) -> Locator:
    return page.locator(".nk-set__section:not([hidden])")


def _row(page: Page, title: str) -> Locator:
    exact = re.compile(f"^{re.escape(title)}$")
    return _shown(page).locator(".nk-setrow").filter(has=page.locator(".nk-setrow__title", has_text=exact))


def _cell(page: Page, title: str) -> Locator:
    exact = re.compile(f"^{re.escape(title)}$")
    return _shown(page).locator(".nk-check").filter(has=page.locator(".nk-check__title", has_text=exact))


def _fold(page: Page, title: str) -> Locator:
    exact = re.compile(f"^{re.escape(title)}$")
    return _shown(page).locator(".nk-disclosure").filter(
        has=page.locator(":scope > .nk-disclosure__head .nk-disclosure__title", has_text=exact)
    )


def _unfold(page: Page, title: str) -> Locator:
    fold = _fold(page, title)
    head = fold.locator(":scope > .nk-disclosure__head")
    if head.get_attribute("aria-expanded") != "true":
        head.click()
    assert head.get_attribute("aria-expanded") == "true"
    return fold


def _titles(page: Page, visible_only: bool = True) -> list[str]:
    """Names of the rows and cells in the section on screen; by default only those that can be seen."""
    return page.evaluate(
        """(visibleOnly) => Array.from(document.querySelectorAll(
            '.nk-set__section:not([hidden]) .nk-setrow__title, .nk-set__section:not([hidden]) .nk-check__title'
        )).filter((node) => !visibleOnly || node.getClientRects().length > 0).map((node) => node.textContent.trim())""",
        visible_only,
    )


def _picked(row: Locator) -> str:
    return row.locator(".nk-track button[aria-checked='true']").inner_text().strip()


def _pick(row: Locator, label: str) -> None:
    row.locator(".nk-track button", has_text=re.compile(f"^{re.escape(label)}$")).click()


def _options(page: Page, row: Locator) -> list[str]:
    """Opens the row's dropdown and returns what it lists. A list that is still closing is waited out first."""
    page.wait_for_function("() => document.querySelectorAll('.nk-select__menu').length === 0")
    row.locator(".nk-select").click()
    page.wait_for_selector(".nk-select__menu")
    return [text.strip() for text in page.locator(".nk-select__menu .nk-select__option").all_inner_texts()]


def _choose(page: Page, row: Locator, label: str) -> None:
    _options(page, row)
    page.locator(".nk-select__menu .nk-select__option", has_text=re.compile(f"^{re.escape(label)}$")).click()


def _status(page: Page) -> list[str]:
    """Result lines on screen ("saved", "could not save", ...)."""
    return page.evaluate(
        """() => Array.from(document.querySelectorAll('.nk-set__section:not([hidden]) .nk-status'))
            .filter((node) => node.getClientRects().length > 0).map((node) => node.textContent.trim())"""
    )


def _patches(page: Page) -> list:
    return page.evaluate(
        "window.__nekoFakeShell.calls.filter((call) => call.type === 'applyPatch').map((call) => [call.key, call.value])"
    )


def _invokes(page: Page, prefix: str = "") -> list:
    return page.evaluate(
        """(prefix) => window.__nekoFakeShell.calls
            .filter((call) => call.type === 'invoke' && call.action.indexOf(prefix) === 0)
            .map((call) => (call.payload === undefined || call.payload === null ? [call.action] : [call.action, call.payload]))""",
        prefix,
    )


def _forget(page: Page) -> None:
    page.evaluate("window.__nekoFakeShell.calls.length = 0")


def _push(page: Page, partial: dict) -> None:
    """The shell's values changed somewhere else: it sends the snapshot again."""
    page.evaluate("(partial) => { window.__nekoFakeShell.patchSnapshot(partial).pushChange(); }", partial)
    _settle(page, 30)


def _state(page: Page, path: str):
    return page.evaluate(
        "(path) => path.split('.').reduce((node, name) => (node == null ? undefined : node[name]), window.__nekoFakeShell.state)",
        path,
    )


def _answer_confirm(page: Page, yes: bool) -> None:
    """What the user will click in the shell's own confirm box."""
    page.evaluate("(yes) => { window.__nekoFakeShell.answers.confirm = yes; }", yes)


def _nav(page: Page) -> list[str]:
    return page.evaluate(
        """() => Array.from(document.querySelector('.nk-set__nav').children)
            .filter((node) => !node.classList.contains('nk-scrollhint'))
            .map((node) => node.classList.contains('nk-set__navsep') ? '|' : node.getAttribute('data-nk-nav'))"""
    )


# ── navigation ──────────────────────────────────────────────


@pytest.mark.frontend
def test_with_the_shell_the_app_group_is_desktop_then_shortcuts_then_about(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    assert _nav(page) == HER_SECTIONS + ["|", "desktop", "hotkeys", "about"]
    # Every section builds, in both groups.
    for section in HER_SECTIONS + ["desktop", "hotkeys", "about"]:
        _go(page, section)
        assert page.evaluate("() => document.querySelector('.nk-set__section:not([hidden])').children.length") >= 2, section
    assert errors == []


@pytest.mark.frontend
def test_settings_search_holding_enter_does_not_toggle_the_target(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    _forget(page)
    page.get_by_role("combobox", name="搜索全部设置").fill("串门")
    for _ in range(4):
        page.keyboard.down("Enter")
    page.keyboard.up("Enter")
    _settle(page)
    assert _row(page, "串门").evaluate("node => node === document.activeElement")
    assert _patches(page) == []
    page.keyboard.press("Enter")
    _settle(page)
    assert _patches(page) == [["petPreference", {"key": "visitEnabled", "value": True}]]
    assert errors == []


@pytest.mark.frontend
def test_settings_search_keeps_the_selection_on_refresh_but_resets_it_on_input(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    search = page.get_by_role("combobox", name="搜索全部设置")
    search.fill("形态")
    titles = page.locator(".nk-set__result-title").all_inner_texts()
    for _ in range(titles.index("离开后形态")):
        search.press("ArrowDown")
    selected = page.get_by_role("option", selected=True)
    assert "离开后形态" in selected.inner_text()
    _push(page, {"startupDefaultForm": "cat"})
    assert "启动形态是猫咪时" in selected.inner_text()
    search.fill("形态 ")
    assert selected.locator(".nk-set__result-title").inner_text() == titles[0]
    assert errors == []


@pytest.mark.frontend
def test_settings_search_focuses_the_row_when_its_track_is_inert(page: Page) -> None:
    errors = _install(page, snapshot={"startupDefaultForm": "cat"})
    _open(page, "chat")
    search = page.get_by_role("combobox", name="搜索全部设置")
    search.fill("离开后形态")
    search.press("Enter")
    row = _row(page, "离开后形态")
    assert row.locator("[inert] .nk-track").is_visible()
    assert row.evaluate("node => node === document.activeElement")
    assert not _patches(page)
    assert errors == []


@pytest.mark.frontend
def test_settings_search_shortcut_respects_remapped_latin_letters(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    search = page.get_by_role("combobox", name="搜索全部设置")
    page.locator("body").dispatch_event("keydown", {"ctrlKey": True, "code": "KeyF", "key": "a"})
    assert not search.evaluate("node => node === document.activeElement")
    page.locator("body").dispatch_event("keydown", {"ctrlKey": True, "code": "KeyF", "key": "\u0430"})  # Cyrillic
    assert search.evaluate("node => node === document.activeElement")
    assert errors == []


@pytest.mark.frontend
def test_settings_search_waits_for_social_before_loading_the_latest_avatar(page: Page) -> None:
    first = "https://avatar.example.test/first.png"
    latest = "https://avatar.example.test/latest.png"
    errors = _install(page, snapshot={"desktopAccount": {"loggedIn": True, "avatarUrl": first}})
    requested = []

    def serve_avatar(route):
        requested.append(route.request.url)
        route.fulfill(content_type="image/png", body=PNG_1X1)

    page.route("https://avatar.example.test/**", serve_avatar)
    _open(page, "chat")
    search = page.get_by_role("combobox", name="搜索全部设置")
    search.fill("画质")
    _push(page, {"desktopAccount": {"avatarUrl": latest}})
    search.fill("退出登录")
    assert page.get_by_role("option", name=re.compile("喵宇宙账号")).is_visible()
    assert requested == []
    assert not page.locator(".nk-setrow--account img[src]").count()

    with page.expect_request(latest):
        search.press("Enter")
    _go(page, "chat")
    _go(page, "social")
    assert _shown(page).locator(".nk-setrow--account img").get_attribute("src") == latest
    assert requested == [latest]
    assert errors == []


@pytest.mark.frontend
def test_settings_search_highlights_the_account_row_until_tab_reaches_login(page: Page) -> None:
    errors = _install(page)
    page.emulate_media(reduced_motion="reduce")
    _open(page, "chat")
    _forget(page)
    search = page.get_by_role("combobox", name="搜索全部设置")
    search.fill("喵宇宙账号")
    search.press("Enter")
    row = _row(page, "喵宇宙账号")
    assert row.evaluate("node => node === document.activeElement && getComputedStyle(node).outlineStyle === 'none'")
    assert row.evaluate("""node => {
        const marker = getComputedStyle(node, '::after');
        return marker.content !== 'none' && marker.pointerEvents === 'none' && marker.animationName === 'none';
    }""")
    page.keyboard.press("Tab")
    assert row.locator(".nk-btn:focus-visible").is_visible()
    assert not _shown(page).locator(".nk-set__match").count()
    assert not _patches(page)
    assert errors == []


@pytest.mark.frontend
def test_settings_search_opens_both_folds_for_a_custom_service_address(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    search = page.get_by_role("combobox", name="搜索全部设置")
    search.fill("主服务")
    search.press("Enter")
    field = _row(page, "主服务").locator(".nk-field input")
    assert field.is_visible()
    assert field.evaluate("node => node === document.activeElement")
    for title in ("改了要重启", "自定义服务地址"):
        assert _fold(page, title).get_attribute("data-open") == "true"
    assert not _patches(page)
    assert errors == []


@pytest.mark.frontend
def test_settings_search_skips_the_hidden_startup_file_picker(page: Page) -> None:
    errors = _install(page, snapshot={"startup": {"selection": {"source": "custom"}}})
    _open(page, "chat")
    search = page.get_by_role("combobox", name="搜索全部设置")
    search.fill("自定义素材")
    search.press("Enter")
    row = _row(page, "自定义素材")
    assert row.is_visible()
    assert row.evaluate("node => node === document.activeElement")
    page.keyboard.press("Tab")
    assert row.get_by_role("button", name="选择文件").evaluate("node => node === document.activeElement")
    assert not _patches(page)
    assert errors == []


@pytest.mark.frontend
def test_settings_search_tracks_availability_and_opens_folded_desktop_rows(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    _forget(page)
    search = page.get_by_role("combobox", name="搜索全部设置")
    search.fill("跟踪鼠标")
    results = page.get_by_role("listbox")
    assert results.get_by_role("option").count() >= 1
    _push(page, {"isMobileMode": True, "petPrefs": {"available": False}})
    assert results.get_by_role("status").is_visible()
    _push(page, {"isMobileMode": False, "petPrefs": {"available": True}})
    assert results.get_by_role("option").count() >= 1
    search.fill("主服务端口")
    assert not _invokes(page)
    search.press("Enter")
    assert _shown(page).get_attribute("data-nk-section") == "desktop"
    field = _shown(page).locator(".nk-disclosure__body .nk-set__match input")
    assert field.is_visible()
    assert field.evaluate("node => node === document.activeElement")
    assert _invokes(page) == [["remoteAccess.get"]]
    assert not _patches(page)
    assert errors == []


@pytest.mark.frontend
def test_the_window_can_be_opened_straight_on_a_section_below_the_divider(page: Page) -> None:
    errors = _install(page)
    for section in ("desktop", "hotkeys", "about"):
        _open(page, section)
        assert page.locator(f".nk-set__navbtn[data-nk-nav='{section}']").get_attribute("aria-current") == "page"
    assert errors == []


# ── her sections: the rows that live in the shell ───────────


@pytest.mark.frontend
def test_chat_has_a_chat_window_card_that_writes_to_the_shell(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    assert set(DESKTOP_ONLY["chat"]) <= set(_titles(page))

    mode = _row(page, "聊天窗口形态")
    collapse = _cell(page, "回车发送后自动收起")
    assert _picked(mode) == "紧凑"
    assert collapse.locator("input").is_checked() is False

    _forget(page)
    collapse.click()
    _pick(mode, "完整")
    _settle(page)
    assert _patches(page) == [["chatAutoCollapseOnEnter", True], ["chatSurfaceMode", "full"]]
    assert _picked(mode) == "完整"
    assert collapse.locator("input").is_checked() is True

    # A value that lives in her page still goes there, wrapped as a pet preference.
    _forget(page)
    _row(page, "主动搭话").click()
    _settle(page)
    assert _patches(page) == [["petPreference", {"key": "proactiveChatEnabled", "value": False}]]
    assert _row(page, "主动搭话").get_attribute("aria-checked") == "false"

    # Changed from somewhere else (the tray menu): the row follows the pushed snapshot.
    _push(page, {"chatSurfaceMode": "compact"})
    assert _picked(mode) == "紧凑"
    assert errors == []


@pytest.mark.frontend
def test_voice_shares_the_screen_on_call_and_lists_the_devices_her_page_reported(page: Page) -> None:
    errors = _install(page)
    _open(page, "voice")
    assert set(DESKTOP_ONLY["voice"]) <= set(_titles(page))

    _forget(page)
    share = _cell(page, "语音时自动共享屏幕")
    assert share.locator("input").is_checked() is False
    share.click()
    _settle(page)
    assert _patches(page) == [["voiceAutoScreen", True]]
    assert share.locator("input").is_checked() is True

    # The device lists come with the snapshot: this window's own permissions would show different ones.
    microphone = _row(page, "麦克风")
    assert _options(page, microphone) == ["系统默认麦克风", "Built-in Microphone", "USB Microphone"]
    _forget(page)
    page.locator(".nk-select__menu .nk-select__option", has_text=re.compile("^USB Microphone$")).click()
    _settle(page)
    assert _patches(page) == [["petPreference", {"key": "selectedMicrophoneId", "value": "mic-usb"}]]
    assert microphone.locator(".nk-select__value").inner_text().strip() == "USB Microphone"

    speaker = _row(page, "播放设备")
    assert _options(page, speaker) == ["系统默认播放设备", "Built-in Speakers", "Headset"]
    page.keyboard.press("Escape")

    # An older shell stores "system default" as the word "default".
    _push(page, {"petPrefs": {"selectedSpeakerId": "default"}})
    assert speaker.locator(".nk-select__value").inner_text().strip() == "系统默认播放设备"
    assert errors == []


@pytest.mark.frontend
def test_avatar_forms_follow_the_shell_even_when_a_click_was_answered_but_ignored(page: Page) -> None:
    errors = _install(page)
    _open(page, "avatar")
    titles = set(_titles(page))
    assert set(DESKTOP_ONLY["avatar"]) <= titles
    # Placeholder catResourceGroup ("猫形象") is hidden from settings UI while keeping its store contract.
    assert "猫形象" not in titles

    startup = _row(page, "启动后默认形态")
    goodbye = _row(page, "离开后形态")
    assert (_picked(startup), _picked(goodbye)) == ("模型", "猫咪")

    _forget(page)
    _pick(goodbye, "呼吸球")
    _settle(page)
    assert _patches(page) == [["goodbyeIdleAppearance", "ball"]]
    assert _picked(goodbye) == "呼吸球"

    # Starting as a cat: the shell turns "after leaving" into the cat as well, and the row says why.
    _forget(page)
    _pick(startup, "猫咪")
    _settle(page)
    assert _patches(page) == [["startupDefaultForm", "cat"]]
    assert _picked(goodbye) == "猫咪"
    assert goodbye.locator(".nk-setrow__hint").inner_text().strip() == "启动形态是猫咪时，离开后也是猫咪"
    assert goodbye.locator(".nk-track button", has_text=re.compile("^呼吸球$")).is_disabled()

    # Both clicks on their way at once: the shell takes the cat first, then answers "done" to the
    # ball without changing anything. The row must end on what the shell holds, not on the click.
    _push(page, {"startupDefaultForm": "model", "goodbyeIdleAppearance": "cat"})
    assert goodbye.locator(".nk-track button", has_text=re.compile("^呼吸球$")).is_enabled()
    page.evaluate("window.__nekoFakeShell.hold()")
    _pick(startup, "猫咪")
    _pick(goodbye, "呼吸球")
    assert _picked(goodbye) == "呼吸球"      # shown at once, not answered yet
    page.evaluate("window.__nekoFakeShell.release()")
    _settle(page, 150)
    assert _state(page, "goodbyeIdleAppearance") == "cat"
    assert _picked(goodbye) == "猫咪"
    assert _picked(startup) == "猫咪"
    assert errors == []


@pytest.mark.frontend
def test_edge_peek_gets_a_lock_cell_that_needs_the_master_switch(page: Page) -> None:
    errors = _install(page)
    _open(page, "avatar")
    master = _row(page, "贴边探身")
    lock = _cell(page, "锁定并悬停虚化")
    lock.scroll_into_view_if_needed()
    assert master.get_attribute("aria-checked") == "false"
    assert lock.locator("input").is_disabled()

    _forget(page)
    master.click()
    _settle(page)
    assert lock.locator("input").is_enabled()
    lock.click()
    _settle(page)
    assert _patches(page) == [["widgetModeEnabled", True], ["edgePeekLockEnabled", True]]
    assert lock.locator("input").is_checked() is True

    # While the shell has not looked the state up yet, the whole card is left out.
    page.evaluate("window.NekoAvatarMenu.closeSettings()")
    page.wait_for_selector(".nk-set", state="detached")
    _push(page, {"widgetMode": {"loaded": False}})
    _open(page, "avatar")
    assert "贴边探身" not in _titles(page) and "锁定并悬停虚化" not in _titles(page)
    assert errors == []


@pytest.mark.frontend
def test_reset_to_the_default_model_is_one_action_and_the_shell_asks_the_question(page: Page) -> None:
    errors = _install(page)
    _open(page, "avatar")
    row = _row(page, "恢复默认模型")
    row.scroll_into_view_if_needed()
    button = row.locator(".nk-btn")
    assert "nk-btn--danger" in (button.get_attribute("class") or "")

    # The page shows no dialog of its own: one click, one request.
    _forget(page)
    page.evaluate("window.__nekoFakeShell.hold()")
    button.click()
    assert button.is_disabled()          # not twice while the first one is out
    assert page.locator("dialog[open], [role='alertdialog']").count() == 0
    page.evaluate("window.__nekoFakeShell.release()")
    _settle(page)
    assert _patches(page) == [["resetToDefaultModel", True]]
    assert button.is_enabled()

    # Cancelled in the shell's box: nothing to show, the button is simply usable again.
    _answer_confirm(page, False)
    _forget(page)
    button.click()
    _settle(page)
    assert _patches(page) == [["resetToDefaultModel", True]]
    assert button.is_enabled()
    assert errors == []


@pytest.mark.frontend
def test_appearance_has_a_third_theme_setting_the_chat_font_and_the_interface_language(page: Page) -> None:
    errors = _install(page)
    _open(page, "appearance")
    assert set(DESKTOP_ONLY["appearance"]) <= set(_titles(page))

    theme = _row(page, "主题")
    labels = [text.strip() for text in theme.locator(".nk-track button").all_inner_texts()]
    # The settings are palettes by name; the shell adds the third one, which follows the system.
    assert labels == ["晴窗", "星辉", "跟随系统"]
    assert _picked(theme) == "晴窗"
    font = _row(page, "聊天框字体")
    assert _picked(font) == "手写"

    _forget(page)
    _pick(theme, "跟随系统")
    _pick(font, "默认")
    _settle(page)
    assert _patches(page) == [["appearanceMode", "system"], ["chatFontPreset", "system"]]
    assert (_picked(theme), _picked(font)) == ("跟随系统", "默认")

    language = _row(page, "界面语言")
    value = language.locator(".nk-select__value")
    assert value.inner_text().strip() == "简体中文"
    assert _options(page, language) == ["简体中文", "繁體中文", "English", "日本語", "한국어", "Русский", "Español", "Português"]
    page.keyboard.press("Escape")

    # The shell asks before it switches. "Cancel" still answers "done": the row goes back by the snapshot.
    _answer_confirm(page, False)
    _forget(page)
    _choose(page, language, "日本語")
    _settle(page)
    assert _patches(page) == [["interfaceLanguage", "ja"]]
    assert _state(page, "language") == "zh-CN"
    assert value.inner_text().strip() == "简体中文"

    _answer_confirm(page, True)
    _choose(page, language, "日本語")
    _settle(page)
    assert _state(page, "language") == "ja"
    assert value.inner_text().strip() == "日本語"
    assert errors == []


@pytest.mark.frontend
def test_the_account_row_logs_in_and_out_and_stays_logged_in_when_logout_is_cancelled(page: Page) -> None:
    errors = _install(page)
    _open(page, "social")
    row = _row(page, "喵宇宙账号")
    button = row.locator(".nk-btn")
    assert row.locator(".nk-setrow__hint").inner_text().strip() == "还没有登录"
    assert button.inner_text().strip() == "登录"

    _forget(page)
    button.click()
    _settle(page)
    assert _patches(page) == [["desktopAccountLogin", True]]
    # The row is now named after the account, so it is looked up by its place, not by its title.
    account = _shown(page).locator(".nk-setrow--account")
    assert account.locator(".nk-setrow__title").inner_text().strip() == "Neko Tester"
    assert account.locator(".nk-setrow__hint").inner_text().strip() == "tester@example.test"
    assert account.locator(".nk-btn").inner_text().strip() == "退出登录"
    assert account.locator(".nk-set__avatar").inner_text().strip() == "N"

    # Logging out: cancelled in the shell's box, answered "done", still logged in.
    _answer_confirm(page, False)
    _forget(page)
    account.locator(".nk-btn").click()
    _settle(page)
    assert _patches(page) == [["desktopAccountLogout", True]]
    assert _state(page, "desktopAccount.loggedIn") is True
    assert account.locator(".nk-setrow__title").inner_text().strip() == "Neko Tester"
    assert account.locator(".nk-btn").inner_text().strip() == "退出登录"

    _answer_confirm(page, True)
    account.locator(".nk-btn").click()
    _settle(page)
    assert account.locator(".nk-setrow__title").inner_text().strip() == "喵宇宙账号"
    assert account.locator(".nk-btn").inner_text().strip() == "登录"

    # While the shell is busy with the account, the button waits.
    _push(page, {"desktopAccount": {"busy": True}})
    assert account.locator(".nk-btn").is_disabled()
    assert errors == []


@pytest.mark.frontend
def test_entry_cards_ask_the_shell_to_open_the_page_instead_of_opening_a_window(page: Page) -> None:
    errors = _install(page)
    page.evaluate(
        """() => {
            window.__opened = [];
            window.open = (...args) => { window.__opened.push(args.map(String)); return null; };
        }"""
    )
    _open(page, "character")
    cards = _shown(page).locator(".nk-set__card")
    names = [text.strip() for text in cards.locator(".nk-set__card-title").all_inner_texts()]
    assert names[:6] == ["角色卡", "模型管理", "声音克隆", "表情包制作", "记忆", "AI 服务"]

    _forget(page)
    for index in range(6):
        cards.nth(index).click()
    _settle(page)
    assert _patches(page) == [
        ["openPetPage", "character"],
        ["openPetPage", "modelManager"],
        ["openPetPage", "voiceClone"],
        ["openPetPage", "emoteMaker"],
        ["openPetPage", "memory"],
        ["openPetPage", "apiKeys"],
    ]

    _go(page, "privacy")
    _forget(page)
    identity = _shown(page).locator(".nk-setrow--link").filter(
        has=page.locator(".nk-setrow__title", has_text=re.compile("^声纹身份$"))
    )
    identity.click()
    _settle(page)
    assert _patches(page) == [["openPetPage", "voiceIdentity"]]
    # A standalone settings window may not open windows of its own.
    assert page.evaluate("window.__opened") == []
    assert errors == []


@pytest.mark.frontend
def test_while_she_is_away_her_sections_say_so_and_keep_only_what_the_shell_holds(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    assert "主动搭话" in _titles(page)

    # Server mode: she is put away, her page is blank, its values are out of reach.
    _push(page, {"isMobileMode": True, "petPrefs": {"available": False}})
    kept = {
        "chat": ["回车发送后自动收起", "聊天窗口形态"],
        "voice": ["语音时自动共享屏幕"],
        # Edge peek is the shell's own state as well, so its card stays.
        "avatar": ["启动后默认形态", "离开后形态", "贴边探身", "隐身模式", "锁定并悬停虚化"],
        "privacy": [],
        "character": [],
        "appearance": ["主题", "聊天框字体", "界面语言"],
        "social": ["喵宇宙账号"],
        "advanced": [],
    }
    for section in HER_SECTIONS:
        _go(page, section)
        note = _shown(page).locator(".nk-set__lead").first.inner_text().strip()
        assert note.startswith("她现在不在桌面上"), section
        assert _titles(page) == kept[section], section
        # With nothing left to change the note says "these settings"; otherwise "the rest".
        assert ("其余的" in note) is bool(kept[section]), section
        assert _shown(page).locator(".nk-set__card").count() == 0, section

    # What is left still works.
    _go(page, "chat")
    _forget(page)
    _pick(_row(page, "聊天窗口形态"), "完整")
    _settle(page)
    assert _patches(page) == [["chatSurfaceMode", "full"]]

    # She is back: every section is rebuilt as usual.
    _push(page, {"isMobileMode": False, "petPrefs": {"available": True}})
    assert "主动搭话" in _titles(page)
    assert not _shown(page).locator(".nk-set__lead", has_text="她现在不在桌面上").count()
    _go(page, "avatar")
    assert {"跟踪鼠标", "恢复默认模型", "启动后默认形态"} <= set(_titles(page))
    _go(page, "character")
    assert _shown(page).locator(".nk-set__card").count() >= 5
    assert errors == []


# ── the "desktop" section ───────────────────────────────────


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("platform", "present", "absent"),
    [
        (
            "win32",
            ["兼容模式", "关闭 Windows Graphics Capture", "启动沙箱"],
            ["使用系统通知", "Linux X11 模式"],
        ),
        (
            "linux",
            ["使用系统通知", "兼容模式", "Linux X11 模式"],
            ["关闭 Windows Graphics Capture", "启动沙箱"],
        ),
        (
            "darwin",
            [],
            ["使用系统通知", "兼容模式", "关闭 Windows Graphics Capture", "启动沙箱", "Linux X11 模式"],
        ),
    ],
)
def test_desktop_shows_each_system_its_own_rows(page: Page, platform: str, present: list[str], absent: list[str]) -> None:
    errors = _install(page, snapshot={"platform": platform})
    _open(page, "desktop")
    everywhere = [
        "开机自启", "全局置顶", "窗口模式", "节能探身", "防止电脑睡眠",
        "服务器模式", "可信域名", "配对密钥", "禁用代理（直连）", "更改存储位置",
        "主服务端口", "记忆服务端口", "Agent 和工具服务端口", "插件服务端口",
    ]
    titles = _titles(page, visible_only=False)
    assert set(everywhere) <= set(titles), sorted(set(everywhere) - set(titles))
    assert "节能模式" not in titles and "省算力模式" not in titles
    assert set(present) <= set(titles), sorted(set(present) - set(titles))
    assert not set(absent) & set(titles), sorted(set(absent) & set(titles))
    # The rarely touched group starts folded: its rows are there but not on screen.
    seen = _titles(page)
    assert "主服务端口" not in seen and "兼容模式" not in seen
    assert _fold(page, "改了要重启").locator(":scope > .nk-disclosure__head").get_attribute("aria-expanded") == "false"
    assert errors == []


@pytest.mark.frontend
def test_desktop_leaves_out_what_this_machine_cannot_do(page: Page) -> None:
    errors = _install(page, snapshot={
        "preventSystemSleep": {"supported": False},
        # 即使旧版桌面壳仍声称支持完整节能模式，新版设置页入口也已移除；节能探身按 supported 决定显隐。
        "petPowerSaveMode": {"supported": True, "enabled": True},
        "petPeekPowerSaveMode": {"supported": False},
        "autoLaunch": {"supported": False},
    })
    _open(page, "desktop")
    titles = _titles(page, visible_only=False)
    assert "防止电脑睡眠" not in titles and "节能探身" not in titles
    assert "节能模式" not in titles and "省算力模式" not in titles
    # Autostart stays, greyed out, with the reason in italics.
    row = _row(page, "开机自启")
    assert row.get_attribute("aria-disabled") == "true"
    assert row.locator(".nk-setrow__hint").inner_text().strip() == "只在桌面版里可用"
    assert errors == []


@pytest.mark.frontend
def test_desktop_switches_write_their_own_patches(page: Page) -> None:
    errors = _install(page)
    _open(page, "desktop")
    assert _row(page, "全局置顶").get_attribute("aria-checked") == "true"
    assert _row(page, "开机自启").get_attribute("aria-checked") == "false"

    _forget(page)
    for title in ("开机自启", "全局置顶", "窗口模式", "节能探身", "防止电脑睡眠", "禁用代理（直连）"):
        row = _row(page, title)
        row.scroll_into_view_if_needed()
        row.click()
        _settle(page, 40)
    assert _patches(page) == [
        ["autoLaunch", True],
        ["globalAlwaysOnTop", False],
        ["streamerMode", True],
        ["petPeekPowerSaveMode", True],
        ["preventSystemSleep", True],
        ["disableProxy", True],
    ]
    assert _row(page, "全局置顶").get_attribute("aria-checked") == "false"
    assert _row(page, "禁用代理（直连）").get_attribute("aria-checked") == "true"
    assert _state(page, "useSystemProxy") is False

    _forget(page)
    link = _shown(page).locator(".nk-setrow--link").filter(
        has=page.locator(".nk-setrow__title", has_text=re.compile("^更改存储位置$"))
    )
    link.scroll_into_view_if_needed()
    link.click()
    _settle(page)
    assert _patches(page) == [["openPetPage", "storage"]]

    # The folded group: switches that take effect after a restart.
    _unfold(page, "改了要重启")
    _forget(page)
    for title in ("兼容模式", "关闭 Windows Graphics Capture"):
        row = _row(page, title)
        row.scroll_into_view_if_needed()
        row.click()
        _settle(page, 40)
    assert _patches(page) == [["compatibilityMode", True], ["windowsDisableWgcCapture", True]]
    assert errors == []


@pytest.mark.frontend
def test_server_mode_reads_the_trusted_hosts_once_and_saves_what_the_backend_stored(page: Page) -> None:
    errors = _install(page)
    _open(page, "desktop")
    assert _invokes(page, "remoteAccess.") == [["remoteAccess.get"]]

    hosts = _row(page, "可信域名")
    hosts.scroll_into_view_if_needed()
    field = hosts.locator(".nk-field input")
    save = hosts.locator(".nk-btn")
    assert field.input_value() == "neko.example.test"
    assert field.is_enabled()
    assert save.inner_text().strip() == "保存"
    assert save.is_disabled()             # nothing changed yet

    # Not a host name: the backend refuses, the text stays for the user to fix.
    _forget(page)
    field.fill("not a host")
    assert save.is_enabled()
    save.click()
    _settle(page)
    assert _invokes(page, "remoteAccess.") == [["remoteAccess.save", {"hosts": "not a host"}]]
    assert _status(page) == ["请填有效的域名或公网网址"]
    assert field.input_value() == "not a host"

    # A full address is fine; the field then shows what was stored, not what was typed.
    _forget(page)
    field.fill("https://a.example.test/app , b.example.test")
    assert _status(page) == []             # typing clears the last result
    field.press("Enter")
    _settle(page)
    assert _invokes(page, "remoteAccess.") == [["remoteAccess.save", {"hosts": "https://a.example.test/app , b.example.test"}]]
    assert _status(page) == ["可信域名已保存"]
    assert field.input_value() == "a.example.test, b.example.test"
    assert save.is_disabled()
    assert errors == []


@pytest.mark.frontend
def test_the_pairing_key_is_copied_by_the_shell_and_regenerated_only_after_its_own_question(page: Page) -> None:
    errors = _install(page)
    _open(page, "desktop")
    key = _row(page, "配对密钥")
    key.scroll_into_view_if_needed()
    copy = key.locator(".nk-btn", has_text=re.compile("^复制$"))
    rotate = key.locator(".nk-btn", has_text=re.compile("^重新生成$"))

    _forget(page)
    copy.click()
    _settle(page)
    assert _invokes(page, "remoteAccess.") == [["remoteAccess.copy"]]
    assert _status(page) == ["密钥已复制"]

    # Cancelled in the shell's box: said nothing, changed nothing.
    _answer_confirm(page, False)
    _forget(page)
    rotate.click()
    _settle(page)
    assert _invokes(page, "remoteAccess.") == [["remoteAccess.rotate"]]
    assert _status(page) == []
    assert page.locator("dialog[open], [role='alertdialog']").count() == 0

    _answer_confirm(page, True)
    rotate.click()
    _settle(page)
    assert _status(page) == ["新密钥已生成，点「复制」拿到它"]

    # The key is managed by an environment variable: the backend refuses, and the row says so from then on.
    page.evaluate("window.__nekoFakeShell.remoteAccess.managedKey = true")
    rotate.click()
    _settle(page)
    assert rotate.is_disabled()
    assert "NEKO_INSTANCE_ACCESS_KEY" in key.locator(".nk-setrow__hint").inner_text()
    assert errors == []


@pytest.mark.frontend
def test_trusted_hosts_stay_locked_until_they_could_be_read(page: Page) -> None:
    errors = _install(page)
    page.evaluate("window.__nekoFakeShell.remoteAccess.available = false")
    _open(page, "desktop")
    hosts = _row(page, "可信域名")
    hosts.scroll_into_view_if_needed()
    field = hosts.locator(".nk-field input")
    button = hosts.locator(".nk-btn")
    # Typing over a value that was never shown could wipe what the backend holds.
    assert field.is_disabled()
    assert button.inner_text().strip() == "重新读取"
    assert len(_status(page)) == 1 and "远程访问" in _status(page)[0]

    page.evaluate("window.__nekoFakeShell.remoteAccess.available = true")
    _forget(page)
    button.click()
    _settle(page)
    assert _invokes(page, "remoteAccess.") == [["remoteAccess.get"]]
    assert field.is_enabled()
    assert field.input_value() == "neko.example.test"
    assert button.inner_text().strip() == "保存"
    assert _status(page) == []
    assert errors == []


@pytest.mark.frontend
def test_turning_server_mode_on_puts_her_away(page: Page) -> None:
    errors = _install(page)
    _open(page, "desktop")
    row = _row(page, "服务器模式")
    row.scroll_into_view_if_needed()
    assert row.get_attribute("aria-checked") == "false"
    _forget(page)
    row.click()
    _settle(page)
    assert _patches(page) == [["mobileMode", True]]
    assert row.get_attribute("aria-checked") == "true"
    # Pages are opened in her window: with her away there is nothing to open the storage page in,
    # so that entry leaves the section that is already open. The rest is the shell's own and stays.
    titles = _titles(page, visible_only=False)
    assert "更改存储位置" not in titles
    assert {"服务器模式", "可信域名", "全局置顶", "主服务端口"} <= set(titles)
    _go(page, "chat")
    assert _shown(page).locator(".nk-set__lead").first.inner_text().strip().startswith("她现在不在桌面上")

    # A section built while she is away leaves the entry out as well.
    page.evaluate("window.NekoAvatarMenu.closeSettings()")
    page.wait_for_selector(".nk-set", state="detached")
    _open(page, "desktop")
    titles = _titles(page, visible_only=False)
    assert "更改存储位置" not in titles
    assert {"服务器模式", "可信域名", "全局置顶", "主服务端口"} <= set(titles)
    assert _row(page, "服务器模式").get_attribute("aria-checked") == "true"

    # She comes back: the entry returns to its place, after the network card and before the restart group.
    _push(page, {"isMobileMode": False, "petPrefs": {"available": True}})
    titles = _titles(page, visible_only=False)
    assert "更改存储位置" in titles
    assert titles.index("禁用代理（直连）") < titles.index("更改存储位置") < titles.index("主服务端口")
    assert errors == []


def _port_field(page: Page, title: str) -> Locator:
    return _row(page, title).locator(".nk-field input")


@pytest.mark.frontend
def test_ports_are_checked_on_the_page_saved_as_one_set_and_only_then_offer_a_restart(page: Page) -> None:
    errors = _install(page)
    _open(page, "desktop")
    fold = _unfold(page, "改了要重启")
    names = ["主服务端口", "记忆服务端口", "Agent 和工具服务端口", "插件服务端口"]
    assert [_port_field(page, name).input_value() for name in names] == ["48911", "48912", "48915", "48916"]
    actions = fold.locator(".nk-setapp__actions")
    actions.scroll_into_view_if_needed()
    save = actions.locator(".nk-btn", has_text=re.compile("^保存$"))
    restart = actions.locator(".nk-btn", has_text=re.compile("立即重启|正在重启"))
    assert not restart.is_visible()

    # Out of range, then two the same: neither leaves the page.
    _forget(page)
    _port_field(page, "主服务端口").fill("70000")
    save.click()
    _settle(page)
    assert _status(page) == ["端口号要是 1 到 65535 之间的整数"]
    assert _port_field(page, "主服务端口").get_attribute("aria-invalid") == "true"
    _port_field(page, "主服务端口").fill("48912")
    save.click()
    _settle(page)
    assert _status(page) == ["四个端口不能相同"]
    assert _invokes(page, "ports.") == []
    assert not restart.is_visible()

    # Letters cannot be typed into a port at all.
    _port_field(page, "主服务端口").fill("")
    _port_field(page, "主服务端口").type("5a0b0c0d0")
    assert _port_field(page, "主服务端口").input_value() == "50000"

    save.click()
    _settle(page)
    wanted = dict(DEFAULT_PORTS, MAIN_SERVER_PORT=50000)
    assert _invokes(page, "ports.") == [["ports.save", {"ports": wanted, "urls": {}}]]
    assert _status(page) == ["已保存，重启后生效"]
    assert _state(page, "ports") == wanted
    assert restart.is_visible()

    # Restart: the shell asks. Cancelled, the button is as before; confirmed, it stays "restarting".
    _answer_confirm(page, False)
    _forget(page)
    restart.click()
    _settle(page)
    assert _invokes(page, "app.") == [["app.restart"]]
    assert restart.is_enabled() and restart.inner_text().strip() == "立即重启"
    _answer_confirm(page, True)
    restart.click()
    _settle(page)
    assert restart.is_disabled() and restart.inner_text().strip() == "正在重启…"
    assert errors == []


@pytest.mark.frontend
def test_port_fields_can_go_back_to_the_defaults_without_saving_and_keep_a_draft_through_a_push(page: Page) -> None:
    errors = _install(page, snapshot={
        "ports": dict(DEFAULT_PORTS, TOOL_SERVER_PORT=50015),
        "customUrls": {"MEMORY_SERVER_URL": "https://memory.example.test:8443"},
    })
    _open(page, "desktop")
    fold = _unfold(page, "改了要重启")
    assert _port_field(page, "Agent 和工具服务端口").input_value() == "50015"
    actions = fold.locator(".nk-setapp__actions")
    actions.scroll_into_view_if_needed()

    # The addresses sit one fold deeper.
    _unfold(page, "自定义服务地址")
    memory_url = _row(page, "记忆服务").locator(".nk-field input")
    assert memory_url.input_value() == "https://memory.example.test:8443"

    _forget(page)
    actions.locator(".nk-btn", has_text=re.compile("^恢复默认$")).click()
    assert _port_field(page, "Agent 和工具服务端口").input_value() == "48915"
    assert memory_url.input_value() == ""
    assert _status(page) == ["已改回默认值，还没保存"]
    assert _invokes(page, "ports.") == []

    # A draft is not thrown away because the shell sent its snapshot again.
    _push(page, {"globalAlwaysOnTop": False})
    assert _port_field(page, "Agent 和工具服务端口").input_value() == "48915"

    # A custom address is checked by the shell; its own sentence is shown as it came.
    memory_url.fill("ftp://memory.example.test")
    actions.locator(".nk-btn", has_text=re.compile("^保存$")).click()
    _settle(page)
    assert _invokes(page, "ports.") == [
        ["ports.save", {"ports": DEFAULT_PORTS, "urls": {"MEMORY_SERVER_URL": "ftp://memory.example.test"}}]
    ]
    assert len(_status(page)) == 1 and "http://" in _status(page)[0]
    assert _state(page, "ports.TOOL_SERVER_PORT") == 50015
    assert errors == []


@pytest.mark.frontend
def test_the_startup_sandbox_row_tells_the_state_and_restores_the_default(page: Page) -> None:
    errors = _install(page, snapshot={
        "startupSandboxFallback": {"level": 2, "activeLevel": 2, "activeReason": "sandbox-launch-failed", "reason": "sandbox-launch-failed"},
    })
    _open(page, "desktop")
    _unfold(page, "改了要重启")
    row = _row(page, "启动沙箱")
    row.scroll_into_view_if_needed()
    hint = row.locator(".nk-setrow__hint")
    button = row.locator(".nk-btn")
    assert hint.inner_text().strip() == "现在全部沙箱都关着，所有页面都不在沙箱里运行"
    assert button.is_enabled()

    _forget(page)
    button.click()
    _settle(page)
    assert _patches(page) == [["resetStartupSandboxFallback", True]]
    # Stored level back to zero, this run still without the sandbox: it comes back after a restart.
    assert hint.inner_text().strip() == "已恢复默认，重启后重新启用沙箱"
    assert button.is_disabled()

    _push(page, {"startupSandboxFallback": {"level": 0, "activeLevel": 0, "activeReason": "", "reason": ""}})
    assert hint.inner_text().strip() == "沙箱正常启用"
    assert button.is_disabled()
    assert errors == []


@pytest.mark.frontend
def test_the_startup_animation_shows_only_the_rows_that_apply_to_the_chosen_media(page: Page) -> None:
    errors = _install(page)
    _open(page, "desktop")
    assert "来源" not in _titles(page)        # folded
    fold = _unfold(page, "开屏动画")

    # The built-in animated opening: its playback is fixed, so no "after it ends" rows.
    assert _picked(_row(page, "来源")) == "预设"
    assert _picked(_row(page, "预设")) == "YUI 动态"
    seen = _titles(page)
    assert {"来源", "预设", "预览", "开屏窗口置顶", "屏幕占比"} <= set(seen)
    assert not {"自定义素材", "播放结束后", "等待特效", "窗口比例", "自定义比例"} & set(seen)

    # The still preset has no media at all: nothing to size.
    _forget(page)
    _pick(_row(page, "预设"), "静态")
    _settle(page)
    assert _patches(page) == [["startupMedia", {"preset": "static"}]]
    assert "屏幕占比" not in _titles(page)

    # Custom, nothing chosen yet: pick a file; no preview of nothing.
    _forget(page)
    _pick(_row(page, "来源"), "自定义")
    _settle(page)
    assert _patches(page) == [["startupMedia", {"source": "custom"}]]
    seen = _titles(page)
    assert "自定义素材" in seen and "预设" not in seen and "窗口比例" not in seen
    assert _row(page, "预览").locator(".nk-btn").is_disabled()
    media = _row(page, "自定义素材")
    assert media.locator(".nk-btn", has_text=re.compile("^恢复默认$")).is_disabled()

    # A still picture: measured on the page, handed to the shell as a file (never as a path).
    _forget(page)
    media.locator("input[type='file']").set_input_files({"name": "poster.png", "mimeType": "image/png", "buffer": PNG_1X1})
    _settle(page, 300)
    calls = page.evaluate("window.__nekoFakeShell.calls.filter((call) => call.type === 'importStartupMedia')")
    assert calls == [{"type": "importStartupMedia", "name": "poster.png", "size": len(PNG_1X1), "width": 1, "height": 1}]
    assert _patches(page) == []
    assert media.locator(".nk-setrow__value").inner_text().strip() == "图片 1×1"
    seen = _titles(page)
    assert {"屏幕占比", "窗口比例"} <= set(seen)
    assert not {"播放结束后", "等待特效", "自定义比例"} & set(seen)
    assert _row(page, "预览").locator(".nk-btn").is_enabled()

    # A GIF moves: what happens after it ends can be chosen, and looping has no waiting effects.
    media.locator("input[type='file']").set_input_files({"name": "wave.gif", "mimeType": "image/gif", "buffer": GIF_1X1})
    _settle(page, 300)
    assert media.locator(".nk-setrow__value").inner_text().strip() == "动图 1×1"
    assert {"播放结束后", "等待特效"} <= set(_titles(page))
    _forget(page)
    _pick(_row(page, "播放结束后"), "循环")
    _settle(page)
    assert _patches(page) == [["startupMediaPlaybackMode", "loop"]]
    assert "等待特效" not in _titles(page)

    # A custom ratio: both numbers go together, as one layout.
    _forget(page)
    ratio = _row(page, "窗口比例")
    ratio.scroll_into_view_if_needed()
    _choose(page, ratio, "自定义")
    _settle(page)
    custom = _row(page, "自定义比例")
    assert custom.is_visible()
    width, height = custom.locator(".nk-field input").nth(0), custom.locator(".nk-field input").nth(1)
    assert (width.input_value(), height.input_value()) == ("16", "9")
    width.fill("21")
    width.press("Enter")
    _settle(page)
    assert _patches(page) == [
        ["startupMediaLayout", {"screenPercent": 40, "aspectRatio": "custom", "customWidth": 16, "customHeight": 9}],
        ["startupMediaLayout", {"screenPercent": 40, "aspectRatio": "custom", "customWidth": 21, "customHeight": 9}],
    ]
    # Zero is not a size: marked, not sent.
    _forget(page)
    height.fill("0")
    height.press("Enter")
    _settle(page)
    assert _patches(page) == []
    assert height.get_attribute("aria-invalid") == "true"

    # A file that is not a picture or a video is refused on the page, with a sentence.
    _forget(page)
    media.locator("input[type='file']").set_input_files({"name": "notes.txt", "mimeType": "text/plain", "buffer": b"hello"})
    _settle(page, 200)
    assert page.evaluate("window.__nekoFakeShell.calls.length") == 0
    assert len(_status(page)) == 1 and "50MB" in _status(page)[0]

    # Restore default: back to the built-in opening, layout included.
    _forget(page)
    media.locator(".nk-btn", has_text=re.compile("^恢复默认$")).click()
    _settle(page)
    assert _patches(page) == [["startupMedia", None]]
    assert _picked(_row(page, "来源")) == "预设"
    assert _state(page, "startup.layout.customWidth") == 16
    assert fold.is_visible()
    assert errors == []


@pytest.mark.frontend
def test_the_startup_preview_and_its_switch_reach_the_shell(page: Page) -> None:
    errors = _install(page)
    _open(page, "desktop")
    _unfold(page, "开屏动画")
    _forget(page)
    _row(page, "预览").locator(".nk-btn").click()
    _row(page, "开屏窗口置顶").click()
    _settle(page)
    assert _invokes(page, "startupPreview.") == [["startupPreview.open"]]
    assert _patches(page) == [["startupMediaAlwaysOnTop", False]]
    assert _row(page, "开屏窗口置顶").get_attribute("aria-checked") == "false"

    slider = _row(page, "屏幕占比").locator("input.nk-slider")
    assert slider.input_value() == "40"
    _forget(page)
    slider.evaluate(
        """(input) => {
            input.value = '65';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.dispatchEvent(new Event('change', { bubbles: true }));
        }"""
    )
    _settle(page)
    assert _patches(page) == [
        ["startupMediaLayout", {"screenPercent": 65, "aspectRatio": "source", "customWidth": 16, "customHeight": 9}]
    ]
    assert _row(page, "屏幕占比").locator(".nk-setrow__value").inner_text().strip() == "65%"
    assert errors == []


# ── the "shortcuts" section ─────────────────────────────────


def _key(page: Page, action: str) -> Locator:
    return _shown(page).locator(f".nk-setrow[data-nk-hotkey='{action}']")


def _key_text(page: Page, action: str) -> str:
    return _key(page, action).locator(".nk-keyrec__text").inner_text().strip()


def _record(page: Page, action: str, keys: str) -> None:
    row = _key(page, action)
    row.scroll_into_view_if_needed()
    row.locator(".nk-keyrec__key").click()
    assert row.locator(".nk-keyrec").get_attribute("data-recording") == "true"
    page.keyboard.press(keys)
    _settle(page)


def _saved_hotkeys(page: Page) -> list[dict]:
    return [call[1]["hotkeys"] for call in _invokes(page, "hotkeys.save")]


@pytest.mark.frontend
def test_shortcuts_pause_the_global_keys_while_the_section_is_on_screen(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    assert _invokes(page, "hotkeys.setSession") == []
    _go(page, "hotkeys")
    assert _invokes(page, "hotkeys.setSession") == [["hotkeys.setSession", {"active": True}]]
    _go(page, "about")
    _go(page, "hotkeys")
    page.evaluate("window.NekoAvatarMenu.closeSettings()")
    _settle(page)
    assert _invokes(page, "hotkeys.setSession") == [
        ["hotkeys.setSession", {"active": True}],
        ["hotkeys.setSession", {"active": False}],
        ["hotkeys.setSession", {"active": True}],
        ["hotkeys.setSession", {"active": False}],
    ]
    assert page.evaluate("window.__nekoFakeShell.session.active") is False
    assert errors == []


@pytest.mark.frontend
def test_shortcuts_show_the_keys_the_shell_holds(page: Page) -> None:
    errors = _install(page)
    _open(page, "hotkeys")
    shown = {
        action: _key_text(page, action)
        for action in ("vrmGuidedMovement", "toggleVoiceSession", "toggleMute", "toggleJukeboxWindow", "toggleAllUI")
    }
    assert shown == {
        "vrmGuidedMovement": "F",
        "toggleVoiceSession": "F2",
        "toggleMute": "F5",
        "toggleJukeboxWindow": "未设置",
        "toggleAllUI": "F8",
    }
    # Twelve actions, each with a box of its own.
    assert _shown(page).locator(".nk-setrow[data-nk-hotkey]").count() == 12
    assert _shown(page).locator(".nk-keyrec").count() == 12
    # Already the defaults: nothing to restore.
    assert _row(page, "恢复默认").locator(".nk-btn").is_disabled()
    assert errors == []


@pytest.mark.frontend
def test_recording_a_key_saves_the_whole_set_at_once(page: Page) -> None:
    errors = _install(page)
    _open(page, "hotkeys")
    _forget(page)
    _record(page, "toggleJukeboxWindow", "F9")
    assert _key_text(page, "toggleJukeboxWindow") == "F9"
    saved = _saved_hotkeys(page)
    assert len(saved) == 1
    assert saved[0]["toggleJukeboxWindow"] == "F9"
    assert saved[0]["toggleVoiceSession"] == "F2" and saved[0]["vrmGuidedMovement"] == "F"
    assert len(saved[0]) == 12
    # The shell is told when a box starts and stops listening.
    assert _invokes(page, "hotkeys.setRecording") == [
        ["hotkeys.setRecording", {"active": True}],
        ["hotkeys.setRecording", {"active": False}],
    ]
    assert _state(page, "hotkeys.toggleJukeboxWindow") == "F9"

    # Modifiers are written in the shell's order, whatever order they were pressed in.
    _forget(page)
    _record(page, "selectGalgameChoiceA", "Shift+Control+K")
    assert _key_text(page, "selectGalgameChoiceA") == "Ctrl+Shift+K"
    assert _saved_hotkeys(page)[0]["selectGalgameChoiceA"] == "Ctrl+Shift+K"

    # Escape means "never mind": nothing is recorded, nothing saved, and the window stays open.
    _forget(page)
    row = _key(page, "toggleMute")
    row.locator(".nk-keyrec__key").click()
    page.keyboard.press("Escape")
    _settle(page)
    assert row.locator(".nk-keyrec").get_attribute("data-recording") == "false"
    assert _key_text(page, "toggleMute") == "F5"
    assert _saved_hotkeys(page) == []
    assert page.locator(".nk-set").count() == 1
    assert _row(page, "恢复默认").locator(".nk-btn").is_enabled()
    assert errors == []


@pytest.mark.frontend
def test_a_key_another_action_already_uses_is_stopped_on_the_page(page: Page) -> None:
    errors = _install(page)
    _open(page, "hotkeys")
    _forget(page)
    _record(page, "toggleMute", "F2")
    row = _key(page, "toggleMute")
    assert _key_text(page, "toggleMute") == "F5"
    assert row.locator(".nk-setrow__hint").inner_text().strip() == "「语音会话」已经在用 F2"
    assert "is-error" in (row.locator(".nk-keyrec").get_attribute("class") or "")
    assert _saved_hotkeys(page) == []

    # Touching the row again clears the complaint.
    _record(page, "toggleMute", "F10")
    assert _key_text(page, "toggleMute") == "F10"
    assert row.locator(".nk-setrow__hint").inner_text().strip() == "打开或关闭麦克风静音"
    assert "is-error" not in (row.locator(".nk-keyrec").get_attribute("class") or "")
    assert len(_saved_hotkeys(page)) == 1
    assert errors == []


@pytest.mark.frontend
def test_a_key_the_shell_refuses_goes_back_and_shows_the_shells_reason(page: Page) -> None:
    errors = _install(page)
    _open(page, "hotkeys")
    _forget(page)
    # A bare letter against the guided-movement key (a letter too): the shell cannot tell the layouts apart.
    _record(page, "toggleJukeboxWindow", "G")
    row = _key(page, "toggleJukeboxWindow")
    assert len(_saved_hotkeys(page)) == 1 and _saved_hotkeys(page)[0]["toggleJukeboxWindow"] == "G"
    assert _key_text(page, "toggleJukeboxWindow") == "未设置"
    assert "选点快捷键与全局快捷键 G" in row.locator(".nk-setrow__hint").inner_text()
    assert "is-error" in (row.locator(".nk-keyrec").get_attribute("class") or "")
    assert _state(page, "hotkeys.toggleJukeboxWindow") == ""

    # The guided-movement key is written by where the key sits, and may carry no global meaning.
    _forget(page)
    _record(page, "vrmGuidedMovement", "Alt+Digit3")
    assert _key_text(page, "vrmGuidedMovement") == "Alt+3"
    assert _saved_hotkeys(page)[0]["vrmGuidedMovement"] == "Alt+3"
    assert errors == []


@pytest.mark.frontend
def test_clearing_a_key_and_restoring_the_defaults_are_saves_too(page: Page) -> None:
    errors = _install(page)
    _open(page, "hotkeys")
    _forget(page)
    row = _key(page, "toggleMute")
    row.scroll_into_view_if_needed()
    clear = row.locator(".nk-keyrec__clear")
    assert clear.is_visible()
    clear.click()
    _settle(page)
    assert _saved_hotkeys(page)[0]["toggleMute"] == ""
    assert _key_text(page, "toggleMute") == "未设置"
    assert not clear.is_visible()              # nothing left to clear
    # A box without a key has no clear button either.
    assert not _key(page, "toggleJukeboxWindow").locator(".nk-keyrec__clear").is_visible()

    restore = _row(page, "恢复默认").locator(".nk-btn")
    restore.scroll_into_view_if_needed()
    assert restore.is_enabled()
    _forget(page)
    restore.click()
    _settle(page)
    assert _saved_hotkeys(page) == [page.evaluate("window.__nekoFakeShell.state.defaultHotkeys")]
    assert _key_text(page, "toggleMute") == "F5"
    assert restore.is_disabled()
    assert errors == []


@pytest.mark.frontend
def test_the_master_switch_goes_through_the_shell_and_dims_the_card(page: Page) -> None:
    errors = _install(page)
    _open(page, "hotkeys")
    master = _row(page, "全局快捷键")
    card = master.locator("xpath=ancestor::section[contains(@class, 'nk-groupcard')]")
    assert master.get_attribute("aria-checked") == "true"
    assert card.get_attribute("data-nk-off") == "false"

    _forget(page)
    master.click()
    _settle(page)
    assert _invokes(page, "hotkeys.setEnabled") == [["hotkeys.setEnabled", {"enabled": False}]]
    assert master.get_attribute("aria-checked") == "false"
    assert card.get_attribute("data-nk-off") == "true"
    # The guided-movement key is not a global key: it sits in a card of its own, not dimmed.
    local = _key(page, "vrmGuidedMovement").locator("xpath=ancestor::section[contains(@class, 'nk-groupcard')]")
    assert local.get_attribute("data-nk-off") != "true"

    # Changed elsewhere: keys and the switch follow the pushed snapshot.
    _push(page, {"hotkeysEnabled": True, "hotkeys": {"toggleMute": "F11"}})
    assert master.get_attribute("aria-checked") == "true"
    assert _key_text(page, "toggleMute") == "F11"
    assert errors == []


# ── the "about" section ─────────────────────────────────────


@pytest.mark.frontend
def test_about_shows_the_version_and_opens_the_feedback_window_through_the_shell(page: Page) -> None:
    errors = _install(page)
    _open(page, "about")
    assert _row(page, "版本").locator(".nk-setrow__value").inner_text().strip() == "0.0.0-test"
    assert "GitHub Releases" in _shown(page).locator(".nk-setapp__note").inner_text()

    _forget(page)
    _shown(page).locator(".nk-setrow--link").filter(
        has=page.locator(".nk-setrow__title", has_text=re.compile("^反馈与建议$"))
    ).click()
    _settle(page)
    assert _patches(page) == [["openFeedback", True]]
    assert errors == []


# ── her own page: the tile hands over to the shell's window ─


@pytest.mark.frontend
def test_in_her_page_the_settings_entry_asks_the_shell_for_its_window(page: Page) -> None:
    errors = _install(page)
    page.evaluate("window.__nekoFakeShell.installPetPageOpener()")
    # Her page has a manager; a stub is enough to be told apart from the standalone window.
    page.evaluate(
        """() => {
            window.__closed = [];
            window.__manager = { closePopupById: (id) => { window.__closed.push(id); } };
            window.NekoAvatarMenu.openSettings(window.__manager, 'live2d', 'voice');
        }"""
    )
    _settle(page, 150)
    calls = page.evaluate("window.__nekoFakeShell.calls.filter((call) => call.type === 'openWindow')")
    assert calls == [{"type": "openWindow", "section": "voice"}]
    assert page.locator(".nk-set").count() == 0
    assert page.evaluate("window.__closed") == ["settings"]

    # During the tutorial the settings stay in the page: the tutorial points at rows in it.
    page.evaluate(
        """() => {
            window.__nekoFakeShell.calls.length = 0;
            window.isInTutorial = true;
            window.NekoAvatarMenu.openSettings(window.__manager, 'live2d', 'chat');
        }"""
    )
    page.wait_for_selector(".nk-set__section[data-nk-section='chat']:not([hidden])")
    assert page.evaluate("window.__nekoFakeShell.calls.filter((call) => call.type === 'openWindow')") == []
    page.evaluate("window.NekoAvatarMenu.closeSettings()")
    page.wait_for_selector(".nk-set", state="detached")

    # The shell could not open its window: fall back to the page.
    page.evaluate(
        """() => {
            window.isInTutorial = false;
            window.__nekoFakeShell.answers.openWindow = false;
            window.NekoAvatarMenu.openSettings(window.__manager, 'live2d', 'chat');
        }"""
    )
    page.wait_for_selector(".nk-set__section[data-nk-section='chat']:not([hidden])")
    assert errors == []


# ── a browser: the same scripts, no shell ───────────────────


@pytest.mark.frontend
def test_without_the_shell_there_are_no_shortcuts_no_about_and_desktop_is_one_row(page: Page) -> None:
    errors = _install(page, shell=False)
    assert page.evaluate("typeof window.nekoDesktopSettings") == "undefined"
    _open(page, "chat")
    assert _nav(page) == HER_SECTIONS + ["|", "desktop"]

    _go(page, "desktop")
    assert _titles(page, visible_only=False) == ["开机自启"]
    assert _shown(page).locator(".nk-disclosure, .nk-field, .nk-btn").count() == 0
    hint = _row(page, "开机自启").locator(".nk-setrow__hint")
    assert hint.inner_text().strip() == "只在桌面版里可用"
    assert hint.evaluate("(node) => getComputedStyle(node).fontStyle") == "italic"

    # Asking for a section that is not there lands on the first one instead of an empty window.
    page.evaluate("window.NekoAvatarMenu.closeSettings()")
    page.wait_for_selector(".nk-set", state="detached")
    page.evaluate("window.NekoAvatarMenu.openSettings(null, 'live2d', 'hotkeys')")
    page.wait_for_selector(".nk-set__section[data-nk-section='chat']:not([hidden])")
    assert errors == []


@pytest.mark.frontend
def test_without_the_shell_her_sections_have_none_of_the_desktop_rows(page: Page) -> None:
    errors = _install(page, shell=False)
    _open(page, "chat")
    for section in HER_SECTIONS:
        _go(page, section)
        titles = _titles(page, visible_only=False)
        unexpected = set(DESKTOP_ONLY.get(section, [])) & set(titles)
        assert not unexpected, (section, sorted(unexpected))
        assert not _shown(page).locator(".nk-set__lead", has_text="她现在不在桌面上").count(), section

    # The theme keeps its two settings, and the entry cards are the two that need no manager.
    _go(page, "appearance")
    labels = [text.strip() for text in _row(page, "主题").locator(".nk-track button").all_inner_texts()]
    assert labels == ["晴窗", "星辉"]
    _go(page, "character")
    names = [text.strip() for text in _shown(page).locator(".nk-set__card-title").all_inner_texts()]
    assert names == ["记忆", "AI 服务"]
    assert errors == []


@pytest.mark.frontend
def test_the_desktop_rows_are_exactly_what_the_shell_adds(page: Page) -> None:
    # The control for the two tests above: same page, with the shell. Every row listed as
    # desktop-only is there, so its absence without the shell is because of the shell.
    errors = _install(page)
    _open(page, "chat")
    for section, wanted in DESKTOP_ONLY.items():
        _go(page, section)
        titles = _titles(page, visible_only=False)
        assert set(wanted) <= set(titles), (section, sorted(set(wanted) - set(titles)))
    assert errors == []


ALL_LOCALES = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")

TRACK_CARD_AUDIT = """() => {
    const cards = Array.from(document.querySelectorAll('.nk-set__section:not([hidden]) .nk-groupcard'));
    const report = [];
    for (const card of cards) {
        const tracks = Array.from(card.querySelectorAll('.nk-setrow--track .nk-track'))
            .filter((el) => el.getClientRects().length > 0);
        if (tracks.length < 2) continue;
        const rows = tracks.map((track) => {
            const row = track.closest('.nk-setrow--track');
            const title = (row.querySelector('.nk-setrow__title')?.textContent || '').trim();
            const stops = Array.from(track.querySelectorAll(':scope > button'));
            const edgeRight = (track.closest('.nk-setrow__ctl') || track).getBoundingClientRect().right;
            const leftEdge = stops[0].getBoundingClientRect().left;
            const dotXs = stops.map((btn) => {
                const r = btn.getBoundingClientRect();
                return r.left + r.width / 2;
            });
            const labels = stops.map((btn, index) => {
                const span = btn.querySelector('span') || btn;
                const range = document.createRange();
                range.selectNodeContents(span);
                const rects = Array.from(range.getClientRects()).filter((r) => r.width > 0.5 && r.height > 0.5);
                const lines = new Set(rects.map((r) => Math.round(r.top))).size;
                const inkLeft = rects.length ? Math.min(...rects.map((r) => r.left)) : 0;
                const inkRight = rects.length ? Math.max(...rects.map((r) => r.right)) : 0;
                const dot = dotXs[index];
                const room = index === 0 ? 2 * (dot - leftEdge) : index === stops.length - 1 ? 2 * (edgeRight - dot) : Infinity;
                const width = inkRight - inkLeft;
                return {
                    text: (span.textContent || '').trim(),
                    lines,
                    centerOff: Math.round((((inkLeft + inkRight) / 2) - dot) * 100) / 100,
                    fitsRoom: width <= room + 1,
                };
            });
            return { title, xsFromRight: dotXs.slice().reverse(), labels };
        });
        const maxCols = Math.max(...rows.map((r) => r.xsFromRight.length));
        const spreads = [];
        for (let col = 0; col < maxCols; col += 1) {
            const present = rows.filter((r) => r.xsFromRight.length > col);
            if (present.length < 2) continue;
            const xs = present.map((r) => r.xsFromRight[col]);
            spreads.push({
                colFromRight: col,
                spread: Math.round((Math.max(...xs) - Math.min(...xs)) * 100) / 100,
                rows: present.map((r) => r.title),
            });
        }
        report.push({ rows, spreads });
    }
    return report;
}"""


@pytest.mark.frontend
def test_stacked_track_rows_align_every_column_and_keep_form_labels_single_line_across_all_locales(page: Page) -> None:
    locales = {
        lang: json.loads((ROOT / "static" / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
        for lang in ALL_LOCALES
    }
    errors = _install(page)
    page.evaluate(
        """(bundles) => {
            window.__testLocaleBundles = bundles;
            window.__testLocale = 'zh-CN';
            const lookup = (obj, key) => key.split('.').reduce(
                (acc, part) => (acc && typeof acc === 'object' ? acc[part] : undefined),
                obj,
            );
            window.t = (key, fallback) => {
                const hit = lookup(window.__testLocaleBundles[window.__testLocale], key);
                if (typeof hit === 'string') return hit;
                if (typeof fallback === 'string') return fallback;
                if (fallback && typeof fallback.defaultValue === 'string') return fallback.defaultValue;
                return key;
            };
            window.__setTestLocale = (lang) => {
                window.__testLocale = lang;
                document.documentElement.lang = lang;
                document.querySelectorAll('[data-i18n]').forEach((node) => {
                    const key = node.getAttribute('data-i18n');
                    if (key) node.textContent = window.t(key, node.textContent);
                });
                window.dispatchEvent(new CustomEvent('localechange', { detail: { language: lang } }));
            };
        }""",
        locales,
    )
    _open(page, "avatar")

    # Configure custom animated startup media so desktop -> startup media shows both 2-stop and 3-stop tracks.
    _push(
        page,
        {
            "startup": {
                "selection": {"source": "custom"},
                "media": {"asset": "wave.gif", "kind": "image", "width": 640, "height": 480, "animated": True},
                "layout": {"aspectRatio": "custom"},
            }
        },
    )

    for lang in ALL_LOCALES:
        page.evaluate("(lang) => window.__setTestLocale(lang)", lang)
        page.wait_for_timeout(40)
        for section in ("avatar", "appearance", "desktop"):
            _go(page, section)
            if section == "desktop":
                page.evaluate(
                    "() => document.querySelectorAll('.nk-set__section:not([hidden]) "
                    ".nk-disclosure__head[aria-expanded=false]').forEach((h) => h.click())"
                )
                page.wait_for_timeout(40)
            report = page.evaluate(TRACK_CARD_AUDIT)
            assert report, (lang, section)
            for card in report:
                for col in card["spreads"]:
                    assert col["spread"] <= 1.0, (lang, section, col)
                for row in card["rows"]:
                    for label in row["labels"]:
                        if label["fitsRoom"]:
                            assert abs(label["centerOff"]) <= 1.0, (lang, section, row["title"], label)
            if section == "avatar":
                # First multi-track card is the cat form card (startupForm + goodbyeForm): all labels stay 1 line.
                form_card = report[0]
                assert len(form_card["rows"]) == 2, (lang, form_card)
                for row in form_card["rows"]:
                    for label in row["labels"]:
                        assert label["lines"] == 1, (lang, row["title"], label)
            elif section == "desktop":
                # Precondition guard: custom animated startup media must have both the source row (2 stops)
                # and the playback-end row (3 stops) present in the audited card so this check cannot pass vacuously.
                desktop_copy = locales[lang]["avatarMenu"]["settings"]["desktop"]
                source_title = desktop_copy["startupMediaSource"]
                playback_title = desktop_copy["startupMediaPlaybackMode"]
                startup_card = next(
                    (
                        card
                        for card in report
                        if {r["title"] for r in card["rows"]} >= {source_title, playback_title}
                    ),
                    None,
                )
                assert startup_card is not None, (lang, source_title, playback_title, report)
                playback_row = next(r for r in startup_card["rows"] if r["title"] == playback_title)
                assert len(playback_row["labels"]) == 3, (lang, playback_row)
                if lang == "ru":
                    black_label = desktop_copy["startupMediaPlaybackBlack"]
                    middle_stop = next(
                        (lb for lb in playback_row["labels"] if lb["text"] == black_label),
                        None,
                    )
                    assert middle_stop is not None and middle_stop["lines"] >= 2, (lang, playback_row)

    # Toggling server mode (petAvailable) rebuilds the active avatar section in place; fitTracks must re-run.
    page.evaluate("() => window.__setTestLocale('en')")
    _go(page, "avatar")
    for available in (False, True):
        _push(page, {"petPrefs": {"available": available}})
        report = page.evaluate(TRACK_CARD_AUDIT)
        assert report, available
        form_card = report[0]
        for col in form_card["spreads"]:
            assert col["spread"] <= 1.0, (available, col)
        for row in form_card["rows"]:
            for label in row["labels"]:
                assert label["lines"] == 1, (available, row["title"], label)
    assert errors == []


@pytest.mark.frontend
def test_track_rows_refit_on_custom_value_and_collapse(page: Page) -> None:
    ru_bundle = json.loads((ROOT / "static" / "locales" / "ru.json").read_text(encoding="utf-8"))
    en_bundle = json.loads((ROOT / "static" / "locales" / "en.json").read_text(encoding="utf-8"))
    errors = _install(page)
    page.evaluate(
        """(bundles) => {
            window.__testBundles = bundles;
            window.__testLang = 'ru';
            const lookup = (obj, key) => key.split('.').reduce(
                (acc, part) => (acc && typeof acc === 'object' ? acc[part] : undefined),
                obj,
            );
            window.t = (key, fallback) => {
                const hit = lookup(window.__testBundles[window.__testLang], key);
                if (typeof hit === 'string') return hit;
                if (typeof fallback === 'string') return fallback;
                if (fallback && typeof fallback.defaultValue === 'string') return fallback.defaultValue;
                return key;
            };
            window.__switchLang = (lang) => {
                window.__testLang = lang;
                document.documentElement.lang = lang;
                document.querySelectorAll('[data-i18n]').forEach((node) => {
                    const key = node.getAttribute('data-i18n');
                    if (key) node.textContent = window.t(key, node.textContent);
                });
                window.dispatchEvent(new CustomEvent('localechange', { detail: { language: lang } }));
            };
            document.documentElement.lang = 'ru';
        }""",
        {"ru": ru_bundle, "en": en_bundle},
    )
    # 1. Narrow viewport: showing a non-preset custom value (e.g. "450 tokens") on a 4-stop track
    # must re-run fitTracks() so the last stop label is not clipped off the right edge of its row.
    page.set_viewport_size({"width": 520, "height": 760})
    _open(page, "advanced")
    before_custom = page.evaluate(
        """() => {
            const rows = Array.from(document.querySelectorAll('.nk-set__section:not([hidden]) .nk-setrow--track'));
            const target = rows.find((r) => r.querySelectorAll('.nk-track > button').length === 4);
            if (!target) return null;
            const track = target.querySelector('.nk-track');
            const val = target.querySelector('.nk-setrow__value');
            return {
                step: parseFloat(getComputedStyle(track).getPropertyValue('--nk-track-step')),
                valVisible: !!val && val.getClientRects().length > 0,
            };
        }"""
    )
    assert before_custom is not None and before_custom["valVisible"] is False, before_custom
    page.evaluate(
        """() => {
            if (window.NekoSettingsStore) {
                window.NekoSettingsStore.set('textGuardMaxLength', 450);
            }
        }"""
    )
    page.wait_for_timeout(50)
    after_custom = page.evaluate(
        """() => {
            const rows = Array.from(document.querySelectorAll('.nk-set__section:not([hidden]) .nk-setrow--track'));
            const target = rows.find((r) => r.querySelectorAll('.nk-track > button').length === 4);
            if (!target) return null;
            const track = target.querySelector('.nk-track');
            const ctl = target.querySelector('.nk-setrow__ctl');
            const val = target.querySelector('.nk-setrow__value');
            const lastSpan = track.querySelector('button:last-of-type > span');
            const ctlRect = ctl.getBoundingClientRect();
            const spanRect = lastSpan.getBoundingClientRect();
            return {
                step: parseFloat(getComputedStyle(track).getPropertyValue('--nk-track-step')),
                valVisible: !!val && val.getClientRects().length > 0,
                valText: val ? val.textContent.trim() : '',
                lastSpanOverflow: Math.round((spanRect.right - ctlRect.right) * 100) / 100,
            };
        }"""
    )
    assert after_custom is not None and after_custom["valVisible"] is True, after_custom
    assert "450" in after_custom["valText"], after_custom
    assert after_custom["step"] < before_custom["step"], (before_custom, after_custom)
    assert after_custom["lastSpanOverflow"] <= 1.0, after_custom

    # 2. Hiding a wide track row (showWhen) or collapsing a disclosure refits remaining tracks in the same card.
    page.set_viewport_size({"width": 1060, "height": 760})
    page.evaluate("() => window.__switchLang('en')")
    _go(page, "desktop")
    _push(
        page,
        {
            "startup": {
                "selection": {"source": "custom"},
                "media": {"asset": "wave.gif", "kind": "image", "width": 640, "height": 480, "animated": True},
                "layout": {"aspectRatio": "custom"},
            }
        },
    )
    page.evaluate(
        "() => document.querySelectorAll('.nk-set__section:not([hidden]) .nk-disclosure__head[aria-expanded=false]').forEach((h) => h.click())"
    )
    page.wait_for_timeout(40)
    step_expanded = page.evaluate(
        """() => {
            const track = document.querySelector('.nk-set__section:not([hidden]) .nk-disclosure__body .nk-setrow--track .nk-track');
            return track ? parseFloat(getComputedStyle(track).getPropertyValue('--nk-track-step')) : null;
        }"""
    )
    assert step_expanded is not None and step_expanded >= 90, step_expanded
    _push(
        page,
        {
            "startup": {
                "selection": {"source": "preset", "preset": "static"},
                "media": None,
            }
        },
    )
    page.wait_for_timeout(40)
    step_collapsed = page.evaluate(
        """() => {
            const track = document.querySelector('.nk-set__section:not([hidden]) .nk-disclosure__body .nk-setrow--track .nk-track');
            return track ? parseFloat(getComputedStyle(track).getPropertyValue('--nk-track-step')) : null;
        }"""
    )
    assert step_collapsed is not None and step_collapsed < step_expanded, (step_expanded, step_collapsed)

    # 3. Collapsing a NekoUI.createDisclosure inside a .nk-groupcard shrinks remaining tracks back down.
    disclosure_steps = page.evaluate(
        """() => {
            const section = document.querySelector('.nk-set__section:not([hidden])');
            const card = document.createElement('div');
            card.className = 'nk-groupcard';
            const makeRow = (opts) => {
                const row = document.createElement('div');
                row.className = 'nk-setrow nk-setrow--track';
                const ctl = document.createElement('div');
                ctl.className = 'nk-setrow__ctl';
                const trk = window.NekoUI.createTrack({ options: opts, value: opts[0].value, ordered: false });
                ctl.appendChild(trk.element);
                row.appendChild(ctl);
                return { row, track: trk.element };
            };
            const shortRow = makeRow([{ value: 'a', label: 'A' }, { value: 'b', label: 'B' }]);
            const disc = window.NekoUI.createDisclosure({ title: 'More', open: false });
            const wideRow = makeRow([
                { value: '1', label: 'Ожидать на чёрном экране' },
                { value: '2', label: 'Оставить последний кадр' },
            ]);
            disc.body.appendChild(wideRow.row);
            card.appendChild(shortRow.row);
            card.appendChild(disc.element);
            section.appendChild(card);
            window.NekoUI.fitTracks(card);
            const initial = parseFloat(getComputedStyle(shortRow.track).getPropertyValue('--nk-track-step'));
            disc.setOpen(true);
            const opened = parseFloat(getComputedStyle(shortRow.track).getPropertyValue('--nk-track-step'));
            disc.setOpen(false);
            const closed = parseFloat(getComputedStyle(shortRow.track).getPropertyValue('--nk-track-step'));
            card.remove();
            return { initial, opened, closed };
        }"""
    )
    assert disclosure_steps["opened"] > disclosure_steps["initial"], disclosure_steps
    assert disclosure_steps["closed"] == disclosure_steps["initial"], disclosure_steps
    assert errors == []
