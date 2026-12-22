"""Stellar Window (Qingchuang / Xinghui / Blackgold) contract tests for /card_maker.

Zero-backend Playwright tests using Jinja2 template rendering + page.route()
interception so the suite runs fast and deterministically without booting
main_server.
"""

from __future__ import annotations

import json
import mimetypes
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import jinja2
import pytest
from playwright.sync_api import Page, expect

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader([str(ROOT / "templates"), str(ROOT)]),
    autoescape=jinja2.select_autoescape(["html"]),
)

BASE_ORIGIN = "http://127.0.0.1:48911"

MOCK_CHARACTERS = {
    "当前猫娘": "小葵",
    "猫娘": {
        "小葵": {
            "model_type": "live2d",
            "live2d": "mao_pro",
            "description": "晴窗工作台测试角色",
        }
    },
}

MOCK_PAGE_CONFIG = {
    "lanlan_name": "小葵",
    "model_type": "live2d",
    "live2d": "mao_pro",
    "live2d_path": "",
    "model_path": "",
}


def _serve_static(route, path: str) -> None:
    rel = path.lstrip("/")
    file_path = ROOT / rel
    if not file_path.is_file():
        route.fulfill(status=404, body="not found")
        return
    mime, _ = mimetypes.guess_type(str(file_path))
    route.fulfill(
        status=200,
        body=file_path.read_bytes(),
        content_type=mime or "application/octet-stream",
    )


def _render_card_maker(query: dict[str, list[str]]) -> str:
    mode = (query.get("mode") or [""])[0]
    tpl = TEMPLATES.get_template("card_maker.html")
    return tpl.render(
        static_asset_version="stellar-test",
        vrm_defaults={},
        request=SimpleNamespace(query_params={"mode": mode} if mode else {}),
    )


def _apply_theme(page: Page, *, theme: str) -> None:
    if theme == "dark":
        page.evaluate(
            """() => {
                if (window.nekoTheme && typeof window.nekoTheme.setDarkMode === 'function') {
                    window.nekoTheme.setDarkMode(true, { animate: false });
                } else {
                    document.documentElement.setAttribute('data-theme', 'dark');
                }
            }"""
        )
        page.wait_for_function(
            "() => document.documentElement.getAttribute('data-theme') === 'dark'",
            timeout=5000,
        )
    else:
        page.evaluate(
            """() => {
                if (window.nekoTheme && typeof window.nekoTheme.setDarkMode === 'function') {
                    window.nekoTheme.setDarkMode(false, { animate: false });
                } else {
                    document.documentElement.removeAttribute('data-theme');
                }
            }"""
        )
        page.wait_for_function(
            "() => document.documentElement.getAttribute('data-theme') !== 'dark'",
            timeout=5000,
        )
    # Wait for CSS theme transitions to finish before auditing computed colors.
    page.evaluate(
        "() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
    )
    page.wait_for_function(
        "() => document.getAnimations().filter((a) => (typeof CSSTransition !== 'undefined' ? a instanceof CSSTransition : true) && a.playState === 'running').length === 0",
        timeout=5000,
    )


def _mount_card_maker(
    page: Page,
    *,
    theme: str = "light",
    embed: bool = False,
    viewport: dict[str, int] | None = None,
) -> None:
    page.set_viewport_size(viewport or {"width": 1280, "height": 820})

    def handle(route):
        parsed = urlparse(route.request.url)
        path = parsed.path
        query = parse_qs(parsed.query)
        if path == "/card_maker":
            route.fulfill(
                status=200,
                body=_render_card_maker(query),
                content_type="text/html; charset=utf-8",
            )
            return
        if path.startswith("/static/"):
            # Skip heavy Live2D/Three/VRM/MMD runtimes in headless mock so boot is instant & deterministic.
            if any(
                seg in path
                for seg in ("/static/libs/", "/static/live2d", "/static/vrm", "/static/mmd", "/static/avatar/")
            ):
                if path.endswith(".js") and path != "/static/avatar/avatar-ui-icons.js":
                    route.fulfill(
                        status=200,
                        body="/* mocked runtime */\n",
                        content_type="application/javascript",
                    )
                    return
            _serve_static(route, path)
            return
        if path == "/api/characters":
            route.fulfill(status=200, body=json.dumps(MOCK_CHARACTERS), content_type="application/json")
            return
        if path == "/api/config/page_config":
            route.fulfill(status=200, body=json.dumps(MOCK_PAGE_CONFIG), content_type="application/json")
            return
        if path.startswith("/api/"):
            route.fulfill(status=200, body=json.dumps({"ok": True, "models": []}), content_type="application/json")
            return
        route.abort()

    page.unroute("**/*")
    page.route("**/*", handle)
    url = f"{BASE_ORIGIN}/card_maker?mode=embed" if embed else f"{BASE_ORIGIN}/card_maker"
    page.goto(url, wait_until="load")
    page.wait_for_selector("#card-portrait-canvas", state="attached")
    if not embed:
        # Dismiss loading spinner if mocked 3D runtime left it active so interactive stage is audited cleanly.
        page.evaluate(
            """() => {
                const overlay = document.getElementById('model-loading-overlay');
                if (overlay) overlay.classList.add('hidden');
            }"""
        )
        _apply_theme(page, theme=theme)


def _audit_typography_and_theme(page: Page, *, theme: str, title_selector: str) -> dict:
    return page.evaluate(
        """([isDark, titleSel]) => {
            const root = getComputedStyle(document.documentElement);
            const first = (v) => String(v).split(',')[0].trim().replace(/["']/g, '');
            const allowedFonts = [
                '--nk-font',
                '--nk-font-display',
                '--nk-font-num',
                '--nk-font-mono',
            ].map((name) => first(root.getPropertyValue(name))).filter(Boolean);
            const allowedSizes = [12, 13, 15, 17, 22, 30, 42];
            const parseColors = (text) => {
                const str = String(text);
                const out = [];
                for (const raw of (str.match(/rgba?\\([^)]*\\)/g) || [])) {
                    const p = raw.replace(/rgba?\\(|\\)/g, '').replace(/\\//g, ' ').split(/[\\s,]+/).filter(Boolean).map(Number);
                    out.push({ r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1, raw });
                }
                for (const raw of (str.match(/color\\(\\s*srgb\\s+[^)]*\\)/g) || [])) {
                    const p = raw.replace(/color\\(\\s*srgb\\s+|\\)/g, '').replace(/\\//g, ' ').split(/[\\s,]+/).filter(Boolean).map(Number);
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
            const dayGoldExempt = (key) => [
                'warn', 'danger', 'star', 'notice',
                'is-selected::after', 'nk-btn--primary::after',
            ].some((word) => key.includes(word));

            const bodyFont = first(getComputedStyle(document.body).fontFamily);
            const titleNode = document.querySelector(titleSel);
            const titleFont = titleNode ? first(getComputedStyle(titleNode).fontFamily) : null;
            const fontIssues = [];
            const colorIssues = [];
            let maxWeight = 0;

            for (const node of [document.body, ...Array.from(document.body.querySelectorAll('*'))]) {
                if (['SCRIPT', 'STYLE', 'LINK', 'IMG', 'CANVAS', 'TEMPLATE', 'OPTION'].includes(node.tagName)) continue;
                const rect = node.getBoundingClientRect();
                if (rect.width < 1 || rect.height < 1) continue;
                const cs = getComputedStyle(node);
                if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;

                const ownText = Array.from(node.childNodes)
                    .filter((n) => n.nodeType === 3)
                    .map((n) => n.textContent)
                    .join('')
                    .trim();
                if (ownText && !/^[^\\p{L}\\p{N}]+$/u.test(ownText) && !(node instanceof SVGElement)) {
                    const family = first(cs.fontFamily);
                    const nodeAllowedFonts = [
                        ...allowedFonts,
                        ...[
                            '--nk-font',
                            '--nk-font-display',
                            '--nk-font-num',
                            '--nk-font-mono',
                        ].map((name) => first(cs.getPropertyValue(name))).filter(Boolean),
                    ];
                    const size = Math.round(parseFloat(cs.fontSize) * 10) / 10;
                    const weight = Number(cs.fontWeight);
                    if (weight > maxWeight) maxWeight = weight;
                    const issues = [];
                    if (!nodeAllowedFonts.includes(family)) issues.push(`font=${family}`);
                    if (!allowedSizes.includes(size)) issues.push(`size=${size}px`);
                    if (weight > 500) issues.push(`weight=${weight}`);
                    if (issues.length) {
                        fontIssues.push(`${node.tagName.toLowerCase()}.${String(node.className || '').trim()}: ${issues.join(', ')} (${ownText.slice(0, 12)})`);
                    }
                }

                for (const pseudo of ['', '::before', '::after']) {
                    const pcs = getComputedStyle(node, pseudo || null);
                    if (pcs.display === 'none' || pcs.visibility === 'hidden' || Number(pcs.opacity) === 0) continue;
                    if (pseudo && (pcs.content === 'none' || pcs.content === 'normal')) continue;
                    const cls = (typeof node.className === 'string' ? node.className : (node.className && node.className.baseVal) || '')
                        .split(/\\s+/).filter(Boolean).slice(0, 2).join('.');
                    const key = `${node.tagName.toLowerCase()}${node.id ? '#' + node.id : ''}${cls ? '.' + cls : ''}${pseudo}`;
                    const check = (prop, value) => {
                        for (const c of parseColors(value)) {
                            if (!isOffTheme(c)) continue;
                            if (!isDark && dayGoldExempt(key)) continue;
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


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_card_maker_follows_stellar_typography_and_theme(
    page: Page,
    theme: str,
) -> None:
    _mount_card_maker(page, theme=theme)

    result = _audit_typography_and_theme(
        page,
        theme=theme,
        title_selector=".nk-page-header__title",
    )
    assert result["bodyFontMatches"] is True, result
    assert result["titleFontMatches"] is True, result
    assert result["maxWeight"] <= 500, result
    assert result["fontIssues"] == [], result["fontIssues"]
    assert result["colorIssues"] == [], result["colorIssues"]


@pytest.mark.frontend
def test_card_maker_responds_to_blackgold_palette(page: Page) -> None:
    _mount_card_maker(page, theme="dark")

    xinghui = page.evaluate(
        """() => {
            const root = getComputedStyle(document.documentElement);
            return {
                skyA: root.getPropertyValue('--nk-sky-a').trim(),
                palette: document.documentElement.getAttribute('data-nk-palette'),
            };
        }"""
    )
    page.evaluate("() => window.nekoTheme.palettes.set('blackgold')")
    page.wait_for_function(
        "(prevSkyA) => document.documentElement.getAttribute('data-nk-palette') === 'blackgold' && getComputedStyle(document.documentElement).getPropertyValue('--nk-sky-a').trim() !== prevSkyA",
        arg=xinghui["skyA"],
        timeout=5000,
    )
    blackgold = page.evaluate(
        """() => {
            const root = getComputedStyle(document.documentElement);
            return {
                skyA: root.getPropertyValue('--nk-sky-a').trim(),
                theme: document.documentElement.getAttribute('data-theme'),
                palette: document.documentElement.getAttribute('data-nk-palette'),
            };
        }"""
    )
    assert blackgold["theme"] == "dark"
    assert blackgold["palette"] == "blackgold"
    assert blackgold["skyA"] != xinghui["skyA"]


@pytest.mark.frontend
@pytest.mark.parametrize("width,height", [(1280, 820), (960, 720)])
def test_card_maker_dual_column_workbench_and_interactions(page: Page, width: int, height: int) -> None:
    _mount_card_maker(page, theme="light", viewport={"width": width, "height": height})

    layout = page.evaluate(
        """() => {
            const stage = document.getElementById('card-edit-area').getBoundingClientRect();
            const panel = document.getElementById('control-panel').getBoundingClientRect();
            const canvas = document.getElementById('card-portrait-canvas').getBoundingClientRect();
            const controls = document.querySelector('.neko-window-controls').getBoundingClientRect();
            const primaryBtns = Array.from(document.querySelectorAll('.nk-btn--primary')).filter((el) => {
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0 && getComputedStyle(el).display !== 'none';
            });
            return {
                sideBySide: stage.right <= panel.left + 2 && Math.abs(stage.top - panel.top) < 20,
                canvasAboveFold: canvas.width > 120 && canvas.height > 160 && canvas.bottom <= window.innerHeight,
                panelFitsWidth: panel.right <= window.innerWidth + 1,
                controlsFitWidth: controls.right <= window.innerWidth + 1,
                primaryIds: primaryBtns.map((el) => el.id),
                noHScroll: document.documentElement.scrollWidth <= window.innerWidth + 1,
            };
        }"""
    )
    assert layout["sideBySide"] is True, layout
    assert layout["canvasAboveFold"] is True, layout
    assert layout["panelFitsWidth"] is True, layout
    assert layout["controlsFitWidth"] is True, layout
    assert layout["primaryIds"] == ["export-full-btn"], layout
    assert layout["noHScroll"] is True, layout

    # Unified single-panel workshop: no #panel-tabs splitter; sticker gallery is immediately visible.
    assert page.locator("#panel-tabs").count() == 0
    expect(page.locator("#decor-tab")).to_be_visible()
    expect(page.locator("#sticker-grid")).to_be_visible()
    expect(page.locator(".card-stage-toolbar #reset-composition-btn")).to_be_visible()
    expect(page.locator(".card-stage-toolbar #refresh-preview-btn")).to_be_visible()
    expect(page.locator("#clear-stickers-btn")).to_have_class(re.compile(r"\bnk-btn--danger\b"))

    # Precision composition sliders start neatly folded with live summary pill, and expand cleanly.
    disclosure = page.locator("#composition-disclosure")
    expect(disclosure).to_be_visible()
    assert disclosure.evaluate("el => el.open") is False
    expect(page.locator("#composition-summary-pill")).to_have_text("100% · 0°")

    disclosure.locator("summary").click()
    assert disclosure.evaluate("el => el.open") is True
    expect(page.locator("#portrait-scale")).to_be_visible()
    page.evaluate(
        """() => {
            const scale = document.getElementById('portrait-scale');
            scale.value = '135';
            scale.dispatchEvent(new Event('input', { bubbles: true }));
        }"""
    )
    expect(page.locator("#composition-summary-pill")).to_have_text("135% · 0°")


@pytest.mark.frontend
def test_card_maker_embed_mode_stays_transparent_and_chromeless(page: Page) -> None:
    _mount_card_maker(page, embed=True, viewport={"width": 640, "height": 840})
    embed = page.evaluate(
        """() => {
            const htmlCs = getComputedStyle(document.documentElement);
            const bodyCs = getComputedStyle(document.body);
            const titleBar = document.querySelector('.page-title-bar');
            const panel = document.getElementById('control-panel');
            const vp = document.getElementById('model-viewport').getBoundingClientRect();
            return {
                hasEmbedClass: document.documentElement.classList.contains('card-maker-embed'),
                noStandaloneClass: !document.body.classList.contains('nk-standalone-page'),
                htmlBg: htmlCs.backgroundColor,
                bodyBg: bodyCs.backgroundColor,
                titleHidden: getComputedStyle(titleBar).display === 'none',
                panelHidden: getComputedStyle(panel).display === 'none',
                vpFull: vp.width >= window.innerWidth - 1 && vp.height >= window.innerHeight - 1,
            };
        }"""
    )
    assert embed["hasEmbedClass"] is True, embed
    assert embed["noStandaloneClass"] is True, embed
    assert embed["htmlBg"] == "rgba(0, 0, 0, 0)", embed
    assert embed["bodyBg"] == "rgba(0, 0, 0, 0)", embed
    assert embed["titleHidden"] is True, embed
    assert embed["panelHidden"] is True, embed
    assert embed["vpFull"] is True, embed


@pytest.mark.frontend
def test_card_maker_forbids_panel_backdrop_filter_black_scrims_and_keeps_header_geometry(page: Page) -> None:
    """Enforce Stellar glass, scrim, and unified neko-page header contracts for /card_maker."""
    css = (ROOT / "static/css/card_maker.css").read_text(encoding="utf-8")
    for match in re.finditer(r"rgb\(\s*0\s+0\s+0\s*/\s*([0-9.]+)\s*\)", css):
        assert float(match.group(1)) == 0.0, f"card_maker.css contains non-transparent pure black: {match.group(0)}"
    assert "rgba(0, 0, 0" not in css, "card_maker.css contains rgba(0, 0, 0)"
    for match in re.finditer(r"([^{}]+)\{([^{}]*backdrop-filter\s*:[^{}]+)\}", css):
        selector = match.group(1).strip()
        body = match.group(2)
        if re.search(r"backdrop-filter\s*:\s*none\b", body):
            continue
        selectors = [part.strip() for part in selector.split(",") if part.strip()]
        assert selectors and all("::backdrop" in part for part in selectors), (
            f"card_maker.css applies backdrop-filter to non-scrim selector: {selector}"
        )
        assert "blur(6px)" in body, f"card_maker.css scrim blur should be light 6px: {selector}"

    _mount_card_maker(page, theme="light", viewport={"width": 1280, "height": 820})
    runtime = page.evaluate(
        """() => {
            const h = document.querySelector('.page-title-bar.nk-page-header');
            const t = document.querySelector('.nk-page-header__title');
            const panel = document.getElementById('control-panel');
            const layers = document.getElementById('layer-panel');
            return {
                h: Math.round(h.getBoundingClientRect().height),
                fs: getComputedStyle(t).fontSize,
                panelBlur: getComputedStyle(panel).backdropFilter,
                layersBlur: getComputedStyle(layers).backdropFilter,
            };
        }"""
    )
    assert runtime["h"] >= 58, runtime
    assert runtime["panelBlur"] == "none", runtime
    assert runtime["layersBlur"] == "none", runtime
    # Only the hydrated registry X should paint. CSS supplies a fallback for buttons without an SVG.
    back = page.locator("#back-btn")
    expect(back).to_have_accessible_name(re.compile(r"\S"))
    back.click(trial=True)
    expect(back.locator("svg")).to_have_count(1)
    expect(back.locator(':scope > svg[data-nk-icon="x"][aria-hidden="true"] > path')).to_be_visible()
    close = back.evaluate(
        """button => {
            const box = button.getBoundingClientRect();
            const icon = button.querySelector('svg').getBoundingClientRect();
            return {
                size: Math.min(box.width, box.height),
                dx: (icon.left + icon.right - box.left - box.right) / 2,
                dy: (icon.top + icon.bottom - box.top - box.bottom) / 2,
                pseudo: ['::before', '::after'].map(p => getComputedStyle(button, p).content),
            };
        }"""
    )
    assert close["size"] >= 30 and max(abs(close["dx"]), abs(close["dy"])) <= 0.5, close
    assert close["pseudo"] == ["none", "none"], close

    # The layer panel clears .nk-card padding so dividers sit flush at its 184px minimum width.
    layer_pad = page.evaluate(
        """() => {
            const cs = getComputedStyle(document.getElementById('layer-panel'));
            return { top: cs.paddingTop, left: cs.paddingLeft };
        }"""
    )
    assert layer_pad == {"top": "0px", "left": "0px"}, layer_pad


@pytest.mark.frontend
def test_card_maker_narrow_sticker_controls_do_not_overlap_grid(page: Page) -> None:
    """Selecting a sticker on narrow viewports must scroll the panel instead of overlapping controls."""
    _mount_card_maker(page, theme="light", viewport={"width": 390, "height": 720})
    overlap = page.evaluate(
        """() => {
            const controls = document.getElementById('sticker-controls');
            controls.style.display = '';
            const gridRect = document.getElementById('sticker-grid').getBoundingClientRect();
            const controlsRect = controls.getBoundingClientRect();
            const panelBody = document.querySelector('.studio-panel-body');
            return {
                gridHeight: Math.round(gridRect.height),
                gridBottom: Math.round(gridRect.bottom),
                controlsTop: Math.round(controlsRect.top),
                panelScrollable: panelBody.scrollHeight > panelBody.clientHeight,
            };
        }"""
    )
    assert overlap["gridHeight"] >= 152, overlap
    assert overlap["gridBottom"] <= overlap["controlsTop"] + 1, overlap
    assert overlap["panelScrollable"] is True, overlap
