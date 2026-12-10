"""The community hub panel as one of the avatar-side surfaces.

It is opened by the planet button next to the avatar, so it has to behave like
the other panels opened from there: open on the outer side of the toolbar
rather than on top of her, light up the button that opened it, take its
colours and type from the shared design tokens (so it follows the theme), and
use the shared button component.
"""

import mimetypes
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Page

ROOT = Path(__file__).resolve().parents[2]

HUB_BODY = {
    "logged_in": True,
    "account": {"id": "owner", "display_name": "Owner", "avatar_url": "hue:205", "presence_status": "online"},
    "friends": [
        {"id": "friend-0", "display_name": "Friend 0", "avatar_url": "hue:90", "online": True, "presence_status": "online"},
    ],
    "recommendations": [{"id": "rec-0", "display_name": "Recommended 0", "avatar_url": "hue:120"}],
}

# The toolbar markup the avatar buttons produce: a host that records which side of her it
# stands on, and the planet button inside it.
PAGE_HTML = """<!doctype html>
<html><head>
<link rel="stylesheet" href="/static/css/neko-ui.css">
<link rel="stylesheet" href="/static/css/social-hub.css">
</head><body style="margin:0">
<div id="demo-floating-buttons" __SIDE__ style="position:fixed;left:__LEFT__px;top:200px;display:flex;flex-direction:column">
  <div id="demo-btn-social" data-nk-orb="social" style="width:48px;height:48px"></div>
</div>
<script src="/static/neko-ui.js"></script>
<script src="/static/social-hub.js"></script>
</body></html>"""


def _open_hub(page: Page, *, side: str | None, left: int, body: dict = HUB_BODY, dark: bool = False) -> None:
    html = PAGE_HTML.replace("__SIDE__", f'data-nk-side="{side}"' if side else "").replace("__LEFT__", str(left))

    def route(request_route):
        path = urlparse(request_route.request.url).path
        if path == "/":
            request_route.fulfill(content_type="text/html", body=html)
        elif path == "/api/community/visit-hub":
            request_route.fulfill(json=body)
        elif path.startswith("/api/"):
            request_route.fulfill(json={})
        else:
            asset = ROOT / path.lstrip("/")
            request_route.fulfill(
                status=200 if asset.is_file() else 404,
                body=asset.read_bytes() if asset.is_file() else b"",
                content_type=(mimetypes.guess_type(asset.name)[0] or "application/octet-stream") + "; charset=utf-8",
            )

    page.set_viewport_size({"width": 1280, "height": 800})
    page.route("**/*", route)
    page.goto("http://neko.test/")
    if dark:
        page.evaluate("document.documentElement.setAttribute('data-theme', 'dark')")
    page.evaluate("window.nekoSocialHub.open()")
    page.wait_for_selector(".neko-social-hub-layer:not([hidden]) .neko-social-hub-panel")
    # First reveal positions on the next frame.
    page.wait_for_function("document.querySelector('.neko-social-hub-panel').style.left !== ''")


def _placement(page: Page) -> dict:
    return page.evaluate(
        """() => {
            const panel = document.querySelector('.neko-social-hub-panel').getBoundingClientRect();
            const button = document.getElementById('demo-btn-social').getBoundingClientRect();
            return { panelLeft: panel.left, panelRight: panel.right, buttonLeft: button.left, buttonRight: button.right };
        }"""
    )


@pytest.mark.frontend
def test_hub_opens_on_the_outer_side_when_the_toolbar_stands_left_of_her(page: Page) -> None:
    # Toolbar on her left: she is to its right, so the panel goes to its left.
    _open_hub(page, side="left", left=700)
    placement = _placement(page)
    assert placement["panelRight"] <= placement["buttonLeft"]


@pytest.mark.frontend
@pytest.mark.parametrize("side", ["right", None])
def test_hub_keeps_opening_to_the_right_otherwise(page: Page, side) -> None:
    # Toolbar on her right, or a page that does not say (legacy toolbar, preview page).
    _open_hub(page, side=side, left=300)
    placement = _placement(page)
    assert placement["panelLeft"] >= placement["buttonRight"]


@pytest.mark.frontend
def test_hub_falls_back_to_the_other_side_when_the_outer_side_has_no_room(page: Page) -> None:
    # Outer side is the left, but only 120px there: the 360px panel cannot fit.
    _open_hub(page, side="left", left=120)
    placement = _placement(page)
    assert placement["panelLeft"] >= placement["buttonRight"]


@pytest.mark.frontend
def test_the_button_that_opened_the_hub_is_lit_while_it_is_open(page: Page) -> None:
    _open_hub(page, side="left", left=700)
    state = page.evaluate(
        """() => ({ active: document.getElementById('demo-btn-social').dataset.active,
                    open: document.getElementById('demo-floating-buttons').dataset.nkOpen })"""
    )
    assert state == {"active": "true", "open": "social"}

    page.evaluate("window.nekoSocialHub.close()")
    state = page.evaluate(
        """() => ({ active: document.getElementById('demo-btn-social').dataset.active,
                    open: document.getElementById('demo-floating-buttons').dataset.nkOpen === undefined,
                    hidden: document.querySelector('.neko-social-hub-layer').hidden })"""
    )
    assert state == {"active": "false", "open": True, "hidden": True}


@pytest.mark.frontend
def test_closing_the_hub_does_not_clear_another_panels_open_mark(page: Page) -> None:
    _open_hub(page, side="left", left=700)
    # Another panel took over the toolbar's mark in the meantime.
    page.evaluate("document.getElementById('demo-floating-buttons').dataset.nkOpen = 'settings'")
    page.evaluate("window.nekoSocialHub.close()")
    assert page.evaluate("document.getElementById('demo-floating-buttons').dataset.nkOpen") == "settings"


@pytest.mark.frontend
def test_closing_the_hub_fades_a_stand_in_out_instead_of_vanishing(page: Page) -> None:
    _open_hub(page, side="left", left=700)
    page.wait_for_timeout(300)
    ghost = page.evaluate(
        """() => {
            const before = document.querySelector('.neko-social-hub-panel').getBoundingClientRect();
            window.nekoSocialHub.close();
            const ghost = document.querySelector('body > [data-nk-ghost]');
            if (!ghost) return null;
            const rect = ghost.getBoundingClientRect();
            return { sameSpot: Math.abs(rect.left - before.left) < 1 && Math.abs(rect.top - before.top) < 1,
                     leaving: ghost.classList.contains('nk-surface-leave'),
                     pointerEvents: getComputedStyle(ghost).pointerEvents };
        }"""
    )
    assert ghost == {"sameSpot": True, "leaving": True, "pointerEvents": "none"}
    page.wait_for_function("document.querySelectorAll('[data-nk-ghost]').length === 0")


def _open_hub_on_a_slow_read(page: Page) -> list:
    """Open the hub while its reads are held: the panel shows the spinner card. Returns the held routes
    (the page's own start-up read and the one opening the hub)."""
    html = PAGE_HTML.replace("__SIDE__", 'data-nk-side="left"').replace("__LEFT__", "700")
    held = []

    def route(request_route):
        path = urlparse(request_route.request.url).path
        if path == "/":
            request_route.fulfill(content_type="text/html", body=html)
        elif path == "/api/community/visit-hub":
            held.append(request_route)
        elif path.startswith("/api/"):
            request_route.fulfill(json={})
        else:
            asset = ROOT / path.lstrip("/")
            request_route.fulfill(
                status=200 if asset.is_file() else 404,
                body=asset.read_bytes() if asset.is_file() else b"",
                content_type=(mimetypes.guess_type(asset.name)[0] or "application/octet-stream") + "; charset=utf-8",
            )

    page.set_viewport_size({"width": 1280, "height": 800})
    page.route("**/*", route)
    page.goto("http://neko.test/")
    page.evaluate("window.nekoSocialHub.open()")
    page.wait_for_selector(".neko-social-hub-layer:not([hidden]) .neko-social-hub-empty.is-loading")
    return held


@pytest.mark.frontend
def test_finishing_a_slow_read_fades_the_spinner_and_eases_the_content_in_once(page: Page) -> None:
    held = _open_hub_on_a_slow_read(page)
    while held:
        held.pop(0).fulfill(json=HUB_BODY)
    # The spinner card fades out where it is instead of being swapped away in one frame.
    page.wait_for_selector(".neko-social-hub-empty.is-loading.nk-swap-leaving", state="attached")
    # Then the panel grows from the spinner's height (inline height while it eases) and the new
    # content comes in with the library's content-swap entrance; the friend list cannot flash a scrollbar.
    page.wait_for_function(
        """() => {
            const panel = document.querySelector('.neko-social-hub-panel');
            return panel.style.height !== ''
                && !!panel.querySelector('.neko-social-hub-friend-scroller.nk-scroll-settle > .nk-swap-enter')
                && !panel.querySelector('.is-loading');
        }""",
        polling="raf",
    )
    page.wait_for_function(
        "!document.querySelector('.nk-swap-enter, .nk-swap-leaving')"
        " && document.querySelector('.neko-social-hub-panel').style.height === ''"
    )
    # Any later redraw (presence, invitations, language) rebuilds the panel without replaying it.
    page.evaluate("window.dispatchEvent(new Event('localechange'))")
    after = page.evaluate(
        """() => ({ swaps: document.querySelectorAll('.nk-swap-enter, .nk-swap-leaving').length,
                    height: document.querySelector('.neko-social-hub-panel').style.height,
                    friends: document.querySelectorAll('.neko-social-hub-friend:not(.neko-social-hub-recommendation)').length })"""
    )
    assert after == {"swaps": 0, "height": "", "friends": 1}


PRESS_ARROW_DOWN_ON_PRESENCE = """async (waitFor) => {
    // Wait (frame by frame) for the moment under test, then press the key on the presence button
    // and look at the focus in the same task: callers expect render() to have redrawn by then.
    const t0 = performance.now();
    while (!document.querySelector(waitFor)) {
        if (performance.now() - t0 > 5000) return { reached: false };
        await new Promise((resolve) => requestAnimationFrame(resolve));
    }
    const toggle = document.querySelector('.neko-social-hub-presence-toggle');
    toggle.focus();
    toggle.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true }));
    const active = document.activeElement;
    return { reached: true, focused: active && active.getAttribute('role'),
             menu: !!document.querySelector('.neko-social-hub-presence-menu') };
}"""


@pytest.mark.frontend
@pytest.mark.parametrize("moment", ["spinner fading", "content easing in"])
def test_arrow_keys_on_the_presence_button_work_while_a_slow_read_finishes(page: Page, moment: str) -> None:
    held = _open_hub_on_a_slow_read(page)
    if moment == "spinner fading":
        # Reopening keeps the signed-in account on screen above the spinner, so the button is there.
        while held:
            held.pop(0).fulfill(json=HUB_BODY)
        page.wait_for_function("!document.querySelector('.is-loading, .nk-swap-enter, .nk-swap-leaving')")
        page.evaluate("window.nekoSocialHub.close(); window.nekoSocialHub.open()")
        page.wait_for_selector(".neko-social-hub-layer:not([hidden]) .neko-social-hub-empty.is-loading")
        page.wait_for_selector(".neko-social-hub-presence-toggle")
        wait_for = ".neko-social-hub-empty.is-loading.nk-swap-leaving"
    else:
        wait_for = ".neko-social-hub-panel .nk-swap-enter .neko-social-hub-presence-toggle"
    while held:
        held.pop(0).fulfill(json=HUB_BODY)
    result = page.evaluate(PRESS_ARROW_DOWN_ON_PRESENCE, wait_for)
    assert result == {"reached": True, "focused": "menuitemradio", "menu": True}


@pytest.mark.frontend
def test_finishing_a_slow_read_shows_the_content_at_once_when_motion_is_reduced(page: Page) -> None:
    page.emulate_media(reduced_motion="reduce")
    held = _open_hub_on_a_slow_read(page)
    while held:
        held.pop(0).fulfill(json={"logged_in": False})
    page.wait_for_function("!window.nekoSocialHub._state.loading")
    shown = page.evaluate(
        """() => ({ spinner: !!document.querySelector('.is-loading'),
                    swaps: document.querySelectorAll('.nk-swap-enter, .nk-swap-leaving').length,
                    signedOut: !!document.querySelector('.neko-social-hub-empty.is-login') })"""
    )
    assert shown == {"spinner": False, "swaps": 0, "signedOut": True}


@pytest.mark.frontend
def test_hub_buttons_are_the_shared_button_component(page: Page) -> None:
    # Per-row main action: the tonal variant. The single call to action of an empty state: the primary one.
    _open_hub(page, side="left", left=700)
    page.wait_for_selector(".neko-social-hub-recommendation .neko-social-hub-button")
    row_action = page.evaluate(
        """() => {
            const button = document.querySelector('.neko-social-hub-recommendation .neko-social-hub-button');
            return { classes: Array.from(button.classList).filter((name) => name.startsWith('nk-')),
                     // Layout height: the panel is still scaling in, which would skew a bounding box.
                     height: button.offsetHeight };
        }"""
    )
    assert row_action["classes"] == ["nk-btn", "nk-btn--sm", "nk-btn--tonal"]
    assert row_action["height"] == 28

    page.unroute("**/*")
    _open_hub(page, side="left", left=700, body={"logged_in": False})
    # The panel can be up with its loading card before the signed-out card replaces it.
    page.wait_for_selector(".neko-social-hub-empty-action")
    call_to_action = page.evaluate(
        """() => Array.from(document.querySelector('.neko-social-hub-empty-action').classList)
            .filter((name) => name.startsWith('nk-'))"""
    )
    assert call_to_action == ["nk-btn", "nk-btn--sm", "nk-btn--primary"]


def _hub_look(page: Page) -> dict:
    return page.evaluate(
        """() => {
            const root = getComputedStyle(document.documentElement);
            const first = (value) => String(value).split(',')[0].trim().replace(/["']/g, '');
            const style = (selector) => getComputedStyle(document.querySelector(selector));
            const panel = style('.neko-social-hub-panel');
            const title = style('.neko-social-hub-title');
            // A friend row, not the smaller "people you may know" rows above it.
            const name = style('.neko-social-hub-friend:not(.neko-social-hub-recommendation) .neko-social-hub-name');
            const probe = document.createElement('i');
            // Inside the panel: it re-binds --nk-ink and --nk-primary-ink for the sky glass.
            document.querySelector('.neko-social-hub-panel').appendChild(probe);
            const resolved = (token) => { probe.style.color = `var(${token})`; return getComputedStyle(probe).color; };
            const textIsInk = panel.color === resolved('--nk-ink');
            const linkIsPrimaryInk = style('.neko-social-hub-community-link').color === resolved('--nk-primary-ink');
            // Out again before the weight count below walks the panel.
            probe.remove();
            return {
                panelFont: first(panel.fontFamily) === first(root.getPropertyValue('--nk-font')),
                titleFont: first(title.fontFamily) === first(root.getPropertyValue('--nk-font-display')),
                titleSize: title.fontSize,
                nameSize: name.fontSize,
                nameWeight: name.fontWeight,
                textIsInk,
                linkIsPrimaryInk,
                heaviest: Math.max(...Array.from(document.querySelectorAll('.neko-social-hub-panel *'))
                    .filter((node) => !String(node.className).includes('avatar'))
                    .map((node) => Number(getComputedStyle(node).fontWeight))),
            };
        }"""
    )


@pytest.mark.frontend
@pytest.mark.parametrize("dark", [False, True])
def test_hub_takes_type_and_colour_from_the_design_tokens_in_both_themes(page: Page, dark: bool) -> None:
    # No colour or font of its own: whatever the tokens say in this theme is what the hub shows.
    _open_hub(page, side="left", left=700, dark=dark)
    page.wait_for_selector(".neko-social-hub-friend:not(.neko-social-hub-recommendation) .neko-social-hub-name")
    assert _hub_look(page) == {
        "panelFont": True,
        "titleFont": True,
        "titleSize": "22px",
        "nameSize": "15px",
        "nameWeight": "500",
        "textIsInk": True,
        "linkIsPrimaryInk": True,
        "heaviest": 500,
    }
