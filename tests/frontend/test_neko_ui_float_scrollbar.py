"""Floating scrollbars (static/neko-ui.js + static/css/neko-ui.css, data-nk-scrollbar="float").

A native scrollbar takes up layout width, so switching between content that overflows and
content that fits moved everything that was centred or right-aligned sideways. Inside a
data-nk-scrollbar="float" scope the native scrollbars are hidden and the library draws one
thin thumb over the edge of whichever scroller the pointer is in, the user is scrolling or
is being dragged. Every page that loads the library gets the scope on <html> by itself; a
template that writes data-nk-scrollbar="native" there keeps native scrollbars. These tests
check that the layout no longer moves (on a plain page, in the settings window and in the
community hub), that the thumb tells the truth about the content (length, position), that it
can be dragged, that nested scrollers keep their own edges, that only the user's own
scrolling darkens it, and that the colours come from the theme variables.

Headless Chromium is launched with --hide-scrollbars, which hides native scrollbars and
takes away their width: nothing in this file could fail there. Every test here runs in a
browser of its own launched without that switch, like the pixel test in
test_neko_ui_components.py.
"""

import json
import re
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from playwright.sync_api import Page

from .test_settings_desktop_window import _install as install_settings_window
from .test_settings_desktop_window import _open as open_settings_window
from .test_social_hub_stellar import HUB_BODY, _open_hub

from tests.static_app_parts import resolve_migrated_part_path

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


def _install(
    page: Page, body: str, *, theme: str = "light", palette: str | None = None, page_scope: str | None = None
) -> None:
    """A blank page with the library. page_scope is what the template writes on <html> (None: nothing)."""
    page.set_content(f"<!doctype html><html><body style='margin:0'>{body}</body></html>")
    page.evaluate(
        "([theme, palette, scope]) => { document.documentElement.setAttribute('data-theme', theme);"
        " if (palette) document.documentElement.setAttribute('data-nk-palette', palette);"
        " if (scope) document.documentElement.setAttribute('data-nk-scrollbar', scope); }",
        [theme, palette, page_scope],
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
    # Nothing on the page asks for it: loading the library is enough.
    _install(spage, SHELL % "", theme=theme)
    assert spage.evaluate("document.documentElement.dataset.nkScrollbar") == "float"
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
    # The control for the test above: same page, but the template keeps native scrollbars (as the
    # chat window does). If this stops jumping, the browser is hiding scrollbars and the test above
    # proves nothing.
    _install(spage, SHELL % "", page_scope="native")
    assert spage.evaluate("document.documentElement.dataset.nkScrollbar") == "native"
    states = _switch_back_and_forth(spage)
    assert all(not state["thumbShown"] for state in states)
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
    # The page moved it by itself (no wheel, no keys): the thumb follows but does not darken.
    assert bottom["active"] is False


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
    primary = spage.evaluate("() => { const p = document.createElement('i'); p.style.background = 'var(--nk-hover-ink)';"
                             " document.body.appendChild(p); const c = getComputedStyle(p).backgroundColor; p.remove(); return c; }")
    # Under the pointer the thumb takes the theme's "pointer is on it" colour (--nk-hover-ink:
    # the deep blue text colour by day, gold at night) and gets wider.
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
def test_switching_scrollers_fades_in_without_animating_thumb_length(spage: Page) -> None:
    # Like a long character description inside a scrolling panel, with overflow on both axes.
    spage.emulate_media(reduced_motion="no-preference")
    _install(spage, """
        <div style="width:400px;height:400px;overflow:auto">
          <div style="width:800px;height:800px">
            <div style="width:150px;height:150px;overflow:auto">
              <div style="width:600px;height:600px"></div>
            </div>
          </div>
        </div>
    """)
    spage.mouse.move(80, 80)
    spage.wait_for_timeout(FADE_MS)
    spage.evaluate("""() => {
        window.barTransitions = [];
        document.addEventListener('transitionrun', event => {
            if (event.target.matches('.nk-floatbar.is-on') && event.propertyName === 'opacity') {
                window.barTransitions.push(event.target.matches('.nk-floatbar--y') ? 'fade-y' : 'fade-x');
            }
            if (!event.target.matches('.nk-floatbar__thumb')) return;
            const length = event.target.closest('.nk-floatbar--y') ? 'height' : 'width';
            if (event.propertyName === length) window.barTransitions.push(length);
        });
    }""")
    lengths = """() => ['y', 'x'].map(axis => {
        const thumb = document.querySelector('.nk-floatbar--' + axis + '.is-on .nk-floatbar__thumb');
        return axis === 'y' ? thumb.offsetHeight : thumb.offsetWidth;
    })"""
    inner = spage.evaluate(lengths)
    spage.mouse.move(250, 250)
    spage.wait_for_timeout(FADE_MS)
    outer = spage.evaluate(lengths)
    assert outer[0] > inner[0] and outer[1] > inner[1]
    assert sorted(spage.evaluate("window.barTransitions")) == ["fade-x", "fade-y"]


@pytest.mark.frontend
def test_concurrent_scrolls_do_not_restart_the_thumb_fade(spage: Page) -> None:
    spage.emulate_media(reduced_motion="no-preference")
    _install(spage, NESTED)
    spage.mouse.move(400, 240)
    spage.wait_for_timeout(FADE_MS)
    spage.mouse.wheel(0, 20)
    spage.wait_for_selector(".nk-floatbar--y.is-active")
    # An auto-following log scrolls between wheel events on the surrounding panel.
    spage.evaluate("""() => {
        window.fades = 0;
        document.addEventListener('transitionrun', event => {
            if (event.propertyName === 'opacity' && event.target.matches('.nk-floatbar--y.is-on')) {
                window.fades++;
            }
        });
        document.getElementById('inner').scrollTop = 40;
    }""")
    spage.wait_for_timeout(100)
    spage.mouse.wheel(0, 20)
    spage.wait_for_function("document.getElementById('outer').scrollTop > 20")
    spage.wait_for_timeout(100)
    assert spage.evaluate("window.fades") == 0


@pytest.mark.frontend
def test_returning_to_the_same_scroller_resumes_the_fade(spage: Page) -> None:
    spage.emulate_media(reduced_motion="no-preference")
    _install(spage, BOX)
    spage.mouse.move(150, 120)
    spage.wait_for_function("""() => {
        const bar = document.querySelector('.nk-floatbar--y.is-on');
        return bar && getComputedStyle(bar).opacity === '1';
    }""")
    # Freeze the fade-out partway through so even a slow runner returns at the same opacity.
    spage.mouse.move(500, 120)
    before = spage.wait_for_function("""() => {
        const bar = document.querySelector('.nk-floatbar--y:not(.is-on)');
        const fade = bar?.getAnimations().find(a => a.transitionProperty === 'opacity');
        if (!fade) return false;
        fade.pause();
        fade.currentTime = fade.effect.getTiming().duration / 4;
        return Number(getComputedStyle(bar).opacity);
    }""").json_value()
    assert 0 < before < 1
    spage.mouse.move(150, 120)
    after = spage.wait_for_function("""() => {
        const bar = document.querySelector('.nk-floatbar--y.is-on');
        return bar && {opacity: Number(getComputedStyle(bar).opacity)};
    }""").json_value()
    assert after["opacity"] >= before - 0.01


@pytest.mark.frontend
@pytest.mark.parametrize("used_mouse", [False, True])
def test_tapping_the_thumb_does_not_keep_it_visible(visible_scrollbars, used_mouse: bool) -> None:
    with visible_scrollbars.new_context(has_touch=True, viewport={"width": 900, "height": 600}) as context:
        page = context.new_page()
        _install(page, BOX)
        if used_mouse:
            page.mouse.move(500, 120)
        # Scroll without hovering the box, then tap the thumb without dragging it.
        page.evaluate("""() => {
            window.dispatchEvent(new Event('touchmove'));
            document.getElementById('box').scrollTop = 100;
        }""")
        page.locator(".nk-floatbar--y.is-active .nk-floatbar__thumb").tap(timeout=2500)
        page.locator(".nk-floatbar--y").wait_for(state="hidden", timeout=2500)


@pytest.mark.frontend
def test_wheel_on_a_thumb_at_its_limit_moves_on_to_the_outer_scroller(spage: Page) -> None:
    # The wheel over a thumb is handed to the scroller under it, which scrolls by script, and a
    # scroll by script never chains outward by itself. What the inner one cannot take goes on to
    # the next ancestor that can scroll, unless the inner one says overscroll-behavior: contain.
    _install(spage, NESTED)
    spage.evaluate("() => { const i = document.getElementById('inner'); i.scrollTop = i.scrollHeight; }")
    spage.mouse.move(200, 400)
    spage.wait_for_timeout(FADE_MS)

    def wheel_on_thumb() -> None:
        thumb = spage.locator(".nk-floatbar--y .nk-floatbar__thumb").bounding_box()
        spage.mouse.move(thumb["x"] + thumb["width"] / 2, thumb["y"] + thumb["height"] / 2)
        spage.wait_for_timeout(200)
        spage.mouse.wheel(0, 120)
        spage.wait_for_timeout(200)

    wheel_on_thumb()
    after = spage.evaluate("() => [document.getElementById('inner').scrollTop, document.getElementById('outer').scrollTop]")
    assert after[1] > 0
    spage.evaluate("() => { document.getElementById('outer').scrollTop = 0;"
                   " document.getElementById('inner').style.overscrollBehavior = 'contain'; }")
    # The outer one was just scrolled by the user's wheel: for a moment its thumb is the one shown.
    # Let that moment pass so the thumb under the pointer is the inner one again.
    spage.wait_for_timeout(2200)
    spage.mouse.move(200, 400)
    spage.wait_for_timeout(FADE_MS)
    assert spage.evaluate("() => { const r = document.querySelector('.nk-floatbar--y').getBoundingClientRect();"
                          " return Math.abs(r.right - document.getElementById('inner').getBoundingClientRect().right) < 1; }")
    wheel_on_thumb()
    assert spage.evaluate("document.getElementById('outer').scrollTop") == 0


@pytest.mark.frontend
@pytest.mark.parametrize(("theme", "palette"), [("light", None), ("dark", None), ("dark", "blackgold")])
def test_thumb_colours_come_from_the_theme_variables(spage: Page, theme: str, palette: str | None) -> None:
    _install(spage, BOX, theme=theme, palette=palette)
    expected = spage.evaluate("""() => {
        const probe = (value) => { const p = document.createElement('i'); p.style.background = value;
            document.getElementById('box').appendChild(p); const c = getComputedStyle(p).backgroundColor; p.remove(); return c; };
        return { rest: probe('color-mix(in srgb, var(--nk-ink-2) 26%, transparent)'),
                 active: probe('color-mix(in srgb, var(--nk-ink-2) 50%, transparent)'),
                 hot: probe('var(--nk-hover-ink)') };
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
        # The window asks for nothing itself: the library put the scope on the page.
        assert page.evaluate("document.documentElement.dataset.nkScrollbar") == "float"
        assert page.evaluate("document.getElementById('neko-settings-window').hasAttribute('data-nk-scrollbar')") is False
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
        # ...and it is really painted on top of the pane, not hidden under the window's glass.
        page.locator(f".nk-set__navbtn[data-nk-nav='{long}']").click()
        page.mouse.move(pane["x"] + pane["width"] / 2, pane["y"] + 200)
        page.wait_for_timeout(FADE_MS)
        thumb = page.locator(".nk-floatbar--y .nk-floatbar__thumb").bounding_box()
        y = int(thumb["y"] + thumb["height"] / 2)
        shot = page.screenshot(clip={"x": int(thumb["x"]) - 30, "y": y, "width": 34, "height": 1}, animations="disabled")
        row = Image.open(BytesIO(shot)).convert("RGB")
        on_thumb = row.getpixel((30 + int(thumb["width"] / 2), 0))
        beside = row.getpixel((0, 0))
        assert sum(abs(a - b) for a, b in zip(on_thumb, beside)) > 30, (on_thumb, beside)
        assert errors == []
    finally:
        context.close()


FIXED_IN_SMALL_PARENT = """
<div data-nk-scrollbar="float" id="parent" style="position:absolute;left:10px;top:10px;width:50px;height:50px;overflow:hidden;%s">
  <div id="fx" style="position:fixed;left:100px;top:100px;width:200px;height:200px;overflow:auto"><div style="height:800px"></div></div>
</div>
"""


@pytest.mark.frontend
def test_only_ancestors_that_really_clip_a_fixed_scroller_cut_its_thumb(spage: Page) -> None:
    # A position: fixed scroller inside a small overflow: hidden parent is not clipped by that
    # parent (its containing block is the window), so its thumb must not be cut away either.
    read = """() => {
        const bar = document.querySelector('.nk-floatbar--y');
        const fx = document.getElementById('fx').getBoundingClientRect();
        if (!bar || !bar.classList.contains('is-on')) return { on: false };
        return { on: true, right: bar.getBoundingClientRect().right, fxRight: fx.right, clip: bar.style.clipPath };
    }"""
    _install(spage, FIXED_IN_SMALL_PARENT % "")
    spage.mouse.move(150, 150)
    spage.wait_for_timeout(FADE_MS)
    free = spage.evaluate(read)
    assert free["on"] is True
    assert free["right"] == pytest.approx(free["fxRight"], abs=0.5)
    assert free["clip"] == ""
    # A transformed parent is its containing block and does clip it: the thumb is cut at the
    # parent's bottom edge, like the content.
    def bottom_cut(state: dict) -> bool:
        return state["on"] is True and state["clip"].startswith("inset(0px 0px ") and not state["clip"].startswith("inset(0px 0px 0px")

    for transform in ["transform:translateX(0)", "translate:0px"]:   # the standalone property counts too
        _install(spage, FIXED_IN_SMALL_PARENT % f"{transform};width:400px;height:160px")
        spage.mouse.move(150, 150)
        spage.wait_for_timeout(FADE_MS)
        assert bottom_cut(spage.evaluate(read)), transform
    # The same page, the parent only becomes the containing block later: the cut follows.
    _install(spage, FIXED_IN_SMALL_PARENT % "width:400px;height:160px")
    spage.mouse.move(150, 150)
    spage.wait_for_timeout(FADE_MS)
    assert spage.evaluate(read)["clip"] == ""
    spage.evaluate("document.getElementById('parent').style.transform = 'translateX(0)'; NekoUI.updateScrollbars()")
    spage.wait_for_timeout(300)
    assert bottom_cut(spage.evaluate(read))


@pytest.mark.frontend
def test_a_modal_dialog_that_scrolls_itself_keeps_the_thumb_on_top(spage: Page) -> None:
    # A dialog opened with showModal() lives in the browser's top layer, above everything in the
    # page including a thumb mounted on <body>. When the dialog itself is the scroller (voice
    # identity's resource dialog on a short window), the thumb goes inside it.
    _install(
        spage,
        "<dialog id='dlg' style='width:300px;height:200px;max-height:200px;overflow-y:auto;padding:0;margin:40px'>"
        "<div style='height:900px'>long</div></dialog>",
    )
    spage.evaluate("document.getElementById('dlg').showModal()")
    box = spage.locator("#dlg").bounding_box()
    spage.mouse.move(box["x"] + 100, box["y"] + 80)
    spage.wait_for_timeout(FADE_MS)
    state = spage.evaluate(
        """() => {
            const bar = document.querySelector('.nk-floatbar--y');
            const thumb = bar.querySelector('.nk-floatbar__thumb').getBoundingClientRect();
            const hit = document.elementFromPoint(thumb.left + thumb.width / 2, thumb.top + 10);
            return { on: bar.classList.contains('is-on'), host: bar.parentNode.id,
                     onTop: !!hit && hit.classList.contains('nk-floatbar__thumb') };
        }"""
    )
    assert state == {"on": True, "host": "dlg", "onTop": True}


HIDDEN_ON_PURPOSE = """
<style>@import url("data:text/css,.imported%7Bscrollbar-width:none%7D"); .tabs { scrollbar-width: none; }</style>
<div data-nk-scrollbar="float" style="position:fixed;left:20px;top:20px;display:flex;flex-wrap:wrap;gap:30px;width:700px">
  <div id="tabs" class="tabs" style="width:200px;height:120px;overflow:auto"><div id="tabs-content" style="height:600px"></div></div>
  <div id="imported" class="imported" style="width:200px;height:120px;overflow:auto"><div style="height:600px"></div></div>
  <div id="inline" style="width:200px;height:120px;overflow:auto;scrollbar-width:none"><div style="height:600px"></div></div>
  <div id="plain" style="width:200px;height:120px;overflow:auto"><div style="height:600px"></div></div>
</div>
"""


@pytest.mark.frontend
def test_scrollers_the_page_hides_on_purpose_get_no_thumb_and_stay_clickable(spage: Page) -> None:
    # A tab strip or a list that hints "more" with a fade: the page wrote scrollbar-width: none
    # itself and wants no scrollbar at all. The thumb must not appear there, and the strip along
    # its edge keeps taking clicks. The rule may sit in a stylesheet pulled in with @import
    # (index.css imports base.css and others).
    _install(spage, HIDDEN_ON_PURPOSE)
    spage.evaluate("window.__hits = 0; document.getElementById('tabs-content').addEventListener('click', () => { window.__hits += 1; })")
    shown = {}
    for name in ["tabs", "imported", "inline", "plain"]:
        box = spage.locator(f"#{name}").bounding_box()
        spage.mouse.move(box["x"] + 60, box["y"] + 60)
        spage.wait_for_timeout(FADE_MS)
        shown[name] = spage.evaluate("() => { const b = document.querySelector('.nk-floatbar--y'); return !!b && b.classList.contains('is-on'); }")
    assert shown == {"tabs": False, "imported": False, "inline": False, "plain": True}
    tabs = spage.locator("#tabs").bounding_box()
    spage.mouse.click(tabs["x"] + tabs["width"] - 5, tabs["y"] + 20)
    assert spage.evaluate("window.__hits") == 1


@pytest.mark.frontend
def test_the_page_thumb_stays_above_a_sticky_header(spage: Page) -> None:
    # Standalone pages keep their header stuck to the top (z-index --nk-z-dock). The page's own
    # thumb starts right under the top edge, so it has to sit above that header.
    _install(
        spage,
        "<header style='position:sticky;top:0;z-index:100;height:60px;background:#ddd'>header</header>"
        "<main style='height:3000px'>long page</main>",
    )
    spage.mouse.move(300, 300)
    spage.wait_for_timeout(FADE_MS)
    state = spage.evaluate(
        """() => {
            const bar = document.querySelector('.nk-floatbar--y');
            const t = bar.querySelector('.nk-floatbar__thumb').getBoundingClientRect();
            const hit = document.elementFromPoint(t.left + t.width / 2, t.top + 5);
            return { on: bar.classList.contains('is-on'), top: t.top, onTop: !!hit && hit.classList.contains('nk-floatbar__thumb') };
        }"""
    )
    assert state["on"] is True and state["top"] < 60
    assert state["onTop"] is True


@pytest.mark.frontend
def test_the_voice_panel_column_lets_the_library_draw_its_thumb() -> None:
    # The voice panel once drew its own thumb and hid the native bar with scrollbar-width: none.
    # Its own thumb is gone; keeping the none would now read as "no scrollbar here" and leave the
    # column with none at all.
    source = resolve_migrated_part_path(ROOT / "static" / "app" / "app-audio-capture.js").read_text(encoding="utf-8")
    assert ".neko-mic-popup-scroll{scrollbar-width:none" not in source
    assert "attachTransientMicPopupScrollbar" not in source


def _opening_tag_attrs(
    template: str,
    tag_name: str,
    *,
    element_id: str | None = None,
) -> list[dict[str, str | None]]:
    """Return attribute dicts for matching opening tags using unconditional markup only.

    Comments, script/style bodies, and Jinja conditional blocks are stripped so
    commented-out or feature-flagged attributes cannot satisfy an unconditional
    opt-out requirement.
    """
    cleaned = re.sub(r"<!--.*?-->", "", template, flags=re.DOTALL)
    cleaned = re.sub(r"\{#.*?#\}", "", cleaned, flags=re.DOTALL)
    cleaned = re.sub(
        r"<(script|style)\b[^>]*>.*?</\1>",
        "",
        cleaned,
        flags=re.DOTALL | re.IGNORECASE,
    )
    tag_re = re.compile(
        rf"<{tag_name}\b(?:\{{%.*?%\}}|\{{\{{.*?\}}\}}|[^>])*>",
        re.DOTALL | re.IGNORECASE,
    )
    results: list[dict[str, str | None]] = []
    for match in tag_re.finditer(cleaned):
        raw_tag = match.group(0)
        unconditional = raw_tag
        while True:
            unconditional, replaced = re.subn(
                r"\{%[-+]?\s*if\b(?:(?!\{%[-+]?\s*if\b).)*?\{%[-+]?\s*endif\s*[-+]?%\}",
                "",
                unconditional,
                flags=re.DOTALL,
            )
            if replaced == 0:
                break
        unconditional = re.sub(r"\{%.*?%\}|\{\{.*?\}\}", "", unconditional, flags=re.DOTALL)
        parsed: list[dict[str, str | None]] = []

        class _TagParser(HTMLParser):
            def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
                if tag == tag_name.lower():
                    parsed.append(dict(attrs))

        _TagParser().feed(unconditional)
        for attrs in parsed:
            if element_id is None or attrs.get("id") == element_id:
                results.append(attrs)
    return results


@pytest.mark.frontend
def test_the_chat_window_keeps_its_own_scrollbars() -> None:
    # The chat draws its own thumbs (message list, history), and the desktop compact chat window
    # only takes clicks inside the areas the page reports: a floating thumb there could not be
    # grabbed. So chat.html opts the whole page out, and the home page opts out the chat overlay.
    chat = (ROOT / "templates" / "chat.html").read_text(encoding="utf-8")
    home = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    chat_html_tags = _opening_tag_attrs(chat, "html")
    assert len(chat_html_tags) == 1
    assert chat_html_tags[0].get("data-nk-scrollbar") == "native"
    home_overlays = _opening_tag_attrs(home, "div", element_id="react-chat-window-overlay")
    assert len(home_overlays) == 1
    assert home_overlays[0].get("data-nk-scrollbar") == "native"
    assert "hidden" in home_overlays[0]


@pytest.mark.frontend
def test_opening_tag_attrs_ignores_comments_scripts_and_conditional_attrs() -> None:
    sample = (
        '<!-- <html data-nk-scrollbar="native"> -->\n'
        '{# <html data-nk-scrollbar="native"> #}\n'
        '{#- <html data-nk-scrollbar="native"> -#}\n'
        '<html lang="en"{% if a > b %} data-nk-scrollbar="native"{% endif %}'
        '{%- if ws_trim %} data-nk-scrollbar="native"{%- endif %}'
        '{%+ if ws_keep %} data-nk-scrollbar="native"{%+ endif %}>\n'
        '<script>const x = \'<div id="target" data-nk-scrollbar="native"></div>\';</script>\n'
        '<div id="cond-only"{%- if flag %} data-nk-scrollbar="native" hidden{%- endif %}></div>\n'
        '<div id="target" data-nk-scrollbar="native"{%- if flag %} data-extra="1"{%- endif %} hidden></div>\n'
    )
    html_tags = _opening_tag_attrs(sample, "html")
    assert html_tags == [{"lang": "en"}]
    cond_only = _opening_tag_attrs(sample, "div", element_id="cond-only")
    assert cond_only == [{"id": "cond-only"}]
    targets = _opening_tag_attrs(sample, "div", element_id="target")
    assert targets == [{"id": "target", "data-nk-scrollbar": "native", "hidden": None}]


@pytest.mark.frontend
def test_only_the_users_own_scrolling_darkens_the_thumb(spage: Page) -> None:
    # Subtitles creep down by themselves, a section switch puts the pane back at the top: the
    # thumb follows such moves but does not flash darker. The wheel and the keyboard do darken it.
    _install(spage, BOX)
    spage.mouse.move(150, 120)
    spage.wait_for_timeout(FADE_MS)
    for step in range(4):
        spage.evaluate("(top) => { document.getElementById('box').scrollTop = top; }", 40 * (step + 1))
        spage.wait_for_timeout(60)
        assert spage.evaluate(READ_THUMB)["active"] is False
    spage.mouse.wheel(0, 80)
    spage.wait_for_timeout(120)
    assert spage.evaluate(READ_THUMB)["active"] is True
    spage.wait_for_timeout(1400)
    assert spage.evaluate(READ_THUMB)["active"] is False
    spage.evaluate("document.getElementById('box').tabIndex = 0; document.getElementById('box').focus()")
    spage.keyboard.press("PageDown")
    spage.wait_for_timeout(120)
    assert spage.evaluate(READ_THUMB)["active"] is True


HUB_LAYOUT = """() => {
    const panel = document.querySelector('.neko-social-hub-panel');
    const scroller = panel.querySelector('.neko-social-hub-friend-scroller');
    const friend = panel.querySelector('.neko-social-hub-friend:not(.neko-social-hub-recommendation)');
    const title = panel.querySelector('.neko-social-hub-title').getBoundingClientRect();
    const f = friend.getBoundingClientRect();
    const p = panel.getBoundingClientRect();
    const bar = document.querySelector('.nk-floatbar--y');
    return {
        friends: panel.querySelectorAll('.neko-social-hub-friend:not(.neko-social-hub-recommendation)').length,
        overflows: scroller.scrollHeight > scroller.clientHeight + 1,
        nativeBar: scroller.offsetWidth - scroller.clientWidth,
        clientWidth: scroller.clientWidth,
        landmarks: [p.left, p.right, title.left, f.left, f.right],
        thumbShown: !!bar && bar.classList.contains('is-on'),
    };
}"""


@pytest.mark.frontend
def test_social_hub_friend_list_switches_long_and_short_without_moving(visible_scrollbars) -> None:
    context = visible_scrollbars.new_context(locale="zh-CN")
    page = context.new_page()
    try:
        body = json.loads(json.dumps(HUB_BODY))
        friends = [
            {"id": f"friend-{i}", "display_name": f"Friend {i}", "avatar_url": "hue:90", "online": True, "presence_status": "online"}
            for i in range(30)
        ]
        body["friends"] = list(friends)
        _open_hub(page, side="right", left=300, body=body)
        page.wait_for_function("document.querySelectorAll('.neko-social-hub-friend:not(.neko-social-hub-recommendation)').length === 30")
        page.wait_for_timeout(900)
        assert page.evaluate("document.documentElement.dataset.nkScrollbar") == "float"
        states = []
        for count in [30, 1, 30, 1]:
            body["friends"][:] = friends[:count]
            page.evaluate("window.nekoSocialHub.refresh()")
            page.wait_for_function(
                "(n) => document.querySelectorAll('.neko-social-hub-friend:not(.neko-social-hub-recommendation)').length === n", arg=count
            )
            scroller = page.locator(".neko-social-hub-friend-scroller").bounding_box()
            page.mouse.move(scroller["x"] + 60, scroller["y"] + 20)
            page.wait_for_timeout(900)
            states.append(page.evaluate(HUB_LAYOUT))
        assert [state["friends"] for state in states] == [30, 1, 30, 1]
        assert [state["overflows"] for state in states] == [True, False, True, False]
        assert [state["thumbShown"] for state in states] == [True, False, True, False]
        assert {state["nativeBar"] for state in states} == {0}
        assert len({state["clientWidth"] for state in states}) == 1
        assert len({tuple(state["landmarks"]) for state in states}) == 1
    finally:
        context.close()
