"""Zero-backend Playwright contract tests for the 4 upgraded home-page overlay groups:
  1. Version survey modal (survey-modal.css + bootstrap-goodbye-and-toasts.js)
  2. Touch area config modal (touch-config.css + touch-config.js)
  3. Avatar reaction bubble (avatar-reaction-bubble.css + avatar-reaction-bubble.js)
  4. Visit cat scene & social embed window (visit-cat-scene.css + cat-scene.js, social-embed.css + social-embed.js)

Verifies Qingchuang (light), Xinghui (dark), and Blackgold (dark + data-nk-palette="blackgold")
palettes, typography (7-tier font sizes, weight <= 500, library font families), zero off-theme
colors, optical centerline alignment (<= 0.75px), Theme Studio --nts-* precedence, pointer-events
isolation, interactive flows, close transitions, and legacy-host compatibility (without neko-ui.css).
"""

from __future__ import annotations

import json
import mimetypes
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Page

from tests.static_app_parts import add_js_parts

ROOT = Path(__file__).resolve().parents[2]

UPGRADED_CSS_FILES = (
    "static/css/survey-modal.css",
    "static/css/touch-config.css",
    "static/css/avatar-reaction-bubble.css",
    "static/css/visit-cat-scene.css",
    "static/css/social-embed.css",
)

PALETTES = [
    pytest.param("light", None, id="qingchuang"),
    pytest.param("dark", None, id="xinghui"),
    pytest.param("dark", "blackgold", id="blackgold"),
]

HOME_HEAD = (
    "<link rel='stylesheet' href='/static/css/index.css'>"
    "<link rel='stylesheet' href='/static/css/dark-mode.css'>"
    "<link rel='stylesheet' href='/static/css/neko-ui.css'>"
    "<link rel='stylesheet' href='/static/css/survey-modal.css'>"
    "<link rel='stylesheet' href='/static/css/touch-config.css'>"
    "<link rel='stylesheet' href='/static/css/avatar-reaction-bubble.css'>"
    "<link rel='stylesheet' href='/static/css/visit-cat-scene.css'>"
    "<link rel='stylesheet' href='/static/css/social-embed.css'>"
    "<script src='/static/neko-ui.js'></script>"
)

LEGACY_HEAD = (
    "<link rel='stylesheet' href='/static/css/dark-mode.css'>"
    "<link rel='stylesheet' href='/static/css/touch-config.css'>"
)

READ_TOKENS_JS = """() => {
    const probe = document.createElement('div');
    document.body.appendChild(probe);
    const read = (name) => {
        probe.style.color = `var(${name})`;
        return getComputedStyle(probe).color;
    };
    const out = {};
    for (const name of [
        'surface-solid', 'surface-2', 'ink', 'ink-2', 'ink-3', 'line', 'line-strong',
        'danger', 'ok', 'warn', 'primary', 'primary-ink', 'primary-ink-base',
        'primary-soft', 'scrim', 'on-lit'
    ]) {
        out[name] = read('--nk-' + name);
    }
    probe.remove();
    return out;
}"""

AUDIT_TYPOGRAPHY_JS = """(rootSelector) => {
    const ALLOWED_SIZES = [12, 13, 15, 17, 22, 30, 42];
    const rootStyle = getComputedStyle(document.documentElement);
    const firstFamily = (v) => String(v || '').split(',')[0].trim().replace(/["']/g, '');
    const allowedFamilies = [
        '--nk-font', '--nk-font-display', '--nk-font-num',
        '--nk-font-mono', '--nk-font-voice-hand', '--nk-font-voice-round'
    ].map((name) => firstFamily(rootStyle.getPropertyValue(name))).filter(Boolean);

    const issues = [];
    const root = document.querySelector(rootSelector);
    if (!root) return [`missing root ${rootSelector}`];
    const nodes = [root, ...Array.from(root.querySelectorAll('*'))];
    for (const node of nodes) {
        if (node instanceof SVGElement) continue;
        const rect = node.getBoundingClientRect();
        if (rect.width < 1 || rect.height < 1) continue;
        const text = Array.from(node.childNodes)
            .filter((n) => n.nodeType === 3)
            .map((n) => n.textContent)
            .join('')
            .trim();
        if (!text || /^[^\\p{L}\\p{N}]+$/u.test(text)) continue;
        const cs = getComputedStyle(node);
        if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;
        const size = Math.round(parseFloat(cs.fontSize) * 10) / 10;
        const weight = Number(cs.fontWeight);
        const family = firstFamily(cs.fontFamily);
        const tag = `${node.tagName.toLowerCase()}.${String(node.className || '').trim().replace(/\\s+/g, '.')}`;
        if (!ALLOWED_SIZES.includes(size)) {
            issues.push(`${tag}「${text.slice(0, 12)}」size=${size}px not in 7-tier`);
        }
        if (weight > 500) {
            issues.push(`${tag}「${text.slice(0, 12)}」weight=${weight} > 500`);
        }
        if (allowedFamilies.length && !allowedFamilies.includes(family)) {
            issues.push(`${tag}「${text.slice(0, 12)}」family=${family} not in ${allowedFamilies.join('/')}`);
        }
    }
    return issues;
}"""

AUDIT_OFF_THEME_JS = """([rootSelector, isDark]) => {
    const parseColors = (text) => {
        const s = String(text || '');
        const out = [];
        for (const raw of (s.match(/rgba?\\([^)]*\\)/g) || [])) {
            const p = raw.replace(/rgba?\\(|\\)/g, '').replace(/\\//g, ' ').split(/[\\s,]+/).filter(Boolean).map(Number);
            out.push({ r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1, raw });
        }
        for (const raw of (s.match(/color\\(srgb\\s+[^)]*\\)/g) || [])) {
            const p = raw.replace(/color\\(srgb\\s+|\\)/g, '').replace(/\\//g, ' ').split(/[\\s,]+/).filter(Boolean).map(Number);
            out.push({ r: p[0] * 255, g: p[1] * 255, b: p[2] * 255, a: p.length > 3 ? p[3] : 1, raw });
        }
        return out;
    };
    const isOffTheme = (c) => {
        if (!(c.a >= 0.15)) return false;
        const r = c.r / 255, g = c.g / 255, b = c.b / 255;
        const max = Math.max(r, g, b), min = Math.min(r, g, b);
        const l = (max + min) / 2, d = max - min;
        if (d < 0.08) return false;
        const s = d / (1 - Math.abs(2 * l - 1));
        let h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
        h = (h * 60 + 360) % 360;
        if (isDark) {
            // Sky-blue forbidden in dark (Xinghui / Blackgold)
            return h >= 183 && h <= 215 && s >= 0.4 && l >= 0.3 && l <= 0.92;
        }
        // Gold forbidden in light (Qingchuang)
        return h >= 30 && h <= 58 && s >= 0.45 && l >= 0.35 && l <= 0.92;
    };
    const DAY_GOLD_ALLOWED = ['warn', 'status', 'dot', 'badge', 'danger'];
    const issues = [];
    const root = document.querySelector(rootSelector);
    if (!root) return [`missing root ${rootSelector}`];
    const nodes = [root, ...Array.from(root.querySelectorAll('*'))];
    for (const node of nodes) {
        if (node.tagName === 'IMG' || node.tagName === 'CANVAS' || node.tagName === 'IFRAME') continue;
        const isSvgStop = node.tagName.toLowerCase() === 'stop';
        const ownerSvg = isSvgStop ? node.closest('svg') : null;
        if (isSvgStop) {
            if (!ownerSvg) continue;
            const svgCs = getComputedStyle(ownerSvg);
            const svgRect = ownerSvg.getBoundingClientRect();
            if (svgCs.display === 'none' || svgCs.visibility === 'hidden' || svgRect.width < 1 || svgRect.height < 1) continue;
        } else {
            const rect = node.getBoundingClientRect();
            if (rect.width < 1 || rect.height < 1) continue;
        }
        const clsStr = String(typeof node.className === 'string' ? node.className : (node.className?.baseVal || ''));
        for (const pseudo of (isSvgStop ? [''] : ['', '::before', '::after'])) {
            const cs = getComputedStyle(node, pseudo || null);
            if (!isSvgStop && (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0)) continue;
            if (pseudo && (cs.content === 'none' || cs.content === 'normal')) continue;
            const key = `${node.tagName.toLowerCase()}.${clsStr}${pseudo}`;
            if (!isDark && DAY_GOLD_ALLOWED.some((w) => key.includes(w))) continue;
            const props = isSvgStop
                ? [['stopColor', cs.stopColor]]
                : [
                    ['bg', cs.backgroundColor],
                    ['img', cs.backgroundImage],
                    ['shadow', cs.boxShadow],
                    ['bt', parseFloat(cs.borderTopWidth) > 0 && cs.borderTopStyle !== 'none' ? cs.borderTopColor : ''],
                    ['bl', parseFloat(cs.borderLeftWidth) > 0 && cs.borderLeftStyle !== 'none' ? cs.borderLeftColor : ''],
                    ['outline', parseFloat(cs.outlineWidth) > 0 && cs.outlineStyle !== 'none' ? cs.outlineColor : ''],
                    ['fill', node instanceof SVGElement && cs.fill && !cs.fill.startsWith('url(') ? cs.fill : ''],
                    ['stroke', node instanceof SVGElement && cs.stroke && cs.stroke !== 'none' ? cs.stroke : ''],
                ];
            const ownText = !pseudo && Array.from(node.childNodes).some((n) => n.nodeType === 3 && n.textContent.trim());
            if (ownText || (pseudo && cs.content && cs.content !== '""')) {
                props.push(['color', cs.color]);
            }
            for (const [prop, val] of props) {
                for (const c of parseColors(val)) {
                    if (isOffTheme(c)) {
                        issues.push(`${key} ${prop}=${c.raw}`);
                    }
                }
            }
        }
    }
    return issues;
}"""


def _mount_host(
    page: Page,
    *,
    theme: str = "light",
    palette: str | None = None,
    legacy: bool = False,
    scripts: tuple[str, ...] = (),
    api_mocks: dict[str, Any] | None = None,
    viewport: dict[str, int] | None = None,
) -> None:
    mocks = api_mocks or {}
    extra_scripts = "".join(f"<script src='{src}'></script>" for src in scripts)
    head = (LEGACY_HEAD if legacy else HOME_HEAD) + extra_scripts
    body_class = "" if legacy else "subtitle-web-host nk-dialogs"
    attrs = []
    if theme == "dark":
        attrs.append("data-theme='dark'")
    if palette:
        attrs.append(f"data-nk-palette='{palette}'")
    html_attr = (" " + " ".join(attrs)) if attrs else ""

    def handler(route) -> None:
        url = urlparse(route.request.url)
        if url.path == "/host":
            html = (
                f"<!doctype html><html lang='zh-CN'{html_attr}><head><meta charset='utf-8'>{head}</head>"
                f"<body class='{body_class}'><button id='host-focus-anchor' style='position:fixed;left:4px;top:4px;pointer-events:auto;'>anchor</button></body></html>"
            )
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if url.path == "/embed_mock":
            route.fulfill(
                status=200,
                content_type="text/html; charset=utf-8",
                body="<!doctype html><html><body style='margin:0;padding:24px;font-family:sans-serif;'>Nekoverse Preview</body></html>",
            )
            return
        if url.path in mocks:
            payload = mocks[url.path]
            body = payload(route.request) if callable(payload) else payload
            route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(body))
            return
        if url.path.startswith("/static/"):
            asset = ROOT / url.path.lstrip("/")
            if asset.is_file():
                mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                route.fulfill(status=200, content_type=mime, body=asset.read_bytes())
                return
        route.fulfill(status=404, body=b"")

    page.unroute("**/*")
    page.route("**/*", handler)
    page.set_viewport_size(viewport or {"width": 1280, "height": 840})
    page.goto("http://neko.test/host", wait_until="domcontentloaded")
    page.evaluate("() => { window.t = (k, d) => (typeof d === 'string' ? d : (d && d.defaultValue) || k); }")


@pytest.mark.frontend_contract
def test_home_overlay_templates_and_css_contracts() -> None:
    index_html = (ROOT / "templates/index.html").read_text(encoding="utf-8")
    dark_idx = index_html.index("/static/css/dark-mode.css")
    ui_idx = index_html.index("/static/css/neko-ui.css")
    assert dark_idx < ui_idx

    for css_rel in UPGRADED_CSS_FILES:
        assert f"/{css_rel}" in index_html
        assert index_html.index(f"/{css_rel}") > ui_idx, f"{css_rel} must load after neko-ui.css"
        css_text = (ROOT / css_rel).read_text(encoding="utf-8")
        css_no_comments = re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)
        assert '[data-theme="dark"]' not in css_no_comments, f"{css_rel} must not contain [data-theme='dark'] overrides"

    lint_src = (ROOT / "docs/design/ui-overhaul/tools/design-lint.cjs").read_text(encoding="utf-8")
    for css_rel in UPGRADED_CSS_FILES:
        assert f"'{css_rel}'" in lint_src, f"{css_rel} must be registered in design-lint.cjs PAGE_CSS"


@pytest.mark.frontend
@pytest.mark.parametrize(("theme", "palette"), PALETTES)
def test_survey_modal_stellar_three_palettes_and_interactions(page: Page, theme: str, palette: str | None) -> None:
    _mount_host(page, theme=theme, palette=palette)
    page.evaluate(
        """() => {
            window.appState = window.appState || { dom: {} };
        }"""
    )
    add_js_parts(page, ROOT / "static/app/app-ui")
    page.wait_for_function("() => typeof window.showSurveyModal === 'function'", timeout=5000)
    tokens = page.evaluate(READ_TOKENS_JS)

    page.evaluate(
        """() => {
            window.__surveyResult = null;
            window.showSurveyModal({
                title: 'N.E.K.O v2.0 体验问卷',
                intro: '你的每一条反馈都会帮助她变得更温柔贴心。',
                questions: [
                    {
                        id: 'fav',
                        type: 'single',
                        required: true,
                        label: '这次更新里你最喜欢的部分是？',
                        options: [
                            { value: 'ui', label: '晴窗与星辉全新界面' },
                            { value: 'visit', label: '和朋友的猫猫一起串门' }
                        ]
                    },
                    {
                        id: 'scenes',
                        type: 'multi',
                        required: false,
                        label: '平时最常和她一起做什么？',
                        options: [
                            { value: 'chat', label: '日常闲聊陪伴' },
                            { value: 'study', label: '学习工作挂机' }
                        ]
                    },
                    {
                        id: 'note',
                        type: 'text',
                        required: true,
                        label: '还有什么想告诉开发团队的？',
                        placeholder: '写下你的想法…',
                        placeholder_from: 'fav',
                        placeholder_template: '关于「{label}」你最想补充哪一点？'
                    }
                ]
            }).then((res) => { window.__surveyResult = res; });
        }"""
    )
    page.wait_for_selector("#survey-modal-overlay .survey-modal-box")
    page.wait_for_timeout(450)

    # Geometry, z-index, pointer-events, tokens & nk-textarea
    info = page.evaluate(
        """() => {
            const ov = document.querySelector('#survey-modal-overlay');
            const box = ov.querySelector('.survey-modal-box');
            const ta = ov.querySelector('textarea');
            const skip = ov.querySelector('.survey-btn-skip');
            const submit = ov.querySelector('.survey-btn-submit');
            const ovCs = getComputedStyle(ov);
            const boxCs = getComputedStyle(box);
            const taCs = getComputedStyle(ta);
            const submitCs = getComputedStyle(submit);
            return {
                overlayZ: ovCs.zIndex,
                overlayPE: ovCs.pointerEvents,
                overlayBg: ovCs.backgroundColor,
                overlayBlur: ovCs.backdropFilter,
                boxBg: boxCs.backgroundColor,
                boxBorder: boxCs.borderTopColor,
                boxPE: boxCs.pointerEvents,
                taIsNk: ta.classList.contains('nk-textarea'),
                taRadius: taCs.borderTopLeftRadius,
                skipIsGhost: skip.classList.contains('nk-btn--ghost') && skip.hasAttribute('data-nk-ghost-exit'),
                submitIsPrimary: submit.classList.contains('nk-btn--primary'),
                submitBgImg: submitCs.backgroundImage,
                submitStar: getComputedStyle(submit, '::after').content,
            };
        }"""
    )
    assert info["overlayZ"] == "2147483647"
    assert info["overlayPE"] == "auto"
    assert info["overlayBg"] == tokens["scrim"]
    assert info["overlayBlur"] == "blur(6px)"
    assert info["boxBg"] == tokens["surface-solid"]
    assert info["boxBorder"] == tokens["line-strong"]
    assert info["boxPE"] == "auto"
    assert info["taIsNk"] is True
    assert info["taRadius"] == "14px"
    assert info["skipIsGhost"] is True
    assert info["submitIsPrimary"] is True
    assert "linear-gradient" in info["submitBgImg"]
    assert info["submitStar"] != "none"

    # Theme Studio --nts-* precedence
    page.evaluate("() => { document.documentElement.style.setProperty('--nts-modal-bg', 'rgb(123, 123, 123)'); }")
    assert page.evaluate("() => getComputedStyle(document.querySelector('.survey-modal-box')).backgroundColor") == "rgb(123, 123, 123)"
    page.evaluate("() => { document.documentElement.style.removeProperty('--nts-modal-bg'); }")

    # Typography & off-theme colors
    assert page.evaluate(AUDIT_TYPOGRAPHY_JS, "#survey-modal-overlay") == []
    assert page.evaluate(AUDIT_OFF_THEME_JS, ["#survey-modal-overlay", theme == "dark"]) == []

    # Validation error -> fill single/multi/text -> linked placeholder -> submit transition
    page.click(".survey-btn-submit")
    assert page.locator("#survey-modal-overlay textarea.nk-textarea.is-error").count() == 1
    page.locator("#survey-modal-overlay .survey-opt").nth(0).click()
    assert page.locator("#survey-modal-overlay textarea").get_attribute("placeholder") == "关于「晴窗与星辉全新界面」你最想补充哪一点？"
    page.locator("#survey-modal-overlay .survey-opt").nth(2).click()
    page.fill("#survey-modal-overlay textarea", "双主题动效非常柔和")
    assert page.locator("#survey-modal-overlay textarea.nk-textarea.is-error").count() == 0

    page.click(".survey-btn-submit")
    page.wait_for_function("() => window.__surveyResult !== null && !document.querySelector('#survey-modal-overlay')", timeout=3000)
    result = page.evaluate("() => window.__surveyResult")
    assert result == {
        "action": "submit",
        "answers": {"fav": "ui", "scenes": ["chat"], "note": "双主题动效非常柔和"},
    }


@pytest.mark.frontend
@pytest.mark.parametrize(("theme", "palette"), PALETTES)
def test_touch_config_stellar_three_palettes_and_interactions(page: Page, theme: str, palette: str | None) -> None:
    save_requests: list[tuple[str, Any]] = []

    def _record_touch_save(req) -> dict[str, Any]:
        save_requests.append((req.method, req.post_data_json))
        return {"success": True}

    mocks = {
        "/api/characters/catgirl/Neko/touch_set": _record_touch_save,
    }
    _mount_host(page, theme=theme, palette=palette, api_mocks=mocks)
    page.evaluate(
        """() => {
            window.lanlan_config = { lanlan_name: 'Neko', model_type: 'live2d' };
            const fakeModel = {
                internalModel: {
                    settings: {
                        hitAreas: [
                            { Id: 'HitAreaHead', Name: 'Head' },
                            { Id: 'HitAreaBody', Name: 'Body' }
                        ],
                        json: {
                            FileReferences: {
                                Motions: {
                                    Tap: [{ File: 'motions/wave.motion3.json' }, { File: 'motions/nod.motion3.json' }],
                                    Idle: [{ File: 'motions/smile.motion3.json' }]
                                },
                                Expressions: [{ Name: 'happy' }, { Name: 'shy' }, { Name: 'surprised' }]
                            }
                        }
                    }
                }
            };
            window.live2dManager = {
                modelName: 'demo_model',
                _touchSetLoadedAt: Date.now(),
                getCurrentModel: () => fakeModel,
                setupHitAreaInteraction: () => {},
                touchSet: {
                    demo_model: {
                        default: { motions: ['wave'], expressions: ['happy'] },
                        HitAreaHead: { motions: ['nod'], expressions: ['shy'] },
                        custom_demo_1: {
                            motions: ['smile'],
                            expressions: ['surprised'],
                            customArea: { id: 'custom_demo_1', type: 'rect', name: '头顶蝴蝶结', rect: { x: 0.3, y: 0.1, width: 0.4, height: 0.2 } }
                        }
                    }
                }
            };
        }"""
    )
    page.add_script_tag(url="http://neko.test/static/touch-config.js")
    page.wait_for_function("() => typeof window.touchPage_open === 'function'", timeout=5000)
    page.evaluate("() => window.touchPage_open()")
    page.wait_for_selector(".touch-config-overlay .touch-config-window", timeout=5000)
    page.wait_for_timeout(450)

    info = page.evaluate(
        """() => {
            const ov = document.querySelector('.touch-config-overlay');
            const win = ov.querySelector('.touch-config-window');
            const header = ov.querySelector('.touch-config-header');
            const closeBtn = ov.querySelector('.touch-config-close');
            const grid = ov.querySelector('.hitarea-sections-grid');
            const customBtn = ov.querySelector('.touch-custom-area-btn');
            const groupCard = ov.querySelector('.hitarea-config');
            const tableHead = ov.querySelector('.hitarea-table-head');
            const firstItem = ov.querySelector('.hitarea-item');
            const firstSelect = ov.querySelector('.multiselect-header');
            const editBtn = ov.querySelector('.hitarea-custom-actions .hitarea-icon-btn:not(.hitarea-icon-btn-danger)');
            const winRect = win.getBoundingClientRect();
            const selRect = firstSelect.getBoundingClientRect();
            const itemRect = firstItem.getBoundingClientRect();
            return {
                ovPE: getComputedStyle(ov).pointerEvents,
                winIce: win.classList.contains('nk-glass--ice'),
                winWidth: Math.round(winRect.width),
                headerSky: header.classList.contains('nk-glass--sky'),
                hasStar: !!header.querySelector('.nk-star'),
                hasCloseSvg: !!closeBtn.querySelector('svg'),
                hasLegacyCloseImg: !!closeBtn.querySelector('img'),
                hasTableHead: !!tableHead,
                gridCols: getComputedStyle(grid).gridTemplateColumns.split(' ').length,
                selectWidth: Math.round(selRect.width),
                rowHeight: Math.round(itemRect.height),
                customBtnInHeader: !!header.querySelector('.touch-custom-area-btn'),
                customBtnSecondary: customBtn.classList.contains('nk-btn--secondary') && !customBtn.classList.contains('nk-btn--tonal'),
                editBtnSecondary: !!editBtn && editBtn.classList.contains('nk-btn--secondary') && !editBtn.classList.contains('nk-btn--ghost'),
                hasEmptyToolbar: !!ov.querySelector('.touch-config-toolbar'),
                groupCardClass: groupCard.classList.contains('nk-groupcard'),
                itemNotNestedCard: !firstItem.classList.contains('nk-card'),
            };
        }"""
    )
    assert info["ovPE"] == "auto"
    assert info["winIce"] is True
    assert info["winWidth"] <= 544  # Compact tool sheet, never bloated 740px wide
    assert info["headerSky"] is True
    assert info["hasStar"] is True
    assert info["hasCloseSvg"] is True
    assert info["hasLegacyCloseImg"] is False
    assert info["hasTableHead"] is True
    assert info["gridCols"] == 2
    assert info["selectWidth"] <= 168  # Compact short picker, zero 350px hollow tubes
    assert info["rowHeight"] <= 64  # Single-line tabular row
    assert info["customBtnInHeader"] is True
    assert info["customBtnSecondary"] is True
    assert info["editBtnSecondary"] is True
    assert info["hasEmptyToolbar"] is False
    assert info["groupCardClass"] is True
    assert info["itemNotNestedCard"] is True
    tc_app_region = page.evaluate(
        """() => {
            const h = document.querySelector('.touch-config-overlay .touch-config-header');
            const c = document.querySelector('.touch-config-overlay .touch-config-close');
            const r = (el) => getComputedStyle(el).webkitAppRegion || getComputedStyle(el).appRegion || '';
            return { header: r(h), close: r(c) };
        }"""
    )
    assert tc_app_region["header"] != "drag", tc_app_region
    assert tc_app_region["close"] != "drag", tc_app_region

    # Open multiselect dropdown -> verify pawmark checkboxes & toggle chip
    first_header = page.locator(".touch-config-overlay .multiselect-header").first
    first_header.click()
    page.wait_for_selector(".custom-multiselect.active .multiselect-options")
    assert page.locator(".custom-multiselect.active .nk-pawmark").count() >= 3
    with page.expect_response("**/api/characters/catgirl/Neko/touch_set", timeout=5000) as resp_info:
        page.locator(".custom-multiselect.active .multiselect-item").nth(1).click()
    assert resp_info.value.status == 200
    assert page.locator(".custom-multiselect.active .selected-tag").count() >= 1
    assert len(save_requests) >= 1, "Expected PATCH /api/characters/catgirl/Neko/touch_set on selection toggle"
    save_method, save_payload = save_requests[-1]
    assert save_method == "PATCH", save_method
    assert save_payload.get("model_name") == "demo_model", save_payload
    assert isinstance(save_payload.get("touch_set"), dict) and "default" in save_payload["touch_set"], save_payload

    assert page.evaluate(AUDIT_TYPOGRAPHY_JS, ".touch-config-overlay") == []
    assert page.evaluate(AUDIT_OFF_THEME_JS, [".touch-config-overlay", theme == "dark"]) == []

    # Close transition removes overlay cleanly
    page.click(".touch-config-overlay .touch-config-close")
    page.wait_for_function("() => !document.querySelector('.touch-config-overlay')", timeout=3000)


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_legacy_host_without_neko_ui_renders_touch_config_cleanly(page: Page, theme: str) -> None:
    _mount_host(page, theme=theme, legacy=True)

    # Mount touch-config on legacy host (model_manager.html pattern)
    page.evaluate(
        """() => {
            window.live2dManager = {
                modelName: 'legacy_model',
                _touchSetLoadedAt: Date.now(),
                getCurrentModel: () => ({
                    internalModel: {
                        settings: {
                            hitAreas: [{ Id: 'Head', Name: 'Head' }],
                            json: { FileReferences: { Motions: { Tap: [{ File: 'motions/hi.motion3.json' }] }, Expressions: [{ Name: 'ok' }] } }
                        }
                    }
                }),
                touchSet: { legacy_model: { default: { motions: ['hi'], expressions: ['ok'] } } }
            };
        }"""
    )
    page.add_script_tag(url="http://neko.test/static/touch-config.js")
    page.wait_for_function("() => typeof window.touchPage_open === 'function'", timeout=5000)
    page.evaluate("() => window.touchPage_open()")
    page.wait_for_selector(".touch-config-overlay .touch-config-window", timeout=5000)
    touch_legacy = page.evaluate(
        """() => {
            const win = document.querySelector('.touch-config-window');
            const hdr = document.querySelector('.touch-config-header');
            return {
                winBg: getComputedStyle(win).backgroundColor,
                hdrBg: getComputedStyle(hdr).backgroundColor,
                winWidth: Math.round(win.getBoundingClientRect().width),
            };
        }"""
    )
    assert touch_legacy["winBg"] != "rgba(0, 0, 0, 0)"
    assert touch_legacy["winWidth"] >= 400


@pytest.mark.frontend
@pytest.mark.parametrize(("theme", "palette"), PALETTES)
def test_avatar_reaction_bubble_stellar_three_palettes(page: Page, theme: str, palette: str | None) -> None:
    _mount_host(page, theme=theme, palette=palette)
    page.add_script_tag(url="http://neko.test/static/avatar/avatar-reaction-bubble.js")
    page.wait_for_function("() => window.avatarReactionBubble && typeof window.avatarReactionBubble.createShellSvg === 'function'", timeout=5000)

    page.evaluate(
        """() => {
            document.querySelectorAll('#avatar-reaction-bubble').forEach((el) => el.remove());
            const b = document.createElement('div');
            b.id = 'avatar-reaction-bubble';
            b.className = 'avatar-reaction-bubble nk is-visible';
            b.dataset.theme = 'thinking';
            b.dataset.phase = 'thinking';
            b.dataset.side = 'right';
            b.style.left = '360px';
            b.style.top = '180px';
            b.innerHTML = `
                <div class="avatar-reaction-bubble-frame">
                    <div class="avatar-reaction-bubble-shell">${window.avatarReactionBubble.createShellSvg('test')}</div>
                    <div class="avatar-reaction-bubble-stage">
                        <div class="avatar-reaction-bubble-mascot"></div>
                        <span class="avatar-reaction-bubble-content nk-voice">在想事情…</span>
                    </div>
                </div>
            `;
            document.body.appendChild(b);
        }"""
    )
    page.wait_for_timeout(300)

    info = page.evaluate(
        """() => {
            const b = document.querySelector('#avatar-reaction-bubble');
            const shell = b.querySelector('.avatar-reaction-bubble-shell');
            const wideSvg = shell.querySelector('.avatar-reaction-bubble-svg--wide');
            const artSvg = shell.querySelector('.avatar-reaction-bubble-svg--art');
            const content = b.querySelector('.avatar-reaction-bubble-content');
            const bCs = getComputedStyle(b);
            const sCs = getComputedStyle(shell);
            const cCs = getComputedStyle(content);
            return {
                pointerEvents: bCs.pointerEvents,
                shellTransform: sCs.transform,
                wideVisible: getComputedStyle(wideSvg).display === 'block',
                artHidden: getComputedStyle(artSvg).display === 'none',
                earCount: wideSvg.querySelectorAll('.avatar-reaction-bubble-ear-inner').length,
                sparkleCount: wideSvg.querySelectorAll('.avatar-reaction-bubble-sparkle').length,
                whiskerCount: wideSvg.querySelectorAll('.avatar-reaction-bubble-whisker').length,
                fontSize: parseFloat(cCs.fontSize),
                fontWeight: Number(cCs.fontWeight),
                fontHand: cCs.fontFamily,
            };
        }"""
    )
    assert info["pointerEvents"] == "none"
    assert info["shellTransform"] == "matrix(-1, 0, 0, 1, 0, 0)"
    assert info["wideVisible"] is True
    assert info["artHidden"] is True
    assert info["earCount"] == 2
    assert info["sparkleCount"] == 2
    assert info["whiskerCount"] == 1
    assert info["fontSize"] == 17.0
    assert info["fontWeight"] <= 500

    # PNGTuber avatar switches .nk-voice to rounded font
    page.evaluate("() => { document.body.setAttribute('data-nk-avatar', 'pngtuber'); }")
    round_family = page.evaluate("() => getComputedStyle(document.querySelector('.avatar-reaction-bubble-content')).fontFamily")
    assert round_family != info["fontHand"]
    page.evaluate("() => { document.body.removeAttribute('data-nk-avatar'); }")

    # Theme Studio --nts-ai-bubble-bg override flows directly into SVG gradient stops
    page.evaluate("() => { document.documentElement.style.setProperty('--nts-ai-bubble-bg', 'rgb(99, 99, 99)'); }")
    stops = page.evaluate(
        """() => {
            const top = document.querySelector('.avatar-reaction-bubble-svg--wide .avatar-reaction-bubble-stop-top');
            const bot = document.querySelector('.avatar-reaction-bubble-svg--wide .avatar-reaction-bubble-stop-bottom');
            return [getComputedStyle(top).stopColor, getComputedStyle(bot).stopColor];
        }"""
    )
    assert stops == ["rgb(99, 99, 99)", "rgb(99, 99, 99)"]
    page.evaluate("() => { document.documentElement.style.removeProperty('--nts-ai-bubble-bg'); }")

    assert page.evaluate(AUDIT_TYPOGRAPHY_JS, "#avatar-reaction-bubble") == []
    assert page.evaluate(AUDIT_OFF_THEME_JS, ["#avatar-reaction-bubble", theme == "dark"]) == []

    # Negative check: off-theme SVG gradient stop color (both rgb() and color-mix() -> color(srgb ...)) must be caught
    bad_color = "rgb(36, 170, 244)" if theme == "dark" else "rgb(255, 200, 60)"
    for bad_expr in (bad_color, f"color-mix(in srgb, {bad_color} 100%, white)"):
        page.evaluate(
            "(c) => { document.querySelector('.avatar-reaction-bubble-svg--wide .avatar-reaction-bubble-stop-top').style.stopColor = c; }",
            bad_expr,
        )
        neg_issues = page.evaluate(AUDIT_OFF_THEME_JS, ["#avatar-reaction-bubble", theme == "dark"])
        assert any("stopColor" in item for item in neg_issues), (bad_expr, neg_issues)
    page.evaluate("() => { document.querySelector('.avatar-reaction-bubble-svg--wide .avatar-reaction-bubble-stop-top').style.stopColor = ''; }")

    # Small scaled avatar: thinking text scales down and stays within shell bounds
    tiny_check = page.evaluate(
        """() => {
            const b = document.querySelector('#avatar-reaction-bubble');
            const prevW = b.style.getPropertyValue('--bubble-width');
            const prevH = b.style.getPropertyValue('--bubble-height');
            b.style.setProperty('--bubble-width', '54px');
            b.style.setProperty('--bubble-height', '34px');
            const shell = b.querySelector('.avatar-reaction-bubble-shell').getBoundingClientRect();
            const content = b.querySelector('.avatar-reaction-bubble-content');
            const cr = content.getBoundingClientRect();
            const fs = parseFloat(getComputedStyle(content).fontSize);
            b.style.setProperty('--bubble-width', prevW || '248px');
            b.style.setProperty('--bubble-height', prevH || '128px');
            return { fits: cr.left >= shell.left - 1 && cr.right <= shell.right + 1, fs };
        }"""
    )
    assert tiny_check["fits"] is True and tiny_check["fs"] < 12, tiny_check

    # Emotion switch to happy/angry/surprised switches to plump art SVG & keeps valid theme accents
    for emotion in ("happy", "angry", "surprised"):
        page.evaluate("(em) => { const b = document.querySelector('#avatar-reaction-bubble'); b.dataset.theme = em; b.dataset.phase = 'emotion-ready'; b.classList.add('has-emotion-art'); }", emotion)
        art_visible = page.evaluate("() => getComputedStyle(document.querySelector('.avatar-reaction-bubble-svg--art')).display === 'block'")
        assert art_visible is True
        assert page.evaluate(AUDIT_OFF_THEME_JS, ["#avatar-reaction-bubble", theme == "dark"]) == []

    # Stage must match capped shell bounds on both oversized and undersized frames (wide & emotion-art)
    stage_alignment = page.evaluate(
        """() => {
            const b = document.querySelector('#avatar-reaction-bubble');
            const shell = b.querySelector('.avatar-reaction-bubble-shell');
            const stage = b.querySelector('.avatar-reaction-bubble-stage');
            const samples = [];
            for (const [w, h, art, side] of [
                ['380px', '220px', false, 'left'],
                ['380px', '220px', true, 'right'],
                ['140px', '90px', false, 'left'],
                ['140px', '90px', true, 'right'],
            ]) {
                b.style.setProperty('--bubble-width', w);
                b.style.setProperty('--bubble-height', h);
                b.dataset.side = side;
                b.classList.toggle('has-emotion-art', art);
                const sr = shell.getBoundingClientRect();
                const tr = stage.getBoundingClientRect();
                samples.push({
                    w, h, art, side,
                    dx: Math.abs(tr.left - sr.left),
                    dy: Math.abs(tr.top - sr.top),
                    dw: Math.abs(tr.width - sr.width),
                    dh: Math.abs(tr.height - sr.height),
                    shellW: Math.round(sr.width),
                });
            }
            return samples;
        }"""
    )
    for sample in stage_alignment:
        assert sample["dx"] <= 1 and sample["dy"] <= 1 and sample["dw"] <= 1 and sample["dh"] <= 1, sample
        if sample["w"] == "380px":
            assert sample["shellW"] <= (216 if sample["art"] else 248), sample
        else:
            assert sample["shellW"] <= 140, sample


@pytest.mark.frontend
@pytest.mark.parametrize(("theme", "palette"), PALETTES)
def test_visit_cat_scene_and_social_embed_stellar_three_palettes(page: Page, theme: str, palette: str | None) -> None:
    _mount_host(page, theme=theme, palette=palette)
    tokens = page.evaluate(READ_TOKENS_JS)

    page.add_script_tag(url="http://neko.test/static/avatar/avatar-ui-icons.js")
    page.add_script_tag(url="http://neko.test/static/visit/cat-scene.js")
    page.add_script_tag(url="http://neko.test/static/social-embed.js")
    page.wait_for_function("() => typeof window.openSocialEmbed === 'function'", timeout=5000)

    # Activate Visit Cat Scene via authentic visit_state_change event
    page.evaluate(
        """() => {
            window.dispatchEvent(new CustomEvent('neko-visit-display-state', {
                detail: {
                    type: 'visit_state_change',
                    visit_id: 'visitDemo0123456789012',
                    cat_scene: 2,
                    action: 'started',
                    self_asset: 'dev_neko',
                    peer_asset: 'yui_neko'
                }
            }));
            const scene = document.querySelector('#neko-visit-cat-scene');
            if (scene) {
                scene.querySelectorAll('.neko-visit-cat-card, .neko-visit-cat-card-heading').forEach((el, idx) => {
                    el.hidden = false;
                    el.style.left = idx % 2 === 0 ? '38%' : '62%';
                    el.style.top = '48%';
                });
            }
        }"""
    )
    page.wait_for_selector("#neko-visit-cat-scene:not([hidden]) .neko-visit-cat-toolbar", timeout=5000)
    page.wait_for_timeout(350)

    cat_info = page.evaluate(
        """() => {
            const root = document.querySelector('#neko-visit-cat-scene');
            const layer = root.querySelector('.neko-visit-cat-world-layer');
            const toolbar = root.querySelector('.neko-visit-cat-toolbar');
            const owner = root.querySelector('.neko-visit-cat-owner');
            const dot = root.querySelector('.neko-visit-cat-dot');
            const title = root.querySelector('.neko-visit-cat-title');
            const sep = root.querySelector('.neko-visit-cat-sep');
            const status = root.querySelector('.neko-visit-cat-status');
            const retBtn = root.querySelector('.neko-visit-cat-return');
            const retLabel = retBtn.querySelector('span:last-child');
            const cy = (el) => {
                const r = el.getBoundingClientRect();
                return r.top + r.height / 2;
            };
            const centers = [cy(dot), cy(title), cy(sep), cy(status), cy(retBtn), cy(retLabel)];
            const tbRect = toolbar.getBoundingClientRect();
            return {
                rootPE: getComputedStyle(root).pointerEvents,
                layerPE: getComputedStyle(layer).pointerEvents,
                toolbarPE: getComputedStyle(toolbar).pointerEvents,
                toolbarSky: toolbar.classList.contains('nk-glass--sky'),
                toolbarHeight: Math.round(tbRect.height),
                toolbarWidth: Math.round(tbRect.width),
                maxCenterDelta: Math.max(...centers) - Math.min(...centers),
                ownerFontSize: parseFloat(getComputedStyle(owner).fontSize),
                retBtnSec: retBtn.classList.contains('nk-btn--secondary') && retBtn.classList.contains('nk-btn--sm'),
                hasReturnIcon: !!retBtn.querySelector('svg.neko-visit-cat-return-icon[data-nk-icon="return"] > path'),
            };
        }"""
    )
    assert cat_info["rootPE"] == "none"
    assert cat_info["layerPE"] == "none"
    assert cat_info["toolbarPE"] == "auto"
    assert cat_info["toolbarSky"] is True
    assert cat_info["toolbarHeight"] <= 52
    assert cat_info["toolbarWidth"] <= 400
    assert cat_info["maxCenterDelta"] <= 0.75, f"Visit toolbar optical centerline delta too large: {cat_info['maxCenterDelta']}px"
    assert cat_info["ownerFontSize"] == 12.0
    assert cat_info["retBtnSec"] is True
    assert cat_info["hasReturnIcon"] is True
    assert page.evaluate(AUDIT_TYPOGRAPHY_JS, "#neko-visit-cat-scene") == []
    assert page.evaluate(AUDIT_OFF_THEME_JS, ["#neko-visit-cat-scene", theme == "dark"]) == []

    # Narrow 320px viewport with long Russian labels: title shrinks/ellipsizes without overlapping return button
    page.set_viewport_size({"width": 320, "height": 640})
    narrow_cat = page.evaluate(
        """() => {
            const title = document.querySelector('.neko-visit-cat-title');
            const retBtn = document.querySelector('.neko-visit-cat-return');
            const retLabel = retBtn.querySelector('span:last-child');
            const origTitle = title.textContent;
            const origRet = retLabel.textContent;
            title.textContent = 'Кошачий визит';
            retLabel.textContent = 'Вернуться к модели';
            const tr = title.getBoundingClientRect();
            const rr = retBtn.getBoundingClientRect();
            title.textContent = origTitle;
            retLabel.textContent = origRet;
            return { titleRight: tr.right, retLeft: rr.left, noOverlap: tr.right <= rr.left + 1 };
        }"""
    )
    page.set_viewport_size({"width": 1280, "height": 820})
    assert narrow_cat["noOverlap"] is True, narrow_cat

    # Open Social Embed Window
    opened = page.evaluate("() => window.openSocialEmbed('http://neko.test/embed_mock')")
    assert opened is True
    page.wait_for_selector("#neko-social-embed-backdrop .neko-social-embed-window", timeout=5000)
    page.wait_for_timeout(350)

    # Replacing during non-immediate leave animation must clean up the leaving node immediately
    reopen_counts = page.evaluate(
        """() => {
            window.closeSocialEmbed(false);
            window.openSocialEmbed('http://neko.test/embed_mock?v=2');
            return {
                backdrops: document.querySelectorAll('.neko-social-embed-backdrop').length,
                iframes: document.querySelectorAll('.neko-social-embed-iframe').length,
            };
        }"""
    )
    assert reopen_counts == {"backdrops": 1, "iframes": 1}, reopen_counts

    embed_info = page.evaluate(
        """() => {
            const bd = document.querySelector('#neko-social-embed-backdrop');
            const win = bd.querySelector('.neko-social-embed-window');
            const bar = bd.querySelector('.neko-social-embed-titlebar');
            const dot = bd.querySelector('.neko-social-embed-dot');
            const closeBtn = bd.querySelector('.neko-social-embed-close');
            const frame = bd.querySelector('.neko-social-embed-iframe');
            const handle = bd.querySelector('.neko-social-embed-resize-e');
            return {
                bdPE: getComputedStyle(bd).pointerEvents,
                winPE: getComputedStyle(win).pointerEvents,
                framePE: getComputedStyle(frame).pointerEvents,
                handlePE: getComputedStyle(handle).pointerEvents,
                winBg: getComputedStyle(win).backgroundColor,
                barSky: bar.classList.contains('nk-glass--sky'),
                dotMask: getComputedStyle(dot).maskImage || getComputedStyle(dot).webkitMaskImage,
                closeSvg: !!closeBtn.querySelector('svg'),
                closeWinbtn: closeBtn.classList.contains('nk-winbtn--close'),
            };
        }"""
    )
    assert embed_info["bdPE"] == "none"
    assert embed_info["winPE"] == "auto"
    assert embed_info["framePE"] == "auto"
    assert embed_info["handlePE"] == "auto"
    assert embed_info["winBg"] == tokens["surface-solid"]
    assert embed_info["barSky"] is True
    assert embed_info["dotMask"] != "none"
    assert embed_info["closeSvg"] is True
    assert embed_info["closeWinbtn"] is True
    embed_app_region = page.evaluate(
        """() => {
            const b = document.querySelector('#neko-social-embed-backdrop .neko-social-embed-titlebar');
            const c = document.querySelector('#neko-social-embed-backdrop .neko-social-embed-close');
            const r = (el) => getComputedStyle(el).webkitAppRegion || getComputedStyle(el).appRegion || '';
            return { bar: r(b), close: r(c) };
        }"""
    )
    assert embed_app_region["bar"] != "drag", embed_app_region
    assert embed_app_region["close"] != "drag", embed_app_region
    assert page.evaluate(AUDIT_TYPOGRAPHY_JS, "#neko-social-embed-backdrop") == []
    assert page.evaluate(AUDIT_OFF_THEME_JS, ["#neko-social-embed-backdrop", theme == "dark"]) == []

    # Escape closes embed with smooth leave transition
    page.keyboard.press("Escape")
    page.wait_for_function("() => !document.querySelector('.neko-social-embed-backdrop')", timeout=3000)
