"""Stellar Window (Qingchuang & Xinghui) contract tests for /live2d_parameter_editor."""

from __future__ import annotations

import json
import mimetypes
import re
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

MOCK_MODELS = {
    "success": True,
    "models": [
        {
            "name": "mao_pro",
            "display_name": "小猫娘 Mao Pro",
            "path": "/static/mao_pro/mao_pro.model3.json",
        },
        {
            "name": "yui_stellar",
            "display_name": "星辉测试形象 Yui",
            "path": "/static/yui_stellar/yui.model3.json",
        },
    ],
}

MOCK_PARAMETERS = {
    "success": True,
    "parameter_groups": {
        "Eye": {"name": "Eye"},
        "Mouth": {"name": "Mouth"},
        "Face": {"name": "Face"},
        "Hair": {"name": "Hair"},
    },
    "parameters": [
        {"id": "ParamEyeLOpen", "name": "Eye L_Open", "groupId": "Eye"},
        {"id": "ParamEyeROpen", "name": "Eye R_Open", "groupId": "Eye"},
        {"id": "ParamEyeLSmile", "name": "Eye L_Smile", "groupId": "Eye"},
        {"id": "ParamMouthForm", "name": "Mouth_Form", "groupId": "Mouth"},
        {"id": "ParamMouthOpenY", "name": "Mouth_Open_Y", "groupId": "Mouth"},
        {"id": "ParamBlush", "name": "Blush", "groupId": "Face"},
        {"id": "ParamHairFront", "name": "Hair_Front", "groupId": "Hair"},
        {"id": "ParamHairSide", "name": "Hair_Side", "groupId": "Hair"},
    ],
}

MOCK_MODEL_CONFIG = {
    "Version": 3,
    "FileReferences": {
        "Moc": "mao_pro.moc3",
        "Textures": [],
    },
}

MOCK_LIVE2D_MANAGER_PATCH = """() => {
    const paramDefs = [
        { id: 'ParamEyeLOpen', min: 0, max: 1, defaultValue: 1, value: 0.85 },
        { id: 'ParamEyeROpen', min: 0, max: 1, defaultValue: 1, value: 1 },
        { id: 'ParamEyeLSmile', min: 0, max: 1, defaultValue: 0, value: 0.35 },
        { id: 'ParamMouthForm', min: -1, max: 1, defaultValue: 0, value: 0.4 },
        { id: 'ParamMouthOpenY', min: 0, max: 1, defaultValue: 0, value: 0.2 },
        { id: 'ParamBlush', min: 0, max: 1, defaultValue: 0, value: 0.5 },
        { id: 'ParamHairFront', min: -1, max: 1, defaultValue: 0, value: 0.15 },
        { id: 'ParamHairSide', min: -1, max: 1, defaultValue: 0, value: -0.1 },
    ];
    const values = paramDefs.map((p) => p.value);
    const virtualIndexes = new Map();
    const coreModel = {
        parameters: {
            ids: paramDefs.map((p) => p.id),
            minimumValues: paramDefs.map((p) => p.min),
            maximumValues: paramDefs.map((p) => p.max),
            defaultValues: paramDefs.map((p) => p.defaultValue),
        },
        getParameterCount() { return paramDefs.length; },
        getParameterIndex(id) {
            const idx = paramDefs.findIndex((p) => p.id === id);
            if (idx >= 0) return idx;
            // Mirror Cubism 4: unknown CDI ids allocate a non-negative virtual index >= parameterCount.
            if (!virtualIndexes.has(id)) {
                virtualIndexes.set(id, paramDefs.length + virtualIndexes.size);
            }
            return virtualIndexes.get(id);
        },
        getParameterValueByIndex(index) { return values[index]; },
        getParameterDefaultValueByIndex(index) { return paramDefs[index]?.defaultValue ?? 0; },
        setParameterValueByIndex(index, val) { values[index] = Number(val); },
    };
    const fakeModel = {
        x: 780,
        y: 410,
        scale: { x: 0.45, y: 0.45 },
        internalModel: { coreModel },
    };
    window.__stellarMockCoreValues = values;
    window.__stellarSavedPrefs = [];
    window.live2dManager = Object.assign(window.live2dManager || {}, {
        pixi_app: { stage: {}, renderer: {} },
        effectiveModelParameters: { ParamEyeLOpen: 0.85, ParamBlush: 0.5 },
        async initPIXI() { return this.pixi_app; },
        async loadUserPreferences() { return []; },
        async loadModel() { this._currentModel = fakeModel; return fakeModel; },
        getCurrentModel() { return this._currentModel || fakeModel; },
        _buildModelParameterCatalog() {
            return paramDefs.map((p, index) => ({
                index,
                id: p.id,
                key: p.id,
                defaultValue: p.defaultValue,
            }));
        },
        _normalizeModelParameters(_cm, params) { return { ...(params || {}) }; },
        _resolveModelParameterKey(_cm, id) {
            const idx = paramDefs.findIndex((p) => p.id === id);
            return idx >= 0 ? { idx, key: id } : null;
        },
        _isEyeBlinkParamId() { return false; },
        async saveUserPreferences(path, position, scale, parameters, _a, _b, mode) {
            window.__stellarSavedPrefs.push({ path, position, scale, parameters: { ...parameters }, mode });
            return true;
        },
    });
}"""


def _mount_editor(
    page: Page,
    *,
    theme: str = "light",
    palette: str | None = None,
    viewport: tuple[int, int] = (1280, 820),
    load_first_model: bool = False,
    settle_ms: int = 180,
) -> list[dict]:
    html = TEMPLATES.get_template("live2d_parameter_editor.html").render(
        static_asset_version="stellar-test",
    )
    saved_file_requests: list[dict] = []

    def route_handler(route):
        url = urlparse(route.request.url)
        path = url.path
        if path == "/live2d_parameter_editor":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if path.startswith("/static/"):
            if path.endswith(".model3.json"):
                route.fulfill(
                    status=200,
                    content_type="application/json; charset=utf-8",
                    body=json.dumps(MOCK_MODEL_CONFIG),
                )
                return
            # Avoid heavy Live2D / PIXI engine startup during zero-backend contract tests.
            if path in (
                "/static/libs/live2dcubismcore.min.js",
                "/static/libs/live2d.min.js",
                "/static/libs/pixi.min.js",
                "/static/libs/index.min.js",
                "/static/live2d/live2d-init.js",
            ):
                route.fulfill(status=200, content_type="application/javascript; charset=utf-8", body=b"/* mocked */")
                return
            asset = ROOT / path.lstrip("/")
            if asset.is_file():
                mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                if mime.startswith("text/") or mime in ("application/javascript", "application/json", "image/svg+xml"):
                    mime = f"{mime}; charset=utf-8"
                route.fulfill(status=200, content_type=mime, body=asset.read_bytes())
                return
            route.fulfill(status=404, body=b"")
            return

        if path == "/api/live2d/models":
            payload = MOCK_MODELS
        elif path.startswith("/api/live2d/model_parameters/"):
            payload = MOCK_PARAMETERS
        elif path.startswith("/api/live2d/model_files/"):
            payload = {"success": True, "files": ["mao_pro.model3.json"]}
        elif path.startswith("/api/live2d/save_model_parameters/"):
            try:
                saved_file_requests.append(json.loads(route.request.post_data or "{}"))
            except Exception:
                saved_file_requests.append({})
            payload = {"success": True}
        elif path == "/api/config/steam_language":
            payload = {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "CN",
                "is_mainland_china": True,
            }
        else:
            payload = {"success": True, "ok": True}

        route.fulfill(
            status=200,
            content_type="application/json; charset=utf-8",
            body=json.dumps(payload, ensure_ascii=False),
        )

    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    page.add_init_script(
        f"""
        localStorage.setItem('neko-dark-mode', {json.dumps('true' if theme == 'dark' else 'false')});
        localStorage.setItem('i18nextLng', 'zh-CN');
        localStorage.setItem('neko_tutorial_parameter_editor', 'true');
        """
    )
    page.route("**/*", route_handler)
    page.goto("http://neko.test/live2d_parameter_editor", wait_until="domcontentloaded")
    page.wait_for_function("() => !window.i18next || window.i18next.isInitialized", timeout=10000)
    page.wait_for_function(
        "() => document.querySelectorAll('#model-select option').length >= 2",
        timeout=10000,
    )
    page.evaluate(MOCK_LIVE2D_MANAGER_PATCH)

    if palette:
        page.evaluate("(id) => window.nekoTheme && window.nekoTheme.palettes && window.nekoTheme.palettes.set(id)", palette)
    elif theme == "dark":
        page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
    else:
        page.evaluate("() => document.documentElement.removeAttribute('data-theme')")

    if load_first_model:
        page.locator("#model-select-btn").click()
        page.wait_for_selector(".nk-select__menu .nk-select__option")
        page.locator(".nk-select__menu .nk-select__option").first.click()
        page.wait_for_selector(".parameter-group:not(.parameter-group-empty) .parameter-slider.nk-slider")

    if settle_ms > 0:
        page.wait_for_timeout(settle_ms)
    return saved_file_requests


def _audit_typography_and_theme(page: Page, *, theme: str) -> dict:
    return page.evaluate(
        """(isDark) => {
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

            const bodyFont = first(getComputedStyle(document.body).fontFamily);
            const titleNode = document.querySelector('.nk-page-header__title');
            const titleFont = titleNode ? first(getComputedStyle(titleNode).fontFamily) : null;
            const fontIssues = [];
            const colorIssues = [];
            let maxWeight = 0;

            for (const node of [document.body, ...Array.from(document.body.querySelectorAll('*'))]) {
                if (['SCRIPT', 'STYLE', 'LINK', 'IMG', 'CANVAS'].includes(node.tagName)) continue;
                const rect = node.getBoundingClientRect();
                if (rect.width < 1 || rect.height < 1) continue;
                const cs = getComputedStyle(node);
                if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;

                const ownText = Array.from(node.childNodes)
                    .filter((n) => n.nodeType === 3)
                    .map((n) => n.textContent)
                    .join('')
                    .trim();
                const isTextControl = node.tagName === 'INPUT' && node.type !== 'range' && node.type !== 'hidden';
                if ((ownText && !/^[^\\p{L}\\p{N}]+$/u.test(ownText) && !(node instanceof SVGElement)) || isTextControl) {
                    const family = first(cs.fontFamily);
                    const size = Math.round(parseFloat(cs.fontSize) * 10) / 10;
                    const weight = Number(cs.fontWeight);
                    if (weight > maxWeight) maxWeight = weight;
                    const issues = [];
                    if (!allowedFonts.includes(family)) issues.push(`font=${family}`);
                    if (!allowedSizes.includes(size)) issues.push(`size=${size}px`);
                    if (weight > 500) issues.push(`weight=${weight}`);
                    if (issues.length) {
                        fontIssues.push(`${node.tagName.toLowerCase()}.${String(node.className || '').trim()}: ${issues.join(', ')} (${(ownText || node.value || '').slice(0, 12)})`);
                    }
                }

                for (const pseudo of ['', '::before', '::after']) {
                    const pcs = getComputedStyle(node, pseudo || null);
                    if (pcs.display === 'none' || pcs.visibility === 'hidden' || Number(pcs.opacity) === 0) continue;
                    if (pseudo && (pcs.content === 'none' || pcs.content === 'normal')) continue;
                    const cls = (typeof node.className === 'string' ? node.className : '')
                        .split(/\\s+/).filter(Boolean).slice(0, 2).join('.');
                    const key = `${node.tagName.toLowerCase()}${node.id ? '#' + node.id : ''}${cls ? '.' + cls : ''}${pseudo}`;
                    const check = (prop, value) => {
                        for (const c of parseColors(value)) {
                            if (!isOffTheme(c)) continue;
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
        theme == "dark",
    )


@pytest.mark.frontend_contract
def test_live2d_parameter_editor_static_shell_and_token_contracts() -> None:
    html = (ROOT / "templates/live2d_parameter_editor.html").read_text(encoding="utf-8")
    css = (ROOT / "static/css/live2d_parameter_editor.css").read_text(encoding="utf-8")

    assert "/static/css/dark-mode.css" not in html
    assert "/static/css/neko-ui.css" in html
    assert "/static/css/window_controls.css" in html
    assert "/static/css/neko-page.css" in html
    assert "/static/neko-ui.js" in html
    assert "/static/theme-manager.js" in html
    assert "/static/js/window_controls.js" in html
    assert re.search(r'<body[^>]*class="[^"]*\bnk\b[^"]*\bnk-standalone-page\b', html)
    assert "nk-page-header" in html
    assert "neko-window-controls" in html
    assert 'id="parameter-category-bar"' in html
    assert 'id="parameter-category-all"' in html

    css_no_comments = re.sub(r"/\*[\s\S]*?\*/", "", css)
    assert '@import url(' not in css_no_comments
    assert '[data-theme="dark"]' not in css_no_comments
    assert "Comic Neue" not in css_no_comments
    assert "forced-colors: active" in css_no_comments


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("load_model", [False, True])
def test_live2d_parameter_editor_typography_and_theme_tokens(
    page: Page,
    theme: str,
    load_model: bool,
) -> None:
    _mount_editor(page, theme=theme, load_first_model=load_model)
    result = _audit_typography_and_theme(page, theme=theme)
    assert result["bodyFontMatches"] is True
    assert result["titleFontMatches"] is True
    assert result["maxWeight"] <= 500
    assert result["fontIssues"] == []
    assert result["colorIssues"] == []


@pytest.mark.frontend
def test_live2d_parameter_editor_responds_to_blackgold_palette_override(page: Page) -> None:
    _mount_editor(page, theme="dark", load_first_model=True)
    xinghui = page.evaluate(
        """() => {
            const root = getComputedStyle(document.documentElement);
            const dock = getComputedStyle(document.getElementById('sidebar'));
            return {
                litA: root.getPropertyValue('--nk-lit-a').trim(),
                skyA: root.getPropertyValue('--nk-sky-a').trim(),
                dockBg: dock.backgroundColor,
            };
        }"""
    )
    page.evaluate("() => window.nekoTheme.palettes.set('blackgold')")
    page.wait_for_timeout(120)
    blackgold = page.evaluate(
        """() => {
            const root = getComputedStyle(document.documentElement);
            const dock = getComputedStyle(document.getElementById('sidebar'));
            return {
                litA: root.getPropertyValue('--nk-lit-a').trim(),
                skyA: root.getPropertyValue('--nk-sky-a').trim(),
                dockBg: dock.backgroundColor,
                theme: document.documentElement.getAttribute('data-theme'),
                palette: document.documentElement.getAttribute('data-nk-palette'),
            };
        }"""
    )
    assert blackgold["theme"] == "dark"
    assert blackgold["palette"] == "blackgold"
    assert blackgold["skyA"] != xinghui["skyA"]
    assert blackgold["litA"] != xinghui["litA"]
    assert blackgold["dockBg"] != xinghui["dockBg"]

    audit = _audit_typography_and_theme(page, theme="dark")
    assert audit["maxWeight"] <= 500
    assert audit["fontIssues"] == []
    assert audit["colorIssues"] == []


@pytest.mark.frontend
def test_live2d_parameter_editor_controls_sliders_groups_reset_and_save(page: Page) -> None:
    saved_file_requests = _mount_editor(page, theme="light", load_first_model=False)

    # Before selecting a model: disabled primary button is unlit with no star corner, and easter egg collapses/expands.
    initial = page.evaluate(
        """() => {
            const save = document.getElementById('save-btn');
            const back = document.getElementById('backToMainBtn');
            const winControls = document.querySelector('.neko-window-controls');
            const saveStyle = getComputedStyle(save);
            const saveAfter = getComputedStyle(save, '::after');
            return {
                saveDisabled: save.disabled,
                saveBgImg: saveStyle.backgroundImage,
                saveStarDisplay: saveAfter.display,
                backIsGhostInHeader: back.classList.contains('nk-btn--ghost') && Boolean(back.closest('.nk-page-header')),
                winControlsTransparent: getComputedStyle(winControls).backgroundColor === 'rgba(0, 0, 0, 0)',
            };
        }"""
    )
    assert initial == {
        "saveDisabled": True,
        "saveBgImg": "none",
        "saveStarDisplay": "none",
        "backIsGhostInHeader": True,
        "winControlsTransparent": True,
    }

    # Open NekoUI.createSelect model dropdown and verify downward placement + settled hit-test.
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    dropdown_check = page.evaluate(
        """async () => {
            const trigger = document.getElementById('model-select-btn').getBoundingClientRect();
            const menu = document.querySelector('.nk-select__menu');
            const animName = getComputedStyle(menu).animationName;
            if (typeof menu.getAnimations === 'function') {
                await Promise.all(menu.getAnimations().map((a) => a.finished.catch(() => {})));
            }
            const menuRect = menu.getBoundingClientRect();
            const firstOpt = menu.querySelector('.nk-select__option');
            const optRect = firstOpt.getBoundingClientRect();
            const hit = document.elementFromPoint(optRect.left + optRect.width / 2, optRect.top + optRect.height / 2);
            return {
                placement: menu.getAttribute('data-nk-placement'),
                belowTrigger: menuRect.top >= trigger.bottom,
                animName,
                hitOption: Boolean(hit && firstOpt.contains(hit)),
            };
        }"""
    )
    assert dropdown_check["placement"] == "down"
    assert dropdown_check["belowTrigger"] is True
    assert "nk-dropdown-in" in dropdown_check["animName"]
    assert dropdown_check["hitOption"] is True

    # Pick first model -> category chip bar opens, default part focuses 眼睛 (3..8 params), save button lights up.
    page.locator(".nk-select__menu .nk-select__option").first.click()
    page.wait_for_selector("#parameter-category-bar:not([hidden]) .l2d-category-chip[aria-selected='true']")
    page.wait_for_timeout(120)

    loaded_state = page.evaluate(
        """() => {
            const root = getComputedStyle(document.documentElement);
            const firstFont = (v) => String(v).split(',')[0].trim().replace(/["']/g, '');
            const list = document.getElementById('parameters-list');
            const categoryBar = document.getElementById('parameter-category-bar');
            const headerTitle = document.querySelector('.parameters-list-header-text');
            const partChips = Array.from(document.querySelectorAll('#parameter-category-tabs .l2d-category-chip'));
            const activeChip = categoryBar.querySelector('.l2d-category-chip[aria-selected="true"]');
            const visibleGroups = Array.from(document.querySelectorAll('.parameter-group:not(.parameter-group-empty)'))
                .filter((g) => !g.hidden);
            const visibleItems = visibleGroups.flatMap((g) => Array.from(g.querySelectorAll('.parameter-item')));
            const modifiedItem = visibleItems[0];
            const unmodifiedItem = visibleItems[1];
            const firstSlider = modifiedItem.querySelector('.parameter-slider.nk-slider');
            const firstName = modifiedItem.querySelector('.parameter-name');
            const firstInput = modifiedItem.querySelector('.parameter-input');
            const modifiedReset = modifiedItem.querySelector('.btn-reset');
            const unmodifiedReset = unmodifiedItem.querySelector('.btn-reset');
            const save = document.getElementById('save-btn');
            const resetAll = document.getElementById('reset-all-btn');
            const primaries = document.querySelectorAll('.nk-btn--primary');
            const nameCs = getComputedStyle(firstName);
            const inputCs = getComputedStyle(firstInput);
            const numFont = firstFont(root.getPropertyValue('--nk-font-num'));
            return {
                categoryBarVisible: !categoryBar.hidden,
                idleHeaderHidden: headerTitle.hidden,
                chipLabels: partChips.map((c) => c.textContent.trim()),
                activeCategory: activeChip ? activeChip.dataset.category : null,
                isSingleCategory: list.classList.contains('is-single-category'),
                visibleGroupCount: visibleGroups.length,
                visibleGroupHeaderHidden: getComputedStyle(visibleGroups[0].querySelector('.group-header')).display === 'none',
                visibleItemCount: visibleItems.length,
                nameFontSize: parseFloat(nameCs.fontSize),
                nameWeight: Number(nameCs.fontWeight),
                nameOverflowY: nameCs.overflowY,
                sliderEnhanced: Boolean(firstSlider && firstSlider.style.getPropertyValue('--p').endsWith('%')),
                inputUsesNumFont: firstFont(inputCs.fontFamily) === numFont,
                inputFontSize: parseFloat(inputCs.fontSize),
                inputTabularNums: inputCs.fontVariantNumeric.includes('tabular-nums'),
                inputZeroTracking: inputCs.letterSpacing === '0px' || inputCs.letterSpacing === 'normal',
                inputBorderlessAtRest: inputCs.backgroundColor === 'rgba(0, 0, 0, 0)' && inputCs.borderTopColor === 'rgba(0, 0, 0, 0)',
                resetIsGhostIcon: Boolean(
                    modifiedReset
                    && modifiedReset.classList.contains('nk-btn--ghost')
                    && modifiedReset.textContent.trim() === ''
                    && modifiedReset.querySelector('.l2d-reset-icon')
                ),
                modifiedItemFlagged: modifiedItem.classList.contains('is-modified'),
                modifiedResetOpacity: Number(getComputedStyle(modifiedReset).opacity),
                unmodifiedItemFlagged: unmodifiedItem.classList.contains('is-modified'),
                unmodifiedResetOpacity: Number(getComputedStyle(unmodifiedReset).opacity),
                sliderInsets: visibleItems.map((it) => {
                    const ir = it.getBoundingClientRect();
                    const sr = it.querySelector('.parameter-slider').getBoundingClientRect();
                    return {
                        left: Math.round((sr.left - ir.left) * 10) / 10,
                        right: Math.round((ir.right - sr.right) * 10) / 10,
                    };
                }),
                resetAllIsSecondary: resetAll.classList.contains('nk-btn--secondary') && !resetAll.disabled,
                primaryCount: primaries.length,
                saveLit: !save.disabled && getComputedStyle(save).backgroundImage.includes('linear-gradient'),
                saveStarVisible: getComputedStyle(save, '::after').display !== 'none',
            };
        }"""
    )
    assert loaded_state["categoryBarVisible"] is True
    assert loaded_state["idleHeaderHidden"] is True
    assert loaded_state["chipLabels"] == ["眼睛", "嘴巴", "面部", "头发"]
    assert loaded_state["activeCategory"] == "眼睛"
    assert loaded_state["isSingleCategory"] is True
    assert loaded_state["visibleGroupCount"] == 1
    assert loaded_state["visibleGroupHeaderHidden"] is True
    assert loaded_state["visibleItemCount"] == 3
    assert loaded_state["nameFontSize"] == 15.0
    assert loaded_state["nameWeight"] <= 500
    assert loaded_state["nameOverflowY"] == "visible"
    assert loaded_state["sliderEnhanced"] is True
    assert loaded_state["inputUsesNumFont"] is True
    assert loaded_state["inputFontSize"] == 15.0
    assert loaded_state["inputTabularNums"] is True
    assert loaded_state["inputZeroTracking"] is True
    assert loaded_state["inputBorderlessAtRest"] is True
    assert loaded_state["resetIsGhostIcon"] is True
    assert loaded_state["modifiedItemFlagged"] is True
    assert loaded_state["modifiedResetOpacity"] > 0.5
    assert loaded_state["unmodifiedItemFlagged"] is False
    assert loaded_state["unmodifiedResetOpacity"] == 0.0
    assert len(loaded_state["sliderInsets"]) == 3
    for inset in loaded_state["sliderInsets"]:
        assert inset["left"] >= 12.0, f"Slider left breathing margin too small: {inset}"
        assert inset["right"] >= 12.0, f"Slider right breathing margin too small: {inset}"
        assert abs(inset["left"] - inset["right"]) <= 2.0, f"Slider insets not symmetric: {inset}"
    assert loaded_state["resetAllIsSecondary"] is True
    assert loaded_state["primaryCount"] == 1
    assert loaded_state["saveLit"] is True
    assert loaded_state["saveStarVisible"] is True

    # Switch to another part chip (嘴巴) -> only 嘴巴 parameters visible.
    page.locator('#parameter-category-tabs .l2d-category-chip[data-category="嘴巴"]').click()
    page.wait_for_timeout(120)
    mouth_state = page.evaluate(
        """() => {
            const visibleGroups = Array.from(document.querySelectorAll('.parameter-group:not(.parameter-group-empty)'))
                .filter((g) => !g.hidden);
            return {
                activeGroup: visibleGroups.length === 1 ? visibleGroups[0].dataset.groupName : null,
                itemCount: visibleGroups[0] ? visibleGroups[0].querySelectorAll('.parameter-item').length : 0,
            };
        }"""
    )
    assert mouth_state == {"activeGroup": "嘴巴", "itemCount": 2}

    # Switch to 全部 -> accordion groups become visible and collapsible/expandable.
    page.locator("#parameter-category-all").click()
    page.wait_for_timeout(120)
    all_state = page.evaluate(
        """() => {
            const list = document.getElementById('parameters-list');
            const groups = Array.from(document.querySelectorAll('.parameter-group:not(.parameter-group-empty)'));
            return {
                isSingleCategory: list.classList.contains('is-single-category'),
                visibleGroups: groups.filter((g) => !g.hidden).length,
                firstExpanded: groups[0].classList.contains('expanded'),
                secondCollapsed: !groups[1].classList.contains('expanded'),
                headerOverflowY: getComputedStyle(groups[0].querySelector('.group-header-text')).overflowY,
            };
        }"""
    )
    assert all_state == {
        "isSingleCategory": False,
        "visibleGroups": 4,
        "firstExpanded": True,
        "secondCollapsed": True,
        "headerOverflowY": "visible",
    }

    second_header = page.locator(".parameter-group:not(.parameter-group-empty) .group-header").nth(1)
    second_header.click()
    page.wait_for_timeout(120)
    assert second_header.get_attribute("aria-expanded") == "true"

    edit_check = page.evaluate(
        """() => {
            const firstItem = document.querySelector('.parameter-group.expanded .parameter-item');
            const slider = firstItem.querySelector('.parameter-slider');
            const input = firstItem.querySelector('.parameter-input');
            const paramIndex = Number(slider.dataset.paramIndex);
            input.value = '0.25';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            const afterInput = {
                sliderVal: Number(slider.value),
                sliderP: slider.style.getPropertyValue('--p').trim(),
                coreVal: window.__stellarMockCoreValues[paramIndex],
                isModified: firstItem.classList.contains('is-modified'),
            };
            firstItem.querySelector('.btn-reset').click();
            const afterSingleReset = {
                sliderVal: Number(slider.value),
                inputVal: Number(input.value),
                coreVal: window.__stellarMockCoreValues[paramIndex],
                isModified: firstItem.classList.contains('is-modified'),
            };
            // Re-edit then save to verify draft persistence.
            input.value = '0.6';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            return { afterInput, afterSingleReset };
        }"""
    )
    assert edit_check["afterInput"]["sliderVal"] == pytest.approx(0.25)
    assert edit_check["afterInput"]["coreVal"] == pytest.approx(0.25)
    assert edit_check["afterInput"]["sliderP"] != ""
    assert edit_check["afterInput"]["isModified"] is True
    assert edit_check["afterSingleReset"]["coreVal"] == pytest.approx(edit_check["afterSingleReset"]["sliderVal"])
    assert edit_check["afterSingleReset"]["inputVal"] == pytest.approx(edit_check["afterSingleReset"]["sliderVal"])
    assert edit_check["afterSingleReset"]["isModified"] is False

    with page.expect_response("**/api/live2d/save_model_parameters/**"):  # the copy in the model folder
        page.locator("#save-btn").click()
    page.wait_for_function("() => window.__stellarSavedPrefs.length === 1", timeout=5000)
    assert len(saved_file_requests) == 1
    assert saved_file_requests[0]["parameters"]["ParamEyeLOpen"] == pytest.approx(0.6)
    saved_prefs = page.evaluate("() => window.__stellarSavedPrefs")
    assert len(saved_prefs) == 1
    assert saved_prefs[0]["parameters"]["ParamEyeLOpen"] == pytest.approx(0.6)
    status_tone = page.locator("#status").get_attribute("data-tone")
    assert status_tone == "ok"


@pytest.mark.frontend
def test_live2d_parameter_editor_desktop_and_narrow_responsive_geometry(page: Page) -> None:
    _mount_editor(page, theme="light", viewport=(1280, 820), load_first_model=True)
    desktop = page.evaluate(
        """() => {
            const header = document.querySelector('.nk-page-header').getBoundingClientRect();
            const dock = document.getElementById('sidebar').getBoundingClientRect();
            const modelBtn = document.getElementById('model-select-btn').getBoundingClientRect();
            const list = document.getElementById('parameters-list').getBoundingClientRect();
            const save = document.getElementById('save-btn').getBoundingClientRect();
            return {
                headerTop: header.top,
                dockBelowHeader: dock.top >= header.bottom,
                dockWidth: dock.width,
                dockHeight: dock.height,
                stageClearWidth: window.innerWidth - dock.right,
                modelPickerAboveFold: modelBtn.bottom < 220,
                listAboveFold: list.top < 280,
                saveAboveFold: save.bottom <= 820,
                noHorizontalOverflow: document.documentElement.scrollWidth <= document.documentElement.clientWidth,
            };
        }"""
    )
    assert desktop["headerTop"] == 0
    assert desktop["dockBelowHeader"] is True
    assert 296 <= desktop["dockWidth"] <= 316
    assert desktop["dockHeight"] < 560, f"Expected compact content-hugging dock height, got {desktop['dockHeight']}"
    assert desktop["stageClearWidth"] >= 900
    assert desktop["modelPickerAboveFold"] is True
    assert desktop["listAboveFold"] is True
    assert desktop["saveAboveFold"] is True
    assert desktop["noHorizontalOverflow"] is True

    # Narrow viewport (520x820): dock becomes bottom sheet leaving upper preview canvas clear.
    page.set_viewport_size({"width": 520, "height": 820})
    page.wait_for_timeout(120)
    narrow = page.evaluate(
        """() => {
            const header = document.querySelector('.nk-page-header').getBoundingClientRect();
            const dock = document.getElementById('sidebar').getBoundingClientRect();
            const save = document.getElementById('save-btn').getBoundingClientRect();
            const closeBtn = document.querySelector('[data-neko-window-control="close"]').getBoundingClientRect();
            return {
                upperPreviewOpen: dock.top - header.bottom >= 240,
                dockFitsWidth: dock.left >= 8 && dock.right <= 512,
                saveVisible: save.bottom <= 820 && save.width >= 100,
                closeControlInViewport: closeBtn.right <= 520 && closeBtn.top >= 0 && closeBtn.bottom <= header.bottom,
                noHorizontalOverflow: document.documentElement.scrollWidth <= document.documentElement.clientWidth,
            };
        }"""
    )
    assert narrow == {
        "upperPreviewOpen": True,
        "dockFitsWidth": True,
        "saveVisible": True,
        "closeControlInViewport": True,
        "noHorizontalOverflow": True,
    }


@pytest.mark.frontend
def test_live2d_parameter_editor_empty_easter_egg_uses_theme_tokens(page: Page) -> None:
    _mount_editor(page, theme="dark", load_first_model=False)
    page.locator(".group-header-empty").click()
    page.wait_for_timeout(260)
    egg_state = page.evaluate(
        """() => {
            const group = document.querySelector('.parameter-group-empty');
            const header = document.querySelector('.group-header-empty');
            const img = document.querySelector('.easter-egg-img');
            const hint = document.querySelector('.empty-hint-text');
            return {
                expanded: group.classList.contains('expanded'),
                ariaExpanded: header.getAttribute('aria-expanded'),
                imgOpacity: Number(getComputedStyle(img).opacity),
                hintText: hint.textContent.trim(),
            };
        }"""
    )
    assert egg_state["expanded"] is True
    assert egg_state["ariaExpanded"] == "true"
    assert egg_state["imgOpacity"] > 0.5
    assert egg_state["hintText"] == "你找到我了！"


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_live2d_parameter_editor_zero_layout_shift_idle_to_editing(page: Page, theme: str) -> None:
    """Switching from idle state to loaded/overflowing editing state must keep top chrome anchored (<= 0.5px)."""
    _mount_editor(page, theme=theme, viewport=(1280, 820), load_first_model=False, settle_ms=420)

    measure_js = """async () => {
        const dock = document.getElementById('sidebar');
        if (dock && typeof dock.getAnimations === 'function') {
            await Promise.all(dock.getAnimations().map((a) => a.finished.catch(() => {})));
        }
        const selectors = [
            '.nk-page-header',
            '.nk-page-header__title',
            '#backToMainBtn',
            '.neko-window-controls',
            '#sidebar',
            '.l2d-dock-top',
            '#model-select-btn',
            '#status',
            '.parameters-list-header',
            '#parameters-list',
        ];
        const rects = {};
        for (const sel of selectors) {
            const el = document.querySelector(sel);
            if (!el) continue;
            const r = el.getBoundingClientRect();
            rects[sel] = {
                x: r.x,
                y: r.y,
                width: r.width,
                height: r.height,
                clientWidth: el.clientWidth,
                scrollWidth: el.scrollWidth,
                clientHeight: el.clientHeight,
                scrollHeight: el.scrollHeight,
            };
        }
        return rects;
    }"""

    # Anchored selectors whose height is fixed across states; #sidebar and #parameters-list hug content height
    # naturally (eliminating idle vertical dead space) while keeping x/y/width/clientWidth locked <= 0.5px.
    height_dynamic = {"#sidebar", "#parameters-list"}

    def diff_rects(before_map: dict, after_map: dict) -> dict:
        out = {}
        for sel, before in before_map.items():
            after = after_map[sel]
            props = ("x", "y", "width", "clientWidth") if sel in height_dynamic else ("x", "y", "width", "height", "clientWidth")
            for prop in props:
                diff = abs(after[prop] - before[prop])
                if diff > 0.5:
                    out[f"{sel}.{prop}"] = {"before": before[prop], "after": after[prop], "diff": diff}
        return out

    idle_rects = page.evaluate(measure_js)
    assert idle_rects["#sidebar"]["height"] < 380, (
        f"Expected compact idle dock without full-viewport vertical void, got {idle_rects['#sidebar']['height']}"
    )

    # 1) Select model -> default single-part category view must keep top chrome/header locked (<= 0.5px).
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").first.click()
    page.wait_for_selector("#parameter-category-bar:not([hidden]) .l2d-category-chip[aria-selected='true']")
    page.wait_for_timeout(240)
    focused_rects = page.evaluate(measure_js)

    focused_deltas = diff_rects(idle_rects, focused_rects)
    assert focused_deltas == {}, f"Unexpected top-region layout shift idle -> default category view: {focused_deltas}"

    # 2) Switch to All mode and expand every group so #parameters-list overflows vertically and activates scrolling.
    page.locator("#parameter-category-all").click()
    page.wait_for_timeout(120)
    page.evaluate(
        """() => {
            document.querySelectorAll('.parameter-group:not(.parameter-group-empty) .group-header').forEach((header) => {
                if (header.getAttribute('aria-expanded') !== 'true') header.click();
            });
        }"""
    )
    page.wait_for_timeout(420)

    edit_rects = page.evaluate(measure_js)

    assert edit_rects["#sidebar"]["height"] <= 820 - 58 - 34, (
        f"Expected overflowing dock to respect viewport max-height cap, got {edit_rects['#sidebar']['height']}"
    )
    assert edit_rects["#parameters-list"]["scrollWidth"] <= edit_rects["#parameters-list"]["clientWidth"], (
        "Expected zero horizontal overflow inside #parameters-list"
    )

    deltas = diff_rects(idle_rects, edit_rects)
    assert deltas == {}, f"Unexpected top-region layout shift between idle and overflowing editing states: {deltas}"


@pytest.mark.frontend
def test_live2d_parameter_editor_all_8_locales_no_overflow_or_truncation(page: Page) -> None:
    """All 8 shipped locales must fit cleanly inside the compact 308px dock without truncation or overlap."""
    locales = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
    cdi = json.loads((ROOT / "static/mao_pro/mao_pro.cdi3.json").read_text(encoding="utf-8"))
    real_groups = {g["Id"]: {"id": g["Id"], "name": g.get("Name", g["Id"])} for g in cdi.get("ParameterGroups", [])}
    real_params = [
        {"id": p["Id"], "name": p.get("Name", p["Id"]), "groupId": p.get("GroupId") or "Other"}
        for p in cdi.get("Parameters", [])
    ]
    html = TEMPLATES.get_template("live2d_parameter_editor.html").render(static_asset_version="stellar-i18n-test")

    real_mock_patch = f"""() => {{
        const paramDefs = {json.dumps(real_params)}.map((p) => ({{
            id: p.id, min: 0, max: 1, defaultValue: 0, value: p.id.includes('Open') ? 0.85 : 0
        }}));
        const values = paramDefs.map((p) => p.value);
        const coreModel = {{
            parameters: {{
                ids: paramDefs.map((p) => p.id),
                minimumValues: paramDefs.map((p) => p.min),
                maximumValues: paramDefs.map((p) => p.max),
                defaultValues: paramDefs.map((p) => p.defaultValue),
            }},
            getParameterCount() {{ return paramDefs.length; }},
            getParameterIndex(id) {{ return paramDefs.findIndex((p) => p.id === id); }},
            getParameterValueByIndex(index) {{ return values[index]; }},
            getParameterDefaultValueByIndex(index) {{ return paramDefs[index]?.defaultValue ?? 0; }},
            setParameterValueByIndex(index, val) {{ values[index] = Number(val); }},
        }};
        const fakeModel = {{ x: 780, y: 410, scale: {{ x: 0.45, y: 0.45 }}, internalModel: {{ coreModel }} }};
        window.live2dManager = Object.assign(window.live2dManager || {{}}, {{
            pixi_app: {{ stage: {{}}, renderer: {{}} }},
            effectiveModelParameters: {{}},
            async initPIXI() {{ return this.pixi_app; }},
            async loadUserPreferences() {{ return []; }},
            async loadModel() {{ this._currentModel = fakeModel; return fakeModel; }},
            getCurrentModel() {{ return this._currentModel || fakeModel; }},
            _buildModelParameterCatalog() {{
                return paramDefs.map((p, index) => ({{ index, id: p.id, key: p.id, defaultValue: p.defaultValue }}));
            }},
            _normalizeModelParameters(_cm, params) {{ return {{ ...(params || {{}}) }}; }},
            _resolveModelParameterKey(_cm, id) {{
                const idx = paramDefs.findIndex((p) => p.id === id);
                return idx >= 0 ? {{ idx, key: id }} : null;
            }},
            _isEyeBlinkParamId() {{ return false; }},
        }});
    }}"""

    current_lang = {"code": "zh-CN"}

    def route_handler(route):
        path = urlparse(route.request.url).path
        if path == "/live2d_parameter_editor":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if path.startswith("/static/"):
            if path.endswith(".model3.json"):
                route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(MOCK_MODEL_CONFIG))
                return
            if path in (
                "/static/libs/live2dcubismcore.min.js",
                "/static/libs/live2d.min.js",
                "/static/libs/pixi.min.js",
                "/static/libs/index.min.js",
                "/static/live2d/live2d-init.js",
            ):
                route.fulfill(status=200, content_type="application/javascript; charset=utf-8", body=b"/* mocked */")
                return
            asset = ROOT / path.lstrip("/")
            if asset.is_file():
                mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                if mime.startswith("text/") or mime in ("application/javascript", "application/json", "image/svg+xml"):
                    mime = f"{mime}; charset=utf-8"
                route.fulfill(status=200, content_type=mime, body=asset.read_bytes())
                return
            route.fulfill(status=404, body=b"")
            return
        if path == "/api/live2d/models":
            payload = MOCK_MODELS
        elif path.startswith("/api/live2d/model_parameters/"):
            payload = {"success": True, "parameters": real_params, "parameter_groups": real_groups}
        elif path.startswith("/api/live2d/model_files/"):
            payload = {"success": True, "files": ["mao_pro.model3.json"]}
        elif path == "/api/config/steam_language":
            payload = {"success": True, "steam_language": current_lang["code"], "i18n_language": current_lang["code"]}
        else:
            payload = {"success": True, "ok": True}
        route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(payload, ensure_ascii=False))

    page.set_viewport_size({"width": 1280, "height": 820})
    page.route("**/*", route_handler)

    failures: list[str] = []
    for lang in locales:
        locale_data = json.loads((ROOT / "static/locales" / f"{lang}.json").read_text(encoding="utf-8"))
        expected_all_groups = locale_data["live2d"]["parameterEditor"]["allGroups"]
        current_lang["code"] = lang
        page.goto("http://neko.test/live2d_parameter_editor", wait_until="domcontentloaded")
        page.evaluate(
            """(lng) => {
                localStorage.setItem('neko-dark-mode', 'false');
                localStorage.setItem('i18nextLng', lng);
                localStorage.setItem('neko_tutorial_parameter_editor', 'true');
            }""",
            lang,
        )
        page.goto("http://neko.test/live2d_parameter_editor", wait_until="domcontentloaded")
        page.wait_for_function("() => window.i18next && window.i18next.isInitialized", timeout=10000)
        page.wait_for_function("() => document.querySelectorAll('#model-select option').length >= 2", timeout=10000)
        page.evaluate(real_mock_patch)
        page.wait_for_timeout(120)

        idle_metrics = page.evaluate(
            """() => {
                const dock = document.getElementById('sidebar').getBoundingClientRect();
                const reset = document.getElementById('reset-all-btn');
                const save = document.getElementById('save-btn');
                const rRect = reset.getBoundingClientRect();
                const sRect = save.getBoundingClientRect();
                const emptyText = document.querySelector('.group-header-empty .group-header-text');
                const back = document.getElementById('backToMainBtn');
                return {
                    dockW: dock.width,
                    dockH: dock.height,
                    resetOverflow: reset.scrollWidth - reset.clientWidth,
                    saveOverflow: save.scrollWidth - save.clientWidth,
                    sameRow: Math.abs(rRect.top - sRect.top) < 2,
                    gap: sRect.left - rRect.right,
                    saveInsideDock: sRect.right <= dock.right - 12,
                    emptyTextOverflow: emptyText.scrollWidth - emptyText.clientWidth,
                    backOverflow: back.scrollWidth - back.clientWidth,
                    docOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                };
            }"""
        )

        page.locator("#model-select-btn").click()
        page.wait_for_selector(".nk-select__menu .nk-select__option")
        page.locator(".nk-select__menu .nk-select__option").first.click()
        page.wait_for_selector("#parameter-category-bar:not([hidden]) .l2d-category-chip[aria-selected='true']")
        page.wait_for_timeout(120)

        i18n_check = page.evaluate(
            """() => {
                const allBtn = document.getElementById('parameter-category-all');
                return {
                    language: window.i18next ? window.i18next.language : null,
                    allBtnText: allBtn ? allBtn.textContent.trim() : null,
                };
            }"""
        )
        assert i18n_check["language"] == lang, (
            f"Expected i18next.language == {lang!r}, got {i18n_check['language']!r}"
        )
        assert i18n_check["allBtnText"] == expected_all_groups, (
            f"Expected #parameter-category-all text for {lang!r} to be {expected_all_groups!r}, "
            f"got {i18n_check['allBtnText']!r}"
        )

        edit_metrics = page.evaluate(
            """() => {
                const dock = document.getElementById('sidebar').getBoundingClientRect();
                const allBtn = document.getElementById('parameter-category-all');
                const bar = document.getElementById('parameter-category-bar').getBoundingClientRect();
                const aRect = allBtn.getBoundingClientRect();
                const list = document.getElementById('parameters-list');
                const items = Array.from(document.querySelectorAll('.parameter-group:not([hidden]) .parameter-item'));
                const overlaps = items.filter((it) => {
                    const n = it.querySelector('.parameter-name').getBoundingClientRect();
                    const c = it.querySelector('.parameter-controls-bottom').getBoundingClientRect();
                    return n.right > c.left + 1;
                }).length;
                const badSliderInsets = items.filter((it) => {
                    const ir = it.getBoundingClientRect();
                    const sr = it.querySelector('.parameter-slider').getBoundingClientRect();
                    const left = sr.left - ir.left;
                    const right = ir.right - sr.right;
                    return left < 12 || right < 12 || Math.abs(left - right) > 2;
                }).length;
                return {
                    dockH: dock.height,
                    allOverflow: allBtn.scrollWidth - allBtn.clientWidth,
                    allInsideBar: aRect.right <= bar.right + 1,
                    listScrollOverflow: list.scrollHeight - list.clientHeight,
                    listHorizOverflow: list.scrollWidth - list.clientWidth,
                    visibleItems: items.length,
                    overlaps,
                    badSliderInsets,
                };
            }"""
        )

        checks = {
            "dockW": 296 <= idle_metrics["dockW"] <= 316,
            "idleDockH": idle_metrics["dockH"] < 380,
            "editDockH": edit_metrics["dockH"] < 640,
            "resetOverflow": idle_metrics["resetOverflow"] <= 0,
            "saveOverflow": idle_metrics["saveOverflow"] <= 0,
            "sameRow": idle_metrics["sameRow"],
            "gap": idle_metrics["gap"] >= 6,
            "saveInsideDock": idle_metrics["saveInsideDock"],
            "emptyTextOverflow": idle_metrics["emptyTextOverflow"] <= 0,
            "backOverflow": idle_metrics["backOverflow"] <= 0,
            "docOverflow": idle_metrics["docOverflow"] <= 0,
            "allOverflow": edit_metrics["allOverflow"] <= 0,
            "allInsideBar": edit_metrics["allInsideBar"],
            "listHorizOverflow": edit_metrics["listHorizOverflow"] <= 0,
            "visibleItems": 3 <= edit_metrics["visibleItems"] <= 8,
            "overlaps": edit_metrics["overlaps"] == 0,
            "sliderInsets": edit_metrics["badSliderInsets"] == 0,
        }
        bad = {k: v for k, v in checks.items() if not v}
        if bad:
            failures.append(f"{lang}: failed={bad} idle={idle_metrics} edit={edit_metrics}")

    assert failures == [], f"8-locale geometry audit failed: {failures}"


@pytest.mark.frontend
def test_live2d_parameter_editor_narrow_zero_layout_shift_idle_to_editing(page: Page) -> None:
    """Narrow viewport (520x820) must keep top dock controls anchored (<= 0.5px) from idle to editing."""
    _mount_editor(page, theme="light", viewport=(520, 820), load_first_model=False, settle_ms=420)

    measure_js = """async () => {
        const dock = document.getElementById('sidebar');
        if (dock && typeof dock.getAnimations === 'function') {
            await Promise.all(dock.getAnimations().map((a) => a.finished.catch(() => {})));
        }
        const header = document.querySelector('.nk-page-header').getBoundingClientRect();
        const selectors = [
            '.nk-page-header',
            '#sidebar',
            '.l2d-dock-top',
            '#model-select-btn',
            '#status',
            '.parameters-list-header',
            '#parameters-list',
            '#save-btn',
        ];
        const rects = {};
        for (const sel of selectors) {
            const el = document.querySelector(sel);
            if (!el) continue;
            const r = el.getBoundingClientRect();
            rects[sel] = {
                x: r.x,
                y: r.y,
                width: r.width,
                height: r.height,
                bottom: r.bottom,
                clientWidth: el.clientWidth,
                scrollWidth: el.scrollWidth,
            };
        }
        return { headerBottom: header.bottom, rects };
    }"""

    def diff_rects(before_map: dict, after_map: dict) -> dict:
        out = {}
        for sel, before in before_map.items():
            after = after_map[sel]
            for prop in ("x", "y", "width", "height", "clientWidth"):
                diff = abs(after[prop] - before[prop])
                if diff > 0.5:
                    out[f"{sel}.{prop}"] = {"before": before[prop], "after": after[prop], "diff": diff}
        return out

    idle_snap = page.evaluate(measure_js)
    assert idle_snap["rects"]["#sidebar"]["y"] - idle_snap["headerBottom"] >= 240

    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").first.click()
    page.wait_for_selector("#parameter-category-bar:not([hidden]) .l2d-category-chip[aria-selected='true']")
    page.wait_for_timeout(240)

    focused_snap = page.evaluate(measure_js)
    assert diff_rects(idle_snap["rects"], focused_snap["rects"]) == {}
    assert focused_snap["rects"]["#sidebar"]["y"] - focused_snap["headerBottom"] >= 240

    page.locator("#parameter-category-all").click()
    page.wait_for_timeout(120)
    page.evaluate(
        """() => {
            document.querySelectorAll('.parameter-group:not(.parameter-group-empty) .group-header').forEach((header) => {
                if (header.getAttribute('aria-expanded') !== 'true') header.click();
            });
        }"""
    )
    page.wait_for_timeout(360)

    expanded_snap = page.evaluate(measure_js)
    assert diff_rects(idle_snap["rects"], expanded_snap["rects"]) == {}
    assert expanded_snap["rects"]["#parameters-list"]["scrollWidth"] <= expanded_snap["rects"]["#parameters-list"]["clientWidth"]


@pytest.mark.frontend
def test_live2d_parameter_editor_number_input_preserves_precision_on_blur(page: Page) -> None:
    """Editable number inputs must preserve applied precision on blur without rounding past real model max."""
    saved_file_requests = _mount_editor(page, theme="light", load_first_model=False)

    # Set a real high-precision model max (0.123456) and lower initial value (0.05) on ParamEyeROpen
    # BEFORE rendering the parameter controls so displayParameters captures maxValue = 0.123456.
    page.evaluate(
        """() => {
            const coreModel = window.live2dManager.getCurrentModel().internalModel.coreModel;
            const idx = coreModel.getParameterIndex('ParamEyeROpen');
            coreModel.parameters.maximumValues[idx] = 0.123456;
            coreModel.parameters.defaultValues[idx] = 0.05;
            coreModel.setParameterValueByIndex(idx, 0.05);
        }"""
    )

    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").first.click()
    page.wait_for_selector("#parameter-category-bar:not([hidden]) .l2d-category-chip[aria-selected='true']")

    result = page.evaluate(
        """() => {
            const items = Array.from(document.querySelectorAll('.parameter-group:not([hidden]) .parameter-item'));
            const firstItem = items.find((el) => el.dataset.paramId === 'ParamEyeLOpen');
            const input = firstItem.querySelector('.parameter-input');
            const slider = firstItem.querySelector('.parameter-slider');
            const paramIndex = Number(slider.dataset.paramIndex);

            // Control value remains unchanged on blur.
            input.focus();
            input.value = '0.25';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.blur();
            const controlAfterBlur = input.value;

            // High-precision value must stay exact, never round to 0.1235, and fit without horizontal clipping.
            input.focus();
            input.value = '0.123456';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.blur();
            return {
                controlAfterBlur,
                preciseAfterBlur: input.value,
                coreVal: window.__stellarMockCoreValues[paramIndex],
                scrollWidth: input.scrollWidth,
                clientWidth: input.clientWidth,
            };
        }"""
    )
    assert result["controlAfterBlur"] == "0.25"
    assert result["preciseAfterBlur"] == "0.123456"
    assert result["coreVal"] == pytest.approx(0.123456)
    assert result["scrollWidth"] <= result["clientWidth"], result

    # Verify real fixture max boundary 0.123456: exact max stays 0.123456, above-max clamps to 0.123456.
    max_boundary = page.evaluate(
        """() => {
            const items = Array.from(document.querySelectorAll('.parameter-group:not([hidden]) .parameter-item'));
            const tightItem = items.find((el) => el.dataset.paramId === 'ParamEyeROpen');
            const input = tightItem.querySelector('.parameter-input');
            const paramIndex = Number(input.dataset.paramIndex);
            const renderedMax = input.max;
            const renderedInitial = input.value;

            input.focus();
            input.value = '0.123456';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.blur();
            const atMaxValue = input.value;
            const atMaxCore = window.__stellarMockCoreValues[paramIndex];

            input.focus();
            input.value = '0.2';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.blur();
            const overMaxValue = input.value;
            const overMaxCore = window.__stellarMockCoreValues[paramIndex];

            return {
                renderedMax,
                renderedInitial,
                atMaxValue,
                atMaxCore,
                overMaxValue,
                overMaxCore,
                withinMax: Number(atMaxValue) <= Number(renderedMax) && Number(overMaxValue) <= Number(renderedMax),
            };
        }"""
    )
    assert max_boundary["renderedMax"] == "0.123456"
    assert max_boundary["renderedInitial"] == "0.05"
    assert max_boundary["atMaxValue"] == "0.123456"
    assert max_boundary["atMaxCore"] == pytest.approx(0.123456)
    assert max_boundary["overMaxValue"] == "0.123456"
    assert max_boundary["overMaxCore"] == pytest.approx(0.123456)
    assert max_boundary["withinMax"] is True

    with page.expect_response("**/api/live2d/save_model_parameters/**"):  # the copy in the model folder
        page.locator("#save-btn").click()
    page.wait_for_function("() => window.__stellarSavedPrefs.length === 1", timeout=5000)
    assert saved_file_requests[0]["parameters"]["ParamEyeLOpen"] == pytest.approx(0.123456)
    assert saved_file_requests[0]["parameters"]["ParamEyeROpen"] == pytest.approx(0.123456)
    saved_prefs = page.evaluate("() => window.__stellarSavedPrefs")
    assert saved_prefs[0]["parameters"]["ParamEyeLOpen"] == pytest.approx(0.123456)
    assert saved_prefs[0]["parameters"]["ParamEyeROpen"] == pytest.approx(0.123456)


@pytest.mark.frontend
def test_live2d_parameter_editor_load_failure_wraps_error_and_allows_retry(page: Page) -> None:
    """Failed model loads must keep long errors readable, restore previous selection, and allow retrying."""
    _mount_editor(page, theme="light", load_first_model=False)
    long_error = "E_MODEL_LOAD_FAILED_" + ("network_timeout_segment_" * 6) + "tail_marker"

    page.evaluate(
        """(errText) => {
            const origLoadModel = window.live2dManager.loadModel.bind(window.live2dManager);
            window.__loadAttempts = [];
            window.__failTargets = new Set(['mao_pro', 'yui_stellar']);
            window.live2dManager.loadModel = async (cfg, opts) => {
                const url = cfg && cfg.url ? cfg.url : '';
                const key = url.includes('yui_stellar') ? 'yui_stellar' : 'mao_pro';
                window.__loadAttempts.push(key);
                if (window.__failTargets.has(key)) {
                    throw new Error(errText);
                }
                return origLoadModel(cfg, opts);
            };
        }""",
        long_error,
    )

    # First load fails -> long danger status wraps cleanly, stays persistent, and resets selector to placeholder.
    page.evaluate(
        """() => {
            const origSetTimeout = window.setTimeout.bind(window);
            window.__statusTimersDuringFail = [];
            window.__restoreSetTimeout = () => { window.setTimeout = origSetTimeout; };
            window.setTimeout = (fn, delay, ...args) => {
                if (typeof delay === 'number' && delay >= 1500) {
                    window.__statusTimersDuringFail.push(delay);
                }
                return origSetTimeout(fn, delay, ...args);
            };
        }"""
    )
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(0).click()
    page.wait_for_function("() => document.getElementById('status').dataset.tone === 'danger'", timeout=5000)
    page.evaluate("() => window.__restoreSetTimeout && window.__restoreSetTimeout()")

    first_fail = page.evaluate(
        """() => {
            const status = document.getElementById('status');
            const statusText = document.getElementById('status-text');
            const cs = getComputedStyle(statusText);
            const sel = document.getElementById('model-select');
            const triggerText = document.getElementById('model-select-text');
            return {
                tone: status.dataset.tone,
                text: statusText.textContent,
                whiteSpace: cs.whiteSpace,
                textOverflow: cs.textOverflow,
                height: statusText.getBoundingClientRect().height,
                selectValue: sel.value,
                isPlaceholder: triggerText.classList.contains('is-placeholder'),
                attempts: window.__loadAttempts.slice(),
                autoDismissTimers: window.__statusTimersDuringFail.slice(),
            };
        }"""
    )
    assert first_fail["tone"] == "danger"
    assert long_error in first_fail["text"]
    assert first_fail["whiteSpace"] == "normal"
    assert first_fail["textOverflow"] == "clip"
    assert first_fail["height"] > 24
    assert first_fail["selectValue"] == ""
    assert first_fail["isPlaceholder"] is True
    assert first_fail["attempts"] == ["mao_pro"]
    assert first_fail["autoDismissTimers"] == []

    # Retrying the same failed model via shared select must trigger loadModel again and succeed.
    page.evaluate("() => window.__failTargets.delete('mao_pro')")
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(0).click()
    page.wait_for_selector("#parameter-category-bar:not([hidden]) .l2d-category-chip[aria-selected='true']")

    after_retry = page.evaluate(
        """() => ({
            selectValue: document.getElementById('model-select').value,
            attempts: window.__loadAttempts.slice(),
        })"""
    )
    assert after_retry["selectValue"] == "mao_pro"
    assert after_retry["attempts"] == ["mao_pro", "mao_pro"]

    # Failing to switch to a second model restores selection back to mao_pro so yui_stellar can be retried.
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(1).click()
    page.wait_for_function("() => document.getElementById('status').dataset.tone === 'danger'", timeout=5000)

    second_fail = page.evaluate(
        """() => ({
            selectValue: document.getElementById('model-select').value,
            triggerText: document.getElementById('model-select-text').textContent.trim(),
            attempts: window.__loadAttempts.slice(),
        })"""
    )
    assert second_fail["selectValue"] == "mao_pro"
    assert "Mao Pro" in second_fail["triggerText"]
    assert second_fail["attempts"] == ["mao_pro", "mao_pro", "yui_stellar"]

    # Retry yui_stellar now that it succeeds -> switches normally.
    page.evaluate("() => window.__failTargets.delete('yui_stellar')")
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(1).click()
    page.wait_for_function(
        "() => window.__loadAttempts.length === 4 && document.getElementById('status').dataset.tone === 'ok'",
        timeout=5000,
    )
    assert page.evaluate("() => document.getElementById('model-select').value") == "yui_stellar"
    assert page.evaluate("() => window.__loadAttempts.slice()") == ["mao_pro", "mao_pro", "yui_stellar", "yui_stellar"]


@pytest.mark.frontend
def test_live2d_parameter_editor_real_dunder_all_group_distinct_from_all_mode(page: Page) -> None:
    """A real CDI group named __all__ must not collide with All mode or cause double tab selection."""
    html = TEMPLATES.get_template("live2d_parameter_editor.html").render(static_asset_version="stellar-dunder-test")
    dunder_params = {
        "success": True,
        "parameter_groups": {
            "Eye": {"name": "Eye"},
            "SpecialAll": {"name": "__all__"},
        },
        "parameters": [
            {"id": "ParamEyeLOpen", "name": "Eye L_Open", "groupId": "Eye"},
            {"id": "ParamEyeROpen", "name": "Eye R_Open", "groupId": "Eye"},
            {"id": "ParamEyeLSmile", "name": "Eye L_Smile", "groupId": "Eye"},
            {"id": "ParamBlush", "name": "Blush", "groupId": "SpecialAll"},
        ],
    }

    def route_handler(route):
        path = urlparse(route.request.url).path
        if path == "/live2d_parameter_editor":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if path.startswith("/static/"):
            if path.endswith(".model3.json"):
                route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(MOCK_MODEL_CONFIG))
                return
            if path in (
                "/static/libs/live2dcubismcore.min.js",
                "/static/libs/live2d.min.js",
                "/static/libs/pixi.min.js",
                "/static/libs/index.min.js",
                "/static/live2d/live2d-init.js",
            ):
                route.fulfill(status=200, content_type="application/javascript; charset=utf-8", body=b"/* mocked */")
                return
            asset = ROOT / path.lstrip("/")
            if asset.is_file():
                mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                if mime.startswith("text/") or mime in ("application/javascript", "application/json", "image/svg+xml"):
                    mime = f"{mime}; charset=utf-8"
                route.fulfill(status=200, content_type=mime, body=asset.read_bytes())
                return
            route.fulfill(status=404, body=b"")
            return
        if path == "/api/live2d/models":
            payload = MOCK_MODELS
        elif path.startswith("/api/live2d/model_parameters/"):
            payload = dunder_params
        elif path.startswith("/api/live2d/model_files/"):
            payload = {"success": True, "files": ["mao_pro.model3.json"]}
        elif path == "/api/config/steam_language":
            payload = {"success": True, "steam_language": "schinese", "i18n_language": "zh-CN"}
        else:
            payload = {"success": True, "ok": True}
        route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(payload, ensure_ascii=False))

    page.set_viewport_size({"width": 1280, "height": 820})
    page.add_init_script(
        """
        localStorage.setItem('neko-dark-mode', 'false');
        localStorage.setItem('i18nextLng', 'zh-CN');
        localStorage.setItem('neko_tutorial_parameter_editor', 'true');
        """
    )
    page.route("**/*", route_handler)
    page.goto("http://neko.test/live2d_parameter_editor", wait_until="domcontentloaded")
    page.wait_for_function("() => !window.i18next || window.i18next.isInitialized", timeout=10000)
    page.wait_for_function("() => document.querySelectorAll('#model-select option').length >= 2", timeout=10000)
    page.evaluate(MOCK_LIVE2D_MANAGER_PATCH)

    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").first.click()
    page.wait_for_selector('#parameter-category-tabs .l2d-category-chip[data-category="__all__"]')

    # Clicking the real __all__ CDI group chip enters single-group mode with only that chip selected.
    page.locator('#parameter-category-tabs .l2d-category-chip[data-category="__all__"]').click()
    page.wait_for_timeout(120)
    group_state = page.evaluate(
        """() => {
            const list = document.getElementById('parameters-list');
            const selected = Array.from(document.querySelectorAll('#parameter-category-bar .l2d-category-chip[aria-selected="true"]'));
            const visibleGroups = Array.from(document.querySelectorAll('.parameter-group:not(.parameter-group-empty)'))
                .filter((g) => !g.hidden);
            return {
                isSingleCategory: list.classList.contains('is-single-category'),
                selectedCount: selected.length,
                selectedIsAllBtn: selected.some((el) => el.id === 'parameter-category-all'),
                selectedCategory: selected[0] ? selected[0].dataset.category : null,
                visibleGroupNames: visibleGroups.map((g) => g.dataset.groupName),
            };
        }"""
    )
    assert group_state == {
        "isSingleCategory": True,
        "selectedCount": 1,
        "selectedIsAllBtn": False,
        "selectedCategory": "__all__",
        "visibleGroupNames": ["__all__"],
    }

    # Clicking #parameter-category-all switches to All mode with only the All button selected.
    page.locator("#parameter-category-all").click()
    page.wait_for_timeout(120)
    all_state = page.evaluate(
        """() => {
            const list = document.getElementById('parameters-list');
            const selected = Array.from(document.querySelectorAll('#parameter-category-bar .l2d-category-chip[aria-selected="true"]'));
            const visibleGroups = Array.from(document.querySelectorAll('.parameter-group:not(.parameter-group-empty)'))
                .filter((g) => !g.hidden);
            return {
                isSingleCategory: list.classList.contains('is-single-category'),
                selectedCount: selected.length,
                selectedId: selected[0] ? selected[0].id : null,
                visibleGroupCount: visibleGroups.length,
            };
        }"""
    )
    assert all_state == {
        "isSingleCategory": False,
        "selectedCount": 1,
        "selectedId": "parameter-category-all",
        "visibleGroupCount": 2,
    }


@pytest.mark.frontend
def test_live2d_parameter_editor_fallback_dropdown_scroll_and_aria_expanded(page: Page) -> None:
    """When neko-ui.js is unavailable, fallback dropdown must scroll within viewport and sync aria-expanded."""
    html = TEMPLATES.get_template("live2d_parameter_editor.html").render(static_asset_version="stellar-fallback-test")
    many_models = {
        "success": True,
        "models": [
            {
                "name": f"model_{idx:02d}",
                "display_name": f"Fallback Model {idx:02d}",
                "path": f"/static/model_{idx:02d}/model.model3.json",
            }
            for idx in range(25)
        ],
    }

    def route_handler(route):
        path = urlparse(route.request.url).path
        if path == "/live2d_parameter_editor":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if path.startswith("/static/"):
            if path == "/static/neko-ui.js":
                route.fulfill(status=404, body=b"")
                return
            if path.endswith(".model3.json"):
                route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(MOCK_MODEL_CONFIG))
                return
            if path in (
                "/static/libs/live2dcubismcore.min.js",
                "/static/libs/live2d.min.js",
                "/static/libs/pixi.min.js",
                "/static/libs/index.min.js",
                "/static/live2d/live2d-init.js",
            ):
                route.fulfill(status=200, content_type="application/javascript; charset=utf-8", body=b"/* mocked */")
                return
            asset = ROOT / path.lstrip("/")
            if asset.is_file():
                mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                if mime.startswith("text/") or mime in ("application/javascript", "application/json", "image/svg+xml"):
                    mime = f"{mime}; charset=utf-8"
                route.fulfill(status=200, content_type=mime, body=asset.read_bytes())
                return
            route.fulfill(status=404, body=b"")
            return
        if path == "/api/live2d/models":
            payload = many_models
        elif path.startswith("/api/live2d/model_parameters/"):
            payload = MOCK_PARAMETERS
        elif path.startswith("/api/live2d/model_files/"):
            payload = {"success": True, "files": ["model.model3.json"]}
        elif path == "/api/config/steam_language":
            payload = {"success": True, "steam_language": "schinese", "i18n_language": "zh-CN"}
        else:
            payload = {"success": True, "ok": True}
        route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(payload, ensure_ascii=False))

    page.set_viewport_size({"width": 1280, "height": 540})
    page.add_init_script(
        """
        localStorage.setItem('neko-dark-mode', 'false');
        localStorage.setItem('i18nextLng', 'zh-CN');
        localStorage.setItem('neko_tutorial_parameter_editor', 'true');
        """
    )
    page.route("**/*", route_handler)
    page.goto("http://neko.test/live2d_parameter_editor", wait_until="domcontentloaded")
    page.wait_for_function("() => document.querySelectorAll('#model-dropdown .dropdown-item').length === 25", timeout=10000)
    page.evaluate(MOCK_LIVE2D_MANAGER_PATCH)

    assert page.locator("#model-select-btn").get_attribute("aria-expanded") == "false"
    assert page.locator("#model-dropdown").is_hidden()

    # Open fallback menu -> aria-expanded syncs to true, menu uses fixed positioning with vertical scroll inside viewport.
    page.locator("#model-select-btn").click()
    opened = page.evaluate(
        """() => {
            const btn = document.getElementById('model-select-btn');
            const dd = document.getElementById('model-dropdown');
            const cs = getComputedStyle(dd);
            const rect = dd.getBoundingClientRect();
            return {
                hidden: dd.hidden,
                ariaExpanded: btn.getAttribute('aria-expanded'),
                position: cs.position,
                overflowY: cs.overflowY,
                scrollable: dd.scrollHeight > dd.clientHeight,
                fitsViewport: rect.bottom <= window.innerHeight && rect.top >= 0,
            };
        }"""
    )
    assert opened == {
        "hidden": False,
        "ariaExpanded": "true",
        "position": "fixed",
        "overflowY": "auto",
        "scrollable": True,
        "fitsViewport": True,
    }

    # Click outside -> closes menu and resets aria-expanded to false.
    page.locator(".nk-page-header__title").click()
    assert page.locator("#model-dropdown").is_hidden()
    assert page.locator("#model-select-btn").get_attribute("aria-expanded") == "false"

    # Re-open and pick an option -> closes menu, resets aria-expanded to false, and loads model.
    page.locator("#model-select-btn").click()
    assert page.locator("#model-select-btn").get_attribute("aria-expanded") == "true"
    page.locator("#model-dropdown .dropdown-item").first.click()
    page.wait_for_selector("#parameter-category-bar:not([hidden]) .l2d-category-chip[aria-selected='true']")
    assert page.locator("#model-dropdown").is_hidden()
    assert page.locator("#model-select-btn").get_attribute("aria-expanded") == "false"
    assert page.evaluate("() => document.getElementById('model-select').value") == "model_00"


@pytest.mark.frontend
def test_live2d_parameter_editor_clears_state_when_stage_loses_model_or_falls_back(page: Page) -> None:
    """When loadModel unloads previous model before failing or returns a fallback model, editor must clear state and disable save."""
    _mount_editor(page, theme="light", load_first_model=False)

    page.evaluate(
        """() => {
            const origLoad = window.live2dManager.loadModel.bind(window.live2dManager);
            const origGet = window.live2dManager.getCurrentModel.bind(window.live2dManager);
            window.__loadOpts = [];
            window.__stageFailureMode = 'ok';
            window.live2dManager.getCurrentModel = () => window.__stageCurrentModel;
            window.live2dManager.loadModel = async (cfg, opts) => {
                window.__loadOpts.push(opts || {});
                if (window.__stageFailureMode === 'unload-then-throw') {
                    window.__stageCurrentModel = null;
                    window.live2dManager._lastLoadedModelPath = null;
                    throw new Error('corrupt physics');
                }
                if (window.__stageFailureMode === 'silent-fallback') {
                    const fallbackModel = {
                        x: 0,
                        y: 0,
                        scale: { x: 1, y: 1 },
                        internalModel: {
                            coreModel: origGet().internalModel.coreModel,
                            settings: { url: '/static/yui-lolita/yui-lolita.model3.json' },
                        },
                    };
                    window.__stageCurrentModel = fallbackModel;
                    window.live2dManager._lastLoadedModelPath = '/static/yui-lolita/yui-lolita.model3.json';
                    return fallbackModel;
                }
                const model = await origLoad(cfg, opts);
                window.__stageCurrentModel = model;
                window.live2dManager._lastLoadedModelPath = cfg && cfg.url ? cfg.url : null;
                return model;
            };
        }"""
    )

    # 1) Load first model successfully and verify preservePreviousUntilLoaded: true is passed
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(0).click()
    page.wait_for_selector(".parameter-group:not(.parameter-group-empty) .parameter-slider.nk-slider")
    assert page.evaluate("() => window.__loadOpts[0]?.preservePreviousUntilLoaded") is True

    # 2) Stage unloads previous model and throws -> editor must clear loaded state and disable save/reset
    page.evaluate("() => { window.__stageFailureMode = 'unload-then-throw'; }")
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(1).click()
    page.wait_for_function(
        "() => !document.body.classList.contains('has-loaded-model') && document.getElementById('status').dataset.tone === 'danger'",
        timeout=5000,
    )

    cleared_after_unload = page.evaluate(
        """() => ({
            saveDisabled: document.getElementById('save-btn').disabled,
            resetDisabled: document.getElementById('reset-all-btn').disabled,
            hasLoadedClass: document.body.classList.contains('has-loaded-model'),
            selectValue: document.getElementById('model-select').value,
            categoryBarHidden: document.getElementById('parameter-category-bar').hidden,
        })"""
    )
    assert cleared_after_unload == {
        "saveDisabled": True,
        "resetDisabled": True,
        "hasLoadedClass": False,
        "selectValue": "",
        "categoryBarHidden": True,
    }

    # 3) Re-load mao_pro, then trigger silent fallback model return for yui_star -> must reject & disable save
    page.evaluate("() => { window.__stageFailureMode = 'ok'; }")
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(0).click()
    page.wait_for_selector(".parameter-group:not(.parameter-group-empty) .parameter-slider.nk-slider")

    page.evaluate("() => { window.__stageFailureMode = 'silent-fallback'; }")
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(1).click()
    page.wait_for_function(
        "() => !document.body.classList.contains('has-loaded-model') && document.getElementById('status').dataset.tone === 'danger'",
        timeout=5000,
    )

    cleared_after_fallback = page.evaluate(
        """() => ({
            saveDisabled: document.getElementById('save-btn').disabled,
            resetDisabled: document.getElementById('reset-all-btn').disabled,
            hasLoadedClass: document.body.classList.contains('has-loaded-model'),
            selectValue: document.getElementById('model-select').value,
        })"""
    )
    assert cleared_after_fallback == {
        "saveDisabled": True,
        "resetDisabled": True,
        "hasLoadedClass": False,
        "selectValue": "",
    }


@pytest.mark.frontend
def test_live2d_parameter_editor_skips_empty_groups_and_preserves_selection_across_locale_switches(page: Page) -> None:
    """Empty metadata groups must not render 0-count chips, and locale switches (including en->ja) must preserve selection."""
    html = TEMPLATES.get_template("live2d_parameter_editor.html").render(static_asset_version="stellar-locale-keep")
    params_with_empty_and_other = {
        "success": True,
        "parameters": [
            {"id": "ParamEyeLOpen", "name": "Eye L_Open", "groupId": "ParamGroupEye"},
            {"id": "ParamMouthForm", "name": "Mouth_Form", "groupId": "ParamGroupMouth"},
            {"id": "ParamBlush", "name": "Blush", "groupId": "Other"},
            {"id": "ParamGhostMissing", "name": "Ghost_Missing", "groupId": "ParamGroupGhost"},
        ],
        "parameter_groups": {
            "ParamGroupEye": {"id": "ParamGroupEye", "name": "Eyes"},
            "ParamGroupMouth": {"id": "ParamGroupMouth", "name": "Mouth"},
            "ParamGroupGhost": {"id": "ParamGroupGhost", "name": "Ghost"},
        },
    }

    def route_handler(route):
        path = urlparse(route.request.url).path
        if path == "/live2d_parameter_editor":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if path.startswith("/static/"):
            if path.endswith(".model3.json"):
                route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(MOCK_MODEL_CONFIG))
                return
            if path in (
                "/static/libs/live2dcubismcore.min.js",
                "/static/libs/live2d.min.js",
                "/static/libs/pixi.min.js",
                "/static/libs/index.min.js",
                "/static/live2d/live2d-init.js",
            ):
                route.fulfill(status=200, content_type="application/javascript; charset=utf-8", body=b"/* mocked */")
                return
            asset = ROOT / path.lstrip("/")
            if asset.is_file():
                mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                if mime.startswith("text/") or mime in ("application/javascript", "application/json", "image/svg+xml"):
                    mime = f"{mime}; charset=utf-8"
                route.fulfill(status=200, content_type=mime, body=asset.read_bytes())
                return
            route.fulfill(status=404, body=b"")
            return
        if path == "/api/live2d/models":
            payload = MOCK_MODELS
        elif path.startswith("/api/live2d/model_parameters/"):
            payload = params_with_empty_and_other
        elif path.startswith("/api/live2d/model_files/"):
            payload = {"success": True, "files": ["mao_pro.model3.json"]}
        elif path == "/api/config/steam_language":
            payload = {"success": True, "steam_language": "english", "i18n_language": "en"}
        else:
            payload = {"success": True, "ok": True}
        route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(payload, ensure_ascii=False))

    page.set_viewport_size({"width": 1280, "height": 820})
    page.add_init_script(
        """
        localStorage.setItem('neko-dark-mode', 'false');
        localStorage.setItem('i18nextLng', 'en');
        localStorage.setItem('neko_tutorial_parameter_editor', 'true');
        """
    )
    page.route("**/*", route_handler)
    page.goto("http://neko.test/live2d_parameter_editor", wait_until="domcontentloaded")
    page.wait_for_function("() => window.i18next && window.i18next.isInitialized", timeout=10000)
    page.wait_for_function("() => document.querySelectorAll('#model-select option').length >= 2", timeout=10000)
    page.evaluate(MOCK_LIVE2D_MANAGER_PATCH)

    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").first.click()
    page.wait_for_selector("#parameter-category-bar:not([hidden]) .l2d-category-chip[aria-selected='true']")

    # Ghost group with 0 matching parameters must not appear
    en_chips = page.evaluate(
        "() => Array.from(document.querySelectorAll('#parameter-category-tabs .l2d-category-chip')).map((c) => c.textContent.trim())"
    )
    assert "Ghost" not in en_chips, en_chips
    assert "Other" in en_chips, en_chips

    # Select 'Other' in en, then switch en -> ja: chip & heading must update to Japanese and stay selected
    page.locator("#parameter-category-tabs .l2d-category-chip", has_text="Other").click()
    page.evaluate(
        """async () => {
            await window.i18next.changeLanguage('ja');
            document.documentElement.lang = 'ja';
            window.dispatchEvent(new CustomEvent('localechange', { detail: { language: 'ja' } }));
        }"""
    )
    ja_other = json.loads((ROOT / "static/locales/ja.json").read_text(encoding="utf-8"))["live2d"]["parameterEditor"]["other"]
    ja_state = page.evaluate(
        """() => {
            const sel = document.querySelector('#parameter-category-tabs .l2d-category-chip[aria-selected="true"]');
            const visibleGroup = Array.from(document.querySelectorAll('.parameter-group:not(.parameter-group-empty)')).find((g) => !g.hidden);
            return {
                selectedChip: sel ? sel.textContent.trim() : null,
                visibleHeading: visibleGroup ? visibleGroup.querySelector('.group-header-text').textContent.trim() : null,
            };
        }"""
    )
    assert ja_state == {"selectedChip": ja_other, "visibleHeading": ja_other}, ja_state

    # Switch to All mode, expand Mouth group, then switch ja -> zh-CN: All mode and expanded Mouth group must stay preserved
    page.locator("#parameter-category-all").click()
    page.locator(".parameter-group[data-group-name='Mouth'] .group-header").click()
    page.evaluate(
        """async () => {
            await window.i18next.changeLanguage('zh-CN');
            document.documentElement.lang = 'zh-CN';
            window.dispatchEvent(new CustomEvent('localechange', { detail: { language: 'zh-CN' } }));
        }"""
    )
    zh_all_state = page.evaluate(
        """() => ({
            allSelected: document.getElementById('parameter-category-all').getAttribute('aria-selected'),
            expandedGroups: Array.from(document.querySelectorAll('.parameter-group.expanded:not(.parameter-group-empty)')).map((g) => g.dataset.groupName),
        })"""
    )
    assert zh_all_state["allSelected"] == "true", zh_all_state
    assert "嘴巴" in zh_all_state["expandedGroups"], zh_all_state


@pytest.mark.frontend
def test_live2d_parameter_editor_narrow_landscape_keeps_save_visible_with_long_error(page: Page) -> None:
    """At 568x320 with a max-height long danger status, #save-btn must stay inside the viewport and clickable."""
    saved_file_requests = _mount_editor(page, theme="light", viewport=(568, 320), load_first_model=True)
    long_error = "E_NARROW_LANDSCAPE_" + ("verbose_failure_detail_" * 14) + "END"

    page.evaluate(
        """(errText) => {
            const origLoad = window.live2dManager.loadModel.bind(window.live2dManager);
            window.live2dManager.loadModel = async (cfg, opts) => {
                if (cfg && cfg.url && cfg.url.includes('yui_stellar')) {
                    throw new Error(errText);
                }
                return origLoad(cfg, opts);
            };
        }""",
        long_error,
    )

    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(1).click()
    page.wait_for_function("() => document.getElementById('status').dataset.tone === 'danger'", timeout=5000)

    metrics = page.evaluate(
        """() => {
            const dock = document.getElementById('sidebar').getBoundingClientRect();
            const save = document.getElementById('save-btn').getBoundingClientRect();
            const statusText = document.getElementById('status-text').getBoundingClientRect();
            return {
                viewportH: window.innerHeight,
                dockBottom: dock.bottom,
                saveTop: save.top,
                saveBottom: save.bottom,
                saveHeight: save.height,
                statusTextHeight: statusText.height,
            };
        }"""
    )
    assert metrics["statusTextHeight"] > 24, metrics
    assert metrics["saveHeight"] >= 32, metrics
    assert metrics["saveTop"] >= 0, metrics
    assert metrics["saveBottom"] <= metrics["viewportH"], metrics
    assert metrics["saveBottom"] <= metrics["dockBottom"] + 1, metrics

    with page.expect_response("**/api/live2d/save_model_parameters/**"):  # the copy in the model folder
        page.locator("#save-btn").click()
    page.wait_for_function("() => window.__stellarSavedPrefs.length === 1", timeout=5000)
    assert len(saved_file_requests) == 1


@pytest.mark.frontend
def test_live2d_parameter_editor_retranslates_persistent_error_and_post_load_locale_change(page: Page) -> None:
    """Switching locale must re-translate persistent danger status without changing tone/timers, and re-render retained A after failed B."""
    html = TEMPLATES.get_template("live2d_parameter_editor.html").render(static_asset_version="stellar-status-i18n")
    params_with_other = {
        "success": True,
        "parameters": [
            {"id": "ParamEyeLOpen", "name": "Eye L_Open", "groupId": "ParamGroupEye"},
            {"id": "ParamBlush", "name": "Blush", "groupId": "Other"},
        ],
        "parameter_groups": {
            "ParamGroupEye": {"id": "ParamGroupEye", "name": "Eye"},
        },
    }

    def route_handler(route):
        path = urlparse(route.request.url).path
        if path == "/live2d_parameter_editor":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if path.startswith("/static/"):
            if path.endswith(".model3.json"):
                route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(MOCK_MODEL_CONFIG))
                return
            if path in (
                "/static/libs/live2dcubismcore.min.js",
                "/static/libs/live2d.min.js",
                "/static/libs/pixi.min.js",
                "/static/libs/index.min.js",
                "/static/live2d/live2d-init.js",
            ):
                route.fulfill(status=200, content_type="application/javascript; charset=utf-8", body=b"/* mocked */")
                return
            asset = ROOT / path.lstrip("/")
            if asset.is_file():
                mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                if mime.startswith("text/") or mime in ("application/javascript", "application/json", "image/svg+xml"):
                    mime = f"{mime}; charset=utf-8"
                route.fulfill(status=200, content_type=mime, body=asset.read_bytes())
                return
            route.fulfill(status=404, body=b"")
            return
        if path == "/api/live2d/models":
            payload = MOCK_MODELS
        elif path.startswith("/api/live2d/model_parameters/"):
            payload = params_with_other
        elif path.startswith("/api/live2d/model_files/"):
            payload = {"success": True, "files": ["mao_pro.model3.json"]}
        elif path == "/api/config/steam_language":
            payload = {"success": True, "steam_language": "english", "i18n_language": "en"}
        else:
            payload = {"success": True, "ok": True}
        route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(payload, ensure_ascii=False))

    page.set_viewport_size({"width": 1280, "height": 820})
    page.add_init_script(
        """
        localStorage.setItem('neko-dark-mode', 'false');
        localStorage.setItem('i18nextLng', 'en');
        localStorage.setItem('neko_tutorial_parameter_editor', 'true');
        """
    )
    page.route("**/*", route_handler)
    page.goto("http://neko.test/live2d_parameter_editor", wait_until="domcontentloaded")
    page.wait_for_function("() => window.i18next && window.i18next.isInitialized", timeout=10000)
    page.wait_for_function("() => document.querySelectorAll('#model-select option').length >= 2", timeout=10000)
    page.evaluate(MOCK_LIVE2D_MANAGER_PATCH)

    page.evaluate(
        """() => {
            const origLoad = window.live2dManager.loadModel.bind(window.live2dManager);
            window.__rejectB = null;
            window.__bStarted = false;
            window.live2dManager.loadModel = async (cfg, opts) => {
                if (cfg && cfg.url && cfg.url.includes('yui_stellar')) {
                    window.__bStarted = true;
                    return new Promise((_, reject) => { window.__rejectB = reject; });
                }
                return origLoad(cfg, opts);
            };
        }"""
    )

    # Load model A in English and select 'Other' category.
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(0).click()
    page.wait_for_selector("#parameter-category-bar:not([hidden]) .l2d-category-chip[aria-selected='true']")
    page.locator("#parameter-category-tabs .l2d-category-chip", has_text="Other").click()

    # Start loading model B, switch en -> ja mid-load, then fail B while keeping A on stage.
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(1).click()
    page.wait_for_function("() => window.__bStarted === true", timeout=5000)

    page.evaluate(
        """async () => {
            await window.i18next.changeLanguage('ja');
            document.documentElement.lang = 'ja';
            window.dispatchEvent(new CustomEvent('localechange', { detail: { language: 'ja' } }));
        }"""
    )
    page.evaluate("() => window.__rejectB(new Error('RAW_BOOM_42'))")
    page.wait_for_function("() => document.getElementById('status').dataset.tone === 'danger'", timeout=5000)

    ja_locale = json.loads((ROOT / "static/locales/ja.json").read_text(encoding="utf-8"))["live2d"]["parameterEditor"]
    zh_locale = json.loads((ROOT / "static/locales/zh-CN.json").read_text(encoding="utf-8"))["live2d"]["parameterEditor"]
    after_fail = page.evaluate(
        """() => {
            const sel = document.querySelector('#parameter-category-tabs .l2d-category-chip[aria-selected="true"]');
            const st = document.getElementById('status-text');
            return {
                selectedChip: sel ? sel.textContent.trim() : null,
                statusText: st.textContent,
                statusTitle: st.title,
                tone: document.getElementById('status').dataset.tone,
            };
        }"""
    )
    assert after_fail["selectedChip"] == ja_locale["other"], after_fail
    assert after_fail["tone"] == "danger"
    assert after_fail["statusText"] == ja_locale["modelLoadFailed"].replace("{{error}}", "RAW_BOOM_42")
    assert after_fail["statusTitle"] == after_fail["statusText"]

    # Now switch ja -> zh-CN while persistent danger error is shown; status text & title must re-translate without tone/timer changes.
    page.evaluate(
        """async () => {
            const origSetTimeout = window.setTimeout.bind(window);
            window.__timersOnLocale = [];
            window.setTimeout = (fn, delay, ...args) => {
                if (typeof delay === 'number' && delay >= 500) {
                    window.__timersOnLocale.push(delay);
                }
                return origSetTimeout(fn, delay, ...args);
            };
            try {
                await window.i18next.changeLanguage('zh-CN');
                document.documentElement.lang = 'zh-CN';
                window.dispatchEvent(new CustomEvent('localechange', { detail: { language: 'zh-CN' } }));
            } finally {
                window.setTimeout = origSetTimeout;
            }
        }"""
    )
    after_retranslate = page.evaluate(
        """() => {
            const st = document.getElementById('status-text');
            return {
                statusText: st.textContent,
                statusTitle: st.title,
                tone: document.getElementById('status').dataset.tone,
                timers: window.__timersOnLocale,
            };
        }"""
    )
    assert after_retranslate["tone"] == "danger"
    assert after_retranslate["timers"] == []
    assert after_retranslate["statusText"] == zh_locale["modelLoadFailed"].replace("{{error}}", "RAW_BOOM_42")
    assert after_retranslate["statusTitle"] == after_retranslate["statusText"]


@pytest.mark.frontend
def test_live2d_parameter_editor_queues_rapid_model_switches_without_stage_desync(page: Page) -> None:
    """Selecting C while B holds live2dManager's load lock must queue C after B and never desync stage vs editor."""
    html = TEMPLATES.get_template("live2d_parameter_editor.html").render(static_asset_version="stellar-queue")
    three_models = {
        "success": True,
        "models": [
            {"name": "model_a", "display_name": "Model A", "path": "/static/model_a/a.model3.json"},
            {"name": "model_b", "display_name": "Model B", "path": "/static/model_b/b.model3.json"},
            {"name": "model_c", "display_name": "Model C", "path": "/static/model_c/c.model3.json"},
        ],
    }

    def route_handler(route):
        path = urlparse(route.request.url).path
        if path == "/live2d_parameter_editor":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if path.startswith("/static/"):
            if path.endswith(".model3.json"):
                route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(MOCK_MODEL_CONFIG))
                return
            if path in (
                "/static/libs/live2dcubismcore.min.js",
                "/static/libs/live2d.min.js",
                "/static/libs/pixi.min.js",
                "/static/libs/index.min.js",
                "/static/live2d/live2d-init.js",
            ):
                route.fulfill(status=200, content_type="application/javascript; charset=utf-8", body=b"/* mocked */")
                return
            asset = ROOT / path.lstrip("/")
            if asset.is_file():
                mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                if mime.startswith("text/") or mime in ("application/javascript", "application/json", "image/svg+xml"):
                    mime = f"{mime}; charset=utf-8"
                route.fulfill(status=200, content_type=mime, body=asset.read_bytes())
                return
            route.fulfill(status=404, body=b"")
            return
        if path == "/api/live2d/models":
            payload = three_models
        elif path.startswith("/api/live2d/model_parameters/"):
            payload = MOCK_PARAMETERS
        elif path.startswith("/api/live2d/model_files/"):
            payload = {"success": True, "files": ["model.model3.json"]}
        else:
            payload = {"success": True, "ok": True}
        route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(payload, ensure_ascii=False))

    page.set_viewport_size({"width": 1280, "height": 820})
    page.add_init_script(
        """
        localStorage.setItem('neko-dark-mode', 'false');
        localStorage.setItem('i18nextLng', 'zh-CN');
        localStorage.setItem('neko_tutorial_parameter_editor', 'true');
        """
    )
    page.route("**/*", route_handler)
    page.goto("http://neko.test/live2d_parameter_editor", wait_until="domcontentloaded")
    page.wait_for_function("() => document.querySelectorAll('#model-select option').length >= 3", timeout=10000)
    page.evaluate(MOCK_LIVE2D_MANAGER_PATCH)

    page.evaluate(
        """() => {
            const baseModel = window.live2dManager.getCurrentModel();
            const mkModel = (url) => ({
                x: baseModel.x,
                y: baseModel.y,
                scale: { ...baseModel.scale },
                internalModel: {
                    coreModel: baseModel.internalModel.coreModel,
                    settings: { url },
                },
            });
            window.__lockCollisions = 0;
            window.__loadOrder = [];
            window.__releaseB = null;
            window.__failC = false;
            window.live2dManager._isLoadingModel = false;
            window.live2dManager._currentModel = null;
            window.live2dManager._lastLoadedModelPath = '';
            window.live2dManager.getCurrentModel = function () { return this._currentModel; };
            window.live2dManager.loadModel = async function (cfg) {
                if (this._isLoadingModel) {
                    window.__lockCollisions += 1;
                    throw new Error('Model is already loading.');
                }
                this._isLoadingModel = true;
                window.__loadOrder.push(cfg.url);
                try {
                    if (cfg.url.includes('/model_b/')) {
                        await new Promise((resolve) => { window.__releaseB = resolve; });
                    }
                    if (cfg.url.includes('/model_c/') && window.__failC) {
                        throw new Error('C_FAILED_BEFORE_SWAP');
                    }
                    const nextModel = mkModel(cfg.url);
                    this._currentModel = nextModel;
                    this._lastLoadedModelPath = cfg.url;
                    return nextModel;
                } finally {
                    this._isLoadingModel = false;
                }
            };
        }"""
    )

    # 1. Load Model A.
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(0).click()
    page.wait_for_function("() => window.live2dManager._lastLoadedModelPath.includes('/model_a/')", timeout=5000)

    # 2. Pick B (stalls inside live2dManager.loadModel), then while B is in flight pick C (which will fail before swap).
    page.evaluate("() => { window.__failC = true; }")
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(1).click()
    page.wait_for_function("() => typeof window.__releaseB === 'function'", timeout=5000)

    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(2).click()

    # Release B -> B commits to stage, then queued C runs and fails preserving B -> editor must stay synced to B!
    page.evaluate("() => window.__releaseB()")
    page.wait_for_function("() => document.getElementById('status').dataset.tone === 'danger'", timeout=5000)

    after_c_fail = page.evaluate(
        """() => ({
            lockCollisions: window.__lockCollisions,
            loadOrder: window.__loadOrder.slice(),
            stagePath: window.live2dManager._lastLoadedModelPath,
            selectValue: document.getElementById('model-select').value,
        })"""
    )
    assert after_c_fail["lockCollisions"] == 0, after_c_fail
    assert after_c_fail["loadOrder"] == [
        "/static/model_a/a.model3.json",
        "/static/model_b/b.model3.json",
        "/static/model_c/c.model3.json",
    ], after_c_fail
    assert after_c_fail["stagePath"] == "/static/model_b/b.model3.json", after_c_fail
    assert after_c_fail["selectValue"] == "model_b", after_c_fail

    # 3. Now let C succeed while queued behind B -> final stage and editor both land cleanly on C.
    page.evaluate("() => { window.__failC = false; window.__releaseB = null; }")
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(0).click()
    page.wait_for_function("() => window.live2dManager._lastLoadedModelPath.includes('/model_a/')", timeout=5000)

    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(1).click()
    page.wait_for_function("() => typeof window.__releaseB === 'function'", timeout=5000)

    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(2).click()
    page.evaluate("() => window.__releaseB()")

    page.wait_for_function(
        "() => window.live2dManager._lastLoadedModelPath.includes('/model_c/') && document.getElementById('status').dataset.tone === 'ok'",
        timeout=5000,
    )
    assert page.evaluate("() => window.__lockCollisions") == 0
    assert page.evaluate("() => document.getElementById('model-select').value") == "model_c"


@pytest.mark.frontend
def test_live2d_parameter_editor_save_uses_captured_model_info_when_switch_clears_state(page: Page) -> None:
    """Completing a save after a concurrent failed switch cleared currentModelInfo must still broadcast A and succeed."""
    _mount_editor(page, theme="light", load_first_model=True)

    page.evaluate(
        """() => {
            window.__capturedBroadcasts = [];
            window.addEventListener('storage', (ev) => {
                if (ev.key === 'nekopage_message' && ev.newValue) {
                    try { window.__capturedBroadcasts.push(JSON.parse(ev.newValue)); } catch (_) {}
                }
            });
            window.__resolveSavePref = null;
            const origSavePref = window.live2dManager.saveUserPreferences.bind(window.live2dManager);
            window.live2dManager.saveUserPreferences = async (...args) => {
                await new Promise((resolve) => { window.__resolveSavePref = resolve; });
                return origSavePref(...args);
            };
            window.live2dManager.loadModel = async () => {
                window.live2dManager._currentModel = null;
                throw new Error('SWITCH_DESTROYED_STAGE');
            };
            window.live2dManager.getCurrentModel = () => window.live2dManager._currentModel;
        }"""
    )

    page.locator("#save-btn").click()
    page.wait_for_function("() => typeof window.__resolveSavePref === 'function'", timeout=5000)

    # Trigger a model switch that removes stage model A and fails -> runs clearLoadedModelState().
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").nth(1).click()
    page.wait_for_function(
        "() => !document.body.classList.contains('has-loaded-model') && document.getElementById('status').dataset.tone === 'danger'",
        timeout=5000,
    )

    # Now let A's in-flight save finish: must NOT throw reading null currentModelInfo,
    # must broadcast A, and must NOT overwrite B's persistent danger error on the status bar!
    page.evaluate("() => window.__resolveSavePref()")
    page.wait_for_function(
        "() => window.__capturedBroadcasts.some((m) => m.action === 'reload_model_parameters')",
        timeout=5000,
    )
    page.wait_for_timeout(80)

    result = page.evaluate(
        """() => ({
            tone: document.getElementById('status').dataset.tone,
            broadcasts: window.__capturedBroadcasts.filter((m) => m.action === 'reload_model_parameters'),
        })"""
    )
    assert result["tone"] == "danger", result
    assert len(result["broadcasts"]) == 1, result
    assert result["broadcasts"][0]["model_name"] == "mao_pro"
    assert result["broadcasts"][0]["model_path"] == "/static/mao_pro/mao_pro.model3.json"


@pytest.mark.frontend
def test_live2d_parameter_editor_preserves_distinct_cdi_group_ids_across_merged_zh_roundtrip(page: Page) -> None:
    """Selecting 'Eyes' (distinct from 'Eye') across en -> zh-CN (merged) -> en must restore 'Eyes', not 'Eye'."""
    html = TEMPLATES.get_template("live2d_parameter_editor.html").render(static_asset_version="stellar-cdi-roundtrip")
    dual_eye_params = {
        "success": True,
        "parameters": [
            {"id": "ParamEyeLOpen", "name": "Eye L_Open", "groupId": "ParamGroupEye"},
            {"id": "ParamEyeROpen", "name": "Eye R_Open", "groupId": "ParamGroupEyes"},
            {"id": "ParamMouthForm", "name": "Mouth_Form", "groupId": "ParamGroupMouth"},
        ],
        "parameter_groups": {
            "ParamGroupEye": {"id": "ParamGroupEye", "name": "Eye"},
            "ParamGroupEyes": {"id": "ParamGroupEyes", "name": "Eyes"},
            "ParamGroupMouth": {"id": "ParamGroupMouth", "name": "Mouth"},
        },
    }

    def route_handler(route):
        path = urlparse(route.request.url).path
        if path == "/live2d_parameter_editor":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if path.startswith("/static/"):
            if path.endswith(".model3.json"):
                route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(MOCK_MODEL_CONFIG))
                return
            if path in (
                "/static/libs/live2dcubismcore.min.js",
                "/static/libs/live2d.min.js",
                "/static/libs/pixi.min.js",
                "/static/libs/index.min.js",
                "/static/live2d/live2d-init.js",
            ):
                route.fulfill(status=200, content_type="application/javascript; charset=utf-8", body=b"/* mocked */")
                return
            asset = ROOT / path.lstrip("/")
            if asset.is_file():
                mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                if mime.startswith("text/") or mime in ("application/javascript", "application/json", "image/svg+xml"):
                    mime = f"{mime}; charset=utf-8"
                route.fulfill(status=200, content_type=mime, body=asset.read_bytes())
                return
            route.fulfill(status=404, body=b"")
            return
        if path == "/api/live2d/models":
            payload = MOCK_MODELS
        elif path.startswith("/api/live2d/model_parameters/"):
            payload = dual_eye_params
        elif path.startswith("/api/live2d/model_files/"):
            payload = {"success": True, "files": ["mao_pro.model3.json"]}
        elif path == "/api/config/steam_language":
            payload = {"success": True, "steam_language": "english", "i18n_language": "en"}
        else:
            payload = {"success": True, "ok": True}
        route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(payload, ensure_ascii=False))

    page.set_viewport_size({"width": 1280, "height": 820})
    page.add_init_script(
        """
        localStorage.setItem('neko-dark-mode', 'false');
        localStorage.setItem('i18nextLng', 'en');
        localStorage.setItem('neko_tutorial_parameter_editor', 'true');
        """
    )
    page.route("**/*", route_handler)
    page.goto("http://neko.test/live2d_parameter_editor", wait_until="domcontentloaded")
    page.wait_for_function("() => window.i18next && window.i18next.isInitialized", timeout=10000)
    page.wait_for_function("() => document.querySelectorAll('#model-select option').length >= 2", timeout=10000)
    page.evaluate(MOCK_LIVE2D_MANAGER_PATCH)

    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").first.click()
    page.wait_for_selector("#parameter-category-bar:not([hidden]) .l2d-category-chip[aria-selected='true']")

    # Select 'Eyes' (NOT 'Eye'), roundtrip en -> zh-CN -> en, and verify 'Eyes' is preserved.
    page.locator("#parameter-category-tabs .l2d-category-chip", has_text=re.compile(r"^Eyes$")).click()
    for lang in ("zh-CN", "en"):
        page.evaluate(
            """async (targetLang) => {
                await window.i18next.changeLanguage(targetLang);
                document.documentElement.lang = targetLang;
                window.dispatchEvent(new CustomEvent('localechange', { detail: { language: targetLang } }));
            }""",
            lang,
        )
    roundtrip_group = page.evaluate(
        "() => document.querySelector('#parameter-category-tabs .l2d-category-chip[aria-selected=\"true\"]')?.textContent.trim()"
    )
    assert roundtrip_group == "Eyes", roundtrip_group

    # Also verify 'All' mode expanded state preserves only 'Eyes' (not 'Eye') across en -> zh-CN -> en.
    page.locator("#parameter-category-all").click()
    page.locator(".parameter-group[data-group-name='Eye'] .group-header").click()
    page.locator(".parameter-group[data-group-name='Eyes'] .group-header").click()
    for lang in ("zh-CN", "en"):
        page.evaluate(
            """async (targetLang) => {
                await window.i18next.changeLanguage(targetLang);
                document.documentElement.lang = targetLang;
                window.dispatchEvent(new CustomEvent('localechange', { detail: { language: targetLang } }));
            }""",
            lang,
        )
    expanded_after = page.evaluate(
        "() => Array.from(document.querySelectorAll('.parameter-group.expanded:not(.parameter-group-empty)')).map((g) => g.dataset.groupName)"
    )
    assert expanded_after == ["Eyes"], expanded_after


@pytest.mark.frontend
def test_live2d_parameter_editor_aba_load_only_loads_a_once_and_preserves_slider_edits(page: Page) -> None:
    """Selecting A -> B -> A while A is still loading must cancel B and load A only once without clobbering slider edits."""
    _mount_editor(page, theme="light", load_first_model=False)
    page.evaluate(
        """() => {
            const origLoadModel = window.live2dManager.loadModel.bind(window.live2dManager);
            window.__abaLoads = [];
            window.__releaseFirstLoad = null;
            window.live2dManager.loadModel = (cfg, opts) => {
                const url = cfg && cfg.url ? cfg.url : '';
                const name = url.includes('yui_stellar') ? 'yui_stellar' : 'mao_pro';
                window.__abaLoads.push(name);
                if (window.__abaLoads.length === 1) {
                    return new Promise((resolve, reject) => {
                        window.__releaseFirstLoad = () => origLoadModel(cfg, opts).then(resolve, reject);
                    });
                }
                return origLoadModel(cfg, opts);
            };
        }"""
    )

    # Start loading A (mao_pro), then while in-flight queue B (yui_stellar) and immediately switch back to A (mao_pro).
    page.evaluate(
        """() => {
            const sel = document.getElementById('model-select');
            sel.value = 'mao_pro';
            sel.dispatchEvent(new Event('change', { bubbles: true }));
        }"""
    )
    page.wait_for_function("() => window.__abaLoads.length === 1 && typeof window.__releaseFirstLoad === 'function'", timeout=5000)

    # While loading, Save and Reset All buttons must be disabled.
    assert page.locator("#save-btn").is_disabled()
    assert page.locator("#reset-all-btn").is_disabled()

    page.evaluate(
        """() => {
            const sel = document.getElementById('model-select');
            sel.value = 'yui_stellar';
            sel.dispatchEvent(new Event('change', { bubbles: true }));
            sel.value = 'mao_pro';
            sel.dispatchEvent(new Event('change', { bubbles: true }));
            window.__releaseFirstLoad();
        }"""
    )
    page.wait_for_function("() => document.getElementById('status').dataset.tone === 'ok'", timeout=5000)

    # Edit a slider, then verify no second reload of A happens and the edit stays intact.
    page.evaluate(
        """() => {
            const input = document.querySelector('.parameter-item[data-param-id="ParamEyeLOpen"] .parameter-input');
            input.value = '0.42';
            input.dispatchEvent(new Event('input', { bubbles: true }));
        }"""
    )
    page.wait_for_timeout(120)
    state = page.evaluate(
        """() => ({
            loads: window.__abaLoads.slice(),
            val: document.querySelector('.parameter-item[data-param-id="ParamEyeLOpen"] .parameter-input')?.value,
            saveDisabled: document.getElementById('save-btn').disabled,
        })"""
    )
    assert state == {"loads": ["mao_pro"], "val": "0.42", "saveDisabled": False}, state


@pytest.mark.frontend
def test_live2d_parameter_editor_first_load_failure_restores_empty_placeholder(page: Page) -> None:
    """When the very first model load fails and clears the stage, the empty placeholder group must be restored and interactive."""
    _mount_editor(page, theme="light", load_first_model=False)
    page.evaluate(
        """() => {
            window.live2dManager.loadModel = async () => {
                throw new Error('forced_first_load_failure');
            };
        }"""
    )
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").first.click()
    page.wait_for_function("() => document.getElementById('status').dataset.tone === 'danger'", timeout=5000)

    restored = page.evaluate(
        """() => {
            const group = document.querySelector('#parameters-list .parameter-group-empty');
            const header = document.querySelector('#parameters-list .group-header-empty');
            const hint = document.querySelector('#parameters-list .empty-hint-text');
            return {
                hasGroup: Boolean(group),
                headerVisible: Boolean(header && header.getBoundingClientRect().height > 0),
                headerText: header ? header.textContent.trim() : '',
                hasHint: Boolean(hint),
            };
        }"""
    )
    assert restored["hasGroup"] is True, restored
    assert restored["headerVisible"] is True, restored
    assert len(restored["headerText"]) > 0, restored
    assert restored["hasHint"] is True, restored

    # Restored empty group placeholder must still toggle when clicked.
    page.locator("#parameters-list .group-header-empty").click()
    assert page.evaluate("() => document.querySelector('#parameters-list .parameter-group-empty').classList.contains('expanded')") is True


@pytest.mark.frontend
def test_live2d_parameter_editor_mirror_save_warning_uses_localized_en_copy_and_preserves_scroll(page: Page) -> None:
    """Mirror save warning must render English locale copy (not Chinese fallback or raw key), and locale change must preserve scrollTop."""
    _mount_editor(page, theme="light", load_first_model=False)
    page.wait_for_function("() => Boolean(window.i18next && window.i18next.isInitialized)", timeout=5000)
    page.evaluate(
        """async () => {
            await window.i18next.changeLanguage('en');
            document.documentElement.lang = 'en';
            window.dispatchEvent(new CustomEvent('localechange', { detail: { language: 'en' } }));
        }"""
    )

    # Intercept mirror parameters POST to fail while user preferences save succeeds.
    page.route(
        "**/api/live2d/save_model_parameters/**",
        lambda route: route.fulfill(
            status=500,
            content_type="application/json; charset=utf-8",
            body=json.dumps({"success": False, "error": "disk_readonly"}),
        )
        if route.request.method == "POST"
        else route.fallback(),
    )
    page.locator("#model-select-btn").click()
    page.wait_for_selector(".nk-select__menu .nk-select__option")
    page.locator(".nk-select__menu .nk-select__option").first.click()
    page.wait_for_selector("#parameter-category-bar:not([hidden]) .l2d-category-chip[aria-selected='true']")

    page.locator("#save-btn").click()
    page.wait_for_function("() => document.getElementById('status').dataset.tone === 'warn'", timeout=5000)

    en_locale = json.loads((ROOT / "static" / "locales" / "en.json").read_text(encoding="utf-8"))
    expected_en_warn = en_locale["live2d"]["parameterEditor"]["modelDirectoryMirrorSaveWarning"]
    status_text = page.evaluate("() => document.getElementById('status-text').textContent.trim()")
    assert status_text == expected_en_warn

    # Switch to All mode, expand groups so list scrolls, scroll down, then switch locale and verify scrollTop is preserved.
    page.locator("#parameter-category-all").click()
    scroll_check = page.evaluate(
        """async () => {
            document.querySelectorAll('.parameter-group:not(.parameter-group-empty) .group-header').forEach((h) => {
                if (h.getAttribute('aria-expanded') !== 'true') h.click();
            });
            const list = document.getElementById('parameters-list');
            list.style.maxHeight = '120px';
            list.scrollTop = 48;
            const before = list.scrollTop;
            await window.i18next.changeLanguage('ja');
            document.documentElement.lang = 'ja';
            window.dispatchEvent(new CustomEvent('localechange', { detail: { language: 'ja' } }));
            const after = list.scrollTop;
            return { before, after };
        }"""
    )
    assert scroll_check["before"] > 0, scroll_check
    assert abs(scroll_check["after"] - scroll_check["before"]) <= 2, scroll_check


@pytest.mark.frontend
def test_live2d_parameter_editor_aba_load_retries_when_first_attempt_fails(page: Page) -> None:
    """Selecting B -> C -> B while first B is in-flight must retain retry if first B fails."""
    _mount_editor(page, theme="light", load_first_model=False)
    page.evaluate(
        """() => {
            const origLoadModel = window.live2dManager.loadModel.bind(window.live2dManager);
            window.__retryLoads = [];
            window.__failFirstAttempt = null;
            window.live2dManager.loadModel = (cfg, opts) => {
                const url = cfg && cfg.url ? cfg.url : '';
                const name = url.includes('yui_stellar') ? 'yui_stellar' : 'mao_pro';
                window.__retryLoads.push(name);
                if (window.__retryLoads.length === 1) {
                    return new Promise((_resolve, reject) => {
                        window.__failFirstAttempt = () => reject(new Error('TRANSIENT_LOAD_ERR'));
                    });
                }
                return origLoadModel(cfg, opts);
            };
        }"""
    )

    page.evaluate(
        """() => {
            const sel = document.getElementById('model-select');
            sel.value = 'yui_stellar';
            sel.dispatchEvent(new Event('change', { bubbles: true }));
        }"""
    )
    page.wait_for_function("() => window.__retryLoads.length === 1 && typeof window.__failFirstAttempt === 'function'", timeout=5000)

    # Queue C (mao_pro) then switch back to B (yui_stellar), then fail first B attempt -> must retry B and succeed.
    page.evaluate(
        """() => {
            const sel = document.getElementById('model-select');
            sel.value = 'mao_pro';
            sel.dispatchEvent(new Event('change', { bubbles: true }));
            sel.value = 'yui_stellar';
            sel.dispatchEvent(new Event('change', { bubbles: true }));
            window.__failFirstAttempt();
        }"""
    )
    page.wait_for_function("() => document.getElementById('status').dataset.tone === 'ok'", timeout=5000)
    state = page.evaluate(
        """() => ({
            loads: window.__retryLoads.slice(),
            selected: document.getElementById('model-select').value,
            hasLoadedClass: document.body.classList.contains('has-loaded-model'),
        })"""
    )
    assert state == {"loads": ["yui_stellar", "yui_stellar"], "selected": "yui_stellar", "hasLoadedClass": True}, state


@pytest.mark.frontend
def test_live2d_parameter_editor_aborts_stalled_prestage_fetch_when_superseded(page: Page) -> None:
    """Switching from a model stalled on pre-stage config fetch to another model must abort the stale fetch and load the new model."""
    _mount_editor(page, theme="light", load_first_model=False)
    page.evaluate(
        """() => {
            const origFetch = window.fetch.bind(window);
            window.__abortedUrls = [];
            window.__stalledFetchEntered = false;
            window.fetch = (input, init = {}) => {
                const url = typeof input === 'string' ? input : (input && input.url) || '';
                if (url.includes('yui.model3.json')) {
                    window.__stalledFetchEntered = true;
                    return new Promise((_resolve, reject) => {
                        if (init && init.signal) {
                            init.signal.addEventListener('abort', () => {
                                window.__abortedUrls.push(url);
                                reject(new DOMException('Aborted', 'AbortError'));
                            }, { once: true });
                        }
                    });
                }
                return origFetch(input, init);
            };
        }"""
    )

    # Start loading yui_stellar (stalls at model3.json fetch), then switch to mao_pro.
    page.evaluate(
        """() => {
            const sel = document.getElementById('model-select');
            sel.value = 'yui_stellar';
            sel.dispatchEvent(new Event('change', { bubbles: true }));
        }"""
    )
    page.wait_for_function("() => window.__stalledFetchEntered === true", timeout=5000)

    page.evaluate(
        """() => {
            const sel = document.getElementById('model-select');
            sel.value = 'mao_pro';
            sel.dispatchEvent(new Event('change', { bubbles: true }));
        }"""
    )
    page.wait_for_function("() => document.getElementById('status').dataset.tone === 'ok'", timeout=5000)
    state = page.evaluate(
        """() => ({
            abortedCount: window.__abortedUrls.length,
            selected: document.getElementById('model-select').value,
            hasLoadedClass: document.body.classList.contains('has-loaded-model'),
        })"""
    )
    assert state == {"abortedCount": 1, "selected": "mao_pro", "hasLoadedClass": True}, state


@pytest.mark.frontend
def test_live2d_parameter_editor_category_scroll_respects_reduced_motion(page: Page) -> None:
    """Category chip scrollIntoView must use instant behavior under prefers-reduced-motion: reduce and smooth otherwise."""
    _mount_editor(page, theme="light", load_first_model=True)
    page.evaluate(
        """() => {
            window.__scrollCalls = [];
            const origScrollIntoView = Element.prototype.scrollIntoView;
            Element.prototype.scrollIntoView = function(opts) {
                if (this.classList && this.classList.contains('l2d-category-chip')) {
                    window.__scrollCalls.push(opts && opts.behavior);
                }
                return origScrollIntoView.call(this, opts);
            };
        }"""
    )

    page.emulate_media(reduced_motion="reduce")
    page.locator("#parameter-category-tabs .l2d-category-chip").nth(1).click()
    reduced_behavior = page.evaluate("() => window.__scrollCalls.at(-1)")
    assert reduced_behavior == "auto", reduced_behavior

    page.emulate_media(reduced_motion="no-preference")
    page.locator("#parameter-category-tabs .l2d-category-chip").nth(0).click()
    normal_behavior = page.evaluate("() => window.__scrollCalls.at(-1)")
    assert normal_behavior == "smooth", normal_behavior


@pytest.mark.frontend
def test_live2d_parameter_editor_reselecting_loaded_model_does_not_jam_future_switches(page: Page) -> None:
    """Re-selecting the already-loaded model (e.g. fallback dropdown same-value change) must not retain a completed queue task and block switching to another model."""
    _mount_editor(page, theme="light", load_first_model=True)
    page.evaluate(
        """() => {
            const origLoadModel = window.live2dManager.loadModel.bind(window.live2dManager);
            window.__switchLoads = [];
            window.live2dManager.loadModel = (cfg, opts) => {
                const url = cfg && cfg.url ? cfg.url : '';
                window.__switchLoads.push(url.includes('yui') ? 'yui_stellar' : 'mao_pro');
                return origLoadModel(cfg, opts);
            };
        }"""
    )

    # Dispatch a same-value change event for the already-loaded mao_pro, then switch to yui_stellar.
    page.evaluate(
        """() => {
            const sel = document.getElementById('model-select');
            sel.value = 'mao_pro';
            sel.dispatchEvent(new Event('change', { bubbles: true }));
        }"""
    )
    page.wait_for_timeout(80)
    assert page.evaluate("() => window.__switchLoads.slice()") == []

    page.evaluate(
        """() => {
            const sel = document.getElementById('model-select');
            sel.value = 'yui_stellar';
            sel.dispatchEvent(new Event('change', { bubbles: true }));
        }"""
    )
    page.wait_for_function("() => window.__switchLoads.includes('yui_stellar')", timeout=5000)
    page.wait_for_function("() => document.getElementById('model-select').value === 'yui_stellar' && !document.getElementById('save-btn').disabled", timeout=5000)
    assert page.evaluate("() => window.__switchLoads.slice()") == ["yui_stellar"]

