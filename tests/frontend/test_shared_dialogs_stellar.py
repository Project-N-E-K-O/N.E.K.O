"""Shared dialogs (static/common_dialogs.js) in the Qingchuang / Xinghui look on the home page and chat window.

The look lives in static/css/neko-ui.css and applies on pages whose body carries nk-standalone-page
or nk-dialogs. These tests mount small host pages through Playwright routes (no backend):
  - a host with the home page's stylesheet order and body.nk-dialogs
  - a host that loads the style library but carries neither class
  - a legacy host that does not load the style library at all
"""

from __future__ import annotations

import mimetypes
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Page

ROOT = Path(__file__).resolve().parents[2]

# Same order as templates/index.html: common_dialogs.js runs first (its own style block lands at the
# top of the head), then the legacy home sheet, the dark sheet, and the style library after both.
HOME_HEAD = (
    "<script src='/static/common_dialogs.js'></script>"
    "<link rel='stylesheet' href='/static/css/index.css'>"
    "<link rel='stylesheet' href='/static/css/dark-mode.css'>"
    "<link rel='stylesheet' href='/static/css/neko-ui.css'>"
    "<script src='/static/neko-ui.js'></script>"
)
HOSTS = {
    "/home_host": (HOME_HEAD, "subtitle-web-host nk-dialogs"),
    "/unscoped_host": (HOME_HEAD, "subtitle-web-host"),
    "/legacy_host": (
        "<script src='/static/common_dialogs.js'></script>"
        "<link rel='stylesheet' href='/static/css/dark-mode.css'>",
        "",
    ),
}

READ_TOKENS = """() => {
    const probe = document.createElement('div');
    document.body.appendChild(probe);
    const read = (name) => { probe.style.color = `var(${name})`; return getComputedStyle(probe).color; };
    const out = {};
    for (const name of ['surface-solid', 'surface-2', 'ink', 'ink-2', 'line-strong', 'danger', 'primary-ink',
                        'primary-ink-base', 'primary-soft', 'scrim', 'on-lit', 'warn']) {
        out[name] = read('--nk-' + name);
    }
    probe.remove();
    return out;
}"""

SKY_BLUE_FOCUS = "rgb(74, 163, 223)"  # the dark sheet's global focus colour


def _mount(page: Page, path: str, theme: str = "light") -> None:
    head, body_class = HOSTS[path]

    def handler(route) -> None:
        url = urlparse(route.request.url)
        if url.path == path:
            theme_attr = " data-theme='dark'" if theme == "dark" else ""
            html = (
                f"<!doctype html><html{theme_attr}><head><meta charset='utf-8'>{head}</head>"
                f"<body class='{body_class}'><button id='opener'>opener</button></body></html>"
            )
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if url.path.startswith("/static/"):
            asset = ROOT / url.path.lstrip("/")
            if asset.is_file():
                mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                route.fulfill(status=200, content_type=f"{mime}; charset=utf-8", body=asset.read_bytes())
                return
        route.fulfill(status=404, body=b"")

    page.unroute("**/*")
    page.route("**/*", handler)
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(f"http://neko.test{path}", wait_until="domcontentloaded")
    page.wait_for_function("() => typeof window.showConfirm === 'function'", timeout=5000)
    # index.css makes html / body click-through for the transparent desktop window; the host needs a
    # real pointer target so the page is in pointer (not keyboard) modality before a dialog opens.
    page.add_style_tag(content="#opener { position: fixed; left: 0; top: 0; pointer-events: auto !important; }")
    page.click("#opener")


def _close_all(page: Page) -> None:
    page.evaluate(
        """async () => {
            document.querySelectorAll('.modal-overlay .modal-btn-secondary, .modal-overlay .modal-btn').forEach((b, i) => {
                if (i === 0) b.click();
            });
            await new Promise((resolve) => setTimeout(resolve, 320));
            document.querySelectorAll('.modal-overlay').forEach((node) => node.remove());
        }"""
    )


def _style(page: Page, selector: str, *props: str) -> dict[str, str]:
    return page.evaluate(
        "([selector, props]) => { const cs = getComputedStyle(document.querySelector(selector));"
        " const out = {}; props.forEach((p) => { out[p] = cs[p]; }); return out; }",
        [selector, list(props)],
    )


def _settle(page: Page) -> None:
    page.wait_for_selector(".modal-overlay .modal-dialog, .modal-overlay .hosted-box")
    page.wait_for_timeout(450)


@pytest.mark.frontend_contract
def test_home_and_chat_opt_in_and_the_rules_exist_once() -> None:
    index = (ROOT / "templates/index.html").read_text(encoding="utf-8")
    chat = (ROOT / "templates/chat.html").read_text(encoding="utf-8")
    for template in (index, chat):
        body_tag = re.search(r"<body class=\"([^\"]*)\"", template)
        assert body_tag and "nk-dialogs" in body_tag.group(1).split()
        assert "/static/css/neko-ui.css" in template
        assert "/static/common_dialogs.js" in template
        # the library has to come after the dark sheet: equal-weight rules are settled by source order
        assert template.index("/static/css/dark-mode.css") < template.index("/static/css/neko-ui.css")

    # One copy of the look: in the library, shared by standalone pages and the home / chat pages.
    library = (ROOT / "static/css/neko-ui.css").read_text(encoding="utf-8")
    assert "body:is(.nk-standalone-page, .nk-dialogs) .modal-dialog {" in library
    assert ".modal-" not in (ROOT / "static/css/neko-page.css").read_text(encoding="utf-8")
    assert not re.search(r"body\.nk-standalone-page \.modal-", library)

    # Pages that use the shared dialogs without the library keep the legacy look: they must not carry the class.
    for name in ("model_manager", "viewer", "card_maker", "character_card_manager",
                 "live2d_parameter_editor", "avatar_tool_editor"):
        template = (ROOT / "templates" / f"{name}.html").read_text(encoding="utf-8")
        assert "common_dialogs.js" in template
        assert "neko-ui.css" not in template
        assert "nk-dialogs" not in template and "nk-standalone-page" not in template

    # The script side reads the same two classes in both places.
    dialogs_js = (ROOT / "static/common_dialogs.js").read_text(encoding="utf-8")
    library_js = (ROOT / "static/neko-ui.js").read_text(encoding="utf-8")
    assert "['nk-standalone-page', 'nk-dialogs']" in dialogs_js
    assert "bodyClasses.contains('nk-standalone-page') || bodyClasses.contains('nk-dialogs')" in library_js


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_home_dialog_uses_design_variables_in_both_themes(page: Page, theme: str) -> None:
    _mount(page, "/home_host", theme)
    tokens = page.evaluate(READ_TOKENS)

    page.evaluate("() => { window.showConfirm('Restore the defaults?', 'Confirm'); }")
    _settle(page)
    dialog = _style(page, ".modal-dialog", "backgroundColor", "borderTopColor", "color", "borderTopLeftRadius", "width")
    assert dialog["backgroundColor"] == tokens["surface-solid"]
    assert dialog["borderTopColor"] == tokens["line-strong"]
    assert dialog["color"] == tokens["ink"]
    assert dialog["borderTopLeftRadius"] == "36px"
    assert dialog["width"] == "460px"
    overlay = _style(page, ".modal-overlay", "backgroundColor", "backdropFilter")
    assert overlay["backgroundColor"] == tokens["scrim"]
    assert overlay["backdropFilter"] == "blur(6px)"

    primary = _style(page, ".modal-btn-primary", "backgroundImage", "color", "borderTopRightRadius", "height")
    assert "linear-gradient" in primary["backgroundImage"]
    assert primary["color"] == tokens["on-lit"]
    assert primary["borderTopRightRadius"] == "0px"
    assert primary["height"] == "40px"
    star = page.evaluate("() => getComputedStyle(document.querySelector('.modal-btn-primary'), '::after').content")
    assert star != "none"

    # Cancel is an exit action: text only, both as a class and as what is painted.
    cancel_class = page.evaluate("() => document.querySelector('.modal-footer .modal-btn').className")
    assert cancel_class.split() == ["modal-btn", "modal-btn-secondary", "modal-btn-ghost"]
    cancel = _style(page, ".modal-btn-ghost", "backgroundColor", "borderTopColor", "color")
    assert cancel["backgroundColor"] == "rgba(0, 0, 0, 0)"
    assert cancel["borderTopColor"] == "rgba(0, 0, 0, 0)"
    assert cancel["color"] == tokens["ink-2"]

    # Hover: the dark sheet's own hover rules outweigh a resting-state rule, so hover has to restate the fill.
    page.hover(".modal-btn-ghost")
    page.wait_for_timeout(500)
    hovered = _style(page, ".modal-btn-ghost", "backgroundColor", "transform")
    assert hovered["backgroundColor"] == tokens["primary-soft"]
    assert hovered["transform"] == "none"
    page.mouse.move(2, 400)
    _close_all(page)

    # A destructive confirm: soft danger fill with danger ink, never the legacy solid red.
    page.evaluate("() => { window.showConfirm('Clear everything?', 'Clear', { danger: true }); }")
    _settle(page)
    danger = _style(page, ".modal-btn-danger", "color", "backgroundImage")
    assert danger["color"] == tokens["danger"]
    assert danger["backgroundImage"] == "none"
    _close_all(page)

    # Several choices: the ones that are not the primary stay secondary buttons, hover keeps their fill.
    page.evaluate(
        """() => { window.showDecisionPrompt({ title: 'Watch together?', message: 'A question', dismissValue: 'b',
            buttons: [{ value: 'a', text: 'Never', variant: 'secondary' }, { value: 'b', text: 'Not now', variant: 'secondary' },
                      { value: 'c', text: 'Yes', variant: 'primary' }] }); }"""
    )
    _settle(page)
    resting = _style(page, ".modal-btn-secondary", "backgroundColor", "color")
    assert resting["backgroundColor"] == tokens["surface-2"]
    assert resting["color"] == tokens["primary-ink-base"]
    page.hover(".modal-btn-secondary")
    page.wait_for_timeout(500)
    assert _style(page, ".modal-btn-secondary", "backgroundColor")["backgroundColor"] == tokens["surface-2"]
    assert page.evaluate("() => document.querySelectorAll('.modal-btn-primary').length") == 1
    page.mouse.move(2, 400)
    _close_all(page)

    # The prompt's text box: same edge and focus ring as the library's own field, no global focus outline.
    page.evaluate("() => { window.showPrompt('Name it', 'Weekend', 'Input'); }")
    _settle(page)
    field = _style(page, ".modal-input", "backgroundColor", "borderTopLeftRadius", "outlineStyle", "boxShadow")
    assert field["backgroundColor"] == tokens["surface-solid"]
    assert field["borderTopLeftRadius"] == "14px"
    assert field["outlineStyle"] == "none"
    assert SKY_BLUE_FOCUS not in field["boxShadow"]
    _close_all(page)


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_home_dialog_keyboard_focus_ring_follows_the_theme(page: Page, theme: str) -> None:
    _mount(page, "/home_host", theme)
    tokens = page.evaluate(READ_TOKENS)
    page.evaluate("() => { window.showConfirm('Clear everything?', 'Clear', { danger: true }); }")
    _settle(page)
    seen = []
    for _ in range(2):
        page.keyboard.press("Tab")
        page.wait_for_timeout(450)
        seen.append(page.evaluate(
            """() => { const a = document.activeElement; const cs = getComputedStyle(a);
                return { cls: a.className, ring: a.matches(':focus-visible'), style: cs.outlineStyle,
                         color: cs.outlineColor, shadow: cs.boxShadow }; }"""
        ))
    assert {item["cls"] for item in seen} == {"modal-btn modal-btn-secondary modal-btn-ghost", "modal-btn modal-btn-danger"}
    for item in seen:
        assert item["ring"] is True
        assert item["style"] == "solid"
        assert item["color"] == tokens["primary-ink"]
        # neither the dark sheet's sky-blue halo nor common_dialogs' own hard-coded blue one
        assert SKY_BLUE_FOCUS not in item["shadow"]
        assert "79, 140, 255" not in item["shadow"]
    _close_all(page)


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_skinned_dialogs_follow_the_shared_look(page: Page, theme: str) -> None:
    _mount(page, "/home_host", theme)
    tokens = page.evaluate(READ_TOKENS)

    # Theater skin: same card and buttons as any dialog in both themes, but no scrim.
    page.evaluate(
        "() => { window.showConfirm('End the show?', 'End', { okText: 'Confirm', cancelText: 'Cancel', danger: true, skin: 'theater' }); }"
    )
    _settle(page)
    overlay = _style(page, ".modal-overlay-theater", "backgroundColor", "backdropFilter")
    assert overlay == {"backgroundColor": "rgba(0, 0, 0, 0)", "backdropFilter": "none"}
    dialog = _style(page, ".modal-dialog-theater", "backgroundColor", "color", "paddingTop", "width")
    assert dialog["backgroundColor"] == tokens["surface-solid"]
    assert dialog["color"] == tokens["ink"]
    assert dialog["paddingTop"] == "0px"
    assert dialog["width"] == "460px"
    assert _style(page, ".modal-btn-danger", "color", "backgroundImage") == {"color": tokens["danger"], "backgroundImage": "none"}
    assert _style(page, ".modal-btn-ghost", "backgroundColor")["backgroundColor"] == "rgba(0, 0, 0, 0)"
    assert page.evaluate("() => document.activeElement === document.querySelector('.modal-dialog-theater')")
    _close_all(page)

    # Autostart prompt: keeps its cat and its centred layout, takes card, type and buttons from the shared look.
    page.evaluate(
        """() => { window.showDecisionPrompt({ skin: 'autostart-retention',
            title: 'Start N.E.K.O. with the computer?', message: 'It will be ready next time.',
            dismissValue: null, closeOnClickOutside: false, closeOnEscape: false,
            buttons: [{ value: 'later', text: 'Later', variant: 'secondary' }, { value: 'accept', text: 'Start', variant: 'primary' },
                      { value: 'never', text: 'Never', variant: 'link' }] }); }"""
    )
    _settle(page)
    layout = page.evaluate(
        """() => {
            const q = (s) => document.querySelector('.modal-dialog-autostart-retention ' + s);
            const rect = (n) => { const r = n.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; };
            const dialog = document.querySelector('.modal-dialog-autostart-retention');
            const title = q('.modal-title'); const primary = q('.modal-btn-primary'); const link = q('.modal-btn-link');
            const lineHeight = parseFloat(getComputedStyle(title).lineHeight);
            return {
                dialog: rect(dialog), dialogBg: getComputedStyle(dialog).backgroundColor,
                cat: !!dialog.querySelector('.exit-retention-cat-character'),
                titleLines: Math.round(rect(title).h / lineHeight), titleAlign: getComputedStyle(q('.modal-header')).textAlign,
                titleColor: getComputedStyle(title).color,
                primary: rect(primary), primaryBg: getComputedStyle(primary).backgroundImage, primaryOverflow: getComputedStyle(primary).overflow,
                secondaryBg: getComputedStyle(q('.modal-btn-secondary')).backgroundColor,
                secondaryColor: getComputedStyle(q('.modal-btn-secondary')).color,
                link: rect(link), linkBg: getComputedStyle(link).backgroundColor, linkColor: getComputedStyle(link).color,
                footerBorder: getComputedStyle(q('.modal-footer')).borderTopWidth,
            };
        }"""
    )
    assert layout["cat"] is True
    assert round(layout["dialog"]["w"]) == 620
    assert layout["dialogBg"] == tokens["surface-solid"]
    assert layout["titleLines"] == 1 and layout["titleAlign"] == "center"
    assert layout["titleColor"] == tokens["ink"]
    assert round(layout["primary"]["h"]) == 48
    assert "linear-gradient" in layout["primaryBg"]
    assert layout["primaryOverflow"] == "visible"  # the corner star must not be clipped
    assert layout["secondaryBg"] == tokens["surface-2"]
    assert layout["secondaryColor"] == tokens["primary-ink-base"]
    assert layout["footerBorder"] == "0px"
    # the small "never" line sits under the two buttons, clear of them, inside the card
    assert layout["link"]["t"] >= layout["primary"]["b"]
    assert layout["link"]["r"] <= layout["dialog"]["r"] and layout["link"]["b"] <= layout["dialog"]["b"]
    assert layout["linkBg"] == "rgba(0, 0, 0, 0)" and layout["linkColor"] == tokens["ink-2"]
    page.hover(".modal-dialog-autostart-retention .modal-btn-primary")
    page.wait_for_timeout(500)
    assert _style(page, ".modal-dialog-autostart-retention .modal-btn-primary", "transform")["transform"] == "none"
    page.mouse.move(2, 400)
    _close_all(page)

    # Persona fallback panel: its overlay stays clear, its notice line takes the theme's own warning colour.
    page.evaluate(
        """() => {
            const overlay = document.createElement('div');
            overlay.className = 'modal-overlay visit-persona-overlay';
            overlay.innerHTML = '<div class="modal-dialog visit-persona"><div class="modal-body visit-persona-body">'
                + '<p class="visit-dialog-line is-warning">check before leaving</p></div></div>';
            document.body.appendChild(overlay);
        }"""
    )
    persona = _style(page, ".visit-persona-overlay", "backgroundColor", "backdropFilter", "pointerEvents")
    assert persona == {"backgroundColor": "rgba(0, 0, 0, 0)", "backdropFilter": "none", "pointerEvents": "none"}
    assert _style(page, ".modal-dialog.visit-persona", "width")["width"] == "500px"
    assert _style(page, ".visit-dialog-line.is-warning", "color")["color"] == tokens["warn"]
    page.evaluate("() => document.querySelector('.visit-persona-overlay').remove()")

    # An overlay that only borrows the class (the version survey) is left alone.
    page.evaluate(
        """() => {
            const overlay = document.createElement('div');
            overlay.id = 'survey-modal-overlay';
            overlay.className = 'modal-overlay';
            overlay.style.background = 'rgba(0, 0, 0, 0.55)';
            overlay.innerHTML = '<div class="hosted-box">survey</div>';
            document.body.appendChild(overlay);
        }"""
    )
    survey = _style(page, "#survey-modal-overlay", "backgroundColor", "backdropFilter")
    assert survey == {"backgroundColor": "rgba(0, 0, 0, 0.55)", "backdropFilter": "none"}


@pytest.mark.frontend
def test_home_confirm_waits_for_the_lit_flash_capped_by_theme_tempo(page: Page) -> None:
    measured: dict[str, float] = {}
    for theme in ("light", "dark"):
        _mount(page, "/home_host", theme)
        base_ms = page.evaluate(
            "() => parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--nk-t-base'))"
        )
        assert base_ms == (360 if theme == "light" else 150)

        # One button: nothing to wait for.
        assert page.evaluate(
            """() => { window.showAlert('Notice'); const overlay = document.querySelector('.modal-overlay');
                overlay.querySelector('.modal-btn-primary').click(); return overlay.style.animation.includes('fadeOut'); }"""
        ) is True
        page.wait_for_function("() => !document.querySelector('.modal-overlay')")

        # Destructive confirm: closes at once, nothing lights up.
        assert page.evaluate(
            """() => { window.showConfirm('Clear?', 'Clear', { danger: true }); const overlay = document.querySelector('.modal-overlay');
                const btn = overlay.querySelector('.modal-btn-danger'); btn.click();
                return overlay.style.animation.includes('fadeOut') && !btn.classList.contains('is-just-lit'); }"""
        ) is True
        page.wait_for_function("() => !document.querySelector('.modal-overlay')")

        # Confirm with a primary button: it lights, the dialog waits for it, and the wait is capped by --nk-t-base.
        result = page.evaluate(
            """() => new Promise((resolve) => {
                const started = performance.now();
                window.showConfirm('Restore the defaults?', 'Confirm').then((value) => {
                    resolve({ value, elapsed: performance.now() - started, lit, waiting });
                });
                const overlay = document.querySelector('.modal-overlay');
                const btn = overlay.querySelector('.modal-btn-primary');
                btn.click();
                const lit = btn.classList.contains('is-just-lit');
                const waiting = !overlay.style.animation.includes('fadeOut');
            })"""
        )
        assert result["value"] is True
        assert result["lit"] is True and result["waiting"] is True
        # wait (at most --nk-t-base) + the 200ms fade, with scheduling slack
        assert result["elapsed"] <= base_ms + 200 + 250
        measured[theme] = result["elapsed"]
    assert measured["dark"] < measured["light"]


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_pages_without_the_class_or_the_library_keep_the_legacy_dialog(page: Page, theme: str) -> None:
    legacy_primary = "rgb(79, 140, 255)" if theme == "light" else "rgb(42, 123, 196)"
    legacy_cancel = "rgb(224, 224, 224)" if theme == "light" else "rgb(68, 68, 68)"
    legacy_card = "rgb(255, 255, 255)" if theme == "light" else "rgb(45, 45, 45)"
    for path in ("/legacy_host", "/unscoped_host"):
        _mount(page, path, theme)
        page.evaluate("() => { window.showConfirm('Restore the defaults?', 'Confirm'); }")
        _settle(page)
        assert _style(page, ".modal-dialog", "backgroundColor", "borderTopLeftRadius") == {
            "backgroundColor": legacy_card, "borderTopLeftRadius": "12px"}
        assert _style(page, ".modal-overlay", "backdropFilter")["backdropFilter"] == "none"
        primary = _style(page, ".modal-btn-primary", "backgroundColor", "backgroundImage", "borderTopRightRadius")
        assert primary == {"backgroundColor": legacy_primary, "backgroundImage": "none", "borderTopRightRadius": "6px"}
        # the cancel button carries the new class name, which means nothing here
        assert "modal-btn-ghost" in page.evaluate("() => document.querySelector('.modal-footer .modal-btn').className")
        assert _style(page, ".modal-btn-ghost", "backgroundColor")["backgroundColor"] == legacy_cancel
        # no lit flash, no wait
        assert page.evaluate(
            """() => { const overlay = document.querySelector('.modal-overlay'); const btn = overlay.querySelector('.modal-btn-primary');
                btn.click(); return overlay.style.animation.includes('fadeOut') && !btn.classList.contains('is-just-lit'); }"""
        ) is True
        page.wait_for_function("() => !document.querySelector('.modal-overlay')")
