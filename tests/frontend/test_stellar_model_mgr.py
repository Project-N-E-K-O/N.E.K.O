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
from pathlib import Path
from urllib.parse import urlparse

import jinja2
import pytest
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

    failures: dict[str, list] = {}
    for loc in locales:
        report = page.evaluate(
            """async (locale) => {
                if (window.i18next && window.i18next.language !== locale) {
                    await window.i18next.changeLanguage(locale);
                }
                document.documentElement.lang = locale;
                if (typeof window.updatePageTexts === 'function') window.updatePageTexts();
                const ec = document.getElementById('emotion-config-group');
                if (ec) ec.style.display = 'flex';
                const save = document.getElementById('save-position-btn');
                if (save) save.disabled = false;
                const wsSpan = document.querySelector('#model-workshop-btn span');
                if (wsSpan && window.i18next) wsSpan.textContent = window.i18next.t('modelWorkshop.title');
                const touchSpan = document.querySelector('#touch-anim-btn span');
                if (touchSpan && window.i18next) touchSpan.textContent = window.i18next.t('live2d.touchAnim.title');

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

                // Expand profiler and verify toolbar buttons never clip or exit sidebar
                const profPanel = document.querySelector('#profiler-mount .profiler-panel');
                const wasCollapsed = profPanel && profPanel.classList.contains('collapsed');
                if (wasCollapsed) document.querySelector('#profiler-mount .profiler-header').click();
                document.querySelectorAll('#profiler-mount .profiler-controls:first-child .profiler-btn').forEach((b) => {
                    const r = b.getBoundingClientRect();
                    if (b.scrollWidth > b.clientWidth + 1 || r.right > sr.right + 1) {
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

                return { issues };
            }""",
            loc,
        )
        if report["issues"]:
            failures[loc] = report["issues"]

    assert failures == {}, f"i18n compact layout issues: {failures}"
