"""Loose ends of the settings window that only exist next to the desktop shell.

The microphone test in the voice section, the "connect accounts" entry behind a topic,
the sound-effects volume row, the one-off notices of the ports group and the two
navigation icons. All of it is driven here through the stand-in shell
(settings_fake_shell.js): no backend, no real shell, no avatar manager.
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
    ROOT / "static" / "css" / "neko-avatar-menu-app.css",
]
BASE_SCRIPTS = [
    ROOT / "static" / "avatar" / "avatar-ui-icons.js",
    ROOT / "static" / "neko-ui.js",
]
FAKE_SHELL = ROOT / "tests" / "frontend" / "settings_fake_shell.js"
MENU_SCRIPTS = [
    ROOT / "static" / "avatar" / "avatar-ui-menu.js",
    ROOT / "static" / "avatar" / "avatar-ui-menu-app.js",
    ROOT / "static" / "avatar" / "avatar-ui-menu-hotkeys.js",
]

IDLE_HINT = "说几句话，看音量条动不动；15 秒后自己停"
FAILED_HINT = "没能打开麦克风，检查一下设备和权限"
RETRY_HINT = "暂时读不到音量，正在重试"
LIVE_HINTS = {
    "音量正常",
    "声音偏小，可以把麦克风增益调高一点",
    "声音偏大，可以把麦克风增益调低一点",
}

# Lets a test decide what the shell answers to one action, on top of the stand-in's own answers.
OVERRIDE_INVOKE = """() => {
    const bridge = window.nekoDesktopSettings;
    const real = bridge.invoke.bind(bridge);
    window.__override = {};
    bridge.invoke = (action, payload) => {
        const forced = window.__override[action];
        if (forced === undefined) return real(action, payload);
        window.__nekoFakeShell.calls.push({ type: 'invoke', action, payload });
        return new Promise((resolve) => setTimeout(() => resolve(JSON.parse(JSON.stringify(forced))), 0));
    };
}"""


def _install(page: Page, shell: bool = True, before_open: str | None = None) -> list[str]:
    """A blank page with the settings window's own styles and scripts, with or without the stand-in shell."""
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": 1280, "height": 900})
    page.set_content("<body></body>")
    for style in STYLES:
        page.add_style_tag(path=str(style))
    for script in BASE_SCRIPTS:
        page.add_script_tag(path=str(script))
    add_migrated_domain_bundle(page, "app-settings-store")
    add_migrated_domain_bundle(page, "app-settings-desktop-keys")
    if shell:
        page.add_script_tag(path=str(FAKE_SHELL))
        assert page.evaluate("window.NekoSettingsStore.provider") == "fake-shell"
        page.evaluate(OVERRIDE_INVOKE)
    for script in MENU_SCRIPTS:
        page.add_script_tag(path=str(script))
    if before_open:
        page.evaluate(before_open)
        page.wait_for_timeout(50)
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


def _invoked(page: Page, action: str) -> int:
    return page.evaluate(
        "(action) => window.__nekoFakeShell.calls.filter((call) => call.type === 'invoke' && call.action === action).length",
        action,
    )


def _mic(page: Page) -> dict:
    return page.evaluate(
        """() => {
            const row = Array.from(document.querySelectorAll('.nk-set__section:not([hidden]) .nk-setrow--mictest'))[0];
            const hint = row.querySelector('.nk-setrow__hint');
            const meter = row.querySelector('.nk-meter');
            const button = row.querySelector('button');
            return {
                hint: hint.textContent, shown: !hint.hidden, tip: row.title,
                alarmed: hint.classList.contains('nk-invalid-note'),
                level: Number(meter.getAttribute('aria-valuenow')), tone: meter.getAttribute('data-tone'),
                button: button.textContent.trim(), disabled: button.disabled,
                testing: row.getAttribute('data-nk-testing'),
            };
        }"""
    )


def _mic_button(page: Page) -> Locator:
    return _shown(page).locator(".nk-setrow--mictest button")


@pytest.mark.frontend
def test_the_microphone_test_only_exists_next_to_the_shell_and_sits_under_the_gain(page: Page) -> None:
    errors = _install(page)
    _open(page, "voice")
    row = _row(page, "试麦")
    assert row.count() == 1
    titles = page.evaluate(
        """() => Array.from(document.querySelectorAll('.nk-set__section:not([hidden]) .nk-setrow__title'))
            .map((node) => node.textContent.trim())"""
    )
    assert titles.index("试麦") == titles.index("麦克风增益") + 1
    state = _mic(page)
    assert state == {
        # At rest the how-to lives in the tooltip; the hint slot is hidden, like the other rows of the card.
        "hint": IDLE_HINT, "shown": False, "tip": IDLE_HINT, "alarmed": False, "level": 0, "tone": "idle",
        "button": "开始", "disabled": False, "testing": "false",
    }
    # The meter and the button share the control cell of the row, the meter first.
    order = row.locator(".nk-setrow__ctl > *").evaluate_all("nodes => nodes.map((node) => node.className.split(' ')[0])")
    assert order == ["nk-meter", "nk-btn"]
    assert errors == []


@pytest.mark.frontend
def test_without_the_shell_there_is_no_microphone_test(page: Page) -> None:
    errors = _install(page, shell=False)
    _open(page, "voice")
    assert _row(page, "试麦").count() == 0
    assert _row(page, "麦克风增益").count() == 1
    assert errors == []


@pytest.mark.frontend
def test_a_round_shows_the_level_and_stop_tells_the_shell(page: Page) -> None:
    errors = _install(page)
    _open(page, "voice")
    _mic_button(page).click()
    page.wait_for_function("document.querySelector('.nk-setrow--mictest .nk-meter').getAttribute('aria-valuenow') > 0")
    state = _mic(page)
    assert state["button"] == "停止" and state["testing"] == "true" and state["disabled"] is False
    assert state["hint"] in LIVE_HINTS and state["tone"] in {"normal", "low", "high"}
    assert _invoked(page, "micTest.start") == 1
    # Sampling goes on at its own pace, one request at a time.
    before = _invoked(page, "micTest.sample")
    page.wait_for_timeout(400)
    after = _invoked(page, "micTest.sample")
    assert 2 <= after - before <= 6

    _mic_button(page).click()
    page.wait_for_timeout(100)
    assert _mic(page) == {
        # At rest the how-to lives in the tooltip; the hint slot is hidden, like the other rows of the card.
        "hint": IDLE_HINT, "shown": False, "tip": IDLE_HINT, "alarmed": False, "level": 0, "tone": "idle",
        "button": "开始", "disabled": False, "testing": "false",
    }
    assert _invoked(page, "micTest.stop") == 1
    # Stopped means stopped: no more samples are asked for.
    settled = _invoked(page, "micTest.sample")
    page.wait_for_timeout(300)
    assert _invoked(page, "micTest.sample") == settled
    assert errors == []


@pytest.mark.frontend
def test_a_failed_sample_ends_the_round_with_a_warning_and_releases_the_microphone(page: Page) -> None:
    errors = _install(page)
    _open(page, "voice")
    _mic_button(page).click()
    page.wait_for_function("document.querySelector('.nk-setrow--mictest').getAttribute('data-nk-testing') === 'true'")
    page.evaluate("window.__override['micTest.sample'] = { ok: true, recording: false, percent: 0, tone: 'idle', failed: true }")
    page.wait_for_function("document.querySelector('.nk-setrow--mictest').getAttribute('data-nk-testing') === 'false'")
    state = _mic(page)
    assert state["hint"] == FAILED_HINT and state["alarmed"] is True
    assert state["button"] == "开始" and state["level"] == 0
    assert _invoked(page, "micTest.stop") == 1

    # The warning stays until the next round starts.
    page.evaluate("delete window.__override['micTest.sample']")
    _mic_button(page).click()
    page.wait_for_function("document.querySelector('.nk-setrow--mictest .nk-meter').getAttribute('aria-valuenow') > 0")
    assert _mic(page)["alarmed"] is False
    _mic_button(page).click()
    assert errors == []


@pytest.mark.frontend
def test_a_round_her_page_no_longer_has_just_ends(page: Page) -> None:
    errors = _install(page)
    _open(page, "voice")
    _mic_button(page).click()
    page.wait_for_function("document.querySelector('.nk-setrow--mictest').getAttribute('data-nk-testing') === 'true'")
    page.evaluate("window.__override['micTest.sample'] = { ok: true, recording: false, percent: 0, tone: 'idle', noSession: true }")
    page.wait_for_function("document.querySelector('.nk-setrow--mictest').getAttribute('data-nk-testing') === 'false'")
    state = _mic(page)
    assert state["hint"] == IDLE_HINT and state["alarmed"] is False
    # Nothing is left to release on her side.
    assert _invoked(page, "micTest.stop") == 0
    assert errors == []


@pytest.mark.frontend
def test_no_answer_shows_retrying_first_and_gives_up_after_a_moment(page: Page) -> None:
    errors = _install(page)
    _open(page, "voice")
    _mic_button(page).click()
    page.wait_for_function("document.querySelector('.nk-setrow--mictest .nk-meter').getAttribute('aria-valuenow') > 0")
    page.evaluate("window.__override['micTest.sample'] = { ok: true, recording: false, percent: 0, tone: 'idle', unavailable: true }")
    page.wait_for_function(
        "(text) => document.querySelector('.nk-setrow--mictest .nk-setrow__hint').textContent === text", arg=RETRY_HINT
    )
    state = _mic(page)
    # It does not sit on the last level it heard while nobody is sampling.
    assert state["level"] == 0 and state["testing"] == "true" and state["alarmed"] is False
    page.wait_for_function(
        "document.querySelector('.nk-setrow--mictest').getAttribute('data-nk-testing') === 'false'", timeout=4000
    )
    assert _mic(page)["hint"] == FAILED_HINT
    assert _invoked(page, "micTest.stop") == 1
    assert errors == []


@pytest.mark.frontend
def test_a_refused_start_is_a_failure_with_nothing_to_release(page: Page) -> None:
    errors = _install(page)
    _open(page, "voice")
    page.evaluate("window.__override['micTest.start'] = { ok: false }")
    _mic_button(page).click()
    page.wait_for_function(
        "(text) => document.querySelector('.nk-setrow--mictest .nk-setrow__hint').textContent === text", arg=FAILED_HINT
    )
    state = _mic(page)
    assert state["button"] == "开始" and state["testing"] == "false" and state["alarmed"] is True
    assert _invoked(page, "micTest.sample") == 0
    assert _invoked(page, "micTest.stop") == 0
    assert errors == []


@pytest.mark.frontend
def test_stopping_while_the_microphone_is_still_opening_drops_the_late_answer(page: Page) -> None:
    errors = _install(page)
    _open(page, "voice")
    page.evaluate("window.__nekoFakeShell.hold()")
    _mic_button(page).click()
    page.wait_for_timeout(80)
    state = _mic(page)
    assert state["button"] == "停止" and state["testing"] == "true"
    _mic_button(page).click()
    page.wait_for_timeout(50)
    assert _mic(page)["button"] == "开始"
    page.evaluate("window.__nekoFakeShell.release()")
    page.wait_for_timeout(300)
    # The start that came back after the stop does not bring the round back to life.
    state = _mic(page)
    assert state == {
        # At rest the how-to lives in the tooltip; the hint slot is hidden, like the other rows of the card.
        "hint": IDLE_HINT, "shown": False, "tip": IDLE_HINT, "alarmed": False, "level": 0, "tone": "idle",
        "button": "开始", "disabled": False, "testing": "false",
    }
    assert _invoked(page, "micTest.sample") == 0
    assert _invoked(page, "micTest.stop") == 1
    assert errors == []


@pytest.mark.frontend
def test_a_round_ends_by_itself_after_fifteen_seconds(page: Page) -> None:
    errors = _install(page)
    _open(page, "voice")
    _mic_button(page).click()
    page.wait_for_function("document.querySelector('.nk-setrow--mictest .nk-meter').getAttribute('aria-valuenow') > 0")
    # Fourteen and a half seconds pass at once; samples keep arriving, so this is a normal end.
    page.evaluate("() => { const real = Date.now.bind(Date); Date.now = () => real() + 14500; }")
    page.wait_for_timeout(250)
    assert _mic(page)["testing"] == "true"
    page.wait_for_function(
        "document.querySelector('.nk-setrow--mictest').getAttribute('data-nk-testing') === 'false'", timeout=3000
    )
    state = _mic(page)
    assert state["hint"] == IDLE_HINT and state["alarmed"] is False and state["button"] == "开始"
    assert _invoked(page, "micTest.stop") == 1
    assert errors == []


@pytest.mark.frontend
def test_leaving_the_section_or_closing_the_window_stops_the_round(page: Page) -> None:
    errors = _install(page)
    _open(page, "voice")
    _mic_button(page).click()
    page.wait_for_function("document.querySelector('.nk-setrow--mictest .nk-meter').getAttribute('aria-valuenow') > 0")
    page.locator(".nk-set__navbtn[data-nk-nav='chat']").click()
    page.wait_for_timeout(100)
    assert _invoked(page, "micTest.stop") == 1
    page.locator(".nk-set__navbtn[data-nk-nav='voice']").click()
    page.wait_for_timeout(100)
    assert _mic(page)["button"] == "开始"

    _mic_button(page).click()
    page.wait_for_function("document.querySelector('.nk-setrow--mictest .nk-meter').getAttribute('aria-valuenow') > 0")
    page.evaluate("window.NekoAvatarMenu.closeSettings()")
    page.wait_for_timeout(150)
    assert _invoked(page, "micTest.stop") == 2
    settled = _invoked(page, "micTest.sample")
    page.wait_for_timeout(300)
    assert _invoked(page, "micTest.sample") == settled
    assert errors == []


@pytest.mark.frontend
def test_connect_accounts_follows_the_personal_topic_and_asks_the_shell_to_open_the_page(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    cell = _cell(page, "个人动态")
    link = cell.locator(".nk-topic__link")
    assert link.count() == 1
    assert link.get_attribute("aria-label") == "连接账号"
    # Only that one topic has an entry behind it.
    assert _shown(page).locator(".nk-check .nk-topic__link").count() == 1
    checked = cell.locator("input").is_checked()
    link.click()
    page.wait_for_timeout(100)
    opened = page.evaluate(
        "window.__nekoFakeShell.calls.filter((call) => call.type === 'applyPatch' && call.key === 'openPetPage').map((call) => call.value)"
    )
    assert opened == ["auth"]
    # The entry is not the checkbox: the topic stays as it was.
    assert cell.locator("input").is_checked() == checked
    # The rest of the cell still toggles the topic.
    cell.click(position={"x": 14, "y": 14})
    page.wait_for_timeout(100)
    assert page.evaluate(
        "window.__nekoFakeShell.calls.some((call) => call.type === 'applyPatch' && call.key === 'petPreference'"
        " && call.value.key === 'proactivePersonalChatEnabled')"
    )
    assert errors == []


@pytest.mark.frontend
def test_the_connect_accounts_entry_sits_on_the_line_of_the_topic_name_without_making_the_cell_taller(page: Page) -> None:
    errors = _install(page)
    _open(page, "chat")
    boxes = page.evaluate(
        """() => {
            const cells = Array.from(document.querySelectorAll('.nk-set__section:not([hidden]) .nk-topics .nk-check'));
            const mine = cells.find((cell) => cell.querySelector('.nk-topic__link'));
            const other = cells.find((cell) => !cell.querySelector('.nk-topic__link'));
            const box = (node) => { const rect = node.getBoundingClientRect(); return { top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right }; };
            const middle = (node) => { const rect = node.getBoundingClientRect(); return (rect.top + rect.bottom) / 2; };
            return {
                height: mine.getBoundingClientRect().height, otherHeight: other.getBoundingClientRect().height,
                title: box(mine.querySelector('.nk-check__title')), link: box(mine.querySelector('.nk-topic__link')),
                titleMiddle: middle(mine.querySelector('.nk-check__title')), linkMiddle: middle(mine.querySelector('.nk-topic__link')),
                markMiddle: middle(mine.querySelector('.nk-pawmark')),
            };
        }"""
    )
    assert boxes["height"] == boxes["otherHeight"]
    assert boxes["link"]["left"] >= boxes["title"]["right"]
    assert abs(boxes["titleMiddle"] - boxes["linkMiddle"]) <= 0.5
    assert abs(boxes["titleMiddle"] - boxes["markMiddle"]) <= 0.5
    assert errors == []


@pytest.mark.frontend
def test_without_the_shell_the_topic_cells_have_no_entry_behind_them(page: Page) -> None:
    errors = _install(page, shell=False)
    _open(page, "chat")
    assert _shown(page).locator(".nk-check .nk-topic__link").count() == 0
    assert errors == []


@pytest.mark.frontend
def test_the_sound_effects_row_needs_somewhere_to_read_and_write(page: Page) -> None:
    errors = _install(page)
    _open(page, "voice")
    assert _row(page, "系统音效").count() == 1
    assert _row(page, "她的音量").count() == 1
    page.evaluate("window.NekoAvatarMenu.closeSettings()")
    page.wait_for_timeout(300)

    # An older shell does not carry the key over: the row is left out instead of being a dead slider.
    page.evaluate(
        "() => { delete window.__nekoFakeShell.state.petPrefs.sfxVolume; delete window.__nekoFakeShell.state.petPrefs.sfxMuted;"
        " window.__nekoFakeShell.pushChange(); }"
    )
    page.wait_for_timeout(50)
    _open(page, "voice")
    assert _row(page, "系统音效").count() == 0
    assert _row(page, "她的音量").count() == 1
    assert errors == []


def _open_ports(page: Page) -> Locator:
    _open(page, "desktop")
    group = _shown(page).locator(".nk-disclosure").filter(has_text="改了要重启").first
    group.locator(".nk-disclosure__head").first.click()
    page.wait_for_timeout(250)
    return group


@pytest.mark.frontend
def test_a_custom_address_that_cannot_be_reached_is_reported_in_the_ports_group(page: Page) -> None:
    errors = _install(page)
    group = _open_ports(page)
    status = group.locator(".nk-setapp__status").last
    assert not status.is_visible()
    page.evaluate("window.__nekoFakeShell.pushNotice({ type: 'portProbeFailed', url: 'http://10.0.0.2:48911/', error: 'timeout' })")
    page.wait_for_timeout(50)
    assert status.is_visible()
    assert status.text_content() == "自定义的主服务地址 http://10.0.0.2:48911/ 连不上，检查一下地址"
    assert "nk-status--danger" in status.get_attribute("class")
    # A notice of a kind this group does not know changes nothing.
    page.evaluate("window.NekoSettingsStore.notifyNotice({ type: 'somethingElse' })")
    assert status.text_content() == "自定义的主服务地址 http://10.0.0.2:48911/ 连不上，检查一下地址"
    assert errors == []


@pytest.mark.frontend
def test_a_restart_that_did_not_happen_gives_the_button_back(page: Page) -> None:
    errors = _install(page)
    group = _open_ports(page)
    restart = group.get_by_role("button", name="立即重启")
    assert not restart.is_visible()
    group.get_by_role("button", name="保存").click()
    page.wait_for_timeout(150)
    assert restart.is_visible()
    restart.click()
    page.wait_for_timeout(150)
    waiting = group.get_by_role("button", name="正在重启…")
    assert waiting.is_disabled()
    assert _invoked(page, "app.restart") == 1

    page.evaluate("window.__nekoFakeShell.pushNotice({ type: 'restartFailed' })")
    page.wait_for_timeout(50)
    assert restart.is_visible() and restart.is_enabled()
    assert group.locator(".nk-setapp__status").last.text_content() == "没能重启，请手动退出程序再打开"
    assert errors == []


@pytest.mark.frontend
def test_the_two_app_sections_have_icons_of_their_own(page: Page) -> None:
    errors = _install(page)
    _open(page, "desktop")
    icons = page.evaluate(
        """() => Object.fromEntries(Array.from(document.querySelectorAll('.nk-set__navbtn')).map((button) => {
            const svg = button.querySelector('svg');
            return [button.getAttribute('data-nk-nav'), [svg.getAttribute('data-nk-icon'), svg.childElementCount > 0]];
        }))"""
    )
    assert icons["hotkeys"] == ["keycap", True]
    assert icons["about"] == ["info", True]
    # Every entry of the navigation has a drawing, and no two share one.
    assert all(drawn for _, drawn in icons.values())
    names = [name for name, _ in icons.values()]
    assert len(set(names)) == len(names)
    assert errors == []
