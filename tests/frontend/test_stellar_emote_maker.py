"""Stellar Window (Qingchuang / Xinghui / Blackgold) contract tests for
the /emote_maker creative workshop page.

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
from urllib.parse import urlparse

import jinja2
import pytest
from playwright.sync_api import Page, expect

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader([str(ROOT / "templates"), str(ROOT)]),
    autoescape=jinja2.select_autoescape(["html"]),
)

BASE_ORIGIN = "http://127.0.0.1:48911"

MOCK_BUILTINS = {
    "success": True,
    "packages": [
        {
            "id": "builtin:yui",
            "format": "neko-emote-template",
            "source": {"builtIn": True, "kind": "builtin"},
            "model": {"id": "builtin:yui", "displayName": "YUI Built-in"},
            "counts": {"animations": 0, "scenes": 0, "skinGroups": 0, "activeSkins": 0},
            "capabilities": {"spineRender": False, "staticPngExport": False, "animatedExport": False},
            "catalogs": {"animations": [], "skinGroups": [], "slots": []},
            "character": {"skins": [], "slots": []},
            "scenes": [],
        }
    ],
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


def _render_emote_maker() -> str:
    tpl = TEMPLATES.get_template("emote_maker.html")
    return tpl.render(
        static_asset_version="stellar-test",
        request=SimpleNamespace(query_params={}),
    )


def _apply_theme(page: Page, *, theme: str, palette: str | None) -> None:
    if palette:
        page.evaluate("(id) => window.nekoTheme && window.nekoTheme.palettes && window.nekoTheme.palettes.set(id)", palette)
    elif theme == "dark":
        page.evaluate(
            """() => {
                if (window.nekoTheme && typeof window.nekoTheme.setDarkMode === 'function') {
                    window.nekoTheme.setDarkMode(true, { animate: false });
                } else {
                    document.documentElement.setAttribute('data-theme', 'dark');
                }
            }"""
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
    page.wait_for_timeout(420)


def _mount_emote_maker(
    page: Page,
    *,
    theme: str = "light",
    palette: str | None = None,
    viewport: dict[str, int] | None = None,
    with_builtins: bool = False,
) -> None:
    page.set_viewport_size(viewport or {"width": 1280, "height": 820})

    def handle(route):
        parsed = urlparse(route.request.url)
        path = parsed.path
        if path == "/emote_maker":
            route.fulfill(status=200, body=_render_emote_maker(), content_type="text/html; charset=utf-8")
            return
        if path.startswith("/static/"):
            _serve_static(route, path)
            return
        if path == "/api/emote-maker/builtins":
            payload = MOCK_BUILTINS if with_builtins else {"success": True, "packages": []}
            route.fulfill(status=200, body=json.dumps(payload), content_type="application/json")
            return
        if path.startswith("/api/emote-maker/library"):
            route.fulfill(status=200, body=json.dumps({"templates": [], "entries": []}), content_type="application/json")
            return
        if path.startswith("/api/emote-maker/wardrobe"):
            route.fulfill(status=200, body=json.dumps({"configured": True, "entries": []}), content_type="application/json")
            return
        if path.startswith("/api/"):
            route.fulfill(status=200, body=json.dumps({"ok": True}), content_type="application/json")
            return
        route.abort()

    page.unroute("**/*")
    page.route("**/*", handle)
    page.goto(f"{BASE_ORIGIN}/emote_maker", wait_until="load")
    page.wait_for_selector("#emote-canvas", state="visible")
    page.wait_for_function(
        "() => document.body.classList.contains('editor-empty') || document.body.classList.contains('editor-has-template')",
        timeout=8000,
    )
    _apply_theme(page, theme=theme, palette=palette)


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
                'is-selected::after', 'nk-btn--primary::after', 'part-color-hue',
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
def test_emote_maker_follows_stellar_typography_and_theme(page: Page, theme: str) -> None:
    _mount_emote_maker(page, theme=theme)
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
def test_emote_maker_responds_to_blackgold_palette(page: Page) -> None:
    _mount_emote_maker(page, theme="dark")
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
    page.wait_for_timeout(80)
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
def test_emote_maker_dual_column_above_fold_and_single_primary_cta(page: Page, width: int, height: int) -> None:
    _mount_emote_maker(page, theme="light", viewport={"width": width, "height": height})

    layout = page.evaluate(
        """() => {
            const asset = document.querySelector('.asset-panel').getBoundingClientRect();
            const work = document.querySelector('.workspace-panel').getBoundingClientRect();
            const canvas = document.getElementById('emote-canvas').getBoundingClientRect();
            const primaryBtns = Array.from(document.querySelectorAll('.nk-btn--primary')).filter((el) => {
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0 && getComputedStyle(el).display !== 'none';
            });
            return {
                sideBySide: asset.right <= work.left + 16 && Math.abs(asset.top - work.top) < 12,
                canvasAboveFold: canvas.width > 180 && canvas.height > 180 && canvas.bottom <= window.innerHeight,
                primaryIds: primaryBtns.map((el) => el.id),
                noHScroll: document.documentElement.scrollWidth <= window.innerWidth + 1,
            };
        }"""
    )
    assert layout["sideBySide"] is True, layout
    assert layout["canvasAboveFold"] is True, layout
    assert layout["primaryIds"] == ["canvas-import-btn"], layout
    assert layout["noHScroll"] is True, layout


@pytest.mark.frontend
def test_emote_maker_redesigned_studio_layout_chips_and_license_dialog(page: Page) -> None:
    """Verify adaptive action chips (15px, non-stretched), rich 2-col part cards,
    bottom dropzone sidebar, compact export panel, and license dialog."""
    _mount_emote_maker(page, theme="dark", viewport={"width": 1280, "height": 820})

    page.evaluate(
        """() => {
            document.body.classList.remove('editor-empty');
            document.body.classList.add('editor-has-template');
            const status = document.getElementById('template-canvas-status');
            if (status) status.hidden = true;
            const emptyInsp = document.getElementById('inspector-empty-state');
            if (emptyInsp) emptyInsp.hidden = true;
            const dock = document.querySelector('.animation-dock');
            if (dock) dock.hidden = false;
            const list = document.getElementById('animation-list');
            if (list && !list.querySelector('.animation-card')) {
                list.innerHTML = '';
                [['待机呼吸', '1.2s'], ['开心挥手', '1.0s'], ['害羞眨眼', '0.8s'], ['星星眼', '0.9s']].forEach(([name, dur], idx) => {
                    const btn = document.createElement('button');
                    btn.type = 'button';
                    btn.className = 'animation-card' + (idx === 0 ? ' is-selected' : '');
                    btn.innerHTML = `<span class="animation-card-icon" aria-hidden="true"></span><span>${name}</span><small>${dur}</small>`;
                    list.appendChild(btn);
                });
            }
            const wardrobe = document.getElementById('wardrobe-entry-actions');
            if (wardrobe) wardrobe.hidden = false;
            const parts = document.getElementById('template-attachment-controls');
            if (parts) {
                parts.hidden = false;
                parts.innerHTML = ['发型', '表情', '头饰', '服装'].map((label, idx) =>
                    `<label class="template-compat-row${idx < 2 ? ' is-customized' : ''}">` +
                    `<span>${label}</span>` +
                    `<div class="emote-select"><button type="button" class="emote-select-trigger"><span class="emote-select-value">默认</span><span class="emote-select-caret"></span></button></div>` +
                    `</label>`
                ).join('');
            }
        }"""
    )
    page.wait_for_timeout(120)

    studio = page.evaluate(
        """() => {
            const asset = document.querySelector('.asset-panel').getBoundingClientRect();
            const work = document.querySelector('.workspace-panel').getBoundingClientRect();
            const insp = document.querySelector('.inspector-panel').getBoundingClientRect();
            const frame = document.getElementById('canvas-frame').getBoundingClientRect();
            const importCard = document.querySelector('.template-import-card').getBoundingClientRect();
            const importBtn = document.getElementById('select-template-archive-btn').getBoundingClientRect();
            const animCards = Array.from(document.querySelectorAll('#animation-list .animation-card'));
            const animWidths = animCards.map((c) => Math.round(c.getBoundingClientRect().width));
            const animDock = document.querySelector('.animation-dock');
            const playbackRect = document.querySelector('.playback-controls')?.getBoundingClientRect();
            const animFontSize = parseFloat(getComputedStyle(animCards[0]).fontSize);
            const partCards = Array.from(document.querySelectorAll('#template-attachment-controls .template-compat-row'));
            const partSameRow = partCards.length >= 2 &&
                Math.abs(partCards[0].getBoundingClientRect().top - partCards[1].getBoundingClientRect().top) < 2;
            const primaryBtns = Array.from(document.querySelectorAll('.nk-btn--primary')).filter((el) => {
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0 && getComputedStyle(el).display !== 'none';
            });
            return {
                threeCols: asset.right <= work.left + 16 && work.right <= insp.left + 16,
                leftWidth: Math.round(asset.width),
                rightWidth: Math.round(insp.width),
                squareFrame: Math.abs(frame.width - frame.height) <= 2,
                importDockedBottom: importCard.bottom >= asset.bottom - 24,
                importNotFullBar: importBtn.width < importCard.width - 20,
                animDockVisible: Boolean(animDock && !animDock.hidden && animDock.getBoundingClientRect().height > 0),
                playbackVisible: Boolean(playbackRect && playbackRect.width > 0 && playbackRect.height > 0),
                animFontSize,
                animMinWidth: Math.min(...animWidths),
                animMaxWidth: Math.max(...animWidths),
                partTwoCol: partSameRow,
                primaryIds: primaryBtns.map((el) => el.id),
            };
        }"""
    )
    assert studio["threeCols"] is True, studio
    assert 224 <= studio["leftWidth"] <= 256, studio
    assert 264 <= studio["rightWidth"] <= 296, studio
    assert studio["squareFrame"] is True, studio
    assert studio["importDockedBottom"] is True, studio
    assert studio["importNotFullBar"] is True, studio
    assert studio["animDockVisible"] is True, studio
    assert studio["playbackVisible"] is True, studio
    assert studio["animFontSize"] >= 15, studio
    assert 0 < studio["animMinWidth"] <= studio["animMaxWidth"] <= 210, studio
    assert studio["partTwoCol"] is True, studio
    assert studio["primaryIds"] == ["export-png-btn"], studio

    # Switch inspector tabs (.nk-seg) and verify compact Stellar studio controls
    page.click("#inspector-tab-adjust")
    expect(page.locator("#inspector-panel-adjust")).to_be_visible()
    expect(page.locator(".adjustment-sliders-grid #adjust-x")).to_be_visible()
    expect(page.locator("#adjust-overwrite")).to_be_checked()
    page.locator("#adjust-overwrite").uncheck()
    expect(page.locator("#adjust-overwrite")).not_to_be_checked()

    page.click("#inspector-tab-export")
    expect(page.locator("#inspector-panel-export")).to_be_visible()
    expect(page.locator(".export-compact-grid #export-resolution")).to_be_attached()
    assert page.locator(".pack-mode-row.nk-seg").count() == 0
    expect(page.locator("#transparent-background")).to_be_checked()
    page.locator("#transparent-background").uncheck()
    expect(page.locator("#transparent-background")).not_to_be_checked()

    audit = _audit_typography_and_theme(page, theme="dark", title_selector=".nk-page-header__title")
    assert audit["maxWeight"] <= 500, audit
    assert audit["fontIssues"] == [], audit["fontIssues"]
    assert audit["colorIssues"] == [], audit["colorIssues"]


@pytest.mark.frontend
@pytest.mark.template_license
def test_emote_maker_builtin_license_dialog_opens_automatically_and_expands(page: Page) -> None:
    """Verify production /builtins payload automatically opens the license dialog with collapsed details."""
    _mount_emote_maker(page, theme="dark", viewport={"width": 1280, "height": 820}, with_builtins=True)
    dialog = page.locator("#builtin-template-license")
    expect(dialog).to_be_visible(timeout=5000)
    details = dialog.locator("details.builtin-license-full")
    assert details.evaluate("el => el.open") is False
    details.locator("summary").click()
    assert details.evaluate("el => el.open") is True
    page.wait_for_timeout(320)
    expect(dialog.locator(".builtin-license-text").first).to_be_visible()

    # Scrolling .builtin-license-body must reach the very last paragraph without clipping by <details>
    license_scroll = page.evaluate(
        """() => {
            const body = document.querySelector('#builtin-template-license .builtin-license-body');
            const full = document.querySelector('#builtin-template-license details.builtin-license-full');
            const paras = full.querySelectorAll('.builtin-license-text p');
            const last = paras[paras.length - 1];
            body.scrollTop = body.scrollHeight;
            const br = body.getBoundingClientRect();
            const lr = last.getBoundingClientRect();
            return {
                fullShrink: getComputedStyle(full).flexShrink,
                fullHeight: Math.round(full.getBoundingClientRect().height),
                fullScrollHeight: full.scrollHeight,
                bodyScrolled: body.scrollTop > 0,
                lastBottomVisibleInBody: lr.height > 0 && lr.bottom <= br.bottom + 2 && lr.bottom > br.top,
            };
        }"""
    )
    assert license_scroll["fullShrink"] == "0", license_scroll
    assert license_scroll["fullHeight"] >= license_scroll["fullScrollHeight"] - 2, license_scroll
    assert license_scroll["bodyScrolled"] is True, license_scroll
    assert license_scroll["lastBottomVisibleInBody"] is True, license_scroll

    dialog_audit = _audit_typography_and_theme(page, theme="dark", title_selector="#builtin-license-title")
    assert dialog_audit["maxWeight"] <= 500, dialog_audit
    assert dialog_audit["fontIssues"] == [], dialog_audit["fontIssues"]
    assert dialog_audit["colorIssues"] == [], dialog_audit["colorIssues"]


@pytest.mark.frontend
def test_emote_maker_forbids_panel_backdrop_filter_black_scrims_and_lit_list_items(page: Page) -> None:
    """Enforce Stellar glass, scrim, header, and restrained list selection contracts."""
    css_path = ROOT / "static/css/emote_maker.css"
    css = css_path.read_text(encoding="utf-8")
    for m in re.finditer(r"rgb\(\s*0\s+0\s+0\s*/\s*([0-9.]+)\s*\)", css):
        assert float(m.group(1)) == 0.0, f"emote_maker.css contains non-transparent pure black: {m.group(0)}"
    assert "rgba(0, 0, 0" not in css, "emote_maker.css contains rgba(0, 0, 0)"
    for m in re.finditer(r"([^{}]+)\{([^{}]*backdrop-filter\s*:[^{}]+)\}", css):
        selector = m.group(1).strip()
        body = m.group(2)
        if re.search(r"backdrop-filter\s*:\s*none\b", body):
            continue
        assert any(tok in selector for tok in ("::backdrop", ".emote-confirm")), (
            f"emote_maker.css applies backdrop-filter to non-scrim selector: {selector}"
        )
        assert "blur(6px)" in body, f"emote_maker.css scrim blur should be light 6px: {selector}"

    _mount_emote_maker(page, theme="light", viewport={"width": 1280, "height": 820})
    checks = page.evaluate(
        """() => {
            document.body.classList.remove('editor-empty');
            document.body.classList.add('editor-has-template');
            const list = document.getElementById('animation-list');
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'animation-card is-selected';
            btn.textContent = '待机';
            list.appendChild(btn);

            const h = document.querySelector('.page-title-bar.nk-page-header');
            const t = document.querySelector('.nk-page-header__title');
            const panel = document.querySelector('.workspace-panel.panel-surface');
            const zoom = document.querySelector('.canvas-zoom');
            return {
                h: Math.round(h.getBoundingClientRect().height),
                fs: getComputedStyle(t).fontSize,
                panelBlur: getComputedStyle(panel).backdropFilter,
                zoomBlur: getComputedStyle(zoom).backdropFilter,
                animSelectedBgImg: getComputedStyle(btn).backgroundImage,
            };
        }"""
    )
    assert checks["h"] >= 58, checks
    assert checks["fs"] == "22px", checks
    assert checks["panelBlur"] == "none", checks
    assert checks["zoomBlur"] == "none", checks
    assert checks["animSelectedBgImg"] == "none", checks


@pytest.mark.frontend
def test_emote_maker_part_slot_semantic_svg_icons_adapt_to_themes(page: Page) -> None:
    """Verify semantic 15x15 wireframe SVG icons across all part categories and 3 themes."""
    _mount_emote_maker(page, theme="light", viewport={"width": 1280, "height": 820})

    samples = [
        ("hair_main", "发型", "hair"),
        ("front_bangs", "刘海", "bangs"),
        ("face_expr", "表情", "expression"),
        ("eye_left", "眼睛", "eye"),
        ("eyebrow_01", "眉毛", "eyebrow"),
        ("mouth_cat", "嘴巴", "mouth"),
        ("cheek_blush", "腮红", "blush"),
        ("cat_ear", "猫耳", "ear"),
        ("earring_star", "耳饰", "earring"),
        ("hairpin_01", "头饰", "headwear"),
        ("glasses_round", "眼镜", "glasses"),
        ("neck_ribbon", "领结", "ribbon"),
        ("sailor_outfit", "服装", "outfit"),
        ("held_wand", "手持物", "prop"),
        ("hand_pose", "手势", "hand"),
        ("angel_wing", "翅膀", "wing"),
        ("vfx_sparkle", "特效", "effect"),
        ("custom_unknown_xyz", "神秘部件", "star"),
        ("wear_pearl_heart", "pearl", "star"),
        ("brown_chat_flip", "flip", "star"),
    ]

    result = page.evaluate(
        """(items) => {
            document.body.classList.remove('editor-empty');
            document.body.classList.add('editor-has-template');
            const parts = document.getElementById('template-attachment-controls');
            parts.hidden = false;
            parts.replaceChildren();
            const resolved = [];
            items.forEach(([id, label], idx) => {
                const key = window.NekoEmotePartIcons.resolveKey(id, label);
                resolved.push(key);
                const row = document.createElement('label');
                row.className = 'template-compat-row' + (idx === 0 ? ' is-customized' : '');
                const title = document.createElement('span');
                title.append(window.NekoEmotePartIcons.create(id, label), document.createTextNode(label));
                const sel = document.createElement('div');
                sel.className = 'emote-select';
                sel.innerHTML = '<button type="button" class="emote-select-trigger"><span class="emote-select-value">默认</span><span class="emote-select-caret"></span></button>';
                row.append(title, sel);
                parts.append(row);
            });
            const svgs = Array.from(parts.querySelectorAll('svg.part-slot-icon'));
            const firstRect = svgs[0].getBoundingClientRect();
            const customColor = getComputedStyle(svgs[0]).color;
            const defaultColor = getComputedStyle(svgs[1]).color;
            return {
                resolved,
                svgCount: svgs.length,
                width: Math.round(firstRect.width),
                height: Math.round(firstRect.height),
                allCurrentColorStroke: svgs.every((s) => s.getAttribute('stroke') === 'currentColor'),
                dayCustomColor: customColor,
                dayDefaultColor: defaultColor,
                distinctCustomizedColor: customColor !== defaultColor,
            };
        }""",
        samples,
    )
    assert result["resolved"] == [expected for _, _, expected in samples], result
    assert result["svgCount"] == len(samples), result
    assert result["width"] == 15 and result["height"] == 15, result
    assert result["allCurrentColorStroke"] is True, result
    assert result["distinctCustomizedColor"] is True, result

    _apply_theme(page, theme="dark", palette=None)
    night_color = page.evaluate(
        "() => getComputedStyle(document.querySelector('#template-attachment-controls .is-customized svg.part-slot-icon')).color"
    )
    assert night_color != result["dayCustomColor"], (result["dayCustomColor"], night_color)

    page.evaluate("() => window.nekoTheme.palettes.set('blackgold')")
    page.wait_for_timeout(120)
    bg_audit = _audit_typography_and_theme(page, theme="dark", title_selector=".nk-page-header__title")
    assert bg_audit["colorIssues"] == [], bg_audit["colorIssues"]


@pytest.mark.frontend
@pytest.mark.parametrize("locale", ["zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"])
def test_emote_maker_zero_overflow_across_all_8_locales(page: Page, locale: str) -> None:
    """Verify narrowed 244px left / 288px right columns stay overflow- and overlap-free in all 8 real locales."""
    locale_payload = json.loads((ROOT / "static" / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
    expected_parts_tab = locale_payload["emoteMaker"]["partsTab"]
    in_use_label = locale_payload["emoteMaker"]["templateInUse"]
    no_runtime_label = locale_payload["emoteMaker"]["templateNoRuntime"]

    page.add_init_script(f"localStorage.setItem('i18nextLng', {json.dumps(locale)});")
    _mount_emote_maker(page, theme="light", viewport={"width": 1280, "height": 820})
    page.wait_for_function(
        "(expected) => (document.querySelector('#inspector-tab-parts')?.textContent || '').trim() === expected",
        arg=expected_parts_tab,
        timeout=8000,
    )

    page.evaluate(
        """([inUseText, runtimeText]) => {
            document.body.classList.remove('editor-empty');
            document.body.classList.add('editor-has-template');
            const status = document.getElementById('template-canvas-status');
            if (status) status.hidden = true;
            const emptyInsp = document.getElementById('inspector-empty-state');
            if (emptyInsp) emptyInsp.hidden = true;
            const badge = document.getElementById('template-runtime-badge');
            if (badge) { badge.hidden = false; badge.dataset.state = 'ready'; badge.textContent = runtimeText; }
            const grid = document.getElementById('asset-grid');
            if (grid) {
                grid.classList.add('is-template-library');
                grid.innerHTML = `
                    <div class="asset-card template-lib-card is-selected" data-template-built-in="true">
                        <button type="button" class="template-lib-open">
                            <span class="template-lib-thumb" aria-hidden="true"></span>
                            <span class="asset-card-label">YUI Built-in</span>
                            <small class="template-lib-size">1.2 MB</small>
                        </button>
                        <span class="template-lib-badge">${inUseText}</span>
                        <button type="button" class="template-lib-license"><span aria-hidden="true">!</span></button>
                    </div>`;
            }
            const wardrobe = document.getElementById('wardrobe-entry-actions');
            if (wardrobe) wardrobe.hidden = false;
            const parts = document.getElementById('template-attachment-controls');
            if (parts) {
                parts.hidden = false;
                parts.replaceChildren();
                [['hair', 'Hair'], ['bangs', 'Bangs'], ['eye', 'Eyes'], ['outfit', 'Outfit']].forEach(([id, label], idx) => {
                    const row = document.createElement('label');
                    row.className = 'template-compat-row' + (idx < 2 ? ' is-customized' : '');
                    const title = document.createElement('span');
                    title.append(window.NekoEmotePartIcons.create(id, label), document.createTextNode(label));
                    const sel = document.createElement('div');
                    sel.className = 'emote-select';
                    sel.innerHTML = '<button type="button" class="emote-select-trigger"><span class="emote-select-value">Default</span><span class="emote-select-caret"></span></button>';
                    row.append(title, sel);
                    parts.append(row);
                });
            }
            const dock = document.querySelector('.animation-dock');
            if (dock) dock.hidden = false;
            const list = document.getElementById('animation-list');
            if (list) {
                list.innerHTML = ['Idle', 'Happy', 'Wave', 'Blink'].map((n, i) =>
                    `<button type="button" class="animation-card${i === 0 ? ' is-selected' : ''}"><span class="animation-card-icon"></span><span>${n}</span><small>1.0s</small></button>`
                ).join('');
            }
        }""",
        [in_use_label, no_runtime_label],
    )
    page.wait_for_timeout(100)
    expect(page.locator(".animation-dock")).to_be_visible()
    expect(page.locator("#animation-list .animation-card").first).to_be_visible()
    expect(page.locator(".playback-controls")).to_be_visible()

    def _measure_overflows() -> dict:
        return page.evaluate(
            """() => {
                const over = (sel) => {
                    const el = document.querySelector(sel);
                    if (!el) return 0;
                    const r = el.getBoundingClientRect();
                    if (r.width < 1 || r.height < 1) return 0;
                    return Math.max(0, Math.round(el.scrollWidth - el.clientWidth));
                };
                const tabOverflows = Array.from(document.querySelectorAll('.inspector-tab')).map((el) => ({
                    id: el.id,
                    text: el.textContent.trim(),
                    dx: Math.max(0, Math.round(el.scrollWidth - el.clientWidth)),
                })).filter((x) => x.dx > 1);
                const tileOverflows = Array.from(document.querySelectorAll('#wardrobe-entry-actions button')).map((el) => ({
                    id: el.id,
                    dx: Math.max(0, Math.round(el.scrollWidth - el.clientWidth)),
                })).filter((x) => x.dx > 2);
                const exportBtnOverflows = Array.from(document.querySelectorAll('.export-actions-row button, .pack-actions button')).map((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 1 || r.height < 1) return null;
                    return { id: el.id, dx: Math.max(0, Math.round(el.scrollWidth - el.clientWidth)) };
                }).filter((x) => x && x.dx > 2);
                const sizeEl = document.querySelector('.template-lib-size');
                const badgeEl = document.querySelector('.template-lib-badge');
                const sizeRect = sizeEl ? sizeEl.getBoundingClientRect() : null;
                const badgeRect = badgeEl ? badgeEl.getBoundingClientRect() : null;
                const badgeOverlap = Boolean(
                    sizeRect && badgeRect && sizeRect.width > 0 && badgeRect.width > 0 &&
                    sizeRect.right > badgeRect.left - 2
                );
                const sizeClipped = Boolean(sizeEl && sizeEl.scrollWidth > sizeEl.clientWidth + 1);
                const importBtn = document.getElementById('select-template-archive-btn').getBoundingClientRect();
                const importCard = document.querySelector('.template-import-card').getBoundingClientRect();
                return {
                    docOverflowX: Math.max(0, Math.round(document.documentElement.scrollWidth - window.innerWidth)),
                    assetOverflowX: over('.asset-panel'),
                    inspectorOverflowX: over('.inspector-panel'),
                    tabsBarOverflowX: over('.inspector-tabs'),
                    workspaceToolsOverflowX: over('.workspace-tools'),
                    playbackOverflowX: over('.playback-controls'),
                    importFitsCard: importBtn.left >= importCard.left - 1 && importBtn.right <= importCard.right + 1,
                    badgeOverlap,
                    sizeClipped,
                    tabOverflows,
                    tileOverflows,
                    exportBtnOverflows,
                };
            }"""
        )

    parts_metrics = _measure_overflows()
    assert parts_metrics["docOverflowX"] <= 1, (locale, parts_metrics)
    assert parts_metrics["assetOverflowX"] <= 1, (locale, parts_metrics)
    assert parts_metrics["inspectorOverflowX"] <= 1, (locale, parts_metrics)
    assert parts_metrics["tabsBarOverflowX"] <= 1, (locale, parts_metrics)
    assert parts_metrics["workspaceToolsOverflowX"] <= 1, (locale, parts_metrics)
    assert parts_metrics["playbackOverflowX"] <= 1, (locale, parts_metrics)
    assert parts_metrics["importFitsCard"] is True, (locale, parts_metrics)
    assert parts_metrics["badgeOverlap"] is False, (locale, parts_metrics)
    assert parts_metrics["sizeClipped"] is False, (locale, parts_metrics)
    assert parts_metrics["tabOverflows"] == [], (locale, parts_metrics)
    assert parts_metrics["tileOverflows"] == [], (locale, parts_metrics)
    assert parts_metrics["exportBtnOverflows"] == [], (locale, parts_metrics)

    # Also verify Export tab in the same locale (pack actions, pack mode, compact grid)
    page.click("#inspector-tab-export")
    page.wait_for_timeout(80)
    export_metrics = _measure_overflows()
    assert export_metrics["docOverflowX"] <= 1, (locale, "export", export_metrics)
    assert export_metrics["inspectorOverflowX"] <= 1, (locale, "export", export_metrics)
    assert export_metrics["exportBtnOverflows"] == [], (locale, "export", export_metrics)


@pytest.mark.frontend
def test_emote_maker_wardrobe_crop_notice_and_library_layout_contracts(page: Page) -> None:
    """Verify wardrobe crop handles/remove offset, padding notice overlay, library row layout, and workspace scroll."""
    _mount_emote_maker(page, theme="light", viewport={"width": 1280, "height": 820})

    metrics = page.evaluate(
        """() => {
            const wsOverflowY = getComputedStyle(document.querySelector('.workspace-panel.panel-surface')).overflowY;

            const dialog = document.getElementById('wardrobe-dialog');
            if (dialog && typeof dialog.showModal === 'function' && !dialog.open) dialog.showModal();
            const workspace = dialog.querySelector('.wardrobe-workspace');
            const notice = document.getElementById('wardrobe-padding-notice');
            notice.hidden = false;
            const wsPos = getComputedStyle(workspace).position;
            const noticePos = getComputedStyle(notice).position;
            notice.setAttribute('popover', 'manual');
            const noticePopPos = getComputedStyle(notice).position;
            const noticePopMargin = getComputedStyle(notice).marginTop;
            notice.removeAttribute('popover');
            notice.hidden = true;

            const pane = document.getElementById('wardrobe-library-pane');
            const form = document.getElementById('wardrobe-form');
            const bodyEl = dialog.querySelector('.wardrobe-body');
            const browser = pane.querySelector('.wardrobe-library-browser');
            const libStatus = document.getElementById('wardrobe-library-status');
            pane.hidden = false;
            form.hidden = true;
            pane.classList.add('has-preview');
            libStatus.textContent = '';
            const bodyColsWhenFormHidden = getComputedStyle(bodyEl).gridTemplateColumns.trim().split(/\\s+/).length;
            form.hidden = false;
            const bodyColsWhenFormVisible = getComputedStyle(bodyEl).gridTemplateColumns.trim().split(/\\s+/).length;
            const libDir = getComputedStyle(pane).flexDirection;
            const browserFlexGrow = getComputedStyle(browser).flexGrow;
            const emptyStatusDisplay = getComputedStyle(libStatus).display;

            const surface = document.getElementById('wardrobe-annotation-surface');
            const annView = surface.closest('.wardrobe-view');
            if (annView) annView.hidden = false;
            surface.hidden = false;
            const layer = document.createElement('div');
            layer.className = 'wardrobe-crop-layer';
            surface.style.width = '300px';
            surface.style.height = '200px';
            const box = document.createElement('div');
            box.className = 'wardrobe-crop-box';
            box.style.left = '60px';
            box.style.top = '60px';
            box.style.width = '120px';
            box.style.height = '80px';
            const ne = document.createElement('span');
            ne.className = 'wardrobe-crop-handle';
            ne.dataset.edge = 'ne';
            ne.style.left = '100%';
            ne.style.top = '0%';
            const north = document.createElement('span');
            north.className = 'wardrobe-crop-handle';
            north.dataset.edge = 'n';
            north.style.left = '50%';
            north.style.top = '0%';
            const rem = document.createElement('button');
            rem.type = 'button';
            rem.className = 'wardrobe-crop-remove';
            rem.textContent = 'x';
            box.append(ne, north, rem);
            layer.appendChild(box);
            const prevLayer = surface.querySelector('.wardrobe-crop-layer');
            if (prevLayer) prevLayer.hidden = true;
            surface.appendChild(layer);

            const cropLayerPos = getComputedStyle(layer).position;
            const unselectedHandleDisplay = getComputedStyle(ne).display;
            box.classList.add('is-selected');
            const selectedHandleDisplay = getComputedStyle(ne).display;
            const northCursor = getComputedStyle(north).cursor;
            const northWidth = Math.round(north.getBoundingClientRect().width);
            const neCursor = getComputedStyle(ne).cursor;
            const neRect = ne.getBoundingClientRect();
            const remRect = rem.getBoundingClientRect();
            const removeOverlapsNe = !(
                remRect.bottom <= neRect.top + 1 ||
                remRect.top >= neRect.bottom - 1 ||
                remRect.right <= neRect.left + 1 ||
                remRect.left >= neRect.right - 1
            );
            box.classList.add('is-drawing');
            const drawingRemoveDisplay = getComputedStyle(rem).display;
            layer.remove();
            if (prevLayer) prevLayer.hidden = false;

            // Color popover inset/margin reset & .part-color-value flex row for hex + confirm button
            const pop = document.createElement('div');
            pop.className = 'color-popover part-color-picker';
            pop.innerHTML = '<div class="part-color-value"><input class="part-color-hex" value="#123456"><button type="button">OK</button></div>';
            document.body.appendChild(pop);
            const popCs = getComputedStyle(pop);
            const valRow = pop.querySelector('.part-color-value');
            const confirmBtn = valRow.querySelector('button');
            const valRowRect = valRow.getBoundingClientRect();
            const btnRect = confirmBtn.getBoundingClientRect();
            const confirmVisible = btnRect.width >= 20 && btnRect.right <= valRowRect.right + 1;
            const popMarginTop = popCs.marginTop;
            pop.remove();

            return {
                wsOverflowY,
                wsPos,
                noticePos,
                noticePopPos,
                noticePopMargin,
                bodyColsWhenFormHidden,
                bodyColsWhenFormVisible,
                cropLayerPos,
                confirmVisible,
                popMarginTop,
                libDir,
                browserFlexGrow,
                emptyStatusDisplay,
                unselectedHandleDisplay,
                selectedHandleDisplay,
                northCursor,
                northWidth,
                neCursor,
                removeOverlapsNe,
                drawingRemoveDisplay,
            };
        }"""
    )

    assert metrics["wsOverflowY"] == "auto", metrics
    assert metrics["wsPos"] == "relative", metrics
    assert metrics["noticePos"] == "absolute", metrics
    assert metrics["noticePopPos"] == "fixed", metrics
    assert metrics["noticePopMargin"] == "0px", metrics
    assert metrics["bodyColsWhenFormHidden"] == 1, metrics
    assert metrics["bodyColsWhenFormVisible"] == 2, metrics
    assert metrics["cropLayerPos"] == "absolute", metrics
    assert metrics["confirmVisible"] is True, metrics
    assert metrics["popMarginTop"] == "0px", metrics
    assert metrics["libDir"] == "row", metrics
    assert metrics["browserFlexGrow"] == "0", metrics
    assert metrics["emptyStatusDisplay"] == "none", metrics
    assert metrics["unselectedHandleDisplay"] == "none", metrics
    assert metrics["selectedHandleDisplay"] == "grid", metrics
    assert metrics["northCursor"] == "ns-resize", metrics
    assert metrics["northWidth"] >= 115, metrics
    assert metrics["neCursor"] == "nesw-resize", metrics
    assert metrics["removeOverlapsNe"] is False, metrics
    assert metrics["drawingRemoveDisplay"] == "none", metrics

    # Narrow <= 620px viewport switches wardrobe library pane back to column
    page.set_viewport_size({"width": 600, "height": 820})
    narrow_dir = page.evaluate("() => getComputedStyle(document.getElementById('wardrobe-library-pane')).flexDirection")
    assert narrow_dir == "column", narrow_dir




# The editor with a template open: 20 part pickers (real ones: emote_select.js dresses every <select> up).
OPEN_WITH_PARTS = """() => {
    document.body.classList.remove('editor-empty');
    document.body.classList.add('editor-has-template');
    document.getElementById('inspector-empty-state').hidden = true;
    document.querySelector('.animation-dock').hidden = false;
    document.querySelector('.inspector-panel').hidden = false;
    document.querySelectorAll('.inspector-tab-panel').forEach((panel) => { panel.hidden = !panel.querySelector('.part-groups-section'); });
    document.getElementById('wardrobe-entry-actions').hidden = false;
    document.getElementById('template-attachment-search').hidden = false;
    const parts = document.getElementById('template-attachment-controls');
    parts.hidden = false;
    parts.replaceChildren(...Array.from({ length: 20 }, (_, i) => {
        const row = document.createElement('label');
        row.className = 'template-compat-row';
        const select = document.createElement('select');
        for (let n = 0; n < 24; n++) select.add(new Option('部件 ' + i + '-' + n, String(n)));
        row.append(Object.assign(document.createElement('span'), { textContent: '部件 ' + i }), select);
        return row;
    }));
}"""


@pytest.mark.parametrize("width,height", [(831, 560), (831, 470), (740, 560), (1081, 560), (1240, 470), (1240, 360)])
def test_emote_maker_every_part_can_be_reached_in_a_small_window(page: Page, width: int, height: int) -> None:
    """The template settings used to collapse to a strip at 1080 wide and below, and the part list to nothing
    in a low window; the export buttons sat on top of what was left."""
    _mount_emote_maker(page, viewport={"width": width, "height": height})
    page.evaluate(OPEN_WITH_PARTS)
    page.wait_for_timeout(150)
    seen = page.evaluate(
        """async () => {
            const triggers = [...document.querySelectorAll('#template-attachment-controls .emote-select-trigger')];
            const missed = [];
            for (const trigger of triggers) {
                trigger.scrollIntoView({ block: 'center' });
                await new Promise((done) => requestAnimationFrame(done));
                const r = trigger.getBoundingClientRect();
                const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                if (!(hit && trigger.contains(hit))) missed.push(trigger.textContent);
            }
            return { parts: triggers.length, missed, list: document.getElementById('template-attachment-controls').clientHeight,
                     pageMoved: document.scrollingElement.scrollTop + document.body.scrollTop };
        }"""
    )
    assert seen["parts"] == 20 and seen["missed"] == [], seen
    assert seen["list"] >= 120, seen
    assert seen["pageMoved"] == 0, seen


@pytest.mark.parametrize(
    ("height", "top"), [(h, t) for h in (560, 470, 360) for t in (0.2, 0.45, 0.85)] + [(150, 0.38)]
)
def test_emote_maker_a_long_picker_list_stays_in_the_window(page: Page, height: int, top: float) -> None:
    _mount_emote_maker(page, viewport={"width": 900, "height": height})
    page.evaluate(
        """(top) => {
            const box = document.createElement('div');
            box.id = 'probe';
            box.style.cssText = `position:fixed;left:300px;width:200px;z-index:1;top:${Math.round(innerHeight * top)}px`;
            const select = document.createElement('select');
            for (let n = 0; n < 29; n++) select.add(new Option('动作 ' + n, String(n)));
            box.append(select);
            document.body.append(box);
        }""",
        top,
    )
    page.locator("#probe .emote-select-trigger").click()
    page.wait_for_timeout(120)
    seen = page.evaluate(
        """async () => {
            const menu = document.querySelector('.emote-select-menu.is-open'), box = menu.getBoundingClientRect();
            menu.scrollTop = 1e5;
            await new Promise((done) => requestAnimationFrame(done));
            const last = [...menu.querySelectorAll('.emote-select-option')].pop(), r = last.getBoundingClientRect();
            const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            return { top: box.top, bottom: box.bottom, height: innerHeight, last: last.contains(hit) };
        }"""
    )
    assert seen["top"] >= 0 and seen["bottom"] <= seen["height"] and seen["last"] is True, seen


def test_emote_maker_a_long_group_name_wraps_in_the_card_menu(page: Page) -> None:
    _mount_emote_maker(page, viewport={"width": 320, "height": 560})
    box = page.evaluate(
        """() => {
            const menu = document.getElementById('group-context-menu');
            document.getElementById('context-group-name').textContent = 'W'.repeat(40);
            menu.hidden = false;
            menu.style.left = '8px';
            const r = menu.getBoundingClientRect();
            return { right: r.right, cut: menu.scrollWidth - menu.clientWidth, window: innerWidth };
        }"""
    )
    assert box["right"] <= box["window"] and box["cut"] <= 0, box


@pytest.mark.parametrize("height", [560, 360])
def test_emote_maker_a_short_picker_list_shows_whole_without_a_scrollbar(page: Page, height: int) -> None:
    _mount_emote_maker(page, viewport={"width": 900, "height": height})
    page.evaluate(
        """() => {
            const box = document.createElement('div');
            box.id = 'probe';
            box.style.cssText = `position:fixed;left:300px;width:200px;z-index:1;top:${Math.round(innerHeight * 0.3)}px`;
            const select = document.createElement('select');
            for (let n = 0; n < 5; n++) select.add(new Option('动作 ' + n, String(n)));
            box.append(select);
            document.body.append(box);
        }"""
    )
    page.locator("#probe .emote-select-trigger").click()
    page.wait_for_timeout(120)
    seen = page.evaluate(
        """() => { const m = document.querySelector('.emote-select-menu.is-open');
                   return { content: m.scrollHeight, shown: m.clientHeight, bar: m.offsetWidth - m.clientWidth }; }"""
    )
    assert seen["content"] <= seen["shown"] and seen["bar"] <= 2, seen
