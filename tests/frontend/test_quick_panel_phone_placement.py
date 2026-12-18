"""Where the quick panel lands on a phone-width window, in a real browser.

The toolbar sits in the top-left corner there (16px in, 48px wide), so a 318px panel fits on
neither side of it below roughly 410px. It used to flip to the left and open past the edge of
the window, where nobody could see it. The panel here is the real popup with the real style
library, opened by the same ``showPopup`` a tap on the star runs.
"""

import json
from pathlib import Path

import pytest
from playwright.sync_api import Page, Route

from tests.static_app_parts import add_migrated_domain_bundle

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://neko.test"  # Only a name: every request is answered by the route below.
STYLES = ["css/neko-ui.css", "css/neko-avatar-menu.css"]
SCRIPTS = [
    "avatar/avatar-ui-icons.js",
    "neko-ui.js",
    "avatar/avatar-popup-common.js",
    "avatar/avatar-ui-popup.js",
    "app/app-settings-store.js",
    "avatar/avatar-ui-menu.js",
]

MOUNT = """([words, left]) => {
    window.isMobileWidth = () => innerWidth <= 768;
    window.t = (key) => {
        const text = key.split('.').reduce((at, part) => (at ? at[part] : undefined), words);
        return typeof text === 'string' ? text : key;
    };
    window.lanlan_config = { lanlan_name: 'Neko' };
    const host = document.createElement('div');
    host.id = 'live2d-floating-buttons';
    host.className = 'nk-orbs-host';
    host.style.cssText = `position: fixed; left: ${left}px; top: 136px; width: 48px;`;
    document.body.appendChild(host);
    const wrap = document.createElement('div');
    wrap.style.cssText = 'position: relative; width: 48px; height: 48px;';
    host.appendChild(wrap);
    const star = document.createElement('button');
    star.id = 'live2d-btn-settings';
    star.style.cssText = 'display: block; width: 48px; height: 48px;';
    wrap.appendChild(star);
    class Manager {}
    AvatarPopupMixin.apply(Manager.prototype, 'live2d', { characterMenuItems: [] });
    const manager = window.__manager = new Manager();
    manager._animationDurationMs = 0;
    wrap.appendChild(manager.createPopup('settings'));
}"""

SNAPSHOT = """() => {
    const box = (node) => {
        const { left, right, top, bottom, width } = node.getBoundingClientRect();
        return { left, right, top, bottom, width };
    };
    const popup = document.getElementById('live2d-popup-settings');
    // The last thing in a row is its switch, or the box that holds the volume slider.
    const words = Array.from(popup.querySelectorAll('.nk-tile > span'));
    const parts = popup.querySelectorAll('.nk-quick__theme, .nk-quick__rows > * > :last-child, .nk-slider, .nk-tile');
    return {
        panel: box(popup),
        star: box(document.getElementById('live2d-btn-settings')),
        content: box(popup.querySelector('.nk-quick')),  // Clips whatever is wider than itself.
        rows: popup.querySelectorAll('.nk-quick__rows > *').length,
        parts: Array.from(parts, box),
        // Lines each one-word tile label takes: two means its last letters were pushed down alone.
        wrapped: words.filter((word) => !/[\\s-]/.test(word.textContent.trim()) && word.getClientRects().length
            && word.getBoundingClientRect().height > parseFloat(getComputedStyle(word).lineHeight) * 1.5).map((word) => word.textContent),
        opensLeft: popup.dataset.opensLeft,
    };
}"""


def _answer(route: Route) -> None:
    path = route.request.url.removeprefix(ORIGIN).split("?")[0]
    file = ROOT / path.lstrip("/")
    if path == "/":
        route.fulfill(content_type="text/html", body="<!doctype html><html><body style='margin:0'></body></html>")
    elif path.startswith("/static/") and file.is_file():
        route.fulfill(path=str(file))
    else:
        route.fulfill(status=404)


def _mount(page: Page, *, width: int, height: int = 844, left: int = 16, language: str = "zh-CN") -> list[str]:
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": width, "height": height})
    page.emulate_media(reduced_motion="reduce")  # Where the panel ends up, not how it gets there.
    page.route("**/*", _answer)
    page.goto(ORIGIN + "/")
    page.evaluate("(lang) => { document.documentElement.lang = lang; }", language)
    for style in STYLES:
        page.add_style_tag(url=f"{ORIGIN}/static/{style}")
    for script in SCRIPTS:
        if script == "app/app-settings-store.js":
            add_migrated_domain_bundle(page, "app-settings-store")
        else:
            page.add_script_tag(url=f"{ORIGIN}/static/{script}")
    words = json.loads((ROOT / f"static/locales/{language}.json").read_text(encoding="utf-8"))
    page.evaluate(MOUNT, [words, left])
    return errors


def _open(page: Page) -> dict:
    page.evaluate("""() => {
        const popup = document.getElementById('live2d-popup-settings');
        popup.style.display = 'none';
        window.__manager.showPopup('settings', popup);
    }""")
    page.wait_for_function("""() => {
        const popup = document.getElementById('live2d-popup-settings');
        return popup.style.transform.startsWith('translateX(0') && popup.style.opacity === '1'
            && !popup.getAnimations().length;
    }""")
    return page.evaluate(SNAPSHOT)


@pytest.mark.frontend
@pytest.mark.parametrize("language", ["zh-CN", "en", "ru"])
@pytest.mark.parametrize("width", [360, 390, 430])
def test_the_panel_stays_in_the_window_and_off_the_star(page: Page, width: int, language: str) -> None:
    errors = _mount(page, width=width, language=language)
    result = _open(page)
    panel, star, content = result["panel"], result["star"], result["content"]

    assert 0 <= panel["left"] and panel["right"] <= width, panel
    assert 0 <= panel["top"] and panel["bottom"] <= 844, panel
    assert panel["left"] >= star["right"], (panel, star)
    # A narrower panel must still hold what is in it: no switch or slider cut off at its edge.
    assert result["rows"] >= 3 and len(result["parts"]) > result["rows"]
    for part in result["parts"]:
        assert part["width"] > 0
        assert content["left"] <= part["left"] and part["right"] <= content["right"], (part, content)
    assert result["wrapped"] == []
    assert errors == []


@pytest.mark.frontend
def test_the_tiles_make_room_wherever_the_panel_was_narrowed(page: Page) -> None:
    """It goes by the panel, not by the window: with the toolbar mid-window, 500px is too narrow as well."""
    _mount(page, width=500, left=160, language="ru")
    result = _open(page)
    assert result["panel"]["width"] < 318
    assert result["wrapped"] == []


@pytest.mark.frontend
def test_the_panel_is_its_full_width_again_once_the_window_has_room(page: Page) -> None:
    _mount(page, width=360)
    assert _open(page)["panel"]["width"] < 318
    page.set_viewport_size({"width": 844, "height": 844})
    result = _open(page)
    assert result["panel"]["width"] == pytest.approx(318)
    assert result["panel"]["left"] == pytest.approx(72)


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("left", "opens_left", "panel_left"),
    [
        (500, "false", 556),  # Room on both sides: to the right, 8px off the star.
        (1200, "true", 874),  # No room on the right: to the left, its right edge 8px off the star.
    ],
)
def test_a_desktop_window_still_opens_to_the_side_it_did(page: Page, left: int, opens_left: str, panel_left: int) -> None:
    _mount(page, width=1280, left=left)
    result = _open(page)
    assert result["opensLeft"] == opens_left
    assert result["panel"]["width"] == pytest.approx(318)
    assert result["panel"]["left"] == pytest.approx(panel_left)


@pytest.mark.frontend
@pytest.mark.parametrize("scale", [0.5, 1, 1.25])
@pytest.mark.parametrize(("left", "opens_left"), [(60, "false"), (300, "true")])
@pytest.mark.parametrize("fixed", [False, True])
def test_the_side_with_more_room_is_used_when_neither_has_enough(
    page: Page, scale: float, left: int, opens_left: str, fixed: bool
) -> None:
    """A popup that can get narrower does; one whose width is fixed slides in from the edge instead."""
    width = 400
    page.set_viewport_size({"width": width, "height": 800})
    page.set_content(f"""
        <body style="margin:0">
        <div id="live2d-floating-buttons" style="position:fixed;left:{left}px;top:100px;transform:scale({scale});transform-origin:0 0">
          <div style="position:relative;width:48px;height:48px">
            <button id="live2d-btn-screen" style="display:block;width:48px;height:48px"></button>
            <div id="live2d-popup-screen" style="position:absolute;box-sizing:content-box;padding:10px;height:100px;
              width:{340 / scale}px;min-width:{340 / scale if fixed else 0}px"></div>
          </div>
        </div>
        </body>
    """)
    page.add_script_tag(path=str(ROOT / "static/avatar/avatar-popup-common.js"))
    result = page.evaluate("""() => {
        const popup = document.getElementById('live2d-popup-screen');
        const place = () => {
            AvatarPopupUI.positionPopup(popup, { buttonId: 'screen' });
            const { left, right } = popup.getBoundingClientRect();
            return { left, right, opensLeft: popup.dataset.opensLeft };
        };
        const star = document.getElementById('live2d-btn-screen').getBoundingClientRect();
        return { first: place(), again: place(), star: { left: star.left, right: star.right } };
    }""")
    panel, star = result["first"], result["star"]
    assert panel["opensLeft"] == opens_left
    assert panel["left"] >= 7.5 and panel["right"] <= width - 7.5, panel
    if not fixed:
        assert panel["left"] >= star["right"] or panel["right"] <= star["left"], (panel, star)
    # Placing it again starts from its own width, so nothing creeps.
    assert result["again"] == panel


@pytest.mark.frontend
@pytest.mark.parametrize("cropped", [False, True])
def test_the_voice_menu_is_slid_in_stays_put_and_is_let_go_again(page: Page, cropped: bool) -> None:
    """The voice menu is placed again on every layout change, keeping its side, and cannot get narrower.

    ``cropped`` is the same with the desktop shell showing only a part of the screen: what the page
    measures is then offset from the screen the menu has to stay on.
    """
    page.set_viewport_size({"width": 400, "height": 800})
    page.set_content("""
        <body style="margin:0">
        <style>#live2d-popup-mic { width: 340px !important; min-width: 340px !important; max-width: 340px !important; }</style>
        <div id="live2d-floating-buttons" style="position:fixed;top:100px">
          <div style="position:relative;width:48px;height:48px">
            <button id="live2d-btn-mic" style="display:block;width:48px;height:48px"></button>
            <div id="live2d-popup-mic" style="position:absolute;height:100px"></div>
          </div>
        </div>
        </body>
    """)
    page.add_script_tag(path=str(ROOT / "static/avatar/avatar-popup-common.js"))
    result = page.evaluate("""(cropped) => {
        const offset = cropped ? 50 : 0;
        const popup = document.getElementById('live2d-popup-mic');
        const toolbar = document.getElementById('live2d-floating-buttons');
        let screen = 400;
        if (cropped) {
            window.__nekoNiriPetPhysicalCrop = {
                isActive: () => true,
                getState: () => ({ source: 'power-save:test', virtualBounds: { width: screen, height: 800 } }),
                toVirtualRect: (rect) => ({ ...rect, x: rect.x + offset }),
            };
        }
        const place = (left) => {
            toolbar.style.left = `${left - offset}px`;
            AvatarPopupUI.positionPopup(popup, { buttonId: 'mic', preserveDirection: true });
            const rect = popup.getBoundingClientRect();
            return { left: rect.left + offset, right: rect.right + offset, opensLeft: popup.dataset.opensLeft };
        };
        const tight = [place(60), place(60), place(60)];
        const other = [place(300), place(300)];
        // The toolbar moves to where there is room: as if the menu had never been squeezed.
        screen = 1000;
        if (!cropped) Object.defineProperty(window, 'visualViewport', { value: { offsetLeft: 0, offsetTop: 0, width: 1000, height: 800 } });
        return { tight, other, roomy: place(300), maxWidth: popup.style.maxWidth };
    }""", cropped)
    for place in result["tight"]:
        assert place == {"left": 52, "right": 392, "opensLeft": "false"}
    for place in result["other"]:
        assert place == {"left": 8, "right": 348, "opensLeft": "true"}
    assert result["roomy"] == {"left": 356, "right": 696, "opensLeft": "false"}
    assert result["maxWidth"] == ""
