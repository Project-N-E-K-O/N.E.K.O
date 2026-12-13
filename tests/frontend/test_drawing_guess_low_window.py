"""Drawing game in a small window: the round can be started and the chat row stays in the window.

The page is rendered from the repository's template and its files are served through Playwright's
routing; there is no backend, so the game itself never starts. What is checked is the layout:

- the rules shown before a round keep their start button in sight, whatever the language;
- the chat row (microphone, text box, send) is never pushed out below or past the right edge;
- dragging the divider in a low window cannot push it out either.
"""

import json
import mimetypes
from pathlib import Path
from urllib.parse import urlparse

import jinja2
import pytest
from playwright.sync_api import Page

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://drawing.test"

IN_REACH = """(selectors) => selectors.filter((selector) => {
    const node = document.querySelector(selector), r = node.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return !(hit && (hit === node || node.contains(hit)) && r.bottom <= innerHeight && r.right <= innerWidth);
})"""
CHAT_ROW = ["#voice-route-button", "#chat-input", "#chat-form button[type=submit]"]


def _open(page: Page, size, locale="zh-CN"):
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.add_init_script(f"localStorage.setItem('i18nextLng', {json.dumps(locale)});")
    env = jinja2.Environment(loader=jinja2.FileSystemLoader([str(ROOT / "templates"), str(ROOT)]), autoescape=True)
    html = env.get_template("drawing_guess.html").render(static_asset_version="test", lanlan_name="小满", vrm_defaults={})

    def route(request_route):
        path = urlparse(request_route.request.url).path
        asset = ROOT / path.lstrip("/")
        if path == "/drawing_guess_demo":
            request_route.fulfill(content_type="text/html; charset=utf-8", body=html)
        elif path.startswith("/api/"):
            request_route.fulfill(content_type="application/json", body=json.dumps({"success": True}))
        elif path.startswith("/static/") and asset.is_file():
            mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
            if asset.suffix == ".js":
                mime = "application/javascript"
            request_route.fulfill(body=asset.read_bytes(), content_type=mime)
        else:
            request_route.fulfill(status=404, body="")

    page.route("**/*", route)
    page.goto(f"{ORIGIN}/drawing_guess_demo", wait_until="load")
    page.wait_for_function("() => document.getElementById('side-pane').style.gridTemplateRows !== ''")


@pytest.mark.frontend
@pytest.mark.parametrize("locale", ["zh-CN", "es", "ru"])
@pytest.mark.parametrize("size", [(1093, 574), (911, 470), (911, 360)])
def test_the_round_can_be_started_in_a_low_window(page: Page, size, locale):
    _open(page, size, locale)
    page.evaluate("() => { document.getElementById('tutorial-overlay').hidden = false; }")
    page.wait_for_timeout(400)
    assert page.evaluate(IN_REACH, ["#tutorial-start-button"]) == []


@pytest.mark.frontend
@pytest.mark.parametrize("size", [(1280, 680), (1033, 600), (911, 470), (911, 360)])
def test_the_chat_row_stays_in_the_window_wherever_the_divider_is(page: Page, size):
    _open(page, size)
    page.evaluate("() => { document.getElementById('tutorial-overlay').hidden = true; }")
    assert page.evaluate(IN_REACH, CHAT_ROW) == []
    for key in ("ArrowDown", "ArrowUp"):
        page.focus("#side-resizer")
        for _ in range(20):
            page.keyboard.press(key)
        assert page.evaluate(IN_REACH, CHAT_ROW) == [], key


@pytest.mark.frontend
def test_the_divider_goes_back_where_it_was_once_the_window_is_tall_again(page: Page):
    _open(page, (1280, 900))
    page.evaluate("() => { document.getElementById('tutorial-overlay').hidden = true; }")
    page.focus("#side-resizer")
    for _ in range(3):
        page.keyboard.press("ArrowUp")
    where = "() => Number(document.getElementById('side-resizer').getAttribute('aria-valuenow'))"
    chosen = page.evaluate(where)
    page.set_viewport_size({"width": 1280, "height": 400})
    page.wait_for_timeout(150)
    assert page.evaluate(where) != chosen
    page.set_viewport_size({"width": 1280, "height": 900})
    page.wait_for_timeout(150)
    assert page.evaluate(where) == chosen
