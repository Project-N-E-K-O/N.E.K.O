"""Stellar Window (Qingchuang & Xinghui + Anti-Flat) contract tests for /visit_persona.

Zero-backend Playwright tests mounting real templates/visit_persona.html and static assets
with mocked API responses. Verifies:
  1. Standalone shell independence (no character_card_manager.css / dark-mode.css dependency)
  2. Qingchuang (light), Xinghui (dark), and Blackgold three-state theme fidelity
  3. Typography within the 7-step scale (12/13/15/17/22/30/42px), allowed fonts, maxWeight <= 500
  4. Zero off-theme colors across visible elements and pseudo-elements
  5. Anti-flat geometry, button hierarchy, editing flow, and narrow viewport layout
"""

from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from urllib.parse import urlparse

import jinja2
import pytest
from playwright.sync_api import Page

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(str(ROOT / "templates")),
    autoescape=jinja2.select_autoescape(["html"]),
)

MOCK_VISIT_PERSONA = {
    "state": "ready",
    "reviewed": True,
    "edited": False,
    "card_changed": False,
    "sections_outdated": False,
    "scan_complete": True,
    "persona_version": "v1-stellar-test",
    "text": "我是{LANLAN_NAME}，喜欢晴天窗边的微风与热茶。平时说话轻快温和，遇到新朋友会先认真打招呼，也很乐意聊聊最近发现的小趣事。",
}


def _fulfill_static(route, path: str) -> bool:
    if not path.startswith("/static/"):
        return False
    rel = path.removeprefix("/static/")
    file_path = (ROOT / "static" / rel).resolve()
    static_root = (ROOT / "static").resolve()
    if static_root not in file_path.parents and file_path != static_root:
        route.fulfill(status=403, body="forbidden")
        return True
    if not file_path.is_file():
        route.fulfill(status=404, body="not found")
        return True
    mime, _ = mimetypes.guess_type(str(file_path))
    if file_path.suffix == ".js":
        mime = "application/javascript; charset=utf-8"
    elif file_path.suffix == ".css":
        mime = "text/css; charset=utf-8"
    elif file_path.suffix == ".json":
        mime = "application/json; charset=utf-8"
    route.fulfill(status=200, content_type=mime or "application/octet-stream", body=file_path.read_bytes())
    return True


def _mount_visit_persona(
    page: Page,
    *,
    theme: str = "light",
    viewport: tuple[int, int] = (820, 720),
    query: str = "catgirl=%E5%B0%8F%E8%91%B5&request_id=req-stellar&require_confirm=1",
    persona_payload: dict | None = None,
) -> None:
    html = TEMPLATES.get_template("visit_persona.html").render(static_asset_version="stellar-test")
    payload_data = persona_payload or MOCK_VISIT_PERSONA

    def route_handler(route):
        url = urlparse(route.request.url)
        path = url.path
        if path == "/visit_persona":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if _fulfill_static(route, path):
            return
        if path == "/api/visit/persona" or path.startswith("/api/visit/persona/"):
            if route.request.method == "PUT":
                route.fulfill(
                    status=200,
                    content_type="application/json; charset=utf-8",
                    body=json.dumps({**payload_data, "reviewed": True}, ensure_ascii=False),
                )
                return
            route.fulfill(
                status=200,
                content_type="application/json; charset=utf-8",
                body=json.dumps(payload_data, ensure_ascii=False),
            )
            return
        if url.hostname and url.hostname != "neko.test":
            route.abort()
            return
        route.fulfill(
            status=200,
            content_type="application/json; charset=utf-8",
            body=json.dumps({"success": True, "ok": True}),
        )

    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    page.add_init_script(
        f"""
        localStorage.setItem('neko-dark-mode', {json.dumps('true' if theme == 'dark' else 'false')});
        localStorage.setItem('i18nextLng', 'zh-CN');
        """
    )
    page.route("**/*", route_handler)
    page.goto(f"http://neko.test/visit_persona?{query}", wait_until="domcontentloaded")
    page.wait_for_function("() => !window.i18next || window.i18next.isInitialized", timeout=10000)
    page.wait_for_selector(".visit-persona-editor:not([disabled])", timeout=10000)
    if theme == "dark":
        page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
        page.wait_for_function("() => document.documentElement.getAttribute('data-theme') === 'dark'", timeout=5000)
    else:
        page.evaluate("() => document.documentElement.removeAttribute('data-theme')")
        page.wait_for_function("() => !document.documentElement.hasAttribute('data-theme')", timeout=5000)
    # Wait for entrance animations/transitions to settle before reading computed styles.
    page.evaluate(
        "() => Promise.all(document.getAnimations().filter((a) => a.effect?.getTiming().iterations !== Infinity).map((a) => a.finished.catch(() => {})))"
    )


def _audit_typography_and_theme(page: Page, *, theme: str, title_selector: str) -> dict:
    return page.evaluate(
        r"""([isDark, titleSel]) => {
            const root = getComputedStyle(document.documentElement);
            const first = (v) => String(v).split(',')[0].trim().replace(/["']/g, '');
            const allowedFonts = [
                '--nk-font',
                '--nk-font-display',
                '--nk-font-num',
                '--nk-font-mono',
                '--nk-font-voice-hand',
                '--nk-font-voice-round',
            ].map((name) => first(root.getPropertyValue(name))).filter(Boolean);
            const allowedSizes = [12, 13, 15, 17, 22, 30, 42];
            const parseColors = (text) => {
                const str = String(text);
                const out = [];
                for (const raw of (str.match(/rgba?\([^)]*\)/g) || [])) {
                    const p = raw.replace(/rgba?\(|\)/g, '').replace(/\//g, ' ').split(/[\s,]+/).filter(Boolean).map(Number);
                    out.push({ r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1, raw });
                }
                for (const raw of (str.match(/color\(\s*srgb\s+[^)]*\)/g) || [])) {
                    const p = raw.replace(/color\(\s*srgb\s+|\)/g, '').replace(/\//g, ' ').split(/[\s,]+/).filter(Boolean).map(Number);
                    out.push({ r: p[0] * 255, g: p[1] * 255, b: p[2] * 255, a: p.length > 3 ? p[3] : 1, raw });
                }
                return out;
            };
            const isOffTheme = (c) => {
                if (!(c.a >= 0.15)) return false;
                const r = c.r / 255, g = c.g / 255, b = c.b / 255;
                const max = Math.max(r, g, b), min = Math.min(r, g, b), l = (max + min) / 2, d = max - min;
                if (d < 0.08) return false;
                const s = d / (1 - Math.abs(2 * l - 1));
                let h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
                h = (h * 60 + 360) % 360;
                if (!isDark) return h >= 30 && h <= 58 && s >= 0.45 && l >= 0.35 && l <= 0.92;
                return h >= 183 && h <= 215 && s >= 0.4 && l >= 0.3 && l <= 0.92;
            };
            // Only the 3px semantic left-stripe pseudo-element on explicit warning notices may carry --nk-warn in Qingchuang day theme.
            const dayGoldExempt = (key, prop) => (
                prop === 'bg'
                && key.endsWith('::before')
                && key.includes('is-warning')
            );

            const bodyFont = first(getComputedStyle(document.body).fontFamily);
            const titleNode = document.querySelector(titleSel);
            const titleFont = titleNode ? first(getComputedStyle(titleNode).fontFamily) : null;
            const fontIssues = [];
            const colorIssues = [];
            let maxWeight = 0;

            for (const node of [document.body, ...Array.from(document.body.querySelectorAll('*'))]) {
                if (node.tagName === 'SCRIPT' || node.tagName === 'STYLE' || node.tagName === 'LINK' || node.tagName === 'IMG' || node.tagName === 'CANVAS') continue;
                const rect = node.getBoundingClientRect();
                if (rect.width < 1 || rect.height < 1) continue;
                const cs = getComputedStyle(node);
                if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;

                const ownText = Array.from(node.childNodes)
                    .filter((n) => n.nodeType === 3)
                    .map((n) => n.textContent)
                    .join('')
                    .trim();
                if (ownText && !/^[^\p{L}\p{N}]+$/u.test(ownText) && !(node instanceof SVGElement)) {
                    const family = first(cs.fontFamily);
                    const size = Math.round(parseFloat(cs.fontSize) * 10) / 10;
                    const weight = Number(cs.fontWeight);
                    if (weight > maxWeight) maxWeight = weight;
                    const issues = [];
                    if (!allowedFonts.includes(family)) issues.push(`font=${family}`);
                    if (!allowedSizes.includes(size)) issues.push(`size=${size}px`);
                    if (weight > 500) issues.push(`weight=${weight}`);
                    if (issues.length) {
                        fontIssues.push(`${node.tagName.toLowerCase()}.${String(node.className || '').trim()}: ${issues.join(', ')} (${ownText.slice(0, 14)})`);
                    }
                }

                for (const pseudo of ['', '::before', '::after']) {
                    const pcs = getComputedStyle(node, pseudo || null);
                    if (pcs.display === 'none' || pcs.visibility === 'hidden' || Number(pcs.opacity) === 0) continue;
                    if (pseudo && (pcs.content === 'none' || pcs.content === 'normal')) continue;
                    const cls = (typeof node.className === 'string' ? node.className : (node.className && node.className.baseVal) || '')
                        .split(/\s+/).filter(Boolean).slice(0, 2).join('.');
                    const key = `${node.tagName.toLowerCase()}${node.id ? '#' + node.id : ''}${cls ? '.' + cls : ''}${pseudo}`;
                    const check = (prop, value) => {
                        for (const c of parseColors(value)) {
                            if (!isOffTheme(c)) continue;
                            if (!isDark && dayGoldExempt(key, prop)) continue;
                            colorIssues.push(`${key} ${prop}=${c.raw}`);
                        }
                    };
                    check('bg', pcs.backgroundColor);
                    check('bgImg', pcs.backgroundImage);
                    check('shadow', pcs.boxShadow);
                    for (const side of ['Top', 'Right', 'Bottom', 'Left']) {
                        if (parseFloat(pcs['border' + side + 'Width']) > 0 && pcs['border' + side + 'Style'] !== 'none') {
                            check('border' + side, pcs['border' + side + 'Color']);
                        }
                    }
                    if (pcs.outlineStyle !== 'none' && parseFloat(pcs.outlineWidth) > 0) {
                        check('outline', pcs.outlineColor);
                    }
                    if (node instanceof SVGElement) {
                        if (pcs.stroke !== 'none') check('stroke', pcs.stroke);
                        if (pcs.fill !== 'none') check('fill', pcs.fill);
                    }
                    if (ownText || (pseudo && pcs.content && pcs.content !== '""')) {
                        check('color', pcs.color);
                    }
                }
            }

            return {
                bodyFontMatches: bodyFont === first(root.getPropertyValue('--nk-font')),
                titleFontMatches: titleFont === first(root.getPropertyValue('--nk-font-display')),
                maxWeight,
                fontIssues,
                colorIssues,
            };
        }""",
        [theme == "dark", title_selector],
    )


@pytest.mark.frontend_contract
def test_visit_persona_template_is_independent_of_character_card_manager_css():
    html = (ROOT / "templates/visit_persona.html").read_text(encoding="utf-8")
    assert "character_card_manager.css" not in html
    assert "dark-mode.css" not in html
    assert "/static/css/neko-ui.css" in html
    assert "/static/css/neko-page.css" in html
    assert "/static/css/visit_persona_window.css" in html
    assert "/static/neko-ui.js" in html


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_visit_persona_stellar_tokens_and_typography(page: Page, theme: str):
    _mount_visit_persona(page, theme=theme)
    assert page.evaluate("() => document.body.classList.contains('nk') && document.body.classList.contains('nk-standalone-page')")
    audit = _audit_typography_and_theme(page, theme=theme, title_selector=".nk-page-header__title")
    assert audit["bodyFontMatches"], audit
    assert audit["titleFontMatches"], audit
    assert audit["maxWeight"] <= 500, audit
    assert not audit["fontIssues"], audit["fontIssues"]
    assert not audit["colorIssues"], audit["colorIssues"]


@pytest.mark.frontend
def test_visit_persona_switches_cleanly_to_blackgold_palette(page: Page):
    _mount_visit_persona(page, theme="dark")
    xinghui_tokens = page.evaluate(
        "() => ({ sky: getComputedStyle(document.documentElement).getPropertyValue('--nk-sky-a').trim(), lit: getComputedStyle(document.documentElement).getPropertyValue('--nk-lit-a').trim() })"
    )
    page.evaluate("() => window.nekoTheme.palettes.set('blackgold')")
    page.wait_for_function(
        "(prevSky) => document.documentElement.getAttribute('data-nk-palette') === 'blackgold' && getComputedStyle(document.documentElement).getPropertyValue('--nk-sky-a').trim() !== prevSky",
        arg=xinghui_tokens["sky"],
        timeout=5000,
    )
    blackgold_tokens = page.evaluate(
        "() => ({ sky: getComputedStyle(document.documentElement).getPropertyValue('--nk-sky-a').trim(), lit: getComputedStyle(document.documentElement).getPropertyValue('--nk-lit-a').trim(), palette: document.documentElement.getAttribute('data-nk-palette') })"
    )
    assert blackgold_tokens["palette"] == "blackgold"
    assert blackgold_tokens["sky"] != xinghui_tokens["sky"]

    audit = _audit_typography_and_theme(page, theme="dark", title_selector=".nk-page-header__title")
    assert audit["maxWeight"] <= 500, audit
    assert not audit["fontIssues"], audit["fontIssues"]
    assert not audit["colorIssues"], audit["colorIssues"]


@pytest.mark.frontend
def test_visit_persona_anti_flat_geometry_and_editing_flow(page: Page):
    _mount_visit_persona(page, theme="light", viewport=(820, 720))

    geom = page.evaluate(
        """() => {
            const doc = document.querySelector('.visit-persona-document').getBoundingClientRect();
            const editor = document.querySelector('.visit-persona-editor');
            const editorRect = editor.getBoundingClientRect();
            const editorCs = getComputedStyle(editor);
            const actions = document.querySelector('.visit-persona-actions').getBoundingClientRect();
            const primary = document.querySelector('.visit-persona-actions .nk-btn--primary');
            const secondary = document.querySelector('.visit-persona-actions .nk-btn--secondary');
            const root = document.querySelector('#visit-persona-window-root');
            return {
                docWidth: doc.width,
                editorTop: editorRect.top,
                editorHeight: editorRect.height,
                editorMinHeight: editorCs.minHeight,
                editorMaxHeight: editorCs.maxHeight,
                editorOverflowY: editorCs.overflowY,
                editorValue: editor.value,
                hasTextareaClass: editor.classList.contains('nk-textarea'),
                actionsSticky: getComputedStyle(document.querySelector('.visit-persona-actions')).position,
                hasPrimary: Boolean(primary),
                hasSecondary: Boolean(secondary),
                primaryLabel: primary ? primary.textContent.trim() : '',
                rootOverflowX: root.scrollWidth > root.clientWidth + 1,
                actionsBottom: actions.bottom,
            };
        }"""
    )
    assert geom["docWidth"] <= 720
    assert geom["editorTop"] < 340
    assert geom["editorMinHeight"] == "260px"
    assert geom["editorMaxHeight"] == "none"
    assert geom["editorOverflowY"] == "hidden"
    assert geom["editorHeight"] >= 260
    assert "小葵" in geom["editorValue"] and "{LANLAN_NAME}" not in geom["editorValue"]
    assert geom["hasTextareaClass"] is True
    assert geom["actionsSticky"] == "sticky"
    assert geom["hasPrimary"] is True
    assert geom["hasSecondary"] is True
    assert geom["rootOverflowX"] is False

    # Disabled standalone editor retains wait cursor and 0.68 opacity (not overridden by neko-ui.css).
    disabled_style = page.evaluate(
        """() => {
            const editor = document.querySelector('.visit-persona-editor');
            editor.disabled = true;
            const cs = getComputedStyle(editor);
            const res = { cursor: cs.cursor, opacity: Number.parseFloat(cs.opacity) };
            editor.disabled = false;
            return res;
        }"""
    )
    assert disabled_style["cursor"] == "wait"
    assert disabled_style["opacity"] == pytest.approx(0.68, abs=0.02)

    # Long text grows editor height beyond 38vh without an inner scrollbar, and switches primary action to Save & Confirm.
    long_text = "\n".join(
        f"第 {i} 段：我是小葵，晴天时最爱泡一杯茉莉花茶，遇到新朋友也会热情打招呼并分享日常趣事。"
        for i in range(1, 20)
    )
    page.fill(".visit-persona-editor", long_text)
    save_btn = page.locator("[data-visit-persona-button='save']")
    save_btn.wait_for(state="visible", timeout=5000)
    assert "nk-btn--primary" in (save_btn.get_attribute("class") or "")
    grown = page.evaluate(
        """() => {
            const editor = document.querySelector('.visit-persona-editor');
            return {
                height: editor.getBoundingClientRect().height,
                clientHeight: editor.clientHeight,
                scrollHeight: editor.scrollHeight,
            };
        }"""
    )
    assert grown["height"] > 400, grown
    assert grown["clientHeight"] >= grown["scrollHeight"] - 2, grown

    # Narrow viewports keep title bar, window controls, document, and actions within window bounds.
    for width in (540, 420):
        page.set_viewport_size({"width": width, "height": 680})
        page.wait_for_function("(w) => window.innerWidth === w", arg=width, timeout=5000)
        bounds = page.evaluate(
            """() => {
                const w = window.innerWidth;
                const root = document.querySelector('#visit-persona-window-root');
                const selectors = [
                    '.page-title-bar',
                    '.neko-window-controls',
                    '.visit-persona-document',
                    '.visit-persona-actions',
                ];
                const overflowEls = selectors.filter((sel) => {
                    const el = document.querySelector(sel);
                    return el && el.getBoundingClientRect().right > w + 1;
                });
                return {
                    rootOverflowX: root.scrollWidth > root.clientWidth + 1,
                    overflowEls,
                };
            }"""
        )
        assert bounds == {"rootOverflowX": False, "overflowEls": []}, (width, bounds)
