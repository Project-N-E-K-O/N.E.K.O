"""The quick panel beside her, with NekoPower as its first row: how it is laid out, in a real browser.

What the row says and what a press does is in ``tests/unit/quick_panel_power.test.js``;
here it is the real popup, built by the avatar's popup code, with the real style
library: the four rows and three tiles, the star in line with the switches under
it, every language's words fitting, the card staying within the panel, and the
setting that takes the row away. The agent service is an answer made up by the test.
"""

import json
from pathlib import Path

import pytest
from playwright.sync_api import Page, Route

from tests.static_app_parts import add_migrated_domain_bundle

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://127.0.0.1:48911"  # Only a name: every request is answered by the route below.
LANGUAGES = ["zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"]
PREFIXES = ["live2d", "vrm", "mmd", "pngtuber"]
STYLES = ["css/neko-ui.css", "css/neko-avatar-menu.css"]
SCRIPTS = [
    "avatar/avatar-ui-icons.js",
    "neko-ui.js",
    "avatar/avatar-popup-common.js",
    "avatar/avatar-ui-popup.js",
    "app/app-settings-store.js",
    "avatar/avatar-ui-menu.js",
    "avatar/avatar-ui-menu-app.js",
    "avatar/avatar-ui-menu-power.js",
    "js/agent_ui_v2.js",
]

MOUNT = """([words, prefix, tutorial, top, left]) => {
    window.isMobileWidth = () => innerWidth < 768;
    window.isInTutorial = tutorial;
    window.t = (key, params) => {
        const text = key.split('.').reduce((at, part) => (at ? at[part] : undefined), words);
        return typeof text === 'string' ? text.replace(/\\{\\{(\\w+)\\}\\}/g, (_, name) => String((params || {})[name])) : key;
    };
    window.lanlan_config = { lanlan_name: 'Neko' };
    window.nekoLocalMutationSecurity = { getMutationHeaders: async () => ({}) };
    const host = document.createElement('div');
    host.className = 'nk-orbs-host';
    host.style.cssText = `position: absolute; left: ${left}px; top: ${top}px; width: 48px;`;
    document.body.appendChild(host);
    const wrap = document.createElement('div');
    wrap.style.cssText = 'position: relative; width: 48px; height: 48px;';
    host.appendChild(wrap);
    const button = document.createElement('button');
    button.id = `${prefix}-btn-settings`;
    button.style.cssText = 'width: 48px; height: 48px;';
    wrap.appendChild(button);
    class Manager {}
    AvatarPopupMixin.apply(Manager.prototype, prefix, {
        characterMenuItems: [{ id: 'general', label: 'General', labelKey: 'settings.menu.general', action: 'navigate', url: '/character_card_manager' }],
    });
    const manager = new Manager();
    manager._animationDurationMs = 0;
    window.__opened = [];
    window.nekoAgentButton = { handleClick: () => { window.__opened.push('console'); return true; } };
    window.__manager = manager;
    const popup = manager.createPopup('settings');
    wrap.appendChild(popup);
    window.initAgentUiV2();
}"""


class Agent:
    """The agent service as far as this page sees it."""

    def __init__(self, **state) -> None:
        self.enabled, self.ready, self.busy, self.waiting, self.first = True, True, 0, 0, None
        self.commands: list[dict] = []
        self.revision = 1
        self.set(**state)

    def set(self, **state) -> None:
        for name, value in {"enabled": True, "ready": True, "busy": 0, "waiting": 0, "first": None, **state}.items():
            setattr(self, name, value)
        self.revision += 1

    def answer(self, route: Route) -> None:
        path = route.request.url.removeprefix(ORIGIN)
        if path == "/":
            route.fulfill(content_type="text/html", body="<!doctype html><html><body style='margin:0'></body></html>")
        elif path.startswith("/static/"):
            file = ROOT / path.split("?")[0].lstrip("/")
            route.fulfill(path=str(file)) if file.is_file() else route.fulfill(status=404)
        elif path == "/api/agent/state":
            route.fulfill(json={"success": True, "snapshot": {
                "revision": self.revision, "server_online": True, "analyzer_enabled": self.enabled,
                "flags": {"agent_enabled": self.enabled}, "capabilities": {}, "gate": {"ready": self.ready, "reasons": []},
            }})
        elif path == "/api/agent/familiars/counts":
            route.fulfill(json={"success": True, "busy": self.busy, "waiting": self.waiting, "first_waiting": self.first})
        elif path == "/api/agent/command":
            command = json.loads(route.request.post_data)
            self.commands.append({key: command[key] for key in ("command", "enabled")})
            self.set(enabled=command["enabled"])
            route.fulfill(json={"success": True})
        else:
            route.fulfill(json={"success": True})


def _mount(
    page: Page, agent: Agent, *, language: str = "zh-CN", prefix: str = "live2d", tutorial: bool = False,
    size: tuple[int, int] = (1280, 900), top: int = 120, left: int = 700, theme: str = "light",
) -> list[str]:
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.emulate_media(reduced_motion="reduce")  # Where things end up, not how they get there.
    page.route("**/*", agent.answer)
    page.goto(ORIGIN + "/")
    page.evaluate(
        "([lang, theme]) => { document.documentElement.lang = lang; if (theme === 'dark') document.documentElement.dataset.theme = 'dark'; }",
        [language, theme],
    )
    for style in STYLES:
        page.add_style_tag(url=f"{ORIGIN}/static/{style}")
    for script in SCRIPTS:
        if script == "app/app-settings-store.js":
            add_migrated_domain_bundle(page, "app-settings-store")
        else:
            page.add_script_tag(url=f"{ORIGIN}/static/{script}")
    words = json.loads((ROOT / "static" / "locales" / f"{language}.json").read_text(encoding="utf-8"))
    page.evaluate(MOUNT, [words, prefix, tutorial, top, left])
    return errors


def _open(page: Page, prefix: str = "live2d") -> None:
    page.evaluate("(prefix) => window.__manager.showPopup('settings', document.getElementById(`${prefix}-popup-settings`))", prefix)
    page.wait_for_timeout(400)


def _ask_again(page: Page) -> None:
    """What the panel does every few seconds, now."""
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_timeout(250)


ROW = """() => {
    const box = (selector) => {
        const node = document.querySelector(selector);
        const rect = node && node.getBoundingClientRect();
        return rect ? { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom, width: rect.width, height: rect.height } : null;
    };
    const status = document.querySelector('.nk-quick__power-status');
    return {
        text: status.textContent, title: status.title, row: box('.nk-quick__power'),
        words: box('.nk-quick__power-status'), head: box('.nk-quick__power-head'), arrow: box('.nk-quick__power-chev'), rail: box('.nk-starswitch__rail'),
        star: box('.nk-starswitch__star'), paw: box('.nk-quick__rows input.nk-switch, .nk-switch-shim'), name: document.querySelector('.nk-quick__power-go').getAttribute('aria-label') || '',
    };
}"""


@pytest.mark.frontend
@pytest.mark.parametrize("prefix", PREFIXES)
def test_four_rows_of_one_height_and_three_tiles(page: Page, prefix: str) -> None:
    errors = _mount(page, Agent(busy=3), prefix=prefix)
    _open(page, prefix)
    panel = page.evaluate(
        """(prefix) => {
            const popup = document.getElementById(`${prefix}-popup-settings`);
            return {
                rows: Array.from(popup.querySelector('.nk-quick__rows').children).map((row) => [
                    (row.querySelector('[id]') && !row.id ? row.querySelector('[id]').id : row.id) || row.className, row.getBoundingClientRect().height]),
                tiles: Array.from(popup.querySelectorAll('.nk-tile')).map((tile) => tile.id),
            };
        }""",
        prefix,
    )
    assert [name for name, _ in panel["rows"]] == [
        f"{prefix}-menu-power", f"{prefix}-toggle-proactive-chat", f"{prefix}-toggle-proactive-vision", "nk-pillrow",
    ]
    assert [height for _, height in panel["rows"]] == [50, 50, 50, 50]
    # The tutorial and the desktop shell look these up.
    assert panel["tiles"] == [f"{prefix}-menu-memory", f"{prefix}-menu-api-keys", f"{prefix}-menu-all-settings"]
    assert errors == []


@pytest.mark.frontend
def test_the_tutorial_keeps_its_own_menu_with_the_character_entry_it_points_at(page: Page) -> None:
    errors = _mount(page, Agent(), tutorial=True)
    _open(page)
    assert page.locator("#live2d-menu-character").count() == 1
    assert page.locator(".nk-quick__power").count() == 0
    assert errors == []


@pytest.mark.frontend
@pytest.mark.parametrize("enabled", [True, False])
def test_the_star_is_in_line_with_the_switches_under_it(page: Page, enabled: bool) -> None:
    _mount(page, Agent(enabled=enabled))
    _open(page)
    row = page.evaluate(ROW)
    assert row["rail"]["width"] == row["paw"]["width"] == 56
    assert abs(row["rail"]["left"] - row["paw"]["left"]) < 0.1 and abs(row["rail"]["right"] - row["paw"]["right"]) < 0.1
    assert (row["rail"]["height"], row["star"]["height"]) == (20, 26)
    # Clear of the lines above and under the row.
    assert row["star"]["top"] - row["row"]["top"] >= 6 and row["row"]["bottom"] - row["star"]["bottom"] >= 6
    assert (row["text"] == "") is (not enabled)


@pytest.mark.frontend
@pytest.mark.parametrize("theme, animation", [("light", "nk-twinkle"), ("dark", "nk-starburst")])
def test_power_on_lights_only_the_star(page: Page, theme: str, animation: str) -> None:
    _mount(page, Agent(enabled=False), theme=theme)
    _open(page)
    page.emulate_media(reduced_motion="no-preference")
    # Read the first frame before the temporary flash class is removed.
    effect = page.locator(".nk-starswitch").evaluate(
        """button => {
            button.click();
            const style = getComputedStyle(button.querySelector('.nk-starswitch__star'));
            return [style.animationName, style.backgroundImage, style.boxShadow];
        }"""
    )
    assert effect == [animation, "none", "none"]


@pytest.mark.frontend
@pytest.mark.parametrize("language", LANGUAGES)
def test_every_word_fits_its_row(page: Page, language: str) -> None:
    agent = Agent()
    _mount(page, agent, language=language)
    _open(page)
    waits = []
    for state in ({}, {"busy": 3}, {"busy": 12}, {"waiting": 1}, {"waiting": 12}, {"ready": False}):
        agent.set(**state)
        _ask_again(page)
        row = page.evaluate(ROW)
        where = f"{language} {state} {row['text']!r}"
        # Nothing is left out, what is not ready least of all.
        assert row["text"], where
        assert row["words"]["left"] - row["arrow"]["right"] >= 8, where
        assert row["rail"]["left"] - row["words"]["right"] >= 8, where
        assert row["row"]["height"] == 50, where
        if state.get("waiting"):
            waits.append(row)
    for row, count in zip(waits, ("1", "12")):
        assert count in row["text"]
        if row["text"] == count:
            # Only the number beside the dot: the whole of it on hover, and read out.
            assert count in row["title"] and len(row["title"]) > len(count)
            assert row["title"] in row["name"]


@pytest.mark.frontend
def test_a_word_cut_short_is_whole_again_once_there_is_room(page: Page) -> None:
    agent = Agent(busy=3)
    _mount(page, agent)
    _open(page)
    row = "document.querySelector('.nk-quick__power')"
    # A font that came in late: it is measured anew, with letters of another width.
    page.evaluate(f"{row}.style.width = '222px'; document.fonts.dispatchEvent(new Event('loadingdone'))")
    assert page.evaluate(ROW)["text"] == "在忙"
    # No room for the short one either: nothing is written, and the whole of it is still there to be read out.
    page.evaluate(f"{row}.style.width = '185px'; document.fonts.dispatchEvent(new Event('loadingdone'))")
    cut = page.evaluate(ROW)
    assert cut["text"] == "" and cut["title"] == "3 只在忙" and "3 只在忙" in cut["name"]
    # What waits for an answer is never left out.
    agent.set(waiting=2)
    _ask_again(page)
    assert page.evaluate(ROW)["text"] == "2"
    agent.set(busy=3)
    _ask_again(page)
    assert page.evaluate(ROW)["text"] == ""
    page.evaluate(f"{row}.style.width = ''; document.fonts.dispatchEvent(new Event('loadingdone'))")
    assert page.evaluate(ROW)["text"] == "3 只在忙"
    assert page.evaluate(ROW)["title"] == ""


@pytest.mark.frontend
@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("width", [360, 390])
def test_on_a_phone_the_words_keep_clear_of_the_name_and_the_switch(page: Page, width: int, language: str) -> None:
    agent = Agent()
    _mount(page, agent, language=language, size=(width, 844), left=16)
    _open(page)
    inspector = {"name": "", "preset": "inspector"}
    for state in ({}, {"busy": 3}, {"busy": 12}, {"waiting": 1}, {"waiting": 12, "first": inspector}, {"ready": False}):
        agent.set(**state)
        _ask_again(page)
        row = page.evaluate(ROW)
        where = f"{width} {language} {state} {row['text']!r}"
        assert row["row"]["height"] == 50, where
        assert abs(row["rail"]["left"] - row["paw"]["left"]) < 0.1, where
        if state.get("waiting"):
            assert str(state["waiting"]) in row["text"], where  # Whatever the width.
        if row["text"]:
            assert row["words"]["left"] - row["head"]["right"] >= 8, where
            assert row["rail"]["left"] - row["words"]["right"] >= 8, where
        else:
            assert row["title"] and row["title"] in row["name"], where
    # The card is narrower too, and still ends above the icons of the tiles.
    for state in ({"busy": 3}, {"waiting": 12, "first": inspector}):
        agent.set(**state)
        _ask_again(page)
        page.locator(".nk-starswitch").click()
        page.wait_for_selector(".nk-powerask")
        page.wait_for_timeout(100)
        assert page.evaluate(ICONS)["gap"] >= 6, f"{width} {language} {state}"
        page.keyboard.press("Escape")
        page.wait_for_timeout(100)


CARD = """() => {
    const box = (node) => { const r = node.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width }; };
    const card = document.querySelector('.nk-powerask');
    return { card: box(card), panel: box(card.parentElement), star: box(document.querySelector('.nk-starswitch')),
        up: card.classList.contains('nk-powerask--up'), tip: card.getBoundingClientRect().left + parseFloat(getComputedStyle(card).getPropertyValue('--tip')) + 6,
        action: card.getAttribute('data-neko-avatar-popup-action'), overflow: card.scrollWidth - card.clientWidth };
}"""


@pytest.mark.frontend
@pytest.mark.parametrize(
    "size, lowered, up",
    [((1280, 900), 0, False), ((1280, 900), 560, True), ((375, 812), 0, False)],
    ids=["below", "above where there is no room below", "phone"],
)
def test_the_card_stands_within_the_panel_and_points_at_the_star(page: Page, size, lowered: int, up: bool) -> None:
    agent = Agent(busy=3)
    _mount(page, agent, size=size, left=size[0] - 80)
    _open(page)
    # The popup code keeps the whole panel inside the window, which leaves room under its first row: to have none,
    # the panel is pushed down after it was placed (as she is when she is dragged with the panel open).
    page.evaluate("(by) => { document.querySelector('.nk-orbs-host').style.top = `${120 + by}px`; }", lowered)
    page.locator(".nk-starswitch").click()
    page.wait_for_selector(".nk-powerask")
    page.wait_for_timeout(100)  # It rises into its place.
    at = page.evaluate(CARD)
    # A phone has no room for the whole panel, and the card is kept within it.
    assert at["card"]["width"] == pytest.approx(min(294, at["panel"]["width"] - 18), abs=0.5)
    assert at["panel"]["left"] <= at["card"]["left"] and at["card"]["right"] <= at["panel"]["right"]
    assert 8 <= at["card"]["top"] and at["card"]["bottom"] <= size[1] - 7
    assert at["up"] is up
    assert at["card"]["bottom"] <= at["star"]["top"] if up else at["card"]["top"] >= at["star"]["bottom"]
    assert abs(at["tip"] - (at["star"]["left"] + at["star"]["right"]) / 2) < 2
    assert at["overflow"] <= 0
    # The desktop shell lets clicks through everywhere but where it finds this attribute.
    assert at["action"] == "power-ask"
    assert agent.commands == []

    page.locator(".nk-powerask__go").click()
    page.wait_for_function("document.querySelector('.nk-starswitch').getAttribute('aria-checked') === 'false'")
    assert agent.commands == [{"command": "set_agent_enabled", "enabled": False}]
    assert page.locator(".nk-powerask").count() == 0


ICONS = """() => {
    // Entry icons carry two drawings (lines and paper cut) and one shows per theme; the mask is a stencil, not ink.
    const shown = (part) => !part.closest('mask') && Array.from(icon_layers(part)).every((layer) => getComputedStyle(layer).opacity !== '0');
    const icon_layers = (part) => [part.closest('.nk-i-line'), part.closest('.nk-i-cut')].filter(Boolean);
    const drawn = (icon) => Math.min(...Array.from(icon.querySelectorAll('path, circle, rect, line, polyline')).filter(shown).map((part) =>
        part.getBoundingClientRect().top - parseFloat(getComputedStyle(part).strokeWidth) / 2));
    const icons = Array.from(document.querySelectorAll('.nk-quick__tiles .nk-tile .nk-icon'));
    const card = document.querySelector('.nk-powerask');
    return { tops: icons.map((icon) => icon.getBoundingClientRect().top), gap: card && Math.min(...icons.map(drawn)) - card.getBoundingClientRect().bottom };
}"""


@pytest.mark.frontend
@pytest.mark.parametrize("language", LANGUAGES)
def test_the_card_ends_above_the_icons_of_the_tiles(page: Page, language: str) -> None:
    agent = Agent()
    _mount(page, agent, language=language)
    _open(page)
    inspector = {"name": "", "preset": "inspector"}  # The longest name of a kind in most languages.
    for state in (
        {"busy": 3},
        {"waiting": 1, "first": inspector},
        {"waiting": 12, "first": inspector},
        {"waiting": 2, "first": {"name": "a name the user gave it that goes on and on and on and on and on", "preset": "scout"}},
    ):
        agent.set(**state)
        _ask_again(page)
        page.locator(".nk-starswitch").click()
        page.wait_for_selector(".nk-powerask")
        page.wait_for_timeout(100)
        assert page.evaluate(ICONS)["gap"] >= 6, f"{language} {state}"
        # What was cut short is told in full on hover.
        said = page.locator(".nk-powerask__now")
        assert said.get_attribute("title") == said.text_content()
        page.keyboard.press("Escape")
        page.wait_for_timeout(100)


@pytest.mark.frontend
@pytest.mark.parametrize("language", LANGUAGES)
def test_the_icons_of_the_tiles_stand_on_one_line(page: Page, language: str) -> None:
    _mount(page, Agent(), language=language)
    _open(page)
    assert len(set(page.evaluate(ICONS)["tops"])) == 1
    # Also where one of the words takes a second line.
    page.evaluate("document.querySelector('#live2d-menu-api-keys > span').textContent = 'uma palavra bem mais comprida'")
    assert page.locator("#live2d-menu-api-keys > span").bounding_box()["height"] > page.locator("#live2d-menu-memory > span").bounding_box()["height"]
    assert len(set(page.evaluate(ICONS)["tops"])) == 1


@pytest.mark.frontend
def test_the_setting_takes_the_row_away_and_leaves_the_switch(page: Page) -> None:
    agent = Agent(busy=3)
    errors = _mount(page, agent)
    _open(page)
    tall = page.locator("#live2d-popup-settings").bounding_box()["height"]
    page.evaluate("window.NekoAvatarMenu.openSettings(window.__manager, 'live2d', 'advanced')")
    cell = page.locator(".nk-set__section:not([hidden]) .nk-check", has_text="隐藏喵能力入口")
    cell.scroll_into_view_if_needed()
    cell.click()
    assert page.evaluate("window.NekoSettingsStore.get('powerEntryHidden')") is True
    page.evaluate("window.NekoAvatarMenu.closeSettings()")
    page.wait_for_timeout(100)
    _open(page)
    if page.evaluate("document.getElementById('live2d-popup-settings').style.display") != "flex":
        _open(page)
    assert page.locator(".nk-quick__power").is_visible() is False
    assert page.locator("#live2d-popup-settings").bounding_box()["height"] == tall - 50
    assert agent.enabled is True and agent.commands == []

    # As another window does it (the settings window of the desktop app goes through the same store).
    page.evaluate("window.NekoSettingsStore.set('powerEntryHidden', false)")
    page.wait_for_timeout(300)
    assert page.locator(".nk-quick__power").is_visible() is True
    assert page.evaluate(ROW)["text"] == "3 只在忙"
    assert errors == []
