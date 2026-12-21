"""The theme row of the settings window lists palettes from a registry.

Day / night says which base the page is built on; a palette says which set of colours is
used on that base. The row in "appearance" is generated from the registry in
static/theme-manager.js (window.nekoTheme.palettes), so releasing a palette later adds a
setting without touching the row: up to three settings it is a track, beyond that a dropdown.
These cases run the real theme manager and the real read/write layer on a blank page.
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
SCRIPTS_BEFORE_SHELL = [
    ROOT / "static" / "theme-manager.js",
    ROOT / "static" / "avatar" / "avatar-ui-icons.js",
    ROOT / "static" / "neko-ui.js",
]
FAKE_SHELL = ROOT / "tests" / "frontend" / "settings_fake_shell.js"
SCRIPTS_AFTER_SHELL = [
    ROOT / "static" / "avatar" / "avatar-ui-menu.js",
    ROOT / "static" / "avatar" / "avatar-ui-menu-app.js",
    ROOT / "static" / "avatar" / "avatar-ui-menu-hotkeys.js",
]


def _install(page: Page, shell: bool = False) -> list[str]:
    """A blank page with the theme manager, the read/write layer and the settings window; optionally the stand-in shell."""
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
    for script in SCRIPTS_AFTER_SHELL:
        page.add_script_tag(path=str(script))
    return errors


def _open(page: Page) -> Locator:
    page.evaluate("() => { window.NekoAvatarMenu.openSettings(null, 'live2d', 'appearance'); }")
    page.wait_for_selector(".nk-set__section[data-nk-section='appearance']:not([hidden])")
    page.evaluate(
        "() => Promise.all(Array.from(document.querySelectorAll('.nk-set-scrim, .nk-set-scrim *'))"
        ".flatMap((node) => node.getAnimations()).filter((animation) => {"
        " const timing = animation.effect && animation.effect.getComputedTiming();"
        " return timing && Number.isFinite(timing.endTime); })"
        ".map((animation) => animation.finished.catch(() => {})))"
    )
    page.wait_for_timeout(120)
    return _theme_row(page)


def _theme_row(page: Page) -> Locator:
    return page.locator(".nk-set__section:not([hidden]) [data-nk-row='theme']")


def _labels(row: Locator) -> list[str]:
    return [text.strip() for text in row.locator(".nk-track button").all_inner_texts()]


def _picked(row: Locator) -> str:
    return row.locator(".nk-track button[aria-checked='true']").inner_text().strip()


def _pick(page: Page, row: Locator, label: str) -> None:
    row.locator(".nk-track button", has_text=re.compile(f"^{re.escape(label)}$")).click()
    page.wait_for_timeout(120)


def _look(page: Page) -> list:
    """What is on <html>: [data-theme, data-nk-palette]."""
    return page.evaluate(
        "() => [document.documentElement.getAttribute('data-theme'), document.documentElement.getAttribute('data-nk-palette')]"
    )


def _register(page: Page, palette_id: str, base: str, label: str, released: bool = True) -> None:
    page.evaluate(
        "(definition) => { window.nekoTheme.palettes.register(definition); }",
        {"id": palette_id, "base": base, "label": label, "released": released},
    )
    page.wait_for_timeout(120)


@pytest.mark.frontend
def test_the_theme_row_lists_the_two_released_palettes_by_name(page: Page) -> None:
    errors = _install(page)
    assert _look(page) == [None, "qingchuang"]
    row = _open(page)
    assert row.locator(".nk-setrow__title").inner_text().strip() == "主题"
    # The palette that is built but not released (black gold) is not offered.
    assert _labels(row) == ["晴窗", "星辉"]
    assert _picked(row) == "晴窗"
    # What the two names mean is in the tooltip, not in a line under the name (no row of this card has one).
    assert row.get_attribute("title") == "晴窗是日间的样子，星辉是夜间的样子"
    assert row.locator(".nk-setrow__hint").count() == 0

    _pick(page, row, "星辉")
    assert _look(page) == ["dark", "xinghui"]
    assert _picked(row) == "星辉"
    assert page.evaluate("window.nekoTheme.isDark()") is True

    _pick(page, row, "晴窗")
    assert _look(page) == [None, "qingchuang"]
    assert _picked(row) == "晴窗"
    assert errors == []


@pytest.mark.frontend
def test_the_row_follows_the_day_night_switch_made_elsewhere(page: Page) -> None:
    errors = _install(page)
    row = _open(page)
    # The round button on the quick panel calls this; so does the desktop shell when it follows the system.
    page.evaluate("() => { window.nekoTheme.toggle(); }")
    page.wait_for_timeout(120)
    assert _look(page) == ["dark", "xinghui"]
    assert _picked(row) == "星辉"
    page.evaluate("() => { window.nekoTheme.toggle(); }")
    page.wait_for_timeout(120)
    assert _picked(row) == "晴窗"
    assert errors == []


@pytest.mark.frontend
def test_releasing_a_palette_adds_a_setting_and_a_fourth_turns_the_track_into_a_dropdown(page: Page) -> None:
    errors = _install(page)
    row = _open(page)

    # Registered but not released: nothing changes in the settings.
    _register(page, "rosegold", "light", "玫瑰金", released=False)
    assert _labels(_theme_row(page)) == ["晴窗", "星辉"]

    # Released: the row gains a third setting, still a track.
    _register(page, "rosegold", "light", "玫瑰金")
    row = _theme_row(page)
    assert _labels(row) == ["晴窗", "星辉", "玫瑰金"]
    _pick(page, row, "玫瑰金")
    assert _look(page) == [None, "rosegold"]
    assert _picked(row) == "玫瑰金"

    # A fourth one no longer fits on a track: the row becomes a dropdown with the same four names.
    _register(page, "blackgold", "dark", "黑金")
    row = _theme_row(page)
    assert row.locator(".nk-track").count() == 0
    value = row.locator(".nk-select__value")
    assert value.inner_text().strip() == "玫瑰金"
    row.locator(".nk-select").click()
    page.wait_for_selector(".nk-select__menu")
    options = [text.strip() for text in page.locator(".nk-select__menu [role='option']").all_inner_texts()]
    assert options == ["晴窗", "星辉", "黑金", "玫瑰金"]
    page.locator(".nk-select__menu [role='option']", has_text=re.compile("^黑金$")).click()
    page.wait_for_timeout(150)
    assert _look(page) == ["dark", "blackgold"]
    assert _theme_row(page).locator(".nk-select__value").inner_text().strip() == "黑金"

    # Each base remembers its own: back to day lands on rose gold, back to night on black gold.
    page.evaluate("() => { window.nekoTheme.toggle(); }")
    page.wait_for_timeout(120)
    assert _look(page) == [None, "rosegold"]
    page.evaluate("() => { window.nekoTheme.toggle(); }")
    page.wait_for_timeout(120)
    assert _look(page) == ["dark", "blackgold"]
    assert errors == []


@pytest.mark.frontend
def test_with_the_shell_the_row_keeps_follow_the_system_and_tells_the_shell_day_or_night(page: Page) -> None:
    errors = _install(page, shell=True)
    row = _open(page)
    assert _labels(row) == ["晴窗", "星辉", "跟随系统"]
    assert _picked(row) == "晴窗"

    page.evaluate("() => { window.__nekoFakeShell.calls.length = 0; }")
    _pick(page, row, "星辉")
    page.wait_for_timeout(200)
    patches = page.evaluate(
        "window.__nekoFakeShell.calls.filter((call) => call.type === 'applyPatch').map((call) => [call.key, call.value])"
    )
    # The shell stores day / night only; the palette is told to it as the base it is built on.
    assert patches == [["appearanceMode", "dark"]]
    assert _picked(_theme_row(page)) == "星辉"

    _pick(page, _theme_row(page), "跟随系统")
    page.wait_for_timeout(200)
    assert page.evaluate("window.__nekoFakeShell.state.appearanceMode") == "system"
    assert _picked(_theme_row(page)) == "跟随系统"
    assert errors == []


@pytest.mark.frontend
def test_a_page_that_never_wrote_the_palette_attribute_shows_the_default_of_its_base(page: Page) -> None:
    """The stand-alone settings window sets data-theme itself and knows nothing of palettes."""
    page.set_content("<body><div class='nk nk-glass--sky' id='probe'>x</div></body>")
    page.add_style_tag(path=str(STYLES[0]))
    read = "() => getComputedStyle(document.documentElement).getPropertyValue('--nk-lit-a').trim()"
    day = page.evaluate(read)
    page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
    night = page.evaluate(read)
    assert day and night and day != night
    # An id nobody knows, or one that belongs to the other base, changes nothing.
    page.evaluate("() => document.documentElement.setAttribute('data-nk-palette', 'nope')")
    assert page.evaluate(read) == night
    page.evaluate("() => document.documentElement.setAttribute('data-nk-palette', 'qingchuang')")
    assert page.evaluate(read) == night
    # Black gold is a night palette: it only applies on the night base.
    page.evaluate("() => document.documentElement.setAttribute('data-nk-palette', 'blackgold')")
    black_gold = page.evaluate(read)
    assert black_gold and black_gold != night
    page.evaluate("() => document.documentElement.removeAttribute('data-theme')")
    assert page.evaluate(read) == day
