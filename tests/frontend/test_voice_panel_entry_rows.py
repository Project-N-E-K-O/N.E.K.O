"""Voice panel entry rows: click toggles, hover grace, row surface, share check.

The three entry rows (screen share, microphone device, playback device) open a
subwindow on hover and toggle it on click. The screen-share row's leading check
only shows while it can be used: during a voice call, or while a share is
running or starting.
"""

import pytest
from playwright.sync_api import Page

from tests.frontend.voice_popover_harness import (
    APP_AUDIO_CAPTURE,
    NEKO_UI_CSS,
    install_voice_popover_harness,
)

AVATAR_MENU_CSS = APP_AUDIO_CAPTURE.parents[1] / "css" / "neko-avatar-menu.css"
HOVER = "var(--neko-popup-hover)"


def _render(page: Page) -> None:
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )


def _row_state(page: Page, key: str) -> dict:
    return page.evaluate(
        """(key) => {
            const t = window.__voicePopoverTest;
            return {
                open: !!t.panel(key),
                panels: t.panels(),
                expanded: t.action(key).getAttribute('aria-expanded'),
                surface: t.actionRow(key).style.backgroundColor,
            };
        }""",
        key,
    )


def _row_center(page: Page, key: str) -> tuple[float, float]:
    box = page.locator(f'[data-neko-mic-main-action-row="{key}"]').bounding_box()
    return box["x"] + box["width"] * 0.6, box["y"] + box["height"] / 2


def _move_away(page: Page) -> None:
    box = page.locator("#outside-target").bounding_box()
    page.mouse.move(box["x"] + 10, box["y"] + 10)


@pytest.mark.frontend
@pytest.mark.parametrize("key", ["device", "speaker-device"])
def test_entry_row_click_toggles_open_and_closed(page: Page, key: str) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    _render(page)
    _move_away(page)

    assert _row_state(page, key) == {
        "open": False, "panels": 0, "expanded": "false", "surface": "transparent",
    }
    page.evaluate("(key) => window.__voicePopoverTest.action(key).click()", key)
    page.wait_for_function(
        "(key) => !!window.__voicePopoverTest.panel(key)", arg=key
    )
    assert _row_state(page, key) == {
        "open": True, "panels": 1, "expanded": "true", "surface": HOVER,
    }
    page.evaluate("(key) => window.__voicePopoverTest.action(key).click()", key)
    assert _row_state(page, key) == {
        "open": False, "panels": 0, "expanded": "false", "surface": "transparent",
    }


@pytest.mark.frontend
def test_click_right_after_hover_open_does_not_collapse(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    _render(page)
    x, y = _row_center(page, "device")

    page.mouse.move(x, y)
    page.wait_for_function("!!window.__voicePopoverTest.panel('device')")
    # Pointer arrived, the hover already opened the panel, and the click lands
    # within the grace window: it means "open", not "close".
    page.mouse.click(x, y)
    page.wait_for_timeout(50)
    assert _row_state(page, "device")["open"] is True

    # Well after the hover opened it, a click on the same row closes it.
    page.wait_for_timeout(700)
    page.mouse.click(x, y)
    assert _row_state(page, "device")["open"] is False


@pytest.mark.frontend
def test_click_collapse_waits_for_pointer_to_leave_the_row(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    _render(page)
    x, y = _row_center(page, "device")

    page.mouse.move(x, y)
    page.wait_for_function("!!window.__voicePopoverTest.panel('device')")
    page.wait_for_timeout(700)
    page.mouse.click(x, y)
    assert _row_state(page, "device")["open"] is False

    # Still on the row: moving around inside it does not reopen it.
    page.mouse.move(x - 40, y)
    page.mouse.move(x + 20, y + 2)
    page.wait_for_timeout(400)
    state = _row_state(page, "device")
    assert state["open"] is False
    # The pointer is still on the row, so its surface stays.
    assert state["surface"] == HOVER

    # Leave the row and come back: hover opens it again.
    _move_away(page)
    page.wait_for_timeout(100)
    assert _row_state(page, "device")["surface"] == "transparent"
    page.mouse.move(x, y)
    page.wait_for_function("!!window.__voicePopoverTest.panel('device')")


@pytest.mark.frontend
def test_row_surface_follows_its_open_subwindow(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    _render(page)
    x, y = _row_center(page, "device")

    page.mouse.move(x, y)
    page.wait_for_function("!!window.__voicePopoverTest.panel('device')")
    assert _row_state(page, "device")["surface"] == HOVER

    # Pointer moves from the row into its subwindow: the row keeps its surface.
    panel_box = page.locator(
        '.neko-mic-subwindow[data-neko-mic-action-key="device"]'
    ).bounding_box()
    page.mouse.move(x + 40, y)
    page.mouse.move(panel_box["x"] + 30, panel_box["y"] + panel_box["height"] / 2, steps=6)
    page.wait_for_timeout(400)
    assert _row_state(page, "device") == {
        "open": True, "panels": 1, "expanded": "true", "surface": HOVER,
    }

    # Closed from its own close button while the pointer is off the row.
    page.locator('.neko-mic-subwindow [aria-label="Close"]').click()
    assert _row_state(page, "device")["surface"] == "transparent"

    # Closed by the hover collapse after the pointer leaves.
    page.mouse.move(x, y)
    page.wait_for_function("!!window.__voicePopoverTest.panel('device')")
    _move_away(page)
    page.wait_for_function("!window.__voicePopoverTest.panel('device')")
    assert _row_state(page, "device")["surface"] == "transparent"

    # Switching to another row moves the surface with the subwindow.
    page.mouse.move(x, y)
    page.wait_for_function("!!window.__voicePopoverTest.panel('device')")
    sx, sy = _row_center(page, "speaker-device")
    page.mouse.move(sx, sy)
    page.wait_for_function("!!window.__voicePopoverTest.panel('speaker-device')")
    assert _row_state(page, "device")["surface"] == "transparent"
    assert _row_state(page, "device")["expanded"] == "false"
    assert _row_state(page, "speaker-device")["surface"] == HOVER


@pytest.mark.frontend
def test_screen_row_keeps_surface_while_its_panel_stays_open(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    _render(page)
    x, y = _row_center(page, "screen")

    page.mouse.move(x, y)
    page.wait_for_function("!!window.__voicePopoverTest.panel('screen')")
    _move_away(page)
    page.wait_for_timeout(700)
    # The screen-source panel does not close when the pointer leaves, so the
    # row stays lit with it.
    assert _row_state(page, "screen") == {
        "open": True, "panels": 1, "expanded": "true", "surface": HOVER,
    }
    # Clicking the row is now a way to close it.
    page.mouse.move(x, y)
    page.mouse.click(x, y)
    assert _row_state(page, "screen")["open"] is False
    _move_away(page)
    page.wait_for_timeout(100)
    assert _row_state(page, "screen")["surface"] == "transparent"


@pytest.mark.frontend
def test_keyboard_toggles_entry_row(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    _render(page)
    _move_away(page)

    page.locator('[data-neko-mic-main-action="device"]').focus()
    page.keyboard.press("Enter")
    page.wait_for_function("!!window.__voicePopoverTest.panel('device')")
    assert _row_state(page, "device")["expanded"] == "true"
    page.keyboard.press("Space")
    assert _row_state(page, "device") == {
        "open": False, "panels": 0, "expanded": "false", "surface": "transparent",
    }
    page.keyboard.press("Space")
    page.wait_for_function("!!window.__voicePopoverTest.panel('device')")
    assert _row_state(page, "device")["expanded"] == "true"
    # A keyboard close does not mark the row as hover-dismissed: the pointer
    # was never on it, so hovering it later opens it as usual.
    page.keyboard.press("Enter")
    assert _row_state(page, "device")["open"] is False
    x, y = _row_center(page, "device")
    page.mouse.move(x, y)
    page.wait_for_function("!!window.__voicePopoverTest.panel('device')")


@pytest.mark.frontend
def test_click_on_deferred_screen_panel_lists_sources_instead_of_closing(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """() => {
            window.getDesktopCaptureProvider = () => ({
                getSources() {}, sourceEnumerationMayPrompt: true,
            });
        }"""
    )
    _render(page)
    x, y = _row_center(page, "screen")
    page.mouse.move(x, y)
    page.locator("[data-neko-screen-source-deferred-load]").wait_for()
    page.wait_for_timeout(700)

    page.mouse.click(x, y)
    page.locator(".screen-source-title-filter").wait_for(state="attached")
    assert _row_state(page, "screen")["open"] is True
    assert page.evaluate("window.__screenRenderOptions") == [
        {"deferEnumeration": True},
        {"deferEnumeration": False},
    ]
    # Listed now; the next click closes it.
    page.mouse.click(x, y)
    assert _row_state(page, "screen")["open"] is False


# ---------------------------------------------------------------------------
# The screen-share row's leading check (the real createScreenShareToggleButton)


def _install_share_check(page: Page) -> None:
    source = APP_AUDIO_CAPTURE.read_text(encoding="utf-8")
    start = source.index("// ======================== DOM 辅助 ========================")
    end = source.index("// ======================== 游戏语音 STT Gate", start)
    page.set_content(
        '<button id="screenButton" hidden></button>'
        '<button id="micButton" hidden></button>'
        '<div class="nk-orbs-host">'
        '<div id="row" class="neko-mic-main-action-row" '
        'style="display:flex;width:320px;align-items:center"></div></div>'
    )
    page.add_style_tag(path=str(NEKO_UI_CSS))
    page.add_style_tag(path=str(AVATAR_MENU_CSS))
    page.add_script_tag(
        content="""(() => {
    'use strict';
    window.__toasts = [];
    window.showStatusToast = (...args) => window.__toasts.push(args);
    window.__starts = 0;
    window.startScreenSharing = async () => { window.__starts += 1; };
    window.stopScreenSharing = async () => {};
    window.isRecording = false;
    window.t = (key) => key;
"""
        + source[start:end]
        + """
    const check = createScreenShareToggleButton({ check: true });
    const main = document.createElement('button');
    main.type = 'button';
    main.dataset.nekoMicMainAction = 'screen';
    main.style.padding = '9px 10px';
    main.style.flex = '1 1 0%';
    main.textContent = 'Screen';
    document.getElementById('row').append(check, main);
    window.__share = { check, main, sync: syncShareToggleButtons };
})();"""
    )


def _check_state(page: Page) -> dict:
    return page.evaluate(
        """() => {
            const { check, main } = window.__share;
            const cs = getComputedStyle(check);
            return {
                available: check.dataset.nkShareAvailable,
                inert: check.inert,
                ariaHidden: check.getAttribute('aria-hidden'),
                visibility: cs.visibility,
                width: Math.round(check.getBoundingClientRect().width),
                namePadding: getComputedStyle(main).paddingLeft,
            };
        }"""
    )


HIDDEN = {
    "available": "false", "inert": True, "ariaHidden": "true",
    "visibility": "hidden", "width": 0, "namePadding": "10px",
}
SHOWN = {
    "available": "true", "inert": False, "ariaHidden": None,
    "visibility": "visible", "width": 40, "namePadding": "0px",
}


@pytest.mark.frontend
def test_share_check_follows_call_and_share_state(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    _install_share_check(page)

    # Not in a call: no check; the name lines up with the device rows.
    assert _check_state(page) == HIDDEN

    # The call starts: the existing mic-button / mic-lease notifications
    # bring the check in without polling.
    page.evaluate(
        """() => {
            window.isRecording = true;
            document.getElementById('micButton').classList.add('active');
        }"""
    )
    page.wait_for_function("window.__share.check.dataset.nkShareAvailable === 'true'")
    page.wait_for_timeout(50)
    assert _check_state(page) == SHOWN

    # Sharing, then the call ends: the check stays so the share can be stopped.
    page.evaluate(
        "() => document.getElementById('screenButton').classList.add('active')"
    )
    page.evaluate(
        """() => {
            window.isRecording = false;
            document.getElementById('micButton').classList.remove('active');
        }"""
    )
    page.wait_for_timeout(50)
    assert _check_state(page) == SHOWN

    # The share stops too: the check goes away.
    page.evaluate(
        "() => document.getElementById('screenButton').classList.remove('active')"
    )
    page.wait_for_function("window.__share.check.dataset.nkShareAvailable === 'false'")
    page.wait_for_timeout(50)
    assert _check_state(page) == HIDDEN

    # A share that is still starting also keeps it.
    page.evaluate(
        """() => {
            window.isScreenSharingStartPending = () => true;
            window.__share.sync(false);
        }"""
    )
    assert _check_state(page)["available"] == "true"


@pytest.mark.frontend
def test_share_check_follows_mic_lease_notification(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    _install_share_check(page)
    # The flag flips without touching the mic button's classes; the mic lease
    # notification that follows it is enough.
    page.evaluate(
        """() => {
            window.isRecording = true;
            window.dispatchEvent(new CustomEvent('mic-lease-changed', { detail: { owner: 'core' } }));
        }"""
    )
    page.wait_for_timeout(50)
    assert _check_state(page) == SHOWN
    page.evaluate(
        """() => {
            window.isRecording = false;
            window.dispatchEvent(new CustomEvent('neko:voice-session-started'));
        }"""
    )
    page.wait_for_timeout(50)
    assert _check_state(page) == HIDDEN


@pytest.mark.frontend
def test_share_check_appears_and_leaves_with_a_transition(page: Page) -> None:
    _install_share_check(page)
    # The panel has been on screen for a while (its hidden layout is computed)
    # when a call starts.
    page.evaluate(
        "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
    )
    assert _check_state(page)["width"] == 0
    page.evaluate(
        """() => {
            window.isRecording = true;
            window.__share.sync(false);
        }"""
    )
    # Mid-transition the check is still on its way in.
    mid = page.evaluate(
        """() => new Promise((resolve) => requestAnimationFrame(() => {
            const check = window.__share.check;
            resolve({
                width: check.getBoundingClientRect().width,
                running: check.getAnimations().map((a) => a.transitionProperty).sort(),
            });
        }))"""
    )
    assert 0 <= mid["width"] < 40
    assert "width" in mid["running"] and "opacity" in mid["running"]
    page.wait_for_timeout(900)
    assert _check_state(page) == SHOWN


@pytest.mark.frontend
def test_hidden_share_check_keeps_its_voice_guard(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    _install_share_check(page)
    # Other entries (the browser panel's share button) still click the check
    # programmatically; outside a call that keeps showing the existing toast.
    page.evaluate("() => window.__share.check.click()")
    page.wait_for_function("window.__toasts.length === 1")
    assert page.evaluate("window.__toasts[0][0]") == "app.screenShareRequiresVoice"
    assert page.evaluate("window.__starts") == 0
    # And it is not reachable from the keyboard.
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement === window.__share.main")
