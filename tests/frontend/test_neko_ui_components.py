"""Shared UI component factories (static/neko-ui.js + static/css/neko-ui.css).

Real-browser checks of the contract pages rely on: the switch is a native
checkbox, the slider keeps its filled portion in step with the value however
the value changes, and the components keep their look when the page ships a
global rule aimed at every range input (dark-mode.css has one).
"""

import io
from pathlib import Path

import pytest
from PIL import Image
from playwright.sync_api import Page

ROOT = Path(__file__).resolve().parents[2]
NEKO_UI = ROOT / "static" / "neko-ui.js"
NEKO_UI_CSS = ROOT / "static" / "css" / "neko-ui.css"

# Mirrors the global rules in static/css/dark-mode.css that the slider must beat.
LEGACY_GLOBAL_RANGE_CSS = """
[data-theme="dark"] input[type="range"] { -webkit-appearance: none; appearance: none; background: transparent; }
[data-theme="dark"] input[type="range"]::-webkit-slider-runnable-track { background: #444; height: 6px; border-radius: 3px; }
[data-theme="dark"] button { color: #e0e0e0; }
"""


def _install(page: Page, *, dark: bool = False, legacy_rules: bool = True) -> None:
    page.set_content("<main id='host' style='width:240px;padding:20px'></main>")
    if dark:
        page.evaluate("document.documentElement.setAttribute('data-theme', 'dark')")
    # Same order as the templates: legacy global rules first, components after.
    if legacy_rules:
        page.add_style_tag(content=LEGACY_GLOBAL_RANGE_CSS)
    page.add_style_tag(path=str(NEKO_UI_CSS))
    page.add_script_tag(path=str(NEKO_UI))


@pytest.mark.frontend
def test_switch_is_a_native_checkbox_with_one_size(page: Page) -> None:
    _install(page)
    result = page.evaluate(
        """() => {
            window.__changes = [];
            const control = NekoUI.createSwitch({
                checked: false,
                className: 'legacy-hook',
                ariaLabel: 'Demo',
                onChange: (value) => window.__changes.push(value),
            });
            document.getElementById('host').appendChild(control.element);
            const rect = control.input.getBoundingClientRect();
            control.setChecked(true);
            const afterProgrammatic = window.__changes.slice();
            return {
                tag: control.input.tagName,
                type: control.input.type,
                role: control.input.getAttribute('role'),
                classes: control.input.className,
                label: control.input.getAttribute('aria-label'),
                width: rect.width,
                height: rect.height,
                checkedAfterSet: control.input.checked,
                afterProgrammatic,
            };
        }"""
    )
    assert result == {
        "tag": "INPUT",
        "type": "checkbox",
        "role": "switch",
        "classes": "nk-switch legacy-hook",
        "label": "Demo",
        "width": 56,
        "height": 26,
        "checkedAfterSet": True,
        # setChecked is for program-driven sync; only user input reports a change.
        "afterProgrammatic": [],
    }

    page.locator("input.nk-switch").click()
    assert page.evaluate("window.__changes") == [False]
    page.locator("input.nk-switch").focus()
    page.keyboard.press("Space")
    assert page.evaluate("window.__changes") == [False, True]


@pytest.mark.frontend
def test_disabled_switch_ignores_clicks(page: Page) -> None:
    _install(page)
    page.evaluate(
        """() => {
            window.__changes = [];
            const control = NekoUI.createSwitch({ onChange: (value) => window.__changes.push(value) });
            control.setDisabled(true);
            document.getElementById('host').appendChild(control.element);
        }"""
    )
    page.locator("input.nk-switch").click(force=True)
    assert page.evaluate("window.__changes") == []
    assert page.evaluate("document.querySelector('input.nk-switch').checked") is False


@pytest.mark.frontend
def test_slider_fill_follows_the_value_however_it_changes(page: Page) -> None:
    _install(page)
    result = page.evaluate(
        """() => {
            window.__inputs = [];
            window.__commits = [];
            const control = NekoUI.createSlider({
                min: 0, max: 200, step: 1, value: 50,
                onInput: (value) => window.__inputs.push(value),
                onChange: (value) => window.__commits.push(value),
            });
            const input = control.input;
            document.getElementById('host').appendChild(input);
            const fill = () => input.style.getPropertyValue('--p');
            const initial = fill();
            // Plain assignment, as legacy callers do (e.g. setSpeakerVolume).
            input.value = '100';
            const afterAssign = fill();
            control.setValue(150);
            const afterSetValue = fill();
            // Range widened after creation: the fill has to be recomputed.
            input.max = '300';
            control.refresh();
            const afterRangeChange = fill();
            control.setTone('boost');
            const toned = input.dataset.tone;
            control.setTone('');
            return {
                classes: input.className, initial, afterAssign, afterSetValue, afterRangeChange,
                toned, toneCleared: input.dataset.tone === undefined,
                value: input.value,
                silent: window.__inputs.length === 0 && window.__commits.length === 0,
            };
        }"""
    )
    assert result == {
        "classes": "nk-slider",
        "initial": "25%",
        "afterAssign": "50%",
        "afterSetValue": "75%",
        "afterRangeChange": "50%",
        "toned": "boost",
        "toneCleared": True,
        "value": "150",
        # Program-driven changes never call the user-input callbacks.
        "silent": True,
    }

    page.locator("input.nk-slider").focus()
    page.keyboard.press("ArrowRight")
    after_key = page.evaluate(
        """() => {
            const input = document.querySelector('input.nk-slider');
            return { value: input.value, fill: input.style.getPropertyValue('--p'),
                inputs: window.__inputs, commits: window.__commits };
        }"""
    )
    assert after_key["value"] == "151"
    assert after_key["fill"].startswith("50.3")
    assert after_key["inputs"] == [151]
    assert after_key["commits"] == [151]


@pytest.mark.frontend
def test_enhance_slider_adopts_an_existing_range_input_once(page: Page) -> None:
    _install(page)
    result = page.evaluate(
        """() => {
            const input = document.createElement('input');
            input.type = 'range';
            input.id = 'legacy-slider';
            input.min = '-12'; input.max = '12'; input.value = '0';
            document.getElementById('host').appendChild(input);
            const first = NekoUI.enhanceSlider(input);
            const second = NekoUI.enhanceSlider(input);
            input.value = '6';
            return { same: first === input && second === input, classes: input.className,
                id: input.id, fill: input.style.getPropertyValue('--p'), value: input.value };
        }"""
    )
    assert result == {
        "same": True,
        "classes": "nk-slider",
        "id": "legacy-slider",
        "fill": "75%",
        "value": "6",
    }


def _render_slider_and_button(page: Page, *, legacy_rules: bool) -> dict:
    _install(page, dark=True, legacy_rules=legacy_rules)
    metrics = page.evaluate(
        """() => {
            const host = document.getElementById('host');
            const slider = NekoUI.createSlider({ min: 0, max: 100, value: 40 }).input;
            const button = NekoUI.createButton({ label: 'Share', variant: 'secondary', block: true });
            host.appendChild(slider);
            host.appendChild(button);
            return {
                sliderHeight: slider.getBoundingClientRect().height,
                buttonClasses: button.className,
                buttonTag: button.tagName,
                buttonType: button.type,
                buttonWidth: Math.round(button.getBoundingClientRect().width),
                hostWidth: Math.round(host.clientWidth - 40),
                buttonHeight: button.getBoundingClientRect().height,
            };
        }"""
    )
    return {
        "metrics": metrics,
        "slider": page.locator("input.nk-slider").screenshot(),
        "button": page.locator("button.nk-btn").screenshot(),
    }


@pytest.mark.frontend
def test_components_keep_their_look_under_legacy_dark_mode_rules(page: Page) -> None:
    # dark-mode.css restyles every range input (flat #444 track) and every button's text colour.
    # The components must come out pixel-identical with and without those rules on the page.
    with_legacy = _render_slider_and_button(page, legacy_rules=True)
    without_legacy = _render_slider_and_button(page, legacy_rules=False)

    assert with_legacy["slider"] == without_legacy["slider"]
    assert with_legacy["button"] == without_legacy["button"]
    metrics = with_legacy["metrics"]
    assert metrics == without_legacy["metrics"]
    # 28px is the hit area (click and drag); the groove drawn inside it is 8px.
    assert metrics["sliderHeight"] == 28
    assert metrics["buttonClasses"] == "nk-btn nk-btn--secondary nk-btn--block"
    assert metrics["buttonTag"] == "BUTTON"
    assert metrics["buttonType"] == "button"
    assert metrics["buttonWidth"] == metrics["hostWidth"]
    assert metrics["buttonHeight"] == 40


@pytest.mark.frontend
def test_switch_reacts_to_hover_in_both_states(page: Page) -> None:
    # A switch that lights up on hover only while off reads as "dead" once it is on.
    _install(page)
    page.evaluate(
        """() => {
            const host = document.getElementById('host');
            const off = NekoUI.createSwitch({ checked: false, id: 'sw-off' });
            const on = NekoUI.createSwitch({ checked: true, id: 'sw-on' });
            off.element.style.margin = '12px';
            on.element.style.margin = '12px';
            host.appendChild(off.element);
            host.appendChild(on.element);
        }"""
    )

    def look(selector: str) -> dict:
        return page.evaluate(
            """(selector) => {
                const style = getComputedStyle(document.querySelector(selector));
                return { shadow: style.boxShadow, filter: style.filter };
            }""",
            selector,
        )

    for selector in ("#sw-off", "#sw-on"):
        page.mouse.move(0, 0)
        page.wait_for_timeout(350)
        resting = look(selector)
        page.locator(selector).hover()
        page.wait_for_timeout(350)
        hovered = look(selector)
        assert hovered != resting, selector
        assert hovered["shadow"] != "none", selector


def _scroll_hint_state(page: Page) -> dict:
    return page.evaluate(
        """() => {
            const scroller = document.getElementById('scroller');
            const hints = scroller.querySelectorAll(':scope > .nk-scrollhint');
            const fade = hints[0].firstElementChild;
            return {
                more: scroller.dataset.nkScrollMore,
                hintCount: hints.length,
                hintIsLast: scroller.lastElementChild === hints[0],
                // Distance between the fade's bottom edge and the scroller's bottom edge (inside the border).
                gap: Math.round(scroller.getBoundingClientRect().bottom - fade.getBoundingClientRect().bottom),
                fadeHeight: Math.round(fade.getBoundingClientRect().height),
                opacity: getComputedStyle(fade).opacity,
                hintHeight: hints[0].getBoundingClientRect().height,
            };
        }"""
    )


@pytest.mark.frontend
@pytest.mark.parametrize("padding_bottom", [0, 28])
def test_scroll_hint_shows_only_while_content_remains_below(page: Page, padding_bottom: int) -> None:
    _install(page)
    page.evaluate(
        """(paddingBottom) => {
            const scroller = document.createElement('div');
            scroller.id = 'scroller';
            scroller.style.cssText = `height:120px;overflow-y:auto;padding:0 0 ${paddingBottom}px 0;`;
            for (let i = 0; i < 6; i++) {
                const row = document.createElement('div');
                row.className = 'row';
                row.style.height = '50px';
                scroller.appendChild(row);
            }
            document.getElementById('host').appendChild(scroller);
            const first = NekoUI.attachScrollHint(scroller);
            const second = NekoUI.attachScrollHint(scroller);
            window.__sameHint = first === second;
        }""",
        padding_bottom,
    )
    assert page.evaluate("window.__sameHint") is True
    page.wait_for_function("document.getElementById('scroller').dataset.nkScrollMore === 'true'")
    page.wait_for_timeout(400)
    state = _scroll_hint_state(page)
    assert state == {
        "more": "true",
        "hintCount": 1,
        "hintIsLast": True,
        # Flush with the bottom edge even when the scroller has bottom padding.
        "gap": 0,
        "fadeHeight": 44,
        "opacity": "1",
        # Takes no room in the flow.
        "hintHeight": 0,
    }

    page.evaluate("document.getElementById('scroller').scrollTop = 99999")
    page.wait_for_function("document.getElementById('scroller').dataset.nkScrollMore === 'false'")
    page.wait_for_timeout(400)
    assert _scroll_hint_state(page)["opacity"] == "0"

    # Content added later: the hint moves back to the end and shows again.
    page.evaluate(
        """() => {
            const scroller = document.getElementById('scroller');
            const row = document.createElement('div');
            row.className = 'row';
            row.style.height = '200px';
            scroller.appendChild(row);
        }"""
    )
    page.wait_for_function("document.getElementById('scroller').dataset.nkScrollMore === 'true'")
    state = _scroll_hint_state(page)
    assert state["hintIsLast"] is True
    assert state["hintCount"] == 1

    # Content shrinks until nothing overflows: no hint.
    page.evaluate(
        """() => {
            const rows = document.querySelectorAll('#scroller > .row');
            rows.forEach((row, index) => { if (index > 0) row.remove(); });
        }"""
    )
    page.wait_for_function("document.getElementById('scroller').dataset.nkScrollMore === 'false'")


@pytest.mark.frontend
def test_scroll_hint_follows_a_row_that_grows_in_place(page: Page) -> None:
    # A collapsed section expanding changes scrollHeight without adding or removing children.
    # The scroller already overflows and sits at its end, so neither a new scrollbar nor a
    # scroll event can stand in for watching the rows themselves.
    _install(page)
    page.evaluate(
        """() => {
            const scroller = document.createElement('div');
            scroller.id = 'scroller';
            scroller.style.cssText = 'height:120px;overflow-y:scroll;';
            for (const id of ['row', 'tail']) {
                const row = document.createElement('div');
                row.id = id;
                row.style.height = '100px';
                scroller.appendChild(row);
            }
            document.getElementById('host').appendChild(scroller);
            NekoUI.attachScrollHint(scroller);
            scroller.scrollTop = 99999;
        }"""
    )
    page.wait_for_function("document.getElementById('scroller').dataset.nkScrollMore === 'false'")
    # Let the callbacks queued by attaching (first frame, first observer reports) drain,
    # otherwise one of them re-checks after the row grows and hides a missing row observer.
    page.wait_for_timeout(300)
    page.evaluate("document.getElementById('tail').style.height = '400px'")
    page.wait_for_function("document.getElementById('scroller').dataset.nkScrollMore === 'true'")


@pytest.mark.frontend
def test_play_leave_runs_the_exit_animation_then_calls_done_once(page: Page) -> None:
    _install(page)
    page.evaluate(
        """() => {
            const panel = document.createElement('div');
            panel.id = 'panel';
            panel.style.cssText = 'width:120px;height:60px;background:#888';
            document.getElementById('host').appendChild(panel);
            window.__done = 0;
            NekoUI.playLeave(panel, () => { window.__done += 1; panel.remove(); });
            window.__during = {
                done: window.__done,
                connected: panel.isConnected,
                leaving: panel.classList.contains('nk-surface-leave'),
                animation: getComputedStyle(panel).animationName,
                // A surface on its way out must not take clicks meant for what is under it.
                pointerEvents: getComputedStyle(panel).pointerEvents,
            };
        }"""
    )
    assert page.evaluate("window.__during") == {
        "done": 0,
        "connected": True,
        "leaving": True,
        "animation": "nk-surface-out",
        "pointerEvents": "none",
    }
    page.wait_for_function("window.__done >= 1")
    # Both animationend and the safety timeout fire; done must still run once.
    page.wait_for_timeout(450)
    assert page.evaluate("window.__done") == 1
    assert page.evaluate("document.getElementById('panel')") is None


@pytest.mark.frontend
def test_play_leave_finishes_at_once_when_there_is_nothing_to_animate(page: Page) -> None:
    _install(page)
    result = page.evaluate(
        """() => {
            const calls = [];
            const detached = document.createElement('div');
            NekoUI.playLeave(detached, () => calls.push('detached'));
            NekoUI.playLeave(null, () => calls.push('null'));
            return { calls, classAdded: detached.classList.contains('nk-surface-leave') };
        }"""
    )
    assert result == {"calls": ["detached", "null"], "classAdded": False}


@pytest.mark.frontend
def test_reduced_motion_skips_exit_animation_and_ghost(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    _install(page)
    result = page.evaluate(
        """() => {
            const panel = document.createElement('div');
            panel.style.cssText = 'width:120px;height:60px';
            document.getElementById('host').appendChild(panel);
            let done = 0;
            NekoUI.playLeave(panel, () => { done += 1; });
            const ghost = NekoUI.leaveGhost(panel);
            return { doneSynchronously: done, ghost: ghost === null, ghosts: document.querySelectorAll('[data-nk-ghost]').length };
        }"""
    )
    assert result == {"doneSynchronously": 1, "ghost": True, "ghosts": 0}


@pytest.mark.frontend
def test_leave_ghost_stands_in_for_a_surface_removed_by_legacy_code(page: Page) -> None:
    _install(page)
    page.evaluate(
        """() => {
            const panel = document.createElement('div');
            panel.id = 'legacy-panel';
            panel.className = 'legacy-subwindow nk-surface-enter';
            panel.setAttribute('data-owner', 'popup-1');
            panel.style.cssText = 'position:fixed;left:60px;top:40px;width:160px;height:90px;background:#777';
            panel.innerHTML = '<button id="inner-button">x</button><span id="inner-label">label</span>';
            document.body.appendChild(panel);
        }"""
    )
    # Let the entrance finish: mid-entrance the panel is still shifted and scaled,
    # and the stand-in is placed where the panel is actually drawn.
    page.wait_for_timeout(750)
    result = page.evaluate(
        """() => {
            const panel = document.getElementById('legacy-panel');
            const ghost = NekoUI.leaveGhost(panel, { stripAttributes: ['data-owner'], stripClasses: ['legacy-subwindow'] });
            // Legacy code removes the real one right away, as it always did.
            panel.remove();
            const r = ghost.getBoundingClientRect();
            return {
                rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
                isClone: ghost !== panel,
                marked: ghost.hasAttribute('data-nk-ghost'),
                hidden: ghost.getAttribute('aria-hidden'),
                inert: ghost.inert,
                pointerEvents: getComputedStyle(ghost).pointerEvents,
                // Nothing business code looks elements up by may survive on the stand-in.
                idsLeft: [ghost].concat(Array.from(ghost.querySelectorAll('*'))).filter((n) => n.id).length,
                foundById: !!document.getElementById('legacy-panel') || !!document.getElementById('inner-button'),
                foundByOwner: document.querySelectorAll('[data-owner="popup-1"]').length,
                foundByClass: document.querySelectorAll('.legacy-subwindow').length,
                replaysEntrance: ghost.classList.contains('nk-surface-enter'),
                leaving: ghost.classList.contains('nk-surface-leave'),
                text: ghost.textContent,
            };
        }"""
    )
    assert result == {
        "rect": [60, 40, 160, 90],
        "isClone": True,
        "marked": True,
        "hidden": "true",
        "inert": True,
        "pointerEvents": "none",
        "idsLeft": 0,
        "foundById": False,
        "foundByOwner": 0,
        "foundByClass": 0,
        "replaysEntrance": False,
        "leaving": True,
        "text": "xlabel",
    }
    # The stand-in cleans itself up.
    page.wait_for_function("document.querySelectorAll('[data-nk-ghost]').length === 0")


@pytest.mark.frontend
def test_leave_ghost_ignores_a_surface_that_is_not_showing(page: Page) -> None:
    _install(page)
    result = page.evaluate(
        """() => {
            const hidden = document.createElement('div');
            hidden.style.display = 'none';
            document.body.appendChild(hidden);
            const detached = document.createElement('div');
            return {
                hidden: NekoUI.leaveGhost(hidden),
                detached: NekoUI.leaveGhost(detached),
                none: NekoUI.leaveGhost(null),
                ghosts: document.querySelectorAll('[data-nk-ghost]').length,
            };
        }"""
    )
    assert result == {"hidden": None, "detached": None, "none": None, "ghosts": 0}


def _build_scroller(page: Page, *, layout: str, content_height: int, height: int = 120) -> None:
    # layout: "block", or "flex" (a column with an 8px row gap, like the voice sub-windows).
    page.evaluate(
        """([layout, contentHeight, height]) => {
            const old = document.getElementById('scroller');
            if (old) old.remove();
            const scroller = document.createElement('div');
            scroller.id = 'scroller';
            scroller.style.cssText = `height:${height}px;overflow-y:auto;`
                + (layout === 'flex' ? 'display:flex;flex-direction:column;gap:8px;' : '');
            const row = document.createElement('div');
            row.id = 'row';
            row.style.cssText = `height:${contentHeight}px;flex:none;`;
            scroller.appendChild(row);
            document.getElementById('host').appendChild(scroller);
            window.__before = { scrollHeight: scroller.scrollHeight, clientHeight: scroller.clientHeight };
            NekoUI.attachScrollHint(scroller);
        }""",
        [layout, content_height, height],
    )
    # First frame and first observer reports.
    page.wait_for_timeout(300)


@pytest.mark.frontend
@pytest.mark.parametrize("layout", ["block", "flex"])
def test_scroll_hint_stays_away_when_everything_fits(page: Page, layout: str) -> None:
    # Content that exactly fills the scroller: no hint, and attaching the hint must not
    # itself create anything to scroll (it once did, and then reported its own overflow).
    _install(page)
    _build_scroller(page, layout=layout, content_height=120)
    result = page.evaluate(
        """() => {
            const scroller = document.getElementById('scroller');
            scroller.dispatchEvent(new Event('scroll'));
            return {
                before: window.__before,
                scrollHeight: scroller.scrollHeight,
                clientHeight: scroller.clientHeight,
                more: scroller.dataset.nkScrollMore,
            };
        }"""
    )
    assert result == {
        "before": {"scrollHeight": 120, "clientHeight": 120},
        "scrollHeight": 120,
        "clientHeight": 120,
        "more": "false",
    }


@pytest.mark.frontend
@pytest.mark.parametrize("layout", ["block", "flex"])
@pytest.mark.parametrize("hidden, expected", [(6, "false"), (11, "false"), (12, "true"), (40, "true")])
def test_scroll_hint_needs_a_meaningful_amount_hidden(page: Page, layout: str, hidden: int, expected: str) -> None:
    # A few pixels cut off are not worth a 44px fade over the last row.
    _install(page)
    _build_scroller(page, layout=layout, content_height=120 + hidden)
    assert page.evaluate("document.getElementById('scroller').dataset.nkScrollMore") == expected
    # Whatever the verdict, the hint adds nothing to the scrollable height.
    assert page.evaluate("document.getElementById('scroller').scrollHeight") == 120 + hidden


@pytest.mark.frontend
def test_scroll_hint_arrow_scrolls_down_when_clicked(page: Page) -> None:
    _install(page)
    _build_scroller(page, layout="block", content_height=600)
    page.evaluate(
        """() => {
            window.__scrollerClicks = 0;
            document.getElementById('scroller').addEventListener('click', () => { window.__scrollerClicks += 1; });
        }"""
    )
    page.wait_for_function("document.getElementById('scroller').dataset.nkScrollMore === 'true'")
    page.wait_for_timeout(300)
    arrow = page.locator("#scroller .nk-scrollhint__more")
    assert arrow.evaluate("el => getComputedStyle(el).cursor") == "pointer"
    arrow.click()
    # Most of one screenful (80% of 120px), animated.
    page.wait_for_function("document.getElementById('scroller').scrollTop >= 96", timeout=3000)
    page.wait_for_timeout(400)
    assert page.evaluate("document.getElementById('scroller').scrollTop") == 96
    # Paging is not a click on whatever row sits under the fade.
    assert page.evaluate("window.__scrollerClicks") == 0

    # At the end the hint is gone and its arrow no longer takes the pointer.
    page.evaluate("document.getElementById('scroller').scrollTop = 99999")
    page.wait_for_function("document.getElementById('scroller').dataset.nkScrollMore === 'false'")
    assert arrow.evaluate("el => getComputedStyle(el).pointerEvents") == "none"


@pytest.mark.frontend
def test_scroll_hint_fade_lets_clicks_through_to_content(page: Page) -> None:
    # Only the small arrow takes the pointer; the row under the rest of the fade stays clickable.
    _install(page)
    _build_scroller(page, layout="block", content_height=600)
    page.wait_for_function("document.getElementById('scroller').dataset.nkScrollMore === 'true'")
    hit = page.evaluate(
        """() => {
            const scroller = document.getElementById('scroller');
            const r = scroller.getBoundingClientRect();
            // Inside the fade, well to the left of the centred arrow.
            const target = document.elementFromPoint(r.left + 12, r.bottom - 10);
            return target && target.id;
        }"""
    )
    assert hit == "row"


@pytest.mark.frontend
def test_surface_entrance_does_not_change_the_measured_size(page: Page) -> None:
    # Legacy placement code measures a panel while it is still entering. An entrance that
    # scales the panel made it read short and got it clamped, cutting its last row off.
    _install(page)
    sizes = page.evaluate(
        """() => {
            const panel = document.createElement('div');
            panel.className = 'nk-surface-enter';
            panel.style.cssText = 'position:fixed;left:40px;top:40px;width:200px;height:157px;background:#888';
            // What the placement helper does before measuring.
            panel.style.transform = 'none';
            document.body.appendChild(panel);
            const r = panel.getBoundingClientRect();
            return { animation: getComputedStyle(panel).animationName, width: r.width, height: r.height };
        }"""
    )
    # By day the entrance is nk-rise alone; the second slot is the night theme's extra animation.
    assert sizes == {"animation": "nk-rise, none", "width": 200, "height": 157}


TRACK_SETUP = """(config) => {
    window.__changes = [];
    const control = NekoUI.createTrack(Object.assign({
        ariaLabel: 'Demo',
        onChange: (value) => window.__changes.push(value),
    }, config));
    document.getElementById('host').appendChild(control.element);
    window.__track = control;
}"""

TRACK_STATE = """() => {
    const root = window.__track.element;
    const stops = Array.from(root.querySelectorAll('button'));
    return {
        role: root.getAttribute('role'),
        checked: stops.map((stop) => stop.getAttribute('aria-checked')),
        passed: stops.map((stop) => stop.getAttribute('data-passed')),
        tabbable: stops.map((stop) => stop.tabIndex),
        at: Number(root.style.getPropertyValue('--nk-track-at')),
        count: root.style.getPropertyValue('--nk-track-n'),
        markerHidden: root.querySelector('.nk-track__custom').hidden,
        preset: window.__track.isPreset(),
        changes: window.__changes.slice(),
    };
}"""

THREE_STOPS = [
    {"value": "low", "label": "Low"},
    {"value": "mid", "label": "Mid"},
    {"value": "high", "label": "High"},
]


@pytest.mark.frontend
def test_track_marks_the_chosen_stop_and_reports_only_user_changes(page: Page) -> None:
    _install(page)
    page.evaluate(TRACK_SETUP, {"options": THREE_STOPS, "value": "mid"})
    assert page.evaluate(TRACK_STATE) == {
        "role": "radiogroup",
        "checked": ["false", "true", "false"],
        # Stops before the chosen one sit on the filled part of the line.
        "passed": ["true", "false", "false"],
        "tabbable": [-1, 0, -1],
        "at": 1,
        "count": "3",
        "markerHidden": True,
        "preset": True,
        "changes": [],
    }

    page.evaluate("window.__track.setValue('high')")
    state = page.evaluate(TRACK_STATE)
    assert state["checked"] == ["false", "false", "true"]
    # setValue is for program-driven sync; only user input reports a change.
    assert state["changes"] == []

    page.locator(".nk-track > button").first.click()
    state = page.evaluate(TRACK_STATE)
    assert state["checked"] == ["true", "false", "false"]
    assert state["passed"] == ["false", "false", "false"]
    assert state["changes"] == ["low"]


@pytest.mark.frontend
def test_track_shows_a_marker_for_a_number_between_two_stops(page: Page) -> None:
    _install(page)
    # Descending values, like "seconds between proactive chats": fewer seconds means more often.
    options = [{"value": 60, "label": "Rarely"}, {"value": 15, "label": "Normal"}, {"value": 10, "label": "Often"}]
    page.evaluate(TRACK_SETUP, {"options": options, "value": 30})
    state = page.evaluate(TRACK_STATE)
    assert state["checked"] == ["false", "false", "false"]
    assert state["preset"] is False
    assert state["markerHidden"] is False
    assert state["at"] == pytest.approx(2 / 3)
    assert state["passed"] == ["true", "false", "false"]
    # With no stop chosen the first one is the keyboard entry point.
    assert state["tabbable"] == [0, -1, -1]

    # A value outside every pair of stops has no place on the line: no marker, nothing filled.
    page.evaluate("window.__track.setValue(500)")
    state = page.evaluate(TRACK_STATE)
    assert state["markerHidden"] is True
    assert state["at"] == 0
    assert state["passed"] == ["false", "false", "false"]


@pytest.mark.frontend
def test_track_arrow_keys_move_the_choice(page: Page) -> None:
    _install(page)
    page.evaluate(TRACK_SETUP, {"options": THREE_STOPS, "value": "mid"})
    page.locator(".nk-track > button[aria-checked='true']").focus()
    page.keyboard.press("ArrowRight")
    state = page.evaluate(TRACK_STATE)
    assert state["checked"] == ["false", "false", "true"]
    assert state["changes"] == ["high"]
    assert page.evaluate("document.activeElement === window.__track.element.querySelectorAll('button')[2]") is True

    # Already at the last stop: stays there.
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowLeft")
    state = page.evaluate(TRACK_STATE)
    assert state["checked"] == ["false", "true", "false"]


@pytest.mark.frontend
def test_unordered_track_has_no_filled_segment(page: Page) -> None:
    _install(page)
    options = [{"value": "light", "label": "Day"}, {"value": "dark", "label": "Night"}]
    page.evaluate(TRACK_SETUP, {"options": options, "value": "dark", "ordered": False})
    state = page.evaluate(TRACK_STATE)
    assert state["checked"] == ["false", "true"]
    assert state["passed"] == ["false", "false"]
    assert page.evaluate("getComputedStyle(window.__track.element, '::after').display") == "none"


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("dark", "lit", "ink"),
    [
        (False, ["rgb(64, 197, 241)", "rgb(217, 182, 216)"], "rgb(255, 255, 255)"),
        (True, ["rgb(255, 208, 116)", "rgb(243, 179, 184)"], "rgb(28, 26, 61)"),
    ],
)
def test_primary_button_grows_a_star_from_its_square_top_right_corner(
    page: Page, dark: bool, lit: list[str], ink: str
) -> None:
    _install(page, dark=dark)
    result = page.evaluate(
        """() => {
            const button = NekoUI.createButton({ label: 'Save', variant: 'primary' });
            document.getElementById('host').appendChild(button);
            const own = getComputedStyle(button);
            const star = getComputedStyle(button, '::after');
            return {
                topRight: own.borderTopRightRadius,
                topLeft: parseFloat(own.borderTopLeftRadius) > 0,
                fill: own.backgroundImage,
                ink: own.color,
                starFill: star.backgroundImage.startsWith('linear-gradient('),
                starAnimation: star.animationName,
                size: [star.width, star.height],
                // Offsets are from the padding box; the border is 1.5px wide.
                offset: [star.top, star.right],
            };
        }"""
    )
    # "Lit" is drawn one way in each theme: a left-to-right gradient (blue to pink by day, gold to pink at
    # night) with the theme's on-lit ink on top.
    assert result.pop("fill") == f"linear-gradient(90deg, {lit[0]}, {lit[1]})"
    assert result == {
        "topRight": "0px",
        "topLeft": True,
        "ink": ink,
        # The corner star has its own gradient and stays still until the button is lit by a user action.
        "starFill": True,
        "starAnimation": "none",
        "size": ["18px", "18px"],
        # Centred on the outer corner: half the star plus the border width.
        "offset": ["-10.5px", "-10.5px"],
    }


@pytest.mark.frontend
def test_switch_knob_carries_a_paw_only_while_on(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    _install(page)
    result = page.evaluate(
        """async () => {
            const control = NekoUI.createSwitch({ checked: false });
            document.getElementById('host').appendChild(control.element);
            const probe = document.createElement('i');
            probe.style.color = 'var(--nk-pink)';
            document.body.appendChild(probe);
            const pink = getComputedStyle(probe).color;
            // The paw is a layer over the knob: its shape is a mask, its colour is --nk-pink.
            const paw = () => {
                const own = getComputedStyle(control.input, '::before');
                return { shown: own.opacity, pink: own.backgroundColor === pink, masked: own.maskImage.startsWith('url("data:image/svg+xml') };
            };
            const off = paw();
            control.setChecked(true);
            await new Promise((resolve) => setTimeout(resolve, 60));
            return { off, on: paw() };
        }"""
    )
    assert result == {
        "off": {"shown": "0", "pink": True, "masked": True},
        "on": {"shown": "1", "pink": True, "masked": True},
    }


@pytest.mark.frontend
def test_paw_mark_is_one_box_that_fills_when_the_checkbox_before_it_is_on(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    _install(page)
    result = page.evaluate(
        """async () => {
            const host = document.getElementById('host');
            host.innerHTML = '<label><input type="checkbox" id="box"><i class="nk-pawmark"></i>Topic</label>';
            const box = document.getElementById('box');
            const mark = host.querySelector('.nk-pawmark');
            const read = () => {
                const own = getComputedStyle(mark);
                return {
                    size: [own.width, own.height],
                    // One layer: the lit gradient, 0 by 0 while off, spreading out from the middle to the full box.
                    filled: own.backgroundSize === '100% 100%',
                    paw: getComputedStyle(mark, '::after').opacity,
                };
            };
            // The fill is a transition whose length is a theme variable: wait for it rather than a fixed time.
            const settle = async () => {
                await new Promise((resolve) => setTimeout(resolve, 30));
                await Promise.all(mark.getAnimations({ subtree: true }).map((animation) => animation.finished.catch(() => {})));
            };
            await settle();
            const off = read();
            box.checked = true;
            await settle();
            const on = read();
            return { off, on };
        }"""
    )
    # Off and on are the same box (so it reads as something you can tick); only the fill and the paw change.
    assert result == {
        "off": {"size": ["20px", "20px"], "filled": False, "paw": "0"},
        "on": {"size": ["20px", "20px"], "filled": True, "paw": "1"},
    }


CHECK_SETUP = """(options) => {
    window.__changes = [];
    const grid = document.createElement('div');
    grid.className = 'nk-checks';
    grid.style.width = '640px';
    window.__checks = options.map((entry) => {
        const control = NekoUI.createCheck(Object.assign({}, entry, {
            onChange: (checked) => window.__changes.push([entry.title, checked]),
        }));
        grid.appendChild(control.element);
        return control;
    });
    document.getElementById('host').appendChild(grid);
}"""


@pytest.mark.frontend
def test_check_cell_toggles_from_anywhere_inside_it_and_reports_once(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    _install(page)
    page.evaluate(CHECK_SETUP, [{"title": "Bubble", "hint": "A short note."}, {"title": "Tracking"}])
    cell = page.locator(".nk-check").first
    box = cell.bounding_box()
    assert box is not None
    # Far right end of the cell, well away from the 20px box: the whole cell is the target.
    page.mouse.move(box["x"] + box["width"] - 6, box["y"] + box["height"] - 6)
    page.wait_for_timeout(80)
    hovered = page.evaluate(
        "() => getComputedStyle(window.__checks[0].element).backgroundColor !== 'rgba(0, 0, 0, 0)'"
    )
    page.mouse.down()
    page.mouse.up()
    # The fill spreads over a theme-defined time (about half a second by day): let it finish.
    page.wait_for_timeout(750)
    after_click = page.evaluate(
        """() => ({
            checked: window.__checks[0].input.checked,
            other: window.__checks[1].input.checked,
            changes: window.__changes,
            filled: getComputedStyle(window.__checks[0].element.querySelector('.nk-pawmark')).backgroundSize === '100% 100%',
        })"""
    )
    # Setting the value from code does not report a change (that is for user actions).
    page.evaluate("() => window.__checks[0].setChecked(false)")
    # The click left focus on the first cell: Tab moves to the second one, Space ticks it.
    page.keyboard.press("Tab")
    page.keyboard.press("Space")
    after_key = page.evaluate(
        """() => ({
            focused: document.activeElement === window.__checks[1].input,
            checked: window.__checks[1].input.checked,
            changes: window.__changes,
            outline: getComputedStyle(window.__checks[1].element).outlineStyle,
        })"""
    )
    assert hovered is True
    assert after_click == {"checked": True, "other": False, "changes": [["Bubble", True]], "filled": True}
    assert after_key == {
        "focused": True,
        "checked": True,
        "changes": [["Bubble", True], ["Tracking", True]],
        "outline": "solid",
    }


@pytest.mark.frontend
def test_disabled_check_cell_ignores_clicks(page: Page) -> None:
    _install(page)
    page.evaluate(CHECK_SETUP, [{"title": "Fullscreen", "disabled": True}])
    page.locator(".nk-check").first.click(force=True)
    result = page.evaluate(
        """() => ({
            checked: window.__checks[0].input.checked,
            changes: window.__changes,
            aria: window.__checks[0].element.getAttribute('aria-disabled'),
        })"""
    )
    assert result == {"checked": False, "changes": [], "aria": "true"}


@pytest.mark.frontend
def test_check_cells_pair_up_and_a_long_note_takes_its_own_line(page: Page) -> None:
    _install(page)
    long_note = "x" * 120
    page.evaluate(
        CHECK_SETUP,
        [{"title": "A", "hint": "short"}, {"title": "B"}, {"title": "C"}, {"title": "D", "hint": long_note}],
    )
    result = page.evaluate(
        """() => window.__checks.map((control) => {
            const r = control.element.getBoundingClientRect();
            return { top: Math.round(r.top), width: Math.round(r.width), wide: control.element.classList.contains('nk-check--wide') };
        })"""
    )
    tops = [entry["top"] for entry in result]
    # A and B share a line; C is alone on its line and stretches across it; D has a long note and takes a full line.
    assert tops[0] == tops[1] < tops[2] < tops[3]
    assert result[0]["width"] == result[1]["width"] == 316
    assert result[2]["width"] == result[3]["width"] == 640
    assert [entry["wide"] for entry in result] == [False, False, False, True]


@pytest.mark.frontend
def test_track_can_be_dragged_and_reports_once_on_release(page: Page) -> None:
    _install(page)
    page.evaluate(TRACK_SETUP, {"options": THREE_STOPS, "value": "low"})
    centers = page.evaluate(
        """() => Array.from(window.__track.element.querySelectorAll('button')).map((stop) => {
            const r = stop.getBoundingClientRect();
            return [r.left + r.width / 2, r.top + r.height / 2];
        })"""
    )
    page.mouse.move(*centers[0])
    page.mouse.down()
    page.mouse.move(*centers[1], steps=4)
    mid = page.evaluate(TRACK_STATE)
    # While held, the star follows to the nearest stop but nothing is reported yet.
    assert mid["checked"] == ["false", "true", "false"]
    assert mid["changes"] == []
    assert page.evaluate("window.__track.element.getAttribute('data-dragging')") == "true"
    page.mouse.move(*centers[2], steps=4)
    page.mouse.up()
    done = page.evaluate(TRACK_STATE)
    assert done["checked"] == ["false", "false", "true"]
    assert done["changes"] == ["high"]
    assert page.evaluate("window.__track.element.hasAttribute('data-dragging')") is False

    # Pressing and releasing on the stop that is already chosen changes nothing and reports nothing.
    page.mouse.click(*centers[2])
    assert page.evaluate(TRACK_STATE)["changes"] == ["high"]


@pytest.mark.frontend
def test_ears_are_decoration_only(page: Page) -> None:
    _install(page)
    result = page.evaluate(
        """() => {
            const ears = NekoUI.createEars();
            document.getElementById('host').appendChild(ears);
            const style = getComputedStyle(ears);
            return {
                hidden: ears.getAttribute('aria-hidden'),
                position: style.position,
                pointerEvents: style.pointerEvents,
                parts: ears.querySelectorAll('.nk-ears__ear').length,
            };
        }"""
    )
    assert result == {"hidden": "true", "position": "absolute", "pointerEvents": "none", "parts": 2}


# --- No scrollbar may flash while a surface is opening ---------------------------------------
# A child that enters with a transform (nk-rise comes up from 8px below) counts toward its scroll
# container's content height while it is displaced, so a container whose content fits exactly
# overflows for the length of the entrance and its scrollbar flashes. A visible flash like this
# is a defect. Rule: such a container holds overflow: hidden until the entrance is over.

AVATAR_MENU_CSS = ROOT / "static" / "css" / "neko-avatar-menu.css"

# Counts the painted frames in which `target` would draw a scrollbar. Sampling happens after each
# frame is painted (a message posted from requestAnimationFrame), so states that page scripts fix
# up before the next paint are not counted.
WATCH_SCROLLBAR = """(build) => new Promise((resolve) => {
    const target = (0, eval)(build)();
    let frames = 0;
    let flashed = 0;
    let worst = 0;
    const started = performance.now();
    const channel = new MessageChannel();
    channel.port1.onmessage = () => {
        frames += 1;
        const over = target.scrollHeight - target.clientHeight;
        const overflowY = getComputedStyle(target).overflowY;
        if (over > 0 && (overflowY === 'auto' || overflowY === 'scroll')) {
            flashed += 1;
            worst = Math.max(worst, over);
        }
        if (performance.now() - started < 950) requestAnimationFrame(() => channel.port2.postMessage(0));
        else resolve({ frames, flashed, worst, overflowAfter: getComputedStyle(target).overflowY, restOver: target.scrollHeight - target.clientHeight });
    };
    requestAnimationFrame(() => channel.port2.postMessage(0));
})"""

BUILD_SETTLE_BOX = """() => {
    const box = document.createElement('div');
    box.className = %s;
    box.style.cssText = 'width:200px;height:100px;overflow:hidden auto';
    const child = document.createElement('div');
    child.style.cssText = 'height:100px;animation:nk-rise 300ms both';
    box.appendChild(child);
    document.getElementById('host').appendChild(box);
    return box;
}"""

BUILD_QUICK_PANEL = """() => {
    const popup = document.createElement('div');
    popup.style.cssText = 'display:flex;flex-direction:column;position:fixed;left:20px;top:20px;width:300px';
    const quick = document.createElement('div');
    quick.className = 'nk nk-quick';
    %s
    for (let i = 0; i < 3; i += 1) {
        const row = document.createElement('div');
        row.style.height = '50px';
        quick.appendChild(row);
    }
    const tiles = document.createElement('div');
    tiles.className = 'nk-quick__tiles';
    for (let i = 0; i < 6; i += 1) {
        const tile = document.createElement('button');
        tile.className = 'nk-tile';
        tile.style.height = '68px';
        tiles.appendChild(tile);
    }
    quick.appendChild(tiles);
    popup.appendChild(quick);
    document.getElementById('host').appendChild(popup);
    return quick;
}"""


@pytest.mark.frontend
def test_scroll_settle_keeps_the_scrollbar_away_while_children_enter(page: Page) -> None:
    _install(page)
    held = page.evaluate(WATCH_SCROLLBAR, BUILD_SETTLE_BOX % "'nk-scroll-settle'")
    assert held["frames"] > 20
    assert held["flashed"] == 0
    # Once the entrance is over the container scrolls again as usual.
    assert held["overflowAfter"] == "auto"
    assert held["restOver"] == 0


@pytest.mark.frontend
def test_a_scroll_container_without_scroll_settle_does_flash(page: Page) -> None:
    # The control for the test above: the same box without the class overflows while its child rises.
    # If this stops failing the way it does, the test above no longer proves anything.
    _install(page)
    bare = page.evaluate(WATCH_SCROLLBAR, BUILD_SETTLE_BOX % "''")
    assert bare["flashed"] > 0
    # The child rises from --nk-rise-shift below its place (14px by day).
    assert bare["worst"] == pytest.approx(14, abs=1)
    assert bare["restOver"] == 0


@pytest.mark.frontend
def test_quick_panel_shows_no_scrollbar_while_it_opens(page: Page) -> None:
    _install(page)
    page.add_style_tag(path=str(AVATAR_MENU_CSS))
    opened = page.evaluate(WATCH_SCROLLBAR, BUILD_QUICK_PANEL % "")
    assert opened["frames"] > 20
    assert opened["flashed"] == 0, opened
    assert opened["overflowAfter"] == "auto"
    assert opened["restOver"] == 0


@pytest.mark.frontend
def test_quick_panel_would_flash_without_its_scroll_settle(page: Page) -> None:
    # Control: with the hold switched off, the rows rising from 8px below overflow the 6px of padding.
    _install(page)
    page.add_style_tag(path=str(AVATAR_MENU_CSS))
    bare = page.evaluate(WATCH_SCROLLBAR, BUILD_QUICK_PANEL % "quick.style.animation = 'none';")
    assert bare["flashed"] > 0
    assert bare["restOver"] == 0


@pytest.mark.frontend
def test_scroll_hint_arrives_with_its_panel_and_fades_only_on_later_changes(page: Page) -> None:
    # The hint is part of the panel: when the panel opens it must already be there, riding the
    # panel's own entrance. It used to run its own 220ms fade and show up after the panel had
    # finished appearing. Later changes (scrolling to the end and back) still fade.
    _install(page)
    result = page.evaluate(
        """async () => {
            const panel = document.createElement('div');
            panel.style.display = 'none';
            const scroller = document.createElement('div');
            scroller.style.cssText = 'height:100px;overflow:hidden auto';
            const tall = document.createElement('div');
            tall.style.height = '400px';
            scroller.appendChild(tall);
            panel.appendChild(scroller);
            document.getElementById('host').appendChild(panel);
            NekoUI.attachScrollHint(scroller);
            const fade = scroller.querySelector('.nk-scrollhint__fade');
            const frames = () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
            const opacity = () => Number(getComputedStyle(fade).opacity);
            await frames();
            const whileClosed = opacity();
            panel.style.display = 'block';
            await frames();
            const onOpen = opacity();
            scroller.scrollTop = scroller.scrollHeight;
            await pause(70);
            const whileLeaving = opacity();
            await pause(320);
            const gone = opacity();
            scroller.scrollTop = 0;
            await pause(70);
            const whileReturning = opacity();
            // Closing and opening again counts as a new opening.
            panel.style.display = 'none';
            await frames();
            panel.style.display = 'block';
            await frames();
            const onReopen = opacity();
            return { whileClosed, onOpen, whileLeaving, gone, whileReturning, onReopen };
        }"""
    )
    assert result["whileClosed"] == 0
    assert result["onOpen"] == 1
    assert 0 < result["whileLeaving"] < 1
    assert result["gone"] == 0
    assert 0 < result["whileReturning"] < 1
    assert result["onReopen"] == 1


@pytest.mark.frontend
def test_marquee_keeps_long_text_on_one_line_and_scrolls_it_only_while_its_row_is_hovered(page: Page) -> None:
    # Text of unknown length (a device name) must not wrap and push the layout around: one line,
    # an ellipsis, and the rest scrolls into view while the pointer is on the row.
    _install(page)
    page.evaluate(
        """() => {
            const host = document.getElementById('host');
            const make = (id, value) => {
                const row = document.createElement('div');
                row.id = id;
                row.style.cssText = 'width:160px;padding:8px;font:13px/1.35 sans-serif';
                const text = document.createElement('span');
                text.textContent = value;
                row.appendChild(text);
                host.appendChild(row);
                NekoUI.attachMarquee(text, row);
                return text;
            };
            window.__long = make('long-row', 'Microphone (2- Yeti Classic) (046d:0ab7)');
            window.__short = make('short-row', 'Default');
        }"""
    )
    read = """() => {
        const text = window.__long;
        const style = getComputedStyle(text);
        return {
            oneLine: text.getBoundingClientRect().height < 24,
            ellipsis: style.textOverflow,
            scrolling: text.getAttribute('data-nk-marquee'),
            distance: text.style.getPropertyValue('--nk-marquee-distance'),
            indent: parseFloat(style.textIndent),
            overflow: text.scrollWidth - text.clientWidth,
        };
    }"""
    idle = page.evaluate(read)
    page.hover("#long-row")
    page.wait_for_timeout(500)
    hovered = page.evaluate(read)
    page.hover("#short-row")
    page.wait_for_timeout(100)
    left = page.evaluate(read)
    short_scrolls = page.evaluate("() => window.__short.getAttribute('data-nk-marquee')")
    # The caller may replace the text later (a different device is picked): scrolling still works.
    page.evaluate("() => { window.__long.textContent = 'Speakers (Realtek High Definition Audio Device)'; }")
    page.hover("#long-row")
    page.wait_for_timeout(100)
    after_update = page.evaluate(read)

    assert idle["oneLine"] is True and idle["ellipsis"] == "ellipsis" and idle["scrolling"] is None
    assert idle["overflow"] > 6
    assert hovered["scrolling"] == "true"
    assert hovered["distance"] == f"{idle['overflow'] + 28}px"
    assert hovered["indent"] < -10 and hovered["oneLine"] is True and hovered["ellipsis"] == "clip"
    assert left["scrolling"] is None and left["indent"] == 0 and left["ellipsis"] == "ellipsis"
    assert short_scrolls is None
    assert after_update["scrolling"] == "true" and after_update["oneLine"] is True


@pytest.mark.frontend
def test_any_text_cut_off_by_an_ellipsis_scrolls_while_its_row_is_hovered(page: Page) -> None:
    # Nothing is attached to these rows: loading neko-ui.js is enough. However a page lays out a name
    # (a block, a flex item sharing the row, an inline-block, a clip box), nothing may move when it scrolls.
    _install(page)
    page.evaluate(
        """() => {
            const name = 'A character with quite a long name that does not fit';
            const cut = 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;';
            document.getElementById('host').innerHTML = `
                <ul style="width:160px;margin:0;padding:0;list-style:none;font:13px/1.35 sans-serif">
                    <li id="block"><div class="name" title="${name}" style="${cut}">${name}</div></li>
                    <li id="flex" title="Press to open" style="display:flex"><span class="name" style="${cut}">${name}</span><b>on</b></li>
                    <li id="inline"><span class="name" style="${cut}display:inline-block;max-width:120px">${name}</span><b>on</b></li>
                    <li id="clip" style="display:flex"><span class="name" style="${cut}overflow-x:clip;overflow-y:visible;flex:0 1 auto;min-width:0">${name}</span><b style="flex:0 1 auto;min-width:0;overflow:hidden">on and on</b></li>
                    <li id="short"><div class="name" style="${cut}">Short</div></li>
                </ul>
                <div id="card" style="width:160px;height:200px"><div class="name" style="${cut}">${name}</div></div>`;
            window.__scrolls = 0;
            window.addEventListener('scroll', () => { window.__scrolls += 1; }, true);
        }"""
    )
    layout = """() => JSON.stringify([...document.querySelectorAll('#host *')].map((el) => {
        const box = el.getBoundingClientRect();
        return [box.left, box.top, box.width, box.height].map((value) => Math.round(value * 10) / 10);
    }))"""
    read = """(id) => {
        const text = document.querySelector(`#${id} .name`);
        const style = getComputedStyle(text);
        return { moved: text.scrollLeft - parseFloat(style.textIndent), ellipsis: style.textOverflow, title: text.getAttribute('title'), row: text.parentElement.getAttribute('title'), inline: Object.fromEntries([...text.style].map((key) => [key, text.style.getPropertyValue(key)])) };
    }"""
    before = page.evaluate(layout)
    inline = {name: page.evaluate(read, name)["inline"] for name in ("block", "flex", "inline", "clip")}
    for name in ("block", "flex", "inline", "clip"):
        page.hover(f"#{name}")
        page.wait_for_timeout(500)
        hovered = page.evaluate(read, name)
        assert hovered["moved"] > 10 and hovered["ellipsis"] == "clip", name
        assert page.evaluate(layout) == before, name
        # The native box would say the same words on top of the moving text; one that says something else stays.
        assert hovered["title"] is None
        assert hovered["row"] == ("Press to open" if name == "flex" else None)
    page.hover("#short")
    page.wait_for_timeout(400)
    assert page.evaluate(read, "short")["moved"] == 0
    assert page.evaluate(read, "block")["title"] == "A character with quite a long name that does not fit"
    for name in ("block", "flex", "inline", "clip"):
        left = page.evaluate(read, name)
        assert left["moved"] == 0 and left["ellipsis"] == "ellipsis", name
        assert left["inline"] == inline[name], name
    # A card is not a row: its empty part does nothing, the name itself does.
    page.mouse.move(60, page.evaluate("() => document.getElementById('card').getBoundingClientRect().bottom - 20"))
    page.wait_for_timeout(400)
    assert page.evaluate(read, "card")["moved"] == 0
    page.hover("#card .name")
    page.wait_for_timeout(400)
    assert page.evaluate(read, "card")["moved"] > 5
    # The text is replaced by one that fits while the pointer rests on it: it must not stay scrolled out of sight.
    page.evaluate("() => { document.querySelector('#card .name').textContent = 'Done'; }")
    page.wait_for_timeout(100)
    assert page.evaluate(read, "card")["moved"] == 0
    # ... and a long one that comes after it scrolls again, though the pointer has not moved.
    page.evaluate("() => { document.querySelector('#card .name').textContent = 'Now it is busy with another rather long task'; }")
    page.wait_for_timeout(500)
    assert page.evaluate(read, "card")["moved"] > 5
    # Lists that close on any scroll must not be told that something scrolled.
    assert page.evaluate("() => window.__scrolls") == 0


@pytest.mark.frontend
def test_text_cut_off_in_a_marked_block_is_reached_with_the_tab_key_only_while_it_is_cut_off(page: Page) -> None:
    _install(page)
    page.evaluate(
        """() => {
            const long = 'What it says of itself is longer than the line it has';
            const cut = 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin:0;';
            document.getElementById('host').innerHTML = `
                <button id="first">First</button>
                <div id="block" data-nk-hover-tab style="width:160px;font:13px/1.35 sans-serif">
                    <p id="said" style="${cut}">${long}</p>
                    <p id="short" style="${cut}">Short</p>
                    <button id="pressed" style="width:120px;height:140px"><span id="inside" style="${cut}display:block">${long}</span></button>
                    <ul style="margin:0;padding:0;list-style:none"><li style="display:flex"><span id="beside" style="${cut}min-width:0">${long}</span><button id="act">Do</button></li></ul>
                    <p id="hidden" style="${cut}opacity:0">${long}</p>
                    <div id="folds" hidden><p id="folded" data-nk-hover-line style="overflow:hidden;margin:0;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2">${long} ${long}</p></div>
                    <ul id="alone" hidden style="margin:0;padding:0;list-style:none">
                        <li style="display:flex"><span id="by-hidden" style="${cut}min-width:0">${long}</span><button style="visibility:hidden">Do</button></li>
                        <li style="display:flex"><span id="by-inert" style="${cut}min-width:0">${long}</span><span inert><button>Do</button></span></li>
                        <li style="display:flex"><span id="by-disabled" style="${cut}min-width:0">${long}</span><fieldset disabled><button>Do</button></fieldset></li>
                        <li style="display:flex"><span id="by-faint" style="${cut}min-width:0">${long}</span><button id="faint" style="opacity:0">Do</button></li>
                    </ul>
                    <p aria-hidden="true" id="unsaid" style="${cut}">${long}</p>
                </div>
                <p id="unmarked" style="${cut}width:160px">${long}</p>
                <button id="last">Last</button>`;
            document.getElementById('first').focus();
        }"""
    )

    def walk(key: str = "Tab") -> list[str]:
        met = []
        for _ in range(8):
            page.keyboard.press(key)
            met.append(page.evaluate("() => document.activeElement.id"))
            if met[-1] in ("last", "first"):
                break
        return met

    moved = "(id) => { const el = document.getElementById(id); return el.scrollLeft - parseFloat(getComputedStyle(el).textIndent); }"
    # Nothing is a stop before the keyboard is used. One inside a button, or in the row of one, needs none of its own.
    assert page.locator("#host p[tabindex], #host span[tabindex]").count() == 0
    page.keyboard.press("Tab")
    page.wait_for_timeout(500)
    assert page.evaluate("() => document.activeElement.id") == "said"
    assert page.evaluate("() => document.activeElement.matches(':focus-visible')") is True
    assert page.evaluate(moved, "said") > 10
    # A screen reader says its name when it is gone to: all of it.
    assert page.locator("#block").get_by_label("What it says of itself is longer than the line it has", exact=True).evaluate("(el) => el.id") == "said"
    assert walk() == ["pressed", "act", "last"]
    page.wait_for_timeout(100)
    assert page.evaluate(moved, "said") == 0
    assert walk("Shift+Tab") == ["act", "pressed", "said", "first"]
    page.focus("#act")
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    page.wait_for_timeout(500)
    assert page.evaluate("() => document.activeElement.id") == "act"
    assert page.evaluate(moved, "beside") > 10
    # There is room for all of it: it is no stop any more, and one again once there is not.
    page.focus("#first")
    page.evaluate("() => { document.getElementById('block').style.width = '900px'; }")
    assert walk() == ["pressed", "act", "last"]
    assert page.locator("#host p[tabindex], #host span[tabindex], #host [aria-labelledby]").count() == 0
    page.focus("#first")
    page.evaluate("() => { document.getElementById('block').style.width = '160px'; }")
    assert walk() == ["said", "pressed", "act", "last"]
    # Folded into two lines nothing of it sticks out to the side: what is cut off is below.
    page.focus("#first")
    page.evaluate("() => { document.getElementById('folds').hidden = false; }")
    assert page.evaluate("() => { const el = document.getElementById('folded'); return el.scrollWidth - el.clientWidth; }") == 0
    assert walk() == ["said", "pressed", "act", "folded", "last"]
    page.evaluate("() => { document.getElementById('folds').hidden = true; }")
    # A button beside it that cannot be gone to just now does not scroll it either. One that is only not to be seen can.
    page.focus("#first")
    page.evaluate("() => { document.getElementById('alone').hidden = false; }")
    assert walk() == ["said", "pressed", "act", "by-hidden", "by-inert", "by-disabled", "faint", "last"]


@pytest.mark.frontend
def test_hover_scroll_follows_the_text_and_lets_go_of_the_element_afterwards(page: Page) -> None:
    _install(page)
    page.evaluate(
        """() => {
            const cut = 'width:160px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font:13px/1.35 sans-serif;';
            document.getElementById('host').innerHTML = `
                <div id="path" style="${cut}direction:rtl">C:/projects/a-rather-long-folder/plugin</div>
                <div id="grow" style="${cut}">A name that is clearly too long for this box</div>`;
            window.__scrolls = 0;
            window.addEventListener('scroll', () => { window.__scrolls += 1; }, true);
        }"""
    )
    at = "(id) => { const el = document.getElementById(id); return [el.scrollLeft, el.scrollWidth - el.clientWidth]; }"
    # A path laid out right to left keeps its end in view: what is hidden is on the left.
    page.hover("#path")
    page.wait_for_timeout(500)
    assert page.evaluate(at, "path")[0] < -10
    # The text grows a little after the scroll has come to rest: the new end comes into view too.
    page.hover("#grow")
    page.wait_for_timeout(2200)
    rested, overflow = page.evaluate(at, "grow")
    assert overflow > 30 and abs(rested - overflow) <= 1
    page.evaluate("() => { document.getElementById('grow').textContent += ' ...'; }")
    page.wait_for_timeout(600)
    grown, overflow_after = page.evaluate(at, "grow")
    assert overflow + 3 < overflow_after < overflow + 28
    assert abs(grown - overflow_after) <= 1
    # Once the pointer has left, the same element may become a real scroller: the page hears about it again.
    page.mouse.move(2, 2)
    page.wait_for_timeout(200)
    assert page.evaluate("() => window.__scrolls") == 0
    page.evaluate(
        """() => {
            const el = document.getElementById('grow');
            el.style.cssText = 'width:60px;height:20px;overflow-y:auto';
            el.scrollTop = 20;
        }"""
    )
    page.wait_for_timeout(100)
    assert page.evaluate("() => window.__scrolls") > 0


@pytest.mark.frontend
def test_hover_scroll_survives_a_blur_elsewhere_and_a_ticking_number(page: Page) -> None:
    _install(page)
    page.evaluate(
        """() => {
            const cut = 'width:160px;text-overflow:ellipsis;white-space:nowrap;font:13px/1.35 sans-serif;';
            document.getElementById('host').innerHTML = `
                <input id="field">
                <button id="row" style="display:block;width:180px"><div class="name" style="${cut}overflow:hidden">A name that is clearly too long for this box</div></button>
                <button id="other">Other</button>
                <div id="clip" class="name" style="${cut}overflow-x:clip;overflow-y:visible">Copying the model files, 10% done, please wait</div>`;
            window.__row = document.getElementById('row').outerHTML;
        }"""
    )
    row = "() => document.querySelector('#row .name').scrollLeft"
    # The pointer rests on a row while something else loses focus (clicking the row does just that).
    page.focus("#field")
    page.hover("#row")
    page.wait_for_timeout(500)
    before = page.evaluate(row)
    page.evaluate("() => document.getElementById('field').blur()")
    page.wait_for_timeout(200)
    assert page.evaluate(row) > before > 0
    # The page renders the row anew under a pointer that does not move: the new one scrolls.
    page.evaluate("() => { document.getElementById('row').outerHTML = window.__row; }")
    page.wait_for_timeout(600)
    assert page.evaluate(row) > 0
    # Dragged off the row with the button down: it goes back to its start, and the rows passed over stay still.
    page.mouse.down()
    page.hover("#clip")
    page.wait_for_timeout(400)
    assert page.evaluate(row) == 0
    assert page.evaluate("() => parseFloat(getComputedStyle(document.getElementById('clip')).textIndent)") == 0
    page.mouse.up()
    # A row scrolled by the keyboard stops when the focus moves on.
    page.mouse.move(2, 2)
    page.focus("#field")
    page.keyboard.press("Tab")
    page.wait_for_timeout(500)
    assert page.evaluate(row) > 0
    page.keyboard.press("Tab")
    page.wait_for_timeout(50)
    assert page.evaluate(row) == 0
    # A clip box scrolls by its indent, which hides part of its width: a percentage ticking over
    # is not a different text, and the end still comes into view.
    overflow = page.evaluate("() => { const el = document.getElementById('clip'); return el.scrollWidth - el.clientWidth; }")
    assert overflow > 60
    page.hover("#clip")
    for percent in range(11, 20):
        page.wait_for_timeout(300)
        page.evaluate("(value) => { document.getElementById('clip').textContent = `Copying the model files, ${value}% done, please wait`; }", percent)
    indent = page.evaluate("() => -parseFloat(getComputedStyle(document.getElementById('clip')).textIndent)")
    assert overflow <= indent <= overflow + 40
    # Cut off by only a little, then short enough to fit: it goes back to its start, not left hanging
    # out of the box. A long one after that scrolls again.
    page.mouse.move(2, 2)
    page.evaluate(
        """() => {
            const el = document.getElementById('clip');
            el.style.width = 'max-content';
            el.textContent = 'Nearly fits in here';
            el.style.width = el.getBoundingClientRect().width - 12 + 'px';
        }"""
    )
    moved = "() => -parseFloat(getComputedStyle(document.getElementById('clip')).textIndent)"
    page.hover("#clip")
    page.wait_for_timeout(1900)
    assert page.evaluate(moved) > 12
    page.evaluate("() => { document.getElementById('clip').textContent = 'Fits'; }")
    page.wait_for_timeout(400)
    assert page.evaluate(moved) == 0
    page.evaluate("() => { document.getElementById('clip').textContent = 'Now something rather long again'; }")
    page.wait_for_timeout(600)
    assert page.evaluate(moved) > 5


@pytest.mark.frontend
def test_text_cut_off_by_a_pixel_scrolls_and_text_that_fits_never_moves(page: Page) -> None:
    # An ellipsis that shows up must be readable by scrolling, even when only a pixel is missing.
    # Widths are fractional in real layouts: a box the text just fits must stay still.
    _install(page)
    page.evaluate(
        """() => {
            const cut = 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font:13px/20px sans-serif;';
            const host = document.getElementById('host');
            host.innerHTML = '<span id="probe" style="font:13px/20px sans-serif;white-space:nowrap">Voice recognition model</span>';
            const width = document.getElementById('probe').getBoundingClientRect().width;
            const add = (id, room, marquee) => {
                const el = document.createElement('div');
                el.id = id;
                el.style.cssText = cut + 'width:' + (width + room) + 'px';
                el.textContent = 'Voice recognition model';
                host.appendChild(el);
                if (marquee) NekoUI.attachMarquee(el);
            };
            [-2, 0, 0.1, 0.5, 0.9].forEach((room, index) => { add('auto' + index, room, false); add('own' + index, room, true); });
        }"""
    )
    read = """(id) => {
        const el = document.getElementById(id);
        const style = getComputedStyle(el);
        return { moved: el.scrollLeft - parseFloat(style.textIndent), ellipsis: style.textOverflow };
    }"""
    for kind in ("auto", "own"):
        for index in range(5):
            page.hover(f"#{kind}{index}")
            page.wait_for_timeout(1700 if index == 0 else 350)
            state = page.evaluate(read, f"{kind}{index}")
            if index == 0:
                # Only as far as it takes, not a jump of a finger's width for two pixels.
                assert 1 < state["moved"] < 8 and state["ellipsis"] == "clip", kind
            else:
                assert state == {"moved": 0, "ellipsis": "ellipsis"}, (kind, index)


FADE = r"""(id) => {
    const el = document.getElementById(id);
    const style = getComputedStyle(el);
    const image = style.maskImage !== 'none' ? style.maskImage : style.backgroundImage;
    // the right end reads "calc(100% - 10px)", and plain "100%" once nothing is hidden there
    const ink = '(?:rgb\\([^)]*\\)|currentcolor)';
    const px = new RegExp(ink + ' ([\\d.]+)px, ' + ink + ' (?:calc\\(100% - ([\\d.]+)px\\)|100%)').exec(image);
    return {
        moved: el.scrollLeft - parseFloat(style.textIndent), clips: style.overflowX,
        way: style.maskImage !== 'none' ? 'mask' : style.backgroundImage !== 'none' ? 'ink' : '',
        left: px ? parseFloat(px[1]) : null, right: px ? parseFloat(px[2] || 0) : null, image,
        inline: Object.fromEntries([...el.style].map((key) => [key, el.style.getPropertyValue(key)])),
    };
}"""


@pytest.mark.frontend
def test_scrolling_text_fades_at_the_edges_it_is_hidden_behind_and_only_while_it_scrolls(page: Page) -> None:
    _install(page)
    name = "A name that is clearly too long for the box it is in"
    page.evaluate(
        """(name) => {
            const cut = 'width:160px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font:13px/20px sans-serif;';
            document.getElementById('host').innerHTML = `
                <div id="plain" style="${cut}">${name}</div>
                <div id="pill" style="${cut}background:#fde;border:1px solid #c69;border-radius:12px;padding:0 10px">${name}</div>
                <div id="face" style="${cut}background:#fde">&#x1F431; ${name}</div>
                <div id="path" style="${cut}direction:rtl">C:/projects/a-rather-long-folder/plugin</div>
                <span id="own" style="font:13px/20px sans-serif">${name}</span>`;
            NekoUI.attachMarquee(document.getElementById('own'));
        }""",
        name,
    )
    for target, way in (("plain", "mask"), ("pill", "ink"), ("own", "mask")):
        idle = page.evaluate(FADE, target)
        assert idle["way"] == "", target
        page.hover(f"#{target}")
        page.wait_for_timeout(450)
        middle = page.evaluate(FADE, target)
        assert (middle["way"], middle["left"], middle["right"]) == (way, 10, 10), target
        # Letters filled with a gradient are painted where they would be unscrolled: they may only move by indent.
        assert middle["moved"] > 10 and (way == "mask" or middle["clips"] == "clip"), target
        page.wait_for_timeout(2600)
        end = page.evaluate(FADE, target)
        assert (end["left"], end["right"]) == (10, 0), target
        page.mouse.move(2, 2)
        page.wait_for_timeout(100)
        assert page.evaluate(FADE, target) == idle, target
    # Filling the letters with a gradient would turn an emoji into a blot: it goes without.
    page.hover("#face")
    page.wait_for_timeout(700)
    assert page.evaluate(FADE, "face")["way"] == ""
    # Laid out right to left the start is on the right.
    page.hover("#path")
    page.wait_for_function("() => document.getElementById('path').scrollLeft < -20")
    path = page.evaluate(FADE, "path")
    assert path["left"] == 10 and path["right"] == 10
    page.wait_for_timeout(2500)
    path = page.evaluate(FADE, "path")
    assert path["left"] == 0 and path["right"] == 10


@pytest.mark.frontend
def test_the_fade_does_not_cut_letters_taller_than_their_box(page: Page) -> None:
    # .nk-capbox trims the box to the capitals: accents and descenders stick out above and below it.
    _install(page)
    page.evaluate(
        """() => {
            document.getElementById('host').innerHTML = '<div id="row" style="width:160px;padding:12px 0;color:#000"><span class="nk-capbox" style="font:16px sans-serif">gypq gypq gypq gypq gypq gypq gypq gypq</span></div>';
            NekoUI.attachMarquee(document.querySelector('#row span'), document.getElementById('row'));
        }"""
    )
    box = page.locator("#row span").bounding_box()
    below = {"x": box["x"] + 20, "y": box["y"] + box["height"] + 1, "width": 120, "height": 4}

    def darkest() -> int:
        return Image.open(io.BytesIO(page.screenshot(clip=below))).convert("L").getextrema()[0]

    assert darkest() < 120
    page.hover("#row")
    page.wait_for_timeout(600)
    assert page.evaluate("() => getComputedStyle(document.querySelector('#row span')).maskImage") != "none"
    assert darkest() < 120


@pytest.mark.frontend
def test_a_marked_card_scrolls_its_name_and_a_two_line_name_becomes_one_line(page: Page) -> None:
    _install(page)
    page.evaluate(
        """() => {
            const cut = 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;';
            const name = 'A familiar with quite a long name that does not fit';
            document.getElementById('host').innerHTML = `
                <div id="card" data-nk-hover-row=".name" style="width:160px;height:150px;font:13px/20px sans-serif">
                    <div class="name" style="${cut}">${name}</div>
                    <div class="about" style="${cut}">What it does, in a sentence that does not fit either</div>
                    <button>Stop</button>
                </div>
                <div style="display:flex;width:220px;font:11px/14px sans-serif">
                    <button id="tile" style="width:60px;padding:0;text-align:center;font:inherit;flex:none"><i style="display:block;height:30px"></i><span id="label"
                        data-nk-hover-line style="display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;text-wrap:balance">A tool with a long name of its own</span></button>
                    <button style="width:60px;padding:0;font:inherit;flex:none"><i style="display:block;height:30px"></i><span id="fits"
                        data-nk-hover-line style="display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden">Paper plane</span></button>
                </div>
                <p id="below">below</p>`;
        }"""
    )
    moved = "(selector) => document.querySelector(selector).scrollLeft"
    boxes = "() => JSON.stringify([...document.querySelectorAll('#host *')].map((el) => { const b = el.getBoundingClientRect(); return [b.left, b.top, b.width, b.height]; }))"
    before = page.evaluate(boxes)
    # Anywhere in the card, its empty bottom and its button included: the name, and only the name.
    box = page.locator("#card").bounding_box()
    page.mouse.move(box["x"] + 100, box["y"] + 140)
    page.wait_for_timeout(500)
    assert page.evaluate(moved, "#card .name") > 10 and page.evaluate(moved, "#card .about") == 0
    page.hover("#card button")
    page.wait_for_timeout(200)
    assert page.evaluate(moved, "#card .name") > 20
    # Right on another cut-off text it is that one's turn.
    page.hover("#card .about")
    page.wait_for_timeout(500)
    assert page.evaluate(moved, "#card .name") == 0 and page.evaluate(moved, "#card .about") > 10
    # It turns short for a moment while the pointer moves about inside it, then long again: still its turn.
    about = page.locator("#card .about").inner_html()
    page.evaluate("() => { document.querySelector('#card .about').innerHTML = '<b>Sav</b><i>ing</i>'; }")
    page.hover("#card .about i")
    page.hover("#card .about b")
    page.evaluate("() => { document.querySelector('#card .about i').textContent = 'ing what it does, in a sentence that does not fit'; }")
    page.wait_for_timeout(600)
    assert page.evaluate(moved, "#card .name") == 0 and page.evaluate(moved, "#card .about") > 10
    page.evaluate("(html) => { document.querySelector('#card .about').innerHTML = html; }", about)

    inline = "() => { const { style } = document.getElementById('label'); return Object.fromEntries([...style].map((key) => [key, style.getPropertyValue(key)])); }"
    style = page.evaluate(inline)
    page.hover("#tile")
    page.wait_for_timeout(600)
    label = page.evaluate(
        "() => { const el = document.getElementById('label'); const range = document.createRange(); range.selectNodeContents(el); return { lines: range.getClientRects().length, scroll: el.scrollLeft }; }"
    )
    assert label["lines"] == 1 and label["scroll"] > 10
    assert page.evaluate(boxes) == before
    page.hover("#fits")
    page.wait_for_timeout(500)
    assert page.evaluate("() => getComputedStyle(document.getElementById('fits')).webkitLineClamp") == "2"
    assert page.evaluate("() => document.getElementById('label').scrollLeft") == 0
    assert page.evaluate(inline) == style
    assert page.evaluate(boxes) == before


@pytest.mark.frontend
def test_marquee_text_is_never_a_scroll_container_even_when_the_caller_sets_overflow_hidden(page: Page) -> None:
    # The voice panel builds its sub-label with an inline overflow: hidden. A scroll container whose
    # text only changes text-indent is not repainted by Chrome until its scrollable range changes, so
    # the label twitched in place for about a second before it started to scroll. The marquee must
    # stay a clip (not a scroll container) whatever the caller wrote on the element.
    _install(page)
    page.evaluate(
        """() => {
            const row = document.createElement('div');
            row.id = 'legacy-row';
            row.style.cssText = 'width:160px;padding:8px;font:12px/1.35 sans-serif';
            const text = document.createElement('span');
            text.style.cssText = 'display:block;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap';
            text.textContent = 'Microphone (2- Yeti Stereo Microphone)';
            row.appendChild(text);
            document.getElementById('host').appendChild(row);
            NekoUI.attachMarquee(text, row);
            window.__legacy = text;
        }"""
    )
    read = """() => {
        const text = window.__legacy;
        const style = getComputedStyle(text);
        text.scrollLeft = 8;
        const scrolled = text.scrollLeft;
        text.scrollLeft = 0;
        return { x: style.overflowX, y: style.overflowY, scrolled };
    }"""
    idle = page.evaluate(read)
    page.hover("#legacy-row")
    page.wait_for_timeout(200)
    hovered = page.evaluate(read)
    scrolling = page.evaluate("() => window.__legacy.getAttribute('data-nk-marquee')")

    assert scrolling == "true"
    for state in (idle, hovered):
        # A scroll container would accept a programmatic scrollLeft; a clip ignores it.
        assert state == {"x": "clip", "y": "visible", "scrolled": 0}


SELECT_SETUP = """(value) => {
    window.__picked = [];
    window.__select = NekoUI.createSelect({
        value,
        ariaLabel: 'Microphone',
        options: [
            { value: '', label: 'System default' },
            { value: 'a', label: 'Microphone (2- Yeti Classic) (046d:0ab7)' },
            { value: 'b', label: 'Headset' },
        ],
        onChange: (next) => window.__picked.push(next),
    });
    document.getElementById('host').appendChild(window.__select.element);
}"""

SELECT_STATE = """() => {
    const menu = document.querySelector('.nk-select__menu');
    return {
        shown: window.__select.element.querySelector('.nk-select__value').textContent,
        expanded: window.__select.element.getAttribute('aria-expanded'),
        options: menu ? Array.from(menu.querySelectorAll('[role=option]')).map((o) => [o.textContent, o.getAttribute('aria-selected')]) : null,
        picked: window.__picked,
        value: window.__select.getValue(),
    };
}"""


@pytest.mark.frontend
def test_select_opens_a_list_marks_the_current_option_and_reports_a_new_choice_once(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    _install(page)
    page.evaluate(SELECT_SETUP, "")
    closed = page.evaluate(SELECT_STATE)
    page.locator(".nk-select").click()
    opened = page.evaluate(SELECT_STATE)
    star_only_on_current = page.evaluate(
        """() => Array.from(document.querySelectorAll('.nk-select__option')).map(
            (o) => getComputedStyle(o.querySelector('.nk-star')).opacity)"""
    )
    page.locator(".nk-select__option").nth(2).click()
    page.wait_for_timeout(80)
    chosen = page.evaluate(SELECT_STATE)
    # Picking the option that is already current closes the list without reporting a change.
    page.locator(".nk-select").click()
    page.locator(".nk-select__option").nth(2).click()
    page.wait_for_timeout(80)
    same_again = page.evaluate(SELECT_STATE)

    assert closed == {"shown": "System default", "expanded": "false", "options": None, "picked": [], "value": ""}
    assert opened["expanded"] == "true"
    assert opened["options"] == [
        ["System default", "true"],
        ["Microphone (2- Yeti Classic) (046d:0ab7)", "false"],
        ["Headset", "false"],
    ]
    assert star_only_on_current == ["1", "0", "0"]
    assert chosen == {"shown": "Headset", "expanded": "false", "options": None, "picked": ["b"], "value": "b"}
    assert same_again["picked"] == ["b"] and same_again["options"] is None


@pytest.mark.frontend
def test_select_closes_on_escape_and_outside_click_and_works_from_the_keyboard(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    _install(page)
    page.evaluate(SELECT_SETUP, "a")
    trigger = page.locator(".nk-select")
    trigger.click()
    page.keyboard.press("Escape")
    page.wait_for_timeout(60)
    after_escape = page.evaluate(SELECT_STATE)
    focus_back = page.evaluate("() => document.activeElement === window.__select.element")
    trigger.click()
    page.mouse.click(700, 500)
    page.wait_for_timeout(60)
    after_outside = page.evaluate(SELECT_STATE)
    # Keyboard: ArrowDown opens on the current option, ArrowDown moves on, Enter picks.
    trigger.focus()
    page.keyboard.press("ArrowDown")
    on_current = page.evaluate("() => document.activeElement.textContent")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    page.wait_for_timeout(60)
    after_keys = page.evaluate(SELECT_STATE)
    # Values and options set from code do not report a change.
    page.evaluate(
        """() => {
            window.__select.setOptions([{ value: 'x', label: 'Only one' }]);
            window.__select.setValue('x');
        }"""
    )
    after_code = page.evaluate(SELECT_STATE)

    assert after_escape["options"] is None and after_escape["picked"] == [] and focus_back is True
    assert after_outside["options"] is None and after_outside["picked"] == []
    assert on_current == "Microphone (2- Yeti Classic) (046d:0ab7)"
    assert after_keys["picked"] == ["b"] and after_keys["shown"] == "Headset"
    assert after_code["shown"] == "Only one" and after_code["picked"] == ["b"]


@pytest.mark.frontend
def test_select_keeps_a_long_value_on_one_line(page: Page) -> None:
    _install(page)
    page.evaluate(SELECT_SETUP, "a")
    result = page.evaluate(
        """() => {
            const trigger = window.__select.element;
            const value = trigger.querySelector('.nk-select__value');
            return {
                height: Math.round(trigger.getBoundingClientRect().height),
                width: Math.round(trigger.getBoundingClientRect().width),
                clipped: value.scrollWidth > value.clientWidth,
                ellipsis: getComputedStyle(value).textOverflow,
            };
        }"""
    )
    assert result == {"height": 34, "width": 220, "clipped": True, "ellipsis": "ellipsis"}


# ---- Volume: one mute button + one slider + one readout, all showing the same state ----

NEKO_ICONS = ROOT / "static" / "avatar" / "avatar-ui-icons.js"

VOLUME_SETUP = """(options) => {
    const state = { volume: options.volume, muted: false, calls: [] };
    const listeners = new Set();
    const tell = (settled) => listeners.forEach((listener) => listener(settled));
    const source = {
        max: options.max, base: options.base, knee: options.knee,
        get: () => state.volume,
        preview: (next) => { state.volume = next; state.calls.push('preview:' + next); tell(false); },
        commit: (next) => { state.volume = next; state.calls.push('commit:' + next); tell(true); },
        isMuted: () => state.muted,
        setMuted: (next) => { state.muted = next; state.calls.push('muted:' + next); tell(true); },
        subscribe: (listener) => { listeners.add(listener); return () => listeners.delete(listener); },
    };
    window.__volume = state;
    window.__volumeListeners = listeners;
    const host = document.getElementById('host');
    host.style.width = '320px';
    (options.names || ['a']).forEach((name) => {
        const control = NekoUI.createVolume({ source, id: 'slider-' + name, valueId: 'value-' + name, ariaLabel: 'Volume' });
        control.button.id = 'mute-' + name;
        const row = document.createElement('div');
        row.id = 'row-' + name;
        row.style.cssText = 'display:flex;align-items:center;gap:8px;margin-bottom:16px';
        row.append(control.button, control.slider, control.value);
        host.appendChild(row);
    });
}"""

VOLUME_STATE = """(name) => {
    const slider = document.getElementById('slider-' + name);
    const button = document.getElementById('mute-' + name);
    const value = document.getElementById('value-' + name);
    return {
        volume: window.__volume.volume,
        muted: window.__volume.muted,
        track: Number(slider.value),
        tone: slider.dataset.tone || '',
        icon: button.firstElementChild.getAttribute('data-nk-icon'),
        pressed: button.getAttribute('aria-pressed'),
        label: button.getAttribute('aria-label'),
        text: value.textContent,
        valueWidth: Math.round(value.getBoundingClientRect().width),
        sliderLeft: Math.round(slider.getBoundingClientRect().left),
    };
}"""


def _install_volume(page: Page, **options) -> None:
    _install(page)
    page.add_script_tag(path=str(NEKO_ICONS))
    page.evaluate(VOLUME_SETUP, {"max": 200, "base": 100, "knee": 0.75, "volume": 60, **options})


def _drag_volume(page: Page, name: str, to_ratio: float) -> None:
    """Drag the thumb with a real mouse to a position along the track (0..1; below 0 = past the left end)."""
    slider = page.locator(f"#slider-{name}")
    box = slider.bounding_box()
    track = page.evaluate("(name) => Number(document.getElementById('slider-' + name).value)", name)

    def at(ratio: float) -> float:
        # The thumb is a 26px-wide capsule: its centre travels from 13px inside one end to 13px inside the other.
        return box["x"] + 13 + (box["width"] - 26) * ratio

    y = box["y"] + box["height"] / 2
    page.mouse.move(at(track / 1000), y)
    page.mouse.down()
    page.mouse.move(at(to_ratio), y, steps=12)
    page.mouse.up()
    page.wait_for_timeout(60)


@pytest.mark.frontend
def test_volume_mute_keeps_the_level_and_shows_button_slider_and_readout_as_muted(page: Page) -> None:
    _install_volume(page)
    before = page.evaluate(VOLUME_STATE, "a")
    page.locator("#mute-a").click()
    muted = page.evaluate(VOLUME_STATE, "a")
    page.locator("#mute-a").click()
    after = page.evaluate(VOLUME_STATE, "a")

    # 60% sits at 60/100 of the first three quarters of the track.
    assert before == {
        "volume": 60, "muted": False, "track": 450, "tone": "", "icon": "volume",
        "pressed": "false", "label": "静音", "text": "60%", "valueWidth": 44, "sliderLeft": before["sliderLeft"],
    }
    # Muted: the level and the thumb stay where they were; all three parts say "muted".
    assert muted == {
        "volume": 60, "muted": True, "track": 450, "tone": "muted", "icon": "volume-off",
        "pressed": "true", "label": "取消静音", "text": "静音", "valueWidth": 44, "sliderLeft": before["sliderLeft"],
    }
    assert after == before
    assert page.evaluate("window.__volume.calls") == ["muted:true", "muted:false"]


@pytest.mark.frontend
def test_volume_dragged_to_zero_reads_as_muted_and_the_button_restores_the_level_from_before_the_drag(page: Page) -> None:
    _install_volume(page)
    _drag_volume(page, "a", -0.2)
    at_zero = page.evaluate(VOLUME_STATE, "a")
    calls = page.evaluate("window.__volume.calls.slice()")
    page.locator("#mute-a").click()
    restored = page.evaluate(VOLUME_STATE, "a")

    # Zero is shown exactly like the mute button's state, without setting the mute flag.
    assert (at_zero["volume"], at_zero["muted"], at_zero["tone"], at_zero["icon"], at_zero["text"]) == (
        0, False, "muted", "volume-off", "静音",
    )
    # While dragging only previews are sent; the release saves once.
    assert calls[-1] == "commit:0" and all(call.startswith("preview:") for call in calls[:-1])
    # Not the 1% the thumb passed on its way down.
    assert (restored["volume"], restored["muted"], restored["tone"], restored["text"]) == (60, False, "", "60%")


@pytest.mark.frontend
def test_volume_dragging_while_muted_unmutes(page: Page) -> None:
    _install_volume(page)
    page.locator("#mute-a").click()
    _drag_volume(page, "a", 0.3)
    state = page.evaluate(VOLUME_STATE, "a")
    assert (state["volume"], state["muted"], state["tone"], state["icon"]) == (40, False, "", "volume")


@pytest.mark.frontend
def test_volume_snaps_to_the_standard_level_for_the_mouse_but_not_for_the_keyboard(page: Page) -> None:
    _install_volume(page)
    # Released a little short of the 100% mark: lands exactly on it.
    _drag_volume(page, "a", 0.745)
    snapped = page.evaluate(VOLUME_STATE, "a")
    # The keyboard moves in steps smaller than the snap radius and must still get away from 100%.
    page.locator("#slider-a").focus()
    for _ in range(6):
        page.keyboard.press("ArrowRight")
    stepped = page.evaluate(VOLUME_STATE, "a")
    _drag_volume(page, "a", 0.9)
    boosted = page.evaluate(VOLUME_STATE, "a")

    assert (snapped["volume"], snapped["track"], snapped["tone"]) == (100, 750, "")
    assert (stepped["volume"], stepped["track"], stepped["tone"]) == (102, 756, "boost")
    assert (boosted["volume"], boosted["tone"], boosted["text"]) == (160, "boost", "160%")


@pytest.mark.frontend
def test_volume_controls_on_one_source_follow_each_other_and_drop_out_once_removed(page: Page) -> None:
    _install_volume(page, names=["a", "b"])
    page.locator("#mute-a").click()
    b_muted = page.evaluate(VOLUME_STATE, "b")
    page.locator("#mute-b").click()
    a_unmuted = page.evaluate(VOLUME_STATE, "a")
    # Drag one to zero, then unmute from the other: back to the level from before that drag.
    _drag_volume(page, "a", -0.2)
    b_at_zero = page.evaluate(VOLUME_STATE, "b")
    page.locator("#mute-b").click()
    a_restored = page.evaluate(VOLUME_STATE, "a")
    # A control whose panel was removed stops listening the next time the source reports a change.
    listeners_before = page.evaluate("window.__volumeListeners.size")
    page.evaluate("document.getElementById('row-b').remove()")
    page.locator("#mute-a").click()
    listeners_after = page.evaluate("window.__volumeListeners.size")

    assert (b_muted["tone"], b_muted["icon"], b_muted["text"], b_muted["track"]) == ("muted", "volume-off", "静音", 450)
    assert (a_unmuted["tone"], a_unmuted["text"]) == ("", "60%")
    assert (b_at_zero["track"], b_at_zero["text"]) == (0, "静音")
    assert (a_restored["volume"], a_restored["track"], a_restored["text"]) == (60, 450, "60%")
    assert (listeners_before, listeners_after) == (2, 1)


@pytest.mark.frontend
def test_volume_removed_before_any_change_still_stops_listening(page: Page) -> None:
    # Voice panel opened and closed without touching the volume: the control never saw a change while
    # mounted, yet the next change after it is gone must still drop its subscription.
    _install_volume(page, names=["a", "b"])
    page.wait_for_timeout(50)
    listeners_before = page.evaluate("window.__volumeListeners.size")
    page.evaluate("document.getElementById('row-b').remove()")
    page.locator("#mute-a").click()
    listeners_after = page.evaluate("window.__volumeListeners.size")
    # A control that was never mounted is dropped once the short grace period has passed.
    page.evaluate(
        """() => { window.__orphan = NekoUI.createVolume({ source: {
            max: 100, get: () => 50, isMuted: () => false,
            subscribe: (listener) => { window.__volumeListeners.add(listener); return () => window.__volumeListeners.delete(listener); },
        } }); }"""
    )
    with_orphan = page.evaluate("window.__volumeListeners.size")
    page.wait_for_timeout(1100)
    page.locator("#mute-a").click()
    orphan_dropped = page.evaluate("window.__volumeListeners.size")
    # And dispose() lets a panel teardown drop it right away.
    page.evaluate("() => { window.__orphan = NekoUI.createVolume({ source: { max: 100, get: () => 50, isMuted: () => false, subscribe: (l) => { window.__volumeListeners.add(l); return () => window.__volumeListeners.delete(l); } } }); }")
    page.evaluate("window.__orphan.dispose()")
    after_dispose = page.evaluate("window.__volumeListeners.size")
    assert (listeners_before, listeners_after) == (2, 1)
    assert (with_orphan, orphan_dropped, after_dispose) == (2, 1, 1)


@pytest.mark.frontend
def test_volume_without_a_boost_range_is_a_plain_linear_slider(page: Page) -> None:
    _install_volume(page, max=100, base=100, knee=1, volume=100)
    full = page.evaluate(VOLUME_STATE, "a")
    _drag_volume(page, "a", 0.5)
    half = page.evaluate(VOLUME_STATE, "a")
    anchor = page.evaluate(
        """() => NekoUI.createVolume({ source: { max: 100, get: () => 50, isMuted: () => false } }).anchor"""
    )
    assert (full["track"], full["tone"], full["text"]) == (1000, "", "100%")
    assert (half["volume"], half["track"], half["tone"]) == (50, 500, "")
    # No standard-level mark to draw on a slider that has no boost range.
    assert anchor is None


@pytest.mark.frontend
def test_volume_muted_tone_greys_the_filled_part_of_the_slider(page: Page) -> None:
    _install_volume(page)
    fill = "(name) => getComputedStyle(document.getElementById('slider-' + name)).getPropertyValue('--nk-slider-fill').trim()"
    normal = page.evaluate(fill, "a")
    page.locator("#mute-a").click()
    muted = page.evaluate(fill, "a")
    hint_ink = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--nk-ink-3').trim()")
    assert normal == ""
    # Half-transparent hint ink instead of the primary colour.
    assert muted.startswith("color-mix(") and hint_ink and hint_ink in muted


# ---- Things that share a row line up by the ink of the text, whatever the font ----
#
# A row centred on its boxes (align-items: center) puts an icon on the middle of the text's
# line box, and the ink of the text is not in the middle of that box: how far off depends on
# the font. The library trims the text's box to cap height → baseline (.nk-capbox), so the
# middle of the box is the middle of the ink in every font.

# Two made-up faces of one system font whose only difference is how much room the font
# reports above and below its letters: exactly what differs between real UI fonts
# (Noto Sans SC puts the ink 1px low in its box, the Korean face 1.5px high).
ROW_FONT_FACES = """
@font-face { font-family: 'RoomAbove'; src: local('Arial'), local('Liberation Sans'), local('DejaVu Sans'), local('Helvetica'); ascent-override: 135%; descent-override: 15%; line-gap-override: 0%; }
@font-face { font-family: 'RoomBelow'; src: local('Arial'), local('Liberation Sans'), local('DejaVu Sans'), local('Helvetica'); ascent-override: 75%; descent-override: 55%; line-gap-override: 0%; }
"""

# [font family, a name in the script that font is made for, a reference glyph of that script]
ROW_FONTS = [
    ["RoomAbove", "Her volume", "H"],
    ["RoomBelow", "Her volume", "H"],
    ["'Microsoft YaHei'", "她的音量", "中"],
    ["'Malgun Gothic'", "목소리 볼륨", "한"],
    ["Georgia", "Her volume", "H"],
]

ROW_MEASURE = """async (options) => {
    const host = document.getElementById('host');
    host.replaceChildren();
    await Promise.all(options.fonts.map(([family]) => document.fonts.load('15px ' + family).catch(() => null)));
    const ctx = document.createElement('canvas').getContext('2d');
    const baselineOf = (el) => {
        const probe = document.createElement('span');
        probe.style.cssText = 'display:inline-block;width:0;height:0;vertical-align:baseline';
        el.insertBefore(probe, el.firstChild);
        const y = probe.getBoundingClientRect().bottom;
        probe.remove();
        return y;
    };
    // Middle of the ink of a reference glyph, as an offset above the baseline.
    const inkMiddle = (el, glyph) => {
        const style = getComputedStyle(el);
        ctx.font = [style.fontStyle, style.fontWeight, style.fontSize, style.fontFamily].join(' ');
        const m = ctx.measureText(glyph);
        return (m.actualBoundingBoxAscent - m.actualBoundingBoxDescent) / 2;
    };
    return options.fonts.filter(([family]) => document.fonts.check('15px ' + family)).map(([family, text, glyph]) => {
        const row = document.createElement('div');
        row.style.cssText = 'display:flex;align-items:center;gap:8px;min-height:50px;font:500 15px/1.4 ' + family;
        const icon = document.createElement('i');
        icon.style.cssText = 'flex:none;width:20px;height:20px;background:#888';
        const title = document.createElement('span');
        title.textContent = text;
        if (options.trim) title.className = 'nk-capbox';
        const value = document.createElement('span');
        value.textContent = '100%';
        value.style.cssText = 'margin-left:auto;font:400 13px/1.2 ' + (options.valueFamily || family);
        if (options.trim) value.className = 'nk-capbox--small';
        row.append(icon, title, value);
        host.appendChild(row);
        const titleBaseline = baselineOf(title);
        const iconBox = icon.getBoundingClientRect();
        return {
            family,
            // + = the icon sits below the middle of the ink of the name
            icon: Math.round(((iconBox.top + iconBox.height / 2) - (titleBaseline - inkMiddle(title, glyph))) * 100) / 100,
            // + = the value's baseline is below the name's
            value: Math.round((baselineOf(value) - titleBaseline) * 100) / 100,
            rowHeight: Math.round(row.getBoundingClientRect().height),
        };
    });
}"""


@pytest.mark.frontend
def test_capbox_puts_an_icon_on_the_middle_of_the_text_ink_in_every_font(page: Page) -> None:
    _install(page)
    page.add_style_tag(content=ROW_FONT_FACES)
    plain = page.evaluate(ROW_MEASURE, {"fonts": ROW_FONTS, "trim": False})
    trimmed = page.evaluate(ROW_MEASURE, {"fonts": ROW_FONTS, "trim": True})
    if not {"RoomAbove", "RoomBelow"} <= {row["family"] for row in plain}:
        pytest.skip("no system sans-serif to build the two test faces from")

    # Centred on the boxes, how far the icon is from the ink depends on the font
    # (the fonts disagree with each other), so no fixed nudge can be right for all of them.
    plain_icons = [row["icon"] for row in plain]
    assert max(plain_icons) - min(plain_icons) >= 1, plain
    # With the text box trimmed the icon is on the middle of the ink in all of them,
    # and the row keeps its height.
    assert all(abs(row["icon"]) <= 0.75 for row in trimmed), trimmed
    assert [row["rowHeight"] for row in trimmed] == [row["rowHeight"] for row in plain]
    assert set(row["rowHeight"] for row in plain) == {50}


@pytest.mark.frontend
def test_capbox_small_shares_a_baseline_with_the_row_name(page: Page) -> None:
    _install(page)
    page.add_style_tag(content=ROW_FONT_FACES)
    # The row name is 15px; --nk-row-cap is derived from the library's own 15px size token.
    plain = page.evaluate(ROW_MEASURE, {"fonts": ROW_FONTS, "trim": False})
    trimmed = page.evaluate(ROW_MEASURE, {"fonts": ROW_FONTS, "trim": True})
    # A value set in a different face than the name still lands on the name's baseline.
    mixed = page.evaluate(ROW_MEASURE, {"fonts": ROW_FONTS, "trim": True, "valueFamily": "RoomBelow"})
    if not {"RoomAbove", "RoomBelow"} <= {row["family"] for row in plain}:
        pytest.skip("no system sans-serif to build the two test faces from")

    assert any(abs(row["value"]) > 1 for row in plain), plain
    assert all(abs(row["value"]) <= 0.5 for row in trimmed), trimmed
    assert all(abs(row["value"]) <= 0.5 for row in mixed), mixed


@pytest.mark.frontend
def test_textline_aligns_name_button_and_value_and_keeps_the_line_height(page: Page) -> None:
    _install(page)
    result = page.evaluate(
        """(fonts) => {
            const host = document.getElementById('host');
            const ctx = document.createElement('canvas').getContext('2d');
            const baselineOf = (el) => {
                const probe = document.createElement('span');
                probe.style.cssText = 'display:inline-block;width:0;height:0;vertical-align:baseline';
                el.insertBefore(probe, el.firstChild);
                const y = probe.getBoundingClientRect().bottom;
                probe.remove();
                return y;
            };
            return fonts.map((family) => {
                host.replaceChildren();
                host.style.setProperty('--nk-font', family);
                const line = document.createElement('div');
                line.className = 'nk-textline';
                line.style.gap = '4px';
                const title = document.createElement('span');
                title.textContent = 'Her volume';
                const button = document.createElement('button');
                button.className = 'nk-mutebtn';
                const value = document.createElement('span');
                value.textContent = '100%';
                value.style.cssText = 'margin-left:auto;font:400 13px/1.2 Georgia';
                line.append(title, button, value);
                host.appendChild(line);
                const style = getComputedStyle(title);
                ctx.font = [style.fontStyle, style.fontWeight, style.fontSize, style.fontFamily].join(' ');
                const cap = ctx.measureText('H').actualBoundingBoxAscent;
                const titleBaseline = baselineOf(title);
                const box = button.getBoundingClientRect();
                return {
                    family,
                    value: Math.round((baselineOf(value) - titleBaseline) * 100) / 100,
                    button: Math.round(((box.top + box.height / 2) - (titleBaseline - cap / 2)) * 100) / 100,
                    lineHeight: Math.round(line.getBoundingClientRect().height * 10) / 10,
                    expected: Math.round(parseFloat(getComputedStyle(line).lineHeight) * 10) / 10,
                };
            });
        }""",
        ["Verdana", "'Malgun Gothic'", "'Microsoft YaHei'"],
    )
    for row in result:
        # Texts sit on one baseline exactly; the button is centred on the capitals of the name.
        assert abs(row["value"]) <= 0.1, row
        assert abs(row["button"]) <= 0.5, row
        # The row is as tall as one line of the name's type, as it was before the texts were trimmed.
        assert abs(row["lineHeight"] - row["expected"]) <= 0.5, row


# ── Field, disclosure, key recorder, meter ──────────────────────────────────


def _wide_host(page: Page, *, dark: bool = False) -> None:
    _install(page, dark=dark)
    page.evaluate(
        """() => {
            const host = document.getElementById('host');
            host.className = 'nk';
            host.style.width = '520px';
        }"""
    )


@pytest.mark.frontend
def test_field_reports_each_keystroke_and_commits_once_on_enter_or_blur(page: Page) -> None:
    _wide_host(page)
    page.evaluate(
        """() => {
            window.__inputs = [];
            window.__commits = [];
            window.__field = NekoUI.createField({
                value: 'neko.example', placeholder: 'host', ariaLabel: 'Trusted host', maxLength: 24,
                onInput: (value) => window.__inputs.push(value),
                onCommit: (value) => window.__commits.push(value),
            });
            document.getElementById('host').appendChild(window.__field.element);
        }"""
    )
    shape = page.evaluate(
        """() => {
            const { element, input } = window.__field;
            const box = element.getBoundingClientRect();
            return {
                tag: element.tagName, classes: element.className, inputType: input.type,
                label: input.getAttribute('aria-label'), placeholder: input.placeholder, max: input.maxLength,
                width: box.width, height: box.height, value: window.__field.getValue(),
            };
        }"""
    )
    assert shape == {
        "tag": "LABEL", "classes": "nk-field nk-field--row", "inputType": "text",
        "label": "Trusted host", "placeholder": "host", "max": 24,
        # Same height as the select so the two can share a row.
        "width": 220, "height": 34, "value": "neko.example",
    }

    field = page.locator(".nk-field input")
    field.click()
    page.keyboard.press("Control+a")
    page.keyboard.type("ab")
    assert page.evaluate("window.__inputs") == ["a", "ab"]
    assert page.evaluate("window.__commits") == []
    page.keyboard.press("Enter")
    # Enter again without a change, then leaving the field: nothing new to hand over.
    page.keyboard.press("Enter")
    page.mouse.click(500, 300)
    assert page.evaluate("window.__commits") == ["ab"]

    # A value set from code is the new baseline and reports nothing.
    page.evaluate("window.__field.setValue('fresh')")
    field.click()
    page.mouse.click(500, 300)
    assert page.evaluate("[window.__commits, window.__field.getValue()]") == [["ab"], "fresh"]
    field.click()
    page.keyboard.type("!")
    page.mouse.click(500, 300)
    assert page.evaluate("window.__commits") == ["ab", "fresh!"]


@pytest.mark.frontend
def test_number_field_takes_whole_numbers_only_and_flags_a_value_out_of_range(page: Page) -> None:
    _wide_host(page)
    page.evaluate(
        """() => {
            window.__commits = [];
            window.__field = NekoUI.createField({
                type: 'number', min: 1, max: 65535, value: 48911,
                onCommit: (value) => window.__commits.push(value),
            });
            document.getElementById('host').appendChild(window.__field.element);
        }"""
    )
    state = """() => ({
        value: window.__field.getValue(),
        text: window.__field.input.value,
        error: window.__field.element.classList.contains('is-error'),
        invalid: window.__field.input.getAttribute('aria-invalid'),
    })"""
    assert page.evaluate("window.__field.element.getBoundingClientRect().width") == 96
    assert page.evaluate(state) == {"value": 48911, "text": "48911", "error": False, "invalid": None}

    field = page.locator(".nk-field input")
    field.click()
    page.keyboard.press("Control+a")
    page.keyboard.type("7x0-0.0 00")
    # Only the digits get in; 700000 is past the top of the range, so the box is flagged but the number is left alone.
    assert page.evaluate(state) == {"value": 700000, "text": "700000", "error": True, "invalid": "true"}
    page.keyboard.press("Backspace")
    page.keyboard.press("Backspace")
    assert page.evaluate(state) == {"value": 7000, "text": "7000", "error": False, "invalid": None}
    page.keyboard.press("Enter")
    page.keyboard.press("Control+a")
    page.keyboard.press("Backspace")
    page.keyboard.press("Enter")
    # Empty is "no number", not zero.
    assert page.evaluate("window.__commits") == [7000, None]
    assert page.evaluate(state) == {"value": None, "text": "", "error": False, "invalid": None}

    # The caller can flag the box for its own reasons (a duplicate port); that flag stays until the caller lifts it.
    page.evaluate("window.__field.setValue(80); window.__field.setInvalid(true)")
    assert page.evaluate(state)["error"] is True
    field.click()
    page.keyboard.type("1")
    assert page.evaluate(state) == {"value": 801, "text": "801", "error": True, "invalid": "true"}
    page.evaluate("window.__field.setInvalid(false)")
    assert page.evaluate(state)["error"] is False


@pytest.mark.frontend
def test_disabled_field_takes_no_typing(page: Page) -> None:
    _wide_host(page)
    page.evaluate(
        """() => {
            window.__inputs = [];
            window.__field = NekoUI.createField({ value: 'kept', onInput: (value) => window.__inputs.push(value) });
            window.__field.setDisabled(true);
            document.getElementById('host').appendChild(window.__field.element);
        }"""
    )
    page.locator(".nk-field").click(force=True)
    page.keyboard.type("x")
    assert page.evaluate("[window.__inputs, window.__field.getValue(), window.__field.element.getAttribute('aria-disabled')]") == [
        [], "kept", "true",
    ]


@pytest.mark.frontend
@pytest.mark.parametrize("dark", [False, True])
def test_field_shows_focus_on_its_frame_not_on_the_input_inside(page: Page, dark: bool) -> None:
    _wide_host(page, dark=dark)
    # dark-mode.css draws a sky-blue outline and glow on every focused input.
    page.add_style_tag(
        content="[data-theme='dark'] input:focus-visible { outline: 2px solid #4aa3df; box-shadow: 0 0 0 4px rgba(74,163,223,.25); }"
    )
    page.evaluate("document.getElementById('host').appendChild(NekoUI.createField({ value: 'a' }).element)")
    page.keyboard.press("Tab")
    result = page.evaluate(
        """() => {
            const frame = document.querySelector('.nk-field');
            const input = frame.querySelector('input');
            const probe = document.createElement('i');
            probe.style.color = 'var(--nk-primary)';
            frame.appendChild(probe);
            const primary = getComputedStyle(probe).color;
            probe.remove();
            return {
                focused: document.activeElement === input,
                inputOutline: getComputedStyle(input).outlineStyle,
                inputShadow: getComputedStyle(input).boxShadow,
                frameBorder: getComputedStyle(frame).borderTopColor === primary,
            };
        }"""
    )
    page.wait_for_timeout(560)
    settled = page.evaluate(
        """() => {
            const frame = document.querySelector('.nk-field');
            const probe = document.createElement('i');
            probe.style.color = 'var(--nk-primary)';
            frame.appendChild(probe);
            const primary = getComputedStyle(probe).color;
            probe.remove();
            return getComputedStyle(frame).borderTopColor === primary;
        }"""
    )
    assert result["focused"] is True
    assert result["inputOutline"] == "none" and result["inputShadow"] == "none"
    assert settled is True


@pytest.mark.frontend
def test_disclosure_opens_from_its_heading_and_reports_only_user_toggles(page: Page) -> None:
    _wide_host(page)
    page.evaluate(
        """() => {
            window.__toggles = [];
            window.__fold = NekoUI.createDisclosure({
                title: 'Needs a restart', hint: 'Rarely changed',
                onToggle: (open) => window.__toggles.push(open),
            });
            const row = document.createElement('div');
            row.textContent = 'inside';
            window.__fold.body.appendChild(row);
            document.getElementById('host').appendChild(window.__fold.element);
        }"""
    )
    state = """() => {
        const { head, body, element } = window.__fold;
        return {
            expanded: head.getAttribute('aria-expanded'),
            controls: head.getAttribute('aria-controls') === body.id && !!body.id,
            hidden: body.hidden,
            shown: body.getBoundingClientRect().height > 0,
            open: window.__fold.isOpen(),
            mark: element.getAttribute('data-open'),
        };
    }"""
    closed = {"expanded": "false", "controls": True, "hidden": True, "shown": False, "open": False, "mark": "false"}
    opened = {"expanded": "true", "controls": True, "hidden": False, "shown": True, "open": True, "mark": "true"}
    assert page.evaluate("[window.__fold.head.tagName, window.__fold.head.type]") == ["BUTTON", "button"]
    assert page.evaluate(state) == closed

    page.locator(".nk-disclosure__head").click()
    assert page.evaluate(state) == opened
    # From the keyboard: it is a real button.
    page.locator(".nk-disclosure__head").focus()
    page.keyboard.press("Enter")
    assert page.evaluate(state) == closed
    page.keyboard.press("Space")
    assert page.evaluate(state) == opened
    assert page.evaluate("window.__toggles") == [True, False, True]

    page.evaluate("window.__fold.setOpen(false)")
    assert page.evaluate(state) == closed
    assert page.evaluate("window.__toggles") == [True, False, True]


@pytest.mark.frontend
def test_disclosure_heading_lines_up_like_a_settings_row_with_and_without_a_note(page: Page) -> None:
    _wide_host(page)
    result = page.evaluate(
        """() => {
            const host = document.getElementById('host');
            const withNote = NekoUI.createDisclosure({ title: 'Startup animation', hint: 'Source, size and playback' });
            const bare = NekoUI.createDisclosure({ title: 'Needs a restart', open: true });
            host.append(withNote.element, bare.element);
            const centre = (node) => { const box = node.getBoundingClientRect(); return box.top + box.height / 2; };
            return [withNote, bare].map((fold) => {
                const head = fold.head.getBoundingClientRect();
                const title = fold.head.querySelector('.nk-disclosure__title').getBoundingClientRect();
                const arrow = fold.head.querySelector('.nk-disclosure__arrow');
                return {
                    height: head.height,
                    titleLeft: title.left - head.left,
                    arrowRight: head.right - arrow.getBoundingClientRect().right,
                    arrowOffCentre: Math.abs(centre(arrow) - centre(fold.head)),
                    turned: getComputedStyle(arrow).transform !== 'none',
                };
            });
        }"""
    )
    page.wait_for_timeout(360)
    turned = page.evaluate(
        "() => Array.from(document.querySelectorAll('.nk-disclosure__arrow')).map((a) => getComputedStyle(a).transform !== 'none')"
    )
    with_note, bare = result
    # As tall as a row in a settings card (the note adds a second line), name flush left, arrow flush right
    # and centred on the row.
    assert bare["height"] == 60, bare
    assert 60 < with_note["height"] < 68, with_note
    for row in result:
        assert row["titleLeft"] == 0 and row["arrowRight"] == 0, row
        assert row["arrowOffCentre"] <= 0.5, row
    assert turned == [False, True]


def _install_recorder(page: Page, *, value: str = "F2", with_clear: bool = True, dark: bool = False) -> None:
    _wide_host(page, dark=dark)
    page.evaluate(
        """([value, withClear]) => {
            window.__records = [];
            window.__focus = [];
            window.__clears = 0;
            window.__outside = [];
            // Stands in for the page's own shortcuts and the settings window's "Esc closes me".
            document.addEventListener('keydown', (event) => window.__outside.push(event.key), true);
            const options = {
                value, placeholder: 'Not set', recordingText: 'Press a key', ariaLabel: 'Voice session', clearLabel: 'Clear',
                parse: (event) => {
                    if (['Control', 'Alt', 'Shift', 'Meta'].includes(event.key)) return null;
                    const parts = [];
                    if (event.ctrlKey) parts.push('Ctrl');
                    if (event.shiftKey) parts.push('Shift');
                    parts.push(event.key.length === 1 ? event.key.toUpperCase() : event.key);
                    return parts.join('+');
                },
                onRecord: (key) => window.__records.push(key),
                onFocusChange: (active) => window.__focus.push(active),
            };
            if (withClear) options.onClear = () => { window.__clears += 1; window.__rec.setValue(''); };
            window.__rec = NekoUI.createKeyRecorder(options);
            document.getElementById('host').appendChild(window.__rec.element);
            const next = document.createElement('button');
            next.id = 'after';
            next.textContent = 'after';
            document.getElementById('host').appendChild(next);
        }""",
        [value, with_clear],
    )


RECORDER_STATE = """() => {
    const root = window.__rec.element;
    const clear = root.querySelector('.nk-keyrec__clear');
    return {
        text: root.querySelector('.nk-keyrec__text').textContent,
        recording: root.getAttribute('data-recording'),
        pressed: window.__rec.key.getAttribute('aria-pressed'),
        empty: root.getAttribute('data-empty'),
        value: window.__rec.getValue(),
        clearShown: clear ? !clear.hidden : null,
    };
}"""


@pytest.mark.frontend
def test_key_recorder_takes_the_next_key_press_and_keeps_it_from_the_rest_of_the_page(page: Page) -> None:
    _install_recorder(page)
    box = page.evaluate("(() => { const b = window.__rec.element.getBoundingClientRect(); return [b.width, b.height]; })()")
    assert box == [168, 34]
    assert page.evaluate(RECORDER_STATE) == {
        "text": "F2", "recording": "false", "pressed": "false", "empty": "false", "value": "F2", "clearShown": True,
    }

    page.locator(".nk-keyrec__key").click()
    assert page.evaluate(RECORDER_STATE) == {
        "text": "Press a key", "recording": "true", "pressed": "true", "empty": "false", "value": "F2", "clearShown": False,
    }
    # A modifier on its own is not a shortcut yet: keep waiting.
    page.keyboard.down("Control")
    assert page.evaluate(RECORDER_STATE)["recording"] == "true"
    page.keyboard.down("Shift")
    page.keyboard.press("F5")
    page.keyboard.up("Shift")
    page.keyboard.up("Control")
    assert page.evaluate(RECORDER_STATE) == {
        "text": "Ctrl+Shift+F5", "recording": "false", "pressed": "false", "empty": "false", "value": "Ctrl+Shift+F5",
        "clearShown": True,
    }
    assert page.evaluate("[window.__records, window.__focus]") == [["Ctrl+Shift+F5"], [True, False]]
    # Nothing pressed while recording reached the page's own key handlers.
    assert page.evaluate("window.__outside") == []
    # Once recording is over, keys go where they always went.
    page.keyboard.press("F9")
    assert page.evaluate("window.__outside") == ["F9"]


@pytest.mark.frontend
def test_key_recorder_escape_and_clicking_elsewhere_leave_the_binding_alone(page: Page) -> None:
    _install_recorder(page)
    key = page.locator(".nk-keyrec__key")
    key.click()
    page.keyboard.press("Escape")
    after_escape = page.evaluate(RECORDER_STATE)
    # Esc ended the recording here and went no further (it would have closed the settings window).
    assert page.evaluate("window.__outside") == []
    key.click()
    page.mouse.click(500, 300)
    after_outside = page.evaluate(RECORDER_STATE)
    key.click()
    key.click()
    after_second_click = page.evaluate(RECORDER_STATE)

    for state in (after_escape, after_outside, after_second_click):
        assert state["recording"] == "false" and state["text"] == "F2" and state["value"] == "F2", state
    assert page.evaluate("[window.__records, window.__focus]") == [[], [True, False, True, False, True, False]]


@pytest.mark.frontend
def test_key_recorder_from_the_keyboard_space_can_be_bound_and_tab_moves_on(page: Page) -> None:
    _install_recorder(page)
    key = page.locator(".nk-keyrec__key")
    key.focus()
    # Focus alone does not start recording: tabbing through a list of these must not trap the keyboard.
    assert page.evaluate(RECORDER_STATE)["recording"] == "false"
    page.keyboard.press("Enter")
    assert page.evaluate(RECORDER_STATE)["recording"] == "true"
    page.keyboard.press("Space")
    # Space was recorded, and letting go of it did not click the box back into recording.
    assert page.evaluate(RECORDER_STATE) == {
        "text": " ", "recording": "false", "pressed": "false", "empty": "false", "value": " ", "clearShown": True,
    }
    page.keyboard.press("Enter")
    assert page.evaluate(RECORDER_STATE)["recording"] == "true"
    page.keyboard.press("Tab")
    state = page.evaluate(RECORDER_STATE)
    assert state["recording"] == "false" and state["value"] == " "
    assert page.evaluate("document.activeElement !== window.__rec.key") is True
    assert page.evaluate("window.__records") == [" "]


@pytest.mark.frontend
def test_key_recorder_clear_button_shows_only_with_a_binding_and_empty_reads_as_a_placeholder(page: Page) -> None:
    _install_recorder(page)
    clear = page.locator(".nk-keyrec__clear")
    assert clear.get_attribute("aria-label") == "Clear"
    clear.click()
    assert page.evaluate("window.__clears") == 1
    assert page.evaluate(RECORDER_STATE) == {
        "text": "Not set", "recording": "false", "pressed": "false", "empty": "true", "value": "", "clearShown": False,
    }
    # Values set from code report nothing.
    page.evaluate("window.__rec.setValue('F7')")
    assert page.evaluate(RECORDER_STATE)["clearShown"] is True
    assert page.evaluate("[window.__records, window.__focus]") == [[], []]

    page.evaluate("window.__rec.setInvalid(true)")
    assert page.evaluate("window.__rec.element.classList.contains('is-error')") is True
    page.evaluate("window.__rec.setInvalid(false); window.__rec.setDisabled(true)")
    page.locator(".nk-keyrec__key").click(force=True)
    assert page.evaluate(RECORDER_STATE)["recording"] == "false"
    assert page.evaluate("window.__rec.element.getAttribute('aria-disabled')") == "true"


@pytest.mark.frontend
def test_key_recorder_without_a_clear_handler_has_no_clear_button(page: Page) -> None:
    _install_recorder(page, with_clear=False)
    assert page.locator(".nk-keyrec__clear").count() == 0
    assert page.evaluate(RECORDER_STATE)["clearShown"] is None


@pytest.mark.frontend
def test_meter_fills_to_the_level_and_takes_its_colour_from_the_tone(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    _wide_host(page)
    page.evaluate(
        """() => {
            window.__meter = NekoUI.createMeter({ ariaLabel: 'Input level' });
            document.getElementById('host').appendChild(window.__meter.element);
        }"""
    )
    read = """async ([percent, tone]) => {
        const meter = window.__meter;
        meter.set(percent, tone);
        await new Promise((resolve) => setTimeout(resolve, 360));
        const root = meter.element.getBoundingClientRect();
        const fill = meter.element.querySelector('.nk-meter__fill');
        // A fresh probe per colour, outside the panel: inside it every element transitions its colour.
        const colour = (name) => {
            const probe = document.createElement('i');
            probe.style.color = `var(${name})`;
            document.body.appendChild(probe);
            const value = getComputedStyle(probe).color;
            probe.remove();
            return value;
        };
        const named = { primary: colour('--nk-primary'), boost: colour('--nk-boost'), danger: colour('--nk-danger') };
        const painted = getComputedStyle(fill).backgroundColor;
        const lit = getComputedStyle(fill).backgroundImage.startsWith('linear-gradient(');
        return {
            width: root.width, height: root.height,
            fill: Math.round(fill.getBoundingClientRect().width),
            colour: lit ? 'lit' : Object.keys(named).find((name) => named[name] === painted) || 'other',
            now: meter.element.getAttribute('aria-valuenow'),
            tone: meter.element.getAttribute('data-tone'),
            role: meter.element.getAttribute('role'),
            label: meter.element.getAttribute('aria-label'),
        };
    }"""
    idle = page.evaluate(read, [0, "idle"])
    assert idle == {
        "width": 168, "height": 8, "fill": 0, "colour": "lit", "now": "0", "tone": "idle",
        "role": "meter", "label": "Input level",
    }
    normal = page.evaluate(read, [50, "normal"])
    assert (normal["fill"], normal["colour"], normal["now"]) == (84, "lit", "50")
    high = page.evaluate(read, [80, "high"])
    assert (high["fill"], high["colour"]) == (134, "boost")
    clipping = page.evaluate(read, [140, "clipping"])
    # Past the end is the end.
    assert (clipping["fill"], clipping["colour"], clipping["now"]) == (168, "danger", "100")
    low = page.evaluate(read, [10, "low"])
    assert (low["fill"], low["colour"]) == (17, "other")
    # Waiting for sound, or a tone it does not know: the bar is dark.
    waiting = page.evaluate(read, [30, "waiting"])
    assert (waiting["fill"], waiting["tone"]) == (0, "waiting")
    unknown = page.evaluate(read, ["x", "loud"])
    assert (unknown["fill"], unknown["tone"], unknown["now"]) == (0, "idle", "0")


# ---------------------------------------------------------------------------
# The two themes (docs/design/ui-overhaul/00-design-language.md): what "lit" looks like,
# the two kinds of glass, and the motion that goes with each theme.
# ---------------------------------------------------------------------------

LIT_BY_THEME = [
    (False, "linear-gradient(90deg, rgb(64, 197, 241), rgb(217, 182, 216))"),
    (True, "linear-gradient(90deg, rgb(255, 208, 116), rgb(243, 179, 184))"),
]


@pytest.mark.frontend
@pytest.mark.parametrize(("dark", "lit"), LIT_BY_THEME)
def test_lit_is_drawn_one_way_on_every_control(page: Page, dark: bool, lit: str) -> None:
    page.emulate_media(reduced_motion="reduce")
    _wide_host(page, dark=dark)
    result = page.evaluate(
        """(lit) => {
            const host = document.getElementById('host');
            const add = (node) => { host.appendChild(node); return node; };
            const on = add(NekoUI.createSwitch({ checked: true }).element);
            const off = add(NekoUI.createSwitch({ checked: false }).element);
            const check = NekoUI.createCheck({ title: 'Topic', checked: true });
            add(check.element);
            const track = NekoUI.createTrack({ value: 2, options: [{ value: 1, label: 'a' }, { value: 2, label: 'b' }] });
            add(track.element);
            const primary = add(NekoUI.createButton({ label: 'Save', variant: 'primary' }));
            const layers = (node, pseudo) => getComputedStyle(node, pseudo).backgroundImage;
            const sizes = (node) => getComputedStyle(node).backgroundSize.split(', ');
            const chosen = track.element.querySelector('[aria-checked="true"]');
            const mark = check.element.querySelector('.nk-pawmark');
            return {
                // Switch: the soft front of the wash on top, the lit gradient under it, as wide as --nk-wash (full only while on).
                switchOn: [layers(on).includes(lit), sizes(on)[1]],
                switchOff: [layers(off).includes(lit), sizes(off)[1]],
                // Paw mark: the lit gradient alone, spreading out from the middle.
                mark: [layers(mark) === lit, getComputedStyle(mark).backgroundSize],
                disc: layers(chosen, '::before') === lit,
                button: layers(primary) === lit,
            };
        }""",
        lit,
    )
    assert result == {
        "switchOn": [True, "100% 100%"],
        "switchOff": [True, "0% 100%"],
        "mark": [True, "100% 100%"],
        "disc": True,
        "button": True,
    }


@pytest.mark.frontend
def test_slider_and_meter_show_the_front_part_of_one_gradient(page: Page) -> None:
    # The lit gradient spans the whole groove; the filled part only uncovers its beginning. The fill is a
    # layer as wide as --p, so the gradient's end stop has to sit at 100 / p of that layer: --p-inv.
    _wide_host(page)
    result = page.evaluate(
        """() => {
            const host = document.getElementById('host');
            const slider = NekoUI.createSlider({ min: 0, max: 200, value: 50 });
            const input = slider.element || slider.input || slider;
            host.appendChild(input);
            const meter = NekoUI.createMeter({});
            host.appendChild(meter.element);
            meter.set(40, 'normal');
            const read = (node) => [node.style.getPropertyValue('--p'), node.style.getPropertyValue('--p-inv')];
            const before = read(input);
            input.value = 0;
            return { before, atZero: read(input), meter: read(meter.element) };
        }"""
    )
    assert result == {
        "before": ["25%", "4"],
        # Nothing filled: the inverse is capped instead of dividing by zero.
        "atZero": ["0%", "200"],
        "meter": ["40%", "2.5"],
    }


@pytest.mark.frontend
def test_a_control_flashes_only_when_the_user_lights_it(page: Page) -> None:
    _wide_host(page)
    page.evaluate(
        """() => {
            const host = document.getElementById('host');
            window.__switch = NekoUI.createSwitch({ checked: false });
            window.__check = NekoUI.createCheck({ title: 'Topic', checked: false });
            window.__track = NekoUI.createTrack({ value: 1, options: [{ value: 1, label: 'a' }, { value: 2, label: 'b' }] });
            [window.__switch.element, window.__check.element, window.__track.element].forEach((node) => host.appendChild(node));
        }"""
    )
    state = """() => ({
        switch: window.__switch.input.classList.contains('is-just-lit'),
        mark: window.__check.element.querySelector('.nk-pawmark').classList.contains('is-just-lit'),
        stops: Array.from(window.__track.element.querySelectorAll('button')).map((b) => b.classList.contains('is-just-lit')),
    })"""
    # Set from code (a panel opening with things already on): nothing flashes.
    page.evaluate(
        "() => { window.__switch.setChecked(true); window.__check.setChecked(true); window.__track.setValue(2); }"
    )
    assert page.evaluate(state) == {"switch": False, "mark": False, "stops": [False, False]}
    page.evaluate(
        "() => { window.__switch.setChecked(false); window.__check.setChecked(false); window.__track.setValue(1); }"
    )

    page.locator("input.nk-switch").click()
    page.locator(".nk-check").click()
    page.locator(".nk-track > button").nth(1).click()
    lit = page.evaluate(state)
    names = page.evaluate(
        """() => ({
            switch: getComputedStyle(window.__switch.input).animationName,
            disc: getComputedStyle(window.__track.element.querySelectorAll('button')[1], '::before').animationName,
            star: getComputedStyle(window.__track.element.querySelectorAll('button')[1], '::after').animationName,
        })"""
    )
    assert lit == {"switch": True, "mark": True, "stops": [False, True]}
    # Day: the fill washes across, the disc blooms from its centre, the star turns a quarter.
    assert names == {"switch": "nk-wash", "disc": "nk-bloom, none", "star": "nk-twinkle"}

    # The class takes itself off once everything in that moment has played.
    page.wait_for_timeout(1700)
    assert page.evaluate(state) == {"switch": False, "mark": False, "stops": [False, False]}

    # Turning something off is not "being lit".
    page.locator("input.nk-switch").click()
    page.locator(".nk-check").click()
    assert page.evaluate(state) == {"switch": False, "mark": False, "stops": [False, False]}


@pytest.mark.frontend
def test_flash_does_nothing_under_reduced_motion(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    _wide_host(page)
    flashed = page.evaluate(
        """() => {
            const control = NekoUI.createSwitch({ checked: false });
            document.getElementById('host').appendChild(control.element);
            control.input.click();
            const block = document.createElement('div');
            document.getElementById('host').appendChild(block);
            NekoUI.flash(block);
            return [control.input.classList.contains('is-just-lit'), block.classList.contains('is-just-lit')];
        }"""
    )
    assert flashed == [False, False]


@pytest.mark.frontend
@pytest.mark.parametrize("dark", [False, True])
def test_glass_swaps_the_ink_and_cards_inside_it_swap_it_back(page: Page, dark: bool) -> None:
    _install(page, dark=dark)
    result = page.evaluate(
        """() => {
            const host = document.getElementById('host');
            host.innerHTML = '<section class="nk nk-glass--sky" id="sky"><p id="on-sky">a</p>'
                + '<div class="nk-groupcard"><p id="on-card">b</p></div></section>'
                + '<section class="nk nk-glass--ice" id="ice"><p id="on-ice">c</p></section>';
            const ink = (id, name) => {
                const probe = document.createElement('i');
                probe.style.color = `var(${name})`;
                document.getElementById(id).appendChild(probe);
                const value = getComputedStyle(probe).color;
                probe.remove();
                return value;
            };
            const root = (name) => ink('host', name);
            const texture = getComputedStyle(document.getElementById('sky'), '::before');
            return {
                skyInk: ink('on-sky', '--nk-ink') === root('--nk-ink-sky'),
                skyIcons: ink('on-sky', '--nk-primary-ink') === root('--nk-icon'),
                cardInk: ink('on-card', '--nk-ink') === root('--nk-ink-ice'),
                cardPrimaryInk: ink('on-card', '--nk-primary-ink') === root('--nk-primary-ink-base'),
                iceInk: ink('on-ice', '--nk-ink') === root('--nk-ink-ice'),
                skyFill: getComputedStyle(document.getElementById('sky')).backgroundImage.startsWith('linear-gradient('),
                isolated: getComputedStyle(document.getElementById('sky')).isolation,
                blur: getComputedStyle(document.getElementById('sky')).backdropFilter,
                blend: texture.mixBlendMode,
                textureOpacity: texture.opacity,
                hasTexture: texture.backgroundImage !== 'none',
            };
        }"""
    )
    assert result == {
        "skyInk": True,
        "skyIcons": True,
        "cardInk": True,
        "cardPrimaryInk": True,
        "iceInk": True,
        "skyFill": True,
        "isolated": "isolate",
        # Painted glass: the desktop window is transparent and cannot blur what is behind it.
        "blur": "none",
        "blend": "multiply",
        # Sunlight through the window by day; no texture at night.
        "textureOpacity": "0" if dark else "0.78",
        "hasTexture": not dark,
    }


@pytest.mark.frontend
def test_each_theme_has_its_own_tempo_and_neither_bounces(page: Page) -> None:
    _install(page)
    read = """() => {
        const own = getComputedStyle(document.documentElement);
        const value = (name) => own.getPropertyValue(name).trim();
        const panel = document.createElement('div');
        panel.className = 'nk-surface-enter';
        document.body.appendChild(panel);
        const entrance = getComputedStyle(panel).animationName;
        panel.remove();
        return {
            base: value('--nk-t-base'), glow: value('--nk-t-glow'),
            bounceIsPlain: value('--nk-ease-bounce') === value('--nk-ease'),
            press: value('--nk-press'), entrance,
        };
    }"""
    day = page.evaluate(read)
    page.evaluate("document.documentElement.setAttribute('data-theme', 'dark')")
    night = page.evaluate(read)
    # Day: slow and soft, panels float up. Night: quick, then an afterglow; panels come up out of the dark.
    assert day == {"base": "360ms", "glow": "900ms", "bounceIsPlain": True, "press": ".97", "entrance": "nk-rise, none"}
    assert night == {"base": "150ms", "glow": "800ms", "bounceIsPlain": True, "press": ".97", "entrance": "nk-rise, nk-ignite"}


MOMENT_SETUP = """() => {
    const host = document.getElementById('host');
    window.__switch = NekoUI.createSwitch({ checked: false });
    window.__check = NekoUI.createCheck({ title: 'Topic', checked: false });
    window.__track = NekoUI.createTrack({ value: 1, options: [{ value: 1, label: 'a' }, { value: 2, label: 'b' }] });
    window.__button = NekoUI.createButton({ label: 'Save', variant: 'primary' });
    [window.__switch.element, window.__check.element, window.__track.element, window.__button].forEach((node) => host.appendChild(node));
}"""

MOMENT_READ = """() => {
    const name = (node, pseudo) => getComputedStyle(node, pseudo).animationName;
    const stop = window.__track.element.querySelectorAll('button')[1];
    const mark = window.__check.element.querySelector('.nk-pawmark');
    return {
        switch: name(window.__switch.input),
        disc: name(stop, '::before'),
        star: name(stop, '::after'),
        mark: name(mark),
        paw: name(mark, '::after'),
        button: name(window.__button),
        corner: name(window.__button, '::after'),
        sparks: name(window.__button, '::before'),
    };
}"""


@pytest.mark.frontend
def test_the_two_themes_light_up_with_different_kinds_of_motion(page: Page) -> None:
    # One motion with two sets of numbers is too hard to tell apart.
    # They are different animations now: by day light spreads in, by night it is struck and left to fade.
    seen = {}
    for dark in (False, True):
        _wide_host(page, dark=dark)
        page.evaluate(MOMENT_SETUP)
        # Clicked from inside the page and read in the same breath: the moment is over in well under a second.
        seen[dark] = page.evaluate(
            """(read) => {
                window.__switch.input.click();
                window.__check.input.click();
                window.__track.setValue(2);
                NekoUI.flash(window.__track.element.querySelectorAll('button')[1]);
                NekoUI.flash(window.__button);
                return (0, eval)('(' + read + ')')();
            }""",
            MOMENT_READ,
        )
    assert seen[False] == {
        "switch": "nk-wash", "disc": "nk-bloom, none", "star": "nk-twinkle",
        "mark": "nk-wash, nk-paw-press", "paw": "nk-paw-stamp",
        "button": "nk-wash", "corner": "nk-twinkle", "sparks": "none",
    }
    assert seen[True] == {
        "switch": "nk-flare", "disc": "nk-flare, nk-sparks", "star": "nk-starburst",
        "mark": "nk-flare, nk-paw-press", "paw": "nk-paw-stamp",
        "button": "nk-flare", "corner": "nk-starburst", "sparks": "nk-sparks",
    }
    # Nothing either theme plays at that moment is shared, apart from the paw coming down on a check box.
    for part in ("switch", "disc", "star", "button", "corner", "sparks"):
        assert seen[False][part] != seen[True][part]


@pytest.mark.frontend
def test_the_two_tempos_are_far_enough_apart_to_see(page: Page) -> None:
    _install(page)
    read = """() => {
        const own = getComputedStyle(document.documentElement);
        const ms = (name) => {
            const text = own.getPropertyValue(name).trim();
            return /ms$/.test(text) ? parseFloat(text) : parseFloat(text) * 1000;
        };
        const number = (name) => parseFloat(own.getPropertyValue(name));
        return {
            fast: ms('--nk-t-fast'), base: ms('--nk-t-base'), slow: ms('--nk-t-slow'),
            lit: ms('--nk-t-lit'), knob: ms('--nk-t-knob'), paw: ms('--nk-t-paw'),
            flare: number('--nk-flare-gain'), ring: number('--nk-flare-ring'), front: number('--nk-wash-front-a'),
            sheen: number('--nk-sheen-a'), shift: number('--nk-rise-shift'),
        };
    }"""
    day = page.evaluate(read)
    page.evaluate("document.documentElement.setAttribute('data-theme', 'dark')")
    night = page.evaluate(read)
    # A fifth apart was not visible. Every shared duration is at least twice as long by day,
    # and lighting up takes several times longer.
    for name in ("fast", "base", "slow", "knob", "paw"):
        assert day[name] >= night[name] * 2, name
    assert day["lit"] >= night["lit"] * 4
    # What each theme does not do is switched off, not merely turned down.
    assert (day["flare"], day["ring"]) == (0, 0) and night["flare"] > 0 and night["ring"] > 0
    assert day["front"] > 0 and night["front"] == 0
    assert day["sheen"] > 0 and night["sheen"] == 0
    assert day["shift"] > 0 and night["shift"] == 0


@pytest.mark.frontend
def test_nothing_plays_when_the_user_asked_for_less_motion(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    for dark in (False, True):
        _wide_host(page, dark=dark)
        page.evaluate(MOMENT_SETUP)
        page.locator("input.nk-switch").click()
        page.locator(".nk-check").click()
        page.locator(".nk-track > button").nth(1).click()
        page.evaluate("() => NekoUI.flash(window.__button)")
        state = page.evaluate(
            """() => ({
                marked: document.querySelectorAll('.is-just-lit, .is-just-unlit').length,
                // Keyframe animations only: state changes still go through (instant) transitions.
                running: document.getAnimations().filter((animation) => animation.animationName && animation.playState === 'running').length,
                // The states are simply there: the switch is fully lit, the box filled, the paw showing.
                wash: getComputedStyle(window.__switch.input).getPropertyValue('--nk-wash').trim(),
                filled: getComputedStyle(window.__check.element.querySelector('.nk-pawmark')).backgroundSize,
                paw: getComputedStyle(window.__check.element.querySelector('.nk-pawmark'), '::after').opacity,
            })"""
        )
        assert state == {"marked": 0, "running": 0, "wash": "1", "filled": "100% 100%", "paw": "1"}
        # The panel's own entrance pieces are off as well.
        names = page.evaluate(
            """() => {
                const panel = document.createElement('div');
                panel.className = 'nk-glass--sky nk-shell-enter nk-streak-enter';
                document.body.appendChild(panel);
                const name = getComputedStyle(panel, '::after').animationName;
                panel.remove();
                return name;
            }"""
        )
        assert names == "none"


@pytest.mark.frontend
def test_the_paw_stamps_down_when_the_user_ticks_and_lifts_when_they_untick(page: Page) -> None:
    _wide_host(page)
    page.evaluate(MOMENT_SETUP)
    read = """() => {
        const mark = window.__check.element.querySelector('.nk-pawmark');
        return {
            classes: ['is-just-lit', 'is-just-unlit'].filter((name) => mark.classList.contains(name)),
            box: getComputedStyle(mark).animationName,
            paw: getComputedStyle(mark, '::after').animationName,
            shadow: getComputedStyle(mark, '::before').animationName,
        };
    }"""
    # Set from code: the box fills and the paw fades in with it, but nothing stamps.
    page.evaluate("() => window.__check.setChecked(true)")
    assert page.evaluate(read) == {"classes": [], "box": "none", "paw": "none", "shadow": "none"}
    page.evaluate("() => window.__check.setChecked(false)")

    click_and_read = """(read) => { window.__check.input.click(); return (0, eval)('(' + read + ')')(); }"""
    assert page.evaluate(click_and_read, read) == {
        "classes": ["is-just-lit"], "box": "nk-wash, nk-paw-press", "paw": "nk-paw-stamp", "shadow": "nk-paw-shade",
    }
    page.wait_for_timeout(1100)
    assert page.evaluate(read)["classes"] == []

    assert page.evaluate(click_and_read, read) == {"classes": ["is-just-unlit"], "box": "none", "paw": "nk-paw-lift", "shadow": "nk-paw-lift"}
    # Lifting off is quicker than coming down.
    tempo = page.evaluate(
        """() => {
            const own = getComputedStyle(document.documentElement);
            return [parseFloat(own.getPropertyValue('--nk-t-paw')), parseFloat(own.getPropertyValue('--nk-t-paw-lift'))];
        }"""
    )
    assert tempo[1] < tempo[0]
    page.wait_for_timeout(900)
    assert page.evaluate(read)["classes"] == []


@pytest.mark.frontend
def test_legacy_switches_and_check_boxes_get_the_same_moment_when_the_user_flips_them(page: Page) -> None:
    # The quick panel's rows and the topic boxes are built by legacy code, not by the factories, so nothing
    # calls NekoUI.flash for them. The library watches clicks: off before, on after means the user lit it.
    _wide_host(page)
    page.evaluate(
        """() => {
            const host = document.getElementById('host');
            host.innerHTML = '<div class="nk-toggle-row" id="row"><label>Row</label>'
                + '<div class="nk-switch-shim" id="shim" aria-checked="false"><div></div></div></div>'
                + '<div class="nk-topic" id="topic"><input type="checkbox" id="topic-box"><i class="nk-pawmark" id="topic-mark"></i><label>Topic</label></div>';
            const shim = document.getElementById('shim');
            // Legacy rows flip their own state in their click handler.
            document.getElementById('row').addEventListener('click', () => {
                shim.setAttribute('aria-checked', shim.getAttribute('aria-checked') === 'true' ? 'false' : 'true');
            });
            const box = document.getElementById('topic-box');
            document.getElementById('topic').addEventListener('click', (event) => {
                if (event.target !== box) box.checked = !box.checked;
            });
        }"""
    )
    # Which of the two marks each element was given in the moments after the click. (Recorded as they are added:
    # the legacy switch has no styles on this bare page, so its mark is taken off again at once.)
    read = """async (id) => {
        const seen = { shim: new Set(), mark: new Set() };
        const watch = (key, node) => {
            const observer = new MutationObserver(() => {
                ['is-just-lit', 'is-just-unlit'].forEach((name) => { if (node.classList.contains(name)) seen[key].add(name); });
            });
            observer.observe(node, { attributes: true, attributeFilter: ['class'] });
            return observer;
        };
        const observers = [watch('shim', document.getElementById('shim')), watch('mark', document.getElementById('topic-mark'))];
        document.getElementById(id).click();
        await new Promise((resolve) => setTimeout(resolve, 120));
        observers.forEach((observer) => observer.disconnect());
        return { shim: Array.from(seen.shim), mark: Array.from(seen.mark) };
    }"""
    assert page.evaluate(read, "row") == {"shim": ["is-just-lit"], "mark": []}
    assert page.evaluate(read, "topic") == {"shim": [], "mark": ["is-just-lit"]}
    page.wait_for_timeout(1200)
    # Switching a row off is not a moment; unticking a box lifts the paw.
    assert page.evaluate(read, "row") == {"shim": [], "mark": []}
    assert page.evaluate(read, "topic") == {"shim": [], "mark": ["is-just-unlit"]}
    # Changed from code (no click): nothing.
    page.wait_for_timeout(700)
    seen = page.evaluate(
        """async () => {
            const marked = [];
            const observer = new MutationObserver(() => marked.push(document.querySelectorAll('.is-just-lit, .is-just-unlit').length));
            observer.observe(document.getElementById('host'), { attributes: true, attributeFilter: ['class'], subtree: true });
            document.getElementById('shim').setAttribute('aria-checked', 'true');
            document.getElementById('topic-box').checked = true;
            await new Promise((resolve) => setTimeout(resolve, 120));
            observer.disconnect();
            return marked.filter((count) => count > 0).length;
        }"""
    )
    assert seen == 0


# --- A control that stops being lit ends its moment there and then --------------------------------
# The moment (is-just-lit) paints the lit fill over the control whatever state it is in. Picking the
# other option of a pair, or another section, while the first one was still lighting up left the first
# one with the lit fill under the ink of an unpicked control until its animation ran out, and then the
# fill went in one frame. A switch flipped back off kept spreading its fill by day the same way.

UNLIT_PAIR_SETUP = """(kind) => {
    const host = document.getElementById('host');
    if (kind === 'seg') {
        // A segmented choice marking the picked one with aria-pressed; the library lights it on click.
        host.innerHTML = '<div class="nk-seg"><button type="button" aria-pressed="false">A</button>'
            + '<button type="button" aria-pressed="false">B</button></div>';
        const seg = host.firstElementChild;
        seg.addEventListener('click', (event) => {
            const picked = event.target.closest('button');
            seg.querySelectorAll('button').forEach((button) => button.setAttribute('aria-pressed', String(button === picked)));
        });
        [window.__first, window.__second] = seg.children;
        window.__pick = (button) => button.click();
    } else if (kind === 'tabs') {
        // The voice clone page: tabs inside .nk-seg, marked with the active class and aria-selected.
        host.innerHTML = '<div class="nk-seg" role="tablist">'
            + '<button type="button" role="tab" class="active" aria-selected="true">A</button>'
            + '<button type="button" role="tab" aria-selected="false">B</button></div>';
        const seg = host.firstElementChild;
        seg.addEventListener('click', (event) => {
            const picked = event.target.closest('button');
            seg.querySelectorAll('button').forEach((button) => {
                button.classList.toggle('active', button === picked);
                button.setAttribute('aria-selected', button === picked ? 'true' : 'false');
            });
        });
        [window.__second, window.__first] = seg.children;
        window.__pick = (button) => button.click();
    } else {
        // The settings window's section list: the current one carries aria-current and is lit by hand.
        host.innerHTML = '<nav><button type="button">A</button><button type="button">B</button></nav>';
        const nav = host.firstElementChild;
        [window.__first, window.__second] = nav.children;
        window.__pick = (button) => {
            Array.from(nav.children).forEach((item) => item.toggleAttribute('aria-current', false));
            button.setAttribute('aria-current', 'page');
            NekoUI.flash(button);
        };
    }
}"""

UNLIT_PAIR_RUN = """async () => {
    const first = window.__first;
    const second = window.__second;
    const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const frame = () => new Promise((resolve) => requestAnimationFrame(() => resolve()));
    const read = () => ({
        first: first.classList.contains('is-just-lit'),
        image: getComputedStyle(first).backgroundImage,
        second: second.classList.contains('is-just-lit'),
    });
    window.__pick(first);
    await wait(150);
    const litWhenLeft = first.classList.contains('is-just-lit');
    window.__pick(second);
    // The first frame after the second pick, then every 50 ms past the longest moment.
    await frame();
    const samples = [read()];
    for (let index = 0; index < 16; index += 1) {
        await wait(50);
        samples.push(read());
    }
    return { litWhenLeft, samples };
}"""


@pytest.mark.frontend
@pytest.mark.parametrize("dark", [False, True])
@pytest.mark.parametrize("kind", ["seg", "tabs", "nav"])
def test_picking_the_other_one_mid_moment_leaves_the_first_one_plain(page: Page, kind: str, dark: bool) -> None:
    # A fresh page for each case: the library's click watcher sits on the document, which set_content clears.
    _wide_host(page, dark=dark)
    page.evaluate(UNLIT_PAIR_SETUP, kind)
    result = page.evaluate(UNLIT_PAIR_RUN)
    # The case really happens: the first one is still lighting up when the second is picked.
    assert result["litWhenLeft"] is True
    # The second one gets its own moment.
    assert any(sample["second"] for sample in result["samples"])
    # Read the plain background-image: the shorthand is serialised differently by Chromium builds.
    assert [(sample["first"], sample["image"]) for sample in result["samples"]] == [(False, "none")] * len(result["samples"])


UNLIT_SWITCH_RUN = """async (kind) => {
    const host = document.getElementById('host');
    let target;
    let flip;
    let flipOff;
    if (kind === 'switch' || kind === 'switch-set-from-code') {
        const control = NekoUI.createSwitch({ checked: false });
        host.appendChild(control.element);
        target = control.input;
        flip = () => target.click();
        // Turned back off by the page (a save that failed, say): no change event, no attribute.
        if (kind === 'switch-set-from-code') flipOff = () => control.setChecked(false);
    } else {
        // A legacy switch row: its own click handler flips aria-checked on the shim.
        host.innerHTML = '<div class="nk-toggle-row" id="row"><label>Row</label>'
            + '<div class="nk-switch-shim" id="shim" aria-checked="false"><div></div></div></div>';
        target = document.getElementById('shim');
        const row = document.getElementById('row');
        row.addEventListener('click', () => {
            target.setAttribute('aria-checked', target.getAttribute('aria-checked') === 'true' ? 'false' : 'true');
        });
        flip = () => row.click();
    }
    const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const frame = () => new Promise((resolve) => requestAnimationFrame(() => resolve()));
    const read = () => ({
        lit: target.classList.contains('is-just-lit'),
        // How far the lit fill reaches across the groove (0 to 1).
        fill: parseFloat(getComputedStyle(target).getPropertyValue('--nk-wash')),
    });
    flip();
    await wait(150);
    const litWhenOff = target.classList.contains('is-just-lit');
    (flipOff || flip)();
    await frame();
    const samples = [read()];
    for (let index = 0; index < 16; index += 1) {
        await wait(50);
        samples.push(read());
    }
    return { litWhenOff, samples };
}"""


@pytest.mark.frontend
@pytest.mark.parametrize("dark", [False, True])
@pytest.mark.parametrize("kind", ["switch", "switch-set-from-code", "shim"])
def test_a_switch_flipped_back_off_mid_moment_stops_lighting_up(page: Page, kind: str, dark: bool) -> None:
    _wide_host(page, dark=dark)
    page.add_style_tag(path=str(AVATAR_MENU_CSS))
    result = page.evaluate(UNLIT_SWITCH_RUN, kind)
    samples = result["samples"]
    assert result["litWhenOff"] is True
    assert [sample["lit"] for sample in samples] == [False] * len(samples)
    # The fill only goes back from where it was; by day it used to keep spreading to the end first.
    fills = [sample["fill"] for sample in samples]
    assert all(later <= earlier + 1e-6 for earlier, later in zip(fills, fills[1:])), fills
    assert fills[-1] == 0


@pytest.mark.frontend
def test_only_losing_the_lit_state_ends_a_moment(page: Page) -> None:
    _wide_host(page)
    result = page.evaluate(
        """async () => {
            const host = document.getElementById('host');
            host.innerHTML = '<nav><button type="button" id="a">A</button><button type="button" id="b">B</button></nav>';
            const a = document.getElementById('a');
            const show = (button) => {
                // What the settings window does on every show: all off, then the current one back on.
                host.querySelectorAll('nav button').forEach((item) => item.toggleAttribute('aria-current', false));
                button.setAttribute('aria-current', 'page');
            };
            const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
            const frame = () => new Promise((resolve) => requestAnimationFrame(() => resolve()));
            show(a);
            NekoUI.flash(a);
            await wait(100);
            show(a);
            await frame();
            const stillLit = a.classList.contains('is-just-lit');
            // Unticking a box mid-moment is its own moment (the paw lifts), not the end of one.
            const check = NekoUI.createCheck({ title: 'Topic', checked: false });
            host.appendChild(check.element);
            const mark = check.element.querySelector('.nk-pawmark');
            const marks = () => ['is-just-lit', 'is-just-unlit'].filter((name) => mark.classList.contains(name));
            check.input.click();
            await wait(150);
            check.input.click();
            // The page syncing the state it just saved: the paw keeps lifting.
            check.setChecked(false);
            await frame();
            const unticked = marks();
            await wait(900);
            // Unticked by the page mid-moment: the stamp stops there.
            check.input.click();
            await wait(150);
            check.setChecked(false);
            const setFromCode = marks();
            return { stillLit, unticked, setFromCode };
        }"""
    )
    assert result == {"stillLit": True, "unticked": ["is-just-unlit"], "setFromCode": []}


@pytest.mark.frontend
def test_the_day_paw_is_white_with_a_soft_shadow_under_it_and_the_night_paw_has_none(page: Page) -> None:
    read = """() => {
        const check = NekoUI.createCheck({ title: 'Topic', checked: true });
        document.getElementById('host').appendChild(check.element);
        const mark = check.element.querySelector('.nk-pawmark');
        const paw = getComputedStyle(mark, '::after');
        const shadow = getComputedStyle(mark, '::before');
        return {
            paw: paw.backgroundColor,
            shadow: shadow.backgroundColor,
            // The shadow is its own layer with a blurred paw for a mask: a drop-shadow filter on a
            // masked shape would be cut away by the mask.
            shadowMask: /feGaussianBlur/.test(shadow.maskImage || shadow.webkitMaskImage),
            shadowFilter: shadow.filter,
            pawFilter: paw.filter,
        };
    }"""
    page.emulate_media(reduced_motion="reduce")
    _wide_host(page)
    assert page.evaluate(read) == {
        "paw": "rgb(255, 255, 255)", "shadow": "rgb(22, 56, 94)", "shadowMask": True, "shadowFilter": "none", "pawFilter": "none",
    }
    _wide_host(page, dark=True)
    night = page.evaluate(read)
    assert night["paw"] == "rgb(28, 26, 61)"
    assert night["shadow"] == "rgba(0, 0, 0, 0)"


BLACK_GOLD_READ = """() => {
    const host = document.getElementById('host');
    host.innerHTML = '<section class="nk nk-glass--sky" id="sky"><p id="on-sky">a</p></section>'
        + '<section class="nk nk-glass--ice" id="ice"><div class="nk-groupcard"><p id="on-card">b</p></div></section>';
    const sw = window.NekoUI.createSwitch({ checked: true });
    host.appendChild(sw.element || sw);
    const colour = (id, name) => {
        const probe = document.createElement('i');
        probe.style.color = `var(${name})`;
        document.getElementById(id).appendChild(probe);
        const value = getComputedStyle(probe).color;
        probe.remove();
        return value;
    };
    const own = getComputedStyle(document.documentElement);
    const value = (name) => own.getPropertyValue(name).trim();
    const style = (id) => getComputedStyle(document.getElementById(id));
    return {
        lit: value('--nk-lit-a') + ' > ' + value('--nk-lit-b'),
        switchFill: getComputedStyle(host.querySelector('.nk-switch')).backgroundImage,
        onLit: colour('host', '--nk-on-lit'),
        sky: style('sky').backgroundImage,
        ice: style('ice').backgroundImage,
        skyInk: colour('on-sky', '--nk-ink'),
        skyIcons: colour('on-sky', '--nk-primary-ink'),
        cardInk: colour('on-card', '--nk-ink'),
        cardGold: colour('on-card', '--nk-primary-ink'),
        star: colour('host', '--nk-star'),
        texture: getComputedStyle(document.getElementById('sky'), '::before').backgroundImage,
        tempo: [value('--nk-t-base'), value('--nk-t-glow'), value('--nk-rise-extra')],
    };
}"""


@pytest.mark.frontend
def test_black_gold_is_a_second_night_palette_that_only_swaps_colours(page: Page) -> None:
    _install(page, dark=True)
    starlight = page.evaluate(BLACK_GOLD_READ)
    page.evaluate("document.documentElement.setAttribute('data-nk-palette', 'blackgold')")
    black_gold = page.evaluate(BLACK_GOLD_READ)

    # Lit is still drawn one way (one gradient, left to right); only its two ends changed.
    assert black_gold["lit"] == "#ffe3a0 > #e8a43c"
    assert "rgb(255, 227, 160)" in black_gold["switchFill"] and "rgb(232, 164, 60)" in black_gold["switchFill"]
    assert "rgb(255, 208, 116)" in starlight["switchFill"]
    # Both kinds of glass are warm ink black, the one near her a little lighter than the content area.
    assert black_gold["sky"] == "linear-gradient(rgb(27, 25, 22) 20%, rgb(36, 31, 24) 90%)"
    assert black_gold["ice"] == "linear-gradient(rgb(19, 18, 17) 0%, rgb(13, 12, 11) 100%)"
    # Warm white text on both; on the glass near her icons are champagne, in the content area the gold ink.
    assert black_gold["skyInk"] == black_gold["cardInk"] == "rgb(243, 238, 228)"
    assert black_gold["skyIcons"] == "rgb(214, 200, 166)"
    assert black_gold["cardGold"] == "rgb(245, 212, 136)"
    assert black_gold["onLit"] == "rgb(26, 20, 9)"
    assert black_gold["star"] == "rgb(255, 217, 128)"
    # Everything the palette changes is a colour: no texture at night, and the motion is Starlight's.
    assert black_gold["texture"] == starlight["texture"] == "none"
    assert black_gold["tempo"] == starlight["tempo"] == ["150ms", "800ms", "nk-ignite"]
    # Starlight itself is untouched once the attribute is gone.
    page.evaluate("document.documentElement.removeAttribute('data-nk-palette')")
    assert page.evaluate(BLACK_GOLD_READ) == starlight


@pytest.mark.frontend
def test_black_gold_needs_the_night_theme_and_does_nothing_by_day(page: Page) -> None:
    _install(page)
    read = "() => getComputedStyle(document.documentElement).getPropertyValue('--nk-lit-a').trim()"
    day = page.evaluate(read)
    page.evaluate("document.documentElement.setAttribute('data-nk-palette', 'blackgold')")
    assert page.evaluate(read) == day == "#40c5f1"


@pytest.mark.frontend
def test_hover_brightens_without_moving_and_press_does_not_reshape(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    _wide_host(page)
    page.evaluate(
        """() => {
            const button = NekoUI.createButton({ label: 'Save', variant: 'secondary' });
            button.id = 'probe';
            document.getElementById('host').appendChild(button);
        }"""
    )
    read = """() => {
        const own = getComputedStyle(document.getElementById('probe'));
        return { transform: own.transform, filter: own.filter, radius: own.borderTopLeftRadius };
    }"""
    rest = page.evaluate(read)
    page.locator("#probe").hover()
    page.wait_for_timeout(60)
    hovered = page.evaluate(read)
    page.mouse.down()
    page.wait_for_timeout(60)
    pressed = page.evaluate(read)
    page.mouse.up()
    assert rest == {"transform": "none", "filter": "none", "radius": "20px"}
    assert hovered == {"transform": "none", "filter": "brightness(1.06)", "radius": "20px"}
    assert pressed["transform"] == "matrix(0.97, 0, 0, 0.97, 0, 0)"
    assert pressed["radius"] == "20px"


# Mirrors the global rules in static/css/dark-mode.css that a multi-line text box must beat.
LEGACY_GLOBAL_TEXTAREA_CSS = """
[data-theme="dark"] textarea:focus-visible { outline: 2px solid #4aa3df; box-shadow: 0 0 0 4px rgba(74, 163, 223, 0.25); }
[data-theme="dark"] .modal-input { background: #1a1a1a; color: #e0e0e0; border-color: #777; }
[data-theme="dark"] .modal-input:focus { border-color: #4aa3df; box-shadow: 0 0 0 3px rgba(74, 163, 223, 0.15); }
"""


@pytest.mark.frontend
def test_text_area_follows_its_text_and_reports_only_user_edits(page: Page) -> None:
    _install(page)
    page.evaluate(
        """() => {
            window.__inputs = [];
            window.__commits = [];
            const control = NekoUI.createTextArea({
                value: 'one line',
                ariaLabel: 'Intro',
                placeholder: 'A few words',
                onInput: (value) => window.__inputs.push(value),
                onCommit: (value) => window.__commits.push(value),
            });
            control.input.id = 'probe';
            window.__control = control;
            document.getElementById('host').appendChild(control.element);
        }"""
    )
    read = """() => {
        const node = document.getElementById('probe');
        const cs = getComputedStyle(node);
        return {
            height: node.getBoundingClientRect().height, lineHeight: parseFloat(cs.lineHeight),
            maxHeight: parseFloat(cs.maxHeight), scrolls: node.scrollHeight > node.clientHeight + 1,
        };
    }"""
    shape = page.evaluate(
        """() => {
            const node = document.getElementById('probe');
            const cs = getComputedStyle(node);
            return {
                same: window.__control.element === window.__control.input, tag: node.tagName, classes: node.className,
                rows: node.rows, label: node.getAttribute('aria-label'), placeholder: node.placeholder,
                resize: cs.resize, radius: cs.borderTopLeftRadius, width: node.getBoundingClientRect().width,
                grows: CSS.supports('field-sizing', 'content'),
            };
        }"""
    )
    assert shape == {
        "same": True, "tag": "TEXTAREA", "classes": "nk-textarea", "rows": 4, "label": "Intro",
        "placeholder": "A few words", "resize": "none", "radius": "14px", "width": 240, "grows": True,
    }

    # One line of text still gives four lines of room: 4 lines + 12px padding and 1.5px edge on each side.
    short = page.evaluate(read)
    assert short["height"] == pytest.approx(4 * short["lineHeight"] + 27, abs=0.6)
    assert short["scrolls"] is False

    # Set from the program: grows with the text, no callbacks.
    page.evaluate("() => window.__control.setValue(Array.from({ length: 7 }, (_, i) => 'line ' + i).join('\\n'))")
    medium = page.evaluate(read)
    # (the browser snaps the height it derives from the text to whole pixels, hence the looser bound)
    assert medium["height"] == pytest.approx(7 * medium["lineHeight"] + 27, abs=1.5)
    assert medium["scrolls"] is False

    # Past the cap it stops growing and scrolls inside instead.
    page.evaluate("() => window.__control.setValue(Array.from({ length: 60 }, (_, i) => 'line ' + i).join('\\n'))")
    tall = page.evaluate(read)
    assert tall["height"] == pytest.approx(tall["maxHeight"], abs=0.6)
    assert tall["scrolls"] is True
    assert page.evaluate("() => [window.__inputs.length, window.__commits.length]") == [0, 0]

    # A person typing: one onInput per edit, one onCommit when the caret leaves, Enter is a new line.
    page.evaluate("() => window.__control.setValue('')")
    page.locator("#probe").click()
    page.keyboard.type("ab")
    page.keyboard.press("Enter")
    page.keyboard.type("c")
    assert page.evaluate("() => window.__inputs") == ["a", "ab", "ab\n", "ab\nc"]
    assert page.evaluate("() => window.__commits") == []
    page.evaluate("() => document.getElementById('probe').blur()")
    assert page.evaluate("() => window.__commits") == ["ab\nc"]
    assert page.evaluate("() => window.__control.getValue()") == "ab\nc"

    state = page.evaluate(
        """() => {
            const node = document.getElementById('probe');
            window.__control.setInvalid(true);
            const invalid = [node.classList.contains('is-error'), node.getAttribute('aria-invalid')];
            window.__control.setInvalid(false);
            const valid = [node.classList.contains('is-error'), node.getAttribute('aria-invalid')];
            window.__control.setDisabled(true);
            return { invalid, valid, disabled: node.disabled };
        }"""
    )
    assert state == {"invalid": [True, "true"], "valid": [False, None], "disabled": True}


@pytest.mark.frontend
@pytest.mark.parametrize("dark", [False, True])
def test_text_area_keeps_its_look_under_legacy_dark_mode_rules(page: Page, dark: bool) -> None:
    page.set_content("<main id='host' style='width:240px;padding:20px'></main>")
    if dark:
        page.evaluate("document.documentElement.setAttribute('data-theme', 'dark')")
    # Same order as the templates: legacy global rules first, components after.
    page.add_style_tag(content=LEGACY_GLOBAL_TEXTAREA_CSS)
    page.add_style_tag(path=str(NEKO_UI_CSS))
    page.add_script_tag(path=str(NEKO_UI))
    # An existing text area that only gets the class (and also carries the shared dialog's input class).
    tokens = page.evaluate(
        """() => {
            const node = document.createElement('textarea');
            node.id = 'probe';
            node.className = 'modal-input nk-textarea';
            node.value = 'hello';
            document.getElementById('host').appendChild(node);
            const probe = document.createElement('div');
            document.body.appendChild(probe);
            const read = (name) => { probe.style.color = `var(${name})`; return getComputedStyle(probe).color; };
            const out = { surface: read('--nk-surface-solid'), ink: read('--nk-ink'), primary: read('--nk-primary'), soft: read('--nk-primary-soft') };
            probe.remove();
            return out;
        }"""
    )
    read = """() => {
        const cs = getComputedStyle(document.getElementById('probe'));
        return { bg: cs.backgroundColor, color: cs.color, edge: cs.borderTopColor, outline: cs.outlineStyle, shadow: cs.boxShadow };
    }"""
    rest = page.evaluate(read)
    assert rest["bg"] == tokens["surface"]
    assert rest["color"] == tokens["ink"]
    assert rest["shadow"] == "none"

    # Keyboard focus: the edge turns the theme's primary colour with a soft ring, and no outline is drawn on top.
    page.keyboard.press("Tab")
    page.wait_for_timeout(500)
    focused = page.evaluate(read)
    assert page.evaluate("() => document.activeElement.id === 'probe' && document.activeElement.matches(':focus-visible')")
    assert focused["edge"] == tokens["primary"]
    assert focused["outline"] == "none"
    assert focused["shadow"].startswith(tokens["soft"]) and focused["shadow"].endswith("0px 0px 0px 4px")
    assert "74, 163, 223" not in focused["shadow"] and "74, 163, 223" not in focused["edge"]


# The voice clone page keeps the list inside its form: the list scrolls with the page, so the page's
# scroll area clips it (static/css/voice_clone.css, `.api-provider-dropdown > .nk-select__menu`).
CLIPPED_SELECT_SETUP = """({ value, gap }) => {
    document.body.innerHTML = `
        <style>
            body { margin: 0; }
            #bar { height: 57px; }
            #area { height: calc(100vh - 57px); overflow-y: auto; }
            #wrap { position: relative; width: 260px; margin: 700px 0; }
            #wrap > .nk-select { width: 100%; }
            #wrap > .nk-select__menu { position: absolute; left: 0 !important; right: 0; }
            #wrap > .nk-select__menu[data-nk-placement="down"] { top: calc(100% + 6px) !important; bottom: auto; }
            #wrap > .nk-select__menu[data-nk-placement="up"] { top: auto !important; bottom: calc(100% + 6px); }
        </style>
        <header id="bar">title bar</header><div id="area"><div id="wrap" data-nk-menu-host></div></div>`;
    window.__select = NekoUI.createSelect({
        value,
        ariaLabel: 'Language',
        options: Array.from({ length: 12 }, (_, i) => ({ value: String(i), label: 'Language ' + i })),
    });
    const wrap = document.getElementById('wrap');
    wrap.appendChild(window.__select.element);
    const area = document.getElementById('area');
    // leave `gap` px between the box and the bottom of the window
    area.scrollTop += window.__select.element.getBoundingClientRect().bottom - (window.innerHeight - gap);
    window.__areaTop = area.scrollTop;
}"""

# Reads only: is the option that has the focus in sight where the list stands now? CLIPPED_SELECT_STATE
# below scrolls the list itself, so it cannot tell whether the list followed the keys.
FOCUSED_OPTION_IN_SIGHT = """() => {
    const option = document.activeElement;
    const list = option.closest('.nk-select__menu').getBoundingClientRect();
    const r = option.getBoundingClientRect();
    return { focused: option.textContent, inSight: r.top >= list.top - 1 && r.bottom <= list.bottom + 1 };
}"""

CLIPPED_SELECT_STATE = """() => {
    const menu = document.querySelector('.nk-select__menu:not([inert])');
    if (!menu) return null;
    const area = document.getElementById('area').getBoundingClientRect();
    const shown = (option) => {
        option.scrollIntoView = undefined;
        menu.scrollTop = option.offsetTop;
        const r = option.getBoundingClientRect();
        const hit = document.elementFromPoint(r.left + 20, r.top + r.height / 2);
        return option === hit || option.contains(hit);
    };
    const options = [...menu.querySelectorAll('[role=option]')];
    const box = menu.getBoundingClientRect();
    return {
        inside: box.top >= area.top && box.bottom <= area.bottom,
        areaMoved: document.getElementById('area').scrollTop - window.__areaTop,
        focused: document.activeElement.textContent,
        first: shown(options[0]), last: shown(options[options.length - 1]),
    };
}"""


@pytest.mark.frontend
@pytest.mark.parametrize("value", ["0", "11"])
@pytest.mark.parametrize("gap", [20, 110, 160, 280])
def test_select_list_stays_inside_the_area_that_clips_it(page: Page, value: str, gap: int) -> None:
    """In a low window the list opens inside the visible part of the form, stays open, and every option can
    be reached: it used to reach behind the title bar, or scroll the page and close itself."""
    page.emulate_media(reduced_motion="reduce")
    page.set_viewport_size({"width": 700, "height": 400})
    _install(page)
    page.evaluate(CLIPPED_SELECT_SETUP, {"value": value, "gap": gap})
    page.wait_for_timeout(60)
    page.locator(".nk-select").click()
    page.wait_for_timeout(120)
    # It opens on the current value, and the keys take the list along, without moving the page.
    assert page.evaluate(FOCUSED_OPTION_IN_SIGHT) == {"focused": f"Language {value}", "inSight": True}
    for key, label in (("End", "Language 11"), ("Home", "Language 0"), ("End", "Language 11")):
        page.keyboard.press(key)
        page.wait_for_timeout(60)
        assert page.evaluate(FOCUSED_OPTION_IN_SIGHT) == {"focused": label, "inSight": True}
    state = page.evaluate(CLIPPED_SELECT_STATE)
    assert state == {"inside": True, "areaMoved": 0, "focused": "Language 11", "first": True, "last": True}


@pytest.mark.frontend
def test_a_page_menu_floats_out_of_the_panel_that_clips_it_and_leaves_no_trace(page: Page) -> None:
    """floatMenu follows its button without resize errors and restores its styles on close."""
    page.set_viewport_size({"width": 500, "height": 360})
    _install(page)
    seen = page.evaluate(
        """async () => {
            // Allow one frame for the resize notification and one for the repositioning it schedules.
            const frame = () => new Promise((done) => {
                requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(done)));
            });
            const resizeErrors = [];
            const onError = (event) => {
                if (event.message?.includes('ResizeObserver loop')) resizeErrors.push(event.message);
            };
            window.addEventListener('error', onError);
            document.body.innerHTML = `<div id="panel" style="position:fixed;left:20px;top:20px;width:200px;height:300px;overflow:auto">
                <div style="height:900px;position:relative"><button id="open" style="position:absolute;top:150px;left:10px;width:160px;height:30px">open</button>
                <div id="menu" style="position:absolute;right:3px;margin-left:7px;width:90px;overflow:auto;transition:width .3s">${'<p style="margin:0;height:30px">item</p>'.repeat(12)}</div></div></div>`;
            const panel = document.getElementById('panel'), button = document.getElementById('open'), menu = document.getElementById('menu');
            const own = () => [...menu.style].sort().map((name) => name + ':' + menu.style.getPropertyValue(name)).join(';');
            const before = own();
            let lost = 0;
            const stop = NekoUI.floatMenu(menu, button, { maxHeight: 228, onLost: () => { lost++; } });
            const read = () => { const b = menu.getBoundingClientRect(), a = button.getBoundingClientRect();
                return { inside: b.top >= 0 && b.bottom <= innerHeight, width: b.width === a.width, clear: b.bottom <= a.top || b.top >= a.bottom }; };
            const places = [read()];
            button.style.width = '145px'; await frame(); places.push(read());
            for (const top of [100, 40]) { panel.scrollTop = top; await frame(); places.push(read()); }
            panel.scrollTop = 120; await frame();
            button.style.height = '70px'; await frame(); places.push(read());   // the chosen tags wrap onto more lines
            button.style.height = '30px'; await frame();
            const items = menu.innerHTML;   // rebuilt while it stands above its button: shorter, then taller again
            menu.innerHTML = '<p style="margin:0;height:30px">item</p>'; await frame();
            menu.innerHTML = items; await frame(); places.push(read());
            menu.scrollTop = 1e6; await frame();
            const last = menu.lastElementChild.getBoundingClientRect();
            const reached = menu.contains(document.elementFromPoint(last.left + 20, last.top + 15)) && lost === 0;
            panel.scrollTop = 500; await frame();
            stop(); stop();
            const restored = own() === before, popover = menu.hasAttribute('popover');
            panel.scrollTop = 0; await frame();
            let gone = 0;
            NekoUI.floatMenu(menu, button, { onLost: () => { gone++; } });
            await frame(); panel.remove(); await frame();
            window.dispatchEvent(new Event('resize'));   // nothing is left listening
            window.removeEventListener('error', onError);
            return { places, reached, lost: lost > 0, restored, popover, gone, resizeErrors };
        }"""
    )
    fine = {"inside": True, "width": True, "clear": True}
    assert seen.pop("resizeErrors") == []
    assert seen == {"places": [fine] * 6, "reached": True, "lost": True, "restored": True, "popover": False, "gone": 1}
