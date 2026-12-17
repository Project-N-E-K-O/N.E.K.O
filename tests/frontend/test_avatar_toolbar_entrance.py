"""Entrance of the avatar toolbar (static/avatar/avatar-ui-buttons/core.js).

Motion starts where its cause is. Hovering the avatar brings the whole column
in from the top, lock last. Unlocking is different: the lock is already on
screen under the pointer, so the buttons must grow upward out of it and the
lock itself must not replay its entrance.
"""

from pathlib import Path

import pytest
from playwright.sync_api import Page

ROOT = Path(__file__).resolve().parents[2]
CORE_JS = ROOT / "static" / "avatar" / "avatar-ui-buttons" / "core.js"


def _extract_function(source: str, name: str) -> str:
    start = source.index(f"function {name}(")
    depth = 0
    for index in range(source.index("{", start), len(source)):
        char = source[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[start:index + 1]
    raise AssertionError(f"unbalanced braces in {name}")


def _install(page: Page) -> None:
    source = CORE_JS.read_text(encoding="utf-8")
    functions = "\n".join(
        _extract_function(source, name)
        for name in ("_ensureFloatingButtonsAnimationStyles", "_setupFloatingButtonsEntranceHooks")
    )
    page.set_content(
        """
        <div id="demo-floating-buttons" style="display:none;flex-direction:column;gap:12px;position:fixed;left:40px;top:40px">
          <div class="orb" data-name="mic" style="width:48px;height:48px"></div>
          <div class="orb" data-name="hidden" style="width:48px;height:48px;display:none"></div>
          <div class="orb" data-name="settings" style="width:48px;height:48px"></div>
          <div class="orb" data-name="social" style="width:48px;height:48px"></div>
          <div class="orb" data-name="goodbye" style="width:48px;height:48px"></div>
        </div>
        <div id="demo-lock-icon" style="position:fixed;left:48px;top:300px;width:32px;height:32px;display:none"></div>
        """
    )
    page.add_script_tag(
        content=functions
        + "\nwindow.__container = document.getElementById('demo-floating-buttons');"
        + "\n_setupFloatingButtonsEntranceHooks(window.__container);"
    )


def _state(page: Page) -> dict:
    return page.evaluate(
        """() => {
            const container = window.__container;
            const lock = document.getElementById('demo-lock-icon');
            const delays = {};
            container.querySelectorAll('.orb').forEach((orb) => {
                if (getComputedStyle(orb).display === 'none') return;
                delays[orb.dataset.name] = orb.style.animationDelay;
            });
            const first = container.querySelector('.orb');
            return {
                state: container.getAttribute('data-anim-state'),
                delays,
                keyframes: getComputedStyle(first).animationName,
                lockAnimated: lock.dataset.nekoEntrance === 'true',
            };
        }"""
    )


@pytest.mark.frontend
def test_hover_entrance_cascades_from_the_top_and_brings_the_lock_in_last(page: Page) -> None:
    _install(page)
    page.evaluate(
        """() => {
            document.getElementById('demo-lock-icon').style.display = 'block';
            window.__container.style.display = 'flex';
        }"""
    )
    assert _state(page) == {
        "state": "entering",
        # The hidden button takes no slot in the cascade.
        "delays": {"mic": "0ms", "settings": "70ms", "social": "140ms", "goodbye": "210ms"},
        "keyframes": "nekoFloatingBtnIn",
        "lockAnimated": True,
    }


@pytest.mark.frontend
def test_unlock_entrance_grows_upward_from_the_lock_and_leaves_the_lock_alone(page: Page) -> None:
    _install(page)
    page.evaluate("document.getElementById('demo-lock-icon').style.display = 'block'")
    # A real press on the lock: the four renderers toggle on click, mousedown or touchstart,
    # and pointerdown precedes all of them.
    page.mouse.move(64, 316)
    page.mouse.down()
    page.mouse.up()
    page.evaluate("window.__container.style.display = 'flex'")
    assert _state(page) == {
        "state": "entering-up",
        # Nearest to the lock first.
        "delays": {"mic": "210ms", "settings": "140ms", "social": "70ms", "goodbye": "0ms"},
        "keyframes": "nekoFloatingBtnInUp",
        "lockAnimated": False,
    }
    start_offset = page.evaluate(
        """() => {
            const orb = window.__container.querySelector('.orb[data-name="mic"]');
            return new DOMMatrixReadOnly(getComputedStyle(orb).transform).m42;
        }"""
    )
    # Still waiting out its delay, parked below its slot: it will rise into place.
    assert start_offset > 0

    # The press is used up: the next plain appearance cascades from the top again.
    page.evaluate(
        """() => {
            window.__container.style.display = 'none';
            window.__container.style.display = 'flex';
        }"""
    )
    assert _state(page)["state"] == "entering"


@pytest.mark.frontend
def test_a_stale_lock_press_does_not_reverse_a_later_entrance(page: Page) -> None:
    _install(page)
    page.evaluate("document.getElementById('demo-lock-icon').style.display = 'block'")
    page.mouse.move(64, 316)
    page.mouse.down()
    page.mouse.up()
    page.evaluate(
        """() => {
            // The buttons come back long after the press (pointer wandered off and returned):
            // move the clock forward rather than back-dating the press, which on a page this
            // young would go negative and be rejected for the wrong reason.
            const realNow = performance.now.bind(performance);
            performance.now = () => realNow() + 5000;
            window.__pressedAt = window.__container._nekoLockPressedAt;
            window.__container.style.display = 'flex';
        }"""
    )
    # The press itself was registered; it is only too old to count.
    assert page.evaluate("window.__pressedAt") > 0
    state = _state(page)
    assert state["state"] == "entering"
    assert state["lockAnimated"] is True


@pytest.mark.frontend
def test_a_press_elsewhere_or_a_hidden_lock_keeps_the_top_down_entrance(page: Page) -> None:
    _install(page)
    # Pressing somewhere that is not the lock.
    page.evaluate("document.getElementById('demo-lock-icon').style.display = 'block'")
    page.mouse.move(400, 400)
    page.mouse.down()
    page.mouse.up()
    page.evaluate("window.__container.style.display = 'flex'")
    assert _state(page)["state"] == "entering"

    # The lock was pressed but is not showing when the buttons appear: nothing to grow out of.
    page.evaluate("window.__container.style.display = 'none'")
    page.mouse.move(64, 316)
    page.mouse.down()
    page.mouse.up()
    page.evaluate(
        """() => {
            document.getElementById('demo-lock-icon').style.display = 'none';
            window.__container.style.display = 'flex';
        }"""
    )
    assert _state(page)["state"] == "entering"


@pytest.mark.frontend
def test_pressing_the_lock_marks_the_column_to_collapse_toward_it(page: Page) -> None:
    _install(page)
    page.evaluate(
        """() => {
            document.getElementById('demo-lock-icon').style.display = 'block';
            window.__container.style.display = 'flex';
        }"""
    )
    # Let the entrance finish: until then the lock is still sliding into place and is not under the pointer.
    page.wait_for_function("window.__container.getAttribute('data-anim-state') === null", timeout=3000)
    page.mouse.move(64, 316)
    page.mouse.down()
    page.mouse.up()
    assert page.evaluate("window.__container.dataset.nkLeave") == "to-lock"
    # The mark is short-lived: a later hide for another reason is a plain fade.
    page.wait_for_function("window.__container.dataset.nkLeave === undefined", timeout=3000)
