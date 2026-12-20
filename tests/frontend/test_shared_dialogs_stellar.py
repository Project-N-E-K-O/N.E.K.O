"""Shared dialogs (static/common_dialogs.js) in the Qingchuang / Xinghui look on the home page and chat window.

The look lives in static/css/neko-ui.css and applies on pages whose body carries nk-standalone-page
or nk-dialogs. These tests mount small host pages through Playwright routes (no backend):
  - a host with the home page's stylesheet order and body.nk-dialogs
  - a host that loads the style library but carries neither class
  - a legacy host that does not load the style library at all
"""

from __future__ import annotations

import json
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
    "<link rel='stylesheet' href='/static/css/visit-dialogs.css'>"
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
    for (const name of ['surface-solid', 'surface-2', 'ink', 'ink-2', 'line-strong', 'danger', 'primary', 'primary-ink',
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

    # Standalone pages upgraded to Stellar Window opt in via nk-standalone-page and load neko-ui.css after common_dialogs.js.
    for name in (
        "avatar_tool_editor",
        "card_maker",
        "model_manager",
        "live2d_parameter_editor",
        "character_card_manager",
    ):
        upgraded_tpl = (ROOT / "templates" / f"{name}.html").read_text(encoding="utf-8")
        upgraded_body_tag = re.search(r"<body class=\"([^\"]*)\"", upgraded_tpl)
        assert upgraded_body_tag and "nk-standalone-page" in upgraded_body_tag.group(1).split()
        assert upgraded_tpl.index("/static/common_dialogs.js") < upgraded_tpl.index("/static/css/neko-ui.css")

    # Every template that loads common_dialogs.js now opts in to Stellar dialogs
    # (nk-dialogs on index/chat/jukebox, or nk-standalone-page on standalone pages).
    for tpl_path in sorted((ROOT / "templates").glob("*.html")):
        template = tpl_path.read_text(encoding="utf-8")
        if "/static/common_dialogs.js" not in template:
            continue
        assert "/static/css/neko-ui.css" in template, f"{tpl_path.name} loads common_dialogs.js without neko-ui.css"
        assert "/static/neko-ui.js" in template, f"{tpl_path.name} loads common_dialogs.js without neko-ui.js"
        body_tag = re.search(r"<body class=\"([^\"]*)\"", template)
        classes = set(body_tag.group(1).split()) if body_tag else set()
        assert classes & {"nk-dialogs", "nk-standalone-page"}, (
            f"{tpl_path.name} loads common_dialogs.js without nk-dialogs or nk-standalone-page"
        )

    # The script side keeps one list of those classes, in the library; common_dialogs.js asks the library.
    dialogs_js = (ROOT / "static/common_dialogs.js").read_text(encoding="utf-8")
    library_js = (ROOT / "static/neko-ui.js").read_text(encoding="utf-8")
    assert library_js.count("['nk-standalone-page', 'nk-dialogs']") == 1
    assert re.search(r"window\.NekoUI = \{\s*usesStellarDialogs,", library_js)
    assert "ui.usesStellarDialogs()" in dialogs_js
    assert "nk-dialogs" not in dialogs_js and "nk-standalone-page" not in dialogs_js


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

    # Autostart prompt: Yui's chin-rest sticker peeks over the card's top edge; keeps its centred layout,
    # takes card, type and buttons from the shared look.
    page.evaluate(
        """() => { window.showDecisionPrompt({ skin: 'autostart-retention',
            title: 'Start N.E.K.O. with the computer?', message: 'It will be ready next time.',
            dismissValue: null, closeOnClickOutside: false, closeOnEscape: false,
            buttons: [{ value: 'later', text: 'Later', variant: 'secondary' }, { value: 'accept', text: 'Start', variant: 'primary' },
                      { value: 'never', text: 'Never', variant: 'link' }] }); }"""
    )
    _settle(page)
    page.wait_for_function(
        "() => { const art = document.querySelector('.autostart-retention-peek-art'); return !!art && art.complete; }",
        timeout=5000,
    )
    layout = page.evaluate(
        """() => {
            const q = (s) => document.querySelector('.modal-dialog-autostart-retention ' + s);
            const rect = (n) => { const r = n.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; };
            const dialog = document.querySelector('.modal-dialog-autostart-retention');
            const title = q('.modal-title'); const primary = q('.modal-btn-primary'); const link = q('.modal-btn-link');
            const peek = q('.autostart-retention-peek'); const art = q('.autostart-retention-peek-art');
            const lineHeight = parseFloat(getComputedStyle(title).lineHeight);
            const peekRect = rect(peek);
            const hit = document.elementFromPoint((peekRect.l + peekRect.r) / 2, (peekRect.t + peekRect.b) / 2);
            return {
                dialog: rect(dialog), dialogBg: getComputedStyle(dialog).backgroundColor,
                oldCat: !!document.querySelector('.exit-retention-cat-character, .exit-retention-cat-backglow'),
                peek: peekRect, art: rect(art), artNatural: art.naturalWidth, artHidden: peek.getAttribute('aria-hidden'),
                peekHitsOverlay: hit === dialog.parentElement,
                borderTop: parseFloat(getComputedStyle(dialog).borderTopWidth), titleTop: rect(title).t,
                viewportH: window.innerHeight,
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
    # The CSS-drawn cat is gone; the sticker is there and loaded, purely decorative.
    assert layout["oldCat"] is False
    assert layout["artNatural"] > 0 and layout["artHidden"] == "true"
    # Centred over the card, 215px tall; 157px of it shows above the card's outer top edge, the frame's
    # transparent bottom edge lies on the card's border, and the art's lower 58px is cut there, so it reads
    # as tucked behind the card. The card's top to the title is 40.
    dialog, peek, art, border = layout["dialog"], layout["peek"], layout["art"], layout["borderTop"]
    assert abs((art["l"] + art["r"]) / 2 - (dialog["l"] + dialog["r"]) / 2) < 1
    assert art["h"] == pytest.approx(215, abs=0.5)
    assert art["t"] == pytest.approx(peek["t"], abs=0.5)
    assert dialog["t"] - peek["t"] == pytest.approx(157, abs=0.5)
    assert peek["b"] == pytest.approx(dialog["t"] + border, abs=0.5)
    assert art["b"] - dialog["t"] == pytest.approx(58, abs=0.5)
    assert layout["titleTop"] - dialog["t"] == pytest.approx(border + 40, abs=0.5)
    # sticker and card together sit in the middle of the window, nothing above the top
    assert peek["t"] >= 0
    assert peek["t"] == pytest.approx(layout["viewportH"] - dialog["b"], abs=2)
    # the sticker never takes the pointer: what is under it is the overlay, as before
    assert layout["peekHitsOverlay"] is True
    assert round(layout["dialog"]["w"]) == 520  # short copy: the card's smallest width
    assert layout["dialogBg"] == tokens["surface-solid"]
    assert layout["titleLines"] == 1 and layout["titleAlign"] == "center"
    assert layout["titleColor"] == tokens["ink"]
    assert round(layout["primary"]["h"]) == 48
    assert "linear-gradient" in layout["primaryBg"]
    assert layout["primaryOverflow"] == "visible"  # the corner star must not be clipped
    assert layout["secondaryBg"] == tokens["surface-2"]
    assert layout["secondaryColor"] == tokens["primary-ink-base"]
    assert layout["footerBorder"] == "0px"
    # the small "never" line sits right under the two buttons, on the card's centre line, inside the card
    assert layout["link"]["t"] - layout["primary"]["b"] == pytest.approx(12, abs=0.5)
    assert (layout["link"]["l"] + layout["link"]["r"]) / 2 == pytest.approx((dialog["l"] + dialog["r"]) / 2, abs=1)
    assert dialog["b"] - layout["link"]["b"] == pytest.approx(border + 24, abs=0.5)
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
                + '<p class="visit-dialog-line is-warning">check before leaving</p>'
                + '<textarea class="modal-input visit-persona-text nk-textarea" rows="8">a short introduction</textarea></div></div>';
            document.body.appendChild(overlay);
        }"""
    )
    persona = _style(page, ".visit-persona-overlay", "backgroundColor", "backdropFilter", "pointerEvents")
    assert persona == {"backgroundColor": "rgba(0, 0, 0, 0)", "backdropFilter": "none", "pointerEvents": "none"}
    assert _style(page, ".modal-dialog.visit-persona", "width")["width"] == "500px"
    assert _style(page, ".visit-dialog-line.is-warning", "color")["color"] == tokens["warn"]
    # Its introduction box is the library's multi-line text box: same type as the dialog text, no resize
    # grip, as tall as its text needs (four lines at least) rather than the eight rows the markup asks for.
    box = page.evaluate(
        """() => {
            const node = document.querySelector('.visit-persona-text');
            const cs = getComputedStyle(node);
            const body = getComputedStyle(document.querySelector('.visit-persona-body'));
            return { resize: cs.resize, radius: cs.borderTopLeftRadius, bg: cs.backgroundColor, sameFont: cs.fontFamily === body.fontFamily,
                     leading: parseFloat(cs.lineHeight) / parseFloat(cs.fontSize), paddingLeft: cs.paddingLeft,
                     lines: (node.getBoundingClientRect().height - 27) / parseFloat(cs.lineHeight) };
        }"""
    )
    assert box["resize"] == "none" and box["radius"] == "14px" and box["sameFont"] is True
    # the template's own type and padding, not the dialog's single-line input rule (1.4) or the legacy sheet's
    assert box["leading"] == pytest.approx(1.65, abs=0.01) and box["paddingLeft"] == "14px"
    assert box["bg"] == tokens["surface-solid"]
    assert box["lines"] == pytest.approx(4, abs=0.1)
    page.evaluate("() => document.querySelector('.visit-persona-text').focus()")
    page.wait_for_timeout(500)
    focused = _style(page, ".visit-persona-text", "borderTopColor", "outlineStyle", "boxShadow")
    assert focused["borderTopColor"] == tokens["primary"]
    assert focused["outlineStyle"] == "none"
    assert focused["boxShadow"].startswith(tokens["primary-soft"]) and SKY_BLUE_FOCUS[4:-1] not in focused["boxShadow"]
    # ...and the panel really asks for it.
    assert "'modal-input visit-persona-text nk-textarea'" in (ROOT / "frontend/app-shell/src/foundation/visit-persona-panel.ts").read_text(encoding="utf-8")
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


MEASURE_BUTTONS = """() => {
    const dialog = document.querySelector('.modal-dialog').getBoundingClientRect();
    return Array.from(document.querySelectorAll('.modal-dialog .modal-btn')).map((b) => {
        const r = b.getBoundingClientRect();
        // Where the label's glyph boxes are, measured on the text itself: scrollWidth would also count
        // the primary button's corner star, which sits outside the button on purpose.
        const range = document.createRange();
        range.selectNodeContents(b);
        const t = range.getBoundingClientRect();
        return {
            text: b.textContent, link: b.classList.contains('modal-btn-link'),
            top: Math.round(r.top), height: Math.round(r.height),
            spill: Math.max(r.top - t.top, t.bottom - r.bottom, r.left - t.left, t.right - r.right),
            roomY: Math.min(t.top - r.top, r.bottom - t.bottom),
            inside: r.left >= dialog.left - 0.5 && r.right <= dialog.right + 0.5 && r.bottom <= dialog.bottom + 0.5,
        };
    });
}"""


def _assert_label_fits(button: dict, where: tuple) -> None:
    assert button["spill"] <= 0.5, (where, button)
    assert button["inside"], (where, button)
    if not button["link"]:
        # not merely inside: the text keeps clear of the button's edge
        assert button["roomY"] >= 3, (where, button)


def _locale(name: str) -> dict:
    return json.loads((ROOT / "static/locales" / f"{name}.json").read_text(encoding="utf-8"))


def _show_context_prompt(page: Page, strings: dict, context: str) -> list[str]:
    """The home page's three-choice prompt with one locale's real copy; returns the three labels."""
    prompt = strings["contextPrompt"]
    labels = [prompt["never"], prompt[context]["decline"], prompt[context]["accept"]]
    page.evaluate(
        """([title, message, labels]) => { window.showDecisionPrompt({ title, message, dismissValue: 'decline',
            buttons: [{ value: 'never', text: labels[0], variant: 'secondary' },
                      { value: 'decline', text: labels[1], variant: 'secondary' },
                      { value: 'accept', text: labels[2], variant: 'primary' }] }); }""",
        [prompt[context]["title"], prompt[context]["message"], labels],
    )
    _settle(page)
    return labels


def _show_autostart_prompt(page: Page, strings: dict, *, never: bool = True) -> None:
    """``never=False`` is the first few times it asks: there is no "never" button yet."""
    auto = strings["autostartPrompt"]
    page.evaluate(
        """([title, message, labels]) => { window.showDecisionPrompt({ skin: 'autostart-retention', title, message,
            dismissValue: null, closeOnClickOutside: false, closeOnEscape: false,
            buttons: [{ value: 'later', text: labels[0], variant: 'secondary' },
                      { value: 'accept', text: labels[1], variant: 'primary' },
                      { value: 'never', text: labels[2], variant: 'link' }].slice(0, labels.length) }); }""",
        [auto["title"], auto["message"], [auto["later"], auto["startNow"], *([auto["never"]] if never else [])]],
    )
    _settle(page)


@pytest.mark.frontend
def test_button_labels_in_every_language_stay_inside_their_buttons(page: Page) -> None:
    """Button copy comes from eight locales and the dialog has a fixed width: buttons that do not fit one
    row move to the next row, and a label never spills out of its button."""
    _mount(page, "/home_host", "light")
    locales = sorted(path.stem for path in (ROOT / "static/locales").glob("*.json"))
    assert len(locales) == 8
    rows_seen: dict[str, int] = {}
    for name in locales:
        strings = _locale(name)
        for context in ("work", "play"):
            labels = _show_context_prompt(page, strings, context)
            buttons = page.evaluate(MEASURE_BUTTONS)
            assert [b["text"] for b in buttons] == labels
            for button in buttons:
                _assert_label_fits(button, (name, context))
                assert button["height"] >= 40, (name, context, button)
            rows_seen[f"{name}.{context}"] = len({b["top"] for b in buttons})
            _close_all(page)

        # The autostart prompt keeps its own centred layout; its copy must fit its buttons too.
        # Letter spacing follows the page language (--nk-ls), and the card's width follows the copy.
        page.evaluate("(lang) => { document.documentElement.lang = lang; }", name)
        _show_autostart_prompt(page, strings)
        autostart_buttons = page.evaluate(MEASURE_BUTTONS)
        for button in autostart_buttons:
            _assert_label_fits(button, (name, "autostart"))
        # the small "never" line stays below the two buttons in every language
        link = [b for b in autostart_buttons if b["link"]][0]
        assert all(link["top"] >= b["top"] + b["height"] for b in autostart_buttons if not b["link"]), (name, autostart_buttons)
        # the card grows with its copy, so every language gets the same card: one-line title, the two buttons on one row
        assert len({b["top"] for b in autostart_buttons if not b["link"]}) == 1, (name, autostart_buttons)
        title_lines = page.evaluate(
            "() => { const t = document.querySelector('.modal-title'); return Math.round(t.offsetHeight / parseFloat(getComputedStyle(t).lineHeight)); }"
        )
        assert title_lines == 1, name
        _close_all(page)

    # Portuguese "focused on work": the primary label alone nearly fills a 460px dialog, so the three
    # buttons cannot share a row. They take more rows; they are not squeezed into one.
    assert rows_seen["pt.work"] >= 2, rows_seen
    # Short copy still sits on one row.
    assert rows_seen["zh-CN.play"] == 1, rows_seen

    # A single label wider than the dialog wraps inside its button, and the button grows with it.
    long_label = "Sim, pode desligar agora mesmo o compartilhamento de tela e não me pergunte de novo hoje"
    page.evaluate("(text) => { window.showConfirm('?', 'Confirm', { okText: text }); }", long_label)
    _settle(page)
    tall = [b for b in page.evaluate(MEASURE_BUTTONS) if b["text"] == long_label][0]
    assert tall["height"] > 40
    _assert_label_fits(tall, ("long label",))
    _close_all(page)


@pytest.mark.frontend
def test_labels_wrap_inside_buttons_in_a_narrow_window(page: Page) -> None:
    """In a phone-sized window the autostart prompt's two big buttons become full-width and narrower than
    their longest labels."""
    _mount(page, "/home_host", "light")
    page.set_viewport_size({"width": 360, "height": 780})
    locales = sorted(path.stem for path in (ROOT / "static/locales").glob("*.json"))
    wrapped = 0
    for name in locales:
        strings = _locale(name)
        _show_autostart_prompt(page, strings)
        buttons = page.evaluate(MEASURE_BUTTONS)
        for button in buttons:
            _assert_label_fits(button, (name, "autostart@360"))
        wrapped += sum(1 for b in buttons if not b["link"] and b["height"] > 48)
        link = [b for b in buttons if b["link"]][0]
        assert all(link["top"] >= b["top"] + b["height"] for b in buttons if not b["link"]), (name, buttons)
        _close_all(page)

        _show_context_prompt(page, strings, "work")
        for button in page.evaluate(MEASURE_BUTTONS):
            _assert_label_fits(button, (name, "work@360"))
        _close_all(page)
    # the case is real: at this width at least one locale's label does not fit on one line
    assert wrapped >= 1

    # Narrower than the legacy 320px minimum: the dialog shrinks with the window and keeps its 16px margins.
    page.set_viewport_size({"width": 300, "height": 700})
    page.evaluate("() => { window.showConfirm('Restore the defaults?', 'Confirm'); }")
    _settle(page)
    box = page.evaluate("() => { const r = document.querySelector('.modal-dialog').getBoundingClientRect(); return [r.left, r.right, r.width]; }")
    assert box[0] >= 15.5 and box[1] <= 284.5 and round(box[2]) == 268, box
    _close_all(page)
    # ...and the autostart prompt keeps its own, narrower width there (its skin sets no minimum).
    _show_autostart_prompt(page, _locale("zh-CN"))
    box = page.evaluate("() => { const r = document.querySelector('.modal-dialog').getBoundingClientRect(); return [r.left, r.right, r.width]; }")
    assert box[0] >= 0 and box[1] <= 300 and round(box[2]) == 228, box
    _close_all(page)


@pytest.mark.frontend
def test_autostart_prompt_without_its_sticker_leaves_no_gap(page: Page) -> None:
    """If the sticker's picture cannot load, the sticker goes away and the card is centred on its own,
    with no empty band above it where the sticker would have been."""
    _mount(page, "/home_host", "light")
    page.route("**/static/assets/ui/yui-lean.png", lambda route: route.fulfill(status=404, body=b""))
    _show_autostart_prompt(page, _locale("en"))
    page.wait_for_function("() => !document.querySelector('.autostart-retention-peek')", timeout=5000)
    box = page.evaluate(
        """() => { const d = document.querySelector('.modal-dialog-autostart-retention'); const r = d.getBoundingClientRect();
            return { marginTop: getComputedStyle(d).marginTop, top: r.top, gap: window.innerHeight - r.bottom }; }"""
    )
    assert box["marginTop"] == "0px"
    assert box["top"] == pytest.approx(box["gap"], abs=1)
    _close_all(page)


@pytest.mark.frontend
def test_on_resolve_fires_at_the_click_before_the_lit_wait(page: Page) -> None:
    """Callers use onResolve to act inside the click or to record "answered"; waiting for the button to
    light only delays closing the dialog and settling the promise."""
    _mount(page, "/home_host", "light")
    result = page.evaluate(
        """() => new Promise((resolve) => {
            const seen = [];
            window.showConfirm('Restore the defaults?', 'Confirm', { onResolve: (value) => seen.push(value) })
                .then((value) => resolve({ value, atClick, waitingAtClick, seen }));
            const overlay = document.querySelector('.modal-overlay');
            overlay.querySelector('.modal-btn-primary').click();
            const atClick = seen.slice();
            const waitingAtClick = !overlay.style.animation.includes('fadeOut');
        })"""
    )
    assert result["atClick"] == [True]
    assert result["waitingAtClick"] is True
    assert result["seen"] == [True] and result["value"] is True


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

        # The autostart prompt's sticker sits on this look's own (2px) border the same way.
        _show_autostart_prompt(page, _locale("en"))
        page.wait_for_function(
            "() => { const art = document.querySelector('.autostart-retention-peek-art'); return !!art && art.complete; }",
            timeout=5000,
        )
        sticker = page.evaluate(
            """() => {
                const dialog = document.querySelector('.modal-dialog-autostart-retention');
                const r = (s) => dialog.querySelector(s).getBoundingClientRect();
                const d = dialog.getBoundingClientRect(), peek = r('.autostart-retention-peek'), art = r('.autostart-retention-peek-art');
                return { border: parseFloat(getComputedStyle(dialog).borderTopWidth), shown: d.top - peek.top,
                         frameBottom: peek.bottom - d.top, tucked: art.bottom - d.top };
            }"""
        )
        assert sticker["border"] == 2
        assert sticker["shown"] == pytest.approx(157, abs=0.5)
        assert sticker["frameBottom"] == pytest.approx(2, abs=0.5)
        assert sticker["tucked"] == pytest.approx(58, abs=0.5)
        _close_all(page)


LONG_MESSAGE = "\\n\\n".join(
    f"Paragraph {i}: turning this on sends the scene to the image service you set up, which may charge per picture."
    for i in range(12)
)

READ_LOW_WINDOW_DIALOG = """() => {
    const dialog = document.querySelector('.modal-dialog');
    const body = dialog.querySelector('.modal-body');
    const card = dialog.getBoundingClientRect();
    const title = dialog.querySelector('.modal-title').getBoundingClientRect();
    const reachable = [...dialog.querySelectorAll('.modal-btn')].map((button) => {
        const r = button.getBoundingClientRect();
        const hit = (y) => { const e = document.elementFromPoint(r.left + r.width / 2, y); return e === button || button.contains(e); };
        return r.bottom <= Math.min(card.bottom, window.innerHeight) && hit(r.top + 3) && hit(r.bottom - 3);
    });
    body.scrollTop = body.scrollHeight;
    return {
        reachable,
        titleShown: title.top >= card.top && title.bottom <= window.innerHeight,
        cardInWindow: card.top >= 0 && card.bottom <= window.innerHeight,
        bodyScrollsToEnd: body.scrollHeight > body.clientHeight && Math.abs(body.scrollTop + body.clientHeight - body.scrollHeight) <= 1,
    };
}"""


@pytest.mark.frontend
@pytest.mark.parametrize("path", ["/home_host", "/legacy_host"])
@pytest.mark.parametrize("size", [(911, 470), (360, 360)])
def test_long_dialogs_keep_their_buttons_in_a_low_window(page: Page, path: str, size: tuple[int, int]) -> None:
    """Only the message gives way: the title and the buttons stay in sight and clickable, the message scrolls."""
    _mount(page, path)
    page.set_viewport_size({"width": size[0], "height": size[1]})
    dialogs = {
        "confirm": f"window.showConfirm('{LONG_MESSAGE}', 'Pictures and music', {{ okText: 'Allow', cancelText: 'Not now' }})",
        "decision": f"window.showDecisionPrompt({{ title: 'This talk is getting long', message: '{LONG_MESSAGE}', buttons: ["
                    "{ value: 'a', text: 'Summarise and go on', variant: 'primary' },"
                    "{ value: 'b', text: 'Start a new talk', variant: 'secondary' },"
                    "{ value: 'c', text: 'Not now, keep talking', variant: 'secondary' }] })",
    }
    for kind, call in dialogs.items():
        page.evaluate(f"() => {{ {call}; }}")
        _settle(page)
        state = page.evaluate(READ_LOW_WINDOW_DIALOG)
        assert state["reachable"] and all(state["reachable"]), (kind, state)
        assert state["titleShown"] and state["cardInWindow"] and state["bodyScrollsToEnd"], (kind, state)
        _close_all(page)


@pytest.mark.frontend
def test_long_dialog_does_not_fill_a_tall_window(page: Page) -> None:
    """The cap is the window, but the message alone never takes more than 60% of it: a long dialog on a
    tall screen stays the size it was before low windows were handled."""
    _mount(page, "/home_host")
    page.evaluate(f"() => {{ window.showConfirm('{LONG_MESSAGE}'.repeat(3), 'Pictures and music'); }}")
    _settle(page)
    state = page.evaluate(
        """() => {
            const body = document.querySelector('.modal-body');
            const pad = getComputedStyle(body);
            const padding = pad.boxSizing === 'border-box' ? 0 : parseFloat(pad.paddingTop) + parseFloat(pad.paddingBottom);
            return { message: body.getBoundingClientRect().height - padding,
                     card: document.querySelector('.modal-dialog').getBoundingClientRect().height };
        }"""
    )
    assert state["message"] == pytest.approx(0.6 * 800, abs=1)
    assert state["card"] < 0.85 * 800
    _close_all(page)


@pytest.mark.frontend
def test_autostart_prompt_is_evenly_spaced_with_and_without_its_never_line(page: Page) -> None:
    """The first few times it asks there are only the two big buttons; the card closes up under them
    instead of keeping the room the "never" line would take."""
    _mount(page, "/home_host")
    measure = """() => {
        const box = (n) => n.getBoundingClientRect(); const dialog = box(document.querySelector('.modal-dialog'));
        const last = document.querySelector('.modal-btn-link') || document.querySelector('.modal-btn-primary');
        return { above: box(document.querySelector('.modal-title')).top - dialog.top, below: dialog.bottom - box(last).bottom, height: dialog.height };
    }"""
    _show_autostart_prompt(page, _locale("zh-CN"), never=False)
    two = page.evaluate(measure)
    assert two["below"] == pytest.approx(two["above"], abs=3)
    _close_all(page)
    _show_autostart_prompt(page, _locale("zh-CN"))
    three = page.evaluate(measure)
    # the line's own box has 6px of padding under its text
    assert three["below"] + 6 == pytest.approx(three["above"], abs=12)
    assert two["height"] < three["height"]
    _close_all(page)


@pytest.mark.frontend
@pytest.mark.parametrize("size", [(440, 400), (440, 480), (360, 600)])
@pytest.mark.parametrize("locale", ["zh-CN", "ru", "es"])
def test_autostart_prompt_drops_its_sticker_before_its_buttons_in_a_low_window(
    page: Page, locale: str, size: tuple[int, int]
) -> None:
    _mount(page, "/home_host")
    page.set_viewport_size({"width": size[0], "height": size[1]})
    _show_autostart_prompt(page, _locale(locale))
    state = page.evaluate(
        """() => {
            const dialog = document.querySelector('.modal-dialog-autostart-retention');
            const card = dialog.getBoundingClientRect();
            const body = dialog.querySelector('.modal-body');
            const reachable = [...dialog.querySelectorAll('.modal-btn')].map((button) => {
                button.scrollIntoView({ block: 'nearest' });
                const r = button.getBoundingClientRect();
                const e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                return e === button || button.contains(e);
            });
            return { reachable, sticker: getComputedStyle(dialog.querySelector('.autostart-retention-peek')).display,
                     inWindow: card.top >= 0 && card.bottom <= window.innerHeight, message: body.clientHeight === body.scrollHeight };
        }"""
    )
    assert state == {"reachable": [True, True, True], "sticker": "none", "inWindow": True, "message": True}
    _close_all(page)


@pytest.mark.frontend
@pytest.mark.parametrize("size", [(1280, 461), (761, 461), (760, 641), (360, 641), (359, 711), (300, 711)])
def test_autostart_prompt_fits_under_its_sticker_just_above_the_give_way_lines(page: Page, size: tuple[int, int]) -> None:
    """The heights where the sticker gives way were measured from the tallest card among the eight languages.
    One pixel above them the sticker still shows, and the card has to fit: longer copy moves the lines."""
    _mount(page, "/home_host")
    page.set_viewport_size({"width": size[0], "height": size[1]})
    for name in sorted(path.stem for path in (ROOT / "static/locales").glob("*.json")):
        page.evaluate("(lang) => { document.documentElement.lang = lang; }", name)
        _show_autostart_prompt(page, _locale(name))
        state = page.evaluate(
            """() => {
                const dialog = document.querySelector('.modal-dialog-autostart-retention');
                const card = dialog.getBoundingClientRect(); const peek = dialog.querySelector('.autostart-retention-peek');
                const last = dialog.querySelector('.modal-btn-link').getBoundingClientRect();
                return { sticker: getComputedStyle(peek).display !== 'none' && peek.getBoundingClientRect().top >= 0,
                         inWindow: card.bottom <= window.innerHeight, lastInCard: last.bottom <= card.bottom };
            }"""
        )
        assert state == {"sticker": True, "inWindow": True, "lastInCard": True}, (name, size)
        _close_all(page)


@pytest.mark.frontend
def test_hidden_still_hides_library_buttons(page: Page) -> None:
    """The library gives buttons a display of their own; ``hidden`` has to win over it.

    Uses the real retake button: an uploaded picture has nothing to retake, and the
    cropper says so by setting ``hidden``.
    """
    markup = (ROOT / "templates/index.html").read_text(encoding="utf-8")
    retake = re.search(r'<button[^>]*id="avatar-cropper-retake"[^>]*>', markup).group(0)
    assert "nk-btn" in retake
    page.set_content(f"{retake}retake</button><button class='nk-iconbtn'>x</button>")
    for sheet in ("neko-ui.css", "chat-media-popups.css"):
        page.add_style_tag(path=str(ROOT / "static/css" / sheet))
    shown = "() => [...document.querySelectorAll('button')].map((b) => b.checkVisibility())"
    page.evaluate("() => document.querySelectorAll('button').forEach((b) => { b.hidden = false; })")
    assert page.evaluate(shown) == [True, True]
    page.evaluate("() => document.querySelectorAll('button').forEach((b) => { b.hidden = true; })")
    assert page.evaluate(shown) == [False, False]


@pytest.mark.frontend
def test_popup_close_falls_back_to_one_cross(page: Page) -> None:
    """An icon placeholder nobody filled gets a cross; a button that already shows one does not get a second."""
    buttons = "".join(
        f"<button class='nk-popup__close'>{inner}</button>"
        for inner in ("<svg class='nk-icon' data-nk-icon='x'></svg>", "×", "<svg class='nk-icon'><path d='M0 0h9'/></svg>")
    )
    page.set_content(buttons)
    page.add_style_tag(path=str(ROOT / "static/css/neko-ui.css"))
    crosses = page.evaluate(
        "() => [...document.querySelectorAll('button')].map((b) => getComputedStyle(b, '::before').content)"
    )
    assert crosses == ['"×"', "none", "none"]
