"""Voice panel entry rows: click toggles, hover grace, row surface, order.

The three entry rows (screen share, microphone device, playback device) open a
subwindow on hover and toggle it on click. The screen-share row only picks a
source: the panel has no share switch, and the row's summary follows the share
state. The rows come first; the volumes and spatial audio follow below.
"""

import pytest
from playwright.sync_api import Page

from tests.frontend.voice_popover_harness import (
    APP_AUDIO_CAPTURE,
    install_voice_popover_harness,
)
from tests.helpers.flat_domain_source import flat_domain_source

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


@pytest.mark.frontend
def test_click_while_cached_screen_panel_is_still_opening_keeps_it_open(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    _render(page)
    sx, sy = _row_center(page, "screen")
    dx, dy = _row_center(page, "device")
    page.mouse.move(sx, sy)
    page.wait_for_function("!!window.__voicePopoverTest.panel('screen')")
    # Going to the device row keeps the rendered screen panel aside for reuse.
    page.mouse.move(dx, dy)
    page.wait_for_function("!!window.__voicePopoverTest.panel('device')")
    page.evaluate(
        """() => {
            window.__desktopGetSourcesGate = new Promise((resolve) => {
                window.__releaseDesktopGetSources = resolve;
            });
        }"""
    )
    # Back on the screen row, reuse first checks the sources; the panel is not
    # on the page yet. A click after the hover grace still means "open".
    page.mouse.move(sx, sy)
    page.wait_for_function("window.__desktopGetSourcesCalls === 1")
    page.wait_for_timeout(700)
    page.mouse.click(sx, sy)
    page.evaluate("() => window.__releaseDesktopGetSources()")
    page.wait_for_function("!!window.__voicePopoverTest.panel('screen')")
    page.wait_for_timeout(150)
    state = _row_state(page, "screen")
    assert state["open"] is True
    assert state["panels"] == 1
    assert state["expanded"] == "true"
    # Shown now; the next click closes it.
    page.mouse.click(sx, sy)
    assert _row_state(page, "screen")["open"] is False


# ---------------------------------------------------------------------------
# The screen-share row only picks a source: no share switch in the panel.


def _screen_row_controls(page: Page) -> dict:
    return page.evaluate(
        """() => {
            const t = window.__voicePopoverTest;
            const row = t.actionRow('screen');
            const popup = t.popup();
            const nameLeft = (key) => Math.round(
                t.action(key).querySelector('.neko-mic-action-text')
                    .getBoundingClientRect().left
            );
            return {
                rowChildren: Array.from(row.children).map(
                    (node) => node.dataset.nekoMicMainAction || node.tagName
                ),
                controlsInRow: row.querySelectorAll(
                    'input, [role="switch"], [role="checkbox"], [aria-pressed]'
                ).length,
                shareSwitches: popup.querySelectorAll(
                    '[data-neko-screen-share-action], .neko-share-toggle-btn'
                ).length,
                arrow: t.action('screen').lastElementChild.textContent,
                // Its name lines up with the two device rows below.
                nameOffsets: [nameLeft('device') - nameLeft('screen'),
                    nameLeft('speaker-device') - nameLeft('screen')],
            };
        }"""
    )


NO_SHARE_SWITCH = {
    "rowChildren": ["screen"],
    "controlsInRow": 0,
    "shareSwitches": 0,
    "arrow": "\u203a",
    "nameOffsets": [0, 0],
}


@pytest.mark.frontend
def test_screen_row_has_no_share_switch_in_or_out_of_a_call(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    _render(page)
    assert _screen_row_controls(page) == NO_SHARE_SWITCH

    # In a call and sharing: still nothing to switch in the panel.
    page.evaluate(
        """async () => {
            window.isRecording = true;
            document.getElementById('screenButton').classList.add('active');
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    assert _screen_row_controls(page) == NO_SHARE_SWITCH


@pytest.mark.frontend
def test_screen_row_summary_follows_share_state(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate("() => { window.getSelectedScreenSourceLabel = () => 'Editor'; }")
    _render(page)
    summary = (
        "() => window.__voicePopoverTest.action('screen')"
        ".querySelector('.neko-mic-action-sub-label').textContent"
    )
    selected = "app.screenSource.selectedPrefixEditor"
    sharing = "app.screenSource.sharingPrefixEditor"
    assert page.evaluate(summary) == selected

    # Sharing starts elsewhere (the orb's quick button, a hotkey): the hidden
    # #screenButton turns active and the line follows without polling.
    page.evaluate("() => document.getElementById('screenButton').classList.add('active')")
    page.wait_for_function(f"({summary})() === {sharing!r}")
    page.evaluate("() => document.getElementById('screenButton').classList.remove('active')")
    page.wait_for_function(f"({summary})() === {selected!r}")

    # A disposed panel stops watching.
    page.evaluate(
        """() => {
            const popup = window.__voicePopoverTest.popup();
            window.__oldSummary = window.__voicePopoverTest.action('screen')
                .querySelector('.neko-mic-action-sub-label');
            popup.remove();
        }"""
    )
    page.wait_for_timeout(50)
    page.evaluate("() => document.getElementById('screenButton').classList.add('active')")
    page.wait_for_timeout(50)
    assert page.evaluate("window.__oldSummary.textContent") == selected


@pytest.mark.frontend
def test_left_column_order(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    _render(page)
    order = page.evaluate(
        """() => {
            const column = window.__voicePopoverTest.actionRow('screen').parentElement;
            // The scroll hint (NekoUI.attachScrollHint) is an overlay, not a block.
            return Array.from(column.children).filter(
                (node) => !node.classList.contains('nk-scrollhint')
            ).map((node) => {
                if (node.dataset.nekoMicMainActionRow) return node.dataset.nekoMicMainActionRow;
                if (node.classList.contains('neko-mic-panel-separator')) return '---';
                if (node.classList.contains('neko-voice-check-block')) return 'spatial';
                return node.className;
            });
        }"""
    )
    assert order == [
        "screen", "device", "speaker-device",
        "---",
        "speaker-volume-container", "mic-gain-container", "mic-volume-container",
        "---",
        "spatial",
    ]


@pytest.mark.frontend
@pytest.mark.parametrize("sharing", [False, True])
def test_browser_panel_share_button_keeps_its_label(page: Page, sharing: bool) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async (sharing) => {
            navigator.mediaDevices.getDisplayMedia = () => {};
            document.getElementById('screenButton').classList.toggle('active', sharing);
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }""",
        sharing,
    )
    x, y = _row_center(page, "screen")
    page.mouse.move(x, y)
    button = page.locator("[data-neko-browser-screen-share]")
    button.wait_for(state="visible")
    expected = "voiceControl.stopShare" if sharing else "buttons.screenShare"
    assert button.inner_text().strip() == expected
    button.click()
    assert page.evaluate("window.__screenToggleCalls") == 1


@pytest.mark.frontend
def test_browser_panel_share_button_follows_the_share_state_while_open(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            navigator.mediaDevices.getDisplayMedia = () => {};
            document.getElementById('screenButton').classList.add('active');
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    x, y = _row_center(page, "screen")
    page.mouse.move(x, y)
    button = page.locator("[data-neko-browser-screen-share]")
    button.wait_for(state="visible")
    assert button.inner_text().strip() == "voiceControl.stopShare"
    page.evaluate("() => { window.__shareButton = document.querySelector('[data-neko-browser-screen-share]'); }")
    parts = page.evaluate("window.__shareButton.children.length")
    # Sharing ends somewhere else (the browser's own "stop sharing" bar) while the panel is open.
    page.evaluate("() => document.getElementById('screenButton').classList.remove('active')")
    page.wait_for_function(
        "document.querySelector('[data-neko-browser-screen-share]').innerText.trim() === 'buttons.screenShare'"
    )
    page.evaluate("() => document.getElementById('screenButton').classList.add('active')")
    page.wait_for_function(
        "document.querySelector('[data-neko-browser-screen-share]').innerText.trim() === 'voiceControl.stopShare'"
    )
    # The same button keeps its icon: only the words changed.
    assert page.evaluate("document.querySelector('[data-neko-browser-screen-share]') === window.__shareButton")
    assert page.evaluate("window.__shareButton.children.length") == parts


# ---------------------------------------------------------------------------
# The browser panel's share button: the real toggleScreenSharingFromPanel


def _install_share_action(page: Page) -> None:
    source = flat_domain_source(APP_AUDIO_CAPTURE)
    start = source.index("// ======================== DOM 辅助 ========================")
    end = source.index("// ======================== 游戏语音 STT Gate", start)
    page.set_content('<button id="screenButton" hidden></button>')
    page.add_script_tag(
        content="""(() => {
    'use strict';
    window.__toasts = [];
    window.showStatusToast = (...args) => window.__toasts.push(args);
    window.__calls = [];
    window.startScreenSharing = async () => { window.__calls.push('start'); };
    window.stopScreenSharing = async () => { window.__calls.push('stop'); };
    window.isRecording = false;
    window.t = (key) => key;
"""
        + source[start:end]
        + """
    window.__toggle = toggleScreenSharingFromPanel;
})();"""
    )


@pytest.mark.frontend
def test_panel_share_action_keeps_its_voice_guard(page: Page) -> None:
    _install_share_action(page)
    # Outside a call: the existing toast, nothing starts.
    page.evaluate("() => window.__toggle()")
    assert page.evaluate("window.__toasts.map((args) => args[0])") == [
        "app.screenShareRequiresVoice"
    ]
    assert page.evaluate("window.__calls") == []
    # In a call it starts; while sharing it stops; a pending start is cancelled.
    page.evaluate("() => { window.isRecording = true; return window.__toggle(); }")
    page.evaluate(
        """() => {
            document.getElementById('screenButton').classList.add('active');
            return window.__toggle();
        }"""
    )
    page.evaluate(
        """() => {
            document.getElementById('screenButton').classList.remove('active');
            window.isScreenSharingStartPending = () => true;
            return window.__toggle();
        }"""
    )
    assert page.evaluate("window.__calls") == ["start", "stop", "stop"]
