"""Entrance of the avatar toolbar (neko-avatar-buttons-base bundle / floating-controls/core.ts).

Motion starts where its cause is. Hovering the avatar brings the whole column
in from the top, lock last. Unlocking is different: the lock is already on
screen under the pointer, so the buttons must grow upward out of it and the
lock itself must not replay its entrance.
"""

import pytest
from playwright.sync_api import Page

from tests.static_app_parts import add_migrated_domain_bundle


def _install(page: Page) -> None:
    page.set_content("")
    add_migrated_domain_bundle(page, "avatar-ui-buttons-base")
    page.evaluate(
        """() => {
            class DemoManager {}
            window.AvatarButtonMixin.apply(DemoManager.prototype, 'demo');
            const container = new DemoManager().setupFloatingButtonsBase(null);
            container.style.left = '40px';
            container.style.top = '40px';
            container.innerHTML = `
              <div class="orb" data-name="mic" style="width:48px;height:48px"></div>
              <div class="orb" data-name="hidden" style="width:48px;height:48px;display:none"></div>
              <div class="orb" data-name="settings" style="width:48px;height:48px"></div>
              <div class="orb" data-name="social" style="width:48px;height:48px"></div>
              <div class="orb" data-name="goodbye" style="width:48px;height:48px"></div>
            `;
            const lock = document.createElement('div');
            lock.id = 'demo-lock-icon';
            lock.style.cssText = 'position:fixed;left:48px;top:300px;width:32px;height:32px;display:none';
            document.body.appendChild(lock);
            window.__container = container;
        }"""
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
