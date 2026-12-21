"""Stellar Window (Qingchuang & Xinghui + Anti-Flat) contract tests for /model_manager.

Zero-backend Playwright contract tests mounting templates/model_manager.html with real
static assets and mocked JSON APIs to verify:
  - Qingchuang (light), Xinghui (dark), and Blackgold palette token switching
  - Strict typography (registered --nk-font* families, 7-step sizes, font-weight <= 500)
  - Off-theme color hygiene (no sky-blue in dark, no stray gold in light)
  - Anti-flat geometry (above-the-fold model selector/tabs, collapsed profiler, single primary CTA,
    trailing danger action, model_workshop_enabled parity)
  - Core interactions (category .nk-seg tabs, model dropdown, profiler expand, delete modal,
    3D VRM/MMD settings sliders & switch)
"""

from __future__ import annotations

import json
import mimetypes
import re
from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse

import jinja2
import pytest
from PIL import Image
from playwright.sync_api import Page

from main_routers.pages_router import _vrm_defaults_ctx

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(str(ROOT / "templates")),
    autoescape=jinja2.select_autoescape(["html"]),
)

MOCK_LIVE2D_MODELS = [
    {"name": "mao_pro", "path": "/static/mao_pro/mao_pro.model3.json", "source": "builtin"},
    {"name": "xiaokui_custom", "path": "/user_live2d/xiaokui_custom/xiaokui.model3.json", "source": "local_upload"},
]

MOCK_USER_LIVE2D_MODELS = {
    "success": True,
    "models": [
        {"name": "xiaokui_custom", "path": "/user_live2d/xiaokui_custom/xiaokui.model3.json", "source": "local_upload", "type": "live2d"},
    ],
}

MOCK_VRM_MODELS = {
    "success": True,
    "models": [
        {"name": "Sister VRM", "filename": "sister.vrm", "url": "/static/vrm/sister.vrm", "location": "builtin"},
        {"name": "Starlight VRM", "filename": "starlight.vrm", "url": "/user_vrm/starlight.vrm", "location": "user"},
    ],
}

MOCK_MMD_MODELS = {
    "success": True,
    "models": [
        {"name": "Miku Stellar", "filename": "miku.pmx", "url": "/user_mmd/miku/miku.pmx", "location": "user", "size": 1048576},
    ],
}

MOCK_PNGTUBER_MODELS = {
    "success": True,
    "models": [
        {"name": "Neko PNG", "folder": "neko_png", "location": "user", "url": "/user_pngtuber/neko_png"},
    ],
}


def _mount_model_manager(
    page: Page,
    *,
    theme: str = "light",
    palette: str | None = None,
    viewport: tuple[int, int] = (1280, 820),
    model_workshop_enabled: bool = True,
    route_path: str = "/model_manager",
    settle_ms: int = 240,
) -> list[str]:
    html = TEMPLATES.get_template("model_manager.html").render(
        static_asset_version="stellar-test",
        model_workshop_enabled=model_workshop_enabled,
        **_vrm_defaults_ctx(),
    )
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))

    def route_handler(route):
        url = urlparse(route.request.url)
        host = url.hostname or ""
        path = url.path

        if host and host != "neko.test":
            route.abort()
            return

        if path in ("/model_manager", "/l2d"):
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return

        if path.startswith("/static/"):
            # Stub heavy WebGL/Live2D runtime libs so zero-backend contract tests stay fast & deterministic.
            if path in (
                "/static/libs/live2dcubismcore.min.js",
                "/static/libs/live2d.min.js",
                "/static/libs/pixi.min.js",
                "/static/libs/index.min.js",
                "/static/libs/driver.min.js",
            ):
                route.fulfill(status=200, content_type="application/javascript; charset=utf-8", body="")
                return
            if path == "/static/libs/three.module.js":
                route.fulfill(status=200, content_type="application/javascript; charset=utf-8", body="export default {};")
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

        if path == "/api/config/page_config":
            payload = {
                "success": True,
                "lanlan_name": "小葵",
                "language": "zh-CN",
                "autostart_csrf_token": "stellar-csrf-token",
            }
        elif path == "/api/config/steam_language":
            payload = {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "CN",
                "is_mainland_china": True,
            }
        elif path == "/api/characters":
            payload = {
                "猫娘": {"小葵": {"live2d": "mao_pro", "model_type": "live2d"}},
                "current_lanlan": "小葵",
            }
        elif path == "/api/live2d/models":
            payload = MOCK_LIVE2D_MODELS
        elif path == "/api/live2d/current_model":
            payload = {"success": True, "model_name": "mao_pro", "model_type": "live2d"}
        elif path == "/api/live2d/user_models":
            payload = MOCK_USER_LIVE2D_MODELS
        elif path.startswith("/api/live2d/model_files/"):
            payload = {
                "success": True,
                "motion_files": ["motions/wave.motion3.json", "motions/nod.motion3.json"],
                "expression_files": ["expressions/happy.exp3.json", "expressions/shy.exp3.json"],
            }
        elif path.startswith("/api/live2d/emotion_mapping/"):
            payload = {"success": True, "config": {"motions": {}, "expressions": {"常驻": ["expressions/happy.exp3.json"]}}}
        elif path == "/api/model/vrm/models":
            payload = MOCK_VRM_MODELS
        elif path == "/api/model/vrm/animations":
            payload = {"success": True, "animations": [{"name": "待机呼吸", "url": "/static/vrm/animations/wait01.vrma"}]}
        elif path == "/api/model/mmd/models":
            payload = MOCK_MMD_MODELS
        elif path in ("/api/model/mmd/animations", "/api/model/mmd/animations/list"):
            payload = {"success": True, "animations": [{"name": "星光舞步", "url": "/user_mmd/animations/star.vmd", "location": "user"}]}
        elif path == "/api/model/pngtuber/models":
            payload = MOCK_PNGTUBER_MODELS
        elif path == "/api/model/pngtuber/optional":
            payload = {"success": True, "models": []}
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
        localStorage.setItem('modelType', 'live2d');
        localStorage.setItem('neko_tutorial_model_manager', 'true');
        localStorage.setItem('neko_tutorial_live2d', 'true');
        localStorage.setItem('neko_tutorial_vrm', 'true');
        localStorage.setItem('neko_tutorial_mmd', 'true');
        """
    )
    page.route("**/*", route_handler)
    page.goto(f"http://neko.test{route_path}", wait_until="domcontentloaded")
    page.wait_for_selector("#sidebar.mm-sidebar", timeout=10000)
    page.wait_for_selector("#profiler-mount .profiler-panel", timeout=10000)
    page.wait_for_function("() => !window.i18next || window.i18next.isInitialized", timeout=10000)
    if palette:
        page.evaluate("(id) => window.nekoTheme && window.nekoTheme.palettes && window.nekoTheme.palettes.set(id)", palette)
    elif theme == "dark":
        page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
    else:
        page.evaluate("() => document.documentElement.removeAttribute('data-theme')")
    if settle_ms > 0:
        page.wait_for_timeout(settle_ms)
    return errors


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
                'warn', 'profiler-badge-warmup', 'profiler-rating-medium', 'save-position-btn::after',
            ].some((word) => key.includes(word));

            const bodyFont = first(getComputedStyle(document.body).fontFamily);
            const titleNode = document.querySelector('.nk-page-header__title');
            const titleFont = titleNode ? first(getComputedStyle(titleNode).fontFamily) : null;
            const fontIssues = [];
            const colorIssues = [];
            let maxWeight = 0;

            for (const node of [document.body, ...Array.from(document.body.querySelectorAll('*'))]) {
                if (['SCRIPT', 'STYLE', 'LINK', 'IMG', 'CANVAS', 'OPTION'].includes(node.tagName)) continue;
                if (node.closest('.mm-legacy-type-bridge')) continue;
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
                    const size = Math.round(parseFloat(cs.fontSize) * 10) / 10;
                    const weight = Number(cs.fontWeight);
                    if (weight > maxWeight) maxWeight = weight;
                    const issues = [];
                    if (!allowedFonts.includes(family)) issues.push(`font=${family}`);
                    if (!allowedSizes.includes(size)) issues.push(`size=${size}px`);
                    if (weight > 500) issues.push(`weight=${weight}`);
                    if (issues.length) {
                        fontIssues.push(`${node.tagName.toLowerCase()}#${node.id || ''}.${String(node.className || '').trim()}: ${issues.join(', ')} (${ownText.slice(0, 14)})`);
                    }
                }

                for (const pseudo of ['', '::before', '::after']) {
                    const pcs = getComputedStyle(node, pseudo || null);
                    if (pcs.display === 'none' || pcs.visibility === 'hidden' || Number(pcs.opacity) === 0) continue;
                    if (pseudo && (pcs.content === 'none' || pcs.content === 'normal')) continue;
                    const cls = (typeof node.className === 'string' ? node.className : '')
                        .split(/\\s+/).filter(Boolean).slice(0, 3).join('.');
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


def test_css_has_zero_dark_theme_overrides() -> None:
    for rel in ("static/css/model_manager.css", "static/css/model-profiler.css"):
        raw = (ROOT / rel).read_text(encoding="utf-8")
        text = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)
        assert '[data-theme="dark"]' not in text, f"{rel} must not override [data-theme=\"dark\"]"
        assert "[data-theme='dark']" not in text, f"{rel} must not override [data-theme='dark']"


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_model_manager_stellar_typography_and_theme_tokens(page: Page, theme: str) -> None:
    _mount_model_manager(page, theme=theme, model_workshop_enabled=True)
    audit = _audit_typography_and_theme(page, theme=theme)
    assert audit["bodyFontMatches"] is True
    assert audit["titleFontMatches"] is True
    assert audit["maxWeight"] <= 500
    assert audit["fontIssues"] == []
    assert audit["colorIssues"] == []


@pytest.mark.frontend
@pytest.mark.parametrize("theme,palette", [("light", "qingchuang"), ("dark", "xinghui"), ("dark", "blackgold")])
def test_profiler_fps_values_meet_text_contrast(page: Page, theme: str, palette: str) -> None:
    _mount_model_manager(page, theme=theme, palette=palette)
    page.locator("#profiler-mount .profiler-header").click()
    page.evaluate("""() => {
        const ui = window._profilerUI;
        ui.profiler.getFPSStats = () => ({current: 60, avg: 48, min: 14, max: 61, p1: 31});
        ui._updateDisplay();
    }""")
    assert page.locator("html").get_attribute("data-nk-palette") == palette
    grid = page.locator(".profiler-fps-grid").first

    def luminance(rgb: tuple[int, ...] | list[int]) -> float:
        channels = [v / 255 for v in rgb[:3]]
        r, g, b = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    for level in ("good", "ok", "bad", "critical"):
        value = grid.locator(f".profiler-fps-{level}")
        # The card and sidebar are translucent. Sample the composited background beside the digits.
        with Image.open(BytesIO(value.screenshot(scale="css"))) as image:
            background = image.getpixel((3, image.height // 2))
        foreground = value.evaluate(
            """(el, bg) => {
                const ctx = document.createElement('canvas').getContext('2d');
                ctx.fillStyle = `rgb(${bg.join(',')})`;
                ctx.fillRect(0, 0, 1, 1);
                ctx.fillStyle = getComputedStyle(el).color;
                ctx.fillRect(0, 0, 1, 1);
                return Array.from(ctx.getImageData(0, 0, 1, 1).data);
            }""",
            background[:3],
        )
        low, high = sorted((luminance(foreground), luminance(background)))
        ratio = (high + 0.05) / (low + 0.05)
        assert ratio >= 4.5, f"{palette} {level} FPS contrast: {ratio:.2f}"


@pytest.mark.frontend
def test_model_manager_responds_to_blackgold_palette_override(page: Page) -> None:
    _mount_model_manager(page, theme="dark")
    xinghui = page.evaluate(
        """() => {
            const root = getComputedStyle(document.documentElement);
            return {
                litA: root.getPropertyValue('--nk-lit-a').trim(),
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
                litA: root.getPropertyValue('--nk-lit-a').trim(),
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
def test_model_manager_anti_flat_geometry_and_workshop_toggle(page: Page) -> None:
    _mount_model_manager(page, theme="light", model_workshop_enabled=True, viewport=(1280, 820))
    geo = page.evaluate(
        """() => {
            const header = document.querySelector('.mm-page-header').getBoundingClientRect();
            const sidebar = document.getElementById('sidebar');
            const sidebarRect = sidebar.getBoundingClientRect();
            const sidebarStyle = getComputedStyle(sidebar);
            const controls = document.getElementById('sidebar-controls');
            const seg = document.getElementById('model-type-seg').getBoundingClientRect();
            const heading = document.getElementById('mm-card-model-heading').getBoundingClientRect();
            const picker = document.getElementById('live2d-model-select-btn').getBoundingClientRect();
            const upload = document.getElementById('upload-btn').getBoundingClientRect();
            const delBtn = document.getElementById('delete-model-btn').getBoundingClientRect();
            const workshop = document.getElementById('model-workshop-btn').getBoundingClientRect();
            const saveBtn = document.getElementById('save-position-btn').getBoundingClientRect();
            const persistentDetails = document.getElementById('persistent-disclosure');
            const linksSec = document.querySelector('.mm-section--links').getBoundingClientRect();
            const profilerMount = document.getElementById('profiler-mount').getBoundingClientRect();
            const primaries = Array.from(document.querySelectorAll('.nk-btn--primary'));
            const profilerPanel = document.querySelector('#profiler-mount .profiler-panel');
            const profilerBody = document.querySelector('#profiler-mount .profiler-body');
            const nestedCards = sidebar.querySelectorAll('.nk-card').length;
            const segBtns = Array.from(document.querySelectorAll('#model-type-seg > button'));
            return {
                headerCompact: header.height <= 64,
                hasWindowControls: Boolean(document.querySelector('.mm-page-header .neko-window-controls')),
                backIsGhost: document.getElementById('backToMainBtn').classList.contains('nk-btn--ghost'),
                floatingWorkbench: sidebarRect.left >= 12 && sidebarRect.top >= header.bottom + 8,
                sidebarCompactWidth: sidebarRect.width <= 264 && sidebarRect.width >= 232,
                compactContentHeight: sidebarRect.height < 640,
                noMiddleVoid: Math.abs(profilerMount.top - linksSec.bottom) <= 32,
                segTabsNoTruncation: segBtns.length === 3 && segBtns.every(b => b.scrollWidth <= b.clientWidth + 1),
                noBackdropFilter: sidebarStyle.backdropFilter === 'none'
                    && (!sidebarStyle.webkitBackdropFilter || sidebarStyle.webkitBackdropFilter === 'none'),
                zeroNestedCards: nestedCards === 0,
                noFirstPaintOverflow: controls.scrollHeight <= controls.clientHeight + 2,
                segAboveFold: seg.top > 50 && seg.top < 140,
                pickerAboveFold: picker.top < 240,
                dangerAtRowEnd: document.getElementById('delete-model-btn').classList.contains('nk-btn--danger')
                    && delBtn.left > heading.right && Math.abs(delBtn.right - picker.right) <= 2,
                workshopSideBySideParity: Math.abs(workshop.top - upload.top) <= 2
                    && Math.abs(workshop.width - upload.width) <= 1
                    && workshop.left > upload.right,
                persistentCollapsedByDefault: Boolean(persistentDetails && !persistentDetails.open),
                singlePrimary: primaries.length === 1 && primaries[0].id === 'save-position-btn',
                saveAboveFold: saveBtn.bottom <= 820,
                profilerCollapsedByDefault: Boolean(
                    profilerPanel && profilerPanel.classList.contains('collapsed')
                    && getComputedStyle(profilerBody).display === 'none'
                ),
            };
        }"""
    )
    assert geo == {
        "headerCompact": True,
        "hasWindowControls": True,
        "backIsGhost": True,
        "floatingWorkbench": True,
        "sidebarCompactWidth": True,
        "compactContentHeight": True,
        "noMiddleVoid": True,
        "segTabsNoTruncation": True,
        "noBackdropFilter": True,
        "zeroNestedCards": True,
        "noFirstPaintOverflow": True,
        "segAboveFold": True,
        "pickerAboveFold": True,
        "dangerAtRowEnd": True,
        "workshopSideBySideParity": True,
        "persistentCollapsedByDefault": True,
        "singlePrimary": True,
        "saveAboveFold": True,
        "profilerCollapsedByDefault": True,
    }

    # Verify model_workshop_enabled=False cleanly omits #model-workshop-panel.
    _mount_model_manager(page, theme="light", model_workshop_enabled=False, route_path="/l2d")
    assert page.locator("#model-workshop-panel").count() == 0
    assert page.locator("#upload-btn").is_visible()


@pytest.mark.frontend
def test_model_manager_interactions_tabs_dropdown_profiler_and_modal(page: Page) -> None:
    _mount_model_manager(page, theme="light", model_workshop_enabled=True)

    # 1. Open Live2D model dropdown & verify open state
    page.locator("#live2d-model-select-btn").click()
    page.wait_for_selector("#live2d-model-select-wrapper.is-open #live2d-model-dropdown", state="visible")
    assert page.locator("#live2d-model-dropdown .dropdown-item").count() >= 1
    page.locator(".mm-section-title").first.click()

    # 1b. Expand Persistent Expression disclosure & verify inner picker becomes visible
    page.locator("#persistent-disclosure > summary").click()
    page.wait_for_selector("#persistent-disclosure[open] #persistent-expression-select-btn", state="visible")
    page.locator("#persistent-disclosure > summary").click()

    # 2. Switch category via .nk-seg to 3D Model
    page.locator('[data-model-type-tab="live3d"]').click()
    page.wait_for_function("() => document.getElementById('sidebar').classList.contains('mode-vrm')", timeout=5000)
    assert page.locator('[data-model-type-tab="live3d"]').get_attribute("aria-selected") == "true"
    assert page.locator("#vrm-model-group").is_visible()
    assert not page.locator("#live2d-model-group").is_visible()
    assert not page.locator("#persistent-disclosure").is_visible()
    assert page.locator("#live3d-emotion-config-group").is_visible()

    # 3. Switch category to PNGTuber
    page.locator('[data-model-type-tab="pngtuber"]').click()
    page.wait_for_function("() => document.getElementById('sidebar').classList.contains('mode-pngtuber')", timeout=5000)
    assert page.locator('[data-model-type-tab="pngtuber"]').get_attribute("aria-selected") == "true"
    assert page.locator("#pngtuber-preview-group").is_visible()
    assert not page.locator(".mm-section--links").is_visible()

    # 4. Expand Model Profiler & verify .nk-btn--secondary controls (no danger stop) and tokens
    page.locator("#profiler-mount .profiler-header").click()
    page.wait_for_selector("#profiler-mount .profiler-panel:not(.collapsed) .profiler-body", state="visible")
    profiler_btns = page.evaluate(
        """() => {
            const btns = Array.from(document.querySelectorAll('#profiler-mount .profiler-btn'));
            const stopBtn = document.querySelector('#profiler-mount .profiler-stop-btn');
            return {
                allNkSecondary: btns.length > 0 && btns.every(b => b.classList.contains('nk-btn') && b.classList.contains('nk-btn--secondary')),
                stopNotDanger: Boolean(stopBtn && !stopBtn.classList.contains('nk-btn--danger') && stopBtn.classList.contains('nk-btn--secondary')),
            };
        }"""
    )
    assert profiler_btns == {"allNkSecondary": True, "stopNotDanger": True}
    profiler_audit = _audit_typography_and_theme(page, theme="light")
    assert profiler_audit["maxWeight"] <= 500
    assert profiler_audit["fontIssues"] == []
    assert profiler_audit["colorIssues"] == []

    # 5. Open Delete User Model Modal & verify pawmark checkboxes, neutral/primary badges, button hierarchy, and Escape close
    page.locator("#delete-model-btn").click()
    page.wait_for_selector("#delete-model-modal.show .model-item", state="visible", timeout=5000)
    # Toggle first checkbox to verify pawmark checks and confirms enable
    page.locator('#user-model-list .model-item input[type="checkbox"]').first.click(force=True)
    modal_state = page.evaluate(
        """() => {
            const cancel = document.getElementById('cancel-delete-btn');
            const confirm = document.getElementById('confirm-delete-btn');
            const cRect = cancel.getBoundingClientRect();
            const dRect = confirm.getBoundingClientRect();
            const items = Array.from(document.querySelectorAll('#user-model-list .model-item'));
            return {
                cancelGhost: cancel.classList.contains('nk-btn--ghost'),
                confirmDanger: confirm.classList.contains('nk-btn--danger'),
                dangerAtRightEnd: dRect.left >= cRect.right,
                hasTypeBadge: document.querySelectorAll('#user-model-list .mm-type-badge').length >= 1,
                allHavePawmark: items.length > 0 && items.every(it => Boolean(it.querySelector(':scope > input[type="checkbox"] + .nk-pawmark'))),
                confirmEnabledAfterCheck: !confirm.disabled,
            };
        }"""
    )
    assert modal_state == {
        "cancelGhost": True,
        "confirmDanger": True,
        "dangerAtRightEnd": True,
        "hasTypeBadge": True,
        "allHavePawmark": True,
        "confirmEnabledAfterCheck": True,
    }
    modal_audit = _audit_typography_and_theme(page, theme="light")
    assert modal_audit["maxWeight"] <= 500
    assert modal_audit["fontIssues"] == []
    assert modal_audit["colorIssues"] == []

    page.keyboard.press("Escape")
    page.wait_for_function("() => !document.getElementById('delete-model-modal').classList.contains('show')", timeout=3000)


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_model_manager_3d_settings_controls_audit(page: Page, theme: str) -> None:
    _mount_model_manager(page, theme=theme, model_workshop_enabled=True)
    page.evaluate(
        """() => {
            document.getElementById('vrm-settings-section').style.display = 'flex';
            document.getElementById('vrm-lighting-group').style.display = 'flex';
            document.getElementById('vrm-idle-animation-group').style.display = 'flex';
            document.getElementById('mmd-settings-section').style.display = 'flex';
            document.getElementById('mmd-idle-animation-group').style.display = 'flex';
        }"""
    )
    page.wait_for_timeout(120)
    controls = page.evaluate(
        """() => {
            const sidebar = document.getElementById('sidebar');
            const sr = sidebar.getBoundingClientRect();
            const slider = document.getElementById('ambient-light-slider');
            const toggle = document.getElementById('mmd-outline-toggle');
            const visibleSliders = Array.from(sidebar.querySelectorAll('input[type="range"]')).filter((el) => {
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
            });
            const geometry = visibleSliders.map((el) => {
                const r = el.getBoundingClientRect();
                const row = el.closest('.lighting-control') || el.parentElement;
                const rr = row.getBoundingClientRect();
                const leftInset = Math.round((r.left - rr.left) * 10) / 10;
                const rightInset = Math.round((rr.right - r.right) * 10) / 10;
                return {
                    id: el.id,
                    enhanced: el.classList.contains('nk-slider') && el.style.getPropertyValue('--p').endsWith('%'),
                    leftInset,
                    rightInset,
                    symmetric: Math.abs(leftInset - rightInset) <= 1.5,
                    withinSidebar: r.left >= sr.left + 16 && r.right <= sr.right - 16,
                };
            });

            // Exercise min/max bounds to ensure --p updates and horizontal breathing room holds.
            const origVal = slider.value;
            slider.value = slider.min;
            slider.dispatchEvent(new Event('input', { bubbles: true }));
            const minP = slider.style.getPropertyValue('--p').trim();
            const minRect = slider.getBoundingClientRect();
            const rowRect = slider.closest('.lighting-control').getBoundingClientRect();
            const minInsetOk = (minRect.left - rowRect.left) >= 10 && (rowRect.right - minRect.right) >= 10;

            slider.value = slider.max;
            slider.dispatchEvent(new Event('input', { bubbles: true }));
            const maxP = slider.style.getPropertyValue('--p').trim();
            const maxRect = slider.getBoundingClientRect();
            const maxInsetOk = (maxRect.left - rowRect.left) >= 10 && (rowRect.right - maxRect.right) >= 10;

            slider.value = origVal;
            slider.dispatchEvent(new Event('input', { bubbles: true }));

            return {
                sliderEnhanced: slider.classList.contains('nk-slider') && slider.style.getPropertyValue('--p').endsWith('%'),
                switchClass: toggle.classList.contains('nk-switch'),
                visibleSliderIds: geometry.map((g) => g.id),
                geometry,
                minP,
                maxP,
                minInsetOk,
                maxInsetOk,
            };
        }"""
    )
    assert controls["sliderEnhanced"] is True
    assert controls["switchClass"] is True
    assert set(controls["visibleSliderIds"]) == {
        "ambient-light-slider",
        "main-light-slider",
        "exposure-slider",
        "vrm-outline-width-slider",
        "mmd-ambient-intensity-slider",
        "mmd-directional-intensity-slider",
        "mmd-exposure-slider",
    }
    for item in controls["geometry"]:
        assert item["enhanced"] is True, item
        assert item["leftInset"] >= 10, item
        assert item["rightInset"] >= 10, item
        assert item["symmetric"] is True, item
        assert item["withinSidebar"] is True, item
    assert controls["minP"] == "0%"
    assert controls["maxP"] == "100%"
    assert controls["minInsetOk"] is True
    assert controls["maxInsetOk"] is True
    audit = _audit_typography_and_theme(page, theme=theme)
    assert audit["maxWeight"] <= 500
    assert audit["fontIssues"] == []
    assert audit["colorIssues"] == []


@pytest.mark.frontend
def test_model_manager_all_8_locales_compact_zero_overflow(page: Page) -> None:
    """Verify all 8 real locale files render with zero truncation or overflow inside the compact sidebar."""
    locales = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
    _mount_model_manager(page, theme="light", model_workshop_enabled=True, viewport=(1280, 820))
    page.wait_for_function("() => Boolean(window.i18next && window.i18next.isInitialized)", timeout=10000)
    page.wait_for_selector("#model-workshop-btn span", state="attached", timeout=5000)
    page.wait_for_selector("#touch-anim-btn span", state="attached", timeout=5000)

    failures: dict[str, list] = {}
    for loc in locales:
        report = page.evaluate(
            """async (locale) => {
                const i18nInitialized = Boolean(window.i18next && window.i18next.isInitialized);
                if (i18nInitialized && window.i18next.language !== locale) {
                    await window.i18next.changeLanguage(locale);
                }
                const hasBundle = Boolean(
                    i18nInitialized
                    && typeof window.i18next.hasResourceBundle === 'function'
                    && window.i18next.hasResourceBundle(locale, 'translation')
                );
                const activeLang = i18nInitialized
                    ? (window.i18next.resolvedLanguage || window.i18next.language)
                    : null;
                document.documentElement.lang = locale;
                window.dispatchEvent(new CustomEvent('localechange', { detail: { language: locale } }));
                if (typeof window.updatePageTexts === 'function') window.updatePageTexts();
                if (window._profilerUI && typeof window._profilerUI._refreshI18n === 'function') {
                    window._profilerUI._refreshI18n();
                }
                const ec = document.getElementById('emotion-config-group');
                if (ec) ec.style.display = 'flex';
                const save = document.getElementById('save-position-btn');
                if (save) save.disabled = false;
                const expectedWorkshopText = window.i18next ? window.i18next.t('modelWorkshop.title') : '';
                const expectedTouchText = window.i18next ? window.i18next.t('live2d.touchAnim.title') : '';
                const wsSpan = document.querySelector('#model-workshop-btn span');
                const touchSpan = document.querySelector('#touch-anim-btn span');
                const actualWorkshopText = wsSpan ? wsSpan.textContent.trim() : null;
                const actualTouchText = touchSpan ? touchSpan.textContent.trim() : null;

                const sidebar = document.getElementById('sidebar');
                if (sidebar && typeof sidebar.getAnimations === 'function') {
                    await Promise.all(sidebar.getAnimations().map(a => a.finished.catch(() => {})));
                }
                const sr = sidebar.getBoundingClientRect();
                const issues = [];

                if (sr.width > 272) {
                    issues.push({ label: 'sidebar-too-wide', width: Math.round(sr.width) });
                }

                // Top 3-tab segmented switch
                document.querySelectorAll('#model-type-seg > button').forEach((b, i) => {
                    const r = b.getBoundingClientRect();
                    if (b.scrollWidth > b.clientWidth + 1 || r.height > 36) {
                        issues.push({ label: `seg[${i}]`, text: b.textContent.trim(), sw: Math.round(b.scrollWidth), cw: Math.round(b.clientWidth) });
                    }
                });

                const checkEl = (sel, label, checkBoxSelf = true) => {
                    const el = document.querySelector(sel);
                    if (!el) return;
                    const r = el.getBoundingClientRect();
                    if (r.width < 1 || r.height < 1) return;
                    const textEl = el.querySelector('span.round-stroke-text, .mm-disclosure__title, .profiler-title') || el;
                    if (
                        textEl.scrollWidth > textEl.clientWidth + 1
                        || (checkBoxSelf && el.scrollWidth > el.clientWidth + 1)
                        || r.right > sr.right + 1
                        || r.left < sr.left - 1
                    ) {
                        issues.push({
                            label,
                            text: (textEl.textContent || '').trim(),
                            sw: Math.round(textEl.scrollWidth),
                            cw: Math.round(textEl.clientWidth),
                        });
                    }
                };

                checkEl('#upload-btn', 'upload-btn');
                checkEl('#model-workshop-btn', 'workshop-btn');
                checkEl('#emotion-config-btn', 'emotion-btn');
                checkEl('#parameter-editor-btn', 'param-editor-btn');
                checkEl('#touch-anim-btn', 'touch-anim-btn');
                checkEl('#persistent-disclosure > summary', 'persistent-summary');
                checkEl('#profiler-mount .profiler-header', 'profiler-header');
                checkEl('#save-position-btn', 'save-btn', false);

                const up = document.getElementById('upload-btn').getBoundingClientRect();
                const ws = document.getElementById('model-workshop-btn').getBoundingClientRect();
                if (Math.abs(up.top - ws.top) > 2 || ws.left <= up.right - 1) {
                    issues.push({ label: 'upload-workshop-row', upTop: Math.round(up.top), wsTop: Math.round(ws.top) });
                }

                const em = document.getElementById('emotion-config-btn').getBoundingClientRect();
                const pe = document.getElementById('parameter-editor-btn').getBoundingClientRect();
                if (Math.abs(em.top - pe.top) > 2 || pe.left <= em.right - 1) {
                    issues.push({ label: 'emotion-param-row', emTop: Math.round(em.top), peTop: Math.round(pe.top) });
                }

                const pTitle = document.querySelector('#profiler-mount .profiler-title')?.getBoundingClientRect();
                const pRight = document.querySelector('#profiler-mount .profiler-header-right')?.getBoundingClientRect();
                if (pTitle && pRight && pTitle.right > pRight.left + 1) {
                    issues.push({ label: 'profiler-title-collision', right: Math.round(pTitle.right), badgeLeft: Math.round(pRight.left) });
                }
                if (pTitle && pTitle.height > 36) {
                    issues.push({ label: 'profiler-title-height', height: Math.round(pTitle.height) });
                }

                // Expand profiler and verify ALL visible primary + debug buttons never clip or exit sidebar
                const profPanel = document.querySelector('#profiler-mount .profiler-panel');
                const wasCollapsed = profPanel && profPanel.classList.contains('collapsed');
                if (wasCollapsed) document.querySelector('#profiler-mount .profiler-header').click();
                let profilerPrimaryMeasured = 0;
                let profilerDebugMeasured = 0;
                document.querySelectorAll('#profiler-mount .profiler-btn').forEach((b) => {
                    const r = b.getBoundingClientRect();
                    if (r.width < 1 || r.height < 1) return;
                    if (b.classList.contains('profiler-debug-btn')) profilerDebugMeasured += 1;
                    else profilerPrimaryMeasured += 1;
                    if (b.scrollWidth > b.clientWidth + 1 || r.right > sr.right + 1 || r.left < sr.left - 1) {
                        issues.push({ label: 'profiler-btn', text: b.textContent.trim(), sw: Math.round(b.scrollWidth), cw: Math.round(b.clientWidth) });
                    }
                });
                if (wasCollapsed) document.querySelector('#profiler-mount .profiler-header').click();

                // Verify visible VRM/MMD lighting labels do not collide and sliders keep >=10px symmetric side insets
                const vrmSec = document.getElementById('vrm-settings-section');
                const vrmLight = document.getElementById('vrm-lighting-group');
                const mmdSec = document.getElementById('mmd-settings-section');
                const prevVrm = vrmSec.style.display;
                const prevLight = vrmLight.style.display;
                const prevMmd = mmdSec.style.display;
                vrmSec.style.display = 'flex';
                vrmLight.style.display = 'flex';
                mmdSec.style.display = 'flex';
                document.querySelectorAll('#vrm-settings-section .lighting-control:not(.hidden-simplified) .mm-slider-head').forEach((head) => {
                    const lbl = head.querySelector('label');
                    const val = head.querySelector('.mm-slider-val');
                    if (lbl && val) {
                        const lr = lbl.getBoundingClientRect();
                        const vr = val.getBoundingClientRect();
                        if (lr.width > 0 && (lr.right > vr.left - 2 || head.scrollWidth > head.clientWidth + 1)) {
                            issues.push({ label: 'vrm-slider-head', text: lbl.textContent.trim() });
                        }
                    }
                });
                document.querySelectorAll('#sidebar input[type="range"]').forEach((sliderEl) => {
                    const r = sliderEl.getBoundingClientRect();
                    if (r.width < 1 || r.height < 1) return;
                    const row = sliderEl.closest('.lighting-control') || sliderEl.parentElement;
                    const rr = row.getBoundingClientRect();
                    const leftInset = r.left - rr.left;
                    const rightInset = rr.right - r.right;
                    if (leftInset < 10 || rightInset < 10 || Math.abs(leftInset - rightInset) > 1.5 || r.right > sr.right - 16) {
                        issues.push({
                            label: `slider-inset:${sliderEl.id}`,
                            leftInset: Math.round(leftInset * 10) / 10,
                            rightInset: Math.round(rightInset * 10) / 10,
                        });
                    }
                });
                vrmSec.style.display = prevVrm;
                vrmLight.style.display = prevLight;
                mmdSec.style.display = prevMmd;

                return {
                    i18nInitialized,
                    hasBundle,
                    activeLang,
                    expectedWorkshopText,
                    actualWorkshopText,
                    expectedTouchText,
                    actualTouchText,
                    profilerPrimaryMeasured,
                    profilerDebugMeasured,
                    issues,
                };
            }""",
            loc,
        )
        assert report["i18nInitialized"] is True, f"i18next not initialized for {loc}"
        assert report["hasBundle"] is True, f"missing translation resource bundle for {loc}"
        assert report["activeLang"] == loc, f"expected active language {loc}, got {report['activeLang']}"
        assert report["actualWorkshopText"] == report["expectedWorkshopText"], (
            f"workshop label mismatch for {loc}: got {report['actualWorkshopText']!r}, expected {report['expectedWorkshopText']!r}"
        )
        assert report["actualTouchText"] == report["expectedTouchText"], (
            f"touch-anim label mismatch for {loc}: got {report['actualTouchText']!r}, expected {report['expectedTouchText']!r}"
        )
        assert report["profilerPrimaryMeasured"] >= 4, f"expected >=4 primary profiler buttons measured for {loc}"
        assert report["profilerDebugMeasured"] >= 6, f"expected >=6 debug profiler buttons measured for {loc}"
        if report["issues"]:
            failures[loc] = report["issues"]

    assert failures == {}, f"i18n compact layout issues: {failures}"


@pytest.mark.frontend
def test_model_manager_dark_theme_touch_config_and_skip_button(page: Page) -> None:
    """Verify touch-config modal and tutorial skip button follow dark and blackgold tokens instead of staying white."""
    _mount_model_manager(page, theme="dark", model_workshop_enabled=True)

    def _parse_rgba(css_color: str) -> tuple[int, int, int, float]:
        nums = [float(x) for x in re.findall(r"[\d.]+", css_color)]
        if css_color.startswith("color("):
            a = nums[3] if len(nums) > 3 else 1.0
            return (round(nums[0] * 255), round(nums[1] * 255), round(nums[2] * 255), a)
        a = nums[3] if len(nums) > 3 else 1.0
        return (int(nums[0]), int(nums[1]), int(nums[2]), a)

    page.evaluate(
        """() => {
            createTouchConfigFloatingWindow({ title: 'Touch Config', content: '<div class="hitarea-item"><div class="hitarea-title">Head</div></div>' });
            const skipBtn = document.createElement('button');
            skipBtn.id = 'neko-tutorial-skip-btn';
            skipBtn.textContent = 'Skip';
            document.body.appendChild(skipBtn);
        }"""
    )
    page.wait_for_selector(".touch-config-window", state="visible", timeout=5000)

    for palette_id in (None, "blackgold"):
        if palette_id:
            page.evaluate("(id) => window.nekoTheme.palettes.set(id)", palette_id)
            page.wait_for_timeout(80)
        colors = page.evaluate(
            """() => {
                const win = document.querySelector('.touch-config-window');
                const hdr = document.querySelector('.touch-config-header');
                const skip = document.getElementById('neko-tutorial-skip-btn');
                return {
                    winBg: getComputedStyle(win).backgroundColor,
                    winBgImg: getComputedStyle(win).backgroundImage,
                    hdrBg: getComputedStyle(hdr).backgroundColor,
                    hdrBgImg: getComputedStyle(hdr).backgroundImage,
                    skipBg: getComputedStyle(skip).backgroundColor,
                };
            }"""
        )

        def _extract_surface_rgba(bg_color: str, bg_img: str) -> tuple[int, int, int, float]:
            r, g, b, a = _parse_rgba(bg_color)
            if a >= 0.1:
                return (r, g, b, a)
            tokens = re.findall(r"(?:rgba?\([^)]+\)|color\([^)]+\))", bg_img or "")
            assert tokens, f"expected opaque backgroundColor or gradient backgroundImage, got {bg_color!r} / {bg_img!r}"
            parsed = [_parse_rgba(tok) for tok in tokens]
            # Use the brightest stop so any light gradient stop fails the dark-surface check.
            return max(parsed, key=lambda c: max(c[0], c[1], c[2]))

        win_r, win_g, win_b, win_a = _extract_surface_rgba(colors["winBg"], colors["winBgImg"])
        assert win_a >= 0.7 and max(win_r, win_g, win_b) < 120, (
            f"{palette_id or 'xinghui'} winBg should be dark surface, got {colors['winBg']} / {colors['winBgImg']}"
        )
        skip_r, skip_g, skip_b, skip_a = _parse_rgba(colors["skipBg"])
        assert skip_a >= 0.7 and max(skip_r, skip_g, skip_b) < 120, (
            f"{palette_id or 'xinghui'} skipBg should be dark surface, got {colors['skipBg']}"
        )
        # Header sits over the dark touch-config-window: either dark solid/gradient or low-alpha tint.
        hdr_r, hdr_g, hdr_b, hdr_a = (
            _extract_surface_rgba(colors["hdrBg"], colors["hdrBgImg"])
            if colors["hdrBgImg"] and colors["hdrBgImg"] != "none"
            else _parse_rgba(colors["hdrBg"])
        )
        comp_r = round(hdr_r * hdr_a + win_r * (1 - hdr_a))
        comp_g = round(hdr_g * hdr_a + win_g * (1 - hdr_a))
        comp_b = round(hdr_b * hdr_a + win_b * (1 - hdr_a))
        assert max(comp_r, comp_g, comp_b) < 120, (
            f"{palette_id or 'xinghui'} composited hdrBg should be dark, got {colors['hdrBg']} / {colors['hdrBgImg']} over {colors['winBg']}"
        )


@pytest.mark.frontend
def test_model_manager_live2d_tutorial_reveals_persistent_disclosure(page: Page) -> None:
    """Verify Live2D tutorial expands #persistent-disclosure before filtering steps so step 4 is never skipped."""
    _mount_model_manager(page, theme="light", model_workshop_enabled=True)
    result = page.evaluate(
        """() => {
            const disclosure = document.getElementById('persistent-disclosure');
            const initiallyOpen = Boolean(disclosure && disclosure.open);
            let capturedSteps = [];
            let destroyHandler = null;
            window.driver = function FakeDriver() {
                return {
                    currentStep: 0,
                    setSteps(steps) { capturedSteps = steps; },
                    on(evt, fn) { if (evt === 'destroy') destroyHandler = fn; },
                    start() {},
                    destroy() { if (destroyHandler) destroyHandler(); },
                    refresh() {},
                };
            };
            const mgr = window.pageTutorialManager || new window.PageTutorialManager();
            mgr.currentPage = 'model_manager';
            mgr.isTutorialRunning = false;
            window.isInTutorial = false;
            const started = mgr.startTutorial();
            const openDuringTutorial = Boolean(disclosure && disclosure.open);
            const selectors = capturedSteps.map((s) => s.element);
            mgr.handleTutorialEnd('complete');
            const openAfterTutorial = Boolean(disclosure && disclosure.open);
            return { initiallyOpen, started, openDuringTutorial, selectors, openAfterTutorial };
        }"""
    )
    assert result["initiallyOpen"] is False
    assert result["started"] is True
    assert result["openDuringTutorial"] is True
    assert "#persistent-expression-select-btn" in result["selectors"]
    assert result["openAfterTutorial"] is False


@pytest.mark.frontend
def test_model_manager_review_regressions_keyboard_focus_guard_and_layout(page: Page) -> None:
    """Verify keyboard listbox, duplicate selection, delete modal focus/Escape layering, close guard, profiler legend/chart, narrow status, and PNGTuber constraints."""
    _mount_model_manager(page, theme="light", model_workshop_enabled=True, viewport=(1280, 820))

    # 1. Duplicate-named Live2D vs Steam options highlight only the actual selectedIndex option,
    #    and keyboard navigation selects options + restores focus to trigger button.
    dropdown_check = page.evaluate(
        """() => {
            const sel = document.getElementById('model-select');
            sel.innerHTML = '';
            const opt1 = document.createElement('option');
            opt1.value = 'mao_pro';
            opt1.textContent = 'mao_pro';
            const opt2 = document.createElement('option');
            opt2.value = 'mao_pro';
            opt2.textContent = 'mao_pro (Steam)';
            opt2.dataset.itemId = '12345';
            const opt3 = document.createElement('option');
            opt3.value = 'xiaokui_custom';
            opt3.textContent = 'xiaokui_custom';
            sel.append(opt1, opt2, opt3);
            sel.selectedIndex = 1;
            const btn = document.getElementById('live2d-model-select-btn');
            btn.focus();
            btn.click();
            const dd = document.getElementById('live2d-model-dropdown');
            const items = Array.from(dd.querySelectorAll('.dropdown-item'));
            const selectedFlags = items.map((el) => el.getAttribute('aria-selected'));
            const role = dd.getAttribute('role');
            const focusedIdxAfterOpen = items.indexOf(document.activeElement);
            return { role, selectedFlags, focusedIdxAfterOpen };
        }"""
    )
    assert dropdown_check["role"] == "listbox"
    assert dropdown_check["selectedFlags"] == ["false", "true", "false"]
    assert dropdown_check["focusedIdxAfterOpen"] == 1

    # ArrowDown moves to option 2, Enter selects it and restores focus to trigger button
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    after_select = page.evaluate(
        """() => ({
            value: document.getElementById('model-select').value,
            selectedIndex: document.getElementById('model-select').selectedIndex,
            dropdownHidden: document.getElementById('live2d-model-dropdown').style.display === 'none',
            activeId: document.activeElement?.id,
        })"""
    )
    assert after_select == {
        "value": "xiaokui_custom",
        "selectedIndex": 2,
        "dropdownHidden": True,
        "activeId": "live2d-model-select-btn",
    }

    # ArrowDown on trigger opens dropdown; Escape closes and returns focus to trigger
    page.keyboard.press("ArrowDown")
    page.wait_for_selector("#live2d-model-select-wrapper.is-open #live2d-model-dropdown", state="visible")
    page.keyboard.press("Escape")
    after_esc = page.evaluate(
        """() => ({
            dropdownHidden: document.getElementById('live2d-model-dropdown').style.display === 'none',
            activeId: document.activeElement?.id,
        })"""
    )
    assert after_esc == {"dropdownHidden": True, "activeId": "live2d-model-select-btn"}

    # 2. Delete modal focus management & Escape layering with common_dialogs confirm overlay
    page.locator("#delete-model-btn").focus()
    page.locator("#delete-model-btn").click()
    page.wait_for_selector("#delete-model-modal.show .model-item", state="visible", timeout=5000)
    assert page.evaluate("() => document.getElementById('delete-model-modal').contains(document.activeElement)") is True
    page.locator('#user-model-list .model-item input[type="checkbox"]').first.click(force=True)
    page.locator("#confirm-delete-btn").click()
    page.wait_for_selector(".modal-overlay", state="visible", timeout=5000)
    # Pressing Escape closes ONLY the top-level confirm dialog, keeping delete-model-modal open and selection intact
    page.keyboard.press("Escape")
    page.wait_for_selector(".modal-overlay", state="detached", timeout=5000)
    assert page.evaluate(
        """() => ({
            deleteModalStillOpen: document.getElementById('delete-model-modal').classList.contains('show'),
            confirmStillEnabled: !document.getElementById('confirm-delete-btn').disabled,
        })"""
    ) == {"deleteModalStillOpen": True, "confirmStillEnabled": True}
    # Pressing Escape again closes delete-model-modal and restores focus to #delete-model-btn
    page.keyboard.press("Escape")
    page.wait_for_function("() => !document.getElementById('delete-model-modal').classList.contains('show')", timeout=3000)
    assert page.evaluate("() => document.activeElement?.id") == "delete-model-btn"

    # 3. Header close button routes through unsaved-changes guard and blocks close on cancel
    page.evaluate(
        """() => {
            window._closeHostCalls = 0;
            window.nekoHost = { closeWindow: async () => { window._closeHostCalls += 1; return { ok: true }; } };
            window.hasUnsavedChanges = true;
            window._savedModelSnapshot = null;
        }"""
    )
    page.locator('[data-neko-window-control="close"]').click()
    page.wait_for_selector(".modal-overlay", state="visible", timeout=5000)
    page.keyboard.press("Escape")
    page.wait_for_selector(".modal-overlay", state="detached", timeout=5000)
    assert page.evaluate("() => ({ hostCalls: window._closeHostCalls, stillDirty: window.hasUnsavedChanges })") == {
        "hostCalls": 0,
        "stillDirty": True,
    }
    page.evaluate("() => { window.hasUnsavedChanges = false; }")

    # 4. Profiler chart width fits container content box & rigidbody debug dots match 3D wireframe colors
    page.locator("#profiler-mount .profiler-header").click()
    page.wait_for_selector("#profiler-mount .profiler-panel:not(.collapsed) .profiler-body", state="visible")
    profiler_checks = page.evaluate(
        """() => {
            window._profilerUI._resizeChart();
            const container = document.querySelector('#profiler-mount .profiler-chart-container');
            const canvas = document.querySelector('#profiler-mount .profiler-chart');
            const cs = getComputedStyle(container);
            const contentW = container.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
            const canvasCssW = parseFloat(canvas.style.width);
            const dotChecks = Object.entries(ModelProfilerUI.PHYSICS_DEBUG_COLORS).map(([key, entry]) => {
                const btn = document.querySelector(`#profiler-mount [data-debug="${key}"]`);
                const idleBg = getComputedStyle(btn, '::before').backgroundColor;
                btn.classList.add('profiler-debug-active');
                const activeBg = getComputedStyle(btn, '::before').backgroundColor;
                btn.classList.remove('profiler-debug-active');
                const probe = document.createElement('span');
                probe.style.color = entry.css;
                document.body.appendChild(probe);
                const expected = getComputedStyle(probe).color;
                probe.remove();
                return { key, idleMatch: idleBg === expected, activeMatch: activeBg === expected };
            });
            return { canvasFitsContent: canvasCssW <= contentW + 0.5 && canvasCssW >= contentW - 1.5, dotChecks };
        }"""
    )
    assert profiler_checks["canvasFitsContent"] is True
    for item in profiler_checks["dotChecks"]:
        assert item["idleMatch"] is True and item["activeMatch"] is True, item

    # 4b. Russian profiler rating labels wrap cleanly inside one-item-per-row rating grid without overflow
    rating_wrap = page.evaluate(
        """() => {
            const box = document.querySelector('#profiler-mount [data-section="assessment"]');
            const prev = box.innerHTML;
            box.innerHTML = '<div class="profiler-rating-grid">'
                + '<div class="profiler-rating-item profiler-rating-low"><span class="profiler-rating-label">Граней (треугольники)</span><span class="profiler-rating-value">251.2K</span><span class="profiler-rating-tag">Очень тяжёлый</span></div>'
                + '<div class="profiler-rating-item profiler-rating-low"><span class="profiler-rating-label">Материалов</span><span class="profiler-rating-value">12</span><span class="profiler-rating-tag">Тяжёлый</span></div>'
                + '</div>';
            const problems = [];
            for (const card of box.querySelectorAll('.profiler-rating-item')) {
                const cr = card.getBoundingClientRect();
                const cells = [...card.children].map((cell) => cell.getBoundingClientRect());
                if (card.scrollWidth > card.clientWidth + 1) problems.push('row overflows');
                cells.forEach((cell, i) => {
                    if (cell.right > cr.right + 1) problems.push('cell ' + i + ' leaves the row');
                    if (i && cell.left < cells[i - 1].right - 1) problems.push('cell ' + i + ' overlaps');
                    // Two words at most in each of these: a third line means a word was broken.
                    const lineHeight = parseFloat(getComputedStyle(card.children[i]).lineHeight);
                    if (cell.height > lineHeight * 2.5) problems.push('cell ' + i + ' breaks a word');
                });
            }
            box.innerHTML = prev;
            return problems;
        }"""
    )
    assert rating_wrap == [], rating_wrap
    page.locator("#profiler-mount .profiler-header").click()

    # 4c. Voice-mode rejection keeps active tab on live2d, restores focus on arrow-key switch, and warns via status dot
    voice_mode_hits = 0

    def _voice_mode_blocked(route):
        nonlocal voice_mode_hits
        voice_mode_hits += 1
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"success": True, "is_voice_mode": True, "is_current": True}),
        )

    page.route("**/api/characters/catgirl/*/voice_mode_status", _voice_mode_blocked)
    page.locator('[data-model-type-tab="live2d"]').focus()
    page.keyboard.press("ArrowRight")
    page.wait_for_function("() => document.querySelector('#status .nk-status-dot')?.classList.contains('nk-status-dot--warn')", timeout=3000)
    rejected_tab_state = page.evaluate(
        """() => {
            const l2d = document.querySelector('[data-model-type-tab="live2d"]');
            const l3d = document.querySelector('[data-model-type-tab="live3d"]');
            return {
                l2dSelected: l2d.getAttribute('aria-selected'),
                l3dSelected: l3d.getAttribute('aria-selected'),
                activeTab: document.activeElement?.dataset?.modelTypeTab || null,
                warnDot: Boolean(document.querySelector('#status .nk-status-dot--warn')),
            };
        }"""
    )
    assert voice_mode_hits >= 1
    assert rejected_tab_state == {
        "l2dSelected": "true",
        "l3dSelected": "false",
        "activeTab": "live2d",
        "warnDot": True,
    }
    page.unroute("**/api/characters/catgirl/*/voice_mode_status", _voice_mode_blocked)

    # 4d. Out-of-order voice-mode check responses must not let an earlier live3d switch overwrite a later pngtuber choice
    pending_voice_routes = []

    def _voice_mode_deferred(route):
        pending_voice_routes.append(route)

    page.evaluate(
        """() => {
            window.__voiceCheckSettled = [];
            window.__origFetchForVoiceCheck = window.fetch.bind(window);
            window.fetch = (...args) => {
                const url = typeof args[0] === 'string' ? args[0] : (args[0] && args[0].url) || '';
                const p = window.__origFetchForVoiceCheck(...args);
                if (url.includes('/voice_mode_status')) {
                    const idx = window.__voiceCheckSettled.length;
                    window.__voiceCheckSettled.push(false);
                    return p.then((resp) => {
                        const origJson = resp.json.bind(resp);
                        resp.json = () => origJson().then((data) => {
                            Promise.resolve().then(() => Promise.resolve()).then(() => {
                                window.__voiceCheckSettled[idx] = true;
                            });
                            return data;
                        });
                        return resp;
                    });
                }
                return p;
            };
        }"""
    )
    page.route("**/api/characters/catgirl/*/voice_mode_status", _voice_mode_deferred)
    page.locator('[data-model-type-tab="live2d"]').focus()
    page.keyboard.press("ArrowRight")  # triggers live3d (route 0)
    page.keyboard.press("ArrowRight")  # triggers pngtuber (route 1)
    page.wait_for_function("() => window.__voiceCheckSettled.length === 2", timeout=5000)
    assert len(pending_voice_routes) == 2
    # Resolve the LATER pngtuber check first, then the EARLIER live3d check
    pending_voice_routes[1].fulfill(
        status=200,
        content_type="application/json",
        body=json.dumps({"success": True, "is_voice_mode": False, "is_current": False}),
    )
    page.wait_for_function("() => document.getElementById('sidebar').classList.contains('mode-pngtuber')", timeout=5000)
    pending_voice_routes[0].fulfill(
        status=200,
        content_type="application/json",
        body=json.dumps({"success": True, "is_voice_mode": False, "is_current": False}),
    )
    # Wait deterministically until the stale 3D voice check JSON & handler continuation have fully processed
    page.wait_for_function("() => window.__voiceCheckSettled[0] === true", timeout=5000)
    page.evaluate("() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    assert page.locator('[data-model-type-tab="pngtuber"]').get_attribute("aria-selected") == "true"
    assert page.evaluate("() => document.getElementById('sidebar').classList.contains('mode-pngtuber')") is True
    page.evaluate(
        """() => {
            if (window.__origFetchForVoiceCheck) {
                window.fetch = window.__origFetchForVoiceCheck;
                delete window.__origFetchForVoiceCheck;
            }
        }"""
    )
    page.unroute("**/api/characters/catgirl/*/voice_mode_status", _voice_mode_deferred)

    # 4e. Clicking the active PNGTuber tab again while its model list is still loading must not invalidate the switch
    page.locator('[data-model-type-tab="live2d"]').click()
    page.wait_for_function("() => !document.getElementById('sidebar').classList.contains('mode-pngtuber')", timeout=5000)

    pending_pngtuber_routes = []

    def _pngtuber_models_deferred(route):
        pending_pngtuber_routes.append(route)

    page.route("**/api/model/pngtuber/models", _pngtuber_models_deferred)
    page.locator('[data-model-type-tab="pngtuber"]').click()
    page.wait_for_function("() => document.getElementById('sidebar').classList.contains('mode-pngtuber')", timeout=5000)
    page.wait_for_timeout(120)
    assert len(pending_pngtuber_routes) >= 1
    # Click the already-active PNGTuber tab while /api/model/pngtuber/models is still pending
    page.locator('[data-model-type-tab="pngtuber"]').click()
    for deferred_route in pending_pngtuber_routes:
        deferred_route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({
                "success": True,
                "models": [
                    {
                        "name": "deferred_pngtuber_demo",
                        "display_name": "Deferred PNGTuber Demo",
                        "path": "/static/pngtuber/deferred_pngtuber_demo",
                        "config": {"idle_image": "/static/pngtuber/deferred_pngtuber_demo/idle.png"},
                    }
                ],
            }),
        )
    page.wait_for_function(
        """() => Array.from(document.querySelectorAll('#model-select option')).some((o) => o.value === 'deferred_pngtuber_demo')""",
        timeout=5000,
    )
    page.unroute("**/api/model/pngtuber/models", _pngtuber_models_deferred)

    # 5. PNGTuber image viewport constraints & standalone import menu compact width
    pngtuber_check = page.evaluate(
        """() => {
            const img = document.createElement('img');
            img.className = 'pngtuber-image';
            document.getElementById('pngtuber-container').appendChild(img);
            const cs = getComputedStyle(img);
            const vw = window.innerWidth;
            const vh = window.innerHeight;
            const maxW = parseFloat(cs.maxWidth);
            const maxH = parseFloat(cs.maxHeight);
            img.remove();

            const menu = document.createElement('div');
            menu.className = 'model-type-dropdown';
            menu.style.display = 'block';
            menu.style.position = 'absolute';
            menu.style.left = '20px';
            menu.style.top = '100px';
            menu.style.minWidth = '270px';
            document.body.appendChild(menu);
            const mr = menu.getBoundingClientRect();
            menu.remove();
            return {
                imgMaxWOk: Math.abs(maxW - vw * 0.8) <= 2,
                imgMaxHOk: Math.abs(maxH - vh * 0.92) <= 2,
                menuCompact: mr.width < 400 && mr.right < vw - 200,
            };
        }"""
    )
    assert pngtuber_check == {"imgMaxWOk": True, "imgMaxHOk": True, "menuCompact": True}

    # 6. Narrow viewport (<=720px) keeps status live-region visible and wraps warning/error text without truncation
    page.set_viewport_size({"width": 640, "height": 760})
    page.wait_for_timeout(80)
    narrow_status = page.evaluate(
        """() => {
            const el = document.getElementById('status');
            const textEl = document.getElementById('status-text');
            const cs = getComputedStyle(el);
            const r = el.getBoundingClientRect();
            const okWhiteSpace = getComputedStyle(textEl).whiteSpace;

            // Simulate narrow-window English voice-mode warning
            el.dataset.tone = 'warning';
            const dot = el.querySelector('.nk-status-dot');
            if (dot) {
                dot.classList.remove('nk-status-dot--ok');
                dot.classList.add('nk-status-dot--warn');
            }
            textEl.textContent = 'Cannot change model type in voice mode, please stop voice conversation first';
            const warnCs = getComputedStyle(textEl);
            const warnRect = textEl.getBoundingClientRect();
            const warnOverflow = textEl.scrollWidth - textEl.clientWidth;

            return {
                visible: cs.display !== 'none' && r.width > 20 && r.height > 10,
                okWhiteSpace,
                warnWhiteSpace: warnCs.whiteSpace,
                warnTextOverflow: warnCs.textOverflow,
                warnOverflow,
                warnHeight: warnRect.height,
            };
        }"""
    )
    assert narrow_status["visible"] is True
    assert narrow_status["okWhiteSpace"] == "nowrap"
    assert narrow_status["warnWhiteSpace"] == "normal"
    assert narrow_status["warnTextOverflow"] == "clip"
    assert narrow_status["warnOverflow"] <= 1, narrow_status

    # 7. Legacy model-type bridge is hidden from a11y tree and all 3 icon-only delete buttons have static aria-label
    a11y_attrs = page.evaluate(
        """() => ({
            legacyBridgeHidden: Boolean(document.querySelector('.mm-legacy-type-bridge')?.hidden),
            deleteModelAria: document.getElementById('delete-model-btn')?.getAttribute('aria-label') || '',
            deleteMmdAria: document.getElementById('delete-mmd-model-btn')?.getAttribute('aria-label') || '',
            deleteAnimAria: document.getElementById('delete-mmd-animation-btn')?.getAttribute('aria-label') || '',
        })"""
    )
    assert a11y_attrs["legacyBridgeHidden"] is True
    assert a11y_attrs["deleteModelAria"] != ""
    assert a11y_attrs["deleteMmdAria"] != ""
    assert a11y_attrs["deleteAnimAria"] != ""

    # 8. Confirm guard catches showConfirm throw and blocks close with error status
    guard_error_result = page.evaluate(
        """async () => {
            window.hasUnsavedChanges = true;
            const origShowConfirm = window.showConfirm;
            window.showConfirm = () => { throw new Error('confirm unavailable'); };
            try {
                const allowed = await window.nekoBeforeWindowClose();
                return {
                    allowed,
                    tone: document.getElementById('status')?.dataset?.tone || '',
                    errorDot: Boolean(document.querySelector('#status .nk-status-dot--error')),
                    stillUnsaved: window.hasUnsavedChanges === true,
                };
            } finally {
                window.showConfirm = origShowConfirm;
                window.hasUnsavedChanges = false;
            }
        }"""
    )
    assert guard_error_result == {
        "allowed": False,
        "tone": "error",
        "errorDot": True,
        "stillUnsaved": True,
    }

    # 9. Stopped profiler chart redraws on data-theme / data-nk-palette mutation and disconnects on unmount
    profiler_theme_redraw = page.evaluate(
        """async () => {
            const ui = window._profilerUI;
            if (!ui) return { skipped: true };
            ui.profiler.fpsHistory = [
                { time: 1000, fps: 60 },
                { time: 2000, fps: 58 },
            ];
            let drawCount = 0;
            const origDraw = ui._drawChart.bind(ui);
            ui._drawChart = () => { drawCount += 1; return origDraw(); };
            document.documentElement.setAttribute('data-theme', 'dark');
            await new Promise((r) => setTimeout(r, 30));
            const afterTheme = drawCount;
            document.documentElement.setAttribute('data-nk-palette', 'blackgold');
            await new Promise((r) => setTimeout(r, 30));
            const afterPalette = drawCount;
            ui._drawChart = origDraw;
            return { skipped: false, afterTheme, afterPalette };
        }"""
    )
    assert profiler_theme_redraw["skipped"] is False
    assert profiler_theme_redraw["afterTheme"] >= 1
    assert profiler_theme_redraw["afterPalette"] > profiler_theme_redraw["afterTheme"]

    # 10. Superseded DropdownManager.showDropdown() after hideDropdown() must not open or steal focus
    dropdown_stale_open = page.evaluate(
        """async () => {
            const wrap = document.createElement('div');
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.id = 'test-stale-dd-btn';
            const sel = document.createElement('select');
            sel.id = 'test-stale-dd-sel';
            const opt = document.createElement('option');
            opt.value = 'a';
            opt.textContent = 'Option A';
            sel.appendChild(opt);
            const dd = document.createElement('div');
            dd.id = 'test-stale-dd-menu';
            dd.style.display = 'none';
            const otherBtn = document.createElement('button');
            otherBtn.type = 'button';
            otherBtn.textContent = 'Other';
            wrap.append(btn, sel, dd, otherBtn);
            document.body.appendChild(wrap);

            let resolveBefore = null;
            const mgr = new DropdownManager({
                buttonId: 'test-stale-dd-btn',
                selectId: 'test-stale-dd-sel',
                dropdownId: 'test-stale-dd-menu',
                onBeforeShow: () => new Promise((resolve) => { resolveBefore = resolve; }),
            });
            const openPromise = mgr.showDropdown({ focus: true });
            await new Promise((r) => setTimeout(r, 10));
            otherBtn.focus();
            mgr.hideDropdown();
            resolveBefore();
            await openPromise;
            const out = {
                display: dd.style.display,
                expanded: btn.getAttribute('aria-expanded'),
                focusStayedOnOther: document.activeElement === otherBtn,
            };
            DropdownManager.instances = DropdownManager.instances.filter((x) => x !== mgr);
            wrap.remove();
            return out;
        }"""
    )
    assert dropdown_stale_open == {
        "display": "none",
        "expanded": "false",
        "focusStayedOnOther": True,
    }
