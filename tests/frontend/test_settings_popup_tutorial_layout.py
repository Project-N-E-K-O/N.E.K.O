"""The settings popup keeps the old cascade while the beginner tutorial runs.

The day-three and day-four tutorial scenes (static/tutorial/yui-guide/director/avatar-rounds.js)
still look up and drive the old side panels by `data-neko-sidepanel-type`. The page builds the
popup once at load, and the tutorial may start (or end) later, so every opening checks which
layout is wanted and rebuilds the popup when it changed.
"""

from pathlib import Path

import pytest
from playwright.sync_api import Page


ROOT = Path(__file__).resolve().parents[2]

# Side panels the tutorial waits for (ensureAvatarFloatingSettingsSidePanel / getAvatarFloatingSidePanel).
TUTORIAL_PANELS = ["animation-settings", "character-settings", "interval-proactive-chat", "interval-proactive-vision"]

PANEL_TYPES = """() => Array.from(document.querySelectorAll('[data-neko-sidepanel-owner="live2d-popup-settings"]'))
    .map((panel) => panel.getAttribute('data-neko-sidepanel-type'))"""


def _install(page: Page, *, tutorial: bool) -> list[str]:
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": 1280, "height": 900})
    page.set_content("<style>body{margin:0;font-family:Arial}</style>")
    page.evaluate(
        """(tutorial) => {
            window.isMobileWidth = () => false;
            window.isInTutorial = tutorial;
            // Stand-in for static/avatar/avatar-ui-menu.js: only whether the quick panel was chosen matters here.
            window.NekoAvatarMenu = {
                buildQuickPanel: (manager, prefix, popup) => {
                    const root = document.createElement('div');
                    root.setAttribute('data-nk-quick', prefix);
                    popup.appendChild(root);
                },
            };
            const button = document.createElement('button');
            button.id = 'live2d-btn-settings';
            document.body.appendChild(button);
            const popup = document.createElement('div');
            popup.id = 'live2d-popup-settings';
            popup.style.display = 'none';
            document.body.appendChild(popup);
        }""",
        tutorial,
    )
    for name in ("avatar-popup-common.js", "avatar-ui-popup.js"):
        page.add_script_tag(path=str(ROOT / "static/avatar" / name))
    page.evaluate(
        """() => {
            class Manager {}
            // Same shape as the Live2D entry in avatar-ui-popup-config.js: the character panel needs its items.
            AvatarPopupMixin.apply(Manager.prototype, 'live2d', {
                characterMenuItems: [
                    { id: 'general', label: 'General', labelKey: 'settings.menu.general', action: 'navigate', url: '/character_card_manager' },
                ],
            });
            const manager = new Manager();
            manager._animationDurationMs = 0;
            window.__manager = manager;
            manager._createSettingsPopupContent(document.getElementById('live2d-popup-settings'));
        }"""
    )
    return errors


def _layout(page: Page) -> dict:
    return page.evaluate(
        """(panelTypes) => {
            const popup = document.getElementById('live2d-popup-settings');
            return {
                layout: popup.dataset.nekoSettingsLayout,
                quick: !!popup.querySelector('[data-nk-quick]'),
                panels: eval(panelTypes)(),
            };
        }""",
        PANEL_TYPES,
    )


def _reopen(page: Page) -> None:
    page.evaluate(
        """() => {
            const popup = document.getElementById('live2d-popup-settings');
            popup.style.display = 'none';
            popup._hideTimeoutId = null;
            window.__manager.showPopup('settings', popup);
        }"""
    )


@pytest.mark.frontend
def test_the_tutorial_panels_are_built_while_the_tutorial_runs(page: Page) -> None:
    errors = _install(page, tutorial=True)
    state = _layout(page)
    assert state["layout"] == "legacy"
    assert state["quick"] is False
    assert set(TUTORIAL_PANELS) <= set(state["panels"]), state["panels"]
    assert errors == []


@pytest.mark.frontend
def test_outside_the_tutorial_the_quick_panel_is_used(page: Page) -> None:
    errors = _install(page, tutorial=False)
    state = _layout(page)
    assert (state["layout"], state["quick"], state["panels"]) == ("quick", True, [])
    assert errors == []


@pytest.mark.frontend
def test_the_popup_switches_layout_on_the_next_opening_when_the_tutorial_starts_or_ends(page: Page) -> None:
    # Built at page load before the tutorial started.
    errors = _install(page, tutorial=False)
    page.evaluate("window.isInTutorial = true")
    _reopen(page)
    during = _layout(page)
    page.evaluate("window.isInTutorial = false")
    _reopen(page)
    after = _layout(page)

    assert during["layout"] == "legacy" and during["quick"] is False
    assert set(TUTORIAL_PANELS) <= set(during["panels"]), during["panels"]
    # The old side panels hang on <body>: they go away with the old layout, none left behind.
    assert (after["layout"], after["quick"], after["panels"]) == ("quick", True, [])
    assert page.locator("[data-neko-sidepanel-type='animation-settings']").count() == 0
    assert errors == []
