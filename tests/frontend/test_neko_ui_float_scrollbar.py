"""Floating scrollbars (static/neko-ui.js + static/css/neko-ui.css, data-nk-scrollbar="float").

A native scrollbar takes up layout width, so switching between content that overflows and
content that fits moved everything that was centred or right-aligned sideways. Inside a
data-nk-scrollbar="float" scope the native scrollbars are hidden and the library draws one
thin thumb over the edge of whichever scroller the pointer is in, is scrolling or is being
dragged. These tests check that the layout no longer moves, that the thumb tells the truth
about the content (length, position), that it can be dragged, that nested scrollers keep
their own edges, and that the colours come from the theme variables.

Headless Chromium is launched with --hide-scrollbars, which hides native scrollbars and
takes away their width: nothing in this file could fail there. Every test here runs in a
browser of its own launched without that switch, like the pixel test in
test_neko_ui_components.py.
"""

from pathlib import Path

import pytest
from playwright.sync_api import Page

from .test_settings_desktop_window import _install as install_settings_window
from .test_settings_desktop_window import _open as open_settings_window

ROOT = Path(__file__).resolve().parents[2]
NEKO_UI = ROOT / "static" / "neko-ui.js"
NEKO_UI_CSS = ROOT / "static" / "css" / "neko-ui.css"
DARK_MODE_CSS = ROOT / "static" / "css" / "dark-mode.css"

# Waits long enough for the thumb's fade (the longest --nk-t-base is 360ms by day).
FADE_MS = 500


@pytest.fixture(scope="module")
def visible_scrollbars(browser_type, browser_type_launch_args):
    browser = browser_type.launch(**{**browser_type_launch_args, "ignore_default_args": ["--hide-scrollbars"]})
    yield browser
    browser.close()


@pytest.fixture
def spage(visible_scrollbars):
    context = visible_scrollbars.new_context(viewport={"width": 900, "height": 600}, locale="zh-CN")
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    yield page
    context.close()
    assert errors == []


def _install(page: Page, body: str, *, theme: str = "light", palette: str | None = None) -> None:
    page.set_content(f"<!doctype html><html><body style='margin:0'>{body}</body></html>")
    page.evaluate(
        "([theme, palette]) => { document.documentElement.setAttribute('data-theme', theme);"
        " if (palette) document.documentElement.setAttribute('data-nk-palette', palette); }",
        [theme, palette],
    )
    # Same order as the templates: the night stylesheet's global !important scrollbar rules first.
    page.add_style_tag(path=str(DARK_MODE_CSS))
    page.add_style_tag(path=str(NEKO_UI_CSS))
    page.add_script_tag(path=str(NEKO_UI))


# A window-like shell: a header with three landmarks (left, centre, right) and a scrolling pane
# whose content column is centred and has a right-aligned landmark of its own.
SHELL = """
<div id="shell" %s style="position:fixed;inset:0;display:grid;grid-template-rows:56px minmax(0,1fr)">
  <header style="display:flex;justify-content:space-between;align-items:center;padding:0 20px">
    <b id="left">L</b><b id="centre">C</b><b id="right">R</b>
  </header>
  <main id="pane" style="overflow:hidden auto;padding:16px 24px">
    <div id="column" style="max-width:520px;margin:0 auto">
      <div style="display:flex;justify-content:flex-end"><i id="pin">pin</i></div>
      <div id="rows"></div>
    </div>
  </main>
</div>
"""

SET_ROWS = """(count) => {
    document.getElementById('rows').innerHTML =
        Array.from({ length: count }, (_, i) => `<p style="margin:0;height:40px">row ${i}</p>`).join('');
}"""

READ_LAYOUT = """() => {
    const pane = document.getElementById('pane');
    const x = (id) => document.getElementById(id).getBoundingClientRect().left;
    const bar = document.querySelector('.nk-floatbar--y');
    return {
        landmarks: ['left', 'centre', 'right', 'column', 'pin'].map(x),
        clientWidth: pane.clientWidth,
        nativeBar: pane.offsetWidth - pane.clientWidth,
        overflows: pane.scrollHeight > pane.clientHeight,
        thumbShown: !!bar && bar.classList.contains('is-on'),
    };
}"""


def _switch_back_and_forth(page: Page) -> list[dict]:
    # The pointer rests in the pane the whole time, on a row that stays where it is while the rows
    # below it come and go: the browser reports no pointer movement, the page has to look again itself.
    pin = page.locator("#pin").bounding_box()
    page.mouse.move(pin["x"] + pin["width"] / 2, pin["y"] + pin["height"] / 2)
    states = []
    for count in [40, 3, 40, 3, 40, 3]:
        page.evaluate(SET_ROWS, count)
        page.wait_for_timeout(150)
        early = page.evaluate(READ_LAYOUT)["thumbShown"]
        page.wait_for_timeout(550)
        states.append({**page.evaluate(READ_LAYOUT), "thumbShownEarly": early})
    return states


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_switching_long_and_short_content_never_moves_the_layout(spage: Page, theme: str) -> None:
    _install(spage, SHELL % 'data-nk-scrollbar="float"', theme=theme)
    states = _switch_back_and_forth(spage)
    # It really did switch between overflowing and fitting, and the thumb came and went with it.
    assert [state["overflows"] for state in states] == [True, False] * 3
    assert [state["thumbShown"] for state in states] == [True, False] * 3
    # When the content stops overflowing the thumb goes at once, not at the next slow look.
    assert [state["thumbShownEarly"] for state in states][1::2] == [False] * 3
    # No native scrollbar takes width, so every landmark stays put and the pane keeps its width.
    assert {state["nativeBar"] for state in states} == {0}
    assert len({tuple(state["landmarks"]) for state in states}) == 1
    assert len({state["clientWidth"] for state in states}) == 1


@pytest.mark.frontend
def test_without_the_float_scope_the_same_switch_does_move_the_layout(spage: Page) -> None:
    # The control for the test above: same page, native scrollbars. If this stops jumping, the
    # browser is hiding scrollbars and the test above proves nothing.
    _install(spage, SHELL % "")
    states = _switch_back_and_forth(spage)
    assert max(state["nativeBar"] for state in states) > 0
    assert len({state["clientWidth"] for state in states}) == 2
    pins = {state["landmarks"][4] for state in states}
    assert max(pins) - min(pins) > 0


BOX = """
<div data-nk-scrollbar="float" style="position:fixed;left:40px;top:40px">
  <div id="box" style="width:300px;height:200px;overflow:auto;border:2px solid #888">
    <div id="tall" style="height:800px"></div>
  </div>
</div>
"""

READ_THUMB = """() => {
    const bar = document.querySelector('.nk-floatbar--y');
    if (!bar) return null;
    const thumb = bar.querySelector('.nk-floatbar__thumb');
    const b = bar.getBoundingClientRect();
    const t = thumb.getBoundingClientRect();
    const style = getComputedStyle(thumb);
    return {
        on: bar.classList.contains('is-on'),
        active: bar.classList.contains('is-active'),
        dragging: bar.classList.contains('is-dragging'),
        bar: [b.left, b.top, b.right, b.bottom],
        thumb: [t.left, t.top, t.right, t.bottom],
        colour: style.backgroundColor,
        pointerEvents: style.pointerEvents,
    };
}"""


@pytest.mark.frontend
def test_thumb_length_and_position_follow_the_content(spage: Page) -> None:
    _install(spage, BOX)
    spage.mouse.move(150, 120)
    spage.wait_for_timeout(FADE_MS)
    box = spage.evaluate("() => { const b = document.getElementById('box'); const r = b.getBoundingClientRect();"
                         " return { top: r.top + b.clientTop, bottom: r.top + b.clientTop + b.clientHeight,"
                         " right: r.left + b.clientLeft + b.clientWidth, view: b.clientHeight, full: b.scrollHeight }; }")
    top = spage.evaluate(READ_THUMB)
    assert top["on"] is True
    # The strip sits inside the scroller's right edge (inside the border), 3px off both ends.
    assert top["bar"][2] == pytest.approx(box["right"], abs=0.5)
    assert top["bar"][1] == pytest.approx(box["top"] + 3, abs=0.5)
    assert top["bar"][3] == pytest.approx(box["bottom"] - 3, abs=0.5)
    track = box["bottom"] - box["top"] - 6
    # Its length is the share of the content in view.
    assert top["thumb"][3] - top["thumb"][1] == pytest.approx(track * box["view"] / box["full"], abs=1)
    assert top["thumb"][1] == pytest.approx(box["top"] + 3, abs=0.5)

    spage.evaluate("() => { const b = document.getElementById('box'); b.scrollTop = (b.scrollHeight - b.clientHeight) / 2; }")
    spage.wait_for_timeout(150)
    middle = spage.evaluate(READ_THUMB)
    size = middle["thumb"][3] - middle["thumb"][1]
    assert middle["thumb"][1] - (box["top"] + 3) == pytest.approx((track - size) / 2, abs=1)

    spage.evaluate("() => { const b = document.getElementById('box'); b.scrollTop = b.scrollHeight; }")
    spage.wait_for_timeout(150)
    bottom = spage.evaluate(READ_THUMB)
    assert bottom["thumb"][3] == pytest.approx(box["bottom"] - 3, abs=1)
    # Scrolling makes it a step darker for a moment.
    assert bottom["active"] is True


@pytest.mark.frontend
def test_dragging_the_thumb_scrolls_the_content_and_stays_out_of_the_pages_way(spage: Page) -> None:
    _install(spage, BOX)
    # What a dropdown does to close itself when something outside it is pressed.
    spage.evaluate("() => { window.__outside = 0; document.addEventListener('pointerdown', () => { window.__outside += 1; }, true);"
                   " document.addEventListener('mousedown', () => { window.__outside += 1; }, true);"
                   " document.addEventListener('click', () => { window.__outside += 1; }, true); }")
    spage.mouse.move(150, 120)
    spage.wait_for_timeout(FADE_MS)
    resting = spage.evaluate(READ_THUMB)
    x = (resting["thumb"][0] + resting["thumb"][2]) / 2
    y = resting["thumb"][1] + 10
    spage.mouse.move(x, y)
    spage.wait_for_timeout(FADE_MS)
    hovered = spage.evaluate(READ_THUMB)
    primary = spage.evaluate("() => { const p = document.createElement('i'); p.style.background = 'var(--nk-primary)';"
                             " document.body.appendChild(p); const c = getComputedStyle(p).backgroundColor; p.remove(); return c; }")
    # Under the pointer the thumb turns the theme's primary colour and gets wider.
    assert hovered["colour"] == primary
    assert hovered["thumb"][2] - hovered["thumb"][0] > resting["thumb"][2] - resting["thumb"][0]

    spage.mouse.down()
    spage.mouse.move(x, y + 60, steps=6)
    during = spage.evaluate(READ_THUMB)
    scrolled = spage.evaluate("document.getElementById('box').scrollTop")
    spage.mouse.up()
    spage.wait_for_timeout(100)
    after = spage.evaluate(READ_THUMB)
    track = resting["bar"][3] - resting["bar"][1]
    size = resting["thumb"][3] - resting["thumb"][1]
    content_range = spage.evaluate("() => { const b = document.getElementById('box'); return b.scrollHeight - b.clientHeight; }")
    # The content moves by the same share of its range as the thumb moved of its track.
    assert scrolled == pytest.approx(60 * content_range / (track - size), abs=2)
    assert during["dragging"] is True
    assert after["dragging"] is False
    # Pressing, dragging and releasing the thumb is not a press "outside" for the page.
    assert spage.evaluate("window.__outside") == 0


@pytest.mark.frontend
def test_content_that_fits_shows_no_thumb_and_blocks_nothing(spage: Page) -> None:
    _install(spage, BOX)
    spage.evaluate("document.getElementById('tall').style.height = '100px'")
    spage.mouse.move(150, 120)
    spage.wait_for_timeout(FADE_MS)
    state = spage.evaluate(READ_THUMB)
    assert state is None or (state["on"] is False and state["pointerEvents"] == "none")
    # Right where the thumb would be, the pointer reaches the content.
    hit = spage.evaluate("() => { const r = document.getElementById('box').getBoundingClientRect();"
                         " const el = document.elementFromPoint(r.right - 8, r.top + 20);"
                         " return { inBox: !!el.closest('#box'), onBar: !!el.closest('.nk-floatbar') }; }")
    assert hit == {"inBox": True, "onBar": False}


NESTED = """
<div data-nk-scrollbar="float" style="position:fixed;left:40px;top:180px">
  <div id="outer" style="width:400px;height:400px;overflow:auto">
    <div style="height:150px"></div>
    <div id="inner" style="width:300px;height:150px;overflow:auto;margin-left:20px"><div style="height:600px"></div></div>
    <div style="height:900px"></div>
    <div id="wide" style="width:300px;height:80px;overflow:auto"><div style="width:1200px;height:40px"></div></div>
  </div>
</div>
"""

READ_EDGES = """() => {
    const box = (el) => { const r = el.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
    const bar = (axis) => {
        const b = document.querySelector('.nk-floatbar--' + axis);
        return b && b.classList.contains('is-on') ? { rect: box(b), clip: b.style.clipPath } : null;
    };
    return { y: bar('y'), x: bar('x'), outer: box(document.getElementById('outer')),
             inner: box(document.getElementById('inner')), wide: box(document.getElementById('wide')) };
}"""


@pytest.mark.frontend
def test_nested_scrollers_each_get_their_own_edge(spage: Page) -> None:
    _install(spage, NESTED)
    spage.mouse.move(100, 220)
    spage.wait_for_timeout(FADE_MS)
    over_outer = spage.evaluate(READ_EDGES)
    assert over_outer["y"]["rect"][2] == pytest.approx(over_outer["outer"][2], abs=0.5)

    spage.mouse.move(200, 400)
    spage.wait_for_timeout(FADE_MS)
    over_inner = spage.evaluate(READ_EDGES)
    assert over_inner["y"]["rect"][2] == pytest.approx(over_inner["inner"][2], abs=0.5)
    assert over_inner["y"]["rect"][1] == pytest.approx(over_inner["inner"][1] + 3, abs=0.5)

    # The wheel over the inner one scrolls the inner one, and the thumb stays on it.
    spage.mouse.wheel(0, 100)
    spage.wait_for_timeout(200)
    assert spage.evaluate("document.getElementById('inner').scrollTop") > 0
    assert spage.evaluate("document.getElementById('outer').scrollTop") == 0
    assert spage.evaluate(READ_EDGES)["y"]["rect"][2] == pytest.approx(over_inner["inner"][2], abs=0.5)

    # Half of the inner one rolled out of the outer one: its thumb is cut at the outer one's edge.
    spage.evaluate("document.getElementById('outer').scrollTop = 200")
    spage.wait_for_timeout(1100)   # past the outer one's "just scrolled" moment
    spage.mouse.move(200, 230)
    spage.wait_for_timeout(FADE_MS)
    clipped = spage.evaluate(READ_EDGES)
    assert clipped["inner"][1] < clipped["outer"][1] < clipped["inner"][3]
    assert clipped["inner"][1] > 0   # the cut comes from the outer scroller, not from the window
    assert clipped["y"]["rect"][2] == pytest.approx(clipped["inner"][2], abs=0.5)
    cut_top = float(clipped["y"]["clip"].removeprefix("inset(").split("px")[0])
    assert cut_top == pytest.approx(clipped["outer"][1] - clipped["y"]["rect"][1], abs=1)

    # A scroller that only scrolls sideways gets its bar along its bottom edge.
    spage.evaluate("document.getElementById('wide').scrollIntoView()")
    spage.wait_for_timeout(1100)
    wide = spage.evaluate(READ_EDGES)["wide"]
    spage.mouse.move(wide[0] + 40, wide[1] + 20)
    spage.wait_for_timeout(FADE_MS)
    sideways = spage.evaluate(READ_EDGES)
    assert sideways["x"]["rect"][3] == pytest.approx(wide[3], abs=0.5)
    assert sideways["x"]["rect"][0] == pytest.approx(wide[0] + 3, abs=0.5)


@pytest.mark.frontend
@pytest.mark.parametrize(("theme", "palette"), [("light", None), ("dark", None), ("dark", "blackgold")])
def test_thumb_colours_come_from_the_theme_variables(spage: Page, theme: str, palette: str | None) -> None:
    _install(spage, BOX, theme=theme, palette=palette)
    expected = spage.evaluate("""() => {
        const probe = (value) => { const p = document.createElement('i'); p.style.background = value;
            document.getElementById('box').appendChild(p); const c = getComputedStyle(p).backgroundColor; p.remove(); return c; };
        return { rest: probe('color-mix(in srgb, var(--nk-ink-2) 26%, transparent)'),
                 active: probe('color-mix(in srgb, var(--nk-ink-2) 50%, transparent)'),
                 hot: probe('var(--nk-primary)') };
    }""")
    spage.mouse.move(150, 120)
    spage.wait_for_timeout(FADE_MS)
    rest = spage.evaluate(READ_THUMB)
    spage.mouse.wheel(0, 60)
    spage.wait_for_timeout(FADE_MS)
    active = spage.evaluate(READ_THUMB)
    spage.mouse.move((rest["thumb"][0] + rest["thumb"][2]) / 2, active["thumb"][1] + 10)
    spage.wait_for_timeout(FADE_MS)
    hot = spage.evaluate(READ_THUMB)
    assert [rest["colour"], active["colour"], hot["colour"]] == [expected["rest"], expected["active"], expected["hot"]]


@pytest.mark.frontend
def test_thumb_takes_its_ink_from_the_glass_it_sits_on(spage: Page) -> None:
    # A navigation column on the sky glass re-binds --nk-ink-2 locally; its thumb follows.
    _install(spage, BOX.replace('id="box" style="', 'id="box" style="--nk-ink-2: rgb(200, 40, 60);'))
    spage.mouse.move(150, 120)
    spage.wait_for_timeout(FADE_MS)
    assert spage.evaluate(READ_THUMB)["colour"] == "color(srgb 0.784314 0.156863 0.235294 / 0.26)"
    # The theme changes while the pointer rests there (the settings window can switch it): the thumb follows.
    spage.evaluate("document.getElementById('box').style.setProperty('--nk-ink-2', 'rgb(20, 160, 60)')")
    spage.wait_for_timeout(800)
    assert spage.evaluate(READ_THUMB)["colour"] == "color(srgb 0.0784314 0.627451 0.235294 / 0.26)"


@pytest.mark.frontend
def test_reduced_motion_has_no_fades(visible_scrollbars) -> None:
    context = visible_scrollbars.new_context(viewport={"width": 900, "height": 600}, reduced_motion="reduce")
    page = context.new_page()
    try:
        _install(page, BOX)
        page.mouse.move(150, 120)
        page.wait_for_timeout(100)
        durations = page.evaluate("() => [document.querySelector('.nk-floatbar'), document.querySelector('.nk-floatbar__thumb')]"
                                  ".map((el) => getComputedStyle(el).transitionDuration)")
        assert all(set(value.replace(" ", "").split(",")) == {"0s"} for value in durations), durations
    finally:
        context.close()


@pytest.mark.frontend
def test_opted_out_scrollers_and_selects_keep_their_native_scrollbar(spage: Page) -> None:
    _install(spage, """
    <div data-nk-scrollbar="float" style="position:fixed;left:40px;top:40px">
      <div id="native" data-nk-scrollbar="native" style="width:300px;height:120px;overflow:auto"><div style="height:600px"></div></div>
      <select id="list" size="3" style="width:200px">%s</select>
      <div id="floating" style="width:300px;height:120px;overflow:auto"><div style="height:600px"></div></div>
    </div>""" % "".join(f"<option>{i}</option>" for i in range(20)))
    widths = spage.evaluate("() => ['native', 'list', 'floating'].map((id) => { const e = document.getElementById(id);"
                            " return e.offsetWidth - e.clientWidth; })")
    assert widths[0] > 0 and widths[1] > 0
    assert widths[2] == 0
    spage.mouse.move(100, 80)
    spage.wait_for_timeout(FADE_MS)
    assert spage.evaluate(READ_THUMB) is None


SETTINGS_LAYOUT = """() => {
    const pane = document.querySelector('.nk-set__pane');
    const nav = document.querySelector('.nk-set__nav');
    const section = document.querySelector('.nk-set__section:not([hidden])');
    const title = section.querySelector('.nk-set__title').getBoundingClientRect();
    const card = section.querySelector('.nk-groupcard, .nk-set__cards, .nk-setrow');
    const c = card ? card.getBoundingClientRect() : null;
    const bar = document.querySelector('.nk-floatbar--y');
    return {
        overflows: pane.scrollHeight > pane.clientHeight + 1,
        nativeBars: [pane.offsetWidth - pane.clientWidth, nav.offsetWidth - nav.clientWidth],
        clientWidth: pane.clientWidth,
        landmarks: [title.left, c && c.left, c && c.right, nav.getBoundingClientRect().right],
        thumbShown: !!bar && bar.classList.contains('is-on'),
        thumbHost: bar && bar.parentNode ? bar.parentNode.id : null,
    };
}"""


@pytest.mark.frontend
def test_settings_window_switches_long_and_short_sections_without_moving(visible_scrollbars) -> None:
    context = visible_scrollbars.new_context(viewport={"width": 1280, "height": 900}, locale="zh-CN")
    page = context.new_page()
    try:
        errors = install_settings_window(page)
        open_settings_window(page, "chat")
        assert page.evaluate("document.getElementById('neko-settings-window').dataset.nkScrollbar") == "float"
        # Find one section that overflows the pane and one that fits.
        sections = page.evaluate("Array.from(document.querySelectorAll('.nk-set__navbtn')).map((b) => b.dataset.nkNav)")
        sizes = {}
        for section in sections:
            page.locator(f".nk-set__navbtn[data-nk-nav='{section}']").click()
            page.wait_for_selector(f".nk-set__section[data-nk-section='{section}']:not([hidden])")
            page.wait_for_timeout(80)
            sizes[section] = page.evaluate(SETTINGS_LAYOUT)["overflows"]
        long = next(name for name, overflows in sizes.items() if overflows)
        short = next(name for name, overflows in sizes.items() if not overflows)
        pane = page.locator(".nk-set__pane").bounding_box()
        page.mouse.move(pane["x"] + pane["width"] / 2, pane["y"] + 200)
        states = []
        for section in [long, short] * 3:
            page.locator(f".nk-set__navbtn[data-nk-nav='{section}']").click()
            page.wait_for_selector(f".nk-set__section[data-nk-section='{section}']:not([hidden])")
            page.mouse.move(pane["x"] + pane["width"] / 2, pane["y"] + 200)
            page.wait_for_timeout(FADE_MS)
            states.append(page.evaluate(SETTINGS_LAYOUT))
        assert [state["overflows"] for state in states] == [True, False] * 3
        assert [state["thumbShown"] for state in states] == [True, False] * 3
        assert {tuple(state["nativeBars"]) for state in states} == {(0, 0)}
        assert len({state["clientWidth"] for state in states}) == 1
        assert len({state["landmarks"][0] for state in states}) == 1
        assert len({state["landmarks"][3] for state in states}) == 1
        # The thumb lives in the window's own layer, which the desktop shell counts as clickable.
        assert states[0]["thumbHost"] == "neko-settings-window"
        assert errors == []
    finally:
        context.close()
